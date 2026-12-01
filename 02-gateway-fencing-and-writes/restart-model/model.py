"""Enumerate linear extensions of the bounded restart history; replay against winner state."""
from collections import Counter
import json


PREDECESSORS = {
    "crash": set(),
    "old_guard": set(),  # The ticket was issued before this history.
    "old_finish": {"old_guard"},
    "rotate": {"crash"},
    "snapshot": {"rotate"},
    "install": {"snapshot"},
    "old_callback": {"old_finish", "crash"},
    "read": {"crash"},
    "new_begin": {"rotate"},
    "new_commit": {"new_begin"},
}


def schedules(prefix=(), done=frozenset()):
    if len(done) == len(PREDECESSORS):
        yield prefix
        return
    for event, required in PREDECESSORS.items():
        if event not in done and required <= done:
            yield from schedules((*prefix, event), done | {event})


def simulate(order, variant, commit):
    locked = admitted = new_active = False
    epoch = 1
    generation = 0
    db = "original"
    cache = ticket = captured = None
    observations = []
    for event in order:
        if event == "old_guard":
            admitted = epoch == 1 or variant in ("volatile_only", "no_token_check")
            locked = admitted and variant not in ("no_lock", "volatile_only")
        elif event == "old_finish":
            if admitted and commit:
                db = "old-writer-commit"
            locked = False
        elif event == "rotate":
            if locked:
                return None  # This completion ordering is impossible for the locked variant.
            epoch = 2
        elif event == "snapshot":
            ticket = None if new_active else generation
            captured = db
        elif event == "install":
            if ticket is not None and ticket == generation and not new_active:
                cache = captured
        elif event == "new_begin":
            generation += 1
            new_active = True
            cache = None
        elif event == "new_commit":
            db = "new-writer-commit"
            new_active = False
            generation += 1
            # Conservative protocol: subsequent cache service requires a fresh fill.
        elif event == "old_callback" and variant == "accept_old_message" and admitted and commit:
            cache = "old-writer-commit"
        if event == "read" or event == order[-1]:
            observations.append((cache, db))
    return observations


def run():
    variants = ("guarded", "volatile_only", "no_lock", "no_token_check", "accept_old_message")
    stats = {name: Counter() for name in variants}
    examples = {}
    for order in schedules():
        for commit in (False, True):
            for name in variants:
                observations = simulate(order, name, commit)
                if observations is None:
                    continue
                row = stats[name]
                row["histories"] += 1
                wrong = False
                for cached, db in observations:
                    row["observations"] += 1
                    row["sql_fallback" if cached is None else "cache_selected"] += 1
                    if cached is not None and cached != db:
                        row["wrong_replies"] += 1
                        wrong = True
                        examples.setdefault(name, dict(events=order, old_commit=commit,
                                                       selected=cached, reference=db))
                row["wrong_histories"] += int(wrong)
    assert stats["guarded"]["cache_selected"] and stats["guarded"]["wrong_histories"] == 0
    assert all(stats[name]["wrong_histories"] for name in variants[1:])
    return dict(counts=stats, first_counterexamples=examples)


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
