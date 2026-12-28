"""ros_run.py --scan-drop and --odom-drift: the errors themselves, without Isaac Sim."""

import importlib.util
import math
from pathlib import Path

import numpy as np
import pytest

PATH = Path(__file__).resolve().parent.parent / "scripts" / "isaac" / "ros_run.py"


@pytest.fixture(scope="module")
def rr():
    spec = importlib.util.spec_from_file_location("ros_run", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def line(length, n=100):
    return [(length * i / n, 0.0, 0.0) for i in range(n + 1)]


def spin(turn, n=100):
    return [(0.0, 0.0, turn * i / n) for i in range(n + 1)]


def drive(rr, level, seed, way):
    d = rr.OdomDrift(level, seed)
    for p in way:
        out = d.step(p)
    return out


def test_no_error_is_the_true_pose(rr):
    way = [(math.sin(i / 9), 1 - math.cos(i / 9), i / 9) for i in range(20)]
    assert drive(rr, 0.0, 1, way) == pytest.approx(way[-1])


@pytest.mark.parametrize("seed", range(8))
def test_grows_with_the_distance(rr, seed):
    for length in (1.0, 2.0):
        x, y, a = drive(rr, 0.1, seed, line(length))
        assert math.hypot(x, y) == pytest.approx(length * (1.1 if x > length else 0.9), rel=0.01)
        assert abs(a) == pytest.approx(0.1 * length)


@pytest.mark.parametrize("seed", range(8))
def test_grows_with_the_turn(rr, seed):
    x, y, a = drive(rr, 0.1, seed, spin(2.0))
    assert (x, y) == (0.0, 0.0) and abs(a - 2.0) == pytest.approx(0.2)


def test_the_steps_do_not_matter(rr):
    """The error is that of the way, however often /odom is published."""
    assert drive(rr, 0.2, 3, line(2.0, 20)) == pytest.approx(drive(rr, 0.2, 3, line(2.0, 2000)), abs=1e-3)


def test_standing_still_adds_nothing(rr):
    d = rr.OdomDrift(0.2, 1)
    for p in line(1.0):
        there = d.step(p)
    for i in range(10000):  # trembling on the spot, and back
        out = d.step((1.0 + 1e-4 * (i % 2), 0.0, 1e-4 * (i % 2)))
    d.step((1.0, 0.0, 0.0))
    assert out == pytest.approx(there, abs=1e-3)


def test_reset_starts_anew_with_other_errors(rr):
    d = rr.OdomDrift(0.1, 1)
    ends = []
    for _ in range(12):
        assert d.step((0.001, 0.0, 0.0)) == (0.001, 0.0, 0.0)  # where the robot is put, not the way there
        for p in line(1.0):
            out = d.step(p)
        ends.append(out)
        d.reset()
    assert len(set(ends)) > 2


def test_the_seed_repeats_and_the_level_only_scales(rr):
    signs = lambda level, seed: [math.copysign(1, e) for e in rr.OdomDrift(level, seed).errors]
    assert signs(0.1, 5) == signs(0.1, 5) == signs(0.3, 5)
    assert len({tuple(signs(0.1, s)) for s in range(40)}) == 8


def test_drop_rays(rr):
    r = np.array([1.0, math.inf] * 5000)
    out = rr.drop_rays(r, 0.3, np.random.default_rng(1))
    assert np.isinf(out[1::2]).all() and np.isinf(out[::2]).mean() == pytest.approx(0.3, abs=0.03)
    assert set(out[np.isfinite(out)]) == {1.0} and (out == rr.drop_rays(r, 0.3, np.random.default_rng(1))).all()
    rng = np.random.default_rng(1)
    assert (rr.drop_rays(r, 0.3, rng) != rr.drop_rays(r, 0.3, rng)).any()  # other rays in the next scan


@pytest.mark.parametrize("arg", ["--scan-drop=1", "--scan-drop=-0.1", "--odom-drift=nan"])
def test_bad_shares(rr, arg, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["ros_run.py", "robot.usda", arg])
    with pytest.raises(SystemExit):
        rr.main()
    assert "from 0 to less than 1" in capsys.readouterr().err
