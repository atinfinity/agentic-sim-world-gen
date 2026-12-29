# MCP server and tests

Part of [Use with ROS 2](use-ros2.md). Run a scene in ROS 2 from Claude Code or from a test.

## The ROS 2 side MCP server

`ros2/agentic_sim_world_gen_ros` is an MCP server that runs with ROS 2. It reads the scene's files (it does not
import agentic-sim-world-gen) and drives the generated package.

```bash
source /opt/ros/jazzy/setup.bash
python3 -m venv --system-site-packages ~/.venvs/agentic-sim-world-gen-ros
~/.venvs/agentic-sim-world-gen-ros/bin/pip install 'mcp>=2.3,<3'
export PYTHONPATH=~/.venvs/agentic-sim-world-gen-ros/lib/python3.12/site-packages:$PYTHONPATH
colcon build --base-paths ros2 <scene>/ros2_pkg
source install/setup.bash
ros2 run agentic_sim_world_gen_ros agentic-sim-world-gen-ros-mcp
```

Register it in your MCP client's config; replace `<repo>`, `<venv>` and `<scenes dir>`:

```json
{
  "mcpServers": {
    "agentic-sim-world-gen-ros": {
      "command": "bash",
      "args": ["-c", "source /opt/ros/jazzy/setup.bash && source <repo>/install/setup.bash && exec ros2 run agentic_sim_world_gen_ros agentic-sim-world-gen-ros-mcp"],
      "env": {
        "PYTHONPATH": "<venv>/lib/python3.12/site-packages",
        "AGENTIC_SIM_WORLD_GEN_OUT": "<scenes dir>"
      }
    }
  }
}
```

| Tool | What |
|---|---|
| `list_scenes`, `check_scene`, `nav_inputs` | find scenes, check their files and format versions, return the places, the robot and the map |
| `bringup_start`, `bringup_status`, `bringup_stop` | start the package's `bringup.launch.py` in the background, look at it, stop it. One at a time. `sim=true` needs `isaac_python`, `people=N` lets N people [walk about](use-ros2-experiments.md#nav2-among-walking-people), and `bringup_start` warns when `scene.usda` is older than the scene. Starting the running scene again returns `already_running` (with or without `isaac_python`). `bringup_stop`, and `bringup_start` after a launch that ended without `bringup_stop`, also stop what is left of that launch (Isaac Sim, Nav2, rviz2) |
| `check_topics` | whether `/clock`, `/tf`, `/scan` and `/odom` (and the camera's topics, if the robot has one) have a publisher and a message arrived, and what is wrong with their contents (see [When a topic looks wrong](#when-a-topic-looks-wrong)) |
| `nav2_eval` | send the scene's places to the running Nav2 as goals, one by one, and write `<scene>/nav2_eval/eval.json` |
| `sdg_bag` | turn synthetic data (`agentic-sim-world-gen sdg`) into a rosbag2; needs no simulator and no launch (see [Synthetic data as a rosbag2](#synthetic-data-as-a-rosbag2)) |

The usual order is `bringup_start` (`sim=true`, `nav2=true`), `check_topics` until it is ok, then `nav2_eval`.
`nav2_eval` waits for Nav2 to accept goals; when it returns `nav2: "not_ready"`, call it again. Per place it
reports a `status` (`reached`, `off_goal`, `stuck`, `timeout`, `nav_failed`, `plan_failed`) and, when the robot
did not get there, the objects near where it stopped. Move them (`move_object`), run `compose_scene` (edits
do not rewrite `scene.usda`, and the robot layer uses it), `nav_map` and `ros2_package` again, restart with `bringup_stop` and `bringup_start`, and run `nav2_eval` again.

Each place also has `freezes`: how often the robot stood still for 3 s (simulation time) before it arrived,
and `loc_error_mean_m` and `loc_error_max_m`: the mean and largest localization error during the drive [m]. While people walk
about, `people` holds their number and the smallest gap to the robot.

More arguments of `nav2_eval`:

- `reset_start=true` puts the robot back at its start (the pose in `robot.json`) before each goal. By default it drives on
  from where the last goal ended, so the result of one place depends on the one before; use `reset_start` to compare
  layouts. Only the start pose is possible. When the robot cannot be put back the result has `reset: "failed"`, when AMCL
  does not settle `localization: "not_converged"`, and the places left are in `not_run`.
- `record=true` records the run to `<scene>/nav2_eval/bag/` with rosbag2 (MCAP), replacing the last one: `/clock`, `/tf`,
  `/tf_static`, `/odom`, `/cmd_vel`, `/plan`, `/amcl_pose`, `/speed_limit`, `/map`, `/ground_truth/odom` (when it is published) and the scan, not the camera. Play it with
  `ros2 bag play <scene>/nav2_eval/bag`.
- `record_camera=true` records the camera's topics too (color, depth and their camera_info; the robot must be made with
  `add-robot --camera`). It records without `record` as well. 17.5 seconds at 640×480 and 5 Hz made 184 MiB, so use it for
  short runs.

`reset_start` works with Isaac Sim, where `ros_run.py` listens to `/reset_pose`, and not with `loopback:=true`. A package made
before this feature does not have it: run `ros2-pkg` again.

## Synthetic data as a rosbag2

`sdg_bag(scene)` turns the pictures, depth and labels that `agentic-sim-world-gen sdg` (`generate_data`) wrote into a bag
that ROS 2 perception nodes can read. Run `sdg` first; that step needs Isaac Sim, `sdg_bag` does not.

| Topic | Type | Content |
|---|---|---|
| `/camera/image_raw` | sensor_msgs/Image (rgb8) | color |
| `/camera/depth/image_raw` | sensor_msgs/Image (32FC1) | depth in meters from the image plane; inf where there is nothing |
| `/camera/camera_info`, `/camera/depth/camera_info` | sensor_msgs/CameraInfo | pinhole without distortion; color and depth are the same camera |
| `/camera/semantic/image_raw` | sensor_msgs/Image (mono16) | class id, 0 = no label; the ids are the same in all frames |
| `/camera/label_info` | vision_msgs/LabelInfo | class ids and names, one message at the start (transient_local) |
| `/camera/detections` | vision_msgs/Detection2DArray | 2D boxes; `class_id` is the class name, `id` the prim path of the object. Walls and the floor have boxes too |
| `/tf` | tf2_msgs/TFMessage | `map` → `camera_optical_frame`, the pose of the camera |

![One frame: the color picture with 2D boxes, the depth, the classes, and the points of all frames from above](../images/ros2_bag.png)

Drawn from the bag of a study: color with the boxes of `/camera/detections`, depth, class ids, and the depth of all 10 frames
placed on the map with `/tf` and seen from above.

- Play it with `ros2 bag play <scene>/sdg/bag --delay 3 --clock`. `--delay` gives the subscribers time to connect before the
  first frame.
- The frames are single pictures from different places, not a video. Each frame has one time stamp, `1/hz` seconds after the
  last (default 1 second).
- What was not rendered (left out of `annotators`) gets no topic and is listed in `off`. `missing` has the numbers of frames
  without a file. Frames whose camera looks straight down are left out and listed in `skipped`: which way is up in the picture is not defined.
- A new bag replaces the last one; when it fails, the last one stays. Running `sdg` again deletes the bag.
- Size: 10 frames of 1280×720 make 79 MiB.

## When a topic looks wrong

`check_topics` also looks at the messages. `problems` lists what is wrong, the cause first, each with a `code`, `what` and
`next` (what to do). What only follows from a cause, such as a silent `/scan` when the simulation has stopped, is not
listed. Without a problem it returns after about 1.5 seconds; otherwise it waits up to `timeout_s` (5 seconds) and returns
what did not go away, and up to 2 seconds more when `/clock` has only just gone silent.

| `code` | Meaning |
|---|---|
| `not_running` | the simulation is not running, or uses another `ROS_DOMAIN_ID` |
| `sim_stopped` | the sim time does not advance, or `/clock` went silent during the check: still starting, paused, or the physics stopped |
| `two_simulations` | `/clock` has two or more publishers: two simulations on the same `ROS_DOMAIN_ID` |
| `no_data` | `/clock` has a publisher but no message arrives: still starting, the physics stopped, or the DDS settings |
| `<name>_missing` | only this topic has no publisher, or stays silent while the sim time advances |
| `<name>_type` | the topic carries another message type: another node uses the same name |
| `tf_broken`, `tf_stale`, `tf_nan` | a tf link is missing, old (or ahead of `/clock`: a node without `use_sim_time`), or not a number. map → odom is only checked when AMCL, slam_toolbox or `map_to_odom` runs; otherwise `notes` says so |
| `scan_stale`, `scan_blocked`, `scan_empty` | `/scan` is old or ahead of `/clock`; more than half of it is at `range_min`; or all of it is inf although the map has something nearby |
| `scan_map_mismatch` | more than half of the hits of `/scan` (and more than 25% of all rays) are where `nav/map.yaml` has nothing: the walls are not where the map has them, or the robot is inside a wall |

- `robot` is the robot's true place on the map, from the start pose and `/odom` (or `/ground_truth/odom`, when it is published), not the estimate of AMCL or SLAM:
  the map's value there (`map`), the share of hits the map does not explain (`scan_off_map`) and the share of rays that hit
  something (`scan_hit`).
- Rays that pass through something on the map are not a problem (under a table, through an open door). Neither are extra
  hits, up to half of them (closed doors, people, mirrors). With `optics:=true`, buildings seen through the glass can still
  give `scan_map_mismatch`.
- So an offset up to about 0.5 m or 20° can go unnoticed, and in a nearly square room even a turn of 90°. Be suspicious when
  `scan_off_map` is above 0.2, unless `scan_hit` is small. The limits were chosen on the map of one small room.
- `notes` says what was not checked and why, for example when the building has no `nav/map.yaml` or fewer than 20 rays hit.

More on the server and its tests: [ros2/README.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/ros2/README.md).

## Make a world from a test

Send a scene spec (JSON) to the ROS 2 action `/generate_world`, and it makes the scene, the USD, the map, the robot and
the ROS 2 package, and returns where the package is and the named places. For test frameworks (scenario_execution, launch
tests) and your own nodes. Isaac Sim is not needed.

```bash
colcon build --base-paths ros2/agentic_sim_world_gen_interfaces ros2/agentic_sim_world_gen_ros && source install/setup.bash
ros2 run agentic_sim_world_gen_ros generate_world_server --ros-args \
  -p cli_command:="uv run --project <repo> agentic-sim-world-gen" -p output_root:=$HOME/worlds
```

From another terminal (`-f` also prints the current stage):

```bash
ros2 action send_goal -f /generate_world agentic_sim_world_gen_interfaces/action/GenerateWorld \
  "{spec: <repo>/ros2/examples/scenario_execution/two_rooms_door.json, name: act_room, start: start_door}"
colcon build --base-paths ~/worlds/act_room/ros2_pkg && source install/setup.bash
ros2 launch act_room bringup.launch.py loopback:=true
```

From Python:

```python
from rclpy.action import ActionClient
from agentic_sim_world_gen_interfaces.action import GenerateWorld

client = ActionClient(node, GenerateWorld, "generate_world")
client.wait_for_server()
goal = GenerateWorld.Goal(spec=json.dumps(spec), name="act_room", replace=True)
future = client.send_goal_async(goal, lambda m: print(m.feedback.stage))
```

| Part | Content |
|---|---|
| goal | `spec` (the JSON text, or the path of a file on the server's machine), `name` (folder under `output_root`; empty: the spec's `name`), `robot` (empty: `turtlebot3_burger`), `start` (a name in `places.json` where the robot starts), `camera`, `replace` |
| feedback | `stage` (`resolve`, `compose`, `nav-map`, `add-robot`, `ros2-pkg`), `number`, `total` |
| result | `success`, `failed_stage`, `message` (the end of the failed stage's output), `scene_dir`, `package_name`, `package_path`, `places` (name, kind, pose in `map`), `log_path` |

- It takes a spec, not a sentence. Building and launching the package is up to the caller.
- Parameter defaults: `cli_command` is `agentic-sim-world-gen`, and `output_root` is `AGENTIC_SIM_WORLD_GEN_OUT` (or
  `~/agentic_sim_world_gen_scenes`).
- The package name can differ from `name` (`Act-2` gives `act_2`): use `package_name` from the result.
- A scene of the same name makes the goal fail. `replace: true` makes it again, and the old scene comes back when that fails
  or is canceled (after a killed server: when the next goal of that name starts). A folder that is not a scene is never
  replaced.
- One world at a time: a goal sent meanwhile is rejected. While another server with the same `output_root` works, the goal
  is accepted and then fails with `failed_stage: input`.
- Canceling stops the running stage.
- Remembered preferences (`agentic-sim-world-gen prefs`) are not used, so that the same goal does not give different worlds
  to different people.

## Control it with the standard simulation_interfaces

A client that knows nothing but `simulation_interfaces`, the standard ROS 2 services for controlling a simulator, can open a
generated scene, add an object and start over. Off by default.

```bash
ros2 launch <package> bringup.launch.py simulation_interfaces:=true isaac_python:=<venv>/bin/python
# without the launch file: ros_run.py <scene>/ros/robot.usda --simulation-interfaces

sudo apt install ros-jazzy-simulation-interfaces    # for the client; rosdep installs it too
ros2 run agentic_sim_world_gen_ros sim_interfaces_check --world <scene name> \
    --uri /Isaac/Environments/Simple_Warehouse/Props/SM_CardBoxA_01.usd --at 4.0 1.4 0
```

![Images of the robot's camera: before an object is added (left) and with a cardboard box (right)](../images/ros2_spawn_box.png)

Images of the robot's camera: before an object is added (left), and after `spawn_entity` added a cardboard box (right).

`sim_interfaces_check` loads the world, plays it, adds the object, asks where it is, resets, and checks that the object is
gone, with `simulation_interfaces` only (exit code 0: all done, 1: not, 2: a service is missing).

`ros_run.py` enables the extension `isaacsim.ros2.sim_control` that comes with Isaac Sim 6.1.0 and replaces only what does not
fit these scenes.

| Service | Supported | What it does here |
|---|---|---|
| `get_simulator_features` | yes | the numbers of the supported features; objects are `usd` only |
| `get_available_worlds` | yes | the scenes with `ros/robot.usda` and `ros/robot.json` in the folder of the open scene. `additional_sources` are not searched. Scenes have no tags, so a filter by tags gives none |
| `get_current_world` | yes | the open scene |
| `load_world` | yes | opens a scene of `get_available_worlds`. It is stopped (0) then: start it with `set_simulation_state` 1. No `resource_string` |
| `unload_world` | no | without a scene `ros_run.py` has nothing to do |
| `reset_simulation` | partly | scope 0 (default) and 255 (all) open the scene again: the robot is at its start, added objects are gone, `/clock` starts at 0. Scope 4 removes the added objects only. 1 (time only) and 2 (state only) are not supported |
| `get_simulation_state` | yes | 5 while a scene loads |
| `set_simulation_state` | yes | 1 plays, 2 pauses, 0 stops (opens the scene again and waits), 3 ends `ros_run.py` |
| `step_simulation`, action `simulate_steps` | yes | while paused, one rendered frame (1/30 s by default) per step; refused while stopped (0) |
| `get_spawnables` | yes | the USD files in the scene's `assets/`. `/Isaac/....usd` of Isaac Sim works too but is not listed |
| `spawn_entity`, `spawn_entities` | yes | adds a USD that meets the rules below at a pose in `map` (= `world`). Names: letters, digits and `_` |
| `delete_entity` | partly | only what was added, not the scene's things or the robot |
| `get_entities`, `get_entity_info`, `get_entity_bounds` | yes | a name is the path of a USD prim: `/<name>` for an added object, `/World/Robot` for the robot, and `prim` of `others` in `robot.json` for more robots |
| `get_entity_state`, `get_entities_states` | yes | pose and speed; for `/World/Robot`, those of the robot's body |
| `set_entity_state` | partly | moves an object, but not the robot or `/World`, which contains it (`reset_simulation` or `/reset_pose` takes the robot back to its start). A drawer or a door (a part under `/World/…`) opens or shuts to the pose you give; a pose that its joint cannot reach is refused |
| `set_entity_info`, `get_named_poses`, `get_named_pose_bounds` | no | |

The services with "no" are there too and answer `RESULT_FEATURE_UNSUPPORTED`.

- **`/generate_world`**: [`/generate_world`](#make-a-world-from-a-test) **makes** a scene from a spec; `load_world` **opens** one
  that is there. A scene made under `output_root` shows up in `get_available_worlds` of a `ros_run.py` that has a scene of the
  same folder open.
- **Nav2 keeps its map**: `load_world` changes the simulator only. To use Nav2 in another scene, start that scene's launch file.
- **A reset or a load takes `/clock` back to 0**: what a running Nav2 does then has not been tried. To take only the robot back
  while Nav2 runs, use `/reset_pose`.
- **Names and paths**: `load_world` takes the name, the folder or the `robot.usda` path (also `file://`) of a scene in the list.
  Objects are Isaac Sim's assets (`/Isaac/...`) and USD files in the scene's `assets/`. Other URLs, absolute paths, `..` and
  links that lead out are refused.
- A USD that is not in metres with Z up, or that has an OmniGraph or a PhysicsScene of its own, is refused: it would disturb
  the scene.
- `/scan` sees an added object only if its USD has collision shapes.
- [Automatic doors](use-ros2-facility.md#automatic-doors) are shut after a reset, a stop or a load and work by themselves again,
  also if `/doors/<id>/open` held them.
- The next scene gets the same robot, door and people settings of `ros_run.py`. With `--people`, a scene without a navmesh is
  not opened. This has not been run in Isaac Sim with more than one robot.
