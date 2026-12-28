"""Run `ros2 launch <pkg> bringup.launch.py` as one long-lived process tracked by a state file.

Standard library only (ament_index_python is imported lazily). The state lives in
$AGENTIC_SIM_WORLD_GEN_CACHE (default ~/.cache/agentic-sim-world-gen)/ros_bringup/state.json so a restarted MCP server can still
find, report and stop the launch. One bringup at a time.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .outputs import OutputsError

KIND = "ros_bringup"
SCRIPT = "bringup.launch.py"
KEEP_LOGS = 5
START_WAIT_S = 2.0
LOG_TAIL_LINES = 20

_popens: dict[int, subprocess.Popen] = {}


def state_dir() -> Path:
    base = os.environ.get("AGENTIC_SIM_WORLD_GEN_CACHE") or "~/.cache/agentic-sim-world-gen"
    return Path(base).expanduser() / KIND


def _state_path() -> Path:
    return state_dir() / "state.json"


def read_state() -> dict[str, Any] | None:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("pid"), int) else None


def _write_state(state: dict[str, Any]) -> None:
    state_dir().mkdir(parents=True, exist_ok=True)
    tmp = _state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(tmp, _state_path())


def _clear_state() -> None:
    try:
        _state_path().unlink()
    except FileNotFoundError:
        pass


def is_alive(pid: int) -> bool:
    """Same process: Popen.poll(). Otherwise kill(pid, 0) plus, on Linux, the script name in /proc cmdline."""
    p = _popens.get(pid)
    if p is not None:
        return p.poll() is None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    cmdline = Path(f"/proc/{pid}/cmdline")
    if sys.platform.startswith("linux") and cmdline.exists():
        try:
            raw = cmdline.read_bytes()
        except OSError:
            return False
        if SCRIPT.encode() not in raw:
            return False  # PID reused, or a zombie (empty cmdline)
    return True


def log_tail(path: str | None, lines: int = LOG_TAIL_LINES) -> str:
    if not path:
        return ""
    try:
        return "\n".join(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def _prune_logs() -> None:
    logs = sorted(state_dir().glob(f"{KIND}-*.log"))
    for old in logs[: max(0, len(logs) - (KEEP_LOGS - 1))]:
        try:
            old.unlink()
        except OSError:
            pass


def package_installed(name: str) -> bool:
    try:
        from ament_index_python.packages import PackageNotFoundError, get_package_share_directory
    except ImportError:
        return False
    try:
        get_package_share_directory(name)
    except PackageNotFoundError:
        return False
    return True


def status() -> dict[str, Any]:
    st = read_state()
    if st is None:
        return {"state": "none", "pid": None, "scene": None, "log": None, "log_tail": ""}
    alive = is_alive(st["pid"])
    out: dict[str, Any] = {
        "state": "running" if alive else "exited",
        "pid": st["pid"],
        "scene": st.get("scene"),
        "log": st.get("log"),
        "log_tail": log_tail(st.get("log")),
        "started": st.get("started"),
        "domain_id": st.get("domain_id"),
    }
    p = _popens.get(st["pid"])
    if p is not None and p.poll() is not None:
        out["returncode"] = p.returncode
    return out


def start(scene: str, package: str, args: dict[str, str], domain_id: int | None = None) -> dict[str, Any]:
    cur = status()
    if cur["state"] == "running":
        if cur["scene"] == scene:
            return {"ok": True, "already_running": True, **cur}
        raise OutputsError(f"bringup already running for {cur['scene']}: run bringup_stop first")
    left = None
    if cur["state"] == "exited" and (old := read_state()) is not None:
        # the last launch ended without bringup_stop: its children (Isaac's python, Nav2) may still run in its group,
        # and the state written below would lose that group's number
        left = _stop_group(old.get("pgid") or old["pid"])
        _popens.pop(old["pid"], None)
    if not package_installed(package):
        raise OutputsError(
            f"package {package} is not installed: colcon build the scene's ros2_pkg folder and source install/setup.bash "
            "in the environment that runs this server"
        )
    state_dir().mkdir(parents=True, exist_ok=True)
    _prune_logs()
    log = state_dir() / f"{KIND}-{datetime.now():%Y%m%d-%H%M%S}.log"
    cmd = ["ros2", "launch", package, SCRIPT, *[f"{k}:={v}" for k, v in args.items()]]
    env = dict(os.environ)
    if domain_id is not None:
        env["ROS_DOMAIN_ID"] = str(domain_id)
    with open(log, "wb") as lf:
        try:
            proc = subprocess.Popen(
                cmd, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, env=env
            )
        except OSError as e:
            raise OutputsError(f"cannot run ros2 ({e}): source /opt/ros/<distro>/setup.bash before starting the server") from None
    _popens[proc.pid] = proc
    # before the wait: a Ctrl-C during it must leave stop() something to find
    _write_state(
        {
            "pid": proc.pid,
            "pgid": proc.pid,  # start_new_session
            "scene": scene,
            "cmd": cmd,
            "log": str(log),
            "out": None,
            "started": datetime.now().isoformat(timespec="seconds"),
            "domain_id": env.get("ROS_DOMAIN_ID"),
        }
    )
    time.sleep(START_WAIT_S)
    if proc.poll() is not None:
        _stop_group(proc.pid)
        _clear_state()
        _popens.pop(proc.pid, None)
        raise OutputsError(f"ros2 launch exited with code {proc.returncode}; log {log}:\n{log_tail(str(log))}")
    out = {"ok": True, "already_running": False, **status(), "cmd": cmd}
    if left:
        out["stopped_leftovers"] = left
    return out


def _wait_gone(pid: int, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not is_alive(pid):
            return True
        time.sleep(0.2)
    return not is_alive(pid)


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def group_alive(pgid: int) -> bool:
    """A process of the group is still there (signal 0 to the group)."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def leftover_group(pgid: int) -> bool:
    """The group of a launch whose leader (pid == pgid) has exited may be signalled: it is not this server's own
    group, and no process holds the number pgid. The kernel does not give a number out again while a group of that
    number has members, so a group found under it is still the launch's; once a process holds the number, the old
    group is empty and the number may now lead an unrelated session."""
    if pgid <= 1 or pgid == os.getpgrp():
        return False
    try:
        os.kill(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _stop_group(pgid: int, seconds: float = 5) -> str | None:
    """SIGTERM to a group whose leader is gone, then SIGKILL after `seconds`. Which was needed, None if empty or
    not safe to signal (leftover_group)."""
    if not leftover_group(pgid) or not group_alive(pgid):
        return None
    _signal_group(pgid, signal.SIGTERM)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not group_alive(pgid):
            return "sigterm"
        time.sleep(0.2)
    _signal_group(pgid, signal.SIGKILL)
    return "sigkill"


def stop() -> dict[str, Any]:
    """SIGINT to the launch (20 s) -> SIGTERM to the group (5 s) -> SIGKILL. Never an error when already stopped."""
    st = read_state()
    if st is None:
        return {"ok": True, "state": "none"}
    pid, pgid = st["pid"], st.get("pgid") or st["pid"]
    if not is_alive(pid):
        # the launch ended first, but its children (Isaac's python, Nav2, rviz2) may still run in its group
        left = _stop_group(pgid)
        _clear_state()
        _popens.pop(pid, None)
        out: dict[str, Any] = {"ok": True, "state": "exited", "log": st.get("log")}
        if left:
            out["stopped_leftovers"] = left
        return out
    how = "sigint"
    try:
        os.kill(pid, signal.SIGINT)
    except ProcessLookupError:
        pass
    if not _wait_gone(pid, 20):
        how = "sigterm"
        _signal_group(pgid, signal.SIGTERM)
        if not _wait_gone(pid, 5):
            how = "sigkill"
            _signal_group(pgid, signal.SIGKILL)
            _wait_gone(pid, 5)
    _signal_group(pgid, signal.SIGTERM)  # also when the ended launch is still a zombie, which _stop_group leaves alone
    p = _popens.pop(pid, None)
    if p is not None:
        try:
            p.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
    # children that outlived the launch: Isaac Sim, while it starts, does not end on a SIGTERM
    left = _stop_group(pgid)
    _clear_state()
    out = {"ok": True, "state": "stopped", "how": how, "log": st.get("log"), "log_tail": log_tail(st.get("log"))}
    if left:
        out["stopped_leftovers"] = left
    return out
