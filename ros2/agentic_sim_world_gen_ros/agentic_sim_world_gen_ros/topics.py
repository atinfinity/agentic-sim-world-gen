"""Check that the robot's topics (ros/robot.json) actually deliver a message, with rclpy.

Uses a private rclpy Context and a short-lived node, so it does not touch any global rclpy state of the
server process. A topic can be listed with publishers and still deliver no data (a known failure), so
`received` means a message arrived within the timeout.
"""

from __future__ import annotations

import time
from typing import Any

from . import outputs
from .outputs import OutputsError

# Topics the robot subscribes to rather than publishes.
SUBSCRIBED_BY_ROBOT = ("cmd_vel",)


def robot_topics(scene: str, root: str | None = None) -> dict[str, str]:
    d = outputs.resolve_scene(scene, root)
    row = outputs._robot_row(d)
    if not row["ok"]:
        raise OutputsError(f"robot.json is not usable: {row['problem']} ({row['hint'] or 'run agentic-sim-world-gen add-robot'})")
    topics = row.get("topics")
    if not isinstance(topics, dict) or not topics:
        raise OutputsError("robot.json has no topics")
    return {k: v for k, v in topics.items() if k not in SUBSCRIBED_BY_ROBOT and isinstance(v, str)}


def is_latched(topic: str) -> bool:
    """True for topics published once with TRANSIENT_LOCAL durability (/tf_static)."""
    return topic.rstrip("/").rsplit("/", 1)[-1] == "tf_static"


def check(scene: str, timeout_s: float = 5.0, root: str | None = None) -> dict[str, Any]:
    names = robot_topics(scene, root)
    timeout_s = max(0.5, min(float(timeout_s), 120.0))
    try:
        import rclpy
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data
        from rosidl_runtime_py.utilities import get_message
    except ImportError as e:
        raise OutputsError(f"rclpy is not available ({e}): source /opt/ros/<distro>/setup.bash before starting the server") from None

    ctx = Context()
    rclpy.init(context=ctx)
    rows = {n: {"name": n, "topic": t, "type": None, "publishers": 0, "received": False} for n, t in names.items()}
    subs: dict[str, Any] = {}
    try:
        node = rclpy.create_node("agentic_sim_world_gen_ros_check", context=ctx, enable_rosout=False, start_parameter_services=False)
        ex = SingleThreadedExecutor(context=ctx)
        ex.add_node(node)
        deadline = time.monotonic() + timeout_s
        while True:
            for n, row in rows.items():
                infos = node.get_publishers_info_by_topic(row["topic"])
                row["publishers"] = len(infos)
                if n not in subs and infos:
                    row["type"] = infos[0].topic_type
                    try:
                        msg_type = get_message(row["type"])
                    except (ImportError, AttributeError, ValueError):
                        continue

                    def cb(_msg, _row=row):
                        _row["received"] = True

                    if is_latched(row["topic"]):
                        # /tf_static is published once and latched: a VOLATILE subscriber that starts late never sees it
                        qos = QoSProfile(depth=10, reliability=QoSReliabilityPolicy.RELIABLE, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
                    else:
                        qos = qos_profile_sensor_data
                    subs[n] = node.create_subscription(msg_type, row["topic"], cb, qos)
            if all(r["received"] for r in rows.values()) or time.monotonic() >= deadline:
                break
            ex.spin_once(timeout_sec=0.1)
        ex.remove_node(node)
        node.destroy_node()
    finally:
        rclpy.shutdown(context=ctx)
    out = [{k: r[k] for k in ("name", "topic", "type", "publishers", "received")} for r in rows.values()]
    return {"ok": all(r["received"] for r in out), "timeout_s": timeout_s, "topics": out}
