"""Floors and grounds robots drive on: triangle meshes cut into small, joined triangles (no network)."""

import math

import pytest

pytest.importorskip("pxr")
from agentic_sim_world_gen.scene.spec import ResolvedScene, Room, SceneSpec
from agentic_sim_world_gen.usd.compose import compose
from agentic_sim_world_gen.usd.look import FACE_MAX, split_triangles

L_SHAPE = [[2, 2], [22, 2], [22, 6], [9, 6], [9, 14], [2, 14]]


def _area(t):
    a, b, c = t
    return ((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2


def _open_edges(tris):
    """Edges only one triangle has: the outline, if the triangles are joined."""
    seen = {}
    for t in tris:
        for i in range(3):
            e = frozenset((t[i], t[(i + 1) % 3]))
            seen[e] = seen.get(e, 0) + 1
    assert max(seen.values()) <= 2
    return [tuple(e) for e, n in seen.items() if n == 1]


def _top(prim):
    pts, idx = prim.GetAttribute("points").Get(), prim.GetAttribute("faceVertexIndices").Get()
    nrm, at, out = prim.GetAttribute("normals").Get(), 0, []
    for n in prim.GetAttribute("faceVertexCounts").Get():
        if nrm[at][2] > 0.5:
            out.append(tuple(tuple(pts[i])[:2] for i in idx[at:at + n]))
        at += n
    return out


@pytest.mark.parametrize("tri", [((0, 0), (67, 0), (67, 65)), ((0, 0), (40, 0), (0, 0.3)), ((0, 0), (6, 0), (3, 1)), ((0, 0), (1, 0), (0, 1))])
def test_split_keeps_the_triangle(tri):
    out = split_triangles([tri], 5.0)
    assert sum(map(_area, out)) == pytest.approx(_area(tri)) and min(map(_area, out)) > 0
    assert all(math.dist(t[i], t[i - 1]) <= 5.0 for t in out for i in range(3))
    sides = sum(math.dist(tri[i], tri[i - 1]) for i in range(3))
    assert sum(math.dist(*e) for e in _open_edges(out)) == pytest.approx(sides)  # no gap inside


@pytest.mark.parametrize(("room", "paths"), [
    (dict(width=24, depth=16, floor_areas=[{"id": "l", "polygon": L_SHAPE, "floor": "carpet_gray"}],
          levels=[{"id": "deck", "polygon": [[12, 8], [22, 8], [22, 15], [12, 15]], "height": 0.3}]),
     ("Floor", "FloorAreas/l", "Levels/deck")),
    (dict(width=30, depth=20, outdoor=True, areas=[{"id": "road", "kind": "road", "polygon": L_SHAPE}]),
     ("Ground", "Areas/road")),
])
def test_scene_floors(tmp_path, room, paths):
    stage = compose(ResolvedScene(spec=SceneSpec(name="s", room=Room.model_validate(room)), placements=[]), tmp_path / "s.usda")
    for p in paths:
        prim = stage.GetPrimAtPath(f"/World/Room/{p}")
        assert prim.GetAttribute("physics:approximation").Get() == "none", p
        assert "PhysxCollisionAPI" in str(prim.GetMetadata("apiSchemas")), p  # small objects must not fall through
        assert prim.GetAttribute("physxCollision:contactOffset").Get() == pytest.approx(0.2), p
        top = _top(prim)
        assert min(map(_area, top)) > 0, p
        assert max(math.dist(t[i], t[i - 1]) for t in top for i in range(3)) <= FACE_MAX + 1e-3, p
        lo, hi = prim.GetAttribute("extent").Get()
        outline = sum(math.dist(*e) for e in _open_edges(top))
        assert outline == pytest.approx(2 * (hi[0] - lo[0] + hi[1] - lo[1]), abs=1e-3), p  # L or box: same as its bounds
