"""ROS 2 action server /generate_world (GenerateWorld in agentic_sim_world_gen_interfaces): see generate.py for the stages.

Parameters: cli_command (how to run the agentic-sim-world-gen CLI), output_root (where the scenes go).
"""

from __future__ import annotations

import math
import os
import shlex
import threading
from pathlib import Path

import rclpy
from agentic_sim_world_gen_interfaces.action import GenerateWorld
from agentic_sim_world_gen_interfaces.msg import Place
from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import ExternalShutdownException, MultiThreadedExecutor
from rclpy.node import Node

from .generate import Canceled, StageError, generate


def place_msg(p: dict) -> Place:
    m = Place(name=p["name"], kind=p["kind"])
    m.pose.position.x, m.pose.position.y = float(p["x"]), float(p["y"])
    m.pose.position.z = float(p.get("z") or 0.0)
    yaw = math.radians(float(p.get("yaw_deg") or 0.0))
    m.pose.orientation.z, m.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
    return m


class GenerateWorldServer(Node):
    def __init__(self) -> None:
        super().__init__("generate_world_server")
        self.declare_parameter("cli_command", "agentic-sim-world-gen")
        self.declare_parameter("output_root", os.environ.get("AGENTIC_SIM_WORLD_GEN_OUT") or "~/agentic_sim_world_gen_scenes")
        self._busy = threading.Lock()
        self._server = ActionServer(
            self, GenerateWorld, "generate_world", self._execute, callback_group=ReentrantCallbackGroup(),
            goal_callback=self._goal, cancel_callback=lambda _: CancelResponse.ACCEPT)

    def _goal(self, _request) -> GoalResponse:
        # not taken here: rclpy drops an accepted goal without running it when its client has gone
        if self._busy.locked():
            self.get_logger().warning("goal rejected: another world is being made")
            return GoalResponse.REJECT
        return GoalResponse.ACCEPT

    def _execute(self, handle) -> GenerateWorld.Result:
        if not self._busy.acquire(blocking=False):  # two goals at the same moment
            handle.abort()
            return GenerateWorld.Result(failed_stage="input", message="another world is being made")
        try:
            return self._generate(handle)
        finally:
            self._busy.release()

    def _generate(self, handle) -> GenerateWorld.Result:
        g, res = handle.request, GenerateWorld.Result()
        root = Path(self.get_parameter("output_root").value).expanduser()

        def on_stage(stage: str, number: int, total: int) -> None:
            self.get_logger().info(f"{number}/{total} {stage}")
            handle.publish_feedback(GenerateWorld.Feedback(stage=stage, number=number, total=total))

        try:
            out = generate(shlex.split(self.get_parameter("cli_command").value), root, g.spec, g.name, g.robot,
                           g.start, g.camera, g.replace, on_stage,
                           stopped=lambda: handle.is_cancel_requested or not rclpy.ok())
        except Canceled:
            self.get_logger().info("canceled")
            res.message = "canceled"
            if rclpy.ok():
                handle.canceled()
            return res
        except Exception as e:  # any failure is a result: the server stays up
            res.failed_stage = e.stage if isinstance(e, StageError) else "input"
            res.log_path = getattr(e, "log_path", "")
            res.message = e.message if isinstance(e, StageError) else f"{type(e).__name__}: {e}"
            self.get_logger().error(f"{res.failed_stage}: {res.message}")
            handle.abort()
            return res
        res.success = True
        res.scene_dir, res.log_path = out["scene_dir"], out["log_path"]
        res.package_name, res.package_path = out["package_name"], out["package_path"]
        res.places = [place_msg(p) for p in out["places"]]
        handle.succeed()
        return res


def main() -> None:
    rclpy.init()
    node = GenerateWorldServer()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    try:
        executor.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        rclpy.try_shutdown()  # ends a running stage (see stopped)


if __name__ == "__main__":
    main()
