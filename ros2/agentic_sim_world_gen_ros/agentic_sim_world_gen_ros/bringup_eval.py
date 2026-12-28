"""One bringup, one nav2_eval, stop: what the commands that compare a scene at several levels repeat for each level
(nav2_people_eval, nav2_moved_eval, nav2_sensor_eval) or each scene (nav2_fail_search), and the bringup alone for
nav2_language_eval."""

from __future__ import annotations

import contextlib
import json
import math
import signal
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import outputs, procs
from .nav2_eval import EvalError, evaluate

START_WAIT_S = 900.0  # wall seconds for Isaac Sim (minutes on its first run) and Nav2


def nav2_client(scene: str) -> Any:
    from .nav2_client import Nav2Client

    return Nav2Client(scene)


def check_free() -> None:
    if procs.status()["state"] == "running":
        raise EvalError("a bringup is running: stop it first (bringup_stop)")


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def wait_clock(client: Any, deadline: float, clock: Callable[[], float], sleep: Callable[[float], None], what: str = "",
               ready: Callable[[], bool] = lambda: True, missing: str = "") -> None:
    """Until the simulation runs and ready() sees it do what the level asks; `missing` is the error when it never does,
    `what` names the level. EvalError when the bringup ends or the deadline passes."""
    while not (client.clock_seen() and ready()):
        st = procs.status()
        if st["state"] != "running":
            why = [ln for ln in procs.log_tail(st["log"], 100000).splitlines() if "ros_run: --" in ln]  # it refused the level
            raise EvalError(f"the bringup ended{f' with {what}' if what else ''}; log {st['log']}:\n" + ("\n".join(why) or st["log_tail"]))
        if clock() >= deadline:
            raise EvalError(f"{missing if client.clock_seen() else 'no /clock'} (waited {START_WAIT_S:.0f} s); log {st['log']}")
        sleep(1.0)


@contextlib.contextmanager
def bringup(pkg: dict[str, Any], scene: str, isaac_python: str, what: str = "", args: dict[str, str] | None = None,
            *, make_client: Callable[[str], Any] = nav2_client, wait: Callable[..., None] = wait_clock,
            clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Iterator[tuple[Any, float]]:
    """The package pkg (outputs.ros2_package) started on `scene`, and stopped at the end: (client, the clock() by which
    Nav2 has to be ready). EvalError when it ended by itself meanwhile. isaac_python "": args say what runs instead of
    Isaac Sim."""
    d = str(outputs.resolve_scene(scene))
    try:
        procs.start(d, pkg["name"], {"sim": "true", "nav2": "true", "rviz": "false", "scene_dir": d, "seconds": "0",
                                     **({"isaac_python": isaac_python} if isaac_python else {}), **(args or {})})
        deadline = clock() + START_WAIT_S
        with make_client(scene) as c:
            wait(c, deadline, clock, sleep)
            yield c, deadline
        check_running(what)  # its last goals say nothing about Nav2
    finally:
        procs.stop()


def check_running(what: str = "") -> None:
    if (st := procs.status())["state"] != "running":
        raise EvalError(f"the bringup ended during the drives{f' with {what}' if what else ''}; log {st['log']}:\n{st['log_tail']}")


def run(pkg: dict[str, Any], scene: str, ids: list[str], isaac_python: str, what: str, args: dict[str, str] | None = None,
        *, make_client: Callable[[str], Any] = nav2_client, wait: Callable[..., None] = wait_clock,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """bringup(), and a drive to the places `ids` from the start pose each time. `what` names the level in the errors.
    Returns nav2_eval's result."""
    with bringup(pkg, scene, isaac_python, what, args, make_client=make_client, wait=wait, clock=clock, sleep=sleep) as (c, deadline):
        while True:
            r = evaluate(scene, c, pkg_map=Path(pkg["path"]) / "maps" / "map.pgm", places=ids, reset_start=True,
                         max_goals=len(ids), budget_s=math.inf, clock=clock, sleep=sleep)
            if r["goals"] or r["nav2"] == "ok" or clock() >= deadline:
                return r


def columns(head: tuple[str, ...], body: list[tuple[str, ...]]) -> str:
    w = [max(len(row[i]) for row in (head, *body)) for i in range(len(head))]
    return "\n".join("  ".join(c.rjust(k) for c, k in zip(row, w)) for row in (head, *body))


def reached(row: dict[str, Any]) -> str:
    return f"{row['reached']}/{row['tried']}" + (f" ({len(row['not_run'])} not run)" if row["not_run"] else "")


def stop_on_signals() -> None:
    for s in (signal.SIGTERM, signal.SIGHUP):  # through the finally that stops the bringup
        if signal.getsignal(s) != signal.SIG_IGN:  # nohup
            signal.signal(s, lambda num, _: sys.exit(128 + num))
