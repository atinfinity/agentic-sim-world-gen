"""Parts of an asset that ignore where the asset is placed.

Some SimReady assets (ForgeCAD's range oven, ATM) author their moving parts (knobs, doors, keys) as rigid bodies
nested under the main body with `!resetXformStack!` and a world matrix (`xformOp:transform:simulationWorld`). A
reset makes the matrix absolute in whatever stage the asset lands in, so wherever the asset is placed those parts
stay near the stage origin. Their joints then pull them across the room and the asset flies apart in check.

compose keeps the reset (PhysX wants it on a rigid body nested under another one) and writes, for each such part, the
world matrix it would have with the asset where it is placed: the part's own matrix (its world in the asset's stage)
times the world transform of the prim holding the reference.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any

VERSION = 1
OP = "xformOp:transform:agentic_sim_world_gen"


def wanted(a, uri: str) -> bool:
    """Worth opening the asset for: a local file (cheap), or a remote asset known to have more than one rigid
    body (only nested bodies can be reset parts; fetching every remote asset's layers would be slow)."""
    if uri.startswith(("polyhaven:", "generic:")):
        return False
    if not uri.startswith(("http://", "https://")):
        return True
    return (a.rigid_body_count or 0) > 1


def cache_dir() -> Path:
    return Path(os.environ.get("AGENTIC_SIM_WORLD_GEN_CACHE", "~/.cache/agentic-sim-world-gen")).expanduser()


def scan_stage(stage) -> list[dict[str, Any]]:
    """[{path (relative to the default prim), matrix (16 floats, row-major), instance (path of the instanceable
    ancestor, relative, or None)}] for every prim under the default prim that resets the transform stack."""
    from pxr import Usd, UsdGeom

    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    if not root:
        return []
    out = []
    for p in Usd.PrimRange(root, Usd.TraverseInstanceProxies()):
        if p == root or not p.IsA(UsdGeom.Xformable):
            continue
        xf = UsdGeom.Xformable(p)
        if not xf.GetResetXformStack():
            continue
        m = xf.GetLocalTransformation(Usd.TimeCode.Default())
        inst = None
        if p.IsInstanceProxy():
            a = p.GetParent()
            while a and not a.IsInstance():
                a = a.GetParent()
            inst = a.GetPath().MakeRelativePath(root.GetPath()).pathString if a else None
        out.append({"path": p.GetPath().MakeRelativePath(root.GetPath()).pathString,
                    "matrix": [float(v) for row in m for v in row], "instance": inst})
    return out


def _part_paths(stage, test) -> list[dict[str, Any]]:
    """[{path (relative to the default prim), instance (the instanceable ancestor, relative, or None)}] for every
    prim under the default prim, the root itself excluded, for which test(prim) holds."""
    from pxr import Usd

    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    if not root:
        return []
    out = []
    for p in Usd.PrimRange(root, Usd.TraverseInstanceProxies()):
        if p == root or not test(p):
            continue
        inst = None
        if p.IsInstanceProxy():
            a = p.GetParent()
            while a and a.IsInstanceProxy():
                a = a.GetParent()
            inst = a.GetPath().MakeRelativePath(root.GetPath()).pathString if a else None
        out.append({"path": p.GetPath().MakeRelativePath(root.GetPath()).pathString, "instance": inst})
    return out


def body_paths(stage) -> list[dict[str, Any]]:
    """Every rigid body under the default prim, the root itself excluded; see _part_paths."""
    from pxr import UsdPhysics

    return _part_paths(stage, lambda p: p.HasAPI(UsdPhysics.RigidBodyAPI))


def sdf_paths(stage) -> list[dict[str, Any]]:
    """Every mesh collider approximated as an SDF under the default prim (the root included when it is one)."""
    from pxr import UsdPhysics

    def sdf(p) -> bool:
        return (p.HasAPI(UsdPhysics.MeshCollisionAPI)
                and UsdPhysics.MeshCollisionAPI(p).GetApproximationAttr().Get() == "sdf")

    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    own = [{"path": ".", "instance": None}] if root and sdf(root) else []
    return own + _part_paths(stage, sdf)


def cache_path(kind: str, uri: str, cache_dir: str | Path) -> Path:
    """Where the scan `kind` of `uri` is cached (the one place the key is computed)."""
    return Path(cache_dir) / kind / f"{hashlib.sha1(f'{VERSION}:{uri}{_copy_stamp(uri)}'.encode()).hexdigest()[:16]}.json"


def _copy_stamp(uri: str) -> str:
    """The manifest of a USDCraft object copied into a scene folder: another dataset commit puts other files at the
    same path, which are scanned again. "" for anything else."""
    from agentic_sim_world_gen import usdcraft

    if f"/{usdcraft.SCENE_DIR}/" not in uri:
        return ""
    try:
        return ":" + (Path(uri).parent.parent / "manifest.json").read_text(encoding="utf-8")
    except OSError:
        return ""


# What a scan gave while a file could not be fetched, and when: used again for a minute, so that an array of forty does
# not wait for the network forty times, and never written to disk
_unfetched: dict[Path, tuple[float, list[dict[str, Any]]]] = {}
_RETRY_S = 60.0


def _scan_cached(kind: str, fn, uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """fn(stage) of the asset at `uri` (local path or http URL; the USD layers of a URL are fetched into the cache),
    cached by uri. [] when it cannot be opened. Nothing is written when a file of it could not be fetched."""
    cache = Path(cache_dir)
    key = cache_path(kind, uri, cache)
    if key.exists():
        return json.loads(key.read_text())
    at, before = _unfetched.get(key, (0.0, []))
    if key in _unfetched and time.monotonic() - at < _RETRY_S:
        return before
    from pxr import Usd

    fetcher = None

    path = uri.removeprefix("file://")
    if path.startswith(("polyhaven:", "generic:")):
        return []
    if path.startswith(("http://", "https://")):
        from agentic_sim_world_gen.assets.remote_layers import _Fetcher

        fetcher = _Fetcher(cache / "remote")
        path = fetcher.local_path(path)
        if not path:
            _unfetched[key] = (time.monotonic(), [])
            return []
    elif not Path(path).exists():
        return []
    else:
        from agentic_sim_world_gen.assets.remote_layers import openable_copy

        path = str(openable_copy(path, cache) or path)
    stage = Usd.Stage.Open(path, load=Usd.Stage.LoadAll)
    out = fn(stage) if stage else []
    if fetcher and fetcher.failed:  # a layer is missing: what it holds was not seen
        _unfetched[key] = (time.monotonic(), out)
        return out
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(json.dumps(out))
    return out


def scan(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """Reset parts of the asset at `uri` (local path or http URL), cached by uri. [] when it cannot be opened."""
    return _scan_cached("reset_parts", scan_stage, uri, cache_dir)


def scan_bodies(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """Rigid bodies below the root of the asset at `uri` (body_paths), cached by uri."""
    return _scan_cached("bodies", body_paths, uri, cache_dir)


def disable_bodies(stage, ref_path: str, bodies: list[dict[str, Any]]) -> int:
    """Author physics:rigidBodyEnabled = false on each body under ref_path (the prim holding the reference), in the
    edit target layer with Sdf so it works whether or not the asset resolves here; an instance holding a body is
    made non-instanceable first. Returns how many instances were opened."""
    from pxr import Sdf

    layer = stage.GetEditTarget().GetLayer()
    opened = set()
    for b in bodies:
        if b.get("instance") and b["instance"] not in opened:
            Sdf.CreatePrimInLayer(layer, f"{ref_path}/{b['instance']}").instanceable = False
            opened.add(b["instance"])
        spec = Sdf.CreatePrimInLayer(layer, f"{ref_path}/{b['path']}")
        attr = spec.attributes.get("physics:rigidBodyEnabled") or Sdf.AttributeSpec(
            spec, "physics:rigidBodyEnabled", Sdf.ValueTypeNames.Bool)
        attr.default = False
    return len(opened)


def world_joint_paths(stage) -> list[dict[str, Any]]:
    """Every joint with one side left empty, which means the world (see _part_paths), and that side."""
    from pxr import UsdPhysics

    def empty(p) -> str | None:
        j = UsdPhysics.Joint(p)
        sides = [n for n, rel in (("body0", j.GetBody0Rel()), ("body1", j.GetBody1Rel())) if not rel.GetTargets()] if j else []
        return sides[0] if len(sides) == 1 else None

    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    return [{**j, "side": empty(root.GetPrimAtPath(j["path"]))} for j in _part_paths(stage, empty)] if root else []


def scan_world_joints(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """Joints of the asset at `uri` that hold a part to the world (world_joint_paths), cached by uri."""
    return _scan_cached("world_joints", world_joint_paths, uri, cache_dir)


def place_world_joints(stage, path: str, ref_path: str, joints: list[dict[str, Any]]) -> int:
    """The empty side of each joint under ref_path becomes the prim `path` that places the asset. Empty = the world, where
    the joint's frame is a point near the origin of the scene: the asset is pulled there, or its numbers become nan. The
    space below `path` is the asset's own world, so the frame stays right. Written with Sdf like disable_bodies. Returns how
    many instances were opened."""
    from pxr import Sdf

    layer = stage.GetEditTarget().GetLayer()
    opened = {j["instance"] for j in joints if j.get("instance")}
    for i in sorted(opened):
        Sdf.CreatePrimInLayer(layer, f"{ref_path}/{i}").instanceable = False
    for j in joints:
        spec = Sdf.CreatePrimInLayer(layer, f"{ref_path}/{j['path']}")
        name = f"physics:{j['side']}"
        rel = spec.relationships.get(name) or Sdf.RelationshipSpec(spec, name, custom=False)
        rel.targetPathList.explicitItems = [Sdf.Path(path)]
    return len(opened)


SLIDES = 0.05  # [m] a part that slides less is a button or a latch, not a drawer
TURNS = 30.0  # [deg] the same for one that turns
HINGE = 0.1  # [N m s/deg] the most damping of a door. ArtVIP has 10, which holds back a door that turns at 9 deg/s with 90 N m


def opens(joint, up: str = "Z", metres: float = 1.0) -> tuple[str, Any, float, bool] | None:
    """How a drawer or a door moves on its joint: "slide" or "turn", the axis (a unit vector in the space of the stage),
    how far (m or deg along it; negative = against it) from where the file shows it, and whether it stays there by itself: gravity does
    not move it. None: another joint, without limits, or a button."""
    from pxr import Gf, UsdGeom, UsdPhysics

    kind = {"PhysicsPrismaticJoint": "slide", "PhysicsRevoluteJoint": "turn"}.get(str(joint.GetTypeName()))
    lo, hi = ((joint.GetAttribute(f"physics:{n}Limit").Get() for n in ("lower", "upper")) if kind else (None, None))
    if lo is None or hi is None or not (math.isfinite(lo) and math.isfinite(hi) and lo < hi):
        return None
    j = UsdPhysics.Joint(joint)
    axis = Gf.Vec3d(*(float(joint.GetAttribute("physics:axis").Get() == n) for n in "XYZ"))
    axis = Gf.Rotation(Gf.Quatd(j.GetLocalRot0Attr().Get())).TransformDir(axis)
    if targets := j.GetBody0Rel().GetTargets():
        axis = UsdGeom.XformCache().GetLocalToWorldTransform(joint.GetStage().GetPrimAtPath(targets[0])).TransformDir(axis)
    size = axis.Normalize()
    far = max(lo, hi, key=abs) * (size * metres if kind == "slide" else 1.0)
    if abs(far) < (SLIDES if kind == "slide" else TURNS):
        return None
    along = abs(axis[{"X": 0, "Y": 1, "Z": 2}[up]])
    return kind, axis, far, along < 0.05 if kind == "slide" else along > 0.999


def drive_paths(stage) -> list[dict[str, Any]]:
    """Every joint whose drive is a spring (it has a stiffness) that compose changes. One that pulls the part away from where the file
    shows it, as its target is not 0: ArtVIP's doors and drawers have the open end as the target, so all of them open on Play.
    And one of a drawer or an upright door, which would close again as soon as a robot lets go: `loose`. `drive` = linear /
    angular; `target` = 0, or the nearest limit when 0 is outside them."""
    from pxr import UsdGeom, UsdPhysics

    kinds = {"PhysicsPrismaticJoint": "linear", "PhysicsRevoluteJoint": "angular"}
    up, metres = str(UsdGeom.GetStageUpAxis(stage)), UsdGeom.GetStageMetersPerUnit(stage)

    def loose(p) -> bool:
        return bool((how := opens(p, up, metres)) and how[3])

    def drive(p) -> str | None:
        kind = kinds.get(p.GetTypeName())
        if not kind or not p.HasAPI(UsdPhysics.DriveAPI, kind):
            return None
        d = UsdPhysics.DriveAPI(p, kind)
        return kind if d.GetStiffnessAttr().Get() and (d.GetTargetPositionAttr().Get() or loose(p)) else None

    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    out = []
    for j in _part_paths(stage, drive) if root else []:
        p = root.GetPrimAtPath(j["path"])
        lo, hi = (p.GetAttribute(f"physics:{n}Limit").Get() for n in ("lower", "upper"))
        target = 0.0
        if lo is not None and hi is not None and lo <= hi:
            target = min(max(0.0, lo), hi)
        out.append({**j, "drive": drive(p), "target": target, "loose": loose(p)})
        if out[-1]["loose"] and out[-1]["drive"] == "angular":
            out[-1]["damping"] = min(UsdPhysics.DriveAPI(p, "angular").GetDampingAttr().Get() or 0.0, HINGE)
    return out


def scan_drives(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """Joints of the asset at `uri` that open or close by themselves (drive_paths), cached by uri."""
    return _scan_cached("drives", drive_paths, uri, cache_dir)


def shut_drives(stage, ref_path: str, joints: list[dict[str, Any]]) -> int:
    """The drive of each joint under ref_path holds it where the file shows it (or at `target`). A `loose` one loses its
    stiffness, and a door most of its damping (HINGE): the part starts shut and stays where it is left. The others keep theirs: a lid would fall, a button
    has to come back. Returns how many instances were opened."""
    from pxr import Sdf

    layer = stage.GetEditTarget().GetLayer()
    opened = {j["instance"] for j in joints if j.get("instance")}
    for i in sorted(opened):
        Sdf.CreatePrimInLayer(layer, f"{ref_path}/{i}").instanceable = False
    for j in joints:
        spec = Sdf.CreatePrimInLayer(layer, f"{ref_path}/{j['path']}")
        loose = {"stiffness": 0.0, **({"damping": j["damping"]} if "damping" in j else {})} if j["loose"] else {}
        for what, value in {"targetPosition": j["target"], **loose}.items():
            name = f"drive:{j['drive']}:physics:{what}"
            attr = spec.attributes.get(name) or Sdf.AttributeSpec(spec, name, Sdf.ValueTypeNames.Float)
            attr.default = float(value)
    return len(opened)


def two_look_paths(stage) -> list[dict[str, Any]]:
    """Every material with both a MaterialX and a universal (UsdPreviewSurface) surface; see _part_paths."""
    from pxr import UsdShade

    def both(p) -> bool:
        m = UsdShade.Material(p)
        return bool(m) and all(o and o.HasConnectedSource() for o in (m.GetSurfaceOutput("mtlx"), m.GetSurfaceOutput()))

    return _part_paths(stage, both)


def scan_two_looks(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """Materials of the asset at `uri` that can do without their MaterialX surface (two_look_paths), cached by uri."""
    return _scan_cached("two_looks", two_look_paths, uri, cache_dir)


def drop_mtlx(stage, ref_path: str, materials: list[dict[str, Any]]) -> int:
    """Disconnect outputs:mtlx:surface of each material under ref_path, so the renderer takes its UsdPreviewSurface; written with
    Sdf like disable_bodies. Returns how many instances were opened."""
    from pxr import Sdf

    layer = stage.GetEditTarget().GetLayer()
    opened = {m["instance"] for m in materials if m.get("instance")}
    for i in sorted(opened):
        Sdf.CreatePrimInLayer(layer, f"{ref_path}/{i}").instanceable = False
    for m in materials:
        spec = Sdf.CreatePrimInLayer(layer, f"{ref_path}/{m['path']}")
        out = spec.attributes.get("outputs:mtlx:surface") or Sdf.AttributeSpec(
            spec, "outputs:mtlx:surface", Sdf.ValueTypeNames.Token)
        out.connectionPathList.ClearEditsAndMakeExplicit()
    return len(opened)


def scanned(kind: str, uri: str, cache_dir: str | Path) -> bool:
    """Whether the scan `kind` of `uri` is cached, i.e. the asset could be opened once (an empty result of an http
    asset that was never fetched is not cached)."""
    return cache_path(kind, uri, cache_dir).exists()


def joint_paths(stage) -> list[dict[str, Any]]:
    """Every joint under the default prim (see _part_paths)."""
    from pxr import UsdPhysics
    return _part_paths(stage, lambda p: p.IsA(UsdPhysics.Joint))


def scan_joints(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """Joints of the asset at `uri` (joint_paths), cached by uri."""
    return _scan_cached("joints", joint_paths, uri, cache_dir)


def remove_bodies(stage, ref_path: str, bodies: list[dict[str, Any]], joints: list[dict[str, Any]] = (),
                  open_bodies: bool = False) -> int:
    """Take the asset at ref_path out of physics' moving bodies: PhysicsRigidBodyAPI is deleted from the prim
    holding the reference and from each body (an over with apiSchemas deleted, written in the edit target layer with
    Sdf like disable_bodies, so it works whether or not the asset resolves here; instances holding one are opened).
    Every joint of `joints` gets physics:jointEnabled = false (nothing is left for it to hold). Colliders stay.
    open_bodies also writes instanceable = false on each body prim itself (harmless when it is no instance), so the
    copy shares no prototype with a moving copy of the same asset.
    Returns how many instances were opened (ancestors of proxies)."""
    from pxr import Sdf
    layer = stage.GetEditTarget().GetLayer()
    api = "PhysicsRigidBodyAPI"

    def delete_api(spec) -> None:
        op = spec.GetInfo("apiSchemas")
        new = Sdf.TokenListOp()
        if op.isExplicit:  # an explicit list: just leave the API out
            new.explicitItems = [i for i in op.explicitItems if i != api]
        else:  # (assigning an empty explicit list would make the op explicit)
            for name in ("prependedItems", "appendedItems"):
                kept = [i for i in getattr(op, name) if i != api]
                if kept:
                    setattr(new, name, kept)
            new.deletedItems = [*(i for i in op.deletedItems if i != api), api]
        spec.SetInfo("apiSchemas", new)

    delete_api(Sdf.CreatePrimInLayer(layer, ref_path))
    opened = set()
    for b in bodies:
        if b.get("instance") and b["instance"] not in opened:
            Sdf.CreatePrimInLayer(layer, f"{ref_path}/{b['instance']}").instanceable = False
            opened.add(b["instance"])
        spec = Sdf.CreatePrimInLayer(layer, f"{ref_path}/{b['path']}")
        if open_bodies:
            spec.instanceable = False
        delete_api(spec)
    for j in joints:
        if j.get("instance") and j["instance"] not in opened:
            Sdf.CreatePrimInLayer(layer, f"{ref_path}/{j['instance']}").instanceable = False
            opened.add(j["instance"])
        spec = Sdf.CreatePrimInLayer(layer, f"{ref_path}/{j['path']}")
        attr = spec.attributes.get("physics:jointEnabled") or Sdf.AttributeSpec(
            spec, "physics:jointEnabled", Sdf.ValueTypeNames.Bool)
        attr.default = False
    return len(opened)


def _prepend_api(spec, *names: str) -> None:
    """Add `names` to the spec's prepended apiSchemas, keeping what the spec already adds and deletes."""
    from pxr import Sdf

    old = spec.GetInfo("apiSchemas") if spec.HasInfo("apiSchemas") else Sdf.TokenListOp()
    new = Sdf.TokenListOp()
    new.prependedItems = [*(n for n in old.prependedItems if n not in names), *names]
    if old.appendedItems:
        new.appendedItems = [n for n in old.appendedItems if n not in names]
    if old.deletedItems:
        new.deletedItems = [n for n in old.deletedItems if n not in names]
    spec.SetInfo("apiSchemas", new)


def one_body_plan(stage) -> list[dict[str, Any]]:
    """What one_body needs to turn an asset of several rigid bodies into one, as a list of one entry ([] for an asset
    of fewer than two bodies): {bodies, joints (_part_paths entries below the root), mass, parts}. mass is the sum
    of the bodies' authored masses (a body's own, else its colliders'), None when a body has none. com is the bbox
    centre of all colliders when com_paths finds a body to correct, else None. parts are the prims with
    !resetXformStack!, with the matrix that puts them in the same place as an ordinary child."""
    from pxr import Gf, Usd, UsdGeom, UsdPhysics

    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    if not root:
        return []
    bodies = body_paths(stage)
    prims = [root.GetPrimAtPath(b["path"]) for b in bodies]
    if root.HasAPI(UsdPhysics.RigidBodyAPI):
        prims.insert(0, root)
    if len(prims) < 2:
        return []

    def own_mass(p) -> float:
        return float(p.GetAttribute("physics:mass").Get() or 0) if p.HasAPI(UsdPhysics.MassAPI) else 0.0

    def mass(body) -> float:
        if own_mass(body):
            return own_mass(body)
        total = 0.0
        it = iter(Usd.PrimRange(body, Usd.TraverseInstanceProxies()))
        for p in it:
            if p != body and p.HasAPI(UsdPhysics.RigidBodyAPI):
                it.PruneChildren()  # a nested body has its own mass
            elif p.HasAPI(UsdPhysics.CollisionAPI):
                if not own_mass(p):
                    return 0.0
                total += own_mass(p)
        return total

    masses = [mass(p) for p in prims]
    cache = UsdGeom.XformCache(Usd.TimeCode.Default())
    parts = []
    for part in scan_stage(stage):
        p = root.GetPrimAtPath(part["path"])
        m = cache.GetLocalToWorldTransform(p) * cache.GetLocalToWorldTransform(p.GetParent()).GetInverse()
        parts.append({**part, "matrix": [float(v) for row in m for v in row]})
    com = None
    if com_paths(stage):
        purposes = [UsdGeom.Tokens.default_, UsdGeom.Tokens.render, UsdGeom.Tokens.proxy, UsdGeom.Tokens.guide]
        boxes = UsdGeom.BBoxCache(Usd.TimeCode.Default(), purposes, True)
        box = Gf.Range3d()
        for p in Usd.PrimRange(root, Usd.TraverseInstanceProxies()):
            if p.HasAPI(UsdPhysics.CollisionAPI):
                box.UnionWith(boxes.ComputeRelativeBound(p, root).ComputeAlignedRange())
        com = None if box.IsEmpty() else [float(v) for v in box.GetMidpoint()]
    return [{"bodies": bodies, "joints": joint_paths(stage), "mass": sum(masses) if all(masses) else None,
             "com": com, "parts": parts}]


def scan_one_body(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """one_body_plan of the asset at `uri`, cached by uri."""
    return _scan_cached("one_body", one_body_plan, uri, cache_dir)


def one_body(stage, ref_path: str, plan: dict[str, Any]) -> int:
    """Make the asset at ref_path one rigid body (one_body_plan): PhysicsRigidBodyAPI moves from its parts to
    ref_path, with their masses added up, and the joints are off. The API is deleted and not merely disabled: the
    colliders of a disabled body did not join the body above it, and the products fell through the shelf.
    A part with !resetXformStack! becomes an ordinary child, or it would stay behind when the body moves. Call it
    after place(). Returns how many instances were opened."""
    from pxr import Gf, Sdf

    opened = remove_bodies(stage, ref_path, plan["bodies"], plan["joints"])
    layer = stage.GetEditTarget().GetLayer()

    def put(spec, name, type_name, value) -> None:
        attr = spec.attributes.get(name) or Sdf.AttributeSpec(spec, name, type_name)
        attr.default = value

    for p in plan["parts"]:
        if p.get("instance"):
            Sdf.CreatePrimInLayer(layer, f"{ref_path}/{p['instance']}").instanceable = False
        spec = Sdf.CreatePrimInLayer(layer, f"{ref_path}/{p['path']}")
        put(spec, OP, Sdf.ValueTypeNames.Matrix4d, Gf.Matrix4d(*p["matrix"]))
        put(spec, "xformOpOrder", Sdf.ValueTypeNames.TokenArray, [OP])
    root = Sdf.CreatePrimInLayer(layer, ref_path)
    _prepend_api(root, "PhysicsRigidBodyAPI", "PhysicsMassAPI")
    put(root, "physics:rigidBodyEnabled", Sdf.ValueTypeNames.Bool, True)
    if plan["mass"]:
        put(root, "physics:mass", Sdf.ValueTypeNames.Float, plan["mass"])
    return opened


def com_paths(stage) -> list[dict[str, Any]]:
    """[{path, com (x, y, z), instance}] for each rigid body under (or at) the default prim that has no authored
    physics:centerOfMass of its own while a collider below it does (SimReady food boxes write it on the mesh only;
    PhysX then takes twice the value: 0.1294 for a 0.0647 box centre). com is the bbox centre of the body's
    colliders in the body's own frame."""
    from pxr import Usd, UsdGeom, UsdPhysics

    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    if not root:
        return []
    purposes = [UsdGeom.Tokens.default_, UsdGeom.Tokens.render, UsdGeom.Tokens.proxy, UsdGeom.Tokens.guide]
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), purposes, True)
    com = "physics:centerOfMass"
    out = []
    for body in Usd.PrimRange(root, Usd.TraverseInstanceProxies()):
        if not body.HasAPI(UsdPhysics.RigidBodyAPI) or body.GetAttribute(com).HasAuthoredValue():
            continue
        cols, valued = [], False
        it = iter(Usd.PrimRange(body, Usd.TraverseInstanceProxies()))
        for p in it:
            if p != body and p.HasAPI(UsdPhysics.RigidBodyAPI):
                it.PruneChildren()  # a nested body has its own colliders
                continue
            if p.HasAPI(UsdPhysics.CollisionAPI):
                cols.append(p)
                valued = valued or p.GetAttribute(com).HasAuthoredValue()
        if not valued:
            continue
        box = None
        for c in cols:
            r = cache.ComputeRelativeBound(c, body).ComputeAlignedRange()
            if not r.IsEmpty():
                box = r if box is None else box.UnionWith(r)
        if box is None:
            continue
        mid = box.GetMidpoint()
        inst = None
        if body.IsInstanceProxy():
            a = body.GetParent()
            while a and a.IsInstanceProxy():
                a = a.GetParent()
            inst = a.GetPath().MakeRelativePath(root.GetPath()).pathString if a else None
        rel = "." if body == root else body.GetPath().MakeRelativePath(root.GetPath()).pathString
        out.append({"path": rel, "com": [float(v) for v in mid], "instance": inst})
    return out


def scan_com(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """Bodies of the asset at `uri` that need a centre of mass (com_paths), cached by uri."""
    return _scan_cached("com", com_paths, uri, cache_dir)


def set_com(stage, ref_path: str, bodies: list[dict[str, Any]]) -> int:
    """Author PhysicsMassAPI and physics:centerOfMass on each body under ref_path, like disable_bodies (Sdf overs in
    the edit target, instances holding one opened). Returns how many instances were opened."""
    from pxr import Gf, Sdf

    layer = stage.GetEditTarget().GetLayer()
    opened = set()
    for b in bodies:
        if b.get("instance") and b["instance"] not in opened:
            Sdf.CreatePrimInLayer(layer, f"{ref_path}/{b['instance']}").instanceable = False
            opened.add(b["instance"])
        spec = Sdf.CreatePrimInLayer(layer, ref_path if b["path"] == "." else f"{ref_path}/{b['path']}")
        _prepend_api(spec, "PhysicsMassAPI")
        attr = spec.attributes.get("physics:centerOfMass") or Sdf.AttributeSpec(
            spec, "physics:centerOfMass", Sdf.ValueTypeNames.Point3f)
        attr.default = Gf.Vec3f(*b["com"])
    return len(opened)


def scan_sdf(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """SDF mesh colliders of the asset at `uri` (sdf_paths), cached by uri."""
    return _scan_cached("sdf", sdf_paths, uri, cache_dir)


def box_colliders(stage, ref_path: str, colliders: list[dict[str, Any]]) -> int:
    """Author physics:approximation = boundingCube on each collider under ref_path, like disable_bodies (Sdf overs,
    instances holding one opened). Returns how many instances were opened."""
    from pxr import Sdf

    layer = stage.GetEditTarget().GetLayer()
    opened = set()
    for c in colliders:
        if c.get("instance") and c["instance"] not in opened:
            Sdf.CreatePrimInLayer(layer, f"{ref_path}/{c['instance']}").instanceable = False
            opened.add(c["instance"])
        path = ref_path if c["path"] == "." else f"{ref_path}/{c['path']}"
        spec = Sdf.CreatePrimInLayer(layer, path)
        attr = spec.attributes.get("physics:approximation") or Sdf.AttributeSpec(
            spec, "physics:approximation", Sdf.ValueTypeNames.Token, Sdf.VariabilityUniform)
        attr.default = "boundingCube"
    return len(opened)


def place(stage, unit_path: str, ref_path: str, parts: list[dict[str, Any]]) -> int:
    """Author the placed world matrix of each reset part under ref_path (the prim holding the reference). The
    matrix maps the asset's stage to the scene as the unit prim does. Returns how many parts were written."""
    from pxr import Gf, Sdf, Usd, UsdGeom

    if not parts:
        return 0
    unit = UsdGeom.XformCache(Usd.TimeCode.Default()).GetLocalToWorldTransform(stage.GetPrimAtPath(unit_path))
    for p in parts:
        if p.get("instance"):
            stage.OverridePrim(f"{ref_path}/{p['instance']}").SetInstanceable(False)
    n = 0
    for p in parts:
        prim = stage.OverridePrim(f"{ref_path}/{p['path']}")
        v = p["matrix"]
        m = Gf.Matrix4d(*v) * unit
        prim.CreateAttribute(OP, Sdf.ValueTypeNames.Matrix4d, custom=False).Set(m)
        prim.CreateAttribute("xformOpOrder", Sdf.ValueTypeNames.TokenArray, custom=False).Set(["!resetXformStack!", OP])
        n += 1
    return n


BOX = "agentic_sim_world_gen_box"
MERGE_OVERLAP = 0.002  # metres: boxes of one asset overlapping by more than this on every axis are not merged
MERGE_MIN_SIZE = 0.001  # metres: a flat mesh still gets a box this thick


def _merge_scan(stage) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """(entries, report) of merge_paths; report = {"merged", "overlap", "shear", "name"}: the bodies (relative paths)
    that qualified for merging and were merged, dropped because their box overlaps another body's, dropped because
    the body-to-root transform has a non-uniform scale with a rotation (PhysX would drop the shear), or dropped
    because the body already has a prim named agentic_sim_world_gen_box."""
    from pxr import Gf, Usd, UsdGeom, UsdPhysics

    report: dict[str, list[str]] = {"merged": [], "overlap": [], "shear": [], "name": []}
    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    if not root:
        return [], report
    rel = lambda p: "." if p == root else p.GetPath().MakeRelativePath(root.GetPath()).pathString
    purposes = [UsdGeom.Tokens.default_, UsdGeom.Tokens.render, UsdGeom.Tokens.proxy, UsdGeom.Tokens.guide]
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), purposes, True)
    xcache = UsdGeom.XformCache(Usd.TimeCode.Default())
    mpu = UsdGeom.GetStageMetersPerUnit(stage) or 1.0
    root_world = xcache.GetLocalToWorldTransform(root)
    # a unit of the root frame (where boxes are compared) in metres: metersPerUnit times the root's own scale
    root_scale = sum(Gf.Vec3d(root_world[i][0], root_world[i][1], root_world[i][2]).GetLength() for i in range(3)) / 3
    unit = mpu * (root_scale or 1.0)
    overlap_max, min_size = MERGE_OVERLAP / unit, MERGE_MIN_SIZE / unit
    root_inv = root_world.GetInverse()

    def to_root(p) -> Gf.Matrix4d:
        return xcache.GetLocalToWorldTransform(p) * root_inv

    def instance_of(p):
        if not p.IsInstanceProxy():
            return None
        a = p.GetParent()
        while a and a.IsInstanceProxy():
            a = a.GetParent()
        return a.GetPath().MakeRelativePath(root.GetPath()).pathString if a else None

    def sdf(p) -> bool:
        return (p.HasAPI(UsdPhysics.MeshCollisionAPI)
                and UsdPhysics.MeshCollisionAPI(p).GetApproximationAttr().Get() == "sdf")

    def sheared(m: Gf.Matrix4d) -> bool:
        """The rows of the 3x3 linear part (body to world, so the root's own scale counts) are not mutually
        orthogonal (relative tolerance 1e-3): rotate-then-scale (S*R) is fine, scale-then-rotate (R*S) is a shear."""
        rows = [Gf.Vec3d(m[i][0], m[i][1], m[i][2]) for i in range(3)]
        lens = [r.GetLength() for r in rows]
        if min(lens) == 0:
            return True
        return any(abs(Gf.Dot(rows[i], rows[j])) > 1e-3 * lens[i] * lens[j] for i, j in ((0, 1), (0, 2), (1, 2)))

    def mesh_box(mesh, body):
        """(min, max) of the mesh's points in the body's frame (an oriented mesh keeps its tight box)."""
        pts = UsdGeom.Mesh(mesh).GetPointsAttr().Get(Usd.TimeCode.Default())
        if not pts:
            return None
        m = xcache.GetLocalToWorldTransform(mesh) * xcache.GetLocalToWorldTransform(body).GetInverse()
        lo, hi = [float("inf")] * 3, [float("-inf")] * 3
        for p in pts:
            q = m.Transform(Gf.Vec3d(p))
            for i in range(3):
                lo[i], hi[i] = min(lo[i], q[i]), max(hi[i], q[i])
        return lo, hi

    def corners_in_root(lo, hi, body):
        m = to_root(body)
        pts = [m.Transform(Gf.Vec3d(x, y, z)) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
        return ([min(p[i] for p in pts) for i in range(3)], [max(p[i] for p in pts) for i in range(3)])

    cands: list[dict[str, Any]] = []  # qualified bodies
    others: list[tuple[Any, list[float], list[float]]] = []  # (body, lo, hi) in the root frame, colliders as they are
    for body in Usd.PrimRange(root, Usd.TraverseInstanceProxies()):
        if not body.HasAPI(UsdPhysics.RigidBodyAPI):
            continue
        cols, meshes = [], []
        it = iter(Usd.PrimRange(body, Usd.TraverseInstanceProxies()))
        for p in it:
            if p != body and p.HasAPI(UsdPhysics.RigidBodyAPI):
                it.PruneChildren()  # a nested body has its own colliders
                continue
            if p.HasAPI(UsdPhysics.CollisionAPI):
                cols.append(p)
                it.PruneChildren()  # a mesh below a collider is part of it
            elif (p.IsA(UsdGeom.Mesh) and UsdGeom.Imageable(p).ComputePurpose() != UsdGeom.Tokens.guide
                  and UsdGeom.Imageable(p).ComputeVisibility() != UsdGeom.Tokens.invisible):
                meshes.append(p)
        if not cols:
            continue
        rng = None
        for c in cols:
            r = cache.ComputeRelativeBound(c, root).ComputeAlignedRange()
            if not r.IsEmpty():
                rng = r if rng is None else rng.UnionWith(r)
        whole = ([*rng.GetMin()], [*rng.GetMax()]) if rng is not None else None
        entry = _merge_entry(body, cols, meshes, rel, cache, instance_of, sdf, mesh_box, min_size, root)
        if entry is None:
            if whole:
                others.append((body, *whole))
            continue
        if body.GetChild(BOX):
            report["name"].append(entry["body"])
            if whole:
                others.append((body, *whole))
            continue
        if sheared(xcache.GetLocalToWorldTransform(body)):
            report["shear"].append(entry["body"])
            if whole:
                others.append((body, *whole))
            continue
        lo = [c - s / 2 for c, s in zip(entry["box"]["center"], entry["box"]["size"])]
        hi = [c + s / 2 for c, s in zip(entry["box"]["center"], entry["box"]["size"])]
        entry["_root_box"] = corners_in_root(lo, hi, body)
        entry["_whole"] = whole
        cands.append(entry)

    def clash(a, b) -> bool:
        o = [min(a[1][i], b[1][i]) - max(a[0][i], b[0][i]) for i in range(3)]
        return all(v > 0 for v in o) and min(o) > overlap_max

    # A body dropped for overlap is compared with the others by its original colliders' bbox, not its merged box.
    # Dropping only grows (a monotone fixed point), so this ends after at most len(cands) rounds.
    dropped: set[int] = set()

    def box_of(c, gone):
        return (c["_whole"] or c["_root_box"]) if id(c) in gone else c["_root_box"]

    while True:
        new = {id(e) for e in cands if id(e) in dropped or any(
            clash(e["_root_box"], box_of(c, dropped)) for c in cands if c is not e)
            or any(clash(e["_root_box"], (lo, hi)) for _b, lo, hi in others)}
        if new == dropped:
            break
        dropped = new
    out = []
    for e in cands:
        if id(e) in dropped:
            report["overlap"].append(e["body"])
        else:
            report["merged"].append(e["body"])
            out.append(e)
    for e in cands:
        e.pop("_root_box")
        e.pop("_whole")
    return out, report


def _merge_entry(body, cols, meshes, rel, cache, instance_of, sdf, mesh_box, min_size, root):
    """The merge_paths entry of one body (without the overlap check), or None when it is left alone."""
    from pxr import UsdShade

    if not body.GetAttribute("physics:mass").HasAuthoredValue():
        return None
    if len(cols) < 2 or all(sdf(c) for c in cols):
        return None
    box = None
    for c in cols:
        r = cache.ComputeRelativeBound(c, body).ComputeAlignedRange()
        if not r.IsEmpty():
            box = r if box is None else box.UnionWith(r)
    if box is None:
        return None
    need = [0.9 * (box.GetMax()[i] - box.GetMin()[i]) for i in range(3)]
    best, best_vol = None, -1.0
    for m in meshes:
        r = cache.ComputeRelativeBound(m, body).ComputeAlignedRange()
        if r.IsEmpty():
            continue
        size = r.GetSize()
        if all(size[i] >= need[i] for i in range(3)) and size[0] * size[1] * size[2] > best_vol:
            best, best_vol = m, size[0] * size[1] * size[2]
    if best is None:
        return None
    mb = mesh_box(best, body)
    if mb is None:
        return None
    size = [max(mb[1][i] - mb[0][i], min_size) for i in range(3)]
    center = [(mb[0][i] + mb[1][i]) / 2 for i in range(3)]
    instances = []
    for p in (body, *cols, best):
        i = instance_of(p)
        if p == body and body.IsInstance():
            i = rel(body)
        if i and i not in instances:
            instances.append(i)
    entry = {"body": rel(body), "target": rel(best), "disable": [rel(c) for c in cols], "instances": instances,
             "box": {"center": center, "size": size}}
    bound = [UsdShade.MaterialBindingAPI(c).ComputeBoundMaterial("physics")[0] for c in cols]
    first = bound[0].GetPath() if bound[0] else None
    if first is not None and all(m and m.GetPath() == first for m in bound) and first.HasPrefix(root.GetPath()):
        entry["material"] = rel(bound[0].GetPrim())
    return entry


def merge_paths(stage) -> list[dict[str, Any]]:
    """[{body, target, disable, instances, box[, material]}] (paths relative to the default prim, "." for the root)
    for each rigid body whose several colliders (at least one not an SDF) are better one box (a product of 32
    convex hulls, one 6.8 mm thick, made 12/56 unstable on a shelf; one box made 0/56). Left alone: a body with
    fewer than two colliders, only SDF colliders (box_colliders handles those per prim), no authored physics:mass
    (mass would then follow the new box volume), or no visible mesh. The target is the largest Mesh below the body
    (nested bodies excluded) that has no CollisionAPI, is no descendant of a collider, is not a guide, and covers at
    least 90% of the colliders' bbox on every axis (the body's frame). The target only supplies the size: "box" is
    {center, size} of its points in the body's frame (at least 1 mm per axis), merge_colliders writes a Cube there.
    disable lists every collider of the body; instances the instanceable ancestors to open.

    Why a Cube and not physics:approximation = boundingCube on the mesh: PhysX fits boundingCube to the vertices
    as an ORIENTED box (a garden pot came out rotated 48 deg about z, so a row of pots overlapped and yawed at the
    first step). A convex hull has no such tilt but lets round items roll. The box here is axis-aligned in the
    body's frame, which was measured not to overlap neighbouring pots.

    A body is left out (see merge_report) when its box overlaps another rigid body's box (or, for a body that is
    not merged, its colliders' bbox) of the same asset by more than 2 mm on every axis, as nested trays do
    (a stack of paper trays: three bodies, each box covering the whole tray), when the body-to-root
    transform has a non-uniform scale with a rotation other than a swap of axes (PhysX drops the shear and the
    box would shift), or when the body already has a child named agentic_sim_world_gen_box.

    The disabled colliders' physics material would be lost (PhysX falls back to its defaults), so when every
    collider of the body resolves to the same physics-purpose material, "material" is that material's path
    relative to the default prim; mixed materials are not carried over."""
    return _merge_scan(stage)[0]


def merge_report(stage) -> dict[str, list[str]]:
    """Which rigid bodies (paths relative to the default prim) merge_paths merged and why others were dropped:
    {"merged": ..., "overlap": box overlaps another body's by over 2 mm, "shear": non-uniform scale with a
    rotation, "name": an agentic_sim_world_gen_box prim exists}. Bodies left alone for the plain reasons (one collider,
    no mass, ...) are in none of them."""
    return _merge_scan(stage)[1]


def scan_merge(uri: str, cache_dir: str | Path) -> list[dict[str, Any]]:
    """Bodies of the asset at `uri` whose colliders merge into one box (merge_paths), cached by uri."""
    return _scan_cached("stock_merge5", merge_paths, uri, cache_dir)


def merge_colliders(stage, ref_path: str, bodies: list[dict[str, Any]]) -> int:
    """For each merge_paths entry under ref_path: physics:collisionEnabled = false on every collider of the body, and
    a Cube `agentic_sim_world_gen_box` defined directly under the body (size 1, translate + scale only so it stays
    axis-aligned in the body's frame, purpose guide, CollisionAPI + PhysxCollisionAPI by name so only pxr is needed,
    contactOffset 0.002 / restOffset 0, the values the measurements used). The visual mesh is not touched: PhysX's
    boundingCube is an oriented box and tilted a pot 48 deg. Sdf in the edit target like box_colliders (the
    Cube is a def: CreatePrimInLayer makes an over), instances holding one opened, the body's own ancestor too
    (a prim cannot be added under an instance proxy). An entry's "material" (the disabled colliders' physics
    material, else PhysX defaults) is bound to the Cube as material:binding:physics. Returns how many instances
    were opened."""
    from pxr import Gf, Sdf, Vt

    layer = stage.GetEditTarget().GetLayer()
    opened = set()

    def at(rel: str) -> str:
        return ref_path if rel == "." else f"{ref_path}/{rel}"

    def put(spec, name, type_name, value, variability=Sdf.VariabilityVarying) -> None:
        attr = spec.attributes.get(name) or Sdf.AttributeSpec(spec, name, type_name, variability)
        attr.default = value

    for b in bodies:
        for i in b.get("instances", []):
            if i not in opened:
                Sdf.CreatePrimInLayer(layer, f"{ref_path}/{i}").instanceable = False
                opened.add(i)
        for d in b["disable"]:
            put(Sdf.CreatePrimInLayer(layer, at(d)), "physics:collisionEnabled", Sdf.ValueTypeNames.Bool, False)
        spec = Sdf.CreatePrimInLayer(layer, f"{at(b['body'])}/{BOX}")
        spec.specifier = Sdf.SpecifierDef
        spec.typeName = "Cube"
        spec.SetInfo("apiSchemas", Sdf.TokenListOp.Create(prependedItems=["PhysicsCollisionAPI", "PhysxCollisionAPI"]))
        put(spec, "size", Sdf.ValueTypeNames.Double, 1.0)
        put(spec, "extent", Sdf.ValueTypeNames.Float3Array,
            Vt.Vec3fArray([Gf.Vec3f(-.5, -.5, -.5), Gf.Vec3f(.5, .5, .5)]))
        put(spec, "xformOp:translate", Sdf.ValueTypeNames.Double3, Gf.Vec3d(*b["box"]["center"]))
        put(spec, "xformOp:scale", Sdf.ValueTypeNames.Float3, Gf.Vec3f(*b["box"]["size"]))
        put(spec, "xformOpOrder", Sdf.ValueTypeNames.TokenArray, Vt.TokenArray(["xformOp:translate", "xformOp:scale"]),
            Sdf.VariabilityUniform)
        put(spec, "purpose", Sdf.ValueTypeNames.Token, "guide", Sdf.VariabilityUniform)
        put(spec, "physics:collisionEnabled", Sdf.ValueTypeNames.Bool, True)
        put(spec, "physxCollision:contactOffset", Sdf.ValueTypeNames.Float, 0.002)
        put(spec, "physxCollision:restOffset", Sdf.ValueTypeNames.Float, 0.0)
        if b.get("material"):
            rel = spec.relationships.get("material:binding:physics") or Sdf.RelationshipSpec(
                spec, "material:binding:physics")
            rel.targetPathList.explicitItems = [Sdf.Path(at(b["material"]))]
    return len(opened)
