"""cart_eval on a flat world: a robot with two wheels, a lift, and a cart that goes along when it is lifted."""

import contextlib
import json
import math
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from agentic_sim_world_gen_ros import cart_eval, sim_body
from agentic_sim_world_gen_ros.arm_scene import pose, turned
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from agentic_sim_world_gen_ros.outputs import OutputsError

ROBOT = {"footprint": [[0.4, 0.33], [0.4, -0.33], [-1.03, -0.33], [-1.03, 0.33]], "topics": {}, "pose": {"x": 0.0, "y": 0.0, "yaw_deg": 0.0},
         "lift": {"max": 0.04, "speed": 0.02, "plate": {"centre": [-0.256, 0.0, 0.227], "size": [1.01, 0.65]}}}
FROM, TO = (6.0, 2.0, 0.4), (12.0, 8.0, math.pi / 2)
HALF_GAP = cart_eval.CART[1] / 2 - cart_eval.LEG  # between the legs


class World:
    """The simulator, Nav2 and the Truck in one."""

    def __init__(self):
        self.t, self.at, self.v, self.z = 0.0, (0.0, 0.0, 0.0), (0.0, 0.0), 0.0
        self.cart, self.held, self.off = None, None, (0.2, -0.24, 0.24)  # off: as far as Nav2 may be from the goal
        self.cleared, self.events = True, []
        self.nav, self.outlines, self.goals, self.stuck, self.jam, self.drop, self.puts = "succeeded", [], [], False, False, False, 0

    def now(self):
        return self.t

    def true_pose(self):
        return self.at[0], self.at[1], math.degrees(self.at[2])

    def wait(self, s):
        n = max(1, round(s / 0.05))
        for _ in range(n):
            x, y, a = self.at
            v, w = (0.0, 0.0) if self.stuck else self.v
            self.at = (x + v * math.cos(a) * 0.05, y + v * math.sin(a) * 0.05, a + w * 0.05)
            self.t += 0.05
        self._carry()
        if self.cart is not None and self.held is None:
            x, y, a = cart_eval.off_line((self.cart[0, 3], self.cart[1, 3], math.atan2(self.cart[1, 0], self.cart[0, 0])), self.at)
            if x + 0.4 > -0.45 and x - 1.03 < 0.45:  # some of it is between the legs
                for cx in (0.4, -1.03):
                    for cy in (0.33, -0.33):
                        px, py = x + cx * math.cos(a) - cy * math.sin(a), y + cx * math.sin(a) + cy * math.cos(a)
                        assert abs(px) > 0.45 or abs(py) < HALF_GAP, "it ran into a leg"

    def _carry(self):
        if self.held is not None:
            self.cart = pose((*self.at[:2], self.z), turned(self.at[2])) @ self.held

    def drive(self, v, w):
        self.v = (v, w)

    def go(self, goal, limit_s):
        self.goals.append((goal, self.outlines[-1] if self.outlines else None))
        self.t += 10
        if self.nav == "succeeded":
            p = cart_eval.ahead((goal["x"], goal["y"], math.radians(goal["yaw_deg"])), *self.off[:2])
            self.at = (p[0], p[1], p[2] + self.off[2])
            if self.drop:
                self.held = None
            self._carry()
        return {"status": self.nav, "error_msg": ""}

    def clear_costmaps(self):
        self.events.append("clear")
        return self.cleared

    def lift(self, z):
        if self.jam:
            return
        if z > 0 and self.held is None:
            self.held = np.linalg.inv(pose((*self.at[:2], 0.0), turned(self.at[2]))) @ self.cart
        self.z = max(0.0, z - 0.023) if self.held is not None else 0.0
        self._carry()
        if z == 0:
            self.held = None
        self.pos = z

    pos = 0.0

    def lift_at(self):
        return self.pos

    def outline(self, points):
        self.outlines.append(points)
        self.events.append("outline")

    def put(self, name, uri, at):
        self.puts += 1
        self.events.append("put")
        self.cart, self.held = at, None

    def where(self):
        return self.cart

    def ready(self):
        return True


@pytest.fixture(autouse=True)
def _still(monkeypatch):
    monkeypatch.setattr(cart_eval, "_wait_still", lambda *a: None)


def task(w):
    return cart_eval.Task(w, w, ROBOT, TO, lambda: 0.0, lambda s: None)


@pytest.mark.parametrize("off", [(0, 0, 0), (0.2, 0.5, 0.25), (-0.2, -0.5, 0.25), (0.25, -0.24, -0.3)])
def test_the_cart_ends_at_its_place(off):
    w = World()
    w.off = off
    r = task(w).run(FROM)
    assert (r["status"], r["stage"], r["error"]) == ("carried", None, "")
    x, y, _ = cart_eval.ahead(TO, -0.256)
    assert w.cart[:3, 3] == pytest.approx([x, y, 0], abs=0.04) and r["off_m"] < 0.04 and abs(r["turned_deg"]) < 2.5
    assert set(r["times"]) == set(cart_eval.STAGES) and w.held is None and w.pos == 0
    assert cart_eval.off_line(TO, w.at)[0] == pytest.approx(-2.0, abs=0.05)  # out from under it
    assert w.events == ["put", "clear", "outline", "clear", "outline"]  # the legs of the cart are not left on the costmaps
    (there, bare), (on, wide) = w.goals
    assert bare is None and max(p[1] for p in wide) == 0.47 and w.outlines[-1] == ROBOT["footprint"]
    assert (there["x"], there["y"]) == pytest.approx(cart_eval.ahead(FROM, -2.0)[:2]) and on["y"] == pytest.approx(6.0)


@pytest.mark.parametrize(("change", "stage", "says"), [
    ({"nav": "aborted"}, "drive there", "Nav2: aborted"), ({"stuck": True}, "pick up", "to go on the line"),
    ({"jam": True}, "pick up", "the lift is at"), ({"drop": True}, "drive on", "from the middle of the plate")])
def test_failures(change, stage, says):
    w = World()
    vars(w).update(change)
    if "drop" in change:
        go = w.go
        w.drop, w.go = False, lambda g, s: (setattr(w, "drop", len(w.goals) == 1), go(g, s))[1]
    r = task(w).run(FROM)
    assert (r["status"], r["stage"]) == ("failed", stage) and says in r["error"] and w.v == (0.0, 0.0)


def test_a_cart_that_stays_down():
    w = World()
    w.lift = lambda z: setattr(w, "pos", z)
    assert "rose by 0 mm" in task(w).run(FROM)["error"]


def test_costmaps_that_cannot_be_cleared_are_no_failure_of_the_robot():
    w = World()
    w.cleared = False
    with pytest.raises(EvalError, match="could not be cleared"):
        task(w).run(FROM)


@pytest.mark.parametrize(("y", "yaw", "tilt", "ok"), [(7.744, 0, 0, True), (7.5, 0, 0, False), (7.744, 7, 0, False), (7.744, -7, 0, False),
                                                      (7.744, 0, 4, False), (7.70, 3, 1, True)])
def test_a_cart_put_down_askew_is_no_success(y, yaw, tilt, ok):
    w = World()
    t = task(w)
    down, c, s = t.put_down, math.cos(math.radians(tilt)), math.sin(math.radians(tilt))
    lean = np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
    t.put_down = lambda: (down(), w.put("", "", pose((12.0, y, 0.0), turned(math.pi / 2 + math.radians(yaw)) @ lean)))
    r = t.run(FROM)
    assert (r["status"], r["stage"]) == (("carried", None) if ok else ("failed", "put down"))
    assert ok or "from its place" in r["error"] and f"tilted by {tilt} deg" in r["error"]


@pytest.mark.parametrize("off", [(0.0, 0.05, 0.0), (0.0, 0.0, 0.06)])
def test_out_of_line_it_goes_back_and_tries_again(off):
    w, passes = World(), []
    t = task(w)

    def line(line, goal, good_after=2):
        passes.append(goal)
        return (goal, 0.0, 0.0) if passes.count(-1.0) > good_after else (goal, *off[1:])

    t.line = line
    t.in_line(TO, -1.0)
    assert passes == [-1.0, -2.0, -1.0, -2.0, -1.0]
    passes.clear()
    t.line = lambda a, b: line(a, b, 99)
    with pytest.raises(cart_eval.StageError, match="not in line after 5 tries"):
        t.in_line(TO, -1.0)


def test_the_outline_goes_to_both_costmaps_and_is_waited_for(monkeypatch):
    msgs = SimpleNamespace(Polygon=lambda points: SimpleNamespace(points=points), Point32=lambda x, y: SimpleNamespace(x=x, y=y),
                           PolygonStamped="PolygonStamped")
    monkeypatch.setitem(sys.modules, "geometry_msgs", SimpleNamespace(msg=msgs))
    monkeypatch.setitem(sys.modules, "geometry_msgs.msg", msgs)
    monkeypatch.setitem(sys.modules, "std_msgs", SimpleNamespace(msg=SimpleNamespace(Float32="Float32")))
    monkeypatch.setitem(sys.modules, "std_msgs.msg", SimpleNamespace(Float32="Float32"))
    subs, asked, waits = {}, {}, []

    class Node:
        def create_publisher(self, kind, topic, depth):
            return SimpleNamespace(publish=lambda m: asked.update({topic: m}))

        def create_subscription(self, kind, topic, cb, depth):
            subs[topic] = cb

    truck = cart_eval.Truck(None, {})
    truck._connect(Node())
    old, new = ROBOT["footprint"], cart_eval.loaded_footprint(ROBOT["footprint"], -0.256)
    slow = {"local": 3, "global": 6}  # they go on with the old one for a while

    def wait(s):
        waits.append(s)
        for c, k in slow.items():
            points = asked[f"/{c}_costmap/footprint"].points if len(waits) >= k else [SimpleNamespace(x=x, y=y) for x, y in old]
            subs[f"/{c}_costmap/published_footprint"](SimpleNamespace(polygon=SimpleNamespace(points=points)))

    truck.wait = wait
    truck.outline(new)
    assert len(waits) == 6
    slow["global"] = 10**6
    waits.clear()
    with pytest.raises(EvalError, match="did not take the outline"):
        truck.outline(new)


def test_after_a_failure_the_cart_is_out_of_the_way():
    w = World()
    t = task(w)
    w.at, w.cart, w.pos = (0.5, 0.0, 0.0), pose((0.2, 0.0, 0.0), turned(0.0)), 0.04  # dropped where the robot starts
    t.recover([(4.0, 0.0, 0.0), TO])
    assert w.cart[:3, 3] == pytest.approx(t.cart_of(TO)[:3, 3]) and w.pos == 0 and w.outlines == [ROBOT["footprint"]]


def test_steer_turns_first_and_slows_down():
    assert cart_eval.steer((-1.0, 0.0, 0.0), 0.0) == (cart_eval.SPEED, 0.0)
    v, w = cart_eval.steer((-1.0, 0.0, 1.0), 0.0)
    assert v == 0 and w == -cart_eval.TURN
    v, w = cart_eval.steer((0.0, 0.1, 0.0), -1.0)  # backwards, too far left: the back to the right is a turn to the left
    assert v < 0 < w
    assert cart_eval.steer((-0.01, 0.0, 0.0), 0.0)[0] == cart_eval.SLOW


def test_the_cart_fits_the_robot():
    lift = ROBOT["lift"]
    assert lift["plate"]["centre"][2] < cart_eval.DECK_Z < lift["plate"]["centre"][2] + lift["max"] - cart_eval.LIFTED_M
    assert HALF_GAP - 0.33 >= 0.09
    # all of it is out from under the cart where it starts to steer, and at the gate
    assert -0.256 - 0.45 - 0.4 - cart_eval.GATE_M > -cart_eval.BEHIND_M + 0.5
    assert cart_eval.loaded_footprint(ROBOT["footprint"], -0.256) == [[0.4, 0.47], [0.4, -0.47], [-1.03, -0.47], [-1.03, 0.47]]
    text = cart_eval.cart_usda(80)
    assert "mass = 80" in text and text.count("RigidBodyAPI") == 1 and text.count('"invisible"') == 1
    cubes = {c.split('"')[0]: c for c in text.split('def Cube "')[1:]}
    assert {n for n, c in cubes.items() if "CollisionAPI" in c} == {"deck", "leg0", "leg1", "leg2", "leg3", "load"} and "invisible" in cubes["load"]
    # what is seen of the load fills the box that the physics has for it, and stands on the deck
    high = cart_eval.PALLET[2] + 2 * cart_eval.CARTON[2]
    for i, (low, up) in enumerate(((-0.4, 0.4), (-0.3, 0.3), (0.0, high))):
        ends = [(at[i] - size[i] / 2, at[i] + size[i] / 2) for _, size, at, _ in cart_eval.load_parts()]
        assert (min(e[0] for e in ends), max(e[1] for e in ends)) == pytest.approx((low, up), abs=0.004)
    # and in the file both stand on the top of the deck
    def ends_z(name):
        at, size = (eval(cubes[name].split(f"xformOp:{op} = ")[1].splitlines()[0])[2] for op in ("translate", "scale"))
        return at - size / 2, at + size / 2
    top = ends_z("deck")[1]
    assert ends_z("load") == pytest.approx((top, top + high), abs=0.001)
    assert ends_z("skid0")[0] == pytest.approx(top, abs=0.001) and ends_z("carton7")[1] == pytest.approx(top + high, abs=0.004)
    assert cart_eval.PALLET[0] < cart_eval.CART[0] and cart_eval.PALLET[1] < cart_eval.CART[1]


def test_starts_repeat_with_the_seed():
    a, b = (cart_eval.starts(FROM, 20, 0.1, 5, 3) for _ in range(2))
    assert a == b != cart_eval.starts(FROM, 20, 0.1, 5, 4)
    off = [cart_eval.off_line(FROM, p) for p in a]
    assert all(abs(x) <= 0.1 and abs(y) <= 0.1 and abs(t) <= math.radians(5) for x, y, t in off) and max(abs(o[1]) for o in off) > 0.05


@pytest.fixture
def scene(tmp_path, monkeypatch):
    from PIL import Image

    grid = np.full((240, 320), 254, np.uint8)  # 16 x 12 m from -2, -2
    grid[:, 200:204] = 0  # a wall at x 8.0 to 8.2
    grid[200:, 200:204] = 254  # rows count from the top: open below y 0
    (tmp_path / "ros").mkdir()
    (tmp_path / "ros" / "robot.json").write_text(json.dumps(ROBOT))
    Image.fromarray(grid).save(tmp_path / "map.pgm")
    (tmp_path / "map.yaml").write_text("image: map.pgm\nmode: trinary\nresolution: 0.05\norigin: [-2.0, -2.0, 0.0]\n")
    places = [{"id": "a", "x": 5.0, "y": 3.0, "yaw_deg": 0.0}, {"id": "b", "x": 12.0, "y": 3.0, "yaw_deg": 0.0},
              {"id": "wall", "x": 9.5, "y": 3.0, "yaw_deg": 0.0}, {"id": "home", "x": 3.0, "y": 0.0, "yaw_deg": 0.0}]
    monkeypatch.setattr(cart_eval.outputs, "ros2_package", lambda s: {"scene": str(tmp_path)})
    monkeypatch.setattr(cart_eval.outputs, "nav_inputs", lambda s: {"places": places, "map_yaml": str(tmp_path / "map.yaml")})
    return tmp_path


def test_the_map(scene):
    y = str(scene / "map.yaml")
    assert cart_eval.blocked(y, (7.0, 3.0, 0.0), (-1, 0.9, -0.4, 0.4)) is None
    x, _ = cart_eval.blocked(y, (7.0, 3.0, 0.0), (-1, 1.1, -0.4, 0.4))
    assert x == pytest.approx(8.0, abs=0.06)
    assert cart_eval.blocked(y, (7.0, -1.0, 0.0), (-1, 2, -0.4, 0.4)) is None  # y goes up, the rows of the image down
    assert cart_eval.blocked(y, (-1.5, 3.0, 0.0), (-1, 0, 0, 0)) is not None  # off the map


@pytest.mark.parametrize(("start", "goal", "says"), [("a", "wall", "no room at --to"), ("nope", "a", "one of a, b, wall"), ("1,2", "a", "one of"),
                                                    ("a", "5,4,90", "--from and --to are 1.0 m"), ("home", "b", "--from and the start of the robot are 3.0 m"),
                                                    ("b", "home", "--to and the start of the robot are 3.0 m")])
def test_places_that_do_not_do(scene, start, goal, says):
    with pytest.raises(EvalError, match=says):
        cart_eval.evaluate("s", "py", start, goal, 1)


def test_each_start_needs_room(scene):
    y, at = str(scene / "map.yaml"), {"from": (5.0, 3.0, 0.0), "to": (12.0, 3.0, 0.0)}
    cart_eval.check_places(at, [at["from"]], ROBOT, y, 0.1)
    for bad in ((7.7, 3.0, 0.0), (7.5, 3.0, math.pi / 4)):  # the front, and only a corner
        with pytest.raises(EvalError, match="no room at --from"):
            cart_eval.check_places(at, [at["from"], bad], ROBOT, y, 0.1)
    cart_eval.check_places(at, [(7.5, 3.0, 0.0)], ROBOT, y, 0.1)
    near = {**at, "to": (8.6, -1.0, 0.0), "from": (5.0, -1.0, 0.0)}  # 3.6 m
    cart_eval.check_places(near, [], ROBOT, y, 0.05)
    with pytest.raises(EvalError, match="it takes 4.2 m"):
        cart_eval.check_places(near, [], ROBOT, y, 0.5)


def test_a_robot_without_a_lift_is_told_so(scene):
    (scene / "ros" / "robot.json").write_text(json.dumps({**ROBOT, "lift": None}))
    with pytest.raises(EvalError, match="iw_hub"):
        cart_eval.evaluate("s", "py", "a", "b", 1)


@pytest.fixture
def loop(scene, monkeypatch):
    w = World()
    w.resets, w.alive = 0, 0
    b = cart_eval.bringup_eval
    monkeypatch.setattr(b, "check_free", lambda: None)
    monkeypatch.setattr(b, "check_running", lambda: None)
    monkeypatch.setattr(b, "bringup", lambda *a, **k: contextlib.nullcontext((w, 1e9)))
    monkeypatch.setattr(cart_eval, "Truck", lambda *a: contextlib.nullcontext(w))
    monkeypatch.setattr(cart_eval, "_wait_ready", lambda *a: ("", ""))
    monkeypatch.setattr(cart_eval, "_transient", lambda s: False)
    monkeypatch.setattr(cart_eval, "_wait_localized", lambda *a: (True, ""))
    monkeypatch.setattr(cart_eval, "check_alive", lambda *a: setattr(w, "alive", w.alive + 1))
    monkeypatch.setattr(cart_eval, "_reset_start", lambda *a: setattr(w, "resets", w.resets + 1))
    return w


def runs(n):
    return cart_eval.evaluate("s", "py", "a", "12,3,0", n, sleep=lambda s: None)


def test_runs_go_on_after_a_failed_one(loop, scene):
    go = loop.go

    def fourth_fails(goal, limit_s):  # with the cart on the lift
        loop.nav = "aborted" if len(loop.goals) == 3 else "succeeded"
        return go(goal, limit_s)

    loop.go = fourth_fails
    r = runs(3)
    assert [(x["status"], x["stage"]) for x in r["runs"]] == [("carried", None), ("failed", "drive on"), ("carried", None)] and "next" not in r
    assert (loop.resets, loop.alive, loop.puts) == (1, 1, 4) and loop.goals[4][1] == ROBOT["footprint"]
    assert json.loads((scene / "nav2_eval" / "cart.json").read_text())["runs"] == r["runs"] and (scene / "assets" / "cart.usda").is_file()


def test_a_lift_that_stays_up_ends_the_runs(loop):
    loop.nav, loop.pos, loop.jam = "aborted", 0.04, True
    r = runs(3)
    assert len(r["runs"]) == 1 and "the lift is at 4.0 cm" in r["next"]


@pytest.mark.parametrize(("result", "code"), [({}, 0), ({"next": "stuck"}, 1), (EvalError("no"), 1), (OutputsError("no"), 1)])
def test_main(monkeypatch, capsys, result, code):
    rows = [{"status": "carried", "stage": None, "off_m": 0.012, "turned_deg": 0.1, "elapsed_s": 80.0, "times": dict.fromkeys(cart_eval.STAGES, 20.0)},
            {"status": "failed", "stage": "pick up", "off_m": 5.0, "turned_deg": 0.0, "elapsed_s": 30.0, "times": {"drive there": 12.0, "pick up": 18.0}}]

    def fake(*a):
        if isinstance(result, Exception):
            raise result
        return {"runs": rows, "cart_json": "cart.json", **result}

    monkeypatch.setattr(cart_eval, "evaluate", fake)
    monkeypatch.setattr(cart_eval.bringup_eval, "stop_on_signals", lambda: None)
    assert cart_eval.main(["s", "--isaac-python", "py", "--from", "a", "--to", "b"]) == code
    if not isinstance(result, Exception):
        assert "carried 1/2, median 80 s, 1.2 cm from its place (at most 1.2)" in capsys.readouterr().out


def test_status_word():
    assert sim_body.CARRIED == "carried"
