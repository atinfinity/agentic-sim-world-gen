"""Start / goal poses, paths and the Nav2 template from nav_map (offline)."""

import ast
import json
import math

import pytest

from agentic_sim_world_gen import service
from tests.test_nav import fake, make  # noqa: F401
from tests.test_usability import DOOR

SHELF = [{"id": "shelf", "query": "shelf", "layout": {"against_wall": "north"}}]


def test_start_faces_into_the_room_and_a_dock_faces_the_shelf(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)  # 4 x 4 m, door on the south wall, shelf on the north wall
    r = service.nav_map(d, robot_radius=0.25)
    g = r["goals"]
    (st,) = g["starts"]
    assert st["id"] == "door" and st["yaw_deg"] == pytest.approx(90.0, abs=20)  # north, into the room
    (dock,) = [x for x in g["goals"] if x["kind"] == "object"]
    assert dock["of"] == "shelf" and dock["yaw_deg"] == pytest.approx(90.0, abs=1)  # facing the shelf (north)
    shelf = service.load(d).obj("shelf")
    gap = shelf.position[1] - 0.25 - dock["y"]  # shelf front (0.5 deep) to the robot's center
    assert gap == pytest.approx(0.25 + 0.10, abs=0.06)
    assert dock["path_m"] >= math.dist((st["x"], st["y"]), (dock["x"], dock["y"])) - 0.1  # cell centres
    assert [x for x in g["goals"] if x["kind"] == "zone"] and "no_dock" not in g


def test_files(tmp_path):
    yaml = pytest.importorskip("yaml")
    d = make(tmp_path, SHELF, openings=DOOR)
    r = service.nav_map(d)
    out = d / "nav"
    js = json.loads((out / "goals.json").read_text())
    assert js["frame"] == "map" and js["starts"] and all(len(x["path"]) >= 2 for x in js["goals"])
    gy = yaml.safe_load((out / "nav2" / "goals.yaml").read_text())
    assert gy["starts"][0]["id"] == "door" and {x["id"] for x in gy["goals"]} == {x["id"] for x in js["goals"]}
    launch = (out / "nav2" / "launch.py").read_text()
    ast.parse(launch)
    ast.parse((out / "nav2" / "run_goals.py").read_text())
    assert 'MAP = os.path.join(HERE, "..", "map.yaml")' in launch and "ROBOT_RADIUS = 0.3" in launch
    assert r["files"]["goals_png"].endswith("goals.png") and (out / "goals.png").exists()


def test_no_room_in_front_is_reported(tmp_path):
    """A shelf facing a wall 0.3 m away: the robot cannot stand in front of it."""
    objs = [{"id": "shelf", "query": "shelf", "position": [2.0, 3.45], "yaw_deg": 180.0}]  # front to the north wall
    d = make(tmp_path, objs, openings=DOOR)
    g = service.nav_map(d, robot_radius=0.25)["goals"]
    assert [x["id"] for x in g["no_dock"]] == ["shelf"]
    assert not [x for x in g["goals"] if x["kind"] == "object"]


def test_no_start_no_template(tmp_path):
    """Without a spot to start from there is nothing to drive: no nav2/ files, the report says so."""
    d = make(tmp_path, [], openings=DOOR)
    r = service.nav_map(d, robot_radius=0.25, start=(-5.0, -5.0))
    assert r["goals"]["starts"] == [] and not (d / "nav" / "nav2").exists()


TWO_DOORS = [*DOOR, {"id": "door2", "kind": "door", "wall": "north", "offset": 2.0, "width": 0.9, "height": 2.0}]


def test_paths_start_from_the_nearest_door(tmp_path):
    """A 3.9 m shelf splits the 4 m room in two: the north side is driven to from the north door."""
    yaml = pytest.importorskip("yaml")
    objs = [{"id": "wall_shelf", "query": "wide shelf", "position": [2.0, 2.0], "yaw_deg": 0.0},
            {"id": "north", "query": "shelf", "position": [1.0, 3.75], "yaw_deg": 0.0}]  # faces south
    d = make(tmp_path, objs, openings=TWO_DOORS)
    service.nav_map(d, robot_radius=0.25)
    g = json.loads((d / "nav" / "goals.json").read_text())
    assert {s["id"] for s in g["starts"]} == {"door", "door2"}
    assert all(x["path"] for x in g["goals"]) and {x["from"] for x in g["goals"]} >= {"door2"}
    for x in g["goals"]:
        assert (x["y"] > 2.0) == (x["from"] == "door2")
    gy = yaml.safe_load((d / "nav" / "nav2" / "goals.yaml").read_text())
    assert len(gy["goals"]) == len(g["goals"])


def test_without_a_start_old_files_go(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.nav_map(d, robot_radius=0.25)
    assert (d / "nav" / "nav2" / "launch.py").exists() and (d / "nav" / "goals.png").exists()
    service.nav_map(d, robot_radius=0.25, start=(-5.0, -5.0))
    assert not (d / "nav" / "nav2").exists() and not (d / "nav" / "goals.png").exists()
    assert json.loads((d / "nav" / "goals.json").read_text())["starts"] == []


def test_no_goal_reachable_writes_an_empty_list(tmp_path):
    from agentic_sim_world_gen import nav_goals

    yaml = pytest.importorskip("yaml")
    ps = {"robot_radius": 0.3, "starts": [{"id": "door", "x": 1.0, "y": 1.0, "yaw_deg": 0.0}],
          "goals": [{"id": "zone:a", "x": 3.0, "y": 3.0, "yaw_deg": 0.0, "kind": "zone", "path": None}]}
    nav_goals.write_nav2(ps, tmp_path)
    assert yaml.safe_load((tmp_path / "nav2" / "goals.yaml").read_text())["goals"] == []
