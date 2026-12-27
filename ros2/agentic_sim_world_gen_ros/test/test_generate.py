"""The stages behind /generate_world with a stub CLI, and the action itself (needs rclpy)."""

import json
import os
import subprocess
import sys
import threading
import time

import pytest
from agentic_sim_world_gen_ros import generate as gen

STUB = '''
import json, os, pathlib, subprocess, sys, time
cmd, args = sys.argv[1], sys.argv[2:]
root = pathlib.Path(__file__).parent
with (root / "calls").open("a") as f:
    f.write(json.dumps([cmd, *args]) + chr(10))
(root / "env").write_text(json.dumps(dict(os.environ)))
mode = (root / "mode").read_text() if (root / "mode").exists() else ""
if mode == f"fail {cmd}":
    print("trace", file=sys.stderr); [print("warning", i) for i in range(20)]; print("the reason"); sys.exit(1)
if mode == f"hang {cmd}":
    p = subprocess.Popen(["sleep", "300"]); (root / "pids").write_text(f"{os.getpid()} {p.pid}"); time.sleep(300)
if cmd == "resolve":
    d = pathlib.Path(args[2]); d.mkdir(); (d / "scene.resolved.json").write_text(pathlib.Path(args[0]).read_text())
d = pathlib.Path(args[2] if cmd == "resolve" else args[0])
if cmd == "nav-map":
    (d / "nav").mkdir(); (d / "nav" / "places.json").write_text(json.dumps({"places": [
        {"name": "start_door", "kind": "start", "x": 1.0, "y": 2.0, "z": 0.1, "yaw_deg": 90.0}]}))
if cmd == "ros2-pkg":
    print("noise", file=sys.stderr); print(json.dumps({"ok": True, "name": "room", "path": str(d / "ros2_pkg" / "room")}))
'''


@pytest.fixture
def stub(tmp_path):
    d = tmp_path / "stub"
    d.mkdir()
    (d / "stub_cli.py").write_text(STUB)
    return d


def cmd(stub):
    return [sys.executable, str(stub / "stub_cli.py")]


def calls(stub):
    return [json.loads(line) for line in (stub / "calls").read_text().splitlines()]


def gone(pid):
    """Not running (a zombie of a container without an init counts as gone)."""
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return not r or r.startswith("Z")


def wait_for(cond, seconds=15):
    end = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)


def test_stages_and_result(stub, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/ros")
    seen = []
    out = gen.generate(cmd(stub), tmp_path / "w", '{"name": "Room-1"}', robot="nova_carter", start="start_door",
                       camera=True, on_stage=lambda *a: seen.append(a))
    scene = str(tmp_path / "w" / "Room-1")
    assert seen == [(s, i, 5) for i, s in enumerate(gen.STAGES, 1)]
    c = calls(stub)
    assert c[0][0] == "resolve" and c[0][2:] == ["-o", scene, "--no-preferences"]
    assert c[1:] == [["compose", scene], ["nav-map", scene],
                     ["add-robot", scene, "--model", "nova_carter", "--place", "start_door", "--camera"],
                     ["ros2-pkg", scene, "--json"]]
    assert out["scene_dir"] == scene and out["package_name"] == "room" and out["places"][0]["name"] == "start_door"
    assert "noise" in open(out["log_path"]).read()
    assert "PYTHONPATH" not in json.loads((stub / "env").read_text())


def test_spec_file_and_bad_input(stub, tmp_path):
    f = tmp_path / "spec.json"
    f.write_text('{"name": "from_file"}')
    out = gen.generate(cmd(stub), tmp_path / "w", str(f))
    assert out["scene_dir"].endswith("/from_file") and calls(stub)[0][1] == str(f.resolve())
    for spec, name in (("", ""), ("no/such.json", ""), ("{bad", ""), ("{}", ""), ("{}", "../up"), ("{}", ".hidden")):
        with pytest.raises(gen.StageError) as e:
            gen.generate(cmd(stub), tmp_path / "w", spec, name)
        assert e.value.stage == "input"
    with pytest.raises(gen.StageError, match="cannot run"):
        gen.generate(["/no/such/cli"], tmp_path / "w", "{}", "x")


def test_existing_scene(stub, tmp_path):
    root = tmp_path / "w"
    gen.generate(cmd(stub), root, "{}", "a")
    (root / "a" / "mine").write_text("x")
    with pytest.raises(gen.StageError, match="exists"):
        gen.generate(cmd(stub), root, "{}", "a")
    (stub / "mode").write_text("fail nav-map")
    with pytest.raises(gen.StageError) as e:  # the old scene comes back
        gen.generate(cmd(stub), root, "{}", "a", replace=True)
    assert e.value.stage == "nav-map" and "the reason" in e.value.message and "trace" in e.value.message
    assert "trace" in open(e.value.log_path).read()
    assert (root / "a" / "mine").exists()
    (stub / "mode").write_text("")
    gen.generate(cmd(stub), root, "{}", "a", replace=True)
    assert not (root / "a" / "mine").exists() and not (root / gen.WORK_DIR / "a.old").exists()
    (root / "photos").mkdir()
    with pytest.raises(gen.StageError, match="not a scene folder"):
        gen.generate(cmd(stub), root, "{}", "photos", replace=True)
    assert (root / "photos").is_dir()


def test_spec_inside_the_replaced_scene(stub, tmp_path):
    root = tmp_path / "w"
    gen.generate(cmd(stub), root, '{"mark": 1}', "a")
    out = gen.generate(cmd(stub), root, str(root / "a" / "scene.resolved.json"), "a", replace=True)
    assert "mark" in open(out["scene_dir"] + "/scene.resolved.json").read()


@pytest.mark.parametrize("stage", ["resolve", "compose"])
def test_killed_while_replacing(stub, tmp_path, stage):
    """SIGKILL of the server: its stage still holds the lock; after that the old scene is back, whatever comes next."""
    import signal

    root, pids = tmp_path / "w", stub / "pids"
    gen.generate(cmd(stub), root, "{}", "a")
    (root / "a" / "mine").write_text("x")
    (stub / "mode").write_text(f"hang {stage}")
    code = f"from agentic_sim_world_gen_ros import generate as g; g.generate({cmd(stub)!r}, {str(root)!r}, '{{}}', 'a', replace=True)"
    p = subprocess.Popen([sys.executable, "-c", code])
    try:
        wait_for(lambda: pids.exists() and len(pids.read_text().split()) == 2)
        p.kill()
        p.wait()
        with pytest.raises(gen.StageError, match="another agentic-sim-world-gen still runs"):
            gen.generate(cmd(stub), root, "{}", "a", replace=True)
    finally:
        p.kill()
        for pid in pids.read_text().split():
            os.kill(int(pid), signal.SIGKILL)
    wait_for(lambda: all(gone(pid) for pid in pids.read_text().split()))
    (stub / "mode").write_text("fail compose")
    with pytest.raises(gen.StageError, match="the reason"):
        gen.generate(cmd(stub), root, "{}", "a", replace=True)
    assert (root / "a" / "mine").exists()
    with pytest.raises(gen.StageError, match="exists"):
        gen.generate(cmd(stub), root, "{}", "a")


def test_cancel_stops_the_whole_group(stub, tmp_path):
    (stub / "mode").write_text("hang compose")
    pids = stub / "pids"
    with pytest.raises(gen.Canceled):
        gen.generate(cmd(stub), tmp_path / "w", "{}", "a", stopped=lambda: pids.exists() and bool(pids.read_text()))
    assert not (tmp_path / "w" / "a").exists()
    assert not (tmp_path / "w" / gen.WORK_DIR / "a.out").exists()
    for pid in pids.read_text().split():
        wait_for(lambda pid=pid: gone(pid), 5)


@pytest.fixture
def client(stub, tmp_path):
    rclpy = pytest.importorskip("rclpy")
    pytest.importorskip("agentic_sim_world_gen_interfaces")
    from agentic_sim_world_gen_interfaces.action import GenerateWorld
    from agentic_sim_world_gen_ros.generate_world_server import GenerateWorldServer
    from rclpy.action import ActionClient
    from rclpy.executors import MultiThreadedExecutor
    rclpy.init(args=["--ros-args", "-p", f"cli_command:={sys.executable} {stub / 'stub_cli.py'}",
                     "-p", f"output_root:={tmp_path / 'w'}"])
    server, node = GenerateWorldServer(), rclpy.create_node("client")
    ex = MultiThreadedExecutor(4)
    ex.add_node(server)
    ex.add_node(node)
    t = threading.Thread(target=ex.spin, daemon=True)
    t.start()
    ac = ActionClient(node, GenerateWorld, "generate_world")
    assert ac.wait_for_server(10)
    ac.server = server
    yield ac, GenerateWorld
    rclpy.shutdown()
    t.join(10)


def get(future):
    wait_for(future.done)
    return future.result()


def test_action(client, stub):
    from action_msgs.msg import GoalStatus

    ac, action = client
    stages = []
    h = get(ac.send_goal_async(action.Goal(spec="{}", name="a"), lambda m: stages.append(m.feedback.stage)))
    r = get(h.get_result_async())
    assert r.status == GoalStatus.STATUS_SUCCEEDED and r.result.success and r.result.package_name == "room"
    p = r.result.places[0]
    assert (p.name, p.kind, p.pose.position.x, p.pose.position.y) == ("start_door", "start", 1.0, 2.0)
    assert p.pose.orientation.z == pytest.approx(0.7071, abs=1e-3)
    wait_for(lambda: stages == list(gen.STAGES), 5)

    h = get(ac.send_goal_async(action.Goal(spec="{}", name="a")))  # exists: aborted, and the server goes on
    r = get(h.get_result_async())
    assert r.status == GoalStatus.STATUS_ABORTED and r.result.failed_stage == "input" and "exists" in r.result.message

    (stub / "mode").write_text("hang compose")
    h = get(ac.send_goal_async(action.Goal(spec="{}", name="b")))
    wait_for((stub / "pids").exists)
    assert not get(ac.send_goal_async(action.Goal(spec="{}", name="c"))).accepted  # one at a time
    get(h.cancel_goal_async())
    r = get(h.get_result_async())
    assert r.status == GoalStatus.STATUS_CANCELED and not r.result.success

    (stub / "mode").write_text("")
    h = get(ac.send_goal_async(action.Goal(spec="{}", name="c")))
    assert h.accepted and get(h.get_result_async()).result.success


def test_accepted_goal_that_never_runs(client):
    """rclpy does not run an accepted goal when its client has gone: the next goal must still be taken."""
    from rclpy.action import GoalResponse

    ac, action = client
    assert ac.server._goal(action.Goal()) == GoalResponse.ACCEPT
    h = get(ac.send_goal_async(action.Goal(spec="{}", name="a")))
    assert h.accepted and get(h.get_result_async()).result.success


def test_server_stops_the_stage_on_sigint(stub, tmp_path):
    pytest.importorskip("rclpy")
    pytest.importorskip("agentic_sim_world_gen_interfaces")
    import signal

    (stub / "mode").write_text("hang resolve")
    env = {**os.environ, "ROS_DOMAIN_ID": "78"}
    srv = subprocess.Popen(
        [sys.executable, "-m", "agentic_sim_world_gen_ros.generate_world_server", "--ros-args", "-p",
         f"cli_command:={sys.executable} {stub / 'stub_cli.py'}", "-p", f"output_root:={tmp_path / 'w'}"], env=env)
    goal = subprocess.Popen(["ros2", "action", "send_goal", "/generate_world", "agentic_sim_world_gen_interfaces/action/GenerateWorld",
                             "{spec: '{}', name: a}"], env=env, stdout=subprocess.DEVNULL)
    try:
        wait_for(lambda: (stub / "pids").exists() and (stub / "pids").read_text(), 30)
        srv.send_signal(signal.SIGINT)
        srv.wait(20)
        for pid in (stub / "pids").read_text().split():
            wait_for(lambda pid=pid: gone(pid), 5)
    finally:
        for p in (goal, srv):
            p.kill()
            p.wait()
