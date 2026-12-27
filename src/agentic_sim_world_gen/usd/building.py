"""building.usda: the floors' scene.usda as references, one above the other, and the elevator cars.

    /World/PhysicsScene              the only one (the floors' own are switched off)
    /World/Floors/<floor>            Xform at the floor's height, reference to <scene>/scene.usda
    /World/Elevators/<id>            customData agentic_sim_world_gen:elevator (JSON text; what scripts/isaac/ros_run.py reads)
        Car                          kinematic rigid body, its origin on its floor's middle, +X away from the door

A floor's scene.usda is never written. What it holds in world coordinates is moved up here as overrides: the doors'
joints (their first frame is the world) and sensor boxes, and the joint paths of the sensor graphs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdPhysics

from agentic_sim_world_gen import elevator
from agentic_sim_world_gen.usd.compose import _gpu_buffers
from agentic_sim_world_gen.usd.door import _bind, _cube, _material, prim_name

FLOORS, ELEVATORS = "/World/Floors", "/World/Elevators"
DOORS = "/World/Room/Doors"
CAR_LIGHT = 6000.0  # [nit] of the car's ceiling panel


def _doors(scene_usd: Path) -> list[dict[str, Any]]:
    """The doors of a scene: {path (below /World), meta, joints: {name: pos0}, sensors: {name: position},
    writers: {name: joint path}}. Read through a mask, so no asset of the scene is opened."""
    stage = Usd.Stage.OpenMasked(str(scene_usd), Usd.StagePopulationMask([DOORS]))
    root = stage.GetPrimAtPath(DOORS)
    out = []
    for p in root.GetChildren() if root else []:
        meta = p.GetCustomDataByKey("agentic_sim_world_gen:door")
        if not meta:
            continue
        d: dict[str, Any] = {"path": str(p.GetPath())[len("/World"):], "meta": dict(meta), "joints": {}, "sensors": {},
                             "writers": {}}
        for q in Usd.PrimRange(p):
            rel = str(q.GetPath())[len(str(p.GetPath())) + 1:]
            if q.IsA(UsdPhysics.PrismaticJoint):
                d["joints"][rel] = UsdPhysics.Joint(q).GetLocalPos0Attr().Get()
            elif rel.startswith("Sensor/pos"):
                d["sensors"][rel] = q.GetAttribute("inputs:value").Get()
            elif rel.startswith("Sensor/write"):
                d["writers"][rel] = q.GetAttribute("inputs:primPath").Get()
        out.append(d)
    return out


def _floor(stage: Usd.Stage, name: str, z: float, scene_usd: Path, lowest: bool) -> list[dict[str, Any]]:
    root = f"{FLOORS}/{name}"
    UsdGeom.Xform.Define(stage, root).AddTranslateOp().Set(Gf.Vec3d(0, 0, z))
    off = ["PhysicsScene", *([] if lowest else ["Lights/Dome", "Lights/Sun"])]  # one sky for the whole building
    layer = Sdf.Layer.FindOrOpen(str(scene_usd))  # keep it: a prim spec of a closed layer is false
    for rel in off:
        if layer.GetPrimAtPath(f"/World/{rel}"):
            stage.OverridePrim(f"{root}/{rel}").SetActive(False)
    doors = _doors(scene_usd)
    for d in doors:
        base = root + d["path"]
        for rel, pos in d["joints"].items():
            stage.OverridePrim(f"{base}/{rel}").CreateAttribute(
                "physics:localPos0", Sdf.ValueTypeNames.Point3f, custom=False).Set(Gf.Vec3f(pos[0], pos[1], pos[2] + z))
        for rel, pos in d["sensors"].items():
            stage.OverridePrim(f"{base}/{rel}").CreateAttribute("inputs:value", Sdf.ValueTypeNames.Double3).Set(
                Gf.Vec3d(pos[0], pos[1], pos[2] + z))
        for rel, path in d["writers"].items():
            stage.OverridePrim(f"{base}/{rel}").CreateAttribute("inputs:primPath", Sdf.ValueTypeNames.Token).Set(
                root + path[len("/World"):])
    return doors


def _car(stage: Usd.Stage, path: str, lift: dict[str, Any], z: float) -> None:
    (w, d), h, t, f = lift["size"], lift["height"], elevator.CAR_WALL, elevator.CAR_FLOOR
    car = UsdGeom.Xform.Define(stage, path)
    car.AddTranslateOp().Set(Gf.Vec3d(*lift["center"], z))
    car.AddRotateZOp().Set(float(lift["yaw"]))
    UsdPhysics.RigidBodyAPI.Apply(car.GetPrim()).CreateKinematicEnabledAttr(True)
    floor = _material(stage, f"{ELEVATORS}/Looks/CarFloor", (0.45, 0.46, 0.48), 1.0, 0.7, 0.0)
    wall = _material(stage, f"{ELEVATORS}/Looks/CarWall", (0.72, 0.73, 0.75), 1.0, 0.5, 0.0)
    for name, c, s, m in (("Floor", (0, 0, -f / 2), (d, w, f), floor),
                          ("Back", (d / 2 + t / 2, 0, h / 2), (t, w + 2 * t, h), wall),
                          ("Side_R", (0, -w / 2 - t / 2, h / 2), (d, t, h), wall),
                          ("Side_L", (0, w / 2 + t / 2, h / 2), (d, t, h), wall),
                          ("Ceiling", (0, 0, h + t / 2), (d, w, t), wall)):
        _bind(_cube(stage, f"{path}/{name}", c, s, collider=True).GetPrim(), m)
    light = UsdLux.RectLight.Define(stage, f"{path}/Light")  # shines along -Z
    light.CreateWidthAttr(d / 2)
    light.CreateHeightAttr(w / 2)
    light.CreateIntensityAttr(CAR_LIGHT)
    light.AddTranslateOp().Set(Gf.Vec3d(0, 0, h - 0.01))


def _save(layer: Sdf.Layer, out: Path) -> None:
    if not layer.Export(str(out)):
        raise OSError(f"cannot write {out}")
    if was := Sdf.Layer.Find(str(out)):
        was.Reload(force=True)


def write(out: Path, floors: list[dict[str, Any]], lifts: list[dict[str, Any]], start: int) -> list[dict[str, Any]]:
    """Write `out` (building.usda). floors: [{name, z, usd: Path}] from the ground up; lifts: building.elevators().
    Returns what goes into each elevator's customData."""
    layer = Sdf.Layer.CreateAnonymous(".usda")  # CreateNew refuses a path that is still open somewhere
    stage = Usd.Stage.Open(layer)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/World").GetPrim())
    ground = Sdf.Layer.FindOrOpen(str(floors[0]["usd"]))
    if look := ground.customLayerData.get("renderSettings"):
        layer.customLayerData = {**layer.customLayerData, "renderSettings": look}
    phys = UsdPhysics.Scene.Define(stage, "/World/PhysicsScene")
    phys.CreateGravityDirectionAttr(Gf.Vec3f(0, 0, -1))
    phys.CreateGravityMagnitudeAttr(9.81)
    _gpu_buffers(phys.GetPrim())
    UsdGeom.Xform.Define(stage, FLOORS)
    doors = [_floor(stage, f["name"], f["z"], f["usd"], k == 0) for k, f in enumerate(floors)]
    UsdGeom.Xform.Define(stage, ELEVATORS)
    rows, used = [], {"Looks"}
    for lift in lifts:
        name = prim_name(lift["id"], used)
        stops = []
        for s in lift["floors"]:
            d = next(d for d in doors[s["index"]] if d["meta"]["opening"] == lift["id"])
            stops.append({"name": s["name"], "z": floors[s["index"]]["z"], "travel": d["meta"]["travel"],
                          "door": f"{FLOORS}/{s['name']}{d['path']}", "door_width": round(s["door_width"], 4)})
        at = next((k for k, s in enumerate(lift["floors"]) if s["index"] == start), 0)
        row = {"id": name, "opening": lift["id"], "start": at, "size": list(lift["size"]), "height": lift["height"],
               "center": [round(v, 4) for v in lift["center"]], "yaw_deg": lift["yaw"], "floors": stops}
        prim = UsdGeom.Xform.Define(stage, f"{ELEVATORS}/{name}").GetPrim()
        prim.SetCustomDataByKey("agentic_sim_world_gen:elevator", json.dumps(row))
        _car(stage, f"{ELEVATORS}/{name}/Car", lift, stops[at]["z"])
        rows.append(row)
    del stage, phys  # the references last: a stage would open every asset at once
    for f in floors:
        rel = Path(os.path.relpath(f["usd"].resolve(), out.parent.resolve())).as_posix()
        layer.GetPrimAtPath(f"{FLOORS}/{f['name']}").referenceList.Add(Sdf.Reference(rel))
    _save(layer, out)
    return rows


def write_robot(src: Path, building_usd: Path, out: Path, z: float) -> None:
    """`out` (ros/robot.usda of the building) from a floor's ros/robot.usda: over building.usda, z higher."""
    from agentic_sim_world_gen.usd.robot import ROBOT_PRIM

    out.parent.mkdir(parents=True, exist_ok=True)
    layer = Sdf.Layer.CreateAnonymous(".usda")
    old = Sdf.Layer.FindOrOpen(str(src))
    layer.TransferContent(old)

    def moved(p: str) -> str:
        if not p or "://" in p or os.path.isabs(p):
            return p
        return Path(os.path.relpath((src.parent / p).resolve(), out.parent.resolve())).as_posix()

    layer.subLayerPaths[:] = [Path(os.path.relpath(building_usd.resolve(), out.parent.resolve())).as_posix()]
    prim = layer.GetPrimAtPath(ROBOT_PRIM)
    refs = prim.referenceList
    items = [Sdf.Reference(moved(r.assetPath), r.primPath, r.layerOffset, r.customData)
             for r in refs.GetAddedOrExplicitItems()]
    refs.ClearEdits()
    for r in items:
        refs.Add(r)
    t = layer.GetAttributeAtPath(f"{ROBOT_PRIM}.xformOp:translate")
    x, y, z0 = t.default
    t.default = Gf.Vec3d(x, y, z0 + z)
    _save(layer, out)
