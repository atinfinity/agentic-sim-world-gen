"""The floor under the robot, a base_link away from the root link, keys nobody reads, Isaac Sim
left behind by a killed server."""

import importlib.util
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_layout import rec
from test_nav import make
from test_urdf_robot import USER, _write, robot, wheel
from test_usability import DOOR

from agentic_sim_world_gen import nav, service
from agentic_sim_world_gen.layout.room import RoomGeometry, point_in_polygon
from agentic_sim_world_gen.robot_place import check_place
from agentic_sim_world_gen.service.robot import _root_pose
from agentic_sim_world_gen.urdf_robot import urdf_spec

ROOT = Path(__file__).resolve().parents[1]
SHELF = {"id": "shelf", "query": "shelf", "position": [3.0, 6.5]}
LEVEL = [{"id": "back", "rect": [0, 5, 6, 8], "height": 0.3}]


@pytest.fixture(scope="module")
def rr():
    spec = importlib.util.spec_from_file_location("rr_start", ROOT / "scripts/isaac/ros_run.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("h", [0.15, 0.3, 0.45])
def test_a_low_robot_sees_what_stands_on_a_raised_floor(tmp_path, h):
    s = service.load(make(tmp_path, [SHELF], width=6.0, depth=8.0, openings=DOOR,
                          levels=[{"id": "back", "rect": [0, 5, 6, 8], "height": h}]))
    assert check_place(s, 0.105, 3.0, 6.5, model_height=0.192)["blocked_by"] == ["shelf"]
    assert check_place(s, 0.105, 1.0, 6.5, model_height=0.192)["blocked_by"] == []
    g = nav.build(s, nav.Robot(radius=0.105, height=0.192))[0]
    i, j = g.cell((3.0, 6.5))
    assert g.cells[j][i] == nav.OCCUPIED and g.owner[(i, j)] == "shelf"


def test_a_low_robot_sees_what_stands_on_a_raised_area_outdoors(tmp_path):
    room = {"outdoor": True, "areas": [{"id": "road", "kind": "road", "rect": [0, 0, 10, 4]},
                                       {"id": "walk", "kind": "sidewalk", "rect": [0, 4, 10, 8], "height": 0.25}]}
    s = service.load(make(tmp_path, [SHELF], width=10.0, depth=8.0, **room))
    assert check_place(s, 0.105, 3.0, 6.5, model_height=0.192)["blocked_by"] == ["shelf"]


def test_the_edge_of_a_raised_floor_stays_in_an_isaac_map(tmp_path):
    s = service.load(make(tmp_path, [SHELF], width=6.0, depth=8.0, openings=DOOR,
                          levels=LEVEL))
    g = nav.build(s)[0]
    # both sides of the edge are free in the collider map: the edge itself has to stay
    raw = {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": []}
    out = nav.with_occupancy(g, raw)
    i, j = g.cell((1.0, 5.0))
    assert nav.OCCUPIED in (out.cells[j][i], out.cells[j - 1][i]) and out.cells[j + 5][i] == nav.FREE
    assert nav.reach(out, s, nav.Robot(radius=0.105, height=0.192), (3.0, 1.0))["reachable"] < 0.7


@pytest.mark.parametrize("tops, open_", [((0.15, 0.15), True), ((0.15, 0.3), False)])
def test_no_edge_between_areas_of_one_height(tmp_path, tops, open_):
    service.create_scene({"name": "o", "room": {"width": 10, "depth": 8, "height": 3, "outdoor": True, "areas": [
        {"id": f"a{k}", "kind": "sidewalk", "polygon": [[5 * k, 0], [5 * k + 5, 0], [5 * k + 5, 8], [5 * k, 8]], "height": t}
        for k, t in enumerate(tops)]}, "objects": []}, tmp_path / "o")
    s = service.load(tmp_path / "o")
    g, _ = nav.build(s)
    assert (nav.reach(g, s, nav.Robot(), (2.0, 4.0))["reachable"] > 0.95) is open_


@pytest.mark.parametrize("width, res", [(0.04, 0.1), (0.08, 0.2), (0.15, 0.4)])
def test_a_strip_narrower_than_a_cell_still_blocks(tmp_path, width, res):
    service.create_scene({"name": "k", "room": {"width": 10, "depth": 8, "height": 3, "outdoor": True, "areas": [
        {"id": "kerb", "kind": "sidewalk", "rect": [4, 0, 4 + width, 8], "height": 0.3}]}, "objects": []}, tmp_path / "k")
    s = service.load(tmp_path / "k")
    g, _ = nav.build(s, resolution=res)
    assert nav.reach(g, s, nav.Robot(), (2.0, 4.0))["reachable"] < 0.6


def _split_room(tmp_path, level, sill, head):
    """6 m x 6 m on one level, split at x = 3 by the wall `mid` with an opening in its middle."""
    c = [[0.05, 0.05], [6.05, 0.05], [6.05, 6.05], [0.05, 6.05]]
    walls = [{"id": n, "start": a, "end": b, "thickness": 0.1} for n, a, b in zip("srnw", c, c[1:] + c[:1])]
    mid = {"id": "mid", "start": [3, 0.05], "end": [3, 6.05], "thickness": 0.1}
    gap = {"id": "gap", "kind": "door", "style": "open", "wall": "mid", "offset": 2.95, "width": 1.2,
           "sill": sill, "height": head - sill}
    return make(tmp_path, [], plan={"walls": [*walls, mid]}, openings=[gap], **(
        {"levels": [{"id": "all", "rect": [0, 0, 6.1, 6.1], "height": level}]} if level else {}))


@pytest.mark.parametrize("level, sill, head, blocked", [
    (0.0, 0.0, 2.0, False), (1.0, 0.0, 2.0, True), (1.0, 0.0, 2.3, False),  # the lintel, from the floor there
    (0.45, 0.45, 2.45, False), (0.45, 0.6, 2.45, True)])  # an opening that starts at the floor; one with a sill
def test_openings_are_measured_from_the_floor_there(tmp_path, level, sill, head, blocked):
    s = service.load(_split_room(tmp_path, level, sill, head))
    got = check_place(s, 0.2, 3.0, 3.0, model_height=1.2)
    assert got["blocked_by"] == (["wall:mid"] if blocked else [])
    g, _ = nav.build(s, nav.Robot(radius=0.2, height=1.2))
    assert (nav.reach(g, s, nav.Robot(radius=0.2, height=1.2), (1.0, 3.0))["reachable"] < 0.6) is blocked


def test_the_floor_height_is_ground_z(tmp_path):
    service.create_scene({"name": "g", "room": {"width": 8, "depth": 6, "height": 3, "outdoor": True, "areas": [
        {"id": "a", "kind": "sidewalk", "polygon": [[1, 1], [5, 2], [4, 5], [1, 4]], "height": 0.3},
        {"id": "b", "kind": "sidewalk", "rect": [3, 0, 8, 3], "height": 0.15}]}, "objects": []}, tmp_path / "g")
    s = service.load(tmp_path / "g")
    g, _ = nav.build(s, resolution=0.1)
    geom, fast = RoomGeometry(s.spec.room), nav._ground_z(RoomGeometry(s.spec.room))
    want = [geom.ground_z(g.center(i, j)) for j in range(g.ny) for i in range(g.nx)]
    assert set(want) == {0.0, 0.15, 0.3}
    assert [fast(g.center(i, j)) for j in range(g.ny) for i in range(g.nx)] == want


def test_the_collider_map_starts_at_the_floor_of_each_cell(tmp_path):
    s = service.load(make(tmp_path, [SHELF], width=6.0, depth=8.0, openings=DOOR,
                          levels=LEVEL))
    g = nav.build(s)[0]
    z = nav.ground(g, s.spec.room)
    at = lambda x, y: z[g.cell((x, y))[1] * g.nx + g.cell((x, y))[0]]
    assert len(z) == g.nx * g.ny and at(3.0, 2.0) == 0 and at(3.0, 6.5) == pytest.approx(0.3)
    # both sides of the edge are free in the collider map: the edge itself has to stay
    raw = {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": []}
    out = nav.with_occupancy(g, raw)
    i, j = g.cell((1.0, 5.0))
    assert nav.OCCUPIED in (out.cells[j][i], out.cells[j - 1][i]) and out.cells[j + 5][i] == nav.FREE
    assert nav.reach(out, s, nav.Robot(radius=0.105, height=0.192), (3.0, 1.0))["reachable"] < 0.7
    flat = service.load(make(tmp_path / "flat", [SHELF], width=6.0, depth=8.0, openings=DOOR))
    assert nav.ground(nav.build(flat)[0], flat.spec.room) is None


def test_nav_map_gives_isaac_the_floor(tmp_path, monkeypatch):
    d = make(tmp_path, [SHELF], width=6.0, depth=8.0, openings=DOOR, levels=LEVEL)
    (d / "scene.usda").write_text("#usda 1.0\n")
    got = []

    def colliders(usd, g, band, out, stem, timeout_s, ground):
        got.append((g, ground))
        return {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": []}, {}

    monkeypatch.setattr(service.isaac, "_collider_map", colliders)
    assert service.nav_map(d, isaac=True)["ok"]
    (g, floor), = got
    i, j = g.cell((3.0, 6.5))
    assert floor[j * g.nx + i] == LEVEL[0]["height"] and floor[g.nx * 5 + i] == 0


def test_the_floor_of_every_cell_is_ground_z(tmp_path):
    service.create_scene({"name": "g", "room": {"width": 8, "depth": 6, "height": 3, "outdoor": True, "areas": [
        {"id": "a", "kind": "sidewalk", "polygon": [[1, 1], [5, 2], [4, 5], [1, 4]], "height": 0.3},
        {"id": "b", "kind": "sidewalk", "rect": [3, 0, 8, 3], "height": 0.15}]}, "objects": []}, tmp_path / "g")
    s = service.load(tmp_path / "g")
    g, _ = nav.build(s, resolution=0.1)
    geom, fast = RoomGeometry(s.spec.room), nav._ground_z(RoomGeometry(s.spec.room))
    want = [geom.ground_z(g.center(i, j)) for j in range(g.ny) for i in range(g.nx)]
    assert set(want) == {0.0, 0.15, 0.3} and nav.ground(g, s.spec.room) == want
    assert [fast(g.center(i, j)) for j in range(g.ny) for i in range(g.nx)] == want


def test_water_stays_in_an_isaac_map(tmp_path):
    service.create_scene({"name": "w", "room": {"width": 10, "depth": 8, "height": 3, "outdoor": True, "areas": [
        {"id": "pond", "kind": "water", "rect": [4, 2, 6, 4]}]}, "objects": []}, tmp_path / "w")
    g, _ = nav.build(service.load(tmp_path / "w"))
    raw = {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": []}
    m = nav.with_occupancy(g, raw)
    i, j = m.cell((5.0, 3.0))
    assert m.cells[j][i] == nav.OCCUPIED


def test_main_stops_isaac_on_signals(monkeypatch):
    from agentic_sim_world_gen import mcp_server

    set_ = []
    monkeypatch.setattr(signal, "getsignal", lambda s: signal.SIG_DFL)
    monkeypatch.setattr(signal, "signal", lambda s, h: set_.append(s))
    monkeypatch.setattr(mcp_server.mcp, "run", lambda: None)
    mcp_server.main()
    assert set(set_) == {signal.SIGHUP, signal.SIGTERM}


def _with_root(xyz, rpy):
    l1, j1 = wheel("a", 0.1)
    l2, j2 = wheel("b", -0.1)
    root = ('<link name="top"/><joint name="up" type="fixed"><parent link="top"/><child link="base_link"/>'
            f'<origin xyz="{xyz}" rpy="{rpy}"/></joint>')
    return urdf_spec(_write(robot(j1 + j2, l1 + l2 + root)), USER)


def test_base_link_goes_to_the_pose(rr):
    s = _with_root("0.1 0.02 0.05", "0 0 1.5707963")
    assert s.ok, s.missing
    assert s.base_in_root == pytest.approx((0.1, 0.02, math.pi / 2))
    x, y, yaw = _root_pose(s.base_in_root, 2.0, 3.0, 30.0)
    a = math.radians(yaw)
    half = math.pi / 4
    pos, q = rr.link_pose((x, y, 0.01), (math.cos(a / 2), 0, 0, math.sin(a / 2)), (0.1, 0.02, 0.05),
                          (math.cos(half), 0, 0, math.sin(half)))
    assert tuple(pos) == pytest.approx((2.0, 3.0, 0.06))
    assert math.degrees(rr.yaw_of(q)) == pytest.approx(30.0)
    assert _root_pose(None, 2.0, 3.0, 30.0) == _root_pose((0.0, 0.0, 0.0), 2.0, 3.0, 30.0) == (2.0, 3.0, 30.0)


def test_link_pose_undoes_pose_in(rr):
    """Any two poses: the link's pose in the body, put on the body again, is the link's."""
    Gf = pytest.importorskip("pxr.Gf")

    def xf(axis, deg, at):
        return Gf.Matrix4d().SetTransform(Gf.Rotation(Gf.Vec3d(*axis), deg), Gf.Vec3d(*at))

    body, link = xf((1, 2, 3), 70, (1, -2, 0.5)), xf((3, -1, 1), 130, (0.4, 0.7, -0.2))
    off, off_q = rr.pose_in(link, body)
    bq = body.ExtractRotationQuat()
    pos, q = rr.link_pose(tuple(body.ExtractTranslation()), (bq.GetReal(), *bq.GetImaginary()), off, off_q)
    want = link.ExtractRotationQuat()
    want = (want.GetReal(), *want.GetImaginary())
    assert tuple(pos) == pytest.approx((0.4, 0.7, -0.2))
    assert abs(sum(a * b for a, b in zip(q, want))) == pytest.approx(1.0)  # q and -q are one rotation


def test_a_tilted_base_link_is_refused():
    s = _with_root("0 0 0", "0.3 0 0")
    assert not s.ok and any("is tilted" in m for m in s.missing), s.missing


@pytest.mark.parametrize("over,key", [({"drive": {"wheel_seperation": 0.3}}, "drive.wheel_seperation"),
                                      ({"radus": 0.2}, "radus"), ({"topics": {"lidar": "/a"}}, "topics.lidar"),
                                      ({"lidar": {**USER["lidar"], "ray": 3}}, "lidar.ray")])
def test_unknown_keys_are_refused(over, key):
    l1, j1 = wheel("a", 0.1)
    l2, j2 = wheel("b", -0.1)
    s = urdf_spec(_write(robot(j1 + j2, l1 + l2)), {**USER, **over})
    assert not s.ok and any(m.startswith(f"{key} (unknown key") for m in s.missing), s.missing


SERVER = """
import sys, threading, time
from pathlib import Path
from agentic_sim_world_gen import mcp_server
from agentic_sim_world_gen.service import isaac
isaac.isaac_python = lambda: Path(sys.argv[1])
mcp_server._stop_isaac_on_signals()
run = lambda: isaac._run_isaac(Path("x.py"), [], 60)
if sys.argv[2] == "thread":
    threading.Thread(target=run, daemon=True).start()
    while True: time.sleep(0.1)
run()
"""


@pytest.mark.parametrize("where", ["main", "thread"])
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_a_killed_server_takes_isaac_along(tmp_path, sig, where):
    py, pid = tmp_path / "py.sh", tmp_path / "pid"
    py.write_text(f"#!/bin/sh\nsleep 60 &\necho $! > {pid}.tmp; mv {pid}.tmp {pid}; wait\n")
    py.chmod(0o755)
    p = subprocess.Popen([sys.executable, "-c", SERVER, str(py), where], env={**os.environ, "AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER": "0"})
    try:
        end = time.monotonic() + 60
        while not pid.exists():
            assert p.poll() is None and time.monotonic() < end
            time.sleep(0.05)
        p.send_signal(sig)
        assert p.wait(20) == -sig
    finally:
        p.kill()
    child, end = int(pid.read_text()), time.monotonic() + 10
    while time.monotonic() < end:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail("the stand-in for Isaac Sim is still running")


def _half_raised(tmp_path, levels, wall, gap=None, thickness=0.1, objects=()):
    """The room of _split_room with the wall `mid` as given and `levels` as (x0, x1, height)."""
    t = thickness / 2
    c = [[t, t], [6 + t, t], [6 + t, 6 + t], [t, 6 + t]]
    walls = [{"id": n, "start": a, "end": b, "thickness": thickness} for n, a, b in zip("srnw", c, c[1:] + c[:1])]
    mid = {"id": "mid", "start": [3, t], "end": [3, 6 + t], "thickness": thickness, **wall}
    gaps = [{"id": "gap", "kind": "door", "style": "open", "wall": "mid", "offset": 3 - t, "width": 1.2,
             "sill": gap[0], "height": gap[1] - gap[0]}] if gap else []
    return service.load(make(tmp_path, [*objects], plan={"walls": [*walls, mid]}, openings=gaps, levels=[
        {"id": f"l{i}", "rect": [x0, 0, x1, 6 + 2 * t], "height": h} for i, (x0, x1, h) in enumerate(levels)]))


def _collider_map(g, s, robot=None):
    """The map of the colliders of the walls and the levels, each cell measured from nav.ground."""
    lo, hi = (robot or nav.Robot()).band()
    floor, h, e = nav.ground(g, s.spec.room, lo), g.res / 2 - 1e-4, 1e-4
    solids = [(w.rect(u0, u1, -w.thickness / 2, w.thickness / 2), z0, z1)
              for w in RoomGeometry(s.spec.room).walls for u0, u1, z0, z1, _ in w.pieces()]
    solids += [(v.poly, 0.0, v.height) for v in s.spec.room.levels]
    boxes = [(min(x for x, _ in q), min(y for _, y in q), max(x for x, _ in q), max(y for _, y in q), *z) for q, *z in solids]
    hit = []
    for k, z in enumerate(floor):
        x, y = g.center(k % g.nx, k // g.nx)
        if any(x - h < x1 and x + h > x0 and y - h < y1 and y + h > y0 and z + lo + e < z1 and z + hi - e > z0
               for x0, y0, x1, y1, z0, z1 in boxes):
            hit.append(k)
    return nav.with_occupancy(g, {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": hit})


def _reach(g, s, robot=None):
    return nav.reach(g, s, robot, start=(1.0, 3.0))["reachable"]


@pytest.mark.parametrize("thickness", [0.1, 0.3])
@pytest.mark.parametrize("wall, gap", [({"height": 0.4}, None), ({}, (0.4, 2.4))])
def test_a_wall_beside_a_level_blocks_from_the_low_side(tmp_path, wall, gap, thickness):
    """A half wall as high as the level behind it, and the wall under a doorway that starts at that level."""
    face = 3 + thickness / 2
    s = _half_raised(tmp_path, [(face, 6 + thickness, 0.4)], wall, gap, thickness)
    g, _ = nav.build(s)
    for x in (face - thickness + 0.03, 3.0, face - 0.03):
        i, j = g.cell((x, 3.0))
        assert g.cells[j][i] == nav.OCCUPIED, x
        assert nav.ground(g, s.spec.room)[j * g.nx + i] == 0.0  # a map made from there must hit it
    assert _reach(_collider_map(g, s), s) < 0.6
    assert check_place(s, 0.1, 2.9, 3.0, model_height=0.2)["blocked_by"]
    assert nav.reach(g, s, start=(1.0, 3.0))["reachable"] < 0.6


@pytest.mark.parametrize("wall, gap", [({"height": 0.4}, None), ({}, (0.4, 2.4))])
def test_a_level_that_reaches_into_a_wall_does_not_hide_it(tmp_path, wall, gap):
    s = _half_raised(tmp_path, [(3.0, 6.3, 0.4)], wall, gap, 0.3)
    g, _ = nav.build(s)
    i, j = g.cell((3.08, 3.0))
    assert nav.ground(g, s.spec.room)[j * g.nx + i] == 0.0  # not the level's top, in the wall
    assert _reach(_collider_map(g, s), s) < 0.6


@pytest.mark.parametrize("height", [0.15, 0.3, 0.35, 0.5, 0.7])
def test_a_doorway_between_two_levels_that_end_at_the_wall(tmp_path, height):
    """The doorway's own floor is its sill; 5 cm more than the floor is still driven over at every height."""
    levels = [(0, 2.95, height), (3.05, 6.1, height)]
    s = _half_raised(tmp_path, levels, {}, (height, height + 2.0))
    g, _ = nav.build(s)
    assert nav.reach(g, s, start=(1.0, 3.0))["reachable"] > 0.9
    i, j = g.cell((3.0, 3.0))
    assert nav.ground(g, s.spec.room)[j * g.nx + i] == height
    assert _reach(_collider_map(g, s), s) > 0.9
    for x in (2.96, 3.0, 3.04):  # the robot stands on the sill, not in it
        assert check_place(s, 0.2, x, 3.0) == {"z": round(height + 0.01, 4), "blocked_by": []}
    whole = _half_raised(tmp_path, [(0, 6.1, height)], {}, (round(height + 0.05, 2), height + 2.05))
    assert nav.reach(nav.build(whole)[0], whole, start=(1.0, 3.0))["reachable"] > 0.9
    for low in {0.0, max(0.0, height - 0.2)}:
        dip = _half_raised(tmp_path, levels, {}, (low, height + 2.0), 0.1)  # a gutter in the doorway
        g, _ = nav.build(dip)
        assert _reach(g, dip) < 0.6 and _reach(_collider_map(g, dip), dip) < 0.6


def test_an_outer_doorway_on_a_raised_floor(tmp_path):
    """Outside the room there is no floor to measure from."""
    s = service.load(make(tmp_path, [], width=6.0, depth=6.0, levels=[{"id": "a", "rect": [0, 0, 6, 6], "height": 0.3}],
                          openings=[{"id": "d", "kind": "door", "style": "open", "wall": "south", "offset": 3.0,
                                     "width": 1.0, "sill": 0.3, "height": 2.0}]))
    g, _ = nav.build(s)
    i, j = g.cell((3.0, -0.03))
    assert g.cells[j][i] == nav.FREE and nav.ground(g, s.spec.room)[j * g.nx + i] == 0.3


@pytest.mark.parametrize("sill", [0.1, 0.4, 0.9])
@pytest.mark.parametrize("levels", [[(5, 6.1, 0.3)], [(3.05, 6.1, 0.4)]])
def test_a_sill_too_high_blocks_both_maps(tmp_path, levels, sill):
    """A level somewhere in the room does not make the floor out of every sill."""
    s = _half_raised(tmp_path, levels, {}, (sill, 2.4))
    robot = nav.Robot(step=0.5)  # the edge of the level does not stop it, the sill does
    g, _ = nav.build(s, robot)
    assert _reach(g, s, robot) < 0.6 and _reach(_collider_map(g, s, robot), s, robot) < 0.6


@pytest.mark.parametrize("thickness", [0.1, 0.3])
@pytest.mark.parametrize("step, open_", [(0.15, True), (0.02, False)])
def test_a_step_within_a_doorway_is_open_for_a_robot_that_climbs_it(tmp_path, step, open_, thickness):
    s = _half_raised(tmp_path, [(0, 3.0, 0.1)], {}, (0.0, 2.2), thickness)
    robot = nav.Robot(radius=0.2, step=step)
    g, _ = nav.build(s, robot)
    for m in (g, _collider_map(g, s, robot)):
        assert (_reach(m, s, robot) > 0.9) is open_


def test_the_floor_of_a_doorway_is_the_lower_side(tmp_path):
    s = _half_raised(tmp_path, [(3.05, 6.1, 0.4)], {}, (0.4, 2.4))
    assert nav.drive_floor(RoomGeometry(s.spec.room))((3.0, 3.0)) == 0.0


def test_a_wall_blocks_from_the_high_side(tmp_path):
    """A lintel with room for the robot over the low floor only."""
    s = _half_raised(tmp_path, [(3.05, 6.1, 0.4)], {}, (0.0, 1.4))
    g, _ = nav.build(s, nav.Robot(height=1.2, step=0.5))
    i, j = g.cell((3.0, 3.0))
    assert g.cells[j][i] == nav.OCCUPIED


def test_a_doorway_is_measured_along_its_whole_width(tmp_path):
    """The level behind it covers the middle of the doorway, not its end: the sill is too high there."""
    s = _half_raised(tmp_path, [(0, 6.1, 0.4)], {}, (0.4, 2.4))
    s.spec.room.levels[0].rect = (0, 2.8, 6.1, 6.1)
    g, _ = nav.build(s)
    assert g.cells[g.cell((3.0, 2.5))[1]][g.cell((3.0, 2.5))[0]] == nav.OCCUPIED


def test_the_floor_beside_a_wall_is_looked_up_in_the_zones(tmp_path):
    """With zones, what lies in none of them is outside, also within the walls' box."""
    s = _half_raised(tmp_path, [(0, 2.95, 0.3)], {}, (0.3, 2.3))
    geom = RoomGeometry(s.spec.room)
    mid = next(w for w in geom.walls if w.id == "mid")
    geom.zones = {}
    assert nav._beside(geom, 0.05)(mid, (3.0, 3.0)) == (0.0, 0.3)
    geom.zones = {"left": [(0.1, 0.1), (2.95, 0.1), (2.95, 6.0), (0.1, 6.0)]}
    assert nav._beside(geom, 0.05)(mid, (3.0, 3.0)) == (0.3, 0.3)


def test_highest_agrees_with_every_outline():
    """The grid over the outlines leaves none out."""
    import random

    rnd = random.Random(0)
    tops = [(rnd.random(), [(x + rnd.uniform(-3, 3), y + rnd.uniform(-3, 3)) for _ in range(3)])
            for x, y in ((rnd.uniform(-20, 20), rnd.uniform(-9, 9)) for _ in range(60))]
    at = nav._highest(tops)
    for _ in range(3000):
        p = (rnd.uniform(-25, 25), rnd.uniform(-14, 14))
        assert at(p) == max((t for t, q in tops if point_in_polygon(p, q)), default=0.0)
    assert nav._highest([])((0.0, 0.0)) == 0.0


def test_the_sweep_of_a_stretch_within_a_doorway_starts_on_the_floor(tmp_path):
    """Levels that end at the wall's faces leave none under the doorway."""
    s = _half_raised(tmp_path, [(0, 2.85, 0.3), (3.15, 6.3, 0.3)], {}, (0.3, 2.3), thickness=0.3)
    floor = nav.drive_floor(RoomGeometry(s.spec.room))
    assert [floor((x, 3.0)) for x in (2.8, 2.9, 3.0, 3.1, 3.2)] == [0.3] * 5
    assert floor((3.0, 1.0)) == 0.0  # in the wall, not in the doorway


@pytest.fixture
def one_asset():
    """Every query finds one asset of the size (w, d, h) put in the list."""
    size = [1.0, 1.0, 1.0]
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size_=size, **kw:
                                        [rec("o", q, *size_)]})())
    yield size
    service.set_provider(None)


@pytest.mark.parametrize("ends", [(2.85, 3.15), (3.0, 3.0)])
def test_objects_in_a_raised_doorway_are_measured_from_its_floor(tmp_path, one_asset, ends):
    """Levels that end at the wall's faces leave none under the doorway: its floor is still at their height."""
    def scene(name, size, h, x, **at):
        one_asset[:] = size
        s = _half_raised(tmp_path / name, [(0, ends[0], h), (ends[1], 6.3, h)], {}, (h, h + 2.2), 0.3,
                         [{"id": "o", "query": "board", "position": [x, 3.0], "yaw_deg": 90, **at}])
        return s, nav.build(s)[0]

    s, g = scene("sign", (1.2, 0.1, 0.7), 0.4, 3.0, z=1.45)  # its bottom is 1.05 m above the floor
    i, j = g.cell((3.0, 3.0))
    assert g.owner.get((i, j)) == "o" and _reach(g, s) < 0.6
    assert check_place(s, 0.2, 3.0, 3.0, model_height=1.2)["blocked_by"] == ["o"]
    for h in (0.15, 0.4):  # a mat as thick as the robot can drive over, also where the difference is not exact
        s, g = scene(f"mat{h}", (1.2, 0.8, 0.05), h, 2.7)
        assert s.obj("o").z == pytest.approx(h) and _reach(g, s) > 0.9


def test_a_step_as_high_as_the_robot_climbs_is_open(tmp_path):
    s = service.load(make(tmp_path, [], width=6.0, depth=6.0, levels=[
        {"id": "a", "rect": [0, 0, 3, 6], "height": 0.3}, {"id": "b", "rect": [3, 0, 6, 6], "height": 0.32}]))
    assert 0.32 - 0.3 > nav.Robot().step  # by rounding
    assert _reach(nav.build(s)[0], s) > 0.9
