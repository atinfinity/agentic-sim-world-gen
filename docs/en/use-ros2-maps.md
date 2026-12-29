# Maps and exports

Part of [Use with ROS 2](use-ros2.md). Make maps and worlds for other tools from the scene.

## A Gazebo world

`nav_map` (`agentic-sim-world-gen nav-map`) also writes `nav/world.sdf`, a world for Gazebo (Harmonic, SDFormat 1.11) made
from the same things as the map. It is for trying Nav2 on a machine without a GPU. It needs neither Isaac Sim nor `compose`.

```bash
uv run agentic-sim-world-gen nav-map <scene> --radius 0.22 --height 0.5
gz sim <scene>/nav/world.sdf
```

![Left: the 2D map. Right: world.sdf of the same scene from above, the boxes colored by the height of their tops](../images/ros2_gazebo.png)

The same restaurant as `nav/map.pgm` (left) and as `nav/world.sdf` from above (right). The colors are the heights of the tops.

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

## An Open-RMF building map

`rmf-map` writes the places, lanes, walls, automatic doors and elevators as an Open-RMF building map
(`<name>.building.yaml`). `rmf_building_map_tools` reads it as it is.

```bash
uv run agentic-sim-world-gen rmf-map <scene>       # after nav-map: <scene>/nav/<name>.building.yaml and rmf_map.png
uv run agentic-sim-world-gen rmf-map out/two_floors    # a folder with a building.json, after nav-map on each floor: a level per floor, elevators as lifts
ros2 run rmf_building_map_tools building_map_generator nav <name>.building.yaml nav_graphs   # nav_graphs/0.yaml: the navigation graph
```

![rmf_map.png of a restaurant: places as dots on the floor, joined by lanes](../images/ros2_rmf.png)

`rmf_map.png` of a restaurant: lanes (orange), places (purple dots), starts (blue circles) and the floor the robot's center can
reach (dark green).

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
  open when a robot comes near, so use `--no-doors` if you have no adapter. Elevators need an adapter too. Neither adapter is part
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

## Collision objects for MoveIt 2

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
- Drawers and doors that open are in the file shut. `moving` in the `<name>.json` next to it says which triangles move, about
  or along which axis, and how far.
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

## Make a SLAM map and score it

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

![slam_eval.png: the outlines of walls and furniture, black where found, red where missed, blue where not explored](../images/ros2_slam_eval.png)

Limits:

- With `slam:=true` the origin of `map` is the robot's start, not the scene's. The coordinates in `places.json` are not
  goals there as they are, the masks for keepout areas and speed limits are not started, and `nav2_eval` does not work
  (it waits for the pose from AMCL).
- slam_toolbox 2.8.5 (the Jazzy apt package) can lose the walls at the +x and +y ends of the map. They are then in
  `missing_objects`.
- `/odom` of Isaac Sim has no error (the launch argument `odom_drift` adds one). Scores are better than with the same settings on a real robot.

## Make a 3D map

For raised floors, stairs and outdoor sites, where a 2D map does not say how high things are, make a 3D map from the
shapes of the scene. It does not need Isaac Sim.

```bash
uv run agentic-sim-world-gen compose <scene>
uv run agentic-sim-world-gen map-3d <scene>       # --resolution (0.05 m), --closed-doors
```

Over MCP it is `nav_map` with `map_3d=true` (`--closed-doors` is only in the CLI).

![3D maps of a room with a raised floor and of an outdoor site; darker is higher](../images/ros2_map3d.png)

`map3d.bt` drawn from two scenes: a room with a raised floor and stairs (the walls in front are left out) and an outdoor site.
Darker is higher.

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
