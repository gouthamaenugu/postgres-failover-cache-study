"""Crash a local gateway process with an admitted SQL worker on a physically promoted winner."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
import multiprocessing
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import psycopg

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from shared.handback import Handback
from shared.pg_lab import PostgresLab, flush_lsn, postgres_bin


def parse_pg_bin():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, help="PostgreSQL 18.7 bin directory (default PG_BIN)")
    return postgres_bin(parser.parse_args().pg_bin)


def worker(pipe, epoch):
    cache = Handback(epoch)
    pipe.send("ready")
    while True:
        method, args = pipe.recv()
        if method == "stop":
            return
        pipe.send(getattr(cache, method)(*args))


class Gateway:
    def __init__(self, epoch):
        ctx = multiprocessing.get_context("spawn")
        self.pipe, child = ctx.Pipe()
        self.proc = ctx.Process(target=worker, args=(child, epoch))
        self.proc.start()
        child.close()
        assert self.pipe.poll(10) and self.pipe.recv() == "ready"

    def call(self, method, *args):
        self.pipe.send((method, args))
        assert self.pipe.poll(5), method
        return self.pipe.recv()

    def stop(self, crash=False):
        if self.proc.is_alive():
            if crash:
                self.proc.kill()
            else:
                self.pipe.send(("stop", ()))
            self.proc.join(5)
        assert not self.proc.is_alive()
        self.pipe.close()


def single(conn, query, args=()):
    return conn.execute(query, args).fetchone()[0]


def read(conn, key):
    return single(conn, "SELECT v FROM restart.item WHERE k=%s", (key,))


def put(conn, key, epoch, value):
    return single(conn, "SELECT restart.put(%s,%s,%s)", (key, epoch, value))


def expect_state(state, op):
    try:
        op()
    except psycopg.Error as exc:
        assert exc.sqlstate == state, (exc.sqlstate, state)
        return exc.sqlstate
    raise AssertionError("expected " + state)


def rotate(conn, group):
    with conn.transaction():
        epoch = single(conn, "UPDATE restart.authority SET epoch=epoch+1 WHERE grp=%s RETURNING epoch", (group,))
        return epoch


def blocked_by(observer, waiter, holder):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        if single(observer, "SELECT %s = ANY(pg_blocking_pids(%s))", (holder, waiter)):
            return True
        sleep(.01)
    return False


def run_case(lab, group, mode):
    key = group * 16
    with ExitStack() as stack:
        ref = stack.enter_context(lab.connect("standby"))
        admin = stack.enter_context(lab.connect("standby"))
        admin.execute("SET statement_timeout='8s'")
        def writer():
            return stack.enter_context(psycopg.connect(host="127.0.0.1", port=lab.ports["standby"],
                                       user="restart_writer", dbname="postgres", autocommit=True))
        old_sql = writer()
        app = writer()
        old = Gateway(1)
        stack.callback(old.stop)
        _, late_fill = old.call("lookup", key)
        origin = read(app, key)
        old_ticket = old.call("begin", key)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        guarded = mode != "volatile"
        deferred = mode == "delayed_ticket"
        events = []
        if not deferred:
            old_sql.execute("BEGIN")
            if guarded:
                put(old_sql, key, 1, "old-worker")
            else:
                # Intentional negative control, a role with ordinary direct update.
                old_sql.execute("UPDATE restart.item SET v='old-worker' WHERE k=%s", (key,))
            events.append("old SQL worker changed uncommitted payload")
        old.stop(crash=True)
        assert old.proc.exitcode < 0
        events.append("old gateway killed; SQL worker connection survives")
        blocking_observed = False
        independent_commit = None
        if guarded and not deferred:
            pending = pool.submit(rotate, admin, group)
            blocking_observed = blocked_by(ref, admin.info.backend_pid, old_sql.info.backend_pid)
            assert blocking_observed
            assert read(app, key) == origin
            assert put(app, 1600, 1, "unrelated-" + mode) == "unrelated-" + mode
            independent_commit = read(ref, 1600)
            assert independent_commit == "unrelated-" + mode
            events += ["replacement blocked on old worker; affected read used SQL",
                       "unrelated group committed and independently read back before old outcome"]
            old_sql.execute("ROLLBACK" if mode == "rollback" else "COMMIT")
            epoch = pending.result(timeout=10)
        else:
            epoch = rotate(admin, group)
        assert epoch == 2
        new = Gateway(epoch)
        stack.callback(new.stop)
        _, ticket = new.call("lookup", key)
        seeded = read(app, key)
        new.call("fill", key, ticket, seeded)
        if not guarded:
            old_sql.execute("COMMIT")
        rejected = expect_state("P0001", lambda: put(old_sql, key, 1, "late")) if guarded else None
        new.call("finish", key, old_ticket, "old-worker")
        new.call("fill", key, late_fill, origin)
        cached = new.call("lookup", key)[0]
        truth = read(ref, key)
        assert (cached != truth) == (not guarded)
        if guarded:
            assert truth == ("old-worker" if mode == "commit" else origin)
        events.append("fresh winner read, old callback and fill delivered, cache checked against SQL")
        new_ticket = new.call("begin", key)
        assert new.call("lookup", key) == (None, None)
        stored = put(app, key, 2, "new-worker")
        new.call("finish", key, new_ticket, stored)
        new.call("fill", key, ticket, seeded)
        final = new.call("lookup", key)[0]
        assert final == read(ref, key) == "new-worker"
        return dict(mode=mode, gateway_killed=True, blocking_observed=blocking_observed,
                    unrelated_committed_value=independent_commit, late_admission_sqlstate=rejected,
                    seeded=seeded, cache_after_old_completion=cached, sql_reference=truth,
                    first_new_epoch_commit_readback=final, events=events)


def main():
    pg_bin = parse_pg_bin()
    layout = (HERE / "setup.sql").read_text()
    with TemporaryDirectory(prefix="restart-") as tmp, PostgresLab(pg_bin, Path(tmp) / "db") as lab:
        with lab.connect("primary") as conn:
            conn.execute(layout)
            conn.execute("INSERT INTO restart.authority SELECT grp,1 FROM unnest(ARRAY[0,1,2,3,100]) g(grp)")
            conn.execute("INSERT INTO restart.item SELECT grp*16,'original' FROM restart.authority")
            source_end = flush_lsn(conn)
        lab.start_standby()
        lab.wait_replay(source_end)
        cut = lab.isolate_standby()
        lab.stop_primary()
        promotion = lab.promote()
        assert promotion["fork_lsn"] == cut
        with lab.connect("standby") as admin:
            version = single(admin, "SHOW server_version")
            admin.execute("GRANT UPDATE ON restart.item TO restart_writer")
            cases = [run_case(lab, 0, "volatile")]
            admin.execute("REVOKE UPDATE ON restart.item FROM restart_writer")
            with psycopg.connect(host="127.0.0.1",port=lab.ports["standby"],dbname="postgres",
                                 user="restart_writer",autocommit=True) as ordinary:
                bypass = expect_state("42501", lambda: ordinary.execute("UPDATE restart.item SET v='direct' WHERE k=16"))
                authority_bypass = expect_state("42501", lambda: ordinary.execute("UPDATE restart.authority SET epoch=3 WHERE grp=1"))
            for group, mode in enumerate(("commit", "rollback", "delayed_ticket"), 1):
                cases.append(run_case(lab, group, mode))
        print(json.dumps(dict(postgres=version, promotion=promotion, cases=cases, direct_update=bypass,
              direct_epoch_update=authority_bypass, helper_sha256={p.name:sha256(p.read_bytes()).hexdigest()
              for p in (HERE.parents[1] / "shared" / name for name in ("pg_lab.py", "handback.py"))}),indent=2))


if __name__ == "__main__":
    main()
