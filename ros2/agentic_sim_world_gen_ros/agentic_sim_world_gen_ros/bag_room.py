"""A room from a rosbag2 alone: walls and boxes of furniture from /scan, the depth pictures and tf.

Nothing else is read: not the scene the bag was recorded in, and not /ground_truth/odom. What the bag needs: tf from
`map` (slam_toolbox's or AMCL's; `odom` when there is no map frame) to the sensors, a LaserScan, and for the sizes and
the pictures of the furniture an RGB-D camera (32FC1 in m or 16UC1 in mm) that is registered to the color picture.

The room is taken as a rectangle, the furniture as upright boxes on its floor. load() needs rosbag2_py; the rest is numpy.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .outputs import OutputsError

CELL = 0.05  # [m] grid of the furniture
FLOOR_Z = 0.06  # [m] depth points below are floor (and the noise on it)
TOP_Z = 2.2  # [m] above: lamps, the ceiling
KEY_XY, KEY_YAW = 0.15, math.radians(8)  # a depth picture is used after the robot moved or turned this far
MAX_DEPTH = 6.0  # [m]
WALL_NEAR = 0.07  # [m] points this near a wall are the wall
WALL_SHARE = 0.35  # a wall is seen along at least this share of the room's side
JOIN = 0.10  # [m] parts nearer than this are one piece of furniture
MIN_SIDE = 0.15  # [m] smaller things are left out
BEHIND = 0.75  # [m] furniture whose back was not seen reaches a wall at most this far behind it
STOP_S = 1.0  # [s] the robot stood this long: a stop of the route


@dataclass
class Track:
    """One tf link over time."""
    parent: str
    t: list[float] = field(default_factory=list)
    xyz: list[tuple[float, float, float]] = field(default_factory=list)
    q: list[tuple[float, float, float, float]] = field(default_factory=list)  # x, y, z, w


@dataclass
class Bag:
    tf: dict[str, Track]  # child frame -> link
    static: set[str]
    scans: list[tuple[float, str, float, float, float, float, np.ndarray]]  # t, frame, angle0, step, rmin, rmax, ranges
    pictures: list[tuple[float, np.ndarray]] = field(default_factory=list)  # t, rgb
    depth: list[tuple[float, str, np.ndarray]] = field(default_factory=list)  # t, optical frame, m
    k: tuple[float, float, float, float] | None = None  # fx, fy, cx, cy
    base: str = "base_link"
    step: int = 1  # the depth pictures hold every step-th pixel


# --- reading --------------------------------------------------------------------------------------------


def _stamp(m: Any) -> float:
    return m.header.stamp.sec + m.header.stamp.nanosec * 1e-9


def picture(m: Any) -> np.ndarray:
    """A sensor_msgs/Image as an array: rgb uint8, or depth in m (nothing there: inf)."""
    kinds = {"rgb8": (np.uint8, 3), "bgr8": (np.uint8, 3), "rgba8": (np.uint8, 4), "bgra8": (np.uint8, 4),
             "32FC1": (np.float32, 1), "16UC1": (np.uint16, 1)}
    if m.encoding not in kinds:
        raise OutputsError(f"pictures in {m.encoding} are not supported (use {', '.join(kinds)})")
    typ, n = kinds[m.encoding]
    dt = np.dtype(typ).newbyteorder(">" if m.is_bigendian else "<")
    a = np.frombuffer(bytes(m.data), np.uint8).reshape(m.height, m.step)[:, :m.width * n * dt.itemsize]
    a = np.ascontiguousarray(a).view(dt).reshape(m.height, m.width, n)
    if n == 1:
        d = a[..., 0].astype(np.float32) * (0.001 if m.encoding == "16UC1" else 1.0)
        return np.where(np.isfinite(d) & (d > 0), d, np.inf)
    return a[..., 2::-1].copy() if m.encoding.startswith("bgr") else a[..., :3].copy()


def camera_topics(types: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    """(depth, color, camera info of the depth) of a bag, none or one of each. Depth that was laid onto the color picture
    goes first (RealSense records both), as the color picture is cut out with the depth's camera."""
    images = sorted((n for n, t in types.items() if t == "sensor_msgs/msg/Image"), key=len)
    depth = sorted((n for n in images if "depth" in n), key=lambda n: not ("aligned" in n or "registered" in n))[:1]
    infos = sorted((n for n, t in types.items() if t == "sensor_msgs/msg/CameraInfo"), key=len)
    beside = depth[0].rsplit("/", 1)[0] if depth else ""
    infos.sort(key=lambda n: (n.rsplit("/", 1)[0] != beside, "depth" not in n))
    return depth, [n for n in images if "depth" not in n][:1], infos[:1]


def load(path: str | Path, pictures: bool = True) -> Bag:
    """Read the bag (any storage rosbag2 knows, not compressed). Topics are found by their type."""
    try:
        import rosbag2_py
        from rclpy.serialization import deserialize_message
        from rosidl_runtime_py.utilities import get_message
    except ImportError as e:
        raise OutputsError(f"rosbag2_py is not available ({e}): source /opt/ros/<distro>/setup.bash") from None
    path = Path(path)
    if not (path / "metadata.yaml").is_file():
        raise OutputsError(f"{path} is not a closed rosbag2 folder (no metadata.yaml)")
    r = rosbag2_py.SequentialReader()
    try:
        r.open(rosbag2_py.StorageOptions(uri=str(path), storage_id=""), rosbag2_py.ConverterOptions("", "cdr"))
    except RuntimeError as e:
        raise OutputsError(f"rosbag2 cannot open {path} (a compressed bag must be converted first): {e}") from None
    types = {t.name: t.type for t in r.get_all_topics_and_types()}

    scan = sorted((n for n, t in types.items() if t == "sensor_msgs/msg/LaserScan"), key=len)
    depth, rgb, info = camera_topics(types) if pictures else ([], [], [])
    if not scan or "/tf" not in types:
        raise OutputsError(f"{path} has no {'LaserScan' if not scan else '/tf'}; it has: {', '.join(sorted(types))}")
    want = ["/tf", "/tf_static", scan[0], *depth, *rgb, *(info if depth else [])]
    r.set_filter(rosbag2_py.StorageFilter(topics=[t for t in want if t in types]))
    cls = {t: get_message(types[t]) for t in want if t in types}
    out = Bag({}, set(), [], step=4)
    last_picture = -math.inf
    while r.has_next():
        topic, raw, _ = r.read_next()
        m = deserialize_message(raw, cls[topic])
        if topic in ("/tf", "/tf_static"):
            for x in m.transforms:
                k = out.tf.setdefault(x.child_frame_id.lstrip("/"), Track(x.header.frame_id.lstrip("/")))
                v, q = x.transform.translation, x.transform.rotation
                t = _stamp(x)
                if topic == "/tf_static":
                    out.static.add(x.child_frame_id.lstrip("/"))
                if not k.t or t > k.t[-1]:
                    k.t.append(t)
                    k.xyz.append((v.x, v.y, v.z))
                    k.q.append((q.x, q.y, q.z, q.w))
        elif topic == scan[0]:
            out.scans.append((_stamp(m), m.header.frame_id.lstrip("/"), m.angle_min, m.angle_increment, m.range_min, m.range_max,
                              np.asarray(m.ranges, np.float32)))
        elif topic in depth:
            if not out.depth or _stamp(m) - out.depth[-1][0] > 0.19:
                out.depth.append((_stamp(m), m.header.frame_id.lstrip("/"), picture(m)[::out.step, ::out.step].copy()))
        elif topic in rgb:
            if _stamp(m) - last_picture > 0.99:
                last_picture = _stamp(m)
                out.pictures.append((last_picture, picture(m)))
        elif out.k is None:
            out.k = (m.k[0], m.k[4], m.k[2], m.k[5])
    if not out.scans:
        raise OutputsError(f"{path}: nothing was recorded on {scan[0]}")
    out.base = next((b for b in ("base_footprint", "base_link") if b in out.tf), out.scans[0][1])
    return out


def _rot(q: Any) -> np.ndarray:
    x, y, z, w = np.asarray(q, float) / np.linalg.norm(q)
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def pose(bag: Bag, frame: str, t: float) -> np.ndarray | None:
    """4x4 of `frame` in the map (else in the top frame of its tf tree) at time t. None when tf does not reach t."""
    m, seen = np.eye(4), set()
    while frame in bag.tf and frame not in seen:
        seen.add(frame)
        k = bag.tf[frame]
        if frame in bag.static or len(k.t) == 1:
            p, q = np.array(k.xyz[-1]), np.array(k.q[-1])
        else:
            i = int(np.searchsorted(k.t, t))
            if i == 0 and t < k.t[0] - 1e-6 or i == len(k.t) and t > k.t[-1] + 0.05:
                return None
            i = min(max(i, 1), len(k.t) - 1)
            f = min(max((t - k.t[i - 1]) / (k.t[i] - k.t[i - 1]), 0.0), 1.0)
            p = (1 - f) * np.array(k.xyz[i - 1]) + f * np.array(k.xyz[i])
            a, b = np.array(k.q[i - 1]), np.array(k.q[i])
            q = (1 - f) * a + f * (b if a @ b >= 0 else -b)
        step = np.eye(4)
        step[:3, :3], step[:3, 3] = _rot(q), p
        m, frame = step @ m, k.parent
    return m


def _root(bag: Bag, frame: str) -> str:
    seen = set()
    while frame in bag.tf and frame not in seen:
        seen.add(frame)
        frame = bag.tf[frame].parent
    return frame


def check_frames(bag: Bag) -> None:
    """The sensors must hang on the same tf tree as the robot: a frame tf does not know would count as the map's origin."""
    top = _root(bag, bag.base)
    for what, frame in {("the scans", bag.scans[0][1])} | {("the depth pictures", f) for _, f, _ in bag.depth[:1]}:
        if frame not in bag.tf or _root(bag, frame) != top:
            raise OutputsError(f"tf does not connect {frame!r}, the frame of {what}, with {bag.base!r}: "
                               "was /tf_static recorded?")


def path(bag: Bag) -> np.ndarray:
    """(n, 4): t, x, y, yaw of the robot at each scan."""
    rows = []
    for t, *_ in bag.scans:
        if (m := pose(bag, bag.base, t)) is not None:
            rows.append((t, m[0, 3], m[1, 3], math.atan2(m[1, 0], m[0, 0])))
    if len(rows) < 2:
        raise OutputsError("tf does not say where the robot was at the times of the scans")
    return np.array(rows)


def scan_points(bag: Bag) -> tuple[np.ndarray, np.ndarray]:
    """((n, 2) where each ray that hit ended, (n, 2) where it began), in the map."""
    ends, starts = [], []
    for t, frame, a0, da, lo, hi, r in bag.scans:
        if (m := pose(bag, frame, t)) is None:
            continue
        ok = np.isfinite(r) & (r > lo) & (r < hi)
        a = a0 + da * np.nonzero(ok)[0]
        p = np.stack([r[ok] * np.cos(a), r[ok] * np.sin(a)], 1) @ m[:2, :2].T + m[:2, 3]
        ends.append(p)
        starts.append(np.broadcast_to(m[:2, 3], p.shape))
    if not ends or not sum(map(len, ends)):
        raise OutputsError("no scan hit anything at a time tf knows")
    return np.concatenate(ends), np.concatenate(starts)


def depth_points(bag: Bag) -> np.ndarray:
    """(n, 4): x, y, z in the map and the number of the picture, of the pictures taken after the robot moved on."""
    out, last = [np.empty((0, 4))], None
    if bag.k is None:
        return out[0]
    fx, fy, cx, cy = bag.k
    for i, (t, frame, d) in enumerate(bag.depth):
        if (m := pose(bag, frame, t)) is None:
            continue
        here = (m[0, 3], m[1, 3], math.atan2(m[1, 2], m[0, 2]))
        if last and math.dist(here[:2], last[:2]) < KEY_XY and abs(_wrap(here[2] - last[2])) < KEY_YAW:
            continue
        last = here
        v, u = np.mgrid[0:d.shape[0], 0:d.shape[1]] * bag.step
        ok = d < MAX_DEPTH
        z = d[ok]
        p = np.stack([(u[ok] + 0.5 - cx) / fx * z, (v[ok] + 0.5 - cy) / fy * z, z], 1) @ m[:3, :3].T + m[:3, 3]
        out.append(np.column_stack([p, np.full(len(p), i)]))
    return np.concatenate(out)


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


# --- better poses ---------------------------------------------------------------------------------------


FITS = 0.6  # of the points of a scan must lie on the map. Fewer: a wrong place, and its points would become walls


def _surface(r: np.ndarray, a: np.ndarray, step: float) -> tuple[np.ndarray, np.ndarray]:
    """Points of a scan (ranges, angles; only hits; the angle between two rays) that lie on a surface, and its normals."""
    p = np.stack([r * np.cos(a), r * np.sin(a)], 1)
    if len(p) < 5:
        return p[:0], p[:0]
    d = np.roll(p, -2, axis=0) - np.roll(p, 2, axis=0)
    n = np.hypot(*d.T)
    ok = (n > 1e-6) & (n < np.maximum(0.4, 12 * abs(step) * r)) & (np.hypot(*(np.roll(p, -2, axis=0) + np.roll(p, 2, axis=0) - 2 * p).T) < 0.3 * n)  # not a corner
    return p[ok], np.stack([-d[ok, 1], d[ok, 0]], 1) / n[ok, None]


def _fit(p: np.ndarray, n: np.ndarray, at: np.ndarray, mp: np.ndarray, mn: np.ndarray) -> tuple[np.ndarray, int] | None:
    """The pose (x, y, yaw) near `at` that puts the points on the surfaces of the map (point-to-line ICP), and how many
    points are then on one. None: it does not fit, or the surfaces leave a direction open (a corridor)."""
    x = at.copy()
    for reach in (0.5, 0.3, 0.2, 0.1, 0.1, 0.1, 0.1):
        r = turn(x[2])
        q, m = p @ r.T, n @ r.T
        d2 = ((q[:, None] + x[:2] - mp[None]) ** 2).sum(2)
        j = d2.argmin(1)
        off = np.abs(((q + x[:2] - mp[j]) * mn[j]).sum(1))  # far away the points of a wall are far apart, but on its line
        ok = (d2[np.arange(len(q)), j] < max(reach, 0.3) ** 2) & (off < reach) & (np.abs((m * mn[j]).sum(1)) > 0.8)
        if ok.sum() < max(20, FITS * len(p)):
            return None
        k, q = mn[j[ok]], q[ok]
        a = np.column_stack([k, k[:, 1] * q[:, 0] - k[:, 0] * q[:, 1]])
        h = a.T @ a
        if np.linalg.eigvalsh(h[:2, :2])[0] < 0.03 * ok.sum():
            return None
        x -= np.linalg.solve(h, a.T @ ((q + x[:2] - mp[j[ok]]) * k).sum(1))
    return x, int(ok.sum())


def align(bag: Bag) -> Bag:
    """The bag with a better map->odom: each scan is laid onto the ones before it. What tf says at the time of a scan is
    the guess of that moment. SLAM corrects it seconds later, and until then the drift of the odometry smears the walls.
    Scans that do not fit are left out, with the pictures taken meanwhile: where the robot was is not known. Where more
    than one in five do not fit, the bag comes back as it is, with a warning."""
    check_frames(bag)
    chain = [bag.base]
    while chain[-1] in bag.tf and bag.tf[chain[-1]].parent not in chain:
        chain.append(bag.tf[chain[-1]].parent)
    moving = [f for f in chain[:-1] if f not in bag.static and np.ptp(np.column_stack([bag.tf[f].xyz, bag.tf[f].q]), axis=0).max() > 1e-6]
    link = moving[-1] if len(moving) > 1 else chain[-1]  # map->odom; without a map frame a new one over odom
    top = bag.tf[link].parent if link in bag.tf else "aligned"
    t0 = next((t for t, *_ in bag.scans if pose(bag, bag.scans[0][1], t) is not None), None)
    if t0 is None:
        raise OutputsError("tf does not say where the scanner was at the times of the scans")
    first = pose(Bag({link: bag.tf[link]}, set(), []), link, t0) if link in bag.tf else np.eye(4)
    tf = {k: v for k, v in bag.tf.items() if k != link}
    raw = Bag(tf, bag.static, bag.scans)
    at = np.array([[*m[:2, 3], *m[:2, 0]] for t, frame, *_ in bag.scans if (m := pose(raw, frame, t)) is not None])
    if len(at) < 2 or np.ptp(at, axis=0).max() < 0.05:
        raise OutputsError(f"the robot never moves in tf: is the odometry (odom -> {bag.base}) on /tf?")
    now = np.eye(4) if first is None else first
    fix, tried = Track(top), 0
    lost: list[float] = []  # the times of the scans that do not fit
    mp, mn = np.empty((0, 2)), np.empty((0, 2))
    last: tuple[float, float, float] | None = None
    known = False  # whether the last scan that was tried fits

    def keep(t: float) -> None:
        yaw = math.atan2(now[1, 0], now[0, 0])
        fix.t.append(t)
        fix.xyz.append((float(now[0, 3]), float(now[1, 3]), float(now[2, 3])))
        fix.q.append((0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2)))

    for t, frame, a0, da, lo, hi, r in bag.scans:
        if (m := pose(raw, frame, t)) is None:
            continue
        here = (m[0, 3], m[1, 3], math.atan2(m[1, 0], m[0, 0]))
        if last and math.dist(here[:2], last[:2]) < 0.04 and abs(_wrap(here[2] - last[2])) < math.radians(2):
            if known:
                keep(t)
            continue
        last, fits, known = here, [], False
        k = max(1, int(math.radians(1.01) / abs(da))) if da else 1  # rays closer than 1 deg: noise would turn the normals
        i = np.nonzero(np.isfinite(r) & (r > lo) & (r < hi))[0]
        i = i[np.unique(i // k, return_index=True)[1]]  # the first hit of every k rays: some of them hit nothing
        p, n = _surface(r[i], a0 + da * i, da * k)
        if len(p) < 40:  # nearly nothing seen
            lost.append(t)
            continue
        p, n = p @ m[:2, :2].T, n @ m[:2, :2].T  # level, also from a scanner that is mounted upside down
        if len(mp):
            few = slice(None, None, max(1, len(p) // 240))
            # from the last scan on, or where tf has it now: the odometry may have jumped, and SLAM noticed
            said = pose(Bag({link: bag.tf[link]}, set(), []), link, t) if link in bag.tf else None
            for c in (now, said):
                if c is not None:
                    at = np.array([*(c @ m)[:2, 3], math.atan2(c[1, 0], c[0, 0])])
                    if fit := _fit(p[few], n[few], at, mp, mn):
                        fits.append((fit[1], -len(fits), c, at, fit[0]))
            if not fits:
                lost.append(t)
                continue
            _, _, c, at, x = max(fits, key=lambda f: f[:2])
            step = np.eye(4)
            step[:2, :2] = turn(x[2] - at[2])
            step[:2, 3] = x[:2] - step[:2, :2] @ at[:2]
            now = step @ c
        yaw = math.atan2(now[1, 0], now[0, 0])
        q, k = p @ turn(yaw).T + (now @ m)[:2, 3], n @ turn(yaw).T
        if len(q):
            cell = np.unique(np.round(q / 0.04).astype(int), axis=0, return_index=True)[1]
            q, k = q[cell], k[cell]
            if len(mp):
                new = ((q[:, None] - mp[None]) ** 2).sum(2).min(1) > 0.1 ** 2  # the first scan of a place is its map
                q, k = q[new], k[new]
            mp, mn = np.concatenate([mp, q]), np.concatenate([mn, k])
        keep(t)
        known, tried = True, tried + 1
    if len(lost) > tried / 4:
        print(f"{len(lost)} of {len(lost) + tried} scans do not fit onto the others: the poses of tf are used as they are, and the room "
              "may be wrong", file=sys.stderr)
        return bag
    good, gaps = set(fix.t), {int(i) for i in np.searchsorted(fix.t, lost)} - {0}  # before the first one it had hardly moved
    where = np.array(fix.t)

    def placed(t: float) -> bool:
        return t in good or int(np.searchsorted(where, t)) not in gaps

    if lost:
        print(f"{len(lost)} of {len(lost) + tried} scans do not fit onto the others and are left out", file=sys.stderr)
    for i, t in ((0, fix.t[0] - 1e6), (len(fix.t) + 1, fix.t[-1] + 1e6)):  # good before the first and after the last one
        fix.t.insert(i, t)
        fix.xyz.insert(i, fix.xyz[0 if i == 0 else -1])
        fix.q.insert(i, fix.q[0 if i == 0 else -1])
    return Bag({**tf, link: fix}, bag.static, [x for x in bag.scans if placed(x[0])], [x for x in bag.pictures if placed(x[0])],
               [x for x in bag.depth if placed(x[0])], bag.k, bag.base, bag.step)


# --- the room -------------------------------------------------------------------------------------------


def turn(a: float) -> np.ndarray:
    return np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])


def wall_angle(p: np.ndarray) -> float:
    """How far the walls are turned from the map's axes [rad], within +-45 deg: the angle that piles the points up."""
    p = np.unique(np.round(p / 0.02), axis=0) * 0.02  # each place once, however long the robot looked at it

    def score(deg: float) -> float:
        q = p @ turn(math.radians(deg))
        return sum(float((np.bincount(((c - c.min()) / 0.03).astype(int)) ** 2.0).sum()) for c in q.T)

    best = max(np.arange(-45, 45, 1.0), key=score)
    for step in (0.25, 0.05):
        best = max(best + np.arange(-6, 7) * step, key=score)
    return math.radians(float(best))


def walls(p: np.ndarray) -> tuple[float, float, float, float]:
    """(x0, x1, y0, y1): the outermost lines that points lie along for WALL_SHARE of the room's side."""
    out = []
    lo, hi = np.percentile(p, 1, axis=0), np.percentile(p, 99, axis=0)
    for ax in (0, 1):
        c, along = p[:, ax], np.floor((p[:, 1 - ax] - lo[1 - ax]) / 0.1).astype(int)
        side = max(1.0, (hi[1 - ax] - lo[1 - ax]) / 0.1)
        bins = np.round((c - c.min()) / 0.02).astype(int)
        share = np.zeros(bins.max() + 1)
        for b, _ in np.unique(np.column_stack([bins, along])[(along >= 0) & (along <= side)], axis=0):
            share[b] += 1 / side
        wide = np.convolve(share, np.ones(3), "same")  # a wall on the edge between two bins
        at = np.nonzero(wide >= WALL_SHARE)[0]
        if len(at) < 2 or (at[-1] - at[0]) * 0.02 < 1.0:
            raise OutputsError("no two opposite walls in the scans: did the robot see the whole room?")
        for b, inner in ((at[0], 1), (at[-1], -1)):
            # the strongest line within 10 cm further in: the first bin over the limit is the edge of the wall's noise
            near = [b + inner * k for k in range(6) if 0 <= b + inner * k < len(wide)]
            top = max(near, key=lambda k: wide[k])
            out.append(float(np.median(c[np.abs(c - (c.min() + top * 0.02)) < 0.03])))
    return out[0], out[1], out[2], out[3]


@dataclass
class Box:
    """Furniture: center, size along its own x (the long side) and y, height, the angle of its x axis [deg], and the
    direction it faces [deg]. guess: nothing in the bag says which side is the front."""
    x: float
    y: float
    long: float
    short: float
    height: float
    yaw_deg: float
    facing_deg: float
    guess: bool

    def corners(self) -> np.ndarray:
        s = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * (self.long / 2, self.short / 2)
        return s @ turn(math.radians(self.yaw_deg)).T + (self.x, self.y)


def _cells(p: np.ndarray, shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    ij = np.floor(p[:, :2] / CELL).astype(int)
    ok = (ij >= 0).all(1) & (ij < shape).all(1)
    return ij, ok


def seen_free(ends: np.ndarray, starts: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """The cells rays went through (up to 10 cm before their end)."""
    free = np.zeros(shape, bool)
    d = ends - starts
    n = np.hypot(*d.T)
    for i in range(0, len(ends), 20000):
        dd, nn, ss = d[i:i + 20000], n[i:i + 20000], starts[i:i + 20000]
        s = np.arange(0, nn.max(), CELL * 0.7)
        keep = s[None] < nn[:, None] - 0.1
        p = ss[:, None] + dd[:, None] / np.maximum(nn, 1e-9)[:, None, None] * s[None, :, None]
        ij, ok = _cells(p[keep], shape)
        free[tuple(ij[ok].T)] = True
    return free


def _groups(occ: np.ndarray, reach: int) -> list[np.ndarray]:
    """Cells within `reach` of each other, group by group."""
    left = {(int(a), int(b)) for a, b in np.argwhere(occ)}
    near = [(a, b) for a in range(-reach, reach + 1) for b in range(-reach, reach + 1)]
    out = []
    while left:
        todo = [left.pop()]
        for a, b in todo:  # grows while it is read
            for da, db in near:
                if (c := (a + da, b + db)) in left:
                    left.remove(c)
                    todo.append(c)
        out.append(np.array(todo))
    return out


def _rectangle(p: np.ndarray) -> tuple[float, float, float, float, float]:
    """(center x, y, side a, side b, angle [deg] of side a) around the points; along the walls unless a turned one is
    clearly smaller (a sofa's round corner is no reason to turn it)."""
    def at(deg: float) -> tuple[float, np.ndarray, np.ndarray]:
        q = p @ turn(math.radians(deg))
        lo, hi = np.percentile(q, 0.5, axis=0), np.percentile(q, 99.5, axis=0)
        return float(np.prod(np.maximum(hi - lo, 0.02))), lo, hi

    deg = float(min(np.arange(0, 90, 1.0), key=lambda a: at(a)[0]))
    if at(0)[0] < 1.12 * at(deg)[0]:
        deg = 0.0
    _, lo, hi = at(deg)
    c = turn(math.radians(deg)) @ ((lo + hi) / 2)
    return float(c[0]), float(c[1]), float(hi[0] - lo[0]), float(hi[1] - lo[1]), deg


def furniture(scan: np.ndarray, starts: np.ndarray, depth: np.ndarray, width: float, length: float) -> list[Box]:
    """Boxes from points in the room's frame (the room is [0, width] x [0, length])."""
    shape = (math.ceil(width / CELL), math.ceil(length / CELL))

    def inside(p: np.ndarray) -> np.ndarray:
        return ((p[:, :2] > WALL_NEAR) & (p[:, :2] < (width - WALL_NEAR, length - WALL_NEAR))).all(1)

    s = scan[inside(scan)]
    d = depth[inside(depth) & (depth[:, 2] > FLOOR_Z) & (depth[:, 2] < TOP_Z)] if len(depth) else depth
    hits = np.zeros(shape, int)
    ij, ok = _cells(s, shape)
    np.add.at(hits, tuple(ij[ok].T), 1)
    occ = hits >= 3
    if len(d):
        ij, ok = _cells(d, shape)
        views = np.zeros(shape, int)
        one = np.unique(np.column_stack([ij[ok], d[ok, 3].astype(int)]), axis=0)  # a cell once per picture
        np.add.at(views, tuple(one[:, :2].T), 1)
        occ |= views >= 2
    free = seen_free(scan, starts, shape)
    sij, _ = _cells(s, shape)
    dij, _ = _cells(d, shape)
    out = []
    for g in _groups(occ, max(1, round(JOIN / CELL))):
        mask = np.zeros(shape, bool)
        mask[tuple(g.T)] = True
        dp = d[mask[tuple(dij.T)]] if len(d) else d
        p = np.concatenate([s[mask[tuple(sij.T)]], dp[:, :2]])
        x, y, a, b, deg = _rectangle(p)
        if max(a, b) < MIN_SIDE:
            continue
        lo, hi = np.array([x - a / 2, y - b / 2]), np.array([x + a / 2, y + b / 2])
        faces = None
        if deg == 0:
            x0, x1, y0, y1 = lo[0], hi[0], lo[1], hi[1]
            # to each wall: how far, the way the furniture then faces, and the strip in between
            sides = [(x0, 0.0, (0, x0, y0, y1)), (width - x1, 180.0, (x1, width, y0, y1)),
                     (y0, 90.0, (x0, x1, 0, y0)), (length - y1, -90.0, (x0, x1, y1, length))]
            sides = [q for q in sides if q[0] < BEHIND and _hidden(free, q[2])]
            for _, way, strip in sides:
                lo, hi = np.minimum(lo, (strip[0], strip[2])), np.maximum(hi, (strip[1], strip[3]))
            if sides:
                (x, y), (a, b) = (lo + hi) / 2, hi - lo
                # in a corner: the back is the long side
                faces = max(sides, key=lambda q: (b if q[1] in (0.0, 180.0) else a, -q[0]))[1]
        if a < b:
            a, b, deg = b, a, deg + 90
        guess = faces is None
        if faces is None:  # one of the two long sides: the one toward the middle of the room
            n = math.radians(deg + 90)
            faces = deg + 90 if math.cos(n) * (width / 2 - x) + math.sin(n) * (length / 2 - y) >= 0 else deg - 90
        height = _top(dp[:, 2]) if len(dp) > 20 else 0.0
        out.append(Box(float(x), float(y), float(a), float(b), height, deg % 180, math.degrees(_wrap(math.radians(faces))), guess))
    return sorted(out, key=lambda k: -k.long * k.short)


def _top(z: np.ndarray) -> float:
    """The height of the furniture: a camera low over the floor has few points up there, a stray one is not the top."""
    n = np.bincount((z / 0.02).astype(int))
    k = np.nonzero(n >= max(3, 0.05 * np.median(n[n > 0])))[0]
    return float((k[-1] + 1) * 0.02) if len(k) else float(z.max())


def _hidden(free: np.ndarray, strip: tuple[float, float, float, float]) -> bool:
    """Hardly any ray went through the strip (x0, x1, y0, y1): the furniture may reach through it."""
    x0, x1, y0, y1 = strip
    part = free[math.floor(x0 / CELL):max(math.ceil(x1 / CELL), 1), math.floor(y0 / CELL):max(math.ceil(y1 / CELL), 1)]
    return part.size == 0 or part.mean() < 0.25


def stops(p: np.ndarray) -> list[tuple[float, float, float]]:
    """(x, y, yaw) where the robot of path() stood for STOP_S, without the start; the last pose is always one."""
    out: list[tuple[float, float, float]] = []
    i = 0
    while i < len(p):
        j = i
        while j + 1 < len(p) and math.dist(p[j + 1, 1:3], p[i, 1:3]) < 0.03 and abs(_wrap(p[j + 1, 3] - p[i, 3])) < 0.05:
            j += 1
        if p[j, 0] - p[i, 0] >= STOP_S or j == len(p) - 1:
            here = tuple(float(v) for v in p[j, 1:4])
            before = out[-1] if out else tuple(p[0, 1:4])
            if math.dist(here[:2], before[:2]) > 0.15 or abs(_wrap(here[2] - before[2])) > 0.3:
                out.append(here)
        i = j + 1
    return out


@dataclass
class Room:
    width: float
    depth: float
    height: float | None  # None: no picture showed a ceiling
    to_room: tuple[float, float, float]  # x, y, yaw: the map's origin in the room
    boxes: list[Box]
    path: np.ndarray  # t, x, y, yaw in the room
    cloud: np.ndarray  # where the scans hit, in the room, each 2 cm once
    stops: list[tuple[float, float, float]]


def move(to: tuple[float, float, float], p: np.ndarray) -> np.ndarray:
    return p @ turn(to[2]).T + to[:2]


def move_path(to: tuple[float, float, float], p: np.ndarray) -> np.ndarray:
    return np.column_stack([p[:, 0], move(to, p[:, 1:3]), [_wrap(a + to[2]) for a in p[:, 3]]])


def thin(p: np.ndarray) -> np.ndarray:
    return np.unique(np.round(p / 0.02).astype(int), axis=0) * 0.02


def ceiling(z: np.ndarray) -> float | None:
    """The height of the topmost flat thing in the depth points, from 2 m on."""
    z = z[z > 2.0]
    if len(z) < 500:
        return None
    n = np.bincount(((z - 2.0) / 0.02).astype(int))
    k = int(n.argmax())
    # a wall gives every height the same number of points
    return 2.0 + (k + 0.5) * 0.02 if n[k] > max(0.1 * len(z), 4 * np.median(n[n > 0][:-3] if (n > 0).sum() > 6 else [0])) else None


def rebuild(bag: Bag) -> Room:
    """The room of an aligned bag."""
    ends, starts = scan_points(bag)
    deep = depth_points(bag)
    high = deep[(deep[:, 2] > 0.3) & (deep[:, 2] < TOP_Z), :2]  # the wall over the sofa
    yaw = -wall_angle(ends)
    r = turn(yaw)
    x0, x1, y0, y1 = walls(np.concatenate([thin(ends), thin(high)]) @ r.T)
    to = (-x0, -y0, yaw)
    p = move_path(to, path(bag))
    width, depth = x1 - x0, y1 - y0
    d = np.column_stack([move(to, deep[:, :2]), deep[:, 2:]])
    boxes = furniture(move(to, ends), move(to, starts), d, width, depth)
    return Room(width, depth, ceiling(deep[:, 2]), to, boxes, p, thin(move(to, ends)), stops(p))


def views(bag: Bag, room: Room, box: Box, n: int = 2) -> list[np.ndarray]:
    """The n pictures that show the box best, cut to it."""
    if bag.k is None or not bag.pictures or not bag.depth:
        return []
    fx, fy, cx, cy = bag.k
    frame, h = bag.depth[0][1], box.height or 1.0
    c = np.concatenate([np.column_stack([box.corners(), np.full(4, z)]) for z in (0.0, h)])
    back = np.array(room.to_room[:2])
    world = np.column_stack([(c[:, :2] - back) @ turn(room.to_room[2]), c[:, 2]])
    found = []
    for t, rgb in bag.pictures:
        if (m := pose(bag, frame, t)) is None:
            continue
        q = (world - m[:3, 3]) @ m[:3, :3]
        if (q[:, 2] < 0.3).any():
            continue
        u, v = fx * q[:, 0] / q[:, 2] + cx, fy * q[:, 1] / q[:, 2] + cy
        H, W = rgb.shape[:2]
        full = (u.max() - u.min()) * (v.max() - v.min())
        a, b, e, f = max(u.min(), 0), min(u.max(), W), max(v.min(), 0), min(v.max(), H)
        if b - a < 20 or f - e < 20:
            continue
        inside = (b - a) * (f - e)
        found.append((inside * (inside / full) ** 2, t, m[:2, 3], rgb, (a, b, e, f)))
    out: list[Any] = []
    for k in sorted(found, key=lambda k: -k[0]):
        if all(math.dist(k[2], o[2]) > 0.4 for o in out):  # another side of it
            out.append(k)
        if len(out) == n:
            break
    cut = []
    for _, _, _, rgb, (a, b, e, f) in out:
        mx, my = 0.15 * (b - a) + 10, 0.15 * (f - e) + 10
        cut.append(rgb[int(max(e - my, 0)):int(f + my), int(max(a - mx, 0)):int(b + mx)])
    return cut
