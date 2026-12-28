"""MCP server (stdio) for ROS 2 / Nav2 use of agentic-sim-world-gen scene outputs.

list_scenes, check_scene, nav_inputs and check_topics only read (files, or topics for a few seconds).
bringup_start / bringup_stop start and stop one `ros2 launch` of the scene's generated package (state kept
in $AGENTIC_SIM_WORLD_GEN_CACHE/ros_bringup). The agentic-sim-world-gen package itself is not imported; only the JSON files it
writes are read (see outputs.py).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

from . import bag, outputs, procs, topics
from .nav2_eval import EvalError, evaluate
from .outputs import OutputsError

INSTRUCTIONS = (
    "Tools for agentic-sim-world-gen scene outputs. list_scenes, check_scene and nav_inputs only read: find scenes, see whether "
    "a scene has Nav2 inputs of a supported format_version, get places, robot and map.yaml. bringup_start / "
    "bringup_status / bringup_stop run the scene's generated ros2 package (launch; needs it built and sourced) "
    "and are not read-only; check_topics then confirms the robot's topics deliver data and says what is wrong with "
    "them (also when the robot misbehaves later). nav2_eval drives the "
    "running Nav2 to the scene's places and reports which fail and which objects are near. check_topics ok does "
    "not mean Nav2 is ready: nav2_eval waits up to 60 s; on nav2 not_ready rerun it. sdg_bag turns synthetic "
    "data into a rosbag2 (no simulator, no bringup)."
)


class AgenticSimWorldGenRosServer(MCPServer):
    """MCPServer that passes OutputsError messages to the model as ToolError."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        try:
            return await super().call_tool(name, arguments or {}, context)
        except UnexpectedToolError as exc:
            cause = exc.__cause__
            if isinstance(cause, (OutputsError, EvalError)):
                raise ToolError(f"Error executing tool {name}: {cause}") from cause
            raise


mcp = AgenticSimWorldGenRosServer(name="agentic-sim-world-gen-ros", instructions=INSTRUCTIONS)


@mcp.tool()
def list_scenes(root: str | None = None) -> list[dict[str, Any]]:
    """List scene folders under root (default: $AGENTIC_SIM_WORLD_GEN_OUT, else ~/agentic_sim_world_gen_scenes) that contain
    scene.resolved.json. Each row has name, path, format_version, nav (bool) and supported (bool)."""
    return outputs.list_scenes(root)


@mcp.tool()
def check_scene(scene: str) -> dict[str, Any]:
    """Check a scene's format_version values and Nav2 input files. scene is a folder name under the root
    or an absolute path. Returns files [{file, format_version, ok, problem}], ready and a hint."""
    return outputs.check_scene(scene)


@mcp.tool()
def nav_inputs(scene: str) -> dict[str, Any]:
    """Return frame, places, robot and the absolute map.yaml path of a scene for Nav2. Fails with an
    error naming the fix when check_scene is not ready."""
    return outputs.nav_inputs(scene)


@mcp.tool()
def bringup_start(
    scene: str,
    sim: bool = True,
    nav2: bool = True,
    rviz: bool = False,
    seconds: int = 0,
    isaac_python: str | None = None,
    slam: bool = False,
    people: int = 0,
    people_seed: int = 0,
) -> dict[str, Any]:
    """Start `ros2 launch <pkg> bringup.launch.py` for a scene in the background (one at a time). The
    package is <scene>/ros2_pkg/<name>, built with colcon and sourced. sim starts Isaac Sim (needs
    isaac_python, the pip Isaac Sim's <venv>/bin/python; a warning when scene.usda was composed from an earlier scene), nav2 Nav2+AMCL, rviz rviz2; slam makes the map with slam_toolbox instead of AMCL (packages from before: run ros2_package again); people = this many people walk about (the scene's spec needs "actors": true); seconds=0 runs until bringup_stop.
    Returns at once (Isaac takes about a minute; minutes more on its first run in a new environment): poll bringup_status. Same scene again: already_running."""
    pkg = outputs.ros2_package(scene)
    cur = procs.status()
    running_here = cur["state"] == "running" and cur["scene"] == pkg["scene"]  # procs.start says already_running
    if sim and not isaac_python and not running_here:
        raise OutputsError("sim=true needs isaac_python: the python of the pip Isaac Sim (<venv>/bin/python, as the "
                           "container sees it); or sim=false when Isaac Sim runs elsewhere")
    args = {
        "sim": str(bool(sim)).lower(),
        "nav2": str(bool(nav2)).lower(),
        "rviz": str(bool(rviz)).lower(),
        **({"slam": "true"} if slam else {}),
        **({"people": str(int(people)), "people_seed": str(int(people_seed))} if people else {}),
        "scene_dir": pkg["scene"],
        "seconds": str(int(seconds)),
    }
    if isaac_python:
        args["isaac_python"] = isaac_python
    out = procs.start(pkg["scene"], pkg["name"], args)
    out["package"] = pkg["name"]
    if sim and (w := outputs.usd_stale(pkg["scene"])):
        out["warnings"] = [w]
    return out


@mcp.tool()
def bringup_status() -> dict[str, Any]:
    """Status of the bringup started by bringup_start: state running|exited|none, pid, scene, log and
    log_tail (last 20 lines). exited means the launch ended (see log_tail)."""
    return procs.status()


@mcp.tool()
def bringup_stop() -> dict[str, Any]:
    """Stop the bringup (SIGINT, then SIGTERM, then SIGKILL; up to about 30 s). Not an error when nothing
    runs: returns ok with state none or exited. Also stops a bag recorder that nav2_eval(record=true) left."""
    out = procs.stop()
    if left := bag.stop_all_leftovers():
        out["stopped_bag_recorders"] = left
    return out


@mcp.tool()
def check_topics(scene: str, timeout_s: float = 5.0) -> dict[str, Any]:
    """Read the topics in <scene>/ros/robot.json (clock, tf, scan, odom; the camera's images and camera
    infos when the robot has one) and say what is wrong with them.

    topics: per topic type, publishers and received (a message arrived within timeout_s). problems [{code, what,
    next}], the cause first: simulation not running or its time stopped, a topic silent or of another type,
    a tf link missing or stale, /scan empty or blocked (sensor inside a body), /scan disagreeing with nav/map.yaml at
    the robot's place. notes: what was not checked and why. robot: its true place in the map. ok = all received and
    no problems. Uses ROS_DOMAIN_ID of this server."""
    return topics.check(scene, timeout_s)


@mcp.tool()
def nav2_eval(
    scene: str,
    places: list[str] | None = None,
    plan_only: bool = False,
    reset_start: bool = False,
    max_goals: int = 5,
    budget_s: float = 240.0,
    record: bool = False,
    record_camera: bool = False,
) -> dict[str, Any]:
    """Drive the running Nav2 to a scene's places and report which fail.

    Needs bringup_start(nav2=true); waits up to 60 s. Per place it plans, then drives;
    status: reached, plan_failed, nav_failed, timeout, stuck, off_goal; freezes = 3 s stops. Failures list objects (near) to
    move. places = ids (default all but start); plan_only skips driving; reset_start returns the
    robot to its start before each goal; stops after max_goals or budget_s, rest in not_run. Writes
    eval.json. Errors if the package map is stale. record: rosbag2 in nav2_eval/bag;
    record_camera adds camera topics."""
    from .nav2_client import Nav2Client

    pkg = outputs.ros2_package(scene)
    pkg_map = Path(pkg["path"]) / "maps" / "map.pgm"
    kwargs = dict(pkg_map=pkg_map, places=places, plan_only=plan_only, reset_start=reset_start,
                  max_goals=max_goals, budget_s=budget_s)
    if not (record or record_camera):
        with Nav2Client(scene) as c:
            return evaluate(scene, c, **kwargs)
    # check the inputs before recording: a stale map or a wrong place must not replace the last bag
    from .nav2_eval import _pick_places, check_map_fresh

    info = outputs.eval_inputs(scene)
    check_map_fresh(info["nav_map"], pkg_map)
    _pick_places(info["places"], places)
    rec = bag.Recorder(info["scene"], topics=bag.topics_for(info["scene"], record_camera)).start()
    result: dict[str, Any] | None = None
    try:
        with Nav2Client(scene) as c:
            result = evaluate(scene, c, **kwargs)
    finally:
        info_bag = rec.stop()  # on an exception too: no recorder is left running
    result["bag"] = info_bag["path"]
    result["bag_info"] = info_bag
    if not info_bag["ok"]:
        result.setdefault("warnings", []).append(info_bag["problem"])
    return result


@mcp.tool()
def sdg_bag(scene: str, hz: float = 1.0) -> dict[str, Any]:
    """Turn a scene's synthetic data (agentic-sim-world-gen generate_data) into a rosbag2 (mcap) at <scene>/sdg/bag.

    Color, depth [m], class ids, class names, 2D boxes and the camera pose in the map (/tf), one stamp per
    frame, 1/hz s apart. No simulator needed; replaces the last bag. Returns messages per topic, classes
    (name -> id), off (topics without data), missing (frames without a file), skipped (camera straight down)."""
    from .sdg_bag import convert

    return convert(scene, hz)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
