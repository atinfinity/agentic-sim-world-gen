"""Open-RMF building maps: the lanes, the file and the service. Offline; the real Open-RMF tools are not here."""

import json
import math

import pytest
import yaml
from PIL import Image

from agentic_sim_world_gen import cli, rmf_map, service
from agentic_sim_world_gen.nav import Grid
from agentic_sim_world_gen.plan.json_plan import from_dict
from tests.test_building import AUTO, LIFT, spec
from tests.test_plan import L_PLAN


def grid(rows):
    """'.' = the robot can stand there; the first row is the top (largest y). 0.1 m cells."""
    ok = [[c == "." for c in r] for r in reversed(rows)]
    return Grid(0.0, 0.0, 0.1, len(ok[0]), len(ok), [bytearray(len(ok[0])) for _ in ok]), ok


def way(net, a, b):
    """Length of the shortest way over the lanes, or inf."""
    d = {k: math.inf for k in range(len(net.v))}
    d[a] = 0.0
    for _ in net.v:
        for i, j in net.edges:
            w = math.dist(net.v[i], net.v[j])
            d[i], d[j] = min(d[i], d[j] + w), min(d[j], d[i] + w)
    return d[b]


def at(net, name):
    return next(k for k, n in net.names.items() if n == name)


def on_free_cells(ok, g, net):
    for a, b in net.edges:
        (x0, y0), (x1, y1) = net.v[a], net.v[b]
        for k in range(501):
            i, j = g.cell((x0 + (x1 - x0) * k / 500, y0 + (y1 - y0) * k / 500))
            assert ok[j][i], (net.v[a], net.v[b])


OPEN = ["." * 40] * 40
RING = ["." * 40] * 10 + ["." * 10 + "#" * 20 + "." * 10] * 20 + ["." * 40] * 10


def test_lanes_go_round_what_is_in_the_way():
    g, ok = grid(RING)
    net, rep = rmf_map.lanes(g, ok, [("a", (0.5, 2.0)), ("b", (3.5, 2.0)), ("c", (2.0, 3.5)), ("d", (2.0, 0.5))])
    assert rep == {"lost": [], "close": [], "same": [], "groups": [["a", *rep["groups"][0][1:]]]} and len(rep["groups"][0]) == 4
    on_free_cells(ok, g, net)
    assert net.v[at(net, "b")] == (3.5, 2.0)  # the places' own positions, not the cells' middles
    for a, b in ("ac", "cb", "bd", "da", "ab", "cd"):  # the ring is closed: no way round the other side
        assert way(net, at(net, a), at(net, b)) < 5.5


def test_shortcut_instead_of_a_detour():
    g, ok = grid(OPEN)
    # a comb: each place's nearest neighbour is on its own side, so the tree alone is a long U
    net, _ = rmf_map.lanes(g, ok, [(f"{s}{k}", (x, 0.5 + 0.5 * k)) for s, x in (("l", 1.0), ("r", 2.0)) for k in range(6)])
    on_free_cells(ok, g, net)
    assert way(net, at(net, "l5"), at(net, "r5")) < 2.1
    assert way(net, at(net, "l0"), at(net, "r0")) < 2.1


def test_places_out_of_reach_twins_and_parts():
    g, ok = grid(["." * 15 + "#" * 10 + "." * 15] * 20)
    net, rep = rmf_map.lanes(g, ok, [("a", (0.5, 1.0)), ("in_wall", (2.0, 1.0)), ("outside", (9.0, 1.0)),
                                     ("twin", (0.502, 1.0)), ("far", (3.5, 1.0)), ("b", (1.0, 1.5)), (None, (3.0, 0.5))])
    assert rep["lost"] == ["in_wall", "outside"]
    assert rep["same"] == [("twin", "a")]
    assert rep["groups"] == [["a", "b"], ["far", None]]
    assert len(net.edges) == 2 and way(net, at(net, "a"), at(net, "far")) == math.inf


def plan_scene(tmp_path, *openings):
    p = from_dict({**L_PLAN, "openings": [*openings, L_PLAN["openings"][1]]})
    return service.create_scene({"name": "t", "room": {"height": 2.6, **p}, "objects": []}, tmp_path / "My flat")["scene_dir"]


INNER = {"id": "inner-1", "kind": "door", "wall": "mid", "offset": 2.0, "width": 1.5, "height": 2.1, "style": "auto_sliding"}


def crosses(p, q, a, b):
    def side(o, u, v):
        return (u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0])
    return side(p, q, a) * side(p, q, b) < 0 and side(a, b, p) * side(a, b, q) < 0


def test_scene_with_a_door_between_rooms(tmp_path):
    d = plan_scene(tmp_path, INNER)
    assert service.nav_map(d)["ok"]
    r = service.rmf_map(d)
    assert r["ok"] and "warnings" not in r, r
    assert r["files"]["building_yaml"].endswith("/nav/my_flat.building.yaml")
    m = yaml.safe_load(open(r["files"]["building_yaml"]))
    assert m["coordinate_system"] == "cartesian_meters" and m["lifts"] == {} and list(m["levels"]) == ["L1"]
    lv = m["levels"]["L1"]
    want = {p["name"]: (p["x"], p["y"]) for p in json.loads((tmp_path / "My flat/nav/places.json").read_text())["places"]}
    got = {v[3]: v[:2] for v in lv["vertices"] if v[3]}
    assert set(got) == set(want) and len(want) >= 2
    assert all(math.dist(got[n], want[n]) < 0.002 for n in want)
    (a, b, prm), = lv["doors"]
    assert prm["name"] == [1, "inner_1"] and prm["type"] == [1, "double_sliding"]
    pa, pb = lv["vertices"][a][:2], lv["vertices"][b][:2]
    assert math.dist(pa, pb) == pytest.approx(1.5, abs=0.002)
    # rmf_building_map_tools gives a lane the door it crosses
    assert any(crosses(lv["vertices"][i][:2], lv["vertices"][j][:2], pa, pb) for i, j, _ in lv["lanes"])
    # the wall with the door is in two pieces, the one with the window in one
    ys = [(lv["vertices"][i], lv["vertices"][j]) for i, j, _ in lv["walls"]]
    assert sum(p[1] == q[1] == pa[1] and max(p[0], q[0]) < 4.1 for p, q in ys) == 2
    assert sum(p[1] == q[1] == 0.06 for p, q in ys) == 1
    with Image.open(r["files"]["png_L1"]) as im:
        assert im.width > 300
    r = service.rmf_map(d, with_doors=False)
    assert r["levels"][0]["doors"] == [] and r["levels"][0]["lanes"]


def test_needs_a_nav_map_and_tells_an_old_one(tmp_path, capsys):
    d = plan_scene(tmp_path, INNER)
    r = service.rmf_map(d)
    assert not r["ok"] and "nav_map" in r["error"]
    assert cli.main(["rmf-map", d]) == 1
    assert not service.rmf_map(tmp_path / "nothing")["ok"]
    service.nav_map(d)
    capsys.readouterr()
    assert cli.main(["rmf-map", d, "--no-doors", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["levels"][0]["doors"] == []
    p = tmp_path / "My flat/nav/nav.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), "made_from": "x"}))
    assert any("another version" in w for w in service.rmf_map(d)["warnings"])


@pytest.mark.parametrize("wall,offset,yaw", [("east", 2.5, -90), ("west", 2.5, 90), ("north", 3.0, 0), ("south", 3.0, 180)])
def test_building(tmp_path, wall, offset, yaw):
    side = {**LIFT, "id": "lift-1", "wall": wall, "offset": offset, "car": [1.6, 1.4]}
    auto = {**AUTO, "wall": "north" if wall == "south" else "south"}
    for n, ops in (("f1", (side,)), ("f2", (side, auto))):
        d = service.create_scene(spec(n, ops), tmp_path / n)["scene_dir"]
        assert service.nav_map(d)["ok"]
    (tmp_path / "building.json").write_text(json.dumps({"name": "Two Floors", "start": "F2", "floors": [
        {"name": "F1", "scene": "f1"}, {"name": "F2", "scene": "f2"}]}))
    r = service.rmf_map(tmp_path)
    assert r["ok"] and "warnings" not in r, r
    m = yaml.safe_load((tmp_path / "two_floors.building.yaml").read_text())
    assert list(m["levels"]) == ["F1", "F2"] and m["levels"]["F2"]["elevation"] > 2.6
    names = [v[3] for lv in m["levels"].values() for v in lv["vertices"] if v[3]]
    assert len(set(names)) == len(names) and {n[:3] for n in names} == {"F1_", "F2_"}
    assert [d[2]["name"][1] for d in m["levels"]["F2"]["doors"]] == ["F2_entry_1"] and not m["levels"]["F1"]["doors"]
    (lid, lf), = m["lifts"].items()
    assert [lid] == r["lifts"] == ["lift_1"] and lf["level_doors"] == {"F1": ["door"], "F2": ["door"]}
    assert (lf["width"], lf["depth"]) == (1.6, 1.4) and lf["reference_floor_name"] == "F2"
    assert (lf["lowest_floor"], lf["highest_floor"]) == ("F1", "F2")
    assert math.degrees(lf["yaw"]) == pytest.approx(yaw, abs=0.01) or abs(math.degrees(lf["yaw"])) == pytest.approx(abs(yaw))
    # the door, turned and moved into the map, is on the wall; the car is behind it
    door = lf["doors"]["door"]
    c, s = math.cos(lf["yaw"]), math.sin(lf["yaw"])
    x, y = lf["x"] + c * door["x"] - s * door["y"], lf["y"] + s * door["x"] + c * door["y"]
    out = {"east": x - 6, "west": -x, "north": y - 5, "south": -y}[wall]
    assert 0 <= out < 0.3
    for lv in m["levels"].values():  # on each floor, one lane into the car, through the door
        inside = [k for k, v in enumerate(lv["vertices"]) if math.dist(v[:2], (lf["x"], lf["y"])) < 0.01]
        lanes = [(i, j) for i, j, _ in lv["lanes"] if set(inside) & {i, j}]
        assert len(inside) == len(lanes) == 1


def test_one_floor_of_a_building_and_a_robot_too_wide_for_the_car(tmp_path):
    d = service.create_scene(spec("f1"), tmp_path / "f1")["scene_dir"]
    service.nav_map(d)
    r = service.rmf_map(d)
    assert r["ok"] and r["lifts"] == [] and any("building.json" in w for w in r["warnings"])
    service.nav_map(d, robot_radius=0.5)
    service.create_scene(spec("f2"), tmp_path / "f2")
    service.nav_map(tmp_path / "f2")
    (tmp_path / "building.json").write_text(json.dumps(
        {"name": "b", "floors": [{"name": "F1", "scene": "f1"}, {"name": "F2", "scene": "f2"}]}))
    r = service.rmf_map(tmp_path / "building.json")
    assert r["ok"] and [w for w in r["warnings"] if "no lane into elevator lift" in w and w.startswith("floor F1")]
    assert not any(w.startswith("floor F2") for w in r["warnings"])


def test_file_has_plain_numbers_and_survives_odd_names():
    lv = {"elevation": 0.0, "vertices": [[0.0, 0.00001, 0.0, 'a: "b" #c']], "lanes": [], "walls": [], "doors": []}
    m = yaml.safe_load(rmf_map.dump("x: y", {"no": lv}, {}, "no"))
    assert m["name"] == "x: y" and list(m["levels"]) == ["no"] and m["levels"]["no"]["vertices"][0][3] == 'a: "b" #c'


def door_scene():
    """Two rooms, the wall at y = 2 (the robot's radius away from it on both sides), a door at x 1.5 to 2.5."""
    return grid(["." * 40] * 17 + ["#" * 17 + "." * 6 + "#" * 17] * 6 + ["." * 40] * 17)


def test_lane_through_a_door_begins_clear_of_it():
    g, ok = door_scene()
    a, b = (1.5, 2.0), (2.5, 2.0)
    net, rep = rmf_map.lanes(g, ok, [("p", (0.3, 1.5)), ("q", (3.7, 2.6))], [("d", a, b)], 0.2)
    assert rep["close"] == [] and len(rep["groups"]) == 1
    on_free_cells(ok, g, net)
    (i, j), = [e for e in net.edges if crosses(net.v[e[0]], net.v[e[1]], a, b)]
    assert min(abs(net.v[i][1] - 2), abs(net.v[j][1] - 2)) >= 0.25 and ok[20][20]  # the caller's cells are kept
    # a place in the doorway: no such lane, and it is said
    _, rep = rmf_map.lanes(g, ok, [("p", (0.3, 1.5)), ("q", (2.0, 2.1))], [("d", a, b)], 0.2)
    assert rep["close"] == ["d"] and len(rep["groups"]) == 1


def test_two_doors_in_a_row_get_a_lane_each():
    g, ok = grid(["." * 40] * 7 + ["#" * 17 + "." * 6 + "#" * 17] * 6 + ["." * 40] * 8 + ["#" * 17 + "." * 6 + "#" * 17] * 6
                 + ["." * 40] * 13)
    doors = [("low", (1.5, 1.6), (2.5, 1.6)), ("high", (1.5, 3.0), (2.5, 3.0))]
    net, rep = rmf_map.lanes(g, ok, [("p", (2.0, 0.3)), ("q", (2.0, 3.8))], doors, 0.2)
    hit = [[n for n, a, b in doors if crosses(net.v[i], net.v[j], a, b)] for i, j in net.edges]
    assert rep["close"] == [] and sorted(h for h in hit if h) == [["high"], ["low"]]


@pytest.mark.parametrize("radius", [0.2, 0.25, 0.3])
def test_two_doors_close_together_stay_connected(radius):
    """The front of one door may be the back of the next, or too near the next."""
    for k in range(24):
        gap = 2 * radius + 0.05 + k * 0.025
        low, high = 0.8, 0.8 + gap
        ok = [[34 <= i < 46 or all(abs((j + 0.5) * 0.05 - y) > radius for y in (low, high)) for i in range(80)]
              for j in range(80)]
        g = Grid(0.0, 0.0, 0.05, 80, 80, [bytearray(80) for _ in ok])
        doors = [("low", (1.5, low), (2.5, low)), ("high", (1.5, high), (2.5, high))]
        for ends in ((0.3, 3.8), (3.8, 0.3)):
            net, rep = rmf_map.lanes(g, ok, [(f"p{y}", (2.0, y)) for y in ends], doors, radius)
            assert len(rep["groups"]) == 1, (gap, ends)
            for i, j in net.edges:  # one door a lane, or a warning
                hit = {n for n, a, b in doors if crosses(net.v[i], net.v[j], a, b)}
                assert len(hit) < 2 or hit & set(rep["close"]), (gap, ends)


def test_no_lane_through_a_keepout_area(tmp_path):
    d = service.create_scene({"name": "yard", "room": {"width": 12, "depth": 8, "height": 2.6, "outdoor": True, "openings": [],
                              "areas": [{"id": "pond", "kind": "other", "rect": [5, 0, 7, 6], "keep_clear": True}]},
                              "objects": []}, tmp_path / "yard")["scene_dir"]
    service.nav_map(d)
    p = tmp_path / "yard/nav/places.json"
    row = {"id": "", "kind": "room", "of": "", "label": "", "z": 0, "yaw_deg": 0}
    p.write_text(json.dumps({**json.loads(p.read_text()), "places": [
        {**row, "name": n, "x": x, "y": 2} for n, x in (("a", 2), ("b", 10), ("in_pond", 6))]}))
    r = service.rmf_map(d)
    assert any("in_pond" in w for w in r["warnings"])
    lv = yaml.safe_load(open(r["files"]["building_yaml"]))["levels"]["L1"]
    assert lv["lanes"]
    for i, j, _ in lv["lanes"]:
        (x0, y0), (x1, y1) = lv["vertices"][i][:2], lv["vertices"][j][:2]
        assert not any(5.05 < x0 + (x1 - x0) * k / 200 < 6.95 and y0 + (y1 - y0) * k / 200 < 5.95 for k in range(201))
