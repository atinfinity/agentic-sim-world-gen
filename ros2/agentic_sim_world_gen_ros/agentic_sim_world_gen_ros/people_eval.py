"""nav2_people_eval: the same scene and goals with different numbers of people walking about.

    nav2_people_eval <scene> --isaac-python <venv>/bin/python --people 0,2,4 --seed 1

For each number it starts the scene's bringup, drives to the places from the start pose (nav2_eval with reset_start),
and stops the bringup. Writes <scene>/nav2_eval/people.json and prints a table. Same environment as
agentic-sim-world-gen-ros-mcp: the scene's package built and sourced, no other bringup running.
"""

from __future__ import annotations

import argparse
import json
import math
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import outputs, procs
from .nav2_eval import EVAL_DIR, EvalError, _pick_places, check_map_fresh, evaluate
from .outputs import OutputsError

FILE = "people.json"
START_WAIT_S = 900.0  # wall seconds for Isaac Sim (minutes on its first run) and Nav2


def _client(scene: str) -> Any:
    from .nav2_client import Nav2Client

    return Nav2Client(scene)


def wait_started(client: Any, n: int, deadline: float, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    """Until the simulation runs, with its people. EvalError when the bringup ends or the deadline passes."""
    while not (client.clock_seen() and (n == 0 or len(client.people() or ()) == n)):
        st = procs.status()
        if st["state"] != "running":
            why = [ln for ln in procs.log_tail(st["log"], 100000).splitlines() if "ros_run: --people" in ln]
            raise EvalError(f"the bringup ended with {n} people; log {st['log']}:\n" + ("\n".join(why) or st["log_tail"]))
        if clock() >= deadline:
            what = f"no {n} people on /people/poses: is the package from an older version? run ros2-pkg and colcon build again" \
                if client.clock_seen() else "no /clock"
            raise EvalError(f"{what} (waited {START_WAIT_S:.0f} s); log {st['log']}")
        sleep(1.0)


def summary(n: int, result: dict[str, Any]) -> dict[str, Any]:
    goals = result["goals"]
    seen = [g["people"] for g in goals if "people" in g]
    gaps = [p["min_gap_m"] for p in seen if p["min_gap_m"] is not None]
    return {"people": n, "tried": len(goals), "reached": sum(g["status"] == "reached" for g in goals),
            "rate": result["rate"], "min_gap_m": min(gaps, default=None),
            "freezes": sum(g.get("freezes", 0) for g in goals),
            "elapsed_s": round(sum(g.get("elapsed_s", 0.0) for g in goals), 1),
            "not_run": result["not_run"], "goals": goals,
            **({"next": result["next"]} if result["not_run"] else {})}


def compare(scene: str, isaac_python: str, counts: list[int], seed: int = 0, places: list[str] | None = None,
            repeat: int = 1, *, make_client: Callable[[str], Any] = _client,
            clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """One bringup and evaluation per number in counts. people.json is written after each, so a later failure keeps
    the rows before it."""
    pkg, info = outputs.ros2_package(scene), outputs.eval_inputs(scene)
    pkg_map = Path(pkg["path"]) / "maps" / "map.pgm"
    check_map_fresh(info["nav_map"], pkg_map)
    ids = [p["id"] for p in _pick_places(info["places"], places)] * repeat
    if procs.status()["state"] == "running":
        raise EvalError("a bringup is running: stop it first (bringup_stop)")
    out: dict[str, Any] = {"scene": info["scene"], "seed": seed, "places": ids, "rows": []}
    path = Path(info["scene"]) / EVAL_DIR / FILE

    def write() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")

    write()  # not the rows of an earlier run, should the first number fail
    for n in counts:
        print(f"{n} people: starting", file=sys.stderr, flush=True)
        try:
            procs.start(pkg["scene"], pkg["name"], {
                "sim": "true", "nav2": "true", "rviz": "false", "scene_dir": pkg["scene"], "seconds": "0",
                "isaac_python": isaac_python, "people": str(n), "people_seed": str(seed)})
            deadline = clock() + START_WAIT_S
            with make_client(scene) as c:
                wait_started(c, n, deadline, clock, sleep)
                while True:
                    r = evaluate(scene, c, pkg_map=pkg_map, places=ids, reset_start=True, max_goals=len(ids),
                                 budget_s=math.inf, clock=clock, sleep=sleep)
                    if r["goals"] or r["nav2"] == "ok" or clock() >= deadline:
                        break
            if (st := procs.status())["state"] != "running":  # its last goals say nothing about Nav2
                raise EvalError(f"the bringup ended during the drives with {n} people; log {st['log']}:\n{st['log_tail']}")
        finally:
            procs.stop()
        out["rows"].append(summary(n, r))
        write()
    return {**out, "people_json": str(path)}


def table(rows: list[dict[str, Any]]) -> str:
    head = ("people", "reached", "min gap [m]", "freezes", "time [s]")
    body = [(str(r["people"]), f"{r['reached']}/{r['tried']}" + (f" ({len(r['not_run'])} not run)" if r["not_run"] else ""),
             "-" if r["min_gap_m"] is None else f"{r['min_gap_m']:.2f}", str(r["freezes"]), f"{r['elapsed_s']:.0f}")
            for r in rows]
    w = [max(len(row[i]) for row in (head, *body)) for i in range(len(head))]
    return "\n".join("  ".join(c.rjust(k) for c, k in zip(row, w)) for row in (head, *body))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nav2_people_eval", description="Nav2 in the same scene with different numbers of people walking about")
    ap.add_argument("scene", help="scene folder (or its name under $AGENTIC_SIM_WORLD_GEN_OUT); its spec needs \"actors\": true")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--people", default="0,2,4", help="numbers of people, comma-separated (default 0,2,4)")
    ap.add_argument("--seed", type=int, default=0, help="where the people go")
    ap.add_argument("--places", help="ids of the places to drive to, comma-separated (default: all but the start)")
    ap.add_argument("--repeat", type=int, default=1, help="go through the places this many times")
    a = ap.parse_args(argv)
    try:
        counts = [int(v) for v in a.people.split(",")]
    except ValueError:
        ap.error("--people takes numbers, e.g. 0,2,4")
    if min(counts) < 0 or a.repeat < 1:
        ap.error("--people takes numbers from 0 on, --repeat from 1 on")
    for s in (signal.SIGTERM, signal.SIGHUP):  # through the finally that stops the bringup
        if signal.getsignal(s) != signal.SIG_IGN:  # nohup
            signal.signal(s, lambda num, _: sys.exit(128 + num))
    try:
        r = compare(a.scene, a.isaac_python, counts, a.seed, a.places.split(",") if a.places else None, a.repeat)
    except (EvalError, OutputsError) as e:
        print(f"nav2_people_eval: {e}", file=sys.stderr)
        return 1
    print(table(r["rows"]))
    for row in r["rows"]:
        if "next" in row:
            print(f"{row['people']} people: {row['next']}")
    print(r["people_json"])
    return 1 if any(row["not_run"] for row in r["rows"]) else 0


if __name__ == "__main__":
    sys.exit(main())
