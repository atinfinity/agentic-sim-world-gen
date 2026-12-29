import json
import os
import stat
import threading
import time

import pytest
from agentic_sim_world_gen_ros import bag
from agentic_sim_world_gen_ros.outputs import OutputsError

# A fake `ros2`: records argv; on SIGINT it writes <-o dir>/metadata.yaml and an .mcap, like a clean close.
FAKE = r"""#!/bin/bash
printf '%s\n' "$@" > "$FAKE_ROS2_ARGV"
out=""
while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done
if [ -n "$FAKE_EXIT" ]; then echo "plugin missing"; exit "$FAKE_EXIT"; fi
mkdir -p "$out"
if [ -n "$FAKE_IGNORE_INT" ]; then trap '' INT; else trap 'echo "mcap" > "$out/x_0.mcap"; echo "x: 1" > "$out/metadata.yaml"; exit 0' INT; fi
exec_sleep() { while true; do sleep 0.1; done; }
exec_sleep
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    b = tmp_path / "bin"
    b.mkdir()
    r = b / "ros2"
    r.write_text(FAKE)
    r.chmod(r.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_ROS2_ARGV", str(tmp_path / "argv"))
    monkeypatch.setattr(bag, "START_WAIT_S", 0.3)
    monkeypatch.setattr(bag, "SIGINT_WAIT_S", 1.0)
    monkeypatch.setattr(bag, "TERM_WAIT_S", 1.0)
    scene = tmp_path / "scene"
    scene.mkdir()
    return scene


def test_topics_for_uses_robot_scan(tmp_path):
    assert bag.topics_for(tmp_path)[-1] == "/scan"
    (tmp_path / "ros").mkdir()
    (tmp_path / "ros" / "robot.json").write_text(json.dumps({"topics": {"scan": "/lidar"}}))
    t = bag.topics_for(tmp_path)
    assert t[-1] == "/lidar" and "/odom" in t and "/tf_static" in t and "/scan" not in t
    with pytest.raises(OutputsError, match="no camera"):
        bag.topics_for(tmp_path, camera=True)
    (tmp_path / "ros" / "robot.json").write_text(json.dumps(
        {"topics": {"scan": "/lidar", "camera_image": "/camera/image_raw", "camera_depth": "/camera/depth/image_raw"}}))
    assert bag.topics_for(tmp_path)[-1] == "/lidar"
    assert bag.topics_for(tmp_path, camera=True)[-3:] == ["/lidar", "/camera/image_raw", "/camera/depth/image_raw"]


def test_start_stop_writes_closed_bag(env, tmp_path):
    rec = bag.Recorder(env).start()
    assert (env / "nav2_eval" / "bag.pid").is_file()
    argv = (tmp_path / "argv").read_text().split()
    assert argv[:4] == ["bag", "record", "-s", "mcap"]
    assert "--use-sim-time" not in argv and "/amcl_pose" in argv
    out = rec.stop()
    assert out["ok"] and out["how"] == "sigint"
    assert (env / "nav2_eval" / "bag" / "metadata.yaml").is_file()
    assert not (env / "nav2_eval" / "bag.pid").exists()
    assert rec.stop()["how"] == "none"  # idempotent


def test_start_replaces_old_bag(env):
    old = env / "nav2_eval" / "bag"
    old.mkdir(parents=True)
    (old / "stale.txt").write_text("x")
    rec = bag.Recorder(env).start()
    try:
        assert not (old / "stale.txt").exists()
    finally:
        rec.stop()


def test_recorder_exiting_at_once_is_error(env, monkeypatch):
    monkeypatch.setenv("FAKE_EXIT", "3")
    with pytest.raises(OutputsError, match="code 3.*plugin missing"):
        bag.Recorder(env).start()
    assert not (env / "nav2_eval" / "bag.pid").exists()


def test_sigint_ignored_falls_back_to_sigterm(env, monkeypatch):
    monkeypatch.setenv("FAKE_IGNORE_INT", "1")
    rec = bag.Recorder(env).start()
    out = rec.stop()
    assert out["how"] in ("sigterm", "sigkill")
    assert not out["ok"] and "metadata.yaml" in out["problem"] and "bag.log tail" in out["problem"]


def test_stop_leftover_kills_recorder_of_dead_server(env):
    rec = bag.Recorder(env).start()
    pid, proc = rec.proc.pid, rec.proc
    rec.proc = None  # the server that started it is gone; only bag.pid is left
    threading.Thread(target=proc.wait, daemon=True).start()  # reaps the child, as init would
    assert bag.stop_leftover(env) == "sigint"
    time.sleep(0.2)
    assert not bag._group_alive(pid)
    assert not (env / "nav2_eval" / "bag.pid").exists()
    assert bag.stop_leftover(env) is None


def test_stop_leftover_ignores_garbage_pid_file(env):
    (env / "nav2_eval").mkdir()
    (env / "nav2_eval" / "bag.pid").write_text("not json")
    assert bag.stop_leftover(env) is None
    assert not (env / "nav2_eval" / "bag.pid").exists()


def test_a_folder_of_the_caller_is_never_replaced(env, tmp_path):
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "keep").write_text("x")
    with pytest.raises(OutputsError, match="exists already"):
        bag.Recorder(env, path=mine).start()
    assert (mine / "keep").is_file()
