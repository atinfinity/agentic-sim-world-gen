"""Tasks in words with known answers, made from a scene, and the score of an agent that did them.

Kinds of task:
- place:  "Go to the kitchen."      a zone's name.
- object: "Go to the sofa."         a kind of object that has a dock place in nav/places.json.
- which:  "Go to the dining table with the table lamp on it."  one of several of a kind, told apart by what is on it.
          places.json does not say what is on what: the camera has to.
- find:   "Find the trash can."     a kind of object that has no place in places.json. The camera has to find it.

The robot's edge is its footprint (ros/robot.json) as it stands there, or its circle without one.
"on it" is told by boxes: a thing on a shelf of a cabinet is on the cabinet, and one that sticks out over a lower table
beside it may count as on that one too.

A task counts only when the agent itself said it was done, and is judged from where the robot then truly stands:
- place: its center is in the zone.
- object, which: ARRIVE_M or less between its edge and an object that is asked for, with no wall between.
- find: an object that is asked for is FIND_M or less from it, in the camera's picture and not hidden.
Any object of the kind counts, unless the words single one out (which). A kind is what the scene's query calls the
object; "sofa" also asks for a "red sofa".
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Iterator
from typing import Any

from agentic_sim_world_gen import footprint, nav, robot_place
from agentic_sim_world_gen.assets.kinds import kind_words
from agentic_sim_world_gen.layout.room import RoomGeometry, point_in_polygon
from agentic_sim_world_gen.layout.usability import _closest, _units
from agentic_sim_world_gen.scene.spec import ResolvedScene, SdgSpec
from agentic_sim_world_gen.sdg import Box, _Free, boxes

Pt = tuple[float, float]

KINDS = ("place", "object", "which", "find")
CAMERA_KINDS = ("which", "find")
ARRIVE_M = 0.5  # robot's edge to the object. The dock places of nav_map are nearer than that
FIND_M = 2.0  # robot's center to the object
WALL_Z = 0.3  # [m] above the floor: height at which a wall between the robot and the object is looked for
# a task is only made when it can be done with some room to spare
SPARE_ARRIVE_M, SPARE_FIND_M, SPARE_DEG = 0.25, 1.75, 3.0
SEE_ON_M = 3.0  # which: from this far or nearer, the camera must be able to see what is on it
TURNS = 8  # headings tried at a place, for a robot with a footprint


class World:
    """The scene as the judge sees it. robot: ros/robot.json, body: nav.Robot (radius = half the robot's width)."""

    def __init__(self, scene: ResolvedScene, robot: dict[str, Any], body: nav.Robot):
        self.scene, self.robot, self.body = scene, robot, body
        self.boxes = {b.id: b for b in boxes(scene)}
        self.free = _Free(scene, SdgSpec(), list(self.boxes.values()))
        self.geom = RoomGeometry(scene.spec.room)
        self.camera = robot.get("camera")
        self.outline = robot.get("footprint")
        self._grid: Any = None

    # --- where the robot can go ---

    def cells(self) -> list[Pt]:
        """Every other cell the robot's center can be driven to from its start."""
        g = nav.build(self.scene, self.body)[0]
        ok = nav.reach(g, self.scene, self.body, (self.robot["pose"]["x"], self.robot["pose"]["y"]))["_center"]
        return [g.center(i, j) for j in range(0, g.ny, 2) for i in range(0, g.nx, 2) if ok[j][i]]

    def fits(self, p: Pt, yaw_deg: float) -> bool:
        """cells() looks at the robot's width only: does all of its footprint fit there at this heading?"""
        if not self.outline:
            return True
        r, h = float(self.robot["radius"]), self.body.height
        if self._grid is None:
            self._grid = robot_place.place_grid(self.scene, r, h)
        return not robot_place.check_place(self.scene, r, *p, h, self.outline, yaw_deg, self._grid)["blocked_by"]

    # --- judging ---

    def gap(self, p: Pt, yaw_deg: float, box: Box) -> float:
        """Robot's edge to the object [m], inf with a wall between them."""
        a, q, less = p, _closest(p, box.poly), self.body.radius
        if self.outline:
            poly, less = footprint.placed(self.outline, *p, yaw_deg), 0.0
            edges = list(zip(poly, poly[1:] + poly[:1]))
            if footprint.inside(poly[0], box.poly) or any(footprint.poly_seg_dist(poly, *e) == 0
                                                          for e in zip(box.poly, box.poly[1:] + box.poly[:1])):
                return 0.0
            a, q = min([(v, _closest(v, box.poly)) for v in poly]
                       + [(_on_segment(v, *e), v) for v in box.poly for e in edges], key=lambda ab: math.dist(*ab))
        far, z = math.dist(a, q), nav.standing_z(self.geom, p) + WALL_Z
        n = max(2, int(far / 0.05))
        for k in range(1, n):
            at = (a[0] + (q[0] - a[0]) * k / n, a[1] + (q[1] - a[1]) * k / n)
            if any(w.z[0] <= z <= w.z[1] and point_in_polygon(at, w.poly) for w in self.free.walls):
                return math.inf
        return max(0.0, far - less)

    def in_view(self, p: Pt, yaw_deg: float, box: Box, spare_deg: float = 0.0, center_only: bool = False) -> bool:
        """Is a part of the box (its center, top, or a side; or only its center) in the camera's picture and not hidden?"""
        cam, yaw = self.camera, math.radians(yaw_deg)
        cos, sin = math.cos(yaw), math.sin(yaw)
        (x, y, up), axes = cam["lens"]["xyz"], cam["lens"]["axes"]
        eye = (p[0] + x * cos - y * sin, p[1] + x * sin + y * cos, nav.standing_z(self.geom, p) + up)
        half_h = math.radians(cam["hfov_deg"] / 2)
        half_v = math.atan(math.tan(half_h) * cam["height"] / cam["width"])
        spare = math.tan(math.radians(spare_deg))
        c = box.center
        points = [c]
        if not center_only:
            points += [(c[0], c[1], box.z[0] + 0.9 * (box.z[1] - box.z[0]))]
            points += [(c[0] + 0.8 * (q[0] - c[0]), c[1] + 0.8 * (q[1] - c[1]), c[2]) for q in box.poly]
        for at in points:
            dx, dy, dz = (a - e for a, e in zip(at, eye))
            to = (dx * cos + dy * sin, dy * cos - dx * sin, dz)  # as the robot is turned
            ahead, side, above = (sum(a * b for a, b in zip(to, axis)) for axis in axes)
            if ahead > 0 and abs(side) <= ahead * (math.tan(half_h) - spare) \
                    and abs(above) <= ahead * (math.tan(half_v) - spare) and self.free.sees(eye, at, box.parent):
                return True
        return False

    def judge(self, task: dict[str, Any], pose: dict[str, float]) -> dict[str, Any]:
        """{"ok", "reason"?, "distance_m"?} for an agent that said it was done with the robot at pose (map frame)."""
        p = (float(pose["x"]), float(pose["y"]))
        if task["kind"] == "place":
            ok = any(point_in_polygon(p, self.geom.zones[z], 0.0) for z in task["zones"])
            return {"ok": ok} if ok else {"ok": False, "reason": "wrong_place"}
        targets = [self.boxes[i] for i in task["objects"]]
        if task["kind"] == "find":
            near = [(math.dist(p, _closest(p, b.poly)), b) for b in targets]
            far = round(min(d for d, _ in near), 2)
            if far > FIND_M:
                return {"ok": False, "reason": "too_far", "distance_m": far}
            ok = any(d <= FIND_M and self.in_view(p, pose["yaw_deg"], b) for d, b in near)
            return {"ok": ok, "distance_m": far} | ({} if ok else {"reason": "not_in_view"})
        gap = min(self.gap(p, pose["yaw_deg"], b) for b in targets)
        out: dict[str, Any] = {"ok": gap <= ARRIVE_M} | ({"distance_m": round(gap, 2)} if gap < math.inf else {})
        if not out["ok"]:
            wrong = any(self.gap(p, pose["yaw_deg"], self.boxes[i]) <= ARRIVE_M for i in task.get("others", []))
            out["reason"] = "wrong_one" if wrong else "too_far"
        return out

    # --- can it be done? ---

    def can_arrive(self, cells: list[Pt], box: Box) -> bool:
        reach = SPARE_ARRIVE_M + (float(self.robot["radius"]) if self.outline else self.body.radius)
        near = [p for p in cells if math.dist(p, _closest(p, box.poly)) <= reach]
        yaws = [360.0 * k / TURNS for k in range(TURNS if self.outline else 1)]
        return any(self.gap(p, yaw, box) <= SPARE_ARRIVE_M and self.fits(p, yaw) for p in near for yaw in yaws)

    def can_see(self, cells: list[Pt], box: Box, within: float) -> bool:
        c, ahead = box.center, self.camera["lens"]["axes"][0]
        for p in cells:
            if math.dist(p, _closest(p, box.poly)) <= within:
                yaw = math.degrees(math.atan2(c[1] - p[1], c[0] - p[0]) - math.atan2(ahead[1], ahead[0]))
                if self.in_view(p, yaw, box, SPARE_DEG, True) and self.fits(p, yaw):
                    return True
        return False


def _on_segment(p: Pt, a: Pt, b: Pt) -> Pt:
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ((dx * dx + dy * dy) or 1.0)))
    return a[0] + t * dx, a[1] + t * dy


# --- names ---

def _ends(words: tuple[str, ...], tail: tuple[str, ...]) -> bool:
    return len(words) >= len(tail) and words[-len(tail):] == tail


def _within(a: list[str], b: list[str]) -> bool:
    return any(b[i:i + len(a)] == a for i in range(len(b) - len(a) + 1))


class Names:
    """What the objects are called, and why a kind cannot be asked for without doubt."""

    def __init__(self, world: World):
        s = world.scene
        self.zones = {z: " ".join(world.geom.zone_names.get(z, z).replace("_", " ").split()) for z in world.geom.zones}
        self.zone_kinds = {tuple(kind_words(n)) for n in self.zones.values()}
        self.of = {o.id: tuple(kind_words(o.query)) for o in s.spec.objects}
        self.cls = {p.object_id: tuple(kind_words(p.asset.semantic_class.replace("_", " ")))
                    for p in s.placements if p.asset is not None and p.asset.semantic_class}
        self.standins = {p.object_id for p in s.placements if p.substitute}
        self.fills = {o.id for o in s.spec.objects if o.fill}
        self.world = world

    def boxes(self, kind: tuple[str, ...]) -> list[Box]:
        return [b for b in self.world.boxes.values() if _ends(self.of[b.parent], kind)]

    def doubt(self, kind: tuple[str, ...]) -> str | None:
        name, ids = " ".join(kind), {b.parent for b in self.boxes(kind)}
        if not name.isascii() or not any(c.isalpha() for c in name):
            return "its name is not English"
        if kind in self.zone_kinds:
            return "a zone has the same name"
        if ids & self.standins:
            return "one of them is shown by another kind of asset"
        if ids & self.fills:
            return "a fixture is filled with it"
        if loose := sorted({w for i, w in self.of.items() if w and w != kind and _ends(kind, w)}):
            return f"a {' '.join(loose[0])} in the scene may be one too"
        if other := sorted(i for i, w in self.cls.items() if i not in ids and i in self.of and _ends(w, kind)):
            return f"the asset of {other[0]} is one too"
        return None

    def called(self, zone: str) -> str | None:
        """An object that the zone's name may mean too ("stool" in a zone "stools")."""
        kind = tuple(kind_words(self.zones[zone]))
        return next((i for of in (self.of, self.cls) for i, w in sorted(of.items()) if kind and _ends(w, kind)), None)


def _a(name: str) -> str:
    return f"{'an' if name[0] in 'aeiou' else 'a'} {name}"


def _carriers(supports: list[Box], riders: list[Box]) -> list[Box]:
    """The supports with one of the riders on them (or on a shelf of them)."""
    return [s for s in supports if any(point_in_polygon(r.center[:2], s.poly) and s.z[0] + 0.1 <= r.z[0] <= s.z[1] + 0.05
                                       for r in riders)]


# --- generation ---

def _zones(world: World, names: Names, cells: list[Pt], skipped: list[dict[str, str]]) -> Iterator[dict[str, Any]]:
    for z, name in names.zones.items():
        words = name.lower().split()
        reason = None
        if not name.isascii():
            reason = "its name is not English"
        elif any(o != z and _within(words, n.lower().split()) for o, n in names.zones.items()):
            reason = "another zone's name contains it"
        elif same := names.called(z):
            reason = f"the object {same} has the same name"
        elif not any(point_in_polygon(p, world.geom.zones[z], -0.1) for p in cells):
            reason = "the robot cannot get into it"
        if reason:
            skipped.append({"kind": "place", "name": name, "reason": reason})
        else:
            yield {"kind": "place", "instruction": f"Go to the {name}.", "zones": [z]}


def _objects(world: World, names: Names, places: list[dict[str, Any]], cells: list[Pt],
             skipped: list[dict[str, str]]) -> Iterator[dict[str, Any]]:
    docked = {p["of"] for p in places if p["kind"] not in ("start", "zone")}
    seen = {u.id for u in _units(world.scene) if not u.o.decor and not (u.o.layout and u.o.layout.ceiling)}
    kinds = sorted({names.of[b.parent] for b in world.boxes.values() if b.id in seen and names.of[b.parent]})
    doubts = {k: names.doubt(k) for k in kinds}
    for k in kinds:
        name, bx = " ".join(k), names.boxes(k)
        the = f"the {name}" if len(bx) == 1 else _a(name)
        ids = [b.id for b in bx]
        kind = "object" if any(b.id in docked or b.parent in docked for b in bx) else "find"
        reason = doubts[k]
        if reason is None and kind == "find":
            if not world.camera:
                reason = "the robot has no camera"
            elif not any(world.can_see(cells, b, SPARE_FIND_M) for b in bx):
                reason = "the camera cannot see it from where the robot can go"
        elif reason is None and not any(world.can_arrive(cells, b) for b in bx):
            reason = "the robot cannot get near it"
        if reason:
            skipped.append({"kind": kind, "name": name, "reason": reason})
        else:
            yield {"kind": kind, "instruction": f"{'Find' if kind == 'find' else 'Go to'} {the}.", "objects": ids}
        if doubts[k] or len(bx) < 2:
            continue
        for r in kinds:
            riders = names.boxes(r)
            on = _carriers(bx, riders)
            if _ends(r, k) or not 0 < len(on) < len(bx):
                continue
            what, reason = f"{name} with {_a(' '.join(r))} on it", doubts[r]
            if reason is None and not world.camera:
                reason = "the robot has no camera"
            if reason is None and not any(
                    world.can_arrive(cells, s) and any(world.can_see(cells, x, SEE_ON_M) for x in riders if _carriers([s], [x]))
                    for s in on):
                reason = "the robot cannot get near it, or its camera cannot see what is on it"
            if reason:
                skipped.append({"kind": "which", "name": what, "reason": reason})
                continue
            yield {"kind": "which", "instruction": f"Go to {f'the {what}' if len(on) == 1 else _a(what)}.",
                   "objects": [s.id for s in on], "others": [b.id for b in bx if b not in on]}


def fingerprint(tasks: list[dict[str, Any]], *made_from: str) -> str:
    text = json.dumps([[t["id"], t["instruction"]] for t in tasks] + [*made_from])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def generate(world: World, places: list[dict[str, Any]], seed: int = 0, count: int = 5,
             ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """(tasks with their answers, what was left out and why). At most `count` tasks of each kind."""
    cells, names, skipped = world.cells(), Names(world), []
    rng, start = random.Random(seed), world.robot["pose"]
    by_kind: dict[str, list[dict[str, Any]]] = {k: [] for k in KINDS}
    for t in [*_zones(world, names, cells, skipped), *_objects(world, names, places, cells, skipped)]:
        if world.judge(t, start)["ok"]:
            skipped.append({"kind": t["kind"], "name": t["instruction"], "reason": "already done where the robot starts"})
        else:
            by_kind[t["kind"]].append(t)
    out = [t for ts in by_kind.values() for t in (rng.sample(ts, count) if len(ts) > count else ts)]
    rng.shuffle(out)  # so that neither the order nor the number tells the kind
    return [{"id": f"t{i:02d}", **t} for i, t in enumerate(out, 1)], skipped


# --- scoring ---

def score(world: World, tasks: list[dict[str, Any]], runs: list[dict[str, Any]], selected: list[str] | None = None) -> dict[str, Any]:
    """runs: [{"id", "outcome": done | gave_up | timeout | not_run, "pose": {"x","y","yaw_deg"}, ...}], the pose being
    where the robot truly was at the end. A task without a run, or not_run (the simulator's fault), is not scored; those
    outside `selected` (ids; default: all) were not meant to run."""
    by_id = {t["id"]: t for t in tasks}
    if unknown := sorted({r["id"] for r in runs} - set(by_id)):
        raise ValueError(f"runs of tasks that are not in the list: {', '.join(unknown)}")
    rows = []
    for r in runs:
        t = by_id[r["id"]]
        row = {"id": r["id"], "kind": t["kind"], "instruction": t["instruction"]}
        if r["outcome"] == "done":
            row |= world.judge(t, r["pose"])
        elif r["outcome"] == "not_run":
            row |= {"ok": None, "reason": "not_run"}
        else:
            row |= {"ok": False, "reason": r["outcome"]}
        rows.append(row)
    scored = [r for r in rows if r["ok"] is not None]
    meant = set(by_id) if selected is None else set(by_id) & set(selected)

    def total(rs: list[dict[str, Any]]) -> dict[str, Any]:
        why: dict[str, int] = {}
        for r in rs:
            if not r["ok"]:
                why[r["reason"]] = why.get(r["reason"], 0) + 1
        return {"n": len(rs), "ok": sum(r["ok"] for r in rs), "failed": dict(sorted(why.items()))}

    return {"total": total(scored),
            "by_kind": {k: total(rs) for k in KINDS if (rs := [r for r in scored if r["kind"] == k])},
            "not_scored": sorted(meant - {r["id"] for r in scored}), "not_selected": sorted(set(by_id) - meant), "tasks": rows}
