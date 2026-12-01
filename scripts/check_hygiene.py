"""Audit artifact entries and embedded bracket WAL images, excluding Git metadata."""
import base64
import json
from pathlib import Path
import re
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 10_000_000
DIAGRAMS = Path("docs/diagrams")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# Split literals so the scanner can apply the same checks to its own source.
FORBIDDEN = (
    b"/use" b"rs/", b"goutham." b"aenugu", b"git repo/" b"geode",
    b"geode-cache-" b"recovery", b"codex-" b"runtimes", b"127.0.0.1:" b"64726",
    b"window" b"server", b"antigravity " b"helper", b"codex " b"(aperitif)",
    b"skycomputer" b"useservice", b"apple" b"centauri", b"mds_" b"stores", b"-----" b"begin ",
)
EMAIL = re.compile(rb"[\w.%+\-]+@[\w.\-]+\.[a-z]{2,}", re.I)
SUFFIXES = (".so", ".dylib", ".zst", ".pdf", ".zip", ".tar", ".log", ".pyc", ".o", ".a")


# Native ELF, Mach-O, universal binaries, archives and compressed file signatures.
BINARY_MAGIC = tuple(bytes.fromhex(value) for value in (
    "7f454c46", "feedface", "cefaedfe", "feedfacf", "cffaedfe",
    "cafebabe", "bebafeca", "cafebabf", "bfbafeca", "213c617263683e0a",
    "28b52ffd", "504b0304", "255044462d",
))


def inspect(data, label, *, scan_email=True):
    lower = data.lower()
    if any(token in lower for token in FORBIDDEN) or (scan_email and EMAIL.search(data)):
        raise ValueError(f"Forbidden content in {label}")


def main():
    size = count = 0
    # Walk explicitly. Fail on unreadable directories and never follow links.
    pending = [ROOT]
    while pending:
        for path in pending.pop().iterdir():
            label = path.relative_to(ROOT)
            inspect(bytes(label), "entry name")
            if path.is_symlink():
                raise ValueError(f"Symlink at {label}")
            if path.is_dir():
                if path.name == ".git":
                    continue
                pending.append(path)
                continue
            name = path.name.lower()
            if not path.is_file() or name.endswith(SUFFIXES) or ".tar." in name:
                raise ValueError(f"Forbidden file at {label}")
            size += path.stat().st_size
            if size > LIMIT:
                raise ValueError("Repository exceeds 10 MB")
            data = path.read_bytes()
            if data.startswith(BINARY_MAGIC):
                raise ValueError(f"Binary or archive at {label}")
            png = data.startswith(PNG_MAGIC)
            if png or path.suffix.lower() == ".png":
                if not (png and path.suffix.lower() == ".png" and label.is_relative_to(DIAGRAMS)):
                    raise ValueError(f"Unexpected PNG at {label}")
            inspect(data, label, scan_email=not png)
            if name == "observed.json" and path.parent.name == "bracket-lost-creator":
                witness = json.loads(data)
                for origin in ("source_bytes", "winning_bytes"):
                    for segment in witness[origin]:
                        for field in ("header", "span"):
                            inspect(zlib.decompress(base64.b64decode(segment[field], validate=True)), label)
            count += 1
    print(f"Hygiene passed for {count} files ({size:,} bytes).")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, zlib.error) as exc:
        sys.exit(str(exc))
