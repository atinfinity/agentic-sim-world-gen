"""Purpose checks of check_in_isaac: the probe file (offline), the judge, and the verdict."""

import json

import pytest

from agentic_sim_world_gen import purpose_check, service
from tests.test_nav import fake, make  # noqa: F401
from tests.test_usability import CATALOG, DOOR, rec

SHELF = [{"id": "shelf", "query": "shelf", "layout": {"against_wall": "north"}}]


@pytest.fixture
def mug(monkeypatch):
    monkeypatch.setitem(CATALOG, "mug", [rec("mug", "mug", 0.12, 0.09, 0.1)])


def _probe(d):
    f = d / purpose_check.FILE
    return json.loads(f.read_text()) if f.exists() else None


def test_amr_sweeps_the_nav_paths(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "amr", robot_radius=0.25)
    f, err = service.isaac._purpose_probe(d)
    p = _probe(d)
    assert f is not None and err is None and p["purpose"] == "amr"
    assert (d / "nav" / "goals.json").exists()  # made for the check
    sw = p["sweep"]
    assert sw["radius"] == pytest.approx(0.25 - purpose_check.SWEEP_SLACK) and sw["z"] == list(purpose_check.SWEEP_Z)
    goals = json.loads((d / "nav" / "goals.json").read_text())["goals"]
    assert {s["goal"] for s in sw["segments"]} == {g["id"] for g in goals}
    assert "grasp" not in p and "views" not in p


def test_the_sweep_starts_at_the_floor_of_each_path(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR, levels=[{"id": "all", "rect": [0, 0, 6, 8], "height": 0.3}], width=6.0, depth=8.0)
    service.set_purpose(d, "amr", robot_radius=0.25)
    service.isaac._purpose_probe(d)
    assert {s["floor"] for s in _probe(d)["sweep"]["segments"]} == {0.3}


def test_manipulation_lists_what_sits_on_something(tmp_path, mug):
    objs = [{"id": "desk", "query": "desk", "layout": {"against_wall": "north"}},
            {"id": "cup", "query": "mug", "layout": {"on": "desk"}}]
    d = make(tmp_path, objs, openings=DOOR)
    service.set_purpose(d, "manipulation")
    service.isaac._purpose_probe(d)
    p = _probe(d)
    assert "cup" in p["grasp"] and "desk" not in p["grasp"]  # the desk is no grasp target, but a dock
    assert p["sweep"]["segments"]


def test_sdg_views_aim_at_targets(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "sdg")
    service.isaac._purpose_probe(d)
    p = _probe(d)
    assert p["views"] and all(v["target"] == "shelf" and len(v["points"]) == 5 and len(v["eye"]) == 3
                              for v in p["views"])
    assert "sweep" not in p


def test_no_purpose_no_probe(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    (d / purpose_check.FILE).write_text("{}")  # a stale one goes
    assert service.isaac._purpose_probe(d) == (None, None) and not (d / purpose_check.FILE).exists()


def test_judge():
    rep = {"objects": {"cup": {"rigid_bodies": 1}, "box": {"rigid_bodies": 0}, "can": {"rigid_bodies": 1}},
           "probe": {"sweep": [{"goal": "dock:a", "i": 0, "hit": None}, {"goal": "dock:a", "i": 1, "hit": "table"},
                               {"goal": "room", "i": 0, "hit": None}],
                     "grasp": {"cup": {"mass_kg": 0.3}, "box": {"mass_kg": None}, "can": {"mass_kg": 27.0}},
                     "views": [{"target": "shelf", "seen": True}, {"target": "tv", "seen": False},
                               {"target": "tv", "seen": False}, {"target": "tv", "seen": True}]}}
    j = purpose_check.judge(rep)
    assert j["blocked_paths"] == ["dock:a"] and j["purpose_detail"]["blocked_by"] == {"dock:a": ["table"]}
    assert j["grasp_static"] == ["box"] and j["grasp_mass"] == ["can"]
    assert j["not_seen"] == ["tv"] and j["purpose_detail"]["hidden_frames"] == {"tv": "2/3"}


def test_verdict_counts_the_purpose_problems(tmp_path, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "amr", robot_radius=0.25)
    (d / "scene.usda").write_text("#usda 1.0\n")  # composed (the run is faked)
    seen = {}

    def run(scene, steps, timeout_s, gif, live, orbit, probe):
        seen["probe"] = probe
        rep = {"objects": {"shelf": {"rigid_bodies": 0, "resolved": True, "colliders": 1}},
               "unstable": [], "sunk": [], "no_collider": [],
               "probe": {"sweep": [{"goal": "dock:shelf", "i": 0, "hit": "shelf"}]}}
        (d / "check.json").write_text(json.dumps(rep))
        return {"ok": True, "mode": "headless", "report": rep}

    monkeypatch.setattr(service.isaac, "_check_in_isaac", run)
    r = service.check_in_isaac(d)
    assert seen["probe"] is not None and seen["probe"].name == purpose_check.FILE
    assert r["verdict"] == "needs_fix" and "blocked_paths" in r["next"]
    assert r["report"]["blocked_paths"] == ["dock:shelf"]
    assert r["report"]["purpose_detail"]["blocked_by"] == {"dock:shelf": ["shelf"]}


def test_draft_has_no_probe(tmp_path, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "amr")
    seen = {}

    def run(scene, steps, timeout_s, gif, live, orbit, probe):
        seen["probe"] = probe
        return {"ok": True, "mode": "headless", "report": {"objects": {}}}

    monkeypatch.setattr(service.isaac, "_check_in_isaac", run)
    service.check_in_isaac(d, draft=True)
    assert seen["probe"] is None


def test_goals_for_another_robot_are_remade(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.nav_map(d, robot_radius=0.2)  # by hand, newer than the scene
    service.set_purpose(d, "amr", robot_radius=0.35)
    service.isaac._purpose_probe(d)
    assert json.loads((d / "nav" / "goals.json").read_text())["robot_radius"] == 0.35
    assert _probe(d)["sweep"]["radius"] == pytest.approx(0.35 - purpose_check.SWEEP_SLACK)


def test_no_usd_leaves_nav_alone(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "amr")
    (d / "scene.usda").unlink(missing_ok=True)
    service.check_in_isaac(d)  # fails: no scene.usda
    assert not (d / "nav").exists() and not (d / purpose_check.FILE).exists()


def test_probe_error_is_no_pass():
    j = purpose_check.judge({"probe_error": "AttributeError: x"})
    assert j["probe_failed"] == ["AttributeError: x"]


def test_status_and_page_count_purpose_lists(tmp_path, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "manipulation")

    def run(scene, *a):
        rep = {"objects": {"cup": {"rigid_bodies": 1}}, "unstable": [], "sunk": [], "no_collider": [],
               "probe": {"grasp": {"cup": {"mass_kg": 27.0}}}}
        (d / "check.json").write_text(json.dumps(rep))
        return {"ok": True, "mode": "headless", "report": rep}

    monkeypatch.setattr(service.isaac, "_check_in_isaac", run)
    assert service.check_in_isaac(d)["verdict"] == "needs_fix"
    assert json.loads((d / "check.json").read_text())["grasp_mass"] == ["cup"]
    assert service.isaac._check_view(d)["last_check"]["verdict"] == "needs_fix"


def _fake_run(d, seen, rep):
    def run(scene, steps, timeout_s, gif, live, orbit, probe):
        seen["probe"] = probe
        (d / "check.json").write_text(json.dumps(rep))
        return {"ok": True, "mode": "headless", "report": rep}
    return run


CLEAN = {"objects": {"shelf": {"rigid_bodies": 0, "resolved": True, "colliders": 1}},
         "unstable": [], "sunk": [], "no_collider": []}


def test_probe_asked_but_not_in_the_report_is_no_pass(tmp_path, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "amr", robot_radius=0.25)
    (d / "scene.usda").write_text("#usda 1.0\n")
    seen = {}
    monkeypatch.setattr(service.isaac, "_check_in_isaac", _fake_run(d, seen, dict(CLEAN)))  # e.g. no rigid bodies
    r = service.check_in_isaac(d)
    assert seen["probe"] is not None
    assert r["verdict"] == "needs_fix" and r["report"]["probe_failed"]
    assert json.loads((d / "check.json").read_text())["probe_failed"]


def test_probe_that_cannot_be_prepared_is_no_pass(tmp_path, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "amr", robot_radius=0.25)
    (d / "scene.usda").write_text("#usda 1.0\n")

    def boom(*a, **k):
        raise RuntimeError("no goals")

    monkeypatch.setattr(purpose_check, "write", boom)
    seen = {}
    monkeypatch.setattr(service.isaac, "_check_in_isaac", _fake_run(d, seen, dict(CLEAN)))
    r = service.check_in_isaac(d)
    assert seen["probe"] is None
    assert r["verdict"] == "needs_fix" and "RuntimeError: no goals" in r["report"]["probe_failed"][0]


def test_refresh_keeps_the_last_nav_map_arguments(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.nav_map(d, robot_radius=0.2, robot_height=0.8, min_height=0.1, resolution=0.1, start=(1.0, 1.0))
    service.set_purpose(d, "amr")
    s = service.load(d)
    s.spec.purpose.robot_radius = None  # no radius: the hand-made map's 0.2 is kept, not the default 0.3
    s.save(service._resolved_path(d))
    (d / "nav" / "goals.json").unlink()  # made again: with the same arguments
    service.isaac._purpose_probe(d)
    assert _probe(d)["sweep"]["radius"] == pytest.approx(0.2 - purpose_check.SWEEP_SLACK)
    nav = json.loads((d / "nav" / "nav.json").read_text())
    assert nav["robot"]["radius"] == 0.2 and nav["robot"]["height"] == 0.8 and nav["robot"]["min_height"] == 0.1
    assert nav["resolution"] == 0.1 and nav["from"] == "start" and nav["start_arg"] == [1.0, 1.0]
    assert nav["resolution_arg"] == 0.1


def test_refresh_from_an_older_nav_json(tmp_path):
    d = make(tmp_path, SHELF, openings=DOOR)
    service.nav_map(d, robot_radius=0.2, robot_height=0.8, resolution=0.1, start=(1.0, 1.0))
    f = d / "nav" / "nav.json"
    old = json.loads(f.read_text())
    for k in ("start_arg", "resolution_arg"):  # written before these were kept
        old.pop(k)
    f.write_text(json.dumps(old))
    (d / "nav" / "goals.json").unlink()
    service.set_purpose(d, "amr", robot_radius=0.25)
    service.isaac._purpose_probe(d)
    nav = json.loads(f.read_text())
    assert nav["robot"]["radius"] == 0.25 and nav["robot"]["height"] == 0.8  # still in the robot entry
    assert nav["resolution"] == 0.05 and nav["from"] == "doors"  # the defaults: not the cell size, no start
    assert _probe(d)["sweep"]["segments"]


def test_the_sweep_sees_a_raised_strip_between_the_ends():
    from agentic_sim_world_gen.purpose_check import _sweeps

    goals = {"goals": [{"id": "g", "path": [[0.0, 0.0], [2.0, 0.0], [2.0, 1.0]]}]}
    assert [s["floor"] for s in _sweeps(goals, lambda p: 0.1 if 0.9 < p[0] < 1.1 else 0.0)] == [0.1, 0.0]
    assert [s["floor"] for s in _sweeps(goals, lambda p: 0.3 if p[1] > 0.99 else 0.0)] == [0.0, 0.3]


def test_the_sweeps_look_at_the_floor_of_a_doorway(tmp_path, monkeypatch):
    from agentic_sim_world_gen import nav

    d = make(tmp_path, SHELF, openings=DOOR)
    service.set_purpose(d, "amr", robot_radius=0.25)
    monkeypatch.setattr(nav, "drive_floor", lambda geom, *a: lambda p: 0.7)
    service.isaac._purpose_probe(d)
    assert {s["floor"] for s in _probe(d)["sweep"]["segments"]} == {0.7}
