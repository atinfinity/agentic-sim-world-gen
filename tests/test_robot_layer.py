"""add_robot: ros/robot.usda over an untouched scene.usda; nothing is resolved over the network."""

import hashlib
import json
import re

import pytest
from pxr import Sdf

from agentic_sim_world_gen import cli, service

SCENE = """#usda 1.0
(
    defaultPrim = "World"
    kilogramsPerUnit = 1
    metersPerUnit = 1
    timeCodesPerSecond = 24
    upAxis = "Z"
)

def Xform "World"
{
}
"""


@pytest.fixture
def scene(tmp_path):
    d = tmp_path / "s"
    (d / "nav").mkdir(parents=True)
    (d / "scene.usda").write_text(SCENE)
    places = {"places": [{"name": "dock", "kind": "goal", "x": 5.0, "y": 6.0, "yaw_deg": 10.0},
                         {"name": "entrance", "kind": "start", "x": 1.5, "y": 2.0, "yaw_deg": 90.0},
                         {"name": "other", "kind": "start", "x": 3.0, "y": 3.0, "yaw_deg": 0.0}]}
    (d / "nav" / "places.json").write_text(json.dumps(places))
    (d / "nav" / "robot.json").write_text(json.dumps({"radius": 0.1}))
    return d


def _layer(d):
    return Sdf.Layer.FindOrOpen(str(d / "ros" / "robot.usda"))


def test_scene_untouched_and_metadata(scene):
    before = hashlib.sha256((scene / "scene.usda").read_bytes()).hexdigest()
    r = service.add_robot(scene)
    assert r["ok"], r
    assert hashlib.sha256((scene / "scene.usda").read_bytes()).hexdigest() == before
    lay = _layer(scene)
    assert list(lay.subLayerPaths) == ["../scene.usda"]
    assert lay.pseudoRoot.GetInfo("upAxis") == "Z"
    assert lay.pseudoRoot.GetInfo("metersPerUnit") == 1
    assert lay.pseudoRoot.GetInfo("kilogramsPerUnit") == 1
    assert lay.pseudoRoot.GetInfo("defaultPrim") == "World"
    assert lay.pseudoRoot.GetInfo("timeCodesPerSecond") == 24


def test_robot_prim(scene):
    r = service.add_robot(scene)
    assert r["place"] == "entrance"  # the first start
    lay = _layer(scene)  # keep it: a spec does not hold its layer
    p = lay.GetPrimAtPath("/World/Robot")
    refs = list(p.referenceList.GetAddedOrExplicitItems())
    assert len(refs) == 1
    assert refs[0].assetPath.endswith("/Isaac/Robots/Turtlebot/Turtlebot3/tb3_burger_processed.usda")
    assert dict(p.variantSelections) == {"ROS": "Enabled", "Sensors": "Enabled"}
    assert tuple(p.GetAttributeAtPath("/World/Robot.xformOp:translate").default[:2]) == (1.5, 2.0)
    assert p.GetAttributeAtPath("/World/Robot.xformOp:rotateZ").default == 90.0


def test_no_lidar_override(scene):
    """no RTX LiDAR tweaks; the layer has no `over` on the asset's OmniLidar."""
    service.add_robot(scene)
    lay = _layer(scene)
    caster = "Geometry/base_footprint/base_link/caster_back_link/agentic_sim_world_gen_ball"
    assert lay.GetPrimAtPath("/World/Robot/Geometry/base_footprint/base_link/base_scan") is None
    assert sorted(c.name for c in lay.GetPrimAtPath("/World/Robot").nameChildren) == ["FrictionlessMaterial", "Geometry"]
    assert lay.GetPrimAtPath(f"/World/Robot/{caster}") is not None


def test_caster_frictionless(scene):
    """the caster gets a friction-0 physics material (min combine) bound for the physics purpose."""
    service.add_robot(scene)
    lay = _layer(scene)
    m = lay.GetPrimAtPath("/World/Robot/FrictionlessMaterial")
    assert m.typeName == "Material"
    val = lambda n: lay.GetAttributeAtPath(f"/World/Robot/FrictionlessMaterial.{n}").default
    assert val("physics:staticFriction") == 0.0
    assert val("physics:dynamicFriction") == 0.0
    assert val("physics:restitution") == 0.0
    assert val("physxMaterial:frictionCombineMode") == "min"
    assert "PhysxMaterialAPI" in m.GetInfo("apiSchemas").GetAddedOrExplicitItems()
    caster = "/World/Robot/Geometry/base_footprint/base_link/caster_back_link/agentic_sim_world_gen_ball"
    b = lay.GetRelationshipAtPath(f"{caster}.material:binding:physics")
    assert list(b.targetPathList.GetAddedOrExplicitItems()) == [Sdf.Path("/World/Robot/FrictionlessMaterial")]
    assert "MaterialBindingAPI" in lay.GetPrimAtPath(caster).GetInfo("apiSchemas").GetAddedOrExplicitItems()
    assert b.GetInfo("bindMaterialAs") == "strongerThanDescendants"


def test_ball_caster(scene):
    """a 5 mm ball (ROBOTIS's Gazebo model) collides instead of the asset's box; the links stay overs."""
    service.add_robot(scene)
    lay = _layer(scene)
    link = "/World/Robot/Geometry/base_footprint/base_link/caster_back_link"
    ball = lay.GetPrimAtPath(f"{link}/agentic_sim_world_gen_ball")
    assert ball.typeName == "Sphere" and ball.attributes["radius"].default == 0.005
    assert "PhysicsCollisionAPI" in ball.GetInfo("apiSchemas").GetAddedOrExplicitItems()
    assert lay.GetPrimAtPath(f"{link}/box").GetInfo("active") is False
    for p in Sdf.Path(link).GetPrefixes()[2:]:
        assert lay.GetPrimAtPath(p).specifier == Sdf.SpecifierOver


def test_no_clock_graph(scene):
    """ros_run.py publishes /clock; the layer has no /World/RosClock."""
    service.add_robot(scene)
    lay = _layer(scene)
    assert lay.GetPrimAtPath("/World/RosClock") is None
    assert [p.name for p in lay.GetPrimAtPath("/World").nameChildren] == ["Robot"]


def test_robots_spec():
    from agentic_sim_world_gen.usd.robot import ROBOTS

    for spec in ROBOTS.values():
        assert spec["topics"]["tf_static"] == "/tf_static"
        d = spec["drive"]
        if "x_joint" in d:  # slides on base joints
            assert set(d) == {"x_joint", "y_joint", "yaw_joint"} and len(set(d.values())) == 3
        else:
            assert d["left_joint"] and d["right_joint"] and d["left_joint"] != d["right_joint"]
            assert d["wheel_radius"] > 0 and d["wheel_separation"] > 0
        lid = spec["lidar"]
        assert isinstance(lid["rays"], int) and lid["rays"] > 0 and lid["hz"] > 0
        assert 0 < lid["range_min"] < lid["range_max"]
        assert 0 <= lid["intensity"] <= 255
        assert spec["odom_hz"] > 0
        assert "overrides" not in spec
        # frame_prims: frame names that exist, to paths relative to the robot root
        for frame, rel in spec.get("frame_prims", {}).items():
            assert frame in spec["frames"].values() and not rel.startswith("/")
        assert not spec["camera_mount"]["parent"].startswith("/") and len(spec["camera_mount"]["xyz"]) == 3


def test_place_and_pose(scene):
    r = service.add_robot(scene, place="dock")
    assert (r["pose"]["x"], r["pose"]["y"], r["pose"]["yaw_deg"]) == (5.0, 6.0, 10.0)
    r = service.add_robot(scene, pose=(1, 2, 3))
    assert r["ok"] and r["place"] is None


def test_errors(scene):
    r = service.add_robot(scene, place="nope")
    assert not r["ok"] and "dock" in r["error"] and "entrance" in r["error"]
    r = service.add_robot(scene, model="nope")
    assert not r["ok"] and "turtlebot3_burger" in r["error"]
    (scene / "nav" / "places.json").unlink()
    r = service.add_robot(scene)
    assert not r["ok"] and "nav_map" in r["error"]


def test_no_nav_dir(scene):
    import shutil
    shutil.rmtree(scene / "nav")
    r = service.add_robot(scene)
    assert not r["ok"] and "nav_map" in r["error"]
    assert service.add_robot(scene, pose=(0, 0, 0))["ok"]


def test_robot_json_and_radius_warning(scene):
    r = service.add_robot(scene)
    assert any("robot_radius" in w for w in r["warnings"])
    info = json.loads((scene / "ros" / "robot.json").read_text())
    assert set(info) == {"format_version", "model", "prim", "pose", "place", "topics", "frames", "radius",
                         "drive", "lidar", "odom_hz"}
    from agentic_sim_world_gen.usd.robot import ROBOTS
    spec = ROBOTS["turtlebot3_burger"]
    assert info["drive"] == spec["drive"] and info["lidar"] == spec["lidar"] and info["odom_hz"] == spec["odom_hz"]
    assert info["topics"] == spec["topics"]
    assert info["prim"] == "/World/Robot" and info["topics"]["clock"] == "/clock"
    (scene / "nav" / "robot.json").write_text(json.dumps({"radius": 0.3}))
    # no scene.json here: only the note that the position is not checked
    (w,) = service.add_robot(scene)["warnings"]
    assert "not checked" in w


def test_deterministic(scene):
    service.add_robot(scene)
    a = (scene / "ros" / "robot.usda").read_bytes()
    service.add_robot(scene)
    assert (scene / "ros" / "robot.usda").read_bytes() == a


def test_no_reference_warning(scene, capfd):
    service.add_robot(scene)
    err = capfd.readouterr().err
    assert "Warning" not in err and "tb3_burger" not in err, err


def test_cli(scene, capsys):
    assert cli.main(["add-robot", str(scene), "--place", "dock"]) == 0
    assert "dock" in capsys.readouterr().out
    assert (scene / "ros" / "robot.usda").exists()


def test_cli_pose(scene, capsys):
    assert cli.main(["add-robot", str(scene), "--pose=-1,2,0"]) == 0
    assert service.add_robot(scene, pose=(-1, 2, 0))["ok"]


@pytest.mark.parametrize("bad", ["1,2", "a,b,c", "1,2,3,4"])
def test_cli_pose_invalid(scene, bad):
    with pytest.raises(SystemExit):
        cli.main(["add-robot", str(scene), f"--pose={bad}"])


def test_pose_and_place_exclusive(scene):
    with pytest.raises(SystemExit):
        cli.main(["add-robot", str(scene), "--pose=1,2,3", "--place", "dock"])
    r = service.add_robot(scene, place="dock", pose=(1, 2, 3))
    assert not r["ok"] and "not both" in r["error"]


def test_cli_imports_without_pxr():
    """The CLI (nav-map, ros2-pkg and the rest) must start without pxr: only add-robot needs it."""
    import subprocess
    import sys

    code = "import sys; sys.modules['pxr'] = None; import agentic_sim_world_gen.cli, agentic_sim_world_gen.service; print('ok')"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr[-800:]


# --- the camera and where the robot is put -------------------------------------------------------

CAM = "/World/Robot/Geometry/base_footprint/base_link/agentic_sim_world_gen_camera"


def test_no_camera_by_default(scene):
    r = service.add_robot(scene)
    assert _layer(scene).GetPrimAtPath(CAM) is None
    assert "camera" not in r and "camera_image" not in r["topics"]


def test_camera_prim(scene):
    import math

    from pxr import Gf

    from agentic_sim_world_gen.usd.robot import CAMERA, ROBOTS, camera_lens, camera_prim

    r = service.add_robot(scene, camera=True)
    assert r["ok"] and r["summary"].endswith("with a camera")
    assert camera_prim(ROBOTS["turtlebot3_burger"]) == CAM
    lay = _layer(scene)
    cam = lay.GetPrimAtPath(CAM)
    assert cam.typeName == "Camera" and cam.specifier == Sdf.SpecifierDef
    assert lay.GetPrimAtPath("/World/Robot/Geometry/base_footprint/base_link").specifier == Sdf.SpecifierOver
    val = lambda n: lay.GetAttributeAtPath(f"{CAM}.{n}").default
    focal, h_ap, v_ap = camera_lens(640, 480, 69.0)
    assert val("focalLength") == pytest.approx(focal) and val("horizontalAperture") == pytest.approx(h_ap)
    assert 2 * math.degrees(math.atan(h_ap / 2 / focal)) == pytest.approx(69.0)
    assert val("verticalAperture") == pytest.approx(v_ap) and v_ap == pytest.approx(h_ap * 480 / 640)
    assert tuple(val("xformOp:translate")) == pytest.approx((0.05, 0.0, 0.15))
    # USD cameras look along -Z with +Y up: after the rotation along the link's +X with +Z up
    rot = Gf.Matrix4d().SetRotate(Gf.Rotation(Gf.Vec3d(1, 0, 0), 90) * Gf.Rotation(Gf.Vec3d(0, 0, 1), -90))
    assert tuple(val("xformOp:rotateXYZ")) == (90.0, 0.0, -90.0)
    assert tuple(rot.TransformDir(Gf.Vec3d(0, 0, -1))) == pytest.approx((1, 0, 0), abs=1e-9)
    assert tuple(rot.TransformDir(Gf.Vec3d(0, 1, 0))) == pytest.approx((0, 0, 1), abs=1e-9)
    info = json.loads((scene / "ros" / "robot.json").read_text())
    c = info["camera"]
    assert c["prim"] == CAM and (c["width"], c["height"], c["hz"], c["hfov_deg"]) == (640, 480, 5, 69.0)
    assert c["lens"] == {"xyz": [0.05, 0.0, 0.16], "axes": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}
    assert c["topics"] == CAMERA["topics"] and c["frames"] == {"link": "camera_link", "optical": "camera_optical_frame"}
    assert info["topics"]["camera_image"] == "/camera/image_raw"
    assert info["topics"]["camera_depth_camera_info"] == "/camera/depth/camera_info"
    assert info["topics"]["scan"] == "/scan"


@pytest.mark.parametrize("model", ["turtlebot3_burger", "nova_carter", "ridgeback_franka", "iw_hub"])
def test_camera_image_starts_inside_its_housing(scene, model):
    """what touches the robot is never nearer than the near clip, or it would vanish from the image."""
    from agentic_sim_world_gen.usd.robot import ROBOTS, camera_prim

    assert service.add_robot(scene, model=model, camera=True)["ok"]
    lay, cam = _layer(scene), camera_prim(ROBOTS[model])
    val = lambda p, n: lay.GetAttributeAtPath(f"{p}.{n}").default
    box = lay.GetPrimAtPath(cam + "_housing")
    assert "PhysicsCollisionAPI" in box.GetInfo("apiSchemas").GetAppliedItems()
    assert val(cam + "_housing", "purpose") == "guide"
    assert tuple(val(cam + "_housing", "xformOp:translate")) == tuple(val(cam, "xformOp:translate"))
    assert val(cam + "_housing", "xformOp:scale")[0] / 2 > val(cam, "clippingRange")[0] + 0.004


def test_camera_deterministic_and_scene_untouched(scene):
    before = (scene / "scene.usda").read_bytes()
    service.add_robot(scene, camera=True)
    a = (scene / "ros" / "robot.usda").read_bytes()
    service.add_robot(scene, camera=True)
    assert (scene / "ros" / "robot.usda").read_bytes() == a
    assert (scene / "scene.usda").read_bytes() == before


@pytest.fixture
def room(tmp_path):
    """A 4 x 4 m room with a scene definition (no network), a raised floor in the north and a shelf; a
    hand-made scene.usda (add_robot only reads it) and places.json."""
    from tests.test_nav import make
    from tests.test_usability import DOOR

    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: []})())
    try:
        d = make(tmp_path, [], width=4.0, depth=6.0, openings=DOOR,
                 levels=[{"id": "back", "rect": [0, 4, 4, 6], "height": 0.3}])
    finally:
        service.set_provider(None)
    (d / "scene.usda").write_text(SCENE)
    (d / "nav").mkdir(exist_ok=True)
    places = {"places": [{"name": "start_door", "kind": "start", "x": 2.0, "y": 0.4, "yaw_deg": 90.0}]}
    (d / "nav" / "places.json").write_text(json.dumps(places))
    return d


def test_z_on_the_ground(room):
    r = service.add_robot(room)
    assert r["ok"] and r["pose"]["z"] == pytest.approx(0.01) and r["warnings"] == []
    r = service.add_robot(room, pose=(2.0, 5.0, 0.0))
    assert r["ok"] and r["pose"]["z"] == pytest.approx(0.31)
    assert json.loads((room / "ros" / "robot.json").read_text())["pose"]["z"] == pytest.approx(0.31)
    lay = _layer(room)  # keep it: a spec does not hold its layer
    t = lay.GetAttributeAtPath("/World/Robot.xformOp:translate").default
    assert t[2] == pytest.approx(0.31)


def test_mcp_add_robot_force_and_camera(room):
    """The MCP tool takes the force=true that the refusal tells about, and camera."""
    from tests.test_mcp_args import call

    r = call("add_robot", {"scene_dir": str(room), "pose": [4.0, 2.0, 0.0]}).structured_content
    assert not r["ok"] and "force=true" in r["error"] and not (room / "ros").exists()
    r = call("add_robot", {"scene_dir": str(room), "pose": [4.0, 2.0, 0.0], "force": True, "camera": True})
    r = r.structured_content
    assert r["ok"] and any("force" in w for w in r["warnings"]) and r["camera"]["topics"]["image"] == "/camera/image_raw"


def test_tb3_below_a_raised_object(tmp_path):
    """The check uses the model's height (TurtleBot3 Burger 0.192 m): an object hung at 0.5 m does not refuse it."""
    from tests.test_nav import make
    from tests.test_usability import CATALOG, DOOR

    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    try:
        d = make(tmp_path, [{"id": "hung", "query": "shelf", "position": [2.0, 2.0], "z": 0.5},
                            {"id": "shelf", "query": "shelf", "position": [2.0, 3.2]}], openings=DOOR)
    finally:
        service.set_provider(None)
    (d / "scene.usda").write_text(SCENE)
    assert service.add_robot(d, pose=(2.0, 2.0, 0.0))["ok"]
    assert service.add_robot(d, pose=(2.0, 3.2, 0.0))["blocked_by"] == ["shelf"]


def test_blocked_and_force(room):
    """a pose in a wall is refused (the wall's id, no file written); force writes it with a warning."""
    before = hashlib.sha256((room / "scene.usda").read_bytes()).hexdigest()
    r = service.add_robot(room, pose=(4.0, 2.0, 0.0))
    assert not r["ok"] and r["blocked_by"][0].startswith("wall:") and "force" in r["error"]
    assert not (room / "ros").exists()
    r = service.add_robot(room, pose=(4.0, 2.0, 0.0), force=True)
    assert r["ok"] and any("force" in w and "wall:" in w for w in r["warnings"])
    assert (room / "ros" / "robot.usda").exists()
    assert hashlib.sha256((room / "scene.usda").read_bytes()).hexdigest() == before
    assert not service.add_robot(room, pose=(2.0, 4.0, 0.0))["ok"]  # on the raised floor's edge


def test_nova_carter(scene):
    """Nova Carter through Isaac Sim's ROS 2 sample, its frames found through frame_prims."""
    from agentic_sim_world_gen.usd.robot import ROBOTS, camera_prim

    r = service.add_robot(scene, model="nova_carter", camera=True)
    assert r["ok"], r
    lay = _layer(scene)
    p = lay.GetPrimAtPath("/World/Robot")
    (ref,) = p.referenceList.GetAddedOrExplicitItems()
    assert ref.assetPath.endswith("/Isaac/Samples/ROS2/Robots/Nova_Carter_ROS.usd")
    assert dict(p.variantSelections) == {"ROS": "Enabled"}
    assert lay.GetPrimAtPath("/World/Robot/FrictionlessMaterial") is None  # real swivel casters
    cam = camera_prim(ROBOTS["nova_carter"])
    assert cam == "/World/Robot/chassis_link/agentic_sim_world_gen_camera"
    assert lay.GetPrimAtPath(cam).typeName == "Camera"
    assert lay.GetPrimAtPath("/World/Robot/chassis_link").specifier == Sdf.SpecifierOver
    info = json.loads((scene / "ros" / "robot.json").read_text())
    spec = ROBOTS["nova_carter"]
    assert info["frames"] == {"odom": "odom", "base_link": "base_link", "base_scan": "front_2d_lidar"}
    assert info["frame_prims"] == {"base_link": "chassis_link/base_link",
                                   "front_2d_lidar": "chassis_link/sensors/front_RPLidar"}
    assert info["drive"] == spec["drive"] and info["drive"]["left_joint"] == "joint_wheel_left"
    assert info["radius"] == 0.66 and info["camera"]["prim"] == cam
    assert any("robot_radius" in w for w in r["warnings"])  # nav/ was made for radius 0.1


def test_tb3_has_no_frame_prims(scene):
    service.add_robot(scene)
    assert "frame_prims" not in json.loads((scene / "ros" / "robot.json").read_text())


@pytest.mark.parametrize("model", ["turtlebot3_burger", "nova_carter", "ridgeback_franka", "iw_hub"])
@pytest.mark.parametrize("camera", [False, True])
def test_write_layer_spec_matches_add_robot(scene, tmp_path, model, camera):
    """write_layer takes (spec, ref); for a ROBOTS row it writes the same bytes as add_robot, and robot.json
    is made of the ROBOTS row alone (no model-name lookup)."""
    from agentic_sim_world_gen.usd import robot as r

    res = service.add_robot(scene, model=model, pose=(1.0, 2.0, 30.0), camera=camera)
    assert res["ok"], res
    spec = r.ROBOTS[model]
    out = r.write_layer(scene / "scene.usda", scene / "ros" / "direct.usda", spec, r.asset_ref(spec),
                        1.0, 2.0, 30.0, res["pose"]["z"], camera=camera)
    a = (scene / "ros" / "robot.usda").read_bytes()
    b = out.read_bytes()
    assert a == b
    info = json.loads((scene / "ros" / "robot.json").read_text())
    assert info["drive"] == spec["drive"] and info["lidar"] == spec["lidar"] and info["radius"] == spec["radius"]
    assert ("camera" in info) == camera
    if camera:
        assert info["camera"]["prim"] == r.camera_prim(spec)
    layer = Sdf.Layer.FindOrOpen(str(scene / "ros" / "robot.usda"))
    pspec = layer.GetPrimAtPath(r.ROBOT_PRIM)
    assert [ref.assetPath for ref in pspec.referenceList.GetAddedOrExplicitItems()] == [r.asset_ref(spec)]
    assert dict(pspec.variantSelections) == spec["variants"]


def test_camera_only_adds_its_two_prims(scene):
    """The camera layer without the camera and its housing is, byte for byte, the layer made without --camera."""
    service.add_robot(scene)
    plain = (scene / "ros" / "robot.usda").read_text()
    info = json.loads((scene / "ros" / "robot.json").read_text())
    service.add_robot(scene, camera=True)
    lay = _layer(scene)
    parent = lay.GetPrimAtPath(CAM).nameParent
    for path in (CAM, CAM + "_housing"):
        assert path not in plain and path.rsplit("/", 1)[1] not in plain
        del parent.nameChildren[path.rsplit("/", 1)[1]]
    assert lay.ExportToString() == plain
    with_cam = json.loads((scene / "ros" / "robot.json").read_text())
    del with_cam["camera"]
    with_cam["topics"] = {k: v for k, v in with_cam["topics"].items() if not k.startswith("camera_")}
    assert with_cam == info


def test_cli_camera_force(room, capsys):
    """--force and --camera reach add_robot: the pose is in the east wall."""
    args = ["add-robot", str(room), "--pose=4,2,0", "--camera"]
    assert cli.main(args) != 0 and not (room / "ros").exists()
    assert "with a camera" not in capsys.readouterr().out
    assert cli.main([*args, "--force"]) == 0
    assert "with a camera" in capsys.readouterr().out
    lay = _layer(room)
    assert lay.GetPrimAtPath(CAM) is not None


def _places(room, *rows):
    (room / "nav").mkdir(exist_ok=True)
    (room / "nav" / "places.json").write_text(json.dumps({"places": [
        {"name": n, "kind": k, "x": x, "y": y, "yaw_deg": 0.0} for n, k, x, y in rows]}))


def test_a_refusal_names_the_places_that_fit(room):
    _places(room, ("start:a", "start", 4.0, 2.0), ("shelf", "goal", 2.0, 2.0), ("room", "room", 2.0, 1.5))
    (room / "nav" / "robot.json").write_text(json.dumps({"radius": 0.05}))
    for kw in ({}, {"place": "start:a"}, {"pose": (4.0, 2.0, 0.0)}):
        r = service.add_robot(room, **kw)
        assert not r["ok"] and r["fits_at"] == ["room", "shelf"] and "it fits at: room, shelf" in r["error"], (kw, r)
        assert any("nav_map" in w for w in r["warnings"])
    assert not (room / "ros").exists()


def test_a_refusal_makes_the_grid_once(room, monkeypatch):
    """The grid is the slow part: 40 places that do not fit took 20 s."""
    from agentic_sim_world_gen import nav

    calls, build = [], nav.build
    monkeypatch.setattr(nav, "build", lambda *a, **k: calls.append(1) or build(*a, **k))
    r = service.add_robot(room, pose=(-5.0, -5.0, 0.0))
    assert not r["ok"] and r["fits_at"] and len(calls) == 1


@pytest.mark.parametrize("text", ["{", "[]", '{"places": [{"name": "a", "x": 1, "y": 1}]}'])
def test_a_refusal_with_a_broken_places_file(room, text):
    (room / "nav" / "places.json").write_text(text)
    r = service.add_robot(room, pose=(-5.0, -5.0, 0.0))
    assert not r["ok"] and r["blocked_by"] == ["outside"] and r["fits_at"] == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_pose_that_is_not_finite(room, bad):
    r = service.add_robot(room, pose=(bad, 0.0, 0.0), force=True)
    assert not r["ok"] and "finite" in r["error"] and not (room / "ros").exists()


def test_others(scene, capsys):
    """copies of the robot with their own pose and topics; nothing changes without them."""
    assert service.add_robot(scene, camera=True)["ok"]
    usd, js = (scene / "ros" / "robot.usda").read_text(), (scene / "ros" / "robot.json").read_text()
    assert "others" not in js
    assert cli.main(["add-robot", str(scene), "--camera", "--also", "3,2,45", "--also=-1,2,0"]) == 0
    assert "robot2 at (3.00, 2.00), yaw 45 deg; robot3 at (-1.00, 2.00)" in capsys.readouterr().out
    info = json.loads((scene / "ros" / "robot.json").read_text())
    others = info.pop("others")
    assert info == json.loads(js)
    assert [(o["name"], o["prim"], o["pose"]["x"]) for o in others] == [("robot2", "/World/Robot2", 3.0), ("robot3", "/World/Robot3", -1.0)]
    assert others[0]["topics"]["scan"] == "/robot2/scan" and others[0]["topics"]["tf"] == "/robot2/tf"
    assert others[0]["topics"]["clock"] == "/clock" and not any(k.startswith("camera") for k in others[0]["topics"])
    lay = _layer(scene)
    a, b = (lay.GetPrimAtPath(p) for p in ("/World/Robot", "/World/Robot2"))
    assert list(a.referenceList.GetAddedOrExplicitItems()) == list(b.referenceList.GetAddedOrExplicitItems())
    assert dict(a.variantSelections) == dict(b.variantSelections)
    assert tuple(lay.GetAttributeAtPath("/World/Robot2.xformOp:translate").default[:2]) == (3.0, 2.0)
    assert lay.GetAttributeAtPath("/World/Robot2.xformOp:rotateZ").default == 45.0
    copy = b.layer.ExportToString()
    assert copy.count("</World/Robot/") == copy.count("</World/Robot2/") == copy.count("</World/Robot3/") > 0  # e.g. the friction
    del a, b, lay  # the file cannot be written anew while its layer is held
    assert service.add_robot(scene, camera=True)["ok"]  # one robot again
    assert (scene / "ros" / "robot.usda").read_text() == usd and (scene / "ros" / "robot.json").read_text() == js


@pytest.mark.parametrize(("others", "error"), [
    ([(1.6, 2.0, 0.0)], "robot2 at .* would overlap robot1"),
    ([(3.0, 2.0, 0.0), (3.1, 2.0, 0.0)], "robot3 at .* would overlap robot2"),
    ([(float("nan"), 2.0, 0.0)], "robot2 must be three finite numbers"),
    ([(1.0, 2.0)], "robot2 must be three finite numbers"),
])
def test_others_that_do_not_fit(scene, others, error):
    r = service.add_robot(scene, others=others)
    assert not r["ok"] and re.search(error, r["error"]) and not (scene / "ros" / "robot.json").exists()


def test_others_forced(scene):
    r = service.add_robot(scene, others=[(1.6, 2.0, 0.0)], force=True)
    assert r["ok"] and any("overlaps robot1" in w for w in r["warnings"])
