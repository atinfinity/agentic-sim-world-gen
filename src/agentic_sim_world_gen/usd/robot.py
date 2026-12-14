"""A robot on top of a finished scene, as a separate layer (ros/robot.usda).

scene.usda is never touched. The layer sub-layers it, copies the stage metadata (it is not inherited
from sub-layers: without upAxis and metersPerUnit Isaac Sim reads Y-up, cm) and references the robot
asset at /World/Robot with its variants.

    /World/Robot       Xform, reference to the asset, variants ROS and Sensors = Enabled

/clock /odom /tf /scan are published and /cmd_vel is subscribed by scripts/isaac/ros_run.py. The wheel and
LiDAR values go from ROBOTS into ros/robot.json, which ros_run.py reads.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade

from agentic_sim_world_gen import materials

ROBOT_PRIM = "/World/Robot"
MATERIAL = "FrictionlessMaterial"
META = ("upAxis", "metersPerUnit", "kilogramsPerUnit", "defaultPrim", "timeCodesPerSecond")

ROBOTS: dict[str, dict[str, Any]] = {
    "turtlebot3_burger": {
        "asset": "/Isaac/Robots/Turtlebot/Turtlebot3/tb3_burger_processed.usda",  # below the assets root
        "variants": {"ROS": "Enabled", "Sensors": "Enabled"},  # Sensors off: ROS_LidarRTX has no sensor
        "radius": 0.105,  # [m]
        "topics": {"clock": "/clock", "tf": "/tf", "tf_static": "/tf_static", "scan": "/scan", "odom": "/odom",
                   "cmd_vel": "/cmd_vel"},
        "frames": {"odom": "odom", "base_link": "base_link", "base_scan": "base_scan"},
        # differential drive: joint names, wheel radius and separation [m] (ros_run.py turns /cmd_vel into wheel speeds)
        "drive": {"left_joint": "wheel_left_joint", "right_joint": "wheel_right_joint",
                  "wheel_radius": 0.033, "wheel_separation": 0.160},
        # /scan as the LDS-02 (ROBOTIS e-Manual: 160-8000 mm, 1 deg, 5 Hz or more): rays, range_min / range_max [m],
        # rate [Hz]. intensity is a constant put on every hit point, since raycasts do not know the reflectivity
        # (the LD08 confidence is a uint8, 0-255).
        "lidar": {"rays": 360, "range_min": 0.16, "range_max": 8.0, "hz": 5, "intensity": 200.0},
        # Collision prims (relative to the robot root) that get a zero-friction physics material. The asset's
        # caster is a box fixed to the body that drags on the floor at PhysX's default friction, so a small-w
        # in-place turn never starts; the real robot has a rolling ball caster.
        "frictionless": ["Geometry/base_footprint/base_link/caster_back_link/box"],
        "odom_hz": 30,  # rate of /odom and /tf (odom -> base_link) [Hz]
    },
}


def _frictionless(stage: Usd.Stage, rels: list[str]) -> None:
    """A friction-0 physics material (combine mode min) on the collision prims `rels` under ROBOT_PRIM.
    PhysxMaterialAPI is written by name: usd-core has no PhysxSchema."""
    if not rels:
        return
    mat = UsdShade.Material.Define(stage, f"{ROBOT_PRIM}/{MATERIAL}")
    prim = mat.GetPrim()
    api = UsdPhysics.MaterialAPI.Apply(prim)
    api.CreateStaticFrictionAttr(0.0)
    api.CreateDynamicFrictionAttr(0.0)
    api.CreateRestitutionAttr(0.0)
    prim.AddAppliedSchema("PhysxMaterialAPI")
    prim.CreateAttribute("physxMaterial:frictionCombineMode", Sdf.ValueTypeNames.Token).Set("min")
    for rel in rels:
        over = stage.OverridePrim(f"{ROBOT_PRIM}/{rel}")
        UsdShade.MaterialBindingAPI.Apply(over).Bind(mat, UsdShade.Tokens.strongerThanDescendants,
                                                     "physics")


def write_layer(scene_usd: str | Path, out: str | Path, model: str, x: float, y: float, yaw_deg: float,
                z: float = 0.01) -> Path:
    """Write `out` (a .usda) over scene_usd with `model` at (x, y, z) [m], turned yaw_deg about +Z.
    scene_usd is only read. Overwrites out."""
    spec = ROBOTS[model]
    scene_usd, out = Path(scene_usd), Path(out)
    src = Sdf.Layer.FindOrOpen(str(scene_usd))
    if src is None:
        raise FileNotFoundError(scene_usd)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    stage = Usd.Stage.CreateNew(str(out))
    layer = stage.GetRootLayer()
    layer.subLayerPaths.append(Path(os.path.relpath(scene_usd.resolve(), out.parent.resolve())).as_posix())
    for key in META:
        if src.pseudoRoot.HasInfo(key):
            layer.pseudoRoot.SetInfo(key, src.pseudoRoot.GetInfo(key))
    stage.OverridePrim("/World")
    robot = UsdGeom.Xform.Define(stage, ROBOT_PRIM)
    xf = UsdGeom.Xformable(robot)
    xf.AddTranslateOp().Set(Gf.Vec3d(x, y, z))
    xf.AddRotateZOp().Set(float(yaw_deg))
    _frictionless(stage, spec.get("frictionless", []))
    layer.Save()
    del stage, layer, robot, xf
    # The reference and the variant selections go in on the layer, after the stage is gone: a stage would
    # compose the reference at once and open the remote asset (a Warning on stderr every time).
    layer = Sdf.Layer.FindOrOpen(str(out))
    pspec = layer.GetPrimAtPath(ROBOT_PRIM)
    pspec.referenceList.Add(Sdf.Reference(materials.url(spec["asset"])))
    for name, value in spec["variants"].items():  # selected here; the variant sets come from the asset
        pspec.variantSelections[name] = value
    layer.Save()
    return out
