"""nav2_floors_eval: trips between the floors of a building (agentic-sim-world-gen building), one after the other.

    nav2_floors_eval <building> --isaac-python <venv>/bin/python --repeat 2
    nav2_floors_eval <building> --isaac-python <venv>/bin/python --goals F2:dock_shelf,F1:dock_counter

Without --goals the trips go once from every floor to every other one. Each trip starts where the one before ended and is
the package's own go_to_floor.py, so what is measured is what a user runs. After a failed trip the robot goes back to its
start pose, and the next trip starts there (the pairs of floors that this leaves out are listed). Writes
<building>/nav2_eval/floors.json and prints a row per trip. The exit code is 0 when all trips were driven, also with failed
ones among them. Same environment as agentic-sim-world-gen-ros-mcp: the building's package built and sourced, no other bringup running.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import itertools
import json
import math
import os
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import bringup_eval, outputs, procs
from .nav2_eval import (
    EVAL_DIR,
    LOCALIZATION_NEXT,
    NOT_READY_NEXT,
    REACH_TOL_M,
    READY_POLL_S,
    RESET_NEXT,
    EvalError,
    _reset_start,
    _transient,
    _wait_localized,
    _wait_ready,
    _wait_still,
)
from .outputs import OutputsError

FILE = "floors.json"
STAGES = ("to_elevator", "call", "get_in", "ride", "map", "get_out", "to_goal")  # of go_to_floor.py, in the table's order
TRIP_LIMIT_S = 900.0  # sim seconds
CLOCK_STOPS_S = 120.0  # wall seconds without a new sim time: the simulator hangs
ALIVE_S = 30.0  # the same after a trip that went wrong, when the simulator only has to go on
POLL_S = 0.5
STOP_S = 10.0


def building_of(pkg: dict[str, Any]) -> dict[str, Any]:
    p = Path(pkg["path"]) / "building.json"
    if not p.is_file():
        raise EvalError(f"{pkg['name']} is not the package of a building: make one with agentic-sim-world-gen building")
    return json.loads(p.read_text(encoding="utf-8"))


def all_pairs(floors: list[str], start: str) -> list[str]:
    """The floors to go to, one after the other from `start`, so that every ordered pair is driven once (Hierholzer)."""
    left = {a: [b for b in reversed(floors) if b != a] for a in floors}
    stack, way = [start], []
    while stack:
        if left[stack[-1]]:
            stack.append(left[stack[-1]].pop())
        else:
            way.append(stack.pop())
    return way[::-1][1:]


def goals_of(building: dict[str, Any], goals: str | None) -> list[tuple[str, str]]:
    """[(floor, place)] of --goals, or of all_pairs() with a place next to an object on each floor."""
    floors = building["floors"]
    if goals is None:
        place = {}
        for f, d in floors.items():
            names = [p for p in d["places"] if p != "start" and not p.startswith("start_")]
            if not names:
                raise EvalError(f"floor {f} has no place to go to: run nav-map on it, then agentic-sim-world-gen building again")
            place[f] = next((p for p in names if p.startswith("dock_")), names[0])
        return [(f, place[f]) for f in all_pairs(list(floors), building["start"])]
    out = []
    for g in goals.split(","):
        f, _, p = g.partition(":")
        if f not in floors:
            raise EvalError(f"--goals {g}: no floor {f!r}; one of: {', '.join(floors)}")
        if p not in floors[f]["places"]:
            raise EvalError(f"--goals {g}: no place {p!r} on {f}; one of: {', '.join(floors[f]['places'])}")
        out.append((f, p))
    return out


def run_go_to_floor(package: str, floor: str, place: str, watch: Callable[[], bool],
                    cmd: list[str] | None = None) -> dict[str, Any]:
    """One go_to_floor.py to its end: what it wrote with --json. watch() is called all the time and may raise; True stops the
    trip: the stage it was in is then the one that failed."""
    with tempfile.TemporaryDirectory() as tmp:
        out, log = Path(tmp) / "trip.json", Path(tmp) / "log"
        with open(log, "wb") as lf:
            proc = subprocess.Popen([*(cmd or ["ros2", "run", package, "go_to_floor.py"]), floor, "--place", place, "--json", str(out)],
                                    stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        late = False
        try:
            while proc.poll() is None and not (late := watch()):
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(POLL_S)
        finally:
            _stop(proc)
        if not out.is_file():
            tail = "\n".join(log.read_text(errors="replace").splitlines()[-8:])
            raise EvalError(f"go_to_floor.py wrote no result: a package from before nav2_floors_eval has to be made again with "
                            f"agentic-sim-world-gen building and colcon build\n{tail}")
        r = json.loads(out.read_text(encoding="utf-8"))
        if late and r["status"] != "arrived":
            r.update(status="failed", error=f"no end after {TRIP_LIMIT_S:.0f} s")
        elif r["status"] == "running":
            r.update(status="failed", error=f"go_to_floor.py ended with code {proc.returncode}")
        return r


def _stop(proc: subprocess.Popen) -> None:
    """The whole group: `ros2 run` has a child of its own, which goes on without it."""
    if proc.poll() is not None:
        return
    for sig in (signal.SIGINT, signal.SIGKILL):  # the second one also for a child that outlives the first process
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(STOP_S)


def trip(client: Any, package: str, building: dict[str, Any], floor: str, place: str, run: Callable[..., dict[str, Any]],
         clock: Callable[[], float]) -> dict[str, Any]:
    """A row: {floor, place, from, status, stage, error, elapsed_s, stages, end, dist_to_goal_m, loc_error_max_m}. status:
    reached, off_goal (Nav2 says it arrived, but it stands more than REACH_TOL_M away) or failed, in `stage`."""
    errs: list[float] = []
    t0 = client.now()
    last = [t0, clock()]  # the newest sim time, and when it came

    def watch() -> bool:
        bringup_eval.check_running()  # a trip that ends with the simulator is not the robot's failure
        true, at = client.true_pose(), client.localized_pose()
        if true is not None and at is not None:
            errs.append(math.dist(at, true[:2]))
        if (now := client.now()) != last[0]:
            last[:] = now, clock()
        elif clock() - last[1] >= CLOCK_STOPS_S:
            raise EvalError(f"the simulator's time stood still for {CLOCK_STOPS_S:.0f} s")
        return now - t0 >= TRIP_LIMIT_S

    r = run(package, floor, place, watch)
    bringup_eval.check_running()
    stages = r["stages"]
    if stages and stages[-1]["time_s"] is None:  # it was killed
        stages[-1]["time_s"] = round(client.now() - stages[-1]["start_s"], 1)
    row: dict[str, Any] = {"floor": floor, "place": place, "from": r["from"], "status": "failed", "stage": None, "error": r["error"],
                           "elapsed_s": round(sum(s["time_s"] for s in stages) if stages else client.now() - t0, 1), "stages": stages}
    if (end := client.true_pose()) is not None:
        goal = building["floors"][floor]["places"][place]
        row["end"], row["dist_to_goal_m"] = [round(v, 3) for v in end[:2]], round(math.dist(end[:2], (goal["x"], goal["y"])), 3)
    if errs:
        row["loc_error_max_m"] = round(max(errs), 3)
    if r["status"] != "arrived":
        row["stage"] = stages[-1]["stage"] if stages else "start"
    elif row.get("dist_to_goal_m", math.inf) <= REACH_TOL_M:
        row["status"] = "reached"
    else:
        row["status"], row["stage"] = "off_goal", "to_goal"
    return row


def check_alive(client: Any, goal: dict[str, float], clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    """After a trip that went wrong: an EvalError if the simulator or Nav2 is what ended. The launch file goes on without
    Nav2, and go_to_floor.py may give up before a hang or the end of the launch shows in trip()."""
    t0, w0 = client.now(), clock()
    while client.now() == t0:
        bringup_eval.check_running()
        if clock() - w0 >= ALIVE_S:
            raise EvalError(f"the simulator's time stood still for {ALIVE_S:.0f} s after a trip that failed")
        sleep(POLL_S)
    plan = client.plan(goal)  # any answer will do, also that there is no path
    bringup_eval.check_running()
    if not plan["ok"] and plan["error_code"] is None:
        raise EvalError(f"Nav2 does not answer any more after a trip that failed: {plan['error_msg']}; log {procs.status()['log']}")


def back_to_start(client: Any, pkg: dict[str, Any], building: dict[str, Any], clock: Callable[[], float],
                  sleep: Callable[[float], None]) -> str | None:
    """The robot on its start pose, with the map of that floor: None, or why not."""
    client.cancel_all()  # the goal is go_to_floor.py's, which may have been killed
    client.stop()
    _wait_still(client, clock, sleep)
    if not client.load_map(str(Path(pkg["path"]) / building["floors"][building["start"]]["map"])):
        return "the map server did not load the map of the start floor"
    why = _reset_start(client, clock, sleep)
    return None if why is None else RESET_NEXT if why == "reset" else LOCALIZATION_NEXT


def evaluate_floors(scene: str, isaac_python: str, goals: str | None = None, repeat: int = 1, *,
                    make_client: Callable[[str], Any] = bringup_eval.nav2_client, run: Callable[..., dict[str, Any]] = run_go_to_floor,
                    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """All trips, `repeat` times, in one bringup. floors.json is written after each."""
    pkg = outputs.ros2_package(scene)
    building = building_of(pkg)
    todo = goals_of(building, goals) * repeat
    bringup_eval.check_free()
    path = Path(pkg["scene"]) / EVAL_DIR / FILE
    out: dict[str, Any] = {"building": pkg["scene"], "start": building["start"], "trips": [], "not_run": []}
    bringup_eval.write_json(path, out)
    with bringup_eval.bringup(pkg, scene, isaac_python, make_client=make_client, clock=clock, sleep=sleep) as (c, deadline):
        near = next(iter(building["floors"][building["start"]]["landings"].values()), None)
        if near is None:
            raise EvalError(f"no elevator stops at the start floor {building['start']}")
        while _transient(_wait_ready(c, near, clock, sleep)[0]):
            bringup_eval.check_running()
            if clock() >= deadline:
                raise EvalError(NOT_READY_NEXT)
            sleep(READY_POLL_S)
        if not _wait_localized(c, sleep)[0]:
            raise EvalError(LOCALIZATION_NEXT)
        here = building["start"]
        for k, (floor, place) in enumerate(todo):
            row = trip(c, pkg["name"], building, floor, place, run, clock)
            row["from"] = row["from"] or here  # it failed before it knew
            if row["status"] != "reached":
                check_alive(c, near, clock, sleep)
            out["trips"].append(row)
            why = None
            if row["status"] != "reached" and k + 1 < len(todo):
                why = back_to_start(c, pkg, building, clock, sleep)
                bringup_eval.check_running()
            here = floor if row["status"] == "reached" else building["start"]
            if why:
                out.update(not_run=[f"{f}:{p}" for f, p in todo[k + 1:]], next=why)
            bringup_eval.write_json(path, out)
            print(f"{row['from']} -> {floor}:{place}: {row['status']}" + (f" ({row['stage']}: {row['error']})" if row["error"] else ""),
                  file=sys.stderr, flush=True)
            if why:
                break
        way = [building["start"], *(f for f, _ in todo[:len(out["trips"])])]
        missed = collections.Counter(itertools.pairwise(way)) - collections.Counter((r["from"], r["floor"]) for r in out["trips"])
        out["missed"] = [f"{a} -> {b}" for a, b in missed.elements()]
        bringup_eval.write_json(path, out)
    return {**out, "floors_json": str(path)}


def table(trips: list[dict[str, Any]]) -> str:
    def seconds(row: dict[str, Any], stage: str) -> str:
        got = [s["time_s"] for s in row["stages"] if s["stage"] == stage]
        return f"{sum(got):.0f}" if got else "-"

    return bringup_eval.columns(
        ("trip", "from", "to", "status", "failed in", "time [s]", *STAGES),
        [(str(k), r["from"], f"{r['floor']}:{r['place']}", r["status"], r["stage"] or "-", f"{r['elapsed_s']:.0f}",
          *(seconds(r, s) for s in STAGES)) for k, r in enumerate(trips, 1)])


def pairs(trips: list[dict[str, Any]]) -> str:
    """The trips of each pair of floors together: how many arrived, and the median time of those."""
    by: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in trips:
        by.setdefault((r["from"], r["floor"]), []).append(r)
    body = []
    for (a, b), rows in by.items():
        ok = [r["elapsed_s"] for r in rows if r["status"] == "reached"]
        body.append((a, b, f"{len(ok)}/{len(rows)}", f"{statistics.median(ok):.0f}" if ok else "-"))
    return bringup_eval.columns(("from", "to", "reached", "median [s]"), body)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nav2_floors_eval", description="Nav2 trips between the floors of a building, by elevator")
    ap.add_argument("building", help="folder of a building (or its name under $AGENTIC_SIM_WORLD_GEN_OUT) made with agentic-sim-world-gen building")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--goals", metavar="FLOOR:PLACE,...",
                    help="where to go, one after the other; places as in building.json (default: every floor to every other one)")
    ap.add_argument("--repeat", type=int, default=1, help="go through the trips this many times")
    a = ap.parse_args(argv)
    if a.repeat < 1:
        ap.error("--repeat takes numbers from 1 on")
    bringup_eval.stop_on_signals()
    try:
        r = evaluate_floors(a.building, a.isaac_python, a.goals, a.repeat)
    except (EvalError, OutputsError) as e:
        print(f"nav2_floors_eval: {e}", file=sys.stderr)
        return 1
    if r["trips"]:
        print(table(r["trips"]), pairs(r["trips"]), sep="\n\n")
    if r["missed"]:
        print(f"\nnot driven, for the way back to the start after a trip that went wrong: {', '.join(r['missed'])}")
    if "next" in r:
        print(f"not run: {', '.join(r['not_run'])}: {r['next']}")
    print(r["floors_json"])
    return 1 if "next" in r else 0


if __name__ == "__main__":
    sys.exit(main())
