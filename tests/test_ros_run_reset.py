"""scripts/isaac/ros_run.py: apply_reset teleports to w0 and zeroes velocities, with a fake art."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

PATH = Path(__file__).resolve().parent.parent / "scripts" / "isaac" / "ros_run.py"


@pytest.fixture(scope="module")
def rr():
    spec = importlib.util.spec_from_file_location("ros_run", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeArt:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if not name.startswith("set_"):
            raise AttributeError(name)
        return lambda *a, **k: self.calls.append((name, a, k))


def test_apply_reset(rr):
    art, w0 = FakeArt(), ([[1.0, 2.0, 0.1]], [[1.0, 0.0, 0.0, 0.0]])
    rr.apply_reset(art, w0, 4)
    d = {n: a for n, a, _ in art.calls}
    assert [n for n, _, _ in art.calls][0] == "set_world_poses"
    assert d["set_world_poses"] == w0
    assert d["set_velocities"] == ([[0.0] * 3], [[0.0] * 3])
    assert d["set_dof_velocities"] == ([[0.0] * 4],)
    assert d["set_dof_velocity_targets"] == ([[0.0] * 4],)


def test_bare_import(rr):
    assert callable(rr.apply_reset) and callable(rr.main)


def _bot(start, at, req):
    return SimpleNamespace(p0=(*start, 0.0), pos=(*at, 0.0), reset={"req": req, "w0": None})


def test_one_robot_goes_back_at_once(rr):
    b = _bot((0, 0), (1, 0), False)
    assert rr.resets_now([b], 1.0, 0.2) == []
    b.reset["req"] = True
    assert rr.resets_now([b], 1.0, 0.2) == [b]


def test_robots_that_changed_places_go_back_together(rr):
    """One asks a few steps before the other, which still stands on its start pose."""
    a, b = _bot((0, 0), (5, 0), True), _bot((5, 0), (0.1, 0), False)
    assert rr.resets_now([a, b], 1.0, 0.2) == []
    b.reset["req"] = True
    assert rr.resets_now([a, b], 1.1, 0.2) == [a, b]


def test_a_taken_start_pose_is_waited_for_not_for_ever(rr):
    a, b = _bot((0, 0), (5, 0), True), _bot((5, 0), (0.1, 0), False)
    assert rr.resets_now([a, b], 1.0, 0.2) == []
    assert rr.resets_now([a, b], 1.0 + rr.RESET_WAIT_S, 0.2) == [a]


def test_a_free_start_pose_is_not_waited_for(rr):
    a, b = _bot((0, 0), (5, 0), True), _bot((5, 0), (3, 0), False)
    assert rr.resets_now([a, b], 1.0, 0.2) == [a]
