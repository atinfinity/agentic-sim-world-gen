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
