# Gateway fencing after writes resume

The writer's database connection can survive the gateway process that admitted it. A replacement must account for that transaction before it fills its cache. A still-live reader presents a second problem when retirement messages stop reaching it.

| Offline model | What the enumerator checks |
| --- | --- |
| `post-write-model/replay.py --check` | Compares all 60 write, read and delayed-fill histories against the winner. Frozen reuse returned wrong answers in 58 histories. Guarded reuse returned none. The check also compares each recorded counterexample. |
| `restart-model/model.py` | A database lock orders authority rotation against admitted writers. Epoch and generation checks reject late admissions and old callbacks. The guarded variant had zero wrong histories in 5,508 feasible schedules. Each weakened variant produced a counterexample. |
| `fence-model/bounded.py` | Enumerates 40,320 schedules per variant, including partitions, transfer, deletion and reinsertion. The winner-side selector and mandatory-ingress variant both passed. Removing route or generation checks allowed stale replies. |

## Live PostgreSQL witnesses

The runner starts a private primary and physical standby for each script, then compares reads with independent winner SQL. Run all five with `./reproduce.sh --postgres` at the repository root. Each script also accepts `--pg-bin` or the `PG_BIN` environment variable and prints JSON.

| Script in `live-fencing` | Observed boundary |
| --- | --- |
| `native.py` | Kills the gateway during an admitted write. Exercises commit, rollback and delayed admission. Old tickets delivered to a replacement must leave its value intact. |
| `opportunistic.py` | Compares a queued epoch change with a nonblocking lock attempt. An independent key in the group can make progress before the old transaction resolves. |
| `live_reader.py` | Withholds retirement and invalidation messages from a live gateway. Its cache returns the original value after a successor has committed. This negative control demonstrates the limit of the writer fence. |
| `fence_run.py` | Cuts the old gateway's established TCP path. The winner-side selector validates the proposal in one statement. Disconnected reads return unavailable. |
| `ingress.py` | Stages replies from private workers and checks their origin and per-key generation at one mandatory endpoint. A lost transfer acknowledgement closes admissions. |

The last three witnesses have representative outputs in `live-reader.json`, `native-03.json` and `ingress-02.json`, respectively. The common handback state is scoped to a gateway epoch. The SQL fixtures bind writer admission and membership changes to winner state. `writable_reader.py` and `install.sql` provide the accompanying stamped batch-reader implementation. The live witnesses require only PostgreSQL and psycopg.
