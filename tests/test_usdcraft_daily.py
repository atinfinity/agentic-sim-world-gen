"""USDCraft-Daily-10K: the second index of the usdcraft source, and its soft objects as one rigid body."""

import gzip
import hashlib
import json
import math
from pathlib import Path

import pytest
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

from agentic_sim_world_gen import service
from agentic_sim_world_gen import usdcraft as uc
from agentic_sim_world_gen import usdcraft_soft as us
from agentic_sim_world_gen.assets.providers.usdcraft import USDCraftProvider

REV = "f798edbf3bbb97f9befe4c0d9fa5fccc799809bf"
CUSHION = "deformable/F04_soft_filled/V0395_wedge_pillow/02_a_soft_foam_cushion"
MAT = "deformable/F02_home_textiles/V1486_cross_stitch_aida_cloth/r2_02_a_cream_linen_cloth"
CABLE = "deformable/F08_cables_ropes_chains_springs/V0756_cable_lock/04_a_short_cable_lock"
BOX = "deformable/F07_paper_film/V1000_gift_box/01_a_gift_box"


def _row(oid, path, category, title, mechanisms):
    return {"object_id": oid, "path": path, "family": path.split("/")[1][:3], "category_id": path.split("/")[2][:5],
            "category": category, "title": title, "mechanisms": mechanisms, "part_count": "3", "joint_count": "1",
            "physx_sha256": "", "prompt": title}


ROWS = {
    CUSHION: _row("ds2_V0395_02", CUSHION, "Wedge Pillow",
                  "A soft foam cushion about 50 cm long with a zip on its back edge and piping all around", "RIGID|VOLUME"),
    MAT: _row("ds2_V1486_02", MAT, "Cross Stitch Aida Cloth", "A cream linen cloth, 45 by 35 cm", "SURFACE"),
    CABLE: _row("ds2_V0756_04", CABLE, "Cable Lock", "A short clear coated cable lock 60 cm long with two keys", "RIGID|ROD"),
    BOX: _row("ds2_V1000_01", BOX, "Gift Box", "A gift box with a lid", "RIGID"),
}


def _stage(path: Path):
    st = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(st, "Z")
    UsdGeom.SetStageMetersPerUnit(st, 1.0)
    root = UsdGeom.Xform.Define(st, "/Asset")
    st.SetDefaultPrim(root.GetPrim())
    for n in ("Links", "Joints", "Attachments"):
        UsdGeom.Scope.Define(st, f"/Asset/{n}")
    return st


def _slab(st, path, low, high, purpose=None):
    m = UsdGeom.Mesh.Define(st, path)
    m.CreatePointsAttr([Gf.Vec3f(x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])])
    m.CreateFaceVertexCountsAttr([4, 4])
    m.CreateFaceVertexIndicesAttr([0, 1, 3, 2, 4, 5, 7, 6])
    if purpose:
        m.CreatePurposeAttr(purpose)
    return m.GetPrim()


def _soft(st, name, low, high, mass):
    """A deformable body as the dataset writes one: a visible mesh and a guide mesh that is simulated."""
    body = UsdGeom.Xform.Define(st, f"/Asset/Links/{name}").GetPrim()
    for a in ("OmniPhysicsDeformableBodyAPI", "PhysxSurfaceDeformableBodyAPI"):
        body.AddAppliedSchema(a)
    body.CreateAttribute("omniphysics:mass", Sdf.ValueTypeNames.Float).Set(mass)
    _slab(st, f"/Asset/Links/{name}/mesh", low, high).AddAppliedSchema("OmniPhysicsDeformablePoseAPI:default")
    sim = _slab(st, f"/Asset/Links/{name}/simulation", low, high, "guide")
    for a in ("OmniPhysicsSurfaceDeformableSimAPI", "PhysicsCollisionAPI", "PhysxCollisionAPI"):
        sim.AddAppliedSchema(a)
    mat = st.DefinePrim("/Asset/PhysicsMaterials/cloth", "Material")
    sim.CreateRelationship("material:binding:physics").SetTargets([mat.GetPath()])


def _rigid(st, name, low, high, mass):
    body = UsdGeom.Xform.Define(st, f"/Asset/Links/{name}").GetPrim()
    UsdPhysics.RigidBodyAPI.Apply(body)
    if mass is not None:
        UsdPhysics.MassAPI.Apply(body).CreateMassAttr(mass)
    _slab(st, f"/Asset/Links/{name}/mesh", low, high)
    UsdPhysics.CollisionAPI.Apply(_slab(st, f"/Asset/Links/{name}/collision", low, high, "guide"))
    return body


def _cushion(path, zip_mass=0.02):
    st = _stage(path)
    _soft(st, "foam", (-0.25, -0.2, 0), (0.25, 0.2, 0.1), 0.3)
    _rigid(st, "zip", (-0.1, 0.2, 0.04), (0.1, 0.205, 0.06), zip_mass).AddAppliedSchema("PhysicsFilteredPairsAPI")
    st.DefinePrim("/Asset/Attachments/a", "Scope").AddAppliedSchema("PhysxAutoDeformableAttachmentAPI")
    st.Save()


def _mat(path):
    st = _stage(path)
    _soft(st, "cloth", (-0.225, -0.175, 0.0004), (0.225, 0.175, 0.0004), 0.03)
    st.Save()


def _cable(path, joint="PhysicsJoint"):
    st = _stage(path)
    for i in range(3):
        b = _rigid(st, f"seg_{i}", (0.1 * i, 0, 0), (0.1 * i + 0.1, 0.01, 0.01), 0.01)
        if i == 0:
            UsdPhysics.ArticulationRootAPI.Apply(b)
            b.AddAppliedSchema("PhysxArticulationAPI")
    st.DefinePrim("/Asset/Joints/j0", joint)
    st.Save()


def _made(tmp_path, make, **kw):
    make(tmp_path / "model.usdc", **kw)
    before = (tmp_path / "model.usdc").read_bytes()
    entry = us.write(tmp_path)
    assert (tmp_path / "model.usdc").read_bytes() == before
    return entry, Usd.Stage.Open(str(tmp_path / entry))


def _having(st, api):
    return [p.GetPath().pathString for p in st.Traverse() if p.HasAPI(api)]


def test_a_cushion_is_one_rigid_body(tmp_path):
    entry, st = _made(tmp_path, _cushion)
    assert entry == us.NAME and st.GetRootLayer().subLayerPaths == ["./model.usdc"]
    assert (UsdGeom.GetStageUpAxis(st), UsdGeom.GetStageMetersPerUnit(st)) == ("Z", 1.0)
    assert _having(st, UsdPhysics.RigidBodyAPI) == ["/Asset"]
    assert st.GetDefaultPrim().GetAttribute("physics:mass").Get() == pytest.approx(0.32)
    # the visible foam gets a hull, the simulated guide mesh no longer collides, the zip keeps its collider
    assert _having(st, UsdPhysics.CollisionAPI) == ["/Asset/Links/foam/mesh", "/Asset/Links/zip/collision",
                                                    "/Asset/soft_foot"]
    assert st.GetPrimAtPath("/Asset/Links/foam/mesh").GetAttribute("physics:approximation").Get() == "convexHull"
    left = [a for p in st.Traverse() for a in us._apis(p)]
    assert not [a for a in left if "eformable" in a or "FilteredPairs" in a]
    assert not st.GetPrimAtPath("/Asset/Links/foam/simulation").GetRelationship("material:binding:physics").GetTargets()
    assert not st.GetPrimAtPath("/Asset/Attachments/a").IsActive()
    assert uc.measure(tmp_path / entry) == uc.measure(tmp_path / "model.usdc")


def test_no_mass_when_a_part_has_none(tmp_path):
    _, st = _made(tmp_path, _cushion, zip_mass=None)
    assert not st.GetDefaultPrim().HasAPI(UsdPhysics.MassAPI)  # PhysX works one out of the colliders


def test_no_mass_when_it_cannot_be(tmp_path):
    _, st = _made(tmp_path, _cushion, zip_mass=600.0)
    assert not st.GetDefaultPrim().HasAPI(UsdPhysics.MassAPI)
    assert us.believable(0.3, (0, 0, 0), (0.45, 0.35, 0)) and not us.believable(278, (0, 0, 0), (0.18, 0.16, 0.03))


def test_a_flat_cloth_gets_a_box_below_it(tmp_path):
    entry, st = _made(tmp_path, _mat)
    assert _having(st, UsdPhysics.CollisionAPI) == ["/Asset/soft_collider_0"]
    cube = st.GetPrimAtPath("/Asset/soft_collider_0")
    box = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["guide"]).ComputeWorldBound(cube).ComputeAlignedRange()
    want = uc.measure(tmp_path / entry)
    assert want[1][2] - want[0][2] == pytest.approx(us.THIN) and want[1][2] == pytest.approx(0.0004)
    assert list(box.GetMin()) == pytest.approx(want[0], abs=1e-6) and list(box.GetMax()) == pytest.approx(want[1], abs=1e-6)


def _pebble(path, height=0.1):
    """A round-bottomed soft object, 0.4 m wide."""
    st = _stage(path)
    _soft(st, "body", (0, 0, 0), (1, 1, 1), 0.3)
    pts = [Gf.Vec3f(0.2 * math.sin(a) * math.cos(b), 0.2 * math.sin(a) * math.sin(b), height / 2 * (1 - math.cos(a)))
           for a in [math.pi * k / 40 for k in range(41)] for b in [math.pi * k / 20 for k in range(40)]]
    UsdGeom.Mesh(st.GetPrimAtPath("/Asset/Links/body/mesh")).GetPointsAttr().Set(pts)
    st.Save()


def test_a_round_bottom_gets_a_foot(tmp_path):
    entry, st = _made(tmp_path, _pebble)
    box = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["guide"]).ComputeWorldBound(
        st.GetPrimAtPath("/Asset/soft_foot")).ComputeAlignedRange()
    assert (box.GetMin()[2], box.GetMax()[2]) == pytest.approx((0, us.THIN), abs=1e-6)
    x, y, _ = box.GetSize()
    assert 0.2 < x < 0.25 and x == pytest.approx(y)  # a tenth of the way up
    assert uc.measure(tmp_path / entry) == uc.measure(tmp_path / "model.usdc")


def test_a_ball_rolls(tmp_path):
    _, st = _made(tmp_path, _pebble, height=0.4)
    assert not st.GetPrimAtPath("/Asset/soft_foot").IsValid()


def test_a_cable_is_one_rigid_body(tmp_path):
    entry, st = _made(tmp_path, _cable)
    assert entry == us.NAME and _having(st, UsdPhysics.RigidBodyAPI) == ["/Asset"]
    assert not _having(st, UsdPhysics.ArticulationRootAPI) and not st.GetPrimAtPath("/Asset/Joints/j0").IsActive()
    assert len(_having(st, UsdPhysics.CollisionAPI)) == 3


def test_a_lid_on_a_hinge_keeps_its_physics(tmp_path):
    entry, st = _made(tmp_path, _cable, joint="PhysicsRevoluteJoint")
    assert entry == "model.usdc" and not (tmp_path / us.NAME).exists()
    assert len(_having(st, UsdPhysics.RigidBodyAPI)) == 3


def test_the_surface_of_a_garment_not_its_rivet(tmp_path):
    st = _stage(tmp_path / "a.usda")
    m = UsdGeom.Mesh.Define(st, "/Asset/cloth")  # two sheets of one face each
    m.CreatePointsAttr([Gf.Vec3f(x, y, z) for z in (0.0, 0.008) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))])
    m.CreateFaceVertexCountsAttr([4, 4])
    m.CreateFaceVertexIndicesAttr(list(range(8)))
    _slab(st, "/Asset/rivet", (0.5, 0.5, 0.005), (0.51, 0.51, 0.013))
    _slab(st, "/Asset/guide", (0, 0, 0), (1, 1, 1), "guide")
    st.Save()
    assert us.proud(tmp_path / "a.usda") == pytest.approx(0.005, abs=1e-6)


def test_the_surface_is_measured_once(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(us, "proud", lambda f: calls.append(f) or 0.0043)
    assert [us.proud_kept(tmp_path / "a.usda") for _ in range(2)] == [0.0043, 0.0043] and len(calls) == 1
    (tmp_path / "surface.json").write_text("[]")
    assert us.proud_kept(tmp_path / "a.usda") == 0.0043 and len(calls) == 2
    assert us.proud_kept(tmp_path / "none" / "a.usda") == 0.0043  # nowhere to keep it


def test_the_surface_of_a_pile_is_not_its_tips(tmp_path):
    st = _stage(tmp_path / "a.usda")
    n = 41
    m = UsdGeom.Mesh.Define(st, "/Asset/pile")  # ridges: up at the even columns, down at the odd ones
    m.CreatePointsAttr([Gf.Vec3f(x / 40, y / 40, 0.0 if x % 2 else 0.01) for x in range(n) for y in range(n)])
    m.CreateFaceVertexCountsAttr([4] * (n - 1) ** 2)
    m.CreateFaceVertexIndicesAttr([k for x in range(n - 1) for y in range(n - 1)
                                   for k in (x * n + y, (x + 1) * n + y, (x + 1) * n + y + 1, x * n + y + 1)])
    st.Save()
    assert us.proud(tmp_path / "a.usda") == pytest.approx(0.009, abs=5e-4)


def test_writing_twice(tmp_path):
    entry, _ = _made(tmp_path, _cushion)
    stamp = (tmp_path / entry).stat().st_mtime_ns
    assert us.write(tmp_path) == entry and (tmp_path / entry).stat().st_mtime_ns == stamp


@pytest.fixture
def ds(tmp_path, monkeypatch):
    """The four objects behind a faked Hugging Face, and an index of them."""
    src, data, recs = tmp_path / "_src", {}, []
    src.mkdir()
    for i, (path, make) in enumerate(((CUSHION, _cushion), (MAT, _mat), (CABLE, _cable), (BOX, _cable))):
        f = src / f"{i}.usdc"
        make(f, **({"joint": "PhysicsRevoluteJoint"} if path == BOX else {}))
        blob = f.read_bytes()
        sha = hashlib.sha256(blob).hexdigest()
        base = f"{uc.DAILY_BASE}{REV}/{path}/"
        data[base + uc.ENTRY] = blob
        data[base + "meta.json"] = json.dumps({"object_id": ROWS[path]["object_id"], "assets": {
            "physx": {"sha256": sha, "files": [uc.ENTRY]}}}).encode()
        recs.append({**uc.from_manifest(ROWS[path], REV), "sha256": sha, "bbox": uc.measure(f), "mass": 0.3,
                     "size_source": "measured", "soft": path != BOX})
    idx = tmp_path / "daily.jsonl.gz"
    with gzip.open(idx, "wt", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in recs)
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_USDCRAFT_INDEX", str(idx))
    monkeypatch.setattr(uc, "_get", lambda url, timeout: data[url])
    return idx


def test_paths_and_urls():
    r = uc.from_manifest(ROWS[MAT], REV)  # a second-round object: r2_02_...
    uri = uc.uri_of(r)
    assert uri == f"https://huggingface.co/datasets/nvidia/USDCraft-Daily-10K/resolve/{REV}/{MAT}/physx/model.usdc"
    assert uc.parse_uri(uri) == (REV, MAT)
    assert uc.parse_uri(uri.replace("Daily-", "")) is None  # the object is not in that dataset
    for bad in ("deformable/F04_soft/../../x", "deformable/F04_soft_filled/V0395_x", "other/F04_a/V0395_b/02_c"):
        assert uc.from_manifest({**ROWS[MAT], "path": bad}, REV) is None


@pytest.mark.parametrize(("title", "want"), [
    ("A single gingham tablecloth in red, 1.5 m square", "gingham tablecloth"),
    ("A 30 cm long sheet of air column wrap", "30 cm long sheet of air column wrap"),
    ("A pair of child's cotton jersey pajama pants about 60 cm long", "child's cotton jersey pajama pants"),
    ("A flat-woven rug.", "flat-woven rug")])
def test_daily_title(title, want):
    assert uc.daily_title(title) == want


def test_records(ds):
    got = {r.name: r for r in USDCraftProvider().records()}
    c = got["ds2_V0395_02"]
    assert (c.semantic_class, c.mass_kg, c.rigid_body_count) == ("wedge pillow", 0.3, 1)
    assert c.tags == ["soft foam cushion", "wedge pillow", "soft", "filled"]
    assert "soft" not in got["ds2_V1000_01"].tags and got["ds2_V1000_01"].rigid_body_count == 3
    assert [r.name for r in USDCraftProvider().search("cable lock")][:1] == ["ds2_V0756_04"]


def test_both_indexes_are_searched(monkeypatch):
    monkeypatch.delenv("AGENTIC_SIM_WORLD_GEN_USDCRAFT_INDEX", raising=False)
    names = {r.name[:3] for r in USDCraftProvider().records()}
    assert names == {"ds_", "ds2", "ds3"}
    paths = [r["path"] for r in uc.records()]
    assert len(set(paths)) == len(paths) and all(uc.PATH_RE.match(p) for p in paths)
    assert "usdcraft" not in service.source_names(None)


def test_scene(ds, tmp_path):
    spec = {"name": "den", "room": {"width": 4.0, "depth": 4.0, "height": 2.4}, "objects": [
        {"id": "cushion", "query": "wedge pillow", "position": [1.0, 1.0]},
        {"id": "cloth", "query": "cross stitch aida cloth", "position": [3.0, 1.0]},
        {"id": "gift", "query": "gift box", "position": [3.0, 3.0]}]}
    service.set_provider(USDCraftProvider())
    try:
        service.create_scene(spec, tmp_path / "scene")
        res = service.compose_scene(tmp_path / "scene")
        lic = service.license_report(tmp_path / "scene")
    finally:
        service.set_provider(None)
    st = Usd.Stage.Open(res["usd"])
    files = {}
    for o in ("cushion", "cloth", "gift"):
        refs = st.GetPrimAtPath(f"/World/Objects/{o}/Asset").GetMetadata("references").GetAddedOrExplicitItems()
        files[o] = refs[0].assetPath.rsplit("/", 1)[1]
        assert not st.GetPrimAtPath(f"/World/Objects/{o}/Collider").IsValid()
    assert files == {"cushion": us.NAME, "cloth": us.NAME, "gift": "model.usdc"}
    # a sheet on the floor is a floor cover: static, and seen 1 mm above the floor
    cloth = st.GetPrimAtPath("/World/Objects/cloth")
    box = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default"]).ComputeWorldBound(cloth).ComputeAlignedRange()
    assert box.GetMin()[2] == pytest.approx(0.001, abs=1e-5)
    assert st.GetPrimAtPath("/World/Objects/cloth/Asset").GetAttribute("physics:rigidBodyEnabled").Get() is False
    assert lic["assets"]["Apache-2.0"][0]["source"] == "https://huggingface.co/datasets/nvidia/USDCraft-Daily-10K"


def test_what_stands_on_a_mat_is_not_pushed_up(ds, tmp_path, monkeypatch):
    """A mat seen higher than COVER_TOP keeps its collider 1 mm above the floor."""
    monkeypatch.setattr(uc, "proud", lambda uri: 0.0004)
    service.set_provider(USDCraftProvider())
    try:
        service.create_scene({"name": "den", "room": {"width": 4.0, "depth": 4.0, "height": 2.4}, "objects": [
            {"id": "cloth", "query": "cross stitch aida cloth", "position": [3.0, 1.0]}]}, tmp_path / "scene")
        st = Usd.Stage.Open(service.compose_scene(tmp_path / "scene")["usd"])
    finally:
        service.set_provider(None)
    cloth = st.GetPrimAtPath("/World/Objects/cloth")
    on = [p for p in Usd.PrimRange(cloth) if p.HasAPI(UsdPhysics.CollisionAPI)
          and UsdPhysics.CollisionAPI(p).GetCollisionEnabledAttr().Get() is not False]
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default", "guide"])
    assert [p.GetName() for p in on] == ["Collider"]
    assert cache.ComputeWorldBound(on[0]).ComputeAlignedRange().GetMax()[2] == pytest.approx(0.001, abs=1e-5)
    seen = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default"]).ComputeWorldBound(cloth).ComputeAlignedRange()
    assert seen.GetMax()[2] == pytest.approx(0.0014, abs=1e-5)


def test_a_run_that_was_cut_off(tmp_path):
    f = tmp_path / "m.jsonl"
    f.write_text('{"id": "a", "sha_ok": true}\n{"id": "b", "sha_ok": false}\n\n{"id": "c", "sha')
    assert list(_builder().read_measured(f)) == ["a", "b"]  # b is measured again for its sha256


def _builder():
    import importlib.util

    f = Path(__file__).resolve().parents[1] / "scripts" / "build_usdcraft_daily_index.py"
    mod = importlib.util.module_from_spec(sp := importlib.util.spec_from_file_location("build_daily", f))
    sp.loader.exec_module(mod)
    return mod


def test_what_the_index_leaves_out():
    mod = _builder()
    ok = {"sha_ok": True, "bbox": [[0, 0, 0], [1, 1, 1]]}
    assert mod.why_not(ok) is None
    assert mod.why_not(None) == "not measured"
    assert mod.why_not({**ok, "sha_ok": False}) == "sha256 differs"
    assert mod.why_not({**ok, "bbox": None}) == "no visible geometry"
    assert mod.why_not({**ok, "bbox": [[0, 0, 0], [31, 1, 1]]}) == "31.0 m large"
