"""USDCraft-10K: index records, provider, download of one object into the cache, USD in the scene, licenses."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest
from pxr import Gf, Usd, UsdGeom, UsdPhysics

from agentic_sim_world_gen import service
from agentic_sim_world_gen import usdcraft as uc
from agentic_sim_world_gen.assets.providers.base import SizeFilter
from agentic_sim_world_gen.assets.providers.composite import CompositeProvider
from agentic_sim_world_gen.assets.providers.usdcraft import USDCraftProvider
from agentic_sim_world_gen.origin import origin

REV = "6fbffb56c443237ddae9f6c7a05b72263fd1469e"
FRIDGE = "rigid/kitchen_dining/R002_refrigerator/03_compact_mini_fridge"


def _row(oid, path, title, prompt, cat="Refrigerator", cid="R002", joints="revolute"):
    return {"object_id": oid, "path": path, "group": "kitchen_dining", "category_id": cid, "category": cat,
            "title": title, "physics_type": "articulated", "part_count": "4", "joint_count": "2",
            "joint_types": joints, "has_textures": "false", "physx_sha256": "", "prompt": prompt}


ROWS = [
    _row("ds_R002_01", "rigid/kitchen_dining/R002_refrigerator/01_top_freezer_refrigerator", "Top-Freezer Refrigerator",
         "Top-freezer refrigerator, 60 x 70 x 170 cm, in white steel. Two doors swing on vertical hinges."),
    _row("ds_R002_03", FRIDGE, "Compact Mini Fridge", "Compact mini fridge, 48 x 50 x 85 cm, with one door."),
    _row("ds_R002_04", "rigid/kitchen_dining/R002_refrigerator/04_side_by_side_refrigerator",
         "Side-by-Side Refrigerator", "A tall side-by-side refrigerator with two doors."),  # no size in the prompt
    _row("ds_R001_02", "rigid/kitchen_dining/R001_microwave_oven/02_stainless_inverter_microwave",
         "Stainless Inverter Microwave", "Stainless microwave oven, 52 x 41 x 31 cm.", cat="Microwave Oven",
         cid="R001", joints="prismatic|revolute"),
]


def _usdc(path: Path, size=(0.48, 0.5, 0.85)) -> bytes:
    """A small USDCraft-like object: /Asset with a body link (rigid body, collider) and a texture reference."""
    st = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(st, "Z")
    UsdGeom.SetStageMetersPerUnit(st, 1.0)
    root = UsdGeom.Xform.Define(st, "/Asset")
    st.SetDefaultPrim(root.GetPrim())
    UsdGeom.Xform.Define(st, "/Asset/Links")
    link = UsdGeom.Xform.Define(st, "/Asset/Links/body")
    UsdPhysics.RigidBodyAPI.Apply(link.GetPrim())
    UsdPhysics.ArticulationRootAPI.Apply(link.GetPrim())
    m = UsdGeom.Mesh.Define(st, "/Asset/Links/body/box")
    UsdPhysics.CollisionAPI.Apply(m.GetPrim())
    w, d, h = size
    m.CreatePointsAttr([Gf.Vec3f(x * w / 2, y * d / 2 - 0.02, z * h) for x in (-1, 1) for y in (-1, 1) for z in (0, 1)])
    m.CreateFaceVertexCountsAttr([4, 4])
    m.CreateFaceVertexIndicesAttr([0, 1, 3, 2, 4, 5, 7, 6])
    st.GetRootLayer().Save()
    return path.read_bytes()


@pytest.fixture
def ds(tmp_path, monkeypatch):
    """An index of four objects (the mini fridge measured) and the files of the mini fridge, faked: URL -> bytes."""
    src = tmp_path / "_src"
    src.mkdir()
    usdc, tex = _usdc(src / "model.usdc"), b"\x89PNGdecal"
    recs = [uc.from_manifest(r, REV) for r in ROWS]
    recs[1]["bbox"], recs[1]["size_source"] = [[-0.24, -0.27, 0.0], [0.24, 0.23, 0.85]], "measured"
    recs[1]["sha256"] = hashlib.sha256(usdc).hexdigest()
    idx = tmp_path / "usdcraft.jsonl.gz"
    with gzip.open(idx, "wt", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_USDCRAFT_INDEX", str(idx))
    base = f"{uc.BASE}{REV}/{FRIDGE}/"
    meta = {"object_id": "ds_R002_03", "title": "Compact Mini Fridge",
            "assets": {"physx": {"entry": "physx/model.usdc", "sha256": hashlib.sha256(usdc).hexdigest(),
                                 "files": ["physx/model.usdc", "physx/textures/decal_1.png"]}}}

    class Net:
        calls: list[str] = []
        data = {base + "meta.json": json.dumps(meta).encode(), base + "physx/model.usdc": usdc,
                base + "physx/textures/decal_1.png": tex}

        @staticmethod
        def get(url, timeout):
            if not url.startswith(uc.BASE):
                raise uc.FetchError(f"refusing {url}")
            Net.calls.append(url)
            if url not in Net.data:
                raise uc.FetchError(f"404 {url}")
            return Net.data[url]

    Net.calls = []
    monkeypatch.setattr(uc, "_get", Net.get)
    return Net


def test_index_record():
    r = uc.from_manifest(ROWS[0], REV)
    assert [*r["bbox"][0], *r["bbox"][1]] == pytest.approx([-0.3, -0.35, 0.0, 0.3, 0.35, 1.7]) and r["size_source"] == "prompt"
    assert r["joint_types"] == ["revolute"] and r["rev"] == REV
    assert "bbox" not in uc.from_manifest(ROWS[2], REV)
    assert uc.from_manifest({**ROWS[0], "path": "../../etc"}, REV) is None
    assert uc.prompt_size("a stand 1.2 x 0.6 x 0.9 m tall") == [1.2, 0.6, 0.9]
    assert uc.prompt_size("no numbers") is None
    assert uc.short_title("Apothecary Chest of Drawers 60 cm wide, 35 cm deep") == "apothecary chest of drawers"
    assert uc.short_title("Built-in 60 cm Dishwasher") == "built-in 60 cm dishwasher"
    a = uc.to_asset_record(r)
    assert a.name == "ds_R002_01" and a.source == "usdcraft" and a.license == "Apache-2.0"
    assert a.uri == f"{uc.BASE}{REV}/{ROWS[0]['path']}/physx/model.usdc"
    assert a.semantic_class == "refrigerator" and a.caption.startswith("Top-freezer") and a.front_deg == 270
    assert {"top-freezer refrigerator", "refrigerator", "kitchen", "articulated", "revolute joint"} <= set(a.tags)
    assert a.has_physics is True and a.size_m == pytest.approx((0.6, 0.7, 1.7))
    assert uc.parse_uri(a.uri) == (REV, ROWS[0]["path"])
    assert uc.parse_uri("https://example.com/physx/model.usdc") is None


def test_search_keeps_every_sized_object(ds):
    """Every object with a size; the one whose prompt gives none (ds_R002_04) is left out: a zero box would be
    placed as a point, through walls."""
    p = USDCraftProvider()
    assert p.available and len(p.records()) == 3
    hits = p.search("refrigerator")
    assert {h.name for h in hits} == {"ds_R002_01", "ds_R002_03"}
    assert all(h.license == "Apache-2.0" and h.uri.endswith("/physx/model.usdc") for h in hits)
    assert all(h.size_m[0] > 0 for h in p.records())

    class Other:  # another source with a file of the same name: kept apart from the USDCraft objects
        name = "other"

        def search(self, query, *, limit=10, size=None):
            return [uc.to_asset_record({**json.loads(json.dumps(uc.from_manifest(ROWS[0], REV))), "id": "model"})]

    merged = CompositeProvider([p, Other()]).search("refrigerator")
    assert {h.name for h in merged} == {"ds_R002_01", "ds_R002_03", "model"}


def test_size_filter(ds):
    p = USDCraftProvider()
    small = p.search("refrigerator", size=SizeFilter(max_z=1.0))
    assert [h.name for h in small] == ["ds_R002_03"]  # measured 0.85 m; the 1.7 m one is out, the unsized one too
    assert small[0].size_m == pytest.approx((0.48, 0.5, 0.85))
    assert p.search("refrigerator") == p.search("refrigerator") and p.records() is p.records()  # built once
    assert [h.name for h in p.search("refrigerator", size=SizeFilter(min_z=1.5))] == ["ds_R002_01"]


def test_fetch(ds):
    m = uc.fetch(REV, FRIDGE, hashlib.sha256(ds.data[f"{uc.BASE}{REV}/{FRIDGE}/physx/model.usdc"]).hexdigest())
    d = uc.cache_root() / REV / FRIDGE
    assert (d / "physx/textures/decal_1.png").read_bytes() == b"\x89PNGdecal"
    assert set(m["files"]) == {"physx/model.usdc", "physx/textures/decal_1.png"} and m["license"] == "Apache-2.0"
    assert [*m["bbox"][0], *m["bbox"][1]] == pytest.approx([-0.24, -0.27, 0.0, 0.24, 0.23, 0.85])
    n = len(ds.calls)
    assert uc.fetch(REV, FRIDGE) == m and len(ds.calls) == n  # cached
    a = next(r for r in USDCraftProvider().records() if r.name == "ds_R002_03")
    assert a.raw["size_source"] == "measured"


@pytest.mark.parametrize("break_it", ["sha", "name", "missing"])
def test_fetch_refuses(ds, break_it):
    base = f"{uc.BASE}{REV}/{FRIDGE}/"
    meta = json.loads(ds.data[base + "meta.json"])
    if break_it == "sha":
        meta["assets"]["physx"]["sha256"] = "0" * 64
    elif break_it == "name":
        meta["assets"]["physx"]["files"].append("physx/../../escape.png")
    else:
        del ds.data[base + "physx/textures/decal_1.png"]
    ds.data[base + "meta.json"] = json.dumps(meta).encode()
    with pytest.raises(uc.FetchError):
        uc.fetch(REV, FRIDGE)
    assert not (uc.cache_root() / REV / FRIDGE).exists()
    with pytest.raises(uc.FetchError):
        uc.fetch(REV, "rigid/../../etc")


def test_default_run_never_downloads():
    with pytest.raises(uc.FetchError, match="tests do not download"):
        uc.fetch(REV, FRIDGE)


SPEC = {"name": "kitchen", "room": {"width": 3.0, "depth": 3.0, "height": 2.4},
        "objects": [{"id": "fridge", "query": "compact mini fridge", "position": [1.5, 1.5]}]}


def test_scene(ds, tmp_path):
    service.set_provider(USDCraftProvider())
    try:
        d = tmp_path / "scene"
        st = service.create_scene(SPEC, d)
        assert ds.calls == []  # nothing is downloaded until the scene is composed
        c = st["objects"][0]["candidates"][st["objects"][0]["selected"]]
        assert c["name"] == "ds_R002_03"
        res = service.compose_scene(d)
        lic = service.license_report(d)
    finally:
        service.set_provider(None)
    stage = Usd.Stage.Open(res["usd"])
    asset = stage.GetPrimAtPath("/World/Objects/fridge/Asset")
    refs = asset.GetMetadata("references").GetAddedOrExplicitItems()
    assert refs[0].assetPath == "./assets/usdcraft/R002_refrigerator/03_compact_mini_fridge/physx/model.usdc"
    assert (d / "assets/usdcraft/R002_refrigerator/03_compact_mini_fridge/physx/textures/decal_1.png").exists()
    obj = stage.GetPrimAtPath("/World/Objects/fridge")
    assert not stage.GetPrimAtPath("/World/Objects/fridge/Collider").IsValid()  # it brings its own physics
    assert obj.GetCustomDataByKey("agentic_sim_world_gen:source") == "usdcraft"
    assert obj.GetCustomDataByKey("agentic_sim_world_gen:license") == "Apache-2.0"
    assert obj.GetCustomDataByKey("agentic_sim_world_gen:uri") == f"{uc.BASE}{REV}/{FRIDGE}/physx/model.usdc"
    assert obj.GetCustomDataByKey("agentic_sim_world_gen:origin")["version"] == REV
    box = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default"]).ComputeWorldBound(asset).ComputeAlignedRange()
    assert box.GetMin()[2] == pytest.approx(0, abs=1e-6)
    assert ((box.GetMin()[0] + box.GetMax()[0]) / 2, (box.GetMin()[1] + box.GetMax()[1]) / 2) == pytest.approx((1.5, 1.5))
    item = lic["assets"]["Apache-2.0"][0]
    assert item["source"] == "https://huggingface.co/datasets/nvidia/USDCraft-10K" and item["holder"] == "NVIDIA"
    o = origin(obj.GetCustomDataByKey("agentic_sim_world_gen:uri"), "usdcraft")
    assert o["pinned"] and o["from"] == "huggingface.co/datasets/nvidia/USDCraft-10K"


def test_localize_leaves_usdcraft_to_compose(ds, tmp_path):
    """localize would snapshot the whole rigid/ folder (24 GB) for a USDCraft URL."""
    pytest.importorskip("huggingface_hub")
    from agentic_sim_world_gen.assets.localize import localize
    from agentic_sim_world_gen.scene.spec import ResolvedScene

    service.set_provider(USDCraftProvider())
    try:
        service.create_scene(SPEC, tmp_path / "scene")
    finally:
        service.set_provider(None)
    assert localize(ResolvedScene.load(tmp_path / "scene" / "scene.resolved.json")) == {}


def test_source_name(ds, monkeypatch):
    assert service.source_names("+usdcraft") == ["usdcraft", "simready-central", "isaac", "polyhaven", "archvis"]
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_SOURCES", "usdcraft")
    service.set_provider(None)
    try:
        assert isinstance(service.get_provider(), USDCraftProvider)
        assert service.sources_view()["used"] == ["usdcraft"]
    finally:
        service.set_provider(None)


def test_hung_and_tinted(ds, tmp_path):
    """A USDCraft object hung on a wall: its link bodies are read from the copy in the scene (not from the working
    directory) and disabled; a tint is not reported as needing localize, since compose fetches the object ."""
    from agentic_sim_world_gen.assets.localize import screened_remote, tinted_remote
    from agentic_sim_world_gen.scene.spec import ResolvedScene

    spec = {**SPEC, "objects": [{"id": "fridge", "query": "compact mini fridge", "position": [1.5, 0.3],
                                 "tint": "#cc2222", "screen_on": False, "layout": {"wall_height": 1.0}}]}
    service.set_provider(USDCraftProvider())
    try:
        d = tmp_path / "scene"
        service.create_scene(spec, d)
        s = ResolvedScene.load(d / "scene.resolved.json")
        assert tinted_remote(s) == set() and screened_remote(s) == set()
        res = service.compose_scene(d)
    finally:
        service.set_provider(None)
    stage = Usd.Stage.Open(res["usd"])
    obj = stage.GetPrimAtPath("/World/Objects/fridge")
    assert obj.GetCustomDataByKey("agentic_sim_world_gen:hung") and obj.GetCustomDataByKey("agentic_sim_world_gen:static_bodies") == 1
    assert not any("not applied" in w and "Hugging Face" in w for w in res.get("warnings", []))


def test_stocked_products_are_read_from_the_scene(ds, tmp_path, monkeypatch):
    """The colliders of a product stocked on a shelf are read from the copy in the scene folder, whatever the working
    directory: a relative path there would find no file."""
    from agentic_sim_world_gen.usd import compose

    seen = []
    for name in ("_stock_sdf", "_stock_merge", "_stock_one_body"):
        real = getattr(compose, name)
        monkeypatch.setattr(compose, name, lambda uri, _real=real: seen.append(uri) or _real(uri))
    service.set_provider(USDCraftProvider())
    try:
        d = tmp_path / "scene"
        service.create_scene({**SPEC, "objects": SPEC["objects"] + [
            {"id": "stock", "query": "compact mini fridge", "fill": {"on": "fridge"}}]}, d)
        service.compose_scene(d)
    finally:
        service.set_provider(None)
    assert seen and all(Path(u).is_absolute() and Path(u).is_file() for u in seen), seen


STOCKED = {**SPEC, "objects": SPEC["objects"] + [
    {"id": "stock", "query": "compact mini fridge", "fill": {"on": "fridge"}}]}


@pytest.mark.parametrize("tampered", [False, True])
def test_shapes_needed_before_compose_are_checked_too(ds, tmp_path, monkeypatch, tampered):
    """Stocking an object scans its shelves in create_scene, before compose: the file comes from the same checked
    fetch, and one that does not match the index's sha256 is neither opened nor kept."""
    from agentic_sim_world_gen.assets import remote_layers

    monkeypatch.setattr(remote_layers, "_download", lambda *a: pytest.fail("fetched without the sha256 check"))
    url = f"{uc.BASE}{REV}/{FRIDGE}/physx/model.usdc"
    if tampered:
        old = hashlib.sha256(ds.data[url]).hexdigest().encode()
        ds.data[url] += b"x"
        meta = url.replace("physx/model.usdc", "meta.json")  # agrees with the changed file: only the index tells
        assert old in ds.data[meta]
        ds.data[meta] = ds.data[meta].replace(old, hashlib.sha256(ds.data[url]).hexdigest().encode())
    service.set_provider(USDCraftProvider())
    try:
        service.create_scene(STOCKED, tmp_path / "scene")
    finally:
        service.set_provider(None)
    assert url in ds.calls
    assert bool(list(uc.cache_root().rglob("model.usdc"))) is not tampered


def test_scans_of_a_scene_copy_follow_its_manifest(tmp_path):
    """Another dataset commit replaces the files of an object at the same path in the scene: scanned again."""
    from agentic_sim_world_gen.usd import reset_parts

    d = tmp_path / uc.SCENE_DIR / "R002_refrigerator/03_compact_mini_fridge"
    (d / "physx").mkdir(parents=True)
    f = d / "physx/model.usdc"
    _usdc(f)
    (d / "manifest.json").write_text('{"rev": "a"}')
    assert [b["path"] for b in reset_parts.scan_bodies(str(f), tmp_path / "c")] == ["Links/body"]
    st = Usd.Stage.CreateNew(str(d / "new.usdc"))
    st.SetDefaultPrim(st.DefinePrim("/Asset", "Xform"))
    st.GetRootLayer().Save()
    (d / "new.usdc").replace(f)
    (d / "manifest.json").write_text('{"rev": "b"}')
    assert reset_parts.scan_bodies(str(f), tmp_path / "c") == []
