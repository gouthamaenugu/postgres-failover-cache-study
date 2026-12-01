"""Can an unrelated payload in the same group commit before the old transaction finishes?"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
from time import monotonic, sleep
from tempfile import TemporaryDirectory

import sys

sys.dont_write_bytecode = True
import psycopg

from native import PostgresLab, flush_lsn, parse_pg_bin, Gateway, HERE, blocked_by, expect_state, single


def test(lab, policy, outcome, group):
    first, second = group * 16, group * 16 + 1
    costs = Counter()
    def scalar(conn, label, query, args=()):
        costs[label] += 1
        return single(conn, query, args)

    with ExitStack() as stack:
        observer = stack.enter_context(lab.connect("standby"))
        controller = stack.enter_context(lab.connect("standby"))
        def writer():
            role = "plain_writer" if policy == "sql" else "restart_writer"
            conn = stack.enter_context(psycopg.connect(host="127.0.0.1",port=lab.ports["standby"],
                                        dbname="postgres",user=role,autocommit=True))
            conn.execute("SET statement_timeout='5s'")
            return conn
        old, new = writer(), writer()
        controller.execute("SET statement_timeout='8s'")
        def write(conn, key, epoch, value):
            if policy == "sql":
                return scalar(conn,"writer.plain_update","UPDATE restart.item SET v=%s WHERE k=%s RETURNING v",(value,key))
            return scalar(conn,"writer.guarded_call","SELECT restart.put(%s,%s,%s)",(key,epoch,value))
        def rotate(nowait):
            with controller.transaction():
                if nowait:
                    scalar(controller,"controller.try_lock",
                           "SELECT epoch FROM restart.authority WHERE grp=%s FOR UPDATE NOWAIT",(group,))
                return scalar(controller,"controller.advance_epoch",
                              "UPDATE restart.authority SET epoch=epoch+1 WHERE grp=%s RETURNING epoch",(group,))
        old.execute("BEGIN")
        write(old, first, 1, "pending")
        # The replacement starts SQL-only. Its quarantined worker obtains the durable
        # epoch once from its private controller, never by guessing a token on retry.
        if policy != "sql":
            bootstrap_epoch = scalar(controller,"controller.lookup_epoch",
                            "SELECT epoch FROM restart.authority WHERE grp=%s",(group,))
        else:
            bootstrap_epoch = None
        with ThreadPoolExecutor(max_workers=2) as pool:
            rotation = later_write = None
            refusal = None
            wait_chain = []
            early = True
            if policy == "queued":
                rotation = pool.submit(rotate, False)
                assert blocked_by(observer,controller.info.backend_pid,old.info.backend_pid)
                later_write = pool.submit(write,new,second,bootstrap_epoch,"new")
                # An actual ordinary write, rather than a lock probe. Do not
                # cancel it; observe its lock wait before releasing the old worker.
                deadline = monotonic() + 3
                while not later_write.done():
                    blockers = single(observer,"SELECT pg_blocking_pids(%s)",(new.info.backend_pid,))
                    if blockers:
                        names = {controller.info.backend_pid: "rotation", old.info.backend_pid: "old writer"}
                        wait_chain = [names.get(pid, "other") for pid in blockers]
                        early = False
                        break
                    if monotonic() > deadline:
                        raise RuntimeError("writer neither completed nor reported a database blocker")
                    sleep(.005)
                if early:
                    later_write.result()
            elif policy == "opportunistic":
                refusal = expect_state("55P03",lambda: rotate(True))
            if later_write is None:
                write(new,second,bootstrap_epoch,"new")
            before = [single(observer,"SELECT v FROM restart.item WHERE k=%s",(k,)) for k in (first,second)]
            assert before == ["base","new" if early else "base"]
            old.execute(outcome)
            if rotation:
                epoch = rotation.result(timeout=10)
                if not early:
                    try:
                        later_write.result(timeout=10)
                    except psycopg.Error as exc:
                        assert exc.sqlstate == "P0001"
                        refusal = exc.sqlstate
                        write(new,second,epoch,"new")
            elif policy == "opportunistic":
                epoch = rotate(True)
            expected = ["pending" if outcome == "COMMIT" else "base","new"]
            after = [single(observer,"SELECT v FROM restart.item WHERE k=%s",(k,)) for k in (first,second)]
            assert after == expected
            cache_reads = 0
            if policy != "sql":
                gw = Gateway(epoch)
                stack.callback(gw.stop)
                _, ticket = gw.call("lookup",first)
                seed = scalar(new,"foreground.refill","SELECT v FROM restart.item WHERE k=%s",(first,))
                gw.call("fill",first,ticket,seed)
                for _ in range(4):
                    assert gw.call("lookup",first)[0] == expected[0]
                    cache_reads += 1
            else:
                for _ in range(4):
                    assert scalar(new,"foreground.sql_read","SELECT v FROM restart.item WHERE k=%s",(first,)) == expected[0]
        return dict(policy=policy, old_outcome=outcome, before_old_resolution=before,
                    first_new_write_committed_before_old_resolution=early, after_resolution=after,
                    refusal=refusal, observed_writer_blockers=wait_chain, cache_reads=cache_reads, charged_sql_statements=dict(costs))


def main():
    pg_bin = parse_pg_bin()
    with TemporaryDirectory(prefix="restart-try-") as tmp, PostgresLab(pg_bin,Path(tmp)/"db") as lab:
        with lab.connect("primary") as p:
            p.execute((HERE/"setup.sql").read_text())
            p.execute("CREATE ROLE plain_writer LOGIN; GRANT USAGE ON SCHEMA restart TO plain_writer;"
                      "GRANT SELECT,UPDATE ON restart.item TO plain_writer")
            p.execute("INSERT INTO restart.authority SELECT i,1 FROM generate_series(0,5) g(i)")
            p.execute("INSERT INTO restart.item SELECT grp*16+i,'base' FROM restart.authority CROSS JOIN generate_series(0,1) g(i)")
            end=flush_lsn(p)
        lab.start_standby()
        lab.wait_replay(end)
        cut=lab.isolate_standby()
        lab.stop_primary()
        promotion=lab.promote()
        assert promotion["fork_lsn"] == cut
        rows=[]
        for resolution in ("COMMIT","ROLLBACK"):
            for policy in ("sql","queued","opportunistic"):
                rows.append(test(lab,policy,resolution,len(rows)))
        print(json.dumps(dict(promotion=promotion, rows=rows),indent=2))


if __name__ == "__main__":
    main()
