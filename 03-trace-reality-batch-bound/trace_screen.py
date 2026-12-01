"""Read capped public zstd prefixes. Retain hashes and aggregate counts only."""
from collections import OrderedDict
from itertools import groupby
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from shared.trace_fetch import CUT, READ, fetch_prefix


def reorder(rows):
    result = []
    for _, group in groupby(rows, key=lambda r:r[0]):
        result.extend(sorted(group,key=lambda r:r[3] in READ))
    return result


def screen(warm, test):
    seeds = OrderedDict()
    for _, key, size, op in warm:
        seeds.pop(key, None)
        if op in READ and 0 < size <= 512:
            seeds[key] = size
            if len(seeds)>2048:
                seeds.popitem(last=False)
    pre = len(seeds)
    seen, hits, reads = set(), 0, 0
    for _, key, size, op in test:
        seen.add(key)
        old_size = seeds.pop(key,None)
        if op in READ:
            reads += 1
            hits += int(old_size is not None and size == old_size)
    return dict(candidate_keys=pre,read_offers=reads,mutations=len(test)-reads,
                distinct_touched=len(seen),potential_saved_payload_queries=hits,
                saved_percent_of_reads=round(100*hits/reads,4),passes=100*hits>=2*reads)


def main():
    manifest = json.loads((HERE / "manifests/clusters-1-3.json").read_text())
    out = []
    with TemporaryDirectory() as tmp:
        for sample in manifest["samples"]:
            cluster = sample["cluster"]
            records, source = fetch_prefix(cluster, Path(tmp) / f"cluster{cluster}.zst")
            warm, test = records[:CUT], records[CUT:]
            out.append(dict(cluster=cluster, source=source, cut_splits_tied_second=warm[-1][0]==test[0][0],
                            file_order=screen(warm,test), writes_first=screen(reorder(warm),reorder(test))))
    observed = dict(samples=out, pass_count=sum(r["file_order"]["passes"] for r in out))
    assert observed == manifest
    print(json.dumps(observed, indent=2))


if __name__ == "__main__":
    main()
