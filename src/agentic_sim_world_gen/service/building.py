"""service: a building of finished scenes with elevators: <building>/building.usda, ros/, ros2_pkg/<name>/.
The floors' folders are only read. The rules are in agentic_sim_world_gen.building, the stage in agentic_sim_world_gen.usd.building."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import building as _b
from agentic_sim_world_gen import elevator
from agentic_sim_world_gen import ros2_pkg as _pkg
from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.layout.room import RoomGeometry
from agentic_sim_world_gen.service.ros2_pkg import PKG_DIR, _usd_fresh

MAPS = ("map.pgm", "map.yaml")


def _places(d: Path) -> list[dict[str, Any]]:
    try:
        return json.loads((d / "nav" / "places.json").read_text()).get("places", [])
    except (OSError, ValueError, AttributeError):
        return []


def make_building(path: str | Path, name: str | None = None, maintainer: str | None = None) -> dict[str, Any]:
    """Stack the scenes of building.json (`path`: it or its folder; see agentic_sim_world_gen.building) into building.usda with the
    elevators' cars. If the start floor has a robot (add_robot), also ros/robot.usda and ros/robot.json of the building,
    and if every floor has a map (nav_map), the ROS 2 package ros2_pkg/<name>/ with a map per floor and
    go_to_floor.py. Nothing is written when an elevator does not fit."""
    from agentic_sim_world_gen.preview.page import scene_hash

    who = _pkg.DEFAULT_MAINTAINER
    try:
        if maintainer is not None:
            who = _pkg.parse_maintainer(maintainer)
        root, b = _b.load(path)
        dirs = [core._resolved_path(root / f.scene).parent for f in b.floors]
        rooms = [core.load(d).spec.room for d in dirs]
    except (ValueError, FileNotFoundError) as e:
        return {"ok": False, "error": str(e)}
    chk = _b.check(b, rooms)
    if chk["problems"]:
        return {"ok": False, "error": "; ".join(chk["problems"]), "problems": chk["problems"]}
    if lost := [str(d / "scene.usda") for d in dirs if not (d / "scene.usda").exists()]:
        return {"ok": False, "error": f"{', '.join(lost)} not found; run agentic-sim-world-gen compose first"}
    from agentic_sim_world_gen.usd import building as _usd  # needs pxr

    warnings = [f"floor {f.name}: scene.usda was composed from an earlier version of the scene; run compose_scene and "
                "this again" for f, d in zip(b.floors, dirs) if not _usd_fresh(d)]
    start = [f.name for f in b.floors].index(b.start)
    rf, robot = dirs[start] / "ros" / "robot.json", None
    if rf.exists():  # checked before anything is written
        try:
            robot = json.loads(rf.read_text())
            z0, radius, _ = float(robot["pose"]["z"]), float(robot["radius"]), robot["model"]
            if not (math.isfinite(z0) and math.isfinite(radius)):
                raise ValueError("pose.z and radius must be finite")
        except (ValueError, KeyError, TypeError) as e:
            return {"ok": False, "error": f"cannot use {rf} ({e!r}); run add_robot on floor {b.start} again"}
        if robot.get("others"):
            return {"ok": False, "error": f"{rf} has {1 + len(robot['others'])} robots, a building takes one: run add_robot "
                                          f"on floor {b.start} again without others"}
        if "x_joint" in (robot.get("drive") or {}):
            return {"ok": False, "error": f"floor {b.start}: {robot['model']} stays at the height it was placed at, an elevator "
                                          "does not carry it: run add_robot with a robot on wheels"}
        if bad := _pkg.bad_max_speed(robot):
            return {"ok": False, "error": f"floor {b.start}: {bad}"}
        if not rf.with_name("robot.usda").exists():
            return {"ok": False, "error": f"{rf.with_name('robot.usda')} not found; run add_robot on floor {b.start} again"}
    usd = root / "building.usda"
    try:
        lifts = _usd.write(usd, [{"name": f.name, "z": z, "usd": d / "scene.usda"}
                                 for f, z, d in zip(b.floors, chk["z"], dirs)], chk["elevators"], start)
    except StopIteration:
        return {"ok": False, "error": "a floor's scene.usda has no elevator door; run agentic-sim-world-gen compose on every floor"}
    out: dict[str, Any] = {"ok": True, "files": {"usd": str(usd)}, "warnings": warnings,
                           "floors": [{"name": f.name, "z": z, "scene": str(d)}
                                      for f, z, d in zip(b.floors, chk["z"], dirs)], "elevators": lifts}
    said = f"{b.name}: {len(b.floors)} floors, {len(lifts)} elevator(s)"
    old = [str(p) for p in (root / "ros", root / PKG_DIR) if p.exists()]
    if robot is None:
        warnings.append(f"no robot: run add_robot on floor {b.start} ({dirs[start]}), then this again")
        if old:
            warnings.append(f"from an earlier run, may not fit this building.usda: {', '.join(old)}")
        return {**out, "summary": said}
    _usd.write_robot(rf.with_name("robot.usda"), usd, root / "ros" / "robot.usda", chk["z"][start])
    robot["pose"]["z"] = round(z0 + chk["z"][start], 4)
    (root / "ros" / "robot.json").write_text(json.dumps(robot, ensure_ascii=False, indent=1))
    out["files"] |= {"robot_usd": str(root / "ros" / "robot.usda"), "robot_json": str(root / "ros" / "robot.json")}
    if lost := [f.name for f, d in zip(b.floors, dirs) if not all((d / "nav" / m).exists() for m in MAPS)]:
        warnings.append(f"no ROS 2 package: floor {', '.join(lost)} has no map; run nav_map on every floor, then this again")
        if (root / PKG_DIR).exists():
            warnings.append(f"from an earlier run, may not fit this building.usda: {root / PKG_DIR}")
        return {**out, "summary": said + f", {robot['model']} on {b.start}"}
    extra: dict[str, Any] = {}
    floors: dict[str, Any] = {}
    for f, d, room in zip(b.floors, dirs, rooms):
        nf = d / "nav" / "nav.json"
        if nf.exists() and json.loads(nf.read_text()).get("made_from") != scene_hash(d):
            warnings.append(f"floor {f.name}: nav/ was made from another version of the scene; run nav_map and this again")
        if masks := _pkg.mask_filters(d / "nav"):
            warnings.append(f"floor {f.name}: its {' and '.join(masks)} mask is left out (a building's package has none)")
        for m in MAPS:
            extra[f"maps/{f.name}/{m}"] = (d / "nav" / m).read_bytes()
        geom, land = RoomGeometry(room), {}
        for w, o in elevator.openings(geom):
            row = next(r for r in lifts if r["opening"] == o.id)
            x, y = elevator.landing(geom, w, o, radius)
            land[row["id"]] = {"x": round(x, 3), "y": round(y, 3), "yaw_deg": row["yaw_deg"]}
        floors[f.name] = {"map": f"maps/{f.name}/map.yaml", "landings": land,
                          "places": {p["name"]: {k: p[k] for k in ("x", "y", "yaw_deg")} for p in _places(d)}}
    info = {"start": b.start, "floors": floors, "elevators": [
        {"id": r["id"], "floors": [s["name"] for s in r["floors"]],
         "car": {"x": r["center"][0], "y": r["center"][1], "yaw_deg": (r["yaw_deg"] + 180.0) % 360.0}} for r in lifts]}
    pkg = _pkg.normalize_name(name or b.name)
    try:
        files = _pkg.render(pkg, robot, root, dirs[start] / "nav", None, who, building=(info, extra))
    except (ValueError, KeyError, OSError) as e:
        return {"ok": False, "error": f"cannot build the package: {e!r}"}
    dest = _pkg.write(files, root / PKG_DIR / pkg)
    out["files"]["package"] = str(dest)
    return {**out, "name": pkg, "summary": f"{said}, {robot['model']} on {b.start}, package {dest}"}
