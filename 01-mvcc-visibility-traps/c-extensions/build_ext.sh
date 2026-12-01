#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo=$(CDPATH= cd -- "$here/../.." && pwd)
: "${PG_BIN:=/opt/pg18/bin}" "${PGEXT_DIR:=/opt/pgext}"
: "${WAL_READER_OUT:=$PG_BIN/pg18-read-tail}"
config="$PG_BIN/pg_config"
test "$("$config" --version)" = 'PostgreSQL 18.7'
# Resolve the output directory before creating it, including any symlink parents.
python3 -B - "$repo" "$PGEXT_DIR" "$WAL_READER_OUT" <<'PY'
from pathlib import Path
import sys
root, *outputs = map(lambda arg: Path(arg).resolve(), sys.argv[1:])
if any(path.is_relative_to(root) for path in outputs):
    raise SystemExit("Choose build outputs outside the artifact")
PY
case "$(uname -s)" in
    Darwin) set -- -bundle -undefined dynamic_lookup ;;
    Linux)
        if [ "${ALLOW_LINUX_BUILD:-0}" != 1 ]; then
            echo "Set ALLOW_LINUX_BUILD=1 to build for Linux." >&2
            exit 1
        fi
        set -- -shared -fPIC -D_GNU_SOURCE -DALLOW_LINUX_BUILD ;;
    *) echo "Unsupported platform" >&2; exit 1 ;;
esac
mkdir -p "$PGEXT_DIR"
build=$(mktemp -d "$PGEXT_DIR/.pg-build.XXXXXX")
trap 'rm -rf "$build"' EXIT
for module in coherent locked; do
    "${CC:-cc}" "$@" -O2 -Wall -I"$("$config" --includedir-server)" "$here/$module.c" -o "$build/$module.so"
done
python3 -B "$repo/shared/scale_wal.py" --pg-bin "$PG_BIN" --output "$WAL_READER_OUT"
for module in coherent locked; do
    mv "$build/$module.so" "$PGEXT_DIR/$module.so"
done
