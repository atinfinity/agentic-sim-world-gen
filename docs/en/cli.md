# CLI reference

Generated file: do not edit it. Change the help strings in `src/agentic_sim_world_gen/cli.py`, then run
`python scripts/make_cli_reference.py`.

Options of every run:

- `--version` — show program's version number and exit

## agentic-sim-world-gen workspace

a folder to make worlds in: MCP server + skill, without the repo's CLAUDE.md

```
agentic-sim-world-gen workspace folder [--out OUT] [--env KEY=VALUE] [--copy-skill] [--allow-tools] [--model MODEL] [--force]
```

- `folder`
- `--out OUT` — where scenes go (AGENTIC_SIM_WORLD_GEN_OUT; default <folder>/scenes)
- `--env KEY=VALUE` — more variables for the MCP server
- `--copy-skill` — copy the skill instead of linking it
- `--allow-tools` — run the agentic-sim-world-gen tools without permission prompts
- `--model MODEL` — the model Claude Code uses in this folder (settings.json; e.g. sonnet)
- `--force` — replace files that differ

## agentic-sim-world-gen reply-language

the reminder of the user's language for the workspace's hook after a compaction

```
agentic-sim-world-gen reply-language [--out OUT] [--compact]
```

- `--out OUT` — where the scenes are (default AGENTIC_SIM_WORLD_GEN_OUT)
- `--compact` — the instruction for the summary instead (PreCompact hook)

## agentic-sim-world-gen search

search SimReady Central

```
agentic-sim-world-gen search query [--limit LIMIT] [--max-w MAX_W] [--max-d MAX_D] [--max-h MAX_H]
```

- `query`
- `--limit LIMIT` (default: `8`)
- `--max-w MAX_W`
- `--max-d MAX_D`
- `--max-h MAX_H`

## agentic-sim-world-gen questions

the 2-3 questions worth asking for a request (per place)

```
agentic-sim-world-gen questions request [--place PLACE] [--known [KNOWN ...]] [--limit LIMIT] [--ask-first] [--purpose PURPOSE] [--json]
```

- `request`
- `--place PLACE`
- `--known [KNOWN ...]`
- `--limit LIMIT` (default: `3`)
- `--ask-first` — ask before building (default: draft first)
- `--purpose PURPOSE` — the purpose the user answered (asks the robot's size for amr / manipulation)
- `--json`

## agentic-sim-world-gen kinds

does the catalog have these kinds of object (kind table)

```
agentic-sim-world-gen kinds queries [queries ...]
```

- `queries [queries ...]`

## agentic-sim-world-gen missing

what the asset sources did not have, over every scene made here, most wanted first

```
agentic-sim-world-gen missing [--top TOP] [--why {not_in_catalog,substitute,none,decor,window,removed,noted}] [--recheck] [--json]
```

- `--top TOP` — only the first N queries
- `--why {not_in_catalog,substitute,none,decor,window,removed,noted}` — only this kind
- `--recheck` — search every query again with the sources of now (after adding assets)
- `--json`

## agentic-sim-world-gen resolve

search assets for a scene spec and write previews

```
agentic-sim-world-gen resolve spec [-o OUT] [--candidates CANDIDATES] [--no-preferences]
```

- `spec`
- `-o, --out OUT`
- `--candidates CANDIDATES` (default: `6`)
- `--no-preferences` — do not apply the remembered preferences

## agentic-sim-world-gen prefs

remembered preferences (* = used as a default)

```
agentic-sim-world-gen prefs [--place PLACE] [--forget ITEM] [--target TARGET]
```

- `--place PLACE` — only the room items of this place
- `--forget ITEM` — forget this item (lighting, floor, walls, gap, aisle, ...; all)
- `--target TARGET` — with --forget: only this target (place:home, chair, office chair)

## agentic-sim-world-gen preview

re-render previews (preview.html, candidates.html, layout.svg)

```
agentic-sim-world-gen preview resolved [--open] [--serve]
```

- `resolved`
- `--open` — serve preview.html on local HTTP and open it in the browser
- `--serve` — serve it without opening a browser (prints the URL)

## agentic-sim-world-gen compose

write USD from scene.resolved.json

```
agentic-sim-world-gen compose resolved [-o OUT] [--localize]
```

- `resolved`
- `-o, --out OUT`
- `--localize` — download assets and reference local copies (this machine's cache, absolute paths: not portable to another machine)

## agentic-sim-world-gen check

open scene.usda in Isaac Sim headless and run physics

```
agentic-sim-world-gen check scene [--steps STEPS] [--gif] [--orbit ORBIT] [--live] [--draft] [--force]
```

- `scene` — scene directory
- `--steps STEPS` (default: `240`)
- `--gif` — also record the settle as check.gif (needs ffmpeg)
- `--orbit ORBIT` — shoot the settled room from N directions (check_orbit/, drag to rotate on the preview); 0 = skip (default: `24`)
- `--live` — run in the Isaac Sim already open (python_server on 127.0.0.1:8226, AGENTIC_SIM_WORLD_GEN_ISAAC_LIVE); headless if none
- `--draft` — no physics: only the pictures of the room as laid out (a first draft)
- `--force` — open it even when it draws more faces than the budget

## agentic-sim-world-gen fronts

render objects from their assumed front in Isaac Sim (front_views.png; no fill items)

```
agentic-sim-world-gen fronts scene [--around] [--ids IDS [IDS ...]] [--fill]
```

- `scene` — scene directory
- `--around` — 4 sides per object
- `--ids IDS [IDS ...]` — only these object ids (an array / fill group, or group/item)
- `--fill` — also the fill items (products on shelves; slow)

## agentic-sim-world-gen photo

render the view of an input photo in Isaac Sim, side by side with it

```
agentic-sim-world-gen photo scene [--input INPUT]
```

- `scene` — scene directory
- `--input INPUT` — input id (default: the first with a camera)

## agentic-sim-world-gen place-photos

put furniture where the photos show it (photo_fit.json's located feet)

```
agentic-sim-world-gen place-photos scene [objects ...] [--dry-run] [--outlines OUTLINES] [--json]
```

- `scene` — scene directory (with photo_fit.json from fit-photos --out <scene>)
- `[objects ...]` — only these object ids
- `--dry-run` — only report
- `--outlines OUTLINES` — JSON file: [{object, photo, box: [u0, v0, u1, v1]}], a rectangle around each object in a photo; the pose is then refined in the photos
- `--json` — print the whole result

## agentic-sim-world-gen variants

variations of a scene (other assets, positions, finishes, sizes) in <scene>/variants/, with a nav map each if the scene has one

```
agentic-sim-world-gen variants scene [-n COUNT] [--seed SEED] [--vary VARY] [--size-jitter SIZE_JITTER] [--no-compose] [--json]
```

- `scene` — scene directory
- `-n, --count COUNT` (default: `4`)
- `--seed SEED` (default: `0`)
- `--vary VARY` — comma-separated: assets,layout,materials,size (default all)
- `--size-jitter SIZE_JITTER` — room size ± this fraction (default: `0.1`)
- `--no-compose` — no scene.usda
- `--json`

## agentic-sim-world-gen moved-copies

copies of a scene in which furniture moved after the map was made (<scene>/moved/NN/, the old nav/ and ros/ kept), for the ROS 2 command nav2_moved_eval; replaces an earlier <scene>/moved/

```
agentic-sim-world-gen moved-copies scene [--pieces PIECES] [--distance DISTANCE] [--seed SEED] [--no-compose] [--json]
```

- `scene` — scene directory (with nav/ and ros/)
- `--pieces PIECES` — how many pieces moved, one copy each (default 0,2,4) (default: `0,2,4`)
- `--distance DISTANCE` — how far each moved [m], min,max (default 0.5,1.5) (default: `0.5,1.5`)
- `--seed SEED` — which pieces, and where to (default: `0`)
- `--no-compose` — no scene.usda
- `--json`

## agentic-sim-world-gen language-tasks

tasks in words with known answers ("Go to the kitchen.", "Find the trash can.") for an agent that drives the robot (<scene>/language_tasks/), for the ROS 2 command nav2_language_eval

```
agentic-sim-world-gen language-tasks scene [--seed SEED] [-n COUNT] [--json]
```

- `scene` — scene directory (with nav/ and ros/)
- `--seed SEED` — which tasks when there are more than --count, and their order (default: `0`)
- `-n, --count COUNT` — at most this many tasks of each kind (default 5) (default: `5`)
- `--json`

## agentic-sim-world-gen language-score

score what nav2_language_eval recorded against the answers, by kind of task

```
agentic-sim-world-gen language-score scene [--runs RUNS] [--json]
```

- `scene` — scene directory (with language_tasks/)
- `--runs RUNS` — the recorded runs (default <scene>/nav2_eval/language_runs.json)
- `--json`

## agentic-sim-world-gen nav-map

navigation map for a robot (Nav2 map.pgm + map.yaml, Gazebo world.sdf) and where it reaches

```
agentic-sim-world-gen nav-map scene [--radius RADIUS] [--height HEIGHT] [--min-height MIN_HEIGHT] [--resolution RESOLUTION] [--start START] [--isaac] [--json]
```

- `scene` — scene directory
- `--radius RADIUS` — robot radius [m] (default: the purpose's robot_radius, else 0.3)
- `--height HEIGHT` — robot height [m] (default: `1.2`)
- `--min-height MIN_HEIGHT` — ignore objects lower than this [m] (default: `0.05`)
- `--resolution RESOLUTION` — cell size [m] (default: `0.05`)
- `--start START` — x,y where the robot starts (default: the doors)
- `--isaac` — also map the colliders in Isaac Sim
- `--json` — print the whole result

## agentic-sim-world-gen map-3d

3D map of the composed scene: point cloud (nav/map3d.pcd) and OctoMap (nav/map3d.bt), without Isaac Sim

```
agentic-sim-world-gen map-3d scene [--resolution RESOLUTION] [--closed-doors] [--json]
```

- `scene` — scene directory
- `--resolution RESOLUTION` — voxel size [m] (default: `0.05`)
- `--closed-doors` — keep the panels of the automatic doors, closed (default: left out, the doors are open)
- `--json` — print the whole result

## agentic-sim-world-gen slam-eval

score a SLAM map (map_server yaml) against the scene's true map at the LiDAR's height

```
agentic-sim-world-gen slam-eval scene [--map MAP] [--scan-height SCAN_HEIGHT] [--resolution RESOLUTION] [--tolerance TOLERANCE] [--isaac] [--no-align] [--initial-pose X,Y,YAW_DEG] [--json]
```

- `scene` — scene directory
- `--map MAP` — the SLAM map's yaml, as map_saver_cli writes it (default: only write the true map, nav/slam_truth.*)
- `--scan-height SCAN_HEIGHT` — height of the LiDAR above the floor [m] (default: from ros/robot.json)
- `--resolution RESOLUTION` — cell size of the true map [m] (default: `0.05`)
- `--tolerance TOLERANCE` — a wall this close to the true one is right [m] (default: 0.1, or two cells)
- `--isaac` — true map from the colliders in Isaac Sim (what the simulated /scan hits) instead of the bounding boxes
- `--no-align` — compare the maps as they are, without searching for a small shift and turn
- `--initial-pose X,Y,YAW_DEG` — where the SLAM map's frame is in the scene (default: the scene's frame or the robot's start, whichever fits)
- `--json` — print the whole result

## agentic-sim-world-gen add-robot

a robot in the scene as a separate layer (ros/robot.usda, ros/robot.json)

```
agentic-sim-world-gen add-robot scene [--model MODEL] [--urdf URDF] [--robot-spec ROBOT_SPEC] [--place PLACE] [--pose X,Y,YAW_DEG] [--also X,Y,YAW_DEG] [--camera] [--force] [--json]
```

- `scene` — scene directory
- `--model MODEL` — built-in robot: turtlebot3_burger, nova_carter, ridgeback_franka (with an arm) or iw_hub (an AGV with a lift) (default turtlebot3_burger); ignored with --urdf (default: `turtlebot3_burger`)
- `--urdf URDF` — your own robot as a URDF file (converted once by Isaac Sim; the model is its robot name)
- `--robot-spec ROBOT_SPEC` — JSON file with what the URDF cannot give (radius, footprint, height, max_speed, lidar, camera_mount ...)
- `--place PLACE` — name in nav/places.json (default: the first start)
- `--pose X,Y,YAW_DEG` — x,y,yaw_deg instead of a place; write it as --pose=-1,2,0 when x is negative
- `--also X,Y,YAW_DEG` — another robot of the same model starts here (robot2, robot3, ... in this order); its topics and its Nav2 are under /robot2 (repeatable; --also=-1,2,0 when x is negative)
- `--camera` — add an RGB-D camera (640x480, 5 Hz, /camera/image_raw, /camera/depth/image_raw)
- `--force` — put it there even if it overlaps a wall, an object or a door
- `--json` — print the whole result

## agentic-sim-world-gen ros2-pkg

a ROS 2 package for the scene with a robot (<scene>/ros2_pkg/<name>/: bringup, Nav2, map)

```
agentic-sim-world-gen ros2-pkg scene [--name NAME] [--maintainer MAINTAINER] [--json]
```

- `scene` — scene directory
- `--name NAME` — package name (default: the scene folder's name; made [a-z][a-z0-9_]*)
- `--maintainer MAINTAINER` — package.xml maintainer, 'Name <email>' (default: agentic-sim-world-gen <maintainer@example.com>, a placeholder)
- `--json` — print the whole result

## agentic-sim-world-gen building

stack finished scenes as floors joined by elevators (building.usda, ros/, ros2_pkg/)

```
agentic-sim-world-gen building building [--name NAME] [--maintainer MAINTAINER] [--json]
```

- `building` — building.json or its folder
- `--name NAME` — package name (default: the building's name; made [a-z][a-z0-9_]*)
- `--maintainer MAINTAINER` — package.xml maintainer, 'Name <email>'
- `--json` — print the whole result

## agentic-sim-world-gen rmf-map

Open-RMF building map (<name>.building.yaml: places, lanes, walls, doors, lifts) of a scene with a nav-map, or of a building

```
agentic-sim-world-gen rmf-map scene [--no-doors] [--json]
```

- `scene` — scene directory, or a building.json / its folder
- `--no-doors` — leave the automatic doors out (without a door adapter RMF waits in front of a door forever; the simulated ones also open by themselves)
- `--json` — print the whole result

## agentic-sim-world-gen moveit-scene

the composed scene as collision objects of MoveIt 2 (moveit/<name>.scene)

```
agentic-sim-world-gen moveit-scene scene [--at X Y Z YAW] [--within WITHIN] [--skip ID [ID ...]] [--max-triangles MAX_TRIANGLES] [--json]
```

- `scene` — scene directory
- `--at X Y Z YAW` — base of the arm in the scene (m, deg): the file is in its frame, with only the things near it (default: everything, in the scene's frame)
- `--within WITHIN` — with --at: how near, in m (default 2)
- `--skip ID [ID ...]` — objects to leave out (one, a unit of a row or the row)
- `--max-triangles MAX_TRIANGLES` — per object; one with more is made coarser, by 14 mm at most (default: `20000`)
- `--json` — print the whole result

## agentic-sim-world-gen measure-photo

room and aisle widths as the photo's camera sees them

```
agentic-sim-world-gen measure-photo scene [--input INPUT] [--pair PAIR] [--known KNOWN] [--count COUNT] [--ref REF] [--aisle-pair AISLE_PAIR]
```

- `scene` — scene directory
- `--input INPUT` — input id (default: the first with a camera)
- `--pair PAIR` — u1,v1,u2,v2[,z]: two floor pixels in the photo (repeatable)
- `--known KNOWN` — pair:meters[:from], a width counted off the photo for --pair number `pair` (0-based), e.g. 0:2.7:3 shelf units (repeatable)
- `--count COUNT` — pair:kind:count[:size_m], things of known size counted across --pair number `pair`, e.g. 0:floor_tile:8:0.3 or 0:shelf_unit:2.5 (repeatable)
- `--ref REF` — kind:u1,v1,u2,v2[:count[:size_m]], a thing of known size in the photo (its two ends on the floor; shelf_unit / door / floor_tile / basket / cart / pallet), e.g. shelf_unit:820,900,1010,900 (repeatable)
- `--aisle-pair AISLE_PAIR` — the --pair (0-based) that spans an aisle: the layout aims at its width

## agentic-sim-world-gen sdg

synthetic data with Replicator (RGB, boxes, segmentation, depth)

```
agentic-sim-world-gen sdg scene [--config CONFIG] [--frames FRAMES] [--seed SEED] [--resolution RESOLUTION] [--coco] [--kitti] [--room-colors] [--dry-run]
```

- `scene` — scene directory
- `--config CONFIG` — SdgSpec JSON (replaces the saved settings)
- `--frames FRAMES`
- `--seed SEED`
- `--resolution RESOLUTION` — WxH, e.g. 1280x720
- `--coco` — also write a COCO dataset
- `--kitti` — also write a KITTI dataset
- `--room-colors` — randomize floor/wall colors
- `--dry-run` — only plan the camera poses (no Isaac Sim)

## agentic-sim-world-gen taste

flag chosen assets whose look clashes with the rest (needs the taste extra)

```
agentic-sim-world-gen taste scene [--json]
```

- `scene` — scene directory
- `--json` — print the full report

## agentic-sim-world-gen finish

USD if behind, the Isaac Sim check, the request items again, the licenses

```
agentic-sim-world-gen finish scene [--draft] [--steps STEPS] [--gif] [--orbit ORBIT] [--force]
```

- `scene` — scene directory
- `--draft` — only the USD and pictures without physics
- `--steps STEPS` (default: `240`)
- `--gif`
- `--orbit ORBIT` (default: `24`)
- `--force` — open a scene over the draw budget anyway

## agentic-sim-world-gen auto-fix

turn the automatic fixes on / off for a scene (on applies them now)

```
agentic-sim-world-gen auto-fix scene {on,off}
```

- `scene` — scene directory
- `{on,off}`

## agentic-sim-world-gen licenses

write LICENSES.md (attribution) for the selected assets

```
agentic-sim-world-gen licenses scene
```

- `scene` — scene directory

## agentic-sim-world-gen index

index a folder of third-party USD assets (cached; incremental)

```
agentic-sim-world-gen index folder [--rebuild] [--list]
```

- `folder`
- `--rebuild` — ignore the cache
- `--list` — print every asset

## agentic-sim-world-gen fit-photos

room size, openings and cameras from landmarks picked in several photos

```
agentic-sim-world-gen fit-photos file [-o OUT] [--depth] [--apply]
```

- `file` — request JSON (photos, openings, points, locate; see agentic_sim_world_gen.photo_fit)
- `-o, --out OUT` — folder for photo_fit.json
- `--depth` — fill depth at the pixels from <photo stem>.depth.npz (MoGe-2 in AGENTIC_SIM_WORLD_GEN_DEPTH_PYTHON; photos need `image`)
- `--apply, --no-apply` — write the room and cameras into the scene in --out (default: when --out is a scene folder)

## agentic-sim-world-gen plan

import a floor plan (.json/.dxf/.ifc) and preview it

```
agentic-sim-world-gen plan file [-o OUT] [--units {m,cm,mm}] [--storey STOREY] [--wall-layers WALL_LAYERS]
```

- `file`
- `-o, --out OUT` — output folder for plan.json / plan.svg
- `--units {m,cm,mm}` — DXF without $INSUNITS
- `--storey STOREY` — IFC storey name
- `--wall-layers WALL_LAYERS` — DXF wall layers, comma separated; patterns allowed ("E-B-CORE,E-B-SHEL*")
