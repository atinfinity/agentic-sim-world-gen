"""A product whose origin is off its bbox center is stocked so the real shape, not the pivot, sits on the slot."""

import pytest

from agentic_sim_world_gen import service
from agentic_sim_world_gen.assets import shelves as sh
from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.assets.shelves import surfaces_from_boxes
from agentic_sim_world_gen.layout.array import instances

BOXES = [("Base", (-0.45, -0.2, 0.08), (0.45, 0.2, 0.1)), ("Shelf1", (-0.45, -0.2, 0.48), (0.45, 0.2, 0.5))]
H = 0.18


def rec(name, w, d, h, front_deg=None, shelves=None):
    return AssetRecord(
        id=name, source="fake", uri=f"https://example.com/{name}.usd", name=name,
        bbox_min=(-w / 2, -d / 2, 0.0), bbox_max=(w / 2, d / 2, h), up_axis="Z", meters_per_unit=1.0,
        semantic_class=name, license="CC0-1.0", front_deg=front_deg, shelves=shelves,
    )


CATALOG = {"gondola": [rec("gondola", 0.94, 0.44, 1.4, front_deg=270.0, shelves=surfaces_from_boxes(BOXES))],
           "tea": [rec("tea", 0.1, 0.066, H, front_deg=270.0)]}


@pytest.fixture(autouse=True)
def fake():
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    yield
    service.set_provider(None)


def _stock(tmp_path, monkeypatch, origin, wall="north", lay_flat=False):
    monkeypatch.setattr(sh, "scan", lambda uri, cache: {"shelves": [], "hooks": [], "origin": origin})
    fill = {"on": "g", "levels": [1], **({"lay_flat": True} if lay_flat else {})}
    st = service.create_scene({"name": "s", "room": {"width": 6, "depth": 5, "height": 2.7}, "objects": [
        {"id": "g", "query": "gondola", "layout": {"against_wall": wall}},
        {"id": "p", "query": "tea", "fill": fill}]}, tmp_path / "s")
    assert st["issues"] == []
    s = service.load(tmp_path / "s")
    return s, instances(s.obj("p"), s.placements[1].asset)


def _real_center(tmp_path, items, delta):
    """World xy of the real shape's center (pivot-frame point delta + half height) of the first slot after compose."""
    from pxr import Gf, Usd, UsdGeom

    out = service.compose_scene(tmp_path / "s")
    stage = Usd.Stage.Open(out["usd"])
    first = stage.GetPrimAtPath("/World/Objects/p").GetChildren()[0]
    i0 = next(i for i in items if first.GetName().endswith(i.id.split(".", 1)[1]))
    m = UsdGeom.Xformable(first).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
    pt = m.Transform(Gf.Vec3d(delta[0], delta[1], H / 2))
    return (pt[0], pt[1]), i0.position


@pytest.mark.parametrize("wall", ["north", "east"])  # east: a 90 degree turn of the fixture and the product
@pytest.mark.parametrize("lay_flat", [False, True])
def test_corner_origin_puts_the_real_shape_on_the_slot(tmp_path, monkeypatch, wall, lay_flat):
    pytest.importorskip("pxr")
    base_s, base = _stock(tmp_path / "a", monkeypatch, None, wall, lay_flat)
    s, items = _stock(tmp_path / "b", monkeypatch, [0.048, 0.02, 0.0], wall, lay_flat)
    assert s.obj("p").fill.slots != base_s.obj("p").fill.slots
    assert len(items) == len(base)
    shift = {tuple(round(v, 3) for v in i.position) for i in items} != {tuple(round(v, 3) for v in i.position) for i in base}
    assert shift
    # a bbox-centered slot of the original run is where the real shape's center has to be
    (cx, cy), _ = _real_center(tmp_path / "b", items, (0.048, 0.02))
    first = base_s.obj("p").fill.slots[0]
    assert (cx, cy) == pytest.approx((first[1], first[2]), abs=2e-4)


def test_small_gap_changes_nothing(tmp_path, monkeypatch):
    base_s, _ = _stock(tmp_path / "a", monkeypatch, None)
    s, _ = _stock(tmp_path / "b", monkeypatch, [0.007, 0.0, 0.0])
    assert s.obj("p").fill.slots == base_s.obj("p").fill.slots
    assert "origin_delta" not in s.placements[1].candidates[0]


@pytest.mark.parametrize("wall,yaw", [("north", None), ("east", None)])
def test_shift_is_the_origin_gap_turned_by_the_slot_yaw(tmp_path, monkeypatch, wall, yaw):
    import math

    a, _ = _stock(tmp_path / "a", monkeypatch, None, wall)
    b, _ = _stock(tmp_path / "b", monkeypatch, [0.048, 0.0, 0.0], wall)
    (_, x0, y0, yaw0, _), (_, x1, y1, yaw1, _) = a.obj("p").fill.slots[0], b.obj("p").fill.slots[0]
    r = math.radians(yaw1)
    assert yaw0 == yaw1
    assert (x0 - x1, y0 - y1) == pytest.approx((0.048 * math.cos(r), 0.048 * math.sin(r)), abs=2e-4)
    assert abs(yaw1) == pytest.approx({"north": 0.0, "east": 90.0}[wall])


@pytest.mark.parametrize("lay_flat,fixed,called", [(True, False, True), (False, False, False), (True, True, False)])
def test_stock_com_only_for_simulated_lay_flat_unfixed_stock(tmp_path, monkeypatch, lay_flat, fixed, called):
    from agentic_sim_world_gen.usd import compose as cmp

    monkeypatch.setattr(sh, "scan", lambda uri, cache: {"shelves": [], "hooks": [], "origin": None})
    fill = {"on": "g", "levels": [1], "physics": "all", **({"lay_flat": True} if lay_flat else {})}
    st = service.create_scene({"name": "s", "room": {"width": 6, "depth": 5, "height": 2.7}, "objects": [
        {"id": "g", "query": "gondola", "layout": {"against_wall": "north"}},
        {"id": "p", "query": "tea", "fill": fill, **({"fixed": True} if fixed else {})}]}, tmp_path / "s")
    assert st["issues"] == []
    seen = []
    monkeypatch.setattr(cmp, "_stock_com", lambda stage, path, uri: seen.append(path))
    service.compose_scene(tmp_path / "s")
    assert bool(seen) is called
    assert all(p.startswith("/World/Objects/p/") for p in seen)
