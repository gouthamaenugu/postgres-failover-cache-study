"""Render the engineering deep dive's sequence and benchmark figures."""

import argparse
from html import escape
import json
from pathlib import Path
import re
import struct
from tempfile import TemporaryDirectory
from textwrap import wrap
import zlib

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "engineering-deep-dive-blog.md"
TRACE = HERE.parents[1] / "03-trace-reality-batch-bound"
BENCHMARK = HERE / "04-trace-reality-benchmark.svg"
FIGURES = (
    ("01-pending-delete-xmax", "A pending delete changes visibility"),
    ("02-lost-creator-bracket", "The creator commits beyond the promotion cut"),
    ("03-detached-worker-fencing", "Fencing a detached SQL worker"),
)

WIDTH = 1040
INK = "#1e293b"
PARTICIPANT = "#f8fafc"
LINE = "#cbd5e1"
NOTE = ("#b45309", "#fffbeb")
HAZARD = ("#b91c1c", "#fef2f2")
SAFE = ("#0f766e", "#f0fdfa")
FONT = '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif'
LEADING = 23


def rect(x, y, width, height, fill, stroke="none", radius=0):
    return (f'<rect x="{x}" y="{y}" width="{width}" height="{height}" '
            f'rx="{radius}" fill="{fill}" stroke="{stroke}"/>')


def text(lines, x, y, *, size=17, weight=500, anchor="middle", color=INK):
    return [
        f'<text x="{x}" y="{y + i * LEADING}" text-anchor="{anchor}" '
        f'font-size="{size}" font-weight="{weight}" fill="{color}">{escape(line)}</text>'
        for i, line in enumerate(lines)
    ]


def svg(title, description, height, body):
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" '
        f'viewBox="0 0 {WIDTH} {height}" role="img" aria-labelledby="title description" '
        f'font-family="{escape(FONT)}">',
        f'<title id="title">{escape(title)}</title>',
        f'<desc id="description">{escape(description)}</desc>',
        rect(0, 0, WIDTH, height, "#ffffff"),
        *text([title], 42, 48, size=29, weight=700, anchor="start"),
        *body,
        "</svg>",
    ]) + "\n"


def arrow(x, target, y, *, color, dashed, loop=0):
    if x == target:
        direction = -1 if loop > 0 else 1
        d = f"M {x} {y - 15} h {loop} v 30 H {target}"
        y += 15
    else:
        direction = 1 if target > x else -1
        d = f"M {x} {y} H {target}"
    back = target - direction * 11
    dash = ' stroke-dasharray="6 5"' if dashed else ""
    return [
        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2"{dash}/>',
        f'<path d="M {target} {y} L {back} {y - 5} V {y + 5} Z" fill="{color}"/>',
    ]


def render(title, source):
    heading, *rows = source.strip().splitlines()
    if heading != "sequenceDiagram":
        raise ValueError("Expected a Mermaid sequence diagram")

    participants = []
    while rows and rows[0].lstrip().startswith("participant "):
        identifier, label = rows.pop(0).strip().removeprefix("participant ").split(" as ", 1)
        participants.append((identifier, label))

    lanes = {}
    headers = []
    for index, (identifier, label) in enumerate(participants):
        x = 148 + round(744 * index / (len(participants) - 1))
        lanes[identifier] = x
        headers.append(rect(x - 106, 76, 212, 64, PARTICIPANT, LINE, 10))
        lines = wrap(label, 22)
        headers.extend(text(lines, x, 114 - (len(lines) - 1) * LEADING / 2, weight=600))

    y = 163
    body = []
    frame_top = None
    frame = []
    branch = None
    for row in rows:
        row = row.strip()
        message = re.fullmatch(r"(\w+)(--?>>)(\w+): (.+)", row)
        note = re.fullmatch(r"Note over (\w+)(?:,(\w+))?: (.+)", row)
        if message:
            sender, connector, receiver, label = message.groups()
            x, target = lanes[sender], lanes[receiver]
            color = branch[0] if branch else INK
            if x == target:
                side = -1 if x == max(lanes.values()) else 1
                lines = wrap(label, 32)
                height = max(42, len(lines) * LEADING)
                middle = y + height // 2
                body.extend(arrow(x, target, middle, color=color, dashed=False, loop=32 * side))
                body.extend(text(lines, x + 45 * side, middle + 6 - (len(lines) - 1) * LEADING / 2,
                                 anchor="start" if side > 0 else "end"))
            else:
                span = abs(target - x)
                middle = (x + target) / 2
                lines = wrap(label, (span - 36) // 8, break_on_hyphens=False)
                height = len(lines) * LEADING + 15
                body.append(rect(min(x, target) + 14, y, span - 28, height - 12, "#ffffff"))
                body.extend(text(lines, middle, y + 17))
                body.extend(arrow(x, target, y + height, color=color, dashed=connector == "-->>"))
            y += height + 22
        elif note:
            first, last, label = note.groups()
            left, right = sorted((lanes[first], lanes[last or first]))
            width = right - left + 212
            lines = wrap(label, (width - 32) // 8, break_on_hyphens=False)
            height = len(lines) * LEADING + 22
            color, tint = branch or NOTE
            body.append(rect(left - 106, y, width, height, tint, color, 8))
            body.extend(text(lines, (left + right) / 2, y + 28, weight=550, color=color))
            y += height + 22
        elif row.startswith(("alt ", "else ")):
            keyword, label = row.split(" ", 1)
            if keyword == "alt":
                frame_top = y
            else:
                y -= 6
            branch = HAZARD if keyword == "alt" else SAFE
            color, tint = branch
            body.append(rect(32, y, WIDTH - 64, 40, tint, color, 6))
            body.extend(text([keyword], 48, y + 25, weight=700, anchor="start", color=color))
            body.extend(text([label], 98, y + 25, weight=600, anchor="start", color=color))
            y += 57
        elif row == "end" and frame_top is not None:
            frame.append(rect(32, frame_top, WIDTH - 64, y - frame_top - 3, "none", LINE, 6))
            frame_top = branch = None
        else:
            raise ValueError(f"Unsupported sequence line: {row}")

    height = y + 16
    lifelines = [
        f'<path d="M {x} 140 V {height - 30}" stroke="{LINE}" stroke-dasharray="5 6"/>'
        for x in lanes.values()
    ]
    description = ". ".join(row.strip() for row in rows)
    return svg(title, description, height, [*lifelines, *headers, *frame, *body])


def render_benchmark(bound, diagnostic):
    total = bound["read_batches"]
    forced = bound["batches_requiring_winner_sql"]
    ceiling = bound["max_removable_batches"]
    keys = bound["exclusive_unseeded_never_written_keys"]
    queries = bound["observed_foreground_payload_queries"]
    (other_queries,) = {queries[arm] for arm in ("bulk", "empty", "geode")}
    rows = {row["arm"]: row for row in diagnostic["rows"]}

    forced_label = f"{forced:,} batches ({forced / total:.2%})"
    ceiling_label = f"{ceiling:,} batches ({ceiling / total:.2%})"
    key_label = f"Each has at least one of {keys:,} unseeded, never-written keys"
    query_label = (f"Foreground payload queries · {queries['sql']:,} immediate SQL"
                   f" · {other_queries:,} bulk / empty / Geode")
    savings = f"Only {queries['sql'] - other_queries:,} calls saved"
    footer = "Single shared-host diagnostic (Cluster 4 prefix); batch bound is schedule-exact."
    chart_x, chart_width = 54, 932
    forced_width = f"{chart_width * forced / total:.3f}"

    body = [
        rect(32, 76, 976, 254, PARTICIPANT, LINE, 10),
        *text(["A · Twitter Cluster 4 Batch-Miss Bound"], 54, 114,
              size=23, weight=700, anchor="start"),
        *text([f"{total:,} read batches"], 986, 114, weight=600, anchor="end"),
        *text([forced_label], 54, 156, size=22, weight=700, anchor="start", color=HAZARD[0]),
        *text([ceiling_label], 986, 156, size=22, weight=700, anchor="end", color=SAFE[0]),
        '<defs><clipPath id="batch-share">',
        rect(chart_x, 173, chart_width, 24, "#ffffff", radius=6),
        '</clipPath></defs>',
        '<g clip-path="url(#batch-share)">',
        rect(chart_x, 173, chart_width, 24, SAFE[0]),
        rect(chart_x, 173, forced_width, 24, HAZARD[0]),
        '</g>',
        *text(["Forced to hit winner SQL"], 54, 222, weight=700, anchor="start"),
        *text([key_label + " seen in one batch."], 54, 245, size=16, anchor="start"),
        *text(["Theoretical ceiling"], 986, 222, weight=700, anchor="end"),
        *text(["With free, instant certification."], 986, 245, size=16, anchor="end"),
        rect(54, 268, 932, 42, "#ffffff", LINE, 8),
        *text([query_label], 70, 295, size=16, weight=600, anchor="start"),
        *text([savings], 970, 295, size=16, weight=700, anchor="end", color=NOTE[0]),
        rect(32, 350, 976, 288, PARTICIPANT, LINE, 10),
        *text(["B · Cluster 4 Diagnostic"], 54, 388, size=23, weight=700, anchor="start"),
        *text(["Policy"], 70, 422, weight=600, anchor="start"),
        *text(["Reads within 2 ms (SLO)"], 340, 422, weight=600, anchor="start"),
        *text(["Writer p99"], 600, 422, weight=600, anchor="start"),
        *text(["Warm-up / capture"], 780, 422, weight=600, anchor="start"),
    ]
    descriptions = []
    policies = (("sql", "Immediate batched SQL"), ("bulk", "Bulk SQL warm-up"),
                ("geode", "Pre-cut Geode"))
    for (arm, policy), y in zip(policies, (437, 498, 559), strict=True):
        row = rows[arm]
        percentage = f"{row['pct']:.2f}%"
        writer = f"{row['writer_p99_ms']:.3f} ms"
        if arm in ("sql", "geode"):
            writer += f" ({row['writer_p99_ms'] / rows['sql']['writer_p99_ms']:.2f}×)"
        warm = f"{row['warm_duration_ms']:.2f} ms" if arm != "sql" else "—"
        body.extend([
            rect(54, y, 932, 54, "#ffffff", LINE, 8),
            *text([policy], 70, y + 33, weight=700, anchor="start"),
            rect(340, y + 22, 152, 10, SAFE[1], LINE, 5),
            rect(340, y + 22, f"{152 * row['pct'] / 100:.3f}", 10, SAFE[0], radius=5),
            *text([percentage], 567, y + 33, weight=700, anchor="end"),
            *text([writer], 600, y + 33, weight=600, anchor="start"),
            *text([warm], 780, y + (23 if arm == "geode" else 33), weight=600, anchor="start"),
        ])
        if arm == "geode":
            capture = f"{row['capture_ms']:.2f} ms pre-cut capture"
            body.extend(text([f"+ {capture}"], 780, y + 43, size=15, anchor="start", color=NOTE[0]))
            warm += f" plus {capture}"
        descriptions.append(f"{policy}: {percentage} within 2 ms, writer p99 {writer}, warm-up {warm}.")

    body.extend(text([footer], 42, 667, size=15, anchor="start"))
    description = " ".join([
        f"Of {total:,} read batches, {forced_label} are forced to hit winner SQL.",
        key_label + " seen in one batch.",
        f"At most {ceiling_label} could avoid SQL with free, instant certification.",
        f"{query_label}. {savings}.",
        *descriptions, footer,
    ])
    return svg("Trace reality: how much winner SQL can a warm cache avoid?", description, 688, body)


def export_png(source, target):
    """Use the same macOS CoreSVG and ImageIO pipeline as figures 01–03."""
    from ctypes import CDLL, Structure, c_bool, c_char_p, c_double, c_long, c_size_t, c_uint32, c_void_p
    import sys

    if sys.platform != "darwin":
        raise SystemExit("PNG export uses macOS CoreSVG and ImageIO.")

    class Size(Structure):
        _fields_ = (("width", c_double), ("height", c_double))

    def bind(library, name, result, *args):
        function = getattr(library, name)
        function.restype, function.argtypes = result, args
        return function

    frameworks = "/System/Library/Frameworks"
    foundation = CDLL(f"{frameworks}/CoreFoundation.framework/CoreFoundation")
    graphics = CDLL(f"{frameworks}/CoreGraphics.framework/CoreGraphics")
    image_io = CDLL(f"{frameworks}/ImageIO.framework/ImageIO")
    coresvg = CDLL("/System/Library/PrivateFrameworks/CoreSVG.framework/CoreSVG")
    pointer = c_void_p

    data_create = bind(foundation, "CFDataCreate", pointer, pointer, c_char_p, c_long)
    string_create = bind(foundation, "CFStringCreateWithCString", pointer, pointer, c_char_p, c_uint32)
    url_create = bind(foundation, "CFURLCreateFromFileSystemRepresentation",
                      pointer, pointer, c_char_p, c_long, c_bool)
    release = bind(foundation, "CFRelease", None, pointer)
    doc_create = bind(coresvg, "CGSVGDocumentCreateFromData", pointer, pointer, pointer)
    doc_size = bind(coresvg, "CGSVGDocumentGetCanvasSize", Size, pointer)
    doc_draw = bind(coresvg, "CGContextDrawSVGDocument", None, pointer, pointer)
    doc_release = bind(coresvg, "CGSVGDocumentRelease", None, pointer)
    space_create = bind(graphics, "CGColorSpaceCreateWithName", pointer, pointer)
    context_create = bind(graphics, "CGBitmapContextCreate", pointer,
                          pointer, c_size_t, c_size_t, c_size_t, c_size_t, pointer, c_uint32)
    scale = bind(graphics, "CGContextScaleCTM", None, pointer, c_double, c_double)
    context_image = bind(graphics, "CGBitmapContextCreateImage", pointer, pointer)
    destination_new = bind(image_io, "CGImageDestinationCreateWithURL",
                           pointer, pointer, pointer, c_size_t, pointer)
    destination_add = bind(image_io, "CGImageDestinationAddImage", None, pointer, pointer, pointer)
    destination_finish = bind(image_io, "CGImageDestinationFinalize", c_bool, pointer)

    with TemporaryDirectory(prefix="failover-diagram-") as directory:
        raw_svg = source.read_bytes()
        data = data_create(None, raw_svg, len(raw_svg))
        document = doc_create(data, None)
        if not document:
            release(data)
            raise ValueError(f"Could not parse {source.name}")

        size = doc_size(document)
        utf8 = 0x08000100
        space_name = string_create(None, b"kCGColorSpaceSRGB", utf8)
        colorspace = space_create(space_name)
        # kCGImageAlphaNoneSkipLast uses RGB channels without storing alpha.
        context = context_create(None, round(2 * size.width), round(2 * size.height), 8, 0, colorspace, 5)
        if not context:
            raise RuntimeError("Could not allocate raster canvas")
        scale(context, 2, 2)
        doc_draw(context, document)
        image = context_image(context)

        raster = Path(directory) / target.name
        location = bytes(raster)
        url = url_create(None, location, len(location), False)
        png_type = string_create(None, b"public.png", utf8)
        destination = destination_new(url, png_type, 1, None)
        if not destination:
            raise RuntimeError(f"Could not open {target.name} for PNG export")
        destination_add(destination, image, None)
        finished = destination_finish(destination)
        for obj in (destination, png_type, url, image, context, colorspace, space_name, data):
            release(obj)
        doc_release(document)
        if not finished:
            raise RuntimeError(f"Could not export {target.name}")
        raw_png = raster.read_bytes()

    signature = b"\x89PNG\r\n\x1a\n"
    if not raw_png.startswith(signature):
        raise ValueError(f"Invalid PNG signature for {target.name}")
    clean = bytearray(signature)
    offset = len(signature)
    while offset < len(raw_png):
        length, kind = struct.unpack_from(">I4s", raw_png, offset)
        end = offset + length + 12
        crc = struct.unpack_from(">I", raw_png, end - 4)[0]
        if zlib.crc32(raw_png[offset + 4:end - 4]) != crc:
            raise ValueError(f"Invalid {kind!r} checksum in {target.name}")
        if kind in {b"IHDR", b"sRGB", b"IDAT", b"IEND"}:
            clean.extend(raw_png[offset:end])
        offset = end
    target.write_bytes(clean)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--png", action="store_true", help="also export the benchmark PNG on macOS")
    args = parser.parse_args()
    sequences = re.findall(r"^```mermaid\n(.*?)^```$", SOURCE.read_text(encoding="utf-8"), re.M | re.S)
    for (name, title), source in zip(FIGURES, sequences, strict=True):
        (HERE / f"{name}.svg").write_text(render(title, source), encoding="utf-8", newline="\n")
    bound = json.loads((TRACE / "batch-bound.json").read_bytes())
    diagnostic = json.loads((TRACE / "sanitized-ledgers/diagnostic-score.json").read_bytes())
    BENCHMARK.write_text(render_benchmark(bound, diagnostic), encoding="utf-8", newline="\n")
    if args.png:
        export_png(BENCHMARK, BENCHMARK.with_suffix(".png"))


if __name__ == "__main__":
    main()
