"""service: a robot on top of a finished scene: <scene>/ros/robot.usda + ros/robot.json.
scene.usda is only read. The layer itself is written by agentic_sim_world_gen.usd.robot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import service as core

ROS_DIR = "ros"
FORMAT_VERSION = 1
FLOOR_CLEARANCE = 0.01  # [m] above the floor (z = 0); the robot settles by itself when the physics runs


def add_robot(scene_dir: str | Path, model: str = "turtlebot3_burger", place: str | None = None,
              pose: tuple[float, float, float] | None = None) -> dict[str, Any]:
    """Put `model` into the scene as a separate layer (ros/robot.usda, ros/robot.json). The pose is `pose`
    (x, y, yaw_deg), else the nav/places.json place `place`, else the first place of kind "start" (run nav_map first).
    Running it again overwrites both files."""
    from agentic_sim_world_gen.usd import robot as _robot  # needs pxr; imported here so the CLI starts without it

    if pose is not None and place is not None:
        return {"ok": False, "error": "give either a pose or a place, not both"}
    d = core._resolved_path(scene_dir).parent
    if model not in _robot.ROBOTS:
        return {"ok": False, "error": f"unknown model {model!r}; one of: {', '.join(_robot.ROBOTS)}"}
    usd = d / "scene.usda"
    if not usd.exists():
        return {"ok": False, "error": f"{usd} not found; run compose_scene first"}
    nav = d / "nav"
    places: list[dict[str, Any]] = []
    if pose is None or place is not None:
        pf = nav / "places.json"
        if not pf.exists():
            return {"ok": False, "error": f"{pf} not found; run nav_map first (it writes the places the robot starts at), "
                                          "or give a pose"}
        places = json.loads(pf.read_text()).get("places", [])
    row: dict[str, Any] | None = None
    if place is not None:
        row = next((p for p in places if p["name"] == place), None)
        if row is None:
            return {"ok": False, "error": f"unknown place {place!r}; one of: {', '.join(p['name'] for p in places)}"}
    elif pose is None:
        row = next((p for p in places if p.get("kind") == "start"), None)
        if row is None:
            return {"ok": False, "error": "no start place in nav/places.json; run nav_map again or give a pose"}
    if pose is not None:
        x, y, yaw = (float(v) for v in pose)
    else:
        assert row is not None
        x, y, yaw = float(row["x"]), float(row["y"]), float(row["yaw_deg"])
    spec = _robot.ROBOTS[model]
    out = d / ROS_DIR / "robot.usda"
    _robot.write_layer(usd, out, model, x, y, yaw, FLOOR_CLEARANCE)
    warnings: list[str] = []
    rf = nav / "robot.json"
    if rf.exists():
        nav_r = json.loads(rf.read_text()).get("radius")
        if nav_r is not None and spec["radius"] > nav_r:
            warnings.append(f"{model} has radius {spec['radius']} m, larger than the {nav_r} m nav/ was made for; "
                            "run nav_map with a larger robot_radius")
    info = {"format_version": FORMAT_VERSION, "model": model, "prim": _robot.ROBOT_PRIM,
            "pose": {"x": x, "y": y, "z": FLOOR_CLEARANCE, "yaw_deg": yaw},
            "place": row["name"] if row else None,
            "topics": spec["topics"], "frames": spec["frames"], "radius": spec["radius"],
            "drive": spec["drive"], "lidar": spec["lidar"], "odom_hz": spec["odom_hz"]}
    (d / ROS_DIR / "robot.json").write_text(json.dumps(info, ensure_ascii=False, indent=1))
    return {"ok": True, "summary": f"{model} at ({x:.2f}, {y:.2f}), yaw {yaw:.0f} deg"
            + (f" ({row['name']})" if row else ""),
            "files": {"usd": str(out), "json": str(d / ROS_DIR / "robot.json")}, **info, "warnings": warnings}
