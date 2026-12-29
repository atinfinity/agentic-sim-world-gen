"""Check that the robot's topics (ros/robot.json) actually deliver a message and that they make sense, with rclpy.

Uses a private rclpy Context and a short-lived node, so it does not touch any global rclpy state of the
server process. A topic can be listed with publishers and still deliver no data (a known failure), so
`received` means a message arrived within the timeout. What the messages say is judged in diagnose.py, without ROS.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any

from . import diagnose, outputs
from .nav2_client import TRUTH_TOPIC
from .outputs import OutputsError

# Topics the robot subscribes to rather than publishes.
SUBSCRIBED_BY_ROBOT = ("cmd_vel", "joint_command", "lift_command")
READ = ("clock", "tf", "tf_static", "scan")  # their content is looked at; one message is enough of the others
WATCH_S = 1.5  # wall seconds of /clock before a result without a problem is final
JUDGE_S = 0.7  # of listening between two judgements: more than FRESH_S, so a /clock that stopped during the first one shows
EXTRA_S = 2.0  # beyond timeout_s, when /clock has just gone silent: until it is known whether it stopped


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


def _sec(stamp: Any) -> float:
    return stamp.sec + stamp.nanosec * 1e-9


def record(seen: diagnose.Seen, name: str, msg: Any, wall: float) -> None:
    """Keep what diagnose() needs of a message of robot.json's topic `name`."""
    if name == "clock":
        seen.clock.append((wall, _sec(msg.clock)))
    elif name in ("tf", "tf_static"):
        for t in msg.transforms:
            v, q, parent = t.transform.translation, t.transform.rotation, t.header.frame_id
            xyz, quat = (v.x, v.y, v.z), (q.w, q.x, q.y, q.z)
            if name == "tf":
                seen.tf.setdefault(t.child_frame_id, deque(maxlen=300)).append((_sec(t.header.stamp), parent, xyz, quat))
            else:
                seen.tf_static[t.child_frame_id] = (parent, xyz, quat)
    elif name == "scan":
        seen.scans[:-2] = []
        seen.scans.append({"frame": msg.header.frame_id, "stamp": _sec(msg.header.stamp), "ranges": list(msg.ranges),
                           **{k: getattr(msg, k) for k in ("angle_min", "angle_increment", "range_min", "range_max")}})


def record_truth(seen: diagnose.Seen, msg: Any) -> None:
    """Keep a message of /ground_truth/odom, the true odom -> base_link."""
    p, q = msg.pose.pose.position, msg.pose.pose.orientation
    seen.truth.append((_sec(msg.header.stamp), msg.header.frame_id, (p.x, p.y, p.z), (q.w, q.x, q.y, q.z)))


def check(scene: str, timeout_s: float = 5.0, root: str | None = None) -> dict[str, Any]:
    names = robot_topics(scene, root)
    folder = outputs.resolve_scene(scene, root)
    robot, map_yaml, grid, no_map = outputs._load(folder / "ros" / "robot.json"), folder / outputs.NAV_DIR / "map.yaml", None, None
    if map_yaml.is_file():
        try:
            grid = diagnose.read_map(map_yaml)
        except OutputsError as e:
            no_map = str(e)
    stale_usd = outputs.usd_stale(folder)
    timeout_s = max(0.5, min(float(timeout_s), 120.0))
    try:
        import rclpy
        from nav_msgs.msg import Odometry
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
    seen, found, judged, extra = diagnose.Seen(rows=list(rows.values())), None, 0.0, None
    busy = 0.0  # seconds spent in diagnose(), which can be slow: no message is read meanwhile, so they do not count

    def wall() -> float:
        return time.monotonic() - busy

    try:
        node = rclpy.create_node("agentic_sim_world_gen_ros_check", context=ctx, enable_rosout=False, start_parameter_services=False)
        ex = SingleThreadedExecutor(context=ctx)
        ex.add_node(node)
        node.create_subscription(Odometry, TRUTH_TOPIC, lambda m: record_truth(seen, m), qos_profile_sensor_data)
        deadline = time.monotonic() + timeout_s
        while True:
            for n, row in rows.items():
                infos = node.get_publishers_info_by_topic(row["topic"])
                row["publishers"] = len(infos)
                if n not in subs and infos:
                    types, want = [i.topic_type for i in infos], diagnose.TYPES.get(n)
                    row["type"] = want if want in types else types[0]
                    if want and row["type"] != want:  # diagnose() reports it; the right one may still come
                        continue
                    try:
                        msg_type = get_message(row["type"])
                    except (ImportError, AttributeError, ValueError):
                        continue

                    def cb(msg, _row=row):
                        _row["received"] = True
                        record(seen, _row["name"], msg, wall())

                    if is_latched(row["topic"]):
                        # /tf_static is published once and latched: a VOLATILE subscriber that starts late never sees it
                        qos = QoSProfile(depth=10, reliability=QoSReliabilityPolicy.RELIABLE, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
                    elif n == "tf":  # several nodes send it at a high rate
                        qos = QoSProfile(depth=100, reliability=QoSReliabilityPolicy.BEST_EFFORT)
                    else:
                        qos = qos_profile_sensor_data
                    subs[n] = node.create_subscription(msg_type, row["topic"], cb, qos)
                elif row["received"] and n not in READ and subs.get(n):  # camera images take most of the time
                    node.destroy_subscription(subs[n])
                    subs[n] = None
            until = time.monotonic() + 0.1
            while (left := until - time.monotonic()) > 0:
                ex.spin_once(timeout_sec=left)
            now = seen.wall = wall()
            late = time.monotonic() >= deadline and now - judged >= JUDGE_S
            if late and diagnose.undecided(seen):
                extra = extra or now + EXTRA_S
                late = now >= extra
            watched = "clock" not in rows or (
                seen.clock and now - seen.clock[0][0] >= WATCH_S and now - seen.clock[-1][0] <= diagnose.FRESH_S)
            if late or (all(r["received"] for r in rows.values()) and watched and now - judged >= JUDGE_S):
                seen.nodes, judged, began = node.get_node_names(), now, time.monotonic()
                found = diagnose.diagnose(seen, robot, grid, stale_usd, no_map)
                busy += time.monotonic() - began
                if late or not found["problems"]:  # a problem has until the deadline to go away
                    break
        ex.remove_node(node)
        node.destroy_node()
    finally:
        rclpy.shutdown(context=ctx)
    out = [{k: r[k] for k in ("name", "topic", "type", "publishers", "received")} for r in rows.values()]
    ok = all(r["received"] for r in out) and not found["problems"]
    return {"ok": ok, "timeout_s": timeout_s, "topics": out, **found}
