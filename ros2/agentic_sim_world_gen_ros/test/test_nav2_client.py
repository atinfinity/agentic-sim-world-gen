import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

try:
    import rclpy
    from geometry_msgs.msg import PoseWithCovarianceStamped, Twist
    from nav2_msgs.action import (
        BackUp,
        ComputePathToPose,
        DriveOnHeading,
        FollowWaypoints,
        NavigateThroughPoses,
        NavigateToPose,
        Spin,
    )
    from nav2_msgs.srv import ClearEntireCostmap
    from nav_msgs.msg import Odometry
    from rclpy.action import ActionClient, ActionServer, CancelResponse
    from rclpy.context import Context
    from rclpy.executors import MultiThreadedExecutor
    from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data
    from std_msgs.msg import Empty
except ImportError:  # rclpy only exists in a ROS 2 environment; ci.sh runs this in ros:jazzy
    if os.environ.get("AGENTIC_SIM_WORLD_GEN_ROS_REQUIRE_MCP") == "1":
        raise
    pytest.skip("rclpy/nav2_msgs is not installed", allow_module_level=True)

from agentic_sim_world_gen_ros.nav2_client import LoopbackClient, Nav2Client
from agentic_sim_world_gen_ros.nav2_eval import _reset_start

GOAL = {"x": 3.0, "y": 4.0, "yaw_deg": 0.0}
FIXTURE = Path(__file__).parent / "fixtures" / "scene_v1"


class Fake:
    """Fake Nav2 + odom/amcl publishers on their own context, spun in a thread."""

    def __init__(self):
        self.plan_error = 0
        self.nav_mode = "succeed"  # succeed | abort | hang
        self.ctx = Context()
        rclpy.init(context=self.ctx)
        self.node = rclpy.create_node("fake_nav2", context=self.ctx)
        self.plan_srv = ActionServer(self.node, ComputePathToPose, "compute_path_to_pose", self._plan)
        self.nav_srv = ActionServer(self.node, NavigateToPose, "navigate_to_pose", self._nav,
                                     cancel_callback=lambda _req: CancelResponse.ACCEPT)
        self.odom = self.node.create_publisher(Odometry, "/odom", qos_profile_sensor_data)
        q = QoSProfile(depth=1, reliability=QoSReliabilityPolicy.RELIABLE, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
        self.amcl = self.node.create_publisher(PoseWithCovarianceStamped, "/amcl_pose", q)
        self.resets = []
        self.inits = []
        self.with_costmaps = True
        self.cleared = []
        self.reset_sub = None
        self.init_sub = self.node.create_subscription(PoseWithCovarianceStamped, "/initialpose", self.inits.append, 1)
        self.clear_srvs = [
            self.node.create_service(ClearEntireCostmap, n, self._clear)
            for n in ("/global_costmap/clear_entirely_global_costmap", "/local_costmap/clear_entirely_local_costmap")
        ]
        self.ex = MultiThreadedExecutor(context=self.ctx, num_threads=4)
        self.ex.add_node(self.node)
        self.stop = threading.Event()
        self.t = threading.Thread(target=self.ex.spin, daemon=True)
        self.t.start()
        self.p = threading.Thread(target=self._publish, daemon=True)
        self.p.start()

    def _publish(self):
        while not self.stop.is_set():
            o = Odometry()
            o.pose.pose.position.x = 1.0
            o.pose.pose.orientation.w = 1.0
            self.odom.publish(o)
            a = PoseWithCovarianceStamped()
            a.pose.pose.position.x = 3.0
            a.pose.pose.position.y = 4.0
            a.pose.pose.orientation.w = 1.0
            self.amcl.publish(a)
            time.sleep(0.1)

    def _clear(self, _req, resp):
        self.cleared.append(1)
        return resp

    def _plan(self, handle):
        handle.succeed()
        res = ComputePathToPose.Result()
        res.error_code = self.plan_error
        res.error_msg = "no path" if self.plan_error else ""
        if not self.plan_error:
            from geometry_msgs.msg import PoseStamped

            for x in (0.0, 3.0, 3.0):
                ps = PoseStamped()
                ps.pose.position.x = x
                ps.pose.position.y = 0.0 if x < 3.0 or len(res.path.poses) < 2 else 4.0
                res.path.poses.append(ps)
        return res

    def _nav(self, handle):
        res = NavigateToPose.Result()
        if self.nav_mode == "hang":
            while not handle.is_cancel_requested and not self.stop.is_set():
                fb = NavigateToPose.Feedback()
                fb.distance_remaining = 2.0
                handle.publish_feedback(fb)
                time.sleep(0.05)
            handle.canceled()
            return res
        fb = NavigateToPose.Feedback()
        fb.distance_remaining = 1.0
        handle.publish_feedback(fb)
        if self.nav_mode == "abort":
            res.error_code = 104
            res.error_msg = "controller failed"
            handle.abort()
        else:
            handle.succeed()
        return res

    def close(self):
        self.stop.set()
        self.ex.shutdown()
        self.t.join(timeout=5)
        self.p.join(timeout=5)
        self.plan_srv.destroy()
        self.nav_srv.destroy()
        self.node.destroy_node()
        rclpy.shutdown(context=self.ctx)


@pytest.fixture
def client(tmp_path, monkeypatch):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    p = tmp_path / "s1" / "ros" / "robot.json"
    data = json.loads(p.read_text())
    data["pose"] = {"x": 2.0, "y": 1.0, "z": 0.01, "yaw_deg": 90.0}
    p.write_text(json.dumps(data))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    monkeypatch.setenv("ROS_DOMAIN_ID", "78")
    fake = Fake()
    c = Nav2Client("s1", server_timeout_s=5.0)
    c.open()
    deadline = time.monotonic() + 8
    while (c.true_pose() is None or c.amcl_pose() is None) and time.monotonic() < deadline:
        time.sleep(0.05)
    try:
        yield fake, c
    finally:
        c.close()
        fake.close()


def test_true_pose_composes_start_and_odom(client):
    _, c = client
    x, y, yaw = c.true_pose()
    # start (2, 1, 90 deg) + odom (1, 0, 0) -> (2, 2, 90 deg)
    assert (x, y) == pytest.approx((2.0, 2.0), abs=1e-6)
    assert yaw == pytest.approx(90.0, abs=1e-4)
    assert c.amcl_pose() == pytest.approx((3.0, 4.0))


def test_localized_pose_composes_map_odom_and_odom(client):
    from geometry_msgs.msg import TransformStamped
    from tf2_msgs.msg import TFMessage

    fake, c = client
    assert c.localized_pose() is None
    pub = fake.node.create_publisher(TFMessage, "/tf", 10)
    wheel, m = TransformStamped(), TransformStamped()
    wheel.header.frame_id, m.header.frame_id = "base_link", "map"
    wheel.transform.translation.x = 9.0
    m.transform.translation.x, m.transform.translation.y = 2.1, 1.0
    m.transform.rotation.z = m.transform.rotation.w = 0.5**0.5
    deadline = time.monotonic() + 8
    while c.localized_pose() is None and time.monotonic() < deadline:
        pub.publish(TFMessage(transforms=[m, wheel]))
        time.sleep(0.05)
    # map->odom (2.1, 1, 90 deg) + odom (1, 0) -> (2.1, 2): 0.1 m off the true (2, 2)
    assert c.localized_pose() == pytest.approx((2.1, 2.0), abs=1e-6)


def test_plan_ok_and_failed(client):
    fake, c = client
    r = c.plan(GOAL)
    assert r["ok"] is True and r["length_m"] > 0 and r["error_code"] == 0
    fake.plan_error = 207
    r = c.plan(GOAL)
    assert r["ok"] is False and r["error_code"] == 207 and r["error_msg"] == "no path"


def test_go_succeeded_and_aborted(client):
    fake, c = client
    seen = []
    r = c.go(GOAL, 10.0, lambda d, t: seen.append(d))
    assert r["status"] == "succeeded" and seen
    fake.nav_mode = "abort"
    r = c.go(GOAL, 10.0)
    assert r["status"] == "aborted" and r["error_code"] == 104 and r["error_msg"] == "controller failed"


def test_go_cancel_from_feedback_and_timeout(client):
    fake, c = client
    fake.nav_mode = "hang"
    r = c.go(GOAL, 10.0, lambda d, t: True)
    assert r["status"] == "canceled"
    r = c.go(GOAL, 1.0)
    assert r["status"] == "timeout"


def test_cancel_all_stops_another_clients_goal(client):
    fake, c = client
    fake.nav_mode = "hang"
    other, got = Nav2Client("s1", server_timeout_s=5.0), {}
    with other:
        t = threading.Thread(target=lambda: got.update(other.go(GOAL, 30.0, lambda d, _t: got.update(on=True))))
        t.start()
        deadline = time.monotonic() + 8
        while "on" not in got and time.monotonic() < deadline:
            time.sleep(0.05)
        assert c.cancel_all()
        t.join(timeout=5)
    assert got["status"] == "canceled"


def _seen(c, action):
    """The client knows the action server."""
    deadline = time.monotonic() + 8
    while not c._node.count_publishers(f"/{action}/_action/status") and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.5)


@pytest.mark.parametrize("name, kind", [("navigate_through_poses", NavigateThroughPoses), ("spin", Spin), ("backup", BackUp),
                                        ("drive_on_heading", DriveOnHeading)])
def test_cancel_all_stops_the_other_actions_that_move_the_robot(client, name, kind):
    fake, c = client
    on, ended = threading.Event(), threading.Event()

    def run(handle):
        on.set()
        while not handle.is_cancel_requested and not fake.stop.is_set():
            time.sleep(0.02)
        handle.canceled()
        ended.set()
        return kind.Result()

    srv = ActionServer(fake.node, kind, name, run, cancel_callback=lambda _req: CancelResponse.ACCEPT)
    ac = ActionClient(fake.node, kind, name)
    assert ac.wait_for_server(timeout_sec=8)
    ac.send_goal_async(kind.Goal())
    assert on.wait(8)
    _seen(c, name)
    assert c.cancel_all() and ended.wait(5)
    ac.destroy()
    srv.destroy()


def test_cancel_all_stops_the_waypoints_before_the_goal_they_sent(client):
    fake, c = client
    order, on = [], threading.Event()

    def run(handle):
        on.set()
        while not handle.is_cancel_requested and not fake.stop.is_set():
            time.sleep(0.02)
        handle.canceled()
        return FollowWaypoints.Result()

    srv = ActionServer(fake.node, FollowWaypoints, "follow_waypoints", run,
                       cancel_callback=lambda _req: order.append("waypoints") or CancelResponse.ACCEPT)
    fake.nav_srv.register_cancel_callback(lambda _req: order.append("pose") or CancelResponse.ACCEPT)
    fake.nav_mode = "hang"
    a, b = ActionClient(fake.node, FollowWaypoints, "follow_waypoints"), ActionClient(fake.node, NavigateToPose, "navigate_to_pose")
    assert a.wait_for_server(timeout_sec=8) and b.wait_for_server(timeout_sec=8)
    goal = b.send_goal_async(NavigateToPose.Goal())
    a.send_goal_async(FollowWaypoints.Goal())
    assert on.wait(8)
    _seen(c, "follow_waypoints")
    assert goal.done()
    t0 = time.monotonic()
    assert c.cancel_all() and order == ["waypoints", "pose"]
    assert time.monotonic() - t0 < 2.0  # the servers that are not there are not waited for
    for x in (a, b, srv):
        x.destroy()


def test_stop_publishes_a_zero_velocity(client):
    fake, c = client
    c._server_timeout_s = 0.3
    assert c.stop() is False  # nobody listens
    got, c._server_timeout_s = [], 5.0
    fake.node.create_subscription(Twist, "/cmd_vel", got.append, 1)
    assert c.stop() is True
    deadline = time.monotonic() + 5
    while not got and time.monotonic() < deadline:
        time.sleep(0.05)
    assert got == [Twist()]


def test_request_reset_false_without_subscriber(client):
    _fake, c = client
    c._server_timeout_s = 0.5
    assert c.request_reset() is False


def test_request_reset_waits_for_late_subscriber(client):
    fake, c = client
    c._server_timeout_s = 5.0
    timer = threading.Timer(
        0.5, lambda: setattr(fake, "reset_sub", fake.node.create_subscription(Empty, "/reset_pose", fake.resets.append, 1))
    )
    timer.start()
    try:
        assert c.request_reset() is True
    finally:
        timer.cancel()


def test_send_initial_pose_drops_held_amcl(client):
    _fake, c = client
    assert c.amcl_pose() is not None
    c.send_initial_pose()
    assert c.amcl_pose() is None


def test_request_reset_publishes_and_drops_amcl(client):
    fake, c = client
    fake.reset_sub = fake.node.create_subscription(Empty, "/reset_pose", fake.resets.append, 1)
    deadline = time.monotonic() + 5
    while not c._reset_pub.get_subscription_count() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert c.request_reset() is True
    deadline = time.monotonic() + 5
    while not fake.resets and time.monotonic() < deadline:
        time.sleep(0.05)
    assert fake.resets


def test_odom_pose_is_raw_odom(client):
    _, c = client
    x, y, yaw = c.odom_pose()
    assert (x, y, yaw) == pytest.approx((1.0, 0.0, 0.0), abs=1e-6)


def test_send_initial_pose_uses_robot_json_pose(client):
    fake, c = client
    deadline = time.monotonic() + 5
    while not c._init_pub.get_subscription_count() and time.monotonic() < deadline:
        time.sleep(0.05)
    c.send_initial_pose()
    deadline = time.monotonic() + 5
    while not fake.inits and time.monotonic() < deadline:
        time.sleep(0.05)
    m = fake.inits[0]
    assert m.header.frame_id == "map"
    assert (m.pose.pose.position.x, m.pose.pose.position.y) == pytest.approx((2.0, 1.0))
    assert m.pose.pose.orientation.z == pytest.approx(0.7071068, abs=1e-5)
    assert (m.pose.covariance[0], m.pose.covariance[7]) == (0.25, 0.25)
    assert m.pose.covariance[35] == pytest.approx(0.0685, abs=1e-3)


def test_clear_costmaps_true_then_false_without_service(client):
    fake, c = client
    assert c.clear_costmaps() is True and len(fake.cleared) == 2
    for s in fake.clear_srvs:
        fake.node.destroy_service(s)
    c._server_timeout_s = 0.5
    assert c.clear_costmaps() is False


def test_true_pose_from_ground_truth_when_there_is_one(client):
    """/odom drifts on purpose: the robot has not left its start."""
    fake, c = client
    assert not c.sensors_worse()
    pub = fake.node.create_publisher(Odometry, "/ground_truth/odom", qos_profile_sensor_data)
    m = Odometry()
    m.pose.pose.orientation.w = 1.0
    deadline = time.monotonic() + 10
    while not c.sensors_worse() and time.monotonic() < deadline:
        pub.publish(m)
        time.sleep(0.05)
    assert c.true_pose()[:2] == pytest.approx((2.0, 1.0), abs=1e-6)


def test_reset_in_the_loopback(client):
    """nav2_loopback_sim: no /reset_pose, and an /initialpose moves map->odom, not odom->base."""
    from geometry_msgs.msg import TransformStamped
    from tf2_msgs.msg import TFMessage

    fake, _ = client
    m = TransformStamped()
    m.header.frame_id = "map"
    m.transform.translation.x = m.transform.translation.y = 5.0
    m.transform.rotation.w = 1.0
    m.child_frame_id = "odom"
    base = TransformStamped()
    base.header.frame_id, base.child_frame_id = "odom", "base_footprint"
    base.transform.translation.x = base.transform.rotation.w = 1.0
    fake.stop.set()  # it stands: no /odom
    fake.p.join()

    def initialpose(_msg):  # the start (2, 1, 90 deg) with odom -> base at (1, 0, 0)
        m.transform.translation.x, m.transform.translation.y = 2.0, 0.0
        m.transform.rotation.z = m.transform.rotation.w = 0.5**0.5

    pub = fake.node.create_publisher(TFMessage, "/tf", 10)
    fake.node.create_subscription(PoseWithCovarianceStamped, "/initialpose", initialpose, 1)
    fake.node.create_timer(0.1, lambda: pub.publish(TFMessage(transforms=[m, base])))
    with LoopbackClient("s1", server_timeout_s=5.0) as c:
        deadline = time.monotonic() + 8
        while c.true_pose() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert c.true_pose() == pytest.approx((6.0, 5.0, 0.0), abs=1e-4)
        assert _reset_start(c, time.monotonic, time.sleep) is None
        assert c.true_pose() == pytest.approx((2.0, 1.0, 90.0), abs=1e-4)
        assert c.amcl_pose() == pytest.approx((2.0, 1.0), abs=1e-4) and len(fake.cleared) == 2
