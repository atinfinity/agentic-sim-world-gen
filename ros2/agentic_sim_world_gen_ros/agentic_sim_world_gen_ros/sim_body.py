"""What the commands that let a robot carry something share (carry_eval, cart_eval): the thing in the simulator, the
base by /cmd_vel, and runs that go on after a failed one."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

import numpy as np

from . import arm_scene, bringup_eval
from .nav2_eval import EvalError

CARRIED = "carried"


class StageError(Exception):
    """A run ends here, the next one can go on."""


class SimBody:
    """/cmd_vel and the things that are moved about, by topics and services. nav: a Nav2Client, for the clock and the pose of the robot."""

    def __init__(self, nav: Any, topics: dict[str, str]):
        self._nav, self._topics = nav, topics
        self.entity = ""  # the thing that was put last
        self._entities: dict[str, str] = {}

    def _connect(self, n: Any) -> None:
        """More topics of the node n."""

    def __enter__(self) -> Self:
        import threading

        import rclpy
        from geometry_msgs.msg import Twist
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from simulation_interfaces.srv import GetEntityState, SetEntityState, SpawnEntity

        self._ctx = Context()
        rclpy.init(context=self._ctx)
        self._node = n = rclpy.create_node("agentic_sim_world_gen_ros_carry", context=self._ctx, enable_rosout=False, start_parameter_services=False)
        self._cmd_vel = n.create_publisher(Twist, self._topics.get("cmd_vel", "/cmd_vel"), 1)
        self._services = {t: n.create_client(t, name) for t, name in
                          ((SpawnEntity, "spawn_entity"), (GetEntityState, "get_entity_state"), (SetEntityState, "set_entity_state"))}
        self._connect(n)
        self._executor = SingleThreadedExecutor(context=self._ctx)
        self._executor.add_node(n)
        self._thread = threading.Thread(target=self._executor.spin, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        import rclpy

        self._executor.shutdown()
        self._thread.join(timeout=5.0)
        self._node.destroy_node()
        rclpy.shutdown(context=self._ctx)

    def ready(self) -> bool:
        return all(c.service_is_ready() for c in self._services.values())

    def wait(self, seconds: float) -> None:
        """Of sim time."""
        t0, w0 = self._nav.now(), time.monotonic()
        while self._nav.now() - t0 < seconds:
            if time.monotonic() - w0 > 60 + 20 * seconds:
                raise EvalError("/clock stands still")
            time.sleep(0.005)

    def _ask(self, kind: str, **fields: Any) -> Any:
        client = next(c for t, c in self._services.items() if t.__name__ == kind)
        future = client.call_async(client.srv_type.Request(**fields))
        end = time.monotonic() + 60
        while not future.done():
            if time.monotonic() > end:
                raise EvalError(f"no answer from {client.srv_name}")
            time.sleep(0.005)
        r = future.result()
        if r.result.result != r.result.RESULT_OK:
            raise EvalError(f"{client.srv_name}: {r.result.error_message}")
        return r

    def put(self, name: str, uri: str, at: np.ndarray) -> None:
        """The thing to this pose on the map, at rest; the first time it is added to the scene."""
        from geometry_msgs.msg import PoseStamped

        if name in self._entities:
            self.entity = self._entities[name]
            self.move(self.entity, at)
            return
        self.entity = self._entities[name] = self._ask("SpawnEntity", name=name, uri=uri, initial_pose=PoseStamped(pose=_message(at))).entity_name
        self.wait(1.0)

    def move(self, entity: str, at: np.ndarray) -> None:
        """Something of the scene to this pose on the map, at rest."""
        from simulation_interfaces.msg import EntityState

        self._ask("SetEntityState", entity=entity, state=EntityState(pose=_message(at)))
        self.wait(1.0)

    def where(self, entity: str = "") -> np.ndarray:
        """The pose of the thing that was put last on the map, or of something else: by the name it was put with, or that of the scene."""
        p = self._ask("GetEntityState", entity=self._entities.get(entity, entity) or self.entity).state.pose
        return arm_scene.pose((p.position.x, p.position.y, p.position.z),
                              arm_scene.from_quaternion(p.orientation.x, p.orientation.y, p.orientation.z, p.orientation.w))


def _message(at: np.ndarray) -> Any:
    from geometry_msgs.msg import Point, Pose, Quaternion

    x, y, z, w = arm_scene.to_quaternion(at[:3, :3])
    return Pose(position=Point(**dict(zip("xyz", map(float, at[:3, 3])))), orientation=Quaternion(x=x, y=y, z=z, w=w))


def repeat(starts: list[Any], run: Callable[[Any], dict[str, Any]], check: Callable[[], None], alive: Callable[[], None],
           recover: Callable[[], str | None], out: dict[str, Any], path: Path, ok: str = CARRIED, every: bool = False) -> None:
    """A run from each of the starts; out["runs"] is written to path after each. check() raises EvalError once something has ended,
    alive() when Nav2 does not answer: a run that ends with it is not the robot's failure. recover() makes ready for the next run
    after a failed one (every: after each), or says why it cannot (out["next"]). ok: the status of a run that did not fail."""
    for k, start in enumerate(starts, 1):
        row = run(start)
        check()
        if row["status"] != ok:
            alive()
        out["runs"].append(row)
        bringup_eval.write_json(path, out)
        what = f", {row['thing']}" if "thing" in row else ""
        print(f"run {k}/{len(starts)}{what}: {row['status']}" + (f" ({row['stage']}: {row['error']})" if row["error"] else ""), file=sys.stderr, flush=True)
        if (every or row["status"] != ok) and k < len(starts) and (why := recover()):
            out["next"] = why
            bringup_eval.write_json(path, out)
            return
