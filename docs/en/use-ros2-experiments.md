# Driving experiments

Part of [Use with ROS 2](use-ros2.md). Try what the robot does near glass and mirrors, on rugs and cables, next to other robots, between floors, with an arm that carries things, among walking people, and after furniture has moved, score agents that follow instructions in words, and search for scenes in which Nav2 fails.

## Try a LiDAR that is fooled by glass and mirrors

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

![Three cases side by side: the robots of A and C go around through the gap and arrive, the robot of B runs into the glass and stops](../images/ros2_glass.gif)

The three cases side by side, at 2x speed. A: default, B: `optics:=true`, C: `optics:=true` with the keepout mask. Top: a camera
above the room. Bottom: the points of `/scan` (red) and the way driven (green). The upright line is the glass, the purple line the
mirror; the red points below the purple line are mirror images. The video was taken in separate runs, so its
times differ a little from the table.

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

## Can it get over a rug or a cable?

`scripts/isaac/traverse.py` drives the robot of `ros/robot.usda` (from `add-robot`) straight over edges, cables and other
things, and prints a table of what it got over. It does not use the scene: the obstacles are made on the spot. Run it
with Isaac Sim's Python (`<venv>`).

```bash
<venv>/bin/python scripts/isaac/traverse.py <scene>/ros/robot.usda \
    --lanes rug:6 rug:10@45 cable:6 usd:cord/model.usdc --speeds 0.2 0.47 --out traverse.json
```

![A TurtleBot3 and a Nova Carter drive at rug edges and cables and get over them or stop](../images/ros2_rug_cable.gif)

One run each at 0.2 m/s, shown at 2x speed. The TurtleBot3 gets over a 6 mm edge and stops at a 10 mm edge and a 9 mm cable. Nova
Carter gets over a 20 mm edge and a 25 mm cable. The TurtleBot3 got over the 6 mm cable in this run, but only in 14 of 20.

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

### Soft rugs and toys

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

### What these results do not tell

- The friction coefficients were not measured on real floors or rugs. Check on the real robot near the limits (6 to 9 mm
  for the TurtleBot3, 30 to 45 mm for Nova Carter).
- The TurtleBot3's results depend on where the center of mass of its body is, which was not measured on a real robot. With
  it 4 cm further back and 7 cm up, it got over the 6 mm edge in 3 of 10 runs and over the 5 mm cable in none, at 0.2 m/s
  (10 of 10 for both with the asset's value).
- `rug:<mm>` is a hard plate: no pile that gives way, no edge that curls up. Cables or clothes winding around an axle are
  not simulated.

## Several robots at once

Put several robots of the same model in one scene and let each drive with its own Nav2 to its own goal, all at the same time.

```bash
uv run agentic-sim-world-gen add-robot <scene> --pose=1.15,1.25,0 --also=5.95,1.25,180   # repeat --also for a 3rd and 4th
uv run agentic-sim-world-gen ros2-pkg <scene>                                           # then colcon build
ros2 run agentic_sim_world_gen_ros nav2_robots_eval <scene> --isaac-python <venv>/bin/python --goals dock:t1,dock:t2 --goals robot2,robot1 --repeat 4
```

![Two TurtleBot3 pass each other in a 1.2 m wide corridor, each keeping to one side](../images/ros2_two_robots.gif)

Two robots change places (2x speed, from above). Blue circle: `robot1`. Red circle: `robot2`.

- The first robot has the same names as a single one; the table calls it `robot1`. The others are `robot2`, `robot3` and so on,
  with their names in a namespace: `/robot2/scan`, `/robot2/odom`, `/robot2/cmd_vel`, `/robot2/reset_pose`, tf on `/robot2/tf`
  and `/robot2/tf_static`, Nav2 at `/robot2/navigate_to_pose`. The frame names are the same for all robots (`map`, `odom`,
  `base_link`); the tf topics differ. There is one `/clock`.
- The pose of `--also` is checked like the first one. It is also refused less than 0.05 m from another robot (`--force` puts the
  robot there anyway).
- There is one Isaac Sim, and `bringup.launch.py` starts the Nav2 of the other robots too (parameters:
  `params/nav2_params_robot2.yaml`).
- To send a goal by hand: `ros2 action send_goal /robot2/navigate_to_pose nav2_msgs/action/NavigateToPose ...`

Each `--goals` of `nav2_robots_eval` is one case: one goal per robot from `robot1` on, separated by commas. A goal is the id of a
place in `places.json` or the name of a robot, which means that robot's start pose. `robot2,robot1` makes the two change places,
so they meet on the way. For each case all robots go back to their start poses and then drive at the same time. The result is
`<scene>/nav2_eval/robots.json`. The table has a row per robot: `gap` is the smallest gap to another robot during the case,
`freezes` how often the robot stood still for 3 s on the way.

Results with Isaac Sim 6.1.0 and TurtleBot3 Burgers (the corridor is 2.6 m long and joins two rooms):

| scene | goals | robots | all arrived | smallest `gap` [m] |
|---|---|---|---|---|
| corridor, 0.8 m wide | change places | 2 | 0/5 | 0.15 |
| corridor, 1.2 m wide | change places | 2 | 9/10 | -0.01 |
| `small_restaurant` | change places | 2 | 5/5 | 0.01 |
| `small_restaurant` | apart (`dock:t1` and the first robot's start) | 2 | 4/4 | 1.81 |
| `small_restaurant` | apart, then change places (once each) | 3 | 2/2 | 0.12 |

What to know when you read the numbers:

- **Robots that meet in a narrow place may both stop, and neither gives way.** Nav2 does not know where the other one is going; it
  only avoids it as an obstacle in `/scan`. In the 0.8 m corridor both were `stuck` in all five runs.
- `gap` takes each robot as a circle of `robot_radius`. For a round robot, about 0 means they almost touched. For one that is not
  round, such as Nova Carter, it can be negative without a touch. The LiDAR of the TurtleBot3 Burger returns nothing closer than
  0.16 m, so a robot close enough to touch disappears from `/scan`.
- In `small_restaurant`, the second robot was `stuck` in all five runs to `room` or `dock:t4`. A single robot from the same start
  did not arrive in 6 of 9 runs either, so this does not show that the other robot was the cause.
- The simulation ran at 1.0 times real time with one and two robots (it never runs faster) and at 0.93 with three. GPU memory was
  about 4.2 GB with one, two and three robots (RTX 2080 Ti).

Not included:

- Robots of different models.
- Deciding which robot goes where (Open-RMF), and the fleet, door and lift adapters for it.
- The camera, rviz2, rosbag recording, `nav2_eval` and `check_topics` cover the first robot only. With `slam:=true` and
  `loopback:=true` only the first robot runs. A building of joined floors refuses a floor with more than one robot.

## Trips between the floors of a building

In a [building joined by an elevator](use-ros2-facility.md#take-an-elevator-to-another-floor), `nav2_floors_eval` drives from
floor to floor, one trip after the other, and prints how many arrived, how long each stage took and in which stage a trip failed.

![A three-floor building cut open and cameras at the elevator: a TurtleBot3 goes from F1 to F3 and back](../images/ros2_floors.gif)

The video runs at 4x speed. The yellow text at the top left is the current stage.

Finish the building up to colcon build as in [the elevator steps](use-ros2-facility.md#take-an-elevator-to-another-floor). For
the three-floor example `examples/three_floors/`, replace `two_floors` with `three_floors` in those steps and loop over all floors:
`for f in f1 f2 f3`. Pass the building as an absolute path (run these from the root of the repository):

```bash
ros2 run agentic_sim_world_gen_ros nav2_floors_eval "$PWD/out/three_floors" --isaac-python <venv>/bin/python --repeat 2
ros2 run agentic_sim_world_gen_ros nav2_floors_eval "$PWD/out/three_floors" --isaac-python <venv>/bin/python --goals F3:dock_cabinet,F1:dock_shelf
```

- It goes to each `floor:place` of `--goals` in turn. A trip starts where the one before ended. The names of the places are those of
  the floor's `nav/places.json`.
- Without `--goals` the trips go once from every floor to every other one (six trips for three floors), to the first object of each
  floor (`dock_…`).
- A trip is the package's own `go_to_floor.py`. `go_to_floor.py --json <file>` alone also writes the stages and their times.
- Whether the robot arrived is checked with its true position in the simulator: more than 0.35 m from the goal is `off_goal`.
- A trip that is not over after 900 s of sim time is stopped and counts as failed.
- After a trip that did not arrive, the robot goes back to its start pose and the next trip starts there. The pairs of floors that
  this leaves out are listed below the table. If the robot cannot be put back, the rest is `not run` and the exit code is 1.
- When the simulator or Nav2 ends, that is an error (exit code 1), not a failed trip.
- The exit code is 0 when all trips were driven, also with failed ones among them.

The result is `<building>/nav2_eval/floors.json`. The command prints a row per trip, and the arrivals and the median time per pair of
floors.

| Stage | What happens |
|---|---|
| `to_elevator` | drives to the elevator door |
| `call` | calls the car and waits for the door to open |
| `get_in` | drives into the car |
| `ride` | asks for the floor and waits until the door opens there |
| `map` | switches the map |
| `get_out` | from the start of the drive to the goal until it has left the car |
| `to_goal` | from there to the goal |

A trip that fails before its first stage says `start`.

Results with Isaac Sim 6.1.0, a TurtleBot3 Burger and the three-floor example with `--repeat 4`. All 24 trips arrived:

| From | To | Arrived | Median time [sim s] |
|---|---|---|---|
| F1 | F2 | 4/4 | 76 |
| F1 | F3 | 4/4 | 77 |
| F2 | F1 | 4/4 | 85 |
| F2 | F3 | 4/4 | 91 |
| F3 | F1 | 4/4 | 85 |
| F3 | F2 | 4/4 | 95 |

- The median of each stage: `to_elevator` 37 s, `get_in` 14 s, `ride` 7 s, `get_out` 4 s, `to_goal` 28 s. `call` and `map` took 1 s or
  less (the car is still on the floor where the trip before left it).
- The robot stopped at most 0.28 m from the goal, and its localization error was at most 0.16 m.
- Floors with a lot of furniture and buildings with more than one elevator were not tried. Several robots and the keepout and speed
  masks of the floors are not supported.

## Carry an object to another piece of furniture

A [robot with an arm](use-ros2-robot.md#a-robot-with-an-arm) takes a box from a shelf, drives to a desk and puts it down there.
`carry_eval` does this again and again and prints how often it worked and in which stage it failed. Nav2 plans the base and
MoveIt 2 the arm.

![The arm takes a box from a shelf, and the robot drives to the desk in the next room and puts it down](../images/ros2_carry.gif)

The video runs at 2x speed: from above, and below it the shelf (left) and the desk (right). The orange box is the one it carries.

1. Install MoveIt 2 (it is not a dependency of `agentic_sim_world_gen_ros`).

    ```bash
    sudo apt install ros-jazzy-moveit ros-jazzy-moveit-resources-panda-moveit-config
    ```

2. Let the shelf and the desk collide as the shape that is seen: `set_collider(scene, "shelf", "mesh")` over MCP, and the same for
   `"desk"`. With the box they have at first, nothing can stand inside the shelf.
3. Run `compose`, `nav-map --radius 0.4`, `add-robot --model ridgeback_franka`, `ros2-pkg`, `moveit-scene` and colcon build.
4. Run it in a terminal that has sourced the built package.

    ```bash
    ros2 run agentic_sim_world_gen_ros carry_eval <scene> --isaac-python <venv>/bin/python --from shelf --to desk --runs 10
    ```

A run has four stages:

| Stage | What happens |
|---|---|
| `drive there` | drives to the first piece of furniture |
| `take` | grasps the box and pulls it back over the base |
| `drive on` | drives to the second piece |
| `put` | puts the box down upright, lets go and pulls the arm back |

- The box is 5 x 5 x 12 cm. Its place on the furniture comes from the shapes that `moveit-scene` wrote: a level surface 0.5 to 1.1 m
  high with 0.25 m free above it and 0.11 m to each side (plus `--spread` where it is taken), and no door, divider or object in front.
  If there is none, the command says so before anything drives.
- Each run moves the box by up to `--spread` (default 0.05 m) and turns it by up to `--turn` (default 10°). The same `--seed` gives the
  same places.
- A run counts as carried when the box ends within 5 cm of its planned place and stands, tilted by at most 10°.
- After a failed run the robot goes back to its start, folds the arm and goes on. When Isaac Sim, Nav2 or MoveIt ends, that is an
  error, not a failed run.
- The result is `<scene>/nav2_eval/carry.json`, the log of MoveIt `nav2_eval/move_group.log`.

**Where the box and the robot are comes from the simulator.** No camera looks for the box, and there is only one grip force and one
friction, so this does not predict the success rate of a real robot.

Results from a shelf to a desk in the next room (two rooms, 9 x 4.5 m, joined by a 1.2 m opening; Isaac Sim 6.1.0, `--runs 10 --seed 1`,
sim time):

| Carried | Distance from the planned place | Tilt | Time per run |
|---|---|---|---|
| 10/10 | 0 to 1.5 cm | 0° | 63 to 91 s (median 86 s) |

Other pairs of furniture were not tried.

## Open a drawer or a door

A [robot with an arm](use-ros2-robot.md#a-robot-with-an-arm) drives to a piece of furniture, takes a handle and opens a drawer or a
door. `open_eval` does this again and again and prints how often it worked, how far the part opened and in which stage it failed.

![The arm pulls out a drawer of a chest and opens the door of a wardrobe](../images/ros2_open.gif)

The video runs at 2x speed: the drawer above, the door below.

1. Put furniture whose parts move into the scene: one with a number of `moving_parts` in the search results, such as the shelves and
   chests of ArtVIP (`AGENTIC_SIM_WORLD_GEN_SOURCES=+artvip`).
2. Install MoveIt 2 (step 1 of [Carry an object to another piece of furniture](#carry-an-object-to-another-piece-of-furniture)).
   `set_collider` is not needed.
3. Run `compose`, `nav-map --radius 0.4`, `add-robot --model ridgeback_franka`, `ros2-pkg`, `moveit-scene` and colcon build.
4. Run it in a terminal that has sourced the built package. Without `--part` it takes a drawer that the arm can reach, or else a door.

    ```bash
    ros2 run agentic_sim_world_gen_ros open_eval <scene> --isaac-python <venv>/bin/python --object chest --runs 10
    ros2 run agentic_sim_world_gen_ros open_eval <scene> --isaac-python <venv>/bin/python --object wardrobe --part E_door02_13 --runs 10
    ```

A run has four stages:

| Stage | What happens |
|---|---|
| `drive` | drives to the furniture |
| `take` | takes the handle |
| `pull` | pulls a drawer straight out, a door around its hinge |
| `let go` | lets go and pulls the arm back |

- The names of the parts are under `moving` in `moveit/<scene name>.json`. With a wrong name the command lists them and ends.
- `--by` is how far to open it (default: 0.25 m for a drawer, 60° for a door, or as far as the part goes). Its unit depends on the
  part, so give it together with `--part`: at least 0.05 m for a drawer, 10° for a door. A run counts as opened when the part stands
  at least 80% of that open after the arm has gone back.
- The handle is found from the shape: something that sticks out in front and fits between the fingers (8 cm). If there is none, the
  command says so before anything drives.
- Each run starts with the part shut and the robot at its start. The place where the base stops is moved by up to `--spread` (default
  0.03 m) and turned by up to `--turn` (default 3°). The same `--seed` gives the same places.
- The result is `<scene>/nav2_eval/open.json`, the log of MoveIt `nav2_eval/move_group.log`.

**Where the handle, the part and the robot are comes from the scene and the simulator.** No camera looks for the handle. The door
weighs what the data of the furniture says, and its hinge resists with 0.1 N·m·s/deg (the arm can hardly move it with the 10 of the
original data), so this does not predict the success rate of a real robot. Doors with level hinges, such as an oven's, cannot be opened.

**The physics runs on the CPU** (`open_eval` launches with `cpu:=true`). In 8 runs each of opening the same door by 60°, 1 worked on
the GPU and 8 on the CPU (Isaac Sim 6.1.0, RTX 2080 Ti). On the GPU three things happened: a door that had been shut went back to where
it was open before, the handle slipped out of the fingers, and the physics stopped with `PhysX Internal CUDA error`. The cause is not
known.

Results with a chest and a wardrobe of ArtVIP in a room of 4.6 x 4.0 m (Isaac Sim 6.1.0, `--runs 10`, sim time):

| Part | Goal | Opened | How far | Time per run |
|---|---|---|---|---|
| Drawer of the chest | 0.25 m | 10/10 | 0.248 to 0.254 m | 30 to 47 s |
| Door of the wardrobe | 60° | 9/10 | 58.9 to 61.0° (the 9 that worked) | 42 to 53 s |

In the run that failed, the arm opened the door to 60.2°, but it fell back to 29.7° while the hand let go and the arm went back. A
later run that failed in the same way was filmed: the arm pushed the edge of the door while it folded. Now the way back is planned again
after the hand lets go, 3 cm clear of the door where it really stands (the table was measured before that change).
Robots and packages from older versions do not work with it: run `add-robot` and `ros2-pkg` again. Other furniture was
not tried.

## Take an object out of a refrigerator

A [robot with an arm](use-ros2-robot.md#a-robot-with-an-arm) opens the door of a refrigerator, takes a box out and puts it on a table:
the two above (`open_eval` and `carry_eval`) in one go. `fetch_eval` does this again and again and prints how often it worked and in
which stage it failed.

![The arm opens the door of a refrigerator, takes out a box and puts it on a table](../images/ros2_fetch.gif)

The video runs at 4x speed.

1. Put a refrigerator whose door moves and a table into the scene. ArtVIP has refrigerators
   (`AGENTIC_SIM_WORLD_GEN_SOURCES=artvip`). Other furniture will do too if it has a door with upright hinges and a handle, and a
   shelf behind it with room for the box. If the box goes into furniture such as a shelf, use `set_collider(…, "mesh")` on that
   furniture before `compose`.
2. Install MoveIt 2 (step 1 of [Carry an object to another piece of furniture](#carry-an-object-to-another-piece-of-furniture)).
3. Run `compose`, `nav-map --radius 0.6`, `add-robot --model ridgeback_franka`, `ros2-pkg`, `moveit-scene` and colcon build.
4. Run it in a terminal that has sourced the built package. The tool puts the box there; do not add one to the scene.

    ```bash
    ros2 run agentic_sim_world_gen_ros fetch_eval <scene> --isaac-python <venv>/bin/python --from fridge --to table --runs 10
    ```

A run has four stages:

| Stage | What happens |
|---|---|
| `open` | drives to the door, takes the handle, opens it and lets go |
| `take` | goes past the open door, reaches inside and takes the box out |
| `drive` | drives to the table |
| `put` | puts the box down |

- `--door` names the door (default: one that the arm can use). `--by` is how far to open it (default 85°; at 60° the door was in the
  way of the arm and there was no place for the box).
- While the arm is inside, the door in MoveIt's planning scene is as far open as it really is.
- Each run starts with the door shut. The box is moved to the side by up to `--spread` (default 0.03 m) and turned by up to `--turn`
  (default 10°). The same `--seed` gives the same places.
- A run counts when the box ends within 5 cm of its place on the table, tilted by no more than 10°. The result is
  `<scene>/nav2_eval/fetch.json`.

**Nav2 does not know that the door is open.** The LiDAR, 0.24 m above the floor, does not see a door higher up. So the base goes to and
from the place where it takes the box on a straight line that is checked against the door (at the angle where it really stands). To the
table it drives with Nav2 as usual: with a table right beside the door, that path may hit the open door. **Where the box, the door and
the robot are comes from the simulator.** No camera looks for the box. The physics runs on the CPU, as for `open_eval`.

**The friction of the fingers is 1.0** (set by `add-robot --model ridgeback_franka`; real finger tips are of rubber, and this is a
common value for rubber, not a measured one). With the 0.5 that is the default in Isaac Sim, the handle slipped out of the fingers
during the pull: in 2 of 3 runs the hand came off, at 48° and at 62°. A `ros/robot.usda` from an older version does not have it: run
`add-robot` again with the same options.

Results from a refrigerator to a table of ArtVIP in a room of 5.6 x 4.8 m (Isaac Sim 6.1.0, `--runs 10`, sim time): 9 of 10 runs
worked. A run took 136 to 150 s (median 142 s). The box ended 0.3 to 8.5 mm off its place. In the 9 runs that worked, the door stayed
82 to 84° open to the end.

| Stage | Failed | Time (median) |
|---|---|---|
| `open` | 1 | 53 s |
| `take` | 0 | 41 s |
| `drive` | 0 | 30 s |
| `put` | 0 | 18 s |

In the run that failed, the door stopped at 64° during the pull. It stops like this when the handle slips out of the fingers, but the
cause in this run was not looked into. Other refrigerators were not tried.

## Clear a table

A [robot with an arm](use-ros2-robot.md#a-robot-with-an-arm) takes several different things from a table, one by one, and puts each on
its own piece of furniture. `tidy_eval` does this again and again and prints, **for each thing**, how often it ended in the right place.

![The arm takes the things from a table one by one and puts them on a shelf and a desk](../images/ros2_tidy.gif)

The video runs at 20x speed. The first three things go to the shelf at the back, the other three to the desk on the right.

```bash
ros2 run agentic_sim_world_gen_ros tidy_eval <scene> --isaac-python <venv>/bin/python --from table \
  --thing sugar_box=shelf --thing soup_can=shelf --thing mustard_bottle=desk --rounds 5
```

Prepare the scene as in [Carry an object to another piece of furniture](#carry-an-object-to-another-piece-of-furniture). If a robot or a
package that you made earlier is too old, it stops and prints the command that makes it again. The tool puts the things there; do not add
them to the scene.

The shapes and masses are those of everyday things of the YCB set (scans of real things, in the assets of Isaac Sim). These six work:

| Name | Thing | Depth x width x height [cm] | Mass |
|---|---|---|---|
| `sugar_box` | box of sugar | 9.3 x 4.5 x 17.6 | 0.51 kg |
| `soup_can` | can of soup | 6.8 x 6.8 x 10.2 | 0.35 kg |
| `mustard_bottle` | bottle of mustard | 9.6 x 5.8 x 19.1 | 0.60 kg |
| `pudding_box` | box of pudding | 11.4 x 3.9 x 9.0 | 0.19 kg |
| `gelatin_box` | box of gelatin | 8.9 x 3.0 x 7.3 | 0.10 kg |
| `potted_meat_can` | can of meat | 10.2 x 5.8 x 8.4 | 0.37 kg |

- The hand comes level from the front and closes on the thin side. So a thing may be at most 7 cm wide, 12 cm deep and 1 kg, and must be
  6 to 20 cm high. Ask for the cracker box, the tuna can, the mug or the bowl, and it refuses and prints the size.
- The things stand in a row, their places at least 25 cm apart sideways. Each round has another order; each thing is moved by up to
  `--spread` (default and limit 0.03 m) and turned by up to `--turn` (default 10°). The same `--seed` gives the same rows. Where they are
  put down, the places are 25 cm apart as well. If there is no room for all of them, it says how many fit and stops before the simulator starts.
- A thing counts as placed when it stands within 5 cm of its place, tilted by no more than 10°. It is looked at again each time another
  thing has been put down; if it has moved or fallen by then, it counts as failed (`later`).
- The things are taken in the order of the command line. One that is knocked over on the table before its turn counts as failed itself
  (in `take`).
- After a failure the robot goes back to its start, and the thing is moved to where it should have gone, out of the way of the next one.
  So is a thing that failed in `later`.
- The result is `<scene>/nav2_eval/tidy.json`: `things` has `tried` and `placed` for each thing, `runs` the stages and times of each run.

**The physics runs on the CPU** (`tidy_eval` starts it with `cpu:=true`). On the GPU, a desk that can move rocked by a few mm with the
three things on it, no robot near, and the mustard bottle fell over within 2 s. On the CPU nothing moved in 40 s (Isaac Sim 6.1.0, RTX
2080 Ti).

**Where the things and the robot are comes from the simulator.** No camera tells the things apart. They collide as convex hulls, with a
friction of 0.5. The underside of a scan is uneven, and the mustard bottle fell over on it, so each has a flat foot added. None of this
was measured on the real things, so the numbers do not predict how often a real robot would succeed. Nothing is picked up from the floor.

Results in a room of 6.4 x 5.2 m, from a table 81 cm high to a shelf at 64 cm and a desk of 76 cm (Isaac Sim 6.1.0,
`--rounds 5 --seed 7`, sim time): 27 of 30 ended in the right place.

| Thing | To | Placed | Time of a run (median) | Off its place (most) | Failed |
|---|---|---|---|---|---|
| `sugar_box` | shelf | 5/5 | 65 s | 12 mm | |
| `soup_can` | shelf | 5/5 | 84 s | 16 mm | |
| `gelatin_box` | shelf | 4/5 | 83 s | 8 mm | fell over when put down |
| `mustard_bottle` | desk | 4/5 | 69 s | 19 mm | fell over when put down |
| `pudding_box` | desk | 5/5 | 71 s | 18 mm | |
| `potted_meat_can` | desk | 4/5 | 68 s | 38 mm | was not in the hand after the lift |

The cause of the three failures was not looked into. Five runs for each thing are too few to say that one is harder than another. Other
rooms were not tried.

## An AGV carries a cart

An [AGV](use-ros2-robot.md#an-agv-that-lifts-carts) (`--model iw_hub`) drives under a cart, lifts it, carries it to another place
and puts it down. `cart_eval` does this again and again and prints how often it worked, how far the cart stood from its place and in
which stage a run failed. Run `compose`, `nav-map --radius 0.4`, `add-robot --model iw_hub`, `ros2-pkg` and colcon build first, then
run it in a terminal that has sourced the built package. The tool brings the cart, so the scene needs none.

![The AGV lifts a cart, carries it around a row of racks and puts it down](../images/ros2_cart.gif)

The video runs at 4x speed: from above (left), where the cart is picked up (top right) and where it is put down (bottom right).

```bash
ros2 run agentic_sim_world_gen_ros cart_eval <scene> --isaac-python <venv>/bin/python --from 14,2.9,0 --to 12,8.8,180 --runs 10
```

A run has four stages:

| Stage | What happens |
|---|---|
| `drive there` | drives with Nav2 to 2 m behind the cart |
| `pick up` | lines up with the middle of the cart, drives under it and lifts it |
| `drive on` | drives with Nav2 to 2 m before the place |
| `put down` | drives straight in, puts the cart down and backs out by 2 m |

- `--from` and `--to` are where the robot stands with the cart on it, and which way it faces: a name of `nav/places.json` or
  `x,y,yaw in degrees`. About 3 m behind it must be free. The command checks this on the map and says so before anything drives. In
  the warehouse example the aisles are too narrow for the places at the racks (`dock:racks.*`), so choose a place that faces along
  an aisle.
- The cart is 0.90 x 0.94 m and stands on four legs, with a small pallet (0.8 x 0.6 m) and eight cartons on it. It weighs 100 kg with
  its load (`--kg`). Each run moves it by up to `--spread` (default 0.1 m) along and across and turns it by up to `--turn` (default
  5°). The same `--seed` gives the same places.
- While it carries, the robot's outline on the costmaps includes the cart.
- A run counts as carried when the cart ends within 10 cm and 5° of its planned place and stands, tilted by at most 2°.
- When Isaac Sim or Nav2 ends, that is an error, not a failed run. The result is `<scene>/nav2_eval/cart.json`.

**Where the cart is, and where the robot is while it drives under it and puts it down, comes from the simulator.** No sensor looks for
the cart, so the distance from the planned place does not predict that of a real robot.

Results in the warehouse example (`examples/warehouse_racks.json`, 24 x 16 m), from the lower aisle around a row of racks to the upper
one (Isaac Sim 6.1.0, the command above with `--seed 1`, sim time):

| Carried | Distance from the planned place | Turned | Time per run |
|---|---|---|---|
| 10/10 | 0 to 0.3 cm | at most 0.2° | 106 to 182 s (median 156 s) |

The first run is the shortest because the robot starts near the cart. The later ones include the way back from the place before (60 to
96 s). These runs had a single box as the load. With the pallet it was checked in one run (the cart has the same size and weight).

## Make a room from a rosbag2 and drive the same route in it

This makes the spec of a room (`spec.json`) from nothing but a bag recorded on a robot, drives the same route in the finished room and
lays the two recordings over each other. The size of the room and the place, size and facing of the furniture are measured in the bag.
What each piece of furniture is, you write after a look at the pictures.

```bash
ros2 run agentic_sim_world_gen_ros bag_world read <bag> -o <dir>   # measures the room, without any ground truth
# look at <dir>/pictures, write the query of each object in spec.json, then resolve, compose,
# add-robot --camera --pose=<the start that read prints>, nav-map, ros2-pkg, colcon build
ros2 run agentic_sim_world_gen_ros bag_world record <rebuilt room> --isaac-python <venv>/bin/python --route <dir> -o <bag2>
ros2 run agentic_sim_world_gen_ros bag_world compare <dir> <bag2> --rebuilt <rebuilt room> [--original <first scene>]
```

- The bag needs `/tf` (up to `map`, or else up to `odom`), a `LaserScan` and, for the heights and the pictures, an RGB-D camera whose
  depth is registered to the color picture. Topics are found by type.
- `read` first lays each scan onto the ones before it. SLAM corrects the place on the map only every few seconds. In between the drift
  of the odometry adds up, and the walls would smear. A scan that does not fit (less than 60% of its points agree) is left out, because its
  place is not known. When more than one in five do not fit, `read` warns and uses the poses of tf as they are.
- Every `query` in `spec.json` starts as `cabinet`. Furniture with `"guess": true` in `room.json` stands away from the walls, and the
  bag does not tell which side is its front.
- `compare` writes `compare.json` and `compare.png`: how far apart the routes are, which share of the scans agrees within 10 cm and,
  with `--original`, how far the walls and the furniture are off.
- To record the first bag in a scene, use `record <scene> --isaac-python <venv>/bin/python --goals "x,y,yaw ..." -o <bag>`.
  slam_toolbox makes the map during the drive. `--scan-drop` and `--odom-drift` make the sensors worse.

Results in a room of 6 x 5 m (five pieces of furniture, Nova Carter, Isaac Sim 6.1.0), from the first recording to the drive in the
rebuilt room, once per condition:

| First recording | Walls off by | Center of the furniture off by | Width and depth off by | Height off by | Distance between the routes (mean / largest) |
|---|---|---|---|---|---|
| sensors as they are | 0.0 cm | 0 to 1.2 cm | at most 3.3 cm | at most 6.5 cm | 2.8 / 24.9 cm |
| 30% of the rays lost, odometry drifts (`--scan-drop 0.3 --odom-drift 0.05`) | 0.0 cm | 0 to 1.1 cm | at most 3.4 cm | at most 6.5 cm | 3.6 / 11.9 cm |

Both found all five pieces of furniture and nothing else. Width, depth and height compare the box measured in the bag with the first
furniture. The 24.9 cm of the first row come from one stop where the robot ended short of its goal (Nav2 allows 25 cm).

![The second row laid over each other: the first room in black, the rebuilt room in green, the first route in blue, the route in the rebuilt room in orange](../images/ros2_bag_world_compare.png)

![Left the first room, right the room rebuilt under the conditions of the second row](../images/ros2_bag_world_rooms.jpg)

**These are easy conditions.** The first room was made by this tool too, with furniture of the same catalog. In the first row the same
furniture was chosen again. In the second row the sofa, the armchair and the bookshelf were swapped for other candidates on purpose (the difference
between green and black in the picture), while the desk and the drawers stayed the same. No bag of a real robot has been tried yet.

Limits: one rectangular room. Doors and windows are not looked for. Furniture counts as boxes on the floor: pieces less than 10 to 15 cm
apart become one, and things under 15 cm are left out. The height of the ceiling is only found when the camera sees the ceiling (it did
not in this room). Compressed bags cannot be read. Bags of real rooms show people and private things: do not put them in a public place.

## Nav2 among walking people

`nav2_people_eval` drives to the places of one scene with different numbers of people walking about, and prints one table.

1. Put `"actors": true` in the spec and run `compose` (this adds the navmesh the people walk on), then `nav-map`, `add-robot`,
   `ros2-pkg` and colcon build as in [Robot and package](use-ros2-robot.md).
2. In a terminal where the built package is sourced:

    ```bash
    ros2 run agentic_sim_world_gen_ros nav2_people_eval <scene> --isaac-python <venv>/bin/python --people 0,2,6 --seed 1 --repeat 2
    ```

For each number it starts Isaac Sim and Nav2, drives to every place from the start pose, and stops them again. The result is
`<scene>/nav2_eval/people.json`; it is written after each number, so a run that breaks off keeps the rows before it. `--places`
takes the ids of the places to drive to (default: all but the start), `--repeat` how often.

![Six people walk between four tables while a TurtleBot3 drives past them to a table at the back](../images/ros2_people.gif)

Six people, at 2x speed. Left: Isaac Sim. Right: the map with the robot (blue), the people (orange), `/scan` (red) and Nav2's path
(green).

Results with Isaac Sim 6.1.0, a TurtleBot3 Burger and `examples/small_restaurant.json`, two drives to each of the four tables:

| people | reached | min gap [m] | freezes | time [s] |
|---|---|---|---|---|
| 0 | 8/8 | - | 0 | 162 |
| 2 | 7/8 | -0.00 | 1 | 195 |
| 6 | 5/8 | -0.04 | 5 | 227 |

- `min gap` is the smallest gap between the robot and a person, `freezes` how often the robot stood still for 3 s on the way,
  `time` the time driven in all (simulation time).
- The four drives that did not arrive were all `stuck`. In three of them the robot stood 0.28 to 0.37 m beside the goal, already
  turned to its final direction, also while nobody was near. Nav2 counts 0.25 m as arrived, and a robot with two driven wheels cannot move
  sideways.
- With eight drives each, small differences in the rate mean nothing. Use more `--repeat`.

What to know when you read the numbers:

- **People and the robot pass through each other.** The robot is not pushed and the people do not step aside. A goal can be
  `reached` through a person, so look at `min gap` too: 0 or less means they overlapped.
- `min gap` takes the robot as a circle of `robot_radius` and a person as one of 0.15 m. It also gets small when a person walks up
  to the robot.
- `/scan` sees a person as a cylinder of 0.15 m radius, not as two legs.
- The same `--seed` gives the same starts and destinations, but not the same timing.
- A person's trace can stay in Nav2's costmap for more than 10 s after they have left.
- The model of the people comes from NVIDIA's server, so this needs a network connection.

For the people alone, start with `people:=N people_seed:=S`, or `bringup_start(people=N, people_seed=S)` of the
[MCP server](use-ros2-tools.md#the-ros-2-side-mcp-server). Their positions are on `/people/poses`.

## Nav2 with worse sensors

The simulator's `/scan` and `/odom` have no noise. `nav2_sensor_eval` loses LiDAR rays and makes the odometry drift step by step,
drives to the places of one scene at each step, and prints one table: where does navigation break down?

1. Finish the scene up to colcon build as in [Robot and package](use-ros2-robot.md) (`compose`, `nav-map`, `add-robot`, `ros2-pkg`).
   A package made before this feature does not have it: run `ros2-pkg` and colcon build again.
2. In a terminal where the built package is sourced:

    ```bash
    ros2 run agentic_sim_world_gen_ros nav2_sensor_eval <scene> --isaac-python <venv>/bin/python --scan-drop 0.5,0.9 --odom-drift 0.1,0.2,0.3 --seed 1 --repeat 2
    ```

It measures good sensors first, then each `--scan-drop` without drift, then each `--odom-drift` without lost rays. To measure only one of
the two, give `0` for the other. The result is `<scene>/nav2_eval/sensors.json`; it is written after each step, so a run that breaks off
keeps the rows before it. `--places` and `--repeat` are those of `nav2_people_eval`.

- `--scan-drop P`: in every `/scan`, each ray is lost with probability P. It becomes `inf`, like a ray that hits nothing.
- `--odom-drift D`: `/odom` and `/tf` count the way driven and the angle turned too long or too short by the share D, and the heading
  turns by D rad for each meter driven. `--seed` and the number of resets decide which way. Nothing is added while the robot stands
  still, and `/reset_pose` clears the drift.

![Two floor plans with a drive to the same goal. Without drift the robot arrives; with odom_drift 0.3 it stops 0.97 m from the goal](../images/ros2_sensors.png)

Blue: the way it really drove. Orange: the way according to `/odom`. Star: the goal. Square: the start. On the right Nav2 reported success
0.97 m from the goal.

Results with Isaac Sim 6.1.0, a TurtleBot3 Burger and `examples/small_restaurant.json`, drives to the four tables with `--seed` 1 and 2,
nine runs added up:

| scan_drop | odom_drift | reached | max AMCL error [m] | freezes |
|---|---|---|---|---|
| 0 | 0 | 34/36 | 0.18 | 2 |
| 0.5 | 0 | 8/8 | 0.10 | 0 |
| 0.9 | 0 | 7/8 | 0.14 | 1 |
| 0.97 | 0 | 6/8 | 0.26 | 1 |
| 0.99 | 0 | 6/8 | 0.39 | 1 |
| 0 | 0.05 | 6/8 | 0.24 | 2 |
| 0 | 0.1 | 7/8 | 0.18 | 1 |
| 0 | 0.2 | 8/12 | 2.24 | 0 |
| 0 | 0.3 | 2/9 | 4.55 | 0 |

- `max AMCL error` is the largest distance between the last `/amcl_pose` and the robot's true place at the end of a drive. AMCL only
  sends it after 0.25 m or 0.2 rad, so up to about 0.25 m can be that delay. `freezes` is how often the robot stood still for 3 s on the way.
- Only `odom_drift` 0.3 clearly broke down. At 0.2, two of the 12 drives ended about 2 m from the goal. Nine of the 11 failures at 0.2 and
  0.3 were `off_goal`: Nav2 reported success at the wrong place.
- Lost rays alone did not break it, even at 0.99. The odometry was exact in those runs.
- Two of the 36 drives with good sensors failed too. With eight drives per step, a difference of one or two means nothing.
- One of the nine drives at 0.3 is from a run that ended early because the robot could not be put back at its start.

What to know when you read the numbers:

- **The steps are not those of a real sensor.** They are a scale to see where navigation breaks down.
- Nav2's parameters are the generated ones, which expect exact odometry (`alpha1` to `alpha5` of AMCL are 0.05). They are not tuned for drift.
- Lost rays and drift at the same time are not measured. The camera is not made worse: Nav2 does not use it here.
- The same `--seed` does not give exactly the same result. Use more `--repeat` and seeds.

For the worse sensors alone, start `bringup.launch.py` with `scan_drop:=P odom_drift:=D sensor_seed:=S` (`bringup_start` does not take them). The true pose, measured from the start, is then on
`/ground_truth/odom`; `nav2_eval` and `check_topics` take the robot's true place from there.

## Nav2 with an old map after furniture has moved

When furniture moves after the map was made, the map no longer fits. `moved-copies` makes copies of a scene in which only the
furniture moved, and `nav2_moved_eval` drives in each of them with the old map and prints the localization error and the success
rate in one table.

1. Finish the scene up to colcon build as in [Robot and package](use-ros2-robot.md) (`compose`, `nav-map`, `add-robot`, `ros2-pkg`).
2. Make the copies. Each number of `--pieces` gives one copy in `<scene>/moved/<number>/`; 0 is the unchanged layout to compare with.

    ```bash
    agentic-sim-world-gen moved-copies <scene> --pieces 0,2,4,8 --distance 0.5,1.5 --seed 0
    ```

3. In a terminal where the built package is sourced (nothing is built again for the copies):

    ```bash
    ros2 run agentic_sim_world_gen_ros nav2_moved_eval <scene> --isaac-python <venv>/bin/python --repeat 2
    ```

- `--distance` is how far each piece moves [m] (min,max), in any direction and without turning. The same `--seed` gives the same
  layout; a larger number of pieces keeps the moves of the smaller one and adds more.
- What moves is the furniture that stands on the floor and is on the map, with what stands on it, also when it is `fixed`. Arrays,
  rugs and things on walls and ceilings stay.
- Positions that add a layout issue (an overlap, a blocked door) or come near the robot's start are not used.
- After another `nav-map` or `add-robot`, run `ros2-pkg`, colcon build and `moved-copies` again: copies with another map or robot
  are refused. Each `moved-copies` replaces the whole `<scene>/moved/`.

The result is `<scene>/nav2_eval/moved.json`, written anew by each run. `nav2_moved_eval` also takes `--pieces` (only these
copies) and `--places`.

![Three floor plans with 0, 4 and 12 of 14 pieces moved: the more pieces moved, the less the gray map fits](../images/ros2_moved.png)

Gray: the old map, which Nav2 uses. Blue: furniture that did not move. Orange: furniture that moved. Green dots: the places to drive to.
Green square: the start. Magenta cross: a place with furniture on it.

Results with Isaac Sim 6.1.0, a TurtleBot3 Burger and a dining room of 4 tables and 10 chairs, two drives to each of 5 places. Each row is
a separate run, and only one way of moving things (`--seed 0`) was tried:

| moved | mean shift [m] | reached | blocked places | loc. error mean [m] | max [m] |
|---|---|---|---|---|---|
| 0 of 14 | - | 10/10 | 0 | 0.039 | 0.100 |
| 2 of 14 | 0.96 | 9/10 | 0 | 0.048 | 0.133 |
| 4 of 14 | 0.97 | 9/10 | 0 | 0.039 | 0.090 |
| 8 of 14 | 0.90 | 8/8 | 1 | 0.069 | 0.213 |
| 12 of 14 | 0.91 | 8/8 | 1 | 0.077 | 0.363 |

- `blocked places` are places that moved furniture stands on or cuts off from the start. They are not driven to and do not count as
  failures; the reason is printed below the table. Places that could not be reached before anything moved are driven to all the same.
- `loc. error` is the distance between where Nav2 thinks the robot is and where it is, over the drives.
- The two drives that did not arrive went to the same place, between a moved table and chair, and stopped 0.30 to 0.35 m short of it.

What to know when you read the numbers:

- **The simulator's `/odom` has no error** (unless you [add one](#nav2-with-worse-sensors)). On a real robot the wheels slip too, so its localization can be further off.
- The furniture's old places are still on the map, so Nav2 keeps going around them.
- In a copy, `check_topics` may say that `/scan` does not fit the map (`scan_map_mismatch`). Here that is right.
- How much a new map (SLAM) would help is not measured.

## Score an agent that follows instructions in words

Make instructions such as "Go to the kitchen." or "Find the trash can." from a scene, with their answers, and score the model or
agent you want to try. The agent is any external command; no LLM or VLM is included.

1. Finish `compose` → `nav-map` → `add-robot --camera` → `ros2-pkg` → colcon build for the scene.
2. Make the tasks.

    ```bash
    agentic-sim-world-gen language-tasks <scene> --seed 0 --count 5
    ```

3. In a terminal where the built package is sourced, let the agent do them one by one. Without `--agent`, a simple agent that comes
   with the package (the baseline below) runs.

    ```bash
    ros2 run agentic_sim_world_gen_ros nav2_language_eval <scene> --isaac-python <venv>/bin/python --agent "python3 my_agent.py"
    ```

4. Score the runs. This prints a table by kind of task and writes `<scene>/nav2_eval/language_score.json`.

    ```bash
    agentic-sim-world-gen language-score <scene>
    ```

### The tasks

There are four kinds. `--count` is the most tasks of each kind, `--seed` decides which ones (the same number gives the same tasks).
The instructions are in English.

| Kind | Example | What it takes |
|---|---|---|
| `place` | Go to the kitchen. | the name of a zone (it is in `places.json`) |
| `object` | Go to the sofa. | the kind of an object (it is in `places.json`) |
| `which` | Go to the dining table with a table lamp on it. | which one of a kind. What stands on it is not in `places.json`: look with the camera |
| `find` | Find the trash can. | an object that is not in `places.json`: search with the camera |

These tasks are not made; the reasons are printed and kept under `skipped` in `<scene>/language_tasks/answers.json`:

- Ambiguous words: a name that is not English, a zone and an object with the same name ("stools" and "stool" count as the same),
  another kind of object that the same name fits, and so on.
- Tasks that cannot be done: the robot cannot get near, or its camera cannot see the object. For a robot without a
  camera no `which` and `find` tasks are made.
- Tasks that are done by standing on the start pose.

### When a task counts as done

The agent must say that it is done, and the robot's true position at that moment must fit:

- `place`: the center of the robot is in the zone.
- `object`, `which`: 0.5 m or less from the edge of the robot to the object, with no wall between. Any side of the object and any
  heading will do. The edge is the `footprint` in `robot.json` if there is one, else a circle with the robot's radius.
- `find`: 2.0 m or less from the center of the robot to the object, which is in the camera's view and not hidden by walls or other
  objects. Standing near it with the back to it is a failure.
- If there are several of a kind, any of them will do. Only for `which` it must be the one that the instruction singles out.

The reasons of failures are `wrong_place` (another zone), `wrong_one` (at another object of the kind), `too_far`, `not_in_view`,
`gave_up` and `timeout`. Tasks that the evaluation itself could not run (`not_run`), for example because the robot could not be put
back on its start pose, are not scored and are listed apart.

### What the agent can rely on

- It is started once per task as `<command> --places <scene>/nav/places.json --instruction "<text>"`, with the robot on its start
  pose and Nav2 running.
- It may drive as it likes (`NavigateToPose`, `/cmd_vel` and so on) and read any topic, the camera's too.
- Exit status 0 means "I am there" or "I found it", anything else "I give up". Past `--time-limit` (300 s of simulated time by
  default) it gets SIGTERM, and SIGKILL 3 s later. If the simulation runs slower than 0.2 times real time, a limit in real time
  (5 times `--time-limit` plus 30 s) comes first.
- After each task the Nav2 goals that are left are cancelled and a zero velocity is sent.
- Only children in the agent's own process group are stopped with it. A child in a session of its own, or a container started with
  `docker run`, is the agent's to stop.
- Its output is in `<scene>/nav2_eval/language_agent/<task>.log`, the results in `language_runs.json`. `--tasks t01,t03` runs only
  these tasks.

The baseline (without `--agent`) picks the longest name in `places.json` that is found in the instruction and goes there with Nav2.
It does not use the camera.

### A measured example

Two rooms (kitchen and living room), a TurtleBot3 Burger, Isaac Sim 6.1.0, the 10 tasks of `--seed 0 --count 5`, one run each.

| Kind | Baseline (no camera) | An agent that knows the answers |
|---|---|---|
| `place` | 1/1 | 1/1 |
| `object` | 3/3 | 3/3 |
| `which` | 0/1 (`wrong_one`) | 1/1 |
| `find` | 0/5 (`gave_up`) | 5/5 |
| all | 4/10 | 10/10 |

The right column shows that the tasks can be done: that agent was given the places of the answers. It is not included.

What to know when you read the numbers:

- **The answers (`answers.json`) are in the scene folder.** `nav2_language_eval` does not read them or hand them to the agent, but
  does not hide them either.
- The names of objects come from their `query` in the scene, and so do the names in `places.json`: matching names is enough for
  `object` tasks. Other words for the same thing ("couch") are not used.
- Objects are judged by their bounding boxes. What is seen between the legs of a table counts as hidden. What stands on what
  (`which`) is decided by the boxes too, so an object that reaches over a low table from beside it may count as standing on it.
- Only the final position counts. An agent that stops there by chance passes.
- Whether an asset looks like its name is not checked.
- After a change to the scene or `ros/robot.json`, start again from `language-tasks`. Another robot is refused before driving,
  another scene when the runs are scored.

## Find a small scene in which Nav2 fails, and keep it as a test

`nav2_fail_search` varies the width of the aisles and the amount of furniture of one spec and drives with Nav2 in each variant. When
Nav2 misses a place again and again, it makes that scene smaller for as long as Nav2 still fails, and writes it as a spec file.

```bash
# search (needs neither Isaac Sim nor a GPU)
ros2 run agentic_sim_world_gen_ros nav2_fail_search search examples/small_restaurant.json -o ~/fail \
  --cli-command <venv>/bin/agentic-sim-world-gen --scales 1,0.7,0.65 --furniture 7,all
# drive in the scene it found again (the test); with --isaac-python in Isaac Sim
ros2 run agentic_sim_world_gen_ros nav2_fail_search test ~/fail/small_restaurant_fail.json -o ~/fail \
  --cli-command <venv>/bin/agentic-sim-world-gen --isaac-python <venv>/bin/python
```

Run it in a terminal where `agentic_sim_world_gen_ros` is sourced. It needs `colcon` and `nav2_loopback_sim`. It makes, builds, starts
and stops the scenes itself, so stop any other bringup first.

| Option | Meaning |
|---|---|
| `--scales` | the size of the room, the places of its doors and the positions of the objects times this. The objects keep their size, so a smaller number means narrower aisles (default `1,0.85,0.7,0.65`) |
| `--furniture` | how many objects stay (`all`: all of them). `--seed` decides which |
| `--repeat` | runs to a place that was missed (default 3) |

- Of two objects that overlap, one is left out. The automatic fixes that widen aisles (`auto_fix`) are off. A scale at which a door
  or window does not fit in its wall is skipped.
- A failure is a place that the robot can stand at according to the map (it is in `places.json`) and that Nav2 does not reach. Each
  place gets one run, and those that were missed get up to `--repeat`. When most of them miss it, the search ends there. Runs in
  which the localization was off do not count.
- To make the scene smaller, it leaves out objects and then cuts the east and the north side of the room by 0.5 m at a time. Every
  step gets the same number of runs and stays only if most of them fail.
- `<name>_fail.json` is the spec of the small scene. Its `nav2_fail` holds the place, the parameter values, the runs in which it was
  found and the assets used. `<name>_search.json` has everything that was tried.
- The scenes it tries are made in the `-o` folder as `<name>_…` and are replaced by the next run. A scene of the same name that this
  command did not make is left alone, and it ends with exit code 2.
- `test` prints a note when the searches in the spec now pick other assets than when the scene was found.
- The spec must be a single rectangular room given by width and depth (no floor plan, levels or columns).

Exit code `1` is not an error, and it means something different for each command.

| | 0 | 1 | 2 |
|---|---|---|---|
| `search` | found a failing scene and wrote it | no place was missed repeatedly | could not run |
| `test` | Nav2 arrives | it still fails | could not run |

### An example search

The command above with `--seed 0 --repeat 3` (TurtleBot3 Burger):

| scale | Room [m] | Objects | Places | Missed |
|---|---|---|---|---|
| 1 | 8 × 8 | 7 | 4 | none |
| 1 | 8 × 8 | 14 | 5 | none |
| 0.7 | 5.6 × 5.6 | 7 | 4 | none |
| 0.7 | 5.6 × 5.6 | 12 | 5 | `dock:t2` 1/3 (not most of the runs, so it does not count) |
| 0.65 | 5.2 × 5.2 | 7 | 4 | `dock:t4` 3/3 |

From there it got down to one table and one chair in a room of 4.7 × 4.7 m (`ros2/examples/nav2_fail/small_restaurant_fail.json`).

![The map of the scene it found: the robot stops short of the goal between the table and the chair](../images/ros2_fail_search.png)

- The goal is between the table and the chair. The gap is about 0.30 m on the map; the robot is 0.21 m across. Without the chair,
  Nav2 arrives in 3/3 runs in the loopback.
- Run again with `test`, it failed in 5/5 runs both in the loopback and in Isaac Sim. The robot stopped 0.37 to 0.50 m from the goal.
  Why Nav2 stops there was not looked into.
- Every run is a little different, so the same `--seed` need not give the same scene. A second search from scale 0.65 with 7 objects
  failed at the same place and kept the same table and chair, but ended with a room of 5.2 × 4.7 m. A third one
  found no failure, because Nav2 reached `dock:t4` in the first run. When a search finds nothing, run it again or add scales.

### Why it searches in the loopback

The loopback runs only Nav2 and the map, without a simulator (`bringup.launch.py loopback:=true`). The ways were compared in a scene at
scale 0.65 with 12 objects (not the one at 0.65 in the table above).

| | `dock:t1` | `dock:t2` | `dock:t3` | `dock:t4` |
|---|---|---|---|---|
| Only planning a path | found | found | found | found |
| Arrived in the loopback | 2/2 | 0/2 | 0/2 | 0/2 |
| Arrived in Isaac Sim | 3/3 | 0/2 | 0/2 | 1/2 |

Planning alone finds no failure. The loopback has no physics, no collisions and no localization error, so check the scene it found
with `--isaac-python` at the end.
