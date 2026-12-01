# Tuple visibility across promotion

| Witness | What to inspect |
| --- | --- |
| `page-control-audit` | The offline scorer reconstructs the last changed block from the recorded WAL chain and checks every route against the recorded winner answers. For key 201, the page test alone would allow reuse while the pending delete's nonzero raw `xmax` forces the common guard to use SQL. Run `python3 -B audit.py verified.json \| cmp - score.json` inside that directory. |
| `xmax-boundary` | Two key-share lockers, a lock upgrade and a single-transaction delete exercise three operations under COMMIT and ROLLBACK. The observer checks the blocked projection, buffer pin, tuple header flags, WAL order and a separate control row. Run `python3 -B observe.py --check` there to verify all six archived schedules. A live run accepts `--pg-bin` and `--output`; optional `PG_SRC` adds hashes of matching source files. Archived hashes identify the acquisition code as it ran. The arm64 listing records the raw load on that build. |
| `bracket-lost-creator` | The lower and upper samples bracket capture (`L`, `U`), and `C` is the fork. Key 1 changed inside its bracket. Key 991 was visible at capture, but its creator committed after the fork and winner SQL found no row. The checker reconstructs sparse WAL segments and independently decodes the receiver and old-primary ranges with stock `pg_waldump`. |

## Archived WAL redaction

The first full-page image contains a catalog page for `pg_proc`. Two original module path strings in that page were replaced by equal-length neutral strings under `/opt/pgext/`. The release recomputes that record's CRC32C, updates the compressed copies in both spans and their header pages, and records the new span SHA-256 values. The decoded record positions, transaction IDs, block references, cut and winner answers reproduce the historical `expected.json`. Treat the published bytes as a redacted derivative.

## Hint writes and cold spread reads

A separate coherent-page study held a buffer pin and shared content lock while another backend issued ordinary SQL for deleted key 201. On six diagnostic copies the sampled page LSN advanced from 50,360,056 to 50,570,016. Stock WAL decoding identified a 6,052-byte block image in an `XLOG FPI_FOR_HINT` record ending at the latter sample. A later page LSN can therefore cause a conservative rejection for an unchanged neighboring tuple. In six promotions, demand SQL, guarded pages and WAL each saw respectively 188, 188 and 34 target shared-buffer misses per 512 cold spread offers. Those are reported measurements. The release includes the C accessors; the offline page-control audit replays the separate archived control.

## Building outside the container

Use the installed PostgreSQL 18.7 headers and the matching, configured source tree with the compiled `src/bin/pg_waldump` objects retained. From the repository root, choose a writable build destination outside the checkout.

```sh
export PG_BIN=/opt/pg18/bin PG_SRC=/opt/src/postgresql-18.7
export PGEXT_DIR="$(mktemp -d)"
export WAL_READER_OUT="$PGEXT_DIR/pg18-read-tail"
# On Linux, also set ALLOW_LINUX_BUILD=1.
./01-mvcc-visibility-traps/c-extensions/build_ext.sh
./reproduce.sh --postgres
```

The Docker image installs the reader in `/opt/pg18/bin` and the two modules in `/opt/pgext`. Direct `acquire.py` invocations check the historical binary hashes by default. Use `--allow-unpinned-binary` for rebuilt PG 18.7 binaries, and `--locked` or `LOCKED_SO` to select a module. The runner sets the rebuild flag and checks the fresh capture with the same WAL decoder.
