import json
import os
import stat
import sys

import pytest
from agentic_sim_world_gen_ros import outputs, procs
from agentic_sim_world_gen_ros.outputs import OutputsError


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A fake `ros2` on PATH that records its argv and sleeps; AGENTIC_SIM_WORLD_GEN_CACHE under tmp_path."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ros2 = bin_dir / "ros2"
    ros2.write_text(
        '#!/bin/bash\nprintf \'%s\\n\' "$@" > "$FAKE_ROS2_ARGV"\nenv > "$FAKE_ROS2_ARGV.env"\n'
        'exec -a "ros2 $*" sleep 600\n'
    )
    ros2.chmod(ros2.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_ROS2_ARGV", str(tmp_path / "argv"))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(procs, "START_WAIT_S", 0.5)
    monkeypatch.setattr(procs, "package_installed", lambda name: True)
    yield tmp_path
    st = procs.read_state()
    if st:
        procs._signal_group(st["pgid"], 9)
    procs._popens.clear()


def test_ros2_package(tmp_path):
    scene = tmp_path / "s"
    (scene / "ros2_pkg" / "w_pkg").mkdir(parents=True)
    with pytest.raises(OutputsError, match="ros2-pkg"):
        outputs.ros2_package(str(scene))
    (scene / "ros2_pkg" / "w_pkg" / "agentic_sim_world_gen.json").write_text(json.dumps({"name": "w_pkg"}))
    out = outputs.ros2_package(str(scene))
    assert out["name"] == "w_pkg" and out["path"].endswith("ros2_pkg/w_pkg")


@pytest.mark.skipif(sys.platform == "win32", reason="posix only")
def test_start_status_stop(env):
    args = {"sim": "false", "nav2": "false", "scene_dir": "/x"}
    out = procs.start("/x", "w_pkg", args, domain_id=7)
    assert out["ok"] and not out["already_running"] and out["state"] == "running"
    assert out["domain_id"] == "7"
    argv = (env / "argv").read_text().split("\n")[:-1]
    assert argv == ["launch", "w_pkg", "bringup.launch.py", "sim:=false", "nav2:=false", "scene_dir:=/x"]
    assert "ROS_DOMAIN_ID=7" in (env / "argv.env").read_text().splitlines()

    st = procs.status()
    assert st["state"] == "running" and st["pid"] == out["pid"]
    # from another process (no Popen kept): kill(pid, 0) and /proc cmdline
    kept = dict(procs._popens)
    procs._popens.clear()
    assert procs.status()["state"] == "running"
    procs._popens.update(kept)

    again = procs.start("/x", "w_pkg", args)
    assert again["already_running"] is True and again["pid"] == out["pid"]
    with pytest.raises(OutputsError, match="bringup_stop"):
        procs.start("/y", "w_pkg", args)

    res = procs.stop()
    assert res["ok"] and res["state"] == "stopped"
    assert procs.status()["state"] == "none"
    assert not procs.is_alive(out["pid"])
    assert procs.stop() == {"ok": True, "state": "none"}


def test_stale_state_is_exited(env):
    procs.state_dir().mkdir(parents=True)
    procs._write_state({"pid": 2**22 + 12345, "pgid": 2**22 + 12345, "scene": "/x", "log": None})
    assert procs.status()["state"] == "exited"
    assert procs.stop()["state"] == "exited"
    assert procs.read_state() is None


def test_start_fails_fast_with_log_tail(env, tmp_path):
    ros2 = tmp_path / "bin" / "ros2"
    ros2.write_text("#!/bin/bash\necho boom >&2\nexit 3\n")
    with pytest.raises(OutputsError, match="boom"):
        procs.start("/x", "w_pkg", {})
    assert procs.read_state() is None


def test_ctrl_c_while_starting_leaves_a_state_to_stop(env, monkeypatch):
    def interrupted(_):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(procs.time, "sleep", interrupted)
        with pytest.raises(KeyboardInterrupt):
            procs.start("/x", "w_pkg", {})
    pid = procs.read_state()["pid"]
    assert procs.stop()["state"] == "stopped" and not procs.is_alive(pid)


@pytest.mark.skipif(sys.platform == "win32", reason="posix only")
def test_stop_kills_a_child_that_ignores_the_signals(env, monkeypatch):
    """Isaac Sim while it starts: the launch ends on SIGINT, its child goes on through SIGTERM."""
    (env / "bin" / "ros2").write_text(
        '#!/bin/bash\n(trap "" INT TERM; exec sleep 600) &\necho $! > "$FAKE_ROS2_ARGV"\nexec -a "ros2 $*" sleep 600\n')
    real = procs._stop_group
    monkeypatch.setattr(procs, "_stop_group", lambda pgid: real(pgid, 0.5))
    procs.start("/x", "w_pkg", {})
    child = int((env / "argv").read_text())
    res = procs.stop()
    assert (res["state"], res["how"], res["stopped_leftovers"]) == ("stopped", "sigint", "sigkill")
    assert procs._wait_gone(child, 2)


def test_start_package_not_installed(env, monkeypatch):
    monkeypatch.setattr(procs, "package_installed", lambda name: False)
    with pytest.raises(OutputsError, match="colcon build"):
        procs.start("/x", "w_pkg", {})


def _orphaned_group():
    """A process group whose leader (the launch) has exited while its child (like Isaac's python) still runs."""
    import subprocess

    leader = subprocess.Popen(["/bin/sh", "-c", "sleep 600 & echo $!"], stdout=subprocess.PIPE, start_new_session=True)
    child = int(leader.stdout.readline())
    leader.wait()
    leader.stdout.close()
    return leader.pid, child


@pytest.mark.skipif(sys.platform == "win32", reason="posix only")
def test_stop_after_the_launch_exited_stops_its_children(env):
    pid, child = _orphaned_group()
    procs.state_dir().mkdir(parents=True, exist_ok=True)
    procs._write_state({"pid": pid, "pgid": pid, "scene": "/x", "log": None})
    assert not procs.is_alive(pid) and procs.group_alive(pid)
    res = procs.stop()
    assert res["state"] == "exited" and res["stopped_leftovers"] == "sigterm"
    assert not procs.group_alive(pid) and procs.read_state() is None
    try:
        os.kill(child, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    assert not alive



@pytest.mark.skipif(sys.platform == "win32", reason="posix only")
def test_start_after_the_launch_exited_stops_its_children_first(env):
    """The launch ended without bringup_stop and a child runs on in its group: start ends it before the state that
    holds the group's number is written over (no second Isaac Sim next to the first)."""
    pid, child = _orphaned_group()
    procs.state_dir().mkdir(parents=True, exist_ok=True)
    procs._write_state({"pid": pid, "pgid": pid, "scene": "/x", "log": None})
    out = procs.start("/x", "w_pkg", {"sim": "false"})
    assert out["ok"] and not out["already_running"] and out["pid"] != pid
    assert out["stopped_leftovers"] == "sigterm"
    assert not procs.group_alive(pid)
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)

@pytest.mark.skipif(sys.platform == "win32", reason="posix only")
def test_stop_leaves_our_own_group_and_a_reused_number_alone(env, monkeypatch):
    """A stale state.json: the launch's number is now this server's group, or held by another process."""
    assert not procs.leftover_group(os.getpgrp()) and not procs.leftover_group(os.getpid())
    pid, _child = _orphaned_group()
    assert procs.leftover_group(pid)
    sent = []
    monkeypatch.setattr(procs, "_signal_group", lambda g, sig: sent.append((g, sig)))
    procs.state_dir().mkdir(parents=True, exist_ok=True)
    for pgid in (os.getpgrp(), os.getpid()):
        procs._write_state({"pid": pid, "pgid": pgid, "scene": "/x", "log": None})
        res = procs.stop()
        assert res["state"] == "exited" and "stopped_leftovers" not in res and procs.read_state() is None
    assert sent == []
    os.killpg(pid, 9)
