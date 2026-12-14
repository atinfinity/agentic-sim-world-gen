import json
import shutil
from pathlib import Path

import pytest
from agentic_sim_world_gen_ros import outputs
from agentic_sim_world_gen_ros.outputs import OutputsError

FIXTURE = Path(__file__).parent / "fixtures" / "scene_v1"


@pytest.fixture
def root(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    return tmp_path


def _edit(path, fn):
    data = json.loads(path.read_text())
    fn(data)
    path.write_text(json.dumps(data))


def test_list_scenes(root):
    (root / "empty").mkdir()
    rows = outputs.list_scenes(str(root))
    assert [r["name"] for r in rows] == ["s1"]
    assert rows[0]["format_version"] == 1 and rows[0]["nav"] and rows[0]["supported"]


def test_list_scenes_missing_root(tmp_path):
    assert outputs.list_scenes(str(tmp_path / "nope")) == []


def test_list_scenes_env_default(root, monkeypatch):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(root))
    assert [r["name"] for r in outputs.list_scenes()] == ["s1"]


def test_list_scenes_newer_unsupported(root):
    _edit(root / "s1" / "scene.resolved.json", lambda d: d.update(format_version=99))
    row = outputs.list_scenes(str(root))[0]
    assert row["supported"] is False and row["format_version"] == 99


def test_check_fixture_ready():
    r = outputs.check_scene(str(FIXTURE))
    assert r["ready"] is True and r["hint"] is None
    assert all(f["ok"] for f in r["files"])
    assert any(f["file"] == "nav/map.pgm" for f in r["files"])


def test_check_by_name(root):
    assert outputs.check_scene("s1", str(root))["ready"] is True


@pytest.mark.parametrize("bad", ["../x", "a/b", "..", ""])
def test_bad_names(root, bad):
    with pytest.raises(OutputsError):
        outputs.check_scene(bad, str(root))


def test_unknown_scene(root):
    with pytest.raises(OutputsError, match="not found"):
        outputs.check_scene("zzz", str(root))


def test_missing_nav(root):
    shutil.rmtree(root / "s1" / "nav")
    r = outputs.check_scene("s1", str(root))
    assert r["ready"] is False and "nav_map" in r["hint"]
    with pytest.raises(OutputsError, match="not ready"):
        outputs.nav_inputs("s1", str(root))


def test_missing_pgm(root):
    (root / "s1" / "nav" / "map.pgm").unlink()
    r = outputs.check_scene("s1", str(root))
    assert r["ready"] is False
    assert [f for f in r["files"] if not f["ok"]][0]["file"] == "nav/map.pgm"


def test_scene_version_missing_is_one(root):
    _edit(root / "s1" / "scene.resolved.json", lambda d: d.pop("format_version"))
    assert outputs.check_scene("s1", str(root))["ready"] is True


def test_scene_version_newer(root):
    _edit(root / "s1" / "scene.resolved.json", lambda d: d.update(format_version=2))
    r = outputs.check_scene("s1", str(root))
    assert r["ready"] is False and "upgrade" in r["files"][0]["problem"]


def test_nav_version_missing(root):
    _edit(root / "s1" / "nav" / "nav.json", lambda d: d.pop("format_version"))
    r = outputs.check_scene("s1", str(root))
    assert r["ready"] is False and "nav_map" in r["hint"]


@pytest.mark.parametrize("v", ["1", 1.0, True])
def test_nav_version_not_int(root, v):
    _edit(root / "s1" / "nav" / "places.json", lambda d: d.update(format_version=v))
    r = outputs.check_scene("s1", str(root))
    assert r["ready"] is False and "integer" in [f for f in r["files"] if not f["ok"]][0]["problem"]


def test_broken_json(root):
    (root / "s1" / "nav" / "robot.json").write_text("{")
    assert outputs.check_scene("s1", str(root))["ready"] is False


def test_nav_inputs_fixture():
    r = outputs.nav_inputs(str(FIXTURE))
    assert r["frame"] == "map"
    assert {p["name"] for p in r["places"]} >= {"start_door", "dock_shelf"}
    assert r["robot"]["radius"] == 0.25
    assert Path(r["map_yaml"]).is_absolute() and Path(r["map_yaml"]).is_file()


def test_expanduser_failure_is_outputs_error(root):
    with pytest.raises(OutputsError, match="cannot expand"):
        outputs.list_scenes("~no_such_user_asw_xyz/scenes")


def test_list_scenes_unreadable_root(tmp_path, monkeypatch):
    def boom(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "iterdir", boom)
    with pytest.raises(OutputsError, match="cannot list"):
        outputs.list_scenes(str(tmp_path))


def test_list_scenes_skips_unsearchable_folder(tmp_path, monkeypatch):
    shutil.copytree(FIXTURE, tmp_path / "good")
    (tmp_path / "locked").mkdir()
    real = Path.is_file

    def is_file(self):
        if self.parent.name == "locked":
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "is_file", is_file)
    assert [r["name"] for r in outputs.list_scenes(str(tmp_path))] == ["good"]


def test_check_robot_present():
    r = outputs.check_scene(str(FIXTURE))["robot"]
    assert r["present"] and r["ok"] and r["hint"] is None
    assert r["model"] == "turtlebot3_burger"
    assert set(r["pose"]) >= {"x", "y", "yaw_deg"}
    assert r["topics"]["cmd_vel"] == "/cmd_vel"


def test_check_robot_missing(root):
    (root / "s1" / "ros" / "robot.json").unlink()
    r = outputs.check_scene("s1", str(root))
    assert r["ready"] is True  # nav/ does not need the robot
    assert r["robot"]["present"] is False and "add-robot" in r["robot"]["hint"]


def test_check_robot_newer_version(root):
    _edit(root / "s1" / "ros" / "robot.json", lambda d: d.update(format_version=2))
    r = outputs.check_scene("s1", str(root))["robot"]
    assert r["ok"] is False and r["present"] and "newer" in r["problem"]


def test_check_robot_no_version(root):
    _edit(root / "s1" / "ros" / "robot.json", lambda d: d.pop("format_version"))
    r = outputs.check_scene("s1", str(root))["robot"]
    assert r["ok"] is False and "missing" in r["problem"]


def test_usd_stale(tmp_path):
    from agentic_sim_world_gen_ros.outputs import PREVIEW_STATE, SCENE_FILE, scene_hash, usd_stale

    (tmp_path / SCENE_FILE).write_text(json.dumps({"spec": {"name": "a"}}, indent=2))
    assert usd_stale(tmp_path) is None  # no scene.usda: nothing to say
    (tmp_path / "scene.usda").write_text("#usda 1.0\n")
    assert usd_stale(tmp_path) is None  # no record of what it was composed from
    (tmp_path / PREVIEW_STATE).write_text(json.dumps({"made_from": {"usd": scene_hash(tmp_path)}}))
    assert usd_stale(tmp_path) is None
    (tmp_path / SCENE_FILE).write_text(json.dumps({"spec": {"name": "a", "notes": ["x"]}}, indent=2))
    assert usd_stale(tmp_path) is None  # a field the USD never sees
    (tmp_path / SCENE_FILE).write_text(json.dumps({"spec": {"name": "b"}}, indent=2))
    assert "compose_scene" in usd_stale(tmp_path)
