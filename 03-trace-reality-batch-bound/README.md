# How many read batches could recovery remove?

The first 80,000 records establish a warm set of up to 2,048 keys. The next 40,000 supply the replay events. Each public prefix is 4 MiB compressed. The manifests pin both that range and the exact bytes of its first 120,000 newline-terminated records. Trace tools require Python 3.11+ and the `zstd` command.

| Input | Reproduction from this directory |
| --- | --- |
| Clusters 1–3 | `python3 -B trace_screen.py` fetches three ranges into temporary storage, checks each hash, and compares the file-order and writes-first-at-equal-timestamps results with the manifest. Their held-out events comprise 119,399 reads and 601 writes. |
| Cluster 4 | `python3 -B batch_bound.py` reads `TRACE_PREFIX4` or fetches a verified prefix into `/tmp`. An explicit `--trace-file` overrides the environment. The repository runner compares the resulting JSON byte-for-byte with `batch-bound.json`. |
| Count ledgers | `python3 -B audit_counts.py` cross-checks read and write counts across arms, the cluster 4 foreground-query totals, deadline arithmetic and the writer p99 ratio. The published diagnostic omits host sampling fields. |

The cluster 4 scheduler groups 16 consecutive offers, assigns read batches to alternating lanes and schedules writes separately. It counts each key once per read batch. An unseeded key that appears in only one read batch and receives no write cannot have been filled by an earlier batch on this schedule. At least one such key appears in **2,466 of 2,500** batches. Even instantaneous publication could remove at most **34** foreground payload queries under these rules. The diagnostic observed 2,498 for each of bulk, empty and Geode, and 2,500 for immediate SQL.

The trace fixes key and operation order. Measured latency comes from a synthetic PostgreSQL workload replaying those offers. The sanitized ledger contains the five-arm diagnostic on one shared host. Its qualification flags record both host contention and a failed I/O-limitation gate. [Trace attribution](../THIRD_PARTY_NOTICES.md)
