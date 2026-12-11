# In the cloud (a GPU instance with no display)

Isaac Sim, Claude Code and agentic-sim-world-gen all run on a cloud GPU instance. On your own computer you only talk to Claude in an ssh terminal and view the preview in a browser.
The instance needs no display (X / Wayland). Isaac Sim renders on the GPU headless.
The shape is the same as [Over ssh](use-ssh.md); the differences are preparing the instance, the ports you open to the outside, and remembering to stop it.
If you sit at the GPU machine, see [Everything on one machine](use-local.md).

```mermaid
flowchart LR
  subgraph local["Your computer"]
    term["Terminal<br/>(ssh client)"]
    browser["Browser"]
  end
  subgraph cloud["Cloud instance (Ubuntu + RTX GPU, no display)"]
    sshd["sshd :22"]
    subgraph tmux["tmux"]
      claude["claude<br/>(Claude Code)"]
    end
    subgraph mcp["agentic-sim-world-gen-mcp (child process of claude)"]
      svc["Search, layout, USD output,<br/>licenses"]
      preview["Preview HTTP server<br/>127.0.0.1:8765"]
    end
    isaac["Isaac Sim (headless)<br/>started and stopped for each check / photo comparison"]
    files[("Scene folder<br/>~/agentic-sim-world-gen-ws/scenes/&lt;name&gt;")]
  end
  subgraph net["Internet"]
    anthropic["Anthropic API"]
    hf["SimReady Central<br/>(USD, thumbnails)"]
    s3["Isaac Sim assets<br/>(public S3)"]
  end
  term -- "(1) ssh :22" --> sshd
  sshd -- "terminal" --> claude
  browser -- "(2) http://127.0.0.1:8765<br/>(through sshd with ssh -L)" --> preview
  browser -- "(3) thumbnails (HTTPS)" --> hf
  claude -- "(4) HTTPS" --> anthropic
  claude -- "(5) MCP (stdio)" --> svc
  svc -- "(7) child process" --> isaac
  isaac -- "(8) USD, textures (HTTPS)" --> hf
  isaac -- "(8)" --> s3
  svc -- "writes" --> files
  isaac -- "check.png etc." --> files
  preview -- "reads" --> files
  claude -. "reads photos and images directly" .-> files
```

| # | From and to | What goes over it |
|---|---|---|
| (1) | Your terminal → sshd on the instance | Your instructions to claude inside tmux |
| (2) | Your browser → the preview HTTP server | preview.html, preview.json (every second), the layout plan, screenshots. Forwarded with `ssh -L 8765:127.0.0.1:8765`, so it goes through ssh and is not exposed |
| (3) | Your browser → Hugging Face / S3 | Candidate thumbnails (the browser fetches URL thumbnails directly; `local:` ones are copied to the scene's `.preview/` and served over (2)) |
| (4) | claude → Anthropic API | The conversation with Claude (needs a Claude Code login) |
| (5) | claude ↔ agentic-sim-world-gen-mcp | MCP. Following the workspace's `.mcp.json`, claude starts the repository's `.venv/bin/agentic-sim-world-gen-mcp` and talks to it over stdio. Screenshots and thumbnails reach Claude as images here |
| (6) | agentic-sim-world-gen-mcp (no traffic) | Asset search. SimReady Central, the bundled Isaac Sim assets, Poly Haven models and CC0 PBR materials (ambientCG, Poly Haven) are searched in the indexes shipped in the repository, so nothing goes over the network (Poly Haven models and PBR materials are fetched over HTTPS only when used) |
| (7) | agentic-sim-world-gen-mcp → Isaac Sim | Runs a script with `ISAACSIM_PYTHON` (or python.sh under `ISAACSIM_PATH`) and has it write results into the scene folder. The live-mode address 127.0.0.1:8226 is not used on an instance with no display |
| (8) | Isaac Sim → Hugging Face / S3 | The USD and textures of the assets the scene references (the first download takes a while) |

The only inbound traffic the instance needs is ssh (:22). In the security group or firewall, open 22 only; do not open 8765. Everything else is outbound HTTPS from the instance.

Put input photos and drawings on the instance too (`scp` in "3. Using it"). When building a room from photos, Claude crops the photo and reads pixel positions, so the photo must be on the same machine as Claude.

## 1. What works with no display

| Feature | On an instance with no display |
|---|---|
| Search, layout, USD output, licenses | Works |
| `check_in_isaac` (physics check + screenshots) | Works (headless) |
| `compare_photo`, `view_fronts`, `generate_data` | Work (rendered headless) |
| Preview of candidates, the layout plan and progress | Open it in your local browser ("Preview" under "3. Using it") |
| Live mode (`live=true`) | Not available. It switches to headless and continues (`live_fallback` in the report) |

Claude receives screenshots, comparison images and candidate thumbnails as MCP images, so it can look at them and decide even with no display.

## 2. Preparing the instance

1. Get Ubuntu with an RTX-generation GPU (one that meets Isaac Sim 6.1's requirements) and the NVIDIA driver.
2. Install Isaac Sim 6.1 (pip or standalone) and agentic-sim-world-gen (same as steps 1 and 2 of [Everything on one machine "2. Install"](use-local.md#2-install)).
3. Install Claude Code and tmux, and log in to Claude Code.
4. Set environment variables in `~/.profile`, or at the **top** of `~/.bashrc` (before the `case $- in` line that exits for non-interactive shells).
   If you put them at the end, they do not apply to non-interactive shells such as `ssh <instance> 'command'`.

   ```bash
   export ISAACSIM_PYTHON=~/isaacsim_venv/bin/python   # python of the pip version's venv. Standalone version somewhere other than ~/isaacsim: ISAACSIM_PATH=<that folder>
   export OMNI_KIT_ACCEPT_EULA=YES                       # needed to run Isaac Sim non-interactively
   ```

5. Create a workspace (outside the repository): `cd agentic-sim-world-gen && .venv/bin/agentic-sim-world-gen workspace ~/agentic-sim-world-gen-ws`
6. Check it. Run these in the repository; if `out/study/check.png` is created, headless rendering works.

   ```bash
   source .venv/bin/activate
   agentic-sim-world-gen resolve examples/p0_study_room.json -o out/study
   agentic-sim-world-gen compose out/study/scene.resolved.json
   agentic-sim-world-gen check out/study
   ```

   The first run takes a few minutes for asset downloads and shader compilation.

## 3. Using it

From your computer, connect with the preview port forwarded:

```bash
ssh -L 8765:127.0.0.1:8765 <instance>
tmux new -s agentic-sim-world-gen          # so Claude keeps working if the connection drops
cd ~/agentic-sim-world-gen-ws && claude
```

On the first run, approve the `agentic-sim-world-gen` MCP server from `.mcp.json`, then just ask (for example, "Make a 10 m² study. A desk and a chair, and a bookshelf against the wall.").
A headless check takes 40 to 50 seconds (a few minutes the first time, while assets are fetched). Rotate through the results under "Isaac Sim check" in the preview.

### Preview

- You do not have to ask. Right after creating a scene (when it shows candidates), Claude calls `open_preview`, which starts the preview HTTP server on the instance's
  `127.0.0.1:8765` (not exposed to the outside).
- The instance cannot open a browser. Instead, Claude's reply shows the URL (for example `http://127.0.0.1:8765/<name>/preview.html`) and the
  `ssh -L` steps; open that URL in your local browser.
- The page checks for updates once a second and rewrites only the parts that changed each time a tool is called (it does not reload, so open rows and
  the scroll position stay). It shows:
  - Progress
  - Layout problems
  - The layout plan from above (with the photo's camera too). Drag objects to move them
  - Isaac Sim check: images of the room taken from around it after physics. Drag or use the ← → keys to rotate
  - History: "Undo" goes back one version, and "Restore this" on a row goes back to that version
  - Asset candidates: one row per object, with only the objects being worked on open. "Needs review only" narrows it to substitutes, licenses to confirm, non-commercial assets and objects with layout problems
  - Licenses and sources: a table by license, sources and versions (the version of each asset, a warning for uncommitted changes)

  ![The preview (from the top: progress, layout problems, the layout plan and Isaac Sim check, history, asset candidates)](../images/gs_preview.jpg)

- The preview server runs inside the Claude Code session. It stops when you quit `claude`, so to look again after restarting, ask Claude to "open the preview" (you do not need to ask while working).
- If ssh drops, the preview goes away too. Claude inside tmux keeps running, so reconnect with `ssh -L …` and run `tmux attach -t agentic-sim-world-gen`.

### Passing inputs and fetching results

```bash
# Photos and drawings to the instance
scp -r ~/photos/living <instance>:~/agentic_sim_world_gen_inputs/living
# The finished scene to your computer (the whole folder, with scene.resolved.json and textures/)
rsync -av <instance>:~/agentic-sim-world-gen-ws/scenes/study ./
# Rebuild scene.usda on your computer (install agentic-sim-world-gen there too)
agentic-sim-world-gen compose ./study/scene.resolved.json
```

A `scene.usda` built on the instance does not open as is on your computer if it has recolored or screen-image assets or was composed with `--localize`. Those reference the instance's Hugging Face cache by absolute path on the instance (`--localize` only downloads into that machine's cache; it does not copy anything next to the USD). The room's textures (`textures/`) are relative to `scene.usda`, so they stay intact when you take the whole folder. Running `agentic-sim-world-gen compose` again on your computer switches the cache paths to local ones.
On your computer, assets referenced by URL (not recolored, no screen image) open over the network, while recolored or screen-image assets are fetched into the local cache (`huggingface_hub` is required).

## 4. Limitations, notes and troubleshooting

| Symptom | Fix |
|---|---|
| The port in the preview URL is not 8765 | If 8765 is in use (by another session or workspace), the server uses the number this folder used last time (`~/.cache/agentic-sim-world-gen/preview_ports.json`), or the next free one. Redo `ssh -L` with the number in the reply, or fix a number per folder with `agentic-sim-world-gen workspace … --env AGENTIC_SIM_WORLD_GEN_PREVIEW=127.0.0.1:8766` |
| Billing continues after you are done | A GPU instance is billed until you stop it. Quit Claude in tmux, then stop the instance (if you keep the disk, you can resume next time without installing again) |
| You ask for "live mode" but it runs headless | Expected on an instance with no display. The result is the same; it is slower only because Isaac Sim starts every time (40 to 50 seconds per check) |
| `Isaac Sim not found` / stuck | Are `ISAACSIM_PYTHON` (or `ISAACSIM_PATH`) and `OMNI_KIT_ACCEPT_EULA=YES` set in the shell that started `claude`? |
| Screenshots are all black | Does the GPU and driver support RTX rendering? Does `nvidia-smi` see the GPU? |

To see Isaac Sim's 3D view on your computer, you can start Isaac Sim on the instance for streaming and connect with a WebRTC client
(not tried here).

The cloud sessions of claude.ai/code (Anthropic's sandbox) have no GPU, so there you can only search, lay out and write USD.
