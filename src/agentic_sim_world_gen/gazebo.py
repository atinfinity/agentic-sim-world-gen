"""The scene as a Gazebo world: <scene>/nav/world.sdf, for Nav2 tests on a machine without a GPU.

One static model of plain shapes from the same nav.solids() as the 2D nav map, so the two agree: the world frame is
the map frame, and what the map leaves out (rugs, doors, things on the ceiling, things lower than the robot's
min_height) is not here either. Things above the robot stay, at their real height. Objects are their bounding
boxes. Water is only in the map (and in the keepout mask): there is nothing to bump into.

SDFormat 1.11 (Gazebo Harmonic), written without Gazebo, ROS or USD. No robot is in it.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Any

from agentic_sim_world_gen import nav

if TYPE_CHECKING:
    from agentic_sim_world_gen.scene.spec import ResolvedScene

WORLD = "agentic_sim_world_gen"  # the same for every scene: gz topics are /world/<name>/...
MIN_SIZE = 0.001  # [m] a picture without thickness still needs a box
MARGIN = 5.0  # [m] of ground drawn around the scene (the collision plane has no end)
# naming any plugin turns Gazebo's default ones off, and those have no sensors
PLUGINS = (("physics", "Physics"), ("user-commands", "UserCommands"), ("scene-broadcaster", "SceneBroadcaster"),
           ("sensors", "Sensors"), ("imu", "Imu"))
COLORS = {"wall": "0.85 0.85 0.82 1", "building": "0.7 0.68 0.65 1", "object": "0.65 0.48 0.32 1",
          "curb": "0.6 0.6 0.6 1", "level": "0.6 0.6 0.6 1", "rail": "0.25 0.25 0.25 1"}
GRAY, GROUND = "0.75 0.75 0.75 1", "0.45 0.45 0.45 1"

Pose = tuple[float, float, float, float, float, float]  # x y z [m], roll pitch yaw [rad]


def _nums(*v: float) -> str:
    return " ".join(f"{round(x, 5) + 0.0:.10g}" for x in v)


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrs: str) -> ET.Element:
    e = ET.SubElement(parent, tag, attrs)
    e.text = text
    return e


def _box(size: tuple[float, float, float]) -> ET.Element:
    g = ET.Element("geometry")
    _sub(_sub(g, "box"), "size", _nums(*(max(v, MIN_SIZE) for v in size)))
    return g


def _prism(poly: list[nav.Pt], z: tuple[float, float]) -> tuple[Pose, ET.Element]:
    """A box if the outline is a rectangle, else a polyline extruded up from its pose."""
    h = z[1] - z[0]
    def once(poly):  # a closed outline repeats its first point
        return [p for p, q in zip(poly, poly[1:] + poly[:1], strict=True) if math.dist(p, q) > 1e-5]

    if len(poly) != 4:  # four points may be a box without thickness
        poly = once(poly)
    if len(poly) == 4:
        a, b, c, d = poly
        if math.dist(((a[0] + c[0]) / 2, (a[1] + c[1]) / 2), ((b[0] + d[0]) / 2, (b[1] + d[1]) / 2)) < 1e-6 \
                and abs(math.dist(a, c) - math.dist(b, d)) < 1e-6:
            # from the longer side: the other one may have no length
            yaw = math.atan2(b[1] - a[1], b[0] - a[0]) if math.dist(a, b) >= math.dist(b, c) else \
                math.atan2(b[0] - c[0], c[1] - b[1])
            return ((a[0] + c[0]) / 2, (a[1] + c[1]) / 2, (z[0] + z[1]) / 2, 0.0, 0.0, yaw), \
                _box((math.dist(a, b), math.dist(b, c), h))
    poly = once(poly)
    g = ET.Element("geometry")
    line = _sub(g, "polyline")
    # points around the pose: far from it, Gazebo 8 fails to triangulate some round outlines (and draws nothing)
    cx, cy = ((min(v) + max(v)) / 2 for v in zip(*poly, strict=True))
    for x, y in poly:
        _sub(line, "point", _nums(x - cx, y - cy))
    _sub(line, "height", _nums(max(h, MIN_SIZE)))
    return (cx, cy, z[0], 0.0, 0.0, 0.0), g


def _bar(r: dict[str, Any]) -> tuple[Pose, ET.Element]:
    """A handrail bar or post (levels.rails), as compose places it: local x runs from a to b."""
    from agentic_sim_world_gen.scene.levels import BAR

    a, b = r["a"], r["b"]
    dx, dy, dz = (q - p for p, q in zip(a, b, strict=True))
    run = math.hypot(dx, dy)
    yaw = math.atan2(dy, dx) if run > 1e-9 else 0.0
    mid = [(p + q) / 2 for p, q in zip(a, b, strict=True)]
    return (mid[0], mid[1], mid[2], 0.0, -math.atan2(dz, run), yaw), _box((math.dist(a, b), BAR, BAR))


def shapes(scene: ResolvedScene, robot: nav.Robot | None = None) -> list[tuple[nav.Solid, Pose, ET.Element]]:
    """(what it is, pose, <geometry>) of every shape of the world."""
    from agentic_sim_world_gen.layout.room import RoomGeometry

    robot = robot or nav.Robot()
    out = []
    geom = RoomGeometry(scene.spec.room)
    for s in nav.solids(scene, geom, robot):
        if s.kind == "stairs":
            out += [(s, (*b["center"], 0.0, 0.0, math.radians(b["yaw"])), _box(b["size"])) for b in s.parts]
        elif s.kind == "rail":
            out += [(s, *_bar(r)) for r in s.parts]
        elif s.kind != "water" and (s.kind in nav.RAISED | nav.ANY_HEIGHT
                                      or s.z[1] - min(map(geom.ground_z, s.poly)) > robot.min_height):
            out.append((s, *_prism(s.poly, s.z)))
    return out


def world(scene: ResolvedScene, robot: nav.Robot | None = None) -> str:
    """The SDF text."""
    from agentic_sim_world_gen.layout.room import RoomGeometry

    sdf = ET.Element("sdf", version="1.11")
    w = _sub(sdf, "world", name=WORLD)
    for lib, cls in PLUGINS:
        p = _sub(w, "plugin", filename=f"gz-sim-{lib}-system", name=f"gz::sim::systems::{cls}")
        if cls == "Sensors":
            _sub(p, "render_engine", "ogre2")
    look = _sub(w, "scene")
    _sub(look, "ambient", "0.6 0.6 0.6 1")
    _sub(look, "background", "0.7 0.8 0.9 1")
    _sub(look, "shadows", "false")
    sun = _sub(w, "light", name="sun", type="directional")
    _sub(sun, "cast_shadows", "false")
    _sub(sun, "pose", "0 0 10 0 0 0")
    _sub(sun, "diffuse", "0.8 0.8 0.8 1")
    _sub(sun, "specular", "0.1 0.1 0.1 1")
    _sub(sun, "direction", "-0.4 0.3 -0.9")

    def add(link: ET.Element, name: str, pose: Pose, geometry: ET.Element, color: str) -> None:
        for tag in ("collision", "visual"):  # SDFormat wants different names for the two
            e = _sub(link, tag, name=f"{name}_{tag}")
            _sub(e, "pose", _nums(*pose))
            e.append(geometry)
        m = _sub(e, "material")
        _sub(m, "ambient", color)
        _sub(m, "diffuse", color)

    def model(name: str) -> ET.Element:
        m = _sub(w, "model", name=name)
        _sub(m, "static", "true")
        return _sub(m, "link", name="link")

    x0, y0, x1, y1 = nav._extent(RoomGeometry(scene.spec.room))
    ground = ET.Element("geometry")
    plane = _sub(ground, "plane")
    _sub(plane, "normal", "0 0 1")
    _sub(plane, "size", _nums(x1 - x0 + 2 * MARGIN, y1 - y0 + 2 * MARGIN))
    add(model("ground"), "ground", ((x0 + x1) / 2, (y0 + y1) / 2, 0.0, 0.0, 0.0, 0.0), ground, GROUND)
    link = model("scene")
    for n, (s, pose, geometry) in enumerate(shapes(scene, robot)):  # the number keeps the names apart
        add(link, f"{re.sub(r'[^0-9A-Za-z]+', '_', s.id)}_{n}", pose, geometry, COLORS.get(s.kind, GRAY))
    ET.indent(sdf)
    return '<?xml version="1.0"?>\n' + ET.tostring(sdf, encoding="unicode") + "\n"

