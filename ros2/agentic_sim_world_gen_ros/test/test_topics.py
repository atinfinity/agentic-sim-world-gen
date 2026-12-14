import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

try:
    import rclpy
    from rclpy.context import Context
    from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data
    from rosgraph_msgs.msg import Clock
    from tf2_msgs.msg import TFMessage
except ImportError:  # rclpy only exists in a ROS 2 environment; ci.sh runs this in ros:jazzy
    if os.environ.get("AGENTIC_SIM_WORLD_GEN_ROS_REQUIRE_MCP") == "1":
        raise
    pytest.skip("rclpy is not installed", allow_module_level=True)

from agentic_sim_world_gen_ros import topics
from agentic_sim_world_gen_ros.outputs import OutputsError

FIXTURE = Path(__file__).parent / "fixtures" / "scene_v1"


@pytest.fixture
def scene(tmp_path, monkeypatch):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    p = tmp_path / "s1" / "ros" / "robot.json"
    data = json.loads(p.read_text())
    data["topics"] = {"clock": "/asw_test/clock", "cmd_vel": "/cmd_vel"}
    p.write_text(json.dumps(data))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    monkeypatch.setenv("ROS_DOMAIN_ID", "77")
    return "s1"


def _publisher(stop):
    ctx = Context()
    rclpy.init(context=ctx)
    node = rclpy.create_node("test_pub", context=ctx)
    pub = node.create_publisher(Clock, "/asw_test/clock", qos_profile_sensor_data)
    while not stop.is_set():
        pub.publish(Clock())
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
    assert [r["name"] for r in out["topics"]] == ["clock"]  # cmd_vel is subscribed by the robot: skipped
    row = out["topics"][0]
    assert row["received"] is True and row["publishers"] >= 1 and row["type"] == "rosgraph_msgs/msg/Clock"


def test_no_publisher_is_not_an_error(scene):
    out = topics.check(scene, timeout_s=1.0)
    assert out["ok"] is False
    assert out["topics"][0]["received"] is False and out["topics"][0]["publishers"] == 0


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
