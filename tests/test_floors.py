"""Trips between floors: the stages of go_to_floor.py with a scripted robot, and the three-floor example."""

import importlib.util
import json
from pathlib import Path

import pytest

from agentic_sim_world_gen import building
from agentic_sim_world_gen.scene.spec import SceneSpec

ROOT = Path(__file__).resolve().parent.parent
HERE = {"x": 1.0, "y": 2.0, "yaw_deg": 0.0}
B = {"floors": {f: {"places": {"desk": HERE}, "landings": {"a": HERE, "b": HERE}} for f in ("F1", "F2", "F3")},
     "elevators": [{"id": "a", "floors": ["F1", "F2", "F3"], "car": HERE}]}
TWO_CARS = {**B, "elevators": [{"id": "a", "floors": ["F1", "F2"], "car": HERE}, {"id": "b", "floors": ["F2", "F3"], "car": HERE}]}


@pytest.fixture(scope="module")
def gtf():
    s = importlib.util.spec_from_file_location("go_to_floor", ROOT / "src" / "agentic_sim_world_gen" / "data" / "ros2" / "go_to_floor.py")
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


class Robot:
    """Every step takes a second; `fails` is the step that raises, `leaves` False when it never gets out of the car."""

    def __init__(self, fails=None, floor="F1", car=None, leaves=True):
        self.fails, self.floor, self.car, self.leaves = fails, floor, car, leaves
        self.t, self.did = 0.0, []

    def _do(self, what):
        self.t += 1.0
        self.did.append(what)
        if what == self.fails:
            raise RuntimeError(f"no {what}")

    def here(self):
        return self.floor

    def in_car(self, eid):
        return self.car == eid

    def call(self, eid, floor):
        self._do(f"call {floor}")

    def wait_open(self, eid, floor):
        self._do(f"open {floor}")

    def wait_in_car(self, eid):
        self._do("in car")
        self.car = eid

    def clear(self):
        pass

    def load_map(self, floor):
        self._do(f"map {floor}")

    def drive(self, goal, name, car, out):
        if car and self.leaves:
            self.t += 1.0
            self.car = None
            out()
        self._do(f"drive {name}")


def trip(gtf, robot, floor="F3", b=B, path=None):
    log = gtf.Log(path, lambda: robot.t)
    try:
        gtf.go(b, floor, HERE, "the goal", robot, log)
        log.end("arrived")
    except RuntimeError as e:
        log.end("failed", str(e))
    return log.data


def test_the_stages_of_a_trip_that_skips_a_floor(gtf, tmp_path):
    d = trip(gtf, Robot(), path=tmp_path / "t.json")
    assert d["status"] == "arrived" and d["from"] == "F1" and d["error"] is None
    assert [(s["stage"], s["floor"], s["time_s"]) for s in d["stages"]] == [
        ("to_elevator", "F1", 1.0), ("call", "F1", 2.0), ("get_in", "F1", 2.0), ("ride", "F3", 2.0), ("map", "F3", 1.0),
        ("get_out", "F3", 1.0), ("to_goal", "F3", 1.0)]
    assert json.loads((tmp_path / "t.json").read_text()) == d


@pytest.mark.parametrize("step,stage", [
    ("drive elevator a on F1", "to_elevator"), ("call F1", "call"), ("open F1", "call"), ("drive the car of a", "get_in"),
    ("in car", "get_in"), ("call F2", "ride"), ("open F2", "ride"), ("map F2", "map"), ("drive the goal", "to_goal")])
def test_the_last_stage_is_the_one_that_failed(gtf, step, stage):
    d = trip(gtf, Robot(step), "F2")
    assert (d["status"], d["error"], d["stages"][-1]["stage"]) == ("failed", f"no {step}", stage)


def test_stuck_in_the_car(gtf):
    assert trip(gtf, Robot("drive the goal", leaves=False))["stages"][-1]["stage"] == "get_out"


def test_the_same_floor_and_a_start_in_the_car(gtf):
    assert [s["stage"] for s in trip(gtf, Robot(), "F1")["stages"]] == ["to_goal"]
    assert [s["stage"] for s in trip(gtf, Robot(car="a"), "F1")["stages"]] == ["get_out", "to_goal"]
    assert [s["stage"] for s in trip(gtf, Robot(car="a"), "F2")["stages"]] == ["ride", "map", "get_out", "to_goal"]


def test_two_cars(gtf):
    d = trip(gtf, Robot(), b=TWO_CARS)
    assert [s["stage"] for s in d["stages"]] == ["to_elevator", "call", "get_in", "ride", "map", "get_out", "to_elevator", "call",
                                                 "get_in", "ride", "map", "get_out", "to_goal"]
    assert d["stages"][6]["floor"] == "F2"


def test_the_file_is_there_while_it_runs(gtf, tmp_path):
    log = gtf.Log(tmp_path / "t.json", lambda: 0.0)
    log.stage("ride", "F2")
    d = json.loads((tmp_path / "t.json").read_text())
    assert d["status"] == "running" and d["stages"] == [
        {"stage": "ride", "floor": "F2", "start_s": 0.0, "time_s": None}]


def test_the_three_floor_example_fits():
    d = ROOT / "examples" / "three_floors"
    _, b = building.load(d)
    rooms = [SceneSpec.model_validate_json((d / f"{f.scene}.json").read_text()).room for f in b.floors]
    got = building.check(b, rooms)
    assert not got["problems"] and [f.name for f in b.floors] == ["F1", "F2", "F3"]
    assert len(got["elevators"]) == 1
