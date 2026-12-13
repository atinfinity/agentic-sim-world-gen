"""service: the photos and video part (moved from service/__init__.py). Names defined in service/__init__.py are read
through `core` at call time, so `monkeypatch.setattr(service, ...)` reaches them; names of another submodule through
that module (`_photos.<name>`: `core.<name>` is the re-exported copy, which a patch of the module does not change).
Names defined here, and what this module imports (`solve`, `check`, ...), are looked up here: patch `service.photos`
for those."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.scene.spec import Assumption, InputRef, ObjectSpec, ResolvedScene


def set_input(scene: str | Path, inp: InputRef | dict[str, Any], seen_in: list[str] | None = None) -> dict[str, Any]:
    """Add an input (photo, drawing) or replace the one with the same id, e.g. to adjust its camera.
    seen_in = the ids of the objects this photo shows: recorded on each object's seen_in (the others lose it)."""
    from agentic_sim_world_gen.inputs import resolve

    s = core.load(scene)
    inp = inp if isinstance(inp, InputRef) else InputRef.model_validate(inp)
    if seen_in is not None:
        ids = {o.id for o in s.spec.objects}
        if bad := sorted(set(seen_in) - ids):
            raise ValueError(f"no such objects: {', '.join(bad)}")
        for o in s.spec.objects:
            keep = [i for i in o.seen_in or [] if i != inp.id] + ([inp.id] if o.id in seen_in else [])
            o.seen_in = keep or None
    old = next((i for i in s.spec.inputs if i.id == inp.id), None)
    if old is not None:  # keep recorded fields the caller left out (validated again: a reference has no camera)
        inp = InputRef.model_validate({**old.model_dump(), **inp.model_dump(exclude_unset=True)})
    inp = resolve(inp, Path.cwd())
    s.spec.inputs = [i for i in s.spec.inputs if i.id != inp.id] + [inp]
    out = core._save(s, core._resolved_path(scene).parent, f"入力 {inp.id} を記録")
    if w := _camera_warnings(s, inp.id):
        out["warnings"] = out.get("warnings", []) + w
    if old is not None and old.camera is not None and inp.camera != old.camera:
        out["warnings"] = out.get("warnings", []) + [
            f"moved the camera of {inp.id}: it should stay where the photo was taken. Only change it to match the "
            "photo's view better (horizon, landmarks); to move things in the picture, move the objects. Then "
            "compare_photo again"]
    return out


def _camera_warnings(s: ResolvedScene, input_id: str | None = None) -> list[str]:
    """A photo camera inside a placed object renders that object's inside (black, or one flat face)."""
    from agentic_sim_world_gen.layout.validate import cameras_inside

    out = [f"camera of {cid} is inside {oid}: its render shows the inside of {oid} - the real room has nothing "
           f"there, so move {oid} (or check that camera's landmarks)"
           for cid, oid in cameras_inside(s) if input_id is None or cid == input_id]
    room = s.spec.room
    if room.plan is not None or room.outdoor:
        return out
    for i in s.spec.inputs:  # a fitted camera beyond a wall renders the wall's back
        if i.camera is None or (input_id is not None and i.id != input_id):
            continue
        x, y, z = i.camera.position
        if not (0 < x < room.width and 0 < y < room.depth and 0 < z < room.height):
            out.append(f"camera of {i.id} is outside the room at {[round(v, 2) for v in i.camera.position]} (room "
                       f"{room.width} x {room.depth} x {room.height} m): its render shows a wall from behind - fine "
                       "if it stood in a doorway, else check that photo's landmarks (fit_photos' `outside`)")
    return out


def _located(d: Path) -> dict[str, Any] | None:
    """photo_fit.json's located objects by id, or None without a readable fit."""
    from agentic_sim_world_gen.photo_fit import located_objects

    f = d / "photo_fit.json"
    if not f.exists():
        return None
    try:
        return located_objects(json.loads(f.read_text()).get("result", {}).get("located") or [])[0]
    except (OSError, ValueError, AttributeError):
        return None


def _photo_placement(s: ResolvedScene, d: Path) -> dict[str, Any]:
    """Furniture placed away from where the photos put it (photo_fit.json's located objects)."""
    from agentic_sim_world_gen.layout.validate import located_misses

    objects = _located(d)
    if objects is None:
        return {}
    exempt = _photo_exempt(d)
    ids = {o.id for o in s.spec.objects}
    # removed on purpose (merged into an array); kept apart so one that comes back is checked again
    gone = {k: v for k, v in _photo_exempt(d, PHOTO_GONE).items() if k not in ids}
    miss, unknown = located_misses(s, objects)
    miss = [m for m in miss if m["id"] not in exempt]
    unknown = [k for k in unknown if k not in exempt and k not in gone]
    exempt = {**exempt, **gone}
    unlocated = [o.id for o in s.spec.objects if o.id not in objects and o.id not in exempt and _floor_furniture(o)]
    one_point = [k for k, v in objects.items() if len(v["points"]) == 1 and k in ids and k not in exempt]
    if not miss and not unknown and not unlocated and not one_point:
        return {"not_in_photos": exempt} if exempt else {}
    out: dict[str, Any] = {}
    if miss:
        out["misplaced"] = miss
    if unknown:
        out["located_unknown"] = unknown
    if unlocated:
        out["unlocated"] = unlocated
    if one_point:
        out["one_point"] = one_point
    if exempt:
        out["not_in_photos"] = exempt
    if not miss and not unknown and not unlocated:
        out["hint"] = ("one_point: these rest on one located point, a foot or corner, not their middle - add 1-3 "
                       "more feet / corners (a diagonal one) in the photos, fit again and place_from_photos")
        return out
    if not miss and not unknown:
        # a work order here was read past; finish lists them in report_must_include, compose_scene says how
        out["hint"] = ("unlocated: no photo locates these floor pieces (placed by a guess): report these to the user"
                       + ("; one_point: add more feet of these" if one_point else ""))
        return out
    hint = []
    if miss:
        hint.append("the photos (fit_photos locate with object) put these elsewhere: place_from_photos moves each "
                    "to its located feet (the asset's footprint fitted to them) instead of a relation guess"
                    + ("; `there` is what now stands at that spot - move it too" if any("there" in m for m in miss)
                       else ""))
    if unknown:
        hint.append("located_unknown: no object has that id - add it, fix the locate's object, or (removed on "
                    "purpose, e.g. merged into an array) compose_scene(not_in_photos={id: why})")
    out["hint"] = ("; ".join(hint)
                   + ("; unlocated: no photo locates these - report these" if unlocated else "")
                   + ("; one_point: add more feet of these" if one_point else ""))
    return out


PHOTO_EXEMPT = "not_in_photos.json"  # {object id: why the photos cannot locate it}, kept across fits


PHOTO_GONE = "not_in_photos_removed.json"  # {located id no object has: why it was removed}


def _photo_exempt(d: Path, name: str = PHOTO_EXEMPT) -> dict[str, str]:
    try:
        j = json.loads((d / name).read_text())
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in j.items() if v} if isinstance(j, dict) else {}


def _set_photo_exempt(d: Path, given: dict[str, str], ids: set[str]) -> None:
    """Scene objects go to PHOTO_EXEMPT, located ids no object has to PHOTO_GONE; "" removes from both.
    An id that is neither is a typo: refused rather than kept for good."""
    located = _located(d) or {}
    bad = sorted(k for k, v in given.items() if v and k not in ids and k not in located)
    if bad:
        raise ValueError(f"not_in_photos: no object or located id {', '.join(bad)} - check the spelling "
                         "(status objects, photo_placement)")
    ex, gone = _photo_exempt(d), _photo_exempt(d, PHOTO_GONE)
    for k, v in given.items():
        ex.pop(k, None)
        gone.pop(k, None)
        if v:
            (ex if k in ids else gone)[k] = v
    (d / PHOTO_EXEMPT).write_text(json.dumps(ex, ensure_ascii=False, indent=1))
    if gone or (d / PHOTO_GONE).exists():
        (d / PHOTO_GONE).write_text(json.dumps(gone, ensure_ascii=False, indent=1))


def _photo_gate(s: ResolvedScene, d: Path) -> str | None:
    """Why compose_scene stops: furniture the photos (photo_fit.json) do not place yet. A run saw
    the warnings after every call and still placed by eye instead of fitting again."""
    pp = _photo_placement(s, d)
    why = [f"{k}: {', '.join(m['id'] if isinstance(m, dict) else m for m in pp[k])}"
           for k in ("misplaced", "located_unknown", "unlocated", "one_point") if pp.get(k)]
    if not why:
        return None
    return ("the photos do not place all the furniture yet (" + "; ".join(why) + "). Pick 2-4 feet / corners of "
            "each in the photos (locate with `object`, `edge` front / back), run fit_photos again with this scene folder "
            "and place_from_photos (misplaced: it moves them there). Only for one the photos do not show on the floor, "
            "compose_scene(not_in_photos={id: why}) - say so in the report")


def _floor_furniture(o: ObjectSpec) -> bool:
    """An object standing on the floor on its own: not decor, a door / window piece, on something, hung from the
    ceiling or on a wall (layout.wall_height, or z above the floor without a layout). A radiator or an air
    conditioner hung on the wall has no feet in the photos to locate."""
    if o.decor or o.opening is not None or o.covers is not None:  # a curtain / blind hangs at its window
        return False
    if o.layout is not None and (o.layout.on or o.layout.ceiling or (o.layout.wall_height or 0) > 0.05):
        return False  # on something, from the ceiling, or on a wall (a whiteboard, a picture; wall_height 0 stands)
    return not (o.layout is None and (o.z or 0) > 0.05)


def _placement_warnings(s: ResolvedScene, d: Path) -> list[str]:
    pp = _photo_placement(s, d)
    w = [f"{m['id']} is placed at {m['placed']} but the photos show it at {m['located']} ({m['off_m']} m off"
         + (f"; {', '.join(m['there'])} stands there" if m.get("there") else "") + ")"
         for m in pp.get("misplaced", [])]
    return (w + [f"located object {k} is not in the scene" for k in pp.get("located_unknown", [])]
            + ([f"not located in the photos: {', '.join(pp['unlocated'])}"] if pp.get("unlocated") else [])
            + ([f"located by one point only: {', '.join(pp['one_point'])}"] if pp.get("one_point") else []))


PUSH_IN_M = 0.6  # a fitted footprint this far outside the room is moved back in; farther, the object is skipped


PUSH_STEP_M = 0.02


def _push_inside(geom, zone: str | None, center: tuple[float, float], wd: tuple[float, float],
                 yaw_deg: float) -> tuple[tuple[float, float], float] | None:
    """(center, how far it moved) with the footprint inside the room: the nearest shift up to PUSH_IN_M (#32).
    None when no such shift does it."""
    from agentic_sim_world_gen.layout.validate import footprint

    if geom.inside(footprint(center, wd, yaw_deg), zone=zone):
        return center, 0.0
    n = round(PUSH_IN_M / PUSH_STEP_M)
    shifts = sorted(((i * PUSH_STEP_M, j * PUSH_STEP_M) for i in range(-n, n + 1) for j in range(-n, n + 1)),
                    key=lambda v: math.hypot(*v))
    for dx, dy in shifts:
        dist = math.hypot(dx, dy)
        if dist > PUSH_IN_M:
            break
        c = (center[0] + dx, center[1] + dy)
        if geom.inside(footprint(c, wd, yaw_deg), zone=zone):
            return c, dist
    return None


def place_from_photos(scene: str | Path, objects: list[str] | None = None, apply: bool = True,
                      outlines: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Put furniture where the photos show it: each located object (photo_fit.json, fit_photos with
    `locate` + `object`) gets the pose of its selected asset's footprint fitted to its feet (photo_place.fit_pose),
    its layout is cleared and an assumption row 位置 (basis 写真から当てはめ) records it. objects: only these ids;
    apply=False only reports. Skipped: arrays, objects on something / hung / in an opening, one-point objects.

    An object with `outlines` is then refined in the photos themselves (photo_refine.refine): the asset's box
    seen by the fitted cameras against the feet's pixels and its outlines ([{object, photo, box: [u0, v0, u1, v1]}], a rectangle
    around the object in a photo; kept in photo_fit.json, so later calls use them again). Each row gets `px` (rms
    of what was compared) and `left` lists the objects still to look at (loose, skipped)."""
    from agentic_sim_world_gen import photo_refine
    from agentic_sim_world_gen.layout.array import placed_size
    from agentic_sim_world_gen.layout.frame import front_local_deg, norm_deg
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.layout.validate import zone_of
    from agentic_sim_world_gen.photo_fit import located_objects
    from agentic_sim_world_gen.photo_place import MISFIT_M, fit_pose

    s = core.load(scene)
    d = core._resolved_path(scene).parent
    f = d / "photo_fit.json"
    if not f.exists():
        return {"ok": False, "error": "no photo_fit.json in the scene folder: run fit_photos with out_dir = the "
                "scene folder and `locate` (2-4 feet / corners per object, each with `object`)"}
    fit_json = json.loads(f.read_text())
    res, req = fit_json.get("result", {}), fit_json.get("request") or {}
    located = res.get("located") or []
    cams = {k: tuple(v["position"][:2]) for k, v in (res.get("cameras") or {}).items() if v.get("position")}
    found, _ = located_objects(located)
    ids = {o.id for o in s.spec.objects}
    # The cameras as fitted, to draw the boxes into the photos
    views = {k: photo_refine.camera(v, tuple(ph["size"])) for k, v in (res.get("cameras") or {}).items()
             if "yaw_deg" in v and "pitch_deg" in v and (ph := (req.get("photos") or {}).get(k)) and ph.get("size")}
    drawn: dict[tuple[str, str], tuple] = {(o["object"], o["photo"]): tuple(o["box"])
                                           for o in fit_json.get("outlines") or []}
    bad_outlines = []
    for o in outlines or []:
        b = o.get("box") or ()
        if o.get("photo") not in views or len(b) != 4 or not (b[0] < b[2] and b[1] < b[3]):
            bad_outlines.append({"object": o.get("object"), "photo": o.get("photo"),
                                 "why": "not a fitted photo of photo_fit.json" if o.get("photo") not in views
                                 else "box is [u0, v0, u1, v1] in pixels, u0 < u1 and v0 < v1"})
            continue
        drawn[(o["object"], o["photo"])] = tuple(float(x) for x in b)
    if outlines and apply:
        fit_json["outlines"] = [{"object": k[0], "photo": k[1], "box": list(v)} for k, v in sorted(drawn.items())]
        f.write_text(json.dumps(fit_json, ensure_ascii=False, indent=1))
    outlined = {k[0] for k in drawn}
    want = list(objects) if objects else sorted(k for k in set(found) | outlined if k in ids)
    placed, skipped, warnings = [], [], []
    geom = None
    for oid in want:
        if oid not in ids:
            skipped.append({"id": oid, "why": "no such object in the scene"})
            continue
        if oid not in found and oid not in outlined:
            skipped.append({"id": oid, "why": "not located in photo_fit.json"})
            continue
        o, pl = s.obj(oid), core._placement(s, oid)
        if o.array is not None:
            skipped.append({"id": oid, "why": "an array: place the block with set_array / set_layout"})
            continue
        if not _floor_furniture(o):
            skipped.append({"id": oid, "why": "not on the floor on its own (on something, hung or in an opening)"})
            continue
        if pl.asset is None:
            skipped.append({"id": oid, "why": "no asset selected"})
            continue
        v = found.get(oid) or {"points": {}, "photos": []}
        outs = [(k[1], b) for k, b in drawn.items() if k[0] == oid]
        if len(v["points"]) < 2 and not (outs and o.position is not None):
            skipped.append({"id": oid, "why": "one point only: add 1-3 more feet / corners and fit again"
                            if v["points"] else "an outline only and no position yet: locate a foot too"})
            continue
        edges = v.get("edges", {})
        pts = [(tuple(xy), edges.get(name)) for name, xy in v["points"].items()]
        w, dd, tall = placed_size(o, pl.asset)
        front = front_local_deg(pl.asset, o)
        on_x = abs(math.cos(math.radians(front))) >= abs(math.sin(math.radians(front)))
        size = (w, dd) if on_x else (dd, w)
        side = lambda e, oid=oid: [cams[lo["photo"]] for lo in located
                                   if lo.get("object") == oid and lo.get("edge") == e and lo.get("photo") in cams]
        now = norm_deg(o.facing_deg if o.facing_deg is not None else o.yaw_deg + front)
        if len(pts) >= 2:
            r = fit_pose(pts, size, now, side("front"), side("back"))
        else:  # outlines (and at most one foot): start where it stands
            r = {"center": [o.position[0], o.position[1]], "facing_deg": round((now + 180) % 360 - 180, 1),
                 "rms_m": 0.0, "facing_from": "kept"}
        if "error" in r:
            skipped.append({"id": oid, "why": r["error"]})
            continue
        # In the photos: the feet's pixels (z = 0) and the outlines against the asset's box
        feet_px = [(lo["photo"], tuple(lo["px"]), lo.get("edge")) for lo in req.get("locate") or []
                   if lo.get("object") == oid and not lo.get("z") and lo.get("photo") in views]
        fine = None
        # only with an outline: feet alone fit no better in pixels than on the floor (0.28 against 0.30 m in
        # refine_eval.py), and the near feet weigh more there, which pulls an asset bigger than the real thing
        if views and outs:
            fine = photo_refine.refine((size[0], size[1], tall), (r["center"][0], r["center"][1], r["facing_deg"]),
                                       feet_px, outs, views,
                                       [tuple(o.position[:2])] if o.position is not None else None)
            if "error" in fine:
                fine = None
            else:
                r = {**r, "center": fine["center"],
                     **({"facing_deg": fine["facing_deg"], "facing_from": "photos"} if fine["turned"] else {})}
        # inside the room (#32): a loose fit can put a bench by the wall through it
        geom = geom or RoomGeometry(s.spec.room)
        pushed = _push_inside(geom, zone_of(s, o), tuple(r["center"]), (w, dd), r["facing_deg"] - front)
        if pushed is None:
            skipped.append({"id": oid, "why": f"fitted at ({r['center'][0]:.2f}, {r['center'][1]:.2f}), outside the "
                            f"room by more than {PUSH_IN_M} m: the feet / outlines are on something else, or the "
                            "room's walls are off"})
            continue
        if pushed[1] > 0:
            warnings.append(f"{oid}: fitted at ({r['center'][0]:.2f}, {r['center'][1]:.2f}), partly outside the "
                            f"room; moved {pushed[1]:.2f} m back in - check it against the photos (compare_photo)")
            r = {**r, "center": list(pushed[0])}
        before = [round(x, 2) for x in o.position] if o.position is not None else None
        row = {"id": oid, "position": [round(x, 2) for x in r["center"]], "facing_deg": r["facing_deg"],
               "rms_m": r["rms_m"], "facing_from": r["facing_from"], "points": len(pts),
               "photos": sorted(set(v["photos"]) | {k for k, _ in outs}),
               **({"px": fine["rms_px"], "px_was": fine["rms_px_was"], "outlines": fine["outlines"]} if fine else {}),
               "size_m": [round(size[0], 2), round(size[1], 2)],
               **({"moved_m": round(math.dist(before, r["center"]), 2)} if before else {}),
               **({"ties": r["ties"]} if "ties" in r else {}),
               **({"pushed_in_m": round(pushed[1], 2)} if pushed[1] > 0 else {})}
        if r["rms_m"] > MISFIT_M:
            span = v.get("extent_m") or ([v["span_m"]] if "span_m" in v else None)
            warnings.append(f"{oid}: the feet are {r['rms_m']} m off the asset's {size[0]:.2f} x {size[1]:.2f} m "
                            "footprint - the asset is not the size of the real one (min_size / max_size"
                            + (f"; the points span {span} m" if span else "") + ") or a point is on something else")
        if fine and fine["rms_sigma"] > photo_refine.LOOSE:
            row["loose"] = True
            warnings.append(f"{oid}: its box is {fine['rms_px']} px off its feet / outlines in the photos - the "
                            "asset is not the size of the real one, or a pick is on another object")
        if r["facing_from"] == "unknown":
            warnings.append(f"{oid}: the points do not tell its front - mark front / back feet (`edge`) or give "
                            "facing_deg")
        elif r["facing_from"] == "kept" and "ties" in r:
            warnings.append(f"{oid}: the points fit facing {r['ties']} deg alike, kept the one nearest its facing "
                            "now - mark front / back feet (`edge`) to tell")
        placed.append(row)
        if apply:
            o.layout = o.opening = o.covers = None
            o.position = (r["center"][0], r["center"][1])
            o.facing_deg = r["facing_deg"]
            ja = core.COMPASS_JA[round(norm_deg(r["facing_deg"]) % 360 / 45) % 8]
            s.spec.assumptions = [a for a in s.spec.assumptions if a.key() != (oid, "位置")] + [Assumption(
                item="位置", object=oid, given=False, basis="写真から当てはめ",
                value=f"({row['position'][0]}, {row['position'][1]}) m、{ja}向き（写真 {len(row['photos'])} 枚・足元 "
                      f"{len(pts)} 点、ずれ {r['rms_m']:.2f} m"
                      + (f"、写真上 {fine['rms_px']:.0f} px" + (f"・輪郭 {len(outs)}" if outs else "") if fine else "")
                      + "）")]
    left = [p["id"] for p in placed if p.get("loose") or p.get("pushed_in_m") or p["rms_m"] > MISFIT_M] + [k["id"] for k in skipped]
    out: dict[str, Any] = {"ok": True, "placed": placed, **({"skipped": skipped} if skipped else {}),
                           **({"outlines_skipped": bad_outlines} if bad_outlines else {}),
                           **({"left": left} if left else {}),
                           "warnings": warnings, "applied": bool(apply and placed)}
    if apply and placed:
        st = core._save(s, d, f"写真から家具の位置を当てはめ：{len(placed)} 物体", placed[0]["id"])
        out["issues"] = st["issues"]
        if st.get("photo_placement"):
            out["photo_placement"] = st["photo_placement"]
    return out
