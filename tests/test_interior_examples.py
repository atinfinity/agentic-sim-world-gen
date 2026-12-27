"""The interior-finish examples: office_interior.json and washoku.json."""

import itertools
import json
from pathlib import Path

import pytest

from agentic_sim_world_gen.scene.looks import LIGHTING, fixture_grid
from agentic_sim_world_gen.scene.spec import SceneSpec

EXAMPLES = Path(__file__).parent.parent / "examples"
CEILING = {"ceiling cassette air conditioner", "ceiling air diffuser", "sprinkler head", "smoke detector",
           "emergency light", "ceiling access hatch"}
# half the footprint of the ceiling equipment plus a little room, against the light points
CLEAR = {"ceiling cassette air conditioner": 0.6, "ceiling air diffuser": 0.3, "ceiling access hatch": 0.3}


def _spec(name):
    return SceneSpec.model_validate(json.loads((EXAMPLES / name).read_text()))


@pytest.mark.parametrize("name", ["office_interior.json", "washoku.json"])
def test_ceiling_equipment_between_the_lights(name):
    spec = _spec(name)
    room = spec.room
    lights = fixture_grid(room.width, room.depth, LIGHTING[room.lighting]["spacing"])
    found = set()
    for o in spec.objects:
        if o.query not in CEILING:
            continue
        found.add(o.query)
        assert o.layout and o.layout.ceiling, o.id  # z = room height - asset height
        x, y = o.position
        near = min(((x - lx) ** 2 + (y - ly) ** 2) ** 0.5 for lx, ly in lights)
        assert near >= CLEAR.get(o.query, 0.15), (o.id, near)
    assert found == CEILING


@pytest.mark.parametrize("name", ["office_interior.json", "washoku.json"])
def test_wall_pieces(name):
    spec = _spec(name)
    for o in spec.objects:
        if o.query in ("wood slat wall panel", "pegboard wall panel"):
            assert o.layout.against_wall and o.layout.gap == 0.0, o.id  # flush with the wall
        if o.query in ("tile backsplash", "emergency exit sign"):
            assert o.layout is None and o.z and o.z > 0.5, o.id  # hung on the wall at a height
    sign = next(o for o in spec.objects if o.query == "emergency exit sign")
    door = next(x for x in spec.room.openings if x.kind == "door")
    assert door.wall == "south" and abs(sign.position[0] - door.offset) < 0.01  # above the entrance


def test_office_interior():
    spec = _spec("office_interior.json")
    assert spec.room.place == "office"
    q = [o.query for o in spec.objects]
    assert q.count("glass partition") == 5 and q.count("glass partition door") == 1
    assert q.count("office partition panel") == 4 and q.count("desk") == 8
    rack = next(o for o in spec.objects if o.id == "rack")
    assert rack.layout.on == "raised0"  # the rack stands on the raised floor



def test_washoku():
    spec = _spec("washoku.json")
    assert spec.room.place == "restaurant"
    by_id = {o.id: o for o in spec.objects}
    for k in (1, 2, 3):  # a low table and two cushions on each raised tatami platform
        assert by_id[f"zataku{k}"].layout.on == f"koagari{k}"
        assert by_id[f"zabuton{k}w"].layout.on == by_id[f"zabuton{k}e"].layout.on == f"koagari{k}"
    assert by_id["tsuitate1"].layout.on == "koagari1" and by_id["genkan_step"].query == "entrance step"
    assert sum(o.query == "tatami mat" for o in spec.objects) == 4
    assert by_id["zataku4"].layout.on == "tatami0"


def test_konbini_shelves_are_sized_to_stand_back_to_back():
    """The gondola rows are pinned at a fixed pitch: a shelf deeper than that overlaps its neighbour."""
    spec = _spec("konbini.json")
    objs = {o.id: o for o in spec.objects}
    rows = sorted((o for o in spec.objects if o.id.startswith("gondola_")), key=lambda o: o.position[0])
    assert len(rows) == 4
    for o in rows:
        assert o.max_size and o.max_size[1] <= 0.55, o.id  # a shop shelf, not a file cabinet
        assert o.yaw_deg in (0, 180), o.id  # facing along x: the array runs along y, the rows stand side by side
    for a, b in itertools.pairwise(rows):
        gap = b.position[0] - a.position[0]
        if gap < 1.0:  # back to back: the deepest shelf that passes the size filter must still fit in the pitch
            assert gap >= a.max_size[1] + 0.01 and gap >= b.max_size[1] + 0.01, (a.id, b.id, gap)
        else:  # an aisle of at least 0.9 m between the deepest shelves
            assert gap - (a.max_size[1] + b.max_size[1]) / 2 >= 0.9, (a.id, b.id, gap)
    assert objs["hot_case"].max_size and objs["hot_case"].max_size[2] < 1.3  # not the 2 m locker
    for i in ("freezer", "hot_case", "fryer", "register"):
        assert objs[i].fixed is True, i
    assert all(objs[i].fixed is None for i in ("gondola_food", "cooler", "deli"))  # fill targets are fixed by default


def test_konbini_thin_products_lie_flat_and_wall_pieces_hang():
    """Thin products tip over standing: lay them on their back. Wall pieces hang by layout.wall_height, not fixed."""
    spec = _spec("konbini.json")
    objs = {o.id: o for o in spec.objects}
    for i in ("candy", "ramen5"):
        assert objs[i].fill.lay_flat is True, i
    for i in ("exit_sign", "hours_sign", "camera_sign", "window_poster", "poster", "poster_2"):
        o = objs[i]
        assert o.layout and o.layout.against_wall and o.layout.wall_height, i
        assert not o.fixed, i
    assert "basket_stand" not in objs and objs["basket"].layout.on is None  # the basket stands on the floor
    assert "corn_soup" not in objs  # the hot case has no usable shelf


@pytest.mark.parametrize("name", ["hundred_yen_shop.json", "drugstore.json", "konbini_site.json"])
def test_shop_baskets_stand_on_the_floor(name):
    """the catalogue has no basket stand; the search gave a 12 cm spray gun holder and the basket fell off it."""
    objs = {o.id: o for o in _spec(name).objects}
    assert "basket_stand" not in objs and objs["basket"].layout.against_wall == "south"


def test_konbini_pasta_packs_lie_across_the_board():
    """The pasta packs (Palatial D00747, 25 cm long) stood front to back slid apart in the check (156 of 194):
    turned a quarter, they lie along the board, 2 rows deep, and stay put."""
    o = {o.id: o for o in _spec("konbini.json").objects}["cupnoodle"]
    assert o.front_offset_deg == -90.0
