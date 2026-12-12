"""SimReady Central provider: search over the shipped index and over a replaced one (no network)."""
import gzip
import json

from agentic_sim_world_gen.assets.providers import simready_central as sc
from agentic_sim_world_gen.assets.providers.base import SizeFilter


def row(name, cls, size, **kw):
    d = {"id": f"simready:o/d/{name}", "source": "simready-central", "uri": f"https://huggingface.co/datasets/o/d/resolve/{'a' * 40}/{name}.usd",
         "name": name, "bbox_min": [-size[0] / 2, -size[1] / 2, 0.0], "bbox_max": [size[0] / 2, size[1] / 2, size[2]],
         "semantic_class": cls, "caption": cls, "tags": cls.split(), "license": "cc-by-4.0", "repo": "o/d", "commit": "a" * 40}
    return {**d, **kw}


def make_index(tmp_path):
    f = tmp_path / "idx.jsonl.gz"
    rows = [row("tall_desk", "desk", (1.4, 0.7, 1.5)), row("low_desk", "desk", (1.4, 0.7, 0.75)), row("oak_chair", "chair", (0.5, 0.5, 0.9))]
    with gzip.open(f, "wt", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    return f


def test_search_a_replaced_index(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX", str(make_index(tmp_path)))
    p = sc.SimReadyCentralProvider()
    assert p.available
    assert {r.name for r in p.search("desk")} == {"tall_desk", "low_desk"}
    assert [r.name for r in p.search("desk", size=SizeFilter(max_z=1.0))] == ["low_desk"]
    assert [r.name for r in p.search("chair", limit=1)] == ["oak_chair"]
    r = p.search("chair")[0]
    assert r.raw["repo"] == "o/d" and r.raw["commit"] == "a" * 40 and r.size_m == (0.5, 0.5, 0.9)


def test_missing_index_is_unavailable(tmp_path):
    p = sc.SimReadyCentralProvider(tmp_path / "none.jsonl.gz")
    assert not p.available and p.search("desk") == []


def test_shipped_index_finds_a_chair():
    recs = sc.SimReadyCentralProvider().search("chair", limit=5)
    assert recs and all(r.source == "simready-central" and r.uri.startswith("https://huggingface.co/") for r in recs)


def test_polygons_estimated_from_usd_bytes(tmp_path, monkeypatch):
    f = tmp_path / "idx.jsonl.gz"
    n = sc.BYTES_PER_FACE
    rows = [
        row("scan", "ball", (0.2, 0.2, 0.2), polygons=None, usd_bytes=n * 1000),
        row("zero", "ball", (0.2, 0.2, 0.2), polygons=None, usd_bytes=0),
        row("none", "ball", (0.2, 0.2, 0.2), polygons=None, usd_bytes=None),
        row("measured", "ball", (0.2, 0.2, 0.2), polygons=7, usd_bytes=n * 1000),
        # a CAD fixture in a text layer: its .usda bytes count at the text rate
        row("cad", "shelf", (1.0, 0.5, 1.8), polygons=None, usd_bytes=n * 1000 + sc.BYTES_PER_FACE_USDA * 2000,
            usda_bytes=sc.BYTES_PER_FACE_USDA * 2000),
    ]
    with gzip.open(f, "wt", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX", str(f))
    sc._load.cache_clear()
    by = {r.name: r for r in sc.SimReadyCentralProvider().records()}
    assert by["scan"].polygons == 1000 and by["scan"].raw["polygons_from"] == "usd_bytes"
    assert by["zero"].polygons is None and by["none"].polygons is None
    assert by["measured"].polygons == 7 and "polygons_from" not in by["measured"].raw
    assert by["cad"].polygons == 3000


def test_estimated_faces_do_not_demote_in_heavy_faces(tmp_path, monkeypatch):
    """heavy_faces trusts measured polygons only: a rack or an oven has CAD-heavy USD bytes."""
    from agentic_sim_world_gen import service

    f = tmp_path / "idx.jsonl.gz"
    rows = [row("rack", "rack", (0.5, 0.5, 0.5), polygons=None, usd_bytes=sc.BYTES_PER_FACE * 3_000_000),
            row("measured", "ball", (0.2, 0.2, 0.2), polygons=3_000_000, usd_bytes=None)]
    with gzip.open(f, "wt", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX", str(f))
    sc._load.cache_clear()
    by = {r.name: r for r in sc.SimReadyCentralProvider().records()}
    assert by["rack"].polygons == 3_000_000 and service.heavy_faces(by["rack"]) is None
    assert service.heavy_faces(by["measured"]) == 3_000_000
