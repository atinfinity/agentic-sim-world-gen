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
             f'<origin xyz="0 {y} 0"/><axis xyz="0 1 0"/></joint>')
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


@pytest.mark.parametrize("key,val,says", [
    ("drive", 5, "drive (must be an object"),
    ("drive", 0, "drive (must be an object"),
    ("drive", [1], "drive (must be an object"),
    ("drive", "x", "drive (must be an object"),
    ("drive", {"left_joint": ["left_wheel_joint"], "right_joint": "right_wheel_joint"}, "drive.left_joint (must be a joint name"),
    ("drive", {"left_joint": "", "right_joint": "right_wheel_joint"}, "drive.left_joint (must be a joint name"),
    ("drive", {"left_joint": "left_wheel_joint", "right_joint": "left_wheel_joint"}, "both are 'left_wheel_joint'"),
    ("drive", {"left_joint": "left_wheel_joint", "right_joint": "left_wheel_joint", "wheel_separation": 0.2}, "both are"),
    ("drive", {"wheel_radius": 0}, "drive.wheel_radius (must be a positive number"),
    ("drive", {"wheel_radius": "a"}, "drive.wheel_radius (must be a positive number"),
    ("drive", {"wheel_radius": float("nan")}, "drive.wheel_radius (must be a positive number"),
    ("drive", {"wheel_radius": float("inf")}, "drive.wheel_radius (must be a positive number"),
    ("drive", {"wheel_radius": 10**400}, "drive.wheel_radius (must be a positive number"),
    ("drive", {"wheel_separation": -1}, "drive.wheel_separation (must be a positive number"),
    ("frames", 5, "frames (must be an object"),
    ("frames", {"base_link": ["base_link"]}, "frames (must be an object"),
    ("topics", "x", "topics (must be an object"),
    ("topics", {"scan": 5}, "topics (must be an object"),
    ("frame_prims", 5, "frame_prims (must be an object"),
    ("odom_hz", 0, "odom_hz (must be a positive number"),
    ("odom_hz", "x", "odom_hz (must be a positive number"),
    ("odom_hz", True, "odom_hz (must be a positive number"),
    ("radius", True, "radius (must be a positive number"),
    ("radius", "0.2", "radius (must be a positive number"),
    ("height", -1, "height (must be a positive number"),
    ("lidar", {**USER["lidar"], "intensity": "x"}, "lidar.intensity (must be a number"),
])
def test_bad_values_are_named(key, val, says):
    s = urdf_spec(DIFFBOT, {**USER, key: val})
    assert not s.ok and any(says in m for m in s.missing), s.missing


@pytest.mark.parametrize("axis,ok", [("0 1 0", True), ("0 2 0", True), ("0.02 1 0", True), ("0 -1 0", False),
                                     ("0 0 1", False), ("0 0 0", False), ("nan nan nan", False),
                                     ("0 inf 0", False), (None, False)])  # None: URDF's default, x
def test_wheel_axis_points_left(axis, ok):
    """ros_run.py turns both wheels by +v/r: with an axis to the right that wheel would turn backward."""
    l1, j1 = wheel("a", 0.1)
    l2, j2 = wheel("b", -0.1)
    j2 = j2.replace('<axis xyz="0 1 0"/>', f'<axis xyz="{axis}"/>' if axis else "")
    s = urdf_spec(_write(robot(j1 + j2, l1 + l2)), USER)
    assert s.ok == ok, s.missing
    if not ok:
        assert len(s.missing) == 1 and s.missing[0].startswith("drive.right_joint (the axis of 'b' is"), s.missing


def test_wheel_axis_through_the_joint_rpy():
    """axis z in a joint frame rolled by -90 deg points to +y (common in real URDFs), by +90 deg to -y."""
    l1, j1 = wheel("a", 0.1)
    l2, j2 = wheel("b", -0.1)
    for roll, ok in ((-1.5707963, True), (1.5707963, False)):
        j = j2.replace('<origin xyz="0 -0.1 0"/><axis xyz="0 1 0"/>',
                       f'<origin xyz="0 -0.1 0" rpy="{roll} 0 0"/><axis xyz="0 0 1"/>')
        assert j != j2
        assert urdf_spec(_write(robot(j1 + j, l1 + l2)), USER).ok == ok


@pytest.mark.parametrize("yaw", [3.1415927, 1.5707963, 0])
def test_wheel_axis_is_seen_from_base_link(yaw):
    """/odom and /scan are relative to base_link: a root link turned another way does not matter."""
    l1, j1 = wheel("a", 0.1)
    l2, j2 = wheel("b", -0.1)
    root = ('<link name="top"/><joint name="yaw" type="fixed"><parent link="top"/><child link="base_link"/>'
            f'<origin xyz="0 0 0" rpy="0 0 {yaw}"/></joint>')
    assert urdf_spec(_write(robot(j1 + j2, l1 + l2 + root)), USER).ok
    back = urdf_spec(_write(robot((j1 + j2).replace("0 1 0", "0 -1 0"), l1 + l2 + root)), USER)
    assert not back.ok and "seen from base_link" in back.missing[0], back.missing


def test_rays_may_be_written_as_a_float():
    s = urdf_spec(DIFFBOT, {**USER, "lidar": {**USER["lidar"], "rays": 360.0}})
    assert s.ok and s.row["lidar"]["rays"] == 360 and isinstance(s.row["lidar"]["rays"], int)


@pytest.mark.parametrize("rays", [0.5, 0, True])
def test_rays_is_a_whole_number(rays):
    s = urdf_spec(DIFFBOT, {**USER, "lidar": {**USER["lidar"], "rays": rays}})
    assert not s.ok and any(m.startswith("lidar.rays (") for m in s.missing), s.missing


def test_unexpanded_xacro_is_named():
    l1, j1 = wheel("a", 0.1)
    with pytest.raises(ValueError, match=r"joint 'a' xyz.*xacro"):
        urdf_spec(_write(robot(j1.replace("0 0.1 0", "0 ${r} 0"), l1)), USER)


def test_wheel_bottom():
    """The lowest point of the drive wheels in the root link's frame, through the joints above them."""
    assert urdf_spec(DIFFBOT, USER).wheel_bottom == pytest.approx(0.0)  # joints at z = the wheel radius
    l1, j1 = wheel("a", 0.1)
    l2, j2 = wheel("b", -0.1)
    s = urdf_spec(_write(robot(j1 + j2, l1 + l2)), USER)  # joints at the root link's height
    assert s.wheel_bottom == pytest.approx(-0.07)
    foot = ('<link name="foot"/><joint name="up" type="fixed"><parent link="foot"/><child link="base_link"/>'
            '<origin xyz="0 0 0.07"/></joint>')
    assert urdf_spec(_write(robot(j1 + j2, l1 + l2 + foot)), USER).wheel_bottom == pytest.approx(0.0)
    # base_link rolled by 90 deg: its y axis points up, so the wheels are at z = 0.07 + 0.1 and 0.07 - 0.1
    rolled = foot.replace('xyz="0 0 0.07"', 'xyz="0 0 0.07" rpy="1.5707963 0 0"')
    assert urdf_spec(_write(robot(j1 + j2, l1 + l2 + rolled)), USER).wheel_bottom == pytest.approx(-0.10)
    # yawed by 90 deg (its y axis points to -x), then pitched by 90 deg (-x points up): the same heights
    turned = foot.replace('xyz="0 0 0.07"', 'xyz="0 0 0.07" rpy="0 1.5707963 1.5707963"')
    up = ('<link name="top"/><joint name="yaw" type="fixed"><parent link="top"/><child link="foot"/>'
          '<origin xyz="0 0 0" rpy="0 1.5707963 0"/></joint>')
    yawed = foot.replace('xyz="0 0 0.07"', 'xyz="0 0 0" rpy="0 0 1.5707963"')
    assert urdf_spec(_write(robot(j1 + j2, l1 + l2 + yawed + up)), USER).wheel_bottom == pytest.approx(-0.17)
    assert urdf_spec(_write(robot(j1 + j2, l1 + l2 + turned)), USER).wheel_bottom == pytest.approx(0.0)
