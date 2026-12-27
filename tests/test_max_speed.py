"""The robot's maximum speed in the Nav2 parameters. Offline."""

import json

import pytest
import yaml
from test_ros2_pkg import ROBOT, make
from test_urdf_robot import DIFFBOT, USER

from agentic_sim_world_gen import ros2_pkg, service
from agentic_sim_world_gen.urdf_robot import urdf_spec


def limits(robot):
    p = yaml.safe_load(ros2_pkg.nav2_params(robot))
    mppi, sm = p["controller_server"]["ros__parameters"]["FollowPath"], p["velocity_smoother"]["ros__parameters"]
    assert (mppi["wz_max"], sm["max_velocity"][1:], sm["min_velocity"][1:]) == (1.9, [0.0, 2.0], [0.0, -2.0])
    return mppi["vx_max"], mppi["vx_min"], sm["max_velocity"][0], sm["min_velocity"][0]


@pytest.mark.parametrize("change,want", [
    ({}, (0.22, -0.22, 0.22, -0.22)),  # TB3 Burger; robot.json files from before this have no max_speed either
    ({"model": "nova_carter"}, (0.5, -0.35, 0.5, -0.5)),
    ({"model": "my_robot"}, (0.5, -0.35, 0.5, -0.5)),
    ({"model": "my_robot", "max_speed": 0.4}, (0.4, -0.35, 0.4, -0.4)),
    ({"model": "my_robot", "max_speed": 3}, (0.5, -0.35, 0.5, -0.5)),  # never faster than the template
])
def test_nav2_limits(change, want):
    assert ROBOT["model"] == "turtlebot3_burger"
    assert limits({**ROBOT, **change}) == want


def test_template_without_the_limits():
    with pytest.raises(ValueError, match="0 forward speed limits"):
        ros2_pkg._limit_speed("a: 1\n", 0.2)


def test_urdf_max_speed():
    assert urdf_spec(DIFFBOT, {**USER, "max_speed": 1}).row["max_speed"] == 1.0
    assert "max_speed" not in urdf_spec(DIFFBOT, USER).row
    for bad in (0, -1, "fast", True):
        assert any(m.startswith("max_speed (") for m in urdf_spec(DIFFBOT, {**USER, "max_speed": bad}).missing)


def test_warns_about_speed_zones_above_the_maximum(tmp_path):
    d = make(tmp_path)
    f = d / "nav" / "nav.json"
    zones = [{"id": "slow", "speed_limit": 0.2}, {"id": "walk", "speed_limit": 0.3}]
    f.write_text(json.dumps({**json.loads(f.read_text()), "speed": {"zones": zones}}))
    warned = [w for w in service.ros2_package(d)["warnings"] if "speed_limit" in w]
    assert len(warned) == 1 and "0.22 m/s in: walk (0.3)." in warned[0]
    f.write_text(json.dumps({**json.loads(f.read_text()), "speed": {"zones": zones[:1]}}))
    assert not [w for w in service.ros2_package(d)["warnings"] if "speed_limit" in w]


@pytest.mark.parametrize("bad", ["fast", [0.2], 0, -0.2, True, float("nan")])
def test_bad_max_speed_in_robot_json_is_an_error(tmp_path, bad):
    r = service.ros2_package(make(tmp_path, robot={**ROBOT, "max_speed": bad}))
    assert not r["ok"] and "max_speed" in r["error"]
