"""check_place: the floor height under a robot and what it would sit inside (no network, no Isaac Sim)."""

import json
from pathlib import Path

import pytest

from agentic_sim_world_gen import nav, nav_goals, service
from agentic_sim_world_gen.robot_place import CLEARANCE, check_place
from tests.test_nav import fake, make  # noqa: F401
from tests.test_usability import DOOR

R = 0.105  # TurtleBot3 Burger
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_free_floor(tmp_path):
    d = make(tmp_path, [], openings=DOOR)
    r = check_place(service.load(d), R, 2.0, 2.0)
    assert r == {"z": pytest.approx(CLEARANCE), "blocked_by": []}


def test_in_a_wall(tmp_path):
    d = make(tmp_path, [], openings=DOOR)
    s = service.load(d)
    r = check_place(s, R, 4.0, 2.0)  # on the east wall's inner face
    assert r["blocked_by"] and r["blocked_by"][0].startswith("wall:")
    assert check_place(s, R, 3.95, 2.0)["blocked_by"]  # the edge reaches into the wall
    assert check_place(s, R, 3.85, 2.0)["blocked_by"] == []


def test_on_furniture(tmp_path):
    d = make(tmp_path, [{"id": "shelf", "query": "shelf", "position": [2.0, 2.0]}], openings=DOOR)
    r = check_place(service.load(d), R, 2.0, 2.0)
    assert r["blocked_by"] == ["shelf"]


def test_below_a_raised_object(tmp_path):
    """An object whose bottom is above the robot's top (TurtleBot3 Burger: 0.192 m) does not block it."""
    d = make(tmp_path, [{"id": "shelf", "query": "shelf", "position": [2.0, 2.0], "z": 0.5}], openings=DOOR)
    s = service.load(d)
    assert check_place(s, R, 2.0, 2.0, 0.192)["blocked_by"] == []
    assert check_place(s, R, 2.0, 2.0)["blocked_by"] == ["shelf"]  # nav.Robot's default height (1.2 m)
    assert check_place(s, R, 2.0, 2.0, 0.6)["blocked_by"] == ["shelf"]


def test_outside_the_room(tmp_path):
    d = make(tmp_path, [], openings=DOOR)
    assert "outside" in check_place(service.load(d), R, -3.0, 2.0)["blocked_by"]


def test_closed_auto_door(tmp_path):
    door = [{**DOOR[0], "style": "auto_sliding"}]
    d = make(tmp_path, [], openings=door)
    s = service.load(d)
    r = check_place(s, R, 2.0, -0.1)  # in the doorway, just inside the panels on the outside face
    assert r["blocked_by"] == ["door:door"]
    assert check_place(s, R, 2.0, 0.4)["blocked_by"] == []  # inside the room
    # an open doorway (style open) blocks nothing there
    assert check_place(service.load(make(tmp_path / "o", [], openings=DOOR)), R, 2.0, -0.1)["blocked_by"] == []


def test_on_a_raised_floor(tmp_path):
    d = make(tmp_path, [], width=6.0, depth=8.0, openings=DOOR,
             levels=[{"id": "back", "rect": [0, 5, 6, 8], "height": 0.45}])
    s = service.load(d)
    up = check_place(s, R, 3.0, 6.5)
    assert up == {"z": pytest.approx(0.45 + CLEARANCE), "blocked_by": []}
    assert check_place(s, R, 3.0, 3.0)["z"] == pytest.approx(CLEARANCE)
    assert check_place(s, R, 3.0, 5.0)["blocked_by"] == ["level:back"]  # on the step's edge


def test_outdoor_curb(tmp_path):
    room = {"outdoor": True, "areas": [{"id": "road", "kind": "road", "rect": [0, 0, 10, 4]},
                                       {"id": "walk", "kind": "sidewalk", "rect": [0, 4, 10, 7]}]}
    d = make(tmp_path, [], width=10.0, depth=10.0, **room)
    s = service.load(d)
    assert check_place(s, R, 5.0, 2.0) == {"z": pytest.approx(CLEARANCE), "blocked_by": []}
    assert check_place(s, R, 5.0, 5.5) == {"z": pytest.approx(0.15 + CLEARANCE), "blocked_by": []}
    assert check_place(s, R, 5.0, 4.0)["blocked_by"] == ["curb:walk"]


EXAMPLE_NAMES = sorted(p.stem for p in EXAMPLES.glob("*.json"))


def test_examples_found():
    assert len(EXAMPLE_NAMES) >= 22, EXAMPLE_NAMES  # test_example_starts_pass covers every example scene


@pytest.mark.parametrize("name", EXAMPLE_NAMES)
def test_example_starts_pass(tmp_path, name):
    """every default start that nav_map writes for the example scenes is a place a TurtleBot3 may be put."""
    spec = json.loads((EXAMPLES / f"{name}.json").read_text())
    d = tmp_path / name
    r = service.create_scene(spec, d)
    assert r.get("ok", True), (name, r.get("error"))  # not a skip: a failed example would leave its starts unchecked
    s = service.load(d)
    robot = nav.Robot(radius=(s.spec.purpose.robot_radius if s.spec.purpose else None) or 0.3)
    g, _ = nav.build(s, robot)
    rep = nav.reach(g, s, robot)
    starts = nav_goals.poses(g, s, rep, robot)["starts"]
    assert starts, name
    for p in starts:
        assert check_place(s, R, p["x"], p["y"])["blocked_by"] == [], (name, p)


def test_another_robot_in_a_wall(tmp_path):
    """checked like the first one, and nothing is written."""
    d = make(tmp_path, [], openings=DOOR)
    (d / "scene.usda").write_text("#usda 1.0\n")
    r = service.add_robot(d, pose=(2.0, 2.0, 0.0), others=[(0.0, 2.0, 0.0)])
    assert not r["ok"] and r["error"].startswith("robot2") and r["blocked_by"], r
