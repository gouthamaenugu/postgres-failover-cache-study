"""Per-key cache tickets scoped to one gateway epoch."""
from collections import Counter


class Handback:
    def __init__(self, epoch):
        self.epoch = epoch
        self.values = {}
        self.generations = Counter()
        self.in_flight = Counter()

    def lookup(self, key):
        if self.in_flight[key] > 0:
            return None, None
        return self.values.get(key), (self.epoch, self.generations[key])

    def fill(self, key, ticket, value):
        if self.in_flight[key] == 0 and ticket == (self.epoch, self.generations[key]):
            self.values[key] = value

    def begin(self, key):
        self.generations[key] += 1
        self.in_flight[key] += 1
        self.values.pop(key, None)
        return self.epoch, self.generations[key]

    def finish(self, key, ticket, value):
        if (isinstance(ticket, tuple) and len(ticket) == 2
                and ticket == (self.epoch, self.generations[key]) and self.in_flight[key] > 0):
            self.in_flight[key] -= 1
            self.generations[key] += 1
            if value is None:
                self.values.pop(key, None)
            else:
                self.values[key] = value


def check():
    """Exercise the ticket deliveries used by the restart and partition witnesses."""
    old = Handback(1)
    _, late_fill = old.lookup(7)
    old_write = old.begin(7)
    current = Handback(2)
    _, seed = current.lookup(7)
    current.fill(7, seed, "seed")
    current.finish(7, old_write, "stale")
    current.fill(7, late_fill, "stale")
    assert current.lookup(7) == ("seed", (2, 0))
    write = current.begin(7)
    current.fill(7, write, "premature")
    current.finish(7, old_write, None)
    assert current.lookup(7) == (None, None) and 7 not in current.values
    current.finish(7, write, "committed")
    current.finish(7, write, "duplicate")
    current.fill(7, seed, "stale")
    assert current.lookup(7) == ("committed", (2, 2))
    current.finish(7, current.begin(7), None)
    assert current.lookup(7) == (None, (2, 4))
    first = current.begin(8)
    second = current.begin(8)
    current.finish(8, first, "superseded")
    assert current.in_flight[8] == 2 and current.generations[8] == 2
    current.finish(8, second, "latest")
    assert current.in_flight[8] == 1 and current.lookup(8) == (None, None)
    print("Verified gateway handback tickets.")


if __name__ == "__main__":
    check()
