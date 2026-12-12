from types import SimpleNamespace

import pytest

from agentic_sim_world_gen import service
from agentic_sim_world_gen.assets import shelves as sh


def _cand(up="Y", mpu=0.01):
    # a Y-up cm asset: 90 x 40 x 180 cm box with its bottom centre at the catalog pivot (0, 0, 0)
    mn, mx = ((-45, 0, -20), (45, 180, 20)) if up == "Y" else ((-45, -20, 0), (45, 20, 180))
    return {"uri": "file:///a.usd", "bbox_min": mn, "bbox_max": mx, "up_axis": up, "meters_per_unit": mpu,
            "id": "a", "source": "local", "name": "a"}


def _scan():
    return {"shelves": [{"part": "b", "z": 0.5, "x0": -0.4, "x1": 0.4, "y0": -0.2, "y1": 0.2, "clear": 0.3}],
            "hooks": [{"part": "h", "z": 1.0, "base": [0.0, 0.0], "tip": [0.1, 0.0], "busy": False}],
            "origin": None}


def _run(monkeypatch, cand, origin):
    scan = {**_scan(), "origin": origin}
    monkeypatch.setattr(sh, "scan", lambda uri, cache: scan)
    monkeypatch.setattr("agentic_sim_world_gen.layout.usability.shelf_fixtures", lambda scene: {"s"})
    monkeypatch.setattr(service, "_ensure_knees", lambda scene: None)
    monkeypatch.setattr(service, "_ensure_corners", lambda scene: [])
    scene = SimpleNamespace(spec=SimpleNamespace(objects=[]),
                            placements=[SimpleNamespace(object_id="s", selected=0, candidates=[cand])])
    service._ensure_shelves(scene)
    service._ensure_shelves(scene)  # a second pass must not shift again
    return cand, scan


@pytest.mark.parametrize("up", ["Z", "Y"])
def test_far_origin_shifts_boards_and_hooks_once(monkeypatch, up):
    c, scan = _run(monkeypatch, _cand(up), [0.3, 0.0, 0.0])
    assert c["shelves"][0]["x0"] == pytest.approx(-0.1) and c["shelves"][0]["x1"] == pytest.approx(0.7)
    assert c["shelves"][0]["y0"] == pytest.approx(-0.2) and c["shelves"][0]["z"] == pytest.approx(0.5)
    assert c["hooks"][0]["base"] == pytest.approx([0.3, 0.0]) and c["hooks"][0]["tip"] == pytest.approx([0.4, 0.0])
    assert scan["shelves"][0]["x0"] == -0.4  # the cached scan is untouched


def test_small_origin_gap_changes_nothing(monkeypatch):
    c, scan = _run(monkeypatch, _cand("Z", 1.0), [0.007, 0.0, 0.0])
    assert c["shelves"] == scan["shelves"] and c["hooks"] == scan["hooks"]


def test_no_origin_changes_nothing(monkeypatch):
    c, scan = _run(monkeypatch, _cand("Z", 0.01), None)
    assert c["shelves"] == scan["shelves"] and c["shelves_origin"] is None


def test_failed_scan_drops_a_stale_origin(monkeypatch):
    def boom(uri, cache):
        raise RuntimeError("unreadable")

    c = {**_cand("Z", 0.01), "shelves_origin": [0.3, 0.0, 0.0], "shelves_v": -1}
    monkeypatch.setattr(sh, "scan", boom)
    monkeypatch.setattr("agentic_sim_world_gen.layout.usability.shelf_fixtures", lambda scene: {"s"})
    monkeypatch.setattr(service, "_ensure_knees", lambda scene: None)
    monkeypatch.setattr(service, "_ensure_corners", lambda scene: [])
    monkeypatch.setattr(service, "_ensure_product_origins", lambda scene: None)
    scene = SimpleNamespace(spec=SimpleNamespace(objects=[]),
                            placements=[SimpleNamespace(object_id="s", selected=0, candidates=[c])])
    service._ensure_shelves(scene)
    assert "shelves_origin" not in c and c["shelves_error"] == "unreadable"
