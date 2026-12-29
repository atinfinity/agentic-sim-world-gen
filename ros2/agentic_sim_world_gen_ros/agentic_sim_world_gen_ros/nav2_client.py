"""Thin rclpy client for Nav2 (ComputePathToPose / NavigateToPose) plus the poses used to judge a run.

Uses a private rclpy Context and a node spun in a background thread, so it does not touch any global
rclpy state of the server process. Calls are blocking. A goal is a dict {x, y, yaw_deg} in the map frame.

Ground truth pose = the robot's start pose (ros/robot.json) composed with /odom, assuming the simulator's
odom is the true pose relative to the start. When its sensors are made worse (ros_run.py --odom-drift, --scan-drop)
the simulator publishes the true one on /ground_truth/odom, which is then used instead. /amcl_pose is what Nav2
believes; the two may differ. AMCL sends it only now and then on the way: localized_pose() is what Nav2 believes at any
moment (its map->odom on /tf + /odom).

`robot` is one of robot.json's "others" ("robot2"): its Nav2, tf and topics are under /robot2.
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

PEOPLE_TOPIC = "/people/poses"  # of ros_run.py --people
TRUTH_TOPIC = "/ground_truth/odom"  # of ros_run.py --scan-drop and --odom-drift

# Nav2's action servers that move the robot, those that send goals to others first: cancelled on its navigate_to_pose
# goal, follow_waypoints would go on to its next waypoint. Not every Nav2 runs all of them.
MOVING_ACTIONS = ("follow_waypoints", "follow_gps_waypoints", "navigate_through_poses", "navigate_to_pose", "follow_path",
                  "spin", "backup", "drive_on_heading", "assisted_teleop", "dock_robot", "undock_robot")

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
    def __init__(self, scene: str, root: str | None = None, server_timeout_s: float = 10.0, robot: str = ""):
        d = outputs.resolve_scene(scene, root)
        row = outputs._robot_row(d)
        if not row["ok"]:
            raise OutputsError(f"robot.json is not usable: {row['problem']} ({row['hint'] or 'run agentic-sim-world-gen add-robot'})")
        if robot:
            others = {o["name"]: o for o in row.get("others", [])}
            if robot not in others:
                raise OutputsError(f"no {robot!r} in robot.json; it has: {', '.join(others) or 'one robot only'} (agentic-sim-world-gen add-robot --also)")
            row = others[robot]
        self._ns = ns = f"/{robot}" if robot else ""
        pose = row.get("pose") or {}
        self._x0 = float(pose.get("x", 0.0))
        self._y0 = float(pose.get("y", 0.0))
        self._yaw0 = math.radians(float(pose.get("yaw_deg", 0.0)))
        topics = row.get("topics") or {}
        self._odom_topic = topics.get("odom", f"{ns}/odom")
        self._clock_topic = topics.get("clock", "/clock")
        self._cmd_vel_topic = topics.get("cmd_vel", f"{ns}/cmd_vel")
        self._reset_topic = topics.get("reset_pose", f"{ns}/reset_pose")
        self._server_timeout_s = server_timeout_s
        self._lock = threading.Lock()
        self._odom: tuple[float, float, float] | None = None
        self._truth: tuple[float, float, float] | None = None
        self._amcl: tuple[float, float] | None = None
        self._map_odom: tuple[float, float, float] | None = None
        self._clock: float | None = None
        self._people: list[tuple[float, float]] | None = None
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
            from action_msgs.srv import CancelGoal
            from geometry_msgs.msg import PoseArray, PoseStamped, PoseWithCovarianceStamped, Twist
            from nav2_msgs.action import ComputePathToPose, NavigateToPose
            from nav2_msgs.srv import ClearEntireCostmap, LoadMap
            from nav_msgs.msg import Odometry
            from rclpy.action import ActionClient
            from rclpy.context import Context
            from rclpy.executors import SingleThreadedExecutor
            from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data
            from rosgraph_msgs.msg import Clock
            from std_msgs.msg import Empty
            from tf2_msgs.msg import TFMessage
        except ImportError as e:
            raise OutputsError(f"rclpy/nav2_msgs is not available ({e}): source /opt/ros/<distro>/setup.bash before starting the server") from None

        ns = self._ns
        self._ctx = Context()
        rclpy.init(context=self._ctx)
        self._node = rclpy.create_node("agentic_sim_world_gen_ros_nav2", namespace=ns or None, context=self._ctx, enable_rosout=False, start_parameter_services=False)
        # amcl_pose is published transient-local, reliable
        amcl_qos = QoSProfile(depth=1, reliability=QoSReliabilityPolicy.RELIABLE, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
        self._node.create_subscription(Odometry, self._odom_topic, self._on_odom, qos_profile_sensor_data)
        self._node.create_subscription(Odometry, ns + TRUTH_TOPIC, self._on_truth, qos_profile_sensor_data)
        self._node.create_subscription(PoseWithCovarianceStamped, f"{ns}/amcl_pose", self._on_amcl, amcl_qos)
        self._node.create_subscription(TFMessage, f"{ns}/tf", self._on_tf, qos_profile_sensor_data)
        self._node.create_subscription(Clock, self._clock_topic, self._on_clock, qos_profile_sensor_data)
        self._node.create_subscription(PoseArray, PEOPLE_TOPIC, self._on_people, qos_profile_sensor_data)
        self._plan_client = ActionClient(self._node, ComputePathToPose, "compute_path_to_pose")
        self._nav_client = ActionClient(self._node, NavigateToPose, "navigate_to_pose")
        # the goal being tried, for rviz (not /goal_pose: bt_navigator would start its own navigation)
        self._goal_pub = self._node.create_publisher(PoseStamped, f"{ns}/nav2_eval/goal", 1)
        self._reset_pub = self._node.create_publisher(Empty, self._reset_topic, 1)
        self._init_pub = self._node.create_publisher(PoseWithCovarianceStamped, f"{ns}/initialpose", 1)
        self._costmap_clients = [
            self._node.create_client(ClearEntireCostmap, f"{ns}/global_costmap/clear_entirely_global_costmap"),
            self._node.create_client(ClearEntireCostmap, f"{ns}/local_costmap/clear_entirely_local_costmap"),
        ]
        self._map_client = self._node.create_client(LoadMap, f"{ns}/map_server/load_map")
        self._cancel_clients = {a: self._node.create_client(CancelGoal, f"{ns}/{a}/_action/cancel_goal") for a in MOVING_ACTIONS}
        self._stop_pub = self._node.create_publisher(Twist, self._cmd_vel_topic, 1)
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

    def _on_truth(self, msg: Any) -> None:
        p = msg.pose.pose
        with self._lock:
            self._truth = (p.position.x, p.position.y, _yaw_of(p.orientation))

    def _on_amcl(self, msg: Any) -> None:
        p = msg.pose.pose
        with self._lock:
            self._amcl = (p.position.x, p.position.y)

    def _on_tf(self, msg: Any) -> None:
        for t in msg.transforms:
            if t.header.frame_id == "map":
                v = t.transform.translation
                with self._lock:
                    self._map_odom = (v.x, v.y, _yaw_of(t.transform.rotation))

    def _on_clock(self, msg: Any) -> None:
        with self._lock:
            self._clock = msg.clock.sec + msg.clock.nanosec * 1e-9

    def _on_people(self, msg: Any) -> None:
        with self._lock:
            self._people = [(p.position.x, p.position.y) for p in msg.poses]

    # -- poses and time --------------------------------------------------------------------------------------
    def true_pose(self) -> tuple[float, float, float] | None:
        """Ground truth (x, y, yaw_deg) in the map frame: start pose (robot.json) composed with /ground_truth/odom if
        the simulator publishes it, else with /odom."""
        with self._lock:
            o = self._truth or self._odom
        if o is None:
            return None
        c, s = math.cos(self._yaw0), math.sin(self._yaw0)
        yaw = (self._yaw0 + o[2] + math.pi) % (2 * math.pi) - math.pi
        return (self._x0 + c * o[0] - s * o[1], self._y0 + s * o[0] + c * o[1], math.degrees(yaw))

    def odom_pose(self) -> tuple[float, float, float] | None:
        """/odom (x, y, yaw_deg), or None before the first message. At the start pose it is (0, 0, 0). When /odom drifts,
        /ground_truth/odom while that is farther from the start: after a reset both are back there."""
        with self._lock:
            o = max((p for p in (self._odom, self._truth) if p), key=lambda p: math.hypot(*p[:2]), default=None)
        return None if o is None else (o[0], o[1], math.degrees(o[2]))

    def amcl_pose(self) -> tuple[float, float] | None:
        """Nav2's own estimate (x, y) in the map frame, or None if /amcl_pose has not arrived."""
        with self._lock:
            return self._amcl

    def sensors_worse(self) -> bool:
        """/ground_truth/odom has arrived: the simulator makes its sensors worse."""
        with self._lock:
            return self._truth is not None

    def localized_pose(self) -> tuple[float, float] | None:
        """Where Nav2 has the robot now (x, y, map frame): the latest map->odom composed with /odom. Without
        /ground_truth/odom true_pose() has the same /odom, so the two differ by the localization alone. None before both
        have arrived."""
        with self._lock:
            o, m = self._odom, self._map_odom
        if o is None or m is None:
            return None
        c, s = math.cos(m[2]), math.sin(m[2])
        return (m[0] + c * o[0] - s * o[1], m[1] + s * o[0] + c * o[1])

    def people(self) -> list[tuple[float, float]] | None:
        """Where the people walking about are (x, y, map frame), or None when nobody publishes them."""
        with self._lock:
            return self._people

    def clock_seen(self) -> bool:
        """A /clock message has arrived: the simulation runs."""
        with self._lock:
            return self._clock is not None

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
        """ComputePathToPose from the current pose (use_start=false). Returns {ok, length_m, error_code, error_msg} and,
        when ok, end: (x, y) of the last point. The planner may stop short of a goal that is not free (its tolerance)."""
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
        return {"ok": True, "length_m": length, "error_code": 0, "error_msg": msg, "end": pts[-1]}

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

    # -- reset to the start pose -----------------------------------------------------------------------------
    def request_reset(self) -> bool:
        """Publish std_msgs/Empty on the reset topic and drop the held /amcl_pose.

        Waits up to server_timeout_s for a subscriber (DDS discovery right after open() may not be done yet).
        False if nobody subscribes by then.
        """
        from std_msgs.msg import Empty

        deadline = time.monotonic() + self._server_timeout_s
        while self._reset_pub.get_subscription_count() == 0:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        with self._lock:
            self._amcl = None
        self._reset_pub.publish(Empty())
        return True

    def send_initial_pose(self) -> None:
        """Publish /initialpose = the start pose (robot.json) in the map frame, stamped with the latest /clock."""
        from geometry_msgs.msg import PoseWithCovarianceStamped

        m = PoseWithCovarianceStamped()
        m.header.frame_id = "map"
        with self._lock:
            c = self._clock
        if c is not None:
            m.header.stamp.sec = int(c)
            m.header.stamp.nanosec = int((c - int(c)) * 1e9)
        else:
            m.header.stamp = self._node.get_clock().now().to_msg()
        m.pose.pose.position.x = self._x0
        m.pose.pose.position.y = self._y0
        m.pose.pose.orientation.z = math.sin(self._yaw0 / 2.0)
        m.pose.pose.orientation.w = math.cos(self._yaw0 / 2.0)
        cov = [0.0] * 36  # AMCL defaults: x, y 0.25; yaw 0.068
        cov[0] = cov[7] = 0.25
        cov[35] = 0.06853891909122467
        m.pose.covariance = cov
        self._init_pub.publish(m)
        with self._lock:
            self._amcl = None  # a pose from AMCL's motion update at the jump predates this initialpose

    def load_map(self, yaml_path: str) -> bool:
        """Give the map server another map (the floors of a building). False if it is not there or refuses."""
        from nav2_msgs.srv import LoadMap

        if not self._map_client.wait_for_service(timeout_sec=self._server_timeout_s):
            return False
        fut = self._map_client.call_async(LoadMap.Request(map_url=yaml_path))
        return self._wait(fut, self._server_timeout_s) and fut.exception() is None and fut.result().result == LoadMap.Response.RESULT_SUCCESS

    def clear_costmaps(self) -> bool:
        """Call ClearEntireCostmap on the global and local costmaps. False if a service is missing or fails."""
        from nav2_msgs.srv import ClearEntireCostmap

        ok = True
        for cl in self._costmap_clients:
            if not cl.wait_for_service(timeout_sec=self._server_timeout_s):
                ok = False
                continue
            fut = cl.call_async(ClearEntireCostmap.Request())
            if not self._wait(fut, self._server_timeout_s) or fut.exception() is not None:
                ok = False
        return ok

    def cancel(self) -> None:
        """Cancel the NavigateToPose goal in flight, if any."""
        h = self._goal_handle
        if h is not None:
            h.cancel_goal_async()

    def cancel_all(self) -> bool:
        """Cancel every goal of MOVING_ACTIONS, whoever sent it, one server after the other. False if navigate_to_pose is
        not there, or one that is there does not answer. It does not wait for the robot to stand still."""
        from action_msgs.srv import CancelGoal

        ok = self._cancel_clients["navigate_to_pose"].wait_for_service(timeout_sec=self._server_timeout_s)
        for cl in self._cancel_clients.values():
            # an all-zero goal id and stamp ask for all goals (action_msgs/srv/CancelGoal)
            if cl.service_is_ready() and not self._wait(cl.call_async(CancelGoal.Request()), self._server_timeout_s):
                ok = False
        return ok

    def stop(self) -> bool:
        """Publish a zero /cmd_vel: the simulator keeps the last one it got. False if nobody listens to it."""
        from geometry_msgs.msg import Twist

        deadline = time.monotonic() + self._server_timeout_s
        while self._stop_pub.get_subscription_count() == 0:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        self._stop_pub.publish(Twist())
        return True


class LoopbackClient(Nav2Client):
    """For bringup.launch.py loopback:=true. nav2_loopback_sim has neither /reset_pose nor AMCL, and moves map -> odom at
    an /initialpose, not /odom: the true pose is where Nav2 has the robot, map -> odom -> base of /tf. It sends
    /odom only while it drives, with the same pose as odom -> base."""

    _odom_frame = ""

    def _on_tf(self, msg: Any) -> None:
        super()._on_tf(msg)
        for t in msg.transforms:
            if t.header.frame_id == "map":
                self._odom_frame = t.child_frame_id
            elif t.header.frame_id == self._odom_frame:
                v = t.transform.translation
                with self._lock:
                    self._odom = (v.x, v.y, _yaw_of(t.transform.rotation))

    def true_pose(self) -> tuple[float, float, float] | None:
        p = self.localized_pose()
        if p is None:
            return None
        with self._lock:
            yaw = math.degrees(self._map_odom[2] + self._odom[2])
        return (*p, (yaw + 180.0) % 360.0 - 180.0)

    def odom_pose(self) -> tuple[float, float, float] | None:
        """The true pose as seen from the start pose."""
        p = self.true_pose()
        if p is None:
            return None
        c, s, dx, dy = math.cos(self._yaw0), math.sin(self._yaw0), p[0] - self._x0, p[1] - self._y0
        return (c * dx + s * dy, c * dy - s * dx, (p[2] - math.degrees(self._yaw0) + 180.0) % 360.0 - 180.0)

    def amcl_pose(self) -> tuple[float, float] | None:
        return self.localized_pose()

    def clock_seen(self) -> bool:
        """It also stands on its start pose (launch/loopback_pose.py)."""
        return super().clock_seen() and self.true_pose() is not None

    def request_reset(self) -> bool:
        self.send_initial_pose()
        return True
