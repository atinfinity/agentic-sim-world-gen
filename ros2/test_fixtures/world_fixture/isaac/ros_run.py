"""Open a robot layer (robot.usda from `agentic-sim-world-gen add_robot`) in Isaac Sim 6.1 (headless), play it and keep stepping,
with the ROS 2 side done by one rclpy node in this process. On exit (time up, SIGINT or SIGTERM) print one JSON:
the robot's first and last position (of its articulation root; base_link of a robot that slides, the chassis of iw.hub), frames, elapsed seconds, simulated seconds, RTF.

How it works: the asset's OmniGraphs and RTX LiDAR below --prim are deactivated at start (their prims are
listed in the log; OmniGraphs elsewhere, e.g. the doors, keep running). The physics-step callbacks do the rest:
  /clock                      every physics step (sim time)
  /odom, /tf (odom->base_link) robot.json "odom_hz", pose relative to the start pose
  /tf_static (base_link->base_scan) once, transient local
  /scan                       robot.json "lidar": PhysX raycasts (collision shapes only, the robot itself is skipped).
                              --optics: rays pass through glass and bounce off mirrors
  /cmd_vel                    -> wheel velocity targets (differential drive from robot.json "drive"); a zero
                              already set is not written again, so the idle robot can sleep and does not creep.
                              A robot whose "drive" has x_joint, y_joint and yaw_joint slides over the floor on them
                              (Ridgeback): linear.y works too, and its height stays the one it was placed at
With robot.json "arm" the arm and its gripper are driven like a real one's, e.g. by MoveIt through ros2_control:
  /joint_states               sensor_msgs/JointState, every physics step: the arm's joints and the fingers
  /joint_command              sensor_msgs/JointState -> position targets of the joints it names (JointDrives); others stay.
                              With a header.stamp ahead of /clock they get there at that time, evenly
  /tf_static                  also base_link -> the arm's base link (the other links: robot_state_publisher)
With robot.json "lift" (iw.hub) the lift that raises a cart is moved up and down:
  /lift/command               std_msgs/Float32: how high [m], from 0 (down) to lift.max; it moves at lift.speed
  /lift/position              std_msgs/Float32, 10 Hz of sim time: how high it is [m]
  What stands on the raised lift is not in /scan, as a real AGV masks the legs of the cart it carries.
With robot.json "camera" (add-robot --camera) the main loop also publishes, after each render, at camera.hz
of sim time (Replicator annotators rgb and distance_to_image_plane on a render product of camera.prim):
  /camera/image_raw (rgb8), /camera/depth/image_raw (32FC1, m), /camera/camera_info, /camera/depth/camera_info
  frame camera_optical_frame; /tf_static gets base_link -> camera_link -> camera_optical_frame. The annotators
  return the scene as it was RENDER_LAG main-loop updates ago, and the stamp is the sim time of that update.
Every automatic door of the scene (style auto_sliding) opens by itself: when its sensor touches something, and when a
robot is within --door-range of the doorway. The sensor reaches 1 m by default, but Nav2 marks what the LiDAR sees within
2.5 m: it would take the shut door for a wall and give up before the sensor opens it. <id> is its prim name (entry-1 -> entry_1):
  /doors/<id>/open            std_srvs/SetBool: true holds it open, false holds it shut, whatever is near
  /doors/<id>/auto            std_srvs/Trigger: opens by itself again
  /doors/<id>/position        std_msgs/Float32, 10 Hz of sim time: 0 shut .. 1 open, of the panel that is open less
In a building (agentic-sim-world-gen building) a door's <id> starts with its floor (F1_entry_1), and for every elevator:
  /elevators/<id>/<floor>/call std_srvs/Trigger: the car goes there and opens its door (which stays open until the next
                              call). It waits while something is in the doorway; refused while it moves elsewhere
  /elevators/<id>/status      std_msgs/String, 10 Hz of sim time, JSON: floor, target, phase (idle, closing, moving,
                              opening, open), door (0 shut .. 1 open), robot_floor, robot_in_car
With --people N, N people (omni.anim.behavior characters) walk between random points of the navmesh, which a scene has
when its spec says "actors": true. Each has a capsule collider of its own, so /scan sees them:
  /people/poses               geometry_msgs/PoseArray in map, 10 Hz of sim time: where they are and look
--people-seed picks the points: person k goes to the same ones whatever N is, but not at the same time in every run.
The characters are downloaded (needs the internet).
To see what navigation bears, the sensors can be made worse (made-up errors, not those of a real sensor):
  --scan-drop P               every ray of /scan is lost with probability P in every scan: inf, as if it hit nothing
  --odom-drift D              /odom and /tf measure every distance and every turn by the share D wrong, and veer D rad per
                              metre driven (OdomDrift); /reset_pose starts it anew
  --sensor-seed S             which rays, and which way the odometry is wrong
  /ground_truth/odom          with either of them: what /odom says without --odom-drift
With more robots (add-robot --also; robot.json "others") each further one has the same topics under its name, /tf
and /tf_static too, with the same frame names: /robot2/scan, /robot2/odom, /robot2/tf, /robot2/cmd_vel, /robot2/reset_pose
... /clock is one for all; the camera's topics are the first robot's only. The robots see each other in /scan.
With --simulation-interfaces the standard simulation_interfaces services of Isaac Sim's own extension
isaacsim.ros2.sim_control are there too (/load_world, /spawn_entity, /reset_simulation, /set_simulation_state, ...), except
that sim_control() replaces what does not fit an agentic-sim-world-gen scene: a world is one of the scenes in the folder the open scene is
in, and is set up like the first one; a reset and a stop open the scene again, so the topics start anew with it; what can be
added is limited to Isaac Sim's assets and the scene's own.
--cpu puts PhysX on the CPU: on the GPU (Isaac Sim 6.1) a cabinet door that was set shut stood where it had been before as
soon as the hand touched it, and slipped out of the fingers. A deformable body needs the GPU.
Names, frames and rates come from robot.json next to the usd (the prims of base_link and base_scan are found by
name below --prim, through robot.json "frame_prims" when the asset names them otherwise). The main loop renders at
--render-hz and never runs faster than real time.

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
2 the ros2 bridge or rclpy did not load (usually the env above is missing), 3 the physics stopped: the timeline was
stopped (PhysX does that itself after some errors on the GPU), it plays but the sim time stands still, or app.update()
did not return for --hang-seconds. A paused timeline is fine.
Verified on Isaac Sim 6.1.0 (pip, RTX 2080 Ti).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import random
import re
import signal
import sys
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import numpy as np

PUT_UP = 0.01  # [m] add-robot puts a robot this far above the floor. One on wheels comes down, one that slides stays there
TOPIC_KEYS = ("clock", "tf", "tf_static", "scan", "odom", "cmd_vel")
FRAME_KEYS = ("odom", "base_link", "base_scan")
DRIVE_KEYS = ("left_joint", "right_joint", "wheel_radius", "wheel_separation")
SLIDE_KEYS = ("x_joint", "y_joint", "yaw_joint")  # the drive of a robot that slides over the floor
ARM_KEYS = ("base", "joints", "home", "fingers", "open", "grip_force")
LIFT_KEYS = ("joint", "max", "speed", "plate")
LIDAR_KEYS = ("rays", "range_min", "range_max", "hz", "intensity")
SLIDE_DAMPING = (1e5, 1e5, 1e6)  # [N s/m, N s/m, N m s/rad] of the base joints: 100 N push such a robot 1 mm/s
FINGER_GAINS = (1e4, 200.0)  # stiffness [N/m], damping [N s/m]; "grip_force" [N] of robot.json is the limit
SOLVER_ITERATIONS = 64  # position iterations of the robot; the PhysX default is 32


def load_robot(usd_path: str | Path) -> dict:
    """robot.json next to `usd_path`. ValueError (saying what to do) if it is missing or lacks a key used here."""
    path = Path(usd_path).resolve().parent / "robot.json"
    if not path.is_file():
        raise ValueError(f"{path} not found: run add-robot again")
    robot = json.loads(path.read_text())
    missing = []
    sections = [("topics", TOPIC_KEYS), ("frames", FRAME_KEYS), ("drive", SLIDE_KEYS if slides(robot) else DRIVE_KEYS), ("lidar", LIDAR_KEYS)]
    if "arm" in robot:
        sections += [("arm", ARM_KEYS), ("topics", ("joint_states", "joint_command"))]
    if "lift" in robot:
        sections += [("lift", LIFT_KEYS), ("topics", ("lift_command", "lift_position"))]
    for section, keys in sections:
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


def slides(robot: dict) -> bool:
    """True for a robot on three base joints (x, y, yaw) instead of wheels (robot.json "drive")."""
    drive = robot.get("drive")
    return isinstance(drive, dict) and "x_joint" in drive


def frame_prim_name(robot: dict, key: str) -> str:
    """The prim below the robot that frame `key` (a FRAME_KEYS entry) sits on: robot.json "frame_prims" maps a frame
    name to a path relative to the robot prim (Nova Carter: front_2d_lidar is chassis_link/sensors/front_RPLidar);
    without an entry it is the frame's name, the first prim of that name below the robot."""
    frame = robot["frames"][key]
    return (robot.get("frame_prims") or {}).get(frame, frame)


def frame_prim(stage, prim, name: str):
    """The prim that frame_prim_name() names, below the robot's prim, or None."""
    if "/" in name:  # a path relative to the robot prim
        return stage.GetPrimAtPath(f"{prim.GetPath()}/{name}") or None
    from pxr import Usd

    return next((p for p in Usd.PrimRange(prim) if p.GetName() == name), None)


def moving_body(tracked, base_prim, sliding: bool):
    """The prim that moves with the robot; tracked: its articulation root. The root of a robot that slides is fixed to the
    world: base_link is the body that moves. Where the articulation root is no body itself (iw.hub) it stays where
    it was placed too, and it is the body that carries base_link."""
    from pxr import UsdPhysics

    if sliding:
        return base_prim
    p = tracked if tracked.HasAPI(UsdPhysics.RigidBodyAPI) else base_prim
    while p and not p.HasAPI(UsdPhysics.RigidBodyAPI):
        p = p.GetParent()
    return p or tracked


def missing_prim(stage, robot: dict, paths: list[str]) -> str | None:
    """What robot.json names and the stage does not have; `paths`: the robots' prims."""
    cam = robot.get("camera")
    if cam and not stage.GetPrimAtPath(cam["prim"]):
        return f"camera prim {cam['prim']} not found: run add-robot --camera again"
    for path in paths:
        if not (prim := stage.GetPrimAtPath(path)):
            return f"prim {path} not found"
        arm = [robot["arm"]["base"]] if robot.get("arm") else []
        for name in (frame_prim_name(robot, "base_link"), frame_prim_name(robot, "base_scan"), *arm):
            if frame_prim(stage, prim, name) is None:
                return f"prim {name} not found below {path}"
    return None


def wheel_targets(v: float, w: float, radius: float, sep: float) -> tuple[float, float]:
    """(left, right) wheel angular velocity [rad/s] for forward speed v [m/s] and yaw rate w [rad/s]."""
    return (v - w * sep / 2) / radius, (v + w * sep / 2) / radius


def slide_targets(v: float, vy: float, w: float, heading: float) -> tuple[float, float, float]:
    """Velocities of the base joints (x, y [m/s], yaw [rad/s]) for a /cmd_vel in base_link. The x and y joints lie in
    the frame the robot was placed in, `heading` [rad] is what the yaw joint has turned since."""
    c, s = math.cos(heading), math.sin(heading)
    return c * v - s * vy, s * v + c * vy, w


class JointDrives:
    """Position targets of an arm and its gripper from /joint_command.

    `names`: the arm's joints, then the fingers; `limits`: their (lower, upper); `home`: where they start.
    The two fingers are one drive in the real hand: a command for one of them is meant for both, and while they close,
    their target is never more than SQUEEZE below where they are on average. So what is between them stays in the middle,
    and they press on it with a bounded force instead of pushing it to one side.

    A command with a time ahead of now is reached at that time, by an equal part in every step. Commands come unevenly:
    without one for 3 steps the arm stands still, and then it jumps by all of them at once, for its drives are stiff.
    A hand that opens a refrigerator lost the handle of its 34 kg door by that."""

    SQUEEZE = 0.005  # [m]
    AHEAD = 1.0  # [s] a time further ahead is not one of /clock (wall time): such a command counts at once, as one without

    def __init__(self, names: list[str], fingers: list[str], limits, home: list[float]) -> None:
        self.names, self.limits = list(names), [(float(a), float(b)) for a, b in limits]
        self.fingers = [self.names.index(f) for f in fingers]
        self.home = list(home)
        self.reset()

    def reset(self) -> None:
        self.goal, self.sent, self.due = list(self.home), list(self.home), [0.0] * len(self.home)

    def command(self, names, positions, due: float = 0.0) -> list[str]:
        """Take the positions of a JointState, to be reached at sim time `due` [s]; the names it has that are not here
        (their values are not used)."""
        unknown = []
        for name, p in zip(names, positions):
            if name not in self.names:
                unknown.append(name)
            elif math.isfinite(p):
                k = self.names.index(name)
                lo, hi = self.limits[k]
                for i in self.fingers if k in self.fingers else [k]:
                    self.goal[i], self.due[i] = min(hi, max(lo, float(p))), float(due)
        return unknown

    def targets(self, now, t: float = 0.0, dt: float = 0.0) -> list[float]:
        """What to write in this step, which goes from sim time `t` to `t + dt`; `now`: the positions of the joints."""
        for i, (goal, due) in enumerate(zip(self.goal, self.due)):
            left = due - t
            self.sent[i] = self.sent[i] + (goal - self.sent[i]) * dt / left if dt < left <= self.AHEAD else goal
        out = list(self.sent)
        if self.fingers:
            mean = sum(float(now[i]) for i in self.fingers) / len(self.fingers)
            for i in self.fingers:
                out[i] = max(self.sent[i], mean - self.SQUEEZE, 0.0)
        return out


class LiftDrive:
    """Position target of a lift: it goes from where it is to `goal` at `speed` [m/s], between 0 and `top` [m]."""

    def __init__(self, top: float, speed: float) -> None:
        self.top, self.speed, self.goal, self.target = float(top), float(speed), 0.0, 0.0

    def command(self, z: float) -> None:
        if math.isfinite(z):
            self.goal = min(self.top, max(0.0, float(z)))

    def step(self, dt: float) -> bool:
        """One physics step; whether the target moved."""
        old, most = self.target, self.speed * dt
        self.target += min(most, max(-most, self.goal - self.target))
        return self.target != old


LOAD_GAP = 0.01  # [m] what is on the lift is at most this far above its plate


def lift_height(b) -> float:
    """How high the lift of robot b is [m], not how high it was told to be."""
    return float(b.art.get_dof_positions().numpy()[0][b.i_lift[0]])


def on_lift(sq, lift: dict, height: float, pos, q, own: str) -> set[str]:
    """The rigid bodies on the plate of a lift raised by `height` [m]; pos, q (w, x, y, z): the pose of base_link."""
    cx, cy, cz = lift["plate"]["centre"]
    at = np.asarray(pos, float) + quat_to_rot(*q) @ np.array([cx, cy, cz + height + LOAD_GAP / 2])
    found: set[str] = set()

    def hit(h) -> bool:
        if h.rigid_body and not is_self_hit(h.rigid_body, own):
            found.add(h.rigid_body)
        return True

    a, b = lift["plate"]["size"]
    sq.overlap_box((a / 2, b / 2, LOAD_GAP / 2), tuple(map(float, at)), (float(q[1]), float(q[2]), float(q[3]), float(q[0])), hit, False)
    return found


def _wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


def rel_pose(p0: tuple[float, float, float], pos, yaw: float) -> tuple[float, float, float]:
    """(x, y, yaw) of the pose (pos[0], pos[1], yaw) in the frame of p0 = (x0, y0, yaw0)."""
    x0, y0, a0 = p0
    c, s = math.cos(-a0), math.sin(-a0)
    dx, dy = pos[0] - x0, pos[1] - y0
    return c * dx - s * dy, s * dx + c * dy, _wrap(yaw - a0)


def apply_reset(art, w0, n_dof: int) -> None:
    """Teleport the articulation back to w0 = (positions, orientations) and zero every velocity.

    The Isaac API calls (Articulation.set_world_poses / set_velocities / set_dof_velocities /
    set_dof_velocity_targets) live only here.
    """
    art.set_world_poses(w0[0], w0[1])
    art.set_velocities([[0.0, 0.0, 0.0]], [[0.0, 0.0, 0.0]])
    art.set_dof_velocities([[0.0] * n_dof])
    art.set_dof_velocity_targets([[0.0] * n_dof])


def apply_joint_reset(art, start: list[float]) -> None:
    """The same for a robot that slides: its root is fixed to the world, so its joints go back to `start`."""
    art.set_dof_positions([start])
    art.set_dof_velocities([[0.0] * len(start)])
    art.set_dof_position_targets([start])
    art.set_dof_velocity_targets([[0.0] * len(start)])


def start_joints(root, start: dict[str, float]) -> None:
    """The joints below prim `root` start at these positions [rad or m], by name. Written before Play: PhysX would begin at the asset's own
    ones, and an arm that sticks out in them starts inside the furniture in front of it."""
    from pxr import Sdf, Usd

    for p in Usd.PrimRange(root):
        kind = {"PhysicsRevoluteJoint": "angular", "PhysicsPrismaticJoint": "linear"}.get(p.GetTypeName())
        if kind is None or p.GetName() not in start:
            continue
        v = start[p.GetName()]
        v = math.degrees(v) if kind == "angular" else v
        p.AddAppliedSchema(f"PhysicsJointStateAPI:{kind}")
        for name in (f"state:{kind}:physics:position", f"drive:{kind}:physics:targetPosition"):
            p.CreateAttribute(name, Sdf.ValueTypeNames.Float).Set(v)


RESET_WAIT_S = 0.5  # of sim time


def resets_now(bots, t: float, reach: float) -> list:
    """The robots to put back on their start poses in this step: all that asked (reset["req"]), together.

    A robot put into another one is thrown away by the solver. Robots that change places all ask, but not in the same
    step: while one that has not asked is within `reach` of a wanted start pose, wait for it, up to RESET_WAIT_S."""
    asked = [b for b in bots if b.reset["req"]]
    for b in asked:
        b.reset.setdefault("since", t)
    taken = any(math.dist(b.p0[:2], o.pos[:2]) < reach for b in asked for o in bots
                if not o.reset["req"] and b.p0 is not None and o.pos is not None)
    if taken and t - min(b.reset["since"] for b in asked) < RESET_WAIT_S:
        return []
    return asked


def tune_solver(robot_prim) -> None:
    """More solver iterations, so that the wheels come closer to their target speed.

    With PhysX's default 32 position iterations at 60 Hz a robot turns less than commanded (Nova Carter: 14 % of
    0.1 rad/s) and weaves along a Nav2 path. While the robot moves, 64 keep real time (0.87 x with a camera), 128 run
    at 0.84 x and 255 at 0.6 x. (On the CPU 255 are free in an empty room, but 20 loose objects make it 0.1 x.)
    robot_prim: the articulation root.
    """
    from pxr import Sdf

    robot_prim.AddAppliedSchema("PhysxArticulationAPI")
    a = robot_prim.CreateAttribute("physxArticulation:solverPositionIterationCount", Sdf.ValueTypeNames.Int)
    a.Set(max(SOLVER_ITERATIONS, a.Get() or 0))


def write_targets(art, targets: list[float], last: list[float] | None, wake) -> list[float]:
    """Write the wheel velocity targets [rad/s] and return them, the next call's `last`.

    Every write keeps the articulation awake, and an awake robot creeps by solver error (Nova Carter 0.9 mm/s).
    So a zero that is already set is not written again, and PhysX can put the robot to sleep. A non-zero target
    does not always wake a sleeping robot: wake() goes first.
    """
    if any(targets):
        wake()
    elif targets == last:
        return targets
    art.set_dof_velocity_targets([targets])
    return targets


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


def odom_twist(prev: tuple[float, float, float], cur: tuple[float, float, float], dt: float) -> tuple[float, float, float]:
    """(v, vy, w): speed forward and to the left [m/s] and yaw rate [rad/s] from two odom poses (x, y, yaw) dt seconds apart."""
    dx, dy = cur[0] - prev[0], cur[1] - prev[1]
    c, s = math.cos(cur[2]), math.sin(cur[2])
    return (c * dx + s * dy) / dt, (c * dy - s * dx) / dt, _wrap(cur[2] - prev[2]) / dt


class OdomDrift:
    """Odometry that drifts with the way driven, not with time (--odom-drift).

    Distances are measured by the share `level` too long or too short, turns by the same share too big or too small, and
    the heading veers `level` rad per metre driven to one side. The seed picks these three directions, others after every
    reset, but the same ones for the k-th reset at every level."""

    def __init__(self, level: float, seed: int) -> None:
        self.level, self.seed, self.resets = level, seed, -1
        self.reset()

    def reset(self) -> None:
        """The next pose is a new start: it is measured right."""
        self.resets += 1
        rng = random.Random(f"{self.seed}:{self.resets}")
        self.errors = [rng.choice((-1, 1)) * self.level for _ in range(3)]
        self.true: tuple[float, float, float] | None = None
        self.pose = (0.0, 0.0, 0.0)

    def step(self, true: tuple[float, float, float]) -> tuple[float, float, float]:
        """The (x, y, yaw) that the odometry says when the robot has moved on to `true`."""
        if self.true is None:
            self.pose = true
        else:
            dx, dy, da = rel_pose(self.true, true, true[2])
            distance, turn, veer = self.errors
            extra = turn * da + veer * dx
            x, y, a = self.pose
            c, s = math.cos(a + extra / 2), math.sin(a + extra / 2)
            k = 1 + distance
            self.pose = (x + k * (c * dx - s * dy), y + k * (s * dx + c * dy), _wrap(a + da + extra))
        self.true = true
        return self.pose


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


def drop_rays(ranges: np.ndarray, share: float, rng: np.random.Generator) -> np.ndarray:
    """Every range is lost (inf) with probability `share` (--scan-drop)."""
    return np.where(rng.random(len(ranges)) < share, math.inf, ranges)


OPTICS_ATTR = "agentic_sim_world_gen:scan"  # on a collider: "glass" or "mirror", used with --optics
MAX_PASSES = 8  # panes and mirrors one ray may meet


def trace(org, d, rmax: float, cast, kind, seen_deg: float) -> float:
    """Length [m] of the ray's path to the first surface that sends it back, inf if none within rmax. cast(org, dir,
    length, own, skip) gives the nearest hit as (distance, collider path, unit normal) or None; own is False until the
    ray has met a mirror (the robot does not see its own body, but does see its reflection), skip holds the panes the
    ray is through (PhysX reports a box again, at distance 0, for a ray that starts inside it). kind(path) is "glass",
    "mirror" or "". Glass is seen only within seen_deg of its normal and is passed otherwise; a mirror always
    reflects, so the scan shows what stands in front of it as if behind it."""
    o, d, gone, own, skip = np.asarray(org, float), np.asarray(d, float), 0.0, False, set()
    for _ in range(MAX_PASSES + 1):
        h = cast(o, d, rmax - gone, own, skip)
        if h is None:
            return math.inf
        dist, path, nrm = h
        k, nrm = kind(path), np.asarray(nrm, float)
        facing = abs(float(d @ nrm))
        if k not in ("glass", "mirror") or (k == "glass" and dist > 0 and seen_deg > 0 and facing >= math.cos(math.radians(seen_deg))):
            return gone + dist
        o = o + d * dist
        if k == "mirror":
            d, own = d - 2 * float(d @ nrm) * nrm, True
            o, gone, skip = o + d * 1e-3, gone + 1e-3, set()  # off the surface
        else:
            skip.add(path)
        gone += dist
        if gone >= rmax:
            return math.inf
    return math.inf


def nearest_hit(sq, root_path: str, o, d, length: float, own: bool, skip: set, load=frozenset()):
    """cast() of trace() with the PhysX scene query sq: hits on the robot under root_path count only if own, those on the
    bodies `load` never."""
    best = [None]

    def hit(h) -> bool:
        if h.collision not in skip and h.rigid_body not in load and (own or not is_self_hit(h.rigid_body, root_path)) and (
                best[0] is None or h.distance < best[0][0]):
            best[0] = (h.distance, h.collision, (h.normal[0], h.normal[1], h.normal[2]))
        return True

    sq.raycast_all(tuple(map(float, o)), tuple(map(float, d)), float(length), hit)
    return best[0]


def optical(stage) -> dict[str, str]:
    """{collider path: "glass" or "mirror"} of the colliders at or below a prim with OPTICS_ATTR (the nearest one counts).
    The metal frame of a generated glass door gets colliders here: without --optics the
    pane's collider, which is as large, stands for it, and a LiDAR does see it."""
    from pxr import Usd, UsdPhysics

    out: dict[str, str] = {}
    for p in Usd.PrimRange(stage.GetPseudoRoot(), Usd.TraverseInstanceProxies()):
        v = p.GetAttribute(OPTICS_ATTR).Get() if p.HasAttribute(OPTICS_ATTR) else None
        if v is None:
            continue
        found = [q for q in Usd.PrimRange(p, Usd.TraverseInstanceProxies()) if q.HasAPI(UsdPhysics.CollisionAPI)]
        if v not in ("glass", "mirror") or not found:
            print(f"ros_run: --optics: {p.GetPath()}: {OPTICS_ATTR} = {v!r} has no effect: "
                  + ("it is not glass or mirror" if found else "no collider"), file=sys.stderr, flush=True)
        out.update({str(q.GetPath()): v for q in found})
        door = p.GetParent().GetParent()
        if v == "glass" and door and door.GetCustomDataByKey("agentic_sim_world_gen:door"):
            for f in p.GetParent().GetChildren():
                if f.GetName().startswith("Frame_") and f.IsInstanceProxy():
                    print(f"ros_run: --optics: {f.GetPath()} is in an instance and gets no collider: /scan misses this "
                          "metal frame too", file=sys.stderr, flush=True)
                elif f.GetName().startswith("Frame_"):
                    UsdPhysics.CollisionAPI.Apply(f)
    return {k: v for k, v in out.items() if v in ("glass", "mirror")}


def scan_intensities(ranges, rmin: float, rmax: float, value: float) -> np.ndarray:
    """Per-ray intensity: `value` for hit points inside [rmin, rmax], 0.0 for the others (non-finite or outside)."""
    r = np.asarray(ranges, float)
    return np.where(np.isfinite(r) & (r >= rmin) & (r <= rmax), float(value), 0.0)


def quat_to_rot(w: float, x: float, y: float, z: float) -> np.ndarray:
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                     [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                     [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


def yaw_of(q) -> float:
    """Yaw [rad] of the quaternion q = (w, x, y, z): the rotation about +Z of its heading."""
    return math.atan2(2 * (q[0] * q[3] + q[1] * q[2]), 1 - 2 * (q[2] ** 2 + q[3] ** 2))


def tilt_deg(q) -> float:
    """Angle [deg] between the body's +Z axis and world +Z for the quaternion q = (w, x, y, z) (0 when level)."""
    return math.degrees(math.acos(max(-1.0, min(1.0, 1 - 2 * (q[1] ** 2 + q[2] ** 2)))))


def quat_mul(a, b) -> tuple[float, float, float, float]:
    """a * b of quaternions (w, x, y, z): first b, then a."""
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw * bw - ax * bx - ay * by - az * bz, aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx, aw * bz + ax * by - ay * bx + az * bw)


def pose_in(link, body) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """The pose (position, w x y z) of a link in a body, from their world transforms (Gf.Matrix4d)."""
    rel = link * body.GetInverse()
    q = rel.ExtractRotationQuat()
    return np.array(rel.ExtractTranslation(), float), (q.GetReal(), *q.GetImaginary())


def link_pose(pos, q, off, off_q) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """The world pose of a link at (off, off_q) in a body at the world pose (pos, q); q: w, x, y, z."""
    return np.asarray(pos, float) + quat_to_rot(*q) @ np.asarray(off, float), quat_mul(q, off_q)


def scan_rays(pos, q, scan_off, local) -> tuple[np.ndarray, np.ndarray]:
    """(origin (3,), dirs (n, 3)) of the /scan rays in the world. Only the yaw of q is used (roll and pitch are
    ignored), as /tf and /odom are planar: origin = pos + Rz(yaw) @ scan_off, dirs = local rotated by Rz(yaw).
    `local` are the rays in base_link (ray_dirs rotated by the scan frame); with a level scan frame their z is 0."""
    a = yaw_of(q)
    c, s = math.cos(a), math.sin(a)
    rot = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return np.asarray(pos, float) + rot @ np.asarray(scan_off, float), np.asarray(local, float) @ rot.T


# camera_link (x forward, y left, z up) -> camera_optical_frame (z forward, x right, y down), as (w, x, y, z):
# rpy (-pi/2, 0, -pi/2), the usual ROS optical frame.
OPTICAL_Q = (0.5, -0.5, 0.5, -0.5)


def camera_k(width: int, height: int, hfov_deg: float) -> tuple[float, float, float, float]:
    """(fx, fy, cx, cy) [px] of a pinhole camera with square pixels and horizontal field of view hfov_deg."""
    fx = (width / 2) / math.tan(math.radians(hfov_deg) / 2)
    return fx, fx, width / 2, height / 2


def camera_info_mats(width: int, height: int, hfov_deg: float) -> tuple[list[float], list[float], list[float]]:
    """(k, r, p) of sensor_msgs/CameraInfo for the ideal camera of camera_k (no distortion, no stereo)."""
    fx, fy, cx, cy = camera_k(width, height, hfov_deg)
    k = [fx, 0.0, cx, 0.0, fy, cy, 0.0, 0.0, 1.0]
    r = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    p = [fx, 0.0, cx, 0.0, 0.0, fy, cy, 0.0, 0.0, 0.0, 1.0, 0.0]
    return k, r, p


def rgb8(rgba) -> np.ndarray:
    """(h, w, 3) uint8 C-contiguous from the rgb annotator's (h, w, 4) (or (h, w, 3)) array."""
    a = np.asarray(rgba)
    if a.dtype != np.uint8:  # float 0..1
        a = np.clip(np.rint(np.asarray(a, float) * 255.0), 0, 255).astype(np.uint8)
    return np.ascontiguousarray(a[..., :3])


def depth_32fc1(depth) -> np.ndarray:
    """(h, w) float32 [m] from distance_to_image_plane: no return (+inf) stays +inf (REP 118), any other
    non-finite or non-positive value becomes NaN."""
    d = np.asarray(depth, np.float32)
    if d.ndim == 3:
        d = d[..., 0]
    out = np.where(np.isfinite(d) & (d > 0), d, np.float32(np.nan)).astype(np.float32)
    out[np.isposinf(d)] = np.inf
    return np.ascontiguousarray(out)


def camera_link_rows(cam_rows) -> np.ndarray:
    """camera_link's axes (x forward, y left, z up) as rows, from the USD camera's axes as rows (x right, y up,
    z backward; a USD camera looks along -Z), all in the same parent frame."""
    c = np.asarray(cam_rows, float)
    c = c / np.linalg.norm(c, axis=1, keepdims=True)
    return np.stack([-c[2], -c[0], c[1]])


# The annotators' data right after app.update() shows the scene of this many updates before (measured on Isaac Sim
# 6.1.0 at --render-hz 30, robot turning at 0.8 rad/s: the depth fits the pose of 2 updates ago in 227 of 227 images).
RENDER_LAG = 2


def render_time(times, lag: int = RENDER_LAG) -> float | None:
    """The sim time the annotators' data shows; times: the sim time after each update so far (the last few are
    enough), oldest first. None while nothing that old exists."""
    return times[-1 - lag] if len(times) > lag else None


def due(t: float, last: float | None, hz: float) -> bool:
    """True if an output at `hz` is due at sim time t, the last one having gone at `last` (None: none yet).
    Counts 1/hz slots of sim time, so the mean rate is hz whatever the caller's own rate is (if not below hz)."""
    if last is None:
        return True
    eps = 1e-6
    return math.floor(t * hz + eps) > math.floor(last * hz + eps)


STALL_UPDATES, STALL_S = 300, 5.0
END_S = 10.0  # the clean-up at the end may take this long; sim_run.stop() kills after 30 s


class StallWatch:
    """Tells when the physics has stopped for good while app.update() goes on: more than STALL_UPDATES updates in a row,
    over more than STALL_S of wall time, without the sim time moving (a first update that compiles shaders for minutes
    is one). A pause does not count, a stopped timeline does: ros_run never stops it, but PhysX does after "Synchronizing
    GPU Narrowphase failed" (seen with 4 overlapping chairs, Isaac Sim 6.1)."""

    def __init__(self) -> None:
        self.t, self.n, self.since = None, 0, 0.0

    def update(self, t: float, wall: float, paused: bool) -> bool:
        """After each app.update(): t is the sim time [s], wall a wall clock [s]."""
        if t != self.t or paused:
            self.t, self.n, self.since = t, 0, wall
            return False
        self.n += 1
        return self.n > STALL_UPDATES and wall - self.since > STALL_S


class HangWatch:
    """Calls leave() from a thread of its own when no beat() came for `seconds` (0: never): an app.update() that does not
    return (seen with 8 overlapping chairs, Isaac Sim 6.1) keeps the main thread from doing anything, signal handlers
    included. leave() has to end the process, and must not touch omni, USD or rclpy. After stop() it is not called any
    more; if it is running, stop() waits, so only one of the two threads writes the result."""

    def __init__(self, seconds: float, leave) -> None:
        self.seconds, self.leave, self.on, self.lock = seconds, leave, seconds > 0, threading.Lock()
        self.thread = None

    def start(self) -> None:
        self.beat()
        if self.on and self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def beat(self) -> None:
        self.last = time.monotonic()

    def hold(self) -> None:
        """No limit until the next beat(), as before start(): another scene is loaded."""
        self.last = math.inf

    def stop(self) -> None:
        with self.lock:
            self.on = False

    def _run(self) -> None:
        while True:
            time.sleep(min(1.0, self.seconds / 4))
            with self.lock:
                if not self.on:
                    return
                if time.monotonic() - self.last > self.seconds:
                    self.leave()
                    return


DOOR_HZ = 10.0
DOOR_RANGE = 3.0  # [m] more than Nav2's obstacle_max_range (2.5), so that the door is open before Nav2 marks it


def door_constants(mode: str, travel: float) -> tuple[float, float]:
    """(open, shut): what the door's sensor graph writes to the drives when it sees something / nothing.
    The same value twice holds the door there."""
    return {"open": (travel, travel), "shut": (0.0, 0.0), "auto": (travel, 0.0)}[mode]


def door_position(moved, travel: float) -> float:
    """0 shut .. 1 open from the distance [m] each panel is from its shut position."""
    return min(max(min(moved) / travel, 0.0), 1.0)


def near_door(robot, ends, bottom: float, reach: float) -> bool:
    """The robot at (x, y, z) is within reach [m] of the doorway, whose panels' centers are the ends when shut
    (a quarter of the width from its middle). A robot on another floor, far above or below the doorway's bottom [m],
    does not count."""
    if not -1.0 <= robot[2] - bottom < 2.0:
        return False
    a, b = ([e[i] - (o[i] - e[i]) / 2 for i in (0, 1)] for e, o in (ends, ends[::-1]))  # the doorway's two sides
    ab = [b[i] - a[i] for i in (0, 1)]
    k = min(max(sum((robot[i] - a[i]) * ab[i] for i in (0, 1)) / sum(v * v for v in ab), 0.0), 1.0)
    return math.dist(robot[:2], [a[i] + k * ab[i] for i in (0, 1)]) <= reach


def door_id(path: str) -> str:
    """A door prim's name in the topics: its own, with the floor in front in a building."""
    parts = path.strip("/").split("/")
    return f"{parts[2]}_{parts[-1]}" if parts[:2] == ["World", "Floors"] else parts[-1]


DOORWAY = 0.35  # [m] depth of the box that is looked at before an elevator door shuts
CAR_ACCEL = 0.72  # [m/s2] peak of a ride: 3 m in 5 s, which a TurtleBot3 rides without sliding


def ride_seconds(dz: float) -> float:
    """Duration of a ride over dz [m] whose peak acceleration (6 dz / T^2, see ride_z) is CAR_ACCEL."""
    return math.sqrt(6 * abs(dz) / CAR_ACCEL)


def ride_z(z0: float, z1: float, t: float) -> float:
    """Height of the car t [s] after it left z0 for z1, starting and stopping smoothly."""
    u = min(max(t / ride_seconds(z1 - z0), 0.0), 1.0)
    return z0 + (z1 - z0) * u * u * (3 - 2 * u)


class ElevatorState:
    """One elevator car: which floor it is on, its height, and whether the door of that floor should be open."""

    SHUT, OPEN = 0.02, 0.98  # door position that counts as shut / open

    def __init__(self, zs: list[float], start: int = 0) -> None:
        self.zs, self.floor, self.target, self.z = list(zs), start, start, float(zs[start])
        self.phase, self.want_open, self.t = "idle", False, 0.0

    def call(self, k: int) -> tuple[bool, str]:
        if self.phase == "moving":
            return k == self.target, "coming" if k == self.target else "the car is moving; call again when it has stopped"
        self.target = k
        if k != self.floor:
            self.phase, self.want_open = "closing", False
        elif self.phase in ("idle", "closing"):
            self.phase, self.want_open = "opening", True
        return True, "opening" if k == self.floor else "coming"

    def step(self, dt: float, door: float, blocked: bool) -> None:
        """door: 0 shut .. 1 open of this floor's door; blocked: something is in its doorway."""
        if self.phase == "closing":
            self.want_open = blocked
            if not blocked and door <= self.SHUT:
                self.phase, self.t = "moving", 0.0
        elif self.phase == "moving":
            self.t += dt
            self.z = ride_z(self.zs[self.floor], self.zs[self.target], self.t)
            if self.t >= ride_seconds(self.zs[self.target] - self.zs[self.floor]):
                self.floor, self.z = self.target, float(self.zs[self.target])
                self.phase, self.want_open = "opening", True
        elif self.phase == "opening" and door >= self.OPEN:
            self.phase = "open"


def in_car(pos, center, yaw_deg: float, size, z: float, height: float) -> bool:
    """The point pos = (x, y, z) is in the car: size = (width, depth), its floor at z, yaw_deg from the door inwards."""
    a = math.radians(yaw_deg)
    dx, dy = pos[0] - center[0], pos[1] - center[1]
    u, v = math.cos(a) * dx + math.sin(a) * dy, -math.sin(a) * dx + math.cos(a) * dy
    return abs(u) <= size[1] / 2 and abs(v) <= size[0] / 2 and -0.1 <= pos[2] - z <= height


def floor_at(z: float, zs) -> int:
    """Index of the floor (rising heights zs) that something at height z is on: the highest at most 0.1 m above it."""
    return max((k for k, f in enumerate(zs) if f <= z + 0.1), default=0)


PEOPLE_HZ = 10.0
PEOPLE_ASSETS = "https://omniverse-content-staging.s3.us-west-2.amazonaws.com/Assets/Behavior/110.0/Samples/Assets"
PEOPLE_EXTENSIONS = ("omni.usd.metrics.assembler", "omni.usd.metrics.assembler.physics", "omni.anim.navigation.core",
                     "omni.anim.graph.core", "omni.anim.behavior.core")
PEOPLE_START_GAP = 1.0  # [m] a person starts at least this far from the robot and from the others
PEOPLE_STUCK_S = 3.0  # [s] who has not got PEOPLE_STUCK_M away for this long (two people in each other's way) goes elsewhere
PEOPLE_STUCK_M = 0.15
PEOPLE_WALK = 2.0  # [m] the next point is at least this far away, when there is one
PEOPLE_WAIT_S = 60.0  # of sim time for the characters to come alive


def walkable_points(closest, bounds, max_points: int = 2000) -> list[tuple[float, float, float]]:
    """The points of a grid over bounds (x0, y0, x1, y1) that are on the navmesh, of its largest connected part.
    closest(x, y) gives ((x, y, z) or None, id of the part)."""
    x0, y0, x1, y1 = bounds
    step = max(0.25, math.sqrt(max(x1 - x0, 0.0) * max(y1 - y0, 0.0) / max_points))
    parts: dict[int, list] = {}
    for i in range(int((x1 - x0) / step) + 1):
        for j in range(int((y1 - y0) / step) + 1):
            x, y = x0 + i * step, y0 + j * step
            q, part = closest(x, y)
            if q is not None and math.hypot(q[0] - x, q[1] - y) < 0.05:
                parts.setdefault(part, []).append((float(q[0]), float(q[1]), float(q[2])))
    return max(parts.values(), key=len, default=[])


def start_points(points, n: int, seed: int, robot_xy) -> list[tuple[float, float, float]]:
    """Where the n people start: PEOPLE_START_GAP from the robot and from each other. ValueError when they do not fit."""
    out: list[tuple[float, float, float]] = []
    for k in range(n):
        taken = [robot_xy, *out]
        free = [p for p in points if all(math.dist(p[:2], t[:2]) >= PEOPLE_START_GAP for t in taken)]
        if not free:
            raise ValueError(f"no room for {n} people: only {k} fit {PEOPLE_START_GAP:g} m apart")
        out.append(random.Random(f"{seed}:{k}:start").choice(free))
    return out


def stands_still(p: dict, t: float, at: tuple[float, float]) -> bool:
    """True once person p has stayed within PEOPLE_STUCK_M for PEOPLE_STUCK_S; the clock starts again after that."""
    if p.get("held") is None or math.dist(p["held"], at) > PEOPLE_STUCK_M:
        p["held"], p["held_t"] = at, t
    if t - p["held_t"] < PEOPLE_STUCK_S:
        return False
    p["held_t"] = t
    return True


def walk(points, seed: int, k: int):
    """The points person k goes to, without end: each PEOPLE_WALK from the one before (else the farthest one)."""
    rng, at = random.Random(f"{seed}:{k}"), None
    while True:
        far = points if at is None else [p for p in points if math.dist(p[:2], at[:2]) >= PEOPLE_WALK]
        at = rng.choice(far) if far else max(points, key=lambda p: math.dist(p[:2], at[:2]))
        yield at


# simulation_interfaces. What a client sends is not trusted: a world is looked up in sim_worlds(), never opened as a
# path, and what it adds has to pass asset_uri().
SCENE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # as /generate_world has it (agentic_sim_world_gen_ros/generate.py)
ENTITY_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ASSET_PATH = re.compile(r"[A-Za-z0-9_./ -]+\.(usd|usda|usdc|usdz)")


def sim_worlds(usd: str | Path) -> dict[str, Path]:
    """Name -> robot.usda of the scenes in the folder that has the scene of `usd` (<folder>/<scene>/ros/robot.usda)."""
    usd = Path(usd)
    if usd.parent.name != "ros":
        return {}
    dirs = sorted(d for d in usd.parent.parent.parent.iterdir() if SCENE_NAME.fullmatch(d.name) and not d.is_symlink())
    return {d.name: d / "ros" / "robot.usda" for d in dirs
            if all((d / "ros" / f).is_file() for f in ("robot.usda", "robot.json"))}


def find_world(uri: str, worlds: dict[str, Path]) -> Path | None:
    """The world whose name, folder, robot.usda or file:// URI the client gave, letter by letter."""
    return next((usd for name, usd in worlds.items() if uri in (name, str(usd.parent.parent), str(usd), usd.as_uri())), None)


def scene_assets(usd: str | Path) -> list[str]:
    """The USD files in the scene's own assets/, as asset_uri() takes them."""
    scene = Path(usd).parent.parent
    return sorted(p.relative_to(scene).as_posix() for p in (scene / "assets").rglob("*.usd*") if p.is_file())


def asset_uri(uri: str, usd: str | Path, isaac_root: str) -> str | None:
    """What a client may add to the scene of `usd`: an Isaac asset ("/Isaac/...", or its URL below isaac_root), or a file in
    the scene's own assets/ ("assets/..."). -> its full path or URL; None: not allowed, or not there."""
    isaac_root = isaac_root.rstrip("/")
    path = uri.removeprefix(isaac_root)
    if not ASSET_PATH.fullmatch(path) or ".." in path.split("/"):
        return None
    if path.startswith("/Isaac/"):
        return isaac_root + path
    own = (Path(usd).parent.parent / "assets").resolve()
    file = (own.parent / path).resolve()
    return str(file) if not path.startswith("/") and file.is_relative_to(own) and file.is_file() else None


def bad_pose(p) -> str | None:
    """Why the geometry_msgs/Pose cannot be used."""
    q = (p.orientation.w, p.orientation.x, p.orientation.y, p.orientation.z)
    if not all(math.isfinite(v) for v in (p.position.x, p.position.y, p.position.z, *q)):
        return "the pose has a number that is not finite"
    return None if abs(math.hypot(*q) - 1) < 0.01 else "the orientation is not a unit quaternion"


def joint_value(joint, parent, child) -> tuple[float, float, float]:
    """Where on its joint (PhysicsPrismaticJoint / PhysicsRevoluteJoint) a part is: m or rad, and how far the pose is from any that the joint
    allows [m, rad]. parent, child: Gf.Matrix4d of the joint's body0 and body1 in the world, without scale."""
    from pxr import Gf, Usd, UsdGeom, UsdPhysics

    def frame(rel, pos, rot):
        at = Gf.Vec3d(pos.Get())
        if targets := rel.GetTargets():
            m = UsdGeom.Xformable(joint.GetStage().GetPrimAtPath(targets[0])).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            at = Gf.Vec3d(*(at[i] * m.GetRow3(i).GetLength() for i in range(3)))
        return Gf.Matrix4d(Gf.Rotation(Gf.Quatd(rot.Get())), at)

    j = UsdPhysics.Joint(joint)
    k = "XYZ".index(joint.GetAttribute("physics:axis").Get())
    m = (frame(j.GetBody1Rel(), j.GetLocalPos1Attr(), j.GetLocalRot1Attr()) * child * parent.GetInverse()
         * frame(j.GetBody0Rel(), j.GetLocalPos0Attr(), j.GetLocalRot0Attr()).GetInverse())
    shift, q = m.ExtractTranslation(), m.ExtractRotationQuat()
    twist = 2 * math.atan2(q.GetImaginary()[k], q.GetReal())
    twist = (twist + math.pi) % (2 * math.pi) - math.pi
    if joint.GetTypeName() == "PhysicsPrismaticJoint":
        slide = shift[k]
        shift[k] = 0.0
        return slide, shift.GetLength(), 2 * math.acos(min(1.0, abs(q.GetReal())))
    swing = 2 * math.acos(min(1.0, math.hypot(q.GetReal(), q.GetImaginary()[k])))
    return twist, shift.GetLength(), swing


def set_joint(stage, view, path: str, pose, array) -> str | None:
    """Moves a drawer or a door (a link of an articulation) along its joint; PhysX ignores a pose that is written to it. -> "" done,
    why not, or None: the prim is not such a part. view: the physics view; array(values, "f" / "i", device): what its setters take."""
    from pxr import Gf, UsdPhysics

    def joins(p, rel: str) -> bool:
        return [str(t) for t in p.GetRelationship(rel).GetTargets()] == [path]

    joints = [p for p in stage.Traverse() if p.GetTypeName().startswith("Physics") and p.GetTypeName().endswith("Joint")]
    free = [p for p in joints if p.GetTypeName() in ("PhysicsPrismaticJoint", "PhysicsRevoluteJoint")]
    joint = next((p for p in free if joins(p, "physics:body1")), None)
    # drawn from the part to the furniture
    back = joint is None and not any(joins(p, "physics:body1") for p in joints) and any(joins(p, "physics:body0") for p in free)
    if joint is None and not back:
        return None
    for root in (p for p in stage.Traverse() if p.HasAPI(UsdPhysics.ArticulationRootAPI)):
        art = view.create_articulation_view(str(root.GetPath()))
        if art is None or not art.count or path not in (links := art.link_paths[0]):
            continue
        if back:
            return "the part is physics:body0 of its joint: only a physics:body1 can be set" if links[0] != path else None
        of = [str(t) for t in UsdPhysics.Joint(joint).GetBody0Rel().GetTargets()]
        if str(joint.GetPath()) not in (dofs := art.dof_paths[0]) or not of or of[0] not in links:
            return "it is not on a joint that can be set"

        def matrix(x, y, z, qx, qy, qz, qw):
            return Gf.Matrix4d(Gf.Rotation(Gf.Quatd(qw, qx, qy, qz)), Gf.Vec3d(x, y, z))

        p, q = pose.position, pose.orientation
        parent = matrix(*map(float, art.get_link_transforms().numpy()[0][links.index(of[0])]))
        value, off, turned = joint_value(joint, parent, matrix(p.x, p.y, p.z, q.x, q.y, q.z, q.w))
        if off > 0.02 or turned > math.radians(3):
            return f"its joint does not let it go there: {off:.3f} m and {math.degrees(turned):.1f} deg off"
        k = dofs.index(str(joint.GetPath()))
        low, high = map(float, art.get_dof_limits().numpy()[0][k])
        slides = joint.GetTypeName() == "PhysicsPrismaticJoint"
        slack = 0.02 if slides else math.radians(3)
        if not slides:  # the same pose is a full turn further on too: one in the limits, and of these the nearest to where it is
            now = float(art.get_dof_positions().numpy()[0][k])
            value = min((value + n * 2 * math.pi for n in (-1, 0, 1)), key=lambda v: (max(low - v, v - high, slack), abs(v - now)))
        if max(low - value, value - high) > slack:
            return "its joint ends before that: " + (f"{value:.3f} m of {low:.3f} to {high:.3f}" if slides else
                                                     "{:.1f} deg of {:.1f} to {:.1f}".format(*map(math.degrees, (value, low, high))))
        for get, put, v in ((art.get_dof_positions, art.set_dof_positions, min(max(value, low), high)),
                            (art.get_dof_velocities, art.set_dof_velocities, 0.0)):
            all_ = get().numpy().copy()
            all_[0][k] = v
            put(array(all_, "f", get().device), array([0], "i", get().device))
        return ""
    return None


def ready_bodies(prim) -> None:
    """Put PhysxRigidBodyAPI on the rigid bodies from prim down. Isaac Sim's RigidPrim, which the services use, adds it where
    it is missing, and that makes PhysX build the body anew and drops the view of the robot's joints."""
    from pxr import PhysxSchema, Usd, UsdPhysics

    for p in Usd.PrimRange(prim):
        if p.HasAPI(UsdPhysics.RigidBodyAPI) and not p.HasAPI(PhysxSchema.PhysxRigidBodyAPI):
            PhysxSchema.PhysxRigidBodyAPI.Apply(p)


def sim_control(args, stop: list, run: dict):
    """The services of isaacsim.ros2.sim_control, with those replaced that do not fit an agentic-sim-world-gen scene. rclpy has to be
    initialized. A handler runs in app.update(). To open a scene it puts run["ask"] there and waits: play_world() does it."""
    import omni.physics.tensors
    import warp as wp
    from isaacsim.core.simulation_manager import SimulationManager
    from isaacsim.core.utils.extensions import enable_extension

    enable_extension("isaacsim.ros2.sim_control")  # registers its own services
    from isaacsim.ros2.sim_control.impl import simulation_control as sc
    from isaacsim.storage.native import get_assets_root_path
    from pxr import Sdf, Usd, UsdGeom
    from rclpy.executors import MultiThreadedExecutor
    from simulation_interfaces import msg
    from simulation_interfaces.msg import Result, SimulationState, SimulatorFeatures, SpawnResult

    manager = sc.ROS2ServiceManager()
    # Its executor spins in a thread, which ends when a service it waits for is destroyed: then no service answers any more.
    # So stop it first, and start another one when the services below are there. shutdown() alone can hang: it destroys what
    # wakes the thread without waiting for the thread to end. So it comes last.
    manager.executor._is_shutdown = True
    manager.executor.wake()
    manager.executor_thread.join(10)
    if manager.executor_thread.is_alive():
        raise RuntimeError("the thread of isaacsim.ros2.sim_control did not end")
    manager.executor.shutdown()
    for name in list(manager.services):
        manager.unregister_service(name)
    for name in list(manager.action_servers):
        manager.unregister_action_server(name)

    def current():
        return sc.stage_utils.get_current_stage()

    def spawned() -> list[str]:
        return [str(p.GetPath()) for p in current().GetPseudoRoot().GetChildren() if p.HasAttribute("simulationInterfacesSpawned")]

    def world(usd: Path):
        return msg.WorldResource(name=usd.parent.parent.name, world_resource=msg.Resource(uri=str(usd)))

    @contextlib.contextmanager
    def own_view():
        """The extension reads and moves bodies through the tensor view that has the robot's joints too. PhysX drops a whole
        view when a body in it is deleted, so give it one of its own, for one call."""
        shared = SimulationManager._physics_sim_view__warp
        if shared is None:  # stopped
            yield
            return
        view = omni.physics.tensors.create_simulation_view("warp", stage_id=sc.stage_utils.get_stage_id(current()))
        view.set_subspace_roots("/")
        SimulationManager._physics_sim_view__warp = view
        try:
            yield
        finally:
            SimulationManager._physics_sim_view__warp = shared
            view.invalidate()

    async def state_of(path: str, own=sc.get_entity_state):  # the prim of a robot stays where it was placed: its body moves
        return await own(run["robots"].get(path, path))

    sc.get_entity_state = state_of

    def entities(_fabric, pattern: str | None = None):
        """The prims of the USD stage. The extension walks the Fabric stage instead: with a camera in the scene the renderer
        then lost the GPU (Isaac Sim 6.1.0)."""
        try:
            wanted = re.compile(pattern or "")
        except re.error as e:
            return [], f"Invalid regex pattern: {e}"
        return [p for p in (str(p.GetPath()) for p in current().Traverse())
                if wanted.search(p) and not re.match("/(Render(/|$)|OmniverseKit_)", p)], ""

    sc.get_filtered_entities = entities

    def asset_problem(stage) -> str | None:
        if not stage.GetDefaultPrim():
            return "it has no default prim"
        if (m := UsdGeom.GetStageMetersPerUnit(stage)) != 1 or UsdGeom.GetStageUpAxis(stage) != "Z":
            return f"it is not in metres with Z up (unit {m:g} m, {UsdGeom.GetStageUpAxis(stage)} up)"
        bad = {p.GetTypeName() for p in stage.Traverse()} & {"OmniGraph", "PhysicsScene"}
        return f"it has a {' and a '.join(sorted(bad))} of its own, which would disturb the scene" if bad else None

    def on_joint(path: str, pose) -> str | None:
        view = SimulationManager._physics_sim_view__warp
        return None if view is None else set_joint(
            current(), view, path, pose,
            lambda v, kind, device: wp.array(v, dtype={"f": wp.float32, "i": wp.int32}[kind], device=device))

    class Control(sc.SimulationControl):
        stepping = False
        spawning = 0  # calls that are adding an object

        def _initialize_ros2_services(self) -> None:
            super()._initialize_ros2_services()
            more = [("GetNamedPoses", "get_named_poses"), ("GetNamedPoseBounds", "get_named_pose_bounds"),
                    ("SetEntityInfo", "set_entity_info")]  # not in the extension
            self._import_interfaces([("simulation_interfaces.srv", *m) for m in more], "service")
            for name, _ in more:
                self._register_service_if_available(name, self._unsupported)

        def _register_service_if_available(self, name: str, handler) -> None:
            async def guarded(request, response):
                if run["ask"] and name != "GetSimulatorFeatures":
                    if name == "GetSimulationState":
                        response.state.state = SimulationState.STATE_LOADING_WORLD
                        response.result.result = Result.RESULT_OK
                    else:
                        response.result = Result(result=Result.RESULT_INCORRECT_STATE, error_message="a world is loading")
                    return response
                return await handler(request, response)

            super()._register_service_if_available(name, guarded)

        async def _unsupported(self, _request, response):
            response.result = Result(result=Result.RESULT_FEATURE_UNSUPPORTED, error_message="not supported by ros_run.py")
            return response

        _handle_unload_world = _unsupported  # ros_run.py has nothing to do without a scene

        async def _open(self, usd: str, play: bool):
            """Close the scene and open usd as ros_run.py does at its start."""
            if self.stepping:
                return Result(result=Result.RESULT_INCORRECT_STATE, error_message="the simulation is being stepped")
            if self.spawning:  # it would land in the new scene, or be gone when its client hears that it is there
                return Result(result=Result.RESULT_INCORRECT_STATE, error_message="an object is being added")
            run["ask"] = {"usd": usd, "play": play, "done": sc.asyncio.get_running_loop().create_future()}
            await run["ask"]["done"]
            return Result(result=Result.RESULT_OK)

        async def _handle_load_world(self, request, response):
            if not request.uri:
                code = response.UNSUPPORTED_FORMAT if request.resource_string else response.NO_RESOURCE
                response.result = Result(result=code, error_message="give the uri of a world; see get_available_worlds")
                return response
            usd = find_world(request.uri, sim_worlds(args.usd))
            if usd is None:
                response.result = Result(result=Result.RESULT_NOT_FOUND, error_message="not one of get_available_worlds")
                return response
            try:
                robot, stage = load_robot(usd), Usd.Stage.Open(str(usd))
                why = missing_prim(stage, robot, [args.prim.rstrip("/"), *(o["prim"] for o in robot.get("others", []))])
                if args.people and not stage.GetPrimAtPath("/World/NavMeshVolume"):
                    why = 'ros_run.py runs with --people, and it has no navmesh ("actors": true in its spec)'
            except Exception as e:
                why = str(e)
            if why:  # the open scene stays
                response.result = Result(result=response.RESOURCE_PARSE_ERROR, error_message=why)
                return response
            response.result = await self._open(str(usd), False)
            if response.result.result == Result.RESULT_OK:
                response.world = world(usd)
            return response

        async def _handle_get_current_world(self, _request, response):
            response.world, response.result = world(Path(args.usd)), Result(result=Result.RESULT_OK)
            return response

        async def _handle_get_available_worlds(self, request, response):
            tags = request.filter.tags  # the scenes have none
            response.worlds = [] if tags else [world(usd) for usd in sim_worlds(args.usd).values()]
            why = "additional_sources are not searched" if request.additional_sources else ""
            response.result = Result(result=Result.RESULT_OK, error_message=why)
            return response

        async def _handle_reset_simulation(self, request, response):
            if request.scope in (request.SCOPE_DEFAULT, request.SCOPE_ALL):
                response.result = await self._open(args.usd, True)
            elif request.scope == request.SCOPE_SPAWNED:
                for path in spawned():
                    sc.stage_utils.delete_prim(path)
                response.result = Result(result=Result.RESULT_OK)
            else:
                response.result = Result(result=Result.RESULT_FEATURE_UNSUPPORTED,
                                         error_message="only SCOPE_DEFAULT, SCOPE_ALL and SCOPE_SPAWNED")
            return response

        async def _handle_set_simulation_state(self, request, response):
            want, was = request.state.state, "stopped" if self.timeline.is_stopped() else "playing" if self.timeline.is_playing() else "paused"
            if (want, was) in ((0, "stopped"), (1, "playing"), (2, "paused")):
                response.result = Result(result=response.ALREADY_IN_TARGET_STATE, error_message=f"already {was}")
            elif want == SimulationState.STATE_STOPPED:
                response.result = await self._open(args.usd, False)
            elif want == SimulationState.STATE_PAUSED and was == "stopped":
                response.result = Result(result=response.INCORRECT_TRANSITION, error_message="play it first")
            elif want == SimulationState.STATE_QUITTING:
                sc.asyncio.get_running_loop().call_later(0.5, stop.append, "quit")  # after the answer
                response.result = Result(result=Result.RESULT_OK)
            else:
                return await super()._handle_set_simulation_state(request, response)
            return response

        async def _handle_step_simulation(self, request, response):
            if self.timeline.is_stopped() or self.stepping:
                response.result = Result(result=Result.RESULT_OPERATION_FAILED, error_message="pause the simulation first")
                return response
            self.stepping = True
            try:
                return await super()._handle_step_simulation(request, response)
            finally:
                self.stepping = False

        async def _handle_simulate_steps_action(self, goal_handle):
            if self.timeline.is_stopped() or self.stepping or run["ask"]:
                goal_handle.abort()
                return self.SimulateSteps.Result(
                    result=Result(result=Result.RESULT_OPERATION_FAILED, error_message="pause the simulation first"))
            self.stepping = True
            try:
                return await super()._handle_simulate_steps_action(goal_handle)
            finally:
                self.stepping = False

        async def _handle_get_entity_state(self, request, response):
            with own_view():
                return await super()._handle_get_entity_state(request, response)

        async def _handle_get_entities_states(self, request, response):
            with own_view():
                return await super()._handle_get_entities_states(request, response)

        async def _handle_set_entity_state(self, request, response):
            why = bad_pose(request.state.pose)
            it = request.entity.rstrip("/") + "/"
            # what is below the robot's prim or above it: the links would keep their distance to the prim
            if any(it.startswith(p + "/") or (p + "/").startswith(it) for p in run["robots"]):
                why = "the robot goes back to its start by reset_simulation or /reset_pose, and nowhere else"
            if why:
                response.result = Result(result=Result.RESULT_OPERATION_FAILED, error_message=why)
                return response
            with own_view():
                why = on_joint(request.entity.rstrip("/"), request.state.pose)
                if why is None:
                    return await super()._handle_set_entity_state(request, response)
            response.result = Result(result=Result.RESULT_OPERATION_FAILED if why else Result.RESULT_OK, error_message=why)
            return response

        async def _spawn_single_entity_core(self, *a):
            if run["ask"]:  # between two objects of spawn_entities
                return Result.RESULT_INCORRECT_STATE, "a world is loading", ""
            self.spawning += 1
            try:
                return await self._spawn(*a)
            finally:
                self.spawning -= 1

        async def _spawn(self, name, allow_renaming, uri, resource_string, entity_namespace, initial_pose):
            if not uri:
                code = SpawnResult.UNSUPPORTED_FORMAT if resource_string else SpawnResult.NO_RESOURCE
                return code, "give the uri of a USD file; resource_string is not supported", ""
            url = asset_uri(uri, args.usd, get_assets_root_path() or "")
            if url is None:
                return SpawnResult.NO_RESOURCE, 'not allowed or not there: give "/Isaac/....usd" or one of get_spawnables', ""
            if not name and allow_renaming:
                name = re.sub(r"\W", "_", "entity_" + Path(url).stem, flags=re.ASCII)
            if not ENTITY_NAME.fullmatch(name):
                return SpawnResult.NAME_INVALID, "letters, digits and _ only, not starting with a digit", ""
            if initial_pose.header.frame_id not in ("", "world", "map"):
                return SpawnResult.INVALID_POSE, "the frame has to be world or map (the same here)", ""
            if why := bad_pose(initial_pose.pose):
                return SpawnResult.INVALID_POSE, why, ""
            try:
                stage = Usd.Stage.Open(url)
            except Exception as e:  # Tf.ErrorException
                print(f"ros_run: cannot open {url}: {e}", file=sys.stderr, flush=True)
                return SpawnResult.NO_RESOURCE, f"cannot open {url}", ""
            if why := asset_problem(stage):
                return SpawnResult.UNSUPPORTED_ASSETS, why, ""
            code, why, path = await super()._spawn_single_entity_core(
                name, allow_renaming, url, "", entity_namespace, initial_pose)
            if code == Result.RESULT_OK:
                ready_bodies(current().GetPrimAtPath(path))
            return code, why, path

        async def _handle_get_spawnables(self, request, response):
            response.spawnables = [msg.Spawnable(uri=a, description="in the scene's assets/") for a in scene_assets(args.usd)]
            why = "any /Isaac/....usd of Isaac Sim's assets works too, but is not listed" + (
                "; sources are not searched" if request.sources else "")
            response.result = Result(result=Result.RESULT_OK, error_message=why)
            return response

        async def _handle_delete_entity(self, request, response):
            if request.entity not in spawned():
                there = Sdf.Path.IsValidPathString(request.entity) and current().GetPrimAtPath(request.entity)
                response.result = Result(result=Result.RESULT_OPERATION_FAILED if there else Result.RESULT_NOT_FOUND,
                                         error_message="only what spawn_entity added can be deleted")
                return response
            return await super()._handle_delete_entity(request, response)

        async def _handle_get_simulator_features(self, request, response):
            response = await super()._handle_get_simulator_features(request, response)
            f = SimulatorFeatures
            response.features.features = [v for v in response.features.features if v not in (f.WORLD_UNLOADING, f.WORLD_TAGS)]
            response.features.custom_info = "agentic_sim_world_gen's ros_run.py on Isaac Sim's isaacsim.ros2.sim_control"
            return response

    control = Control()
    manager.executor = MultiThreadedExecutor()
    manager.executor.add_node(manager.node)
    manager.executor_thread = threading.Thread(target=manager._spin, daemon=True)
    manager.executor_thread.start()
    return control


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("usd", help="robot.usda")
    ap.add_argument("--seconds", type=float, default=0, help="wall-clock seconds to run (0 = until SIGINT/SIGTERM)")
    ap.add_argument("--out", help="also write the JSON here")
    ap.add_argument("--prim", default="/World/Robot", help="robot prim whose position is reported")
    ap.add_argument("--render-hz", type=float, default=30, help="main loop (render) rate; 0 = every physics step")
    ap.add_argument("--optics", action="store_true", help="/scan passes through glass and is reflected by mirrors: "
                    f'colliders with {OPTICS_ATTR} = "glass" or "mirror" (automatic glass doors have it)')
    ap.add_argument("--glass-seen-deg", type=float, default=0.0,
                    help="with --optics: glass is still seen within this angle [deg] of its normal (0 = never)")
    ap.add_argument("--door-range", type=float, default=DOOR_RANGE, help="an automatic door also opens while a robot is within "
                    "this distance [m] of the doorway (0 = only for its sensor)")
    ap.add_argument("--hang-seconds", type=float, default=300, help="exit with code 3 when one app.update() takes longer "
                    "than this (0 = never); the first ones may compile shaders for minutes")
    ap.add_argument("--people", type=int, default=0, help="this many people walk about (the scene needs \"actors\": true)")
    ap.add_argument("--people-seed", type=int, default=0, help="where the people go")
    ap.add_argument("--scan-drop", type=float, default=0.0, help="this share (0 to 1) of the rays of every /scan is lost")
    ap.add_argument("--odom-drift", type=float, default=0.0,
                    help="/odom and /tf are wrong by this share (0 to 1) of every distance and turn, and veer as many rad per metre")
    ap.add_argument("--sensor-seed", type=int, default=0, help="which rays --scan-drop takes, which way --odom-drift goes")
    ap.add_argument("--simulation-interfaces", action="store_true",
                    help="the standard simulation_interfaces services: load a world, add an object, pause, reset, ...")
    ap.add_argument("--cpu", action="store_true", help="PhysX on the CPU, for the handles of furniture (default: the GPU)")
    args = ap.parse_args()
    for name, share in (("--scan-drop", args.scan_drop), ("--odom-drift", args.odom_drift)):
        if not 0 <= share < 1:
            ap.error(f"{name} takes a share from 0 to less than 1, not {share:g}")
    args.usd = os.path.abspath(args.usd)  # Kit does not find the sublayer ../scene.usda of a relative path

    stop: list = []  # the signals that asked for the end

    def _on_signal(signum, frame) -> None:
        stop.append(signum)

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    from isaacsim import SimulationApp

    app = SimulationApp({"headless": True, "width": 640, "height": 480})

    # Kit may install its own handlers at startup: take the signals back
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    result: dict = {"usd": args.usd, "prim": args.prim, "start": None, "end": None, "frames": 0, "seconds": 0.0}
    cleanup: list = []

    def write_result() -> bool:
        try:
            text = json.dumps(result, ensure_ascii=False, allow_nan=False)
            print(text, flush=True)
            if args.out:
                with open(args.out, "w") as f:
                    f.write(text + "\n")
            return True
        except Exception as e:  # the exit code matters more
            print(f"ros_run: the result was not written: {e}", file=sys.stderr, flush=True)
            return False

    def leave(code: int, why: str) -> None:  # in HangWatch's thread, the main one being stuck: no cleanup
        try:
            print(f"ros_run: {why}", file=sys.stderr, flush=True)
            write_result()
        finally:
            os._exit(code)

    def hung() -> None:
        result["error"] = f"app.update() did not return for {args.hang_seconds:g} s; see the log for a PhysX error"
        leave(3, result["error"])

    hang = HangWatch(args.hang_seconds, hung)

    def finish(code: int, error: str | None = None) -> None:
        hang.stop()
        if error:
            result["error"] = error
            print(f"ros_run: {error}", file=sys.stderr, flush=True)
        # after a PhysX error the cleanup may block as well: leave all the same, with the code and the error known by now
        end = HangWatch(END_S, lambda: leave(code, f"the clean-up did not return for {END_S:g} s"))
        end.start()
        for fn in cleanup:
            try:
                fn()
            except Exception as e:  # keep going: the JSON matters most
                print(f"cleanup failed: {e}", file=sys.stderr, flush=True)
        end.stop()
        written = write_result()
        if code or not written:
            os._exit(code or 1)  # app.close() can hang and would hide the exit code
        app.close()
        sys.exit(0)

    run: dict = {"t0": None, "ask": None, "control": None}
    while True:  # play_world() returns only when a simulation_interfaces client asks for a world; else finish() ends it all
        play_world(args, app, stop, result, cleanup, hang, finish, run)


def play_world(args, app, stop: list, result: dict, cleanup: list, hang, finish, run: dict) -> None:
    """Open args.usd (or the world a client asks for, run["ask"], in its place), set the ROS 2 side up, run the main loop."""
    from isaacsim.core.utils.extensions import enable_extension

    enable_extension("isaacsim.ros2.bridge")
    enable_extension("omni.physx.graph")  # the automatic doors' sensor nodes; must be on before the stage opens
    if args.people > 0:
        for ext in PEOPLE_EXTENSIONS:
            enable_extension(ext)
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
        from geometry_msgs.msg import Pose, PoseArray, TransformStamped, Twist
        from nav_msgs.msg import Odometry
        from rclpy.node import Node
        from rclpy.qos import DurabilityPolicy, QoSProfile
        from rclpy.signals import SignalHandlerOptions
        from rosgraph_msgs.msg import Clock
        from sensor_msgs.msg import CameraInfo, Image, JointState, LaserScan
        from std_msgs.msg import Empty, Float32, String
        from std_srvs.srv import SetBool, Trigger
        from tf2_msgs.msg import TFMessage
    except ImportError as e:
        finish(2, f"rclpy did not import ({e}): {env_hint}")

    import carb
    import omni.timeline
    import omni.usd
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

    timeline = omni.timeline.get_timeline_interface()
    ask = run["ask"]
    if ask:
        while len(cleanup) > 1:  # all but rclpy.shutdown: the callbacks and the node of the scene that is open
            cleanup.pop(0)()
        timeline.stop()
        app.update()
        args.usd = result["usd"] = ask["usd"]
        print(f"ros_run: opening {args.usd}", file=sys.stderr, flush=True)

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
    # The first robot (--prim), and robot.json's "others": the same model, its topics under its name.
    bots = [SimpleNamespace(ns="", path=args.prim.rstrip("/"), topics=robot["topics"])]
    bots += [SimpleNamespace(ns=f"/{o['name']}", path=o["prim"], topics=o["topics"]) for o in robot.get("others", [])]
    me = bots[0]

    def position(b=me) -> list[float | None]:  # None: not finite (a robot that blew up), which JSON does not have
        m = UsdGeom.XformCache(Usd.TimeCode.Default()).GetLocalToWorldTransform(b.body)
        return [round(v, 4) if math.isfinite(v) else None for v in m.ExtractTranslation()]

    frames = robot["frames"]
    cam = robot.get("camera")
    cam_prim = stage.GetPrimAtPath(cam["prim"]) if cam else None
    if cam and not (cam_prim and cam_prim.IsValid()):
        finish(1, f"camera prim {cam['prim']} not found in {args.usd}: run add-robot --camera again")
    base_name, scan_name = frame_prim_name(robot, "base_link"), frame_prim_name(robot, "base_scan")
    sliding, arm, lift = slides(robot), robot.get("arm"), robot.get("lift")
    up = PUT_UP if sliding else 0.0  # base_link is on the floor in /odom and /tf
    xc = UsdGeom.XformCache()

    def find(b) -> None:
        """Robot b in the stage: its body, and where base_link and base_scan are on it."""
        prim = b.prim = stage.GetPrimAtPath(b.path)
        if not prim.IsValid():
            finish(1, f"prim {b.path} not found in {args.usd}")
        # The reference root (--prim) stays where it was placed: PhysX moves the links below it. Report the
        # articulation root (the robot body) when there is one.
        b.tracked = next((p for p in Usd.PrimRange(prim) if p.HasAPI(UsdPhysics.ArticulationRootAPI)), prim)
        # Deactivate the asset's own ROS graphs and RTX LiDAR, below the robot only (the doors' graphs stay).
        off = [p for p in Usd.PrimRange(prim) if p.GetTypeName() in ("OmniGraph", "OmniLidar")]
        for p in off:
            p.SetActive(False)
        print("ros_run: deactivated", [str(p.GetPath()) for p in off], flush=True)

        b.base_prim, scan_prim = frame_prim(stage, prim, base_name), frame_prim(stage, prim, scan_name)
        if b.base_prim is None or scan_prim is None:
            finish(1, f"prim {base_name} or {scan_name} not found below {b.path}")
        rel = xc.GetLocalToWorldTransform(scan_prim) * xc.GetLocalToWorldTransform(b.base_prim).GetInverse()
        b.scan_off = np.array(rel.ExtractTranslation(), float)  # base_scan in base_link
        qr = rel.ExtractRotationQuat()
        b.scan_q = (qr.GetReal(), *qr.GetImaginary())  # w, x, y, z
        b.body = moving_body(b.tracked, b.base_prim, sliding)
        # PhysX gives the pose of the articulation's root, which may be another link (base_footprint -> base_link)
        b.base_off, b.base_q = pose_in(xc.GetLocalToWorldTransform(b.base_prim), xc.GetLocalToWorldTransform(b.body))
        b.arm_at = None
        if arm:
            if (link := frame_prim(stage, prim, arm["base"])) is None:
                finish(1, f"prim {arm['base']} not found below {b.path}")
            b.arm_at = pose_in(xc.GetLocalToWorldTransform(link), xc.GetLocalToWorldTransform(b.base_prim))
            b.arm_at[0][2] += up

    for b in bots:
        find(b)
    run["robots"] = {b.path: str(b.body.GetPath()) for b in bots}
    result["tracked"] = run["robots"][me.path]
    result["base_in_tracked"] = [round(float(v), 5) for v in (*me.base_off, *me.base_q)]
    if cam:
        crel = xc.GetLocalToWorldTransform(cam_prim) * xc.GetLocalToWorldTransform(me.base_prim).GetInverse()
        cam_off = np.array(crel.ExtractTranslation(), float) + (0.0, 0.0, up)  # camera_link in base_link
        rows = camera_link_rows([list(crel.GetRow3(i)) for i in range(3)])
        cq = Gf.Matrix4d().SetRotate(Gf.Matrix3d(*rows.flatten().tolist())).ExtractRotationQuat()
        cam_q = (cq.GetReal(), *cq.GetImaginary())
        enable_extension("omni.replicator.core")
        app.update()
        import omni.replicator.core as rep

        cw, chh = int(cam["width"]), int(cam["height"])
        rp = rep.create.render_product(cam["prim"], (cw, chh), name="agentic_sim_world_gen_camera")
        ann_rgb = rep.AnnotatorRegistry.get_annotator("rgb")
        ann_depth = rep.AnnotatorRegistry.get_annotator("distance_to_image_plane")
        ann_rgb.attach([rp])
        ann_depth.attach([rp])
        if args.simulation_interfaces:  # the next scene gets its own
            cleanup.insert(0, lambda: (ann_rgb.detach(), ann_depth.detach(), rp.destroy()))
        print(f"ros_run: camera {cam['prim']} {cw}x{chh} at {cam['hz']} Hz", flush=True)

    for b in bots:
        tune_solver(b.tracked)  # this session only: the usd is not saved
    if args.simulation_interfaces:
        ready_bodies(stage.GetPseudoRoot())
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

    # Nobody sees the viewport of a headless run, but Kit renders it on every update (about 10 ms of 43 with the camera).
    from omni.kit.viewport.utility import get_active_viewport

    viewport = get_active_viewport()
    if viewport is not None:
        viewport.updates_enabled = False

    doors, lifts = [], []  # before play: the panels are shut
    for p in stage.Traverse():
        d = p.GetCustomDataByKey("agentic_sim_world_gen:door")
        if d and d["style"] != "elevator":
            panels = [stage.GetPrimAtPath(f"{p.GetPath()}/Panel_{s}") for s in "LR"]
            consts = [stage.GetPrimAtPath(f"{p.GetPath()}/Sensor/{n}").GetAttribute("inputs:value") for n in ("open", "shut")]
            doors.append({"id": door_id(str(p.GetPath())), "travel": float(d["travel"]), "panels": panels, "consts": consts,
                          "req": None, "mode": "auto", "set": "auto"})

        if e := p.GetCustomDataByKey("agentic_sim_world_gen:elevator"):  # JSON text from agentic_sim_world_gen building
            e = json.loads(e)
            for f in e["floors"]:
                f["panels"] = [stage.GetPrimAtPath(f"{f['door']}/Panel_{s}") for s in "LR"]
                f["drives"] = [stage.GetPrimAtPath(f"{f['door']}/Joint_{s}").GetAttribute(
                    "drive:linear:physics:targetPosition") for s in "LR"]
                f["open"] = False
            e["car"] = stage.GetPrimAtPath(f"{p.GetPath()}/Car").GetAttribute("xformOp:translate")
            e["state"] = ElevatorState([f["z"] for f in e["floors"]], e["start"])
            e["door"], e["blocked"] = 0.0, False
            lifts.append(e)
    building_floors = sorted(({"name": p.GetName(), "z": p.GetAttribute("xformOp:translate").Get()[2]}
                              for p in stage.GetPrimAtPath("/World/Floors").GetChildren()), key=lambda f: f["z"]) if lifts else []

    def panel_positions(door: dict) -> list:
        c = UsdGeom.XformCache(Usd.TimeCode.Default())
        return [c.GetLocalToWorldTransform(q).ExtractTranslation() for q in door["panels"]]

    def add_people() -> list[dict]:
        """The characters at their start points, before play. They come alive during the first updates."""
        import omni.anim.navigation.core as nav
        import omni.kit.commands

        volume = stage.GetPrimAtPath("/World/NavMeshVolume")
        if not volume.IsValid():
            raise ValueError('the scene has no navmesh: put "actors": true in its spec, then compose, add-robot and ros2-pkg again')
        box = UsdGeom.XformCache().GetLocalToWorldTransform(volume)  # of a cube of 1 m
        (cx, cy, _), sx, sy = box.ExtractTranslation(), box.GetRow3(0).GetLength(), box.GetRow3(1).GetLength()
        inav = nav.acquire_interface()
        if not inav.start_navmesh_baking_and_wait() or (mesh := inav.get_navmesh()) is None:
            raise ValueError("the navmesh was not made; see the log")
        points = walkable_points(lambda x, y: mesh.query_closest_point((x, y, 0.0)),
                                 (cx - sx / 2, cy - sy / 2, cx + sx / 2, cy + sy / 2))
        at = position()
        free = [p for p in points if all(math.dist(p[:2], position(b)[:2]) >= PEOPLE_START_GAP for b in bots[1:])]
        starts = start_points(free, args.people, args.people_seed, (at[0], at[1]))
        UsdGeom.Xform.Define(stage, "/World/People")
        for k, p in enumerate(starts):
            omni.kit.commands.execute(
                "CreateBehaviorAgentCommand", character_prim_path=Sdf.Path(f"/World/People/P{k}"),
                character_asset_url=f"{PEOPLE_ASSETS}/Characters/Human/Default.usd",
                motion_library_prim_path=Sdf.Path("/World/People/HumanMotionLibrary"),
                motion_library_asset_url=f"{PEOPLE_ASSETS}/MotionLibrary/Human/HumanMotionLibrary.usd",
                position=Gf.Vec3d(*p), motion_library_skeleton_rig="Human")
        for _ in range(10):
            app.update()
        while ctx.get_stage_loading_status()[2] > 0:
            app.update()
        out = []
        for k in range(len(starts)):
            skel = next((q for q in Usd.PrimRange(stage.GetPrimAtPath(f"/World/People/P{k}")) if q.GetTypeName() == "SkelRoot"), None)
            if skel is None:
                raise ValueError(f"the character did not load from {PEOPLE_ASSETS} (needs the internet)")
            out.append({"path": str(skel.GetPath()), "agent": None, "task": None, "next": walk(points, args.people_seed, k)})
        print(f"ros_run: {len(out)} people, seed {args.people_seed}, {len(points)} points", flush=True)
        return out

    boxes = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_])
    for d in doors:
        d["shut"] = panel_positions(d)
        d["bottom"] = min(boxes.ComputeWorldBound(q).ComputeAlignedRange().GetMin()[2] for q in d["panels"])
    result["doors"] = [d["id"] for d in doors]
    for e in lifts:
        for f in e["floors"]:
            f["shut"] = panel_positions(f)
    result["elevators"] = [e["id"] for e in lifts]

    people: list[dict] = []
    if args.people > 0:
        try:
            people = add_people()
        except ValueError as e:
            finish(1, f"--people: {e}")
        result["people"] = len(people)

    result["start"] = position()
    result.pop("others", None)  # of the scene before this one
    if len(bots) > 1:
        result["others"] = [{"name": b.ns[1:], "start": position(b)} for b in bots[1:]]
    optics = optical(stage) if args.optics else {}
    if args.optics:
        print(f"ros_run: --optics: {optics or 'no glass or mirror in the scene'}", file=sys.stderr, flush=True)

    def over() -> bool:  # leave the main loop
        late = run["t0"] is not None and 0 < args.seconds <= time.time() - run["t0"]
        return bool(stop or run["ask"] or late)

    def answer() -> None:
        if ask and run["ask"] is ask:
            ask["done"].set_result(None)
            run["ask"] = None

    if ask and not ask["play"]:  # load_world, stop: until a client starts it
        answer()
        while timeline.is_stopped() and not over():
            app.update()
            time.sleep(0.02)
        if run["ask"]:
            return
        if over():
            result["stopped_by_signal"] = bool(stop)
            finish(0)
    if arm:
        for b in bots:
            start_joints(b.prim, {**dict(zip(arm["joints"], arm["home"])), **dict.fromkeys(arm["fingers"], arm["open"])})
    if args.cpu:
        from isaacsim.core.simulation_manager import SimulationManager

        SimulationManager.set_device("cpu")
    hang.start()  # the physics steps from here on
    timeline.play()
    app.update()
    hang.beat()

    from isaacsim.core.experimental.prims import Articulation, RigidPrim
    from isaacsim.core.simulation_manager import SimulationEvent, SimulationManager
    from omni.physx import get_physx_scene_query_interface, get_physx_simulation_interface
    from pxr import PhysicsSchemaTools, UsdUtils

    drive, lidar, topics = robot["drive"], robot["lidar"], robot["topics"]
    lift_joints = [lift["joint"]] if lift else []
    drive_joints = [drive[k] for k in (SLIDE_KEYS if sliding else DRIVE_KEYS[:2])]
    arm_joints = [*arm["joints"], *arm["fingers"]] if arm else []
    physx, stage_id = get_physx_simulation_interface(), UsdUtils.StageCache.Get().GetId(stage).ToLongInt()

    def join(b) -> None:
        """Robot b's joints and bodies, and its state."""
        try:
            b.art = Articulation(str(b.tracked.GetPath()))
            dof, why = list(b.art.dof_names), None
        except Exception as e:
            dof, why = [], f"cannot read the robot's joints: {e}"
        if absent := [j for j in (*drive_joints, *arm_joints, *lift_joints) if j not in dof]:
            why = why or f"joints {' / '.join(absent)} not in {dof}"
            app.update()  # the timeline may show a stop one update late
            if timeline.is_stopped():
                finish(3, f"the physics stopped in the first update (timeline stopped); see the log for a PhysX error. {why}")
            finish(1, why)
        b.n_dof, b.i_drive, b.i_arm = len(dof), [dof.index(j) for j in drive_joints], [dof.index(j) for j in arm_joints]
        b.moves = b.art if b.body == b.tracked else RigidPrim(str(b.body.GetPath()))  # whose pose is the robot's
        b.i_lift, b.lift, b.load = [dof.index(j) for j in lift_joints], None, set()
        if lift:
            b.lift = LiftDrive(lift["max"], lift["speed"])
        b.start, b.arm = [0.0] * b.n_dof, None
        if sliding:  # by speed alone, held by the damping: the asset's position drives would pull it back to the start
            b.art.set_dof_gains([[0.0] * 3], [list(SLIDE_DAMPING)], dof_indices=b.i_drive)
        if arm:
            lo, hi = (a.numpy()[0].astype(float) for a in b.art.get_dof_limits(dof_indices=b.i_arm))
            b.arm = JointDrives(arm_joints, arm["fingers"], list(zip(lo, hi)), [*arm["home"], *[arm["open"]] * len(arm["fingers"])])
            for i, p in zip(b.i_arm, b.arm.home):
                b.start[i] = p
            grip = b.i_arm[len(arm["joints"]):]
            b.art.set_dof_gains([[FINGER_GAINS[0]] * len(grip)], [[FINGER_GAINS[1]] * len(grip)], dof_indices=grip)
            b.art.set_dof_max_efforts([[float(arm["grip_force"])] * len(grip)], dof_indices=grip)
        if sliding:
            apply_joint_reset(b.art, b.start)
        b.arm_targets = None
        bodies = [PhysicsSchemaTools.sdfPathToInt(p.GetPath()) for p in Usd.PrimRange(b.prim) if p.HasAPI(UsdPhysics.RigidBodyAPI)]

        def wake() -> None:
            for body in bodies:
                physx.wake_up(stage_id, body)

        b.wake, b.cmd, b.reset = wake, {"v": 0.0, "vy": 0.0, "w": 0.0}, {"req": False, "w0": None}  # reset: applied in on_pre
        b.p0 = b.prev = b.targets = b.pos = None
        b.scan_s, b.nscan, b.tilt = 0.0, 0, 0.0

    for b in bots:
        join(b)

    # Signals are handled by _on_signal only; rclpy's own handler would shut the context down asynchronously,
    # under the physics callbacks. The one rclpy.shutdown() is in cleanup.
    if not rclpy.ok():
        rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
        cleanup.append(rclpy.shutdown)
    node = Node("agentic_sim_world_gen_isaac")
    cleanup.insert(-1, node.destroy_node)
    pub_clock = node.create_publisher(Clock, topics["clock"], 10)
    if cam:
        ctop, cfr = cam["topics"], cam["frames"]
        pub_img = node.create_publisher(Image, ctop["image"], 10)
        pub_depth = node.create_publisher(Image, ctop["depth"], 10)
        pub_info = node.create_publisher(CameraInfo, ctop["camera_info"], 10)
        pub_dinfo = node.create_publisher(CameraInfo, ctop["depth_camera_info"], 10)
        ck, cr, cpm = camera_info_mats(cw, chh, float(cam["hfov_deg"]))
    pub_people = node.create_publisher(PoseArray, "/people/poses", 10) if people else None
    if args.odom_drift or args.scan_drop:
        result["sensors"] = {"scan_drop": args.scan_drop, "odom_drift": args.odom_drift, "seed": args.sensor_seed}
        print(f"ros_run: worse sensors: {result['sensors']}", flush=True)

    def connect(b, seed: int) -> None:
        """Robot b's topics."""
        top = b.topics
        b.pub_odom = node.create_publisher(Odometry, top["odom"], 10)
        b.pub_scan = node.create_publisher(LaserScan, top["scan"], 10)
        b.pub_tf = node.create_publisher(TFMessage, top["tf"], 100)
        b.pub_tfs = node.create_publisher(TFMessage, top["tf_static"], QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        b.drift = OdomDrift(args.odom_drift, seed) if args.odom_drift else None
        b.drop_rng = np.random.default_rng(seed) if args.scan_drop else None
        b.pub_truth = node.create_publisher(Odometry, f"{b.ns}/ground_truth/odom", 10) if b.drift or b.drop_rng else None

        def _on_cmd(m) -> None:
            b.cmd["v"], b.cmd["vy"], b.cmd["w"] = m.linear.x, m.linear.y, m.angular.z

        def _on_reset(_m) -> None:
            b.reset["req"] = True

        node.create_subscription(Twist, top["cmd_vel"], _on_cmd, 10)
        node.create_subscription(Empty, top.get("reset_pose", f"{b.ns}/reset_pose"), _on_reset, 10)
        if b.arm:
            told: set[str] = set()

            def _on_joints(m) -> None:
                unknown = set(b.arm.command(m.name, m.position, m.header.stamp.sec + m.header.stamp.nanosec * 1e-9)) - told
                if unknown:  # once: a controller sends this message all the time
                    told.update(unknown)
                    print(f"ros_run: {top['joint_command']}: no such joints: {', '.join(sorted(unknown))}", file=sys.stderr, flush=True)

            b.pub_joints = node.create_publisher(JointState, top["joint_states"], 10)
            node.create_subscription(JointState, top["joint_command"], _on_joints, 10)

        if b.lift:
            b.pub_lift = node.create_publisher(Float32, top["lift_position"], 10)
            node.create_subscription(Float32, top["lift_command"], lambda m: b.lift.command(m.data), 10)

    for k, b in enumerate(bots):
        connect(b, args.sensor_seed + k)

    def _door_services(d: dict) -> None:  # the main loop applies d["req"]: no USD edits inside a physics step
        def _ask(mode: str, res):
            d["req"] = mode
            res.success, res.message = True, mode
            return res

        name = f"/doors/{d['id']}"
        node.create_service(SetBool, f"{name}/open", lambda q, res: _ask("open" if q.data else "shut", res))
        node.create_service(Trigger, f"{name}/auto", lambda _q, res: _ask("auto", res))
        d["pub"] = node.create_publisher(Float32, f"{name}/position", 10)

    for d in doors:
        _door_services(d)

    def _lift_services(e: dict) -> None:
        def _call(k: int, res):
            res.success, res.message = e["state"].call(k)
            return res

        for k, f in enumerate(e["floors"]):
            node.create_service(Trigger, f"/elevators/{e['id']}/{f['name']}/call", lambda _q, res, k=k: _call(k, res))
        e["pub"] = node.create_publisher(String, f"/elevators/{e['id']}/status", 10)

    for e in lifts:
        _lift_services(e)

    def to_time(t: float):
        sec, nsec = stamp(t)
        return Time(sec=sec, nanosec=nsec)

    def _static(parent: str, child: str, xyz, q) -> TransformStamped:
        s = TransformStamped()
        s.header.frame_id, s.child_frame_id = parent, child
        s.transform.translation.x, s.transform.translation.y, s.transform.translation.z = map(float, xyz)
        s.transform.rotation.w, s.transform.rotation.x = float(q[0]), float(q[1])
        s.transform.rotation.y, s.transform.rotation.z = float(q[2]), float(q[3])
        return s

    n, rmin, rmax = int(lidar["rays"]), float(lidar["range_min"]), float(lidar["range_max"])
    for b in bots:
        statics = [_static(frames["base_link"], frames["base_scan"], b.scan_off, b.scan_q)]
        if b.arm:
            statics.append(_static(frames["base_link"], arm["base"], *b.arm_at))
        if cam and b is me:  # one message: /tf_static keeps only the last one (depth 1)
            statics += [_static(frames["base_link"], cfr["link"], cam_off, cam_q),
                        _static(cfr["link"], cfr["optical"], (0.0, 0.0, 0.0), OPTICAL_Q)]
        b.pub_tfs.publish(TFMessage(transforms=statics))
        b.local = ray_dirs(n) @ quat_to_rot(*b.scan_q).T  # rays in base_link
    sq = get_physx_scene_query_interface()
    scan_every, odom_every = every(physics_hz, float(lidar["hz"])), every(physics_hz, float(robot["odom_hz"]))
    st = {"t": 0.0, "k": 0, "cam_t": None, "cam_s": 0.0, "ncam": 0, "door_t": None, "people_t": None}

    def publish_camera(t_img: float) -> None:
        """The annotators' data as Image + CameraInfo, stamped with t_img, the sim time it shows."""
        import array

        c0 = time.perf_counter()
        rgb, depth = ann_rgb.get_data(), ann_depth.get_data()
        if rgb is None or depth is None or np.asarray(rgb).size == 0 or np.asarray(depth).size == 0:
            return  # nothing rendered yet
        rgb, depth = rgb8(rgb), depth_32fc1(depth)
        hdr_t = to_time(t_img)
        for pub, arr, enc, bpp in ((pub_img, rgb, "rgb8", 3), (pub_depth, depth, "32FC1", 4)):
            m = Image()
            m.header.stamp, m.header.frame_id = hdr_t, cfr["optical"]
            m.height, m.width = int(arr.shape[0]), int(arr.shape[1])
            m.encoding, m.is_bigendian, m.step = enc, 0, int(arr.shape[1]) * bpp
            m.data = array.array("B", arr.astype(arr.dtype.newbyteorder("<"), copy=False).tobytes())
            pub.publish(m)
        for pub in (pub_info, pub_dinfo):
            ci = CameraInfo()
            ci.header.stamp, ci.header.frame_id = hdr_t, cfr["optical"]
            ci.height, ci.width = chh, cw
            ci.distortion_model, ci.d = "plumb_bob", [0.0] * 5
            ci.k, ci.r, ci.p = ck, cr, cpm
            pub.publish(ci)
        st["cam_s"] += time.perf_counter() - c0
        st["ncam"] += 1

    def on_pre(dt, _ctx) -> None:
        if stop:
            return
        for _ in range(len(bots) * (6 if arm else 1)):  # an arm's controllers send some 100 commands a second
            rclpy.spin_once(node, timeout_sec=0)  # one callback each time
        for b in bots:
            if b.reset["w0"] is None:
                b.reset["w0"] = tuple(a.numpy().copy() for a in b.art.get_world_poses())
        for b in resets_now(bots, st["t"], 2 * robot.get("radius", 0.0)):
            b.reset = {"req": False, "w0": b.reset["w0"]}
            if sliding:
                apply_joint_reset(b.art, b.start)
            else:
                apply_reset(b.art, b.reset["w0"], b.n_dof)
            if b.arm:
                b.arm.reset()
                b.arm_targets = None
            if b.lift:
                b.lift.command(0.0)
            b.cmd["v"] = b.cmd["vy"] = b.cmd["w"] = 0.0
            b.prev, b.targets = None, [0.0] * b.n_dof  # apply_reset wrote zeros
            if b.drift:
                b.drift.reset()
        for e in lifts:
            s = e["state"]
            s.step(dt, e["door"], e["blocked"])
            if s.phase == "moving" or s.z != e.get("z"):
                e["z"] = s.z
                e["car"].Set(Gf.Vec3d(*e["center"], s.z))  # a kinematic body: PhysX moves it there in this step
                for b in bots:
                    if b.pos is not None and in_car(b.pos, e["center"], e["yaw_deg"], e["size"], s.z, e["height"]):
                        b.wake()
        for b in bots:
            tg = [0.0] * b.n_dof
            if sliding or b.arm:
                at = b.art.get_dof_positions().numpy()[0].astype(float)
            if sliding:
                speeds = slide_targets(b.cmd["v"], b.cmd["vy"], b.cmd["w"], at[b.i_drive[2]])
            else:
                speeds = wheel_targets(b.cmd["v"], b.cmd["w"], float(drive["wheel_radius"]), float(drive["wheel_separation"]))
            for i, s in zip(b.i_drive, speeds):
                tg[i] = s
            b.targets = write_targets(b.art, tg, b.targets, b.wake)
            if b.lift and b.lift.step(dt):
                b.wake()
                b.art.set_dof_position_targets([[b.lift.target]], dof_indices=b.i_lift)
            if b.arm:
                want = b.arm.targets(at[b.i_arm], st["t"], dt)
                if b.arm_targets is None or max(abs(x - y) for x, y in zip(want, b.arm_targets)) > 1e-6:
                    b.wake()
                    b.art.set_dof_position_targets([want], dof_indices=b.i_arm)
                    b.arm_targets = want

    def sense(b, t: float) -> None:
        """Robot b's /odom, /tf and /scan after a physics step."""
        pos, q = (a.numpy()[0].astype(float) for a in b.moves.get_world_poses())  # q: w, x, y, z
        pos, q = link_pose(pos, q, b.base_off, b.base_q)  # of base_link
        b.pos = pos
        yaw = yaw_of(q)
        b.tilt = max(b.tilt, tilt_deg(q))
        if b.p0 is None:
            b.p0 = (pos[0], pos[1], yaw)
        if st["k"] % odom_every == 0:
            ox, oy, oa = rel_pose(b.p0, pos, yaw)
            if b.pub_truth:
                g = Odometry()
                g.header.stamp, g.header.frame_id, g.child_frame_id = to_time(t), "ground_truth", frames["base_link"]
                g.pose.pose.position.x, g.pose.pose.position.y = ox, oy
                g.pose.pose.orientation.z, g.pose.pose.orientation.w = math.sin(oa / 2), math.cos(oa / 2)
                b.pub_truth.publish(g)
            if b.drift:
                ox, oy, oa = b.drift.step((ox, oy, oa))
            pv = b.prev
            v = vy = w = 0.0
            if pv:
                v, vy, w = odom_twist(pv[:3], (ox, oy, oa), t - pv[3])
            b.prev = (ox, oy, oa, t)
            o = Odometry()
            o.header.stamp, o.header.frame_id, o.child_frame_id = to_time(t), frames["odom"], frames["base_link"]
            o.pose.pose.position.x, o.pose.pose.position.y = ox, oy
            o.pose.pose.orientation.z, o.pose.pose.orientation.w = math.sin(oa / 2), math.cos(oa / 2)
            o.twist.twist.linear.x, o.twist.twist.angular.z = v, w
            if sliding:  # wheel odometry does not see a slip to the side
                o.twist.twist.linear.y = vy
            b.pub_odom.publish(o)
            tf = TransformStamped()
            tf.header, tf.child_frame_id = o.header, frames["base_link"]
            tf.transform.translation.x, tf.transform.translation.y = ox, oy
            tf.transform.rotation = o.pose.pose.orientation
            b.pub_tf.publish(TFMessage(transforms=[tf]))
        if st["k"] % scan_every == 0:
            c0 = time.perf_counter()
            org, dirs = scan_rays(pos, q, b.scan_off, b.local)
            o3 = (float(org[0]), float(org[1]), float(org[2]))
            dist = np.full(n, math.inf)
            b.load = on_lift(sq, lift, lift_height(b), pos, q, b.path) if b.lift and b.lift.target > 0 else set()

            def cast(o, d, length: float, own: bool, skip: set):
                return nearest_hit(sq, b.path, o, d, length, own, skip, b.load)

            for i in range(n):
                if optics:
                    dist[i] = trace(org, dirs[i], rmax, cast, lambda p: optics.get(p, ""), args.glass_seen_deg)
                    continue
                best = [math.inf]

                def hit(h, best=best) -> bool:
                    if not is_self_hit(h.rigid_body, b.path) and h.rigid_body not in b.load and h.distance < best[0]:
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
            if b.drop_rng:
                rng = drop_rays(rng, args.scan_drop, b.drop_rng)
            m.ranges = rng.astype(np.float32).tolist()
            m.intensities = scan_intensities(rng, rmin, rmax, float(lidar["intensity"])).astype(np.float32).tolist()
            b.pub_scan.publish(m)
            b.scan_s += time.perf_counter() - c0
            b.nscan += 1

    lift_every = every(physics_hz, 10.0)

    def on_post(dt, _ctx) -> None:
        if stop:
            return
        st["t"] += dt
        st["k"] += 1
        pub_clock.publish(Clock(clock=to_time(st["t"])))
        for b in bots:
            sense(b, st["t"])
            if b.lift and st["k"] % lift_every == 0:
                b.pub_lift.publish(Float32(data=lift_height(b)))
            if b.arm:
                j = JointState()
                j.header.stamp, j.name = to_time(st["t"]), arm_joints
                j.position = b.art.get_dof_positions().numpy()[0][b.i_arm].astype(float).tolist()
                j.velocity = b.art.get_dof_velocities().numpy()[0][b.i_arm].astype(float).tolist()
                b.pub_joints.publish(j)

    def doorway_blocked(e: dict) -> bool:
        """Something other than the elevator is between the room and the car on the car's floor."""
        f, a = e["floors"][e["state"].floor], math.radians(e["yaw_deg"])
        back = e["size"][1] / 2 + DOORWAY / 2 - 0.05  # from just inside the car over the sill into the wall
        own = (f["door"], f"/World/Elevators/{e['id']}")
        found = []

        def hit(h) -> bool:
            if h.rigid_body and not any(is_self_hit(h.rigid_body, p) for p in own) and "/Doors/" not in h.rigid_body:
                found.append(h.rigid_body)
            return not found

        sq.overlap_box((DOORWAY / 2, f["door_width"] / 2 - 0.02, 0.65),
                       (e["center"][0] - math.cos(a) * back, e["center"][1] - math.sin(a) * back, f["z"] + 0.70),
                       (0.0, 0.0, math.sin(a / 2), math.cos(a / 2)), hit, False)  # x, y, z, w
        return bool(found)

    def update_lifts() -> None:  # between physics steps: the doors, and what the state machines look at
        for e in lifts:
            s = e["state"]
            for k, f in enumerate(e["floors"]):
                want = s.want_open and k == s.floor
                if want != f["open"]:
                    f["open"] = want
                    for a in f["drives"]:
                        a.Set(f["travel"] if want else 0.0)
            f = e["floors"][s.floor]
            e["door"] = door_position([(a - b).GetLength() for a, b in zip(panel_positions(f), f["shut"])], f["travel"])
            e["blocked"] = s.phase == "closing" and doorway_blocked(e)

    def publish_lifts() -> None:
        pos = me.pos
        for e in lifts:
            s = e["state"]
            e["pub"].publish(String(data=json.dumps({
                "floor": e["floors"][s.floor]["name"], "target": e["floors"][s.target]["name"], "phase": s.phase,
                "door": round(e["door"], 3),
                "robot_floor": building_floors[floor_at(pos[2], [f["z"] for f in building_floors])]["name"],
                "robot_in_car": bool(in_car(pos, e["center"], e["yaw_deg"], e["size"], s.z, e["height"]))})))

    def update_people() -> bool:
        """Send everyone who has arrived (gave up, or is stuck) on, and publish where they are. False: a character is not alive."""
        import omni.anim.behavior.core as bh

        for p in people:
            if p["agent"] is None:
                p["agent"] = bh.acquire_interface().get_agent(p["path"])
            a = p["agent"]
            if not a:
                continue
            held = stands_still(p, st["t"], tuple(map(float, a.get_world_translation()))[:2])
            if held or p["task"] is None or a.get_task_status(p["task"]) != bh.BehaviorTaskStatus.RUNNING:
                p["task"] = a.move_to(Gf.Vec3d(*next(p["next"])))
        if not all(p["agent"] for p in people):
            return st["t"] < PEOPLE_WAIT_S
        if due(st["t"], st["people_t"], PEOPLE_HZ):
            st["people_t"] = st["t"]
            m = PoseArray()
            m.header.stamp, m.header.frame_id = to_time(st["t"]), "map"
            for p in people:
                q, at, ahead = Pose(), p["agent"].get_world_translation(), p["agent"].get_facing_direction()
                q.position.x, q.position.y, q.position.z = map(float, at)
                yaw = math.atan2(ahead[1], ahead[0])
                q.orientation.z, q.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
                m.poses.append(q)
            pub_people.publish(m)
        return True

    cbs = [SimulationManager.register_callback(on_pre, SimulationEvent.PHYSICS_PRE_STEP),
           SimulationManager.register_callback(on_post, SimulationEvent.PHYSICS_POST_STEP)]
    cleanup.insert(0, lambda: [SimulationManager.deregister_callback(c) for c in cbs])

    times: deque[float] = deque(maxlen=RENDER_LAG + 1)  # sim time after each update
    watch, dead, state = StallWatch(), False, "playing"
    if args.simulation_interfaces and run["control"] is None:
        run["control"] = sim_control(args, stop, run)
    t0 = pace = time.time()
    if run["t0"] is None:
        run["t0"] = t0
    answer()
    while not over():
        if not stop:
            rclpy.spin_once(node, timeout_sec=0)
        for d in doors:
            if d["req"]:
                d["mode"], d["req"] = d["req"], None
            want = d["mode"]
            if want == "auto" and args.door_range > 0 and any(
                    b.pos is not None and near_door(b.pos, d["shut"], d["bottom"], args.door_range) for b in bots):
                want = "open"
            if want != d["set"]:
                for a, v in zip(d["consts"], door_constants(want, d["travel"])):
                    a.Set(v)
                d["set"] = want
        if lifts and not stop:
            update_lifts()
        app.update()
        hang.beat()
        result["frames"] += 1
        was, state = state, "playing" if timeline.is_playing() else "stopped" if timeline.is_stopped() else "paused"
        if state != was:  # not by ros_run: say so, as /clock and the other topics are silent unless it plays
            print(f"ros_run: the timeline is {state} at sim time {st['t']:.2f} s", file=sys.stderr, flush=True)
        if dead := watch.update(st["t"], time.monotonic(), state == "paused"):
            break
        if people and not stop and not update_people():
            finish(1, f"--people: the characters did not come alive in {PEOPLE_WAIT_S:g} s; see the log")
        if (doors or lifts) and not stop and due(st["t"], st["door_t"], DOOR_HZ):
            st["door_t"] = st["t"]
            for d in doors:
                moved = [(a - b).GetLength() for a, b in zip(panel_positions(d), d["shut"])]
                d["pub"].publish(Float32(data=door_position(moved, d["travel"])))
            if me.pos is not None:
                publish_lifts()
        if cam and not stop:
            times.append(st["t"])
            t_img = render_time(times)
            if t_img is not None and due(t_img, st["cam_t"], float(cam["hz"])):
                st["cam_t"] = t_img
                publish_camera(t_img)
        if state == "paused":
            time.sleep(0.02)
            pace = time.time() - st["t"]  # the pause is not caught up with
        ahead = st["t"] - (time.time() - pace)  # never faster than real time
        if ahead > 0:
            time.sleep(ahead)
    if run["ask"] and not stop and not dead:
        hang.hold()
        return
    wall = time.time() - t0
    result["seconds"] = round(wall, 2)

    def ends() -> None:
        result["end"] = position()
        for o, b in zip(result.get("others", []), bots[1:]):
            o["end"] = position(b)

    cleanup.insert(0, ends)  # with the time limit of the cleanup
    result["stopped_by_signal"] = bool(stop)
    result["sim"] = round(st["t"], 2)
    result["rtf"] = round(st["t"] / max(wall, 1e-6), 3)
    result["render_hz"] = args.render_hz
    result["tilt_max_deg"] = round(max(b.tilt for b in bots), 3)
    result["scan_ms"] = round(sum(b.scan_s for b in bots) * 1e3 / max(sum(b.nscan for b in bots), 1), 2)
    if cam:
        result["ncam"] = st["ncam"]
        result["cam_ms"] = round(st["cam_s"] * 1e3 / max(st["ncam"], 1), 2)
    if dead and not stop:
        finish(3, f"the physics stopped at sim time {st['t']:.2f} s (timeline {state}); see the log for a PhysX error")
    finish(0)


if __name__ == "__main__":
    main()
