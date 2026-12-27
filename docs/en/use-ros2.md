# Use with ROS 2

Preview (experimental)

Put a robot (TurtleBot3 Burger, Nova Carter or your own URDF) into a finished scene, write a ROS 2 Jazzy package for it (launch, map, Nav2
parameters, rviz config) and drive it in Isaac Sim with Nav2. A second MCP server on the ROS 2 side starts the
package, checks its topics and sends the scene's places to Nav2 as goals. Nav2 also runs [without a simulator](#nav2-without-a-simulator).

What you need:

- A scene made with agentic-sim-world-gen and composed (`scene.usda`)
- Isaac Sim 6.1 installed with pip (it bundles the ROS 2 Jazzy bridge libraries). Not needed for `loopback:=true`
- ROS 2 Jazzy (Ubuntu 24.04) with `nav2_bringup` and `rviz2`, on the same machine or in a container

## 1. Robot and package

These steps only write files; Isaac Sim and ROS 2 are not needed (except to convert a URDF, see below).

```bash
uv run agentic-sim-world-gen nav-map <scene>            # nav/map.pgm, map.yaml, places.json, robot.json
uv run agentic-sim-world-gen add-robot <scene>          # ros/robot.usda, ros/robot.json
uv run agentic-sim-world-gen ros2-pkg <scene>           # ros2_pkg/<name>/
```

- `nav-map` uses the purpose's `robot_radius` when the scene has one, else 0.3 m (`--radius` to set it).
- `add-robot` writes the robot as a separate layer over `scene.usda` (the scene itself is not changed). It starts
  at the first start place in `nav/places.json`; `--place NAME` or `--pose=x,y,yaw_deg` picks another. Running
  it again overwrites the layer.
- The start is checked first: a pose where the robot would overlap a wall, an object, a curb or a closed automatic
  door, or outside the room, is refused with the ids of what is in the way and nothing is written. Objects count as
  boxes, so the space under a table is refused too. The answer also names up to 5 places of `nav/places.json` where the
  robot fits: pass one of them to `--place`. The first start place is just inside the entrance, closer to the door the
  smaller `nav-map`'s radius is, so a large robot is often refused there (of the 22 bundled examples, Nova Carter in
  more than half with the map of `nav-map --radius 0.3` and in 3 with that of `--radius 0.66`). `--force` puts the
  robot there anyway, with a warning (physics may push it out).
  The robot stands on the floor of that place (a raised floor, a sidewalk, a doorway's sill or a rug with
  `collider` = `box` included).
- `--camera` adds an RGB-D camera (topics [below](#topics)).
- `--model nova_carter` puts Isaac Sim's Nova Carter there instead of the TurtleBot3 Burger. Its radius
  is 0.66 m (from `base_link` to the rear corners), but the check of the start and Nav2 use the body's rectangle
  (`footprint`: 0.14 m ahead, 0.607 m behind, 0.25 m to each side) instead of that circle. `add-robot` warns when
  `nav-map`'s radius is below half the width (0.25 m). With `--radius 0.66` the map calls places behind a 0.9 m opening
  unreachable although the robot fits through. Nav2 was checked with it only back and forth between two rooms with a
  0.9 m opening, not in a furnished room.
- `ros2-pkg` writes `<scene>/ros2_pkg/<name>/` (replaced whole on every run). `--name` defaults to the scene
  folder's name, made a valid ROS 2 package name. `--maintainer "Name <email>"` sets `package.xml`'s maintainer
  (the default is a placeholder). It warns when `nav/` or `scene.usda` was made from an earlier version of the
  scene (for example `scene.usda` after an edit that was not composed again: run `compose`, then `nav-map` and
  `ros2-pkg`).

The package:

| File | What |
|---|---|
| `package.xml`, `CMakeLists.txt` | ament_cmake, data only |
| `launch/bringup.launch.py` | Isaac Sim, Nav2 and rviz2 (arguments below) |
| `launch/loopback_pose.py` | a small node that gives the start pose with `loopback:=true` (the launch starts it) |
| `maps/map.pgm`, `maps/map.yaml` | the map from `nav/` |
| `params/nav2_params.yaml` | Nav2 parameters of nav2_bringup (Jazzy) with the robot's radius (or its `footprint`), frames, scan topic and start pose. `default_server_timeout` is 200 ms instead of 20, so that a goal does not fail when a busy CPU answers late |
| `params/fastdds.xml` | Fast DDS profile, used only with `loopback:=true` |
| `rviz/world.rviz` | map, TF, LaserScan, odometry, the Nav2 plan and the current goal |
| `isaac/ros_run.py` | the Isaac Sim side (a copy of `scripts/isaac/ros_run.py`) |
| `agentic_sim_world_gen.json` | where the package was made from |

The same steps are MCP tools of `agentic-sim-world-gen-mcp`: `nav_map`, `add_robot`, `ros2_package`.

### Your own robot from a URDF

`--urdf` puts a differential-drive robot of your own there; `--model` is then ignored and the model is the URDF's
robot name. **Nav2 is not checked for it.**

```bash
uv run agentic-sim-world-gen add-robot <scene> --urdf my_robot.urdf --robot-spec my_robot.json --pose=1,2,0
```

Isaac Sim 6.1 converts the URDF, so the first run needs its Python (`ISAACSIM_PYTHON` or `ISAACSIM_PATH`). The
result is kept in `$AGENTIC_SIM_WORLD_GEN_CACHE/urdf/` (default `~/.cache/agentic-sim-world-gen/urdf/`) and used
again while the URDF, its meshes and the wheel joints stay the same. It is copied to `<scene>/ros/urdf/<robot>/`, and `robot.usda`
refers to it by a relative path.

`--robot-spec` is a JSON file with what the URDF cannot give (over MCP, `robot_spec` also takes the object itself):

```json
{
  "radius": 0.2,
  "height": 0.3,
  "lidar": {"rays": 360, "range_min": 0.1, "range_max": 10.0, "hz": 5},
  "camera_mount": {"parent": "base_link", "xyz": [0.1, 0.0, 0.2]},
  "frictionless": ["caster"],
  "drive": {"left_joint": "left_wheel_joint", "right_joint": "right_wheel_joint"}
}
```

| Key | When it is needed |
|---|---|
| `radius`, `height` | always [m] |
| `footprint` | optional, for a robot that a circle makes too large, such as a long one: the corners `[[x, y], ...]` of a polygon seen from `base_link` (3 or more, [m], x forward). It must contain the origin of `base_link` and fit in the circle of `radius` |
| `lidar` | always: `rays` (a whole number), `range_min`, `range_max`, `hz`; optional `intensity` (default 200) and `z` (the LiDAR's height above the floor [m]; without it, read from the converted USD) |
| `max_speed` | optional: the robot's top speed forward and backward [m/s]. The limits in the Nav2 parameters are lowered to it (never raised above the usual 0.5 m/s forward and 0.35 m/s backward) |
| `drive` | `left_joint` and `right_joint` when the URDF does not have exactly two `continuous` joints on one parent link; `wheel_separation` and `wheel_radius` when they cannot be read (the radius comes from a cylinder collision) |
| `frames` | `base_link` and `base_scan` (link names) when the URDF has no `base_link` or no scan link with a usual name (`base_scan`, `lidar`, `laser` ...) |
| `camera_mount` | with `--camera`: the `parent` link and `xyz` on it |
| `frame_prims` | optional: `{"<frame>": "<prim>"}` when a frame's prim in the converted USD has another name than its link (the prim's name, or its path from the robot's root) |
| `topics` | optional: names for `scan`, `odom`, `cmd_vel` and the other topics |
| `odom_hz` | optional: rate of `/odom` and `/tf` (default 30) |
| `frictionless` | links that slide, such as casters |
| `packages` | `{"<name>": "<folder>"}` for `package://<name>/` meshes when no folder above the URDF has that name |

When something is missing, has a wrong type or value (such as a `wheel_radius` of 0) or is a key it does not know (a typo), nothing is written, and the answer
names those keys and lists the joints and links to choose from.

The `<axis>` of both drive wheels must point left (`0 1 0`) as seen in the frame of `base_link`. With an axis to the
right that wheel would turn backward on a forward command, so the URDF is refused.

The pose, `/odom` and `/scan` are those of `base_link`. It may be away from the root link (such as `base_footprint`) or
turned against it. A tilted `base_link` is refused.

A URDF whose wheels reach below its root link (such as a `base_link` at axle height) is put higher by that much, so its
wheels start above the floor. Only the drive wheels count: a caster that reaches lower than them starts in the floor.

If the robot turns less than commanded, set `wheel_separation` to the distance between the outer edges of the wheels: a wide
cylinder touches the floor there, not at the joint.

## 2. Build and launch

```bash
source /opt/ros/jazzy/setup.bash
colcon build --base-paths <scene>/ros2_pkg
source install/setup.bash
ros2 launch <name> bringup.launch.py isaac_python:=<isaac venv>/bin/python rviz:=true
```

| Argument | Default | What |
|---|---|---|
| `sim` | `true` | start Isaac Sim (`isaac/ros_run.py` on `<scene_dir>/ros/robot.usda`) |
| `nav2` | `true` | Nav2 with AMCL; `false` publishes a static `map` to `odom` at the start pose instead |
| `loopback` | `false` | Nav2 [without a simulator](#nav2-without-a-simulator); `sim` is then ignored |
| `slam` | `false` | [make the map](#make-a-slam-map-and-score-it) with slam_toolbox instead of AMCL (or, with `nav2:=false`, the static TF). Not together with `loopback:=true` |
| `rviz` | `false` | start rviz2 |
| `isaac_python` | none | the python of the venv with the pip package `isaacsim`. Needed by `sim:=true`; without it the launch ends with the reason |
| `scene_dir` | the scene's path when the package was made | the scene folder |
| `optics` | `false` | `true`: `/scan` passes through glass and is reflected by mirrors. Only with `sim:=true` (see "Try a LiDAR that is fooled by glass and mirrors" below) |
| `glass_seen_deg` | `0` | with `optics:=true`, rays within this angle [deg] of the normal still see the glass |
| `seconds` | `0` | how long Isaac Sim runs (0: until stopped). When Isaac Sim ends (time is up, or it fails), the whole launch ends |
| `hang_seconds` | `300` | end when one update of Isaac Sim takes longer than this [s] (0: never) (see [When the physics stops](#when-the-physics-stops)) |

With `sim:=true` Isaac Sim gets a clean environment: no `ROS_DISTRO`, `AMENT_PREFIX_PATH` or `PYTHONPATH`,
`LD_LIBRARY_PATH` set to the bundled Jazzy libraries, `RMW_IMPLEMENTATION=rmw_fastrtps_cpp` and
`FASTDDS_BUILTIN_TRANSPORTS=UDPv4`. `ROS_DOMAIN_ID` is passed on. Set `FASTDDS_BUILTIN_TRANSPORTS=UDPv4` on the
ROS 2 side too, and pick a `ROS_DOMAIN_ID` no other ROS 2 on the network uses.

The first start compiles shaders and takes several minutes before the topics appear.

### When the physics stops

After some errors PhysX stops while Isaac Sim itself stays up, and the topics would be silent forever. `ros_run.py`
notices this and ends with exit code 3, which ends the launch. The reason is printed and is in the `error` of its JSON
result; the PhysX error is in the log above it. It ends when either

- Isaac Sim goes on updating but the sim time stands still for more than 300 updates and more than 5 seconds. A paused
  timeline does not count, a stopped one does. When it has already stopped in the first update, it ends at once.
- one update does not return within `hang_seconds`. The first update may compile shaders for minutes, so do not make this
  short. Loading the stage, before the simulation plays, is not watched.

We saw the first with 4 chairs placed inside each other, and the second with 8. Move objects that overlap apart.

### Nav2 without a simulator

```bash
sudo apt install ros-jazzy-nav2-loopback-sim    # rosdep installs it too
ros2 launch <name> bringup.launch.py loopback:=true
```

nav2_loopback_sim, which comes with Nav2, moves the robot exactly as `cmd_vel` says and makes `/scan` from the map. It
needs neither a GPU nor Isaac Sim. Use it to try goals, behavior trees and scenarios quickly.

- There is no physics and no localization error: the robot goes through walls, never slips and does not feel steps.
  Check whether the robot can really drive there, and the LiDAR and AMCL, in Isaac Sim.
- `/scan` is in the base frame and does not show anything that is not in the map. There is no camera.
- `sim` is ignored, so `isaac_python` is not needed.
- Every node but rviz2 runs on wall time (`use_sim_time` is false). The simulator's `/clock` is wall time too, so your own
  nodes work with `use_sim_time:=true` as well.
- The start pose is the one in `ros/robot.json` when the package was made. Publishing `/initialpose` moves the robot there.
- When `map_server` or `loopback_simulator` dies, the whole launch ends with the reason. The exit code of `ros2 launch` is
  0 even then, so a script should look at whether the goal was reached. Stop the launch with SIGINT (Ctrl-C): SIGTERM leaves nodes
  running.
- The launch passes `params/fastdds.xml` in the environment variable `FASTRTPS_DEFAULT_PROFILES_FILE`. It lets Fast DDS add send
  buffers when they run out; otherwise Nav2 can hang while starting on a busy CPU. A variable you set yourself is
  kept, and a `DEFAULT_FASTRTPS_PROFILES.xml` in the working folder also wins: add `send_buffers` with `dynamic` to your profile then.

An example that drives to named places of three worlds with one command and writes a JUnit `test.xml` (OpenSCENARIO 2
with scenario_execution) is in
[ros2/examples/scenario_execution](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/ros2/examples/scenario_execution/README.md). The
same folder has one for Isaac Sim, where an automatic door shuts in front of the robot and opens again.

### Topics

| Topic | What |
|---|---|
| `/clock` | simulation time |
| `/odom`, `/tf` | 30 Hz, `odom` to `base_link` |
| `/tf_static` | `base_link` to `base_scan` |
| `/scan` | 5 Hz, 360 rays, 0.16 to 8.0 m (like the LDS-02). Raycasts against the colliders |
| `/cmd_vel` | input (Twist). The last command is kept until a new one arrives |

These are the values of the TurtleBot3 Burger. Nova Carter scans at 10 Hz, 0.05 to 30 m, in the frame
`front_2d_lidar`; a URDF robot uses the `lidar` of its spec. The rays follow only the yaw of the robot, so a tilted body does not
scan the floor.

With `add-robot --camera` also:

| Topic | What |
|---|---|
| `/camera/image_raw` | 5 Hz, `rgb8`, 640x480, 69° wide |
| `/camera/depth/image_raw` | 5 Hz, `32FC1`, distance along the optical axis [m], from 0.01 to 50 m |
| `/camera/camera_info`, `/camera/depth/camera_info` | with the images' stamps, no distortion |
| `/tf_static` | also `base_link` to `camera_link` to `camera_optical_frame` |

The rates are in simulation time. An image carries the time of the render it shows, 1/15 s before the latest `/clock` at the
default `--render-hz 30`.

To run Isaac Sim without the launch file (for example on the host while ROS 2 runs in a container), start
`ros_run.py` with the same environment and launch with `sim:=false`:

```bash
J=<isaac venv>/lib/python3.12/site-packages/isaacsim/exts/isaacsim.ros2.core/jazzy/lib
env OMNI_KIT_ACCEPT_EULA=YES RMW_IMPLEMENTATION=rmw_fastrtps_cpp LD_LIBRARY_PATH=$J \
    ROS_DOMAIN_ID=45 FASTDDS_BUILTIN_TRANSPORTS=UDPv4 \
    <isaac venv>/bin/python scripts/isaac/ros_run.py <scene>/ros/robot.usda --seconds 0
```

The MCP tools `sim_start`, `sim_status` and `sim_stop` of `agentic-sim-world-gen-mcp` do the same in the
background. Do not run them together with `sim:=true`: that starts a second Isaac Sim.

### Limits of the robot's motion

- Slow turns come out smaller than commanded: PhysX does not iterate enough for the wheels to reach their target speed.
  `ros_run.py` raises the iterations from the default 32 to 64. Even so, for commands of 0.1 / 0.2 / 0.5 rad/s Nova
  Carter turns 56 / 93 / 96 % and the TurtleBot3 32 / 53 / 73 % of the angle (Isaac Sim 6.1). Experiments that need
  a precise heading or absolute travel times are not a good fit.
- While the command is 0 the wheel targets are not written again: writing them all the time makes a standing robot
  creep by solver error. A robot that rocks, such as on uneven ground, may still move slightly.
- The colliders of floors and the ground are triangle meshes with edges of at most 5 m. Such a mesh has no thickness, so
  its `contactOffset` is 0.2 m: small objects that fall do not pass through it. In a scene composed before that, a
  TurtleBot3 tilted and could not drive in a room longer than about 100 times the floor's thickness (about 12 m
  with the default 0.12 m). Run `compose` again to fix it.
- Even for a robot with a `footprint`, `nav-map`'s reachable area and Nav2's planner use a circle. The planner's circle
  reaches from `base_link` to the nearest edge (0.14 m for Nova Carter), so a path may lead into a gap narrower than the
  body; the controller checks the polygon and stops there. Turning on the spot needs the space of `radius`.
- `isaac/ros_run.py` and the Nav2 parameters are copies inside the package: for an older package, run `add-robot` and
  `ros2-pkg` again.

- Nav2's top speed is 0.22 m/s for the TurtleBot3 Burger, as on the real robot, `max_speed` of `--robot-spec` for a robot
  from a URDF, and otherwise 0.5 m/s forward and 0.35 m/s backward. For another limit add, for example,
  `"max_speed": 0.15` to `ros/robot.json` and run `ros2-pkg` again (running `add-robot` again removes it; for a building,
  add it to the `ros/robot.json` of the robot's floor and run `building` again). It never gets above 0.5 m/s.

### Automatic doors

For every automatic door of the scene (an opening with `style: "auto_sliding"`), Isaac Sim offers these. `<id>` is the door's
prim name: the opening's id with symbols replaced by `_` (`entry-1` becomes `entry_1`). Give the
opening an ASCII id that starts with a letter: other ids get a name that starts with `_`, and `ros2 service list` hides those.

| Name | Type | What |
|---|---|---|
| `/doors/<id>/open` | service, `std_srvs/srv/SetBool` | `true` holds the door open, `false` holds it shut, whatever is in front of its sensor |
| `/doors/<id>/auto` | service, `std_srvs/srv/Trigger` | back to opening by the sensor, as at the start |
| `/doors/<id>/position` | topic, `std_msgs/msg/Float32` | 10 Hz in simulation time: 0 is shut, 1 is fully open. Of the two panels, the one that is open less |

```bash
ros2 service list | grep doors
ros2 service call /doors/entry_1/open std_srvs/srv/SetBool "{data: true}"
ros2 topic echo /doors/entry_1/position
ros2 service call /doors/entry_1/auto std_srvs/srv/Trigger
```

- A service answers as soon as it has the request. The door needs about 1 s of simulation time to move (1.5 m wide), so wait for
  `position`.
- `false` does not look for anything in the way: with a robot in the doorway the door still pushes to shut.
- A package made before this feature does not have it: run `ros2-pkg` again.

### Take an elevator to another floor

Stack finished scenes as floors and join them with an elevator. A robot that drives with Nav2 can call the car, ride it and go
to a place on another floor. The example is `examples/two_floors/`.

1. Make one scene per floor. Put an elevator door in an outer wall, at the same place, with the same size and the same `id` on
   every floor.

   ```json
   {"id": "lift", "kind": "door", "wall": "east", "offset": 2.5, "width": 0.9, "height": 2.1, "style": "elevator", "car": [1.4, 1.4]}
   ```

   `car` is the inner width and depth of the car. The car is outside the wall; if a room of another floor is in its way, that is
   an error.
2. List the floors in `building.json`, from the lowest up. `height` (from this floor to the next one) comes from the height of
   the room if you leave it out.

   ```json
   {"name": "two_floors", "start": "F1", "floors": [{"name": "F1", "scene": "f1"}, {"name": "F2", "scene": "f2"}]}
   ```

3. Run `compose` and `nav-map` for every floor, put the robot on the `start` floor, then run `building`.

   ```bash
   cp -r examples/two_floors out/two_floors
   for f in f1 f2; do
     uv run agentic-sim-world-gen resolve out/two_floors/$f.json -o out/two_floors/$f
     uv run agentic-sim-world-gen compose out/two_floors/$f
     uv run agentic-sim-world-gen nav-map out/two_floors/$f
   done
   uv run agentic-sim-world-gen add-robot out/two_floors/f1 --pose=1.5,1.5,0
   uv run agentic-sim-world-gen building out/two_floors
   ```

   This writes `building.usda`, `ros/` and `ros2_pkg/two_floors/` (a map per floor and `go_to_floor.py`). Run `building` again
   after you change the scene of a floor. In MCP it is `make_building`.
4. Run `colcon build`, launch, and name the floor and the place to go to.

   ```bash
   ros2 launch two_floors bringup.launch.py isaac_python:=<isaac venv>/bin/python
   ros2 run two_floors go_to_floor.py F2 --place dock_shelf      # a place of nav/places.json
   ros2 run two_floors go_to_floor.py F1 --pose 1.5 1.5 180      # x y yaw_deg
   ```

   It needs `ros-jazzy-nav2-simple-commander` (`rosdep install` installs it).

`go_to_floor.py` drives to the door, calls the car, gets in, asks for the floor, switches the map on arrival and drives to the
goal. Its exit code is 0 when it got there.

To do this from your own program:

| Name | Type | Content |
|---|---|---|
| `/elevators/<id>/<floor>/call` | service `std_srvs/Trigger` | Calls the car to that floor; from inside the car it is the floor to go to. Refused (`success: false`) for another floor while the car moves |
| `/elevators/<id>/status` | topic `std_msgs/String` (JSON) | 10 Hz of sim time: `floor`, `target`, `phase` (`idle`, `opening`, `open`, `closing`, `moving`), `door` (0 to 1), `robot_floor`, `robot_in_car` |

- The door stays open until the car is called to another floor. It does not close while something is in the doorway.
- All floors share the coordinates of the map, so the robot's pose stays the same from floor to floor. Only the map is switched
  (`/map_server/load_map`); no `/initialpose` is sent.
- `waitUntilNav2Active()` of `nav2_simple_commander` keeps sending the initial pose (0, 0, 0) and breaks the localization. Pass
  `localizer="map_server"`.
- The names of automatic doors start with the floor (`/doors/F1_entry_1/open`).
- `/reset_pose` does not move the car. Use it while the car is at the start floor.
- The keepout and speed masks of the floors are not in the building's package.
- The sill is level with the floors of the room and the car. In rooms with floors per zone (`Zone.floor`, also the ones chosen
  from a zone's name, such as an entrance) or `floor_areas`, a step of 1 mm or more stays under the door. A TurtleBot3 can tip
  forward on it.

### Keepout areas and speed limits

When the scene has areas the robot must stay out of, or must drive slowly in, `nav-map` writes masks for Nav2's costmap
filters to `nav/` and `ros2-pkg` puts them in the launch. A scene with neither stays as it was.

- Keepout: the `areas` of an outdoor room where no objects are placed (`road`, `water`, and any with `keep_clear: true`),
  except a `crosswalk`, so that the robot can cross from one sidewalk to the other.
- Speed limit: give a `speed_limit` (m/s, above 0 and up to 1.0) to `zones` of a floor plan or `areas` of an outdoor room.
  Where they overlap, the lowest counts. Keep it at or below the robot's top speed (TurtleBot3 Burger 0.22 m/s,
  Nova Carter 0.5 m/s; `ros2-pkg` warns otherwise), and at 0.1 or more: the parameters take less than 0.5 m in 10 s as being stuck, so 0.05 m/s or less does not work.
- The map of an indoor room ends at its walls, so the areas around the building (`site`) are not used.

| File | What |
|---|---|
| `nav/keepout_mask.pgm`, `.yaml` | same size, origin and resolution as the map: 0 in a keepout area, 254 elsewhere |
| `nav/speed_mask.pgm`, `.yaml` | `mode: raw`; 100 times the speed limit (10 for 0.1 m/s), 0 for no limit |

- With `nav2:=true` the launch starts a `map_server` and a `costmap_filter_info_server` per mask.
- A keepout area is inflated in the costmaps like a wall, so paths keep away from its edge. The current speed limit is on
  `/speed_limit`.
- `nav-map` warns when a start or goal is in a keepout area: Nav2 does not drive there.
- After changing the areas of the scene, run `nav-map` and `ros2-pkg` again and rebuild.

### A Gazebo world

`nav_map` (`agentic-sim-world-gen nav-map`) also writes `nav/world.sdf`, a world for Gazebo (Harmonic, SDFormat 1.11) made
from the same things as the map. It is for trying Nav2 on a machine without a GPU. It needs neither Isaac Sim nor `compose`.

```bash
uv run agentic-sim-world-gen nav-map <scene> --radius 0.22 --height 0.5
gz sim <scene>/nav/world.sdf
```

- In it: walls (doors and windows are holes), columns, stairs (step by step), railings (bar and posts), raised floors,
  elevator cars, outdoor buildings and curbs, and one bounding box for each object. Nothing moves. Also a ground and a light.
- The frame is the `map` of `map.yaml`. Spawn the robot at `x`, `y`, `yaw_deg` of a place in `nav/places.json`, about 1 cm
  above `z`, the height of the floor there (not 0 on a raised floor or a sidewalk).
- When an indoor room has a `site`, only the objects placed outside (a vending machine, say) are in it, not the sidewalk,
  curbs and neighbouring buildings. The map ends at the walls, so use the robot indoors only.
- Not in it, as in the map: rugs, curtains, door panels (doors count as open), things on the ceiling, things lower than
  `--min-height`, steps of 2 cm or less. Products on shelves are not in it either.
- Unlike the map: things higher than the robot (a wall shelf, the wall over a door) are in it at their real height. Water
  (a pond) is painted in the map, but nothing is there in the world: use the keepout mask to keep the robot away. The
  `isaac=true` map, made from the colliders, does not match it under desks, for example.
- There is no robot in it. The plugins for `gpu_lidar` and the IMU are, so add a robot model and connect it with
  `ros_gz_bridge`. The launch file of `ros2-pkg` does not start Gazebo.
- After moving objects run `nav-map` again (it writes both). When the scene has a `nav/`, `agentic-sim-world-gen variants`
  makes a `nav/` (map, goals, `world.sdf`) for each variant with the same robot size, without the `isaac=true` map. One that
  cannot be made is named in `nav_error` and in a warning, and the rest go on.

Results of driving with Nav2 (2026-12, Gazebo 8.15, a container without a GPU, TurtleBot3 Waffle, nav2_bringup; restaurant,
outdoor_yard and small_restaurant of `examples/`):

- **Agreement with the map**: with the true pose for localization and 5 goals in each scene, the robot reached all 15. At the
  goals, all LiDAR points of the two indoor scenes were within 0.1 m of an occupied cell. Outdoors it was 86 to 100 %: the
  LiDAR can hit the ground more than 12 m away.
- **AMCL settings**: with the default `alpha1` to `alpha5` of nav2_bringup (0.2) the pose can drift by meters, and goals are
  missed. With the same 4 goals once each, 0.2 reached 3/4 in restaurant and 1/4 in outdoor_yard, and 0.05 reached 4/4 in
  both. `params/nav2_params.yaml` of `ros2-pkg` has 0.05, so use that.
- **Real time factor**: 1.0 on a Core i7-9800X, the default limit of Gazebo. Without the limit (with
  `<physics type="ode"><max_step_size>0.001</max_step_size><real_time_factor>0</real_time_factor></physics>`
  inside `<world>`) it was 1.7 while driving in restaurant, and 2.4 in outdoor_yard and small_restaurant.

### An Open-RMF building map

`rmf-map` writes the places, lanes, walls, automatic doors and elevators as an Open-RMF building map
(`<name>.building.yaml`). `rmf_building_map_tools` reads it as it is.

```bash
uv run agentic-sim-world-gen rmf-map <scene>       # after nav-map: <scene>/nav/<name>.building.yaml and rmf_map.png
uv run agentic-sim-world-gen rmf-map out/two_floors    # a folder with a building.json, after nav-map on each floor: a level per floor, elevators as lifts
ros2 run rmf_building_map_tools building_map_generator nav <name>.building.yaml nav_graphs   # nav_graphs/0.yaml: the navigation graph
```

| Open-RMF | From |
|---|---|
| level | `L1` for a single scene; for a building, the names and heights of the floors in `building.json` |
| named vertex | the places of `nav/places.json`; in a building with the floor's name in front (`F1_dock_shelf`) |
| lane (both ways, `graph_idx` 0) | only through the cells the center of the robot can be on, for the robot size given to `nav-map` |
| wall | the center line of the walls, cut at doors and openings |
| door (`double_sliding`) | the automatic doors; the name is the `<id>` of `/doors/<id>/open` |
| lift | the elevators; the name is the `<id>` of `/elevators/<id>/…`. On each floor a lane goes to the center of the car |

- The coordinates are those of the Nav2 map (meters, `cartesian_meters`), so RMF and the robot need no transform between them.
- With the doors in the map, RMF waits in front of a door until a door adapter says it is open. The simulated doors also
  open by their sensor, so use `--no-doors` if you have no adapter. Elevators need an adapter too. Neither adapter is part
  of this project.
- A lane through a door begins where the robot is still clear of the door. If a lane goes through a door without room for
  that, you get a warning.
- No lane goes through the Nav2 keepout areas (roads for cars, water, `keep_clear`).
- Marks such as `is_charger` are not set. Add the ones you need, for example in the traffic editor.
- If some places cannot be reached from others, a warning lists the groups. A place without any lane does not appear in the
  navigation graph.
- The lanes join places that are near each other, plus shortcuts where the way over the lanes would be a detour (more than
  twice the direct way, and more than 1 m longer). Check them in `rmf_map.png` and edit by hand what you do not like. A
  large scene can take tens of seconds.
- After you change the scene, start again from `nav-map` (you get a warning if the map is old).

### Collision objects for MoveIt 2

To move a robot arm on a desk or a cart with MoveIt 2, `moveit-scene` writes the room and the furniture as collision
objects. It does not need Isaac Sim, only `usd-core`.

```bash
# after compose: writes <scene>/moveit/<name>.scene
uv run agentic-sim-world-gen moveit-scene <scene> --at 1.2 2.4 0.76 -90   # base of the arm: x y z [m] and yaw [degrees]
ros2 run moveit_ros_planning moveit_publish_scene_from_text --scene <scene>/moveit/<name>.scene
```

Run the second line after `move_group` has started, where the same `robot_description` can be seen.

- With `--at` the origin is the base of the arm, and only things within 2 m of it (`--within`) are in the file. If a thing
  has several parts, only the near parts are. Without `--at` everything is in the file, in the coordinates of the scene
  (those of `map` in `nav/map.yaml`).
- MoveIt reads the file in its planning frame (the parent of the virtual joint in the SRDF, such as `world` for a fixed
  arm). If the origin of that frame is not the base, give the position of that origin to `--at`.
- Each thing is one collision object, named by its id in the scene (`desk`). The units of a row are separate, such as
  `racks/racks_r0c0`. The room is `Room/Floor`, `Room/Wall_N`, `Room/Doors/<id>` and so on. `--skip desk racks_r0c0`
  leaves things out, such as what you will grasp or the table the arm is mounted on; `racks` is the whole row. If a thing
  and a part of the room have the same name, only the thing is left out.
- The shape is the visible mesh, not a bounding box, so a hand can reach between the boards of a shelf. Automatic doors
  are closed.
- A thing with more than 20,000 triangles (`--max-triangles`) is made coarser by merging points that are near each other.
  The old and the new surface are at most 14 mm apart, and thin parts such as rods stay. The value used is printed for
  each thing. A thing that still has too many is written as it is, with a warning. Leave a margin for this distance when
  you plan through a narrow gap.
- A thing for which the search found no asset, or whose asset did not load, is not in the file, and a warning names it.
  The planner takes that place as free, so choose another asset or add a collision object by hand.
- A mesh is only a surface: a part of the arm that is completely inside a thick thing is not in collision.
- If you load another file, the things of the first one stay (only those of the same name are replaced). After you change
  the scene, run compose and this command again. Positions after things have settled in the physics are not in the file.

Tried with MoveIt 2.12.4 on Jazzy, the model of the Panda and a study room:

| Pose | Result |
|---|---|
| Fingertips about 9 cm deep between two boards of a bookshelf (a gap of about 25 cm) | free; in collision if the bookshelf is a bounding box |
| The hand at the height of a board, the hand below the top of the desk | in collision, with `bookshelf` and `desk` |
| OMPL plan from the home pose to between the boards | found. A straight line in joint space hits the bookshelf; 160 points checked on the plan do not |
| The base at the height of the desk top (z of `--at`) | the home pose is free |

A file of 10 MB with 370,000 triangles (a factory without `--at`) also loads, in about 5 seconds. A scene with many dense
meshes takes time and memory to write: a datacenter took about 1 minute and 14 GB, and its file without `--at` has 269 MB.
Use `--at` for large scenes.

![A hand between the boards of a bookshelf. Left: this file, right: a bounding box](../images/moveit_scene.png)

### Make a SLAM map and score it

`slam-eval` compares a map made by slam_toolbox (or another SLAM) with the true map made from the scene.

```bash
sudo apt install ros-jazzy-slam-toolbox    # rosdep installs it too
ros2 launch <name> bringup.launch.py slam:=true isaac_python:=<isaac venv>/bin/python    # nav2:=false for the map alone
# drive around with goals in rviz or teleop, then
ros2 run nav2_map_server map_saver_cli -f <path>/slam
uv run agentic-sim-world-gen slam-eval <scene> --map <path>/slam.yaml    # --isaac: compare with the colliders
```

It reads any map_server map (mode trinary or scale), whatever made it. Without `--map` it only writes the true map. Over
MCP it is `slam_eval` of `agentic-sim-world-gen-mcp`.

- **The true map** (`nav/slam_truth.{pgm,yaml}`) is the scene cut at the height of the LiDAR (±2 cm). `nav/map.*` is not
  fit for this: it has everything up to the robot's height, such as table tops that the LiDAR does not see. The height is
  `lidar.z` of `ros/robot.json`, or `--scan-height`. It counts from the floor the robot starts on, so from a raised floor
  the cut is higher by as much.
- By default it is made from the objects' bounding boxes. `--isaac` makes it from the colliders in Isaac Sim (kept for the
  next time while the scene is the same). `/scan` hits the colliders, so use `--isaac` when objects are not like their
  boxes, such as the legs of chairs.
- **Alignment**: starting from both the scene's frame and the robot's start, it looks for the best fit within ±0.5 m and
  ±6°, then compares. `alignment` has the shift. Give `--initial-pose X,Y,YAW` when the map's frame is far from both, and
  `--no-align` to compare the map as it is.
- Openings of exits and of doors between rooms are not scored: they depend on whether the door was open.

| Value (`nav/slam_eval.json`) | What |
|---|---|
| `score` | 0 to 1: the harmonic mean of `accuracy.within_tolerance` and the share of all true surfaces (also those not explored) that were found |
| `accuracy` | distance from the points SLAM calls occupied to the true surfaces: mean, 95th percentile, and the share within the tolerance (default: the larger of 0.1 m and 2 cells) |
| `completeness.found` | the share of the explored true surfaces that the SLAM map has. `missing_objects` are those with half or more missing |
| `completeness.explored` | the share of the true surfaces where the SLAM map is not unknown. Too short a drive lowers this, not `found` |
| `free_floor_mapped` | the share of the floor connected to the start that is free in the SLAM map |

`nav/slam_eval.png` shows both maps (black: found, red: missing, blue: not explored, green: SLAM points, orange: SLAM
points out of tolerance).

Limits:

- With `slam:=true` the origin of `map` is the robot's start, not the scene's. The coordinates in `places.json` are not
  goals there as they are, the masks for keepout areas and speed limits are not started, and `nav2_eval` does not work
  (it waits for the pose from AMCL).
- slam_toolbox 2.8.5 (the Jazzy apt package) can lose the walls at the +x and +y ends of the map. They are then in
  `missing_objects`.
- `/odom` of Isaac Sim has no error. Scores are better than with the same settings on a real robot.

### Make a 3D map

For raised floors, stairs and outdoor sites, where a 2D map does not say how high things are, make a 3D map from the
shapes of the scene. It does not need Isaac Sim.

```bash
uv run agentic-sim-world-gen compose <scene>
uv run agentic-sim-world-gen map-3d <scene>       # --resolution (0.05 m), --closed-doors
```

Over MCP it is `nav_map` with `map_3d=true` (`--closed-doors` is only in the CLI).

| File | What |
|---|---|
| `nav/map3d.pcd` | point cloud (PCD v0.7, binary, x y z): one point on the real surface for each occupied voxel |
| `nav/map3d.bt` | OctoMap (binary) |
| `nav/map3d.json` | resolution, bounds, number of voxels, the doors that were opened, and what is not in the map |

The frame is the scene's, the same `map` as `nav/map.yaml`. With `slam:=true` the origin of `map` is the robot's start, so
it does not match.

It is the true map worked out from the shapes, not what a sensor saw:

- **occupied**: surfaces that touch free space. A floor whose top is at z = 0 fills the voxel below it (-0.05 to 0 m).
- **free**: all space connected to the space over the drivable floor of the 2D map without crossing a surface, also
  under a desk or between shelves.
- **unknown** (not written): the inside of objects, walls, floors and closed furniture, below the floor, outside the room.

What goes in:

- The visible shapes of `scene.usda` (purposes default and render), not the colliders.
- Glass is occupied. A real LiDAR sees through it, so a map made with one differs there.
- The panels of automatic doors are left out, since they open for the robot. `--closed-doors` keeps them.
- Objects are where they were placed, not where they settle in physics. The robot is not in the map.
- Subdivision surfaces are taken before the subdivision, skinned meshes in their bind pose, and cut-out textures (leaves)
  as whole faces. Curves and points are left out, and so are shapes with NaN values; `warnings` names them.

Both files hold only surfaces, so a solid object is hollow. The map covers the area of the 2D map, up to the highest
thing in it (at least 2 m and at most 50 m above the floor). For a scene that is too large the resolution gets coarser, as in
the 2D map; `resolution` has the value used.

To read it in ROS 2 (Jazzy, `ros-jazzy-octomap-server`):

```bash
ros2 run octomap_server octomap_server_node --ros-args -p octomap_path:=<scene>/nav/map3d.bt -p frame_id:=map \
  -p occupancy_min_z:=0.1 -p occupancy_max_z:=1.0
```

`occupancy_min_z` and `occupancy_max_z` say which heights count as obstacles in `/projected_map`. With the defaults the
floor counts too and nothing is free. They are heights in `map`, not above the floor: a floor higher than 0.1 m becomes an
obstacle. For the 2D map of a scene with raised floors use `nav/map.*`.

### Try a LiDAR that is fooled by glass and mirrors

Normally `/scan` sees glass and mirrors like any wall. Start with `optics:=true` and the rays pass through glass to what is
behind it, and are reflected by mirrors (as if the room went on behind the mirror).

```bash
ros2 launch <package> bringup.launch.py nav2:=true optics:=true
```

- The launch file of an older package does not know this argument: run `ros2-pkg` and `colcon build` again.
- If you start `ros_run.py` yourself (for example with `sim:=false`), give it `--optics` and `--glass-seen-deg`. The MCP
  tools `sim_start` and `bringup_start` do not have this option.
- It works on prims with the attribute `agentic_sim_world_gen:scan` (`"glass"` or `"mirror"`) and the colliders below them,
  whatever their material looks like. The glass of generated automatic doors (`auto_sliding`) and windows has it (run
  `compose` and what follows again for older scenes). Windows and doors filled with an asset do not.
- With, for example, `glass_seen_deg:=5`, rays that hit the glass almost straight on (within this angle of its normal) still
  return the distance to the glass. The default, 0, means that it is never seen.
- A ray passes or bounces 8 times at most. If it hits nothing, the range is `inf`.

Mark your own glass or mirror like this. `add-robot` writes `ros/robot.usda` anew, so run it again after that.

```python
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

stage = Usd.Stage.Open("out/study/ros/robot.usda")
wall = UsdGeom.Cube.Define(stage, "/World/GlassWall")  # 2 cm thick, 3.6 m wide, 2 m high
wall.CreateSizeAttr(1.0)
wall.AddTranslateOp().Set(Gf.Vec3d(3.5, 3.2, 1.0))
wall.AddScaleOp().Set(Gf.Vec3f(0.02, 3.6, 2.0))
UsdPhysics.CollisionAPI.Apply(wall.GetPrim())
wall.GetPrim().CreateAttribute("agentic_sim_world_gen:scan", Sdf.ValueTypeNames.Token).Set("glass")  # "mirror" for a mirror
stage.GetRootLayer().Save()
```

Glass that the LiDAR does not see is no obstacle in the costmap either. The remedy is to put it in the keepout mask. Run this
after `nav-map` and before `ros2-pkg` (`nav-map` writes the masks anew; this example replaces the keepout and speed masks of
the scene).

```python
import json
from pathlib import Path
from agentic_sim_world_gen import nav

d = Path("out/study/nav")
j = json.loads((d / "nav.json").read_text())
(nx, ny), (ox, oy) = j["size"], j["origin"]
g = nav.Grid(ox, oy, j["resolution"], nx, ny, [[nav.FREE] * nx for _ in range(ny)], source="keepout")
for i, k in g.cells_in([(3.45, 1.4), (3.55, 1.4), (3.55, 5.0), (3.45, 5.0)]):  # where the glass stands [m]
    g.cells[k][i] = nav.OCCUPIED
nav.write_masks({"keepout": (g, {"areas": [{"id": "glass"}], "cells": g.count(nav.OCCUPIED)})}, d)
```

Results with Isaac Sim 6.1.0, a TurtleBot3 Burger and Nav2 in a 7 x 5 m room, with a glass wall that is not in the map (a
1.4 m gap at its south end) and a 5 m wide mirror on the south wall. Three runs each to a goal behind the glass, with Nav2's
top speed still at 0.5 m/s and not at the 0.22 m/s used now:

| `/scan` | Remedy | Arrived | Time (sim) | Closest the robot's center came to the glass | Largest AMCL error |
|---|---|---|---|---|---|
| default (sees the glass) | none | 3/3 | 31 to 35 s | 0.36 to 0.38 m | 0.10 to 0.12 m |
| `optics:=true` | none | 0/3 | given up after 90 s | 0.04 m (the body touches it) | 0.04 to 0.06 m |
| `optics:=true` | glass in the keepout mask | 3/3 | 30 to 31 s | 0.32 to 0.38 m | 0.06 to 0.11 m |

- When the glass is not seen, the path goes straight through it. The robot runs into the glass and stops there; nothing
  appears in the costmap, so every new plan leads to the same place.
- With the glass in the keepout mask the robot goes around through the gap, although it still does not see the glass.
- With the mirror, up to 139 of the 360 rays gave points behind the wall. In this room that is outside the map, so neither
  the path nor the localization suffered. Mirrors along a corridor or in a corner were not tried.
- Every case ran at 1.0 times real time. One `/scan` took 21 to 27 ms to compute instead of 8 to 11 ms.

What this does not tell:

- How much of the glass a real LiDAR misses depends on the model, the wavelength, the angle and dirt, and was not measured.
  `optics:=true` is for trying the worst case, where it sees none of it.
- Weak reflections from the surface of the glass, refraction, hazy mirrors and the intensity are not simulated. Depth images
  of a camera do not change either.

### Can it get over a rug or a cable?

`scripts/isaac/traverse.py` drives the robot of `ros/robot.usda` (from `add-robot`) straight over edges, cables and other
things, and prints a table of what it got over. It does not use the scene: the obstacles are made on the spot. Run it
with Isaac Sim's Python (`<venv>`).

```bash
<venv>/bin/python scripts/isaac/traverse.py <scene>/ros/robot.usda \
    --lanes rug:6 rug:10@45 cable:6 usd:cord/model.usdc --speeds 0.2 0.47 --out traverse.json
```

- `rug:<mm>` is a plate with the bevelled edge of a generated rug, `plate:<mm>` one with a square edge, `cable:<mm>` a
  round cable fixed to the floor (`cables:` are two), `usd:<file>` a thing lying on the floor, and `rigid:<file>` a hard
  stand-in for that soft thing with the same size, mass and friction, to compare. `@<deg>` is the angle between the
  direction of travel and the edge (90 is straight across), `/<value>` the friction coefficient.
- The robot is only told to drive forward; its heading is not corrected. "Over" means that the whole robot is past the
  obstacle. If it got there still pushing the thing, that is `pushed` and does not count as over.
- Physics runs on the GPU, as in `ros_run.py`. `--cpu` gives other results near the limit: at 0.47 m/s a TurtleBot3 got
  over a 9 mm cable in 2 of 20 runs on the GPU and in 75 of 80 on the CPU.
- Each run starts at a random distance and with random wheel angles (`--seed`). Near the limit 5 runs are too few.

Results of 20 runs each in Isaac Sim 6.1.0. The slowest speed, the tilt and the change of heading are the worst of the 20
(0.00 m/s also stands for a robot that was pushed back).

**TurtleBot3 Burger** (wheel diameter 66 mm; the real robot's top speed is 0.22 m/s)

| Obstacle | 0.2 m/s: over | slowest | tilt | heading | 0.47 m/s: over | slowest | tilt | heading |
|---|---|---|---|---|---|---|---|---|
| flat floor | 20/20 | 0.19 m/s | 1° | 1° | 20/20 | 0.45 m/s | 1° | 1° |
| bevelled edge 2 mm | 20/20 | 0.17 m/s | 4° | 1° | 20/20 | 0.34 m/s | 13° | 3° |
| bevelled edge 4 mm | 20/20 | 0.10 m/s | 9° | 2° | 20/20 | 0.26 m/s | 14° | 5° |
| bevelled edge 6 mm | 20/20 | 0.03 m/s | 11° | 39° | 20/20 | 0.14 m/s | 15° | 46° |
| bevelled edge 7 mm | 20/20 | 0.04 m/s | 14° | 45° | 18/20 | 0.00 m/s | 15° | 94° |
| bevelled edge 8 mm | 15/20 | 0.00 m/s | 13° | 92° | 15/20 | 0.00 m/s | 17° | 112° |
| bevelled edge 10 mm | 0/20 | 0.00 m/s | 3° | 2° | 1/20 | 0.00 m/s | 13° | 120° |
| cable 3.5 mm | 20/20 | 0.12 m/s | 5° | 2° | 20/20 | 0.38 m/s | 16° | 2° |
| cable 5 mm | 20/20 | 0.09 m/s | 5° | 7° | 20/20 | 0.30 m/s | 16° | 3° |
| cable 6 mm | 14/20 | 0.00 m/s | 7° | 52° | 17/20 | 0.00 m/s | 16° | 90° |
| cable 7 mm | 7/20 | 0.00 m/s | 7° | 52° | 13/20 | 0.00 m/s | 16° | 90° |
| cable 8 mm | 0/20 | 0.00 m/s | 5° | 53° | 6/20 | 0.00 m/s | 16° | 89° |
| cable 9 mm | 0/20 | 0.00 m/s | 1° | 1° | 2/20 | 0.00 m/s | 14° | 53° |
| two 5 mm cables | 19/20 | 0.00 m/s | 8° | 51° | 20/20 | 0.03 m/s | 18° | 11° |
| bevelled edge 6 mm, friction 0.3 | 6/20 | 0.00 m/s | 10° | 92° | 10/20 | 0.00 m/s | 14° | 93° |
| bevelled edge 6 mm, friction 0.5 | 19/20 | 0.00 m/s | 11° | 92° | 20/20 | 0.16 m/s | 16° | 32° |
| bevelled edge 6 mm, 45 deg | 20/20 | 0.03 m/s | 5° | 52° | 20/20 | 0.24 m/s | 9° | 16° |
| cable 6 mm, 45 deg | 20/20 | 0.02 m/s | 6° | 45° | 20/20 | 0.15 m/s | 9° | 49° |

**Nova Carter** (drive wheel diameter 280 mm)

| Obstacle | 0.2 m/s: over | slowest | tilt | heading | 0.47 m/s: over | slowest | tilt | heading |
|---|---|---|---|---|---|---|---|---|
| flat floor | 20/20 | 0.20 m/s | 0° | 2° | 20/20 | 0.47 m/s | 0° | 1° |
| bevelled edge 10 mm | 20/20 | 0.17 m/s | 1° | 1° | 20/20 | 0.43 m/s | 1° | 2° |
| bevelled edge 20 mm | 20/20 | 0.11 m/s | 2° | 2° | 20/20 | 0.36 m/s | 2° | 3° |
| bevelled edge 30 mm | 18/20 | 0.00 m/s | 4° | 5° | 20/20 | 0.28 m/s | 4° | 2° |
| square edge 45 mm | 0/20 | 0.00 m/s | 5° | 5° | 16/20 | 0.00 m/s | 5° | 12° |
| square edge 60 mm | 0/20 | 0.00 m/s | 7° | 13° | 0/20 | 0.00 m/s | 7° | 16° |
| cable 9 mm | 20/20 | 0.17 m/s | 1° | 1° | 20/20 | 0.43 m/s | 1° | 1° |
| cable 15 mm | 20/20 | 0.16 m/s | 2° | 1° | 20/20 | 0.40 m/s | 2° | 2° |
| cable 25 mm | 20/20 | 0.10 m/s | 3° | 1° | 20/20 | 0.32 m/s | 3° | 1° |
| cable 9 mm, 30 deg | 20/20 | 0.12 m/s | 1° | 6° | 20/20 | 0.40 m/s | 1° | 5° |

- The TurtleBot3 always got over edges of up to 6 mm and cables of up to 5 mm (straight across, default friction). Above
  that it stops in some runs, and it may turn a lot even when it gets over.
- Nova Carter always got over the 20 mm edge and the 25 mm cable. At 0.2 m/s it sometimes stops at the 30 mm edge.
- A generated rug in a scene normally has a 1 mm collider whatever its thickness, so its edge does not stop a robot. With
  `set_collider` = `box` it collides with its real thickness and bevelled edge (furniture on it is lifted by the thickness).

#### Soft rugs and toys

Rugs, clothes and soft toys are simulated as deformable bodies. With `--turn` the robot starts on the middle of the thing
and turns on the spot by 360 degrees.

```bash
<venv>/bin/python scripts/isaac/traverse.py <scene>/ros/robot.usda --turn \
    --lanes flat usd:rug/model.usdc rigid:rug/model.usdc
```

Results for Nova Carter (5 runs each) with a 12 mm rug (1.2 x 1.8 m, 5.6 kg) and a soft toy (30 cm tall, 276 g), both from
[USDCraft-Daily-10K](https://huggingface.co/datasets/nvidia/USDCraft-Daily-10K) (Apache-2.0):

| Run | Soft | Hard stand-in |
|---|---|---|
| Turn on the rug (1 rad/s) | full turn (at least 90 % of 360 deg) 0/5 | 5/5 (also 5/5 on the bare floor) |
| Across the rug, 0.2 m/s | over 5/5, slowest 0.17 m/s | 5/5, 0.17 m/s |
| Across the rug, 0.47 m/s | 5/5, 0.43 m/s | 5/5, 0.43 m/s |
| Into the toy, 0.2 m/s | stopped 5/5 | stopped 4/5, pushed 1/5 |
| Into the toy, 0.47 m/s | stopped 5/5 | stopped 2/5, pushed 3/5 |

- With the default 32 solver iterations a deformable body sinks through the floor under the wheels, which then run on the
  floor and not on the cloth. `traverse.py` uses 255. Raise `physxDeformableBody:solverPositionIterationCount` too when
  you put deformable bodies in your own scene.
- A run where the wheels went through the cloth and ran on the floor is `through` and does not count as over. The test is
  meant for flat things under both wheels; crumpled clothes or a dragged cloth can be called `through` without it. It is
  not made with `--turn`.
- Results for clothes (a T-shirt, socks) are not usable even with 255 iterations: the cloth sinks below the floor.
- Nor are those for a TurtleBot3 on a soft rug: it pitches forward at the edge and falls over (more than 60 degrees),
  because the model's body has its center of mass right above the axle. Use a hard plate (`rug:<mm>` or `rigid:`) for it.
- `/scan` does not see soft things: the LiDAR of `ros_run.py` is made of PhysX raycasts, and those of Isaac Sim 6.1 do not
  hit deformable bodies. Whether Nav2 avoids soft things cannot be tried.

#### What these results do not tell

- The friction coefficients were not measured on real floors or rugs. Check on the real robot near the limits (6 to 9 mm
  for the TurtleBot3, 30 to 45 mm for Nova Carter).
- The TurtleBot3's results depend on where the center of mass of its body is, which was not measured on a real robot. With
  it 4 cm further back and 7 cm up, it got over the 6 mm edge in 3 of 10 runs and over the 5 mm cable in none, at 0.2 m/s
  (10 of 10 for both with the asset's value).
- `rug:<mm>` is a hard plate: no pile that gives way, no edge that curls up. Cables or clothes winding around an axle are
  not simulated.

### In a container

`sim:=true` inside a container needs Vulkan: `--gpus all`, `NVIDIA_DRIVER_CAPABILITIES` with `graphics` (or
`all`) and the NVIDIA Vulkan ICD in the image (check with `vulkaninfo`). Mount the Isaac Sim venv and the scene at
the same paths as on the host (for example `-v $HOME:$HOME -e HOME=$HOME`), run as the host user, and use
`--net host`.

## 3. The ROS 2 side MCP server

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
| `bringup_start`, `bringup_status`, `bringup_stop` | start the package's `bringup.launch.py` in the background, look at it, stop it. One at a time. `sim=true` needs `isaac_python`, and `bringup_start` warns when `scene.usda` is older than the scene. Starting the running scene again returns `already_running` (with or without `isaac_python`). `bringup_stop`, and `bringup_start` after a launch that ended without `bringup_stop`, also stop what is left of that launch (Isaac Sim, Nav2, rviz2) |
| `check_topics` | whether `/clock`, `/tf`, `/scan` and `/odom` (and the camera's topics, if the robot has one) have a publisher and a message arrived, and what is wrong with their contents (see [When a topic looks wrong](#when-a-topic-looks-wrong)) |
| `nav2_eval` | send the scene's places to the running Nav2 as goals, one by one, and write `<scene>/nav2_eval/eval.json` |
| `sdg_bag` | turn synthetic data (`agentic-sim-world-gen sdg`) into a rosbag2; needs no simulator and no launch (see [Synthetic data as a rosbag2](#synthetic-data-as-a-rosbag2)) |

The usual order is `bringup_start` (`sim=true`, `nav2=true`), `check_topics` until it is ok, then `nav2_eval`.
`nav2_eval` waits for Nav2 to accept goals; when it returns `nav2: "not_ready"`, call it again. Per place it
reports a `status` (`reached`, `off_goal`, `stuck`, `timeout`, `nav_failed`, `plan_failed`) and, when the robot
did not get there, the objects near where it stopped. Move them (`move_object`), run `compose_scene` (edits
do not rewrite `scene.usda`, and the robot layer uses it), `nav_map` and `ros2_package` again, restart with `bringup_stop` and `bringup_start`, and run `nav2_eval` again.

More arguments of `nav2_eval`:

- `reset_start=true` puts the robot back at its start (the pose in `robot.json`) before each goal. By default it drives on
  from where the last goal ended, so the result of one place depends on the one before; use `reset_start` to compare
  layouts. Only the start pose is possible. When the robot cannot be put back the result has `reset: "failed"`, when AMCL
  does not settle `localization: "not_converged"`, and the places left are in `not_run`.
- `record=true` records the run to `<scene>/nav2_eval/bag/` with rosbag2 (MCAP), replacing the last one: `/clock`, `/tf`,
  `/tf_static`, `/odom`, `/cmd_vel`, `/plan`, `/amcl_pose`, `/speed_limit`, `/map` and the scan, not the camera. Play it with
  `ros2 bag play <scene>/nav2_eval/bag`.
- `record_camera=true` records the camera's topics too (color, depth and their camera_info; the robot must be made with
  `add-robot --camera`). It records without `record` as well. 17.5 seconds at 640×480 and 5 Hz made 184 MiB, so use it for
  short runs.

`reset_start` works with Isaac Sim, where `ros_run.py` listens to `/reset_pose`, and not with `loopback:=true`. A package made
before this feature does not have it: run `ros2-pkg` again.

### Synthetic data as a rosbag2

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

- Play it with `ros2 bag play <scene>/sdg/bag --delay 3 --clock`. `--delay` gives the subscribers time to connect before the
  first frame.
- The frames are single pictures from different places, not a video. Each frame has one time stamp, `1/hz` seconds after the
  last (default 1 second).
- What was not rendered (left out of `annotators`) gets no topic and is listed in `off`. `missing` has the numbers of frames
  without a file. Frames whose camera looks straight down are left out and listed in `skipped`: which way is up in the picture is not defined.
- A new bag replaces the last one; when it fails, the last one stays. Running `sdg` again deletes the bag.
- Size: 10 frames of 1280×720 make 79 MiB.

### When a topic looks wrong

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

- `robot` is the robot's true place on the map, from the start pose and `/odom`, not the estimate of AMCL or SLAM:
  the map's value there (`map`), the share of hits the map does not explain (`scan_off_map`) and the share of rays that hit
  something (`scan_hit`).
- Rays that pass through something on the map are not a problem (under a table, through an open door). Neither are extra
  hits, up to half of them (closed doors, people, mirrors). With `optics:=true`, buildings seen through the glass can still
  give `scan_map_mismatch`.
- So an offset up to about 0.5 m or 20° can go unnoticed, and in a nearly square room even a turn of 90°. Be suspicious when
  `scan_off_map` is above 0.2, unless `scan_hit` is small. The limits were chosen on the map of one small room.
- `notes` says what was not checked and why, for example when the building has no `nav/map.yaml` or fewer than 20 rays hit.

More on the server and its tests: [ros2/README.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/ros2/README.md).

## 4. Make a world from a test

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
