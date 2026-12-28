# Doors, elevators and areas

Part of [Use with ROS 2](use-ros2.md). Move automatic doors and elevators from ROS 2, and tell Nav2 about keepout areas and speed limits.

## Automatic doors

An automatic door (an opening with `style: "auto_sliding"`) **opens by itself when a robot comes within about 3 m, and shuts
when it has left**. Nothing has to be called from ROS 2.

- The door opens when a person or an object is within its sensor (`sensor` of the opening, 1.0 m on both sides by default),
  and when a robot is within `door_range` (3 m by default) of the doorway. `door_range` is a launch argument and looks at robots
  only. The door also stays open for a robot that is near but does not go through.
- `door_range` is there because Nav2 cannot get through with the sensor alone. Nav2 marks obstacles within 2.5 m
  (`obstacle_max_range`), so it takes the shut door for a wall and stops for want of a path before the robot reaches the sensor.
  If you change `obstacle_max_range`, keep `door_range` above it.
- `door_range:=0` leaves the door to its sensor alone.
- Furniture within the sensor's reach keeps the door open.

To open and shut the doors from ROS 2, Isaac Sim offers these for every automatic door. `<id>` is the door's
prim name: the opening's id with symbols replaced by `_` (`entry-1` becomes `entry_1`). Give the
opening an ASCII id that starts with a letter: other ids get a name that starts with `_`, and `ros2 service list` hides those.

| Name | Type | What |
|---|---|---|
| `/doors/<id>/open` | service, `std_srvs/srv/SetBool` | `true` holds the door open, `false` holds it shut, whatever is near |
| `/doors/<id>/auto` | service, `std_srvs/srv/Trigger` | back to opening when something comes near, as at the start |
| `/doors/<id>/position` | topic, `std_msgs/msg/Float32` | 10 Hz in simulation time: 0 is shut, 1 is fully open. Of the two panels, the one that is open less |

![A TurtleBot3 drives to an automatic door that shuts in front of it, waits there and drives through when it opens](../images/ros2_door.gif)

In the video a test scenario shuts the door in front of the robot and opens it again after about 10 s
([ros2/examples/scenario_execution](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/ros2/examples/scenario_execution/README.md)).
The graphs show how far the door is open (`position`, left) and the distance from the robot to the door (right).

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

## Take an elevator to another floor

Stack finished scenes as floors and join them with an elevator. A robot that drives with Nav2 can call the car, ride it and go
to a place on another floor. The example is `examples/two_floors/`.

![The building cut open and a camera at the elevator: a TurtleBot3 gets into the car on F1, gets out on F2, drives to its goal and comes back](../images/ros2_elevator.gif)

The way from F1 to F2 and back, at 4x speed. Left: the building cut open (the wall in front is hidden). Right: a camera at the
elevator.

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
goal. Its exit code is 0 when it got there. To drive many trips and see how many arrive and how long they take, use
[`nav2_floors_eval`](use-ros2-experiments.md#trips-between-the-floors-of-a-building).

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

## Keepout areas and speed limits

When the scene has areas the robot must stay out of, or must drive slowly in, `nav-map` writes masks for Nav2's costmap
filters to `nav/` and `ros2-pkg` puts them in the launch. A scene with neither stays as it was.

- Keepout: the `areas` of an outdoor room where no objects are placed (`road`, `water`, and any with `keep_clear: true`),
  except a `crosswalk`, so that the robot can cross from one sidewalk to the other.
- Speed limit: give a `speed_limit` (m/s, above 0 and up to 1.0) to `zones` of a floor plan or `areas` of an outdoor room.
  Where they overlap, the lowest counts. Keep it at or below the robot's top speed (TurtleBot3 Burger 0.22 m/s,
  Nova Carter 0.5 m/s; `ros2-pkg` warns otherwise), and at 0.1 or more: the parameters take less than 0.5 m in 10 s as being stuck, so 0.05 m/s or less does not work.
- The map of an indoor room ends at its walls, so the areas around the building (`site`) are not used.

![The map in rviz2: the blue-violet band at the top has a speed limit, the upright pink band is a keepout area, and the green path goes around the pink band](../images/ros2_masks.png)

The masks in rviz2: a speed limit of 0.1 m/s (blue-violet) and a keepout area (pink). The path (green) goes around the keepout area.
The rviz2 config of the package does not show the masks: add `/keepout_filter_mask` and `/speed_filter_mask` as Map displays.

| File | What |
|---|---|
| `nav/keepout_mask.pgm`, `.yaml` | same size, origin and resolution as the map: 0 in a keepout area, 254 elsewhere |
| `nav/speed_mask.pgm`, `.yaml` | `mode: raw`; 100 times the speed limit (10 for 0.1 m/s), 0 for no limit |

- With `nav2:=true` the launch starts a `map_server` and a `costmap_filter_info_server` per mask.
- A keepout area is inflated in the costmaps like a wall, so paths keep away from its edge. The current speed limit is on
  `/speed_limit`.
- `nav-map` warns when a start or goal is in a keepout area: Nav2 does not drive there.
- After changing the areas of the scene, run `nav-map` and `ros2-pkg` again and rebuild.
