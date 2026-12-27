import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest

try:
    from agentic_sim_world_gen_ros import mcp_server
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp is optional unless the CI asks for it
    if os.environ.get("AGENTIC_SIM_WORLD_GEN_ROS_REQUIRE_MCP") == "1":
        raise
    pytest.skip("mcp is not installed", allow_module_level=True)

FIXTURE = Path(__file__).parent / "fixtures" / "scene_v1"


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    return tmp_path


def call(name, **args):
    return asyncio.run(mcp_server.mcp.call_tool(name, args))


def data(result):
    """Structured content of a tool result (list results are wrapped as {"result": [...]})."""
    out = result.structured_content
    if isinstance(out, dict) and set(out) == {"result"}:
        return out["result"]
    return out


def test_nine_tools_registered():
    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert sorted(t.name for t in tools) == [
        "bringup_start",
        "bringup_status",
        "bringup_stop",
        "check_scene",
        "check_topics",
        "list_scenes",
        "nav2_eval",
        "nav_inputs",
        "sdg_bag",
    ]


def test_nav2_eval_schema():
    tools = {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}
    t = tools["nav2_eval"]
    assert set(t.input_schema["properties"]) == {
        "scene", "places", "plan_only", "reset_start", "max_goals", "budget_s", "record", "record_camera"}
    assert t.input_schema["required"] == ["scene"]
    assert len(t.description) <= 600
    assert len(t.description.split("\n\n")[0]) <= 120


def test_list_scenes(root):
    rows = data(call("list_scenes"))
    assert [r["name"] for r in rows] == ["s1"]
    assert rows[0]["nav"] is True and rows[0]["supported"] is True


def test_check_scene_ready(root):
    report = data(call("check_scene", scene="s1"))
    assert report["ready"] is True


def test_nav_inputs(root):
    out = data(call("nav_inputs", scene="s1"))
    assert out["places"] and out["robot"]
    assert Path(out["map_yaml"]).is_absolute()


def _bump_nav_version(root):
    p = root / "s1" / "nav" / "places.json"
    d = json.loads(p.read_text())
    d["format_version"] = 2
    p.write_text(json.dumps(d))


def test_check_scene_newer_version(root):
    _bump_nav_version(root)
    report = data(call("check_scene", scene="s1"))
    assert report["ready"] is False
    row = next(f for f in report["files"] if f["file"] == "nav/places.json")
    assert row["ok"] is False
    assert "agentic_sim_world_gen_ros" in row["problem"]


def test_nav_inputs_not_ready_is_tool_error(root):
    _bump_nav_version(root)
    with pytest.raises(ToolError, match="not ready"):
        call("nav_inputs", scene="s1")


def test_unknown_scene_is_tool_error(root):
    with pytest.raises(ToolError, match="not found"):
        call("check_scene", scene="nope")


def _with_package(root):
    pkg = root / "s1" / "ros2_pkg" / "s1"
    pkg.mkdir(parents=True)
    (pkg / "agentic_sim_world_gen.json").write_text(json.dumps({"name": "s1"}))
    return str((root / "s1").resolve())


def test_bringup_start_sim_needs_isaac_python(root):
    _with_package(root)
    with pytest.raises(ToolError, match="isaac_python"):
        call("bringup_start", scene="s1", sim=True)


def test_bringup_start_same_scene_running_is_already_running_without_isaac_python(root, monkeypatch):
    """A second bringup_start of the running scene answers already_running, isaac_python or not."""
    from agentic_sim_world_gen_ros import procs

    scene = _with_package(root)
    running = {"state": "running", "pid": 1234, "scene": scene, "log": None, "log_tail": ""}
    monkeypatch.setattr(procs, "status", lambda: running)
    monkeypatch.setattr(procs, "start", lambda sc, name, args: {"ok": True, "already_running": True, **running})
    out = data(call("bringup_start", scene="s1", sim=True))
    assert out["ok"] and out["already_running"] and out["pid"] == 1234, out
    monkeypatch.setattr(procs, "status", lambda: {**running, "scene": "/another"})
    with pytest.raises(ToolError, match="isaac_python"):
        call("bringup_start", scene="s1", sim=True)


def test_nav2_eval_record_stops_recorder_on_error(root, monkeypatch):
    """record=true: the recorder is stopped when evaluate raises, and a stale map starts no recorder."""
    from agentic_sim_world_gen_ros import bag, nav2_client

    _with_package(root)
    events, recorded = [], []

    class Rec:
        def __init__(self, scene, topics):
            events.append("init")
            recorded[:] = topics

        def start(self):
            events.append("start")
            return self

        def stop(self):
            events.append("stop")
            return {"path": "/b", "ok": True, "how": "sigint"}

    monkeypatch.setattr(bag, "Recorder", Rec)

    class Client:
        def __init__(self, scene):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(nav2_client, "Nav2Client", Client)
    monkeypatch.setattr(mcp_server, "check_map_fresh", lambda *a: None, raising=False)
    import agentic_sim_world_gen_ros.nav2_eval as ne

    monkeypatch.setattr(ne, "check_map_fresh", lambda *a: None)

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(mcp_server, "evaluate", boom)
    with pytest.raises(ToolError, match="nav2_eval"):
        call("nav2_eval", scene="s1", record=True)
    assert events == ["init", "start", "stop"]

    events.clear()
    monkeypatch.setattr(mcp_server, "evaluate", lambda *a, **k: {"warnings": []})
    out = data(call("nav2_eval", scene="s1", record=True))
    assert out["bag"] == "/b" and events == ["init", "start", "stop"]
    assert "/odom" in recorded and "/camera/image_raw" not in recorded

    events.clear()  # record_camera alone records too, but only when the robot has a camera
    (root / "s1" / "ros" / "robot.json").write_text(json.dumps({"format_version": 1, "topics": {"scan": "/scan"}}))
    with pytest.raises(ToolError, match="no camera"):
        call("nav2_eval", scene="s1", record_camera=True)
    assert events == []
    (root / "s1" / "ros" / "robot.json").write_text(json.dumps(
        {"format_version": 1, "topics": {"scan": "/scan", "camera_image": "/camera/image_raw"}}))
    call("nav2_eval", scene="s1", record_camera=True)
    assert events == ["init", "start", "stop"] and recorded[-1] == "/camera/image_raw"

    events.clear()
    monkeypatch.setattr(ne, "check_map_fresh", lambda *a: (_ for _ in ()).throw(ne.EvalError("stale")))
    with pytest.raises(ToolError, match="stale"):
        call("nav2_eval", scene="s1", record=True)
    assert events == []

    monkeypatch.setattr(ne, "check_map_fresh", lambda *a: None)
    with pytest.raises(ToolError, match="unknown places"):
        call("nav2_eval", scene="s1", places=["typo"], record=True)
    assert events == []  # the last bag is still there


def test_nav2_eval_record_unclosed_bag_is_warning(root, monkeypatch):
    import agentic_sim_world_gen_ros.nav2_eval as ne
    from agentic_sim_world_gen_ros import bag, nav2_client

    _with_package(root)

    class Rec:
        def __init__(self, scene, topics):
            pass

        def start(self):
            return self

        def stop(self):
            return {"path": "/b", "ok": False, "how": "sigkill", "problem": "no metadata.yaml: boom"}

    class Client:
        def __init__(self, scene):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(bag, "Recorder", Rec)
    monkeypatch.setattr(nav2_client, "Nav2Client", Client)
    monkeypatch.setattr(ne, "check_map_fresh", lambda *a: None)
    monkeypatch.setattr(mcp_server, "evaluate", lambda *a, **k: {"warnings": []})
    out = data(call("nav2_eval", scene="s1", record=True))
    assert out["bag_info"]["ok"] is False
    assert "no metadata.yaml: boom" in out["warnings"]
