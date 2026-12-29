"""fetch_eval without ROS: a box behind a door, and one hand for both."""

from __future__ import annotations

import contextlib
import itertools
import json
import math

import numpy as np
import pytest
import test_carry_eval
from agentic_sim_world_gen_ros import carry_eval, fetch_eval, open_eval, openings
from agentic_sim_world_gen_ros.arm_scene import Spot
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from agentic_sim_world_gen_ros.open_eval import Opening
from agentic_sim_world_gen_ros.openings import Part
from agentic_sim_world_gen_ros.outputs import OutputsError
from test_carry_eval import FOOTPRINT, block, join
from test_open_eval import SHUT

# the front is y = 0 and looks along -y; the hinge is at the right
BODY = join(block(-0.3, 0.03, 0, -0.27, 0.6, 1.7), block(0.27, 0.03, 0, 0.3, 0.6, 1.7), block(-0.3, 0.57, 0, 0.3, 0.6, 1.7),
            *(block(-0.3, 0.05, z, 0.3, 0.6, z + 0.02) for z in (0.65, 0.95, 1.25, 1.68)))
DOOR = Part("fridge", "/fridge/door", "door", "turn", np.array([0.0, 0, 1]), np.array([0.3, 0.02, 0.0]), 120.0,
            join(block(-0.3, 0, 0.7, 0.3, 0.02, 1.7), block(-0.27, -0.04, 0.8, -0.26, 0, 1.0)))
TABLE = block(3.0, -3.0, 0, 4.0, -2.0, 0.75)
END = Spot(3.2, -2.5, 0.75, 0.0)
HOME = (0.0, -2.5, 90.0)


class World(test_carry_eval.World):
    """The hand holds the door when it closes at the handle, and the box when it closes there."""

    def __init__(self):
        super().__init__()
        self.base, self.door, self.holds, self.log = HOME, SHUT, None, []
        self.springs_back = self.slams = False

    def put_box(self, at, thing=None):
        self.log.append("box")
        super().put_box(at)

    def move(self, entity, at):
        assert entity == DOOR.path
        self.log.append("shut")
        self.door = at

    def where(self, entity=""):
        return self.door if entity else self.object

    def fingers(self, position):
        if position == 0.0 and np.linalg.norm(self.tip()[:3, 3] - self.object[:3, 3]) > 0.1:
            self.holds, self.rel = "door", np.linalg.inv(self.tip()) @ self.door
            return 0.01
        if self.holds == "door":
            self.holds = self.rel = None
            if self.springs_back:
                self.door = SHUT
            return 0.08
        return super().fingers(position)

    def follow(self):
        if self.holds == "door":
            self.door = self.tip() @ self.rel
        else:
            super().follow()

    def play(self, path):
        assert path[0][1] == self.q
        for _, q in path[1:]:
            self.q = q
            self.follow()
        self.t += path[-1][0]

    def straight(self, start, *targets):
        path = [(0.0, start)]
        for k, t in enumerate(targets, 1):
            if (step := self.to_pose(path[-1][1], t)) is None:
                return None
            path.append((float(k), step[-1][1]))
        return path

    def creep(self, x, y, yaw):
        self.log.append((round(x, 3), round(y, 3)))
        super().creep(x, y, yaw)


@pytest.fixture(autouse=True)
def still(monkeypatch):
    monkeypatch.setattr(carry_eval, "_wait_still", lambda *a: None)


REST = {"fridge": BODY, "table": TABLE}


def fetch(w, rest=REST, by=85.0):
    h = openings.handle(DOOR)
    begin = fetch_eval.inside(DOOR, h, by, "fridge", rest, 0.03)
    assert begin is not None
    door = Opening(w, w, w, rest, FOOTPRINT, DOOR, h, by, w.now, lambda s: None)
    door.shut = SHUT
    return fetch_eval.Fetch(door, carry_eval.Task(w, w, w, rest, FOOTPRINT, {"from": begin, "to": END}, w.now, lambda s: None))


def box(f):
    s = f.task.spots["from"]
    return carry_eval.standing(s, s.x, s.y, s.yaw)


def test_the_place_is_behind_the_door():
    s = fetch(World()).task.spots["from"]
    assert s.z == pytest.approx(0.97) and abs(s.x) < 0.15 and 0.1 < s.y < 0.3 and s.yaw == pytest.approx(math.pi / 2)
    h = openings.handle(DOOR)
    assert fetch_eval.inside(DOOR, h, 20.0, "fridge", REST, 0.03) is None  # the door is in the way
    low = DOOR._replace(mesh=join(block(-0.3, 0, 0.1, 0.3, 0.02, 0.6), block(-0.27, -0.04, 0.4, -0.26, 0, 0.5)))
    assert fetch_eval.inside(low, h, 85.0, "fridge", REST, 0.03) is None  # nothing behind it in reach


def test_course():
    a, b = (0.0, 0.0, 0.0), (0.3, -0.4, 0.2)
    way = list(fetch_eval.course(a, b))
    assert way[0] == a and way[-1] == b
    assert max(math.dist(p[:2], q[:2]) for p, q in itertools.pairwise(way)) < 0.05
    assert list(fetch_eval.course(a, a)) == [a]


def test_it_takes_the_box_out_and_puts_it_down():
    w = World()
    f = fetch(w)
    assert f.find_stands() == ""
    r = f.run(box(f))
    assert (r["status"], r["stage"], r["error"]) == ("carried", None, "")
    assert set(r["times"]) == set(r["door_deg"]) == set(fetch_eval.STAGES) and all(v == pytest.approx(85, abs=0.2) for v in r["door_deg"].values())
    assert w.object[:3, 3] == pytest.approx([END.x, END.y, END.z + carry_eval.GAP + carry_eval.BOX[2] / 2], abs=1e-3)
    assert [at for at in w.log if isinstance(at, tuple)][:3] == [tuple(round(v, 3) for v in f.at[k][:2]) for k in ("open", "take", "out")]
    w.log.clear()
    f.ready_again(box(f))
    assert w.log == ["box", "shut"] and f.door.amount() == pytest.approx(0)


def test_the_arm_sees_the_door_where_it_stands():
    w = World()
    f = fetch(w)
    f.ajar(70.0)
    at = openings.moved(DOOR.mesh, openings.opened(DOOR, 70.0)).points
    seen = f.task.meshes[DOOR.path].points
    assert seen[:len(at)] == pytest.approx(at)
    assert seen[:, :2].max(axis=0) == pytest.approx(at[:, :2].max(axis=0) + fetch_eval.ASIDE)  # and there is room around it
    assert DOOR.path not in f.door.meshes


def test_the_base_stays_clear_of_the_open_door():
    w = World()
    f = fetch(w)
    assert f.find_stands() == ""
    half = tuple(np.abs(np.array(FOOTPRINT)).max(axis=0))
    door = openings.moved(DOOR.mesh, openings.opened(DOOR, 85.0))
    for a, b in (("open", "take"), ("take", "out")):
        for at in fetch_eval.course(f.at[a], f.at[b]):
            assert not openings.hits(door, at, half, (0.03, 0.3)) and not openings.hits(BODY, at, half, (0.03, 0.3))
    x, y, _ = f.at["out"]
    r = math.hypot(*half)
    assert not openings.hits(door, (x, y, 0.8), (r, r), (0.03, fetch_eval.TALL))
    w.free = lambda q: False
    assert not f.clear(f.at["open"], f.at["take"])
    w.free = lambda q: True
    f.task.meshes["bin"] = block(x - 0.1, y - 0.1, 0, x + 0.1, y + 0.1, 0.2)
    assert not f.clear(f.at["take"], f.at["out"])


def test_a_door_that_opened_less_is_looked_at_again():
    """It counts as opened from 80 % on, but the way past it was chosen for all of it."""
    w = World()
    f = fetch(w)
    assert f.find_stands() == ""
    settle = f.door.let_go
    f.door.let_go = lambda paths: (settle(paths), setattr(w, "door", openings.opened(DOOR, 70.0) @ SHUT))[0]
    seen, clear = [], f.clear
    f.clear = lambda a, b, held=None: seen.append((a, b, held is None, f.door.amount())) or clear(a, b, held)
    f.run(box(f))
    assert seen[0] == (f.at["open"], f.at["take"], True, pytest.approx(70.0)) and seen[1][0] == f.at["take"] and not seen[1][2]
    f.ready_again(box(f))
    f.clear = lambda *a: False
    w.log.clear()
    r = f.run(box(f))
    assert (r["status"], r["stage"]) == ("failed", "take") and r["error"] == "no free way past door as it stands now, 70 of 85 deg open"
    assert len([at for at in w.log if isinstance(at, tuple)]) == 1  # to the door, and no further


def test_the_place_to_turn_is_chosen_for_the_door_as_it_is(monkeypatch):
    """Nav2 turns the robot there and does not know of the door."""
    w = World()
    f = fetch(w)
    assert f.find_stands() == ""
    w.base = (*f.at["take"][:2], math.degrees(f.at["take"][2]))
    hits, seen = openings.hits, []
    monkeypatch.setattr(openings, "hits", lambda m, at, half, z: (seen.append(at) or len(seen) == 1) if half[0] == half[1] else hits(m, at, half, z))
    monkeypatch.setattr(f.task, "held", lambda: None)
    monkeypatch.setattr(f.task, "carry", lambda: None)
    f.drive()
    x, y, yaw = f.at["take"]
    out = f.door.handle.out
    assert w.base == pytest.approx((x + 0.1 * out[0], y + 0.1 * out[1], math.degrees(yaw)))


def test_no_place_to_stand(monkeypatch):
    f = fetch(World())
    assert f.find_stands(lambda at: False) == "open it"
    monkeypatch.setattr(f.task, "grasp", lambda *a: None)
    assert f.find_stands().startswith("take the box with the door open")


@pytest.mark.parametrize(("how", "stage", "why"), [
    ({"springs_back": True}, "open", "did not stay open"), ({"slippery": True}, "take", "not in the hand"), ({"no_plan": 10_000}, "open", "no plan")])
def test_failures(how, stage, why):
    w = World()
    f = fetch(w)
    assert f.find_stands() == ""
    vars(w).update(how)
    r = f.run(box(f))
    assert (r["status"], r["stage"]) == ("failed", stage) and why in r["error"]
    assert list(r["times"]) == list(fetch_eval.STAGES[:fetch_eval.STAGES.index(stage) + 1])


@pytest.fixture
def loop(tmp_path, monkeypatch):
    w = World()
    w.resets, w.args = 0, None
    robot = {"footprint": FOOTPRINT, "topics": {}}
    meshes = {**REST, DOOR.path: DOOR.mesh}
    monkeypatch.setattr(fetch_eval, "package", lambda s: ({"scene": str(tmp_path)}, tmp_path, robot))
    monkeypatch.setattr(fetch_eval, "check_moveit", lambda: None)
    monkeypatch.setattr(fetch_eval, "parts_of", lambda s, name, only: (meshes, [(DOOR, openings.handle(DOOR))]))
    monkeypatch.setattr(fetch_eval.outputs, "nav_inputs", lambda s: {"places": {}})
    monkeypatch.setattr(fetch_eval, "surface", lambda *a: END)
    monkeypatch.setattr(fetch_eval, "write_box", lambda d: None)
    monkeypatch.setattr(fetch_eval.bringup_eval, "check_free", lambda: None)
    monkeypatch.setattr(fetch_eval.bringup_eval, "check_running", lambda: None)

    def bringup(*a, args, **k):
        w.args = args
        return contextlib.nullcontext((w, 1e9))

    def reset(*a):
        w.resets += 1
        w.base = HOME

    monkeypatch.setattr(fetch_eval.bringup_eval, "bringup", bringup)
    monkeypatch.setattr(fetch_eval, "move_group", lambda log: contextlib.nullcontext(lambda: None))
    monkeypatch.setattr(fetch_eval, "ArmClient", lambda: contextlib.nullcontext(w))
    monkeypatch.setattr(fetch_eval, "Robot", lambda *a: contextlib.nullcontext(w))
    monkeypatch.setattr(fetch_eval, "wait_ready", lambda *a: lambda at: True)
    monkeypatch.setattr(fetch_eval, "check_alive", lambda *a: None)
    monkeypatch.setattr(fetch_eval, "_reset_start", reset)
    return w


def runs(n, **kw):
    return fetch_eval.evaluate("s", "py", "fridge", "table", None, n, sleep=lambda s: None, **kw)


def test_every_run_starts_with_the_door_shut_and_the_box_in(loop):
    r = runs(3)
    assert [x["status"] for x in r["runs"]] == ["carried"] * 3 and "next" not in r and loop.resets == 2 and loop.args["cpu"] == "true"
    assert (r["door"], r["by"], set(r["stands"])) == ("door", 85.0, {"open", "take", "out"})
    assert len({tuple(x["box"]) for x in r["runs"]}) == 3
    assert json.loads(open(r["fetch_json"]).read())["runs"] == r["runs"]


def test_a_door_that_opens_too_little(loop):
    with pytest.raises(EvalError, match="no surface behind a door of fridge that the arm can use with the door 20 deg open"):
        runs(1, by=20.0)
    assert loop.args is None  # known before the simulator starts


def test_the_runs_end_when_the_door_stays_open(loop, monkeypatch):
    monkeypatch.setattr(open_eval.Opening, "close", lambda self: (_ for _ in ()).throw(EvalError("door does not go shut")))
    r = runs(3)
    assert len(r["runs"]) == 1 and r["next"] == "door does not go shut"


def test_nowhere_to_stand_is_an_error(loop, monkeypatch, capsys):
    monkeypatch.setattr(fetch_eval, "wait_ready", lambda *a: lambda at: False)
    with pytest.raises(EvalError, match="cannot take a box out of fridge"):
        runs(1)
    assert "from which the arm can open it" in capsys.readouterr().err


def test_no_way_to_the_table_is_an_error(loop, monkeypatch):
    monkeypatch.setattr(fetch_eval, "wait_ready", lambda *a: lambda at: at[0] < 2.0)
    with pytest.raises(EvalError, match="Nav2 has no way to the place in front of table"):
        runs(1)


@pytest.mark.parametrize(("result", "code"), [({}, 0), ({"next": "stuck"}, 1), (EvalError("no"), 1), (OutputsError("no"), 1)])
def test_main(monkeypatch, capsys, result, code):
    rows = [{"status": "carried", "stage": None, "off_m": 0.01, "tilt_deg": 0.4, "elapsed_s": 95.0, "times": dict.fromkeys(fetch_eval.STAGES, 20.0),
             "door_deg": dict.fromkeys(fetch_eval.STAGES, 85.0)},
            {"status": "failed", "stage": "take", "off_m": 2.0, "tilt_deg": 0.0, "elapsed_s": 40.0, "times": {"open": 30.0, "take": 10.0},
             "door_deg": {"open": 85.0, "take": 84.0}}]

    def fake(*a):
        if isinstance(result, Exception):
            raise result
        return {"runs": rows, "fetch_json": "fetch.json", **result}

    monkeypatch.setattr(fetch_eval, "evaluate", fake)
    monkeypatch.setattr(fetch_eval.bringup_eval, "stop_on_signals", lambda: None)
    assert fetch_eval.main(["s", "--isaac-python", "py", "--from", "fridge", "--to", "table"]) == code
    if not isinstance(result, Exception):
        assert "carried 1/2, median 95 s; failed in: take 1" in capsys.readouterr().out


@pytest.mark.parametrize("bad", [["--runs", "0"], ["--spread", "0.3"], ["--turn", "50"], ["--by", "5"]])
def test_bad_arguments(bad):
    with pytest.raises(SystemExit):
        fetch_eval.main(["s", "--isaac-python", "py", "--from", "fridge", "--to", "table", *bad])


def test_the_base_creeps_past_things_with_some_room():
    f = fetch(World())
    side = float(np.abs(np.array(FOOTPRINT)).max(axis=0)[1])
    for gap, ok in ((fetch_eval.BESIDE / 2, False), (fetch_eval.BESIDE * 1.5, True)):
        f.task.meshes = {"bin": block(-0.1, side + gap, 0, 0.1, side + 1, 0.2)}
        assert f.clear((-0.5, 0.0, 0.0), (0.5, 0.0, 0.0)) == ok


def test_it_stands_only_where_it_gets_to_from_the_handle(monkeypatch):
    f = fetch(World())
    asked = []
    monkeypatch.setattr(f, "clear", lambda a, b, held=None: asked.append(a) or held is not None)
    assert f.find_stands().startswith("take the box") and set(asked) == {f.door.find_stand()}


def test_a_box_lost_on_the_way_out_ends_the_run_there():
    w = World()
    f = fetch(w)
    assert f.find_stands() == ""
    out, went = f.creep, []

    def lose(way):
        out(way)
        if w.rel is not None:
            w.rel, w.object = None, box(f)

    f.creep, go = lose, w.go
    w.go = lambda goal, limit: (went.append(goal), go(goal, limit))[1]
    r = f.run(box(f))
    assert (r["stage"], len(went)) == ("drive", 1) and "not in the hand" in r["error"]
