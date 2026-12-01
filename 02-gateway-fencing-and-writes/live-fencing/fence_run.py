"""Two live gateway processes, private promoted PostgreSQL, old TCP path interrupted."""
from collections import Counter
from contextlib import ExitStack
import json
from multiprocessing import get_context
from multiprocessing.connection import wait
from pathlib import Path
from tempfile import TemporaryDirectory

import sys

sys.dont_write_bytecode = True
import psycopg

from relay import Relay

from native import PostgresLab, flush_lsn, parse_pg_bin, HERE, put, rotate

QUERY = (HERE / "select.sql").read_text()


def select_args(key, proposal):
    origin, epoch, stamp, payload = proposal or (None,) * 4
    return dict(key=key, origin=origin, epoch=epoch, stamp=stamp, payload=payload)


def serve(public, control, port):
    stored = {}
    pending = {}
    serial = 0
    db = None
    control.send("ready")
    try:
        while True:
            pipe = wait((public, control))[0]
            method, args = pipe.recv()
            if method == "stop" and pipe is control:
                break
            ordinary = method == "stage" and len(args) == 1
            if ordinary or (method == "inject_key" and pipe is control):
                key, source = (args[0], args[0]) if ordinary else args
                serial += 1
                pending[serial] = key, stored.get(source)
                result = serial
            elif method == "raw" and pipe is control:
                result = stored.get(args[0])
            elif method == "finish":
                request = pending.pop(args[0], None)
                if request is None:
                    pipe.send(dict(path="spent"))
                    continue
                key, proposal = request
                try:
                    if db is None:
                        db = psycopg.connect(host="127.0.0.1", port=port, user="restart_writer",
                                             dbname="postgres", autocommit=True, connect_timeout=2,
                                             sslmode="disable", gssencmode="disable")
                    epoch, stamp, hit, value = db.execute(QUERY, select_args(key, proposal)).fetchone()
                    if value is None:
                        stored.pop(key, None)
                    else:
                        stored[key] = key, epoch, stamp, value
                    result = dict(path="validated" if hit else "sql", value=value)
                except psycopg.OperationalError:
                    if db is not None:
                        db.close()
                        db = None
                    result = dict(path="unavailable")
            else:
                result = dict(path="denied")
            pipe.send(result)
    finally:
        if db is not None:
            db.close()


class Client:
    def __init__(self, port):
        ctx = get_context("spawn")
        self.pipe, worker = ctx.Pipe()
        self.control, diagnostic = ctx.Pipe()
        self.process = ctx.Process(target=serve, args=(worker, diagnostic, port))
        self.process.start()
        worker.close()
        diagnostic.close()
        assert self.control.poll(8) and self.control.recv() == "ready"
        self.pipe.send(("raw", (1,)))
        assert self.pipe.poll(8) and self.pipe.recv() == dict(path="denied")

    def call(self, method, *args):
        channel = self.control if method in ("raw", "stop", "inject_key") else self.pipe
        channel.send((method, args))
        if method == "stop":
            return
        assert channel.poll(8), method
        return channel.recv()

    def close(self):
        try:
            if self.process.is_alive():
                self.call("stop")
                self.process.join(4)
        finally:
            if self.process.is_alive():
                self.process.kill()
                self.process.join()
            self.pipe.close()
            self.control.close()


def witness(lab):
    events = []
    counts = Counter()
    with ExitStack() as stack:
        winner = stack.enter_context(lab.connect("standby"))
        port = lab.ports["standby"]
        app = stack.enter_context(psycopg.connect(host="127.0.0.1", port=port, dbname="postgres",
                                                  user="restart_writer", autocommit=True))
        relay = Relay(port)
        stack.callback(relay.close)
        old = Client(relay.server_address[1])
        stack.callback(old.close)
        new = Client(port)
        stack.callback(new.close)

        def stage(client, key=1, source=None):
            if source is not None:
                return client.call("inject_key", key, source)
            return client.call("stage", key)

        def observe(label, client, expected, key=1, handle=None):
            if handle is None:
                handle = stage(client, key)
            actual = client.call("finish", handle)
            reference = winner.execute("SELECT v FROM restart.item WHERE k=%s", (key,)).fetchone()
            reference = reference[0] if reference else None
            assert actual["path"] == expected, (label, actual)
            if expected in ("sql", "validated"):
                assert actual["value"] == reference, (label, actual, reference)
            else:
                assert "value" not in actual
            counts[expected] += 1
            events.append(dict(schedule=label, key=key, reference=reference, reply=actual))
            return handle

        observe("cold old gateway", old, "sql")
        observe("old cache hit before retirement", old, "validated")
        observe("prime second key", old, "sql", 2)
        before_cut = stage(old)
        epoch = rotate(winner, 0)
        assert epoch == 2
        observe("retirement without second-key change", old, "sql", 2)
        established = relay.cut()
        assert established == 1
        put(app, 1, epoch, "successor")
        raw = old.call("raw", 1)
        assert raw[3] == "original" and old.process.is_alive()
        observe("old pending at cut, finished after new commit", old, "unavailable", handle=before_cut)
        observe("fresh old request after acknowledged commit", old, "unavailable")
        observe("successor can read during old partition", new, "sql")
        observe("successor cache hit", new, "validated")
        relay.restore()
        observe("old rejoins with retired proposal", old, "sql")
        observe("old fresh proposal on restored path", old, "validated")
        pending = stage(old)
        put(app, 1, epoch, "same-epoch-change")
        observe("same-epoch delayed proposal after update", old, "sql", handle=pending)
        observe("duplicate delivery", old, "spent", handle=pending)
        observe("unaffected key after same-epoch change", old, "validated", 2)
        observe("proposal from a different key", old, "sql", 1, stage(old, 1, 2))
        with app.transaction(force_rollback=True):
            put(app, 1, epoch, "discard")
            observe("uncommitted update on another session", old, "validated")
        observe("after rollback", old, "validated")
        delayed = stage(old)
        winner.execute("DELETE FROM restart.item WHERE k=1")
        observe("committed absence", new, "sql")
        winner.execute("INSERT INTO restart.item VALUES (1,'reinsert')")
        observe("old proposal after delete and reinsert", old, "sql", handle=delayed)
        observe("new incarnation", old, "validated")
        # Match epoch AND stamp to exercise the key comparison in isolation.
        for value in ("two-b", "two-c", "two-d", "two-e"):
            put(app, 2, epoch, value)
        observe("refresh other key to colliding version", old, "sql", 2)
        a, b = (old.call("raw", key) for key in (1, 2))
        assert a[1:3] == b[1:3] and a[3] != b[3], (a,b)
        observe("cross-key proposal with equal epoch and stamp", old, "sql", 1, stage(old, 1, 2))
        guards = winner.execute("SELECT k,stamp FROM restart.read_guard ORDER BY k").fetchall()
        plan = app.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + QUERY, select_args(1, a)).fetchone()[0]
        def nodes(node):
            yield node
            for child in node.get("Plans", []):
                yield from nodes(child)
        heap = [p["Actual Loops"] for p in nodes(plan[0]["Plan"]) if p.get("Relation Name") == "item"]
        assert heap == [0], heap
        return dict(events=events, outcomes=counts, severed_established_tcp_paths=established,
                    bypass_counterexample=dict(old_private_offer=raw, winner_after_commit="successor"),
                    final_guard_rows=guards, payload_scan_loops_for_validated_hit=heap,
                    checked_equal_stamp_proposals=[a,b])


def main():
    pg_bin = parse_pg_bin()
    with TemporaryDirectory() as tmp, PostgresLab(pg_bin, Path(tmp)/"db") as lab:
        with lab.connect("primary") as origin:
            origin.execute((HERE/"setup.sql").read_text())
            origin.execute((HERE/"guard.sql").read_text())
            origin.execute("INSERT INTO restart.authority VALUES (0,1)")
            origin.execute("INSERT INTO restart.item VALUES (1,'original'),(2,'other')")
            edge = flush_lsn(origin)
        lab.start_standby()
        lab.wait_replay(edge)
        cut = lab.isolate_standby()
        lab.stop_primary()
        assert lab.promote()["fork_lsn"] == cut
        print(json.dumps(witness(lab), indent=2))


if __name__ == "__main__":
    main()
