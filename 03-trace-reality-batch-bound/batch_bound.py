"""Count trace batches that require winner SQL even with free, instant publication."""
from collections import Counter
import argparse
import os
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from shared.trace_fetch import fetch_prefix, load_prefix, schedule, workload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-file", type=Path, default=os.environ.get("TRACE_PREFIX4"))
    args = parser.parse_args()
    manifest = json.loads((HERE / "manifests/cluster-4.json").read_bytes())
    if args.trace_file:
        records = load_prefix(args.trace_file, manifest)
    else:
        cache = Path("/tmp") / f"cluster4-{os.getuid()}-{manifest['compressed_sha256']}.sort.zst"
        records, _ = fetch_prefix(4, cache)
    _, candidates, events = workload(records)
    lanes, writes = schedule(events)
    batches = [set(keys) for lane in lanes for _,keys in lane]
    batch_count = Counter(key for keys in batches for key in keys)
    touched_by_writer = {k for _,k,_ in writes}
    unique_unseeded = {k for k,n in batch_count.items()
                       if n == 1 and k not in touched_by_writer} - set(candidates)
    mandatory = sum(not keys.isdisjoint(unique_unseeded) for keys in batches)
    ledger = json.loads((HERE / "sanitized-ledgers/diagnostic-score.json").read_bytes())
    queries = {row["arm"]: row["fg_queries"] for row in ledger["rows"]}
    observed = {}
    for arm in ("bulk", "empty", "geode", "sql"):
        actual = queries[arm]
        assert mandatory <= actual <= len(batches)
        observed[arm] = actual
    result = dict(
        read_batches=len(batches),
        warm_candidates=len(candidates),
        exclusive_unseeded_never_written_keys=len(unique_unseeded),
        batches_requiring_winner_sql=mandatory,
        max_removable_batches=len(batches) - mandatory,
        observed_foreground_payload_queries=observed,
    )
    assert result == json.loads((HERE / "batch-bound.json").read_bytes())
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
