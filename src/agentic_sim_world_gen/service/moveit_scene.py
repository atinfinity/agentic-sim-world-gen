"""service: a composed scene as a MoveIt 2 planning scene. The shapes are made in agentic_sim_world_gen.moveit_scene."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.moveit_scene import FACE_LIMIT
from agentic_sim_world_gen.service.map3d import _open, unplaced
from agentic_sim_world_gen.service.ros2_pkg import _usd_fresh

MOVEIT_DIR = "moveit"
WITHIN = 2.0  # [m] around the base: more than the reach of the arms people put on a desk


def moveit_scene(scene_dir: str | Path, at: Sequence[float] | None = None, within: float | None = None,
                 skip: Sequence[str] = (), max_triangles: int = FACE_LIMIT) -> dict[str, Any]:
    """Write <scene>/moveit/<name>.scene: the visible geometry of scene.usda, one collision object per scene object,
    wall, floor and so on. at: x, y, z [m] and yaw [deg] of the arm's base in the scene; the file is then in the
    frame of the base and has only what is `within` meters of it. The .json beside it says which drawers and doors open, and how. skip: ids to leave out, of an object, of one unit of a row (racks_r0c0) or of the row."""
    try:
        from pxr import Tf
    except ImportError:
        return {"ok": False, "error": "moveit_scene needs pxr; install usd-core (the `usd` extra)"}
    from agentic_sim_world_gen import atomic, map3d
    from agentic_sim_world_gen import moveit_scene as m
    from agentic_sim_world_gen.preview.page import scene_hash
    from agentic_sim_world_gen.ros2_pkg import normalize_name
    from agentic_sim_world_gen.usd import moving_parts

    if at is not None and (len(at) != 4 or not all(map(math.isfinite, at))):
        return {"ok": False, "error": "at must be four numbers: x y z [m] and yaw [deg]"}
    if within is not None and not (math.isfinite(within) and within > 0):
        return {"ok": False, "error": f"within must be positive, got {within}"}
    if max_triangles < 1:
        return {"ok": False, "error": f"max_triangles must be positive, got {max_triangles}"}
    if within is not None and at is None:
        return {"ok": False, "error": "within is measured from the base of the arm; give at too"}
    d = core._resolved_path(scene_dir).parent
    usd = d / "scene.usda"
    if not usd.exists() and (d / "building.json").exists():
        return {"ok": False, "error": f"{d} is a building; run this on the scene of a floor"}
    if not usd.exists():
        return {"ok": False, "error": f"{usd} not found; run compose_scene first"}
    try:
        with core.usd_lock:
            if not _usd_fresh(d):
                return {"ok": False, "error": "scene.usda was composed from an earlier version of the scene; run compose_scene first"}
            try:
                scene = core.load(scene_dir)
            except (FileNotFoundError, ValueError) as e:
                return {"ok": False, "error": str(e)}
            made_from = scene_hash(d)
            stage = _open(usd)
            geo = map3d.read(stage, closed_doors=True)
            joints = moving_parts.read(stage)
    except (Tf.ErrorException, ValueError) as e:
        return {"ok": False, "error": f"cannot read {usd}: {e}; run compose_scene again"}
    ids = {m.name_of(p.path) for p in geo.parts}
    lost = {p.split("/")[3] for paths in geo.lost.values() for p in paths if p.startswith("/World/Objects/")}
    # an object of the scene is only itself, also when nothing of it is on the stage: not the door of the same name
    absent = unplaced(scene, geo)
    own = {o.id: {n for n in ids if f"{n}/".startswith(f"{o.id}/")} for o in scene.spec.objects}
    left_out = {s: own[s] if s in own else m.named(ids, s) for s in skip}
    if unknown := [s for s, names in left_out.items() if not names and s not in {*absent, *geo.missing, *lost}]:
        return {"ok": False, "error": f"no {', '.join(unknown)} to skip; there are {', '.join(sorted(ids))}"}
    base = None if at is None else (at[0], at[1], at[2], math.radians(at[3]))
    near = (within or WITHIN) if base else None
    objs = m.objects([p for p in geo.parts if not any(m.name_of(p.path) in names for names in left_out.values())],
                     base, near, max_triangles)
    empty = [o.id for o in objs if not o.triangles]
    objs = [o for o in objs if o.triangles]
    if not objs:
        return {"ok": False, "error": f"nothing within {near} m of the base" if base else "nothing to write"}
    warnings = []
    if empty:
        warnings.append(f"not in the file, no surface: {', '.join(empty)}")
    if gone := [i for i in geo.missing if i not in skip]:
        warnings.append(f"not in the file, their asset did not load: {', '.join(gone)}")
    if absent := [i for i in absent if i not in skip]:
        warnings.append(f"not in the file, they have no asset or no position: {', '.join(absent)}")
    if geo.skipped:
        warnings.append("not in the file, no surface to read: " + ", ".join(f"{n} {k}" for k, n in sorted(geo.skipped.items())))
    for why, names in geo.lost.items():
        warnings.append(f"not in the file, {why}: {', '.join(names[:5])}" + (f" and {len(names) - 5} more" if len(names) > 5 else ""))
    if big := [o.id for o in objs if len(o.triangles) > max_triangles]:
        warnings.append(f"still more than {max_triangles} triangles, made as coarse as allowed: {', '.join(big[:5])}"
                        + (f" and {len(big) - 5} more" if len(big) > 5 else ""))
    moving = m.moving(joints, objs, base)
    name = normalize_name(d.resolve().name)
    dest = d / MOVEIT_DIR / f"{name}.scene"
    try:
        dest.parent.mkdir(exist_ok=True)
        atomic.write(dest, m.text(name, objs))
        # for a reader that has to know whether the file still fits the scene (carry_eval), and what of it opens (open_eval, fetch_eval)
        atomic.write(dest.with_suffix(".json"), json.dumps({"frame": "base" if base else "map", "at": list(at) if at else None,
                                                            "made_from": made_from, "moving": moving}))
    except OSError as e:
        return {"ok": False, "error": f"cannot write {dest}: {e}"}
    rows = [{"id": o.id, "triangles": len(o.triangles),
             **({"triangles_before": o.before, "moved_up_to": round(o.cell * math.sqrt(3), 4)} if o.cell else {})} for o in objs]
    return {"ok": True, "summary": f"{len(objs)} collision object(s), {sum(len(o.triangles) for o in objs)} triangles -> {dest}",
            "files": {"scene": str(dest)}, "frame": "base" if base else "map", "objects": rows,
            **({"moving": [{k: v for k, v in p.items() if k != "triangles"} for p in moving]} if moving else {}),
            **({"warnings": warnings} if warnings else {})}
