"""open_eval: a robot with an arm drives to a piece of furniture and opens a drawer or a door of it, again and again.

    open_eval SCENE --object chest --runs 10 --isaac-python <venv>/bin/python

Nav2 drives the base, MoveIt 2 plans the arm. A run is: drive there, take the handle, pull the part open along its joint, let go. The
part counts as opened when it stands at least OPENED of the way open after the arm has gone back. Where the parts, their handles and the
robot are comes from the scene and the simulator, not from a camera: this measures the driving, the planning, the grip and the pull.

The furniture needs parts that move (in the search results: `moving_parts`) and a handle that fits between the fingers.
The physics is computed on the CPU (cpu:=true): on the GPU a door that was put back jumps open when the hand touches it, and slips.
It needs `agentic-sim-world-gen moveit-scene SCENE` and `agentic-sim-world-gen ros2-pkg SCENE` of a scene with --model ridgeback_franka, and MoveIt's packages, as
carry_eval does."""

from __future__ import annotations

import argparse
import itertools
import math
import random
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import arm_scene, bringup_eval, openings, outputs
from .arm_client import JOINTS, ArmClient
from .arm_scene import Mesh, pose, turned
from .carry_eval import (
    BEFORE,
    CARRY,
    CLOSE_DEG,
    CLOSE_M,
    FINGERS_OPEN,
    TRIES,
    Robot,
    Task,
    around,
    chain,
    check_moveit,
    deck,
    move_group,
    planning_scene,
)
from .floors_eval import check_alive
from .nav2_eval import (
    LOCALIZATION_NEXT,
    NOT_READY_NEXT,
    READY_POLL_S,
    EvalError,
    _reset_start,
    _transient,
    _wait_localized,
    _wait_ready,
)
from .openings import Handle, Part
from .outputs import OutputsError
from .sim_body import StageError, repeat

EVAL_DIR, FILE = "nav2_eval", "open.json"
STAGES = ("drive", "take", "pull", "let go")
OPENED = 0.8  # of the way asked for
PULL = {"slide": 0.25, "turn": 60.0}  # [m], [deg]
HEIGHT = 0.8  # [m] of several drawers the one with its handle next to this
THIN = 0.004  # [m] fingers closer than this hold nothing
SHUT_OFF = {"slide": 0.01, "turn": 2.0}  # [m], [deg] a part that was put back is shut up to this
AT = 0.1  # [m] a way that ends further off the place does not reach it: the planner takes a free spot up to 0.5 m from it
LEAST = {"slide": 0.05, "turn": 10.0}  # [m], [deg] to open: OPENED of it is well over SHUT_OFF
ROUND = 0.03  # [m] around an open part that the arm keeps clear of on its way home: a door closes when it is touched
HOMES = 3  # plans of the way home before a way to open the part is given up: they are made at random, and some brush against it
OPEN_TRIES = 2 * TRIES  # from many places only one of the two ways to turn the hand can work
MARGIN = 0.02  # [m] between the base and the furniture where a run stops the furthest off
LOOK = 40  # places to stand that are tried with a plan
Stand = tuple[float, float, float]


class Opening(Task):
    """What a run does, for one part of one piece of furniture."""

    def __init__(self, nav: Any, robot: Any, arm: Any, rest: dict[str, Mesh], footprint: list[list[float]], part: Part, handle: Handle,
                 to: float, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        super().__init__(nav, robot, arm, rest, footprint, {}, clock, sleep)
        self.part, self.handle, self.to = part, handle, to
        self.shut: np.ndarray | None = None  # the pose of the part when it is
        self.free = openings.FREE  # [m] around the base where it stands
        self.off = (CLOSE_M, math.radians(CLOSE_DEG))  # how far from its place it may stop: along x and y each, and turned

    def scene(self, amount: float | None = 0.0, base: np.ndarray | None = None, clear: float = 0.0) -> np.ndarray:  # type: ignore[override]
        """Tell MoveIt what is around the arm: with the part this far open, None: without it, for the hand moves it. clear: [m] around it."""
        mount = self._mount()
        base = self.robot.arm_base() if base is None else base
        meshes = dict(self.meshes)
        if amount is not None:
            m = openings.moved(self.part.mesh, openings.opened(self.part, amount))
            meshes[self.part.path] = openings.wide(m, clear) if clear else m
        self.arm.set_scene(around(meshes, base), {"robot_base": deck(self.footprint, mount)})
        return np.linalg.inv(base)

    def amount(self) -> float:
        """How far the part is open now [m or deg]."""
        return openings.amount(self.part, self.shut, self.robot.where(self.part.path))

    def close(self) -> None:
        """The part back to where it was at the start."""
        self.robot.move(self.part.path, self.shut)
        if abs(a := self.amount()) > SHUT_OFF[self.part.kind]:
            raise EvalError(f"{self.part.name} does not go shut: it is {a:.2f} {self.part.unit} open")

    def hands(self, flip: bool) -> tuple[np.ndarray, np.ndarray, list[np.ndarray], np.ndarray]:
        """The hand before the handle, at it, on the way open, and back from it."""
        h = self.handle
        turn = openings.hand(h, flip)
        way = openings.way(self.part, h, turn, self.to)
        return pose(h.at + BEFORE * h.out, turn), pose(h.at, turn), way, way[-1] @ pose((0.0, 0.0, -BEFORE))

    def plan(self, flip: bool, start: list[float], base: np.ndarray | None = None) -> list[Any] | None:
        """The paths of a whole run: to the handle, at it, open, back. There is one home from there; let_go() plans it."""
        before, at, way, back = self.hands(flip)
        inv = self.scene(0.0, base)
        first = chain([lambda q: self.arm.to_pose(q, inv @ before), lambda q: self.arm.straight(q, inv @ at)], start)
        if first is None:
            return None
        self.scene(None, base)
        pull = self.arm.straight(first[-1][-1][1], *(inv @ w for w in way))
        if pull is None:
            return None
        self.scene(self.to, base)
        if (off := self.arm.straight(pull[-1][1], inv @ back)) is None:
            return None
        self.scene(self.to, base, ROUND)
        home = any(self.arm.to_joints(off[-1][1], list(CARRY)) for _ in range(HOMES))
        return [*first, pull, off] if home else None

    def folds(self, at: Stand) -> bool:
        """Is there room for the arm at CARRY next to the open part, wherever the base stops?"""
        m, a = self.off
        for dx, dy, turn in itertools.product((-m, m), (-m, m), (-a, a)):
            self.scene(self.to, pose((at[0] + dx, at[1] + dy, 0.0), turned(at[2] + turn)) @ self._mount(), ROUND)
            if not self.arm.free(list(CARRY)):
                return False
        return True

    def find_stand(self, reach: Callable[[Stand], bool] = lambda at: True) -> Stand | None:
        """A place for the base from which the arm can do all of it, and to which Nav2 has a way (reach)."""
        mount = self._mount()
        top = deck(self.footprint, mount)[1][2]
        before, at, way, _ = self.hands(False)
        for x, y, yaw in openings.stands(self.handle, [before, at, *way], [*self.meshes.values(), *openings.swept(self.part, self.to)],
                                         self.footprint, mount, top, self.free)[:LOOK]:
            base = pose((x, y, 0.0), turned(yaw)) @ mount
            if self.folds((x, y, yaw)) and reach((x, y, yaw)) and any(self.plan(flip, list(CARRY), base) for flip in (False, True, False, True)):
                return x, y, yaw
        return None

    def take(self) -> list[Any]:
        """The hand around the handle, closed. Returns the paths that are left. They are planned before the arm moves; the way home is not (let_go)."""
        paths = self._planned("open", lambda flip: self.plan(flip, self.robot.arm()), thing=self.part.name, tries=OPEN_TRIES)
        self.robot.fingers(FINGERS_OPEN)
        for p in paths[:2]:
            self.robot.play(p)
        if self.robot.fingers(0.0) < THIN:
            raise StageError("there is nothing between the fingers")
        return paths[2:]

    def pull(self, path: Any) -> float:
        """The part open along this path. Returns how far the hand has it."""
        self.robot.play(path)
        if (held := self.amount()) < OPENED * self.to:
            raise StageError(f"{self.part.name} is {held:.2f} of {self.to:g} {self.part.unit} open with the hand where it should end")
        return held

    def let_go(self, off: Any) -> float:
        """The hand off the handle along this path, and home around the part where it stands now. Returns how far it stays open."""
        self.robot.fingers(FINGERS_OPEN)
        self.robot.play(off)
        self.scene(self.amount(), clear=ROUND)
        self.robot.play(self._planned("get home from", lambda flip: self.arm.to_joints(self.robot.arm(), list(CARRY)), thing=self.part.name))
        if (left := self.amount()) < OPENED * self.to:
            raise StageError(f"{self.part.name} did not stay open: {left:.2f} of {self.to:g} {self.part.unit}")
        return left

    def run(self, stand: Stand) -> dict[str, Any]:  # type: ignore[override]
        """One run from this place; the part is shut and the robot at its start."""
        row: dict[str, Any] = {"stand": [round(v, 3) for v in stand], "status": "failed", "stage": None, "error": "", "times": {},
                               "held": None, "opened": 0.0}
        left: list[Any] = []

        def pull() -> None:
            try:
                self.pull(left[0])
            finally:
                row["held"] = round(self.amount(), 3)

        t0 = self.nav.now()
        for stage, do in zip(STAGES, (lambda: self.stand(*stand), lambda: left.extend(self.take()), pull, lambda: self.let_go(left[1]))):
            t = self.nav.now()
            try:
                do()
            except StageError as e:
                row.update(stage=stage, error=str(e))
                break
            finally:
                row["times"][stage] = round(self.nav.now() - t, 1)
        row["elapsed_s"] = round(self.nav.now() - t0, 1)
        row["opened"] = round(self.amount(), 3)
        if row["stage"] is None:
            row["status"] = "opened"
        return row


def parts_of(scene: str, name: str, only: str | None) -> tuple[dict[str, Mesh], list[tuple[Part, Handle]]]:
    """What stands in the scene without the parts of the furniture `name` that can be pulled, and those, the best first.
    EvalError says what is missing."""
    file, made = planning_scene(outputs.resolve_scene(scene))
    if "moving" not in made:
        raise EvalError(f"{file.with_suffix('.json')} does not say what opens: run agentic-sim-world-gen moveit-scene {file.parent.parent}")
    rest, parts = openings.split(arm_scene.read(file), made["moving"])
    mine = [p for p in parts if p.object == name]
    if not mine:
        there = ", ".join(sorted({p.object for p in parts})) or "none; search for furniture with drawers or doors as parts"
        raise EvalError(f"no {name!r} with a drawer or a door that moves; there are: {there}")
    if only is not None and only not in {p.name for p in mine}:
        raise EvalError(f"{name} has no part {only!r}; it has: {', '.join(p.name for p in mine)}")
    good = [(p, h) for p in mine if only in (None, p.name) and (h := openings.handle(p)) is not None]
    if not good:
        raise EvalError(f"no handle on {only or name} that sticks out and fits between the fingers of the hand")
    good.sort(key=lambda g: (g[0].kind != "slide", round(abs(g[1].at[2] - HEIGHT), 2)))
    return {**rest, **{p.path: p.mesh for p in parts}}, good


def starts(stand: Stand, runs: int, spread: float, turn: float, seed: int) -> list[Stand]:
    """Where the base stands in each run: up to `spread` [m] to each side and to the front, and `turn` [deg] off."""
    r = random.Random(seed)
    x, y, yaw = stand
    return [(x + r.uniform(-spread, spread), y + r.uniform(-spread, spread), yaw + math.radians(r.uniform(-turn, turn))) for _ in range(runs)]


def package(scene: str) -> tuple[dict[str, Any], Path, dict[str, Any]]:
    """The ROS 2 package of the scene, its folder and its robot. EvalError if they are not made for this."""
    pkg = outputs.ros2_package(scene)
    d = Path(pkg["scene"])
    robot = outputs._load(d / "ros" / "robot.json")
    if tuple((robot.get("arm") or {}).get("joints", ())) != JOINTS or not robot.get("footprint"):
        raise EvalError("the robot has no Franka arm on a base: run agentic-sim-world-gen add-robot --model ridgeback_franka and agentic-sim-world-gen ros2-pkg")
    if '"--cpu"' not in (Path(pkg["path"]) / "launch" / "bringup.launch.py").read_text():
        raise EvalError(f"the package {pkg['name']} is from before: run agentic-sim-world-gen ros2-pkg and colcon build again")
    # without these two the handle slips out of the fingers
    if "self.due" not in (Path(pkg["path"]) / "isaac" / "ros_run.py").read_text():
        raise EvalError(f"the package {pkg['name']} is from before: run agentic-sim-world-gen ros2-pkg and colcon build again")
    if "RubberMaterial" not in (d / "ros" / "robot.usda").read_text():
        raise EvalError("the fingers of the robot are not of rubber (it is from before): run agentic-sim-world-gen add-robot --model ridgeback_franka "
                        "again, with the options it was made with")
    return pkg, d, robot


def wait_ready(nav: Any, arm: Any, body: Any, check: Callable[[], None], deadline: float, log: Path, clock: Callable[[], float],
               sleep: Callable[[float], None]) -> Callable[[Stand], bool]:
    """Waits until MoveIt, the simulator and Nav2 answer. Returns whether Nav2 has a way to a place."""
    while not (arm.ready() and body.ready()):
        check()
        if clock() >= deadline:
            raise EvalError(f"move_group, /joint_states or the simulation_interfaces services are missing; log {log}")
        sleep(READY_POLL_S)

    def reach(at: Stand) -> bool:
        there = {"x": at[0], "y": at[1], "yaw_deg": math.degrees(at[2])}
        while _transient(plan := _wait_ready(nav, there, clock, sleep)[0]):
            check()
            if clock() >= deadline:
                raise EvalError(NOT_READY_NEXT)
            sleep(READY_POLL_S)
        check()
        return bool(plan.get("ok")) and math.dist(plan["end"], at[:2]) <= AT

    x, y, deg = nav.true_pose()
    reach((x, y, math.radians(deg)))
    if not _wait_localized(nav, sleep)[0]:
        raise EvalError(LOCALIZATION_NEXT)
    return reach


def evaluate(scene: str, isaac_python: str, name: str, only: str | None, runs: int, to: float | None = None, spread: float = 0.03,
             turn: float = 3.0, seed: int = 0, *, clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """All runs in one bringup. open.json is written after each."""
    pkg, d, robot = package(scene)
    check_moveit()
    meshes, good = parts_of(scene, name, only)
    bringup_eval.check_free()
    path = d / EVAL_DIR / FILE
    path.parent.mkdir(exist_ok=True)
    out: dict[str, Any] = {"scene": str(d), "object": name, "seed": seed, "runs": []}
    bringup_eval.write_json(path, out)
    with (bringup_eval.bringup(pkg, scene, isaac_python, args={"simulation_interfaces": "true", "cpu": "true"}, clock=clock, sleep=sleep) as (nav, deadline),
          move_group(path.with_name("move_group.log")) as check_planner, ArmClient() as arm, Robot(nav, robot["topics"]) as body):
        def check() -> None:
            bringup_eval.check_running()
            check_planner()

        reach = wait_ready(nav, arm, body, check, deadline, path.with_name("move_group.log"), clock, sleep)
        for part, handle in good:
            goal = min(PULL[part.kind] if to is None else to, part.opens)
            if goal < LEAST[part.kind]:
                raise EvalError(f"{part.name} has to open by {LEAST[part.kind]:g} {part.unit} or more, not {goal:g}")
            print(f"{part.name}: looking for a place to stand", file=sys.stderr, flush=True)
            task = Opening(nav, body, arm, {k: m for k, m in meshes.items() if k not in (part.path, *part.carries)}, robot["footprint"], part, handle, goal, clock, sleep)
            task.free = max(openings.FREE, spread * math.sqrt(2) + math.sin(math.radians(turn)) * float(np.abs(robot["footprint"]).max()) + MARGIN)
            task.off = (spread + CLOSE_M, math.radians(turn + CLOSE_DEG))
            if (stand := task.find_stand(reach)) is not None:
                break
            print(f"{part.name}: no place to stand that Nav2 reaches and from which the arm opens it by {goal:g} {part.unit}", file=sys.stderr, flush=True)
        else:
            raise EvalError(f"the arm can open no part of {name} from a free place next to it (a smaller --by needs less room)")
        out.update(part=part.name, kind=part.kind, unit=part.unit, to=goal, handle=[round(float(v), 3) for v in handle.at],
                   stand=[round(v, 3) for v in stand])
        bringup_eval.write_json(path, out)
        there = {"x": stand[0], "y": stand[1], "yaw_deg": math.degrees(stand[2])}
        task.shut = body.where(part.path)
        try:
            task.stow()
        except StageError as e:
            raise EvalError(f"the arm did not get to its carrying pose: {e}") from e

        def recover() -> str | None:
            body.fingers(FINGERS_OPEN)
            if (why := _reset_start(nav, clock, sleep)) is not None:
                return f"the robot did not get back to its start ({why})"
            try:
                task.close()
                task.stow()
            except EvalError as e:
                return str(e)
            except StageError as e:
                return f"the arm did not get back to its carrying pose: {e}"
            return None

        repeat(starts(stand, runs, spread, turn, seed), task.run, check, lambda: check_alive(nav, there, clock, sleep), recover, out, path,
               ok="opened", every=True)
    return {**out, "open_json": str(path)}


def table(r: dict[str, Any]) -> str:
    def far(v: float | None) -> str:
        return "-" if v is None else f"{v:.3f}" if r["unit"] == "m" else f"{v:.1f}"

    return bringup_eval.columns(
        ("run", "status", "failed in", f"held [{r['unit']}]", f"opened [{r['unit']}]", "time [s]", *STAGES),
        [(str(k), row["status"], row["stage"] or "-", far(row["held"]), far(row["opened"]), f"{row['elapsed_s']:.0f}",
          *(f"{row['times'][s]:.0f}" if s in row["times"] else "-" for s in STAGES)) for k, row in enumerate(r["runs"], 1)])


def summary(r: dict[str, Any]) -> str:
    ok = [row for row in r["runs"] if row["status"] == "opened"]
    return (f"{r['object']} {r['part']}: opened {len(ok)}/{len(r['runs'])}"
            + (f", median {statistics.median(row['opened'] for row in ok):.{2 if r['unit'] == 'm' else 0}f} of {r['to']:g} {r['unit']}" if ok else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="open_eval", description="a robot with an arm drives to a piece of furniture and opens a drawer or a door")
    ap.add_argument("scene", help="folder of the scene (or its name under $AGENTIC_SIM_WORLD_GEN_OUT)")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--object", required=True, metavar="ID", help="the furniture of the scene, e.g. a chest")
    ap.add_argument("--part", metavar="NAME", help="its drawer or door, by the name in moveit/<scene>.json (default: a drawer the arm can open)")
    ap.add_argument("--by", type=float, help=f"how far to open the --part: a drawer in m, a door in deg (default {PULL['slide']} m, {PULL['turn']:g} deg)")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--spread", type=float, default=0.03, help="the base stops up to this far off its place [m]")
    ap.add_argument("--turn", type=float, default=3.0, help="and turned by up to this [deg]")
    ap.add_argument("--seed", type=int, default=0, help="which places and turns")
    a = ap.parse_args(argv)
    if a.runs < 1 or not 0 <= a.spread <= 0.05 or not 0 <= a.turn <= 10 or (a.by is not None and not a.by > 0):
        ap.error("--runs takes numbers from 1 on, --spread 0 to 0.05, --turn 0 to 10, --by more than 0")
    if a.by is not None and a.part is None:
        ap.error("--by needs --part: it is m for a drawer and deg for a door")
    bringup_eval.stop_on_signals()
    try:
        r = evaluate(a.scene, a.isaac_python, a.object, a.part, a.runs, a.by, a.spread, a.turn, a.seed)
    except (EvalError, OutputsError) as e:
        print(f"open_eval: {e}", file=sys.stderr)
        return 1
    print(table(r), summary(r), sep="\n\n")
    if "next" in r:
        print(f"stopped after {len(r['runs'])} of {a.runs} runs: {r['next']}")
    print(r["open_json"])
    return 1 if "next" in r else 0


if __name__ == "__main__":
    sys.exit(main())
