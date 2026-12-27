"""A robot's outline seen from above: a polygon [[x, y], ...] in base_link [m], x forward.

Optional next to a robot's `radius`, the circle about base_link that covers it. Nav2 gets the polygon, and add-robot
checks the start pose with it; the static reachability (nav_map) stays a circle.
"""

from __future__ import annotations

import math
from typing import Any

Pt = tuple[float, float]


def problem(points: Any, radius: Any = None) -> str | None:
    """What is wrong with `points` as a footprint, or None."""
    def num(v: Any) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    if not (isinstance(points, (list, tuple)) and len(points) >= 3
            and all(isinstance(p, (list, tuple)) and len(p) == 2 and all(num(v) for v in p) for p in points)):
        return "must be a list of 3 or more [x, y] points in base_link [m]"
    pts = [(float(x), float(y)) for x, y in points]
    edges = list(zip(pts, pts[1:] + pts[:1]))
    if any(_cross(*e, *g) for i, e in enumerate(edges) for g in edges[i + 2:]):
        return "crosses itself: list the corners in order around the robot"
    if not inside((0.0, 0.0), pts) or min(seg_dist((0.0, 0.0), *e) for e in edges) < 1e-6:
        return "must contain base_link's origin (0, 0), not on its edge"
    far = max(math.hypot(*p) for p in pts)
    if num(radius) and far > radius + 1e-6:
        return f"reaches {far:.3f} m from base_link, beyond radius {radius}; radius must cover it"
    return None


def half_width(robot: dict[str, Any]) -> float:
    """Half the width [m] the robot needs to drive straight: the footprint's largest |y|, or the radius without one."""
    fp = robot.get("footprint")
    return max(abs(float(y)) for _, y in fp) if fp else float(robot["radius"])


def map_warning(model: str, robot: dict[str, Any], nav_radius: float | None) -> str | None:
    """Why the map in nav/ (made for a circle of nav_radius) is too optimistic for this robot, or None."""
    need = half_width(robot)
    if nav_radius is None or need <= nav_radius:
        return None
    return (f"{model} has {'half width' if robot.get('footprint') else 'radius'} {need} m, larger than the "
            f"{nav_radius} m nav/ was made for; run nav_map with a larger robot_radius")


def placed(points: Any, x: float, y: float, yaw_deg: float) -> list[Pt]:
    """The footprint in the map frame for a robot at (x, y, yaw)."""
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    return [(x + c * px - s * py, y + s * px + c * py) for px, py in points]


def inside(p: Pt, poly: list[Pt]) -> bool:
    hit = False
    for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
        if (ay > p[1]) != (by > p[1]) and p[0] < ax + (p[1] - ay) * (bx - ax) / (by - ay):
            hit = not hit
    return hit


def seg_dist(p: Pt, a: Pt, b: Pt) -> float:
    """Distance from p to the segment ab."""
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.dist(p, (ax + t * dx, ay + t * dy))


def _cross(a: Pt, b: Pt, c: Pt, d: Pt) -> bool:
    def side(p: Pt, q: Pt, r: Pt) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def poly_seg_dist(poly: list[Pt], a: Pt, b: Pt) -> float:
    """Distance between a polygon (filled) and the segment ab; 0 when they overlap."""
    edges = list(zip(poly, poly[1:] + poly[:1]))
    if inside(a, poly) or inside(b, poly) or any(_cross(p, q, a, b) for p, q in edges):
        return 0.0
    return min(min(seg_dist(a, p, q), seg_dist(b, p, q), seg_dist(p, a, b)) for p, q in edges)
