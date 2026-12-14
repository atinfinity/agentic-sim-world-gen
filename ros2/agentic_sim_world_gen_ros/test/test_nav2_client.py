import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

try:
    import rclpy
    from geometry_msgs.msg import PoseWithCovarianceStamped
    from nav2_msgs.action import ComputePathToPose, NavigateToPose
    from nav_msgs.msg import Odometry
    from rclpy.action import ActionServer, CancelResponse
    from rclpy.context import Context
    from rclpy.executors import MultiThreadedExecutor
    from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data
except ImportError:  # rclpy only exists in a ROS 2 environment; ci.sh runs this in ros:jazzy
    if os.environ.get("AGENTIC_SIM_WORLD_GEN_ROS_REQUIRE_MCP") == "1":
        raise
    pytest.skip("rclpy/nav2_msgs is not installed", allow_module_level=True)

from agentic_sim_world_gen_ros.nav2_client import Nav2Client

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
