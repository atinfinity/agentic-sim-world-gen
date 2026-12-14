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


def test_eight_tools_registered():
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
    ]


def test_nav2_eval_schema():
    tools = {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}
    t = tools["nav2_eval"]
    assert set(t.input_schema["properties"]) == {"scene", "places", "plan_only", "max_goals", "budget_s"}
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
