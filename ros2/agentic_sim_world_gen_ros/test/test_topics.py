import json
import math
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

try:
    import rclpy
    from geometry_msgs.msg import TransformStamped
    from nav_msgs.msg import Odometry
    from rclpy.context import Context
    from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data
    from rclpy.time import Time
    from rosgraph_msgs.msg import Clock
    from sensor_msgs.msg import LaserScan
    from std_msgs.msg import String
    from tf2_msgs.msg import TFMessage
except ImportError:  # rclpy only exists in a ROS 2 environment; ci.sh runs this in ros:jazzy
    if os.environ.get("AGENTIC_SIM_WORLD_GEN_ROS_REQUIRE_MCP") == "1":
        raise
    pytest.skip("rclpy is not installed", allow_module_level=True)

from agentic_sim_world_gen_ros import topics
from agentic_sim_world_gen_ros.outputs import OutputsError
from test_diagnose import HOME

FIXTURE = Path(__file__).parent / "fixtures" / "scene_v1"


@pytest.fixture
def scene(tmp_path, monkeypatch):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    p = tmp_path / "s1" / "ros" / "robot.json"
    data = json.loads(p.read_text())
    data["topics"] = {"clock": "/asw_test/clock", "cmd_vel": "/cmd_vel", "joint_command": "/joint_command",
                      "lift_command": "/lift/command"}
    p.write_text(json.dumps(data))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    monkeypatch.setenv("ROS_DOMAIN_ID", "77")
    return "s1"


def _publisher(stop, step=0.1, silent=None):
    ctx = Context()
    rclpy.init(context=ctx)
    node = rclpy.create_node("test_pub", context=ctx)
    pub = node.create_publisher(Clock, "/asw_test/clock", qos_profile_sensor_data)
    t = 1.0
    while not stop.is_set():
        if not (silent and silent.is_set()):
            pub.publish(Clock(clock=Time(seconds=t).to_msg()))
        t += step
        time.sleep(0.1)
    node.destroy_node()
    rclpy.shutdown(context=ctx)


def test_received_when_published(scene):
    stop = threading.Event()
    t = threading.Thread(target=_publisher, args=(stop,))
    t.start()
    try:
        out = topics.check(scene, timeout_s=10)
    finally:
        stop.set()
        t.join()
    assert out["ok"] is True
    assert [r["name"] for r in out["topics"]] == ["clock"]  # the robot subscribes to the others: skipped
    row = out["topics"][0]
    assert row["received"] is True and row["publishers"] >= 1 and row["type"] == "rosgraph_msgs/msg/Clock"


def test_clock_that_stands_still(scene):
    stop = threading.Event()
    t = threading.Thread(target=_publisher, args=(stop, 0.0))
    t.start()
    try:
        out = topics.check(scene, timeout_s=5)
    finally:
        stop.set()
        t.join()
    assert out["topics"][0]["received"] is True and out["ok"] is False
    assert [p["code"] for p in out["problems"]] == ["sim_stopped"]


def test_clock_that_goes_silent_during_the_check(scene):
    """Its publisher stays, as with a PhysX error: the first second alone looks fine."""
    stop, silent = threading.Event(), threading.Event()
    t = threading.Thread(target=_publisher, args=(stop, 0.1, silent))
    t.start()
    threading.Timer(3.0, silent.set).start()  # before that it has to be found and heard
    try:
        first = topics.check(scene, timeout_s=10)
        assert first["ok"] is True, first
        silent.clear()
        threading.Timer(1.0, silent.set).start()
        out = topics.check(scene, timeout_s=6)
    finally:
        stop.set()
        t.join()
    assert out["topics"][0]["received"] is True and out["ok"] is False, out
    assert [p["code"] for p in out["problems"]] == ["sim_stopped"] and "went silent" in out["problems"][0]["what"]


def _two_topics(tmp_path):
    """/scan never comes, so there is a problem until the deadline."""
    p = tmp_path / "s1" / "ros" / "robot.json"
    data = json.loads(p.read_text())
    data["topics"]["scan"] = "/asw_test/scan"
    p.write_text(json.dumps(data))


@pytest.mark.parametrize("back", [False, True])
def test_clock_silent_just_before_the_deadline(scene, tmp_path, back):
    """Silent for 1 s at the deadline: too short to tell, so check() waits on until it is known."""
    _two_topics(tmp_path)
    stop, silent = threading.Event(), threading.Event()
    t = threading.Thread(target=_publisher, args=(stop, 0.1, silent))
    t.start()
    threading.Timer(3.0, silent.set).start()
    if back:
        threading.Timer(4.5, silent.clear).start()
    try:
        out = topics.check(scene, timeout_s=4)
    finally:
        stop.set()
        t.join()
    assert [p["code"] for p in out["problems"]] == (["scan_missing"] if back else ["sim_stopped"]), out
    assert not any("/clock" in n for n in out["notes"])


@pytest.mark.parametrize("dies", [None, "before", "after"])
def test_slow_diagnose(scene, monkeypatch, dies):
    """The first judgement finds a problem and takes until after the deadline: the clock was not silent meanwhile, nobody
    listened. If it did stop, before or after that pause, it is still found."""
    stop, silent, real, calls = threading.Event(), threading.Event(), topics.diagnose.diagnose, []

    def slow(*args):
        calls.append(1)
        if len(calls) == 1:
            if dies == "before":
                silent.set()
            time.sleep(4.0)
            if dies == "after":  # some messages are still waiting to be read
                silent.set()
            return {"problems": [{"code": "first"}], "notes": [], "robot": None}
        return real(*args)

    monkeypatch.setattr(topics.diagnose, "diagnose", slow)
    t = threading.Thread(target=_publisher, args=(stop, 0.1, silent))
    t.start()
    try:
        out = topics.check(scene, timeout_s=5)
    finally:
        stop.set()
        t.join()
    assert len(calls) == 2 and [p["code"] for p in out["problems"]] == (["sim_stopped"] if dies else []), out


def test_another_message_type_on_the_topic(scene):
    ctx = Context()
    rclpy.init(context=ctx)
    node = rclpy.create_node("test_string_pub", context=ctx)
    pub = node.create_publisher(String, "/asw_test/clock", 10)
    timer = threading.Event()
    t = threading.Thread(target=lambda: [pub.publish(String()) for _ in iter(lambda: timer.wait(0.1), True)])
    t.start()
    try:
        out = topics.check(scene, timeout_s=3)
    finally:
        timer.set()
        t.join()
        node.destroy_node()
        rclpy.shutdown(context=ctx)
    assert out["ok"] is False and out["topics"][0]["type"] == "std_msgs/msg/String"
    assert [p["code"] for p in out["problems"]] == ["clock_type"]


def _robot(stop, ranges, drift=0.0):
    """The messages ros_run.py sends, for a robot that stands on its start pose. With drift [m], /odom and /tf are that
    far off, and the true pose is on /ground_truth/odom."""
    ctx = Context()
    rclpy.init(context=ctx)
    node = rclpy.create_node("fake_isaac", context=ctx)
    latched = QoSProfile(depth=1, reliability=QoSReliabilityPolicy.RELIABLE, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
    clock, scan = node.create_publisher(Clock, "/clock", 10), node.create_publisher(LaserScan, "/scan", 10)
    tf, odom = node.create_publisher(TFMessage, "/tf", 10), node.create_publisher(Odometry, "/odom", 10)
    static = node.create_publisher(TFMessage, "/tf_static", latched)
    truth = node.create_publisher(Odometry, "/ground_truth/odom", 10) if drift else None

    def link(parent, child, stamp, x=0.0):
        m = TransformStamped()
        m.header.stamp, m.header.frame_id, m.child_frame_id = stamp, parent, child
        m.transform.translation.x, m.transform.rotation.w = x, 1.0
        return TFMessage(transforms=[m])

    static.publish(link("base_link", "base_scan", Time().to_msg(), -0.032))
    k = 0
    while not stop.is_set():
        now = Time(seconds=1 + k * 0.05).to_msg()
        clock.publish(Clock(clock=now))
        tf.publish(link("odom", "base_link", now, drift))
        if truth:
            m = Odometry()
            m.header.stamp, m.pose.pose.orientation.w = now, 1.0
            truth.publish(m)
        odom.publish(Odometry())
        if k % 4 == 0:
            m = LaserScan(angle_increment=math.radians(1), range_min=0.16, range_max=8.0, ranges=ranges)
            m.header.stamp, m.header.frame_id = now, "base_scan"
            scan.publish(m)
        k += 1
        time.sleep(0.05)
    node.destroy_node()
    rclpy.shutdown(context=ctx)


@pytest.mark.parametrize(("turn", "want", "drift"), [(0, [], 0.0), (90, ["scan_map_mismatch"], 0.0), (0, [], 1.5)])
def test_scan_against_the_map(tmp_path, monkeypatch, turn, want, drift):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    p = tmp_path / "s1" / "ros" / "robot.json"
    data = json.loads(p.read_text())
    data["topics"] = {k: v for k, v in data["topics"].items() if not k.startswith("camera")}
    p.write_text(json.dumps(data))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    monkeypatch.setenv("ROS_DOMAIN_ID", "78")
    ranges = HOME[turn:] + HOME[:turn]
    stop = threading.Event()
    t = threading.Thread(target=_robot, args=(stop, ranges, drift))
    t.start()
    try:
        out = topics.check("s1", timeout_s=8)
    finally:
        stop.set()
        t.join()
    assert [p["code"] for p in out["problems"]] == want, out
    assert out["ok"] is (not want) and out["robot"]["map"] == "free"


def test_no_publisher_is_not_an_error(scene):
    out = topics.check(scene, timeout_s=1.0)
    assert out["ok"] is False
    assert out["topics"][0]["received"] is False and out["topics"][0]["publishers"] == 0
    assert [p["code"] for p in out["problems"]] == ["not_running"]


def test_missing_robot_json(tmp_path, monkeypatch):
    (tmp_path / "s2").mkdir()
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    with pytest.raises(OutputsError, match="robot.json"):
        topics.check("s2", timeout_s=1.0)


def test_is_latched():
    assert topics.is_latched("/tf_static") and topics.is_latched("/robot1/tf_static")
    assert not topics.is_latched("/tf") and not topics.is_latched("/scan")


def test_tf_static_received_when_published_before_subscribe(scene, tmp_path):
    p = tmp_path / "s1" / "ros" / "robot.json"
    data = json.loads(p.read_text())
    data["topics"] = {"tf_static": "/tf_static", "cmd_vel": "/cmd_vel"}
    p.write_text(json.dumps(data))
    ctx = Context()
    rclpy.init(context=ctx)
    node = rclpy.create_node("test_tf_static_pub", context=ctx)
    q = QoSProfile(depth=1, reliability=QoSReliabilityPolicy.RELIABLE, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
    pub = node.create_publisher(TFMessage, "/tf_static", q)
    pub.publish(TFMessage())  # once, before check() subscribes: only a TRANSIENT_LOCAL subscriber gets it
    try:
        out = topics.check(scene, timeout_s=10)
    finally:
        node.destroy_node()
        rclpy.shutdown(context=ctx)
    assert out["ok"] is True and out["topics"][0]["received"] is True
