# Over ssh (GPU machine: Ubuntu on the LAN; you: a Mac or similar)

Isaac Sim, Claude Code and agentic-sim-world-gen run on a GPU machine you reach over ssh (for example, Ubuntu + RTX on the LAN).
On your own computer (a Mac or similar; no GPU needed) you only talk to Claude in an ssh terminal and view the preview in a browser. Nothing is installed on your computer (only ssh and a browser).

If you sit at the GPU machine, see [Everything on one machine](use-local.md).
The table in [Getting Started "0. Where to run it"](getting-started.md#0-where-to-run-it) compares the three setups.

```mermaid
flowchart TD
  subgraph local["Your computer (Mac or similar)"]
    term["Terminal<br/>(ssh client)"]
    browser["Browser"]
  end
  subgraph gpu["GPU machine over ssh (Ubuntu + RTX)"]
    sshd["sshd :22"]
    subgraph tmux["tmux"]
      claude["claude (Claude Code)"]
    end
    subgraph mcp["agentic-sim-world-gen-mcp (child process of claude)"]
      svc["Search, layout, USD output"]
      preview["Preview HTTP server<br/>127.0.0.1:8765"]
    end
    isaac["Isaac Sim (headless)<br/>started and stopped for each check"]
    files[("&lt;workspace&gt;/scenes/&lt;name&gt;")]
  end
  subgraph net["Internet"]
    anthropic["Anthropic API"]
    hf["SimReady Central / S3"]
  end
  term -- "ssh :22" --> sshd
  sshd --> claude
  browser -- "http://127.0.0.1:8765<br/>(through sshd with ssh -L)" --> preview
  browser -- "thumbnails (HTTPS)" --> hf
  claude -- "HTTPS" --> anthropic
  claude -- "MCP (stdio)" --> svc
  svc -- "child process" --> isaac
  svc -- "search" --> hf
  isaac -- "USD, textures" --> hf
  svc --> files
  preview --> files
```

| Connection | Port | What goes over it |
|---|---|---|
| Your terminal → GPU machine | 22 (ssh) | Your instructions to claude inside tmux |
| Your browser → preview on the GPU machine | 8765, forwarded with `ssh -L` | preview.html, the layout plan, check images. Listens only on the GPU machine's 127.0.0.1, not exposed to the LAN |
| Your browser → Hugging Face / S3 | 443 | Candidate thumbnails (the browser fetches URL thumbnails directly) |

The only inbound traffic the GPU machine needs is ssh.

## 1. Requirements

| Where | What you need |
|---|---|
| GPU machine | Ubuntu + RTX GPU and driver, Isaac Sim 6.1 (pip or standalone), Python 3.12 or later and uv, Claude Code (logged in), tmux. No display needed |
| Your computer | An ssh client and a browser |

## 2. Preparing the GPU machine

Below, replace `<gpu-host>` with the host you ssh to the GPU machine with (`user@192.168.0.10` or a `Host` name in `~/.ssh/config`).

1. Install Isaac Sim 6.1 and agentic-sim-world-gen (same as steps 1 and 2 of [Everything on one machine "2. Install"](use-local.md#2-install)).
2. Set environment variables in `~/.profile`, or at the **top** of `~/.bashrc` (before the `case $- in` line that exits for non-interactive shells).
   If you put them at the end, they do not apply to non-interactive shells such as `ssh <gpu-host> 'command'`.

   ```bash
   export ISAACSIM_PYTHON=~/isaacsim_venv/bin/python   # python of the pip version's venv. Standalone version somewhere other than ~/isaacsim: ISAACSIM_PATH=<that folder>
   export OMNI_KIT_ACCEPT_EULA=YES                      # needed to run Isaac Sim non-interactively
   ```

3. Create a workspace (outside the repository):

   ```bash
   cd agentic-sim-world-gen && .venv/bin/agentic-sim-world-gen workspace ~/agentic-sim-world-gen-ws
   ```

4. Check it over ssh from your computer. `resolve` shows progress as [1/3] to [3/3] (for the time, see [Getting Started "5. The same from the CLI"](getting-started.md#5-the-same-from-the-cli)).
   If `out/study/check.png` is created, both headless rendering and the environment variables in non-interactive shells work.

   ```bash
   ssh <gpu-host> 'cd agentic-sim-world-gen && .venv/bin/agentic-sim-world-gen resolve examples/study_room.json -o out/study \
     && .venv/bin/agentic-sim-world-gen compose out/study/scene.resolved.json && .venv/bin/agentic-sim-world-gen check out/study'
   ```

## 3. Your first world

1. From your computer, connect to the GPU machine with the preview port forwarded, and start Claude Code inside tmux:

   ```bash
   ssh -L 8765:127.0.0.1:8765 <gpu-host>
   tmux new -s agentic-sim-world-gen          # so Claude keeps working if the connection drops
   cd ~/agentic-sim-world-gen-ws && claude
   ```

   On the first run, approve the `agentic-sim-world-gen` MCP server from `.mcp.json`.
2. Ask:

   > Make a 10 m² study. A desk and a chair, and a bookshelf against the wall.

   Japanese works too, e.g. 「6畳の書斎を作って。机と椅子、壁際に本棚」 (the same request).

3. **Preview**: the GPU machine cannot open a browser, so Claude's reply shows the URL (`http://127.0.0.1:8765/<name>/preview.html`) and the `ssh -L` steps.
   Open that URL in your local browser. The page checks for updates once a second and changes every time a tool is called.
   If the port in the URL is not 8765 (see "5. Limitations and notes" below), redo `ssh -L` with that number (or add `ssh -N -L 8766:127.0.0.1:8766 <gpu-host>` in another terminal).
4. **check**: Isaac Sim runs headless on the GPU machine (about 32 s per run; see the [conditions](getting-started.md#5-the-same-from-the-cli)). The results appear under "Isaac Sim check" in the preview.
   Once physics settles, 24 shots are taken from around the scene; drag or use the ← → keys to rotate them. This stands in for a 3D view.

   ![The check's orbit images (drag to rotate in the preview)](../images/check_orbit.gif)

5. **Open the result**: open Isaac Sim on the GPU machine's display, or bring the scene to your computer (next section).

## 4. Passing inputs and fetching results

When building a room from photos, Claude crops the photos and reads pixel positions. It cannot read paths on your computer, so put photos and drawings on the GPU machine first and give Claude that path.

```bash
# Photos and drawings to the GPU machine (give Claude that path)
scp -r ~/photos/living <gpu-host>:~/agentic_sim_world_gen_inputs/living
# The finished scene to your computer (the whole folder, with scene.resolved.json and textures/)
rsync -av <gpu-host>:~/agentic-sim-world-gen-ws/scenes/study ./
# Rebuild scene.usda on your computer (install agentic-sim-world-gen there too)
agentic-sim-world-gen compose ./study/scene.resolved.json
```

A `scene.usda` built on the GPU machine does not open directly on your computer if it has recolored or screen-image assets or was composed with `--localize`. Those reference the GPU machine's Hugging Face cache by absolute path on that machine (`--localize` only downloads into that machine's cache; it does not copy anything next to the USD). The room's textures (`textures/`) are relative to `scene.usda`, so they stay intact when you take the whole folder. Running `agentic-sim-world-gen compose` again on your computer switches the cache paths to local ones.
On your computer, assets referenced by URL (not recolored, no screen image) open over the network, while recolored or screen-image assets are fetched into the local cache (`huggingface_hub` is required).

## 5. Limitations and notes

- **Live mode** (running the check in an open Isaac Sim window) is not used. You would have to be at the GPU machine's display to see it, so check with the headless check and the rotatable images in the preview.
  If you ask for it, the check switches to headless and continues (`live_fallback` in the report). If you also work at the GPU machine, use the [Everything on one machine](use-local.md) setup.
- If ssh drops, you lose the preview too, but Claude inside tmux keeps running. Reconnect with `ssh -L …` and run `tmux attach -t agentic-sim-world-gen`.
- The preview server runs inside the Claude Code session. It stops when you quit `claude`, so after restarting, ask to "open the preview".
- The preview port is 8765 by default. If it is in use (by Claude in another workspace, for example), the server uses the number that folder used last time (recorded in `~/.cache/agentic-sim-world-gen/preview_ports.json`),
  and if that is also in use, the next free number. With a single workspace it is 8765 every time, so the same `ssh -L` always works.
  If you use several workspaces at once, forward each number with `ssh -L`. To fix a number per folder,
  write it into `.mcp.json`, like `agentic-sim-world-gen workspace … --env AGENTIC_SIM_WORLD_GEN_PREVIEW=127.0.0.1:8766`.

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| The browser says it cannot connect | Does the `ssh -L` port match the URL in the reply? Is ssh still connected? Is `claude` running? |
| The preview does not update | If the header says the connection is lost (接続が切れています, with the time of the last update), ssh or claude has stopped. Reconnect and ask to "open the preview" (the message goes away once it is connected again) |
| `Address already in use` (on `ssh -L`) | The port is in use on your computer (by another forward, for example). Change only the local number: `ssh -L 9765:127.0.0.1:8765 <gpu-host>`, then open `http://127.0.0.1:9765/…` |
| `Isaac Sim not found` / stuck | Are `ISAACSIM_PYTHON` (or `ISAACSIM_PATH`) and `OMNI_KIT_ACCEPT_EULA=YES` set in the shell that started `claude`? (`echo $ISAACSIM_PYTHON`) |
| A browser opened on the GPU machine's display | You started it from a shell that inherited `DISPLAY` (`ssh -X`, etc.). Run `unset DISPLAY`, then `claude` |
| Screenshots are all black | Does `nvidia-smi` see the GPU? Does the driver support RTX rendering? |
| Other symptoms | [Getting Started "9. Troubleshooting"](getting-started.md#9-troubleshooting) |
