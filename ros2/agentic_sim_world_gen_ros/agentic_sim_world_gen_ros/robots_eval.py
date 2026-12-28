"""nav2_robots_eval: the robots of one scene (agentic-sim-world-gen add-robot --also) drive at the same time, each to its own goal.

    nav2_robots_eval <scene> --isaac-python <venv>/bin/python --goals dock:t1,dock:t2 --goals robot2,robot1

Each --goals is one case: a goal per robot, in the order robot1 (the first one), robot2, ... A goal is a place's id, or the
name of a robot: where that one starts, so "robot2,robot1" makes them change places. Before each case all the robots go back to
their start poses. Writes <scene>/nav2_eval/robots.json and prints a row per robot. Same environment as agentic-sim-world-gen-ros-mcp: the
scene's package built and sourced, no other bringup running.
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import math
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Self

from . import bringup_eval, outputs
from .nav2_eval import (
    EVAL_DIR,
    LOCALIZATION_NEXT,
    NOT_READY_NEXT,
    READY_POLL_S,
    RESET_NEXT,
    EvalError,
    _eval_one,
    _NotReady,
    _pick_places,
    _reset_start,
    _transient,
    _wait_localized,
    _wait_ready,
    _wait_still,
    check_map_fresh,
)
from .outputs import OutputsError

FILE = "robots.json"
FIRST = "robot1"  # the robot without a namespace
GAP_POLL_S = 0.05  # wall seconds between two looks at the distance


def nav2_client(scene: str, robot: str) -> Any:
    from .nav2_client import Nav2Client

    return Nav2Client(scene, robot="" if robot == FIRST else robot)


def robots_of(scene: str) -> dict[str, dict[str, Any]]:
    """{name: start pose} of the robots in robot.json."""
    row = outputs._robot_row(outputs.resolve_scene(scene))
    if not row["ok"]:
        raise EvalError(f"robot.json is not usable: {row['problem']}")
    if not row.get("others"):
        raise EvalError("the scene has one robot: add another one with agentic-sim-world-gen add-robot <scene> --also X,Y,YAW_DEG, "
                        "then run ros2-pkg and colcon build again")
    return {FIRST: row["pose"], **{o["name"]: o["pose"] for o in row["others"]}}


def goals_of(case: str, starts: dict[str, dict[str, Any]], places: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The places of a --goals, one per robot."""
    ids = case.split(",")
    if len(ids) != len(starts):
        raise EvalError(f"--goals {case} has {len(ids)} goals for {len(starts)} robots ({', '.join(starts)})")
    own = [{"id": name, "name": name, **pose} for name, pose in starts.items()]
    return _pick_places([*places, *own], ids)


class GapWatch:
    """The smallest gap between two robots' circles, looked at all the time in a thread of its own: a robot that has
    arrived gives no feedback any more, and the other one may still pass it."""

    def __init__(self, clients: dict[str, Any], radius_m: float):
        self.min_gap_m: dict[str, float] = {}
        self._clients, self._radius = clients, radius_m
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def look(self) -> None:
        at = {n: p for n, c in self._clients.items() if (p := c.true_pose()) is not None}
        for a, b in itertools.combinations(at, 2):
            gap = math.dist(at[a][:2], at[b][:2]) - 2 * self._radius
            for n in (a, b):
                self.min_gap_m[n] = min(gap, self.min_gap_m.get(n, math.inf))

    def _run(self) -> None:
        while not self._stop.wait(GAP_POLL_S):
            self.look()

    def __enter__(self) -> Self:
        self.look()
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()
        self.look()


def _together(clients: dict[str, Any], f: Callable[[str, Any], Any]) -> dict[str, Any]:
    """f(name, client) of all the robots at the same time: {name: result}."""
    with ThreadPoolExecutor(len(clients)) as pool:
        jobs = {n: pool.submit(f, n, c) for n, c in clients.items()}
        try:
            return {n: j.result() for n, j in jobs.items()}
        except BaseException:  # Ctrl-C too: leaving the pool waits for all of them, a goal can take minutes
            for c in clients.values():
                c.cancel()
            raise


def reset_all(clients: dict[str, Any], clock: Callable[[], float], sleep: Callable[[float], None], localize: bool) -> str | None:
    """All the robots back on their start poses: None, or why not. They jump together before each one's own _reset_start,
    since one may stand on another's start pose."""
    def still(_n: str, c: Any) -> None:
        c.cancel()
        _wait_still(c, clock, sleep)

    _together(clients, still)
    asked = [c.request_reset() for c in clients.values()]  # all of them, also after a False
    if not all(asked):
        return RESET_NEXT
    bad = {n: why for n, why in _together(clients, lambda _n, c: _reset_start(c, clock, sleep, localize)).items() if why}
    if not bad:
        return None
    return f"{', '.join(bad)}: " + (RESET_NEXT if "reset" in bad.values() else LOCALIZATION_NEXT)


def drive(clients: dict[str, Any], goals: dict[str, dict[str, Any]], info: dict[str, Any], first: bool,
          clock: Callable[[], float], sleep: Callable[[float], None]) -> dict[str, Any]:
    """One case: {"rows": a row of nav2_eval per robot with "robot" and "min_gap_m"} or {"rows": [], "next": why not}."""
    if why := reset_all(clients, clock, sleep, localize=not first):
        return {"rows": [], "next": why}
    plans = _together(clients, lambda n, c: _wait_ready(c, goals[n], clock, sleep)[0])
    if late := [n for n, p in plans.items() if _transient(p)]:
        return {"rows": [], "next": f"{', '.join(late)}: {NOT_READY_NEXT}"}
    lost = [n for n, ok in _together(clients, lambda _n, c: _wait_localized(c, sleep)[0]).items() if not ok]
    if lost:
        return {"rows": [], "next": f"{', '.join(lost)}: {LOCALIZATION_NEXT}"}
    try:
        with GapWatch(clients, info["robot_radius_m"] or info["robot_half_width_m"] or 0.0) as gaps:
            got = _together(clients, lambda n, c: _eval_one(c, goals[n], info, False, plans[n], sleep, clock))
    except _NotReady:
        return {"rows": [], "next": NOT_READY_NEXT}
    return {"rows": [{"robot": n, **row, "min_gap_m": round(gaps.min_gap_m[n], 2) if n in gaps.min_gap_m else None}
                     for n, row in got.items()]}


def evaluate_robots(scene: str, isaac_python: str, cases: list[str], repeat: int = 1, *,
                    make_client: Callable[[str, str], Any] = nav2_client, clock: Callable[[], float] = time.monotonic,
                    sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """All cases, `repeat` times, in one bringup. robots.json is written after each."""
    pkg, info, starts = outputs.ros2_package(scene), outputs.eval_inputs(scene), robots_of(scene)
    check_map_fresh(info["nav_map"], Path(pkg["path"]) / "maps" / "map.pgm")
    todo = [(case, goals_of(case, starts, info["places"])) for case in cases] * repeat
    for n in list(starts)[1:]:
        if not (Path(pkg["path"]) / "params" / f"nav2_params_{n}.yaml").is_file():
            raise EvalError(f"the package {pkg['name']} has no Nav2 for {n}: run ros2-pkg and colcon build again")
    bringup_eval.check_free()
    out: dict[str, Any] = {"scene": info["scene"], "robots": starts, "cases": []}
    path = Path(info["scene"]) / EVAL_DIR / FILE
    bringup_eval.write_json(path, out)
    with (bringup_eval.bringup(pkg, scene, isaac_python, make_client=lambda s: make_client(s, FIRST), clock=clock, sleep=sleep)
          as (c, deadline), contextlib.ExitStack() as opened):
        clients = {n: c if n == FIRST else opened.enter_context(make_client(scene, n)) for n in starts}
        driven = False
        for case, places in todo:
            goals = dict(zip(starts, places))
            while True:
                r = drive(clients, goals, info, not driven, clock, sleep)
                bringup_eval.check_running()  # goals that ended with the simulator are not the robots' failures
                if r["rows"] or driven or clock() >= deadline:
                    break
                sleep(READY_POLL_S)  # Nav2 is still starting
            driven = True
            out["cases"].append({"goals": case, **r})
            bringup_eval.write_json(path, out)
            print(f"{case}: " + (r.get("next") or ", ".join(f"{x['robot']} {x['status']}" for x in r["rows"])), file=sys.stderr, flush=True)
    return {**out, "robots_json": str(path)}


def table(cases: list[dict[str, Any]]) -> str:
    return bringup_eval.columns(
        ("case", "robot", "goal", "status", "time [s]", "gap [m]", "freezes"),
        [(str(k), r["robot"], str(r["id"]), r["status"], f"{r['elapsed_s']:.0f}" if "elapsed_s" in r else "-",
          "-" if r["min_gap_m"] is None else f"{r['min_gap_m']:.2f}", str(r.get("freezes", "-")))
         for k, c in enumerate(cases, 1) for r in c["rows"]])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nav2_robots_eval", description="Nav2 with several robots in one scene, driving at the same time")
    ap.add_argument("scene", help="scene folder (or its name under $AGENTIC_SIM_WORLD_GEN_OUT) with robots from add-robot --also")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--goals", action="append", required=True, metavar="G1,G2",
                    help="a case: one goal per robot, a place's id or a robot's name (its start pose); repeatable")
    ap.add_argument("--repeat", type=int, default=1, help="go through the cases this many times")
    a = ap.parse_args(argv)
    if a.repeat < 1:
        ap.error("--repeat takes numbers from 1 on")
    bringup_eval.stop_on_signals()
    try:
        r = evaluate_robots(a.scene, a.isaac_python, a.goals, a.repeat)
    except (EvalError, OutputsError) as e:
        print(f"nav2_robots_eval: {e}", file=sys.stderr)
        return 1
    print(table(r["cases"]))
    for k, c in enumerate(r["cases"], 1):
        if "next" in c:
            print(f"case {k} ({c['goals']}) not run: {c['next']}")
    print(r["robots_json"])
    return 1 if any("next" in c for c in r["cases"]) else 0


if __name__ == "__main__":
    sys.exit(main())
