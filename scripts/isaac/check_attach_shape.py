"""#153 check: do a fixed copy and a non-fixed copy of the same instanceable asset make PhysX print
"attachShape" / "static bodies" errors? Opens a scene in Isaac Sim 6.1 (headless) via check_core.run (the
same open + play as check_scene.py), then counts the lines this run wrote to the Kit log (blown_up reads
the log the same way: from the size it had before the run). Also reports how far each fixed copy moved
(world bbox centre, authored vs after the play).
Run with Isaac Sim 6.1 Python, from the repo root:
    <Isaac Sim 6.1 python> scripts/isaac/check_attach_shape.py <scene.usda> [--steps 240]
The last line of stdout is a JSON: {"usd", "attachShape", "static_bodies", "fixed_moved", "samples", ...}.
Exit code 0 = ran (judge by the counts), 1 = the scene did not open or the log could not be read.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
ap = argparse.ArgumentParser()
ap.add_argument("usd")
ap.add_argument("--steps", type=int, default=240, help="physics steps at 60 Hz")
ap.add_argument("--move-tol", type=float, default=0.02, help="[m] a fixed copy that moved more is a failure")
args = ap.parse_args()

from isaacsim import SimulationApp

app = SimulationApp({"headless": True, "width": 640, "height": 480})
import check_core  # scripts/isaac/check_core.py
import omni.usd
from pxr import Usd, UsdGeom


def centres(stage) -> dict[str, list[float]]:
    """World bbox centre of each /World/Objects/<id> that is customData agentic_sim_world_gen:fixed (arrays: each unit)."""
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render])
    out = {}
    for p in Usd.PrimRange(stage.GetPrimAtPath("/World/Objects")):
        if p.GetCustomDataByKey("agentic_sim_world_gen:fixed") is True:
            r = cache.ComputeWorldBound(p).ComputeAlignedRange()
            if not r.IsEmpty():
                out[str(p.GetPath())] = [float(v) for v in (r.GetMin() + r.GetMax()) / 2]
    return out


async def step() -> None:
    app.update()


before = centres(Usd.Stage.Open(args.usd))
at = check_core.log_size()
report = check_core.run_sync(check_core.run(args.usd, step, steps=args.steps, move_tol=args.move_tol))
out: dict = {"usd": args.usd, "steps": args.steps}
if "error" in report or at < 0:
    out["error"] = report.get("error", "no Kit log file")
else:
    log = check_core._log_file()
    text = ""
    try:
        text = log.read_bytes()[at:].decode("utf-8", "replace")
    except Exception as e:
        out["error"] = f"cannot read the Kit log: {e}"
    lines = text.splitlines()
    att = [ln for ln in lines if "attachShape" in ln]
    sb = [ln for ln in lines if "static bodies" in ln]
    if "error" not in out:
        after = centres(omni.usd.get_context().get_stage())
        moved = {k: round(math.dist(before[k], after[k]), 4) for k in before if k in after}
        out.update(attachShape=len(att), static_bodies=len(sb), log_lines=len(lines), fixed_moved=moved,
                   fixed_ok=all(d < args.move_tol for d in moved.values()),
                   rigid_bodies={n: o["rigid_bodies"] for n, o in report["objects"].items()},
                   samples=(att[:2] + sb[:2]))
print(json.dumps(out, ensure_ascii=False, allow_nan=False))
app.close()
sys.exit(1 if "error" in out else 0)
