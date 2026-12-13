"""service: the mutate part (moved from service/__init__.py). Names defined in service/__init__.py are read through
`core` at call time, so `monkeypatch.setattr(service, ...)` reaches them; names of another submodule through that
module (`_photos.<name>`: `core.<name>` is the re-exported copy, which a patch of the module does not change). Names
defined here, and what this module imports (`solve`, `check`, ...), are looked up here: patch `service.mutate` for
those."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.layout.solver import solve
from agentic_sim_world_gen.layout.validate import check
from agentic_sim_world_gen.scene.spec import (
    Assumption,
    ObjectSpec,
    Placement,
    ResolvedScene,
    SceneSpec,
    check_zones,
    record_from_dict,
)
from agentic_sim_world_gen.service import edits as _edits
from agentic_sim_world_gen.service import fixes as _fixes
from agentic_sim_world_gen.service import isaac as _isaac
from agentic_sim_world_gen.service import read as _read

# --- mutate -----------------------------------------------------------------


def refresh(scene: str | Path) -> dict[str, Any]:
    """Re-render previews after scene.resolved.json was edited by hand."""
    return core._save(core.load(scene), core._resolved_path(scene).parent)


def create_scene(spec: SceneSpec | dict[str, Any], out_dir: str | Path, candidates: int = core.DEFAULT_CANDIDATES,
                 preferences: bool = True, room_given: bool = False) -> dict[str, Any]:
    """Preferences: apply the remembered preferences to what the spec leaves out.
    room_given: the spec was written by the user (CLI), so the room fields it sets are 指示どおり."""
    from agentic_sim_world_gen import preferences as prefs
    from agentic_sim_world_gen import progress
    from agentic_sim_world_gen.inputs import resolve

    spec = spec if isinstance(spec, SceneSpec) else SceneSpec.model_validate(spec)
    if room_given and "room_given" not in spec.model_fields_set:  # before the preferences fill the room in
        f = spec.room.model_fields_set
        spec.room_given = [k for k in ROOM_ITEMS if (k in f if k != "size" else {"width", "depth"} <= f)]
    check_zones(spec)  # before the asset search
    spec.inputs = [resolve(i, Path.cwd()) for i in spec.inputs]
    found = _room_words(spec, Path(out_dir).expanduser())
    progress.stage(1, 3, f"Searching assets ({len(spec.objects)} objects)")
    placements = []
    with core._searching(spec.objects, candidates):
        progress.stage(2, 3, "Choosing candidates for each object")
        for i, o in enumerate(spec.objects, 1):
            progress.item(i, len(spec.objects), o.id)
            placements.append(core._placement_for(o, candidates, spec.room.place, spec.room.height))
    for o, pl in zip(spec.objects, placements, strict=True):
        _edits._fit_generic_curtain(spec.room, o, pl)
    applied = prefs.apply(spec, placements) if preferences else []
    s = ResolvedScene(spec=spec, placements=placements)
    _default_fixtures(s, start=True)  # the place's ceiling fixtures, unless the spec decides them
    msg = f"シーンを作成：{len(placements)} 物体の候補を検索して配置" + (f"（前回の好み {len(applied)} 件）" if applied else "")
    if spec.room.density not in (None, "sparse"):
        msg += "。" + _apply_density(s, candidates)
    progress.stage(3, 3, "Solving the layout, saving and rendering previews")
    st = core._save(s, Path(out_dir).expanduser(), msg)
    if applied:
        st["preferences_applied"] = applied
    if found:
        st["surface_candidates"] = found
    return st


def _out_root(out: str | Path | None = None) -> Path:
    return Path(out or os.environ.get("AGENTIC_SIM_WORLD_GEN_OUT") or "~/agentic_sim_world_gen_scenes").expanduser()


def show_gallery(request: str = "", place: str | None = None, out: str | Path | None = None,
                 browser: bool = True) -> dict[str, Any]:
    """The examples and past scenes as a page to pick a start from: gallery.html under the output root,
    nearest first (the same place, the same family of places, words of the request). Returns the page's url, the
    nearest entries and `picked` (what the user clicked on the page since it was last shown)."""
    from agentic_sim_world_gen import gallery
    from agentic_sim_world_gen.preview import server
    from agentic_sim_world_gen.scene.questions import guess_place

    root = _out_root(out)
    root.mkdir(parents=True, exist_ok=True)
    place = place or guess_place(request)
    rows = gallery.rank(gallery.entries(root), place, request)
    gallery.write_page(root, rows, place)
    httpd = server.serve(root)
    host, port = httpd.server_address[:2]
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}/{gallery.PAGE}"
    keys = ("id", "title", "place", "size", "objects", "fixtures", "near")
    near = [r for r in rows if r.get("near")] or rows
    res: dict[str, Any] = {"url": url, "place": place, "entries": len(rows),
                           "near": [{k: r[k] for k in keys} for r in near[:gallery.NEAR]],
                           "picked": gallery.picked(root)}
    res["opened"] = bool(browser and server.open_browser(url))
    res["hint"] = ("show the url and name the near ones in a line each; the user picks on the page (`picked` on the "
                   "next show_gallery) or says one: start_from_example(<id>). None fits -> go on with create_scene")
    if not any(r.get("near") for r in rows):
        res["hint"] += "; nothing is near this place: say so, the list is everything there is"
    return res


def start_from_example(example: str | None = None, name: str | None = None, room: dict[str, Any] | None = None,
                       drop: list[str] | None = None, out: str | Path | None = None, **start: Any) -> dict[str, Any]:
    """Start a scene from a gallery entry: its SceneSpec under a new name, with `room` fields overridden
    (width, depth, height, place, name, floor, walls, lighting, ...) and the objects in `drop` left out, then
    start_scene. What came from the example (size, place, floor / walls / lighting, fixtures) is recorded as
    guesses with the basis 作例「…」から. example: an id from show_gallery; left out = what the user picked on
    the page."""
    from agentic_sim_world_gen import gallery

    root = _out_root(out)
    if not example:
        got = gallery.picked(root)
        if not got:
            raise ValueError("nothing picked on the gallery page yet: pass example=<id> (show_gallery lists them)")
        example = got["id"]
    spec = gallery.load_spec(example, root)
    title = spec.room.name if spec.room.name != "room" else spec.name
    data = spec.model_dump(mode="json", exclude_unset=True)  # unset stays unset: only what the example says is inherited
    data.setdefault("objects", [])
    data["assumptions"], data["inputs"] = [], []  # the source's own decisions and photos stay with it
    for k in ("notes", "requirements"):
        data.pop(k, None)
    changed = set(room or {})
    if changed & {"width", "depth"} and data["room"].get("plan"):
        raise ValueError("this example has a floor plan: its size comes from the plan (set_room / edit the plan after)")
    data["room"].update(room or {})
    if "fixtures" in changed:  # chosen here, not the example's place default
        data["room"].pop("fixtures_from", None)
    ids = {o["id"] for o in data["objects"]}
    if missing := [i for i in drop or [] if i not in ids]:
        raise ValueError(f"drop: no such object(s) {missing} in {example}")
    gone = set(drop or [])
    kept = []
    for o in data["objects"]:  # what stood on / in front of a dropped object goes with it
        lay = o.get("layout") or {}
        refs = {v for v in lay.values() if isinstance(v, str)} | {(o.get("fill") or {}).get("on")}
        if o["id"] in gone or refs & gone:
            gone.add(o["id"])
            continue
        kept.append(o)
    data["objects"] = kept
    base = name or "near_" + example.split(":", 1)[-1]
    data["name"] = base
    n = 2
    while not name and (root / data["name"]).exists():
        data["name"] = f"{base}_{n}"
        n += 1
    new = SceneSpec.model_validate(data)
    st = start_scene(new, root / new.name, **start)
    d = Path(st["scene_dir"])
    rows = gallery.inherited(new, title, changed)
    set_assumptions(d, rows)
    gallery.clear_pick(root)
    started = st.get("started", {})
    out_st = _read.status(d)
    out_st["started"] = started | {"from": {"example": example, "title": title, "inherited": [r["item"] for r in rows],
                                             "changed": sorted(changed), "dropped": sorted(gone)}}
    return out_st


START_STEPS = ("purpose", "windows", "preview", "draft")


NO_ISAAC = "Isaac Sim not found (ISAACSIM_PYTHON / ISAACSIM_PATH)"


def _has_isaac() -> bool:
    return _isaac.isaac_python() is not None or _isaac.live_available()


def _usd_fresh(d: Path) -> bool:
    from agentic_sim_world_gen.preview.page import STATE, scene_hash

    if not (d / "scene.usda").exists():
        return False
    try:
        made = (json.loads((d / STATE).read_text()).get("made_from") or {}).get("usd")
    except (OSError, ValueError):
        made = None
    return made == scene_hash(d)


def _check_brief(r: dict[str, Any]) -> dict[str, Any]:
    return {k: r[k] for k in ("verdict", "mode", "error", "screenshot", "gif", "report", "draw_load", "next") if r.get(k)}


def _draft_look(d: Path, draft: bool = True, **check: Any) -> dict[str, Any]:
    """Write the USD if it is not the scene as it is now, then look at it in Isaac Sim (draft: pictures only).
    Returns {usd, check} or {skipped: why}: open issues or layout options, a refused compose, no Isaac Sim."""
    st = _read.status(d)
    if st["issues"]:
        return {"skipped": f"{len(st['issues'])} issue(s): fix them first", "stopped": "issues"}
    if st.get("layout_options"):
        return {"skipped": "layout options are open: choose_layout first", "stopped": "layout_options"}
    out: dict[str, Any] = {}
    if not _usd_fresh(d):
        try:
            out["composed"] = bool(core.compose_scene(d))
        except ValueError as e:
            return {"skipped": f"compose_scene: {e}", "stopped": "compose"}
    out["usd"] = str(d / "scene.usda")
    if not _has_isaac():
        out["check"] = {"skipped": NO_ISAAC}
        return out
    out["check"] = _check_brief(_isaac.check_in_isaac(d, draft=draft, live=_isaac.live_available(), **check))
    return out


def start_scene(spec: SceneSpec | dict[str, Any], out_dir: str | Path, candidates: int = core.DEFAULT_CANDIDATES,
                preferences: bool = True, purpose: str | None = None, purpose_given: bool = False,
                skip: list[str] | None = None, browser: bool = True, drafts: str | None = None,
                robot_radius: float | None = None) -> dict[str, Any]:
    """create_scene and what always followed it, in one call: the purpose (the one given, else demo as a
    guess, unless the spec has one), windows for the window openings, the preview page, and the first draft (USD +
    a look in Isaac Sim without physics, when the layout has no issue). skip: names of START_STEPS to leave out.
    Returns the status after all of it, with `started` saying what each step did."""
    from agentic_sim_world_gen.scene import purpose as pp

    skip = list(skip or [])
    if bad := [k for k in skip if k not in START_STEPS]:
        raise ValueError(f"skip: unknown step(s) {bad}; one of {', '.join(START_STEPS)}")
    if purpose:
        pp.get(purpose)  # an unknown one fails before anything is searched
    first = create_scene(spec, out_dir, candidates, preferences)
    d = Path(first["scene_dir"])
    started: dict[str, Any] = {}
    if "purpose" not in skip:
        s = core.load(d)
        if purpose or s.spec.purpose is None:
            _read.set_purpose(d, purpose or "demo", robot_radius, given=bool(purpose) and purpose_given)
            started["purpose"] = (purpose or "demo") + ("" if purpose and purpose_given else " (a guess: say so)")
    if "windows" not in skip and any(o.kind == "window" for o in core.load(d).spec.room.openings):
        w = _edits.fill_windows(d)
        started["windows"] = {k: w[k] for k in ("added", "generated", "not_found", "not_found_hint") if w.get(k)} \
            or "nothing to add"
    if drafts:  # three plans to pick from instead of one draft in 3D
        try:
            got = _read.propose_drafts(d, None if drafts == "auto" else drafts)
            started["drafts"] = {"axis": got["layout_options"][0]["axis"], "options": [r["name"] for r in got["layout_options"]]}
        except ValueError as e:
            started["drafts"] = {"skipped": str(e)}
    if "preview" not in skip:
        started["preview"] = _read.open_preview(d, browser)
    if "draft" not in skip:
        if _read.status(d).get("conflicts"):  # ask which side wins before the pictures of a scene to be redone
            started["draft"] = {"skipped": "conflicting assumptions (status `conflicts`): ask its one question first",
                                "stopped": "conflicts"}
        else:
            started["draft"] = _draft_look(d)
    st = _read.status(d)
    for k in ("preferences_applied", "surface_candidates"):
        if k in first:
            st[k] = first[k]
    st["started"] = started
    return st


def finish(scene: str | Path, draft: bool = False, steps: int = 240, gif: bool = False, orbit: int = 24,
           force: bool = False) -> dict[str, Any]:
    """The closing steps in one call: write the USD if it is behind the scene, run the Isaac Sim check,
    measure the recorded request items again and report the licenses. Stops at the first thing that needs a fix
    (`stopped`: issues / layout_options / window_view / compare / compose / check) and says what in `next`.
    draft=True: only the USD and the pictures without physics (the first draft after fixing the layout).
    Without Isaac Sim the check is `skipped` and the rest still runs (`unverified`). Done, it lists what the
    report must name (`report_must_include`)."""
    d = core._resolved_path(scene).parent
    out: dict[str, Any] = {"scene_dir": str(d), "done": False}
    st0 = _read.status(d)
    last = st0.get("last_check") or {}
    if not draft and not st0["issues"] and not st0.get("layout_options") and (gate := _finish_gate(st0)):
        return {**out, **gate}
    if not draft and last.get("verdict") == "passed" and not last.get("stale") and _usd_fresh(d):
        look: dict[str, Any] = {"usd": str(d / "scene.usda"), "check": {"verdict": "passed", "reused": "the scene has "
                                "not changed since the last check"}}
    else:
        look = _draft_look(d, draft=draft, steps=steps, gif=gif, orbit=orbit, force=force)
    out.update({k: v for k, v in look.items() if k != "skipped"})
    if why := look.get("skipped"):
        out["next"] = why
        if look["stopped"] == "issues":
            out["issues"] = _read.status(d)["issues"]
        return out
    verdict = look["check"].get("verdict")
    if verdict in ("failed", "needs_fix"):
        out["stopped"] = "check"
        out["next"] = look["check"].get("next") or f"the check {verdict}: {look['check'].get('error')}"
        return out
    if draft:
        out["next"] = ("a first draft, physics not checked: show it to the user (check.png, the preview page); "
                       "after they agree, finish() runs the full check and the rest")
        return out
    s = core.load(d)
    if s.spec.requirements:
        st = _fixes.check_request(d)
        out["requirements_summary"] = st["requirements_summary"]
        out["requirements_open"] = [r for r in st["requirements"] if r["status"] != "met"]
    else:
        out["requirements_hint"] = ("no request items recorded: check_request(requirements=[...]) with what the "
                                    "user asked for, once, to measure them")
    lic = core.license_brief(core.license_report(d))
    out["licenses"] = {k: lic[k] for k in ("objects", "attribution_lines", "warnings", "file") if lic.get(k)}
    if "skipped" in look["check"]:
        out["unverified"] = ["physics (no Isaac Sim on this machine): say so, do not call the scene checked"]
    unmet = [r for r in out.get("requirements_open", []) if r["status"] == "unmet"]
    out["done"] = not unmet
    if must := _report_must_include(d):
        out["report_must_include"] = must
    out["next"] = (f"{len(unmet)} request item(s) not met (requirements_open): fix them and finish again, or tell "
                   "the user why not" if unmet else
                   "report to the user: what was made, the substitutes, the licenses (warnings first)"
                   + (", and that physics was not checked" if "unverified" in out else "")
                   + ("; name every item of report_must_include in the report" if must else ""))
    return out


def _finish_gate(st: dict[str, Any]) -> dict[str, Any] | None:
    """What finish stops on besides issues: hints the agent read past to the end of a run. Windows onto a
    gray void with no site and no recorded window_view assumption; photos not compared with the scene as it is,
    while the compare budget lasts and Isaac Sim is at hand."""
    if (st.get("window_view") or {}).get("stops_finish"):
        return {"stopped": "window_view", "window_view": st["window_view"], "next": st["window_view_hint"]}
    pc = st.get("photo_compare") or {}
    if pc.get("stops_finish") and _isaac.isaac_python() is not None:  # a live connection cannot render the photos
        return {"stopped": "compare", "photo_compare": pc,
                "next": (st.get("photo_compare_hint") or "") + ". Then finish again"}
    return None


def _empty_windows(s: ResolvedScene) -> list[str]:
    """The window openings with no window asset in them, and the ones with no curtain / blind where the scene has
    covers (a home, or another window got one). Read from the spec, not from the not-found log: the log can
    be off (AGENTIC_SIM_WORLD_GEN_MISSING=0) or kept in another machine's cache."""
    from agentic_sim_world_gen.layout.room import RoomGeometry

    have_win = {o.opening for o in s.spec.objects if o.opening}
    have_cover = {o.covers for o in s.spec.objects if o.covers}
    covered = s.spec.room.place in (None, "home") or bool(have_cover)
    out = []
    for w in RoomGeometry(s.spec.room).walls:
        for op in w.openings:
            if op.kind != "window":
                continue
            if op.id not in have_win:
                out.append(f"window ({op.id})")
            if covered and op.id not in have_cover and _edits.cover_query(op, w.height, "curtain"):
                out.append(f"curtain / blind ({op.id})")
    return out


def _report_must_include(d: Path) -> dict[str, Any]:
    """What the final report has to name (a run left 18 usability warnings and its report said nothing of
    them): the usability warnings by kind, the substitutes (decor too), the decor left out, the window openings
    left empty and the floor furniture no photo located."""
    full = _read.status(d)
    st = _read.brief(full)
    out: dict[str, Any] = {}
    if u := st.get("usability"):
        kinds: dict[str, int] = {}
        for r in u:
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        out["usability"] = {"count": len(u), "kinds": kinds}
    subs = [f"{x['id']}: {x['nearest']}" if x.get("nearest") else x["id"] for x in st.get("substitute") or []]
    for o in full.get("objects") or []:  # a weak match among the decor is a substitute too
        if o.get("decor") and o.get("substitute") and o.get("selected") is not None and o.get("candidates"):
            subs.append(f"{o['id']}: {o['candidates'][o['selected']].get('name')}")
    if subs:
        out["substitutes"] = subs
    if rows := st.get("decor_skipped"):
        out["decor_skipped"] = [f"{r['label']} ({r['reason']})" for r in rows]
    if win := _empty_windows(core.load(d)):
        out["windows_not_found"] = win
    if unlocated := (st.get("photo_placement") or {}).get("unlocated"):
        out["unlocated"] = unlocated
    return out


def _room_words(spec: SceneSpec, d: Path) -> dict[str, Any]:
    """Words given for the floor / walls / ceiling / zone floors in a new spec: searched like set_room does
    (the best material is applied, the candidates go to surfaces.json). Nothing found: the field's default (the
    ceiling stays on, by place), noted in the returned candidates."""
    from agentic_sim_world_gen.scene.looks import is_words
    from agentic_sim_world_gen.scene.spec import Room
    from agentic_sim_world_gen.scene.walls import is_per_wall

    data, found = spec.room.model_dump(), {}

    def search(target: str, words: str) -> Any:
        got, found[target] = _edits._material_query(d, target, words, None)
        return got

    for target in ("floor", "walls", "ceiling"):
        if is_words(v := data[target]):
            got = search(target, v)
            data[target] = got if got is not None else True if target == "ceiling" else Room.model_fields[target].default
    if is_per_wall(data["walls"]):
        walls = {}
        for k, v in data["walls"].items():
            got = search(f"walls:{k}", v) if is_words(v) else v
            if got is not None:
                walls[k] = got
        data["walls"] = walls or Room.model_fields["walls"].default
    zones = {}
    for zid, v in (data.get("zone_floors") or {}).items():
        got = search(f"floor:{zid}", v) if v != "room" and is_words(v) else v
        if got is not None:
            zones[zid] = got
    data["zone_floors"] = zones
    if found:  # only the fields the spec gave: the rest stay open for the remembered preferences
        spec.room = Room.model_validate({k: v for k, v in data.items() if k in spec.room.model_fields_set})
    return found


def _problems(s: ResolvedScene) -> set[tuple[str, tuple[str, ...]]]:
    """Issues and usability warnings as comparable keys: added decor must not make either worse."""
    from agentic_sim_world_gen.layout.usability import usability

    core._ensure_shelves(s)
    out = {(i.kind, tuple(sorted(i.objects))) for i in solve(s) + check(s)}
    try:
        out |= {("~" + i.kind, tuple(sorted(i.objects))) for i in usability(s)}
    except Exception:
        pass
    return out


def _drop(s: ResolvedScene, ids: set[str]) -> None:
    s.spec.objects = [o for o in s.spec.objects if o.id not in ids]
    s.placements = [p for p in s.placements if p.object_id not in ids]
    s.spec.assumptions = [a for a in s.spec.assumptions if a.object not in ids]
    s.spec.decor_skipped = [k for k in s.spec.decor_skipped if k.host not in ids]


def _bodies(s: ResolvedScene) -> int:
    """Objects Isaac Sim will simulate: one per array unit, one per shelf product (fill slots, after solve;
    static display stock, Fill.physics, does not count)."""
    from agentic_sim_world_gen.layout.array import n_units

    n = 0
    for o in s.spec.objects:
        if o.fill is not None:
            n += sum(1 for slot in o.fill.slots if o.fill.simulated(slot[0]))
        elif o.array is not None:
            n += n_units(o)
        else:
            n += 1
    return n


def _units(o: ObjectSpec) -> int:
    """Copies of the asset object `o` puts in the USD: fill slots (static stock too), array units, or one."""
    from agentic_sim_world_gen.layout.array import n_units

    if o.fill is not None:
        return len(o.fill.slots)
    if o.array is not None:
        return n_units(o)
    return 1


def _faces(a: AssetRecord | None) -> int:
    from agentic_sim_world_gen.scene import decor

    return decor.UNKNOWN_FACES if a is None or a.polygons is None else a.polygons


def _drawn(s: ResolvedScene) -> list[tuple[int, str, int, int]]:
    """(faces in all, object id, copies, faces of one) per object, heaviest first: what Isaac Sim has to hold
    (instancing does not save it: 1600 scanned toys of 0.86 M faces ran 31 GB out)."""
    assets = {p.object_id: p.asset for p in s.placements}
    rows = [(_units(o) * _faces(assets.get(o.id)), o.id, _units(o), _faces(assets.get(o.id))) for o in s.spec.objects]
    return sorted(rows, reverse=True)


def _free_levels(s: ResolvedScene, host: str, hang: bool = False) -> list[int]:
    """Shelf levels of fixture `host` that hold no product (fill slots are named <unit>_l<level>...); hang: its
    hook rows with a free hook that hold none (<unit>_h<row>...)."""
    import re

    from agentic_sim_world_gen.layout.fill import hook_rows, levels

    a = next((p.asset for p in s.placements if p.object_id == host), None)
    if a is None:
        return []
    used = {int(m.group(1)) for o in s.spec.objects if o.fill is not None and o.fill.on == host
            for n, *_ in o.fill.slots if (m := re.search(r"_h(\d+)" if hang else r"_l(\d+)", n))}
    if hang:
        return [i for i, r in enumerate(hook_rows(a.hooks or [])) if i not in used and any(not k["busy"] for k in r)]
    return [i for i in range(len(levels(a.shelves or []))) if i not in used]


def _apply_density(s: ResolvedScene, candidates: int = core.DEFAULT_CANDIDATES) -> str:
    """Re-make the decor objects for Room.density: drop the old ones, then add each planned item at the
    first spot that adds no problem; items with no proper asset (only substitutes) or no free spot are left out
    and kept in SceneSpec.decor_skipped with the reason.
    Each one added is recorded as a guessed assumption (「生活感のため追加」) so the user can take it out."""
    from agentic_sim_world_gen.scene import decor

    _drop(s, {o.id for o in s.spec.objects if o.decor})
    s.spec.decor_skipped = []
    density = s.spec.room.density
    core._ensure_shelves(s)  # the plan needs the fixtures' boards
    items = decor.plan(s, density)
    added, skipped = _add_decor(s, items, candidates)
    if decor._rank(density):
        from agentic_sim_world_gen.scene.spec import DecorSkip

        kindless = [DecorSkip(label=f"陳列（{o.label or o.id}）", host=o.id, reason="no_kind")
                    for o in decor.unstocked(s, items)]
        s.spec.decor_skipped += kindless
        skipped += kindless
    msg = f"生活感「{decor.DENSITY_JA.get(density or 'sparse', density)}」：小物 {len(added)} 点を追加"
    return msg + _skipped_text(skipped)


SKIP_JA = {"no_asset": "素材なし", "no_spot": "置き場所なし", "crowded": "物が多すぎる", "no_kind": "業種が分からない",
           "heavy": "重い素材しかない"}


def _skipped_text(skipped: list[Any]) -> str:
    if not skipped:
        return ""
    words = [f"{k.label}（{SKIP_JA[k.reason]}" + (f"：{k.blockers[0]}" if k.blockers else "") + "）" for k in skipped]
    return f"、{len(words)} 点は見送り（" + "・".join(words[:6]) + ("…" if len(words) > 6 else "") + "）"


def _host_problems(problems: set[tuple[str, tuple[str, ...]]], host: str | None) -> list[str]:
    """The problems that touch this host (or one of its array units), as 'kind: a, b'."""
    if host is None:
        return []
    mine = [(k, objs) for k, objs in problems if k != "~empty_shelves"  # what the stock itself fixes
            and any(o == host or o.startswith(host + ".") for o in objs)]
    return [f"{k.lstrip('~')}: {', '.join(objs)}" for k, objs in sorted(mine)]


def _add_decor(s: ResolvedScene, items: list[Any], candidates: int = core.DEFAULT_CANDIDATES) -> tuple[list[ObjectSpec], list[Any]]:
    """Add each item at its first spot that adds no problem; the rest go to SceneSpec.decor_skipped."""
    from agentic_sim_world_gen.scene import decor
    from agentic_sim_world_gen.scene.spec import DecorSkip

    base = _problems(s)
    added, skipped = [], []
    found: dict[tuple, Any] = {}

    need = decor.stock_words(s)

    def placement(t: ObjectSpec):
        key = (t.query, tuple(t.alt_queries), t.min_size, t.max_size, t.fill is not None)
        if key not in found:
            p = core._placement_for(t, candidates, s.spec.room.place)
            if t.fill is not None:  # stock the shop's own kind of goods only
                goods = t.query in s.spec.room.goods
                p.candidates = [c for c in p.candidates if decor.fits_words(need, r := record_from_dict(c))
                                and (not goods or decor.fits_goods(t.query, s.spec.room, r))]
                p.selected = 0  # the light start picked from the unfiltered list: _light_stock picks again
            found[key] = core._light_stock(p) if t.fill is not None else (p, False)
        return found[key][0]

    def heavy(t: ObjectSpec) -> bool:
        placement(t)
        return found[(t.query, tuple(t.alt_queries), t.min_size, t.max_size, t.fill is not None)][1]

    for item in items:
        if item.rest:  # the fixture's levels no product took
            free = _free_levels(s, item.host, item.tries[0].fill.hang)
            if not free:
                continue
            for t in item.tries:
                t.fill.levels = free
        p = placement(item.tries[0])
        if not item.rest and (p.asset is None or p.substitute):
            skipped.append(DecorSkip(label=item.label, host=item.host, reason="no_asset"))
            continue
        if not item.rest and heavy(item.tries[0]):
            skipped.append(DecorSkip(label=item.label, host=item.host, reason="heavy"))
            continue
        crowded = False
        for t in item.tries:
            if any(o.id == t.id for o in s.spec.objects):
                break  # same id already added (two hosts named alike): keep the first
            p = placement(t)
            if p.asset is None or p.substitute or heavy(t):
                continue
            a = p.asset
            if item.host is not None and t.layout is not None and t.layout.on:
                host = s.obj(item.host)
                ha = next(q.asset for q in s.placements if q.object_id == host.id)
                decor.match_array(t, a, host, ha)
            s.spec.objects.append(t)
            s.placements.append(p.model_copy(deep=True, update={"object_id": t.id}))
            if _problems(s) - base or (t.fill is not None and not t.fill.slots):
                _drop(s, {t.id})
                continue
            if _bodies(s) > decor.BODY_BUDGET or sum(r[0] for r in _drawn(s)) > decor.DRAW_BUDGET:
                _drop(s, {t.id})
                crowded = True
                continue
            added.append(t)
            break
        else:
            # the host's own problems (it overlaps a neighbour, stands outside the room) block the spots on it:
            # kept, so the item is tried again once they are fixed (_retry_decor). Leftover levels are not kept.
            if not item.rest:
                skipped.append(DecorSkip(label=item.label, host=item.host, reason="crowded" if crowded else "no_spot",
                                         blockers=[] if crowded else _host_problems(base, item.host)))
    for o in added:
        s.spec.assumptions.append(Assumption(item="追加", value=o.label or o.query, given=False, basis=decor.BASIS,
                                             object=o.id))
    s.spec.decor_skipped += skipped
    return added, skipped


def _retryable(s: ResolvedScene, problems: set[tuple[str, tuple[str, ...]]] | None = None) -> list[Any]:
    """Skipped decor whose host had problems then and has lost one of them now (the agent fixed the layout).
    A retry that fails again records the problems left, so it is tried once per fix, not on every save."""
    from agentic_sim_world_gen.scene import decor

    if decor._rank(s.spec.room.density) == 0:
        return []
    ids = {o.id for o in s.spec.objects}
    waiting = [k for k in s.spec.decor_skipped if k.reason == "no_spot" and k.blockers and k.host in ids]
    if not waiting:
        return []
    problems = _problems(s) if problems is None else problems
    return [k for k in waiting if set(k.blockers) - set(_host_problems(problems, k.host))]


def _retry_decor(s: ResolvedScene, candidates: int = core.DEFAULT_CANDIDATES) -> str:
    """Try again the decor left out only because its host had problems, now fixed. Other decor (and decor
    the user removed) is left as it is."""
    from agentic_sim_world_gen.scene import decor

    ready = _retryable(s)
    if not ready:
        return ""
    keys = {(k.host, k.label) for k in ready}
    s.spec.decor_skipped = [k for k in s.spec.decor_skipped if (k.host, k.label) not in keys]
    core._ensure_shelves(s)
    items = [i for i in decor.plan(s, s.spec.room.density) if (i.host, i.label) in keys]
    added, skipped = _add_decor(s, items)
    if not added and not skipped:
        return ""
    return f"。小物を追加し直し：{len(added)} 点" + _skipped_text(skipped)


def _decor_for(s: ResolvedScene, hosts: set[str], candidates: int = core.DEFAULT_CANDIDATES) -> str:
    """Decor for objects added (or given another asset) after Room.density made the rest (a shelf removed
    and added again, or swapped for one that holds the products, stayed empty). Their old skip records go;
    decor already on them stays (the same id is not added twice)."""
    from agentic_sim_world_gen.scene import decor
    from agentic_sim_world_gen.scene.spec import DecorSkip

    if decor._rank(s.spec.room.density) == 0:
        return ""
    hosts = {o.id for o in s.spec.objects if o.id in hosts and not o.decor}
    if not hosts:
        return ""
    s.spec.decor_skipped = [k for k in s.spec.decor_skipped if k.host not in hosts]
    core._ensure_shelves(s)
    plan = decor.plan(s, s.spec.room.density)
    items = [i for i in plan if i.host in hosts]
    added, skipped = _add_decor(s, items, candidates)
    kindless = [DecorSkip(label=f"陳列（{o.label or o.id}）", host=o.id, reason="no_kind")
                for o in decor.unstocked(s, plan) if o.id in hosts]
    s.spec.decor_skipped += kindless
    skipped += kindless
    if not added and not skipped:
        return ""
    return f"。小物を追加：{len(added)} 点" + _skipped_text(skipped)


def get_preferences(place: str | None = None) -> dict[str, Any]:
    """The remembered preferences: `defaults` (2+ scenes agree; create_scene applies them to what the
    spec leaves out) and `pending` (seen once). place: only the room items of that place."""
    from agentic_sim_world_gen import preferences as prefs

    return prefs.preferences(place)


def forget_preference(item: str | None = None, target: str | None = None) -> dict[str, Any]:
    """Forget remembered preferences: one item (lighting, lighting_scale, floor, walls, gap, aisle, spacing, asset),
    optionally only one target ("place:home", "chair", "office chair"); item None / "all" forgets everything."""
    from agentic_sim_world_gen import preferences as prefs

    return prefs.forget(item, target)


def _learn(correction: bool, item: str, target: str | None, scene_dir: Path, before: Any, after: Any,
           label: str | None = None) -> None:
    """Remember a correction the user asked for (correction=True) or made on the preview page."""
    from agentic_sim_world_gen import preferences as prefs

    if not target or not (correction or core.ACTOR.get() == "preview"):
        return
    try:
        prefs.observe(item, target, scene_dir, before, after, label)
    except Exception:  # remembering must never break the edit itself
        pass


def set_assumptions(scene: str | Path, assumptions: list[Assumption | dict[str, Any]], replace: bool = False,
                    remove: list[str] | None = None) -> dict[str, Any]:
    """Record the decisions behind the scene. Rows with the same (object, item) are replaced; replace=True
    drops the old list first. remove: items to drop ("<item>" for the room, "<object>:<item>" for an object)."""
    s = core.load(scene)
    rows = [a if isinstance(a, Assumption) else Assumption.model_validate(a) for a in assumptions]
    old = [] if replace else list(s.spec.assumptions)
    keys = {a.key() for a in rows}
    gone = set()
    for r in remove or []:
        obj, _, item = r.rpartition(":")
        gone.add((obj or None, item.strip().lower()))
    prev = {a.key(): a for a in old}
    for a in rows:
        a.feedback = None  # re-recording a row answers the user's feedback on it
        a.review = None  # and settles a row marked for review
        a.auto = False
        if not a.options and a.key() in prev:
            a.options = list(prev[a.key()].options)
    s.spec.assumptions = [a for a in old if a.key() not in keys and a.key() not in gone] + rows
    mine = [a for a in s.spec.assumptions if not a.auto]  # without the rows the service writes itself
    guessed = sum(not a.given for a in mine)
    out = core._save(s, core._resolved_path(scene).parent, f"仮定を記録：{len(mine)} 項目（推測 {guessed}）")
    # The preview shows the item as written; a Japanese user read 「pink wall」
    from agentic_sim_world_gen.preview.page import ITEM_JA

    english = [a.item for a in rows if not _read.JA.search(a.item) and a.item.strip().lower() not in ITEM_JA]
    if english and _read.scene_language(s) == "ja":
        out["hint"] = ((out["hint"] + " ") if out.get("hint") else "") + (
            f"items {english} are shown as written on the preview: write the item in the user's language "
            "(壁の色, not 'pink wall'), set_assumptions again with the same object and remove the old item")
    return out


def assumption_feedback(scene: str | Path, item: str, text: str, object: str | None = None) -> dict[str, Any]:
    """The user says an assumption row is wrong (preview page): keep their words on the row until the
    agent re-records it. Empty text withdraws the feedback. The scene itself is not changed here."""
    from datetime import datetime

    from agentic_sim_world_gen.preview.page import item_ja
    from agentic_sim_world_gen.scene.spec import AssumptionFeedback

    s = core.load(scene)
    key = (object or None, item.strip().lower())
    row = next((a for a in s.spec.assumptions if a.key() == key), None)
    if row is None:
        raise ValueError(f"no assumption '{item}'" + (f" for '{object}'" if object else ""))
    names = {o.id: o.label or o.id for o in s.spec.objects}
    label = (names.get(row.object, row.object) + "：" if row.object else "") + item_ja(row.item)
    text = " ".join(text.split())[:500]
    if text:
        row.feedback = AssumptionFeedback(text=text, at=datetime.now(UTC).isoformat(timespec="seconds"))
        msg = f"{core.FEEDBACK_EVENT}{label}：「{text}」"
    else:
        row.feedback = None
        msg = f"{core.FEEDBACK_EVENT}{label}：指摘を取り消し"
    return core._save(s, core._resolved_path(scene).parent, msg, focus=row.object)


def add_note(scene: str | Path, text: str, position: tuple[float, float] | list[float] | None = None,
             object: str | None = None, view: str = "plan", frame: int | None = None, u: float | None = None,
             v: float | None = None, aspect: float | None = None) -> dict[str, Any]:
    """The user writes at a spot on the preview: on the top view (position, and the object clicked if any)
    or on a frame of the check's orbit viewer (frame, u / v = 0..1 from the image's top left, aspect = width /
    height), which is turned into the spot by the frame's camera. Kept for the agent until resolve_notes."""
    from datetime import datetime

    from agentic_sim_world_gen import notes as nt
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.scene.spec import Note

    s = core.load(scene)
    d = core._resolved_path(scene).parent
    text = " ".join(text.split())[:500]
    if not text:
        raise ValueError("empty note")
    if view == "3d":
        try:
            cams = (json.loads((d / "check.json").read_text()).get("orbit") or {}).get("cameras") or []
        except (OSError, ValueError):
            cams = []
        if frame is None or not 0 <= frame < len(cams) or cams[frame] is None or None in (u, v, aspect):
            raise ValueError("no camera for that view: write on the top view")
        spot = nt.hit(s, *nt.camera_ray(cams[frame], float(u), float(v), float(aspect)))
        if spot is None:
            raise ValueError("that spot is not on the floor or an object")
    elif position is not None:
        spot = nt.at_spot(s, float(position[0]), float(position[1]))
        if object:  # the object drawn there on the page (its footprint may be under another one)
            spot["object"] = object
    else:
        raise ValueError("no position")
    x0, y0, x1, y1 = RoomGeometry(s.spec.room).bounds
    if not (x0 - 0.05 <= spot["position"][0] <= x1 + 0.05 and y0 - 0.05 <= spot["position"][1] <= y1 + 0.05):
        raise ValueError("that spot is outside the room")
    n = 1 + max((int(x.id[1:]) for x in s.spec.notes if x.id[1:].isdigit()), default=0)
    note = Note(id=f"n{n}", text=text, view="3d" if view == "3d" else "plan", frame=frame if view == "3d" else None,
                at=datetime.now(UTC).isoformat(timespec="seconds"), **spot)
    s.spec.notes.append(note)
    return core._save(s, d, f"{core.NOTE_EVENT}{n}（{nt.where_ja(s, note)}）：「{text}」", focus=(note.object or "").split(".")[0] or None)


def resolve_notes(scene: str | Path, ids: list[str], reply: str | None = None) -> dict[str, Any]:
    """Drop notes the agent has handled (or the user withdraws on the page); `reply` goes in the history."""
    s = core.load(scene)
    want = {i.strip() for i in ids}
    gone = [x for x in s.spec.notes if x.id in want]
    if missing := want - {x.id for x in gone}:
        raise ValueError(f"no note {', '.join(sorted(missing))} (notes: {', '.join(x.id for x in s.spec.notes) or 'none'})")
    s.spec.notes = [x for x in s.spec.notes if x.id not in want]
    nums = "・".join(x.id[1:] for x in gone)
    if core.ACTOR.get() == "preview":
        msg = f"{core.NOTE_EVENT}{nums} を取り消し"
    else:
        msg = f"{core.NOTE_EVENT}{nums} に対応" + (f"：{' '.join(reply.split())[:200]}" if reply and reply.strip() else "")
    return core._save(s, core._resolved_path(scene).parent, msg)


def _notes_view(s: ResolvedScene) -> dict[str, Any]:
    """Notes the user wrote on the preview that the agent has not handled yet."""
    from agentic_sim_world_gen import notes as nt

    if not s.spec.notes:
        return {}
    rows = []
    for x in s.spec.notes:
        r = x.model_dump(exclude_none=True, exclude={"at"})
        r["where"] = nt.where_ja(s, x)
        if x.position is not None:
            if near := nt.near(s, *x.position, skip=x.object):
                r["near"] = near
        rows.append(r)
    return {"notes": rows, "notes_hint":
            "the user wrote these at spots on the preview (position in meters; object = what is at the spot; near = "
            "objects close by). Act on each as its words say (「ここに棚」= put one there, 「狭い」= make room there), "
            "then resolve_notes(ids, reply) with a short Japanese reply; ask in chat only if one is unclear"}


FIXTURE_BASIS = "場所の標準の天井照明"  # basis of the row _default_fixtures records


FIXTURE_ITEM = "照明器具"  # its item (exact; a shop's "fixtures" rows are its store fixtures)


# an object hung from the ceiling that is a light fixture itself (a photo's fluorescent rows, the konbini's base
# lights): with one the room keeps the preset's bare lights; emergency lights and exit signs are not one
CEILING_LIGHT_RE = re.compile(
    r"lamp|luminaire|fluorescent|troffer|chandelier|pendant|\blights?\b|light(?:s|ing)? ?(?:fixture|strip|bar|panel)|"
    r"(?:down|spot|track|ceiling|base|panel|linear|recessed|strip|tube|bay)[ _-]?lights?|照明|蛍光灯|ライト|シャンデリア|ペンダント", re.IGNORECASE)


NOT_CEILING_LIGHT_RE = re.compile(r"emergency|\bexit\b|\bsigns?\b|signage|非常|誘導灯", re.IGNORECASE)


def _is_ceiling_light(o: ObjectSpec, p: Placement | None) -> bool:
    """An object with layout.ceiling whose words (or selected asset) say it is a light fixture."""
    if o.layout is None or not o.layout.ceiling:
        return False
    rec = p.asset if p is not None else None
    words = " ".join(filter(None, [o.id, o.label, o.query, *(o.alt_queries or []),
                                   rec.name if rec else None, rec.semantic_class if rec else None]))
    words = re.sub(r"(?<=[a-z])(?=[A-Z])|_", " ", words)  # sm_lighting_taskLight -> sm lighting task Light
    return bool(CEILING_LIGHT_RE.search(words)) and not NOT_CEILING_LIGHT_RE.search(words)


def _default_fixtures(s: ResolvedScene, start: bool = False) -> str:
    """an office / classroom / shop ... under a ceiling has the fixtures of its place (fixtures.place_default)
    while Room.fixtures_from is "place": swapped when the place changes, taken back without a ceiling or when light
    fixtures are placed as objects, with a guessed assumption row (FIXTURE_ITEM). start: a new scene, or its place /
    ceiling just changed: the service takes the fixtures over when nobody decided them (no fixtures, no
    fixtures_from). Chosen fixtures and fixtures false (fixtures_from none) are left alone. Returns the line for
    the change log."""
    from agentic_sim_world_gen.preview.changes import FIXTURE_JA
    from agentic_sim_world_gen.scene.fixtures import place_default

    room = s.spec.room
    if start and room.fixtures is None and room.fixtures_from is None:
        room.fixtures_from = "place"
    ours = [a for a in s.spec.assumptions
            if a.object is None and a.item == FIXTURE_ITEM and (a.basis or "").startswith(FIXTURE_BASIS)]
    if room.fixtures_from != "place":
        s.spec.assumptions = [a for a in s.spec.assumptions if a not in ours]
        return ""
    by_id = {p.object_id: p for p in s.placements}
    lights = any(_is_ceiling_light(o, by_id.get(o.id)) for o in s.spec.objects)
    want = None if lights else place_default(room)
    s.spec.assumptions = [a for a in s.spec.assumptions if a not in ours]
    if want is not None:
        s.spec.assumptions.append(Assumption(item=FIXTURE_ITEM, value=FIXTURE_JA.get(want.kind, want.kind),
                                             basis=f"{FIXTURE_BASIS}（{room.place}）"))
    if want == room.fixtures:
        return ""
    had = room.fixtures
    room.fixtures = want
    if want is None:
        return "。天井照明の器具を外した（" + ("器具を物として置いたため" if lights else "場所・天井から") + "）" if had else ""
    return f"。天井照明の器具：{FIXTURE_JA.get(want.kind, want.kind)}（場所の標準）"


AUTO_BASIS = "自動（配置から）"  # basis of the rows _auto_assumptions writes


ROOM_ITEMS = ("size", "place", "floor", "walls", "lighting")  # what every scene decides about the room


_ITEM_WORDS = {"size": ("size", "dimension", "寸法", "広さ", "サイズ", "大きさ", "畳"), "place": ("place", "場所", "種類", "業種"),
               "floor": ("floor", "床"), "walls": ("wall", "壁"), "lighting": ("light", "照明", "明るさ")}


def _surface_words(v: Any) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return "、".join(f"{k}: {_surface_words(x)}" for k, x in v.items())
    return str(getattr(v, "name", None) or getattr(v, "material", None) or getattr(v, "color", None) or "指定の素材")


def _object_words(o: ObjectSpec, p: Placement) -> str:
    """One object as it stands, for its automatic assumption row: asset, size, count, position, facing."""
    a = p.asset
    if a is None:
        return "アセットなし"
    parts = [a.name, " × ".join(f"{v:.2f}" for v in a.size_m) + " m"]
    if (n := _units(o)) > 1:
        parts.append(f"{n} 個")
    if o.position is not None:
        parts.append(f"位置 ({o.position[0]:.2f}, {o.position[1]:.2f})")
    if (f := _read._facing_view(o, p).get("facing_deg")) is not None:
        parts.append(f"向き {f:g}°")
    return "、".join(parts)
