"""Per-asset cards: what an asset really is and how it behaves, looked at once instead of in every scene.

A card is one line of src/agentic_sim_world_gen/data/asset_cards.jsonl.gz (AGENTIC_SIM_WORLD_GEN_ASSET_CARDS: another file, `0`: none),
made by scripts/build_asset_cards.py from two kinds of look:

  look (pictures, by a VLM or a person)   kind, also, front_deg, colors, materials, features, mount
  drop (Isaac Sim, the asset alone)        physics: {stable, moved_m, sink_m, bodies, colliders}

    {"key": "wooden_pallet_a01/sm_wooden_pallet_a01_01", "kind": "pallet", "also": ["skid"], "front_deg": 0,
     "colors": ["brown"], "materials": ["wood"], "features": {"legs": false},
     "physics": {"stable": true, "moved_m": 0.002, "sink_m": 0.0, "bodies": 1}, "by": {"look": "...", "drop": "..."}}

The key is the asset's folder and file name (no extension, lower case), so it is the same for the public URL, a
local ISAAC_ASSETS_ROOT and a pinned SimReady Central version. What uses a card:
  rerank.score          kind / also: an asset whose card names another thing is another kind (weak), one whose
                        card names the thing asked for counts as that class; colors / materials count as its words
  frame.asset_front_deg front_deg, after the record's own and KNOWN_FRONTS
  service candidates    physics that failed alone (unstable, sunk, no collider) -> match.card, behind the others
The drop puts every asset on a floor. For a thing that hangs (`mount`: "ceiling" or "wall", from the look: a
curtain on a ceiling rail falls over on a floor) moving or sinking there says nothing and is not an issue.
Only what a card says is used: a card without `kind` changes no ranking, one without `physics` no order.
"""

from __future__ import annotations

import gzip
import json
import os
import re
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

DATA = Path(__file__).resolve().parents[1] / "data"
FILE = "asset_cards.jsonl.gz"
SINK_M = 0.01  # check_core's limit for "sunk"
MOVE_M = 0.05  # the settle's default move_tol
MOUNTS = ("floor", "on", "wall", "ceiling")  # where the thing lives; "on" = on a table or shelf
HUNG = ("wall", "ceiling")


def path() -> Path | None:
    s = _path_str()
    return Path(s) if s is not None else None


@lru_cache(maxsize=65536)  # score() asks for every asset of every search
def key(uri: str) -> str:
    """Folder and file name of a URI or path, without the query and the extension, lower case."""
    p = PurePosixPath(uri.split("?", 1)[0].replace("\\", "/"))
    stem = re.sub(r"\.usd[acz]?$", "", p.name, flags=re.IGNORECASE)
    return f"{p.parent.name}/{stem}".lower()


def read(file: Path) -> dict[str, dict[str, Any]]:
    opener = gzip.open if file.suffix == ".gz" else open
    out = {}
    with opener(file, "rt", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                out[d["key"]] = d
    return out


@lru_cache(maxsize=4)
def _load(file: str, mtime: float) -> dict[str, dict[str, Any]]:
    return read(Path(file))


def _path_str() -> str | None:
    """path() as a string (score() asks for every asset of every search: no Path built)."""
    e = os.environ
    return _path_of(e.get("AGENTIC_SIM_WORLD_GEN_ASSET_CARDS"), DATA, e.get("HOME"), e.get("USERPROFILE"))


@lru_cache(maxsize=8)
def _path_of(v: str | None, data: Path, home: str | None, profile: str | None) -> str | None:
    """The cards file for the variable's value (`0`: none). HOME and USERPROFILE (Windows) are in the key for "~"."""
    if v == "0":
        return None
    return str(Path(v).expanduser() if v else data / FILE)


def _file() -> tuple[str, float] | None:
    """(path, mtime) of the cards file, or None when there is none or it cannot be stat'ed (one stat per lookup)."""
    s = _path_str()
    if s is None:
        return None
    try:
        return s, os.stat(s).st_mtime  # a file that cannot be read still raises in _load
    except OSError:
        return None


def all_cards() -> dict[str, dict[str, Any]]:
    f = _file()
    return _load(*f) if f else {}


SIMREADY = re.compile(r"^sm_.*_[a-z]\d\d_\d\d$")  # a SimReady file name: sm_cabinet_file_b01_01


@lru_cache(maxsize=4)
def _stems(file: str, mtime: float) -> dict[str, dict[str, Any]]:
    """Cards by SimReady file name alone, where the cards of that name (one, or copies) agree on the kind."""
    by: dict[str, list[dict[str, Any]]] = {}
    for k, c in _load(file, mtime).items():
        stem = k.rsplit("/", 1)[-1]
        if SIMREADY.match(stem):
            by.setdefault(stem, []).append(c)
    return {s: cs[0] for s, cs in by.items() if len({c.get("kind") for c in cs}) == 1}


def of(rec) -> dict[str, Any] | None:
    """The card of an AssetRecord (or of a candidate dict), if one was made. The same SimReady asset sits in another
    folder in the Isaac assets (storage_shelf_basic_c01/) than in SimReady Central (simready_usd/): a key that has no
    card falls back to its file name when that is a SimReady name (sm_..._b01_01) whose cards agree on the kind.
    The physics then is the one measured on the other copy."""
    uri = rec.get("uri") if isinstance(rec, dict) else rec.uri
    f = _file() if uri else None
    if not f:
        return None
    k = key(uri)
    if (card := _load(*f).get(k)) is not None:
        return card
    return _stems(*f).get(k.rsplit("/", 1)[-1])


def physics_issue(card: dict[str, Any] | None) -> str | None:
    """What went wrong when the asset was dropped alone on a floor, in a few words; None = nothing, or not tried."""
    ph = (card or {}).get("physics")
    if not ph:
        return None
    if ph.get("exploded"):
        return "blows up alone"
    if ph.get("resolved") is False:
        return "does not load"
    if ph.get("colliders") == 0:
        return "no collider"
    if card.get("mount") in HUNG:  # it was dropped on a floor, where it never stands
        return None
    if (ph.get("sink_m") or 0) > SINK_M:
        return f"sinks {ph['sink_m'] * 100:.0f} cm"
    if ph.get("stable") is False:
        return f"moves {ph['moved_m']:.2f} m alone" if ph.get("moved_m") is not None else "unstable alone"
    return None


def brief(card: dict[str, Any] | None) -> dict[str, Any]:
    """What a candidate carries of its card: {kind?, issue?} (the rest is used where it applies)."""
    if not card:
        return {}
    out = {k: card[k] for k in ("kind",) if card.get(k)}
    if issue := physics_issue(card):
        out["issue"] = issue
    return out
