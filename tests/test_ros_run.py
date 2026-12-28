"""scripts/isaac/ros_run.py: the pure helpers and a bare import, without Isaac Sim or rclpy."""

import importlib.util
import json
import math
import sys
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parent.parent / "scripts" / "isaac" / "ros_run.py"
ROBOT = Path(__file__).resolve().parent.parent / "ros2" / "agentic_sim_world_gen_ros" / "test" / "fixtures" / "scene_v1" / "ros" / "robot.json"


@pytest.fixture(scope="module")
def rr():
    spec = importlib.util.spec_from_file_location("ros_run", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_import_needs_no_isaac(rr):
    assert "isaacsim" not in sys.modules and "rclpy" not in sys.modules
    assert callable(rr.main)


def test_wheel_targets(rr):
    assert rr.wheel_targets(0.1, 0.0, 0.033, 0.16) == pytest.approx((0.1 / 0.033, 0.1 / 0.033))
    left, right = rr.wheel_targets(0.0, 1.0, 0.033, 0.16)
    assert left == pytest.approx(-right) and right == pytest.approx(0.08 / 0.033)


def test_rel_pose_starts_at_origin(rr):
    p0 = (2.0, 1.0, math.pi / 2)
    assert rr.rel_pose(p0, (2.0, 1.0), math.pi / 2) == pytest.approx((0, 0, 0), abs=1e-12)
    x, y, a = rr.rel_pose(p0, (2.0, 2.0), math.pi / 2 + 0.3)  # 1 m ahead of a robot facing +Y
    assert (x, y, a) == pytest.approx((1.0, 0.0, 0.3))


def test_rel_pose_wraps_yaw(rr):
    assert rr.rel_pose((0, 0, math.pi - 0.1), (0, 0), -math.pi + 0.1)[2] == pytest.approx(0.2)


def test_stamp(rr):
    assert rr.stamp(1.5) == (1, 500_000_000)
    assert rr.stamp(0.0) == (0, 0)
    sec, nsec = rr.stamp(2.9999999999)  # rounds up: carry into sec
    assert (sec, nsec) == (3, 0)


def test_every(rr):
    assert rr.every(60, 10) == 6
    assert rr.every(60, 30) == 2
    assert rr.every(60, 120) == 1


def test_ray_dirs(rr):
    d = rr.ray_dirs(360)
    assert d.shape == (360, 3)
    assert d[0] == pytest.approx((1, 0, 0)) and d[90] == pytest.approx((0, 1, 0))
    assert (abs((d**2).sum(1) - 1) < 1e-12).all()


def test_clip_ranges(rr):
    r = rr.clip_ranges([0.05, 0.12, 1.0, 3.5, 3.6, math.inf], 0.12, 3.5)
    assert list(r) == [math.inf, 0.12, 1.0, 3.5, math.inf, math.inf]


def test_scan_intensities(rr):
    r = rr.scan_intensities([0.05, 0.16, 1.0, 8.0, 8.1, math.inf], 0.16, 8.0, 200.0)
    assert list(r) == [0.0, 200.0, 200.0, 200.0, 0.0, 0.0]


def test_lidar_is_lds02(rr):
    lid = json.loads(ROBOT.read_text())["lidar"]
    assert lid == {"rays": 360, "range_min": 0.16, "range_max": 8.0, "hz": 5, "intensity": 200.0}


def test_load_robot(rr, tmp_path):
    (tmp_path / "robot.json").write_text(ROBOT.read_text())
    robot = rr.load_robot(tmp_path / "robot.usda")
    assert robot["drive"]["left_joint"] and robot["lidar"]["rays"] == 360


def test_load_robot_missing_keys(rr, tmp_path):
    data = json.loads(ROBOT.read_text())
    del data["lidar"]["rays"], data["lidar"]["intensity"], data["odom_hz"]
    del data["drive"]
    (tmp_path / "robot.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="lidar.rays") as e:
        rr.load_robot(tmp_path / "robot.usda")
    assert "add-robot" in str(e.value) and "lidar.rays" in str(e.value) and "lidar.intensity" in str(e.value) and "odom_hz" in str(e.value)


def test_load_robot_no_file(rr, tmp_path):
    with pytest.raises(ValueError, match="add-robot"):
        rr.load_robot(tmp_path / "robot.usda")


def test_is_self_hit_ignores_siblings_with_the_same_prefix(rr):
    assert rr.is_self_hit("/World/Robot", "/World/Robot")
    assert rr.is_self_hit("/World/Robot/base_link", "/World/Robot")
    assert not rr.is_self_hit("/World/Robot2", "/World/Robot")
    assert not rr.is_self_hit("/World/Robot2/base_link", "/World/Robot")
    assert not rr.is_self_hit("/World/Table", "/World/Robot")


def test_odom_twist_forward_projection(rr):
    twist = rr.odom_twist((0.0, 0.0, math.pi / 2), (0.0, 0.2, math.pi / 2), 0.1)  # facing +Y, moved 0.2 m along +Y
    assert twist == pytest.approx((2.0, 0.0, 0.0))
    twist = rr.odom_twist((0.0, 0.0, math.pi / 2), (0.2, 0.0, math.pi / 2), 0.1)  # to its right: no forward speed
    assert twist == pytest.approx((0.0, -2.0, 0.0))
    v, _, _ = rr.odom_twist((0.0, 0.0, 0.0), (-0.1, 0.0, 0.0), 0.1)
    assert v == pytest.approx(-1.0)


def test_odom_twist_yaw_wraps(rr):
    _, _, w = rr.odom_twist((0.0, 0.0, math.pi - 0.05), (0.0, 0.0, -math.pi + 0.05), 0.1)
    assert w == pytest.approx(1.0)
    _, _, w = rr.odom_twist((0.0, 0.0, -math.pi + 0.05), (0.0, 0.0, math.pi - 0.05), 0.1)
    assert w == pytest.approx(-1.0)


def test_frame_prim_name(rr):
    """robot.json frame_prims names the prim of a frame; without it the prim has the frame's name."""
    robot = json.loads(ROBOT.read_text())
    assert rr.frame_prim_name(robot, "base_scan") == "base_scan"
    robot["frames"]["base_scan"] = "front_2d_lidar"
    robot["frame_prims"] = {"front_2d_lidar": "chassis_link/sensors/front_RPLidar"}
    assert rr.frame_prim_name(robot, "base_scan") == "chassis_link/sensors/front_RPLidar"
    assert rr.frame_prim_name(robot, "base_link") == "base_link"


def _q(axis, deg):
    h = math.radians(deg) / 2
    s = math.sin(h)
    return tuple(c for c in (math.cos(h), *(s * a for a in axis)))


def test_render_time_is_the_update_the_image_shows(rr):
    assert rr.RENDER_LAG == 2
    assert rr.render_time([]) is None
    assert rr.render_time([0.1, 0.2]) is None  # nothing that old yet
    assert rr.render_time([0.1, 0.2, 0.3]) == 0.1
    assert rr.render_time([0.1, 0.2, 0.3, 0.4]) == 0.2
    assert rr.render_time([0.1, 0.2], lag=0) == 0.2


def test_tilt_deg(rr):
    assert rr.tilt_deg((1, 0, 0, 0)) == pytest.approx(0)
    assert rr.tilt_deg(_q((0, 0, 1), 90)) == pytest.approx(0, abs=1e-6)  # yaw is not tilt
    assert rr.tilt_deg(_q((1, 0, 0), 5)) == pytest.approx(5)
    assert rr.tilt_deg(_q((0, 1, 0), -3)) == pytest.approx(3)


def test_scan_rays_level_matches_full_rotation(rr):
    import numpy as np

    local = rr.ray_dirs(360)
    q = _q((0, 0, 1), 30)
    org, dirs = rr.scan_rays((1.0, 2.0, 0.1), q, (0.1, 0.0, 0.2), local)
    rot = rr.quat_to_rot(*q)
    assert org == pytest.approx(np.array([1.0, 2.0, 0.1]) + rot @ (0.1, 0.0, 0.2))
    assert dirs == pytest.approx(local @ rot.T)


def test_scan_rays_ignore_roll_and_pitch(rr):
    import numpy as np

    local = rr.ray_dirs(360)
    yaw = _q((0, 0, 1), 40)
    for axis in ((1, 0, 0), (0, 1, 0)):
        # q = Rz(40) * R_axis(5): tilt applied in the body frame
        h = math.radians(5) / 2
        a = np.array(axis, float) * math.sin(h)
        w1, v1 = math.cos(math.radians(40) / 2), np.array([0, 0, math.sin(math.radians(40) / 2)])
        w = w1 * math.cos(h) - v1 @ a
        v = w1 * a + math.cos(h) * v1 + np.cross(v1, a)
        tilted = (w, *v)
        assert rr.tilt_deg(tilted) == pytest.approx(5, abs=1e-6)
        o0, d0 = rr.scan_rays((0, 0, 0), yaw, (0.1, 0.0, 0.2), local)
        o1, d1 = rr.scan_rays((0, 0, 0), tilted, (0.1, 0.0, 0.2), local)
        assert (d1[:, 2] == 0).all()
        assert d1 == pytest.approx(d0) and o1 == pytest.approx(o0)


def test_write_targets_lets_the_idle_robot_sleep_and_wakes_it_to_move(rr):
    """writing zeros every step keeps the robot awake, and an awake robot creeps."""
    calls = []

    class Art:
        def set_dof_velocity_targets(self, t):
            calls.append(t)

    def step(targets, last):
        calls.clear()
        return rr.write_targets(Art(), targets, last, lambda: calls.append("wake"))

    last = step([0.0, 0.0], None)
    assert calls == [[[0.0, 0.0]]]  # the first zero is written
    last = step([0.0, 0.0], last)
    assert calls == []
    last = step([1.0, 0.0], last)
    assert calls == ["wake", [[1.0, 0.0]]]
    last = step([1.0, 0.0], last)
    assert calls == ["wake", [[1.0, 0.0]]]  # an unchanged command is still written
    last = step([-1.0, 1.0], last)
    assert calls == ["wake", [[-1.0, 1.0]]]
    last = step([0.0, 0.0], last)
    assert calls == [[[0.0, 0.0]]] and last == [0.0, 0.0]  # the stop is written once
    step([-0.0, 0.0], last)
    assert calls == []


def test_tune_solver(rr):
    pytest.importorskip("pxr")
    from pxr import Usd

    stage = Usd.Stage.CreateInMemory()
    body = stage.DefinePrim("/World/Robot/base", "Xform")
    rr.tune_solver(body)
    count = body.GetAttribute("physxArticulation:solverPositionIterationCount")
    assert count.Get() == rr.SOLVER_ITERATIONS == 64
    assert "PhysxArticulationAPI" in body.GetMetadata("apiSchemas").GetAddedOrExplicitItems()
    count.Set(128)  # an asset that asks for more keeps it
    rr.tune_solver(body)
    assert count.Get() == 128
