"""The searches and kinds that missed after the move to the official SimReady index (#128).

scripts/search_eval/data/simready_gaps.json records each one as fixed (an asset of the right kind is in the top 5)
or absent (the official index has none). The shipped data only (no network), the user's cards and preferences off.
"""

import json
import re
from pathlib import Path

import pytest

from agentic_sim_world_gen import service
from agentic_sim_world_gen.assets import cards
from agentic_sim_world_gen.assets.providers.simready_central import SimReadyCentralProvider
from agentic_sim_world_gen.scene.spec import ObjectSpec

ROOT = Path(__file__).resolve().parents[1]
GAPS = json.loads((ROOT / "scripts/search_eval/data/simready_gaps.json").read_text(encoding="utf-8"))
ENTRIES = [("search", e) for e in GAPS["searches"]] + [("kind", e) for e in GAPS["kinds"]]
FIXED = [e for _, e in ENTRIES if e["status"] == "fixed"]
ABSENT = [e for _, e in ENTRIES if e["status"] == "absent"]
TOP = 5
SOURCES = {"isaac", "polyhaven", "generic"}


@pytest.fixture(autouse=True)
def shipped(tmp_path, monkeypatch):
    for v in ("AGENTIC_SIM_WORLD_GEN_ASSET_CARDS", "AGENTIC_SIM_WORLD_GEN_SOURCES", "AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX", "AGENTIC_SIM_WORLD_GEN_ISAAC_INDEX",
              "AGENTIC_SIM_WORLD_GEN_POLYHAVEN_INDEX", "AGENTIC_SIM_WORLD_GEN_ARCHVIS_INDEX", "AGENTIC_SIM_WORLD_GEN_KIND_TABLE"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(service, "_provider", None)
    cards._load.cache_clear()
    yield
    monkeypatch.setattr(service, "_provider", None)


def test_gaps_file_lists_4_searches_and_26_kinds():
    assert len(GAPS["searches"]) == 4 and len(GAPS["kinds"]) == 26
    for _, e in ENTRIES:
        assert e["status"] in ("fixed", "absent"), e["query"]
        assert e["filled_by"] is None or (e["filled_by"] and set(e["filled_by"]) <= SOURCES), e["query"]
        assert e["note"] and re.compile(e["match"]), e["query"]
    assert [e["query"] for e in GAPS["searches"]] == [
        "sedan", "glass partition", "ceiling cassette air conditioner", "ceiling air diffuser"]
    assert [e["query"] for e in GAPS["searches"] if e["status"] == "fixed"] == []
    assert [e["query"] for e in GAPS["kinds"] if e["status"] == "fixed"] == [
        "nightstand", "cushion", "blackboard", "bento", "pillow", "pylon", "showcase", "sofa pillow",
        "throw pillow"]
    assert len([e for e in GAPS["kinds"] if e["status"] == "absent"]) == 17


@pytest.mark.parametrize("entry", FIXED, ids=[e["query"] for e in FIXED])
def test_fixed_has_an_asset_of_the_right_kind_in_the_top_5(entry):
    spec = ObjectSpec(id="x", query=entry["query"], alt_queries=entry.get("alt_queries", []))
    found = service._find_candidates(spec, TOP)[:TOP]
    pat = re.compile(entry["match"], re.IGNORECASE)
    assert any(pat.search(f"{c['name']} {c['uri']}") for c in found), [c["name"] for c in found]


@pytest.mark.parametrize("entry", ABSENT, ids=[e["query"] for e in ABSENT])
def test_absent_has_no_asset_of_the_right_kind_in_the_index(entry):
    pat = re.compile(entry["match"], re.IGNORECASE)
    recs = SimReadyCentralProvider().records()
    assert recs
    hits = [r.name for r in recs if pat.search(" ".join([r.name, r.caption or "", *r.tags]))]
    assert hits == [], "an asset of this kind is now in the official index: mark it fixed"


EXAMPLES = sorted((ROOT / "examples").glob("*.json"))
def _searches(path):
    seen = {}
    for o in json.loads(path.read_text(encoding="utf-8")).get("objects", []):
        seen.setdefault((o["query"], tuple(o.get("alt_queries") or [])), o["query"])
    return list(seen)
def test_examples_have_over_300_distinct_searches():
    assert len({s for f in EXAMPLES for s in _searches(f)}) > 300
@pytest.mark.parametrize("path", EXAMPLES, ids=[f.stem for f in EXAMPLES])
def test_every_example_search_finds_a_candidate_offline(path):
    empty = [(q, alt) for q, alt in _searches(path)
             if not service._find_candidates(ObjectSpec(id="x", query=q, alt_queries=list(alt)), TOP)]
    assert empty == []
