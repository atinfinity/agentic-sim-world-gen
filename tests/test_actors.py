"""actors: navmesh volume over the floor and Sit effectors on seats: offline."""
from __future__ import annotations

import pytest

pytest.importorskip("pxr")
from pxr import UsdGeom, UsdPhysics
from test_fixed import compose as _compose_fixed

from agentic_sim_world_gen.scene.spec import SceneSpec
from agentic_sim_world_gen.usd import actors

ROOM = {"width": 6, "depth": 5, "height": 2.6}


def compose(tmp_path, monkeypatch, objects, actors_spec=None):
    return _compose_fixed(tmp_path, monkeypatch, objects, actors_spec=actors_spec)


def applied(prim) -> list[str]:
    """The authored apiSchemas (the stage does not know the omni schemas, so GetAppliedSchemas is empty)."""
    return list(prim.GetMetadata("apiSchemas").GetAddedOrExplicitItems())


BOUNDS = (0.0, 0.0, 6.0, 5.0)


def test_order_spots_one_spot():
    assert actors.order_spots(actors.SPOTS[1], 180, 3.0, 2.5, BOUNDS) == [(0.0, 0.0)]


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("facing", [0, 90, 180, 270])
def test_sit_0_is_away_from_the_outline(facing, side):
    """Sit_0 is the spot far from the outer wall, whichever side of the seat the wall is on (4 facings x 2 sides)."""
    import math
    f = math.radians(facing)
    lx, ly = -math.sin(f), math.cos(f)  # the lateral axis in the world
    half = 3.0 if abs(lx) > 0.5 else 2.5
    x, y = 3.0 + side * lx * (half - 0.8), 2.5 + side * ly * (half - 0.8)  # wall 0.8 m away on the `side`
    spots = actors.order_spots(actors.SPOTS[2], facing, x, y, BOUNDS)
    assert sorted(spots) == sorted(actors.SPOTS[2])
    assert spots[0][1] == pytest.approx(-0.3 * side)  # lateral sign opposite to the wall


@pytest.mark.parametrize("facing,first", [(0, -0.3), (90, -0.3), (180, 0.3), (270, 0.3)])
def test_equal_distance_falls_back_to_facing_rule(facing, first):
    """In the middle of the room (same distance, e.g. a booth along an inner wall) the facing rule decides, and
    within 0.05 m too."""
    spots = actors.SPOTS[2]
    assert actors.order_spots(spots, facing, 3.0, 2.5, BOUNDS)[0][1] == first
    near = (3.0, 2.5 + 0.02) if facing in (0, 180) else (3.0 + 0.02, 2.5)
    assert actors.order_spots(spots, facing, *near, BOUNDS)[0][1] == first


def test_no_actors_writes_nothing(tmp_path, monkeypatch):
    s = compose(tmp_path, monkeypatch, [
        {"id": "chair1", "query": "table", "position": [1.0, 1.0], "seat": {}}])
    assert not s.GetPrimAtPath("/World/NavMeshVolume")
    assert "navmeshSettings" not in s.GetRootLayer().customLayerData
    p = s.GetPrimAtPath("/World/Objects/chair1")
    assert not p.GetChild("Behavior")
    assert p.GetCustomDataByKey("agentic_sim_world_gen:fixed") is None


def test_actors_navmesh_and_seats(tmp_path, monkeypatch):
    s = compose(tmp_path, monkeypatch, [
        {"id": "chair1", "query": "table", "position": [1.0, 1.0], "yaw_deg": 0, "seat": {}},
        {"id": "booth1", "query": "table", "position": [4.0, 3.0], "yaw_deg": 180, "seat": {"spots": 2}},
        {"id": "plain", "query": "table", "position": [3.0, 1.0]}], actors_spec=True)
    v = s.GetPrimAtPath("/World/NavMeshVolume")
    assert v.GetTypeName() == "NavMeshVolume" and "NavMeshAreaAPI" in applied(v)
    assert list(v.GetAttribute("extent").Get()) == [(-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)]
    assert v.GetAttribute("nav:area").Get() == "Walkable"
    t, sc = v.GetAttribute("xformOp:translate").Get(), v.GetAttribute("xformOp:scale").Get()
    assert t[0] - sc[0] / 2 <= 0.0 and t[0] + sc[0] / 2 >= 6.0  # covers the whole floor
    assert t[1] - sc[1] / 2 <= 0.0 and t[1] + sc[1] / 2 >= 5.0
    assert s.GetRootLayer().customLayerData["navmeshSettings"] == {"excludeRigidBodies": False, "agentMinRadius": 0.15}
    for n in ("extent", "nav:area", "xformOp:translate", "xformOp:scale", "xformOpOrder"):
        assert not v.GetAttribute(n).IsCustom(), n

    chair = s.GetPrimAtPath("/World/Objects/chair1")
    assert "BehaviorPropAPI" in applied(chair)
    assert "NavMeshExcludeAPI" not in applied(chair)
    assert chair.GetCustomDataByKey("agentic_sim_world_gen:fixed") is True
    assert not s.GetPrimAtPath("/World/Objects/chair1/Asset").HasAPI(UsdPhysics.RigidBodyAPI)
    sit = s.GetPrimAtPath("/World/Objects/chair1/Behavior/Sit_0")
    assert sit.GetTypeName() == "BehaviorTaskEffectors" and "BehaviorTaskEffectorAPI" in applied(sit)
    assert sit.GetAttribute("behavior:task").Get() == "Sit"
    assert chair.GetRelationship("behavior:task:effectors").GetTargets() == [sit.GetPath()]
    hips = s.GetPrimAtPath("/World/Objects/chair1/Behavior/Sit_0_Hips")
    assert UsdGeom.Xformable(hips).GetResetXformStack()
    assert hips.GetAttribute("xformOp:translate").Get()[2] == pytest.approx(0.52)
    assert sit.GetRelationship("behavior:task:effectorHips").GetTargets() == [hips.GetPath()]

    booth = s.GetPrimAtPath("/World/Objects/booth1/Behavior")
    assert [c.GetName() for c in booth.GetChildren() if c.GetName().endswith("_Hips")] == ["Sit_0_Hips", "Sit_1_Hips"]
    for n in (0, 1):
        assert booth.GetChild(f"Sit_{n}_Hips").GetAttribute("xformOp:translate").Get()[2] == pytest.approx(0.52)

    plain = s.GetPrimAtPath("/World/Objects/plain")
    assert not plain.GetChild("Behavior") and plain.GetCustomDataByKey("agentic_sim_world_gen:fixed") is None


def test_no_actors_output_is_the_same_with_or_without_seat(tmp_path, monkeypatch):
    """Without actors a seat changes nothing in the written scene (byte for byte)."""
    texts = []
    for name, extra in (("a", {}), ("b", {"seat": {"spots": 2}})):
        compose(tmp_path / name, monkeypatch, [
            {"id": "chair1", "query": "table", "position": [1.0, 1.0], **extra}])
        texts.append((tmp_path / name / "s" / "scene.usda").read_bytes().replace(str(tmp_path / name).encode(), b"ROOT"))
    assert texts[0] == texts[1]


def test_array_units_each_get_a_seat(tmp_path, monkeypatch):
    s = compose(tmp_path, monkeypatch, [
        {"id": "row", "query": "table", "position": [1.0, 1.0], "seat": {"spots": 2},
         "array": {"rows": 1, "count": 2, "spacing": 0.5}}], actors_spec=True)
    units = list(s.GetPrimAtPath("/World/Objects/row").GetChildren())
    assert len(units) == 2
    for u in units:
        assert "BehaviorPropAPI" in applied(u)
        assert u.GetCustomDataByKey("agentic_sim_world_gen:fixed") is True
        b = u.GetChild("Behavior")
        assert [c.GetName() for c in b.GetChildren() if c.GetName().endswith("_Hips")] == ["Sit_0_Hips", "Sit_1_Hips"]


def test_hips_rotation_and_position(tmp_path, monkeypatch):
    s = compose(tmp_path, monkeypatch, [
        {"id": "chair1", "query": "table", "position": [1.0, 1.0], "yaw_deg": 90, "seat": {}}], actors_spec=True)
    hips = s.GetPrimAtPath("/World/Objects/chair1/Behavior/Sit_0_Hips")
    assert tuple(hips.GetAttribute("xformOp:rotateXYZ").Get()) == (90.0, 0.0, 180.0)
    t = hips.GetAttribute("xformOp:translate").Get()
    assert (t[0], t[1]) == pytest.approx((1.0, 1.0), abs=0.5)


def test_spec_defaults():
    spec = SceneSpec.model_validate({"room": ROOM, "objects": [{"id": "c", "query": "chair"}]})
    assert spec.actors is None and spec.objects[0].seat is None
    seat = SceneSpec.model_validate({"room": ROOM, "objects": [{"id": "c", "query": "chair", "seat": {}}]}).objects[0].seat
    assert seat.spots == 1 and seat.hips_z == 0.52


def _actor_traces(s) -> dict[str, list]:
    """Everything actors can add, found by walking the whole stage rather than at the known paths."""
    prims = list(s.Traverse())
    return {
        "navmesh_volumes": [p.GetPath() for p in prims if p.GetTypeName() == "NavMeshVolume"],
        "sit_effectors": [p.GetPath() for p in prims
                          if p.GetTypeName() == "BehaviorTaskEffectors" or p.GetAttribute("behavior:task")],
        "layer_navmesh": [k for k in s.GetRootLayer().customLayerData if "navmesh" in k.lower()],
    }


def test_scene_without_actors_composes_as_before(tmp_path, monkeypatch):
    """#103: a small scene composed with and without actors; only the former carries the actors' additions, and
    the latter is unchanged by a seat."""
    objs = [{"id": "chair1", "query": "table", "position": [1.0, 1.0], "seat": {}},
            {"id": "plain", "query": "table", "position": [3.0, 1.0]}]
    on = _actor_traces(compose(tmp_path / "on", monkeypatch, objs, actors_spec=True))
    off = _actor_traces(compose(tmp_path / "off", monkeypatch, objs))
    # the with-actors side has them, so the empty result below is not a vacuous pass
    assert all(on.values()), on
    assert not any(off.values()), off
    # without actors a seat leaves scene.usda as it was
    texts = []
    for name, seats in (("noseat", [{}, {}]), ("seat", [{"seat": {}}, {"seat": {"spots": 2}}])):
        compose(tmp_path / name, monkeypatch, [{**o, **x} for o, x in zip(objs, seats)])
        texts.append((tmp_path / name / "s" / "scene.usda").read_bytes().replace(str(tmp_path / name).encode(), b"ROOT"))
    assert texts[0] == texts[1]
    assert b"NavMeshVolume" not in texts[1] and b"navmesh" not in texts[1].lower()
