"""People check: walk a person to each seat of a scene (spec `seat`, needs `actors`), sit, and count what is wrong.
Run with Isaac Sim's Python (NOT the project venv), like check_scene.py:
    ~/isaacsim/python.sh scripts/isaac/check_people.py out/study/scene.usda \
        [--seat chair1 ...] [--spawn X,Y] [--seconds 40] [--together] --report out/study/people.json
Per seat: the person is created at --spawn (default: the navmesh point nearest the middle of the objects that is 0.6 m or more from every object's footprint), move_to the point
--front-dist (default 0.6) m in front of the seat, then sit. Every frame the person's position and every rigid body's position are recorded; the
counting is agentic_sim_world_gen.people_check (sideslip > 0.25 m/s across the body's facing direction, also while turning (feet slip then too), a lateral step > 0.15 m in one frame between sit and seated (the walk's largest step is walk_max_lateral_step, reference only),
rigid furniture that moved > 0.1 mm per frame and its final offset; objects without a rigid body = `fixed` are left out).
One seat at a time by default, each in its own child process (--one-seat is the internal flag; behavior core aborts on a
second seat in one process); --together sends everybody at once in one process. Seated = within --sit-radius of Sit_0_Hips and still 0.5 s.
Prints a short table and writes the JSON (--report). Exit code 1 only when an error is reported (a failed child, a missing report, an error row, a --viz file that could not be made); seats with status move FAILED / sit timeout / move timeout still exit 0 by design, so judge whether they sat from the table. The parent starts no Isaac Sim itself.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from agentic_sim_world_gen.people_viz import MODES

ap = argparse.ArgumentParser()
ap.add_argument("usd", nargs="?", help="the scene (not needed with --from-report)")
ap.add_argument("--seat", action="append", help="object id of a seat (repeatable); default: every seat in the scene")
ap.add_argument("--spawn", help="X,Y where the person starts (default: navmesh point nearest the middle of the objects)")
ap.add_argument("--seconds", type=float, default=40.0, help="time limit per run (walk + sit)")
ap.add_argument("--after-sit", type=float, default=3.0, help="seconds to keep recording after sit succeeds")
ap.add_argument("--one-seat", help="internal: run this one seat in this process (the parent starts one child per seat)")
ap.add_argument("--front-dist", type=float, default=0.6,
                help="[m] the point in front of the seat (along its facing) the person walks to before sitting")
ap.add_argument("--full-track", action="store_true",
                help="also write every frame of the track and the body yaw per seat, plus the hips and front points")
ap.add_argument("--settle", type=float, default=2.0, help="seconds of physics before the person is created, so loose "
                "furniture settles first (the baseline poses are taken after it)")
ap.add_argument("--sit-radius", type=float, default=0.10, help="[m] person within this of the seat's Sit_0_Hips = at the seat")
ap.add_argument("--slide-window", type=float, help="[s] window of the moving average for sideslip (default 0.2)")
ap.add_argument("--together", action="store_true", help="all seats in one run instead of one seat at a time")
ap.add_argument("--list-seats", action="store_true", help="internal: write the seat ids to the report and exit")
ap.add_argument("--report")
ap.add_argument("--viz", choices=MODES, default="none", help="what to make besides the numbers: plot = top view "
                "of the routes, shot / video = stills / clips of the seats, auto = what the numbers call for (default: none)")
ap.add_argument("--viz-dir", help="where the --viz files go (default: people_viz/ next to --report)")
ap.add_argument("--from-report", help="draw --viz plot from this saved report and exit (no Isaac Sim, no children; "
                "run it with the project venv: uv run --extra viz python scripts/isaac/check_people.py ...)")
ap.add_argument("--scene", action="store_true", help="internal: with --list-seats, also report the floor, navmesh grid, "
                "object boxes and seat poses (what the plot draws)")
ap.add_argument("--shot", help="internal: at the end of the run take a still of each seat of this process to this png "
                "({seat} in it is replaced by the seat id); the process then renders at 1280x720")
ap.add_argument("--record", help="internal: A:B, with --one-seat and --record-dir: save the viewport of frames A..B "
                "(indices into the seat's track) as png files")
ap.add_argument("--record-dir", help="internal: where --record writes 00000.png ...")
ap.add_argument("--child-timeout", type=float, default=900.0, help="[s] a child process (one seat, or the seat listing) "
                "running longer than this is stopped and reported as an error; the next seat goes on. The child that lists the seats "
                "has the same limit, so a very small value can cut the listing off before any seat starts")
ap.add_argument("--slide-speed", type=float)
ap.add_argument("--jump-lateral", type=float)
ap.add_argument("--furniture-move", type=float)
args = ap.parse_args()
from agentic_sim_world_gen import people_check as pc
from agentic_sim_world_gen import people_viz as pv

if args.from_report:
    if args.viz not in ("plot", "auto"):
        ap.error("--from-report only draws the plot: use --viz plot")
elif not args.usd:
    ap.error("the scene (usd) is required unless --from-report is given")
rec = None
if args.record:
    if not (args.one_seat and args.record_dir):
        ap.error("--record needs --one-seat and --record-dir")
    try:
        rec = pv.parse_record(args.record)
    except ValueError as e:
        ap.error(str(e))
viz_dir = args.viz_dir or (str(Path(args.report).parent / "people_viz") if args.report else
                           str(Path(args.from_report).parent / "people_viz") if args.from_report else None)
if args.viz != "none" and (args.together or args.one_seat):
    ap.error("--together does not support --viz" if args.together else "--one-seat does not support --viz "
             "(the parent takes the shots and clips: run without --one-seat)")
if args.viz != "none" and not viz_dir:
    ap.error("--viz needs --report or --viz-dir (where the files go)")

kw = {}
if args.slide_window is not None:
    kw["slide_window"] = args.slide_window
if args.slide_speed is not None:
    kw["slide_speed"] = args.slide_speed
if args.jump_lateral is not None:
    kw["jump_lateral"] = args.jump_lateral
move_tol = args.furniture_move if args.furniture_move is not None else pc.FURNITURE_MOVE

def write_report(rep: dict) -> None:
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(rep, ensure_ascii=False, indent=2, allow_nan=False))


def make_viz(report: dict, shots: bool = False, record=None) -> None:
    """Make what pv.choose picks for args.viz into viz_dir, and list it in report["viz"] (a file that could not be made
    gets an "error"). The plot is drawn here (matplotlib may be missing in Isaac Sim's Python: then the error says how
    to draw it from the saved report with the project venv); a shot is the file the children already took (`shots`); a video is
    made by `record(item)` (None: videos are skipped; `shots` False: shots too, as with --from-report). The kinds
    skipped that way go to report["viz_skipped"]."""
    report["viz"] = []
    skipped: list[str] = []
    for item in pv.choose(report, args.viz):
        if (item["kind"] == "shot" and not shots) or (item["kind"] == "video" and record is None):
            if item["kind"] not in skipped:
                skipped.append(item["kind"])
            continue  # no Isaac Sim children (--from-report)
        item["file"] = str(Path(viz_dir) / item["file"])
        if item["kind"] == "shot":
            if not Path(item["file"]).exists():
                item["error"] = "the shot was not taken (see the child's output)"
        elif item["kind"] == "video":
            record(item)
        else:
            try:
                pv.plot(report, item["file"])
            except Exception as e:
                item["error"] = f"{type(e).__name__}: {e}"
                if args.report:
                    item["error"] += f" (draw it with: {pv.plot_command(args.report, viz_dir)})"
        report["viz"].append(item)
    if skipped:
        report["viz_skipped"] = skipped
def viz_failed(report: dict) -> bool:
    """Whether a file asked for with --viz could not be made (an `error` on a viz item)."""
    return any("error" in v for v in report.get("viz") or [])
def viz_output(report: dict) -> str:
    """The lines printed under the table: the viz files, or the one line saying nothing was made."""
    if report.get("viz"):
        return "\n".join(pv.viz_lines(report["viz"]))
    return pv.nothing_made_line(report.get("viz_skipped") or [])
def run_child(*extra: str) -> tuple[int, dict | None]:
    """Run this script as a child process (own Isaac Sim) and return (exit code, its JSON report or None)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "r.json"
        try:
            rc = subprocess.run([sys.executable, str(Path(__file__).resolve()), args.usd, "--report", str(out), *extra],
                                timeout=args.child_timeout).returncode
        except subprocess.TimeoutExpired:  # run() has killed the child; an error report takes the usual error path
            return 124, {"error": f"timed out after {args.child_timeout:g} s", "seats": []}
        return rc, (json.loads(out.read_text()) if out.exists() else None)


if args.from_report:
    report = json.loads(Path(args.from_report).read_text())
    make_viz(report)
    write_report(report)
    print(viz_output(report))
    sys.exit(1 if viz_failed(report) else 0)

if not args.together and not args.one_seat and not args.list_seats:
    # Parent: no SimulationApp here (pip Isaac Sim's app.close() ends the process with os._exit, so a parent that
    # started one never reaches its children). One process per seat: stopping the timeline and removing an agent
    # makes omni.anim.behavior.core abort on the next seat (UsdExpiredPrimAccessError). This one only collects.
    import subprocess
    import tempfile
    report = {"usd": args.usd, "seats": []}
    # always ask the listing child (also with --seat): the names given are checked against what the scene has, and
    # the plot wants the scene too
    rc, lst = run_child("--list-seats", *(["--scene"] if args.viz in ("auto", "plot") else []))
    ids = []
    if lst is None:
        report["errors"] = [f"seat listing failed (exit {rc}): no report"]
    elif "seat_ids" not in lst:
        report["errors"] = [f"seat listing failed (exit {rc}): {lst.get('error', 'no seat_ids in the report')}"]
    elif not lst["seat_ids"]:
        report["errors"] = [lst.get("error", "no seats found")]
        report["errors"] += [f"unknown seat id {x!r} (the scene has no seats)" for x in dict.fromkeys(args.seat or [])]
    else:
        ids = lst["seat_ids"]
        if args.seat:
            unknown = [x for x in dict.fromkeys(args.seat) if x not in ids]
            if unknown:
                report["errors"] = [f"unknown seat id {x!r} (the scene has: {', '.join(ids)})" for x in unknown]
            ids = [x for x in dict.fromkeys(args.seat) if x in ids]
    for k in ("scene", "scene_error"):
        if k in (lst or {}):
            report[k] = lst[k]
    opts = ["--seconds", str(args.seconds), "--after-sit", str(args.after_sit), "--settle", str(args.settle),
            "--sit-radius", str(args.sit_radius), "--front-dist", str(args.front_dist)]
    if args.full_track:
        opts.append("--full-track")
    for flag, val in (("--spawn", args.spawn), ("--slide-speed", args.slide_speed),
                      ("--jump-lateral", args.jump_lateral), ("--furniture-move", args.furniture_move),
                      ("--slide-window", args.slide_window)):
        if val is not None:
            opts += [flag, str(val)]
    written = []  # the shot files the children took
    for sid in ids:
        shot = Path(viz_dir) / f"shot_{sid}.png" if args.viz in ("auto", "shot") else None
        if shot:
            shot.unlink(missing_ok=True)
        rc, child = run_child(*pv.child_args(sid, opts, shot=str(shot) if shot else None))
        if shot and shot.exists():
            written.append(str(shot))
        if child is None:
            report["seats"].append({"seat": sid, "status": f"error: child failed (exit {rc})"})
            report.setdefault("errors", []).append(f"{sid}: child exited {rc} without a report")
            continue
        for k in ("bake_ok", "spawn", "fps"):
            if k in child:
                report.setdefault(k, child[k])
        report["seats"].extend(child["seats"])
        if "error" in child:
            report["seats"].append({"seat": sid, "status": f"error: {child['error']}"})
            report.setdefault("errors", []).append(f"{sid}: {child['error']}")
        elif rc:
            report.setdefault("errors", []).append(f"{sid}: child exited {rc}")
    if args.viz != "none":
        if written:  # auto shoots every seat; only the ones choose() asks for stay
            _, drop = pv.keep_files(pv.choose(report, args.viz), written)
            for f in drop:
                Path(f).unlink(missing_ok=True)

        def record_clip(item: dict) -> None:
            """Run the seat's child again recording item["frames"], turn the frames into the mp4 item["file"]; set
            item["reproduced"] when the clip was made for a counted problem (the second run counts it again)."""
            a, b = item["frames"]
            fps = float(report.get("fps") or 60.0)
            with tempfile.TemporaryDirectory() as tmp:
                frames = Path(tmp) / "frames"
                rc, child = run_child(*pv.child_args(item["seat"], opts, record=(a, b), record_dir=str(frames)))
                if not frames.is_dir() or not any(frames.glob("*.png")):
                    item["error"] = f"no frames were recorded (child exit {rc})"
                    return
                Path(item["file"]).parent.mkdir(parents=True, exist_ok=True)
                try:
                    r = subprocess.run(pv.ffmpeg_cmd(frames, fps, item["file"]), capture_output=True, text=True)
                except OSError as e:  # FileNotFoundError: no ffmpeg on PATH; keep the report
                    item["error"] = f"ffmpeg could not run: {type(e).__name__}: {e}"
                    return
                if r.returncode:
                    item["error"] = f"ffmpeg failed (exit {r.returncode}): {r.stderr.strip()[-200:]}"
                    return
            first = next((x for x in report["seats"] if x["seat"] == item["seat"]), {})
            if pv.reproduced(first, a, b):  # the first run counted a problem here: did the second?
                again = next((x for x in (child or {}).get("seats", []) if x["seat"] == item["seat"]), None)
                item["reproduced"] = bool(again and pv.reproduced(again, a, b))
        make_viz(report, shots=True, record=record_clip)
    write_report(report)
    print(json.dumps({k: v for k, v in report.items() if k != "seats"}, ensure_ascii=False))
    print(pc.table(report["seats"]))
    if args.viz != "none":
        print(viz_output(report))
    sys.exit(1 if report.get("errors") or viz_failed(report) else 0)

from isaacsim import SimulationApp

app = SimulationApp({"headless": True, **({"width": 1280, "height": 720} if args.shot or rec else {})})
import carb
import omni.kit.app
import omni.kit.commands
import omni.timeline
import omni.usd

em = omni.kit.app.get_app().get_extension_manager()
for e in ("omni.usd.metrics.assembler", "omni.usd.metrics.assembler.physics", "omni.anim.navigation.core",
          "omni.anim.graph.core", "omni.anim.behavior.core"):
    em.set_extension_enabled_immediate(e, True)
app.update()
import omni.anim.behavior.core as bh
import omni.anim.navigation.core as nav
from omni.physx import get_physx_interface
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

if args.shot or rec:
    from view import capture, capture_settled, dollhouse_camera, hide_guides, wait_frames
ASSETS = "https://omniverse-content-staging.s3.us-west-2.amazonaws.com/Assets/Behavior/110.0/Samples/Assets"
TERM = ("SUCCEEDED", "FAILED", "INVALID", "CANCELED", "CANCELLED", "ABORTED")
report: dict = {"usd": args.usd, "seats": []}


def finish(code: int = 0) -> None:
    write_report(report)
    print(json.dumps({k: v for k, v in report.items() if k != "seats"}, ensure_ascii=False))
    print(pc.table(report["seats"]))
    sys.stdout.flush()
    app.close(skip_cleanup=True, exit_code=code)  # close() ends the process (os._exit); the code must be passed


def wait_loading() -> None:
    while ctx.get_stage_loading_status()[2] > 0:
        app.update()


ctx = omni.usd.get_context()
ctx.open_stage(args.usd)
for _ in range(50):
    app.update()
wait_loading()
stage = ctx.get_stage()
inav = nav.acquire_interface()
report["bake_ok"] = bool(inav.start_navmesh_baking_and_wait())
if not report["bake_ok"]:
    report["error"] = "navmesh bake failed"
    finish(1)
navmesh = inav.get_navmesh()


def closest(p):
    q = navmesh.query_closest_point(p)
    return q[0] if isinstance(q, tuple) and len(q) == 2 and not isinstance(q[0], float) else q


def scene_of(seats) -> dict:
    """What the plot needs of the room (see agentic_sim_world_gen.people_viz): floor box, navmesh grid, object boxes, seat poses."""
    res = 0.05
    bc = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default", "render"])
    fr = bc.ComputeWorldBound(stage.GetPrimAtPath("/World/Room/Floor")).ComputeAlignedRange()
    if fr.IsEmpty():
        raise RuntimeError("no /World/Room/Floor")
    floor = [round(float(v), 4) for v in (fr.GetMin()[0], fr.GetMin()[1], fr.GetMax()[0], fr.GetMax()[1])]
    objects = {}
    for o in stage.GetPrimAtPath("/World/Objects").GetChildren():
        r = bc.ComputeWorldBound(o).ComputeAlignedRange()
        if not r.IsEmpty():
            objects[o.GetName()] = [round(float(v), 4) for v in (r.GetMin()[0], r.GetMin()[1], r.GetMax()[0], r.GetMax()[1])]
    return {"res": res, "origin": [round(v, 4) for v in pv.grid_origin(floor, res)], "floor": floor, "objects": objects,
            "grid": pv.grid_rows(lambda x, y: closest((x, y, 0.0)), floor, res),
            "seats": [{"seat": x[0], "hips": [round(x[3][0], 4), round(x[3][1], 4)],
                       "front": [round(x[2][0], 4), round(x[2][1], 4)], "yaw": round(x[4], 4)} for x in seats]}




# seats: (object id, object prim path (what sit() takes), front point --front-dist ahead of the hips)
seats = []
for pr in stage.GetPrimAtPath("/World/Objects").GetChildren():
    b = pr.GetChild("Behavior")
    if not b or (args.seat and pr.GetName() not in args.seat) or (args.one_seat and pr.GetName() != args.one_seat):
        continue
    for h in b.GetChildren():
        if h.GetName().endswith("_Hips"):
            ops = {o.GetOpName(): o.Get() for o in UsdGeom.Xformable(h).GetOrderedXformOps()}
            t, fac = ops["xformOp:translate"], math.radians(ops["xformOp:rotateXYZ"][2] - 90.0)
            hw = UsdGeom.XformCache().GetLocalToWorldTransform(h).ExtractTranslation()
            seats.append((pr.GetName(), str(pr.GetPath()), (t[0] + args.front_dist * math.cos(fac),
                                                        t[1] + args.front_dist * math.sin(fac)),
                          (float(hw[0]), float(hw[1])), fac))  # [3] Sit_0_Hips in world xy, [4] seat_yaw
            break  # Sit_0 only: one seat per object
if args.list_seats:
    report["seat_ids"] = [x[0] for x in seats]
    if args.scene:
        try:
            report["scene"] = scene_of(seats)
        except Exception as e:
            report["scene_error"] = f"{type(e).__name__}: {e}"
    if not seats:
        report["error"] = "no seats found (spec needs `actors` and objects with `seat`)"
    finish(0 if seats else 1)
if not seats:
    report["error"] = "no seats found (spec needs `actors` and objects with `seat`)"
    finish(1)
# rigid bodies (furniture); those without RigidBodyAPI are fixed and not recorded
bodies = [p for p in Usd.PrimRange(stage.GetPrimAtPath("/World/Objects"), Usd.TraverseInstanceProxies()) if p.HasAPI(UsdPhysics.RigidBodyAPI)]
body_paths = [str(p.GetPath()) for p in bodies]


px = get_physx_interface()


def body_xy(path):
    """Rigid body position from PhysX (as check_core.body_positions; USD xforms are not what the solver has)."""
    t = px.get_rigidbody_transformation(path)
    return tuple(float(v) for v in t["position"]) if t.get("ret_val") else None


def agent_yaw(agent):
    """Body heading [rad]: the agent's local +Z (behavior core moves the person in Fabric, not the USD xform)."""
    x, y, z, w = (float(c) for c in agent.get_world_rotation())
    return math.atan2(2 * (y * z - w * x), 2 * (x * z + w * y))


if args.spawn:
    sx, sy = (float(v) for v in args.spawn.split(","))
else:
    rng = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default", "render"]).ComputeWorldBound(
        stage.GetPrimAtPath("/World/Objects")).ComputeAlignedRange()
    c = (rng.GetMin() + rng.GetMax()) / 2
    bc = UsdGeom.BBoxCache(Usd.TimeCode.Default(), ["default", "render"])
    boxes = []
    for o in stage.GetPrimAtPath("/World/Objects").GetChildren():
        r = bc.ComputeWorldBound(o).ComputeAlignedRange()
        if not r.IsEmpty():
            boxes.append((r.GetMin()[0], r.GetMin()[1], r.GetMax()[0], r.GetMax()[1]))

    def snap(x, y):
        q = closest((x, y, 0.0))
        return (q[0], q[1]) if q is not None else None
    sp = pc.pick_spawn((c[0], c[1]), snap, boxes)
    if sp is None:
        report["error"] = "no navmesh point 0.6 m or more from every object (pass --spawn)"
        finish(1)
    sx, sy = sp
report["spawn"] = [round(sx, 3), round(sy, 3)]

carb.settings.get_settings().set("/app/player/useFixedTimeStepping", True)
tl = omni.timeline.get_timeline_interface()
tl.set_play_every_frame(True)
fps = tl.get_time_codes_per_second()
tl.set_end_time(100000)
report["fps"] = fps
UsdGeom.Xform.Define(stage, "/World/Agents")
# app.update() calls between the agents being found and move_to; identical with and without --record (it must be
# enough for the recording warm-up), otherwise the gait phase differs between the recorded and the plain run
PRE_MOVE_UPDATES = 60
runs = [seats]  # --together, --one-seat, or a single seat: one group, one process
n_agent = 0
for group in runs:
    tl.play()  # settle first: loose furniture (napkins ...) moves by itself at the start; baselines come after
    for _ in range(int(fps * args.settle)):
        app.update()
    paths = []
    for _ in group:
        path = f"/World/Agents/A{n_agent}"
        n_agent += 1
        omni.kit.commands.execute(
            "CreateBehaviorAgentCommand", character_prim_path=Sdf.Path(path),
            character_asset_url=f"{ASSETS}/Characters/Human/Default.usd",
            motion_library_prim_path=Sdf.Path("/World/Agents/HumanMotionLibrary"),
            motion_library_asset_url=f"{ASSETS}/MotionLibrary/Human/HumanMotionLibrary.usd",
            position=Gf.Vec3d(sx, sy, 0.0), motion_library_skeleton_rig="Human")
        paths.append(path)
    for _ in range(60):
        app.update()
    wait_loading()
    app.update()
    app.update()
    bs = bh.acquire_interface()
    agents = []
    srs = []
    for path in paths:
        sr = next((q for q in Usd.PrimRange(stage.GetPrimAtPath(path)) if q.GetTypeName() == "SkelRoot"), None)
        a = None
        for _ in range(600):
            a = bs.get_agent(str(sr.GetPath())) if sr else None
            if a:
                break
            app.update()
        agents.append(a)
        srs.append(sr)
    if not all(agents):
        report["error"] = "agent not found"
        finish(1)
    if rec:  # camera, guides and selection are set first; the shader warm-up is part of the common wait below
        ctx.get_selection().clear_selected_prim_paths()
        hide_guides()
        dollhouse_camera(stage, azimuth_deg=pv.camera_azimuth(group[0][4]))
        Path(args.record_dir).mkdir(parents=True, exist_ok=True)
        rec_log = open(Path(args.record_dir) / "captures.log", "w")
    for _ in range(PRE_MOVE_UPDATES):  # same count recorded or not, so the walk phase does not depend on recording
        app.update()
    tasks = [a.move_to(Gf.Vec3d(s[2][0], s[2][1], 0.0)) for a, s in zip(agents, group)]
    phase = ["move"] * len(group)
    status = [""] * len(group)
    ran = [False] * len(group)
    track = [[] for _ in group]
    yaws = [[] for _ in group]
    sat_at = [None] * len(group)
    sit0 = [None] * len(group)  # frame index where sit was issued
    still_since = [None] * len(group)
    furn = {b: [] for b in body_paths}
    for f in range(int(fps * args.seconds)):
        app.update()
        for b in body_paths:
            xyz = body_xy(b)
            if xyz is not None:
                furn[b].append(xyz)
        for i, (a, s) in enumerate(zip(agents, group)):
            st = str(a.get_task_status(tasks[i])).split(".")[-1]
            ran[i] = ran[i] or st == "RUNNING"
            if phase[i] == "move" and st in TERM and (ran[i] or st != "SUCCEEDED" or f > 30):
                status[i] = "move " + st
                if st == "SUCCEEDED":
                    tasks[i] = a.sit(s[1])
                    sit0[i] = len(track[i])
                    phase[i] = "sit"
                else:
                    phase[i] = "done"
            elif phase[i] == "sit" and st in TERM and st != "SUCCEEDED":
                phase[i] = "done"
                status[i] = "sit " + st
            elif phase[i] == "sit":
                # the sit task stays RUNNING while seated, so judge by position: the person (root) within
                # --sit-radius of Sit_0_Hips and not moving for 0.5 s
                q = a.get_world_translation()
                if math.hypot(q[0] - s[3][0], q[1] - s[3][1]) <= args.sit_radius and len(track[i]) >= 1:
                    prev = track[i][-1]
                    if math.dist(prev, (float(q[0]), float(q[1]))) > 0.002:
                        still_since[i] = None
                    elif still_since[i] is None:
                        still_since[i] = f
                    elif f - still_since[i] >= int(fps * 0.5):
                        phase[i] = "after"
                        sat_at[i] = f
                        status[i] = "sat"
                else:
                    still_since[i] = None
            elif phase[i] == "after" and f >= sat_at[i] + int(fps * args.after_sit):
                phase[i] = "done"
            p = a.get_world_translation()
            track[i].append((float(p[0]), float(p[1])))
            yaws[i].append(agent_yaw(a))
            if rec and i == 0:
                n = len(track[0]) - 1  # the frame just recorded
                if rec[0] <= n <= rec[1]:
                    capture(Path(args.record_dir) / pv.record_name(n, rec[0]))
                    rec_log.write(pv.record_log_line(n, rec[0], omni.kit.app.get_app().get_update_number()) + "\n")
        if all(ph == "done" for ph in phase):
            break
    if rec:  # the last captures arrive a frame or two later
        rec_log.close()
        last = Path(args.record_dir) / pv.record_name(min(rec[1], len(track[0]) - 1), rec[0])
        for _ in range(300):
            if last.exists():
                break
            app.update()
        app.update()
        for png in Path(args.record_dir).glob("*.png"):
            pv.normal_mode(png)
    if args.shot:  # a still of each seat as it ended, from in front and a bit to the side
        tl.pause()
        ctx.get_selection().clear_selected_prim_paths()
        wait_frames(app, 5)
        hide_guides()
        for s in group:
            shot = Path(args.shot.replace("{seat}", s[0]))
            shot.parent.mkdir(parents=True, exist_ok=True)
            dollhouse_camera(stage, azimuth_deg=pv.camera_azimuth(s[4]))
            capture_settled(app, shot, 60)
            if shot.exists():
                pv.normal_mode(shot)
    tl.stop()
    fur, scope = pc.furniture_result(furn, len(group), move_tol=move_tol)  # the group shares the furniture
    if scope == "run":
        report["furniture"] = fur
    for i, s in enumerate(group):
        if phase[i] in ("move", "sit"):
            status[i] = f"{phase[i]} timeout"
        row = {"seat": s[0], "status": status[i], "frames": len(track[i])}
        row.update(pc.count_run(track[i], fps, sit_start=sit0[i], yaw=yaws[i], seat_yaw=s[4], **kw))
        if args.full_track:
            row.update({"track": [[round(v, 4) for v in q] for q in track[i]], "yaw": [round(v, 4) for v in yaws[i]],
                        "seat_yaw": round(s[4], 4), "hips": [round(s[3][0], 4), round(s[3][1], 4)],
                        "front": [round(s[2][0], 4), round(s[2][1], 4)]})
        row.update(fur)
        row["furniture_scope"] = scope
        report["seats"].append(row)
        print("[people]", s[0], status[i], row["sideslip_frames"], row["jumps"], row["moved"], flush=True)
    for path in paths:
        stage.RemovePrim(path)
    app.update()
finish(1 if report.get("error") else 0)
