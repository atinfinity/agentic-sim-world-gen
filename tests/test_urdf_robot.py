"""urdf_spec: a ROBOTS row from a URDF and the user's spec. No pxr."""
import tempfile
from pathlib import Path

import pytest

from agentic_sim_world_gen.urdf_robot import hash_inputs, urdf_spec

DIFFBOT = Path(__file__).parent / "fixtures" / "urdf" / "diffbot.urdf"
USER = {"radius": 0.2, "height": 0.3, "lidar": {"rays": 360, "range_min": 0.1, "range_max": 10.0, "hz": 5}}


def robot(joints: str, links: str = "") -> str:
    return f'<robot name="r"><link name="base_link"/><link name="base_scan"/>{links}{joints}</robot>'


def wheel(name: str, y: float, kind: str = "continuous", geom: str = '<cylinder radius="0.07" length="0.02"/>') -> tuple[str, str]:
    link = f'<link name="{name}_l"><collision><geometry>{geom}</geometry></collision></link>'
    joint = (f'<joint name="{name}" type="{kind}"><parent link="base_link"/><child link="{name}_l"/>'
             f'<origin xyz="0 {y} 0"/></joint>')
    return link, joint


def test_diffbot():
    s = urdf_spec(DIFFBOT, USER)
    assert s.ok and s.name == "diffbot" and s.missing == []
    assert s.row["drive"] == {"left_joint": "left_wheel_joint", "right_joint": "right_wheel_joint",
                              "wheel_radius": 0.05, "wheel_separation": 0.24}
    assert s.row["frames"] == {"odom": "odom", "base_link": "base_link", "base_scan": "base_scan"}
    assert s.row["lidar"]["intensity"] == 200.0 and s.row["topics"]["cmd_vel"] == "/cmd_vel"
    assert s.row["frictionless"] == [] and s.row["odom_hz"] == 30 and "camera_mount" not in s.row
    assert s.packages == [] and s.meshes == [] and "caster" in s.links
    assert s.joints["caster_joint"]["type"] == "fixed"
    assert len(hash_inputs(s, DIFFBOT)) == 64


def test_user_spec_wins_and_camera():
    cam = {"parent": "base_link", "xyz": [0.1, 0, 0.2]}
    s = urdf_spec(DIFFBOT, {**USER, "camera_mount": cam, "drive": {"wheel_radius": 0.06}})
    assert s.row["drive"]["wheel_radius"] == 0.06 and s.row["drive"]["left_joint"] == "left_wheel_joint"
    assert s.row["camera_mount"] == cam


def test_missing_keys_and_joint_list():
    s = urdf_spec(DIFFBOT, {})
    assert not s.ok and s.row is None
    assert {"radius", "height", "lidar.rays", "lidar.hz"} <= set(s.missing)
    assert "left_wheel_joint" in s.joints


def test_wrong_joint_name():
    s = urdf_spec(DIFFBOT, {**USER, "drive": {"left_joint": "nope", "right_joint": "right_wheel_joint"}})
    assert not s.ok and any("'nope' is not a joint" in m and "left_wheel_joint" in m for m in s.missing)


def test_three_continuous_joints_need_names():
    l1, j1 = wheel("a", 0.1)
    l2, j2 = wheel("b", -0.1)
    l3, j3 = wheel("c", 0.0)
    xml = robot(j1 + j2 + j3, l1 + l2 + l3)
    s = urdf_spec(_write(xml), USER)
    assert not s.ok and any(m.startswith("drive.left_joint") for m in s.missing)
    s = urdf_spec(_write(xml), {**USER, "drive": {"left_joint": "a", "right_joint": "b"}})
    assert s.ok and s.row["drive"]["wheel_separation"] == 0.2


def test_wheels_on_different_parents_are_not_guessed():
    l1, j1 = wheel("a", 0.1)
    l2, j2 = wheel("b", -0.1)
    j2 = j2.replace('<parent link="base_link"/>', '<parent link="base_scan"/>')
    xml = robot(j1 + j2, l1 + l2)
    s = urdf_spec(_write(xml), USER)
    assert not s.ok and any(m.startswith("drive.left_joint") and "different parent" in m for m in s.missing)
    s = urdf_spec(_write(xml), {**USER, "drive": {"left_joint": "a", "right_joint": "b"}})
    assert not s.ok and any(m.startswith("drive.wheel_separation") for m in s.missing)
    s = urdf_spec(_write(xml), {**USER, "drive": {"left_joint": "a", "right_joint": "b", "wheel_separation": 0.3}})
    assert s.ok and s.row["drive"]["wheel_separation"] == 0.3


def test_mesh_wheel_needs_radius():
    l1, j1 = wheel("a", 0.1, geom='<mesh filename="package://mypkg/meshes/w.stl"/>')
    l2, j2 = wheel("b", -0.1, geom='<mesh filename="meshes/w.stl"/>')
    p = _write(robot(j1 + j2, l1 + l2))
    s = urdf_spec(p, USER)
    assert not s.ok and any(m.startswith("drive.wheel_radius") for m in s.missing)
    assert s.packages == ["mypkg"] and len(s.meshes) == 2 and s.inputs == [str(p.parent / "meshes/w.stl")]
    assert urdf_spec(p, {**USER, "drive": {"wheel_radius": 0.07}}).ok


def test_not_a_urdf(tmp_path):
    p = tmp_path / "x.urdf"
    p.write_text("<sdf/>")
    with pytest.raises(ValueError):
        urdf_spec(p, USER)
    p.write_text("<robot")
    with pytest.raises(ValueError):
        urdf_spec(p, USER)


def _write(xml: str) -> Path:
    d = Path(tempfile.mkdtemp())
    p = d / "r.urdf"
    p.write_text(xml)
    return p
