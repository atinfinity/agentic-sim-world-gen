"""Render one scene under several lightings in one Isaac Sim run (headless) and measure them.

Every variant is a composed scene.usda of the same scene; the first is opened and only /World/Lights is swapped,
so Isaac Sim and the assets load once. The camera is the same for every variant:
  dollhouse  above the south-west corner (as check_scene.py)
  east/west  eye height (1.6 m) at the middle of the site, looking east / west (the sky the sun rises / sets in)
  street     eye height in the south-west corner, looking at the far corner (look_views' interior)

    $ISAACSIM_PYTHON scripts/isaac/light_views.py --out out/times morning=out/m/scene.usda noon=out/n/scene.usda

Writes <out>/<variant>_<view>.png, <out>/sheet.jpg (a row per variant) and <out>/light_views.json: luma mean / p5 / p95 (0..255, sRGB),
clipped and black shares, and red_blue (mean red / mean blue: > 1 warm, < 1 cool).
Outdoor scenes only (a stage whose /World/Room has agentic_sim_world_gen:site).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("variants", nargs="+", help="name=scene.usda")
ap.add_argument("--out", required=True, help="output folder")
ap.add_argument("--frames", type=int, default=120, help="frames to wait before the first capture of a view")
ap.add_argument("--views", nargs="+", default=["dollhouse", "street", "east", "west"],
                choices=["dollhouse", "street", "east", "west"])
args = ap.parse_args()
variants = [v.split("=", 1) for v in args.variants]
out = Path(args.out).resolve()
out.mkdir(parents=True, exist_ok=True)

from isaacsim import SimulationApp

app = SimulationApp({"headless": True, "width": 1280, "height": 720})

import numpy as np
import omni.usd
from omni.kit.viewport.utility import get_active_viewport
from PIL import Image, ImageDraw
from pxr import Gf, Sdf, UsdGeom
from view import capture_settled, dollhouse_camera

LIGHTS = "/World/Lights"
ctx = omni.usd.get_context()
assert ctx.open_stage(str(Path(variants[0][1]).resolve())), f"failed to open {variants[0][1]}"
for _ in range(600):
    app.update()
    if ctx.get_stage_loading_status()[2] == 0:
        break
stage = ctx.get_stage()
site = stage.GetPrimAtPath("/World/Room").GetCustomDataByKey("agentic_sim_world_gen:site")
assert site is not None, "not an outdoor scene (no agentic_sim_world_gen:site on /World/Room)"
x0, y0, x1, y1 = list(site)
cx, cy = (x0 + x1) / 2, (y0 + y1) / 2


def eye_camera(name: str, eye, target) -> str:
    cam = UsdGeom.Camera.Define(stage, f"/World/{name}")
    xf = UsdGeom.Xformable(cam)
    xf.ClearXformOpOrder()
    xf.AddTransformOp().Set(Gf.Matrix4d().SetLookAt(Gf.Vec3d(*eye), Gf.Vec3d(*target), Gf.Vec3d(0, 0, 1)).GetInverse())
    cam.CreateFocalLengthAttr(14.0)
    cam.CreateClippingRangeAttr(Gf.Vec2f(0.05, 2000.0))
    return str(cam.GetPath())


dollhouse_camera(stage)
cameras = {"dollhouse": "/World/PreviewCamera",
           "street": eye_camera("StreetCamera", (x0 + 0.4, y0 + 0.4, 1.5), (x1, y1, 0.9)),
           "east": eye_camera("EastCamera", (cx, cy, 1.6), (cx + 10, cy, 2.6)),
           "west": eye_camera("WestCamera", (cx, cy, 1.6), (cx - 10, cy, 2.6))}


def stats(path: Path) -> dict:
    a = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
    y = a @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    return {"mean": round(float(y.mean()), 1), "p5": round(float(np.percentile(y, 5)), 1),
            "p95": round(float(np.percentile(y, 95)), 1), "clipped": round(float((y >= 250).mean()), 3),
            "black": round(float((y <= 5).mean()), 3),
            "red_blue": round(float(a[..., 0].mean() / max(a[..., 2].mean(), 1e-3)), 2)}


report: dict = {}
root = stage.GetRootLayer()
first = Sdf.Layer.CreateAnonymous()  # the opened file as it was: root loses its own lights in the first swap
first.TransferContent(root)
for name, usd in variants:
    src = Sdf.Layer.FindOrOpen(str(Path(usd).resolve()))
    assert src and (first if src == root else src).GetPrimAtPath(LIGHTS), f"{usd}: no {LIGHTS}"
    stage.RemovePrim(LIGHTS)  # in memory only: the opened file is never saved
    app.update()
    assert Sdf.CopySpec(first if src == root else src, LIGHTS, root, LIGHTS)
    report[name] = {"usd": usd}
    for view in args.views:
        get_active_viewport().camera_path = cameras[view]
        path = out / f"{name}_{view}.png"
        capture_settled(app, path, args.frames)
        report[name][view] = {"image": str(path), **stats(path)}

W, H = 480, 270
sheet = Image.new("RGB", (W * len(args.views), H * len(variants)))
for i, (name, _) in enumerate(variants):
    for j, view in enumerate(args.views):
        im = Image.open(out / f"{name}_{view}.png").convert("RGB").resize((W, H))
        d = ImageDraw.Draw(im)
        d.rectangle((0, 0, 170, 18), fill=(0, 0, 0))
        d.text((6, 4), f"{name} / {view}", fill=(255, 255, 255))
        sheet.paste(im, (W * j, H * i))
sheet.save(out / "sheet.jpg", quality=88)
(out / "light_views.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
print(json.dumps(report, indent=2, ensure_ascii=False))
app.close()
