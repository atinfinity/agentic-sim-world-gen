"""Parts with !resetXformStack! follow the placed asset: offline, with a tiny oven made with usd-core."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pxr")
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

from agentic_sim_world_gen import service
from agentic_sim_world_gen.assets.providers.local_folder import build_index


def _cube(stage, path, size, at):
    c = UsdGeom.Cube.Define(stage, path)
    c.CreateSizeAttr(1.0)
    xf = UsdGeom.Xformable(c)
    xf.AddTranslateOp().Set(Gf.Vec3d(*at))
    xf.AddScaleOp().Set(Gf.Vec3f(*size))
    return c


def make_oven(folder: Path) -> Path:
    """A 0.6 m oven body (rigid body) with a knob (rigid body nested in it) authored like ForgeCAD's assets: reset
    transform stack and the knob's world matrix in the asset's stage."""
    folder.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(folder / "oven.usda"))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    root = UsdGeom.Xform.Define(stage, "/Model").GetPrim()
    stage.SetDefaultPrim(root)
    body = UsdGeom.Xform.Define(stage, "/Model/Geometry/Body").GetPrim()
    UsdPhysics.RigidBodyAPI.Apply(body)
    _cube(stage, "/Model/Geometry/Body/Box", (0.6, 0.6, 0.9), (0, 0, 0.45))
    knob = UsdGeom.Xform.Define(stage, "/Model/Geometry/Body/Knob")
    knob.SetResetXformStack(True)
    knob.AddTransformOp(opSuffix="simulationWorld").Set(Gf.Matrix4d(1).SetTranslate(Gf.Vec3d(0.1, -0.3, 0.8)))
    UsdPhysics.RigidBodyAPI.Apply(knob.GetPrim())
    _cube(stage, "/Model/Geometry/Body/Knob/Cap", (0.04, 0.02, 0.04), (0, 0, 0))
    stage.GetRootLayer().Save()
    return folder / "oven.usda"


def test_reset_part_moves_with_the_asset(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    make_oven(tmp_path / "lib" / "oven")
    recs = build_index(tmp_path / "lib", tmp_path / "cache")
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: recs})())
    try:
        d = tmp_path / "s"
        service.create_scene({"name": "s", "room": {"width": 5, "depth": 4, "height": 2.6}, "objects": [
            {"id": "oven", "query": "oven", "position": [3.0, 2.0], "yaw_deg": 90},
            {"id": "ovens", "query": "oven", "position": [1.0, 1.0], "array": {"count": 2, "spacing": 0.1}},
        ]}, d)
        service.compose_scene(d)
    finally:
        service.set_provider(None)
    stage = Usd.Stage.Open(str(d / "scene.usda"))
    xc = UsdGeom.XformCache()

    def world(p):
        return xc.GetLocalToWorldTransform(stage.GetPrimAtPath(p))

    for unit in ("/World/Objects/oven", "/World/Objects/ovens/ovens_r0c0", "/World/Objects/ovens/ovens_r0c1"):
        body = world(f"{unit}/Asset/Geometry/Body")
        knob = world(f"{unit}/Asset/Geometry/Body/Knob")
        # where the knob is relative to the body is the same as in the asset itself
        rel = knob * body.GetInverse()
        assert rel.ExtractTranslation() == pytest.approx(Gf.Vec3d(0.1, -0.3, 0.8), abs=1e-6), unit
        assert UsdGeom.Xformable(stage.GetPrimAtPath(f"{unit}/Asset/Geometry/Body/Knob")).GetResetXformStack()
        assert stage.GetPrimAtPath(unit).GetCustomDataByKey("agentic_sim_world_gen:reset_parts") == 1
    # the oven at (3, 2) turned 90°: the knob 0.3 m in front (-y in the asset) is at +x of the body
    t = world("/World/Objects/oven/Asset/Geometry/Body/Knob").ExtractTranslation()
    b = world("/World/Objects/oven/Asset/Geometry/Body").ExtractTranslation()
    assert (t - b) == pytest.approx(Gf.Vec3d(0.3, 0.1, 0.8), abs=1e-6)
    assert b[0] == pytest.approx(3.0, abs=0.05) and b[1] == pytest.approx(2.0, abs=0.05)


def test_hung_objects_are_static(tmp_path, monkeypatch):
    """A hood hung from the ceiling or a unit hung on the wall has nothing holding it up in physics: its bodies are
    disabled (static colliders) like display stock."""
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    make_oven(tmp_path / "lib" / "oven")
    recs = build_index(tmp_path / "lib", tmp_path / "cache")
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: recs})())
    try:
        d = tmp_path / "s"
        service.create_scene({"name": "s", "room": {"width": 5, "depth": 4, "height": 2.6}, "objects": [
            {"id": "hood", "query": "oven", "position": [3.0, 2.0], "layout": {"ceiling": True}},
            {"id": "wall", "query": "oven", "layout": {"against_wall": "north", "wall_height": 1.0},
             "array": {"count": 2, "spacing": 0.1}},
            {"id": "floor", "query": "oven", "position": [1.0, 1.0]},
        ]}, d)
        service.compose_scene(d)
    finally:
        service.set_provider(None)
    stage = Usd.Stage.Open(str(d / "scene.usda"))
    for unit in ("/World/Objects/hood", "/World/Objects/wall/wall_r0c0", "/World/Objects/wall/wall_r0c1"):
        assert stage.GetPrimAtPath(unit).GetCustomDataByKey("agentic_sim_world_gen:hung") is True, unit
        assert UsdPhysics.RigidBodyAPI(stage.GetPrimAtPath(f"{unit}/Asset/Geometry/Body")).GetRigidBodyEnabledAttr().Get() is False
    assert not stage.GetPrimAtPath("/World/Objects/floor").GetCustomDataByKey("agentic_sim_world_gen:hung")
    assert UsdPhysics.RigidBodyAPI(stage.GetPrimAtPath("/World/Objects/floor/Asset/Geometry/Body")).GetRigidBodyEnabledAttr().Get() is not False


def make_rug(folder: Path) -> Path:
    """A 1 cm rug that is a rigid body, like SimReady's area rug."""
    folder.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(folder / "rug.usda"))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    root = UsdGeom.Xform.Define(stage, "/Model").GetPrim()
    stage.SetDefaultPrim(root)
    body = UsdGeom.Xform.Define(stage, "/Model/Geometry/Body").GetPrim()
    UsdPhysics.RigidBodyAPI.Apply(body)
    _cube(stage, "/Model/Geometry/Body/Mat", (1.6, 1.2, 0.01), (0, 0, 0.005))
    stage.GetRootLayer().Save()
    return folder / "rug.usda"


def test_rug_on_the_floor_is_static_and_sunk(tmp_path, monkeypatch):
    """A table standing on a rigid 1 cm rug was pushed up by it when physics started and what was on the table slid
    off: a thin floor cover is a static collider sunk so only 1 mm stays above the floor."""
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    make_rug(tmp_path / "lib" / "rug")
    make_oven(tmp_path / "lib" / "oven")
    recs = build_index(tmp_path / "lib", tmp_path / "cache")
    by = {r.name.split(".")[0]: r for r in recs}

    class P:
        name = "f"

        def search(self, q, limit=10, size=None):
            return [by["rug"]] if "rug" in q else [by["oven"]]

    service.set_provider(P())
    try:
        d = tmp_path / "s"
        service.create_scene({"name": "s", "room": {"width": 5, "depth": 4, "height": 2.6}, "objects": [
            {"id": "rug", "query": "rug", "position": [2.0, 2.0]},
            {"id": "oven", "query": "oven", "position": [4.0, 1.0]},
        ]}, d)
        service.compose_scene(d)
    finally:
        service.set_provider(None)
    stage = Usd.Stage.Open(str(d / "scene.usda"))
    rug = stage.GetPrimAtPath("/World/Objects/rug")
    assert rug.GetCustomDataByKey("agentic_sim_world_gen:floor_cover") is True
    assert UsdPhysics.RigidBodyAPI(stage.GetPrimAtPath("/World/Objects/rug/Asset/Geometry/Body")).GetRigidBodyEnabledAttr().Get() is False
    top = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default"]).ComputeWorldBound(rug).ComputeAlignedRange().GetMax()[2]
    assert top == pytest.approx(0.001, abs=1e-4)
    assert not stage.GetPrimAtPath("/World/Objects/oven").GetCustomDataByKey("agentic_sim_world_gen:floor_cover")


def test_remove_bodies_open_bodies(tmp_path):
    from agentic_sim_world_gen.usd import reset_parts
    stage = Usd.Stage.CreateNew(str(tmp_path / "s.usda"))
    UsdGeom.Xform.Define(stage, "/A")
    UsdGeom.Xform.Define(stage, "/B")
    bodies = [{"path": "Geometry/Top", "instance": None}, {"path": "Geometry/Door/Flap", "instance": "Geometry/Door"}]
    assert reset_parts.remove_bodies(stage, "/A", bodies) == 1
    assert reset_parts.remove_bodies(stage, "/B", bodies, open_bodies=True) == 1  # the return value is unchanged
    layer = stage.GetRootLayer()
    assert not layer.GetPrimAtPath("/A/Geometry/Top").HasInfo("instanceable")
    assert layer.GetPrimAtPath("/A/Geometry/Door").instanceable is False
    for p in ("/B/Geometry/Top", "/B/Geometry/Door/Flap", "/B/Geometry/Door"):
        assert layer.GetPrimAtPath(p).instanceable is False, p
    for p in ("/B/Geometry/Top", "/B/Geometry/Door/Flap"):
        assert "PhysicsRigidBodyAPI" in layer.GetPrimAtPath(p).GetInfo("apiSchemas").deletedItems


def _com_asset(path: Path, body_com=None, mesh_com=None) -> Path:
    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    root = UsdGeom.Xform.Define(stage, "/Model").GetPrim()
    stage.SetDefaultPrim(root)
    UsdPhysics.RigidBodyAPI.Apply(root)
    box = _cube(stage, "/Model/Box", (0.04, 0.1, 0.2), (0, 0, 0.1)).GetPrim()  # bbox centre z 0.1
    UsdPhysics.CollisionAPI.Apply(box)
    if body_com:
        root.CreateAttribute("physics:centerOfMass", Sdf.ValueTypeNames.Point3f).Set(Gf.Vec3f(*body_com))
    if mesh_com:
        box.CreateAttribute("physics:centerOfMass", Sdf.ValueTypeNames.Point3f).Set(Gf.Vec3f(*mesh_com))
    stage.GetRootLayer().Save()
    return path


def _com_of(tmp_path, **kw):
    from agentic_sim_world_gen.usd import reset_parts

    asset = _com_asset(tmp_path / "a.usda", **kw)
    bodies = reset_parts.scan_com(str(asset), tmp_path / "cache")
    scene = Usd.Stage.CreateInMemory()
    ref = scene.DefinePrim("/W/Asset")
    ref.GetReferences().AddReference(str(asset))
    reset_parts.set_com(scene, "/W/Asset", bodies)
    return bodies, ref, scene


def test_com_from_collider_bbox_center(tmp_path):
    bodies, ref, _scene = _com_of(tmp_path, mesh_com=(0, 0, 0.05))
    assert len(bodies) == 1 and bodies[0]["com"] == pytest.approx([0, 0, 0.1])
    assert ref.HasAPI(UsdPhysics.MassAPI)
    assert tuple(ref.GetAttribute("physics:centerOfMass").Get()) == pytest.approx((0, 0, 0.1))


def test_com_kept_when_body_has_one(tmp_path):
    bodies, ref, _scene = _com_of(tmp_path, body_com=(0, 0, 0.07), mesh_com=(0, 0, 0.05))
    assert bodies == []
    assert tuple(ref.GetAttribute("physics:centerOfMass").Get()) == pytest.approx((0, 0, 0.07))


def test_com_untouched_without_any_value(tmp_path):
    bodies, ref, _scene = _com_of(tmp_path)
    assert bodies == []
    assert not ref.HasAPI(UsdPhysics.MassAPI) and not ref.GetAttribute("physics:centerOfMass").HasAuthoredValue()


def _merge_asset(path: Path, n_cols=3, approx="convexHull", mass=True, label_only=False, nested=False,
                 instance=False, hide_body=False, body_in_instance=False, rot=0.0, cap_y=0.3, cap_xf=None, mpu=1.0,
                 root_xf=None, scale=1.0) -> Path:
    """A body (root) with n_cols collider meshes, one visible mesh (or a small label), optionally a nested cap body
    (at y = cap_y, under cap_xf = ops applied to the cap), the body mesh turned by rot degrees about z, or the body
    being the instanceable Geo prim itself."""
    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, mpu)  # the thresholds (2 mm, 1 mm) are metres
    root_xform = UsdGeom.Xform.Define(stage, "/Model")
    root = root_xform.GetPrim()
    for op, v in root_xf or []:
        getattr(root_xform, op)().Set(v)
    stage.SetDefaultPrim(root)
    holder = "/Proto" if instance else "/Model/Geo"  # instanceable needs a composition arc: Geo references /Proto
    holder_prim = UsdGeom.Xform.Define(stage, holder).GetPrim()
    body_prim = holder_prim if body_in_instance else root
    UsdPhysics.RigidBodyAPI.Apply(body_prim)
    if mass:
        body_prim.CreateAttribute("physics:mass", Sdf.ValueTypeNames.Float).Set(0.1)

    def mesh(p, size, at, rotate=0.0):
        m = UsdGeom.Mesh.Define(stage, p)
        m.CreatePointsAttr([Gf.Vec3f(x, y, z) for x in (-.5, .5) for y in (-.5, .5) for z in (-.5, .5)])
        m.CreateFaceVertexCountsAttr([4] * 6)
        m.CreateFaceVertexIndicesAttr([0, 1, 3, 2, 4, 6, 7, 5, 0, 4, 5, 1, 2, 3, 7, 6, 0, 2, 6, 4, 1, 5, 7, 3])
        xf = UsdGeom.Xformable(m)
        xf.AddTranslateOp().Set(Gf.Vec3d(*at) * scale)
        if rotate:
            xf.AddRotateZOp().Set(rotate)
        xf.AddScaleOp().Set(Gf.Vec3f(*size) * scale)
        return m.GetPrim()

    for i in range(n_cols):
        c = mesh(f"{holder}/Collider_{i}", (0.1, 0.1, 0.1), (0.1 * i, 0, 0.05))
        UsdPhysics.CollisionAPI.Apply(c)
        UsdPhysics.MeshCollisionAPI.Apply(c).CreateApproximationAttr(approx)
    body_mesh = mesh(f"{holder}/Body", (0.04, 0.04, 0.04) if label_only else (0.1 * n_cols, 0.1, 0.1),
                     (0.05 * (n_cols - 1), 0, 0.05), rot)
    if hide_body:
        UsdGeom.Imageable(body_mesh).CreateVisibilityAttr(UsdGeom.Tokens.invisible)
    if nested:
        cap_xform = UsdGeom.Xform.Define(stage, "/Model/Cap")
        cap = cap_xform.GetPrim()
        for op, v in cap_xf or []:
            getattr(cap_xform, op)().Set(v)
        UsdPhysics.RigidBodyAPI.Apply(cap)
        cap.CreateAttribute("physics:mass", Sdf.ValueTypeNames.Float).Set(0.01)
        for i in range(2):
            c = mesh(f"/Model/Cap/Collider_{i}", (0.05, 0.05, 0.05), (0, cap_y, 0.05 * i))
            UsdPhysics.CollisionAPI.Apply(c)
        mesh("/Model/Cap/Visual", (0.05, 0.05, 0.1), (0, cap_y, 0.025))
    if instance:
        geo = UsdGeom.Xform.Define(stage, "/Model/Geo").GetPrim()
        geo.GetReferences().AddInternalReference(holder)
        geo.SetInstanceable(True)
    stage.GetRootLayer().Save()
    return path


def _merge(tmp_path, **kw):
    from agentic_sim_world_gen.usd import reset_parts

    asset = _merge_asset(tmp_path / "m.usda", **kw)
    return asset, reset_parts.scan_merge(str(asset), tmp_path / "cache")


def test_merge_hulls_into_one_box(tmp_path):
    _asset, found = _merge(tmp_path)
    assert len(found) == 1
    e = found[0]
    assert {k: e[k] for k in ("body", "target", "instances", "disable")} == {
        "body": ".", "target": "Geo/Body", "instances": [],
        "disable": ["Geo/Collider_0", "Geo/Collider_1", "Geo/Collider_2"]}
    assert e["box"]["center"] == pytest.approx([0.1, 0, 0.05])
    assert e["box"]["size"] == pytest.approx([0.3, 0.1, 0.1])


@pytest.mark.parametrize("kw", [{"n_cols": 1}, {"approx": "sdf"}, {"mass": False}, {"label_only": True},
                                {"hide_body": True}])
def test_merge_left_alone(tmp_path, kw):
    assert _merge(tmp_path, **kw)[1] == []


def test_merge_separate_bodies_both_merged(tmp_path):
    """two bodies far apart (a bottle and its cap) are each merged; no longer 'two bodies -> nothing'."""
    from agentic_sim_world_gen.usd import reset_parts

    asset, found = _merge(tmp_path, nested=True)
    assert [e["body"] for e in found] == [".", "Cap"]
    assert reset_parts.merge_report(Usd.Stage.Open(str(asset)))["merged"] == [".", "Cap"]


def test_merge_nested_bodies_dropped(tmp_path):
    """the boxes of two bodies overlapping by more than 2 mm (nested trays) are both left as they were."""
    from agentic_sim_world_gen.usd import reset_parts

    asset, found = _merge(tmp_path, nested=True, cap_y=0.0)
    assert found == []
    report = reset_parts.merge_report(Usd.Stage.Open(str(asset)))
    assert report["overlap"] == [".", "Cap"] and report["merged"] == []


def test_merge_touching_bodies_kept(tmp_path):
    """Boxes touching or overlapping by 2 mm or less (a cap seated on a bottle) still merge."""
    # body box y -0.05..0.05; cap box y = cap_y - 0.025 .. cap_y + 0.025: overlap 1.5 mm at cap_y = 0.0735, 4 mm at 0.071
    assert [e["body"] for e in _merge(tmp_path, nested=True, cap_y=0.0735)[1]] == [".", "Cap"]
    (tmp_path / "b").mkdir()
    assert _merge(tmp_path / "b", nested=True, cap_y=0.071)[1] == []


def test_merge_rotate_then_scale_body_merged(tmp_path):
    """A body with its own rotate-then-non-uniform-scale (S*R) has orthogonal rows: not a shear, so it is merged."""
    xf = [("AddRotateZOp", 30.0), ("AddScaleOp", Gf.Vec3f(1, 2, 1))]
    assert [e["body"] for e in _merge(tmp_path, nested=True, cap_xf=xf)[1]] == [".", "Cap"]


def test_merge_sheared_body_dropped(tmp_path):
    """A parent's non-uniform scale over a rotated child (R*S: PhysX drops the shear) is left alone, also when the
    scale is on the asset root."""
    from agentic_sim_world_gen.usd import reset_parts

    asset, found = _merge(tmp_path, nested=True, cap_xf=[("AddRotateZOp", 30.0)],
                          root_xf=[("AddScaleOp", Gf.Vec3f(1, 2, 1))])
    assert [e["body"] for e in found] == ["."]
    assert reset_parts.merge_report(Usd.Stage.Open(str(asset)))["shear"] == ["Cap"]


def test_merge_threshold_follows_meters_per_unit_and_root_scale(tmp_path):
    """The 2 mm overlap threshold is in metres: a cm asset (metersPerUnit 0.01) or one scaled 0.01 at its root
    keeps it. The geometry is the metre test scaled up 100x (scale=100); 1.5 mm overlap merges, 4 mm does not."""
    def asset(sub, cap_y, **kw):
        (tmp_path / sub).mkdir()
        return _merge(tmp_path / sub, nested=True, cap_y=cap_y, **kw)[1]

    assert [e["body"] for e in asset("a", 0.0735, mpu=0.01, scale=100.0)] == [".", "Cap"]
    assert asset("b", 0.071, mpu=0.01, scale=100.0) == []
    xf = [("AddScaleOp", Gf.Vec3f(0.01, 0.01, 0.01))]
    assert [e["body"] for e in asset("c", 0.0735, root_xf=xf, scale=100.0)] == [".", "Cap"]
    assert asset("d", 0.071, root_xf=xf, scale=100.0) == []


def test_merge_scaled_body_without_rotation_kept(tmp_path):
    xf = [("AddScaleOp", Gf.Vec3f(1, 2, 1))]
    assert [e["body"] for e in _merge(tmp_path, nested=True, cap_y=0.15, cap_xf=xf)[1]] == [".", "Cap"]


def test_merge_box_follows_body_axes_for_rotated_mesh(tmp_path):
    """a mesh turned 45 deg gets the box of its points in the body's frame, and the Cube has no rotation
    (PhysX's boundingCube would tilt with the mesh)."""
    from agentic_sim_world_gen.usd import reset_parts

    asset, found = _merge(tmp_path, rot=45.0)
    assert found[0]["box"]["size"] == pytest.approx([0.4 / 2 ** 0.5] * 2 + [0.1])
    scene = Usd.Stage.CreateInMemory()
    scene.DefinePrim("/W/Asset").GetReferences().AddReference(str(asset))
    reset_parts.merge_colliders(scene, "/W/Asset", found)
    cube = scene.GetPrimAtPath("/W/Asset/agentic_sim_world_gen_box")
    assert UsdGeom.Xformable(cube).GetXformOpOrderAttr().Get() == ["xformOp:translate", "xformOp:scale"]
    m = UsdGeom.Xformable(cube).GetLocalTransformation()
    assert [m.GetRow3(i).GetNormalized() for i in range(3)] == [Gf.Vec3d(1, 0, 0), Gf.Vec3d(0, 1, 0), Gf.Vec3d(0, 0, 1)]


def test_merge_existing_box_prim_left_alone(tmp_path):
    from agentic_sim_world_gen.usd import reset_parts

    asset = _merge_asset(tmp_path / "m.usda")
    stage = Usd.Stage.Open(str(asset))
    UsdGeom.Cube.Define(stage, "/Model/agentic_sim_world_gen_box")
    stage.GetRootLayer().Save()
    assert reset_parts.scan_merge(str(asset), tmp_path / "cache") == []
    assert reset_parts.merge_report(stage)["name"] == ["."]


def _bind_physics(stage, prim_path: str, material: str) -> None:
    from pxr import UsdShade

    UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath(prim_path)).Bind(
        UsdShade.Material(stage.GetPrimAtPath(material)), UsdShade.Tokens.weakerThanDescendants, "physics")


def _with_materials(tmp_path, bindings: dict[str, str], target: str | None = None):
    """_merge_asset plus physics materials /Model/Mats/<name>, bound per collider (Collider_<i> -> name)."""
    from agentic_sim_world_gen.usd import reset_parts

    asset = _merge_asset(tmp_path / "m.usda")
    stage = Usd.Stage.Open(str(asset))
    for name in {*bindings.values(), *([target] if target else [])}:
        _material(stage, f"/Model/Mats/{name}")
    for col, name in bindings.items():
        _bind_physics(stage, f"/Model/Geo/{col}", f"/Model/Mats/{name}")
    if target:
        _bind_physics(stage, "/Model/Geo/Body", f"/Model/Mats/{target}")
    stage.GetRootLayer().Save()
    return asset, reset_parts.scan_merge(str(asset), tmp_path / "cache")


def _material(stage, path):
    from pxr import UsdShade

    return UsdShade.Material.Define(stage, path)


def test_merge_common_physics_material(tmp_path):
    asset, found = _with_materials(tmp_path, {f"Collider_{i}": "Rubber" for i in range(3)})
    assert found[0]["material"] == "Mats/Rubber"
    from agentic_sim_world_gen.usd import reset_parts

    scene = Usd.Stage.CreateInMemory()
    scene.DefinePrim("/W/Asset").GetReferences().AddReference(str(asset))
    reset_parts.merge_colliders(scene, "/W/Asset", found)
    rel = scene.GetPrimAtPath("/W/Asset/agentic_sim_world_gen_box").GetRelationship("material:binding:physics")
    assert rel.GetTargets() == [Sdf.Path("/W/Asset/Mats/Rubber")]


def test_merge_mixed_physics_material_not_carried(tmp_path):
    _asset, found = _with_materials(tmp_path, {"Collider_0": "A", "Collider_1": "B", "Collider_2": "A"})
    assert len(found) == 1 and "material" not in found[0]


def test_merge_material_carried_even_if_mesh_has_one(tmp_path):
    """The mesh is no longer the collider (the Cube is), so its own physics material does not matter."""
    _asset, found = _with_materials(tmp_path, {f"Collider_{i}": "Rubber" for i in range(3)}, target="Own")
    assert found[0]["material"] == "Mats/Rubber"


def test_merge_colliders_written(tmp_path):
    from agentic_sim_world_gen.usd import reset_parts

    asset, found = _merge(tmp_path, instance=True)
    assert found[0]["instances"] == ["Geo"]
    scene = Usd.Stage.CreateInMemory()
    ref = scene.DefinePrim("/W/Asset")
    ref.GetReferences().AddReference(str(asset))
    assert scene.GetPrimAtPath("/W/Asset/Geo").IsInstance()
    assert reset_parts.merge_colliders(scene, "/W/Asset", found) == 1
    assert scene.GetPrimAtPath("/W/Asset/Geo").IsInstance() is False
    for i in range(3):
        assert scene.GetPrimAtPath(f"/W/Asset/Geo/Collider_{i}").GetAttribute("physics:collisionEnabled").Get() is False
    _check_cube(scene, "/W/Asset/agentic_sim_world_gen_box", found[0]["box"])
    # the visual mesh is not written to
    assert scene.GetRootLayer().GetPrimAtPath("/W/Asset/Geo/Body") is None
    assert "PhysicsCollisionAPI" not in scene.GetPrimAtPath("/W/Asset/Geo/Body").GetAppliedSchemas()


def _check_cube(scene, path, box):
    layer = scene.GetRootLayer()
    spec = layer.GetPrimAtPath(path)
    assert spec.specifier == Sdf.SpecifierDef and spec.typeName == "Cube"
    # PhysxCollisionAPI is not a registered schema in usd-core: check the authored list
    assert list(spec.GetInfo("apiSchemas").prependedItems) == ["PhysicsCollisionAPI", "PhysxCollisionAPI"]
    c = scene.GetPrimAtPath(path)
    assert c.GetAttribute("size").Get() == 1.0
    assert c.GetAttribute("purpose").Get() == "guide"
    assert c.GetAttribute("physics:collisionEnabled").Get() is True
    assert c.GetAttribute("physxCollision:contactOffset").Get() == pytest.approx(0.002)
    assert c.GetAttribute("physxCollision:restOffset").Get() == 0.0
    assert tuple(c.GetAttribute("xformOp:translate").Get()) == pytest.approx(box["center"])
    assert tuple(c.GetAttribute("xformOp:scale").Get()) == pytest.approx(box["size"])
    assert tuple(UsdGeom.Cube(c).GetExtentAttr().Get()[1]) == (.5, .5, .5)


def test_merge_colliders_cube_inside_instance(tmp_path):
    """a body that is itself an instance is opened and gets a def Cube below it."""
    from agentic_sim_world_gen.usd import reset_parts

    asset, found = _merge(tmp_path, instance=True, body_in_instance=True)
    assert found[0]["body"] == "Geo" and found[0]["instances"] == ["Geo"]
    scene = Usd.Stage.CreateInMemory()
    scene.DefinePrim("/W/Asset").GetReferences().AddReference(str(asset))
    assert scene.GetPrimAtPath("/W/Asset/Geo").IsInstance()
    assert reset_parts.merge_colliders(scene, "/W/Asset", found) == 1
    assert scene.GetPrimAtPath("/W/Asset/Geo").IsInstance() is False
    _check_cube(scene, "/W/Asset/Geo/agentic_sim_world_gen_box", found[0]["box"])


def test_merge_colliders_keeps_cube_off_the_mesh_api_list(tmp_path):
    from agentic_sim_world_gen.usd import reset_parts

    asset, found = _merge(tmp_path)
    scene = Usd.Stage.CreateInMemory()
    scene.DefinePrim("/W/Asset").GetReferences().AddReference(str(asset))
    layer = scene.GetEditTarget().GetLayer()
    Sdf.CreatePrimInLayer(layer, "/W/Asset/Geo/Body").SetInfo(
        "apiSchemas", Sdf.TokenListOp.Create(prependedItems=["SomeOtherAPI"]))
    reset_parts.merge_colliders(scene, "/W/Asset", found)
    assert list(layer.GetPrimAtPath("/W/Asset/Geo/Body").GetInfo("apiSchemas").prependedItems) == ["SomeOtherAPI"]


def test_stock_com_still_finds_body_after_merge(tmp_path):
    """The Cube is a collider of the body too; com_paths (_stock_com) must pick the same body and centre
    once the original colliders are disabled."""
    from agentic_sim_world_gen.usd import reset_parts

    asset = _merge_asset(tmp_path / "m.usda")
    stage = Usd.Stage.Open(str(asset))
    stage.GetPrimAtPath("/Model/Geo/Collider_0").CreateAttribute(
        "physics:centerOfMass", Sdf.ValueTypeNames.Point3f).Set(Gf.Vec3f(0, 0, 0.05))
    stage.GetRootLayer().Save()
    before = reset_parts.com_paths(stage)
    assert [b["path"] for b in before] == ["."]
    stage.SetEditTarget(stage.GetSessionLayer())
    reset_parts.merge_colliders(stage, "/Model", reset_parts.merge_paths(stage))
    # merge_colliders is written for a scene (paths below the reference): here the root is the asset's own prim
    after = reset_parts.com_paths(stage)
    assert [b["path"] for b in after] == ["."]
    assert after[0]["com"] == pytest.approx(before[0]["com"])
