"""Untimed, finite post-publication point-read model. Python 3, standard library."""

import argparse
import itertools
import json
from collections import Counter
from pathlib import Path


ARMS = ("sql", "sql-memo", "frozen", "retag", "guarded")
COMMITS = {"U": "updated", "D": None, "I": "replacement"}


def schedules():
    for events in itertools.permutations("UDISPR"):
        if events.index("U") < events.index("D") < events.index("I") and events.index("S") < events.index("P"):
            yield events + ("T", "B")


def reference(prefix, key):
    if key == "B":
        return "untouched"
    for event in reversed(prefix):
        if event in COMMITS:
            return COMMITS[event]
    return "initial"


def replay(events, arm):
    db = {"A": (0, "initial"), "B": (0, "untouched")}
    cache = {} if arm in ("sql", "sql-memo") else db.copy()
    counts = Counter()
    if cache:
        counts["initial_certificates"] = len(cache)
    failures = []
    for index, event in enumerate(events):
        if event in COMMITS:
            db["A"] = (db["A"][0] + 1, COMMITS[event])
            counts["commits"] += 1
            if arm in ("sql-memo", "guarded", "retag"):
                counts["transactional_stamp_advances"] += 1
            continue
        if event == "S":
            pending = db["A"]
            counts["payload_sql"] += 1
            snapshot = index
            continue
        key = "B" if event == "B" else "A"
        if event == "P":
            stamp, answer = pending
            if arm != "sql":
                if arm == "retag":
                    counts["version_probes"] += 1
                    stamp = db[key][0]
                cache[key] = (stamp, answer)
                counts["cache_installs"] += 1
            expected = reference(events[:snapshot], key)
            route = "delayed-sql"
        else:
            candidate = cache.get(key)
            if arm != "sql":
                counts["cache_lookups"] += 1
            if candidate and arm != "frozen":
                counts["version_probes"] += 1
            if candidate and (arm == "frozen" or candidate[0] == db[key][0]):
                answer = candidate[1]
                route = "reuse"
                counts["replies_from_cache"] += 1
            else:
                answer = db[key][1]
                counts["payload_sql"] += 1
                route = "sql"
                if arm != "sql":
                    cache[key] = db[key]
                    counts["cache_installs"] += 1
            expected = reference(events[:index], key)
        counts["replies"] += 1
        if answer != expected:
            failures.append(dict(at=index, key=key, route=route, expected=expected, actual=answer))
    return counts, failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    histories = list(schedules())
    assert len(set(histories)) == len(histories) == 60
    summary = {}
    counterexamples = []
    for arm in ARMS:
        totals = Counter()
        for history in histories:
            counts, errors = replay(history, arm)
            totals.update(counts)
            totals["bad_histories"] += bool(errors)
            totals["bad_replies"] += len(errors)
            if errors:
                counterexamples.append(dict(arm=arm, schedule="".join(history), failures=errors))
        summary[arm] = dict(histories=len(histories), **totals)
        assert totals["replies"] == 240
        assert bool(totals["bad_histories"]) == (arm in ("frozen", "retag"))
    output = {"summary.json": summary, "counterexamples.json": counterexamples}
    for name, data in output.items():
        path = Path(__file__).with_name(name)
        rendered = json.dumps(data, indent=2, sort_keys=True) + "\n"
        if options.check:
            if path.read_text() != rendered:
                raise SystemExit(f"output mismatch: {path}")
        else:
            path.write_text(rendered)
    print(json.dumps(summary, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
