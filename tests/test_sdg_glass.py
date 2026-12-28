"""Labels behind glass: which prims scripts/isaac/sdg_glass.py makes transparent to the annotators."""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("pxr")
from pxr import Sdf, Usd, UsdGeom

from agentic_sim_world_gen import service

SCRIPT = Path(__file__).parents[1] / "scripts/isaac/sdg_glass.py"
spec = importlib.util.spec_from_file_location("sdg_glass", SCRIPT)
sg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sg)

ROOM = {"width": 6.0, "depth": 5.0, "height": 2.6, "openings": [
    {"id": "win", "kind": "window", "wall": "south", "offset": 1.5, "width": 1.2},
    {"id": "door", "kind": "door", "wall": "south", "offset": 4.0, "width": 1.4, "style": "auto_sliding"},
    {"id": "lift", "kind": "door", "wall": "north", "offset": 3.0, "width": 1.0, "style": "elevator"}]}


def flagged(stage) -> set[str]:
    return {str(p.GetPath()) for p in stage.Traverse() if p.GetAttribute("primvars:doNotCastShadows").Get()}


def test_the_panes_of_windows_and_automatic_doors_only(tmp_path):
    service.create_scene({"name": "g", "room": ROOM, "objects": []}, tmp_path / "g")
    stage = Usd.Stage.Open(service.compose_scene(tmp_path / "g")["usd"])
    want = {"/World/Room/Windows/win/Glass", "/World/Room/Doors/door/Panel_L/Glass",
            "/World/Room/Doors/door/Panel_R/Glass"}  # no frames, and not the steel panels of the elevator
    assert {str(p.GetPath()) for p in sg.see_through(stage)} == want
    assert flagged(stage) == want


def test_a_mirror_and_unmarked_prims_are_left_alone():
    st = Usd.Stage.CreateInMemory()
    for name, tag in (("Pane", "glass"), ("Mirror", "mirror"), ("Box", None)):
        p = UsdGeom.Cube.Define(st, f"/World/{name}").GetPrim()
        if tag:
            p.CreateAttribute("agentic_sim_world_gen:scan", Sdf.ValueTypeNames.Token).Set(tag)
    assert [p.GetName() for p in sg.see_through(st)] == ["Pane"]
    assert flagged(st) == {"/World/Pane"}
