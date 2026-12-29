"""service: a robot on top of a finished scene: <scene>/ros/robot.usda + ros/robot.json.
scene.usda is only read. The layer itself is written by agentic_sim_world_gen.usd.robot."""

from __future__ import annotations

import itertools
import json
import math
import os
import re
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import atomic, footprint
from agentic_sim_world_gen import service as core

ROS_DIR = "ros"
FORMAT_VERSION = 1
MAX_FITS = 5  # places named in the error when the robot does not fit where it was to be put
ROBOT_GAP = 0.05  # [m] at least this much between two robots at the start
FLOOR_CLEARANCE = 0.01  # [m] above the ground when the scene definition is not there to say how high it is


URDF_DIR = "urdf"  # ros/urdf/<name>/: the converted USD of a user's URDF, referenced from robot.usda by a relative path
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def mapped_robot(d: Path) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], Any]:
    """What the map and the robot of the scene directory d say, for work that builds on both: (places, nav/robot.json,
    ros/robot.json, nav.Robot of the robot's half width). ValueError when one is missing or the map is not of the scene."""
    from agentic_sim_world_gen import nav
    from agentic_sim_world_gen.preview.page import scene_hash

    nav_dir, ros_dir = d / core._isaac.NAV_DIR, d / ROS_DIR
    try:
        made = json.loads((nav_dir / "nav.json").read_text()).get("made_from")
        places = json.loads((nav_dir / "places.json").read_text())["places"]
        rb = json.loads((nav_dir / "robot.json").read_text())
    except (OSError, ValueError, KeyError) as e:
        raise ValueError(f"no usable map in {nav_dir} ({e}): run nav_map first") from None
    if made != scene_hash(d):
        raise ValueError("the scene changed after its map was made: run nav_map again first")
    try:
        robot = json.loads((ros_dir / "robot.json").read_text())
        robot["pose"], float(robot["radius"])
        half = footprint.half_width(robot)
    except (OSError, ValueError, KeyError) as e:
        raise ValueError(f"no usable robot in {ros_dir} ({e}): run add_robot first") from None
    # half the width, as nav_map: a circle out to the corners calls places lost that a long robot does reach
    body = nav.Robot(radius=half, height=rb["height"], min_height=rb["min_height"], step=rb["step"])
    return places, rb, robot, body


def _load_robot_spec(robot_spec: dict[str, Any] | str | Path | None) -> dict[str, Any]:
    if robot_spec is None:
        return {}
    if isinstance(robot_spec, dict):
        return dict(robot_spec)
    try:
        data = json.loads(Path(robot_spec).expanduser().read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read robot spec {robot_spec}: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"robot spec {robot_spec} is not a JSON object")  # noqa: TRY004
    return data


def _package_roots(urdf: Path, names: list[str], given: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """package:// roots: the spec's "packages" {name: path}, else the folder of that name above the URDF."""
    roots: dict[str, str] = {}
    lost: list[str] = []
    for n in names:
        if n in given:
            roots[n] = str(Path(given[n]).expanduser().resolve())
        elif (hit := next((p for p in urdf.resolve().parents if p.name == n), None)) is not None:
            roots[n] = str(hit)
        else:
            lost.append(n)
    return roots, lost


def _inspect_urdf_usd(usd: Path, row: dict[str, Any]) -> dict[str, Any]:
    """Open the converted USD (pxr) and check it against the row: the wheel joints, an articulation root and the
    frame links must be there. Returns {"ok": False, "error"} or {"ok": True, "frame_prims", "frictionless",
    "camera_parent"}: prim paths relative to the robot root (the asset's default prim); "scan_z", the height [m] of
    frames.base_scan above that root; and "lens", the camera in the root's frame: (its place [m], [forward, left, up])."""
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

    stage = Usd.Stage.Open(str(usd))
    default = stage.GetDefaultPrim() if stage else None
    if not default:
        return {"ok": False, "error": f"{usd.name} has no default prim; the URDF conversion is not usable"}
    base = default.GetPath()
    joints: dict[str, str] = {}
    prims: dict[str, str] = {}  # name -> path of the first prim of that name (a link: a rigid body)
    roots: list[str] = []
    for prim in Usd.PrimRange(default, Usd.TraverseInstanceProxies()):
        path = str(prim.GetPath())
        if prim.HasAPI(UsdPhysics.ArticulationRootAPI):
            roots.append(path)
        if prim.IsA(UsdPhysics.Joint):
            joints.setdefault(prim.GetName(), path)
        elif prim.HasAPI(UsdPhysics.RigidBodyAPI):  # a link, as in import_urdf.py
            prims.setdefault(prim.GetName(), path)

    def rel(path: str) -> str:
        return str(Sdf.Path(path).MakeRelativePath(base))

    def collisions(link_path: str) -> list[str]:
        """Every collision shape of the link, not those of the links below it."""
        found = []
        it = iter(Usd.PrimRange(stage.GetPrimAtPath(link_path), Usd.TraverseInstanceProxies()))
        for p in it:
            if str(p.GetPath()) != link_path and p.HasAPI(UsdPhysics.RigidBodyAPI):
                it.PruneChildren()
            elif p.HasAPI(UsdPhysics.CollisionAPI):
                found.append(str(p.GetPath()))
        return found

    drive = row["drive"]
    bad = [f"joint {drive[k]!r} (drive.{k}) is not in the converted USD (joints: {', '.join(joints) or 'none'})"
           for k in ("left_joint", "right_joint") if drive[k] not in joints]
    if not roots:
        bad.append("the converted USD has no ArticulationRoot")
    frame_prims: dict[str, str] = {}
    links = dict(prims)
    for name, given in (row.get("frame_prims") or {}).items():  # the link's prim has another name: a path or a name
        prim = stage.GetPrimAtPath(base.AppendPath(given)) if Sdf.Path.IsValidPathString(given) and given[0] not in "/." else None
        if prim:
            prims[name] = str(prim.GetPath())
        elif given in links:
            prims[name] = links[given]
        else:
            prims.pop(name, None)
            bad.append(f"frame_prims.{name} {given!r} is not a prim of the converted USD")
    for k in ("base_link", "base_scan"):
        name = row["frames"][k]
        if name in (row.get("frame_prims") or {}) and name not in prims:
            continue  # told above
        if name not in prims:
            bad.append(f"frames.{k} {name!r} is not a prim of the converted USD")
        else:
            frame_prims[name] = rel(prims[name])
    rels: list[str] = []
    for link in row.get("frictionless", []):
        if link not in prims:
            bad.append(f"frictionless link {link!r} is not a prim of the converted USD")
        elif not (shapes := collisions(prims[link])):
            bad.append(f"frictionless link {link!r} has no collision shape of its own")
        else:
            rels += [rel(p) for p in shapes]
    cam_parent = None
    if row.get("camera_mount"):
        parent = row["camera_mount"]["parent"]
        if parent not in prims:
            bad.append(f"camera_mount.parent {parent!r} is not a prim of the converted USD")
        else:
            cam_parent = rel(prims[parent])
    if bad:
        return {"ok": False, "error": "; ".join(bad)}
    xf = UsdGeom.XformCache()
    to_root = xf.GetLocalToWorldTransform(default).GetInverse()
    rel_scan = xf.GetLocalToWorldTransform(stage.GetPrimAtPath(prims[row["frames"]["base_scan"]])) * to_root
    lens = None
    if row.get("camera_mount"):
        m = xf.GetLocalToWorldTransform(stage.GetPrimAtPath(prims[row["camera_mount"]["parent"]])) * to_root
        lens = (list(m.Transform(Gf.Vec3d(*row["camera_mount"]["xyz"]))),
                [list(m.TransformDir(Gf.Vec3d(*a)).GetNormalized()) for a in ((1, 0, 0), (0, 1, 0), (0, 0, 1))])
    return {"ok": True, "frame_prims": frame_prims, "frictionless": rels, "camera_parent": cam_parent,
            "lens": lens, "scan_z": round(float(rel_scan.ExtractTranslation()[2]), 4)}


def _prepare_urdf(urdf: str | Path, robot_spec: dict[str, Any] | str | Path | None, camera: bool) -> dict[str, Any]:
    """Everything about a user's URDF that needs no Isaac Sim: the ROBOTS row, or {"ok": False, "error", ...}."""
    from agentic_sim_world_gen import urdf_robot
    from agentic_sim_world_gen.usd import robot as _robot

    urdf = Path(urdf).expanduser()
    try:
        user = _load_robot_spec(robot_spec)
        given = user.pop("packages", None) or {}
        if not isinstance(given, dict) or not all(isinstance(v, str) and v for v in given.values()):
            return {"ok": False, "error": "robot_spec packages must be an object {name: folder path}",
                    "missing": ["packages"]}
        uspec = urdf_robot.urdf_spec(urdf, user)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if uspec.name in _robot.ROBOTS or not NAME_OK.match(uspec.name):
        return {"ok": False, "error": f"the URDF's robot name {uspec.name!r} "
                + ("is a built-in model; rename <robot name=...>" if uspec.name in _robot.ROBOTS
                   else "must be letters, digits, '_', '.', '-' (it names a folder)")}
    if uspec.row is None:
        return {"ok": False, "error": "the URDF or robot_spec is not complete: " + "; ".join(uspec.missing),
                "missing": uspec.missing, "joints": uspec.joints, "links": uspec.links}
    row = uspec.row
    if camera and not row.get("camera_mount"):
        return {"ok": False, "error": "camera=true needs camera_mount {parent: <link>, xyz: [x, y, z]} in robot_spec",
                "missing": ["camera_mount"], "links": uspec.links}
    roots, lost = _package_roots(urdf, uspec.packages, given)
    if lost:
        return {"ok": False, "error": f"package:// roots not found for: {', '.join(lost)}; give robot_spec "
                                      '"packages": {"<name>": "<folder>"}', "missing": [f"packages.{n}" for n in lost]}
    gone = [f for f in uspec.inputs if not Path(f).is_file()]
    for m in uspec.meshes:
        for n, root in roots.items():
            if m.startswith(f"package://{n}/") and not (Path(root) / m[len(f"package://{n}/"):]).is_file():
                gone.append(str(Path(root) / m[len(f"package://{n}/"):]))
    if gone:
        return {"ok": False, "error": "mesh files of the URDF not found: " + ", ".join(gone), "missing_files": gone}
    return {"ok": True, "uspec": uspec, "row": row, "packages": roots, "urdf": urdf}


def _checker(scene: Any, spec: dict[str, Any]) -> Callable[[float, float, float], dict[str, Any]]:
    """check_place of this robot at (x, y, yaw), with the grid made once."""
    from agentic_sim_world_gen.robot_place import check_place, place_grid

    r, h = float(spec["radius"]), spec.get("height")
    grid = place_grid(scene, r, h)
    return lambda x, y, yaw: check_place(scene, r, x, y, h, spec.get("footprint"), yaw, grid)


def _fits(nav: Path, check: Callable[[float, float, float], dict[str, Any]]) -> list[str]:
    """The first places of nav/places.json the robot can be put at, the open floor before the others."""
    try:
        places = json.loads((nav / "places.json").read_text())["places"]
        free = (p["name"] for p in sorted(places, key=lambda p: p["name"] != "room") if not check(*_at(p))["blocked_by"])
        return list(itertools.islice(free, MAX_FITS))
    except (OSError, ValueError, KeyError, TypeError):  # only a hint: no map, or a broken one
        return []


def _map_small(nav: Path, model: str, spec: dict[str, Any]) -> list[str]:
    """The warning that nav/ was made for a smaller robot than this one, if it was."""
    rf = nav / "robot.json"
    small = footprint.map_warning(model, spec, json.loads(rf.read_text()).get("radius")) if rf.exists() else None
    return [small] if small else []


def _at(p: dict[str, Any]) -> tuple[float, float, float]:
    return float(p["x"]), float(p["y"]), float(p["yaw_deg"])


def _root_pose(base: tuple[float, float, float] | None, x: float, y: float, yaw: float) -> tuple[float, float, float]:
    """Where the root link goes so that base_link, at `base` (x, y [m], yaw [rad]) in it, is at (x, y, yaw [deg])."""
    if not base or not any(base):
        return x, y, yaw
    a = math.radians(yaw) - base[2]
    return (x - math.cos(a) * base[0] + math.sin(a) * base[1], y - math.sin(a) * base[0] - math.cos(a) * base[1],
            math.degrees(a))


def _in_base(lens: tuple[list[float], list[list[float]]], base: tuple[float, float, float], lift: float) -> dict[str, Any]:
    """robot.json's camera "lens" (as usd.robot.camera_lens_pose) from its place in the root link's frame: base_link is at
    `base` (x, y [m], yaw [rad]) in it, and it is `lift` [m] above the ground."""
    c, s = math.cos(base[2]), math.sin(base[2])

    def turned(v: list[float]) -> list[float]:
        return [round(c * v[0] + s * v[1], 4) + 0.0, round(c * v[1] - s * v[0], 4) + 0.0, round(v[2], 4) + 0.0]

    (x, y, z), axes = lens
    return {"xyz": turned([x - base[0], y - base[1], z + lift]), "axes": [turned(a) for a in axes]}


def add_robot(scene_dir: str | Path, model: str = "turtlebot3_burger", place: str | None = None,
              pose: tuple[float, float, float] | None = None, camera: bool = False,
              force: bool = False, urdf: str | Path | None = None,
              robot_spec: dict[str, Any] | str | Path | None = None,
              others: Sequence[Sequence[float]] = ()) -> dict[str, Any]:
    """Put `model` into the scene as a separate layer (ros/robot.usda, ros/robot.json). The pose is `pose`
    (x, y, yaw_deg), else the nav/places.json place `place`, else the first place of kind "start" (run nav_map first).
    It stands on the ground there (raised floors, sidewalks; a URDF with its drive wheels on it); a pose where it
    would overlap a wall, an object, a curb or a closed automatic door is refused (nothing written) unless `force`.
    `camera` adds an RGB-D camera (agentic_sim_world_gen.usd.robot.CAMERA). Running it again overwrites both files.
    `urdf` puts the user's URDF there instead of `model` (which is then ignored; the model is the URDF's robot name):
    Isaac Sim converts it once (cached in AGENTIC_SIM_WORLD_GEN_CACHE/urdf/), the result is copied to ros/urdf/<name>/ and
    robot.usda refers to it by a relative path. `robot_spec` (a dict or a JSON file) gives what the URDF cannot: a
    partial ROBOTS row (radius, footprint, height, lidar, camera_mount, drive ...; "packages" {name: folder} for package://).
    `others`: (x, y, yaw_deg) of further robots of the same model, named robot2, robot3, ...: checked like the first one's
    pose and against the robots before them, and written as "others" of robot.json. Their topics are the first one's under
    their name (/robot2/scan); the camera is the first robot's only."""
    from agentic_sim_world_gen.usd import robot as _robot  # needs pxr; imported here so the CLI starts without it

    if pose is not None and place is not None:
        return {"ok": False, "error": "give either a pose or a place, not both"}
    d = core._resolved_path(scene_dir).parent
    prep: dict[str, Any] | None = None
    if robot_spec is not None and urdf is None:
        return {"ok": False, "error": "robot_spec goes with a urdf"}
    if urdf is not None:
        prep = _prepare_urdf(urdf, robot_spec, camera)
        if not prep["ok"]:
            return prep
        model = prep["uspec"].name
    elif model not in _robot.ROBOTS:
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
        if not all(math.isfinite(v) for v in (x, y, yaw)):
            return {"ok": False, "error": f"the pose must be three finite numbers, got ({x}, {y}, {yaw})"}
    else:
        assert row is not None
        x, y, yaw = _at(row)
    spec = prep["row"] if prep else _robot.ROBOTS[model]
    warnings: list[str] = []
    # the root link may be above the ground (at the axle); a URDF's by what its wheels reach below it
    lift = max(0.0, -prep["uspec"].wheel_bottom) if prep else float(spec.get("root_z", 0.0))
    z = round(FLOOR_CLEARANCE + lift, 4)
    try:
        scene = core.load(d)
    except (FileNotFoundError, ValueError) as e:
        scene = None
        warnings.append(f"the position is not checked (no usable scene definition: {e}); put at z = {z} m")
    if scene is not None:
        check = _checker(scene, spec)
        chk = check(x, y, yaw)
        z = round(chk["z"] + lift, 4)
        if chk["blocked_by"]:
            what = ", ".join(chk["blocked_by"])
            size = f"footprint at yaw {yaw:.0f} deg" if spec.get("footprint") else f"radius {spec['radius']} m"
            if not force:
                fits = _fits(nav, check)
                return {"ok": False, "error": f"{model} ({size}) at ({x:.2f}, {y:.2f}) would overlap "
                                              f"{what}; give another pose or place"
                                              + (f" (it fits at: {', '.join(fits)})" if fits else "")
                                              + ", or force=true to put it there anyway",
                        "blocked_by": chk["blocked_by"], "fits_at": fits, "warnings": [*warnings, *_map_small(nav, model, spec)]}
            warnings.append(f"put at ({x:.2f}, {y:.2f}) although it overlaps {what} (force); it may be pushed away "
                            "or get stuck when the physics starts")
    mates: list[dict[str, Any]] = []  # robot.json's "others"
    taken = [(x, y)]
    for k, p in enumerate(others, 2):
        if len(p) != 3 or not all(math.isfinite(float(v)) for v in p):
            return {"ok": False, "error": f"the pose of robot{k} must be three finite numbers x, y, yaw_deg, got {tuple(p)}"}
        ox, oy, oyaw = (float(v) for v in p)
        oz, hits = round(FLOOR_CLEARANCE + lift, 4), []
        if scene is not None:
            chk = check(ox, oy, oyaw)
            oz, hits = round(chk["z"] + lift, 4), list(chk["blocked_by"])
        hits += [f"robot{i}" for i, at in enumerate(taken, 1) if math.dist(at, (ox, oy)) < 2 * float(spec["radius"]) + ROBOT_GAP]
        if hits:
            what = f"robot{k} at ({ox:.2f}, {oy:.2f}) {{}} {', '.join(hits)}"
            if not force:
                return {"ok": False, "error": what.format("would overlap") + "; give another pose, or force=true to put it there anyway",
                        "blocked_by": hits, "warnings": warnings}
            warnings.append(what.format("overlaps") + " (force); it may be pushed away or get stuck when the physics starts")
        taken.append((ox, oy))
        name = f"robot{k}"
        mates.append({"name": name, "prim": f"{_robot.ROBOT_PRIM}{k}", "pose": {"x": ox, "y": oy, "z": oz, "yaw_deg": oyaw},
                      "topics": {n: t if n == "clock" else f"/{name}{t}" for n, t in spec["topics"].items()}})
    out = d / ROS_DIR / "robot.usda"
    cached = None
    if prep:  # convert (or find) the URDF's USD and check it before anything is written into the scene
        from agentic_sim_world_gen.service import isaac as _isaac

        uspec = prep["uspec"]
        wheels = [spec["drive"]["left_joint"], spec["drive"]["right_joint"]]
        conv = _isaac.convert_urdf(prep["urdf"], uspec, wheels, prep["packages"])
        if not conv["ok"]:
            return conv
        cached = conv["cached"]
        src = Path(conv["dir"])
        usd_rel = conv["result"]["usd"]
        found = _inspect_urdf_usd(src / usd_rel, spec)
        if not found["ok"]:
            return {"ok": False, "error": f"the converted URDF does not match robot_spec: {found['error']}",
                    "joints": uspec.joints, "links": uspec.links}
        dest = d / ROS_DIR / URDF_DIR / model
        tmp = atomic.temp_for(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, tmp)  # installed below, after the layer is written
        spec = {**spec, "variants": {}, "frictionless": found["frictionless"]}
        scan_z = round(found["scan_z"] + lift, 4)  # above the ground
        if scan_z > 0 and "z" not in spec["lidar"]:
            spec["lidar"] = {**spec["lidar"], "z": scan_z}
        if found["camera_parent"] is not None:
            spec["camera_mount"] = {**spec["camera_mount"], "parent": found["camera_parent"]}
        if found["frame_prims"]:
            spec["frame_prims"] = {**spec.get("frame_prims", {}), **found["frame_prims"]}
        ref = f"{URDF_DIR}/{model}/{usd_rel}"
    else:
        ref = _robot.asset_ref(spec)
    try:
        base = prep["uspec"].base_in_root if prep else None
        roots = [(m["prim"], m["pose"]["z"], _root_pose(base, m["pose"]["x"], m["pose"]["y"], m["pose"]["yaw_deg"])) for m in mates]
        _robot.write_layer(usd, out, spec, ref, *_root_pose(base, x, y, yaw), z, camera=camera,
                           others=[(path, rx, ry, oz, ryaw) for path, oz, (rx, ry, ryaw) in roots])
        if prep:
            old = atomic.temp_for(dest)
            had = dest.exists()
            if had:
                os.rename(dest, old)
            try:
                os.rename(tmp, dest)
            except OSError:
                if had:
                    os.rename(old, dest)
                raise
            shutil.rmtree(old, ignore_errors=True)
    finally:
        if prep:
            shutil.rmtree(tmp, ignore_errors=True)
    warnings += _map_small(nav, model, spec)
    info = {"format_version": FORMAT_VERSION, "model": model, "prim": _robot.ROBOT_PRIM,
            "pose": {"x": x, "y": y, "z": z, "yaw_deg": yaw},
            "place": row["name"] if row else None,
            "topics": spec["topics"], "frames": spec["frames"], "radius": spec["radius"],
            "drive": spec["drive"], "lidar": spec["lidar"], "odom_hz": spec["odom_hz"]}
    if spec.get("footprint"):  # Nav2 uses it in place of the radius
        info["footprint"] = spec["footprint"]
    if spec.get("arm"):  # ros_run.py: /joint_states and /joint_command
        info["arm"] = spec["arm"]
    if spec.get("lift"):  # ros_run.py: /lift/command and /lift/position
        info["lift"] = spec["lift"]
    if spec.get("max_speed"):  # [m/s]; for the Nav2 parameters
        info["max_speed"] = spec["max_speed"]
    if spec.get("frame_prims"):  # frames whose prim in the asset has another name (ros_run.py)
        info["frame_prims"] = spec["frame_prims"]
    if mates:
        info["others"] = mates
    if camera:  # the camera's topics also go into "topics", the list the ROS 2 side checks
        cam = _robot.CAMERA
        lens = _in_base(found["lens"], prep["uspec"].base_in_root, lift) if prep else _robot.camera_lens_pose(spec)
        info["topics"] = {**spec["topics"], **{f"camera_{k}": v for k, v in cam["topics"].items()}}
        info["camera"] = {"prim": _robot.camera_prim(spec), "width": cam["width"], "height": cam["height"],
                          "hz": cam["hz"], "hfov_deg": cam["hfov_deg"], "lens": lens,
                          "topics": cam["topics"], "frames": cam["frames"]}
    (d / ROS_DIR / "robot.json").write_text(json.dumps(info, ensure_ascii=False, indent=1))
    return {"ok": True, "summary": f"{model} at ({x:.2f}, {y:.2f}), yaw {yaw:.0f} deg"
            + (f" ({row['name']})" if row else "") + (", with a camera" if camera else "")
            + "".join(f"; {m['name']} at ({m['pose']['x']:.2f}, {m['pose']['y']:.2f}), yaw {m['pose']['yaw_deg']:.0f} deg" for m in mates),
            "files": {"usd": str(out), "json": str(d / ROS_DIR / "robot.json")}, **info, "warnings": warnings,
            **({"urdf_cached": cached} if prep else {})}
