"""map_3d: a point cloud and an OctoMap of the composed scene, from its USD (agentic_sim_world_gen.map3d)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.service.ros2_pkg import _usd_fresh

if TYPE_CHECKING:
    from agentic_sim_world_gen.map3d import Geometry
    from agentic_sim_world_gen.scene.spec import ResolvedScene

NAV_DIR = "nav"


def _open(usd: Path) -> Any:
    """The stage as it is on the disk: another process may have composed it again while a layer of it is open here.
    Only with core.usd_lock: a reload drops what a compose of this process has not saved yet."""
    from pxr import Sdf, Usd

    from agentic_sim_world_gen.assets.remote_layers import openable_copy
    from agentic_sim_world_gen.usd.reset_parts import cache_dir

    if (layer := Sdf.Layer.Find(str(usd))) is not None:
        layer.Reload(True)
    stage = Usd.Stage.Open(str(openable_copy(usd, cache_dir()) or usd))
    stage.Reload()  # the layers it refers to
    return stage


def unplaced(scene: ResolvedScene, geo: Geometry) -> list[str]:
    """Objects of the scene that compose_scene left out: no asset was found for them, or no position. The stage does
    not have them, so map3d.read cannot miss them. Not the object of a window or a door that compose_scene built itself."""
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.usd.window import unfilled_windows

    there = {p.path.split("/")[3] for p in geo.parts if p.path.startswith("/World/Objects/")}
    with_asset = {p.object_id for p in scene.placements if p.asset is not None}
    room = RoomGeometry(scene.spec.room)
    filled = {o.opening for o in scene.spec.objects if o.opening and o.id in with_asset}
    built = {o.id for _, o in unfilled_windows(room, filled)} | {o.id for w in room.walls for o in w.openings if o.style != "open"}
    return [o.id for o in scene.spec.objects if (o.id not in with_asset or o.position is None)
            and o.id not in there and o.id not in geo.missing and o.opening not in built]


def map_3d(scene_dir: str | Path, resolution: float = 0.05, closed_doors: bool = False) -> dict[str, Any]:
    """Write nav/map3d.pcd (binary, x y z), nav/map3d.bt (OctoMap) and nav/map3d.json (what is in them) from the visible
    geometry of scene.usda, in the frame of nav/map.yaml. Runs without Isaac Sim; assets that are referenced by URL
    are downloaded into AGENTIC_SIM_WORLD_GEN_CACHE. closed_doors: keep the panels of the automatic doors, closed as authored."""
    try:
        from pxr import Tf
    except ImportError:
        return {"ok": False, "error": "map_3d needs pxr; install usd-core (the `usd` extra)"}
    from agentic_sim_world_gen import atomic, map3d, nav
    from agentic_sim_world_gen.preview.page import scene_hash

    d = core._resolved_path(scene_dir).parent
    if not (math.isfinite(resolution) and resolution > 0):
        return {"ok": False, "error": f"resolution must be positive, got {resolution}"}
    usd = d / "scene.usda"
    if not usd.exists():
        return {"ok": False, "error": f"{usd} not found; run compose_scene first"}
    made = scene_hash(d)  # before anything is read: an edit while the map is made leaves it stale
    try:
        with core.usd_lock:
            if not _usd_fresh(d):  # the floors come from the scene, the geometry from the USD
                return {"ok": False, "error": "scene.usda was composed from an earlier version of the scene; run compose_scene first"}
            scene = core.load(scene_dir)
            try:
                geo = map3d.read(_open(usd), closed_doors)
            except Tf.ErrorException as e:
                return {"ok": False, "error": f"cannot read {usd}: {e}; run compose_scene again"}
        m, warnings = map3d.build(scene, geo, resolution)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if not m.points:
        return {"ok": False, "error": f"no surface next to free space at {m.box.res} m, the map would be empty; "
                "use a smaller resolution, or look at the scene with check"}
    if geo.missing:
        warnings.append(f"not in the map, their asset did not load: {', '.join(geo.missing)}")
    if absent := unplaced(scene, geo):
        warnings.append(f"not in the map, they have no asset or no position: {', '.join(absent)}")
    if geo.skipped:
        warnings.append("not in the map, no surface to read: " + ", ".join(f"{n} {k}" for k, n in sorted(geo.skipped.items())))
    for why, names in geo.lost.items():
        more = f" and {len(names) - 5} more" if len(names) > 5 else ""
        warnings.append(f"not in the map, {why}: {', '.join(names[:5])}{more}")
    b = m.box
    rep = {"resolution": b.res, "points": len(m.points),
           "bounds": [[round(v * b.res, 6) for v in lo] for lo in ((b.x0, b.y0, b.z0), (b.x0 + b.nx, b.y0 + b.ny, b.z0 + b.nz))],
           "voxels": {"occupied": len(m.points), "free": sum(r.bit_count() for r in m.free.values())},
           "doors": "closed" if closed_doors else "open",
           **({"open_doors": geo.doors} if geo.doors else {}), **({"missing": geo.missing} if geo.missing else {}),
           **({"warnings": warnings} if warnings else {})}
    files = {k: d / NAV_DIR / f"map3d.{k}" for k in ("pcd", "bt", "json")}
    js = {"format_version": nav.NAV_FORMAT_VERSION, "made_from": made, "files": {k: files[k].name for k in ("pcd", "bt")}, **rep}
    try:
        atomic.write_all({files["pcd"]: map3d.pcd(m.points), files["bt"]: map3d.bt(m),
                          files["json"]: json.dumps(js, ensure_ascii=False, indent=2)})
    except OSError as e:
        return {"ok": False, "error": f"cannot write the map: {e}"}
    n = rep["voxels"]
    core._event(d, f"3D の地図：{len(m.points)} 点（{b.res} m）")
    return {"ok": True, "summary": f"{len(m.points)} points, {n['occupied']} occupied and {n['free']} free voxels of {b.res} m",
            "files": {k: str(p) for k, p in files.items()}, **rep}
