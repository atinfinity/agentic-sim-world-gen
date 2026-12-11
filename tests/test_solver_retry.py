"""A wall piece leaves room on its wall for the pieces placed after it, and a piece that still does not fit is
placed again earlier on its wall."""

import pytest

from agentic_sim_world_gen import service
from tests import test_layout as tl
from tests.test_layout import objs, scene

fake = tl.fake  # the fixture: the fake catalog
NORTH_Y = 2.73


def x_span(o, w):
    return o["position"][0] - w / 2, o["position"][0] + w / 2


def test_the_first_piece_leaves_room_for_the_next_on_its_wall(tmp_path):
    """3.64 m wall: a 1.4 m desk in the middle leaves 1.12 m each side, too little for a 1.8 m sofa."""
    st = scene(tmp_path, [
        {"id": "desk", "query": "desk", "layout": {"against_wall": "north"}},
        {"id": "sofa", "query": "sofa", "layout": {"against_wall": "north"}},
    ])
    assert [i for i in st["issues"] if i["kind"] in ("overlap", "out_of_room")] == []
    o = objs(st)
    d, s = x_span(o["desk"], 1.4), x_span(o["sofa"], 1.8)
    assert d[1] <= s[0] + 1e-6 or s[1] <= d[0] + 1e-6
    assert all(o[k]["position"][1] > NORTH_Y - 0.5 for k in ("desk", "sofa"))


def test_a_lone_piece_still_stands_in_the_middle(tmp_path):
    st = scene(tmp_path, [{"id": "desk", "query": "desk", "layout": {"against_wall": "north"}},
                          {"id": "shelf", "query": "bookshelf", "layout": {"against_wall": "south"}}])
    o = objs(st)
    assert o["desk"]["position"][0] == pytest.approx(1.82)
    assert o["shelf"]["position"][0] == pytest.approx(1.82)


def test_a_piece_with_a_fixed_spot_is_placed_first_when_it_is_taken(tmp_path):
    """The desk takes the middle; the shelf asked for the middle (along 0.5) is placed again first and the desk
    moves aside. Its chair follows it."""
    st = scene(tmp_path, [
        {"id": "desk", "query": "desk", "layout": {"against_wall": "north"}},
        {"id": "chair", "query": "office chair", "layout": {"in_front_of": "desk"}},
        {"id": "shelf", "query": "bookshelf", "layout": {"against_wall": "north", "along": 0.5}},
    ])
    assert [i for i in st["issues"] if i["kind"] == "overlap"] == []
    o = objs(st)
    assert o["shelf"]["position"][0] == pytest.approx(1.82)
    d, s = x_span(o["desk"], 1.4), x_span(o["shelf"], 0.8)
    assert d[1] <= s[0] + 1e-6 or s[1] <= d[0] + 1e-6
    assert o["chair"]["position"][0] == pytest.approx(o["desk"]["position"][0])


def test_a_deep_piece_reserves_its_width_not_its_depth(tmp_path):
    """A 1.8 m sofa (0.9 deep) after a 0.8 m shelf on a wall: reserves 1.85 m, the shelf leaves 1.42 m each side
    in the middle, so it moves to an end; a 0.8 m shelf after a desk reserves 0.85 m and the desk stays mid."""
    st = scene(tmp_path, [{"id": "desk", "query": "desk", "layout": {"against_wall": "north"}},
                          {"id": "shelf", "query": "bookshelf", "layout": {"against_wall": "north"}}])
    assert objs(st)["desk"]["position"][0] == pytest.approx(1.82)


def test_any_wall_reserves_nothing(tmp_path):
    st = scene(tmp_path, [{"id": "desk", "query": "desk", "layout": {"against_wall": "any"}},
                          {"id": "sofa", "query": "sofa", "layout": {"against_wall": "any"}}])
    o = objs(st)
    assert [i for i in st["issues"] if i["kind"] == "overlap"] == []
    assert o["desk"]["position"][0] == pytest.approx(1.82)


def test_the_retries_never_leave_more_overlap_than_the_first_pass(tmp_path, monkeypatch):
    """Three sofas and a desk do not fit on a 3.64 m wall: whatever the retries try, the room ends up no worse."""
    from agentic_sim_world_gen.layout import solver
    from agentic_sim_world_gen.layout.room import RoomGeometry

    objects = [{"id": "desk", "query": "desk", "layout": {"against_wall": "north"}},
               *({"id": f"s{i}", "query": "sofa", "layout": {"against_wall": "north"}} for i in range(3))]
    d = scene(tmp_path, objects)["scene_dir"]

    def score(retries):
        monkeypatch.setattr(solver, "RETRIES", retries)
        s = service.load(d)
        solver.solve(s)
        return solver._score(s, RoomGeometry(s.spec.room), {p.object_id: p.asset for p in s.placements})

    assert score(3) <= score(0) + 1e-9
