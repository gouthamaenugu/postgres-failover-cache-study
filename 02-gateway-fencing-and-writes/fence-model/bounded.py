"""Enumerate one outstanding read, two gateways, one transfer and one link outage."""
from collections import Counter, defaultdict
from itertools import permutations, product
import json


def histories():
    for order in permutations(("stage", "select", "transfer", "down", "up", "delete", "insert", "update")):
        if (order.index("stage") < order.index("select") and order.index("down") < order.index("up")
                and order.index("delete") < order.index("insert")):
            yield order


def execute(order, selected, route_policy, commit, variants):
    # The second key remains unaffected. The old worker in the DB scheme never receives notices.
    values = ["original", "other"]
    stamps = [1, 1]
    recycled = [1, 1]
    changes = [0, 0]
    epoch = 1
    linked = True
    owner_cache = {1: values.copy(), 2: [None, None]}
    db_old = values.copy()
    # Snapshot used to check the selected reply at the exact acceptance event.
    for event in order:
        if event == "transfer":
            epoch = 2
        elif event == "down":
            linked = False
        elif event == "up":
            linked = True
        elif event == "stage":
            origin = 1 if route_policy == "old" else epoch
            fast_offer = owner_cache[origin][selected]
            issued_gen = changes[selected]
        elif event == "select":
            for variant in variants:
                if variant.startswith("db"):
                    if not linked:
                        yield variant, "unavailable", False, None, values[selected]
                        continue
                    version_ok = (recycled if variant == "db/recycle" else stamps)[selected] == 1
                    if variant == "db/no-version":
                        version_ok = True
                    hit = epoch == 1 and version_ok
                    cache_value = db_old[selected]
                else:
                    permitted_route = origin == epoch or variant == "ingress/no-route"
                    permitted_gen = issued_gen == changes[selected] or variant == "ingress/no-generation"
                    hit = fast_offer is not None and permitted_route and permitted_gen
                    cache_value = fast_offer
                actual = cache_value if hit else values[selected]
                yield variant, "cache" if hit else "sql", actual != values[selected], actual, values[selected]
        else:
            # An attempted mutation invalidates the endpoint generation even on rollback or absence.
            changes[0] += 1
            if event == "delete":
                values[0] = None
                stamps[0] += 1
                recycled[0] = 0
            elif event == "insert":
                values[0] = "reinsert"
                stamps[0] += 1
                recycled[0] = 1
            elif commit and values[0] is not None:
                values[0] = "update"
                stamps[0] += 1
                recycled[0] += 1
            owner_cache[epoch][0] = values[0]


def main():
    variants = ["db/safe", "db/no-version", "db/recycle", "ingress/safe",
                "ingress/no-route", "ingress/no-generation"]
    counts = defaultdict(Counter)
    witnesses = {}
    schedules = 0
    for order in histories():
        for key, route, commit in product(range(2), ("old","active"), (False,True)):
            schedules += 1
            for mode, path, wrong, actual, expected in execute(order, key, route, commit, variants):
                counts[mode][path] += 1
                if wrong:
                    counts[mode]["wrong"] += 1
                    witnesses.setdefault(mode, dict(events=order, key=key, route=route,
                                                    update_commits_if_present=commit,
                                                    served=actual, reference=expected))
    assert schedules == 40320
    assert set(witnesses) == set(variants) - {"db/safe","ingress/safe"}
    print(json.dumps(dict(schedules_per_variant=schedules, outcomes=counts, witnesses=witnesses),indent=2))


if __name__ == "__main__":
    main()
