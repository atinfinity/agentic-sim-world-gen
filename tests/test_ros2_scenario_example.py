"""ros2/examples/scenario_execution, without ROS: the external method of the scenario, the references of its
parameter file, and the sample worlds' packages, which must be what the generator writes now. door_closes.osc: the
places, the distances and the door service it names are those of the world made from two_rooms_door.json.

To regenerate the packages after changing the templates (from the repository root):
    uv run python tests/test_ros2_scenario_example.py
"""

import importlib.util
import json
import math
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

EXAMPLE = Path(__file__).resolve().parent.parent / "ros2" / "examples" / "scenario_execution"
WORLDS = sorted(p.parent.parent for p in EXAMPLE.glob("worlds/*/nav/places.json"))
RUNS = [doc["drive_to_place"] for doc in yaml.safe_load_all((EXAMPLE / "worlds.yaml").read_text())]
OSC = (EXAMPLE / "drive_to_place.osc").read_text()
DEFAULTS = dict(re.findall(r'^    (\w+): string = "([^"]*)"', OSC, re.MULTILINE))
DOOR_OSC = (EXAMPLE / "door_closes.osc").read_text()


def load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_places():
    return load(EXAMPLE / "agentic_sim_world_gen_places.py")


def render(world: Path) -> dict[str, bytes]:
    from agentic_sim_world_gen import ros2_pkg

    robot = json.loads((world / "ros" / "robot.json").read_text())
    made_from = json.loads((world / "nav" / "nav.json").read_text())["made_from"]
    # scene_dir is only recorded (launch, agentic_sim_world_gen.json); not a real folder
    return ros2_pkg.render(world.name, robot, f"/path/to/scenes/{world.name}", world / "nav", made_from)


def regenerate() -> None:
    from agentic_sim_world_gen import ros2_pkg

    for world in WORLDS:
        shutil.rmtree(world / "ros2_pkg", ignore_errors=True)
        ros2_pkg.write(render(world), world / "ros2_pkg" / world.name)


def test_colcon_of_ros2_skips_the_samples():
    # the docs build with --base-paths ros2 <scene>/ros2_pkg: a scene named like a sample would be a duplicate package
    assert (EXAMPLE.parent / "COLCON_IGNORE").is_file()


def test_pose_in_radians(tmp_path):
    f = tmp_path / "places.json"
    f.write_text(json.dumps({"places": [{"name": "dock_a", "id": "dock:a", "x": 1.5, "y": -2.0, "yaw_deg": 90.0}]}))
    pose = load_places().pose
    got = pose(str(f), "dock_a")
    assert got["position"] == {"x": 1.5, "y": -2.0, "z": 0.0}
    assert got["orientation"] == {"roll": 0.0, "pitch": 0.0, "yaw": pytest.approx(math.pi / 2)}
    assert pose(str(f), "dock:a") == got


def test_unknown_place_lists_the_names():
    with pytest.raises(ValueError, match="no place 'kitchen' in .*it has: start_open_area, room, dock_bookshelf"):
        load_places().pose("worlds/study_room/nav/places.json", "kitchen")


@pytest.mark.parametrize("run", [DEFAULTS, *RUNS], ids=lambda r: r["package"])
def test_runs_point_at_the_samples(run):
    assert set(run) == {"package", "places_json", "goal"} == set(DEFAULTS)
    world = EXAMPLE / "worlds" / run["package"]
    assert (world / "ros2_pkg" / run["package"] / "package.xml").exists()
    assert EXAMPLE / run["places_json"] == world / "nav" / "places.json"  # the places of the map that is launched
    goal = load_places().pose(run["places_json"], run["goal"])["position"]
    start = json.loads((world / "ros" / "robot.json").read_text())["pose"]
    assert math.dist((goal["x"], goal["y"]), (start["x"], start["y"])) > 1.0  # it has to drive


def test_every_world_is_run_once_with_its_own_map():
    assert sorted(r["package"] for r in RUNS) == [w.name for w in WORLDS]
    assert len({(w / "nav" / "map.pgm").read_bytes() for w in WORLDS}) == len(WORLDS)


@pytest.mark.parametrize("osc", [OSC, DOOR_OSC], ids=["drive_to_place", "door_closes"])
def test_the_result_does_not_need_emit(osc):
    # scenario_execution 1.10.0 misses `emit end` and `emit fail` in a parameter file with several documents
    code = "\n".join(line.split("#")[0] for line in osc.splitlines())
    assert not re.search(r"\bemit\b", code)
    assert "wait_for_shutdown: false" in code


@pytest.mark.parametrize("osc", [OSC, DOOR_OSC], ids=["drive_to_place", "door_closes"])
def test_external_methods_exist(osc):
    names = re.findall(r"is external agentic_sim_world_gen_places\.(\w+)\(\)", osc)
    assert names and all(callable(getattr(load_places(), n, None)) for n in names)


def test_the_door_opens_shuts_and_opens():
    calls = re.findall(r'service_call\("/doors/door/open", "std_srvs.srv.SetBool", \'{\\"data\\": (\w+)}\'\)', DOOR_OSC)
    assert calls == ["True", "False", "True"] and DOOR_OSC.count("service_call(") == 3
    checks = re.findall(r'"([\d.]+)", member_name: "data", comparison_operator: comparison_operator!(\w+)\)', DOOR_OSC)
    assert checks == [("0.98", "ge"), ("0.02", "le")]
    # shut for a while, or a failure as soon as the robot is behind the door
    waiting = DOOR_OSC.split("one_of:")[1].split('log("The door opens again")')[0]
    assert "wait elapsed(shut_for)" in waiting and "tf_close_to" in waiting and "success_is_failure()" in waiting


def test_the_door_scenario_launches_the_generated_package():
    launch = next(EXAMPLE.glob("worlds/*/ros2_pkg/*/launch/bringup.launch.py")).read_text()
    name, arg = re.search(r'ros_launch\(package, "([^"]+)", \[key_value\("(\w+)", isaac_python\)\]', DOOR_OSC).groups()
    assert name == "bringup.launch.py" and f'"{arg}"' in launch
    package, places_json = (re.search(rf'^    {k}: string = "([^"]*)"', DOOR_OSC, re.MULTILINE)[1]
                            for k in ("package", "places_json"))
    assert places_json == f"{package}/nav/places.json"


@pytest.mark.parametrize("world", WORLDS, ids=lambda w: w.name)
def test_packages_match_the_generator(world):
    pkg = world / "ros2_pkg" / world.name
    want = render(world)
    have = {str(p.relative_to(pkg)): p.read_bytes() for p in sorted(pkg.rglob("*")) if p.is_file()}
    hint = "regenerate with: uv run python tests/test_ros2_scenario_example.py"
    assert set(have) == set(want), f"files differ: {sorted(set(have) ^ set(want))}; {hint}"
    bad = [k for k in want if have[k] != want[k]]
    assert not bad, f"{bad} differ from the generator; {hint}"


@pytest.fixture(scope="module")
def door_world(tmp_path_factory):
    """two_rooms_door.json through resolve and nav-map (no objects: nothing is searched for)."""
    from agentic_sim_world_gen import service

    d = tmp_path_factory.mktemp("door") / "two_rooms_door"
    service.create_scene(json.loads((EXAMPLE / "two_rooms_door.json").read_text()), str(d), preferences=False)
    service.nav_map(str(d), 0.105)
    return d


def test_the_door_scenario_fits_its_world(door_world):
    pytest.importorskip("pxr")
    from agentic_sim_world_gen import service
    from agentic_sim_world_gen.usd.door import prim_name

    room = service.load(str(door_world)).spec.room
    (door,) = room.openings
    assert door.style == "auto_sliding"
    assert set(re.findall(r"/doors/(\w+)/", DOOR_OSC)) == {prim_name(door.id)}  # as in scripts/isaac/ros_run.py
    assert f'"{door_world.name}"' in DOOR_OSC  # the package's name is the folder's

    wall = next(w for w in room.plan.walls if w.id == door.wall)
    door_x, door_y = wall.start[0], wall.start[1] + door.offset
    position = load_places().position
    near = [(float(m), position(door_world / "nav" / "places.json", name)) for m, name in re.findall(
        r'tf_close_to\(threshold: ([\d.]+)m, reference_point: places.position\(places_json, "(\w+)"\)\)', DOOR_OSC)]
    (shut_at, before), (behind_at, behind) = near
    assert all(p["y"] == pytest.approx(door_y, abs=0.05) for p in (before, behind))
    assert before["x"] + 0.105 < door_x < behind["x"]
    assert door_x - (before["x"] - shut_at) > 0.9  # the robot is still that far from the door when it shuts
    assert behind["x"] - behind_at > door_x + 0.105  # only a robot that is through the door is near the goal
    assert behind["x"] - behind_at < door_x + 0.35  # and it is noticed soon after the door
    assert '"zone_east_room"))' in DOOR_OSC.split("nav_to_pose(")[1].splitlines()[0]


if __name__ == "__main__":
    regenerate()
    print(f"wrote {[w.name for w in WORLDS]}", file=sys.stderr)
