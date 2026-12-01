"""Read-only source dependencies, one new disposable PG18.7 primary per invocation."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))


def lsn_int(text):
    high, low = text.split("/")
    return (int(high, 16) << 32) + int(low, 16)

POINT = "SELECT id,value,ctid::text,xmin::text,xmax::text FROM items WHERE id=%s"
GATED = POINT + " AND public.await_projection(id)"
DDL = """
CREATE TABLE items(id int PRIMARY KEY,value text NOT NULL, pad text NOT NULL);
ALTER TABLE items ALTER COLUMN pad SET STORAGE PLAIN;
INSERT INTO items VALUES (1,'old',repeat('a',4500)), (2,'control',repeat('b',4500));
ALTER TABLE items ENABLE ROW LEVEL SECURITY;
CREATE POLICY readable ON items FOR SELECT USING (true);
CREATE POLICY editable ON items FOR UPDATE USING (id=1) WITH CHECK (id=1);
CREATE POLICY removable ON items FOR DELETE USING (id=1);
GRANT SELECT,UPDATE(value),DELETE ON items TO boundary_actor;
"""


def row(conn, key, query=POINT):
    r = conn.execute(query, (key,)).fetchone()
    return dict(zip(("id", "value", "tid", "xmin", "raw"), r)) if r else None


def head(conn):
    from shared.pg_lab import scalar
    return scalar(conn, "SELECT pg_current_wal_insert_lsn()::text")


def page(conn, block, offset):
    sql = """
    SELECT lp,lp_flags,lp_off,t_xmin::text,t_xmax::text,t_ctid::text,
           t_infomask,t_infomask2,f.raw_flags,f.combined_flags
    FROM heap_page_items(get_raw_page('items',%s))
    LEFT JOIN LATERAL heap_tuple_infomask_flags(t_infomask,t_infomask2) f ON true
    WHERE lp=%s
    """
    names = ("lp","flags","byte_offset","xmin","raw","forward","mask","mask2","bits","combined")
    result = dict(zip(names, conn.execute(sql, (block, offset)).fetchone()))
    if "HEAP_XMAX_IS_MULTI" in (result["bits"] or []):
        result["members"] = conn.execute(
            "SELECT xid::text,mode FROM pg_get_multixact_members(%s::xid) ORDER BY xid::text,mode",
            (result["raw"],)).fetchall()
    return result


def wait_for(conn, waiter, holder):
    until = time.monotonic() + 5
    while time.monotonic() < until:
        rows = conn.execute("""
            SELECT wait_event_type,wait_event,pg_blocking_pids(pid)
            FROM pg_stat_activity WHERE pid=%s
            """, (waiter.info.backend_pid,)).fetchone()
        if holder.info.backend_pid in rows[2]:
            return dict(waiter=waiter.info.backend_pid, holder=holder.info.backend_pid,
                        wait_type=rows[0], event=rows[1])
        time.sleep(0.01)
    raise RuntimeError("Did not observe prescribed wait")


def inspect_wal(conn, start, end):
    fields = "start_lsn::text AS start,end_lsn::text AS finish,xid::text,resource_manager,record_type"
    def records(query):
        return [r[0] for r in conn.execute(
            "SELECT to_json(q) FROM (" + query + ") q", (start,end))]
    blocks = records(f"""SELECT {fields},relblocknumber AS block, description FROM
        pg_get_wal_block_info(%s,%s,false) WHERE relforknumber=0
        AND reldatabase=(SELECT oid FROM pg_database WHERE datname=current_database())
        AND relfilenode=pg_relation_filenode('items'::regclass) ORDER BY start_lsn,block_id""")
    xacts = records(f"""SELECT {fields} FROM pg_get_wal_records_info(%s,%s)
                        WHERE resource_manager='Transaction' ORDER BY start_lsn""")
    return dict(heap=blocks, xacts=xacts)


def exercise(lab, schema, operation, outcome, d):
    from shared.pg_lab import scalar
    with ExitStack() as stack:
        observe, a, b, c, receipt, held = [stack.enter_context(lab.connect("primary")) for _ in range(6)]
        observe.execute(f"CREATE SCHEMA {schema}")
        observe.execute(f"GRANT USAGE ON SCHEMA {schema} TO boundary_actor")
        for conn in (observe,a,b,c,receipt,held):
            conn.execute(f"SET search_path={schema},public")
            conn.execute("SET statement_timeout='10s'")
            conn.execute("SET enable_seqscan=off")
            conn.execute("SET enable_bitmapscan=off")
        observe.execute(DDL)
        observe.execute("VACUUM (FREEZE,ANALYZE) items")
        for writer in (a,b,c):
            writer.execute("SET ROLE boundary_actor")
        d["control_write_rows"] = a.execute("UPDATE items SET value='forbidden' WHERE id=2").rowcount
        for conn in (receipt,held):
            conn.execute("SET default_transaction_read_only=on")
            conn.execute("SET default_transaction_isolation='read committed'")
        plan = "EXPLAIN (VERBOSE,FORMAT JSON,COSTS OFF) "
        d["plans"] = {name: held.execute(plan + sql, (1,)).fetchone()[0][0]['Plan']
                      for name, sql in (("gated",GATED),("plain",POINT))}
        original = d["original"] = row(receipt,1)
        d["control_before"] = row(receipt,2)
        block, offset = map(int, original["tid"].strip("()").split(","))
        d["start"] = head(observe)
        a.execute("BEGIN")
        d["writer_xid"] = scalar(a, "SELECT pg_current_xact_id()::text")
        if operation != "single_delete":
            b.execute("BEGIN")
            for actor in (a,b):
                actor.execute("SELECT id FROM items WHERE id=1 FOR KEY SHARE").fetchall()
            d["other_locker_xid"] = scalar(b, "SELECT pg_current_xact_id()::text")
            d["two_lockers"] = page(observe, block, offset)
            d["lock_only_read"] = row(receipt,1)
        with ThreadPoolExecutor(1) as worker:
            if operation == "update":
                a.execute("SELECT id FROM items WHERE id=1 FOR NO KEY UPDATE")
                d["upgrade"] = page(observe, block, offset)
                assert a.execute("UPDATE items SET value='new' WHERE id=1").rowcount == 1
            elif operation == "single_delete":
                assert a.execute("DELETE FROM items WHERE id=1").rowcount == 1
            else:
                # DELETE conflicts with the other key-share locker; record that wait.
                future = worker.submit(a.execute, "DELETE FROM items WHERE id=1")
                d["delete_wait"] = wait_for(observe, a, b)
                b.execute("COMMIT")
                assert future.result().rowcount == 1
            d["L"] = head(receipt)
            d["pending_read"] = row(receipt,1)
            d["U"] = head(receipt)
            d["pending_header"] = page(observe, block, offset)
            observe.execute("SELECT pg_advisory_lock(4001)")
            future = worker.submit(row, held, 1, GATED)
            try:
                d["projection_wait"] = wait_for(observe, held, observe)
                d["pin_count"] = scalar(observe, """
                    SELECT pinning_backends FROM pg_buffercache
                    WHERE relfilenode=pg_relation_filenode('items'::regclass)
                      AND reldatabase=(SELECT oid FROM pg_database WHERE datname=current_database())
                      AND relforknumber=0 AND relblocknumber=%s""", (block,))
                if operation == "update":
                    c.execute("BEGIN")
                    c.execute("SELECT id FROM items WHERE id=1 FOR KEY SHARE")
                    d["extra_locker_xid"] = scalar(c, "SELECT pg_current_xact_id()::text")
                    d["expanded_header"] = page(observe, block, offset)
                a.execute(outcome)
                # Drive the ordinary visibility/hint path while the old slot is pinned.
                d["fresh_after_finish"] = row(receipt,1)
                d["header_while_pinned"] = page(observe, block, offset)
            finally:
                observe.execute("SELECT pg_advisory_unlock(4001)")
            d["pinned_projection"] = future.result()
        if operation == "update":
            b.execute("COMMIT")
            c.execute("COMMIT")
        d["control_after"] = row(receipt,2)
        # Force preceding ABORT WAL durable as well, without touching the target.
        observe.execute("INSERT INTO public.flush_marker VALUES (1)")
        end = d["end"] = scalar(observe, "SELECT pg_current_wal_flush_lsn()::text")
        d["wal"] = inspect_wal(observe, d["start"], end)


def verify(d):
    old = d["original"]
    op, outcome = d["operation"], d["outcome"]
    assert d["plans"]["plain"]["Node Type"] == d["plans"]["gated"]["Node Type"] == "Index Scan"
    assert 'await_projection' in d["plans"]["gated"]["Filter"]
    assert d["projection_wait"]["event"] == "advisory" and d["pin_count"] >= 1
    ctrl = d["control_before"]
    assert d["control_write_rows"] == 0 and ctrl == d["control_after"] and ctrl["raw"] == "0"
    subject_block = int(old["tid"].split(",")[0][1:])
    ctrl_block = int(ctrl["tid"].split(",")[0][1:])
    assert subject_block != ctrl_block
    assert all(r["block"] != ctrl_block for r in d["wal"]["heap"])
    x = d["writer_xid"]
    if op != "single_delete":
        h = d["two_lockers"]
        assert set(tuple(m) for m in h["members"]) == {(x,"keysh"),(d["other_locker_xid"],"keysh")}
        assert d["lock_only_read"]["raw"] == h["raw"] != "0"
    p = d["pending_header"]
    if op == "update":
        assert [x,"fornokeyupd"] in [list(m) for m in d["upgrade"]["members"]]
        for hdr in (p,d["expanded_header"]):
            assert [x,"nokeyupd"] in [list(m) for m in hdr["members"]]
        assert d["expanded_header"]["raw"] != p["raw"]
    elif op == "delete":
        assert d["delete_wait"]["wait_type"] == "Lock"
        assert [x,"upd"] in [list(m) for m in p["members"]]
    else:
        assert p["raw"] == x and "members" not in p
        hint = "HEAP_XMAX_COMMITTED" if outcome == "COMMIT" else "HEAP_XMAX_INVALID"
        assert hint not in p["bits"] and hint in d["header_while_pinned"]["bits"]
    mutations = [r for r in d['wal']['heap'] if r['xid'] == x and r['block'] == subject_block
                 and ('UPDATE' in r['record_type'] if op == 'update' else r['record_type'] == 'DELETE')
                 and r['resource_manager'] == 'Heap']
    assert mutations and all(lsn_int(r["finish"]) <= lsn_int(d["L"]) for r in mutations)
    terminal = "COMMIT" if outcome == "COMMIT" else "ABORT"
    assert any(r["record_type"] == terminal and r["xid"] == x and lsn_int(r["start"]) >= lsn_int(d["U"])
               for r in d["wal"]["xacts"])
    for label, header in (("pending_read",p),("pinned_projection",d["header_while_pinned"])):
        read = d[label]
        assert [read[k] for k in ("value","xmin","tid")] == [old[k] for k in ("value","xmin","tid")]
        assert read["raw"] == header["raw"] != "0", (label,read,header)
    fresh = d["fresh_after_finish"]
    if outcome == "ROLLBACK":
        assert fresh["tid"] == old["tid"] and fresh["value"] == "old"
    elif op == "update":
        assert fresh["tid"] != old["tid"] and fresh["value"] == "new"
    else:
        assert fresh is None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", nargs="?", type=Path, const=HERE / "observations.json")
    parser.add_argument("--pg-bin", type=Path, help="default PG_BIN")
    parser.add_argument("--output", type=Path, help="default stdout")
    parser.add_argument("--pg-src", type=Path, default=os.environ.get("PG_SRC"),
                        help="optional configured PostgreSQL source tree for source hashes")
    args = parser.parse_args()
    if args.check:
        data = json.loads(args.check.read_text())
        assert data['verified'] and len(data['cases']) == 6
        assert {(r['operation'],r['outcome']) for r in data['cases']} == {
            (o,t) for o in ('update','delete','single_delete') for t in ('COMMIT','ROLLBACK')}
        for d in data['cases']:
            verify(d)
        print("Six archived schedules verified.")
        return
    from shared.pg_lab import PostgresLab, postgres_bin, scalar
    pg = postgres_bin(args.pg_bin)
    files = {"pg18/bin/postgres": pg / "postgres", "observe.py": Path(__file__)}
    if args.pg_src:
        for name in ('backend/access/heap/heapam.c','backend/access/heap/heapam_handler.c',
        'backend/access/heap/heapam_visibility.c','backend/access/heap/pruneheap.c',
        'backend/access/transam/xlog.c','backend/access/transam/multixact.c','backend/executor/execTuples.c',
        'backend/access/common/heaptuple.c','backend/storage/buffer/README','include/access/htup_details.h',
        'include/executor/execScan.h','include/access/multixact.h','backend/access/transam/xlogfuncs.c',
        'backend/utils/time/snapmgr.c'):
            files["postgresql-18.7/src/" + name] = args.pg_src / "src" / name
    data = dict(cases=[], sha256={label: hashlib.sha256(path.read_bytes()).hexdigest()
                                 for label, path in files.items()})
    with tempfile.TemporaryDirectory() as tmp, PostgresLab(pg, Path(tmp)/'pg') as lab:
        with lab.connect("primary") as conn:
            data["version"] = scalar(conn, "SELECT version()")
            assert conn.info.server_version == 180007
            conn.execute("""CREATE EXTENSION pg_buffercache; CREATE ROLE boundary_actor;
              CREATE TABLE flush_marker(id int);
              CREATE FUNCTION await_projection(k int) RETURNS boolean LANGUAGE plpgsql VOLATILE AS $$
              BEGIN PERFORM pg_advisory_xact_lock(4000+k); RETURN true; END $$""")
        for op in ("update","delete","single_delete"):
            for outcome in ("COMMIT","ROLLBACK"):
                d = dict(operation=op, outcome=outcome)
                data["cases"].append(d)
                exercise(lab, op + "_" + outcome.lower(), op, outcome, d)
        for d in data['cases']:
            verify(d)
    data['verified'] = True
    rendered = json.dumps(data, indent=2) + "\n"
    if args.output:
        args.output.write_text(rendered)
    else:
        sys.stdout.write(rendered)


if __name__ == "__main__":
    main()
