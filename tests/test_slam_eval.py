"""slam_eval: a SLAM map against the scene's true map at the LiDAR's height (no Isaac Sim, no ROS)."""

import json
import math
from pathlib import Path

import pytest
from PIL import Image

from agentic_sim_world_gen import nav, service
from agentic_sim_world_gen import slam_eval as se
from agentic_sim_world_gen.cli import main
from agentic_sim_world_gen.nav import FREE, OCCUPIED, UNKNOWN
from tests.test_nav import make
from tests.test_usability import DOOR


@pytest.fixture(autouse=True)
def fake():
    from tests.test_usability import CATALOG

    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    yield
    service.set_provider(None)


@pytest.fixture
def scene(tmp_path):
    return make(tmp_path, [{"id": "shelf", "query": "shelf", "layout": {"center": True}}], openings=DOOR)


def true_grid(d, z=0.18):
    return se.truth(service.load(d), z)[0].grid


def save(tmp_path, cells, res, x0, y0, yaw=0.0, name="slam", extra=""):
    """A map_server map, with a free_thresh (0.25) that makes 205 "free" by the formula."""
    ny, nx = len(cells), len(cells[0])
    data = b"".join(bytes(cells[j]) for j in range(ny - 1, -1, -1))
    (tmp_path / f"{name}.pgm").write_bytes(f"P5\n{nx} {ny}\n255\n".encode() + data)
    y = tmp_path / f"{name}.yaml"
    y.write_text(f"image: {name}.pgm\nmode: trinary\nresolution: {res}\norigin: [{x0}, {y0}, {yaw}]\nnegate: 0\n"
                 f"occupied_thresh: 0.65\nfree_thresh: 0.25\n{extra}")
    return y


def seen(g, pose=(0.0, 0.0, 0.0), size=260):
    """What a LiDAR maps of the grid g (surfaces, not the solid behind), in a frame at `pose` of the scene."""
    surf = set(se.surfaces(g))
    x0 = y0 = -size * g.res / 2 if pose != (0.0, 0.0, 0.0) else -1.0
    out = [[UNKNOWN] * size for _ in range(size)]
    for j in range(size):
        for i in range(size):
            (x, y), = se._move(pose, [(x0 + (i + 0.5) * g.res, y0 + (j + 0.5) * g.res)])
            if (c := g.cell((x, y))) is not None:
                out[j][i] = OCCUPIED if c in surf else FREE if g.cells[c[1]][c[0]] == FREE else UNKNOWN
    return out, x0, y0


def run(d, y, **kw):
    r = service.slam_eval(d, y, scan_height=0.18, **kw)
    assert r["ok"], r
    return r


def test_perfect_map(scene, tmp_path):
    c, x0, y0 = seen(true_grid(scene))
    r = run(scene, save(tmp_path, c, 0.05, x0, y0))
    assert r["score"] > 0.99 and r["accuracy"]["mean_m"] < 0.03
    assert r["completeness"]["found"] == 1.0 and r["completeness"]["explored"] == 1.0
    assert r["completeness"]["missing_objects"] == [] and r["free_floor_mapped"] > 0.97
    assert r["alignment"]["from"] == "scene frame" and r["alignment"]["moved_m"] < 0.05
    js = json.loads((scene / "nav" / "slam_eval.json").read_text())
    assert js["format_version"] == 1 and js["score"] == r["score"] and not any(k.startswith("_") for k in js)
    assert Image.open(r["files"]["png"]).width > 300


@pytest.mark.parametrize("pose", [(0.23, -0.17, math.radians(3)), (1.0, 1.0, math.radians(90))])
def test_other_frame_is_aligned(scene, tmp_path, pose):
    """A small offset is searched; a map whose origin is the robot's start is found from robot.json's pose."""
    if pose[0] == 1.0:
        (scene / "ros").mkdir()
        (scene / "ros" / "robot.json").write_text(json.dumps({"pose": {"x": 1.1, "y": 0.9, "yaw_deg": 88}, "lidar": {"z": 0.18}}))
    c, x0, y0 = seen(true_grid(scene), pose)
    y = save(tmp_path, c, 0.05, x0, y0)
    r = run(scene, y)
    got = r["alignment"]["slam_to_scene"]
    assert got["x"] == pytest.approx(pose[0], abs=0.04) and got["y"] == pytest.approx(pose[1], abs=0.04)
    assert got["yaw_deg"] == pytest.approx(math.degrees(pose[2]), abs=1.0)
    assert r["alignment"]["from"] == ("robot start" if pose[0] == 1.0 else "scene frame")
    assert r["score"] > 0.97
    off = run(scene, y, align=False)
    assert off["score"] < r["score"] - 0.1 and off["alignment"]["moved_m"] == 0


def test_missing_object_unexplored_and_extra(scene, tmp_path):
    g = true_grid(scene)
    c, x0, y0 = seen(g)

    def each():
        for j, row in enumerate(c):
            for i in range(len(row)):
                yield i, j, x0 + (i + 0.5) * 0.05, y0 + (j + 0.5) * 0.05

    full = [row[:] for row in c]
    # the shelf was driven past but is not in the map
    for i, j, x, y in each():
        if (k := g.cell((x, y))) and g.owner.get(k) == "shelf":
            c[j][i] = FREE
    r = run(scene, save(tmp_path, c, 0.05, x0, y0))
    assert [m["id"] for m in r["completeness"]["missing_objects"]] == ["shelf"]
    assert r["accuracy"]["within_tolerance"] == 1.0 and r["completeness"]["found"] < 0.95
    # the east part was never seen: not "missed", but less explored
    c = [row[:] for row in full]
    for i, j, x, _ in each():
        if x > 3.2:
            c[j][i] = UNKNOWN
    r = run(scene, save(tmp_path, c, 0.05, x0, y0))
    assert r["completeness"]["found"] > 0.97 and r["completeness"]["explored"] < 0.9 and r["free_floor_mapped"] < 0.9
    # a ghost wall
    c = [row[:] for row in full]
    for i, j, x, y in each():
        if 0.8 < x < 0.85 and 1.0 < y < 3.0:
            c[j][i] = OCCUPIED
    r = run(scene, save(tmp_path, c, 0.05, x0, y0))
    assert r["accuracy"]["within_tolerance"] < 0.95 and r["completeness"]["found"] == 1.0


def test_only_what_the_lidar_sees(tmp_path):
    """The slice at the scan height, not the robot's whole band; a doorway does not count either way."""
    d = make(tmp_path, [{"id": "shelf", "query": "shelf", "layout": {"center": True}}], openings=DOOR)
    assert "shelf" in true_grid(d).owner.values()
    assert "shelf" not in true_grid(d, 1.9).owner.values()  # the shelf is 1.6 m high
    t, _ = se.truth(service.load(d), 0.18)
    c, x0, y0 = seen(t.grid)
    base = run(d, save(tmp_path, c, 0.05, x0, y0))
    for i, j in t.ignore:  # the closed door
        a, b = (round((v - o) / 0.05 - 0.5) for v, o in zip(t.grid.center(i, j), (x0, y0), strict=True))
        if t.grid.cells[j][i] == FREE:
            c[b][a] = OCCUPIED
    assert run(d, save(tmp_path, c, 0.05, x0, y0), align=False)["accuracy"]["within_tolerance"] == base["accuracy"]["within_tolerance"]


def test_load_map(tmp_path):
    y = save(tmp_path, [[0, 205, 254], [254, 254, 100]], 0.1, -1, 2, 0.5)
    g, yaw = se.load_map(y)
    assert g.cells == [[OCCUPIED, UNKNOWN, FREE], [FREE, FREE, UNKNOWN]] and yaw == 0.5 and (g.x0, g.y0) == (-1, 2)
    im = Image.new("LA", (2, 1), (0, 255))
    im.putpixel((1, 0), (0, 0))  # transparent: unknown
    im.save(tmp_path / "a.png")
    (tmp_path / "a.yaml").write_text("image: a.png\nresolution: 0.05\norigin: [0, 0, 0]\nnegate: 0\n")
    assert se.load_map(tmp_path / "a.yaml")[0].cells == [[OCCUPIED, UNKNOWN]]


@pytest.mark.parametrize("text, why", [
    ("image: slam.pgm\n", "map_server yaml"), ("[1, 2", "map_server yaml"), ("- 1\n", "map_server yaml"),
    ("image: no.pgm\nresolution: 0.05\norigin: [0, 0, 0]\n", "cannot read the map image"),
    ("image: slam.pgm\nresolution: 0\norigin: [0, 0, 0]\n", "resolution"),
    ("image: slam.pgm\nresolution: 0.05\norigin: [0, 0, 0]\nmode: raw\n", "mode"),
])
def test_bad_map(scene, tmp_path, text, why):
    save(tmp_path, [[0]], 0.05, 0, 0)
    (tmp_path / "bad.yaml").write_text(text)
    r = service.slam_eval(scene, tmp_path / "bad.yaml", scan_height=0.18)
    assert not r["ok"] and why in r["error"]
    assert "no occupied" in service.slam_eval(scene, save(tmp_path, [[254]], 0.05, 0, 0), scan_height=0.18)["error"]


def test_scan_height_and_truth_only(scene, capsys):
    r = service.slam_eval(scene)
    assert not r["ok"] and "scan_height" in r["error"]
    (scene / "ros").mkdir()
    (scene / "ros" / "robot.json").write_text(json.dumps({"model": "turtlebot3_burger", "lidar": {"rays": 360}}))
    r = service.slam_eval(scene)  # a robot.json from before lidar.z: the built-in model's
    assert r["ok"] and r["scan_height_m"] == 0.182 and set(r["files"]) == {"truth_yaml", "truth_pgm"}
    assert not (scene / "nav" / "slam_eval.json").exists()
    assert main(["slam-eval", str(scene), "--scan-height", "0.3", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["scan_height_m"] == 0.3
    assert main(["slam-eval", str(scene), "--tolerance", "0"]) == 1


def test_isaac_truth_is_kept_until_the_scene_changes(scene, tmp_path, monkeypatch):
    from agentic_sim_world_gen.service import isaac

    calls = []

    def colliders(usd, g, band, out, stem, timeout_s, exact):
        calls.append(band)
        occ = [j * g.nx + i for j in range(g.ny) for i in range(g.nx)
               if g.cells[j][i] == OCCUPIED and g.owner.get((i, j)) != "shelf"]
        occ += [j * g.nx + i for i, j in se.truth(service.load(scene), 0.18)[0].ignore]  # the door is closed
        raw = {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": occ}
        (out / f"{stem}_raw.json").write_text(json.dumps(raw))
        return raw, {}

    monkeypatch.setattr(isaac, "_collider_map", colliders)
    assert "compose_scene" in service.slam_eval(scene, scan_height=0.18, isaac=True)["error"]
    (scene / "scene.usda").write_text("#usda 1.0\n")
    c, x0, y0 = seen(true_grid(scene))
    y = save(tmp_path, c, 0.05, x0, y0)
    r = run(scene, y, isaac=True)
    assert r["source"] == "isaac" and r["accuracy"]["within_tolerance"] < 1  # the shelf is not in these colliders
    assert r["free_floor_mapped"] > 0.9
    run(scene, y, isaac=True)
    assert len(calls) == 1 and calls[0] == pytest.approx((0.16, 0.20))
    (scene / "scene.usda").write_text("#usda 1.0\n# again\n")
    run(scene, y, isaac=True)
    assert len(calls) == 2


def test_water_is_looked_over(tmp_path):
    service.create_scene({"name": "o", "room": {"width": 6, "depth": 6, "height": 3, "outdoor": True, "areas": [
        {"id": "pond", "kind": "water", "polygon": [[1, 1], [3, 1], [3, 3], [1, 3]]}]}, "objects": []}, tmp_path / "o")
    s = service.load(tmp_path / "o")
    assert nav.build(s)[0].count(OCCUPIED) > 0 and se.truth(s, 0.18)[0].grid.count(OCCUPIED) == 0
    r = service.slam_eval(tmp_path / "o", save(tmp_path, [[0]], 0.05, 0, 0), scan_height=0.18)
    assert not r["ok"] and "nothing at the LiDAR's height" in r["error"]


def test_colliders_do_not_bring_the_water_back(tmp_path):
    test_water_is_looked_over(tmp_path)
    t, _ = se.truth(service.load(tmp_path / "o"), 0.18)
    g = t.grid
    empty = {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": []}
    assert nav.with_occupancy(g, empty).count(OCCUPIED) == 0


def test_the_truth_is_one_level_slice(tmp_path):
    """The LiDAR's plane is level: raised floors of 0.15 m and 0.3 m are cut at the same height as the room."""
    service.create_scene({"name": "l", "room": {"width": 6, "depth": 6, "height": 3, "levels": [
        {"id": "low", "rect": [0, 2, 6, 4], "height": 0.15},
        {"id": "high", "rect": [0, 4, 6, 6], "height": 0.3}]}, "objects": []}, tmp_path / "l")
    s = service.load(tmp_path / "l")
    g = se.truth(s, 0.18)[0].grid
    assert {w for w in g.owner.values() if w.startswith("level:")} == {"level:high"}
    i, j = g.cell((3.0, 4.0))
    assert nav.OCCUPIED in (g.cells[j][i], g.cells[j - 1][i])  # its side stands in the plane, also beside the low one
    with pytest.MonkeyPatch.context() as mp:
        from types import SimpleNamespace as N

        from agentic_sim_world_gen.layout import usability

        box = [(2.5, 2.5), (3.5, 2.5), (3.5, 3.5), (2.5, 3.5)]
        mp.setattr(usability, "_units", lambda _s: [N(o=N(layout=None), z=0.15, top=0.25, poly=box, id="crate")])
        assert "crate" in se.truth(s, 0.18)[0].grid.owner.values()
        assert "crate" in nav.build(s)[0].owner.values()


def test_the_plane_is_above_the_floor_the_robot_starts_on(tmp_path, monkeypatch):
    service.create_scene({"name": "h", "room": {"width": 6, "depth": 6, "height": 3, "levels": [
        {"id": "stage", "rect": [0, 3, 6, 6], "height": 0.45}],
        "stairs": [{"id": "st", "level": "stage", "edge": "south"}],
        "columns": [{"id": "low", "at": [4.65, 1.15], "size": [0.3, 0.3], "height": 0.3}]}, "objects": []}, tmp_path / "h")
    (tmp_path / "h" / "ros").mkdir()
    (tmp_path / "h" / "scene.usda").write_text("#usda 1.0")
    bands = []
    monkeypatch.setattr(service.isaac, "_collider_map", lambda usd, g, band, *a, **k: bands.append(band) or (None, {}))

    def truth(y):
        (tmp_path / "h" / "ros" / "robot.json").write_text(json.dumps(
            {"lidar": {"z": 0.2}, "pose": {"x": 3, "y": y, "yaw_deg": 0}}))
        r = service.slam_eval(tmp_path / "h")
        service.slam_eval(tmp_path / "h", isaac=True)
        return r["scan_height_m"], r["start_floor_m"], se.load_map(Path(r["files"]["truth_yaml"]))[0]

    h, floor, g = truth(1.5)  # from the room's floor: the side of the stage is a wall
    assert (h, floor) == (0.2, 0.0)
    i, j = g.cell((3.0, 3.0))
    assert nav.OCCUPIED in (g.cells[j][i], g.cells[j - 1][i])
    h, floor, g = truth(4.5)  # from the stage: the plane passes over it
    assert (h, floor) == (0.2, 0.45)
    assert all(g.cells[k][i] == nav.FREE for k in range(j - 3, j + 4))
    for p in ((3.0, 2.8), (4.65, 1.15)):  # and over the stairs up to it and a low column
        i, j = g.cell(p)
        assert g.cells[j][i] == nav.FREE
    assert bands == [pytest.approx((0.18, 0.22)), pytest.approx((0.63, 0.67))]


def test_leaving_out_half_of_the_rooms_does_not_raise_the_score(scene, tmp_path):
    c, x0, y0 = seen(true_grid(scene))
    whole = run(scene, save(tmp_path, c, 0.05, x0, y0))
    half = [[UNKNOWN if (j + 0.5) * 0.05 + y0 > 2.0 else v for v in row] for j, row in enumerate(c)]
    r = run(scene, save(tmp_path, half, 0.05, x0, y0, name="half"))
    assert r["completeness"]["found"] > 0.95 and r["completeness"]["explored"] < 0.8
    assert r["score"] < whole["score"] - 0.1


def test_a_thinner_wall_collider_leaves_no_floor_behind_it(scene, tmp_path, monkeypatch):
    from agentic_sim_world_gen.service import isaac

    outer = []

    def colliders(usd, g, band, out, stem, timeout_s, exact):
        surf = set(se.surfaces(g))  # only the inner cells of the walls
        outer.extend(c for c, who in g.owner.items() if who.startswith("wall:") and c not in surf)
        occ = [j * g.nx + i for j in range(g.ny) for i in range(g.nx) if g.cells[j][i] == OCCUPIED and (i, j) not in outer]
        return {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": occ}, {}

    monkeypatch.setattr(isaac, "_collider_map", colliders)
    (scene / "scene.usda").write_text("#usda 1.0\n")
    c, x0, y0 = seen(true_grid(scene))
    r = run(scene, save(tmp_path, c, 0.05, x0, y0), isaac=True)
    assert outer and r["completeness"]["explored"] == 1.0 and r["score"] > 0.99


def test_a_wall_collider_set_back_from_the_room_is_still_a_surface(scene, tmp_path, monkeypatch):
    from agentic_sim_world_gen.service import isaac

    inner = []

    def colliders(usd, g, band, out, stem, timeout_s, exact):
        inner.extend(c for c in se.surfaces(g) if g.owner.get(c, "").startswith("wall:"))
        occ = [j * g.nx + i for j in range(g.ny) for i in range(g.nx) if g.cells[j][i] == OCCUPIED and (i, j) not in inner]
        return {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": occ}, {}

    monkeypatch.setattr(isaac, "_collider_map", colliders)
    (scene / "scene.usda").write_text("#usda 1.0\n")
    c, x0, y0 = seen(true_grid(scene))
    r = run(scene, save(tmp_path, c, 0.05, x0, y0), isaac=True)
    truth, _ = se.load_map(scene / "nav" / "slam_truth.yaml")
    assert sum(truth.cells[j][i] == FREE for i, j in inner) > 0.9 * len(inner) > 0  # floor up to the collider
    assert r["score"] > 0.99


def test_the_gap_behind_furniture_does_not_open_along_the_wall(tmp_path, monkeypatch):
    from agentic_sim_world_gen.service import isaac

    d = make(tmp_path, [{"id": "shelf", "query": "shelf", "layout": {"against_wall": "north"}}])
    gap = []

    def colliders(usd, g, band, out, stem, timeout_s, exact):
        inner = {c for c in se.surfaces(g) if g.owner.get(c, "").startswith("wall:")}
        cells = [c for c, who in g.owner.items() if who == "shelf"]
        back = max(j for _, j in cells)
        # the wall is set back all along (behind the shelf too), and so is the shelf's back in its box
        gap.extend(c for c in cells if c[1] == back)
        near = {(i, back + 1) for i in range(g.nx)}
        occ = [j * g.nx + i for j in range(g.ny) for i in range(g.nx)
               if g.cells[j][i] == OCCUPIED and (i, j) not in inner | near | set(gap)]
        return {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": occ}, {}

    monkeypatch.setattr(isaac, "_collider_map", colliders)
    (d / "scene.usda").write_text("#usda 1.0\n")
    r = service.slam_eval(d, scan_height=0.18, isaac=True)
    assert r["ok"], r
    truth, _ = se.load_map(d / "nav" / "slam_truth.yaml")
    assert gap and all(truth.cells[j][i] != FREE for i, j in gap)


def test_the_inside_of_a_hollow_collider_is_not_floor(scene, tmp_path, monkeypatch):
    from agentic_sim_world_gen.service import isaac

    hollow = []

    def shells(usd, g, band, out, stem, timeout_s, exact):
        assert exact  # triangles, not hulls
        surf = set(se.surfaces(g))
        hollow.extend(c for c, who in g.owner.items() if who == "shelf" and c not in surf)
        occ = [j * g.nx + i for j in range(g.ny) for i in range(g.nx) if g.cells[j][i] == OCCUPIED and (i, j) not in hollow]
        return {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "occupied": occ}, {}

    monkeypatch.setattr(isaac, "_collider_map", shells)
    (scene / "scene.usda").write_text("#usda 1.0\n")
    c, x0, y0 = seen(true_grid(scene))
    r = run(scene, save(tmp_path, c, 0.05, x0, y0), isaac=True)
    assert hollow and r["completeness"]["explored"] == 1.0 and r["free_floor_mapped"] > 0.99
    truth, _ = se.load_map(scene / "nav" / "slam_truth.yaml")
    assert all(truth.cells[j][i] == OCCUPIED for i, j in hollow)
