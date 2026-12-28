"""nav2_fail_search: vary a scene until Nav2 fails in it, then make it smaller while it still fails.

    nav2_fail_search search <spec.json> -o <folder> --cli-command <venv>/bin/agentic-sim-world-gen
    nav2_fail_search test <folder>/<name>_fail.json -o <folder> --cli-command <venv>/bin/agentic-sim-world-gen [--isaac-python <venv>/bin/python]

A failure: the scene's map says that the robot can stand at a place and get there, and Nav2 does not bring it there in
most of the runs. Two parameters are varied: --scales (the room, its openings and the positions of the objects times a
number, the objects keep their size: every aisle gets narrower) and --furniture (how many of the objects stay).

The search drives in bringup.launch.py loopback:=true: Nav2 and the scene's map, no simulator and no GPU. Every scene
is made, built and started anew, so this needs a sourced ROS 2 with nav2_loopback_sim and colcon, and no other bringup.
`test` runs the scene it found again, in Isaac Sim with --isaac-python.

Exit codes. search: 0 it wrote a <name>_fail.json, 1 no place was missed repeatedly. test: 0 Nav2 arrives, 1 it still
fails. Both: 2 it could not run.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import bringup_eval, generate, outputs
from .nav2_eval import EvalError, _pick_places, check_map_fresh
from .outputs import OutputsError

KEY = "nav2_fail"  # in the spec file that the search writes; agentic-sim-world-gen does not read it
SCALES = "1,0.85,0.7,0.65"
RADIUS_M = 0.105  # turtlebot3_burger, add-robot's default model
CROP_M = 0.5  # the room gets smaller in steps of this
MIN_ROOM_M = 1.5
MAX_FIXES = 10
MARK = ".nav2_fail_search"  # in the scene folders that it made; under -o, the folder of its builds
# the layout check's lines in the log of `agentic-sim-world-gen resolve`
ISSUE = re.compile(r"^  ! \[(?:overlap|out_of_room|hits_\w+)\] ([^:]+):", re.MULTILINE)


class NoScene(Exception):
    """This variant is not a scene to drive in (message says why)."""


def drop(spec: dict[str, Any], ids: set[str]) -> dict[str, Any]:
    """Without these objects and those placed by them (a chair facing a dropped table)."""
    ids, objects = set(ids), spec["objects"]

    def refers(o: dict[str, Any]) -> bool:
        lay = o.get("layout") or {}
        refs = {lay.get(k) for k in ("in_front_of", "next_to", "on", "facing")}
        return bool(ids & (refs | {(o.get("fill") or {}).get("on"), o.get("covers")}))

    while more := {o["id"] for o in objects if o["id"] not in ids and refers(o)}:
        ids |= more
    return {**spec, "objects": [o for o in objects if o["id"] not in ids]}


def _ids(spec: dict[str, Any]) -> list[str]:
    return [o["id"] for o in spec["objects"]]


def base_spec(spec: dict[str, Any], radius: float) -> dict[str, Any]:
    """The start of the search: without what is said about the scene as it was, for a robot of this radius."""
    room = spec.get("room") or {}
    if not (room.get("width") and room.get("depth")) or room.get("levels") or room.get("columns") or spec.get("outdoor"):
        raise EvalError("the spec needs a rectangular room (width and depth) on one level, without columns")
    out = {k: v for k, v in spec.items() if k not in (KEY, "requirements", "assumptions", "layout_options", "notes", "sdg")}
    out = copy.deepcopy(out)
    out.setdefault("objects", [])
    # nav-map's radius: with its default of 0.3 m, the places a small robot fits in would not be on the list
    out["purpose"] = {"name": "amr", **(out.get("purpose") or {})}
    out["purpose"].setdefault("robot_radius", radius)
    out["purpose"].pop("targets", None)  # they may be dropped
    out["auto_fix"] = False  # it widens the aisles again
    return out


def cut_opening(room: dict[str, Any]) -> str | None:
    """An opening that is not whole within its wall: agentic-sim-world-gen cuts it off there without a word."""
    for o in room.get("openings") or []:
        length, half = room["width" if o["wall"] in ("south", "north") else "depth"], o.get("width", 0.8) / 2
        if o["offset"] - half < -1e-6 or o["offset"] + half > length + 1e-6:
            return f"the {o.get('kind', 'door')} in the {o['wall']} wall does not fit"
    return None


def vary(spec: dict[str, Any], scale: float, furniture: int | None, seed: int) -> dict[str, Any]:
    out = copy.deepcopy(spec)
    if furniture is not None:
        order = _ids(out)
        random.Random(seed).shuffle(order)
        for i in order:
            if len(out["objects"]) <= furniture:
                break
            if i in _ids(out):
                out = drop(out, {i})
    room = out["room"]
    for k in ("width", "depth"):
        room[k] = round(room[k] * scale, 3)
    for o in room.get("openings") or []:
        o["offset"] = round(o["offset"] * scale, 3)
    for o in out["objects"]:
        if o.get("position"):
            o["position"] = [round(v * scale, 3) for v in o["position"]]
    return out


def build(package: str, name: str, work: Path) -> None:
    """colcon build into a folder of its own, and on the path of this process's launches."""
    work = work / name
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    p = subprocess.run(
        ["colcon", "--log-base", str(work / "log"), "build", "--base-paths", package, "--build-base", str(work / "build"),
         "--install-base", str(work / "install")], capture_output=True, text=True)
    if p.returncode:
        raise EvalError(f"colcon build {package}:\n{(p.stdout + p.stderr)[-2000:]}")
    paths = [v for v in os.environ.get("AMENT_PREFIX_PATH", "").split(os.pathsep) if v]
    here = str(work / "install" / name)
    os.environ["AMENT_PREFIX_PATH"] = os.pathsep.join([here, *(v for v in paths if v != here)])


def inputs(scene: str, places: list[str] | None) -> tuple[dict[str, Any], list[str]]:
    """(the scene's package, ids of the places to drive to)."""
    pkg, info = outputs.ros2_package(scene), outputs.eval_inputs(scene)
    check_map_fresh(info["nav_map"], Path(pkg["path"]) / "maps" / "map.pgm")
    return pkg, [p["id"] for p in _pick_places(info["places"], places)]


class Driver:
    """Makes a spec's scene and drives in it."""

    def __init__(self, command: list[str], root: Path, robot: str = "", isaac_python: str = ""):
        self.command, self.root, self.robot, self.isaac_python = command, root, robot, isaac_python
        self.stage = "isaac" if isaac_python else "loopback"
        self.runs = 0

    def client(self, scene: str) -> Any:
        from .nav2_client import LoopbackClient, Nav2Client

        return Nav2Client(scene) if self.stage == "isaac" else LoopbackClient(scene)

    def make(self, spec: dict[str, Any], name: str, fix: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
        """(the spec, generate()'s result). fix: leave out what no longer fits, one object of each overlap.
        It replaces the scenes that it made itself, no others."""
        scene = self.root / name
        if scene.exists() and not (scene / MARK).exists():
            raise EvalError(f"{scene} exists and nav2_fail_search did not make it: give another folder with -o")
        if cut := cut_opening(spec["room"]):
            raise NoScene(cut)
        for _ in range(MAX_FIXES):
            try:
                made = generate.generate(self.command, self.root, json.dumps(spec, ensure_ascii=False), name,
                                         robot=self.robot, replace=True)
            except generate.StageError as e:
                if e.stage == "input" or e.message.startswith("cannot run "):  # no variant would do better
                    raise EvalError(e.message) from e
                raise NoScene(f"{e.stage}: {e.message}") from e
            (scene / MARK).touch()
            log = Path(made["log_path"]).read_text(encoding="utf-8")
            issues = [[i.strip().split(".")[0] for i in ids.split(",")] for ids in ISSUE.findall(log)]
            if not issues:
                return spec, made
            have = set(_ids(spec))
            left = spec
            for ids in issues:
                # the later one, or the one that fewer others stand by
                ids = [i for i in ids if i in have]
                if ids and all(i in _ids(left) for i in ids):
                    left = max((drop(left, {i}) for i in reversed(ids)), key=lambda s: len(s["objects"]))
            if not fix or left is spec:
                raise NoScene("the objects do not fit: " + "; ".join(", ".join(i) for i in issues))
            spec = left
        raise NoScene("the objects still do not fit")

    def drive(self, made: dict[str, Any], places: list[str] | None, repeat: int) -> list[dict[str, Any]]:
        pkg, ids = inputs(made["scene_dir"], places)
        if not ids:
            return []
        self.runs += len(ids) * repeat
        r = bringup_eval.run(pkg, made["scene_dir"], ids * repeat, self.isaac_python, made["package_name"],
                             None if self.isaac_python else {"sim": "false", "loopback": "true"}, make_client=self.client)
        if r["not_run"]:
            raise EvalError(f"{made['scene_dir']}: {len(r['not_run'])} drives not run: {r.get('next')}")
        return r["goals"]

    def build(self, made: dict[str, Any]) -> None:
        build(made["package_path"], made["package_name"], self.root / MARK)


def assets(scene: str) -> dict[str, str]:
    """object id -> the asset that its query found."""
    d = json.loads((Path(scene) / "scene.resolved.json").read_text(encoding="utf-8"))
    return {p["object_id"]: p["candidates"][p["selected"]]["id"] for p in d["placements"] if p.get("selected") is not None}


def failed(goal: dict[str, Any]) -> bool:
    """Not a failure of Nav2's when the localization was off."""
    return goal["status"] != "reached" and not goal.get("suspect")


def most(repeat: int) -> int:
    return repeat // 2 + 1


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _brief(goals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = ("id", "status", "suspect", "elapsed_s", "length_m", "dist_to_goal_m", "end", "error_code", "error_msg")
    return [{k: g[k] for k in keys if g.get(k) is not None} for g in goals]


def find(driver: Driver, spec: dict[str, Any], name: str, scales: list[float], furniture: list[int | None], seed: int,
         repeat: int, note: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None:
    """The first variant with a place that Nav2 misses in most of `repeat` runs: from the widest on, from the least
    furniture on. Each place gets one run; those it missed get the others."""
    skipped, drove = "", False
    for scale in scales:
        for count in furniture:
            row: dict[str, Any] = {"scale": scale, "furniture": count}
            tag = f"{name}_s{round(scale * 100):03d}_f{'all' if count is None else count}"
            try:
                s, made = driver.make(vary(spec, scale, count, seed), tag)
            except NoScene as e:
                skipped = str(e)
                note({**row, "skipped": skipped})
                continue
            driver.build(made)
            goals = driver.drive(made, None, 1)
            drove = drove or bool(goals)
            missed = [g["id"] for g in goals if failed(g)]
            if missed and repeat > 1:
                goals += driver.drive(made, missed, repeat - 1)
            fails = {i: sum(failed(g) for g in goals if g["id"] == i) for i in missed}
            sure = [i for i in missed if fails[i] >= most(repeat)]
            note({**row, "objects": len(s["objects"]), "room": [s["room"]["width"], s["room"]["depth"]],
                  "places": len({g["id"] for g in goals}), "fails": fails, "goals": _brief(goals)})
            if sure:
                place = max(sure, key=lambda i: fails[i])
                return {"spec": s, "place": place, "parameters": {"scale": scale, "furniture": len(s["objects"]), "seed": seed},
                        "goals": [g for g in goals if g["id"] == place], "assets": assets(made["scene_dir"])}
    if not drove:
        raise EvalError("Nav2 drove in none of the variants: " + (skipped or "their maps have no place that the robot can reach"))
    return None


def shrink(driver: Driver, hit: dict[str, Any], name: str, repeat: int, note: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """find()'s result, for the smallest spec found in which Nav2 still misses the place in most runs."""
    spec, place, hit = hit["spec"], hit["place"], dict(hit)
    tried: set[str] = set()  # none of them failed, or the search would have gone on from it

    def fails(s: dict[str, Any], what: str) -> bool:
        key = json.dumps(s)
        if key in tried:
            return False
        tried.add(key)
        row = {"try": what, "objects": len(s["objects"]), "room": [s["room"]["width"], s["room"]["depth"]]}
        try:
            _, made = driver.make(s, f"{name}_try", fix=False)
        except NoScene as e:
            note({**row, "skipped": str(e)})
            return False
        if place not in [p["id"] for p in made["places"]]:
            note({**row, "skipped": f"the map has no {place}"})
            return False
        driver.build(made)
        got = driver.drive(made, [place], repeat)
        k = sum(map(failed, got))
        note({**row, "fails": {place: k}, "goals": _brief(got)})
        if k >= most(repeat):
            hit.update(spec=s, goals=got, assets=assets(made["scene_dir"]))
        return k >= most(repeat)

    goal = place.partition(":")[2].split(".")[0]  # dock:<object>
    # halves, quarters, ... of the objects at once, down to one
    size = len(spec["objects"])
    while size:
        ids, i = _ids(spec), 0
        while i < len(ids):
            part = {v for v in ids[i:i + size] if v in _ids(spec) and v != goal}
            less = drop(spec, part) if part else spec
            if part and (goal not in _ids(spec) or goal in _ids(less)) and fails(less, "without " + ", ".join(sorted(part))):
                spec = less
            i += size
        size //= 2
    for side in ("width", "depth"):
        while (to := round(spec["room"][side] - CROP_M, 3)) >= MIN_ROOM_M:
            less = {**spec, "room": {**spec["room"], side: to}}
            if not fails(less, f"{side} {to:g} m"):
                break
            spec = less
    return hit


def table(rows: list[dict[str, Any]]) -> str:
    body = []
    for r in rows:
        if "skipped" in r:
            body.append((f"{r['scale']:g}", "-", "all" if r["furniture"] is None else str(r["furniture"]), "-", "no scene: " + r["skipped"].splitlines()[-1][:80]))
        else:
            body.append((f"{r['scale']:g}", f"{r['room'][0]:g} x {r['room'][1]:g}", str(r["objects"]), str(r["places"]),
                         ", ".join(f"{i} {k}/{sum(g['id'] == i for g in r['goals'])}" for i, k in r["fails"].items()) or "none"))
    return bringup_eval.columns(("scale", "room [m]", "objects", "places", "missed (runs)"), body)


def search(driver: Driver, path: Path, scales: list[float], furniture: list[int | None], seed: int, repeat: int,
           radius: float) -> tuple[Path | None, dict[str, Any]]:
    """(the spec file of the small failing scene or None, what was tried). <name>_search.json is written after each try."""
    source = json.loads(path.read_text(encoding="utf-8"))
    name = str(source.get("name") or path.stem)
    spec = base_spec(source, radius)
    driver.root.mkdir(parents=True, exist_ok=True)
    out: dict[str, Any] = {"source": str(path), "repeat": repeat, "seed": seed, "search": [], "shrink": []}

    def note(kind: str) -> Callable[[dict[str, Any]], None]:
        def add(row: dict[str, Any]) -> None:
            out[kind].append(row)
            bringup_eval.write_json(driver.root / f"{name}_search.json", out)
            _say(f"{kind}: " + json.dumps({k: v for k, v in row.items() if k != "goals"}, ensure_ascii=False))
        return add

    hit = find(driver, spec, name, scales, furniture, seed, repeat, note("search"))
    if hit is None:
        return None, out
    file = driver.root / f"{name}_fail.json"

    def write(hit: dict[str, Any]) -> None:
        bringup_eval.write_json(file, _found(driver, hit, name, path.name, repeat))

    write(hit)  # shrinking can still go wrong
    write(shrink(driver, hit, name, repeat, note("shrink")))
    return file, out


def _found(driver: Driver, hit: dict[str, Any], name: str, source: str, repeat: int) -> dict[str, Any]:
    small = hit["spec"]
    return {**small, "name": f"{name}_fail", KEY: {
        "place": hit["place"], "repeat": repeat, "robot": driver.robot, "from": source,
        "parameters": {**hit["parameters"], "objects": len(small["objects"]),
                       "room": [small["room"]["width"], small["room"]["depth"]]},
        "found": {"stage": driver.stage, "drives": driver.runs, "assets": hit["assets"], "goals": _brief(hit["goals"])}}}


def test(driver: Driver, path: Path, repeat: int | None = None) -> dict[str, Any]:
    """Drive to the place of a spec that search() wrote. {place, fails, repeat, ok, goals}; ok: Nav2 got there in most runs."""
    spec = json.loads(path.read_text(encoding="utf-8"))
    if KEY not in spec:
        raise EvalError(f"{path} has no \"{KEY}\": give the _fail.json that `nav2_fail_search search` wrote")
    info = spec[KEY]
    repeat, driver.robot = repeat or info["repeat"], driver.robot or info["robot"]
    try:
        _, made = driver.make(spec, spec["name"], fix=False)
    except NoScene as e:
        raise EvalError(str(e)) from e
    now = assets(made["scene_dir"])
    if other := [f"{i}: {a} -> {now.get(i)}" for i, a in info["found"]["assets"].items() if now.get(i) != a]:
        _say("note: other assets than when the scene was found: " + ", ".join(other))
    driver.build(made)
    goals = driver.drive(made, [info["place"]], repeat)
    bad = [g for g in goals if g.get("suspect")]
    if bad:
        raise EvalError(f"the localization was off in {len(bad)} of {repeat} runs: they say nothing about the scene")
    k = sum(map(failed, goals))
    out = {"stage": driver.stage, "place": info["place"], "repeat": repeat, "fails": k, "ok": k < most(repeat),
           "goals": _brief(goals)}
    bringup_eval.write_json(driver.root / f"{spec['name']}_test_{driver.stage}.json", out)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nav2_fail_search", description="Find a small scene in which Nav2 fails, and run it again as a test")
    sub = ap.add_subparsers(dest="do", required=True)
    se = sub.add_parser("search", help="vary a spec until Nav2 fails, then shrink it; writes <name>_fail.json: exit code 0 it did, 1 no repeated failure, "
                                       "2 it could not run")
    te = sub.add_parser("test", help="run a <name>_fail.json again: exit code 0 Nav2 arrives, 1 it fails, 2 it could not run")
    for p in (se, te):
        p.add_argument("spec", type=Path)
        p.add_argument("-o", "--out", type=Path, required=True, help="folder for the scenes, builds and results")
        p.add_argument("--cli-command", default="agentic-sim-world-gen", help="how to run agentic-sim-world-gen (default: agentic-sim-world-gen)")
        p.add_argument("--robot", default="", help="add-robot's --model (default: turtlebot3_burger)")
    se.add_argument("--robot-radius", type=float, default=RADIUS_M,
                    help=f"the map's places are where a robot of this radius [m] fits (default {RADIUS_M}; the spec's purpose.robot_radius comes first)")
    se.add_argument("--scales", default=SCALES, help=f"the room and the positions times this, comma-separated (default {SCALES})")
    se.add_argument("--furniture", default="all", help="numbers of objects to keep, comma-separated, or all (default all)")
    se.add_argument("--seed", type=int, default=0, help="which objects stay")
    se.add_argument("--repeat", type=int, default=3, help="runs per place; it counts when most fail (default 3)")
    te.add_argument("--repeat", type=int, help="runs (default: as in the search)")
    te.add_argument("--isaac-python", default="", help="the pip Isaac Sim's <venv>/bin/python: drive there instead of in the loopback")
    a = ap.parse_args(argv)
    if a.repeat is not None and a.repeat < 1:
        ap.error("--repeat takes numbers from 1 on")
    bringup_eval.stop_on_signals()
    try:
        command = shlex.split(a.cli_command)
    except ValueError as e:
        ap.error(f"--cli-command: {e}")
    driver = Driver(command, a.out.expanduser().resolve(), a.robot, getattr(a, "isaac_python", ""))
    try:
        bringup_eval.check_free()
        if a.do == "test":
            r = test(driver, a.spec, a.repeat)
            for g in r["goals"]:
                print(f"{g['id']}  {g['status']}  {g.get('dist_to_goal_m', '-')} m from the goal")
            print(f"{'PASS' if r['ok'] else 'FAIL'}: Nav2 missed {r['place']} in {r['fails']} of {r['repeat']} runs ({r['stage']})")
            return 0 if r["ok"] else 1
        try:
            scales = sorted({float(v) for v in a.scales.split(",")}, reverse=True)
            counts = sorted({None if v == "all" else int(v) for v in a.furniture.split(",")}, key=lambda v: (v is None, v or 0))
        except ValueError:
            ap.error("--scales takes numbers, --furniture numbers or all, e.g. 1,0.8 and 5,all")
        if min(scales) <= 0 or any(v is not None and v < 0 for v in counts):
            ap.error("--scales takes numbers over 0, --furniture from 0 on")
        file, out = search(driver, a.spec, scales, counts, a.seed, a.repeat, a.robot_radius)
    except (EvalError, OutputsError, OSError, ValueError) as e:
        print(f"nav2_fail_search: {e}", file=sys.stderr)
        return 2
    except Exception:  # not Python's exit code 1: here it means something else
        traceback.print_exc()
        return 2
    print(table(out["search"]))
    if file is None:
        n = sum("skipped" in r for r in out["search"])
        print("no repeated failure: try smaller --scales" + (f" ({n} of {len(out['search'])} variants could not be made)" if n else ""))
        for old in driver.root.glob("*_fail.json"):
            print(f"{old} is from an earlier search")
        return 1
    info = json.loads(file.read_text(encoding="utf-8"))[KEY]
    print(f"Nav2 misses {info['place']}: {json.dumps(info['parameters'])}")
    print(file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
