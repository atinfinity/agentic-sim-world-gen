"""ArtVIP as a source: the shipped index, what is fetched, and in compose the joint to the world and the drives
that would open every door on Play. No network; a tiny cabinet made with usd-core stands in for a file."""

import json
import sys
import types
from pathlib import Path

import pytest

from agentic_sim_world_gen import license as lic
from agentic_sim_world_gen import origin, service
from agentic_sim_world_gen.assets.providers.artvip import ArtVIPProvider
from agentic_sim_world_gen.assets.record import wants_box_collider

BASE = "https://huggingface.co/datasets/X-Humanoid/ArtVIP/resolve/513d8958ce75772606490ce28d64139f14c65a42/"


@pytest.fixture(scope="module")
def records():
    return ArtVIPProvider().records()


def test_the_shipped_index(records):
    assert len(records) > 500 and len({r.id for r in records}) == len(records)
    for r in records:
        assert r.uri.startswith(BASE) and " " not in r.uri and " " not in (r.thumbnail_url or ""), r.id
        assert r.id.startswith("artvip:") and r.source == "artvip" and r.license == "Apache-2.0"
        assert all(0 < v <= 5 for v in r.size_m), r.id
        assert r.has_physics and not wants_box_collider("auto", r), r.id
        assert r.moving_parts and set(r.moving_parts) <= {"hinged", "sliding", "spinning", "buttons"}, r.id
        assert r.front_deg in (0.0, 90.0, 180.0, 270.0), r.id


def test_the_answer_says_what_moves(records):
    r = next(r for r in ArtVIPProvider().search("wardrobe") if "BRUKSVARA" in r.name)
    assert r.summary()["moving_parts"] == {"hinged": 2, "sliding": 2}


@pytest.mark.parametrize("query", ["refrigerator", "chest of drawers", "toilet", "stapler", "trash can", "hospital bed",
                                   "microwave oven", "floor lamp", "faucet"])
def test_searches_find_that_kind(query):
    best = ArtVIPProvider().search(query)[0]
    assert query.split()[-1] in f"{best.semantic_class} {' '.join(best.tags)}"


def test_added_on_request_only(monkeypatch):
    monkeypatch.delenv("AGENTIC_SIM_WORLD_GEN_SOURCES", raising=False)
    assert "artvip" not in service.source_names()
    assert service.source_names("+artvip")[0] == "artvip"
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_SOURCES", "artvip")
    service.set_provider(None)
    try:
        assert isinstance(service.get_provider(), ArtVIPProvider)
    finally:
        service.set_provider(None)


def test_the_index_file_can_be_replaced(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_ARTVIP_INDEX", str(tmp_path / "none"))
    assert not ArtVIPProvider().available and ArtVIPProvider().search("wardrobe") == []


def test_origin_and_license(records):
    o = origin.origin(records[0].uri, "artvip", records[0].id)
    assert o["pinned"] and o["from"] == "huggingface.co/datasets/X-Humanoid/ArtVIP"
    assert lic.normalize("Apache-2.0") in lic.KNOWN


def _scene(tmp_path, record, **obj):
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: [record]})())
    try:
        d = tmp_path / "s"
        service.create_scene({"name": "s", "room": {"width": 5, "depth": 4, "height": 2.6}, "objects": [
            {"id": "cab", "query": "cabinet", "position": [3.0, 2.0], "yaw_deg": 90, **obj}]}, d)
        return d
    finally:
        service.set_provider(None)


def test_only_the_folder_of_the_object_is_fetched(records, tmp_path, monkeypatch):
    """The top folder of the dataset holds all of it (5 GB of USD alone)."""
    from agentic_sim_world_gen.assets.localize import localize
    from agentic_sim_world_gen.scene.spec import ResolvedScene

    r = next(r for r in records if "BRUKSVARA" in r.name)
    asked = []
    fake = types.SimpleNamespace(snapshot_download=lambda **kw: asked.append(kw["allow_patterns"]) or str(tmp_path))
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake)
    d = _scene(tmp_path, r)
    got = localize(ResolvedScene.load(d / "scene.resolved.json"))
    folder = r.id.removeprefix("artvip:").rsplit("/", 1)[0]
    assert " " in folder and asked[-1] == [f"Articulated_objects/{folder}/**"]
    assert got[r.uri] == str(tmp_path / "Articulated_objects" / r.id.removeprefix("artvip:"))


def make_cabinet(folder: Path, instance: bool = False) -> Path:
    """A body fastened to the world, a door and a drawer whose drives have the open end as the target, a button that
    starts outside its limits, and a clock hand that turns."""
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

    folder.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(folder / "cabinet.usda"))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/Model").GetPrim())
    top = "/Model/Inner" if instance else "/Model"
    for name, y in (("Body", 0.0), ("Door", -0.3), ("Drawer", -0.3), ("Button", -0.3), ("Hand", -0.3)):
        x = UsdGeom.Xform.Define(stage, f"{top}/{name}")
        UsdPhysics.RigidBodyAPI.Apply(x.GetPrim())
        x.AddTranslateOp().Set(Gf.Vec3d(0, y, 0.5))
        c = UsdGeom.Cube.Define(stage, f"{top}/{name}/Box")
        c.CreateSizeAttr(0.4 if name == "Body" else 0.1)
        UsdPhysics.CollisionAPI.Apply(c.GetPrim())
    fixed = UsdPhysics.FixedJoint.Define(stage, f"{top}/Fixed")
    fixed.CreateBody1Rel().SetTargets([Sdf.Path(f"{top}/Body")])
    for name, cls, kind, lo, hi, target, stiffness in (
            ("Door", UsdPhysics.RevoluteJoint, "angular", 0, 90, 90, 10),
            ("Drawer", UsdPhysics.PrismaticJoint, "linear", -0.3, 0, -0.3, 10),
            ("Button", UsdPhysics.PrismaticJoint, "linear", 0.01, 0.02, 0.02, 10),
            ("Hand", UsdPhysics.RevoluteJoint, "angular", None, None, 90, 0)):
        j = cls.Define(stage, f"{top}/{name}Joint")
        j.CreateBody0Rel().SetTargets([Sdf.Path(f"{top}/Body")])
        j.CreateBody1Rel().SetTargets([Sdf.Path(f"{top}/{name}")])
        if name == "Door":
            j.CreateAxisAttr("Z")
        if lo is not None:
            j.CreateLowerLimitAttr(lo)
            j.CreateUpperLimitAttr(hi)
        d = UsdPhysics.DriveAPI.Apply(j.GetPrim(), kind)
        d.CreateStiffnessAttr(stiffness)
        d.CreateDampingAttr(10)
        d.CreateTargetPositionAttr(target)
    if instance:
        stage.GetRootLayer().Save()
        outer = Usd.Stage.CreateNew(str(folder / "outer.usda"))
        UsdGeom.SetStageUpAxis(outer, UsdGeom.Tokens.z)
        UsdGeom.SetStageMetersPerUnit(outer, 1.0)
        outer.SetDefaultPrim(UsdGeom.Xform.Define(outer, "/Model").GetPrim())
        inner = UsdGeom.Xform.Define(outer, "/Model/Inner").GetPrim()
        inner.GetReferences().AddReference("./cabinet.usda", "/Model/Inner")
        inner.SetInstanceable(True)
        outer.GetRootLayer().Save()
        return folder / "outer.usda"
    stage.GetRootLayer().Save()
    return folder / "cabinet.usda"


@pytest.mark.parametrize("instance", [False, True])
@pytest.mark.parametrize("source", ["artvip", "local:lib"])
def test_compose_moves_the_world_joint_and_shuts_the_drives(tmp_path, monkeypatch, instance, source):
    pytest.importorskip("pxr")
    from pxr import Usd, UsdPhysics

    from agentic_sim_world_gen.assets.providers.local_folder import build_index

    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    f = make_cabinet(tmp_path / "lib", instance)
    r = next(r for r in build_index(tmp_path / "lib", tmp_path / "cache") if r.name.endswith(f.name))
    r.source = source
    d = _scene(tmp_path, r, array={"count": 2, "spacing": 0.2})
    service.compose_scene(d)
    stage = Usd.Stage.Open(str(d / "scene.usda"))
    joints = [p for p in stage.Traverse() if p.IsA(UsdPhysics.Joint)]
    assert len(joints) == 10
    for unit in ("cab_r0c0", "cab_r0c1"):
        path = f"/World/Objects/cab/{unit}"
        top = f"{path}/Asset" + ("/Inner" if instance else "")
        fixed = UsdPhysics.Joint(stage.GetPrimAtPath(f"{top}/Fixed"))
        assert [str(t) for t in fixed.GetBody0Rel().GetTargets()] == [path]
        assert [str(t) for t in fixed.GetBody1Rel().GetTargets()] == [f"{top}/Body"]
        assert [str(t) for t in UsdPhysics.Joint(stage.GetPrimAtPath(f"{top}/DoorJoint")).GetBody0Rel().GetTargets()] \
            == [f"{top}/Body"]

        def target(name, kind, top=top):
            return UsdPhysics.DriveAPI(stage.GetPrimAtPath(f"{top}/{name}Joint"), kind).GetTargetPositionAttr().Get()

        got = [target("Door", "angular"), target("Drawer", "linear"), target("Button", "linear"), target("Hand", "angular")]
        shut = source == "artvip"  # another source's targets may be meant
        assert got == pytest.approx([0, 0, 0.01, 90] if shut else [90, -0.3, 0.02, 90])

        def stiffness(name, kind, top=top):
            return UsdPhysics.DriveAPI(stage.GetPrimAtPath(f"{top}/{name}Joint"), kind).GetStiffnessAttr().Get()

        # a door and a drawer stay where they are left; a button comes back
        assert [stiffness("Door", "angular"), stiffness("Drawer", "linear"), stiffness("Button", "linear")] \
            == ([0, 0, 10] if shut else [10, 10, 10])

        def damping(name, kind, top=top):
            return UsdPhysics.DriveAPI(stage.GetPrimAtPath(f"{top}/{name}Joint"), kind).GetDampingAttr().Get()

        # per degree: a hand cannot pull a door with 10 open
        assert [damping("Door", "angular"), damping("Drawer", "linear"), damping("Button", "linear"), damping("Hand", "angular")] \
            == pytest.approx([0.1 if shut else 10, 10, 10, 10])
        assert stage.GetPrimAtPath(path).GetCustomDataByKey("agentic_sim_world_gen:world_joints") == 1


def test_an_object_that_could_not_be_read_is_reported(records, tmp_path, monkeypatch):
    """Offline the joints are left as in the file, which pulls the object to the origin and opens it on Play."""
    pytest.importorskip("pxr")
    from agentic_sim_world_gen.assets import remote_layers

    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(remote_layers._Fetcher, "local_path", lambda self, url: None)
    d = _scene(tmp_path, next(r for r in records if "BRUKSVARA" in r.name))
    assert any(w.startswith("joints of cab:") for w in service.compose_scene(d)["warnings"])


def test_index_builder():
    pytest.importorskip("pxr")
    from pxr import Sdf, Usd, UsdPhysics

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    try:
        import build_artvip_index as b
    finally:
        sys.path.pop(0)
    assert b.kind("major_appliances/refrigerator/refrigerator_2/model.usda")[0] == "mini fridge"
    assert b.kind("major_appliances/refrigerator/refrigerator_1/model.usda")[0] == "refrigerator"
    stage = Usd.Stage.CreateInMemory()
    door = UsdPhysics.RevoluteJoint.Define(stage, "/Door")  # hinged to the world, as in oven_1
    door.CreateBody1Rel().SetTargets([Sdf.Path("/Body")])
    door.CreateLowerLimitAttr(0)
    door.CreateUpperLimitAttr(80)
    assert b.moving([door.GetPrim()]) == {"hinged": 1}


def test_a_record_without_moving_parts_is_written_as_before(records):
    from agentic_sim_world_gen.scene.spec import record_to_dict

    r = records[0]
    assert record_to_dict(r)["moving_parts"] == r.moving_parts
    from dataclasses import replace

    assert "moving_parts" not in record_to_dict(replace(r, moving_parts=None))
    assert "moving_parts" not in replace(r, moving_parts=None).summary()
    json.dumps(record_to_dict(r))
