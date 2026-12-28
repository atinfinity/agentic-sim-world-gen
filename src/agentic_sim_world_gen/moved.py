"""Furniture that moved after the map was made: which pieces move, where to, and what that does to the places.

Pure Python on the scene definition; service.make_moved_copies writes the copies.

- A piece is an object that stands on the floor and is on the robot's map. Arrays, rugs, and what hangs or fills an
  opening do not move; what stands on a piece goes with it.
- The seed gives one order of the pieces and one shift for each (any direction, a distance within the range, no turn).
  A copy with N moved pieces has the first N of them, so more pieces is always the same change and some more.
- A shift is drawn again when it makes a layout issue the scene did not have (an overlap, a blocked door, ...) or
  comes near the robot's start.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any

from agentic_sim_world_gen.scene.spec import ResolvedScene

Pt = tuple[float, float]

TRIES = 50  # shifts drawn for a piece before it is left where it is
# chairs that no longer stand at their table, rows out of line: what moving things about does
NEATNESS = {"chair_facing", "chair_far", "misaligned_array", "unseated_chairs"}


@dataclass
class Start:
    """The robot's start, kept free with the radius the map was made for."""

    x: float
    y: float
    radius: float
    height: float


def freeze(scene: ResolvedScene) -> None:
    """End the placing rules of what stands on the floor: a piece that moves takes nobody along but what is on it."""
    for o in scene.spec.objects:
        lay = o.layout
        if lay is not None and o.position is not None and not (lay.on or lay.ceiling or lay.wall_height is not None):
            o.layout = None


def pieces(scene: ResolvedScene, min_height: float) -> list[str]:
    """Ids of the pieces that can move, sorted. min_height [m]: what is lower is not on the map."""
    from agentic_sim_world_gen.layout.usability import _units

    return sorted(u.id for u in _units(scene) if u.floor and u.o.array is None and u.top > min_height
                  and not (u.o.layout and u.o.layout.wall_height is not None))


def _positions(scene: ResolvedScene) -> dict[str, tuple[float, float, float]]:
    return {o.id: (*o.position, o.yaw_deg) for o in scene.spec.objects if o.position is not None}


def _riders(scene: ResolvedScene, piece: str) -> set[str]:
    """The piece and everything on it, or in it."""
    out, more = set(), {piece}
    while more:
        out |= more
        more = {o.id for o in scene.spec.objects if o.id not in out
                and ((o.layout and o.layout.on in out) or (o.fill and o.fill.on in out))}
    return out


def _issues(scene: ResolvedScene) -> set[tuple[str, tuple[str, ...]]]:
    from agentic_sim_world_gen.layout.validate import check

    return {(i.kind, tuple(sorted(i.objects))) for i in check(scene) if i.kind not in NEATNESS}


def _at_start(scene: ResolvedScene, start: Start) -> set[str]:
    from agentic_sim_world_gen.robot_place import check_place

    return set(check_place(scene, start.radius, start.x, start.y, start.height)["blocked_by"])


def plan(scene: ResolvedScene, count: int, distance: tuple[float, float], seed: int, start: Start,
         movable: list[str]) -> list[dict[str, Any]]:
    """The first `count` moves [{id, from, to, distance_m}]; fewer when no more pieces have room to move.
    `scene` (frozen, solved) ends up with all of them."""
    from agentic_sim_world_gen.layout.solver import solve

    rng = random.Random(seed)
    order = list(movable)
    rng.shuffle(order)
    issues, near = _issues(scene), _at_start(scene, start)
    moves: list[dict[str, Any]] = []
    for oid in order:
        if len(moves) == count:
            break
        old = scene.obj(oid).position
        before, riders = _positions(scene), _riders(scene, oid)
        for _ in range(TRIES):
            a, r = rng.uniform(0, 2 * math.pi), rng.uniform(*distance)
            new = (round(old[0] + r * math.cos(a), 3), round(old[1] + r * math.sin(a), 3))
            c = scene.model_copy(deep=True)
            c.obj(oid).position = new
            solve(c)
            after = _positions(c)
            if any(after.get(i) != p for i, p in before.items() if i not in riders) or after[oid][:2] != new:
                continue
            if _issues(c) - issues or _at_start(c, start) - near:
                continue
            scene.spec = c.spec
            moves.append({"id": oid, "from": list(old), "to": list(new), "distance_m": round(math.dist(old, new), 3)})
            break
    return moves


def apply(scene: ResolvedScene, moves: list[dict[str, Any]]) -> None:
    from agentic_sim_world_gen.layout.solver import solve

    for m in moves:
        scene.obj(m["id"]).position = tuple(m["to"])
    solve(scene)


def lost_places(scene: ResolvedScene, places: list[dict[str, Any]], robot: Any, start: Pt) -> dict[str, dict[str, Any]]:
    """The places the robot cannot be driven to in this layout, whatever its map: {id: {"blocked_by": [ids]}} when
    something stands there, {id: {"cut_off": true}} when there is no way from the start. robot: nav.Robot."""
    from agentic_sim_world_gen import nav
    from agentic_sim_world_gen.robot_place import check_place

    g = nav.build(scene, robot)[0]
    center = nav.reach(g, scene, robot, start)["_center"]
    out: dict[str, dict[str, Any]] = {}
    for p in places:
        x, y = float(p["x"]), float(p["y"])
        on = [i for i in check_place(scene, robot.radius, x, y, robot.height, grid=g)["blocked_by"]
              if not i.startswith("door:")]  # an automatic door opens
        c = g.cell((x, y))
        if on:
            out[p["id"]] = {"blocked_by": on}
        elif not any(center[j][i] for j in range(max(0, c[1] - 2), min(g.ny, c[1] + 3))
                     for i in range(max(0, c[0] - 2), min(g.nx, c[0] + 3))):
            out[p["id"]] = {"cut_off": True}
    return out
