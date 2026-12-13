#!/usr/bin/env python3
"""Cover the Japanese UI text of the warehouse demo video with English text.

The demo (docs/videos/warehouse_demo.mp4) is a 1920x1080 composite of a real
recording: a terminal and a preview pane (left), a picture panel and a caption
card (right), a subtitle and four step chips (top), and a label under each
area. The terminal and the preview are recordings and are left untouched. This
script only covers the *composited* text: the subtitle, the step chips, the
caption card's title and body, and the labels. The badges (``x3`` and so on)
and the green highlight of the current step are kept.

How it works: for every time range in which the composited text is constant,
one transparent full-frame PNG is drawn (flat patches in the original
background colors plus English text, rendered at the video's own resolution so
nothing is scaled), and ffmpeg overlays it for that range.

The time ranges, rectangles, colors and texts below were read off frames of the
original video (caption changes were found with ffmpeg scene detection on the
card area).

Requirements: ffmpeg and rsvg-convert on PATH, and Arial (regular and bold):
rsvg-convert finds it through fontconfig, and the script reads the .ttf files
(--font / --font-bold, macOS paths by default) to measure text widths. The input is the original (Japanese) video, so keep a
copy of it; running the script on its own output would cover English with
English (harmless) but is pointless.

Usage:
    python scripts/localize_demo_video.py \\
        --input /path/to/original/warehouse_demo.mp4 \\
        --output docs/videos/warehouse_demo.mp4
"""

from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

W, H = 1920, 1080

ARIAL = "/System/Library/Fonts/Supplemental/Arial.ttf"
ARIAL_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"

# Colors sampled from the original frames.
BG_PAGE = "#181920"
BG_CARD = "#23262c"
FG_TITLE = "#ebeff5"
FG_BODY = "#d0d4da"
FG_MUTED = "#9599a1"
FG_CHIP = "#ced2d8"
CHIP_BORDER = "#474b51"
CHIP_ACTIVE = "#76b900"

SUBTITLE = "Build a warehouse from SimReady Central assets (real recording)"
PREVIEW_LABEL = "Preview (preview.html, updates after every tool call)"

CHIPS = ["Request", "Search & place", "USD & check", "Report"]

# (start, label) -- the label under the picture panel on the right.
LABELS = [
    (18.7, "Top view of the layout (layout.svg, arrow = front)"),
    (61.8667, "check.png from Isaac Sim 6.1 (headless)"),
    (69.5667, "Orbit of the check (24 views). Drag in the preview to rotate"),
]

# (start, active chip index, card title, card body). A card lasts until the
# next one starts; the last one lasts until the end of the video.
CARDS = [
    (0.0, 0, "Ask Claude Code in your work folder",
     "“Build a 24 m × 16 m warehouse: four rows of pallet racks with "
     "aisles, cardboard boxes on the shelves, pallets and a forklift at the "
     "dock. Check the physics in Isaac Sim and collect the licenses.” "
     "Assets come from SimReady Central only."),
    (7.3333, 1, "Pick defaults, search and place in one go",
     "Reads the skill and a warehouse example, and decides what the request "
     "leaves out (floor, lighting, entrance, aisle width) by default "
     "(plan_questions). Searches for 24 pallet racks in 4 rows, boxes, pallets "
     "and a forklift, and places them (create_scene)."),
    (15.3333, 1, "Review candidates, swap the racks",
     "The chosen racks come pre-loaded, so boxes cannot be placed. They are "
     "swapped for empty racks from the candidate list (view_candidates, "
     "select_asset) and boxes are laid on the shelves (set_fill). Assumptions "
     "and requirements are recorded."),
    (21.3667, 2, "Export USD, run the physics check",
     "Exports USD, runs the physics in Isaac Sim without opening it "
     "(headless), and takes a screenshot (finish)."),
    (26.4333, 2, "Find what moved and fix it",
     "Two boxes on a shelf slid about 2 cm and the forklift's wheels rolled. "
     "The boxes are re-laid with wider gaps, and the forklift is swapped for "
     "another candidate, a red counterbalance truck (research_object)."),
    (34.1333, 2, "Check again",
     "All boxes are stable. A part of the forklift's seat moved 10 cm."),
    (38.8333, 2, "Find the cause, try another candidate",
     "Reads check.json and confirms that the part that moved is one of the "
     "forklift's per-part rigid bodies, then tries the blue forklift."),
    (45.1667, 2, "On to the last candidate",
     "Concludes that the SimReady forklift is split into per-part rigid "
     "bodies with loose joints, and tries a walkie electric stacker."),
    (51.6333, 2, "Open the screenshot to confirm",
     "Opens check.png to confirm the look, and collects the licenses "
     "(all CC BY 4.0, LICENSES.md)."),
    (54.6333, 2, "Check again",
     "A part of the blue forklift's handle moved 29 cm, which is worse."),
    (61.8667, 2, "Check again",
     "Of 221 objects, none fell over, sank or lacked a collision shape. "
     "Pass."),
    (66.8667, 3, "Report the results",
     "Summarizes, in Japanese: how each of the 5 requested items was met, why "
     "the forklift was replaced, the physics check result, the licenses, and "
     "what it decided on its own. About 10 and a half minutes in total."),
]

# Layout of the original frame (pixels).
SUBTITLE_RECT = (334, 14, 1010, 56)  # x0, y0, x1, y1
SUBTITLE_X, SUBTITLE_BASE, SUBTITLE_SIZE = 336, 45, 24
CHIPS_RECT = (1425, 8, 1915, 54)
CHIPS_RIGHT, CHIP_TOP, CHIP_BOTTOM, CHIP_GAP, CHIP_PAD = 1909, 12, 47, 7, 17
CHIP_SIZE, CHIP_BASE = 23, 38
CARD_TITLE_RECT = (1090, 580, 1822, 622)  # stops left of the badge
CARD_TAIL_RECT = (1816, 614, 1832, 622)  # leftover of a long title, under the badge
CARD_BODY_RECT = (1090, 622, 1905, 782)
CARD_X, CARD_TITLE_BASE, CARD_TITLE_SIZE = 1106, 613, 32
CARD_BODY_BASE, CARD_BODY_SIZE, CARD_BODY_STEP = 651, 25, 34
CARD_TITLE_MAX, CARD_BODY_MAX, CARD_BODY_LINES = 700, 775, 4
LABEL_RECT = (1084, 529, 1700, 561)
LABEL_X, LABEL_BASE, LABEL_SIZE = 1086, 551, 20
PREVIEW_RECT = (12, 789, 640, 816)
PREVIEW_X, PREVIEW_BASE = 14, 811 - 3


class Font:
    """Minimal TrueType reader: just enough to measure text advance widths."""

    def __init__(self, path: str):
        data = Path(path).read_bytes()
        n = struct.unpack(">H", data[4:6])[0]
        tables = {}
        for i in range(n):
            tag, _, off, length = struct.unpack(">4sIII", data[12 + 16 * i:28 + 16 * i])
            tables[tag.decode()] = (off, length)
        self.upem = struct.unpack(">H", data[tables["head"][0] + 18:tables["head"][0] + 20])[0]
        n_hm = struct.unpack(">H", data[tables["hhea"][0] + 34:tables["hhea"][0] + 36])[0]
        hm = tables["hmtx"][0]
        self.adv = [struct.unpack(">H", data[hm + 4 * i:hm + 4 * i + 2])[0] for i in range(n_hm)]
        self.cmap = self._cmap(data, tables["cmap"][0])

    def _cmap(self, data: bytes, base: int) -> dict[int, int]:
        n = struct.unpack(">H", data[base + 2:base + 4])[0]
        sub = None
        for i in range(n):
            pid, eid, off = struct.unpack(">HHI", data[base + 4 + 8 * i:base + 12 + 8 * i])
            if (pid, eid) in ((3, 1), (0, 3), (0, 4)):
                sub = base + off
                break
        if sub is None or struct.unpack(">H", data[sub:sub + 2])[0] != 4:
            raise SystemExit("unsupported cmap in font")
        seg = struct.unpack(">H", data[sub + 6:sub + 8])[0] // 2
        end = struct.unpack(f">{seg}H", data[sub + 14:sub + 14 + 2 * seg])
        p = sub + 16 + 2 * seg
        start = struct.unpack(f">{seg}H", data[p:p + 2 * seg])
        p += 2 * seg
        delta = struct.unpack(f">{seg}h", data[p:p + 2 * seg])
        p += 2 * seg
        ro_pos = p
        ro = struct.unpack(f">{seg}H", data[p:p + 2 * seg])
        out: dict[int, int] = {}
        for s in range(seg):
            for c in range(start[s], end[s] + 1):
                if c == 0xFFFF:
                    continue
                if ro[s] == 0:
                    g = (c + delta[s]) & 0xFFFF
                else:
                    q = ro_pos + 2 * s + ro[s] + 2 * (c - start[s])
                    g = struct.unpack(">H", data[q:q + 2])[0]
                    if g:
                        g = (g + delta[s]) & 0xFFFF
                out[c] = g
        return out

    def width(self, text: str, size: float) -> float:
        total = 0
        for ch in text:
            g = self.cmap.get(ord(ch), 0)
            total += self.adv[min(g, len(self.adv) - 1)]
        return total * size / self.upem


def wrap(font: Font, text: str, size: float, max_w: float) -> list[str]:
    lines: list[str] = []
    cur = ""
    for word in text.split(" "):
        trial = f"{cur} {word}" if cur else word
        if cur and font.width(trial, size) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def rect(r: tuple[int, int, int, int], fill: str, rx: int = 0) -> str:
    x0, y0, x1, y1 = r
    return (f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" '
            f'rx="{rx}" fill="{fill}"/>')


def text(x: float, y: float, size: float, fill: str, s: str, bold: bool = False) -> str:
    weight = ' font-weight="bold"' if bold else ""
    return (f'<text x="{x}" y="{y}" font-family="Arial" font-size="{size}"{weight} '
            f'fill="{fill}">{escape(s)}</text>')


def chips_svg(regular: Font, active: int) -> str:
    widths = [regular.width(c, CHIP_SIZE) + 2 * CHIP_PAD for c in CHIPS]
    x = CHIPS_RIGHT - sum(widths) - CHIP_GAP * (len(CHIPS) - 1)
    out = [rect(CHIPS_RECT, BG_PAGE)]
    for i, (label, w) in enumerate(zip(CHIPS, widths)):
        x0, x1 = round(x), round(x + w)
        if i == active:
            out.append(f'<rect x="{x0}" y="{CHIP_TOP}" width="{x1 - x0}" '
                       f'height="{CHIP_BOTTOM - CHIP_TOP}" rx="8" fill="{CHIP_ACTIVE}"/>')
            fg = "#ffffff"
        else:
            out.append(f'<rect x="{x0 + 0.5}" y="{CHIP_TOP + 0.5}" width="{x1 - x0 - 1}" '
                       f'height="{CHIP_BOTTOM - CHIP_TOP - 1}" rx="8" fill="{BG_CARD}" '
                       f'stroke="{CHIP_BORDER}" stroke-width="1"/>')
            fg = FG_CHIP
        out.append(text((x0 + x1) / 2 - regular.width(label, CHIP_SIZE) / 2, CHIP_BASE,
                        CHIP_SIZE, fg, label))
        x += w + CHIP_GAP
    return "".join(out)


def card_svg(regular: Font, bold: Font, title: str, body: str) -> str:
    if bold.width(title, CARD_TITLE_SIZE) > CARD_TITLE_MAX:
        raise SystemExit(f"card title too long: {title!r}")
    lines = wrap(regular, body, CARD_BODY_SIZE, CARD_BODY_MAX)
    if len(lines) > CARD_BODY_LINES:
        raise SystemExit(f"card body needs {len(lines)} lines: {body!r}")
    out = [rect(CARD_TITLE_RECT, BG_CARD), rect(CARD_TAIL_RECT, BG_CARD),
           rect(CARD_BODY_RECT, BG_CARD),
           text(CARD_X, CARD_TITLE_BASE, CARD_TITLE_SIZE, FG_TITLE, title, bold=True)]
    for i, line in enumerate(lines):
        out.append(text(CARD_X, CARD_BODY_BASE + CARD_BODY_STEP * i, CARD_BODY_SIZE,
                        FG_BODY, line))
    return "".join(out)


def frame_svg(regular: Font, bold: Font, t: float) -> str:
    parts = [rect(SUBTITLE_RECT, BG_PAGE),
             text(SUBTITLE_X, SUBTITLE_BASE, SUBTITLE_SIZE, FG_MUTED, SUBTITLE),
             rect(PREVIEW_RECT, BG_PAGE),
             text(PREVIEW_X, PREVIEW_BASE, LABEL_SIZE, FG_MUTED, PREVIEW_LABEL)]
    card = [c for c in CARDS if c[0] <= t + 1e-6][-1]
    parts.append(chips_svg(regular, card[1]))
    parts.append(card_svg(regular, bold, card[2], card[3]))
    labels = [lb for lb in LABELS if lb[0] <= t + 1e-6]
    if labels:
        parts.append(rect(LABEL_RECT, BG_PAGE))
        parts.append(text(LABEL_X, LABEL_BASE, LABEL_SIZE, FG_MUTED, labels[-1][1]))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}">'
            + "".join(parts) + "</svg>")


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--input", required=True, type=Path, help="original (Japanese) video")
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    ap.add_argument("--ffprobe", default=shutil.which("ffprobe") or "ffprobe")
    ap.add_argument("--crf", default="23")
    ap.add_argument("--font", default=ARIAL, help="Arial .ttf, used to measure text")
    ap.add_argument("--font-bold", default=ARIAL_BOLD, help="Arial Bold .ttf")
    args = ap.parse_args()
    if not shutil.which("rsvg-convert"):
        sys.exit("rsvg-convert is required to draw the text")

    regular, bold = Font(args.font), Font(args.font_bold)
    duration = float(subprocess.run(
        [args.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
         "default=nw=1:nk=1", str(args.input)],
        check=True, capture_output=True, text=True).stdout)

    starts = sorted({0.0, *(c[0] for c in CARDS), *(lb[0] for lb in LABELS)})
    ranges = list(zip(starts, starts[1:] + [duration + 1]))

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        inputs: list[str] = ["-i", str(args.input)]
        chain = []
        prev = "0:v"
        for i, (a, b) in enumerate(ranges):
            svg = tmp_dir / f"o{i:02d}.svg"
            png = tmp_dir / f"o{i:02d}.png"
            svg.write_text(frame_svg(regular, bold, a), encoding="utf-8")
            run(["rsvg-convert", str(svg), "-o", str(png)])
            inputs += ["-i", str(png)]
            # Half a frame early so each frame gets exactly one overlay.
            enable = f"gte(t,{a - 0.01:.4f})*lt(t,{b - 0.01:.4f})"
            cur = f"v{i}"
            chain.append(f"[{prev}][{i + 1}:v]overlay=0:0:enable='{enable}'[{cur}]")
            prev = cur
        args.output.parent.mkdir(parents=True, exist_ok=True)
        run([args.ffmpeg, "-v", "error", "-y", *inputs,
             "-filter_complex", ";".join(chain), "-map", f"[{prev}]", "-an",
             "-c:v", "libx264", "-preset", "slow", "-crf", args.crf,
             "-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart",
             str(args.output)])


if __name__ == "__main__":
    main()
