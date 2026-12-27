"""scripts/isaac/import_urdf.py: the parts that do not need Isaac."""

import importlib.util
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "scripts" / "isaac" / "import_urdf.py"
spec = importlib.util.spec_from_file_location("import_urdf", SRC)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_package_paths():
    assert mod.package_paths(["a=/x", "b=/y=z"]) == [{"name": "a", "path": "/x"}, {"name": "b", "path": "/y=z"}]
    with pytest.raises(ValueError):
        mod.package_paths(["nope"])


def test_parse_args():
    a = mod.parse_args(["r.urdf", "--usd-dir", "d", "--out", "o.json", "--wheel-joint", "l", "--wheel-joint", "r"])
    assert a.wheel_joint == ["l", "r"] and a.package == []


def test_build_result_relative():
    r = mod.build_result("/d/bot/bot.usda", "/d", "bot", ["/b", "/a"], [], [], {})
    assert r["usd"] == "bot/bot.usda" and r["articulation_roots"] == ["/a", "/b"] and r["ok"]
    assert mod.failure("x") == {"ok": False, "error": "x"}


def test_wheel_pattern_matches_whole_names():
    p = mod.wheel_pattern(["wheel", "a.b"])
    assert [n for n in ("wheel", "wheel_2", "left_wheel", "a.b", "axb") if re.search(p, n)] == ["wheel", "a.b"]


def _variant_usd(path, variants):
    Usd = pytest.importorskip("pxr.Usd")
    stage = Usd.Stage.CreateNew(str(path))
    prim = stage.DefinePrim("/bot", "Xform")
    stage.SetDefaultPrim(prim)
    vset = prim.GetVariantSets().AddVariantSet("Physics") if variants else None
    for v in variants:
        vset.AddVariant(v)
    if vset:
        vset.ClearVariantSelection()
    stage.Save()
    return stage


def test_select_physx_is_saved(tmp_path):
    """Isaac Sim 6.1 writes the physics behind a variant set without a selection."""
    stage = _variant_usd(tmp_path / "bot.usda", ["none", "physics", "physx"])
    mod.select_physx(stage)
    assert 'string Physics = "physx"' in (tmp_path / "bot.usda").read_text()


def test_select_physx_without_the_variant(tmp_path):
    stage = _variant_usd(tmp_path / "bot.usda", ["none", "mujoco"])
    with pytest.raises(RuntimeError, match="physx"):
        mod.select_physx(stage)
    stage = _variant_usd(tmp_path / "plain.usda", [])
    mod.select_physx(stage)


def test_clear_docs_removes_the_temporary_path(tmp_path):
    Sdf = pytest.importorskip("pxr.Sdf")
    p = tmp_path / "bot" / "base.usda"
    p.parent.mkdir()
    layer = Sdf.Layer.CreateNew(str(p))
    layer.documentation = "Generated from /home/someone/x.usda"
    layer.Save()
    mod.clear_docs(str(tmp_path))
    assert "/home/" not in p.read_text()
