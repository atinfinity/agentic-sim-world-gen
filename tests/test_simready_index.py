"""Invariants of the shipped SimReady Central index (src/agentic_sim_world_gen/data/simready_central.jsonl.gz)."""
from __future__ import annotations

import gzip
import json
import logging
import re
from pathlib import Path

from agentic_sim_world_gen.assets.providers import simready_central
from agentic_sim_world_gen.assets.providers.simready_central import SimReadyCentralProvider

DATA = Path(__file__).resolve().parents[1] / "src" / "agentic_sim_world_gen" / "data"


def _rows() -> list[dict]:
    with gzip.open(DATA / "simready_central.jsonl.gz", "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def test_index_rows_and_ids():
    rows = _rows()
    assert len(rows) >= 4500
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids))
    assert all(r["source"] == "simready-central" and r["id"].startswith("simready:") for r in rows)


def test_every_row_has_license_and_pinned_uri():
    for r in _rows():
        assert r["license"], r["id"]
        assert re.match(r"^https://huggingface\.co/datasets/[^/]+/[^/]+/resolve/[0-9a-f]{40}/", r["uri"]), r["id"]
        assert r["commit"] in r["uri"] and len(r["commit"]) == 40


def test_bbox_is_mostly_non_zero_and_recorded():
    rows = _rows()
    nz = sum(1 for r in rows if any(b > a for a, b in zip(r["bbox_min"], r["bbox_max"])))
    assert nz / len(rows) >= 0.95
    meta = json.loads((DATA / "simready_central.meta.json").read_text())
    assert meta["rows"] == len(rows) and meta["bbox_from"]
    assert sum(meta["bbox_from"].values()) == len(rows)


def test_usd_bytes_give_heavy_scans_a_face_estimate():
    """the racket and the football scan are far over STOCK_FACES_MAX, a light soccer ball is far under."""
    from agentic_sim_world_gen import service
    from agentic_sim_world_gen.scene import decor

    rows = _rows()
    assert sum(1 for r in rows if r.get("usd_bytes") is None) <= len(rows) // 20
    by = {r.name: r for r in SimReadyCentralProvider().records()}
    for name in ("table_tennis_racket_3BBQBK5EWT", "football_2KG2ZPDKL5"):
        assert by[name].polygons > decor.STOCK_FACES_MAX, name
    assert by["black_and_gold_soccer_ball"].polygons < decor.STOCK_FACES_MAX
    # the estimate counts for the stock and draw guards, not for heavy_faces: shelves, racks and ovens stay where they are
    assert service.heavy_faces(by["table_tennis_racket_3BBQBK5EWT"]) is None
    assert not [r.name for r in by.values() if service.heavy_faces(r)]


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.name == simready_central.log.name and r.levelno == logging.WARNING]


def test_missing_index_warns_once_per_path_and_gives_no_candidates(monkeypatch, tmp_path, caplog):
    simready_central._warned.clear()
    bad = tmp_path / "typo.jsonl.gz"
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX", str(bad))
    with caplog.at_level(logging.WARNING, logger=simready_central.log.name):
        p = SimReadyCentralProvider()
        assert p.records() == () and p.search("chair") == [] and SimReadyCentralProvider().records() == ()
    msgs = _warnings(caplog)
    assert len(msgs) == 1 and "AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX" in msgs[0] and str(bad) in msgs[0]
    caplog.clear()
    other = tmp_path / "other.jsonl.gz"  # another path warns again
    with caplog.at_level(logging.WARNING, logger=simready_central.log.name):
        assert SimReadyCentralProvider(other).records() == ()
    assert len(_warnings(caplog)) == 1 and "AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX" not in _warnings(caplog)[0]


def test_bundled_index_missing_says_so_and_a_present_index_is_silent(monkeypatch, tmp_path, caplog):
    simready_central._warned.clear()
    monkeypatch.delenv("AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX", raising=False)
    monkeypatch.setattr(simready_central, "DATA", tmp_path)  # no simready_central.jsonl.gz there
    with caplog.at_level(logging.WARNING, logger=simready_central.log.name):
        assert SimReadyCentralProvider().records() == ()
    msgs = _warnings(caplog)
    assert len(msgs) == 1 and "installation is incomplete" in msgs[0] and "AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX" not in msgs[0]
    caplog.clear()
    monkeypatch.undo()
    with caplog.at_level(logging.WARNING, logger=simready_central.log.name):
        assert len(SimReadyCentralProvider().records()) >= 4500
    assert _warnings(caplog) == []


def test_relative_env_path_still_names_the_variable(monkeypatch, tmp_path, caplog):
    simready_central._warned.clear()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX", "./typo.jsonl.gz")
    with caplog.at_level(logging.WARNING, logger=simready_central.log.name):
        assert simready_central.SimReadyCentralProvider().records() == ()
    msgs = _warnings(caplog)
    assert len(msgs) == 1 and "AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX" in msgs[0]
