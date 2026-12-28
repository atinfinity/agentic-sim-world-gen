"""NVIDIA's Omniverse ArchVis assets as a source: the shipped index, their place behind the other sources, and
the box collider that render models get. No network."""

import gzip
import json

import pytest

from agentic_sim_world_gen import license as lic
from agentic_sim_world_gen import origin, service
from agentic_sim_world_gen.assets import shelves
from agentic_sim_world_gen.assets.providers.archvis import ArchVisProvider
from agentic_sim_world_gen.assets.record import wants_box_collider
from agentic_sim_world_gen.layout.frame import asset_front_deg

S3 = "https://omniverse-content-production.s3-us-west-2.amazonaws.com/Assets/ArchVis/"


@pytest.fixture(scope="module")
def records():
    return ArchVisProvider().records()


def test_the_shipped_index(records):
    assert len(records) > 600 and len({r.id for r in records}) == len(records)
    for r in records:
        assert r.uri.startswith(S3) and " " not in r.uri and " " not in r.thumbnail_url, r.id
        assert r.id.startswith("archvis:") and r.source == "archvis" and r.license == "NVIDIA-Omniverse-ArchVis"
        assert all(v > 0 for v in r.size_m), r.id
        assert max(r.size_m) < 20, r.id  # no building or stage: objects only
        assert r.polygons, r.id


def test_the_index_file_can_be_replaced(tmp_path, monkeypatch, records):
    p = tmp_path / "a.jsonl.gz"
    with gzip.open(p, "wt") as f:
        f.write(json.dumps({"id": "archvis:X/stool.usd", "source": "archvis", "uri": S3 + "X/stool.usd",
                            "name": "stool.usd", "bbox_min": [0, 0, 0], "bbox_max": [40, 40, 70], "up_axis": "Z",
                            "meters_per_unit": 0.01, "tags": ["stool"], "license": "NVIDIA-Omniverse-ArchVis"}) + "\n")
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_ARCHVIS_INDEX", str(p))
    (r,) = ArchVisProvider().search("stool")
    assert r.size_m == pytest.approx((0.4, 0.4, 0.7))
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_ARCHVIS_INDEX", str(tmp_path / "none"))
    assert not ArchVisProvider().available and ArchVisProvider().search("stool") == []


def test_render_models_get_a_box_collider(records):
    """No file has a collider or a rigid body: without the box a robot would drive through them."""
    for r in records:
        assert r.has_physics is False and wants_box_collider("auto", r) and not wants_box_collider("none", r), r.id


def test_nothing_is_stocked_on_their_shelves(records, tmp_path):
    """Stock on the boards would sit inside the box collider. Answered without fetching the file."""
    shelf = next(r for r in records if "/Bookshelves/" in r.uri)
    assert shelves.scan(shelf.uri, tmp_path) == {"shelves": [], "hooks": [], "origin": None}


def test_stock_is_not_fetched_to_look_for_bodies(records, monkeypatch):
    from agentic_sim_world_gen.usd import compose, reset_parts

    for name in ("scan_sdf", "scan_merge", "scan_one_body", "scan_com"):
        monkeypatch.setattr(reset_parts, name, lambda *a: pytest.fail("looked into the file"))
    uri = next(r for r in records if "/Kitchen/" in r.uri).uri
    assert compose._stock_sdf(uri) == compose._stock_merge(uri) == compose._stock_one_body(uri) == []
    compose._stock_com(None, "/World/x", uri)


def test_a_poster_is_found_by_that_word():
    best = ArchVisProvider().search("poster")[0]
    assert "poster" in best.tags and "Poster" in best.name


def test_searched_after_the_other_defaults(monkeypatch):
    monkeypatch.delenv("AGENTIC_SIM_WORLD_GEN_SOURCES", raising=False)
    assert service.source_names()[-1] == "archvis"


def test_origin_and_license(records):
    r = records[0]
    o = origin.origin(r.uri, r.source, r.id)
    assert o["from"] == "NVIDIA Omniverse ArchVis assets" and o["url"] == r.uri and not o["pinned"]
    assert o["path"] == r.id.removeprefix("archvis:")
    name, credit, note = lic.KNOWN[lic.normalize(r.license)]
    assert "ArchVis" in name and not credit and "redistributing" in note


@pytest.mark.parametrize("name, deg", [
    ("Appleseed_Sofa", 270), ("WaitingBench", 270), ("Costello", 270), ("Chair_Desk", 0), ("Huntliegh", 0),
    ("RackLongEmpty_A1", 0), ("fridge", 90), ("Moline", 90), ("Dutchtown_Sofa", 180), ("bar_stool", 90),
    ("MapleBarStool", 270), ("ArcFloorLamp", 180), ("WallSconce", 270)])
def test_the_front_is_in_the_index(records, name, deg):
    """Read from views of the four sides: the default +X would stand most sofas at right angles to the wall."""
    (r,) = (r for r in records if r.name == f"{name}.usd")
    assert asset_front_deg(r) == deg
