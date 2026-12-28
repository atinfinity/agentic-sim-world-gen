"""Buildings with elevators: the door's rules, building.json's checks, building.usda, the package, and the
elevator's state machine in scripts/isaac/ros_run.py. Offline."""

import importlib.util
import json
import math
import shutil
from pathlib import Path

import pytest
from pxr import Usd, UsdGeom, UsdPhysics
from pydantic import ValidationError

from agentic_sim_world_gen import building, elevator, nav, service
from agentic_sim_world_gen.layout.room import RoomGeometry
from agentic_sim_world_gen.scene.spec import ResolvedScene, SceneSpec

ROOT = Path(__file__).resolve().parent.parent
LIFT = {"id": "lift", "kind": "door", "wall": "east", "offset": 2.5, "width": 0.9, "height": 2.1, "style": "elevator"}
AUTO = {"id": "entry-1", "kind": "door", "wall": "south", "offset": 2.0, "width": 1.5, "height": 2.1,
        "style": "auto_sliding"}


def spec(name="f", openings=(LIFT,), **room):
    return SceneSpec.model_validate({"name": name, "room": {"width": 6, "depth": 5, "height": 2.6, **room,
                                                            "openings": list(openings)}, "objects": []})


def load(name, path):
    s = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def rr():
    return load("ros_run", ROOT / "scripts" / "isaac" / "ros_run.py")


@pytest.fixture(scope="module")
def gtf():
    return load("go_to_floor", ROOT / "src" / "agentic_sim_world_gen" / "data" / "ros2" / "go_to_floor.py")


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """Two floors (the upper one deeper, with an automatic door) composed, mapped and stacked; robot on F1."""
    root = tmp_path_factory.mktemp("bld")
    for n, s in (("f1", spec("f1")), ("f2", spec("f2", (LIFT, AUTO), depth=7))):
        d = service.create_scene(s, root / n)["scene_dir"]
        service.compose_scene(d)
        assert service.nav_map(d)["ok"]
    assert service.add_robot(root / "f1", pose=(1.5, 1.2, 0.0))["ok"]
    (root / "building.json").write_text(json.dumps(
        {"name": "Two Floors", "floors": [{"name": "F1", "scene": "f1"}, {"name": "F2", "scene": "f2"}]}))
    r = service.make_building(root)
    assert r["ok"], r
    return root, r


@pytest.mark.parametrize("bad", [{"kind": "window"}, {"sill": 0.1}, {"car": [0.8, 1.4]}])
def test_elevator_opening_rules(bad):
    with pytest.raises(ValidationError):
        spec(openings=({**LIFT, **bad},))


@pytest.mark.parametrize("wall,offset", [("east", 2.5), ("west", 2.5), ("north", 3.0), ("south", 3.0)])
def test_car_is_outside_behind_every_wall(wall, offset):
    g = RoomGeometry(spec(openings=({**LIFT, "wall": wall, "offset": offset},)).room)
    (w, o), = elevator.openings(g)
    f = elevator.car_frame(g, w, o)
    x0, y0, x1, y1 = g.slab
    assert not any(x0 + 1e-6 < x < x1 - 1e-6 and y0 + 1e-6 < y < y1 - 1e-6 for x, y in f["outline"])
    x, y = elevator.landing(g, w, o, 0.1)
    assert g.inside([(x, y)], 0.0)
    a = math.radians(f["yaw"])  # from the robot's place straight into the car
    d = math.dist((x, y), f["center"])
    assert (x + d * math.cos(a), y + d * math.sin(a)) == pytest.approx(f["center"])


def check(*rooms, **kw):
    b = building.Building.model_validate({"name": "b", "floors": [
        {"name": f"F{k + 1}", "scene": "x", **kw} for k in range(len(rooms))]})
    return building.check(b, [r.room for r in rooms])


def test_check_accepts_the_same_door():
    r = check(spec(), spec(depth=7))
    assert r["problems"] == [] and r["z"][0] == 0 and r["z"][1] >= 2.6 + 0.12 * 2
    assert [f["name"] for f in r["elevators"][0]["floors"]] == ["F1", "F2"]


@pytest.mark.parametrize("other,kw,says", [
    (spec(openings=({**LIFT, "offset": 2.52},)), {}, "on floor F2 the car would be 0.020 m away"),
    (spec(width=7), {}, "on floor F2 the car would be 1.000 m away"),
    (spec(openings=({**LIFT, "car": [1.6, 1.4]},)), {}, "size (1.6, 1.4)"),
    (spec(openings=({**LIFT, "id": "b"},)), {}, "only on floor F1"),
    (spec(openings=()), {}, "only on floor F1"),
    (spec(), {"height": 2.5}, "floor F1: height 2.5 m is too low"),
])
def test_check_names_what_is_wrong(other, kw, says):
    problems = check(spec(), other, **kw)["problems"]
    assert any(says in p for p in problems), problems


def test_a_floor_without_the_door_must_not_reach_the_shaft():
    """Three floors, the middle one wider and without the elevator: the car would go through it."""
    r = check(spec(), spec(openings=(), width=9), spec())
    assert any("into floor F2" in p for p in r["problems"])


@pytest.mark.parametrize("d", [{"start": "F9"}, {"floors": [{"name": "F1", "scene": "a"}]},
                               {"floors": [{"name": "1F", "scene": "a"}, {"name": "F2", "scene": "b"}]},
                               {"floors": [{"name": "F1", "scene": "a"}, {"name": "f1", "scene": "b"}]}])
def test_building_json_refused(tmp_path, d):
    (tmp_path / "building.json").write_text(json.dumps({"name": "b", "floors": [
        {"name": "F1", "scene": "a"}, {"name": "F2", "scene": "b"}], **d}))
    with pytest.raises(ValueError):
        building.load(tmp_path)
    assert service.make_building(tmp_path)["ok"] is False


def test_map_has_the_car(made):
    g, _ = nav.build(ResolvedScene.load(made[0] / "f1" / "scene.resolved.json"))
    geom = RoomGeometry(spec().room)
    (w, o), = elevator.openings(geom)
    cx, cy = elevator.car_frame(geom, w, o)["center"]

    def at(x, y):
        i, j = g.cell((x, y))
        return g.cells[j][i]

    assert {at(x, cy) for x in (5.9, 6.0, 6.1, cx, cx + 0.6)} == {nav.FREE}
    assert {at(cx, cy + 0.73), at(cx, cy - 0.73), at(cx + 0.73, cy)} == {nav.OCCUPIED}


def test_building_usd(made):
    root, r = made
    st = Usd.Stage.Open(str(root / "building.usda"))
    z = r["floors"][1]["z"]
    assert [str(p.GetPath()) for p in st.Traverse() if p.IsA(UsdPhysics.Scene)] == ["/World/PhysicsScene"]
    assert sum(p.GetTypeName() == "DomeLight" for p in st.Traverse()) == 1
    xc = UsdGeom.XformCache()
    for floor, h in (("F1", 0.0), ("F2", z)):
        d = f"/World/Floors/{floor}/Room/Doors/lift"
        assert not st.GetPrimAtPath(f"{d}/Sensor")
        for s in "LR":  # the joint holds the panel where it is
            j = UsdPhysics.Joint(st.GetPrimAtPath(f"{d}/Joint_{s}"))
            panel = xc.GetLocalToWorldTransform(st.GetPrimAtPath(f"{d}/Panel_{s}")).ExtractTranslation()
            assert tuple(j.GetLocalPos0Attr().Get()) == pytest.approx(tuple(panel), abs=1e-5)
            assert panel[2] > h
            assert [str(t) for t in j.GetBody1Rel().GetTargets()] == [f"{d}/Panel_{s}"]
    auto = st.GetPrimAtPath("/World/Floors/F2/Room/Doors/entry_1/Sensor").GetChildren()
    writers = [p.GetAttribute("inputs:primPath").Get() for p in auto if p.GetName().startswith("write")]
    assert len(writers) == 2 and all(st.GetPrimAtPath(p) for p in writers)
    boxes = [p.GetAttribute("inputs:value").Get()[2] for p in auto if p.GetName().startswith("pos")]
    assert boxes and all(z < b < z + 2.6 for b in boxes)
    car = st.GetPrimAtPath("/World/Elevators/lift/Car")
    assert UsdPhysics.RigidBodyAPI(car).GetKinematicEnabledAttr().Get() is True
    row = json.loads(st.GetPrimAtPath("/World/Elevators/lift").GetCustomDataByKey("agentic_sim_world_gen:elevator"))
    assert [f["z"] for f in row["floors"]] == [0.0, z] and row["start"] == 0
    assert all(st.GetPrimAtPath(f["door"]) and f["travel"] > 0.4 for f in row["floors"])


def test_car_clears_both_floors(made):
    """The car touches nothing of a floor at any height, and the gap to the sill is GAP."""
    st = Usd.Stage.Open(str(made[0] / "building.usda"))
    bc = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default", "render", "guide"])

    def box(p):
        return bc.ComputeWorldBound(st.GetPrimAtPath(p)).ComputeAlignedRange()

    car = box("/World/Elevators/lift/Car")
    for f in ("F1", "F2"):
        r = box(f"/World/Floors/{f}/Room")
        assert car.GetMin()[0] - r.GetMax()[0] == pytest.approx(elevator.GAP, abs=1e-4)


@pytest.mark.parametrize("wall", ["south", "north", "west", "east"])
def test_sill_continues_the_floor(tmp_path, wall):
    """No step for the wheels: a 1 mm one tipped a TurtleBot3 by 14 deg. The sill starts where the slab ends."""
    d = service.create_scene(spec(openings=({**LIFT, "wall": wall},)), tmp_path / wall)["scene_dir"]
    service.compose_scene(d)
    st = Usd.Stage.Open(str(Path(d) / "scene.usda"))
    bc = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default"])
    floor, sill = (bc.ComputeWorldBound(st.GetPrimAtPath(f"/World/Room/{p}")).ComputeAlignedRange()
                   for p in ("Floor", "Doors/lift/Sill"))
    assert floor.GetMax()[2] == pytest.approx(0, abs=1e-6) and sill.GetMax()[2] == pytest.approx(0, abs=1e-6)
    a, low = (0 if wall in ("east", "west") else 1), wall in ("south", "west")
    near, end = (floor.GetMin()[a], sill.GetMax()[a]) if low else (floor.GetMax()[a], sill.GetMin()[a])
    assert near == pytest.approx(end, abs=1e-5)
    assert sill.GetSize()[a] == pytest.approx(elevator.SILL, abs=1e-5)
    assert sill.GetSize()[1 - a] == pytest.approx(1.4, abs=1e-5)
    mesh = UsdPhysics.MeshCollisionAPI(st.GetPrimAtPath("/World/Room/Doors/lift/Sill"))
    assert mesh.GetApproximationAttr().Get() == "none"


@pytest.mark.parametrize("t", [0.05, 0.12, 0.3])
def test_sill_starts_at_the_slab_of_a_plan(t):
    """A plan's slab ends at the bounds (the walls' outer faces), whatever the wall's own thickness."""
    a, b, c = t / 2, 6 - t / 2, 5 - t / 2
    walls = [{"id": i, "start": p, "end": q, "thickness": t} for i, p, q in (
        ("s", (a, a), (b, a)), ("e", (b, a), (b, c)), ("n", (b, c), (a, c)), ("w", (a, c), (a, a)))]
    for wall, axis, edge, end in (("s", 1, 0, -0.1), ("e", 0, 6, 6.1), ("n", 1, 5, 5.1), ("w", 0, 0, -0.1)):
        geom = RoomGeometry(spec(openings=({**LIFT, "wall": wall, "offset": 1.5},), plan={"walls": walls}).room)
        (w, o), = elevator.openings(geom)
        assert sorted({round(p[axis], 6) for p in elevator.car_frame(geom, w, o)["sill"]}) == sorted((edge, end))


def test_building_robot_and_package(made):
    root, _ = made
    st = Usd.Stage.Open(str(root / "ros" / "robot.usda"))
    assert st.GetPrimAtPath("/World/Robot") and st.GetPrimAtPath("/World/Floors/F2/Room")
    pkg = root / "ros2_pkg" / "two_floors"
    info = json.loads((pkg / "building.json").read_text())
    assert info["start"] == "F1" and set(info["floors"]) == {"F1", "F2"}
    for f in ("F1", "F2"):
        assert (pkg / info["floors"][f]["map"]).exists() and (pkg / "maps" / f / "map.pgm").exists()
        assert info["floors"][f]["landings"]["lift"]["yaw_deg"] == 0.0
    assert info["elevators"][0]["car"]["yaw_deg"] == 180.0  # faces the door to drive out
    assert (pkg / "maps" / "map.pgm").read_bytes() == (root / "f1" / "nav" / "map.pgm").read_bytes()
    assert "nav2_simple_commander" in (pkg / "package.xml").read_text()
    assert "scripts/go_to_floor.py" in (pkg / "CMakeLists.txt").read_text()


def test_starts_on_another_floor(made, tmp_path):
    root, _ = made
    d = json.loads((root / "building.json").read_text()) | {"start": "F2"}
    d["floors"] = [f | {"scene": str(root / f["scene"])} for f in d["floors"]]
    (tmp_path / "building.json").write_text(json.dumps(d))
    r = service.make_building(tmp_path)
    assert r["ok"] and r["elevators"][0]["start"] == 1
    assert any("no robot: run add_robot on floor F2" in w for w in r["warnings"])


def test_writing_again_gives_the_same_file(made):
    root, _ = made
    before = (root / "building.usda").read_text()
    assert service.make_building(root)["ok"]
    assert (root / "building.usda").read_text() == before


def run(s, door=1.0, blocked=False, until=lambda s: False, limit=20.0, dt=1 / 60):
    """Step with a door that follows want_open at 1/s. Returns (seconds, door)."""
    t = 0.0
    while t < limit and not until(s):
        door = min(1.0, door + dt) if s.want_open else max(0.0, door - dt)
        s.step(dt, door, blocked)
        t += dt
    return t, door


def test_elevator_ride(rr):
    s = rr.ElevatorState([0.0, 2.86])
    assert s.call(0) == (True, "opening")
    _, door = run(s, 0.0, until=lambda s: s.phase == "open")
    assert s.phase == "open" and s.call(1)[0]
    zs = []
    while s.phase != "moving":  # the door shuts first
        door = max(0.0, door - 1 / 60)
        s.step(1 / 60, door, False)
        assert s.z == 0.0
    assert door <= s.SHUT and s.call(0)[0] is False and s.call(1)[0] is True
    while s.phase == "moving":
        s.step(1 / 60, 0.0, False)
        zs.append(s.z)
    assert zs == sorted(zs) and zs[-1] == 2.86 and s.floor == 1 and s.want_open
    a = max(abs(p - 2 * q + r) for p, q, r in zip(zs, zs[1:], zs[2:])) * 3600
    assert a <= rr.CAR_ACCEL * 1.05


def test_elevator_waits_for_the_doorway(rr):
    s = rr.ElevatorState([0.0, 3.0])
    s.call(0)
    run(s, 0.0, until=lambda s: s.phase == "open")
    s.call(1)
    t, _ = run(s, blocked=True, limit=5.0)
    assert t >= 5.0 and s.phase == "closing" and s.want_open and s.z == 0.0
    run(s, until=lambda s: s.phase == "open" and s.floor == 1)
    assert s.floor == 1


def test_elevator_called_back_before_it_leaves(rr):
    s = rr.ElevatorState([0.0, 3.0])
    s.call(1)
    s.call(0)
    run(s, 0.0, until=lambda s: s.phase == "open")
    assert s.floor == 0 and s.phase == "open"


def test_in_car_floor_and_door_name(rr):
    assert rr.in_car((6.9, 2.5, 0.01), (6.935, 2.5), 0.0, (1.4, 1.2), 0.0, 2.3)
    assert not rr.in_car((6.3, 2.5, 0.01), (6.935, 2.5), 0.0, (1.4, 1.2), 0.0, 2.3)
    assert rr.in_car((2.0, 7.5, 3.0), (2.0, 7.0), 90.0, (1.0, 1.2), 3.0, 2.3)
    assert not rr.in_car((2.0, 7.0, 0.0), (2.0, 7.0), 90.0, (1.0, 1.2), 3.0, 2.3)
    assert [rr.floor_at(z, [0.0, 2.86]) for z in (0.01, 1.5, 2.85, 2.9)] == [0, 0, 1, 1]
    assert rr.door_id("/World/Room/Doors/entry_1") == "entry_1"
    assert rr.door_id("/World/Floors/F2/Room/Doors/entry_1") == "F2_entry_1"


def test_go_to_floor_route(gtf):
    b = {"floors": {f: {"places": {"start_a": {"x": 1, "y": 2, "yaw_deg": 0}}} for f in ("F1", "F2", "F3", "F4")},
         "elevators": [{"id": "a", "floors": ["F1", "F2"]}, {"id": "b", "floors": ["F2", "F3"]}]}
    assert gtf.route(b, "F1", "F1") == []
    assert [(e["id"], x, y) for e, x, y in gtf.route(b, "F1", "F3")] == [("a", "F1", "F2"), ("b", "F2", "F3")]
    with pytest.raises(ValueError):
        gtf.route(b, "F1", "F4")
    assert gtf.target(b, "F2", "start_a", None)["x"] == 1
    assert gtf.target(b, "F2", None, [3.0, 4.0, 90.0]) == {"x": 3.0, "y": 4.0, "yaw_deg": 90.0}
    for floor, place in (("F9", "start_a"), ("F1", "nope")):
        with pytest.raises(ValueError):
            gtf.target(b, floor, place, None)


def test_a_floor_without_a_usable_robot_is_an_answer(made, tmp_path):
    """No robot.usda ended the whole process in pxr."""
    root = tmp_path / "b"
    shutil.copytree(made[0], root)
    (root / "f1" / "ros" / "robot.usda").unlink()
    (root / "building.usda").unlink()
    r = service.make_building(root)
    assert not r["ok"] and "robot.usda not found; run add_robot" in r["error"]
    for text in ("{", "[]", "{}", '{"pose": {"z": null}, "radius": 0.1, "model": "m"}',
                 '{"pose": {"z": NaN}, "radius": 0.1, "model": "m"}'):
        (root / "f1" / "ros" / "robot.json").write_text(text)
        r = service.make_building(root)
        assert not r["ok"] and "cannot use" in r["error"]
    for top in ("true", "[0.2]", "-0.2", "NaN"):  # people add it by hand
        (root / "f1" / "ros" / "robot.json").write_text(
            f'{{"pose": {{"z": 0}}, "radius": 0.1, "model": "m", "max_speed": {top}}}')
        r = service.make_building(root)
        assert not r["ok"] and "max_speed" in r["error"]
    (root / "f1" / "ros" / "robot.json").write_text(
        '{"pose": {"z": 0}, "radius": 0.6, "model": "m", "drive": {"x_joint": "x", "y_joint": "y", "yaw_joint": "w"}}')
    r = service.make_building(root)
    assert not r["ok"] and "an elevator does not carry it" in r["error"]
    assert not (root / "building.usda").exists()  # nothing written
    (root / "f1" / "ros" / "robot.json").unlink()
    r = service.make_building(root)
    assert r["ok"] and "from an earlier run" in r["warnings"][-1] and "ros2_pkg" in r["warnings"][-1]


def test_two_shafts_may_not_overlap():
    b = building.Building.model_validate({"name": "b", "floors": [{"name": "F1", "scene": "a"}, {"name": "F2", "scene": "b"}]})
    for at, bad in ((1.2, 1), (0.6, 0)):
        rooms = [spec(openings=(LIFT, {**LIFT, "id": "lift2", "offset": at})).room] * 2
        got = building.elevators(b, rooms)[1]
        assert len(got) == bad and all("into that of elevator lift;" in g for g in got)
    b = building.Building.model_validate({"name": "b", "floors": [{"name": f"F{k}", "scene": f"s{k}"} for k in range(4)]})
    low, high = (spec(openings=({**LIFT, "id": i},)).room for i in ("lift", "lift2"))
    assert building.elevators(b, [low, low, high, high])[1] == []  # one above the other: they never meet
    with pytest.raises(ValidationError):
        building.Floor(name="F1", scene="a", height=math.inf)


def test_go_to_floor_finds_its_data_in_a_symlink_install(made):
    """colcon build --symlink-install: the program is a link into the source, so it must be executable there."""
    script = Path(made[1]["files"]["package"]) / "scripts" / "go_to_floor.py"
    assert script.stat().st_mode & 0o111 and "resolve()." not in script.read_text()


def test_only_the_glass_doors_are_marked_for_the_lidar(made, rr):
    """agentic_sim_world_gen:scan of ros_run.py --optics: the panels of an automatic door, not the steel of a lift."""
    root, _ = made
    got = rr.optical(Usd.Stage.Open(str(root / "f2" / "scene.usda")))
    assert sorted(got) == [f"/World/Room/Doors/entry_1/Panel_{s}/Collider" for s in "LR"] and set(got.values()) == {"glass"}
