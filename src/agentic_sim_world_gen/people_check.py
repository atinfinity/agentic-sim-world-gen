"""Counting what goes wrong when people walk to a seat and sit: pure functions, no Isaac needed.

scripts/isaac/check_people.py records, per frame, the person's position and every rigid body's pose; these
functions turn the recorded tracks into numbers: sideslip (speed across the body's facing direction), jumps (one
frame's lateral step) and furniture that moved (rigid bodies; `fixed` ones are left out).
Tracks are lists of (x, y) in metres, one entry per frame, at `fps` frames per second.
"""
from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence

SLIDE_SPEED = 0.25  # [m/s] smoothed speed across the body's facing direction above which a frame counts as sideslip
SLIDE_WINDOW = 0.2  # [s] window of the moving average of the velocity (walking sways the hips sideways)
JUMP_LATERAL = 0.15  # [m] lateral part of one frame's step above which it is a jump
FURNITURE_MOVE = 0.0001  # [m] 0.1 mm: a rigid body that moves further than this in a frame has moved
Track = Sequence[Sequence[float]]
def count_motion(track: Track, fps: float = 60.0, slide_speed: float = SLIDE_SPEED,
                 jump_lateral: float = JUMP_LATERAL, yaw: Sequence[float] | None = None,
                 seat_yaw: float | None = None, slide_window: float = SLIDE_WINDOW) -> dict:
    """Sideslip and jumps of one person's track.
    Headings: `yaw` is the body's heading per frame in radians (same length as `track`); `seat_yaw` is one heading
    for the whole track (the seat's facing). Jumps are measured across `seat_yaw` (the step just
    before sitting), sideslip across `yaw` (the body's facing). When only one of them is given it is used for
    both; with neither, the net displacement of the whole track is used. A normal turn (the body faces where it
    goes) has no lateral part; sliding along a direction other than the body's has. Sideslip counts every frame,
    also while turning: the feet slipping when the person turns is part of what we want to see.
    sideslip_frames: frames where the lateral speed exceeds `slide_speed` (sideslip_runs: the number of runs of
    consecutive such frames). The speed is the mean velocity over a centred window of `slide_window` seconds
    (shrunk at the ends), so hip sway and one-frame noise do not count. jumps: steps (every frame, moving or
    not) whose lateral part exceeds `jump_lateral`, listed in jump_list as {frame, lateral, along}.
    sideslip_ranges: the sideslip frames grouped into runs, as {start, end, frames, t_start, t_end} (frame
    indices inclusive, times in seconds)."""
    if yaw is not None and len(yaw) != len(track):
        raise ValueError("yaw must have one entry per track point")
    fallback = seat_yaw
    if fallback is None and len(track) > 1:
        fallback = math.atan2(track[-1][1] - track[0][1], track[-1][0] - track[0][0])
    half = max(1, round(slide_window * fps / 2))
    n = len(track)
    slide: list[int] = []
    jump_list: list[dict] = []
    max_speed = max_step = 0.0
    for i in range(1, n):
        a = seat_yaw if seat_yaw is not None else (yaw[i] if yaw is not None else fallback)
        hx, hy = math.cos(a), math.sin(a)
        dx, dy = track[i][0] - track[i - 1][0], track[i][1] - track[i - 1][1]
        lat = abs(-dx * hy + dy * hx)
        along = dx * hx + dy * hy
        max_step = max(max_step, lat)
        if lat > jump_lateral:
            jump_list.append({"frame": i, "lateral": round(lat, 4), "along": round(along, 4)})
        lo, hi = max(0, i - half), min(n - 1, i + half)
        b = yaw[i] if yaw is not None else fallback
        sx, sy = math.cos(b), math.sin(b)
        vx = (track[hi][0] - track[lo][0]) * fps / (hi - lo)
        vy = (track[hi][1] - track[lo][1]) * fps / (hi - lo)
        speed = abs(-vx * sy + vy * sx)
        max_speed = max(max_speed, speed)
        if speed > slide_speed:
            slide.append(i)
    runs = sum(1 for k, f in enumerate(slide) if k == 0 or f != slide[k - 1] + 1)
    ranges: list[dict] = []
    for f in slide:
        if ranges and f == ranges[-1]["end"] + 1:
            ranges[-1]["end"] = f
        else:
            ranges.append({"start": f, "end": f})
    for r in ranges:
        r["frames"] = r["end"] - r["start"] + 1
        r["t_start"], r["t_end"] = round(r["start"] / fps, 4), round(r["end"] / fps, 4)
    return {"sideslip_frames": len(slide), "sideslip_runs": runs, "sideslip_ranges": ranges, "max_lateral_speed": round(max_speed, 4),
            "max_lateral_step": round(max_step, 4), "jumps": len(jump_list), "jump_list": jump_list}
def thin_route(track: Track, fps: float = 60.0, max_points: int = 200, keep: Sequence[int] = ()) -> list[list[float]]:
    """The route as [[t, x, y], ...] (t in seconds, x/y in metres, rounded), thinned to about `max_points` entries
    by taking every n-th frame. The first and last frames and the frames in `keep` are always included."""
    n = len(track)
    if n == 0:
        return []
    step = max(1, math.ceil(n / max(2, max_points)))
    idx = sorted({*range(0, n, step), n - 1, *(k for k in keep if 0 <= k < n)})
    return [[round(i / fps, 4), round(float(track[i][0]), 4), round(float(track[i][1]), 4)] for i in idx]


def count_run(track: Track, fps: float = 60.0, sit_start: int | None = None, yaw: Sequence[float] | None = None,
              seat_yaw: float | None = None, route_points: int = 200, **kw) -> dict:
    """count_motion of one seat run: sideslip over the whole track (across the body's `yaw`), but jumps only over
    the sit section, from frame `sit_start` (the frame sit was issued; None = never sat: no sit section) to the end,
    measured across `seat_yaw`. max_lateral_step is the largest lateral step of the sit section;
    walk_max_lateral_step is the same for the walk before it (reference only, not part of the verdict).
    Each sideslip range gets a `phase` ("walk" before `sit_start`, "sit" from it; a range crossing it is split in
    two; with no `sit_start` every range is "walk"). `route` is thin_route of the track (about `route_points`
    entries, always with the sit_start frame) and `sit_start` is repeated in the result for plotting."""
    res = count_motion(track, fps, yaw=yaw, **kw)
    k = sit_start if sit_start is not None else len(track) - 1
    sit = count_motion(track[k:], fps, seat_yaw=seat_yaw, **kw)
    walk = count_motion(track[:k + 1], fps, seat_yaw=seat_yaw, **kw)
    if sit_start is None:
        ranges = [{**r, "phase": "walk"} for r in res["sideslip_ranges"]]
    else:
        ranges = []
        for r in res["sideslip_ranges"]:
            for a, b, ph in ((r["start"], min(r["end"], k - 1), "walk"), (max(r["start"], k), r["end"], "sit")):
                if a <= b:
                    ranges.append({"start": a, "end": b, "frames": b - a + 1, "t_start": round(a / fps, 4),
                                   "t_end": round(b / fps, 4), "phase": ph})
    res["sideslip_ranges"] = ranges
    res["sit_start"] = sit_start
    res["route"] = thin_route(track, fps, route_points, [] if sit_start is None else [sit_start])
    res.update({"jumps": sit["jumps"], "max_lateral_step": sit["max_lateral_step"],
                "walk_max_lateral_step": walk["max_lateral_step"],
                "jump_list": [{**j, "frame": j["frame"] + k} for j in sit["jump_list"]]})
    return res


def pick_spawn(center: Sequence[float], closest: Callable[[float, float], Sequence[float] | None],
               boxes: Sequence[Sequence[float]], clearance: float = 0.6, step: float = 0.25,
               reach: int = 20) -> tuple[float, float] | None:
    """Default start point: among navmesh points at least `clearance` metres from every box (minx, miny, maxx,
    maxy: footprints of all objects), the one nearest `center`. Candidates are a grid of `step` around `center`
    (+-`reach` steps), each snapped by `closest(x, y)` (navmesh point or None) and kept only when the snap
    moved < 5 cm (i.e. the grid point itself is on the navmesh). None when there is none."""
    def clear(x: float, y: float) -> bool:
        return all(max(b[0] - x, x - b[2], b[1] - y, y - b[3]) >= clearance for b in boxes)
    cand = sorted(((center[0] + step * i, center[1] + step * j) for i in range(-reach, reach + 1)
                   for j in range(-reach, reach + 1)), key=lambda p: math.dist(p, (center[0], center[1])))
    for p in cand:
        q = closest(p[0], p[1])
        if q is not None and math.dist(p, (q[0], q[1])) < 0.05 and clear(q[0], q[1]):
            return float(q[0]), float(q[1])
    return None


def count_furniture(poses: Mapping[str, Track], fixed: Sequence[str] = (), move_tol: float = FURNITURE_MOVE) -> dict:
    """Per rigid body: the number of frames whose position differs from the previous frame by more than `move_tol`,
    and the final offset from the first frame. `poses` maps a name to per-frame (x, y[, z]); names in `fixed`
    are left out. `watched` is how many bodies were looked at: 0 means nothing could move, not that nothing did."""
    items = {}
    for name, tr in poses.items():
        if name in fixed or len(tr) < 2:
            continue
        moved = sum(1 for a, b in itertools.pairwise(tr) if math.dist(a, b) > move_tol)
        items[name] = {"moved_frames": moved, "final_offset": round(math.dist(tr[0], tr[-1]), 4)}
    return {"items": items, "watched": len(items), "moved": sorted(k for k, v in items.items()
                                            if v["moved_frames"] or v["final_offset"] > move_tol),
            "moved_frames": sum(v["moved_frames"] for v in items.values()),
            "max_final_offset": max((v["final_offset"] for v in items.values()), default=0.0)}


def furniture_result(poses: Mapping[str, Track], n_seats: int, fixed: Sequence[str] = (),
                     move_tol: float = FURNITURE_MOVE) -> tuple[dict, str]:
    """(count_furniture of the run, its scope): "run" when several seats share one run (the furniture is reported
    once for the run), "seat" for a run of a single seat."""
    return count_furniture(poses, fixed, move_tol), ("run" if n_seats > 1 else "seat")


def table(rows: Sequence[Mapping]) -> str:
    """A short text table of per-seat results (keys: seat, status, sideslip_frames, jumps, moved, max_final_offset,
    and watched / furniture_scope from count_furniture and the run). The furniture columns read "n/a" when no body
    was watched (`watched` 0) and "run" when the figure is the whole run's (`furniture_scope` "run", --together:
    the same on every row); a last line then gives the run's figure once. Rows without `watched` print as before."""
    head = ("seat", "status", "slide", "jumps", "sit_step[m]", "furn_moved", "furn_off[mm]")
    lines = [" ".join(f"{h:<14}" for h in head)]
    for r in rows:
        furn = (len(r.get("moved", [])), round(1000 * r.get("max_final_offset", 0.0), 2))
        if r.get("watched") == 0:
            furn = ("n/a", "n/a")
        elif r.get("furniture_scope") == "run":
            furn = ("run", "run")
        cells = (r.get("seat", ""), r.get("status", ""), r.get("sideslip_frames", 0), r.get("jumps", 0),
                 r.get("max_lateral_step", 0.0), *furn)
        lines.append(" ".join(f"{c!s:<14}" for c in cells))
    runs = [r for r in rows if r.get("furniture_scope") == "run"]
    if runs:
        if runs[0].get("watched") == 0:
            lines.append("furniture (whole run): n/a, no rigid body to watch")
        else:
            moved = sorted({m for r in runs for m in r.get("moved", [])})
            off = max(round(1000 * r.get("max_final_offset", 0.0), 2) for r in runs)
            lines.append(f"furniture (whole run): moved {len(moved)} ({', '.join(moved) or '-'}), "
                         f"max offset {off} mm, watched {runs[0].get('watched', '?')}")
    return "\n".join(lines)
