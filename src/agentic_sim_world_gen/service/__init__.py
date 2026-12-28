"""Operations shared by the CLI and the MCP server.

A "scene" is a directory holding scene.resolved.json plus its previews
(candidates.html, layout.svg) and, after compose, scene.usda. Every mutating
operation saves the JSON and re-renders the previews, then returns `status()`.
All return values are JSON-friendly dicts so they can go straight to an agent.

The operations live in submodules (mutate, isaac, photos, fixes, edits, read); everything is used from outside as
`agentic_sim_world_gen.service.<name>`. A submodule calls what another submodule defines through that module
(`_photos.<name>`): `core.<name>` is the re-exported copy, which a patch of the defining module does not change.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import json
import logging
import math
import os
import shutil
import threading
import time
import traceback
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from agentic_sim_world_gen import missing
from agentic_sim_world_gen.assets import cards, generic_curtain
from agentic_sim_world_gen.assets.domain import off_place
from agentic_sim_world_gen.assets.providers.base import AssetProvider, fits, size_filter_for
from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.assets.rerank import rerank
from agentic_sim_world_gen.assets.sizes import kind_of, off_size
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
    record_to_dict,
)

RESOLVED = "scene.resolved.json"


DEFAULT_CANDIDATES = 6


DEFAULT_SOURCES = "simready-central,isaac,polyhaven,archvis"


log = logging.getLogger(__name__)

# held while scene.usda is composed or its layers are reloaded: USD shares an open layer within the process, and a reload
# throws away what compose_scene has not saved yet (the preview server composes in a thread)
usd_lock = threading.RLock()

_provider: AssetProvider | None = None


def get_provider() -> AssetProvider:
    """Default: SimReady Central, then the Isaac Sim bundled-asset index, then Poly Haven's CC0 models and
    NVIDIA's ArchVis assets (offline indexes, skipped when missing). AGENTIC_SIM_WORLD_GEN_SOURCES selects/orders the sources (see source_names;
    +local:/path/to/usd adds a folder to the defaults; local:<dir> = third-party USD folder, see agentic_sim_world_gen.assets.providers.local_folder;
    polyhaven = agentic_sim_world_gen.assets.providers.polyhaven, files fetched when composed; usdcraft =
    agentic_sim_world_gen.assets.providers.usdcraft, not a default: +usdcraft adds it)."""
    global _provider
    if _provider is None:
        from agentic_sim_world_gen.assets.providers.archvis import ArchVisProvider
        from agentic_sim_world_gen.assets.providers.composite import CompositeProvider
        from agentic_sim_world_gen.assets.providers.isaac_index import IsaacIndexProvider
        from agentic_sim_world_gen.assets.providers.simready_central import SimReadyCentralProvider

        names = source_names()
        from agentic_sim_world_gen.assets.providers.local_folder import LocalFolderProvider
        from agentic_sim_world_gen.assets.providers.polyhaven import PolyHavenProvider
        from agentic_sim_world_gen.assets.providers.usdcraft import USDCraftProvider

        make = {"simready-central": SimReadyCentralProvider, "isaac": IsaacIndexProvider, "polyhaven": PolyHavenProvider,
                "archvis": ArchVisProvider, "usdcraft": USDCraftProvider}
        unknown = {n for n in names if n not in make and not n.startswith("local:")}
        if unknown:
            raise ValueError(f"unknown AGENTIC_SIM_WORLD_GEN_SOURCES {sorted(unknown)}; choose from {sorted(make)} or local:<dir>")
        providers = [LocalFolderProvider(n[len("local:"):]) if n.startswith("local:") else make[n]() for n in names]
        _SOURCES["unavailable"] = [n for n, p in zip(names, providers) if not getattr(p, "available", True)]
        providers = [p for p in providers if getattr(p, "available", True)]
        _provider = providers[0] if len(providers) == 1 else CompositeProvider(providers)
    return _provider


_SOURCES: dict[str, Any] = {}


def source_names(value: str | None = None) -> list[str]:
    """AGENTIC_SIM_WORLD_GEN_SOURCES as a list. `default` stands for the default sources at that place, and an entry
    written `+name` adds to the defaults instead of replacing them: `+local:/data/usd` = that folder first, then
    simready-central, isaac, polyhaven and archvis (a tie in the re-rank goes to the earlier source)."""
    raw = os.environ.get("AGENTIC_SIM_WORLD_GEN_SOURCES", DEFAULT_SOURCES) if value is None else value
    items = [n.strip() for n in raw.split(",") if n.strip()]
    default = DEFAULT_SOURCES.split(",")
    plus = any(n.startswith("+") for n in items)
    out: list[str] = []
    for n in items:
        for m in default if n == "default" else [n.lstrip("+").strip()]:
            if m and m not in out:
                out.append(m)
    if plus and "default" not in items:
        out += [m for m in default if m not in out]
    return out


def sources_view() -> dict[str, Any]:
    """The asset sources in use: the set AGENTIC_SIM_WORLD_GEN_SOURCES=local:<dir>,simready-central,isaac and
    lost Poly Haven's beds and sofas without knowing; the agent then searched it from Python outside the tools."""
    get_provider()
    if "custom" in _SOURCES:
        return {"used": [_SOURCES["custom"]]}
    used = source_names()
    out: dict[str, Any] = {"used": used}
    if _SOURCES.get("unavailable"):
        out["unavailable"] = _SOURCES["unavailable"]  # index missing or folder not found
    left = [m for m in DEFAULT_SOURCES.split(",") if m not in used]
    if left:
        out["left_out"] = left
        out["note"] = (f"AGENTIC_SIM_WORLD_GEN_SOURCES leaves out the default {', '.join(left)}. Do not search them outside the "
                       "agentic-sim-world-gen tools (nothing would reach the history, preview or choices.jsonl): tell the user, "
                       "who can write AGENTIC_SIM_WORLD_GEN_SOURCES=+local:<dir> (= the defaults plus that folder) and restart")
    return out


def set_provider(p: AssetProvider | None) -> None:
    """Swap the asset source (tests, or a different provider)."""
    global _provider
    _provider = p
    _SOURCES.clear()
    if p is not None:
        _SOURCES["custom"] = getattr(p, "name", type(p).__name__)


# --- helpers ----------------------------------------------------------------


def _resolved_path(scene: str | Path) -> Path:
    # absolute: Isaac Sim runs in another folder, and a relative scene.usda there drops its ./assets references
    p = Path(scene).expanduser().absolute()
    return p / RESOLVED if p.is_dir() or p.suffix != ".json" else p


def load(scene: str | Path) -> ResolvedScene:
    path = _resolved_path(scene)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found; create the scene first")
    try:
        return ResolvedScene.load(path)
    except ValidationError as e:  # say the way out instead of the same error on every call
        raise ValueError(f"{path.name} does not load ({e.error_count()} errors, first: "
                         f"{e.errors()[0].get('msg')}); restore(scene_dir) goes back to the last saved version") from e


def _placement(scene: ResolvedScene, object_id: str) -> Placement:
    for p in scene.placements:
        if p.object_id == object_id:
            return p
    raise KeyError(f"unknown object id '{object_id}'; ids: {[p.object_id for p in scene.placements]}")


PICTURE_PENALTY = 1.0  # match score an asset loses when its own picture is made for another place


HEAVY_FACES_SMALL = 500_000  # a candidate up to SMALL_M long with more faces goes after lighter ones


HEAVY_FACES = 2_000_000  # and a bigger one


SMALL_M = 1.0


def heavy_faces(r: AssetRecord) -> int | None:
    """The asset's face count when it is far more than its size needs (a 2-million-face scanned ball, a 2.1-million
    face woven basket that put the souvenir shop over decor.DRAW_BUDGET), else None."""
    # a face count estimated from usd_bytes is not used here: 333 of the 4958 shipped rows would be reordered,
    # shelves, racks, ovens and fences among them (their USD bytes include CAD detail and physics); only the
    # stock and draw guards (_faces) use the estimate
    # (the estimate itself: BYTES_PER_FACE in simready_central.py). Candidates of a scene saved before the estimate
    # keep polygons = null until the scene is built again
    if r.polygons is None or r.raw.get("polygons_from") == "usd_bytes":
        return None
    small = max(r.size_m or (0.0,)) <= SMALL_M
    return r.polygons if r.polygons > (HEAVY_FACES_SMALL if small else HEAVY_FACES) else None


def _wrong_picture(r: AssetRecord, o: ObjectSpec, place: str | None) -> bool:
    """The asset would show its own picture (lit screen, printed sign) made for another kind of place."""
    from agentic_sim_world_gen.layout.validate import SHOP_PLACES, place_fits

    if place is None or not r.screens:
        return False
    x = r.screens[0]
    vset, on = x.get("variant_set"), x.get("on")
    if vset and on is not None and o.variants.get(vset, on) != on:
        return False
    return not place_fits(place, x.get("places") or list(SHOP_PLACES))


SEARCH_WORKERS = 4  # searches of one call sent at once; AGENTIC_SIM_WORLD_GEN_SEARCH_WORKERS, 1 = one after another


_FOUND: contextvars.ContextVar[dict | None] = contextvars.ContextVar("agentic_sim_world_gen_found", default=None)


def _search_key(q: str, limit: int, size) -> tuple:
    return (q, limit, dataclasses.astuple(size) if size is not None else None)


def _search(q: str, limit: int, size) -> list[AssetRecord]:
    found = _FOUND.get()
    if found is not None and (got := found.get(_search_key(q, limit, size))) is not None:
        return got
    return get_provider().search(q, limit=limit, size=size)


@contextlib.contextmanager
def _searching(objs: list[ObjectSpec], n: int):
    """Send the searches _find_candidates will make for these objects at once, and hand it the answers:
    30 objects with 3 queries each are 90 round trips to SimReady Central, 18 of the 61 s of a create_scene.
    The first search runs alone (a local folder builds its index on it). A search that fails here is simply made
    again where it is used, which raises or reports as before."""
    try:
        workers = int(os.environ.get("AGENTIC_SIM_WORLD_GEN_SEARCH_WORKERS", SEARCH_WORKERS))
    except ValueError:
        workers = SEARCH_WORKERS
    todo: dict[tuple, tuple] = {}
    for o in objs:
        size = size_filter_for(o.min_size, o.max_size)
        for q in [o.query, *o.alt_queries]:
            todo.setdefault(_search_key(q, n * 4, size), (q, n * 4, size))
    if workers < 2 or len(todo) < 2 or _FOUND.get() is not None:
        yield
        return
    from concurrent.futures import ThreadPoolExecutor

    provider = get_provider()

    def one(args):
        try:
            return provider.search(args[0], limit=args[1], size=args[2])
        except Exception:
            return None

    keys = list(todo)
    found = {keys[0]: one(todo[keys[0]])}
    with ThreadPoolExecutor(min(workers, len(keys) - 1)) as ex:
        found.update(zip(keys[1:], ex.map(one, [todo[k] for k in keys[1:]])))
    token = _FOUND.set({k: v for k, v in found.items() if v is not None})
    try:
        yield
    finally:
        _FOUND.reset(token)


def _find_candidates(o: ObjectSpec, n: int, place: str | None = None,
                     room_h: float | None = None) -> list[dict[str, Any]]:
    """Search query + alt_queries, merge (dedupe by id), size-filter, re-rank by metadata match.

    Each candidate dict gets a "match" entry: {score, matched, weak}. weak = no query's head noun
    names the asset in class/tags/caption, i.e. probably a substitute. Weak hits are dropped when at
    least one good match exists (a desk search should not list sofas); when none does, the weak ones
    are kept as substitutes (Placement.substitute). With Room.place, assets whose own picture is made
    for another kind of place (a bookstore's checkout sign in a drugstore) go after the others, and so do
    assets made for another line of work (a hospital bed in a home; match.off_place names it).
    Without min_size / max_size, assets far from the kind's typical size (assets.sizes: a pasta box for a
    "cardboard box") go after all of those (match.off_size names the dimensions). Assets with far more faces
    than their size needs go after lighter ones of the same standing (match.heavy = the face count).
    With room_h (the ceiling), assets whose top would be above it go after all the others (match.too_tall = the
    asset's height; a 2.7 m glass facade hung 0.4 m up for a shop window under a 2.7 m ceiling).
    """
    size = size_filter_for(o.min_size, o.max_size)
    seen: dict[str, tuple[int, int, AssetRecord]] = {}  # id -> (rank, query index, record)
    for qi, q in enumerate([o.query, *o.alt_queries]):
        for rank, r in enumerate(_search(q, n * 4, size)):
            if fits(r.size_m, o.min_size, o.max_size) and (r.id not in seen or (rank, qi) < seen[r.id][:2]):
                seen[r.id] = (rank, qi, r)
    pool = [r for _, _, r in sorted(seen.values(), key=lambda x: (x[0], x[1]))]
    ranked = rerank(pool, o.query, o.alt_queries)
    tall = {r.id for r, _ in ranked if room_h is not None and _bottom(o) + r.size_m[2] * _stretch(o, r) > room_h + 0.01}
    # a good match that does not fit under the ceiling hides no substitute: an 11 m "roll-up entrance door" in a
    # wall section was the only door leaf left for a 2.1 m opening
    if any(not m.weak and r.id not in tall for r, m in ranked):
        ranked = [(r, m) for r, m in ranked if not m.weak]
    queries = [o.query, *o.alt_queries]
    kind = kind_of(o.query, o.alt_queries) if o.min_size is None and o.max_size is None else None
    ranked = [(r, m, off_place(r, place, queries), off_size(r, kind)) for r, m in ranked]
    # stable: keeps the match order otherwise. The wrong size goes last: a lit screen can be turned off and a
    # hospital bed is still a bed, but a pasta box is no cardboard box at all. A picture for another place
    # only costs PICTURE_PENALTY of the match score: it can be blanked, so it loses to an about-as-good asset
    # but not to a much worse one (a convenience-store gondola in a liquor store was behind a kitchen rack)
    # A scan with millions of faces is still the thing asked for, so it only goes after the lighter ones that are
    # as right (same size and place standing)
    # An asset that failed its own drop test is still the thing: behind the ones that did not, like the heavy
    ranked.sort(key=lambda x: (x[0].id in tall, x[3] is not None, x[2] is not None,
                               cards.physics_issue(cards.of(x[0])) is not None, heavy_faces(x[0]) is not None,
                               -(x[1].score - PICTURE_PENALTY * _wrong_picture(x[0], o, place))))
    out = []
    for r, m, off, bad_size in ranked[:n]:
        d = record_to_dict(r)
        d["match"] = {"score": m.score, "matched": m.matched, "weak": m.weak}
        if (faces := heavy_faces(r)) is not None:
            d["match"]["heavy"] = faces
        if card := cards.brief(cards.of(r)):
            d["match"]["card"] = card
        if off:
            d["match"]["off_place"] = off
        if bad_size:
            d["match"]["off_size"] = {"kind": kind, **bad_size}
        if r.id in tall:
            d["match"]["too_tall"] = round(r.size_m[2], 2)
        out.append(d)
    return _with_generic(o, out)


def _with_generic(o: ObjectSpec, out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A chalkboard / whiteboard search gets a plain board built in compose as one more candidate: first when
    no candidate is that kind of board itself (by class or name: a chalk stick tagged "chalkboard" does not count),
    or when the object hangs on a wall and the real boards stand on the floor (an A-frame chalkboard sign); last
    otherwise (a local: folder's own board stays first) and when the query asks for a standing / mobile board.
    A board hung on a wall puts the standing boards after the plain one. A rug search gets plain rugs, and a
    curtain over a window pleated fabric, the same way."""
    from agentic_sim_world_gen.assets import generic

    if generic_curtain.wanted(o):  # a curtain over a window: pleated fabric built in compose
        return generic_curtain.with_curtain(o, out)
    kind = generic.kind_of(o.query, o.alt_queries)
    if kind is None:
        return out
    made = generic.candidates(kind, o.query, o.alt_queries, o.min_size, o.max_size)
    hung = o.layout is not None and o.layout.wall_height is not None
    if kind == "rug":  # a 0.5 m woven cloth tagged "rug" is no floor rug: only rug-sized real ones count
        from agentic_sim_world_gen.assets.rug import MIN_LONG

        real = [c for c in out if not (c.get("match") or {}).get("weak") and not c["match"].get("off_size")
                and max(record_from_dict(c).size_m[:2]) >= MIN_LONG]
        return [*made, *out] if not real else [*out, *made]
    board = made[0]
    real = [c for c in out if not (c.get("match") or {}).get("weak") and generic.is_board(c, kind)
            and not (hung and generic.standing(c))]
    if generic.wants_standing(o.query):  # a wall board for a mobile / standing one: a substitute, said so
        board["match"] = {**board["match"], "score": 0.5, "weak": True,
                          "matched": ["a plain wall board, not a standing / mobile one"]}
        return [*out, board]
    # hung on a wall: a standing board (an A-frame sign whose class says chalkboard) goes after the wall boards
    # and the plain one, however well it matched by name
    stand = [c for c in out if hung and generic.is_board(c, kind) and generic.standing(c)]
    out = [c for c in out if not any(c is s for s in stand)]
    if not real:
        return [board, *out, *stand]
    return [*out, board, *stand]


def _size_misses(o: ObjectSpec, cands: list[dict[str, Any]], n: int = 3) -> list[dict[str, Any]]:
    """When every candidate is weak, look for good matches the size limits dropped (so the caller can
    widen min/max_size instead of settling for a substitute)."""
    if (o.min_size is None and o.max_size is None) or any(not (c.get("match") or {}).get("weak", True) for c in cands):
        return []
    seen: dict[str, AssetRecord] = {}
    for q in [o.query, *o.alt_queries]:
        for r in get_provider().search(q, limit=n * 4):
            if not fits(r.size_m, o.min_size, o.max_size):
                seen.setdefault(r.id, r)
    out = []
    for r, m in rerank(list(seen.values()), o.query, o.alt_queries):
        if not m.weak and len(out) < n:
            out.append({"name": r.name, "caption": r.caption, "size_m": [round(v, 2) for v in r.size_m],
                        "off": size_off(r.size_m, o.min_size, o.max_size),
                        "match": {"score": m.score, "matched": m.matched, "weak": m.weak}})
    return out


def size_off(size: tuple[float, float, float], lo: tuple[float, float, float] | None,
             hi: tuple[float, float, float] | None) -> dict[str, str]:
    """Which limits an asset misses and by how much, e.g. {"height": "+16% over max 1.2 m"}
    (size and limits compared as footprint long, short side, height, like fits())."""
    dims = sorted(size[:2], reverse=True) + [size[2]]
    out = {}
    for name, v, mn, mx in zip(("long", "short", "height"), dims, lo or (None,) * 3, hi or (None,) * 3):
        if mx is not None and v > mx > 0:
            out[name] = f"+{(v / mx - 1) * 100:.0f}% over max {mx:g} m"
        elif mn is not None and v < mn and mn > 0:
            out[name] = f"-{(1 - v / mn) * 100:.0f}% under min {mn:g} m"
    return out


def _stretch(o: ObjectSpec, r: AssetRecord) -> float:
    """How much taller a window / curtain gets when it is stretched to its opening (1 for anything else):
    its min_size height over the asset's, never below 1 (the solver fits it in, FIT_RANGE)."""
    if not (o.opening or o.covers) or o.min_size is None or not r.size_m[2]:
        return 1.0
    return max(1.0, o.min_size[2] / r.size_m[2])


def _bottom(o: ObjectSpec) -> float:
    """Where the object's bottom is known to be before it is placed: hung at layout.wall_height, or at z."""
    if o.layout is not None and o.layout.wall_height is not None:
        return o.layout.wall_height
    return o.z if o.opening is None and o.covers is None else 0.0


def _placement_for(o: ObjectSpec, n: int, place: str | None = None, room_h: float | None = None) -> Placement:
    cands = _find_candidates(o, n, place, room_h)
    p = Placement(object_id=o.id, candidates=cands, size_misses=_size_misses(o, cands))
    # a product written into the spec stocks by the hundred: start from a light candidate, not the first;
    # prefs.apply and select_asset still come after this and win
    return _light_stock(p)[0] if o.fill is not None else p


SNAPSHOTS = 30  # saved versions kept per scene for restore


SNAP_DIR = ".history"  # <scene>/.history/<version>.json.gz, one per logged save


def versions(scene_dir: Path) -> list[int]:
    """The versions restore can go back to, oldest first (the last is the scene as it is now)."""
    out = []
    for f in (scene_dir / SNAP_DIR).glob("*.json.gz"):
        try:
            out.append(int(f.name.split(".")[0]))
        except ValueError:
            pass
    return sorted(out)


def _snap_path(scene_dir: Path, version: int) -> Path:
    return scene_dir / SNAP_DIR / f"{version:06d}.json.gz"


def _snapshot(scene_dir: Path, have: list[int]) -> int:
    """Keep the saved scene.resolved.json as the next version; the oldest beyond SNAPSHOTS go."""
    import gzip

    v = (have[-1] if have else 0) + 1
    path = _snap_path(scene_dir, v)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(gzip.compress((scene_dir / RESOLVED).read_bytes(), 6))
    tmp.replace(path)
    for old in (have + [v])[:-SNAPSHOTS]:
        _snap_path(scene_dir, old).unlink(missing_ok=True)
    return v


def version_rows(scene_dir: Path) -> list[dict[str, Any]]:
    """The restorable versions with the history line each was saved by, oldest first."""
    from agentic_sim_world_gen.preview.page import STATE

    try:
        hist = json.loads((scene_dir / STATE).read_text()).get("history") or []
    except (OSError, ValueError):
        hist = []
    text = {e["version"]: e.get("text") for e in hist if e.get("version")}
    vs = versions(scene_dir)
    return [{"version": v, "text": text.get(v) or ("これより前の状態" if v == vs[0] else ""),
             **({"current": True} if v == vs[-1] else {})} for v in vs]


def restore(scene: str | Path, version: int | None = None) -> dict[str, Any]:
    """Go back to a saved version of the scene: every logged save keeps one (the last SNAPSHOTS), listed
    in the change history of the preview and by version_rows. version None = the one before the latest (undo;
    again = redo, since the restore is itself a save). The notes the user wrote on the preview stay as they are
    now. The objects, the room and the assumptions come back exactly: no automatic fix or new decor runs."""
    import gzip

    d = _resolved_path(scene).parent
    rows = version_rows(d)
    vs = [r["version"] for r in rows]
    if version is None:
        if len(vs) < 2:
            raise ValueError("nothing to undo: no earlier version of this scene is kept")
        version = vs[-2]
    if version not in vs:
        have = "; ".join(f"{r['version']}: {r['text']}" for r in rows[-10:]) or "none"
        raise ValueError(f"version {version} is not kept (the last {SNAPSHOTS} are); kept: {have}")
    try:
        notes = load(scene).spec.notes
    except (ValueError, OSError):  # the scene on disk does not load: restore is the way back
        notes = None
    s = ResolvedScene.model_validate(json.loads(gzip.decompress(_snap_path(d, int(version)).read_bytes())))
    if notes is not None:
        s.spec.notes = notes
    text = (next(r["text"] for r in rows if r["version"] == version) or "").removeprefix(_who_preview(""))
    st = _save(s, d, f"「{text}」の時点に戻す" if text else "前の状態に戻す", fix=False)
    st["restored"] = int(version)
    return st


def _save(scene: ResolvedScene, scene_dir: Path, event: str | None = None, focus: str | None = None,
          decor_for: set[str] | None = None, touched: set[str] | None = None,
          windows_missing: list[dict[str, Any]] | None = None, fix: bool = True) -> dict[str, Any]:
    """_save_scene with each scene solved once (the save, the auto fix and the status solved it again)."""
    from agentic_sim_world_gen.layout.solver import remembered

    with remembered():
        return _save_scene(scene, scene_dir, event, focus, decor_for, touched, windows_missing, fix)


def _save_scene(scene: ResolvedScene, scene_dir: Path, event: str | None = None, focus: str | None = None,
                decor_for: set[str] | None = None, touched: set[str] | None = None,
                windows_missing: list[dict[str, Any]] | None = None, fix: bool = True) -> dict[str, Any]:
    """Solve, save and re-render the previews; `event` is the line shown on preview.html ("what happened").
    decor_for: objects added or given another asset; with Room.density set they get their decor now.
    touched: the objects this call placed, when more than the focus: the automatic fixes leave them.
    fix=False: save the scene as given (restore): no retried decor, no automatic fix.
    Every save with an event keeps a version for restore."""
    from agentic_sim_world_gen.preview import page
    from agentic_sim_world_gen.preview.candidates import write_html
    from agentic_sim_world_gen.preview.layout2d import write_svg

    check_zones(scene.spec)  # before the solve: an unknown zone fails at once
    if fix and event is not None:
        event += _mutate._default_fixtures(scene)  # the place's ceiling fixtures
    if (made := _ensure_corners(scene)) and event is not None:  # (_ensure_shelves measures them too, for check)
        event += f" ({', '.join(made)}: a corner piece, into a room corner when against a wall)"
    _ensure_shelves(scene)
    solve(scene)  # objects with `layout` get position/yaw/z from their relations
    if fix and event is not None and scene.spec.decor_skipped and (more := _mutate._retry_decor(scene)):
        event += more  # the host of some left-out decor is fixed now
        solve(scene)
    if event is not None and decor_for and (more := _mutate._decor_for(scene, decor_for)):
        event += more
        solve(scene)
    fixed = (_fixes._auto_fix(scene, (touched or set()) | ({focus} if focus else set()))
             if fix and event is not None and _fixes.auto_fix_on(scene) else [])
    if fixed:
        event += _fixes._record_fixes(scene, fixed)
    _fixes._auto_assumptions(scene)
    # an edit that broke a rule (covers next to a layout) was saved, and then no call could load the scene.
    # Check the spec as a load would, before anything is written.
    SceneSpec.model_validate(scene.spec.model_dump())
    scene_dir.mkdir(parents=True, exist_ok=True)
    version = None
    if event is not None:
        have = versions(scene_dir)
        if not have and (scene_dir / RESOLVED).exists():  # a scene from an older version: keep where it was, for undo
            have = [_snapshot(scene_dir, have)]
    scene.save(scene_dir / RESOLVED)
    if event is not None:
        version = _snapshot(scene_dir, have)
    write_html(scene, scene_dir / "candidates.html")
    write_svg(scene, scene_dir / "layout.svg")
    _read._write_options(scene, scene_dir)
    st = _read.status(scene_dir)
    page.write(scene, scene_dir, st["issues"],
               None if event is None else {"text": _who(event), "focus": focus, "version": version,
                                           "running": _running.get(scene_dir.resolve()),
                                           "eta": _running_eta.get(scene_dir.resolve()), **_by()},
               usability=st["usability"], taste=st.get("taste"))
    if event is not None:
        missing.record(scene_dir, scene, st, windows_missing)  # what the sources did not have
    if fixed:
        st["auto_fixed"] = fixed
        st["auto_fixed_hint"] = ("the server made these fixes itself (each removed its issue and added none): tell "
                                 "the user in a line; move it back by hand if they want it as it was "
                                 "(move_object correction=true keeps it there)")
    return st


def _ensure_shelves(scene: ResolvedScene) -> None:
    """Find the shelf boards of every fixture something is stocked on, and of a shop's display fixtures (once
    per selected asset; kept in the candidate so the solver needs no USD)."""
    import agentic_sim_world_gen.assets.shelves as sh
    from agentic_sim_world_gen.layout.usability import shelf_fixtures

    targets = {o.fill.on for o in scene.spec.objects if o.fill is not None} | shelf_fixtures(scene)
    for p in scene.placements:
        if p.object_id in targets and p.candidates:
            c = p.candidates[p.selected]
            # scan once; again when an older detector did it (it found no hooks, maybe no boards)
            if c.get("shelves") is None or c.get("shelves_v", sh.VERSION) != sh.VERSION:
                c["shelves_v"] = sh.VERSION
                try:  # one read of the USD: both share the scan's cache
                    scan = sh.scan(c["uri"], _cache_dir())
                    c["shelves"] = [dict(b) for b in scan["shelves"]]  # copies: the shift must not touch the cache
                    c["hooks"] = [{**h, "base": list(h["base"]), "tip": list(h["tip"])} for h in scan["hooks"]]
                    c["shelves_origin"] = scan.get("origin")
                except Exception as e:  # unreadable asset: report as "no shelf boards"
                    c["shelves"], c["hooks"] = c.get("shelves") or [], []
                    c.pop("shelves_origin", None)  # a stale origin must not outlive the failed scan
                    c["shelves_error"] = str(e)
                    continue
                _shift_to_catalog_pivot(c)  # once: only a fresh scan gets here (shelves_v marks it done)
    _ensure_product_origins(scene)
    _ensure_knees(scene)
    _ensure_corners(scene)


def _ensure_product_origins(scene: ResolvedScene) -> None:
    """origin_delta of every product stocked on shelves (not hung): the real shape's center from the catalog pivot,
    from the same scan (and its cache) the fixtures use. Once per selected asset and scan version."""
    import agentic_sim_world_gen.assets.shelves as sh

    names = {o.id for o in scene.spec.objects if o.fill is not None and not o.fill.hang}
    for p in scene.placements:
        if p.object_id not in names or not p.candidates:
            continue
        c = p.candidates[p.selected]
        if c.get("origin_v") == sh.VERSION:
            continue
        c["origin_v"] = sh.VERSION
        origin = c.get("shelves_origin")  # a fixture that is also stocked: already scanned
        if origin is None:
            try:
                origin = sh.scan(c["uri"], _cache_dir()).get("origin")
            except Exception:  # unreadable asset: stays on the pivot
                origin = None
        c.pop("origin_delta", None)
        if (d := _pivot_delta(c, origin)) is not None:
            c["origin_delta"] = d


SHELF_ORIGIN_EPS = 0.01  # m: a smaller horizontal gap between the real geometry and the catalog pivot is left alone


def _pivot_delta(c: dict[str, Any], origin: list[float] | None) -> list[float] | None:
    """origin - catalog pivot (Z-up, meters), or None when the origin is unknown or the horizontal gap is under
    SHELF_ORIGIN_EPS."""
    from agentic_sim_world_gen.scene.spec import record_from_dict

    if origin is None:
        return None
    try:
        a = record_from_dict(c)
    except Exception:
        return None
    pv = a._to_zup(a.pivot)
    s = float(a.meters_per_unit)
    d = [o - p * s for o, p in zip(origin, pv)]
    return None if math.hypot(d[0], d[1]) < SHELF_ORIGIN_EPS else d


def _shift_to_catalog_pivot(c: dict[str, Any]) -> None:
    """The scan's boards and hooks are relative to the real geometry's pivot; the placement uses the catalog's
    (bbox) pivot. Add delta = origin - catalog pivot (Z-up, meters) to both. Nothing when origin is unknown or
    the horizontal gap is under SHELF_ORIGIN_EPS."""
    d = _pivot_delta(c, c.get("shelves_origin"))
    if d is None:
        return
    dx, dy, dz = d
    for b in c.get("shelves") or []:
        b.update(x0=round(b["x0"] + dx, 4), x1=round(b["x1"] + dx, 4), y0=round(b["y0"] + dy, 4),
                 y1=round(b["y1"] + dy, 4), z=round(b["z"] + dz, 4))
    for h in c.get("hooks") or []:
        h.update(z=round(h["z"] + dz, 4), base=[round(h["base"][0] + dx, 4), round(h["base"][1] + dy, 4)],
                 tip=[round(h["tip"][0] + dx, 4), round(h["tip"][1] + dy, 4)])


def _ensure_corners(scene: ResolvedScene) -> list[str]:
    """Measure whether a chosen asset is a corner piece (corner.find, once per asset and corner.VERSION, kept in the
    candidate), whatever its layout. Only a name or file name with "corner", and not USDCraft's
    (measured in its index). A corner piece gets corner: true and its
    open corner as front_deg (the asset's own front is kept in front_deg_own to go back to); not when the object's
    front was corrected by hand (front_offset_deg). Unreadable (offline, no meshes fetched): measured again after
    KNEE_RETRY_S. Returns the objects made corner pieces now."""
    import time

    from agentic_sim_world_gen.assets import corner

    by, made = {p.object_id: p for p in scene.placements}, []
    for o in scene.spec.objects:
        p = by.get(o.id)
        if p is None or not p.candidates:
            continue
        c = p.candidates[p.selected]
        if (c.get("source") == "usdcraft" or c.get("corner_v") == corner.VERSION
                or time.time() - c.get("corner_failed", 0) < KNEE_RETRY_S):
            continue
        if not corner.named(f"{c.get('name') or ''} {Path(str(c.get('uri') or '')).name}"):
            continue
        try:
            deg = corner.find(c["uri"], _cache_dir())
        except Exception as e:  # unreadable asset: not a corner piece for now
            c["corner_failed"], c["corner_error"] = time.time(), str(e)
            continue
        for k in ("corner_failed", "corner_error"):
            c.pop(k, None)
        c["corner_v"] = corner.VERSION
        if "front_deg_own" in c:  # measured before: back to the asset's own front first
            c["front_deg"], c["corner"] = c.pop("front_deg_own"), False
        if deg is not None and not o.front_offset_deg:
            c["front_deg_own"], c["front_deg"], c["corner"] = c.get("front_deg"), float(deg), True
            made.append(o.id)
    return made


KNEE_RETRY_S = 3600  # an asset that could not be read is tried again after this long (offline for a while)


def _ensure_knees(scene: ResolvedScene) -> None:
    """Measure the parts of each chair in front of a desk and of that desk (how far it goes under; once per
    selected asset, kept in the candidate so the solver needs no USD). An array of chairs at an array of desks too
   ; a single chair at an array or an array at a single desk is not tucked, so not measured.
    Unreadable: {"v", "failed"} (no tuck), measured again after KNEE_RETRY_S or with a new knee.VERSION."""
    import time

    from agentic_sim_world_gen.layout import knee
    from agentic_sim_world_gen.layout.validate import tuck_pair

    by = {p.object_id: p for p in scene.placements}
    now, done = time.time(), {}
    for o in scene.spec.objects:
        lay = o.layout
        if (lay is None or not lay.in_front_of or lay.gap is not None or lay.in_front_of not in by
                or (o.array is None) != (scene.obj(lay.in_front_of).array is None)):  # chairs at desks
            continue
        mine, theirs = by.get(o.id), by[lay.in_front_of]
        if mine is None or mine.asset is None or theirs.asset is None:
            continue
        if not tuck_pair(o, mine.asset, scene.obj(lay.in_front_of), theirs.asset):
            continue
        for p in (mine, theirs):
            c = p.candidates[p.selected]
            k = c.get("knee")
            if k and k.get("v") == knee.VERSION and ("lo" in k or now - k.get("failed", 0) < KNEE_RETRY_S):
                continue
            if c["uri"] not in done:
                try:
                    done[c["uri"]] = knee.scan(c["uri"], _cache_dir())
                except Exception:
                    done[c["uri"]] = None
            c["knee"] = done[c["uri"]] or {"v": knee.VERSION, "failed": round(now)}


def _hooks_view(hooks: list[dict]) -> dict[str, Any]:
    """A fixture's hooks for status: rows (lowest first) and how many are free (fill.hang)."""
    from agentic_sim_world_gen.layout.fill import hook_rows

    rows = hook_rows(hooks)
    return {"rows": [{"z": r[0]["z"], "hooks": len(r), "free": sum(1 for k in r if not k["busy"])} for r in rows]}


def _cache_dir() -> Path:
    return Path(os.environ.get("AGENTIC_SIM_WORLD_GEN_CACHE", "~/.cache/agentic-sim-world-gen")).expanduser()


# Who is changing the scene: None = the agent (MCP / CLI), "preview" = the user on the live preview page.
# Kept in the history so the agent sees the user's edits on its next turn (status `preview_edits`).
ACTOR: contextvars.ContextVar[str | None] = contextvars.ContextVar("agentic_sim_world_gen_actor", default=None)


_running: dict[Path, str] = {}  # scene dir -> long step in progress (a check), kept on the page across other events


_running_eta: dict[Path, dict[str, Any]] = {}  # scene dir -> {since, expect_s} of that step


DURATIONS_KEPT = 5  # runs of each kind of long step whose time is remembered (the median is the estimate)


def _durations_file() -> Path:
    return _cache_dir() / "durations.json"


def expected_s(key: str) -> float | None:
    """How long a long step of this kind took (median of the last DURATIONS_KEPT runs), None before the first."""
    try:
        runs = json.loads(_durations_file().read_text()).get(key)
        runs = sorted(float(x) for x in runs if isinstance(x, (int, float)) and x > 0)
    except Exception:  # none yet, broken, or written by something else: no estimate
        return None
    return runs[len(runs) // 2] if runs else None


def _record_duration(key: str, seconds: float) -> None:
    if seconds <= 0:
        return
    f = _durations_file()
    try:
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):  # none yet, or broken: start again
            data = {}
        if not isinstance(data, dict):
            data = {}
        old = data.get(key)
        old = [x for x in old if isinstance(x, (int, float))] if isinstance(old, list) else []
        data[key] = (old + [round(seconds, 1)])[-DURATIONS_KEPT:]
        f.parent.mkdir(parents=True, exist_ok=True)
        # last writer wins between processes; each writes its own temporary file
        tmp = f.with_name(f".{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(f)
    except Exception:  # only an estimate: never the step's failure
        log.debug("durations not recorded", exc_info=True)


@contextlib.contextmanager
def _long_step(scene: str | Path, key: str, text: str) -> Iterator[dict[str, Any]]:
    """A long step on the page: what runs, since when and how long the same kind took before (the page
    counts the time). Its time is remembered when it ends without an exception, unless the caller sets the
    yielded dict's "ok" to False (a run that failed early says nothing about how long one takes); "key" and
    "minus_s" record it under another kind (as it really ran) and without a start-up that is not the step."""
    d = _resolved_path(scene).parent.resolve()
    step: dict[str, Any] = {"ok": True}
    t0 = time.monotonic()
    try:
        _running_eta[d] = {"since": time.time(), "expect_s": expected_s(key)}
        _running[d] = text
        _event(scene, text, busy=True)
        yield step
        if step["ok"]:
            _record_duration(step.get("key") or key, time.monotonic() - t0 - (step.get("minus_s") or 0))
    finally:
        _running.pop(d, None)
        _running_eta.pop(d, None)


def _by() -> dict[str, str]:
    return {"by": a} if (a := ACTOR.get()) else {}


def _who_preview(text: str) -> str:
    return f"プレビューで操作：{text}"


def _who(text: str | None) -> str | None:
    return _who_preview(text) if text and ACTOR.get() == "preview" else text


FEEDBACK_EVENT = "仮定 "  # start of the history line for feedback on an assumption


NOTE_EVENT = "書き込み "  # start of the history line for a note written on the preview


def preview_edits(scene_dir: Path) -> list[dict[str, Any]]:
    """What the user changed on the preview page since the agent's last step (newest last)."""
    from agentic_sim_world_gen.preview.page import STATE

    try:
        hist = json.loads((scene_dir / STATE).read_text()).get("history") or []
    except (OSError, ValueError):
        return []
    out = []
    for e in reversed(hist):
        if e.get("by") != "preview":
            break
        if (e.get("text") or "").startswith((_who_preview(FEEDBACK_EVENT), _who_preview(NOTE_EVENT))):
            continue  # feedback on an assumption / a note: listed in `assumption_feedback` / `notes` instead
        out.append({"text": e.get("text"), "object": e.get("focus"), "changes": e.get("changes") or []})
    return out[::-1]


def _event(scene: str | Path, text: str, focus: str | None = None, busy: bool = False, level: str | None = None) -> None:
    """Update preview.html for a step that does not change the scene (viewing candidates, compose, check)."""
    from agentic_sim_world_gen.preview import page

    try:
        s = load(scene)
        d = _resolved_path(scene).parent
        page.write(s, d, _issues(s), {"text": _who(text), "focus": focus, "busy": busy, "level": level,
                                      "running": _running.get(d.resolve()), "eta": _running_eta.get(d.resolve()),
                                      **_by()},
                   usability=_usability(s),
                   taste=_taste(s, d))
    except Exception:  # the preview must never break the operation itself
        pass


def _redraw(scene: str | Path) -> None:
    """Write preview.html again without saving the scene: the background compose calls it while edits go on, and a
    save of what it loaded would undo an edit made in between. Again when one was, so the page shows the edit."""
    from agentic_sim_world_gen.preview import page

    d = _resolved_path(scene).parent
    for _ in range(3):
        before = page.scene_hash(d)
        s = load(scene)
        page.write(s, d, _issues(s), usability=_usability(s), taste=_taste(s, d))
        if page.scene_hash(d) == before:
            return


def _issues(s: ResolvedScene) -> list[dict[str, Any]]:
    out = [{"kind": i.kind, "objects": list(i.objects), "detail": i.detail} for i in solve(s) + check(s)]
    return out + _window_void(s)


def _window_void(s: ResolvedScene) -> list[dict[str, Any]]:
    """Daylight through windows with nothing outside: the sun lights the room through a gray void, so the
    renders look nothing like a room by a window. An issue, not only a hint: the agent left the hint alone."""
    room = s.spec.room
    if room.lighting != "daylight" or room.outdoor or room.site is not None:
        return []
    seen = [o.id for o in room.openings if o.kind == "window"]
    if not seen or _assumed(s, WINDOW_VIEW_ITEMS):  # the windows are not seen / covered
        return []
    home = room.place in (None, "home") or (room.place or "").endswith(("cafe", "restaurant", "bakery"))
    return [{"kind": "window_void", "objects": seen,
             "detail": "lighting is daylight but nothing is outside the windows, so the sun shines through a gray "
                       "void. " + _window_way_out(home) + ". Or set another lighting preset"}]


def _decor_skipped_view(s: ResolvedScene) -> dict[str, Any]:
    """Decor Room.density left out, for the agent's report; blocked ones come back by themselves."""
    from agentic_sim_world_gen.scene import decor

    ids = {o.id for o in s.spec.objects}
    rows = [k.model_dump(exclude_defaults=True) for k in s.spec.decor_skipped if k.host is None or k.host in ids]
    if not rows:
        return {}
    out: dict[str, Any] = {"decor_skipped": rows}
    if any(r.get("blockers") for r in rows):
        out["decor_hint"] = ("decor_skipped with blockers: the host's own problems took every spot. Fix them "
                             "(move / set_layout); the item is added again by itself on that save. Tell the user "
                             "what was left out and why (no_asset = not in the catalog, crowded = too many bodies or faces, heavy = only scanned assets of ~1 M faces)")
    stocked = {o.query for o in s.spec.objects if o.decor and o.fill is not None}
    missing = [q for q in s.spec.room.goods if q not in stocked]
    if missing and any(r["reason"] == "no_asset" for r in rows):  # the shop's goods are not in the catalog
        out["decor_goods_hint"] = (f"goods not stocked (no asset naming {', '.join(sorted(decor.goods_words(s.spec.room)))}): "
                                   f"{', '.join(missing)}. Try other English words or a local: folder in set_room(goods=), "
                                   "tell the user what is missing; do not stock unrelated products by hand")
    if any(r["reason"] == "no_kind" for r in rows):
        from agentic_sim_world_gen.scene.spec import STORE_PLACES

        out["decor_kind_hint"] = ("no_kind: the shop has no kind, so nothing says what its fixtures hold. "
                                  f"set_room(place=<one of {', '.join(STORE_PLACES)}>) to stock them by kind; for "
                                  "another kind, set_room(goods=[<English product queries>], goods_words=[<kind>]) "
                                  "(sporting goods: soccer ball, tennis racket, sports shoes); or "
                                  "set_fill(on=<fixture>, query=<product>) for what the user asked")
    return out


def _draw_view(s: ResolvedScene) -> dict[str, Any]:
    """Faces the scene draws, when over decor.DRAW_BUDGET: Isaac Sim runs out of memory and is killed."""
    from agentic_sim_world_gen.scene import decor

    rows = _mutate._drawn(s)
    total = sum(r[0] for r in rows)
    if total <= decor.DRAW_BUDGET:
        return {}
    return {"draw_load": {"faces": total, "budget": decor.DRAW_BUDGET,
                          "heaviest": [{"object": oid, "copies": n, "faces_each": f} for _, oid, n, f in rows[:5]]},
            "draw_hint": (f"the scene draws {total / 1e6:.0f} M faces (budget {decor.DRAW_BUDGET / 1e6:.0f} M): "
                          "check_in_isaac would run out of memory. Swap the heaviest stock for a lighter candidate "
                          "(select_asset; faces_each over 100 k is a scan) or stock fewer rows (set_fill rows=1)")}


def _generic_windows(s: ResolvedScene) -> dict[str, Any]:
    """Window openings no asset fills: compose puts a plain frame and glass in them."""
    have = {p.object_id for p in s.placements if p.asset is not None}
    filled = {o.opening for o in s.spec.objects if o.opening and o.id in have}
    from agentic_sim_world_gen.layout.room import RoomGeometry

    ids = [o.id for w in RoomGeometry(s.spec.room).walls for o in w.openings if o.kind == "window" and o.id not in filled]
    return {"generic": ids} if ids else {}


def _window_view(s: ResolvedScene) -> dict[str, Any]:
    """Windows (or a glass door) in a room with nothing outside: they show a gray void in the renders."""
    room = s.spec.room
    if room.outdoor or room.site is not None:
        return {}
    seen = [o.id for o in room.openings if o.kind == "window" or o.style == "auto_sliding"]
    if not seen:
        return {}
    if _assumed(s, WINDOW_VIEW_ITEMS):
        return {}  # the agent recorded that the windows are not seen / covered
    home = room.place in (None, "home") or (room.place or "").endswith(("cafe", "restaurant", "bakery"))
    return {"window_view": {"openings": seen, **_generic_windows(s), "stops_finish": True},
            "window_view_hint": ("window_view: nothing is outside the room, so its windows show a gray void, and "
                                 "finish() stops here" + (" (with lighting daylight it is the issue window_void too)"
                                                          if room.lighting == "daylight" else "")
                                 + ". " + _window_way_out(home))}


def _window_way_out(home: bool) -> str:
    """What to do about windows onto nothing, the same in window_view_hint and the window_void issue."""
    return ("To show ground and sky, set_room(site=true) (asphalt and sun"
            + ("; a house or a log cabin: site={\"ground\": \"grass\"}" if home else "")
            + "). If no render shows the windows, or blinds / curtains cover them, record that instead: "
            "set_assumptions([{item: \"window_view\", value: <why, in the user's language>}])")


WINDOW_VIEW_ITEMS = ("window_view", "窓の外")  # the assumption that the windows' outside is not seen


PHOTO_COMPARE_ITEMS = ("photo_compare", "写真との比較")  # the assumption that the photos cannot be compared


def _assumed(s: ResolvedScene, items: tuple[str, ...]) -> bool:
    """Whether an assumption row (of the room or of any object) starts with one of these items: 「窓の外の景色」
    counts as 窓の外, window_view_w1 as window_view."""
    return any(a.item.strip().lower().startswith(items) for a in s.spec.assumptions)


SHOP_HINTS = {
    "empty_shelves": "empty_shelves: stock them (set_room(density='normal' or 'lived_in') in a shop of a kind, or "
                     "set_fill with a product); boards no product fits stay empty, say so",
    "empty_floor": "empty_floor: add fixtures there (another row: set_array count / rows, or add_objects), or make "
                   "the room smaller with set_room; a patch by the door may stay free",
    "wide_aisle": "wide_aisle: set_array(aisle=<the place's aisle width, or the photo's when one was measured>) or "
                  "move the rows closer",
}


def _usability_hint(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """What to do next about a shop's empty shelves / floor."""
    kinds = {r["kind"] for r in rows}
    hints = [h for k, h in SHOP_HINTS.items() if k in kinds]
    return {"usability_hint": hints} if hints else {}


def _usability(s: ResolvedScene) -> list[dict[str, Any]]:
    """Usability warnings: not errors; the layout works but is awkward to use."""
    from agentic_sim_world_gen.layout.usability import usability

    try:
        return [{"kind": i.kind, "objects": list(i.objects), "detail": i.detail} for i in usability(s)]
    except Exception as e:  # a warning pass must never break status
        return [{"kind": "usability_error", "objects": [], "detail": f"{type(e).__name__}: {e}"}]


def _taste_pools(s: ResolvedScene, d: Path, search: bool = False) -> dict[str, list[dict[str, Any]]]:
    """The wider search per object that the taste check measures against, from d/taste_pool.json.
    Objects whose query / size limits changed since are left out (stale), unless search=True: then they are
    searched again (taste.POOL matches, as _find_candidates ranks them) and the file is rewritten."""
    from agentic_sim_world_gen import taste

    f = d / taste.POOL_FILE
    try:
        saved = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    out, changed = {}, False
    stale = [o for it in taste.items_of(s) if (o := s.obj(it.id)) and (saved.get(it.id) or {}).get("key") != taste.pool_key(o)]
    with _searching(stale if search else [], taste.POOL):
        for it in taste.items_of(s):
            o = s.obj(it.id)
            key = taste.pool_key(o)
            e = saved.get(it.id)
            if e and e.get("key") == key:
                out[it.id] = e["candidates"]
            elif search:
                out[it.id] = _find_candidates(o, taste.POOL)
                saved[it.id] = {"key": key, "query": o.query, "candidates": out[it.id]}
                changed = True
    if changed:
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        tmp.replace(f)
    return out


def _taste(s: ResolvedScene, d: Path) -> dict[str, Any] | None:
    """Taste warnings from cached thumbnail embeddings and the saved pools only (the model is loaded
    and the pools are searched by check_taste)."""
    from agentic_sim_world_gen import taste

    try:
        r = taste.report(s, cache_only=True, pools=_taste_pools(s, d))
    except Exception as e:  # a warning pass must never break status
        return {"error": f"{type(e).__name__}: {e}"}
    return None if r.get("note") else r  # fewer than 3 objects: nothing to say


def check_taste(scene: str | Path, embedder: Any = None) -> dict[str, Any]:
    """Search a wider pool per object (query + alt_queries, taste.POOL matches; kept in taste_pool.json), embed
    its thumbnails (the image model is optional; skipped with the reason when it is missing) and report the
    selected assets that do not go with the rest, with assets of the same kind that fit the others
    better. Suggested assets from the pool are added to that object's candidates (at the end, so view_candidates
    and select_asset see them); the selection is never changed. status shows the same from the caches."""
    from agentic_sim_world_gen import taste

    s = load(scene)
    d = _resolved_path(scene).parent
    if embedder is None:
        embedder, why = taste.load_embedder()
        if embedder is None:
            _event(scene, f"テイストの確認：スキップ（{why}）")
            return {"taste": {"skipped": why}}
    with _long_step(scene, "taste", "テイストの確認中（候補を広く検索して画像埋め込み）"):
        pools = _taste_pools(s, d, search=True)
        r = taste.report(s, embedder, cache_only=False, pools=pools)
        added = _add_taste_alternatives(s, r, pools)
        if added:  # the candidates changed, the selection did not
            from agentic_sim_world_gen.preview.candidates import write_html

            s.save(_resolved_path(scene))
            write_html(s, d / "candidates.html")
    n = len(r.get("outliers") or [])
    _event(scene, f"テイストの確認：外れている物 {n} 件" if n else "テイストの確認：外れている物なし",
           (r["outliers"][0]["object"] if n else None), level=None if n else "ok")
    return {"taste": r}


def _add_taste_alternatives(s: ResolvedScene, r: dict[str, Any], pools: dict[str, list[dict[str, Any]]]) -> int:
    """Append the suggested pool assets to their object's candidates and give the suggestion its index."""
    n = 0
    for row in r.get("outliers") or []:
        p = _placement(s, row["object"])
        for a in row.get("alternatives") or []:
            if a.get("index") is None:
                a["index"] = _add_pool_candidate(p, pools.get(row["object"]) or [], a["uri"])
                a.pop("uri", None)
                n += 1
    return n


def _add_pool_candidate(p: Placement, pool: list[dict[str, Any]], uri: str) -> int:
    """Index of the candidate with this uri, appending it from the taste pool or an earlier search_assets result
 when it is not there yet."""
    uris = [c.get("uri") for c in p.candidates]
    if uri in uris:
        return uris.index(uri)
    c, origin = next((c for c in pool if c.get("uri") == uri), None), "taste"
    if c is None:
        c, origin = _read._SEARCHED.get(uri), "search"
    if c is None:
        raise KeyError(f"'{p.object_id}' has no candidate, taste suggestion or search_assets result with uri {uri}; "
                       "search for it with search_assets or research_object first")
    p.candidates.append({**c, "from": origin})
    return len(p.candidates) - 1


def _name(s: ResolvedScene, object_id: str) -> str:
    o = s.obj(object_id)
    return o.label or o.id


def _short(c: dict[str, Any], i: int) -> dict[str, Any]:
    r = record_from_dict(c)
    return {
        "index": i,
        "name": r.name,
        "caption": r.caption,
        "size_m": [round(v, 2) for v in r.size_m],
        "license": r.license,
        **({"screens": [x["material"] for x in r.screens]} if r.screens else {}),
        "match": c.get("match"),
    }


def _source_errors() -> dict[str, Any]:
    """Search sources that failed since the last report (e.g. SimReady Central unreachable)."""
    errs = getattr(_provider, "errors", None)
    if not errs:
        return {}
    out = {"source_errors": list(dict.fromkeys(errs))}
    errs.clear()
    return out


def _light_stock(p: Placement) -> tuple[Placement, bool]:
    """The placement with its first good (not weak) candidate light enough to stock by the hundred selected;
    heavy = True when good ones exist but all are heavier (scanned assets). With no good candidate at all
    (every one a stand-in) the first light stand-in is taken instead."""
    from agentic_sim_world_gen.scene import decor

    good = [i for i, c in enumerate(p.candidates) if not (c.get("match") or {}).get("weak")]
    pool = good or list(range(len(p.candidates)))
    light = [i for i in pool if _mutate._faces(record_from_dict(p.candidates[i])) <= decor.STOCK_FACES_MAX]
    if not light:
        return p, bool(good)
    return (p if light[0] == p.selected else p.model_copy(update={"selected": light[0]})), False


COMPASS_JA = ("東", "北東", "北", "北西", "西", "南西", "南", "南東")


VARIANTS_DIR = "variants"  # <scene>/variants/{index.html, summary.json, NN/}


def make_variants(scene: str | Path, count: int = 4, seed: int = 0, vary: list[str] | None = None,
                  size_jitter: float = 0.1, compose: bool = True, tries: int = 4) -> dict[str, Any]:
    """Make `count` variations of the scene, each a scene of its own in <scene>/variants/NN/: other assets
    (among the first good candidates, never a substitute), objects against a wall moved along it, floor / wall
    presets usual for the place, and the room size within ±size_jitter (rectangular rooms). vary: which of
    assets / layout / materials / size (all by default). A draw with more layout issues than the source is drawn
    again (up to `tries`; the one with the fewest is kept and flagged). Each variant gets its scene.usda (compose)
    and LICENSES.md; <scene>/variants/index.html shows them side by side. The same seed gives the same variants;
    running it again replaces the folder. If the source has a nav map, each variant gets its own nav/ (map, goals,
    world.sdf) for the same robot; never the isaac=true map."""
    import random

    from agentic_sim_world_gen import variants

    s = load(scene)
    d = _resolved_path(scene).parent
    if s.spec.layout_options:
        raise ValueError("layout options are still open: choose_layout first")
    if not 1 <= count <= 50:
        raise ValueError("count: 1-50")
    kinds = tuple(vary) if vary else variants.KINDS
    base_issues = len(_issues(s))
    data = variants.absolute_paths(s.model_dump(mode="json"), d.resolve())
    nav_args = _isaac._nav_args(d / _isaac.NAV_DIR)  # empty: the source has no map
    out = d / VARIANTS_DIR
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    warnings = []
    if not nav_args and (d / _isaac.NAV_DIR / "nav.json").exists():
        warnings.append("nav/nav.json cannot be read, so the variants get no nav/: make it again with nav_map")
    rows = []
    for n in range(count):
        best, drawn = None, 0
        for t in range(max(1, tries)):
            drawn = t + 1
            c = ResolvedScene.model_validate(data)
            changes = variants.vary(c, random.Random(f"{seed}:{n}:{t}"), kinds, size_jitter)
            k = len(_issues(c))
            if best is None or k < best[0]:
                best = (k, c, changes, t)
            if k <= base_issues:
                break
        k, c, changes, t = best
        vd = out / f"{n:02d}"
        c.spec.name = f"{s.spec.name}_v{n:02d}"
        c.spec.assumptions = [a for a in c.spec.assumptions if a.item != "variant"] + [Assumption(
            item="variant", value=f"{d.name} の {n:02d}（seed {seed}）", given=False,
            basis="make_variants：" + ("、".join(x["text"] for x in changes) or "変更なし"))]
        st = _save(c, vd, f"バリエーション {n:02d}（{d.name}、seed {seed}）：" + ("、".join(x["text"] for x in changes) or "変更なし"))
        row = {"name": f"{n:02d}", "dir": str(vd), "issues": len(st["issues"]), "tries": drawn, "changes": changes,
               **({"more_issues": True} if k > base_issues else {})}
        if compose:
            try:
                compose_scene(vd, log=False)
                license_report(vd)
                row["usd"] = str(vd / "scene.usda")
            except Exception as e:  # a variant that does not compose is reported, the others still are made
                row["compose_error"] = f"{type(e).__name__}: {e}"
        if nav_args:
            try:
                nv = _isaac.nav_map(vd, **nav_args)
                if not nv.get("ok"):
                    raise RuntimeError(nv.get("error"))
                row["nav"] = {"dir": str(vd / _isaac.NAV_DIR), "reachable": nv["reachable"]}
                warnings += [f"variant {n:02d}: {w}" for w in nv.get("warnings", [])]
            except Exception as e:  # reported like compose_error
                row["nav_error"] = f"{type(e).__name__}: {e}"
        (vd / "variant.json").write_text(json.dumps({"source": str(d.resolve()), "seed": seed, "index": n, **row},
                                                    ensure_ascii=False, indent=1), encoding="utf-8")
        rows.append(row)
    variants.write_index(out, s, rows, base_issues, seed, kinds)
    warnings += [f"variant {r['name']}: {r['issues']} issues after {r['tries']} draws (the source has {base_issues})"
                for r in rows if r.get("more_issues")]
    warnings += [f"variant {r['name']}: compose failed ({r['compose_error']})" for r in rows if "compose_error" in r]
    warnings += [f"variant {r['name']}: nav_map failed ({r['nav_error']})" for r in rows if "nav_error" in r]
    if not any(r["changes"] for r in rows):
        warnings.append("nothing to vary: no object has 2+ good candidates or stands against a wall, the finishes "
                        "are not presets, and the room is not a rectangle")
    _event(scene, f"バリエーションを {count} 件作成（seed {seed}）：{VARIANTS_DIR}/index.html")
    return {"ok": True, "dir": str(out), "index": str(out / "index.html"), "source_issues": base_issues,
            "variants": [{k2: v for k2, v in r.items() if k2 != "changes"} | {"changes": [x["text"] for x in r["changes"]]}
                         for r in rows], "warnings": warnings}


MOVED_DIR = "moved"  # <scene>/moved/NN/


def make_moved_copies(scene: str | Path, counts: list[int], distance: tuple[float, float] = (0.5, 1.5),
                      seed: int = 0, compose: bool = True) -> dict[str, Any]:
    """Copies of the scene in which furniture moved after the map was made: <scene>/moved/NN/ for each number
    NN in counts, with that many pieces shifted by distance [m] (min, max) and the source's nav/ and ros/ as they
    are, so the map is the old one. 0 is the same layout. See agentic_sim_world_gen.moved for what moves and how. moved.json says
    what moved, and which places have furniture on them or are cut off. Running it again replaces the folder."""
    from agentic_sim_world_gen import moved, nav, variants
    from agentic_sim_world_gen.footprint import half_width
    from agentic_sim_world_gen.preview.page import scene_hash
    from agentic_sim_world_gen.service.robot import ROS_DIR

    lo, hi = float(distance[0]), float(distance[1])
    if not 0 < lo <= hi:
        raise ValueError("distance: 0 < min <= max")
    counts = sorted(set(counts))
    if not counts or counts[0] < 0:
        raise ValueError("counts: numbers of moved pieces, from 0 on")
    s = load(scene)
    d = _resolved_path(scene).parent
    if s.spec.layout_options:
        raise ValueError("layout options are still open: choose_layout first")
    nav_dir, ros_dir = d / _isaac.NAV_DIR, d / ROS_DIR
    try:
        made = json.loads((nav_dir / "nav.json").read_text()).get("made_from")
        places = json.loads((nav_dir / "places.json").read_text())["places"]
        rb = json.loads((nav_dir / "robot.json").read_text())
    except (OSError, ValueError, KeyError) as e:
        raise ValueError(f"no usable map in {nav_dir} ({e}): run nav_map first") from None
    if made != scene_hash(d):
        raise ValueError("the scene changed after its map was made: run nav_map again first (0 moved pieces must fit the map)")
    try:
        robot = json.loads((ros_dir / "robot.json").read_text())
        pose, radius, half = robot["pose"], float(robot["radius"]), half_width(robot)
    except (OSError, ValueError, KeyError) as e:
        raise ValueError(f"no usable robot in {ros_dir} ({e}): run add_robot first") from None
    # half the width, as nav_map: a circle out to the corners calls places lost that a long robot does reach
    body = nav.Robot(radius=half, height=rb["height"], min_height=rb["min_height"], step=rb["step"])
    start = moved.Start(pose["x"], pose["y"], max(radius, rb["radius"]), rb["height"])

    data = variants.absolute_paths(s.model_dump(mode="json"), d.resolve())
    base = ResolvedScene.model_validate(data)
    moved.freeze(base)
    solve(base)
    movable = moved.pieces(base, rb["min_height"])
    if counts[-1] > len(movable):
        raise ValueError(f"{counts[-1]} pieces to move, but the scene has only {len(movable)} that can: {', '.join(movable)}")
    moves = moved.plan(base.model_copy(deep=True), counts[-1], (lo, hi), seed, start, movable)
    if len(moves) < counts[-1]:
        raise ValueError(f"only {len(moves)} of {len(movable)} pieces have room to move {lo}-{hi} m: "
                         "ask for fewer, another distance or another seed")
    already = moved.lost_places(base, places, body, (start.x, start.y))  # not the doing of what moved: driven to
    out = d / MOVED_DIR
    shutil.rmtree(out, ignore_errors=True)
    rows = []
    for n in counts:
        c = base.model_copy(deep=True)
        moved.apply(c, moves[:n])
        c.spec.name = f"{s.spec.name}_moved{n:02d}"
        vd = out / f"{n:02d}"
        _save(c, vd, f"地図を作った後に家具が {n} 点動いた写し（{d.name}、seed {seed}）", fix=False)
        shutil.copytree(nav_dir, vd / _isaac.NAV_DIR)
        shutil.copytree(ros_dir, vd / ROS_DIR)
        row = {"moved": n, "of": len(movable), "seed": seed, "distance": [lo, hi], "moves": moves[:n],
               "lost_places": {i: v for i, v in moved.lost_places(c, places, body, (start.x, start.y)).items()
                               if i not in already}}
        (vd / "moved.json").write_text(json.dumps({"format_version": 1, "source": str(d.resolve()), **row},
                                                  ensure_ascii=False, indent=1), encoding="utf-8")
        if compose:
            compose_scene(vd, log=False)
            license_report(vd)
        rows.append({**row, "dir": str(vd)})
    _event(scene, f"家具が動いた写しを {len(rows)} 件作成（seed {seed}）：{MOVED_DIR}/")
    return {"ok": True, "dir": str(out), "copies": rows}


def _refs(o: ObjectSpec) -> set[str]:
    lay = o.layout
    out = {o.fill.on} if o.fill is not None else set()
    if lay is not None:
        out |= {r for r in (lay.on, lay.next_to, lay.in_front_of) if r}
    return out


def _tint_warnings(stage) -> list[str]:
    """The tints compose could not paint (customData agentic_sim_world_gen:tint with an error), as warnings (#31)."""
    out = []
    objs = stage.GetPrimAtPath("/World/Objects")
    for p in objs.GetChildren() if objs else []:
        for color, d in (p.GetCustomDataByKey("agentic_sim_world_gen:tint") or {}).items():
            if err := d.get("error"):
                pats = f" (materials {d['materials']})" if d.get("materials") else ""
                out.append(f"tint {color} on {p.GetName()}{pats}: {err} - see describe_asset for the material names")
    return out


def _tint_report(stage) -> list[dict[str, Any]]:
    """The tints that guessed the main color (no `materials`): what was painted, its share of the asset's surface
    and the next largest materials, so the agent can see a wrong pick and name one (a desk's metal frame,
    a chair's plastic, a cabinet's chrome were painted and the agent read the unchanged look as "no color")."""
    out = []
    objs = stage.GetPrimAtPath("/World/Objects")
    for p in objs.GetChildren() if objs else []:
        for color, d in (p.GetCustomDataByKey("agentic_sim_world_gen:tint") or {}).items():
            if "others" in d and "error" not in d:
                out.append({"object": p.GetName(), "color": color, "painted": d.get("materials"),
                            "share": d.get("share"), "others": d["others"]})
    return out


def _screen_warnings(stage) -> list[str]:
    """The screen images compose could not show (customData agentic_sim_world_gen:screen with an error), as warnings."""
    out = []
    objs = stage.GetPrimAtPath("/World/Objects")
    for p in objs.GetChildren() if objs else []:
        d = p.GetCustomDataByKey("agentic_sim_world_gen:screen") or {}
        if err := d.get("error"):
            out.append(f"screen on {p.GetName()}: {err}")
        for mat, x in (d.get("screens") or {}).items():
            if err := x.get("error"):
                out.append(f"screen on {p.GetName()} ({mat}): {err}")
    return out


def _fixed_warnings(stage) -> list[str]:
    """Fixed objects whose parts compose could not read (an http asset not fetched yet, customData
    agentic_sim_world_gen:fixed_unscanned): only the root lost its body."""
    ids = []
    objs = stage.GetPrimAtPath("/World/Objects")
    for p in objs.GetChildren() if objs else []:
        if any(q.GetCustomDataByKey("agentic_sim_world_gen:fixed_unscanned") for q in [p, *p.GetChildren()]):
            ids.append(p.GetName())
    if not ids:
        return []
    return [(f"fixed on {', '.join(ids)}: the asset's parts could not be read (offline, not fetched yet), so only "
             "the root lost its rigid body and parts with their own bodies still move; compose again online or "
             "localize")]


def _screens_off(stage) -> list[str]:
    """Objects whose screen compose switched off because of room.place (customData agentic_sim_world_gen:screen off)."""
    objs = stage.GetPrimAtPath("/World/Objects")
    return [p.GetName() for p in (objs.GetChildren() if objs else [])
            if (p.GetCustomDataByKey("agentic_sim_world_gen:screen") or {}).get("off") == "place"]


def compose_scene(scene: str | Path, out: str | Path | None = None, localize: bool = False,
                  log: bool = True, not_in_photos: dict[str, str] | None = None) -> dict[str, Any]:
    """log=False: no history entry of its own (the preview page rewrites the USD after each edit) and no photo
    gate. not_in_photos: {object id: why} for furniture the photos cannot locate, or a located id removed on
    purpose (merged into an array) (kept; "" removes one)."""
    with usd_lock:
        try:
            return _compose_scene(scene, out, localize, log, not_in_photos)
        except Exception as e:  # its traceback would keep the stage, so scene.usda, open after the lock is released
            traceback.clear_frames(e.__traceback__)
            raise


def _compose_scene(scene: str | Path, out: str | Path | None, localize: bool, log: bool,
                   not_in_photos: dict[str, str] | None) -> dict[str, Any]:
    from agentic_sim_world_gen.preview.page import mark, scene_hash
    from agentic_sim_world_gen.usd.compose import compose

    path = _resolved_path(scene)
    made_from = scene_hash(path.parent)  # before it is read: an edit while it composes leaves the USD stale
    s = ResolvedScene.load(path)
    if s.spec.layout_options and log:
        raise ValueError("layout options are still open: choose_layout(name) with the user's pick, or 'best', first")
    if not_in_photos:
        _photos._set_photo_exempt(path.parent, not_in_photos, {o.id for o in s.spec.objects})
    if log and (why := _photos._photo_gate(s, path.parent)):
        raise ValueError(why)
    from agentic_sim_world_gen.assets.providers.isaac_index import rebase_uri

    # Isaac bundled assets follow ISAAC_ASSETS_ROOT at compose time too (local/Nucleus copy)
    uri_map = {a.uri: u for p in s.placements if (a := p.asset) and (u := rebase_uri(a))}
    warnings: list[str] = []
    from agentic_sim_world_gen.assets.localize import localize as _localize
    from agentic_sim_world_gen.assets.localize import screened_remote, tinted_remote

    if localize:
        uri_map.update(_localize(s))
    elif tinted := tinted_remote(s) | screened_remote(s):  # a tint / a found screen needs the materials (#31)
        what = "tint" if not screened_remote(s) else "screen" if not tinted_remote(s) else "tint / screen"
        try:
            uri_map.update(_localize(s, only=tinted))
        except ImportError:
            warnings.append(f"{what} on {', '.join(sorted(tinted))} not applied: the asset is a Hugging Face URL "
                            "and huggingface_hub (extra `hf`) is not installed to fetch it")
        except Exception as e:
            warnings.append(f"{what} on {', '.join(sorted(tinted))} not applied: could not fetch the asset "
                            f"({type(e).__name__}: {str(e)[:200]})")
    # a monitor / TV off only because of room.place: from the cache if it is there, never downloaded for it
    dark = screened_remote(s, by_place=True)
    if dark and not localize:
        try:
            uri_map.update(_localize(s, only=dark, cached_only=True))
        except Exception:  # no huggingface_hub, a broken cache: left lit, listed below
            pass
    not_off = sorted(p.object_id for p in s.placements if p.object_id in dark and p.asset.uri not in uri_map)
    out_path = Path(out) if out else path.parent / "scene.usda"
    stage = compose(s, out_path, uri_map=uri_map)
    warnings += _tint_warnings(stage) + _screen_warnings(stage) + _fixed_warnings(stage)
    tints = _tint_report(stage)
    if out_path == path.parent / "scene.usda":
        mark(path.parent, "usd", made_from)
    if log:
        _event(scene, f"USD を書き出し：{out_path.name}")
    else:
        _redraw(scene)  # the page shows the USD as up to date, the last step stays the edit
    st = _read.status(path)
    res = {"usd": str(out_path), "localized_assets": len(uri_map), "issues": st["issues"]}
    if warnings:
        res["warnings"] = warnings
    if tints:
        res["tints"] = tints
        res["tints_hint"] = ("a tint without materials painted the main color it guessed (painted, its share of "
                             "the surface): if that is not the part the user meant, set_tint again with "
                             "materials=[one of others]")
    if off := _screens_off(stage):
        res["screens_off"] = off
        res["screens_off_hint"] = ("these monitors / TVs were switched off (black) because of room.place; "
                                   "say so, and if the user wants them lit, set_screen(object_id, \"on\")")
    if not_off:
        res["screens_off_not_applied"] = not_off
        res["screens_off_not_applied_hint"] = (
            "monitors / TVs room.place would switch off, left as the asset has them: a Hugging Face asset not "
            "fetched yet (its screen may glow); set_screen(object_id, \"off\") fetches it and switches it off")
    if log and (h := st.get("photo_compare_hint")) and "small_moves" not in st.get("photo_compare", {}):
        res["next"] = h
    return res


def license_report(scene: str | Path) -> dict[str, Any]:
    """Licenses of the selected assets, attribution lines and warnings. Also writes LICENSES.md."""
    from agentic_sim_world_gen.license import report, to_markdown

    s = load(scene)
    r = report(s)
    md = _resolved_path(scene).parent / "LICENSES.md"
    md.write_text(to_markdown(s, r), encoding="utf-8")
    _event(scene, "ライセンスを確認して LICENSES.md に記録" + (f"（注意 {len(r['warnings'])} 件）" if r["warnings"] else ""))
    return {**r, "file": str(md)}


def license_brief(r: dict[str, Any]) -> dict[str, Any]:
    """license_report for the agent: per license the objects using it, the attribution lines, the
    warnings, the sources without per-object versions and the credits without their users. The full report
    (19k characters in a shop, every asset's origin and sha256) stays in LICENSES.md and full=true."""
    out = {k: v for k, v in r.items() if k not in ("assets", "sources", "credits")}
    out["objects"] = {lic: sorted({a.get("label") or a.get("object_id") or a.get("asset") for a in items})
                      for lic, items in (r.get("assets") or {}).items()}
    out["attribution_lines"] = list(dict.fromkeys(a["attribution"] for items in (r.get("assets") or {}).values()
                                                  for a in items if a.get("attribution")))
    out["sources"] = [{"from": s.get("from"), "versions": list(s.get("versions") or {}), "count": s.get("count")}
                      for s in r.get("sources") or []]
    out["credits"] = [{k: v for k, v in c.items() if k != "used_by"} | {"used_by": len(c.get("used_by") or [])}
                      for c in r.get("credits") or []]
    out["brief"] = "per-asset origins, versions and hashes are in LICENSES.md (file); license_report(full=true) for them here"
    return out


from agentic_sim_world_gen.service import edits as _edits  # noqa: F401
from agentic_sim_world_gen.service import fixes as _fixes
from agentic_sim_world_gen.service import isaac as _isaac
from agentic_sim_world_gen.service import mutate as _mutate
from agentic_sim_world_gen.service import photos as _photos
from agentic_sim_world_gen.service import read as _read
from agentic_sim_world_gen.service.building import make_building  # noqa: F401
from agentic_sim_world_gen.service.edits import (  # noqa: F401
    _MAX_ROOM_HEIGHT_M,
    _MAX_ROOM_M,
    _OTHER_KIND,
    _WINDOW_WORDS,
    BLIND_PLACES,
    CHOICES,
    FIXED_WINDOW_PLACES,
    FURNITURE_HEIGHT_TOL,
    FURNITURE_TOL,
    REASONS,
    SHOP_WINDOW_W,
    SURFACE_JA,
    SURFACES_FILE,
    _anon,
    _check_room_size,
    _cover_size,
    _fit_generic_curtain,
    _generic_curtain_size,
    _is_material_query,
    _material_query,
    _missing_row,
    _move,
    _no_switch,
    _placed_by_user,
    _record_choice,
    _surface_ja,
    _surfaces,
    _unfit_window_asset,
    _window_size,
    _write_surfaces,
    add_object,
    add_objects,
    cover_query,
    duplicate_object,
    fill_windows,
    furniture_object,
    import_floor_plan,
    move_object,
    move_objects,
    note_missing,
    recheck_missing,
    remove_object,
    research_object,
    select_asset,
    select_surface,
    set_array,
    set_collider,
    set_fill,
    set_layout,
    set_room,
    set_screen,
    set_tint,
    set_variants,
    surface_thumbnails,
    try_move,
    window_query,
)
from agentic_sim_world_gen.service.fixes import (  # noqa: F401
    AUTO_FIX_EXTRA,
    AUTO_FIX_ITEM,
    AUTO_FIX_KINDS,
    AUTO_FIX_TRIALS,
    FIX_WHY,
    HANG_ABOVE,
    PLACED_WORDS,
    _apply_fix,
    _assumption_view,
    _auto_assumptions,
    _auto_fix,
    _issue_list,
    _record_fixes,
    _request_view,
    _user_placed,
    auto_fix_on,
    check_request,
    set_auto_fix,
)
from agentic_sim_world_gen.service.isaac import (  # noqa: F401
    _DETAIL_MAX,
    _DROP_MIN,
    _DROP_SPREAD,
    _GROUPS_MAX,
    _LIST_MAX,
    _LIVE_CHECK,
    _QUIET_M,
    _REPORT_LISTS,
    _UNITS_NOTE,
    AISLE_STEP,
    CHANGED_SHEET,
    CHECK_SCRIPT,
    COMPARE_FAILURES,
    COMPARE_JSON,
    COMPARE_MEASURE,
    COMPARE_ROUNDS,
    FIT_BASIS,
    FRONT_VIEWS_SCRIPT,
    LIVE_DEFAULT,
    NAV_DIR,
    NAV_MAP_SCRIPT,
    NOT_SEEN,
    ORBIT_DIR,
    PHOTO_AISLE_BASIS,
    POSE_KEYS,
    RENDER_DIFF_FRAC,
    RENDER_DIFF_LEVEL,
    RENDER_DIFF_W,
    RENDER_VIEW_SCRIPT,
    SDG_SCRIPT,
    SHOWN_JSON,
    SMALL_MOVE_M,
    SMALL_TURN_DEG,
    URDF_IMPORTER,
    URDF_SCRIPT,
    _apply_fit,
    _changed_rows,
    _check_in_isaac,
    _check_key,
    _check_live,
    _check_view,
    _collider_map,
    _compare_failed,
    _compare_state,
    _dropped,
    _group_names,
    _isaac_failure,
    _isaac_groups,
    _isaac_mode,
    _layout_shape,
    _live_address,
    _live_risk,
    _measure_short,
    _nav_args,
    _nav_compare,
    _nav_view,
    _photo_aisle_view,
    _photo_inputs,
    _purpose_probe,
    _record_compare,
    _render_diff,
    _round_hint,
    _row_key,
    _run_isaac,
    _side_by_side,
    _small_moves,
    _stamp_nav,
    _use_photo_aisle,
    check_in_isaac,
    compare_photo,
    convert_urdf,
    fit_photos,
    front_stage,
    front_targets,
    front_views,
    generate_data,
    isaac_python,
    live_available,
    live_exec,
    measure_photo,
    nav_ja,
    nav_map,
    stop_running,
    summarize_report,
    urdf_cache_key,
    urdf_cache_root,
)
from agentic_sim_world_gen.service.map3d import map_3d  # noqa: F401
from agentic_sim_world_gen.service.moveit_scene import moveit_scene  # noqa: F401
from agentic_sim_world_gen.service.mutate import (  # noqa: F401
    _ITEM_WORDS,
    AUTO_BASIS,
    CEILING_LIGHT_RE,
    FIXTURE_BASIS,
    FIXTURE_ITEM,
    NO_ISAAC,
    NOT_CEILING_LIGHT_RE,
    ROOM_ITEMS,
    SKIP_JA,
    START_STEPS,
    _add_decor,
    _apply_density,
    _bodies,
    _check_brief,
    _decor_for,
    _default_fixtures,
    _draft_look,
    _drawn,
    _drop,
    _empty_windows,
    _faces,
    _finish_gate,
    _free_levels,
    _has_isaac,
    _host_problems,
    _is_ceiling_light,
    _learn,
    _notes_view,
    _object_words,
    _out_root,
    _problems,
    _report_must_include,
    _retry_decor,
    _retryable,
    _room_words,
    _skipped_text,
    _surface_words,
    _units,
    _usd_fresh,
    add_note,
    assumption_feedback,
    create_scene,
    finish,
    forget_preference,
    get_preferences,
    refresh,
    resolve_notes,
    set_assumptions,
    show_gallery,
    start_from_example,
    start_scene,
)
from agentic_sim_world_gen.service.photos import (  # noqa: F401
    PHOTO_EXEMPT,
    PHOTO_GONE,
    PUSH_IN_M,
    PUSH_STEP_M,
    _camera_warnings,
    _floor_furniture,
    _located,
    _photo_exempt,
    _photo_gate,
    _photo_placement,
    _placement_warnings,
    _push_inside,
    _set_photo_exempt,
    place_from_photos,
    set_input,
)
from agentic_sim_world_gen.service.read import (  # noqa: F401
    _AXIS_WORDS,
    _PROCESS,
    _SEARCHED,
    AXIS_JA,
    BRIEF_CAPTION,
    BRIEF_OTHERS,
    CONTRAST_AXES,
    CONTRAST_BASIS,
    CONTRAST_JA,
    CONTRAST_SCALE,
    DEFAULT_ROBOT_RADIUS,
    DRAFT_AXES,
    DRAFT_BASIS,
    DRAFT_SCALES,
    JA,
    LANG_HINTS,
    LANG_NAMES,
    MOOD_BASIS,
    MOOD_FIELDS,
    MOOD_ROOM_WORDS,
    NOT_IN_CATALOG_CHOICES,
    OPTIONS_DIR,
    PICTURE_PX,
    PICTURES_SEEN,
    PURPOSE_BASIS,
    REPLY_GIST,
    REPLY_KEEP,
    REPLY_STATE,
    REPLY_USABILITY,
    SEARCHED_MAX,
    SHEET_OBJECTS,
    SHEET_TILE,
    STORE_FIXTURES,
    THUMB_PX,
    _apply_option,
    _best,
    _conflicts_view,
    _contrast_done,
    _contrast_steps,
    _decor_line,
    _digest,
    _doubtful,
    _draft_words,
    _facing_view,
    _feedback_view,
    _gist,
    _is_hint,
    _issues_short,
    _lang_first,
    _lang_view,
    _mood_conflicts,
    _mood_furniture,
    _mood_view,
    _one_line,
    _option_scene,
    _options_view,
    _picture_view,
    _purpose_missing,
    _purpose_next,
    _purpose_view,
    _rate_option,
    _room_item,
    _room_view,
    _seen_pictures,
    _sheet,
    _shrink,
    _size_options,
    _standing_hint,
    _substitute_line,
    _substitute_view,
    _surfaces_short,
    _undo_mood,
    _usability_short,
    _with_decor,
    _without_sub_hints,
    _write_options,
    apply_mood,
    brief,
    candidate_sheets,
    candidate_thumbnails,
    choose_contrast,
    choose_layout,
    draft_axes,
    kind_availability,
    language_hint,
    latest_language,
    moods,
    open_preview,
    picture_images,
    propose_contrast,
    propose_drafts,
    propose_layouts,
    reply,
    scene_language,
    search_assets,
    set_purpose,
    shown_pictures,
    status,
    with_language,
)
from agentic_sim_world_gen.service.rmf_map import rmf_map  # noqa: F401
from agentic_sim_world_gen.service.robot import add_robot  # noqa: F401
from agentic_sim_world_gen.service.ros2_pkg import ros2_package  # noqa: F401
from agentic_sim_world_gen.service.slam import slam_eval  # noqa: F401
