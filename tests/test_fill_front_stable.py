"""A thin product on a shelf with no recorded front keeps its front however many times it is solved
(no network)."""

import pytest

from agentic_sim_world_gen import service
from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.assets.shelves import surfaces_from_boxes
from agentic_sim_world_gen.layout import frame
from agentic_sim_world_gen.layout.solver import solve
from agentic_sim_world_gen.scene.spec import ObjectSpec

BOXES = [
    ("Base", (-0.45, -0.2, 0.08), (0.45, 0.2, 0.1)),
    ("Shelf1", (-0.45, -0.2, 0.48), (0.45, 0.2, 0.5)),
    ("Back", (-0.45, 0.2, 0.0), (0.45, 0.22, 1.4)),
]


def rec(name, w, d, h, front_deg=None, shelves=None):
    return AssetRecord(
        id=name, source="fake", uri=f"https://example.com/{name}.usd", name=name,
        bbox_min=(-w / 2, -d / 2, 0.0), bbox_max=(w / 2, d / 2, h), up_axis="Z", meters_per_unit=1.0,
        semantic_class=name, license="CC0-1.0", front_deg=front_deg, shelves=shelves,
    )


# Palatial D00747: a pasta pack 0.248 x 0.019 x 0.014 m, thin along Y, no front recorded
PACK = rec("pack", 0.248, 0.019, 0.014)
CATALOG = {"gondola": [rec("gondola", 0.94, 0.44, 1.4, front_deg=270.0, shelves=surfaces_from_boxes(BOXES))],
           "pack": [PACK]}


@pytest.fixture(autouse=True)
def fake():
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    yield
    service.set_provider(None)


def test_fill_is_not_hung_at_any_z():
    for z in (0.0, 0.6719):
        o = ObjectSpec(id="p", query="pack", z=z, fill={"on": "g"})
        assert frame.front_local_deg(PACK, o) == frame.DEFAULT_FRONT_DEG
    moved = ObjectSpec(id="p", query="pack", z=1.5)  # left on a wall by hand: still hung
    assert frame.front_local_deg(PACK, moved) == frame.FLAT_FRONT_DEG


def test_solving_again_keeps_the_slots(tmp_path):
    service.create_scene({"name": "s", "room": {"width": 6, "depth": 5, "height": 2.7}, "objects": [
        {"id": "g", "query": "gondola", "layout": {"against_wall": "north"}},
        {"id": "p", "query": "pack", "fill": {"on": "g", "levels": [1]}},
    ]}, tmp_path / "s")
    s = service.load(tmp_path / "s")
    first = list(s.obj("p").fill.slots)
    assert first and s.obj("p").z > 0.05
    for _ in range(2):
        solve(s)
        assert s.obj("p").fill.slots == first
