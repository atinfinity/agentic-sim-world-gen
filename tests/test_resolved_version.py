"""scene.resolved.json carries format_version."""
import gzip
import json

import pytest

from agentic_sim_world_gen.scene.spec import RESOLVED_FORMAT_VERSION, ResolvedScene, SceneSpec


def _scene() -> ResolvedScene:
    return ResolvedScene(spec=SceneSpec.model_validate({"room": {"width": 6, "depth": 5}, "objects": []}),
                         placements=[])


def test_missing_version_reads_as_1_and_save_writes_it(tmp_path):
    f = tmp_path / "scene.resolved.json"
    _scene().save(f)
    d = json.loads(f.read_text())
    assert d["format_version"] == RESOLVED_FORMAT_VERSION == 1
    del d["format_version"]
    f.write_text(json.dumps(d))
    s = ResolvedScene.load(f)
    assert s.format_version == 1
    s.save(f)
    assert json.loads(f.read_text())["format_version"] == 1


def test_newer_version_is_an_error_with_the_number(tmp_path):
    f = tmp_path / "scene.resolved.json"
    _scene().save(f)
    d = json.loads(f.read_text())
    d["format_version"] = 2
    f.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="format_version 2"):
        ResolvedScene.load(f)
    # the .history restore path validates a dict, same check
    with pytest.raises(ValueError, match="format_version 2"):
        ResolvedScene.model_validate(json.loads(gzip.decompress(gzip.compress(f.read_bytes()))))


def test_restore_reads_a_versionless_snapshot(tmp_path):
    from agentic_sim_world_gen import service
    from agentic_sim_world_gen.service import _snap_path
    from tests.test_nav import make

    d = make(tmp_path, [])
    service.set_purpose(d, "amr", robot_radius=0.45)
    vs = service.versions(d)
    assert len(vs) >= 2
    snap = _snap_path(d, vs[0])
    data = json.loads(gzip.decompress(snap.read_bytes()))
    data.pop("format_version", None)
    snap.write_bytes(gzip.compress(json.dumps(data).encode()))
    st = service.restore(d, vs[0])
    assert st["restored"] == vs[0]
    assert json.loads((d / "scene.resolved.json").read_text())["format_version"] == RESOLVED_FORMAT_VERSION
