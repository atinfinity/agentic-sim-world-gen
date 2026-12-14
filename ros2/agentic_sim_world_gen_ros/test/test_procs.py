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
    with pytest.raises(OutputsError, match="ros2-package"):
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


def test_start_package_not_installed(env, monkeypatch):
    monkeypatch.setattr(procs, "package_installed", lambda name: False)
    with pytest.raises(OutputsError, match="colcon build"):
        procs.start("/x", "w_pkg", {})
