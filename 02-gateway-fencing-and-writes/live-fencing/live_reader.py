"""Boundary control: a database writer fence cannot revoke an isolated live cache reader."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

sys.dont_write_bytecode = True
import psycopg
from native import PostgresLab, flush_lsn, parse_pg_bin, Gateway, HERE, put, read, rotate



def main():
    pg_bin = parse_pg_bin()
    with TemporaryDirectory() as tmp, PostgresLab(pg_bin,Path(tmp)/"db") as lab:
        with lab.connect("primary") as p:
            p.execute((HERE/"setup.sql").read_text())
            p.execute("INSERT INTO restart.authority VALUES (0,1); INSERT INTO restart.item VALUES (1,'original')")
            end=flush_lsn(p)
        lab.start_standby()
        lab.wait_replay(end)
        cut=lab.isolate_standby()
        lab.stop_primary()
        assert lab.promote()["fork_lsn"] == cut
        with ExitStack() as st:
            admin=st.enter_context(lab.connect("standby"))
            app=st.enter_context(psycopg.connect(host="127.0.0.1",port=lab.ports["standby"],
                user="restart_writer",dbname="postgres",autocommit=True))
            old=Gateway(1)
            st.callback(old.stop)
            _,ticket=old.call("lookup",1)
            old.call("fill",1,ticket,read(app,1))
            previous=old.call("lookup",1)
            # Withhold every invalidation and retirement message to this still-live process.
            epoch=rotate(admin,0)
            new=Gateway(epoch)
            st.callback(new.stop)
            token=new.call("begin",1)
            val=put(app,1,epoch,"replacement")
            new.call("finish",1,token,val)
            after=old.call("lookup",1)
            oracle=read(app,1)
            assert previous==after and after[0]!=oracle and new.call("lookup",1)[0]==oracle
            print(json.dumps(dict(old_observation_before=previous,old_observation_after=after,
                 winner_sql_after_ack=oracle,new_gateway_after_ack=val,isolated_gateway_still_alive=old.proc.is_alive(),
                 withheld="application control messages; no physical network partition injected"),indent=2))


if __name__=="__main__":
    main()
