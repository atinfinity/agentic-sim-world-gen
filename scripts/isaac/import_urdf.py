"""Convert a URDF to USD with Isaac Sim's URDF importer (isaacsim.asset.importer.urdf) and report what came out.

    $ISAACSIM_PYTHON scripts/isaac/import_urdf.py robot.urdf --usd-dir out/conv --out out/conv/result.json \
        --wheel-joint left_wheel_joint --wheel-joint right_wheel_joint --package my_pkg=/path/to/my_pkg

out: {"ok": true, "usd": "<usd-dir>/<robot>/<robot>.usda", "robot": name, "articulation_roots": [prim path, ...],
      "joints": [{"name", "type", "path"}, ...], "links": [{"name", "path"}, ...],
      "wheel_drives": {joint: {"stiffness", "damping", "target_type"}}}  (or {"ok": false, "error": "..."})

The paths in the result are relative to the usd dir. Links are kept (merge_fixed_joints=False) so that the frames can be
found by name; the wheels get a velocity drive target. The base is floating (fix_base=False).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path

T0 = time.time()
# Drive damping of the wheels [N m s/rad]: stiff enough that a wheel follows its velocity target under load. The
# importer's joint_target_type "velocity" only zeroes the stiffness; without a damping the wheels would not turn.
WHEEL_DAMPING = 100.0


def log(msg: str) -> None:
    print(f"[import_urdf {time.time() - T0:6.1f} s] {msg}", flush=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("urdf")
    ap.add_argument("--usd-dir", required=True, help="directory the importer writes <robot>/<robot>.usda into")
    ap.add_argument("--out", required=True, help="result JSON")
    ap.add_argument("--wheel-joint", action="append", default=[], help="joint that gets a velocity target (repeatable)")
    ap.add_argument("--package", action="append", default=[], metavar="NAME=PATH", help="package:// root (repeatable)")
    return ap.parse_args(argv)


def package_paths(items: list[str]) -> list[dict[str, str]]:
    """["a=/x", ...] -> [{"name": "a", "path": "/x"}, ...] (the importer's ros_package_paths)."""
    out = []
    for item in items:
        name, sep, path = item.partition("=")
        if not sep or not name or not path:
            raise ValueError(f"--package takes NAME=PATH, got {item!r}")
        out.append({"name": name, "path": path})
    return out


def wheel_pattern(joints: list[str]) -> str:
    """Regex for exactly these joint names (the importer uses re.search, which would also match "<name>_2")."""
    return "^(?:" + "|".join(re.escape(j) for j in joints) + ")$"


def rel(path: str, base: str) -> str:
    return os.path.relpath(path, base)


def build_result(usd: str, usd_dir: str, robot: str, roots: list[str], joints: list[dict], links: list[dict],
                 wheel_drives: dict) -> dict:
    return {"ok": True, "usd": rel(usd, usd_dir), "robot": robot, "articulation_roots": sorted(roots),
            "joints": joints, "links": links, "wheel_drives": wheel_drives}


def select_physx(stage) -> None:
    """Author Physics=physx on the default prim and save. The importer puts the joints, drives, masses and rigid bodies
    behind a "Physics" variant set and selects none of its variants, so a plain reference to the USD has no physics."""
    prim = stage.GetDefaultPrim()
    names = prim.GetVariantSets().GetNames() if prim else []
    if "Physics" not in names:
        return
    vset = prim.GetVariantSets().GetVariantSet("Physics")
    if "physx" not in vset.GetVariantNames():
        raise RuntimeError(f"the converted USD has no physx variant (Physics: {', '.join(vset.GetVariantNames())})")
    vset.SetVariantSelection("physx")
    stage.GetRootLayer().Save()


def clear_docs(usd_dir: str) -> None:
    """Drop the layers' doc strings: the importer notes the absolute path of its temporary file there."""
    from pxr import Sdf

    for path in sorted(Path(usd_dir).rglob("*.usd*")):
        layer = Sdf.Layer.FindOrOpen(str(path))
        if layer and layer.documentation:
            layer.documentation = ""
            layer.Save()


def failure(error: str) -> dict:
    return {"ok": False, "error": error}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        packages = package_paths(args.package)
    except ValueError as e:
        out.write_text(json.dumps(failure(str(e))))
        return 2
    usd_dir = str(Path(args.usd_dir).resolve())

    from isaacsim import SimulationApp

    app = SimulationApp({"headless": True})
    try:
        import omni.kit.app

        omni.kit.app.get_app().get_extension_manager().set_extension_enabled_immediate("isaacsim.asset.importer.urdf", True)
        app.update()
        log("extension enabled")

        from isaacsim.asset.importer.urdf import URDFImporter, URDFImporterConfig
        from pxr import Usd, UsdPhysics

        wheels = wheel_pattern(args.wheel_joint) if args.wheel_joint else None
        cfg = URDFImporterConfig(
            urdf_path=str(Path(args.urdf).resolve()),
            usd_path=usd_dir,
            fix_base=False,
            merge_fixed_joints=False,
            joint_target_type={wheels: "velocity"} if wheels else None,
            override_joint_damping={wheels: WHEEL_DAMPING} if wheels else None,
            ros_package_paths=packages,
        )
        usd = URDFImporter(cfg).import_urdf()
        log(f"imported {usd}")

        stage = Usd.Stage.Open(usd)
        select_physx(stage)
        clear_docs(usd_dir)
        roots, joints, links, drives = [], [], [], {}
        for prim in Usd.PrimRange(stage.GetPseudoRoot(), Usd.TraverseInstanceProxies()):
            path = str(prim.GetPath())
            if prim.HasAPI(UsdPhysics.ArticulationRootAPI):
                roots.append(path)
            if prim.IsA(UsdPhysics.Joint):
                joints.append({"name": prim.GetName(), "type": prim.GetTypeName(), "path": path})
                if prim.GetName() in args.wheel_joint:
                    for axis in ("angular", "linear"):
                        drive = UsdPhysics.DriveAPI.Get(prim, axis)
                        if drive and drive.GetStiffnessAttr().HasAuthoredValue() or drive and drive.GetDampingAttr().HasAuthoredValue():
                            drives[prim.GetName()] = {
                                "stiffness": drive.GetStiffnessAttr().Get(),
                                "damping": drive.GetDampingAttr().Get(),
                                "target_type": axis,
                            }
            elif prim.HasAPI(UsdPhysics.RigidBodyAPI):
                links.append({"name": prim.GetName(), "path": path})
        weak = [j for j in args.wheel_joint if not (drives.get(j) or {}).get("damping")]
        if weak:
            raise RuntimeError(f"the converted wheel joints have no drive damping: {', '.join(weak)}")
        robot = Path(usd).stem
        result = build_result(usd, usd_dir, robot, roots, joints, links, drives)
    except Exception as e:  # reported in the JSON; the caller decides
        traceback.print_exc()
        result = failure(f"{type(e).__name__}: {e}")
    out.write_text(json.dumps(result, indent=1))
    log(f"wrote {out} ok={result['ok']}")
    app.close()
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
