"""service: the edits part: asset choices, moving and adding objects, the room, surfaces, windows (moved from
service/__init__.py). Names defined in service/__init__.py are read through `core` at call time, so
`monkeypatch.setattr(service, ...)` reaches them; names of another submodule through that module (`_photos.<name>`:
`core.<name>` is the re-exported copy, which a patch of the module does not change). Names defined here, and what this
module imports (`solve`, `check`, ...), are looked up here: patch `service.edits` for those."""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import UA, missing
from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.assets import generic_curtain
from agentic_sim_world_gen.assets.record import wants_mesh_collider
from agentic_sim_world_gen.layout.solver import solve
from agentic_sim_world_gen.layout.validate import check
from agentic_sim_world_gen.scene.spec import (
    STORE_PLACES,
    Array,
    Fill,
    Layout,
    ObjectSpec,
    Placement,
    ResolvedScene,
    SceneSpec,
    Screen,
    drop_unknown_zones,
    record_from_dict,
)
from agentic_sim_world_gen.service import mutate as _mutate
from agentic_sim_world_gen.service import read as _read

CHOICES = "choices.jsonl"  # every asset swap with its query and the candidate order, for the search evaluation


REASONS = ("match", "look", "variety", "fit", "other")


def _anon(uri: str | None) -> str | None:
    """A local path without the user's home ("~/..."): the choice log keeps queries and uris only."""
    home = str(Path.home())
    return "~" + uri[len(home):] if uri and uri.startswith(home + os.sep) else uri


def _record_choice(s: ResolvedScene, p: Placement, object_id: str, scene_dir: Path, before: int | None, index: int,
                   correction: bool, reason: str | None) -> None:
    """Append the swap to choices.jsonl (scripts/search_eval/choices.py collects them). Never breaks the edit."""
    try:
        o = s.obj(object_id)
        rec = {"query": o.query, "alt_queries": list(o.alt_queries), "place": s.spec.room.place,
               "min_size": o.min_size, "max_size": o.max_size,
               "candidates": [_anon(c.get("uri")) for c in p.candidates], "from": before, "to": index,
               "by": core.ACTOR.get() or "agent", "correction": correction, "reason": reason}
        with open(scene_dir / CHOICES, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        core.log.debug("could not record the choice", exc_info=True)


def select_asset(scene: str | Path, object_id: str, index: int | None = None, correction: bool = False,
                 uri: str | None = None, reason: str | None = None) -> dict[str, Any]:
    """Correction: the user asked for this asset instead of yours (remembered per query). uri instead of
    index: a candidate by uri, or an asset the taste check suggested from its wider pool (it is added to
    the candidates). reason (REASONS): why it beats the one before — "match" = it is the thing the words name
    (the search ranked it too low), "look" = style or color, "variety" = differ from a twin, "fit" = size or
    space. Every swap goes to the scene's choices.jsonl for the search evaluation."""
    if reason is not None and reason not in REASONS:
        raise ValueError(f"reason must be one of {REASONS}, not {reason!r}")
    from agentic_sim_world_gen.preferences import asset_label

    s = core.load(scene)
    p = core._placement(s, object_id)
    if uri is not None:
        index = core._add_pool_candidate(p, core._taste_pools(s, core._resolved_path(scene).parent).get(object_id) or [], uri)
    if index is None:
        raise ValueError("pass index or uri")
    if not 0 <= index < len(p.candidates):
        raise IndexError(f"'{object_id}' has {len(p.candidates)} candidates; index {index} is out of range")
    before = p.candidates[p.selected].get("uri") if p.candidates else None
    _record_choice(s, p, object_id, core._resolved_path(scene).parent, p.selected if p.candidates else None, index,
                   correction, reason)
    changed = index != p.selected
    if changed:  # rows about this object (size, position, asset) may no longer hold
        name_new = record_from_dict(p.candidates[index]).name
        for a in s.spec.assumptions:
            if a.object == object_id:
                a.review = f"アセットを {name_new} に差し替えた"
    p.selected = index
    _mutate._learn(correction, "asset", (s.obj(object_id).query or "").strip().lower(), core._resolved_path(scene).parent,
           before, p.candidates[index].get("uri"), asset_label(p.candidates[index]))
    name = record_from_dict(p.candidates[index]).name
    return core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)}：候補 [{index}] {name} に差し替え", object_id,
                 decor_for={object_id} if changed else None)


def move_object(
    scene: str | Path,
    object_id: str,
    position: tuple[float, float] | None = None,
    yaw_deg: float | None = None,
    facing_deg: float | None = None,
    correction: bool = False,
) -> dict[str, Any]:
    """Manual placement. Clears the object's `layout` / `opening` so the solver stops moving it.
    correction: the user asked for this spot; the automatic fixes leave it there.
    facing_deg: the world direction the asset's front faces (0 = east +X, 90 = north +Y); the solver turns it
    into a yaw for the selected asset's front, and keeps it when the asset is swapped. yaw_deg is the raw
    rotation of the asset (fronts differ between assets) and clears facing_deg."""
    s = core.load(scene)
    _move(s, object_id, position, yaw_deg, facing_deg)
    _placed_by_user(s.obj(object_id), correction)
    return core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)} を移動", object_id)


def _placed_by_user(o: ObjectSpec, correction: bool = False) -> None:
    if correction or core.ACTOR.get() == "preview":
        o.placed_by_user = True


def _move(s: ResolvedScene, object_id: str, position: Any, yaw_deg: float | None, facing_deg: float | None) -> None:
    if yaw_deg is not None and facing_deg is not None:
        raise ValueError(f"{object_id}: pass yaw_deg or facing_deg, not both")
    core._placement(s, object_id)
    o = s.obj(object_id)
    if position is None and o.position is None:
        raise ValueError(f"'{object_id}' has no position yet; pass position")
    o.layout = o.opening = o.covers = None  # a hand placement ends every placing rule
    if position is not None:
        o.position = (float(position[0]), float(position[1]))
    if yaw_deg is not None:
        o.yaw_deg, o.facing_deg = yaw_deg, None
    if facing_deg is not None:
        o.facing_deg = facing_deg


def move_objects(scene: str | Path, moves: list[dict[str, Any]]) -> dict[str, Any]:
    """Several manual placements in one save (a photo trial moved 23 objects one call each).
    moves: [{"id": ..., "position": [x, y], "facing_deg" | "yaw_deg": ...}]; nothing is saved if one is wrong."""
    if not moves:
        raise ValueError("no moves")
    s = core.load(scene)
    ids = []
    for m in moves:
        m = dict(m)
        i = m.pop("id", None) or m.pop("object_id", None)
        if not i:
            raise ValueError(f"a move needs an id: {m}")
        extra = set(m) - {"position", "yaw_deg", "facing_deg"}
        if extra:
            raise ValueError(f"{i}: unknown keys {sorted(extra)}; a move takes id, position, facing_deg or yaw_deg")
        _move(s, i, m.get("position"), m.get("yaw_deg"), m.get("facing_deg"))
        _placed_by_user(s.obj(i))
        ids.append(i)
    ids = list(dict.fromkeys(ids))
    what = core._name(s, ids[0]) if len(ids) == 1 else f"{len(ids)} 点（{'、'.join(ids[:5])}{' ほか' if len(ids) > 5 else ''}）"
    st = core._save(s, core._resolved_path(scene).parent, f"{what} を移動", ids[0] if len(ids) == 1 else None, touched=set(ids))
    st["moved"] = ids
    return st


def try_move(scene: str | Path, object_id: str, position: tuple[float, float], yaw_deg: float) -> list[dict[str, Any]]:
    """Layout issues if `object_id` stood at position / yaw (nothing is saved): the preview colors a drag with it."""
    s = core.load(scene)
    core._placement(s, object_id)
    o = s.obj(object_id)
    o.layout = o.opening = o.covers = None  # a hand placement ends every placing rule
    o.position, o.yaw_deg = (float(position[0]), float(position[1])), float(yaw_deg)
    mine = lambda i: any(x == object_id or x.startswith(object_id + ".") for x in i.objects)
    return [{"kind": i.kind, "objects": list(i.objects), "detail": i.detail} for i in check(s) if mine(i)]


def set_layout(
    scene: str | Path,
    object_id: str,
    layout: Layout | dict[str, Any] | None,
    front_offset_deg: float | None = None,
    correction: bool = False,
) -> dict[str, Any]:
    """Set (or clear with None) an object's relational layout; the solver re-places it.
    front_offset_deg corrects the asset front (180 = it was facing backwards, +-90 = sideways).
    correction: the user asked for this change; the in_front_of gap is remembered per kind."""
    from agentic_sim_world_gen.layout.solver import NEAR_GAP, front_gap
    from agentic_sim_world_gen.preferences import kind

    s = core.load(scene)
    core._placement(s, object_id)
    o = s.obj(object_id)
    old = o.layout
    # what it stood at, not NEAR_GAP: a tucked chair or one at the desk's edge was not 0.10 m off
    before = old.gap if old is not None and old.in_front_of and old.gap is not None else front_gap(s, object_id)
    before = NEAR_GAP if before is None else before
    o.layout = None if layout is None else \
        (layout if isinstance(layout, Layout) else Layout.model_validate(layout)).keeping(old)
    if o.layout is not None:
        o.opening = o.covers = None  # the placement rules exclude each other (covers too)
        o.facing_deg = None  # the layout decides the facing
    if front_offset_deg is not None:
        o.front_offset_deg = front_offset_deg
    _placed_by_user(o, correction)
    # a gap the user gave; left out it is back to the automatic one (measured tuck, desk's edge, NEAR_GAP), which is
    # no value to remember - a tuck learned so would be applied at desks nobody measured
    if o.layout is not None and o.layout.in_front_of and o.layout.gap is not None:
        _mutate._learn(correction, "gap", kind(o.query), core._resolved_path(scene).parent, before, o.layout.gap)
    return core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)} の配置を変更", object_id)


def set_variants(scene: str | Path, object_id: str | list[str], variants: dict[str, str] | None) -> dict[str, Any]:
    """Choose USD variants for this object, or the same ones for several (a list, one save): variant set name ->
    value, or clear with None / {}. The asset's sets are listed in its candidate summary (`variants`); a missing
    one is a bad_variant issue."""
    s = core.load(scene)
    ids = [object_id] if isinstance(object_id, str) else list(dict.fromkeys(object_id))
    if not ids:
        raise ValueError("no objects")
    for i in ids:
        core._placement(s, i)
        s.obj(i).variants = dict(variants or {})
    what = core._name(s, ids[0]) if len(ids) == 1 else f"{len(ids)} 点"
    return core._save(s, core._resolved_path(scene).parent, f"{what} のバリアントを変更", ids[0] if len(ids) == 1 else None)


def _no_switch(a) -> str | None:
    """Why set_screen "off" / "on" has nothing to switch on this asset, or None: it needs a declared screen (not
    only printed pictures) or a material that lights up a texture (a Hugging Face asset is known only in
    compose, so allowed)."""
    if a is None:
        return "has no asset selected"
    if a.screens:
        return None if any(x.get("kind") != "picture" for x in a.screens) else \
            f"({a.name}) has only printed pictures, no screen (blank them with set_variants)"
    from agentic_sim_world_gen.usd.screen import found_screens

    if found_screens(a, printed=True, panels=False) == []:
        return f"({a.name}) has no screen that lights up or shows a picture"
    return None


def set_screen(scene: str | Path, object_id: str, screen: Screen | dict[str, Any] | str | None) -> dict[str, Any]:
    """Show an image on this object's screens (signage), or go back to the asset's own with None.
    screen: {image: file or {material: file}, fit: contain|cover|stretch, background: "#rrggbb",
    url/title/author/license: the image's source (else read from <stem>.source.json next to it)}.
    "off" = the screen switched off (black), "on" = the asset's own lit picture even where room.place switches
    monitors / TVs off (ObjectSpec.screen_on); None = the place's default (off there, else the asset's own).
    The asset's screens are in its candidate summary (`screens`)."""
    s = core.load(scene)
    p = core._placement(s, object_id)
    o = s.obj(object_id)
    if screen in ("off", "on") and (why := _no_switch(p.asset)):
        return {"ok": False, "error": f"'{object_id}' {why}: \"{screen}\" switches a monitor's / TV's screen"}
    if screen is None or screen in ("off", "on"):
        o.screen = None
        o.screen_on = None if screen is None else screen == "on"
        what = {None: "元に戻す", "off": "消す", "on": "つける（アセットの画面のまま）"}[screen]
        return core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)} の画面を{what}", object_id)
    if isinstance(screen, str):  # a bad tool argument is a ValueError, as elsewhere
        raise ValueError(f'screen must be an object with "image", "off", "on" or null, not {screen!r}')  # noqa: TRY004
    sc = screen if isinstance(screen, Screen) else Screen.model_validate(screen)
    a = p.asset
    names = [x["material"] for x in a.screens] if a is not None else []
    if a is not None and not names:  # none declared: a material lighting up a texture is one
        from agentic_sim_world_gen.usd.screen import found_screens

        if found_screens(a) == []:
            raise ValueError(f"'{object_id}' ({a.name}) has no screen or picture whose image can be replaced")
    base = Path.cwd()

    def absolute(f: str) -> str:
        q = Path(f).expanduser()
        q = q if q.is_absolute() else base / q
        if not q.exists():
            raise FileNotFoundError(f"screen image not found: {q}")
        return str(q.resolve())

    sc.image = absolute(sc.image) if isinstance(sc.image, str) else {m: absolute(f) for m, f in sc.image.items()}
    o.screen = sc
    return core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)} の画面に画像を表示", object_id)


def set_tint(scene: str | Path, object_id: str, tint: list[dict[str, Any]] | dict[str, Any] | str | None) -> dict[str, Any]:
    """New colors for this object's materials: "#rrggbb" repaints the asset's main color (the largest painted
    area and every material of that color), {color, materials: [name or pattern]} repaints those materials;
    a list applies in order. None (or []) goes back to the asset's own colors. Material names are in
    describe_asset / the USD; the result (which materials changed) is the object's customData agentic_sim_world_gen:tint, and
    compose_scene's `tints` for a main-color tint."""
    s = core.load(scene)
    core._placement(s, object_id)
    o = s.obj(object_id)
    o.tint = ObjectSpec.model_validate({"id": o.id, "query": o.query, "tint": tint or []}).tint
    what = "、".join(t.color for t in o.tint)
    msg = f"{core._name(s, object_id)} の色を {what} に" if o.tint else f"{core._name(s, object_id)} の色を元に戻す"
    return core._save(s, core._resolved_path(scene).parent, msg, object_id)


def set_collider(scene: str | Path, object_id: str, collider: str) -> dict[str, Any]:
    """Static box collider for this object: auto (only for assets known to have no physics), box (always, e.g.
    after check reported no_collider for an Isaac / local asset), mesh (the shape that is seen), none. A generic rug with box: its own shape."""
    s = core.load(scene)
    a = core._placement(s, object_id).asset
    if collider not in ("auto", "box", "mesh", "none"):
        raise ValueError(f"collider must be auto, box, mesh or none, not {collider!r}")
    if collider == "mesh" and a is not None and not wants_mesh_collider(collider, a):
        raise ValueError(f"{object_id}: mesh is for assets without colliders of their own, and {a.name} has them")
    if collider == "mesh" and a is not None and a.uri.startswith(("http://", "https://")):
        raise ValueError(f"{object_id}: mesh needs the asset's file on this machine, and {a.name} is only referenced by its URL; "
                         "pick a Poly Haven or a local asset (select_asset), or use box")
    s.obj(object_id).collider = collider
    return core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)} の当たり判定を {collider} に", object_id)


def set_array(scene: str | Path, object_id: str, array: Array | dict[str, Any] | None,
              correction: bool = False) -> dict[str, Any]:
    """Repeat an object in rows (racks with aisles, rows of desks), or clear with None.
    The block is placed by the object's layout; units are checked individually.
    correction: the user asked for this change; aisle / spacing are remembered per kind."""
    from agentic_sim_world_gen.preferences import kind

    s = core.load(scene)
    core._placement(s, object_id)
    o = s.obj(object_id)
    old = o.array or Array()
    o.array = None if array is None else (array if isinstance(array, Array) else Array.model_validate(array))
    _placed_by_user(o, correction)
    if o.array is not None:
        for item in ("aisle", "spacing"):
            _mutate._learn(correction, item, kind(o.query), core._resolved_path(scene).parent, getattr(old, item), getattr(o.array, item))
    return core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)} の繰り返し配置を変更", object_id)


def set_fill(scene: str | Path, object_id: str, fill: Fill | dict[str, Any] | None) -> dict[str, Any]:
    """Stock a fixture's shelves with this object (product), or clear with None. The shelf boards are
    found from the fixture's geometry; status shows the product count, issues a level that does not fit."""
    s = core.load(scene)
    core._placement(s, object_id)
    o = s.obj(object_id)
    o.fill = None if fill is None else (fill if isinstance(fill, Fill) else Fill.model_validate(fill))
    if o.fill is not None:
        core._placement(s, o.fill.on)  # the fixture must exist
        o.layout, o.array = None, None
    return core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)} を陳列", object_id)


# BIM furniture: the footprint is where the piece must fit, so keep it close; the height is often a
# simplified box without the parts on top (a register counter: 1.0 m in BIM, 1.39 m with its partition),
# So allow more, mostly upward.
FURNITURE_TOL = 0.2


FURNITURE_HEIGHT_TOL = (0.3, 0.5)  # -30 % .. +50 %


def furniture_object(f: dict[str, Any], tol: float = FURNITURE_TOL,
                     height_tol: tuple[float, float] = FURNITURE_HEIGHT_TOL) -> dict[str, Any]:
    """Draft ObjectSpec (dict) for one imported furniture entry: fixed spot and facing, footprint
    within ±tol, height within -height_tol[0] .. +height_tol[1]."""
    (a, b), h = sorted(f["size"][:2], reverse=True), f["size"][2]
    o: dict[str, Any] = {
        "id": f["id"], "query": f["query"], "label": f.get("name") or f["id"],
        "position": f["position"], "facing_deg": f["facing_deg"], "ifc_guid": f["ifc_guid"],
        "min_size": [round(a * (1 - tol), 3), round(b * (1 - tol), 3), round(h * (1 - height_tol[0]), 3)],
        "max_size": [round(a * (1 + tol), 3), round(b * (1 + tol), 3), round(h * (1 + height_tol[1]), 3)],
    }
    if f.get("z", 0) > 0.005:
        o["z"] = f["z"]
    if f.get("zone"):
        o["zone"] = f["zone"]
    return o


def import_floor_plan(path: str | Path, out_dir: str | Path | None = None, **options: Any) -> dict[str, Any]:
    """Read a floor plan (.json / .dxf / .ifc) into Room fields. With out_dir, also writes plan.json
    (the fields) and plan.svg (preview, with the traced image underneath if any).
    Pass {"plan_file": path} (or the returned room) as SceneSpec.room."""
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.plan import load_any
    from agentic_sim_world_gen.preview.layout2d import write_svg
    from agentic_sim_world_gen.scene.spec import Room

    fields = load_any(path, **options)
    warnings = fields.pop("warnings", [])
    furniture = fields.pop("furniture", [])
    room = Room.model_validate(fields)
    out: dict[str, Any] = {"room": fields, **RoomGeometry(room).summary(), "warnings": warnings}
    if furniture:
        out["furniture"] = furniture
        out["objects"] = [furniture_object(f) for f in furniture]
    if out_dir is not None:
        d = Path(out_dir).expanduser()
        d.mkdir(parents=True, exist_ok=True)
        # written in the plan JSON format (meters, already shifted) so it loads back as room.plan_file
        flat = {"units": "m", **{k: v for k, v in fields.items() if k != "plan"}, **fields["plan"]}
        if furniture:
            flat["furniture"] = furniture  # ignored when loaded back as a plan; kept for reference
        (d / "plan.json").write_text(json.dumps(flat, ensure_ascii=False, indent=2), encoding="utf-8")
        empty = ResolvedScene(spec=SceneSpec(name=Path(path).stem, room=room), placements=[])
        out["files"] = {"plan": str(d / "plan.json"), "preview": str(write_svg(empty, d / "plan.svg", furniture))}
    return out


_MAX_ROOM_M = 200.0  # m, the largest width / depth set_room takes: the largest example is 40 m (outdoor_yard),
# at 1e7 m layout2d.render_svg takes 2.6 s (a line per meter), so 1e9 never came back
_MAX_ROOM_HEIGHT_M = 30.0


def _check_room_size(changes: dict[str, Any]) -> None:
    for k, top in (("width", _MAX_ROOM_M), ("depth", _MAX_ROOM_M), ("height", _MAX_ROOM_HEIGHT_M)):
        v = changes.get(k)
        if v is not None and (not math.isfinite(v) or v > top):
            raise ValueError(f"room {k} must be at most {top:g} m (got {v:g})")


def set_room(scene: str | Path, floor_alt_queries: list[str] | None = None, walls_alt_queries: list[str] | None = None,
             ceiling_alt_queries: list[str] | None = None, zone_floor_alt_queries: dict[str, list[str]] | None = None,
             correction: bool = False, **changes: Any) -> dict[str, Any]:
    """Change room fields (size, floor, walls, wainscot, baseboard, lighting, lighting_scale, ceiling, openings, plan_file, ...).
    None values are ignored. plan_file imports a floor plan (replacing plan and openings).
    The layout is re-solved, so a resized room re-places related objects.

    floor / walls / ceiling (ceiling also takes true / false): a preset name, a Surface dict, "mdl:<index id>", or words (an English query such as
    "light oak planks", with synonyms in <target>_alt_queries) searched in the bundled MDL materials
    (agentic_sim_world_gen.materials) and the CC0 PBR textures of ambientCG / Poly Haven (agentic_sim_world_gen.pbr; "pbr:<id>" directly,
    downloaded into AGENTIC_SIM_WORLD_GEN_CACHE once when applied). The best match is applied; all candidates are kept in surfaces.json and returned
    as surface_candidates (view_surface_candidates shows the thumbnails, select_surface picks another).
    When nothing matches the surface is left as it was.

    walls may be a map wall id -> surface ({"*": "paint_white", "N": "red brick"}; S/N/W/E or plan wall ids) for an
    accent wall; words there are searched per wall (target "walls:<wall>" for view_surface_candidates /
    select_surface). wainscot / baseboard: {height, surface, color, thickness, walls}, true for the defaults,
    false to remove.
    density: sparse / normal / lived_in re-makes the small things added for a lived-in look (decor=true
    objects, each recorded as a guessed assumption 「生活感のため追加」; remove_object takes one out).
    zone_floors {zone id: floor} merges into Room.zone_floors (plan zones with their own floor): a value like
    floor above (words search target "floor:<zone id>", synonyms in zone_floor_alt_queries[zone id]),
    "room" = the room floor, None = back to the plan / the guess from the zone name.
    columns / floor_areas replace their lists; a floor area's floor may be words too (target
    "floor:<area id>", synonyms in zone_floor_alt_queries[area id]).

    correction: the user asked for this change (not your own adjustment); lighting / lighting_scale / floor /
    walls are remembered per place and become defaults after 2+ scenes."""
    from agentic_sim_world_gen.scene.spec import Room
    from agentic_sim_world_gen.scene.walls import is_per_wall

    _check_room_size(changes)
    s = core.load(scene)
    d = core._resolved_path(scene).parent
    found: dict[str, Any] = {}
    alts = {"floor": floor_alt_queries, "walls": walls_alt_queries, "ceiling": ceiling_alt_queries}
    for target in ("floor", "walls", "ceiling"):
        v = changes.get(target)
        if isinstance(v, str) and _is_material_query(v):
            changes[target], found[target] = _material_query(d, target, v, alts[target])  # None keeps the surface
    if is_per_wall(walls := changes.get("walls")):  # words for one wall: searched as target "walls:<wall>"
        old = s.spec.room.model_dump()["walls"]
        walls = dict(walls)
        for k, v in list(walls.items()):
            if isinstance(v, str) and _is_material_query(v):
                got, found[f"walls:{k}"] = _material_query(d, f"walls:{k}", v, walls_alt_queries)
                if got is None:  # nothing matches: keep that wall as it was
                    walls.pop(k)
                    if is_per_wall(old) and k in old:
                        walls[k] = old[k]
                else:
                    walls[k] = got
        changes["walls"] = walls
    data = s.spec.room.model_dump()
    if (zf := changes.get("zone_floors")) is not None:
        merged = dict(data.get("zone_floors") or {})
        for zid, v in zf.items():
            target = f"floor:{zid}"
            if isinstance(v, str) and v != "room" and _is_material_query(v):
                v, found[target] = _material_query(d, target, v, (zone_floor_alt_queries or {}).get(zid))
                if v is None:  # nothing matched: keep the zone's floor
                    continue
            if v is None:
                merged.pop(zid, None)
            else:
                merged[zid] = v
        changes["zone_floors"] = merged
    if (fa := changes.get("floor_areas")) is not None:  # floor areas: words search target "floor:<area id>"
        fa = [a.model_dump(exclude_none=True) if hasattr(a, "model_dump") else dict(a) for a in fa]
        old_fa = {a["id"]: a for a in data.get("floor_areas") or []}
        for a in fa:
            v = a.get("floor")
            if isinstance(v, str) and _is_material_query(v):
                a["floor"], found[f"floor:{a['id']}"] = _material_query(
                    d, f"floor:{a['id']}", v, (zone_floor_alt_queries or {}).get(a["id"]))
                if a["floor"] is None:  # nothing matched: keep its floor (or drop the words)
                    a["floor"] = (old_fa.get(a["id"]) or {}).get("floor")
                    if a["floor"] is None and a.get("color") is None:
                        a["floor"] = data.get("floor")
        changes["floor_areas"] = fa
    if changes.get("plan_file"):
        data.pop("plan", None)
        data["openings"] = []
    data.update({k: v for k, v in changes.items() if v is not None})
    if changes.get("fixtures") is not None:  # chosen now: no longer the place's default; false stays off
        data["fixtures_from"] = None
    if changes.get("plan_file") and data.get("zone_floors"):  # keep the overrides of zones the new plan still has
        new = Room.model_validate({**data, "zone_floors": {}})
        zones = {z.id for z in new.plan.zones} if new.plan else set()
        data["zone_floors"] = {k: v for k, v in data["zone_floors"].items() if k in zones}
    before = s.spec.room.model_dump(mode="json")
    s.spec.room = Room.model_validate(data)
    zones_gone = drop_unknown_zones(s.spec)  # another plan / no site: the zones it lacks are cleared
    from agentic_sim_world_gen.preferences import ROOM_ITEMS as PREF_ITEMS
    from agentic_sim_world_gen.preferences import room_target
    from agentic_sim_world_gen.preview.changes import ROOM_FIELDS_JA

    after = s.spec.room.model_dump(mode="json")
    if before["place"] != after["place"] or bool(before["ceiling"]) != bool(after["ceiling"]):
        _mutate._default_fixtures(s, start=True)  # the place's fixtures, unless they were chosen
    for item in PREF_ITEMS:
        if changes.get(item) is not None:
            _mutate._learn(correction, item, room_target(s.spec.room.place), d, before[item], after[item])

    what = "・".join(ROOM_FIELDS_JA.get(k, k) for k, v in changes.items() if v is not None)
    msg = f"部屋を変更（{what}）" if what else "部屋の素材を検索（該当なし）"
    mood_off = s.spec.mood is not None and any(before[k] != after[k] for k in _read.MOOD_FIELDS)
    if mood_off:  # the look is no longer the mood's: the room keeps the new values, the mood is dropped
        s.spec.mood = None
        s.spec.assumptions = [a for a in s.spec.assumptions if not (a.item == "雰囲気" and (a.basis or "").startswith(_read.MOOD_BASIS))]
        msg += "。雰囲気の選択を外した"
    # The decor depends on the place too: a shop's kind says what its shelves hold
    if changes.get("density") is not None or (s.spec.room.density and any(
            before[k] != after[k] for k in ("place", "goods", "goods_words"))):
        msg += "。" + _mutate._apply_density(s)
    if zones_gone:
        msg += f"。無くなったゾーンの指定を外した（{'、'.join(zones_gone)}）"
    out = core._save(s, d, msg)
    if found:
        out["surface_candidates"] = found
    return out


SURFACES_FILE = "surfaces.json"  # the last floor / walls / ceiling material search per target (candidates, selected)


SURFACE_JA = {"floor": "床", "walls": "壁", "ceiling": "天井"}


def _surface_ja(target: str) -> str:
    """床 / 壁 / 天井; 「北の壁」for one wall "walls:N"; 床（<zone>）for a zone floor "floor:<zone id>"."""
    from agentic_sim_world_gen.scene.walls import RECT_ALIASES, WALL_JA

    base, _, sub = target.partition(":")
    if base == "walls" and sub:
        return f"{WALL_JA.get(RECT_ALIASES.get(sub.lower(), ''), sub)}の壁"
    return SURFACE_JA.get(base, base) + (f"（{sub}）" if sub else "")


def _is_material_query(v: str) -> bool:
    from agentic_sim_world_gen.scene.looks import SURFACES

    return v not in SURFACES


def _surfaces(d: Path) -> dict[str, Any]:
    try:
        return json.loads((d / SURFACES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_surfaces(d: Path, allc: dict[str, Any]) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / SURFACES_FILE).write_text(json.dumps(allc, ensure_ascii=False, indent=1), encoding="utf-8")


def _material_query(d: Path, target: str, query: str, alt_queries: list[str] | None) -> tuple[dict | None, dict]:
    """Search the bundled MDL materials and the CC0 PBR ones (ambientCG / Poly Haven) for a floor / walls
    look; record the candidates in surfaces.json. The first candidate that can be applied is: a PBR material
    downloads its maps once (offline and not cached yet -> the next candidate, noted in `skipped`)."""
    from agentic_sim_world_gen import materials, pbr

    if query.startswith(("mdl:", "pbr:")):
        r = materials.by_id(query[4:])
        if r is None:
            raise KeyError(f"unknown material id '{query[4:]}' (ids come from surface_candidates)")
        cands = [r]
    else:
        cands = materials.search(query, alt_queries, target.partition(":")[0], recs=materials.all_records())
    info: dict[str, Any] = {"query": query, "alt_queries": alt_queries or [],
                            "candidates": [materials.short(r, i) for i, r in enumerate(cands)], "selected": None}
    surf, skipped = None, []
    for i, r in enumerate(cands):
        try:
            surf = materials.surface(r)
        except pbr.FetchError as e:
            skipped.append({"index": i, "id": r["id"], "error": str(e)})
            continue
        info["selected"] = i
        break
    if skipped:
        info["skipped"] = skipped
    if not cands:
        info["note"] = "no material matches; the surface was left as it was (try other words or a preset)"
    elif surf is None:
        info["note"] = "the PBR textures could not be downloaded (offline?); the surface was left as it was"
    elif all(c.get("match", {}).get("weak") for c in cands):
        info["substitute"] = True
        info["note"] = "every candidate is only a weak match (a substitute): check the thumbnails and tell the user"
    allc = _surfaces(d)
    allc[target] = info
    _write_surfaces(d, allc)
    return surf, info


def surface_thumbnails(scene: str | Path, target: str, timeout_s: float = 20) -> list[tuple[dict[str, Any], bytes | None]]:
    """(short summary, PNG bytes or None) for the MDL candidates of the last floor / walls search."""
    import requests

    from agentic_sim_world_gen import materials

    d = core._resolved_path(scene).parent
    info = _surfaces(d).get(target)
    if not info:
        raise KeyError(f"no material search for '{target}' yet: set_room({target}='<words>') first")
    core._event(scene, f"{_surface_ja(target)}の素材の候補 {len(info['candidates'])} 件をサムネイルで確認中")
    out = []
    for c in info["candidates"]:
        r = materials.by_id(c["id"])
        img = None
        if r is not None and (u := materials.thumb_url(r)):
            try:
                if u.startswith(("http://", "https://")):
                    resp = requests.get(u, headers=UA, timeout=timeout_s)
                    img = resp.content if resp.ok else None
                else:
                    img = Path(u.removeprefix("file://")).read_bytes()
            except (requests.RequestException, OSError):
                pass
        out.append((c, _read._shrink(img, _read.THUMB_PX)))
    return out


def select_surface(scene: str | Path, target: str, index: int) -> dict[str, Any]:
    """Apply candidate `index` of the last floor / walls material search."""
    from agentic_sim_world_gen import materials
    from agentic_sim_world_gen.scene.spec import Room

    d = core._resolved_path(scene).parent
    allc = _surfaces(d)
    info = allc.get(target)
    if not info:
        raise KeyError(f"no material search for '{target}' yet: set_room({target}='<words>') first")
    if not 0 <= index < len(info["candidates"]):
        raise IndexError(f"'{target}' has {len(info['candidates'])} material candidates; index {index} is out of range")
    c = info["candidates"][index]
    r = materials.by_id(c["id"])
    if r is None:
        raise KeyError(f"material '{c['id']}' is not in the index")
    surf = materials.surface(r)  # a CC0 PBR material downloads its maps here (once)
    s = core.load(scene)
    data = s.spec.room.model_dump()
    base, _, sub = target.partition(":")
    if base == "walls" and sub:  # one wall of a per-wall map
        from agentic_sim_world_gen.scene.walls import is_per_wall

        walls = data["walls"] if is_per_wall(data["walls"]) else {"*": data["walls"]}
        data["walls"] = {**walls, sub: surf}
    elif sub and any(a["id"] == sub for a in data.get("floor_areas") or []):  # a floor area
        data["floor_areas"] = [{**a, "floor": surf} if a["id"] == sub else a for a in data["floor_areas"]]
    elif sub:  # a zone floor
        data["zone_floors"] = {**(data.get("zone_floors") or {}), sub: surf}
    else:
        data[target] = surf
    s.spec.room = Room.model_validate(data)
    info["selected"] = index
    _write_surfaces(d, allc)
    label = _surface_ja(target)
    return core._save(s, d, f"{label}の素材：候補 [{index}] {c.get('title') or c['name']} に変更")


def research_object(
    scene: str | Path,
    object_id: str,
    query: str | None = None,
    min_size: tuple[float, float, float] | None = None,
    max_size: tuple[float, float, float] | None = None,
    candidates: int = core.DEFAULT_CANDIDATES,
    alt_queries: list[str] | None = None,
    select: bool | None = None,
) -> dict[str, Any]:
    """Search again for one object with a new query, synonyms and/or size bounds.

    select: True picks the new top candidate, False keeps the current asset (it stays in the list),
    None (default) picks the top only when it matches; when every new candidate is a substitute the
    current asset is kept, so the scene does not change before the user chooses.
    """
    from agentic_sim_world_gen.assets.rerank import score

    s = core.load(scene)
    p = core._placement(s, object_id)
    o = s.obj(object_id)
    current = p.candidates[p.selected] if p.candidates else None
    if query:
        o.query = query
    if alt_queries is not None:
        o.alt_queries = list(alt_queries)
    if min_size is not None:
        o.min_size = tuple(min_size)
    if max_size is not None:
        o.max_size = tuple(max_size)
    fresh = core._placement_for(o, candidates, s.spec.room.place, s.spec.room.height)
    # a curtain agentic-sim-world-gen builds keeps its style and color, and is sized to its window again
    _fit_generic_curtain(s.spec.room, o, fresh,
                         like=current["uri"] if current and generic_curtain.is_generic(current) else None)
    keep = current is not None and (select is False or (select is None and fresh.substitute))
    p.candidates, p.size_misses, p.selected = fresh.candidates, fresh.size_misses, fresh.selected  # light stock kept
    if keep:
        uris = [c.get("uri") for c in p.candidates]
        if current.get("uri") in uris:
            p.selected = uris.index(current["uri"])
        else:  # not found by the new search: keep it at the end, scored against the new query
            m = score(record_from_dict(current), o.query, o.alt_queries)
            p.candidates.append({**current, "match": {"score": m.score, "matched": m.matched, "weak": m.weak}})
            p.selected = len(p.candidates) - 1
    event = f"{core._name(s, object_id)} を再検索（“{o.query}”）" + ("、今のアセットのまま" if keep else "")
    swapped = (current or {}).get("uri") != (p.candidates[p.selected].get("uri") if p.candidates else None)
    st = core._save(s, core._resolved_path(scene).parent, event, object_id, decor_for={object_id} if swapped else None)
    st["research"] = {"object_id": object_id, "kept_current": keep,
                      "selected": p.candidates[p.selected].get("name") if p.candidates else None}
    sub = next((x.get("substitute") or {} for x in st["objects"] if x["id"] == object_id), {})
    if sub.get("not_in_catalog"):  # stop re-searching, ask the user
        st["research"]["not_in_catalog"] = sub["hint"]
    return st


def add_object(scene: str | Path, obj: ObjectSpec | dict[str, Any], candidates: int = core.DEFAULT_CANDIDATES) -> dict[str, Any]:
    return add_objects(scene, [obj], candidates)


def add_objects(scene: str | Path, objs: list[ObjectSpec | dict[str, Any]],
                candidates: int = core.DEFAULT_CANDIDATES) -> dict[str, Any]:
    """Add several objects in one save (one call instead of one per object). All or none: a bad or
    duplicate id adds nothing."""
    s = core.load(scene)
    new = [o if isinstance(o, ObjectSpec) else ObjectSpec.model_validate(o) for o in objs]
    if not new:
        raise ValueError("no objects to add")
    have = {p.object_id for p in s.placements}
    for o in new:
        if o.id in have:
            raise ValueError(f"object id '{o.id}' already exists")
        have.add(o.id)
    with core._searching(new, candidates):
        for o in new:
            s.spec.objects.append(o)
            s.placements.append(pl := core._placement_for(o, candidates, s.spec.room.place, s.spec.room.height))
            _fit_generic_curtain(s.spec.room, o, pl)
    event = f"{new[0].label or new[0].id} を追加" if len(new) == 1 else \
        f"{len(new)} 点を追加（{'、'.join(o.label or o.id for o in new[:5])}{' ほか' if len(new) > 5 else ''}）"
    st = core._save(s, core._resolved_path(scene).parent, event, new[0].id, decor_for={o.id for o in new})
    st["added"] = [o.id for o in new]
    return st


SHOP_WINDOW_W = 1.8  # a shop's window this wide is its storefront: a wide FIX window or a shop-front sash


BLIND_PLACES = {"office", "school", "lab", "hospital"}  # covers="auto" hangs blinds


FIXED_WINDOW_PLACES = {"office", "shop", "cafe", "restaurant", "factory", "plant_factory", "warehouse", "datacenter"}


def window_query(op, wall_h: float, place: str | None) -> tuple[str, list[str]]:
    """Search words for a window asset that fits this opening (its shape, then the kind of place)."""
    sill, top = op.resolved(wall_h)
    h = top - sill
    if (place == "shop" or place in STORE_PLACES) and op.width >= SHOP_WINDOW_W:  # a storefront
        return "shop window", ["storefront window", "fixed window", "picture window", "window"]
    if sill <= 0.05 and h >= 1.8:
        return "floor-length sliding window", ["patio window", "sliding window"]
    if op.width <= 0.8 and h <= 0.8:
        return "small frosted window", ["bathroom window", "small window"]
    if op.width <= 0.5:
        return "casement window", ["narrow window"]
    if place in FIXED_WINDOW_PLACES or place in STORE_PLACES:
        return "fixed window", ["picture window", "window"]
    return "sliding window", ["waist window", "window"]


def _window_size(op, wall_h: float) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """min_size / max_size of a window asset that stretches to this opening within FIT_RANGE."""
    from agentic_sim_world_gen.layout.solver import FIT_RANGE

    lo, hi = FIT_RANGE
    sill, top = op.resolved(wall_h)
    h = top - sill
    return (round(op.width / hi, 3), 0.0, round(h / hi, 3)), (round(op.width / lo, 3), 0.6, round(h / lo, 3))


def _cover_size(op, wall_h: float) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """min_size / max_size of a curtain / blind over this window: wide enough after stretching, as tall as
    the window at least and no taller than the wall."""
    from agentic_sim_world_gen.layout.solver import COVER_FIT, COVER_WIDER

    lo, hi = COVER_FIT
    sill, top = op.resolved(wall_h)
    w = op.width + COVER_WIDER
    return (round(w / hi, 3), 0.0, round((top - sill) * 0.9, 3)), (round(w / lo, 3), 0.6, round(wall_h, 3))


def cover_query(op, wall_h: float, kind: str) -> tuple[str, list[str]] | None:
    """Search words for a curtain / blind over this window (None for small windows: bathroom, toilet)."""
    sill, top = op.resolved(wall_h)
    if op.width <= 0.8 and top - sill <= 0.8:
        return None
    if kind == "blind":
        return "roller blind", ["window blind", "blinds", "window shade"]  # not "screen": a display
    if sill <= 0.05:
        return "floor-length curtain", ["curtain", "curtains"]
    return "waist window curtain", ["curtain", "curtains"]


def fill_windows(scene: str | Path, covers: str | None = "auto", candidates: int = core.DEFAULT_CANDIDATES,
                 curtain_style: str = "open", curtain_color: str | None = None) -> dict[str, Any]:
    """Put a window asset in every window opening that has none (win_<opening>, stretched to fit), and a
    curtain or blind over it (curtain_<opening> / blind_<opening>). covers: "auto" (curtains at home, blinds
    in offices, schools, labs and hospitals, none elsewhere), "curtain", "blind" or None. Small windows
    (<= 0.8 x 0.8 m: bathroom, toilet) get no cover."""
    from agentic_sim_world_gen.layout.room import RoomGeometry

    if covers not in ("auto", "curtain", "blind", None):
        raise ValueError(f"covers must be auto, curtain, blind or None, not {covers!r}")
    # no curtain asset fits (SimReady Central has hospital cubicle curtains and blinds): pleated fabric is built in
    # compose, in this style and color
    generic_curtain.check_style(curtain_style, curtain_color)
    s = core.load(scene)
    place = s.spec.room.place
    kind = ("curtain" if place in (None, "home") else "blind" if place in BLIND_PLACES else None) \
        if covers == "auto" else covers
    have_win = {o.opening for o in s.spec.objects if o.opening}
    have_cover = {o.covers for o in s.spec.objects if o.covers}
    ids = {o.id for o in s.spec.objects}
    added: list[str] = []
    not_found: list[dict[str, Any]] = []
    generated: list[str] = []
    for w in RoomGeometry(s.spec.room).walls:
        for op in w.openings:
            if op.kind != "window":
                continue
            new = []
            if op.id not in have_win:
                q, alt = window_query(op, w.height, place)
                lo, hi = _window_size(op, w.height)
                new.append(ObjectSpec(id=f"win_{op.id}", query=q, alt_queries=alt, opening=op.id, label=f"窓 {op.id}",
                                      min_size=lo, max_size=hi))
            cq = cover_query(op, w.height, kind) if kind else None
            if cq and op.id not in have_cover:
                lo, hi = _cover_size(op, w.height)
                new.append(ObjectSpec(id=f"{kind}_{op.id}", query=cq[0], alt_queries=cq[1], covers=op.id,
                                      min_size=lo, max_size=hi,
                                      label=f"{'カーテン' if kind == 'curtain' else 'ブラインド'} {op.id}"))
            for o in new:
                if o.id in ids:
                    continue
                pl = core._placement_for(o, candidates, place, s.spec.room.height)
                if _fit_generic_curtain(s.spec.room, o, pl, curtain_style, curtain_color):
                    generated.append(o.id)
                if why := _unfit_window_asset(pl):  # a car door for a window, a fence for a curtain
                    nearest = pl.candidates[0]["name"] if pl.candidates else None
                    not_found.append({"id": o.id, "query": o.query, "nearest": nearest, "why": why, "opening": op.id})
                    continue
                s.spec.objects.append(o)
                s.placements.append(pl)
                added.append(o.id)
    event = f"窓 {len(added)} 点を追加" if added else "窓はすべて埋まっている"
    if not_found:
        event = (f"窓 {len(added)} 点を追加、" if added else "") + f"{len(not_found)} 点は合うアセットが無い（窓は汎用の枠とガラス）"
    if generated:
        event += f"（カーテン{len(generated)}点は合うアセットが無く、ひだのある布を作った）"
    st = core._save(s, core._resolved_path(scene).parent, event, added[0] if added else None, windows_missing=not_found)
    st["added"] = added
    ignored = [i for i in added if i.startswith(("curtain_", "blind_")) and i not in generated]
    if ignored and (curtain_style != "open" or curtain_color):
        st["curtain_style_ignored"] = (f"{', '.join(ignored)}: a curtain / blind asset was found, so curtain_style / "
                                       "curtain_color (only for the curtain agentic-sim-world-gen builds) were not "
                                       "used")
    if generated:
        st["generated"] = generated
        st["generated_hint"] = ("no curtain asset fits these windows, so they got a plain pleated curtain built in "
                                f"compose (source 'generic', style {curtain_style}): tell the user it is generated. "
                                "Another style or color (from a photo): remove_object them and fill_windows again "
                                "with curtain_style / curtain_color")
    if not_found:
        st["not_found"] = [{k: v for k, v in w.items() if k != "opening"} for w in not_found]
        st["not_found_hint"] = ("no window / curtain asset fits these openings in the asset sources (the nearest is "
                                "another kind of thing): a window gets a plain aluminium frame and glass, a curtain "
                                "is left out: tell the user. A local:<dir> source with window assets can fill them "
                                "(fill_windows again)")
    return st


def _generic_curtain_size(op, wall_h: float, room_h: float) -> tuple[float, float]:
    """Width and height of the pleated curtain built over this window: the cover's width, and from its rail
    above the window head down to below the sill (or to the floor)."""
    from agentic_sim_world_gen.layout.solver import COVER_RISE, COVER_WIDER

    sill, top = op.resolved(wall_h)
    return round(op.width + COVER_WIDER, 3), generic_curtain.drop(sill, top, room_h, COVER_RISE)[1]


def _fit_generic_curtain(room, o: ObjectSpec, p: Placement, style: str | None = None, color: str | None = None,
                         like: str | None = None) -> bool:
    """Size the curtain agentic-sim-world-gen builds among p's candidates to the window o covers (its width and
    drop are in the uri, so the solver's fit_scale stays about 1 and the rail stays round), in `style` / `color`,
    else those of `like` (the uri it had before research_object), else its own. A window too big to build one for
    loses it. True when it is the first candidate."""
    idx = [i for i, c in enumerate(p.candidates) if generic_curtain.is_generic(c)]
    if not idx or o.covers is None:
        return False
    from agentic_sim_world_gen.layout.room import RoomGeometry

    at = next(((op, w) for w in RoomGeometry(room).walls for op in w.openings if op.id == o.covers), None)
    if at is None:
        return idx[0] == 0
    size = _generic_curtain_size(at[0], at[1].height, room.height)
    if not generic_curtain.fits_size(*size):
        p.candidates = [c for i, c in enumerate(p.candidates) if i not in idx]
        return False
    for i in idx:
        st0, col0 = generic_curtain.style_of(like or p.candidates[i]["uri"])
        p.candidates[i] = generic_curtain.candidate(*size, style or st0, color or col0)
    return idx[0] == 0


def _unfit_window_asset(p: Placement) -> str | None:
    """Why the first candidate of a window / curtain is no window / curtain at all (None if it is one): no
    candidate, only weak matches (a fence for a curtain) or an asset made for another line of work (a car door
    tagged 'window')."""
    if not p.candidates:
        return "no candidate"
    m = p.candidates[0].get("match") or {}
    if m.get("weak"):
        return "weak match: " + (p.candidates[0].get("caption") or p.candidates[0]["name"])
    if m.get("off_place"):
        return f"made for {m['off_place']}: " + (p.candidates[0].get("caption") or p.candidates[0]["name"])
    c = p.candidates[0]
    # a wall display matched "screen" in its tags for a blind (SimReady gives it no class, its caption says
    # "flat-panel display"). Only a class / caption / name that names another kind and no window / cover word:
    # third-party windows with a generic class ("environment", "facade", "door") stay.
    what = f"{c.get('class') or ''} {c.get('caption') or ''} {c['name']}".lower()
    if (other := _OTHER_KIND.search(what)) and not _WINDOW_WORDS.search(what):
        return f"another kind ({other.group(0)}): " + (c.get("caption") or c["name"])
    return None


_WINDOW_WORDS = re.compile(r"window|curtain|drape|blind|shade|shutter|sash|glaz|storefront|shop.?front")


_OTHER_KIND = re.compile(r"display|monitor|television|\btv\b|computer|projector|whiteboard|blackboard|poster|"
                         r"painting|mirror|fence|vehicle|\bcar\b|truck|signage")


def remove_object(scene: str | Path, object_id: str | list[str], no_asset: bool = False) -> dict[str, Any]:
    """Remove one object or several (a list, one save). Decor resting on / beside a removed object goes too.
    no_asset=True: taken out because the sources have nothing fitting (the user chose やめる): the objects stay
    in the record of missing assets (`removed`) instead of dropping out with them."""
    s = core.load(scene)
    ids = [object_id] if isinstance(object_id, str) else list(dict.fromkeys(object_id))
    if not ids:
        raise ValueError("no objects to remove")
    for i in ids:
        core._placement(s, i)
    gone_rows = [_missing_row(s, i, "removed") for i in ids] if no_asset else []
    gone = set(ids)
    while True:  # decor resting on / beside a removed object goes with it
        more = {o.id for o in s.spec.objects if o.decor and o.id not in gone and gone & core._refs(o)}
        if not more:
            break
        gone |= more
    _mutate._drop(s, gone)
    extra = f"（小物 {len(gone) - len(ids)} 点も）" if len(gone) > len(ids) else ""
    what = ids[0] if len(ids) == 1 else f"{len(ids)} 点（{'、'.join(ids[:5])}{' ほか' if len(ids) > 5 else ''}）"
    st = core._save(s, core._resolved_path(scene).parent, f"{what} を削除{extra}")
    st["removed"] = sorted(gone)
    if gone_rows and missing.add(core._resolved_path(scene).parent, s, gone_rows):
        st["missing_recorded"] = [r["query"] for r in gone_rows]
    return st


def _missing_row(s: ResolvedScene, object_id: str, why: str) -> dict[str, Any]:
    o = s.obj(object_id)
    p = next((p for p in s.placements if p.object_id == object_id), None)
    row: dict[str, Any] = {"why": why, "query": o.query, "id": o.id}
    if o.alt_queries:
        row["alt"] = list(o.alt_queries)
    if o.label:
        row["label"] = o.label
    if p is not None and p.asset is not None:
        row["used"] = p.asset.name
    return row


def note_missing(scene: str | Path, query: str, note: str | None = None, object_id: str | None = None,
                 alt_queries: list[str] | None = None) -> dict[str, Any]:
    """Record an asset the sources lacked that no other record keeps: the object is placed with an asset
    of the right kind but the wrong color / shape / size (「オレンジの椅子が無く灰色」), or it was never added.
    query: what would have fit, in English ("orange office chair"); note: why, in a few words."""
    s = core.load(scene)
    if object_id is not None:
        row = _missing_row(s, object_id, "noted")
        row["query"] = query
    else:
        row = {"why": "noted", "query": query}
    if alt_queries:
        row["alt"] = list(alt_queries)
    if note:
        row["note"] = note
    if not query.strip():
        raise ValueError("query is empty")
    ok = missing.add(core._resolved_path(scene).parent, s, [row])
    return {"recorded": row if ok else None,
            "hint": None if ok else "not recorded: AGENTIC_SIM_WORLD_GEN_MISSING=0 or the cache folder is not writable"}


def recheck_missing() -> dict[str, Any]:
    """Search every query in the record of missing assets again with the sources of now; a query with a good
    (not weak) match moves to `found` in `agentic-sim-world-gen missing`. Run it after assets were added to a source."""
    def find(query: str, alts: list[str]) -> dict[str, Any] | None:
        o = ObjectSpec(id="q", query=query, alt_queries=alts)
        for c in core._find_candidates(o, 8):
            if not (c.get("match") or {}).get("weak") and c.get("source") != "generic":
                return c
        return None

    return {**missing.recheck(find), "sources": getattr(core.get_provider(), "name", None)}


def duplicate_object(scene: str | Path, object_id: str) -> dict[str, Any]:
    """One more of an object, with the same asset, beside it (the preview's 「複製」). The copy stands free
    (no layout), a step of its own size away where it adds no layout issue when there is such a spot; move it
    from there. Not for arrays, shelf stock, door / window assets and curtains."""
    import copy

    s = core.load(scene)
    p = core._placement(s, object_id)
    o = s.obj(object_id)
    if o.array is not None or o.fill is not None or o.opening is not None or o.covers is not None:
        raise ValueError(f"'{object_id}' is an array, shelf stock or a door / window asset: add_object instead")
    if o.position is None:
        raise ValueError(f"'{object_id}' has no position yet")
    have = {x.id for x in s.spec.objects}
    base = re.sub(r"_\d+$", "", o.id)
    n = 2
    while f"{base}_{n}" in have:
        n += 1
    new = o.model_copy(deep=True, update={"id": f"{base}_{n}", "layout": None, "placed_by_user": True})
    s.spec.objects.append(new)
    s.placements.append(Placement(object_id=new.id, selected=p.selected, candidates=copy.deepcopy(p.candidates),
                                  size_misses=copy.deepcopy(p.size_misses)))
    w, dd, _ = p.asset.size_m if p.asset else (0.5, 0.5, 0.0)
    step = max(w, dd) + 0.1
    x, y = o.position
    room = s.spec.room
    spots = [(x + step, y), (x - step, y), (x, y + step), (x, y - step)]
    inside = [q for q in spots if 0 <= q[0] <= room.width and 0 <= q[1] <= room.depth] or [(x + 0.3, y + 0.3)]
    mine = lambda i: new.id in i.objects
    new.position = inside[0]
    for q in inside:
        new.position = q
        solve(s)
        if not any(mine(i) for i in check(s)):
            break
    else:
        new.position = inside[0]
    st = core._save(s, core._resolved_path(scene).parent, f"{core._name(s, object_id)} を複製", new.id, touched={new.id})
    st["added"] = [new.id]
    return st
