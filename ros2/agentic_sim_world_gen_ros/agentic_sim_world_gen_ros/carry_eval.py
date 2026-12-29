"""carry_eval: a robot with an arm carries a box from one piece of furniture to another, again and again.

    carry_eval SCENE --from shelf --to desk --runs 10 --isaac-python <venv>/bin/python

Nav2 drives the base, MoveIt 2 plans the arm, and the plans are played on /joint_command. A run is: drive to the first piece,
take the box, drive to the second, put it down. The box counts as carried when it stands on the second piece within PLACED_M of
where it was meant to be. Where the box and the robot are comes from the simulator, not from a camera: this measures the
driving, the planning and the grip, not a recognition of objects.

It needs `agentic-sim-world-gen moveit-scene SCENE` and `agentic-sim-world-gen ros2-pkg SCENE` of a scene with --model ridgeback_franka, and the
packages moveit_ros_move_group, moveit_configs_utils and moveit_resources_panda_moveit_config."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import random
import re
import signal
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from . import arm_scene, bringup_eval, outputs
from .arm_client import JOINTS, ArmClient
from .arm_scene import Mesh, Spot, pose, turned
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
from .sim_body import SimBody, StageError, repeat

EVAL_DIR, FILE = "nav2_eval", "carry.json"
BOX = (0.05, 0.05, 0.12)  # [m]
BOX_KG, BOX_FRICTION = 0.2, 0.5
BOX_FILE = "assets/carry_box.usda"
ENTITY = "carry_box"

STAGES = ("drive there", "take", "drive on", "put")
STAND = 0.9  # [m] from the middle of the base to the box: the arm's base is 0.3 m further on
ROOM = 0.25  # [m] free above a surface: the box and the hand
INSET = {"from": 0.08, "to": 0.15}  # [m] the box behind the front edge
HOLD = 0.07 / 0.12  # of its height the hand holds a thing at,
LOWEST = 0.055  # [m] but no lower: the hand is 6 cm thick, and the arm hardly gets down to a low shelf
DEEP = 0.035  # [m] behind its front the finger tips are at most: the palm is 4.5 cm behind them
PITCH = 0.25  # [m] between things in a row: the hand is 0.2 m wide
GAP = 0.003  # [m] above the surface it is let go
CLEAR = 0.005  # [m] the box in the hand is planned with that much less at its bottom: it stands on something at first
BEFORE, LIFT, BACK = 0.12, 0.04, 0.2  # [m] in front of the box, above the surface, and back out
CARRY = (2.7, -1.2, 0.0, -2.6, 0.0, 2.97, 0.785)  # the hand level above the base, within its footprint
DECK = 0.03  # [m] the top of the base below the arm's base
NEAR = 1.6  # [m] furniture this close to the base is in the planning scene
MOVEIT = ("moveit_msgs", "moveit_ros_move_group", "moveit_configs_utils", "moveit_resources_panda_moveit_config")
MOVEIT_NEXT = "sudo apt install ros-$ROS_DISTRO-moveit ros-$ROS_DISTRO-moveit-resources-panda-moveit-config"
TRIES = 12  # plans of a whole take or put before giving up: the way the elbow points is chosen at random
ASIDE = 0.03  # [m] the arm keeps from the things that stand about: a path may go as near as it likes to what MoveIt knows
PUT_TRIES = 24  # a try takes 0.2 s, and down to a low shelf one in five is good
FINGERS_OPEN = 0.04
AHEAD_S = 0.1  # [s] a command of the arm is sent that much before its time: 6 physics steps; up to 3 pass without one

STAYS_M = 0.03
PLACED_M, PLACED_DEG = 0.05, 10.0
DRIVE_S, MOVE_S = 180.0, 30.0  # sim time
CLOSE_M, CLOSE_DEG = 0.01, 1.0

BOX_USDA = """#usda 1.0
(
    defaultPrim = "Box"
    metersPerUnit = 1
    upAxis = "Z"
)

def Xform "Box" (
    prepend apiSchemas = ["PhysicsRigidBodyAPI", "PhysicsMassAPI"]
)
{{
    float physics:mass = {kg}

    def Cube "Shape" (
        prepend apiSchemas = ["PhysicsCollisionAPI", "MaterialBindingAPI"]
    )
    {{
        double size = 1
        color3f[] primvars:displayColor = [(0.85, 0.25, 0.1)]
        rel material:binding:physics = </Box/Friction>
        double3 xformOp:scale = ({x}, {y}, {z})
        uniform token[] xformOpOrder = ["xformOp:scale"]
    }}

    def Material "Friction" (
        prepend apiSchemas = ["PhysicsMaterialAPI"]
    )
    {{
        float physics:dynamicFriction = {mu}
        float physics:staticFriction = {mu}
    }}
}}
"""


class Thing(NamedTuple):
    """What is carried. It stands upright; its frame is in its middle, with x the way the hand goes and y the way the fingers close."""

    name: str
    size: tuple[float, float, float]  # [m] along x, y and z
    file: str  # for the simulator

    @property
    def said(self) -> str:
        return "the box" if self.name == ENTITY else f"the {self.name.replace('_', ' ')}"

    @property
    def grip(self) -> np.ndarray:
        """Where the finger tips are, from its middle."""
        return np.array([min(0.0, DEEP - self.size[0] / 2), 0.0, max(LOWEST, HOLD * self.size[2]) - self.size[2] / 2])

    def side(self, yaw: float, to: float) -> float:
        """The yaw of the hand that takes it, when it is turned by yaw: from the side that looks most towards `to`. A thing that is no
        square is held across its y only."""
        return to + math.remainder(yaw - to, math.pi / 2 if self.size[0] == self.size[1] else math.pi)


CARTON = Thing(ENTITY, BOX, BOX_FILE)


class Robot(SimBody):
    """The joints, the base and the things, by topics and services."""

    def __init__(self, nav: Any, topics: dict[str, str]):
        super().__init__(nav, topics)
        self._joints: dict[str, float] = {}
        self._mount: np.ndarray | None = None

    def _connect(self, n: Any) -> None:
        from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
        from sensor_msgs.msg import JointState
        from tf2_msgs.msg import TFMessage

        n.create_subscription(JointState, self._topics.get("joint_states", "/joint_states"), self._on_joints, qos_profile_sensor_data)
        n.create_subscription(TFMessage, "/tf_static", self._on_static, QoSProfile(depth=10, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self._command = n.create_publisher(JointState, self._topics.get("joint_command", "/joint_command"), 10)

    def _on_joints(self, m: Any) -> None:
        self._joints = dict(zip(m.name, m.position))

    def _on_static(self, m: Any) -> None:
        for t in m.transforms:
            if t.child_frame_id == "panda_link0":
                p, q = t.transform.translation, t.transform.rotation
                self._mount = pose((p.x, p.y, p.z), arm_scene.from_quaternion(q.x, q.y, q.z, q.w))

    def ready(self) -> bool:
        return super().ready() and self._mount is not None and bool(self._joints)

    def arm_base(self) -> np.ndarray:
        """Where the arm's base is on the map."""
        x, y, deg = self._nav.true_pose()
        return pose((x, y, 0.0), turned(math.radians(deg))) @ self._mount

    def arm(self) -> list[float]:
        return [self._joints[j] for j in JOINTS]

    def _send(self, names: Any, positions: Any, due: float = 0.0) -> None:
        """`due`: the sim time at which the joints are to be there; 0: at once."""
        from sensor_msgs.msg import JointState

        m = JointState(name=list(names), position=[float(p) for p in positions])
        m.header.stamp.sec, m.header.stamp.nanosec = int(due), int(due % 1 * 1e9)
        self._command.publish(m)

    def play(self, path: list[tuple[float, list[float]]]) -> None:
        """Move the arm along the path in sim time, and wait until it is there. Each command is for AHEAD_S later: the arm
        then goes on evenly when some of them come late, and does not jerk at what the hand holds."""
        times, joints = np.array([t for t, _ in path]), np.array([q for _, q in path])
        t0 = self._nav.now()
        while (t := self._nav.now() - t0) < times[-1]:
            self._send(JOINTS, [np.interp(t + AHEAD_S, times, joints[:, k]) for k in range(len(JOINTS))], t0 + t + AHEAD_S)
            self.wait(0.01)
        self._send(JOINTS, joints[-1], t0 + times[-1] + AHEAD_S)
        for _ in range(20):
            self.wait(0.1)
            if np.abs(np.array(self.arm()) - joints[-1]).max() < 0.01:
                return
        raise StageError(f"the arm stopped {np.abs(np.array(self.arm()) - joints[-1]).max():.2f} rad from where it was sent")

    def fingers(self, position: float) -> float:
        """Move them; how far they are apart after that [m]."""
        self._send(["panda_finger_joint1", "panda_finger_joint2"], [position] * 2)
        self.wait(1.0)
        return self._joints["panda_finger_joint1"] + self._joints["panda_finger_joint2"]

    def creep(self, x: float, y: float, yaw: float) -> None:
        """The base straight to a pose nearby, sideways too, slowly. Nav2 stops some 0.2 m away from its goal."""
        from geometry_msgs.msg import Twist

        t0 = self._nav.now()
        try:
            while True:
                px, py, deg = self._nav.true_pose()
                a = math.radians(deg)
                if (v := toward((px, py, a), (x, y, yaw))) is None:
                    break
                if self._nav.now() - t0 > MOVE_S:
                    raise StageError(f"the base stayed {math.hypot(x - px, y - py):.2f} m, "
                                     f"{math.degrees(math.remainder(yaw - a, 2 * math.pi)):.0f} deg away from its place")
                m = Twist()
                m.linear.x = math.cos(a) * v[0] + math.sin(a) * v[1]
                m.linear.y = -math.sin(a) * v[0] + math.cos(a) * v[1]
                m.angular.z = v[2]
                self._cmd_vel.publish(m)
                self.wait(0.05)
        finally:
            self._cmd_vel.publish(Twist())
        self.wait(1.0)

    def put_box(self, at: np.ndarray, thing: Thing = CARTON) -> None:
        """The thing to this pose on the map, at rest."""
        self.put(thing.name, thing.file, at)

    def box(self, thing: Thing = CARTON) -> np.ndarray:
        return self.where(thing.name)


def toward(at: tuple[float, float, float], to: tuple[float, float, float]) -> tuple[float, float, float] | None:
    """The speed on the map [m/s, rad/s] with which the base creeps from one x, y, yaw to another. None: it is there."""
    ex, ey, ea = to[0] - at[0], to[1] - at[1], math.remainder(to[2] - at[2], 2 * math.pi)
    if math.hypot(ex, ey) < CLOSE_M and abs(ea) < math.radians(CLOSE_DEG):
        return None
    k = min(1.0, 0.15 / max(math.hypot(ex, ey), 1e-9))
    return k * ex, k * ey, max(-0.3, min(0.3, ea))


@contextlib.contextmanager
def move_group(log: Path) -> Iterator[Callable[[], None]]:
    """MoveIt's planner for as long as the block runs. Yields a check that raises EvalError once it has ended."""
    with log.open("w") as f:
        p = subprocess.Popen(["ros2", "launch", "agentic_sim_world_gen_ros", "arm_moveit.launch.py"], stdout=f, stderr=subprocess.STDOUT, start_new_session=True)

        def check() -> None:
            if p.poll() is not None:
                raise EvalError(f"move_group ended; log {log}")

        try:
            yield check
        finally:
            for s in (signal.SIGINT, signal.SIGKILL):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(p.pid, s)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(timeout=10)
                    break


def check_moveit() -> None:
    """EvalError if the packages of MoveIt are not there: they are no dependency of this one."""
    from ament_index_python.packages import PackageNotFoundError, get_package_prefix

    for name in MOVEIT:
        try:
            get_package_prefix(name)
        except PackageNotFoundError as e:
            raise EvalError(f"no package {name}: {MOVEIT_NEXT}") from e


def standing(spot: Spot, x: float, y: float, yaw: float, thing: Thing = CARTON) -> np.ndarray:
    """The pose of the thing when it stands there."""
    return pose((x, y, spot.z + thing.size[2] / 2), turned(yaw))


def around(meshes: dict[str, Mesh], base: np.ndarray) -> dict[str, Mesh]:
    """The meshes near the arm's base, in its frame."""
    inv, at, out = np.linalg.inv(base), base[:2, 3], {}
    for name, m in meshes.items():
        lo, hi = m.points[:, :2].min(axis=0), m.points[:, :2].max(axis=0)
        if np.hypot(*(np.clip(at, lo, hi) - at)) < NEAR:
            out[name] = Mesh(m.points @ inv[:3, :3].T + inv[:3, 3], m.triangles)
    return out


def deck(footprint: list[list[float]], mount: np.ndarray) -> tuple[np.ndarray, tuple[float, float, float]]:
    """The base of the robot as a box, from the arm's base."""
    f = np.array(footprint)
    lo, hi = f.min(axis=0), f.max(axis=0)
    top = float(mount[2, 3]) - DECK
    at = np.linalg.inv(mount) @ pose((*(lo + hi) / 2, top / 2))
    return at, (float(hi[0] - lo[0]), float(hi[1] - lo[1]), top)


def chain(steps: list[Callable[[list[float]], Any]], start: list[float]) -> list[Any] | None:
    """The plans of all steps, each from the end of the one before; None as soon as one has none."""
    out = []
    for step in steps:
        path = step(start)
        if path is None:
            return None
        out.append(path)
        start = path[-1][1]
    return out


class Task:
    """What a run does, for one robot in one scene."""

    def __init__(self, nav: Any, robot: Any, arm: Any, meshes: dict[str, Mesh], footprint: list[list[float]], spots: dict[str, Spot],
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep, thing: Thing = CARTON):
        self.thing = thing
        self.others: tuple[Thing, ...] = ()  # more that stands about
        self.nearer = 0.0  # [m] than STAND the base goes to put it down
        self.out = BEFORE  # [m] the hand goes straight back from what it has put down
        self._about: dict[str, tuple[np.ndarray, tuple[float, float, float]]] = {}  # where they are
        self.nav, self.robot, self.arm, self.meshes, self.footprint, self.spots = nav, robot, arm, meshes, footprint, spots
        self._clock, self._sleep = clock, sleep

    def _mount(self) -> np.ndarray:
        """The arm's base from that of the robot."""
        x, y, deg = self.nav.true_pose()
        return np.linalg.inv(pose((x, y, 0.0), turned(math.radians(deg)))) @ self.robot.arm_base()

    def scene(self, box: np.ndarray | None = None, held: np.ndarray | None = None, base: np.ndarray | None = None) -> np.ndarray:
        """Tell MoveIt what is around the arm; from the map to the arm's base. base: where that is, if not where it is now."""
        mount = self._mount()
        base = self.robot.arm_base() if base is None else base
        inv = np.linalg.inv(base)
        boxes = {"robot_base": deck(self.footprint, mount)}
        if box is not None:
            boxes["box"] = (inv @ box, self.thing.size)
        boxes.update({k: (inv @ at, size) for k, (at, size) in self._about.items()})
        deep, wide, tall = self.thing.size
        self.arm.set_scene(around(self.meshes, base), boxes,
                           None if held is None else (held @ pose((0.0, 0.0, CLEAR / 2)), (deep, wide, tall - CLEAR)))
        return inv

    def look(self) -> None:
        """Where the others are now: before the arm is planned, not for each plan."""
        self._about = {f"thing:{t.name}": (self.robot.box(t), tuple(v + 2 * ASIDE for v in t.size)) for t in self.others}

    def stow(self) -> None:
        self.look()
        self.scene()
        for _ in range(TRIES):
            if (p := self.arm.to_joints(self.robot.arm(), list(CARRY))) is not None:
                self.robot.play(p)
                return
        raise StageError(f"no plan to the carrying pose in {TRIES} tries")

    def before(self, spot: Spot) -> tuple[float, float, float]:
        """Where the base is in front of the spot."""
        return spot.x - STAND * math.cos(spot.yaw), spot.y - STAND * math.sin(spot.yaw), spot.yaw

    def drive(self, spot: Spot) -> None:
        self.stand(*self.before(spot))

    def stand(self, x: float, y: float, yaw: float) -> None:
        r = self.nav.go({"x": x, "y": y, "yaw_deg": math.degrees(yaw)}, DRIVE_S)
        if r["status"] != "succeeded":
            raise StageError(f"Nav2: {r['status']} {r['error_msg']}".strip())
        _wait_still(self.nav, self._clock, self._sleep)
        self.robot.creep(x, y, yaw)

    def carry(self) -> None:
        spot = self.spots["to"]
        self.drive(spot)
        if self.nearer:  # not by Nav2, which may stop 0.25 m from its goal
            x, y, yaw = self.before(spot)
            self.robot.creep(x + self.nearer * math.cos(yaw), y + self.nearer * math.sin(yaw), yaw)
        self.held()  # lost on the way: not a failure of `put`

    def _planned(self, what: str, steps: Callable[[bool], list[Any] | None], flips: tuple[bool, ...] = (False, True), thing: str = "",
                 tries: int = TRIES) -> list[Any]:
        for k in range(tries):
            if (p := steps(flips[k % len(flips)])) is not None:
                return p
        raise StageError(f"no plan to {what} {thing or self.thing.said} in {tries} tries")

    def grasp(self, box: np.ndarray, flip: bool, start: list[float], base: np.ndarray | None = None) -> list[Any] | None:
        """The paths of a whole take: before the box, at it, up, back out, home. base: of the arm, if not where it is now."""
        spot = self.spots["from"]
        yaw = self.thing.side(math.atan2(box[1, 0], box[0, 0]), spot.yaw)
        f = np.array([math.cos(yaw), math.sin(yaw), 0.0])
        grip = box[:3, 3] + turned(yaw) @ self.thing.grip
        up = np.array([0.0, 0.0, LIFT])
        hand = arm_scene.level_hand(yaw, flip)
        held = np.linalg.inv(pose(grip, hand)) @ box
        inv = self.scene(box=box, base=base)
        first = chain([lambda q: self.arm.to_pose(q, inv @ pose(grip - BEFORE * f, hand)),
                       lambda q: self.arm.straight(q, inv @ pose(grip, hand))], start)
        if first is None:
            return None
        self.scene(held=held, base=base)
        then = chain([lambda q: self.arm.straight(q, inv @ pose(grip + up, hand)),
                      lambda q: self.arm.straight(q, inv @ pose(grip + up - BACK * f, hand)),
                      lambda q: self.arm.to_joints(q, list(CARRY))], first[-1][-1][1])
        return then and [*first, *then]

    def take(self) -> np.ndarray:
        """The box from where it is. Returns it as the hand has it. All is planned before the arm moves."""
        self.look()
        box = self.robot.box(self.thing)
        if arm_scene.tilt_deg(box) > PLACED_DEG:
            raise StageError(f"{self.thing.said} has fallen over")
        paths = self._planned("take", lambda flip: self.grasp(box, flip, self.robot.arm()))
        self.robot.fingers(FINGERS_OPEN)
        for p in paths[:2]:
            self.robot.play(p)
        self.robot.fingers(0.0)
        for p in paths[2:]:
            self.robot.play(p)
        return self.held()

    def held(self) -> np.ndarray:
        """The box from the point between the finger tips. StageError if it is not there."""
        h = np.linalg.inv(self.robot.arm_base() @ self.arm.hand(self.robot.arm())) @ self.robot.box(self.thing)
        if (d := float(np.linalg.norm(h[:3, 3]))) > self.thing.size[2] / 2:
            raise StageError(f"{self.thing.said} is not in the hand but {d:.2f} m away")
        return h

    def put(self) -> None:
        """The box on the spot, let go, and the arm back."""
        self.look()
        held, spot = self.held(), self.spots["to"]
        f = np.array([math.cos(spot.yaw), math.sin(spot.yaw), 0.0])
        # it hangs a little askew: put it as it hangs, with its middle over the spot
        def target(flip: bool, back: float, up: float) -> np.ndarray:
            hand = arm_scene.level_hand(spot.yaw, flip)
            low = -float(np.abs((hand @ held[:3, :3])[2]) @ np.array(self.thing.size)) / 2
            middle = np.array([spot.x, spot.y, spot.z + GAP - low + up]) - back * f
            return pose(middle - hand @ held[:3, 3], hand)

        def steps(flip: bool) -> list[Any] | None:
            inv = self.scene(held=held)
            first = chain([lambda q: self.arm.to_pose(q, inv @ target(flip, 0.0, 2 * LIFT)),
                           lambda q: self.arm.straight(q, inv @ target(flip, 0.0, 0.0))], self.robot.arm())
            if first is None:
                return None
            self.scene(box=standing(spot, spot.x, spot.y, spot.yaw, self.thing))
            then = chain([lambda q: self.arm.straight(q, inv @ target(flip, self.out, 0.0)),
                          lambda q: self.arm.to_joints(q, list(CARRY))], first[-1][-1][1])
            return then and [*first, *then]

        # turned half around, the hand would put it on its head
        flips = tuple(f for f in (False, True) if (arm_scene.level_hand(spot.yaw, f) @ held[:3, :3])[2, 2] > 0)
        paths = self._planned("put", steps, flips, tries=PUT_TRIES)
        for p in paths[:2]:
            self.robot.play(p)
        self.robot.fingers(FINGERS_OPEN)
        for p in paths[2:]:
            self.robot.play(p)

    def result(self) -> dict[str, float]:
        """Where the box is, from where it was meant to be."""
        box, spot = self.robot.box(self.thing), self.spots["to"]
        return {"off_m": round(float(np.linalg.norm(box[:3, 3] - standing(spot, spot.x, spot.y, 0.0, self.thing)[:3, 3])), 4),
                "tilt_deg": round(arm_scene.tilt_deg(box), 1)}

    def place(self, box: np.ndarray) -> None:
        """The box to this pose. EvalError if it does not stay there."""
        self.robot.put_box(box, self.thing)
        self.stays(box)

    def stays(self, box: np.ndarray) -> None:
        """EvalError if the thing is not where it was put."""
        now = self.robot.box(self.thing)
        if (off := float(np.linalg.norm(now[:3, 3] - box[:3, 3]))) <= STAYS_M and (tilt := arm_scene.tilt_deg(now)) > PLACED_DEG:
            raise EvalError(f"{self.thing.said} does not stand where it is put: it leans by {tilt:.0f} deg")
        if off > STAYS_M:
            raise EvalError(f"{self.thing.said} does not stay where it is put: the furniture there has another shape for the physics than for the eye. "
                            "Assets without physics are solid boxes; run set_collider with mesh on them, then compose_scene")

    def run(self, box: np.ndarray) -> dict[str, Any]:
        """One run with the box put to this pose first."""
        self.place(box)
        return self.carry_from(box)

    def carry_from(self, box: np.ndarray) -> dict[str, Any]:
        """One run with the box where it is, at this pose."""
        row: dict[str, Any] = {"box": [round(float(v), 3) for v in box[:3, 3]], "status": "failed", "stage": None, "error": "", "times": {}}
        t0 = self.nav.now()
        for stage, do in zip(STAGES, (lambda: self.drive(self.spots["from"]), self.take, self.carry, self.put)):
            t = self.nav.now()
            try:
                do()
            except StageError as e:
                row.update(stage=stage, error=str(e))
                break
            finally:
                row["times"][stage] = round(self.nav.now() - t, 1)
        row["elapsed_s"] = round(self.nav.now() - t0, 1)
        return self.judge(row)

    def judge(self, row: dict[str, Any]) -> dict[str, Any]:
        """The row of a run that has ended, with where the box is and whether that is where it should be."""
        row.update(self.result())
        if row["stage"] is None:
            if row["off_m"] <= PLACED_M and row["tilt_deg"] <= PLACED_DEG:
                row["status"] = "carried"
            else:
                row.update(stage="put", error=f"{self.thing.said} ended {row['off_m']:.2f} m from its place, tilted by {row['tilt_deg']:.0f} deg")
        return row


def planning_scene(d: Path) -> tuple[Path, dict[str, Any]]:
    """The file of `agentic-sim-world-gen moveit-scene` that fits the scene in d, and what its .json says. EvalError if there is none."""
    files = sorted((d / "moveit").glob("*.scene"))
    if not files:
        raise EvalError(f"no planning scene in {d / 'moveit'}: run agentic-sim-world-gen moveit-scene {d}")
    now, wrong = outputs.scene_hash(d), ""
    for file in files:  # more than one after the folder was renamed
        try:
            made = json.loads(file.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            made = {}  # written by an older agentic_sim_world_gen
        if made.get("frame", "map") != "map":
            wrong = f"{file} is in the frame of an arm (--at): run agentic-sim-world-gen moveit-scene {d} without --at"
        elif made.get("made_from", now) != now:
            wrong = f"{file} is from an earlier version of the scene: run agentic-sim-world-gen moveit-scene {d}"
        else:
            return file, made
    raise EvalError(wrong)


def write_box(d: Path) -> None:
    """The file of the box, into the scene's assets/."""
    usd = d / BOX_FILE
    usd.parent.mkdir(exist_ok=True)
    usd.write_text(BOX_USDA.format(kg=BOX_KG, mu=BOX_FRICTION, x=BOX[0], y=BOX[1], z=BOX[2]), encoding="utf-8")


def surface(name: str, key: str, side: float, places: list[dict[str, Any]], meshes: dict[str, Mesh]) -> Spot:
    """The place for the box on `name`, seen from its dock place. EvalError says what is missing."""
    return surfaces(name, key, side, places, meshes, 1)[0]


def surfaces(name: str, key: str, side: float, places: list[dict[str, Any]], meshes: dict[str, Mesh], n: int,
             room: float = ROOM) -> list[Spot]:
    """n places next to each other on `name`, PITCH apart, with `room` free above."""
    docks = {p["id"].removeprefix("dock:"): p for p in places if p["id"].startswith("dock:")}
    if name not in docks or name not in meshes:
        both = ", ".join(sorted(docks.keys() & meshes.keys())) or "none"
        raise EvalError(f"no {name!r} with a dock place and a shape; there are: {both}")
    p = docks[name]
    s = arm_scene.row(arm_scene.spots(meshes[name], p["x"], p["y"], math.radians(p["yaw_deg"]), room, INSET[key], side,
                                      [m for k, m in meshes.items() if k != name], span=0.5 if n == 1 else 1.0), n, PITCH)
    if s and len(s) < n:
        raise EvalError(f"{name} has room for {len(s)} things that the arm can use from dock:{name}, not for {n}")
    if not s:
        raise EvalError(f"no surface on {name} that the arm can use from dock:{name}: "
                        f"{arm_scene.LEVEL[0]} to {arm_scene.LEVEL[1]} m high with {room:g} m free above, "
                        f"{arm_scene.HAND + side:.2f} m to each side and nothing before it" + (" (a smaller --spread needs less)" if side else ""))
    return s


def named(meshes: dict[str, Mesh]) -> dict[str, Mesh]:
    """One of a row is racks/racks_r0c0 in the planning scene and racks.r0c0 in the places."""
    return {re.sub(r"^(.+)/\1_(r\d+c\d+)$", r"\1.\2", k): m for k, m in meshes.items()}


def furniture(scene: str, start: str, goal: str, spread: float = 0.0) -> tuple[dict[str, Mesh], dict[str, Spot]]:
    """The planning scene of `agentic-sim-world-gen moveit-scene`, and where the box starts and ends. EvalError says what is missing."""
    ni = outputs.nav_inputs(scene)
    file = planning_scene(Path(ni["scene"]))[0]
    meshes = named(arm_scene.read(file))
    return meshes, {key: surface(name, key, side, ni["places"], meshes) for key, name, side in (("from", start, spread), ("to", goal, 0.0))}


def starts(spot: Spot, runs: int, spread: float, turn: float, seed: int | str, thing: Thing = CARTON) -> list[np.ndarray]:
    """Where the thing stands at the start of each run: up to `spread` [m] along the edge and `turn` [deg] off."""
    r = random.Random(seed)
    out = []
    for _ in range(runs):
        off, a = r.uniform(-spread, spread), math.radians(r.uniform(-turn, turn))
        out.append(standing(spot, spot.x - off * math.sin(spot.yaw), spot.y + off * math.cos(spot.yaw), spot.yaw + a, thing))
    return out


def evaluate(scene: str, isaac_python: str, start: str, goal: str, runs: int, spread: float = 0.05, turn: float = 10.0, seed: int = 0, *,
             clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """All runs in one bringup. carry.json is written after each."""
    pkg = outputs.ros2_package(scene)
    d = Path(pkg["scene"])
    robot = outputs._load(d / "ros" / "robot.json")
    if tuple((robot.get("arm") or {}).get("joints", ())) != JOINTS or not robot.get("footprint"):
        raise EvalError("the robot has no Franka arm on a base: run agentic-sim-world-gen add-robot --model ridgeback_franka and agentic-sim-world-gen ros2-pkg")
    check_moveit()
    meshes, spots = furniture(scene, start, goal, spread)
    bringup_eval.check_free()
    write_box(d)
    path = d / EVAL_DIR / FILE
    out: dict[str, Any] = {"scene": str(d), "from": start, "to": goal, "spots": {k: s._asdict() for k, s in spots.items()}, "seed": seed, "runs": []}
    bringup_eval.write_json(path, out)
    with (bringup_eval.bringup(pkg, scene, isaac_python, args={"simulation_interfaces": "true"}, clock=clock, sleep=sleep) as (nav, deadline),
          move_group(path.with_name("move_group.log")) as check_planner, ArmClient() as arm, Robot(nav, robot["topics"]) as body):
        task = Task(nav, body, arm, meshes, robot["footprint"], spots, clock, sleep)
        there = {"x": spots["from"].x - STAND * math.cos(spots["from"].yaw), "y": spots["from"].y - STAND * math.sin(spots["from"].yaw),
                 "yaw_deg": math.degrees(spots["from"].yaw)}
        while not (arm.ready() and body.ready()) or _transient(_wait_ready(nav, there, clock, sleep)[0]):
            bringup_eval.check_running()
            check_planner()
            if clock() >= deadline:
                raise EvalError(NOT_READY_NEXT if arm.ready() and body.ready() else
                                f"move_group, /joint_states or the simulation_interfaces services are missing; log {path.with_name('move_group.log')}")
            sleep(READY_POLL_S)
        if not _wait_localized(nav, sleep)[0]:
            raise EvalError(LOCALIZATION_NEXT)
        try:
            task.stow()
        except StageError as e:
            raise EvalError(f"the arm did not get to its carrying pose: {e}") from e
        def check() -> None:
            bringup_eval.check_running()
            check_planner()

        def recover() -> str | None:
            body.fingers(FINGERS_OPEN)
            if (why := _reset_start(nav, clock, sleep)) is not None:
                return f"the robot did not get back to its start ({why})"
            try:
                task.stow()
            except StageError as e:
                return f"the arm did not get back to its carrying pose: {e}"
            return None

        repeat(starts(spots["from"], runs, spread, turn, seed), task.run, check, lambda: check_alive(nav, there, clock, sleep), recover, out, path)
    return {**out, "carry_json": str(path)}


def table(runs: list[dict[str, Any]]) -> str:
    return bringup_eval.columns(
        ("run", "status", "failed in", "off [m]", "tilt [deg]", "time [s]", *STAGES),
        [(str(k), r["status"], r["stage"] or "-", f"{r['off_m']:.3f}", f"{r['tilt_deg']:.1f}", f"{r['elapsed_s']:.0f}",
          *(f"{r['times'][s]:.0f}" if s in r["times"] else "-" for s in STAGES)) for k, r in enumerate(runs, 1)])


def summary(runs: list[dict[str, Any]]) -> str:
    ok = [r for r in runs if r["status"] == "carried"]
    return f"carried {len(ok)}/{len(runs)}" + (f", median {statistics.median(r['elapsed_s'] for r in ok):.0f} s" if ok else "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="carry_eval", description="a robot with an arm carries a box from one piece of furniture to another")
    ap.add_argument("scene", help="folder of the scene (or its name under $AGENTIC_SIM_WORLD_GEN_OUT)")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--from", dest="start", required=True, metavar="ID", help="the object of the scene where the box is, e.g. a shelf")
    ap.add_argument("--to", dest="goal", required=True, metavar="ID", help="the object where it goes, e.g. a desk")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--spread", type=float, default=0.05, help="the box starts up to this far to the left or right [m]")
    ap.add_argument("--turn", type=float, default=10.0, help="and turned by up to this [deg]")
    ap.add_argument("--seed", type=int, default=0, help="which places and turns")
    a = ap.parse_args(argv)
    if a.runs < 1 or not 0 <= a.spread <= 0.2 or not 0 <= a.turn <= 45:
        ap.error("--runs takes numbers from 1 on, --spread 0 to 0.2, --turn 0 to 45")
    bringup_eval.stop_on_signals()
    try:
        r = evaluate(a.scene, a.isaac_python, a.start, a.goal, a.runs, a.spread, a.turn, a.seed)
    except (EvalError, OutputsError) as e:
        print(f"carry_eval: {e}", file=sys.stderr)
        return 1
    print(table(r["runs"]), summary(r["runs"]), sep="\n\n")
    if "next" in r:
        print(f"stopped after {len(r['runs'])} of {a.runs} runs: {r['next']}")
    print(r["carry_json"])
    return 1 if "next" in r else 0


if __name__ == "__main__":
    sys.exit(main())
