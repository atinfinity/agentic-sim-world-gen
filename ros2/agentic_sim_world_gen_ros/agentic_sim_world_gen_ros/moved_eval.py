"""nav2_moved_eval: the map stays as it was, the furniture has moved: localization and Nav2 for each amount.

    agentic-sim-world-gen moved-copies <scene> --pieces 0,2,4,8 --distance 0.5,1.5 --seed 0
    nav2_moved_eval <scene> --isaac-python <venv>/bin/python

For each copy in <scene>/moved/ it starts the scene's own package (the old map) with the copy in the simulator, drives
to the places from the start pose (nav2_eval with reset_start), and stops. A place that has furniture on it in the
copy, or that is cut off, is left out and counted apart. Writes <scene>/nav2_eval/moved.json and prints a table.
Same environment as agentic-sim-world-gen-ros-mcp: the scene's package built and sourced, no other bringup running.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import bringup_eval, outputs
from .nav2_eval import EVAL_DIR, EvalError, _pick_places, check_map_fresh
from .outputs import OutputsError

DIR = "moved"  # of agentic-sim-world-gen moved-copies
FILE = "moved.json"


def copies(scene: str, pieces: list[int] | None) -> list[dict[str, Any]]:
    """moved.json of each copy with its folder, fewest moved pieces first."""
    d = outputs.resolve_scene(scene) / DIR
    try:
        rows = [{**json.loads(p.read_text(encoding="utf-8")), "dir": str(p.parent)} for p in d.glob(f"*/{FILE}")]
    except (OSError, ValueError) as e:
        raise EvalError(f"cannot read the copies in {d}: {e}") from None
    rows = sorted((r for r in rows if pieces is None or r["moved"] in pieces), key=lambda r: r["moved"])
    missing = set(pieces or ()) - {r["moved"] for r in rows}
    if missing or not rows:
        raise EvalError(f"no copy with {', '.join(map(str, sorted(missing))) or 'any'} moved pieces in {d}: "
                        "run agentic-sim-world-gen moved-copies")
    return rows


def summary(copy: dict[str, Any], lost: list[str], result: dict[str, Any] | None) -> dict[str, Any]:
    goals = result["goals"] if result else []
    off = [g for g in goals if "loc_error_mean_m" in g]
    t = sum(g["elapsed_s"] for g in off)
    return {
        "moved": copy["moved"], "of": copy["of"], "pieces": [m["id"] for m in copy["moves"]],
        "mean_distance_m": round(sum(m["distance_m"] for m in copy["moves"]) / len(copy["moves"]), 2) if copy["moves"] else None,
        "tried": len(goals), "reached": sum(g["status"] == "reached" for g in goals), "rate": result["rate"] if result else None,
        # of the whole driving time, not of the goals: a short drive counts for less
        "loc_error_mean_m": round(sum(g["loc_error_mean_m"] * g["elapsed_s"] for g in off) / t, 3) if t else None,
        "loc_error_max_m": max((g["loc_error_max_m"] for g in off), default=None),
        "lost": {i: copy["lost_places"][i] for i in lost},
        "not_run": result["not_run"] if result else [], "goals": goals,
        **({"next": result["next"]} if result and result["not_run"] else {}),
    }


def compare(scene: str, isaac_python: str, pieces: list[int] | None = None, places: list[str] | None = None,
            repeat: int = 1, *, make_client: Callable[[str], Any] = bringup_eval.nav2_client,
            clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """One bringup and evaluation per copy. moved.json is written after each, so a later failure keeps the rows
    before it."""
    pkg, info, todo = outputs.ros2_package(scene), outputs.eval_inputs(scene), copies(scene, pieces)
    for c in todo:
        try:
            check_map_fresh(outputs.eval_inputs(c["dir"])["nav_map"], Path(pkg["path"]) / "maps" / "map.pgm")
        except EvalError as e:
            raise EvalError(f"{c['dir']}: {e}. If the scene's map was made again after the copies, run agentic-sim-world-gen "
                            "moved-copies again") from None
        d = Path(c["dir"])
        if not (d / "scene.usda").is_file():
            raise EvalError(f"{d} has no scene.usda: run agentic-sim-world-gen moved-copies again, without --no-compose")
        robots = [f.read_bytes() if (f := s / "ros" / "robot.json").is_file() else None for s in (d, Path(info["scene"]))]
        if None in robots or robots[0] != robots[1]:
            raise EvalError(f"{d} has another robot or start pose than the scene, or one has no ros/robot.json: "
                            "run agentic-sim-world-gen moved-copies again")
    ids = [p["id"] for p in _pick_places(info["places"], places)]
    bringup_eval.check_free()
    out: dict[str, Any] = {"scene": info["scene"], "seed": todo[0]["seed"], "distance": todo[0]["distance"],
                           "places": ids, "repeat": repeat, "rows": []}
    path = Path(info["scene"]) / EVAL_DIR / FILE
    bringup_eval.write_json(path, out)  # not the rows of an earlier run, should the first copy fail
    for c in todo:
        lost = [i for i in ids if i in c["lost_places"]]
        go = [i for i in ids if i not in lost] * repeat
        r = None
        if go:
            print(f"{c['moved']} moved pieces: starting", file=sys.stderr, flush=True)
            r = bringup_eval.run(pkg, c["dir"], go, isaac_python, f"{c['moved']} moved pieces",
                                 make_client=make_client, clock=clock, sleep=sleep)
        out["rows"].append(summary(c, lost, r))
        bringup_eval.write_json(path, out)
    return {**out, "moved_json": str(path)}


def table(rows: list[dict[str, Any]]) -> str:
    def m(v: float | None, digits: int) -> str:
        return "-" if v is None else f"{v:.{digits}f}"

    return bringup_eval.columns(
        ("moved", "mean shift [m]", "reached", "blocked places", "loc. error mean [m]", "max [m]"),
        [(f"{r['moved']} of {r['of']}", m(r["mean_distance_m"], 2), bringup_eval.reached(r), str(len(r["lost"])),
          m(r["loc_error_mean_m"], 3), m(r["loc_error_max_m"], 3)) for r in rows])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nav2_moved_eval", description="localization and Nav2 with the old map after furniture moved")
    ap.add_argument("scene", help="scene folder (or its name under $AGENTIC_SIM_WORLD_GEN_OUT) with the copies of agentic-sim-world-gen moved-copies")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--pieces", help="only the copies with these numbers of moved pieces, comma-separated (default: all)")
    ap.add_argument("--places", help="ids of the places to drive to, comma-separated (default: all but the start)")
    ap.add_argument("--repeat", type=int, default=1, help="go through the places this many times")
    a = ap.parse_args(argv)
    try:
        pieces = [int(v) for v in a.pieces.split(",")] if a.pieces is not None else None
    except ValueError:
        ap.error("--pieces takes numbers, e.g. 0,2,4")
    if a.repeat < 1:
        ap.error("--repeat takes numbers from 1 on")
    bringup_eval.stop_on_signals()
    try:
        r = compare(a.scene, a.isaac_python, pieces, a.places.split(",") if a.places else None, a.repeat)
    except (EvalError, OutputsError) as e:
        print(f"nav2_moved_eval: {e}", file=sys.stderr)
        return 1
    print(table(r["rows"]))
    for row in r["rows"]:
        for i, why in row["lost"].items():
            print(f"{row['moved']} moved: {i} left out, " + (f"{', '.join(why['blocked_by'])} on it" if "blocked_by" in why else "cut off"))
        if "next" in row:
            print(f"{row['moved']} moved: {row['next']}")
    print(r["moved_json"])
    return 1 if any(row["not_run"] for row in r["rows"]) else 0


if __name__ == "__main__":
    sys.exit(main())
