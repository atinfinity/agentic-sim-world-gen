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
from typing import Any, Self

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

EVAL_DIR, FILE = "nav2_eval", "carry.json"
BOX = (0.05, 0.05, 0.12)  # [m]
BOX_KG, BOX_FRICTION = 0.2, 0.5
BOX_FILE = "assets/carry_box.usda"
ENTITY = "carry_box"

STAGES = ("drive there", "take", "drive on", "put")
STAND = 0.9  # [m] from the middle of the base to the box: the arm's base is 0.3 m further on
ROOM = 0.25  # [m] free above a surface: the box and the hand
INSET = {"from": 0.08, "to": 0.15}  # [m] the box behind the front edge
HOLD = 0.07  # [m] above its bottom the hand holds the box
GAP = 0.003  # [m] above the surface it is let go
CLEAR = 0.005  # [m] the box in the hand is planned with that much less at its bottom: it stands on something at first
BEFORE, LIFT, BACK = 0.12, 0.04, 0.2  # [m] in front of the box, above the surface, and back out
CARRY = (2.7, -1.2, 0.0, -2.6, 0.0, 2.97, 0.785)  # the hand level above the base, within its footprint
DECK = 0.03  # [m] the top of the base below the arm's base
NEAR = 1.6  # [m] furniture this close to the base is in the planning scene
MOVEIT = ("moveit_msgs", "moveit_ros_move_group", "moveit_configs_utils", "moveit_resources_panda_moveit_config")
MOVEIT_NEXT = "sudo apt install ros-$ROS_DISTRO-moveit ros-$ROS_DISTRO-moveit-resources-panda-moveit-config"
TRIES = 12  # plans of a whole take or put before giving up: the way the elbow points is chosen at random
FINGERS_OPEN = 0.04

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


class StageError(Exception):
    """A run ends here, the next one can go on."""


class Robot:
    """The joints, the base and the box, by topics and services. nav: a Nav2Client, for the clock and the pose of the robot."""

    def __init__(self, nav: Any, topics: dict[str, str]):
        self._nav, self._topics = nav, topics
        self._joints: dict[str, float] = {}
        self._mount: np.ndarray | None = None
        self.entity = ""

    def __enter__(self) -> Self:
        import threading

        import rclpy
        from geometry_msgs.msg import Twist
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
        from sensor_msgs.msg import JointState
        from simulation_interfaces.srv import GetEntityState, SetEntityState, SpawnEntity
        from tf2_msgs.msg import TFMessage

        self._ctx = Context()
        rclpy.init(context=self._ctx)
        self._node = n = rclpy.create_node("agentic_sim_world_gen_ros_carry", context=self._ctx, enable_rosout=False, start_parameter_services=False)
        n.create_subscription(JointState, self._topics.get("joint_states", "/joint_states"), self._on_joints, qos_profile_sensor_data)
        n.create_subscription(TFMessage, "/tf_static", self._on_static, QoSProfile(depth=10, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self._command = n.create_publisher(JointState, self._topics.get("joint_command", "/joint_command"), 10)
        self._cmd_vel = n.create_publisher(Twist, self._topics.get("cmd_vel", "/cmd_vel"), 1)
        self._services = {t: n.create_client(t, name) for t, name in
                          ((SpawnEntity, "spawn_entity"), (GetEntityState, "get_entity_state"), (SetEntityState, "set_entity_state"))}
        self._executor = SingleThreadedExecutor(context=self._ctx)
        self._executor.add_node(n)
        self._thread = threading.Thread(target=self._executor.spin, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        import rclpy

        self._executor.shutdown()
        self._thread.join(timeout=5.0)
        self._node.destroy_node()
        rclpy.shutdown(context=self._ctx)

    def _on_joints(self, m: Any) -> None:
        self._joints = dict(zip(m.name, m.position))

    def _on_static(self, m: Any) -> None:
        for t in m.transforms:
            if t.child_frame_id == "panda_link0":
                p, q = t.transform.translation, t.transform.rotation
                self._mount = pose((p.x, p.y, p.z), arm_scene.from_quaternion(q.x, q.y, q.z, q.w))

    def ready(self) -> bool:
        return self._mount is not None and bool(self._joints) and all(c.service_is_ready() for c in self._services.values())

    def arm_base(self) -> np.ndarray:
        """Where the arm's base is on the map."""
        x, y, deg = self._nav.true_pose()
        return pose((x, y, 0.0), turned(math.radians(deg))) @ self._mount

    def arm(self) -> list[float]:
        return [self._joints[j] for j in JOINTS]

    def wait(self, seconds: float) -> None:
        """Of sim time."""
        t0, w0 = self._nav.now(), time.monotonic()
        while self._nav.now() - t0 < seconds:
            if time.monotonic() - w0 > 60 + 20 * seconds:
                raise EvalError("/clock stands still")
            time.sleep(0.005)

    def _send(self, names: Any, positions: Any) -> None:
        from sensor_msgs.msg import JointState

        self._command.publish(JointState(name=list(names), position=[float(p) for p in positions]))

    def play(self, path: list[tuple[float, list[float]]]) -> None:
        """Move the arm along the path in sim time, and wait until it is there."""
        times, joints = np.array([t for t, _ in path]), np.array([q for _, q in path])
        t0 = self._nav.now()
        while (t := self._nav.now() - t0) < times[-1]:
            self._send(JOINTS, [np.interp(t, times, joints[:, k]) for k in range(len(JOINTS))])
            self.wait(0.01)
        self._send(JOINTS, joints[-1])
        for _ in range(20):
            self.wait(0.1)
            if np.abs(np.array(self.arm()) - joints[-1]).max() < 0.01:
                return
        raise StageError(f"the arm stopped {np.abs(np.array(self.arm()) - joints[-1]).max():.2f} rad from where it was sent")

    def fingers(self, position: float) -> float:
        """Move them; where they are after that."""
        self._send(["panda_finger_joint1", "panda_finger_joint2"], [position] * 2)
        self.wait(1.0)
        return min(self._joints["panda_finger_joint1"], self._joints["panda_finger_joint2"])

    def creep(self, x: float, y: float, yaw: float) -> None:
        """The base straight to a pose nearby, sideways too, slowly. Nav2 stops some 0.2 m away from its goal."""
        from geometry_msgs.msg import Twist

        t0 = self._nav.now()
        try:
            while True:
                px, py, deg = self._nav.true_pose()
                a = math.radians(deg)
                ex, ey, ea = x - px, y - py, math.remainder(yaw - a, 2 * math.pi)
                if math.hypot(ex, ey) < CLOSE_M and abs(ea) < math.radians(CLOSE_DEG):
                    break
                if self._nav.now() - t0 > MOVE_S:
                    raise StageError(f"the base stayed {math.hypot(ex, ey):.2f} m, {math.degrees(ea):.0f} deg away from its place")
                k = min(1.0, 0.15 / max(math.hypot(ex, ey), 1e-9))
                m = Twist()
                m.linear.x = k * (math.cos(a) * ex + math.sin(a) * ey)
                m.linear.y = k * (-math.sin(a) * ex + math.cos(a) * ey)
                m.angular.z = max(-0.3, min(0.3, ea))
                self._cmd_vel.publish(m)
                self.wait(0.05)
        finally:
            self._cmd_vel.publish(Twist())
        self.wait(1.0)

    def _ask(self, kind: str, **fields: Any) -> Any:
        client = next(c for t, c in self._services.items() if t.__name__ == kind)
        future = client.call_async(client.srv_type.Request(**fields))
        end = time.monotonic() + 60
        while not future.done():
            if time.monotonic() > end:
                raise EvalError(f"no answer from {client.srv_name}")
            time.sleep(0.005)
        r = future.result()
        if r.result.result != r.result.RESULT_OK:
            raise EvalError(f"{client.srv_name}: {r.result.error_message}")
        return r

    def put_box(self, at: np.ndarray) -> None:
        """The box to this pose on the map, at rest."""
        from geometry_msgs.msg import Point, Pose, PoseStamped, Quaternion
        from simulation_interfaces.msg import EntityState

        x, y, z, w = arm_scene.to_quaternion(at[:3, :3])
        p = Pose(position=Point(**dict(zip("xyz", map(float, at[:3, 3])))), orientation=Quaternion(x=x, y=y, z=z, w=w))
        if self.entity:
            self._ask("SetEntityState", entity=self.entity, state=EntityState(pose=p))
        else:
            self.entity = self._ask("SpawnEntity", name=ENTITY, uri=BOX_FILE, initial_pose=PoseStamped(pose=p)).entity_name
        self.wait(1.0)

    def box(self) -> np.ndarray:
        p = self._ask("GetEntityState", entity=self.entity).state.pose
        return pose((p.position.x, p.position.y, p.position.z), arm_scene.from_quaternion(p.orientation.x, p.orientation.y, p.orientation.z, p.orientation.w))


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


def standing(spot: Spot, x: float, y: float, yaw: float) -> np.ndarray:
    """The pose of the box when it stands there."""
    return pose((x, y, spot.z + BOX[2] / 2), turned(yaw))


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
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.nav, self.robot, self.arm, self.meshes, self.footprint, self.spots = nav, robot, arm, meshes, footprint, spots
        self._clock, self._sleep = clock, sleep

    def scene(self, box: np.ndarray | None = None, held: np.ndarray | None = None) -> np.ndarray:
        """Tell MoveIt what is around the arm now; from the map to the arm's base."""
        base = self.robot.arm_base()
        inv = np.linalg.inv(base)
        x, y, deg = self.nav.true_pose()
        mount = np.linalg.inv(pose((x, y, 0.0), turned(math.radians(deg)))) @ base
        boxes = {"robot_base": deck(self.footprint, mount)}
        if box is not None:
            boxes["box"] = (inv @ box, BOX)
        self.arm.set_scene(around(self.meshes, base), boxes,
                           None if held is None else (held @ pose((0.0, 0.0, CLEAR / 2)), (BOX[0], BOX[1], BOX[2] - CLEAR)))
        return inv

    def stow(self) -> None:
        self.scene()
        for _ in range(TRIES):
            if (p := self.arm.to_joints(self.robot.arm(), list(CARRY))) is not None:
                self.robot.play(p)
                return
        raise StageError(f"no plan to the carrying pose in {TRIES} tries")

    def drive(self, spot: Spot) -> None:
        """In front of the spot."""
        x, y = spot.x - STAND * math.cos(spot.yaw), spot.y - STAND * math.sin(spot.yaw)
        r = self.nav.go({"x": x, "y": y, "yaw_deg": math.degrees(spot.yaw)}, DRIVE_S)
        if r["status"] != "succeeded":
            raise StageError(f"Nav2: {r['status']} {r['error_msg']}".strip())
        _wait_still(self.nav, self._clock, self._sleep)
        self.robot.creep(x, y, spot.yaw)

    def carry(self) -> None:
        self.drive(self.spots["to"])
        self.held()  # lost on the way: not a failure of `put`

    def _planned(self, what: str, steps: Callable[[bool], list[Any] | None], flips: tuple[bool, ...] = (False, True)) -> list[Any]:
        for k in range(TRIES):
            if (p := steps(flips[k % len(flips)])) is not None:
                return p
        raise StageError(f"no plan to {what} the box in {TRIES} tries")

    def take(self) -> np.ndarray:
        """The box from where it is. Returns it as the hand has it. All is planned before the arm moves."""
        box, spot = self.robot.box(), self.spots["from"]
        yaw = _nearest_quarter(math.atan2(box[1, 0], box[0, 0]), spot.yaw)
        f = np.array([math.cos(yaw), math.sin(yaw), 0.0])
        grip = box[:3, 3] + [0.0, 0.0, HOLD - BOX[2] / 2]
        up = np.array([0.0, 0.0, LIFT])

        def steps(flip: bool) -> list[Any] | None:
            hand = arm_scene.level_hand(yaw, flip)
            held = np.linalg.inv(pose(grip, hand)) @ box
            inv = self.scene(box=box)
            first = chain([lambda q: self.arm.to_pose(q, inv @ pose(grip - BEFORE * f, hand)),
                           lambda q: self.arm.straight(q, inv @ pose(grip, hand))], self.robot.arm())
            if first is None:
                return None
            self.scene(held=held)
            then = chain([lambda q: self.arm.straight(q, inv @ pose(grip + up, hand)),
                          lambda q: self.arm.straight(q, inv @ pose(grip + up - BACK * f, hand)),
                          lambda q: self.arm.to_joints(q, list(CARRY))], first[-1][-1][1])
            return then and [*first, *then]

        paths = self._planned("take", steps)
        self.robot.fingers(FINGERS_OPEN)
        for p in paths[:2]:
            self.robot.play(p)
        self.robot.fingers(0.0)
        for p in paths[2:]:
            self.robot.play(p)
        return self.held()

    def held(self) -> np.ndarray:
        """The box from the point between the finger tips. StageError if it is not there."""
        h = np.linalg.inv(self.robot.arm_base() @ self.arm.hand(self.robot.arm())) @ self.robot.box()
        if (d := float(np.linalg.norm(h[:3, 3]))) > BOX[2] / 2:
            raise StageError(f"the box is not in the hand but {d:.2f} m away")
        return h

    def put(self) -> None:
        """The box on the spot, let go, and the arm back."""
        held, spot = self.held(), self.spots["to"]
        f = np.array([math.cos(spot.yaw), math.sin(spot.yaw), 0.0])
        # it hangs a little askew: put it as it hangs, with its middle over the spot
        def target(flip: bool, back: float, up: float) -> np.ndarray:
            hand = arm_scene.level_hand(spot.yaw, flip)
            low = -float(np.abs((hand @ held[:3, :3])[2]) @ np.array(BOX)) / 2
            middle = np.array([spot.x, spot.y, spot.z + GAP - low + up]) - back * f
            return pose(middle - hand @ held[:3, 3], hand)

        def steps(flip: bool) -> list[Any] | None:
            inv = self.scene(held=held)
            first = chain([lambda q: self.arm.to_pose(q, inv @ target(flip, 0.0, 2 * LIFT)),
                           lambda q: self.arm.straight(q, inv @ target(flip, 0.0, 0.0))], self.robot.arm())
            if first is None:
                return None
            self.scene(box=standing(spot, spot.x, spot.y, spot.yaw))
            then = chain([lambda q: self.arm.straight(q, inv @ target(flip, BEFORE, 0.0)),
                          lambda q: self.arm.to_joints(q, list(CARRY))], first[-1][-1][1])
            return then and [*first, *then]

        # turned half around, the hand would put it on its head
        flips = tuple(f for f in (False, True) if (arm_scene.level_hand(spot.yaw, f) @ held[:3, :3])[2, 2] > 0)
        paths = self._planned("put", steps, flips)
        for p in paths[:2]:
            self.robot.play(p)
        self.robot.fingers(FINGERS_OPEN)
        for p in paths[2:]:
            self.robot.play(p)

    def result(self) -> dict[str, float]:
        """Where the box is, from where it was meant to be."""
        box, spot = self.robot.box(), self.spots["to"]
        return {"off_m": round(float(np.linalg.norm(box[:3, 3] - standing(spot, spot.x, spot.y, 0.0)[:3, 3])), 4),
                "tilt_deg": round(arm_scene.tilt_deg(box), 1)}

    def run(self, box: np.ndarray) -> dict[str, Any]:
        """One run with the box put to this pose first."""
        self.robot.put_box(box)
        if np.linalg.norm(self.robot.box()[:3, 3] - box[:3, 3]) > STAYS_M:
            raise EvalError("the box does not stay where it is put: the furniture there has another shape for the physics than for the eye. "
                            "Assets without physics are solid boxes; run set_collider with mesh on them, then compose_scene")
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
        row.update(self.result())
        if row["stage"] is None:
            if row["off_m"] <= PLACED_M and row["tilt_deg"] <= PLACED_DEG:
                row["status"] = "carried"
            else:
                row.update(stage="put", error=f"the box ended {row['off_m']:.2f} m from its place, tilted by {row['tilt_deg']:.0f} deg")
        return row


def _nearest_quarter(yaw: float, to: float) -> float:
    """The side of a square box that looks most towards `to`."""
    return to + math.remainder(yaw - to, math.pi / 2)


def furniture(scene: str, start: str, goal: str, spread: float = 0.0) -> tuple[dict[str, Mesh], dict[str, Spot]]:
    """The planning scene of `agentic-sim-world-gen moveit-scene`, and where the box starts and ends. EvalError says what is missing."""
    ni = outputs.nav_inputs(scene)
    d = Path(ni["scene"])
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
            break
    else:
        raise EvalError(wrong)
    # one of a row is racks/racks_r0c0 here and racks.r0c0 in the places
    meshes = {re.sub(r"^(.+)/\1_(r\d+c\d+)$", r"\1.\2", k): m for k, m in arm_scene.read(file).items()}
    docks = {p["id"].removeprefix("dock:"): p for p in ni["places"] if p["id"].startswith("dock:")}
    spots = {}
    for key, name, side in (("from", start, spread), ("to", goal, 0.0)):
        if name not in docks or name not in meshes:
            both = ", ".join(sorted(docks.keys() & meshes.keys())) or "none"
            raise EvalError(f"no {name!r} with a dock place and a shape; there are: {both}")
        p = docks[name]
        s = arm_scene.spot(meshes[name], p["x"], p["y"], math.radians(p["yaw_deg"]), ROOM, INSET[key], side,
                           [m for k, m in meshes.items() if k != name])
        if s is None:
            raise EvalError(f"no surface on {name} that the arm can use from dock:{name}: "
                            f"{arm_scene.LEVEL[0]} to {arm_scene.LEVEL[1]} m high with {ROOM} m free above, "
                            f"{arm_scene.HAND + side:.2f} m to each side and nothing before it" + (" (a smaller --spread needs less)" if side else ""))
        spots[key] = s
    return meshes, spots


def starts(spot: Spot, runs: int, spread: float, turn: float, seed: int) -> list[np.ndarray]:
    """Where the box stands at the start of each run: up to `spread` [m] along the edge and `turn` [deg] off."""
    r = random.Random(seed)
    out = []
    for _ in range(runs):
        off, a = r.uniform(-spread, spread), math.radians(r.uniform(-turn, turn))
        out.append(standing(spot, spot.x - off * math.sin(spot.yaw), spot.y + off * math.cos(spot.yaw), spot.yaw + a))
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
    usd = d / BOX_FILE
    usd.parent.mkdir(exist_ok=True)
    usd.write_text(BOX_USDA.format(kg=BOX_KG, mu=BOX_FRICTION, x=BOX[0], y=BOX[1], z=BOX[2]), encoding="utf-8")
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
        for k, box in enumerate(starts(spots["from"], runs, spread, turn, seed), 1):
            row = task.run(box)
            bringup_eval.check_running()
            check_planner()
            if row["status"] != "carried":
                check_alive(nav, there, clock, sleep)  # a run that ends with Nav2 is not the robot's failure
            out["runs"].append(row)
            bringup_eval.write_json(path, out)
            print(f"run {k}/{runs}: {row['status']}" + (f" ({row['stage']}: {row['error']})" if row["error"] else ""), file=sys.stderr, flush=True)
            if row["status"] != "carried" and k < runs:
                body.fingers(FINGERS_OPEN)
                if (why := _reset_start(nav, clock, sleep)) is not None:
                    out["next"] = f"the robot did not get back to its start ({why})"
                    bringup_eval.write_json(path, out)
                    break
                try:
                    task.stow()
                except StageError as e:
                    out["next"] = f"the arm did not get back to its carrying pose: {e}"
                    bringup_eval.write_json(path, out)
                    break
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
