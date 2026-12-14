"""Open a robot layer (robot.usda from `agentic-sim-world-gen add_robot`) in Isaac Sim 6.1 (headless), play it and keep stepping,
with the ROS 2 side done by one rclpy node in this process. On exit (time up, SIGINT or SIGTERM) print one JSON:
the robot's first and last position (of its articulation root), frames, elapsed seconds, simulated seconds, RTF.

How it works: the asset's OmniGraphs and RTX LiDAR below --prim are deactivated at start (their prims are
listed in the log; OmniGraphs elsewhere, e.g. the doors, keep running). The physics-step callbacks do the rest:
  /clock                      every physics step (sim time)
  /odom, /tf (odom->base_link) robot.json "odom_hz", pose relative to the start pose
  /tf_static (base_link->base_scan) once, transient local
  /scan                       robot.json "lidar": PhysX raycasts (collision shapes only, the robot itself is skipped)
  /cmd_vel                    -> wheel velocity targets (differential drive from robot.json "drive")
Names, frames and rates come from robot.json next to the usd. The main loop renders at --render-hz and never runs
faster than real time.

Run with the pip Isaac Sim's Python. The bundled Jazzy libraries must be on LD_LIBRARY_PATH *before* the
process starts (the script cannot set it), and the RMW must be fastrtps:
    J=<venv>/lib/python3.12/site-packages/isaacsim/exts/isaacsim.ros2.core/jazzy/lib
    env OMNI_KIT_ACCEPT_EULA=YES RMW_IMPLEMENTATION=rmw_fastrtps_cpp LD_LIBRARY_PATH=$LD_LIBRARY_PATH:$J \
        ROS_DOMAIN_ID=45 FASTDDS_BUILTIN_TRANSPORTS=UDPv4 \
        <venv>/bin/python scripts/isaac/ros_run.py out/study/robot.usda --seconds 300 --out out/study/ros_run.json
Do not set ROS_DISTRO (the bundled libraries are used). Do not set ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST: with it
a ros:jazzy container on the same host saw the topics but received no data.
--seconds 0 runs until SIGINT/SIGTERM.

Exit code: 0 ok, 1 stage/robot problem (also a robot.json without the keys this script needs: run add-robot again),
2 the ros2 bridge or rclpy did not load (usually the env above is missing).
Verified on Isaac Sim 6.1.0 (pip, RTX 2080 Ti).
"""

from __future__ import annotations

import argparse
import json
import math
import signal
import sys
import time
from pathlib import Path

import numpy as np

TOPIC_KEYS = ("clock", "tf", "tf_static", "scan", "odom", "cmd_vel")
FRAME_KEYS = ("odom", "base_link", "base_scan")
DRIVE_KEYS = ("left_joint", "right_joint", "wheel_radius", "wheel_separation")
LIDAR_KEYS = ("rays", "range_min", "range_max", "hz", "intensity")


def load_robot(usd_path: str | Path) -> dict:
    """robot.json next to `usd_path`. ValueError (saying what to do) if it is missing or lacks a key used here."""
    path = Path(usd_path).resolve().parent / "robot.json"
    if not path.is_file():
        raise ValueError(f"{path} not found: run add-robot again")
    robot = json.loads(path.read_text())
    missing = []
    for section, keys in (("topics", TOPIC_KEYS), ("frames", FRAME_KEYS), ("drive", DRIVE_KEYS), ("lidar", LIDAR_KEYS)):
        got = robot.get(section)
        if not isinstance(got, dict):
            missing.append(section)
            continue
        missing += [f"{section}.{k}" for k in keys if k not in got]
    if "odom_hz" not in robot:
        missing.append("odom_hz")
    if missing:
        raise ValueError(f"{path} lacks {', '.join(missing)}: run add-robot again")
    return robot


def wheel_targets(v: float, w: float, radius: float, sep: float) -> tuple[float, float]:
    """(left, right) wheel angular velocity [rad/s] for forward speed v [m/s] and yaw rate w [rad/s]."""
    return (v - w * sep / 2) / radius, (v + w * sep / 2) / radius


def _wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


def rel_pose(p0: tuple[float, float, float], pos, yaw: float) -> tuple[float, float, float]:
    """(x, y, yaw) of the pose (pos[0], pos[1], yaw) in the frame of p0 = (x0, y0, yaw0)."""
    x0, y0, a0 = p0
    c, s = math.cos(-a0), math.sin(-a0)
    dx, dy = pos[0] - x0, pos[1] - y0
    return c * dx - s * dy, s * dx + c * dy, _wrap(yaw - a0)


def stamp(t: float) -> tuple[int, int]:
    """(sec, nanosec) of t [s], nanosec always below 1e9."""
    sec = int(math.floor(t))
    nsec = int(round((t - sec) * 1e9))
    if nsec >= 1_000_000_000:
        sec, nsec = sec + 1, nsec - 1_000_000_000
    return sec, nsec


def is_self_hit(body: str, root_path: str) -> bool:
    """True if the rigid body at path `body` is the robot (`root_path`) or below it; a sibling such as /World/Robot2 is not."""
    return body == root_path or body.startswith(root_path.rstrip("/") + "/")


def odom_twist(prev: tuple[float, float, float], cur: tuple[float, float, float], dt: float) -> tuple[float, float]:
    """(v, w): forward speed [m/s] and yaw rate [rad/s] from two odom poses (x, y, yaw) dt seconds apart."""
    dx, dy = cur[0] - prev[0], cur[1] - prev[1]
    v = (math.cos(cur[2]) * dx + math.sin(cur[2]) * dy) / dt
    return v, _wrap(cur[2] - prev[2]) / dt


def every(physics_hz: float, hz: float) -> int:
    """Physics steps per output at `hz` (at least 1)."""
    return max(1, round(physics_hz / hz))


def ray_dirs(n: int) -> np.ndarray:
    """(n, 3) unit vectors in the scan frame: angle i * 2pi / n from +X, counter-clockwise, in the XY plane."""
    ang = np.arange(n) * (2 * math.pi / n)
    return np.stack([np.cos(ang), np.sin(ang), np.zeros(n)], 1)


def clip_ranges(d, rmin: float, rmax: float) -> np.ndarray:
    """Distances outside [rmin, rmax] become inf."""
    d = np.asarray(d, float)
    return np.where((d >= rmin) & (d <= rmax), d, math.inf)


def scan_intensities(ranges, rmin: float, rmax: float, value: float) -> np.ndarray:
    """Per-ray intensity: `value` for hit points inside [rmin, rmax], 0.0 for the others (non-finite or outside)."""
    r = np.asarray(ranges, float)
    return np.where(np.isfinite(r) & (r >= rmin) & (r <= rmax), float(value), 0.0)


def quat_to_rot(w: float, x: float, y: float, z: float) -> np.ndarray:
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                     [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                     [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("usd", help="robot.usda")
    ap.add_argument("--seconds", type=float, default=0, help="wall-clock seconds to run (0 = until SIGINT/SIGTERM)")
    ap.add_argument("--out", help="also write the JSON here")
    ap.add_argument("--prim", default="/World/Robot", help="robot prim whose position is reported")
    ap.add_argument("--render-hz", type=float, default=30, help="main loop (render) rate; 0 = every physics step")
    args = ap.parse_args()

    stop = False

    def _on_signal(signum, frame) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    from isaacsim import SimulationApp

    app = SimulationApp({"headless": True, "width": 640, "height": 480})

    # Kit may install its own handlers at startup: take the signals back
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    result: dict = {"usd": args.usd, "prim": args.prim, "start": None, "end": None, "frames": 0, "seconds": 0.0}
    cleanup: list = []

    def finish(code: int, error: str | None = None) -> None:
        if error:
            result["error"] = error
        for fn in cleanup:
            try:
                fn()
            except Exception as e:  # keep going: the JSON matters most
                print(f"cleanup failed: {e}", file=sys.stderr, flush=True)
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
        print(text, flush=True)
        if args.out:
            with open(args.out, "w") as f:
                f.write(text + "\n")
        app.close()
        sys.exit(code)

    from isaacsim.core.utils.extensions import enable_extension

    enable_extension("isaacsim.ros2.bridge")
    for _ in range(10):
        app.update()
    import omni.kit.app

    env_hint = (
        "check RMW_IMPLEMENTATION=rmw_fastrtps_cpp and that "
        "LD_LIBRARY_PATH has <venv>/lib/python3.12/site-packages/isaacsim/exts/isaacsim.ros2.core/jazzy/lib "
        "(set before launch)"
    )
    if not omni.kit.app.get_app().get_extension_manager().is_extension_enabled("isaacsim.ros2.bridge"):
        finish(2, f"isaacsim.ros2.bridge did not enable: {env_hint}")
    try:
        import rclpy
        from builtin_interfaces.msg import Time
        from geometry_msgs.msg import TransformStamped, Twist
        from nav_msgs.msg import Odometry
        from rclpy.node import Node
        from rclpy.qos import DurabilityPolicy, QoSProfile
        from rclpy.signals import SignalHandlerOptions
        from rosgraph_msgs.msg import Clock
        from sensor_msgs.msg import LaserScan
        from tf2_msgs.msg import TFMessage
    except ImportError as e:
        finish(2, f"rclpy did not import ({e}): {env_hint}")

    import carb
    import omni.timeline
    import omni.usd
    from pxr import Usd, UsdGeom, UsdPhysics

    try:
        robot = load_robot(args.usd)
    except ValueError as e:
        finish(1, str(e))

    ctx = omni.usd.get_context()
    opened = ctx.open_stage(args.usd)
    ok, err = opened if isinstance(opened, tuple) else (opened, "")  # 6.1 returns a bool
    if not ok:
        finish(1, f"cannot open {args.usd}: {err}")
    for _ in range(10):
        app.update()
    while ctx.get_stage_loading_status()[2] > 0:  # files still loading
        app.update()
    stage = ctx.get_stage()
    prim = stage.GetPrimAtPath(args.prim)
    if not prim.IsValid():
        finish(1, f"prim {args.prim} not found in {args.usd}")

    # The reference root (--prim) stays where it was placed: PhysX moves the links below it. Report the
    # articulation root (the robot body) when there is one.
    tracked = next((p for p in Usd.PrimRange(prim) if p.HasAPI(UsdPhysics.ArticulationRootAPI)), prim)
    result["tracked"] = str(tracked.GetPath())

    def position() -> list[float]:
        m = UsdGeom.XformCache(Usd.TimeCode.Default()).GetLocalToWorldTransform(tracked)
        return [round(v, 4) for v in m.ExtractTranslation()]

    # Deactivate the asset's own ROS graphs and RTX LiDAR, below the robot only (the doors' graphs stay).
    off = [p for p in Usd.PrimRange(prim) if p.GetTypeName() in ("OmniGraph", "OmniLidar")]
    for p in off:
        p.SetActive(False)
    print("ros_run: deactivated", [str(p.GetPath()) for p in off], flush=True)

    frames = robot["frames"]
    base_prim = next((p for p in Usd.PrimRange(prim) if p.GetName() == frames["base_link"]), None)
    scan_prim = next((p for p in Usd.PrimRange(prim) if p.GetName() == frames["base_scan"]), None)
    if base_prim is None or scan_prim is None:
        finish(1, f"{frames['base_link']} or {frames['base_scan']} not found below {args.prim}")
    xc = UsdGeom.XformCache()
    rel = xc.GetLocalToWorldTransform(scan_prim) * xc.GetLocalToWorldTransform(base_prim).GetInverse()
    scan_off = np.array(rel.ExtractTranslation(), float)  # base_scan in base_link
    qr = rel.ExtractRotationQuat()
    scan_q = (qr.GetReal(), *qr.GetImaginary())  # w, x, y, z
    scan_rot = quat_to_rot(*scan_q)

    physics_hz = 60.0
    for p in stage.Traverse():
        if p.IsA(UsdPhysics.Scene):
            a = p.GetAttribute("physxScene:timeStepsPerSecond")
            if a and a.Get():
                physics_hz = float(a.Get())
    if args.render_hz > 0:
        from isaacsim.core.rendering_manager import RenderingManager

        RenderingManager.set_dt(1.0 / args.render_hz)
        carb.settings.get_settings().set_int("/persistent/simulation/minFrameRate", 1)

    result["start"] = position()
    omni.timeline.get_timeline_interface().play()
    app.update()

    from isaacsim.core.experimental.prims import Articulation
    from isaacsim.core.simulation_manager import SimulationEvent, SimulationManager
    from omni.physx import get_physx_scene_query_interface

    drive, lidar, topics = robot["drive"], robot["lidar"], robot["topics"]
    art = Articulation(str(tracked.GetPath()))
    dof = list(art.dof_names)
    if drive["left_joint"] not in dof or drive["right_joint"] not in dof:
        finish(1, f"joints {drive['left_joint']} / {drive['right_joint']} not in {dof}")
    iL, iR = dof.index(drive["left_joint"]), dof.index(drive["right_joint"])
    radius, sep = float(drive["wheel_radius"]), float(drive["wheel_separation"])

    # Signals are handled by _on_signal only; rclpy's own handler would shut the context down asynchronously,
    # under the physics callbacks. The one rclpy.shutdown() is in cleanup.
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    node = Node("agentic_sim_world_gen_isaac")
    cleanup.append(node.destroy_node)
    cleanup.append(rclpy.shutdown)
    pub_clock = node.create_publisher(Clock, topics["clock"], 10)
    pub_odom = node.create_publisher(Odometry, topics["odom"], 10)
    pub_scan = node.create_publisher(LaserScan, topics["scan"], 10)
    pub_tf = node.create_publisher(TFMessage, topics["tf"], 100)
    pub_tfs = node.create_publisher(TFMessage, topics["tf_static"], QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
    cmd = {"v": 0.0, "w": 0.0}

    def _on_cmd(m) -> None:
        cmd["v"], cmd["w"] = m.linear.x, m.angular.z

    node.create_subscription(Twist, topics["cmd_vel"], _on_cmd, 10)

    def to_time(t: float):
        sec, nsec = stamp(t)
        return Time(sec=sec, nanosec=nsec)

    ts = TransformStamped()
    ts.header.frame_id, ts.child_frame_id = frames["base_link"], frames["base_scan"]
    ts.transform.translation.x, ts.transform.translation.y, ts.transform.translation.z = map(float, scan_off)
    ts.transform.rotation.w, ts.transform.rotation.x = float(scan_q[0]), float(scan_q[1])
    ts.transform.rotation.y, ts.transform.rotation.z = float(scan_q[2]), float(scan_q[3])
    pub_tfs.publish(TFMessage(transforms=[ts]))

    n, rmin, rmax = int(lidar["rays"]), float(lidar["range_min"]), float(lidar["range_max"])
    local = ray_dirs(n) @ scan_rot.T  # rays in base_link
    sq = get_physx_scene_query_interface()
    root_path = args.prim.rstrip("/")
    scan_every, odom_every = every(physics_hz, float(lidar["hz"])), every(physics_hz, float(robot["odom_hz"]))
    st = {"t": 0.0, "k": 0, "p0": None, "prev": None, "scan_s": 0.0, "nscan": 0}

    def on_pre(dt, _ctx) -> None:
        if stop:
            return
        rclpy.spin_once(node, timeout_sec=0)
        wl, wr = wheel_targets(cmd["v"], cmd["w"], radius, sep)
        tg = [[0.0] * len(dof)]
        tg[0][iL], tg[0][iR] = wl, wr
        art.set_dof_velocity_targets(tg)

    def on_post(dt, _ctx) -> None:
        if stop:
            return
        st["t"] += dt
        st["k"] += 1
        t = st["t"]
        pub_clock.publish(Clock(clock=to_time(t)))
        pos, q = (a.numpy()[0].astype(float) for a in art.get_world_poses())  # q: w, x, y, z
        yaw = math.atan2(2 * (q[0] * q[3] + q[1] * q[2]), 1 - 2 * (q[2] ** 2 + q[3] ** 2))
        if st["p0"] is None:
            st["p0"] = (pos[0], pos[1], yaw)
        if st["k"] % odom_every == 0:
            ox, oy, oa = rel_pose(st["p0"], pos, yaw)
            pv = st["prev"]
            v = w = 0.0
            if pv:
                v, w = odom_twist(pv[:3], (ox, oy, oa), t - pv[3])
            st["prev"] = (ox, oy, oa, t)
            o = Odometry()
            o.header.stamp, o.header.frame_id, o.child_frame_id = to_time(t), frames["odom"], frames["base_link"]
            o.pose.pose.position.x, o.pose.pose.position.y = ox, oy
            o.pose.pose.orientation.z, o.pose.pose.orientation.w = math.sin(oa / 2), math.cos(oa / 2)
            o.twist.twist.linear.x, o.twist.twist.angular.z = v, w
            pub_odom.publish(o)
            tf = TransformStamped()
            tf.header, tf.child_frame_id = o.header, frames["base_link"]
            tf.transform.translation.x, tf.transform.translation.y = ox, oy
            tf.transform.rotation = o.pose.pose.orientation
            pub_tf.publish(TFMessage(transforms=[tf]))
        if st["k"] % scan_every == 0:
            c0 = time.perf_counter()
            rot = quat_to_rot(*q)
            org = pos + rot @ scan_off
            dirs = local @ rot.T
            o3 = (float(org[0]), float(org[1]), float(org[2]))
            dist = np.full(n, math.inf)
            for i in range(n):
                best = [math.inf]

                def hit(h, best=best) -> bool:
                    if not is_self_hit(h.rigid_body, root_path) and h.distance < best[0]:
                        best[0] = h.distance
                    return True

                d = dirs[i]
                sq.raycast_all(o3, (float(d[0]), float(d[1]), float(d[2])), rmax, hit)
                dist[i] = best[0]
            m = LaserScan()
            m.header.stamp, m.header.frame_id = to_time(t), frames["base_scan"]
            m.angle_min, m.angle_max, m.angle_increment = 0.0, 2 * math.pi * (n - 1) / n, 2 * math.pi / n
            m.scan_time, m.range_min, m.range_max = 1.0 / float(lidar["hz"]), rmin, rmax
            rng = clip_ranges(dist, rmin, rmax)
            m.ranges = rng.astype(np.float32).tolist()
            m.intensities = scan_intensities(rng, rmin, rmax, float(lidar["intensity"])).astype(np.float32).tolist()
            pub_scan.publish(m)
            st["scan_s"] += time.perf_counter() - c0
            st["nscan"] += 1

    cbs = [SimulationManager.register_callback(on_pre, SimulationEvent.PHYSICS_PRE_STEP),
           SimulationManager.register_callback(on_post, SimulationEvent.PHYSICS_POST_STEP)]
    cleanup.insert(0, lambda: [SimulationManager.deregister_callback(c) for c in cbs])

    t0 = time.time()
    while not stop and (args.seconds <= 0 or time.time() - t0 < args.seconds):
        if not stop:
            rclpy.spin_once(node, timeout_sec=0)
        app.update()
        result["frames"] += 1
        ahead = st["t"] - (time.time() - t0)  # never faster than real time
        if ahead > 0:
            time.sleep(ahead)
    wall = time.time() - t0
    result["seconds"] = round(wall, 2)
    result["end"] = position()
    result["stopped_by_signal"] = stop
    result["sim"] = round(st["t"], 2)
    result["rtf"] = round(st["t"] / max(wall, 1e-6), 3)
    result["render_hz"] = args.render_hz
    result["scan_ms"] = round(st["scan_s"] * 1e3 / max(st["nscan"], 1), 2)
    finish(0)


if __name__ == "__main__":
    main()
