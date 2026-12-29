"""bag_world: make a room from a rosbag2, drive the same route in it and compare.

    bag_world record <scene> --isaac-python <venv>/bin/python --goals "5,1.5,90 1.5,3.5,180" -o <bag>
    bag_world read <bag> -o <dir>              the room from the bag alone: <dir>/spec.json, room.json, room.png, pictures/
        look at pictures/ and set each object's query (and facing_deg) in spec.json, then:
        agentic-sim-world-gen resolve <dir>/spec.json -o <scene2>; agentic-sim-world-gen compose ...; agentic-sim-world-gen add-robot <scene2> --camera --pose=<printed>
        agentic-sim-world-gen nav-map, ros2-pkg, colcon build
    bag_world record <scene2> --isaac-python ... --route <dir> -o <bag2>       the stops of the first route
    bag_world compare <dir> <bag2> --rebuilt <scene2> [--original <scene>]     <dir>/compare.json, compare.png

record drives with slam:=true: the bag's map is the one slam_toolbox made, not the scene's. --original is for a bag that was
recorded in a world of this tool: only then the right answer is known. bag_room.py says what a bag needs.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import bag, bag_room, bringup_eval, outputs
from .bag_room import Room, move, move_path
from .nav2_eval import EvalError
from .outputs import OutputsError

Pose = tuple[float, float, float]  # x, y [m], yaw [rad]
GOAL_S = 180.0  # sim seconds for one goal
SAME = 0.10  # [m] two scans agree where their points are this near
SIZE = (0.85, 1.18)  # the furniture may be this much smaller / larger than its box
QUERY = "cabinet"  # until somebody looked at the pictures


def join(a: Pose, b: Pose) -> Pose:
    """The pose b, given in the frame a, in a's parent."""
    c, s = math.cos(a[2]), math.sin(a[2])
    return (a[0] + c * b[0] - s * b[1], a[1] + s * b[0] + c * b[1], bag_room._wrap(a[2] + b[2]))


def inverse(p: Pose) -> Pose:
    c, s = math.cos(p[2]), math.sin(p[2])
    return (-c * p[0] - s * p[1], s * p[0] - c * p[1], -p[2])


def start_of(scene: str | Path) -> Pose:
    p = outputs._robot_row(outputs.resolve_scene(str(scene))).get("pose")
    if not p:
        raise OutputsError(f"{scene} has no robot: run agentic-sim-world-gen add-robot")
    return (float(p["x"]), float(p["y"]), math.radians(float(p["yaw_deg"])))


# --- record ---------------------------------------------------------------------------------------------


def record(scene: str, isaac_python: str, goals: list[Pose], out: str | Path, args: dict[str, str] | None = None, *,
           make_client: Callable[[str], Any] = bringup_eval.nav2_client, make_recorder: Callable[..., Any] = bag.Recorder,
           clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Drive to the goals (in the scene) one after the other while slam_toolbox makes the map, and record a bag."""
    pkg, d, out = outputs.ros2_package(scene), outputs.resolve_scene(scene), Path(out)
    if out.exists():
        raise EvalError(f"{out} exists already")
    if not goals:
        raise EvalError("there is no goal to drive to")
    topics = bag.topics_for(d, camera=True)
    start = start_of(scene)
    bringup_eval.check_free()
    rows: list[dict[str, Any]] = []
    with bringup_eval.bringup(pkg, scene, isaac_python, "", {"slam": "true", **(args or {})}, make_client=make_client,
                              clock=clock, sleep=sleep) as (c, deadline):
        # slam_toolbox's map has its origin where the robot starts
        there = [dict(zip(("x", "y", "yaw_deg"), (p[0], p[1], math.degrees(p[2])))) for p in (join(inverse(start), g) for g in goals)]
        while not (c.localized_pose() and c.plan({"x": 0.3, "y": 0.0, "yaw_deg": 0.0})["ok"]):
            bringup_eval.check_running()
            if clock() >= deadline:
                raise EvalError("Nav2 did not get ready with slam:=true (no plan from the start pose)")
            sleep(1.0)
        rec = make_recorder(d, topics, out.absolute())
        try:
            rec.start()
            for goal, g in zip(goals, there):
                t0 = c.now()
                r = c.go(g, GOAL_S)
                at = c.true_pose()
                rows.append({"goal": [round(v, 3) for v in (*goal[:2], math.degrees(goal[2]))], "status": r["status"],
                             "elapsed_s": round(c.now() - t0, 1),
                             **({"off_m": round(math.dist(at[:2], goal[:2]), 3)} if at else {})})
                print(f"{rows[-1]['goal']}: {r['status']}", file=sys.stderr, flush=True)
                sleep(2.0)  # it stands: read() finds the stops of the route by that
        finally:
            made = rec.stop()
    if not made["ok"]:
        raise EvalError(made["problem"])
    return {"bag": str(out), "goals": rows}


# --- read -----------------------------------------------------------------------------------------------


def spec_of(room: Room, name: str) -> dict[str, Any]:
    objects = []
    for i, b in enumerate(room.boxes, 1):
        o: dict[str, Any] = {"id": f"thing{i}", "query": QUERY, "position": [round(b.x, 3), round(b.y, 3)],
                             "facing_deg": round(b.facing_deg, 1)}
        if b.height:
            size = (b.long, b.short, b.height)
            o |= {"min_size": [round(v * SIZE[0], 2) for v in size], "max_size": [round(v * SIZE[1], 2) for v in size]}
        objects.append(o)
    return {"name": name, "room": {"width": round(room.width, 3), "depth": round(room.depth, 3), **(
        {"height": round(room.height, 2)} if room.height else {})}, "objects": objects}


def read(path: str | Path, out: str | Path) -> dict[str, Any]:
    from PIL import Image

    out = Path(out)
    if old := [n for n in ("spec.json", "room.json", "room.png", "room.npz", "pictures") if (out / n).exists()]:
        raise OutputsError(f"{out}/{old[0]} exists already (it may have been edited)")
    b = bag_room.align(bag_room.load(path))
    room = bag_room.rebuild(b)
    (out / "pictures").mkdir(parents=True, exist_ok=True)
    spec = spec_of(room, out.name)
    things = []
    for o, box in zip(spec["objects"], room.boxes):
        files = []
        for k, rgb in enumerate(bag_room.views(b, room, box), 1):
            files.append(f"pictures/{o['id']}_{k}.jpg")
            Image.fromarray(rgb).save(out / files[-1], quality=92)
        things.append({"id": o["id"], **{k: round(v, 3) if isinstance(v, float) else v for k, v in vars(box).items()}, "pictures": files})
    start = tuple(float(v) for v in room.path[0, 1:4])
    data = {"bag": str(Path(path).resolve()), "width": round(room.width, 3), "depth": round(room.depth, 3),
            "height": room.height and round(room.height, 2),
            "start": [round(start[0], 3), round(start[1], 3), round(math.degrees(start[2]), 2)],
            "stops": [[round(x, 3), round(y, 3), round(math.degrees(a), 1)] for x, y, a in room.stops], "things": things}
    bringup_eval.write_json(out / "spec.json", spec)
    bringup_eval.write_json(out / "room.json", data)
    np.savez_compressed(out / "room.npz", path=room.path, cloud=room.cloud)
    draw(out / "room.png", data, room.cloud, [(room.path, BLUE)], [(box.corners(), RED) for box in room.boxes],
         [("route", BLUE), ("walls and furniture found", RED), ("scans", GRAY)])
    return data


# --- compare --------------------------------------------------------------------------------------------


def nearest(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """For each point of a the distance to the nearest of b."""
    return np.concatenate([np.hypot(*(a[i:i + 500, None] - b[None]).transpose(2, 0, 1)).min(1) for i in range(0, len(a), 500)])


def _line(p: np.ndarray) -> np.ndarray:
    """The path with a point every 2 cm."""
    s = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(p[:, 1:3], axis=0).T))])
    at = np.arange(0, s[-1] + 1e-9, 0.02)
    return np.column_stack([np.interp(at, s, p[:, 1]), np.interp(at, s, p[:, 2])])


def _stats(d: np.ndarray) -> dict[str, float]:
    return {"mean_m": round(float(d.mean()), 3), "p95_m": round(float(np.percentile(d, 95)), 3), "max_m": round(float(d.max()), 3)}


def placed(scene: str | Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """(room, [{id, x, y, size (along its own x, y, up), yaw_deg}], ids left out) of a scene.resolved.json."""
    d = outputs.resolve_scene(str(scene))
    data = json.loads((d / "scene.resolved.json").read_text(encoding="utf-8"))
    room, out, left = data["spec"]["room"], [], []
    if room.get("plan"):
        raise OutputsError(f"{scene}: only rectangular rooms can be compared, this one has a floor plan")
    chosen = {p["object_id"]: p["candidates"][p["selected"]] for p in data["placements"] if p["candidates"]}
    for o in data["spec"]["objects"]:
        a = chosen.get(o["id"])
        if not a or o.get("array") or o.get("fill") or o.get("opening") or o.get("z") or not o.get("position"):
            left.append(o["id"])
            continue
        size = [(hi - lo) * a.get("meters_per_unit", 1.0) for lo, hi in zip(a["bbox_min"], a["bbox_max"])]
        if a.get("up_axis", "Z") == "Y":
            size = [size[0], size[2], size[1]]
        out.append({"id": o["id"], "x": o["position"][0], "y": o["position"][1], "size": size, "yaw_deg": o.get("yaw_deg") or 0.0,
                    "name": a.get("name", "")})
    return room, out, left


def _box(o: dict[str, Any], to: Pose = (0.0, 0.0, 0.0)) -> np.ndarray:
    s = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * (o["size"][0] / 2, o["size"][1] / 2)
    return move(to, s @ bag_room.turn(math.radians(o["yaw_deg"])).T + (o["x"], o["y"]))


def match(true: list[np.ndarray], found: list[np.ndarray]) -> list[tuple[int, int]]:
    """Pairs of boxes (corners), nearest centers first, each once; none farther than half the diagonal of the true one."""
    d = sorted((math.dist(a.mean(0), b.mean(0)), i, j) for i, a in enumerate(true) for j, b in enumerate(found))
    pairs: list[tuple[int, int]] = []
    for v, i, j in d:
        if v < math.dist(true[i][0], true[i][2]) / 2 and all(i != a and j != b for a, b in pairs):
            pairs.append((i, j))
    return pairs


def _sides(c: np.ndarray) -> tuple[float, float, float]:
    """(long, short, angle of the long side [deg])"""
    a, b = c[1] - c[0], c[2] - c[1]
    if math.hypot(*a) < math.hypot(*b):
        a, b = b, a
    return math.hypot(*a), math.hypot(*b), math.degrees(math.atan2(a[1], a[0]))


def against(true: list[dict[str, Any]], corners: list[np.ndarray], found: list[tuple[str, np.ndarray, float]]) -> dict[str, Any]:
    """How far each true piece of furniture is from the one found: (id, corners, height)."""
    pairs = match(corners, [f[1] for f in found])
    rows = []
    for i, j in sorted(pairs):
        (l0, s0, a0), (l1, s1, a1) = _sides(corners[i]), _sides(found[j][1])
        rows.append({"original": true[i]["id"], "found": found[j][0],
                     "center_off_m": round(math.dist(corners[i].mean(0), found[j][1].mean(0)), 3),
                     "long_diff_m": round(l1 - l0, 3), "short_diff_m": round(s1 - s0, 3),
                     "height_diff_m": round(found[j][2] - true[i]["size"][2], 3),
                     # a nearly square one has no long side
                     "turned_deg": round(abs((a1 - a0 + 90) % 180 - 90), 1) if s0 < 0.9 * l0 else None})
    return {"furniture": rows, "missing": [t["id"] for i, t in enumerate(true) if i not in {p[0] for p in pairs}],
            "extra": [f[0] for j, f in enumerate(found) if j not in {p[1] for p in pairs}]}


def wall_errors(room: dict[str, Any], to: Pose, width: float, depth: float) -> dict[str, float]:
    """How far each wall found is from the original one at its middle [m]; + = the room found is larger there."""
    w, d = float(room["width"]), float(room["depth"])
    mids = move(to, np.array([[0, d / 2], [w, d / 2], [w / 2, 0], [w / 2, d]]))
    found = {"x0": lambda p: p[0], "x1": lambda p: width - p[0], "y0": lambda p: p[1], "y1": lambda p: depth - p[1]}
    out = {}
    for p in mids:
        k = min(found, key=lambda n: abs(found[n](p)))
        out[k] = round(float(found[k](p)), 3)
    return dict(sorted(out.items()))


def compare(folder: str | Path, bag2: str | Path, rebuilt: str | Path, original: str | Path | None = None) -> dict[str, Any]:
    folder = Path(folder)
    try:
        data = json.loads((folder / "room.json").read_text(encoding="utf-8"))
        with np.load(folder / "room.npz") as z:
            path1, cloud1 = z["path"], z["cloud"]
    except (OSError, ValueError, KeyError) as e:
        raise OutputsError(f"{folder}: run bag_world read first ({e})") from None
    b = bag_room.align(bag_room.load(bag2, pictures=False))
    p2 = bag_room.path(b)
    to2 = join(start_of(rebuilt), inverse(tuple(p2[0, 1:4])))
    path2, cloud2 = move_path(to2, p2), bag_room.thin(move(to2, bag_room.scan_points(b)[0]))
    l1, l2 = _line(path1), _line(path2)
    d21, d12 = nearest(l2, l1), nearest(l1, l2)
    s1, s2 = nearest(cloud1, cloud2), nearest(cloud2, cloud1)
    out: dict[str, Any] = {
        "route": {"original_length_m": round(0.02 * len(l1), 2), "rebuilt_length_m": round(0.02 * len(l2), 2),
                  "apart": _stats(np.concatenate([d12, d21]))},
        "scan": {"original_seen_again": round(float((s1 <= SAME).mean()), 3), "rebuilt_seen_before": round(float((s2 <= SAME).mean()), 3),
                 "tolerance_m": SAME}}
    _, things2, _ = placed(rebuilt)
    boxes2 = [_box(o) for o in things2]
    boxes = [(c, GREEN) for c in boxes2]
    if original:
        room, things, left = placed(original)
        to = join((*data["start"][:2], math.radians(data["start"][2])), inverse(start_of(original)))
        true = [_box(o, to) for o in things]
        measured = [(t["id"], bag_room.Box(**{k: t[k] for k in bag_room.Box.__dataclass_fields__}).corners(), t["height"]) for t in data["things"]]
        out["original"] = {
            "walls_off_m": wall_errors(room, to, data["width"], data["depth"]), "turned_deg": round(math.degrees((to[2] + math.pi / 4) % (math.pi / 2) - math.pi / 4), 2),
            "measured": against(things, true, measured),
            "rebuilt": against(things, true, [(o["id"], c, o["size"][2]) for o, c in zip(things2, boxes2)]),
            **({"not_compared": left} if left else {})}
        w, d = float(room["width"]), float(room["depth"])
        boxes = [*((c, BLACK) for c in true), (move(to, np.array([[0, 0], [w, 0], [w, d], [0, d]], float)), BLACK), *boxes]
    bringup_eval.write_json(folder / "compare.json", out)
    draw(folder / "compare.png", data, None, [(path1, BLUE), (path2, ORANGE)], boxes,
         [("first route", BLUE), ("rebuilt room", GREEN), ("route in it", ORANGE), *([("original room", BLACK)] if original else [])])
    return out


# --- picture --------------------------------------------------------------------------------------------

BLACK, RED, GREEN, BLUE, ORANGE, GRAY = (30, 30, 30), (214, 39, 40), (44, 140, 60), (31, 100, 200), (240, 130, 20), (150, 150, 150)


def draw(file: Path, room: dict[str, Any], cloud: np.ndarray | None, paths: list[tuple[np.ndarray, tuple[int, int, int]]],
         boxes: list[tuple[np.ndarray, tuple[int, int, int]]], names: list[tuple[str, tuple[int, int, int]]], scale: int = 160) -> None:
    from PIL import Image, ImageDraw, ImageFont

    pad = 0.4
    w, h = (int((room[k] + 2 * pad) * scale) for k in ("width", "depth"))
    im = Image.new("RGB", (w, h), "white")
    dr = ImageDraw.Draw(im)

    def px(p: np.ndarray) -> list[tuple[float, float]]:
        return [((x + pad) * scale, h - (y + pad) * scale) for x, y in p]

    if cloud is not None:
        for x, y in px(cloud):
            dr.rectangle((x - 1, y - 1, x + 1, y + 1), fill=GRAY)
    a, b = px(np.array([[0, room["depth"]], [room["width"], 0]]))
    dr.rectangle((*a, *b), outline=RED if cloud is not None else GREEN, width=3)
    for c, color in boxes:
        q = px(c)
        dr.line([*q, q[0]], fill=color, width=4)
    for p, color in paths:
        dr.line(px(p[:, 1:3]), fill=color, width=4, joint="curve")
        x, y = px(p[:1, 1:3])[0]
        dr.ellipse((x - 9, y - 9, x + 9, y + 9), fill=color)
    x = pad * scale
    font = ImageFont.load_default(22)
    for name, color in names:
        dr.line((x, 28, x + 30, 28), fill=color, width=6)
        dr.text((x + 38, 28), name, fill=BLACK, font=font, anchor="lm")
        x += 66 + dr.textlength(name, font=font)
    im.save(file)


# --- command line ---------------------------------------------------------------------------------------


def _goals(text: str) -> list[Pose]:
    out = []
    for g in text.split():
        try:
            x, y, a = (float(v) for v in g.split(","))
        except ValueError:
            raise EvalError(f"--goals takes x,y,yaw_deg with spaces between the goals, not {g!r}") from None
        out.append((x, y, math.radians(a)))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bag_world", description="A room from a rosbag2, and the same route in it")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="drive a route with slam_toolbox and record a bag (the robot needs --camera)")
    r.add_argument("scene")
    r.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("--goals", help='"x,y,yaw_deg x,y,yaw_deg ..." in the scene')
    g.add_argument("--route", help="a folder of `bag_world read`: the stops of its route")
    r.add_argument("-o", "--out", required=True, help="the bag (a new folder)")
    r.add_argument("--scan-drop", type=float, default=0.0, help="share of the /scan rays that are lost")
    r.add_argument("--odom-drift", type=float, default=0.0, help="share by which /odom is wrong")
    r.add_argument("--seed", type=int, default=0)
    e = sub.add_parser("read", help="the room from a bag alone")
    e.add_argument("bag")
    e.add_argument("-o", "--out", required=True)
    c = sub.add_parser("compare", help="the route and the scans of two bags, and the room with the original one")
    c.add_argument("folder", help="a folder of `bag_world read`")
    c.add_argument("bag", help="recorded in the rebuilt scene")
    c.add_argument("--rebuilt", required=True, help="the rebuilt scene")
    c.add_argument("--original", help="the scene the first bag was recorded in, when it was one of this tool")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "record":
            if a.route:
                try:
                    stops = json.loads((Path(a.route) / "room.json").read_text(encoding="utf-8"))["stops"]
                    goals = [(x, y, math.radians(d)) for x, y, d in stops]
                except (ValueError, KeyError, TypeError) as e:
                    raise EvalError(f"{a.route}/room.json is not one of bag_world read ({e!r})") from None
            else:
                goals = _goals(a.goals)
            bringup_eval.stop_on_signals()
            worse = {"scan_drop": f"{a.scan_drop:g}", "odom_drift": f"{a.odom_drift:g}", "sensor_seed": str(a.seed)}
            out = record(a.scene, a.isaac_python, goals, a.out, worse if a.scan_drop or a.odom_drift else None)
        elif a.cmd == "read":
            out = read(a.bag, a.out)
            print(f"next: look at {a.out}/pictures and set the queries in {a.out}/spec.json; the robot starts at "
                  f"--pose={','.join(f'{v:g}' for v in out['start'])}", file=sys.stderr)
        else:
            out = compare(a.folder, a.bag, a.rebuilt, a.original)
    except (EvalError, OutputsError, OSError) as e:
        print(f"bag_world: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0 if a.cmd != "record" or all(g["status"] == "succeeded" for g in out["goals"]) else 2


if __name__ == "__main__":
    sys.exit(main())
