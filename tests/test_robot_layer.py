"""add_robot: ros/robot.usda over an untouched scene.usda; nothing is resolved over the network."""

import hashlib
import json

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
    caster = "Geometry/base_footprint/base_link/caster_back_link/box"
    assert lay.GetPrimAtPath("/World/Robot/Geometry/base_footprint/base_link/base_scan") is None
    assert sorted(c.name for c in lay.GetPrimAtPath("/World/Robot").nameChildren) == ["FrictionlessMaterial", "Geometry"]
    assert lay.GetPrimAtPath(f"/World/Robot/{caster}") is not None


def test_caster_frictionless(scene):
    """the box caster gets a friction-0 physics material (min combine) bound for the physics purpose."""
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
    caster = "/World/Robot/Geometry/base_footprint/base_link/caster_back_link/box"
    b = lay.GetRelationshipAtPath(f"{caster}.material:binding:physics")
    assert list(b.targetPathList.GetAddedOrExplicitItems()) == [Sdf.Path("/World/Robot/FrictionlessMaterial")]
    assert "MaterialBindingAPI" in lay.GetPrimAtPath(caster).GetInfo("apiSchemas").GetAddedOrExplicitItems()
    assert b.GetInfo("bindMaterialAs") == "strongerThanDescendants"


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
        assert d["left_joint"] and d["right_joint"] and d["left_joint"] != d["right_joint"]
        assert d["wheel_radius"] > 0 and d["wheel_separation"] > 0
        lid = spec["lidar"]
        assert isinstance(lid["rays"], int) and lid["rays"] > 0 and lid["hz"] > 0
        assert 0 < lid["range_min"] < lid["range_max"]
        assert 0 <= lid["intensity"] <= 255
        assert spec["odom_hz"] > 0
        assert "overrides" not in spec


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
    assert r["warnings"] and "robot_radius" in r["warnings"][0]
    info = json.loads((scene / "ros" / "robot.json").read_text())
    assert set(info) == {"format_version", "model", "prim", "pose", "place", "topics", "frames", "radius",
                         "drive", "lidar", "odom_hz"}
    from agentic_sim_world_gen.usd.robot import ROBOTS
    spec = ROBOTS["turtlebot3_burger"]
    assert info["drive"] == spec["drive"] and info["lidar"] == spec["lidar"] and info["odom_hz"] == spec["odom_hz"]
    assert info["topics"] == spec["topics"]
    assert info["prim"] == "/World/Robot" and info["topics"]["clock"] == "/clock"
    (scene / "nav" / "robot.json").write_text(json.dumps({"radius": 0.3}))
    assert service.add_robot(scene)["warnings"] == []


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
