"""Checks in Isaac Sim that depend on what the scene is for, beyond "it moved / sank / has no collider".

`probe(scene, d)` (offline) builds what to test and `write` puts it in the check's probe file; scripts/isaac/check_core.py `probe`
runs it on the settled PhysX scene (scene queries against the real colliders, PhysX's own mass); `judge(rep)`
(offline) turns the raw results into problem lists that count toward the check's verdict.

- a robot drives in it (amr, manipulation): a box as wide as the robot is swept along every path of
  nav/goals.json. The paths were planned on bounding boxes; a hit means a real collider is in the way
  (a table leg sticking out, a door leaf, something that fell off a shelf in the settle).
- manipulation: what is to be picked up (objects placed `layout.on` another one, at most GRASP_MAX_SIZE) has to be a
  dynamic rigid body with a mass in GRASP_MASS_KG. compose sets no mass: PhysX derives it from the colliders at
  1000 kg/m^3, which makes a 30 cm carton weigh 27 kg.
- sdg: rays from each data frame's camera (sdg.plan) to points on its target: the target is seen when one ray
  reaches it first. Objects without colliders neither block nor can be hit (they count as seen).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import nav
from agentic_sim_world_gen.layout.array import placed_size
from agentic_sim_world_gen.layout.room import RoomGeometry
from agentic_sim_world_gen.scene.spec import ResolvedScene

SWEEP_SLACK = 0.03  # [m] the swept box is this much narrower than the robot on each side
SWEEP_Z = (0.05, 0.5)  # [m] the robot's body over the floor there: above the small stuff (nav map min_height) up to this
GRASP_MAX_SIZE = 0.6  # [m] largest side of what an arm picks up
GRASP_MASS_KG = (0.005, 15.0)
SDG_VIEWS = 24  # data frames tested
HIDDEN_SHARE = 0.5  # a target hidden in more than this share of its frames is reported
FILE = "check_probe.json"

LABELS = {  # report key -> Japanese label (the check's event / verdict)
    "blocked_paths": "経路が実物の当たり判定で塞がる",
    "grasp_static": "つかむ物が動かない（剛体でない）",
    "grasp_mass": "つかむ物の質量が不自然",
    "not_seen": "SDGのカメラに対象が写らない",
    "probe_failed": "用途のチェックが動かなかった",
}
OBJECT_KEYS = ("grasp_static", "grasp_mass", "not_seen")  # LABELS whose lists hold object ids (not goals, errors)


def _goals(d: Path) -> dict[str, Any] | None:
    f = d / "nav" / "goals.json"
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return None


def _sweeps(goals: dict[str, Any], floor: Callable[[tuple[float, float]], float]) -> list[dict[str, Any]]:
    out = []
    for g in goals.get("goals") or []:
        pts = g.get("path") or []
        for i, (a, b) in enumerate(pairwise(pts)):
            if math.dist(a, b) > 1e-6:
                n = max(1, math.ceil(math.dist(a, b) / 0.05))  # a raised strip may lie between the ends
                top = max(floor((a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)) for k in range(n + 1))
                out.append({"goal": g["id"], "i": i, "a": a, "b": b, "floor": round(top, 4)})
    return out


def _graspable(scene: ResolvedScene) -> list[str]:
    out = []
    for p in scene.placements:
        o = scene.obj(p.object_id)
        if o.layout and o.layout.on and p.asset is not None and max(placed_size(o, p.asset)) <= GRASP_MAX_SIZE:
            out.append(o.id)
    return out


def _views(scene: ResolvedScene) -> list[dict[str, Any]]:
    from agentic_sim_world_gen import sdg

    plan = sdg.plan(scene)
    bx = {b.id: b for b in sdg.boxes(scene, scene.spec.sdg.classes if scene.spec.sdg else None)}
    out = []
    for k, f in enumerate(plan["frames"][:SDG_VIEWS]):
        cam, b = f["camera"], bx.get(f["camera"]["target"])
        if b is None:  # aimed at the room center
            continue
        cx, cy, cz = b.center
        # the center and the corners pulled 30 % in, at 30 % / 70 % of the height: some of them show when it does
        pts = [[cx, cy, cz]] + [[cx + 0.7 * (x - cx), cy + 0.7 * (y - cy), b.z[0] + t * (b.z[1] - b.z[0])]
                                for (x, y), t in zip(b.poly, (0.3, 0.7, 0.3, 0.7))]
        out.append({"frame": k, "eye": cam["position"], "target": b.parent, "path": b.path,
                    "points": [[round(v, 4) for v in p] for p in pts]})
    return out


def probe(scene: ResolvedScene, d: Path, robot_radius: float | None = None) -> dict[str, Any] | None:
    """What to test for the scene's purpose (None: nothing beyond the plain check). A robot purpose needs
    nav/goals.json: the caller runs nav_map first when it is missing or older than the scene."""
    pu = scene.spec.purpose
    if pu is None:
        return None
    from agentic_sim_world_gen.scene import purpose as P

    out: dict[str, Any] = {"purpose": pu.name}
    if P.get(pu.name).robot and (goals := _goals(d)) is not None:
        r = robot_radius or pu.robot_radius or goals.get("robot_radius") or 0.3
        # a hair narrower than the robot: the paths keep exactly r from the bounding boxes on 5 cm cells, so
        # a full-width box grazes the walls and door jambs it was planned along
        out["sweep"] = {"radius": round(max(r - SWEEP_SLACK, 0.01), 3), "z": list(SWEEP_Z),
                        "segments": _sweeps(goals, nav.drive_floor(RoomGeometry(scene.spec.room))),
                        "unswept": sorted(g["id"] for g in goals.get("goals") or [] if not g.get("path"))}
    if pu.name == "manipulation":
        out["grasp"] = _graspable(scene)
    if pu.name == "sdg" or scene.spec.sdg is not None and pu.name != "demo":
        out["views"] = _views(scene)
    return out if len(out) > 1 else None


def write(scene: ResolvedScene, d: Path, robot_radius: float | None = None) -> Path | None:
    f = d / FILE
    p = probe(scene, d, robot_radius)
    if p is None:
        f.unlink(missing_ok=True)
        return None
    f.write_text(json.dumps(p, ensure_ascii=False))
    return f


def judge(rep: dict[str, Any]) -> dict[str, Any]:
    """Problem lists (object / goal ids) and details from the check's raw `probe` results."""
    pr = rep.get("probe") or {}
    out: dict[str, Any] = {}
    detail: dict[str, Any] = {}
    if err := rep.get("probe_error"):  # not run is not passed
        out["probe_failed"] = [str(err)]
    if (sw := pr.get("sweep")) is not None:
        hits = [s for s in sw if s.get("hit")]
        out["blocked_paths"] = sorted({s["goal"] for s in hits})
        if hits:
            detail["blocked_by"] = {g: sorted({s["hit"] for s in hits if s["goal"] == g}) for g in out["blocked_paths"]}
        if pr.get("unswept") or not sw:  # not tested: no path (nav_map's report says why)
            detail["unswept"] = pr.get("unswept") or "no paths to sweep"
    if (gr := pr.get("grasp")) is not None:
        objs = rep.get("objects") or {}
        out["grasp_static"] = sorted(n for n in gr if objs.get(n, {}).get("rigid_bodies") == 0)
        lo, hi = GRASP_MASS_KG  # per body: a stocked shelf has one body per item
        bad = {n: m for n, g in gr.items() if (m := g.get("mass_kg")) is not None and not lo <= m <= hi}
        out["grasp_mass"] = sorted(bad)
        if bad:
            detail["mass_kg"] = bad
    if (vw := pr.get("views")) is not None:
        per: dict[str, list[bool]] = {}
        for v in vw:
            per.setdefault(v["target"], []).append(bool(v.get("seen")))
        out["not_seen"] = sorted(t for t, s in per.items() if s.count(False) > HIDDEN_SHARE * len(s))
        if out["not_seen"]:
            detail["hidden_frames"] = {t: f"{per[t].count(False)}/{len(per[t])}" for t in out["not_seen"]}
    if detail:
        out["purpose_detail"] = detail
    return out
