"""Can the robot get over it? Drive the robot of a robot.usda (from `agentic-sim-world-gen add_robot`) over rug edges and cables
in Isaac Sim 6.1 (headless) and print one line per lane; --out writes all runs as JSON.

    <venv>/bin/python scripts/isaac/traverse.py out/study/robot.usda --lanes rug:10 rug:10@45 cable:6 cables:6@30 \
        --speeds 0.2 0.47 --out out/study/traverse.json

The scene around the robot is switched off: the lanes are built next to it, each on its own floor. The robot drives
straight on (open loop, with the wheel targets of ros_run.py: the same solver settings and acceleration as Nav2's).
A lane is  kind:value[@angle][/friction]:
  flat                nothing, the reference
  rug:<mm>            a fixed plate this thick with the bevelled edge of a generated rug (agentic_sim_world_gen.usd.rug)
  plate:<mm>          the same with a square edge
  cable:<mm>          a fixed round cable of this diameter; cables:<mm> are two of them, 30 mm apart
  usd:<file>          a USD placed on the floor as it is, e.g. a loose cable or a rug of USDCraft-Daily-10K.
                      An articulation is run as plain joints: USDCraft's cables are unstable as one.
                      Cloth, rugs and soft toys (deformable bodies) need PhysX on the GPU
  rigid:<file>        a stand-in for the soft thing of that USD, to compare: a loose plate of its size and thickness for
                      a rug or cloth, a hard body of the same shape for a toy; the same mass and friction
@angle [deg] is between the direction of travel and the edge or cable: 90 (default) is straight across.
/friction is that of the plate or cable (default: rug 0.8 static / 0.7 dynamic like materials.py's Carpet, cable 0.5).

Every line: runs that got over / all runs; the slowest forward speed on the way (mean of 0.1 s); the largest tilt;
the largest change of heading; how much farther the wheels turned than the robot went. "over" means that the whole
robot is past the obstacle in twice the nominal time, never stood still for 2 s and did not fall. For usd and rigid
lanes also
  dragged   how far the thing was moved (the farthest body; the middle of a cloth)
  rose      how far the robot was lifted
  pushed    runs where the robot got as far, but with the thing still in front of or under it; not over
and for soft things
  bent      the farthest any point of it got from where it would be if it had only moved and turned as a whole
  through   runs where the wheels sank through it and ran on the floor: in the middle of the thing the robot was lifted
            by less than a third of its height (ride_mm in the JSON; rose is the most on the whole run). Not over: with
            other solver settings a TurtleBot3 "crossed" a soft rug like this. Meant for flat things under both
            wheels that stay in place: a crumpled or dragged one can be called through without having sunk.
            --turn does not check this
--turn: the robot starts on the middle of the thing (or floor) and turns on the spot by 360 degrees at 1 rad/s instead.
"over" then means that it turned by at least 90 % of that; there is no slowest speed.
A LiDAR made of PhysX raycasts (/scan of ros_run.py) does not see deformable bodies: Isaac Sim 6.1 returns no hit.
PhysX runs on the GPU, as in ros_run.py (the default of a scene that does not say). --cpu is not a shortcut: at 0.47 m/s
a TurtleBot3 got over a fixed 9 mm cable in 75 of 80 runs on the CPU and in 2 of 20 on the GPU.
Every run starts at a random distance and with the wheels turned by random angles (--seed; the same for every lane). Near the
limit 5 runs are too few: a TurtleBot3 crossed a 6 mm cable in 14 of 20 runs, so 5 out of 5 is no surprise (1 in 6).
"stopped at" is where its root (between the wheels) was then, in mm from the middle of the obstacle.
Exit code: 0 ok (also when the robot gets stuck), 1 stage or argument problem.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ACC = 2.5  # [m/s^2] speed ramp, like Nav2's velocity smoother
FLOOR_MU = (0.5, 0.4)  # materials.py: Wood
MU = {"rug": (0.8, 0.7), "plate": (0.8, 0.7), "cable": (0.5, 0.5), "cables": (0.5, 0.5)}
PAIR_GAP = 0.03  # [m] between the axes of two cables
WINDOW = 0.1  # [s] the speed is averaged over this
STUCK = 2.0  # [s] without getting any farther: the run ends
SPACING = 6.0  # [m] between lanes
START_SPREAD = 0.06  # [m]
TURN = 1.0  # [rad/s] of --turn
SOFT_ITERATIONS = 255  # of the solver, for deformable bodies
FELL = 60.0  # [deg] of tilt: the robot fell over, the run ends
SETTLE = 2.5  # [s] for loose things to fall and settle before the first run


def parse_lane(text: str) -> dict:
    """{"name", "kind", "h" [m], "angle" [deg], "mu", "usd"} of a lane argument; ValueError when it is none."""
    m = re.fullmatch(r"(?:flat|(rug|plate|cables?):(\d+(?:\.\d+)?)|(usd|rigid):(.+?))(?:@(\d+(?:\.\d+)?))?(?:/(\d*\.\d+|\d+))?", text)
    if m is None:
        raise ValueError(f"bad lane {text!r} (expected flat, rug:<mm>, plate:<mm>, cable:<mm>, cables:<mm>, "
                         "usd:<file> or rigid:<file>, then @<angle> and /<friction> if needed)")
    kind = m[1] or m[3] or "flat"
    angle = float(m[5] or 90)
    if not 20 <= angle <= 90:
        raise ValueError(f"lane {text!r}: the angle must be 20 to 90 degrees")
    if kind == "flat" and (m[5] or m[6]) or m[4] and m[6]:
        raise ValueError(f"lane {text!r}: {'flat takes no angle and no friction' if kind == 'flat' else 'a usd lane takes no friction (it keeps its own)'}")
    h = float(m[2] or 0) / 1000
    if m[1] and not 0 < h <= 0.1:
        raise ValueError(f"lane {text!r}: the height must be above 0 and at most 100 mm")
    mu = (float(m[6]),) * 2 if m[6] else MU.get(kind, FLOOR_MU)
    return {"name": text, "kind": kind, "h": h, "angle": angle, "mu": mu, "usd": m[4]}


def reach(half_len: float, half_width: float, angle: float) -> float:
    """Largest |x| at which a robot track |y| <= half_width meets a strip |x'| <= half_len turned to `angle`."""
    a = math.radians(angle)
    return half_len / math.sin(a) + half_width / math.tan(a)


def rug_section(length: float, h: float, square: bool) -> list[tuple[float, float]]:
    """(x, z) of the plate's cross-section, counter-clockwise from the bottom left; the bevel is agentic_sim_world_gen.usd.rug's."""
    b = 0.0 if square else min(h * 0.6, 0.01)
    x = length / 2
    return [(-x, 0.0), (x, 0.0), (x - b, h), (-x + b, h)]


def bent(p, q) -> float:
    """Largest distance [m] of the points q from p moved and turned as a whole (the best fit): 0 for a rigid body."""
    p, q = np.asarray(p, float), np.asarray(q, float)
    a, b = p - p.mean(axis=0), q - q.mean(axis=0)
    u, _, vt = np.linalg.svd(a.T @ b)
    u[:, -1] *= np.sign(np.linalg.det(u @ vt))
    return float(np.linalg.norm(a @ (u @ vt) - b, axis=1).max())


def is_soft(path: str) -> bool:
    from pxr import Usd

    stage = Usd.Stage.Open(path)
    return any("OmniPhysicsDeformableBodyAPI" in p.GetPrimTypeInfo().GetAppliedAPISchemas() for p in stage.Traverse())


def single_mesh(path: str) -> str:
    """The USD to use for a thing: itself, or a temporary copy with its cloth as one mesh. The rugs of USDCraft are a body
    prim with a simulation mesh and a skin below it. Isaac Sim 6.1 crashes on that skin at the start, and ignores the
    contact offsets of a simulation mesh below the body: such a rug floats 20 mm above the floor. With everything on
    one mesh, like USDCraft's T-shirt, neither happens."""
    from pxr import Sdf, Usd, UsdGeom, UsdShade

    def has(p, name):
        return name in p.GetPrimTypeInfo().GetAppliedAPISchemas()

    stage = Usd.Stage.Open(path)
    split = [(b, next((c for c in b.GetChildren() if has(c, "OmniPhysicsSurfaceDeformableSimAPI")), None))
             for b in stage.Traverse() if has(b, "OmniPhysicsDeformableBodyAPI")]
    split = [(b.GetPath(), c.GetPath()) for b, c in split if c]
    if not split:
        return path
    flat = stage.Flatten()  # with absolute texture paths
    old = Usd.Stage.Open(flat)
    fd, name = tempfile.mkstemp(suffix=".usda", prefix="traverse_")
    os.close(fd)
    out = Sdf.Layer.CreateAnonymous(".usda")
    out.TransferContent(flat)
    new = Usd.Stage.Open(out)
    for body, sim in split:
        b = old.GetPrimAtPath(body)
        skin = next((c for c in Usd.PrimRange(b) if c.IsA(UsdGeom.Mesh) and c.GetPath() != sim), None)
        look = UsdShade.MaterialBindingAPI(skin or b).ComputeBoundMaterial()[0]
        phys = UsdShade.MaterialBindingAPI(old.GetPrimAtPath(sim)).ComputeBoundMaterial("physics")[0]
        place = UsdGeom.Xformable(b).GetLocalTransformation() if UsdGeom.Xformable(b) else None
        for m in (look, phys):
            if m and m.GetPath().HasPrefix(body):
                raise RuntimeError(f"{path}: the material {m.GetPath()} is inside the soft body; move it out of it")
        new.RemovePrim(body)
        Sdf.CopySpec(flat, sim, out, body)
        m = new.GetPrimAtPath(body)
        for api in b.GetPrimTypeInfo().GetAppliedAPISchemas():
            if api.startswith(("Omni", "Physx")):
                m.AddAppliedSchema(api)
        for a in b.GetAuthoredAttributes():
            if a.GetName().lower().startswith(("omniphysics:", "physx")):
                Sdf.CopySpec(flat, a.GetPath(), out, body.AppendProperty(a.GetName()))
        if place is not None:
            x = UsdGeom.Xformable(m)
            place = UsdGeom.Xformable(old.GetPrimAtPath(sim)).GetLocalTransformation() * place
            x.ClearXformOpOrder()
            x.MakeMatrixXform().Set(place)
        UsdGeom.Imageable(m).CreatePurposeAttr("default")
        bind = UsdShade.MaterialBindingAPI.Apply(m)
        if phys:  # it may be bound on the body, or higher
            bind.Bind(UsdShade.Material(new.GetPrimAtPath(phys.GetPath())), UsdShade.Tokens.weakerThanDescendants, "physics")
        if look:
            bind.Bind(UsdShade.Material(new.GetPrimAtPath(look.GetPath())))
    out.Export(name)
    return name


def summarize(t, x, tilt, yaw, wheel, v: float, goal: float) -> dict:
    """One run from its samples: time [s], x [m], tilt and heading [deg], distance the wheels turned [m]."""
    t, x, tilt, yaw, wheel = (np.asarray(a, float) for a in (t, x, tilt, yaw, wheel))
    yaw = np.degrees(np.unwrap(np.radians(yaw)))
    n = max(1, round(WINDOW / float(np.median(np.diff(t)))))
    speed = (x[n:] - x[:-n]) / (t[n:] - t[:-n])
    start = np.searchsorted(t, t[0] + v / ACC + 2 * WINDOW)  # past the ramp
    return {"over": bool(x[-1] >= goal), "slowest": round(float(speed[start:].min()), 3) if len(speed) > start else None,
            "tilt": round(float(tilt.max()), 1), "yaw": round(float(np.abs(yaw - yaw[0]).max()), 1),
            "slip_mm": round(float((wheel[-1] - wheel[0]) - (x[-1] - x[0])) * 1000, 1), "x": round(float(x[-1]), 3),
            "seconds": round(float(t[-1] - t[0]), 2)}


def ride(x, z, x_half: float) -> float | None:
    """How far the robot is lifted [m] on the middle half of a thing that reaches x_half to both sides of x = 0: the
    median, as a wheel that sinks through still hops over the edge. z[0] is its height on the floor."""
    x, z = np.asarray(x, float), np.asarray(z, float)
    on = np.abs(x) < x_half / 2
    return float(np.median(z[on]) - z[0]) if on.any() else None


def sank(lift: float | None, top: float) -> bool:
    """Did the wheels run on the floor under a soft thing? lift: ride(); top: the highest point of the thing on the
    track [m]. Cloth that settled into the floor has no height left: then half a millimetre of lift is asked for."""
    return lift is not None and bool(lift < max(top / 3, 0.0005))


def line(name: str, v: float, runs: list[dict], unit: str = "m/s") -> str:
    def worst(k, f=max):
        got = [r[k] for r in runs if r.get(k) is not None]
        return f(got) if got else float("nan")

    turn = any("turned" in r for r in runs)
    s = (f"{name:22s} {v:4.2f} {unit}  over {sum(r['over'] for r in runs)}/{len(runs)}"
         + ("" if turn else f"  slowest {worst('slowest', min):6.3f}") + f"  tilt {worst('tilt'):5.1f}  yaw {worst('yaw'):5.1f}  slip {worst('slip_mm'):7.1f} mm")
    pushed = [r for r in runs if r.get("pushed")]
    through = [r for r in runs if r.get("through")]
    stopped = [r for r in runs if not (r["over"] or r.get("pushed") or r.get("through"))]
    if pushed:
        s += f"  pushed {len(pushed)}"
    if through:
        s += f"  through {len(through)}"
    if stopped and not turn:
        s += "  stopped at " + " ".join(f"{r['x'] * 1000:.0f}" for r in stopped)
    for k, word in (("turned", "turned at least"), ("dragged_mm", "dragged"), ("rose_mm", "rose"), ("bent_mm", "bent")):
        if any(k in r for r in runs):
            s += f"  {word} {worst(k, min):.0f} deg" if k == "turned" else f"  {word} {worst(k):6.1f} mm"
    return s


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("robot_usd", type=Path)
    ap.add_argument("--prim", default="/World/Robot")
    ap.add_argument("--lanes", nargs="+", required=True)
    ap.add_argument("--speeds", nargs="+", type=float, default=[0.2, 0.47])
    ap.add_argument("--turn", action="store_true", help="turn on the spot on the thing instead of driving over it")
    ap.add_argument("--reps", type=int, default=20)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--cpu", action="store_true", help="PhysX on the CPU (to compare; 2 to 3 times faster)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--frames", type=Path, help="write a PNG every 1/15 s of sim time into this folder (slow)")
    a = ap.parse_args()
    try:
        lanes = [parse_lane(s) for s in a.lanes]
        for ln in lanes:
            if ln["usd"] and not Path(ln["usd"]).is_file():
                raise ValueError(f"{ln['usd']} not found")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import ros_run

        robot = ros_run.load_robot(a.robot_usd)
        if ros_run.slides(robot):
            raise ValueError(f"{robot.get('model')} slides over the floor on base joints: it has no wheels that could cross anything")
        if a.turn:
            a.speeds = [TURN]
        if a.reps < 1 or min(a.speeds) <= 0:
            raise ValueError("--reps and --speeds must be positive")
    except ValueError as e:
        print(f"traverse: {e}", file=sys.stderr)
        return 1

    from isaacsim import SimulationApp

    app = SimulationApp({"headless": True, "disable_viewport_updates": True})
    code = 1
    try:
        code = run(app, a, lanes, robot, ros_run)
    except Exception:
        import traceback

        traceback.print_exc()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # app.close() can hang and would hide the exit code


def run(app, a, lanes: list[dict], robot: dict, ros_run) -> int:
    import check_core
    import omni.timeline
    from pxr import Gf, PhysicsSchemaTools, Sdf, Usd, UsdGeom, UsdLux, UsdPhysics, UsdShade, UsdUtils

    async def step():
        app.update()

    stage = check_core.run_sync(check_core.open_stage(os.path.abspath(a.robot_usd), step))
    prim = stage.GetPrimAtPath(a.prim)
    if not prim:
        print(f"traverse: no prim {a.prim}", file=sys.stderr)
        return 1
    # only the robot and the physics scene stay
    for p in prim.GetParent().GetChildren():
        if p != prim and not any(q.IsA(UsdPhysics.Scene) for q in Usd.PrimRange(p)):
            p.SetActive(False)
    for path in [p.GetPath() for p in Usd.PrimRange(prim) if p.GetTypeName() in ("OmniGraph", "OmniLidar")]:
        if stage.GetPrimAtPath(path):
            stage.GetPrimAtPath(path).SetActive(False)
    root = next(p for p in Usd.PrimRange(prim) if p.HasAPI(UsdPhysics.ArticulationRootAPI))
    ros_run.tune_solver(root)

    # the robot's extent in the frame of its root
    bc = UsdGeom.BBoxCache(0, ["default", "render", "proxy", "guide"])
    inv = UsdGeom.Xformable(root).ComputeLocalToWorldTransform(0).GetInverse()
    box = Gf.Range3d()
    for p in Usd.PrimRange(prim, Usd.TraverseInstanceProxies()):
        if p.HasAPI(UsdPhysics.CollisionAPI):
            b = bc.ComputeWorldBound(p)
            if p.IsA(UsdGeom.Gprim):  # from its size: the authored extent of Nova Carter's caster wheels is 100 m
                e = UsdGeom.Boundable.ComputeExtentFromPlugins(UsdGeom.Boundable(p), 0)
                b = Gf.BBox3d(Gf.Range3d(Gf.Vec3d(e[0]), Gf.Vec3d(e[1])),
                              UsdGeom.Xformable(p).ComputeLocalToWorldTransform(0))
            box.UnionWith(Gf.BBox3d(b.GetRange(), b.GetMatrix() * inv).ComputeAlignedRange())
            m = UsdShade.MaterialBindingAPI(p).ComputeBoundMaterial("physics")[0]
            mu = [m.GetPrim().GetAttribute(k).Get() for k in (
                "physics:staticFriction", "physics:dynamicFriction", "physxMaterial:frictionCombineMode")] if m else None
            print(f"friction of {p.GetPath().MakeRelativePath(prim.GetPath())}: {mu}", flush=True)
    front, back = box.GetMax()[0], -box.GetMin()[0]
    half_w = max(box.GetMax()[1], -box.GetMin()[1])
    length = front + back + 0.4  # of a plate: the whole robot stands on it
    print(f"robot: {front:.3f} m ahead of its root, {back:.3f} behind, {half_w:.3f} to the side", flush=True)

    UsdGeom.Scope.Define(stage, "/World/Traverse")

    def material(name: str, mu) -> UsdShade.Material:
        m = UsdShade.Material.Define(stage, f"/World/Traverse/{name}")
        api = UsdPhysics.MaterialAPI.Apply(m.GetPrim())
        api.CreateStaticFrictionAttr(mu[0])
        api.CreateDynamicFrictionAttr(mu[1])
        api.CreateRestitutionAttr(0.0)
        return m

    def solid(g, mat, color):
        UsdPhysics.CollisionAPI.Apply(g.GetPrim())
        UsdShade.MaterialBindingAPI.Apply(g.GetPrim()).Bind(mat, UsdShade.Tokens.weakerThanDescendants, "physics")
        g.CreateDisplayColorAttr([Gf.Vec3f(*color)])

    def harden(ref) -> None:
        """Make the soft bodies below `ref` rigid ones."""
        for p in [p for p in Usd.PrimRange(ref)
                  if "OmniPhysicsDeformableBodyAPI" in p.GetPrimTypeInfo().GetAppliedAPISchemas()]:
            m = UsdShade.MaterialBindingAPI(p).ComputeBoundMaterial("physics")[0].GetPrim()
            k = {n: m.GetAttribute(f"omniphysics:{n}").Get() for n in ("staticFriction", "dynamicFriction", "surfaceThickness")}
            mass, flat = p.GetAttribute("omniphysics:mass").Get(), p.IsA(UsdGeom.Mesh)
            size = UsdGeom.Boundable(p).GetExtentAttr().Get() if flat else None
            for q in Usd.PrimRange(p):  # nothing of the deformable stays
                for api in list(q.GetPrimTypeInfo().GetAppliedAPISchemas()):
                    if api.startswith(("Omni", "Physx", "PhysicsCollision")):
                        q.RemoveAppliedSchema(api)
            ref_mat = material(f"Hard{len(hard)}", (k["staticFriction"], k["dynamicFriction"]))
            hard.append(p)
            if flat:
                place = UsdGeom.Xformable(p).GetLocalTransformation()
                scaled = UsdGeom.Xformable(p).ComputeLocalToWorldTransform(0)
                body = UsdGeom.Cube.Define(stage, p.GetParent().GetPath().AppendChild(f"{p.GetName()}_hard"))
                body.CreateSizeAttr(1.0)
                lo, hi = (np.array(v, float) for v in size)
                body.AddTransformOp().Set(place)
                body.AddTranslateOp().Set(Gf.Vec3d(*((lo + hi) / 2)))
                thick = float(k["surfaceThickness"]) / scaled.TransformDir(Gf.Vec3d(0, 0, 1)).GetLength()
                body.AddScaleOp().Set(Gf.Vec3f(float(hi[0] - lo[0]), float(hi[1] - lo[1]), thick))
                solid(body, ref_mat, (0.25, 0.35, 0.55))
                p.SetActive(False)
                p = body.GetPrim()
            else:
                shell = [q for q in p.GetChildren() if q.IsA(UsdGeom.Mesh)]
                if not shell:
                    raise RuntimeError(f"{p.GetPath()}: no mesh right below it to make a hard body of")
                for q in shell:
                    UsdPhysics.CollisionAPI.Apply(q)
                    UsdPhysics.MeshCollisionAPI.Apply(q).CreateApproximationAttr("convexDecomposition")
                    UsdShade.MaterialBindingAPI.Apply(q).Bind(ref_mat, UsdShade.Tokens.strongerThanDescendants, "physics")
            UsdPhysics.RigidBodyAPI.Apply(p)
            UsdPhysics.MassAPI.Apply(p).CreateMassAttr(mass)

    hard: list = []
    if a.frames:
        a.frames.mkdir(parents=True, exist_ok=True)
        UsdLux.DomeLight.Define(stage, "/World/Traverse/Dome").CreateIntensityAttr(700.0)
        sun = UsdLux.DistantLight.Define(stage, "/World/Traverse/Sun")
        sun.CreateIntensityAttr(1500.0)
        UsdGeom.Xformable(sun).AddRotateXYZOp().Set(Gf.Vec3f(-40, 25, 0))
    floor_mat = material("FloorMat", FLOOR_MU)
    # loose things change: every run gets its own copy, but a soft one is put back (copies need too much GPU memory)
    soft = {ln["usd"]: is_soft(os.path.abspath(ln["usd"])) for ln in lanes if ln["usd"]}
    for ln in lanes:
        if ln["kind"] == "rigid" and not soft[ln["usd"]]:
            print(f"traverse: {ln['name']}: there is nothing soft in it", file=sys.stderr)
            return 1
    files = {f: single_mesh(os.path.abspath(f)) for f in soft}
    runs_of = {i: len(a.speeds) * a.reps if ln["usd"] and not (ln["kind"] == "usd" and soft[ln["usd"]]) else 1
               for i, ln in enumerate(lanes)}
    spots, y = {}, -30.0
    for i, ln in enumerate(lanes):
        mat = material(f"Mat{i}", ln["mu"])
        half = {"rug": length / 2, "plate": length / 2, "cable": ln["h"] / 2,
                "cables": (ln["h"] + PAIR_GAP) / 2}.get(ln["kind"], 0.0)
        for c in range(runs_of[i]):
            at = f"/World/Traverse/Lane{i}_{c}"
            UsdGeom.Xform.Define(stage, at)
            cx = 0.0
            f = UsdGeom.Mesh.Define(stage, f"{at}/Floor")
            f.CreatePointsAttr([Gf.Vec3f(sx * 5, y + sy * 2.8, 0) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
            f.CreateFaceVertexCountsAttr([4])
            f.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
            f.CreateDoubleSidedAttr(True)
            solid(f, floor_mat, (0.62, 0.55, 0.46))
            UsdPhysics.MeshCollisionAPI.Apply(f.GetPrim()).CreateApproximationAttr(UsdPhysics.Tokens.none)
            x_half = reach(half, half_w, ln["angle"])
            if ln["kind"] != "flat":
                o = UsdGeom.Xform.Define(stage, f"{at}/Thing")
                o.AddTranslateOp().Set(Gf.Vec3d(cx, y, 0))
                o.AddRotateZOp().Set(90.0 - ln["angle"])
            if ln["kind"] in ("rug", "plate"):
                sec, w = rug_section(length, ln["h"], ln["kind"] == "plate"), 2.0
                g = UsdGeom.Mesh.Define(stage, f"{at}/Thing/Plate")
                g.CreatePointsAttr([Gf.Vec3f(px, s * w, pz) for s in (-1, 1) for px, pz in sec])
                g.CreateFaceVertexCountsAttr([4] * 6)
                g.CreateFaceVertexIndicesAttr([0, 1, 2, 3, 7, 6, 5, 4]
                                              + [k for j in range(4) for k in (j, j + 4, (j + 1) % 4 + 4, (j + 1) % 4)])
                g.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
                solid(g, mat, (0.25, 0.35, 0.55))
                UsdPhysics.MeshCollisionAPI.Apply(g.GetPrim()).CreateApproximationAttr(UsdPhysics.Tokens.none)
            elif ln["kind"] in ("cable", "cables"):
                for k, x0 in enumerate((0.0,) if ln["kind"] == "cable" else (-PAIR_GAP / 2, PAIR_GAP / 2)):
                    g = UsdGeom.Capsule.Define(stage, f"{at}/Thing/Cable{k}")
                    g.CreateAxisAttr("Y")
                    g.CreateRadiusAttr(ln["h"] / 2)
                    g.CreateHeightAttr(4.0)
                    g.AddTranslateOp().Set(Gf.Vec3d(x0, 0, ln["h"] / 2))
                    solid(g, mat, (0.1, 0.1, 0.1))
            elif ln["usd"]:
                ref = stage.DefinePrim(f"{at}/Thing/Ref")
                ref.GetReferences().AddReference(files[ln["usd"]])
                # a cable of USDCraft (30 to 60 links of about 1 g) blows up as an articulation, even at rest and at
                # 240 Hz; with plain joints it stays where it is
                for p in Usd.PrimRange(ref):
                    if p.HasAPI(UsdPhysics.ArticulationRootAPI):
                        p.RemoveAPI(UsdPhysics.ArticulationRootAPI)
                if ln["kind"] == "rigid":
                    harden(ref)
                r = UsdGeom.BBoxCache(0, ["default", "render"]).ComputeWorldBound(ref).ComputeAlignedRange()
                mid = (r.GetMin() + r.GetMax()) / 2
                moves = any({"PhysicsRigidBodyAPI", "OmniPhysicsDeformableBodyAPI"}
                             & set(p.GetPrimTypeInfo().GetAppliedAPISchemas()) for p in Usd.PrimRange(ref))
                # what can fall starts just above the floor; cloth keeps its rest offset from it, or falls through
                rest = [p.GetAttribute("physxCollision:restOffset").Get() or 0.0 for p in Usd.PrimRange(ref)
                        if p.GetAttribute("physxCollision:restOffset")]
                up = 0.002 + max([0.0, *(v for v in rest if math.isfinite(v))]) if moves else 0.0
                o.GetOrderedXformOps()[0].Set(Gf.Vec3d(-mid[0], 2 * y - mid[1], up - r.GetMin()[2]))
                x_half = (r.GetMax()[0] - r.GetMin()[0]) / 2
                print(f"{ln['name']}: {np.round(r.GetSize(), 4)} m", flush=True)
            spots[i, c] = (y, x_half, at)
            y -= SPACING

    for f, u in files.items():
        if u != os.path.abspath(f):  # the copy of single_mesh is in memory now
            os.unlink(u)

    cloth = {at: [str(p.GetPath()) for p in Usd.PrimRange(stage.GetPrimAtPath(f"{at}/Thing"))
                  if "OmniPhysicsDeformableBodyAPI" in p.GetPrimTypeInfo().GetAppliedAPISchemas()]
             for i, ln in enumerate(lanes) if ln["usd"] for at in [spots[i, c][2] for c in range(runs_of[i])]}
    if a.cpu and any(cloth.values()):
        print("traverse: a deformable body needs PhysX on the GPU (no --cpu)", file=sys.stderr)
        return 1
    for path in {p for paths in cloth.values() for p in paths}:
        # with the default (32) the wheels press the cloth through the floor and run on the floor, not on the cloth
        stage.GetPrimAtPath(path).CreateAttribute("physxDeformableBody:solverPositionIterationCount",
                                                  Sdf.ValueTypeNames.Int).Set(SOFT_ITERATIONS)
    print(f"physics on the {'CPU' if a.cpu else 'GPU'}", flush=True)
    from isaacsim.core.simulation_manager import SimulationEvent, SimulationManager

    SimulationManager.set_device("cpu" if a.cpu else "cuda:0")
    bodies = [p for p in Usd.PrimRange(prim) if p.HasAPI(UsdPhysics.RigidBodyAPI)]
    omni.timeline.get_timeline_interface().play()
    app.update()
    from isaacsim.core.experimental.prims import Articulation, RigidPrim
    from omni.physx import get_physx_simulation_interface

    art, d = Articulation(str(root.GetPath())), robot["drive"]
    radius, sep = float(d["wheel_radius"]), float(d["wheel_separation"])
    dof = list(art.dof_names)
    left, right = dof.index(d["left_joint"]), dof.index(d["right_joint"])
    sid = UsdUtils.StageCache.Get().GetId(stage).ToLongInt()
    ids = [PhysicsSchemaTools.sdfPathToInt(p.GetPath()) for p in bodies]
    now = {"t": 0.0, "v": 0.0, "goal": 0.0, "turn": 0.0, "targets": None, "wheel": 0.0}
    log: list[tuple] = []

    def wake():
        for b in ids:
            get_physx_simulation_interface().wake_up(sid, b)

    def pre(dt, _ctx):
        now["v"] += max(-ACC * dt, min(ACC * dt, now["goal"] - now["v"]))
        tg = [0.0] * len(dof)
        tg[left], tg[right] = ros_run.wheel_targets(now["v"], now["turn"], radius, sep)
        now["targets"] = ros_run.write_targets(art, tg, now["targets"], wake)

    def post(dt, _ctx):
        now["t"] += dt
        p, q = (v.numpy()[0].astype(float) for v in art.get_world_poses())
        dv = art.get_dof_velocities().numpy()[0]
        now["wheel"] += float(dv[left] + dv[right]) / 2 * radius * dt
        yaw = math.degrees(math.atan2(2 * (q[0] * q[3] + q[1] * q[2]), 1 - 2 * (q[2] ** 2 + q[3] ** 2)))
        log.append((now["t"], p[0], ros_run.tilt_deg(q), yaw, now["wheel"], p[1], p[2]))

    idle = {"t": -1.0, "n": 0}

    def step_app():
        app.update()
        idle["n"] = idle["n"] + 1 if now["t"] == idle["t"] else 0
        idle["t"] = now["t"]
        if idle["n"] > 300:  # PhysX stops the simulation after an error on the GPU
            raise RuntimeError("the physics stopped; see the log for a PhysX error")

    keep = [SimulationManager.register_callback(pre, SimulationEvent.PHYSICS_PRE_STEP),
            SimulationManager.register_callback(post, SimulationEvent.PHYSICS_POST_STEP)]
    shot = camera(app, stage, a.frames) if a.frames else None

    rigid = {at: [str(p.GetPath()) for p in Usd.PrimRange(stage.GetPrimAtPath(f"{at}/Thing"))
                  if p.HasAPI(UsdPhysics.RigidBodyAPI)] for at in cloth}
    rigid = {at: RigidPrim(paths) for at, paths in rigid.items() if paths}
    sheets = {}
    if any(cloth.values()):
        from isaacsim.core.experimental.prims import DeformablePrim

        def kind(path: str) -> str:
            return "volume" if any(q.IsA(UsdGeom.TetMesh) for q in Usd.PrimRange(stage.GetPrimAtPath(path))) else "surface"

        sheets = {at: [DeformablePrim(p, deformable_type=kind(p)) for p in paths] for at, paths in cloth.items() if paths}
        app.update()

    def nodes(at: str) -> list[np.ndarray]:
        return [s.get_nodal_positions()[0].numpy()[0].astype(float) for s in sheets.get(at, [])]

    def top(at: str) -> float:
        """Height of the thing of a lane as it was built."""
        return UsdGeom.BBoxCache(0, ["default", "render"]).ComputeWorldBound(
            stage.GetPrimAtPath(f"{at}/Thing")).ComputeAlignedRange().GetMax()[2]

    def loose(at: str) -> np.ndarray:
        out = [list(n.mean(axis=0)) for n in nodes(at)]
        if at in rigid:  # not through get_physx_interface(): it returns the old poses when PhysX runs on the GPU
            out += rigid[at].get_world_poses()[0].numpy().astype(float).tolist()
        out = np.array(out)
        if len(out) and not np.abs(out[:, :2] - (0.0, y)).max() < SPACING:  # also when it is NaN
            raise RuntimeError(f"{at}: the loose thing blew up in the physics; its result would mean nothing")
        return out

    z0 = float(art.get_world_poses()[0].numpy()[0][2])
    z0 += -box.GetMin()[2] - z0 + 0.002  # the lowest collider 2 mm above the lane's floor
    if any(ln["usd"] for ln in lanes):  # let loose things fall and settle first
        while now["t"] < SETTLE:
            step_app()
    settled = {at: [s.get_nodal_positions()[0].numpy() for s in ss] for at, ss in sheets.items()}
    result, began = [], time.time()
    for i, ln in enumerate(lanes):
        c = 0
        for v in a.speeds:
            runs, rng = [], np.random.default_rng(a.seed)
            for k in range(a.reps):
                y, x_half, at = spots[i, c]
                c += runs_of[i] > 1
                for sh, p0 in zip(sheets.get(at, []), settled.get(at, []), strict=True):
                    sh.set_nodal_positions(p0)
                    sh.set_nodal_velocities(np.zeros_like(p0))
                if sheets.get(at):  # where the cloth has settled, on the robot's track
                    n = np.concatenate(nodes(at))
                    track = np.abs(n[:, 1] - y) < half_w + 0.02
                    x_half, n_top = max([0.0, *np.abs(n[track, 0])]), max([0.0, *n[track, 2]])
                    if k == 0:
                        print(f"cloth: {x_half * 2:.3f} m on the track, highest point {n[:, 2].max() * 1000:.0f} mm",
                              flush=True)
                x0, goal = -(x_half + front + 0.3 + v * v / (2 * ACC)) - START_SPREAD * rng.random(), x_half + back + 0.05
                now["goal"] = now["v"] = now["turn"] = 0.0
                z = z0
                if a.turn:
                    x0 = 0.0
                    if ln["kind"] != "flat":
                        z += 0.005 + (float(n[np.hypot(n[:, 0], n[:, 1] - y) < length / 2, 2].max()) if sheets.get(at) else top(at))
                art.set_world_poses(positions=[[x0, y, z]], orientations=[[1.0, 0.0, 0.0, 0.0]])
                art.set_velocities(linear_velocities=[[0.0] * 3], angular_velocities=[[0.0] * 3])
                turned = art.get_dof_positions().numpy()  # of the drive wheels: else a run depends on the one before
                turned[0, [left, right]] = phase = rng.uniform(-math.pi, math.pi, 2)
                art.set_dof_positions(turned)
                art.set_dof_velocities([[0.0] * len(dof)])
                t = now["t"]
                while now["t"] - t < 0.8:
                    step_app()
                before = loose(at) if ln["usd"] else None
                shape, warped = nodes(at), 0.0
                n, t = len(log), now["t"]
                if a.turn:
                    now["turn"] = v
                    while now["t"] - t < 2 * math.pi / v and log[-1][2] < FELL:
                        step_app()
                        if len(log) % 5 < 2:
                            warped = max([warped, *(bent(p, q) for p, q in zip(shape, nodes(at), strict=True))])
                        if shot and k == 0:
                            shot(now["t"], log[-1][1], y, f"{i}_turn")
                    now["turn"] = 0.0
                else:
                    now["goal"] = v
                best, since = x0, t  # the farthest it got, and when
                while not a.turn and log[-1][2] < FELL and now["t"] - t < 2 * (goal - x0) / v and log[-1][1] < goal and now["t"] - since < STUCK:
                    step_app()
                    if log[-1][1] > best + 0.002:
                        best, since = log[-1][1], now["t"]
                    if len(log) % 5 < 2:
                        warped = max([warped, *(bent(p, q) for p, q in zip(shape, nodes(at), strict=True))])
                    if shot and k == 0:
                        shot(now["t"], log[-1][1], y, f"{i}_{v:g}")
                warped = max([warped, *(bent(p, q) for p, q in zip(shape, nodes(at), strict=True))])
                s = log[n:] if len(log) > n + 1 else log[-2:]  # it fell before it was told to drive
                r = summarize(*zip(*[q[:5] for q in s], strict=True), v, goal)
                if a.turn:
                    w = np.degrees(np.unwrap(np.radians([q[3] for q in s])))
                    r["turned"] = round(float(w[-1] - w[0]), 1)
                    r["over"], r["slowest"] = r["turned"] >= 0.9 * 360, None
                r["over"] = r["over"] and log[-1][2] < FELL
                if ln["usd"]:
                    r["rose_mm"] = round((max(q[6] for q in s) - s[0][6]) * 1000, 1)
                if shape:
                    r["bent_mm"] = round(warped * 1000, 1)
                if before is not None and len(before):
                    after = loose(at)
                    r["dragged_mm"] = round(float(np.linalg.norm((after - before)[:, :2], axis=1).max()) * 1000, 1)
                    # its middle is not behind the robot: pushed or carried along, not crossed
                    r["pushed"] = bool(not a.turn and r["over"] and after[:, 0].mean() > log[-1][1] - back)
                    r["over"] = r["over"] and not r["pushed"]
                if shape and not a.turn:
                    lift = ride([q[1] for q in s], [q[6] for q in s], x_half)
                    r["ride_mm"] = None if lift is None else round(lift * 1000, 1)
                    r["through"] = r["over"] and sank(lift, n_top)
                    r["over"] = r["over"] and not r["through"]
                r["start"] = [round(float(q), 4) for q in (x0, *phase)]
                runs.append(r)
            print(line(ln["name"] if len(ln["name"]) <= 70 else ln["kind"] + ":..." + ln["name"][-60:], v, runs,
                       "rad/s" if a.turn else "m/s"), flush=True)
            result.append({"lane": ln["name"], "speed": v, "runs": runs})
    print(f"{time.time() - began:.0f} s for {now['t']:.0f} s of sim time", flush=True)
    del keep
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps({"model": robot.get("model"), "lanes": result}, indent=1) + "\n")
    return 0


def camera(app, stage, folder: Path):
    """shot(t, x, y, tag): follow the robot from the side and write a frame every 1/15 s of sim time."""
    import omni.replicator.core as rep
    from PIL import Image
    from pxr import Gf, UsdGeom

    cam = UsdGeom.Camera.Define(stage, "/World/Traverse/Camera")
    cam.CreateFocalLengthAttr(24.0)
    cam.CreateClippingRangeAttr(Gf.Vec2f(0.01, 100))
    op = cam.AddTransformOp()
    rgb = rep.AnnotatorRegistry.get_annotator("rgb")
    rgb.attach(rep.create.render_product(str(cam.GetPath()), (960, 540)))
    state = {"next": 0.0, "n": {}}

    def shot(t: float, x: float, y: float, tag: str) -> None:
        eye = Gf.Vec3d(0.15, y - 0.9, 0.35)
        op.Set(Gf.Matrix4d().SetLookAt(eye, Gf.Vec3d(0.0, y, 0.05), Gf.Vec3d(0, 0, 1)).GetInverse())
        if t < state["next"]:
            return
        state["next"] = t + 1 / 15
        img = rgb.get_data()
        if img is not None and img.size:
            n = state["n"][tag] = state["n"].get(tag, -1) + 1
            Image.fromarray(img[:, :, :3]).save(folder / f"{tag}_{n:04d}.png")

    return shot


if __name__ == "__main__":
    raise SystemExit(main())
