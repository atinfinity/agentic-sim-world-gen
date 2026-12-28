"""nav2_sensor_eval, and the true pose while /odom drifts."""

import json
import math
import shutil
from types import SimpleNamespace as NS

import pytest
from agentic_sim_world_gen_ros import sensor_eval
from agentic_sim_world_gen_ros.nav2_client import Nav2Client
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from test_nav2_eval import ALL, FIXTURE
from test_people_eval import Client, bringups  # noqa: F401  (a fixture)


class Worse(Client):
    def __init__(self, worse=True):
        super().__init__(0)
        self.worse = worse

    def sensors_worse(self):
        return self.worse


def compare(log, make=Worse, drops=(0.5,), drifts=(0.1, 0.2), **kw):
    now = [0.0]
    return sensor_eval.compare("s1", "/v/bin/python", list(drops), list(drifts), 5, clock=lambda: now[0],
                               sleep=lambda s: now.__setitem__(0, now[0] + s), make_client=lambda scene: make(), **kw)


def test_one_error_at_a_time(bringups):  # noqa: F811
    r = compare(bringups, places=ALL, drops=(0.0, 0.5))
    assert [(b["scan_drop"], b["odom_drift"], b["sensor_seed"]) for b in bringups if b != "stop"] == [
        ("0", "0", "5"), ("0.5", "0", "5"), ("0", "0.1", "5"), ("0", "0.2", "5")]
    assert [(row["scan_drop"], row["odom_drift"], row["reached"], row["amcl_error_end_max_m"]) for row in r["rows"]] == [
        (0.0, 0.0, 3, 0.0), (0.5, 0.0, 3, 0.0), (0.0, 0.1, 3, 0.0), (0.0, 0.2, 3, 0.0)]
    with open(r["sensors_json"]) as f:
        assert r["sensors_json"].endswith("sensors.json") and json.load(f)["rows"] == r["rows"]
    lines = sensor_eval.table(r["rows"]).splitlines()
    assert len(lines) == 5 and "3/3" in lines[1] and len({len(ln) for ln in lines}) == 1


def test_a_package_that_ignores_the_level(bringups):  # noqa: F811
    """An old package accepts the unknown launch arguments: good sensors must not pass for bad ones."""
    with pytest.raises(EvalError, match="run ros2-pkg"):
        compare(bringups, make=lambda: Worse(False))
    assert bringups[-1] == "stop"


@pytest.mark.parametrize("arg", ["--scan-drop=a", "--scan-drop=1", "--odom-drift=-0.1", "--odom-drift=", "--repeat=0"])
def test_bad_numbers(arg):
    with pytest.raises(SystemExit):
        sensor_eval.main(["s1", "--isaac-python", "p", arg])


def odometry(x, y, yaw_deg):
    a = math.radians(yaw_deg) / 2
    return NS(pose=NS(pose=NS(position=NS(x=x, y=y), orientation=NS(x=0.0, y=0.0, z=math.sin(a), w=math.cos(a)))))


def test_the_true_pose_is_not_the_drifting_one(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    c = Nav2Client("s1", str(tmp_path))
    c._on_odom(odometry(0.0, 0.0, 0.0))
    start = c.true_pose()
    c._on_odom(odometry(2.0, 0.0, 0.0))
    assert math.dist(c.true_pose()[:2], start[:2]) == pytest.approx(2.0) and not c.sensors_worse()  # /odom is the truth
    c._on_truth(odometry(1.0, 0.0, 0.0))
    assert math.dist(c.true_pose()[:2], start[:2]) == pytest.approx(1.0) and c.sensors_worse()


def test_back_at_the_start_means_both(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    c = Nav2Client("s1", str(tmp_path))
    assert c.odom_pose() is None
    for odom, true in ((0.0, 1.0), (1.0, 0.0)):  # the drift hides that the robot is away; the drift was not reset
        c._on_odom(odometry(odom, 0.0, 0.0))
        c._on_truth(odometry(true, 0.0, 0.0))
        assert c.odom_pose()[0] == 1.0
    c._on_odom(odometry(0.0, 0.0, 0.0))
    assert c.odom_pose() == (0.0, 0.0, 0.0)
