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

from . import outputs, procs, topics
from .nav2_eval import EvalError, evaluate
from .outputs import OutputsError

INSTRUCTIONS = (
    "Tools for agentic-sim-world-gen scene outputs. list_scenes, check_scene and nav_inputs only read: find scenes, see whether "
    "a scene has Nav2 inputs of a supported format_version, get places, robot and map.yaml. bringup_start / "
    "bringup_status / bringup_stop run the scene's generated ros2 package (launch; needs it built and sourced) "
    "and are not read-only; check_topics then confirms the robot's topics deliver data. nav2_eval drives the "
    "running Nav2 to the scene's places and reports which fail and which objects are near. check_topics ok does "
    "not mean Nav2 is ready: nav2_eval waits up to 60 s; on nav2 not_ready rerun it."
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
) -> dict[str, Any]:
    """Start `ros2 launch <pkg> bringup.launch.py` for a scene in the background (one at a time). The
    package is <scene>/ros2_pkg/<name>, built with colcon and sourced. sim starts Isaac Sim (needs
    isaac_python, the pip Isaac Sim's <venv>/bin/python; a warning when scene.usda was composed from an earlier scene), nav2 Nav2+AMCL, rviz rviz2; seconds=0 runs until bringup_stop.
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
    runs: returns ok with state none or exited."""
    return procs.stop()


@mcp.tool()
def check_topics(scene: str, timeout_s: float = 5.0) -> dict[str, Any]:
    """Subscribe to the topics in <scene>/ros/robot.json (clock, tf, scan, odom; the camera's images and
    camera infos when the robot has one) and report per topic name, type, publishers and received (a message arrived within timeout_s). ok is true when all were
    received; a topic with no publisher is received=false, not an error. Uses ROS_DOMAIN_ID of this server."""
    return topics.check(scene, timeout_s)


@mcp.tool()
def nav2_eval(
    scene: str,
    places: list[str] | None = None,
    plan_only: bool = False,
    max_goals: int = 5,
    budget_s: float = 240.0,
) -> dict[str, Any]:
    """Drive the running Nav2 to a scene's places and report which fail.

    Needs bringup_start(nav2=true). Waits up to 60 s for Nav2 (nav2 not_ready: rerun). Per place it plans,
    then drives; status is reached, plan_failed, nav_failed, timeout, stuck or off_goal (true pose, not AMCL).
    Failures list the nearest objects (near) to move with the main MCP's move_object. places = ids (default all
    but start); plan_only skips driving; stops after max_goals or budget_s wall seconds, rest in not_run.
    Writes <scene>/nav2_eval/eval.json. Errors if the package map is stale (rerun ros2_package)."""
    from .nav2_client import Nav2Client

    pkg = outputs.ros2_package(scene)
    pkg_map = Path(pkg["path"]) / "maps" / "map.pgm"
    with Nav2Client(scene) as c:
        return evaluate(scene, c, pkg_map=pkg_map, places=places, plan_only=plan_only,
                        max_goals=max_goals, budget_s=budget_s)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
