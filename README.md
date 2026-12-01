# PostgreSQL failover and cached point reads

[![CI](https://github.com/gouthamaenugu/postgres-failover-cache-study/actions/workflows/ci.yml/badge.svg)](https://github.com/gouthamaenugu/postgres-failover-cache-study/actions/workflows/ci.yml)

After a physical standby wins promotion, a value read on the old primary can disagree with the winner. Even a value that was correct at promotion can become stale when writes resume or a detached worker commits. This artifact asks which observations justify serving a cached value and how much winner SQL a cache could avoid on four public trace prefixes.

[Engineering deep dive](docs/engineering-deep-dive-blog.md) · [Publication-ready Markdown](docs/engineering-deep-dive-blog-publish.md) · [Medium-ready edition](docs/medium-article.md) · [Publishing guide](docs/PUBLISHING.md)

| Study | Finding |
| --- | --- |
| PostgreSQL 18.7 tuple visibility | In the page control, key 201 carried `xmax=760` and disappeared on the winner. Six MultiXact and hint schedules expose how raw `xmax` behaves across lock changes, commit and rollback. In the lost-creator witness, key 991 had `xmax=0` and `L=C=50356272 < U=50356312`. Its insertion survived, but its creator's commit fell beyond the cut. In the coherent-page study, ordinary SQL generated an `XLOG FPI_FOR_HINT` that advanced the page LSN. Cold spread misses per 512 offers were **188 / 188 / 34** for demand SQL, guarded pages and WAL. [Visibility evidence](01-mvcc-visibility-traps/README.md) |
| Restart and partition fencing | `replay.py` exercises **60** post-write histories. `model.py` checks **5,508** feasible guarded restart histories, including detached workers. `bounded.py` checks **40,320** schedules per fence variant. A writer epoch alone leaves a still-live, isolated reader able to serve stale data. The live scripts exercise worker admission (`native.py` and `opportunistic.py`), isolated reads (`live_reader.py`), a severed connection (`fence_run.py`) and mandatory ingress (`ingress.py`). [Models and live controls](02-gateway-fencing-and-writes/README.md) |
| Twitter cache traces | Clusters 1–3 offered **119,399 reads and 601 writes**. In cluster 4, **2,466 / 2,500 read batches (98.64%)** contained an unseeded, never-written key occurring in only one batch. At most **34 batches (1.36%)** could avoid a payload query. In one diagnostic run, batched SQL met the 2 ms deadline for **96.18%** of reads, bulk SQL for **95.94%** with a **10.80 ms** warm-up, and Geode for **94.13%** with **116.92 ms** warm-up and **428.13 ms** capture. Geode writer p99 was **1.80×** that of batched SQL. [Trace bound and ledgers](03-trace-reality-batch-bound/README.md) |

## Companion cloud study

The companion cloud and residency study ran **54 PostgreSQL promotions in 18 matched workload blocks** across three cloud placements with separately provisioned primary, standby, and Apache Geode zones. All **978,443 completed replies** from **2,160,000 offers** matched their SQL oracle. The repository also includes standalone PostgreSQL 18.7 query-visibility and query-projection witnesses and the earlier `v1.1.0` studies. [Companion artifact](https://github.com/gouthamaenugu/geode-postgres-failover-artifact) · [Write reopening across three cloud placements (`v1.2.0`)](https://github.com/gouthamaenugu/geode-postgres-failover-artifact/releases/tag/v1.2.0)

## Reproduce

From this directory, choose one command.

| Command | Requirements and result |
| --- | --- |
| `./reproduce.sh --offline` | Python 3.11+ and the `zstd` executable. Checks the release, replays the models, recomputes the trace bound and compares outputs with the frozen results. A first run fetches 4 MiB unless `TRACE_PREFIX4` names an existing prefix. A verified copy in the per-user cache in `/tmp` supports disconnected reruns. With PG 18.7 `pg_waldump` on `PATH` or under `PG_BIN`, also decodes the archived WAL. |
| `docker compose run --rm pg-witnesses` | Builds PostgreSQL 18.7 from the pinned source and runs the live witnesses as an unprivileged user. The first image build needs network access. Use `docker compose build` after changing the source in an existing image. |
| `PG_BIN=/opt/pg18/bin ./reproduce.sh --postgres` | Uses a local PG 18.7 installation and Python 3.11+ with `psycopg[binary]==3.2.13`. Set `PG_BIN` to the actual bin directory. Requires a non-root user, loopback TCP, physical replication, and the matching contrib modules. Fresh bracket acquisition runs when the locked module is available. |

For a fully disconnected trace check, use `TRACE_PREFIX4=/path/to/prefix4.zst ./reproduce.sh --offline`. The compressed prefix and its first 120,000 decoded records must match the manifest. The optional three-cluster trace screen makes separate bounded network requests. The Compose `offline` service runs the same offline command inside the image.

`./reproduce.sh --hygiene-check` scans names, contents and decoded bracket WAL images. Make targets are `offline`, `postgres` and `hygiene-check`. The runners use temporary directories for clusters, logs and regenerated results. Set `PYTHON` to a virtual environment's interpreter if needed.

## Platform and scope

The original locked-capture C study used PostgreSQL 18.7 on macOS arm64. The archived assembly and executable hashes describe that build. Docker explicitly opts into a Linux rebuild with `-DALLOW_LINUX_BUILD`; the version check remains active. New acquisitions check observed inequalities and SQL answers. Their LSNs, transaction IDs and binary hashes may differ.

The optional **Apache Geode 2.0.3** comparison is represented by frozen, sanitized ledgers. Both Compose services run without a Geode server or a JVM. The release reproduces the count comparisons and diagnostic arithmetic. The original performance runs used a shared host and zero of three planned counted blocks completed. The diagnostic percentages describe that single comparison. [Third-party notices](THIRD_PARTY_NOTICES.md)
