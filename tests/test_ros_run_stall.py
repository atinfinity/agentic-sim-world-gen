"""scripts/isaac/ros_run.py: StallWatch tells a dead physics from a pause, a slow update and a run that goes on,
HangWatch an update that does not return, and main() then leaves with exit code 3. main() needs Isaac Sim, so its
functions that end the run and everything from the main loop on are taken out of the source and run with fakes."""

import ast
import importlib.util
import json
import math
import threading
import time
import types
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parent.parent / "scripts" / "isaac" / "ros_run.py"


@pytest.fixture
def rr():
    spec = importlib.util.spec_from_file_location("ros_run", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def watch(rr):
    return rr.StallWatch()


def feed(watch, n, wall=0.0, dt=0.02, t=1.0, step=0.0, paused=False):
    """n updates, dt of wall time each: the number of the first one that says stopped, else None."""
    return next((k for k in range(n) if watch.update(t + k * step, wall + k * dt, paused)), None)


def test_dead_physics(watch):
    assert feed(watch, 1000) == 301


def test_running(watch):
    assert feed(watch, 5000, step=1 / 60) is None


def test_a_step_starts_the_count_again(watch):
    assert feed(watch, 300) is None
    assert feed(watch, 300, wall=6.0, t=1.02) is None
    assert feed(watch, 300, wall=12.0, t=1.02) is not None


def test_few_slow_updates(watch):
    """Compiling shaders: minutes of wall time in a few updates."""
    assert feed(watch, 20, dt=60.0) is None


def test_many_fast_updates(watch):
    """Updates that return at once are not yet a stop: 5 s have to pass."""
    assert feed(watch, 1000, dt=0.001) is None


def test_paused(watch):
    assert feed(watch, 5000, paused=True) is None
    assert feed(watch, 300, wall=100.0) is None  # the pause does not count after playing again
    assert feed(watch, 300, wall=106.0) is not None


def hang_watch(rr, seconds):
    calls = []
    return rr.HangWatch(seconds, lambda: calls.append(1)), calls


def test_hang(rr):
    hang, calls = hang_watch(rr, 0.1)
    hang.start()
    time.sleep(0.6)
    assert calls == [1]


def test_slow_updates_do_not_hang(rr):
    hang, calls = hang_watch(rr, 0.5)
    hang.start()
    for _ in range(10):  # 1 s in all
        time.sleep(0.1)
        hang.beat()
    hang.stop()
    assert not calls


def test_no_hang_after_stop(rr):
    hang, calls = hang_watch(rr, 0.1)
    hang.start()
    hang.stop()
    time.sleep(0.4)
    assert not calls


def test_stop_waits_for_leave(rr):
    """leave() has begun to write the result: the main thread must not write it, too."""
    began, done = threading.Event(), []

    def leave():
        began.set()
        time.sleep(0.3)
        done.append(1)

    hang = rr.HangWatch(0.05, leave)
    hang.start()
    assert began.wait(5)
    hang.stop()
    assert done


class Exit(BaseException):
    """os._exit or sys.exit: nothing after it runs."""


def body_of(name):
    return next(n for n in ast.parse(PATH.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == name).body


def first(body, text):
    return next(i for i, n in enumerate(body) if text in ast.unparse(n))


def run_main_loop(rr, monkeypatch, out, state="playing", dies_at=1.0, hang_at=(), hang_s=0.3, hang_seconds=0.0,
                  stop_at=None, blocks=None, joints=None):
    """The end of main() and play_world() in a physics that stops at dies_at s of sim time, leaving the timeline in `state`, or whose
    updates with a number in hang_at take hang_s of real time: (how it left, exit code, calls of app.close). A signal comes in update number stop_at; `blocks`,
    "position" or "cleanup", does not return at the end. With `joints` (gives the joint names) it is the part from
    timeline.play() to the check of the joints instead."""
    body = body_of("play_world")
    ends = [n for n in body_of("main") if isinstance(n, ast.FunctionDef) and n.name in ("write_result", "leave", "hung", "finish")
            or ast.unparse(n).startswith("hang = ")]
    if joints:
        part = [n for n in body[first(body, "hang.start()"):first(body, "for b in bots:\n    join(b)") + 1] if not isinstance(n, ast.ImportFrom)]
    else:
        part = [*(body[first(body, f"def {f}()")] for f in ("over", "answer")), body[first(body, "hang.start()")], *body[first(body, "watch, dead"):]]
    closed, clock, left, updates = [], [0.0], [], [0]
    main, gone = threading.current_thread(), threading.Event()
    st = {"t": 0.0}

    def update():
        clock[0] += 0.02
        updates[0] += 1
        if updates[0] in hang_at and gone.wait(hang_s):
            raise Exit(*left)  # the process has ended
        if updates[0] == stop_at:
            ns["stop"].append(2)
        if st["t"] < dies_at:
            st["t"] += 0.02

    def end_part(name):
        if name == blocks:
            assert gone.wait(5)
            raise Exit(*left)
        return [0.0, 0.0, 0.0]

    def leave(how):
        def f(code=0):
            if threading.current_thread() is main:
                raise Exit(how, code)
            left[:] = how + " in a thread", code
            gone.set()
        return f

    monkeypatch.setattr(rr.os, "_exit", leave("os._exit"))
    monkeypatch.setattr(rr.sys, "exit", leave("sys.exit"))
    now = lambda: state if st["t"] >= dies_at else "playing"
    ns = vars(rr) | {
        "args": types.SimpleNamespace(seconds=60.0, out=str(out), render_hz=30, hang_seconds=hang_seconds,
                                      simulation_interfaces=False),
        "result": {"frames": 0}, "cleanup": [lambda: end_part("cleanup")], "st": st,
        "stop": [], "run": {"t0": None, "ask": None, "control": None}, "ask": None, "doors": [], "lifts": [], "people": [], "cam": None, "node": None, "position": lambda: end_part("position"),
        "robot": {"drive": {"left_joint": "l", "right_joint": "r", "wheel_radius": 0.1, "wheel_separation": 0.3}, "lidar": {}, "topics": {}},
        "sliding": False, "arm": None, "lift": None,
        "bots": [types.SimpleNamespace(tracked=types.SimpleNamespace(GetPath=lambda: "/World/Robot"), tilt=0.0, scan_s=0.0, nscan=0)],
        "get_physx_simulation_interface": lambda: None, "stage": None,
        "UsdUtils": types.SimpleNamespace(StageCache=types.SimpleNamespace(Get=lambda: types.SimpleNamespace(
            GetId=lambda s: types.SimpleNamespace(ToLongInt=lambda: 0)))),
        "Articulation": lambda path: types.SimpleNamespace(dof_names=joints()),
        "rclpy": types.SimpleNamespace(spin_once=lambda *a, **k: None),
        # HangWatch keeps the module's real clock
        "time": types.SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0], sleep=lambda s: None),
        "timeline": types.SimpleNamespace(play=lambda: None, is_playing=lambda: now() == "playing", is_stopped=lambda: now() == "stopped"),
        "app": types.SimpleNamespace(update=update, close=lambda: closed.append(1))}
    with pytest.raises(Exit) as e:
        world = ast.parse("def world(): pass\nworld()").body  # play_world() has a return
        world[0].body = part
        exec(compile(ast.Module([*ends, *world], []), str(PATH), "exec"), ns)  # noqa: S102
    assert left or not ns["hang"].on  # over: a late thread must not write the result again
    return (*e.value.args, len(closed))


@pytest.mark.parametrize("state", ["playing", "stopped"])
def test_main_leaves_with_code_3(rr, monkeypatch, tmp_path, capsys, state):
    """The sim time stands still, or PhysX has stopped the timeline."""
    out = tmp_path / "r.json"
    assert run_main_loop(rr, monkeypatch, out, state) == ("os._exit", 3, 0)  # app.close() would hide the code
    r = json.loads(out.read_text())
    assert f"physics stopped at sim time 1.00 s (timeline {state})" in r["error"] and 300 < r["frames"] < 400
    assert r["error"] in capsys.readouterr().err


@pytest.mark.parametrize(("state", "dies_at"), [("playing", 1e9), ("paused", 1.0)])
def test_main_ends_normally(rr, monkeypatch, tmp_path, state, dies_at):
    """Running, or paused from 1 s on: until --seconds, exit code 0."""
    out = tmp_path / "r.json"
    assert run_main_loop(rr, monkeypatch, out, state, dies_at) == ("sys.exit", 0, 1)
    assert "error" not in json.loads(out.read_text())


def test_main_hangs(rr, monkeypatch, tmp_path, capsys):
    out = tmp_path / "r.json"
    left = run_main_loop(rr, monkeypatch, out, dies_at=1e9, hang_at=(4,), hang_s=10, hang_seconds=0.2)
    assert left == ("os._exit in a thread", 3, 0)
    r = json.loads(out.read_text())
    assert "did not return for 0.2 s" in r["error"] and r["frames"] == 3 and r["error"] in capsys.readouterr().err


def test_main_hangs_and_cannot_write(rr, monkeypatch, tmp_path):
    """The exit code does not depend on --out."""
    left = run_main_loop(rr, monkeypatch, tmp_path / "none" / "r.json", dies_at=1e9, hang_at=(4,), hang_s=10, hang_seconds=0.2)
    assert left == ("os._exit in a thread", 3, 0)


@pytest.mark.parametrize("hang_seconds", [0.0, 5.0])
def test_main_slow_update(rr, monkeypatch, tmp_path, hang_seconds):
    """0 turns the check off; an update that returns in time is not a hang."""
    out = tmp_path / "r.json"
    assert run_main_loop(rr, monkeypatch, out, dies_at=1e9, hang_at=(4,), hang_seconds=hang_seconds) == ("sys.exit", 0, 1)
    assert "error" not in json.loads(out.read_text())


def test_main_runs_longer_than_hang_seconds(rr, monkeypatch, tmp_path):
    """--hang-seconds is for one update, not for the run: 1.2 s here."""
    left = run_main_loop(rr, monkeypatch, tmp_path / "r.json", dies_at=1e9, hang_at=range(1, 25), hang_s=0.05, hang_seconds=0.5)
    assert left == ("sys.exit", 0, 1)


def test_a_signal_during_the_stall(rr, monkeypatch, tmp_path):
    """Stopped by the user in the very update that would end the run: that is not an error."""
    out = tmp_path / "r.json"
    run_main_loop(rr, monkeypatch, out, "stopped")
    last = json.loads(out.read_text())["frames"]
    assert run_main_loop(rr, monkeypatch, out, "stopped", stop_at=last) == ("sys.exit", 0, 1)
    r = json.loads(out.read_text())
    assert r["frames"] == last and r["stopped_by_signal"] is True and "error" not in r


@pytest.mark.parametrize("blocks", ["position", "cleanup"])
@pytest.mark.parametrize(("state", "code"), [("stopped", 3), ("paused", 0)])
def test_the_end_blocks(rr, monkeypatch, tmp_path, blocks, state, code):
    """The exit code and the error of the run stay; a run without an error is not made one."""
    out = tmp_path / "r.json"
    monkeypatch.setattr(rr, "END_S", 0.2)
    assert run_main_loop(rr, monkeypatch, out, state, blocks=blocks) == ("os._exit in a thread", code, 0)
    r = json.loads(out.read_text())
    assert r["frames"] > 300 and ("physics stopped at sim time 1.00 s" in r["error"] if code else "error" not in r)


@pytest.mark.parametrize(("state", "code"), [("stopped", 3), ("paused", 1)])
def test_the_result_cannot_be_written(rr, monkeypatch, tmp_path, capsys, state, code):
    assert run_main_loop(rr, monkeypatch, tmp_path / "none" / "r.json", state) == ("os._exit", code, 0)
    assert "the result was not written" in capsys.readouterr().err


def test_the_first_update_hangs(rr, monkeypatch, tmp_path):
    left = run_main_loop(rr, monkeypatch, tmp_path / "r.json", hang_at=(1,), hang_s=2, hang_seconds=0.2, joints=lambda: ["l", "r"])
    assert left == ("os._exit in a thread", 3, 0)


def no_joints():
    raise RuntimeError("no physics view")


@pytest.mark.parametrize("joints", [no_joints, lambda: None, list])
@pytest.mark.parametrize(("state", "dies_at", "code"), [("stopped", 0.0, 3), ("stopped", 0.03, 3), ("playing", 0.0, 1)])
def test_the_first_update_fails(rr, monkeypatch, tmp_path, joints, state, dies_at, code):
    """PhysX stops the timeline in the first update (seen there or one update late): the joints cannot be read."""
    out = tmp_path / "r.json"
    assert run_main_loop(rr, monkeypatch, out, state, dies_at, joints=joints) == ("os._exit", code, 0)
    error = json.loads(out.read_text())["error"]
    assert "joints" in error and ("physics stopped in the first update" in error) is (code == 3)


def test_position_is_not_a_number():
    """A robot that blew up: JSON has no NaN, and the result is written with allow_nan=False."""
    body = body_of("play_world")
    m = types.SimpleNamespace(ExtractTranslation=lambda: (1.23456, math.nan, math.inf))
    usd = types.SimpleNamespace(XformCache=lambda t: types.SimpleNamespace(GetLocalToWorldTransform=lambda p: m))
    ns = {"UsdGeom": usd, "Usd": types.SimpleNamespace(TimeCode=types.SimpleNamespace(Default=lambda: 0)), "me": types.SimpleNamespace(body=None), "math": math}
    exec(compile(ast.Module([body[first(body, "def position(")]], []), str(PATH), "exec"), ns)  # noqa: S102
    assert ns["position"]() == [1.2346, None, None]
