"""physicl's SimReady assets: they face -Y, and compose takes the simpler of their two materials."""

from __future__ import annotations

import pytest

pytest.importorskip("pxr")
from pxr import Sdf, Usd, UsdGeom, UsdShade

from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.layout.frame import asset_front_deg
from agentic_sim_world_gen.usd import compose, reset_parts

URI = "https://huggingface.co/datasets/physicl/simready-assets/resolve/abc/sign/usd/sign.usda"


def _record(uri: str = URI) -> AssetRecord:
    return AssetRecord(id="s", source="simready-central", name="sign", uri=uri, bbox_min=(0, 0, 0), bbox_max=(1, 0.1, 1))


def _sign(path) -> str:
    st = Usd.Stage.CreateNew(str(path))
    st.SetDefaultPrim(UsdGeom.Xform.Define(st, "/root").GetPrim())
    for name, kinds in (("Both", ("", "mtlx")), ("OnlyMtlx", ("mtlx",)), ("OnlyPreview", ("",))):
        m = UsdShade.Material.Define(st, f"/root/Looks/{name}")
        for k in kinds:
            sh = UsdShade.Shader.Define(st, f"/root/Looks/{name}/S{k}")
            sh.CreateIdAttr("ND_open_pbr_surface_surfaceshader" if k else "UsdPreviewSurface")
            m.CreateSurfaceOutput(k).ConnectToSource(sh.CreateOutput("out", Sdf.ValueTypeNames.Token))
    st.GetRootLayer().Save()
    return str(path)


def test_physicl_faces_minus_y():
    assert asset_front_deg(_record()) == 270
    assert asset_front_deg(_record(URI.replace("physicl", "someone"))) == 0


@pytest.mark.parametrize("uri, kept", [(URI, False), (URI.replace("physicl", "someone"), True)])
def test_only_a_material_that_has_both_loses_materialx(tmp_path, monkeypatch, uri, kept):
    monkeypatch.setattr(reset_parts, "cache_dir", lambda: tmp_path / "cache")
    local = _sign(tmp_path / "sign.usda")
    st = Usd.Stage.CreateInMemory()
    UsdGeom.Xform.Define(st, "/World/Objects/s")
    st.DefinePrim(f"/World/Objects/s/{compose.ASSET_CHILD}").GetReferences().AddReference(local)
    compose._plain_looks(st, "/World/Objects/s", _record(uri), local)

    def shader(name: str) -> str | None:
        m = UsdShade.Material.Get(st, f"/World/Objects/s/{compose.ASSET_CHILD}/Looks/{name}")
        src = m.ComputeSurfaceSource("mtlx")[0]  # falls back to the universal one, as the renderer does
        return src.GetIdAttr().Get() if src else None

    assert shader("Both") == ("ND_open_pbr_surface_surfaceshader" if kept else "UsdPreviewSurface")
    assert shader("OnlyMtlx") == "ND_open_pbr_surface_surfaceshader"
    assert shader("OnlyPreview") == "UsdPreviewSurface"


def test_a_layer_that_could_not_be_fetched_is_asked_for_again(tmp_path, monkeypatch):
    """The scan is not cached without it, and an array does not wait for the network once per unit."""
    from agentic_sim_world_gen.assets import remote_layers

    layer = _sign(tmp_path / "visual.usda")
    root = b'#usda 1.0\n(\n defaultPrim="root"\n)\ndef "root" (prepend references=@./layers/visual.usda@){}\n'
    asked, online = [], False

    def download(session, url):
        asked.append(url)
        if "layers" not in url:
            return root
        if not online:
            raise OSError("timeout")
        return open(layer, "rb").read()

    monkeypatch.setattr(remote_layers, "_download", download)
    monkeypatch.setattr(reset_parts, "_unfetched", {})
    assert [reset_parts.scan_two_looks(URI, tmp_path / "c") for _ in range(3)] == [[], [], []] and len(asked) == 2
    online = True
    monkeypatch.setattr(reset_parts, "_RETRY_S", 0.0)
    assert [m["path"] for m in reset_parts.scan_two_looks(URI, tmp_path / "c")] == ["Looks/Both"]
