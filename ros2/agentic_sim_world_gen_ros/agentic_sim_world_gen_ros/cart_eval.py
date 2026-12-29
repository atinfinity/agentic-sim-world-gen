"""cart_eval: an AGV drives under a cart, lifts it, carries it to another place and puts it down, again and again.

    cart_eval SCENE --from 14,2.9,0 --to 12,8.8,180 --runs 10 --isaac-python <venv>/bin/python

A place is where the robot stands with the cart on it: a place of nav/places.json or x,y,yaw_deg. Nav2 drives to BEHIND_M behind
it, with the outline of the robot, and with that of the cart around it while it carries. The last metres, under the cart and
to the place, are a straight line that is steered here. Where the cart is, and the robot on that line, comes from the simulator,
not from a sensor: this measures the driving and the carrying, not a detection of carts.

It needs `agentic-sim-world-gen ros2-pkg SCENE` of a scene with --model iw_hub."""

from __future__ import annotations

import argparse
import math
import random
import re
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import bringup_eval, outputs
from .arm_scene import pose, tilt_deg, turned
from .floors_eval import check_alive
from .nav2_eval import (
    LOCALIZATION_NEXT,
    NOT_READY_NEXT,
    READY_POLL_S,
    EvalError,
    _reset_start,
    _transient,
    _wait_localized,
    _wait_ready,
    _wait_still,
)
from .outputs import OutputsError
from .sim_body import CARRIED, SimBody, StageError, repeat

EVAL_DIR, FILE = "nav2_eval", "cart.json"
CART_FILE, ENTITY = "assets/cart.usda", "eval_cart"
CART = (0.90, 0.94)  # [m] length and width; the legs stand at its corners
LEG, DECK_Z, DECK = 0.04, 0.25, 0.03  # [m] the deck hangs 2 cm above the lowered plate of iw.hub, which rises by 4
PALLET = (0.8, 0.6, 0.144)  # [m] a half pallet, on the deck
CARTON = (0.4, 0.3, 0.2)  # [m] four to a layer, two layers
KG = 100.0

STAGES = ("drive there", "pick up", "drive on", "put down")
BEHIND_M = 2.0  # behind the place, on its line: the robot is all out from under the cart, with room to steer
GATE_M = 0.1  # before the front of the robot gets between the legs it has to be in line
GATE_OFF_M, GATE_DEG = 0.03, 2.0  # there are 10 cm on each side
PASSES = 5  # to and fro in front of the cart
SPEED, SLOW, TURN = 0.25, 0.03, 0.4  # [m/s], [m/s], [rad/s] on the line
END_M = 0.005
LIFTED_M = 0.005
LOST_M = 0.2  # the cart this far from the middle of the plate is not carried any more
PLACED_M, PLACED_DEG, UPRIGHT_DEG = 0.10, 5.0, 2.0
APART_M = 3.5
DRIVE_S, LINE_S = 240.0, 60.0  # sim time

Pose2 = tuple[float, float, float]  # x, y [m], yaw [rad]


def load_parts() -> list[tuple[str, tuple[float, ...], tuple[float, ...], tuple[float, ...]]]:
    """What is seen of the load: name, size, middle (z from the top of the deck) and colour of the boards of the pallet and the cartons."""
    (a, b, h), (l, w, t), board, wood = PALLET, CARTON, 0.022, (0.72, 0.56, 0.36)
    block = h - 3 * board
    out = [(f"skid{i}", (a, 0.1, board), (0, y, board / 2), wood) for i, y in enumerate((-b / 2 + 0.05, 0, b / 2 - 0.05))]
    out += [(f"block{i}{j}", (0.1, 0.1, block), (x, y, board + block / 2), wood)
            for i, x in enumerate((-a / 2 + 0.05, 0, a / 2 - 0.05)) for j, y in enumerate((-b / 2 + 0.05, 0, b / 2 - 0.05))]
    out += [(f"beam{i}", (0.1, b, board), (x, 0, h - 1.5 * board), wood) for i, x in enumerate((-a / 2 + 0.05, 0, a / 2 - 0.05))]
    out += [(f"board{i}", (a, 0.1, board), (0, -b / 2 + 0.05 + i * (b - 0.1) / 4, h - board / 2), wood) for i in range(5)]
    for k in range(8):
        x, y, z = (k % 2 - 0.5) * l, (k // 2 % 2 - 0.5) * w, h + (k // 4 + 0.5) * t
        shade = 1 - 0.06 * (k * 3 % 4)
        out += [(f"carton{k}", (l - 0.008, w - 0.008, t - 0.003), (x, y, z), tuple(round(c * shade, 3) for c in (0.74, 0.55, 0.34))),
                (f"tape{k}", (l - 0.006, 0.05, t - 0.001), (x, y, z), (0.85, 0.76, 0.58))]
    return out


def cart_usda(kg: float) -> str:
    """One rigid body: four legs, a deck and a pallet with cartons, which is one box to the physics. Its origin is on the floor below
    its middle."""
    (a, b), leg, top, high = CART, LEG / 2, DECK_Z + DECK, PALLET[2] + 2 * CARTON[2]
    hidden = '\n        token visibility = "invisible"'
    solid = 'prepend apiSchemas = ["PhysicsCollisionAPI"]'
    parts = [("deck", (a, b, DECK), (0, 0, DECK_Z + DECK / 2), (0.15, 0.35, 0.7), solid),
             *((f"leg{i}", (LEG, LEG, DECK_Z), (x * (a / 2 - leg), y * (b / 2 - leg), DECK_Z / 2), (0.2, 0.2, 0.2), solid)
               for i, (x, y) in enumerate(((1, 1), (1, -1), (-1, 1), (-1, -1)))),
             ("load", (*PALLET[:2], high), (0, 0, top + high / 2), (0.7, 0.7, 0.7), solid),
             *((name, size, (x, y, top + z), color, "") for name, size, (x, y, z), color in load_parts())]
    text = f"""#usda 1.0
(
    defaultPrim = "Cart"
    metersPerUnit = 1
    upAxis = "Z"
)

def Xform "Cart" (
    prepend apiSchemas = ["PhysicsRigidBodyAPI", "PhysicsMassAPI"]
)
{{
    float physics:mass = {kg}
"""
    for name, size, at, color, api in parts:
        text += f"""
    def Cube "{name}" (
        {api}
    )
    {{
        double size = 1{hidden if name == "load" else ""}
        color3f[] primvars:displayColor = [{color}]
        double3 xformOp:translate = {tuple(round(float(v), 4) for v in at)}
        double3 xformOp:scale = {tuple(round(float(v), 4) for v in size)}
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]
    }}
"""
    return text + "}\n"


def ahead(p: Pose2, x: float, y: float = 0.0) -> Pose2:
    """The pose x in front of p and y to its left."""
    c, s = math.cos(p[2]), math.sin(p[2])
    return p[0] + c * x - s * y, p[1] + s * x + c * y, p[2]


def off_line(line: Pose2, at: Pose2) -> Pose2:
    """`at` seen from `line`: how far in front of it, to its left, and turned."""
    c, s = math.cos(line[2]), math.sin(line[2])
    dx, dy = at[0] - line[0], at[1] - line[1]
    return c * dx + s * dy, -s * dx + c * dy, math.remainder(at[2] - line[2], math.tau)


def steer(off: Pose2, goal: float) -> tuple[float, float]:
    """v and w of a robot with two wheels that goes to `goal` [m] along the line, forwards or backwards, and onto it on the way."""
    left = goal - off[0]
    way = math.copysign(1.0, left)
    turn = -way * max(-0.5, min(0.5, math.atan(2.0 * off[1]))) - off[2]
    v = max(SLOW, min(SPEED, 0.8 * abs(left))) * max(0.0, 1 - abs(turn) / 0.35)  # far off its heading it turns on the spot
    return way * v, max(-TURN, min(TURN, 2.0 * turn))


def loaded_footprint(footprint: list[list[float]], plate_x: float) -> list[list[float]]:
    """The rectangle around the robot and the cart on it."""
    xs = [*(p[0] for p in footprint), plate_x - CART[0] / 2, plate_x + CART[0] / 2]
    ys = [*(p[1] for p in footprint), -CART[1] / 2, CART[1] / 2]
    return [[max(xs), max(ys)], [max(xs), min(ys)], [min(xs), min(ys)], [min(xs), max(ys)]]


def place(text: str, places: list[dict[str, Any]]) -> Pose2:
    """A place of places.json, or x,y,yaw_deg."""
    if (p := next((p for p in places if p["id"] == text), None)) is not None:
        return float(p["x"]), float(p["y"]), math.radians(float(p.get("yaw_deg", 0.0)))
    try:
        x, y, deg = map(float, text.split(","))
    except ValueError:
        raise EvalError(f"no place {text!r}: give x,y,yaw_deg or one of {', '.join(p['id'] for p in places)}") from None
    return x, y, math.radians(deg)


def blocked(map_yaml: str, at: Pose2, box: tuple[float, float, float, float]) -> tuple[float, float] | None:
    """A point of the rectangle (x0, x1, y0, y1, seen from `at`) where the map is not free."""
    from PIL import Image

    text = Path(map_yaml).read_text(encoding="utf-8")
    res = float(re.search(r"^resolution:\s*(\S+)", text, re.MULTILINE)[1])
    ox, oy = map(float, re.search(r"^origin:\s*\[([^\]]+)\]", text, re.MULTILINE)[1].split(",")[:2])
    with Image.open(outputs._map_image(Path(map_yaml))) as im:
        grid = np.asarray(im.convert("L"))[::-1]
    x0, x1, y0, y1 = box
    for x in np.arange(x0, x1 + res / 2, res / 2):
        for y in np.arange(y0, y1 + res / 2, res / 2):
            px, py, _ = ahead(at, x, y)
            i, j = math.floor((py - oy) / res), math.floor((px - ox) / res)
            if not (0 <= i < grid.shape[0] and 0 <= j < grid.shape[1]) or grid[i, j] < 250:
                return round(float(px), 2), round(float(py), 2)
    return None


def starts(at: Pose2, runs: int, spread: float, turn: float, seed: int) -> list[Pose2]:
    """Where the robot has to stand under the cart in each run: up to `spread` [m] to a side and ahead, and `turn` [deg] off."""
    r = random.Random(seed)
    out = []
    for _ in range(runs):
        x, y, a = r.uniform(-spread, spread), r.uniform(-spread, spread), math.radians(r.uniform(-turn, turn))
        p = ahead(at, x, y)
        out.append((p[0], p[1], p[2] + a))
    return out


class Truck(SimBody):
    """The base, the lift, the outline Nav2 keeps free, and the cart."""

    def _connect(self, n: Any) -> None:
        from geometry_msgs.msg import Polygon, PolygonStamped
        from std_msgs.msg import Float32

        self._lift = n.create_publisher(Float32, self._topics.get("lift_command", "/lift/command"), 1)
        self._outlines = [n.create_publisher(Polygon, f"/{c}_costmap/footprint", 1) for c in ("local", "global")]
        self._seen: dict[str, Any] = {}
        n.create_subscription(Float32, self._topics.get("lift_position", "/lift/position"), lambda m: self._seen.update(lift=m.data), 10)
        for c in ("local", "global"):
            n.create_subscription(PolygonStamped, f"/{c}_costmap/published_footprint",
                                  lambda m, c=c: self._seen.update({c: area([(p.x, p.y) for p in m.polygon.points])}), 10)

    def ready(self) -> bool:
        return super().ready() and "lift" in self._seen and all(p.get_subscription_count() for p in (self._lift, *self._outlines))

    def drive(self, v: float, w: float) -> None:
        from geometry_msgs.msg import Twist

        t = Twist()
        t.linear.x, t.angular.z = float(v), float(w)
        self._cmd_vel.publish(t)

    def lift(self, z: float) -> None:
        from std_msgs.msg import Float32

        self._lift.publish(Float32(data=float(z)))

    def lift_at(self) -> float:
        return self._seen["lift"]

    def outline(self, points: list[list[float]]) -> None:
        """Both costmaps take this footprint, and with it the controller and the collision monitor. Waits until they have."""
        from geometry_msgs.msg import Point32, Polygon

        want = area(points)
        for c in ("local", "global"):
            self._seen.pop(c, None)
        for p in self._outlines:
            p.publish(Polygon(points=[Point32(x=float(x), y=float(y)) for x, y in points]))
        for _ in range(100):
            self.wait(0.1)
            if all(abs(self._seen.get(c, 0.0) - want) < 0.15 * want for c in ("local", "global")):  # they pad it by a centimetre
                return
        raise EvalError(f"the costmaps did not take the outline of {want:.2f} m2: {self._seen}")


def area(points: list[Any]) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, [*points[1:], points[0]]))) / 2


class Task:
    """One run after the other. to: where the robot stands when it puts the cart down."""

    def __init__(self, nav: Any, body: Any, robot: dict[str, Any], to: Pose2, clock: Callable[[], float], sleep: Callable[[float], None]):
        self.nav, self.body, self.to, self.clock, self.sleep = nav, body, to, clock, sleep
        self.footprint, self.up, self.speed = robot["footprint"], float(robot["lift"]["max"]), float(robot["lift"]["speed"])
        self.plate = float(robot["lift"]["plate"]["centre"][0])
        self.front = max(p[0] for p in self.footprint)

    def cart_of(self, robot: Pose2) -> np.ndarray:
        """Where the cart is that stands over the plate of a robot here."""
        x, y, a = ahead(robot, self.plate)
        return pose((x, y, 0.0), turned(a))

    def under(self) -> Pose2:
        """Where the robot has to stand for the cart as it stands now."""
        m = self.body.where()
        return ahead((m[0, 3], m[1, 3], math.atan2(m[1, 0], m[0, 0])), -self.plate)

    def here(self) -> Pose2:
        x, y, deg = self.nav.true_pose()
        return x, y, math.radians(deg)

    def go(self, to: Pose2) -> None:
        r = self.nav.go({"x": to[0], "y": to[1], "yaw_deg": math.degrees(to[2])}, DRIVE_S)
        if r["status"] != "succeeded":
            raise StageError(f"Nav2: {r['status']}" + (f" ({r['error_msg']})" if r.get("error_msg") else ""))
        _wait_still(self.nav, self.clock, self.sleep)

    def line(self, line: Pose2, goal: float) -> Pose2:
        """Along the line to `goal` [m] from its pose; where the robot then is, seen from that pose."""
        t0 = self.nav.now()
        off = off_line(line, self.here())
        way = math.copysign(1.0, goal - off[0])
        try:
            while way * (goal - off[0]) > END_M:
                if self.nav.now() - t0 > LINE_S:
                    raise StageError(f"still {abs(goal - off[0]):.2f} m to go on the line after {LINE_S:.0f} s")
                self.body.drive(*steer(off, goal))
                self.body.wait(0.05)
                off = off_line(line, self.here())
        finally:
            self.body.drive(0.0, 0.0)
        _wait_still(self.nav, self.clock, self.sleep)
        return off_line(line, self.here())

    def in_line(self, line: Pose2, gate: float) -> None:
        """To `gate` on the line, and back and there again until the robot is on it."""
        for _ in range(PASSES):
            off = self.line(line, gate)
            if abs(off[1]) <= GATE_OFF_M and abs(off[2]) <= math.radians(GATE_DEG):
                return
            self.line(line, -BEHIND_M)
        raise StageError(f"not in line after {PASSES} tries: {off[1] * 100:.0f} cm and {math.degrees(off[2]):.0f} deg off")

    def set_lift(self, z: float) -> None:
        self.body.lift(z)
        self.body.wait(self.up / self.speed + 1.0)
        if abs(self.body.lift_at() - z) > 0.005:
            raise StageError(f"the lift is at {self.body.lift_at() * 100:.1f} cm, not at {z * 100:.1f}")

    def slip(self) -> float:
        """How far the cart is from the middle of the plate."""
        m, (x, y, _) = self.body.where(), ahead(self.here(), self.plate)
        return math.hypot(m[0, 3] - x, m[1, 3] - y)

    def clear(self) -> None:
        if not self.nav.clear_costmaps():
            raise EvalError("the costmaps could not be cleared")

    def pick_up(self) -> None:
        line = self.under()
        self.in_line(line, self.plate - CART[0] / 2 - self.front - GATE_M)
        self.line(line, 0.0)
        z = self.body.where()[2, 3]
        self.set_lift(self.up)
        if (rose := self.body.where()[2, 3] - z) < LIFTED_M:
            raise StageError(f"the cart rose by {rose * 1000:.0f} mm only")
        self.body.outline(loaded_footprint(self.footprint, self.plate))
        self.clear()  # its legs are in there

    def carry(self) -> None:
        self.go(ahead(self.to, -BEHIND_M))
        if (off := self.slip()) > LOST_M:
            raise StageError(f"the cart is {off:.2f} m from the middle of the plate")

    def put_down(self) -> None:
        self.in_line(self.to, -BEHIND_M / 2)
        self.line(self.to, 0.0)
        self.set_lift(0.0)
        self.line(self.under(), -BEHIND_M)
        self.body.outline(self.footprint)

    def recover(self, free: list[Pose2]) -> None:
        """Down with the lift, the robot's own outline, and the cart to that of the `free` places that is farther from the robot:
        for a run that ended somewhere, maybe with the cart where the robot starts."""
        self.body.drive(0.0, 0.0)
        self.set_lift(0.0)
        self.body.outline(self.footprint)
        x, y, _ = self.here()
        self.body.put(ENTITY, CART_FILE, self.cart_of(max(free, key=lambda p: math.hypot(p[0] - x, p[1] - y))))

    def run(self, start: Pose2) -> dict[str, Any]:
        self.body.put(ENTITY, CART_FILE, self.cart_of(start))
        self.clear()
        t0, times, stage, error = self.nav.now(), {}, None, ""
        for stage, step in zip(STAGES, (lambda: self.go(ahead(self.under(), -BEHIND_M)), self.pick_up, self.carry, self.put_down)):
            t = self.nav.now()
            try:
                step()
            except StageError as e:
                error = str(e)
            times[stage] = round(self.nav.now() - t, 1)
            if error:
                break
        return self.result(stage, error, times, self.nav.now() - t0)

    def result(self, stage: str, error: str, times: dict[str, float], took: float) -> dict[str, Any]:
        m, want = self.body.where(), self.cart_of(self.to)
        off = math.hypot(m[0, 3] - want[0, 3], m[1, 3] - want[1, 3])
        tilt = tilt_deg(m[:3, :3])
        yaw = math.degrees(math.remainder(math.atan2(m[1, 0], m[0, 0]) - self.to[2], math.tau))
        if not error and (off > PLACED_M or abs(yaw) > PLACED_DEG or tilt > UPRIGHT_DEG):
            error = f"the cart is {off:.2f} m and {yaw:.0f} deg from its place, and tilted by {tilt:.0f} deg"
        return {"status": "failed" if error else CARRIED, "stage": stage if error else None, "error": error, "off_m": round(off, 4),
                "turned_deg": round(yaw, 2), "tilt_deg": round(tilt, 2), "elapsed_s": round(took, 1), "times": times}


def check_places(at: dict[str, Pose2], first: list[Pose2], robot: dict[str, Any], map_yaml: str, spread: float) -> None:
    """The cart and the way in and out need room on the map, for each of the poses `first` it starts from. The two places and the
    start of the robot are not on top of each other."""
    box = loaded_footprint(robot["footprint"], robot["lift"]["plate"]["centre"][0])
    (x1, y1), (x0, y0) = box[0], box[2]
    for key, poses in (("from", first), ("to", [at["to"]])):
        for p in poses:
            if hit := blocked(map_yaml, p, (x0 - BEHIND_M, x1, y0, y1)):
                raise EvalError(f"no room at --{key}: the map is not free at {hit[0]}, {hit[1]}. The robot stands at the place with the cart on it "
                                f"and comes from {BEHIND_M:g} m behind, {y1 - y0:.2f} m wide" + (", up to --spread and --turn off" if key == "from" else ""))
    home, apart = (robot["pose"]["x"], robot["pose"]["y"]), APART_M + math.hypot(spread, spread)
    for a, b, what in ((at["from"], at["to"], "--from and --to"), (at["from"], home, "--from and the start of the robot"),
                       (at["to"], home, "--to and the start of the robot")):
        if (d := math.hypot(a[0] - b[0], a[1] - b[1])) < apart:
            raise EvalError(f"{what} are {d:.1f} m apart; it takes {apart:.1f} m")


def evaluate(scene: str, isaac_python: str, start: str, goal: str, runs: int, spread: float = 0.1, turn: float = 5.0, seed: int = 0,
             kg: float = KG, *, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """All runs in one bringup. cart.json is written after each."""
    pkg = outputs.ros2_package(scene)
    d = Path(pkg["scene"])
    robot = outputs._load(d / "ros" / "robot.json")
    if not robot.get("lift") or not robot.get("footprint"):
        raise EvalError("the robot has no lift: run agentic-sim-world-gen add-robot --model iw_hub and agentic-sim-world-gen ros2-pkg")
    nav_in = outputs.nav_inputs(scene)
    at = {"from": place(start, nav_in["places"]), "to": place(goal, nav_in["places"])}
    first = starts(at["from"], runs, spread, turn, seed)
    check_places(at, first, robot, nav_in["map_yaml"], spread)
    bringup_eval.check_free()
    usd = d / CART_FILE
    usd.parent.mkdir(exist_ok=True)
    usd.write_text(cart_usda(kg), encoding="utf-8")
    path = d / EVAL_DIR / FILE
    out: dict[str, Any] = {"scene": str(d), "from": start, "to": goal, "cart_kg": kg, "seed": seed, "spread_m": spread, "turn_deg": turn, "runs": []}
    bringup_eval.write_json(path, out)
    with (bringup_eval.bringup(pkg, scene, isaac_python, args={"simulation_interfaces": "true"}, clock=clock, sleep=sleep) as (nav, deadline),
          Truck(nav, robot["topics"]) as body):
        task = Task(nav, body, robot, at["to"], clock, sleep)
        x, y, a = ahead(at["to"], -BEHIND_M)
        there = {"x": x, "y": y, "yaw_deg": math.degrees(a)}
        while not body.ready() or _transient(_wait_ready(nav, there, clock, sleep)[0]):
            bringup_eval.check_running()
            if clock() >= deadline:
                raise EvalError(NOT_READY_NEXT if body.ready() else "/lift/position, the costmaps or the simulation_interfaces services are missing")
            sleep(READY_POLL_S)
        if not _wait_localized(nav, sleep)[0]:
            raise EvalError(LOCALIZATION_NEXT)

        def recover() -> str | None:
            try:
                task.recover(list(at.values()))
            except StageError as e:
                return str(e)
            why = _reset_start(nav, clock, sleep)
            return None if why is None else f"the robot did not get back to its start ({why})"

        repeat(first, task.run, bringup_eval.check_running,
               lambda: check_alive(nav, there, clock, sleep), recover, out, path)
    return {**out, "cart_json": str(path)}


def table(runs: list[dict[str, Any]]) -> str:
    return bringup_eval.columns(
        ("run", "status", "failed in", "off [m]", "turned [deg]", "time [s]", *STAGES),
        [(str(k), r["status"], r["stage"] or "-", f"{r['off_m']:.3f}", f"{r['turned_deg']:.1f}", f"{r['elapsed_s']:.0f}",
          *(f"{r['times'][s]:.0f}" if s in r["times"] else "-" for s in STAGES)) for k, r in enumerate(runs, 1)])


def summary(runs: list[dict[str, Any]]) -> str:
    ok = [r for r in runs if r["status"] == CARRIED]
    if not ok:
        return f"carried 0/{len(runs)}"
    off = [r["off_m"] * 100 for r in ok]
    return (f"carried {len(ok)}/{len(runs)}, median {statistics.median(r['elapsed_s'] for r in ok):.0f} s, "
            f"{statistics.median(off):.1f} cm from its place (at most {max(off):.1f})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cart_eval", description="an AGV with a lift carries a cart from one place to another")
    ap.add_argument("scene", help="folder of the scene (or its name under $AGENTIC_SIM_WORLD_GEN_OUT)")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--from", dest="start", required=True, metavar="PLACE", help="a place of nav/places.json or x,y,yaw_deg: where the robot stands under the cart")
    ap.add_argument("--to", dest="goal", required=True, metavar="PLACE", help="where it stands when it puts the cart down")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--kg", type=float, default=KG, help="mass of the cart with its load")
    ap.add_argument("--spread", type=float, default=0.1, help="the cart starts up to this far off, along and across [m]")
    ap.add_argument("--turn", type=float, default=5.0, help="and turned by up to this [deg]")
    ap.add_argument("--seed", type=int, default=0, help="which places and turns")
    a = ap.parse_args(argv)
    if a.runs < 1 or not 0 <= a.spread <= 0.5 or not 0 <= a.turn <= 45 or not 0 < a.kg <= 1000:
        ap.error("--runs takes numbers from 1 on, --spread 0 to 0.5, --turn 0 to 45, --kg up to 1000")
    bringup_eval.stop_on_signals()
    try:
        r = evaluate(a.scene, a.isaac_python, a.start, a.goal, a.runs, a.spread, a.turn, a.seed, a.kg)
    except (EvalError, OutputsError) as e:
        print(f"cart_eval: {e}", file=sys.stderr)
        return 1
    print(table(r["runs"]), summary(r["runs"]), sep="\n\n")
    if "next" in r:
        print(f"stopped after {len(r['runs'])} of {a.runs} runs: {r['next']}")
    print(r["cart_json"])
    return 1 if "next" in r else 0


if __name__ == "__main__":
    sys.exit(main())
