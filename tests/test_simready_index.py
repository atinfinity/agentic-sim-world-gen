"""Invariants of the shipped SimReady Central index (src/agentic_sim_world_gen/data/simready_central.jsonl.gz)."""
from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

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
