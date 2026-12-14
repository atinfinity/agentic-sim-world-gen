"""The ROS 2 package's test fixture stays in step with the format versions this agentic-sim-world-gen writes. Offline."""

import json
from pathlib import Path

import pytest

from agentic_sim_world_gen.nav import NAV_FORMAT_VERSION
from agentic_sim_world_gen.scene.spec import RESOLVED_FORMAT_VERSION, ResolvedScene

FIXTURE = Path(__file__).parent.parent / "ros2" / "agentic_sim_world_gen_ros" / "test" / "fixtures" / "scene_v1"
NAV_JSONS = ["nav.json", "places.json", "robot.json"]


def test_resolved_format_version_matches():
    data = json.loads((FIXTURE / "scene.resolved.json").read_text())
    assert data["format_version"] == RESOLVED_FORMAT_VERSION


@pytest.mark.parametrize("name", NAV_JSONS)
def test_nav_format_version_matches(name):
    data = json.loads((FIXTURE / "nav" / name).read_text())
    assert data["format_version"] == NAV_FORMAT_VERSION


def test_resolved_scene_loads():
    scene = ResolvedScene.load(FIXTURE / "scene.resolved.json")
    assert scene.format_version == RESOLVED_FORMAT_VERSION


def test_robot_format_version_matches():
    from agentic_sim_world_gen.service.robot import FORMAT_VERSION

    data = json.loads((FIXTURE / "ros" / "robot.json").read_text())
    assert data["format_version"] == FORMAT_VERSION
