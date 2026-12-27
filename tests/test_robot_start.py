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
from test_nav import make
from test_urdf_robot import USER, _write, robot, wheel
from test_usability import DOOR

from agentic_sim_world_gen import nav, service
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
    from agentic_sim_world_gen.layout.room import RoomGeometry

    service.create_scene({"name": "g", "room": {"width": 8, "depth": 6, "height": 3, "outdoor": True, "areas": [
        {"id": "a", "kind": "sidewalk", "polygon": [[1, 1], [5, 2], [4, 5], [1, 4]], "height": 0.3},
        {"id": "b", "kind": "sidewalk", "rect": [3, 0, 8, 3], "height": 0.15}]}, "objects": []}, tmp_path / "g")
    s = service.load(tmp_path / "g")
    g, _ = nav.build(s, resolution=0.1)
    geom, fast = RoomGeometry(s.spec.room), nav._ground_z(RoomGeometry(s.spec.room))
    want = [geom.ground_z(g.center(i, j)) for j in range(g.ny) for i in range(g.nx)]
    assert set(want) == {0.0, 0.15, 0.3}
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
