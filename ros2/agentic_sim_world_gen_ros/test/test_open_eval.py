"""open_eval without ROS: a drawer or a door that follows the hand when the fingers are closed on its handle."""

from __future__ import annotations

import contextlib
import json
import math

import numpy as np
import pytest
import test_carry_eval
from agentic_sim_world_gen_ros import carry_eval, open_eval, openings
from agentic_sim_world_gen_ros.arm_scene import pose, turned
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from agentic_sim_world_gen_ros.outputs import OutputsError
from test_carry_eval import FOOTPRINT, join
from test_openings import BODY, part

SHUT = pose((0.1, 0.2, 0.5), turned(0.4))


class World(test_carry_eval.World):
    def __init__(self, p):
        super().__init__()
        self.base = (0.0, -2.5, 90.0)
        self.part, self.object, self.width, self.slips_at, self.springs_back, self.stuck = p, SHUT, 0.008, None, False, False

    def fingers(self, position):
        if position < 0.04:
            h = openings.handle(self.part)
            at = (openings.opened(self.part, openings.amount(self.part, SHUT, self.object)) @ pose(h.at))[:3, 3]
            assert self.tip()[:3, 3] == pytest.approx(at, abs=1e-6)  # around the handle
            self.rel = np.linalg.inv(self.tip()) @ self.object
            return self.width
        if self.rel is not None and self.springs_back:
            self.object = SHUT
        self.rel = None
        return 0.08

    def straight(self, start, *targets):
        path = [(0.0, start)]
        for k, t in enumerate(targets, 1):
            step = self.to_pose(path[-1][1], t)
            if step is None:
                return None
            path.append((float(k), step[-1][1]))
        return path

    def play(self, path):
        assert path[0][1] == self.q
        for t, q in path[1:]:
            self.q = q
            if self.slips_at is not None and openings.amount(self.part, SHUT, self.object) >= self.slips_at:
                self.rel = None
            self.follow()
        self.t += path[-1][0]
        self.log.append((self.q, self.rel is not None))

    def where(self, entity):
        assert entity == f"/chest/{self.part.name}"
        return self.object

    def move(self, entity, at):
        if not self.stuck:
            self.object = at


def opening(w, to):
    h = openings.handle(w.part)
    t = open_eval.Opening(w, w, w, {"chest": BODY}, FOOTPRINT, w.part, h, to, w.now, lambda s: None)
    t.shut = SHUT
    return t


@pytest.fixture(autouse=True)
def still(monkeypatch):
    monkeypatch.setattr(carry_eval, "_wait_still", lambda *a: None)


@pytest.mark.parametrize(("kind", "to"), [("slide", 0.25), ("turn", 60.0)])
@pytest.mark.parametrize("fails", [0, 1])  # the second try has the hand turned half around
def test_it_opens(kind, to, fails):
    w = World(part(kind))
    t = opening(w, to)
    stand = t.find_stand()
    assert stand is not None
    w.no_plan = fails
    r = t.run(stand)
    assert (r["status"], r["stage"], r["error"]) == ("opened", None, "")
    assert r["held"] == pytest.approx(to, abs=1e-3) and r["opened"] == pytest.approx(to, abs=1e-3) and set(r["times"]) == set(open_eval.STAGES)
    assert [held for _, held in w.log] == [False, False, True, False, False] and w.q == list(carry_eval.CARRY)
    t.close()
    assert t.amount() == pytest.approx(0)


def test_failures():
    def run(**kw):
        w = World(part("turn"))
        vars(w).update(kw)
        return opening(w, 60.0).run((0.1, -1.0, math.pi / 2))

    assert (r := run(width=0.001))["stage"] == "take" and "nothing between" in r["error"] and r["held"] is None
    r = run(slips_at=20.0)
    assert r["stage"] == "pull" and "of 60 deg" in r["error"] and 20 <= r["opened"] < 30
    r = run(springs_back=True)
    assert r["stage"] == "let go" and "did not stay open" in r["error"] and r["held"] == 60 and r["opened"] == 0
    r = run(nav="aborted")
    assert (r["stage"], r["error"]) == ("drive", "Nav2: aborted")
    r = run(no_plan=10_000)
    assert r["stage"] == "take" and "no plan to open t" in r["error"]


def test_a_way_home_that_brushes_against_the_part_is_planned_again():
    w = World(part("turn"))
    t = opening(w, 60.0)
    plan, left = w.to_joints, [open_eval.HOMES - 1]
    w.to_joints = lambda start, goal: plan(start, goal) if not left[0] else left.__setitem__(0, left[0] - 1)
    assert t.plan(False, w.q) is not None and left == [0]
    w.to_joints = lambda start, goal: None
    assert t.plan(False, w.q) is None


def test_the_way_home_keeps_clear_of_the_part_where_it_is():
    """A door that is a little less open than asked for is touched on a way that was planned before, and closes."""
    w = World(part("turn"))
    w.base = (0.1, -1.0, 90.0)
    t = opening(w, 60.0)
    left = t.take()
    w.slips_at = 55.0
    t.pull(left[0])
    now = t.amount()
    assert 55 <= now < 60
    seen, plan = [], w.to_joints
    w.to_joints = lambda start, goal: seen.append((start, w.meshes[t.part.path].points)) or plan(start, goal)
    assert t.let_go(left[1]) == pytest.approx(now)
    base = w.arm_base()
    door = openings.wide(openings.moved(t.part.mesh, openings.opened(t.part, now)), open_eval.ROUND)
    (start, points), = seen
    assert start == left[1][-1][1] and points == pytest.approx(openings.moved(door, np.linalg.inv(base)).points)


def test_the_arm_folds_wherever_the_base_stops(monkeypatch):
    """Room for the arm at the place itself is not enough: the base may stop a little to the side of it."""
    w = World(part("turn"))
    t = opening(w, 60.0)
    first = t.find_stand()
    bases, scene = [], t.scene
    monkeypatch.setattr(t, "scene", lambda amount=0.0, base=None, clear=0.0: bases.append((amount, base, clear)) or scene(amount, base, clear))
    t.off = (0.04, math.radians(4))
    assert t.folds(first)
    at = np.array([(b @ np.linalg.inv(test_carry_eval.MOUNT))[:2, 3] for _, b, _ in bases])
    assert {(a, c) for a, _, c in bases} == {(60.0, open_eval.ROUND)} and np.ptp(at, axis=0) == pytest.approx([0.08, 0.08])
    w.free = lambda q: bases[-1][1][0, 3] < first[0] + 0.03  # a door at the right
    bases.clear()
    assert not t.folds(first)
    other = t.find_stand()
    assert other is None or other != first


def test_a_part_that_does_not_go_shut_is_an_error():
    w = World(part("turn"))
    t = opening(w, 60.0)
    w.object, w.stuck = openings.opened(w.part, 30) @ SHUT, True
    with pytest.raises(EvalError, match="does not go shut: it is 30.00 deg"):
        t.close()


def test_moveit_sees_the_part_where_it_is():
    w = World(part())
    t = opening(w, 0.25)
    w.base = (0.0, -1.0, 90.0)
    seen = []
    for amount in (0.0, 0.25, None):
        t.scene(amount)
        seen.append(w.meshes.get("/chest/d"))
    assert seen[2] is None and seen[0].points[:, 0].min() - seen[1].points[:, 0].min() == pytest.approx(0.25)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    d, t = part(), part("turn")
    n, k = len(BODY.triangles), len(d.mesh.triangles)
    j = [{"object": "chest", "path": f"/chest/{p.name}", "name": p.name, "kind": p.kind, "axis": p.axis.tolist(), "at": p.at.tolist(),
          "opens": p.opens, "triangles": [[a, b]]} for p, a, b in ((d, n, n + k), (t, n + k, n + k + len(t.mesh.triangles)))]
    monkeypatch.setattr(open_eval.outputs, "resolve_scene", lambda s: tmp_path)
    monkeypatch.setattr(open_eval, "planning_scene", lambda d: (tmp_path / "moveit" / "room.scene", {"moving": j}))
    monkeypatch.setattr(open_eval.arm_scene, "read", lambda f: {"chest": join(BODY, d.mesh, t.mesh), "lamp": BODY})
    return tmp_path


def test_parts_of(scene, monkeypatch):
    rest, good = open_eval.parts_of("s", "chest", None)
    assert set(rest) == {"chest", "lamp", "/chest/d", "/chest/t"} and [p.name for p, _ in good] == ["d", "t"]  # a drawer first
    assert [p.name for p, _ in open_eval.parts_of("s", "chest", "t")[1]] == ["t"]
    with pytest.raises(EvalError, match="there are: chest"):
        open_eval.parts_of("s", "lamp", None)
    with pytest.raises(EvalError, match="it has: d, t"):
        open_eval.parts_of("s", "chest", "x")
    monkeypatch.setattr(open_eval.openings, "handle", lambda p: None)
    with pytest.raises(EvalError, match="no handle on t"):
        open_eval.parts_of("s", "chest", "t")
    monkeypatch.setattr(open_eval, "planning_scene", lambda d: (scene / "moveit" / "room.scene", {}))
    with pytest.raises(EvalError, match="agentic-sim-world-gen moveit-scene"):
        open_eval.parts_of("s", "chest", None)


def test_starts_repeat_with_the_seed():
    a, b = (open_eval.starts((1.0, 2.0, 0.5), 20, 0.03, 3, 3) for _ in range(2))
    assert a == b != open_eval.starts((1.0, 2.0, 0.5), 20, 0.03, 3, 4)
    assert all(abs(x - 1) <= 0.03 and abs(y - 2) <= 0.03 and abs(yaw - 0.5) <= math.radians(3) for x, y, yaw in a)


@pytest.fixture
def loop(scene, monkeypatch):
    """evaluate() on a World with the drawer."""
    for name, text in (("ros/robot.json", json.dumps({"footprint": FOOTPRINT, "topics": {}, "arm": {"joints": open_eval.JOINTS}})),
                       ("ros/robot.usda", 'def Material "RubberMaterial"'), ("isaac/ros_run.py", "self.due = []"),
                       ("launch/bringup.launch.py", 'cmd += ["--cpu"]')):
        (scene / name).parent.mkdir(exist_ok=True)
        (scene / name).write_text(text)
    w = World(part())
    w.resets, w.args, w.way, w.short = 0, None, lambda at: True, 0.0
    w.plan = lambda at: {"ok": True, "end": (at["x"] + w.short, at["y"])} if w.way(at) else {"ok": False, "error_code": 208}
    monkeypatch.setattr(open_eval.outputs, "ros2_package", lambda s: {"scene": str(scene), "name": "room", "path": str(scene)})
    monkeypatch.setattr(open_eval, "check_moveit", lambda: None)
    monkeypatch.setattr(open_eval.bringup_eval, "check_free", lambda: None)
    monkeypatch.setattr(open_eval.bringup_eval, "check_running", lambda: None)

    def bringup(*a, args, **k):
        w.args = args
        return contextlib.nullcontext((w, 1e9))

    monkeypatch.setattr(open_eval.bringup_eval, "bringup", bringup)
    monkeypatch.setattr(open_eval, "move_group", lambda log: contextlib.nullcontext(lambda: None))
    monkeypatch.setattr(open_eval, "ArmClient", lambda: contextlib.nullcontext(w))
    monkeypatch.setattr(open_eval, "Robot", lambda *a: contextlib.nullcontext(w))
    monkeypatch.setattr(open_eval, "_wait_ready", lambda *a: (w.plan(a[1]), 0.0))
    monkeypatch.setattr(open_eval, "_wait_localized", lambda *a: (True, ""))
    monkeypatch.setattr(open_eval, "check_alive", lambda *a: None)
    w.ready = lambda: True

    def reset(*a):
        w.resets += 1
        w.base = (0.0, -2.5, 90.0)

    monkeypatch.setattr(open_eval, "_reset_start", reset)
    return w


def runs(n, name="chest", only=None, **kw):
    return open_eval.evaluate("s", "py", name, only, n, sleep=lambda s: None, **kw)


def test_every_run_starts_with_the_drawer_shut(loop):
    r = runs(3)
    assert [x["status"] for x in r["runs"]] == ["opened"] * 3 and "next" not in r
    assert (r["part"], r["to"], r["unit"]) == ("d", 0.25, "m") and all(x["opened"] == pytest.approx(0.25, abs=1e-3) for x in r["runs"])
    assert loop.resets >= 2 and loop.args["cpu"] == "true"
    assert json.loads(open(r["open_json"]).read())["runs"] == r["runs"]


def test_no_place_to_stand(loop, monkeypatch, capsys):
    monkeypatch.setattr(open_eval.openings, "stands", lambda *a: [])
    with pytest.raises(EvalError, match="no part of chest"):
        runs(1)
    assert "d: no place" in capsys.readouterr().err


def test_only_places_that_nav2_reaches(loop, capsys):
    first = runs(1)["stand"]
    loop.base, loop.object = (0.0, -2.5, 90.0), SHUT  # another bringup
    loop.way = lambda at: math.hypot(at["x"] - first[0], at["y"] - first[1]) > 0.01
    assert runs(1)["stand"][:2] != first[:2]
    loop.way = lambda at: False
    with pytest.raises(EvalError, match="no part of chest"):
        runs(1)
    assert "d: no place to stand that Nav2 reaches" in capsys.readouterr().err
    loop.way, loop.short = lambda at: True, 0.3  # as far as the planner gets
    with pytest.raises(EvalError, match="no part of chest"):
        runs(1)


def test_more_spread_stands_further_off(loop, monkeypatch):
    free, stands = [], openings.stands
    monkeypatch.setattr(open_eval.openings, "stands", lambda *a: free.append(a[-1]) or stands(*a))
    runs(1)
    loop.base, loop.object = (0.0, -2.5, 90.0), SHUT  # another bringup
    runs(1, spread=0.05, turn=5.0)
    assert openings.FREE <= free[0] < 0.09 and free[1] > 0.12


def test_too_little_to_tell_from_shut(loop):
    with pytest.raises(EvalError, match="has to open by 10 deg or more, not 2"):
        runs(1, only="t", to=2.0)


def test_a_part_that_does_not_go_shut_ends_the_runs(loop, monkeypatch):
    monkeypatch.setattr(open_eval.Opening, "close", lambda self: (_ for _ in ()).throw(EvalError("d does not go shut")))
    r = runs(3)
    assert len(r["runs"]) == 1 and r["next"] == "d does not go shut"


def test_an_old_package_or_a_robot_without_an_arm_is_told_so(loop, scene):
    for name, why in (("ros/robot.usda", "add-robot .* again"), ("isaac/ros_run.py", "before: run agentic-sim-world-gen ros2-pkg"),
                      ("launch/bringup.launch.py", "before: run agentic-sim-world-gen ros2-pkg")):
        (scene / name).write_text("")
        with pytest.raises(EvalError, match=why):
            runs(1)
    (scene / "ros" / "robot.json").write_text(json.dumps({"footprint": FOOTPRINT}))
    with pytest.raises(EvalError, match="ridgeback_franka"):
        runs(1)


@pytest.mark.parametrize(("result", "code"), [({}, 0), ({"next": "stuck"}, 1), (EvalError("no"), 1), (OutputsError("no"), 1)])
def test_main(monkeypatch, capsys, result, code):
    rows = [{"status": "opened", "stage": None, "held": 60.2, "opened": 60.1, "elapsed_s": 35.0, "times": dict.fromkeys(open_eval.STAGES, 9.0)},
            {"status": "failed", "stage": "take", "held": None, "opened": 0.0, "elapsed_s": 16.0, "times": {"drive": 4.0, "take": 12.0}}]

    def fake(*a):
        if isinstance(result, Exception):
            raise result
        return {"object": "w", "part": "d", "unit": "deg", "to": 60.0, "runs": rows, "open_json": "open.json", **result}

    monkeypatch.setattr(open_eval, "evaluate", fake)
    monkeypatch.setattr(open_eval.bringup_eval, "stop_on_signals", lambda: None)
    assert open_eval.main(["s", "--isaac-python", "py", "--object", "w"]) == code
    if not isinstance(result, Exception):
        assert "w d: opened 1/2, median 60 of 60 deg" in capsys.readouterr().out


@pytest.mark.parametrize("bad", [["--runs", "0"], ["--spread", "0.2"], ["--turn", "20"], ["--by", "0"], ["--by", "0.25"]])
def test_bad_arguments(bad):
    with pytest.raises(SystemExit):
        open_eval.main(["s", "--isaac-python", "py", "--object", "w", *bad])


def test_the_planned_way_home_keeps_clear_of_the_part():
    w = World(part("slide"))
    w.base = (0.1, -1.0, 90.0)
    o, seen = opening(w, 0.25), []
    scene, home = o.scene, w.to_joints
    o.scene = lambda *a: (seen.append(a), scene(*a))[1]
    w.to_joints = lambda *a: (seen.append("home"), home(*a))[1]
    assert o.plan(False, w.arm())
    assert seen[seen.index("home") - 1] == (0.25, None, open_eval.ROUND)


def test_the_room_for_the_arm_is_for_how_far_off_the_base_may_stop(loop, monkeypatch):
    seen, folds = [], open_eval.Opening.folds
    monkeypatch.setattr(open_eval.Opening, "folds", lambda self, at: (seen.append(self.off), folds(self, at))[1])
    runs(1, spread=0.05, turn=4.0)
    assert seen[0] == pytest.approx((0.05 + open_eval.CLOSE_M, math.radians(4.0 + open_eval.CLOSE_DEG)))
