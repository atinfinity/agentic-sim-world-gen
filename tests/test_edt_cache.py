"""widths.edt keeps its last results: the same values, a copy each time."""

import random

from agentic_sim_world_gen.layout import widths


def test_kept_results_are_the_computed_ones_and_copies():
    rnd = random.Random(1)
    widths._edt_kept.clear()
    grids = [[[rnd.random() < 0.1 for _ in range(rnd.randint(1, 12))] for _ in range(rnd.randint(1, 12))]
             for _ in range(5)]
    grids = [[r[:len(g[0])] + [False] * (len(g[0]) - len(r)) for r in g] for g in grids]  # rectangular
    first = [widths.edt(g) for g in grids]
    for g, f in zip(grids, first):
        again = widths.edt([r[:] for r in g])
        assert again == f == widths._edt(g)
        again[0][0] = -1.0  # changing a result changes no later one
        assert widths.edt(g)[0][0] != -1.0


def test_keeps_at_most_edt_kept_cells_most_recent_first(monkeypatch):
    widths._edt_kept.clear()
    monkeypatch.setattr(widths, "EDT_KEPT_CELLS", 10)
    hot = [[True, False]]
    widths.edt(hot)
    for k in range(3, 7):
        widths.edt(hot)  # used again: stays
        widths.edt([[True] + [False] * (k - 1)])
    assert sum(len(v) * len(v[0]) for v in widths._edt_kept.values()) <= 10
    assert (2, b"\x01\x00") in widths._edt_kept
    widths.edt([[False] * 11])  # larger than all that is kept: not kept
    assert (11, bytes(11)) not in widths._edt_kept
    assert widths.edt(hot) == [[0.0, 1.0]]


def test_same_cells_other_width_are_apart():
    widths._edt_kept.clear()
    a = [[True, False, False], [False, False, False]]
    b = [[True, False], [False, False], [False, False]]
    c = [[True, False, False, False, False, False]]
    for g in (a, b, c):
        assert widths.edt(g) == widths._edt(g)
    assert len(widths._edt_kept) == 3
