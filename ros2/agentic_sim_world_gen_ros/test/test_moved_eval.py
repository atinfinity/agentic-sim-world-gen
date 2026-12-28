"""nav2_moved_eval: the old map against moved furniture."""

import json
import shutil

import pytest
from agentic_sim_world_gen_ros import moved_eval, procs
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from test_nav2_eval import ALL, FIXTURE, PKG_MAP
from test_people_eval import Client


@pytest.fixture
def bringups(tmp_path, monkeypatch):
    s1 = tmp_path / "s1"
    shutil.copytree(FIXTURE, s1)
    for n, lost in ((0, {}), (2, {"room": {"blocked_by": ["chair"]}}), (4, {i: {"cut_off": True} for i in ALL})):
        d = s1 / "moved" / f"{n:02d}"
        shutil.copytree(FIXTURE, d)
        (d / "scene.usda").write_text("#usda 1.0")
        (d / "moved.json").write_text(json.dumps({
            "moved": n, "of": 5, "seed": 3, "distance": [0.5, 1.5], "lost_places": lost,
            "moves": [{"id": f"o{i}", "distance_m": 0.5 + i} for i in range(n)]}))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    (tmp_path / "pkg" / "maps").mkdir(parents=True)
    shutil.copy(PKG_MAP, tmp_path / "pkg" / "maps")
    monkeypatch.setattr(moved_eval.outputs, "ros2_package",
                        lambda scene: {"scene": str(s1), "name": "s1", "path": str(tmp_path / "pkg")})
    log = []
    monkeypatch.setattr(procs, "status", lambda: {"state": "running" if log and log[-1] != "stop" else "none",
                                                   "log": str(tmp_path / "log"), "log_tail": "tail"})
    monkeypatch.setattr(procs, "start", lambda scene, name, args: log.append((name, args["scene_dir"])))
    monkeypatch.setattr(procs, "stop", lambda: log.append("stop"))
    return log


def compare(script=None, **kw):
    now = [0.0]
    return moved_eval.compare("s1", "/v/bin/python", clock=lambda: now[0],
                              sleep=lambda s: now.__setitem__(0, now[0] + s),
                              make_client=lambda scene: Client(0, script), **{"places": ALL, **kw})


def test_a_row_per_copy_with_the_scenes_own_package(bringups, tmp_path):
    r = compare(repeat=2)
    moved = tmp_path / "s1" / "moved"
    # the last copy has nowhere to go: it is not started
    assert bringups == [("s1", str(moved / "00")), "stop", ("s1", str(moved / "02")), "stop"]
    a, b, c = r["rows"]
    assert (a["reached"], a["tried"], a["lost"]) == (6, 6, {}) and a["mean_distance_m"] is None
    assert (b["reached"], b["tried"], b["mean_distance_m"]) == (4, 4, 1.0)  # a blocked place is no failure
    assert b["lost"] == {"room": {"blocked_by": ["chair"]}}
    assert (c["tried"], c["rate"], c["loc_error_mean_m"], len(c["lost"])) == (0, None, None, 3)
    assert a["loc_error_mean_m"] == a["loc_error_max_m"] == 0.05
    assert json.loads(open(r["moved_json"]).read())["rows"] == r["rows"]
    lines = moved_eval.table(r["rows"]).splitlines()
    assert len(lines) == 4 and "4/4" in lines[2] and len({len(ln) for ln in lines}) == 1


def test_a_failure_stays_a_failure(bringups):
    stuck = {(1.755, 1.205): {"go": {"status": "aborted", "error_code": 105, "error_msg": "x"}}}
    a, b = compare(stuck, pieces=[0, 2])["rows"]
    assert (a["reached"], a["tried"]) == (2, 3) and (b["reached"], b["tried"]) == (2, 2)


def test_copies_that_are_missing_or_of_another_map(bringups, tmp_path):
    with pytest.raises(EvalError, match="no copy with 3 moved"):
        compare(pieces=[0, 3])
    (tmp_path / "s1" / "moved" / "02" / "nav" / "map.pgm").write_bytes(b"other")
    with pytest.raises(EvalError, match="run agentic-sim-world-gen moved-copies again"):
        compare()
    assert bringups == []


@pytest.mark.parametrize("name, data, match", [("scene.usda", None, "no scene.usda"),
                                               ("ros/robot.json", b'{"radius": 0.3}', "another robot"),
                                               ("ros/robot.json", None, "no ros/robot.json")])
def test_copies_that_would_not_measure_the_scene(bringups, tmp_path, name, data, match):
    f = tmp_path / "s1" / "moved" / "02" / name
    f.write_bytes(data) if data else f.unlink()
    with pytest.raises(EvalError, match=match):
        compare()
    assert bringups == []


def test_the_command(bringups, monkeypatch, capsys):
    real = compare(pieces=[0, 2])
    monkeypatch.setattr(moved_eval, "compare", lambda *a: real)
    assert moved_eval.main(["s1", "--isaac-python", "p"]) == 0
    assert "2 moved: room left out, chair on it" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        moved_eval.main(["s1", "--isaac-python", "p", "--pieces=a"])
