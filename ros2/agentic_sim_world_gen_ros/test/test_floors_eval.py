"""nav2_floors_eval: trips between the floors of a building."""

import itertools
import json
import subprocess
import sys
import time

import pytest
from agentic_sim_world_gen_ros import floors_eval, procs
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from test_people_eval import Client

AT = {"F1": (2.0, 0.0), "F2": (3.0, 0.0), "F3": (4.0, 0.0)}
BUILDING = {
    "start": "F1",
    "floors": {f: {"map": f"maps/{f}/map.yaml", "landings": {"lift": {"x": 6.0, "y": 2.0, "yaw_deg": 0.0}},
                   "places": {"start_lift": {"x": 0.0, "y": 0.0, "yaw_deg": 0.0}, "room": {"x": 9.0, "y": 9.0, "yaw_deg": 0.0},
                              "dock_desk": {"x": x, "y": y, "yaw_deg": 0.0}}} for f, (x, y) in AT.items()},
    "elevators": [{"id": "lift", "floors": ["F1", "F2", "F3"], "car": {"x": 7.5, "y": 2.0, "yaw_deg": 180.0}}]}


class Robot(Client):
    def __init__(self):
        super().__init__(0)
        self.floor, self.did, self.map_ok, self.nav2, self.runs = "F1", [], True, True, True

    def plan(self, goal):
        return {"ok": False, "error_code": 208 if self.nav2 else None, "error_msg": "no path" if self.nav2 else "not available"}

    def cancel_all(self):
        self.did.append("cancel_all")
        return True

    def stop(self):
        self.did.append("stop")
        return True

    def load_map(self, path):
        self.did.append(path)
        return self.map_ok

    def request_reset(self):
        self.did.append("reset")
        self.floor = "F1"
        return super().request_reset()

    def send_initial_pose(self):
        self.did.append("initial pose")


@pytest.fixture
def scene(tmp_path, monkeypatch):
    d, pkg = tmp_path / "bld", tmp_path / "bld" / "ros2_pkg" / "bld"
    pkg.mkdir(parents=True)
    (pkg / "agentic_sim_world_gen.json").write_text(json.dumps({"name": "bld"}))
    (pkg / "building.json").write_text(json.dumps(BUILDING))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    log = []
    monkeypatch.setattr(procs, "status", lambda: {"state": "running" if log and log[-1] != "stop" else "none",
                                                   "log": str(tmp_path / "log"), "log_tail": "tail"})
    monkeypatch.setattr(procs, "start", lambda scene, name, args: log.append(args))
    monkeypatch.setattr(procs, "stop", lambda: log.append("stop"))
    return d, log


def evaluate(goals=None, repeat=1, fails=None, end=None, robot=None):
    """fails: {number of the trip: the stage it fails in}; end: where a trip that arrived leaves the robot."""
    now, c, n = [0.0], robot or Robot(), []

    def run(package, floor, place, watch):
        watch()
        n.append((c.floor, floor))
        stages, was = [{"stage": s, "floor": floor, "start_s": 0.0, "time_s": 2.0} for s in floors_eval.STAGES], c.floor
        if (bad := (fails or {}).get(len(n))) is not None:
            if bad == "start":
                return {"status": "failed", "error": "why", "from": None, "stages": []}
            if bad == "nav2":
                c.nav2, bad = False, "ride"
            if bad == "hang":
                c.runs, bad = False, "ride"
            if bad == "crash":
                procs.stop()
                return {"status": "failed", "error": "no door", "from": was, "stages": stages}
            return {"status": "failed", "error": "why", "from": was, "stages": stages[:floors_eval.STAGES.index(bad) + 1]}
        c.floor, c._true = floor, (*(end or AT[floor]), 0.0)
        return {"status": "arrived", "error": None, "from": was, "stages": stages}

    def sleep(s):
        now[0] += s
        c.t += s * c.runs

    r = floors_eval.evaluate_floors("bld", "/v/bin/python", goals, repeat, make_client=lambda _s: c, run=run, clock=lambda: now[0],
                                    sleep=sleep)
    return r, c, n


@pytest.mark.parametrize("floors", [["A", "B"], ["A", "B", "C"], ["A", "B", "C", "D"]])
def test_every_pair_once_and_back(floors):
    for start in floors:
        way = [start, *floors_eval.all_pairs(floors, start)]
        assert sorted(itertools.pairwise(way)) == sorted((a, b) for a in floors for b in floors if a != b)
        assert way[-1] == start


def test_all_pairs_of_floors_twice(scene):
    r, c, n = evaluate(repeat=2)
    assert len(n) == 12 and all(n.count((a, b)) == 2 for a in AT for b in AT if a != b)
    assert {t["place"] for t in r["trips"]} == {"dock_desk"} and {t["status"] for t in r["trips"]} == {"reached"}
    assert r["trips"][0]["elapsed_s"] == 14.0 and r["trips"][0]["dist_to_goal_m"] == 0.0 and r["trips"][0]["loc_error_max_m"] == 0.05
    assert not c.did and r["missed"] == [] and scene[1][-1] == "stop" and scene[1][0]["isaac_python"] == "/v/bin/python"
    assert json.loads(open(r["floors_json"]).read())["trips"] == r["trips"]
    assert floors_eval.table(r["trips"]).splitlines()[0].split()[-7:] == list(floors_eval.STAGES)
    lines = floors_eval.pairs(r["trips"]).splitlines()
    assert len(lines) == 7 and all(ln.split()[2:] == ["2/2", "14"] for ln in lines[1:])


def test_a_failed_trip_names_its_stage_and_the_next_one_starts_at_the_start(scene):
    r, c, n = evaluate("F2:room,F3:dock_desk,F1:dock_desk", fails={1: "ride"})
    assert [t["status"] for t in r["trips"]] == ["failed", "reached", "reached"]
    assert (r["trips"][0]["stage"], r["trips"][0]["error"]) == ("ride", "why")
    assert n == [("F1", "F2"), ("F1", "F3"), ("F3", "F1")] and "next" not in r
    assert c.did[:2] == ["cancel_all", "stop"] and c.did[2].endswith("ros2_pkg/bld/maps/F1/map.yaml")
    assert c.did[3:] == ["reset", "initial pose"] and r["missed"] == ["F2 -> F3"]
    row = floors_eval.table(r["trips"]).splitlines()[1].split()
    assert row[:6] == ["1", "F1", "F2:room", "failed", "ride", "8"] and row[-3:] == ["-", "-", "-"]
    assert floors_eval.pairs(r["trips"]).splitlines()[1].split() == ["F1", "F2", "0/1", "-"]


def test_nav2_says_it_arrived_but_it_is_elsewhere(scene):
    r, c, n = evaluate("F2:dock_desk,F1:dock_desk", end=(3.5, 0.0))
    t = r["trips"][0]
    assert (t["status"], t["stage"], t["dist_to_goal_m"]) == ("off_goal", "to_goal", 0.5)
    assert c.did.count("reset") == 1 and n[1] == ("F1", "F1") and r["missed"] == ["F2 -> F1"]


def test_the_time_limit_is_sim_time_and_a_clock_that_stops_is_an_error(scene):
    c, wall, seen = Robot(), [0.0], []
    scene[1].append("up")

    def killed(package, floor, place, watch):
        while not watch():
            wall[0] += 100.0  # a slow simulator
            c.t += 10.0
        seen.append(c.t)
        return {"status": "failed", "error": "late", "from": "F1", "stages": [
            {"stage": "ride", "floor": "F2", "start_s": 5.0, "time_s": None}]}

    row = floors_eval.trip(c, "bld", BUILDING, "F2", "room", killed, lambda: wall[0])
    assert seen == [900.0] and row["stages"][0]["time_s"] == row["elapsed_s"] == 895.0

    def hangs(package, floor, place, watch):
        while not watch():
            wall[0] += 10.0

    with pytest.raises(EvalError, match="stood still"):
        floors_eval.trip(c, "bld", BUILDING, "F2", "room", hangs, lambda: wall[0])


def test_a_crash_is_an_error(scene):
    with pytest.raises(EvalError, match="ended during the drives"):
        evaluate(fails={2: "crash"})
    assert len(json.loads((scene[0] / "nav2_eval" / "floors.json").read_text())["trips"]) == 1


@pytest.mark.parametrize("bad,why", [("nav2", "Nav2 does not answer"), ("hang", "stood still")])
@pytest.mark.parametrize("trip", [1, 2])  # the last trip has no way back to the start that would show it
def test_nav2_or_the_simulator_gone_while_the_launch_goes_on(scene, bad, why, trip):
    with pytest.raises(EvalError, match=why):
        evaluate("F2:room,F3:room", fails={trip: bad})
    assert len(json.loads((scene[0] / "nav2_eval" / "floors.json").read_text())["trips"]) == trip - 1


def test_a_trip_that_never_began(scene):
    r, _, _ = evaluate("F2:dock_desk,F3:room", fails={2: "start"})
    assert (r["trips"][1]["from"], r["trips"][1]["stage"]) == ("F2", "start") and r["missed"] == []


@pytest.mark.parametrize("fails,map_ok,code", [({}, True, 0), ({1: "ride"}, True, 0), ({1: "ride"}, False, 1), ({1: "nav2"}, True, 1)])
def test_exit_code(scene, monkeypatch, capsys, fails, map_ok, code):
    c = Robot()
    c.map_ok = map_ok
    real = floors_eval.evaluate_floors

    def fake(_scene, _python, goals, repeat):
        monkeypatch.setattr(floors_eval, "evaluate_floors", real)  # evaluate() calls it
        return evaluate(goals, repeat, fails, robot=c)[0]

    monkeypatch.setattr(floors_eval, "evaluate_floors", fake)
    monkeypatch.setattr(floors_eval.bringup_eval, "stop_on_signals", lambda: None)
    assert floors_eval.main(["bld", "--isaac-python", "p", "--goals", "F2:dock_desk,F3:dock_desk"]) == code
    out = capsys.readouterr()
    assert ("not run: F3:dock_desk" in out.out) == (not map_ok) and ("Nav2 does not answer" in out.err) == (fails == {1: "nav2"})


def test_no_way_back(scene):
    c = Robot()
    c.map_ok = False
    r, _, n = evaluate("F2:room,F3:room", fails={1: "get_in"}, robot=c)
    assert len(n) == 1 and r["not_run"] == ["F3:room"] and r["missed"] == [] and "map" in r["next"]


@pytest.mark.parametrize("goals,why", [("F9:room", "no floor"), ("F2:nope", "no place"), ("F2", "no place")])
def test_bad_goals(scene, goals, why):
    with pytest.raises(EvalError, match=why):
        evaluate(goals)
    assert not scene[1]


def test_not_a_building(scene):
    (scene[0] / "ros2_pkg" / "bld" / "building.json").unlink()
    with pytest.raises(EvalError, match="agentic-sim-world-gen building"):
        evaluate()


SCRIPT = """
import json, sys, time
out = sys.argv[sys.argv.index("--json") + 1]
d = {"status": "running", "error": None, "from": "F1", "stages": [{"stage": "ride", "floor": sys.argv[1], "time_s": None}]}
json.dump(d, open(out, "w"))
"""


def test_the_program_is_run_stopped_and_read(tmp_path):
    p = tmp_path / "s.py"

    def run(tail, watch=lambda: False):
        p.write_text(SCRIPT + tail)
        return floors_eval.run_go_to_floor("bld", "F2", "room", watch, [sys.executable, str(p)])

    r = run("d.update(status='arrived'); json.dump(d, open(out, 'w'))")
    assert (r["status"], r["stages"][0]["floor"]) == ("arrived", "F2")
    # like `ros2 run`: a child of its own, here one that ignores SIGINT
    child = tmp_path / "pid"
    r = run("import signal, subprocess\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); time.sleep(60)'])\n"
            f"time.sleep(1); open({str(child)!r}, 'w').write(str(c.pid)); time.sleep(60)", child.is_file)
    assert r["status"] == "failed" and "no end after" in r["error"] and r["stages"][-1]["stage"] == "ride"
    for _ in range(50):
        if subprocess.run(["ps", "-o", "stat=", "-p", child.read_text()], capture_output=True, text=True).stdout.strip()[:1] in ("", "Z"):
            break
        time.sleep(0.1)
    else:
        pytest.fail("the child is still there")
    r = run("sys.exit(3)")
    assert r["status"] == "failed" and "code 3" in r["error"]

    def crashed():
        raise EvalError("the bringup ended")

    with pytest.raises(EvalError, match="bringup"):
        run("time.sleep(60)", crashed)
    p.write_text("import sys; sys.exit('unrecognized arguments: --json')")
    with pytest.raises(EvalError, match="(?s)made again.*unrecognized"):
        floors_eval.run_go_to_floor("bld", "F2", "room", lambda: False, [sys.executable, str(p)])


def test_the_start_is_no_place_to_go_to():
    b = {"start": "F1", "floors": {f: {"places": {"start": [0, 0, 0], "start_2": [1, 0, 0], "room": [2, 0, 0]}} for f in ("F1", "F2")}}
    assert floors_eval.goals_of(b, None) == [("F2", "room"), ("F1", "room")]
    del b["floors"]["F2"]["places"]["room"]
    with pytest.raises(floors_eval.EvalError, match="floor F2 has no place"):
        floors_eval.goals_of(b, None)
