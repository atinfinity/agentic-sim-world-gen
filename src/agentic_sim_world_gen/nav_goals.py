"""Start / goal poses, paths and a Nav2 template for a scene's navigation map.

From nav.reach's report (the cells the robot's center can stand on, connected to the doors / start):
- starts: one pose per door the robot can get in by, or the given start / the most open spot, facing the middle
  of the site.
- goals: the most open spot of each zone (room) and a docking pose in front of each floor object (the robot's
  center `radius` + DOCK_GAP in front of its front face, facing it). Objects with no reachable spot in front are
  listed under no_dock.
- paths: the shortest way (8-connected, through the robot's center cells) from the nearest start to each goal,
  straightened by line of sight; its length in m.
- nav2/: launch.py (nav2_bringup with this map and the robot's radius), run_goals.py (nav2_simple_commander: set the
  start, drive to each goal, print the result) and goals.yaml.

Poses are in the map frame (the stage's XY, meters); yaw_deg is counter-clockwise from +x (ROS: yaw in radians).
"""

from __future__ import annotations

import heapq
import json
import math
import re
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentic_sim_world_gen.nav import NAV_FORMAT_VERSION, Grid, Robot, _edt

if TYPE_CHECKING:
    from agentic_sim_world_gen.scene.spec import ResolvedScene

Pt = tuple[float, float]
DOCK_GAP = 0.10  # [m] between the robot's edge and the object's front face at a docking pose
DOCK_BACK = 0.30  # [m] how much farther out a docking pose may move to find room
MAX_OBJECT_GOALS = 40  # docking poses beyond this many are counted, not listed
PATH_MAX_CELLS = 400_000  # no paths on larger maps (pure Python, as nav.WAYS_MAX_CELLS)
SQRT2 = math.sqrt(2.0)


def _yaw(a: Pt, b: Pt) -> float:
    return round(math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])), 1)


def _pose(gid: str, p: Pt, yaw_deg: float, **extra: Any) -> dict[str, Any]:
    yaw = (yaw_deg + 180.0) % 360.0 - 180.0
    return {"id": gid, "x": round(p[0], 3), "y": round(p[1], 3), "yaw_deg": round(yaw, 1), **extra}


def _dijkstra(g: Grid, ok: list[list[bool]], seeds: list[tuple[int, int]]) -> list[list[int]]:
    """From the nearest of the seeds: prev[j][i] as j * nx + i of the cell before (-1 at a seed, -2 not reached)."""
    nx = g.nx
    dist = [[math.inf] * nx for _ in range(g.ny)]
    prev = [[-2] * nx for _ in range(g.ny)]
    heap = []
    for i0, j0 in seeds:
        dist[j0][i0], prev[j0][i0] = 0.0, -1
        heap.append((0.0, i0, j0))
    steps = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
             (1, 1, SQRT2), (1, -1, SQRT2), (-1, 1, SQRT2), (-1, -1, SQRT2)]
    while heap:
        d, i, j = heapq.heappop(heap)
        if d > dist[j][i]:
            continue
        for di, dj, w in steps:
            a, b = i + di, j + dj
            if 0 <= a < nx and 0 <= b < g.ny and ok[b][a]:
                if di and dj and not (ok[j][a] and ok[b][i]):
                    continue  # no cutting a corner
                nd = d + w
                if nd < dist[b][a]:
                    dist[b][a], prev[b][a] = nd, j * nx + i
                    heapq.heappush(heap, (nd, a, b))
    return prev


def _visible(ok: list[list[bool]], a: tuple[int, int], b: tuple[int, int]) -> bool:
    """Every cell the segment between the cell centers passes through (a cell spans index +- 0.5) is ok."""
    n = (abs(b[0] - a[0]) + abs(b[1] - a[1])) * 4  # finer than a cell along either axis
    for k in range(1, n):
        t = k / n
        x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        for i in {math.floor(x + 0.5 - 1e-9), math.floor(x + 0.5 + 1e-9)}:
            for j in {math.floor(y + 0.5 - 1e-9), math.floor(y + 0.5 + 1e-9)}:
                if not ok[j][i]:
                    return False
    return True


def _path(g: Grid, ok: list[list[bool]], prev: list[list[int]], goal: tuple[int, int] | None) -> list[tuple[int, int]] | None:
    if goal is None or prev[goal[1]][goal[0]] == -2:
        return None
    cells = [goal]
    while (k := prev[cells[-1][1]][cells[-1][0]]) >= 0:
        cells.append((k % g.nx, k // g.nx))
    cells.reverse()
    out, i = [cells[0]], 0
    while i < len(cells) - 1:  # the farthest cell in sight next
        k = len(cells) - 1
        while k > i + 1 and not _visible(ok, cells[i], cells[k]):
            k -= 1
        out.append(cells[k])
        i = k
    return out


def poses(g: Grid, scene: ResolvedScene, rep: dict[str, Any], robot: Robot | None = None) -> dict[str, Any]:
    """{starts, goals, no_dock, more_objects}: see the module docstring. `rep` is nav.reach's (with _center)."""
    from agentic_sim_world_gen.layout.frame import unit
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.layout.usability import MOVERS, SEATS, _units

    robot = robot or Robot()
    ok = rep["_center"]
    c = g.res
    geom = RoomGeometry(scene.spec.room)
    x0, y0, x1, y1 = geom.bounds
    mid = ((x0 + x1) / 2, (y0 + y1) / 2)
    starts = []
    for st in rep.get("starts", []):
        if st.get("at"):  # facing the middle of the site (a door's spot is just inside it)
            at = tuple(st["at"])
            starts.append(_pose(st["id"], at, _yaw(at, mid) if math.dist(at, mid) > 1e-6 else 0.0))
    open_ = _edt([[not v for v in row] for row in ok])  # how far each center cell is from the edge of where it can go
    goals: list[dict[str, Any]] = []
    for zid, poly in geom.zones.items():
        cells = [x for x in g.cells_in(poly) if ok[x[1]][x[0]]]
        if cells:
            i, j = max(cells, key=lambda x: open_[x[1]][x[0]])
            goals.append(_pose(f"zone:{zid}", g.center(i, j), 0.0, kind="zone", of=zid,
                               name=geom.zone_names.get(zid, zid), _cell=(i, j)))
    if not geom.zones and starts:  # one room: its most open spot
        i, j = max(((i, j) for j in range(g.ny) for i in range(g.nx) if ok[j][i]), key=lambda x: open_[x[1]][x[0]])
        goals.append(_pose("room", g.center(i, j), 0.0, kind="zone", of="room", name="room", _cell=(i, j)))
    no_dock, docks = [], []
    for u in _units(scene):
        if not u.floor or u.o.decor or (u.o.layout and u.o.layout.ceiling) or u.is_(SEATS) or u.is_(MOVERS):
            continue
        f = unit(u.facing)
        spot = cell = None
        for k in range(int(DOCK_BACK / c) + 1):
            out = u.half_depth + robot.radius + DOCK_GAP + k * c
            p = (u.pos[0] + f[0] * out, u.pos[1] + f[1] * out)
            cc = g.cell(p)
            if cc is not None and ok[cc[1]][cc[0]]:
                spot, cell = p, cc
                break
        if spot is None:
            no_dock.append({"id": u.id, "query": u.o.query})
        else:
            docks.append(_pose(f"dock:{u.id}", spot, u.facing + 180.0, kind="object", of=u.id, query=u.o.query,
                               _cell=cell))
    more = max(0, len(docks) - MAX_OBJECT_GOALS)
    goals += docks[:MAX_OBJECT_GOALS]
    seeds = {g.cell((st["x"], st["y"])): st["id"] for st in starts}
    seeds.pop(None, None)
    paths = bool(seeds and goals) and g.nx * g.ny <= PATH_MAX_CELLS
    prev = _dijkstra(g, ok, list(seeds)) if paths else None
    for gl in goals:
        cell = gl.pop("_cell")
        if not paths:
            continue
        cells = _path(g, ok, prev, cell)
        if cells is None:
            gl["path"] = None
            continue
        pts = [g.center(*x) for x in cells]
        gl["from"] = seeds[cells[0]]  # the nearest start
        gl["path_m"] = round(sum(math.dist(a, b) for a, b in pairwise(pts)), 2)
        gl["path"] = [[round(x, 2), round(y, 2)] for x, y in pts]
        if gl["kind"] == "zone" and len(pts) > 1:
            gl["yaw_deg"] = _yaw(pts[-2], pts[-1])  # as it arrives
    out: dict[str, Any] = {"frame": "map", "robot_radius": robot.radius, "starts": starts, "goals": goals}
    if no_dock:
        out["no_dock"] = no_dock
    if more:
        out["more_objects"] = more
    if goals and not paths and seeds:
        out["no_paths"] = f"map over {PATH_MAX_CELLS} cells: no paths searched"
    return out


def summary(ps: dict[str, Any]) -> str:
    z = [g for g in ps["goals"] if g["kind"] == "zone"]
    o = [g for g in ps["goals"] if g["kind"] == "object"]
    s = f"{len(ps['starts'])} start(s), {len(z)} zone goal(s), {len(o)} docking pose(s)"
    if n := ps.get("more_objects"):
        s += f" (+{n} not listed)"
    if bad := [g["id"] for g in ps["goals"] if "path" in g and g["path"] is None]:
        s += f"; no path to {', '.join(bad[:5])}"
    if nd := ps.get("no_dock"):
        s += f"; no room in front of {len(nd)} object(s)"
    return s


def draw(im, g: Grid, ps: dict[str, Any], s: int) -> None:
    """Paths (thin lines) and goals (arrows) on nav.image's picture (scale s)."""
    from PIL import ImageDraw

    dr = ImageDraw.Draw(im)

    def px(p) -> tuple[float, float]:
        return (p[0] - g.x0) / g.res * s, (g.ny - (p[1] - g.y0) / g.res) * s

    for gl in ps["goals"]:
        if gl.get("path"):
            dr.line([px(p) for p in gl["path"]], fill=(150, 150, 230), width=2)
    for gl in [*ps["starts"], *ps["goals"]]:
        x, y = px((gl["x"], gl["y"]))
        a = math.radians(gl["yaw_deg"])
        col = (30, 100, 220) if gl in ps["starts"] else ((200, 120, 20) if gl.get("kind") == "zone" else (170, 40, 160))
        r = 7
        dr.ellipse((x - r, y - r, x + r, y + r), outline=col, width=3)
        dr.line([(x, y), (x + math.cos(a) * 2.2 * r, y - math.sin(a) * 2.2 * r)], fill=col, width=3)


LAUNCH = '''"""Nav2 on the world's map (made by agentic-sim-world-gen nav_map).

    ros2 launch nav/nav2/launch.py   (from the scene folder)

Starts nav2_bringup with map.yaml next to this folder and nav2_bringup's own params, the robot's radius and the
start pose put in. Isaac Sim (or another simulator) has to publish /scan, /odom and the odom -> base_link tf; set
use_sim_time:=false for a real robot. Check the frames and topics against your robot.
"""

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from nav2_common.launch import RewrittenYaml

HERE = os.path.dirname(os.path.abspath(__file__))
MAP = os.path.join(HERE, "..", "{map_yaml}")
ROBOT_RADIUS = {radius}
START = {start}  # x, y, yaw [rad] in the map frame


def generate_launch_description():
    bringup = get_package_share_directory("nav2_bringup")
    use_sim_time = LaunchConfiguration("use_sim_time")
    params = RewrittenYaml(
        source_file=os.path.join(bringup, "params", "nav2_params.yaml"),
        param_rewrites={{
            # a bare key is rewritten only where the file has it; a dotted path is also added when missing
            # (checked with nav2_bringup in ros:jazzy). The map goes in as bringup's `map` argument.
            "use_sim_time": use_sim_time,
            "robot_radius": str(ROBOT_RADIUS),
            "inflation_radius": str(round(ROBOT_RADIUS + 0.25, 3)),
            "amcl.ros__parameters.set_initial_pose": "True",
            "amcl.ros__parameters.initial_pose.x": str(START[0]),
            "amcl.ros__parameters.initial_pose.y": str(START[1]),
            "amcl.ros__parameters.initial_pose.yaw": str(START[2]),
        }},
        convert_types=True,
    )
    return LaunchDescription([
        DeclareLaunchArgument("use_sim_time", default_value="true"),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(bringup, "launch", "bringup_launch.py")),
            launch_arguments={{"map": MAP, "params_file": params, "use_sim_time": use_sim_time}}.items(),
        ),
    ])
'''

RUN_GOALS = '''"""Drive to each goal of goals.yaml with Nav2 and print how it went (made by agentic-sim-world-gen nav_map).

    python3 run_goals.py [goal id ...]

Needs Nav2 running (launch.py) and nav2_simple_commander. Goals are driven in turn from where the robot is.
"""

import math
import os
import sys

import rclpy
import yaml
from geometry_msgs.msg import PoseStamped
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult

HERE = os.path.dirname(os.path.abspath(__file__))


def pose(nav, p):
    out = PoseStamped()
    out.header.frame_id = "map"
    out.header.stamp = nav.get_clock().now().to_msg()
    out.pose.position.x, out.pose.position.y = float(p["x"]), float(p["y"])
    yaw = math.radians(p["yaw_deg"])
    out.pose.orientation.z, out.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
    return out


def main():
    with open(os.path.join(HERE, "goals.yaml")) as f:
        data = yaml.safe_load(f)
    every = data.get("goals") or []
    want = set(sys.argv[1:])
    if unknown := want - {{g["id"] for g in every}}:
        print("no such goal: " + ", ".join(sorted(unknown)), file=sys.stderr)
    goals = [g for g in every if not want or g["id"] in want]
    if not goals:
        sys.exit("no goals to drive to")
    rclpy.init()
    nav = BasicNavigator()
    nav.setInitialPose(pose(nav, data["starts"][0]))
    nav.waitUntilNav2Active()
    results = []
    for g in goals:
        nav.goToPose(pose(nav, g))
        while not nav.isTaskComplete():
            pass
        r = nav.getResult()
        results.append((g["id"], r == TaskResult.SUCCEEDED))
        print(f"{{g['id']}}: {{r}}", flush=True)
    print(f"{{sum(ok for _, ok in results)}}/{{len(results)}} reached")
    nav.lifecycleShutdown()
    rclpy.shutdown()


if __name__ == "__main__":
    main()
'''


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def places(ps: dict[str, Any], ground_z: Callable[[Pt], float] = lambda p: 0.0) -> list[dict[str, Any]]:
    """Named places for nav/places.json: the starts and the reachable goals of `poses()`, without paths.
    `name` is unique and matches ^[a-z][a-z0-9_]*$ (a ROS-friendly name); `label` is for people;
    `z` is the floor's height there (a raised floor or a curb)."""
    rows: list[tuple[str, dict[str, Any]]] = [("start", s) for s in ps["starts"]]
    rows += [(g["kind"], g) for g in ps["goals"] if not ("path" in g and g["path"] is None)]
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    for n, (kind, p) in enumerate(rows, 1):
        base = _slug(p["id"])
        if kind == "start":
            base = "start_" + base if base else "start"
        if not base or not base[0].isalpha():
            base = f"place_{n}" if not base else "p_" + base
        name, k = base, 2
        while name in used:
            name, k = f"{base}_{k}", k + 1
        used.add(name)
        label = p.get("name") if kind == "zone" else p.get("query") if kind == "object" else None
        out.append({"name": name, "id": p["id"], "kind": kind, "of": p.get("of"), "label": label or p["id"],
                    "x": p["x"], "y": p["y"], "z": round(ground_z((p["x"], p["y"])), 4), "yaw_deg": p["yaw_deg"]})
    return out


def write_places(ps: dict[str, Any], robot: Robot, out_dir: Path, ground_z: Callable[[Pt], float]) -> dict[str, str]:
    """out_dir/places.json and out_dir/robot.json: what a ROS 2 side reads, without Nav2-specific content."""
    pj, rj = out_dir / "places.json", out_dir / "robot.json"
    pj.write_text(json.dumps({"format_version": NAV_FORMAT_VERSION, "frame": ps["frame"], "places": places(ps, ground_z)},
                             ensure_ascii=False, indent=1))
    rj.write_text(json.dumps({"format_version": NAV_FORMAT_VERSION, "shape": "circle", "radius": robot.radius,
                              "height": robot.height, "min_height": robot.min_height, "step": robot.step}, indent=1))
    return {"places": str(pj), "robot": str(rj)}


def write_nav2(ps: dict[str, Any], out_dir: Path, map_yaml: str = "map.yaml") -> dict[str, str]:
    """out_dir/goals.json, and with a start out_dir/nav2/{launch.py, run_goals.py, goals.yaml} (without one, an old
    nav2/ and goals.png are removed: they would drive to poses of an earlier layout)."""
    import shutil

    d = out_dir / "nav2"
    js = out_dir / "goals.json"
    js.write_text(json.dumps({"format_version": NAV_FORMAT_VERSION, **ps}, ensure_ascii=False, indent=1))
    if not ps["starts"]:
        shutil.rmtree(d, ignore_errors=True)
        (out_dir / "goals.png").unlink(missing_ok=True)
        return {"goals": str(js)}
    d.mkdir(parents=True, exist_ok=True)
    keep = ("id", "x", "y", "yaw_deg", "kind", "of", "path_m")

    def row(p: dict[str, Any]) -> str:  # a YAML flow mapping; JSON strings and numbers are YAML too
        return "  - {" + ", ".join(f"{k}: {json.dumps(p[k], ensure_ascii=False)}" for k in keep if k in p) + "}\n"

    gy = d / "goals.yaml"
    gy.write_text("# start / goal poses in the map frame (yaw_deg: counter-clockwise from +x), agentic-sim-world-gen\n"
                  f"format_version: {NAV_FORMAT_VERSION}\nframe: map\nstarts:\n" + "".join(row(s) for s in ps["starts"])
                  + "goals:" + ("\n" + "".join(rows) if (rows := [row(g) for g in ps["goals"]
                                                                if not ("path" in g and g["path"] is None)]) else " []\n"))
    s0 = ps["starts"][0]
    start = (s0["x"], s0["y"], round(math.radians(s0["yaw_deg"]), 4))
    launch = d / "launch.py"
    launch.write_text(LAUNCH.format(map_yaml=map_yaml, radius=ps["robot_radius"], start=start))
    run = d / "run_goals.py"
    run.write_text(RUN_GOALS.format())
    return {"goals": str(js), "goals_yaml": str(gy), "launch": str(launch), "run_goals": str(run)}
