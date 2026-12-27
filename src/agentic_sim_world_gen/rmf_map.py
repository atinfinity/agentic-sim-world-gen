"""A scene or a building as an Open-RMF building map: <name>.building.yaml, what rmf_building_map_tools
reads.

One floor is one level. Its vertices are the places of nav/places.json (same names and positions), the bends of the
lanes, and the ends of walls and doors. The lanes run only through the cells the robot's center can stand on
(nav.reach's _center): each place is joined to the nearest lane, nearest place first, and then lanes are
added where the way over the lanes is more than DETOUR times as long.
Units are meters and the map frame of nav/map.yaml (coordinate_system: cartesian_meters: no scale, no flipped y).
"""

from __future__ import annotations

import heapq
import itertools
import json
import math
from typing import TYPE_CHECKING, Any

from agentic_sim_world_gen.nav import Grid, _edt

if TYPE_CHECKING:
    from agentic_sim_world_gen.layout.room import RoomGeometry

Pt = tuple[float, float]
Cell = tuple[int, int]
ROOMY = 0.15  # [m] a lane keeps this much more than the robot's radius from things, where there is room
TIGHT_COST = 3.0  # a cell without that room costs this many times its length
DETOUR = 2.0
MERGE = 0.30  # [m] a lane that would branch off this near to a vertex starts at the vertex
DOOR_GAP = 0.05  # [m] between the robot and an automatic door, where the lane through the door begins
SAVES = 1.0  # [m] a shortcut is at least this much shorter
PASSES = 10
SAME = 0.01  # [m] two places this near are one vertex
NEXT = [(i, j, math.hypot(i, j)) for i in (-1, 0, 1) for j in (-1, 0, 1) if i or j]
STRING, INT, DOUBLE, BOOL = 1, 2, 3, 4  # the type numbers of a building.yaml's parameters


class Lanes:
    """The lane graph of one floor: vertices [(x, y)], names {vertex: name}, edges {(a, b)} with a < b."""

    def __init__(self, g: Grid, ok: list[list[bool]], tight: list[list[bool]] | None = None):
        self.g, self.ok = g, ok
        self.tight = tight or [[d * g.res < ROOMY for d in row] for row in _edt([[not v for v in row] for row in ok])]
        self.v: list[Pt] = []
        self.names: dict[int, str] = {}
        self.edges: set[tuple[int, int]] = set()
        self.gates: dict[Cell, Cell] = {}  # the cells in front of and behind an automatic door, both ways

    def stands(self, p: Pt) -> Cell | None:
        c = self.g.cell(p)
        return c if c is not None and self.ok[c[1]][c[0]] else None

    def sight(self, p: Pt, q: Pt) -> float | None:
        """How many meters of the segment lack ROOMY, or None if it leaves the cells the robot can stand on."""
        g = self.g
        n = max(1, math.ceil(math.dist(p, q) / g.res * 8))
        tight = 0
        for k in range(n + 1):
            t = k / n
            x = (p[0] + (q[0] - p[0]) * t - g.x0) / g.res
            y = (p[1] + (q[1] - p[1]) * t - g.y0) / g.res
            cells = {(i, j) for i in (math.floor(x - 1e-6), math.floor(x + 1e-6))
                     for j in (math.floor(y - 1e-6), math.floor(y + 1e-6))}
            if not all(0 <= i < g.nx and 0 <= j < g.ny and self.ok[j][i] for i, j in cells):
                return None
            tight += any(self.tight[j][i] for i, j in cells)
        return tight / (n + 1) * math.dist(p, q)

    def gate(self, a: Pt, b: Pt, radius: float, places: list[Pt]) -> bool:
        """Let lanes through the door a-b only straight across it, from one side to the other: RMF asks for a door
        when the robot enters the lane that crosses it, so that lane has to begin where the robot is still clear of
        it. False, and nothing changed, when there is no such way (a door off the map, no room, a place in it)."""
        g = self.g
        n = math.dist(a, b)
        mid, across = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), ((a[1] - b[1]) / n, (b[0] - a[0]) / n)
        clear = radius + DOOR_GAP

        def side(sign: int) -> Cell | None:
            for k in range(1, 8):
                d = sign * (clear + k * g.res)
                c = self.stands((mid[0] + across[0] * d, mid[1] + across[1] * d))
                if c is not None and _off(g.center(*c), a, b) >= clear:
                    return c
            return None

        box = [g.cell((x, y)) for x in (min(a[0], b[0]) - clear, max(a[0], b[0]) + clear)
               for y in (min(a[1], b[1]) - clear, max(a[1], b[1]) + clear)]
        i0, j0, i1, j1 = 0, 0, g.nx - 1, g.ny - 1
        if box[0] is not None:
            i0, j0 = box[0]
        if box[-1] is not None:
            i1, j1 = box[-1]
        near = {(i, j) for j in range(j0, j1 + 1) for i in range(i0, i1 + 1)
                if self.ok[j][i] and _off(g.center(i, j), a, b) < clear}
        one, two = side(1), side(-1)
        if (one is None or two is None or self.sight(g.center(*one), g.center(*two)) is None
                or near & {g.cell(p) for p in places}
                or self.gates.keys() & (near | {one, two})):  # it would shut the way of a door close by
            return False
        for i, j in near:
            self.ok[j][i] = False
        self.gates[one], self.gates[two] = two, one
        return True

    def add(self, p: Pt) -> int:
        self.v.append(p)
        return len(self.v) - 1

    def join(self, a: int, b: int) -> None:
        if a != b:
            self.edges.add((min(a, b), max(a, b)))

    def split(self, e: tuple[int, int], p: Pt) -> int:
        """A vertex at p on edge e (or the end of e that is there)."""
        for k in e:
            if math.dist(self.v[k], p) < SAME:
                return k
        self.edges.discard(e)
        n = self.add(p)
        self.join(e[0], n)
        self.join(n, e[1])
        return n

    def seeds(self) -> dict[Cell, tuple[float, Pt, Any]]:
        """{cell: (distance, point, vertex or edge)}: the point of the graph nearest to the middle of each cell on it."""
        out: dict[Cell, tuple[float, Pt, Any]] = {}

        def put(p: Pt, what: Any) -> None:
            c = self.g.cell(p)
            if not self.ok[c[1]][c[0]]:
                return  # in a doorway
            d = math.dist(p, self.g.center(*c))
            if c not in out or d < out[c][0]:
                out[c] = (d, p, what)

        for a, b in sorted(self.edges):
            p, q = self.v[a], self.v[b]
            n = max(1, math.ceil(math.dist(p, q) / self.g.res * 4))
            for k in range(1, n):
                put((p[0] + (q[0] - p[0]) * k / n, p[1] + (q[1] - p[1]) * k / n), (a, b))
        used = {k for e in self.edges for k in e} or set(range(len(self.v)))
        for k in sorted(used):  # a vertex wins over a lane in its cell
            c = self.g.cell(self.v[k])
            out[c] = (0.0, self.v[k], k)
        return out

    def flood(self, seeds, goals=()) -> tuple[dict[Cell, float], dict[Cell, Cell | None], Cell | None]:
        """(cost, previous cell) of the cells from the seeds outwards, and the first of `goals` met (it stops there)."""
        g, ok = self.g, self.ok
        dist: dict[Cell, float] = {c: 0.0 for c in seeds}
        prev: dict[Cell, Cell | None] = {c: None for c in seeds}
        heap = [(0.0, c) for c in sorted(seeds)]
        while heap:
            d, c = heapq.heappop(heap)
            if d > dist[c]:
                continue
            if c in goals:
                return dist, prev, c
            i, j = c
            for di, dj, w in NEXT:
                a, b = i + di, j + dj
                if not (0 <= a < g.nx and 0 <= b < g.ny) or not ok[b][a]:
                    continue
                if di and dj and not (ok[j][a] and ok[b][i]):
                    continue  # no cutting a corner
                nd = d + w * g.res * (TIGHT_COST if self.tight[b][a] else 1.0)
                if nd < dist.get((a, b), math.inf):
                    dist[(a, b)], prev[(a, b)] = nd, c
                    heapq.heappush(heap, (nd, (a, b)))
            if q := self.gates.get(c):
                nd = d + math.dist(c, q) * g.res
                if nd < dist.get(q, math.inf):
                    dist[q], prev[q] = nd, c
                    heapq.heappush(heap, (nd, q))
        return dist, prev, None

    def straight(self, pts: list[Pt]) -> list[Pt]:
        """The bends that are left when each lane goes on as far as it can see, without going where there is less
        room than on the way it replaces."""
        room = [0.0]
        for p, q in itertools.pairwise(pts):
            room.append(room[-1] + (self.sight(p, q) or 0.0))
        out, i = [pts[0]], 0
        while i < len(pts) - 1:
            k = len(pts) - 1
            while k > i + 1:
                t = self.sight(pts[i], pts[k])
                if t is not None and t <= room[k] - room[i] + 1.5 * self.g.res:
                    break
                k -= 1
            out.append(pts[k])
            i = k
        return out

    def vertex(self, seed, toward: Pt) -> int:
        """The vertex to start a lane at from the graph's point `seed`: one that is near and sees `toward`, or a new one."""
        _, p, at = seed
        if isinstance(at, int):
            return at
        near = min(at, key=lambda k: math.dist(self.v[k], p))
        if math.dist(self.v[near], p) < MERGE and self.sight(self.v[near], toward) is not None:
            return near
        return self.split(at, p)

    def connect(self, a: int, cells: list[Cell], b: int) -> None:
        """Lanes from vertex a along `cells` to vertex b."""
        way = [self.v[a]]
        for q in [*(self.g.center(*c) for c in cells), self.v[b]]:
            if math.dist(way[-1], q) > 1e-6:
                way.append(q)
        way = self.straight(way)
        last = a
        for q in way[1:-1]:
            n = self.add(q)
            self.join(last, n)
            last = n
        self.join(last, b)

    def apart(self) -> list[dict[int, float]]:
        """The length of the way over the lanes from each vertex to every other."""
        near: list[dict[int, float]] = [{} for _ in self.v]
        for a, b in self.edges:
            near[a][b] = near[b][a] = math.dist(self.v[a], self.v[b])
        out = []
        for k in range(len(self.v)):
            dist, heap = {k: 0.0}, [(0.0, k)]
            while heap:
                d, i = heapq.heappop(heap)
                if d > dist[i]:
                    continue
                for n, w in near[i].items():
                    if d + w < dist.get(n, math.inf):
                        dist[n] = d + w
                        heapq.heappush(heap, (d + w, n))
            out.append(dist)
        return out

    def gain(self, r, q, d: float, far: list[dict[int, float]]) -> float:
        """How much shorter than the lanes a new way of length d between two seeds is; 0 if it is no shortcut."""
        (_, p, a), (_, u, b) = r, q
        if a == b:
            return 0.0
        over = min(math.dist(p, self.v[x]) + far[x].get(y, math.inf) + math.dist(self.v[y], u)
                   for x in ((a,) if isinstance(a, int) else a) for y in ((b,) if isinstance(b, int) else b))
        return over - d if over > DETOUR * d and over - d > SAVES else 0.0

    def shortcuts(self) -> None:
        """Lanes where the way over the lanes is a detour, the longest detour first. Where the cells nearest to one
        lane meet those nearest to another, there is a way from the one to the other."""
        for _ in range(PASSES):
            seeds = self.seeds()
            dist, prev, _ = self.flood(seeds)
            root: dict[Cell, Cell] = {}
            length: dict[Cell, float] = {}  # in meters, where dist counts tight cells more
            for c in sorted(dist, key=lambda c: dist[c]):
                b = prev[c]
                root[c] = c if b is None else root[b]
                length[c] = 0.0 if b is None else length[b] + math.dist(b, c) * self.g.res
            meet: dict[tuple[Cell, Cell], tuple[float, Cell, Cell]] = {}
            for (i, j), r in root.items():
                for n in ((i + 1, j), (i, j + 1), self.gates.get((i, j))):
                    if n in root and root[n] != r:
                        d = length[(i, j)] + length[n] + math.dist((i, j), n) * self.g.res
                        if d < meet.get((r, root[n]), (math.inf,))[0]:
                            meet[(r, root[n])] = (d, (i, j), n)
            far = self.apart()
            found = sorted(((self.gain(seeds[r], seeds[q], d, far), r, q, d, c, n)
                            for (r, q), (d, c, n) in meet.items()), reverse=True)
            added = False
            for was, r, q, d, c, n in found:
                if was <= 0:
                    break
                if any(not isinstance(seeds[x][2], int) and seeds[x][2] not in self.edges for x in (r, q)):
                    continue  # its lane was split in this pass: the next pass sees it
                if self.gain(seeds[r], seeds[q], d, far) <= 0:
                    continue
                cells = [*_back(prev, c)[::-1], *_back(prev, n)]
                a = self.vertex(seeds[r], self.g.center(*cells[min(1, len(cells) - 1)]))
                b = self.vertex(seeds[q], self.g.center(*cells[max(-2, -len(cells))]))
                self.connect(a, cells, b)
                far, added = self.apart(), True
            if not added:
                return


def _back(prev: dict[Cell, Cell | None], c: Cell) -> list[Cell]:
    """The cells from c back to its seed."""
    out = [c]
    while (p := prev[out[-1]]) is not None:
        out.append(p)
    return out


def _off(p: Pt, a: Pt, b: Pt) -> float:
    """From p to the segment a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = min(1.0, max(0.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.dist(p, (a[0] + dx * t, a[1] + dy * t))


def _cross(p: Pt, q: Pt, a: Pt, b: Pt) -> bool:
    def side(o: Pt, u: Pt, v: Pt) -> float:
        return (u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0])

    return side(p, q, a) * side(p, q, b) <= 0 and side(a, b, p) * side(a, b, q) <= 0


def lanes(g: Grid, ok: list[list[bool]], places: list[tuple[str | None, Pt]], doors=(),
          radius: float = 0.0) -> tuple[Lanes, dict[str, Any]]:
    """The lanes between `places` [(name or None, (x, y))], from the first one on. `doors`: automatic doors
    [(name, end, end)] (Lanes.gate). The report: lost (names of the places the robot cannot stand at), close (names of
    the doors crossed by a lane that does not begin clear of them, or that crosses another door too), same (name, name of the place it coincides with), groups (the names in each
    part of the graph; more than one part when there is no way between them)."""
    net = Lanes(g, [list(row) for row in ok])
    loose = [d for d in doors if not net.gate(d[1], d[2], radius, [p for _, p in places])]
    lost, same, todo = [], [], []
    for name, p in places:
        if net.stands(p) is None:
            lost.append(name)
        elif twin := next((n for n, q in todo if math.dist(p, q) < SAME), None):
            same.append((name, twin))
        else:
            todo.append((name, p))
    groups: list[list[str | None]] = []
    while todo:
        name, p = todo.pop(0)
        part = Lanes(g, net.ok, net.tight)
        part.gates = net.gates
        k = part.add(p)
        part.names[k] = name
        groups.append([name])
        while todo:
            goals: dict[Cell, int] = {}
            for n, (_, q) in enumerate(todo):
                goals.setdefault(g.cell(q), n)
            seeds = part.seeds()
            _, prev, hit = part.flood(seeds, goals)
            if hit is None:
                break
            name, q = todo.pop(goals[hit])
            cells = _back(prev, hit)[::-1]
            a = part.vertex(seeds[cells[0]], g.center(*cells[1]) if len(cells) > 1 else q)
            if math.dist(part.v[a], q) < SAME and a not in part.names:  # a bend is there already
                k, part.v[a] = a, q
            else:
                k = part.add(q)
                part.connect(a, cells, k)
            part.names[k] = name
            groups[-1].append(name)
        part.shortcuts()
        base = len(net.v)
        net.v += part.v
        net.names |= {base + k: n for k, n in part.names.items()}
        net.edges |= {(base + a, base + b) for a, b in part.edges}
    close = []
    for n, a, b in loose:
        over = [(net.v[i], net.v[j]) for i, j in net.edges if _cross(net.v[i], net.v[j], a, b)]
        # RMF asks for one door a lane, so a lane through two of them is as bad as one that begins too near
        if any(min(_off(p, a, b), _off(q, a, b)) < radius or any(m != n and _cross(p, q, c, d) for m, c, d in doors)
               for p, q in over):
            close.append(n)
    return net, {"lost": [n for n in lost if n], "close": close, "same": [s for s in same if s[0]], "groups": groups}


def walls(geom: RoomGeometry) -> list[tuple[Pt, Pt]]:
    """The walls' center lines, cut at doors and openings (a window does not cut its wall)."""
    out = []
    for w in geom.walls:
        u = 0.0
        for u0, u1 in sorted(w.interval(o) for o in w.openings if o.kind != "window"):
            if u0 > u + 1e-6:
                out.append((w.at(u), w.at(u0)))
            u = max(u, u1)
        if w.length > u + 1e-6:
            out.append((w.at(u), w.at(w.length)))
    return out


def doors(geom: RoomGeometry) -> list[tuple[str, Pt, Pt]]:
    """(name, end, end) of the automatic doors; the name is the <name> of ros_run.py's /doors/<name>/open."""
    ways = [(w, o) for w in geom.walls for o in w.openings if o.style != "open"]
    if not ways:
        return []
    from agentic_sim_world_gen.usd.door import prim_name  # needs pxr

    out, used = [], set()
    for w, o in ways:
        name = prim_name(o.id, used)
        if o.style == "auto_sliding":
            u0, u1 = w.interval(o)
            out.append((name, w.at(u0), w.at(u1)))
    return out


def level(net: Lanes, geom: RoomGeometry, elevation: float = 0.0, prefix: str = "",
          with_doors: bool = True) -> dict[str, Any]:
    """One entry of a building.yaml's `levels`. prefix: in front of the names of the doors."""
    verts = [[round(x, 3), round(y, 3), 0.0, net.names.get(k) or ""] for k, (x, y) in enumerate(net.v)]
    index: dict[Pt, int] = {}

    def at(p: Pt) -> int:  # walls and doors share their ends, but not the lanes' vertices
        key = (round(p[0], 3), round(p[1], 3))
        if key not in index:
            index[key] = len(verts)
            verts.append([*key, 0.0, ""])
        return index[key]

    return {
        "elevation": round(elevation, 4),
        "vertices": verts,
        "lanes": [[a, b, {"bidirectional": [BOOL, True], "graph_idx": [INT, 0], "orientation": [STRING, ""]}]
                  for a, b in sorted(net.edges)],
        "walls": [[at(a), at(b), {}] for a, b in walls(geom)],
        "doors": [[at(a), at(b), {"name": [STRING, prefix + n], "type": [STRING, "double_sliding"],
                                  "motion_axis": [STRING, "start"], "motion_degrees": [DOUBLE, 90.0],
                                  "motion_direction": [INT, 1], "right_left_ratio": [DOUBLE, 1.0]}]
                  for n, a, b in doors(geom)] if with_doors else [],
    }


def lift(row: dict[str, Any], start: str) -> dict[str, Any]:
    """One entry of `lifts` from a row of building.elevators(). The lift's own y axis points into the car, so its
    width is along the wall and its door is on the -y side."""
    names = [f["name"] for f in row["floors"]]
    first = start if start in names else names[0]
    (width, depth), (x, y) = row["size"], row["center"]
    yaw = (row["yaw"] - 90.0 + 180.0) % 360.0 - 180.0
    return {
        "x": round(x, 4), "y": round(y, 4), "yaw": round(math.radians(yaw), 6), "width": width, "depth": depth,
        "reference_floor_name": first, "initial_floor_name": first, "lowest_floor": names[0], "highest_floor": names[-1],
        "level_doors": {n: ["door"] for n in names},
        "doors": {"door": {"door_type": 2, "motion_axis_orientation": 0.0, "width": round(row["floors"][0]["door_width"], 4),
                           "x": 0.0, "y": round(-depth / 2, 4)}},
        "plugins": False,
    }


def car_lane(net: Lanes, land: Pt, car: Pt) -> bool:
    """A lane from the vertex at `land` (in front of the door) straight into the car; False if it is not free."""
    k = next((k for k, p in enumerate(net.v) if math.dist(p, land) < SAME), None)
    if k is None or net.stands(car) is None or net.sight(net.v[k], car) is None:
        return False
    net.join(k, net.add(car))
    return True


def dump(name: str, levels: dict[str, Any], lifts: dict[str, Any], reference: str) -> str:
    """The file's text. JSON values are YAML too; one vertex, lane, wall or door per line."""
    def js(v: Any) -> str:
        return json.dumps(v, ensure_ascii=False)

    out = ["# made by agentic-sim-world-gen rmf-map; meters, in the frame of the Nav2 map", f"name: {js(name)}",
           "coordinate_system: cartesian_meters", f"reference_level_name: {js(reference)}", "parameters: {}", "levels:"]
    for n, lv in levels.items():
        out += [f"  {js(n)}:", f"    elevation: {js(lv['elevation'])}"]
        for key in ("vertices", "lanes", "walls", "doors"):
            out += [f"    {key}:", *(f"      - {js(row)}" for row in lv[key])] if lv[key] else [f"    {key}: []"]
        out += [f"    {key}: []" for key in ("measurements", "models", "floors")]
    out += ["lifts:", *(f"  {js(n)}: {js(v)}" for n, v in lifts.items())] if lifts else ["lifts: {}"]
    return "\n".join(out) + "\n"


def draw(im, g: Grid, lv: dict[str, Any], s: int) -> None:
    """Walls (blue), doors (red), lanes and places on nav.image's picture (scale s)."""
    from PIL import ImageDraw, ImageFont

    dr = ImageDraw.Draw(im)
    font = ImageFont.load_default(13)

    def px(k: int) -> Pt:
        x, y = lv["vertices"][k][:2]
        return (x - g.x0) / g.res * s, (g.ny - (y - g.y0) / g.res) * s

    for key, col, width in (("walls", (40, 80, 160), 3), ("lanes", (230, 120, 20), 3), ("doors", (200, 30, 40), 5)):
        for a, b, _ in lv[key]:
            dr.line([px(a), px(b)], fill=col, width=width)
    used = {k for a, b, _ in lv["lanes"] for k in (a, b)}
    for k, (_, _, _, name) in enumerate(lv["vertices"]):
        if name or k in used:
            (x, y), r = px(k), 6 if name else 3
            dr.ellipse((x - r, y - r, x + r, y + r), fill=(170, 40, 160) if name else (230, 120, 20))
            if name:
                w = dr.textlength(name, font=font)
                dr.text((min(x + 8, im.width - w - 2), y - 16), name, fill=(20, 20, 20), font=font,
                        stroke_width=2, stroke_fill=(255, 255, 255))
