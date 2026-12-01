# Why Keeping External Caches Warm Across PostgreSQL Failover Is Harder (and Less Useful) Than You Think

## MVCC xmax traps, gateway fencing bugs, and why 98.6% of real trace batches still hit PostgreSQL anyway

The old primary returned a row. The promoted standby's heap page passed both of our block checks. Then we asked the new primary for the same key and got an empty result. The cache would have served a row that SQL could no longer see.

We wanted to carry hot point reads through physical PostgreSQL failover, check them against the WAL that survived promotion, and keep serving from cache when writes resumed. That plan ran into three problems. Tuple visibility changed without another WAL record naming the heap block, a gateway outlived its authority to answer, and most trace-derived batches needed SQL even with a warm cache.

The **winner** here is the promoted standby. We compare every reused answer with a point lookup on the winner at the read's decision snapshot. The witnesses use controlled physical promotion and restricted fixtures.

---

## Trap 1 — An unchanged heap page can hide a visibility change

### The pending delete was already on the page

In the [PostgreSQL 18.7 page-control audit](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/page-control-audit/audit.py), a pending `DELETE` had already written `xmax = 760` into key `201` on block `18`. Its heap record ended at `lo`. The source snapshot could still see the row because the transaction was open.

The delete committed before the cut. Its commit record omitted block `18`, and the WAL scan found zero records after `lo` through the cut that named that block. The winner's page LSN was also `<= lo`, so both block checks would have admitted the cached row. Winner SQL returned nothing, and the raw-`xmax` guard rejected the candidate.

![A pending delete sets raw xmax to 760, then commits before promotion without another WAL record naming block 18.](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/01-pending-delete-xmax.png)

*Figure 1: The old snapshot still sees key 201. Once the delete commits, the winner returns no row.*

The [locked collector](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/c-extensions/locked.c) takes a shared content lock on the pinned heap slot selected by the index scan. Under that lock, it checks the tuple's physical identity and visibility against the same snapshot, then copies the tuple identifiers and payload together. It unlocks before clearing the slot.

```c
LockBuffer(bs->buffer, BUFFER_LOCK_SHARE);
reason = copy_locked(rel, bs, snap, &lookup.key, &c);
LockBuffer(bs->buffer, BUFFER_LOCK_UNLOCK);
ExecClearTuple(slot);
```

```c
out->tid = tup->t_self;
out->xmin = HeapTupleHeaderGetRawXmin(tup->t_data);
out->xmax = HeapTupleHeaderGetRawXmax(tup->t_data);
out->len = VARSIZE_ANY_EXHDR(v);
memcpy(out->bytes, VARDATA_ANY(v), out->len);
```

The [six native `xmax-boundary` schedules](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/xmax-boundary/observations.json) paused a projection on a pinned slot and checked the tuple header, WAL order, and a control row. An `UPDATE` with an extra `FOR KEY SHARE` changed the raw field from `Multi 3` to `Multi 5`. A `DELETE` that had waited on a locker left it at `Multi 12`.

In the single-transaction delete cases, a fresh visibility check set `HEAP_XMAX_COMMITTED` after commit while `XID 789` stayed `789`. The rollback case gained `HEAP_XMAX_INVALID` and kept its raw XID. The projection could still return the original tuple under its earlier snapshot. A pin keeps the buffer resident while other backends can still change eligible header fields, and interpreting raw `xmax` also takes tuple flags, transaction status, and sometimes MultiXact membership.

### Even a read can move the page LSN

In the [coherent-page witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/README.md), `coherent.c` held a pin and `BUFFER_LOCK_SHARE` while another backend ran a normal lookup for deleted key `201`. The lookup returned no row, and the accessor's `BufferGetLSNAtomic` sample for block `18` advanced from **50,360,056 to 50,570,016**. The decoder identified a **6,052-byte** full-page image in an `XLOG/FPI_FOR_HINT` record. The shared content lock allowed that hint update, and the atomic read sampled the header at that instant.

Separate foreground copies logged their own post-cut hint images at **50,579,976** during fallback SQL. The guarded-page path sent unchanged neighbors `199`, `205`, and `206` back to the winner. The WAL path could reuse those rows under the experiment's write fence because the old-lineage block evidence still fit the receipt bounds.

On the cold spread workload, demand SQL, guarded pages, and WAL saw **188 / 188 / 34** target shared-buffer misses, respectively, per **512** offers in each of **6** promotions. The [measured counters](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/engineering-deep-dive-evidence.json) record **36,864** offered replies across all profiles and arms, all matching the reference. Guarded pages spared payload lookups but still touched cold pages, while WAL avoided many of those touches at the cost of decoding and proof setup. These are target heap and index buffer counters. Device I/O and service latency need their own measurements.

### The insert can survive while its creator's commit is lost

Call the WAL-insert position before capture `L`, the upper sample after capture `U`, and the promotion cut on the old history `C`. These bounds tell you where to look in WAL. The SQL snapshot determines what was visible.

In [the bracket witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/bracket-lost-creator/expected.json), we captured key `1` before a modification whose WAL record ended inside the bracket. We observed `L = 50,331,688 < modification_end = 50,346,408` and `modification_end <= U = 50,346,448 <= C = 50,356,272`. The winner returned `'updated'`. A scan that starts at `U` misses the modification, even though the whole bracket survived.

Key `991` showed why you need the upper bound too. Its insert replayed, then the standby was isolated while the creating transaction was still open. The old primary committed afterward, and the source capture saw `'source-visible'` with raw `xmax = 0`. The winner returned `[]`.

![The standby replays key 991's insert before the cut, but the creator commits beyond it.](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/02-lost-creator-bracket.png)

*Figure 2: The insert survived the cut at L = C. The creator's commit landed at U, beyond the cut.*

The [archived acquisition](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/bracket-lost-creator/observed.json) puts the insert at **50,351,680** and the creator commit at `U`. The order was `50,351,680 <= L = C = 50,356,272 < U = 50,356,312`. A check that only compared `L` with the cut would have accepted the cached row.

> For this positive-read cache, reuse a row only when the whole capture bracket survived, the locked receipt has raw xmax = 0, and the old-timeline block scan after L is complete. Bind the receipt to the winner and the physical relation. Send everything else to winner SQL.

---

## Trap 2 — A valid cutover proof expires when writes resume

### Keep the version from the payload's snapshot

The [post-write model](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/post-write-model/replay.py) starts with correct cache entries and interleaves updates, deletes and reinserts, reads, and delayed fills. It checks **60 histories** and **240 replies** per policy.

- **`frozen`** trusts the original entries. **58 wrong histories, 96 wrong replies.**
- **`retag`** gives a delayed fill the version current when it publishes. **21 wrong histories, 24 wrong replies.**
- **`guarded`** keeps the version from the SQL snapshot and checks it at selection. **0 wrong histories, 0 wrong replies.**

In the [`UDSIPRTB` counterexample](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/post-write-model/counterexamples.json), update and delete commit, then `S` reads absence. A reinsert commits before `P` publishes the delayed result. Retagging gives that old absence the replacement's version, so both later reads can return absence while the winner sees the replacement.

The [stamp trigger](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/install.sql) advances the stamp in the mutation transaction. Keep the snapshot's stamp with both values and cached absences. Keep advancing that stamp through delete and reinsert, or use a generation that never recycles.

At Read Committed, two statements can break a batch even when each statement is correct. Validate cached `A`, let a writer change `A` and `B` in one commit, then fetch the new `B`. The combined answer contains old `A` and new `B`, a pair no winner snapshot saw.

A Repeatable Read transaction on the same winner shares one snapshot once established, but a snapshot established early can predate the request. Separate autocommit statements take separate snapshots. The [writable batch reader](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/writable_reader.py) uses a single statement on a dedicated, idle autocommit connection. Its `GUARDED` statement checks the winner binding and per-key revision, fetches payloads on misses, and pairs the chosen payload with the confirmed revision.

```sql
candidates AS MATERIALIZED (
    SELECT q.id, s.rev, valid,
           coalesce(valid AND s.rev=q.seen,false) AS hit
    FROM unnest(%s::integer[],%s::bigint[]) q(id,seen)
    CROSS JOIN binding LEFT JOIN public.tpds_stamps s ON q.id=s.id
)
SELECT id,rev,valid,hit,CASE WHEN NOT hit THEN
    (SELECT value FROM public.items WHERE items.id=candidates.id) END
FROM candidates
```

### The gateway died. Its SQL worker kept going.

In the [live restart witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/native.py), the replacement can start empty with a fresh in-memory epoch while an admitted worker still holds an open transaction on the winner. An early refill sees the old committed value. The worker's eventual commit makes that refill stale. A late callback can also overwrite replacement state unless it checks the ticket.

![The restarted gateway waits for the admitted SQL worker to finish before rotating the epoch and refilling.](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/03-detached-worker-fencing.png)

*Figure 3: With a durable authority row, the replacement refills after the detached write commits or rolls back.*

The [privileged write function](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/setup.sql) takes `FOR SHARE` on the authority row and checks the admission ticket while holding that lock. The transaction keeps the lock until commit or rollback, so an epoch `UPDATE` waits for admitted writes. A worker arriving after rotation reads the new epoch and an expired ticket is rejected.

```sql
SELECT epoch INTO STRICT current_epoch FROM restart.authority
  WHERE grp = key_id / 16 FOR SHARE;
IF admission_epoch IS DISTINCT FROM current_epoch THEN
    RAISE EXCEPTION 'expired write admission' USING ERRCODE = 'P0001';
END IF;
```

The [opportunistic rotation witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/opportunistic.py) got SQLSTATE `55P03` from `FOR UPDATE NOWAIT` while the old worker held the lock. It kept the affected cache on the SQL path. An eligible independent key could proceed without waiting behind a queued rotation.

```sql
UPDATE restart.authority SET epoch=epoch+1 WHERE grp=%s RETURNING epoch;
SELECT epoch FROM restart.authority WHERE grp=%s FOR UPDATE NOWAIT;
```

The [bounded restart results](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/restart-model/model.json) found **0 stale histories out of 5,508** feasible guarded histories. The weakened variants yielded **69** stale histories for `no_lock`, **139** for `no_token_check`, **208** for `volatile_only`, and **423** for `accept_old_message`. Those are counts per variant. Removing the database lock allows additional schedules, so **5,508** is the guarded denominator.

### A gateway that's still alive needs a read fence

The [isolated-reader control](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/live_reader.py) returned an old cached value after the successor committed. The writer fence had already retired the old epoch. The fixture withheld retirement and invalidation messages, so the old gateway still answered with its cache.

One option is a [selector on the winner](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/select.sql) that checks the key, epoch, and nonrecycling row stamp in the same statement that selects a hit or reads the current value. A hit can spare the payload lookup and still costs a SQL round trip. In the [live TCP-cut witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/fence_run.py), severing the established loopback connection left the old gateway alive, but pending and fresh reads returned `unavailable`. On reconnection, the old cache proposal fell back to SQL.

```sql
decision AS MATERIALIZED (
  SELECT c.k, c.payload, a.epoch, g.stamp,
         COALESCE(c.k = c.origin AND c.payload IS NOT NULL AND
                  c.epoch = a.epoch AND c.stamp = g.stamp, false) AS hit
    FROM candidate c
    JOIN restart.authority a ON a.grp = c.k / 16
    LEFT JOIN restart.read_guard g ON g.k = c.k
)
SELECT epoch, stamp, hit,
       CASE WHEN hit THEN payload
            ELSE (SELECT v FROM restart.item WHERE k = d.k) END
FROM decision d
```

The [mandatory-ingress fixture](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/ingress.py) takes a different route. Workers stage proposals behind a public endpoint that checks both active ownership and the key generation before returning a value. Mutations advance the generation, and an uncertain transfer keeps admission closed. That fixture depends on clients using the endpoint and writers using its controlled mutation path.

The [bounded partition model](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/fence-model/bounded-01.json) checked **40,320 schedules per variant**, with **0 wrong replies** for both guarded designs. The weakened versions yielded **616** wrong replies for `ingress/no-route`, **2,408** for `ingress/no-generation`, **2,976** for `db/no-version`, and **1,104** for `db/recycle`. An ownership check catches an old gateway, and a generation check catches old data from the current one. The TCP cut tests one connection failure, while the model covers more orderings within its finite set of events.

> Fence the transaction that can still commit and the endpoint that can still answer. Carry the payload's original version through delayed fills, and check it when choosing the response.

---

## Trap 3 — A batch can hit the cache and still need SQL

Across public Twitter trace prefixes for clusters **1–3**, every policy replayed **119,399 reads** and **601 writes**. The [count audit](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/audit_counts.py) records **7,747** foreground payload statements for immediate batched SQL, **5,288** for empty handback, and **4,393** each for bulk SQL warm-up and pre-cut Geode. In cluster **3**, either warm-up saved just **6** more statements than empty handback, from **2,562 to 2,556**.

These counts cover foreground payload SQL. Bulk warm-up moved work into a separate winner query, while Geode moved it into source capture, owner traffic, and proof publication. Those paths have their own costs.

### Start by counting the batches that have to miss

The [Cluster 4 bound](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/batch_bound.py) counts a key once per read batch, even if it repeats within that batch. It removes keys that were seeded or written, then looks for keys that occur in just one batch. Each batch that contains one must fetch its payload from the winner.

```python
batches = [set(keys) for lane in lanes for _, keys in lane]
batch_count = Counter(key for keys in batches for key in keys)
touched_by_writer = {k for _, k, _ in writes}
unique_unseeded = {
    k for k, n in batch_count.items() if n == 1 and k not in touched_by_writer
} - set(candidates)
mandatory = sum(not keys.isdisjoint(unique_unseeded) for keys in batches)
```

The [verified bound](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/batch-bound.json) found **11,518** unseeded, never-written keys that appeared in only one read batch. At least one appeared in **2,466 of 2,500 batches (98.64%)**. There was no seed, earlier batch, or write to provide that key's payload. Even free, instant certification of the entire warm set could remove at most **34 batches (1.36%)** under this scheduler and seeding rule.

The observed savings were smaller. Bulk SQL and Geode each issued **2,498** foreground payload queries against **2,500** for immediate batched SQL. The empty-cache arm also issued **2,498**, a difference of **2** calls from immediate SQL.

> Count the SQL calls a cache removes. One unresolved key can send the whole batch to PostgreSQL.

### Charge the warm-up and watch the writer

Immediate batched SQL had the highest read deadline attainment and the lowest writer p99 of the three policies in the [Cluster 4 diagnostic ledger](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/sanitized-ledgers/diagnostic-score.json). The ledger records warm-up duration and measures Geode's source capture as a separate phase.

![Cluster 4 required winner SQL for 98.64% of its 2,500 batches. The diagnostic compares 2 ms read attainment, writer p99, and warm-up.](https://raw.githubusercontent.com/gouthamaenugu/postgres-failover-cache-study/main/docs/diagrams/04-trace-reality-benchmark.png)

*Figure 4: The batch bound is exact for the pinned schedule. The latency and overhead metrics come from one shared-host diagnostic.*

- **Immediate batched SQL** met the **2 ms** deadline for **96.18%** of reads, with writer p99 of **2.702 ms (1.00×)** and no warm-up.
- **Bulk SQL warm-up** met the deadline for **95.94%** of reads, with writer p99 of **6.993 ms** and **10.80 ms** of warm-up.
- **Pre-cut Geode** met the deadline for **94.13%** of reads, with writer p99 of **4.863 ms (1.80×)**, **116.92 ms** of warm-up, and **428.13 ms** of pre-cut capture.

The Twitter trace supplied key identities and operation order. The PostgreSQL payloads, write mappings, and Cluster 4 arrival schedule came from the replay fixtures. The shared-host diagnostic missed both the I/O-limitation and quiet-host qualification gates. The pinned prefix, warm set, and scheduler determine the batch bound independently of those latency conditions.

### R17 was a separate synthetic hot wave

With **2 MiB** of PostgreSQL shared buffers, **4 lanes**, and **16 positions per request**, the [R17 measurements](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/engineering-deep-dive-evidence.json) counted **28,144** exact foreground positions through remote Geode, versus **24,528** with standalone SQL and **24,624** with memoized winner SQL. Each primary block counted through the earliest validation return among its matched policies, giving all policies the same read exposure. Writers queued at release, and the controller gated handoff on validation and drain.

In those primary blocks, the writer's commit acknowledgment arrived **55–241 ms** later in the Geode arm than in the memoized winner SQL arm. Across the full synthetic matrix, the Geode arm finished later than both SQL controls in **24/24** matched triplets. The writer clock ran from application release to commit acknowledgment and excluded remote pre-cut capture and fill.

R17 used real PostgreSQL promotions and live SQL and Geode calls, with generated records and arrivals, co-located services, and a controlled write gate. The read count reflects a highly covered hot wave under constrained buffers. The cause of the validation delay remains unresolved. The release includes checked extracts of the R17 and coherent-page scores, and the runners exercise the released models and witnesses and recompute the trace bound.

### A separate cloud companion

The `v1.2.0` cloud and residency release ran **54 PostgreSQL promotions in 18 matched workload blocks** across three cloud placements, with separately provisioned primary, standby, and Apache Geode zones. All **978,443 completed replies** from **2,160,000 offers** matched the SQL oracle. The companion also ships standalone PostgreSQL 18.7 query-visibility and query-projection witnesses and the earlier `v1.1.0` studies.

---

## What I'd measure before keeping the cache warm

- **Start with the SQL controls.** Replay immediate batched SQL, empty memoization, and bulk winner warm-up on the same arrivals. Count skipped payload statements alongside hit keys.
- **Treat admission and write reopening as separate tests.** Check the winning lineage, capture bracket, physical relation, and raw `xmax` before promotion reuse. Once writes resume, test snapshot stamps, late fills, detached workers, and stale readers against independent winner SQL.
- **Budget the entire handoff.** Measure source capture, transfer, proof or warm-up, validation round trips, read deadlines, and writer acknowledgments on matched offers. Include any period during which the design restricts source writes.

---

## Reproduce Everything Locally or in Docker

From the repository root, run the offline checks and then the live witnesses. The [offline runner](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/reproduce.sh) takes a manifest-verified `TRACE_PREFIX4` input for a disconnected run. The [Compose setup](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docker-compose.yml) runs the live witnesses against pinned PostgreSQL 18.7.

```sh
./reproduce.sh --offline
docker compose run --rm pg-witnesses
```

The [PostgreSQL failover cache study](https://github.com/gouthamaenugu/postgres-failover-cache-study) contains this article's witnesses, models, and trace checks. The [Geode and PostgreSQL failover companion](https://github.com/gouthamaenugu/geode-postgres-failover-artifact) contains the separate cloud and residency study.
