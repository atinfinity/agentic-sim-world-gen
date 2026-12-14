"""scene.resolved.json leaves out fixed / seat / actors at their defaults (#102)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_sim_world_gen.scene.spec import ResolvedScene, SceneSpec

EXAMPLES = sorted((Path(__file__).parent.parent / "examples").glob("*.json"))
ROOM = {"width": 6, "depth": 5}


def _scene(**extra: object) -> ResolvedScene:
    spec = SceneSpec.model_validate({"room": ROOM, "objects": [
        {"id": "a", "query": "table"},
        {"id": "b", "query": "chair", **extra.pop("object", {})},
    ], **extra})
    return ResolvedScene(spec=spec, placements=[])


def test_defaults_not_written(tmp_path: Path) -> None:
    f = tmp_path / "scene.resolved.json"
    _scene().save(f)
    d = json.loads(f.read_text())
    assert "actors" not in d["spec"]
    assert all("fixed" not in o and "seat" not in o for o in d["spec"]["objects"])
    assert ResolvedScene.load(f).model_dump() == _scene().model_dump()


def test_used_fields_kept(tmp_path: Path) -> None:
    f = tmp_path / "scene.resolved.json"
    s = _scene(actors=False, object={"fixed": True, "seat": {}})
    s.save(f)
    d = json.loads(f.read_text())
    assert d["spec"]["actors"] is False
    b = d["spec"]["objects"][1]
    assert b["fixed"] is True and b["seat"] is not None
    assert "fixed" not in d["spec"]["objects"][0]
    assert ResolvedScene.load(f).model_dump() == s.model_dump()


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_examples_round_trip(path: Path, tmp_path: Path) -> None:
    spec = SceneSpec.model_validate(json.loads(path.read_text()))
    s = ResolvedScene(spec=spec, placements=[])
    f = tmp_path / "scene.resolved.json"
    s.save(f)
    assert ResolvedScene.load(f).model_dump() == s.model_dump()
    for o in json.loads(f.read_text())["spec"]["objects"]:
        assert o.get("fixed") is not False and o.get("seat", 1) is not None


def test_only_the_three_defaults_are_dropped() -> None:
    s = _scene()
    d = s.model_dump()
    d["spec"].pop("actors")
    d["spec"].pop("room_given")  # an empty list is dropped too
    for o in d["spec"]["objects"]:
        del o["fixed"], o["seat"]
    assert s.to_json_dict() == d
