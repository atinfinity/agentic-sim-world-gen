"""nav_map without a radius uses the purpose's robot_radius, else 0.3."""
import inspect
import json

import pytest

from agentic_sim_world_gen import cli, mcp_server, service
from tests.test_nav import fake, make  # noqa: F401
from tests.test_usability import DOOR

SHELF = [{"id": "shelf", "query": "shelf", "layout": {"against_wall": "north"}}]


def _radii(d):
    nav = json.loads((d / "nav" / "nav.json").read_text())
    goals = json.loads((d / "nav" / "goals.json").read_text())
    return nav["robot"]["radius"] if "robot" in nav else nav["radius"], goals["robot_radius"]


@pytest.mark.parametrize("purpose,explicit,expected", [
    (True, None, 0.45), (True, 0.2, 0.2), (False, None, 0.3), (False, 0.2, 0.2)])
def test_radius_choice(tmp_path, purpose, explicit, expected):
    d = make(tmp_path, SHELF, openings=DOOR)
    if purpose:
        service.set_purpose(d, "amr", robot_radius=0.45)
    r = service.nav_map(d, explicit)
    assert r["ok"] and r["robot_radius"] == pytest.approx(expected)
    assert _radii(d) == (pytest.approx(expected), pytest.approx(expected))


def test_entry_points_default_to_none():
    assert inspect.signature(mcp_server.nav_map).parameters["robot_radius"].default is None
    assert _nav_map_radius_default() is None


def _nav_map_radius_default():
    seen = []

    def fake_nav_map(scene, radius, *a, **k):
        seen.append(radius)
        return {"ok": True, "summary": ""}

    orig = service.nav_map
    service.nav_map = fake_nav_map
    try:
        cli.main(["nav-map", "x"])
    finally:
        service.nav_map = orig
    return seen[0]


def test_cli_nav_map_uses_the_purpose_radius(tmp_path, capsys):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "amr", robot_radius=0.45)
    assert cli.main(["nav-map", str(d)]) in (0, None)
    assert _radii(d) == (pytest.approx(0.45), pytest.approx(0.45))
