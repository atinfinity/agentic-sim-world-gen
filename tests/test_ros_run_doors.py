"""scripts/isaac/ros_run.py: the values that hold an automatic door, and its position."""

import importlib.util
from pathlib import Path

import pytest
from pxr import Usd

from agentic_sim_world_gen.layout.room import RoomGeometry
from agentic_sim_world_gen.scene.spec import SceneSpec
from agentic_sim_world_gen.usd.door import build_doors

PATH = Path(__file__).resolve().parent.parent / "scripts" / "isaac" / "ros_run.py"


@pytest.fixture(scope="module")
def rr():
    spec = importlib.util.spec_from_file_location("ros_run", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_door_constants(rr):
    assert rr.door_constants("open", 0.77) == (0.77, 0.77)
    assert rr.door_constants("shut", 0.77) == (0.0, 0.0)
    assert rr.door_constants("auto", 0.77) == (0.77, 0.0)


def test_door_position_is_of_the_panel_that_opened_less(rr):
    assert rr.door_position([0.0, 0.0], 0.8) == 0.0
    assert rr.door_position([0.8, 0.4], 0.8) == pytest.approx(0.5)
    assert rr.door_position([0.81, 0.82], 0.8) == 1.0


def test_a_robot_near_the_doorway(rr):
    ends = [(4.0, 1.25, 1.0), (4.0, 1.85, 1.0)]  # a 1.2 m doorway from y 0.95 to 2.15
    assert rr.near_door((1.01, 1.0, 0.0), ends, 0.02, 3.0)
    assert not rr.near_door((0.99, 1.0, 0.0), ends, 0.02, 3.0)
    assert rr.near_door((4.0, 5.1, 0.0), ends, 0.02, 3.0)  # from the doorway's side, not its middle
    assert not rr.near_door((4.0, 5.2, 0.0), ends, 0.02, 3.0)
    assert not rr.near_door((3.5, 1.5, 3.0), ends, 0.02, 3.0)  # on the floor above
    assert not rr.near_door((3.5, 1.5, -3.0), ends, 0.02, 3.0)  # and below
    assert rr.near_door((3.5, 1.5, 0.0), [(x, y, 2.5) for x, y, _ in ends], 0.02, 3.0)  # a 5 m door


def test_the_scene_has_what_the_bridge_reads(rr):
    """ros_run.py finds a door by its customData and writes the two constants of its sensor graph."""
    spec = SceneSpec.model_validate({"name": "d", "room": {"width": 5, "depth": 4, "height": 2.6, "openings": [
        {"id": "entry-1", "kind": "door", "wall": "south", "offset": 1.75, "width": 1.5, "height": 2.1,
         "style": "auto_sliding"}]}, "objects": []})
    stage = Usd.Stage.CreateInMemory()
    path, = build_doors(stage, RoomGeometry(spec.room), "/World/Room", lambda *_: None)
    p = stage.GetPrimAtPath(path)
    travel = p.GetCustomDataByKey("agentic_sim_world_gen:door")["travel"]
    assert p.GetName() == "entry_1"  # also a valid ROS 2 name
    for side in "LR":
        assert stage.GetPrimAtPath(f"{path}/Panel_{side}")
    values = [stage.GetPrimAtPath(f"{path}/Sensor/{n}").GetAttribute("inputs:value").Get() for n in ("open", "shut")]
    assert values == pytest.approx(rr.door_constants("auto", travel))
