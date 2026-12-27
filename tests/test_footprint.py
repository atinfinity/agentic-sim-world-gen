"""A robot's polygon footprint: checks, placement with a heading, URDF spec, Nav2 parameters. Offline."""

import math

import pytest
import yaml
from test_ros2_pkg import ROBOT, make
from test_urdf_robot import DIFFBOT, USER

from agentic_sim_world_gen import footprint, ros2_pkg
from agentic_sim_world_gen.robot_place import check_place
from agentic_sim_world_gen.urdf_robot import urdf_spec
from agentic_sim_world_gen.usd.robot import ROBOTS

NC = ROBOTS["nova_carter"]["footprint"]


def test_builtin_footprints_are_valid():
    assert footprint.problem(NC, ROBOTS["nova_carter"]["radius"]) is None
    assert footprint.half_width(ROBOTS["nova_carter"]) == 0.25
    assert "footprint" not in ROBOTS["turtlebot3_burger"] and footprint.half_width(ROBOTS["turtlebot3_burger"]) == 0.105


@pytest.mark.parametrize("points,why", [
    ([[0, 0], [1, 1]], "3 or more"), ("x", "3 or more"), ([[1, 1], [1, -1], [-1, "a"]], "3 or more"),
    ([[1, 1], [1, -1], [-1, math.nan]], "3 or more"), ([[1, 1], [2, 1], [2, 2]], "origin"),
    ([[0.1, 0.1], [-0.1, -0.1], [0.1, -0.1], [-0.1, 0.15]], "crosses itself"),
    ([[0, 0.1], [0.1, 0.1], [0.1, -0.1], [0, -0.1]], "origin"),  # base_link on the rear edge, and on the front one
    ([[0, 0.1], [-0.1, 0.1], [-0.1, -0.1], [0, -0.1]], "origin"),
    ([[0.3, 0.1], [0.3, -0.1], [-0.1, 0]], "radius")])
def test_bad_footprints(points, why):
    assert why in footprint.problem(points, 0.2)
    s = urdf_spec(DIFFBOT, {**USER, "footprint": points})
    assert not s.ok and any(m.startswith("footprint (") and why in m for m in s.missing)


def test_urdf_footprint_goes_into_the_row():
    fp = [[0.1, 0.1], [0.1, -0.1], [-0.1, -0.1], [-0.1, 0.1]]
    assert urdf_spec(DIFFBOT, {**USER, "footprint": fp}).row["footprint"] == fp
    assert "footprint" not in urdf_spec(DIFFBOT, USER).row


def test_geometry():
    sq = [(1.0, 1.0), (1.0, -1.0), (-1.0, -1.0), (-1.0, 1.0)]
    assert footprint.inside((0.9, 0.9), sq) and not footprint.inside((1.1, 0.0), sq)
    assert footprint.poly_seg_dist(sq, (-3.0, 0.0), (3.0, 0.0)) == 0.0  # crosses it, both ends outside
    assert footprint.poly_seg_dist(sq, (0.0, 0.0), (0.1, 0.0)) == 0.0  # inside it
    assert footprint.poly_seg_dist(sq, (2.0, -5.0), (2.0, 5.0)) == pytest.approx(1.0)
    turned = footprint.placed([[1.0, 0.0]], 2.0, 3.0, 90.0)
    assert turned[0] == pytest.approx((2.0, 4.0))


def test_place_depends_on_the_heading(tmp_path):
    from test_robot_place import make as room

    from agentic_sim_world_gen import service

    s = service.load(room(tmp_path, []))  # the east wall's inner face is at x = 4
    assert check_place(s, 0.66, 3.6, 2.0)["blocked_by"]  # the circle reaches it
    facing = check_place(s, 0.66, 3.6, 2.0, footprint=NC, yaw_deg=0.0)
    assert facing["blocked_by"] == []  # 0.14 m ahead of base_link
    assert check_place(s, 0.66, 3.6, 2.0, footprint=NC, yaw_deg=180.0)["blocked_by"]  # the back, 0.607 m, is in it


def test_place_at_a_closed_door(tmp_path):
    from test_robot_place import DOOR
    from test_robot_place import make as room

    from agentic_sim_world_gen import service

    s = service.load(room(tmp_path, [], openings=[{**o, "style": "auto_sliding"} for o in DOOR]))
    away = check_place(s, 0.66, 2.0, 0.3, footprint=NC, yaw_deg=270.0)["blocked_by"]
    back = check_place(s, 0.66, 2.0, 0.3, footprint=NC, yaw_deg=90.0)["blocked_by"]
    assert away == [] and any(b.startswith("door:") for b in back)


def test_nav2_params():
    p = yaml.safe_load(ros2_pkg.nav2_params({**ROBOT, "model": "nova_carter", "radius": 0.66, "footprint": NC}))
    for c in ("local_costmap", "global_costmap"):
        prm = p[c][c]["ros__parameters"]
        assert "robot_radius" not in prm and yaml.safe_load(prm["footprint"]) == NC  # Nav2 reads it from a string
        assert prm["inflation_layer"]["inflation_radius"] >= 0.66  # MPPI's footprint check needs the outer radius
    assert p["controller_server"]["ros__parameters"]["FollowPath"]["CostCritic"]["consider_footprint"] is True
    circle = yaml.safe_load(ros2_pkg.nav2_params(ROBOT))  # no footprint (TB3, an older robot.json): as before
    assert circle["controller_server"]["ros__parameters"]["FollowPath"]["CostCritic"]["consider_footprint"] is False
    assert "footprint" not in circle["local_costmap"]["local_costmap"]["ros__parameters"]


def test_map_warning_uses_the_half_width(tmp_path):
    from agentic_sim_world_gen import service

    robot = {**ROBOT, "model": "nova_carter", "radius": 0.66}  # nav/ there was made for 0.2 m
    fp = [[0.1, 0.15], [0.1, -0.15], [-0.6, -0.15], [-0.6, 0.15]]
    r = service.ros2_package(make(tmp_path / "poly", robot={**robot, "footprint": fp}))
    assert r["ok"] and not any("nav/ was made for" in w for w in r["warnings"])
    r = service.ros2_package(make(tmp_path / "circle", robot=robot))
    assert any("radius 0.66 m, larger than the 0.2 m" in w for w in r["warnings"])
