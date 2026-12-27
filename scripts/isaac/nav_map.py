"""Occupancy of a scene from its colliders in Isaac Sim: the cells of a grid that a collider is in, in the height
band of a robot (or of its LiDAR). The navigation map itself (inside / outside of the room, the robot's reach,
map.pgm / map.yaml) is made by agentic_sim_world_gen.nav from this.

    $ISAACSIM_PYTHON scripts/isaac/nav_map.py out/study/scene.usda --job out/study/nav/isaac_job.json \
        --out out/study/nav/isaac_raw.json

job: {"min": [x, y] (the corner of the first cell), "res": cell [m], "dims": [w, h], "band": [z0, z1] above the floor,
      "exact": true to read SDF colliders as their triangles (what a LiDAR ray hits; the inside of a solid is then free)
               instead of their convex hulls (solid, but over the hollows: a rack came out 11 cm longer)}
out: {"min", "res", "dims", "band" (as in the job), "occupied": [y * w + x, ...], "free": count}

Each cell is a PhysX overlap box. The Occupancy Map extension (isaacsim.asset.gen.omap), used before, rounds its bounds
and its size its own way: its cells came out up to 2 cells off.

The overlap boxes need the physics running (they read the PhysX scene), so the timeline plays a few frames first.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

T0 = time.time()


def log(msg: str) -> None:
    print(f"[nav_map {time.time() - T0:6.1f} s] {msg}", flush=True)


ap = argparse.ArgumentParser()
ap.add_argument("usd")
ap.add_argument("--job", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--frames", type=int, default=10, help="physics frames before mapping")
args = ap.parse_args()
job = json.loads(Path(args.job).read_text())

from isaacsim import SimulationApp

app = SimulationApp({"headless": True})

import check_core  # scripts/isaac/check_core.py
import omni.timeline
import omni.usd


async def step() -> None:
    app.update()


# the same opening as check_scene: PhysX graph nodes for auto doors first (opening without them crashed Kit)
stage = check_core.run_sync(check_core.open_stage(args.usd, step))
assert stage is not None, f"failed to open {args.usd}"
check_core.mute_extra_scenes(stage)  # assets that bring their own physics scene
log("stage open")


def make_static(stage, sdf_as: str) -> dict[str, int]:
    """Every rigid body static and every SDF collider `sdf_as` (in the session layer; instances that hold one are
    made editable). The map reads only where the colliders are: with the restaurant's ~600 dishes and food as
    moving SDF bodies, the first physics frame did not finish in 20 minutes."""
    from pxr import Usd, UsdPhysics

    def walk():
        return Usd.PrimRange(stage.GetPseudoRoot(), Usd.TraverseInstanceProxies())

    def wanted(p) -> bool:
        if p.HasAPI(UsdPhysics.RigidBodyAPI):
            return True
        return p.HasAPI(UsdPhysics.MeshCollisionAPI) and UsdPhysics.MeshCollisionAPI(p).GetApproximationAttr().Get() == "sdf"

    n = {"bodies": 0, "sdf": 0, "instances": 0}
    with Usd.EditContext(stage, stage.GetSessionLayer()):
        roots = set()
        for p in walk():
            if p.IsInstanceProxy() and wanted(p):
                q = p
                while q and q.IsInstanceProxy():
                    q = q.GetParent()
                if q and q.IsInstance():
                    roots.add(q.GetPath())
        for r in roots:
            stage.GetPrimAtPath(r).SetInstanceable(False)
        n["instances"] = len(roots)
        for p in list(walk()):
            if p.IsInstanceProxy():
                continue
            if p.HasAPI(UsdPhysics.RigidBodyAPI):
                UsdPhysics.RigidBodyAPI(p).CreateRigidBodyEnabledAttr().Set(False)
                n["bodies"] += 1
            if p.HasAPI(UsdPhysics.MeshCollisionAPI):
                a = UsdPhysics.MeshCollisionAPI(p).GetApproximationAttr()
                if a.Get() == "sdf":
                    a.Set(sdf_as)
                    n["sdf"] += 1
    return n


log(f"made static: {make_static(stage, "none" if job.get("exact") else "convexHull")}")

import carb
import omni.physx

timeline = omni.timeline.get_timeline_interface()
timeline.play()
log("playing")
for i in range(args.frames):
    app.update()
    log(f"frame {i}")
log(f"physics ran {args.frames} frames")

EDGE = 1e-4  # [m] a wall that ends at a cell's edge is not in the next cell
(x0, y0), res, (w, h), (z0, z1) = job["min"], float(job["res"]), job["dims"], job["band"]
query = omni.physx.get_physx_scene_query_interface()
ground = job.pop("ground", None) or [0.0] * (w * h)  # [m] the floor in each cell, where the band starts
half = carb.Float3(res / 2 - EDGE, res / 2 - EDGE, max(EDGE, (z1 - z0) / 2 - EDGE))
turn = carb.Float4(0.0, 0.0, 0.0, 1.0)
occupied = [j * w + i for j in range(h) for i in range(w)
            if query.overlap_box_any(half, carb.Float3(x0 + (i + 0.5) * res, y0 + (j + 0.5) * res, ground[j * w + i] + (z0 + z1) / 2), turn)]
log("mapped")
timeline.stop()
Path(args.out).write_text(json.dumps({**job, "occupied": occupied, "free": w * h - len(occupied)}))
print(f"collider map {w} x {h} cells, {len(occupied)} occupied")
app.close()
