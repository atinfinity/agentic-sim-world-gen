"""Isaac Sim with the ROS 2 bridge (scripts/isaac/ros_run.py) as a long-running process of its own.

One state file (<AGENTIC_SIM_WORLD_GEN_CACHE>/sim/state.json) and one process group: start returns after 2 s, status and stop
work from any later call or server (the MCP server may restart while the simulation runs). The environment is the
one of the generated launch file's `_sim` (tests/test_sim_run.py keeps both the same). Linux: a process is
alive when kill(pid, 0) works and /proc/<pid>/cmdline names ros_run.py (PID reuse, zombies); elsewhere kill only.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "isaac" / "ros_run.py"
ISAAC_ENV_DROP = ("ROS_DISTRO", "ROS_VERSION", "ROS_PYTHON_VERSION", "AMENT_PREFIX_PATH", "AMENT_CURRENT_PREFIX",
                  "COLCON_PREFIX_PATH", "CMAKE_PREFIX_PATH", "PYTHONPATH", "LD_LIBRARY_PATH",
                  "ROS_AUTOMATIC_DISCOVERY_RANGE", "ROS_LOCALHOST_ONLY")
ISAAC_ENV = {"OMNI_KIT_ACCEPT_EULA": "YES", "RMW_IMPLEMENTATION": "rmw_fastrtps_cpp", "FASTDDS_BUILTIN_TRANSPORTS": "UDPv4"}
SETTLE_S = 2.0  # a start that dies within this is an error
TERM_WAIT_S = 30.0  # SIGTERM -> SIGKILL (ros_run.py writes its JSON on SIGTERM)
# Isaac already gone, its group's leftovers (Kit's helpers): nothing to write, so the 5 s of agentic_sim_world_gen_ros bringup_stop
LEFTOVER_WAIT_S = 5.0
KEEP_LOGS = 5
_procs: dict[int, subprocess.Popen] = {}  # children of this process: poll() reaps them


def _root() -> Path:
    return Path(os.environ.get("AGENTIC_SIM_WORLD_GEN_CACHE", "~/.cache/agentic-sim-world-gen")).expanduser() / "sim"


def jazzy_lib(isaac_python: str | Path) -> str:
    """The Jazzy libraries bundled with the pip Isaac Sim whose python this is (<venv>/bin/python); "" if none."""
    venv = Path(isaac_python).parent.parent
    for lib in sorted(venv.glob("lib/python3.*/site-packages/isaacsim/exts/isaacsim.ros2.core/jazzy/lib")):
        return str(lib)
    return ""


def build_env(isaac_python: str | Path, domain_id: int | None = None) -> tuple[dict[str, str], list[str]]:
    env = {k: v for k, v in os.environ.items() if k not in ISAAC_ENV_DROP}
    env.update(ISAAC_ENV)
    warnings = []
    if lib := jazzy_lib(isaac_python):
        env["LD_LIBRARY_PATH"] = lib
    else:
        warnings.append(f"no Jazzy libraries found next to {isaac_python} (<venv>/lib/python3.*/site-packages/isaacsim/"
                        "exts/isaacsim.ros2.core/jazzy/lib); the ROS 2 bridge may not enable (exit code 2). "
                        "Use the python of a venv with the pip package isaacsim (ISAACSIM_PYTHON).")
    if domain_id is not None:
        env["ROS_DOMAIN_ID"] = str(domain_id)
    return env, warnings


def _alive(pid: int) -> bool:
    if (p := _procs.get(pid)) is not None:
        return p.poll() is None
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    cmdline = Path(f"/proc/{pid}/cmdline")
    if cmdline.parent.exists():
        try:
            return SCRIPT.name.encode() in cmdline.read_bytes()  # a zombie has an empty cmdline
        except OSError:
            return False
    return True


def _state() -> dict[str, Any] | None:
    try:
        return json.loads((_root() / "state.json").read_text())
    except (OSError, ValueError):
        return None


def _write_state(st: dict[str, Any]) -> None:
    root = _root()
    tmp = root / "state.json.tmp"
    tmp.write_text(json.dumps(st, indent=1))
    os.replace(tmp, root / "state.json")


def _tail(path: str | Path, n: int = 20) -> list[str]:
    try:
        return Path(path).read_text(errors="replace").splitlines()[-n:]
    except OSError:
        return []


def _result(st: dict[str, Any]) -> Any:
    try:
        return json.loads(Path(st["out"]).read_text())
    except (OSError, ValueError, KeyError):
        return None


def _view(st: dict[str, Any], alive: bool) -> dict[str, Any]:
    r: dict[str, Any] = {"ok": True, "state": "running" if alive else "exited", "pid": st["pid"], "scene": st["scene"],
                         "log": st["log"], "log_tail": _tail(st["log"]), "started": st["started"],
                         "domain_id": st.get("domain_id")}
    if res := _result(st):
        r["result"] = res
    if (p := _procs.get(st["pid"])) is not None and p.poll() is not None:
        r["exit_code"] = p.returncode
    return r


def status() -> dict[str, Any]:
    st = _state()
    if st is None:
        return {"ok": True, "state": "none", "summary": "no simulation was started (sim_start)"}
    return _view(st, _alive(st["pid"]))


def start(scene_dir: str | Path, seconds: float = 0, domain_id: int | None = None) -> dict[str, Any]:
    from agentic_sim_world_gen import isaac_worker
    from agentic_sim_world_gen.service import isaac as _isaac

    scene = Path(scene_dir).expanduser().absolute()
    if scene.is_file():
        scene = scene.parent
    if (st := _state()) is not None and _alive(st["pid"]):
        if st["scene"] == str(scene):
            return {**_view(st, True), "already_running": True}
        return {"ok": False, "error": f"a simulation of {st['scene']} is running (pid {st['pid']}); run sim_stop first"}
    if st is not None:  # the last Isaac exited without sim_stop: end what is left of its group before its state goes
        _stop_leftovers(st)
        _procs.pop(st["pid"], None)
    py = _isaac.isaac_python()
    if py is None:
        return {"ok": False, "error": "Isaac Sim not found (set ISAACSIM_PYTHON to the python of a venv with the pip "
                                      "package isaacsim, or ISAACSIM_PATH to the folder with python.sh)"}
    usd = scene / "ros" / "robot.usda"
    if not usd.exists():
        return {"ok": False, "error": f"{usd} not found: run add_robot (after nav_map) first"}
    isaac_worker.free_gpu()  # the idle worker's Kit holds GPU memory the simulation needs
    env, warnings = build_env(py, domain_id)
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    for old in sorted(root.glob("sim-*.log"))[:-(KEEP_LOGS - 1)]:  # the new log makes KEEP_LOGS
        old.unlink(missing_ok=True)
        old.with_suffix(".json").unlink(missing_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log, out = root / f"sim-{stamp}.log", root / f"sim-{stamp}.json"
    cmd = [str(py), str(SCRIPT), str(usd), "--seconds", str(seconds), "--out", str(out)]
    with open(log, "w") as lf:
        proc = subprocess.Popen(cmd, env=env, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)
    try:
        proc.wait(timeout=SETTLE_S)
    except subprocess.TimeoutExpired:
        pass
    if proc.poll() is not None:
        return {"ok": False, "error": f"Isaac Sim exited with code {proc.returncode} right after the start",
                "log": str(log), "log_tail": _tail(log)}
    _procs[proc.pid] = proc
    st = {"pid": proc.pid, "pgid": os.getpgid(proc.pid), "scene": str(scene), "cmd": cmd, "log": str(log),
          "out": str(out), "started": datetime.now().isoformat(timespec="seconds"), "domain_id": domain_id}
    _write_state(st)
    r = {**_view(st, True), "already_running": False}
    if warnings:
        r["warnings"] = warnings
    return r


def _wait_dead(pid: int, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return not _alive(pid)


def _group_alive(pgid: int) -> bool:
    """A process of the group is still there (as agentic_sim_world_gen_ros procs.group_alive)."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _leftover_group(pgid: int) -> bool:
    """The group of an Isaac whose leader (pid == pgid) has exited may be signalled: not this process's own group,
    and no process holds the number pgid (the kernel does not reuse it while the group has members; once a process
    holds it, the old group is empty). As agentic_sim_world_gen_ros procs.leftover_group."""
    if pgid <= 1 or pgid == os.getpgrp():
        return False
    try:
        os.kill(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _stop_leftovers(st: dict[str, Any]) -> bool:
    """SIGTERM to the group of an Isaac that has exited, SIGKILL after LEFTOVER_WAIT_S. True when SIGKILL was sent."""
    pgid = st.get("pgid")
    if not pgid or not _leftover_group(pgid):
        return False
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return False
    end = time.monotonic() + LEFTOVER_WAIT_S
    while time.monotonic() < end and _group_alive(pgid):
        time.sleep(0.1)
    if not _group_alive(pgid):
        return False
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    return True


def stop() -> dict[str, Any]:
    st = _state()
    if st is None:
        return {"ok": True, "state": "none", "summary": "no simulation was started"}
    alive = _alive(st["pid"])
    killed = False
    if alive:
        try:
            os.killpg(st["pgid"], signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        if not _wait_dead(st["pid"], TERM_WAIT_S):
            killed = True
            try:
                os.killpg(st["pgid"], signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            _wait_dead(st["pid"], 5)
        try:  # leftovers of the group (children that outlived Isaac), as agentic_sim_world_gen_ros procs.stop does
            os.killpg(st["pgid"], signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    else:  # Isaac's python is gone, Kit's helpers may still run
        killed = _stop_leftovers(st)
    r = _view(st, False)
    r["stopped"] = alive  # false: it had exited before
    if killed:
        r["killed"] = True
    _procs.pop(st["pid"], None)
    (_root() / "state.json").unlink(missing_ok=True)
    return r
