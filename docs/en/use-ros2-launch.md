# Build and launch

Part of [Use with ROS 2](use-ros2.md). [Write the package](use-ros2-robot.md) first.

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
| `slam` | `false` | [make the map](use-ros2-maps.md#make-a-slam-map-and-score-it) with slam_toolbox instead of AMCL (or, with `nav2:=false`, the static TF). Not together with `loopback:=true` |
| `rviz` | `false` | start rviz2 |
| `isaac_python` | none | the python of the venv with the pip package `isaacsim`. Needed by `sim:=true`; without it the launch ends with the reason |
| `scene_dir` | the scene's path when the package was made | the scene folder |
| `optics` | `false` | `true`: `/scan` passes through glass and is reflected by mirrors. Only with `sim:=true` (see [Try a LiDAR that is fooled by glass and mirrors](use-ros2-experiments.md#try-a-lidar-that-is-fooled-by-glass-and-mirrors)) |
| `glass_seen_deg` | `0` | with `optics:=true`, rays within this angle [deg] of the normal still see the glass |
| `door_range` | `3` | automatic doors open for a robot within this distance [m]; 0 leaves it to the door's sensor ([automatic doors](use-ros2-facility.md#automatic-doors)) |
| `simulation_interfaces` | `false` | `true`: offer the standard `simulation_interfaces` services. Only with `sim:=true` (see [Control it with the standard simulation_interfaces](use-ros2-tools.md#control-it-with-the-standard-simulation_interfaces)) |
| `cpu` | `false` | `true`: the physics runs on the CPU instead of the GPU. For a robot that pulls on doors and the like (see [Open a drawer or a door](use-ros2-experiments.md#open-a-drawer-or-a-door)). Things that deform, such as cloth, need the GPU |
| `people` | `0` | people walking about in the scene. Its spec needs `actors: true` (see [Nav2 among walking people](use-ros2-experiments.md#nav2-among-walking-people)) |
| `people_seed` | `0` | where the people start and go |
| `scan_drop` | `0` | share of the `/scan` rays that are lost, 0 to less than 1 (see [Nav2 with worse sensors](use-ros2-experiments.md#nav2-with-worse-sensors)) |
| `odom_drift` | `0` | share by which `/odom` and `/tf` are wrong over the way driven and turned, 0 to less than 1 |
| `sensor_seed` | `0` | which rays are lost and which way the odometry drifts |
| `seconds` | `0` | how long Isaac Sim runs (0: until stopped). When Isaac Sim ends (time is up, or it fails), the whole launch ends |
| `hang_seconds` | `300` | end when one update of Isaac Sim takes longer than this [s] (0: never) (see [When the physics stops](#when-the-physics-stops)) |

With `sim:=true` Isaac Sim gets a clean environment: no `ROS_DISTRO`, `AMENT_PREFIX_PATH` or `PYTHONPATH`,
`LD_LIBRARY_PATH` set to the bundled Jazzy libraries, `RMW_IMPLEMENTATION=rmw_fastrtps_cpp` and
`FASTDDS_BUILTIN_TRANSPORTS=UDPv4`. `ROS_DOMAIN_ID` is passed on. Set `FASTDDS_BUILTIN_TRANSPORTS=UDPv4` on the
ROS 2 side too, and pick a `ROS_DOMAIN_ID` no other ROS 2 on the network uses.

The first start compiles shaders and takes several minutes before the topics appear.

## When the physics stops

After some errors PhysX stops while Isaac Sim itself stays up, and the topics would be silent forever. `ros_run.py`
notices this and ends with exit code 3, which ends the launch. The reason is printed and is in the `error` of its JSON
result; the PhysX error is in the log above it. It ends when either

- Isaac Sim goes on updating but the sim time stands still for more than 300 updates and more than 5 seconds. A paused
  timeline does not count, a stopped one does. When it has already stopped in the first update, it ends at once.
- one update does not return within `hang_seconds`. The first update may compile shaders for minutes, so do not make this
  short. Loading the stage, before the simulation plays, is not watched.

We saw the first with 4 chairs placed inside each other, and the second with 8. Move objects that overlap apart.

## Nav2 without a simulator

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

## Topics

```mermaid
flowchart LR
  I["<b>Isaac Sim</b><br/>ros_run.py"]
  N["<b>Nav2</b><br/>AMCL, planner, controller"]
  R["rviz2, your nodes"]
  I -- "/scan /odom<br/>/tf /tf_static /clock" --> N
  N -- "/cmd_vel" --> I
  I -- "/camera/...<br/>(with --camera)" --> R
  R -- "goal" --> N
  classDef isaac fill:#76b9002e,stroke:#76b900
  class I isaac
```

| Topic | What |
|---|---|
| `/clock` | simulation time |
| `/odom`, `/tf` | 30 Hz, `odom` to `base_link` |
| `/tf_static` | `base_link` to `base_scan` |
| `/scan` | 5 Hz, 360 rays, 0.16 to 8.0 m (like the LDS-02). Raycasts against the colliders |
| `/cmd_vel` | input (Twist). The last command is kept until a new one arrives |
| `/joint_states`, `/joint_command` | only for [a robot with an arm](use-ros2-robot.md#a-robot-with-an-arm): the joint angles (60 Hz) and the input (both JointState) |
| `/lift/position`, `/lift/command` | only for [an AGV that lifts carts](use-ros2-robot.md#an-agv-that-lifts-carts): the height of the lift in m (10 Hz) and the input (both Float32) |
| `/people/poses` | with `people:=N`: where the people are (PoseArray, `map` frame, 10 Hz) |

These are the values of the TurtleBot3 Burger. Nova Carter scans at 10 Hz, 0.05 to 30 m, in the frame
`front_2d_lidar`; `ridgeback_franka` at 10 Hz, 0.06 to 10 m, in `front_laser`; `iw_hub` at 10 Hz, 0.1 to 20 m, in `base_scan`; a URDF robot uses the `lidar` of its spec. The rays follow only the yaw of the robot, so a tilted body does not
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

## In a container

`sim:=true` inside a container needs Vulkan: `--gpus all`, `NVIDIA_DRIVER_CAPABILITIES` with `graphics` (or
`all`) and the NVIDIA Vulkan ICD in the image (check with `vulkaninfo`). Mount the Isaac Sim venv and the scene at
the same paths as on the host (for example `-v $HOME:$HOME -e HOME=$HOME`), run as the host user, and use
`--net host`.
