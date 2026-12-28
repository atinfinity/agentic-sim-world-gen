"""nav2_language_eval and its baseline."""

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import pytest
from agentic_sim_world_gen_ros import language_baseline, language_eval, procs
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from test_nav2_eval import PKG_MAP
from test_people_eval import Client, bringups  # noqa: F401  (fixture: scene s1, no real bringup)

PLACES = [{"id": "s", "kind": "start", "label": "sofa", "x": 0, "y": 0},
          {"id": "zone:k", "kind": "zone", "label": "kitchen", "x": 1, "y": 1},
          {"id": "dock:a", "kind": "object", "label": "dining table", "x": 2, "y": 1},
          {"id": "dock:b", "kind": "object", "label": "dining table", "x": 3, "y": 1},
          {"id": "dock:c", "kind": "object", "label": "table", "x": 4, "y": 1}]


class Robot(Client):
    """Stands at (1, 2, 30) once an agent ran; its sim clock is the wall's."""

    def __init__(self):
        super().__init__(0)
        self.canceled_all = self.stopped = 0

    def now(self):
        self.t = max(self.t, time.monotonic())
        return self.t

    def cancel_all(self):
        self.canceled_all += 1
        self._true = (1.0, 2.0, 30.0)
        return True

    def stop(self):
        self.stopped += 1
        return True


@pytest.fixture
def scene(tmp_path, bringups):  # noqa: F811
    d = tmp_path / "s1"
    (d / "language_tasks").mkdir()
    (d / "ros").mkdir(exist_ok=True)
    (d / "ros" / "robot.json").write_text("{}")
    robot = hashlib.sha256(b"{}").hexdigest()[:16]
    (d / "language_tasks" / "tasks.json").write_text(json.dumps({"fingerprint": "f", "robot": robot, "tasks": [
        {"id": "t01", "instruction": "Go to the room."}, {"id": "t02", "instruction": "Find the mug."}]}))
    return d


def agent(code):
    return [sys.executable, "-c", code]


def compare(code, robot=None, **kw):
    robot = robot or Robot()
    return language_eval.compare("s1", "/v/bin/python", agent(code), make_client=lambda s: robot, sleep=lambda s: time.sleep(0.01), **kw)


def test_the_agent_gets_the_words_and_its_word_is_recorded(scene, bringups):  # noqa: F811
    robot = Robot()
    r = compare("import sys; print(sys.argv[1:]); sys.exit('mug' in sys.argv[-1])", robot)
    a, b = r["runs"]
    assert (a["id"], a["outcome"], b["outcome"]) == ("t01", "done", "gave_up")
    assert a["start_pose"] == {"x": 0.0, "y": 0.0, "yaw_deg": 0.0} and a["pose"] == {"x": 1.0, "y": 2.0, "yaw_deg": 30.0}
    assert open(a["log"]).read().strip() == str(["--places", str(scene / "nav" / "places.json"), "--instruction", "Go to the room."])
    assert robot.canceled_all == robot.stopped == 2 and bringups[-1] == "stop"
    saved = json.loads((scene / "nav2_eval" / "language_runs.json").read_text())
    assert saved["fingerprint"] == "f" and saved["runs"] == r["runs"] and saved["tasks"] == ["t01", "t02"]


def test_a_slow_agent_is_killed_with_what_it_started(scene, tmp_path, monkeypatch):
    mark = tmp_path / "alive"
    monkeypatch.setattr(language_eval, "GRACE_S", 0.3)
    child = f"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(2.5); open({str(mark)!r}, 'w')"
    r = compare(f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)",
                tasks=["t02"], limit_s=1.0)
    assert r["tasks"] == ["t02"] and [(x["id"], x["outcome"]) for x in r["runs"]] == [("t02", "timeout")]
    time.sleep(2.5)
    assert not mark.exists()


def test_an_agent_can_clean_up_after_sigterm(scene, tmp_path):
    mark, on = tmp_path / "clean", tmp_path / "on"
    r = compare(f"""import signal, sys, time
def end(*_):
    time.sleep(0.3)
    open({str(mark)!r}, 'w')
    sys.exit(0)
signal.signal(signal.SIGTERM, end)
open({str(on)!r}, 'w')
time.sleep(30)""", tasks=["t02"], limit_s=2.0)
    assert on.exists() and mark.exists() and r["runs"][0]["outcome"] == "timeout"


def test_an_agent_that_is_not_there(scene, bringups):  # noqa: F811
    runs = scene / "nav2_eval" / "language_runs.json"
    runs.parent.mkdir(exist_ok=True)
    runs.write_text("earlier")
    with pytest.raises(EvalError, match="no program 'no-such-agent'"):
        language_eval.compare("s1", "/v/bin/python", ["no-such-agent", "-x"], make_client=lambda s: Robot())
    assert runs.read_text() == "earlier" and not bringups


def test_a_failed_reset_is_not_the_agents_failure(scene):
    class Stuck(Robot):
        def request_reset(self):
            return self.canceled_all == 0 and super().request_reset()

    r = compare("", Stuck())
    assert [x["outcome"] for x in r["runs"]] == ["done", "not_run"]


def test_a_dead_bringup_ends_it(scene, monkeypatch):
    class Dies(Robot):
        def cancel_all(self):
            monkeypatch.setattr(procs, "status", lambda: {"state": "ended", "log": "l", "log_tail": "tail"})

    with pytest.raises(EvalError, match="ended during the drives; log l"):
        compare("", Dies())
    assert json.loads((scene / "nav2_eval" / "language_runs.json").read_text())["runs"] == []


@pytest.mark.parametrize("tasks, match", [(["t09"], "no task t09"), (None, "run agentic-sim-world-gen language-tasks")])
def test_unusable_tasks(scene, tasks, match):
    if tasks is None:
        shutil.rmtree(scene / "language_tasks")
    with pytest.raises(EvalError, match=match):
        compare("", tasks=tasks)


def test_a_robot_changed_after_the_tasks(scene, bringups):  # noqa: F811
    (scene / "ros" / "robot.json").write_text('{"start": 1}')
    with pytest.raises(EvalError, match="robot.json changed"):
        compare("")
    assert not bringups


def test_an_interrupt_while_the_agent_ends_still_kills_it(tmp_path):
    on = tmp_path / "on"
    p = subprocess.Popen(agent(f"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); open({str(on)!r}, 'w'); "
                               "time.sleep(30)"), start_new_session=True)
    try:
        while not on.exists():
            time.sleep(0.01)

        def interrupt(_):
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            language_eval._end(p, time.monotonic, interrupt)
        assert p.wait(5) == -signal.SIGKILL
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)


def test_an_old_map(scene, tmp_path):
    (tmp_path / "pkg" / "maps" / PKG_MAP.name).write_bytes(b"other")
    with pytest.raises(EvalError, match="rerun ros2-pkg"):
        compare("")


@pytest.mark.parametrize("text, place", [
    ("Go to the kitchen.", "zone:k"), ("Go to a Dining Table with a mug on it.", "dock:a"), ("Go to the table", "dock:c"),
    ("Go to the sofa.", None), ("Find the tablet.", None)])
def test_the_baseline_matches_words(text, place):
    assert (language_baseline.choose(text, PLACES) or {}).get("id") == place


def test_the_baseline_says_done_only_when_nav2_does(scene, capsys):
    args = ["--places", str(scene / "nav" / "places.json"), "--instruction"]

    def go(text, script=None):
        return language_baseline.main([*args, text], make_client=lambda s: Client(0, script))

    room = (1.755, 1.205)
    assert go("Go to the room.") == 0
    assert go("Go to the room.", {room: {"go": {"status": "aborted", "error_code": 1, "error_msg": ""}}}) == 1
    assert go("Go to the room.", {room: {"plan": {"ok": False, "length_m": None, "error_code": 208, "error_msg": ""}}}) == 1
    assert go("Find the mug.") == 1 and "no place" in capsys.readouterr().out
