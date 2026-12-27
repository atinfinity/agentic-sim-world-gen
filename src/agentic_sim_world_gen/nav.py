"""Navigation map of a scene for a robot: a 2D occupancy grid in the map_server format of ROS / Nav2
(map.pgm + map.yaml) and where a robot of a given size can drive.

- The map frame is the stage's XY (Z-up, meters); map.yaml's origin is the lower left corner of the grid.
- Occupied (0): walls (openings cut out; a window counts by its sill / head height) and objects whose height
  range overlaps the robot's band [min_height, height] above the floor there (a raised floor carries the robot
  up). Free (254): the floor inside the room. Unknown (205): outside the room. Outdoors the site is free, buildings and water are occupied and so are the edges of
  raised areas (curbs) higher than `step`. Indoors the edges of raised floors higher than `step` are occupied, and
  so are stairs and railings.
- "bbox" maps use each object's bounding box (the space under a desk is blocked: the safe side). "isaac" maps
  take the occupancy from Isaac Sim's colliders (PhysX overlap boxes, scripts/isaac/nav_map.py)
  and keep the room's inside / outside from here.
- Reach: the robot's center may stand where the nearest blocked cell is at least `radius` away; from the doors
  (or `start`, or the largest open area) it reaches a connected part of that. Zones and floor objects it cannot
  get near (within `radius` + APPROACH of the footprint) and open pockets it cannot get to are reported.

Pure Python (no numpy, Pillow for the PNG).
"""

from __future__ import annotations

import math
import re
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentic_sim_world_gen import elevator
from agentic_sim_world_gen.layout.room import point_in_polygon

if TYPE_CHECKING:
    from agentic_sim_world_gen.scene.spec import ResolvedScene

Pt = tuple[float, float]

FREE, OCCUPIED, UNKNOWN = 254, 0, 205  # map.pgm values (trinary, negate 0)
RESOLUTION = 0.05
MAX_CELLS = 2_000_000  # a coarser cell beyond this (a 70 m x 70 m site at 5 cm)
APPROACH = 0.25  # the robot's edge this close to an object's footprint counts as reaching it
POCKET_M2 = 0.5  # smaller free pockets the robot cannot get to are not reported
WATER = {"water"}
INF = 1e18
NAV_FORMAT_VERSION = 1  # format_version of the nav/ files; raised only for a change an old reader would misread


@dataclass
class Robot:
    radius: float = 0.3  # [m] circle around the footprint
    height: float = 1.2  # [m] top of the robot: higher objects (table tops above it) do not block
    min_height: float = 0.05  # [m] lower objects (rugs, mats, door sills) do not block
    step: float = 0.02  # [m] a raised area's / floor level's edge higher than this blocks (curbs, steps)

    def band(self) -> tuple[float, float]:
        return (self.min_height, self.height)


@dataclass
class Grid:
    x0: float
    y0: float
    res: float
    nx: int
    ny: int
    cells: list[list[int]]  # [j][i], j = y index from the bottom
    owner: dict[tuple[int, int], str] = field(default_factory=dict)  # occupied cell -> object / wall id
    source: str = "bbox"
    kept: set[tuple[int, int]] = field(default_factory=set)  # blocked whatever the colliders say: floor edges, water

    def center(self, i: int, j: int) -> Pt:
        return (self.x0 + (i + 0.5) * self.res, self.y0 + (j + 0.5) * self.res)

    def cell(self, p: Pt) -> tuple[int, int] | None:
        i, j = int(math.floor((p[0] - self.x0) / self.res)), int(math.floor((p[1] - self.y0) / self.res))
        return (i, j) if 0 <= i < self.nx and 0 <= j < self.ny else None

    def cells_in(self, poly: list[Pt], tol: float = 0.0):
        xs, ys = [x for x, _ in poly], [y for _, y in poly]
        i0 = max(0, int((min(xs) - tol - self.x0) / self.res))
        i1 = min(self.nx - 1, int((max(xs) + tol - self.x0) / self.res))
        j0 = max(0, int((min(ys) - tol - self.y0) / self.res))
        j1 = min(self.ny - 1, int((max(ys) + tol - self.y0) / self.res))
        for j in range(j0, j1 + 1):
            for i in range(i0, i1 + 1):
                if point_in_polygon(self.center(i, j), poly, tol):
                    yield i, j

    def count(self, value: int) -> int:
        return sum(row.count(value) for row in self.cells)

    def bounds(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x0 + self.nx * self.res, self.y0 + self.ny * self.res)


def has_raised(room: Any) -> bool:
    """The floor is not all at z = 0."""
    return bool(room.areas if room.outdoor else room.levels)


def ground(g: Grid, room: Any, min_height: float = Robot.min_height) -> list[float] | None:
    """The floor's height [m] in each cell (j * nx + i), None when it is 0 everywhere. In a wall it is the lower floor beside it,
    also in a doorway whose sill is more than min_height over that floor: it must show up in a map made from there. In
    the other doorways a level that reaches into them counts."""
    if not has_raised(room):
        return None
    from agentic_sim_world_gen.layout.room import RoomGeometry

    geom = RoomGeometry(room)
    out = [0.0] * (g.nx * g.ny)
    for top, poly in _raised(geom):
        for i, j in g.cells_in(poly):
            out[j * g.nx + i] = max(out[j * g.nx + i], top)
    beside = _beside(geom, g.res)
    for w in geom.walls:
        for i, j in g.cells_in(w.rect(-w.ext_a, w.length + w.ext_b, -w.thickness / 2, w.thickness / 2)):
            out[j * g.nx + i] = beside(w, g.center(i, j))[0]
    floor_at = _ground_z(geom)
    for w, o, sill, low in _doorways(geom, g.res):
        if sill - low <= min_height + 1e-9:
            for i, j in g.cells_in(_in_wall(w, o)):
                out[j * g.nx + i] = max(low, floor_at(g.center(i, j)))
    return out


def _raised(geom: Any) -> list[tuple[float, list[Pt]]]:
    """(top, outline) of what RoomGeometry.ground_z looks at."""
    if not geom.room.outdoor:
        return [(v.height, v.poly) for v in geom.room.levels]
    return [(a.top, geom.zones[a.id]) for a in geom.room.areas if a.top > 0]


def _highest(tops: list[tuple[float, list[Pt]]]) -> Callable[[Pt], float]:
    """The highest top of the outlines a point is in (0.0 in none), for many points: a coarse grid over the outlines'
    boxes leaves few to test."""
    if not tops:
        return lambda p: 0.0
    boxes = [(min(x for x, _ in q), min(y for _, y in q), max(x for x, _ in q), max(y for _, y in q)) for _, q in tops]
    bx, by = min(b[0] for b in boxes), min(b[1] for b in boxes)
    size = max(max(b[2] for b in boxes) - bx, max(b[3] for b in boxes) - by) / 64 or 1.0
    tiles: dict[tuple[int, int], list] = {}
    for (top, poly), (x0, y0, x1, y1) in zip(tops, boxes):
        for i in range(int((x0 - bx) / size), int((x1 - bx) / size) + 1):
            for j in range(int((y0 - by) / size), int((y1 - by) / size) + 1):
                tiles.setdefault((i, j), []).append((top, poly, x0, y0, x1, y1))

    def at(p: Pt) -> float:
        near = tiles.get((math.floor((p[0] - bx) / size), math.floor((p[1] - by) / size)), ())
        return max((top for top, poly, x0, y0, x1, y1 in near
                    if x0 <= p[0] <= x1 and y0 <= p[1] <= y1 and point_in_polygon(p, poly)), default=0.0)
    return at


def _ground_z(geom: Any) -> Callable[[Pt], float]:
    """geom.ground_z for many points."""
    return _highest(_raised(geom))


def _beside(geom: Any, res: float) -> Callable[[Any, Pt], tuple[float, float]]:
    """(lower, higher) floor on the two sides of a wall at the point p of it. A level may end at the wall's face or
    inside it, so the floor is looked up beside the wall; outside the room there is none."""
    room, floor_at = geom.room, _ground_z(geom)
    in_zone = _highest([(1.0, poly) for poly in geom.zones.values()])

    def inside(p: Pt) -> bool:
        if geom.zones and not room.outdoor:
            return in_zone(p) > 0
        if room.plan is not None and not room.outdoor:
            return geom._interior(p)
        return 0.0 <= p[0] <= room.width and 0.0 <= p[1] <= room.depth

    def at(w: Any, p: Pt) -> tuple[float, float]:
        u = (p[0] - w.a[0]) * w.dir[0] + (p[1] - w.a[1]) * w.dir[1]
        sides = [w.at(u, n) for n in (-w.thickness / 2 - res, w.thickness / 2 + res)]
        floors = [floor_at(q) for q in sides if inside(q)] or [floor_at(p)]
        return min(floors), max(floors)
    return at


def _doorways(geom: Any, res: float, raised: bool = True) -> list[tuple[Any, Any, float, float]]:
    """(wall, opening, sill, lower floor beside it) of each opening that starts low enough to be looked at as a door."""
    beside, out = _beside(geom, res), []
    for w in geom.walls:
        for o in w.openings:
            if o.kind != "window":
                u0, u1 = w.interval(o)
                low = min(beside(w, w.at(u, 0.0))[0] for u in (u0 + 1e-3, (u0 + u1) / 2, u1 - 1e-3)) if raised else 0.0
                out.append((w, o, o.resolved(w.height)[0], low))
    return out


def _in_wall(w: Any, o: Any) -> list[Pt]:
    return w.rect(*w.interval(o), -w.thickness / 2, w.thickness / 2)


def drive_floor(geom: Any, res: float = RESOLUTION) -> Callable[[Pt], float]:
    """The floor a robot at a point is measured from: geom.ground_z, and in a doorway the lower floor beside it, up to
    the sill (levels may end at the wall's faces)."""
    return _highest(_raised(geom) + [(min(sill, low), _in_wall(w, o)) for w, o, sill, low in _doorways(geom, res)
                                     if min(sill, low) > 0])


def standing_z(geom: Any, p: Pt) -> float:
    """The top of what is under p: geom.ground_z or the sill of the doorway p is in."""
    sills = [o.resolved(w.height)[0] for w in geom.walls for o in w.openings
             if o.kind != "window" and point_in_polygon(p, _in_wall(w, o))]
    return max([geom.ground_z(p), *sills])


def _overlaps(z: tuple[float, float], band: tuple[float, float]) -> bool:
    return z[0] < band[1] and z[1] > band[0]


def _extent(geom) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = geom.bounds if geom.room.outdoor else geom.slab
    for w in geom.walls:
        for x, y in w.rect(-w.ext_a, w.length + w.ext_b, -w.thickness / 2, w.thickness / 2):
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
    for w, o in elevator.openings(geom):
        for x, y in elevator.car_frame(geom, w, o)["outline"]:
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
    return x0, y0, x1, y1


@dataclass
class Solid:
    """One thing the map and the Gazebo world (agentic_sim_world_gen.gazebo) are made of."""

    kind: str  # wall | elevator | building | water | curb | level | stairs | rail | column | object
    id: str  # what blocks: wall:<id>, building:<id>, ... or the object's id
    poly: list[Pt]
    z: tuple[float, float]
    parts: list[dict[str, Any]] = field(default_factory=list)  # the steps of stairs, the bar of a rail


RAISED = {"curb", "level"}  # slabs that are driven on: only their edges are occupied
ANY_HEIGHT = {"elevator", "building", "stairs", "rail", "column"}  # occupied whatever the robot's height band


def solids(scene: ResolvedScene, geom, robot: Robot) -> Iterator[Solid]:
    """What stands in the scene, in the order the map is painted. Left out: rugs, products in a fixture, doors and
    curtains (_units), things on the ceiling, and areas / levels of 2 cm or less (less than that with a smaller
    robot.step). A higher one is there even when the robot can cross its edge."""
    from agentic_sim_world_gen.layout.usability import _units

    low = min(robot.step, Robot.step)

    room = scene.spec.room
    for w in geom.walls:
        for u0, u1, z0, z1, _ in w.pieces():
            yield Solid("wall", f"wall:{w.id}", w.rect(u0, u1, -w.thickness / 2, w.thickness / 2), (z0, z1))
    for w, o in elevator.openings(geom):
        top = o.resolved(w.height)[1] + elevator.CAR_HEAD
        for poly in elevator.car_frame(geom, w, o)["walls"]:
            yield Solid("elevator", f"elevator:{o.id}", poly, (0.0, top))
    if room.outdoor:
        for b in room.buildings:
            yield Solid("building", f"building:{b.id}", b.poly, (0.0, b.height))
        for a in room.areas:
            if a.kind in WATER:
                yield Solid("water", f"area:{a.id}", a.poly, (0.0, 0.0))
            elif a.top > low:
                yield Solid("curb", f"curb:{a.id}", a.poly, (0.0, a.top))
    else:  # raised floors: their edges block like curbs; stairs and railings are solid
        from agentic_sim_world_gen.scene import levels as lv

        for L in room.levels:
            if L.height > low:
                yield Solid("level", f"level:{L.id}", L.poly, (0.0, L.height))
        for s in room.stairs:
            f = lv.flight(room, s)
            yield Solid("stairs", f"stairs:{s.id}", lv.footprint(f, s.width), (f["base"], f["base"] + f["rise"]), f["steps"])
        for r in lv.rails(room):
            yield Solid("rail", f"rail:{r['owner']}", lv.rail_rect(r), (r["a"][2], r["b"][2]), [r])
        for c in room.columns:  # columns
            yield Solid("column", f"column:{c.id}", c.poly, (0.0, c.top(room.height)))
    for u in _units(scene):
        if not (u.o.layout and u.o.layout.ceiling):
            yield Solid("object", u.id, u.poly, (u.z, u.top))


def build(scene: ResolvedScene, robot: Robot | None = None, resolution: float = RESOLUTION,
          from_floor: bool = True) -> tuple[Grid, list[str]]:
    """Occupancy grid of the scene from the objects' bounding boxes. Returns (grid, warnings).
    The robot's band starts at the floor of each cell; from_floor=False: at z = 0 (one level slice)."""
    from agentic_sim_world_gen.layout.room import RoomGeometry

    robot = robot or Robot()
    band = robot.band()
    warnings: list[str] = []
    geom = RoomGeometry(scene.spec.room)
    x0, y0, x1, y1 = _extent(geom)
    res = resolution
    if (x1 - x0) * (y1 - y0) / res**2 > MAX_CELLS:
        res = math.ceil(math.sqrt((x1 - x0) * (y1 - y0) / MAX_CELLS) * 100) / 100
        warnings.append(f"the map is large: cells of {res} m instead of {resolution} m")
    pad = res  # one cell of unknown around the walls
    x0, y0 = x0 - pad, y0 - pad
    nx, ny = int(math.ceil((x1 + pad - x0) / res)), int(math.ceil((y1 + pad - y0) / res))
    g = Grid(x0, y0, res, nx, ny, [[UNKNOWN] * nx for _ in range(ny)])
    room = scene.spec.room

    def fill(poly, value, who=None, tol=0.0):
        for i, j in g.cells_in(poly, tol):
            g.cells[j][i] = value
            if who is not None:
                g.owner[(i, j)] = who
            else:
                g.owner.pop((i, j), None)

    # free: the floor inside the room (zones, or the interior) and the doorways
    if room.outdoor:
        fill([(0.0, 0.0), (room.width, 0.0), (room.width, room.depth), (0.0, room.depth)], FREE)
    elif geom.zones:
        for poly in geom.zones.values():
            fill(poly, FREE)
    elif room.plan is not None:
        for j in range(ny):
            for i in range(nx):
                if geom._interior(g.center(i, j)):
                    g.cells[j][i] = FREE
    else:
        fill([(0.0, 0.0), (room.width, 0.0), (room.width, room.depth), (0.0, room.depth)], FREE)
    raised = from_floor and has_raised(room)
    floor_at = _ground_z(geom)

    beside = _beside(geom, res)

    for w, o, sill, low in _doorways(geom, res, raised):
        if sill - low <= band[0] + 1e-9:
            fill(w.rect(*w.interval(o), -w.thickness / 2 - res, w.thickness / 2 + res), FREE)
    for w, o in elevator.openings(geom):  # an elevator's car is free, as if it stood here with its door open
        f = elevator.car_frame(geom, w, o)
        fill(f["doorway"], FREE)
        fill(f["interior"], FREE)
    # occupied: walls, outdoor buildings / water / curb edges, objects
    walls = {f"wall:{w.id}": w for w in geom.walls}

    drive_at = drive_floor(geom, res) if raised else floor_at

    def cross(p: Pt, q: Pt) -> bool:
        a, b = drive_at(p), drive_at(q)
        return abs(a - b) > robot.step + 1e-9 if from_floor else (a > robot.step) != (b > robot.step)

    for s in solids(scene, geom, robot):
        if s.kind in RAISED:
            if s.z[1] > robot.step:
                _edges(g, s.poly, s.id, cross)
        elif s.kind == "water":
            fill(s.poly, OCCUPIED, s.id)
            g.kept.update(g.cells_in(s.poly, 0.0))
        elif s.kind in ("object", "wall") and raised:
            for i, j in g.cells_in(s.poly, res / 2):  # the robot's band starts at the floor of that cell
                p = g.center(i, j)
                floors = (drive_at(p),) if s.kind == "object" else beside(walls[s.id], p)  # a wall: from either side
                if any(_overlaps((s.z[0] - f, s.z[1] - f), (band[0] + 1e-9, band[1])) for f in floors):
                    g.cells[j][i] = OCCUPIED
                    g.owner[(i, j)] = s.id
        elif not from_floor and s.kind in ("stairs", "column") and s.z[1] <= band[0]:
            continue  # the plane passes over it
        elif s.kind in ANY_HEIGHT or _overlaps(s.z, band):
            fill(s.poly, OCCUPIED, s.id, res / 2)
    return g, warnings


def _edges(g: Grid, poly: list[Pt], who: str, cross: Callable[[Pt, Pt], bool]) -> None:
    """Mark the cells along a polygon's outline (a curb: the raised area itself is drivable) where the robot cannot
    `cross` from one side to the other: not between two raised areas of the same height."""
    n = len(poly)
    for k in range(n):
        (ax, ay), (bx, by) = poly[k], poly[(k + 1) % n]
        steps = max(1, int(math.dist((ax, ay), (bx, by)) / (g.res / 2)))
        d = math.dist((ax, ay), (bx, by)) or 1.0
        off = min(g.res / 2, 0.01)  # just beside the line: a strip narrower than a cell has edges too
        ox, oy = (ay - by) / d * off, (bx - ax) / d * off
        for s in range(steps + 1):
            t = min(max(s / steps, 0.5 / steps), 1 - 0.5 / steps)  # at the corner itself the sides are not clear
            x, y = ax + t * (bx - ax), ay + t * (by - ay)
            if not cross((x + ox, y + oy), (x - ox, y - oy)):
                continue
            t = s / steps
            c = g.cell((ax + t * (bx - ax), ay + t * (by - ay)))
            if c is not None and g.cells[c[1]][c[0]] != UNKNOWN:
                g.cells[c[1]][c[0]] = OCCUPIED
                g.owner[c] = who
                g.kept.add(c)


def with_occupancy(g: Grid, raw: dict[str, Any]) -> Grid:
    """The bbox grid's inside / outside with the occupancy of an Isaac Sim map (scripts/isaac/nav_map.py:
    {"min": [x, y], "res", "dims": [w, h], "occupied": [cell indices, row-major from min]}).
    Free cells the Isaac map calls occupied become occupied (owner from the bbox map if it had one there,
    else "isaac"); occupied bbox cells the Isaac map calls free become free, but for the
    edges of raised floors and water (`kept`): no collider stands on either side of an edge."""
    mx, my = raw["min"][0], raw["min"][1]
    r = raw["res"]
    w, h = raw["dims"][0], raw["dims"][1]
    occ = set(raw["occupied"])
    out = Grid(g.x0, g.y0, g.res, g.nx, g.ny, [row[:] for row in g.cells], source="isaac")
    for j in range(g.ny):
        for i in range(g.nx):
            if g.cells[j][i] == UNKNOWN:
                continue
            x, y = g.center(i, j)
            a, b = int(math.floor((x - mx) / r)), int(math.floor((y - my) / r))
            if not (0 <= a < w and 0 <= b < h):
                continue
            hit = (b * w + a) in occ
            hit = hit or (i, j) in g.kept
            out.cells[j][i] = OCCUPIED if hit else FREE
            if hit:
                out.owner[(i, j)] = g.owner.get((i, j), "isaac")
    return out


# --- reach ----------------------------------------------------------------------------------------------


def _edt(seed: list[list[bool]]) -> list[list[float]]:
    """Distance (in cells) from every cell to the nearest seed cell (INF if there is none)."""
    from agentic_sim_world_gen.layout.widths import edt as _edt

    if not any(any(r) for r in seed):
        return [[INF] * len(seed[0]) for _ in seed]
    return _edt(seed)


def _components(ok: list[list[bool]]) -> tuple[list[list[int]], list[int]]:
    ny, nx = len(ok), len(ok[0])
    comp = [[-1] * nx for _ in range(ny)]
    sizes: list[int] = []
    for j in range(ny):
        for i in range(nx):
            if not ok[j][i] or comp[j][i] >= 0:
                continue
            n, q, size = len(sizes), deque([(i, j)]), 0
            comp[j][i] = n
            while q:
                a, b = q.popleft()
                size += 1
                for da, db in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    x, y = a + da, b + db
                    if 0 <= x < nx and 0 <= y < ny and ok[y][x] and comp[y][x] < 0:
                        comp[y][x] = n
                        q.append((x, y))
            sizes.append(size)
    return comp, sizes


def entrances(scene: ResolvedScene) -> list[tuple[Pt, str]]:
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.layout.usability import _entrances_all

    return _entrances_all(RoomGeometry(scene.spec.room))


def reach(g: Grid, scene: ResolvedScene, robot: Robot | None = None, start: Pt | None = None) -> dict[str, Any]:
    """Where the robot's center can go from `start` (or the doors, or the largest open area) and what it
    cannot get near. Returns the report; the masks are under the private keys _center / _covered."""
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.layout.usability import _units

    robot = robot or Robot()
    c = g.res
    blocked = [[v != FREE for v in row] for row in g.cells]
    clear = [[d * c for d in row] for row in _edt(blocked)]  # center to the nearest blocked cell center
    # a blocked cell's edge is half a cell nearer than its center
    ok = [[g.cells[j][i] == FREE and clear[j][i] - c / 2 >= robot.radius - 1e-9 for i in range(g.nx)]
          for j in range(g.ny)]
    comp, sizes = _components(ok)
    starts = [(tuple(start), "start")] if start is not None else entrances(scene)
    keep: set[int] = set()
    used: list[dict[str, Any]] = []
    look = max(1, int(math.ceil(1.0 / c)))  # a door point may sit in a narrow doorway: look 1 m around
    for p, sid in starts:
        cc = g.cell(p)
        if cc is None:
            continue
        best = None
        for j in range(max(0, cc[1] - look), min(g.ny, cc[1] + look + 1)):
            for i in range(max(0, cc[0] - look), min(g.nx, cc[0] + look + 1)):
                if comp[j][i] >= 0 and (d := math.dist(g.center(i, j), p)) <= 1.0 and (best is None or d < best[0]):
                    best = (d, comp[j][i], g.center(i, j))
        if best:
            keep.add(best[1])
            used.append({"id": sid, "at": [round(best[2][0], 3), round(best[2][1], 3)]})
        else:
            used.append({"id": sid, "at": None, "note": "no room for the robot within 1 m of it"})
    origin = "start" if start is not None else ("doors" if starts else "largest open area")
    if not starts and sizes:
        k = max(range(len(sizes)), key=sizes.__getitem__)
        keep.add(k)
        i, j = max(((i, j) for j in range(g.ny) for i in range(g.nx) if comp[j][i] == k),
                   key=lambda c2: clear[c2[1]][c2[0]])  # the most open spot of it
        used.append({"id": "open_area", "at": [round(x, 3) for x in g.center(i, j)]})
    center = [[comp[j][i] in keep for i in range(g.nx)] for j in range(g.ny)]
    to_center = _edt(center)
    covered = [[g.cells[j][i] == FREE and to_center[j][i] * c <= robot.radius + c / 2 for i in range(g.nx)]
               for j in range(g.ny)]
    free = g.count(FREE)
    ncov = sum(r.count(True) for r in covered)
    a = c * c
    rep: dict[str, Any] = {
        "robot": {"radius": robot.radius, "height": robot.height, "min_height": robot.min_height,
                  **({"step": robot.step} if scene.spec.room.outdoor or robot.step != Robot.step else {})},
        "from": origin,
        "starts": used,
        "free_m2": round(free * a, 2),
        "reachable_m2": round(ncov * a, 2),
        "reachable": round(ncov / free, 3) if free else 0.0,
    }
    # zones the robot cannot get into, and how wide the way into each zone is at its narrowest (the same
    # widest-way map as the usability check's narrow_aisle, on this grid)
    geom = RoomGeometry(scene.spec.room)
    zones = []
    ways = _ways(g, clear, [x["at"] for x in used if x.get("at")], geom, robot) if geom.zones else {}
    for zid, poly in geom.zones.items():
        cells = list(g.cells_in(poly))
        if cells and not any(center[j][i] for i, j in cells):
            zones.append({"id": zid, "name": geom.zone_names.get(zid, zid),
                          **({"widest_m": ways[zid]["width_m"], "narrowest_at": ways[zid]["at"]} if zid in ways else {})})
    if zones:
        rep["unreachable_zones"] = zones
    if ways:
        from agentic_sim_world_gen.layout.usability import need_width

        # the width the scene's purpose asks for (a robot: its width + 0.4 m), never under the robot's own
        need = max(need_width(scene), 2 * robot.radius)
        rep["need_width"] = need
        rep["routes"] = [{"to": zid, **w, **({"tight": True} if w["width_m"] < need else {})} for zid, w in ways.items()]
    # floor objects the robot cannot get near
    near = (robot.radius + APPROACH) / c + 1.0
    objs = []
    for u in _units(scene):
        if not u.floor or (u.o.layout and u.o.layout.ceiling) or u.o.decor:
            continue
        cells = list(g.cells_in(u.poly, c / 2))
        if cells and not any(to_center[j][i] <= near for i, j in cells):
            gap = min(to_center[j][i] for i, j in cells)
            objs.append({"id": u.id, "query": u.o.query,
                         **({"nearest_m": round(gap * c - robot.radius, 2)} if gap < INF / 2 else {})})
    if objs:
        rep["unreachable_objects"] = objs
    # open areas the robot fits in but cannot get to (behind furniture)
    pockets = []
    for k, size in enumerate(sizes):
        if k in keep or size * a < POCKET_M2:
            continue
        pts = [g.center(i, j) for j in range(g.ny) for i in range(g.nx) if comp[j][i] == k]
        cx, cy = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        pockets.append({"at": [round(cx, 2), round(cy, 2)], "m2": round(size * a, 2)})
    if pockets:
        rep["pockets"] = sorted(pockets, key=lambda p: -p["m2"])
    rep["_center"], rep["_covered"] = center, covered
    return rep


WAYS_MAX_CELLS = 400_000  # the widest-way search is skipped on larger maps (pure Python)


def _ways(g: Grid, clear: list[list[float]], starts: list[Any], geom, robot: Robot) -> dict[str, dict[str, Any]]:
    """{zone id: {width_m, at}}: the narrowest spot of the widest way from the starts into each zone (zones no
    way leads into at all are left out). width_m is the free width there."""
    from agentic_sim_world_gen.layout.widths import narrowest, widest

    if g.nx * g.ny > WAYS_MAX_CELLS or not starts:
        return {}
    c = g.res
    # center to the nearest blocked cell's edge, as in reach()
    cl = [[clear[j][i] - c / 2 if g.cells[j][i] == FREE else 0.0 for i in range(g.nx)] for j in range(g.ny)]
    seeds = [s for s in (g.cell(tuple(p)) for p in starts) if s is not None]
    best, prev = widest(cl, seeds)
    out = {}
    for zid, poly in geom.zones.items():
        cells = [x for x in g.cells_in(poly) if best[x[1]][x[0]] >= 0]
        if not cells:
            continue
        at, low = narrowest(cl, prev, max(cells, key=lambda x: best[x[1]][x[0]]))
        x, y = g.center(*at)
        out[zid] = {"width_m": round(2 * low, 2), "at": [round(x, 2), round(y, 2)]}
    return out


def summary(rep: dict[str, Any]) -> str:
    s = f"robot r {rep['robot']['radius']} m reaches {rep['reachable']:.0%} of {rep['free_m2']} m² free floor"
    if z := rep.get("unreachable_zones"):
        s += f"; zones out of reach: {', '.join(x['name'] for x in z)}"
    if o := rep.get("unreachable_objects"):
        s += f"; cannot get near {len(o)} object(s): {', '.join(x['id'] for x in o[:5])}" + ("…" if len(o) > 5 else "")
    if t := [x for x in rep.get("routes", []) if x.get("tight") and x["width_m"] >= 2 * rep["robot"]["radius"]]:
        s += "; tight on the way to " + ", ".join(f"{x['to']} ({x['width_m']:g} m at {x['at'][0]:g}, {x['at'][1]:g})" for x in t[:5])
    if p := rep.get("pockets"):
        s += f"; {len(p)} open pocket(s) it cannot get to"
    return s


# --- files ---------------------------------------------------------------------------------------------


def write_pgm(g: Grid, path: Path) -> None:
    """Binary PGM, first row = top of the map (largest y), as map_server reads it."""
    data = bytearray()
    for j in range(g.ny - 1, -1, -1):
        data += bytes(g.cells[j])
    path.write_bytes(f"P5\n# agentic-sim-world-gen nav map ({g.source})\n{g.nx} {g.ny}\n255\n".encode() + bytes(data))


def write_yaml(g: Grid, path: Path, image: str) -> None:
    path.write_text(
        f"image: {image}\nmode: trinary\nresolution: {g.res}\norigin: [{g.x0:.4f}, {g.y0:.4f}, 0.0]\n"
        "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n"
    )


def read_yaml(text: str) -> dict[str, Any]:
    """The `key: value` lines of a map_server map yaml (values as text, `[a, b]` and `- a` lists as lists of text). Not a
    yaml library: PyYAML is not a dependency."""
    meta: dict[str, Any] = {}
    key = ""
    for line in text.splitlines():
        line = re.sub(r"(^|\s)#.*", "", line).strip()
        if line.startswith("- ") and isinstance(meta.get(key) or [], list):
            meta[key] = [*(meta.get(key) or []), line[2:].strip()]
            continue
        k, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = k.strip(), value.strip()
        if value.startswith("["):
            meta[key] = [v.strip() for v in value.strip("[]").split(",")]
        else:
            meta[key] = value.strip("'\"")
    return meta


COLORS = {
    "unknown": (205, 205, 205),
    "occupied": (40, 40, 40),
    "reach": (190, 228, 196),  # floor the robot sweeps
    "free": (255, 255, 255),  # floor it cannot reach
    "center": (120, 190, 135),  # where its center can go
    "pocket": (240, 190, 170),  # open floor it fits in but cannot get to
    "start": (30, 100, 220),
}


def image(g: Grid, rep: dict[str, Any] | None, px: int = 900):
    """RGB picture of the map (y up) with the robot's reach, scaled up to about `px` on the long side."""
    from PIL import Image, ImageDraw

    s = max(1, px // max(g.nx, g.ny))
    im = Image.new("RGB", (g.nx, g.ny))
    pix = im.load()
    center = rep.get("_center") if rep else None
    covered = rep.get("_covered") if rep else None
    for j in range(g.ny):
        for i in range(g.nx):
            v = g.cells[j][i]
            if v == UNKNOWN:
                col = COLORS["unknown"]
            elif v == OCCUPIED:
                col = COLORS["occupied"]
            elif center and center[j][i]:
                col = COLORS["center"]
            elif covered and covered[j][i]:
                col = COLORS["reach"]
            else:
                col = COLORS["free"]
            pix[i, g.ny - 1 - j] = col
    im = im.resize((g.nx * s, g.ny * s), Image.NEAREST)
    dr = ImageDraw.Draw(im)
    if rep:
        for p in rep.get("pockets", []):
            cc = g.cell(tuple(p["at"]))
            if cc:
                x, y = (cc[0] + 0.5) * s, (g.ny - 0.5 - cc[1]) * s
                dr.ellipse((x - 6, y - 6, x + 6, y + 6), outline=(200, 60, 40), width=3)
        for st in rep.get("starts", []):
            if st.get("at"):
                cc = g.cell(tuple(st["at"]))
                if cc:
                    x, y = (cc[0] + 0.5) * s, (g.ny - 0.5 - cc[1]) * s
                    r = max(4, robot_px(rep, g, s))
                    dr.ellipse((x - r, y - r, x + r, y + r), outline=COLORS["start"], width=3)
    return im


def robot_px(rep: dict[str, Any], g: Grid, s: int) -> int:
    return int(rep["robot"]["radius"] / g.res * s)


def write(g: Grid, rep: dict[str, Any], out_dir: Path, stem: str = "map") -> dict[str, str]:
    """map.pgm, map.yaml, map.png and nav.json (the report) in out_dir; `stem` names them."""
    import json

    out_dir.mkdir(parents=True, exist_ok=True)
    pgm, yml, png = out_dir / f"{stem}.pgm", out_dir / f"{stem}.yaml", out_dir / f"{stem}.png"
    write_pgm(g, pgm)
    write_yaml(g, yml, pgm.name)
    image(g, rep).save(png)
    js = out_dir / ("nav.json" if stem == "map" else f"nav_{stem.removeprefix('map_')}.json")
    body = {"format_version": NAV_FORMAT_VERSION, **{k: v for k, v in rep.items() if not k.startswith("_")}}
    body.update(source=g.source, resolution=g.res, origin=[round(g.x0, 4), round(g.y0, 4)], size=[g.nx, g.ny],
                files={"pgm": pgm.name, "yaml": yml.name, "png": png.name})
    js.write_text(json.dumps(body, ensure_ascii=False, indent=1))
    return {"pgm": str(pgm), "yaml": str(yml), "png": str(png), "json": str(js)}


# --- costmap filter masks -------------------------------------------------------------------------
# Nav2's keepout and speed filters read a mask (a map_server map) on the same grid as map.pgm. They are
# written only when the scene has something to put in them, so a scene without keep-clear areas or speed limits
# keeps exactly the files it had before.

KEEPOUT_SKIP = {"crosswalk"}  # a crosswalk crosses a keep-clear road: keeping it free keeps the sidewalks joined
SPEED_STEP = 0.01  # [m/s] per mask value: costmap_filter_info base 0.0, multiplier 0.01 (type 2, absolute)
MASK_STEMS = {"keepout": "keepout_mask", "speed": "speed_mask"}


def _regions(scene: ResolvedScene) -> list[tuple[str, Any, list[Pt]]]:
    """(kind, model, polygon) of the room's plan zones and of the areas of an outdoor room or of its site."""
    room = scene.spec.room
    out: list[tuple[str, Any, list[Pt]]] = []
    if room.plan is not None:
        out += [("zone", z, [tuple(p) for p in z.polygon]) for z in room.plan.zones]
    areas = list(room.areas) + (list(room.site.areas) if room.site is not None else [])
    out += [("area", a, a.poly) for a in areas]
    return out


def masks(g: Grid, scene: ResolvedScene) -> dict[str, tuple[Grid, dict[str, Any]]]:
    """{"keepout": (mask, summary), "speed": (mask, summary)} on g's grid; a mask with no cell set is left out.

    keepout (trinary): OCCUPIED in the areas that keep objects out (Area.clear: road, water, keep_clear=true)
    except crosswalks, FREE elsewhere (the space in front of doors is not keepout: the robot passes it). The grid is
    the map's: an indoor room's map ends at its walls, so the areas of the site around it are not in the masks.
    speed (raw): round(speed_limit / SPEED_STEP) (1..100) in the zones / areas with a speed_limit, the lowest
    where they overlap, 0 (no limit) elsewhere."""
    regions = _regions(scene)
    out: dict[str, tuple[Grid, dict[str, Any]]] = {}
    keep = Grid(g.x0, g.y0, g.res, g.nx, g.ny, [[FREE] * g.nx for _ in range(g.ny)], source="keepout")
    rows = []
    for kind, a, poly in regions:
        if kind != "area" or not a.clear or a.kind in KEEPOUT_SKIP:
            continue
        for i, j in g.cells_in(poly):
            keep.cells[j][i] = OCCUPIED
        rows.append((a.id, poly))
    for poly in [poly for kind, a, poly in regions if kind == "area" and a.kind in KEEPOUT_SKIP]:
        for i, j in g.cells_in(poly):
            keep.cells[j][i] = FREE
    if n := keep.count(OCCUPIED):
        per = [(aid, sum(keep.cells[j][i] == OCCUPIED for i, j in g.cells_in(poly))) for aid, poly in rows]
        out["keepout"] = (keep, {"areas": [{"id": k, "cells": v} for k, v in per if v], "cells": n})
    speed = Grid(g.x0, g.y0, g.res, g.nx, g.ny, [[0] * g.nx for _ in range(g.ny)], source="speed")
    limits = []
    for kind, a, poly in regions:
        if a.speed_limit is None:
            continue
        v = min(100, max(1, round(a.speed_limit / SPEED_STEP)))
        cells = list(g.cells_in(poly))
        for i, j in cells:
            if speed.cells[j][i] == 0 or v < speed.cells[j][i]:
                speed.cells[j][i] = v
        if cells:
            limits.append({"id": a.id, "kind": kind, "speed_limit": a.speed_limit, "cells": len(cells)})
    if limits:
        n = sum(1 for row in speed.cells for v in row if v)
        out["speed"] = (speed, {"zones": limits, "cells": n})
    return out


def write_mask_yaml(g: Grid, path: Path, image: str, mode: str) -> None:
    path.write_text(
        f"image: {image}\nmode: {mode}\nresolution: {g.res}\norigin: [{g.x0:.4f}, {g.y0:.4f}, 0.0]\n"
        "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.25\n"
    )


def write_masks(mk: dict[str, tuple[Grid, dict[str, Any]]], out_dir: Path) -> dict[str, str]:
    """keepout_mask.{pgm,yaml} / speed_mask.{pgm,yaml} in out_dir for the masks in `mk` (others left over from an
    earlier map are removed), and their names and summaries added to nav.json. Returns {"keepout_pgm": path, ...}."""
    import json

    files: dict[str, str] = {}
    for key, stem in MASK_STEMS.items():
        pgm, yml = out_dir / f"{stem}.pgm", out_dir / f"{stem}.yaml"
        if key not in mk:
            for f in (pgm, yml):
                f.unlink(missing_ok=True)
            continue
        m = mk[key][0]
        write_pgm(m, pgm)
        write_mask_yaml(m, yml, pgm.name, "trinary" if key == "keepout" else "raw")
        files[f"{key}_pgm"], files[f"{key}_yaml"] = str(pgm), str(yml)
    js = out_dir / "nav.json"
    if mk or js.exists():
        body = json.loads(js.read_text())
        for key in MASK_STEMS.keys() - mk.keys():
            body.pop(key, None)
            for ext in ("pgm", "yaml"):
                body["files"].pop(f"{key}_{ext}", None)
        body["files"].update({k: Path(v).name for k, v in files.items()})
        body.update({k: v[1] for k, v in mk.items()})
        js.write_text(json.dumps(body, ensure_ascii=False, indent=1))
    return files


def in_keepout(mk: dict[str, tuple[Grid, dict[str, Any]]], ps: dict[str, Any]) -> list[str]:
    """Warnings for the starts / goals of nav_goals.poses() that stand in the keepout mask."""
    if "keepout" not in mk:
        return []
    m = mk["keepout"][0]
    out = []
    for what, rows in (("start", ps.get("starts", [])), ("goal", ps.get("goals", []))):
        for p in rows:
            c = m.cell((p["x"], p["y"]))
            if c is not None and m.cells[c[1]][c[0]] == OCCUPIED:
                out.append(f"{what} {p['id']} ({p['x']:g}, {p['y']:g}) is in a keepout area: Nav2 will not drive there")
    return out
