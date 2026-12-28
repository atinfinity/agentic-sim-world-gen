"""Say in plain terms what is wrong with the robot's topics (pure Python, no ROS import).

topics.check collects the messages (`Seen`), diagnose() reads them against ros/robot.json and nav/map.yaml. A problem is
{"code", "what", "next"}; what follows from an earlier problem (no /scan because the simulation stopped) is left out.
`notes` say what was not checked and why.

The robot's place in the map is robot.json's start pose composed with odom -> base_link (the simulator's odometry is the
true pose), not what AMCL or slam_toolbox believes: so the map check also holds with slam:=true, whose own map frame is
another one.

Not reported, because it happens in a scene that is all right:
- a ray that passes where the map has something: the space under a table is blocked in the map, glass and deformable
  objects are not in /scan (ros_run.py --optics; PhysX raycasts), doors open
- some hits where the map is free: a shut door, a person, an object that was pushed, a reflection (up to MISMATCH)
- a few hits in an open hall where the map has nothing, all of them on a person (less than OFF_RAYS of the rays)
- an empty /scan where the map has nothing within the LiDAR's range either; without a map it is a note
"""

from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass, field, replace
from itertools import pairwise
from pathlib import Path
from typing import Any

from .outputs import OutputsError, _map_image

Vec = tuple[float, float, float]
Quat = tuple[float, float, float, float]  # w, x, y, z

STILL_MSGS, STILL_S = 5, 1.0  # /clock stands still: this many equal messages over this wall time
# /clock went silent: no message for this wall time and for QUIET_GAPS times the longest gap before (slow simulation)
QUIET_S, QUIET_GAPS = 2.0, 3
FRESH_S = 0.5  # a /clock message this recent: the simulation runs
SILENT_S = 2.0  # sim seconds in which every topic of ros_run.py publishes
STALE_S = 1.0  # sim seconds a transform or scan may be behind /clock
AMCL_STALE_S = 3.0  # AMCL sends map -> odom once per scan
AHEAD_S = 5.0  # a stamp this far after /clock is not sim time (AMCL dates its transform 1 s ahead)
NO_LOCALIZER = ("map -> odom was not checked: no AMCL, slam_toolbox or map_to_odom node is there. Expected when only the simulation "
                "runs; after bringup_start, Nav2 is still starting or has died or hangs: see its log (bringup_status)")
PAIR_S = 0.1  # sim seconds between a scan and the transform used for it
NEAR_M, NEAR_SHARE = 0.02, 0.5  # ranges this close to range_min; a wall touched from outside gives less than half
WALL_M = 0.15  # a hit this close to an occupied cell is on it
# Share of the hits that are not on anything in the map. In the scene_v1 test room: 150 degrees blocked by a shut door
# 0.49, mirrors 0.39; the robot 1 m off 0.54 or more, 0.5 m off 0.45-0.68, turned by 45 degrees 0.52 or more
# (by 90 degrees only 0.28 in places: the room is almost square).
MISMATCH = 0.5
OFF_RAYS = 0.25  # and share of all the rays: a person (0.5 m wide) at 0.35 m takes 0.2
MIN_HITS = 20
EXPECTED = 0.3  # share of rays that meet something in the map: then an empty /scan is wrong
MAX_RAYS = 360  # rays looked at per scan
TYPES = {"clock": "rosgraph_msgs/msg/Clock", "tf": "tf2_msgs/msg/TFMessage", "tf_static": "tf2_msgs/msg/TFMessage",
         "scan": "sensor_msgs/msg/LaserScan", "odom": "nav_msgs/msg/Odometry"}


@dataclass
class Seen:
    """What topics.check received. Stamps are in seconds."""

    rows: list[dict[str, Any]]  # name, topic, type, publishers, received
    clock: list[tuple[float, float]] = field(default_factory=list)  # (wall, sim time)
    tf: dict[str, deque] = field(default_factory=dict)  # child: (stamp, parent, xyz, quat), oldest first
    tf_static: dict[str, tuple[str, Vec, Quat]] = field(default_factory=dict)  # child: (parent, xyz, quat)
    scans: list[dict[str, Any]] = field(default_factory=list)  # frame, stamp, angle_min, angle_increment, range_min, range_max, ranges
    truth: deque = field(default_factory=lambda: deque(maxlen=300))  # /ground_truth/odom, like an entry of tf
    nodes: list[str] = field(default_factory=list)
    wall: float | None = None  # when this is judged, on the clock of `clock`


@dataclass
class Grid:
    """A map_server map: value(x, y) is "occupied", "free" or "unknown" (also outside the image)."""

    x0: float
    y0: float
    res: float
    w: int
    h: int
    cells: bytes  # row 0 is the top one
    occupied: float = 0.65
    free: float = 0.196

    def at(self, i: int, j: int) -> str:
        if not (0 <= i < self.w and 0 <= j < self.h):
            return "unknown"
        p = (255 - self.cells[(self.h - 1 - j) * self.w + i]) / 255
        return "occupied" if p > self.occupied else "free" if p < self.free else "unknown"

    def cell(self, x: float, y: float) -> tuple[int, int]:
        return math.floor((x - self.x0) / self.res), math.floor((y - self.y0) / self.res)

    def value(self, x: float, y: float) -> str:
        return self.at(*self.cell(x, y))

    def near_occupied(self, x: float, y: float, tol: float) -> bool:
        i, j = self.cell(x, y)
        k = math.ceil(tol / self.res)
        return any(self.at(a, b) == "occupied" for a in range(i - k, i + k + 1) for b in range(j - k, j + k + 1)
                   if math.hypot(a - i, b - j) <= k)


def read_map(yaml_path: Path) -> Grid:
    """map.yaml and its P5 image, as nav_map writes them. OutputsError when they cannot be read."""
    try:
        keys = dict(re.findall(r"^(\w+):[ \t]*([^#\n]*)", yaml_path.read_text(encoding="utf-8"), re.MULTILINE))
        raw = _map_image(yaml_path).read_bytes()
        gap = rb"(?:\s|#[^\n]*\n)+"
        m = re.match(rb"P5" + gap + rb"(\d+)" + gap + rb"(\d+)" + gap + rb"255\s", raw)
        w, h = int(m[1]), int(m[2])
        x0, y0 = (float(v) for v in keys["origin"].strip(" []").split(",")[:2])
        g = Grid(x0, y0, float(keys["resolution"]), w, h, raw[m.end():], float(keys.get("occupied_thresh", 0.65)),
                 float(keys.get("free_thresh", 0.196)))
        if len(g.cells) < w * h:
            raise ValueError("the image is cut short")
        return g
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as e:
        raise OutputsError(f"cannot read {yaml_path}: {e}") from None


def _rotate(q: Quat, v: Vec) -> Vec:
    w, x, y, z = q
    tx, ty, tz = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
    return v[0] + w * tx + y * tz - z * ty, v[1] + w * ty + z * tx - x * tz, v[2] + w * tz + x * ty - y * tx


def _join(a: tuple[Vec, Quat], b: tuple[Vec, Quat]) -> tuple[Vec, Quat]:
    """The pose b, given in the frame of pose a, in a's parent."""
    (pa, (w, x, y, z)), (pb, (W, X, Y, Z)) = a, b
    r = _rotate(a[1], pb)
    return (pa[0] + r[0], pa[1] + r[1], pa[2] + r[2]), (
        w * W - x * X - y * Y - z * Z, w * X + x * W + y * Z - z * Y, w * Y - x * Z + y * W + z * X, w * Z + x * Y - y * X + z * W)


def climb(seen: Seen, frame: str, root: str) -> tuple[list[str], bool]:
    """The frames from `frame` up to the last one below `root`, and True; or up to the one without a parent, and False."""
    out = [frame]
    while True:
        f = out[-1]
        parent = seen.tf[f][-1][1] if seen.tf.get(f) else seen.tf_static[f][0] if f in seen.tf_static else None
        if parent == root:
            return out, True
        if parent is None or parent in out:
            return out, False
        out.append(parent)


def _pose_at(seen: Seen, chain: list[str], t: float) -> tuple[Vec, Quat] | None:
    """Pose of chain[0] in the parent of chain[-1] at sim time t; None without a transform within PAIR_S of t."""
    pose: tuple[Vec, Quat] = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0))
    for f in chain:
        if seen.tf.get(f):
            s, _, xyz, q = min(seen.tf[f], key=lambda e: abs(e[0] - t))
            if abs(s - t) > PAIR_S:
                return None
        else:
            _, xyz, q = seen.tf_static[f]
        pose = _join((xyz, q), pose)
    return pose


def _finite(link: tuple) -> bool:
    return all(math.isfinite(v) for v in (*link[-2], *link[-1]))


def compare(grid: Grid, pose: tuple[Vec, Quat], scan: dict[str, Any]) -> dict[str, Any]:
    """The scan, taken from the sensor pose in the map: `hits` (rays with a range), `off` (share of them away from
    anything in the map), and as shares of all the rays: `hit` (a range), `off_rays` (one away from anything in the
    map), `expected` (something in the map within range_max)."""
    (x, y, _), q = pose
    n = len(scan["ranges"])
    tol, rmax = max(WALL_M, 2 * grid.res), scan["range_max"]
    steps = int(min(math.hypot(grid.w, grid.h), rmax / grid.res))  # not farther than across the map; range_max may be inf
    hits = off = expected = rays = 0
    for i in range(0, n, math.ceil(n / MAX_RAYS)):
        a, r = scan["angle_min"] + i * scan["angle_increment"], scan["ranges"][i]
        dx, dy, _ = _rotate(q, (math.cos(a), math.sin(a), 0.0))
        rays += 1
        expected += any(grid.value(x + dx * k * grid.res, y + dy * k * grid.res) == "occupied" for k in range(steps))
        if not scan["range_min"] <= r < rmax:  # also inf and NaN
            continue
        hits += 1
        # Also beyond the map's room: a robot in another place gives such hits too (--optics and a glass front do as well)
        off += not grid.near_occupied(x + dx * r, y + dy * r, tol)
    return {"hits": hits, "off": off / max(hits, 1), "hit": hits / max(rays, 1), "off_rays": off / max(rays, 1),
            "expected": expected / max(rays, 1)}


WAIT = "if it was started less than a few minutes ago, wait and call again (the first start compiles shaders)"
RESTART = "read the end of the log (bringup_status, or sim_status of agentic_sim_world_gen) for a PhysX error, then stop and start it again"
LOST = ("the simulation runs, so large images are probably lost on the way: set FASTDDS_BUILTIN_TRANSPORTS=UDPv4 on both sides, "
        "or call again with a longer timeout_s; else look for an error of the camera in the log (bringup_status, or sim_status)")
REBUILD = "run compose_scene, nav_map, add_robot and ros2_package again in this order, build the package and restart"


def _behind(what: str, code: str, stamp: float, now: float, limit: float, hint: str) -> list[dict[str, str]]:
    if now - stamp > limit:
        return [{"code": code, "what": f"{what} is stale: its last stamp is {now - stamp:.1f} s of sim time behind /clock", "next": hint}]
    if stamp - now > AHEAD_S:
        return [{"code": code, "what": f"{what} is stamped {stamp - now:.0f} s after /clock: its publisher does not use the sim time",
                 "next": "start that node with use_sim_time:=true, or stop it if it belongs to something else"}]
    return []


def _wrong_type(row: dict[str, Any]) -> list[dict[str, str]]:
    want, got = TYPES.get(row["name"]), row.get("type")
    if row["received"] or not want or not got or got == want:
        return []
    return [{"code": f"{row['name']}_type", "what": f"{row['topic']} carries {got}, not {want}: something else publishes on it",
             "next": f"find it with `ros2 topic info -v {row['topic']}` and stop it, or use another ROS_DOMAIN_ID"}]


def _quiet(seen: Seen) -> tuple[float, float]:
    """Wall seconds without a /clock message until now, and how many are still normal here."""
    walls = [w for w, _ in seen.clock]
    gap = max((b - a for a, b in pairwise(walls)), default=0.0)
    return (seen.wall - walls[-1] if seen.wall is not None else 0.0), max(QUIET_S, QUIET_GAPS * gap)


def undecided(seen: Seen) -> bool:
    """/clock is silent, but not yet for long enough to call it stopped."""
    quiet, normal = _quiet(seen) if seen.clock else (0.0, 0.0)
    return FRESH_S < quiet <= normal


def _stopped(seen: Seen, scan_frame: str) -> list[dict[str, str]]:
    """Problems with /clock; every other topic follows from it."""
    rows = {r["name"]: r for r in seen.rows}
    if not any(r["publishers"] or r["received"] for r in seen.rows):
        return [{"code": "not_running", "what": "nothing publishes the robot's topics: the simulation is not running, or it "
                 "has another ROS_DOMAIN_ID", "next": "bringup_status shows whether it runs or why it ended; then bringup_start"}]
    clock = rows.get("clock")
    if clock is None:
        return []
    if not clock["received"]:
        if wrong := _wrong_type(clock):
            return wrong
        if not clock["publishers"]:
            return [{"code": "not_running", "what": f"nothing publishes {clock['topic']}: the simulation is not running (what "
                     "publishes the other topics is something else)", "next": "bringup_status shows why it ended; then bringup_start"}]
        # /tf_static is latched: ros_run.py's DDS threads still deliver it when its main loop hangs
        if scan_frame in seen.tf_static or any(r["received"] for n, r in rows.items() if n in ("scan", "odom")):
            return [{"code": "sim_stopped", "what": "the simulation is there but its time does not advance: /clock is silent "
                     "(still starting, paused, or the physics stopped after an error)", "next": f"{WAIT}; else {RESTART}"}]
        return [{"code": "no_data", "what": f"{clock['topic']} has a publisher but no message arrives: the simulation is still "
                 "starting, its physics stopped, or DDS does not get through between the two processes",
                 "next": f"{WAIT}; else set FASTDDS_BUILTIN_TRANSPORTS=UDPv4 on both sides (and no "
                         f"ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST); else {RESTART}"}]
    if not seen.clock:
        return []
    if clock["publishers"] > 1:
        return [{"code": "two_simulations", "what": f"{clock['publishers']} nodes publish {clock['topic']}: more than one simulation "
                 "runs, their messages are mixed", "next": "stop all but one (sim_stop of agentic_sim_world_gen, bringup_stop), or give each "
                 f"its own ROS_DOMAIN_ID; `ros2 topic info -v {clock['topic']}` lists them"}]
    (w0, _), (w1, now) = seen.clock[0], seen.clock[-1]
    quiet, normal = _quiet(seen)
    if quiet > normal:
        return [{"code": "sim_stopped", "what": f"{clock['topic']} went silent {quiet:.1f} s ago at {now:.2f} s of sim time: the "
                 "simulation ended, was paused, or its physics stopped after an error",
                 "next": f"bringup_status shows whether it still runs; {RESTART}. If it is only very slow, a longer timeout_s tells; "
                         "a first start stands still for minutes while it compiles shaders"}]
    if len(seen.clock) >= STILL_MSGS and w1 - w0 >= STILL_S and len({t for _, t in seen.clock}) == 1:
        return [{"code": "sim_stopped", "what": f"the stamps do not advance: /clock stands at {now:.2f} s (paused, or the "
                 "physics stopped after an error)", "next": RESTART}]
    return []


def _silent(seen: Seen, passed: float, need: float) -> tuple[list[dict[str, str]], list[str]]:
    """Topics without a message although `passed` seconds of sim time went by."""
    problems, notes = [], []
    for r in seen.rows:
        if r["received"]:
            continue
        if wrong := _wrong_type(r):
            problems += wrong
        elif not r["publishers"]:
            problems.append({"code": f"{r['name']}_missing", "what": f"nothing publishes {r['topic']}",
                             "next": "the simulation runs with another robot.json: run ros2_package again, build it and restart"})
        elif passed >= need:
            problems.append({"code": f"{r['name']}_missing", "what": f"{r['topic']} has a publisher but no message arrived in "
                             f"{passed:.1f} s of sim time", "next": LOST if r["name"].startswith("camera") else RESTART})
        else:
            notes.append(f"{r['topic']}: no message, but only {passed:.1f} s of sim time went by: call again with a longer timeout_s")
    return problems, notes


def _localizer(seen: Seen) -> str | None:
    """The node that gives map -> odom, None if there is none."""
    return next((n for k in ("amcl", "slam_toolbox", "map_to_odom") for n in seen.nodes if k in n), None)


def _links(seen: Seen, base: str, odom: str, now: float | None) -> list[dict[str, str]]:
    """Problems with the transforms from the frame `base` up to odom, and to map if something localizes the robot."""
    chain, whole = climb(seen, base, odom)
    if not whole:
        return [{"code": "tf_broken", "what": f"the tf chain {odom} -> {base} is broken: no transform gives the parent of {chain[-1]}",
                 "next": "the simulation sends these links itself: run add_robot and ros2_package again, build it and restart"}]
    out = []
    for f in chain:
        if not seen.tf.get(f):
            continue
        stamp, parent = seen.tf[f][-1][:2]
        if not _finite(seen.tf[f][-1]):
            return [{"code": "tf_nan", "what": f"tf {parent} -> {f} is not a number: the robot blew up in the physics",
                     "next": "restart; if it happens again, move the robot's start away from objects (add_robot)"}]
        if now is not None:
            out += _behind(f"tf {parent} -> {f}", "tf_stale", stamp, now, STALE_S, RESTART)
    who = _localizer(seen)
    if who is None:
        return out
    up, whole = climb(seen, odom, "map")
    if not whole:
        out.append({"code": "tf_broken", "what": f"the tf chain map -> {odom} is broken: {who} runs but nothing gives the parent of {up[-1]}",
                    "next": "Nav2 or slam_toolbox may still be starting: call again in a minute (nav2_eval waits for it by "
                            "itself); else look for its error in the log (bringup_status)"})
    elif "amcl" in who and now is not None and seen.tf.get(odom):  # slam_toolbox may keep the stamp while the robot stands
        out += _behind(f"tf map -> {odom} (from {who})", "tf_stale", seen.tf[odom][-1][0], now, AMCL_STALE_S,
                       "AMCL no longer gets scans or has died: look for its error in the log (bringup_status) and restart")
    return out


def _scan(seen: Seen, poses: list[tuple[tuple[Vec, Quat], dict]], grid: Grid | None, cell: str | None,
          stale_usd: str | None) -> tuple[list[dict[str, str]], list[str], dict[str, Any] | None]:
    """Problems with what /scan shows, notes, and how it fits the map. poses: (sensor pose in the map, scan)."""
    last = seen.scans[-1]
    ranges, rmin, rmax = last["ranges"], last["range_min"], last["range_max"]
    if not ranges:
        return [{"code": "scan_empty", "what": "/scan has no ranges", "next": RESTART}], [], None
    fits = [compare(grid, p, s) for p, s in poses if s["ranges"]] if grid else []
    # the best one: a scan that straddles /reset_pose or has a person in front does not count
    fit = min((f for f in fits if f["hits"] >= MIN_HITS), key=lambda f: (f["off"], -f["hits"]), default=None)
    where = "; the map has the robot's place occupied" if cell == "occupied" else ""
    inside = "restart; if it stays, move the robot's start to a free place (add_robot --pose), or fix the sensor's frame in robot.json"
    near = sum(r <= rmin + NEAR_M for r in ranges) / len(ranges)
    if near > NEAR_SHARE:
        return [{"code": "scan_blocked", "what": f"{near:.0%} of the ranges are at range_min ({rmin:.2f} m): the sensor is inside or "
                 f"against a body{where}", "next": inside}], [], fit
    if not any(math.isfinite(r) and r < rmax for s in seen.scans[-3:] for r in s["ranges"]):
        if not fits:
            return [], [("every range of /scan is inf: fine in an open place, else the sensor is inside a body or nothing around "
                        "it has a collider (there is no map to compare with here)")], None
        expected = max(f["expected"] for f in fits)
        if expected < EXPECTED:
            return [], [f"/scan has no hit, and the map has little within {rmax:.1f} m of the robot either"], None
        # ros_run.py: a ray that starts inside a body hits it at distance 0, which is below range_min, so inf
        return [{"code": "scan_empty", "what": f"every range of /scan is inf, although the map has something in "
                 f"{expected:.0%} of the directions{where}: the sensor is inside a body, "
                 "nothing around it has a collider, or it is all glass (optics:=true)", "next": inside}], [], None
    if fit is None and fits:
        few = max(f["hits"] for f in fits)
        return [], [(f"only {few} rays of /scan hit something (the map has something in {max(f['expected'] for f in fits):.0%} of the "
                     "directions): too few to compare with the map")], None
    if fit is None or fit["off"] <= MISMATCH or fit["off_rays"] <= OFF_RAYS:
        return [], [], fit
    if stale_usd:
        why, hint = "", stale_usd
    elif cell == "occupied":
        why, hint = "the robot stands inside a wall or an object of the map, or the walls are not where the map has them", REBUILD
    else:
        why, hint = "the walls are not where the map has them, or the robot is not where odom says", REBUILD
    return [{"code": "scan_map_mismatch", "what": f"{fit['off']:.0%} of the {fit['hits']} hits of /scan are where the map has "
             f"nothing{': ' + why if why else ''}",
             "next": f"{hint}. A shut door right in front of the robot does this too, and with optics:=true a mirror or "
                     "what stands outside a glass front: drive it to another place, or restart without optics, and call again"}], [], fit


def diagnose(seen: Seen, robot: dict[str, Any], grid: Grid | None = None, stale_usd: str | None = None,
             no_map: str | None = None) -> dict[str, Any]:
    """{"problems", "notes", "robot"}. robot: ros/robot.json. grid: nav/map.yaml, None if there is none. stale_usd: the
    warning of outputs.usd_stale. no_map: why the map could not be read. robot in the result: where it is in the map (None if not known), with `scan_off_map`,
    the share of the scan's hits that the map does not explain, and `scan_hit`, the share of the rays that hit."""
    frames = robot.get("frames") or {}
    problems, notes = _stopped(seen, frames.get("base_scan", "base_scan")), []
    if problems:
        return {"problems": problems, "notes": notes, "robot": None}
    names = {r["name"]: r for r in seen.rows}
    now = seen.clock[-1][1] if seen.clock else None
    hz = float((robot.get("lidar") or {}).get("hz") or 5)
    passed = now - seen.clock[0][1] if now is not None else 0.0
    problems, notes = _silent(seen, passed, max(SILENT_S, 3 / hz))
    if undecided(seen):
        notes.append(f"no /clock message in the last {_quiet(seen)[0]:.1f} s: a slow simulation, or it has just stopped: call again")
    got = {n for n, r in names.items() if r["received"]}
    odom, base = frames.get("odom", "odom"), frames.get("base_link", "base_link")
    sensor = seen.scans[-1]["frame"] if seen.scans else frames.get("base_scan", "base_scan")
    linked = "tf" in got and ("tf_static" in got or "tf_static" not in names)
    broken = _links(seen, sensor, odom, now) if linked else []
    if passed < SILENT_S and any("map ->" in p["what"] and p["code"] == "tf_broken" for p in broken):
        broken = [p for p in broken if p["code"] != "tf_broken"]
        notes.append(f"no tf map -> {odom} yet, but only {passed:.1f} s of sim time went by: call again with a longer timeout_s")
    # a frozen or dead process is no longer in the list of nodes either
    lost = [NO_LOCALIZER] if _localizer(seen) is None else []
    problems += broken
    if not seen.scans:
        return {"problems": problems, "notes": notes + lost, "robot": None}
    if now is not None:
        problems += _behind("/scan", "scan_stale", seen.scans[-1]["stamp"], now, max(STALE_S, 5 / hz), RESTART)
    place, poses, cell, start = None, [], None, robot.get("pose")
    if grid is None:
        notes.append(f"the scan was not compared with the map: {no_map or 'the scene folder has no nav/map.yaml'}")
    elif not start or not linked or any(p["code"] == "tf_nan" for p in broken) or not climb(seen, sensor, odom)[1]:
        notes.append("the scan was not compared with the map: the robot's place is not known")
    else:
        a = math.radians(float(start.get("yaw_deg", 0.0))) / 2
        origin = (float(start["x"]), float(start["y"]), 0.0), (math.cos(a), 0.0, 0.0, math.sin(a))  # odom starts at the robot
        chain = climb(seen, sensor, odom)[0]
        if seen.truth and base in chain:  # /odom drifts on purpose: the place is not where it says
            seen = replace(seen, tf={**seen.tf, base: seen.truth})
            notes.append("the simulation makes its sensors worse (scan_drop, odom_drift): the robot's place is from /ground_truth/odom")
        poses = [(p, s) for s in seen.scans[-3:] if (at := _pose_at(seen, chain, s["stamp"])) and _finite(p := _join(origin, at))
                 and math.isfinite(s["angle_min"] + s["angle_increment"])]
        if not poses:
            notes.append("the scan was not compared with the map: no usable tf (or scan angles) at the time of the scan")
        else:
            body = _join(origin, _pose_at(seen, chain[chain.index(base):] if base in chain else chain, poses[-1][1]["stamp"]))
            (x, y, _), (w, qx, qy, qz) = body
            cell = grid.value(x, y)
            place = {"x": round(x, 3), "y": round(y, 3), "map": cell,
                     "yaw_deg": round(math.degrees(math.atan2(2 * (w * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz))), 1)}
            if cell == "unknown":  # through the front door, or in an elevator's car
                notes.append("the scan was not compared with the map: the robot is outside the map's room")
    more, said, fit = _scan(seen, poses, grid if cell not in (None, "unknown") else None, cell, stale_usd)
    if place and fit:
        place.update(scan_off_map=round(fit["off"], 2), scan_hit=round(fit["hit"], 2))
    return {"problems": problems + more, "notes": notes + said + lost, "robot": place}
