"""Keepout and speed masks for Nav2's costmap filters (no network, no Isaac Sim)."""

import json

import pytest
import yaml

from agentic_sim_world_gen import nav, service
from tests.test_usability import CATALOG, DOOR


@pytest.fixture(autouse=True)
def fake():
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    yield
    service.set_provider(None)


# an outdoor site: a sidewalk (0.3 m/s), a road with a crosswalk, and a keep-clear yard
OUTDOOR = {"outdoor": True, "areas": [
    {"id": "walk", "kind": "sidewalk", "rect": [0, 4, 12, 7], "height": 0.0, "speed_limit": 0.3},
    {"id": "road", "kind": "road", "rect": [0, 0, 12, 4]},
    {"id": "xing", "kind": "crosswalk", "rect": [5, 0, 7, 4]},
    {"id": "yard", "kind": "other", "rect": [9, 8, 12, 12], "keep_clear": True},
]}


def make(tmp_path, **room):
    room = {"width": 4.0, "depth": 4.0, "height": 2.6, "openings": DOOR, **room}
    service.create_scene({"name": "t", "room": room, "objects": []}, tmp_path / "t")
    return tmp_path / "t"


def pgm(path):
    """(nx, ny, rows) of a binary PGM, rows[0] = the top (largest y)."""
    data = path.read_bytes()
    head, body = data.split(b"\n255\n", 1)
    nx, ny = map(int, head.split(b"\n")[-1].split())
    return nx, ny, [body[r * nx:(r + 1) * nx] for r in range(ny)]


def at(d, name, x, y):
    """The mask value at (x, y), read from the written files."""
    m = yaml.safe_load((d / "nav" / f"{name}.yaml").read_text())
    _, ny, rows = pgm(d / "nav" / m["image"])
    i, j = int((x - m["origin"][0]) // m["resolution"]), int((y - m["origin"][1]) // m["resolution"])
    return rows[ny - 1 - j][i]


def test_no_masks_without_material(tmp_path):
    d = make(tmp_path)
    r = service.nav_map(d)
    before = sorted(p.name for p in (d / "nav").iterdir())
    js = json.loads((d / "nav" / "nav.json").read_text())
    assert not any(n.startswith(("keepout_mask", "speed_mask")) for n in before)
    assert set(js["files"]) == {"pgm", "yaml", "png"} and "keepout" not in js and "speed" not in js
    assert "keepout" not in r and "speed" not in r and not any(k.startswith(("keepout", "speed")) for k in r["files"])
    # masks left over from an earlier map of the scene go
    for n in ("keepout_mask.pgm", "keepout_mask.yaml", "speed_mask.pgm", "speed_mask.yaml"):
        (d / "nav" / n).write_text("old")
    service.nav_map(d)
    assert sorted(p.name for p in (d / "nav").iterdir()) == before
    assert json.loads((d / "nav" / "nav.json").read_text()) == js


def test_site_masks(tmp_path):
    d = make(tmp_path, width=12.0, depth=12.0, openings=[], **OUTDOOR)
    r = service.nav_map(d)
    assert r["ok"]
    m = yaml.safe_load((d / "nav" / "map.yaml").read_text())
    for name, mode in (("keepout_mask", "trinary"), ("speed_mask", "raw")):
        y = yaml.safe_load((d / "nav" / f"{name}.yaml").read_text())
        assert y["image"] == f"{name}.pgm" and y["mode"] == mode
        assert (y["resolution"], y["origin"], y["negate"]) == (m["resolution"], m["origin"], 0)
        assert pgm(d / "nav" / f"{name}.pgm")[:2] == pgm(d / "nav" / "map.pgm")[:2]
    # keepout: the road and the yard, not the crosswalk on the road, the sidewalk or the rest
    assert at(d, "keepout_mask", 2, 2) == nav.OCCUPIED and at(d, "keepout_mask", 10, 10) == nav.OCCUPIED
    for x, y in ((6, 2), (6, 0.1), (2, 5), (5, 10)):
        assert at(d, "keepout_mask", x, y) == nav.FREE, (x, y)
    # speed: 0.3 m/s -> 30 on the sidewalk, 0 (no limit) elsewhere
    assert at(d, "speed_mask", 2, 5) == 30
    assert at(d, "speed_mask", 5, 10) == 0 and at(d, "speed_mask", 2, 2) == 0
    js = json.loads((d / "nav" / "nav.json").read_text())
    assert js["files"]["keepout_yaml"] == "keepout_mask.yaml" and js["files"]["speed_pgm"] == "speed_mask.pgm"
    assert [a["id"] for a in js["keepout"]["areas"]] == ["road", "yard"]
    assert js["keepout"]["cells"] == sum(a["cells"] for a in js["keepout"]["areas"])
    assert js["speed"]["zones"] == [{"id": "walk", "kind": "area", "speed_limit": 0.3, "cells": js["speed"]["cells"]}]
    assert r["keepout"] == js["keepout"] and r["speed"] == js["speed"]
    assert r["files"]["keepout_yaml"].endswith("nav/keepout_mask.yaml")


def test_zone_speed_lowest_wins_and_goals_in_keepout(tmp_path):
    room = {"outdoor": True, "areas": [
        {"id": "plaza", "kind": "plaza", "rect": [0, 0, 6, 6], "speed_limit": 0.5},
        {"id": "slow", "kind": "other", "rect": [2, 2, 4, 4], "speed_limit": 0.2},
        {"id": "pond", "kind": "other", "rect": [4.5, 4.5, 6, 6], "keep_clear": True},
    ]}
    d = make(tmp_path, width=6.0, depth=6.0, openings=[], **room)
    r = service.nav_map(d)
    assert at(d, "speed_mask", 1, 1) == 50 and at(d, "speed_mask", 3, 3) == 20  # the lower limit where they overlap
    assert at(d, "keepout_mask", 5.2, 5.2) == nav.OCCUPIED
    assert any("pond" in w and "keepout" in w for w in r.get("warnings", [])), r.get("warnings")


def test_zone_speed_limit_on_a_plan(tmp_path):
    from agentic_sim_world_gen.plan.json_plan import from_dict
    from tests.test_plan import L_PLAN

    zones = [{**L_PLAN["zones"][0], "speed_limit": 0.25}, L_PLAN["zones"][1]]
    p = from_dict({**L_PLAN, "zones": zones})
    service.create_scene({"name": "t", "room": {"height": 2.6, **p}, "objects": []}, tmp_path / "t")
    d = tmp_path / "t"
    r = service.nav_map(d)
    assert not (d / "nav" / "keepout_mask.pgm").exists() and "keepout" not in r
    assert at(d, "speed_mask", 4, 2) == 25 and at(d, "speed_mask", 2, 5.5) == 0
    assert r["speed"]["zones"][0]["id"] == "ldk"


def test_indoor_room_ignores_the_site(tmp_path):  # the map ends at the walls: the site's areas are not on it
    site = {"rect": [-4, -8, 8, 8], "areas": [{"id": "road", "kind": "road", "rect": [-4, -8, 8, -4], "speed_limit": 0.3}]}
    d = make(tmp_path, site=site)
    r = service.nav_map(d)
    assert r["ok"] and "keepout" not in r and "speed" not in r
    assert not any(p.name.startswith(("keepout_mask", "speed_mask")) for p in (d / "nav").iterdir())
