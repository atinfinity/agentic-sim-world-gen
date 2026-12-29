"""openings: a drawer and a door made of blocks. The front of the furniture is y = 0 and looks along -y."""

from __future__ import annotations

import math

import numpy as np
import pytest
from agentic_sim_world_gen_ros import openings
from agentic_sim_world_gen_ros.arm_scene import pose, turned
from agentic_sim_world_gen_ros.openings import Part
from test_carry_eval import FOOTPRINT, MOUNT, block, join

BODY = block(-0.4, 0.02, 0, 0.4, 0.4, 1.2)


def part(kind="slide", mesh=None, **kw):
    if kind == "slide":  # with a level bar on two posts
        mesh = mesh or join(block(-0.4, 0, 0.6, 0.4, 0.02, 0.8), *(block(x, -0.03, 0.69, x + 0.01, 0, 0.71) for x in (-0.06, 0.05)),
                            block(-0.06, -0.035, 0.69, 0.06, -0.025, 0.71))
        return Part("chest", "/chest/d", "d", "slide", np.array(kw.get("axis", (0.0, -1, 0))), np.zeros(3), 0.3, mesh)
    # the hinge at the right, an upright bar at the left
    mesh = mesh or join(block(-0.2, 0, 0.1, 0.4, 0.02, 1.1), block(-0.16, -0.035, 0.6, -0.15, 0, 0.8))
    return Part("chest", "/chest/t", "t", "turn", np.array(kw.get("axis", (0.0, 0, 1))), np.array([0.4, 0.02, 0.0]), 90.0, mesh)


@pytest.mark.parametrize(("kind", "to"), [("slide", 0.2), ("turn", 50.0), ("turn", 100.0), ("turn", 170.0)])
def test_how_far_it_is_open(kind, to):
    p = part(kind)
    shut = pose((0.3, -0.2, 0.5), turned(0.7))
    assert openings.amount(p, shut, openings.opened(p, to) @ shut) == pytest.approx(to)
    assert openings.amount(p, shut, shut) == pytest.approx(0)
    assert openings.moved(p.mesh, openings.opened(p, to)).points[:, 1].min() < -0.08  # it comes out to the front


def test_split():
    p = part()
    n = len(BODY.triangles)
    whole = {"chest": join(BODY, p.mesh), "wall": BODY}
    j = {"object": "chest", "path": "/chest/d", "name": "d", "kind": "slide", "axis": [0, -1, 0], "at": [0, 0, 0], "opens": 0.3,
         "triangles": [[n, n + len(p.mesh.triangles)]]}
    rest, (got,) = openings.split(whole, [j])
    assert set(rest) == {"chest", "wall"} and len(rest["chest"].triangles) == n and len(rest["chest"].points) == len(BODY.points)
    assert got.mesh.points.min(axis=0) == pytest.approx(p.mesh.points.min(axis=0)) and (got.unit, got.opens) == ("m", 0.3)
    rest, _ = openings.split({"chest": p.mesh}, [{**j, "triangles": [[0, len(p.mesh.triangles)]]}])
    assert rest == {}


def test_a_part_carries_what_is_on_it():
    p, shelf = part(), block(-0.1, -0.03, 0.9, 0.1, 0, 1.0)
    n, k = len(BODY.triangles), len(p.mesh.triangles)
    j = {"object": "chest", "kind": "slide", "axis": [0, -1, 0], "at": [0, 0, 0], "opens": 0.3}
    whole = {"chest": join(BODY, p.mesh, shelf)}
    moving = [{**j, "path": "/chest/d", "name": "d", "triangles": [[n, n + k + len(shelf.triangles)]]},
              {**j, "path": "/chest/d/s", "name": "s", "triangles": [[n + k, n + k + len(shelf.triangles)]]}]
    assert [q.carries for q in openings.split(whole, moving)[1]] == [("/chest/d/s",), ()]
    moving[0]["triangles"] = [[n, n + k]]
    assert [q.carries for q in openings.split(whole, moving)[1]] == [(), ()]


def test_the_handle_of_a_drawer_and_of_a_door():
    h = openings.handle(part())
    assert h.at == pytest.approx([0, -openings.TIPS, 0.7]) and h.out == pytest.approx([0, -1, 0]) and h.upright
    h = openings.handle(part("turn"))
    assert h.at == pytest.approx([-0.155, -openings.TIPS, 0.7]) and h.out == pytest.approx([0, -1, 0]) and not h.upright


def test_the_handle_in_the_middle_of_a_drawer_and_far_from_the_hinge():
    knobs = [block(x - 0.01, -0.03, 0.69, x + 0.01, 0, 0.71) for x in (-0.3, 0.05, 0.3)]
    assert openings.handle(part(mesh=join(block(-0.4, 0, 0.6, 0.4, 0.02, 0.8), *knobs))).at[0] == pytest.approx(0.05)
    assert openings.handle(part("turn", join(block(-0.4, 0, 0.6, 0.4, 0.02, 0.8), *knobs))).at[0] == pytest.approx(-0.3)


def test_a_frame_before_the_panel_keeps_the_fingers_out():
    frame = block(-0.4, -0.01, 0.6, 0.4, 0.02, 0.66)
    h = openings.handle(part(mesh=join(part().mesh, frame, block(-0.06, -0.06, 0.69, 0.06, -0.03, 0.71))))
    assert h.at[1] <= -openings.TIPS - 0.01


@pytest.mark.parametrize("mesh", [
    block(-0.4, 0, 0.6, 0.4, 0.02, 0.8),  # smooth
    join(block(-0.4, 0, 0.6, 0.4, 0.02, 0.8), block(-0.06, -0.01, 0.69, 0.06, 0, 0.71)),  # sticks out too little
    join(block(-0.4, 0, 0.6, 0.4, 0.02, 0.8), block(-0.06, -0.05, 0.65, 0.06, 0, 0.75))])  # too thick
def test_no_handle(mesh):
    assert openings.handle(part(mesh=mesh)) is None


def test_a_flap_and_a_lift_have_no_front():
    assert openings.front(part("turn", axis=(1.0, 0, 0))) is None and openings.front(part(axis=(0.0, 0, 1))) is None


@pytest.mark.parametrize("kind", ["slide", "turn"])
@pytest.mark.parametrize("flip", [False, True])
def test_the_hand_goes_with_the_handle(kind, flip):
    p = part(kind)
    h = openings.handle(p)
    grip = openings.hand(h, flip)
    assert np.linalg.det(grip) == pytest.approx(1) and grip[:, 2] == pytest.approx(-h.out)
    assert abs(grip[2 if h.upright else 0, 1]) == pytest.approx(1)
    to = 0.25 if kind == "slide" else 60.0
    way = openings.way(p, h, grip, to)
    assert len(way) == (5 if kind == "slide" else 20)
    assert way[-1] == pytest.approx(openings.opened(p, to) @ pose(h.at, grip))


def test_hits():
    box = block(1, -0.1, 0, 1.2, 0.1, 1)
    assert openings.hits(box, (0.6, 0, 0), (0.45, 0.3), (0.0, 0.3)) and not openings.hits(box, (0.5, 0, 0), (0.45, 0.3), (0.0, 0.3))
    assert not openings.hits(box, (0.6, 0, math.pi / 2), (0.45, 0.3), (0.0, 0.3))  # its narrow side
    assert not openings.hits(box, (0.6, 0, 0), (0.45, 0.3), (1.1, 1.3))  # over it
    big = block(-5, -5, 0, 5, 5, 1)  # no corner of a triangle in the box
    assert openings.hits(big, (0.6, 0.2, 0.3), (0.45, 0.3), (0.9, 1.1))


@pytest.mark.parametrize("kind", ["slide", "turn"])
def test_the_base_stands_clear_of_the_part_on_its_way(kind):
    p = part(kind)
    h = openings.handle(p)
    to = 0.25 if kind == "slide" else 60.0
    poses = [pose(h.at, openings.hand(h)), *openings.way(p, h, openings.hand(h), to)]
    found = openings.stands(h, poses, [BODY, *openings.swept(p, to)], FOOTPRINT, MOUNT, 0.28)
    assert found
    half = tuple(np.abs(np.array(FOOTPRINT)).max(axis=0))
    for at in found:
        for v in np.linspace(0, to, 25):
            assert not openings.hits(openings.moved(p.mesh, openings.opened(p, v)), at, half, (0.03, 0.3))
        assert not openings.hits(BODY, at, half, (0.03, 0.3))
    fence = block(-3, -0.9, 0, 3, -0.88, 0.2)
    assert not openings.stands(h, poses, [BODY, fence, *openings.swept(p, to)], FOOTPRINT, MOUNT, 0.28)
