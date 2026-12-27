"""scripts/isaac/ros_run.py: the camera's pure helpers, without Isaac Sim or rclpy."""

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


def test_k_for_640x480_69deg(rr):
    fx, fy, cx, cy = rr.camera_k(640, 480, 69.0)
    assert fx == pytest.approx(320 / math.tan(math.radians(34.5)))  # about 465.6 px
    assert fx == pytest.approx(465.6, abs=0.1) and fy == fx and (cx, cy) == (320, 240)


def test_camera_info_mats(rr):
    k, r, p = rr.camera_info_mats(640, 480, 69.0)
    fx = rr.camera_k(640, 480, 69.0)[0]
    assert k == pytest.approx([fx, 0, 320, 0, fx, 240, 0, 0, 1])
    assert r == [1, 0, 0, 0, 1, 0, 0, 0, 1]
    assert p == pytest.approx([fx, 0, 320, 0, 0, fx, 240, 0, 0, 0, 1, 0])
    assert len(k) == 9 and len(r) == 9 and len(p) == 12


def test_rgb8(rr):
    a = np.zeros((2, 3, 4), np.uint8)
    a[..., 0], a[..., 3] = 10, 255
    out = rr.rgb8(a)
    assert out.shape == (2, 3, 3) and out.dtype == np.uint8 and out.flags["C_CONTIGUOUS"]
    assert (out[..., 0] == 10).all() and (out[..., 1:] == 0).all()
    f = rr.rgb8(np.full((1, 1, 4), 0.5, np.float32))
    assert f.dtype == np.uint8 and f[0, 0, 0] == 128


def test_depth_32fc1(rr):
    d = np.array([[1.5, np.inf, np.nan], [-np.inf, 0.0, -1.0]], np.float32)
    out = rr.depth_32fc1(d)
    assert out.dtype == np.float32 and out.shape == (2, 3) and out.flags["C_CONTIGUOUS"]
    assert out[0, 0] == pytest.approx(1.5) and np.isposinf(out[0, 1])
    assert np.isnan(out[0, 2]) and np.isnan(out[1]).all()
    assert rr.depth_32fc1(d[..., None]).shape == (2, 3)  # (h, w, 1)


def test_optical_frame(rr):
    m = rr.quat_to_rot(*rr.OPTICAL_Q)  # optical axes in camera_link
    assert m @ [0, 0, 1] == pytest.approx([1, 0, 0])  # optical z: forward
    assert m @ [1, 0, 0] == pytest.approx([0, -1, 0])  # optical x: right
    assert m @ [0, 1, 0] == pytest.approx([0, 0, -1])  # optical y: down


@pytest.mark.parametrize(("step", "hz"), [(1 / 30, 10), (1 / 60, 10), (2 / 60, 5), (1 / 60, 30)])
def test_due_rate(rr, step, hz):
    """Over 10 s of sim time the count is hz * 10 (+1 for the first at t = step)."""
    last, n = None, 0
    for k in range(1, int(round(10 / step)) + 1):
        t = k * step
        if rr.due(t, last, hz):
            last, n = t, n + 1
    assert n == pytest.approx(hz * 10 + 1, abs=1)


def test_due_slots(rr):
    assert rr.due(0.05, None, 10)
    assert not rr.due(0.09, 0.05, 10)
    assert rr.due(0.1, 0.05, 10)
    assert not rr.due(0.1, 0.1, 10)


def test_camera_link_rows(rr):
    """The USD camera of add-robot (rotateXYZ 90, 0, -90 below base_link): camera_link is base_link's axes."""
    usd = [[0, -1, 0], [0, 0, 1], [-1, 0, 0]]  # its x (right), y (up), z (backward) in base_link
    assert rr.camera_link_rows(usd) == pytest.approx(np.eye(3))
    yawed = [[1, 0, 0], [0, 0, 1], [0, -1, 0]]  # the same camera turned 90 deg left: it looks along +Y
    assert rr.camera_link_rows(yawed)[0] == pytest.approx([0, 1, 0])
    assert rr.camera_link_rows(np.array(usd) * 0.01) == pytest.approx(np.eye(3))  # scaled (cm stage)
