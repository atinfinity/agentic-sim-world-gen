"""tidy_eval without ROS: the World of carry_eval with several things in it."""

from __future__ import annotations

import contextlib
import json
import math

import numpy as np
import pytest
import test_carry_eval
from agentic_sim_world_gen_ros import arm_scene, carry_eval, tidy_eval
from agentic_sim_world_gen_ros.arm_scene import Spot, pose
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from agentic_sim_world_gen_ros.tidy_eval import ITEMS
from test_carry_eval import FOOTPRINT, block

THINGS = {"sugar_box": "shelf", "soup_can": "shelf", "gelatin_box": "desk"}
MESHES = {"table": block(0, 3, 0, 2.4, 3.8, 0.75), "shelf": block(4, 3, 0, 5.4, 3.5, 0.8), "desk": block(4, 0, 0, 5.4, 0.6, 0.72)}
PLACES = [{"id": "dock:table", "x": 1.2, "y": 2.4, "yaw_deg": 90.0}, {"id": "dock:shelf", "x": 4.7, "y": 2.4, "yaw_deg": 90.0},
          {"id": "dock:desk", "x": 4.7, "y": 1.2, "yaw_deg": -90.0}]


class World(test_carry_eval.World):
    """The hand holds the thing that is between the fingers."""

    def __init__(self):
        super().__init__()
        self.things, self.files, self.mine, self.puts = {}, {}, None, []
        self.on_put = lambda name: None

    def put_box(self, at, thing=None):
        self.puts.append(thing.name)
        self.things[thing.name], self.files[thing.name] = at, thing.file

    def box(self, thing=None):
        return self.things[thing.name]

    def fingers(self, position):
        if position == 0.0:
            near = {k: np.linalg.norm((np.linalg.inv(self.tip()) @ at)[:2, 3]) for k, at in self.things.items()}
            name = min(near, key=near.get)
            if near[name] < 0.05 and not self.slippery:
                self.mine, self.rel = name, np.linalg.inv(self.tip()) @ self.things[name]
        elif self.mine:
            name, self.mine, self.rel = self.mine, None, None
            self.on_put(name)
        return position

    def follow(self):
        if self.rel is not None:
            self.things[self.mine] = self.tip() @ self.rel


@pytest.fixture
def loop(tmp_path, monkeypatch):
    w = World()
    w.resets = 0
    monkeypatch.setattr(carry_eval, "_wait_still", lambda *a: None)
    monkeypatch.setattr(tidy_eval, "package", lambda s: ({"scene": str(tmp_path)}, tmp_path, {"footprint": FOOTPRINT, "topics": {}}))
    monkeypatch.setattr(tidy_eval, "check_moveit", lambda: None)
    monkeypatch.setattr(tidy_eval, "planning_scene", lambda d: (d / "x.scene", {}))
    monkeypatch.setattr(tidy_eval.arm_scene, "read", lambda f: MESHES)
    monkeypatch.setattr(tidy_eval.outputs, "nav_inputs", lambda s: {"places": PLACES})
    monkeypatch.setattr(tidy_eval.bringup_eval, "check_free", lambda: None)
    monkeypatch.setattr(tidy_eval.bringup_eval, "check_running", lambda: None)
    monkeypatch.setattr(tidy_eval.bringup_eval, "bringup", lambda *a, args, **k: contextlib.nullcontext((w, 1e9)) if args["cpu"] == "true" else pytest.fail("on the GPU"))
    monkeypatch.setattr(tidy_eval, "move_group", lambda log: contextlib.nullcontext(lambda: None))
    monkeypatch.setattr(tidy_eval, "ArmClient", lambda: contextlib.nullcontext(w))
    monkeypatch.setattr(tidy_eval, "Robot", lambda *a: contextlib.nullcontext(w))
    monkeypatch.setattr(tidy_eval, "wait_ready", lambda *a: lambda at: True)
    monkeypatch.setattr(tidy_eval, "check_alive", lambda *a: None)

    def reset(*a):
        w.resets += 1
        w.base = (2.5, 1.5, 0.0)

    monkeypatch.setattr(tidy_eval, "_reset_start", reset)
    return w


def rounds(n, things=THINGS, **kw):
    return tidy_eval.evaluate("s", "py", "table", things, n, sleep=lambda s: None, **kw)


def test_what_the_hand_can_take():
    ok = [k for k, i in ITEMS.items() if not tidy_eval.refused(i)]
    assert ok == ["sugar_box", "soup_can", "mustard_bottle", "pudding_box", "gelatin_box", "potted_meat_can"]
    assert tidy_eval.refused(ITEMS["cracker_box"]) == "7.2 cm across the fingers, more than 7, 16.4 cm deep, more than 12, 21.3 cm tall, not 6 to 20"
    assert "kg, more than 1" in tidy_eval.refused(ITEMS["sugar_box"]._replace(kg=1.2))


@pytest.mark.parametrize("name", [k for k, i in ITEMS.items() if not tidy_eval.refused(i)])
def test_the_hand_does_not_touch_what_it_stands_on_nor_its_palm_the_thing(name):
    thing = carry_eval.Thing(name, ITEMS[name].size, "")
    x, y, z = thing.grip
    deep, _, tall = thing.size
    assert y == 0 and z + tall / 2 >= 0.055 - 1e-9 and z + 0.01 <= tall / 2
    assert -deep / 2 < x <= 0 and x + deep / 2 <= 0.035 + 1e-9


def test_the_side_it_is_taken_from():
    flat, can = (carry_eval.Thing("a", s, "") for s in ((0.1, 0.04, 0.1), (0.06, 0.06, 0.1)))
    up = math.pi / 2
    assert flat.side(up + 0.1, up) == pytest.approx(up + 0.1) and flat.side(-up + 0.1, up) == pytest.approx(up + 0.1)
    assert can.side(0.1, up) == pytest.approx(up + 0.1) and abs(flat.side(0.1, up) - up) > 1  # never across its deep side


def test_wanted():
    assert tidy_eval.wanted(["sugar_box=shelf", "soup_can=desk"]) == {"sugar_box": "shelf", "soup_can": "desk"}
    for bad, says in ((["spoon=desk"], "there are: sugar_box, .*potted_meat_can$"), (["mug=desk"], "cannot take the mug: 9.3 cm across"),
                      (["soup_can"], "takes NAME=TO"), (["soup_can=desk", "soup_can=shelf"], "twice")):
        with pytest.raises(EvalError, match=says):
            tidy_eval.wanted(bad)


def test_a_row_of_places():
    assert len(arm_scene.row(iter([Spot(0.0, 0.0, 0.8, math.pi / 2), Spot(0.1, 0.4, 0.8, math.pi / 2)]), 2, 0.25)) == 1  # one behind the other
    s = [Spot(x, 0.0, 0.8, math.pi / 2) for x in (0.0, 0.05, -0.05, 0.25, -0.25, 0.5)]
    assert [p.x for p in arm_scene.row(iter(s), 3, 0.25)] == [0.0, 0.25, -0.25]
    assert len(arm_scene.row(iter(s), 9, 0.25)) == 4
    assert {p.x for p in arm_scene.row(iter([s[0], *(s[0]._replace(x=x) for x in (0.15, -0.15))]), 2, 0.25)} == {0.15, -0.15}


def test_each_thing_goes_to_its_place(loop, tmp_path):
    r = rounds(2)
    assert [(x["round"], x["thing"], x["status"]) for x in r["runs"]] == [(k, n, "carried") for k in (1, 2) for n in THINGS] and "next" not in r
    assert {n: (t["to"], t["placed"], t["tried"]) for n, t in r["things"].items()} == {n: (to, 2, 2) for n, to in THINGS.items()}
    at = {n: m[:3, 3] for n, m in loop.things.items()}
    assert at["sugar_box"][2] == pytest.approx(0.8 + 0.1763 / 2, abs=0.01) and at["gelatin_box"][2] == pytest.approx(0.72 + 0.0731 / 2, abs=0.01)
    assert np.linalg.norm(at["sugar_box"][:2] - at["soup_can"][:2]) == pytest.approx(0.25, abs=0.02)
    assert loop.resets == 0 and json.loads(open(r["tidy_json"]).read())["things"] == r["things"]
    made = (tmp_path / loop.files["soup_can"]).read_text()
    assert "translate = (0, 0, -0.04645)" in made and "scale = (0.0474, 0.0474, 0.01)" in made  # flat, under the round can
    assert "/005_tomato_soup_can.usd@" in made and 'over "_05_tomato_soup_can"' in made and "mass = 0.349" in made


def test_the_rounds_differ_and_repeat_with_the_seed(loop, monkeypatch):
    laid, lay = [], tidy_eval.Tidy.lay
    monkeypatch.setattr(tidy_eval.Tidy, "lay", lambda self, at: (laid.append({k: tuple(m[:2, 3]) for k, m in at.items()}), lay(self, at)))
    for seed in (3, 3, 4):
        rounds(4, seed=seed)
    assert laid[:4] == laid[4:8] != laid[8:]
    order = {tuple(sorted(a, key=a.get)) for a in laid}
    assert len(order) > 1
    for a in laid:  # apart, also with the spread
        x = sorted(p[0] for p in a.values())
        assert min(np.diff(x)) >= 0.25 - 2 * tidy_eval.SPREAD - 1e-9


def test_the_others_are_in_the_planning_scene_where_they_are(loop):
    seen = []
    plan = loop.to_pose
    loop.to_pose = lambda *a: (seen.append(dict(loop.boxes)), plan(*a))[1]
    rounds(1)
    assert all(len(set(b) & {f"thing:{n}" for n in THINGS}) == 2 for b in seen)
    base = loop.arm_base()  # that of the last put: the desk
    at = base @ seen[-1]["thing:sugar_box"][0]
    assert at[:3, 3] == pytest.approx(loop.things["sugar_box"][:3, 3], abs=1e-6)
    assert seen[-1]["thing:sugar_box"][1] == pytest.approx([v + 0.06 for v in ITEMS["sugar_box"].size])  # 3 cm around it


def test_a_failed_thing_is_put_out_of_the_way_and_the_next_one_comes(loop):
    loop.slippery = True
    r = rounds(1)
    assert [(x["status"], x["stage"]) for x in r["runs"]] == [("failed", "take")] * 3 and "the sugar box is not in the hand" in r["runs"][0]["error"]
    assert loop.resets == 2 and loop.puts == [*THINGS, "sugar_box", "soup_can"]
    assert loop.things["sugar_box"][1, 3] == pytest.approx(3.15) and {t["placed"] for t in r["things"].values()} == {0}


def test_a_new_round_clears_the_first_piece_of_furniture_first(loop):
    rounds(2)
    assert loop.puts == [*THINGS] * 3


def test_a_thing_that_has_fallen_over_is_not_taken(loop):
    def topple(name):
        if name == "sugar_box":
            loop.things["soup_can"] = loop.things["soup_can"] @ pose((0, 0, 0), test_carry_eval._about_y(90))

    loop.on_put = topple
    r = rounds(1)["runs"][1]
    assert (r["stage"], r["error"]) == ("take", "the soup can has fallen over")


def test_a_thing_that_is_knocked_away_later_does_not_count(loop):
    def knock(name):
        if name == "gelatin_box":
            loop.things["sugar_box"] = pose((0.2, 0, 0)) @ loop.things["sugar_box"]

    loop.on_put = knock
    r = rounds(1)
    first = r["runs"][0]
    assert (first["status"], first["stage"], first["off_m"]) == ("failed", "later", pytest.approx(0.2, abs=0.01))
    assert "0.20 m away, tilted by 0 deg, after the gelatin box" in first["error"]
    assert r["things"]["sugar_box"]["placed"] == 0 and json.loads(open(r["tidy_json"]).read())["runs"] == r["runs"]


def test_what_was_knocked_over_does_not_lie_in_the_way_of_the_next_one(loop):
    def knock(name):
        if name == "soup_can":
            loop.things["sugar_box"] = pose((0.25, 0, 0)) @ loop.things["sugar_box"]

    loop.on_put = knock
    r = rounds(1)["runs"]
    assert [(x["status"], x["stage"]) for x in r] == [("failed", "later"), ("carried", None), ("carried", None)]
    assert loop.puts == [*THINGS, "sugar_box"] and loop.resets == 0


def test_what_the_way_back_knocks_over_is_not_the_fault_of_the_next_one(loop, monkeypatch):
    reset, take = tidy_eval._reset_start, carry_eval.Task.take

    def back(*a):
        loop.things["sugar_box"] = pose((0.2, 0, 0)) @ loop.things["sugar_box"]
        assert loop.puts == [*THINGS]  # nothing is put anywhere while the hand may be there
        return reset(*a)

    def fail(self):
        if self.thing.name == "soup_can":
            raise tidy_eval.StageError("no")
        return take(self)

    monkeypatch.setattr(tidy_eval, "_reset_start", back)
    monkeypatch.setattr(carry_eval.Task, "take", fail)
    r = rounds(1)["runs"]
    assert r[0]["stage"] == "later" and r[0]["error"].endswith("after the robot went back to its start") and r[2]["status"] == "carried"
    assert sorted(loop.puts[3:]) == ["soup_can", "sugar_box"]


def test_what_does_not_fit_is_known_before_the_simulator_starts(loop, monkeypatch):
    monkeypatch.setattr(tidy_eval.bringup_eval, "bringup", lambda *a, **k: pytest.fail("started"))
    with pytest.raises(EvalError, match="a thing cannot go there"):
        rounds(1, {"soup_can": "table"})
    monkeypatch.setitem(MESHES, "desk", block(4.4, 0, 0, 5.0, 0.6, 0.72))
    with pytest.raises(EvalError, match="desk has room for 2 things that the arm can use from dock:desk, not for 3"):
        rounds(1, dict.fromkeys(THINGS, "desk"))


def test_no_way_there_is_an_error(loop, monkeypatch):
    monkeypatch.setattr(tidy_eval, "wait_ready", lambda *a: lambda at: at[1] > 2)
    with pytest.raises(EvalError, match="no way to a place in front of desk"):
        rounds(1)


def test_a_tall_thing_needs_more_room_above(loop, monkeypatch):
    seen, find = [], tidy_eval.surfaces
    monkeypatch.setattr(tidy_eval, "surfaces", lambda *a: (seen.append((a[0], a[-1])), find(*a))[1])
    rounds(1, {"mustard_bottle": "shelf", "gelatin_box": "desk"})
    assert seen == [("table", pytest.approx(0.2913)), ("shelf", pytest.approx(0.2913)), ("desk", 0.25)]


@pytest.mark.parametrize(("result", "code"), [({}, 0), ({"next": "stuck"}, 1), (EvalError("no"), 1)])
def test_main(monkeypatch, capsys, result, code):
    rows = [{"round": 1, "thing": "soup_can", "status": "carried", "stage": None, "off_m": 0.004, "elapsed_s": 80.0},
            {"round": 1, "thing": "sugar_box", "status": "failed", "stage": "take", "off_m": 1.0, "elapsed_s": 30.0}]

    def fake(*a):
        if isinstance(result, Exception):
            raise result
        things = {"soup_can": "desk", "sugar_box": "shelf"}
        return {"runs": rows, "things": tidy_eval.shares(rows, things), "tidy_json": "tidy.json", **result}

    monkeypatch.setattr(tidy_eval, "evaluate", fake)
    monkeypatch.setattr(tidy_eval.bringup_eval, "stop_on_signals", lambda: None)
    args = ["s", "--isaac-python", "py", "--from", "table", "--thing", "soup_can=desk", "--thing", "sugar_box=shelf"]
    assert tidy_eval.main(args) == code
    if not isinstance(result, Exception):
        said = capsys.readouterr().out
        assert "placed 1/2" in said and "take 1" in said and ("stopped after 2 of 6 things: stuck" in said) == bool(result)


@pytest.mark.parametrize("bad", [["--rounds", "0"], ["--spread", "0.1"], ["--turn", "50"]])
def test_bad_arguments(bad):
    with pytest.raises(SystemExit):
        tidy_eval.main(["s", "--isaac-python", "py", "--from", "table", "--thing", "soup_can=desk", *bad])
