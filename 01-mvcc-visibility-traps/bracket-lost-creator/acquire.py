"""Acquire two bracket witnesses on one private primary/standby pair. No service timing."""
import argparse
import base64
import hashlib
import json
import os
import shutil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import zlib

from psycopg import sql

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from shared.pg_lab import PostgresLab, insert_lsn, lsn_int, lsn_text, postgres_bin, read_survivor_wal, scalar

BACKEND = "dfd5d104cb97ff9021950e667ce64ba72a5a696f74abe2d8290564b31a773e72"
LOCKED = "a9e54d931b8f166b2c9391e74a8d4b4e95068bad2f532b437c45a2c447e20ae8"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def copy_row(c, key):
    k, status, value, block, offset, xmin, xmax, relation, locked = c.execute(
        "SELECT * FROM r14.capture('public.items', %s::int[])",([key],)).fetchone()
    assert status=="copied" and locked and k==key
    return dict(key=k,value=value,block=block,offset=offset,xmin=xmin,xmax=xmax,relation=relation)


def lookup(c,key):
    return [v for v, in c.execute("SELECT i.value FROM ONLY public.items i WHERE i.id OPERATOR(pg_catalog.=) %s::pg_catalog.int4",(key,))]


def window(path,start,end,segbytes):
    result = []
    for n in range(start//segbytes,(end-1)//segbytes+1):
        per_log = 2**32//segbytes
        name = f"00000001{n//per_log:08X}{n%per_log:08X}"
        file = path/name
        offset = max(0,start-n*segbytes)//8192*8192
        stop = min(end-n*segbytes,segbytes)
        with file.open("rb") as f:
            header = f.read(8192)
            f.seek(offset)
            raw = f.read(stop-offset)
            assert len(raw)==stop-offset
        def blob(value):
            return base64.b64encode(zlib.compress(value,9)).decode("ascii")
        result.append(dict(name=name,offset=offset,header=blob(header),span=blob(raw),bytes=len(raw),sha256=sha(raw)))
    return result


def collect(root, pg_bin, locked, allow_unpinned):
    backend_hash = sha((pg_bin / "postgres").read_bytes())
    locked_hash = sha(locked.read_bytes())
    if not allow_unpinned and (backend_hash, locked_hash) != (BACKEND, LOCKED):
        raise ValueError("Rebuilt binaries require --allow-unpinned-binary")
    module = Path("/opt/pgext/locked.so")
    if locked.resolve() != module:
        # A local build may be in a personal directory. Register a temporary copy.
        module = root / "locked.so"
        shutil.copyfile(locked, module)
    with PostgresLab(pg_bin,root/"pg") as lab:
        with lab.connect("primary") as c:
            c.execute("CREATE ROLE r14_reader LOGIN; CREATE ROLE r14_writer LOGIN; CREATE TABLE public.items(id int PRIMARY KEY,value text NOT NULL); CREATE TABLE marker(id integer); CREATE SCHEMA r14; REVOKE ALL ON SCHEMA r14 FROM PUBLIC")
            c.execute("INSERT INTO items SELECT i,repeat('x',150) FROM generate_series(1,500) AS i")
            c.execute("GRANT SELECT ON items TO r14_reader; GRANT SELECT,INSERT,UPDATE,DELETE ON items TO r14_writer")
            c.execute(sql.SQL("""CREATE FUNCTION r14.capture(regclass,int[]) RETURNS TABLE(k int,status text,val text,blk bigint,offno int,rawxmin bigint,rawxmax bigint,rel text,locked bool) AS {},'receipt_capture' LANGUAGE C STABLE STRICT PARALLEL UNSAFE""").format(sql.Literal(str(module))))
            c.execute("REVOKE ALL ON FUNCTION r14.capture(regclass,int[]) FROM PUBLIC")
        lab.start_standby()
        with lab.connect("primary") as c, lab.connect("primary") as writer, lab.connect("primary") as marker, lab.connect("primary") as reader, lab.connect("standby") as s:
            writer.execute("SET ROLE r14_writer")
            reader.execute("SET ROLE r14_reader")
            floor=insert_lsn(c)
            with c.transaction():
                c.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY")
                low=insert_lsn(c)
                stale=copy_row(c,1)
                stale_source=lookup(reader,1)
                update_xid=int(scalar(writer,"UPDATE items SET value='updated' WHERE id=1 RETURNING pg_current_xact_id()::text"))
                high=insert_lsn(c)
            writer.execute("BEGIN")
            create_xid=int(scalar(writer,"INSERT INTO items VALUES (991,'source-visible') RETURNING pg_current_xact_id()::text"))
            # Commit on an unrelated relation flushes the earlier uncommitted heap insertion.
            marker.execute("INSERT INTO marker VALUES (14)")
            lab.wait_replay(scalar(marker,"SELECT pg_current_wal_flush_lsn()"))
            with c.transaction():
                c.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY")
                opened=insert_lsn(c)
                cut=lab.isolate_standby()
                # The creating transaction is still open at the cut and at the opening sample.
                writer.execute("COMMIT")
                lost=copy_row(c,991)
                lost_source=lookup(reader,991)
                closed=insert_lsn(c)
            # A harmless commit flushes the captured upper end if a prior hint generated WAL.
            marker.execute("INSERT INTO marker VALUES (15)")
            records=read_survivor_wal(s,floor,cut)
            span_end=closed
            suffix=[dict(start=lsn_int(start),end=lsn_int(end),xid=int(xid),rmgr=rm,type=typ) for start,end,xid,rm,typ in c.execute(
                "SELECT start_lsn,end_lsn,xid,resource_manager,record_type FROM pg_get_wal_records_info(%s::pg_lsn,%s::pg_lsn) ORDER BY start_lsn",(lsn_text(cut),lsn_text(span_end)))]
            segbytes=int(scalar(c,"SELECT pg_size_bytes(current_setting('wal_segment_size'))"))
            both=window(lab.primary_dir/"pg_wal",floor,cut,segbytes)
            winner=window(lab.standby_dir/"pg_wal",floor,cut,segbytes)
            # The winner's first partial page may have a different segment header on other platforms.
            assert [(e["name"],e["sha256"]) for e in both]==[(e["name"],e["sha256"]) for e in winner]
            primary=window(lab.primary_dir/"pg_wal",floor,span_end,segbytes)
        lab.stop_primary()
        promotion=lab.promote()
        with lab.connect("standby") as promoted:
            promoted.execute("SET ROLE r14_reader")
            answers={str(k):lookup(promoted,k) for k in (1,991)}
        return dict(postgres=backend_hash,locked=locked_hash,segment_size=segbytes,floor=floor,cut=cut,promotion=promotion,
                    inside=dict(receipt=stale,source=stale_source,lo=low,hi=high,modifier=update_xid),
                    creator=dict(receipt=lost,source=lost_source,lo=opened,hi=closed,xid=create_xid),
                    answers=answers,records=records,suffix=suffix,winning_bytes=winner,source_bytes=primary)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, help="default PG_BIN")
    parser.add_argument("--locked", type=Path, default=os.environ.get("LOCKED_SO") or Path(os.environ.get("PGEXT_DIR", "/opt/pgext")) / "locked.so")
    parser.add_argument("--allow-unpinned-binary", action="store_true")
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    if options.output.exists():
        raise FileExistsError(options.output)
    with TemporaryDirectory(prefix="pg-bracket-", dir="/tmp") as tmp:
        observed = collect(Path(tmp), postgres_bin(options.pg_bin), options.locked, options.allow_unpinned_binary)
    with options.output.open("x") as out:
        out.write(json.dumps(observed, indent=2) + "\n")


if __name__ == "__main__":
    main()
