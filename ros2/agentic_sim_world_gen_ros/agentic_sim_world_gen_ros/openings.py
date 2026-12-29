"""The drawers and doors of `agentic-sim-world-gen moveit-scene`: how they open, where their handle is, and where a robot can stand to pull it
. Pure Python and numpy; everything is in the map frame."""

from __future__ import annotations

import itertools
import math
from typing import Any, NamedTuple

import numpy as np

from .arm_scene import Mesh, pose, turned

PLANE = 0.004  # [m] faces this close are one plane
STICKS_OUT = 0.008  # [m] over the front: from there on it is a handle
JOINED = 0.01  # [m] pieces this close are one handle: a bar and its posts
GRIP = (0.012, 0.07)  # [m] how far a handle has to stick out, and how thick it may be: the fingers open 0.08 m
TIPS = 0.012  # [m] from what is behind the handle to the point between the finger tips: the tips go on for 0.009 m
FINGERS = (0.06, 0.012)  # [m] to each side of that point the open fingers reach, the way they open and across
REACH = (0.3, 0.72)  # [m] from the shoulder to the wrist
WRIST = 0.21  # [m] from the wrist to the point between the finger tips
BEST_REACH = 0.55
AHEAD, ASIDE, TURNS = (0.5, 0.6, 0.7, 0.8), (0.0, 0.15, -0.15, 0.3, -0.3, 0.45, -0.45, 0.6, -0.6), (0.0, 30.0, -30.0, 60.0, -60.0)
FREE = 0.08  # [m] around the base
SHOULDER = 0.333  # [m] over the base of the arm


class Handle(NamedTuple):
    at: np.ndarray  # the point for the finger tips
    out: np.ndarray  # level, away from the furniture
    upright: bool  # the fingers open up and down, not to the sides


class Part(NamedTuple):
    object: str
    path: str
    name: str
    kind: str  # "slide" [m] or "turn" [deg]
    axis: np.ndarray
    at: np.ndarray  # a point on the axis
    opens: float
    mesh: Mesh  # shut
    carries: tuple[str, ...] = ()  # the paths of the parts on it (a lever on a door): their mesh is in its mesh too

    @property
    def unit(self) -> str:
        return "m" if self.kind == "slide" else "deg"


def about(axis: Any, angle: float) -> np.ndarray:
    x, y, z = axis
    k = np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]])
    return np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * k @ k


def opened(part: Part, amount: float) -> np.ndarray:
    """What moves the shut part to `amount` [m or deg]."""
    if part.kind == "slide":
        return pose(part.axis * amount)
    r = about(part.axis, math.radians(amount))
    return pose(part.at - r @ part.at, r)


def amount(part: Part, shut: np.ndarray, now: np.ndarray) -> float:
    """How far it is open [m or deg], from its pose when shut and now."""
    m = now @ np.linalg.inv(shut)
    if part.kind == "slide":
        return float((now[:3, 3] - shut[:3, 3]) @ part.axis)
    r = m[:3, :3]
    s = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]]) @ part.axis / 2
    return math.degrees(math.atan2(s, (np.trace(r) - 1) / 2))


def moved(mesh: Mesh, m: np.ndarray) -> Mesh:
    return Mesh(mesh.points @ m[:3, :3].T + m[:3, 3], mesh.triangles)


def wide(mesh: Mesh, by: float) -> Mesh:
    """The mesh with copies of it moved to each side by `by` [m]: what keeps clear of this does not brush against the mesh."""
    to = np.array([(0.0, 0.0), (by, 0.0), (-by, 0.0), (0.0, by), (0.0, -by)])
    n = len(mesh.points)
    return Mesh(np.concatenate([mesh.points + [x, y, 0.0] for x, y in to]), np.concatenate([mesh.triangles + k * n for k in range(len(to))]))


def _of(mesh: Mesh, triangles: np.ndarray) -> Mesh:
    used, new = np.unique(triangles, return_inverse=True)
    return Mesh(mesh.points[used], new.reshape(-1, 3))


def split(meshes: dict[str, Mesh], moving: list[dict[str, Any]]) -> tuple[dict[str, Mesh], list[Part]]:
    """The meshes without what moves, and the parts that do."""
    rest, parts, masks = dict(meshes), [], []
    gone = {k: np.zeros(len(m.triangles), bool) for k, m in meshes.items()}
    for j in moving:
        mesh, mine = meshes[j["object"]], np.zeros(len(gone[j["object"]]), bool)
        for a, b in j["triangles"]:
            mine[a:b] = True
        gone[j["object"]] |= mine
        masks.append(mine)
        parts.append(Part(j["object"], j["path"], j["name"], j["kind"], np.array(j["axis"], float), np.array(j["at"], float),
                          float(j["opens"]), _of(mesh, mesh.triangles[mine])))
    for k, g in gone.items():
        if g.any():
            rest[k] = _of(meshes[k], meshes[k].triangles[~g])
    for i, p in enumerate(parts):
        parts[i] = p._replace(carries=tuple(q.path for q, m in zip(parts, masks) if q.object == p.object and m.sum() < masks[i].sum()
                                            and not (m & ~masks[i]).any()))
    return {k: m for k, m in rest.items() if len(m.triangles)}, parts


def front(part: Part) -> np.ndarray | None:
    """The level direction in which the part starts to move. None if it goes up or down (a flap, a lift)."""
    d = part.axis
    if part.kind == "turn":
        if abs(part.axis[2]) < 0.95:
            return None
        lo, hi = part.mesh.points.min(axis=0), part.mesh.points.max(axis=0)
        d = np.cross(part.axis, (lo + hi) / 2 - part.at)
    d = np.array([d[0], d[1], 0.0]) if np.linalg.norm(d[:2]) > 0.95 * np.linalg.norm(d) else None
    if d is None or not np.linalg.norm(d):
        return None
    d /= np.linalg.norm(d)
    if part.kind == "turn":  # the hinge is behind or before the panel: take the way the panel looks
        t = part.mesh.points[part.mesh.triangles]
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        n *= np.sign(n @ d)[:, None]
        n = n[n @ d > 0.9 * np.linalg.norm(n, axis=1)].sum(axis=0) * (1, 1, 0)
        if np.linalg.norm(n) < 1e-9:
            return None
        d = n / np.linalg.norm(n)
    return d


def _pieces(mesh: Mesh, keep: np.ndarray) -> list[np.ndarray]:
    """The points of the triangles `keep`, a list for each piece that hangs together or nearly does."""
    t = mesh.triangles[keep]
    _, same = np.unique(np.round(mesh.points, 4), axis=0, return_inverse=True)
    root = list(range(len(mesh.points)))

    def find(i: int) -> int:
        while root[i] != i:
            root[i] = i = root[root[i]]
        return i

    for a, b, c in same.reshape(-1)[t]:
        root[find(a)] = root[find(c)] = find(b)
    top = np.array([find(i) for i in same.reshape(-1)[t[:, 0]]])
    out = [mesh.points[np.unique(t[top == k])] for k in np.unique(top)]
    joined = True
    while joined:
        joined = False
        for a, b in itertools.combinations(range(len(out)), 2):
            gap = np.maximum(out[a].min(axis=0) - out[b].max(axis=0), out[b].min(axis=0) - out[a].max(axis=0))
            if gap.max() <= JOINED:
                out[a] = np.concatenate([out[a], out.pop(b)])
                joined = True
                break
    return out


def handle(part: Part) -> Handle | None:
    """What sticks out of the front and fits between the fingers: of several the one nearest to the middle of a drawer, or farthest from
    the hinge of a door."""
    d = front(part)
    if d is None:
        return None
    m = part.mesh
    side = np.array([-d[1], d[0], 0.0])
    t = m.points[m.triangles]
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = np.linalg.norm(n, axis=1)
    flat = np.abs(n @ d) > 0.95 * area
    flat &= area > 1e-12
    if not flat.any():
        return None
    level = np.round((t[flat] @ d).mean(axis=1) / PLANE).astype(int)
    planes = np.unique(level)
    sizes = np.array([area[flat][level == p].sum() for p in planes])
    face = float((t[flat] @ d).mean(axis=1)[level == planes[sizes > sizes.max() / 2].max()].max())
    keep = (t @ d).max(axis=1) > face + STICKS_OUT
    if not keep.any():
        return None
    middle = (m.points.min(axis=0) + m.points.max(axis=0)) / 2
    best = None
    for p in _pieces(m, keep):
        behind = t[~(keep & ((t >= p.min(axis=0)) & (t <= p.max(axis=0))).all(axis=(1, 2)))]  # all but this piece
        p = p[p @ d > face + STICKS_OUT]
        a = np.stack([p @ d, p @ side, p[:, 2]], axis=1)
        lo, hi = a.min(axis=0), a.max(axis=0)
        wide, high = hi[1] - lo[1], hi[2] - lo[2]
        if hi[0] - face < GRIP[0] or min(wide, high) > GRIP[1]:
            continue
        # a knob as well from above and below: both fingers then hang alike and share the force
        upright = high <= GRIP[1] and high <= 1.5 * wide
        reach = np.array(FINGERS[::-1] if upright else FINGERS)
        mid = (lo[1:] + hi[1:]) / 2
        by = np.stack([behind @ side, behind[:, :, 2]], axis=2)
        near = ((by.min(axis=1) < mid + reach) & (by.max(axis=1) > mid - reach)).all(axis=1)
        deep = max(face, (behind[near] @ d).max() if near.any() else face) + TIPS  # a frame may stand before the panel
        if deep > hi[0] - 0.004:
            continue
        deep = max(deep, hi[0] - 0.04)
        at = deep * d + (lo[1] + hi[1]) / 2 * side + np.array([0.0, 0.0, (lo[2] + hi[2]) / 2])
        off = -float(np.linalg.norm((at - part.at)[:2])) if part.kind == "turn" else float(np.linalg.norm((at - middle) @ np.stack([side, (0, 0, 1)], axis=1)))
        if best is None or off < best[0]:
            best = (off, Handle(at, d, bool(upright)))
    return best and best[1]


def hand(h: Handle, flip: bool = False) -> np.ndarray:
    """How the hand takes it: z the way it points, y the way the fingers open. flip: turned half around its z."""
    z = -h.out
    y = np.array([0.0, 0.0, 1.0]) if h.upright else np.array([-z[1], z[0], 0.0])
    y = -y if flip else y
    return np.column_stack([np.cross(y, z), y, z])


def way(part: Part, h: Handle, grip: np.ndarray, to: float) -> list[np.ndarray]:
    """The poses of the hand from the shut part to `to`, without the first: it turns with a door."""
    n = max(1, math.ceil(to / (0.05 if part.kind == "slide" else 3.0) - 1e-9))
    return [opened(part, to * k / n) @ pose(h.at, grip) for k in range(1, n + 1)]


def hits(mesh: Mesh, at: tuple[float, float, float], half: tuple[float, float], z: tuple[float, float]) -> bool:
    """Is a triangle of the mesh in the upright box at x, y, yaw, `half` long and wide, between the heights z?"""
    x, y, yaw = at
    t = mesh.points[mesh.triangles]
    t = t[(t[:, :, 2].min(axis=1) < z[1]) & (t[:, :, 2].max(axis=1) > z[0])]
    p = (t[:, :, :2] - (x, y)) @ turned(yaw)[:2, :2]
    h = np.array(half)
    apart = ((p.min(axis=1) > h) | (p.max(axis=1) < -h)).any(axis=1)
    for a, b in ((0, 1), (1, 2), (2, 0)):
        e = p[:, b] - p[:, a]
        n = np.stack([-e[:, 1], e[:, 0]], axis=1)
        s = np.einsum("tkc,tc->tk", p, n)
        r = np.abs(n) @ h
        apart |= (s.min(axis=1) > r) | (s.max(axis=1) < -r)
    return bool((~apart).any())


def swept(part: Part, to: float) -> list[Mesh]:
    """The part on its way from shut to `to`."""
    return [moved(part.mesh, opened(part, v)) for v in np.linspace(0.0, to, 7)]


def stands(h: Handle, poses: list[np.ndarray], solid: list[Mesh], footprint: list[list[float]], mount: np.ndarray, top: float,
           free: float = FREE) -> list[tuple[float, float, float]]:
    """Where the base can stand (x, y, yaw) before h so that it touches nothing solid and the wrist is within reach for all the poses of
    the hand. The best first. top: height of the base; free: the room around it [m]."""
    f = np.array(footprint)
    half = tuple(float(v) + free for v in np.abs(f).max(axis=0))
    side = np.array([-h.out[1], h.out[0], 0.0])
    wrists = np.array([p[:3, 3] - WRIST * p[:3, 2] for p in poses])
    out = []
    for ahead, aside, turn in itertools.product(AHEAD, ASIDE, TURNS):
        arm = h.at + ahead * h.out + aside * side
        yaw = math.atan2(-h.out[1], -h.out[0]) + math.radians(turn)
        base = arm[:2] - turned(yaw)[:2, :2] @ mount[:2, 3]
        far = np.linalg.norm(wrists - (arm[0], arm[1], mount[2, 3] + SHOULDER), axis=1)
        if far.min() < REACH[0] or far.max() > REACH[1]:
            continue
        at = (float(base[0]), float(base[1]), math.remainder(yaw, 2 * math.pi))
        if any(hits(m, at, half, (0.03, top + 0.03)) for m in solid):
            continue
        out.append((float(np.abs(far - BEST_REACH).max()) + abs(aside) / 5 + abs(turn) / 300, at))
    return [at for _, at in sorted(out)]
