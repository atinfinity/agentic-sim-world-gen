"""scripts/isaac/ros_run.py: apply_reset teleports to w0 and zeroes velocities, with a fake art."""

import importlib.util
from pathlib import Path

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
