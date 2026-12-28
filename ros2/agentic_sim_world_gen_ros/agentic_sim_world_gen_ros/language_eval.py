"""nav2_language_eval: give an agent the tasks of `agentic-sim-world-gen language-tasks`, one by one, and record where the robot
ends up.

The agent under test is any command. For each task it is started once, with the robot back on its start pose and
Nav2 running, as

    <command> --places <scene>/nav/places.json --instruction "Go to the kitchen."

It drives the robot (NavigateToPose, /cmd_vel ...) and may use every topic, the camera's too. Exit status 0 says
"done: the robot is where the instruction wants it", anything else "I give up". Past the time limit it gets SIGTERM, and
SIGKILL GRACE_S later, like everything it started in its own process group; a child in a session of its own, or a
container it started with `docker run`, is the agent's to stop. Then its Nav2 goals are cancelled and the robot is halted.
The end pose is the simulator's true one. This side never reads the answers: `agentic-sim-world-gen language-score` does.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import bringup_eval, outputs
from .nav2_eval import (
    EVAL_DIR,
    EvalError,
    _goal_of,
    _pick_places,
    _reset_start,
    _transient,
    _wait_localized,
    _wait_ready,
    _wait_still,
    check_map_fresh,
)
from .outputs import OutputsError

TASKS = "language_tasks/tasks.json"
FILE = "language_runs.json"
LOGS = "language_agent"  # <scene>/nav2_eval/language_agent/<task>.log
FORMAT_VERSION = 1
BASELINE = [sys.executable, "-m", "agentic_sim_world_gen_ros.language_baseline"]
LIMIT_S = 300.0  # sim seconds per task
GRACE_S = 3.0  # wall seconds between SIGTERM and SIGKILL


def read_tasks(scene_dir: Path, wanted: list[str] | None) -> tuple[str, list[dict[str, str]]]:
    path = scene_dir / TASKS
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        robot = hashlib.sha256((scene_dir / "ros" / "robot.json").read_bytes()).hexdigest()[:16]
        mark, tasks = data["fingerprint"], [{"id": t["id"], "instruction": t["instruction"]} for t in data["tasks"]]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise EvalError(f"no usable tasks in {path} ({e}): run agentic-sim-world-gen language-tasks") from None
    if data.get("robot") != robot:  # language-score would refuse the runs
        raise EvalError("ros/robot.json changed after the tasks were made: run agentic-sim-world-gen language-tasks again")
    if missing := set(wanted or ()) - {t["id"] for t in tasks}:
        raise EvalError(f"no task {', '.join(sorted(missing))} in {path}")
    return mark, [t for t in tasks if not wanted or t["id"] in wanted]


def _end(p: subprocess.Popen, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    """End the process group of p: what is left of it after SIGTERM and GRACE_S is killed."""
    gone = contextlib.suppress(ProcessLookupError, PermissionError)
    try:
        with gone:
            os.killpg(p.pid, signal.SIGTERM)
            until = clock() + GRACE_S
            while clock() < until:
                p.poll()  # else it stays there as a zombie
                os.killpg(p.pid, 0)
                sleep(0.05)
    finally:  # a second Ctrl-C ends the wait, not the kill
        with gone:
            os.killpg(p.pid, signal.SIGKILL)
    p.wait()


def run_agent(command: list[str], client: Any, limit_s: float, log: Path, clock: Callable[[], float] = time.monotonic,
              sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """{"outcome": done | gave_up | timeout, "exit_code", "elapsed_s"}. The agent's process group is ended with it."""
    log.parent.mkdir(parents=True, exist_ok=True)
    t0, w0 = client.now(), clock()
    with log.open("w") as f:
        try:
            p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as e:
            raise EvalError(f"cannot start the agent: {e}") from None
        try:
            looked = clock()
            while (code := p.poll()) is None:
                # the sim clock may stand still: also cap by wall time
                if client.now() - t0 >= limit_s or clock() - w0 >= limit_s * 5 + 30:
                    break
                if clock() - looked >= 2.0:
                    looked = clock()
                    bringup_eval.check_running()
                sleep(0.1)
            elapsed = client.now() - t0
        finally:
            _end(p, clock, sleep)
    return {"outcome": "timeout" if code is None else "done" if code == 0 else "gave_up", "exit_code": code,
            "elapsed_s": round(elapsed, 1)}


def _ready(client: Any, goal: dict[str, float], deadline: float, clock: Callable[[], float],
           sleep: Callable[[float], None]) -> str | None:
    """Until Nav2 plans and AMCL has the robot on its start pose; else what is missing."""
    while True:
        why = _reset_start(client, clock, sleep, localize=False)
        if why is None and _transient(_wait_ready(client, goal, clock, sleep)[0]):
            why = "Nav2 does not plan yet"
        elif why is None and not _wait_localized(client, sleep)[0]:
            why = "localization"
        if why is None or clock() >= deadline:
            return why
        sleep(1.0)


def compare(scene: str, isaac_python: str, agent: list[str] | None = None, tasks: list[str] | None = None,
            limit_s: float = LIMIT_S, *, make_client: Callable[[str], Any] = bringup_eval.nav2_client,
            clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """One bringup, one run of the agent per task. language_runs.json is written after each."""
    pkg, info, agent = outputs.ros2_package(scene), outputs.eval_inputs(scene), agent or BASELINE
    d = Path(info["scene"])
    mark, todo = read_tasks(d, tasks)
    if shutil.which(agent[0]) is None:
        raise EvalError(f"cannot start the agent: no program {agent[0]!r}")
    check_map_fresh(info["nav_map"], Path(pkg["path"]) / "maps" / "map.pgm")
    probe = _pick_places(info["places"], None) or info["places"]
    if not probe:
        raise EvalError("nav/places.json has no places")
    bringup_eval.check_free()
    out: dict[str, Any] = {"format_version": FORMAT_VERSION, "fingerprint": mark,
                           "agent": "baseline" if agent == BASELINE else shlex.join(agent), "limit_s": limit_s,
                           "tasks": [t["id"] for t in todo], "runs": []}
    path = d / EVAL_DIR / FILE
    bringup_eval.write_json(path, out)  # not the runs of an earlier agent, should the start fail
    with bringup_eval.bringup(pkg, scene, isaac_python, make_client=make_client, clock=clock, sleep=sleep) as (c, deadline):
        why = _ready(c, _goal_of(probe[0]), deadline, clock, sleep)
        for i, t in enumerate(todo):
            if i and why is None:
                why = _reset_start(c, clock, sleep)
            if why:
                out["runs"].append({"id": t["id"], "instruction": t["instruction"], "outcome": "not_run", "why": why})
                continue
            print(f"{t['id']}: {t['instruction']}", file=sys.stderr, flush=True)
            start, log = c.true_pose(), path.parent / LOGS / f"{t['id']}.log"
            r = run_agent([*agent, "--places", str(d / "nav" / "places.json"), "--instruction", t["instruction"]], c, limit_s,
                          log, clock, sleep)
            c.cancel_all()  # what the agent may have left behind
            c.stop()
            _wait_still(c, clock, sleep)
            bringup_eval.check_running()
            out["runs"].append({"id": t["id"], "instruction": t["instruction"], **r, "start_pose": _pose(start),
                                "pose": _pose(c.true_pose()), "log": str(log)})
            bringup_eval.write_json(path, out)
    bringup_eval.write_json(path, out)
    return {**out, "runs_json": str(path)}


def _pose(p: tuple[float, float, float]) -> dict[str, float]:
    return {"x": round(p[0], 3), "y": round(p[1], 3), "yaw_deg": round(p[2], 1)}


def table(runs: list[dict[str, Any]]) -> str:
    return bringup_eval.columns(("task", "agent said", "time [s]", "instruction"),
                                [(r["id"], r["outcome"], f"{r['elapsed_s']:.0f}" if "elapsed_s" in r else "-", r["instruction"])
                                 for r in runs])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nav2_language_eval", description="an agent does the tasks of agentic-sim-world-gen language-tasks in Isaac Sim")
    ap.add_argument("scene", help="scene folder (or its name under $AGENTIC_SIM_WORLD_GEN_OUT) with language_tasks/")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--agent", help="command of the agent under test; it gets --places FILE --instruction TEXT "
                    "(default: a baseline that matches words with the names of the places)")
    ap.add_argument("--tasks", help="ids of the tasks, comma-separated (default: all)")
    ap.add_argument("--time-limit", type=float, default=LIMIT_S, help="sim seconds per task (default %(default)g)")
    a = ap.parse_args(argv)
    agent = shlex.split(a.agent) if a.agent is not None else None
    if agent == []:
        ap.error("--agent is empty")
    if not a.time_limit > 0:
        ap.error("--time-limit takes seconds above 0")
    bringup_eval.stop_on_signals()
    try:
        r = compare(a.scene, a.isaac_python, agent, a.tasks.split(",") if a.tasks else None, a.time_limit)
    except (EvalError, OutputsError) as e:
        print(f"nav2_language_eval: {e}", file=sys.stderr)
        return 1
    print(table(r["runs"]))
    print(r["runs_json"])
    print("score: agentic-sim-world-gen language-score", Path(r["runs_json"]).parent.parent)
    missed = [x for x in r["runs"] if x["outcome"] == "not_run"]
    if missed:
        print(f"nav2_language_eval: {len(missed)} tasks not run: {missed[0]['why']}", file=sys.stderr)
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
