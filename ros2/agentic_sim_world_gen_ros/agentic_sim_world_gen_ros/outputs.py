"""Read and check agentic-sim-world-gen outputs (scene.resolved.json and nav/ files).

Standard library only: no rclpy, no mcp, no agentic-sim-world-gen import. The MCP server
wraps these functions; errors are raised as OutputsError.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

SUPPORTED_RESOLVED = 1
SUPPORTED_NAV = 1
SUPPORTED_ROBOT = 1

SCENE_FILE = "scene.resolved.json"
NAV_DIR = "nav"
NAV_JSONS = ("nav.json", "places.json", "robot.json")
NAV_HINT = "run agentic-sim-world-gen nav_map for this scene first"
ROS_DIR = "ros"
ROBOT_FILE = "robot.json"
ROBOT_HINT = "run agentic-sim-world-gen add-robot for this scene first"


class OutputsError(Exception):
    """A scene or its files cannot be used (message is user-facing)."""


def default_root() -> Path:
    return _expand(os.environ.get("AGENTIC_SIM_WORLD_GEN_OUT") or "~/agentic_sim_world_gen_scenes")


def _expand(value: str | Path) -> Path:
    try:
        return Path(value).expanduser()
    except RuntimeError as e:  # "~user" unknown or no home directory
        raise OutputsError(f"cannot expand {str(value)!r}: {e}") from None


def resolve_scene(scene: str, root: str | None = None) -> Path:
    """Return the scene folder for a name (under root) or an absolute path."""
    if not scene or not str(scene).strip():
        raise OutputsError("scene is empty")
    p = _expand(scene)
    if p.is_absolute():
        path = p
    else:
        if len(p.parts) != 1 or p.parts[0] in (".", ".."):
            raise OutputsError(f"scene {scene!r} must be a folder name under the root or an absolute path")
        path = (_expand(root) if root else default_root()) / p
    if not path.is_dir():
        raise OutputsError(f"scene folder not found: {path}")
    return path


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise OutputsError(f"missing file: {path}") from None
    except (OSError, ValueError) as e:
        raise OutputsError(f"cannot read {path}: {e}") from None


def _version(data: Any, supported: int, *, default: int | None) -> int:
    """Return format_version; raise OutputsError if bad or newer than supported."""
    if not isinstance(data, dict):
        raise OutputsError("top level is not a JSON object")
    v = data.get("format_version", default)
    if v is None:
        raise OutputsError("format_version is missing (output from before nav_map v1; rerun nav_map)")
    if isinstance(v, bool) or not isinstance(v, int):
        raise OutputsError(f"format_version is not an integer: {v!r}")
    if v > supported:
        raise OutputsError(f"format_version {v} is newer than supported {supported}; upgrade agentic_sim_world_gen_ros")
    return v


def _scene_version(path: Path) -> int:
    # A missing version in scene.resolved.json means 1 (same as agentic-sim-world-gen).
    return _version(_load(path / SCENE_FILE), SUPPORTED_RESOLVED, default=1)


def list_scenes(root: str | None = None) -> list[dict[str, Any]]:
    """List folders directly under root that contain scene.resolved.json."""
    base = _expand(root) if root else default_root()
    if not base.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir())
    except OSError as e:
        raise OutputsError(f"cannot list {base}: {e}") from None
    for d in entries:
        try:
            if not (d / SCENE_FILE).is_file():
                continue
        except OSError:  # a folder we may not search (lost+found): not a scene
            continue
        row: dict[str, Any] = {
            "name": d.name,
            "path": str(d.resolve()),
            "format_version": None,
            "nav": (d / NAV_DIR / "nav.json").is_file(),
            "supported": False,
        }
        try:
            row["format_version"] = _scene_version(d)
            row["supported"] = True
        except OutputsError as e:
            raw = _safe_raw_version(d / SCENE_FILE)
            row["format_version"] = raw
            row["problem"] = str(e)
        rows.append(row)
    return rows


def _safe_raw_version(path: Path) -> Any:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("format_version") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def check_scene(scene: str, root: str | None = None) -> dict[str, Any]:
    """Check versions and files. Returns {scene, files, ready, hint, robot}.

    ready covers the nav/ inputs only; robot (ros/robot.json from add-robot) is reported next to it.
    """
    d = resolve_scene(scene, root)
    files: list[dict[str, Any]] = []

    def add(rel: str, supported: int | None, default: int | None = None) -> dict[str, Any] | None:
        row: dict[str, Any] = {"file": rel, "format_version": None, "ok": False, "problem": None}
        files.append(row)
        p = d / rel
        if not p.is_file():
            row["problem"] = "missing"
            return None
        if supported is None:
            row["ok"] = True
            return None
        try:
            data = _load(p)
            row["format_version"] = _version(data, supported, default=default)
            row["ok"] = True
            return data
        except OutputsError as e:
            row["problem"] = str(e)
            return None

    add(SCENE_FILE, SUPPORTED_RESOLVED, default=1)
    for name in NAV_JSONS:
        add(f"{NAV_DIR}/{name}", SUPPORTED_NAV)
    yaml_row_ok = add(f"{NAV_DIR}/map.yaml", None) is None and files[-1]["ok"]
    if yaml_row_ok:
        pgm = _map_image(d / NAV_DIR / "map.yaml")
        if pgm is None:
            files.append(
                {"file": f"{NAV_DIR}/map.yaml", "format_version": None, "ok": False, "problem": "no 'image:' entry"}
            )
        else:
            rel = f"{NAV_DIR}/{pgm.name}" if pgm.parent == d / NAV_DIR else str(pgm)
            files.append(
                {
                    "file": rel,
                    "format_version": None,
                    "ok": pgm.is_file(),
                    "problem": None if pgm.is_file() else "missing",
                }
            )
    ready = all(f["ok"] for f in files)
    nav_missing = any(f["file"].startswith(NAV_DIR + "/") and not f["ok"] for f in files)
    return {
        "scene": str(d.resolve()),
        "files": files,
        "ready": ready,
        "hint": NAV_HINT if nav_missing else None,
        "robot": _robot_row(d),
    }


def _robot_row(d: Path) -> dict[str, Any]:
    """Describe ros/robot.json: {present, ok, problem, hint, model, pose, topics, ...}."""
    row: dict[str, Any] = {
        "file": f"{ROS_DIR}/{ROBOT_FILE}",
        "present": False,
        "ok": False,
        "format_version": None,
        "problem": None,
        "hint": None,
        "model": None,
        "pose": None,
        "topics": None,
    }
    p = d / ROS_DIR / ROBOT_FILE
    if not p.is_file():
        row["problem"] = "missing"
        row["hint"] = ROBOT_HINT
        return row
    row["present"] = True
    try:
        data = _load(p)
        row["format_version"] = _version(data, SUPPORTED_ROBOT, default=None)
    except OutputsError as e:
        row["problem"] = str(e)
        return row
    row["ok"] = True
    for key in ("model", "pose", "topics"):
        row[key] = data.get(key)
    if data.get("others"):  # further robots: [{name, prim, pose, topics}]
        row["others"] = data["others"]
    return row


def _map_image(yaml_path: Path) -> Path | None:
    """Return the image path named by map.yaml (minimal 'image:' line parse)."""
    try:
        text = yaml_path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        if sep and key.strip() == "image":
            val = val.split("#", 1)[0].strip().strip("'\"")
            if not val:
                return None
            try:
                img = _expand(val)
            except OutputsError:  # an unknown ~user: report the image as missing
                img = Path(val)
            return img if img.is_absolute() else yaml_path.parent / img
    return None


def nav_inputs(scene: str, root: str | None = None) -> dict[str, Any]:
    """Return places, robot and the absolute map.yaml path for Nav2."""
    report = check_scene(scene, root)
    if not report["ready"]:
        bad = "; ".join(f"{f['file']}: {f['problem']}" for f in report["files"] if not f["ok"])
        hint = f" ({report['hint']})" if report["hint"] else ""
        raise OutputsError(f"scene is not ready: {bad}{hint}")
    d = Path(report["scene"])
    nav = d / NAV_DIR
    places = _load(nav / "places.json")
    return {
        "scene": report["scene"],
        "frame": places.get("frame", "map"),
        "places": places.get("places", []),
        "robot": _load(nav / "robot.json"),
        "map_yaml": str((nav / "map.yaml").resolve()),
    }


ROS2_PKG_DIR = "ros2_pkg"
ROS2_PKG_HINT = "run agentic-sim-world-gen ros2-pkg for this scene first"


# agentic_sim_world_gen.preview.page: preview.json keeps made_from.usd, the scene_hash the last compose wrote scene.usda from;
# scene_hash leaves out the spec fields that never reach the USD (NOT_IN_USD). Copied here (no agentic-sim-world-gen import);
# tests/test_ros2_usd_fresh.py checks both give the same answer.
PREVIEW_STATE = "preview.json"
NOT_IN_USD = ("notes", "assumptions", "requirements", "layout_options", "mood", "contrast", "decor_skipped", "lang")


def scene_hash(d: Path) -> str:
    """agentic_sim_world_gen.preview.page.scene_hash: the scene as the USD sees it."""
    try:
        raw = (d / SCENE_FILE).read_bytes()
    except OSError:
        return ""
    try:
        data = json.loads(raw)
        spec = data.get("spec", {})
        if any(k in spec for k in NOT_IN_USD):
            for k in NOT_IN_USD:
                spec.pop(k, None)
            raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    except (ValueError, AttributeError):
        pass
    return hashlib.sha1(raw).hexdigest()[:16]


def usd_stale(scene_dir: str | Path) -> str | None:
    """A warning when scene.usda was composed from another version of the scene: an edit (move_object ...) was not
    composed, and ros/robot.usda, which takes scene.usda as a sublayer, still shows the old layout. Judged by the
    hash compose_scene records in preview.json (file times are not: compose saves the scene again after the USD).
    None when it is current, or when there is no scene.usda or no record to judge by."""
    d = Path(scene_dir)
    if not (d / "scene.usda").exists():
        return None
    try:
        made = (json.loads((d / PREVIEW_STATE).read_text()).get("made_from") or {}).get("usd")
    except (OSError, ValueError, AttributeError):
        return None
    if not made or made == scene_hash(d):
        return None
    return ("scene.usda was composed from an earlier version of the scene: Isaac Sim shows the layout before the "
            "last edit; run compose_scene (then nav_map, ros2_package) and start again")


def ros2_package(scene: str, root: str | None = None) -> dict[str, Any]:
    """Return {scene, name, path} of the generated package under <scene>/ros2_pkg/<name>/."""
    d = resolve_scene(scene, root)
    base = d / ROS2_PKG_DIR
    found: list[tuple[str, Path]] = []
    if base.is_dir():
        for sub in sorted(base.iterdir()):
            meta = sub / "agentic_sim_world_gen.json"
            if not (sub.is_dir() and meta.is_file()):
                continue
            try:
                data = _load(meta)
            except OutputsError:
                continue
            name = data.get("name") if isinstance(data, dict) else None
            found.append((name if isinstance(name, str) and name else sub.name, sub))
    if not found:
        raise OutputsError(f"no generated package under {base}: {ROS2_PKG_HINT}")
    name, path = found[0]
    return {"scene": str(d.resolve()), "name": name, "path": str(path.resolve())}


def _half_width(robot: Any) -> float | None:
    """Half the width [m] the robot of robot.json needs to drive straight: its footprint's largest |y|, else its radius."""
    if not isinstance(robot, dict):
        return None
    try:
        return max(abs(float(y)) for _, y in robot["footprint"])
    except (KeyError, TypeError, ValueError):
        return robot.get("radius")


def eval_inputs(scene: str, root: str | None = None) -> dict[str, Any]:
    """Return what nav2_eval needs: places, both robot radii, objects and narrow routes.

    objects: [{id, x, y}] from scene.resolved.json spec.objects[].position (centres only).
    routes: nav.json routes that carry an 'at' point, as [{to, width_m, at, tight}].
    """
    ni = nav_inputs(scene, root)
    d = Path(ni["scene"])
    resolved = _load(d / SCENE_FILE)
    objects: list[dict[str, Any]] = []
    spec = resolved.get("spec") if isinstance(resolved, dict) else None
    for o in (spec or {}).get("objects") or []:
        pos = o.get("position") if isinstance(o, dict) else None
        if isinstance(pos, (list, tuple)) and len(pos) >= 2 and o.get("id"):
            objects.append({"id": str(o["id"]), "x": float(pos[0]), "y": float(pos[1])})
    nav = _load(d / NAV_DIR / "nav.json")
    routes: list[dict[str, Any]] = []
    for r in (nav.get("routes") or []) if isinstance(nav, dict) else []:
        at = r.get("at") if isinstance(r, dict) else None
        if isinstance(at, (list, tuple)) and len(at) >= 2:
            routes.append(
                {"to": r.get("to"), "width_m": r.get("width_m"), "at": [float(at[0]), float(at[1])],
                 "tight": bool(r.get("tight"))}
            )
    ros_robot = _load(d / ROS_DIR / ROBOT_FILE) if (d / ROS_DIR / ROBOT_FILE).is_file() else {}
    return {
        "scene": ni["scene"],
        "scene_format_version": _scene_version(d),
        "places": ni["places"],
        "map_radius_m": (ni["robot"] or {}).get("radius"),
        "robot_radius_m": ros_robot.get("radius") if isinstance(ros_robot, dict) else None,
        "robot_half_width_m": _half_width(ros_robot),
        "objects": objects,
        "routes": routes,
        "nav_map": str(d / NAV_DIR / "map.pgm"),
    }
