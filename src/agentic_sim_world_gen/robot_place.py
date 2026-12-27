"""Where a robot may be put down: the floor height under it and what it would sit inside.

Pure Python on the scene definition (no Isaac Sim): the occupancy grid of agentic_sim_world_gen.nav for a robot of the
model's radius, and the closed panels of the automatic doors (they are not in the grid: a doorway is free).

- z: the top of the ground at (x, y) (raised floors indoors, raised areas outdoors) or of a solid rug
  (collider = "box") the robot touches + CLEARANCE.
  service.add_robot puts a URDF whose root link is above the bottom of its wheels higher by that much.
- blocked_by: ids of what the robot (its footprint at the given yaw, or its circle without one) would overlap
  ("wall:<id>", object ids, "curb:<id>", "level:<id>",
  "door:<id>", "outside" when the center is off the floor). Empty when it can be put there.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from agentic_sim_world_gen import footprint as _fp

if TYPE_CHECKING:
    from agentic_sim_world_gen.scene.spec import ResolvedScene

Pt = tuple[float, float]

CLEARANCE = 0.01  # [m] above the ground; the robot settles by itself when the physics runs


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


def _solid_rug_top(scene: ResolvedScene, p: Pt, radius: float, poly: list[Pt] | None, robot_top: float) -> float:
    """The highest top [m] of the solid rugs (collider = "box") under the robot (its footprint, or its circle);
    0 without one.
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
            rug = footprint(inst.position, (w, d), inst.yaw_deg)
            edges = list(zip(rug, rug[1:] + rug[:1]))
            if poly:
                on = _fp.inside(poly[0], rug) or any(_fp.poly_seg_dist(poly, a, b) == 0 for a, b in edges)
            else:
                on = _fp.inside(p, rug) or any(_fp.seg_dist(p, a, b) < radius for a, b in edges)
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
                model_height: float | None = None, footprint: list[list[float]] | None = None,
                yaw_deg: float = 0.0, grid: Any = None) -> dict[str, Any]:
    """{z, blocked_by} for a robot of radius `model_radius` [m] centered at (x, y): see the module docstring.
    `model_height` [m] is the robot's top: objects whose bottom is above it do not block (default: nav.Robot's).
    `footprint` (agentic_sim_world_gen.footprint) at `yaw_deg` replaces the circle; `model_radius` must cover it.
    `grid`: place_grid() of the same scene and robot, to try many places."""
    from agentic_sim_world_gen import nav
    from agentic_sim_world_gen.layout.room import RoomGeometry

    geom = RoomGeometry(scene.spec.room)
    p = (float(x), float(y))
    robot = _robot(model_radius, model_height)
    g = grid if grid is not None else place_grid(scene, model_radius, model_height)
    blocked: list[str] = []
    poly = _fp.placed(footprint, *p, yaw_deg) if footprint else None
    ground = nav.standing_z(geom, p)
    z = max(ground, _solid_rug_top(scene, p, model_radius, poly, ground + robot.height)) + CLEARANCE
    c = g.cell(p)
    if c is None or g.cells[c[1]][c[0]] == nav.UNKNOWN:
        blocked.append("outside")
    k = int(math.ceil(model_radius / g.res)) + 1
    if c is not None:
        for j in range(max(0, c[1] - k), min(g.ny, c[1] + k + 1)):
            for i in range(max(0, c[0] - k), min(g.nx, c[0] + k + 1)):
                at = g.center(i, j)
                if g.cells[j][i] == nav.OCCUPIED and (_fp.inside(at, poly) if poly else math.dist(at, p) < model_radius):
                    who = g.owner.get((i, j), "occupied")
                    if who not in blocked:
                        blocked.append(who)
    for did, a, b, half in _closed_doors(geom):
        near = _fp.poly_seg_dist(poly, a, b) < half if poly else _fp.seg_dist(p, a, b) < model_radius + half
        if near and f"door:{did}" not in blocked:
            blocked.append(f"door:{did}")
    return {"z": round(z, 4), "blocked_by": blocked}
