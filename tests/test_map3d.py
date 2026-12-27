"""3D map of a composed scene: PCD and OctoMap (no network, no Isaac Sim). The .bt files are decoded here by the format
(the bit pairs were checked against the octomap library)."""

import gc
import json
import math
import struct
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("pxr")
from pxr import Gf, Sdf, Usd, UsdGeom

from agentic_sim_world_gen import map3d, nav, service
from tests.test_layout import rec

CATALOG = {}


@pytest.fixture(autouse=True)
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    yield
    service.set_provider(None)
    CATALOG.clear()


def read_pcd(path):
    raw = path.read_bytes()
    head, body = raw.split(b"DATA binary\n", 1)
    h = dict(line.split(" ", 1) for line in head.decode().splitlines() if not line.startswith("#"))
    assert (h["FIELDS"], h["SIZE"], h["TYPE"], h["HEIGHT"]) == ("x y z", "4 4 4", "F F F", "1")
    n = int(h["POINTS"])
    assert int(h["WIDTH"]) == n and len(body) == 12 * n
    return list(struct.iter_unpack("<3f", body))


class Tree:
    """An octomap .bt file: at(x, y, z) is "occupied", "free" or "unknown"."""

    def __init__(self, raw):
        head, self.body = raw.split(b"data\n", 1)
        lines = head.decode().splitlines()
        assert lines[0] == "# Octomap OcTree binary file" and "id OcTree" in lines
        self.res = float(next(x for x in lines if x.startswith("res"))[4:])
        self.pos, self.nodes = 0, 1
        self.root = self._node()
        assert self.pos == len(self.body)
        assert self.nodes == int(next(x for x in lines if x.startswith("size"))[5:])

    def _node(self):
        bits = int.from_bytes(self.body[self.pos:self.pos + 2], "little")
        self.pos += 2
        kids = [("unknown", "free", "occupied", "inner")[bits >> 2 * c & 3] for c in range(8)]
        self.nodes += sum(k != "unknown" for k in kids)
        return [self._node() if k == "inner" else k for k in kids]

    def at(self, x, y, z):
        key = [math.floor(v / self.res) + 32768 for v in (x, y, z)]
        n = self.root
        for b in range(15, -1, -1):
            n = n[sum((k >> b & 1) << a for a, k in enumerate(key))]
            if isinstance(n, str):
                return n


def room(tmp_path, objects=(), **kw):
    service.create_scene({"name": "t", "room": {"width": 4.0, "depth": 4.0, "height": 2.5, **kw}, "objects": list(objects)},
                         tmp_path / "t")
    return tmp_path / "t"


def composed(tmp_path, objects=(), **kw):
    d = room(tmp_path, objects, **kw)
    service.compose_scene(d)
    return d


def run(d, **kw):
    r = service.map_3d(d, **kw)
    assert r["ok"], r
    return r, read_pcd(d / "nav" / "map3d.pcd"), Tree((d / "nav" / "map3d.bt").read_bytes())


def stage(tmp_path, draw):
    """A room of 4 x 4 m without walls in the way, with what draw(stage) puts on a floor."""
    d = room(tmp_path)
    st = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(st, "Z")
    UsdGeom.SetStageMetersPerUnit(st, 1.0)
    cube(st, "/World/Room/Floor", (2, 2, -0.05), (4.4, 4.4, 0.1))
    draw(st)
    geo = map3d.read(st)
    m, _ = map3d.build(service.load(d), geo)
    return geo, m.points, Tree(map3d.bt(m))


def cube(st, path, at, size, turn=0.0):
    c = UsdGeom.Cube.Define(st, path)
    c.CreateSizeAttr(1.0)
    c.AddTranslateOp().Set(Gf.Vec3d(*at))
    c.AddRotateXYZOp().Set(Gf.Vec3f(turn, turn, turn))
    c.AddScaleOp().Set(Gf.Vec3f(*size))
    return c


def quad(st, path, z=1.0, left=False):
    m = UsdGeom.Mesh.Define(st, path)
    m.CreatePointsAttr([(1, 1, z), (3, 1, z), (3, 3, z), (1, 3, z)])
    m.CreateFaceVertexCountsAttr([4])
    m.CreateFaceVertexIndicesAttr([3, 2, 1, 0] if left else [0, 1, 2, 3])
    if left:
        m.CreateOrientationAttr("leftHanded")
    return m


def test_two_levels_stairs_walls_and_door(tmp_path):
    d = composed(tmp_path, width=6.0, depth=8.0, height=3.0, openings=[{"id": "door", "kind": "door", "wall": "south", "offset": 3.0, "width": 0.9}],
                 levels=[{"id": "back", "rect": [0, 5, 6, 8], "height": 0.45}],
                 stairs=[{"id": "up", "level": "back", "edge": "south", "offset": 4.8, "width": 1.2}])
    r, pts, t = run(d)
    assert r["points"] == len(pts) == r["voxels"]["occupied"]
    # the floor of each level is at its own height, exactly; the voxel under it is occupied, the one over it free
    for x, y, z in ((2.0, 2.0, 0.0), (2.0, 6.5, 0.45)):
        assert {round(p[2], 5) for p in pts if abs(p[0] - x) < 0.5 and abs(p[1] - y) < 0.5} == {z}
        assert t.at(x, y, z - 0.02) == "occupied" and t.at(x, y, z + 0.02) == "free" and t.at(x, y, 2.9) == "free"
    assert t.at(2, 6.5, 0.2) == t.at(2, 2, -0.2) == t.at(9, 2, 1) == "unknown"  # in the level, under the floor, outside
    treads = {round(p[2], 3) for p in pts if 4.3 < p[0] < 5.3 and 4.3 < p[1] < 4.99 and p[2] > 0.01}
    assert {0.15, 0.3} <= treads
    for axis, wall in ((0, 0.0), (0, 6.0), (1, 0.0), (1, 8.0)):  # the inner faces
        near = [p for p in pts if abs(p[axis] - wall) < 0.021 and 1.0 < p[2] < 2.0 and 0.1 < p[1 - axis] < 5.9]
        assert len(near) > 500 and all(p[axis] == pytest.approx(wall, abs=1e-5) for p in near)
    assert t.at(3, -0.06, 1.0) == "free" and t.at(3, -0.02, 2.02) == "occupied" and t.at(1, -0.02, 1.0) == "occupied"


def test_same_frame_as_the_2d_map(tmp_path):
    d = composed(tmp_path, columns=[{"id": "c", "at": [1.2, 2.2], "size": [0.4, 0.3]}])
    _, _, t = run(d)
    g, _ = nav.build(service.load(d))
    n = {nav.FREE: 0, nav.OCCUPIED: 0}
    for j in range(1, g.ny - 1):
        for i in range(1, g.nx - 1):
            around = {g.cells[j + b][i + a] for a in (-1, 0, 1) for b in (-1, 0, 1)}
            if around == {nav.FREE}:
                n[nav.FREE] += 1
                assert t.at(*g.center(i, j), 0.52) == "free"
            elif around == {nav.OCCUPIED}:
                n[nav.OCCUPIED] += 1
                assert t.at(*g.center(i, j), 0.52) != "free"
    assert min(n.values()) > 10


def test_outdoor_curb_and_building(tmp_path):
    d = composed(tmp_path, width=10.0, depth=8.0, outdoor=True, areas=[
        {"id": "road", "kind": "road", "rect": [0, 0, 10, 3]}, {"id": "walk", "kind": "sidewalk", "rect": [0, 3, 10, 5]}],
        buildings=[{"id": "b", "rect": [2, 6, 8, 8], "height": 4.0}])
    top = service.load(d).spec.room.areas[1].top
    _, pts, t = run(d)
    assert top > 0.05 and any(p[2] == pytest.approx(top, abs=1e-5) for p in pts if abs(p[0] - 5) < 0.1 and abs(p[1] - 4) < 0.1)
    assert t.at(5, 1, 0.1) == t.at(5, 4, top + 0.03) == "free" and t.at(5, 4, top / 2) == "unknown"
    assert t.at(5, 5.98, 1) == "free" and t.at(5, 6.02, 1) == t.at(5, 7, 3.98) == "occupied" and t.at(5, 7, 2) == "unknown"
    assert t.at(5, 7, 4.02) == "free"  # the map goes over the building


def test_what_is_drawn_counts_not_the_colliders(tmp_path):
    def draw(st):
        cube(st, "/World/Objects/a/Seen", (1, 1, 0.5), (0.3, 0.3, 1.0))
        cube(st, "/World/Objects/b/Collider", (2, 1, 0.5), (0.3, 0.3, 1.0)).CreatePurposeAttr("guide")
        cube(st, "/World/Objects/c/Hidden", (3, 1, 0.5), (0.3, 0.3, 1.0)).MakeInvisible()
        cube(st, "/World/Objects/d/Proxy", (1, 3, 0.5), (0.3, 0.3, 1.0)).CreatePurposeAttr("proxy")
        cube(st, "/World/Objects/e/Glass", (3, 3, 0.5), (0.3, 0.01, 1.0)).GetPrim().CreateAttribute("agentic_sim_world_gen:scan", Sdf.ValueTypeNames.String).Set("glass")
        cube(st, "/World/Objects/f/Render", (2, 3, 0.5), (0.3, 0.3, 1.0)).CreatePurposeAttr("render")
        UsdGeom.BasisCurves.Define(st, "/World/Objects/g/Wire")

    geo, _, t = stage(tmp_path, draw)
    assert t.at(1.13, 1, 0.52) == "occupied" and t.at(1, 1, 0.52) == "unknown"
    assert t.at(2.13, 1, 0.52) == t.at(3.13, 1, 0.52) == t.at(1.13, 3, 0.52) == "free"
    assert "occupied" in (t.at(3, 2.98, 0.52), t.at(3, 3.02, 0.52)) and t.at(2.13, 3, 0.52) == "occupied"
    assert geo.missing == [] and geo.skipped == {"BasisCurves": 1}


@pytest.mark.parametrize("kind", ["Cube", "Sphere", "Cylinder", "Cone", "Capsule"])
def test_solids_are_tight(tmp_path, kind):
    """A turned solid has no hole the flood fill leaks through, and nothing off its surface is occupied."""
    size = 2.0  # the length of each of them by USD's defaults

    def draw(st):
        g = getattr(UsdGeom, kind).Define(st, "/World/Objects/a/G")
        if kind == "Cylinder":
            g.CreateAxisAttr("X")
        g.AddTranslateOp().Set(Gf.Vec3d(2, 2, 1.2))
        g.AddRotateXYZOp().Set(Gf.Vec3f(20, 35, 50))
        g.AddScaleOp().Set(Gf.Vec3f(0.7 / size))

    _, pts, t = stage(tmp_path, draw)
    assert t.at(2, 2, 1.2) == "unknown"
    far = [math.dist(p, (2, 2, 1.2)) for p in pts if p[2] > 0.02]
    if kind == "Sphere":
        assert min(far) > 0.339 and max(far) < 0.351
    assert far and t.at(2, 2, 0.1) == t.at(2, 2, 1.9) == "free"


@pytest.mark.parametrize("kind", ["Cylinder", "Cone", "Capsule"])
def test_axis_of_a_round_solid(tmp_path, kind):
    for n, axis in enumerate("XYZ"):
        def draw(st, axis=axis):
            g = getattr(UsdGeom, kind).Define(st, "/World/Objects/a/G")
            g.CreateAxisAttr(axis)
            g.CreateRadiusAttr(0.1)
            g.CreateHeightAttr(1.0)
            g.AddTranslateOp().Set(Gf.Vec3d(2, 2, 1.2))

        geo, _, _ = stage(tmp_path / axis, draw)
        ps = next(p for p in geo.parts if p.path.endswith("/G")).points()
        size = [max(p[a] for p in ps) - min(p[a] for p in ps) for a in range(3)]
        assert size[n] == pytest.approx(1.2 if kind == "Capsule" else 1.0) and sorted(size)[1] == pytest.approx(0.2, abs=1e-6)
        if kind == "Cone":
            top = [p for p in ps if p[n] == pytest.approx(max(q[n] for q in ps))]
            assert all(p[(n + 1) % 3] == pytest.approx((2, 2, 1.2)[(n + 1) % 3]) for p in top)  # the tip is at the + end


def test_surface_on_a_voxel_border_is_in_the_solid(tmp_path):
    """Outward faces decide the side; a left-handed mesh and a mirrored one too."""
    for name, draw in {"up": lambda st: quad(st, "/World/Objects/q/M"), "left": lambda st: quad(st, "/World/Objects/q/M", left=True)}.items():
        _, _, t = stage(tmp_path / name, draw)
        assert (t.at(2, 2, 0.98), t.at(2, 2, 1.02)) == ("occupied", "free"), name

    def mirrored(st):
        quad(st, "/World/Objects/q/M").AddScaleOp().Set(Gf.Vec3f(1, 1, -1))
        st.GetPrimAtPath("/World/Objects/q/M").GetAttribute("points").Set([(1, 1, -1), (3, 1, -1), (3, 3, -1), (1, 3, -1)])

    _, _, t = stage(tmp_path / "mirror", mirrored)  # seen from above it still looks up: its normal is -Z before the mirror
    assert (t.at(2, 2, 0.98), t.at(2, 2, 1.02)) == ("free", "occupied")


def test_thin_bars_and_fine_meshes_are_kept(tmp_path):
    def draw(st):
        cube(st, "/World/Objects/a/Leg", (1.01, 1.01, 0.5), (0.01, 0.01, 1.0))
        m = UsdGeom.Mesh.Define(st, "/World/Objects/b/Fine")  # all of it inside one voxel
        m.CreatePointsAttr([(2.01, 2.01, 1.01), (2.02, 2.01, 1.01), (2.02, 2.02, 1.02)])
        m.CreateFaceVertexCountsAttr([3])
        m.CreateFaceVertexIndicesAttr([0, 1, 2])

    _, _, t = stage(tmp_path, draw)
    assert all(t.at(1.01, 1.01, z / 100 + 0.02) == "occupied" for z in range(0, 95, 5))
    assert t.at(2.015, 2.015, 1.015) == "occupied"


def test_instances(tmp_path):
    def draw(st):
        cube(st, "/Proto/Box", (0, 0, 0.5), (0.3, 0.3, 1.0))
        for n, x in enumerate((1.0, 3.0)):
            p = UsdGeom.Xform.Define(st, f"/World/Objects/i{n}/Asset")
            p.AddTranslateOp().Set(Gf.Vec3d(x, 1, 0))
            p.GetPrim().GetReferences().AddInternalReference("/Proto")
            p.GetPrim().SetInstanceable(True)
        pi = UsdGeom.PointInstancer.Define(st, "/World/Objects/many")
        pi.AddTranslateOp().Set(Gf.Vec3d(0, 1, 0))
        cube(st, "/World/Objects/many/Box", (0, 0, 0.5), (0.3, 0.3, 1.0))
        pi.CreatePrototypesRel().SetTargets(["/World/Objects/many/Box"])
        pi.CreatePositionsAttr([(2, 2, 0), (1, 2, 0), (3, 2, 0)])
        pi.CreateProtoIndicesAttr([0, 0, 0])
        pi.CreateIdsAttr([5, 6, 7])
        pi.InvisId(5, Usd.TimeCode.Default())
        st.GetPrimAtPath("/Proto").SetSpecifier(Sdf.SpecifierClass)

    _, _, t = stage(tmp_path, draw)
    for x, y in ((1, 1), (3, 1), (1, 3), (3, 3)):
        assert t.at(x + 0.13, y, 0.52) == "occupied" and t.at(x + 0.17, y, 0.52) == "free", (x, y)
    assert t.at(2.13, 3, 0.52) == "free" and t.at(0.13, 1, 0.52) == "free"  # the hidden one, and the prototype by itself


def test_automatic_door_is_open_unless_asked(tmp_path):
    d = composed(tmp_path, openings=[{"id": "door", "kind": "door", "style": "auto_sliding", "wall": "south", "offset": 2.0, "width": 1.2}])
    st = Usd.Stage.Open(str(d / "scene.usda"))
    names = [p.GetName() for p in st.Traverse()]
    assert "Panel_L" in names and "Panel_R" in names  # on the outside of the wall, from y = -0.13
    r, _, t = run(d)
    assert r["doors"] == "open" and r["open_doors"] == ["door"]
    assert all(t.at(x / 100, -0.14, 1.02) == "free" for x in range(142, 258, 5))
    r, _, t = run(d, closed_doors=True)
    assert r["doors"] == "closed" and "open_doors" not in r
    assert all(t.at(x / 100, -0.14, 1.02) == "occupied" for x in range(142, 258, 5))


def test_an_asset_and_one_that_does_not_load(tmp_path):
    f = tmp_path / "box.usda"
    st = Usd.Stage.CreateNew(str(f))
    UsdGeom.SetStageUpAxis(st, "Z")
    UsdGeom.SetStageMetersPerUnit(st, 1.0)
    st.SetDefaultPrim(UsdGeom.Xform.Define(st, "/Box").GetPrim())
    cube(st, "/Box/Geom", (0, 0, 0.4), (0.6, 0.4, 0.8))
    st.Save()
    CATALOG["box"] = [replace(rec("box", "box", 0.6, 0.4, 0.8), uri=str(f))]
    CATALOG["gone"] = [replace(rec("gone", "box", 0.6, 0.4, 0.8), uri=str(tmp_path / "gone.usda"))]
    d = composed(tmp_path, [{"id": "a", "query": "box", "position": (1.5, 2.0)}, {"id": "b", "query": "gone", "position": (3.0, 2.0)}])
    r, pts, _ = run(d)
    assert r["missing"] == ["b"] and "did not load: b" in r["warnings"][0]
    on = [p for p in pts if 1.0 < p[0] < 2.0 and 1.5 < p[1] < 2.5 and p[2] > 0.01]
    box = [f(p[a] for p in on) for f in (min, max) for a in range(3)]
    assert box[:2] == pytest.approx([1.2, 1.8], abs=1e-5) and box[3:] == pytest.approx([1.8, 2.2, 0.8], abs=1e-5)


def test_octree_bytes_and_pruning():
    """Voxel (0, 0, 0) occupied and (-1, 0, 0) free: the two are on either side of the root's middle."""
    box = map3d.Box(0.1, -1, 0, 0, 2, 1, 1)
    m = map3d.Map3D(box, {(0, 0): 0b10}, {(0, 0): 0b01}, [])
    raw = map3d.bt(m)
    assert raw.startswith(b"# Octomap OcTree binary file\n") and b"\nid OcTree\nsize 33\nres 0.1\ndata\n" in raw
    body = raw.split(b"data\n")[1]
    # the root's children 6 (-x, +y, +z) and 7; 14 nodes down the +x corner to the voxel, its first child
    side = 14 * b"\x0c\x00" + b"\x04\x00"  # -x: child 1 each time, a free leaf at the end
    assert body == b"\x00\xf0" + side + 14 * b"\x03\x00" + b"\x02\x00"
    full = {(j, k): 0b1111 for j in range(4) for k in range(4)}
    assert map3d.octree(map3d.Map3D(map3d.Box(0.1, 0, 0, 0, 4, 4, 4), {}, full, []))[1] == 1 + 14  # one leaf of 4^3
    half = {**full, (3, 3): 0b0111}
    t = Tree(map3d.bt(map3d.Map3D(map3d.Box(0.1, 0, 0, 0, 4, 4, 4), {(3, 3): 0b1000}, half, [])))
    assert t.at(0.35, 0.35, 0.35) == "occupied" and t.at(0.25, 0.35, 0.35) == "free" and t.at(0.45, 0.35, 0.35) == "unknown"


def test_flood_goes_around_corners():
    wall = 0b1110111
    rows = {(0, 0): 0b1110111, (1, 0): 0b1000001, (2, 0): 0b1111111}
    assert map3d.flood({(0, 0): 1}, rows) == {(0, 0): wall, (1, 0): 0b1000001, (2, 0): 0b1111111}
    rows[(2, 0)] = wall
    assert map3d.flood({(0, 0): 1}, rows) == {(0, 0): 0b111, (1, 0): 1, (2, 0): 0b111}


def test_inside_of_a_solid_the_2d_map_does_not_know(tmp_path):
    """Its floor counts as free in 2D (a door leaf in a doorway), but the space in it is no free space."""
    _, _, t = stage(tmp_path, lambda st: cube(st, "/World/Objects/a/G", (2, 2, 0.5), (0.5, 0.5, 1.2)))
    assert t.at(2, 2, 0.07) == t.at(2, 2, 0.5) == "unknown" and t.at(1.6, 2, 0.5) == "free"


def test_errors_stale_and_status(tmp_path):
    d = room(tmp_path)
    assert "run compose_scene first" in service.map_3d(d)["error"]
    service.compose_scene(d)
    assert "positive" in service.map_3d(d, resolution=0)["error"]
    run(d, resolution=0.1)
    js = json.loads((d / "nav" / "map3d.json").read_text())
    assert js["format_version"] == 1 and js["resolution"] == 0.1 and js["files"] == {"pcd": "map3d.pcd", "bt": "map3d.bt"}
    v = service.status(d)["nav"]["map_3d"]
    assert v["resolution"] == 0.1 and "stale" not in v
    service.set_room(d, width=5.0)
    assert "stale" in service.status(d)["nav"]["map_3d"]
    assert "earlier version" in service.map_3d(d)["error"]  # not a mix of the old USD and the new floors


def test_nav_map_tool_option(tmp_path):
    from agentic_sim_world_gen.mcp_server import nav_map

    d = composed(tmp_path)
    assert "map_3d" not in json.loads(nav_map(str(d))[0])
    assert not (d / "nav" / "map3d.bt").exists()
    r = json.loads(nav_map(str(d), resolution=0.1, map_3d=True)[0])
    assert r["map_3d"]["resolution"] == 0.1 and (d / "nav" / "map3d.bt").exists()


COLUMN = {"id": "c", "size": [0.4, 0.4]}


@pytest.mark.parametrize("remote", [False, True])
def test_layers_are_closed_and_read_from_the_disk(tmp_path, monkeypatch, remote):
    """An open layer makes the next compose_scene fail, or a later map come from the old file."""
    if remote:  # the map is made from a copy of scene.usda then
        monkeypatch.setattr("agentic_sim_world_gen.assets.remote_layers.remote_deps", lambda path: ["https://example.com/a.usd"])
    d = composed(tmp_path, columns=[{**COLUMN, "at": [1.0, 1.0]}])
    gc.collect()
    gc.disable()
    try:
        _, _, t = run(d)
        assert [x.identifier for x in Sdf.Layer.GetLoadedLayers() if str(tmp_path) in x.identifier] == []
        assert t.at(1.18, 1, 1.02) == "occupied"
        held = Usd.Stage.Open(str(d / "scene.usda"))  # by something else in this process
        code = ("import sys; from agentic_sim_world_gen import service; service.set_room(sys.argv[1], columns=[dict(id='c', at=[3, 3], "
                "size=[.4, .4])]); service.compose_scene(sys.argv[1])")
        subprocess.run([sys.executable, "-c", code, str(d)], check=True)
        _, _, t = run(d)
        assert held and t.at(1.18, 1, 1.02) == "free" and t.at(3.18, 3, 1.02) == "occupied"
    finally:
        gc.enable()


def test_an_asset_that_changed_on_the_disk_is_read_again(tmp_path):
    f = tmp_path / "box.usda"

    def text(z):
        return ('#usda 1.0\n(\n defaultPrim = "Box"\n metersPerUnit = 1\n upAxis = "Z"\n)\ndef Xform "Box"\n{\n def Cube "G"\n {\n'
                f'  double size = 0.4\n  double3 xformOp:translate = (0, 0, {z})\n  uniform token[] xformOpOrder = ["xformOp:translate"]\n }}\n}}\n')

    f.write_text(text(0.2))
    CATALOG["box"] = [replace(rec("box", "box", 0.4, 0.4, 0.4), uri=str(f))]
    d = composed(tmp_path, [{"id": "a", "query": "box", "position": (2.0, 2.0)}])
    held = Usd.Stage.Open(str(d / "scene.usda"))
    f.write_text(text(1.2))
    _, _, t = run(d)
    assert held and t.at(2.18, 2, 1.22) == "occupied" and t.at(2.18, 2, 0.22) == "free"


def test_the_highest_of_overlapping_floors_counts(tmp_path):
    d = composed(tmp_path, width=6.0, depth=6.0, levels=[{"id": "a", "rect": [0, 2, 6, 6], "height": 0.6},
                                                        {"id": "b", "rect": [1, 3, 5, 5], "height": 0.3}])
    _, _, t = run(d)
    assert t.at(3, 4, 0.4) == "unknown" and t.at(3, 4, 0.58) == "occupied" and t.at(3, 4, 0.62) == t.at(3, 1, 0.02) == "free"
    yard = [{"id": "walk", "kind": "sidewalk", "rect": [0, 0, 10, 6]}, {"id": "road", "kind": "road", "rect": [2, 1, 8, 5]}]
    d = composed(tmp_path / "yard", width=10.0, depth=8.0, outdoor=True, areas=yard)
    walk, road = (a.top for a in service.load(d).spec.room.areas)
    assert walk > 0.1 and road == 0
    _, _, t = run(d)
    assert t.at(5, 3, 0.07) == "unknown" and t.at(5, 3, walk + 0.02) == "free"


def test_a_scene_edited_meanwhile_makes_the_map_stale(tmp_path, monkeypatch):
    d = composed(tmp_path)
    build = map3d.build
    monkeypatch.setattr(map3d, "build", lambda *a: (build(*a), service.set_room(d, width=5.0))[0])
    run(d)
    assert "stale" in service.status(d)["nav"]["map_3d"]


@pytest.mark.parametrize("bad", ["pcd", "bt", "json"])
def test_a_failed_write_leaves_the_old_map(tmp_path, monkeypatch, bad):
    d = composed(tmp_path)
    run(d)
    old = {p.name: p.read_bytes() for p in (d / "nav").iterdir()}
    write = Path.write_bytes

    def full(self, data):
        if f"map3d.{bad}" in self.name:
            write(self, data[:100])
            raise OSError(28, "No space left on device")
        return write(self, data)

    monkeypatch.setattr(Path, "write_bytes", full)
    r = service.map_3d(d, resolution=0.1)
    assert not r["ok"] and "No space left" in r["error"]
    assert {p.name: p.read_bytes() for p in (d / "nav").iterdir()} == old


def test_values_with_only_time_samples(tmp_path):
    def draw(st):
        p = quad(st, "/World/Objects/q/M").GetPointsAttr()
        pts = p.Get()
        p.Clear()
        p.Set(pts, 3.0)
        p.Set([(x, y, z + 0.5) for x, y, z in pts], 9.0)
        at = cube(st, "/World/Objects/c/G", (0, 0, 0), (0.3, 0.3, 1.0)).GetPrim().GetAttribute("xformOp:translate")
        at.Clear()
        at.Set(Gf.Vec3d(0.5, 0.5, 0.5), 3.0)
        at.Set(Gf.Vec3d(0.5, 3.5, 0.5), 9.0)
        pi = UsdGeom.PointInstancer.Define(st, "/World/Objects/many")
        cube(st, "/World/Objects/many/Box", (0, 0, 0.5), (0.3, 0.3, 1.0))
        pi.CreatePrototypesRel().SetTargets(["/World/Objects/many/Box"])
        pi.CreatePositionsAttr().Set([(3.5, 0.5, 0)], 3.0)
        pi.CreateVelocitiesAttr().Set([(0, 1, 0)], 3.0)
        pi.CreateProtoIndicesAttr().Set([0], 3.0)

    geo, _, t = stage(tmp_path, draw)
    assert t.at(2, 2, 0.98) == "occupied" and t.at(2, 2, 1.48) == "free"
    assert t.at(0.63, 0.5, 0.52) == t.at(3.37, 0.5, 0.52) == "occupied" and t.at(0.63, 3.5, 0.52) == "free"
    assert geo.lost == {}


def test_prototypes_as_usd_draws_them(tmp_path):
    """Under an over (USD's way to hide them by themselves) they are drawn; an over or a class is not, which is told."""
    def draw(st):
        for n, (x, under, spec) in enumerate(((1, "", None), (2, "/Protos", None), (3, "", Sdf.SpecifierOver), (3, "", Sdf.SpecifierClass))):
            pi = UsdGeom.PointInstancer.Define(st, f"/World/Objects/i{n}")
            box = f"/World/Objects/i{n}{under}/Box"
            UsdGeom.Xform.Define(st, box)
            cube(st, f"{box}/G", (0, 0, 0.5), (0.3, 0.3, 1.0))
            if under:  # last: Define makes the parents defs
                st.GetPrimAtPath(f"/World/Objects/i{n}{under}").SetSpecifier(Sdf.SpecifierOver)
            if spec:
                st.GetPrimAtPath(box).SetSpecifier(spec)
            pi.CreatePrototypesRel().SetTargets([box])
            pi.CreatePositionsAttr([(x, 2, 0)])
            pi.CreateProtoIndicesAttr([0])
        loop = UsdGeom.PointInstancer.Define(st, "/World/Objects/loop")
        loop.CreatePrototypesRel().SetTargets(["/World/Objects/loop"])
        loop.CreatePositionsAttr([(0, 0, 0)])
        loop.CreateProtoIndicesAttr([0])

    geo, _, t = stage(tmp_path, draw)
    assert [t.at(x + 0.13, 2, 0.52) for x in (1, 2, 3)] == ["occupied", "occupied", "free"]
    assert [(p, "not draw" in why) for why, ps in geo.lost.items() for p in ps] == [
        (f"/World/Objects/{n}", True) for n in ("i2", "i3", "loop")]


def edited(d, draw):
    st = Usd.Stage.Open(str(d / "scene.usda"))
    draw(st)
    st.Save()


def test_warnings_name_what_is_lost(tmp_path):
    d = composed(tmp_path)

    def draw(st):
        for n in range(7):
            UsdGeom.Mesh.Define(st, f"/World/Objects/e{n}/M")
        UsdGeom.Mesh.Define(st, "/World/Objects/h/M").MakeInvisible()
        quad(st, "/World/Objects/n/M").GetPointsAttr().Set([(math.nan, 1, 1), (3, 1, 1), (3, 3, 1), (1, 3, 1)])
        cube(st, "/World/Objects/x/G", (2, math.inf, 1), (1, 1, 1))
        cube(st, "/World/Objects/ok/G", (2, 2, 0.5), (0.4, 0.4, 1))

    edited(d, draw)
    r, pts, t = run(d)
    faces, finite = sorted(r["warnings"], key=lambda w: "finite" in w)
    assert "no faces: /World/Objects/e0/M, " in faces and faces.endswith("/World/Objects/e4/M and 2 more")
    assert finite.endswith(": /World/Objects/n/M, /World/Objects/x/G")
    assert t.at(2.18, 2, 0.52) == "occupied" and t.at(1.2, 3, 1.02) == "free" and all(math.isfinite(sum(p)) for p in pts)


def test_height_is_that_of_what_stands_in_the_map(tmp_path):
    d = composed(tmp_path)
    edited(d, lambda st: (cube(st, "/World/Tower", (20, 2, 30), (5, 5, 60)), cube(st, "/World/Mast", (2, 2, 2), (0.1, 0.1, 4))))
    r, _, _ = run(d)
    assert 4.0 < r["bounds"][1][2] < 4.2


def test_the_height_has_a_limit(tmp_path):
    d = composed(tmp_path)
    edited(d, lambda st: cube(st, "/World/Sky", (2, 2, 100), (900, 900, 900)))
    r, _, _ = run(d)
    assert 50 <= r["bounds"][1][2] < 50.2 and any("ends 50 m above the floor" in w for w in r["warnings"])


def test_an_instancer_in_its_own_prototype(tmp_path):
    def draw(st):
        cube(st, "/World/Objects/i/P/G", (0, 0, 0.5), (0.3, 0.3, 1.0))
        for name, proto in (("i/P/B", "i/P"), ("top", "i/P")):
            pi = UsdGeom.PointInstancer.Define(st, f"/World/Objects/{name}")
            pi.CreatePrototypesRel().SetTargets([f"/World/Objects/{proto}"])
            pi.CreatePositionsAttr([(1, 1, 0)] * 2)
            pi.CreateProtoIndicesAttr([0, 0])

    geo, _, _ = stage(tmp_path, draw)
    assert [ps for why, ps in geo.lost.items() if "around itself" in why] == [["/World/Objects/i/P/B"]]


def test_an_unreadable_usd_is_an_error(tmp_path):
    d = composed(tmp_path)
    text = (d / "scene.usda").read_text()
    (d / "scene.usda").write_text(text[:len(text) // 2])
    r = service.map_3d(d)
    assert not r["ok"] and "cannot read" in r["error"] and not (d / "nav").exists()


def test_a_background_compose_keeps_its_layer(tmp_path, monkeypatch):
    """The preview server composes in a thread of the MCP server's process. A reload meanwhile threw away what was not
    saved yet: scene.usda came out without its defaultPrim, marked as up to date."""
    from agentic_sim_world_gen.preview import server
    from agentic_sim_world_gen.usd import compose

    d = composed(tmp_path)
    inside, go, buffers = threading.Event(), threading.Event(), compose._gpu_buffers

    def slow(*a, **k):
        r = buffers(*a, **k)
        inside.set()
        go.wait(20)
        return r

    monkeypatch.setattr(compose, "_gpu_buffers", slow)
    service.set_room(d, width=5.0)
    server._compose_later(d)
    assert inside.wait(20)
    got = []
    t = threading.Thread(target=lambda: got.append(service.map_3d(d)))
    t.start()
    t.join(0.5)
    assert t.is_alive()  # it waits for the compose
    go.set()
    t.join(30)
    server.wait_composed(30)
    assert got[0]["ok"] and got[0]["bounds"][1][0] > 5
    st = Usd.Stage.Open(str(d / "scene.usda"))
    assert st.GetDefaultPrim() and UsdGeom.GetStageUpAxis(st) == "Z"


def test_an_edit_during_a_compose_leaves_the_usd_stale(tmp_path, monkeypatch):
    from agentic_sim_world_gen.usd import compose

    d = composed(tmp_path)
    buffers = compose._gpu_buffers
    monkeypatch.setattr(compose, "_gpu_buffers", lambda *a, **k: (buffers(*a, **k), service.set_room(d, width=5.0))[0])
    service.compose_scene(d)
    r = service.map_3d(d)
    assert not r["ok"] and "earlier version" in r["error"]


def test_an_edit_during_the_redraw_of_a_background_compose_stays(tmp_path, monkeypatch):
    """The background compose saved the scene it had loaded, over an edit made in between."""
    from agentic_sim_world_gen.preview import page

    d = composed(tmp_path)
    write, seen = page.write, []

    def edited_meanwhile(s, *a, **k):
        seen.append(s.spec.room.width)
        if len(seen) == 1:
            monkeypatch.setattr(page, "write", write)
            service.set_room(d, width=5.0)
            monkeypatch.setattr(page, "write", edited_meanwhile)
        return write(s, *a, **k)

    monkeypatch.setattr(page, "write", edited_meanwhile)
    service.compose_scene(d, log=False)
    assert service.load(d).spec.room.width == 5.0
    assert seen[0] != 5.0 and seen[-1] == 5.0  # the page shows the edit too


def test_a_failed_compose_does_not_keep_the_usd_open(tmp_path, monkeypatch):
    """The error's traceback held the stage: while it was printed, the agent's compose_scene failed too."""
    d = composed(tmp_path)

    def fail(*a, **k):
        raise OSError("disk")

    with monkeypatch.context() as m:
        m.setattr(service, "_tint_report", fail)
        try:
            service.compose_scene(d)
        except OSError as e:
            held = e
    assert held.__traceback__ and service.compose_scene(d)["usd"]


def test_no_points_is_an_error(tmp_path):
    d = composed(tmp_path)
    r = service.map_3d(d, resolution=5.0)
    assert not r["ok"] and "5.0 m" in r["error"] and not (d / "nav").exists()
