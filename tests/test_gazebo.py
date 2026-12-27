"""nav/world.sdf, the scene as a Gazebo world (no network, no Gazebo)."""

import json
import math
import xml.etree.ElementTree as ET

import pytest

from agentic_sim_world_gen import gazebo, nav, service
from agentic_sim_world_gen.service import isaac as _isaac
from tests.test_building import LIFT
from tests.test_layout import rec
from tests.test_usability import DOOR

CATALOG = {
    "shelf": [rec("shelf", "shelf", 1.8, 0.5, 1.6)],
    "picture": [rec("picture", "picture", 0.8, 0.02, 0.5)],
    "rug": [rec("rug", "rug", 1.6, 1.0, 0.01)],
    "plate": [rec("plate", "plate", 0.6, 0.6, 0.04)],
    "lamp": [rec("lamp", "ceiling lamp", 0.5, 0.5, 0.9)],
    "crate": [rec("crate", "crate", 0.4, 0.3, 0.3)],
}


@pytest.fixture(autouse=True)
def fake():
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    yield
    service.set_provider(None)


WINDOW = {"id": "win", "kind": "window", "wall": "north", "offset": 1.5, "width": 1.2, "height": 1.0, "sill": 0.9}
INDOOR = {"width": 8.0, "depth": 6.0, "height": 2.6, "openings": [*DOOR, WINDOW, LIFT],
          "levels": [{"id": "stage", "rect": [0, 4, 3, 6], "height": 0.4, "rail": ["south", "east"]}],
          "stairs": [{"id": "up", "level": "stage", "edge": "south", "offset": 1.0, "width": 0.8, "rail": "both"}],
          "columns": [{"id": "round", "at": [5, 4.6], "diameter": 0.5}, {"id": "turned", "at": [6.5, 4.6], "yaw_deg": 25, "height": 1.1}]}
PLAN = {"height": 2.6, "plan": {"walls": [  # a slanted outer wall
    {"id": "s", "start": [0.06, 0.06], "end": [6.06, 0.06]}, {"id": "e", "start": [6.06, 0.06], "end": [6.06, 3.06]},
    {"id": "slant", "start": [6.06, 3.06], "end": [4.06, 6.06]}, {"id": "n", "start": [4.06, 6.06], "end": [0.06, 6.06]},
    {"id": "w", "start": [0.06, 6.06], "end": [0.06, 0.06]},
    {"id": "mid", "start": [3.06, 0.06], "end": [3.06, 6.06]}]},
    "openings": [{"id": "arch", "kind": "opening", "wall": "mid", "offset": 3.7, "width": 1.0, "height": 2.1}]}
OUTDOOR = {"outdoor": True, "width": 14.0, "depth": 12.0,
           "buildings": [{"id": "ell", "polygon": [[1, 7], [6, 7], [6, 9], [3, 9], [3, 11], [1, 11]], "height": 5.0},
                         {"id": "hut", "rect": [9, 8, 12, 10], "height": 3.0}],
           "areas": [{"id": "walk", "kind": "sidewalk", "rect": [0, 0, 14, 2]},
                     {"id": "road", "kind": "road", "rect": [0, 2, 14, 5]},
                     {"id": "pond", "kind": "water", "rect": [12, 10, 14, 12]}]}
OBJECTS = [{"id": "shelf", "query": "shelf", "position": [4.6, 2.2], "yaw_deg": 30.0},
           {"id": "crate", "query": "crate", "position": [1.5, 1.8], "yaw_deg": -65.0}]


def make(tmp_path, room, objects=OBJECTS, name="t"):
    service.create_scene({"name": name, "room": room, "objects": objects}, tmp_path / name)
    return tmp_path / name


def collisions(path):
    """{name: (pose, size or None, outline or None, height)} of the scene model, read back from the file."""
    w = ET.parse(path).getroot().find("world")
    out = {}
    for c in w.find("model[@name='scene']/link").findall("collision"):
        pose = [float(v) for v in c.findtext("pose").split()]
        if (size := c.findtext("geometry/box/size")) is not None:
            size = [float(v) for v in size.split()]
            out[c.get("name")] = (pose, size, None, size[2])
        else:
            line = c.find("geometry/polyline")
            pts = [tuple(float(v) for v in p.text.split()) for p in line.findall("point")]
            out[c.get("name")] = (pose, None, pts, float(line.findtext("height")))
    return out


def seg_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def dist(shape, p):
    """From p to the shape seen from above, 0 inside."""
    pose, size, pts, _ = shape
    if size is None:
        assert abs(sum(map(max, zip(*pts, strict=True))) + sum(map(min, zip(*pts, strict=True)))) < 1e-4  # centered
        p = (p[0] - pose[0], p[1] - pose[1])
        inside = False
        for a, b in zip(pts, pts[1:] + pts[:1], strict=True):
            if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < a[0] + (p[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
                inside = not inside
        return 0.0 if inside else min(seg_dist(p, a, b) for a, b in zip(pts, pts[1:] + pts[:1], strict=True))
    x, y, _, _, pitch, yaw = pose
    u = math.cos(yaw) * (p[0] - x) + math.sin(yaw) * (p[1] - y)
    v = -math.sin(yaw) * (p[0] - x) + math.cos(yaw) * (p[1] - y)
    hx = (abs(size[0] * math.cos(pitch)) + abs(size[2] * math.sin(pitch))) / 2
    return math.hypot(max(0.0, abs(u) - hx), max(0.0, abs(v) - size[1] / 2))


def z_range(shape):
    pose, size, _, h = shape
    return (pose[2], pose[2] + h) if size is None else (pose[2] - h / 2, pose[2] + h / 2)


@pytest.mark.parametrize("room", [INDOOR, PLAN, OUTDOOR], ids=["indoor", "plan", "outdoor"])
def test_same_cells_as_the_map(tmp_path, room):
    """The shapes of the file in the robot's height band cover the map's occupied cells and no others."""
    d = make(tmp_path, room)
    r = service.nav_map(d)
    s, robot = service.load(d), nav.Robot()
    g, _ = nav.build(s, robot)
    sh = collisions(r["files"]["sdf"])
    lo, hi = robot.band()
    slabs = {k: v for k, v in sh.items() if k.startswith(("curb_", "level_"))}
    # stairs and railings are on the map at any height
    solid = [v for k, v in sh.items() if k not in slabs
             and (k.startswith(("stairs_", "rail_")) or (z_range(v)[0] < hi and z_range(v)[1] > lo))]
    occupied = 0
    for j in range(g.ny):
        for i in range(g.nx):
            p, who = g.center(i, j), g.owner.get((i, j), "")
            near = min(dist(v, p) for v in solid)
            if who.startswith(("curb:", "level:")):  # the edge of a slab
                assert min(dist(v, p) for v in slabs.values()) <= g.res, (p, who)
            elif who.startswith("area:"):
                assert near > g.res / 2 - 1e-3, (p, who)  # water: only on the map
            elif g.cells[j][i] == nav.OCCUPIED:
                occupied += 1
                assert near <= g.res / 2 + 1e-3, (p, who)
            else:
                assert near >= g.res / 2 - 1e-3, p
    assert occupied > 500


def test_heights_and_what_is_left_out(tmp_path):
    objects = [*OBJECTS, {"id": "pic", "query": "picture", "layout": {"against_wall": "west", "wall_height": 1.5}},
               {"id": "rug", "query": "rug", "position": [4.0, 1.0]},
               {"id": "plate", "query": "plate", "position": [6.5, 1.0]},
               {"id": "lamp", "query": "lamp", "position": [5.5, 1.5], "layout": {"ceiling": True}}]
    d = make(tmp_path, INDOOR, objects)
    sh = collisions(service.nav_map(d)["files"]["sdf"])
    of = {k: [z_range(v) for n, v in sh.items() if n.startswith(k + "_")] for k in
          ("shelf", "pic", "rug", "plate", "door", "wall_south", "wall_north", "level", "stairs", "column", "elevator")}
    assert of["shelf"] == [pytest.approx((0.0, 1.6))]
    assert len(of["pic"]) == 1 and of["pic"][0][0] > 1.2  # above the robot, but there
    assert not [n for n in sh if n.startswith("lamp")]  # on the ceiling
    assert not of["rug"] and not of["plate"] and not of["door"]  # driven over / an open doorway
    assert sorted(of["wall_south"]) == [pytest.approx(z) for z in ((0.0, 2.6), (0.0, 2.6), (2.0, 2.6))]
    assert pytest.approx((0.0, 0.9)) in of["wall_north"] and pytest.approx((1.9, 2.6)) in of["wall_north"]
    assert of["level"] == [pytest.approx((0.0, 0.4))]
    assert [z[1] for z in of["stairs"]] == [pytest.approx(0.4 * (k + 1) / 3, abs=1e-4) for k in range(2)]
    assert of["column"] == [pytest.approx((0.0, 2.6)), pytest.approx((0.0, 1.1))] and len(of["elevator"]) == 3
    # a lower limit of the robot's own: the plate is an obstacle then, in both
    low = collisions(service.nav_map(d, min_height=0.02)["files"]["sdf"])
    assert [n for n in low if n.startswith("plate_")]


def test_low_things_on_a_raised_floor(tmp_path):
    """min_height counts from the floor under the thing (the stage is 0.4 m up), as in the map."""
    d = make(tmp_path, INDOOR, [{"id": "crate", "query": "crate", "position": [1.5, 5.2]},
                                {"id": "plate", "query": "plate", "position": [2.3, 5.2]}])
    sh = collisions(service.nav_map(d)["files"]["sdf"])
    (crate,) = [z_range(v) for n, v in sh.items() if n.startswith("crate_")]
    assert crate == pytest.approx((0.4, 0.7))
    assert not [n for n in sh if n.startswith("plate_")]
    g, _ = nav.build(service.load(d), nav.Robot())
    assert {w for w in g.owner.values() if w in ("crate", "plate")} == {"crate"}


def test_a_sloping_rail_goes_up_the_stairs(tmp_path):
    from agentic_sim_world_gen.scene import levels as lv

    s = service.load(make(tmp_path, INDOOR, []))
    bars = [r for r in lv.rails(s.spec.room) if r["owner"] == "up" and r["id"].endswith("_bar")]
    poses = [(p, g) for x, p, g in gazebo.shapes(s) if x.kind == "rail" and 0.01 < abs(p[4]) < 1.5]
    assert len(bars) == len(poses) == 2
    for r, ((x, y, z, _, pitch, yaw), g) in zip(bars, poses, strict=True):
        half = float(g.findtext("box/size").split()[0]) / 2
        # Rz(yaw) Ry(pitch) on +x: a positive pitch points down
        end = (x + half * math.cos(pitch) * math.cos(yaw), y + half * math.cos(pitch) * math.sin(yaw),
               z - half * math.sin(pitch))
        assert end == pytest.approx(r["b"], abs=1e-4) and r["b"][2] > r["a"][2]


def test_world_file(tmp_path):
    d = make(tmp_path, OUTDOOR, name="景色 <1>")  # the scene's name is not in the file
    path = d / "nav" / "world.sdf"
    assert service.nav_map(d)["files"]["sdf"] == str(path)
    root = ET.parse(path).getroot()
    assert root.tag == "sdf" and root.get("version") == "1.11" and root.find("world").get("name") == "agentic_sim_world_gen"
    w = root.find("world")
    assert [m.findtext("static") for m in w.findall("model")] == ["true", "true"]
    ground = w.find("model[@name='ground']/link/collision")
    assert ground.find("geometry/plane") is not None and float(ground.findtext("pose").split()[2]) == 0
    assert w.find("light") is not None
    # without these the robot's LiDAR and IMU publish nothing, or nothing moves
    assert {p.get("filename") for p in w.findall("plugin")} == {
        f"gz-sim-{n}-system" for n in ("physics", "user-commands", "scene-broadcaster", "sensors", "imu")}
    for link in w.findall("model/link"):  # sdformat refuses a name used twice in a link, whatever the tag
        names = [c.get("name") for c in link]
        seen = [[(c.findtext("pose"), ET.tostring(c.find("geometry"))) for c in link.findall(tag)]
                for tag in ("collision", "visual")]  # what the LiDAR sees is what the robot bumps into
        assert seen[0] == seen[1]
        assert len(names) >= 2 and len(names) == len(set(names)) and all(n.isascii() and "__" not in n for n in names)


@pytest.mark.parametrize("room, step", [({"width": 6.0, "depth": 5.0, "height": 2.6, "openings": DOOR}, {}),
                                        ({"width": 6.0, "depth": 5.0, "height": 2.6, "openings": DOOR}, {"step": 0.5}),
                                        ({"width": 6.0, "depth": 5.0, "outdoor": True}, {"step": 0.03})])
def test_variants_get_a_map_when_the_scene_has_one(tmp_path, room, step):
    """With the same arguments (nav.json has the step outdoors, and in a room when it is not the default)."""
    d = make(tmp_path, room)
    r = service.make_variants(d, count=2, compose=False)
    assert "nav" not in r["variants"][0] and not (d / "variants" / "00" / "nav").exists()
    args = {"robot_radius": 0.2, "robot_height": 0.5, "min_height": 0.07, "resolution": 0.04,
            "start": (2.0, 1.5), **step}
    service.nav_map(d, **args)
    r = service.make_variants(d, count=2, compose=False)
    for v in r["variants"]:
        n = d / "variants" / v["name"] / "nav"
        assert v["nav"]["dir"] == str(n) and v["nav"]["reachable"] > 0.5
        assert (n / "map.yaml").exists() and collisions(n / "world.sdf")
        assert _isaac._nav_args(n) == args


@pytest.mark.parametrize("how", ["raises", "not ok"])
def test_a_variant_without_a_map_does_not_stop_the_others(tmp_path, monkeypatch, how):
    d = make(tmp_path, {"width": 6.0, "depth": 5.0, "height": 2.6, "openings": DOOR})
    service.nav_map(d)
    real = _isaac.nav_map

    def nav_map(vd, **kw):
        if vd.name != "01":
            return real(vd, **kw)
        if how == "raises":
            raise OSError("boom")
        return {"ok": False, "error": "boom"}

    monkeypatch.setattr(_isaac, "nav_map", nav_map)
    r = service.make_variants(d, count=3, compose=False)
    assert ["nav" in v for v in r["variants"]] == [True, False, True] and "boom" in r["variants"][1]["nav_error"]
    assert [w for w in r["warnings"] if w.startswith("variant 01: nav_map failed") and "boom" in w]
    assert "boom" in (d / "variants" / "index.html").read_text()


@pytest.mark.parametrize("step", ["gazebo.world", "nav.write_masks", "nav.image", "nav_goals.write_nav2",
                                  "nav_goals.write_places"])
def test_a_failed_nav_map_is_not_fresh(tmp_path, monkeypatch, step):
    """Whatever fails, the old files stay as they were or the map counts as stale; the arguments are kept."""
    d = make(tmp_path, INDOOR)
    service.nav_map(d, robot_radius=0.2)

    def files():
        return {p: p.read_bytes() for p in (d / "nav").rglob("*") if p.is_file()}

    def boom(*a, **k):
        raise OSError("disk full")

    before = files()
    assert "stale" not in _isaac._nav_view(d)["nav"]["bbox"]
    with monkeypatch.context() as m:
        m.setattr(f"agentic_sim_world_gen.{step}", boom)
        with pytest.raises(OSError, match="disk full"):
            service.nav_map(d, robot_radius=0.3)
    assert files() == before if step == "gazebo.world" else "stale" in _isaac._nav_view(d)["nav"]["bbox"]
    assert _isaac._nav_args(d / "nav")["robot_radius"] in (0.2, 0.3)
    service.nav_map(d)
    assert "stale" not in _isaac._nav_view(d)["nav"]["bbox"]


def test_a_closed_outline_is_written_once():
    """An outline that comes back to its first point: Gazebo gets each corner once."""
    ell = [(1, 1), (5, 1), (5, 2), (2, 2), (2, 4), (1, 4)]
    for poly in ([*ell, ell[0]], [ell[0], *ell]):
        _, g = gazebo._prism([(float(x), float(y)) for x, y in poly], (0.0, 1.0))
        assert len(g.findall("polyline/point")) == 6
    _, g = gazebo._prism([(2.0, 2.0), (6.0, 2.0), (4.0, 5.0), (2.0, 2.0)], (0.0, 1.0))
    assert len(g.findall("polyline/point")) == 3
    _, g = gazebo._prism([(1.0, 1.0), (4.0, 1.0), (4.0, 3.0), (1.0, 3.0), (1.0, 1.0)], (0.0, 1.0))
    assert sorted(g.findtext("box/size").split()) == ["1", "2", "3"]


@pytest.mark.parametrize("room, high", [
    ({**OUTDOOR, "areas": [{"id": "walk", "kind": "sidewalk", "rect": [0, 0, 14, 6]}], "buildings": []}, 0.15),
    ({**INDOOR, "levels": [{"id": "stage", "rect": [0, 2, 8, 6], "height": 0.4}], "stairs": [], "columns": []}, 0.4)])
def test_a_place_has_the_height_of_its_floor(tmp_path, room, high):
    """z in places.json is the top of the slab of the world the place is on, 0 on the ground."""
    d = make(tmp_path, room, [])
    zs = set()
    for start in ((4.0, 1.0), (4.0, 4.0), (4.0, 9.0)):
        sh = collisions(service.nav_map(d, start=start)["files"]["sdf"])
        for p in json.loads((d / "nav" / "places.json").read_text())["places"]:
            on = [z_range(v)[1] for v in sh.values() if dist(v, (p["x"], p["y"])) == 0]
            assert p["z"] == pytest.approx(max(on, default=0.0))
            zs.add(p["z"])
    assert zs == {0.0, high}


def test_a_floor_the_robot_can_climb_is_still_in_the_world(tmp_path):
    d = make(tmp_path, INDOOR)
    before = len(collisions(d / "nav" / "world.sdf")) if service.nav_map(d)["ok"] else None
    service.nav_map(d, step=0.5)
    c = collisions(d / "nav" / "world.sdf")
    assert len(c) == before and any(n.startswith("level_stage") for n in c)
    g = nav.build(service.load(d), nav.Robot(step=0.5))[0]
    assert not any(w.startswith("level:") for w in g.owner.values())  # no edge in the map: it is driven over


def test_a_building_has_its_height(tmp_path):
    d = make(tmp_path, OUTDOOR)
    service.nav_map(d)
    c = collisions(d / "nav" / "world.sdf")
    assert {n.split("_")[1]: h for n, (*_, h) in c.items() if n.startswith("building_")} == {"ell": 5.0, "hut": 3.0}
    sensors = [p for p in ET.parse(d / "nav" / "world.sdf").getroot().iter("plugin") if "sensors" in p.get("filename")]
    assert [p.findtext("render_engine") for p in sensors] == ["ogre2"]


def test_a_thing_across_the_edge_of_a_level_counts_from_the_lower_floor(monkeypatch, tmp_path):
    s = service.load(make(tmp_path, INDOOR, []))
    box = nav.Solid("object", "box", [(1.0, 3.8), (1.4, 3.8), (1.4, 4.2), (1.0, 4.2)], (0.0, 0.3))
    monkeypatch.setattr(nav, "solids", lambda *a: iter([box]))
    assert [x.id for x, *_ in gazebo.shapes(s)] == ["box"]


@pytest.mark.parametrize("w, d", [(0.8, 0.0), (0.0, 0.5), (0.0, 0.0)])
def test_a_thing_without_thickness_is_a_thin_box(w, d):
    pose, g = gazebo._prism([(1.0, 2.0), (1.0 + w, 2.0), (1.0 + w, 2.0 + d), (1.0, 2.0 + d)], (0.0, 0.5))
    size = [float(v) for v in g.findtext("box/size").split()]
    assert sorted(size) == sorted([max(w, 0.001), max(d, 0.001), 0.5]) and pose[:3] == pytest.approx((1 + w / 2, 2 + d / 2, 0.25))


@pytest.mark.parametrize("w, d", [(0.8, 0.0), (0.0, 0.8), (0.8, 0.3), (0.3, 0.8)])
def test_a_thin_box_keeps_its_yaw(w, d):
    a = math.radians(37)
    poly = [(x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)) for x, y in [(0, 0), (w, 0), (w, d), (0, d)]]
    pose, g = gazebo._prism(poly, (0.0, 0.5))
    assert math.cos(2 * (pose[5] - a)) == pytest.approx(1)
    assert [float(v) for v in g.findtext("box/size").split()] == pytest.approx([max(w, 0.001), max(d, 0.001), 0.5])


@pytest.mark.parametrize("text", ["[]", "{"])
def test_a_broken_nav_json_is_made_again_and_told_by_the_variants(tmp_path, text):
    d = make(tmp_path, {"width": 6.0, "depth": 5.0, "height": 2.6, "openings": DOOR})
    service.nav_map(d)
    (d / "nav" / "nav.json").write_text(text)
    r = service.make_variants(d, count=1, compose=False)
    assert any("nav.json cannot be read" in w for w in r["warnings"]) and "nav" not in r["variants"][0]
    assert service.nav_map(d)["ok"] and json.loads((d / "nav" / "nav.json").read_text())["made_from"]


def test_nav_json_reads_in_any_locale(tmp_path):
    """nav.py reads and writes nav.json in the locale's encoding, so the stamp must not leave UTF-8 in it."""
    js = tmp_path / "nav.json"
    js.write_text(json.dumps({"zone": "\u5bdd\u5ba4"}, ensure_ascii=False))
    _isaac._stamp_nav(js, "abc")
    assert js.read_bytes().isascii() and json.loads(js.read_text()) == {"zone": "\u5bdd\u5ba4", "made_from": "abc"}
