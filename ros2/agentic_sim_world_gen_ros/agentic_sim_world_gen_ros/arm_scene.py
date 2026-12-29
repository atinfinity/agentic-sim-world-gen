"""Where an arm can take or put something, from the file of `agentic-sim-world-gen moveit-scene`. Pure Python and numpy.

A pose is a 4x4 matrix [m]. The furniture is the triangle meshes of the file, in the map frame."""

from __future__ import annotations

import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

STEP = 0.02  # [m] between the columns that look for a surface
HAND = 0.11  # [m] to each side: the hand is 0.2 m wide
LEVEL = (0.5, 1.1)  # [m] heights of a surface that the arm on the base can work at
BEST = 0.8  # [m] of them the one next to this


class Mesh(NamedTuple):
    points: np.ndarray  # (n, 3)
    triangles: np.ndarray  # (m, 3)


class Spot(NamedTuple):
    x: float
    y: float
    z: float  # of the surface
    yaw: float  # [rad] into the furniture: the robot looks this way


def read(path: str | Path) -> dict[str, Mesh]:
    """The meshes of a .scene file by their ids. Each object has one mesh and no offset, as moveit-scene writes them."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    out: dict[str, Mesh] = {}
    i = 1
    while i < len(lines):
        if not lines[i].startswith("* "):
            i += 1
            continue
        n, m = map(int, lines[i + 5].split())
        a, b = i + 6, i + 6 + n
        out[lines[i][2:]] = Mesh(np.array([ln.split() for ln in lines[a:b]], dtype=float).reshape(-1, 3),
                                 np.array([ln.split() for ln in lines[b:b + m]], dtype=int).reshape(-1, 3))
        i = b + m
    return out


def heights(mesh: Mesh, at: np.ndarray) -> list[np.ndarray]:
    """For each (x, y) of `at` the heights at which a vertical line meets the mesh, sorted."""
    a, b, c = (mesh.points[mesh.triangles[:, k]] for k in range(3))
    d = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    ok = np.abs(d) > 1e-12  # not the upright ones
    a, b, c, d = a[ok], b[ok], c[ok], d[ok]
    out = []
    for x, y in at:
        u = ((b[:, 1] - c[:, 1]) * (x - c[:, 0]) + (c[:, 0] - b[:, 0]) * (y - c[:, 1])) / d
        v = ((c[:, 1] - a[:, 1]) * (x - c[:, 0]) + (a[:, 0] - c[:, 0]) * (y - c[:, 1])) / d
        hit = (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9)
        out.append(np.sort((u * a[:, 2] + v * b[:, 2] + (1 - u - v) * c[:, 2])[hit]))
    return out


def surfaces(z: np.ndarray, room: float, level: tuple[float, float] = LEVEL) -> list[float]:
    """The heights of `level` in a column with `room` free above them."""
    top = np.append(z[1:], np.inf)
    return [float(h) for h, t in zip(z, top) if t - h >= room and level[0] <= h <= level[1]]


def _blocked(across: Mesh, ahead: Mesh, level: float, room: float, reach: np.ndarray, off: float, wide: float, flat: bool) -> bool:
    """Is a mesh in the way of the hand, `wide` to each side of `off`, from the robot to the end of `reach`? `across` and `ahead`
    have "sideways" and "ahead" as their height. flat: see what is only 5 mm high too (a keyboard)."""
    h = level + np.append(np.linspace(0.02, room - 0.02, 5), [0.005] if flat else [])
    sideways = np.array([(r + STEP / 2, v) for r in reach for v in h])
    forward = np.array([(off + k, v) for k in (-wide, -wide / 2, 0.0, wide / 2, wide) for v in h])
    return (any(np.any(np.abs(c - off) <= wide) for c in heights(across, sideways))
            or any(np.any((c > 0) & (c <= reach[-1])) for c in heights(ahead, forward)))


def spot(mesh: Mesh, x: float, y: float, yaw: float, room: float, inset: float, spread: float = 0.0, others: Any = (),
         level: tuple[float, float] = LEVEL) -> Spot | None:
    """A place on the furniture in front of a robot at x, y that looks at it: `inset` behind the front edge, with `room` above and
    HAND + spread free to each side, as near as possible to straight ahead. None if there is none. Neither the furniture itself
    (a door, a divider) nor the `others` (what stands on it or before it) may be in the way of the hand. level: heights to look at."""
    return next(spots(mesh, x, y, yaw, room, inset, spread, others, level), None)


def row(places: Iterator[Spot], n: int, pitch: float) -> list[Spot]:
    """The first n of the places that are `pitch` [m] or more apart sideways (the hand comes from the front), or from one end if more
    fit that way. Fewer if there are no more."""
    def side(p: Spot) -> float:
        return p.y * math.cos(p.yaw) - p.x * math.sin(p.yaw)

    first = list(places)
    best: list[Spot] = []
    for order in (first, sorted(first, key=side)):
        out: list[Spot] = []
        for p in order:
            if len(out) < n and all(abs(side(p) - side(q)) > pitch - 1e-6 for q in out):
                out.append(p)
        best = max(best, out, key=len)
    return best


def spots(mesh: Mesh, x: float, y: float, yaw: float, room: float, inset: float, spread: float = 0.0, others: Any = (),
          level: tuple[float, float] = LEVEL, span: float = 0.5) -> Iterator[Spot]:
    """All places of spot(), 5 cm apart and up to span [m] to each side, the one nearest to straight ahead first."""
    wide = HAND + spread
    f, s = np.array([math.cos(yaw), math.sin(yaw)]), np.array([-math.sin(yaw), math.cos(yaw)])
    reach = np.arange(0.0, 2.0, STEP)
    # the same meshes with "sideways" and "ahead" as their height: the upright lines see neither a divider nor a door
    across, ahead = [], []
    for m in (mesh, *others):
        q = m.points[:, :2] - (x, y)
        a, b, z = q @ f, q @ s, m.points[:, 2]
        if a.max() > 0 and a.min() < 2 and b.max() > -span - 0.5 and b.min() < span + 0.5:
            across.append(Mesh(np.column_stack([a, z, b]), m.triangles))
            ahead.append(Mesh(np.column_stack([b, z, a]), m.triangles))
    for off in sorted(np.arange(-span, span + 1e-9, 0.05), key=abs):
        # three columns per distance: the middle and the two sides of the hand
        side = [heights(mesh, np.array([x, y]) + np.outer(reach, f) + (off + k) * s) for k in (-wide, 0.0, wide)]
        found: list[tuple[float, dict[int, float]]] = []  # a height, and where it (within 1 cm) is free: distance -> height there
        for i in range(len(reach)):
            for h in surfaces(side[1][i], room, level):
                if all(any(abs(h - g) < 0.01 for g in surfaces(side[k][i], room, level)) for k in (0, 2)):
                    near, at = min(found, key=lambda f: abs(f[0] - h), default=(math.inf, {}))
                    if abs(near - h) >= 0.01:
                        found.append((h, at := {}))
                    at.setdefault(i, h)
        deep = []
        for _, at in found:
            edge = min(at)
            need = range(edge, edge + math.ceil((inset + 0.06) / STEP) + 1)
            if not set(need) <= set(at):  # it does not go on behind the object
                continue
            top = max(at[i] for i in need)  # a rounded edge is lower
            if not any(_blocked(a, b, top, room, reach[list(need)], off, wide, flat=k > 0)
                       for k, (a, b) in enumerate(zip(across, ahead))):
                deep.append((abs(top - BEST), top, reach[edge]))
        if deep:
            _, top, edge = min(deep)
            p = np.array([x, y]) + (edge + inset) * f + off * s
            yield Spot(float(p[0]), float(p[1]), top, yaw)


def pose(xyz: Any, rotation: Any = None) -> np.ndarray:
    m = np.eye(4)
    m[:3, 3] = xyz
    if rotation is not None:
        m[:3, :3] = rotation
    return m


def turned(yaw: float) -> np.ndarray:
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def from_quaternion(x: float, y: float, z: float, w: float) -> np.ndarray:
    n = math.sqrt(x * x + y * y + z * z + w * w)
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                     [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                     [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


def to_quaternion(r: np.ndarray) -> tuple[float, float, float, float]:
    """x, y, z, w. By the largest component, so that it holds for half turns too."""
    t = np.array([1 + r[0, 0] - r[1, 1] - r[2, 2], 1 - r[0, 0] + r[1, 1] - r[2, 2], 1 - r[0, 0] - r[1, 1] + r[2, 2], 1 + np.trace(r[:3, :3])])
    k = int(np.argmax(t))
    q = [[t[0], r[0, 1] + r[1, 0], r[0, 2] + r[2, 0], r[2, 1] - r[1, 2]],
         [r[0, 1] + r[1, 0], t[1], r[1, 2] + r[2, 1], r[0, 2] - r[2, 0]],
         [r[0, 2] + r[2, 0], r[1, 2] + r[2, 1], t[2], r[1, 0] - r[0, 1]],
         [r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1], t[3]]][k]
    x, y, z, w = (float(v) / (2 * math.sqrt(float(t[k]))) for v in q)
    return x, y, z, w


def level_hand(yaw: float, flip: bool = False) -> np.ndarray:
    """The hand level, its fingers pointing along yaw and opening sideways. Its z is the way it points, y the way the
    fingers open. flip: turned half around its z, which is as good for two equal fingers."""
    z = np.array([math.cos(yaw), math.sin(yaw), 0.0])
    y = np.array([math.sin(yaw), -math.cos(yaw), 0.0]) * (-1 if flip else 1)
    return np.column_stack([np.cross(y, z), y, z])


def tilt_deg(r: np.ndarray) -> float:
    """Between the object's z and up."""
    return math.degrees(math.acos(max(-1.0, min(1.0, float(r[2, 2])))))
