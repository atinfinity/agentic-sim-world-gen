"""service: a ROS 2 package for a scene with a robot: <scene>/ros2_pkg/<name>/.
Reads nav/map.{pgm,yaml}, nav/nav.json and ros/robot.json (nothing is written outside ros2_pkg/);
the files themselves come from agentic_sim_world_gen.ros2_pkg."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import footprint
from agentic_sim_world_gen import ros2_pkg as _pkg
from agentic_sim_world_gen import service as core


def _usd_fresh(d: Path) -> bool:
    """scene.usda was composed from the scene as it is now, by the hash compose_scene records in preview.json (as
    the preview page judges it). True when nothing is recorded: nothing to judge by."""
    from agentic_sim_world_gen.preview.page import STATE, scene_hash

    try:
        made = (json.loads((d / STATE).read_text()).get("made_from") or {}).get("usd")
    except (OSError, ValueError, AttributeError):
        return True
    return not made or made == scene_hash(d)

PKG_DIR = "ros2_pkg"


def ros2_package(scene_dir: str | Path, name: str | None = None, maintainer: str | None = None) -> dict[str, Any]:
    """Write the ROS 2 package of a scene: bringup launch (Isaac Sim, Nav2, rviz2), Nav2 parameters, map, rviz config
    and a copy of ros_run.py, in <scene>/ros2_pkg/<name>/ (replaced whole). `name` defaults to the scene folder's
    name; either way it is made a ROS 2 package name ([a-z][a-z0-9_]*). `maintainer` is 'Name <email>' for package.xml
    (default: a placeholder, agentic-sim-world-gen <maintainer@example.com>). Needs nav_map and add_robot first."""
    from agentic_sim_world_gen.preview.page import scene_hash

    who = _pkg.DEFAULT_MAINTAINER
    if maintainer is not None:
        try:
            who = _pkg.parse_maintainer(maintainer)
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    d = core._resolved_path(scene_dir).parent
    for f, how in (("scene.usda", "run agentic-sim-world-gen compose first"), ("nav/map.yaml", "run agentic-sim-world-gen nav-map first"),
                   ("nav/map.pgm", "run agentic-sim-world-gen nav-map first"), ("ros/robot.json", "run agentic-sim-world-gen add-robot first")):
        if not (d / f).exists():
            return {"ok": False, "error": f"{d / f} not found; {how}"}
    try:
        robot = json.loads((d / "ros" / "robot.json").read_text())
    except ValueError as e:
        return {"ok": False, "error": f"{d / 'ros' / 'robot.json'} is not JSON ({e}); run add_robot again"}
    if not isinstance(robot, dict):
        return {"ok": False, "error": f"{d / 'ros' / 'robot.json'} is not a JSON object; run add_robot again"}
    if robot.get("format_version") != 1:
        return {"ok": False, "error": f"ros/robot.json has format_version {robot.get('format_version')!r}, this agentic-sim-world-gen "
                                      "reads 1; run add_robot again (or update agentic-sim-world-gen)"}
    radius = robot.get("radius")
    if isinstance(radius, bool) or not isinstance(radius, (int, float)):
        return {"ok": False, "error": f"ros/robot.json has no numeric radius ({radius!r}); run add_robot again"}
    if bad := _pkg.bad_max_speed(robot):
        return {"ok": False, "error": bad}
    pkg = _pkg.normalize_name(name if name else d.name)
    nav: dict[str, Any] = {}
    nf = d / "nav" / "nav.json"
    warnings: list[str] = []
    if not nf.exists():
        warnings.append("nav/nav.json not found; run nav_map again")
    else:
        try:
            nav = json.loads(nf.read_text())
        except ValueError:
            warnings.append("nav/nav.json is not valid JSON; run nav_map again")
        if not isinstance(nav, dict):
            nav = {}
            warnings.append("nav/nav.json is not a JSON object; run nav_map again")
    if not warnings and nav.get("made_from") != scene_hash(d):
        warnings.append("nav/ was made from another version of the scene; run nav_map and add_robot again")
    if (d / "scene.usda").exists() and not _usd_fresh(d):
        # move_object & co. save the scene but not its USD; robot.usda takes scene.usda as a sublayer
        warnings.append("scene.usda was composed from an earlier version of the scene (an edit was not composed): "
                        "Isaac Sim would show the layout before it; run compose_scene, then nav_map and ros2_package again")
    nav_r = nav.get("robot", {}).get("radius")
    if small := footprint.map_warning(robot["model"], robot, nav_r):
        warnings.append(small)
    top, speed = _pkg.max_speed(robot), nav.get("speed")
    fast = [f"{z['id']} ({z['speed_limit']})" for z in (speed.get("zones", []) if isinstance(speed, dict) else [])
            if z["speed_limit"] > top]
    if fast:  # MPPI scales its limits, the turn rate too, by speed_limit / vx_max, also upwards
        warnings.append(f"speed_limit above the robot's maximum of {top} m/s in: {', '.join(fast)}. The robot does not get "
                        "faster there, but Nav2 plans as if it did; remove these limits")
    try:
        files = _pkg.render(pkg, robot, d, d / "nav", nav.get("made_from"), who)
    except (ValueError, KeyError, OSError) as e:
        return {"ok": False, "error": f"cannot build the package: {e!r}"}
    dest = _pkg.write(files, d / PKG_DIR / pkg)
    return {"ok": True, "summary": f"{pkg}: {len(files)} files in {dest}", "name": pkg, "path": str(dest),
            "files": list(files), "model": robot["model"], "warnings": warnings}
