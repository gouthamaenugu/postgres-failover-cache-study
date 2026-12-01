"""A single mandatory client-facing endpoint chooses among two private cache workers."""
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
import json
from multiprocessing import get_context
from multiprocessing.connection import wait
from pathlib import Path
from tempfile import TemporaryDirectory

import sys

sys.dont_write_bytecode = True
import psycopg

from native import Gateway, HERE, PostgresLab, flush_lsn, parse_pg_bin, put, rotate


@dataclass(frozen=True)
class Proposal:
    key: int
    route: int | None
    generation: int
    payload: str | None


class Endpoint:
    def __init__(self, app, admin, stack):
        self.db = app
        self.admin = admin
        self.stack = stack
        self.active = None
        self.routes = {}
        self.gen = Counter()
        self.requests = {}
        self.serial = 0
        self.cost = Counter()
        self.attach(1)

    def attach(self, epoch):
        gateway = Gateway(epoch)
        self.stack.callback(gateway.stop)
        self.routes[epoch] = gateway
        self.active = epoch

    def transfer(self, lose_ack=False):
        # Stop admissions before sending the durable transfer. An error leaves the gate closed.
        self.active = None
        epoch = rotate(self.admin, 0)
        self.cost["authority_updates"] += 1
        if not lose_ack:
            self.attach(epoch)

    def stage(self, key, route=None):
        self.serial += 1
        origin = self.active if route is None else route
        value = None
        if self.active is not None:
            value, _ = self.routes[origin].call("lookup", key)
            self.cost["worker_lookup"] += 1
        self.requests[self.serial] = Proposal(key, origin, self.gen[key], value)
        return self.serial

    def finish(self, request):
        proposal = self.requests.pop(request, None)
        if proposal is None:
            return ["spent"]
        if self.active is None:
            return ["unavailable"]
        key = proposal.key
        if (proposal.route == self.active and proposal.generation == self.gen[key]
                and proposal.payload is not None):
            return ["cache", proposal.payload]
        row = self.db.execute("SELECT v FROM restart.item WHERE k=%s", (key,)).fetchone()
        self.cost["winner_payload_select"] += 1
        if row is None:
            return ["sql", None]
        value = row[0]
        owner = self.routes[self.active]
        _, ticket = owner.call("lookup", key)
        owner.call("fill", key, ticket, value)
        self.cost.update(worker_lookup=1, worker_fill=1)
        return ["sql", value]

    def change(self, key, value, action="put"):
        if self.active is None:
            return ["unavailable"]
        self.gen[key] += 1
        owner = self.routes[self.active]
        ticket = owner.call("begin", key)
        self.cost["worker_begin"] += 1
        try:
            with self.db.transaction(force_rollback=action == "abort"):
                if action in ("put", "abort"):
                    stored = put(self.db, key, self.active, value)
                else:
                    # Test-only mutation under the same stored-function epoch guard.
                    stored = self.db.execute("SELECT restart.membership(%s,%s,%s)",
                                             (key, self.active, value)).fetchone()[0]
                self.cost["guarded_mutation"] += 1
        except psycopg.Error:
            self.active = None
            raise
        owner.call("finish", key, ticket, None if action == "abort" else stored)
        self.cost["worker_finish"] += 1
        return ["rollback"] if action == "abort" else ["commit", stored]


def run_endpoint(public, control, port):
    connection = dict(host="127.0.0.1", port=port, dbname="postgres", autocommit=True)
    with ExitStack() as stack:
        app = stack.enter_context(psycopg.connect(**connection, user="restart_writer"))
        admin = stack.enter_context(psycopg.connect(**connection, user="study"))
        gate = Endpoint(app, admin, stack)
        control.send("ready")
        while True:
            pipe = wait((public, control))[0]
            method, args = pipe.recv()
            if pipe is public:
                if method == "stage" and len(args) == 1:
                    result = gate.stage(*args)
                elif method == "finish" and len(args) == 1:
                    result = gate.finish(*args)
                elif method == "change":
                    result = gate.change(*args)
                else:
                    result = ["denied"]
            elif method == "stop":
                return
            elif method == "raw":
                result = gate.routes[args[0]].call("lookup", args[1])
            elif method == "inject_route":
                result = gate.stage(*args)
            elif method == "transfer":
                result = gate.transfer(*args)
            elif method == "cost":
                result = dict(gate.cost)
            else:
                raise ValueError(method)
            pipe.send(result)


def witness(lab):
    ctx = get_context("spawn")
    pipe, child = ctx.Pipe()
    control, private_child = ctx.Pipe()
    proc = ctx.Process(target=run_endpoint, args=(child, private_child, lab.ports["standby"]))
    proc.start()
    child.close()
    private_child.close()
    records = []
    def call(method, *args):
        channel = control if method in ("cost", "raw", "transfer", "inject_route") else pipe
        channel.send((method, args))
        assert channel.poll(8), method
        return channel.recv()
    try:
        assert control.poll(10) and control.recv() == "ready"
        pipe.send(("raw", (1,1)))
        assert pipe.poll(5) and pipe.recv() == ["denied"]
        with lab.connect("standby") as ref:
            def observe(label, path, key=1, route=None, request=None):
                if request is None:
                    request = call("stage", key) if route is None else call("inject_route", key, route)
                response = call("finish", request)
                row = ref.execute("SELECT v FROM restart.item WHERE k=%s", (key,)).fetchone()
                expected = row[0] if row else None
                assert response == ([path, expected] if path in ("cache","sql") else [path])
                records.append(dict(schedule=label, reply=response, sql_reference=expected))
                return request

            observe("old cold", "sql")
            observe("old hit", "cache")
            pending = call("stage", 1)
            call("transfer")
            assert call("change", 1, "successor") == ["commit", "successor"]
            stale, _ = call("raw", 1, 1)
            assert stale == "original"
            observe("old delayed response after new commit", "sql", request=pending)
            observe("fresh request routed to old after new commit", "sql", route=1)
            observe("duplicate delayed response", "spent", request=pending)
            before = call("cost")["winner_payload_select"]
            observe("current owner fast hit", "cache")
            assert call("cost")["winner_payload_select"] == before
            held = call("stage", 1)
            observe("prime unaffected key", "sql", key=2)
            other = call("stage", 2)
            assert call("change", 1, "same-owner") == ["commit", "same-owner"]
            observe("same-owner delayed response across commit", "sql", request=held)
            observe("unaffected key across same commit", "cache", key=2, request=other)
            held = call("stage", 1)
            assert call("change", 1, "discard", "abort") == ["rollback"]
            observe("delayed before rollback", "sql", request=held)
            held = call("stage", 1)
            assert call("change", 1, None, "membership") == ["commit", None]
            observe("deleted", "sql")
            assert call("change", 1, "new-incarnation", "membership") == ["commit","new-incarnation"]
            observe("before delete and reinsert", "sql", request=held)
            observe("reinsert handback", "cache")
            held = call("stage", 1)
            call("transfer", True)
            observe("lost transfer acknowledgement", "unavailable", request=held)
            assert call("change", 1, "invalid") == ["unavailable"]
            assert ref.execute("SELECT epoch FROM restart.authority").fetchone()[0] == 3
            return dict(events=records, costs=call("cost"), bypass_counterexample=stale,
                        writer_after_lost_ack="unavailable", winner_epoch_after_lost_ack=3)
    finally:
        control.send(("stop", ()))
        proc.join(8)
        pipe.close()
        control.close()
        assert proc.exitcode == 0


def main():
    pg_bin = parse_pg_bin()
    with TemporaryDirectory() as tmp, PostgresLab(pg_bin, Path(tmp)/"db") as lab:
        with lab.connect("primary") as origin:
            origin.execute((HERE/"setup.sql").read_text())
            origin.execute((Path(__file__).parent/"membership.sql").read_text())
            origin.execute("INSERT INTO restart.authority VALUES (0,1)")
            origin.execute("INSERT INTO restart.item VALUES (1,'original'), (2,'other')")
            edge = flush_lsn(origin)
        lab.start_standby()
        lab.wait_replay(edge)
        cut = lab.isolate_standby()
        lab.stop_primary()
        assert lab.promote()["fork_lsn"] == cut
        print(json.dumps(witness(lab), indent=2))


if __name__ == "__main__":
    main()
