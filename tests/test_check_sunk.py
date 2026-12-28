"""An object that rolled is not sunk: its lowest point counts, not the corner of its box."""

import importlib.util
import math
from pathlib import Path

import pytest
from pxr import Gf, Usd, UsdGeom

pytest.importorskip("numpy")  # Isaac Sim brings it; the package itself does not need it

spec = importlib.util.spec_from_file_location(
    "check_core_sunk", Path(__file__).resolve().parents[1] / "scripts" / "isaac" / "check_core.py")
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


def _dome(tilt: float, down: float = 0.0):
    """A bowl-shaped object (radius 0.5) that rolled by tilt degrees on its round bottom."""
    st = Usd.Stage.CreateInMemory()
    obj = UsdGeom.Xform.Define(st, "/World/Objects/bag")
    asset = UsdGeom.Xform.Define(st, "/World/Objects/bag/Asset")
    # about the sphere's center, 0.5 m up: the floor touches it all the same
    asset.AddTransformOp().Set(Gf.Matrix4d().SetTranslate((0, 0, -0.5)) * Gf.Matrix4d().SetRotate(
        Gf.Rotation((0, 1, 0), tilt)) * Gf.Matrix4d().SetTranslate((1, 2, 0.5 - down)))
    m = UsdGeom.Mesh.Define(st, "/World/Objects/bag/Asset/mesh")
    m.CreatePointsAttr([Gf.Vec3f(0.5 * math.sin(a) * math.cos(b), 0.5 * math.sin(a) * math.sin(b), 0.5 - 0.5 * math.cos(a))
                        for a in [math.radians(k) for k in range(0, 91, 2)] for b in [math.radians(k) for k in range(0, 360, 10)]])
    m.CreateFaceVertexCountsAttr([3])
    m.CreateFaceVertexIndicesAttr([0, 40, 80])
    guide = UsdGeom.Cube.Define(st, "/World/Objects/bag/Asset/guide")
    guide.CreatePurposeAttr("guide")
    return st, obj.GetPrim()


def _judge(st, monkeypatch):
    monkeypatch.setattr(core, "_asset_prims", lambda stage: [stage.GetPrimAtPath("/World/Objects/bag")])
    monkeypatch.setattr(core, "_name", lambda p: p.GetName())
    objects = {"bag": {"rigid_bodies": 1, "resolved": True, "colliders": 1}}
    return core.judge(st, objects, {}, {}, {}, 0.02)["sunk"], objects["bag"]["settled_min_z"]


def test_a_round_bottom_that_rolled_is_not_sunk(monkeypatch):
    st, obj = _dome(16)
    box = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default"]).ComputeWorldBound(obj).ComputeAlignedRange()
    assert box.GetMin()[2] < -0.1
    assert _judge(st, monkeypatch) == ([], pytest.approx(0.0, abs=0.002))


def test_one_that_did_sink_is(monkeypatch):
    st, _ = _dome(16, down=0.05)
    assert _judge(st, monkeypatch) == (["bag"], pytest.approx(-0.05, abs=0.002))


def test_a_hidden_mesh_does_not_count(monkeypatch):
    st, _ = _dome(16)
    hull = UsdGeom.Xform.Define(st, "/World/Objects/bag/Asset/hull")
    UsdGeom.Cube.Define(st, "/World/Objects/bag/Asset/hull/box")  # 1 m below the floor
    hull.MakeInvisible()
    assert _judge(st, monkeypatch) == ([], pytest.approx(0.0, abs=0.002))


def test_instances_count_where_they_are(monkeypatch):
    st, _ = _dome(0)
    pi = UsdGeom.PointInstancer.Define(st, "/World/Objects/bag/Asset/many")
    proto = UsdGeom.Cube.Define(st, "/World/Objects/bag/Asset/many/proto")
    proto.CreateSizeAttr(0.2)
    pi.CreatePrototypesRel().SetTargets([proto.GetPath()])
    pi.CreateProtoIndicesAttr([0])
    pi.CreatePositionsAttr([(0, 0, 1)])
    assert _judge(st, monkeypatch) == ([], pytest.approx(0.0, abs=0.002))  # not the prototype, 0.1 m down
    pi.GetPositionsAttr().Set([(0, 0, -0.4)])
    assert _judge(st, monkeypatch) == (["bag"], pytest.approx(-0.5, abs=0.002))
