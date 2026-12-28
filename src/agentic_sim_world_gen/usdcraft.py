"""USDCraft: household objects of two NVIDIA datasets, offline index, download on use.

USDCraft-Daily-10K (nvidia/USDCraft-Daily-10K, Apache-2.0, 10,000 objects in 2,500 categories, 23 GB: clothes,
bedding, cushions, food, cables, paper) has the same folders under deformable/<family>/<Vxxxx_category>/. Its index
(data/usdcraft_daily.jsonl.gz) has mechanisms (["RIGID", "ROD"]) instead of physics_type, and the measured bbox of every
object and the mass of all but one. compose places its soft objects (soft: true) as one rigid body each (agentic_sim_world_gen.usdcraft_soft). The rest of this text is
about USDCraft-10K; the path of an object tells the dataset.

The dataset (Hugging Face, Apache-2.0, 10,000 objects in 1,000 categories, 24 GB) has one folder per object:
rigid/<group>/<Rxxx_category>/<NN>_<title>/{meta.json, physx/model.usdc, physx/textures/}. The stage is Z-up,
meters, defaultPrim /Asset, no variants, with the origin near the footprint center and the bottom at z=0. Parts
are rigid bodies under /Asset/Links and joints under /Asset/Joints (doors, drawers, buttons), so the objects bring
their own physics.

The index (data/usdcraft.jsonl.gz, built by scripts/build_usdcraft_index.py from the dataset's manifest.csv)
holds one record per object: id (object_id, "ds_R002_03"), path, group, category_id, category, title,
physics_type, parts, joints, joint_types, prompt (the text the object was made from), sha256 (of physx/model.usdc),
rev (the dataset commit the record points at), and, when the object was measured (--bbox-dir), bbox
[[min], [max]] with size_source "measured"; otherwise the size the prompt states ("52 x 41 x 31 cm", width x depth x
height) with size_source "prompt", or no size at all. agentic_sim_world_gen.assets.providers.usdcraft searches it; the
records' uri is the Hugging Face resolve URL of physx/model.usdc at that commit (agentic_sim_world_gen.origin pins it).

Files are fetched when an object is composed, or earlier when its shape is needed to place something (the shelves
of a shelf to stock, the knee space of a desk: local_usd, which remote_layers calls for these URLs), always by fetch: meta.json, then every file it lists under
assets.physx.files (model.usdc and its textures) into AGENTIC_SIM_WORLD_GEN_CACHE/usdcraft/<rev>/<path>/, model.usdc checked
against its sha256, with manifest.json (the files' sha256, the measured bbox). compose copies the physx/ folder into
the scene (assets/usdcraft/<category>/<object>/) and references it by a relative path, so a scene folder works
on another machine without the cache. Only the dataset's resolve URLs are fetched (BASE).

Front: the doors of the sample microwave open toward -Y (its `approach` [0, 1, 0] and the bbox), so the objects are
taken to face -Y (FRONT_DEG = 270, not yet checked per category).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import time
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agentic_sim_world_gen import atomic, usdcraft_soft
from agentic_sim_world_gen.assets.corner import (
    corner_deg,  #; the other sources use it too
)
from agentic_sim_world_gen.assets.corner import named as corner_named_text

DATA = Path(__file__).resolve().parent / "data"
INDEX_NAME = "usdcraft.jsonl.gz"
DAILY_INDEX_NAME = "usdcraft_daily.jsonl.gz"
REPO = "nvidia/USDCraft-10K"
DAILY_REPO = "nvidia/USDCraft-Daily-10K"
DAILY = "deformable/"  # an object path of the Daily dataset; USDCraft-10K's begin with rigid/
BASE = f"https://huggingface.co/datasets/{REPO}/resolve/"
DAILY_BASE = f"https://huggingface.co/datasets/{DAILY_REPO}/resolve/"
LICENSE = "Apache-2.0"
SOURCE = "usdcraft"
ENTRY = "physx/model.usdc"
FRONT_DEG = 270.0
SCENE_DIR = "assets/usdcraft"
MAX_DOWNLOAD = 100 * 1024 * 1024  # the largest object of the kitchen / bedroom categories is 8.4 MB
UA = {"User-Agent": "agentic-sim-world-gen"}
REV_RE = re.compile(r"^[0-9a-f]{40}$")
# rigid/<group>/<Rxxx_category>/<NN>_<title>, deformable/<Fxx_family>/<Vxxxx_category>/[r2_]<NN>_<title>
PATH_RE = re.compile(r"^(?:rigid/[a-z0-9_]+/R\d{3,4}_[a-z0-9_]+|deformable/F\d{2}_[a-z0-9_]+/V\d{4}_[a-z0-9_]+)"
                     r"/(?:r\d_)?\d{2}_[a-z0-9_]+$")
FILE_RE = re.compile(r"^physx/(?:[A-Za-z0-9][A-Za-z0-9_\-]{0,63}/){0,3}[A-Za-z0-9][A-Za-z0-9_.\-]{0,150}$")
URI_RE = re.compile(r"(https://huggingface\.co/datasets/nvidia/USDCraft-(?:Daily-)?10K/resolve/)([0-9a-f]{40})/([^?#]+)/"
                    + re.escape(ENTRY) + "$")
# "52 x 41 x 31 cm", "1.2 x 0.6 x 0.9 m"
DIMS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(mm|cm|m)\b", re.IGNORECASE)
# family words that say what an object is; F09 to F11 are mixed bags ("rigid soft hybrid home office")
DAILY_NO_WORDS = ("F09", "F10", "F11")
UNIT = {"mm": 0.001, "cm": 0.01, "m": 1.0}


class FetchError(RuntimeError):
    pass


# ---------------------------------------------------------------- index records

def prompt_size(prompt: str | None) -> list[float] | None:
    """The size the prompt states, (width, depth, height) in meters: "45 x 33 x 26 cm" -> [0.45, 0.33, 0.26]."""
    m = DIMS_RE.search(prompt or "")
    if not m:
        return None
    k = UNIT[m.group(4).lower()]
    size = [round(float(m.group(i)) * k, 4) for i in (1, 2, 3)]
    return size if all(0 < v < 50 for v in size) else None


def base_of(path: str) -> str:
    """The resolve URL prefix of the dataset an object path belongs to."""
    return DAILY_BASE if path.startswith(DAILY) else BASE


def page_of(path: str) -> str:
    return base_of(path).removesuffix("/resolve/")


def from_manifest(row: dict[str, str], rev: str) -> dict[str, Any] | None:
    """An index record for one row of manifest.csv, or None (a path that is not an object folder)."""
    path = (row.get("path") or "").strip().strip("/")
    if not PATH_RE.match(path) or not row.get("object_id"):
        return None
    if path.startswith(DAILY):
        return {
            "id": row["object_id"], "path": path, "category_id": row.get("category_id"), "category": row.get("category"),
            "title": daily_title(row.get("title")), "mechanisms": (row.get("mechanisms") or "").split("|"),
            "parts": int(row.get("part_count") or 0), "joints": int(row.get("joint_count") or 0),
            "prompt": row.get("prompt") or None, "sha256": row.get("physx_sha256") or None, "rev": rev}
    joints = [j for j in (row.get("joint_types") or "").split("|") if j]
    r: dict[str, Any] = {
        "id": row["object_id"], "path": path, "group": row.get("group"), "category_id": row.get("category_id"),
        "category": row.get("category"), "title": row.get("title"), "physics_type": row.get("physics_type"),
        "parts": int(row.get("part_count") or 0), "joints": int(row.get("joint_count") or 0), "joint_types": joints,
        "prompt": row.get("prompt") or None, "sha256": row.get("physx_sha256") or None, "rev": rev,
    }
    if size := prompt_size(r["prompt"]):
        w, d, h = size
        r["bbox"] = [[-w / 2, -d / 2, 0.0], [w / 2, d / 2, h]]
        r["size_source"] = "prompt"
    return r


def short_title(title: str | None) -> str:
    """Some titles are the whole first sentence of the prompt: "apothecary chest of drawers 60 cm wide, 35 cm deep
    ..." -> "apothecary chest of drawers". Short ones stay ("built-in 60 cm dishwasher")."""
    t = (title or "").split(",")[0].strip().lower()
    if len(t.split()) > 6:
        t = re.split(r"\s+\d", t, maxsplit=1)[0]
    return " ".join(t.split()[:8])


def daily_title(title: str | None) -> str:
    """USDCraft-Daily-10K's titles are the start of the prompt: "A single gingham tablecloth in red, 1.5 m ..." ->
    "gingham tablecloth"."""
    t = re.sub(r"^(?:(?:an?|the|one|single|pair of|set of) )+", "", (title or "").strip().lower())
    t = re.split(r"\s+(?:about|with|made|in|for|that|from|laid|rests|holding|and|\d\S*)(?=\s|$)|[,:;.(]", t, maxsplit=1)[0]
    return " ".join(t.split()[:8])


def soft(r: dict[str, Any]) -> bool:
    """Cloth, foam, rubber or a cable (USDCraft-Daily-10K): placed as one rigid body."""
    return bool(r.get("soft"))


def tags(r: dict[str, Any]) -> list[str]:
    if r["path"].startswith(DAILY):
        family = r["path"].split("/")[1]
        words = [] if family.startswith(DAILY_NO_WORDS) else family.split("_")[1:]
        out = [r.get("title") or "", (r.get("category") or "").lower(), *words, *(["soft"] if soft(r) else [])]
        return [t for t in dict.fromkeys(out) if t]
    out = [short_title(r.get("title")), (r.get("category") or "").lower(), *(r.get("group") or "").split("_"),
           r.get("physics_type") or "", *(f"{j} joint" for j in r.get("joint_types") or [])]
    for k in ("scene", "material"):
        if r.get(k):
            out.append(str(r[k]).replace("_", " "))
    return [t for t in dict.fromkeys(out) if t and t not in ("and",)]


def uri_of(r: dict[str, Any]) -> str:
    return f"{base_of(r['path'])}{r['rev']}/{quote(r['path'])}/{ENTRY}"


def to_asset_record(r: dict[str, Any], measured: dict[str, Any] | None = None):
    """The AssetRecord of an index record. The bbox of a fetched object (manifest.json) replaces the index's; an
    object with no size at all has a zero bbox (the provider leaves it out of search)."""
    from agentic_sim_world_gen.assets.record import AssetRecord

    box = (measured or {}).get("bbox") or r.get("bbox") or [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    corner = (measured or {}).get("corner_deg", r.get("corner_deg"))  # the open corner of a corner piece
    return AssetRecord(
        id=f"{SOURCE}:{r['id']}", source=SOURCE, uri=uri_of(r), name=r["id"],
        bbox_min=tuple(float(v) for v in box[0]), bbox_max=tuple(float(v) for v in box[1]),  # type: ignore[arg-type]
        up_axis="Z", meters_per_unit=1.0, semantic_class=(r.get("category") or "").lower() or None,
        caption=r.get("prompt"), tags=tags(r), license=LICENSE, author="NVIDIA",
        rigid_body_count=1 if soft(r) else r.get("parts") or None, mass_kg=r.get("mass"),
        front_deg=FRONT_DEG if corner is None else float(corner), corner=corner is not None,
        raw={"title": r.get("title"), "path": r["path"], "joints": r.get("joints"),
             "size_source": "measured" if measured and measured.get("bbox") else r.get("size_source")},
    )


# ---------------------------------------------------------------- the index

def index_paths() -> tuple[Path, ...]:
    """The indexes of both datasets, or only the one AGENTIC_SIM_WORLD_GEN_USDCRAFT_INDEX names."""
    if own := os.environ.get("AGENTIC_SIM_WORLD_GEN_USDCRAFT_INDEX"):
        return (Path(own),)
    return (DATA / INDEX_NAME, DATA / DAILY_INDEX_NAME)


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> tuple[dict[str, Any], ...]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return tuple(json.loads(line) for line in f if line.strip())


def records() -> tuple[dict[str, Any], ...]:
    return tuple(r for p in index_paths() if p.exists() for r in _load(str(p), p.stat().st_mtime))


def parse_uri(uri: str) -> tuple[str, str] | None:
    """(rev, object path) of a USDCraft resolve URL of physx/model.usdc, or None."""
    m = URI_RE.match(uri or "")
    if not m:
        return None
    from urllib.parse import unquote

    path = unquote(m.group(3))
    return (m.group(2), path) if PATH_RE.match(path) and base_of(path) == m.group(1) else None


# ---------------------------------------------------------------- fetching

def cache_root() -> Path:
    return Path(os.environ.get("AGENTIC_SIM_WORLD_GEN_CACHE", "~/.cache/agentic-sim-world-gen")).expanduser() / "usdcraft"


def _dir(rev: str, path: str) -> Path:
    if not REV_RE.match(rev) or not PATH_RE.match(path):
        raise FetchError(f"not a USDCraft object: {rev}/{path}")
    return cache_root() / rev / path


def _manifest(d: Path) -> dict[str, Any] | None:
    try:
        m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if m.get("files") and all((d / f).is_file() for f in m["files"]) else None


def fetched_stamp() -> tuple:
    """Changes when an object is fetched (fetch touches .fetched): the provider's cached records are built again
    only then."""
    root = cache_root()
    if not root.is_dir():
        return ()
    stamp = root / ".fetched"
    return (stamp.stat().st_mtime_ns if stamp.exists() else 0,)


def measured() -> dict[str, dict[str, Any]]:
    """{rev/path: manifest} of every object already fetched (one directory walk, for the provider's records)."""
    root = cache_root()
    if not root.is_dir():
        return {}
    out = {}
    for f in (f for top in ("rigid", "deformable") for f in root.glob(f"*/{top}/*/*/*/manifest.json")):
        if (m := _manifest(f.parent)) is not None:
            out[f"{m.get('rev')}/{m.get('path')}"] = m
    return out


def _get(url: str, timeout: float) -> bytes:
    import requests

    if not url.startswith((BASE, DAILY_BASE)):
        raise FetchError(f"USDCraft: refusing to download from {url!r} (not under {BASE} or {DAILY_BASE})")
    try:
        with requests.get(url, headers=UA, timeout=timeout, stream=True) as resp:
            resp.raise_for_status()
            buf = bytearray()
            for chunk in resp.iter_content(1 << 16):
                buf += chunk
                if len(buf) > MAX_DOWNLOAD:
                    raise FetchError(f"{url}: larger than {MAX_DOWNLOAD >> 20} MB")
            return bytes(buf)
    except requests.RequestException as e:
        raise FetchError(f"USDCraft: could not download {url}: {e}") from e


def measure(usd_file: Path) -> list[list[float]] | None:
    """[[min], [max]] of the default prim's bounding box (Z-up, meters as the stage is), or None."""
    from pxr import Usd, UsdGeom

    st = Usd.Stage.Open(str(usd_file))
    root = st.GetDefaultPrim()
    if not root:
        return None
    bc = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render])
    box = bc.ComputeWorldBound(root).ComputeAlignedRange()
    if box.IsEmpty():
        return None
    mpu = UsdGeom.GetStageMetersPerUnit(st) or 1.0
    low, high = usdcraft_soft.pad([v * mpu for v in box.GetMin()], [v * mpu for v in box.GetMax()])  # a flat sheet
    return [[round(v, 4) for v in low], [round(v, 4) for v in high]]


def corner_named(r: dict[str, Any]) -> bool:
    """A corner piece by name ("corner" in the title or path, 159 objects): corner_deg tells which are one.
    The prompt is not read: "rounded corners" is said of many a box."""
    return corner_named_text(f"{r.get('title') or ''} {r.get('path') or ''}")



def fetch(rev: str, path: str, sha256: str | None = None, timeout: float = 120) -> dict[str, Any]:
    """Download one object's physx/ folder (model.usdc and the textures meta.json lists) into the cache, once."""
    d = _dir(rev, path)
    if (m := _manifest(d)) is not None:
        return m
    base = f"{base_of(path)}{rev}/{quote(path)}/"
    try:
        meta = json.loads(_get(base + "meta.json", timeout))
    except ValueError as e:
        raise FetchError(f"USDCraft {path}: bad meta.json") from e
    phys = ((meta.get("assets") or {}).get("physx") or {}) if isinstance(meta, dict) else {}
    files = list(dict.fromkeys([ENTRY, *(phys.get("files") or [])]))
    bad = [f for f in files if not isinstance(f, str) or not FILE_RE.match(f) or ".." in f]
    if bad:
        raise FetchError(f"USDCraft {path}: unexpected files in meta.json: {bad}")
    blobs = {f: _get(base + quote(f), timeout) for f in files}  # every file first: a failure leaves nothing behind
    want = sha256 or phys.get("sha256")
    got = hashlib.sha256(blobs[ENTRY]).hexdigest()
    if want and got != want:
        raise FetchError(f"USDCraft {path}: {ENTRY} does not match its sha256")
    tmp = atomic.temp_for(d)  # a directory of this process's own: another server may fetch the same object
    for f, data in blobs.items():
        (tmp / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp / f).write_bytes(data)
    (tmp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        box = measure(tmp / ENTRY)
    except Exception:  # no usd-core here: the index's size stays
        box = None
    corner = None
    if box is not None and corner_named({"title": meta.get("title"), "path": path}):
        try:
            corner = corner_deg(tmp / ENTRY)
        except Exception:
            corner = None
    man = {"id": meta.get("object_id"), "rev": rev, "path": path, "title": meta.get("title"),
           "license": LICENSE, "url": f"{page_of(path)}/tree/{rev}/{path}", "bbox": box,
           **({"corner_deg": corner} if corner is not None else {}),
           "files": {f: hashlib.sha256(data).hexdigest() for f, data in blobs.items()},
           "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    (tmp / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    if d.exists() and _manifest(d) is None:  # an incomplete copy (a file removed by hand): moved aside, then removed
        old = atomic.temp_for(d)
        try:
            d.replace(old)
        except OSError:
            pass
        shutil.rmtree(old, ignore_errors=True)
    d.parent.mkdir(parents=True, exist_ok=True)
    try:
        tmp.replace(d)
    except OSError:  # another server put the same object there meanwhile: keep it, and say what is on disk
        shutil.rmtree(tmp, ignore_errors=True)
        if (got := _manifest(d)) is None:
            raise
        return got
    (cache_root() / ".fetched").touch()
    return man


def proud(uri: str) -> float:
    """usdcraft_soft.proud of a fetched object (0 when it is not in the cache)."""
    p = parse_uri(uri)
    f = _dir(*p) / ENTRY if p else None
    return usdcraft_soft.proud_kept(f) if f and f.is_file() else 0.0


def _fetch_uri(uri: str, timeout: float) -> tuple[str, str, dict[str, Any]]:
    """(rev, path, manifest) of the object of a resolve URL, fetched and checked against the index's sha256."""
    p = parse_uri(uri)
    if p is None:
        raise ValueError(f"not a USDCraft model.usdc URL: {uri!r}")
    rev, path = p
    sha = next((r.get("sha256") for r in records() if r["path"] == path and r.get("rev") == rev), None)
    return rev, path, fetch(rev, path, sha, timeout)


def local_usd(uri: str, timeout: float = 120) -> Path:
    """The cached model.usdc of a resolve URL, fetched (checked) when it is not there yet: for the scans that need an
    object's shape before the scene is composed."""
    rev, path, _ = _fetch_uri(uri, timeout)
    return _dir(rev, path) / ENTRY


def scene_ref(uri: str, scene_dir: Path, timeout: float = 120) -> str:
    """Fetch the object of a resolve URL, copy its physx/ folder into <scene>/assets/usdcraft/<category>/<object>/
    (when it is not there yet or changed) and return the relative reference compose writes into scene.usda: model.usdc,
    or the layer that makes a soft object one rigid body (usdcraft_soft)."""
    rev, path, man = _fetch_uri(uri, timeout)
    rel = "/".join(path.split("/")[-2:])
    src, dst = _dir(rev, path), Path(scene_dir) / SCENE_DIR / rel
    if _manifest(dst) != man:
        shutil.rmtree(dst, ignore_errors=True)
        dst.mkdir(parents=True)
        for f in [*man["files"], "manifest.json", "meta.json"]:
            (dst / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src / f, dst / f)
    entry = ENTRY
    if path.startswith(DAILY):
        entry = "physx/" + usdcraft_soft.write(dst / "physx", Path(ENTRY).name)
    return f"./{SCENE_DIR}/{rel}/{entry}"
