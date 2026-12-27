"""Where an elevator stands (Opening.style = "elevator"): pure geometry, no pxr.

The car is outside the room, behind the wall the opening is in, so no floor or ceiling needs a hole:

    room | wall | sill SILL (with the landing door over it) | GAP | car (interior `car` = width x depth) | walls

The sill belongs to the floor and the car's floor starts GAP after it. A TurtleBot3 crosses gaps up to 30 mm and
steps up to 5 mm at 0.2 m/s (measured; 50 mm / +10 mm stop it). The sill is level with both floors and starts where the
room's slab ends: at 0.47 m/s a step of only 1 mm tipped the TurtleBot3 up to 14 deg forwards. Every floor of a building
(agentic_sim_world_gen.building) has the opening at the same place.
"""

from __future__ import annotations

import math
from typing import Any

SILL = 0.10  # [m] past the wall's outer face: the door's panels and header end at 0.09
GAP = 0.015  # [m] sill to car floor
CAR_WALL = 0.05
CAR_FLOOR = 0.10
CAR_HEAD = 0.20  # [m] car ceiling above the door's top
LANDING = 0.45  # [m] from the wall to the edge of a robot that waits in front of the door

Pt = tuple[float, float]


def openings(geom) -> list[tuple[Any, Any]]:
    """(wall, opening) of the room's elevators."""
    return [(w, o) for w in geom.walls for o in w.openings if o.style == "elevator"]


def car_frame(geom, w, o) -> dict[str, Any]:
    """The car of opening `o` in wall `w`, in the room's frame [m, deg].
    yaw: from the door into the car. interior / outline: polygons without / with the car's walls. doorway: from the
    room through the wall and over the sill up to the car. sill: from the edge of the room's slab, so both can
    be at z = 0 (they overlap only if the slab reaches more than SILL / 2 past the wall). walls: polygons of the back and the two sides."""
    u0, u1 = w.interval(o)
    mid, out, t = (u0 + u1) / 2, -geom.inner_side(w, (u0 + u1) / 2), w.thickness
    width, depth = o.car
    front = t / 2 + SILL + GAP

    def rect(a0: float, a1: float, n0: float, n1: float) -> list[Pt]:
        return w.rect(mid + a0, mid + a1, out * n0, out * n1)

    h, c = width / 2, CAR_WALL
    dx, dy = w.normal[0] * out, w.normal[1] * out
    (mx, my), (x0, y0, x1, y1) = w.at(mid, 0.0), geom.slab
    ends = ((mx, dx, x0, x1), (my, dy, y0, y1))
    edge = min(((hi if d > 0 else lo) - m) / d for m, d, lo, hi in ends if abs(d) > 1e-6)  # along the normal
    s0, s1 = min(max(edge, 0.0), t / 2 + SILL / 2), t / 2 + SILL
    return {
        "center": w.at(mid, out * (front + depth / 2)), "yaw": round(math.degrees(math.atan2(dy, dx)), 4) % 360.0,
        "size": (width, depth), "door_width": u1 - u0,
        "interior": rect(-h, h, front, front + depth),
        "outline": rect(-h - c, h + c, front, front + depth + c),
        "doorway": rect(-(u1 - u0) / 2, (u1 - u0) / 2, -t / 2, front),
        "sill": rect(-h, h, s0, s1),
        "walls": [rect(-h - c, -h, front, front + depth + c), rect(h, h + c, front, front + depth + c),
                  rect(-h, h, front + depth, front + depth + c)],
    }


def landing(geom, w, o, radius: float) -> Pt:
    """Where a robot of `radius` waits for the car: in the room, in the middle of the door."""
    u0, u1 = w.interval(o)
    return w.at((u0 + u1) / 2, geom.inner_side(w, (u0 + u1) / 2) * (w.thickness / 2 + LANDING + radius))
