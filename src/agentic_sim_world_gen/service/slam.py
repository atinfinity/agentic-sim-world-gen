"""slam_eval: a SLAM map against the scene's true map at the LiDAR's height."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.service import isaac as _isaac

NAV_DIR = "nav"


def _robot(d: Path) -> dict[str, Any]:
    try:
        r = json.loads((d / "ros" / "robot.json").read_text())
    except (OSError, ValueError):
        return {}
    return r if isinstance(r, dict) else {}


def _scan_height(robot: dict[str, Any]) -> float | None:
    """robot.json's lidar.z; the built-in model's when the file has none (an older one)."""
    z = (robot.get("lidar") or {}).get("z")
    if z is None and robot.get("model"):
        try:
            from agentic_sim_world_gen.usd.robot import ROBOTS  # needs pxr
        except ImportError:
            return None
        z = ROBOTS.get(robot["model"], {}).get("lidar", {}).get("z")
    return float(z) if isinstance(z, (int, float)) and not isinstance(z, bool) else None


def slam_eval(scene_dir: str | Path, map_yaml: str | Path | None = None, scan_height: float | None = None,
              resolution: float = 0.05, tolerance: float | None = None, isaac: bool = False, align: bool = True,
              initial_pose: tuple[float, float, float] | None = None, timeout_s: int = 900) -> dict[str, Any]:
    """Write the map a perfect LiDAR SLAM would make (nav/slam_truth.{pgm,yaml}: the scene cut at the LiDAR's height, from
    the bounding boxes or, with isaac=true, from the colliders) and score the map_server map `map_yaml` against it
    (nav/slam_eval.{json,png}; see agentic_sim_world_gen.slam_eval). scan_height is above the floor the robot
    starts on and defaults to its LiDAR (ros/robot.json).
    initial_pose (x, y, yaw_deg): where the SLAM map's frame is in the scene."""
    from agentic_sim_world_gen import nav
    from agentic_sim_world_gen import slam_eval as se
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.preview.page import scene_hash

    d = core._resolved_path(scene_dir).parent
    for name, v in (("scan_height", scan_height), ("resolution", resolution), ("tolerance", tolerance)):
        if v is not None and not (math.isfinite(v) and v > 0):
            return {"ok": False, "error": f"{name} must be positive, got {v}"}
    robot = _robot(d)
    z = scan_height if scan_height is not None else _scan_height(robot)
    if z is None:
        return {"ok": False, "error": "the LiDAR's height is not known (no lidar.z in ros/robot.json); give scan_height "
                                      "in m, or run add_robot first"}
    slam = None
    if map_yaml is not None:  # read it before Isaac Sim starts
        try:
            slam = se.load_map(Path(map_yaml).expanduser())
        except ValueError as e:
            return {"ok": False, "error": str(e)}
    scene = core.load(d)
    p = robot.get("pose")
    start = (float(p["x"]), float(p["y"]), math.radians(float(p["yaw_deg"]))) if isinstance(p, dict) else None
    # the LiDAR's plane is level, at its height above the floor the robot starts on
    floor = nav.drive_floor(RoomGeometry(scene.spec.room))(start[:2]) if start else 0.0
    cut = floor + z
    t, warnings = se.truth(scene, cut, resolution)
    out = d / NAV_DIR
    out.mkdir(parents=True, exist_ok=True)
    made = scene_hash(d)
    if isaac:
        usd = d / "scene.usda"
        if not usd.exists():
            return {"ok": False, "error": f"{usd} not found; run compose_scene first"}
        band = (cut - se.BAND, cut + se.BAND)
        # the colliders do not change while only the SLAM map does: keep the last answer
        key = {"made_from": made, "usd_mtime_ns": usd.stat().st_mtime_ns,
               "band": [round(v, 4) for v in band], "res": t.grid.res, "exact": True}
        kf, rf = out / "slam_isaac_key.json", out / "slam_isaac_raw.json"
        try:
            raw = json.loads(rf.read_text()) if json.loads(kf.read_text()) == key else None
        except (OSError, ValueError):
            raw = None
        if raw is None:
            kf.unlink(missing_ok=True)
            raw, err = _isaac._collider_map(usd, t.grid, band, out, "slam_isaac", timeout_s, exact=True)
            if raw is None:
                return {"ok": False, **err}
            kf.write_text(json.dumps(key))
        boxes, t.grid = t.grid, nav.with_occupancy(t.grid, raw)
        for i, j in t.ignore:  # a door that is closed there must not cut the rooms apart
            if boxes.cells[j][i] == nav.FREE:
                t.grid.cells[j][i] = nav.FREE
        se.close_walls(t, boxes)
    pgm, yml = out / "slam_truth.pgm", out / "slam_truth.yaml"
    nav.write_pgm(t.grid, pgm)
    nav.write_yaml(t.grid, yml, pgm.name)
    files = {"truth_yaml": str(yml), "truth_pgm": str(pgm)}
    head = {"source": t.grid.source, "scan_height_m": round(z, 3), "start_floor_m": round(floor, 3), "resolution": t.grid.res}
    more = {"warnings": warnings} if warnings else {}
    if slam is None:
        return {"ok": True, "summary": f"true map at the LiDAR's height ({z:g} m, from the "
                f"{'colliders' if isaac else 'bounding boxes'}): {yml}", **head, "files": files, **more}
    init = (float(initial_pose[0]), float(initial_pose[1]), math.radians(float(initial_pose[2]))) if initial_pose else None
    try:
        rep = se.evaluate(t, *slam, start=start, tolerance=tolerance, search=align, initial=init)
    except ValueError as e:
        return {"ok": False, "error": str(e), "files": files}
    if rep["alignment"]["moved_m"] > 0.9 * se.ALIGN_XY or abs(rep["alignment"]["turned_deg"]) > 0.9 * math.degrees(se.ALIGN_YAW):
        warnings.append("the alignment is at the edge of its search: the SLAM map's frame may be elsewhere; give initial_pose")
        more = {"warnings": warnings}
    js, png = out / "slam_eval.json", out / "slam_eval.png"
    body = {**head, **{k: v for k, v in rep.items() if not k.startswith("_")}}
    js.write_text(json.dumps({"format_version": se.FORMAT_VERSION, "made_from": made, "map": str(map_yaml), **body, **more},
                             ensure_ascii=False, indent=1))
    se.picture(t, rep).save(png)
    files.update(json=str(js), png=str(png))
    core._event(d, f"SLAM の地図を採点：{rep['score']:.2f}（ずれの平均 {rep['accuracy']['mean_m'] * 100:.1f} cm、"
                   f"見つけた面 {rep['completeness']['found']:.0%}）")
    return {"ok": True, "summary": se.summary(rep), **body, "files": files, **more}
