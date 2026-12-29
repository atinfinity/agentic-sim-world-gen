"""The scene as collision objects of MoveIt 2 (no network, no MoveIt). The reader here follows
PlanningScene::loadGeometryFromStream; MoveIt 2 (Jazzy) itself read such files, see docs/use-ros2-maps.md."""

import json
import math

import pytest

pytest.importorskip("pxr")
from pxr import Gf, Usd, UsdGeom

from agentic_sim_world_gen import cli, map3d, moveit_scene, service


@pytest.fixture(autouse=True)
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: []})())
    yield
    service.set_provider(None)


def composed(tmp_path, **room):
    d = tmp_path / "My room"
    service.create_scene({"name": "t", "room": {"width": 4.0, "depth": 3.0, "height": 2.5, **room}, "objects": [
        {"id": "desk", "query": "desk", "position": [1.0, 1.0], "size": [1.2, 0.6, 0.7]}]}, d)
    service.compose_scene(d)
    st = Usd.Stage.Open(str(d / "scene.usda"))
    cube(st, "/World/Objects/desk/Asset/Top", (1.0, 1.0, 0.7), (1.2, 0.6, 0.04))
    st.Save()
    return d


def cube(st, path, at, size):
    c = UsdGeom.Cube.Define(st, path)
    c.CreateSizeAttr(1.0)
    c.AddTranslateOp().Set(Gf.Vec3d(*at))
    c.AddScaleOp().Set(Gf.Vec3f(*size))


def read(path):
    lines = path.read_text().splitlines()
    name, k, out = lines[0], 1, {}
    while lines[k] != ".":
        assert lines[k].startswith("* ")
        oid = lines[k][2:]
        assert lines[k + 1:k + 5] == ["0 0 0", "0 0 0 1", "1", "mesh"]
        nv, nt = map(int, lines[k + 5].split())
        k += 6
        v = [tuple(map(float, s.split())) for s in lines[k:k + nv]]
        t = [tuple(map(int, s.split())) for s in lines[k + nv:k + nv + nt]]
        k += nv + nt
        assert lines[k:k + 2] == ["0 0 0", "0 0 0 1"] and len(lines[k + 2].split()) == 4 and lines[k + 3] == "0"
        k += 4
        assert oid not in out and all(len(p) == 3 for p in v) and all(0 <= i < nv for f in t for i in f)
        out[oid] = v, t
    assert k == len(lines) - 1
    return name, out


def bounds(points):
    return [(round(min(v), 3), round(max(v), 3)) for v in zip(*points, strict=True)]


def test_one_mesh_per_object_in_the_frame_of_the_scene(tmp_path):
    d = composed(tmp_path)
    r = service.moveit_scene(d)
    assert r["ok"] and r["frame"] == "map" and "warnings" not in r, r
    assert r["files"]["scene"] == str(d / "moveit" / "my_room.scene")
    made = json.loads((d / "moveit" / "my_room.json").read_text())
    assert made["frame"] == "map" and made["made_from"]
    name, objs = read(d / "moveit" / "my_room.scene")
    assert name == "my_room"
    assert {"desk", "Room/Floor", "Room/Wall_N", "Room/Wall_E", "Room/Wall_S", "Room/Wall_W"} == set(objs)
    pts, tris = objs["desk"]
    assert bounds(pts) == [(0.4, 1.6), (0.7, 1.3), (0.68, 0.72)] and len(pts) == 8 and len(tris) == 12
    volume = sum(sum(pts[a][i] * (pts[b][i - 2] * pts[c][i - 1] - pts[b][i - 1] * pts[c][i - 2]) for i in range(3)) for a, b, c in tris) / 6
    assert volume == pytest.approx(1.2 * 0.6 * 0.04, abs=1e-6)  # closed, faces outward


def test_in_the_frame_of_an_arm_only_what_is_near(tmp_path):
    d = composed(tmp_path)
    r = service.moveit_scene(d, at=[1.2, 2.0, 0.5, -90], within=0.8)
    assert r["ok"] and r["frame"] == "base", r
    _, objs = read(d / "moveit" / "my_room.scene")
    assert set(objs) == {"desk", "Room/Floor"}  # the walls are 1 m away or more
    # 1 m in front of the base, 0.2 m more of it on the right
    assert bounds(objs["desk"][0]) == [(0.7, 1.3), (-0.8, 0.4), (0.18, 0.22)]
    assert "nothing within" in service.moveit_scene(d, at=[1, 2, 50, 0])["error"]


def test_skip(tmp_path):
    d = composed(tmp_path)
    assert service.moveit_scene(d, skip=["desk", "Room/Floor"])["ok"]
    assert set(read(d / "moveit" / "my_room.scene")[1]) == {f"Room/Wall_{s}" for s in "NESW"}
    r = service.moveit_scene(d, skip=["dsk"])
    assert not r["ok"] and "no dsk to skip" in r["error"] and "desk" in r["error"]


def test_each_unit_of_a_row_is_an_object(tmp_path):
    d = composed(tmp_path)
    st = Usd.Stage.Open(str(d / "scene.usda"))
    for k in range(3):
        cube(st, f"/World/Objects/cups/cups_r0c{k}/Asset/Cup", (1 + 0.2 * k, 1, 0.8), (0.08, 0.08, 0.1))
    st.Save()
    assert service.moveit_scene(d, skip=["cups_r0c1"])["ok"]
    objs = read(d / "moveit" / "my_room.scene")[1]
    assert {i for i in objs if "cups" in i} == {"cups/cups_r0c0", "cups/cups_r0c2"}
    assert bounds(objs["cups/cups_r0c2"][0])[0] == (1.36, 1.44)
    assert service.moveit_scene(d, skip=["cups"])["ok"]
    assert not any("cups" in i for i in read(d / "moveit" / "my_room.scene")[1])


def test_doors_are_closed_and_what_is_lost_is_named(tmp_path):
    d = composed(tmp_path, openings=[{"id": "door", "kind": "door", "style": "auto_sliding", "wall": "south", "offset": 2.0, "width": 1.2}])
    st = Usd.Stage.Open(str(d / "scene.usda"))
    UsdGeom.Mesh.Define(st, "/World/Objects/desk/Asset/Hollow")
    UsdGeom.Xform.Define(st, "/World/Objects/ghost")
    st.Save()
    r = service.moveit_scene(d)
    pts, tris = read(d / "moveit" / "my_room.scene")[1]["Room/Doors/door"]
    low = [sum(pts[i][0] for i in t) / 3 for t in tris if max(pts[i][2] for i in t) < 1.9]
    assert min(low) < 1.7 and max(low) > 2.3  # the panels: only the header is above
    assert any("ghost" in w for w in r["warnings"]) and any("Hollow" in w for w in r["warnings"])
    assert not any("ghost" in w for w in service.moveit_scene(d, skip=["ghost"])["warnings"])


def test_an_object_without_an_asset_is_named(tmp_path):
    d = tmp_path / "bare"
    service.create_scene({"name": "t", "room": {"width": 4.0, "depth": 3.0, "height": 2.5, "openings": [
        {"id": "entrance", "kind": "door", "style": "auto_sliding", "wall": "south", "offset": 2.0, "width": 1.2}]}, "objects": [
        {"id": "desk", "query": "desk", "position": [1.0, 1.0], "size": [1.2, 0.6, 0.7]},
        {"id": "entrance", "query": "cabinet", "position": [3.0, 2.0], "size": [0.5, 0.5, 0.9]}]}, d)
    service.compose_scene(d)  # the search finds nothing, so neither is on the stage
    r = service.moveit_scene(d)
    assert r["ok"] and any(w.endswith("no position: desk, entrance") for w in r["warnings"]), r["warnings"]
    r = service.moveit_scene(d, skip=["entrance"])
    assert any(w.endswith("no position: desk") for w in r["warnings"])
    assert "Room/Doors/entrance" in {o["id"] for o in r["objects"]}  # not the door of the same name
    assert "warnings" not in service.moveit_scene(d, skip=["desk", "entrance"])
    assert any(w.endswith("no position: desk, entrance") for w in service.map_3d(d, 0.1)["warnings"])


def test_a_window_that_compose_built_is_not_missing(tmp_path):
    d = tmp_path / "bare"
    service.create_scene({"name": "t", "room": {"width": 4.0, "depth": 3.0, "height": 2.5, "openings": [
        {"id": "w1", "kind": "window", "wall": "north", "offset": 2.0, "width": 1.2, "height": 1.0, "sill": 0.9}]}, "objects": [
        {"id": "glass", "query": "window", "opening": "w1"}]}, d)
    service.compose_scene(d)  # no asset for the window: a plain frame and glass instead
    r = service.moveit_scene(d)
    assert "Room/Windows/w1" in {o["id"] for o in r["objects"]} and "warnings" not in r
    assert not any("glass" in w for w in service.map_3d(d, 0.1).get("warnings", []))
    assert "no glass to skip" in service.moveit_scene(d, skip=["glass"])["error"]  # it would stay: Room/Windows/w1 is its name


def test_openings_with_one_prim_name_are_told_apart(tmp_path):
    d = tmp_path / "bare"
    service.create_scene({"name": "t", "room": {"width": 5.0, "depth": 3.0, "height": 2.5, "openings": [
        {"id": "d-1", "kind": "door", "wall": "south", "offset": 1.0, "width": 0.9},
        {"id": "d_1", "kind": "door", "style": "auto_sliding", "wall": "north", "offset": 2.0, "width": 1.2}]}, "objects": [
        {"id": "plain", "query": "door", "opening": "d-1"}, {"id": "auto", "query": "door", "opening": "d_1"}]}, d)
    service.compose_scene(d)  # only the automatic door is built
    for r in (service.moveit_scene(d), service.map_3d(d, 0.1)):
        assert any(w.endswith("no position: plain") for w in r["warnings"]), r["warnings"]


def test_skip_of_a_hidden_object_keeps_the_door_of_the_same_name(tmp_path):
    d = tmp_path / "bare"
    service.create_scene({"name": "t", "room": {"width": 4.0, "depth": 3.0, "height": 2.5, "openings": [
        {"id": "entrance", "kind": "door", "style": "auto_sliding", "wall": "south", "offset": 2.0, "width": 1.2}]}, "objects": [
        {"id": "entrance", "query": "mat", "position": [2.0, 1.5], "size": [0.5, 0.5, 0.01]}]}, d)
    service.compose_scene(d)
    st = Usd.Stage.Open(str(d / "scene.usda"))
    UsdGeom.Imageable(st.GetPrimAtPath("/World/Objects/entrance")).MakeInvisible()  # it has an asset: a plain rug
    st.Save()
    assert "Room/Doors/entrance" in {o["id"] for o in service.moveit_scene(d)["objects"]}
    assert "no entrance to skip" in service.moveit_scene(d, skip=["entrance"]).get("error", "")  # not a file without the door


def ball(n):
    """A sphere of radius 0.3 m with about 4 n² triangles."""
    pts = [(0.3 * math.sin(math.pi * i / n) * math.cos(math.pi * j / n), 0.3 * math.sin(math.pi * i / n) * math.sin(math.pi * j / n),
            0.3 * math.cos(math.pi * i / n)) for i in range(n + 1) for j in range(2 * n)]
    faces = [(i * 2 * n + j, (i + 1) * 2 * n + j, (i + 1) * 2 * n + (j + 1) % (2 * n), i * 2 * n + (j + 1) % (2 * n)) for i in range(n) for j in range(2 * n)]
    return map3d.Part("/World/Objects/ball/Asset/Mesh", pts, faces, Gf.Matrix4d(1))


def test_a_dense_mesh_is_made_coarser_but_stays_in_place():
    part = ball(150)
    (whole,) = moveit_scene.objects([part], limit=10**6)
    assert whole.cell == 0 and whole.before == 90000 and 89000 < len(whole.triangles) < 90000  # without those of no area at the poles
    (o,) = moveit_scene.objects([part], limit=50000)
    assert 0 < o.cell <= moveit_scene.MAX_CELL and o.before == 90000 and 20000 < len(o.triangles) <= 50000
    assert all(abs(math.hypot(*p) - 0.3) < o.cell * math.sqrt(3) for p in o.points)
    area = 0.0
    for t in o.triangles:
        a, b, c = (Gf.Vec3d(*o.points[i]) for i in t)
        area += Gf.Cross(b - a, c - a).GetLength() / 2
    assert area == pytest.approx(4 * math.pi * 0.3**2, rel=0.01)  # no hole, nothing twice
    (few,) = moveit_scene.objects([part], limit=10)
    assert few.cell == moveit_scene.MAX_CELL and len(few.triangles) > 10  # over the limit rather than out of shape


def rod(x, r):
    """1 m long, upright, 32000 triangles."""
    pts = [(x + r * math.cos(math.pi * s / 8), 0.3 + r * math.sin(math.pi * s / 8), z / 1000) for z in range(1001) for s in range(16)]
    faces = [(z * 16 + s, z * 16 + (s + 1) % 16, (z + 1) * 16 + (s + 1) % 16, (z + 1) * 16 + s) for z in range(1000) for s in range(16)]
    return map3d.Part("/World/Objects/rack/Asset/Rod", pts, faces, Gf.Matrix4d(1))


@pytest.mark.parametrize("r", [0.0005, 0.002, 0.0035])
def test_thin_rods_do_not_vanish(r):
    for x in (0.05 + 0.0371 * i for i in range(10)):
        (o,) = moveit_scene.objects([rod(x, r)], limit=10)
        assert o.cell == moveit_scene.MAX_CELL and len(o.triangles) < 3000
        spans = sorted((min(o.points[i][2] for i in t), max(o.points[i][2] for i in t)) for t in o.triangles)
        top = 0.0
        for low, high in spans:  # no gap from the bottom to the top that is wider than what a point may move
            assert low - top < 0.014
            top = max(top, high)
        assert top > 1 - 0.014 and all(math.hypot(p[0] - x, p[1] - 0.3) <= r + 1e-9 for p in o.points)


def off(points, r):
    return max(abs(math.hypot(*p) - r) for p in points)


def test_units_share_a_coarse_mesh_in_their_own_places():
    unit = ball(150)
    big = unit._replace(local=[(100 * x, 100 * y, 100 * z) for x, y, z in unit.local])  # an asset in cm
    parts = [big._replace(path=f"/World/Objects/b/b_r0c{k}/Asset", m=Gf.Matrix4d().SetScale(0.01) * Gf.Matrix4d().SetTranslate((k, 0, 0)))
             for k in range(2)]
    a, b = moveit_scene.objects(parts, limit=10)
    assert a.cell == moveit_scene.MAX_CELL and len(a.points) == len(b.points)
    (metres,) = moveit_scene.objects([unit], limit=10)
    assert len(a.points) == pytest.approx(len(metres.points), rel=0.01)  # a cell of the scene, not of the asset
    assert bounds(b.points)[0] == pytest.approx((0.7, 1.3), abs=0.008)
    assert off(a.points, 0.3) < 0.014


def test_a_skewed_part_moves_no_more():
    """A cell of the asset is stretched along its diagonal here."""
    skew = Gf.Matrix4d(1, 0.99, 0.99, 0, 0.99, 1, 0.99, 0, 0.99, 0.99, 1, 0, 0, 0, 0, 1)
    size = 0.008
    x, y, z = moveit_scene._cell(moveit_scene.based(skew, None), size)
    assert math.dist((0, 0, 0), moveit_scene.moved([(x, y, z)], moveit_scene.based(skew, None))[0]) <= size * math.sqrt(3) + 1e-9
    tiny = moveit_scene._cell(moveit_scene.based(Gf.Matrix4d().SetScale(1e5), None), 1e-6)
    assert tiny == pytest.approx((1e-11,) * 3)


def test_a_mesh_that_differs_is_not_reused():
    unit = ball(150)
    k = len(unit.local) // 2 + 1
    point = [*unit.local[:k], (9.0, 0.0, 0.0), *unit.local[k + 1:]]
    parts = [unit, unit._replace(local=list(unit.local)), unit._replace(local=point),
             unit._replace(local=list(unit.local), faces=[*unit.faces[:-1], (0, k, k // 2)])]
    parts = [p._replace(path=f"/World/Objects/b/b_r0c{i}/Asset") for i, p in enumerate(parts)]
    a, b, c, d = moveit_scene.objects(parts)
    assert a[1:5] == b[1:5] and bounds(c.points)[0][1] == 9.0 and d.triangles != a.triangles


def test_what_collapses_to_a_line_or_a_point_is_kept():
    line = ([(0.001, 0.001, 0.001), (0.002, 0.001, 0.001), (0.012, 0.001, 0.001)], [(0, 1, 2)])
    dot = ([(0.001, 0.001, 0.001), (0.002, 0.001, 0.001), (0.001, 0.002, 0.001)], [(0, 1, 2)])
    assert moveit_scene.merged([(0.001, 0.001, 0.001), (0.002, 0.002, 0.001), (0.012, 0.001, 0.001)], [(0, 1, 2)], (0.008,) * 3)[1]
    assert moveit_scene.merged(*dot, (0.008,) * 3)[1]
    assert not moveit_scene.merged(*line, (0.008,) * 3)[1]  # no area


def test_near_is_measured_to_the_turned_part():
    turn = Gf.Matrix4d().SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), 45))
    # the box around its turned box reaches nearer than the points do
    pts = [(1.0, 1.0, 0.0), (2.0, 1.0, 0.0), (2.0, -1.0, 0.0)]
    part = map3d.Part("/World/Objects/p/Asset", pts, [(0, 1, 2)], turn)
    rows = moveit_scene.based(turn, None)
    box = [(x, y, 0.0) for x in (1.0, 2.0) for y in (-1.0, 1.0)]
    near, far = (moveit_scene.distance(moveit_scene.moved(p, rows)) for p in (box, pts))
    assert near < far
    assert moveit_scene.objects([part], within=far + 0.01) and not moveit_scene.objects([part], within=(near + far) / 2)


def test_skip_takes_the_object_before_a_part_of_the_room():
    ids = {"entrance", "Room/Doors/entrance", "racks/racks_r0c0", "racks/racks_r0c1", "Room/Wall_N", "cup", "cup_big"}
    for wanted, want in {"entrance": {"entrance"}, "Room/Doors": {"Room/Doors/entrance"}, "racks_r0c1": {"racks/racks_r0c1"},
                         "racks": {"racks/racks_r0c0", "racks/racks_r0c1"}, "Wall_N": {"Room/Wall_N"}, "cup": {"cup"}, "cu": set()}.items():
        assert moveit_scene.named(ids, wanted) == want


def test_the_result_says_what_was_made_coarser(tmp_path, capsys):
    d = composed(tmp_path)
    st = Usd.Stage.Open(str(d / "scene.usda"))
    p = ball(40)
    m = UsdGeom.Mesh.Define(st, "/World/Objects/desk/Asset/Ball")
    m.CreatePointsAttr(p.local)
    m.CreateFaceVertexCountsAttr([4] * len(p.faces))
    m.CreateFaceVertexIndicesAttr([i for f in p.faces for i in f])
    st.Save()
    r = service.moveit_scene(d, max_triangles=100)
    row = next(o for o in r["objects"] if o["id"] == "desk")
    assert row["triangles_before"] == 6400 + 12 and row["moved_up_to"] == 0.0139
    assert any("desk" in w for w in r["warnings"])
    assert cli.main(["moveit-scene", str(d), "--max-triangles", "100"]) == 0
    assert "of 6412, points moved by up to 14 mm" in capsys.readouterr().out


def test_errors(tmp_path):
    d = composed(tmp_path)
    for kw, why in (({"at": [1, 2, 3]}, "four numbers"), ({"at": [1, 2, 3, math.nan]}, "four numbers"), ({"within": 1}, "give at"),
                    ({"at": [1, 1, 1, 0], "within": 0}, "positive"), ({"max_triangles": 0}, "positive")):
        r = service.moveit_scene(d, **kw)
        assert not r["ok"] and why in r["error"], kw
    assert not (d / "moveit").exists()
    service.remove_object(d, "desk")
    assert "run compose_scene first" in service.moveit_scene(d)["error"]
    (d / "scene.usda").unlink()
    assert "run compose_scene first" in service.moveit_scene(d)["error"]


def test_a_building_and_a_thing_without_a_surface(tmp_path):
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "building.json").write_text("{}")
    assert "building" in service.moveit_scene(tmp_path / "b")["error"]
    d = composed(tmp_path)
    st = Usd.Stage.Open(str(d / "scene.usda"))
    m = UsdGeom.Mesh.Define(st, "/World/Objects/wire/Asset/Line")
    m.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (1, 0, 0)])
    m.CreateFaceVertexCountsAttr([3])
    m.CreateFaceVertexIndicesAttr([0, 1, 2])
    st.Save()
    r = service.moveit_scene(d)
    assert "wire" not in read(d / "moveit" / "my_room.scene")[1] and any("no surface: wire" in w for w in r["warnings"])
