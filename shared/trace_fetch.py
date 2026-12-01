"""Verified bounded Twitter trace prefixes and the two-reader replay schedule."""
from collections import OrderedDict
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

MANIFESTS = Path(__file__).resolve().parents[1] / "03-trace-reality-batch-bound/manifests"
N = 120_000
CUT = 80_000
SIZE = 4 * 1024 * 1024
READ = {b"get", b"gets"}
OPS = READ | set(b"set add replace cas append prepend delete incr decr".split())


def load_prefix(path, expected_meta):
    """Verify the compressed range and the exact first N newline-terminated records."""
    records = []
    digest = sha256()
    with Path(path).open("rb") as stream:
        raw = stream.read(SIZE + 1)
        if len(raw) != SIZE or len(raw) != expected_meta["compressed_bytes"]:
            raise ValueError("Incorrect compressed prefix size")
        if sha256(raw).hexdigest() != expected_meta["compressed_sha256"]:
            raise ValueError("Compressed prefix SHA-256 mismatch")
        stream.seek(0)
        # The registered input ends mid-stream. Decode only the enrolled records.
        with subprocess.Popen(["zstd", "-dc"], stdin=stream, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as decoder:
            with decoder.stdout as output:
                for index in range(N):
                    line = output.readline()
                    if not line.endswith(b"\n"):
                        raise ValueError(f"Incomplete record at position {index}")
                    digest.update(line)
                    timestamp, rest = line.rstrip(b"\r\n").split(b",", 1)
                    key, _, size, _, op, _ = rest.rsplit(b",", 5)
                    if op not in OPS:
                        raise ValueError(f"Unknown trace operation at position {index}")
                    records.append((int(timestamp), key, int(size), op))
    if digest.hexdigest() != expected_meta["decoded_record_sha256"]:
        raise ValueError("Decoded record SHA-256 mismatch")
    if any(a[0] > b[0] for a, b in zip(records, records[1:])):
        raise ValueError("Trace timestamps are out of order")
    return records


def fetch_prefix(cluster, path):
    """Return (records, metadata), publishing a local copy only after verification."""
    if cluster == 4:
        meta = json.loads((MANIFESTS / "cluster-4.json").read_bytes())
    else:
        samples = json.loads((MANIFESTS / "clusters-1-3.json").read_bytes())["samples"]
        meta = {sample["cluster"]: sample["source"] for sample in samples}[cluster]
    path = Path(path)
    if path.exists():
        return load_prefix(path, meta), meta
    request = Request(meta["url"], headers={"Range": f"bytes=0-{SIZE-1}", "Accept-Encoding": "identity"})
    with urlopen(request, timeout=30) as response:
        if response.status != 206 or not response.headers.get("Content-Range", "").startswith(f"bytes 0-{SIZE-1}/"):
            raise ValueError("Server did not honor the bounded range")
        raw = response.read(SIZE + 1)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(raw)
            tmp.flush()
            records = load_prefix(staged, meta)
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
    return records, meta


def workload(records):
    key_ids = {key: i for i, key in enumerate(sorted({r[1] for r in records}))}
    seeds = OrderedDict()
    for _, raw, size, op in records[:CUT]:
        key = key_ids[raw]
        seeds.pop(key, None)
        if op in READ and 0 < size <= 512:
            seeds[key] = None
            if len(seeds) > 2048:
                seeds.popitem(last=False)
    events = [(key_ids[key], op in READ) for _, key, _, op in records[CUT:]]
    return len(key_ids), list(seeds), events


def schedule(events):
    lanes = [[], []]
    writes = []
    for offset in range(0, len(events), 16):
        batch = []
        for index, (key, is_read) in enumerate(events[offset:offset + 16], offset):
            if is_read:
                batch.append(key)
            else:
                writes.append((index * 125000, key, f"w{index}"))
        if batch:
            lanes[(offset // 16) % 2].append((offset * 125000, batch))
    return lanes, writes
