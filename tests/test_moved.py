"""Copies of a scene in which furniture moved after its map was made, no network."""
import json
import math

import pytest
from test_preview_page import scene  # noqa: F401  (fixture: a 4x3 m study with a desk and a chair)

from agentic_sim_world_gen import cli, moved, nav, service
from agentic_sim_world_gen.robot_place import check_place


@pytest.fixture
def mapped(scene):  # noqa: F811
    """The study with its map and a robot, without the robot's USD."""
    service.nav_map(scene, robot_radius=0.2)
    place = json.loads((scene / "nav" / "places.json").read_text())["places"][0]
    (scene / "ros").mkdir()
    (scene / "ros" / "robot.json").write_text(json.dumps(
        {"pose": {"x": place["x"], "y": place["y"], "yaw_deg": 0.0}, "radius": 0.105}))
    return scene


def moved_copies(d, counts, **kw):
    return service.make_moved_copies(d, counts, compose=False, **{"distance": (0.3, 1.0), **kw})["copies"]


def test_the_map_stays_and_the_furniture_moves(mapped):
    before = service.load(mapped)
    a, b, c = moved_copies(mapped, [2, 0, 1])
    assert [r["moved"] for r in (a, b, c)] == [0, 1, 2] and c["of"] == 2
    assert a["moves"] == [] and c["moves"][:1] == b["moves"]  # more pieces: the same change and some more
    for r in (a, b, c):
        for f in ("nav/map.pgm", "nav/places.json", "ros/robot.json"):
            assert (mapped / f).read_bytes() == (mapped.__class__(r["dir"]) / f).read_bytes()
        s, went = service.load(r["dir"]), {m["id"]: m for m in r["moves"]}
        for o in s.spec.objects:
            old = before.obj(o.id).position
            assert o.position == (tuple(went[o.id]["to"]) if o.id in went else pytest.approx(old))
            if o.id in went:
                assert 0.299 <= math.dist(old, o.position) <= 1.001
        assert not [i for i in service.status(r["dir"])["issues"] if i["kind"] == "overlap"]
        assert json.loads((mapped.__class__(r["dir"]) / "moved.json").read_text())["moves"] == r["moves"]
    assert service.load(mapped).spec == before.spec


def test_the_seed_decides(mapped):
    one = moved_copies(mapped, [2], seed=1)[0]["moves"]
    assert moved_copies(mapped, [2], seed=1)[0]["moves"] == one
    assert moved_copies(mapped, [2], seed=2)[0]["moves"] != one


def test_nothing_comes_near_the_start(mapped):
    f = mapped / "ros" / "robot.json"
    x, y = service.load(mapped).obj("chair").position
    spots = [(round(x + 0.7 * math.cos(a), 3), round(y + 0.7 * math.sin(a), 3)) for a in range(6)]
    spots = [p for p in spots if not check_place(service.load(mapped), 0.2, *p, 0.5)["blocked_by"]]
    assert spots  # free now, and as far from the chair as it moves
    for p in spots:
        f.write_text(json.dumps({"pose": {"x": p[0], "y": p[1], "yaw_deg": 0.0}, "radius": 0.105}))
        for seed in range(6):
            r = moved_copies(mapped, [1], seed=seed, distance=(0.6, 0.8))[0]
            assert not check_place(service.load(r["dir"]), 0.2, *p, 0.5)["blocked_by"], (p, seed)


def test_a_place_under_furniture_and_one_cut_off(mapped):
    s = service.load(mapped)
    x, y = s.obj("desk").position
    robot = nav.Robot(radius=0.105)
    chair = s.obj("chair").position
    free = {"id": "free", "x": 0.4, "y": 1.5}
    start = (0.4, 1.0)
    lost = moved.lost_places(s, [{"id": "on", "x": x, "y": y}, free], robot, start)
    assert lost == {"on": {"blocked_by": lost["on"]["blocked_by"]}} and "desk" in lost["on"]["blocked_by"], chair
    # too wide for the room's free floor: no way to a spot that is free itself
    wide = moved.lost_places(s, [free], nav.Robot(radius=0.105), (x, y + 50))
    assert wide == {"free": {"cut_off": True}}


def test_only_what_moved_loses_a_place(mapped):
    """A long robot fits where a circle out to its corners does not, and a place lost before anything moved is no news."""
    f, start = mapped / "ros" / "robot.json", json.loads((mapped / "ros" / "robot.json").read_text())["pose"]
    long = {"pose": start, "radius": 0.66, "footprint": [[0.14, 0.2], [0.14, -0.2], [-0.6, -0.2], [-0.6, 0.2]]}
    f.write_text(json.dumps(long))
    places = mapped / "nav" / "places.json"
    p = json.loads(places.read_text())
    x, y = service.load(mapped).obj("desk").position
    p["places"].append({**p["places"][0], "id": "on_desk", "x": x, "y": y})
    places.write_text(json.dumps(p))
    assert moved_copies(mapped, [0])[0]["lost_places"] == {}
    s, wide = service.load(mapped), nav.Robot(radius=0.66)
    assert moved.lost_places(s, p["places"][:-1], wide, (start["x"], start["y"]))  # what the corners' circle said


def test_a_place_lost_before_stays_in(mapped):
    """Lost before and still lost, only by other pieces: driven to in every copy, so that the rows compare."""
    robot = json.loads((mapped / "ros" / "robot.json").read_text())
    start, places = (robot["pose"]["x"], robot["pose"]["y"]), mapped / "nav" / "places.json"
    p = json.loads(places.read_text())
    p["places"] = [{"id": f"{i}_{j}", "x": i / 10, "y": j / 10} for i in range(1, 40) for j in range(1, 30)]
    places.write_text(json.dumps(p))

    def lost(d):
        return moved.lost_places(service.load(d), p["places"], nav.Robot(radius=robot["radius"]), start)

    c = moved_copies(mapped, [2], distance=(0.5, 1.5))[0]
    before, after = lost(mapped), lost(c["dir"])
    assert any(after.get(i, v) != v for i, v in before.items())  # the layout has such places
    assert set(c["lost_places"]) == set(after) - set(before) != set()


def test_refusals(mapped):
    with pytest.raises(ValueError, match="only 2 that can"):
        moved_copies(mapped, [3])
    with pytest.raises(ValueError, match="have room to move"):
        moved_copies(mapped, [1], distance=(30, 40))
    with pytest.raises(ValueError, match="distance"):
        moved_copies(mapped, [1], distance=(0, 1))
    service.move_object(mapped, "chair", position=(1.0, 1.0))
    with pytest.raises(ValueError, match="run nav_map again"):
        moved_copies(mapped, [1])


def test_cli(mapped, capsys):
    assert cli.main(["moved-copies", str(mapped), "--pieces", "0,1", "--distance", "0.4", "--no-compose"]) == 0
    out = capsys.readouterr().out
    assert "0 of 2 pieces moved" in out and "0.40 m" in out
