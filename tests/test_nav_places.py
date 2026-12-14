"""nav/places.json, nav/robot.json and format_version on the nav/ files."""
import json
import re

from agentic_sim_world_gen import nav, nav_goals, service
from tests.test_nav import make
from tests.test_usability import DOOR

SHELF = [{"id": "shelf", "query": "shelf", "layout": {"against_wall": "north"}}]
NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def _ps(starts, goals):
    return {"frame": "map", "robot_radius": 0.3, "starts": starts, "goals": goals}


def _pose(i, **kw):
    return {"id": i, "x": 1.0, "y": 2.0, "yaw_deg": 90.0, **kw}


def test_places_names():
    ps = _ps([_pose("door"), _pose("Door")],
             [_pose("zone:Kitchen", kind="zone", of="Kitchen", name="Kitchen", path=[[0, 0]]),
              _pose("zone:台所", kind="zone", of="台所", name="台所"),
              _pose("room", kind="zone", of="room", name="room"),
              _pose("dock:shelf", kind="object", of="shelf", query="a shelf"),
              _pose("dock:far", kind="object", of="far", query="far", path=None)])
    pl = nav_goals.places(ps)
    names = [p["name"] for p in pl]
    assert len(set(names)) == len(names) and all(NAME.match(n) for n in names)
    assert names[:2] == ["start_door", "start_door_2"] and "dock_shelf" in names and "zone_kitchen" in names
    assert not any(p["id"] == "dock:far" for p in pl)  # unreachable
    by_id = {p["id"]: p for p in pl}
    assert by_id["zone:Kitchen"]["label"] == "Kitchen" and by_id["dock:shelf"]["label"] == "a shelf"
    assert nav_goals.places(_ps([], [])) == []


def test_empty_slug_falls_back():
    pl = nav_goals.places(_ps([], [_pose("台所", kind="zone"), _pose("日本", kind="zone")]))
    assert [p["name"] for p in pl] == ["place_1", "place_2"]


def test_files_after_nav_map(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    r = service.nav_map(d, robot_radius=0.25)
    out = d / "nav"
    assert "places" in r["files"] and "robot" in r["files"]
    for f in ("nav.json", "goals.json", "places.json", "robot.json"):
        assert json.loads((out / f).read_text())["format_version"] == nav.NAV_FORMAT_VERSION == 1, f
    assert "format_version" in (out / "nav2" / "goals.yaml").read_text()
    assert "format_version" not in (out / "map.yaml").read_text()
    rob = json.loads((out / "robot.json").read_text())
    assert rob == {"format_version": 1, "shape": "circle", "radius": 0.25, "height": 1.2, "min_height": 0.05,
                   "step": 0.02}
    pl = json.loads((out / "places.json").read_text())
    goals = json.loads((out / "goals.json").read_text())
    ref = {p["id"]: p for p in goals["starts"] + goals["goals"]}
    names = [p["name"] for p in pl["places"]]
    assert pl["frame"] == "map" and pl["places"] and len(set(names)) == len(names)
    for p in pl["places"]:
        assert NAME.match(p["name"]) and p["kind"] in ("start", "zone", "object")
        assert all(p[k] == ref[p["id"]][k] for k in ("x", "y", "yaw_deg"))


def test_no_start_still_writes_places_and_robot(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.nav_map(d, robot_radius=0.25, start=(-5.0, -5.0))
    out = d / "nav"
    assert not (out / "nav2").exists()
    assert json.loads((out / "places.json").read_text())["places"] == []
    assert json.loads((out / "robot.json").read_text())["radius"] == 0.25


def test_poses_has_no_version(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    r = service.nav_map(d, robot_radius=0.25)
    assert "format_version" not in r["goals"]
