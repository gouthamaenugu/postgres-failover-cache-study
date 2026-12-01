"""Point reads on a trusted, pinned winner. Cache reuse is opt-in."""

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from threading import Lock
from types import MappingProxyType

from psycopg.errors import UndefinedTable
from psycopg.pq import TransactionStatus


IDENTITY = """
SELECT system_identifier::text, left(pg_walfile_name(pg_current_wal_insert_lsn()),8),
       concat_ws('/',coalesce(nullif(c.reltablespace,0),d.dattablespace),d.oid,pg_relation_filenode(c.oid)),
       pg_relation_filenode('public.tpds_stamps'::regclass),
       pg_relation_filenode('public.tpds_revision'::regclass)
FROM pg_control_system(), pg_catalog.pg_class c, pg_catalog.pg_database d
WHERE c.oid='public.items'::regclass AND d.datname=current_database()
"""
GUARDED = f"""
WITH generation(system_id,timeline,rel,stamp_file,seq_file) AS MATERIALIZED ({IDENTITY}),
binding AS MATERIALIZED (
    SELECT (system_id,timeline,rel,stamp_file,seq_file)=(%s,%s,%s,%s,%s) AS valid FROM generation
), candidates AS MATERIALIZED (
    SELECT q.id, s.rev, valid, coalesce(valid AND s.rev=q.seen,false) AS hit
    FROM unnest(%s::integer[],%s::bigint[]) q(id,seen)
    CROSS JOIN binding LEFT JOIN public.tpds_stamps s ON q.id=s.id
)
SELECT id,rev,valid,hit,CASE WHEN NOT hit THEN
    (SELECT value FROM public.items WHERE items.id=candidates.id) END
FROM candidates
"""


def identity(conn):
    return tuple(conn.execute(IDENTITY).fetchone())


def fingerprint(value):
    return sha256(value.encode("utf-8")).digest()


def require_idle(conn):
    if not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("requires an idle dedicated autocommit connection")


@dataclass(frozen=True)
class SourceStamps:
    generation: tuple
    origin: str
    entries: MappingProxyType


def capture_source(conn, origin, acquire):
    """acquire() obtains and stages receipts on another connection under this lock."""
    require_idle(conn)
    with conn.transaction():
        conn.execute("LOCK TABLE public.items IN SHARE MODE")
        generation = identity(conn)
        receipts = acquire()
        current = {key: (rev, value) for key, rev, value in conn.execute(
            "SELECT id,rev,value FROM public.items JOIN public.tpds_stamps USING(id) WHERE id=ANY(%s)",
            ([int(key) for key in receipts],))}
        entries = {int(key): (current[int(key)][0], fingerprint(receipt["value"]))
                   for key, receipt in receipts.items() if int(key) in current
                   and receipt["origin"] == origin and receipt["relation"] == generation[2]
                   and isinstance(receipt["value"], str) and receipt["value"] == current[int(key)][1]}
    return SourceStamps(generation, origin, MappingProxyType(entries))


class WritableBatchReader:
    def __init__(self, conn):
        require_idle(conn)
        self._conn = conn
        self._lock = Lock()
        self._guard = None
        self._memo = OrderedDict()

    @classmethod
    def from_published_cut(cls, conn, gateway, source, proof, promotion, *, memo_limit=4096):
        """The caller supplies the acknowledged proof and verified physical promotion."""
        reader = cls(conn)
        generation = identity(conn)
        if (type(memo_limit) is not int or memo_limit < 0 or proof["complete"] is not True
                or type(proof["epoch"]) is not int or proof["epoch"] < 0
                or proof["origin"] != source.origin or proof["relation"] != generation[2]
                or generation[0] != source.generation[0] or generation[2:] != source.generation[2:]
                or int(source.generation[1], 16) != promotion["origin_tli"]
                or int(generation[1], 16) != promotion["target_tli"]
                or promotion["origin_tli"] == promotion["target_tli"]
                or len({proof["replay_end"], promotion["fork_lsn"], promotion["replay_end"],
                        promotion["ancestor_end"]}) != 1):
            raise ValueError("cannot bind published cut to this winner")
        reader._guard = (generation, gateway, source.entries, proof["epoch"], memo_limit)
        return reader

    def retire(self):
        with self._lock:
            self._guard = None
            self._memo.clear()

    def _direct(self, unique):
        values = dict(self._conn.execute("SELECT id,value FROM public.items WHERE id=ANY(%s)",
                                          (unique,)).fetchall())
        return {key: (values.get(key), "sql") for key in unique}

    def resolve(self, keys):
        keys = list(keys)
        if any(type(key) is not int or not -(2**31) <= key < 2**31 for key in keys):
            raise ValueError("keys must be PostgreSQL integer identifiers")
        unique = list(dict.fromkeys(keys))
        with self._lock:
            require_idle(self._conn)
            if not keys:
                return []
            if self._guard is None:
                answers = self._direct(unique)
            else:
                try:
                    answers = self._guarded(unique)
                except UndefinedTable:
                    self._guard = None
                    self._memo.clear()
                    answers = self._direct(unique)
            return [answers[key] for key in keys]

    def _guarded(self, unique):
        generation, gateway, seeds, epoch, limit = self._guard
        candidates = {key: (*self._memo[key], "memo") for key in unique if key in self._memo}
        missing = [key for key in unique if key not in candidates and key in seeds]
        if missing:
            try:
                replies = gateway.query([str(key) for key in missing], epoch)
            except (TimeoutError, ConnectionError, RuntimeError):
                replies = {}
            for key in missing:
                row = replies.get(str(key)) if isinstance(replies, dict) else None
                if (isinstance(row, dict) and row.get("certified") is True and row.get("epoch") == epoch
                        and isinstance(row.get("value"), str) and fingerprint(row["value"]) == seeds[key][1]):
                    candidates[key] = (seeds[key][0], row["value"], "certificate")
        revisions = [candidates[key][0] if key in candidates else None for key in unique]
        rows = self._conn.execute(GUARDED, (*generation, unique, revisions)).fetchall()
        answers = {}
        for key, rev, valid, hit, payload in rows:
            answer = candidates[key][1:] if hit else (payload, "sql")
            answers[key] = answer
            if valid and rev is not None and limit:
                self._memo[key] = (rev, answer[0])
                self._memo.move_to_end(key)
                if len(self._memo) > limit:
                    self._memo.popitem(last=False)
        if not all(row[2] for row in rows):
            self._guard = None
            self._memo.clear()
        return answers
