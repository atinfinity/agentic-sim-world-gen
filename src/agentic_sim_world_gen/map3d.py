"""3D map of a composed scene: a point cloud (nav/map3d.pcd) and an OctoMap (nav/map3d.bt), for rooms with raised
floors, stairs and outdoor sites, where the 2D map of nav.py is not enough.

- Source: the visible render geometry of scene.usda, read with pxr (no Isaac Sim). Invisible prims and the guide /
  proxy purposes are left out, so the box colliders are not in it, and whether a collider is enabled does not matter.
  Glass is kept (a robot runs into it, though a LiDAR sees through it). The panels of the automatic doors are left out
  unless closed_doors: they open for a robot, as in the 2D map. Rigid bodies are where they were authored, before physics
  settles them; a robot is never in it (add_robot writes its own layer).
- Frame: the stage's (Z-up, meters), the map frame of nav/map.yaml. Voxels lie on multiples of the resolution from the
  origin, as OctoMap's keys do. A surface on a voxel boundary belongs to the voxel inside the solid: a floor at z = 0
  is occupied in [-res, 0] and free above.
- Occupied: a surface that free space touches. Free: every empty voxel connected to the space above the drivable floor,
  worked out from the geometry and not from what a sensor has seen. All others stay unknown: inside solids and closed
  furniture, under the floor, outside the room. The points are on the surfaces, one per occupied voxel.
- Meshes as authored: subdivision surfaces unrefined, skinned meshes in their rest pose, cut-out opacity solid.

Pure Python (no numpy). A row of voxels along x is an int, bit i = voxel i, keyed by (j, k)."""

from __future__ import annotations

import math
import struct
from typing import TYPE_CHECKING, Any, NamedTuple

from agentic_sim_world_gen import nav

if TYPE_CHECKING:
    from agentic_sim_world_gen.scene.spec import ResolvedScene

Rows = dict[tuple[int, int], int]
Vec = tuple[float, float, float]

HEADROOM = 2.0  # [m] the map goes at least this far above the highest floor
MAX_HEIGHT = 50.0  # [m] and at most this far: a sky dome would make it huge
CENTER = 1 << 15  # OctoMap: key = floor(coordinate / res) + CENTER
DEPTH = 16
SOLIDS = {"Cube", "Sphere", "Cylinder", "Cone", "Capsule", "Plane"}
SIDES = 24  # facets around a round gprim
NOT_FINITE = "a point or transform that is no finite number"


class Box(NamedTuple):
    """The mapped volume: voxel (i, j, k) is [(x0 + i) * res, (x0 + i + 1) * res] x ..."""
    res: float
    x0: int
    y0: int
    z0: int
    nx: int
    ny: int
    nz: int


# --- geometry -------------------------------------------------------------------------------------------


def _solid(prim: Any, at: Any) -> tuple[list[Vec], list[tuple[int, ...]]]:
    """Points and outward faces of an analytic gprim, in its own space."""
    from pxr import UsdGeom

    kind = prim.GetTypeName()
    if kind == "Cube":
        h = UsdGeom.Cube(prim).GetSizeAttr().Get(at) / 2
        pts = [(x, y, z) for z in (-h, h) for y in (-h, h) for x in (-h, h)]
        return pts, [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    if kind == "Plane":
        p = UsdGeom.Plane(prim)
        w, d = p.GetWidthAttr().Get(at) / 2, p.GetLengthAttr().Get(at) / 2
        ring, faces, axis = [(-w, -d, 0.0), (w, -d, 0.0), (w, d, 0.0), (-w, d, 0.0)], [(0, 1, 2, 3)], p.GetAxisAttr().Get()
        return [_turn(q, axis) for q in ring], faces
    g = getattr(UsdGeom, kind)(prim)
    r = g.GetRadiusAttr().Get(at)
    half = 0.0 if kind == "Sphere" else g.GetHeightAttr().Get(at) / 2
    axis = "Z" if kind == "Sphere" else g.GetAxisAttr().Get()
    if kind in ("Cylinder", "Cone"):
        prof = [(0.0, -half), (r, -half), (r if kind == "Cylinder" else 0.0, half), (0.0, half)]
    else:  # half circles, the straight part of a capsule between them
        q = SIDES // 4
        arc = [(r * math.cos(a), r * math.sin(a)) for a in (math.pi / 2 * n / q for n in range(q + 1))]
        prof = [(x, -half - z) for x, z in reversed(arc)] + [(x, half + z) for x, z in arc]
    pts = [_turn((x * math.cos(a), x * math.sin(a), z), axis) for x, z in prof
           for a in (2 * math.pi * s / SIDES for s in range(SIDES))]
    faces = [(n * SIDES + s, n * SIDES + (s + 1) % SIDES, (n + 1) * SIDES + (s + 1) % SIDES, (n + 1) * SIDES + s)
             for n in range(len(prof) - 1) for s in range(SIDES)]
    return pts, faces


def _turn(p: Vec, axis: str) -> Vec:
    """From a +Z axis to `axis` (a rotation: the faces stay outward)."""
    x, y, z = p
    return (z, x, y) if axis == "X" else (y, z, x) if axis == "Y" else p


def _mesh(prim: Any, at: Any) -> tuple[list[Vec], list[tuple[int, ...]]]:
    from pxr import UsdGeom

    m = UsdGeom.Mesh(prim)
    pts, idx, counts, holes = (memoryview(v).tolist() if (v := a.Get(at)) else [] for a in (  # item by item is 200 times slower
        m.GetPointsAttr(), m.GetFaceVertexIndicesAttr(), m.GetFaceVertexCountsAttr(), m.GetHoleIndicesAttr()))
    left = m.GetOrientationAttr().Get() == "leftHanded"
    faces, i = [], 0
    for n, c in enumerate(counts):
        f = tuple(idx[i:i + c])
        i += c
        if n not in holes and len(f) == c and c >= 3 and max(f) < len(pts) and min(f) >= 0:
            faces.append(f[::-1] if left else f)
    return pts, faces


class Part(NamedTuple):
    path: str
    local: list[Vec]  # shared by the instances of a mesh: a fence of 27 is millions of points on the stage
    faces: list[tuple[int, ...]]  # outward
    m: Any  # Gf.Matrix4d, local to stage

    def points(self) -> list[Vec]:
        (a, b, c, _), (d, e, f, _), (g, h, i, _), (tx, ty, tz, _) = self.m
        return [(a * x + d * y + g * z + tx, b * x + e * y + h * z + ty, c * x + f * y + i * z + tz) for x, y, z in self.local]


class Geometry(NamedTuple):
    parts: list[Part]
    doors: list[str]  # automatic doors whose panels were left out
    skipped: dict[str, int]  # prim type -> how many visible ones have no surface this can read
    missing: list[str]  # objects with no geometry at all
    lost: dict[str, list[str]]  # why -> the visible prims that are not in it


def read(stage: Any, closed_doors: bool = False) -> Geometry:
    """The visible render geometry of the stage in meters, Z up. Animated values are the ones at their first sample.
    Nothing here may outlive the call with a reference to the stage: its layers would stay open, and the next
    compose_scene could not write the file."""
    from pxr import Gf, Usd, UsdGeom

    if UsdGeom.GetStageUpAxis(stage) != "Z" or UsdGeom.GetStageMetersPerUnit(stage) != 1.0:
        raise ValueError("the stage must be Z-up in meters, as compose_scene writes it")
    out = Geometry([], [], {}, [], {})
    first = Usd.TimeCode.EarliestTime()
    xf = UsdGeom.XformCache(first)
    local: dict[Any, tuple[list[Vec], list[tuple[int, ...]]]] = {}  # instances share their mesh
    # what Hydra draws of a prototype: it may lie under an over (the way to hide it by itself), but not be one
    drawn = Usd.PrimIsActive & Usd.PrimIsLoaded & Usd.PrimHasDefiningSpecifier & ~Usd.PrimIsAbstract

    def lose(why: str, prim: Any) -> None:
        if (path := str(prim.GetPath())) not in (names := out.lost.setdefault(why, [])):
            names.append(path)

    # (root, for a prototype of a PointInstancer the matrices that take its space to the stage, and the prototypes it is in)
    todo: list[tuple[Any, Any, tuple[Any, ...]]] = [(stage.GetPseudoRoot(), None, ())]
    while todo:
        root, place, within = todo.pop()
        it = iter(Usd.PrimRange(root, Usd.TraverseInstanceProxies(drawn) if within else Usd.TraverseInstanceProxies()))
        base = xf.GetLocalToWorldTransform(root.GetParent()).GetInverse() if within else None
        for prim in it:
            im = UsdGeom.Imageable(prim)
            if not im:
                continue
            if im.ComputeVisibility(first) == "invisible":
                it.PruneChildren()
                continue
            if not closed_doors and prim.GetName().startswith("Panel_") and prim.GetParent().GetCustomDataByKey("agentic_sim_world_gen:door"):
                if (door := prim.GetParent().GetName()) not in out.doors:
                    out.doors.append(door)
                it.PruneChildren()
                continue
            if prim.IsA(UsdGeom.PointInstancer):
                it.PruneChildren()
                pi = UsdGeom.PointInstancer(prim)
                # a real time: velocities are extrapolated to it
                times = [t for a in (pi.GetPositionsAttr(), pi.GetOrientationsAttr()) for t in a.GetTimeSamples()[:1]]
                now = Usd.TimeCode(min(times)) if times else first
                # unmasked: the default drops the hidden ones, and the rest no longer line up with proto and mask
                at = pi.ComputeInstanceTransformsAtTime(now, now, pi.ExcludeProtoXform, pi.IgnoreMask) or []
                proto = pi.GetProtoIndicesAttr().Get(now) or []
                mask = pi.ComputeMaskAtTime(now)
                w = xf.GetLocalToWorldTransform(prim)
                w = [w * base * q for q in place] if within else [w]
                for n, path in enumerate(pi.GetPrototypesRel().GetForwardedTargets()):
                    mine = [Gf.Matrix4d(t) for t, p, on in zip(at, proto, mask or [True] * len(at), strict=False) if p == n and on]
                    p = stage.GetPrimAtPath(path)
                    if mine and not (p and p.HasDefiningSpecifier() and not p.IsAbstract() and path not in within
                                     and not prim.GetPath().HasPrefix(path)):
                        lose(f"USD does not draw its prototype {path} (an over, a class, missing or around itself)", prim)
                    elif mine and p.IsActive():
                        todo.append((p, [t * q for t in mine for q in w], (*within, path)))
                continue
            if not prim.IsA(UsdGeom.Gprim) or im.ComputePurpose() not in ("default", "render"):
                continue
            if prim.GetTypeName() != "Mesh" and prim.GetTypeName() not in SOLIDS:
                out.skipped[prim.GetTypeName()] = out.skipped.get(prim.GetTypeName(), 0) + 1
                continue
            key = (prim.GetPrimInPrototype() if prim.IsInstanceProxy() else prim).GetPath()
            if key not in local:
                pts, faces = _mesh(prim, first) if prim.GetTypeName() == "Mesh" else _solid(prim, first)
                if not faces:
                    lose("no faces", prim)
                elif not math.isfinite(sum(map(sum, pts))):  # a NaN or an infinity stays one in the sum
                    lose(NOT_FINITE, prim)
                    faces = []
                local[key] = pts, faces
            if not local[key][1]:
                continue
            m = xf.GetLocalToWorldTransform(prim)
            for q in place if within else [None]:
                part = Part(str(prim.GetPath()), *local[key], m if q is None else m * base * q)
                if math.isfinite(sum(map(sum, part.m))):
                    out.parts.append(part)
                else:
                    lose(NOT_FINITE, prim)
    objects = stage.GetPrimAtPath("/World/Objects")
    for o in objects.GetChildren() if objects else []:  # hidden is a choice, empty is an asset that did not load
        if not any(p.IsA(UsdGeom.Gprim) or p.IsA(UsdGeom.PointInstancer) for p in Usd.PrimRange(o, Usd.TraverseInstanceProxies())):
            out.missing.append(o.GetName())
    return out


# --- voxels ---------------------------------------------------------------------------------------------


def voxelize(parts: list[Part], box: Box) -> dict[int, Vec]:
    """Voxel (k * ny + j) * nx + i -> a point of a surface in it. No 6-connected path leads through a closed mesh
    without one of these voxels, and each of them has a surface in it."""
    res, inv = box.res, 1 / box.res
    nx, ny, nz = box.nx, box.ny, box.nz
    ox, oy, oz = box.x0 * res, box.y0 * res, box.z0 * res
    n3, tol = (nx, ny, nz), min(1e-3, res / 10) * inv  # tol [voxels]: how far a surface is pushed into its solid
    out: dict[int, Vec] = {}
    for part in parts:
        side = -tol if part.m.GetDeterminant() < 0 else tol  # a mirrored part has its faces inside out
        ps = [((x - ox) * inv, (y - oy) * inv, (z - oz) * inv) for x, y, z in part.points()]  # in voxels
        keys: list[int | None] = []
        for p in ps:
            x, y, z = p
            key = None
            if 0 < x < nx and 0 < y < ny and 0 < z < nz:
                i, j, k = int(x), int(y), int(z)
                if tol < x - i < 1 - tol and tol < y - j < 1 - tol and tol < z - k < 1 - tol:
                    key = (k * ny + j) * nx + i
            keys.append(key)
        for f in part.faces:
            k0 = keys[f[0]]
            if k0 is not None and all(keys[v] == k0 for v in f):  # the whole face is in one voxel
                if k0 not in out:
                    x, y, z = ps[f[0]]
                    out[k0] = (ox + x * res, oy + y * res, oz + z * res)
                continue
            a = ps[f[0]]
            for v in range(1, len(f) - 1):
                _triangle(out, a, ps[f[v]], ps[f[v + 1]], n3, side, (ox, oy, oz), res)
    return out


def _triangle(out: dict[int, Vec], a: Vec, b: Vec, c: Vec, n3: tuple[int, int, int], tol: float, o: Vec, res: float) -> None:
    for d in range(3):
        if max(a[d], b[d], c[d]) < 0 or min(a[d], b[d], c[d]) > n3[d]:
            return
    ux, uy, uz, vx, vy, vz = b[0] - a[0], b[1] - a[1], b[2] - a[2], c[0] - a[0], c[1] - a[1], c[2] - a[2]
    n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
    size = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
    if size < 1e-12:
        return
    nx, ny, nz = n3
    ox, oy, oz = o
    stride = (1, nx, nx * ny)
    at = [0.0, 0.0, 0.0]
    edges = ((a, b), (b, c), (c, a))
    # the lines through the voxel centers along each axis: of two neighbours with the face between them one is hit
    for w in range(3):
        if abs(n[w]) < 1e-9 * size:
            continue
        u, v = (w + 1) % 3, (w + 2) % 3
        push = math.copysign(tol, n[w] * tol)
        for q in range(max(0, math.ceil(min(a[v], b[v], c[v]) - 0.5)), min(n3[v] - 1, math.floor(max(a[v], b[v], c[v]) - 0.5)) + 1):
            y, ends = q + 0.5, []
            for s, t in edges:
                if (s[v] <= y) != (t[v] <= y):
                    f = (y - s[v]) / (t[v] - s[v])
                    ends.append((s[u] + f * (t[u] - s[u]), s[w] + f * (t[w] - s[w])))
            if len(ends) < 2:
                continue
            (u0, h0), (u1, h1) = min(ends), max(ends)
            slope = (h1 - h0) / (u1 - u0) if u1 > u0 else 0.0
            for p in range(max(0, math.ceil(u0 - 0.5 - 1e-9)), min(n3[u] - 1, math.floor(u1 - 0.5 + 1e-9)) + 1):
                h = h0 + (p + 0.5 - u0) * slope
                r = math.floor(h - push)
                if 0 <= r < n3[w]:
                    at[u], at[v], at[w] = p + 0.5, y, h
                    out[p * stride[u] + q * stride[v] + r * stride[w]] = (ox + at[0] * res, oy + at[1] * res, oz + at[2] * res)
    # the edges: faces and bars thinner than a voxel miss those lines
    mx, my, mz = (a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3, (a[2] + b[2] + c[2]) / 3
    px, py, pz = (tol * x / size for x in n)
    for s, t in edges:
        steps = max(1, math.ceil(2 * math.dist(s, t)))
        for e in range(steps):
            f = e / steps
            x, y, z = s[0] + f * (t[0] - s[0]), s[1] + f * (t[1] - s[1]), s[2] + f * (t[2] - s[2])
            dx, dy, dz = mx - x, my - y, mz - z
            g = abs(tol) / (math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0)  # into the face too, at its border
            i, j, k = math.floor(x + g * dx - px), math.floor(y + g * dy - py), math.floor(z + g * dz - pz)
            if 0 <= i < nx and 0 <= j < ny and 0 <= k < nz:
                key = (k * ny + j) * nx + i
                if key not in out:
                    out[key] = (ox + x * res, oy + y * res, oz + z * res)


def _spread(s: int, o: int) -> int:
    """The runs of `o` that a bit of `s` is in."""
    s &= o
    up, down, pu, pd, n = s, s, o, o, 1
    while n < o.bit_length():
        up |= pu & (up << n)
        down |= pd & (down >> n)
        pu &= pu << n
        pd &= pd >> n
        n *= 2
    return up | down


def flood(seeds: Rows, open_: Rows) -> Rows:
    """The voxels of `open_` a 6-connected path leads to from `seeds`."""
    out: Rows = {}
    todo = list(seeds.items())
    while todo:
        (j, k), bits = todo.pop()
        o, had = open_.get((j, k), 0), out.get((j, k), 0)
        new = _spread(bits & ~had, o) & ~had
        if not new:
            continue
        out[(j, k)] = had | new
        for r in ((j - 1, k), (j + 1, k), (j, k - 1), (j, k + 1)):
            if n := new & open_.get(r, 0) & ~out.get(r, 0):
                todo.append((r, n))
    return out


def _spaces(seeds: Rows, open_: Rows, least: int) -> Rows:
    """The space over the seeds. One with fewer than `least` of them is the inside of something the 2D map has no box
    for (the leaf of a door that stands in the doorway): it stays unknown."""
    out: Rows = {}
    left = {r: b for r, bits in seeds.items() if (b := bits & open_.get(r, 0))}
    while left:
        r, bits = next(iter(left.items()))
        space = flood({r: bits & -bits}, open_)
        if sum((b & space.get(q, 0)).bit_count() for q, b in left.items()) >= least:
            for q, b in space.items():
                out[q] = out.get(q, 0) | b
        left = {q: rest for q, b in left.items() if (rest := b & ~space.get(q, 0))}
    return out


def _touched(free: Rows, j: int, k: int) -> int:
    """The voxels of row (j, k) with a free one among their 26 neighbours."""
    b = 0
    for dj in (-1, 0, 1):
        for dk in (-1, 0, 1):
            b |= free.get((j + dj, k + dk), 0)
    return b | b << 1 | b >> 1


# --- the map --------------------------------------------------------------------------------------------


class Map3D(NamedTuple):
    box: Box
    occupied: Rows
    free: Rows
    points: list[Vec]


def build(scene: ResolvedScene, geo: Geometry, resolution: float = nav.RESOLUTION) -> tuple[Map3D, list[str]]:
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.usd.compose import FLAT_STEP

    # inside and outside, and where the space above the floor starts, from the 2D map
    g, warnings = nav.build(scene, nav.Robot(height=1e9), resolution)
    res = g.res
    room = scene.spec.room
    geom = RoomGeometry(room)
    high = [0.0, *([a.top for a in room.areas] if room.outdoor else [v.height for v in room.levels])]
    x0, y0, x1, y1 = g.bounds()
    ground = min(high) - FLAT_STEP * (len(room.areas) + 3)  # flat areas lie 1 mm apart
    top = max(high) + HEADROOM
    for part in geo.parts:  # not the tower next door
        ps = part.points()
        if (z := max(p[2] for p in ps)) > top and all(min(p[a] for p in ps) < hi and max(p[a] for p in ps) > lo
                                                      for a, lo, hi in ((0, x0, x1), (1, y0, y1))):
            top = z
    if top > (most := max(high) + MAX_HEIGHT):
        warnings.append(f"the map ends {MAX_HEIGHT:.0f} m above the floor, what is higher ({top:.0f} m) is not in it")
        top = most
    bx, by, bz = math.floor(x0 / res), math.floor(y0 / res), math.floor(ground / res)
    box = Box(res, bx, by, bz, math.ceil(x1 / res) - bx, math.ceil(y1 / res) - by, math.ceil(top / res) + 1 - bz)
    if max(abs(v) for v in (bx, by, bz, bx + box.nx, by + box.ny, bz + box.nz)) >= CENTER:
        raise ValueError(f"the scene is too large for an OctoMap of {res} m (at most {CENTER * res:.0f} m from the origin); "
                         "use a larger resolution")
    inside = [0] * box.ny
    seeds: Rows = {}
    for j in range(box.ny):
        for i in range(box.nx):
            p = ((bx + i + 0.5) * res, (by + j + 0.5) * res)
            c = g.cell(p)
            v = nav.UNKNOWN if c is None else g.cells[c[1]][c[0]]
            if v == nav.UNKNOWN:
                continue
            inside[j] |= 1 << i
            if v == nav.FREE:
                r = (j, math.floor((geom.ground_z(p) + nav.Robot().min_height) / res + 0.5) - bz)
                seeds[r] = seeds.get(r, 0) | 1 << i
    pts = voxelize(geo.parts, box)
    occ: Rows = {}
    for key in pts:
        jk, i = divmod(key, box.nx)
        k, j = divmod(jk, box.ny)
        occ[(j, k)] = occ.get((j, k), 0) | 1 << i
    free = _spaces(seeds, {(j, k): row & ~occ.get((j, k), 0) for j, row in enumerate(inside) if row for k in range(box.nz)},
                   math.ceil(nav.POCKET_M2 / res**2))
    seen = {(j, k): b for (j, k), row in occ.items() if (b := row & inside[j] & _touched(free, j, k))}
    out = []
    for key in sorted(pts):
        jk, i = divmod(key, box.nx)
        k, j = divmod(jk, box.ny)
        if seen.get((j, k), 0) >> i & 1:
            out.append(pts[key])
    return Map3D(box, seen, free, out), warnings


# --- files ----------------------------------------------------------------------------------------------


def pcd(points: list[Vec]) -> bytes:
    n = len(points)
    head = ("# .PCD v0.7 - Point Cloud Data file format\nVERSION 0.7\nFIELDS x y z\nSIZE 4 4 4\nTYPE F F F\nCOUNT 1 1 1\n"
            f"WIDTH {n}\nHEIGHT 1\nVIEWPOINT 0 0 0 1 0 0 0\nPOINTS {n}\nDATA binary\n")
    return head.encode() + struct.pack(f"<{3 * n}f", *(c for p in points for c in p))


def octree(m: Map3D) -> tuple[bytes, int]:
    """The body of a .bt file and its number of nodes. A node is two bytes, two bits per child (x + 2 y + 4 z):
    0 unknown, 1 free, 2 occupied, 3 has children; then the children that have some, in order. Eight equal leaves are
    one leaf of twice the size."""
    b = m.box
    # Rows per level, bit p = voxel base + p. Up to level `top` a row starts at a node; there it is at most two nodes,
    # on either side of the origin, which have no parent in common below the root
    top = 1
    while (1 << top) < max(1, -b.x0, b.x0 + b.nx):
        top += 1
    base = CENTER - (1 << top)
    shift = b.x0 + CENTER - base

    def lift(rows: Rows) -> Rows:
        return {(b.y0 + j + CENTER, b.z0 + k + CENTER): r << shift for (j, k), r in rows.items() if r}

    occ, free = lift(m.occupied), lift(m.free)
    levels = [(occ, free, {q: occ.get(q, 0) | free.get(q, 0) for q in occ.keys() | free.keys()})]
    for n in range(top):
        occ, free, some = levels[-1]
        mask = sum(1 << p for p in range(0, 2 << top, 2 << n))
        up: tuple[Rows, Rows, Rows] = ({}, {}, {})
        for y, z in {(y >> 1, z >> 1) for y, z in some}:
            four = [(2 * y + dy, 2 * z + dz) for dy in (0, 1) for dz in (0, 1)]
            for rows, dst in zip((occ, free), up, strict=False):
                r = -1
                for q in four:
                    r &= rows.get(q, 0)
                if r := r & r >> (1 << n) & mask:
                    dst[(y, z)] = r
            r = 0
            for q in four:
                r |= some.get(q, 0)
            up[2][(y, z)] = (r | r >> (1 << n)) & mask
        levels.append(up)
    above: list[set[Vec]] = [{((base >> top) + s, y, z) for (y, z), r in levels[top][2].items()
                              for s in (0, 1) if r >> (s << top) & 1}]
    while len(above) <= DEPTH - top:
        above.append({(x >> 1, y >> 1, z >> 1) for x, y, z in above[-1]})

    def state(n: int, x: int, y: int, z: int) -> int:
        if n > top:
            return 3 if (x, y, z) in above[n - top] else 0
        p = (x << n) - base
        if p < 0:
            return 0
        o, f, s = levels[n]
        return 0 if not s.get((y, z), 0) >> p & 1 else 2 if o.get((y, z), 0) >> p & 1 else 1 if f.get((y, z), 0) >> p & 1 else 3

    out = bytearray()
    count = 1

    todo = [(DEPTH, 0, 0, 0)]  # not a recursive closure: it would keep all the rows until the garbage collector runs
    while todo:
        n, x, y, z = todo.pop()
        kids = [(2 * x + (c & 1), 2 * y + (c >> 1 & 1), 2 * z + (c >> 2)) for c in range(8)]
        st = [state(n - 1, *q) for q in kids]
        count += sum(1 for s in st if s)
        out.extend(sum(s << 2 * c for c, s in enumerate(st)).to_bytes(2, "little"))
        todo.extend((n - 1, *q) for q, s in zip(reversed(kids), reversed(st), strict=True) if s == 3)
    return bytes(out), count


def bt(m: Map3D) -> bytes:
    body, n = octree(m)
    return ("# Octomap OcTree binary file\n# (feel free to add / change comments, but leave the first line as it is!)\n#\n"
            f"id OcTree\nsize {n}\nres {m.box.res:.10g}\ndata\n").encode() + body
