# Why Keeping External Caches Warm Across PostgreSQL Failover Is Harder (and Less Useful) Than You Think — MVCC xmax Traps, Gateway Fencing Bugs, and Real Trace Reality

The cached row looked safe right up until the promoted database answered with an empty result. The old primary had returned the row through ordinary MVCC visibility. The winner's heap page had no change past the recorded lower WAL bound. Both observations were correct. Serving the cached row would still have been wrong.

This is a postmortem of a cache handoff design for physical PostgreSQL failover. The idea was to carry hot point-read payloads through promotion, check them against the surviving history, and hand the cache back to the writable winner. Three things broke the case for doing that by default. Visibility could change without another WAL record naming the heap block. A restarted or isolated gateway could serve a stale answer after writes resumed. And on trace-derived batches, most of the SQL calls survived even when the cache could answer many of the keys.

Throughout, the **winner** is the promoted standby. The reference answer is a point lookup on that winner at the read's decision snapshot. The experiments use controlled physical promotion and restricted fixtures. The checks and measurements below identify where that design paid off and what it cost.

## Trap #1 — An unchanged heap page can hide a visibility change

### The pending delete was already on the page

In the PostgreSQL 18.7 `page-control-audit` witness, a pending `DELETE` had already written `xmax = 760` into key `201` on block `18`. The source snapshot could still see the row because the delete was uncommitted. The `DELETE` heap record ended at `lo`. The deleting transaction committed before the promotion cut, but its transaction commit record did not name block `18`. The old-lineage WAL scan found no record after `lo` through the cut naming that block. The winner's page LSN was also `<= lo`. Both block-based tests would have admitted the candidate. Winner SQL found no row, and the common guard rejected the candidate because its captured raw `xmax` was nonzero. [Runnable page-control audit](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/page-control-audit/audit.py) · [Recorded inputs](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/page-control-audit/verified.json)

![A pending delete sets raw xmax to 760, then commits without another heap change. The winner returns no row and the guard forces SQL.](diagrams/01-pending-delete-xmax.png)

The collector works on the pinned index-scan heap slot. It takes the shared content lock before calling `copy_locked` and clears the slot after unlocking. Inside the copy it verifies the physical tuple identity and visibility against the same snapshot, then captures the tuple identifiers and payload together. These are the relevant excerpts. [Locked collector](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/c-extensions/locked.c) · [Extension build script](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/c-extensions/build_ext.sh)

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

Treat nonzero raw `xmax` as a reason to decline reuse. Its interpretation depends on tuple flags, transaction status, and sometimes MultiXact membership. In `xmax-boundary`, the observer paused a projection over a pinned heap slot and checked the tuple header, the WAL order, and a control row. Across **6** native schedules spanning commit and rollback, an `UPDATE` plus an extra `FOR KEY SHARE` changed the raw field from `Multi 3` to `Multi 5`. A `DELETE` that had waited on a locker showed `Multi 12` to `Multi 12`. In the single-transaction delete cases, a fresh visibility check set `HEAP_XMAX_COMMITTED` after commit while `XID 789` stayed `789`. The rollback case gained `HEAP_XMAX_INVALID` and likewise retained its raw XID. The projection could still return the same old tuple under its earlier snapshot. A pin preserves the slot's buffer residency while other backends can change eligible header fields. [Runnable boundary observer](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/xmax-boundary/observe.py) · [Archived schedules](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/xmax-boundary/observations.json)

### A read can dirty the very page used to check reuse

The converse happened in `coherent-page-work`. While `coherent.c` held a pin and `BUFFER_LOCK_SHARE`, another backend ran ordinary SQL for deleted key `201`. The query returned no row. The diagnostic accessor's `BufferGetLSNAtomic` sample for block `18` advanced from **50,360,056 to 50,570,016**. The decoder attributed the latter LSN to an `XLOG/FPI_FOR_HINT` record with a **6,052-byte** full-page image. A shared content lock allowed this hint update. An atomic LSN read gives a coherent sample of the header at that instant. [Coherent page accessor](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/c-extensions/coherent.c) · [Measured diagnostic and foreground rows](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/engineering-deep-dive-evidence.json)

Separate foreground copies showed the operational effect. Their own post-cut hint images advanced block `18` to **50,579,976** during fallback SQL. The guarded-page path conservatively sent unchanged neighbors `199`, `205`, and `206` back to winner SQL. The WAL path could reuse them under the experiment's write fence because its old-lineage block evidence still satisfied the receipt bounds. Keep the LSNs tied to their own copies when attributing a rejection. [Coherent-page witness notes](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/README.md) · [Measured fallback rows](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/engineering-deep-dive-evidence.json)

On the cold spread workload, demand SQL, guarded pages, and WAL each saw **188 / 188 / 34** target shared-buffer misses, respectively, per **512** offers in each of **6** promotions. Across the full set of profiles and arms, all **36,864** offered replies matched the reference. Guarded pages spared payload lookups but still brought cold pages into PostgreSQL's shared buffers. WAL avoided many of those page touches and paid for decoding and proof setup. These counters describe target heap and index buffers. Device I/O and service latency require their own measurements. [Component counters by promotion](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/engineering-deep-dive-evidence.json)

### A surviving insert is only half the creator's story

Use `L` for the source WAL-insert position sampled before capture, `U` for the upper sample after capture, and `C` for the promotion cut on the old line of history. These positions bracket a read. They carry no snapshot on their own. In `bracket-lost-creator`, key `1` was captured before a modification whose WAL record ended inside that bracket. The observed ordering was `L = 50,331,688 < modification_end = 50,346,408 <= U = 50,346,448 <= C = 50,356,272`. The winner returned `'updated'`. Even with `U <= C`, the block scan has to start at `L` to catch changes inside the capture window. [Bracket acquisition](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/bracket-lost-creator/acquire.py) · [Archived WAL decode and winner answers](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/bracket-lost-creator/expected.json)

Key `991` drove home the visibility problem from the creator's side. Its insert replayed, and the standby was isolated while the creating transaction remained open. The old primary committed afterward and the source saw `'source-visible'` with raw `xmax = 0`. The winner returned `[]`. The insert's heap record survived the cut. The creator's commit did not. [Runnable WAL bracket checker](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/bracket-lost-creator/check.py) · [Archived acquisition](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/bracket-lost-creator/observed.json)

![The source sees key 991 with raw xmax equal to zero, but its creator commits past the promotion cut. The winner returns an empty result.](diagrams/02-lost-creator-bracket.png)

The observed ordering was `insert_end = 50,351,680 <= L = C = 50,356,272 < commit_end = U = 50,356,312`. A lower-bound-only check would admit this capture. For the restricted positive-read design, require the entire bracket within the verified surviving cut, a locked receipt with clear raw `xmax`, and the covered old-timeline block history after `L`. Bind all of it to the actual winner and physical relation. If any evidence is missing, ask the winner for the payload. [Bracket assertions and stock WAL decode](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/bracket-lost-creator/check.py) · [Common guard and block checks](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/01-mvcc-visibility-traps/page-control-audit/audit.py)

## Trap #2 — A valid cutover proof expires when writes resume

### Keep the stamp from the payload's snapshot

The `replay.py` model starts with cache values known to be correct at publication, then interleaves updates, delete and reinsert, reads, and delayed fills. `frozen` trusts the original cache. `retag` checks versions but gives a delayed fill the version current when it publishes. `guarded` retains the version from the payload's SQL snapshot and tests it at selection. [Runnable post-write model](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/post-write-model/replay.py) · [Frozen totals](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/post-write-model/summary.json)

| Policy | Wrong histories out of 60 | Wrong replies out of 240 |
| --- | ---: | ---: |
| `frozen` | 58 | 96 |
| `retag` | 21 | 24 |
| `guarded` | 0 | 0 |

In `UDSIPRTB`, update and delete commit, then `S` reads absence. Insert commits a replacement before `P` publishes the delayed SQL result. `retag` stamps the old absence with the replacement's version. Both subsequent reads of that key can now return absence while winner SQL sees the replacement. Keep the snapshot stamp on both positive and absent results, and advance the database stamp with the mutation. Preserve the stamp across deletion and reinsertion, or allocate from a generation that never recycles. [Recorded counterexamples](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/post-write-model/counterexamples.json) · [Transactional stamp trigger](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/install.sql)

There is a second race when validation and fallback use separate statements. At Read Committed, the stamp query can accept cached key `A`, a writer can update `A` and `B` in one commit, and the miss query can fetch the new `B`. The combined batch contains old `A` and new `B`, a pair no winner snapshot saw. A Repeatable Read transaction on the same winner shares a snapshot across both statements once established. A snapshot established too early can predate the request, and independent autocommit statements still get independent snapshots. Use a single statement on the dedicated, idle autocommit connection to give the entire batch one decision snapshot. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/18/transaction-iso.html)

`writable_reader.py` sends each candidate's observed revision alongside its key. `GUARDED` checks the winner binding and the per-key revision, then projects a payload only for misses. The reader uses the confirmed revision to pair a cached payload with the result, or records the fallback payload and its revision together. This is the decision portion of `GUARDED`, after its `generation` and `binding` CTEs. [Batch reader and complete statement](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/writable_reader.py)

```sql
candidates AS MATERIALIZED (
    SELECT q.id, s.rev, valid, coalesce(valid AND s.rev=q.seen,false) AS hit
    FROM unnest(%s::integer[],%s::bigint[]) q(id,seen)
    CROSS JOIN binding LEFT JOIN public.tpds_stamps s ON q.id=s.id
)
SELECT id,rev,valid,hit,CASE WHEN NOT hit THEN
    (SELECT value FROM public.items WHERE items.id=candidates.id) END
FROM candidates
```

### A gateway crash leaves its admitted SQL worker alive

The detached-worker failure is a lifetime mismatch. The replacement can start with an empty process and a fresh in-memory epoch while the old worker still holds a transaction on the winner. An early refill sees the old committed value. Once the detached worker commits, that refill becomes stale. A late finish or fill from the dead gateway can also overwrite the replacement's state unless the replacement checks the ticket. [Runnable restart model](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/restart-model/model.py) · [Live crash witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/native.py)

![A detached SQL worker survives the old gateway. A process-only epoch allows a stale refill, while the authority lock orders epoch rotation and rejects the old callback.](diagrams/03-detached-worker-fencing.png)

In `setup.sql`, the privileged write function locks the authority row and compares the ticket under that lock. The transaction holds `FOR SHARE` through its outcome. The rotation's `UPDATE` must wait for already admitted transactions on that row. A worker arriving after rotation rechecks against the new epoch and the old token is rejected. The live `FOR UPDATE NOWAIT` control got `SQLSTATE 55P03` while the old worker held the lock. It left the affected cache on the SQL path and let an eligible independent key proceed without queuing rotation ahead of that write. The snippets show the function's lock and comparison, then the two controller statements using psycopg parameters. [Write admission fixture](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/setup.sql) · [Blocking rotation](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/native.py) · [Runnable NOWAIT witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/opportunistic.py)

```sql
SELECT epoch INTO STRICT current_epoch FROM restart.authority
  WHERE grp = key_id / 16 FOR SHARE;
IF admission_epoch IS DISTINCT FROM current_epoch THEN
    RAISE EXCEPTION 'expired write admission' USING ERRCODE = 'P0001';
END IF;
```

```sql
UPDATE restart.authority SET epoch=epoch+1 WHERE grp=%s RETURNING epoch;
SELECT epoch FROM restart.authority WHERE grp=%s FOR UPDATE NOWAIT;
```

The bounded restart model found **0** stale histories among **5,508** feasible guarded histories. Removing the lock (`no_lock`) yielded **69** stale histories, skipping the token check (`no_token_check`) **139**, process-local fencing (`volatile_only`) **208**, and accepting old messages (`accept_old_message`) **423**. These are counts per variant. Removing database locking also allows additional schedules, so the guarded denominator does not apply to every row. The lock orders transactions, the check at admission rejects expired tickets, and the checks at cache installation reject late completions. [Restart outcomes and first counterexamples](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/restart-model/model.json)

### A still-live gateway needs a read fence too

A process that misses retirement and invalidation messages can still answer clients, even after the winner rejects its old write token. The live negative control returned the original cached value after the successor committed. The read fence has to sit where the response is selected. The artifact exercises two ways to do that. [Runnable stale-reader control](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/live_reader.py) · [Recorded stale response](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/live-reader.json)

- **Ask the winner at selection.** The database checks the proposal's key, gateway epoch, and nonrecycling row stamp. In the same statement it chooses the proposed payload or fetches the current value. `fence_run.py` uses `relay.py` to sever the old gateway's established loopback TCP path while the gateway is still alive. Pending and fresh reads on that isolated path return `unavailable`. After reconnection an old proposal falls back to SQL. [Runnable TCP-cut witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/fence_run.py) · [TCP relay](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/relay.py) · [Recorded outcomes](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/native-03.json)
- **Make ingress mandatory.** Workers stage proposals behind one public selection endpoint. That endpoint checks the active route and the key's generation before choosing a value. Its mutation path advances the generation, and an uncertain transfer leaves admission closed. The fixture depends on clients using that endpoint and writes going through the controlled mutation path. [Runnable ingress witness](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/ingress.py) · [Recorded outcomes](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/ingress-02.json)

Here is the selection logic from `select.sql`, following the `candidate` CTE that binds the request and proposal parameters. A valid hit can skip the payload lookup. It still makes a winner SQL round trip. [Complete winner selector](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/live-fencing/select.sql)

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
       CASE WHEN hit THEN payload ELSE (SELECT v FROM restart.item WHERE k = d.k) END
FROM decision d
```

In **40,320** modeled schedules per variant, both safe designs produced **0** wrong replies. The weakened variants yielded **616** wrong replies for `ingress/no-route`, **2,408** for `ingress/no-generation`, **2,976** for `db/no-version`, and **1,104** for `db/recycle`. A route check catches an old owner. A generation or version check catches a delayed payload from the current owner. Retaining the revision across deletion and reinsertion closes the hole where the same version number can identify different rows. The loopback witness tests a specific connection failure. The schedule model exercises a wider set of orderings within its finite contract. [Runnable partition model](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/fence-model/bounded.py) · [Variant totals and witnesses](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/02-gateway-fencing-and-writes/fence-model/bounded-01.json)

## Trap #3 — A cache hit seldom tells you whether a SQL call disappeared

Across public Twitter cache-trace prefixes for clusters **1–3**, each policy saw **119,399** reads and **601** writes. Immediate batched SQL issued **7,747** foreground payload statements. Empty handback issued **5,288**. Bulk warm-up from winner SQL and pre-cut Geode both reached **4,393**. In cluster **3**, warming saved just **6** foreground statements over empty handback, from **2,562** to **2,556** for either warm-up. Bulk moved work into a winner-side warm-up query. Geode moved it to source capture, owner traffic, and proof publication. The count compares foreground payload SQL, so assess those extra paths separately before pricing the trade. [Trace prefix screen](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/trace_screen.py) · [Count audit](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/audit_counts.py) · [Per-cluster counts](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/engineering-deep-dive-evidence.json) · [Combined ledger](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/sanitized-ledgers/replay-01-counts.json)

### Count batches that are forced to miss

In cluster **4**, a read batch needs a winner payload statement if even one key needs SQL. The bound in `batch_bound.py` treats each batch as a set. It counts keys by the number of read batches in which they appear, excludes keys in the warm set or written during the replay, then asks how many batches contain a remaining key. Here is the calculation from the runner. [Runnable batch bound](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/batch_bound.py) · [Verified output](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/batch-bound.json)

```python
batches = [set(keys) for lane in lanes for _,keys in lane]
batch_count = Counter(key for keys in batches for key in keys)
touched_by_writer = {k for _,k,_ in writes}
unique_unseeded = {k for k,n in batch_count.items()
                   if n == 1 and k not in touched_by_writer} - set(candidates)
mandatory = sum(not keys.isdisjoint(unique_unseeded) for keys in batches)
```

There were **11,518** unseeded, never-written keys that appeared in only one read batch. That includes keys repeated within the same batch. **2,466 of 2,500 batches (98.64%)** contained at least one such key. There was no seed, earlier read batch, or write to supply its payload. Even free, instantaneous certification of the entire warm set could eliminate at most **34 batches (1.36%)** under this scheduler and seeding rule. The actual bulk and Geode runs each eliminated **2** calls against immediate batched SQL, **2,498 vs 2,500**. The empty-cache arm also issued **2,498**. [Bound calculation and observed query counts](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/batch-bound.json) · [Scheduler and warm-set rules](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/shared/trace_fetch.py)

### Charge the warm-up and watch the writer clock

In the cluster 4 diagnostic, measured at a **2 ms** deadline, immediate batched SQL had the highest read deadline attainment of these three arms and the lowest writer p99. Warm-up time is the recorded warm-up duration. Source capture for pre-cut Geode is an additional phase. [Diagnostic score](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/sanitized-ledgers/diagnostic-score.json) · [Runnable arithmetic check](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/audit_counts.py)

| Policy | Reads within 2 ms | Warm-up | Pre-cut capture | Writer p99 |
| --- | ---: | ---: | ---: | ---: |
| Immediate batched SQL | **96.18%** | — | — | **2.702 ms** |
| Bulk SQL warm-up | **95.94%** | **10.80 ms** | — | **6.993 ms** |
| Pre-cut Geode | **94.13%** | **116.92 ms** | **428.13 ms** | **4.863 ms** |

Geode's writer p99 was **1.80×** immediate batched SQL's. The trace supplies key identities and operation order. PostgreSQL payloads, write mappings, and the cluster 4 arrival schedule are fixtures, so the timings describe this replay. The diagnostic ran on a shared host and failed the I/O-limitation and quiet-host qualification gates. The batch bound is a count for the pinned prefix, warm set, and scheduler. Its derivation does not depend on those latency conditions. [Diagnostic qualification flags](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/sanitized-ledgers/diagnostic-score.json) · [Trace input and replay scope](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/03-trace-reality-batch-bound/README.md)

### R17 was a separate synthetic hot-wave study

There is a case where the cache really did serve more reads. With **2 MiB** of PostgreSQL shared buffers, **4 lanes**, and **16 positions per request**, the R17 hot wave returned **28,144** exact foreground positions through remote Geode, versus **24,528** with standalone SQL and **24,624** with memoized winner SQL. Each primary block counted completions through the earliest validation return among its matched policies, so they had the same read exposure. Writers were queued at release and the controller gated handoff on validation and drain. The read gain came with a writer commit acknowledgment **55–241 ms** later than memoized winner SQL in those primary blocks. Across the full synthetic matrix, remote Geode acknowledged the writer later than **both** SQL controls in **24/24** matched triplets. [R17 read counts and writer clocks](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/engineering-deep-dive-evidence.json)

R17 used real PostgreSQL promotions, SQL and Geode calls with generated records and arrivals, co-located services, and a controlled write gate. Its read count measures a highly covered hot wave under constrained buffers. Its writer clock runs from application release to commit acknowledgment, with remote pre-cut capture and fill outside that clock. The observations show a read/write tradeoff under that handoff and leave the cause of the validation delay unresolved. The Twitter trace bound and the R17 read count answer different operational questions. The artifact ships a checked extract of the R17 and coherent-page scores. The runners below replay the released models and witnesses, and recompute the trace bound. [Archived measurement extract](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docs/engineering-deep-dive-evidence.json) · [Reproduction scope](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/README.md#reproduce)

The companion cloud and residency study ran **54 PostgreSQL promotions in 18 matched workload blocks** across three cloud placements with separately provisioned primary, standby, and Apache Geode zones. All **978,443 completed replies** from **2,160,000 offers** matched their SQL oracle. The repository also includes standalone PostgreSQL 18.7 query-visibility and query-projection witnesses and the earlier `v1.1.0` studies. [Companion artifact](https://github.com/gouthamaenugu/geode-postgres-failover-artifact) · [Write reopening across three cloud placements (`v1.2.0`)](https://github.com/gouthamaenugu/geode-postgres-failover-artifact/releases/tag/v1.2.0)

## Takeaways for engineers

- **Start with winner SQL.** Measure immediate batched SQL, an empty memo, and bulk winner warm-up on the same arrivals. Count eliminated payload statements as well as hit keys. A batch with a single unresolved key still costs a payload request.
- **Set a promotion admission rule.** Verify the winning lineage and cut, bind the receipt to the physical heap, and use the full capture bracket. Decline candidates with nonzero raw `xmax` or incomplete evidence. Compare both reuse and fallback against independent winner SQL.
- **Test writer resumption separately.** Stamp mutations in the transaction that changes the payload. Keep the original snapshot stamp on delayed fills and tombstones. Select hits and fetch misses in one statement. Put the epoch check under a durable row lock held through the admitted write.
- **Test stale readers at the response boundary.** Kill the gateway while its SQL session survives, deliver old callbacks after restart, and cut the old reader's network while a successor commits. Check delete and reinsert, and make the isolated endpoint return unavailable when it cannot validate a reply.
- **Price the full handoff.** Record source capture, data transfer, proof or warm-up, validation round trips, read deadline attainment, and writer acknowledgment on matched offers. Include the time from restricting source writes where that restriction is part of the design. Require a gain against the SQL controls at the write budget your service can tolerate.

From the artifact root, run the offline checks and then the live PostgreSQL witnesses. Use the manifest-verified `TRACE_PREFIX4` input for a fully disconnected offline run. The live command uses the PostgreSQL version pinned in the container. [Runner](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/reproduce.sh) · [Compose configuration](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/docker-compose.yml) · [Setup and input requirements](https://github.com/gouthamaenugu/postgres-failover-cache-study/blob/main/README.md#reproduce)

```sh
./reproduce.sh --offline
docker compose run --rm pg-witnesses
```
