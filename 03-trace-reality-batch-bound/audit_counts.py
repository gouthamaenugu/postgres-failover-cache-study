"""Cross-check the released count ledgers, manifests and diagnostic arithmetic."""
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent


def read(name):
    return json.loads((HERE / name).read_bytes())


def main():
    samples = read("manifests/clusters-1-3.json")["samples"]
    reads = sum(s["file_order"]["read_offers"] for s in samples)
    writes = sum(s["file_order"]["mutations"] for s in samples)
    counts = read("sanitized-ledgers/replay-01-counts.json")
    score = read("sanitized-ledgers/diagnostic-score.json")
    assert (reads, writes) == (119399, 601)
    arms = {"sql", "bulk", "empty", "geode", "nonce"}
    assert set(counts) == arms
    for arm, c in counts.items():
        assert (c["verified_positions"], c["acknowledged_updates"]) == (reads, writes)
        assert c["foreground_queries"] <= c["offered_read_batches"] == 7747
        if arm in {"empty", "bulk", "geode"}:
            assert c["writer_epoch_row_locks"] == writes
    assert counts["sql"]["foreground_queries"] == 7747
    assert counts["bulk"]["foreground_queries"] == counts["geode"]["foreground_queries"] == 4393
    assert counts["bulk"]["warmup_rows"] == counts["geode"]["owner_certified"] == 6144
    rows = {row["arm"]: row for row in score["rows"]}
    assert len(score["rows"]) == len(arms) and rows.keys() == arms
    bound = read("batch-bound.json")
    for arm, row in rows.items():
        assert (row["reads"], row["writes"], row["errors"]) == (36908, 3092, [])
        assert isclose(row["pct"], 100 * row["timely"]["2"] / row["reads"])
        assert row["timely"]["2"] <= row["timely"]["10"] <= row["timely"]["35"] <= row["reads"]
        if arm != "nonce":
            assert row["fg_queries"] == bound["observed_foreground_payload_queries"][arm]
    assert [round(rows[a]["pct"], 2) for a in ("sql", "bulk", "geode")] == [96.18, 95.94, 94.13]
    assert round(rows["geode"]["capture_ms"], 2) == 428.13
    assert [round(rows[a]["warm_duration_ms"], 2) for a in ("bulk", "geode")] == [10.80, 116.92]
    block, = score["blocks"]
    ratio = rows["geode"]["writer_p99_ms"] / rows["sql"]["writer_p99_ms"]
    assert isclose(ratio, block["writer_ratio"]) and round(ratio, 2) == 1.80
    assert block["outcome"]["correct"] and not block["pass_all"] and not score["advance"]
    print(f"Verified five arms, {reads:,} reads and {writes} writes across clusters 1–3.")
    print("Cluster 4 diagnostic percentages, query counts and writer p99 ratio agree.")


if __name__ == "__main__":
    main()
