"""Thin rclpy client for Nav2 (ComputePathToPose / NavigateToPose) plus the poses used to judge a run.

Uses a private rclpy Context and a node spun in a background thread, so it does not touch any global
rclpy state of the server process. Calls are blocking. A goal is a dict {x, y, yaw_deg} in the map frame.

Ground truth pose = the robot's start pose (ros/robot.json) composed with /odom, assuming the simulator's
odom is the true pose relative to the start. /amcl_pose is what Nav2 believes; the two may differ.
"""

from __future__ import annotations

import itertools
import math
import threading
import time
from collections.abc import Callable
from typing import Any, Self

from . import outputs
from .outputs import OutputsError

_STATUS = {4: "succeeded", 5: "canceled", 6: "aborted"}  # action_msgs/GoalStatus


def _yaw_of(q: Any) -> float:
    return math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))


def _pose_msg(goal: dict[str, float], stamp: Any) -> Any:
    from geometry_msgs.msg import PoseStamped

    m = PoseStamped()
    m.header.frame_id = "map"
    m.header.stamp = stamp
    yaw = math.radians(float(goal.get("yaw_deg") or 0.0))
    m.pose.position.x = float(goal["x"])
    m.pose.position.y = float(goal["y"])
    m.pose.orientation.z = math.sin(yaw / 2.0)
    m.pose.orientation.w = math.cos(yaw / 2.0)
    return m


class Nav2Client:
    def __init__(self, scene: str, root: str | None = None, server_timeout_s: float = 10.0):
        d = outputs.resolve_scene(scene, root)
        row = outputs._robot_row(d)
        if not row["ok"]:
            raise OutputsError(f"robot.json is not usable: {row['problem']} ({row['hint'] or 'run agentic-sim-world-gen add-robot'})")
        pose = row.get("pose") or {}
        self._x0 = float(pose.get("x", 0.0))
        self._y0 = float(pose.get("y", 0.0))
        self._yaw0 = math.radians(float(pose.get("yaw_deg", 0.0)))
        topics = row.get("topics") or {}
        self._odom_topic = topics.get("odom", "/odom")
        self._clock_topic = topics.get("clock", "/clock")
        self._server_timeout_s = server_timeout_s
        self._lock = threading.Lock()
        self._odom: tuple[float, float, float] | None = None
        self._amcl: tuple[float, float] | None = None
        self._clock: float | None = None
        self._goal_handle: Any = None
        self._ctx: Any = None
        self._node: Any = None
        self._executor: Any = None
        self._thread: threading.Thread | None = None

    # -- lifecycle -------------------------------------------------------------------------------------------
    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def open(self) -> None:
        try:
            import rclpy
            from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
            from nav2_msgs.action import ComputePathToPose, NavigateToPose
            from nav_msgs.msg import Odometry
            from rclpy.action import ActionClient
            from rclpy.context import Context
            from rclpy.executors import SingleThreadedExecutor
            from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data
            from rosgraph_msgs.msg import Clock
        except ImportError as e:
            raise OutputsError(f"rclpy/nav2_msgs is not available ({e}): source /opt/ros/<distro>/setup.bash before starting the server") from None

        self._ctx = Context()
        rclpy.init(context=self._ctx)
        self._node = rclpy.create_node("agentic_sim_world_gen_ros_nav2", context=self._ctx, enable_rosout=False, start_parameter_services=False)
        # amcl_pose is published transient-local, reliable
        amcl_qos = QoSProfile(depth=1, reliability=QoSReliabilityPolicy.RELIABLE, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
        self._node.create_subscription(Odometry, self._odom_topic, self._on_odom, qos_profile_sensor_data)
        self._node.create_subscription(PoseWithCovarianceStamped, "/amcl_pose", self._on_amcl, amcl_qos)
        self._node.create_subscription(Clock, self._clock_topic, self._on_clock, qos_profile_sensor_data)
        self._plan_client = ActionClient(self._node, ComputePathToPose, "compute_path_to_pose")
        self._nav_client = ActionClient(self._node, NavigateToPose, "navigate_to_pose")
        # the goal being tried, for rviz (not /goal_pose: bt_navigator would start its own navigation)
        self._goal_pub = self._node.create_publisher(PoseStamped, "/nav2_eval/goal", 1)
        self._executor = SingleThreadedExecutor(context=self._ctx)
        self._executor.add_node(self._node)
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()

    def close(self) -> None:
        if self._ctx is None:
            return
        import rclpy

        try:
            self.cancel()
        except Exception:
            pass
        self._executor.shutdown()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._plan_client.destroy()
        self._nav_client.destroy()
        self._node.destroy_node()
        rclpy.shutdown(context=self._ctx)
        self._ctx = self._node = self._executor = self._thread = None

    def _spin(self) -> None:
        try:
            self._executor.spin()
        except Exception:
            pass  # the context was shut down

    # -- subscriptions ---------------------------------------------------------------------------------------
    def _on_odom(self, msg: Any) -> None:
        p = msg.pose.pose
        with self._lock:
            self._odom = (p.position.x, p.position.y, _yaw_of(p.orientation))

    def _on_amcl(self, msg: Any) -> None:
        p = msg.pose.pose
        with self._lock:
            self._amcl = (p.position.x, p.position.y)

    def _on_clock(self, msg: Any) -> None:
        with self._lock:
            self._clock = msg.clock.sec + msg.clock.nanosec * 1e-9

    # -- poses and time --------------------------------------------------------------------------------------
    def true_pose(self) -> tuple[float, float, float] | None:
        """Ground truth (x, y, yaw_deg) in the map frame: start pose (robot.json) composed with /odom."""
        with self._lock:
            o = self._odom
        if o is None:
            return None
        c, s = math.cos(self._yaw0), math.sin(self._yaw0)
        yaw = (self._yaw0 + o[2] + math.pi) % (2 * math.pi) - math.pi
        return (self._x0 + c * o[0] - s * o[1], self._y0 + s * o[0] + c * o[1], math.degrees(yaw))

    def amcl_pose(self) -> tuple[float, float] | None:
        """Nav2's own estimate (x, y) in the map frame, or None if /amcl_pose has not arrived."""
        with self._lock:
            return self._amcl

    def now(self) -> float:
        """Sim time in seconds (/clock); falls back to wall time until the first /clock message."""
        with self._lock:
            c = self._clock
        return c if c is not None else time.monotonic()

    # -- actions ---------------------------------------------------------------------------------------------
    def _wait(self, fut: Any, timeout_s: float) -> bool:
        ev = threading.Event()
        fut.add_done_callback(lambda _f: ev.set())
        return ev.wait(timeout_s)

    def plan(self, goal: dict[str, float]) -> dict[str, Any]:
        """ComputePathToPose from the current pose (use_start=false). Returns {ok, length_m, error_code, error_msg}."""
        from nav2_msgs.action import ComputePathToPose

        if not self._plan_client.wait_for_server(timeout_sec=self._server_timeout_s):
            return {"ok": False, "length_m": None, "error_code": None, "error_msg": "compute_path_to_pose server not available"}
        g = ComputePathToPose.Goal()
        g.goal = _pose_msg(goal, self._node.get_clock().now().to_msg())
        g.use_start = False
        fut = self._plan_client.send_goal_async(g)
        if not self._wait(fut, self._server_timeout_s):
            return {"ok": False, "length_m": None, "error_code": None, "error_msg": "compute_path_to_pose did not accept the goal"}
        handle = fut.result()
        if not handle.accepted:
            return {"ok": False, "length_m": None, "error_code": None, "error_msg": "compute_path_to_pose rejected the goal"}
        rfut = handle.get_result_async()
        if not self._wait(rfut, 30.0):
            return {"ok": False, "length_m": None, "error_code": None, "error_msg": "compute_path_to_pose timed out"}
        res = rfut.result().result
        code = int(getattr(res, "error_code", 0))
        msg = str(getattr(res, "error_msg", ""))
        pts = [(p.pose.position.x, p.pose.position.y) for p in res.path.poses]
        if code != 0 or len(pts) < 2:
            return {"ok": False, "length_m": None, "error_code": code, "error_msg": msg}
        length = sum(math.dist(a, b) for a, b in itertools.pairwise(pts))
        return {"ok": True, "length_m": length, "error_code": 0, "error_msg": msg}

    def go(
        self,
        goal: dict[str, float],
        limit_s: float,
        on_feedback: Callable[[float, float], Any] | None = None,
    ) -> dict[str, Any]:
        """NavigateToPose and wait. Returns {status: succeeded|aborted|canceled|timeout, error_code, error_msg}.

        limit_s is sim time (/clock). on_feedback(distance_remaining_m, sim_time_s) is called on each
        feedback; if it returns True the goal is canceled (status "canceled"). The end position is not
        returned: read true_pose().
        """
        from nav2_msgs.action import NavigateToPose

        def out(status: str, code: Any = None, msg: str = "") -> dict[str, Any]:
            return {"status": status, "error_code": code, "error_msg": msg}

        if not self._nav_client.wait_for_server(timeout_sec=self._server_timeout_s):
            return out("rejected", None, "navigate_to_pose server not available")
        stop = {"cancel": False}

        def fb(m: Any) -> None:
            if on_feedback is not None and not stop["cancel"]:
                if on_feedback(float(m.feedback.distance_remaining), self.now()):
                    stop["cancel"] = True

        g = NavigateToPose.Goal()
        g.pose = _pose_msg(goal, self._node.get_clock().now().to_msg())
        self._goal_pub.publish(g.pose)
        fut = self._nav_client.send_goal_async(g, feedback_callback=fb)
        if not self._wait(fut, self._server_timeout_s):
            return out("rejected", None, "navigate_to_pose did not accept the goal")
        handle = fut.result()
        if not handle.accepted:
            return out("rejected", None, "navigate_to_pose rejected the goal")
        self._goal_handle = handle
        rfut = handle.get_result_async()
        done = threading.Event()
        rfut.add_done_callback(lambda _f: done.set())
        t0, w0 = self.now(), time.monotonic()
        timed_out = canceling = keep = False
        try:
            while not done.wait(0.1):
                if stop["cancel"] and not canceling:
                    canceling = True
                    handle.cancel_goal_async()
                if not canceling and (self.now() - t0 > limit_s or time.monotonic() - w0 > limit_s * 5 + 30):
                    timed_out = canceling = True  # the sim clock may be stalled: also cap by wall time
                    handle.cancel_goal_async()
                if canceling and time.monotonic() - w0 > limit_s * 5 + 60:
                    keep = True  # still running: leave the handle so cancel() can try again
                    return out("timeout", None, "goal did not stop after cancel")
        finally:
            if not keep:
                self._goal_handle = None
        r = rfut.result()
        res = r.result
        status = _STATUS.get(int(r.status), "aborted")
        if timed_out:
            status = "timeout"
        return out(status, int(getattr(res, "error_code", 0)), str(getattr(res, "error_msg", "")))

    def cancel(self) -> None:
        """Cancel the NavigateToPose goal in flight, if any."""
        h = self._goal_handle
        if h is not None:
            h.cancel_goal_async()
