"""Picking what to look at after a people check: plot / shot / video, as pure functions (no Isaac needed).
scripts/isaac/check_people.py runs the people check and writes a report (see agentic_sim_world_gen.people_check); `choose`
reads that report and decides which seats get a top-view plot, a still shot or a video clip, and which frames a
clip covers. `plot` draws the top view (matplotlib is imported inside it, only the standard library is needed to
import this module). Frames are indices into the per-frame track at `report["fps"]` frames per second.

Report keys used (all optional except `seats`): fps, spawn, scene, and per seat: seat, status, frames, jumps,
jump_list, sideslip_ranges, sit_start, route. `scene` (written by check_people.py) holds what the plot needs of
the room: {"res": m per cell, "origin": [x, y] of cell (0, 0), "grid": rows of "0101..." (row j is y = origin_y +
j * res, character i is x = origin_x + i * res; "1" = navmesh), "floor": [minx, miny, maxx, maxy], "objects":
{name: [minx, miny, maxx, maxy]}, "seats": [{"seat", "hips": [x, y], "front": [x, y], "yaw"}]}.
"""
from __future__ import annotations

import math
import shlex
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

PAD_S = 2.0  # [s] a clip starts this long before and ends this long after the problem
MAX_CLIP_S = 8.0  # [s] longest clip
BIG_SLIDE_FRAMES = 30  # a sideslip range of this many frames or more is worth a clip of its own
MAX_CLIPS_PER_SEAT = 2
MODES = ("none", "auto", "plot", "shot", "video")
CAMERA_OFFSET_DEG = 30.0  # the camera stands this far round from straight in front of the seat
SLIDE_COLOR = "#e01b24"
def has_track(row: Mapping) -> bool:
    """Whether a seat's row has a recorded route (a failed child's row has only seat and status)."""
    return bool(row.get("route")) and not str(row.get("status", "")).startswith("error")
def seated(row: Mapping) -> bool:
    return row.get("status") == "sat"
def _last_frame(row: Mapping, fps: float) -> int:
    if row.get("frames"):
        return int(row["frames"]) - 1
    route = row.get("route") or []
    return max(0, round(route[-1][0] * fps)) if route else 0
def problem_spans(row: Mapping, big_slide_frames: int = BIG_SLIDE_FRAMES) -> list[tuple[int, int, str]]:
    """The frame spans (first, last, what) of one seat that deserve a look: every jump (one frame) and every
    sideslip range of `big_slide_frames` frames or more."""
    out = [(int(j["frame"]), int(j["frame"]), f"jump {j.get('lateral', 0):.2f} m") for j in row.get("jump_list") or []]
    out += [(int(r["start"]), int(r["end"]), f"slide {r['end'] - r['start'] + 1} frames")
            for r in row.get("sideslip_ranges") or [] if r["end"] - r["start"] + 1 >= big_slide_frames]
    return sorted(out)
def clip_windows(spans: Sequence[tuple[int, int, str]], fps: float, last: int, pad_s: float = PAD_S,
                 max_clip_s: float = MAX_CLIP_S, max_clips: int = MAX_CLIPS_PER_SEAT) -> list[dict]:
    """Frame windows {frames: [a, b], what} for `spans`: each span padded by `pad_s` seconds both sides,
    overlapping ones merged, a window longer than `max_clip_s` cut to that length around the middle of its
    problem frames, clamped to 0..`last`. At most `max_clips` (the longest), in time order."""
    pad = round(pad_s * fps)
    cap = max(1, round(max_clip_s * fps))
    groups: list[list] = []  # [first, last, [what]] of the problem frames, merged when their padded windows meet
    for a, b, what in sorted(spans):
        if groups and a - pad <= groups[-1][1] + pad:
            groups[-1][1] = max(groups[-1][1], b)
            groups[-1][2].append(what)
        else:
            groups.append([a, b, [what]])
    wins = []
    for a, b, whats in groups:
        lo, hi = a - pad, b + pad
        if hi - lo + 1 > cap:
            mid = (a + b) // 2
            lo = mid - cap // 2
            hi = lo + cap - 1
        lo, hi = max(0, lo), min(last, hi)
        wins.append({"frames": [lo, hi], "what": ", ".join(whats)})
    wins = sorted(wins, key=lambda w: w["frames"][0] - w["frames"][1])[:max_clips]
    return sorted(wins, key=lambda w: w["frames"][0])
def choose(report: Mapping, mode: str, pad_s: float = PAD_S, max_clip_s: float = MAX_CLIP_S,
           big_slide_frames: int = BIG_SLIDE_FRAMES) -> list[dict]:
    """What to make for `report`: a list of {kind: plot|shot|video, seat: id or None, file, reason[, frames:
    [a, b]]}. `file` is the name the output will have in the viz directory (nothing is written here).
    auto: seats that did not sit (status not "sat", errors too) get a shot (not when there is no track) and one
    plot for all of them; seats with jumps or a big sideslip range get a video of each (at most 2) around it; when
    nothing is wrong, one plot ("all seated, no jumps"; "no seats checked" when the report has no seats at all).
    plot / shot / video: only that kind, for every seat
    (a video of a seat with no problem is around sit_start). none: nothing."""
    if mode not in MODES:
        raise ValueError(f"viz mode must be one of {MODES}, not {mode!r}")
    fps = float(report.get("fps") or 60.0)
    rows = list(report.get("seats") or [])

    def clips(row: Mapping, always: bool) -> list[dict]:
        if not has_track(row):
            return []
        last = _last_frame(row, fps)
        wins = clip_windows(problem_spans(row, big_slide_frames), fps, last, pad_s, max_clip_s)
        if not wins and always:
            c = row["sit_start"] if row.get("sit_start") is not None else last
            pad = round(pad_s * fps)
            wins = [{"frames": [max(0, c - pad), min(last, c + pad)],
                     "what": "around sit_start" if row.get("sit_start") is not None else "end of track"}]
        return [{"kind": "video", "seat": row["seat"], "file": f"clip_{row['seat']}_{n}.mp4",
                 "reason": f"{row['seat']}: {w['what']}", "frames": w["frames"]} for n, w in enumerate(wins, 1)]

    def shot(row: Mapping, why: str) -> list[dict]:
        if not has_track(row):
            return []
        return [{"kind": "shot", "seat": row["seat"], "file": f"shot_{row['seat']}.png", "reason": why}]

    def plot(why: str) -> dict:
        return {"kind": "plot", "seat": None, "file": "plot.png", "reason": why}
    if mode == "none":
        return []
    if mode == "plot":
        return [plot("all seats")]
    if mode == "shot":
        return [v for r in rows for v in shot(r, f"{r['seat']}: {r.get('status', '')}")]
    if mode == "video":
        return [v for r in rows for v in clips(r, True)]
    out: list[dict] = []
    failed = [r for r in rows if not seated(r)]
    for r in failed:
        out += shot(r, f"{r['seat']}: {r.get('status') or 'not seated'}")
    if failed:
        out.append(plot("did not sit: " + ", ".join(r["seat"] for r in failed)))
    for r in rows:
        out += clips(r, False)
    if not out:
        out.append(plot("all seated, no jumps" if rows else "no seats checked"))
    return out
def camera_azimuth(seat_yaw: float, offset_deg: float = CAMERA_OFFSET_DEG) -> float:
    """Azimuth in degrees (0..360, counter-clockwise from +X, as view.dollhouse_camera takes it) of a camera in
    front of a seat and `offset_deg` round to the side; `seat_yaw` is the direction the seat faces, in radians."""
    return (math.degrees(seat_yaw) + offset_deg) % 360.0
def ffmpeg_cmd(frames_dir: str | Path, fps: float, out: str | Path, slow: float = 0.5) -> list[str]:
    """The ffmpeg command that turns `frames_dir`/%05d.png (recorded at `fps`) into an H.264 mp4 at `slow` times
    the speed (0.5 = half speed: each frame lasts 1 / (fps * slow) seconds)."""
    return ["ffmpeg", "-y", "-loglevel", "error", "-framerate", f"{fps * slow:g}", "-i", str(Path(frames_dir) / "%05d.png"),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", str(out)]
def viz_lines(viz: Sequence[Mapping]) -> list[str]:
    """The lines printed under the table: `kind file — reason` (the file is shown as given), with the frame
    window of a clip, `reproduced=...` once known and the error when the file could not be made."""
    lines = []
    for v in viz:
        extra = ""
        if v.get("frames"):
            extra += f" frames {v['frames'][0]}-{v['frames'][1]}"
        if "reproduced" in v:
            extra += f" reproduced={str(bool(v['reproduced'])).lower()}"
        if v.get("error"):
            extra += f" ERROR: {v['error']}"
        lines.append(f"{v['kind']} {v.get('file', '')} — {v.get('reason', '')}{extra}")
    return lines
def nothing_made_line(skipped: Sequence[str]) -> str:
    """The one line printed when --viz was asked for and nothing was made: which kinds were skipped (and why),
    or that the report had nothing for the chosen mode."""
    if skipped:
        return f"viz: nothing made ({', '.join(skipped)} skipped: needs the Isaac Sim children, not run with --from-report)"
    return "viz: nothing made (nothing in this report calls for it)"
def plot_command(report_path: str, out_dir: str) -> str:
    """The command line that draws the plot from a saved report in the project venv (shown when plotting failed)."""
    return f"uv run --extra viz python scripts/isaac/check_people.py --viz plot --from-report {shlex.quote(report_path)} " \
           f"--viz-dir {shlex.quote(out_dir)}"
def grid_origin(floor: Sequence[float], res: float) -> list[float]:
    """World xy of cell (0, 0) of the navmesh grid: the middle of the floor box's lower-left cell."""
    return [floor[0] + res / 2, floor[1] + res / 2]
def grid_rows(closest: Callable[[float, float], Sequence[float] | None], floor: Sequence[float], res: float,
              tol: float = 0.01) -> list[str]:
    """Navmesh occupancy of the floor box [minx, miny, maxx, maxy] as rows of "0101..." (row j at y = origin_y +
    j * res, character i at x = origin_x + i * res, origin = `grid_origin`). A cell is "1" when `closest(x, y)` (the
    navmesh point nearest to it, (x, y, ...) or None) is within `tol` metres of it in the plane."""
    ox, oy = grid_origin(floor, res)
    nx = max(0, math.ceil((floor[2] - floor[0]) / res - 1e-9))
    ny = max(0, math.ceil((floor[3] - floor[1]) / res - 1e-9))
    rows = []
    for j in range(ny):
        y = oy + j * res
        row = []
        for i in range(nx):
            x = ox + i * res
            q = closest(x, y)
            row.append("1" if q is not None and math.hypot(q[0] - x, q[1] - y) < tol else "0")
        rows.append("".join(row))
    return rows
def keep_files(plan: Sequence[Mapping], written: Sequence[str]) -> tuple[list[str], list[str]]:
    """Which of the shot files the children `written` (names or paths) to keep and which to delete: a file is kept
    when a `shot` item of `plan` (from choose) has its name, the rest (shots of seats that sat fine in auto) go."""
    wanted = {Path(v["file"]).name for v in plan if v.get("kind") == "shot"}
    keep = [w for w in written if Path(w).name in wanted]
    return keep, [w for w in written if Path(w).name not in wanted]
def parse_record(text: str) -> tuple[int, int]:
    """`--record A:B` -> (A, B), the first and last frame to record."""
    a, _, b = text.partition(":")
    lo, hi = int(a), int(b)
    if lo < 0 or hi < lo:
        raise ValueError(f"--record wants A:B with 0 <= A <= B, not {text!r}")
    return lo, hi
def normal_mode(path) -> None:
    """Give a file the permissions a plain open() would (0o666 minus the umask); the viewport capture writes 0o600."""
    import os

    mask = os.umask(0)
    os.umask(mask)
    os.chmod(path, 0o666 & ~mask)
def record_name(n: int, first: int) -> str:
    """File name of the capture asked for at track frame n of a clip starting at frame `first`."""
    return f"{n - first:05d}.png"
def record_log_line(n: int, first: int, app_frame: int) -> str:
    """One line of captures.log: which file was asked for at which track frame and the app's own update counter (independent of the loop index; to check the lag)."""
    return f"{record_name(n, first)} track={n} app={app_frame}"
def child_args(seat: str, opts: Sequence[str], shot: str | None = None, record: tuple[int, int] | None = None,
               record_dir: str | None = None) -> list[str]:
    """The arguments the parent gives a one-seat child: `--one-seat SEAT`, the shared options, `--shot PATH` when it
    should take a still and `--record A:B --record-dir D` when it should record frames A..B."""
    out = ["--one-seat", seat, *opts]
    if shot:
        out += ["--shot", str(shot)]
    if record:
        if not record_dir:
            raise ValueError("record needs record_dir")
        out += ["--record", f"{record[0]}:{record[1]}", "--record-dir", str(record_dir)]
    return out
def reproduced(row: Mapping, a: int, b: int, big_slide_frames: int = BIG_SLIDE_FRAMES) -> bool:
    """Whether the recording run of a seat (its report `row`) shows a problem (a jump, or a big sideslip range) at
    frames overlapping a..b, i.e. the clip shows what the first run counted."""
    return any(lo <= b and hi >= a for lo, hi, _ in problem_spans(row, big_slide_frames))
def _seg(route: Sequence[Sequence[float]], t0: float, t1: float) -> list:
    return [p for p in route if t0 - 1e-6 <= p[0] <= t1 + 1e-6]
def plot(report: Mapping, out: str | Path, seats: Sequence[str] | None = None) -> Path:
    """Draw the top view of the people check to the png `out` (needs matplotlib; the Agg backend is used):
    the floor, navmesh grid and object boxes of `report["scene"]` when it has them, the start point, each seat's
    route (walk solid, sit dotted), sideslip ranges in red, the sit_start frame as a diamond, the seat's hips
    and an arrow to its front. Without `scene` only the routes are drawn. `seats` limits it to those ids."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.patches import Rectangle
    scene = report.get("scene") or {}
    fps = float(report.get("fps") or 60.0)
    rows = [r for r in report.get("seats") or [] if has_track(r) and (seats is None or r["seat"] in seats)]
    cols = plt.get_cmap("tab10")
    fig, ax = plt.subplots(figsize=(8, 8), dpi=110)
    try:
        fl = scene.get("floor")
        if fl:
            ax.add_patch(Rectangle((fl[0], fl[1]), fl[2] - fl[0], fl[3] - fl[1], fill=False, lw=2.0, ec="#444"))
        grid = scene.get("grid")
        if grid:
            res = float(scene.get("res", 0.05))
            ox, oy = scene.get("origin", [0.0, 0.0])
            data = [[1.0 if c == "1" else 0.0 for c in row] for row in grid]
            width = max((len(r) for r in data), default=0)
            data = [r + [0.0] * (width - len(r)) for r in data]
            ax.imshow(data, origin="lower", cmap="Greens", vmin=0, vmax=2, alpha=0.35, interpolation="nearest",
                      extent=(ox - res / 2, ox + (width - 0.5) * res, oy - res / 2, oy + (len(data) - 0.5) * res), zorder=0)
        for name, b in (scene.get("objects") or {}).items():
            ax.add_patch(Rectangle((b[0], b[1]), b[2] - b[0], b[3] - b[1], fc="#e0b060", ec="k", lw=0.6, alpha=0.5))
            ax.text((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, name, ha="center", va="center", fontsize=5.5)
        for s in scene.get("seats") or []:
            ax.plot(*s["hips"], "o", ms=3.5, color="#888", zorder=3)
            if s.get("front"):
                ax.annotate("", xy=s["front"], xytext=s["hips"], arrowprops={"arrowstyle": "->", "color": "#666", "lw": 1.2})
        if report.get("spawn"):
            ax.plot(*report["spawn"][:2], "*", ms=15, color="#c01c28", zorder=7)
        for k, r in enumerate(rows):
            col, route = cols(k % 10), r["route"]
            ts = r["sit_start"] / fps if r.get("sit_start") is not None else None
            walk, sit = (_seg(route, 0, ts), _seg(route, ts, 1e9)) if ts is not None else (route, [])
            ax.plot([p[1] for p in walk], [p[2] for p in walk], "-", color=col, lw=1.6)
            ax.plot([p[1] for p in sit], [p[2] for p in sit], ":", color=col, lw=2.2)
            for g in r.get("sideslip_ranges") or []:
                pts = _seg(route, g["t_start"] - 0.5 / fps, g["t_end"] + 0.5 / fps)
                if len(pts) >= 2:
                    ax.plot([p[1] for p in pts], [p[2] for p in pts], "-", color=SLIDE_COLOR, lw=5, alpha=0.55,
                            solid_capstyle="round")
                else:
                    near = min(route, key=lambda p: abs(p[0] - g["t_start"]))
                    ax.plot(near[1], near[2], "o", color=SLIDE_COLOR, ms=6, alpha=0.7, zorder=4)
            if ts is not None:
                sp = min(route, key=lambda p: abs(p[0] - ts))
                ax.plot(sp[1], sp[2], "D", ms=8, mfc="w", mec=col, mew=2, zorder=6)
            ax.plot(route[-1][1], route[-1][2], "o", ms=6, color=col, zorder=6)
            ax.annotate(r["seat"], (route[-1][1], route[-1][2]), xytext=(6, 6), textcoords="offset points", color=col,
                        fontsize=9, fontweight="bold")
        handles = [Line2D([], [], marker="*", ls="", ms=12, color="#c01c28", label="start point"),
                   Line2D([], [], color="k", lw=1.6, label="walk"),
                   Line2D([], [], color="k", lw=2.2, ls=":", label="sit (after sit was issued)"),
                   Line2D([], [], color=SLIDE_COLOR, lw=5, alpha=0.55, label="sideslip range"),
                   Line2D([], [], marker="D", ls="", ms=8, mfc="w", mec="k", mew=2, label="sit_start"),
                   Line2D([], [], marker="o", ls="", ms=4, color="#888", label="seat (hips)")]
        ax.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, -0.07), ncol=3, fontsize=7.5, frameon=False)
        ax.set_aspect("equal")
        ax.autoscale_view()
        ax.set_xlabel("x [m]")
        ax.set_ylabel("y [m]")
        ax.set_title("people check: routes (red = sideslip)")
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        fig.tight_layout()
        fig.savefig(out, bbox_inches="tight")
    finally:
        plt.close(fig)
    return out
