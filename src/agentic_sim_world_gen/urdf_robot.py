"""Read a user's URDF into one ROBOTS row. Pure: xml.etree only, no pxr and no Isaac.

The URDF gives the drive joints, the wheel separation and radius (when the wheel's collision is a cylinder) and the
frames. What it cannot give (radius, height, lidar, camera_mount, optional footprint and max_speed) comes from the user's spec, a dict shaped like one
ROBOTS row (a partial one). `urdf_spec` returns the row, or what is missing.
"""
from __future__ import annotations

import hashlib
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import footprint

TOPICS = {"clock": "/clock", "tf": "/tf", "tf_static": "/tf_static", "scan": "/scan", "odom": "/odom",
          "cmd_vel": "/cmd_vel"}
SCAN_LINKS = ("base_scan", "lidar", "laser", "scan", "lidar_link", "laser_link", "base_laser", "laser_frame")
LIDAR_REQUIRED = ("rays", "range_min", "range_max", "hz")
# the keys of robot_spec; another one is refused (_unknown)
SPEC_KEYS = ("radius", "height", "footprint", "max_speed", "drive", "lidar", "frames", "frame_prims", "topics", "odom_hz",
             "camera_mount", "frictionless", "packages")
DRIVE_KEYS = ("left_joint", "right_joint", "wheel_radius", "wheel_separation")
LIDAR_KEYS = (*LIDAR_REQUIRED, "z", "intensity")
FRAME_KEYS = ("odom", "base_link", "base_scan")
CAMERA_KEYS = ("parent", "xyz")
DEFAULT_INTENSITY = 200.0


@dataclass
class UrdfSpec:
    name: str = ""  # the <robot name>
    row: dict[str, Any] | None = None  # a ROBOTS row without asset / variants; None if `missing` is not empty
    missing: list[str] = field(default_factory=list)  # keys (and why) that neither the URDF nor the spec gave
    joints: dict[str, dict[str, Any]] = field(default_factory=dict)  # joint name -> type, parent, child, xyz
    links: list[str] = field(default_factory=list)
    packages: list[str] = field(default_factory=list)  # package names in package:// mesh paths
    meshes: list[str] = field(default_factory=list)  # mesh filenames as written
    inputs: list[str] = field(default_factory=list)  # local files whose bytes the conversion depends on
    wheel_bottom: float = 0.0  # [m] lowest point of the drive wheels in the root link's frame
    base_in_root: tuple[float, float, float] = (0.0, 0.0, 0.0)  # base_link in the root link's frame: x, y [m], yaw [rad]

    @property
    def ok(self) -> bool:
        return self.row is not None


def _floats(text: str | None, where: str) -> list[float]:
    try:
        vals = [float(v) for v in (text or "").split()]
    except ValueError:
        raise ValueError(f"{where}: {text!r} is not numbers"
                         + ("; expand the xacro first (xacro robot.urdf.xacro > robot.urdf)" if "$" in (text or "") else "")
                         ) from None
    return (vals + [0.0] * 3)[:3]


def _rotated(rpy: list[float], v: list[float]) -> list[float]:
    """v turned by a URDF rpy: about the fixed x, then y, then z axis."""
    x, y, z = v
    (cr, sr), (cp, sp), (cw, sw) = ((math.cos(a), math.sin(a)) for a in rpy)
    y, z = cr * y - sr * z, sr * y + cr * z
    x, z = cp * x + sp * z, -sp * x + cp * z
    return [cw * x - sw * y, sw * x + cw * y, z]


def _num(v: Any) -> bool:
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:  # an int too large for a float
        return False


def _unknown(user: dict[str, Any]) -> list[str]:
    """Keys nobody reads: a misspelled one would leave the value of the URDF in place without a word."""
    out = []
    for where, d, known in (("", user, SPEC_KEYS), ("drive.", user.get("drive"), DRIVE_KEYS),
                            ("lidar.", user.get("lidar"), LIDAR_KEYS), ("frames.", user.get("frames"), FRAME_KEYS),
                            ("topics.", user.get("topics"), (*TOPICS, "reset_pose")),
                            ("camera_mount.", user.get("camera_mount"), CAMERA_KEYS)):
        for k in d if isinstance(d, dict) else ():
            if k not in known:
                out.append(f"{where}{k} (unknown key; one of: {', '.join(known)})")
    return out


def _names(v: Any) -> bool:
    return isinstance(v, dict) and all(isinstance(s, str) and s for s in v.values())


def _to_root(joints: dict[str, dict[str, Any]], link: str, at: list[float], axis: list[float]) -> tuple[list[float], list[float]]:
    """A point [m] and a direction in a link's frame, in the frame of the URDF's root link (all joints at 0)."""
    by_child = {j["child"]: j for j in joints.values()}
    seen: set[str] = set()
    while link in by_child and link not in seen:  # up to the root link; seen: a loop in a broken file
        seen.add(link)
        j = by_child[link]
        at = [v + o for v, o in zip(_rotated(j["rpy"], at), j["xyz"])]
        axis = _rotated(j["rpy"], axis)
        link = j["parent"]
    return at, axis


def _joint_in_root(joints: dict[str, dict[str, Any]], name: str) -> tuple[list[float], list[float]]:
    """(origin [m], axis) of a joint in the frame of the URDF's root link."""
    j = joints[name]
    return _to_root(joints, j["parent"], j["xyz"], _rotated(j["rpy"], j["axis"]))


def _axis_in(joints: dict[str, dict[str, Any]], name: str, link: str) -> list[float]:
    """The axis of a joint in the frame of `link`."""
    axis = _joint_in_root(joints, name)[1]
    xyz = [_to_root(joints, link, [0.0] * 3, e)[1] for e in ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])]
    return [sum(a * b for a, b in zip(axis, e)) for e in xyz]


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def hash_inputs(spec: UrdfSpec, urdf_path: str | Path) -> str:
    """sha256 over the URDF bytes and the local mesh files it names (package:// ones are not read here)."""
    h = hashlib.sha256(Path(urdf_path).read_bytes())
    for p in sorted(spec.inputs):
        h.update(p.encode())
        h.update(Path(p).read_bytes())
    return h.hexdigest()


def urdf_spec(urdf_path: str | Path, user_spec: dict[str, Any] | None = None) -> UrdfSpec:
    """Parse `urdf_path`; fill a ROBOTS row from it and `user_spec` (the user's keys win). ValueError if the file is
    not a URDF; a missing value is reported in `.missing` (with `.joints` to choose from), not raised."""
    path = Path(urdf_path)
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as e:
        raise ValueError(f"cannot read {path}: {e}") from e
    if root.tag != "robot" or not root.get("name"):
        raise ValueError(f"{path} is not a URDF (needs <robot name=...>)")
    user = dict(user_spec or {})
    out = UrdfSpec(name=root.get("name", ""))

    links = {l.get("name", ""): l for l in root.findall("link")}
    out.links = list(links)
    for j in root.findall("joint"):
        origin = j.find("origin")
        parent, child, axis = j.find("parent"), j.find("child"), j.find("axis")
        where = f"{path}: joint {j.get('name', '')!r}"
        out.joints[j.get("name", "")] = {
            "type": j.get("type", ""), "parent": parent.get("link", "") if parent is not None else "",
            "child": child.get("link", "") if child is not None else "",
            "xyz": _floats(origin.get("xyz") if origin is not None else None, f"{where} xyz"),
            "rpy": _floats(origin.get("rpy") if origin is not None else None, f"{where} rpy"),
            "axis": _floats(axis.get("xyz") if axis is not None else "1 0 0", f"{where} axis")}  # 1 0 0: URDF's default
    for m in root.iter("mesh"):
        fn = m.get("filename", "")
        if not fn:
            continue
        out.meshes.append(fn)
        if fn.startswith("package://"):
            pkg = fn[len("package://"):].split("/", 1)[0]
            if pkg not in out.packages:
                out.packages.append(pkg)
        else:
            local = Path(fn.removeprefix("file://"))
            if not local.is_absolute():
                local = path.parent / local
            out.inputs.append(str(local))

    missing = out.missing
    names = ", ".join(f"{n} ({j['type']})" for n, j in out.joints.items()) or "none"

    def wheel_radius(joint: str) -> float | None:
        link = links.get(out.joints.get(joint, {}).get("child", ""))
        if link is None:
            return None
        for c in link.findall("collision"):
            cyl = c.find("geometry/cylinder")
            if cyl is not None and cyl.get("radius"):
                return _floats(cyl.get("radius"), f"{path}: wheel cylinder radius")[0]
        return None

    missing += _unknown(user)

    # drive: the user's names, else the two continuous joints (left = the larger y)
    drive_in = user.get("drive")
    drive: dict[str, Any] = {}
    if isinstance(drive_in, dict):
        drive = dict(drive_in)
        for k in ("left_joint", "right_joint"):
            if k in drive and not (isinstance(drive[k], str) and drive[k]):
                missing.append(f"drive.{k} (must be a joint name, got {drive.pop(k)!r}; joints: {names})")
    elif drive_in is not None:
        missing.append(f"drive (must be an object, got {drive_in!r})")
    cont = [n for n, j in out.joints.items() if j["type"] == "continuous"]
    if not (drive.get("left_joint") and drive.get("right_joint")):
        if len(cont) == 2 and len({out.joints[n]["parent"] for n in cont}) > 1:
            # y of a joint origin is in its parent's frame: with two parents it says nothing about left and right
            missing.append("drive.left_joint / drive.right_joint (the two continuous joints hang on different parent "
                           f"links, so which is left is not guessed; joints: {names})")
        elif len(cont) == 2:
            left, right = sorted(cont, key=lambda n: -out.joints[n]["xyz"][1])
            drive.setdefault("left_joint", left)
            drive.setdefault("right_joint", right)
        else:
            missing.append(f"drive.left_joint / drive.right_joint (continuous joints: {len(cont)}, need 2; joints: {names})")
    bad = [f"drive.{k} {drive[k]!r} is not a joint (joints: {names})" for k in ("left_joint", "right_joint")
           if drive.get(k) and drive[k] not in out.joints]
    missing += bad
    if drive.get("left_joint") and drive.get("left_joint") == drive.get("right_joint"):
        missing.append(f"drive.left_joint / drive.right_joint (both are {drive['left_joint']!r}; joints: {names})")
    if drive.get("left_joint") and drive.get("right_joint") and not bad:
        same_parent = out.joints[drive["left_joint"]]["parent"] == out.joints[drive["right_joint"]]["parent"]
        if "wheel_separation" not in drive and not same_parent:
            missing.append("drive.wheel_separation (the wheel joints hang on different parent links)")
        elif "wheel_separation" not in drive:
            sep = abs(out.joints[drive["left_joint"]]["xyz"][1] - out.joints[drive["right_joint"]]["xyz"][1])
            if sep > 0:
                drive["wheel_separation"] = round(sep, 6)
            else:
                missing.append("drive.wheel_separation (the two wheel joints are at the same y)")
        if "wheel_radius" not in drive:
            r = wheel_radius(drive["left_joint"])
            if r:
                drive["wheel_radius"] = r
            else:
                missing.append("drive.wheel_radius (the wheel's collision is not a cylinder)")
    for k in ("wheel_radius", "wheel_separation"):
        if k in drive and not (_num(drive[k]) and drive[k] > 0):
            missing.append(f"drive.{k} (must be a positive number, got {drive[k]!r})")

    # frames
    frames_in = user.get("frames")
    if frames_in is not None and not _names(frames_in):
        missing.append(f"frames (must be an object of link names, got {frames_in!r})")
        frames_in = None
    frames = dict(frames_in or {})
    frames.setdefault("odom", "odom")
    if "base_link" not in frames:
        if "base_link" in links:
            frames["base_link"] = "base_link"
        else:
            missing.append(f"frames.base_link (no link named base_link; links: {', '.join(links)})")
    if "base_scan" not in frames:
        found = next((n for n in SCAN_LINKS if n in links), None)
        if found:
            frames["base_scan"] = found
        else:
            missing.append(f"frames.base_scan (no link named one of {', '.join(SCAN_LINKS)}; links: {', '.join(links)})")
    for k in ("base_link", "base_scan"):
        if k in frames and frames[k] not in links:
            missing.append(f"frames.{k} {frames[k]!r} is not a link (links: {', '.join(links)})")

    if frames.get("base_link") in links:
        at, ex = _to_root(out.joints, frames["base_link"], [0.0] * 3, [1.0, 0.0, 0.0])
        up = _to_root(out.joints, frames["base_link"], [0.0] * 3, [0.0, 0.0, 1.0])[1]
        if not up[2] > 0.999:  # not: a NaN is refused too
            missing.append(f"frames.base_link ({frames['base_link']!r} is tilted against the URDF's root link; /odom and /scan "
                           "need a level one: name another link or change the joint's rpy)")
        else:
            out.base_in_root = (at[0], at[1], math.atan2(ex[1], ex[0]))

    if not bad and frames.get("base_link") in links:
        # ros_run.py turns both wheels by +v/r to go forward (x of base_link): right only about an axis to the left (y)
        for k in ("left_joint", "right_joint"):
            if drive.get(k):
                ax = _axis_in(out.joints, drive[k], frames["base_link"])
                if not (ax[1] > 0 and ax[1] >= 0.9 * math.hypot(*ax)):  # not: a NaN is refused too
                    missing.append(f"drive.{k} (the axis of {drive[k]!r} is ({', '.join(f'{v + 0.0:.2g}' for v in ax)}) seen "
                                   f"from {frames['base_link']}; it must point left (0, 1, 0), or the robot does not go "
                                   "forward on /cmd_vel: change <axis> in the URDF)")

    # what only the user knows
    for k in ("radius", "height"):
        if user.get(k) is None:
            missing.append(k)
        elif not (_num(user[k]) and user[k] > 0):
            missing.append(f"{k} (must be a positive number, got {user[k]!r})")
    if user.get("odom_hz") is not None and not (_num(user["odom_hz"]) and user["odom_hz"] > 0):
        missing.append(f"odom_hz (must be a positive number, got {user['odom_hz']!r})")
    for k, what in (("topics", "topic names"), ("frame_prims", "prim paths")):
        if user.get(k) is not None and not _names(user[k]):
            missing.append(f"{k} (must be an object of {what}, got {user[k]!r})")
    if _names(user.get("frame_prims") or {}):
        known = [frames[k] for k in ("base_link", "base_scan") if frames.get(k)]
        missing += [f"frame_prims.{k} (not a frame of this robot: {', '.join(known)})"
                    for k in user.get("frame_prims") or {} if k not in known]
    fp = user.get("footprint")
    if fp is not None and (why := footprint.problem(fp, user.get("radius"))):
        missing.append(f"footprint ({why})")
    speed = user.get("max_speed")
    if speed is not None and not (_num(speed) and speed > 0):
        missing.append(f"max_speed (must be a positive number, got {speed!r})")
    lidar_in = user.get("lidar") or {}
    if not isinstance(lidar_in, dict):
        missing.append("lidar (must be an object)")
        lidar_in = {}
    lidar = dict(lidar_in)
    missing += [f"lidar.{k}" for k in LIDAR_REQUIRED if k not in lidar]
    for k in LIDAR_REQUIRED:
        if k in lidar and not (_num(lidar[k]) and lidar[k] > 0):
            missing.append(f"lidar.{k} (must be a positive number, got {lidar[k]!r})")
    if _num(lidar.get("rays")) and lidar["rays"] > 0:
        if lidar["rays"] == int(lidar["rays"]):
            lidar["rays"] = int(lidar["rays"])
        else:
            missing.append(f"lidar.rays (must be a whole number, got {lidar['rays']!r})")
    if "z" in lidar and not (_num(lidar["z"]) and lidar["z"] > 0):  # optional: read from the converted URDF
        missing.append(f"lidar.z (must be a positive number, got {lidar['z']!r})")
    if all(_num(lidar.get(k)) for k in ("range_min", "range_max")) and lidar["range_min"] >= lidar["range_max"]:
        missing.append("lidar.range_min (must be less than lidar.range_max)")
    lidar.setdefault("intensity", DEFAULT_INTENSITY)
    if not _num(lidar["intensity"]):
        missing.append(f"lidar.intensity (must be a number, got {lidar['intensity']!r})")
    cam = user.get("camera_mount")
    if cam is not None and not (isinstance(cam, dict) and isinstance(cam.get("parent"), str)
                                and isinstance(cam.get("xyz"), (list, tuple)) and len(cam["xyz"]) == 3
                                and all(_num(v) for v in cam["xyz"])):
        missing.append("camera_mount (needs parent: str and xyz: 3 numbers)")
    fl = user.get("frictionless")
    if fl is not None and not (isinstance(fl, (list, tuple)) and all(isinstance(v, str) for v in fl)):
        missing.append("frictionless (must be a list of link names)")
    if user.get("packages") is not None and not isinstance(user["packages"], dict):
        missing.append("packages (must be an object {name: folder})")

    if not bad and all(drive.get(k) for k in ("left_joint", "right_joint")) and _num(drive.get("wheel_radius")):
        out.wheel_bottom = min(_joint_in_root(out.joints, drive[k])[0][2] for k in ("left_joint", "right_joint")) - drive["wheel_radius"]
    if missing:
        return out
    row: dict[str, Any] = {
        "radius": user["radius"], "height": user["height"], "topics": _merge(TOPICS, user.get("topics") or {}),
        "frames": frames, "drive": drive, "lidar": lidar, "frictionless": list(user.get("frictionless") or []),
        "odom_hz": 30 if user.get("odom_hz") is None else user["odom_hz"]}
    if fp is not None:
        row["footprint"] = [[float(x), float(y)] for x, y in fp]
    if speed is not None:
        row["max_speed"] = float(speed)
    if user.get("frame_prims"):
        row["frame_prims"] = dict(user["frame_prims"])
    if cam is not None:
        row["camera_mount"] = cam
    out.row = row
    return out
