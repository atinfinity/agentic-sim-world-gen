"""USDCraft-Daily-10K's soft objects as one rigid body each.

Eight of ten objects are cloth, foam, rubber or cables: deformable bodies (OmniPhysics... / Physx...Deformable...)
and chains of small rigid bodies on D6 joints. A world of agentic_sim_world_gen's is a place for a robot to move in: a deformable
body needs GPU dynamics and time in every step, and a cable blows up as an articulation even at rest. So compose
references rigid.usda, a small layer over the untouched model.usdc:

- the APIs of the deformable bodies, of the parts' rigid bodies, of articulations and of filtered pairs are deleted, the
  joints and the attachments are off;
- /Asset is the rigid body, with the masses of all parts added up;
- the colliders of the rigid parts stay (their cooked approximations are the dataset's); each deformable body gets a
  convex hull per visible mesh, or, when all of them are thinner than THIN, one box around them of at least THIN;
- a low, wide object (a cushion, a bean bag) gets a flat foot below its hulls: a real one is pressed flat by its weight,
  the rigid one would rock on its round bottom.

What it is not: the object does not bend, a bag is closed to what is put in it, and its rigid parts (a zip, a lid) do
not move. An object without a deformable body and without a cable keeps its own physics (needed() is False).
"""

from __future__ import annotations

import contextlib
import json
import math
from pathlib import Path

NAME = "rigid.usda"
DENSEST = 25000.0  # kg/m3 of the bounding box: one blood bag of the dataset says 278 kg
THIN = 0.002  # m: PhysX has no hull of a flat sheet, and a thinner box is missed by what falls on it
LOW = 0.7  # height over the shorter side up to which an object has a foot: a ball rolls, a doll may fall over
FOOT = 0.1  # the foot is as wide as the object is within this share of its height from the bottom
SOFT = "OmniPhysicsDeformableBodyAPI"
CABLE_JOINT = "PhysicsJoint"  # the D6 joints between the links of a rope; doors and lids have typed joints
ATTACHMENT = "PhysxAutoDeformableAttachmentAPI"
BODY_APIS = ("PhysicsRigidBodyAPI", "PhysxRigidBodyAPI", "PhysicsMassAPI", "PhysicsArticulationRootAPI",
             "PhysxArticulationAPI", "PhysicsFilteredPairsAPI")
COLLIDER_APIS = ("PhysicsCollisionAPI", "PhysxCollisionAPI", "PhysicsMeshCollisionAPI")


def _apis(prim) -> list[str]:
    """The applied schemas as written: usd-core does not know the OmniPhysics and Physx ones."""
    op = prim.GetMetadata("apiSchemas")
    return list(op.GetAddedOrExplicitItems()) if op else []


def needed(stage) -> bool:
    """Whether the object has a deformable body or a cable."""
    return any(p.GetTypeName() == CABLE_JOINT or SOFT in _apis(p) for p in stage.Traverse())


def _is_joint(prim) -> bool:
    return prim.GetTypeName().startswith("Physics") and prim.GetTypeName().endswith("Joint")


def _soft_owner(prim, soft: set, rigid: set):
    """The deformable body a prim belongs to (the nearest body above it), or None."""
    p = prim
    while p and not p.IsPseudoRoot():
        if p.GetPath() in soft:
            return p.GetPath()
        if p.GetPath() in rigid:
            return None
        p = p.GetParent()
    return None


def _box(stage, path, low, high) -> None:
    """A box collider that is not seen."""
    from pxr import Gf, UsdGeom, UsdPhysics

    cube = UsdGeom.Cube.Define(stage, path)
    cube.CreatePurposeAttr(UsdGeom.Tokens.guide)
    cube.CreateSizeAttr(1.0)
    cube.CreateExtentAttr([(-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)])
    cube.AddTranslateOp().Set(Gf.Vec3d(*((a + b) / 2 for a, b in zip(low, high))))
    cube.AddScaleOp().Set(Gf.Vec3f(*(b - a for a, b in zip(low, high))))
    UsdPhysics.CollisionAPI.Apply(cube.GetPrim())


def _foot(stage, root, meshes: list) -> tuple[list[float], list[float]] | None:
    """The box under a low object with these hulls, in the frame of root, or None."""
    from pxr import Usd, UsdGeom

    cache = UsdGeom.XformCache(Usd.TimeCode.Default())
    pts = []
    for p in map(stage.GetPrimAtPath, meshes):
        m, _ = cache.ComputeRelativeTransform(p, root)
        pts += [m.Transform(q) for q in UsdGeom.Mesh(p).GetPointsAttr().Get() or []]
    if not pts:
        return None
    low, high = ([f(q[i] for q in pts) for i in range(3)] for f in (min, max))
    size = [b - a for a, b in zip(low, high)]
    if size[2] > LOW * min(size[:2]):
        return None
    base = [q for q in pts if q[2] <= low[2] + FOOT * size[2]]
    (x0, y0), (x1, y1) = ([f(q[i] for q in base) for i in range(2)] for f in (min, max))
    if min(x1 - x0, y1 - y0) < THIN:
        return None
    return [x0, y0, low[2]], [x1, y1, low[2] + THIN]


def write(folder: Path, model: str = "model.usdc") -> str:
    """Write folder/rigid.usda over folder/model.usdc when the object is soft. Returns the file to reference."""
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

    src = Usd.Stage.Open(str(folder / model))
    root = src.GetDefaultPrim() if src else None
    if not root or not needed(src):
        return model
    layer = Sdf.Layer.CreateAnonymous(".usda")
    layer.subLayerPaths.append(str((folder / model).resolve()))
    stage = Usd.Stage.Open(layer)
    root = stage.GetPrimAtPath(root.GetPath())
    prims = list(Usd.PrimRange(root))
    apis = {p.GetPath(): _apis(p) for p in prims}
    soft = {k for k, a in apis.items() if SOFT in a}
    rigid = {k for k, a in apis.items() if "PhysicsRigidBodyAPI" in a}

    mass, weighed = 0.0, True
    for path in soft | rigid:
        p = stage.GetPrimAtPath(path)
        m = float(p.GetAttribute("omniphysics:mass" if path in soft else "physics:mass").Get() or 0.0)
        mass, weighed = mass + m, weighed and m > 0

    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render])
    boxes = {k: Gf.Range3d() for k in soft}  # what is seen of each deformable body, in the frame of /Asset
    hulls: dict = {k: [] for k in soft}
    drops, off, unbind = [], [], []  # what to edit, after everything is read
    for p in prims:
        if p.GetTypeName() == "Material" or p.GetTypeName() == "Shader":
            continue
        a, owner = apis[p.GetPath()], _soft_owner(p, soft, rigid)
        drop = [n for n in a if n.startswith("OmniPhysics") or (n.startswith("Physx") and "Deformable" in n)]
        drop += [n for n in a if n in BODY_APIS]
        if owner is not None:
            drop += [n for n in a if n in COLLIDER_APIS]
            if (rel := p.GetRelationship("material:binding:physics")) and rel.GetTargets():
                unbind.append(p.GetPath())  # a material of the deformable body
            if p.IsA(UsdGeom.Mesh) and UsdGeom.Imageable(p).ComputeVisibility() != UsdGeom.Tokens.invisible:
                box = cache.ComputeRelativeBound(p, root).ComputeAlignedRange()  # empty for a guide
                if not box.IsEmpty():
                    boxes[owner].UnionWith(box)
                    if min(box.GetSize()) >= THIN:
                        hulls[owner].append(p.GetPath())
        drops += [(p.GetPath(), n) for n in dict.fromkeys(drop)]
        if _is_joint(p) or ATTACHMENT in a:
            off.append(p.GetPath())
    for path, name in drops:
        stage.GetPrimAtPath(path).RemoveAppliedSchema(name)
    for path in unbind:
        stage.GetPrimAtPath(path).GetRelationship("material:binding:physics").SetTargets([])
    for path in off:
        stage.GetPrimAtPath(path).SetActive(False)
    for i, path in enumerate(sorted(soft)):
        for p in map(stage.GetPrimAtPath, hulls[path]):
            UsdPhysics.CollisionAPI.Apply(p)
            UsdPhysics.MeshCollisionAPI.Apply(p).CreateApproximationAttr(UsdPhysics.Tokens.convexHull)
        if not hulls[path] and not boxes[path].IsEmpty():
            low, high = pad(boxes[path].GetMin(), boxes[path].GetMax())
            _box(stage, root.GetPath().AppendChild(f"soft_collider_{i}"), low, high)
    if foot := _foot(stage, root, [p for ps in hulls.values() for p in ps]):
        _box(stage, root.GetPath().AppendChild("soft_foot"), *foot)
    UsdPhysics.RigidBodyAPI.Apply(root)
    seen = cache.ComputeRelativeBound(root, root).ComputeAlignedRange()
    if weighed and believable(mass, seen.GetMin(), seen.GetMax()):  # else PhysX works one out of the colliders
        UsdPhysics.MassAPI.Apply(root).CreateMassAttr(mass)

    layer.defaultPrim = root.GetName()
    UsdGeom.SetStageUpAxis(stage, UsdGeom.GetStageUpAxis(src))
    UsdGeom.SetStageMetersPerUnit(stage, UsdGeom.GetStageMetersPerUnit(src))
    UsdPhysics.SetStageKilogramsPerUnit(stage, UsdPhysics.GetStageKilogramsPerUnit(src))
    final = Sdf.Layer.CreateAnonymous(".usda")  # apart from the stage, which would look for the relative path
    final.TransferContent(layer)
    final.subLayerPaths[0] = f"./{model}"
    out = folder / NAME
    text = final.ExportToString()
    if not out.is_file() or out.read_text(encoding="utf-8") != text:
        out.write_text(text, encoding="utf-8")
        if old := Sdf.Layer.Find(str(out)):  # composed before in this process
            old.Reload(True)
    return NAME


def believable(mass: float, low, high) -> bool:
    """Whether something of this size can weigh this much."""
    a, b = pad(low, high)
    return 0 < mass <= DENSEST * (b[0] - a[0]) * (b[1] - a[1]) * (b[2] - a[2])


def pad(low, high) -> tuple[list[float], list[float]]:
    """A box of at least THIN on each axis. It grows downwards on z: a sheet lies on its box, so that what is seen of a
    rug sunk to the floor's level stays above the floor."""
    lo, hi = [float(v) for v in low], [float(v) for v in high]
    for i in (0, 1):
        if hi[i] - lo[i] < THIN:
            c = (lo[i] + hi[i]) / 2
            lo[i], hi[i] = c - THIN / 2, c + THIN / 2
    lo[2] = min(lo[2], hi[2] - THIN)
    return lo, hi


def proud_kept(usd_file: Path) -> float:
    """proud(), kept in surface.json next to the file: a pile of many faces takes seconds. The folder is
    the download cache's, one per object and dataset commit (usdcraft.proud)."""
    kept = usd_file.parent / "surface.json"
    try:
        return float(json.loads(kept.read_text(encoding="utf-8"))["proud_m"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    value = round(proud(usd_file), 5)
    with contextlib.suppress(OSError):  # a read-only cache: measured again next time
        kept.write_text(json.dumps({"proud_m": value}), encoding="utf-8")
    return value


def proud(usd_file: Path, cells: int = 96) -> float:
    """How far (m) the highest point of a mat or a garment stands above the surface seen from above: a rivet of a pair
    of jeans, the tips of a pile. That surface is the height which nine tenths of its area reach, looked down on at the
    centers of a grid of cells."""
    from pxr import Usd, UsdGeom

    stage = Usd.Stage.Open(str(usd_file))
    cache, meshes = UsdGeom.XformCache(Usd.TimeCode.Default()), []
    for p in stage.Traverse():
        if p.IsA(UsdGeom.Mesh) and UsdGeom.Imageable(p).ComputePurpose() in ("default", "render") \
                and UsdGeom.Imageable(p).ComputeVisibility() != UsdGeom.Tokens.invisible:
            m, g = cache.GetLocalToWorldTransform(p), UsdGeom.Mesh(p)
            pts = [tuple(m.Transform(q)) for q in g.GetPointsAttr().Get() or []]
            if pts:
                meshes.append((pts, g.GetFaceVertexCountsAttr().Get() or [], g.GetFaceVertexIndicesAttr().Get() or []))
    if not meshes:
        return 0.0
    low, high = ([f(q[i] for pts, _, _ in meshes for q in pts) for i in range(3)] for f in (min, max))
    if min(high[0] - low[0], high[1] - low[1]) <= 0:
        return 0.0
    sx, sy = cells / (high[0] - low[0]), cells / (high[1] - low[1])
    top: dict[tuple[int, int], float] = {}
    for pts, counts, index in meshes:
        flat = [((x - low[0]) * sx - 0.5, (y - low[1]) * sy - 0.5, z) for x, y, z in pts]  # cell centers are whole numbers
        at = 0
        for n in counts:
            face = [flat[j] for j in index[at:at + n]]
            at += n
            for k in range(1, n - 1):
                _look_down(top, face[0], face[k], face[k + 1])
    heights = sorted(top.values())
    return (high[2] - heights[len(heights) // 10]) * (UsdGeom.GetStageMetersPerUnit(stage) or 1.0) if heights else 0.0


def _look_down(top: dict, a, b, c) -> None:
    """Raise top[(i, j)] to the height of the triangle over each whole-numbered point it covers."""
    i0, i1 = math.ceil(min(a[0], b[0], c[0])), math.floor(max(a[0], b[0], c[0]))
    j0, j1 = math.ceil(min(a[1], b[1], c[1])), math.floor(max(a[1], b[1], c[1]))
    area = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
    if i0 > i1 or j0 > j1 or not area:
        return
    for i in range(i0, i1 + 1):
        for j in range(j0, j1 + 1):
            u = ((i - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (j - a[1])) / area
            v = ((b[0] - a[0]) * (j - a[1]) - (i - a[0]) * (b[1] - a[1])) / area
            if u >= -1e-9 and v >= -1e-9 and u + v <= 1 + 1e-9:
                z = a[2] + u * (b[2] - a[2]) + v * (c[2] - a[2])
                if z > top.get((i, j), -math.inf):
                    top[i, j] = z
