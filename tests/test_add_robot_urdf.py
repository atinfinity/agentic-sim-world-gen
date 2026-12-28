"""add_robot with a user's URDF: Isaac Sim is replaced by a small USD made here; needs pxr."""

import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from pxr import Sdf, Usd, UsdGeom, UsdPhysics

from agentic_sim_world_gen import cli, service

DIFFBOT = Path(__file__).parent / "fixtures" / "urdf" / "diffbot.urdf"
SPEC = {"radius": 0.2, "height": 0.3, "camera_mount": {"parent": "base_link", "xyz": [0.1, 0.0, 0.2]},
        "frictionless": ["caster"], "lidar": {"rays": 360, "range_min": 0.1, "range_max": 10.0, "hz": 5}}
SCENE = '#usda 1.0\n(\n    defaultPrim = "World"\n    metersPerUnit = 1\n    upAxis = "Z"\n)\n\ndef Xform "World"\n{\n}\n'


def _make_usd(usd_dir: Path, robot: str) -> str:
    path = usd_dir / robot / f"{robot}.usda"
    path.parent.mkdir(parents=True)
    stage = Usd.Stage.CreateNew(str(path))
    root = UsdGeom.Xform.Define(stage, f"/{robot}")
    stage.SetDefaultPrim(root.GetPrim())
    UsdPhysics.ArticulationRootAPI.Apply(root.GetPrim())
    for link in ("base_link", "left_wheel", "right_wheel", "caster", "base_scan"):
        p = UsdGeom.Xform.Define(stage, f"/{robot}/{link}").GetPrim()
        UsdPhysics.RigidBodyAPI.Apply(p)
    UsdGeom.XformCommonAPI(stage.GetPrimAtPath(f"/{robot}/base_scan")).SetTranslate((0.0, 0.0, 0.25))
    UsdPhysics.CollisionAPI.Apply(UsdGeom.Cube.Define(stage, f"/{robot}/caster/collisions").GetPrim())
    for j in ("left_wheel_joint", "right_wheel_joint", "caster_joint"):
        UsdPhysics.RevoluteJoint.Define(stage, f"/{robot}/joints/{j}")
    stage.Save()
    return f"{robot}/{robot}.usda"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache"))
    d = tmp_path / "s"
    d.mkdir()
    (d / "scene.usda").write_text(SCENE)
    calls: list[list[str]] = []

    def fake(script, args, timeout_s):
        calls.append(args)
        usd_dir = Path(args[args.index("--usd-dir") + 1])
        rel = _make_usd(usd_dir, "diffbot")
        Path(args[args.index("--out") + 1]).write_text(json.dumps({"ok": True, "usd": rel, "robot": "diffbot"}))
        return subprocess.CompletedProcess([], 0, "", ""), {}

    monkeypatch.setattr(service.isaac, "_run_isaac", fake)
    return d, calls


def _add(d, **kw):
    return service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec=SPEC, **kw)


def test_base_link_away_from_the_root_link_goes_to_the_pose(env, tmp_path):
    d, _ = env
    xml = DIFFBOT.read_text().replace("</robot>", '<link name="top"/><joint name="up" type="fixed"><parent link="top"/>'
                                      '<child link="base_link"/><origin xyz="0.1 0.02 0" rpy="0 0 1.5707963"/></joint></robot>')
    (tmp_path / "top.urdf").write_text(xml)
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=tmp_path / "top.urdf", robot_spec=SPEC)
    assert r["ok"], r
    text = (d / "ros" / "robot.usda").read_text()
    x, y = (float(v) for v in re.search(r"double3 xformOp:translate = \(([^,]+), ([^,]+),", text).groups())
    assert (x, y) == pytest.approx((1.0 - 0.02, 2.0 + 0.1), abs=1e-6)  # the root is turned by -90 degrees
    pose = json.loads((d / "ros" / "robot.json").read_text())["pose"]
    assert (pose["x"], pose["y"], pose["yaw_deg"]) == (1.0, 2.0, 0.0)


def test_the_camera_is_told_from_the_ground_and_base_link(env, tmp_path, monkeypatch):
    """Its mount may be high up, turned and under a root link that is not base_link: robot.json has where it really is."""
    d, _ = env
    xml = DIFFBOT.read_text().replace("</robot>", '<link name="top"/><joint name="up" type="fixed"><parent link="top"/>'
                                      '<child link="base_link"/><origin xyz="0.1 0.02 0" rpy="0 0 1.5707963"/></joint></robot>')
    (tmp_path / "top.urdf").write_text(xml)
    plain = globals()["_make_usd"]

    def with_mast(usd_dir, robot):
        rel = plain(usd_dir, robot)
        stage = Usd.Stage.Open(str(usd_dir / rel))
        mast = UsdGeom.Xform.Define(stage, f"/{robot}/mast_link")
        UsdPhysics.RigidBodyAPI.Apply(mast.GetPrim())
        api = UsdGeom.XformCommonAPI(mast)
        api.SetTranslate((0.1, 0.32, 1.0))  # 0.3 m ahead of base_link, which looks along the root's +Y
        api.SetRotate((0.0, 0.0, 180.0))
        stage.Save()
        return rel

    monkeypatch.setitem(globals(), "_make_usd", with_mast)
    spec = {**SPEC, "camera_mount": {"parent": "mast_link", "xyz": [0.0, 0.05, 0.2]}}
    r = service.add_robot(d, pose=(1.0, 2.0, 30.0), urdf=tmp_path / "top.urdf", robot_spec=spec, camera=True)
    assert r["ok"], r
    lens = r["camera"]["lens"]
    # against the layer itself: the camera prim's place and heading, seen from the pose
    stage = Usd.Stage.Open(str(d / "ros" / "robot.usda"))
    m = UsdGeom.XformCache().GetLocalToWorldTransform(stage.GetPrimAtPath(r["camera"]["prim"]))
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    x, y, z = lens["xyz"]
    # 0.01: the robot is put down that much above the ground
    assert tuple(m.ExtractTranslation()) == pytest.approx((1.0 + c * x - s * y, 2.0 + s * x + c * y, z + 0.01), abs=1e-3)
    assert z > 1.15
    for world, base in ((m.TransformDir((0, 0, -1)), lens["axes"][0]), (m.TransformDir((0, 1, 0)), lens["axes"][2])):
        assert tuple(world) == pytest.approx((c * base[0] - s * base[1], s * base[0] + c * base[1], base[2]), abs=1e-3)


def test_writes_layer_json_and_urdf_dir(env, tmp_path):
    d, calls = env
    before = hashlib.sha256((d / "scene.usda").read_bytes()).hexdigest()
    r = _add(d, camera=True)
    assert r["ok"], r
    assert hashlib.sha256((d / "scene.usda").read_bytes()).hexdigest() == before
    assert (d / "ros" / "urdf" / "diffbot" / "diffbot" / "diffbot.usda").exists()
    assert r["model"] == "diffbot" and len(calls) == 1
    for name in ("robot.usda", "robot.json"):
        text = (d / "ros" / name).read_text()
        assert str(tmp_path) not in text, name
    info = json.loads((d / "ros" / "robot.json").read_text())
    assert info["frame_prims"]["base_link"] == "base_link"
    assert info["lidar"]["z"] == 0.25  # base_scan above the ground (slam_eval)
    assert info["camera"]["prim"] == "/World/Robot/base_link/agentic_sim_world_gen_camera"
    text = (d / "ros" / "robot.usda").read_text()
    assert "@urdf/diffbot/diffbot/diffbot.usda@" in text
    from pxr import Usd, UsdShade

    stage = Usd.Stage.Open(str(d / "ros" / "robot.usda"))
    col = stage.GetPrimAtPath("/World/Robot/caster/collisions")  # the frictionless link became its collision prim
    mat, _ = UsdShade.MaterialBindingAPI(col).ComputeBoundMaterial("physics")
    assert mat and mat.GetPath() == "/World/Robot/FrictionlessMaterial"


def test_second_run_is_cached_and_a_change_converts_again(env, tmp_path):
    d, calls = env
    assert _add(d)["ok"] and len(calls) == 1
    r = _add(d)
    assert r["ok"] and r["urdf_cached"] is True and len(calls) == 1
    changed = tmp_path / "diffbot2.urdf"
    changed.write_text(DIFFBOT.read_text().replace('size="0.3 0.2 0.1"', 'size="0.4 0.2 0.1"'))
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=changed, robot_spec=SPEC)
    assert r["ok"] and r["urdf_cached"] is False and len(calls) == 2


def _nothing_written(d):
    assert not (d / "ros").exists()


def test_missing_spec(env):
    d, calls = env
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec={})
    assert not r["ok"] and "radius" in r["missing"] and "left_wheel_joint" in r["joints"] and not calls
    _nothing_written(d)


def test_wrong_joint_name(env):
    d, calls = env
    spec = {**SPEC, "drive": {"left_joint": "nope", "right_joint": "right_wheel_joint"}}
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec=spec)
    assert not r["ok"] and "'nope'" in r["error"] and not calls
    _nothing_written(d)


def test_frame_link_not_in_urdf(env):
    d, _ = env
    spec = {**SPEC, "frames": {"base_scan": "base_scan", "base_link": "no_such_link"}}
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec=spec)
    assert not r["ok"]  # frames.base_link is not a link of the URDF
    _nothing_written(d)


def test_robots_name_is_refused(env, tmp_path):
    d, calls = env
    p = tmp_path / "tb3.urdf"
    p.write_text(DIFFBOT.read_text().replace('name="diffbot"', 'name="turtlebot3_burger"'))
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=p, robot_spec=SPEC)
    assert not r["ok"] and "built-in" in r["error"] and not calls
    _nothing_written(d)


def test_camera_needs_mount(env):
    d, calls = env
    spec = {k: v for k, v in SPEC.items() if k != "camera_mount"}
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec=spec, camera=True)
    assert not r["ok"] and "camera_mount" in r["error"] and not calls
    _nothing_written(d)


def test_no_isaac(env, monkeypatch, tmp_path):
    d, _ = env
    monkeypatch.undo()
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_CACHE", str(tmp_path / "cache2"))
    monkeypatch.setenv("ISAACSIM_PYTHON", str(tmp_path / "nope"))
    r = _add(d)
    assert not r["ok"] and "Isaac Sim not found" in r["error"]
    _nothing_written(d)


def _mesh_robot(tmp_path, fn):
    """diffbot with a mesh on the caster: a local one (urdf folder/meshes/m.stl) or package://pk/m.stl."""
    root = tmp_path / "pk"
    (root / "urdf").mkdir(parents=True)
    (root / "meshes").mkdir()
    (root / "meshes" / "m.stl").write_bytes(b"one")
    p = root / "urdf" / "diffbot.urdf"
    text = DIFFBOT.read_text().replace('<visual><geometry><sphere radius="0.025"/></geometry></visual>',
                                       f'<visual><geometry><mesh filename="{fn}"/></geometry></visual>')
    p.write_text(text)
    return p, root / "meshes" / "m.stl"


@pytest.mark.parametrize("fn", ["../meshes/m.stl", "package://pk/meshes/m.stl"])
def test_mesh_change_converts_again(env, tmp_path, fn):
    d, calls = env
    p, mesh = _mesh_robot(tmp_path, fn)
    assert service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=p, robot_spec=SPEC)["ok"] and len(calls) == 1
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=p, robot_spec=SPEC)
    assert r["urdf_cached"] is True and len(calls) == 1
    mesh.write_bytes(b"two")
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=p, robot_spec=SPEC)
    assert r["ok"] and r["urdf_cached"] is False and len(calls) == 2


@pytest.mark.parametrize("fn", ["../meshes/m.stl", "package://pk/meshes/m.stl"])
def test_missing_mesh_is_refused(env, tmp_path, fn):
    d, calls = env
    p, mesh = _mesh_robot(tmp_path, fn)
    mesh.unlink()
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=p, robot_spec=SPEC)
    assert not r["ok"] and any("m.stl" in f for f in r["missing_files"]) and not calls
    _nothing_written(d)


def test_failed_conversion_leaves_no_cache(env, monkeypatch, tmp_path):
    d, _ = env

    def fail(script, args, timeout_s):
        return subprocess.CompletedProcess([], 1, "", "boom"), {}

    monkeypatch.setattr(service.isaac, "_run_isaac", fail)
    r = _add(d)
    assert not r["ok"]
    root = Path(tmp_path / "cache" / "urdf")
    assert not root.exists() or not list(root.iterdir())
    _nothing_written(d)


def _fake_usd(monkeypatch, build):
    def fake(script, args, timeout_s):
        usd_dir = Path(args[args.index("--usd-dir") + 1])
        rel = _make_usd(usd_dir, "diffbot")
        build(usd_dir / rel)
        Path(args[args.index("--out") + 1]).write_text(json.dumps({"ok": True, "usd": rel, "robot": "diffbot"}))
        return subprocess.CompletedProcess([], 0, "", ""), {}

    monkeypatch.setattr(service.isaac, "_run_isaac", fake)


def test_usd_without_joint_is_refused(env, monkeypatch):
    d, _ = env

    def build(path):
        stage = Usd.Stage.Open(str(path))
        stage.RemovePrim("/diffbot/joints/left_wheel_joint")
        stage.Save()

    _fake_usd(monkeypatch, build)
    r = _add(d)
    assert not r["ok"] and "left_wheel_joint" in r["error"]
    _nothing_written(d)


def test_usd_without_articulation_root_is_refused(env, monkeypatch):
    d, _ = env

    def build(path):
        stage = Usd.Stage.Open(str(path))
        stage.GetPrimAtPath("/diffbot").RemoveAPI(UsdPhysics.ArticulationRootAPI)
        stage.Save()

    _fake_usd(monkeypatch, build)
    r = _add(d)
    assert not r["ok"] and "ArticulationRoot" in r["error"]
    _nothing_written(d)


@pytest.mark.parametrize("key,val", [
    ("camera_mount", {"parent": "base_link", "xyz": [0.1, 0.2]}),
    ("camera_mount", {"parent": 3, "xyz": [0, 0, 0]}),
    ("camera_mount", {"parent": "base_link", "xyz": "abc"}),
    ("lidar", {"rays": "360", "range_min": 0.1, "range_max": 10.0, "hz": 5}),
    ("lidar", {"rays": 360, "range_min": -0.1, "range_max": 10.0, "hz": 5}),
    ("lidar", {"rays": 360, "range_min": 11.0, "range_max": 10.0, "hz": 5}),
    ("frictionless", "caster"),
    ("packages", ["x"]),
    ("packages", {"pkg": None}),
    ("packages", {"pkg": 3}),
])
def test_bad_spec_values_are_refused(env, key, val):
    d, calls = env
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec={**SPEC, key: val})
    assert not r["ok"] and not calls
    _nothing_written(d)


def test_cli_lists_joints_and_links(env, capsys, tmp_path):
    d, _ = env
    assert cli.main(["add-robot", str(d), "--pose=1,2,0", "--urdf", str(DIFFBOT)]) == 1
    out = capsys.readouterr().out
    assert "joints: " in out and "left_wheel_joint (continuous)" in out and "links: base_link" in out
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({k: v for k, v in SPEC.items() if k != "camera_mount"}))
    assert cli.main(["add-robot", str(d), "--pose=1,2,0", "--urdf", str(DIFFBOT), "--robot-spec", str(spec), "--camera"]) == 1
    assert "links: base_link" in capsys.readouterr().out


def test_frictionless_covers_every_shape_of_the_link(tmp_path):
    """All collision shapes of the caster, and none of a link below it."""
    usd = tmp_path / _make_usd(tmp_path, "diffbot")
    stage = Usd.Stage.Open(str(usd))
    UsdPhysics.CollisionAPI.Apply(UsdGeom.Sphere.Define(stage, "/diffbot/caster/collisions2").GetPrim())
    UsdPhysics.RigidBodyAPI.Apply(UsdGeom.Xform.Define(stage, "/diffbot/caster/below").GetPrim())
    UsdPhysics.CollisionAPI.Apply(UsdGeom.Cube.Define(stage, "/diffbot/caster/below/shape").GetPrim())
    stage.Save()
    row = {"drive": {"left_joint": "left_wheel_joint", "right_joint": "right_wheel_joint"},
           "frames": {"base_link": "base_link", "base_scan": "base_scan"}, "frictionless": ["caster"]}
    r = service.robot._inspect_urdf_usd(usd, row)
    assert r["ok"] and r["frictionless"] == ["caster/collisions", "caster/collisions2"], r
    r = service.robot._inspect_urdf_usd(usd, {**row, "frictionless": ["left_wheel"]})  # binding the link would cover its children
    assert not r["ok"] and "'left_wheel' has no collision shape of its own" in r["error"]


def test_urdf_dir_is_replaced_whole(env):
    d, _ = env
    assert _add(d)["ok"]
    stale = d / "ros" / "urdf" / "diffbot" / "stale.txt"
    stale.write_text("x")
    assert _add(d)["ok"]
    assert not stale.exists()
    assert not [p for p in (d / "ros" / "urdf").iterdir() if p.name != "diffbot"]


def test_failed_layer_keeps_the_old_urdf_dir(env, monkeypatch):
    d, _ = env
    assert _add(d)["ok"]
    marker = d / "ros" / "urdf" / "diffbot" / "marker.txt"
    marker.write_text("old")
    from agentic_sim_world_gen.usd import robot as _robot

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(_robot, "write_layer", boom)
    with pytest.raises(RuntimeError):
        _add(d)
    assert marker.exists()
    assert not [p for p in (d / "ros" / "urdf").iterdir() if p.name != "diffbot"]


def _axle_height_robot(tmp_path):
    """diffbot with its root link at axle height: the wheel joints at z = 0, so the wheels reach 0.05 m below it."""
    p = tmp_path / "axle.urdf"
    p.write_text(DIFFBOT.read_text().replace('0.12 0.05"', '0.12 0"'))
    return p


def test_wheels_start_above_the_ground(env, tmp_path):
    d, _ = env
    assert _add(d)["pose"]["z"] == pytest.approx(0.01)  # the root link is on the ground
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=_axle_height_robot(tmp_path), robot_spec=SPEC)
    assert r["ok"] and r["pose"]["z"] == pytest.approx(0.06)  # wheel bottoms at 0.01, as every robot
    assert r["lidar"]["z"] == 0.3  # the scan link is measured from the ground too
    stage = Usd.Stage.Open(str(d / "ros" / "robot.usda"))
    t = stage.GetPrimAtPath("/World/Robot").GetAttribute("xformOp:translate").Get()
    assert t[2] == pytest.approx(0.06)


def test_wheels_above_the_root_link_do_not_lower_the_robot(env, tmp_path):
    d, _ = env
    p = tmp_path / "high.urdf"
    p.write_text(DIFFBOT.read_text().replace('0.12 0.05"', '0.12 0.2"'))
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=p, robot_spec=SPEC)
    assert r["ok"] and r["pose"]["z"] == pytest.approx(0.01)


def test_wheels_start_above_a_raised_floor(env, tmp_path):
    """The same on top of what check_place says (a scene definition with a raised floor)."""
    from tests.test_nav import make
    from tests.test_usability import DOOR

    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: []})())
    try:
        d = make(tmp_path / "r", [], width=4.0, depth=6.0, openings=DOOR,
                 levels=[{"id": "back", "rect": [0, 4, 4, 6], "height": 0.3}])
    finally:
        service.set_provider(None)
    (d / "scene.usda").write_text(SCENE)
    r = service.add_robot(d, pose=(2.0, 5.0, 0.0), urdf=_axle_height_robot(tmp_path), robot_spec=SPEC)
    assert r["ok"] and r["pose"]["z"] == pytest.approx(0.36)


def test_conversion_timeout_is_an_error(env, monkeypatch, tmp_path):
    d, _ = env

    def slow(script, args, timeout_s):
        raise subprocess.TimeoutExpired(["python"], timeout_s)

    monkeypatch.setattr(service.isaac, "_run_isaac", slow)
    r = _add(d)
    assert not r["ok"] and "took more than 900 s" in r["error"]
    assert not list((tmp_path / "cache" / "urdf").iterdir())
    _nothing_written(d)


def test_timeout_stops_the_child_of_python_sh(monkeypatch, tmp_path):
    """python.sh runs Python as a child: it must not outlive the timeout and write into the cache later."""
    late, started = tmp_path / "late", tmp_path / "started"
    sh = tmp_path / "python.sh"
    sh.write_text(f'#!/bin/sh\n(touch "{started}"; sleep 3; touch "{late}") &\nwait\n')
    sh.chmod(0o755)
    monkeypatch.setattr(service.isaac, "isaac_python", lambda: sh)
    monkeypatch.setattr(service.isaac.isaac_worker, "run", lambda *a: None)
    with pytest.raises(subprocess.TimeoutExpired):
        service.isaac._run_isaac(Path("x.py"), [], 1)
    assert started.exists()
    time.sleep(3)
    assert not late.exists()


def test_a_kill_of_the_command_stops_isaac(tmp_path):
    """SIGTERM or a closed terminal (SIGHUP) does not reach Isaac Sim's own process group: the command passes it on."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        late, started = tmp_path / f"late{sig}", tmp_path / f"started{sig}"
        sh = tmp_path / "python.sh"
        sh.write_text(f'#!/bin/sh\n(touch "{started}"; sleep 3; touch "{late}") &\nwait\n')
        sh.chmod(0o755)
        code = ("import signal, sys; from pathlib import Path; from agentic_sim_world_gen import cli, service\n"
                "signal.signal(signal.SIGHUP, signal.SIG_DFL)  # nohup leaves it ignored\n"
                f"service.isaac.isaac_python = lambda: Path({str(sh)!r})\n"
                "service.isaac.isaac_worker.run = lambda *a: None\n"
                "cli.build_parser = lambda: type('P', (), {'parse_args': lambda s, a: type('A', (), "
                "{'fn': lambda s, a: service.isaac._run_isaac(Path('x.py'), [], 60)})()})()\ncli.main()")
        p = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
        end = time.monotonic() + 30
        while not started.exists() and time.monotonic() < end:
            time.sleep(0.05)
        assert started.exists()
        p.send_signal(sig)
        assert p.wait(10) == 128 + sig
        time.sleep(3)
        assert not late.exists()


def _gone(pgid):
    end = time.monotonic() + 5  # killed, and gone as soon as init has reaped its child
    while time.monotonic() < end:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return True
        time.sleep(0.05)
    os.killpg(pgid, signal.SIGKILL)
    return False


@pytest.fixture
def slow_isaac(tmp_path, monkeypatch):
    """An Isaac Sim that only sleeps."""
    sh = tmp_path / "python.sh"
    sh.write_text("#!/bin/sh\nsleep 30 &\nwait\n")
    sh.chmod(0o755)
    monkeypatch.setattr(service.isaac, "isaac_python", lambda: sh)
    monkeypatch.setattr(service.isaac.isaac_worker, "run", lambda *a: None)


def test_a_signal_while_isaac_starts_stops_it_too(slow_isaac, monkeypatch):
    """It comes when Popen has started the process and has not returned yet: seen on a busy CI machine."""
    pids = []

    class Slow(subprocess.Popen):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            pids.append(self.pid)
            signal.raise_signal(signal.SIGTERM)

    def stop(n, _):
        raise SystemExit(128 + n)

    monkeypatch.setattr(service.isaac.subprocess, "Popen", Slow)
    old = signal.signal(signal.SIGTERM, stop)
    try:
        t = time.monotonic()
        with pytest.raises(SystemExit) as e:
            service.isaac._run_isaac(Path("x.py"), [], 60)
        assert e.value.code == 128 + signal.SIGTERM and time.monotonic() - t < 10
        assert signal.getsignal(signal.SIGTERM) is stop
    finally:
        signal.signal(signal.SIGTERM, old)
    assert len(pids) == 1 and _gone(pids[0])


def test_stop_running_waits_for_a_start_in_another_thread(slow_isaac, monkeypatch):
    """The MCP server runs a tool in a thread, and its signal handler in the main one."""
    pids, started = [], threading.Event()

    class Slow(subprocess.Popen):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            pids.append(self.pid)
            started.set()
            time.sleep(0.3)

    monkeypatch.setattr(service.isaac.subprocess, "Popen", Slow)
    t = threading.Thread(target=service.isaac._run_isaac, args=(Path("x.py"), [], 60))
    t.start()
    assert started.wait(10)
    service.isaac.stop_running()
    assert _gone(pids[0])
    t.join(10)
    assert not t.is_alive()


def test_held_signals_all_arrive_and_the_handlers_come_back():
    seen = []
    nums = (signal.SIGHUP, signal.SIGTERM)
    old = {n: signal.signal(n, lambda n, _: seen.append(n)) for n in nums}
    mine = {n: signal.getsignal(n) for n in nums}
    try:
        release = service.isaac._hold_signals()
        for n in nums:
            signal.raise_signal(n)
        assert seen == []
        release()
        assert seen == list(nums) and {n: signal.getsignal(n) for n in nums} == mine
    finally:
        for n, h in old.items():
            signal.signal(n, h)


def test_cli_urdf_and_robot_spec(env, tmp_path, capsys):
    d, calls = env
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({**SPEC, "radius": 0.23}))
    assert cli.main(["add-robot", str(d), "--pose=1,2,0", "--urdf", str(DIFFBOT), "--robot-spec", str(spec)]) == 0, capsys.readouterr()
    info = json.loads((d / "ros" / "robot.json").read_text())
    assert info["model"] == "diffbot" and info["radius"] == 0.23 and len(calls) == 1


@pytest.mark.parametrize("over", [{"drive": 5}, {"frames": 5}, {"topics": "x"}, {"odom_hz": 0}, {"radius": True}])
def test_wrong_types_are_an_answer(env, over):
    d, calls = env
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec={**SPEC, **over})
    assert not r["ok"] and next(iter(over)) in r["error"] and not calls
    _nothing_written(d)


@pytest.mark.parametrize("given", ["base_link_0", "body/base_link_0"])
def test_frame_prims_names_the_prim_of_a_renamed_link(tmp_path, given):
    """The importer may give a link's prim another name: its name, or its path from the robot's root."""
    from agentic_sim_world_gen.service.robot import _inspect_urdf_usd

    usd = tmp_path / _make_usd(tmp_path, "diffbot")
    text = usd.read_text().replace('def Xform "base_link"', 'def Xform "base_link_0"')
    stage = Usd.Stage.Open(str(usd))
    del stage
    if "/" in given:
        text = text.replace('def Xform "base_link_0" (', 'def Xform "body"\n    {\n    def Xform "base_link_0" (', 1)
        at = text.index("}", text.index('"base_link_0"'))
        text = text[:at] + "}\n" + text[at:]
    usd = usd.with_name("renamed.usda")
    usd.write_text(text)
    row = {"drive": {"left_joint": "left_wheel_joint", "right_joint": "right_wheel_joint"},
           "frames": {"base_link": "base_link", "base_scan": "base_scan"}}
    assert "'base_link' is not a prim" in _inspect_urdf_usd(usd, row)["error"]
    got = _inspect_urdf_usd(usd, {**row, "frame_prims": {"base_link": given}})
    assert got["ok"], got
    assert got["frame_prims"] == {"base_link": given, "base_scan": "base_scan"}
    for bad in ("nope", "/diffbot/base_link_0", "../x", "a b"):
        assert _inspect_urdf_usd(usd, {**row, "frame_prims": {"base_link": bad}})["error"] == \
            f"frame_prims.base_link {bad!r} is not a prim of the converted USD"


def test_frame_prims_reads_the_links_of_the_usd_not_each_other(tmp_path):
    from agentic_sim_world_gen.service.robot import _inspect_urdf_usd

    usd = tmp_path / _make_usd(tmp_path, "diffbot")
    row = {"drive": {"left_joint": "left_wheel_joint", "right_joint": "right_wheel_joint"},
           "frames": {"base_link": "base_link", "base_scan": "base_scan"}}
    layer = Sdf.Layer.FindOrOpen(str(usd))
    Sdf.CreatePrimInLayer(layer, "/diffbot/geo").specifier = Sdf.SpecifierDef
    for name in ("base_link", "base_scan"):  # below another prim: found by name only
        Sdf.CopySpec(layer, f"/diffbot/{name}", layer, f"/diffbot/geo/{name}")
        del layer.GetPrimAtPath("/diffbot").nameChildren[name]
    layer.Export(str(usd.with_name("nested.usda")))
    got = _inspect_urdf_usd(usd.with_name("nested.usda"),
                            {**row, "frame_prims": {"base_link": "base_scan", "base_scan": "base_link"}})
    assert got["frame_prims"] == {"base_link": "geo/base_scan", "base_scan": "geo/base_link"}


def test_frame_prims_of_an_unknown_frame_is_refused(env):
    d, calls = env
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec={**SPEC, "frame_prims": {"base_lnk": "x"}})
    assert not r["ok"] and any(m.startswith("frame_prims.base_lnk (not a frame") for m in r["missing"]) and not calls


def test_max_speed_and_lidar_height_go_into_robot_json(env):  # ros2_pkg reads max_speed there
    d, _ = env
    assert "max_speed" not in _add(d)
    more = {"max_speed": 0.4, "lidar": {**SPEC["lidar"], "z": 0.21}, "topics": {"reset_pose": "/again"}}
    r = service.add_robot(d, pose=(1.0, 2.0, 0.0), urdf=DIFFBOT, robot_spec={**SPEC, **more})
    assert r["ok"], r
    got = json.loads((d / "ros" / "robot.json").read_text())
    assert got["max_speed"] == 0.4 and got["lidar"]["z"] == 0.21 and got["topics"]["reset_pose"] == "/again"
