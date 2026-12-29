"""carry_eval without ROS: a box that follows the hand when the fingers are closed on it."""

from __future__ import annotations

import contextlib
import json
import math

import numpy as np
import pytest
from agentic_sim_world_gen_ros import arm_scene, carry_eval
from agentic_sim_world_gen_ros.arm_scene import Mesh, Spot, pose, turned
from agentic_sim_world_gen_ros.carry_eval import CARRY, FINGERS_OPEN, Task, standing
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from agentic_sim_world_gen_ros.outputs import OutputsError

MOUNT = pose((0.3, 0.0, 0.28))
FOOTPRINT = [[0.466, 0.397], [0.466, -0.397], [-0.466, -0.397], [-0.466, 0.397]]
SPOTS = {"from": Spot(1.6, 4.1, 0.79, math.pi / 2), "to": Spot(7.2, 0.5, 0.8, -math.pi / 2)}


def block(x0, y0, z0, x1, y1, z1) -> Mesh:
    p = np.array([[x, y, z] for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)], dtype=float)
    quads = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))
    return Mesh(p, np.array([t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))]))


def join(*meshes: Mesh) -> Mesh:
    n = np.cumsum([0, *(len(m.points) for m in meshes)])
    return Mesh(np.concatenate([m.points for m in meshes]), np.concatenate([m.triangles + k for m, k in zip(meshes, n)]))


class World:
    """The simulator, Nav2 and MoveIt in one. A joint position is a number that stands for a pose of the hand."""

    def __init__(self):
        self.t, self.base = 0.0, (2.5, 1.5, 0.0)
        self.poses = {tuple(CARRY): pose((0.0, 0.0, 0.8), arm_scene.level_hand(math.pi))}
        self.q, self.object, self.rel = list(CARRY), None, None
        self.log, self.held, self.meshes = [], None, {}
        self.no_plan, self.nav, self.slippery, self.pushed_out, self.askew = 0, "succeeded", False, False, 0.0

    # Nav2Client
    def now(self):
        return self.t

    def true_pose(self):
        return self.base

    def go(self, goal, limit_s):
        self.t += 10
        self.base = (goal["x"] + 0.15, goal["y"] - 0.1, goal["yaw_deg"] + 5)
        return {"status": self.nav, "error_msg": ""}

    # ArmClient
    def set_scene(self, meshes, boxes, held=None):
        self.meshes, self.boxes, self.held = meshes, boxes, held

    def to_pose(self, start, target):
        assert tuple(start) in self.poses
        if self.no_plan:
            self.no_plan -= 1
            return None
        q = [float(len(self.poses))] * 7
        self.poses[tuple(q)] = target
        return [(0.0, start), (1.0, q)]

    straight = to_pose

    def to_joints(self, start, goal):
        return [(0.0, start), (1.0, goal)]

    def free(self, q):
        assert tuple(q) in self.poses
        return True

    def hand(self, q):
        return self.poses[tuple(q)]

    # Robot
    def arm_base(self):
        x, y, deg = self.base
        return pose((x, y, 0.0), turned(math.radians(deg))) @ MOUNT

    def tip(self):
        return self.arm_base() @ self.poses[tuple(self.q)]

    def arm(self):
        return self.q

    def play(self, path):
        assert path[0][1] == self.q  # each starts where the one before ended
        self.t += path[-1][0]
        self.q = path[-1][1]
        self.log.append((self.q, self.rel is not None))
        self.follow()

    def follow(self):
        if self.rel is not None:
            self.object = self.tip() @ self.rel

    def fingers(self, position):
        rel = np.linalg.inv(self.tip()) @ self.object
        if position < FINGERS_OPEN:
            assert np.linalg.norm(rel[:3, 3]) < 0.03
            self.rel = None if self.slippery else rel @ pose((0, 0, 0), _about_y(self.askew))
            self.follow()
        else:
            self.rel = None
        return position

    def creep(self, x, y, yaw):
        self.base = (x, y, math.degrees(yaw))
        self.follow()

    def put_box(self, at, thing=None):
        self.object = at if not self.pushed_out else pose((0, -0.2, -0.7)) @ at

    def box(self, thing=None):
        return self.object


def _about_y(deg: float) -> np.ndarray:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(carry_eval, "_wait_still", lambda *a: None)
    return World()


def task(w, meshes=None):
    return Task(w, w, w, meshes or {}, FOOTPRINT, SPOTS)


def start(turn=0.0):
    s = SPOTS["from"]
    return standing(s, s.x + 0.03, s.y, s.yaw + math.radians(turn))


@pytest.mark.parametrize("turn", [0, 9, -9, 90, 180])
@pytest.mark.parametrize("fails", [0, 1])  # the second try has the hand turned half around
def test_the_box_ends_upright_on_the_other_piece(world, turn, fails):
    world.no_plan = fails
    r = task(world).run(start(turn))
    assert (r["status"], r["stage"], r["error"]) == ("carried", None, "")
    s = SPOTS["to"]
    assert world.object[:3, 3] == pytest.approx([s.x, s.y, s.z + carry_eval.GAP + carry_eval.BOX[2] / 2], abs=1e-3)
    assert r["tilt_deg"] == 0 and r["off_m"] < 0.005 and set(r["times"]) == set(carry_eval.STAGES)
    # in and out by the front, and the box in the hand from the second of the four or five moves on
    assert [held for _, held in world.log] == [False, False, True, True, True, True, True, False, False]


def test_a_box_that_hangs_askew_is_let_go_above_the_surface(world):
    world.askew = 6.0
    r = task(world).run(start())
    low = world.object[2, 3] - np.abs(world.object[2, :3]) @ np.array(carry_eval.BOX) / 2
    assert r["status"] == "carried" and r["tilt_deg"] == 6.0
    assert low == pytest.approx(SPOTS["to"].z + carry_eval.GAP, abs=1e-6)


def test_the_arm_does_not_move_without_a_whole_plan(world):
    world.no_plan = 10_000
    r = task(world).run(start())
    assert (r["status"], r["stage"]) == ("failed", "take") and "12 tries" in r["error"] and world.log == []
    assert "put" not in r["times"]


def test_failures(world):
    world.slippery = True
    r = task(world).run(start())
    assert r["stage"] == "take" and "not in the hand" in r["error"]
    w = World()
    w.nav = "aborted"
    r = task(w).run(start())
    assert (r["stage"], r["error"]) == ("drive there", "Nav2: aborted")
    w = World()
    w.pushed_out = True
    with pytest.raises(EvalError, match="set_collider with mesh"):
        task(w).run(start())


def test_a_fall_after_the_last_step_is_no_success(world):
    t = task(world)
    put = t.put
    t.put = lambda: (put(), world.put_box(pose((7.2, 0.9, 0.06), _about_y(90))))
    r = t.run(start())
    assert (r["status"], r["stage"], r["tilt_deg"]) == ("failed", "put", 90.0) and "from its place" in r["error"]


def test_scene_is_what_is_near_seen_from_the_arm(world):
    world.base = (1.6, 3.2, 90.0)
    t = task(world, {"shelf": block(1, 4, 0, 2, 4.4, 2), "far": block(7, 0, 0, 8, 1, 1)})
    t.scene(box=start())
    assert set(world.meshes) == {"shelf"} and world.meshes["shelf"].points.min(axis=0) == pytest.approx([0.5, -0.4, -0.28])
    assert world.boxes["box"][0][:3, 3] == pytest.approx([0.6, -0.03, 0.57])
    at, size = world.boxes["robot_base"]
    assert at[:3, 3] == pytest.approx([-0.3, 0, -0.155]) and size == pytest.approx((0.932, 0.794, 0.25))


def test_chain_starts_each_step_where_the_last_ended():
    seen = []

    def step(end):
        return lambda q: seen.append(q) or (None if end is None else [(0, q), (1, end)])

    assert [p[-1][1] for p in carry_eval.chain([step(1), step(2)], 0)] == [1, 2] and seen == [0, 1]
    assert carry_eval.chain([step(1), step(None), step(3)], 0) is None and len(seen) == 4


def test_spot():
    boards = join(*(block(0, 1, z, 1, 1.4, z + 0.02) for z in (0.1, 0.45, 0.8, 1.15)), block(0, 1.38, 0, 1, 1.4, 1.17))
    s = arm_scene.spot(boards, 0.5, 0.5, math.pi / 2, 0.25, 0.08)
    assert (s.x, s.z) == pytest.approx((0.5, 0.82)) and 1.08 <= s.y <= 1.08 + arm_scene.STEP
    assert arm_scene.spot(boards, 0.5, 0.5, math.pi / 2, 0.35, 0.08) is None  # 0.33 m free, and the top is too high
    solid = block(0, 1, 0, 1, 1.4, 1.8)
    assert arm_scene.spot(solid, 0.5, 0.5, math.pi / 2, 0.25, 0.08) is None  # its top is too high
    # a wall between two bays straight ahead: it goes to the side
    s = arm_scene.spot(join(boards, block(0.49, 1, 0, 0.51, 1.4, 1.17)), 0.5, 0.5, math.pi / 2, 0.25, 0.08)
    assert abs(s.x - 0.5) >= arm_scene.HAND
    # a closed door: no way in. A lamp on the board or a chair before it: beside it
    assert arm_scene.spot(join(boards, block(0, 0.98, 0, 1, 1, 1.17)), 0.5, 0.5, math.pi / 2, 0.25, 0.08) is None
    for other in (block(0.45, 1.05, 0.82, 0.55, 1.15, 1.0), block(0.3, 0.7, 0, 0.7, 0.9, 0.95)):
        s = arm_scene.spot(boards, 0.5, 0.5, math.pi / 2, 0.25, 0.08, 0.0, [other])
        assert abs(s.x - 0.5) >= arm_scene.HAND
    # flat things count too, and a height between two centimetres is one surface
    s = arm_scene.spot(boards, 0.5, 0.5, math.pi / 2, 0.25, 0.08, 0.0, [block(0.4, 1.0, 0.82, 0.6, 1.2, 0.832)])
    assert abs(s.x - 0.5) >= arm_scene.HAND
    for deg in range(0, 180, 7):
        a = math.radians(deg)
        desk = block(-0.6, -0.35, 0, 0.6, 0.35, 0.745)
        desk.points[:, :2] = desk.points[:, :2] @ np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]])
        assert arm_scene.spot(desk, 0.9 * math.sin(a), -0.9 * math.cos(a), a + math.pi / 2, 0.25, 0.15), deg
    # a lower front edge, and a top that is not quite even
    desk = join(block(-0.6, -0.35, 0, 0.6, -0.32, 0.739), block(-0.6, -0.32, 0, 0.6, -0.27, 0.75), block(-0.6, -0.27, 0, 0.6, 0.35, 0.748))
    assert arm_scene.spot(desk, 0, -0.9, math.pi / 2, 0.25, 0.15)
    # the box may start to the side, and the hand with it
    bay = join(boards, block(0.30, 1, 0, 0.32, 1.4, 1.17), block(0.60, 1, 0, 0.62, 1.4, 1.17))
    assert arm_scene.spot(bay, 0.46, 0.5, math.pi / 2, 0.25, 0.08) is not None
    s = arm_scene.spot(bay, 0.46, 0.5, math.pi / 2, 0.25, 0.08, 0.05)
    assert s is None or not 0.2 < s.x < 0.72


def test_spot_at_other_heights():
    high = join(block(0, 1, 1.4, 1, 1.4, 1.42), block(0, 1, 0.1, 1, 1.4, 0.12))
    assert arm_scene.spot(high, 0.5, 0.5, math.pi / 2, 0.25, 0.08) is None
    assert arm_scene.spot(high, 0.5, 0.5, math.pi / 2, 0.25, 0.08, level=(1.3, 1.5)).z == pytest.approx(1.42)


def test_toward():
    assert carry_eval.toward((1.0, 2.0, 0.0), (1.005, 2.0, 0.01)) is None
    assert carry_eval.toward((1.0, 2.0, 0.0), (1.0, 5.0, 0.0)) == pytest.approx((0, 0.15, 0))
    assert carry_eval.toward((1.0, 2.0, 3.1), (1.0, 2.0, -3.1)) == pytest.approx((0, 0, 2 * math.pi - 6.2))  # the short way round


def test_rotations():
    for r in (turned(0.3), turned(3.1), arm_scene.level_hand(0.4), arm_scene.level_hand(1.5, True), _about_y(170)):
        assert arm_scene.from_quaternion(*arm_scene.to_quaternion(r)) == pytest.approx(r)
        assert np.linalg.det(r) == pytest.approx(1)
    h = arm_scene.level_hand(math.pi / 2)
    assert h[:, 2] == pytest.approx([0, 1, 0]) and abs(h[0, 1]) == pytest.approx(1)
    assert carry_eval.CARTON.side(math.radians(-85), math.pi / 2) == pytest.approx(math.radians(95))


def test_starts_repeat_with_the_seed():
    s = SPOTS["from"]
    a, b = (carry_eval.starts(s, 20, 0.05, 10, 3) for _ in range(2))
    assert np.array_equal(a, b) and not np.array_equal(a, carry_eval.starts(s, 20, 0.05, 10, 4))
    assert all(abs(m[0, 3] - s.x) <= 0.05 and m[1, 3] == pytest.approx(s.y) for m in a)  # along the edge


@pytest.fixture
def scene(tmp_path, monkeypatch):
    (tmp_path / "moveit").mkdir()
    m = block(0, 1, 0.78, 1, 1.5, 0.8)
    text = ["room", *(f"* {k}\n0 0 0\n0 0 0 1\n1\nmesh\n{len(m.points)} {len(m.triangles)}\n"
                      + "\n".join(" ".join(map(str, r)) for r in [*m.points, *m.triangles])
                      + "\n0 0 0\n0 0 0 1\n0 0 0 0\n0" for k in ("desk", "table", "lamp")), "."]
    (tmp_path / "moveit" / "room.scene").write_text("\n".join(text))
    places = [{"id": f"dock:{k}", "x": 0.5, "y": 0.5, "yaw_deg": y} for k, y in (("desk", 90), ("table", -90), ("rug", 0))]
    monkeypatch.setattr(carry_eval.outputs, "nav_inputs", lambda s: {"scene": str(tmp_path), "places": places})
    return tmp_path


def test_furniture(scene):
    meshes, spots = carry_eval.furniture("s", "desk", "desk")
    assert set(meshes) == {"desk", "table", "lamp"} and spots["from"].z == pytest.approx(0.8) and spots["to"].y > spots["from"].y
    with pytest.raises(EvalError, match="there are: desk, table"):
        carry_eval.furniture("s", "desk", "lamp")
    with pytest.raises(EvalError, match="no surface on table"):
        carry_eval.furniture("s", "table", "desk")
    (scene / "moveit" / "room.scene").unlink()
    with pytest.raises(EvalError, match="agentic-sim-world-gen moveit-scene"):
        carry_eval.furniture("s", "desk", "table")


def test_a_planning_scene_that_does_not_fit_is_refused(scene, monkeypatch):
    monkeypatch.setattr(carry_eval.outputs, "scene_hash", lambda d: "new")
    for made, says in (({"frame": "base", "made_from": "new"}, "without --at"), ({"frame": "map", "made_from": "old"}, "earlier version")):
        (scene / "moveit" / "room.json").write_text(json.dumps(made))
        with pytest.raises(EvalError, match=says):
            carry_eval.furniture("s", "desk", "desk")
    (scene / "moveit" / "room.json").write_text(json.dumps({"frame": "map", "made_from": "new"}))
    assert carry_eval.furniture("s", "desk", "desk")
    (scene / "moveit" / "a.scene").write_text("an old name of the folder")
    (scene / "moveit" / "a.json").write_text(json.dumps({"frame": "map", "made_from": "old"}))
    assert carry_eval.furniture("s", "desk", "desk")


def test_one_of_a_row(scene):
    f = scene / "moveit" / "room.scene"
    f.write_text(f.read_text().replace("* table", "* racks/racks_r0c1"))
    assert "racks.r0c1" in carry_eval.furniture("s", "desk", "desk")[0]


def test_a_robot_without_an_arm_is_told_so(scene, monkeypatch):
    (scene / "ros").mkdir()
    (scene / "ros" / "robot.json").write_text(json.dumps({"footprint": FOOTPRINT}))
    monkeypatch.setattr(carry_eval.outputs, "ros2_package", lambda s: {"scene": str(scene)})
    with pytest.raises(EvalError, match="ridgeback_franka"):
        carry_eval.evaluate("s", "py", "desk", "table", 1)


@pytest.fixture
def loop(scene, monkeypatch):
    """evaluate() on a World: the desk to the table."""
    (scene / "ros").mkdir()
    (scene / "ros" / "robot.json").write_text(json.dumps({"footprint": FOOTPRINT, "topics": {}, "arm": {"joints": carry_eval.JOINTS}}))
    w = World()
    w.resets, w.alive = 0, []
    monkeypatch.setattr(carry_eval, "furniture", lambda *a: ({}, SPOTS))
    monkeypatch.setattr(carry_eval.outputs, "ros2_package", lambda s: {"scene": str(scene)})
    for name in ("check_moveit", "_wait_still"):
        monkeypatch.setattr(carry_eval, name, lambda *a: None)
    monkeypatch.setattr(carry_eval.bringup_eval, "check_free", lambda: None)
    monkeypatch.setattr(carry_eval.bringup_eval, "check_running", lambda: None)
    monkeypatch.setattr(carry_eval.bringup_eval, "bringup", lambda *a, **k: contextlib.nullcontext((w, 1e9)))
    monkeypatch.setattr(carry_eval, "move_group", lambda log: contextlib.nullcontext(lambda: None))
    monkeypatch.setattr(carry_eval, "ArmClient", lambda: contextlib.nullcontext(w))
    monkeypatch.setattr(carry_eval, "Robot", lambda *a: contextlib.nullcontext(w))
    monkeypatch.setattr(carry_eval, "_wait_ready", lambda *a: ("", ""))
    monkeypatch.setattr(carry_eval, "_transient", lambda s: False)
    monkeypatch.setattr(carry_eval, "_wait_localized", lambda *a: (True, ""))
    monkeypatch.setattr(carry_eval, "check_alive", lambda *a: w.alive.append(1))
    w.ready = lambda: True

    def reset(*a):
        w.resets += 1
        w.base = (2.5, 1.5, 0.0)

    monkeypatch.setattr(carry_eval, "_reset_start", reset)
    return w


def runs(n):
    return carry_eval.evaluate("s", "py", "desk", "table", n, sleep=lambda s: None)


def test_runs_go_on_after_a_failed_one(loop):
    go, calls = loop.go, []

    def second_fails(goal, limit_s):
        calls.append(goal)
        loop.nav = "aborted" if len(calls) == 3 else "succeeded"
        return go(goal, limit_s)

    loop.go = second_fails
    r = runs(3)
    assert [x["status"] for x in r["runs"]] == ["carried", "failed", "carried"] and "next" not in r
    assert loop.resets == 1 and loop.alive == [1]
    assert json.loads(open(r["carry_json"]).read())["runs"] == r["runs"]


def test_a_box_lost_on_the_way_is_no_failure_of_put(loop):
    go = loop.go

    def bumpy(goal, limit_s):
        loop.rel = None  # nothing holds it any more
        return go(goal, limit_s)

    loop.go = bumpy
    r = runs(1)["runs"][0]
    assert (r["status"], r["stage"]) == ("failed", "drive on") and "not in the hand" in r["error"]


def test_an_arm_that_does_not_come_back_ends_the_runs_with_what_there_is(loop):
    loop.nav = "aborted"
    plan = loop.to_joints
    loop.to_joints = lambda start, goal: plan(start, goal) if not loop.resets else None
    r = runs(3)
    assert len(r["runs"]) == 1 and "carrying pose" in r["next"] and json.loads(open(r["carry_json"]).read())["next"] == r["next"]


def test_an_arm_that_never_gets_there_is_an_error(loop):
    loop.to_joints = lambda *a: None
    with pytest.raises(EvalError, match="carrying pose"):
        runs(1)


def test_a_dead_nav2_is_no_failed_run(loop, monkeypatch):
    def dead(*a):
        raise EvalError("Nav2 does not answer")

    monkeypatch.setattr(carry_eval, "check_alive", dead)
    loop.nav = "aborted"
    with pytest.raises(EvalError, match="does not answer"):
        runs(1)


@pytest.mark.parametrize(("result", "code"), [({}, 0), ({"next": "stuck"}, 1), (EvalError("no"), 1), (OutputsError("no"), 1)])
def test_main(monkeypatch, capsys, result, code):
    rows = [{"status": "carried", "stage": None, "off_m": 0.004, "tilt_deg": 0.1, "elapsed_s": 80.0, "times": dict.fromkeys(carry_eval.STAGES, 20.0)},
            {"status": "failed", "stage": "take", "off_m": 5.0, "tilt_deg": 0.0, "elapsed_s": 30.0, "times": {"drive there": 12.0, "take": 18.0}}]

    def fake(*a):
        if isinstance(result, Exception):
            raise result
        return {"runs": rows, "carry_json": "carry.json", **result}

    monkeypatch.setattr(carry_eval, "evaluate", fake)
    monkeypatch.setattr(carry_eval.bringup_eval, "stop_on_signals", lambda: None)
    assert carry_eval.main(["s", "--isaac-python", "py", "--from", "a", "--to", "b"]) == code
    if not isinstance(result, Exception):
        assert "carried 1/2, median 80 s" in capsys.readouterr().out


def test_a_command_of_the_arm_is_for_a_little_later():
    """Sent for the time it is computed for, it would come late, and the arm would jerk."""
    robot, sent = carry_eval.Robot.__new__(carry_eval.Robot), []
    w = World()
    w.t = 5.0
    robot._nav, robot._joints = w, {}

    def send(names, positions, due=0.0):
        sent.append((w.t, due, positions[0]))
        robot._joints.update(zip(names, positions))

    robot._send, robot.wait = send, lambda s: setattr(w, "t", w.t + s)
    robot.play([(0.0, [0.0] * 7), (1.0, [2.0] * 7)])
    for t, due, q in sent[:-1]:
        assert due == pytest.approx(t + carry_eval.AHEAD_S) and q == pytest.approx(min(2.0 * (due - 5.0), 2.0))
    assert sent[-1][1:] == (pytest.approx(6.0 + carry_eval.AHEAD_S), 2.0)


def test_a_take_is_planned_for_the_base_that_is_asked_for(world):
    world.object = start()
    t, seen = task(world), []
    scene = t.scene
    t.scene = lambda **kw: (seen.append(kw["base"]), scene(**kw))[1]
    base = pose((1.0, 3.0, 0.3))
    assert t.grasp(world.object, False, list(CARRY), base) and len(seen) == 2 and all(b is base for b in seen)


def test_a_box_that_leans_where_it_is_put_is_an_error(world):
    world.object = start() @ pose((0, 0, 0), _about_y(12))
    with pytest.raises(EvalError, match="does not stand where it is put: it leans by 12 deg"):
        task(world).stays(start())


def test_the_base_goes_nearer_to_put_it_down(world):
    t = task(world)
    t.held = lambda: None
    t.carry()
    far, spot = world.base, t.spots["to"]
    t.nearer = 0.08
    t.carry()
    assert math.dist(far[:2], (spot.x, spot.y)) == pytest.approx(carry_eval.STAND, abs=1e-3)
    assert math.dist(world.base[:2], (spot.x, spot.y)) == pytest.approx(carry_eval.STAND - 0.08)
    assert math.degrees(spot.yaw) == pytest.approx(world.base[2])
