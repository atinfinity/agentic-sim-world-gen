"""Make a world by running the agentic-sim-world-gen CLI, stage by stage (standard library only; the ROS 2 action is in
generate_world_server.py).

agentic-sim-world-gen runs as child processes: its Python environment is not the one of ROS.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

STAGES = ("resolve", "compose", "nav-map", "add-robot", "ros2-pkg")
WORK_DIR = ".generate_world"  # under output_root: specs, logs, the scene being replaced
MESSAGE_LINES = 8
POLL_S = 0.1
TERM_WAIT_S = 5.0


class StageError(Exception):
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage, self.message = stage, message
        self.log_path = ""  # set once a stage has run


class Canceled(Exception):
    pass


def _env() -> dict[str, str]:
    """Without what the ROS setup scripts and a venv put there for another Python."""
    return {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}


def _kill(p: subprocess.Popen) -> None:
    for sig, wait in ((signal.SIGTERM, TERM_WAIT_S), (signal.SIGKILL, None)):
        try:
            os.killpg(p.pid, sig)
        except ProcessLookupError:
            pass
        try:
            p.wait(wait)
        except subprocess.TimeoutExpired:
            continue
    # a child that outlived its parent keeps the group: SIGKILL above reached it


def _tail(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()][-MESSAGE_LINES:]


def _run(stage: str, cmd: list[str], log: Path, lock: IO[str], stopped: Callable[[], bool]) -> str:
    """Run one stage and return its stdout. Everything goes to the log. The stage inherits the lock."""
    out_path = log.with_suffix(".out")
    with log.open("a", encoding="utf-8") as f, out_path.open("w", encoding="utf-8") as out:
        f.write(f"$ {' '.join(cmd)}\n")
        f.flush()
        start = f.tell()
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=f, env=_env(),
                                 start_new_session=True, pass_fds=(lock.fileno(),))
        except OSError as e:
            raise StageError(stage, f"cannot run {cmd[0]}: {e}") from e
        try:
            while p.poll() is None:
                if stopped():
                    raise Canceled
                time.sleep(POLL_S)
        finally:
            if p.returncode is None:
                _kill(p)
                out_path.unlink()
    text = out_path.read_text(encoding="utf-8", errors="replace")
    out_path.unlink()
    with log.open("rb") as f:
        f.seek(start)
        err = f.read().decode("utf-8", errors="replace")
    with log.open("a", encoding="utf-8") as f:
        f.write(text)
    if p.returncode:  # the reason is on either of them
        raise StageError(stage, "\n".join(_tail(err) + _tail(text)) or f"exit code {p.returncode}")
    return text


def _spec(spec: str, name: str) -> tuple[dict[str, Any] | Path, str]:
    """(the spec's JSON or its path, scene name)."""
    path = None
    if spec.lstrip().startswith("{"):
        text = spec
    else:
        path = Path(spec).expanduser()
        if not spec.strip() or not path.is_file():
            raise StageError("input", f"spec is neither JSON nor a file: {spec!r}")
        text = path.read_text(encoding="utf-8")
    data: Any = None
    try:
        data = json.loads(text)
    except ValueError as e:
        if path is None or not name:
            raise StageError("input", f"spec is not valid JSON: {e}") from e
    name = name or str(data.get("name") or "" if isinstance(data, dict) else "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise StageError("input", f"name {name!r}: use letters, digits, _ and - (the goal's name, or \"name\" in the spec)")
    return path.resolve() if path else data, name


def _lock(work: Path) -> IO[str]:
    """One run per output_root. The stages inherit it, so one that outlived a killed server still holds it."""
    f = (work / "lock").open("w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as e:
        f.close()
        raise StageError("input", f"another agentic-sim-world-gen still runs in {work.parent} (see: fuser {work / 'lock'})") from e
    return f


def _recover(scene: Path, old: Path) -> None:
    """After a server that was killed while it replaced a scene: put the old one back."""
    if not old.exists():
        return
    if scene.exists():  # what the killed run had written; kept, as it could be the user's
        scene.rename(old.with_name(f"{scene.name}.unfinished-{time.time_ns()}"))
    old.rename(scene)


def _places(scene: Path) -> list[dict[str, Any]]:
    try:
        return json.loads((scene / "nav" / "places.json").read_text(encoding="utf-8"))["places"]
    except (OSError, ValueError, KeyError) as e:
        raise StageError("nav-map", f"nav/places.json: {e}") from e


def generate(command: list[str], root: str | Path, spec: str, name: str = "", robot: str = "", start: str = "",
             camera: bool = False, replace: bool = False, on_stage: Callable[[str, int, int], None] = lambda *a: None,
             stopped: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """Returns {scene_dir, package_name, package_path, places, log_path}. Raises StageError, or Canceled when stopped()
    turns true. A scene that is not finished is removed; with replace, the old one then comes back."""
    root = Path(root).expanduser().resolve()
    source, name = _spec(spec, name)
    (root / WORK_DIR).mkdir(parents=True, exist_ok=True)
    with _lock(root / WORK_DIR) as lock:
        return _generate(command, root, source, name, robot, start, camera, replace, on_stage, stopped, lock)


def _generate(command: list[str], root: Path, source: dict[str, Any] | Path, name: str, robot: str, start: str,
              camera: bool, replace: bool, on_stage: Callable[[str, int, int], None], stopped: Callable[[], bool],
              lock: IO[str]) -> dict[str, Any]:
    scene, work = root / name, root / WORK_DIR
    log, old, trash = work / f"{name}.log", work / f"{name}.old", work / f"{name}.trash"
    _recover(scene, old)
    shutil.rmtree(trash, ignore_errors=True)
    if scene.exists() or scene.is_symlink():
        if not replace:
            raise StageError("input", f"{scene} exists (replace=true replaces it)")
        if scene.is_symlink() or not (scene / "scene.resolved.json").is_file():
            raise StageError("input", f"{scene} is not a scene folder; it is not replaced")
    log.write_text("", encoding="utf-8")
    if isinstance(source, dict):
        (work / f"{name}.json").write_text(json.dumps(source, indent=1, ensure_ascii=False), encoding="utf-8")
        source = work / f"{name}.json"
    elif source.is_relative_to(scene):  # it is about to move
        source = Path(shutil.copy(source, work / f"{name}.json"))
    if scene.exists():
        scene.rename(old)
    args = {
        # the saved preferences are the user's, not the test's: the same goal gives the same world
        "resolve": [str(source), "-o", str(scene), "--no-preferences"],
        "compose": [str(scene)],
        "nav-map": [str(scene)],
        "add-robot": [str(scene), *(["--model", robot] if robot else []), *(["--place", start] if start else []),
                      *(["--camera"] if camera else [])],
        "ros2-pkg": [str(scene), "--json"],
    }
    done = False
    try:
        for i, stage in enumerate(STAGES, 1):
            if stopped():
                raise Canceled
            on_stage(stage, i, len(STAGES))
            out = _run(stage, [*command, stage, *args[stage]], log, lock, stopped)
        try:
            pkg = json.loads(out)
            result = {"scene_dir": str(scene), "package_name": pkg["name"], "package_path": pkg["path"],
                      "places": _places(scene), "log_path": str(log)}
        except (ValueError, KeyError) as e:
            raise StageError("ros2-pkg", f"unexpected output: {e}") from e
        done = True
        return result
    except StageError as e:
        e.log_path = str(log)
        raise
    finally:
        if not done:
            shutil.rmtree(scene, ignore_errors=True)
            if old.exists():
                old.rename(scene)
        elif old.exists():
            old.rename(trash)  # at once: a half-deleted .old must not come back
            shutil.rmtree(trash, ignore_errors=True)
