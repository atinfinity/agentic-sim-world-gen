"""nav2_robots_eval: several robots driving at the same time."""

import json
import shutil
import threading

import pytest
from agentic_sim_world_gen_ros import procs, robots_eval
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from agentic_sim_world_gen_ros.outputs import OutputsError
from test_nav2_eval import FIXTURE, PKG_MAP
from test_people_eval import Client

OTHER = {"name": "robot2", "prim": "/World/Robot2", "pose": {"x": 3.0, "y": 0.0, "z": 0.01, "yaw_deg": 180.0},
         "topics": {"odom": "/robot2/odom", "reset_pose": "/robot2/reset_pose"}}


class Robot(Client):
    """Starts at `home`; its goal ends when all the robots of `together` are on their way."""

    def __init__(self, home, together, script=None):
        super().__init__(0, script)
        self.home, self.together = (*home, 0.0), together
        self._true, self.resets = self.home, 0

    def request_reset(self):
        self._true = self.home
        self.resets += 1
        return True

    def go(self, *a):
        self.together.wait(5)  # BrokenBarrierError: one drove after the other
        return super().go(*a)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    d, pkg = tmp_path / "s1", tmp_path / "pkg"
    shutil.copytree(FIXTURE, d)
    robot = json.loads((d / "ros" / "robot.json").read_text())
    (d / "ros" / "robot.json").write_text(json.dumps({**robot, "pose": {"x": 0.0, "y": 0.0, "z": 0.01, "yaw_deg": 0.0}, "others": [OTHER]}))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    for sub in ("maps", "params"):
        (pkg / sub).mkdir(parents=True)
    shutil.copy(PKG_MAP, pkg / "maps")
    (pkg / "params" / "nav2_params_robot2.yaml").write_text("")
    monkeypatch.setattr(robots_eval.outputs, "ros2_package", lambda scene: {"scene": str(d), "name": "s1", "path": str(pkg)})
    log = []
    monkeypatch.setattr(procs, "status", lambda: {"state": "running" if log and log[-1] != "stop" else "none",
                                                   "log": str(tmp_path / "log"), "log_tail": "tail"})
    monkeypatch.setattr(procs, "start", lambda scene, name, args: log.append(args))
    monkeypatch.setattr(procs, "stop", lambda: log.append("stop"))
    return d, pkg, log


def evaluate(cases, scripts=None, **kw):
    now, together, robots = [0.0], threading.Barrier(2), {}

    def make(_scene, name):
        robots[name] = Robot((0.0, 0.0) if name == "robot1" else (3.0, 0.0), together, (scripts or {}).get(name))
        return robots[name]

    r = robots_eval.evaluate_robots("s1", "/v/bin/python", cases, make_client=make, clock=lambda: now[0],
                                    sleep=lambda s: now.__setitem__(0, now[0] + s), **kw)
    return r, robots


def test_a_row_per_robot(scene):
    r, robots = evaluate(["room,door", "robot2,robot1"], repeat=2)
    assert [c["goals"] for c in r["cases"]] == ["room,door", "robot2,robot1"] * 2
    for c in r["cases"]:
        assert [(x["robot"], x["status"]) for x in c["rows"]] == [("robot1", "reached"), ("robot2", "reached")]
    assert r["cases"][1]["rows"][0]["goal"] == {"x": 3.0, "y": 0.0, "yaw_deg": 180.0}
    assert r["cases"][1]["rows"][0]["min_gap_m"] == r["cases"][1]["rows"][1]["min_gap_m"] is not None
    assert json.loads(open(r["robots_json"]).read())["cases"] == r["cases"]
    assert len(robots_eval.table(r["cases"]).splitlines()) == 9 and scene[2][-1] == "stop"
    assert robots["robot2"].resets == 8  # all jump together, then each one's own reset


def test_one_is_stuck(scene):
    stuck = {(0.0, 0.0): {"feedback": [(1.0, 1.0)] * 60, "end": (1.5, 0.0, 0.0)}}
    r, _ = evaluate(["robot2,robot1"], {"robot2": stuck})
    assert [x["status"] for x in r["cases"][0]["rows"]] == ["reached", "stuck"]


def test_the_simulator_dies(scene, monkeypatch):
    status, drives = procs.status, []

    def drive(*a, real=robots_eval.drive):
        drives.append(1)
        r = real(*a)
        if len(drives) == 2:
            monkeypatch.setattr(procs, "status", lambda: {**status(), "state": "none"})
        return r

    monkeypatch.setattr(robots_eval, "drive", drive)
    with pytest.raises(EvalError, match="ended during the drives"):
        evaluate(["room,door"], repeat=3)
    assert len(drives) == 2 and scene[2][-1] == "stop"
    assert len(json.loads((scene[0] / "nav2_eval" / "robots.json").read_text())["cases"]) == 1


def test_an_interrupt_cancels_the_other_goals():
    canceled = threading.Event()

    class Slow:
        def cancel(self):
            canceled.set()

    def go(name, _c):
        if name == "robot1":
            raise KeyboardInterrupt
        assert canceled.wait(5)

    with pytest.raises(KeyboardInterrupt):
        robots_eval._together({"robot1": Slow(), "robot2": Slow()}, go)
    assert canceled.is_set()


def test_the_gap_is_watched_after_a_robot_has_arrived():
    a, b = Robot((0.0, 0.0), None), Robot((3.0, 0.0), None)
    w = robots_eval.GapWatch({"robot1": a, "robot2": b}, 0.1)
    w.look()
    assert w.min_gap_m == {"robot1": pytest.approx(2.8), "robot2": pytest.approx(2.8)}
    b._true = (0.5, 0.0, 0.0)
    w.look()
    b._true = (3.0, 0.0, 0.0)
    w.look()
    assert w.min_gap_m["robot1"] == pytest.approx(0.3)


@pytest.mark.parametrize(("goals", "error"), [("room", "1 goals for 2 robots"), ("room,nowhere", "unknown places")])
def test_bad_goals(scene, goals, error):
    with pytest.raises(EvalError, match=error):
        evaluate([goals])
    assert scene[2] == []


def test_one_robot_only(scene):
    p = scene[0] / "ros" / "robot.json"
    robot = json.loads(p.read_text())
    del robot["others"]
    p.write_text(json.dumps(robot))
    with pytest.raises(EvalError, match="--also"):
        evaluate(["room"])


def test_package_from_before(scene):
    (scene[1] / "params" / "nav2_params_robot2.yaml").unlink()
    with pytest.raises(EvalError, match="run ros2-pkg"):
        evaluate(["room,door"])


def test_client_of_another_robot(scene):
    from agentic_sim_world_gen_ros.nav2_client import Nav2Client

    c = Nav2Client("s1", robot="robot2")
    c._odom = (1.0, 0.0, 0.0)
    assert c.true_pose()[:2] == pytest.approx((2.0, 0.0))
    assert (c._odom_topic, c._cmd_vel_topic, c._reset_topic) == ("/robot2/odom", "/robot2/cmd_vel", "/robot2/reset_pose")
    with pytest.raises(OutputsError, match="robot2"):
        Nav2Client("s1", robot="robot3")
