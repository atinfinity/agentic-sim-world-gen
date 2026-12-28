# Getting Started

From `git clone` to opening your first world in Isaac Sim (about 15 minutes, not counting the Isaac Sim install).

## 0. Where to run it

In all three setups, Isaac Sim, Claude Code and agentic-sim-world-gen are installed on the GPU machine (Ubuntu + RTX). The difference is whether you work on the GPU machine's own screen and keyboard, over ssh from another PC, or on a GPU instance you rent in the cloud.

```mermaid
flowchart TD
  q1{"An Ubuntu + RTX<br/>GPU machine?"} -- "No" --> q0{"Rent a<br/>cloud GPU?"}
  q0 -- "Yes" --> cloud["3. In the cloud<br/>ssh and a browser locally"]
  q0 -- "No" --> nogpu["Search, preview, USD only<br/>(no check)"]
  q1 -- "Yes" --> q2{"Where do you<br/>work from?"}
  q2 -- "its own screen<br/>and keyboard" --> local["1. All local<br/>live check too"]
  q2 -- "another PC<br/>over ssh" --> ssh["2. Over ssh<br/>ssh and a browser locally"]
```

| Setup | GPU machine | What you see locally | Live mode | Guide |
|---|---|---|---|---|
| 1. All local | Your own Ubuntu + RTX machine (with a display) | The Isaac Sim window, the preview, the terminal | Available | [use-local.md](use-local.md) |
| 2. Over ssh | An Ubuntu + RTX machine on the LAN, etc. (no display needed) | The ssh terminal and the preview in a browser (`ssh -L`) | Not available (headless) | [use-ssh.md](use-ssh.md) |
| 3. In the cloud | A cloud GPU instance (no display) | Same as 2 | Not available (headless) | [use-cloud.md](use-cloud.md) |

The sections below apply to all three setups (install, environment variables, workflow, output).

## 1. Requirements

| What you need | Used for |
|---|---|
| Ubuntu + RTX GPU, Isaac Sim 6.1 (tested with the pip version; the standalone `python.sh` is untested) | Physics checks, screenshots, photo comparison, synthetic data |
| Python 3.12 or later, [uv](https://docs.astral.sh/uv/) | agentic-sim-world-gen itself (search, preview, USD output) |
| [Claude Code](https://claude.com/claude-code) | Building scenes from natural-language instructions (MCP server + skill) |
| ffmpeg (optional; Ubuntu `apt install ffmpeg`, Mac `brew install ffmpeg`) | Recording the physics check as a GIF (`check --gif`) |

On a Mac or PC without a GPU you can still search, preview and write USD. Only the operations that need Isaac Sim fail, with "Isaac Sim not found".

## 2. Install

```bash
git clone https://github.com/atinfinity/agentic-sim-world-gen.git
cd agentic-sim-world-gen
uv sync --extra usd --extra hf --extra mcp --extra dev   # for floor plans add --extra dxf --extra ifc
source .venv/bin/activate
```

`uv sync` creates `.venv` with the versions in `uv.lock` and installs this repository in editable mode (uv picks a Python that fits `requires-python`, 3.12 or later).
To add an extra later, run `uv sync` again with every `--extra` you use (extras you leave out are removed from `.venv`).

**Install usd-core only into `.venv`.** Do not pip install anything into Isaac Sim's Python (`python.sh` or the pip version's venv).
Isaac Sim ships its own pxr, and mixing the two breaks it.

## 3. Environment variables

| Variable | Default | Description |
|---|---|---|
| `ISAACSIM_PATH` | `~/isaacsim` | Folder of the standalone Isaac Sim (untested), where `python.sh` lives |
| `ISAACSIM_PYTHON` | none | Python of the pip-version Isaac Sim venv (takes priority over `ISAACSIM_PATH` when set) |
| `OMNI_KIT_ACCEPT_EULA` | none | `YES` accepts the NVIDIA Omniverse EULA (required to run Isaac Sim non-interactively) |
| `AGENTIC_SIM_WORLD_GEN_OUT` | `~/agentic_sim_world_gen_scenes` | Where scenes made through MCP (Claude Code) are saved |
| `AGENTIC_SIM_WORLD_GEN_EXAMPLES` | `examples/` in the repository | Folder of SceneSpecs shown in the example gallery (`show_gallery`) |
| `AGENTIC_SIM_WORLD_GEN_SOURCES` | `simready-central,isaac,polyhaven,archvis` | Asset sources. `+local:/data/usd` adds your own folder to the defaults (a list without `+` replaces them; `default` means the 4 defaults). `polyhaven` (CC0 models) is fetched only when used. `archvis` (NVIDIA's ArchVis assets) is referenced on its public S3 URL. `+usdcraft` adds USDCraft-10K (appliances and furniture with working doors and drawers) and USDCraft-Daily-10K (clothes, bedding, bags and other everyday objects), which are not defaults. `+artvip` adds ArtVIP (furniture, appliances and medical equipment with working doors, drawers and buttons), not a default either |
| `AGENTIC_SIM_WORLD_GEN_ARCHVIS_INDEX` | bundled index | Replacement for the ArchVis index (rebuild with `scripts/build_archvis_index.py`) |
| `AGENTIC_SIM_WORLD_GEN_USDCRAFT_INDEX` | the two bundled indexes | Replacement for the USDCraft-10K and USDCraft-Daily-10K indexes (rebuild with `scripts/build_usdcraft_index.py` and `scripts/build_usdcraft_daily_index.py`). When set, only that file is read |
| `AGENTIC_SIM_WORLD_GEN_ARTVIP_INDEX` | bundled index | Replacement for the ArtVIP index (rebuild with `scripts/build_artvip_index.py`) |
| `AGENTIC_SIM_WORLD_GEN_POLYHAVEN_INDEX` | bundled index | Replacement for the Poly Haven model index (rebuild with `scripts/build_polyhaven_models_index.py`) |
| `AGENTIC_SIM_WORLD_GEN_MDL` | `1` | `0` stops using Isaac Sim's bundled MDL for floor, wall and ceiling materials (CC0 PBR or plain colors only). Use it with `isaac` removed from the sources when images must not show bundled assets |
| `ISAAC_ASSETS_ROOT` | public S3 | Root of the Isaac Sim bundled assets if you keep them locally or on Nucleus (the parent of `Isaac/`) |
| `AGENTIC_SIM_WORLD_GEN_ISAAC_LIVE` | `127.0.0.1:8226` | Address for live check ([use-local.md "Live mode"](use-local.md#live-mode-this-setup-only)) |
| `AGENTIC_SIM_WORLD_GEN_PREVIEW` | `127.0.0.1:8765` | HTTP server for the preview (about the port, see below the table) |
| `AGENTIC_SIM_WORLD_GEN_BROWSER` | `xdg-open` / `open` | Command that opens the preview (e.g. `chromium --app={url}`). In a shell without a display it does not open anything and returns the URL |

Note on `AGENTIC_SIM_WORLD_GEN_PREVIEW`: if the port is in use, the server takes the port the same output folder used last time, and if that is in use too, the next free one. It remembers the port in `~/.cache/agentic-sim-world-gen/preview_ports.json`, so you do not have to set up the ssh tunnel again.
With `0.0.0.0`, others on the same network can see the preview. Open it by IP address: a domain name or mDNS name, a port forward that uses a domain name (such as Codespaces) and a proxy send a Host that does not match, and get 403. `ssh -L` and the port forward of desktop VS Code open it as `localhost`. Expose it only on a network you trust.

Example (pip version):

```bash
export ISAACSIM_PYTHON=~/isaacsim_venv/bin/python
export OMNI_KIT_ACCEPT_EULA=YES
```

## 4. Your first world with Claude Code

Create a workspace folder and start Claude Code in it:

```bash
agentic-sim-world-gen workspace ~/agentic-sim-world-gen-ws
cd ~/agentic-sim-world-gen-ws && claude
```

`workspace` creates these in the folder:

- `.mcp.json` (the agentic-sim-world-gen MCP server)
- the world-gen skill (a link into the repository)
- a short CLAUDE.md
- a hook that keeps the reply language after the conversation is compacted
- a hook that checks that the progress notes and the final report were written in the user's language

Scenes go to `~/agentic-sim-world-gen-ws/scenes`.

`.mcp.json` sets `AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER=1`. Isaac Sim stays up, so check and compare_photo are faster from the second call on (compare_photo about 90 → 70 s).

- While it waits, it holds several GB of GPU memory (it stops by itself before MoGe's monocular depth runs).
- To turn it off, use `--env AGENTIC_SIM_WORLD_GEN_ISAAC_WORKER=0`. The value in `.mcp.json` wins, so a shell variable does not turn it off.

Create the workspace **outside the repository** (creating it inside is an error). Starting `claude` inside the repository also works,
but then it reads the development CLAUDE.md on every turn: that costs more and the conversation gets compacted sooner.

Options of `workspace`:

| Option | |
|---|---|
| `--out <dir>` | where scenes are saved (or `AGENTIC_SIM_WORLD_GEN_OUT`) |
| `--env NAME=value` | environment variables for the MCP server, e.g. `--env AGENTIC_SIM_WORLD_GEN_SOURCES=simready-central,isaac,local:/path`. Claude Code's own environment is passed through too |
| `--allow-tools` | skip the permission prompts for agentic-sim-world-gen tools |
| `--model sonnet` | the Claude Code model for this folder (for building with a cheaper model; output quality has not been compared yet) |
| `--copy-skill` | copy the skill instead of linking it (a link is updated by `git pull`) |
| `--force` | replace files whose contents differ |

On first start, approve the `agentic-sim-world-gen` MCP server in `.mcp.json` (the world-gen skill loads automatically). Then just ask:

> Make a 10 m² study. A desk and a chair, and a bookshelf against the wall.

Japanese works too, e.g. 「6畳の書斎を作って。机と椅子、壁際に本棚」 (the same request).

Claude goes through these steps (2–3 minutes, about $1 in API cost per run). Questions come after it shows the draft (`draft` of `check_in_isaac`, step 5). There are three exceptions, where it asks first: the request does not fit the chosen assets (`conflicts`, for example it will not fit in the room), an item listed in `ask_now` such as the location, and when you asked it to ask first (`ask_first`).
In short: `create_scene` runs steps 1–5 (writing the USD and rendering the draft) in one call and shows the draft. Once you say it is fine, `finish` runs steps 6–7 in one call. `finish` writes the USD again only if scene.usda is older than the current scene:

```mermaid
flowchart TD
  ask(["Ask"]) --> cs
  subgraph cs["create_scene (1-5)"]
    direction LR
    a1["Fill in defaults"] --> a2["Search assets"] --> a3["Lay out, check"] --> a4["Write the USD<br/>Render a draft"]
  end
  cs --> look{"Anything<br/>to change?"}
  look -- "Yes: ask in words or move things in the preview" --> cs
  look -- "Looks good" --> fin
  subgraph fin["finish (6-7)"]
    direction LR
    f1["Physics check in Isaac Sim<br/>(fix what fell, re-check)"] --> f2["Check against the request<br/>licenses"]
  end
  fin --> done(["scene.usda, LICENSES.md"])
```

1. It fills in anything not in the request (size, floor, lighting, etc.) with defaults and does not ask first (`plan_questions`). It asks after showing the draft (the exceptions are the three above)
2. Turns the room and furniture into a SceneSpec and searches assets with English queries plus synonyms (`create_scene`). The preview opens in the browser here
3. Looks at the candidate thumbnails and picks one (`view_candidates`). If nothing fits, it substitutes something close and tells you
4. Places objects by relation (against the wall, in front of the desk, etc.). Checks for overlaps and objects outside the room
5. Writes the USD (`compose_scene`), shows a draft rendered without physics, and asks here what to change (`draft` of `check_in_isaac`).
   Say "go all the way to the end" and it does not stop (`create_scene` ends here)
6. (`finish` starts here) Physics check and screenshots in Isaac Sim (`check_in_isaac`). If anything fell over or sank, it fixes it and re-checks
7. Verifies each item of the request (`check_request`) and collects the licenses of the assets used (`license_report` → LICENSES.md)

You can keep refining with requests like "move the bookshelf to the wall opposite the window" or "swap the chair for a black one".
The scene is created in `$AGENTIC_SIM_WORLD_GEN_OUT/<name>/` (`scenes/<name>/` if you started from a workspace).

The flow of this example (②–④ are real screens; each is explained under "What the preview shows" below):

![From request to world: ask in words, look at the candidates and pick, lay out by relations and check, physics check in Isaac Sim, scene.usda and LICENSES.md](../images/overview_storyboard.jpg)

### What the preview shows

Keep the preview (preview.html; MCP `open_preview`, CLI `agentic-sim-world-gen preview <scene> --open`) open in a browser while you work.
It updates in place on every change (no reload, so no flicker).

![preview](../images/gs_preview.jpg)

(After asking Claude Code「6畳の書斎を作って。机と椅子、壁際に本棚を置いて」 (make a 10 m² study; a desk and a chair, and put a bookshelf against the wall) and finishing the Isaac Sim check. The "Match against the request", "Mood" and "Assumptions" sections at the top of the page are omitted.)

The preview UI is in Japanese; the Japanese labels are given in parentheses.

The parts of the page, from the top:

| Part of the page | What it shows |
|---|---|
| Layout problems | Objects that stick out, overlap or block a door. With none, a single line. A badge also says whether scene.usda is up to date |
| Layout plan | Drag objects to move them; select one and turn it with the handle (●). Double-click inside the room to leave a note about that spot (such as "put a trash can here"); outside the room the form does not open and the page asks you to double-click inside the room. Notes are saved with the scene, and Claude handles them when it opens the scene over MCP (a page opened from MCP says Claude will handle it on the next turn) |
| Layout plan (keys) | Tab to an object, arrow keys move it 0.05 m (Shift: 0.01 m), `[` and `]` turn it 15° (Shift: 1°), Esc cancels. It saves once, 0.6 seconds after the last key (or on Enter) |
| Isaac Sim check | The room after physics settles, with an "OK" (green) / "Needs fix" (要修正, red) badge; drag to rotate. Before the first check it names both the MCP tools and `agentic-sim-world-gen compose` / `agentic-sim-world-gen check`. On a PC without Isaac Sim it says so, and the step chip does not become "next" |
| Room editing | Change the room size (width, depth, ceiling height), the amount of small items and the lighting (brightness, color) in place |
| Mood | Pick floor, wall and lighting samples (folded; after a pick Claude looks for assets in similar colors; a page opened from MCP says "on the next turn") |
| Assumptions | What was decided without being asked (room size, floor, walls, lighting, each object's asset and position). Rows the request gave (指示どおり) and guesses (推測) are told apart, and "Wrong" (違う) sends how to fix one. Folded when every row is a guess and nothing was pointed out |
| History (変更履歴) | The operations done on this scene (newest first, up to 200). See the list below the table |
| Asset candidates | One row per object: thumbnail, asset name, license badge, and badges for substitutions and placement problems. Only the object being worked on is open. "Needs review only" (要確認のみ) is explained below. Each object can swap its candidate, be duplicated or be deleted ("Undo" brings it back) |
| Licenses and sources | A table by license, the sources and the version of each asset |

When the server cannot be reached for a while, the header says the connection is lost (接続が切れています, with the time of the last update). An error from a failed request stays until you press "Close" (閉じる).

About the history:

- "Undo" (取り消す) in the header goes back one version. "Restore this" (ここに戻す) on a row goes back to that version (up to the last 30 versions), after you confirm it.
- Each operation notes, in Japanese, what changed and how: asset, position and orientation, room size, floor, walls and lighting, and the number of placement problems.
- Objects that moved along because of a relation (such as the chair in front of the desk) are listed too.
- The changes from the latest operation also appear just below the header.

"Needs review only" in the asset candidates shows objects with a substitution, an unknown license, a non-commercial license or a placement problem.

The same folder also gets the candidate list and the layout plan as standalone files:

| candidates.html (candidate list; green frame = selected) | layout.svg (layout plan; arrows show the front) |
|---|---|
| ![candidates](../images/gs_candidates.jpg) | ![layout](../images/gs_layout.png) |

The Isaac Sim check photographs the room after physics settles into check.png:

![check](../images/gs_check.jpg)

It also photographs the room from 24 directions around it (check_orbit/; adds about 6 seconds; `orbit=0` / `--orbit 0` skips it).
On the preview page you can rotate this view by dragging (or with the ← → keys):

![orbit](../images/check_orbit.gif)

How to open the finished world in Isaac Sim, and "live mode", which runs check in the Isaac Sim window you already have open, are in [use-local.md](use-local.md#4-your-first-world).
How to open the preview over ssh (`ssh -L`) is in [use-ssh.md](use-ssh.md#3-your-first-world).

## 5. The same from the CLI

You can call the same processing without Claude Code by writing the SceneSpec (JSON) yourself. The commands and the files they write (every subcommand and its arguments: [cli.md](cli.md)):

```mermaid
flowchart TD
  spec["SceneSpec<br/>examples/*.json"] -- "resolve" --> r["scene.resolved.json<br/>candidates.html<br/>layout.svg"]
  r -- "compose" --> u["scene.usda"]
  u -- "check" --> c["check.json, check.png<br/>check_orbit/"]
  r -- "licenses" --> l["LICENSES.md"]
  r -. "edit, then preview" .-> r
```

```bash
agentic-sim-world-gen search "office chair" --limit 5                 # search only
agentic-sim-world-gen resolve examples/study_room.json -o out/study   # shows progress as [1/3] to [3/3] (about 50 s on the same example)
#   out/study/scene.resolved.json  scene with candidates (selected and position are editable)
#   out/study/candidates.html      candidate list
#   out/study/layout.svg           layout plan
agentic-sim-world-gen preview out/study/scene.resolved.json            # rebuild the preview after editing
agentic-sim-world-gen preview out/study --open                         # open preview.html in the browser; auto-updates on every change (--serve gives only the URL, no browser)
agentic-sim-world-gen compose out/study/scene.resolved.json            # -> out/study/scene.usda
agentic-sim-world-gen compose out/study/scene.resolved.json --localize -o out/study/scene_local.usda   # download assets into this machine's cache and reference them by absolute path (nothing is copied next to the USD)
agentic-sim-world-gen check out/study                                  # physics + screenshots in headless Isaac Sim (about 32 s)
agentic-sim-world-gen licenses out/study                               # -> out/study/LICENSES.md
agentic-sim-world-gen finish out/study                                 # compose (if stale), check, match against the request and licenses in one go (same as MCP finish)
```

The about 32 s (check) and about 50 s (resolve) were measured on a tested GPU machine with `examples/study_room.json`.

To run the whole conversation without a terminal session (a quick check that the MCP flow works on a new machine), use `claude -p` from the repository:

```bash
claude -p "<request>" --mcp-config .mcp.json --strict-mcp-config --allowedTools "mcp__agentic-sim-world-gen__*" Read Skill
```

Examples of scene files are in `examples/`. Their format, and calling the Isaac Sim check script directly, are in
[Contributing](contributing.md#2-where-things-are).

## 6. Other inputs

Besides text, you can build from floor plans and photos.

| Input | Example | Details |
|---|---|---|
| Floor plan (JSON / DXF / IFC) | `agentic-sim-world-gen plan examples/plans/1ldk.json -o out/1ldk_plan`, then set it as `room.plan_file`. Or ask: "Use 1ldk.json, with a sofa in the LDK and a low table in the Japanese-style room" | [Data](architecture.md#2-data), `src/agentic_sim_world_gen/scene/plan.py` |
| Floor plan (image / PDF) | Give Claude the image; it traces it into JSON (units in px, plus the image as an underlay) | [plans.md in the skill](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/.claude/skills/world-gen/plans.md) |
| Photos | "Make the room in examples/photos/living_room.jpg". The source is in the neighboring `<stem>.source.json`. `agentic-sim-world-gen photo <scene>` shows it next to a render from the same viewpoint | [photos.md in the skill](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/.claude/skills/world-gen/photos.md) |
| Depth for photos | Create the venv from "Monocular depth" below, then run `agentic-sim-world-gen fit-photos req.json --depth` (photos in `image`). Room dimensions are easier to pin down | [Monocular depth](#monocular-depth-optional) below |

With a floor plan, each room gets the floor of its type: tatami in the Japanese-style room, tiles in the washroom.

### Monocular depth (optional)

`fit_photos(depth=true)` estimates depth for each photo with MoGe-2 (MIT, 141 MB). MoGe has heavy dependencies, so install it in a venv separate from agentic-sim-world-gen:

```bash
python -m venv ~/.venvs/moge && ~/.venvs/moge/bin/pip install torch torchvision pillow numpy scipy \
    opencv-python-headless huggingface-hub click
~/.venvs/moge/bin/pip install --no-deps "git+https://github.com/microsoft/MoGe.git@74fbce054ebed49800de42d0ad0e83495065719a" \
    "git+https://github.com/EasternJournalist/utils3d-moge.git@62f09d58509485564e24d5d9f6aac9ee9ebc0c37" \
    "git+https://github.com/EasternJournalist/pipeline.git@1c511390d90226c00c101f34b84df26a0f8789b4"
export AGENTIC_SIM_WORLD_GEN_DEPTH_PYTHON=~/.venvs/moge/bin/python
AGENTIC_SIM_WORLD_GEN_DEPTH_DOWNLOAD=1 agentic-sim-world-gen fit-photos req.json --depth   # downloads the model the first time only
```

The same steps are at the top of `scripts/depth/moge_depth.py`. Depth is saved next to each photo as `<stem>.depth.npz`, so the model does not run again on later runs.
`AGENTIC_SIM_WORLD_GEN_DEPTH_MODEL` selects a different MoGe-2 model.

### Other features

| Feature | Example | Details |
|---|---|---|
| Repeated placement | `agentic-sim-world-gen resolve examples/warehouse_racks.json -o out/racks` (rows of racks + aisles) | [Layout](architecture.md#4-layout) (`set_array`) |
| Outdoor | `agentic-sim-world-gen resolve examples/outdoor_yard.json -o out/yard` (road, sidewalk, buildings, sky). `room.lighting` sets the time of day: `morning`, `sun` (midday), `dusk` (evening), `street_night` (`overcast` for a cloudy day) | [Data](architecture.md#2-data) |
| People walking and sitting | `agentic-sim-world-gen resolve examples/small_restaurant.json -o out/restaurant` (a small restaurant with 4 tables and 10 chairs; `actors: true`) | [Composing the USD](architecture.md#6-composing-the-usd), "People walking and sitting" |
| Shops and other places | `agentic-sim-world-gen resolve examples/konbini.json -o out/konbini`. More examples are listed below the table | [Data](architecture.md#2-data) |
| Floor plan from BIM (IFC) | `agentic-sim-world-gen plan examples/plans/konbini_bim.ifc -o out/konbini_plan` (a convenience store with 15 pieces of furniture; `examples/plans/make_konbini_ifc.py` writes it) | `src/agentic_sim_world_gen/scene/plan.py` |
| Your own USD folder | `AGENTIC_SIM_WORLD_GEN_SOURCES=+local:/data/usd`; list its contents with `agentic-sim-world-gen index /data/usd --list` | [Asset search](architecture.md#3-asset-search) |
| Floor, walls, lighting | `room.floor: "wood_light"`, `room.lighting: "office"`, etc. (plain words such as "wood flooring, night lighting" work too) | [Composing the USD](architecture.md#6-composing-the-usd) |
| Synthetic data | `agentic-sim-world-gen sdg out/study --frames 24 --coco` → RGB, bbox, segmentation, depth | [The Isaac Sim side](architecture.md#7-the-isaac-sim-side) |
| See missing assets, most frequent first | `agentic-sim-world-gen missing` (across all scenes made on this machine: substitutions, no candidates, skipped small items, dropped objects, assets only reported) | [Asset search](architecture.md#3-asset-search) |
| Search for the missing ones again after adding assets | `agentic-sim-world-gen missing --recheck` (searches every query again with the current sources and moves what it finds to a separate list) | [Asset search](architecture.md#3-asset-search) |

More example scenes in `examples/`: `supermarket`, `drugstore`, `bakery`, `bookstore`, `apparel_store`, `electronics_store`, `home_center`, `hundred_yen_shop`, `dispensing_pharmacy`, `restaurant`, `washoku` (raised tatami seating), `factory_line`, `datacenter_aisles` and `konbini_site` (a shop with the road and parking around it).

## 7. Output

```
<scene>/
  scene.resolved.json   the scene itself (SceneSpec + candidates + selections + computed positions). Edit and reuse this
  candidates.html       candidate asset list
  layout.svg            layout plan
  scene.usda            world for Isaac Sim (assets referenced by URL; recolored or screen-image assets and --localize ones reference this machine's cache by absolute path; room textures reference textures/ by relative path)
  check.json / .png     physics check report and screenshot (.gif when gif=true)
  check_orbit/NN.jpg    images taken around the room (drag to rotate in the preview)
  LICENSES.md           licenses and attributions for the assets, input photos and sky (HDRI) used, and for photos and fonts used in asset textures
  plan.json / plan.svg  when a floor plan was loaded
  sdg/                  synthetic data
```

Main fields of check.json: `unstable` (moved or fell over), `sunk` (sank into the floor), `no_collider` (no collision shape),
`static` (fixed objects that do not move; fine for furniture), and per object `max_displacement_m` and `moved_body`.
For objects with `no_collider`, `set_collider` (`box`) adds an invisible box collider the same size as the asset (the object becomes a fixed, static object).
With `mesh` the shape that is seen collides instead of a box. Use it when something has to stand on the boards of a shelf: as a box, a shelf is one solid block. (It is refused, with an error, for an asset known to have colliders of its own and for one that is only referenced by URL.)
A generated rug is different: with `box` its own shape (the real thickness and bevelled edge) becomes the collider, to see [whether a robot gets over it](use-ros2-experiments.md#can-it-get-over-a-rug-or-a-cable). Normally it is 1 mm whatever the thickness.
SimReady assets known to have no physics (such as Vertiv racks) get one from the start.
What is returned to Claude (MCP) or by `agentic-sim-world-gen check` is a summary: counts and maximum displacement per object ID, plus details only for problem objects (a few thousand characters even with many objects).

What each item means (`exploded` is per object; `blew_up` appears only when "physics did not run"):

![check results: unstable, sunk, no_collider, static, exploded, blew_up](../images/check_results.svg)

## 8. Licenses

The source, author and license are recorded in each asset's customData `agentic_sim_world_gen:license` in the USD and in LICENSES.md.
SimReady Central / SimReady (bundled with Isaac Sim) are mostly CC BY 4.0 (attribution required). Props, Environments and skies bundled with Isaac Sim are
`NVIDIA-Isaac-Sim` (they follow the Isaac Sim license; take care with redistribution). ArchVis assets are `NVIDIA-Omniverse-ArchVis`: free to use in your own
projects, but NVIDIA's page says nothing about redistribution, so check before passing the files on.

If an asset folder's `asset.json` has `image_credits` (photos or fonts used in textures), each one is listed in the
"Material used in the assets" section of LICENSES.md, next to the name of the object that uses it (e.g. Noto Sans JP, SIL Open Font License 1.1).

Where each asset came from, and which version, is also recorded in a form that lets you identify the same asset later (the "Sources" section of LICENSES.md, "License and source" in the preview,
and the USD customData `agentic_sim_world_gen:origin`). What is recorded depends on the source:

- SimReady Central: the Hugging Face commit (included in the URL) and the path inside the dataset
- Bundled with Isaac Sim: the release (e.g. 6.1) and the path. Files may be replaced within a release, so it is shown as "per release"
- ArchVis: the URL and the path. The files carry no version, and NVIDIA can replace them
- Your own folder (`local:`): the asset's own version (`version` in `asset.json`, or else `assetInfo.version` in the USD;
  e.g. v1.3.0), the git remote, the last commit that changed the asset's folder, and the file's SHA-256.
  If the folder has uncommitted changes, it warns "uncommitted changes" (the same files cannot be fetched again). Outside git, only the version and SHA-256

Before sharing, check the "Warnings" in LICENSES.md (non-commercial, share-alike, unknown) and include the attributions.
For unknown licenses, check the license of the original folder or switch to a different asset.

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `Isaac Sim not found` | Set `ISAACSIM_PATH` (the folder with python.sh) or `ISAACSIM_PYTHON` (the pip version's python) |
| `Isaac Sim EULA not accepted` / hangs | `export OMNI_KIT_ACCEPT_EULA=YES` |
| The first check is very slow | Asset downloads and shader compilation. A few minutes the first time, about 32 s after that |
| No candidates found (SimReady Central) | Search uses the shipped index, so this is not a network failure. Use a plain English noun. If you replaced the index, check `AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX` |
| Fetching a USD fails while composing | Wait a little and run it again (a Hugging Face rate limit or a temporary outage) |
| Screenshot is black or dark | Change the lighting preset (`room.lighting`) or raise `lighting_scale`. Outdoor skies are HDRIs. Check that your GPU / driver supports RTX rendering |
| Materials are red | MDL failed to load (loading from HF sometimes fails). Work around it with `compose --localize` |
| An object faces backwards | The asset uses a different front convention. Check with `view_fronts` (CLI `agentic-sim-world-gen fronts <scene>`), fix with `front_offset_deg`. Your own folder: `front` in agentic-sim-world-gen.json |
| Objects fly off or fall over (unstable) | Overlaps (check `issues`), long thin or top-heavy shapes, placed on top of something small, etc. Move it, add `gap`, or use a different asset |
| Live check ran headless | The reason is in `live_fallback` in the report. Check that Isaac Sim was started with `--enable isaacsim.code_editor.python_server` and that objects do not overlap |
| check says "physics did not run" | Touching or overlapping objects blew apart and GPU physics stopped (CUDA error); the same scene fails every time. Move the `blew_up` objects a few cm apart, e.g. caster chairs placed with no gap |
| "physics did not run" in live mode | Also restart Isaac Sim |

## What to read next

To use it:

- [use-local.md](use-local.md) / [use-ssh.md](use-ssh.md) / [use-cloud.md](use-cloud.md): steps for the all-local, over-ssh and cloud setups
- [cli.md](cli.md): every CLI subcommand and its arguments (generated from the parser)
- [tools.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/.claude/skills/world-gen/tools.md): every MCP tool and its arguments
- [.claude/skills/world-gen/SKILL.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/.claude/skills/world-gen/SKILL.md): Claude's conversation steps, standard furniture sizes, Japanese-to-English query examples

To change the code:

- [architecture.md](architecture.md): how it works, with diagrams
- [contributing.md](contributing.md): setup, tests, where things are, pull requests
- [CLAUDE.md](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/CLAUDE.md): conventions (coordinate system, USD structure)
