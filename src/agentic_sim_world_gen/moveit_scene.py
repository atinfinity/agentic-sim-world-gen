"""The room and the furniture as collision objects of MoveIt 2: the .scene text file that
moveit_publish_scene_from_text and RViz read.

One object per piece of furniture (each unit of a row by itself), wall, floor and so on, each a single triangle mesh
of its visible geometry (map3d.read): an arm can reach into a shelf, which a bounding box would forbid. Assets have up
to a million triangles, so an object over the limit is made coarser by merging the points of a cell of a grid, up to
MAX_CELL. Whatever would vanish in it (a rod thinner than a cell) keeps a triangle, so that every point of the visible
surface stays within a cell's diagonal of the result. Pure Python: no ROS, no MoveIt.
"""

from __future__ import annotations

import itertools
import math
from typing import Any, NamedTuple

from agentic_sim_world_gen.map3d import Part, Vec

CELL = 0.002  # [m] the first grid for an object over the limit; doubled until it fits
MAX_CELL = 0.008  # [m] no coarser, even over the limit: a point is then off by 14 mm at most
FACE_LIMIT = 20000  # triangles per object
COLOR = "0.7 0.7 0.7 1"
# /World/Room/<group>/<one thing>
GROUPS = {"Doors", "Windows", "Fixtures", "Columns", "Levels", "Stairs", "Railings", "Areas", "Buildings", "ZoneFloors", "FloorAreas",
          "CeilingFeatures"}

Tri = tuple[int, int, int]
Mesh = tuple[list[Vec], list[Tri]]


class Obj(NamedTuple):
    id: str
    points: list[Vec]
    triangles: list[Tri]
    before: int  # triangles in the asset
    cell: float  # [m] 0 if the mesh is as it was
    spans: tuple[tuple[str, int, int], ...] = ()  # the path of each part, and which triangles are its: from, to


def name_of(path: str) -> str:
    """/World/Objects/desk/Asset/… -> desk, /World/Objects/racks/racks_r0c0/… -> racks/racks_r0c0,
    /World/Room/Wall_S/… -> Room/Wall_S, /World/Room/Doors/entrance/… -> Room/Doors/entrance."""
    p = path.strip("/").split("/")
    p = p[1:] if p[0] == "World" else p
    if p[0] == "Objects" and len(p) > 1:
        return "/".join(p[1:3]) if len(p) > 2 and p[2].startswith(p[1] + "_") else p[1]
    return "/".join(p[:3 if len(p) > 1 and p[1] in GROUPS else 2])


def named(names: set[str], wanted: str) -> set[str]:
    """The objects that `wanted` names: this one or all of this group; if there is none, those whose last part it is
    (racks_r0c0, Wall_N). So the object `entrance` is not also the door Room/Doors/entrance."""
    return {n for n in names if f"{n}/".startswith(f"{wanted}/")} or {n for n in names if n.endswith(f"/{wanted}")}


def based(m: Any, at: tuple[float, float, float, float] | None) -> list[Vec]:
    """The rows of a part's matrix (the images of its axes, then of its origin) in the frame of a base at x, y, z [m],
    yaw [rad]."""
    rows = [(m[i][0], m[i][1], m[i][2]) for i in range(4)]
    if at is None:
        return rows
    c, s = math.cos(at[3]), math.sin(at[3])
    x, y, z = rows[3]
    rows[3] = (x - at[0], y - at[1], z - at[2])
    return [(c * x + s * y, c * y - s * x, z) for x, y, z in rows]


def moved(points: list[Vec], rows: list[Vec]) -> list[Vec]:
    (a, b, c), (d, e, f), (g, h, i), (tx, ty, tz) = rows
    return [(a * x + d * y + g * z + tx, b * x + e * y + h * z + ty, c * x + f * y + i * z + tz) for x, y, z in points]


def distance(points: list[Vec]) -> float:
    """From the origin to the bounding box of the points."""
    return math.hypot(*(max(min(v), -max(v), 0.0) for v in zip(*points, strict=True)))


def _area2(a: Vec, b: Vec, c: Vec) -> float:
    ux, uy, uz, vx, vy, vz = b[0] - a[0], b[1] - a[1], b[2] - a[2], c[0] - a[0], c[1] - a[1], c[2] - a[2]
    return math.hypot(uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)


def merged(points: list[Vec], faces: list[tuple[int, ...]], cell: Vec) -> Mesh:
    """The mesh with one point (their mean) for all the points in a cell of this size. A triangle that collapses to a line
    or a point is dropped only if another one covers it: else the largest of its kind stays as it was. So a point of
    the old surface, wherever it is in its triangle, has one of the new surface within a cell's diagonal."""
    cx, cy, cz = cell
    of: dict[tuple[int, int, int], int] = {}
    to: list[int] = []
    total: list[list[float]] = []
    for x, y, z in points:
        n = of.setdefault((math.floor(x / cx), math.floor(y / cy), math.floor(z / cz)), len(total))
        if n == len(total):
            total.append([0.0, 0.0, 0.0, 0.0])
        t = total[n]
        t[0] += x
        t[1] += y
        t[2] += z
        t[3] += 1
        to.append(n)
    kept: dict[tuple[int, ...], Tri] = {}  # the two sides of a thin board become one
    flat: dict[tuple[int, ...], tuple[float, Tri]] = {}  # cells of a line or a point -> the largest triangle in them
    for f in faces:
        for k in range(1, len(f) - 1):
            a, b, c = f[0], f[k], f[k + 1]
            t3 = (to[a], to[b], to[c])
            cells = tuple(sorted(set(t3)))
            if len(cells) == 3:
                kept.setdefault(cells, t3)
            elif (size := _area2(points[a], points[b], points[c])) > flat.get(cells, (0.0,))[0]:
                flat[cells] = size, (a, b, c)
    covered = {q for t3 in kept for q in (*t3, *itertools.combinations(t3, 2))}
    used: dict[int, int] = {}
    out: list[Vec] = []
    tris: list[Tri] = []
    for t3 in kept.values():
        for n in t3:
            if n not in used:
                used[n] = len(out)
                x, y, z, w = total[n]
                out.append((x / w, y / w, z / w))
        tris.append((used[t3[0]], used[t3[1]], used[t3[2]]))
    for cells, (_, t) in sorted(flat.items(), key=lambda kv: -len(kv[0])):  # lines first: they cover their ends
        if (cells if len(cells) == 2 else cells[0]) not in covered:
            covered.update(cells)
            k = len(out)
            out += [points[n] for n in t]
            tris.append((k, k + 1, k + 2))
    return out, tris


def _cell(rows: list[Vec], size: float) -> Vec:
    """A cell of the part's own space that is a cube of this size in the scene (a box with that diagonal if it is skewed)."""
    lengths = [math.hypot(*r) or 1.0 for r in rows[:3]]
    skew = any(abs(sum(map(lambda p, q: p * q, rows[i], rows[j]))) > 1e-3 * lengths[i] * lengths[j] for i, j in ((0, 1), (1, 2), (2, 0)))
    x, y, z = (float(f"{size / (n * (math.sqrt(3) if skew else 1.0)):.6g}") for n in lengths)  # rounded: a key of `done`
    return x, y, z


def objects(parts: list[Part], at: tuple[float, float, float, float] | None = None, within: float | None = None,
            limit: int = FACE_LIMIT) -> list[Obj]:
    """The collision objects, in the scene's frame or in that of a base at `at`; with `within` only the parts whose
    bounding box is that near to the origin. An object without any area has no triangles."""
    found: dict[str, list[tuple[Part, list[Vec]]]] = {}
    corners: dict[int, list[Vec]] = {}
    for part in parts:
        rows = based(part.m, at)
        if within is not None:
            if (box := corners.get(id(part.local))) is None:
                box = corners[id(part.local)] = list(itertools.product(*((min(v), max(v)) for v in zip(*part.local, strict=True))))
            if distance(moved(box, rows)) > within:  # quick: the box around the turned box is no smaller
                continue
            if distance(moved(part.local, rows)) > within:
                continue
        found.setdefault(name_of(part.path), []).append((part, rows))
    # the units of a row have the same meshes, as one list or as copies: each is made coarser once, in its own space
    same: dict[int, list[Part]] = {}
    first: dict[tuple[int, int], Part] = {}
    done: dict[Any, Mesh] = {}

    def coarse(part: Part, rows: list[Vec], size: float) -> Mesh:
        cell = _cell(rows, size)
        if (one := first.get((id(part.local), id(part.faces)))) is None:
            alike = same.setdefault(hash((len(part.local), len(part.faces), *map(tuple, part.local[:: len(part.local) // 50 + 1]))), [])
            one = next((p for p in alike if p.local == part.local and p.faces == part.faces), part)
            if one is part:
                alike.append(part)
            first[id(part.local), id(part.faces)] = one
        key = (id(one.local), id(one.faces), cell)
        if key not in done:
            done[key] = merged(part.local, part.faces, cell)
        return done[key]

    out = []
    for name, mine in found.items():
        cell, best = 0.0, [coarse(p, r, 1e-6) for p, r in mine]  # only points that coincide, and triangles with two of them
        while sum(len(t) for _, t in best) > limit and cell < MAX_CELL:
            cell = cell * 2 or CELL
            best = [coarse(p, r, cell) for p, r in mine]
        points: list[Vec] = []
        triangles: list[Tri] = []
        spans = []
        for (pts, tris), (part, rows) in zip(best, mine, strict=True):
            spans.append((part.path, len(triangles), len(triangles) + len(tris)))
            k = len(points)
            points += moved(pts, rows)
            triangles += [(k + a, k + b, k + c) for a, b, c in tris]
        out.append(Obj(name, points, triangles, sum(len(f) - 2 for p, _ in mine for f in p.faces), cell, tuple(spans)))
    return out


def moving(joints: list[dict[str, Any]], objs: list[Obj], at: tuple[float, float, float, float] | None = None) -> list[dict[str, Any]]:
    """The drawers and doors (usd.moving_parts.read) of these objects, in their frame: which triangles of the object move, and
    how. Without the ones that have no triangle here."""
    out = []
    for j in joints:
        axis, _, _, point = based((j["axis"], (0, 0, 0), (0, 0, 0), j["at"]), at)
        for o in objs:
            runs: list[list[int]] = []
            for path, a, b in o.spans:
                if a == b or not any(f"{path}/".startswith(f"{body}/") for body in j["bodies"]):
                    continue
                if runs and runs[-1][1] == a:
                    runs[-1][1] = b
                else:
                    runs.append([a, b])
            if runs:
                out.append({"object": o.id, "path": j["path"], "name": j["path"].rpartition("/")[2], "kind": j["kind"],
                            "axis": [round(v, 6) + 0.0 for v in axis], "at": [round(v, 5) + 0.0 for v in point],
                            "opens": round(j["opens"], 4), "triangles": runs})
    return out


def text(name: str, objs: list[Obj]) -> str:
    """The .scene file."""
    def n(v: Any) -> str:
        return f"{round(v, 5) + 0.0:.10g}"

    here = ["0 0 0", "0 0 0 1"]
    out = [name]
    for o in objs:
        out += [f"* {o.id}", *here, "1", "mesh", f"{len(o.points)} {len(o.triangles)}"]
        out += [" ".join(map(n, p)) for p in o.points]
        out += [f"{a} {b} {c}" for a, b, c in o.triangles]
        out += [*here, COLOR, "0"]  # no subframes
    return "\n".join([*out, "."]) + "\n"
