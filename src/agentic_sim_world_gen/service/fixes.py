"""service: the fixes that need no judgement (moved from service/__init__.py). Names defined in service/__init__.py are
read through `core` at call time, so `monkeypatch.setattr(service, ...)` reaches them; names of another submodule
through that module (`_photos.<name>`: `core.<name>` is the re-exported copy, which a patch of the module does not
change). Names defined here, and what this module imports (`solve`, `check`, ...), are looked up here: patch
`service.fixes` for those."""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.layout.solver import solve
from agentic_sim_world_gen.layout.validate import check
from agentic_sim_world_gen.scene.spec import Assumption, Layout, Requirement, ResolvedScene
from agentic_sim_world_gen.service import edits as _edits
from agentic_sim_world_gen.service import mutate as _mutate

# --- fixes that need no judgement ------------------------------------------------------------------------
AUTO_FIX_KINDS = ("too_close", "tips_over", "narrow_aisle")  # the order they are tried in


AUTO_FIX_TRIALS = 12  # layouts tried per save (each is a solve + check + usability)


AUTO_FIX_EXTRA = (0.0, 0.05, 0.1)  # a narrow aisle is measured on a grid: try a little more when the first is short


AUTO_FIX_ITEM = "自動で直した"  # item of the assumption row a fix leaves on its object


HANG_ABOVE = 0.05  # a TV hung behind its stand: this far above the stand's top [m]


PLACED_WORDS = ("position", "place", "layout", "wall", "facing", "aisle", "spacing", "位置", "場所", "配置", "壁", "向き",
                "通路", "間隔")  # a given assumption about one of these says the user put the object there


FIX_WHY = {"too_close": "関節のある椅子どうしが触れていた", "tips_over": "足が無く台の上で倒れる", "narrow_aisle": "通路が狭かった"}


def auto_fix_on(s: ResolvedScene) -> bool:
    return s.spec.auto_fix and os.environ.get("AGENTIC_SIM_WORLD_GEN_AUTO_FIX", "1") != "0" and core.ACTOR.get() != "preview"


def _user_placed(s: ResolvedScene) -> set[str]:
    """Objects the automatic fixes leave alone: moved on the preview or by a correction, or whose position the
    user gave (a given assumption about its position / wall / facing / aisle / spacing)."""
    out = {o.id for o in s.spec.objects if o.placed_by_user}
    return out | {a.object for a in s.spec.assumptions if a.object and a.given and not a.auto
                  and any(w in a.item.lower() for w in PLACED_WORDS)}


def _issue_list(s: ResolvedScene) -> list[tuple[tuple[str, tuple[str, ...]], Any]]:
    """Issues and usability warnings with the keys of _problems (solves the scene)."""
    from agentic_sim_world_gen.layout.usability import usability

    out = [((i.kind, tuple(sorted(i.objects))), i) for i in solve(s) + check(s)]
    try:
        out += [(("~" + i.kind, tuple(sorted(i.objects))), i) for i in usability(s)]
    except Exception:
        pass
    return out


def _apply_fix(s: ResolvedScene, fix: dict[str, Any], extra: float = 0.0) -> dict[str, Any] | None:
    """Make one Issue.fixes change on the scene; what was done, or None when it cannot be done here."""
    oid = fix.get("move") or fix.get("array") or fix.get("hang")
    o = next((x for x in s.spec.objects if x.id == oid), None)
    if o is None or o.fill is not None or o.decor or o.opening or o.covers:
        return None
    if "move" in fix:
        lay = o.layout
        # on a support it moves with it; against a wall, moving it leaves a dead strip behind (the agent's call)
        if o.position is None or (lay is not None and (lay.on or lay.against_wall or lay.ceiling)):
            return None
        dx, dy = fix["by"]
        n = math.hypot(dx, dy)
        if n < 1e-6:
            return None
        k = (n + extra) / n
        was = o.position
        _edits._move(s, oid, (round(was[0] + dx * k, 3), round(was[1] + dy * k, 3)), None, None)
        return {"object": oid, "moved_m": [round(dx * k, 2), round(dy * k, 2)], "position": list(o.position),
                "words": f"{n + extra:.2f} m 動かした"}
    if "array" in fix:
        if o.array is None:
            return None
        item = "aisle" if "aisle" in fix else "spacing"
        was = getattr(o.array, item)
        now = round(was + fix[item] + extra, 2)
        setattr(o.array, item, now)
        return {"object": oid, item: [was, now], "words": f"{'通路' if item == 'aisle' else '間隔'}を {was:g} → {now:g} m に"}
    room = s.spec.room
    sup = next((x for x in s.spec.objects if o.layout is not None and x.id == o.layout.on), None)
    wall = sup.layout.against_wall if sup is not None and sup.layout is not None else None
    if wall not in ("north", "south", "east", "west") or room.plan is not None or sup.position is None \
            or not room.width or not room.depth:
        return None  # which wall is behind it is not known
    h = round(o.z + HANG_ABOVE, 2)
    o.facing_deg = None
    axis, ends = 0 if wall in ("north", "south") else 1, []
    for t in (0.0, 1.0):  # `along` runs over what the object's own width leaves free: measure it
        o.layout = Layout(against_wall=wall, along=t, wall_height=h)
        solve(s)
        ends.append(o.position[axis])
    if abs(ends[1] - ends[0]) < 1e-6:
        return None
    t = (sup.position[axis] - ends[0]) / (ends[1] - ends[0])
    o.layout = Layout(against_wall=wall, along=round(min(1.0, max(0.0, t)), 4), wall_height=h)
    return {"object": oid, "hung": {"wall": wall, "wall_height": h, "above": sup.id},
            "words": f"{sup.id} の後ろの壁（{wall}）に掛けた（下端 {h:g} m）"}


def _auto_fix(s: ResolvedScene, touched: set[str]) -> list[dict[str, Any]]:
    """Apply the fixes that need no judgement: a fix is kept only when its issue is gone and no issue or
    usability warning is new; else the scene stays as it was and the issue is reported as before. Objects the
    user placed and the ones this call changed (touched) are not moved, and a fix is made once per object and
    kind: when the issue is back (the agent undid the fix), it stays."""
    pinned = _user_placed(s) | touched
    # once per object and kind: an issue that is back on an object the server fixed was put back on purpose
    done = {(a.object, a.basis) for a in s.spec.assumptions if a.auto and a.item == AUTO_FIX_ITEM}
    fixed: list[dict[str, Any]] = []
    tried: set[str] = set()  # by what the fix does: every unit of an array carries the same one
    trials = 0
    now = _issue_list(s)
    while trials < AUTO_FIX_TRIALS:
        cand = next(((k, i, n, f) for kind in AUTO_FIX_KINDS for k, i in now if i.kind == kind
                     for n, f in enumerate(i.fixes)
                     if repr(f) not in tried and (t := f.get("move") or f.get("array") or f.get("hang")) not in pinned
                     and (t, FIX_WHY[kind]) not in done), None)
        if cand is None:
            break
        k, issue, _n, fix = cand
        tried.add(repr(fix))
        before = {x for x, _ in now}
        for extra in AUTO_FIX_EXTRA if issue.kind == "narrow_aisle" else (0.0,):
            trials += 1
            trial = s.model_copy(deep=True)
            what = _apply_fix(trial, fix, extra)
            if what is None:
                break
            after = _issue_list(trial)
            if {x for x, _ in after} <= before - {k}:
                s.spec, s.placements, now = trial.spec, trial.placements, after
                fixed.append({"issue": issue.kind, "issue_objects": list(issue.objects), **what})
                break
    return fixed


def _record_fixes(s: ResolvedScene, fixed: list[dict[str, Any]]) -> str:
    """Leave an assumption row on each fixed object; the words for the history line."""
    words = []
    for f in fixed:
        text = f.pop("words")
        row = Assumption(item=AUTO_FIX_ITEM, object=f["object"], value=text, basis=FIX_WHY[f["issue"]], auto=True)
        s.spec.assumptions = [a for a in s.spec.assumptions if a.key() != row.key()] + [row]
        words.append(f"{core._name(s, f['object'])} {text}")
    return "（自動で直した：" + "、".join(words) + "）"


def set_auto_fix(scene: str | Path, on: bool) -> dict[str, Any]:
    """Turn the automatic fixes on or off for this scene; on applies them now."""
    s = core.load(scene)
    s.spec.auto_fix = bool(on)
    return core._save(s, core._resolved_path(scene).parent, f"自動の手直しを{'有効' if on else '無効'}に")


def _auto_assumptions(s: ResolvedScene) -> None:
    """The service records what nobody recorded, as guesses from the scene as it stands — the room's size /
    place / floor / walls / lighting and one row per object (asset, size, count, position, facing) — and rewrites
    them at every save. The agent only records what the user said (given) and the guesses it has a basis for; a
    row it records for the same room item or object takes the automatic one's place. Feedback the user sent on an
    automatic row stays on it."""
    ids = {o.id for o in s.spec.objects}
    fixes = [a for a in s.spec.assumptions if a.auto and a.item == AUTO_FIX_ITEM and a.object in ids]  # they stay
    kept = [a for a in s.spec.assumptions if not a.auto]
    old = {a.key(): a for a in s.spec.assumptions if a.auto}
    room, rows = s.spec.room, []
    words = {
        "size": (f"{room.width:g} × {room.depth:g} m、" if room.width and room.depth else "間取りから、") + f"天井 {room.height:g} m",
        "place": room.place or "指定なし",
        "floor": _mutate._surface_words(room.floor),
        "walls": _mutate._surface_words(room.walls),
        "lighting": room.lighting + (f"（明るさ ×{room.lighting_scale:g}）" if room.lighting_scale != 1 else ""),
    }
    room_items = [a.item.lower() for a in kept if a.object is None and a.item != _mutate.FIXTURE_ITEM]  # 照明器具 is not 照明
    for k in _mutate.ROOM_ITEMS:
        if not any(w in it for it in room_items for w in _mutate._ITEM_WORDS[k]):
            said = k in s.spec.room_given  # the spec itself said it
            rows.append(Assumption(item=k, value=words[k], basis="spec の指定" if said else _mutate.AUTO_BASIS,
                                   given=said, auto=True))
    covered = {a.object for a in kept if a.object}
    by_id = {p.object_id: p for p in s.placements}
    for o in s.spec.objects:
        if o.id not in covered and o.id in by_id:
            rows.append(Assumption(item="asset", object=o.id, value=_mutate._object_words(o, by_id[o.id]), basis=_mutate.AUTO_BASIS, auto=True))
    for r in rows:
        if prev := old.get(r.key()):
            r.feedback, r.options = prev.feedback, prev.options
    s.spec.assumptions = kept + fixes + rows


def _assumption_view(s: ResolvedScene) -> dict[str, Any]:
    """The recorded assumptions (guesses first). The rows the service wrote itself are only counted: they
    repeat the scene, and would come back in every reply as they follow each move."""
    rows = sorted((a for a in s.spec.assumptions if not a.auto or a.feedback or a.item == AUTO_FIX_ITEM), key=lambda a: a.given)
    out: dict[str, Any] = {"assumptions": [a.model_dump(exclude_none=True, exclude={"auto"}) for a in rows]}
    if n := sum(a.auto and a.item != AUTO_FIX_ITEM for a in s.spec.assumptions):
        out["assumptions_auto"] = {
            "count": n,
            "hint": "the room items and objects you recorded nothing for are on the preview as guesses taken from "
                    "the scene (自動). Record with set_assumptions only what the user said (given=true) and the "
                    "guesses you have a reason for (basis); no need to repeat assets, counts or positions",
        }
    return out


def check_request(scene: str | Path, requirements: list[Requirement | dict[str, Any]] | None = None,
                  replace: bool = True) -> dict[str, Any]:
    """Match the request against the result: store the items (replace=True drops the old list; False
    replaces items with the same text and adds the rest), measure their checks on the placed scene and save.
    Without requirements, re-measures the stored ones (after fixing). Returns status with `requirements`."""
    from agentic_sim_world_gen.layout.request import evaluate, summary

    s = core.load(scene)
    if requirements is not None:
        rows = [r if isinstance(r, Requirement) else Requirement.model_validate(r) for r in requirements]
        texts = {r.text for r in rows}
        old = [] if replace else [r for r in s.spec.requirements if r.text not in texts]
        s.spec.requirements = old + rows
    n = summary(evaluate(s))
    return core._save(s, core._resolved_path(scene).parent,
                 f"指示との突き合わせ：満たした {n['met']} / 満たしていない {n['unmet']} / 確かめられない {n['unknown']}")


def _request_view(s: ResolvedScene) -> dict[str, Any]:
    """The request items with their measured checks, if recorded."""
    if not s.spec.requirements:
        return {}
    from agentic_sim_world_gen.layout.request import evaluate, summary

    try:
        rows = evaluate(s)
    except Exception as e:  # never break status over a check
        return {"requirements_error": f"{type(e).__name__}: {e}"}
    out: dict[str, Any] = {"requirements": rows, "requirements_summary": summary(rows)}
    if any(r["status"] != "met" for r in rows):
        out["requirements_hint"] = ("fix the unmet items (layout / select_asset / set_array ...) and call check_request "
                                    "again without arguments; report what stays unmet or unknown to the user honestly")
    return out
