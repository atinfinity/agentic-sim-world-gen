"""ros2_package / bringup_start warn when scene.usda was composed from an earlier scene: judged by the hash
compose_scene records (preview.json made_from.usd), not by file times, so a compose right before never warns."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest
from test_preview_page import scene  # noqa: F401  (fixture: a 4x3 m study with a desk and a chair)

from agentic_sim_world_gen import service

pytest.importorskip("pxr")

OUTPUTS = Path(__file__).resolve().parent.parent / "ros2" / "agentic_sim_world_gen_ros" / "agentic_sim_world_gen_ros" / "outputs.py"
ROBOT = {"format_version": 1, "model": "turtlebot3_burger", "prim": "/World/Robot",
         "pose": {"x": 1.0, "y": 1.0, "z": 0.01, "yaw_deg": 0.0}, "place": "start",
         "topics": {"clock": "/clock", "tf": "/tf", "scan": "/scan", "odom": "/odom", "cmd_vel": "/cmd_vel"},
         "frames": {"odom": "odom", "base_link": "base_link", "base_scan": "base_scan"}, "radius": 0.105}


def outputs():
    """agentic_sim_world_gen_ros.outputs (standard library only) loaded from its file, with no ROS 2 install."""
    spec = importlib.util.spec_from_file_location("agentic_sim_world_gen_ros_outputs", OUTPUTS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def warned(d: Path) -> tuple[bool, bool]:
    """(ros2_package warns, bringup_start's check warns) with stand-in nav/ and ros/ files: both must agree."""
    (d / "nav").mkdir(exist_ok=True)
    (d / "ros").mkdir(exist_ok=True)
    (d / "nav" / "map.pgm").write_bytes(b"P5\n2 2\n255\n\x00\xff\xff\x00")
    (d / "nav" / "map.yaml").write_text("image: map.pgm\nresolution: 0.05\norigin: [0, 0, 0]\n")
    (d / "nav" / "nav.json").write_text(json.dumps({"made_from": "", "robot": {"radius": 0.2}}))
    (d / "ros" / "robot.json").write_text(json.dumps(ROBOT))
    r = service.ros2_package(d)
    assert r["ok"], r
    out = any("compose_scene" in w for w in r["warnings"]), outputs().usd_stale(d) is not None
    for sub in ("nav", "ros", "ros2_pkg"):  # stand-ins only: status() would read them on the next save
        shutil.rmtree(d / sub)
    return out


def test_no_warning_right_after_compose_then_one_after_move(scene):  # noqa: F811
    service.compose_scene(scene)
    assert warned(scene) == (False, False)
    service.set_assumptions(scene, [{"item": "density", "value": "lived-in"}])
    assert warned(scene) == (False, False)  # a save that does not change the USD
    service.move_object(scene, "chair", position=(1.0, 1.0))
    assert warned(scene) == (True, True)
    service.compose_scene(scene, log=False)  # as the preview page composes after an edit
    assert warned(scene) == (False, False)


def test_no_warning_in_a_variant_composed_by_make_variants(scene):  # noqa: F811
    r = service.make_variants(scene, count=1, seed=1, compose=True)
    v = scene / service.VARIANTS_DIR / r["variants"][0]["name"]
    assert (v / "scene.usda").exists()
    assert warned(v) == (False, False)


def test_hash_is_the_same_as_agentic_sim_world_gen(scene):  # noqa: F811
    from agentic_sim_world_gen.preview.page import NOT_IN_USD, STATE, scene_hash

    o = outputs()
    assert o.NOT_IN_USD == NOT_IN_USD and o.PREVIEW_STATE == STATE
    service.compose_scene(scene)
    assert o.scene_hash(scene) == scene_hash(scene)
