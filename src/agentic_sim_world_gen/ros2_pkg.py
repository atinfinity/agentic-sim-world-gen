"""A ROS 2 package for a scene with a robot: bringup launch, Nav2 parameters, map, rviz config.

Pure rendering: render() returns {relative path: bytes} and write() puts them on disk whole or not at all.
What goes in is read by agentic_sim_world_gen.service.ros2_pkg (nav/map.*, ros/robot.json). The package is ament_cmake
with install(DIRECTORY) only; the Nav2 parameters and the rviz config are templates in data/ros2/ whose
`@NAME@` tokens are replaced with str.replace (no yaml library is needed), and the result must have no `@NAME@` token left.
"""

from __future__ import annotations

import math
import os
import re
import shutil
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from agentic_sim_world_gen import atomic, nav

DATA = Path(__file__).resolve().parent / "data" / "ros2"
ROS_RUN = Path(__file__).resolve().parents[2] / "scripts" / "isaac" / "ros_run.py"
FORMAT_VERSION = 1

# per robot model: what the Nav2 parameters need that ROBOTS (usd/robot.py) does not say
NAV2: dict[str, dict[str, float]] = {
    # inflation_radius [m]: about 3x the robot radius. max_speed [m/s]: the real robot's (ROBOTIS e-Manual)
    "turtlebot3_burger": {"inflation_radius": 0.3, "max_speed": 0.22},
    "nova_carter": {"inflation_radius": 1.0},  # [m]; 3x its radius (0.66) would close most doorways
    "ridgeback_franka": {"inflation_radius": 1.0},
    "iw_hub": {"inflation_radius": 1.2},  # [m]; covers its radius (1.09)
}

TEMPLATE_SPEED = 0.5  # [m/s] vx_max and the velocity smoother's limits in nav2_params.jazzy.yaml

_NAME = re.compile(r"[a-z][a-z0-9_]*")
_TOKEN = re.compile(r"@[A-Z][A-Z0-9_]*@")
_MAINTAINER = re.compile(r"\s*([^<>]*?)\s*<\s*([^<>\s@]+@[^<>\s@]+\.[^<>\s@]+)\s*>\s*")
DEFAULT_MAINTAINER = ("agentic-sim-world-gen", "maintainer@example.com")  # placeholder; pass --maintainer for a real one


def parse_maintainer(text: str) -> tuple[str, str]:
    """`Name <email>` -> (name, email). ValueError if it is not that form (the email only needs to look like x@y.z)."""
    m = _MAINTAINER.fullmatch(text)
    if not m or not m.group(1):
        raise ValueError(f"maintainer must look like 'Name <email>' (e.g. 'Jane Doe <jane@example.com>'), got {text!r}")
    return m.group(1), m.group(2)


def normalize_name(name: str) -> str:
    """A ROS 2 package name: [a-z][a-z0-9_]*. Lower case, everything else becomes `_` (runs merge, ends trimmed);
    a name that starts with a digit gets `world_` in front, a name with nothing left is `world`."""
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not s:
        return "world"
    return f"world_{s}" if s[0].isdigit() else s


def _num(v: float) -> str:
    return repr(round(float(v), 4))


def _fill(text: str, tokens: dict[str, str], what: str) -> str:
    for k, v in tokens.items():
        text = text.replace(f"@{k}@", v)
    left = sorted(set(_TOKEN.findall(text)))
    if left:
        raise ValueError(f"{what}: tokens left after the replacement: {', '.join(left)}")
    return text


# Costmap filter masks: nav/<stem>.{pgm,yaml} written by agentic_sim_world_gen.nav.write_masks, in FILTERS order.
# type: costmap_filter_info_server's filter type (0 keepout, 2 speed limit in m/s); value = base + multiplier * mask.
# layer: the filter goes in `plugins:` before inflation_layer, not in `filters:`. Jazzy applies `filters:` to the
# combined costmap after inflation, so a keepout there is not inflated: the planner then hugs its edge and the
# controller stalls at its corners. As a layer it is inflated like a wall.
FILTERS: dict[str, dict[str, Any]] = {
    "keepout": {"stem": "keepout_mask", "plugin": "nav2_costmap_2d::KeepoutFilter", "type": 0, "multiplier": 1.0,
                "costmaps": ("local", "global"), "layer": True},
    "speed": {"stem": "speed_mask", "plugin": "nav2_costmap_2d::SpeedFilter", "type": 2, "multiplier": 0.01,
              "costmaps": ("global",), "layer": False},
}
SPEED_LIMIT_TOPIC = "/speed_limit"  # controller_server's speed_limit_topic default ("speed_limit") resolves to it
_PLUGINS_LINE = {"local": '      plugins: ["voxel_layer", "inflation_layer"]\n',
                 "global": '      plugins: ["static_layer", "obstacle_layer", "inflation_layer"]\n'}


def mask_filters(map_dir: str | Path) -> list[str]:
    """The filters whose mask (pgm and yaml) is in map_dir (nav/), in FILTERS order."""
    map_dir = Path(map_dir)
    return [k for k, f in FILTERS.items()
            if (map_dir / f"{f['stem']}.pgm").is_file() and (map_dir / f"{f['stem']}.yaml").is_file()]


def _filter_params(costmap: str, filters: list[str]) -> tuple[str, str]:
    """One costmap's plugins line and the lines after it: the `filters:` line and the filters' blocks.
    Without filters, the template's line and ""."""
    line = _PLUGINS_LINE[costmap]
    names = [k for k in filters if costmap in FILTERS[k]["costmaps"]]
    layers = [f'"{k}_filter"' for k in names if FILTERS[k]["layer"]]
    plugins = line.replace('"inflation_layer"', ", ".join([*layers, '"inflation_layer"']))
    others = [f'"{k}_filter"' for k in names if not FILTERS[k]["layer"]]
    out = "      filters: [" + ", ".join(others) + "]\n" if others else ""
    for k in names:
        out += (f"      {k}_filter:\n        plugin: \"{FILTERS[k]['plugin']}\"\n        enabled: True\n"
                f"        filter_info_topic: \"/{k}_filter_info\"\n")
        if k == "speed":
            out += f"        speed_limit_topic: \"{SPEED_LIMIT_TOPIC}\"\n"
    return plugins, out


def _use_footprint(text: str, points: list[list[float]]) -> str:
    """The costmaps with the robot's polygon in place of robot_radius, and MPPI checking it at each heading."""
    fp = "[" + ", ".join(f"[{_num(x)}, {_num(y)}]" for x, y in points) + "]"
    text, n = re.subn(r"^( +)robot_radius: .*$", rf'\1footprint: "{fp}"', text, flags=re.MULTILINE)
    text, m = re.subn(r"^( +consider_footprint: )false$", r"\1true", text, flags=re.MULTILINE)
    if (n, m) != (2, 1):
        raise ValueError(f"nav2_params: robot_radius is in the template {n} times (2) and consider_footprint {m} (1)")
    return text


def max_speed(robot: dict[str, Any]) -> float:
    """The forward limit [m/s] of the robot's Nav2 parameters: robot.json's max_speed, else the model's in NAV2, and
    never above the template's."""
    v = robot.get("max_speed") or NAV2.get(robot["model"], {}).get("max_speed") or TEMPLATE_SPEED
    return min(TEMPLATE_SPEED, float(v))


def _limit_speed(text: str, v: float) -> str:
    """MPPI and the velocity smoother with at most v [m/s] forward and backward; a limit that is lower already stays."""
    def cap(m: re.Match[str]) -> str:
        x = float(m[2])
        return m[1] + (m[2] if abs(x) <= v else _num(math.copysign(v, x)))

    text, n = re.subn(r"^( +(?:vx_max: |vx_min: |max_velocity: \[|min_velocity: \[))(-?[\d.]+)", cap, text, flags=re.MULTILINE)
    if n != 4:
        raise ValueError(f"nav2_params: {n} forward speed limits are in the template (4)")
    return text


def bad_max_speed(robot: dict[str, Any]) -> str | None:
    """What is wrong with max_speed of a robot.json (people add it by hand), or None."""
    top = robot.get("max_speed")
    if top is None or (isinstance(top, (int, float)) and not isinstance(top, bool) and 0 < top < float("inf")):
        return None
    return f"max_speed in ros/robot.json must be a positive number in m/s, not {top!r}"


def nav2_params(robot: dict[str, Any], filters: list[str] | tuple[str, ...] = ()) -> str:
    """params/nav2_params.yaml: the Jazzy parameters with the robot's radius (or its footprint, if robot.json has one), frames,
    scan topic, start pose and maximum speed (max_speed).
    `filters` (mask_filters) adds the costmap filters to the costmaps (see FILTERS' layer); none leaves the template
    as is. For a robot of robot.json's "others" (other_robot), the topics that the template has at the root are under its name."""
    p, fr = robot["pose"], robot["frames"]
    radius = float(robot["radius"])
    lidar = robot.get("lidar") or {}
    inflation = NAV2.get(robot["model"], {}).get("inflation_radius", round(3 * radius, 3))
    tokens = {
        "USE_SIM_TIME": "true", "ROBOT_RADIUS": _num(radius), "INFLATION_RADIUS": _num(inflation),
        "INITIAL_X": _num(p["x"]), "INITIAL_Y": _num(p["y"]), "INITIAL_YAW": _num(math.radians(p["yaw_deg"])),
        "BASE_FRAME": fr["base_link"], "ODOM_FRAME": fr["odom"], "MAP_FRAME": "map",
        "SCAN_FRAME": fr["base_scan"], "SCAN_TOPIC": robot["topics"]["scan"],
        "SCAN_RANGE_MIN": _num(lidar.get("range_min", 0.0)), "SCAN_RANGE_MAX": _num(min(20.0, lidar.get("range_max", 20.0))),
    }
    text = _fill((DATA / "nav2_params.jazzy.yaml").read_text(encoding="utf-8"), tokens, "nav2_params")
    if robot.get("footprint"):
        text = _use_footprint(text, robot["footprint"])
    text = _limit_speed(text, max_speed(robot))
    for costmap, line in _PLUGINS_LINE.items():
        plugins, add = _filter_params(costmap, list(filters))
        if plugins != line or add:
            if text.count(line) != 1:
                raise ValueError(f"nav2_params: the {costmap} costmap's plugins line is not in the template once")
            text = text.replace(line, plugins + add)
    if ns := robot.get("name"):
        for topic, n in (("/odom", 1), ("/local_costmap/published_footprint", 1), (SPEED_LIMIT_TOPIC, int("speed" in filters))):
            text, got = re.subn(rf'(: "?){topic}("?)$', rf"\1/{ns}{topic}\2", text, flags=re.MULTILINE)
            if got != n:
                raise ValueError(f"nav2_params: {topic} is in the template {got} times ({n})")
    return text


def other_robot(robot: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    """An entry of robot.json's "others" as a robot.json of its own: the first robot's, with its name, pose and topics."""
    return {**{k: v for k, v in robot.items() if k not in ("others", "camera")}, **other}


# The map pane of world.rviz (1400 x 900 window minus the Displays panel and toolbars), in pixels.
RVIZ_VIEW_PX = (925, 810)


def _map_yaml(text: str) -> dict[str, Any]:
    """resolution and origin of a map_server map.yaml."""
    meta = nav.read_yaml(text)
    if "resolution" not in meta or len(meta.get("origin", [])) < 2:
        raise ValueError("map.yaml has no resolution or origin")
    return {"resolution": float(meta["resolution"]), "origin": [float(v) for v in meta["origin"]]}


def map_view(map_dir: str | Path) -> tuple[float, float, float]:
    """(x, y, scale) of a top-down view that shows the whole map: its center in the map frame and pixels per meter
    so the map fills 85 % of the rviz map pane."""
    map_dir = Path(map_dir)
    meta = _map_yaml((map_dir / "map.yaml").read_text(encoding="utf-8"))
    lines = (map_dir / "map.pgm").read_bytes()[:256].split(b"\n")
    head = [t for ln in lines[:4] if not ln.startswith(b"#") for t in ln.split()]  # P5 <width> <height> <maxval>
    w_px, h_px = int(head[1]), int(head[2])
    res, (ox, oy) = float(meta["resolution"]), meta["origin"][:2]
    w, h = w_px * res, h_px * res
    scale = 0.85 * min(RVIZ_VIEW_PX[0] / w, RVIZ_VIEW_PX[1] / h)
    return ox + w / 2, oy + h / 2, scale


def _camera_display(robot: dict[str, Any]) -> str:
    """An rviz Image display of the camera's color topic (robot.json "camera"), or "" without a camera."""
    cam = robot.get("camera")
    topic = cam.get("topics", {}).get("image") if isinstance(cam, dict) else None
    if not isinstance(topic, str) or not topic:
        return ""
    return f"""    - Class: rviz_default_plugins/Image
      Enabled: true
      Max Value: 1
      Median window: 5
      Min Value: 0
      Name: Camera
      Normalize Range: true
      Topic:
        Depth: 5
        Durability Policy: Volatile
        History Policy: Keep Last
        Reliability Policy: Best Effort
        Value: "{topic}"
      Value: true"""


def rviz_config(robot: dict[str, Any], map_dir: str | Path | None = None) -> str:
    """rviz/world.rviz with the robot's scan topic (and its camera image, if it has a camera); with `map_dir`, the
    view is centered on the map and fits it."""
    x, y, scale = map_view(map_dir) if map_dir is not None else (0.0, 0.0, 40.0)
    tokens = {"SCAN_TOPIC": robot["topics"]["scan"], "VIEW_X": _num(x), "VIEW_Y": _num(y), "VIEW_SCALE": _num(scale),
              "CAMERA_DISPLAY": _camera_display(robot)}
    return _fill((DATA / "world.rviz").read_text(encoding="utf-8"), tokens, "world.rviz")


def package_xml(name: str, model: str, maintainer: tuple[str, str] = DEFAULT_MAINTAINER, filters: bool = False,
                building: bool = False) -> str:
    who, email = maintainer
    more = "  <exec_depend>nav2_map_server</exec_depend>\n  <exec_depend>nav2_lifecycle_manager</exec_depend>\n" if filters else ""
    if building:
        more += "  <exec_depend>nav2_simple_commander</exec_depend>\n  <exec_depend>std_srvs</exec_depend>\n"
    return f"""<?xml version="1.0"?>
<package format="3">
  <name>{name}</name>
  <version>0.1.0</version>
  <description>Bringup (Isaac Sim, Nav2, rviz2) for an agentic-sim-world-gen scene with a {model}. Generated by `agentic-sim-world-gen ros2-pkg`; do not edit.</description>
  <maintainer email={quoteattr(email)}>{escape(who)}</maintainer>
  <license>Apache-2.0</license>
  <buildtool_depend>ament_cmake</buildtool_depend>
  <exec_depend>launch</exec_depend>
  <exec_depend>launch_ros</exec_depend>
  <exec_depend>tf2_ros</exec_depend>
  <exec_depend>nav2_bringup</exec_depend>
  <exec_depend>nav2_common</exec_depend>
  <exec_depend>nav2_loopback_sim</exec_depend>
  <exec_depend>slam_toolbox</exec_depend>
  <exec_depend>rviz2</exec_depend>
{more}  <export>
    <build_type>ament_cmake</build_type>
  </export>
</package>
"""


def cmake_lists(name: str, building: bool = False) -> str:
    tool = "install(PROGRAMS scripts/go_to_floor.py DESTINATION lib/${PROJECT_NAME})\n" if building else ""
    data = "agentic_sim_world_gen.json building.json" if building else "agentic_sim_world_gen.json"
    return f"""cmake_minimum_required(VERSION 3.8)
project({name})
find_package(ament_cmake REQUIRED)
install(DIRECTORY launch maps params rviz isaac DESTINATION share/${{PROJECT_NAME}})
install(FILES {data} DESTINATION share/${{PROJECT_NAME}})
{tool}ament_package()
"""


_LAUNCH = '''"""Bringup for @NAME@ (generated by `agentic-sim-world-gen ros2-pkg`; do not edit).

sim:=true   start Isaac Sim (ros_run.py on <scene_dir>/ros/robot.usda) with a clean environment: no ROS_DISTRO,
            AMENT_PREFIX_PATH or PYTHONPATH, LD_LIBRARY_PATH = the bundled Jazzy libraries only
sim:=false  Isaac runs elsewhere (a host with the same ROS_DOMAIN_ID, or by hand with ros_run.py)
nav2:=true  Nav2 with AMCL on the map; nav2:=false a static map -> odom at the robot's start pose
slam:=true  slam_toolbox makes the map (and map -> odom) instead of AMCL / the static transform. The map frame then has its
            origin at the robot's start, not the scene's (so the scene's costmap filter masks are off); save the map with
            Nav2's map_saver_cli; `agentic-sim-world-gen slam-eval` scores it
rviz:=true  rviz2 with the bundled config
loopback:=true  no simulator at all: nav2_loopback_sim moves the robot exactly as commanded and draws /scan from the map.
            No physics, no GPU and no localization error; Isaac Sim and AMCL are not started
"""

import os
from pathlib import Path

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    ExecuteProcess,
    IncludeLaunchDescription,
    LogInfo,
    OpaqueFunction,
    RegisterEventHandler,
    SetEnvironmentVariable,
    Shutdown,
)
from launch.conditions import IfCondition
from launch.event_handlers import OnProcessExit
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare

SCENE_DIR = @SCENE_DIR@
START = @START@  # x, y, z [m], yaw [rad] of the robot in the map = map -> odom (odom starts at the robot)
ISAAC_ENV_DROP = ("ROS_DISTRO", "ROS_VERSION", "ROS_PYTHON_VERSION", "AMENT_PREFIX_PATH", "AMENT_CURRENT_PREFIX",
                  "COLCON_PREFIX_PATH", "CMAKE_PREFIX_PATH", "PYTHONPATH", "LD_LIBRARY_PATH",
                  "ROS_AUTOMATIC_DISCOVERY_RANGE", "ROS_LOCALHOST_ONLY")
SHARE = Path(get_package_share_directory("@NAME@"))


def _jazzy_lib(isaac_python: str) -> str:
    """The Jazzy libraries bundled with the pip Isaac Sim whose python this is (<venv>/bin/python)."""
    venv = Path(isaac_python).parent.parent
    for lib in sorted(venv.glob("lib/python3.*/site-packages/isaacsim/exts/isaacsim.ros2.core/jazzy/lib")):
        return str(lib)
    return ""


def _sim(context):
    if not _on(context, "sim") or _on(context, "loopback"):
        return []
    py = LaunchConfiguration("isaac_python").perform(context)
    if not py:  # there is no `python` to fall back to on ros:jazzy (Ubuntu 24.04)
        why = "sim:=true needs isaac_python:=<the pip Isaac Sim venv>/bin/python (or sim:=false to run Isaac Sim elsewhere)"
        return [LogInfo(msg=why), Shutdown(reason=why)]
    scene = Path(LaunchConfiguration("scene_dir").perform(context))
    usd = scene / "ros" / "robot.usda"
    if not usd.exists():
        return [LogInfo(msg=f"{usd} not found: run `agentic-sim-world-gen add-robot` first, or pass scene_dir:=; "
                            "to run Isaac Sim elsewhere pass sim:=false")]
    env = {k: v for k, v in os.environ.items() if k not in ISAAC_ENV_DROP}
    env.update(OMNI_KIT_ACCEPT_EULA="YES", RMW_IMPLEMENTATION="rmw_fastrtps_cpp", FASTDDS_BUILTIN_TRANSPORTS="UDPv4")
    lib = _jazzy_lib(py)
    if lib:
        env["LD_LIBRARY_PATH"] = lib
    cmd = [py, str(SHARE / "isaac" / "ros_run.py"), str(usd), "--seconds", LaunchConfiguration("seconds").perform(context),
           "--hang-seconds", LaunchConfiguration("hang_seconds").perform(context)]
    if _on(context, "optics"):
        cmd += ["--optics", "--glass-seen-deg", LaunchConfiguration("glass_seen_deg").perform(context)]
    if LaunchConfiguration("door_range").perform(context) != "3":
        cmd += ["--door-range", LaunchConfiguration("door_range").perform(context)]
    if LaunchConfiguration("people").perform(context) != "0":
        cmd += ["--people", LaunchConfiguration("people").perform(context),
                "--people-seed", LaunchConfiguration("people_seed").perform(context)]
    worse = [(o, LaunchConfiguration(a).perform(context)) for o, a in (("--scan-drop", "scan_drop"), ("--odom-drift", "odom_drift"))]
    if any(v != "0" for _, v in worse):
        cmd += [s for o, v in worse for s in (o, v)] + ["--sensor-seed", LaunchConfiguration("sensor_seed").perform(context)]
    if _on(context, "simulation_interfaces"):
        cmd += ["--simulation-interfaces"]
    if _on(context, "cpu"):
        cmd += ["--cpu"]
    isaac = ExecuteProcess(cmd=cmd, env=env, output="screen", name="isaac_sim")
    # Isaac ended (seconds:= ran out, or it failed): end the launch too, Nav2 and rviz2 have nothing to drive
    return [isaac, RegisterEventHandler(OnProcessExit(target_action=isaac,
                                                      on_exit=[Shutdown(reason="Isaac Sim exited")]))]


def _on(context, name):
    return LaunchConfiguration(name).perform(context).lower() in ("true", "1")


def _then(step, actions):
    """actions when the process step has done its work; the launch ends when it failed. Nothing starts during a shutdown
    (Ctrl-C): launch would wait for it for ever."""
    def on_exit(event, context):
        if context.is_shutdown:
            return []
        if event.returncode != 0:
            return [Shutdown(reason=f"{event.process_name} failed (exit code {event.returncode})")]
        return actions
    return RegisterEventHandler(OnProcessExit(target_action=step, on_exit=on_exit))


def _needed(node, name):
    """End the launch with the node: the others would wait for it for ever."""
    return RegisterEventHandler(OnProcessExit(target_action=node, on_exit=lambda _, context: (
        [] if context.is_shutdown else [Shutdown(reason=f"{name} exited")])))


def _loopback(params, nav2):
    """map_server and nav2_loopback_sim in place of a simulator and a localization. The loopback simulator asks for the
    map once, when it starts, so it starts when /map is out; it stands still until loopback_pose.py gives it START.
    nav2 (actions) comes last: its costmaps give up when odom -> base is not there in time, and Nav2 stays down."""
    x, y, _, yaw = START
    pose = ExecuteProcess(name="loopback_pose", output="screen", cmd=[
        "python3", str(SHARE / "launch" / "loopback_pose.py"), str(x), str(y), str(yaw), "@ODOM_FRAME@"])
    wait = ExecuteProcess(name="wait_for_map", output="log", cmd=[
        "ros2", "topic", "echo", "--once", "--qos-durability", "transient_local", "--qos-reliability", "reliable",
        "--field", "info", "/map", "nav_msgs/msg/OccupancyGrid"])
    map_server = Node(package="nav2_map_server", executable="map_server", name="map_server", output="screen",
                      parameters=[params, {"yaml_filename": str(SHARE / "maps" / "map.yaml")}])
    manager = Node(package="nav2_lifecycle_manager", executable="lifecycle_manager", name="lifecycle_manager_map_server",
                   output="screen", parameters=[{"autostart": True, "node_names": ["map_server"]}])
    # scan_frame_id: it looks base -> scan up only until it gets the start pose and draws no hits ever after when that
    # failed; the base frame itself comes from the simulator, so that lookup does not wait for another node.
    sim = Node(package="nav2_loopback_sim", executable="loopback_simulator", name="loopback_simulator", output="screen",
               parameters=[params, {"scan_frame_id": "@BASE_FRAME@"}],
               remappings=[("scan", "@SCAN_TOPIC@"), ("odom", "@ODOM_TOPIC@"), ("cmd_vel", "@CMD_VEL_TOPIC@")])
    # Nav2 is one process of about ten nodes. On a busy computer Fast DDS 2.14 can stop all of them for good: each waits for
    # one of a fixed number of send buffers, and who holds them waits for the others. Let it make more when they run out.
    profile = "FASTRTPS_DEFAULT_PROFILES_FILE"
    dds = [] if os.environ.get(profile) else [SetEnvironmentVariable(profile, str(SHARE / "params" / "fastdds.xml"))]
    return [
        *dds, _needed(map_server, "map_server"), _needed(manager, "lifecycle_manager_map_server"),
        _needed(sim, "loopback_simulator"), _then(wait, [sim, pose]), _then(pose, nav2),
        map_server, manager, wait,
    ]


def _localization(context):
    """Nav2 with AMCL or slam_toolbox; without Nav2, slam_toolbox alone or a static map -> odom. With loopback:=true
    the loopback simulator gives map -> odom."""
    params, slam = str(SHARE / "params" / "nav2_params.yaml"), _on(context, "slam")
    if _on(context, "loopback"):
        if slam:
            why = "loopback:=true draws /scan from the scene's map, there is nothing to map: leave slam:=true out"
            return [LogInfo(msg=why), Shutdown(reason=why)]
        # The system's clock for every node. The loopback simulator's /clock is that same time, but a node on
        # use_sim_time starts at 0 and jumps there with the first message: a costmap that is waiting for the
        # robot's tf then takes its 60 s for over, and Nav2 stays down.
        from nav2_common.launch import RewrittenYaml
        params = RewrittenYaml(source_file=params, param_rewrites={"use_sim_time": "false"}).perform(context)
        nav2 = [IncludeLaunchDescription(
            PythonLaunchDescriptionSource(PathJoinSubstitution(
                [FindPackageShare("nav2_bringup"), "launch", "bringup_launch.py"])),
            launch_arguments={"params_file": params, "slam": "False", "use_localization": "False",
                              "use_sim_time": "false", "autostart": "true"}.items())]
        return _loopback(params, nav2 if _on(context, "nav2") else [])
    if _on(context, "nav2"):
        return [IncludeLaunchDescription(
            PythonLaunchDescriptionSource(PathJoinSubstitution(
                [FindPackageShare("nav2_bringup"), "launch", "bringup_launch.py"])),
            launch_arguments={"map": str(SHARE / "maps" / "map.yaml"), "params_file": params, "slam": str(slam),
                              "use_sim_time": "true", "autostart": "true"}.items())]
    if slam:
        return [IncludeLaunchDescription(
            PythonLaunchDescriptionSource(PathJoinSubstitution(
                [FindPackageShare("slam_toolbox"), "launch", "online_sync_launch.py"])),
            launch_arguments={"slam_params_file": params, "use_sim_time": "true"}.items())]
    x, y, z, yaw = START
    return [Node(package="tf2_ros", executable="static_transform_publisher", name="map_to_odom",
                 arguments=["--x", str(x), "--y", str(y), "--z", str(z), "--yaw", str(yaw),
                            "--frame-id", "map", "--child-frame-id", "@ODOM_FRAME@"],
                 parameters=[{"use_sim_time": True}])]


@OTHERS_DEF@def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("sim", default_value="true", description="start Isaac Sim (ros_run.py)"),
        DeclareLaunchArgument("nav2", default_value="true", description="Nav2 + AMCL; false: static map->odom"),
        DeclareLaunchArgument("slam", default_value="false",
                              description="make the map with slam_toolbox instead of localizing on the scene's map"),
        DeclareLaunchArgument("loopback", default_value="false",
                              description="nav2_loopback_sim instead of Isaac Sim and AMCL (no physics, no GPU)"),
        DeclareLaunchArgument("rviz", default_value="false", description="start rviz2"),
        DeclareLaunchArgument("isaac_python", default_value="",
                              description="the pip Isaac Sim's python (<venv>/bin/python); needed by sim:=true"),
        DeclareLaunchArgument("scene_dir", default_value=SCENE_DIR, description="the agentic-sim-world-gen scene folder"),
        DeclareLaunchArgument("seconds", default_value="0", description="Isaac run time in seconds (0: until stopped)"),
        DeclareLaunchArgument("hang_seconds", default_value="300",
                              description="end when one update of Isaac Sim takes longer than this [s] (0: never)"),
        DeclareLaunchArgument("optics", default_value="false",
                              description="/scan passes through glass and is reflected by mirrors (ros_run.py --optics)"),
        DeclareLaunchArgument("glass_seen_deg", default_value="0",
                              description="with optics:=true, glass is still seen within this angle of its normal [deg]"),
        DeclareLaunchArgument("door_range", default_value="3",
                              description="automatic doors open while a robot is this near [m]; keep it above Nav2's "
                                          "obstacle_max_range (0: only when the door's own sensor sees something)"),
        DeclareLaunchArgument("people", default_value="0",
                              description="this many people walk about in Isaac Sim (the scene's spec needs actors: true)"),
        DeclareLaunchArgument("people_seed", default_value="0", description="where the people go"),
        DeclareLaunchArgument("scan_drop", default_value="0",
                              description="this share (0 to 1) of the rays of every /scan is lost (ros_run.py --scan-drop)"),
        DeclareLaunchArgument("odom_drift", default_value="0",
                              description="/odom and /tf are wrong by this share (0 to 1) of the way driven and turned; the true "
                                          "pose is on /ground_truth/odom (ros_run.py --odom-drift)"),
        DeclareLaunchArgument("sensor_seed", default_value="0", description="which rays are lost, which way /odom drifts"),
        DeclareLaunchArgument("simulation_interfaces", default_value="false",
                              description="the standard simulation_interfaces services: load a world, add an object, reset, ... "
                                          "(ros_run.py --simulation-interfaces)"),
        DeclareLaunchArgument("cpu", default_value="false",
                              description="PhysX on the CPU: a robot that pulls at furniture needs it (ros_run.py --cpu)"),
        OpaqueFunction(function=_sim),
        OpaqueFunction(function=_localization),
        Node(package="rviz2", executable="rviz2", name="rviz2", arguments=["-d", str(SHARE / "rviz" / "world.rviz")],
             parameters=[{"use_sim_time": True}], output="screen", condition=IfCondition(LaunchConfiguration("rviz"))),
@OTHERS@@FILTERS@    ])
'''

_FASTDDS = """<?xml version="1.0" encoding="UTF-8"?>
<!-- bringup.launch.py loopback:=true: Fast DDS makes another send buffer when none is free, instead of waiting for one -->
<dds xmlns="http://www.eprosima.com/XMLSchemas/fastRTPS_Profiles">
  <profiles>
    <participant profile_name="default_participant" is_default_profile="true">
      <rtps>
        <allocation>
          <send_buffers>
            <preallocated_number>0</preallocated_number>
            <dynamic>true</dynamic>
          </send_buffers>
        </allocation>
      </rtps>
    </participant>
  </profiles>
</dds>
"""


_LOOPBACK_POSE = '''"""Give nav2_loopback_sim its start pose: loopback_pose.py X Y YAW ODOM_FRAME (bringup.launch.py loopback:=true;
generated by `agentic-sim-world-gen ros2-pkg`, do not edit).

A pose sent before the simulator has discovered this node is lost, and one sent after the robot has moved puts it back:
so it is sent again only until the simulator answers with map -> odom."""

import math
import sys

import rclpy
from geometry_msgs.msg import PoseWithCovarianceStamped
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from tf2_msgs.msg import TFMessage


def main():
    x, y, yaw = map(float, sys.argv[1:4])
    odom = sys.argv[4]
    msg = PoseWithCovarianceStamped()
    msg.header.frame_id = "map"
    msg.pose.pose.position.x, msg.pose.pose.position.y = x, y
    msg.pose.pose.orientation.z, msg.pose.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
    ticks, done = [], []

    def on_tf(tf):
        for t in tf.transforms:
            if t.child_frame_id == odom:
                done.append(t)
            elif t.header.frame_id == odom:
                ticks.append(t)

    rclpy.init()
    node = Node("loopback_pose")
    node.create_subscription(TFMessage, "/tf", on_tf, 100)
    pub = node.create_publisher(PoseWithCovarianceStamped, "/initialpose", 1)
    # 10 odom -> base at 10 Hz: the simulator is up and has had time to look its own base frame up
    timer = node.create_timer(0.2, lambda: pub.publish(msg) if len(ticks) >= 10 else None)
    try:
        while not done:
            rclpy.spin_once(node)
        timer.cancel()
        print(f"the loopback robot is at {x} {y} (yaw {yaw})", flush=True)
    except (KeyboardInterrupt, ExternalShutdownException):
        sys.exit(1)  # no pose given: Nav2 must not start


if __name__ == "__main__":
    main()
'''


# One mask server + filter info server per mask and a lifecycle manager for them, with nav2:=true; not with
# slam:=true, where the map frame is not the scene's and the masks would be in the wrong place.
_FILTERS_IF = '''        OpaqueFunction(function=lambda context: [] if _on(context, "slam") or not _on(context, "nav2") else [
'''
_FILTER_NODES = '''        Node(package="nav2_map_server", executable="map_server", name="@KEY@_filter_mask_server", output="screen",
             parameters=[{"use_sim_time": not _on(context, "loopback"),
                          "yaml_filename": str(SHARE / "maps" / "@STEM@.yaml"),
                          "topic_name": "/@KEY@_filter_mask", "frame_id": "map"}]),
        Node(package="nav2_map_server", executable="costmap_filter_info_server", name="@KEY@_filter_info_server",
             output="screen",
             parameters=[{"use_sim_time": not _on(context, "loopback"), "type": @TYPE@,
                          "filter_info_topic": "/@KEY@_filter_info",
                          "mask_topic": "/@KEY@_filter_mask", "base": 0.0, "multiplier": @MULTIPLIER@}]),
'''
_FILTER_MANAGER = '''        Node(package="nav2_lifecycle_manager", executable="lifecycle_manager", name="lifecycle_manager_costmap_filters",
             output="screen", parameters=[{"use_sim_time": not _on(context, "loopback"), "autostart": True,
                                           "node_names": @NODES@}]),
'''


def _filter_nodes(filters: list[str] | tuple[str, ...]) -> str:
    out, nodes = "", []
    for k in filters:
        f = FILTERS[k]
        out += _fill(_FILTER_NODES, {"KEY": k, "STEM": f["stem"], "TYPE": str(f["type"]),
                                     "MULTIPLIER": repr(f["multiplier"])}, "filter nodes")
        nodes += [f"{k}_filter_mask_server", f"{k}_filter_info_server"]
    if not nodes:
        return ""
    out += _fill(_FILTER_MANAGER, {"NODES": repr(nodes)}, "filter manager")
    return _FILTERS_IF + "".join("    " + ln for ln in out.splitlines(keepends=True)) + "        ]),\n"


# Nav2 of robot.json's "others": nav2_bringup under the robot's name, its tf too (the frame names are the same).
_OTHERS = '''OTHER_ROBOTS = @NAMES@  # each with its topics, tf and Nav2 under /<name>


def _other_robots(context):
    """Nav2 with AMCL for each further robot. Isaac Sim (ros_run.py) moves them all."""
    if not _on(context, "nav2"):
        return []
    if _on(context, "loopback") or _on(context, "slam"):
        return [LogInfo(msg=f"loopback:=true and slam:=true are for the first robot only: no Nav2 for {', '.join(OTHER_ROBOTS)}")]
    return [GroupAction([IncludeLaunchDescription(  # a group: the arguments stay in it
        PythonLaunchDescriptionSource(PathJoinSubstitution(
            [FindPackageShare("nav2_bringup"), "launch", "bringup_launch.py"])),
        launch_arguments={"namespace": name, "use_namespace": "true", "map": str(SHARE / "maps" / "map.yaml"),
                          "params_file": str(SHARE / "params" / f"nav2_params_{name}.yaml"), "slam": "False",
                          "use_sim_time": "true", "autostart": "true"}.items())]) for name in OTHER_ROBOTS]


'''


def launch_py(name: str, robot: dict[str, Any], scene_dir: str | Path, filters: list[str] | tuple[str, ...] = ()) -> str:
    p = robot["pose"]
    start = (float(p["x"]), float(p["y"]), 0.0, math.radians(float(p["yaw_deg"])))
    tokens = {"NAME": name, "SCENE_DIR": repr(str(scene_dir)), "ODOM_FRAME": robot["frames"]["odom"],
              "BASE_FRAME": robot["frames"]["base_link"],
              "SCAN_TOPIC": robot["topics"]["scan"], "ODOM_TOPIC": robot["topics"].get("odom", "/odom"),
              "CMD_VEL_TOPIC": robot["topics"].get("cmd_vel", "/cmd_vel"),
              "START": repr(tuple(round(v, 4) for v in start)), "FILTERS": _filter_nodes(filters)}
    others = [o["name"] for o in robot.get("others", [])]
    tokens |= {"OTHERS_DEF": _fill(_OTHERS, {"NAMES": repr(others)}, "other robots") if others else "",
               "OTHERS": "        OpaqueFunction(function=_other_robots),\n" if others else ""}
    text = _fill(_LAUNCH, tokens, "bringup.launch.py")
    return text.replace("    ExecuteProcess,\n    Include", "    ExecuteProcess,\n    GroupAction,\n    Include", 1) if others else text


def render(name: str, robot: dict[str, Any], scene_dir: str | Path, map_dir: str | Path, made_from: str | None,
           maintainer: tuple[str, str] = DEFAULT_MAINTAINER,
           building: tuple[dict[str, Any], dict[str, bytes]] | None = None) -> dict[str, bytes]:
    """Every file of the package, {path relative to the package: bytes}. `robot` is ros/robot.json, `map_dir`
    holds map.pgm and map.yaml (nav/), and the costmap filter masks if the scene has them (copied to maps/,
    started by the launch, listed in agentic_sim_world_gen.json). `building`: (building.json, the floors' maps
    {path: bytes}); map_dir is then the start floor's, its masks are left out, and scripts/go_to_floor.py is added.
    Raises ValueError if a token is left in a template."""
    import json

    map_dir = Path(map_dir)
    filters = [] if building else mask_filters(map_dir)
    info = {"format_version": FORMAT_VERSION, "scene_dir": str(scene_dir), "made_from": made_from,
            "model": robot["model"], "name": name, **({"filters": filters} if filters else {})}
    text = {
        "package.xml": package_xml(name, robot["model"], maintainer, bool(filters), bool(building)),
        "CMakeLists.txt": cmake_lists(name, bool(building)),
        "launch/bringup.launch.py": launch_py(name, robot, scene_dir, filters),
        "launch/loopback_pose.py": _LOOPBACK_POSE,
        "params/nav2_params.yaml": nav2_params(robot, filters),
        "params/fastdds.xml": _FASTDDS,
        "rviz/world.rviz": rviz_config(robot, map_dir),
        "agentic_sim_world_gen.json": json.dumps(info, ensure_ascii=False, indent=1),
    }
    for o in robot.get("others", []):
        text[f"params/nav2_params_{o['name']}.yaml"] = nav2_params(other_robot(robot, o), filters)
    files = {k: v.encode("utf-8") for k, v in text.items()}
    files["maps/map.pgm"] = (map_dir / "map.pgm").read_bytes()
    files["maps/map.yaml"] = (map_dir / "map.yaml").read_bytes()
    for k in filters:
        for ext in ("pgm", "yaml"):
            f = f"{FILTERS[k]['stem']}.{ext}"
            files[f"maps/{f}"] = (map_dir / f).read_bytes()
    if building:
        files["building.json"] = json.dumps(building[0], ensure_ascii=False, indent=1).encode("utf-8")
        files["scripts/go_to_floor.py"] = (DATA / "go_to_floor.py").read_bytes()
        files |= building[1]
    files["isaac/ros_run.py"] = ROS_RUN.read_bytes()
    return dict(sorted(files.items()))


def write(files: dict[str, bytes], dest: str | Path) -> Path:
    """Put `files` in the folder `dest`, replacing it whole: written next to it first, then swapped in, so
    nothing of an older package stays and a failure leaves the old one."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = atomic.temp_for(dest)
    old = atomic.temp_for(dest)
    try:
        for rel, data in files.items():
            f = tmp / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
            if f.parent.name == "scripts":
                f.chmod(0o755)  # colcon build --symlink-install runs this very file
        if dest.exists():
            os.replace(dest, old)
        os.replace(tmp, dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        if old.exists() and not dest.exists():
            os.replace(old, dest)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return dest
