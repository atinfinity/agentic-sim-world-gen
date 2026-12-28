"""nav2_fail_search: the variants, the search and the shrinking, with a made-up Nav2."""

import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest
from agentic_sim_world_gen_ros import bringup_eval, fail_search, outputs, procs
from agentic_sim_world_gen_ros import generate as gen
from agentic_sim_world_gen_ros.nav2_client import LoopbackClient, Nav2Client
from agentic_sim_world_gen_ros.nav2_eval import EvalError

SPEC = {
    "name": "cafe",
    "requirements": [{"text": "4 tables"}],
    "room": {"width": 8, "depth": 6, "openings": [{"kind": "door", "wall": "south", "offset": 4.0, "width": 0.9}]},
    "objects": [
        {"id": "t1", "query": "table", "position": [2.0, 2.0]},
        {"id": "t2", "query": "table", "position": [6.0, 2.0]},
        {"id": "t3", "query": "table", "position": [2.0, 4.0]},
        {"id": "c1", "query": "chair", "position": [2.0, 1.0], "layout": {"facing": "t1"}},
        {"id": "c3", "query": "chair", "position": [2.0, 3.0], "layout": {"facing": "t3"}},
        {"id": "plant", "query": "plant", "position": [7.0, 5.0]},
    ],
}


def ids(spec):
    return [o["id"] for o in spec["objects"]]


def test_drop_takes_what_stands_by_it():
    assert ids(fail_search.drop(SPEC, {"t1"})) == ["t2", "t3", "c3", "plant"]
    assert ids(fail_search.drop(SPEC, {"c1"})) == ["t1", "t2", "t3", "c3", "plant"]
    shelf = {**SPEC, "objects": [{"id": "s"}, {"id": "p", "fill": {"on": "s"}}, {"id": "q", "layout": {"next_to": "p"}}, {"id": "r"}]}
    assert ids(fail_search.drop(shelf, {"s"})) == ["r"]


def test_vary():
    base = fail_search.base_spec(SPEC, 0.105)
    assert "requirements" not in base and base["purpose"]["robot_radius"] == 0.105
    v = fail_search.vary(base, 0.5, None, 0)
    assert (v["room"]["width"], v["room"]["depth"], v["room"]["openings"][0]["offset"]) == (4.0, 3.0, 2.0)
    assert v["room"]["openings"][0]["width"] == 0.9 and v["objects"][1]["position"] == [3.0, 1.0]
    assert SPEC["objects"][1]["position"] == [6.0, 2.0] and base["room"]["width"] == 8
    a, b = (fail_search.vary(base, 1.0, 3, 1) for _ in range(2))
    assert a == b and len(a["objects"]) <= 3


def test_the_specs_own_radius_comes_first():
    s = {**SPEC, "purpose": {"name": "demo", "robot_radius": 0.4, "targets": ["t1"]}}
    assert fail_search.base_spec(s, 0.105)["purpose"] == {"name": "demo", "robot_radius": 0.4}


@pytest.mark.parametrize("room", [{"plan": {}}, {"width": 5, "depth": 5, "levels": [{}]}])
def test_only_a_plain_room(room):
    with pytest.raises(EvalError, match="rectangular room"):
        fail_search.base_spec({**SPEC, "room": room}, 0.105)


SCENE = str(Path(__file__).parent / "fixtures" / "scene_v1")
LOOPBACK = {"sim": "false", "loopback": "true"}


class World:
    """Nav2 misses dock:t3 in the first `bad` runs of a bringup when the room is at most 6 m wide and t3 and its chair
    are there. dock:t2 is missed when all the places are driven to, not alone. Two chairs `overlap` below 7 m."""

    def __init__(self, tmp_path, bad=3):
        self.root, self.bad, self.spec, self.made, self.specs, self.driven = tmp_path / "out", bad, None, [], [], []
        self.overlap, self.catalog = False, "a"

    def generate(self, command, root, spec, name, robot="", replace=False):
        self.spec = json.loads(spec)
        self.made.append((name, ids(self.spec)))
        self.specs.append((name, self.spec))
        if not self.spec["room"]["depth"] >= 3:
            raise gen.StageError("resolve", "too small")
        log = Path(root) / "log"
        clash = self.overlap and {"c1", "c3"} <= set(ids(self.spec))
        log.write_text("x\n  ! [overlap] c1, c3: penetration 0.05 m\n" if clash else "  layout check: OK\n")
        places = [{"id": "door", "kind": "start"}, *({"id": f"dock:{i}"} for i in ids(self.spec) if i[0] == "t")]
        scene = Path(root) / name
        scene.mkdir(exist_ok=True)
        (scene / "scene.resolved.json").write_text(json.dumps({"placements": [
            {"object_id": i, "selected": 0, "candidates": [{"id": f"{self.catalog}:{i}"}]} for i in ids(self.spec)]}))
        return {"scene_dir": str(scene), "package_name": name, "package_path": "p", "places": places, "log_path": str(log)}

    def inputs(self, scene, places):
        return {"name": "pkg"}, places or [f"dock:{i}" for i in ids(self.spec) if i[0] == "t"]

    def run(self, pkg, scene, wanted, isaac_python, what, args=None, *, make_client):
        assert scene == str(self.root / what)
        self.driven.append((isaac_python, args, type(make_client(SCENE)), wanted))
        goals, seen = [], {}
        tight = self.spec["room"]["width"] <= 6 and {"t3", "c3"} <= set(ids(self.spec))
        for i in wanted:
            seen[i] = seen.get(i, 0) + 1
            miss = i == "dock:t3" and tight and seen[i] <= self.bad or i == "dock:t2" and "dock:t1" in wanted
            goals.append({"id": i, "status": "stuck" if miss else "reached", "dist_to_goal_m": 0.1})
        return {"goals": goals, "not_run": []}


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path)
    monkeypatch.setattr(gen, "generate", w.generate)
    monkeypatch.setattr(fail_search, "inputs", w.inputs)
    monkeypatch.setattr(bringup_eval, "run", w.run)
    monkeypatch.setattr(fail_search, "build", lambda *a: None)
    (tmp_path / "cafe.json").write_text(json.dumps(SPEC))
    return w


def search(w, tmp_path, scales="1,0.75", *more):
    return fail_search.main(["search", str(tmp_path / "cafe.json"), "-o", str(w.root), "--scales", scales, *more])


def test_search_shrink_and_test(world, tmp_path, capsys):
    assert search(world, tmp_path) == 0
    text = capsys.readouterr().out
    assert "dock:t2 1/3" in text and "dock:t3 3/3" in text  # a place missed once does not count
    small = json.loads((world.root / "cafe_fail.json").read_text())
    assert ids(small) == ["t3", "c3"]
    # cropped until the door (at 3.0) no longer fits, and until the made-up world no longer builds
    assert small["room"]["width"] == 3.5 and small["auto_fix"] is False and small["room"]["depth"] == 3.0
    info = small["nav2_fail"]
    assert info["place"] == "dock:t3" and info["parameters"]["scale"] == 0.75 and info["parameters"]["objects"] == 2
    assert [g["status"] for g in info["found"]["goals"]] == ["stuck"] * 3
    tried = json.loads((world.root / "cafe_search.json").read_text())
    assert [r["scale"] for r in tried["search"]] == [1.0, 0.75] and tried["shrink"]
    tries = [json.dumps(t) for n, t in world.specs if n == "cafe_try"]
    assert len(tries) == len(set(tries))  # no scene is driven in twice
    assert all(d[:3] == ("", LOOPBACK, LoopbackClient) for d in world.driven)

    again = ["test", str(world.root / "cafe_fail.json"), "-o", str(world.root)]
    assert fail_search.main(again) == 1
    assert "FAIL: Nav2 missed dock:t3 in 3 of 3 runs (loopback)" in capsys.readouterr().out
    world.bad, world.catalog = 1, "b"  # Nav2 got better
    assert fail_search.main([*again, "--isaac-python", "/v/python"]) == 0
    assert "t3: a:t3 -> b:t3" in capsys.readouterr().err
    assert world.driven[-1] == ("/v/python", None, Nav2Client, ["dock:t3"] * 3)


def test_a_failure_that_does_not_repeat(world, tmp_path, capsys):
    assert search(world, tmp_path, "1") == 1
    out = capsys.readouterr().out
    assert "dock:t2 1/3" in out and "no repeated failure" in out and not (world.root / "cafe_fail.json").exists()


def test_an_overlapping_object_is_left_out(world, tmp_path):
    world.overlap = True
    assert search(world, tmp_path, "1") == 1
    assert world.made[0][1] == ids(SPEC) and world.made[1][1] == ["t1", "t2", "t3", "c1", "plant"]


def test_a_variant_that_cannot_be_made_is_skipped(world, tmp_path, capsys):
    assert search(world, tmp_path, "1,0.4") == 1
    out = capsys.readouterr().out
    assert "no scene: resolve: too small" in out and "1 of 2 variants could not be made" in out


@pytest.mark.parametrize("error, text", [
    (gen.StageError("resolve", "cannot run agentic-sim-world-gen: not found"), "cannot run agentic-sim-world-gen"),
    (gen.StageError("input", "another agentic-sim-world-gen still runs"), "another agentic-sim-world-gen"),
    (gen.StageError("resolve", "network down"), "none of the variants: resolve: network down"),
    (KeyError("id"), "KeyError"),
])
def test_what_could_not_run_is_not_a_result(world, tmp_path, monkeypatch, capsys, error, text):
    def broken(*a, **k):
        raise error

    monkeypatch.setattr(gen, "generate", broken)
    assert search(world, tmp_path) == 2
    assert text in capsys.readouterr().err


def test_a_found_scene_survives_a_late_error(world, tmp_path, monkeypatch):
    """What the search found is written, whether shrinking only makes no scene or breaks off."""
    error = gen.StageError("resolve", "network down")

    def make(*a, **k):
        if a[3].endswith("_try"):
            raise error
        return world.generate(*a, **k)

    monkeypatch.setattr(gen, "generate", make)
    assert search(world, tmp_path) == 0
    small = json.loads((world.root / "cafe_fail.json").read_text())
    assert ids(small) == ids(SPEC) and small["nav2_fail"]["found"]["assets"]["t3"] == "a:t3"
    (world.root / "cafe_fail.json").unlink()
    error = gen.StageError("input", "another agentic-sim-world-gen still runs")
    assert search(world, tmp_path) == 2
    assert json.loads((world.root / "cafe_fail.json").read_text()) == small


def test_a_door_that_is_cut_off():
    room = {"width": 3.0, "depth": 2.0, "openings": [{"wall": "south", "offset": 2.6, "width": 0.8}]}
    assert fail_search.cut_opening(room) is None
    flush = {"width": 3.05, "depth": 2.0, "openings": [{"wall": "south", "offset": 2.6, "width": 0.9}]}
    assert fail_search.cut_opening(flush) is None  # 2.6 + 0.45 is a hair over 3.05
    assert "south wall" in fail_search.cut_opening({**room, "width": 2.9})
    assert "west wall" in fail_search.cut_opening({**room, "openings": [{"wall": "west", "offset": 0.3}]})


def test_a_lost_robot_is_no_failure(world, tmp_path, monkeypatch, capsys):
    lost = {"id": "dock:t3", "status": "stuck", "suspect": "localization"}
    assert not fail_search.failed(lost)
    search(world, tmp_path)
    monkeypatch.setattr(bringup_eval, "run", lambda *a, **k: {"goals": [lost] * 3, "not_run": []})
    assert fail_search.main(["test", str(world.root / "cafe_fail.json"), "-o", str(world.root)]) == 2
    assert "localization" in capsys.readouterr().err


def test_only_a_found_scene_is_a_test(world, tmp_path, capsys):
    assert fail_search.main(["test", str(tmp_path / "cafe.json"), "-o", str(world.root)]) == 2
    assert "_fail.json" in capsys.readouterr().err


def test_a_scene_that_it_did_not_make_stays(world, tmp_path, capsys):
    """-o may be a folder with the user's own scenes."""
    mine = world.root / "cafe_s100_fall"
    mine.mkdir(parents=True)
    (mine / "scene.resolved.json").write_text("mine")
    assert search(world, tmp_path) == 2
    assert "did not make it" in capsys.readouterr().err
    assert (mine / "scene.resolved.json").read_text() == "mine" and not world.made


@pytest.mark.parametrize("python, args, sent", [
    ("", LOOPBACK, {"sim": "false", "loopback": "true"}),
    ("/v/python", {"people": "2"}, {"sim": "true", "isaac_python": "/v/python", "people": "2"}),
])
def test_what_the_bringup_gets(tmp_path, monkeypatch, python, args, sent):
    """`ros2 launch` refuses an empty isaac_python:= (malformed launch argument)."""
    got = {}

    def start(scene, package, args):
        got.update(args)
        raise EvalError("enough")

    monkeypatch.setattr(procs, "start", start)
    monkeypatch.setattr(procs, "stop", lambda: None)
    monkeypatch.setattr(outputs, "resolve_scene", lambda s, *a: tmp_path)
    with pytest.raises(EvalError, match="enough"):
        bringup_eval.run({"name": "p", "path": "x"}, "s", ["a"], python, "x", args)
    assert got == {"nav2": "true", "rviz": "false", "scene_dir": str(tmp_path), "seconds": "0", **sent}


def tf(parent, child, x, y, yaw):
    v = SimpleNamespace
    rot = v(x=0.0, y=0.0, z=math.sin(yaw / 2), w=math.cos(yaw / 2))
    return v(transforms=[v(header=v(frame_id=parent), child_frame_id=child, transform=v(translation=v(x=x, y=y), rotation=rot))])


def test_the_loopbacks_pose_comes_from_tf():
    """After an /initialpose only map -> odom moves, and odom -> base does not start over. /odom is silent while it
    stands."""
    c = LoopbackClient(SCENE)
    c._x0, c._y0, c._yaw0 = 1.0, 2.0, math.pi / 2
    c._on_clock(SimpleNamespace(clock=SimpleNamespace(sec=1, nanosec=0)))
    c._on_tf(tf("odom", "base", 0.0, 0.0, 0.0))
    assert c.true_pose() is None and not c.clock_seen()  # it stands nowhere yet
    c._on_tf(tf("map", "odom", 1.0, 2.0, math.pi / 2))
    c._on_tf(tf("odom", "base", 3.0, 0.0, 0.0))
    c._on_tf(tf("base", "wheel", 9.0, 0.0, 0.0))
    assert c.clock_seen() and c.true_pose() == pytest.approx((1.0, 5.0, 90.0)) and c.amcl_pose() == pytest.approx((1.0, 5.0))
    assert c.odom_pose() == pytest.approx((3.0, 0.0, 0.0)) and c.localized_pose() == c.true_pose()[:2]
    c._on_tf(tf("map", "odom", 1.0, -1.0, math.pi / 2))
    assert c.true_pose() == pytest.approx((1.0, 2.0, 90.0)) and c.odom_pose() == pytest.approx((0.0, 0.0, 0.0))
