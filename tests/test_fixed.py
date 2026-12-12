"""fixed objects lose their rigid bodies, colliders stay: offline."""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

pytest.importorskip("pxr")
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

from agentic_sim_world_gen import service
from agentic_sim_world_gen.assets.providers.local_folder import build_index


def make_table(folder: Path) -> Path:
    """A table whose root and a drawer are rigid bodies; the drawer is on a prismatic joint to the root, a cap
    (an instance) holds a loose body."""
    folder.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(folder / "table.usda"))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdGeom.Xform.Define(stage, "/CapProto")
    stage.GetPrimAtPath("/CapProto").SetSpecifier(Sdf.SpecifierClass)
    flap = UsdGeom.Xform.Define(stage, "/CapProto/Flap").GetPrim()
    hinge = UsdPhysics.RevoluteJoint.Define(stage, "/CapProto/Hinge")  # a joint inside the instance
    hinge.CreateBody1Rel().SetTargets([Sdf.Path("/CapProto/Flap")])
    UsdPhysics.RigidBodyAPI.Apply(flap)
    c = UsdGeom.Cube.Define(stage, "/CapProto/Flap/Box")
    c.CreateSizeAttr(0.1)
    UsdPhysics.CollisionAPI.Apply(c.GetPrim())
    root = UsdGeom.Xform.Define(stage, "/Model").GetPrim()
    stage.SetDefaultPrim(root)
    UsdPhysics.RigidBodyAPI.Apply(root)
    top = UsdGeom.Cube.Define(stage, "/Model/Top")
    top.CreateSizeAttr(1.0)
    UsdGeom.Xformable(top).AddScaleOp().Set(Gf.Vec3f(1.0, 0.8, 0.05))
    UsdPhysics.CollisionAPI.Apply(top.GetPrim())
    drawer = UsdGeom.Xform.Define(stage, "/Model/Drawer").GetPrim()
    UsdPhysics.RigidBodyAPI.Apply(drawer)
    box = UsdGeom.Cube.Define(stage, "/Model/Drawer/Box")
    box.CreateSizeAttr(0.2)
    UsdPhysics.CollisionAPI.Apply(box.GetPrim())
    j = UsdPhysics.PrismaticJoint.Define(stage, "/Model/Joint")
    j.CreateBody0Rel().SetTargets([Sdf.Path("/Model")])
    j.CreateBody1Rel().SetTargets([Sdf.Path("/Model/Drawer")])
    j2 = UsdPhysics.PrismaticJoint.Define(stage, "/Model/Joint2")  # SimReady: body1 is a mesh under the body
    j2.CreateBody0Rel().SetTargets([Sdf.Path("/Model")])
    j2.CreateBody1Rel().SetTargets([Sdf.Path("/Model/Drawer/Box")])
    cap = UsdGeom.Xform.Define(stage, "/Model/Cap").GetPrim()
    cap.GetReferences().AddInternalReference("/CapProto")
    cap.SetInstanceable(True)
    stage.GetRootLayer().Save()
    return folder / "table.usda"


def make_cabinet(folder: Path, name: str = "cabinet") -> Path:
    """A SimReady-like asset: the rigid body is an instanceable prim itself (it references a prototype holding the
    collider), so two copies of it share that prototype (#153)."""
    folder.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(folder / f"{name}.usda"))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    proto = UsdGeom.Xform.Define(stage, "/Proto").GetPrim()
    proto.SetSpecifier(Sdf.SpecifierClass)
    c = UsdGeom.Cube.Define(stage, "/Proto/Box")
    c.CreateSizeAttr(0.5)
    UsdPhysics.CollisionAPI.Apply(c.GetPrim())
    root = UsdGeom.Xform.Define(stage, "/Model").GetPrim()
    stage.SetDefaultPrim(root)
    UsdGeom.Xform.Define(stage, "/Model/Geometry")
    part = UsdGeom.Xform.Define(stage, "/Model/Geometry/part_obj_00").GetPrim()
    part.GetReferences().AddInternalReference("/Proto")
    part.SetInstanceable(True)
    UsdPhysics.RigidBodyAPI.Apply(part)
    stage.GetRootLayer().Save()
    return folder / f"{name}.usda"


def compose(tmp_path, monkeypatch, objects, actors_spec=None, extra=()):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    make_table(tmp_path / "lib" / "table")
    for name in extra:
        make_cabinet(tmp_path / "lib" / name, name)
    recs = build_index(tmp_path / "lib", tmp_path / "cache")
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: recs})())
    try:
        d = tmp_path / "s"
        spec = {"name": "s", "room": {"width": 6, "depth": 5, "height": 2.6}, "objects": objects}
        if actors_spec is not None:
            spec["actors"] = actors_spec
        service.create_scene(spec, d)
        service.compose_scene(d)
    finally:
        service.set_provider(None)
    return Usd.Stage.Open(str(d / "scene.usda"))


def has_body(stage, path) -> bool:
    return stage.GetPrimAtPath(path).HasAPI(UsdPhysics.RigidBodyAPI)


def test_single_fixed(tmp_path, monkeypatch):
    s = compose(tmp_path, monkeypatch, [
        {"id": "t", "query": "table", "position": [1.0, 1.0], "fixed": True},
        {"id": "loose", "query": "table", "position": [3.0, 1.0]}])
    a = "/World/Objects/t/Asset"
    assert s.GetPrimAtPath("/World/Objects/t").GetCustomDataByKey("agentic_sim_world_gen:fixed") is True
    assert not has_body(s, a)
    assert not has_body(s, f"{a}/Cap/Flap")  # the instance was opened and its body removed
    assert not s.GetPrimAtPath(f"{a}/Cap").IsInstance()
    assert s.GetPrimAtPath(f"{a}/Cap/Hinge").GetAttribute("physics:jointEnabled").Get() is False  # joint in the instance
    assert s.GetPrimAtPath(f"{a}/Top").HasAPI(UsdPhysics.CollisionAPI)  # colliders stay
    # the drawer is no body either; its joints are disabled, whatever they name
    assert not has_body(s, f"{a}/Drawer")
    assert not s.GetPrimAtPath(f"{a}/Drawer").GetAttribute("physics:kinematicEnabled").HasAuthoredValue()
    for j in ("Joint", "Joint2"):
        assert s.GetPrimAtPath(f"{a}/{j}").GetAttribute("physics:jointEnabled").Get() is False
    # an object that is not fixed is unchanged
    b = "/World/Objects/loose/Asset"
    assert has_body(s, b) and has_body(s, f"{b}/Cap/Flap") and has_body(s, f"{b}/Drawer")
    assert not s.GetPrimAtPath("/World/Objects/loose").GetCustomDataByKey("agentic_sim_world_gen:fixed")


def test_array_fixed_every_unit(tmp_path, monkeypatch):
    s = compose(tmp_path, monkeypatch, [
        {"id": "row", "query": "table", "position": [1.0, 1.0], "fixed": True,
         "array": {"rows": 1, "count": 2, "spacing": 0.5}}])
    units = [p for p in s.GetPrimAtPath("/World/Objects/row").GetChildren()]
    assert len(units) == 2
    for u in units:
        assert not has_body(s, f"{u.GetPath()}/Asset")
        assert not has_body(s, f"{u.GetPath()}/Asset/Cap/Flap")
        assert u.GetCustomDataByKey("agentic_sim_world_gen:fixed") is True


def test_remove_bodies_without_the_asset(tmp_path):
    """The scene cannot open the asset (an http URL under usd-core): the overs are still written by path."""
    from agentic_sim_world_gen.usd import reset_parts
    stage = Usd.Stage.CreateNew(str(tmp_path / "s.usda"))
    ref = UsdGeom.Xform.Define(stage, "/World/Objects/t/Asset").GetPrim()
    ref.GetReferences().AddReference("https://example.invalid/t.usd")
    n = reset_parts.remove_bodies(stage, "/World/Objects/t/Asset", [
        {"path": "Geometry/Top", "instance": None},
        {"path": "Geometry/Door/Flap", "instance": "Geometry/Door"},
        {"path": "Geometry/Drawer", "instance": None}],
        [{"path": "Geometry/Hinge", "instance": None}, {"path": "Geometry/Door/Joint", "instance": "Geometry/Door"}])
    assert n == 1
    layer = stage.GetRootLayer()
    for p in ("", "/Geometry/Top", "/Geometry/Door/Flap", "/Geometry/Drawer"):
        spec = layer.GetPrimAtPath(f"/World/Objects/t/Asset{p}")
        assert "PhysicsRigidBodyAPI" in spec.GetInfo("apiSchemas").deletedItems, p
    assert layer.GetPrimAtPath("/World/Objects/t/Asset/Geometry/Door").instanceable is False
    for j in ("Geometry/Hinge", "Geometry/Door/Joint"):
        assert layer.GetAttributeAtPath(f"/World/Objects/t/Asset/{j}.physics:jointEnabled").default is False


def test_fixed_defaults_false():
    from agentic_sim_world_gen.scene.spec import ObjectSpec
    assert ObjectSpec(id="a", query="x").fixed is None


def test_on_fixed_table_keeps_what_is_on_it(tmp_path, monkeypatch):
    """What stands on a fixed table is unchanged: still rigid, at the same place as without fixed."""
    def run(sub, fixed):
        d = tmp_path / sub
        d.mkdir()
        return compose(d, monkeypatch, [
            {"id": "t", "query": "table", "position": [1.0, 1.0], "fixed": fixed},
            {"id": "cup", "query": "table", "layout": {"on": "t"}}])
    a, b = run("a", True), run("b", False)
    c = "/World/Objects/cup"
    assert has_body(a, f"{c}/Asset") and has_body(b, f"{c}/Asset")
    assert not a.GetPrimAtPath(c).GetCustomDataByKey("agentic_sim_world_gen:fixed")
    ta = UsdGeom.Xformable(a.GetPrimAtPath(c)).ComputeLocalToWorldTransform(0).ExtractTranslation()
    tb = UsdGeom.Xformable(b.GetPrimAtPath(c)).ComputeLocalToWorldTransform(0).ExtractTranslation()
    assert (ta - tb).GetLength() < 1e-6


def test_fixed_unscanned_http_is_marked(tmp_path, monkeypatch):
    """An http asset not fetched yet: its parts are unknown, so compose leaves a mark and service warns."""
    from agentic_sim_world_gen import service
    from agentic_sim_world_gen.usd.compose import _make_fixed
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.Xform.Define(stage, "/World/Objects/t/Asset")
    _make_fixed(stage, "/World/Objects/t", "https://example.invalid/t.usd")
    assert stage.GetPrimAtPath("/World/Objects/t").GetCustomDataByKey("agentic_sim_world_gen:fixed_unscanned") is True
    assert "t" in service._fixed_warnings(stage)[0]
    other = Usd.Stage.CreateInMemory()
    UsdGeom.Xform.Define(other, "/World/Objects/u/Asset")
    _make_fixed(other, "/World/Objects/u", None)
    assert service._fixed_warnings(other) == []


def _compose_result(tmp_path, monkeypatch, uri, fixed):
    """The result of compose_scene for one table whose asset record points at `uri` (no network, no Isaac Sim)."""
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    make_table(tmp_path / "lib" / "table")
    recs = [dataclasses.replace(r, uri=uri) for r in build_index(tmp_path / "lib", tmp_path / "cache")]
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: recs})())
    try:
        d = tmp_path / "s"
        obj = {"id": "t", "query": "table", "position": [1.0, 1.0], "fixed": fixed}
        service.create_scene({"name": "s", "room": {"width": 6, "depth": 5, "height": 2.6}, "objects": [obj]}, d)
        return service.compose_scene(d)
    finally:
        service.set_provider(None)


def test_compose_scene_warns_for_unfetched_http_fixed(tmp_path, monkeypatch):
    uri = "https://example.invalid/t.usd"
    r = _compose_result(tmp_path / "a", monkeypatch, uri, fixed=True)
    assert [w for w in r.get("warnings", []) if w.startswith("fixed on t:")], r
    # controls: not fixed, and fixed on a local asset (scannable), give no fixed warning
    r = _compose_result(tmp_path / "b", monkeypatch, uri, fixed=False)
    assert not [w for w in r.get("warnings", []) if w.startswith("fixed on")], r
    local = str(tmp_path / "c" / "lib" / "table" / "table.usda")
    r = _compose_result(tmp_path / "c", monkeypatch, local, fixed=True)
    assert not [w for w in r.get("warnings", []) if w.startswith("fixed on")], r


def test_compose_scene_no_warning_for_cached_http_fixed(tmp_path, monkeypatch):
    """Control: fixed on an http asset whose scan is already in the cache gives no fixed warning (no network)."""
    from agentic_sim_world_gen.usd import reset_parts
    uri = "https://example.invalid/t.usd"
    cache = tmp_path / "cache"
    for kind in ("bodies", "joints"):  # what a first online compose leaves behind
        key = reset_parts.cache_path(kind, uri, cache)
        key.parent.mkdir(parents=True, exist_ok=True)
        key.write_text("[]")
    r = _compose_result(tmp_path, monkeypatch, uri, fixed=True)
    assert not [w for w in r.get("warnings", []) if w.startswith("fixed on")], r


def test_reset_parts_cache_path_is_stable(tmp_path):
    """The cache path of a known uri at VERSION 1 is pinned: changing it orphans every existing cache.

    Raising reset_parts.VERSION on purpose fails this test too; then update the asserted VERSION, the expected path and the first line here."""
    from agentic_sim_world_gen.usd import reset_parts
    assert reset_parts.VERSION == 1
    got = reset_parts.cache_path("bodies", "https://example.invalid/t.usd", tmp_path)
    assert got == tmp_path / "bodies" / "b5b9772c4dacc0f9.json"


PART = "Asset/Geometry/part_obj_00"


def _compose_cabinets(tmp_path, monkeypatch, objects):
    return compose(tmp_path, monkeypatch, objects, extra=("cabinet", "locker"))


def _over(stage, obj, rel=PART):
    """The over written in the scene layer for a prim of an object (None when there is none)."""
    return stage.GetRootLayer().GetPrimAtPath(f"/World/Objects/{obj}/{rel}")


def test_mixed_fixed_opens_its_body_prim(tmp_path, monkeypatch):
    s = _compose_cabinets(tmp_path, monkeypatch, [
        {"id": "f", "query": "cabinet", "position": [1.0, 1.0], "fixed": True},
        {"id": "m", "query": "cabinet", "position": [3.0, 1.0]}])
    f = s.GetPrimAtPath("/World/Objects/f")
    assert f.GetCustomDataByKey("agentic_sim_world_gen:fixed_mixed") is True
    spec = _over(s, "f")
    assert spec.instanceable is False
    assert "PhysicsRigidBodyAPI" in spec.GetInfo("apiSchemas").deletedItems
    part = s.GetPrimAtPath(f"/World/Objects/f/{PART}")
    assert not part.IsInstance() and not part.HasAPI(UsdPhysics.RigidBodyAPI)
    assert s.GetPrimAtPath(f"/World/Objects/f/{PART}/Box").HasAPI(UsdPhysics.CollisionAPI)  # collider stays
    # the unfixed copy is left alone: no over, still an instance and a body
    assert _over(s, "m") is None
    m = s.GetPrimAtPath(f"/World/Objects/m/{PART}")
    assert m.IsInstance() and m.HasAPI(UsdPhysics.RigidBodyAPI)
    assert s.GetPrimAtPath("/World/Objects/m").GetCustomDataByKey("agentic_sim_world_gen:fixed_mixed") is None


def test_fixed_only_is_not_mixed(tmp_path, monkeypatch):
    s = _compose_cabinets(tmp_path, monkeypatch, [
        {"id": "f1", "query": "cabinet", "position": [1.0, 1.0], "fixed": True},
        {"id": "f2", "query": "cabinet", "position": [3.0, 1.0], "fixed": True}])
    for o in ("f1", "f2"):
        assert s.GetPrimAtPath(f"/World/Objects/{o}").GetCustomDataByKey("agentic_sim_world_gen:fixed_mixed") is None
        spec = _over(s, o)
        assert spec is None or not spec.HasInfo("instanceable")


def test_other_uri_unfixed_is_not_mixed(tmp_path, monkeypatch):
    s = _compose_cabinets(tmp_path, monkeypatch, [
        {"id": "f", "query": "cabinet", "position": [1.0, 1.0], "fixed": True},
        {"id": "o", "query": "locker", "position": [3.0, 1.0]}])
    assert s.GetPrimAtPath("/World/Objects/f").GetCustomDataByKey("agentic_sim_world_gen:fixed_mixed") is None
    spec = _over(s, "f")
    assert spec is None or not spec.HasInfo("instanceable")


def test_mixed_through_array(tmp_path, monkeypatch):
    s = _compose_cabinets(tmp_path, monkeypatch, [
        {"id": "row", "query": "cabinet", "position": [1.0, 1.0], "fixed": True,
         "array": {"rows": 1, "count": 2, "spacing": 0.6}},
        {"id": "m", "query": "cabinet", "position": [4.0, 1.0]}])
    units = list(s.GetPrimAtPath("/World/Objects/row").GetChildren())
    assert len(units) == 2
    for u in units:
        assert u.GetCustomDataByKey("agentic_sim_world_gen:fixed_mixed") is True
        assert not s.GetPrimAtPath(f"{u.GetPath()}/{PART}").IsInstance()


def _fill_scene(tmp_path, monkeypatch, shelf_extra, other_extra=None):
    return compose(tmp_path, monkeypatch, [
        {"id": "shelf", "query": "table", "position": [1.0, 1.0], **shelf_extra},
        {"id": "goods", "query": "table", "fill": {"on": "shelf"}},
        {"id": "other", "query": "table", "position": [4.0, 1.0], **(other_extra or {})}])


def test_fill_target_is_fixed_by_default(tmp_path, monkeypatch):
    s = _fill_scene(tmp_path, monkeypatch, {})
    a = "/World/Objects/shelf/Asset"
    assert not has_body(s, a) and s.GetPrimAtPath(f"{a}/Top").HasAPI(UsdPhysics.CollisionAPI)
    assert s.GetPrimAtPath("/World/Objects/shelf").GetCustomDataByKey("agentic_sim_world_gen:fixed") is True
    assert has_body(s, "/World/Objects/other/Asset")  # not a fill target: as before


def test_fill_target_fixed_false_stays_dynamic(tmp_path, monkeypatch):
    s = _fill_scene(tmp_path, monkeypatch, {"fixed": False})
    assert has_body(s, "/World/Objects/shelf/Asset")


def test_fixed_true_unchanged_for_non_fill_target(tmp_path, monkeypatch):
    s = _fill_scene(tmp_path, monkeypatch, {}, {"fixed": True})
    assert not has_body(s, "/World/Objects/other/Asset")
