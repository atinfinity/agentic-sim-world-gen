# ros2/

ROS 2 side of agentic-sim-world-gen. `agentic_sim_world_gen_ros` (ament_python) reads what agentic-sim-world-gen writes (`scene.resolved.json` and the
`nav/` files from `nav_map`) and exposes it through a small MCP server (read tools, plus tools that start and stop a generated package). It does not import agentic_sim_world_gen
itself; it only reads the JSON files, so it can run on a machine without Isaac Sim.

Generated ROS 2 packages (`agentic-sim-world-gen ros2-pkg`) are described in `docs/en/use-ros2.md`; the tools below start them. Nav2 evaluation (`nav2_eval`) is described in `docs/en/use-ros2-tools.md`.

## Requirements

- ROS 2 Jazzy (Ubuntu 24.04)
- Python 3.12 and the `mcp` package (`mcp>=2.3,<3`)

## Setup

```bash
source /opt/ros/jazzy/setup.bash
python3 -m venv --system-site-packages ~/.venvs/agentic-sim-world-gen-ros
~/.venvs/agentic-sim-world-gen-ros/bin/pip install 'mcp>=2.3,<3'
export PYTHONPATH=~/.venvs/agentic-sim-world-gen-ros/lib/python3.12/site-packages:$PYTHONPATH
colcon build --base-paths ros2
source install/setup.bash
```

`--system-site-packages` keeps the ROS Python packages visible inside the venv. `colcon build` puts the
`agentic-sim-world-gen-ros-mcp` executable where `ros2 run` finds it (not on `PATH`).

Run the server from the colcon install (the venv's `mcp` is found through `PYTHONPATH`):

```bash
ros2 run agentic_sim_world_gen_ros agentic-sim-world-gen-ros-mcp
```

## Register with an MCP client

Add the server to your own client config (for example `.mcp.json` in the project that uses it):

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

Replace `<repo>`, `<venv>` and `<scenes dir>`. The `.mcp.json` at the repository root is left unchanged: it
starts `agentic-sim-world-gen-mcp`, which needs no ROS environment, and this server needs ROS sourced first.

`AGENTIC_SIM_WORLD_GEN_OUT` is the folder that holds the scene folders (default `~/agentic_sim_world_gen_scenes`, same as agentic-sim-world-gen).

## Tools

The first three only read files. The next four start, watch and stop a generated package; `nav2_eval` drives Nav2 to the places; `sdg_bag` turns synthetic data into a rosbag2.

| Tool | What it returns |
|---|---|
| `list_scenes(root=None)` | Scene folders under the root that contain `scene.resolved.json`: name, path, format_version, nav (bool), supported (bool) |
| `check_scene(scene)` | `files` (file, format_version, ok, problem), `ready`, `hint`, `robot`. Looks at the format_version of each JSON, missing files and the pgm that `map.yaml` points to. `robot` describes `ros/robot.json` from `agentic-sim-world-gen add-robot` (`present`, `ok`, `format_version`, `problem`, `hint`, `model`, `pose`, `topics`); a missing file says to run `add-robot` first, a newer format_version is an error. It does not change `ready` |
| `nav_inputs(scene)` | `frame`, `places`, `robot` and the absolute path of `map.yaml`. Fails with the fix when `check_scene` is not ready |
| `bringup_start(scene, sim=True, nav2=True, rviz=False, seconds=0, isaac_python=None, people=0, people_seed=0)` | Starts `ros2 launch <name> bringup.launch.py` for `<scene>/ros2_pkg/<name>` in the background. It does not build: colcon build the package and source `install/setup.bash` before starting this server (otherwise an error says so). With `sim=True` it starts Isaac Sim itself and needs `isaac_python` (the pip Isaac Sim's `<venv>/bin/python`; `ros:jazzy` has no `python`); a `warnings` entry says when `scene.usda` was composed from an earlier version of the scene (an edit after the last `compose_scene`, by the scene hash compose records in `preview.json`); it does not see agentic-sim-world-gen's `sim_start`, so do not run both. `people=N` lets N people walk about (the scene's spec needs `actors: true`) and publishes `/people/poses`. Returns at once; poll `bringup_status`. One at a time: the same scene again returns `already_running` (with or without `isaac_python`), another scene is an error. When the last launch ended without `bringup_stop`, the children left in its group are stopped first (`stopped_leftovers`) |
| `bringup_status()` | `state` (`running`, `exited`, `none`), pid, scene, log path and the last 20 log lines |
| `bringup_stop()` | SIGINT, SIGTERM after 20 s, SIGKILL after 5 s more, to the whole process group. Not an error when nothing runs. When the launch already ended, what is left of its group (Isaac's python, Nav2, rviz2) gets SIGTERM, then SIGKILL after 5 s (`stopped_leftovers`). The same is done for children that outlive a running launch, such as an Isaac Sim that is still starting |
| `check_topics(scene, timeout_s=5.0)` | Subscribes to the topics in `ros/robot.json` (clock, tf, scan, odom; with `agentic-sim-world-gen add-robot --camera` also the camera's `camera_image`, `camera_depth`, `camera_camera_info` and `camera_depth_camera_info`) and reports per topic the publisher count and whether a message arrived. A topic with no publisher is `received: false`, not an error. `problems` (`code`, `what`, `next`; the cause first) says what is wrong: the simulation is not running or its time stands still, a topic is silent or carries another message type, a tf link is missing or stale, `/scan` is empty, blocked or does not fit `nav/map.yaml` at the robot's true place (`robot`). `notes` say what was not checked. `ok` needs all topics received and no problem. Uses this server's `ROS_DOMAIN_ID` |
| `nav2_eval(scene, places=None, plan_only=False, reset_start=False, max_goals=5, budget_s=240, record=False, record_camera=False)` | Sends the scene's places (default: all but the start place) to the running Nav2 as goals, one by one, and writes `<scene>/nav2_eval/eval.json`. Waits up to 60 s for Nav2 to accept a plan (`nav2: not_ready` means rerun with the same arguments). Per goal: `status` (`reached`, `off_goal`, `stuck`, `timeout`, `nav_failed`, `plan_failed`, `planned`), distance to goal, AMCL error, nearby objects on failure (`suspect: localization` instead when AMCL was off by more than 0.5 m at the end). `reset_start` puts the robot back at its start before each goal (Isaac Sim only); `record` writes a rosbag2 (MCAP) of the run to `<scene>/nav2_eval/bag`; `record_camera` adds the camera topics of a robot made with `add-robot --camera` (large). `freezes` counts 3 s stops on the way; with people, `people` holds their number and the smallest gap. Time limits are sim time; `budget_s` is wall time. Needs `bringup_start` first |
| `sdg_bag(scene, hz=1.0)` | Turns the synthetic data of a scene (`agentic-sim-world-gen sdg`, `<scene>/sdg/`) into a rosbag2 (MCAP) at `<scene>/sdg/bag`: color, depth [m], class ids, class names, 2D boxes, camera_info and the camera pose in the map (`/tf`). No simulator needed. One stamp per frame, `1/hz` s apart. Returns messages per topic, `classes`, `off` (topics without data), `missing` (frames without a file) and `skipped` (camera straight down). Play with `ros2 bag play <scene>/sdg/bag --delay 3 --clock` |

`scene` is a folder name under the root or an absolute path.

## `nav2_robots_eval`

Several robots of the same model in one scene drive at the same time, each with its own Nav2 and to its own goal:

```bash
agentic-sim-world-gen add-robot <scene> --pose=1.15,1.25,0 --also=5.95,1.25,180
agentic-sim-world-gen ros2-pkg <scene>   # then colcon build
ros2 run agentic_sim_world_gen_ros nav2_robots_eval <scene> --isaac-python <venv>/bin/python --goals dock:t1,dock:t2 --goals robot2,robot1
```

The first robot keeps its names; the second one's topics, tf and Nav2 are under `/robot2` (`/robot2/scan`, `/robot2/tf`,
`/robot2/navigate_to_pose`), with the same frame names. Each `--goals` is one case with a goal per robot: a place's id, or a
robot's name for its start pose, so `robot2,robot1` makes the two change places. It prints a row per robot (status, time,
smallest gap to another robot, freezes) and writes `<scene>/nav2_eval/robots.json`. The robots see each other only in
`/scan`. Not included: dispatching (Open-RMF) and its fleet, door and lift adapters, and robots of different models.
`nav2_eval`, `check_topics` and rviz2 look at the first robot only.

## `nav2_floors_eval`

Drives between the floors of a building (`agentic-sim-world-gen building`), one trip after the other, and says how many arrived, how long
each stage took and in which stage a trip failed:

```bash
ros2 run agentic_sim_world_gen_ros nav2_floors_eval <building> --isaac-python <venv>/bin/python --repeat 2
ros2 run agentic_sim_world_gen_ros nav2_floors_eval <building> --isaac-python <venv>/bin/python --goals F3:dock_cabinet,F1:dock_shelf
```

A trip is the package's own `go_to_floor.py`, and starts where the one before ended. Without `--goals` the trips go once from
every floor to every other one. Stages: `to_elevator`, `call`, `get_in`, `ride`, `map`, `get_out`, `to_goal`. After a failed
trip the robot goes back to its start pose and the sweep goes on. A trip that fails before its first stage says `start`. When the
simulator or Nav2 ends, that is an error, not a failed trip. The exit code is 0 when all trips were driven, also with failed ones
among them. Writes `<building>/nav2_eval/floors.json`. One robot only.

## `carry_eval`

A robot with an arm (`agentic-sim-world-gen add-robot --model ridgeback_franka`) carries a box from one piece of furniture to another, again
and again, and it says how often that worked and in which stage it failed:

```bash
sudo apt install ros-jazzy-moveit ros-jazzy-moveit-resources-panda-moveit-config   # not a dependency of this package
agentic-sim-world-gen moveit-scene <scene>
ros2 run agentic_sim_world_gen_ros carry_eval <scene> --isaac-python <venv>/bin/python --from shelf --to desk --runs 10
```

Before `compose`, give the two pieces of furniture the shape that is seen as their collider (MCP
`set_collider(scene, "shelf", "mesh")`, and `"desk"`): with the plain box collider nothing can stand inside a shelf.

Nav2 drives the base, MoveIt 2 plans the arm around the furniture, and the plans are played on `/joint_command`. The stages are
`drive there`, `take`, `drive on` and `put`. The box starts at a slightly different place and angle each time (`--spread`,
`--turn`, `--seed`). It counts as carried when it stands within 5 cm of its place on the second piece, tilted by no more than 10 degrees. Where the box and the robot
are comes from the simulator, not from a camera. Writes `<scene>/nav2_eval/carry.json`.

## `open_eval`

A robot with an arm (`agentic-sim-world-gen add-robot --model ridgeback_franka`) drives to a piece of furniture and opens a drawer or a door of
it, again and again. It reports how often that worked, how far the part opened and in which stage a run failed:

```bash
agentic-sim-world-gen moveit-scene <scene>
ros2 run agentic_sim_world_gen_ros open_eval <scene> --isaac-python <venv>/bin/python --object chest --runs 10
```

It needs MoveIt 2 as `carry_eval` does, and furniture whose parts move, e.g. from ArtVIP. `--part` names one drawer or door
(the names are under `moving` in `<scene>/moveit/*.json`; default: a drawer the arm can open), `--by` how far to open it (0.25 m, 60
degrees). The stages are `drive`, `take`, `pull` and `let go`. A part counts as opened when it stands at least 80% of the way open
after the arm has gone back. Each run starts with the part shut, and the base stops a little off its place (`--spread`, `--turn`,
`--seed`). Where the handle, the part and the robot are comes from the scene and the simulator, not from a camera. The physics runs
on the CPU (`cpu:=true`): on the GPU of Isaac Sim 6.1 the same door opened in 1 of 8 runs, on the CPU in 8 of 8. Writes
`<scene>/nav2_eval/open.json`.

## `fetch_eval`

A robot with an arm (`agentic-sim-world-gen add-robot --model ridgeback_franka`) opens the door of a refrigerator, takes a box out of it and puts
the box on a table, again and again. It reports how often that worked and in which stage a run failed:

```bash
agentic-sim-world-gen moveit-scene <scene>
ros2 run agentic_sim_world_gen_ros fetch_eval <scene> --isaac-python <venv>/bin/python --from fridge --to table --runs 10
```

It is `open_eval` and `carry_eval` in one, and needs what both need: MoveIt 2, furniture with a door (and a handle on it) in front of
a surface, e.g. a refrigerator from ArtVIP, and `set_collider(scene, <id>, "mesh")` for the furniture the box goes to when it is not a
plain table. `--door` names the door (default: one the arm can use), `--by` how far it opens (85 degrees; at 60 it was still in the
way of the arm). The stages are `open`, `take`, `drive` and `put`. While the arm is inside, the door is in MoveIt's planning scene as
far open as it stands. Nav2 does not know that the door is open, and a LiDAR near the floor does not see a door above it: the base
goes to and from the place where it takes the box on a straight line that is checked against the door first. From there to the table
Nav2 drives as always, so do not put the table right beside the open door. A run counts when the
box ends within 5 cm of its place on the table, tilted by no more than 10 degrees. Each run starts with the door shut and the box a
little off its place (`--spread`, `--turn`, `--seed`). Where the box, the door and the robot are comes from the simulator, not from
a camera. The physics runs on the CPU, as for `open_eval`. Writes `<scene>/nav2_eval/fetch.json`.

## `tidy_eval`

A robot with an arm (`agentic-sim-world-gen add-robot --model ridgeback_franka`) clears a table: it takes several different things and puts each
on its own piece of furniture, again and again. It reports, **for each thing**, how often it ended in the right place:

```bash
agentic-sim-world-gen moveit-scene <scene>
ros2 run agentic_sim_world_gen_ros tidy_eval <scene> --isaac-python <venv>/bin/python --from table \
  --thing sugar_box=shelf --thing soup_can=shelf --thing mustard_bottle=desk --rounds 5
```

It needs what `carry_eval` needs, but a robot or a package from an older version may have to be made again (it says so, with
the command). The things are scans of the YCB set in the assets of Isaac Sim: `sugar_box`, `soup_can`,
`mustard_bottle`, `pudding_box`, `gelatin_box` and `potted_meat_can`. The hand comes from the front and closes on the thin side, so it
cannot take the `cracker_box`, `tuna_can`, `mug` and `bowl`; it says why when one of them is asked for. The things stand in a row, their
places 25 cm apart, each round in another order and a little off (`--spread`, `--turn`, `--seed`). They are taken in the order of the
command line, so one that is knocked over on the table before its turn counts as failed itself (in `take`). A thing counts as placed when it stands
within 5 cm of its place, tilted by no more than 10 degrees, and still does when the others have been put down (if not, it failed in `later`).
Each has a flat foot under the scan, whose own underside is uneven: the mustard bottle fell over on it. To put a thing down the robot
goes 12 cm nearer than to take one, or the arm does not get a low thing down to a low shelf (tried: 0.64 m high).
The physics is computed on the CPU (`cpu:=true`): on the GPU of Isaac Sim 6.1 a desk that can move rocked by a few mm with the things on
it, no robot near, and the mustard bottle fell over within 2 s; on the CPU nothing moved in 40 s.
Where the things and the robot are comes from the simulator, not from a camera. Nothing is picked up from the floor. Writes
`<scene>/nav2_eval/tidy.json`.

## `cart_eval`

An AGV (`agentic-sim-world-gen add-robot --model iw_hub`) drives under a cart, lifts it, carries it to another place and puts it down, again and
again. It reports how often that worked, how far the cart stood from its place and in which stage a run failed:

```bash
ros2 run agentic_sim_world_gen_ros cart_eval <scene> --isaac-python <venv>/bin/python --from 14,2.9,0 --to 12,8.8,180 --runs 10
```

A place is where the robot stands with the cart on it: a name of `nav/places.json` or `x,y,yaw_deg`, with about 3 m free behind it
(checked on the map before anything starts). Nav2 drives to 2 m behind the place, with the outline of the cart on both costmaps
while it carries; the last metres are a straight line that `cart_eval` steers itself. The stages are `drive there`, `pick up`,
`drive on` and `put down`. The cart is put into the simulation by the tool, a little off each time (`--spread`, `--turn`,
`--seed`), and weighs `--kg`. It counts as carried when it stands within 10 cm and 5 degrees of its place, tilted by no more than 2 degrees. Where the cart is, and
the robot on the straight lines, comes from the simulator, not from a sensor. Writes `<scene>/nav2_eval/cart.json`.

## `bag_world`

Makes a room from a rosbag2, drives the same route in it and compares the two:

```bash
ros2 run agentic_sim_world_gen_ros bag_world read <bag> -o <dir>        # the room from the bag alone
# look at <dir>/pictures, set the query of each object in <dir>/spec.json, then resolve, compose, add-robot --camera
# --pose=<the pose read prints>, nav-map, ros2-pkg, colcon build
ros2 run agentic_sim_world_gen_ros bag_world record <rebuilt scene> --isaac-python <venv>/bin/python --route <dir> -o <bag2>
ros2 run agentic_sim_world_gen_ros bag_world compare <dir> <bag2> --rebuilt <rebuilt scene> [--original <scene>]
```

`read` needs `/tf` up to a map frame (without one, `odom`), a `LaserScan`, and for heights and pictures an RGB-D camera whose
depth is registered to the color picture. It finds topics by type and uses no ground truth. Each scan is first laid onto the
ones before it: between two corrections of the map the odometry drifts, and the walls would smear. Scans that do not fit are left out; when more than
one in five do not, `read` warns and uses the poses of tf as they are. It writes `spec.json` (walls, and the
place, size and facing of the furniture), `room.json`, `room.png` and `pictures/`. What each thing is must be read from the
pictures: every `query` starts as `cabinet`. `"guess": true` in `room.json` marks furniture away from the walls, whose front the bag
does not tell. `compare` writes `compare.json` and `compare.png`: how far apart the routes are, which share of the scans agrees
within 10 cm and, with `--original`, how far the walls and the furniture are off.

`record` drives `--goals "x,y,yaw_deg ..."` or the stops of an earlier route with `slam:=true`, so that the bag holds the map
slam_toolbox made and not the one of the scene. `--scan-drop` and `--odom-drift` make the sensors worse, and `--seed` picks
which rays are lost and which way the odometry drifts.

Limits: one rectangular room seen from inside, no doors and windows (they are not looked for), upright boxes on the floor.
Furniture closer than about 10-15 cm to its neighbor becomes one box, and things under 15 cm are left out. Bags of real rooms can show
people and private things: keep them out of the repository.

## `nav2_people_eval`

Runs `nav2_eval` on one scene with different numbers of people walking about and prints one table:

```bash
ros2 run agentic_sim_world_gen_ros nav2_people_eval <scene> --isaac-python <venv>/bin/python --people 0,2,6 --seed 1 --repeat 2
```

It starts and stops Isaac Sim and Nav2 once per number and writes `<scene>/nav2_eval/people.json`. People and the robot
pass through each other: a goal can be reached although the smallest gap is 0 or less.

## `nav2_sensor_eval`

Runs `nav2_eval` on one scene while the sensors get worse step by step and prints the success rate of each level:

```bash
ros2 run agentic_sim_world_gen_ros nav2_sensor_eval <scene> --isaac-python <venv>/bin/python --scan-drop 0.5,0.9 --odom-drift 0.1,0.2,0.3 --seed 1
```

`--scan-drop` is the share of the `/scan` rays that are lost, `--odom-drift` the share by which `/odom` and `/tf` are wrong
over the way driven and turned. One bringup per level, good sensors first; writes `<scene>/nav2_eval/sensors.json`. The
levels are not those of a real sensor. While the sensors are worse, the simulation publishes the exact pose on
`/ground_truth/odom`, and `nav2_eval` and `check_topics` take the robot's true place from there.

## `nav2_moved_eval`

Runs `nav2_eval` with the old map after furniture has moved, and prints one table of localization error and success
rate against the amount of change. `agentic-sim-world-gen moved-copies` makes the copies in `<scene>/moved/`; the scene's own
package is started on each, so nothing is built again:

```bash
agentic-sim-world-gen moved-copies <scene> --pieces 0,2,4,8 --distance 0.5,1.5 --seed 0
ros2 run agentic_sim_world_gen_ros nav2_moved_eval <scene> --isaac-python <venv>/bin/python --repeat 2
```

The localization error is the distance between Nav2's pose (`map->odom` and `/odom`) and the true one, over the drives.
A place with moved furniture on it, or cut off by it, is left out and counted as `blocked places`, not as a failure.
Results are in `<scene>/nav2_eval/moved.json`, written anew by each run. The simulator's `/odom` has no drift, so a real robot can be further off.

## `nav2_language_eval`

Gives an agent instructions such as "Go to the kitchen." or "Find the trash can.", one by one, and records where the robot
ends up. `agentic-sim-world-gen language-tasks` makes the tasks and their answers from the scene, `agentic-sim-world-gen language-score` scores:

```bash
agentic-sim-world-gen language-tasks <scene> --seed 0 --count 5
ros2 run agentic_sim_world_gen_ros nav2_language_eval <scene> --isaac-python <venv>/bin/python --agent "python3 my_agent.py"
agentic-sim-world-gen language-score <scene>
```

The agent is any command. It is started once per task, with the robot on its start pose and Nav2 running, as
`<command> --places <scene>/nav/places.json --instruction "<text>"`. It may drive and use topics (the camera's too) as it
likes. Exit status 0 means "done", anything else "I give up"; past `--time-limit` (300 s of simulated time) it gets SIGTERM,
and SIGKILL 3 s later. The agent's process group ends with it; a child in a session of its own, or a container it started
with `docker run`, is the agent's to stop. Then every Nav2 goal that moves the robot is cancelled and the robot is halted.
Without `--agent` a baseline runs: it goes to the place with the longest name found in the instruction and uses no camera.

A task counts when the agent said "done" and the robot truly stands right: in the zone (`place`), 0.5 m or less from its edge
to the object (`object`, `which`), or 2 m or less from the object with it in the camera's view (`find`). Any object of the
kind counts, unless the instruction singles one out (`which`). The answers are in `<scene>/language_tasks/answers.json`:
this command does not read them, but an agent could. The rules in full: `docs/en/use-ros2-experiments.md`.

## `nav2_fail_search`

Varies a scene until Nav2 fails in it, makes that scene as small as it can while Nav2 still fails, and runs it again as
a test:

```bash
ros2 run agentic_sim_world_gen_ros nav2_fail_search search <spec.json> -o <folder> --cli-command <venv>/bin/agentic-sim-world-gen
ros2 run agentic_sim_world_gen_ros nav2_fail_search test <folder>/<name>_fail.json -o <folder> \
  --cli-command <venv>/bin/agentic-sim-world-gen [--isaac-python <venv>/bin/python]
```

`search` drives in `loopback:=true` (no simulator, no GPU) and writes `<name>_fail.json`: a spec with the parameter
values in `nav2_fail`. Both need colcon and `nav2_loopback_sim`. Exit codes:

| | 0 | 1 | 2 |
|---|---|---|---|
| `search` | found a failing scene and wrote it | no place was missed repeatedly | could not run |
| `test` | Nav2 arrives | it still fails | could not run |

The scenes that it makes under `-o` are replaced by the next run; a scene of the same name that it did not make is left
alone (exit code 2). `ros2/examples/nav2_fail/` has a scene that it found.

## Action `/generate_world`

`generate_world_server` makes a world on request, for test frameworks and other ROS 2 nodes. The action
`agentic_sim_world_gen_interfaces/action/GenerateWorld` is in its own package, so a client does not need `agentic_sim_world_gen_ros`.

```bash
ros2 run agentic_sim_world_gen_ros generate_world_server --ros-args \
  -p cli_command:="uv run --project <repo> agentic-sim-world-gen" -p output_root:=$HOME/worlds
ros2 action send_goal -f /generate_world agentic_sim_world_gen_interfaces/action/GenerateWorld "{spec: <spec.json>, name: my_room}"
```

The server runs the agentic-sim-world-gen CLI in child processes (`resolve`, `compose`, `nav-map`, `add-robot`, `ros2-pkg`), so
agentic-sim-world-gen must be installed on that machine; Isaac Sim is not needed. Defaults: `agentic-sim-world-gen` and `AGENTIC_SIM_WORLD_GEN_OUT`
(`~/agentic_sim_world_gen_scenes`). How to use it: `docs/en/use-ros2-tools.md`.

## `simulation_interfaces`

A client that knows nothing but the standard [`simulation_interfaces`](https://github.com/ros-simulation/simulation_interfaces)
can open a generated scene, add an object and reset the simulation. Off by default:

```bash
ros2 launch <package> bringup.launch.py simulation_interfaces:=true isaac_python:=<venv>/bin/python
ros2 run agentic_sim_world_gen_ros sim_interfaces_check --world <scene> \
  --uri /Isaac/Environments/Simple_Warehouse/Props/SM_CardBoxA_01.usd --at 4.0 1.4 0
```

`sim_interfaces_check` does the three steps with these services only (exit code 0: all done, 1: not, 2: no such service).
`ros_run.py` enables Isaac Sim's own extension (`isaacsim.ros2.sim_control` 1.6.8 in Isaac Sim 6.1.0) and replaces what does
not fit an agentic-sim-world-gen scene. Isaac Sim and `ros-jazzy-simulation-interfaces` both have version 1.5.1 of the interfaces.

| Service | Supported | Here |
|---|---|---|
| `get_simulator_features` | yes | |
| `get_available_worlds`, `get_current_world` | yes (ours) | the scenes with `ros/robot.usda` in the folder of the open one |
| `load_world` | yes (ours) | opens one of them; it is stopped then, start it with `set_simulation_state` 1 |
| `reset_simulation` | partly (ours) | scope 0 and 255 open the scene again (robot at its start, added objects gone, `/clock` from 0); 4 removes the added objects; 1 and 2 are not supported |
| `get_simulation_state`, `set_simulation_state` | yes (stop and quit: ours) | 0 stop, 1 play, 2 pause, 3 ends `ros_run.py` |
| `step_simulation`, action `simulate_steps` | yes | while paused; one step is one rendered frame (1/30 s) |
| `get_spawnables` | yes (ours) | the USD files in the scene's `assets/`; any `/Isaac/....usd` works too |
| `spawn_entity`, `spawn_entities` | yes (checks added) | `/Isaac/....usd` or `assets/....usd`, in metres with Z up; frame `map` or `world` |
| `delete_entity` | partly (ours) | only what was added |
| `get_entities`, `get_entity_info`, `get_entity_bounds` | yes (the list: ours) | an entity is a prim path; the robot is `/World/Robot` |
| `get_entity_state`, `get_entities_states` | yes (partly ours) | the pose and speed; for `/World/Robot`, of its body |
| `set_entity_state` | partly (ours) | not the robot or `/World` above it: use `reset_simulation` or `/reset_pose` |
| `unload_world`, `set_entity_info`, `get_named_poses`, `get_named_pose_bounds` | no | they answer `RESULT_FEATURE_UNSUPPORTED` |

Each entry was checked by calling it in Isaac Sim, with one robot. After a reset, a stop or a load the automatic doors are shut and
open by themselves again, also if `/doors/<id>/open` held them. `/generate_world` (above) makes a scene; `load_world` opens one that is
there, and does not change the map of a running Nav2. The rules for names and paths: `docs/en/use-ros2-tools.md`.

## Supported format_version

| File | Supported |
|---|---|
| `scene.resolved.json` | 1 (a missing value counts as 1) |
| `nav/*.json` | 1 (a missing value is an error: rerun `nav_map`) |

A newer version is an error ("upgrade agentic_sim_world_gen_ros"). When agentic-sim-world-gen raises its constants, the check in
`tests/test_ros2_fixture.py` fails so this package gets updated with it.

## Fixture

`ros2/agentic_sim_world_gen_ros/test/fixtures/scene_v1/` is a small scene (`scene.resolved.json` and
`nav/{nav.json,places.json,robot.json,map.yaml,map.pgm}`). To rebuild it, make a scene with the offline
test helpers (a fake search provider, no Isaac Sim): `service.create_scene` for a 3 m x 3 m room with a door
and one shelf, then `service.nav_map(dir, robot_radius=0.25)`. Copy only the files above. `map.png` is left out
(about 32 KB), although `nav.json` points to it.

## Generated package fixture

`ros2/test_fixtures/world_fixture/` is a package written by `agentic-sim-world-gen ros2-pkg` (`package.xml`, `CMakeLists.txt`,
`launch/`, `maps/`, `params/`, `rviz/world.rviz`, `isaac/ros_run.py`,
`agentic_sim_world_gen.json`). `tests/test_ros2_pkg_fixture.py` checks that it matches what the generator writes now. To
regenerate it after changing the generator or its data:

```bash
uv run python tests/test_ros2_pkg_fixture.py
```

`ros2/ci.sh` builds it with `colcon build` and launches it with a stub `isaac_python` to check the arguments,
the environment and the map to odom transform.

The sample worlds of [examples/scenario_execution](examples/scenario_execution/README.md) (drive to named places of
several worlds with scenario_execution and `loopback:=true`) hold such packages too; regenerate them with
`uv run python tests/test_ros2_scenario_example.py`.

## CI

```bash
docker run --rm -v "$PWD":/src:ro ros:jazzy bash /src/ros2/ci.sh
```

`ros2/ci.sh` installs dependencies with rosdep, creates the venv, runs `colcon build` and `colcon test`, and
starts `agentic-sim-world-gen-ros-mcp` once to list its tools. It sets `AGENTIC_SIM_WORLD_GEN_ROS_REQUIRE_MCP=1`, so a missing `mcp`
package fails the tests instead of skipping them. The GitHub Actions CI does not run it: run it locally when you
change `ros2/`.
