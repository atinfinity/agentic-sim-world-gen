"""service: the read part (moved from service/__init__.py). Names defined in service/__init__.py are read through `core`
at call time, so `monkeypatch.setattr(service, ...)` reaches them; names of another submodule through that module
(`_photos.<name>`: `core.<name>` is the re-exported copy, which a patch of the module does not change). Names defined
here, and what this module imports (`solve`, `check`, ...), are looked up here: patch `service.read` for those."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.assets.generic import is_rug
from agentic_sim_world_gen.assets.record import wants_box_collider, wants_mesh_collider
from agentic_sim_world_gen.scene.spec import (
    Assumption,
    LayoutOption,
    ObjectSpec,
    Placement,
    ResolvedScene,
    SdgSpec,
    record_from_dict,
)
from agentic_sim_world_gen.service import fixes as _fixes
from agentic_sim_world_gen.service import isaac as _isaac
from agentic_sim_world_gen.service import mutate as _mutate
from agentic_sim_world_gen.service import photos as _photos

# --- read -------------------------------------------------------------------


def search_assets(
    query: str,
    limit: int = 8,
    min_size: tuple[float, float, float] | None = None,
    max_size: tuple[float, float, float] | None = None,
    alt_queries: list[str] | None = None,
) -> list[dict[str, Any]]:
    o = ObjectSpec(id="q", query=query, alt_queries=alt_queries or [], min_size=min_size, max_size=max_size)
    found = core._find_candidates(o, limit)
    for c in found:  # select_asset(uri=) takes these too
        _SEARCHED.pop(c.get("uri"), None)
        _SEARCHED[c.get("uri")] = c
    while len(_SEARCHED) > SEARCHED_MAX:
        _SEARCHED.pop(next(iter(_SEARCHED)))
    return [{**record_from_dict(c).summary(), "match": c.get("match")} for c in found]


# The assets search_assets returned in this process, by uri (newest last), for select_asset(uri=).
_SEARCHED: dict[str, dict[str, Any]] = {}


SEARCHED_MAX = 500


def _room_view(room) -> dict[str, Any]:
    """Room for status(): the plan itself is replaced by a summary (wall ids, faces, zones)."""
    from agentic_sim_world_gen.layout.room import RoomGeometry

    d = room.model_dump(exclude={"plan", "openings"})
    if room.plan is not None or room.openings or room.site is not None:
        d["layout"] = RoomGeometry(room).summary()
    return d


def _facing_view(o, p) -> dict[str, Any]:
    """World facing of the selected asset's front, and where that front is in the asset's own frame
    (so a raw yaw_deg can be read: facing = yaw_deg + asset_front_deg)."""
    a = p.asset
    if a is None:
        return {}
    from agentic_sim_world_gen.layout.frame import facing_of, front_local_deg, norm_deg

    return {"facing_deg": round(norm_deg(facing_of(a, o)), 1), "asset_front_deg": round(front_local_deg(a, o), 1)}


NOT_IN_CATALOG_CHOICES = ["代用（近いものを使う）", "手持ちの USD（local: フォルダ）", "やめる（置かない）"]


def kind_availability(queries: list[str]) -> dict[str, Any] | None:
    """How many assets of the queries' kind each source has: the kind table for SimReady Central,
    the records themselves for the Isaac index and local: folders. None when no source can tell."""
    from agentic_sim_world_gen.assets import generic, kinds

    try:
        out = kinds.availability(queries, core.get_provider())
    except Exception as e:  # the table is a hint; never break a status over it
        core.log.warning("kind availability failed: %s", e)
        out = None
    if (board := generic.kind_of(queries[0] if queries else None, queries[1:])) is not None \
            and (board == "rug" or not generic.wants_standing(queries[0])):  # "floor rug" is still a rug
        out = {**(out or {"kind": board, "counts": {}, "absent": True}), "generic": board,
               "generic_hint": generic.hint(board)}
        if local := sum(n for s, n in (out.get("counts") or {}).items() if s.startswith("local:") and n):
            # a real one in a local: folder comes first; the built one is the fallback
            out["generic_hint"] = (f"a local: folder has {local} {board} asset(s): use one of them (the search ranks "
                                   f"them first); the plain {board} built in compose is only the fallback")
    return out


def _substitute_view(o: ObjectSpec, p: Placement) -> dict[str, Any]:
    """Every candidate is weak. When the kind table also has none of this kind, say so on the first result so the
    caller asks the user once (substitute / own USD / drop it) instead of searching again with more synonyms."""
    out: dict[str, Any] = {"sources": getattr(core.get_provider(), "name", None)}
    if left := core.sources_view().get("left_out"):
        out["left_out_sources"] = left  # a default source not searched may have the real thing
    cat = kind_availability([o.query, *o.alt_queries])
    if cat and cat["absent"]:
        built = (cat.get("table") or {}).get("built")
        out["hint"] = (f"not in the catalog: no searched source has a '{cat['kind']}' at all (kind table"
                       f"{f' built {built}' if built else ''}; the Isaac index and local: folders checked in full). "
                       "Do not search again with other synonyms. Ask the user once which of `choices` they want: "
                       "the closest substitute (pick it with view_candidates and call it 代用), their own USD (add "
                       "local:<dir> to AGENTIC_SIM_WORLD_GEN_SOURCES, then research_object), or drop the object (remove_object).")
        out["not_in_catalog"] = True
        out["choices"] = NOT_IN_CATALOG_CHOICES
    elif cat and any(cat["counts"].values()):
        out["hint"] = ("no candidate names this kind, but the sources do have some ("
                       + ", ".join(f"{s} {n}" for s, n in cat["counts"].items() if n) + " assets match "
                       f"'{cat['kind']}'): check size_misses and widen min_size/max_size, or research_object once with "
                       "the plain kind word; if that still finds none, use the closest and call it 代用.")
    else:
        out["hint"] = ("no asset in the searched sources is this kind of object; every candidate is a substitute. "
                       "Try other synonyms with research_object, else pick the closest with view_candidates and tell "
                       "the user it is a substitute (代用). A local: folder (AGENTIC_SIM_WORLD_GEN_SOURCES) can add the real thing.")
    if cat:
        out["catalog"] = cat
    return out


def status(scene: str | Path) -> dict[str, Any]:
    path = core._resolved_path(scene)
    s = ResolvedScene.load(path)
    objects = []
    for p in s.placements:
        o = s.obj(p.object_id)
        objects.append(
            {
                "id": o.id,
                "label": o.label,
                "query": o.query,
                "position": o.position,
                "yaw_deg": o.yaw_deg,
                **_facing_view(o, p),
                "z": o.z,
                "layout": o.layout.model_dump(exclude_defaults=True) if o.layout else None,
                "array": o.array.model_dump() if o.array else None,
                **({"fill": {**o.fill.model_dump(exclude={"slots"}), "count": len(o.fill.slots)}} if o.fill else {}),
                **({"hooks": core._hooks_view(p.asset.hooks)} if p.asset is not None and p.asset.hooks else {}),
                "selected": p.selected if p.candidates else None,
                "candidates": [core._short(c, i) for i, c in enumerate(p.candidates)],
            }
        )
        if o.decor:
            objects[-1]["decor"] = True
        if s.is_fixed(o):  # only when fixed, like decor (#105); a fill target is fixed unless fixed=false
            objects[-1]["fixed"] = True
        if p.asset is not None and wants_box_collider(o.collider, p.asset):
            objects[-1]["collider"] = ("box: the asset has no physics, a static box collider is added" if o.collider == "auto"
                                       else "box (set_collider)")
        elif p.asset is not None and is_rug(p.asset) and o.collider == "box":
            objects[-1]["collider"] = "the rug's real shape and thickness (set_collider box)"
        elif p.asset is not None and wants_mesh_collider(o.collider, p.asset):
            objects[-1]["collider"] = ("box (mesh needs the asset's file on this machine)" if p.asset.uri.startswith(("http://", "https://"))
                                       else "the shape that is seen, or its own colliders if it has any (set_collider mesh)")
        elif o.collider == "none":
            objects[-1]["collider"] = "none (set_collider)"
        if p.asset is not None and p.asset.screens:
            objects[-1]["screens"] = [x["material"] for x in p.asset.screens]
        if o.screen is not None:
            objects[-1]["screen"] = o.screen.model_dump(exclude_none=True)
        if o.tint:
            objects[-1]["tint"] = [t.model_dump(exclude_none=True) for t in o.tint]
        for k in ("opening", "covers", "fit_scale"):
            if getattr(o, k) is not None:
                objects[-1][k] = getattr(o, k)
        if p.substitute:
            objects[-1]["substitute"] = _substitute_view(o, p)
        if p.size_misses:
            # good matches min_size/max_size dropped (off: which limit, by how much); what to do: `substitute`
            objects[-1]["size_misses"] = {"assets": p.size_misses}
    d = path.parent
    usd = d / "scene.usda"
    from agentic_sim_world_gen.inputs import missing_source

    inputs = []
    for i in s.spec.inputs:
        v = i.model_dump(mode="json", exclude_none=True)
        if miss := missing_source(i):
            v["missing"] = miss
        inputs.append(v)
    return {
        "scene_dir": str(d),
        "room": _room_view(s.spec.room),
        **({"inputs": inputs} if inputs else {}),
        **({"sdg": s.spec.sdg.model_dump(mode="json")} if s.spec.sdg else {}),
        "objects": objects,
        "issues": core._issues(s),
        "usability": (u := core._usability(s)),
        **core._usability_hint(u),
        **core._decor_skipped_view(s),
        **core._draw_view(s),
        **core._window_view(s),
        "sources": core.sources_view(),
        **({"taste": t} if (t := core._taste(s, d)) else {}),
        **_fixes._assumption_view(s),
        **_fixes._request_view(s),
        "previews": {"page": str(d / "preview.html"), "candidates": str(d / "candidates.html"),
                     "layout": str(d / "layout.svg")},
        "usd": str(usd) if usd.exists() else None,
        **({"preview_edits": edits, "preview_edits_hint": "the user moved / turned / swapped these on the preview "
            "page since your last step; keep them (do not re-run a layout over them) unless asked"}
           if (edits := core.preview_edits(d)) else {}),
        **({"photo_placement": pp} if (pp := _photos._photo_placement(s, d)) else {}),
        **_isaac._compare_state(s, d),
        **_picture_view(s, d),
        **_feedback_view(s),
        **_mood_view(s),
        **_purpose_view(s, d),
        **_isaac._photo_aisle_view(s),
        **_mutate._notes_view(s),
        **_options_view(d),
        **_isaac._nav_view(d),
        **_isaac._check_view(d),
        **core._source_errors(),
        **_conflicts_view(s),
        **_lang_view(s),
    }


OPTIONS_DIR = "layout_options"  # <scene>/layout_options/{<name>.svg, summary.json} while options are open


def _option_scene(s: ResolvedScene, opt: LayoutOption) -> ResolvedScene:
    c = s.model_copy(deep=True)
    c.spec.layout_options = []
    _apply_option(c, opt)
    return c


def _with_decor(s: ResolvedScene, ids: set[str]) -> set[str]:
    """The ids plus the decor resting on / beside them."""
    gone = set(ids)
    while more := {o.id for o in s.spec.objects if o.decor and o.id not in gone and gone & core._refs(o)}:
        gone |= more
    return gone


def _apply_option(s: ResolvedScene, opt: LayoutOption) -> None:
    """Make the scene the option: its room size (what is placed by position moves in proportion), without
    the objects it leaves out, with its placements."""
    room = s.spec.room
    if opt.room and room.width and room.depth:
        w, dp = opt.room.get("width", room.width), opt.room.get("depth", room.depth)
        fx, fy = w / room.width, dp / room.depth
        for o in s.spec.objects:
            if o.position is not None and o.layout is None:
                o.position = (round(o.position[0] * fx, 3), round(o.position[1] * fy, 3))
        openings = [op.model_copy(update={"offset": round(op.offset * (fx if op.wall.lower()[:1] in "sn" else fy), 3)})
                    for op in room.openings]
        s.spec.room = type(room).model_validate({**room.model_dump(), "width": w, "depth": dp,
                                                 "openings": [op.model_dump() for op in openings]})
    if opt.without:
        _mutate._drop(s, _with_decor(s, {i for i in opt.without if any(o.id == i for o in s.spec.objects)}))
    for oid, patch in opt.objects.items():
        if any(o.id == oid for o in s.spec.objects):
            patch.apply(s.obj(oid))


def _rate_option(c: ResolvedScene) -> dict[str, Any]:
    """What an option leaves to fix: layout issues, usability warnings, request items not met."""
    out: dict[str, Any] = {"issues": len(core._issues(c)), "usability": len(core._usability(c))}
    if c.spec.requirements:
        from agentic_sim_world_gen.layout.request import evaluate, summary

        try:
            out["requirements_unmet"] = summary(evaluate(c))["unmet"]
        except Exception:
            out["requirements_unmet"] = None
    return out


def _best(rated: list[dict[str, Any]]) -> str:
    return min(rated, key=lambda r: (r["issues"], r.get("requirements_unmet") or 0, r["usability"]))["name"]


def _write_options(s: ResolvedScene, d: Path) -> None:
    """Solve each layout option on a copy, rate it and draw its plan; nothing left when there are none."""
    from agentic_sim_world_gen.preview.layout2d import write_svg

    out = d / OPTIONS_DIR
    if not s.spec.layout_options:
        shutil.rmtree(out, ignore_errors=True)
        return
    out.mkdir(exist_ok=True)
    rated = []
    for opt in s.spec.layout_options:
        c = _option_scene(s, opt)
        r = {"name": opt.name, "label": opt.label, **({"note": opt.note} if opt.note else {}), **_rate_option(c)}
        if s.spec.options_axis:
            r |= {"axis": s.spec.options_axis, **_draft_words(c)}
        elif s.spec.contrast and s.spec.contrast.step:
            r |= {"contrast": s.spec.contrast.step.rstrip("+-"), **_draft_words(c)}
        write_svg(c, out / f"{opt.name}.svg")
        rated.append(r)
    # Drafts: on a tie the middle one, not the first (the smallest room)
    best = _best([rated[1], rated[0], *rated[2:]] if s.spec.options_axis else rated)
    for r in rated:
        r["best"] = r["name"] == best and "contrast" not in r  # a contrast is a question, not a recommendation
    keep = {f"{r['name']}.svg" for r in rated} | {"summary.json"}
    for f in out.iterdir():
        if f.name not in keep:
            f.unlink()
    (out / "summary.json").write_text(json.dumps(rated, ensure_ascii=False, indent=1), encoding="utf-8")


def _draft_words(c: ResolvedScene) -> dict[str, Any]:
    """What a draft option is, in numbers: the room and how much stands on its floor."""
    room = c.spec.room
    things = [o for o in c.spec.objects if not o.decor and o.fill is None and o.opening is None]
    out: dict[str, Any] = {"objects": sum(_mutate._units(o) for o in things)}
    if room.width and room.depth:
        out["room"] = f"{room.width:g} × {room.depth:g} m"
    return out


DRAFT_AXES = ("size", "amount", "composition")  # in the order of how much they change the result


AXIS_JA = {"size": "広さ", "amount": "物の量", "composition": "構成", None: "配置"}


DRAFT_BASIS = "叩き台 3 案から選択"


DRAFT_SCALES = (("small", "小さめ", 0.8), ("middle", "中くらい", 1.0), ("large", "大きめ", 1.25))


# words in a recorded assumption's item that say the axis is decided
_AXIS_WORDS = {"size": ("size", "広さ", "寸法", "畳", "面積"),
               "amount": ("amount", "density", "物の量", "密度", "people", "seats", "人数", "席数", "台数", "count", "racks"),
               "composition": ("composition", "構成", "room kind", "meeting", "eat-in", "line", "site", "desk layout")}


def draft_axes(s: ResolvedScene) -> list[dict[str, Any]]:
    """The draft axes with whether the user already decided each: a given assumption row for the room whose
    item names it, a floor plan (the size), or - for the size - the room's size question answered in the request."""
    given = [a.item.strip().lower() for a in s.spec.assumptions if a.given and a.object is None and not a.auto]
    out = []
    for axis in DRAFT_AXES:
        said = next((it for it in given if any(w in it for w in _AXIS_WORDS[axis])), None)
        why = f"given: {said}" if said else None
        if axis == "size" and why is None and (s.spec.room.plan is not None or s.spec.room.outdoor):
            why = "the room comes from a floor plan" if s.spec.room.plan is not None else "an outdoor site"
        out.append({"axis": axis, "label": AXIS_JA[axis], "decided": why})
    return out


def _size_options(s: ResolvedScene) -> list[LayoutOption]:
    """Three room sizes far enough apart to tell: the place's size choices (plan_questions) when three of them
    read as W × D, else the room as it is and 0.8x / 1.25x of each side (0.64x / 1.56x the floor)."""
    from agentic_sim_world_gen.scene.questions import options_for

    room = s.spec.room
    sizes = []
    for text in options_for(room.place, "size"):
        if m := re.search(r"(\d+(?:\.\d+)?)\s*[×x]\s*(\d+(?:\.\d+)?)\s*m", text):
            sizes.append((float(m.group(1)), float(m.group(2))))
    cur = (room.width, room.depth)
    area = lambda wd: wd[0] * wd[1]
    if len(sizes) >= 3 and any(abs(area(z) - area(cur)) < 0.05 * area(cur) for z in sizes):
        sizes = sorted(sizes, key=area)
        i = min(range(len(sizes)), key=lambda k: abs(area(sizes[k]) - area(cur)))
        i = min(max(i, 1), len(sizes) - 2)  # the current one in the middle when it can be
        picked = sizes[i - 1:i + 2]
        if (cur[0] >= cur[1]) != (picked[0][0] >= picked[0][1]):
            picked = [(b, a) for a, b in picked]
    else:
        picked = [(round(cur[0] * k, 1), round(cur[1] * k, 1)) for _, _, k in DRAFT_SCALES]
    return [LayoutOption(name=n, label=f"{ja}（{w:g} × {dp:g} m）", room={"width": w, "depth": dp})
            for (n, ja, _), (w, dp) in zip(DRAFT_SCALES, picked)]


def propose_drafts(scene: str | Path, axis: str | None = None,
                   options: list[LayoutOption | dict[str, Any]] | None = None) -> dict[str, Any]:
    """Three drafts that differ on purpose in ONE thing the user did not say, shown as plans only (no Isaac
    Sim) for the user to pick: axis = size (the room), amount (how much stands in it) or composition (which things).
    axis left out: the first one in that order the user has not decided (`draft_axes`).
    size needs no options: the service makes small / middle / large. amount / composition take 3 options, each
    with `without` (ids left out: the scene holds everything of the fullest option), `objects` (array counts,
    placements) and / or `room`. They are kept as layout options: the preview shows them side by side,
    choose_layout(name) keeps one and records the axis as an assumption (given, 「叩き台 3 案から選択」)."""
    s = core.load(scene)
    axes = draft_axes(s)
    if axis is None:
        axis = next((a["axis"] for a in axes if not a["decided"]), None)
        if axis is None:
            raise ValueError("the user decided the size, the amount and the composition: nothing to offer drafts on")
    if axis not in DRAFT_AXES:
        raise ValueError(f"unknown axis {axis!r}; one of {', '.join(DRAFT_AXES)}")
    if options:
        opts = [o if isinstance(o, LayoutOption) else LayoutOption.model_validate(o) for o in options]
    elif axis == "size":
        if s.spec.room.plan is not None or s.spec.room.outdoor or not (s.spec.room.width and s.spec.room.depth):
            raise ValueError("size drafts need a rectangular room (not a floor plan or an outdoor site): pass another axis")
        opts = _size_options(s)
    else:
        raise ValueError(
            f"axis {axis!r} needs 3 options from you: the scene as it is must hold everything of the fullest one; "
            "each option = {name, label, note, without: [ids it leaves out], objects: {id: {array / layout ...}}}")
    if len(opts) != 3:
        raise ValueError("propose 3 drafts")
    names = [o.name for o in opts]
    if len(set(names)) != len(names) or "best" in names:
        raise ValueError("option names must be unique and not 'best'")
    ids = {o.id for o in s.spec.objects}
    for o in opts:
        if o.room and (s.spec.room.plan is not None or s.spec.room.outdoor):
            raise ValueError("an option's room size needs a rectangular room")
        if bad := [i for i in [*o.without, *o.objects] if i not in ids]:
            raise ValueError(f"option '{o.name}': unknown object(s) {bad}")
    same = lambda a, b: (a.room, sorted(a.without), a.objects) == (b.room, sorted(b.without), b.objects)
    if any(same(a, b) for i, a in enumerate(opts) for b in opts[i + 1:]):
        raise ValueError("two drafts are the same: each must differ in the room, what it leaves out or the placement")
    s.spec.layout_options, s.spec.options_axis = opts, axis
    if s.spec.contrast:
        s.spec.contrast.step = s.spec.contrast.other = None
    st = core._save(s, core._resolved_path(scene).parent,
               f"叩き台を 3 案作成（{AXIS_JA[axis]}が違う）：" + "／".join(o.label for o in opts))
    st["draft_axes"] = axes
    return st


CONTRAST_AXES = ("size", "amount", "mood", "layout")  # the order they are offered in


CONTRAST_JA = {"size": "広さ", "amount": "物の量", "mood": "雰囲気", "layout": "配置の型"}


CONTRAST_BASIS = "見本の二択で選択"


CONTRAST_SCALE = {"+": 1.25, "-": 0.8}  # each side of the room, like the drafts


def _contrast_steps(s: ResolvedScene) -> list[dict[str, Any]]:
    """The comparisons in the order they are offered, with what stands in the way of each (`needs`): the size the
    way the room more likely fails first (bigger when the layout has issues or usability warnings, else smaller),
    fewer things, the look, the arrangement, then the size the other way."""
    from agentic_sim_world_gen.scene import moods as md

    room = s.spec.room
    first = "+" if (core._issues(s) or core._usability(s)) else "-"
    rect = None if (room.plan is None and not room.outdoor and room.width and room.depth) else \
        "a rectangular room (not a floor plan or an outdoor site)"
    cur = s.spec.mood.name if s.spec.mood else None
    others = [] if room.outdoor else [m for m in md.for_place(room.place) if m.name != cur]
    decor = any(o.decor for o in s.spec.objects)
    steps = [("size" + first, rect),
             ("amount-", None if decor else "option: {label, without: [ids left out]} (nothing was added for density)"),
             ("mood", None if others else "an indoor room of a place with sample looks"),
             ("layout", "option: {label, objects: {id: {layout / array / position / facing_deg / zone}}} - another "
                        "type of arrangement of the same things"),
             ("size" + ("-" if first == "+" else "+"), rect),
             ("amount+", "option: {label, objects: {id: {array: {count}}}} (more of what is there)")]
    tried = set(s.spec.contrast.tried) if s.spec.contrast else set()
    return [{"step": k, "axis": k.rstrip("+-"), "label": CONTRAST_JA[k.rstrip("+-")], "tried": k in tried,
             **({"needs": n} if n else {})} for k, n in steps]


def propose_contrast(scene: str | Path, axis: str | None = None, direction: str | None = None,
                     option: LayoutOption | dict[str, Any] | str | None = None) -> dict[str, Any]:
    """After a 「なんか違う」 with no reason: the scene as it is next to one that differs in ONE thing, for the
    user to say which is closer - two or three rounds find what was wrong without the user putting it into words.
    axis: size (a room 1.25x / 0.8x each side, made here), amount (fewer things: without what density added, made
    here; or your option), mood (another look's sample picture; option = its name), layout (your option: another
    type of arrangement). Left out: the next step not answered yet (`contrast.steps`). direction: "more" / "less"
    for size and amount. The pair is shown like layout options (preview 「どちらが近いですか」); choose_contrast
    takes the answer."""
    from agentic_sim_world_gen.scene import moods as md
    from agentic_sim_world_gen.scene.spec import Contrast

    s = core.load(scene)
    d = core._resolved_path(scene).parent
    if s.spec.layout_options and not (s.spec.contrast and s.spec.contrast.step):
        raise ValueError("layout options are waiting for a pick: choose_layout first (or propose_layouts([]))")
    steps = _contrast_steps(s)
    if axis is not None and axis not in CONTRAST_AXES:
        raise ValueError(f"unknown axis {axis!r}; one of {', '.join(CONTRAST_AXES)}")
    if direction not in (None, "more", "less"):
        raise ValueError("direction is 'more' or 'less'")
    sign = {"more": "+", "less": "-", None: None}[direction]
    if axis is None:
        step = next((x for x in steps if not x["tried"] and ("needs" not in x or (option is not None and x["needs"].startswith("option")))), None)
        if step is None:
            left = [x for x in steps if not x["tried"]]
            raise ValueError("no comparison left that can be made here" + (
                ": " + "; ".join(f"{x['step']} needs {x['needs']}" for x in left) if left else
                " (every step was answered): ask the user in words what differs"))
    else:
        cands = [x for x in steps if x["axis"] == axis and (sign is None or x["step"].endswith(sign) or axis in ("mood", "layout"))]
        step = next((x for x in cands if not x["tried"]), cands[0])
    key = step["step"]
    if "needs" in step and not (option is not None and step["needs"].startswith("option")):
        raise ValueError(f"the {step['axis']} comparison needs {step['needs']}")
    ja = CONTRAST_JA[step["axis"]]
    con = s.spec.contrast or Contrast()
    con.step, con.other = key, None
    s.spec.contrast = con
    room = s.spec.room
    if step["axis"] == "mood":
        looks = [m for m in md.for_place(room.place) if m.name != (s.spec.mood.name if s.spec.mood else None)]
        other = next((m for m in looks if m.name == option), None) if isinstance(option, str) else looks[0]
        if other is None:
            raise ValueError(f"no mood {option!r}; one of {', '.join(m.name for m in looks)}")
        con.other = other.name
        s.spec.layout_options, s.spec.options_axis = [], None
        st = core._save(s, d, f"二択の見本を作成（{ja}だけが違う）：今のまま／{other.label}")
    else:
        if isinstance(option, str):
            raise ValueError("option is a layout option ({label, without / objects / room}) for this axis")
        if option is not None:
            raw = option.model_dump() if isinstance(option, LayoutOption) else dict(option)
            opt = LayoutOption.model_validate({**raw, "name": "other"})
            ids = {o.id for o in s.spec.objects}
            if bad := [i for i in [*opt.without, *opt.objects] if i not in ids]:
                raise ValueError(f"option: unknown object(s) {bad}")
            if not (opt.room or opt.without or opt.objects):
                raise ValueError("the option changes nothing")
        elif step["axis"] == "size":
            k = CONTRAST_SCALE[key[-1]]
            w, dp = round(room.width * k, 1), round(room.depth * k, 1)
            opt = LayoutOption(name="other", label=f"{'広め' if k > 1 else '狭め'}（{w:g} × {dp:g} m）", room={"width": w, "depth": dp})
        else:  # amount-: without what density added
            opt = LayoutOption(name="other", label="物を少なく（小物なし）", without=[o.id for o in s.spec.objects if o.decor])
        now = LayoutOption(name="now", label="今の案" + (f"（{room.width:g} × {room.depth:g} m）" if step["axis"] == "size" else ""))
        s.spec.layout_options, s.spec.options_axis = [now, opt], None
        st = core._save(s, d, f"二択の見本を作成（{ja}だけが違う）：{now.label}／{opt.label}")
    st["contrast"] = {"step": key, "axis": step["axis"], "label": ja, **_contrast_done(s)}
    if step["axis"] == "mood":
        cur = s.spec.mood.name if s.spec.mood else None
        st["contrast"] |= {
            "now": {"label": md.get(cur, room.place).label if cur else "今のまま",
                    "image": str(f) if cur and (f := md.image(room.place, cur)) else None},
            "other": {"name": other.name, "label": other.label, "note": other.note,
                      "image": str(f) if (f := md.image(room.place, other.name)) else None}}
        st["contrast_hint"] = ("show the other look's sample picture (and the current one's, or the scene as it is) "
                               "and ask which is closer - nothing else in that message; choose_contrast('now' | "
                               "'other' | 'neither')")
    return st


def _contrast_done(s: ResolvedScene) -> dict[str, Any]:
    left = [x["step"] for x in _contrast_steps(s) if not x["tried"]]
    return {"tried": list(s.spec.contrast.tried), "left": left}


def choose_contrast(scene: str | Path, pick: str) -> dict[str, Any]:
    """The user's answer to propose_contrast: "now" (the scene as it is is closer), "other" (the changed one: it is
    applied) or "neither". now / other are recorded as the assumption of that axis (given, 「見本の二択で選択」);
    the step is not offered again. `contrast.found` is the axis when the changed one was closer."""
    s = core.load(scene)
    d = core._resolved_path(scene).parent
    con = s.spec.contrast
    if con is None or not con.step:
        raise ValueError("no comparison is open; propose_contrast first")
    if pick not in ("now", "other", "neither"):
        raise ValueError("pick is 'now', 'other' or 'neither'")
    key, axis = con.step, con.step.rstrip("+-")
    ja = CONTRAST_JA[axis]
    basis = CONTRAST_BASIS + ("（プレビュー）" if core.ACTOR.get() == "preview" else "")
    opts = {o.name: o for o in s.spec.layout_options}
    other_mood = con.other
    con.step, con.other = None, None
    con.tried = [*[k for k in con.tried if k != key], key]
    s.spec.layout_options, s.spec.options_axis = [], None
    value, extra = None, {}
    if axis == "mood":
        from agentic_sim_world_gen.scene import moods as md

        if pick == "other":
            core._save(s, d)
            extra = {k: v for k, v in apply_mood(scene, other_mood).items() if k in ("mood_furniture", "overwrote")}
            s = core.load(scene)
            value = md.get(other_mood, s.spec.room.place).label
        elif pick == "now":
            value = "今のまま" + (f"（{md.get(s.spec.mood.name, s.spec.room.place).label}）" if s.spec.mood else "")
    elif pick == "other":
        _apply_option(s, opts["other"])
        value = opts["other"].label
    elif pick == "now":
        value = "今のまま" + (f"（{s.spec.room.width:g} × {s.spec.room.depth:g} m）" if axis == "size" and s.spec.room.width else "")
    if value is not None:
        row = Assumption(item=ja, value=value, given=True, basis=basis)
        words = _AXIS_WORDS.get(axis, ())
        s.spec.assumptions = [a for a in s.spec.assumptions if a.key() != row.key() and not (
            a.object is None and not a.given and not a.auto and any(w in a.item.lower() for w in words))] + [row]
    said = {"now": "今の案", "other": value or "変えた案", "neither": "どちらでもない"}[pick]
    st = core._save(s, d, f"二択の見本（{ja}）：{said}")
    done = _contrast_done(s)
    st["contrast"] = {"axis": axis, "picked": pick, "found": axis if pick == "other" else None, **done, **extra}
    st["contrast_hint"] = (
        f"the {axis} was what differed: it is applied and recorded. Show the result (finish(draft=true) or the plan) "
        "and ask if it is closer now; still 「違う」 → propose_contrast again" if pick == "other" else
        (f"not the {axis}" + (" this way" if key[-1] in "+-" else "") + ": propose_contrast again for the next step "
         f"({done['left'][0]})" if done["left"] else
         "every comparison was answered: ask in words what differs (or show a reference picture)"))
    return st


def _options_view(d: Path) -> dict[str, Any]:
    try:
        rated = json.loads((d / OPTIONS_DIR / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if rated and rated[0].get("contrast"):
        return {"layout_options": rated, "layout_options_hint":
                f"two plans that differ only in {rated[0]['contrast']} (preview 「どちらが近いですか」): show both "
                "in one line each and ask which is closer - nothing else in that message. choose_contrast('now' | "
                "'other' | 'neither') with the answer (a pick on the page shows in preview_edits)"}
    if rated and rated[0].get("axis"):
        return {"layout_options": rated, "layout_options_hint":
                f"three drafts that differ in {rated[0]['axis']} (preview 「叩き台 3 案」), plans only: show the "
                "three in one short line each (label + room / objects) and ask which is closest - no other question "
                "in that message. choose_layout(name) with the pick (a pick on the page shows in preview_edits); "
                "「どれも違う」→ ask what differs and change the scene, then propose_layouts([]) to drop them. Left to "
                "you → choose_layout('best'). The 3D draft (finish(draft=true)) comes after the choice"}
    return {"layout_options": rated, "layout_options_hint":
            "layouts proposed for the user to pick (preview 「配置案」): show them in one short line each and ask which "
            "one; call choose_layout(name) with their pick (or the user picks on the page and status shows the "
            "choice in preview_edits). If the user leaves it to you (おまかせ), choose_layout('best'). Do not "
            "compose before one is chosen"}


def propose_layouts(scene: str | Path, options: list[LayoutOption | dict[str, Any]]) -> dict[str, Any]:
    """Offer 2-4 layouts to choose from before generating. Each option changes only how objects are
    placed (layout / array / position / facing / zone) and shares the assets; objects not named stay as they
    are. The preview shows the plans side by side with their issue counts. An empty list withdraws them."""
    s = core.load(scene)
    opts = [o if isinstance(o, LayoutOption) else LayoutOption.model_validate(o) for o in options]
    if opts and not 2 <= len(opts) <= 4:
        raise ValueError("propose 2-4 layouts")
    names = [o.name for o in opts]
    if len(set(names)) != len(names) or "best" in names:
        raise ValueError("option names must be unique and not 'best'")
    for o in opts:
        for oid in o.objects:
            core._placement(s, oid)
    if any(o.room or o.without for o in opts):
        raise ValueError("room / without belong to draft options: propose_drafts")
    s.spec.layout_options, s.spec.options_axis = opts, None
    if s.spec.contrast:
        s.spec.contrast.step = s.spec.contrast.other = None
    text = f"配置案を {len(opts)} 件作成：" + "／".join(o.label for o in opts) if opts else "配置案を取り下げ"
    st = core._save(s, core._resolved_path(scene).parent, text)
    return st


def choose_layout(scene: str | Path, name: str) -> dict[str, Any]:
    """Keep one of the proposed layouts: its placement is applied to the scene and the other options
    are dropped. name='best' takes the one with the fewest issues / unmet request items / warnings (おまかせ).
    The choice is recorded as the assumption 'layout' (given unless it was 'best')."""
    s = core.load(scene)
    d = core._resolved_path(scene).parent
    if s.spec.contrast and s.spec.contrast.step and s.spec.layout_options:  # a two-way comparison
        if name not in ("now", "other"):
            raise ValueError("a two-way comparison is open: choose_contrast('now' | 'other' | 'neither')")
        return choose_contrast(scene, name)
    if not s.spec.layout_options:
        raise ValueError("no layout options; propose_layouts first")
    if name == "best":
        opts = list(s.spec.layout_options)
        if s.spec.options_axis:  # drafts: on a tie the middle one, not the smallest
            opts = [opts[1], opts[0], *opts[2:]]
        name = _best([{"name": o.name, **_rate_option(_option_scene(s, o))} for o in opts])
        given, basis = False, "問題が少ない案（おまかせ）"
    else:
        given, basis = True, ("プレビューで選択" if core.ACTOR.get() == "preview" else None)
    opt = next((o for o in s.spec.layout_options if o.name == name), None)
    if opt is None:
        raise ValueError(f"no layout option '{name}'; one of {', '.join(o.name for o in s.spec.layout_options)}")
    axis = s.spec.options_axis
    _apply_option(s, opt)
    s.spec.layout_options, s.spec.options_axis = [], None
    if axis:  # a draft: the user picked it among three, so it is theirs - not a default of the draft
        if given:
            basis = DRAFT_BASIS + ("（プレビュー）" if basis else "")
        row = Assumption(item=AXIS_JA[axis], value=opt.label, given=given, basis=basis)
        words = _AXIS_WORDS[axis]
        s.spec.assumptions = [a for a in s.spec.assumptions if a.key() != row.key() and not (
            a.object is None and not a.given and not a.auto and any(w in a.item.lower() for w in words))] + [row]
        return core._save(s, d, f"叩き台「{opt.label}」を選択（{AXIS_JA[axis]}）")
    row = Assumption(item="layout", value=opt.label, given=given, basis=basis)
    s.spec.assumptions = [a for a in s.spec.assumptions if a.key() != row.key()] + [row]
    return core._save(s, d, f"配置案「{opt.label}」を選択")


def moods(scene: str | Path) -> dict[str, Any]:
    """The looks the scene's place offers, each with its sample picture (a standard room drawn once in Isaac
    Sim, not this scene), its floor / walls / light and the furniture colors."""
    from agentic_sim_world_gen.scene import moods as md

    s = core.load(scene)
    cur = s.spec.mood.name if s.spec.mood else None
    return {"place_group": md.group(s.spec.room.place), "current": cur, "moods": [
        {"name": m.name, "label": m.label, "note": m.note, "image": str(f) if (f := md.image(s.spec.room.place, m.name))
         else None, "taste": m.taste().model_dump(exclude_none=True, exclude_defaults=True)}
        for m in md.for_place(s.spec.room.place)] if not s.spec.room.outdoor else []}


# store fixtures a mood does not swap in a shop (set_tint repaints them): the color words find other trades' pieces
STORE_FIXTURES = ("counter", "shelf", "shelving", "rack", "gondola", "stand", "case", "showcase")


def _mood_furniture(s: ResolvedScene, m) -> list[dict[str, Any]]:
    """Objects whose kind has colors in the mood: the query to look for with research_object."""
    from agentic_sim_world_gen.assets.sizes import kind_of
    from agentic_sim_world_gen.scene import moods as md

    shop = md.group(s.spec.room.place) == "shop"
    out = []
    for o in s.spec.objects:
        if o.decor or not o.query:
            continue
        kind = kind_of(o.query, o.alt_queries) or o.query
        if shop and kind.lower().split()[-1] in STORE_FIXTURES:  # "white checkout counter" found kitchens
            continue
        words = md.furniture_words(m, kind)
        if words and words.lower() not in o.query.lower():
            out.append({"object": o.id, "query": o.query, "words": words, "try": f"{words} {o.query}"})
    return out


MOOD_BASIS = "雰囲気「"  # basis of the assumptions apply_mood records


MOOD_ROOM_WORDS = ("floor", "walls", "lighting")  # the room items a mood decides (_ITEM_WORDS keys)


# room fields a mood sets: changing one by hand drops the mood (set_room)
MOOD_FIELDS = ("floor", "walls", "ceiling", "baseboard", "wainscot", "lighting", "light_kelvin", "lighting_scale")


def _room_item(item: str) -> str | None:
    """The room item (floor / walls / lighting) an assumption's item names, if any."""
    return next((k for k in MOOD_ROOM_WORDS if any(w in item.lower() for w in _mutate._ITEM_WORDS[k])), None)


def _mood_conflicts(s: ResolvedScene) -> list[dict[str, Any]]:
    """What the user decided about the look that a mood would replace: room assumptions given as asked
    (not by an earlier mood) and the taste read off reference images."""
    out = [{"item": a.item, "value": a.value, "from": "指示どおり"} for a in s.spec.assumptions
           if a.object is None and a.given and not (a.basis or "").startswith(MOOD_BASIS) and _room_item(a.item)]
    for i in s.spec.inputs:
        t = i.taste
        if i.kind == "reference" and t is not None:
            got = [v for v in (t.floor, t.walls, t.lighting, f"{t.light_kelvin:g} K" if t.light_kelvin else None) if v]
            if got:
                out.append({"item": f"参考画像 {i.id}", "value": "、".join(got), "from": "参考画像"})
    return out


def apply_mood(scene: str | Path, name: str, confirm: bool = False) -> dict[str, Any]:
    """Apply a look picked from the sample pictures (`moods` lists them): the floor, walls, trim, ceiling,
    light color and brightness change at once (presets, no download), recorded as assumptions. The furniture is
    not swapped: `mood_furniture` lists each object with words to try ("light oak wood desk") — look with
    research_object(select=false) / view_candidates and offer the swaps. Picking on the preview page leaves
    `mood_hint` in status until the agent calls apply_mood with the same name.

    The room as it was before the first mood is kept: name "undo" puts it back. What the user decided
    (assumptions given as asked, reference images' taste) is listed in `overwrote`; with confirm=True nothing
    changes when there is any and the result is {"applied": False, "confirm": [...]} (the preview page asks)."""
    from agentic_sim_world_gen.scene import moods as md
    from agentic_sim_world_gen.scene.spec import MoodChoice, Room

    s = core.load(scene)
    d = core._resolved_path(scene).parent
    if name == "undo":
        return _undo_mood(s, d)
    room = s.spec.room
    if room.outdoor:
        raise ValueError("moods are for indoor rooms")
    m = md.get(name, room.place)
    conflicts = _mood_conflicts(s) if s.spec.mood is None else []  # once overwritten, switching does not ask again
    if confirm and conflicts:
        return {"applied": False, "mood": name, "confirm": conflicts}
    changes = m.room(bool(room.ceiling))
    if room.plan is not None and isinstance(changes["walls"], dict):  # plan walls have their own ids
        changes["walls"] = changes["walls"]["*"]
    prev = s.spec.mood
    data = room.model_dump()
    before_room = prev.before_room if prev and prev.before_room is not None else \
        {k: v for k, v in room.model_dump(mode="json").items() if k in changes}
    data.update(changes)
    s.spec.room = Room.model_validate(data)
    preview = core.ACTOR.get() == "preview"
    same = prev is not None and prev.name == name
    basis = f"{MOOD_BASIS}{m.label}」" + ("（プレビューの見本から選択）" if preview else "")
    rows = [Assumption(item="雰囲気", value=f"{m.label}：{m.note}", given=True, basis=basis),
            Assumption(item="床", value=m.floor, given=True, basis=basis),
            Assumption(item="壁", value=m.taste().walls or "", given=True, basis=basis),
            Assumption(item="照明の色", value=f"{m.kelvin:g} K、明るさ {m.scale:g}", given=True, basis=basis)]
    words = {"雰囲気": ("雰囲気", "mood"), **{a.item: _mutate._ITEM_WORDS[k] for a, k in zip(rows[1:], MOOD_ROOM_WORDS)}}
    keep, dropped = [], []
    for a in s.spec.assumptions:
        hit = None if a.object is not None else next(
            (r for r in rows if any(w in a.item.lower() for w in words[r.item])), None)
        if hit is None:
            keep.append(a)
            continue
        dropped.append(a)
        if a.feedback is not None:  # the user's words are not answered yet: they stay on the row that replaces it
            if hit.feedback is None:
                hit.feedback = a.feedback
            else:
                keep.append(a)
    s.spec.assumptions = keep + rows
    s.spec.mood = MoodChoice(name=name, by="preview" if preview else "agent", furniture_pending=preview,
                             before_room=before_room,
                             before_assumptions=prev.before_assumptions if prev and prev.before_room is not None
                             else [a.model_dump(mode="json") for a in dropped])
    msg = f"雰囲気を「{m.label}」に" + ("（同じ）" if same and not preview else "")
    out = core._save(s, d, msg)
    if conflicts:
        out["overwrote"] = conflicts
    if fur := _mood_furniture(s, m):
        out["mood_furniture"] = fur
    return out


def _undo_mood(s: ResolvedScene, d: Path) -> dict[str, Any]:
    """Put the room back as it was before the first mood."""
    from agentic_sim_world_gen.scene import moods as md
    from agentic_sim_world_gen.scene.spec import Room

    mc = s.spec.mood
    if mc is None:
        raise ValueError("no mood to undo")
    if mc.before_room is None:
        raise ValueError("this mood was applied before undo was kept: set the floor / walls / light with set_room")
    data = s.spec.room.model_dump(mode="json")
    data.update(mc.before_room)
    s.spec.room = Room.model_validate(data)
    back = [Assumption.model_validate(a) for a in mc.before_assumptions or []]
    # the user's words given while the mood was on are not lost: they go to the restored row of the same item
    pending = {_room_item(a.item): a.feedback for a in s.spec.assumptions
               if a.feedback and (a.basis or "").startswith(MOOD_BASIS)}
    for a in back:
        if a.feedback is None and (fb := pending.pop(_room_item(a.item), None)):
            a.feedback = fb
    keys = {a.key() for a in back}
    s.spec.assumptions = [a for a in s.spec.assumptions
                          if not (a.basis or "").startswith(MOOD_BASIS) and a.key() not in keys] + back
    label = md.MOODS[mc.name].label if mc.name in md.MOODS else mc.name
    s.spec.mood = None
    return core._save(s, d, f"雰囲気「{label}」を取り消し（元の床・壁・照明に）")


def _mood_view(s: ResolvedScene) -> dict[str, Any]:
    from agentic_sim_world_gen.scene import moods as md

    mc = s.spec.mood
    if mc is None:
        return {}
    out: dict[str, Any] = {"mood": mc.model_dump(exclude={"before_room", "before_assumptions"})}
    if mc.furniture_pending and mc.name in md.MOODS:
        m = md.MOODS[mc.name]
        out["mood_hint"] = (f"the user picked the look '{mc.name}' ({m.label}) on the preview page; the room already "
                            "has it. Look for furniture in its colors (mood_furniture: research_object with select=false, "
                            "view_candidates), offer the swaps, then call apply_mood with the same name to clear this")
        if fur := _mood_furniture(s, m):
            out["mood_furniture"] = fur
    return out


PURPOSE_BASIS = "用途から"  # basis of the assumptions set_purpose records


DEFAULT_ROBOT_RADIUS = 0.3


def set_purpose(scene: str | Path, purpose: str, robot_radius: float | None = None, targets: list[str] | None = None,
                given: bool = True) -> dict[str, Any]:
    """What the scene is for: demo / amr / manipulation / sdg (or the answer to the plan_questions purpose
    question). Applies the purpose's defaults the user has not decided (Room.density, the robot's walking width for
    the usability check, SceneSpec.sdg) and records each as a guess with the basis 「用途から（…）」. given=false when
    the purpose itself is a guess (the user left it to you). targets: for sdg, what the detector should find.
    robot_radius: the robot's size when the user said it: recorded as given, and kept so by later calls."""
    from agentic_sim_world_gen.scene import decor
    from agentic_sim_world_gen.scene import purpose as pp
    from agentic_sim_world_gen.scene.questions import PURPOSE
    from agentic_sim_world_gen.scene.spec import Assumption, PurposeSpec

    p = pp.get(purpose)
    d = core._resolved_path(scene).parent
    s = core.load(scene)
    old = s.spec.purpose
    decided = {a.item.strip().lower() for a in s.spec.assumptions
               if a.object is None and a.given and not (a.basis or "").startswith(PURPOSE_BASIS)}
    ours = {a.item.strip().lower() for a in s.spec.assumptions
            if a.object is None and (a.basis or "").startswith(PURPOSE_BASIS)}
    basis = f"{PURPOSE_BASIS}（{p.label}）"
    radius = (robot_radius or (old.robot_radius if old and old.robot_radius else DEFAULT_ROBOT_RADIUS)) if p.robot else None
    # the size is the user's when passed now, or passed before and still in use
    radius_given = bool(robot_radius) or (bool(old and old.robot_radius and radius == old.robot_radius) and any(
        a.object is None and a.item.strip().lower() == "robot" and a.given for a in s.spec.assumptions))
    if targets is None and old is not None:
        targets = old.targets
    s.spec.purpose = PurposeSpec(name=p.name, robot_radius=radius, aisle=p.aisle_for(radius) if radius else None,
                                 targets=[w.strip() for w in targets or [] if w.strip()])
    rows = [Assumption(item="purpose", value=p.label, given=given,
                       basis=None if given else "おまかせ（既定）", options=list(PURPOSE.options))]
    drop = set(ours) | {"robot"}
    msg = f"用途を「{p.label}」に"
    if "density" not in decided:
        rows.append(Assumption(item="density", value=decor.DENSITY_JA.get(p.density, p.density), basis=basis))
        if s.spec.room.density != p.density:
            s.spec.room.density = p.density  # type: ignore[assignment]
            msg += "。" + _mutate._apply_density(s)
    if radius:
        from agentic_sim_world_gen.scene.questions import ROBOT

        rows.append(Assumption(item="robot", value=f"半径 {radius:g} m、通路 {s.spec.purpose.aisle:g} m 以上",
                               given=radius_given, basis=None if radius_given else basis, options=list(ROBOT.options)))
    if p.sdg:
        if s.spec.sdg is None:
            s.spec.sdg = SdgSpec(frames=100, writers=["basic", "coco"])
            rows.append(Assumption(item="sdg", value="100 枚、COCO 形式、照明の明るさ・色温度をランダム", basis=basis))
        elif "sdg" in ours:
            rows.append(next(a for a in s.spec.assumptions if a.object is None and a.item.strip().lower() == "sdg"))
    elif "sdg" in ours and s.spec.sdg is not None:
        s.spec.sdg = None  # set by the previous purpose, not by the user
    if s.spec.purpose.targets:
        rows.append(Assumption(item="targets", value=", ".join(s.spec.purpose.targets), given=True))
        drop.add("targets")
    keys = {a.key() for a in rows} | {(None, i) for i in drop | {"purpose"}}
    s.spec.assumptions = [a for a in s.spec.assumptions if a.key() not in keys] + rows
    out = core._save(s, d, msg)
    out["purpose_next"] = _purpose_next(s, d)
    return out


def _purpose_missing(s: ResolvedScene) -> list[str]:
    """sdg targets no object in the scene stands for (query, label, class, or the selected asset's class)."""
    import re

    p = s.spec.purpose
    if p is None or not p.targets:
        return []
    names = []
    for o in s.spec.objects:
        names += [o.query or "", o.label or "", o.semantic_class or ""]
    names += [pl.asset.semantic_class or "" for pl in s.placements if pl.asset is not None]
    text = " ".join(n.lower() for n in names)
    return [w for w in p.targets if not re.search(rf"\b{re.escape(w.lower())}", text)]


def _purpose_next(s: ResolvedScene, d: Path) -> list[str]:
    """What still has to be done for the purpose (English, for the agent)."""
    p = s.spec.purpose
    if p is None:
        return []
    out = []
    if p.name == "amr":
        nav = d / _isaac.NAV_DIR / "nav.json"
        try:
            made = json.loads(nav.read_text()).get("made_from")
        except (OSError, ValueError):
            made = None
        if made is None:
            out.append(f"after compose_scene run nav_map(robot_radius={p.robot_radius or 0.3:g}) and fix what the robot cannot "
                       "reach (unreachable_objects / unreachable_zones)")
        else:
            from agentic_sim_world_gen.preview.page import scene_hash

            if made != scene_hash(d):
                # The layout changed after the last map, so its reach no longer holds
                out.append(f"the layout changed since the last nav map: run nav_map(robot_radius={p.robot_radius or 0.3:g}) "
                           "again before reporting what the robot can reach")
        out.append("keep the floor clear of small things the robot cannot see (no rugs or cables across aisles)")
    elif p.name == "manipulation":
        out.append("put graspable things (mugs, bottles, boxes, tools) on the work surfaces with layout.on / set_fill; "
                   f"keep {p.aisle:g} m free in front of them for the robot")
    elif p.name == "sdg":
        missing = _purpose_missing(s)
        if not p.targets:
            out.append("ask what the detector should find and call set_purpose(targets=[...]) (English words)")
        if missing:
            out.append(f"add objects for the targets not in the scene: {', '.join(missing)} (several, varied assets)")
        if p.targets:  # an "other" class for the rest outnumbered every target
            out.append('map the target objects in sdg.classes and set sdg.others="background": the rest stays '
                       'unlabelled (no "other" class)')
        out.append("generate_data(dry_run=true) to check the cameras before rendering")
    elif p.name == "demo":
        out.append("the look matters most: pick the room's look with the user and check_in_isaac with the orbit views")
    return out


def _purpose_view(s: ResolvedScene, d: Path) -> dict[str, Any]:
    p = s.spec.purpose
    if p is None:
        return {}
    out: dict[str, Any] = {"purpose": p.model_dump(mode="json", exclude_defaults=True)}
    if missing := _purpose_missing(s):
        out["purpose_missing"] = missing
    out["purpose_next"] = _purpose_next(s, d)
    return out


def _feedback_view(s: ResolvedScene) -> dict[str, Any]:
    """Assumption rows the user marked wrong on the preview page and the agent has not re-recorded yet."""
    rows = [{"item": a.item, **({"object": a.object} if a.object else {}), "value": a.value,
             "feedback": a.feedback.text, **({"options": a.options} if a.options else {})}
            for a in s.spec.assumptions if a.feedback]
    out: dict[str, Any] = {}
    if rows:
        out = {"assumption_feedback": rows, "assumption_feedback_hint":
               "the user says these assumptions are wrong (sent from the preview page): fix only these, as their "
               "words say, then re-record each row with set_assumptions (given=true), which clears the feedback; "
               "leave the other rows and any preview_edits as they are"}
    if review := [{"item": a.item, "object": a.object, "value": a.value, "why": a.review}
                  for a in s.spec.assumptions if a.review]:
        out["assumptions_review"] = review
        out["assumptions_review_hint"] = ("the asset of these objects was swapped after the rows were written: "
                                          "check each value (size, look, position) and re-record it with "
                                          "set_assumptions, which clears the mark")
    return out


BRIEF_CAPTION = 60  # characters of the selected asset's caption in the brief status


BRIEF_OTHERS = 3  # other candidates listed per object in the brief status


def _one_line(c: dict[str, Any]) -> str:
    m = c.get("match") or {}
    size = "×".join(f"{v:g}" for v in c.get("size_m") or [])
    score = f" score {m['score']:g}" if m.get("score") is not None else ""
    off = f" off-place:{m['off_place']}" if m.get("off_place") else ""
    if m.get("off_size"):
        off += f" off-size:{','.join(k for k in m['off_size'] if k != 'kind')}"
    if m.get("heavy"):
        off += f" heavy:{m['heavy'] / 1e6:.1f}M faces"
    if (m.get("card") or {}).get("issue"):
        off += f" card:{m['card']['issue']}"
    return f"[{c['index']}] {c['name']} {size} m{score}{' weak' if m.get('weak') else ''}{off}"


def _substitute_line(o: dict[str, Any]) -> dict[str, Any] | None:
    """One line per object whose candidates are all weak: {id, nearest, try}. The substitute's hint and the
    size_misses hint were two paragraphs inside the object, sent again on every move of it (15 times in a trial)."""
    sub, miss = o.get("substitute"), (o.get("size_misses") or {}).get("assets") or []
    if not sub and not miss:
        return None
    sub = sub if isinstance(sub, dict) else {}
    cat = sub.get("catalog") or {}
    kind = cat.get("kind") or o.get("query")
    cands = o.get("candidates") or []
    if miss:
        m = miss[0]
        off = ", ".join(f"{k} {v}" for k, v in (m.get("off") or {}).items())
        size = "×".join(f"{v:g}" for v in m.get("size_m") or [])
        nearest = f"{m['name']} {size} m (outside min/max_size: {off})"
        if len(miss) > 1:
            nearest += "; also " + ", ".join(x["name"] for x in miss[1:])
    elif o.get("selected") is not None and cands:
        nearest = cands[o["selected"]].get("name")
    else:
        nearest = None
    if sub.get("not_in_catalog"):
        do = (f"no source has a '{kind}' at all: do not search again; ask the user once - 代用 (the nearest) / "
              "their own USD (local:<dir> in AGENTIC_SIM_WORLD_GEN_SOURCES) / drop it (remove_object)")
    elif miss:
        do = "widen min_size/max_size with research_object if the nearest would do, else keep the asset and call it 代用"
    elif any((cat.get("counts") or {}).values()):
        do = f"research_object once with the plain kind word '{kind}', else keep the asset and call it 代用"
    else:
        do = "research_object once with other synonyms, else keep the asset and tell the user it is a 代用"
    return {"id": o["id"], "nearest": nearest, "try": do}


def _without_sub_hints(o: dict[str, Any]) -> dict[str, Any]:
    """A focus object in full, without the substitute / size_misses paragraphs (the `substitute` line says it)."""
    if not any(isinstance(o.get(k), dict) and "hint" in o[k] for k in ("substitute", "size_misses")):
        return o
    return {k: ({kk: vv for kk, vv in v.items() if kk != "hint"} if k in ("substitute", "size_misses")
                and isinstance(v, dict) else v) for k, v in o.items()}


def brief(st: dict[str, Any], focus: str | list[str] | None = None) -> dict[str, Any]:
    """The status made small enough for an MCP result in a big scene (a konbini with 39 objects and 6 candidates
    each is ~56k characters in full). Each object keeps its selected asset (short caption) and the other
    candidates as one line each; the focus object keeps every candidate in full. Indices are unchanged, so
    select_asset works from either; get_scene(object_id=...) shows one object in full."""
    if "objects" not in st:
        return st
    focus = {focus} if isinstance(focus, str) else set(focus or ())
    objs, decor = [], {}
    subs = [line for o in st["objects"] if not o.get("decor") and (line := _substitute_line(o))]
    for o in st["objects"]:
        if o["id"] in focus and len(focus) == 1:
            objs.append(_without_sub_hints(o))
            continue
        many = o["id"] in focus  # add_objects of 15 objects in full was 25k characters
        cands = o.get("candidates") or []
        if o.get("decor"):  # stock and table things in one line each
            decor[o["id"]] = _decor_line(o, cands[o["selected"]] if o.get("selected") is not None and cands else None)
            if o.get("fixed"):  # #105
                decor[o["id"]] += " [fixed]"
            continue
        b = {k: v for k, v in o.items() if k not in ("candidates", "size_misses") and v is not None}
        if isinstance(b.get("substitute"), dict):  # what to do is in the `substitute` line, not the object
            b["substitute"] = "not_in_catalog" if b["substitute"].get("not_in_catalog") else True
        if b.get("z") == 0:
            b.pop("z")
        if b.get("array"):
            b["array"] = {k: v for k, v in b["array"].items() if v not in (False, 0, 0.0) or k in ("count", "rows")}
        if b.get("fill"):  # the settings left at their defaults say nothing
            b["fill"] = {k: v for k, v in b["fill"].items() if v not in (None, False) or k in ("on", "count")}
        if o.get("selected") is not None and cands:
            c = cands[o["selected"]]  # one line like the others, with its license and caption
            cap = c.get("caption") or ""
            cap = cap[:BRIEF_CAPTION] + "…" if len(cap) > BRIEF_CAPTION else cap
            b["asset"] = _one_line(c) + (f" {c['license']}" if c.get("license") else "") + (f" — {cap}" if cap else "")
        others = [_one_line(c) for c in cands if c["index"] != o.get("selected")]
        if many:
            if others:
                b["others"] = others
            if miss := o.get("size_misses"):
                rows = miss.get("assets", []) if isinstance(miss, dict) else miss
                b["size_misses"] = [_one_line({**c, "index": "-"}) + " " + ", ".join(
                    f"{k} {v}" for k, v in (c.get("off") or {}).items()) for c in rows[:BRIEF_OTHERS]]
        elif others:
            b["others"] = others[:BRIEF_OTHERS] + ([f"+{len(others) - BRIEF_OTHERS} more"] if len(others) > BRIEF_OTHERS else [])
        objs.append(b)
    more = {}
    if st.get("assumptions"):  # the options are the preview's choices for 「違う」, not for the agent
        more["assumptions"] = [{k: v for k, v in a.items() if k != "options" and v not in (None, [], "")}
                               if isinstance(a, dict) else a for a in st["assumptions"]]
    if subs:
        more["substitute"] = subs
    return {**st, **more, "objects": objs, **({"decor": decor} if decor else {}),
            "brief": "objects show the selected asset and other candidates in one line each, decor objects one line "
            "each; get_scene(scene_dir, object_id) or view_candidates for one object in full"}


def _decor_line(o: dict[str, Any], c: dict[str, Any] | None) -> str:
    """'チップス (Chips Bag) ×48 on shelf_e' / 'マグ (Mug) on desk' / '観葉植物 (Plant) beside desk'."""
    what = o.get("label") or o.get("query") or o["id"]
    if c is not None:
        what += f" ({c['name']})"
    else:
        what += " (no asset)"
    if f := o.get("fill"):
        return f"{what} ×{f.get('count', 0)} on {f.get('on')}"
    lay = o.get("layout") or {}
    for k, word in (("on", "on"), ("next_to", "beside"), ("in_front_of", "in front of"), ("against_wall", "against")):
        if lay.get(k):
            return f"{what} {word} {lay[k]}"
    return what


REPLY_STATE = ".last_reply.json"  # what the agent last saw of each object / key


REPLY_KEEP = ("scene_dir", "usd", "reply_language")


REPLY_USABILITY = 5  # usability warnings listed in an editing tool's result; get_scene lists them all


REPLY_GIST = 90  # characters of each open_hints entry


def _digest(v: Any) -> str:
    return hashlib.sha1(json.dumps(v, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:12]


def _is_hint(k: str) -> bool:
    """A key that tells the agent what to do: *_hint, *next and the substitute lines."""
    return k.endswith(("hint", "next")) or k == "substitute"


def _standing_hint(k: str) -> bool:
    """A hint from the scene's status, which stands until the scene changes, so it can go by name. The
    tool's own `hint` / `next` are about this call and always sent."""
    return _is_hint(k) and k not in ("hint", "next")


def _gist(v: Any) -> str:
    """A shown hint in a few words: its first sentence, or the ids of a substitute list, so open_hints keeps
    its meaning after the conversation was compacted."""
    if isinstance(v, list):
        return ", ".join(str(x.get("id", x)) if isinstance(x, dict) else str(x) for x in v)[:REPLY_GIST]
    first = re.split(r"[.;:](?:\s|$)", str(v), maxsplit=1)[0].strip()
    return first if len(first) <= REPLY_GIST else first[:REPLY_GIST - 1] + "…"


# this MCP server process: a hint shown to an earlier session (another process) is sent in full again
_PROCESS = f"{os.getpid()}:{os.urandom(4).hex()}"


def _lang_first(r: dict[str, Any]) -> dict[str, Any]:
    """The order of a result: the language, the issues, the open hints' names and the hints, then the
    rest. The hints came after 5k characters of usability warnings and were the ones the agent left alone."""
    head = [k for k in ("reply_language", "reply_language_hint", "scene_dir", "issues", "open_hints") if k in r]
    order = head + [k for k in r if k not in head and _is_hint(k)]
    return {**{k: r[k] for k in order}, **{k: v for k, v in r.items() if k not in order}}


def _issues_short(rows: Any) -> Any:
    """Issues the agent saw in the last result, one short line each without the advice; get_scene has them
    in full."""
    if not isinstance(rows, list):
        return rows
    return [f"{r.get('kind')}: {', '.join(map(str, r.get('objects') or []))} (as before)" if isinstance(r, dict) else r
            for r in rows]


def _surfaces_short(found: Any) -> Any:
    """surface_candidates with one line per candidate (8 materials with keywords and URLs were 3k characters a
    target); view_surface_candidates shows them."""
    if not isinstance(found, dict):
        return found
    out = {}
    for target, v in found.items():
        if not isinstance(v, dict):
            out[target] = v
            continue
        rows = []
        for c in v.get("candidates") or []:
            m = c.get("match") or {}
            lic = c.get("license") or ""
            rows.append(f"[{c.get('index')}] {c.get('id')}" + (f" {c['color']}" if c.get("color") else "")
                        + (f" {lic}" if lic else "") + (f" score {m['score']:g}" if m.get("score") is not None else "")
                        + (" weak" if m.get("weak") else ""))
        out[target] = {**{k: x for k, x in v.items() if k not in ("candidates", "alt_queries") or x}, "candidates": rows}
    return out


def _usability_short(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The first REPLY_USABILITY warnings and what the rest are (18 warnings were 5k characters a reply)."""
    if len(rows) <= REPLY_USABILITY:
        return {"usability": rows}
    kinds: dict[str, int] = {}
    for r in rows[REPLY_USABILITY:]:
        kinds[r.get("kind", "?")] = kinds.get(r.get("kind", "?"), 0) + 1
    return {"usability": rows[:REPLY_USABILITY],
            "usability_more": f"+{len(rows) - REPLY_USABILITY} more ({', '.join(f'{k} {n}' for k, n in kinds.items())}"
                              "): get_scene(scene_dir) lists them all"}


def reply(st: dict[str, Any], focus: str | list[str] | None = None, full: bool = False) -> dict[str, Any]:
    """The result of an editing tool: only what changed since the agent's last result for this scene
    (objects, decor lines, status sections and hints, by content), the focus objects in full, the issues and a
    summary of counts. Full status costs 12-16k characters per call in a shop and kept compacting the
    conversation. full=True (create_scene, get_scene) returns everything; both remember what was shown.
    A hint the agent already saw word for word is not sent again (window_view_hint went out 47 times in one
    run and was never acted on): its name goes in `open_hints` near the top, a new or changed hint in full. The
    language reminder is in full on the first result, short after; usability lists its first REPLY_USABILITY."""
    b = _lang_first(brief(st, focus))
    if "surface_candidates" in b:
        b["surface_candidates"] = _surfaces_short(b["surface_candidates"])
    if "objects" not in b or not b.get("scene_dir"):
        return b
    d = Path(b["scene_dir"])
    short = brief(st) if focus else b  # digests of the short form: a focus object is not "changed" next time
    now = {"objects": {o["id"]: _digest(o) for o in short["objects"]},
           "decor": {k: _digest(v) for k, v in (short.get("decor") or {}).items()},
           "keys": {k: _digest(v) for k, v in b.items() if k not in ("objects", "decor")}, "process": _PROCESS}
    try:
        last = json.loads((d / REPLY_STATE).read_text())
    except (OSError, ValueError):
        last = None
    try:
        (d / REPLY_STATE).write_text(json.dumps(now))
    except OSError:
        pass
    if full or not isinstance(last, dict) or last.get("process") != _PROCESS:
        return b  # a new server process is a new session: it has seen nothing yet
    focus = {focus} if isinstance(focus, str) else set(focus or ())
    out: dict[str, Any] = {}
    same, open_hints = [], {}
    for k, v in b.items():
        if k in ("objects", "decor"):
            continue
        if k == "reply_language_hint" and b.get("reply_language"):
            out[k] = language_hint(b["reply_language"], short=True)  # in full on the first result only
        elif k == "issues" and now["keys"][k] == last.get("keys", {}).get(k):
            out[k] = _issues_short(v)  # the same issues word for word on every edit
        elif k == "brief" and now["keys"][k] == last.get("keys", {}).get(k):
            continue
        elif k in REPLY_KEEP or now["keys"][k] != last.get("keys", {}).get(k):
            out[k] = v
        elif _standing_hint(k):
            open_hints[k] = _gist(v)
        elif not isinstance(v, (dict, list)):
            out[k] = v
        else:
            same.append(k)
    if open_hints:
        out["open_hints"] = open_hints
    if isinstance(out.get("usability"), list):
        out.update(_usability_short(out["usability"]))
    seen, seen_decor = last.get("objects", {}), last.get("decor", {})
    out["objects"] = [o for o in b["objects"]
                      if o["id"] in focus or seen.get(o["id"]) != now["objects"].get(o["id"])]
    decor = {k: v for k, v in (b.get("decor") or {}).items() if seen_decor.get(k) != now["decor"][k]}
    if decor:
        out["decor"] = decor
    gone = [i for i in [*seen, *seen_decor] if i not in now["objects"] and i not in now["decor"]]
    if gone:
        out["removed"] = gone
    n_obj, n_decor = len(now["objects"]), len(now["decor"])
    shown = {o["id"] for o in out["objects"]} | set(decor)
    out["summary"] = {"objects": n_obj, "decor": n_decor, "issues": len(b["issues"]),
                      "usability": len(b.get("usability") or []),
                      "unchanged": n_obj + n_decor - len(shown & (set(now["objects"]) | set(now["decor"]))),
                      "unchanged_sections": same}
    told = "only what changed since your last agentic-sim-world-gen result (objects, decor lines, sections, " \
           "hints); the rest is as before. get_scene(scene_dir) for everything"
    hints = "open_hints: still standing, shown before - act on them or tell the user why not"
    # the same 230 characters on every edit; said once per scene and server process (and with open_hints)
    if not last.get("told"):
        out["brief"] = told + ("; " + hints if open_hints else "")
    elif open_hints:
        out["brief"] = hints
    try:
        (d / REPLY_STATE).write_text(json.dumps({**now, "told": True}))
    except OSError:
        pass
    return _lang_first(out)


JA = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def scene_language(s: ResolvedScene) -> str | None:
    """The user's language: SceneSpec.lang, else Japanese when the labels, requests, assumptions or name
    the agent wrote in the user's words have kana or kanji, else English once any of them is written.
    The room's and the zones' names count too: the room can be fitted from photos or a plan before any
    furniture is placed (#29)."""
    if s.spec.lang:
        return s.spec.lang
    plan = s.spec.room.plan
    words = [s.spec.name, s.spec.room.name, *(z.name or "" for z in (plan.zones if plan is not None else [])),
             *(o.label or "" for o in s.spec.objects if not o.decor),
             *(r.text for r in s.spec.requirements), *(a.value for a in s.spec.assumptions if a.given)]
    if any(JA.search(w) for w in words):
        return "ja"
    if s.spec.requirements:
        return "en"
    return None


LANG_NAMES = {"ja": "Japanese (日本語)", "en": "English"}


# The reminders are written in the user's language: an English "write in Japanese" between English tool
# Results did not hold after a compaction; a line already in that language is what the next note follows.
LANG_HINTS = {
    "ja": ("ユーザーへの文章はすべて日本語で書く。途中報告、ツール呼び出しの間の 1 行、最終報告も。"
           "会話が要約（圧縮）された後も同じ（要約が英語でも日本語に戻す）。",
           "次にユーザーへ書く文は日本語で。ツール呼び出しの間の 1 行も（「Passed.」ではなく「通りました。」）。"
           "会話が要約（圧縮）された直後でも日本語。"),
}


def language_hint(lang: str, short: bool = False) -> str:
    """The reminder to write to the user in `lang`, in that language when there is a text for it (LANG_HINTS)."""
    if lang in LANG_HINTS:
        return LANG_HINTS[lang][1 if short else 0]
    name = LANG_NAMES.get(lang, lang)
    if short:
        return (f"write the next message to the user in {name}, even a one-line note like 'Passed.', also right "
                "after the conversation was compacted")
    return (f"the user writes {name}: write every message to the user in {name}, short progress notes and the final "
            "report too, even a one-line note between tool calls, also after the conversation was compacted (the "
            "summary may be in another language)")


def _conflicts_view(s: ResolvedScene) -> dict[str, Any]:
    """`conflicts` while assumptions contradict each other: a room too small for its fixtures, a robot wider
    than the aisles, fewer seats than people, a fixture taller than the ceiling."""
    from agentic_sim_world_gen.scene import conflicts

    r = conflicts.report(s)
    return {"conflicts": r} if r else {}


def _lang_view(s: ResolvedScene) -> dict[str, Any]:
    lang = scene_language(s)
    if lang is None:
        return {}
    return {"reply_language": lang, "reply_language_hint": language_hint(lang)}


def with_language(scene_dir: str | Path, r: Any) -> Any:
    """Add the user's language to a tool result that does not carry the scene status: check_in_isaac,
    view_fronts, compose_scene and the like answer in English JSON, and the note the agent wrote right after
    one ("Passed. Let me look at the screenshot.") came out in English. The two keys come first: at the
    end of a long result they were read last, after the English the note then copied."""
    if not isinstance(r, dict) or "reply_language" in r:
        return r
    try:
        lang = scene_language(core.load(scene_dir))
    except (OSError, ValueError, LookupError):
        return r
    if lang is None:
        return r
    return {"reply_language": lang, "reply_language_hint": language_hint(lang, short=True), **r}


def latest_language(out: str | Path | None = None) -> str | None:
    """The language of the scene saved last under `out` (default AGENTIC_SIM_WORLD_GEN_OUT): what a hook outside the
    conversation can know of the user's language (`agentic-sim-world-gen reply-language`)."""
    root = Path(out or os.environ.get("AGENTIC_SIM_WORLD_GEN_OUT") or "").expanduser()
    if not str(out or os.environ.get("AGENTIC_SIM_WORLD_GEN_OUT") or "") or not root.is_dir():
        return None
    files = sorted(root.glob("*/scene.resolved.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files[:3]:
        try:
            if lang := scene_language(core.load(f.parent)):
                return lang
        except (OSError, ValueError, LookupError):
            continue
    return None


def shown_pictures(s: ResolvedScene) -> list[dict[str, Any]]:
    """The asset's own printed pictures and screen images the scene shows: shop headers, POPs, posters,
    signage whose wording the agent has not chosen. One entry per image, with the objects showing it."""
    from agentic_sim_world_gen.layout.validate import screen_dark

    out: dict[str, dict[str, Any]] = {}
    for p in s.placements:
        o, a = s.obj(p.object_id), p.asset
        if a is None or not a.screens or o.screen is not None:
            continue
        dark = screen_dark(o, a, s.spec.room.place)
        for x in a.screens:
            if dark and x.get("kind") != "picture":
                continue  # compose paints this screen black
            vset, on = x.get("variant_set"), x.get("on")
            if vset and on is not None and o.variants.get(vset, on) != on:
                continue  # blank / off
            e = out.setdefault(x["image"], {
                "objects": [], "asset": a.name, "kind": x.get("kind", "screen"), "material": x["material"],
                "image": x["image"], **{k: x[k] for k in ("text", "lang", "audience") if x.get(k)},
                "places": x.get("places") or [],
                "blank": {vset: x.get("off_variant") or "Off"} if vset else None})
            if o.id not in e["objects"]:
                e["objects"].append(o.id)
    return list(out.values())


PICTURES_SEEN = "pictures_seen.json"  # images view_pictures has shown


def _seen_pictures(d: Path) -> set[str]:
    try:
        return set(json.loads((d / PICTURES_SEEN).read_text()))
    except (OSError, ValueError):
        return set()


def _picture_view(s: ResolvedScene, d: Path) -> dict[str, Any]:
    pics = shown_pictures(s)
    if not pics:
        return {}
    seen = _seen_pictures(d)
    pics = [{**x, "viewed": x["image"] in seen} for x in pics]
    unseen = [x for x in pics if not x["viewed"]]
    if not unseen:
        return {"pictures": pics}
    said = [f"{', '.join(x['objects'])}: \"{' / '.join(x['text'])}\"" for x in unseen if x.get("text")]
    return {"pictures": pics, "pictures_hint": (
        "these objects show the asset's own printed wording (section headers, POPs, posters, screens). Look at them "
        "with view_pictures and blank the ones that do not fit the request or the photos (a men's / women's section "
        "the user did not ask for, a genre, a language or region unlike the input photos): set_variants with each "
        "entry's `blank`, or set_screen with an image that fits" + (f". Wording: {'; '.join(said)}" if said else ""))}


THUMB_PX = 256  # a candidate or material thumbnail shown to the agent (some are 1024 px = 16 times the tokens)


PICTURE_PX = 512  # a printed picture: still readable wording at a third of the tokens of 768 px


def _shrink(img: bytes | None, max_px: int) -> bytes | None:
    """The image no larger than max_px on its long side (JPEG stays JPEG, the rest PNG); unreadable ones as they are."""
    import io

    from PIL import Image as PILImage

    if not img:
        return img
    try:
        im = PILImage.open(io.BytesIO(img))
        if max(im.size) <= max_px:
            return img
        jpeg = im.format == "JPEG"
        im.thumbnail((max_px, max_px))
        buf = io.BytesIO()
        if jpeg:
            im.convert("RGB").save(buf, "JPEG", quality=88)
        else:
            im.save(buf, "PNG")
        return buf.getvalue()
    except (OSError, ValueError):
        return img


def picture_images(scene: str | Path, max_px: int = PICTURE_PX) -> list[tuple[dict[str, Any], bytes | None]]:
    """(summary, PNG bytes or None) for each picture the scene shows, scaled down to max_px."""
    import io

    from PIL import Image as PILImage

    s = core.load(scene)
    pics = shown_pictures(s)
    core._event(scene, f"掲示物・画面の絵柄 {len(pics)} 件を確認中")
    d = core._resolved_path(scene).parent
    (d / PICTURES_SEEN).write_text(json.dumps(sorted(_seen_pictures(d) | {x["image"] for x in pics}), indent=1))
    out = []
    for x in pics:
        img = None
        try:
            im = PILImage.open(x["image"])
            im.thumbnail((max_px, max_px))
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "PNG")
            img = buf.getvalue()
        except OSError:
            pass
        out.append(({k: v for k, v in x.items() if k != "image"}, img))
    return out


def candidate_thumbnails(scene: str | Path, object_id: str, timeout_s: float = 20) -> list[tuple[dict[str, Any], bytes | None]]:
    """(short summary, PNG/JPEG bytes or None) for each candidate of one object."""
    from agentic_sim_world_gen.taste import fetch

    s = core.load(scene)
    p = core._placement(s, object_id)
    core._event(scene, f"{core._name(s, object_id)} の候補 {len(p.candidates)} 件をサムネイルで確認中", object_id)
    return [(core._short(c, i), _shrink(fetch(u, timeout_s), THUMB_PX) if (u := c.get("thumbnail_url")) else None)
            for i, c in enumerate(p.candidates)]


SHEET_TILE = 192  # px per candidate on a contact sheet


SHEET_OBJECTS = 8  # objects per view_candidates call when none are named


def _doubtful(s: ResolvedScene) -> list[str]:
    """Objects whose chosen asset deserves a look: a substitute, a weak match or one outside the size asked for."""
    out = []
    for p in s.placements:
        if not p.candidates:
            continue
        m = p.candidates[min(p.selected, len(p.candidates) - 1)].get("match") or {}
        if p.substitute or m.get("weak") or m.get("off_size") or m.get("off_place"):
            out.append(p.object_id)
    return out


def _sheet(images: list[bytes | None], selected: int | None, tile: int = SHEET_TILE) -> bytes | None:
    """One row of thumbnails, each with its candidate index in the corner; the selected one framed."""
    import io

    from PIL import Image as PILImage
    from PIL import ImageDraw

    if not any(images):
        return None
    sheet = PILImage.new("RGB", (tile * len(images), tile), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    for i, img in enumerate(images):
        x = i * tile
        try:
            im = PILImage.open(io.BytesIO(img)).convert("RGBA") if img else None
        except (OSError, ValueError):
            im = None
        if im is None:
            draw.rectangle((x + 8, 8, x + tile - 8, tile - 8), outline=(190, 190, 190))
            draw.line((x + 8, 8, x + tile - 8, tile - 8), fill=(190, 190, 190))
        else:
            im.thumbnail((tile - 8, tile - 8))
            back = PILImage.new("RGBA", im.size, (255, 255, 255, 255))
            sheet.paste(PILImage.alpha_composite(back, im).convert("RGB"),
                        (x + (tile - im.width) // 2, (tile - im.height) // 2))
        if i == selected:
            draw.rectangle((x + 1, 1, x + tile - 2, tile - 2), outline=(0, 120, 255), width=4)
        draw.rectangle((x + 4, 4, x + 30, 26), fill=(0, 0, 0))
        draw.text((x + 12, 9), str(i), fill=(255, 255, 255))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def candidate_sheets(scene: str | Path, object_ids: list[str] | None = None, timeout_s: float = 20,
                     limit: int = SHEET_OBJECTS) -> list[tuple[dict[str, Any], bytes | None]]:
    """Several objects' candidates in one call: per object (summary, one JPEG with all its candidates in a
    row, index in the corner, the selected one framed). object_ids None: the objects whose asset deserves a look
    (substitute, weak match, off size), at most `limit`; the summary of the last one says which were left out."""
    from agentic_sim_world_gen.taste import fetch

    s = core.load(scene)
    asked = object_ids is not None
    ids = list(dict.fromkeys(object_ids)) if asked else _doubtful(s)
    rest = [] if asked else ids[limit:]
    ids = ids if asked else ids[:limit]
    for i in ids:
        core._placement(s, i)
    if ids:
        core._event(scene, f"{len(ids)} 個の物の候補をサムネイルで確認中（{'、'.join(core._name(s, i) for i in ids[:4])}"
                      f"{' ほか' if len(ids) > 4 else ''}）", ids[0])
    out: list[tuple[dict[str, Any], bytes | None]] = []
    for i in ids:
        p = core._placement(s, i)
        info: dict[str, Any] = {"object": i, "selected": p.selected if p.candidates else None,
                                "candidates": [core._short(c, k) for k, c in enumerate(p.candidates)]}
        if p.substitute:
            info["substitute"] = True
        out.append((info, _sheet([fetch(u, timeout_s) if (u := c.get("thumbnail_url")) else None for c in p.candidates],
                                 info["selected"])))
    if not ids:
        out.append(({"objects": [], "hint": "no object has a doubtful asset (substitute, weak match, off size): "
                     "name the ones to look at with object_id"}, None))
    elif rest:
        out[-1][0]["not_shown"] = rest
    return out


def open_preview(scene: str | Path, browser: bool = True) -> dict[str, Any]:
    """Serve preview.html over local HTTP (it reloads itself on every change) and open it in the
    browser, unless a page for this scene is already open (it polls the server every second)."""
    from agentic_sim_world_gen.preview import server

    if not core._resolved_path(scene).exists():  # the scene is missing, not a page to open
        raise FileNotFoundError(f"{core._resolved_path(scene)} not found; create the scene first")
    d = core._resolved_path(scene).parent
    if not (d / "preview.html").exists():
        core._event(scene, "プレビューを開きました")
    url = server.url_for(d)
    out: dict[str, Any] = {"url": url, "already_open": server.page_is_open(d)}
    out["opened"] = bool(browser and not out["already_open"] and server.open_browser(url))
    if browser and not out["opened"] and not out["already_open"]:
        host, port = url.split("/")[2].split(":")
        out["hint"] = (f"no desktop browser here: open {url} yourself (over ssh: "
                       f"ssh -L {port}:{host}:{port} <this host>, then the same URL on your machine)")
    return out
