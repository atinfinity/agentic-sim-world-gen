# agentic-sim-world-gen

[![CI](https://github.com/atinfinity/agentic-sim-world-gen/actions/workflows/ci.yml/badge.svg)](https://github.com/atinfinity/agentic-sim-world-gen/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/atinfinity/agentic-sim-world-gen)](LICENSE)
[![Release](https://img.shields.io/github/v/release/atinfinity/agentic-sim-world-gen)](https://github.com/atinfinity/agentic-sim-world-gen/releases)
[![Docs](https://img.shields.io/badge/docs-project%20page-blue)](https://atinfinity.github.io/agentic-sim-world-gen/)

English | [日本語](README.ja.md) | [Project page](https://atinfinity.github.io/agentic-sim-world-gen/)

An agent (Claude Code) builds an Isaac Sim world (USD) from a description in Japanese or English, a floor plan
or photos: it searches for assets, picks them, lays them out, checks the result with physics in Isaac Sim and
records the license of every asset. Assets come from [SimReady Central](https://huggingface.co/spaces/nvidia/simready-central)
(searched offline in an index built from NVIDIA's official SimReady repository), the Isaac Sim bundled assets, [Poly Haven](https://polyhaven.com/models) CC0 models, NVIDIA's Omniverse ArchVis assets and your own USD folders.

## Demo

[![Building a warehouse: Claude Code, the browser preview and the Isaac Sim check](docs/images/warehouse_demo.gif)](https://atinfinity.github.io/agentic-sim-world-gen/#demo)

This is one turn, asked in Japanese, with the waiting sped up: "Make a 24 m × 16 m warehouse. Put pallet racks in 4 rows with
aisles between them and cardboard boxes on the shelves; pallets and a forklift in the loading area at the front.
Check it with physics in Isaac Sim and sum up the licenses." Claude fills in the defaults, searches and lays out
everything at once, swaps the stocked racks for empty ones from the candidates (`select_asset`) and puts boxes on
the shelves (`set_fill`). The physics check in Isaac Sim 6.1 finds 2 boxes that slid and a forklift that moved:
Claude spaces the boxes out, tries three forklifts (their seat or handle parts come loose) and settles on a walk-behind
electric stacker, and the check passes (221 objects). It ends with the request checklist, the licenses (all
CC BY 4.0) and a view from 24 directions. Assets from **SimReady Central only**
(`AGENTIC_SIM_WORLD_GEN_SOURCES=simready-central`, `AGENTIC_SIM_WORLD_GEN_MDL=0`). A screen recording on Ubuntu
(Isaac Sim not opened, the check runs headless); the request and Claude's replies in the terminal are in Japanese, the captions are in English (English requests work the same). The GIF is a shortened cut; full video: [docs/videos/warehouse_demo.mp4](docs/videos/warehouse_demo.mp4).

![The warehouse that was built, seen from above: four rows of pallet racks with cardboard boxes, pallets and a forklift in the loading area](docs/images/warehouse_check.jpg)

Assets (all CC BY 4.0, details in [LICENSES.md](docs/images/warehouse_LICENSES.md)): "sm_rack_h3m_s02_01",
"sm_box_cardboard_b02_01" and "sm_vehicle_forklift_orange_a01_01" by NVIDIA
([nvidia/simready-assets](https://huggingface.co/datasets/nvidia/simready-assets)), "pallet" by ForgeCAD
([ForgeCAD/simready-assets](https://huggingface.co/datasets/ForgeCAD/simready-assets)),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

**New here? Start with [Getting Started](docs/en/getting-started.md)** (from the clone to opening a world in Isaac Sim).

## Prerequisites

- Claude Code: you need a subscription (Pro, Max and so on), a Claude Console account, or access through a supported cloud provider ([Claude Code quickstart](https://code.claude.com/docs/en/quickstart))
- Isaac Sim 6.1 on Ubuntu 22.04 or 24.04: [requirements](https://docs.isaacsim.omniverse.nvidia.com/6.1.0/installation/requirements.html) and [pip install](https://docs.isaacsim.omniverse.nvidia.com/6.1.0/installation/install_python.html)
- GPU: tested on an RTX 2080 Ti (11 GB). The resident Isaac Sim worker held 3.8–7.9 GB of GPU memory ([How it works, "Isaac worker"](docs/en/architecture.md#isaac-worker))
- Without Isaac Sim or a GPU you can still search, preview and write USD

> [!IMPORTANT]
> This is a personal project. It is not an official NVIDIA product and is not sponsored or endorsed by NVIDIA.
> Isaac Sim, Omniverse, SimReady and Replicator are trademarks of NVIDIA Corporation.

> [!CAUTION]
> Asset licenses differ per asset, and non-commercial ones (e.g. CC-BY-NC) can be picked. Check the
> `LICENSES.md` written for each scene before you use or share it. The Isaac Sim bundled assets are licensed
> by NVIDIA and are not covered by this repository's license; handing out a USD with assets packed in is
> redistribution.

> [!CAUTION]
> Do not use photos that show people as input.

## Overview

```mermaid
flowchart TB
  IN["<b>Input</b><br/>text (Japanese or English)<br/>floor plan: JSON / DXF / IFC / image<br/>photos"]
  CC["<b>Claude Code</b><br/>reads the request, decides which tools to call"]
  subgraph WG["agentic-sim-world-gen (this repository): MCP server + skill, the same operations from the CLI"]
    direction LR
    S["Search and pick assets"] --> L["Lay out<br/>relations, arrays, shelves"] --> V["Review in the browser<br/>thumbnails, layout plan"] --> U["Write the USD world<br/>and LICENSES.md"]
  end
  SRC["<b>Asset sources</b><br/>SimReady Central<br/>Isaac Sim bundled assets<br/>Poly Haven CC0<br/>Omniverse ArchVis<br/>your USD folders"]
  ISAAC["<b>Isaac Sim 6.1</b><br/>runs the check script:<br/>physics, screenshots"]
  IN --> CC
  CC -- "calls the tools" --> WG
  SRC -- "searched" --> WG
  WG -- "USD" --> ISAAC
  ISAAC -- "report: fix and check again" --> CC
  style WG fill:#536dfe14,stroke:#536dfe,stroke-width:3px
  classDef repo fill:#536dfe2e,stroke:#536dfe
  classDef input fill:#9e9e9e26,stroke:#9e9e9e,stroke-dasharray:5 5
  classDef claude fill:#d977572e,stroke:#d97757,stroke-dasharray:5 5
  classDef assets fill:#e3a0082e,stroke:#e3a008,stroke-dasharray:5 5
  classDef isaac fill:#76b9002e,stroke:#76b900,stroke-dasharray:5 5
  class S,L,V,U repo
  class IN input
  class CC claude
  class SRC assets
  class ISAAC isaac
```

Blue with a thick frame: this repository. Dashed: outside it (orange: Claude Code, yellow: asset sources, green: Isaac Sim, gray: your input).

## Features

One run end to end (the example in [Getting Started](docs/en/getting-started.md#4-your-first-world-with-claude-code); ②–④ are real screens):

![From request to world: ask in words, look at the candidates and pick, lay out by relations and check, physics check in Isaac Sim, scene.usda and LICENSES.md](docs/images/overview_storyboard.jpg)

- **MCP server + skill for Claude Code** (69 tools); the same operations from the CLI `agentic-sim-world-gen`
- Input: text (rooms, warehouses, outdoor sites), floor plans (JSON / DXF / IFC, or traced from an image) and photos
- Layout: relations (against a wall, in front of, next to, on, facing), arrays (rack rows with aisles), stocking shelves, overlap / out-of-room / door clearance checks
- Look: floor and wall materials (Isaac Sim MDL or CC0 PBR), lighting presets, moods, outdoor ground / roads / buildings / sky
- Review: candidate thumbnails and a layout plan in a browser preview; physics check and screenshots in Isaac Sim 6.1 (headless or live)
- People: opt-in `actors: true` bakes a navmesh over the floor and gives objects with a `seat` a Sit effector for
  `omni.anim.behavior` characters; nothing is written unless asked ([People: walking and sitting](#people-walking-and-sitting))
- Synthetic data with Replicator: RGB, 2D boxes, segmentation, depth (COCO / KITTI)
- For robotics: `nav_map` writes a 2D map for robots (Nav2 `map.pgm` + `map.yaml`) and the area reachable from the doors, plus a Gazebo world of the same scene (`world.sdf`). For raised floors and outdoor sites it also writes a 3D point cloud (`.pcd`) and an OctoMap (`.bt`) with `map_3d=true` ([How it works, "Other Isaac Sim jobs"](docs/en/architecture.md#other-isaac-sim-jobs))
- Licenses: source and license of every asset recorded in the USD and in `LICENSES.md`

Objects are placed by relation, not by coordinates; the solver works out the position and the direction, and keeps
them when an asset is swapped for one of another size:

![Layout relations: against_wall, in_front_of, next_to, on, facing, array](docs/images/layout_relations.svg)

When no asset fits, a close one is used instead and reported. There is no 3D generation (see
[Limitations and known issues](#limitations-and-known-issues)). Your own asset folders can be added with `local:`
(see [Your own USD folders](#your-own-usd-folders)).

## Tested on

| | Tested | Not tested |
|---|---|---|
| Isaac Sim | 6.1 pip install, Ubuntu 24.04, RTX 2080 Ti | the standalone (binary) build, other versions, Windows |
| The rest (search, preview, USD) | Ubuntu 24.04 (Python 3.14), macOS on Apple Silicon (Python 3.12) | Windows |

Operations that use Isaac Sim need Ubuntu. For what to expect without a GPU, see [Limitations and known issues](#limitations-and-known-issues).

## Install

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/atinfinity/agentic-sim-world-gen.git
cd agentic-sim-world-gen
uv sync --extra usd --extra hf --extra mcp --extra dev
source .venv/bin/activate
```

For a stable version, check out a release tag (`git clone --branch v0.2.0 ...` or `git checkout v0.2.0`); `main` is under development. Changes per release: [CHANGELOG.md](CHANGELOG.md).

1. Install Isaac Sim 6.1 (only for the physics check, screenshots and synthetic data). For the pip version, run `pip install "isaacsim[all,extscache]==6.1.0.0"` in a dedicated venv, not the `.venv` above. Steps: [docs/en/use-local.md](docs/en/use-local.md)
2. Tell the tool where Isaac Sim is. If you unpacked it in `~/isaacsim` you need nothing; otherwise set `ISAACSIM_PATH`, or, for the pip version, `ISAACSIM_PYTHON` (its python).
   To run it non-interactively, also set `OMNI_KIT_ACCEPT_EULA=YES`. The other environment variables are in [Getting Started "3. Environment variables"](docs/en/getting-started.md#3-environment-variables)
3. Run it:

```bash
agentic-sim-world-gen resolve examples/study_room.json -o out/study   # search -> candidates.html, layout.svg
agentic-sim-world-gen compose out/study/scene.resolved.json              # -> out/study/scene.usda
agentic-sim-world-gen check out/study                                    # physics check in Isaac Sim (Linux)
```

Install usd-core only in this venv, never in Isaac Sim's Python.

## Using it from Claude Code (MCP)

Create a workspace outside the repository with `agentic-sim-world-gen workspace <dir>`, start `claude` there and ask,
e.g. "Make a 10 m² study with a desk, a chair and a bookshelf" ([Getting Started](docs/en/getting-started.md#4-your-first-world-with-claude-code)).
The workspace's `.mcp.json` registers the `agentic-sim-world-gen` MCP server; you approve it the first time, and
`.claude/skills/world-gen` is the skill.
Starting `claude` inside the repository also works (it uses the `.mcp.json` at the repository root), but it reads the development CLAUDE.md every turn, so it costs more and is not recommended.
To use it from another directory: `claude mcp add agentic-sim-world-gen -- /path/to/repo/.venv/bin/agentic-sim-world-gen-mcp`

Main tools (arguments for all 69 are in [.claude/skills/world-gen/tools.md](.claude/skills/world-gen/tools.md)):

| Tool | What it does |
|---|---|
| search_assets | Search assets in SimReady Central, the Isaac bundle, Poly Haven, ArchVis and your folders (English queries plus synonyms, size filters, re-ranked by match score) |
| plan_questions | The questions that change the result most for a given place, with their defaults (build the draft with the defaults first, ask later) |
| create_scene | From a SceneSpec to a draft in one call: candidate search and preview, plus USD output and a no-physics render if the layout has no problems |
| show_gallery / start_from_example | Lay out examples and past scenes as layout plans / start from one you pick (when the request is vague) |
| set_purpose | Apply the defaults for a purpose (demo / amr / manipulation / sdg): density, robot aisle width and so on |
| open_preview | Open the browser preview (refreshed on every tool call; move objects on the layout plan, pick candidates, leave notes) |
| get_scene | The state: candidates, selection, layout problems, preview path |
| view_candidates | Return candidate thumbnails (Claude looks at them and picks) |
| select_asset / research_object | Swap a candidate / search again with a different query |
| set_layout | Place by relation (against a wall, in front of, next to, on, facing); position and direction are computed |
| set_array | Repeated placement (rack rows with aisles, rows of desks); each block is laid out by `layout` |
| set_fill | Stock shelves, refrigerated cases and showcases with products (tiers, width, columns) |
| propose_layouts / choose_layout | Offer 2 to 4 layout options to compare / pick one |
| set_room | Room size, floor and walls (preset, color, texture, MDL), lighting preset, ceiling, doors and windows (`openings`), floor plan (`plan_file`) |
| set_room (outdoor) | Outdoor sites (`outdoor`, `areas` such as roads and sidewalks, `buildings`, `sky`) |
| import_floor_plan | Read a floor plan (JSON / DXF / IFC) and write plan.json and plan.svg. IFC furniture comes back as a draft of objects. For an image or PDF, the agent traces it into JSON |
| set_variants / set_screen | Choose an asset variant (light on/off, a signage `Screen` on/off, ...) / show any image on a signage screen (the source goes into LICENSES.md) |
| move_object / add_object / remove_object | Place by hand, add or remove objects (add_objects / move_objects do it in bulk) |
| fill_windows | Put window assets and curtains or blinds into empty window openings |
| moods / apply_mood | List the moods that suit a place / apply floor, wall and lighting together |
| select_surface / set_tint | Pick a floor or wall material candidate / recolor an object |
| set_assumptions / check_request | Record what was decided (stated or assumed) / check each item of the request against the scene |
| compose_scene | Write scene.usda |
| view_fronts | Render each object from its assumed front in Isaac Sim to check orientation (Ubuntu only; fill products excluded; narrow it with `ids`) |
| check_in_isaac | Physics check plus screenshots in Isaac Sim, headless (Ubuntu only). `live=true` checks on the screen of a running Isaac Sim; `draft=true` renders the no-physics draft |
| finish | The finishing pass in one call: write USD (if stale), physics check, check against the request, licenses. It stops if something needs fixing |
| set_collider | Give an asset with no collision shape an invisible collider: a box, or the shape that is seen |
| set_input / compare_photo | Record the source and camera of an input photo / render from the same viewpoint and show it side by side (Ubuntu only) |
| fit_photos | With several photos of one room, solve the room size, openings and each camera from landmarks in the photos |
| place_from_photos / measure_photo | Place objects whose positions were found from photos / compare a photo with dimensions |
| nav_map | A 2D map for robots (Nav2 `map.pgm` + `map.yaml`) and the area reachable from the doors, and a Gazebo world (`world.sdf`). With `map_3d=true` also a 3D point cloud and an OctoMap |
| slam_eval | Scores a map made by SLAM against the true map: the scene cut at the height of the LiDAR ([ROS 2](docs/en/use-ros2-maps.md#make-a-slam-map-and-score-it)) |
| make_building | Stacks finished scenes as floors and joins them with an elevator that a Nav2 robot can ride ([ROS 2](docs/en/use-ros2-facility.md#take-an-elevator-to-another-floor)) |
| make_variants | Make variants of a finished scene (assets, layout, materials, sizes) |
| `agentic-sim-world-gen moved-copies` (CLI) | Copies of a scene in which only the furniture moved and the map stayed, [to try Nav2 with an old map](docs/en/use-ros2-experiments.md#nav2-with-an-old-map-after-furniture-has-moved) |
| `agentic-sim-world-gen language-tasks` / `language-score` (CLI) | Instructions such as "Go to the kitchen." made from a scene with their answers, [to score an agent that drives the robot](docs/en/use-ros2-experiments.md#score-an-agent-that-follows-instructions-in-words) |
| generate_data | Synthetic data with Replicator (RGB, 2D boxes, segmentation, depth; COCO / KITTI too), randomizing camera, lighting and floor/wall colors (Ubuntu only) |
| license_report | Tally the licenses of the assets used, attribution and warnings; write LICENSES.md |

Scenes are saved in `$AGENTIC_SIM_WORLD_GEN_OUT/<name>/` (default `~/agentic_sim_world_gen_scenes`).

## Asset sources

Choose where to search with `AGENTIC_SIM_WORLD_GEN_SOURCES` (default `simready-central,isaac,polyhaven,archvis`).

| Name | What it is | How it is searched |
|---|---|---|
| `simready-central` | [SimReady Central](https://huggingface.co/spaces/nvidia/simready-central) (Hugging Face) | Searched offline in the bundled index `src/agentic_sim_world_gen/data/simready_central.jsonl.gz`. The USD stays on Hugging Face and is fetched only when a scene is composed (see the note below) |
| `isaac` | Isaac Sim bundled assets | Searched offline in the bundled index `src/agentic_sim_world_gen/data/isaac_6.1.jsonl.gz` (rebuild: `python scripts/build_isaac_index.py --bbox-props`) |
| `polyhaven` | Poly Haven CC0 3D models | Searched offline in the bundled index. The 1k USD is fetched and copied into the scene folder only when a scene is composed |
| `archvis` | NVIDIA Omniverse ArchVis assets (home furniture, tableware and decor, office seating and tables, warehouse racks) | Searched offline in the bundled index; the USD is referenced on NVIDIA's public S3. The files have no physics, so they get a box collider (see the note below) |
| `usdcraft` | Objects of NVIDIA's [USDCraft-10K](https://huggingface.co/datasets/nvidia/USDCraft-10K) (appliances and furniture with working doors and drawers) and [USDCraft-Daily-10K](https://huggingface.co/datasets/nvidia/USDCraft-Daily-10K) (clothes, bedding, bags, cables; soft objects keep a fixed shape), 10,000 each, Apache-2.0 | Not a default: add it with `AGENTIC_SIM_WORLD_GEN_SOURCES=+usdcraft`. Searched offline in the bundled indexes; an object is downloaded when the scene is composed (earlier when its shape is needed to place something, such as a shelf to stock) and copied into the scene folder. Most USDCraft-10K sizes come from the dataset's text descriptions, not from the geometry, so check the size in the picture |
| `artvip` | 540 objects of X-Humanoid's [ArtVIP](https://huggingface.co/datasets/X-Humanoid/ArtVIP) (furniture, appliances, tools and medical equipment whose doors, drawers, lids and buttons move), Apache-2.0 | Not a default: add it with `AGENTIC_SIM_WORLD_GEN_SOURCES=+artvip`. Searched offline in the bundled index; the USD is referenced on Hugging Face, pinned to a commit. See the note below |
| `local:<dir>` | Your own USD folder | An index built by `agentic-sim-world-gen index` (below) |

- The `simready-central` index was built from the submissions of NVIDIA's official SimReady repository (Apache-2.0, pinned to a commit). Assets under a non-commercial license (such as CC BY-NC) are left out. Rebuild it with `python scripts/build_simready_index.py --submissions <clone of simready-central>/submissions --bbox --reuse src/agentic_sim_world_gen/data/simready_central.jsonl.gz` (`--reuse` keeps the rows whose commit did not change). Origin and license: `NOTICE`.
- `archvis`: NVIDIA's download page says the assets are free to use within your own projects and says nothing about passing the files on. Check before you distribute a scene with the assets in it. Rebuild the index with `python scripts/build_archvis_index.py` (it downloads about 8 GB of USD).
- `artvip`: the dataset fastens every object to the world, small ones too, so none can be picked up (accessories without a joint, such as the pillows of a bed, are loose). Doors and drawers start shut. Drawers and doors with upright hinges stay where they are opened; doors with level hinges (an oven), lids and buttons spring back. With ROS 2, `set_entity_state`, [`open_eval`](docs/en/use-ros2-experiments.md#open-a-drawer-or-a-door) and [`fetch_eval`](docs/en/use-ros2-experiments.md#take-an-object-out-of-a-refrigerator) open them. Nothing moves on an object that is `fixed`, stocked by `fill` (add `fixed: false` to keep it moving) or hung on a wall or ceiling. Rebuild the index with `python scripts/build_artvip_index.py --cache <dir>` (it downloads about 5 GB of USD).
- If you keep the Isaac assets locally or on Nucleus, set `ISAAC_ASSETS_ROOT` to their root (the parent of `Isaac/`). Unset, the public URL is used.
- Floor and wall materials come from an index of the Isaac Sim MDL and CC0 PBR (ambientCG, Poly Haven). `AGENTIC_SIM_WORLD_GEN_MDL=0` skips the MDL search and `AGENTIC_SIM_WORLD_GEN_PBR=0` skips the PBR search.
- The bundled indexes (`src/agentic_sim_world_gen/data/*.gz`) are lists of asset names, sizes and URLs and do not contain the assets themselves (origin: [NOTICE](NOTICE)).

### Your own USD folders

Add a folder to the default sources with `AGENTIC_SIM_WORLD_GEN_SOURCES=+local:/data/usd_assets`.
`agentic-sim-world-gen index /data/usd_assets --list` builds the index and shows what is in it (the first run reads every file, so it takes a while; later runs read only what changed).
The license is guessed from the LICENSE / COPYING file in the folder. To make it certain, put an `agentic-sim-world-gen.json` in the folder (the nearest one wins):

```json
{"license": "CC-BY-4.0", "author": "ACME", "tags": ["kitchen"], "exclude": ["*_lod*.usd"]}
```

Folders of SimReady-format assets (with an `asset.json`) are read for that information too.

## Floor plans, outdoor, people and live mode

### Floor plans

Read one with `agentic-sim-world-gen plan examples/plans/1ldk.json -o out/1ldk_plan` (DXF needs the extra `dxf`, IFC needs `ifc`: add `--extra dxf --extra ifc` to `uv sync`).
Set the resulting plan.json as `room.plan_file` and objects can be placed against the walls zone by zone, the area in front of a door stays clear, and the USD walls get openings.
The format is in the docstring of `src/agentic_sim_world_gen/scene/plan.py`.
IFC furniture is replaced with assets at the BIM position and orientation.

### Outdoor

With `room.outdoor=true`, width × depth becomes the site. You can place two kinds of things:

- areas: roads, sidewalks, grass and so on. They work as zones for placing against an edge (a sidewalk has curb height; nothing is placed on a road)
- buildings: buildings (boxes)

Lighting is morning / sun (midday) / overcast / dusk (evening) / street_night, and the sky uses an HDRI bundled with Isaac Sim (pass a path in `sky` to use your own HDR). Example: `agentic-sim-world-gen resolve examples/outdoor_yard.json -o out/outdoor_yard`.

### People: walking and sitting

Put `"actors": true` in the spec and `compose` ends by adding a navmesh (a `NavMeshVolume` over the whole floor, `excludeRigidBodies=0`, `agentMinRadius=0.15`).
Objects with `"seat": {"spots": 1|2, "hips_z": 0.52}` (1 for a chair, 2 for a booth) get an `omni.anim.behavior` `Sit` effector.
Seat objects become `fixed` (they do not move). If you specify nothing, nothing changes.
To drive several robots at the same time, see [Several robots at once](docs/en/use-ros2-experiments.md#several-robots-at-once).
To test Nav2 while people walk about, see [Nav2 among walking people](docs/en/use-ros2-experiments.md#nav2-among-walking-people).
To search for scenes in which Nav2 fails and keep them as tests, see [Find a small scene in which Nav2 fails](docs/en/use-ros2-experiments.md#find-a-small-scene-in-which-nav2-fails-and-keep-it-as-a-test).

### Live mode

Start Isaac Sim with `--enable isaacsim.code_editor.python_server`, and `agentic-sim-world-gen check out/study --live` (`live=true` in MCP)
opens the scene on that screen, runs the physics and selects the objects that have problems (about 8 s from the second time; headless takes about 32 s every time).
If Isaac Sim is not running, it falls back to headless. The address is `AGENTIC_SIM_WORLD_GEN_ISAAC_LIVE` (default `127.0.0.1:8226`).
python_server runs arbitrary code, so never let it listen on anything but 127.0.0.1.

## Limitations and known issues

- Operations that use Isaac Sim (`check_in_isaac`, `view_fronts`, `generate_data`, `compare_photo` and so on) need Ubuntu. On a Mac or PC without a GPU you get search, preview and USD output: [Getting Started "1. Requirements"](docs/en/getting-started.md#1-requirements)
- Only Isaac Sim 6.1 installed with pip (Ubuntu 24.04) has been tested. The standalone build, other versions and Windows have not: [Tested on](#tested-on)
- When no asset fits, a close one is used and the substitution is reported. There is no 3D generation: [Getting Started "4. Your first world with Claude Code"](docs/en/getting-started.md#4-your-first-world-with-claude-code)
- A floor plan given as an image or PDF is traced into JSON by the agent; automatic import covers JSON / DXF / IFC only: [Getting Started "6. Other inputs"](docs/en/getting-started.md#6-other-inputs)
- The resident Isaac Sim worker uses several GB of GPU memory even while idle: [How it works, "Isaac worker"](docs/en/architecture.md#isaac-worker)
- Results with a cheaper model (`--model sonnet`) have not been compared: [Getting Started "4. Your first world with Claude Code"](docs/en/getting-started.md#4-your-first-world-with-claude-code)
- The live-mode python_server executes arbitrary code, so keep it on 127.0.0.1: [Live mode](#live-mode)

## Guides

To use it:

| Guide | |
|---|---|
| [Getting Started](docs/en/getting-started.md) | from the install to your first world |
| [Everything on one machine](docs/en/use-local.md) | Ubuntu with an RTX GPU and a screen (live mode too) |
| [Over ssh](docs/en/use-ssh.md) | the GPU machine is an Ubuntu box on the LAN; you use ssh and a browser from a Mac or similar |
| [In the cloud](docs/en/use-cloud.md) | a cloud GPU instance with no display; you use ssh and a browser from your own computer |
| [Use with ROS 2](docs/en/use-ros2.md) | preview: put a TurtleBot3, a Nova Carter, a Ridgeback with a Franka arm, an iw.hub that lifts carts or your own URDF robot into a scene, write a ROS 2 Jazzy package and run Nav2 in Isaac Sim |
| [CLI reference](docs/en/cli.md) | every subcommand and its arguments (generated from the parser) |

To change the code:

| Guide | |
|---|---|
| [How it works](docs/en/architecture.md) | the flow, data, search, layout, checks, USD, Isaac Sim, the conversation and rooms from photos, with diagrams |
| [Contributing](docs/en/contributing.md) | setup, tests, where things are, pull requests, the project page, GitHub Actions |

The Japanese versions are in [docs/](docs/getting-started.md).

## License

The code is under the [Apache License 2.0](LICENSE) (see [NOTICE](NOTICE)). Not covered by it:

- **Assets** are not included. A generated world refers to assets that keep their own licenses (the scene's `LICENSES.md`).
- **Images** (`docs/images`, `src/agentic_sim_world_gen/data/moods`) show assets under their own licenses (the demo's attribution is above).
- **Bundled indexes** (`src/agentic_sim_world_gen/data/*.gz`) are lists of names, sizes and URLs; their origin is in [NOTICE](NOTICE).
- **Example photos** (`examples/photos`) are CC0 from Wikimedia Commons ([SOURCES.md](examples/photos/SOURCES.md)).
- **Optional dependency**: IFC import (extra `ifc`) uses [IfcOpenShell](https://ifcopenshell.org/), LGPL-3.0-or-later (imported, not bundled).
- **Optional models** (not bundled; downloaded only when you allow it): [SigLIP 2](https://huggingface.co/google/siglip2-so400m-patch14-384) for the taste check (Apache-2.0), [MoGe-2](https://huggingface.co/Ruicheng/moge-2-vits-normal) for photo depth (MIT).

Contributions: [Contributing](docs/en/contributing.md). Security: [SECURITY.md](SECURITY.md).
