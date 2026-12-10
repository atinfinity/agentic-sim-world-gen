"""Make a scene ready for omni.anim.behavior agents: walk to a seat and sit (opt-in SceneSpec.actors).

- NavMeshVolume over the whole floor (the kitchen too), and navmeshSettings.excludeRigidBodies = 0 in the layer
  metadata (otherwise every rigid body, i.e. furniture that is not fixed, is left out of the navmesh)
- Sit effectors on every seat: BehaviorPropAPI + Behavior/Sit_<k> (BehaviorTaskEffectors) + Behavior/Sit_<k>_Hips.
  The hips Xform resets the xform stack, so it is in world space (Z-up, metres): rotateXYZ = (90, 0, facing + 90)
  turns the Y-up character frame (forward +Z) into one that looks along the seat's facing.
- No NavMeshExcludeAPI on the chairs: a person would walk over the chairs nobody sits on. Seats are fixed instead.
"""
from __future__ import annotations

import math

from pxr import Gf, Sdf, Usd, UsdGeom, Vt

# (forward, lateral) from the footprint center, listed for facing 0 / 90 (see order_spots)
SPOTS = {1: [(0.0, 0.0)], 2: [(0.04, -0.3), (0.04, 0.3)]}
YAW_OFFSET = 90.0
HEIGHT = 2.4  # of the volume above the floor [m]
# navmeshSettings.agentMinRadius, in stage units (the composed stage is always metersPerUnit = 1, so metres; 15 would
# be 15 m). The baker's default of 0.2 m shrinks the walkable band in front of a seat (a gap of 0.75 m leaves 0.35 m
# minus voxel loss), and the band can vanish depending on the grid position, so a person cannot reach the seat.
# 0.15 m keeps the front of a seat on the navmesh.
AGENT_MIN_RADIUS = 0.15


def order_spots(spots: list[tuple[float, float]], facing_deg: float, x: float, y: float,
                bounds: tuple[float, float, float, float]) -> list[tuple[float, float]]:
    """The spots with Sit_0 first on the side away from the room outline. `sit(seat)` takes Sit_0, and a spot on
    the wall side cannot be walked up to. Spots are ranked by the distance of their world position to the nearest
    edge of bounds (x0, y0, x1, y1), the larger first. Only the outline counts: a booth along an inner wall or a
    partition has no difference to measure, so within 0.05 m the facing rule decides (the lateral axis turns with
    the facing, so the list given for facing 0 / 90 is reversed for 180 / 270)."""
    spots = list(spots)
    if len(spots) < 2:
        return spots
    x0, y0, x1, y1 = bounds
    f = math.radians(facing_deg)
    fx, fy = math.cos(f), math.sin(f)

    def edge(spot: tuple[float, float]) -> float:
        px, py = x + fx * spot[0] - fy * spot[1], y + fy * spot[0] + fx * spot[1]
        return min(px - x0, x1 - px, py - y0, y1 - py)

    d = [edge(sp) for sp in spots]
    if max(d) - min(d) >= 0.05:
        return [sp for _, sp in sorted(zip(d, spots), key=lambda t: -t[0])]
    if round(facing_deg) % 360 in (180, 270):
        spots.reverse()
    return spots


def add_sit(stage: Usd.Stage, prim: Usd.Prim, x: float, y: float, facing_deg: float, bounds: tuple[float, float, float, float],
            spots: int = 1, hips_z: float = 0.52) -> list[Sdf.Path]:
    f = math.radians(facing_deg)
    fx, fy = math.cos(f), math.sin(f)
    lx, ly = -fy, fx
    prim.AddAppliedSchema("BehaviorPropAPI")
    beh = UsdGeom.Scope.Define(stage, prim.GetPath().AppendChild("Behavior"))
    rel = prim.CreateRelationship("behavior:task:effectors", custom=False)
    targets = []
    for k, (fw, lat) in enumerate(order_spots(SPOTS[spots], facing_deg, x, y, bounds)):
        sit = stage.DefinePrim(beh.GetPath().AppendChild(f"Sit_{k}"), "BehaviorTaskEffectors")
        sit.AddAppliedSchema("BehaviorTaskEffectorAPI")
        sit.CreateAttribute("behavior:task", Sdf.ValueTypeNames.Token, custom=False).Set("Sit")
        hips = UsdGeom.Xform.Define(stage, beh.GetPath().AppendChild(f"Sit_{k}_Hips"))
        xf = UsdGeom.Xformable(hips)
        xf.SetResetXformStack(True)
        xf.AddTranslateOp().Set(Gf.Vec3d(x + fx * fw + lx * lat, y + fy * fw + ly * lat, hips_z))
        xf.AddRotateXYZOp().Set(Gf.Vec3d(90.0, 0.0, facing_deg + YAW_OFFSET))
        sit.CreateRelationship("behavior:task:effectorHips", custom=False).SetTargets([hips.GetPath()])
        targets.append(sit.GetPath())
    rel.SetTargets(targets)
    return targets


def navmesh_volume(stage: Usd.Stage, bounds: tuple[float, float, float, float], height: float = HEIGHT) -> Usd.Prim:
    """A NavMeshVolume over the floor bounds (x0, y0, x1, y1): extent +-0.5 scaled by translate / scale, as in the
    extension's own test stages (a volume made with CreateNavMeshVolumeCommand was ignored by the baker)."""
    x0, y0, x1, y1 = bounds
    v = stage.DefinePrim("/World/NavMeshVolume", "NavMeshVolume")
    v.AddAppliedSchema("NavMeshAreaAPI")
    v.CreateAttribute("extent", Sdf.ValueTypeNames.Float3Array, custom=False).Set(Vt.Vec3fArray([(-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)]))
    v.CreateAttribute("nav:area", Sdf.ValueTypeNames.String, custom=False).Set("Walkable")
    xf = UsdGeom.Xformable(v)  # the schema may not be loaded: Xformable authors the ops without `custom`
    xf.AddTranslateOp().Set(Gf.Vec3d((x0 + x1) / 2, (y0 + y1) / 2, height / 2 - 0.2))
    xf.AddScaleOp().Set(Gf.Vec3f(x1 - x0, y1 - y0, height))
    return v


def author(stage: Usd.Stage, bounds: tuple[float, float, float, float], seats: list[dict], height: float = HEIGHT) -> None:
    """seats: {"path", "position": (x, y), "facing_deg", "spots", "hips_z"} per seat instance."""
    for s in seats:
        prim = stage.GetPrimAtPath(s["path"])
        if prim:
            add_sit(stage, prim, s["position"][0], s["position"][1], s["facing_deg"], bounds, s["spots"], s["hips_z"])
    navmesh_volume(stage, bounds, height)
    layer = stage.GetRootLayer()
    layer.customLayerData = {**layer.customLayerData, "navmeshSettings": {"excludeRigidBodies": False, "agentMinRadius": AGENT_MIN_RADIUS}}
