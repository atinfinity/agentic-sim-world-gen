"""Tasks in words with known answers, and their score, no network."""
import json
import math
import re

import pytest
from test_preview_page import rec

from agentic_sim_world_gen import cli, service
from agentic_sim_world_gen.usd.robot import CAMERA, ROBOTS, camera_lens_pose

SIZES = {"refrigerator": (0.7, 0.7, 1.8), "dining table": (1.2, 0.8, 0.75), "sofa": (1.8, 0.9, 0.8), "trash can": (0.3, 0.3, 0.5),
         "table lamp": (0.2, 0.2, 0.6), "coffee mug": (0.1, 0.1, 0.1), "stool": (0.35, 0.35, 0.45), "red stool": (0.35, 0.35, 0.45),
         "wardrobe": (1.2, 0.6, 2.0)}
WALLS = {"s": ((0.06, 0.06), (7.66, 0.06)), "e": ((7.66, 0.06), (7.66, 5.06)), "n": ((7.66, 5.06), (0.06, 5.06)),
         "w": ((0.06, 5.06), (0.06, 0.06)), "mid": ((3.66, 0.06), (3.66, 5.06))}


def zone(i, name, x0, x1):
    return {"id": i, "name": name, "polygon": [(x0, 0.12), (x1, 0.12), (x1, 5.0), (x0, 5.0)]}


def objects():
    """A kitchen (west) and a living room (east) with a table each, one with a lamp, one with a mug on it."""
    def o(i, query, x, y, yaw=0.0):
        return {"id": i, "query": query, "position": [x, y], "yaw_deg": yaw}

    return [o("fridge", "refrigerator", 0.5, 4.6), o("sofa", "sofa", 5.6, 4.5), o("bin", "trash can", 3.35, 0.35),
            o("table_a", "dining table", 1.0, 2.6), o("table_b", "dining table", 6.6, 2.6),
            {"id": "lamp", "query": "table lamp", "layout": {"on": "table_b"}},
            {"id": "mug", "query": "coffee mug", "layout": {"on": "table_a"}}]


@pytest.fixture
def make(tmp_path):
    def build(objs, zones=None, camera=True, cls=None):
        catalog = {q: [rec(q.replace(" ", "_"), (cls or {}).get(q, q), *wdh)] for q, wdh in SIZES.items()}
        service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: catalog.get(q, [])})())
        d = tmp_path / "out" / "rooms"
        zones = zones or [zone("k", "kitchen", 0.12, 3.6), zone("l", "living room", 3.72, 7.6)]
        service.create_scene({"name": "rooms", "room": {
            "width": 7.72, "depth": 5.12, "height": 2.4, "wall_thickness": 0.12,
            "plan": {"units": "m", "height": 2.4, "walls": [{"id": i, "start": a, "end": b} for i, (a, b) in WALLS.items()], "zones": zones},
            "openings": [{"id": "front", "kind": "door", "wall": "s", "offset": 5.0, "width": 0.9},
                         {"id": "pass", "kind": "door", "style": "open", "wall": "mid", "offset": 2.5, "width": 1.2}]},
            "objects": objs}, d)
        service.nav_map(d, robot_radius=0.2)
        (d / "ros").mkdir()
        robot = {"model": "turtlebot3_burger", "pose": {"x": 5.0, "y": 0.6, "yaw_deg": 90.0}, "radius": 0.105}
        if camera:
            robot["camera"] = {k: CAMERA[k] for k in ("width", "height", "hfov_deg")} | {
                "lens": camera_lens_pose(ROBOTS["turtlebot3_burger"])}
        (d / "ros" / "robot.json").write_text(json.dumps(robot))
        return d

    yield build
    service.set_provider(None)


@pytest.fixture
def rooms(make):
    return make(objects())


def said(r):
    return {t["instruction"]: t for t in r["tasks"]}


def why(r):
    return {(x["kind"], x["name"]): x["reason"] for x in r["skipped"]}


def test_the_tasks_and_their_answers(rooms):
    r = service.make_language_tasks(rooms)
    got = said(r)
    assert {t: v.get("objects") or v["zones"] for t, v in got.items()} == {
        "Go to the kitchen.": ["k"], "Go to the refrigerator.": ["fridge"], "Go to the sofa.": ["sofa"],
        "Go to a dining table.": ["table_a", "table_b"], "Go to the dining table with a table lamp on it.": ["table_b"],
        "Find the trash can.": ["bin"]}
    assert got["Go to the dining table with a table lamp on it."]["others"] == ["table_a"]
    left = why(r)
    assert "already done" in left["place", "Go to the living room."]
    # from 0.16 m above the floor the table top hides the mug, and the lamp is above the picture until 1.9 m from it
    assert "cannot see" in left["find", "table lamp"]
    assert "cannot see" in left["find", "coffee mug"] and "cannot see" in left["which", "dining table with a coffee mug on it"]


def test_the_agents_file_has_no_answers(rooms):
    service.make_language_tasks(rooms)
    data = json.loads((rooms / "language_tasks" / "tasks.json").read_text())
    assert set(data) == {"format_version", "fingerprint", "robot", "tasks"} and all(set(t) == {"id", "instruction"} for t in data["tasks"])


def test_the_seed_and_the_count_decide(rooms):
    a = service.make_language_tasks(rooms, seed=1)
    assert service.make_language_tasks(rooms, seed=1)["tasks"] == a["tasks"]
    assert any(service.make_language_tasks(rooms, seed=n)["tasks"] != a["tasks"] for n in (2, 3))
    assert max(service.make_language_tasks(rooms, count=1)["by_kind"].values()) == 1


def test_without_a_camera(make):
    r = service.make_language_tasks(make(objects(), camera=False))
    assert {t["kind"] for t in r["tasks"]} == {"place", "object"} and why(r)["find", "trash can"] == "the robot has no camera"


def test_words_with_two_meanings_are_left_out(make):
    objs = [*objects(), {"id": "s1", "query": "stool", "position": [2.4, 0.6]}, {"id": "s2", "query": "red stool", "position": [4.2, 4.0]}]
    r = service.make_language_tasks(make(objs, [zone("k", "room", 0.12, 3.6), zone("l", "living room", 3.72, 7.6)],
                                         cls={"refrigerator": "sofa"}))
    left = why(r)
    assert "another zone" in left["place", "room"]
    assert "a stool in the scene" in left["find", "red stool"]
    assert said(r)["Find a stool."]["objects"] == ["s1", "s2"]  # a red stool is a stool
    assert "asset of fridge" in left["object", "sofa"]


def test_a_zone_called_like_an_object_is_left_out(make):
    objs = [*objects(), {"id": "s1", "query": "red stool", "position": [4.2, 4.0]}]
    d = make(objs, [zone("k", "stools", 0.12, 3.6), zone("l", "living room", 3.72, 7.6)])
    assert why(service.make_language_tasks(d))["place", "stools"] == "the object s1 has the same name"


def test_an_object_called_like_a_zone_is_left_out(make):
    d = make([*objects(), {"id": "s1", "query": "stool", "position": [4.2, 4.0]}], [zone("k", "stools", 0.12, 3.6), zone("l", "living room", 3.72, 7.6)])
    assert why(service.make_language_tasks(d))["find", "stool"] == "a zone has the same name"


def robot_with(d, **kw):
    f = d / "ros" / "robot.json"
    robot = json.loads(f.read_text())
    f.write_text(json.dumps(robot | kw))
    return service.lang_tasks._world(d)[0]


CARTER = {k: ROBOTS["nova_carter"][k] for k in ("footprint", "radius")}


def test_the_robots_edge_is_its_footprint(rooms):
    w = robot_with(rooms, **CARTER)  # 0.14 m ahead of base_link, 0.607 m behind it
    task = {"kind": "object", "objects": ["sofa"]}  # its front is at y = 4.05

    def judge(y, yaw, x=5.6):
        return w.judge(task, {"x": x, "y": y, "yaw_deg": yaw})

    assert judge(4.05 - 0.14 - 0.6, 90.0) == {"ok": False, "distance_m": 0.6, "reason": "too_far"}
    assert judge(4.05 - 0.607 - 0.2, -90.0) == {"ok": True, "distance_m": 0.2}
    assert judge(4.05 - 0.25 - 0.3, 0.0)["distance_m"] == 0.3
    assert judge(4.05 - 0.1, 90.0)["distance_m"] == 0.0 and judge(4.5, 90.0)["distance_m"] == 0.0


def test_a_place_counts_only_where_the_footprint_fits(rooms):
    w = robot_with(rooms, **CARTER)
    b, at = w.boxes["sofa"], (5.6, 3.6)
    assert w.can_arrive([at], b)
    assert not w.can_arrive([(5.6, 2.9)], b)  # 0.44 m at best
    assert w.fits(at, 90.0) and not w.fits(at, -90.0)  # its rear would be in the sofa
    tail = robot_with(rooms, footprint=[[0.1, 0.1], [-2.6, 0.1], [-2.6, -0.1], [0.1, -0.1]], radius=2.61)
    assert tail.fits((4.0, 3.5), 180.0) and tail.can_arrive([(6.6, 3.7)], b)
    assert not tail.can_arrive([(0.9, 4.2)], tail.boxes["fridge"]) and tail.gap((0.9, 4.2), 180.0, tail.boxes["fridge"]) < 0.25


def lens(xyz, *axes):
    return dict(xyz=xyz, axes=axes or [[1, 0, 0], [0, 1, 0], [0, 0, 1]])


def test_the_cameras_true_place_and_heading_decide(rooms):
    robot = json.loads((rooms / "ros" / "robot.json").read_text())
    p = (2.0, 0.35)

    def world(*a):
        return robot_with(rooms, camera=robot["camera"] | {"lens": lens(*a)})

    w = world([0, 0, 0.2])
    b = w.boxes["bin"]
    assert w.in_view(p, 0.0, b) and not w.in_view(p, 180.0, b)
    assert not world([0, 0, 1.6]).in_view(p, 0.0, b)  # looks over it
    s, c = math.sin(math.radians(45)), math.cos(math.radians(45))
    assert world([0, 0, 1.6], [c, 0, -s], [0, 1, 0], [s, 0, c]).in_view(p, 0.0, b)  # looks down at it
    back = world([-0.1, 0, 0.2], [-1, 0, 0], [0, -1, 0], [0, 0, 1])
    assert back.in_view(p, 180.0, b) and not back.in_view(p, 0.0, b) and back.can_see([p], b, 2.0)


def test_what_cannot_be_reached_is_left_out(make):
    objs = [{"id": "w1", "query": "wardrobe", "position": [3.3, 2.56], "yaw_deg": 90}, {"id": "sofa", "query": "sofa", "position": [5.6, 4.5]},
            {"id": "bin", "query": "trash can", "position": [0.4, 0.4]}]
    d = make(objs)
    r = service.make_language_tasks(d)
    world = service.lang_tasks._world(d)[0]
    if any(p[0] < 2.0 for p in world.cells()):
        pytest.fail("the wardrobe leaves a way into the kitchen")
    assert "cannot see" in why(r)["find", "trash can"]


def test_reached_or_not(rooms):
    r = service.make_language_tasks(rooms)
    w, by = service.lang_tasks._world(rooms)[0], said(r)

    def judge(text, x, y, yaw=0.0):
        return w.judge(by[text], {"x": x, "y": y, "yaw_deg": yaw})

    assert judge("Go to the kitchen.", 3.0, 3.0)["ok"] and judge("Go to the kitchen.", 4.0, 3.0)["reason"] == "wrong_place"
    # the sofa's front is at y = 4.05; the robot's edge is 0.105 m from its center
    assert judge("Go to the sofa.", 5.6, 4.05 - 0.6) == {"ok": True, "distance_m": pytest.approx(0.5, abs=0.01)}
    assert judge("Go to the sofa.", 5.6, 4.05 - 0.62)["reason"] == "too_far"
    lamp = "Go to the dining table with a table lamp on it."
    assert judge(lamp, 6.6, 1.9)["ok"] and judge(lamp, 1.0, 1.9)["reason"] == "wrong_one" and judge(lamp, 4.5, 0.6)["reason"] == "too_far"
    assert all(judge("Go to a dining table.", x, 1.9)["ok"] for x in (1.0, 6.6))


def test_found_or_not(rooms):
    r = service.make_language_tasks(rooms)
    w, task = service.lang_tasks._world(rooms)[0], said(r)["Find the trash can."]

    def judge(x, y, yaw):
        return w.judge(task, {"x": x, "y": y, "yaw_deg": yaw})

    assert judge(2.0, 0.35, 0.0)["ok"]
    assert judge(2.0, 0.35, 90.0)["reason"] == "not_in_view"
    assert judge(1.0, 0.35, 0.0)["reason"] == "too_far"
    assert judge(4.2, 0.35, 180.0)["reason"] == "not_in_view"  # the wall is between


def test_near_an_object_through_the_wall_is_not_there(rooms):
    w = service.lang_tasks._world(rooms)[0]
    b = w.boxes["bin"]
    assert w.gap((3.0, 0.35), 0.0, b) < 0.5 and w.gap((3.9, 0.35), 0.0, b) == math.inf


def write_runs(d, outcomes, mark=None, **more):
    answers = json.loads((d / "language_tasks" / "answers.json").read_text())
    f = d / "nav2_eval" / "language_runs.json"
    f.parent.mkdir(exist_ok=True)
    runs = [{"id": t["id"], "outcome": o, "pose": {"x": 2.0, "y": 0.35, "yaw_deg": 0.0}} for t in answers["tasks"]
            if (o := outcomes.get(t["instruction"]))]
    f.write_text(json.dumps({"fingerprint": mark or answers["fingerprint"], "agent": "x", "runs": runs} | more))


def test_the_score(rooms, capsys):
    service.make_language_tasks(rooms)
    write_runs(rooms, {"Go to the kitchen.": "done", "Find the trash can.": "done", "Go to the dining table with a table lamp on it.": "gave_up",
                       "Go to the sofa.": "timeout", "Go to a dining table.": "done", "Go to the refrigerator.": "not_run"})
    assert cli.main(["language-score", str(rooms)]) == 0
    r = json.loads((rooms / "nav2_eval" / "language_score.json").read_text())
    assert r["total"] == {"n": 5, "ok": 2, "failed": {"gave_up": 1, "timeout": 1, "too_far": 1}}
    assert r["by_kind"]["which"] == {"n": 1, "ok": 0, "failed": {"gave_up": 1}} and r["by_kind"]["find"]["ok"] == 1
    assert len(r["not_scored"]) == 1
    assert re.search(r"^which +0/1 +gave_up 1$", capsys.readouterr().out, re.MULTILINE)


def test_the_score_tells_not_selected_from_not_run(rooms, capsys):
    ids = {t["instruction"]: t["id"] for t in service.make_language_tasks(rooms)["tasks"]}
    kitchen, sofa = ids["Go to the kitchen."], ids["Go to the sofa."]
    write_runs(rooms, {"Go to the kitchen.": "done"}, tasks=[kitchen, sofa])
    r = service.score_language(rooms)
    assert r["not_scored"] == [sofa] and r["not_selected"] == sorted(set(ids.values()) - {kitchen, sofa})
    write_runs(rooms, {"Go to the kitchen.": "done"}, tasks=[kitchen])
    cli.main(["language-score", str(rooms)])
    out = capsys.readouterr().out
    assert "not run" not in out and f"not selected (--tasks): {', '.join(sorted(set(ids.values()) - {kitchen}))}" in out


def test_the_score_refuses_a_changed_robot(rooms):
    old = service.make_language_tasks(rooms)["tasks"]
    mark = json.loads((rooms / "language_tasks" / "tasks.json").read_text())["fingerprint"]
    write_runs(rooms, {})
    robot_with(rooms, pose={"x": 5.0, "y": 0.6, "yaw_deg": 0.0})
    with pytest.raises(ValueError, match="robot.json changed"):
        service.score_language(rooms)
    assert service.make_language_tasks(rooms)["tasks"] == old  # the same words, but not the same start
    assert json.loads((rooms / "language_tasks" / "tasks.json").read_text())["fingerprint"] != mark


def test_the_score_refuses_other_tasks_and_another_scene(rooms):
    with pytest.raises(ValueError, match="run language-tasks first"):
        service.score_language(rooms)
    service.make_language_tasks(rooms)
    write_runs(rooms, {}, mark="old")
    with pytest.raises(ValueError, match="other tasks"):
        service.score_language(rooms)
    write_runs(rooms, {})
    service.move_object(rooms, "sofa", (5.4, 4.5))
    with pytest.raises(ValueError, match="scene changed"):
        service.score_language(rooms)


def test_the_command_lists_what_it_left_out(rooms, capsys):
    assert cli.main(["language-tasks", str(rooms), "-n", "2"]) == 0
    out = capsys.readouterr().out
    assert "Go to the kitchen." in out and "left out (find): coffee mug" in out


def test_robot_json_says_where_the_camera_is(rooms):
    f = rooms / "ros" / "robot.json"
    robot = json.loads(f.read_text())
    tasks = service.make_language_tasks(rooms)["tasks"]
    del robot["camera"]["lens"]  # an older robot.json
    f.write_text(json.dumps(robot))
    assert service.make_language_tasks(rooms)["tasks"] == tasks
    f.write_text(json.dumps(robot | {"model": "mine"}))
    with pytest.raises(ValueError, match="run add_robot again"):
        service.make_language_tasks(rooms)
