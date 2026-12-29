"""Plans of a move_group for the Franka arm. It only plans: the caller plays the joint positions.

Everything is in the frame of the arm's base, panda_link0. A target is the pose of the point between the finger tips."""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Self

import numpy as np

from . import arm_scene
from .nav2_eval import EvalError

GROUP, BASE, TIP = "panda_arm", "panda_link0", "panda_link8"
JOINTS = tuple(f"panda_joint{k}" for k in range(1, 8))
FINGERS = ("panda_hand", "panda_leftfinger", "panda_rightfinger")
ROOT = "world"  # of the model, at BASE. Services that take a frame look any other one up in /tf, where this arm is not
HELD = "held"
# the point between the finger tips, from panda_link8: the hand is turned by -45 degrees on it, and 0.1034 m long
TCP = arm_scene.pose((0.0, 0.0, 0.1034), arm_scene.turned(-math.pi / 4))

Path = list[tuple[float, list[float]]]  # (seconds from the start, joint positions)


class ArmClient:
    def __init__(self, speed: float = 0.3, timeout_s: float = 60.0):
        self.speed, self.timeout_s = speed, timeout_s

    def __enter__(self) -> Self:
        import rclpy
        from moveit_msgs.srv import ApplyPlanningScene, GetCartesianPath, GetMotionPlan, GetPositionFK, GetStateValidity
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor

        self._ctx = Context()
        rclpy.init(context=self._ctx)
        self._node = rclpy.create_node("agentic_sim_world_gen_ros_arm", context=self._ctx, enable_rosout=False, start_parameter_services=False)
        self._scene = self._node.create_client(ApplyPlanningScene, "apply_planning_scene")
        self._plan = self._node.create_client(GetMotionPlan, "plan_kinematic_path")
        self._line = self._node.create_client(GetCartesianPath, "compute_cartesian_path")
        self._fk = self._node.create_client(GetPositionFK, "compute_fk")
        self._valid = self._node.create_client(GetStateValidity, "check_state_validity")
        self._executor = SingleThreadedExecutor(context=self._ctx)
        self._executor.add_node(self._node)
        self._thread = threading.Thread(target=self._executor.spin, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        import rclpy

        self._executor.shutdown()
        self._thread.join(timeout=5.0)
        self._node.destroy_node()
        rclpy.shutdown(context=self._ctx)

    def ready(self) -> bool:
        return all(c.service_is_ready() for c in (self._scene, self._plan, self._line, self._fk, self._valid))

    def _call(self, client: Any, request: Any) -> Any:
        future = client.call_async(request)
        end = time.monotonic() + self.timeout_s
        while not future.done():
            if time.monotonic() > end:
                raise EvalError(f"move_group did not answer {client.srv_name} in {self.timeout_s:.0f} s")
            time.sleep(0.01)
        return future.result()

    def set_scene(self, meshes: dict[str, arm_scene.Mesh], boxes: dict[str, tuple[np.ndarray, tuple[float, float, float]]],
                  held: tuple[np.ndarray, tuple[float, float, float]] | None = None) -> None:
        """What the arm must not hit, in place of what was there. A box is its middle and its size. held: the box in the hand, from
        the point between the finger tips."""
        from geometry_msgs.msg import Point
        from moveit_msgs.msg import AttachedCollisionObject, CollisionObject, PlanningScene
        from moveit_msgs.srv import ApplyPlanningScene
        from shape_msgs.msg import Mesh, MeshTriangle, SolidPrimitive

        def box(name: str, at: np.ndarray, size: tuple[float, float, float], frame: str) -> Any:
            o = CollisionObject(id=name, operation=CollisionObject.ADD)
            o.header.frame_id = frame
            o.pose.orientation.w = 1.0
            o.primitives = [SolidPrimitive(type=SolidPrimitive.BOX, dimensions=[float(v) for v in size])]
            o.primitive_poses = [_pose(at)]
            return o

        clear = PlanningScene(is_diff=True)
        clear.robot_state.is_diff = True
        gone = AttachedCollisionObject(link_name=TIP)
        gone.object.operation = CollisionObject.REMOVE  # no id: all
        clear.robot_state.attached_collision_objects = [gone]
        self._apply(ApplyPlanningScene.Request(scene=clear))
        s = PlanningScene(is_diff=True)
        s.robot_state.is_diff = True
        s.world.collision_objects = [CollisionObject(operation=CollisionObject.REMOVE)]
        for name, m in meshes.items():
            o = CollisionObject(id=name, operation=CollisionObject.ADD)
            o.header.frame_id = BASE
            o.pose.orientation.w = 1.0
            o.meshes = [Mesh(triangles=[MeshTriangle(vertex_indices=[int(v) for v in t]) for t in m.triangles],
                             vertices=[Point(x=float(x), y=float(y), z=float(z)) for x, y, z in m.points])]
            o.mesh_poses = [_pose(np.eye(4))]
            s.world.collision_objects.append(o)
        s.world.collision_objects += [box(k, at, size, BASE) for k, (at, size) in boxes.items()]
        if held is not None:
            a = AttachedCollisionObject(link_name=TIP, touch_links=[TIP, *FINGERS])
            a.object = box(HELD, TCP @ held[0], held[1], TIP)
            s.robot_state.attached_collision_objects = [a]
        self._apply(ApplyPlanningScene.Request(scene=s))

    def _apply(self, request: Any) -> None:
        if not self._call(self._scene, request).success:
            raise EvalError("move_group did not take the planning scene")

    def to_joints(self, start: list[float], goal: list[float]) -> Path | None:
        """A path to the joint positions, None if there is none."""
        from moveit_msgs.msg import Constraints, JointConstraint

        return self._to(start, Constraints(joint_constraints=[
            JointConstraint(joint_name=n, position=float(v), tolerance_above=1e-3, tolerance_below=1e-3, weight=1.0) for n, v in zip(JOINTS, goal)]))

    def to_pose(self, start: list[float], target: np.ndarray) -> Path | None:
        """A path to the pose of the point between the finger tips, None if there is none."""
        from moveit_msgs.msg import BoundingVolume, Constraints, OrientationConstraint, PositionConstraint
        from shape_msgs.msg import SolidPrimitive

        tip = _pose(target @ np.linalg.inv(TCP))
        p = PositionConstraint(link_name=TIP, weight=1.0, constraint_region=BoundingVolume(
            primitives=[SolidPrimitive(type=SolidPrimitive.SPHERE, dimensions=[1e-3])], primitive_poses=[tip]))
        o = OrientationConstraint(link_name=TIP, orientation=tip.orientation, weight=1.0, absolute_x_axis_tolerance=5e-3,
                                  absolute_y_axis_tolerance=5e-3, absolute_z_axis_tolerance=5e-3)
        p.header.frame_id = o.header.frame_id = BASE
        return self._to(start, Constraints(position_constraints=[p], orientation_constraints=[o]))

    def hand(self, q: list[float]) -> np.ndarray:
        """The pose of the point between the finger tips with the joints at q."""
        from moveit_msgs.srv import GetPositionFK

        r = GetPositionFK.Request(fk_link_names=[TIP], robot_state=_state(q))
        r.header.frame_id = ROOT
        a = self._call(self._fk, r)
        if a.error_code.val != a.error_code.SUCCESS:
            raise EvalError(f"compute_fk: error {a.error_code.val}")
        p, o = a.pose_stamped[0].pose.position, a.pose_stamped[0].pose.orientation
        return arm_scene.pose((p.x, p.y, p.z), arm_scene.from_quaternion(o.x, o.y, o.z, o.w)) @ TCP

    def free(self, q: list[float]) -> bool:
        """Does the arm touch nothing with the joints at q?"""
        from moveit_msgs.srv import GetStateValidity

        return bool(self._call(self._valid, GetStateValidity.Request(group_name=GROUP, robot_state=_state(q))).valid)

    def _to(self, start: list[float], goal: Any) -> Path | None:
        from moveit_msgs.srv import GetMotionPlan

        r = GetMotionPlan.Request()
        q = r.motion_plan_request
        q.group_name, q.goal_constraints, q.start_state = GROUP, [goal], _state(start)
        q.num_planning_attempts, q.allowed_planning_time = 4, 5.0
        q.max_velocity_scaling_factor = q.max_acceleration_scaling_factor = self.speed
        a = self._call(self._plan, r).motion_plan_response
        return _path(a.trajectory) if a.error_code.val == a.error_code.SUCCESS else None

    def straight(self, start: list[float], *targets: np.ndarray) -> Path | None:
        """A path on which the hand moves straight to the pose, or from one to the next. None if the arm cannot go all the way."""
        from moveit_msgs.srv import GetCartesianPath

        r = GetCartesianPath.Request(group_name=GROUP, link_name=TIP, max_step=0.01, avoid_collisions=True, start_state=_state(start),
                                     waypoints=[_pose(t @ np.linalg.inv(TCP)) for t in targets], revolute_jump_threshold=0.5,
                                     max_velocity_scaling_factor=self.speed / 2, max_acceleration_scaling_factor=self.speed / 2)
        r.header.frame_id = ROOT
        a = self._call(self._line, r)
        return _path(a.solution) if a.fraction > 0.999 else None


def _pose(m: np.ndarray) -> Any:
    from geometry_msgs.msg import Pose

    p = Pose()
    p.position.x, p.position.y, p.position.z = (float(v) for v in m[:3, 3])
    p.orientation.x, p.orientation.y, p.orientation.z, p.orientation.w = arm_scene.to_quaternion(m[:3, :3])
    return p


def _state(q: list[float]) -> Any:
    from moveit_msgs.msg import RobotState

    s = RobotState(is_diff=True)  # keeps what is in the hand
    s.joint_state.name = [*JOINTS, "panda_finger_joint1", "panda_finger_joint2"]
    s.joint_state.position = [*(float(v) for v in q), 0.04, 0.04]
    return s


def _path(trajectory: Any) -> Path:
    t = trajectory.joint_trajectory
    order = [t.joint_names.index(n) for n in JOINTS]
    return [(p.time_from_start.sec + p.time_from_start.nanosec * 1e-9, [p.positions[k] for k in order]) for p in t.points]
