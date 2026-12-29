"""A robot on top of a finished scene, as a separate layer (ros/robot.usda).

scene.usda is never touched. The layer sub-layers it, copies the stage metadata (it is not inherited
from sub-layers: without upAxis and metersPerUnit Isaac Sim reads Y-up, cm) and references the robot
asset at /World/Robot with its variants.

    /World/Robot       Xform, reference to the asset, variants ROS and Sensors = Enabled
        <camera_mount parent>/agentic_sim_world_gen_camera   Camera (with camera=True only), looking along the base's +X
        <camera_mount parent>/agentic_sim_world_gen_camera_housing   its collider (guide)
        <parent>/<frame>   Xform of a frame the asset has no prim for (added_frames, iw.hub)
        <caster link>/agentic_sim_world_gen_ball   ball collider (guide) in place of the asset's box (TurtleBot3)

/clock /odom /tf /scan are published and /cmd_vel is subscribed by scripts/isaac/ros_run.py. The wheel and
LiDAR values go from ROBOTS into ros/robot.json, which ros_run.py reads.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade

from agentic_sim_world_gen import materials

ROBOT_PRIM = "/World/Robot"
MATERIAL = "FrictionlessMaterial"
RUBBER_MATERIAL = "RubberMaterial"
RUBBER = 1.0  # friction of `rubber` links, whatever they touch: a usual value for rubber on a dry surface, not a measured one
META = ("upAxis", "metersPerUnit", "kilogramsPerUnit", "defaultPrim", "timeCodesPerSecond")

ROBOTS: dict[str, dict[str, Any]] = {
    "turtlebot3_burger": {
        "asset": "/Isaac/Robots/Turtlebot/Turtlebot3/tb3_burger_processed.usda",  # below the assets root
        "variants": {"ROS": "Enabled", "Sensors": "Enabled"},  # Sensors off: ROS_LidarRTX has no sensor
        "radius": 0.105,  # [m]
        "height": 0.192,  # [m] top of the robot (ROBOTIS e-Manual: 138 x 178 x 192 mm); objects above it do not block
        "topics": {"clock": "/clock", "tf": "/tf", "tf_static": "/tf_static", "scan": "/scan", "odom": "/odom",
                   "cmd_vel": "/cmd_vel"},
        "frames": {"odom": "odom", "base_link": "base_link", "base_scan": "base_scan"},
        # differential drive: joint names, wheel radius and separation [m] (ros_run.py turns /cmd_vel into wheel speeds)
        "drive": {"left_joint": "wheel_left_joint", "right_joint": "wheel_right_joint",
                  "wheel_radius": 0.033, "wheel_separation": 0.160},
        # /scan as the LDS-02 (ROBOTIS e-Manual: 160-8000 mm, 1 deg, 5 Hz or more): rays, range_min / range_max [m],
        # rate [Hz]. intensity is a constant put on every hit point, since raycasts do not know the reflectivity
        # (the LD08 confidence is a uint8, 0-255). z: height of the scan plane above the ground [m] (slam_eval).
        "lidar": {"rays": 360, "range_min": 0.16, "range_max": 8.0, "hz": 5, "intensity": 200.0, "z": 0.182},
        # The asset's caster is the box of ROBOTIS's URDF, fixed to the body; the real robot has a ball caster. Its
        # corner hangs on a 3.5 mm cable, so it is replaced by the ball of ROBOTIS's Gazebo model
        # (turtlebot3_gazebo/models/turtlebot3_burger/model.sdf): this radius [m], at the origin of its link.
        "ball_casters": {"Geometry/base_footprint/base_link/caster_back_link": {"replaces": "box", "radius": 0.005}},
        # Collision prims (relative to the robot root) that get a zero-friction physics material: the ball does
        # not roll here, and at PhysX's default friction a small-w in-place turn never starts.
        "frictionless": ["Geometry/base_footprint/base_link/caster_back_link/agentic_sim_world_gen_ball"],
        "odom_hz": 30,  # rate of /odom and /tf (odom -> base_link) [Hz]
        # add-robot --camera: the camera prim goes below `parent` (relative to the robot root; the link it
        # moves with), at xyz [m] in that link: in front of and above the body, below the LiDAR's top plate.
        # parent_z [m]: that link above the ground (base_joint of the URDF); it is not turned or shifted.
        "camera_mount": {"parent": "Geometry/base_footprint/base_link", "xyz": [0.05, 0.0, 0.15], "parent_z": 0.01},
    },
    # NVIDIA Nova Carter through Isaac Sim's ROS 2 sample. Values read from the 6.1 asset files
    # (Robots/NVIDIA/NovaCarter/...): base_link is chassis_link/base_link (identity, on the ground between the drive
    # wheels; the articulation root is chassis_link). The asset's graphs (odometry, drive, IMU, Hawk cameras, RTX LiDAR)
    # are switched off by ros_run.py like TB3's; Nav2 on it is not verified.
    "nova_carter": {
        "asset": "/Isaac/Samples/ROS2/Robots/Nova_Carter_ROS.usd",
        "variants": {"ROS": "Enabled"},  # as the sample selects it
        # Robot_Volume (Parts/Robot_Volume_JHD.usd, placed in nova_carter_sim_base.usd) spans x -0.607..0.14 in
        # base_link and the wheels reach y +-0.24 (725 x 500 mm overall): the circle about base_link through the rear
        # corners (-0.607, +-0.25). The body is off-centre, so this is larger than half the diagonal (0.44).
        "radius": 0.66,  # [m]
        "footprint": [[0.14, 0.25], [0.14, -0.25], [-0.607, -0.25], [-0.607, 0.25]],  # that body, in base_link
        "height": 0.6,  # [m] body top 0.41 (Robot_Volume), the XT-32 LiDAR on it at 0.526
        "topics": {"clock": "/clock", "tf": "/tf", "tf_static": "/tf_static", "scan": "/scan", "odom": "/odom",
                   "cmd_vel": "/cmd_vel"},
        # front_2d_lidar is the asset's own name for the front RPLidar's frame (isaac:nameOverride)
        "frames": {"odom": "odom", "base_link": "base_link", "base_scan": "front_2d_lidar"},
        # frame -> prim, relative to the robot root (ros_run.py; without an entry, the first prim named as the frame)
        "frame_prims": {"base_link": "chassis_link/base_link", "front_2d_lidar": "chassis_link/sensors/front_RPLidar"},
        # joints at y +-0.2066 (Variants/Physics/nova_carter_physics.usd), wheel collider radius 0.14; the asset's own
        # differential_drive graph uses wheelRadius 0.14 and wheelDistance 0.413
        "drive": {"left_joint": "joint_wheel_left", "right_joint": "joint_wheel_right",
                  "wheel_radius": 0.14, "wheel_separation": 0.413},
        # /scan as the front RPLidar S2E (Slamtec: 0.05-30 m, 10 Hz), from front_RPLidar at (0.026, 0, 0.418);
        # 360 rays (1 deg) instead of the sensor's 0.12 deg, as each ray is one raycast
        "lidar": {"rays": 360, "range_min": 0.05, "range_max": 30.0, "hz": 10, "intensity": 200.0, "z": 0.418},
        "frictionless": [],  # the casters are swivel wheels with joints
        "odom_hz": 30,
        # at the height of the front Hawk (0.35); the housing ends at the body's front face (x 0.14)
        "camera_mount": {"parent": "chassis_link", "xyz": [0.125, 0.0, 0.35], "parent_z": 0.0},
    },
    # Clearpath Ridgeback with a Franka arm. Values read from the 6.1 asset. It has no turning wheels: three joints
    # (x, y, yaw) between the world and base_link carry it over the floor at the height it was placed at.
    "ridgeback_franka": {
        "asset": "/Isaac/Robots/Clearpath/RidgebackFranka/ridgeback_franka.usd",
        "variants": {},
        "radius": 0.62,  # [m] the circle about base_link through the corners of the body
        "footprint": [[0.466, 0.397], [0.466, -0.397], [-0.466, -0.397], [-0.466, 0.397]],  # the body; the arm at "home" is inside
        "height": 1.35,  # [m] the arm at "home"; the body alone 0.29
        "topics": {"clock": "/clock", "tf": "/tf", "tf_static": "/tf_static", "scan": "/scan", "odom": "/odom",
                   "cmd_vel": "/cmd_vel", "joint_states": "/joint_states", "joint_command": "/joint_command"},
        "frames": {"odom": "odom", "base_link": "base_link", "base_scan": "front_laser"},
        "drive": {"x_joint": "dummy_base_prismatic_x_joint", "y_joint": "dummy_base_prismatic_y_joint",
                  "yaw_joint": "dummy_base_revolute_z_joint"},
        # /scan from the front laser at (0.393, 0, 0.233): range and rate of a Hokuyo UST-10LX (0.06-10 m), but all around
        # (the robot itself is skipped), where the real robot needs its second laser for the back
        "lidar": {"rays": 360, "range_min": 0.06, "range_max": 10.0, "hz": 10, "intensity": 200.0, "z": 0.243},
        # home [rad]: the hand points down over the body, so that the arm sticks out nowhere while the robot drives.
        # open [m]: each finger; grip_force [N]: the most a finger presses (Franka Hand: 70 N continuous)
        "arm": {"base": "panda_link0", "joints": [f"panda_joint{i}" for i in range(1, 8)],
                "home": [0.0, -0.8, 0.0, -1.2, 0.0, 0.4, 0.785], "fingers": ["panda_finger_joint1", "panda_finger_joint2"],
                "open": 0.04, "grip_force": 40.0},
        "frictionless": [],
        # The tips of the Franka Hand are rubber; the asset gives them no material. At PhysX's default friction (0.5) the handle of
        # a refrigerator's door slipped out of the fingers while they pulled it open.
        "rubber": ["panda_leftfinger", "panda_rightfinger"],
        # Rigid bodies fixed to each other whose colliders overlap in the asset: the foot of the arm is 10 mm in the body. PhysX
        # pushed them apart all the time, and in some scenes that drove the robot off at 15 m/s without a command.
        "no_collision": [("base_link", "panda_link0")],
        "odom_hz": 30,
        # on the front edge of the body, which the housing does not pass
        "camera_mount": {"parent": "base_link", "xyz": [0.45, 0.0, 0.31], "parent_z": 0.01},
    },
    # Idealworks iw.hub, an AGV that drives under a cart and lifts it. Values read from the 6.1 asset, whose root is
    # the middle of the drive axle, 0.08 m above the ground.
    "iw_hub": {
        "asset": "/Isaac/Robots/Idealworks/iwhub/iw_hub.usd",
        "variants": {},
        "root_z": 0.08,  # [m] the root above the ground: the wheels' radius
        "radius": 1.09,  # [m] the circle about base_link through the rear corners: the body is far off-centre
        "footprint": [[0.40, 0.33], [0.40, -0.33], [-1.03, -0.33], [-1.03, 0.33]],
        "height": 0.23,  # [m] the lift down
        "topics": {"clock": "/clock", "tf": "/tf", "tf_static": "/tf_static", "scan": "/scan", "odom": "/odom",
                   "cmd_vel": "/cmd_vel", "lift_command": "/lift/command", "lift_position": "/lift/position"},
        "frames": {"odom": "odom", "base_link": "base_link", "base_scan": "base_scan"},
        # the asset has neither prim: Xforms added below `parent`, at xyz [m] in it. base_link is on the ground
        "added_frames": {"base_link": {"parent": "chassis", "xyz": [0.0, 0.0, -0.08]},
                         "base_scan": {"parent": "chassis", "xyz": [0.35, 0.0, 0.07]}},
        "drive": {"left_joint": "left_wheel_joint", "right_joint": "right_wheel_joint",
                  "wheel_radius": 0.08, "wheel_separation": 0.5793},
        # The asset has no LiDAR. This one is made up: all around (the robot itself is skipped), in the front of the body
        "lidar": {"rays": 360, "range_min": 0.1, "range_max": 20.0, "hz": 10, "intensity": 200.0, "z": 0.15},
        # joint, its highest position [m] and the speed it is moved at [m/s] (made up); plate: the top of the lift when it is
        # down, in base_link (centre, then size in x and y) [m]
        "lift": {"joint": "lift_joint", "max": 0.04, "speed": 0.02, "plate": {"centre": [-0.256, 0.0, 0.227], "size": [1.01, 0.65]}},
        "frictionless": [],  # the casters are frictionless balls already
        "odom_hz": 30,
        # in front of the lift, below its top; the housing ends inside the body's front face
        "camera_mount": {"parent": "chassis", "xyz": [0.37, 0.0, 0.08], "parent_z": 0.08},
    },
}

CAMERA_NAME = "agentic_sim_world_gen_camera"
BALL_NAME = "agentic_sim_world_gen_ball"
# The camera of add-robot --camera: image size [px], rate [Hz], horizontal field of view [deg], clipping [m],
# and what ros_run.py publishes.
CAMERA: dict[str, Any] = {
    "width": 640, "height": 480, "hz": 5, "hfov_deg": 69.0, "clip": [0.01, 50.0],
    "topics": {"image": "/camera/image_raw", "depth": "/camera/depth/image_raw",
               "camera_info": "/camera/camera_info", "depth_camera_info": "/camera/depth/camera_info"},
    "frames": {"link": "camera_link", "optical": "camera_optical_frame"},
}
# Collider of the camera's housing, centred on the lens: [x, y, z] size [m]. It reaches farther than the near clip, so
# the image cannot start inside a wall or door that the robot touches.
CAMERA_HOUSING = (0.03, 0.09, 0.025)
H_APERTURE = 20.955  # [mm] USD's default horizontal aperture; the focal length sets the field of view


def camera_prim(spec: dict[str, Any]) -> str:
    """Path of the camera prim of add-robot --camera for a robot `spec` (a row of ROBOTS)."""
    return f"{ROBOT_PRIM}/{spec['camera_mount']['parent']}/{CAMERA_NAME}"


def camera_lens_pose(spec: dict[str, Any]) -> dict[str, Any]:
    """Where the camera of a row of ROBOTS is: "xyz" [m], x and y in base_link, z above the ground; "axes", its forward,
    left and up in base_link. (A URDF's comes from its converted USD: service.robot.)"""
    x, y, z = spec["camera_mount"]["xyz"]
    return {"xyz": [x, y, round(z + spec["camera_mount"]["parent_z"], 4)], "axes": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]}


def camera_lens(width: int, height: int, hfov_deg: float) -> tuple[float, float, float]:
    """(focal length, horizontal aperture, vertical aperture) [mm] for hfov_deg with square pixels."""
    focal = H_APERTURE / 2 / math.tan(math.radians(hfov_deg) / 2)
    return focal, H_APERTURE, H_APERTURE * height / width


def _friction(stage: Usd.Stage, rels: list[str], name: str, value: float, combine: str) -> None:
    """A physics material `name` with friction `value` on the prims `rels` under ROBOT_PRIM. `combine` (min, max) says how it goes
    with the friction of what they touch. PhysxMaterialAPI is written by name: usd-core has no PhysxSchema."""
    if not rels:
        return
    mat = UsdShade.Material.Define(stage, f"{ROBOT_PRIM}/{name}")
    prim = mat.GetPrim()
    api = UsdPhysics.MaterialAPI.Apply(prim)
    api.CreateStaticFrictionAttr(value)
    api.CreateDynamicFrictionAttr(value)
    api.CreateRestitutionAttr(0.0)
    prim.AddAppliedSchema("PhysxMaterialAPI")
    prim.CreateAttribute("physxMaterial:frictionCombineMode", Sdf.ValueTypeNames.Token).Set(combine)
    for rel in rels:
        over = stage.OverridePrim(f"{ROBOT_PRIM}/{rel}")
        UsdShade.MaterialBindingAPI.Apply(over).Bind(mat, UsdShade.Tokens.strongerThanDescendants,
                                                     "physics")


def _no_collision(stage: Usd.Stage, pairs: list[tuple[str, str]]) -> None:
    """No contacts between the two rigid bodies of each pair (relative to ROBOT_PRIM). All others still collide."""
    for a, b in pairs:
        api = UsdPhysics.FilteredPairsAPI.Apply(stage.OverridePrim(f"{ROBOT_PRIM}/{a}"))
        api.CreateFilteredPairsRel().AddTarget(f"{ROBOT_PRIM}/{b}")


def _keep_overs(stage: Usd.Stage, link: Sdf.Path) -> None:
    """Define made `link` and what is above it typeless defs: below ROBOT_PRIM they stay overs on the referenced asset."""
    for p in link.GetPrefixes():
        if p.pathElementCount > Sdf.Path(ROBOT_PRIM).pathElementCount:
            stage.GetRootLayer().GetPrimAtPath(p).specifier = Sdf.SpecifierOver


def _added_frames(stage: Usd.Stage, added: dict[str, dict[str, Any]]) -> None:
    """An Xform for each frame that the asset has no prim for."""
    for name, f in added.items():
        link = Sdf.Path(f"{ROBOT_PRIM}/{f['parent']}")
        UsdGeom.Xform.Define(stage, link.AppendChild(name)).AddTranslateOp().Set(Gf.Vec3d(*f["xyz"]))
        _keep_overs(stage, link)


def _ball_casters(stage: Usd.Stage, casters: dict[str, dict[str, Any]]) -> None:
    """A ball collider in each caster link (relative to ROBOT_PRIM) instead of the asset's own collider `replaces`."""
    for rel, c in casters.items():
        link = Sdf.Path(f"{ROBOT_PRIM}/{rel}")
        ball = UsdGeom.Sphere.Define(stage, link.AppendChild(BALL_NAME))
        _keep_overs(stage, link)
        r = c["radius"]
        ball.CreateRadiusAttr(r)
        ball.CreateExtentAttr([(-r, -r, -r), (r, r, r)])
        ball.CreatePurposeAttr(UsdGeom.Tokens.guide)  # not in the images
        UsdPhysics.CollisionAPI.Apply(ball.GetPrim())
        stage.OverridePrim(link.AppendChild(c["replaces"])).SetActive(False)


def _camera(stage: Usd.Stage, spec: dict[str, Any]) -> None:
    """The camera prim below the mount link: USD cameras look along -Z with +Y up, so rotate XYZ (90, 0, -90)
    to look along the link's +X with +Z up (camera_link in ROS)."""
    path = Sdf.Path(camera_prim(spec))
    cam = UsdGeom.Camera.Define(stage, path)
    box = UsdGeom.Cube.Define(stage, path.GetParentPath().AppendChild(CAMERA_NAME + "_housing"))
    _keep_overs(stage, path.GetParentPath())
    focal, h_ap, v_ap = camera_lens(CAMERA["width"], CAMERA["height"], CAMERA["hfov_deg"])
    cam.CreateFocalLengthAttr(focal)
    cam.CreateHorizontalApertureAttr(h_ap)
    cam.CreateVerticalApertureAttr(v_ap)
    cam.CreateClippingRangeAttr(Gf.Vec2f(*CAMERA["clip"]))
    cam.CreateProjectionAttr(UsdGeom.Tokens.perspective)
    xf = UsdGeom.Xformable(cam)
    xf.AddTranslateOp().Set(Gf.Vec3d(*spec["camera_mount"]["xyz"]))
    xf.AddRotateXYZOp().Set(Gf.Vec3f(90.0, 0.0, -90.0))
    box.CreateSizeAttr(1.0)
    box.CreateExtentAttr([(-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)])
    box.CreatePurposeAttr(UsdGeom.Tokens.guide)  # not in the images
    box.AddTranslateOp().Set(Gf.Vec3d(*spec["camera_mount"]["xyz"]))
    box.AddScaleOp().Set(Gf.Vec3f(*CAMERA_HOUSING))
    UsdPhysics.CollisionAPI.Apply(box.GetPrim())


def asset_ref(spec: dict[str, Any]) -> str:
    """The reference of a ROBOTS row: its asset below the assets root, as a URL."""
    return materials.url(spec["asset"])


def write_layer(scene_usd: str | Path, out: str | Path, spec: dict[str, Any], ref: str, x: float, y: float,
                yaw_deg: float, z: float = 0.01, camera: bool = False,
                others: Sequence[tuple[str, float, float, float, float]] = ()) -> Path:
    """Write `out` (a .usda) over scene_usd with the robot `spec` (a ROBOTS row: variants, added_frames,
    frictionless, rubber, no_collision, camera_mount) referenced from `ref` (a URL or a path; asset_ref(spec) for ROBOTS) at (x, y, z) [m], turned
    yaw_deg about +Z, with the camera of CAMERA when `camera`. `others` (prim path, x, y, z, yaw_deg) are copies of it.
    scene_usd is only read. Overwrites out."""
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
    _added_frames(stage, spec.get("added_frames", {}))
    _ball_casters(stage, spec.get("ball_casters", {}))
    _friction(stage, spec.get("frictionless", []), MATERIAL, 0.0, "min")
    _friction(stage, spec.get("rubber", []), RUBBER_MATERIAL, RUBBER, "max")
    _no_collision(stage, spec.get("no_collision", []))
    if camera:
        _camera(stage, spec)
    layer.Save()
    del stage, layer, robot, xf
    # The reference and the variant selections go in on the layer, after the stage is gone: a stage would
    # compose the reference at once and open the remote asset (a Warning on stderr every time).
    layer = Sdf.Layer.FindOrOpen(str(out))
    pspec = layer.GetPrimAtPath(ROBOT_PRIM)
    pspec.referenceList.Add(Sdf.Reference(ref))
    for name, value in spec["variants"].items():  # selected here; the variant sets come from the asset
        pspec.variantSelections[name] = value
    for path, ox, oy, oz, oyaw in others:  # a copy, not a reference to ROBOT_PRIM: PhysX writes the poses of the links there
        Sdf.CopySpec(layer, ROBOT_PRIM, layer, path)
        layer.GetAttributeAtPath(f"{path}.xformOp:translate").default = Gf.Vec3d(ox, oy, oz)
        layer.GetAttributeAtPath(f"{path}.xformOp:rotateZ").default = float(oyaw)
    layer.Save()
    return out
