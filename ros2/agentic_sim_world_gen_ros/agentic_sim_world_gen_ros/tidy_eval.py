"""tidy_eval: a robot with an arm clears a table: it takes several different things and puts each in its place, again and again.

    tidy_eval SCENE --from table --thing sugar_box=shelf --thing soup_can=shelf --thing mustard_bottle=desk --isaac-python <venv>/bin/python

The things stand in a row on the first piece of furniture, each round in another order. For each of them the robot drives there, takes
it, drives to its piece of furniture and puts it down, as in carry_eval. A thing counts as placed when it stands within PLACED_M of
its own place, and still does at the end of the round. The result is the share of rounds in which that worked, for each thing.

The hand comes from the front and closes on the thin side. So it can take only what is THIN thin, neither too low nor too tall, and
no heavier than HEAVY: refused() says so for the rest. The shapes are scans of the YCB set in the assets of Isaac Sim. Where
the things and the robot are comes from the simulator, not from a camera. It needs what carry_eval needs.

The physics is computed on the CPU (cpu:=true): on the GPU a desk that can move rocks with the things on it, and the bottle falls over."""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from . import arm_scene, bringup_eval, outputs
from .arm_client import ArmClient
from .carry_eval import (
    BOX_FRICTION,
    EVAL_DIR,
    FINGERS_OPEN,
    LIFT,
    PLACED_DEG,
    PLACED_M,
    ROOM,
    STAGES,
    Robot,
    Task,
    Thing,
    check_moveit,
    move_group,
    named,
    planning_scene,
    starts,
    surfaces,
)
from .floors_eval import check_alive
from .nav2_eval import EvalError, _reset_start
from .open_eval import package, wait_ready
from .outputs import OutputsError
from .sim_body import CARRIED, StageError, repeat

FILE = "tidy.json"
SPREAD = 0.03  # [m] no more: two neighbours are then 0.19 m apart, and the hand is 0.2 m wide and needs 3 cm to the next thing
LATER = "later"  # the stage of a thing that was put down well and stood elsewhere at the end of the round

# what the hand can take [m, kg]. It opens 0.08 m; its palm is 4.5 cm behind the finger tips, which are 4.5 cm or more above the surface
THIN, DEEP, TALL, HEAVY = 0.07, 0.12, (0.06, 0.2), 1.0

YCB = "https://omniverse-content-production.s3-us-west-2.amazonaws.com/Assets/Isaac/6.1/Isaac/Props/YCB/Axis_Aligned/"


class Item(NamedTuple):
    file: str  # below YCB, without .usd
    size: tuple[float, float, float]  # [m] deep, wide and tall as it stands, with the thin side across the fingers
    kg: float


# the sizes are those of the files; the masses are those of the files with physics (sugar, soup, mustard, crackers) or of the YCB paper
ITEMS = {
    "sugar_box": Item("004_sugar_box", (0.0927, 0.0451, 0.1763), 0.514),
    "soup_can": Item("005_tomato_soup_can", (0.0677, 0.0677, 0.1019), 0.349),
    "mustard_bottle": Item("006_mustard_bottle", (0.0960, 0.0582, 0.1913), 0.603),
    "pudding_box": Item("008_pudding_box", (0.1137, 0.0385, 0.0898), 0.187),
    "gelatin_box": Item("009_gelatin_box", (0.0892, 0.0300, 0.0731), 0.097),
    "potted_meat_can": Item("010_potted_meat_can", (0.1016, 0.0576, 0.0835), 0.370),
    "cracker_box": Item("003_cracker_box", (0.1640, 0.0718, 0.2134), 0.411),
    "tuna_can": Item("007_tuna_fish_can", (0.0856, 0.0855, 0.0335), 0.171),
    "mug": Item("025_mug", (0.1170, 0.0931, 0.0813), 0.118),
    "bowl": Item("024_bowl", (0.1612, 0.1615, 0.0550), 0.147),
}

# The underside of a scan is uneven: the mustard bottle falls over on it, the sugar box leans by 3 degrees. So each has a flat foot,
# FOOT thick and as wide and deep as FLAT of the thing (a square of that size fits under a round can), 0.5 mm below the scan.
FOOT, FLAT = 0.01, 0.7

# From STAND a low thing does not get down to a shelf 0.64 m high: the forearm meets the shelf, or the arm ends. So the base goes
# NEARER, from where the arm cannot fold up enough for the hand to go straight back by BEFORE: OUT leaves the fingers 2.5 cm clear.
# Of 40 plans to put the gelatin box down there 23 were good, and 11 for the soup can.
NEARER, OUT = 0.12, 0.06

USDA = """#usda 1.0
(
    defaultPrim = "Thing"
    metersPerUnit = 1
    upAxis = "Z"
)

def Xform "Thing" (
    prepend apiSchemas = ["PhysicsRigidBodyAPI", "PhysicsMassAPI"]
)
{{
    float physics:mass = {kg}

    def Xform "Shape" (
        prepend references = @{url}@
    )
    {{
        double xformOp:rotateX = 90
        uniform token[] xformOpOrder = ["xformOp:rotateX"]

        over "{mesh}" (
            prepend apiSchemas = ["PhysicsCollisionAPI", "PhysicsMeshCollisionAPI", "MaterialBindingAPI"]
        )
        {{
            uniform token physics:approximation = "convexHull"
            rel material:binding:physics = </Thing/Friction>
        }}
    }}

    def Cube "Foot" (
        prepend apiSchemas = ["PhysicsCollisionAPI", "MaterialBindingAPI"]
    )
    {{
        double size = 1
        token visibility = "invisible"
        double3 xformOp:translate = (0, 0, {foot_z})
        double3 xformOp:scale = ({foot_x}, {foot_y}, {foot})
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]
        rel material:binding:physics = </Thing/Friction>
    }}

    def Material "Friction" (
        prepend apiSchemas = ["PhysicsMaterialAPI"]
    )
    {{
        float physics:dynamicFriction = {mu}
        float physics:staticFriction = {mu}
    }}
}}
"""


def refused(item: Item) -> str:
    """Why the hand cannot take it. "": it can."""
    deep, wide, tall = item.size
    why = [f"{wide * 100:.1f} cm across the fingers, more than {THIN * 100:g}"] if wide > THIN else []
    why += [f"{deep * 100:.1f} cm deep, more than {DEEP * 100:g}"] if deep > DEEP else []
    why += [f"{tall * 100:.1f} cm tall, not {TALL[0] * 100:g} to {TALL[1] * 100:g}"] if not TALL[0] <= tall <= TALL[1] else []
    why += [f"{item.kg:g} kg, more than {HEAVY:g}"] if item.kg > HEAVY else []
    return ", ".join(why)


def write_thing(d: Path, name: str) -> Thing:
    """The thing as a rigid body, into the scene's assets/."""
    item, file = ITEMS[name], f"assets/tidy_{name}.usda"
    (d / "assets").mkdir(exist_ok=True)
    deep, wide, tall = item.size
    foot = {"foot": FOOT, "foot_x": round(FLAT * deep, 4), "foot_y": round(FLAT * wide, 4), "foot_z": round((FOOT - tall) / 2 - 0.0005, 5)}
    (d / file).write_text(USDA.format(kg=item.kg, mu=BOX_FRICTION, url=f"{YCB}{item.file}.usd", mesh=f"_{item.file[1:]}", **foot), encoding="utf-8")
    return Thing(name, item.size, file)


def wanted(args: list[str]) -> dict[str, str]:
    """NAME=TO of the command line as {name: to}. EvalError if the hand cannot take one."""
    out: dict[str, str] = {}
    for a in args:
        name, _, to = a.partition("=")
        if name not in ITEMS:
            raise EvalError(f"no thing {name!r}; there are: {', '.join(k for k, i in ITEMS.items() if not refused(i))}")
        if why := refused(ITEMS[name]):
            raise EvalError(f"the hand cannot take the {name}: {why}")
        if not to or name in out:
            raise EvalError(f"--thing {a}: " + ("twice" if to else "takes NAME=TO, where TO is a piece of furniture"))
        out[name] = to
    return out


class Job(NamedTuple):
    round: int
    thing: str
    first: bool  # of its round


class Tidy:
    """All rounds. tasks: one for each thing; at: where each thing starts, for each round; rows: those of the runs that have ended."""

    def __init__(self, tasks: dict[str, Task], at: list[dict[str, np.ndarray]], rows: list[dict[str, Any]]):
        self.tasks, self.at, self.rows = tasks, at, rows
        self.robot = next(iter(tasks.values())).robot
        self.astray: list[str] = []  # what lies about, maybe where another one goes
        for name, t in tasks.items():
            t.others = tuple(o.thing for k, o in tasks.items() if k != name)
            t.nearer, t.out = NEARER, OUT

    def jobs(self) -> list[Job]:
        names = list(self.tasks)
        return [Job(k, n, n == names[0]) for k in range(1, len(self.at) + 1) for n in names]

    def lay(self, at: dict[str, np.ndarray]) -> None:
        """Everything on the first piece of furniture."""
        if self.rows:  # some may stand there still, where another one goes now
            for name in self.tasks:
                self.clear_away(name)
        for name, t in self.tasks.items():
            self.robot.put_box(at[name], t.thing)
        for name, t in self.tasks.items():
            t.stays(at[name])

    def clear_away(self, name: str) -> None:
        """The thing to where it should have been put, so that it is not in the way of the others."""
        t = self.tasks[name]
        self.robot.put_box(starts(t.spots["to"], 1, 0.0, 0.0, 0, t.thing)[0], t.thing)

    def run(self, job: Job) -> dict[str, Any]:
        if job.first:
            self.lay(self.at[job.round - 1])
        t = self.tasks[job.thing]
        row = {"round": job.round, "thing": job.thing, **t.carry_from(self.robot.box(t.thing))}
        self.look_back(job.round, t.thing.said)
        if row["status"] == CARRIED:
            self.clear()
        else:
            self.astray.append(job.thing)  # after recover(): the hand may still be there
        return row

    def clear(self) -> None:
        while self.astray:
            self.clear_away(self.astray.pop())

    def look_back(self, number: int, after: str) -> None:
        """Is all that was put down in this round before still there?"""
        for r in self.rows:
            if r["round"] == number and r["status"] == CARRIED:
                r.update(now := self.tasks[r["thing"]].result())
                if now["off_m"] > PLACED_M or now["tilt_deg"] > PLACED_DEG:
                    r.update(status="failed", stage=LATER, error=f"it stood in its place, and {now['off_m']:.2f} m away, tilted by {now['tilt_deg']:.0f} deg, after {after}")
                    self.astray.append(r["thing"])


def shares(runs: list[dict[str, Any]], things: dict[str, str]) -> dict[str, dict[str, Any]]:
    """For each thing: where it goes, how often it was tried and how often it was put there."""
    return {n: {"to": to, "kg": ITEMS[n].kg, "tried": sum(r["thing"] == n for r in runs),
                "placed": sum(r["thing"] == n and r["status"] == CARRIED for r in runs)} for n, to in things.items()}


def evaluate(scene: str, isaac_python: str, start: str, things: dict[str, str], rounds: int, spread: float = SPREAD, turn: float = 10.0,
             seed: int = 0, *, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """All rounds in one bringup. things: {name: the furniture where it goes}. tidy.json is written after each thing."""
    if start in things.values():
        raise EvalError(f"{start} is what is cleared: a thing cannot go there")
    pkg, d, robot = package(scene)
    check_moveit()
    meshes = named(arm_scene.read(planning_scene(d)[0]))
    places = outputs.nav_inputs(scene)["places"]
    room = {n: max(ROOM, ITEMS[n].size[2] + 2 * LIFT + 0.02) for n in things}  # it comes from 2 * LIFT above its place
    row = surfaces(start, "from", spread, places, meshes, len(things), max(room.values()))
    ends = {}
    for to in dict.fromkeys(things.values()):
        there = [n for n, t in things.items() if t == to]
        ends.update(zip(there, surfaces(to, "to", 0.0, places, meshes, len(there), max(room[n] for n in there))))
    bringup_eval.check_free()
    made = {n: write_thing(d, n) for n in things}
    at = []
    for k in range(rounds):
        spots = random.Random(f"{seed}/{k}").sample(row, len(row))
        at.append({n: (s, starts(s, 1, spread, turn, f"{seed}/{k}/{n}", made[n])[0]) for n, s in zip(things, spots)})
    path = d / EVAL_DIR / FILE
    path.parent.mkdir(exist_ok=True)
    out: dict[str, Any] = {"scene": str(d), "from": start, "seed": seed, "things": shares([], things), "runs": []}
    bringup_eval.write_json(path, out)
    with (bringup_eval.bringup(pkg, scene, isaac_python, args={"simulation_interfaces": "true", "cpu": "true"}, clock=clock, sleep=sleep) as (nav, deadline),
          move_group(path.with_name("move_group.log")) as check_planner, ArmClient() as arm, Robot(nav, robot["topics"]) as body):
        def check() -> None:
            bringup_eval.check_running()
            check_planner()

        reach = wait_ready(nav, arm, body, check, deadline, path.with_name("move_group.log"), clock, sleep)
        # "from" changes with each round
        tasks = {n: Task(nav, body, arm, meshes, robot["footprint"], {"from": row[0], "to": ends[n]}, clock, sleep, made[n]) for n in things}
        some = next(iter(tasks.values()))
        for name, s in [*((start, s) for s in row), *((things[n], s) for n, s in ends.items())]:
            if not reach(some.before(s)):
                raise EvalError(f"Nav2 has no way to a place in front of {name}")
        try:
            some.stow()
        except StageError as e:
            raise EvalError(f"the arm did not get to its carrying pose: {e}") from e
        tidy = Tidy(tasks, [{n: box for n, (_, box) in a.items()} for a in at], out["runs"])
        now: list[Job] = []

        def run(job: Job) -> dict[str, Any]:
            now[:] = [job]
            tasks[job.thing].spots["from"] = at[job.round - 1][job.thing][0]
            r = tidy.run(job)
            out["things"] = shares([*out["runs"], r], things)
            return r

        def recover() -> str | None:
            body.fingers(FINGERS_OPEN)
            if (why := _reset_start(nav, clock, sleep)) is not None:
                return f"the robot did not get back to its start ({why})"
            try:
                tasks[now[0].thing].stow()
            except StageError as e:
                return f"the arm did not get back to its carrying pose: {e}"
            tidy.look_back(now[0].round, "the robot went back to its start")
            tidy.clear()
            return None

        x, y, yaw = some.before(row[0])
        repeat(tidy.jobs(), run, check, lambda: check_alive(nav, {"x": x, "y": y, "yaw_deg": math.degrees(yaw)}, clock, sleep), recover, out, path)
    return {**out, "tidy_json": str(path)}


def table(r: dict[str, Any]) -> str:
    rows = []
    for name, t in r["things"].items():
        mine = [x for x in r["runs"] if x["thing"] == name]
        ok = [x for x in mine if x["status"] == CARRIED]
        failed = [f"{s} {n}" for s in (*STAGES, LATER) if (n := sum(x["stage"] == s for x in mine))]
        rows.append((name, t["to"], f"{t['kg']:g}", f"{t['placed']}/{t['tried']}",
                     f"{statistics.median(x['elapsed_s'] for x in ok):.0f}" if ok else "-",
                     f"{max(x['off_m'] for x in ok) * 1000:.0f}" if ok else "-", ", ".join(failed) or "-"))
    return bringup_eval.columns(("thing", "to", "kg", "placed", "median [s]", "worst off [mm]", "failed in"), rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tidy_eval", description="a robot with an arm takes several things from a table and puts each in its place")
    ap.add_argument("scene", help="folder of the scene (or its name under $AGENTIC_SIM_WORLD_GEN_OUT)")
    ap.add_argument("--isaac-python", required=True, help="the pip Isaac Sim's <venv>/bin/python")
    ap.add_argument("--from", dest="start", required=True, metavar="ID", help="the furniture that is cleared, e.g. a table")
    ap.add_argument("--thing", dest="things", action="append", required=True, metavar="NAME=TO",
                    help="a thing and the furniture where it goes; again for each. " + ", ".join(k for k, i in ITEMS.items() if not refused(i)))
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--spread", type=float, default=SPREAD, help="a thing starts up to this far to the left or right [m]")
    ap.add_argument("--turn", type=float, default=10.0, help="and turned by up to this [deg]")
    ap.add_argument("--seed", type=int, default=0, help="which places and turns")
    a = ap.parse_args(argv)
    if a.rounds < 1 or not 0 <= a.spread <= SPREAD or not 0 <= a.turn <= 45:
        ap.error(f"--rounds takes numbers from 1 on, --spread 0 to {SPREAD:g}, --turn 0 to 45")
    bringup_eval.stop_on_signals()
    try:
        r = evaluate(a.scene, a.isaac_python, a.start, wanted(a.things), a.rounds, a.spread, a.turn, a.seed)
    except (EvalError, OutputsError) as e:
        print(f"tidy_eval: {e}", file=sys.stderr)
        return 1
    n = len(r["things"]) * a.rounds
    print(table(r), f"placed {sum(t['placed'] for t in r['things'].values())}/{len(r['runs'])}", sep="\n\n")
    if "next" in r:
        print(f"stopped after {len(r['runs'])} of {n} things: {r['next']}")
    print(r["tidy_json"])
    return 1 if "next" in r else 0


if __name__ == "__main__":
    sys.exit(main())
