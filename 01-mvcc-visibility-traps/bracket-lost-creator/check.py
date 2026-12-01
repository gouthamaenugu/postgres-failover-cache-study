"""Replay the two recorded bracket counterexamples, including stock decode of both WAL sources."""
import base64
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import zlib

def number(lsn):
    high,low=lsn.split("/")
    return (int(high,16)<<32)+int(low,16)

def ls(value):
    return f"{value>>32:X}/{value&0xffffffff:X}"

def raw(blob):
    return zlib.decompress(base64.b64decode(blob))

def decode(record, origin, last, exe):
    with TemporaryDirectory() as name:
        directory=Path(name)
        for e in record[origin]:
            assert re.fullmatch(r"00000001[0-9A-F]{16}",e["name"])
            span=raw(e["span"])
            assert len(span)==e["bytes"] and sha256(span).hexdigest()==e["sha256"]
            with (directory/e["name"]).open("wb") as file:
                file.truncate(record["segment_size"])
                file.write(raw(e["header"]))
                file.seek(e["offset"])
                file.write(span)
        cmd=[exe,"-p",directory,"-t","1","-s",ls(record["floor"]),"-e",ls(last),"-b"]
        dump=subprocess.check_output(cmd,text=True)
    starts=[]
    blocks=[]
    for line in dump.splitlines():
        if line.startswith("rmgr:"):
            m=re.search(r"rmgr:\s*(\w+).*?tx:\s*(\d+), lsn: ([\dA-F/]+), prev [\dA-F/]+, desc: (\w+)",line)
            assert m,line
            rm,xid,position,kind=m.groups()
            starts.append((number(position),int(xid),rm,kind))
        elif "blkref #" in line:
            m=re.search(r"rel ([\d/]+) fork (\w+) blk (\d+)",line)
            blocks.append((starts[-1][0],m[1],m[2],int(m[3])))
    return starts,blocks

def verify(d,exe):
    cut=d["cut"]
    p=d["promotion"]
    assert p["origin_tli"]==1 and p["target_tli"]==2
    assert cut==p["ancestor_end"]==p["fork_lsn"]==p["replay_end"]==number(p["history"].split()[1])
    winner={e["name"]:e for e in d["winning_bytes"]}
    for e in d["source_bytes"]:
        if e["name"] in winner:
            old=winner[e["name"]]
            assert e["offset"]==old["offset"] and raw(e["span"])[:old["bytes"]]==raw(old["span"])
    a,b=d["inside"],d["creator"]
    chain=d["records"]["records"]
    tags=d["records"]["blocks"]
    tuples=lambda rs:[(r["start"],r["xid"],r["rmgr"],r["type"].split("+")[0]) for r in rs]
    decoded,blocks=decode(d,"winning_bytes",cut,exe)
    source,source_blocks=decode(d,"source_bytes",b["hi"],exe)
    # PostgreSQL spells the information flags after the record type differently in the views.
    assert tuples(chain)==decoded and tuples(chain+d["suffix"])==source
    assert Counter((t[0],t[1],t[3]) for t in blocks if t[2]=="main")==Counter((t["start"],t["relation"],t["block"]) for t in tags if t["fork"]==0)
    assert chain[-1]["end"]==cut and d["suffix"][0]["start"]>=cut
    for receipt in [a,b]:
        r=receipt["receipt"]
        assert r["xmax"]==0 and receipt["source"]==[r["value"]]
    def bound(r):
        return max((t["end"] for t in tags if t["relation"]==r["relation"] and t["fork"]==0 and t["block"]==r["block"]), default=0)
    ar,br=a["receipt"],b["receipt"]
    assert br["xmin"]==b["xid"]
    assert a["source"]!=d["answers"]["1"]==["updated"]
    assert b["source"]==["source-visible"] and d["answers"]["991"]==[]
    def event(rs,xid,rm,kinds):
        hits=[r for r in rs if r["xid"]==xid and r["rmgr"]==rm and r["type"].split("+")[0] in kinds]
        assert len(hits)==1,(xid,hits)
        return hits[0]
    update=event(chain,a["modifier"],"Heap",{"HOT_UPDATE","UPDATE"})
    insert=event(chain,b["xid"],"Heap",{"INSERT"})
    def tagged(r,receipt):
        return any(t["start"]==r["start"] and t["end"]==r["end"] and t["relation"]==receipt["relation"] and t["fork"]==0 and t["block"]==receipt["block"] for t in tags)
    assert tagged(update,ar) and tagged(insert,br)
    assert a["lo"]<update["end"]<=bound(ar)<=a["hi"]<=cut
    assert event(chain,a["modifier"],"Transaction",{"COMMIT"})["end"]<=a["hi"]
    assert insert["end"]<=bound(br)<=b["lo"]<=cut<b["hi"]
    assert not any(r["xid"]==b["xid"] and r["rmgr"]=="Transaction" and r["type"]=="COMMIT" for r in chain)
    commit=event(d["suffix"],b["xid"],"Transaction",{"COMMIT"})
    assert cut<commit["end"]<=b["hi"]
    return dict(cut=cut,inside_L=a["lo"],modification_end=update["end"],old_block_max=bound(ar),inside_U=a["hi"],
                inserted_end=insert["end"],creator_block_max=bound(br),creator_L=b["lo"],lost_commit_end=commit["end"],
                creator_U=b["hi"],winner_answers=d["answers"],old_records=len(decoded),source_records=len(source))

if __name__=="__main__":
    print(json.dumps(verify(json.loads(Path(sys.argv[1]).read_bytes()),sys.argv[2]),indent=2))
