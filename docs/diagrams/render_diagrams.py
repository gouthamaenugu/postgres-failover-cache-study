"""Render the engineering deep dive's three Mermaid sequences as standalone SVGs."""

from html import escape
from pathlib import Path
import re
from textwrap import wrap

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "engineering-deep-dive-blog.md"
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
    elements = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" '
        f'viewBox="0 0 {WIDTH} {height}" role="img" aria-labelledby="title description" '
        f'font-family="{escape(FONT)}">',
        f'<title id="title">{escape(title)}</title>',
        f'<desc id="description">{escape(". ".join(row.strip() for row in rows))}</desc>',
        rect(0, 0, WIDTH, height, "#ffffff"),
        *text([title], 42, 48, size=29, weight=700, anchor="start"),
        *lifelines, *headers, *frame, *body,
        "</svg>",
    ]
    return "\n".join(elements) + "\n"


def main():
    sequences = re.findall(r"^```mermaid\n(.*?)^```$", SOURCE.read_text(encoding="utf-8"), re.M | re.S)
    for (name, title), source in zip(FIGURES, sequences, strict=True):
        (HERE / f"{name}.svg").write_text(render(title, source), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
