"""Elapsed time of a long step and the estimate from the runs before, on the preview page."""

import json

import pytest

from agentic_sim_world_gen import service
from agentic_sim_world_gen.preview import page
from tests.test_nav import fake, make  # noqa: F401
from tests.test_usability import DOOR

SHELF = [{"id": "shelf", "query": "shelf", "layout": {"against_wall": "north"}}]


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    return tmp_path / "cache"


def test_durations_median_of_the_last_runs(cache):
    assert service.expected_s("check:full:headless") is None
    for s in (100, 10, 50, 60, 70, 80):  # the first run drops out
        service._record_duration("check:full:headless", s)
    runs = json.loads((cache / "durations.json").read_text())["check:full:headless"]
    assert runs == [10, 50, 60, 70, 80] and service.expected_s("check:full:headless") == 60
    (cache / "durations.json").write_text("not json")
    assert service.expected_s("check:full:headless") is None
    service._record_duration("taste", 5)  # a broken file is started again
    assert service.expected_s("taste") == 5
    (cache / "durations.json").write_text('{"taste": 5, "x": [1, "a"]}')  # written by something else
    assert service.expected_s("taste") is None and service.expected_s("x") == 1
    service._record_duration("taste", 7)
    assert service.expected_s("taste") == 7


def test_check_shows_the_estimate_and_remembers_good_runs(tmp_path, cache, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    (d / "scene.usda").write_text("#usda 1.0\n")
    service._record_duration("check:draft:orbit:headless", 42)
    seen = {}

    def run(scene, *a):
        seen["html"] = (d / "preview.html").read_text()
        return {"ok": True, "mode": "headless", "report": {"objects": {}}}

    monkeypatch.setattr(service.isaac, "_check_in_isaac", run)
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER", "0")
    service.check_in_isaac(d, draft=True)
    assert "class='muted eta'" in seen["html"] and "data-expect='42'" in seen["html"]
    assert "class='muted eta'" not in (d / "preview.html").read_text()  # done: no clock
    assert len(json.loads((cache / "durations.json").read_text())["check:draft:orbit:headless"]) == 2

    monkeypatch.setattr(service.isaac, "_check_in_isaac", lambda *a: {"ok": False, "error": "x"})
    service.check_in_isaac(d, draft=True)  # a failed run is not remembered
    assert len(json.loads((cache / "durations.json").read_text())["check:draft:orbit:headless"]) == 2
    assert not service._running and not service._running_eta


def test_eta_markup():
    assert page._eta(None) == "" and page._eta({"since": None}) == ""
    assert page._eta({"since": 1.5, "expect_s": None}) == "<span class='muted eta' data-since='1.500'></span>"
    assert "data-expect='90'" in page._eta({"since": 1.0, "expect_s": 90.2})


def test_a_live_call_that_ran_headless_is_remembered_as_headless(tmp_path, cache, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    (d / "scene.usda").write_text("#usda 1.0\n")
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER", "0")
    monkeypatch.setattr(service.isaac, "live_available", lambda: True)
    monkeypatch.setattr(service.isaac, "_check_in_isaac",
                        lambda *a: {"ok": True, "mode": "headless", "report": {"objects": {}}})
    service.check_in_isaac(d, live=True, orbit=0)
    keys = json.loads((cache / "durations.json").read_text())
    assert list(keys) == ["check:full:headless"]


def test_a_broken_durations_file_never_breaks_the_step(tmp_path, cache, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    cache.mkdir()
    (cache / "durations.json").write_text('{"check:full:headless": 60}')
    monkeypatch.setattr(service, "_durations_file", lambda: cache / "durations.json")
    with service._long_step(d, "check:full:headless", "x") as step:
        assert step["ok"]
    assert not service._running and json.loads((cache / "durations.json").read_text())["check:full:headless"]


def test_an_earlier_worker_run_does_not_count_for_this_one(tmp_path, cache, monkeypatch):
    """isaac_worker.last is left from a worker run before; this one ran live."""
    from agentic_sim_world_gen import isaac_worker

    d = make(tmp_path, SHELF, openings=DOOR)
    (d / "scene.usda").write_text("#usda 1.0\n")
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER", "0")
    monkeypatch.setattr(service.isaac, "live_available", lambda: True)
    monkeypatch.setattr(isaac_worker, "last", {"mode": "worker", "start_s": 1e6})
    monkeypatch.setattr(service.isaac, "_check_in_isaac",
                        lambda *a: {"ok": True, "mode": "live", "report": {"objects": {}}})
    service.check_in_isaac(d, live=True, orbit=0)
    assert list(json.loads((cache / "durations.json").read_text())) == ["check:full:live"]


def test_a_run_after_the_worker_failed_is_not_remembered(tmp_path, cache, monkeypatch):
    d = make(tmp_path, SHELF, openings=DOOR)
    (d / "scene.usda").write_text("#usda 1.0\n")
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER", "0")
    monkeypatch.setattr(service.isaac, "_check_in_isaac",
                        lambda *a: {"ok": True, "report": {"objects": {}},
                                    "isaac": {"mode": "one-shot", "why": "check_scene.py took more than 900 s"}})
    service.check_in_isaac(d, orbit=0)
    assert not (cache / "durations.json").exists()
