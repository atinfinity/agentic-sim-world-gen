import pytest


def _shelf(path, dx):
    from pxr import Usd, UsdGeom

    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/Shelf").GetPrim())
    for name, (a, b) in {"Board0": ((-0.45, -0.2, 0.1), (0.45, 0.2, 0.12)),
                         "Board1": ((-0.45, -0.2, 0.5), (0.45, 0.2, 0.52)),
                         "Side": ((-0.47, -0.2, 0.0), (-0.45, 0.2, 1.0))}.items():
        c = UsdGeom.Cube.Define(stage, f"/Shelf/{name}")
        c.CreateSizeAttr(1.0)
        xf = UsdGeom.Xformable(c)
        xf.AddTranslateOp().Set(tuple((p + q) / 2 + (dx if i == 0 else 0) for i, (p, q) in enumerate(zip(a, b))))
        xf.AddScaleOp().Set(tuple(q - p for p, q in zip(a, b)))
    stage.GetRootLayer().Save()
    return stage


def test_scan_returns_the_geometry_origin(tmp_path):
    pytest.importorskip("pxr")
    from agentic_sim_world_gen.assets.shelves import VERSION, scan_stage

    assert VERSION >= 10
    base = scan_stage(_shelf(tmp_path / "a.usda", 0.0))
    moved = scan_stage(_shelf(tmp_path / "b.usda", 0.3))
    assert base["origin"] == pytest.approx([-0.01, 0.0, 0.0])  # footprint center of the bound, bottom
    assert moved["origin"] == pytest.approx([0.29, 0.0, 0.0])
    assert moved["shelves"] == base["shelves"]  # board values are relative to the pivot: unchanged
