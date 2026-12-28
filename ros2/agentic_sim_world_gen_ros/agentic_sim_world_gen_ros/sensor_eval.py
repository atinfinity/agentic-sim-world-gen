"""nav2_sensor_eval: the same scene and goals while the sensors get worse step by step.

    nav2_sensor_eval <scene> --isaac-python <venv>/bin/python --scan-drop 0.5,0.9 --odom-drift 0.1,0.2,0.3 --seed 1

First with good sensors, then with each share of lost /scan rays, then with each odometry drift (one error at a time).
For each it starts the scene's bringup, drives to the places from the start pose (nav2_eval with reset_start), and stops
the bringup. Writes <scene>/nav2_eval/sensors.json and prints a table. What the numbers mean: ros_run.py --scan-drop,
--odom-drift; they are not those of a real sensor. Same environment as agentic-sim-world-gen-ros-mcp: the scene's package built and
sourced, no other bringup running.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import bringup_eval, outputs
from .nav2_eval import EVAL_DIR, EvalError, _pick_places, check_map_fresh
from .outputs import OutputsError

FILE = "sensors.json"


def name(drop: float, drift: float) -> str:
    return f"scan_drop {drop:g}, odom_drift {drift:g}"


def summary(drop: float, drift: float, result: dict[str, Any]) -> dict[str, Any]:
    goals = result["goals"]
    return {"scan_drop": drop, "odom_drift": drift, "tried": len(goals), "reached": sum(g["status"] == "reached" for g in goals),
            "rate": result["rate"], "amcl_error_end_max_m": max((g["amcl_error_end_m"] for g in goals if "amcl_error_end_m" in g), default=None),
            "freezes": sum(g.get("freezes", 0) for g in goals),
            "elapsed_s": round(sum(g.get("elapsed_s", 0.0) for g in goals), 1),
            "not_run": result["not_run"], "goals": goals,
            **({"next": result["next"]} if result["not_run"] else {})}


def compare(scene: str, isaac_python: str, drops: list[float], drifts: list[float], seed: int = 0,
            places: list[str] | None = None, repeat: int = 1, *, make_client: Callable[[str], Any] = bringup_eval.nav2_client,
            clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """One bringup and evaluation with good sensors, then one per share in drops and one per share in drifts.
    sensors.json is written after each, so a later failure keeps the rows before it."""
    pkg, info = outputs.ros2_package(scene), outputs.eval_inputs(scene)
    check_map_fresh(info["nav_map"], Path(pkg["path"]) / "maps" / "map.pgm")
    ids = [p["id"] for p in _pick_places(info["places"], places)] * repeat
    bringup_eval.check_free()
    out: dict[str, Any] = {"scene": info["scene"], "seed": seed, "places": ids, "rows": []}
    path = Path(info["scene"]) / EVAL_DIR / FILE
    bringup_eval.write_json(path, out)  # not the rows of an earlier run, should the first level fail
    for drop, drift in [(0.0, 0.0), *((d, 0.0) for d in drops if d), *((0.0, d) for d in drifts if d)]:
        what = name(drop, drift)

        def wait(c: Any, *rest: Any, what: str = what, worse: bool = bool(drop or drift)) -> None:
            bringup_eval.wait_clock(c, *rest, what, lambda: not worse or c.sensors_worse(),
                                    "nothing on /ground_truth/odom: is the package from an older version? run ros2-pkg and colcon build again")

        print(f"{what}: starting", file=sys.stderr, flush=True)
        r = bringup_eval.run(pkg, scene, ids, isaac_python, what,
                             {"scan_drop": f"{drop:g}", "odom_drift": f"{drift:g}", "sensor_seed": str(seed)},
                             make_client=make_client, wait=wait, clock=clock, sleep=sleep)
        out["rows"].append(summary(drop, drift, r))
        bringup_eval.write_json(path, out)
    return {**out, "sensors_json": str(path)}


def table(rows: list[dict[str, Any]]) -> str:
    return bringup_eval.columns(
        ("scan drop", "odom drift", "reached", "max AMCL error [m]", "freezes", "time [s]"),
        [(f"{r['scan_drop']:g}", f"{r['odom_drift']:g}", bringup_eval.reached(r),
          "-" if r["amcl_error_end_max_m"] is None else f"{r['amcl_error_end_max_m']:.2f}", str(r["freezes"]),
          f"{r['elapsed_s']:.0f}") for r in rows])


def _shares(ap: argparse.ArgumentParser, name: str, text: str) -> list[float]:
    try:
        out = [float(v) for v in text.split(",")]
    except ValueError:
        out = []
    if not out or not all(0 <= v < 1 for v in out):
        ap.error(f"{name} takes shares from 0 to less than 1, e.g. 0.1,0.2")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nav2_sensor_eval", description="Nav2 in the same scene while /scan and /odom get worse")
    ap.add_argument("scene", help="scene folder (or its name under $AGENTIC_SIM_WORLD_GEN_OUT)")
    ap.add_argument("--scan-drop", default="0.5,0.9", help="shares of the /scan rays that are lost, comma-separated (default 0.5,0.9)")
    ap.add_argument("--odom-drift", default="0.1,0.2,0.3", help="shares by which /odom is wrong, comma-separated (default 0.1,0.2,0.3)")
    ap.add_argument("--seed", type=int, default=0, help="which rays are lost, which way /odom drifts")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--places", help="ids of the places to drive to, comma-separated (default: all but the start)")
    ap.add_argument("--repeat", type=int, default=1, help="go through the places this many times")
    a = ap.parse_args(argv)
    drops, drifts = _shares(ap, "--scan-drop", a.scan_drop), _shares(ap, "--odom-drift", a.odom_drift)
    if a.repeat < 1:
        ap.error("--repeat takes numbers from 1 on")
    bringup_eval.stop_on_signals()
    try:
        r = compare(a.scene, a.isaac_python, drops, drifts, a.seed, a.places.split(",") if a.places else None, a.repeat)
    except (EvalError, OutputsError) as e:
        print(f"nav2_sensor_eval: {e}", file=sys.stderr)
        return 1
    print(table(r["rows"]))
    for row in r["rows"]:
        if "next" in row:
            print(f"{name(row['scan_drop'], row['odom_drift'])}: {row['next']}")
    print(r["sensors_json"])
    return 1 if any(row["not_run"] for row in r["rows"]) else 0


if __name__ == "__main__":
    sys.exit(main())
