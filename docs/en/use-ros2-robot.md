# Robot and package

Part of [Use with ROS 2](use-ros2.md). Place a robot in the scene and write a ROS 2 package for it.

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
- `--also=x,y,yaw_deg` puts another robot of the same model there (see
  [Several robots at once](use-ros2-experiments.md#several-robots-at-once)).
- `--camera` adds an RGB-D camera (see its [topics](use-ros2-launch.md#topics)).
- `--model nova_carter` puts Isaac Sim's Nova Carter there instead of the TurtleBot3 Burger. Its radius
  is 0.66 m (from `base_link` to the rear corners), but the check of the start and Nav2 use the body's rectangle
  (`footprint`: 0.14 m ahead, 0.607 m behind, 0.25 m to each side) instead of that circle. `add-robot` warns when
  `nav-map`'s radius is below half the width (0.25 m). With `--radius 0.66` the map calls places behind a 0.9 m opening
  unreachable although the robot fits through. Nav2 was checked with it only back and forth between two rooms with a
  0.9 m opening, not in a furnished room.
- `--model ridgeback_franka` puts a mobile base with an arm there (see [A robot with an arm](#a-robot-with-an-arm)).
- `--model iw_hub` puts an AGV there that drives under a cart and lifts it (see [An AGV that lifts carts](#an-agv-that-lifts-carts)).
- `ros2-pkg` writes `<scene>/ros2_pkg/<name>/` (replaced whole on every run). `--name` defaults to the scene
  folder's name, made a valid ROS 2 package name. `--maintainer "Name <email>"` sets `package.xml`'s maintainer
  (the default is a placeholder). It warns when `nav/` or `scene.usda` was made from an earlier version of the
  scene (for example `scene.usda` after an edit that was not composed again: run `compose`, then `nav-map` and
  `ros2-pkg`).

The package:

| File | What |
|---|---|
| `package.xml`, `CMakeLists.txt` | ament_cmake, data only |
| `launch/bringup.launch.py` | Isaac Sim, Nav2 and rviz2 ([arguments](use-ros2-launch.md)) |
| `launch/loopback_pose.py` | a small node that gives the start pose with `loopback:=true` (the launch starts it) |
| `maps/map.pgm`, `maps/map.yaml` | the map from `nav/` |
| `params/nav2_params.yaml` | Nav2 parameters of nav2_bringup (Jazzy) with the robot's radius (or its `footprint`), frames, scan topic and start pose. `default_server_timeout` is 200 ms instead of 20, so that a goal does not fail when a busy CPU answers late |
| `params/nav2_params_robot2.yaml` | Nav2 parameters of the second robot (only with `--also`; the same for a third and so on) |
| `params/fastdds.xml` | Fast DDS profile, used only with `loopback:=true` |
| `rviz/world.rviz` | map, TF, LaserScan, odometry, the Nav2 plan and the current goal |
| `isaac/ros_run.py` | the Isaac Sim side (a copy of `scripts/isaac/ros_run.py`) |
| `agentic_sim_world_gen.json` | where the package was made from |

The same steps are MCP tools of `agentic-sim-world-gen-mcp`: `nav_map`, `add_robot`, `ros2_package`.

## Your own robot from a URDF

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

## A robot with an arm

`--model ridgeback_franka` is a Clearpath Ridgeback, a mobile base, with a 7-axis Franka arm and its two-finger hand on top.

```bash
uv run agentic-sim-world-gen nav-map <scene> --radius 0.4
uv run agentic-sim-world-gen add-robot <scene> --model ridgeback_franka
uv run agentic-sim-world-gen ros2-pkg <scene>
```

![The base moves sideways, the arm reaches out, closes its fingers, swings to the side and goes back to its first pose](../images/ros2_arm.gif)

Here `/cmd_vel` moves the base sideways, `/joint_command` moves the arm and the fingers, and `/reset_pose` puts everything back.

- Move the arm with `/joint_command` (`sensor_msgs/JointState`). Only the joints in `name` move, to their `position` (rad, m for
  the fingers). The joints are `panda_joint1` to `panda_joint7` and the fingers `panda_finger_joint1` and `panda_finger_joint2`.
  With a `header.stamp` up to 1 s ahead of `/clock`, they get there at that time, at an even speed.

    ```bash
    ros2 topic pub --once /joint_command sensor_msgs/msg/JointState \
      "{name: [panda_joint2, panda_joint4, panda_joint6], position: [0.6, -1.9, 2.5]}"
    ```

- A command for one finger moves both (0.04 is open, 0 closed). A value beyond a joint's limit stops at the limit. An unknown name
  is ignored, with one warning. `velocity` and `effort` are not used.
- `/joint_states` (60 Hz) has the current angles. TF goes as far as the foot of the arm, `panda_link0`. For the links after it,
  give `/joint_states` to `robot_state_publisher`.
- `/reset_pose` puts the arm back into its first pose (folded, fingers open) together with the base. A node that keeps sending
  `/joint_command` moves it away again at once, so stop it first.
- The base does not roll on wheels: it slides on three joints between it and the floor (x, y, yaw). `/cmd_vel` takes `linear.y`
  (sideways), too. It stays at the height it was placed at, so use it on flat floors only: not on steps, ramps or rugs. `building`
  refuses it, as an elevator would not carry it.
- Its radius is 0.62 m, its height 1.35 m with the arm folded. The check of the start and Nav2 use the rectangle of the base
  (`footprint`: 0.466 m to the front and back, 0.397 m to each side). It is about 0.8 m wide, so it cannot reach many places in a
  room full of furniture.
- Nav2 drives it like a robot with two wheels and does not use the sideways motion. Nor does it know the pose of the arm. Only the
  folded arm stays within the rectangle, so fold it before driving.
- Speeding up to 0.5 m/s with the arm stretched out, it also moved sideways at up to 0.06 m/s.
- In the asset, the collision shapes of the arm's foot and the base overlap by 10 mm. That can make the robot drive off without a
  command, so `add-robot` turns off the contact between these two.

In Isaac Sim 6.1, Nav2 drove it through two rooms (9 x 4.5 m) joined by a 1.2 m opening and reached three places: the other room, the
desk and the shelf (once each). Several of these robots at once have not been checked.

To move the arm with MoveIt 2 and have it carry a box from a shelf to a desk, see
[Carry an object to another piece of furniture](use-ros2-experiments.md#carry-an-object-to-another-piece-of-furniture).

## An AGV that lifts carts

`--model iw_hub` is an Idealworks iw.hub, an AGV that drives under a cart, lifts it with its plate and carries it.

```bash
uv run agentic-sim-world-gen nav-map <scene> --radius 0.4
uv run agentic-sim-world-gen add-robot <scene> --model iw_hub
uv run agentic-sim-world-gen ros2-pkg <scene>
```

![The AGV lifts a cart, drives ahead, turns, sets the cart down and drives away](../images/ros2_lift.gif)

Here `/lift/command` lifts a cart of 50 kg, `/cmd_vel` carries it, and the AGV sets it down and leaves. The cart was made
separately; `add-robot` does not add one.

- Move the lift with `/lift/command` (`std_msgs/Float32`, the height in m). 0 is down and 0.04 the top; a value outside stops at
  the limit. It moves at 0.02 m/s, so the way up takes about 2 s. `/lift/position` (10 Hz) has the current height. `/reset_pose`
  lowers it.

    ```bash
    ros2 topic pub --once /lift/command std_msgs/msg/Float32 "{data: 0.04}"
    ```

- It can carry a cart that is one rigid body, has a free space below it higher than 0.23 m and wider than 0.66 m, and a flat
  underside lower than 0.267 m above the floor. A `fixed` object is not lifted.
- While the lift is up, what stands on it is left out of `/scan`, as a real AGV masks the legs of its cart. Only the rigid body
  that touches the plate is left out: legs or wheels that are bodies of their own stay in the scan.
- `base_link` is on the floor below the middle of the two drive wheels. The body is longer to the back, so the check of the start
  and Nav2 use its rectangle (`footprint`: 0.40 m ahead, 1.03 m behind, 0.33 m to each side). It is 0.23 m high.
- The asset has no LiDAR, so one is added 0.35 m ahead of `base_link` and 0.15 m up. Its place and range were chosen for this
  tool and are not the real robot's.
- Nav2 does not know the size of the cart on the lift. For a cart larger than the body, publish the cart's outline on
  `/local_costmap/footprint` and `/global_costmap/footprint` (`geometry_msgs/Polygon`), as
  [`cart_eval`](use-ros2-experiments.md#an-agv-carries-a-cart) does. Nav2 avoids the cart as an obstacle, so drive the last stretch under it with `/cmd_vel`.

In Isaac Sim 6.1, Nav2 drove it through the warehouse of `examples/warehouse_racks.json` (24 x 16 m). It reached two places at
the racks (`dock:racks.r2c2` and `dock:racks.r1c0`) but not the one at the pallets (`dock:pallets.r0c2`), where AMCL's position was
off by 0.3 to 0.5 m. `turtlebot3_burger` does not reach that place either, so this is not a matter of the robot. The cause is not
known.

The racks of this warehouse are `"fixed": true`. With loose racks, both runs that moved the lift or the wheels ended early because
the GPU physics stopped. All runs with fixed racks went through to the end.

## Limits of the robot's motion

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
