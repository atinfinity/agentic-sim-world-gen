"""Relational layout: turn ObjectSpec.layout into position / yaw_deg / z.

See agentic_sim_world_gen.layout.frame for the (unverified) asset front convention.
Objects are solved in dependency order (a chair after its desk). Objects without `layout` keep
their explicit position and are treated as fixed obstacles. An object with `array` is placed as
one block (agentic_sim_world_gen.layout.array.block_record).
"""

from __future__ import annotations

import copy
import hashlib
import math
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.layout.array import block_record, fitted, instances, placed_size, unit_size
from agentic_sim_world_gen.layout.frame import (  # noqa: F401
    facing_of,
    front_local_deg,
    half_extent,
    norm_deg,
    unit,
    yaw_for_facing,
)
from agentic_sim_world_gen.layout.room import Face, RoomGeometry
from agentic_sim_world_gen.layout.validate import FLAT_PASS, Issue, flat, footprint, overlap_depth
from agentic_sim_world_gen.scene.fixtures import ceiling_at
from agentic_sim_world_gen.scene.spec import FACING_DIRS, ObjectSpec, ResolvedScene
from agentic_sim_world_gen.scene.walls import trim_depth

WALL_GAP = 0.02  # between a wall and an object's back
HANG_GAP = 0.005  # a thing hung on the wall (layout.wall_height): almost touching
NEAR_GAP = 0.10  # default gap for in_front_of
SEAT_GAP = 0.03  # a chair measured not to go under its desk: the seat's front at the desk's edge
SEAT_SPACING = 0.01  # chairs at one desk, moved toward its middle to pass its legs, stay this far apart
INWARD_STEP = 0.005  # ... tried in steps of this [m] (0.01 overshot one chair and left the other 2 mm short)
SIDE_GAP = 0.05  # default gap for next_to
STEP = 0.05  # sampling step along a wall



FIT_RANGE = (0.75, 1.33)  # stretch beyond this and the window looks wrong (sash bars, lock): pick another asset
COVER_RISE = 0.10  # a curtain rail above the window head
COVER_WIDER = 0.20  # a curtain / blind wider than its window (0.1 m each side)
# a curtain / blind stretches more than a window (no sash bars or lock to look wrong): a 2 m blind over a
# 2.5 m window (+0.2 m) is x1.35, just past FIT_RANGE
COVER_FIT = (0.6, 1.6)
COVER_GAP = 0.01  # between the wall face and the curtain's back


def _fit(o: ObjectSpec, a: AssetRecord, width: float, height: float | None) -> tuple[float, float, float]:
    """Scale along the asset's own x, y, z so its width seen from the front is `width` (and its height
    `height`, None = keep). The lateral axis is local x unless the asset's front is along x."""
    from agentic_sim_world_gen.layout.array import _front_on_x

    sx, sy, sz = 1.0, 1.0, 1.0
    lat = a.size_m[1] if _front_on_x(a, o) else a.size_m[0]
    k = width / lat if lat > 1e-6 else 1.0
    if _front_on_x(a, o):
        sy = k
    else:
        sx = k
    if height is not None and a.size_m[2] > 1e-6:
        sz = height / a.size_m[2]
    return (round(sx, 4), round(sy, 4), round(sz, 4))


def _fit_issue(o: ObjectSpec, opening: str) -> list[Issue]:
    lo, hi = FIT_RANGE
    bad = [f"{ax} x{k:.2f}" for ax, k in zip("xyz", o.fit_scale or ()) if not lo <= k <= hi]
    if not bad:
        return []
    return [Issue("opening_fit", (o.id, opening), f"stretched {', '.join(bad)} to fit; pick an asset closer "
                  f"to the opening's size (or change the opening)")]


_BLIND = re.compile(r"blind|shade|shutter")
_CURTAIN = re.compile(r"curtain|drape")


def _cover(o: ObjectSpec, a: AssetRecord, geom: RoomGeometry, room_h: float) -> list[Issue]:
    """A curtain / blind in front of window o.covers: on the room side, centered, top above the window head."""
    found = geom.opening(o.covers)
    if found is None or found[1].kind != "window":
        return [Issue("bad_opening", (o.id,), f"covers '{o.covers}' is not a window; windows: "
                      f"{[op.id for w in geom.walls for op in w.openings if op.kind == 'window']}")]
    w, op = found
    (cx, cy), facing, _ = geom.opening_pose(op.id, o.zone)
    sill, top = op.resolved(w.height)
    # A blind is made to its window: down to the sill (a 2 m one hung far below a 1.4 m window). A curtain
    # keeps its length (to the sill or the floor).
    blind = _BLIND.search(f"{a.name} {a.semantic_class or ''}".lower()) and not _CURTAIN.search(a.name.lower())
    tall = min(top + COVER_RISE, room_h) - sill  # the rail stops at the ceiling
    o.fit_scale = _fit(o, a, op.width + COVER_WIDER, tall if blind and a.size_m[2] > tall else None)
    from agentic_sim_world_gen.layout.array import placed_size, unit_size

    if a.uri.startswith("generic:curtain") and a.size_m[2] > 0:  # one agentic-sim-world-gen builds: its own drop
        from agentic_sim_world_gen.assets.generic_curtain import drop

        o.fit_scale = (*o.fit_scale[:2], round(drop(sill, top, room_h, COVER_RISE)[1] / a.size_m[2], 4))
    d = unit_size(o, a)[1]
    h = placed_size(o, a)[2]
    off = w.thickness / 2 + COVER_GAP + d / 2
    fx, fy = unit(facing)
    o.position = (round(cx + fx * off, 4), round(cy + fy * off, 4))
    o.yaw_deg = round(yaw_for_facing(a, o, facing), 3)
    # The rail sits just above the window head; a longer (floor-length) curtain raises it up to the ceiling.
    z_top = min(max(top + COVER_RISE, h), room_h)
    o.z = round(max(z_top - h, 0.0), 4)
    if z_top - h < -0.01:
        return [Issue("opening_fit", (o.id, op.id), f"{h:.2f} m tall: longer than the {z_top:.2f} m from the "
                      "floor to the ceiling; pick a shorter one")]
    return []


def _facing_ref(lay, ids: set[str]) -> str | None:
    """layout.facing as an object id (None when it names a direction: east/west/north/south)."""
    f = lay.facing
    return None if f is None or (f not in ids and f in FACING_DIRS) else f


def _order(scene: ResolvedScene) -> tuple[list[str], list[Issue], dict[str, set[str]]]:
    deps: dict[str, set[str]] = {}
    ids = {o.id for o in scene.spec.objects}
    issues = []
    for o in scene.spec.objects:
        lay = o.layout
        refs = {r for r in ((lay.in_front_of, lay.next_to, lay.on, _facing_ref(lay, ids)) if lay else ()) if r}
        if o.fill:
            refs.add(o.fill.on)
        bad = refs - ids
        for r in bad:
            issues.append(Issue("bad_layout", (o.id,), f"refers to unknown object '{r}'"))
        deps[o.id] = refs & ids - {o.id}
    order, done, visiting = [], set(), set()

    def visit(i: str) -> None:
        if i in done:
            return
        if i in visiting:
            issues.append(Issue("bad_layout", (i,), "circular layout references"))
            return
        visiting.add(i)
        for j in sorted(deps[i]):
            visit(j)
        visiting.discard(i)
        done.add(i)
        order.append(i)

    for o in scene.spec.objects:
        visit(o.id)
    return order, issues, deps


def _polys(o: ObjectSpec, a: AssetRecord, pos, yaw) -> list:
    """Footprints of an object (one per array unit) if it stood at pos/yaw."""
    q = o.model_copy(update={"position": tuple(pos), "yaw_deg": yaw})
    return [footprint(u.position, placed_size(q, a)[:2], u.yaw_deg) for u in instances(q, a)]  # stretched by fit_scale


def _penetration(scene: ResolvedScene, asset: dict[str, AssetRecord], o: ObjectSpec, pos, yaw, placed: list[str],
                 geom: RoomGeometry | None = None) -> float:
    """Overlap of `o` at pos/yaw with already placed floor objects, walls and door clearances, unit by
    unit (aisles stay usable)."""
    a = asset[o.id]
    mine = _polys(o, a, pos, yaw)
    total = 0.0
    on_floor = flat(o, a)  # a rug: furniture stands on it, it lies in front of doors
    for pid in placed:
        q, qa = scene.obj(pid), asset.get(pid)
        if qa is None or q.position is None or q.fill is not None:
            continue
        if flat(q, qa) != on_floor:
            continue
        if q.layout is not None and q.layout.on:
            continue  # sits on another placed object, which counts already
        if q.z >= o.z + placed_size(o, a)[2] - 0.01 or o.z >= q.z + placed_size(q, qa)[2] - 0.01:
            continue  # one is above the other (ceiling signage over a shelf)
        for pa in mine:
            for pb in _polys(q, qa, q.position, q.yaw_deg):
                total += overlap_depth(pa, pb)
    if geom is not None:
        top = o.z + placed_size(o, a)[2]  # stretched by fit_scale
        for ob in geom.obstacles:
            if ob.zone is not None and ob.zone == o.zone:
                continue
            if on_floor and ob.id.split(":", 1)[0] in FLAT_PASS:
                continue
            if ob.z[0] < top and ob.z[1] > o.z:
                for pa in mine:
                    total += overlap_depth(pa, ob.poly)
        for pa in mine:  # leaving the room (plan zones / outline) counts as a big penetration
            if not geom.inside(pa, zone=o.zone):
                total += 1.0
    return total


def _against_face(scene, geom, ext, asset, o, a, face: Face, along, placed,
                  yaw: float | None = None, reserve: float = 0.0) -> tuple[tuple[float, float], float, float]:
    """Best (position, yaw, penetration) with the back to one wall face. along 0..1 runs p0 -> p1. yaw given (a corner
    piece): turned so, and kept the gap off the wall at the ends too. reserve: the length the pieces placed
    after it on the same wall need: when the middle leaves less than that on either side but the ends would
    not, the ends are tried first."""
    if a.corner and yaw is None:
        return _into_corner(scene, geom, ext, asset, o, a, face, along, placed)
    e = ext[o.id]
    (x0, y0), (x1, y1) = face.p0, face.p1
    corner, yaw = yaw is not None, yaw_for_facing(a, o, face.facing) if yaw is None else yaw
    gap = (WALL_GAP if o.layout.wall_height is None else HANG_GAP) if o.layout.gap is None else o.layout.gap
    length = face.length
    dx, dy = (x1 - x0) / length, (y1 - y0) / length
    nx, ny = unit(face.facing)
    # wainscot / baseboards stand out of the walls: the gap counts from their face, and the ends keep
    # clear of the trim on the walls at the corners (their colliders would push the object out)
    trim = trim_depth(geom.room, face.wall, above=o.z) if face.kind == "wall" else 0.0
    ends = max((trim_depth(geom.room, w.id) for w in geom.walls), default=0.0) if face.kind == "wall" else 0.0
    ends += max(gap, WALL_GAP) if corner else 0.0  # never into the side wall (a negative gap tucks only the back)
    off = half_extent(e, yaw, face.facing) + gap + trim
    t_half = half_extent(e, yaw, math.degrees(math.atan2(dy, dx))) + ends
    lo, hi = t_half, length - t_half
    if hi < lo:
        lo = hi = length / 2

    def at(t: float) -> tuple[float, float]:
        return (x0 + dx * t + nx * off, y0 + dy * t + ny * off)

    if along is not None:
        t = lo + (hi - lo) * along
        return at(t), yaw, _penetration(scene, asset, o, at(t), yaw, placed, geom)
    # from the face's middle outward in STEP increments, plus both ends
    mid = min(max(length / 2, lo), hi)
    ts, k = [mid], 1
    while mid - k * STEP >= lo - 1e-9 or mid + k * STEP <= hi + 1e-9:
        ts += [t for t in (mid - k * STEP, mid + k * STEP) if lo - 1e-9 <= t <= hi + 1e-9]
        k += 1
    ts += [lo, hi]
    if reserve > 0 and hi > lo:  # hi - lo: what the face leaves free beside it (its own width and the ends taken)
        if (hi - lo) / 2 < reserve <= hi - lo:
            ts = [lo, hi, *ts]  # packed to an end, the rest of the wall stays in one piece
    best = None
    for t in ts:
        pen = _penetration(scene, asset, o, at(t), yaw, placed, geom)
        if best is None or pen < best[2] - 1e-9:
            best = (at(t), yaw, pen)
        if pen == 0:
            break
    return best


CORNER_SNAP = 0.05  # m: a face end within this of another wall face's end is a room corner


def _concave_end(geom, face: Face, end: int) -> bool:
    """A room corner at this end of the face: another wall face starts or ends there and runs into the room along
    this face's normal (a free wall end, a re-entrant corner or a non-square one is not)."""
    p = face.p0 if end == 0 else face.p1
    nx, ny = unit(face.facing)
    for f in geom.faces:
        if f is face or f.kind != "wall":
            continue
        for a, b in ((f.p0, f.p1), (f.p1, f.p0)):
            if math.hypot(a[0] - p[0], a[1] - p[1]) <= CORNER_SNAP:
                ln = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
                if ((b[0] - a[0]) * nx + (b[1] - a[1]) * ny) / ln > 0.99:
                    return True
    return False


def _into_corner(scene, geom, ext, asset, o, a, face: Face, along, placed) -> tuple[tuple[float, float], float, float]:
    """A corner piece (AssetRecord.corner) at an end of the face that is a room corner: its front (the open
    corner of its footprint) turned to the room's diagonal there, so the filled corner across goes into the corner.
    along < 0.5 takes the p0 end, along >= 0.5 the p1 end; None the end with less penetration. No square room corner
    at that end (a free wall end, a plan's T, a non-square corner): along the face as given, turned the same way."""
    (x0, y0), (x1, y1) = face.p0, face.p1
    dd = math.degrees(math.atan2(y1 - y0, x1 - x0))
    nx, ny = unit(face.facing)
    best = None
    for end in ((0,) if along is not None and along < 0.5 else (1,) if along is not None else (0, 1)):
        ux, uy = unit(dd if end == 0 else dd + 180.0)  # from the corner along the face
        yaw = yaw_for_facing(a, o, math.degrees(math.atan2(ny + uy, nx + ux)))
        at = float(end) if face.kind == "wall" and _concave_end(geom, face, end) else along
        cand = _against_face(scene, geom, ext, asset, o, a, face, at, placed, yaw)
        if best is None or cand[2] < best[2] - 1e-9:
            best = cand
    return best


def _fill(scene: ResolvedScene, asset: dict[str, AssetRecord], o: ObjectSpec, a: AssetRecord | None) -> list[Issue]:
    """Products on the shelves of fill.on (agentic_sim_world_gen.layout.fill); position/z/yaw = the first product's."""
    from agentic_sim_world_gen.layout.fill import hang_taken, slots

    t, ta = scene.obj(o.fill.on) if o.fill.on in asset else None, asset.get(o.fill.on)
    o.fill.slots = []
    if a is None or t is None or ta is None or t.position is None:
        what = "no asset selected" if a is None else f"fixture '{o.fill.on}' is not placed"
        return [Issue("bad_layout", (o.id,), what)]
    taken = None
    if o.fill.hang:  # stacks hung on the same fixture earlier in the spec keep their hooks
        before = []
        for q in scene.spec.objects:
            if q is o:
                break
            if q.fill is not None and q.fill.hang and q.fill.on == o.fill.on and asset.get(q.id) is not None:
                before.append((q, asset[q.id]))
        taken = hang_taken(before, ta)
    o.fill.slots, problem = slots(o, a, t, ta, taken)
    if o.fill.slots:
        _, x, y, yaw, z = o.fill.slots[0]
        o.position, o.yaw_deg, o.z = (x, y), yaw, z
    else:
        o.position, o.z = t.position, t.z
    return [Issue("shelf_fit", (o.id, t.id), problem)] if problem else []


def _measured(o: ObjectSpec, a: AssetRecord, t: ObjectSpec, ta: AssetRecord) -> bool:
    """Both parts' knee grids are measured and the pair is one that tucks (a chair at a desk). Not a part
    stretched by fit_scale: its grid is at the asset's own size."""
    from agentic_sim_world_gen.layout.validate import tuck_pair

    return bool(o.fit_scale is None and t.fit_scale is None
                and a.knee and ta.knee and "lo" in a.knee and "lo" in ta.knee and tuck_pair(o, a, t, ta))


def front_gap(scene: ResolvedScene, oid: str) -> float | None:
    """The gap the placed object `oid` stands at in front of its in_front_of target [m] (negative = under it), as
    placed - a measured tuck, the desk's edge or NEAR_GAP when its layout leaves gap out. Chairs at the desks of an
    array: the median over the seats. None when it is not placed in front of a placed target."""
    o = scene.obj(oid)
    lay = o.layout
    if lay is None or not lay.in_front_of or o.position is None:
        return None
    t = scene.obj(lay.in_front_of)
    asset = {p.object_id: p.asset for p in scene.placements}
    a, ta = asset.get(oid), asset.get(t.id)
    if a is None or ta is None or t.position is None:
        return None
    tf = facing_of(ta, t)
    if o.array is not None and t.array is not None:  # as _seat places them
        if not o.array.seats:
            return None
        units, k, gaps = {u.id: u for u in instances(t, ta)}, o.array.count, []
        for sid, x, y, yaw in o.array.seats:
            m = re.fullmatch(r"r(\d+)c(\d+)", sid)
            if m is None or (u := units.get(f"{t.id}.r{m[1]}c{int(m[2]) // k}")) is None:
                continue
            tu = tf + (u.yaw_deg - t.yaw_deg)
            fx, fy = unit(tu)
            gaps.append((x - u.position[0]) * fx + (y - u.position[1]) * fy
                        - half_extent(fitted(t, ta), u.yaw_deg, tu) - half_extent(fitted(o, a), yaw, tu))
        return round(sorted(gaps)[len(gaps) // 2], 4) if gaps else None
    if ta.corner:
        tf -= 45.0
    fx, fy = unit(tf)
    return round((o.position[0] - t.position[0]) * fx + (o.position[1] - t.position[1]) * fy
                 - half_extent(block_record(t, ta), t.yaw_deg, tf) - half_extent(block_record(o, a), o.yaw_deg, tf), 4)


def _default_gap(lay) -> float:
    """in_front_of with no gap and no measured knee space: the user's remembered gap, else NEAR_GAP."""
    return NEAR_GAP if lay.remembered_gap is None else lay.remembered_gap


def _tuck(o: ObjectSpec, a: AssetRecord, t: ObjectSpec, ta: AssetRecord, tf: float,
          floor: Callable[[tuple[float, float]], float]) -> float:
    """How deep the chair `o` goes under the desk `t` it is in front of: 0 unless both were measured
    (AssetRecord.knee) and the parts leave room (agentic_sim_world_gen.layout.knee). floor: the chair's floor height at a point
    (a level under it lifts it only after it is placed)."""
    from agentic_sim_world_gen.layout.knee import tuck_depth
    from agentic_sim_world_gen.layout.validate import MAX_TUCK

    if o.array is not None or t.array is not None or not _measured(o, a, t, ta):
        return 0.0
    return tuck_depth(ta.knee, t.position, t.yaw_deg, half_extent(ta, t.yaw_deg, tf),
                      half_extent(ta, t.yaw_deg, tf + 90.0), a.knee, o.yaw_deg, half_extent(a, o.yaw_deg, tf),
                      half_extent(a, o.yaw_deg, tf + 90.0), tf, lambda p: floor(p) - (t.z or 0.0),
                      cap=MAX_TUCK * min(a.size_m[:2]))


def _seat(scene: ResolvedScene, geom: RoomGeometry, o: ObjectSpec, a: AssetRecord, t: ObjectSpec,
          ta: AssetRecord) -> list[Issue]:
    """Chairs `o` (an array) at the desks of the array `t`: o.array.count chairs at each desk, spread evenly
    across its front and facing it, each tucked under as far as both measured parts allow - moved toward the
    desk's middle when its legs keep the evenly spread chair out. Writes
    o.array.seats; o's own position / yaw are the desks' block turned around."""
    from agentic_sim_world_gen.layout.knee import tuck_depth
    from agentic_sim_world_gen.layout.validate import MAX_TUCK

    lay, k = o.layout, o.array.count
    fa, fta = fitted(o, a), fitted(t, ta)  # extents as placed, like unit_size
    knees = lay.gap is None and _measured(o, a, t, ta)
    # measured and not going under (legs, an apron, its arms, the desk's corners): at the desk's edge
    gap = lay.gap if lay.gap is not None else SEAT_GAP if knees else _default_gap(lay)
    tf0 = facing_of(ta, t)
    cyaw0 = yaw_for_facing(a, o, tf0 + 180.0)
    desk_w, chair_w = unit_size(t, ta)[0], unit_size(o, a)[0]
    seats = []
    for u in instances(t, ta):
        r, c = (int(x) for x in re.fullmatch(r".*\.r(\d+)c(\d+)", u.id).groups())
        tf = tf0 + (u.yaw_deg - t.yaw_deg)  # a row turned around (alternate / back_to_back) faces the other way
        cyaw = yaw_for_facing(a, o, tf + 180.0)
        (fx, fy), (lx, ly) = unit(tf), unit(tf + 90.0)

        def tuck(off: float, u=u, tf=tf, cyaw=cyaw) -> float:
            return tuck_depth(
                ta.knee, u.position, u.yaw_deg, half_extent(fta, u.yaw_deg, tf), half_extent(fta, u.yaw_deg, tf + 90.0),
                a.knee, cyaw, half_extent(fa, cyaw, tf), half_extent(fa, cyaw, tf + 90.0), tf,
                lambda p: _floor_at(scene, geom, o, p) - (t.z or 0.0), cap=MAX_TUCK * min(a.size_m[:2]),
                offset=off) if knees else 0.0

        offs = [(i + 0.5 - k / 2) * desk_w / k for i in range(k)]
        deeps = [tuck(off) for off in offs]
        if knees:
            offs, deeps = _inward(offs, deeps, tuck, 2 * half_extent(fa, cyaw, tf + 90.0), desk_w / k)
        for i, (off, deep) in enumerate(zip(offs, deeps, strict=True)):
            dist = half_extent(fta, u.yaw_deg, tf) + half_extent(fa, cyaw, tf) + (-deep if deep > 0 else gap)
            x, y = u.position[0] + fx * dist + lx * off, u.position[1] + fy * dist + ly * off
            seats.append((f"r{r}c{c * k + i}", round(x, 4), round(y, 4), round(norm_deg(cyaw), 3)))
    o.array.seats = seats
    o.position, o.yaw_deg, o.z = tuple(t.position), round(cyaw0, 3), t.z
    if k * chair_w > desk_w + 1e-6:
        return [Issue("bad_layout", (o.id, t.id), f"{k} chairs {chair_w:.2f} m wide do not fit side by side at a desk "
                      f"{desk_w:.2f} m wide: lower array.count (chairs per desk)")]
    return []


def _inward(offs: list[float], deeps: list[float], tuck: Callable[[float], float], width: float,
            slot: float) -> tuple[list[float], list[float]]:
    """Chairs at one desk (offsets across its front, how deep each goes under) that its legs keep out where spread
    evenly: each moved toward the middle by the least that takes it under, at most the room its slot leaves
    (slot - width - SEAT_SPACING) and never past the middle. Two that then come closer than SEAT_SPACING: the one
    moved further goes back (at the desk's edge). width: a chair's extent across the desk."""
    room = slot - width - SEAT_SPACING
    steps = int(max(0.0, room) / INWARD_STEP + 1e-9)
    offs, deeps, moved = list(offs), list(deeps), [0.0] * len(offs)
    for i, off in enumerate(offs):
        if deeps[i] > 0 or not off or not steps:
            continue
        far = off - math.copysign(min(steps * INWARD_STEP, abs(off)), off)
        if not tuck(far):
            continue  # not even moved all the way: something else keeps it out (its arms, the apron)
        for j in range(1, steps + 1):
            at = off - math.copysign(j * INWARD_STEP, off)
            if at * off < 0:
                break
            if (d := tuck(at)) > 0:
                offs[i], deeps[i], moved[i] = at, d, j * INWARD_STEP
                break
    even = [(i + 0.5 - len(offs) / 2) * slot for i in range(len(offs))]
    while True:
        close = [(i, j) for i in range(len(offs)) for j in range(i + 1, len(offs))
                 if abs(offs[i] - offs[j]) < width + SEAT_SPACING - 1e-9 and (moved[i] or moved[j])]
        if not close:
            return offs, deeps
        i, j = close[0]
        b = i if moved[i] >= moved[j] else j
        offs[b], deeps[b], moved[b] = even[b], 0.0, 0.0


def _floor_at(scene: ResolvedScene, geom: RoomGeometry, o: ObjectSpec, p: tuple[float, float]) -> float:
    """The z an object standing on the floor gets at p (the end of solve: a level under it indoors)."""
    lay = o.layout
    if o.zone is None or not (scene.spec.room.outdoor or geom.outside(o.zone)):
        return geom.ground_z(p) + ((lay.wall_height or 0.0) if lay else 0.0)
    return o.z or 0.0


RETRIES = 3  # solves again with the wall pieces that did not fit moved earlier


def _wall_key(geom: RoomGeometry, o: ObjectSpec) -> tuple | None:
    """The wall faces a wall piece can go on; None for anything else and for against_wall "any" (any wall)."""
    lay = o.layout
    if (lay is None or not lay.against_wall or lay.against_wall == "any" or o.fill is not None
            or o.opening is not None or o.covers is not None):
        return None
    return tuple((f.p0, f.p1) for f in geom.faces_for(lay.against_wall, o.zone)) or None


def _along_wall(o: ObjectSpec, a: AssetRecord) -> float:
    """Its width along the wall when its back is to it (an array: the whole block)."""
    return 2 * half_extent(block_record(o, a), yaw_for_facing(a, o, 0.0), 90.0)


def _reserves(scene: ResolvedScene, geom: RoomGeometry, order: list[str],
              asset: dict[str, AssetRecord]) -> dict[str, float]:
    """For each free wall piece (no along, not a corner piece): what the free pieces after it on the same wall take
    along it, their widths plus SIDE_GAP each. Pieces with a spot (along) or a corner do not need the middle."""
    out: dict[str, float] = {}
    later: dict[tuple, float] = {}
    for oid in reversed(order):
        o, a = scene.obj(oid), asset.get(oid)
        k = _wall_key(geom, o)
        if k is None or a is None or o.layout.along is not None or a.corner:
            continue
        out[oid] = later.get(k, 0.0)
        later[k] = later.get(k, 0.0) + _along_wall(o, a) + SIDE_GAP
    return out


def _earlier(geom: RoomGeometry, scene: ResolvedScene, order: list[str], late: list[str],
             deps: dict[str, set[str]]) -> list[str]:
    """The order with each piece in `late` moved before the first piece on its wall, but after what it refers to."""
    out = list(order)
    for oid in late:
        k = _wall_key(geom, scene.obj(oid))
        if k is None:
            continue
        i = out.index(oid)
        first = next((j for j, q in enumerate(out[:i]) if _wall_key(geom, scene.obj(q)) == k), None)
        if first is None:
            continue
        to = max(first, max((out.index(d) + 1 for d in deps.get(oid, ()) if d in out), default=0))
        if to < i:
            out.insert(to, out.pop(i))
    return out


def _score(scene: ResolvedScene, geom: RoomGeometry, asset: dict[str, AssetRecord]) -> float:
    """How much every placed floor object overlaps the others, the walls, door clearances and the room's outside."""
    done: list[str] = []
    total = 0.0
    for o in scene.spec.objects:
        a = asset.get(o.id)
        if a is None or o.position is None or o.fill is not None or (o.layout is not None and o.layout.on):
            continue
        total += _penetration(scene, asset, o, o.position, o.yaw_deg, done, geom)
        done.append(o.id)
    return total


def _snapshot(scene: ResolvedScene) -> list[tuple[ObjectSpec, ObjectSpec]]:
    return [(o, o.model_copy(deep=True)) for o in scene.spec.objects]


def _restore(snap: list[tuple[ObjectSpec, ObjectSpec]]) -> None:
    for o, saved in snap:
        for f in type(o).model_fields:
            setattr(o, f, getattr(saved, f).model_copy(deep=True) if hasattr(getattr(saved, f), "model_copy")
                    else getattr(saved, f))


_memo: ContextVar[dict[tuple[str, bytes], Any] | None] = ContextVar("solve_memo", default=None)


@contextmanager
def remembered() -> Iterator[None]:
    """Inside: solve() of a scene equal (as JSON) to one already solved inside gives the same objects and issues
    without solving it again. A save solved the same scene up to three times (the save, the auto fix, the
    status), ~2 s each for a classroom. Only for one operation: it keeps every scene solved inside, and what
    the solver reads besides the scene (its constants, which tests change) is no part of the key. The usability
    warnings are kept the same way (recall)."""
    tok = _memo.set({}) if _memo.get() is None else None
    try:
        yield
    finally:
        if tok is not None:
            _memo.reset(tok)


def solve(scene: ResolvedScene) -> list[Issue]:
    """Fill position/yaw_deg/z of objects that have `layout`. Mutates the scene; returns problems. When wall pieces
    end up overlapping, they are placed again earlier on their wall, up to RETRIES times while that lowers the
    overlap of the whole room; the best pass is kept. Inside remembered(), a scene solved before is not
    solved again."""
    memo = _memo.get()
    if memo is None:
        return _solve(scene)
    key = ("solve", _key(scene))
    if (hit := memo.get(key)) is not None:
        for o, saved in zip(scene.spec.objects, hit[0], strict=True):  # in place: callers hold the objects
            for f, v in saved.items():
                setattr(o, f, copy.deepcopy(v))
        return copy.deepcopy(hit[1])
    out = _solve(scene)
    # only the objects change (spec.objects; checked over the tests): their fields, as the models themselves
    got = ([{f: copy.deepcopy(getattr(o, f)) for f in type(o).model_fields} for o in scene.spec.objects],
           copy.deepcopy(out))
    # a solved scene solves to itself with the same issues (all 3724 solves of the tests): the auto fix and the
    # status solve what the save solved
    memo[key] = memo["solve", _key(scene)] = got
    return out


def recall[T](kind: str, scene: ResolvedScene, compute: Callable[[], T]) -> T:
    """compute(), or inside remembered() a copy of what it gave for an equal scene (_key). For what reads
    only the scene, but not its assumptions (_key leaves them out), and leaves it as it is: the usability warnings,
    made by the auto fix and the status alike. A miss costs the key (~0.2 ms, 1 % of a usability pass)."""
    memo = _memo.get()
    if memo is None:
        return compute()
    key = (kind, _key(scene))
    if key not in memo:
        memo[key] = compute()
    return copy.deepcopy(memo[key])


def _key(scene: ResolvedScene) -> bytes:
    """The scene as the solver reads it: the assumptions (which the save records after solving) are no input.
    The repr of the JSON-mode dump: tuples as lists, as a loaded scene has them in its candidate dicts, while the
    models' own floats keep NaN and inf apart from None (model_dump_json writes all three as null; in the untyped
    candidate dicts they are null either way). Hashed: a key per solve stays small."""
    return hashlib.sha256(repr(scene.model_dump(mode="json", exclude={"spec": {"assumptions"}})).encode()).digest()


def _solve(scene: ResolvedScene) -> list[Issue]:
    order, issues, deps = _order(scene)
    got, late = _solve_once(scene, order)
    if not late:
        return issues + got
    geom = RoomGeometry(scene.spec.room)
    asset = {p.object_id: p.asset for p in scene.placements}
    start = _snapshot(scene)  # the inputs: only what the solver writes differs, and the next pass rewrites it
    best = (_score(scene, geom, asset), got, _snapshot(scene))
    tried = [order]
    for _ in range(RETRIES):
        order = _earlier(geom, scene, order, late, deps)
        if order in tried:
            break
        tried.append(order)
        _restore(start)
        got, late = _solve_once(scene, order)
        score = _score(scene, geom, asset)
        if score >= best[0] - 1e-9:
            break
        best = (score, got, _snapshot(scene))
        if not late:
            break
    _restore(best[2])
    return issues + best[1]


def _solve_once(scene: ResolvedScene, order: list[str]) -> tuple[list[Issue], list[str]]:
    """One pass in this order: (problems, the wall pieces left overlapping something)."""
    issues: list[Issue] = []
    pens: dict[str, float] = {}
    geom = RoomGeometry(scene.spec.room)
    placed: list[str] = [o.id for o in scene.spec.objects
                         if o.layout is None and o.fill is None and o.opening is None and o.covers is None
                         and o.position is not None]
    asset = {p.object_id: p.asset for p in scene.placements}
    ext = {oid: block_record(scene.obj(oid), a) for oid, a in asset.items() if a is not None}
    reserve = _reserves(scene, geom, order, asset)

    for oid in order:
        o = scene.obj(oid)
        lay, a = o.layout, asset.get(oid)
        if o.array is not None:
            o.array.seats = []  # written again by _seat while the chairs are still in front of an array of desks
        if o.fill is not None:
            issues += _fill(scene, asset, o, a)
            continue
        if o.opening is not None:
            pose = geom.opening_pose(o.opening, o.zone)
            o.fit_scale = None
            if pose is not None and a is not None:  # unknown opening: reported by check (bad_opening)
                (x, y), facing, o.z = pose
                o.position = (round(x, 4), round(y, 4))
                o.yaw_deg = round(yaw_for_facing(a, o, facing), 3)
                w, op = geom.opening(o.opening)
                if op.kind == "window":
                    sill, top = op.resolved(w.height)
                    o.fit_scale = _fit(o, a, op.width, top - sill)
                    issues += _fit_issue(o, op.id)
                placed.append(oid)
            if a is not None:
                ext[oid] = block_record(o, a)  # with this solve's stretch, not the last save's
            continue
        if o.covers is not None:
            o.fit_scale = None
            if a is not None:
                issues += _cover(o, a, geom, scene.spec.room.height)
                ext[oid] = block_record(o, a)
            continue
        if lay is None:
            if o.facing_deg is not None and a is not None:  # fixed spot, front toward facing_deg (IFC furniture)
                o.yaw_deg = round(yaw_for_facing(a, o, o.facing_deg), 3)
            floors = {0.0, *(v.height for v in scene.spec.room.levels)}
            if floors != {0.0} and o.position is not None and o.opening is None and round(o.z, 4) in floors:
                o.z = round(geom.ground_z(o.position), 4)  # moved by hand onto / off a level
            continue
        if a is None:
            issues.append(Issue("bad_layout", (oid,), "no asset selected, cannot place"))
            continue
        face_ref = _facing_ref(lay, set(asset))
        if any(r and r not in asset for r in (lay.in_front_of, lay.next_to, lay.on, face_ref)):
            continue  # reported by _order
        o.z = geom.zone_top(o.zone)  # 0, or a raised area's top (outdoor sidewalk)
        if lay.ceiling:
            if scene.spec.room.outdoor:
                issues.append(Issue("bad_layout", (oid,), "an outdoor site has no ceiling to hang from"))
                continue
            o.z = round(scene.spec.room.height - a.size_m[2], 4)
        if lay.wall_height is not None:
            o.z = round(o.z + lay.wall_height, 4)
        if lay.on:
            t, ta = scene.obj(lay.on), asset.get(lay.on)
            if ta is None or t.position is None:
                issues.append(Issue("bad_layout", (oid,), f"support '{lay.on}' is not placed"))
                continue
            tf = facing_of(ta, t)
            right, front = lay.offset or (0.0, 0.0)
            (rx, ry), (fx, fy) = unit(tf + 90.0), unit(tf)  # right of a person facing its front; its front
            o.position = (round(t.position[0] + right * rx + front * fx, 4),
                          round(t.position[1] + right * ry + front * fy, 4))
            top = ta.size_m[2]  # no surface above it: a basket asked at 0.24 m over a 0.125 m stand hung in the air
            on = top if lay.on_height is None else lay.on_height
            o.z = round(t.z + (min(on, top) if top > 0 else on), 4)  # 0: the size is unknown
            o.yaw_deg = yaw_for_facing(a, o, tf)
        elif lay.in_front_of or lay.next_to:
            tid = lay.in_front_of or lay.next_to
            t, ta = scene.obj(tid), asset.get(tid)
            if ta is None or t.position is None:
                issues.append(Issue("bad_layout", (oid,), f"target '{tid}' is not placed"))
                continue
            if lay.in_front_of and o.array is not None and t.array is not None:  # chairs at each desk
                issues += _seat(scene, geom, o, a, t, ta)
                placed.append(oid)
                continue
            tf = facing_of(ta, t)
            if ta.corner:  # not the diagonal (outside the bbox's open corner) but the side 45 deg clockwise of it
                tf -= 45.0
            if lay.in_front_of:
                o.yaw_deg = yaw_for_facing(a, o, tf + 180.0)  # face the target
                # Under a desk only as far as its measured knee space allows: the bbox can't tell whether
                # it is open, and an overlapping chair explodes in PhysX (Isaac Sim check, 2026-10-25).
                gap = lay.gap
                if gap is None:  # measured and not going under: at the desk's edge, as at an array
                    deep = _tuck(o, a, t, ta, tf, lambda p, o=o: _floor_at(scene, geom, o, p))
                    gap = -deep if deep > 0 else SEAT_GAP if _measured(o, a, t, ta) else _default_gap(lay)
                dist = half_extent(ext[tid], t.yaw_deg, tf) + half_extent(ext[oid], o.yaw_deg, tf) + gap
                ux, uy = unit(tf)
            else:
                o.yaw_deg = yaw_for_facing(a, o, tf)
                lat = tf + (90.0 if lay.side == "right" else -90.0)  # viewer faces the target's front
                gap = SIDE_GAP if lay.gap is None else lay.gap
                dist = half_extent(ext[tid], t.yaw_deg, lat) + half_extent(ext[oid], o.yaw_deg, lat) + gap
                ux, uy = unit(lat)
            o.position = (round(t.position[0] + ux * dist, 4), round(t.position[1] + uy * dist, 4))
        elif lay.against_wall:
            faces = geom.faces_for(lay.against_wall, o.zone)
            if not faces:
                where = f" in zone '{o.zone}'" if o.zone else ""
                issues.append(Issue("bad_layout", (oid,), f"no wall '{lay.against_wall}'{where}"))
                continue
            best = None
            for face in faces:
                cand = _against_face(scene, geom, ext, asset, o, a, face, lay.along, placed,
                                     reserve=reserve.get(oid, 0.0))
                if best is None or cand[2] < best[2] - 1e-9:
                    best = cand
                if cand[2] == 0:
                    break
            (x, y), o.yaw_deg, pens[oid] = best
            o.position = (round(x, 4), round(y, 4))
        elif lay.center:
            cx, cy = geom.center(o.zone)
            o.position = (round(cx, 4), round(cy, 4))
        elif o.position is None:
            issues.append(Issue("bad_layout", (oid,), "layout has no placement rule and no position"))
            continue

        if lay.facing and not (lay.against_wall or lay.in_front_of or lay.next_to):
            if face_ref is None:
                o.yaw_deg = yaw_for_facing(a, o, FACING_DIRS[lay.facing])
            else:
                t = scene.obj(face_ref)
                if t.position is not None and o.position is not None:
                    dx, dy = t.position[0] - o.position[0], t.position[1] - o.position[1]
                    o.yaw_deg = yaw_for_facing(a, o, math.degrees(math.atan2(dy, dx)))
        if lay.ceiling and o.position is not None:  # under a beam: from the beam's bottom
            o.z = round(ceiling_at(scene.spec.room, *o.position) - a.size_m[2], 4)
        if (not lay.on and not lay.ceiling and o.position is not None
                and (o.zone is None or not (scene.spec.room.outdoor or geom.outside(o.zone)))):
            # indoors a level under it lifts it; outdoors and outside the room the area's top did
            o.z = round(geom.ground_z(o.position) + (lay.wall_height or 0.0), 4)
        o.yaw_deg = round(o.yaw_deg, 3)
        placed.append(oid)
    return issues, [oid for oid, pen in pens.items() if pen > 1e-9]
