# Drive to named places with scenario_execution

An example for [scenario_execution](https://github.com/cps-test-lab/scenario-execution) (OpenSCENARIO 2, `.osc`): it starts three worlds made with agentic-sim-world-gen one after the other, drives the robot with Nav2 to a named place (`nav/places.json`) in each, and writes the results to one `test.xml`. It uses the generated packages with `loopback:=true` (the light simulator that comes with Nav2), so it needs neither a GPU nor Isaac Sim.

| File | What |
|---|---|
| `drive_to_place.osc` | the scenario: start the launch, wait for Nav2, drive to `goal` |
| `worlds.yaml` | the worlds and their goals; each document (separated by `---`) is one run |
| `agentic_sim_world_gen_places.py` | the `external` methods that turn a name in `places.json` into a `pose_3d` or `position_3d` (yaw from degrees to radians) |
| `worlds/<name>/` | the sample scenes study_room, small_restaurant and datacenter_aisles of `examples/`, reduced to `nav/`, `ros/robot.json` and `ros2_pkg/<name>/` |
| `door_closes.osc`, `two_rooms_door.json` | the scenario of [Shut a door while the robot drives](#shut-a-door-while-the-robot-drives-isaac-sim) and the spec of its world |

## Run it

On ROS 2 Jazzy (Ubuntu 24.04), in this folder:

```bash
sudo apt install ros-jazzy-scenario-execution-ros ros-jazzy-scenario-execution-nav2 \
  ros-jazzy-nav2-bringup ros-jazzy-nav2-loopback-sim python3-colcon-common-extensions
source /opt/ros/jazzy/setup.bash
colcon build --base-paths worlds
source install/setup.bash
export PYTHONPATH=$PWD:$PYTHONPATH    # to find agentic_sim_world_gen_places.py

# one run (default: dock_bookshelf in study_room)
ros2 run scenario_execution_ros scenario_execution_ros drive_to_place.osc -o out

# the three worlds, one after the other
ros2 run scenario_execution_ros scenario_execution_ros drive_to_place.osc -o out --scenario-parameter-file worlds.yaml
```

The exit code is 0 when the robot got to every goal and 1 when any run failed. `out/test.xml` (JUnit) has the result of each world, with the reason of a failure. The runs are named `drive_to_place-0`, `drive_to_place-1` ... in the order of `worlds.yaml`.

- An unknown name fails and lists the names there are: `no place 'kitchen' in .../places.json; it has: start_door, room, dock_t1, ...`
- A goal the robot cannot reach fails with `Goal aborted`.
- When the launch cannot start (such as a wrong package name), the run fails after the 60 s it waits for Nav2. The reason is in the terminal output.
- A run may take 180 s (`timeout`). Raise it for a large world.
- If you change the `.osc`, do not rely on `emit end` or `emit fail`. In scenario_execution 1.10.0 neither works when the parameter file has two or more documents: with `emit end` the run waits for the time limit after the robot arrived and then fails, and with `emit fail` a run that should fail succeeds. To fail, use `success_is_failure()` (see `door_closes.osc`).
- At the end Nav2's `component_container_isolated` dies with `exit code -11` (in all 18 drives checked). The drive is over by then and the result does not change.
- There is no physics. The example checks the map, the goals and what Nav2 does with them, [not more](../../../docs/en/use-ros2-launch.md#nav2-without-a-simulator).

## Add your own world

Also in this folder:

```bash
uv run agentic-sim-world-gen nav-map <scene> && uv run agentic-sim-world-gen add-robot <scene> && uv run agentic-sim-world-gen ros2-pkg <scene>
colcon build --base-paths worlds <scene>/ros2_pkg && source install/setup.bash
```

- `<name>` below is the folder made in `<scene>/ros2_pkg/` (`my_room` for a scene folder `My-Room`).
- If the scene folder has the name of a sample (such as `study_room`), colcon stops with `Duplicate package names not supported`. Make the package with `agentic-sim-world-gen ros2-pkg <scene> --name <another name>`.

Add a document to `worlds.yaml`. `places.json` stays in the scene folder and is not in the generated package, so give its absolute path (a relative path starts at the folder of `agentic_sim_world_gen_places.py`).

```yaml
---
drive_to_place:
  package: <name>
  places_json: <scene>/nav/places.json
  goal: <a name in places.json>
```

Do not edit the sample packages by hand. After changing the generator's templates, write them again with `uv run python tests/test_ros2_scenario_example.py` in the repository root (the test fails when they differ).

## Shut a door while the robot drives (Isaac Sim)

`door_closes.osc` changes the world when the robot gets to a certain place. Two rooms are joined by an automatic door. The door shuts when the robot, on its way to the other room, comes near it, and opens again 10 s later. The run succeeds when Nav2 waits and gets to the goal after the door opened. It needs physics and a door, so it does not run with `loopback:=true`; it needs a GPU and Isaac Sim 6.1.

1. The door is held open (`true` to `/doors/door/open`) and the robot is sent to `zone_east_room` in the other room.
2. When the robot is within 0.7 m of `start_door`, the place in front of the door (`tf_close_to`), the door shuts (`false`). `/doors/door/position` tells that it is shut.
3. The scenario waits for `shut_for` (10 s). A robot behind the door in that time is a failure.
4. The door opens. The run ends when Nav2 is at the goal.

The world is not included; make it in this folder. Install scenario_execution and set `PYTHONPATH` as [above](#run-it) (`nav2-loopback-sim` is not needed at run time, but the package depends on it).

```bash
uv run agentic-sim-world-gen resolve two_rooms_door.json -o two_rooms_door
uv run agentic-sim-world-gen compose two_rooms_door/scene.resolved.json
uv run agentic-sim-world-gen nav-map two_rooms_door --radius 0.105
uv run agentic-sim-world-gen add-robot two_rooms_door --pose 0.8,1.55,0
uv run agentic-sim-world-gen ros2-pkg two_rooms_door
colcon build --base-paths two_rooms_door/ros2_pkg && source install/setup.bash

cat > door.yaml <<'EOF'
door_closes:
  isaac_python: /path/to/isaac-venv/bin/python   # the python of the pip Isaac Sim
EOF
ros2 run scenario_execution_ros scenario_execution_ros door_closes.osc -o out --scenario-parameter-file door.yaml
```

`ros_launch` in the scenario starts Isaac Sim too. For Isaac Sim in a container see [use-ros2-launch.md](../../../docs/en/use-ros2-launch.md#in-a-container).

- What it did (Isaac Sim 6.1, TurtleBot3 Burger, 3 of 3 runs succeeded, about 47 s each): the robot stops about 0.45 m before the door. Nav2's recovery turns it 90° on the spot, and it waits. It is through the door about 6 s after the door began to open.
- If the door stays shut, Nav2 gives up and the run fails with `Goal aborted` (exit code 1; about 20 s after the door began to shut in one run). Try it with a longer `shut_for`. In a parameter file write whole seconds without the unit (`shut_for: 60`).
- `shut_for` and `timeout` are wall time. When Isaac Sim runs slower than real time, the door is shut for less simulation time. Running scenario_execution with `use_sim_time` does not work here: it needs `/clock` before the scenario starts, but this scenario starts Isaac Sim itself.
- When the launch cannot start (`isaac_python` missing, a wrong package name), the run fails only at the time limit of 600 s. It is that long because the first start of Isaac Sim takes minutes. If the terminal shows an error, stop with Ctrl-C.
- The door is held open at the start because it would otherwise stay shut until the robot is about 3 m away.
- The door's name is in `/doors/door/` (the `id` in `two_rooms_door.json`). For another world, change the names of the service and the topic, `start_door`, `zone_east_room` and the distances.
