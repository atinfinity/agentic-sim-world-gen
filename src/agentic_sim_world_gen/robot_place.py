"""Where a robot may be put down: the floor height under it and what it would sit inside.

Pure Python on the scene definition (no Isaac Sim): the occupancy grid of agentic_sim_world_gen.nav for a robot of the
model's radius, and the closed panels of the automatic doors (they are not in the grid: a doorway is free).

- z: the top of the ground at (x, y) (raised floors indoors, raised areas outdoors) or of a solid rug
  (collider = "box") the robot touches + CLEARANCE.
  service.add_robot puts a URDF whose root link is above the bottom of its wheels higher by that much.
- blocked_by: ids of what the robot's circle would overlap ("wall:<id>", object ids, "curb:<id>", "level:<id>",
  "door:<id>", "outside" when the center is off the floor). Empty when it can be put there.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agentic_sim_world_gen.scene.spec import ResolvedScene

Pt = tuple[float, float]

CLEARANCE = 0.01  # [m] above the ground; the robot settles by itself when the physics runs


def _seg_dist(p: Pt, a: Pt, b: Pt) -> float:
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.dist(p, (ax + t * dx, ay + t * dy))


def _closed_doors(geom) -> list[tuple[str, Pt, Pt, float]]:
    """(id, a, b, half thickness) of each automatic door's closed panels, as one segment along the wall."""
    from agentic_sim_world_gen.usd.door import OVERLAP, PANEL_T, door_frame

    out = []
    for w in geom.walls:
        for o in w.openings:
            if o.style != "auto_sliding":
                continue
            f = door_frame(geom, w, o)
            out.append((o.id or "door", w.at(f["u0"] - OVERLAP, f["n_panel"]), w.at(f["u1"] + OVERLAP, f["n_panel"]),
                        PANEL_T / 2))
    return out


def _inside(p: Pt, poly: list[Pt]) -> bool:
    """p is in the convex polygon (either winding)."""
    side = [(b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) for a, b in zip(poly, poly[1:] + poly[:1])]
    return all(s >= 0 for s in side) or all(s <= 0 for s in side)


def _solid_rug_top(scene: ResolvedScene, p: Pt, radius: float, robot_top: float) -> float:
    """The highest top [m] of the solid rugs (collider = "box") under the robot's circle; 0 without one.
    A rug whose bottom is at robot_top [m] or higher is over the robot (one on a table) and does not count."""
    from agentic_sim_world_gen.assets.generic import is_rug
    from agentic_sim_world_gen.layout.array import instances, placed_size
    from agentic_sim_world_gen.layout.validate import footprint

    top = 0.0
    for pl in scene.placements:
        o = scene.obj(pl.object_id)
        if pl.asset is None or o.position is None or o.collider != "box" or not is_rug(pl.asset):
            continue
        w, d, h = placed_size(o, pl.asset)
        for inst in instances(o, pl.asset):
            rug = [(float(q[0]), float(q[1])) for q in footprint(inst.position, (w, d), inst.yaw_deg)]
            on = _inside(p, rug) or any(_seg_dist(p, a, b) < radius for a, b in zip(rug, rug[1:] + rug[:1]))
            if on and inst.z < robot_top:
                top = max(top, inst.z + h)
    return top


def _robot(radius: float, height: float | None) -> Any:
    from agentic_sim_world_gen import nav

    return nav.Robot(radius=radius) if height is None else nav.Robot(radius=radius, height=height)


def place_grid(scene: ResolvedScene, model_radius: float, model_height: float | None = None) -> Any:
    """The occupancy grid check_place looks at: the slow part of it, and the same for every place."""
    from agentic_sim_world_gen import nav

    return nav.build(scene, _robot(model_radius, model_height))[0]


def check_place(scene: ResolvedScene, model_radius: float, x: float, y: float,
                model_height: float | None = None, grid: Any = None) -> dict[str, Any]:
    """{z, blocked_by} for a robot of radius `model_radius` [m] centered at (x, y): see the module docstring.
    `model_height` [m] is the robot's top: objects whose bottom is above it do not block (default: nav.Robot's).
    `grid`: place_grid() of the same scene and robot, to try many places."""
    from agentic_sim_world_gen import nav
    from agentic_sim_world_gen.layout.room import RoomGeometry

    geom = RoomGeometry(scene.spec.room)
    p = (float(x), float(y))
    robot = _robot(model_radius, model_height)
    g = grid if grid is not None else place_grid(scene, model_radius, model_height)
    ground = nav.standing_z(geom, p)
    z = max(ground, _solid_rug_top(scene, p, model_radius, ground + robot.height)) + CLEARANCE
    blocked: list[str] = []
    c = g.cell(p)
    if c is None or g.cells[c[1]][c[0]] == nav.UNKNOWN:
        blocked.append("outside")
    k = int(math.ceil(model_radius / g.res)) + 1
    if c is not None:
        for j in range(max(0, c[1] - k), min(g.ny, c[1] + k + 1)):
            for i in range(max(0, c[0] - k), min(g.nx, c[0] + k + 1)):
                if g.cells[j][i] == nav.OCCUPIED and math.dist(g.center(i, j), p) < model_radius:
                    who = g.owner.get((i, j), "occupied")
                    if who not in blocked:
                        blocked.append(who)
    for did, a, b, half in _closed_doors(geom):
        if _seg_dist(p, a, b) < model_radius + half and f"door:{did}" not in blocked:
            blocked.append(f"door:{did}")
    return {"z": round(z, 4), "blocked_by": blocked}
