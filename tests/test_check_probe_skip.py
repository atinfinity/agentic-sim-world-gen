"""check_core.probe_skip / probe_result: the purpose checks run in a room without rigid bodies, and say why when they cannot."""

import importlib.util
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "scripts" / "isaac" / "check_core.py"
spec = importlib.util.spec_from_file_location("check_core", PATH)
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)

BODY = {"/World/Objects/cup": (0.0, 0.0, 0.8)}


def test_no_rigid_bodies_still_probes():
    assert not core.physics_stopped(240, {}, {})
    assert core.probe_skip("probe.json", 240, {}, {}) is None


def test_bodies_that_settled_probe():
    assert core.probe_skip("probe.json", 240, BODY, BODY) is None


def test_stopped_physics_is_a_probe_error():
    assert core.physics_stopped(240, BODY, {})
    assert "did not run" in core.probe_skip("probe.json", 240, BODY, {})


def test_no_physics_is_a_probe_error():
    assert "did not run" in core.probe_skip("probe.json", 0, BODY, BODY)


def test_no_probe_asked():
    assert core.probe_skip(None, 240, BODY, {}) is None


def test_probe_result_runs_the_probe_without_rigid_bodies():
    assert core.probe_result("probe.json", 240, {}, {}, lambda: {"sweep": []}) == {"probe": {"sweep": []}}


def test_probe_result_says_why_it_did_not_run():
    ran = []
    out = core.probe_result("probe.json", 240, BODY, {}, lambda: ran.append(1) or {})
    assert not ran and "did not run" in out["probe_error"]


def test_probe_result_keeps_the_probe_failure():
    def boom():
        raise KeyError("sweep")

    assert core.probe_result("probe.json", 240, BODY, BODY, boom) == {"probe_error": "KeyError: 'sweep'"}


def test_probe_result_without_a_probe():
    assert core.probe_result(None, 240, BODY, BODY, lambda: {"sweep": []}) == {}


def test_the_sweep_starts_at_the_floor_of_its_segment(monkeypatch):
    import sys
    import types

    seen = []
    query = types.SimpleNamespace(sweep_box_closest=lambda half, at, *a: seen.append(at) or {"hit": False})
    monkeypatch.setitem(sys.modules, "carb", types.SimpleNamespace(Float3=lambda *v: v, Float4=lambda *v: v))
    monkeypatch.setitem(sys.modules, "omni", types.ModuleType("omni"))
    monkeypatch.setitem(sys.modules, "omni.physx", types.SimpleNamespace(get_physx_scene_query_interface=lambda: query))
    way = {"goal": "g", "a": [1.0, 2.0], "b": [2.0, 2.0]}
    out = core.probe(None, {"sweep": {"radius": 0.3, "z": [0.05, 0.45], "segments": [
        {**way, "i": 0}, {**way, "i": 1, "floor": 0.3}]}}, {}, {})
    assert [round(z, 6) for _, _, z in seen] == [0.25, 0.55] and len(out["sweep"]) == 2
