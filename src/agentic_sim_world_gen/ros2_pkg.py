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

from agentic_sim_world_gen import atomic

DATA = Path(__file__).resolve().parent / "data" / "ros2"
ROS_RUN = Path(__file__).resolve().parents[2] / "scripts" / "isaac" / "ros_run.py"
FORMAT_VERSION = 1

# per robot model: what the Nav2 parameters need that ROBOTS (usd/robot.py) does not say
NAV2: dict[str, dict[str, float]] = {
    "turtlebot3_burger": {"inflation_radius": 0.3},  # [m]; about 3x the robot radius
    "nova_carter": {"inflation_radius": 1.0},  # [m]; 3x its radius (0.66) would close most doorways
}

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


def nav2_params(robot: dict[str, Any]) -> str:
    """params/nav2_params.yaml: the Jazzy parameters with the robot's radius, frames, scan topic and start pose."""
    p, fr = robot["pose"], robot["frames"]
    radius = float(robot["radius"])
    inflation = NAV2.get(robot["model"], {}).get("inflation_radius", round(3 * radius, 3))
    tokens = {
        "USE_SIM_TIME": "true", "ROBOT_RADIUS": _num(radius), "INFLATION_RADIUS": _num(inflation),
        "INITIAL_X": _num(p["x"]), "INITIAL_Y": _num(p["y"]), "INITIAL_YAW": _num(math.radians(p["yaw_deg"])),
        "BASE_FRAME": fr["base_link"], "ODOM_FRAME": fr["odom"], "MAP_FRAME": "map",
        "SCAN_FRAME": fr["base_scan"], "SCAN_TOPIC": robot["topics"]["scan"],
    }
    return _fill((DATA / "nav2_params.jazzy.yaml").read_text(encoding="utf-8"), tokens, "nav2_params")


# The map pane of world.rviz (1400 x 900 window minus the Displays panel and toolbars), in pixels.
RVIZ_VIEW_PX = (925, 810)


def _map_yaml(text: str) -> dict[str, Any]:
    """resolution and origin of a map_server map.yaml (`key: value` lines, origin a flow list), without a yaml
    library (PyYAML is not a dependency of the base install)."""
    meta: dict[str, Any] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("#")[0].partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if key == "resolution":
            meta[key] = float(value)
        elif key == "origin":
            meta[key] = [float(v) for v in value.strip("[]").split(",")]
    if "resolution" not in meta or len(meta.get("origin", [])) < 2:
        raise ValueError("map.yaml has no resolution or origin")
    return meta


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


def package_xml(name: str, model: str, maintainer: tuple[str, str] = DEFAULT_MAINTAINER) -> str:
    who, email = maintainer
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
  <exec_depend>rviz2</exec_depend>
  <export>
    <build_type>ament_cmake</build_type>
  </export>
</package>
"""


def cmake_lists(name: str) -> str:
    return f"""cmake_minimum_required(VERSION 3.8)
project({name})
find_package(ament_cmake REQUIRED)
install(DIRECTORY launch maps params rviz isaac DESTINATION share/${{PROJECT_NAME}})
install(FILES agentic_sim_world_gen.json DESTINATION share/${{PROJECT_NAME}})
ament_package()
"""


_LAUNCH = '''"""Bringup for @NAME@ (generated by `agentic-sim-world-gen ros2-pkg`; do not edit).

sim:=true   start Isaac Sim (ros_run.py on <scene_dir>/ros/robot.usda) with a clean environment: no ROS_DISTRO,
            AMENT_PREFIX_PATH or PYTHONPATH, LD_LIBRARY_PATH = the bundled Jazzy libraries only
sim:=false  Isaac runs elsewhere (a host with the same ROS_DOMAIN_ID, or by hand with ros_run.py)
nav2:=true  Nav2 with AMCL on the map; nav2:=false a static map -> odom at the robot's start pose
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
    cmd = [py, str(SHARE / "isaac" / "ros_run.py"), str(usd), "--seconds", LaunchConfiguration("seconds").perform(context)]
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
    """Nav2 with AMCL; without Nav2 a static map -> odom. With loopback:=true the loopback simulator gives map -> odom."""
    params = str(SHARE / "params" / "nav2_params.yaml")
    if _on(context, "loopback"):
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
            launch_arguments={"map": str(SHARE / "maps" / "map.yaml"), "params_file": params,
                              "use_sim_time": "true", "autostart": "true"}.items())]
    x, y, z, yaw = START
    return [Node(package="tf2_ros", executable="static_transform_publisher", name="map_to_odom",
                 arguments=["--x", str(x), "--y", str(y), "--z", str(z), "--yaw", str(yaw),
                            "--frame-id", "map", "--child-frame-id", "@ODOM_FRAME@"],
                 parameters=[{"use_sim_time": True}])]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("sim", default_value="true", description="start Isaac Sim (ros_run.py)"),
        DeclareLaunchArgument("nav2", default_value="true", description="Nav2 + AMCL; false: static map->odom"),
        DeclareLaunchArgument("loopback", default_value="false",
                              description="nav2_loopback_sim instead of Isaac Sim and AMCL (no physics, no GPU)"),
        DeclareLaunchArgument("rviz", default_value="false", description="start rviz2"),
        DeclareLaunchArgument("isaac_python", default_value="",
                              description="the pip Isaac Sim's python (<venv>/bin/python); needed by sim:=true"),
        DeclareLaunchArgument("scene_dir", default_value=SCENE_DIR, description="the agentic-sim-world-gen scene folder"),
        DeclareLaunchArgument("seconds", default_value="0", description="Isaac run time in seconds (0: until stopped)"),
        OpaqueFunction(function=_sim),
        OpaqueFunction(function=_localization),
        Node(package="rviz2", executable="rviz2", name="rviz2", arguments=["-d", str(SHARE / "rviz" / "world.rviz")],
             parameters=[{"use_sim_time": True}], output="screen", condition=IfCondition(LaunchConfiguration("rviz"))),
    ])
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


def launch_py(name: str, robot: dict[str, Any], scene_dir: str | Path) -> str:
    p = robot["pose"]
    start = (float(p["x"]), float(p["y"]), 0.0, math.radians(float(p["yaw_deg"])))
    tokens = {"NAME": name, "SCENE_DIR": repr(str(scene_dir)), "ODOM_FRAME": robot["frames"]["odom"],
              "BASE_FRAME": robot["frames"]["base_link"],
              "SCAN_TOPIC": robot["topics"]["scan"], "ODOM_TOPIC": robot["topics"].get("odom", "/odom"),
              "CMD_VEL_TOPIC": robot["topics"].get("cmd_vel", "/cmd_vel"),
              "START": repr(tuple(round(v, 4) for v in start))}
    return _fill(_LAUNCH, tokens, "bringup.launch.py")


def render(name: str, robot: dict[str, Any], scene_dir: str | Path, map_dir: str | Path, made_from: str | None,
           maintainer: tuple[str, str] = DEFAULT_MAINTAINER) -> dict[str, bytes]:
    """Every file of the package, {path relative to the package: bytes}. `robot` is ros/robot.json, `map_dir`
    holds map.pgm and map.yaml (nav/). Raises ValueError if a token is left in a template."""
    import json

    map_dir = Path(map_dir)
    info = {"format_version": FORMAT_VERSION, "scene_dir": str(scene_dir), "made_from": made_from,
            "model": robot["model"], "name": name}
    text = {
        "package.xml": package_xml(name, robot["model"], maintainer),
        "CMakeLists.txt": cmake_lists(name),
        "launch/bringup.launch.py": launch_py(name, robot, scene_dir),
        "launch/loopback_pose.py": _LOOPBACK_POSE,
        "params/nav2_params.yaml": nav2_params(robot),
        "params/fastdds.xml": _FASTDDS,
        "rviz/world.rviz": rviz_config(robot, map_dir),
        "agentic_sim_world_gen.json": json.dumps(info, ensure_ascii=False, indent=1),
    }
    files = {k: v.encode("utf-8") for k, v in text.items()}
    files["maps/map.pgm"] = (map_dir / "map.pgm").read_bytes()
    files["maps/map.yaml"] = (map_dir / "map.yaml").read_bytes()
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
