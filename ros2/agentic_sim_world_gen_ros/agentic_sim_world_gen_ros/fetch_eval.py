"""fetch_eval: a robot with an arm opens the door of a refrigerator, takes a box out of it and puts it on a table, again and again.

    fetch_eval SCENE --from fridge --to table --runs 10 --isaac-python <venv>/bin/python

It is open_eval and carry_eval in one. A run is: drive to the door and pull it open, take the box from behind it, drive to the
table, put the box down. Any furniture with a door as a part, a handle on it and a surface behind it will do. While the arm is inside, the
door is in MoveIt's planning scene as far open as it stands. Nav2 does not know that the door is open: the base goes to and from the
place where it takes the box on a straight line that is checked against the door beforehand.

Where the box, the door and the robot are comes from the simulator, not from a camera. It needs what carry_eval and open_eval need; the
physics is computed on the CPU, as for open_eval."""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import time
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np

from . import arm_scene, bringup_eval, openings, outputs
from .arm_client import ArmClient
from .arm_scene import Mesh, Spot, pose, turned
from .carry_eval import (
    BACK,
    BEFORE,
    CARRY,
    EVAL_DIR,
    FINGERS_OPEN,
    INSET,
    LIFT,
    Robot,
    Task,
    check_moveit,
    deck,
    move_group,
    named,
    standing,
    starts,
    surface,
    toward,
    write_box,
)
from .floors_eval import check_alive
from .nav2_eval import EvalError, _reset_start
from .open_eval import LEAST, LOOK, Opening, Stand, package, parts_of, wait_ready
from .openings import Handle, Part
from .outputs import OutputsError
from .sim_body import StageError, repeat

FILE = "fetch.json"
STAGES = ("open", "take", "drive", "put")
BY = 85.0  # [deg] the door opens: at 60 it is still in the way of the arm
ROOM = 0.2  # [m] free above the surface in there: the box lifted by LIFT, and the hand
SPREAD = 0.03  # [m]
BESIDE = 0.02  # [m] between the base and what is there while it creeps
ASIDE = 0.02  # [m] around the open door that the arm and the base keep clear of: it closes when it is touched
TURNING = 0.05  # [m] around the robot, whichever way it is turned, where Nav2 takes over
TALL = 1.6  # [m] the robot with the arm at CARRY is lower
STEP_S = 0.3  # between the places on the way that are checked


def course(at: Stand, to: Stand) -> Iterator[Stand]:
    """Where the base is while it creeps from one place to another, both included."""
    while (v := toward(at, to)) is not None:
        yield at
        at = (at[0] + v[0] * STEP_S, at[1] + v[1] * STEP_S, at[2] + v[2] * STEP_S)
    yield to


def inside(part: Part, handle: Handle, to: float, name: str, meshes: dict[str, Mesh], spread: float) -> Spot | None:
    """The place for the box behind the door when it is `to` open. meshes: all but the door."""
    lo, hi = part.mesh.points.min(axis=0), part.mesh.points.max(axis=0)
    x, y, _ = (lo + hi) / 2 + 1.2 * handle.out
    others = [openings.moved(part.mesh, openings.opened(part, to)), *(m for k, m in meshes.items() if k != name)]
    level = (max(float(lo[2]), arm_scene.LEVEL[0]), min(float(hi[2]), arm_scene.LEVEL[1]))
    return arm_scene.spot(meshes[name], float(x), float(y), math.atan2(-handle.out[1], -handle.out[0]), ROOM, INSET["from"], spread, others, level)


class Fetch:
    """What a run does. door: how it opens; task: the box, from behind the door to the table."""

    def __init__(self, door: Opening, task: Task):
        self.door, self.task, self.robot, self.arm, self.nav = door, task, door.robot, door.arm, door.nav
        self.at: dict[str, Stand] = {}  # where the base is to open, to take, and where Nav2 has it back
        self.held = np.eye(4)  # the box from the hand, as it is meant to be taken

    def ajar(self, amount: float) -> None:
        """The task has the door this far open from now on, with ASIDE around it."""
        door = openings.moved(self.door.part.mesh, openings.opened(self.door.part, amount))
        self.task.meshes = {**self.door.meshes, self.door.part.path: openings.wide(door, ASIDE)}

    def clear(self, a: Stand, b: Stand, held: np.ndarray | None = None) -> bool:
        """Does the robot touch nothing while it creeps from a to b, the arm at CARRY?"""
        mount = self.door._mount()
        top = deck(self.door.footprint, mount)[1][2]
        half = tuple(float(v) + BESIDE for v in np.abs(self.door.footprint).max(axis=0))
        for at in course(a, b):
            if any(openings.hits(m, at, half, (0.03, top + 0.03)) for m in self.task.meshes.values()):
                return False
            self.task.scene(held=held, base=pose((*at[:2], 0.0), turned(at[2])) @ mount)
            if not self.arm.free(list(CARRY)):
                return False
        return True

    def way_out(self, at: Stand, held: np.ndarray) -> Stand | None:
        """Straight back from the door, to where the robot can turn on the spot."""
        r = float(np.hypot(*np.abs(self.door.footprint).max(axis=0))) + TURNING
        for d in np.arange(0.0, 1.6, 0.1):
            to = (at[0] + d * self.door.handle.out[0], at[1] + d * self.door.handle.out[1], at[2])
            if not any(openings.hits(m, to, (r, r), (0.03, TALL)) for m in self.task.meshes.values()):
                return to if self.clear(at, to, held) else None
        return None

    def find_stands(self, reach: Callable[[Stand], bool] = lambda at: True) -> str:
        """Fills self.at. Returns "" or what there is no place for."""
        if (first := self.door.find_stand(reach)) is None:
            return "open it"
        self.ajar(self.door.to)
        spot, mount = self.task.spots["from"], self.door._mount()
        box = standing(spot, spot.x, spot.y, spot.yaw)
        f, up = np.array([math.cos(spot.yaw), math.sin(spot.yaw), 0.0]), np.array([0.0, 0.0, LIFT])
        grip, hand = (box @ [*self.task.thing.grip, 1.0])[:3], arm_scene.level_hand(spot.yaw)
        held = np.linalg.inv(pose(grip, hand)) @ box
        poses = [pose(p, hand) for p in (grip - BEFORE * f, grip, grip + up, grip + up - BACK * f)]
        for at in [first, *openings.stands(Handle(grip, -f, False), poses, list(self.task.meshes.values()), self.door.footprint, mount,
                                           deck(self.door.footprint, mount)[1][2])][:LOOK]:
            base = pose((*at[:2], 0.0), turned(at[2])) @ mount
            if (self.clear(first, at) and (out := self.way_out(at, held)) is not None
                    and any(self.task.grasp(box, flip, list(CARRY), base) for flip in (False, True, False, True))):
                self.at, self.held = {"open": first, "take": at, "out": out}, held
                return ""
        return "take the box with the door open, after it has opened it from the first place it found"

    def open(self) -> float:
        self.door.stand(*self.at["open"])
        left = self.door.take()
        self.door.pull(left[0])
        return self.door.let_go(left[1])

    def creep(self, way: Callable[[Stand], Stand | None]) -> None:
        """To where `way` says from here. The places were chosen for a door that opens all the way: look again how it stands now."""
        self.ajar(now := self.door.amount())
        x, y, deg = self.nav.true_pose()
        if (to := way((x, y, math.radians(deg)))) is None:
            raise StageError(f"no free way past {self.door.part.name} as it stands now, {now:.0f} of {self.door.to:g} deg open")
        self.robot.creep(*to)

    def take(self) -> None:
        self.creep(lambda here: self.at["take"] if self.clear(here, self.at["take"]) else None)
        self.task.take()

    def drive(self) -> None:
        self.creep(lambda here: self.way_out(here, self.held))
        self.task.held()  # lost on the way out: Nav2 need not start
        self.task.carry()

    def run(self, box: np.ndarray) -> dict[str, Any]:
        """One run with the box put to this pose first; the door is shut and the robot at its start."""
        self.task.place(box)
        row: dict[str, Any] = {"box": [round(float(v), 3) for v in box[:3, 3]], "status": "failed", "stage": None, "error": "", "times": {}}
        t0 = self.nav.now()
        for stage, do in zip(STAGES, (self.open, self.take, self.drive, self.task.put)):
            t = self.nav.now()
            try:
                do()
            except StageError as e:
                row.update(stage=stage, error=str(e))
                break
            finally:
                row["times"][stage] = round(self.nav.now() - t, 1)
                row.setdefault("door_deg", {})[stage] = round(self.door.amount(), 1)
        row["elapsed_s"] = round(self.nav.now() - t0, 1)
        return self.task.judge(row)

    def ready_again(self, box: np.ndarray) -> None:
        """The box back in, for it may be in the way of the door, then the door shut and the arm at CARRY."""
        self.robot.put_box(box)
        self.door.close()
        self.door.stow()


def evaluate(scene: str, isaac_python: str, start: str, goal: str, only: str | None, runs: int, by: float = BY, spread: float = SPREAD,
             turn: float = 10.0, seed: int = 0, *, clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """All runs in one bringup. fetch.json is written after each."""
    pkg, d, robot = package(scene)
    check_moveit()
    meshes, good = parts_of(scene, start, only)
    end = surface(goal, "to", 0.0, outputs.nav_inputs(scene)["places"], named(meshes))
    doors = []
    for part, handle in good:
        rest = {k: m for k, m in meshes.items() if k not in (part.path, *part.carries)}
        to = min(by, part.opens)
        if part.kind == "turn" and start in rest and (s := inside(part, handle, to, start, rest, spread)) is not None:
            doors.append((part, handle, to, rest, s))
    if not any(part.kind == "turn" for part, _ in good):
        raise EvalError(f"{only or start} has no door that turns: open_eval opens drawers")
    if not doors:
        widest = max(min(by, part.opens) for part, _ in good if part.kind == "turn")
        raise EvalError(f"no surface behind {only or 'a door'} of {start} that the arm can use with the door {widest:.0f} deg open: "
                        f"{arm_scene.LEVEL[0]} to {arm_scene.LEVEL[1]} m high with {ROOM} m free above and {arm_scene.HAND + spread:.2f} m to each side")
    bringup_eval.check_free()
    write_box(d)
    path = d / EVAL_DIR / FILE
    path.parent.mkdir(exist_ok=True)
    out: dict[str, Any] = {"scene": str(d), "from": start, "to": goal, "seed": seed, "runs": []}
    bringup_eval.write_json(path, out)
    with (bringup_eval.bringup(pkg, scene, isaac_python, args={"simulation_interfaces": "true", "cpu": "true"}, clock=clock, sleep=sleep) as (nav, deadline),
          move_group(path.with_name("move_group.log")) as check_planner, ArmClient() as arm, Robot(nav, robot["topics"]) as body):
        def check() -> None:
            bringup_eval.check_running()
            check_planner()

        reach = wait_ready(nav, arm, body, check, deadline, path.with_name("move_group.log"), clock, sleep)
        for part, handle, to, rest, begin in doors:
            print(f"{part.name}: looking for places to stand", file=sys.stderr, flush=True)
            spots = {"from": begin, "to": end}
            fetch = Fetch(Opening(nav, body, arm, rest, robot["footprint"], part, handle, to, clock, sleep),
                          Task(nav, body, arm, rest, robot["footprint"], spots, clock, sleep))
            if not (why := fetch.find_stands(reach)):
                break
            print(f"{part.name}: no place to stand from which the arm can {why}", file=sys.stderr, flush=True)
        else:
            raise EvalError(f"the arm cannot take a box out of {start} from a free place next to it")
        if not reach(fetch.task.before(end)):
            raise EvalError(f"Nav2 has no way to the place in front of {goal}")
        out.update(door=part.name, by=to, spots={k: s._asdict() for k, s in spots.items()},
                   stands={k: [round(v, 3) for v in at] for k, at in fetch.at.items()})
        bringup_eval.write_json(path, out)
        x, y, yaw = fetch.at["open"]
        there = {"x": x, "y": y, "yaw_deg": math.degrees(yaw)}
        fetch.door.shut = body.where(part.path)
        try:
            fetch.door.stow()
        except StageError as e:
            raise EvalError(f"the arm did not get to its carrying pose: {e}") from e

        def recover() -> str | None:
            body.fingers(FINGERS_OPEN)
            if (why := _reset_start(nav, clock, sleep)) is not None:
                return f"the robot did not get back to its start ({why})"
            try:
                fetch.ready_again(boxes[0])
            except EvalError as e:
                return str(e)
            except StageError as e:
                return f"the arm did not get back to its carrying pose: {e}"
            return None

        boxes = starts(begin, runs, spread, turn, seed)
        repeat(boxes, fetch.run, check, lambda: check_alive(nav, there, clock, sleep), recover, out, path, every=True)
    return {**out, "fetch_json": str(path)}


def table(runs: list[dict[str, Any]]) -> str:
    return bringup_eval.columns(
        ("run", "status", "failed in", "door [deg]", "off [m]", "tilt [deg]", "time [s]", *STAGES),
        [(str(k), r["status"], r["stage"] or "-", f"{list(r['door_deg'].values())[-1]:.0f}", f"{r['off_m']:.3f}", f"{r['tilt_deg']:.1f}",
          f"{r['elapsed_s']:.0f}", *(f"{r['times'][s]:.0f}" if s in r["times"] else "-" for s in STAGES)) for k, r in enumerate(runs, 1)])


def summary(runs: list[dict[str, Any]]) -> str:
    ok = [r for r in runs if r["status"] == "carried"]
    failed = [f"{s} {n}" for s in STAGES if (n := sum(r["stage"] == s for r in runs))]
    return (f"carried {len(ok)}/{len(runs)}" + (f", median {statistics.median(r['elapsed_s'] for r in ok):.0f} s" if ok else "")
            + (f"; failed in: {', '.join(failed)}" if failed else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fetch_eval", description="a robot with an arm opens a door, takes a box from behind it and puts it on a table")
    ap.add_argument("scene", help="folder of the scene (or its name under $AGENTIC_SIM_WORLD_GEN_OUT)")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--from", dest="start", required=True, metavar="ID", help="the furniture with the door, e.g. a refrigerator")
    ap.add_argument("--to", dest="goal", required=True, metavar="ID", help="the object where the box goes, e.g. a table")
    ap.add_argument("--door", metavar="NAME", help="which door, by the name in moveit/<scene>.json (default: one the arm can use)")
    ap.add_argument("--by", type=float, default=BY, help="how far it opens [deg]")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--spread", type=float, default=SPREAD, help="the box starts up to this far to the left or right [m]")
    ap.add_argument("--turn", type=float, default=10.0, help="and turned by up to this [deg]")
    ap.add_argument("--seed", type=int, default=0, help="which places and turns")
    a = ap.parse_args(argv)
    if a.runs < 1 or not 0 <= a.spread <= 0.2 or not 0 <= a.turn <= 45 or not LEAST["turn"] <= a.by <= 180:
        ap.error(f"--runs takes numbers from 1 on, --spread 0 to 0.2, --turn 0 to 45, --by {LEAST['turn']:g} to 180")
    bringup_eval.stop_on_signals()
    try:
        r = evaluate(a.scene, a.isaac_python, a.start, a.goal, a.door, a.runs, a.by, a.spread, a.turn, a.seed)
    except (EvalError, OutputsError) as e:
        print(f"fetch_eval: {e}", file=sys.stderr)
        return 1
    print(table(r["runs"]), summary(r["runs"]), sep="\n\n")
    if "next" in r:
        print(f"stopped after {len(r['runs'])} of {a.runs} runs: {r['next']}")
    print(r["fetch_json"])
    return 1 if "next" in r else 0


if __name__ == "__main__":
    sys.exit(main())
