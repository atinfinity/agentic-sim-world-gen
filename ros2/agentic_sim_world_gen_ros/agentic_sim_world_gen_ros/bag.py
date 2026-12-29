"""Record a rosbag2 (MCAP) next to a nav2_eval run (opt-in).

`ros2 bag record` runs in its own session so the whole group can be signalled. It must be stopped with SIGINT:
only then does it close the MCAP file and write metadata.yaml. The pid is kept in <scene>/nav2_eval/bag.pid so a
recorder that outlived its server (crash, kill -9) is stopped on the next start or bringup_stop.
Standard library only.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .outputs import OutputsError

EVAL_DIR = "nav2_eval"
BAG_DIR = "bag"
PID_FILE = "bag.pid"
STORAGE = "mcap"
# no /scan here: it comes from the scene's robot.json (topics.scan)
TOPICS = ("/clock", "/tf", "/tf_static", "/odom", "/cmd_vel", "/plan", "/amcl_pose", "/speed_limit", "/map",
          "/ground_truth/odom")
SIGINT_WAIT_S = 15.0
TERM_WAIT_S = 5.0
START_WAIT_S = 3.0  # ros2cli imports for a while: a failure after that shows only in the log tail


def bag_path(scene_dir: str | Path) -> Path:
    return Path(scene_dir) / EVAL_DIR / BAG_DIR


def _pid_path(scene_dir: str | Path) -> Path:
    return Path(scene_dir) / EVAL_DIR / PID_FILE


def topics_for(scene_dir: str | Path, camera: bool = False) -> list[str]:
    """TOPICS plus the scan topic of <scene>/ros/robot.json (default /scan). camera: the robot's camera topics too."""
    try:
        data = json.loads((Path(scene_dir) / "ros" / "robot.json").read_text(encoding="utf-8"))
        topics = data.get("topics", {}).items()
    except (OSError, ValueError, AttributeError):
        topics = ()
    named = {k: t for k, t in topics if isinstance(t, str) and t.startswith("/")}
    cams = [t for k, t in named.items() if k.startswith("camera_")]
    if camera and not cams:
        raise OutputsError("the scene's robot has no camera: run agentic-sim-world-gen add-robot with --camera")
    return [*TOPICS, named.get("scan", "/scan"), *(cams if camera else [])]


def _wait(pgid: int, seconds: float, proc: subprocess.Popen | None = None) -> bool:
    """True when no process of the group is left. proc (the leader, our child) is reaped: a zombie keeps the group."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if proc is not None:
            proc.poll()
        if not _group_alive(pgid):
            return True
        time.sleep(0.1)
    if proc is not None:
        proc.poll()
    return not _group_alive(pgid)


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _stop_pgid(pgid: int, proc: subprocess.Popen | None = None) -> str:
    """SIGINT (the bag gets closed), then SIGTERM, then SIGKILL. Returns which one was needed."""
    if proc is not None:
        proc.poll()
    if not _group_alive(pgid):
        return "gone"
    _signal(pgid, signal.SIGINT)
    if _wait(pgid, SIGINT_WAIT_S, proc):
        return "sigint"
    _signal(pgid, signal.SIGTERM)
    if _wait(pgid, TERM_WAIT_S, proc):
        return "sigterm"
    _signal(pgid, signal.SIGKILL)
    _wait(pgid, TERM_WAIT_S, proc)
    return "sigkill"


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _log_tail(scene_dir: Path, lines: int = 10) -> str:
    try:
        text = (scene_dir / EVAL_DIR / "bag.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def stop_leftover(scene_dir: str | Path) -> str | None:
    """Stop a recorder an earlier server left behind (from bag.pid). None when there is none."""
    p = _pid_path(scene_dir)
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        pid, pgid = int(st["pid"]), int(st["pgid"])
    except (OSError, ValueError, KeyError, TypeError):
        _unlink(p)
        return None
    how: str | None = None
    if pgid > 1 and pgid != os.getpgrp() and _is_recorder(pid) and _group_alive(pgid):
        how = _stop_pgid(pgid)
    _unlink(p)
    return how


def _is_recorder(pid: int) -> bool:
    """The pid still is a `bag record` (not a reused number). Without /proc this cannot be told: assume yes."""
    cmdline = Path(f"/proc/{pid}/cmdline")
    if not (sys.platform.startswith("linux") and cmdline.exists()):
        return True
    try:
        raw = cmdline.read_bytes()
    except OSError:
        return False
    return b"bag" in raw and b"record" in raw


def stop_all_leftovers(root: str | None = None) -> list[str]:
    """Leftover recorders of every scene under the output root (used by bringup_stop)."""
    from . import outputs

    out: list[str] = []
    try:
        scenes = outputs.list_scenes(root)
    except OutputsError:
        return out
    for row in scenes:
        if stop_leftover(row["path"]):
            out.append(row["name"])
    return out


class Recorder:
    """One `ros2 bag record` of a scene. start() replaces the scene's bag (<scene>/nav2_eval/bag), but refuses a
    `path` of the caller that exists; stop() returns a summary."""

    def __init__(self, scene_dir: str | Path, topics: list[str] | None = None, path: Path | None = None):
        self.scene_dir = Path(scene_dir)
        self.topics = topics or topics_for(scene_dir)
        self.path, self.own = path or bag_path(scene_dir), path is None
        self.proc: subprocess.Popen | None = None

    def start(self) -> Recorder:
        stop_leftover(self.scene_dir)
        if self.path.exists():
            if not self.own:
                raise OutputsError(f"{self.path} exists already")
            shutil.rmtree(self.path)  # rosbag2 refuses an existing directory
        self.path.parent.mkdir(parents=True, exist_ok=True)
        log_path = bag_path(self.scene_dir).with_name("bag.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["ros2", "bag", "record", "-s", STORAGE, "-o", str(self.path), "--topics", *self.topics]
        log = open(log_path, "wb")
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                         start_new_session=True)
        except OSError as e:
            raise OutputsError(f"cannot start `ros2 bag record`: {e}") from None
        finally:
            log.close()
        _pid_path(self.scene_dir).write_text(
            json.dumps({"pid": self.proc.pid, "pgid": self.proc.pid, "bag": str(self.path)}), encoding="utf-8")
        try:
            self.proc.wait(timeout=START_WAIT_S)
        except subprocess.TimeoutExpired:
            return self
        rc = self.proc.returncode
        self.proc = None
        _unlink(_pid_path(self.scene_dir))
        raise OutputsError(f"`ros2 bag record` exited at once (code {rc}): {_log_tail(self.scene_dir)}")

    def stop(self) -> dict[str, Any]:
        """Stop the recorder (idempotent). Returns {path, ok, how, problem?}; ok means metadata.yaml was written."""
        how = "none"
        if self.proc is not None:
            how = _stop_pgid(self.proc.pid, self.proc)
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            self.proc = None
        _unlink(_pid_path(self.scene_dir))
        out: dict[str, Any] = {"path": str(self.path), "how": how, "ok": (self.path / "metadata.yaml").is_file()}
        if not out["ok"]:
            out["problem"] = (f"no metadata.yaml: the bag was not closed cleanly; bag.log tail: "
                              f"{_log_tail(self.scene_dir)}")
        return out
