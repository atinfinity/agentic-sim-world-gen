"""sim_start / sim_status / sim_stop: the process handling with a fake Isaac python, no Isaac Sim."""

import ast
import json
import os
import re
import stat
from pathlib import Path

import pytest

from agentic_sim_world_gen import ros2_pkg, sim_run

FAKE = """#!/bin/sh
# records argv and the environment, writes the --out JSON on SIGTERM like ros_run.py
OUT=""
prev=""
for a in "$@"; do
  if [ "$prev" = "--out" ]; then OUT="$a"; fi
  prev="$a"
done
echo "argv: $@"
env > "$(dirname "$OUT")/env.txt"
trap 'echo "{\\"frames\\": 7}" > "$OUT"; exit 0' TERM
while true; do sleep 0.1; done
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    py = tmp_path / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text(FAKE)
    py.chmod(py.stat().st_mode | stat.S_IEXEC)
    lib = tmp_path / "venv" / "lib" / "python3.12" / "site-packages" / "isaacsim" / "exts" / "isaacsim.ros2.core" / "jazzy" / "lib"
    lib.mkdir(parents=True)
    monkeypatch.setenv("ISAACSIM_PYTHON", str(py))
    monkeypatch.setenv("LD_LIBRARY_PATH", "/should/be/dropped")
    monkeypatch.setenv("ROS_DISTRO", "jazzy")
    monkeypatch.setattr(sim_run, "SETTLE_S", 0.5)
    monkeypatch.setattr(sim_run, "TERM_WAIT_S", 5)
    scenes = []
    for n in ("a", "b"):
        d = tmp_path / n
        (d / "ros").mkdir(parents=True)
        (d / "ros" / "robot.usda").write_text("#usda 1.0\n")
        scenes.append(d)
    yield scenes, lib
    st = sim_run._state()
    if st and sim_run._alive(st["pid"]):
        sim_run.stop()


def test_lifecycle(env):
    (a, b), lib = env
    assert sim_run.status()["state"] == "none"
    assert sim_run.stop() == {"ok": True, "state": "none", "summary": "no simulation was started"}
    r = sim_run.start(a, domain_id=45)
    assert r["ok"] and r["state"] == "running" and r["already_running"] is False and not r.get("warnings"), r
    pid = r["pid"]
    root = Path(os.environ["AGENTIC_SIM_WORLD_GEN_CACHE"]) / "sim"
    assert sorted(json.loads((root / "state.json").read_text())) == [
        "cmd", "domain_id", "log", "out", "pgid", "pid", "scene", "started"]
    seen = (root / "env.txt").read_text()
    assert f"LD_LIBRARY_PATH={lib}\n" in seen and "ROS_DISTRO" not in seen and "ROS_DOMAIN_ID=45\n" in seen
    assert "RMW_IMPLEMENTATION=rmw_fastrtps_cpp\n" in seen and "OMNI_KIT_ACCEPT_EULA=YES\n" in seen
    assert "FASTDDS_BUILTIN_TRANSPORTS=UDPv4\n" in seen and "ROS_LOCALHOST_ONLY" not in seen
    s = sim_run.status()
    assert s["state"] == "running" and s["pid"] == pid and any("ros_run.py" in x for x in s["log_tail"])
    again = sim_run.start(a)
    assert again["already_running"] is True and again["pid"] == pid
    other = sim_run.start(b)
    assert not other["ok"] and "sim_stop" in other["error"]
    r = sim_run.stop()
    assert r["ok"] and r["stopped"] and r["state"] == "exited" and r["result"] == {"frames": 7}, r
    assert not sim_run._alive(pid) and not (root / "state.json").exists()
    assert sim_run.stop()["state"] == "none"
    assert sim_run.status()["state"] == "none"


@pytest.mark.skipif(not Path("/proc/self").exists(), reason="without /proc a child of this process stays a zombie until reaped")
def test_other_process_view(env):
    """A later server (no Popen kept) sees the same process, and a dead pid as exited."""
    (a, _), _ = env
    assert sim_run.start(a)["ok"]
    sim_run._procs.clear()  # as if the server restarted
    assert sim_run.status()["state"] == "running"
    assert sim_run.stop()["stopped"] is True


def test_dead_pid_is_exited(env):
    (a, _), _ = env
    r = sim_run.start(a)
    assert sim_run.stop()["ok"]
    r["out"] = str(Path(r["log"]).with_suffix(".json"))
    state = {"pid": 2 ** 22 + 5, "pgid": 1, "scene": str(a), "cmd": [], "log": r["log"], "out": r["out"],
             "started": "x", "domain_id": None}
    sim_run._write_state(state)
    s = sim_run.status()
    assert s["state"] == "exited" and s["scene"] == str(a)
    assert sim_run.start(a)["ok"]  # an old state is overwritten


def test_errors(env, tmp_path, monkeypatch):
    (a, _), _ = env
    empty = tmp_path / "empty"
    empty.mkdir()
    r = sim_run.start(empty)
    assert not r["ok"] and "add_robot" in r["error"]
    monkeypatch.delenv("ISAACSIM_PYTHON")
    monkeypatch.setenv("ISAACSIM_PATH", str(tmp_path / "nowhere"))
    assert "Isaac Sim not found" in sim_run.start(a)["error"]


def test_dies_at_once(env, monkeypatch):
    (a, _), _ = env
    py = Path(os.environ["ISAACSIM_PYTHON"])
    py.write_text("#!/bin/sh\necho boom\nexit 3\n")
    r = sim_run.start(a)
    assert not r["ok"] and "code 3" in r["error"] and "boom" in r["log_tail"]
    assert sim_run._state() is None


def test_no_jazzy_lib_warns_but_starts(env, tmp_path):
    (a, _), _lib = env
    import shutil
    shutil.rmtree(tmp_path / "venv" / "lib")
    r = sim_run.start(a)
    assert r["ok"] and r["warnings"] and "Jazzy" in r["warnings"][0]


def test_old_logs_are_removed(env):
    (a, _), _ = env
    root = Path(os.environ["AGENTIC_SIM_WORLD_GEN_CACHE"]) / "sim"
    root.mkdir(parents=True)
    for i in range(8):
        (root / f"sim-2020010{i}-000000.log").write_text("x")
    assert sim_run.start(a)["ok"]
    assert len(list(root.glob("sim-*.log"))) == sim_run.KEEP_LOGS


def test_env_matches_launch_template():
    """The environment is the one of the generated launch.py's _sim."""
    robot = {"pose": {"x": 0, "y": 0, "yaw_deg": 0}, "frames": {"odom": "odom", "base_link": "base_link"},
             "topics": {"scan": "/scan"}}
    text = ros2_pkg.launch_py("pkg", robot, "/s")
    drop = next(ast.literal_eval(n.value) for n in ast.parse(text).body
                if isinstance(n, ast.Assign) and n.targets[0].id == "ISAAC_ENV_DROP")
    assert tuple(drop) == sim_run.ISAAC_ENV_DROP
    m = re.search(r"env\.update\((.*)\)", text)
    assert dict(re.findall(r'(\w+)="([^"]*)"', m.group(1))) == sim_run.ISAAC_ENV


@pytest.mark.skipif(not Path("/proc/self").exists(), reason="needs /proc to see the process group")
def test_stop_leaves_no_group(env, tmp_path):
    """A child the fake Isaac started (like Kit's helpers) is gone after sim_stop: the whole group is signalled."""
    (a, _), _ = env
    py = Path(os.environ["ISAACSIM_PYTHON"])
    py.write_text(FAKE.replace("echo \"argv: $@\"", "echo \"argv: $@\"\nsleep 60 &"))
    r = sim_run.start(a)
    pgid = r["pid"]
    assert sim_run.stop()["stopped"]
    left = [p for p in Path("/proc").iterdir() if p.name.isdigit() and _pgid(p) == pgid and _state(p) != "Z"]
    assert left == []


def _pgid(p: Path) -> int | None:
    try:
        return int((p / "stat").read_text().rsplit(")", 1)[1].split()[2])
    except (OSError, IndexError, ValueError):
        return None


def _state(p: Path) -> str:
    try:
        return (p / "stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return "?"


def test_stop_after_isaac_exited_stops_its_children(env, tmp_path):
    """Isaac's python is gone, but a child of its group (like Kit's helpers) runs on: sim_stop still ends it."""
    import subprocess

    leader = subprocess.Popen(["/bin/sh", "-c", "sleep 600 & echo $!"], stdout=subprocess.PIPE, start_new_session=True)
    child = int(leader.stdout.readline())
    leader.wait()
    leader.stdout.close()
    sim_run._root().mkdir(parents=True, exist_ok=True)
    sim_run._write_state({"pid": leader.pid, "pgid": leader.pid, "scene": str(tmp_path), "log": str(tmp_path / "x.log"),
                          "out": str(tmp_path / "out.json"), "started": "now", "domain_id": None})
    r = sim_run.stop()
    assert r["stopped"] is False and sim_run._state() is None
    assert not sim_run._group_alive(leader.pid)
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)


def test_leftover_group_is_never_our_own_or_a_number_in_use(tmp_path):
    """A stale state must not make sim_stop signal this process's group or a group whose number a process holds."""
    assert not sim_run._leftover_group(os.getpgrp())
    assert not sim_run._leftover_group(os.getpid())  # a live process holds the number: not Isaac's group any more
    assert not sim_run._leftover_group(1)


def test_start_after_isaac_exited_stops_its_children_first(env):
    """Isaac exited without sim_stop, a child of its group runs on: the next sim_start ends it before the state
    that holds the group's number is written over (no second Isaac next to the first one's helpers)."""
    import subprocess

    (a, _b), _lib = env
    leader = subprocess.Popen(["/bin/sh", "-c", "sleep 600 & echo $!"], stdout=subprocess.PIPE, start_new_session=True)
    child = int(leader.stdout.readline())
    leader.wait()
    leader.stdout.close()
    sim_run._root().mkdir(parents=True, exist_ok=True)
    sim_run._write_state({"pid": leader.pid, "pgid": leader.pid, "scene": str(a), "log": str(a / "x.log"),
                          "out": str(a / "out.json"), "started": "now", "domain_id": None})
    r = sim_run.start(a)
    assert r["ok"] and r["already_running"] is False and r["pid"] != leader.pid, r
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)
