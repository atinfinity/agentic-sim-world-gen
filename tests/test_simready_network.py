"""A shipped SimReady index uri really serves a USD (#131). Hits Hugging Face: run with `pytest -m network`."""

from __future__ import annotations

import pytest
import requests

from agentic_sim_world_gen.assets.providers.simready_central import SimReadyCentralProvider

pytestmark = pytest.mark.network

CHAIR_ID = "simready:ForgeCAD/simready-assets/dining_chair"


def test_dining_chair_root_usd_is_fetchable_with_a_range_request():
    rec = next(r for r in SimReadyCentralProvider().records() if r.id == CHAIR_ID)
    r = requests.get(rec.uri, headers={"Range": "bytes=0-63"}, timeout=60)
    assert r.status_code in (200, 206), (rec.uri, r.status_code)
    assert r.content.startswith((b"#usda", b"PXR-USDC")), r.content[:16]
