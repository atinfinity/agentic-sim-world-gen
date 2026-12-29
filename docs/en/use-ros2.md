# Use with ROS 2

Preview (experimental)

Put a robot (TurtleBot3 Burger, Nova Carter, Ridgeback Franka with its arm, the cart-lifting iw.hub, or your own URDF) into a finished scene, write a ROS 2 Jazzy package for it (launch, map, Nav2
parameters, rviz config) and drive it in Isaac Sim with Nav2. A second MCP server on the ROS 2 side starts the
package, checks its topics and sends the scene's places to Nav2 as goals. Nav2 also runs [without a simulator](use-ros2-launch.md#nav2-without-a-simulator).

What you need:

- A scene made with agentic-sim-world-gen and composed (`scene.usda`)
- Isaac Sim 6.1 installed with pip (it bundles the ROS 2 Jazzy bridge libraries). Not needed for `loopback:=true`
- ROS 2 Jazzy (Ubuntu 24.04) with `nav2_bringup` and `rviz2`, on the same machine or in a container


## How it fits together

```mermaid
flowchart LR
  S["<b>Scene</b><br/>scene.usda"]
  subgraph F["Write files"]
    direction TB
    N["<b>nav-map</b><br/>map, named places"] --> A["<b>add-robot</b><br/>places the robot"] --> P["<b>ros2-pkg</b><br/>ROS 2 package"]
  end
  subgraph X["Run with ros2 launch"]
    direction TB
    I["<b>Isaac Sim</b><br/>physics, sensors"]
    V["<b>Nav2 + rviz2</b>"]
    I -- "/scan /odom<br/>/tf /clock" --> V
    V -- "/cmd_vel" --> I
  end
  M["<b>ROS 2 side MCP server</b><br/>start, check, evaluate"]
  S --> F --> X
  M -.-> X
  classDef repo fill:#536dfe2e,stroke:#536dfe
  classDef isaac fill:#76b9002e,stroke:#76b900
  class N,A,P,M repo
  class I isaac
```

Writing the files needs neither Isaac Sim nor ROS 2 (only the first conversion of your own URDF needs Isaac Sim's Python).

## Quick start

```bash
# write the files
uv run agentic-sim-world-gen nav-map <scene>
uv run agentic-sim-world-gen add-robot <scene>
uv run agentic-sim-world-gen ros2-pkg <scene>

# build and start with ROS 2
source /opt/ros/jazzy/setup.bash
colcon build --base-paths <scene>/ros2_pkg
source install/setup.bash
ros2 launch <name> bringup.launch.py isaac_python:=<isaac venv>/bin/python rviz:=true
```

Then give a goal in rviz2 and the robot drives there. For the environment variables on the ROS 2 side
(`FASTDDS_BUILTIN_TRANSPORTS`, `ROS_DOMAIN_ID`) see [Build and launch](use-ros2-launch.md). `<name>` is by default the
name of the scene folder, made fit for a ROS 2 package name. Without a GPU or Isaac Sim, make the last line
`ros2 launch <name> bringup.launch.py loopback:=true rviz:=true`
([needs `ros-jazzy-nav2-loopback-sim`](use-ros2-launch.md#nav2-without-a-simulator)).

![rviz2 seen from above: on the grey map a green path leads to the goal](../images/ros2_masks.png)

What rviz2 shows: the map (grey), `/scan` (red dots), and Nav2's path (green). The pink arrow is a goal sent by the MCP
server's `nav2_eval`; a goal given in rviz2 has none. The bands, a speed limit (blue-violet) and a
[keepout area](use-ros2-facility.md#keepout-areas-and-speed-limits) (pink), are displays of the masks added by hand.

## Pages

| Page | What is in it |
|---|---|
| [Robot and package](use-ros2-robot.md) | place a robot and write the package, [your own robot from a URDF](use-ros2-robot.md#your-own-robot-from-a-urdf), [limits of the robot's motion](use-ros2-robot.md#limits-of-the-robots-motion) |
| [Build and launch](use-ros2-launch.md) | launch arguments, [when the physics stops](use-ros2-launch.md#when-the-physics-stops), [Nav2 without a simulator](use-ros2-launch.md#nav2-without-a-simulator), [topics](use-ros2-launch.md#topics), [containers](use-ros2-launch.md#in-a-container) |
| [Doors, elevators and areas](use-ros2-facility.md) | [automatic doors](use-ros2-facility.md#automatic-doors), [elevators](use-ros2-facility.md#take-an-elevator-to-another-floor), [keepout areas and speed limits](use-ros2-facility.md#keepout-areas-and-speed-limits) |
| [Maps and exports](use-ros2-maps.md) | [Gazebo](use-ros2-maps.md#a-gazebo-world), [Open-RMF](use-ros2-maps.md#an-open-rmf-building-map), [MoveIt 2](use-ros2-maps.md#collision-objects-for-moveit-2), [scoring a SLAM map](use-ros2-maps.md#make-a-slam-map-and-score-it), [3D map](use-ros2-maps.md#make-a-3d-map) |
| [Driving experiments](use-ros2-experiments.md) | [glass and mirrors](use-ros2-experiments.md#try-a-lidar-that-is-fooled-by-glass-and-mirrors), [rugs and cables](use-ros2-experiments.md#can-it-get-over-a-rug-or-a-cable), [several robots](use-ros2-experiments.md#several-robots-at-once), [trips between floors](use-ros2-experiments.md#trips-between-the-floors-of-a-building), [an arm that carries things](use-ros2-experiments.md#carry-an-object-to-another-piece-of-furniture), [drawers and doors](use-ros2-experiments.md#open-a-drawer-or-a-door), [an object in a refrigerator](use-ros2-experiments.md#take-an-object-out-of-a-refrigerator), [clearing a table](use-ros2-experiments.md#clear-a-table), [walking people](use-ros2-experiments.md#nav2-among-walking-people), [moved furniture](use-ros2-experiments.md#nav2-with-an-old-map-after-furniture-has-moved), [instructions in words](use-ros2-experiments.md#score-an-agent-that-follows-instructions-in-words), [scenes in which Nav2 fails](use-ros2-experiments.md#find-a-small-scene-in-which-nav2-fails-and-keep-it-as-a-test) |
| [MCP server and tests](use-ros2-tools.md) | [the ROS 2 side MCP server](use-ros2-tools.md#the-ros-2-side-mcp-server), [synthetic data as a rosbag2](use-ros2-tools.md#synthetic-data-as-a-rosbag2), [when a topic looks wrong](use-ros2-tools.md#when-a-topic-looks-wrong), [a world from a test](use-ros2-tools.md#make-a-world-from-a-test), [the standard simulation_interfaces](use-ros2-tools.md#control-it-with-the-standard-simulation_interfaces) |

Where the things in the pictures and videos of these pages come from: [LICENSES.md](../images/ros2_LICENSES.md).
