"""photo_fit speed-ups (the cached axes, the sparse normal matrix, the memoised photo blocks) change no float."""

import json
import math
import random
from pathlib import Path

from agentic_sim_world_gen import photo_fit as pf

REQ = json.loads((Path(__file__).parent / "fixtures" / "photo_fit_three_photos.json").read_text())


def dense(cols, w=None):
    n = len(cols)
    return [[sum(a * b * (1.0 if w is None else c) for a, b, c in zip(cols[i], cols[j], w or cols[i]))
             for j in range(n)] for i in range(n)]


def test_gram_is_the_dense_sums():
    rnd = random.Random(7)
    for _ in range(20):
        m = rnd.randint(1, 30)
        cols = [[rnd.uniform(-3, 3) if rnd.random() < 0.3 else rnd.choice((0.0, -0.0)) for _ in range(m)]
                for _ in range(rnd.randint(1, 8))]
        w = [rnd.uniform(0.1, 2) for _ in range(m)]
        assert pf._gram(cols) == dense(cols)
        assert pf._gram(cols, w) == dense(cols, w)


def test_gram_nan_spreads_like_the_dense_sums():
    cols = [[1.0, 0.0], [0.0, math.inf]]  # inf where column 0 is zero: 0 * inf = nan in the full sum
    g = pf._gram(cols)
    assert math.isnan(g[0][1]) and math.isnan(g[1][0])


def test_same_float():
    assert pf._same(1.5, 1.5) and pf._same(0.0, 0.0)
    assert not pf._same(0.0, -0.0) and not pf._same(math.nan, math.nan) and not pf._same(1.0, 1.0 + 1e-15)


def test_memo_reuses_and_recomputes():
    m = pf._Model(pf.FitRequest.model_validate(REQ))
    calls = []

    def compute(p):
        calls.append(1)
        return [p["width"] * 2]

    p = dict(zip(m.names, m.init))
    assert m._memo("k", p, compute) == [p["width"] * 2] and len(calls) == 1
    other = next(n for n in m.names if n != "width")
    assert m._memo("k", {**p, other: p[other] + 1}, compute) == [p["width"] * 2] and len(calls) == 1  # reused
    assert m._memo("k", {**p, "width": p["width"] + 1}, compute) == [(p["width"] + 1) * 2] and len(calls) == 2


def test_memo_compares_zero_and_nan_one_by_one():
    m = pf._Model(pf.FitRequest.model_validate(REQ))
    calls = []

    def compute(p):
        calls.append(1)
        return [math.copysign(1.0, p["width"])]

    p = dict(zip(m.names, m.init))
    for w, again, n in ((0.0, -0.0, 2), (-0.0, -0.0, 1), (math.nan, math.nan, 2), (2.5, 2.5, 1), (2.5, -2.5, 2)):
        calls.clear()
        m._cache.pop("z", None)
        m._memo("z", {**p, "width": w}, compute)
        assert m._memo("z", {**p, "width": again}, compute) == [math.copysign(1.0, again)]
        assert len(calls) == n, (w, again)


def test_residuals_with_the_memo_are_the_fresh_ones():
    req = pf.FitRequest.model_validate(REQ)
    m = pf._Model(req)
    x = list(m.init)
    m.residuals(x)  # fills the memo
    for i in range(len(x)):  # move one unknown at a time, as a Jacobian column does
        xi = x[:]
        xi[i] += 1e-3
        assert m.residuals(xi, detail=True) == pf._Model(req).residuals(xi, detail=True)


def test_a_hit_marks_what_the_computation_marks():
    m = pf._Model(pf.FitRequest.model_validate(REQ))
    x = list(m.init)
    m.residuals(x)
    used = set(m.used)
    m.used.clear()
    m.residuals(x)  # every block from the memo
    assert m.used == used


def test_reads_only_by_key():
    r = pf._Reads({"a": 1.0})
    assert r["a"] == 1.0 and list(r.read) == ["a"]
    for f in (lambda: r.get("a"), lambda: "a" in r, lambda: dict(r)):
        try:
            f()
        except (AttributeError, TypeError):
            continue
        raise AssertionError("read without being remembered")


def test_axes_keep_the_sign_of_a_zero():
    assert pf._axes(30.0, -0.0, 5.0) == pf._axes_of(30.0, -0.0, 5.0)
    assert str(pf._axes(30.0, 0.0, 5.0)) == str(pf._axes_of(30.0, 0.0, 5.0))
    assert str(pf._axes(30.0, -0.0, 5.0)) == str(pf._axes_of(30.0, -0.0, 5.0))


def test_the_fixture_has_depth_rows():
    s = REQ["photos"]["s"]
    assert s["surfaces"] and all("depth" in o for o in s["points"] + s["lines"] + s["surfaces"])


def test_fit_is_the_same_without_the_speed_ups(monkeypatch):
    """The whole fit gives the very same output with the plain axes, the dense sums and no memo."""
    fast = json.dumps(pf.fit(json.loads(json.dumps(REQ))), sort_keys=True)
    monkeypatch.setattr(pf, "_axes", pf._axes_of)
    monkeypatch.setattr(pf, "_gram", dense)
    monkeypatch.setattr(pf._Model, "_memo", lambda self, key, p, compute: compute(p))
    monkeypatch.setattr(pf, "_SPARSE_JTR", False)
    slow = json.dumps(pf.fit(json.loads(json.dumps(REQ))), sort_keys=True)
    assert fast == slow
