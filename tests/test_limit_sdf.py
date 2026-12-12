"""limit_sdf: over the limit, rigid objects hull first (most colliders first), static ones only if still over."""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("pxr")
from pxr import Usd, UsdGeom, UsdPhysics

PATH = Path(__file__).resolve().parents[1] / "scripts" / "isaac" / "check_core.py"
spec = importlib.util.spec_from_file_location("check_core", PATH)
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


def _obj(stage, name: str, n: int, rigid: bool) -> None:
    root = stage.DefinePrim(f"/World/Objects/{name}", "Xform")
    root.SetCustomDataByKey("agentic_sim_world_gen:uri", f"x/{name}")
    if rigid:
        UsdPhysics.RigidBodyAPI.Apply(root)
    for i in range(n):
        m = UsdGeom.Mesh.Define(stage, f"/World/Objects/{name}/m{i}").GetPrim()
        UsdPhysics.CollisionAPI.Apply(m)
        UsdPhysics.MeshCollisionAPI.Apply(m).GetApproximationAttr().Set("sdf")


def _approx(stage, name: str) -> set:
    return {
        UsdPhysics.MeshCollisionAPI(c).GetApproximationAttr().Get()
        for c in stage.GetPrimAtPath(f"/World/Objects/{name}").GetChildren()
    }


def test_rigid_hulls_before_static():
    stage = Usd.Stage.CreateInMemory()
    _obj(stage, "shelf", 30, rigid=False)
    _obj(stage, "chair", 190, rigid=True)
    out = core.limit_sdf(stage, 200)
    assert out == {"sdf": 220, "objects": ["chair"], "colliders": 190}
    assert _approx(stage, "shelf") == {"sdf"}
    assert _approx(stage, "chair") == {"convexHull"}


def test_static_hulls_when_rigid_not_enough():
    stage = Usd.Stage.CreateInMemory()
    _obj(stage, "shelf", 150, rigid=False)
    _obj(stage, "b_shelf", 100, rigid=False)
    _obj(stage, "chair", 20, rigid=True)
    out = core.limit_sdf(stage, 100)
    assert out == {"sdf": 270, "objects": ["chair", "shelf"], "colliders": 170}
    assert _approx(stage, "chair") == {"convexHull"}
    assert _approx(stage, "shelf") == {"convexHull"}
    assert _approx(stage, "b_shelf") == {"sdf"}


def test_rigid_only_hulls_biggest_first():
    stage = Usd.Stage.CreateInMemory()
    _obj(stage, "big", 120, rigid=True)
    _obj(stage, "small", 90, rigid=True)
    out = core.limit_sdf(stage, 200)
    assert out == {"sdf": 210, "objects": ["big"], "colliders": 120}
    assert _approx(stage, "big") == {"convexHull"}
    assert _approx(stage, "small") == {"sdf"}


def test_under_limit_without_static_is_empty():
    stage = Usd.Stage.CreateInMemory()
    _obj(stage, "a", 5, rigid=True)
    assert core.limit_sdf(stage, 200) == {}
