#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
py=${PYTHON:-python3}
export PYTHONDONTWRITEBYTECODE=1
unset PYTHONOPTIMIZE
if [ "$#" != 1 ]; then
    echo "Usage: $0 --offline | --postgres | --hygiene-check" >&2
    exit 2
fi
if [ "$1" = --hygiene-check ]; then
    exec "$py" -B "$root/scripts/check_hygiene.py"
fi
work=$(mktemp -d /tmp/pg-cache-artifact.XXXXXX)
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM
export TMPDIR="$work"
mvcc="$root/01-mvcc-visibility-traps"
bracket="$mvcc/bracket-lost-creator"
models="$root/02-gateway-fencing-and-writes"
trace="$root/03-trace-reality-batch-bound"
dump=${PG_BIN:+$PG_BIN/pg_waldump}
if [ ! -x "${dump:-}" ]; then dump=$(command -v pg_waldump || true); fi

compare() {
    expected=$1
    shift
    "$py" -B "$@" > "$work/result"
    cmp "$work/result" "$expected"
    echo "Matched ${expected##*/}"
}

case "$1" in
    --offline)
        "$py" -B "$root/scripts/check_hygiene.py"
        compare "$mvcc/page-control-audit/score.json" "$mvcc/page-control-audit/audit.py" "$mvcc/page-control-audit/verified.json"
        "$py" -B "$mvcc/xmax-boundary/observe.py" --check
        "$py" -B "$models/post-write-model/replay.py" --check > "$work/post-write"
        echo "Matched post-write histories and counterexamples"
        compare "$models/restart-model/model.json" "$models/restart-model/model.py"
        compare "$models/fence-model/bounded-01.json" "$models/fence-model/bounded.py"
        "$py" -B "$root/shared/handback.py"
        "$py" -B "$trace/audit_counts.py"
        compare "$trace/batch-bound.json" "$trace/batch_bound.py"
        if [ -n "$dump" ]; then
            compare "$bracket/expected.json" "$bracket/check.py" "$bracket/observed.json" "$dump"
        else
            echo "Skipped archived WAL decode (pg_waldump unavailable)"
        fi ;;
    --postgres)
        : "${PG_BIN:=$(dirname "${dump:?Set PG_BIN to a PostgreSQL 18.7 bin directory}")}"
        export PG_BIN
        test "$("$PG_BIN/postgres" --version)" = 'postgres (PostgreSQL) 18.7'
        "$py" -B "$mvcc/xmax-boundary/observe.py" --output "$work/xmax.json"
        "$py" -B "$mvcc/xmax-boundary/observe.py" --check "$work/xmax.json"
        compare "$bracket/expected.json" "$bracket/check.py" "$bracket/observed.json" "$PG_BIN/pg_waldump"
        locked=${LOCKED_SO:-${PGEXT_DIR:-/opt/pgext}/locked.so}
        if [ -f "$locked" ]; then
            "$py" -B "$bracket/acquire.py" --locked "$locked" --allow-unpinned-binary "$work/bracket.json"
            "$py" -B "$bracket/check.py" "$work/bracket.json" "$PG_BIN/pg_waldump" > "$work/bracket-score.json"
            echo "Verified fresh locked-capture bracket"
        elif [ -n "${LOCKED_SO:-}" ]; then
            echo "LOCKED_SO does not exist" >&2
            exit 1
        else
            echo "Skipped fresh bracket acquisition (locked.so unavailable)"
        fi
        for witness in fence_run ingress native opportunistic live_reader; do
            "$py" -B "$models/live-fencing/$witness.py" > "$work/$witness.json"
            echo "Passed $witness"
        done ;;
    *) echo "Unknown mode: $1" >&2; exit 2 ;;
esac
