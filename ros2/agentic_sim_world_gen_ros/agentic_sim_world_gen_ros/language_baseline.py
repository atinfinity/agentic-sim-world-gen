"""The baseline of nav2_language_eval: drive to the place whose name is in the instruction.

It looks for the labels of nav/places.json in the instruction, takes the longest one (the first place of several with
the same label), drives there with Nav2 and says it is done. No label in the instruction: it gives up. It never looks at
the camera, so it cannot tell two tables apart, nor find what has no place.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import bringup_eval
from .nav2_eval import _goal_of, time_limit_s


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def choose(instruction: str, places: list[dict[str, Any]]) -> dict[str, Any] | None:
    said, best = words(instruction), None
    for p in places:
        name = words(str(p.get("label") or ""))
        if p.get("kind") == "start" or not name:
            continue
        if any(said[i:i + len(name)] == name for i in range(len(said))) and (best is None or len(name) > best[0]):
            best = (len(name), p)
    return best[1] if best else None


def main(argv: list[str] | None = None, *, make_client: Callable[[str], Any] = bringup_eval.nav2_client) -> int:
    ap = argparse.ArgumentParser(prog="language_baseline")
    ap.add_argument("--places", required=True, type=Path)
    ap.add_argument("--instruction", required=True)
    a = ap.parse_args(argv)
    place = choose(a.instruction, json.loads(a.places.read_text(encoding="utf-8"))["places"])
    if place is None:
        print("no place is named in the instruction")
        return 1
    print(f"driving to {place['id']} ({place['label']})", flush=True)
    goal = _goal_of(place)
    with make_client(str(a.places.resolve().parent.parent)) as c:
        until = time.monotonic() + 10.0
        while not c.clock_seen() and time.monotonic() < until:  # go() measures its limit on /clock
            time.sleep(0.1)
        plan = c.plan(goal)
        r = c.go(goal, time_limit_s(plan["length_m"]), lambda *_: False) if plan["ok"] else {"status": "no plan", **plan}
    print(r["status"], r.get("error_code"), r.get("error_msg"))
    return 0 if r["status"] == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
