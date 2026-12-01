"""Re-score the native evidence without a database, gateway, or serving imports."""
import json
from collections import Counter
from pathlib import Path
import sys


def score(data):
    proof = data["proof"]
    cut = proof["replay_end"]
    assert data["promotion"]["ancestor_end"] == data["promotion"]["fork_lsn"] == data["promotion"]["replay_end"] == cut
    receipts = data["receipts"]
    capture = data["proof_capture"]
    assert capture["floor"] == proof["floor"] and capture["end"] == cut
    prev = capture["predecessor"]
    for record in capture["records"]:
        assert record["prev"] == prev["start"] and prev["end"] <= record["start"] < record["end"]
        prev = record
    assert prev["end"] == cut and proof["complete"]
    last = {}
    for block in capture["blocks"]:
        if block["relation"] == proof["relation"] and block["fork"] == 0:
            key = str(block["block"])
            last[key] = max(last.get(key, 0), block["end"])
    assert last == proof["changed"]
    witness = data["witnesses"]
    pending = receipts[witness["pending_delete"]]
    assert pending["xmax"] == data["delete_xid"] > 0
    assert last.get(str(pending["block"]), 0) <= pending["lo"] and 0 < data["diagnostic_pending_page_lsn"] <= pending["lo"]
    assert data["oracle_sha256"][witness["pending_delete"]] is None
    update = receipts[witness["updated"]]
    neighbor = receipts[witness["unchanged_neighbor"]]
    assert update["block"] == neighbor["block"] and last[str(update["block"])] > neighbor["lo"]
    assert neighbor["value"] == data["oracle_sha256"][witness["unchanged_neighbor"]]
    assert update["value"] != data["oracle_sha256"][witness["updated"]]
    output = {}
    for profile, arms in data["runs"].items():
        mismatch = []
        for i, (p, w) in enumerate(zip(arms["page"], arms["wal"], strict=True)):
            assert p["keys"] == w["keys"] and p["raw_owners"] == w["raw_owners"]
            for k in p["routes"]:
                if p["routes"][k] != w["routes"][k]:
                    mismatch.append([i, k, p["routes"][k], w["routes"][k]])
        output[profile] = {"admission_differences": mismatch}
        for arm, batches in arms.items():
            c = Counter()
            pages, memo = {}, {}
            wrong = []
            assert len(batches) == 32
            for i, row in enumerate(batches):
                keys = row["keys"]
                assert len(keys) == 16
                fresh = list(dict.fromkeys(k for k in keys if k not in memo))
                owners = row["raw_owners"]
                assert set(owners) == (set(fresh) if i else set())
                assert set(row["routes"]) == set(owners)
                eligible = {}
                for k in owners:
                    r = receipts[k]
                    if (r["origin"] == proof["origin"] and r["relation"] == proof["relation"]
                            and proof["floor"] <= r["lo"] <= r["hi"] <= cut and r["xmax"] == 0):
                        eligible[k] = r
                probes = row["header_probes"]
                required = {str(r["block"]) for r in eligible.values()}.difference(pages)
                assert set(probes) == (required if arm == "page" else set())
                pages.update(probes)
                for k in owners:
                    reason = "common-guard"
                    if k in eligible:
                        r = eligible[k]
                        block = str(r["block"])
                        if arm == "page":
                            lsn = pages[block]
                            valid = lsn is not None and 0 < lsn <= r["lo"]
                        else:
                            valid = last.get(block, 0) <= r["lo"]
                        reason = "reuse" if valid else "page-changed"
                    assert row["routes"][k] == reason
                    if reason == "reuse":
                        memo[k] = receipts[k]["value"]
                    c[reason] += 1
                fallback = [k for k in fresh if k not in memo]
                assert fallback == row["payload_sql_keys"]
                if i == 1:
                    assert row["routes"][witness["pending_delete"]] == "common-guard"
                    assert row["routes"][witness["unchanged_neighbor"]] == "page-changed"
                    assert row["routes"][witness["unchanged_winner"]] == "reuse"
                memo.update({k:data["oracle_sha256"][k] for k in fallback})
                expected = [data["oracle_sha256"][k] for k in keys]
                assert [memo[k] for k in keys] == row["replies"]
                wrong.extend([i,k,v,e] for k,v,e in zip(keys,row["replies"],expected,strict=True) if v != e)
                assert row["owner_value_bytes"] == 512 * len(owners)
                assert row["sql_value_bytes"] == 512 * sum(memo[k] is not None for k in fallback)
                c.update(offers=len(keys), owner_requests=int(bool(owners)), owner_keys=len(owners),
                         responding_members_per_request_sum=len(set(owners.values())),
                         owner_value_bytes=row["owner_value_bytes"], sql_value_bytes=row["sql_value_bytes"],
                         payload_selects=int(bool(fallback)), payload_keys=len(fallback),
                         post_start_fallback_keys=len(fallback) if i else 0,
                         post_start_payload_selects=int(bool(i and fallback)),
                         header_selects=int(bool(probes)), distinct_header_probes=len(probes),
                         already_memoized_or_coalesced=len(keys)-len(fresh))
            c["foreground_sql_selects"] = c["payload_selects"] + c["header_selects"]
            assert not wrong, wrong
            output[profile][arm] = dict(**c, incorrect_replies=wrong)
    return dict(arms=output, setup=data["setup"], diagnostics=data["diagnostics"],
                proof_cost=dict(records=len(capture["records"]), reader_bytes=capture["read_bytes"],
                                reader_page_requests=capture["page_reads"], target_index_blocks=len(last),
                                interval_bytes=cut-capture["floor"]))


if __name__ == "__main__":
    filename = Path(sys.argv[1]) if len(sys.argv) == 2 else Path(__file__).with_name("verified.json")
    print(json.dumps(score(json.loads(filename.read_text())), indent=2, sort_keys=True))
