"""Searches sent at once."""

import threading
import time

import pytest

from agentic_sim_world_gen import service
from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.scene.spec import ObjectSpec


class Slow:
    name = "slow"

    def __init__(self, fail=()):
        self.calls, self.threads, self.fail = [], set(), set(fail)

    def search(self, query, *, limit=10, size=None):
        self.calls.append(query)
        self.threads.add(threading.get_ident())
        time.sleep(0.05)
        if query in self.fail:
            raise RuntimeError("down")
        w = query.split()[-1]
        return [AssetRecord(id=f"{query}-{i}", source="t", uri=f"/a/{w}_{i}.usd", name=f"{w}_{i}.usd", bbox_min=(0, 0, 0),
                            bbox_max=(1, 1, 1), semantic_class=w, caption=f"A {w}") for i in range(3)]


OBJS = [ObjectSpec(id=f"o{i}", query=q, alt_queries=[f"big {q}", f"small {q}"])
        for i, q in enumerate(["desk", "chair", "sofa", "lamp", "desk"])]


def test_searches_of_a_call_go_out_at_once(monkeypatch):
    p = Slow()
    monkeypatch.setattr(service, "get_provider", lambda: p)
    plain = [service._find_candidates(o, 4) for o in OBJS]
    assert len(p.calls) == 15 and len(p.threads) == 1
    p.calls.clear()
    t0 = time.monotonic()
    with service._searching(OBJS, 4):
        fast = [service._find_candidates(o, 4) for o in OBJS]
        took = time.monotonic() - t0
    assert fast == plain
    assert sorted(p.calls) == sorted({q for o in OBJS for q in [o.query, *o.alt_queries]})  # 12: each question once
    assert len(p.threads) > 2 and took < 12 * 0.05
    assert service._FOUND.get() is None
    p.calls.clear()
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_SEARCH_WORKERS", "1")
    with service._searching(OBJS, 4):
        assert [service._find_candidates(o, 4) for o in OBJS] == plain
    assert len(p.calls) == 15  # one after another, as before


def test_a_search_that_fails_ahead_fails_where_it_is_used(monkeypatch):
    p = Slow(fail={"big sofa"})
    monkeypatch.setattr(service, "get_provider", lambda: p)
    with service._searching(OBJS, 4):
        assert service._find_candidates(OBJS[0], 4)
        with pytest.raises(RuntimeError):
            service._find_candidates(OBJS[2], 4)
