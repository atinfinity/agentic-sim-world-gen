"""Score a SLAM map against the scene.

- truth(): the map a perfect 2D LiDAR would make: agentic_sim_world_gen.nav's grid in a thin band at the LiDAR's height, so table tops
  and low boxes the LiDAR does not see are not in it (nav/map.* holds everything the robot could hit).
- load_map(): a map_server map (yaml + pgm / png), as map_saver_cli writes it.
- evaluate(): aligns the SLAM map to the truth (a small shift and rotation: SLAM's frame is its own) and compares.
  Distances are to the true *surfaces* (occupied cells next to free floor), not to the solid behind them, so a wall
  mapped 10 cm too deep is 10 cm off. Doorways do not count: a door may be open or closed while mapping.

Pure Python (Pillow reads the image and draws the picture).
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentic_sim_world_gen import nav
from agentic_sim_world_gen.nav import FREE, OCCUPIED, UNKNOWN, Grid

if TYPE_CHECKING:
    from agentic_sim_world_gen.scene.spec import ResolvedScene

Pose = tuple[float, float, float]  # x, y [m], yaw [rad]: SLAM map frame -> scene frame

FORMAT_VERSION = 1
BAND = 0.02  # [m] the truth is the slice scan height +- this
DOOR_MARGIN = 0.15  # [m] around a doorway that is left out of the score (the leaf, its frame)
ALIGN_XY, ALIGN_YAW = 0.5, math.radians(6)  # the search around each initial pose
ALIGN_POINTS = 400  # occupied SLAM cells used for the search
ALIGN_CLIP = 0.5  # [m] a cell farther than this from any surface counts as this far
MISSED_SHARE = 0.5  # an object is missing when at least this share of its explored surface was not found
MISSED_CELLS = 3


@dataclass
class Truth:
    grid: Grid
    ignore: set[tuple[int, int]] = field(default_factory=set)  # doorway cells


def truth(scene: ResolvedScene, scan_z: float, resolution: float = nav.RESOLUTION) -> tuple[Truth, list[str]]:
    """The scene's bbox grid at the LiDAR's height. Water is free here (a LiDAR looks over it)."""
    from agentic_sim_world_gen.layout.room import RoomGeometry

    robot = nav.Robot(height=scan_z + BAND, min_height=max(0.0, scan_z - BAND), step=scan_z)
    g, warnings = nav.build(scene, robot, resolution, from_floor=False)
    g.kept.clear()  # with_occupancy: the colliders alone say what the LiDAR meets
    for (i, j), who in list(g.owner.items()):
        if who.startswith("area:"):
            g.cells[j][i] = FREE
            del g.owner[(i, j)]
    out = Truth(g)
    for w in RoomGeometry(scene.spec.room).walls:
        for o in w.openings:
            if o.kind == "window":
                continue
            a, b = w.interval(o)
            half = w.thickness / 2 + DOOR_MARGIN
            out.ignore.update(g.cells_in(w.rect(a - DOOR_MARGIN, b + DOOR_MARGIN, -half, half)))
    return out, warnings


def close_walls(t: Truth, boxes: Grid) -> None:
    """The walls of the bbox grid `boxes` are a little thicker than their colliders. The strip left over is floor on the
    side of the room (or the wall behind it would touch no floor and not count as a surface) and unknown behind the wall.
    fill_solids runs while all of it is unknown: a gap behind furniture must not open into the room along the strip."""
    g = t.grid
    strip = {(i, j) for (i, j), who in boxes.owner.items()
             if who.startswith("wall:") and (i, j) not in t.ignore and g.cells[j][i] == FREE}
    for i, j in strip:
        g.cells[j][i] = UNKNOWN
    fill_solids(g, boxes)

    def floor(i: int, j: int) -> bool:
        return 0 <= i < g.nx and 0 <= j < g.ny and g.cells[j][i] == FREE and (i, j) not in t.ignore

    for i, j in [(i, j) for i, j in strip if floor(i - 1, j) or floor(i + 1, j) or floor(i, j - 1) or floor(i, j + 1)]:
        g.cells[j][i] = FREE


def fill_solids(g: Grid, boxes: Grid) -> None:
    """The colliders are shells: make the free cells shut inside an object occupied. Those are the free regions of `g`
    (4 neighbors) that hold no cell that is free in the bbox grid `boxes`."""
    seen = [[False] * g.nx for _ in range(g.ny)]
    for j0 in range(g.ny):
        for i0 in range(g.nx):
            if seen[j0][i0] or g.cells[j0][i0] != FREE:
                continue
            seen[j0][i0] = True
            region, inside = [(i0, j0)], True
            for i, j in region:  # grows while it is read
                inside = inside and boxes.cells[j][i] != FREE
                for a, b in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
                    if 0 <= a < g.nx and 0 <= b < g.ny and not seen[b][a] and g.cells[b][a] == FREE:
                        seen[b][a] = True
                        region.append((a, b))
            if inside:
                for i, j in region:
                    g.cells[j][i] = OCCUPIED


# --- the SLAM map ---------------------------------------------------------------------------------------


def load_map(path: str | Path) -> tuple[Grid, float]:
    """(grid, yaw of its origin [rad]) of a map_server map. ValueError when it cannot be read as one."""
    from PIL import Image

    path = Path(path)
    if not path.is_file():
        raise ValueError(f"{path} not found")
    try:
        meta = nav.read_yaml(path.read_text(encoding="utf-8"))
        image, res = meta["image"], float(meta["resolution"])
        ox, oy, yaw = (float(v) for v in meta["origin"])
        occ_t, free_t = float(meta.get("occupied_thresh", 0.65)), float(meta.get("free_thresh", 0.196))
        negate, mode = int(meta.get("negate", 0)), str(meta.get("mode", "trinary"))
    except (OSError, UnicodeDecodeError, KeyError, TypeError, ValueError) as e:
        raise ValueError(f"{path} is not a map_server yaml ({e!r}); expected image, resolution and origin [x, y, yaw]") from e
    if not math.isfinite(res) or res <= 0:
        raise ValueError(f"{path}: resolution {res} must be positive")
    if mode not in ("trinary", "scale"):
        raise ValueError(f"{path}: mode {mode!r} is not supported (trinary or scale)")
    f = path.parent / str(image)  # an absolute image path replaces the folder
    try:
        with Image.open(f) as im:
            alpha = im.getchannel("A").tobytes() if "A" in im.getbands() else None
            im = im.convert("L")
            nx, ny, data = im.width, im.height, im.tobytes()
    except (OSError, SyntaxError) as e:
        raise ValueError(f"{f}: cannot read the map image ({e})") from e
    if nx * ny > 4 * nav.MAX_CELLS:
        raise ValueError(f"{f}: {nx} x {ny} cells is too large (at most {4 * nav.MAX_CELLS})")

    def value(v: int) -> int:
        # 205 is "unknown" in every map_saver; with a free_thresh above 0.196 (older maps of
        # agentic-sim-world-gen have 0.25) the formula alone would call it free
        if v == UNKNOWN and not negate:
            return UNKNOWN
        p = (v if negate else 255 - v) / 255
        return OCCUPIED if p > occ_t else FREE if p < free_t else UNKNOWN

    table = [value(v) for v in range(256)]
    rows = [[table[v] for v in data[(ny - 1 - j) * nx:(ny - j) * nx]] for j in range(ny)]
    if alpha is not None:
        for j in range(ny):
            for i in range(nx):
                if alpha[(ny - 1 - j) * nx + i] == 0:
                    rows[j][i] = UNKNOWN
    return Grid(ox, oy, res, nx, ny, rows, source="slam"), yaw


def _cells(g: Grid, yaw: float, value: int) -> list[tuple[float, float]]:
    """Centers of the cells of that value in the map's frame (the origin's yaw turns the grid about its corner)."""
    c, s = math.cos(yaw), math.sin(yaw)
    out = []
    for j, row in enumerate(g.cells):
        for i, v in enumerate(row):
            if v == value:
                u, w = (i + 0.5) * g.res, (j + 0.5) * g.res
                out.append((g.x0 + c * u - s * w, g.y0 + s * u + c * w))
    return out


def _move(p: Pose, pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    c, s = math.cos(p[2]), math.sin(p[2])
    return [(p[0] + c * x - s * y, p[1] + s * x + c * y) for x, y in pts]


def _inverse(p: Pose) -> Pose:
    c, s = math.cos(p[2]), math.sin(p[2])
    return (-c * p[0] - s * p[1], s * p[0] - c * p[1], -p[2])


# --- comparison -----------------------------------------------------------------------------------------


def surfaces(g: Grid) -> list[tuple[int, int]]:
    """Occupied cells with a free cell beside them (the 8 neighbors)."""
    out = []
    for j in range(g.ny):
        for i in range(g.nx):
            if g.cells[j][i] == OCCUPIED and any(
                    g.cells[b][a] == FREE for b in range(max(0, j - 1), min(g.ny, j + 2))
                    for a in range(max(0, i - 1), min(g.nx, i + 2))):
                out.append((i, j))
    return out


def _field(g: Grid, cells: list[tuple[int, int]]) -> list[list[float]]:
    """Distance [m] from each cell's center to the nearest of `cells`."""
    seed = [[False] * g.nx for _ in range(g.ny)]
    for i, j in cells:
        seed[j][i] = True
    return [[d * g.res for d in row] for row in nav._edt(seed)]


def _dist(g: Grid, f: list[list[float]], x: float, y: float) -> float:
    """The field at a point; outside the grid, the distance to the grid is added."""
    i, j = int(math.floor((x - g.x0) / g.res)), int(math.floor((y - g.y0) / g.res))
    a, b = min(max(i, 0), g.nx - 1), min(max(j, 0), g.ny - 1)
    d = f[b][a]
    return d if (a, b) == (i, j) else d + math.hypot(i - a, j - b) * g.res


def align(g: Grid, f: list[list[float]], pts: list[tuple[float, float]], initials: list[Pose]) -> tuple[Pose, Pose, float]:
    """(pose, the initial pose it was found from, mean clipped distance): the pose near one of `initials` that puts
    `pts` closest to the surfaces. A grid search over +-ALIGN_XY / +-ALIGN_YAW, then halving steps."""
    step = max(1, len(pts) // ALIGN_POINTS)
    some = pts[::step]
    # turn about the points' center: shift and rotation are then nearly independent
    mx, my = sum(p[0] for p in some) / len(some), sum(p[1] for p in some) / len(some)
    rel = [(x - mx, y - my) for x, y in some]

    def cost(cx: float, cy: float, yaw: float) -> float:
        c, s = math.cos(yaw), math.sin(yaw)
        return sum(min(ALIGN_CLIP, _dist(g, f, cx + c * x - s * y, cy + s * x + c * y)) for x, y in rel) / len(rel)

    best: tuple[float, float, float, float, Pose] | None = None
    dxy, dyaw = ALIGN_XY / 5, ALIGN_YAW / 3
    for init in initials:
        (cx, cy), = _move(init, [(mx, my)])
        # nearest first, and only a clearly lower cost moves on: a featureless corridor keeps the initial pose
        tries = sorted(((a, b, t) for a in range(-5, 6) for b in range(-5, 6) for t in range(-3, 4)),
                       key=lambda k: k[0] ** 2 + k[1] ** 2 + k[2] ** 2)
        for a, b, t in tries:
            q = (cx + a * dxy, cy + b * dxy, init[2] + t * dyaw)
            v = cost(*q)
            if best is None or v < best[0] - 1e-6:
                best = (v, *q, init)
    assert best is not None
    v, x, y, yaw, init = best
    while dxy > 0.004:
        dxy, dyaw = dxy / 2, dyaw / 2
        moved = True
        while moved:
            moved = False
            for a, b, t in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                w = cost(x + a * dxy, y + b * dxy, yaw + t * dyaw)
                if w < v - 1e-6:
                    v, x, y, yaw, moved = w, x + a * dxy, y + b * dxy, yaw + t * dyaw, True
    c, s = math.cos(yaw), math.sin(yaw)
    return (x - c * mx + s * my, y - s * mx - c * my, yaw), init, v


def _percentile(v: list[float], q: float) -> float:
    s = sorted(v)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


def _reached(g: Grid, start: tuple[float, float] | None) -> list[list[bool]]:
    """The free cells joined to `start` (within 1 m of it), else to the largest free area."""
    comp, sizes = nav._components([[v == FREE for v in row] for row in g.cells])
    if not sizes:
        return [[False] * g.nx for _ in range(g.ny)]
    k = max(range(len(sizes)), key=sizes.__getitem__)
    if start is not None:
        near = [(math.dist(g.center(i, j), start), comp[j][i]) for j in range(g.ny) for i in range(g.nx) if comp[j][i] >= 0]
        d, c = min(near)
        if d <= 1.0:
            k = c
    return [[v == k for v in row] for row in comp]


def evaluate(t: Truth, slam: Grid, slam_yaw: float, start: Pose | None = None, tolerance: float | None = None,
             search: bool = True, initial: Pose | None = None) -> dict[str, Any]:
    """The report (private keys _marks, _slam for picture()). `start` is the robot's start pose in the scene: SLAM
    begins there, so its map frame is either the scene's or has its origin there; both are tried unless `initial`
    gives the pose. search=False compares at the (better) initial pose as it is. ValueError without anything to compare."""
    g = t.grid
    tol = tolerance if tolerance is not None else max(0.1, 2 * max(g.res, slam.res))
    walls = [c for c in surfaces(g) if c not in t.ignore]
    if not walls:
        raise ValueError("the scene has nothing at the LiDAR's height: there is no surface to compare with")
    pts = _cells(slam, slam_yaw, OCCUPIED)
    if not pts:
        raise ValueError("the SLAM map has no occupied cell")
    f = _field(g, walls)
    initials: list[Pose] = [initial] if initial else [(0.0, 0.0, 0.0), *([start] if start else [])]
    if search:
        pose, init, _ = align(g, f, pts, initials)
    else:
        some = pts[::max(1, len(pts) // ALIGN_POINTS)]
        init = min(initials, key=lambda p: sum(min(ALIGN_CLIP, _dist(g, f, *q)) for q in _move(p, some)))
        pose = init

    # accuracy: each occupied SLAM cell against the nearest surface
    dist: list[float] = []
    good, extra = [], []
    for q in _move(pose, pts):
        c = g.cell(q)
        if c in t.ignore:
            continue
        d = _dist(g, f, *q)
        dist.append(d)
        (good if d <= tol else extra).append(q)
    if not dist:
        raise ValueError("every occupied cell of the SLAM map is in a doorway after the alignment")

    # completeness: each true surface against the SLAM map, looked up in the SLAM map's own grid
    sf = _field(slam, [(i, j) for j in range(slam.ny) for i in range(slam.nx) if slam.cells[j][i] == OCCUPIED])
    back = _inverse(pose)
    c0, s0 = math.cos(slam_yaw), math.sin(slam_yaw)

    def in_slam(p: tuple[float, float]) -> tuple[float, float]:
        """A scene point in the frame of the SLAM grid's rows and columns."""
        (x, y), = _move(back, [p])
        x, y = x - slam.x0, y - slam.y0
        return (slam.x0 + c0 * x + s0 * y, slam.y0 - s0 * x + c0 * y)

    known = [[False] * g.nx for _ in range(g.ny)]  # floor the SLAM map calls free or occupied
    freed = [[False] * g.nx for _ in range(g.ny)]
    for j in range(g.ny):
        for i in range(g.nx):
            if g.cells[j][i] == UNKNOWN:
                continue
            c = slam.cell(in_slam(g.center(i, j)))
            v = slam.cells[c[1]][c[0]] if c else UNKNOWN
            known[j][i], freed[j][i] = v != UNKNOWN, v == FREE
    room = _reached(g, start[:2] if start else None)
    marks: dict[tuple[int, int], str] = {}
    by: dict[str, Counter[str]] = {}
    for i, j in walls:
        beside = [(a, b) for b in range(max(0, j - 1), min(g.ny, j + 2)) for a in range(max(0, i - 1), min(g.nx, i + 2))
                  if room[b][a]]
        if not beside:
            continue  # faces only floor the robot cannot see from its side (a closed room)
        if _dist(slam, sf, *in_slam(g.center(i, j))) <= tol:
            m = "found"
        elif known[j][i] or any(known[b][a] for a, b in beside):
            m = "missed"
        else:
            m = "unexplored"
        marks[(i, j)] = m
        by.setdefault(g.owner.get((i, j), "?"), Counter())[m] += 1
    n = Counter(marks.values())
    seen = n["found"] + n["missed"]
    floor = [(i, j) for j in range(g.ny) for i in range(g.nx) if room[j][i]]
    precision = len(good) / len(dist)
    recall = n["found"] / seen if seen else 0.0
    # the score counts what was not explored too: leaving out half of the rooms must not make a map better
    whole = n["found"] / len(marks) if marks else 0.0
    missing = [{"id": k, "missed": round(c["missed"] / (c["found"] + c["missed"]), 2)} for k, c in sorted(by.items())
               if c["missed"] >= MISSED_CELLS and c["missed"] >= MISSED_SHARE * (c["found"] + c["missed"])]
    dyaw = math.remainder(pose[2] - init[2], 2 * math.pi)
    rep: dict[str, Any] = {
        "score": round(2 * precision * whole / (precision + whole), 3) if precision + whole else 0.0,
        "tolerance_m": round(tol, 3),
        "accuracy": {"mean_m": round(sum(dist) / len(dist), 3), "p95_m": round(_percentile(dist, 0.95), 3),
                     "within_tolerance": round(precision, 3), "cells": len(dist)},
        "completeness": {"found": round(recall, 3), "explored": round(seen / len(marks), 3) if marks else 0.0,
                         "cells": len(marks), "missing_objects": missing,
                         "unexplored_objects": sorted(k for k, c in by.items() if c["unexplored"] == c.total())},
        "free_floor_mapped": round(sum(freed[j][i] for i, j in floor) / len(floor), 3) if floor else 0.0,
        "alignment": {"from": "given" if initial else "scene frame" if init == (0.0, 0.0, 0.0) else "robot start",
                      "slam_to_scene": {"x": round(pose[0], 3), "y": round(pose[1], 3),
                                        "yaw_deg": round(math.degrees(math.remainder(pose[2], 2 * math.pi)), 2)},
                      "searched": search, "turned_deg": round(math.degrees(dyaw), 2)},
        "_marks": marks, "_extra": extra, "_good": good, "_freed": freed,
    }
    # how far the search moved the map, at the middle of the map (the shift at the frame's origin grows with a turn)
    mid = [(sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))]
    rep["alignment"]["moved_m"] = round(math.dist(_move(pose, mid)[0], _move(init, mid)[0]), 3)
    return rep


def summary(rep: dict[str, Any]) -> str:
    a, c = rep["accuracy"], rep["completeness"]
    s = (f"score {rep['score']:.2f} (within {rep['tolerance_m']:g} m); walls off by {a['mean_m'] * 100:.1f} cm on average, "
         f"{a['p95_m'] * 100:.0f} cm at p95; {c['found']:.0%} of the explored surfaces found, {c['explored']:.0%} explored; "
         f"{rep['free_floor_mapped']:.0%} of the floor mapped")
    if m := c["missing_objects"]:
        s += f"; missing: {', '.join(x['id'] for x in m[:5])}" + ("…" if len(m) > 5 else "")
    return s


COLORS = {
    "outside": (225, 225, 225), "floor": (255, 255, 255), "unmapped": (222, 232, 246), "solid": (190, 190, 190),
    "found": (60, 60, 60), "missed": (230, 60, 40), "unexplored": (90, 140, 220),
    "slam": (30, 160, 80), "extra": (240, 140, 0),
}
LEGEND = (("found", "true surface, found"), ("missed", "true surface, missed"), ("unexplored", "true surface, not explored"),
          ("slam", "SLAM, within tolerance"), ("extra", "SLAM, off"), ("unmapped", "floor not mapped"))


def picture(t: Truth, rep: dict[str, Any], px: int = 1200):
    """The truth with the aligned SLAM map's occupied cells as dots on it (y up)."""
    from PIL import Image, ImageDraw, ImageFont

    g = t.grid
    s = max(3, px // max(g.nx, g.ny))
    base = Image.new("RGB", (g.nx, g.ny))
    pix = base.load()
    marks, freed = rep["_marks"], rep["_freed"]
    for j in range(g.ny):
        for i in range(g.nx):
            v = g.cells[j][i]
            k = marks.get((i, j)) or ("outside" if v == UNKNOWN else "solid" if v == OCCUPIED else
                                      "floor" if freed[j][i] else "unmapped")
            pix[i, g.ny - 1 - j] = COLORS[k]
    base = base.resize((g.nx * s, g.ny * s), Image.NEAREST)
    font = ImageFont.load_default(18)
    row, cols = 28, max(1, base.width // 290)
    im = Image.new("RGB", (max(base.width, 290), base.height + row * math.ceil(len(LEGEND) / cols) + 8), "white")
    im.paste(base, (0, 0))
    dr = ImageDraw.Draw(im)
    r = max(1.0, s * 0.3)
    for key in ("_good", "_extra"):
        for x, y in rep[key]:
            a, b = (x - g.x0) / g.res * s, (g.ny - (y - g.y0) / g.res) * s
            if 0 <= a < base.width and 0 <= b < base.height:
                dr.ellipse((a - r, b - r, a + r, b + r), fill=COLORS["slam" if key == "_good" else "extra"])
    for n, (key, label) in enumerate(LEGEND):
        x, y = 8 + n % cols * 290, base.height + 6 + n // cols * row
        dr.rectangle((x, y + 3, x + 16, y + 19), fill=COLORS[key], outline=(120, 120, 120))
        dr.text((x + 24, y), label, fill="black", font=font)
    return im
