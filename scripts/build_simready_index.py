"""Build the SimReady Central index (src/agentic_sim_world_gen/data/simready_central.jsonl.gz) from the official package lists.

Source: https://github.com/NVIDIA-Omniverse/simready-central (Apache-2.0), submissions/<namespace>/<dataset>: one
line = the URL of a com.nvidia.simready.packaging.json pinned to a Hugging Face commit.

This module is the pure part (no network): URL parsing, de-duplication, root USD choice, reading the head of a
usda / a sparse usdc, record building and caption/tags synthesis. The fetching part (network, checkpoint, --bbox) is at the bottom.

Rows are AssetRecord dicts (agentic_sim_world_gen.scene.spec.record_to_dict) plus repo, commit, asset, package_id,
asset_license, category, profile, bbox_from, qcode_label.
"""

from __future__ import annotations

import os
import re
import sys
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.license import normalize as normalize_license
from agentic_sim_world_gen.scene.spec import record_to_dict

HF = "https://huggingface.co"
SOURCE = "simready-central"
PACKAGING = "com.nvidia.simready.packaging.json"
ROOT_USDS = ".metadata/com.nvidia.simready.root_usds.json"
USD_EXT = (".usd", ".usda", ".usdc", ".usdz")
HEAD_BYTES = 256 * 1024  # the usda head to read with an HTTP Range request

_URL = re.compile(
    r"^https://huggingface\.co/datasets/(?P<owner>[^/]+)/(?P<dataset>[^/]+)/resolve/(?P<commit>[0-9a-f]{40})/"
    r"(?P<asset>.+)/" + re.escape(PACKAGING) + r"$"
)


# --- submissions ------------------------------------------------------------------------------------------------


def parse_package_url(url: str) -> dict[str, str] | None:
    """A submissions line -> owner, dataset, commit, asset (the folder, may hold "/"), repo, id, base (the folder URL)."""
    m = _URL.match(url.strip())
    if not m:
        return None
    owner, dataset, commit, asset = m["owner"], m["dataset"], m["commit"], m["asset"]
    return {
        "owner": owner,
        "dataset": dataset,
        "commit": commit,
        "asset": asset,
        "repo": f"{owner}/{dataset}",
        "id": f"simready:{owner}/{dataset}/{asset}",
        "base": f"{HF}/datasets/{owner}/{dataset}/resolve/{commit}/{quote(asset)}",
    }


def parse_submissions(text: str) -> tuple[list[dict[str, str]], list[str]]:
    """Lines of one submissions file -> (parsed rows in order, lines that are not a packaging URL)."""
    rows, bad = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        p = parse_package_url(line)
        (rows.append(p) if p else bad.append(line))
    return rows, bad


def dedupe(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Same repo + asset on several commits: the later row wins. The order of the winners is kept."""
    last = {r["id"]: i for i, r in enumerate(rows)}
    return [r for i, r in enumerate(rows) if last[r["id"]] == i]


# --- root USD ---------------------------------------------------------------------------------------------------


def _is_usd(path: str) -> bool:
    return path.lower().endswith(USD_EXT)


def _ext_rank(path: str) -> int:
    return USD_EXT.index(os.path.splitext(path)[1].lower())


def pick_root_usd(files: list[str], root_usds: list[str] | None, asset: str) -> tuple[str | None, str]:
    """Root USD of a package: (path below the asset folder, "") or (None, reason).

    `files` = paths below the asset folder (the HF tree). `root_usds` = entries of
    .metadata/com.nvidia.simready.root_usds.json (first one that exists wins). Otherwise the official find_root_usd:
    <asset>.usd* next to the packaging file, then one folder down (simready_usd/, usd/ ...), else the only USD, else
    the only USD of the first folder (top, then one level down) that holds any.
    Upstream tells extensions apart by case; here they are compared with lower() (a difference only for odd names like .USD).
    """
    present = set(files)
    for e in root_usds or []:
        if e in present:
            return e, ""
    usds = [f for f in files if _is_usd(f) and not any(p.startswith(".") for p in f.split("/"))]
    stem = asset.rsplit("/", 1)[-1]
    for depth in (0, 1):
        hit = sorted(
            (f for f in usds if f.count("/") == depth and os.path.splitext(f.rsplit("/", 1)[-1])[0] == stem),
            key=_ext_rank,
        )
        if hit:
            return hit[0], ""
    if len(usds) == 1:
        return usds[0], ""
    # The current official find_root_usd, last: the top folder, then the folders one level down in name order; the
    # first folder holding any USD decides, and it counts only when it holds exactly one (several: not decided).
    for folder in [""] + sorted({f.split("/")[0] for f in usds if "/" in f}):
        here = [f for f in usds if f.rpartition("/")[0] == folder]
        if here:
            if len(here) == 1:
                return here[0], ""
            break
    if not usds:
        return None, "no USD file"
    return None, f"{len(usds)} USD files, none named {stem}"


def tree_files(tree: list[dict[str, Any]], asset: str) -> list[str]:
    """HF tree API answer (recursive, listed from the repo root) -> file paths below the asset folder."""
    pre = asset.rstrip("/") + "/"
    return [e["path"][len(pre) :] for e in tree if e.get("type") == "file" and e.get("path", "").startswith(pre)]


def thumbnail_url_for(base: str, root: str, files: list[str]) -> str | None:
    """<root dir>/.thumbs/256x256/<root file>.png, only when the tree has it."""
    head, _, fname = root.rpartition("/")
    rel = f"{head + '/' if head else ''}.thumbs/256x256/{fname}.png"
    return f"{base}/{quote(rel)}" if rel in set(files) else None


# --- root layer metadata ----------------------------------------------------------------------------------------

_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def _find_close(text: str, start: int, open_ch: str, close_ch: str) -> int:
    """Index of the bracket closing the one at `start` (strings are skipped); -1 when the text ends first."""
    depth, i, n = 0, start, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


_ENTRY = re.compile(r'\s*(?:uniform\s+)?(dictionary|[A-Za-z0-9_]+(?:\[\])?)\s+("[^"]*"|[A-Za-z0-9_:.]+)\s*=\s*')


def _parse_value(kind: str, raw: str) -> Any:
    raw = raw.strip()
    if kind == "string" or kind == "token":
        return raw[1:-1] if raw.startswith('"') else raw
    if kind in ("int", "int64", "uint", "uint64"):
        return int(raw)
    if kind in ("float", "double", "half"):
        return float(raw)
    if kind == "bool":
        return raw in ("1", "true")
    if kind.endswith("[]") or kind.startswith(("float", "double", "int")):
        return [float(x) for x in re.findall(_NUM, raw)]
    return raw


def parse_dictionary(body: str) -> dict[str, Any]:
    """The inside of a usda `{ ... }` dictionary: `type name = value` lines, nested `dictionary`."""
    out: dict[str, Any] = {}
    pos = 0
    while True:
        m = _ENTRY.match(body, pos)
        if not m:
            break
        kind, name = m[1], m[2].strip('"')
        i = m.end()
        if kind == "dictionary":
            j = _find_close(body, i, "{", "}")
            if j < 0:
                break
            out[name] = parse_dictionary(body[i + 1 : j])
            pos = j + 1
            continue
        if i < len(body) and body[i] in "([":
            j = _find_close(body, i, body[i], ")" if body[i] == "(" else "]")
            if j < 0:
                break
            out[name] = _parse_value(kind, body[i : j + 1])
            pos = j + 1
        elif i < len(body) and body[i] == '"':
            j = body.find('"', i + 1)
            while j > 0 and body[j - 1] == "\\":
                j = body.find('"', j + 1)
            if j < 0:
                break
            out[name] = _parse_value(kind, body[i : j + 1])
            pos = j + 1
        else:
            e = re.compile(r"[^\n]*").match(body, i).end()
            out[name] = _parse_value(kind, body[i:e])
            pos = e
    return out


def layer_info_from_usda(head: bytes | str) -> dict[str, Any]:
    """The head of a usda root layer (the first HEAD_BYTES are enough) -> layer info:
    {"meta": SimReady_Metadata dict, "up_axis", "mpu", "default_prim", "extents_hint": [min, max] | None,
     "class_labels": [..]}. Missing parts are None / {} / []."""
    text = head.decode("utf-8", "replace") if isinstance(head, bytes) else head
    info: dict[str, Any] = {"meta": {}, "up_axis": None, "mpu": None, "default_prim": None, "extents_hint": None, "class_labels": []}
    if not text.lstrip().startswith("#usda"):
        return info
    start = text.find("(")
    end = _find_close(text, start, "(", ")") if start >= 0 else -1
    header = text[start + 1 : end if end > 0 else len(text)] if start >= 0 else ""
    m = re.search(r"dictionary\s+SimReady_Metadata\s*=\s*\{", header)
    if m:
        j = _find_close(header, m.end() - 1, "{", "}")
        info["meta"] = parse_dictionary(header[m.end() : j if j > 0 else len(header)])
    if not info["meta"] and (m := re.search(r"customLayerData\s*=\s*\{", header)):  # some put the keys one level up
        j = _find_close(header, m.end() - 1, "{", "}")
        flat = parse_dictionary(header[m.end() : j if j > 0 else len(header)])
        info["meta"] = {k: v for k, v in flat.items() if not isinstance(v, dict)}
    if m := re.search(r'upAxis\s*=\s*"([XYZxyz])"', header):
        info["up_axis"] = m[1].upper()
    if m := re.search(rf"metersPerUnit\s*=\s*({_NUM})", header):
        info["mpu"] = float(m[1])
    if m := re.search(r'defaultPrim\s*=\s*"([^"]+)"', header):
        info["default_prim"] = m[1]
    body = text[end + 1 :] if end > 0 else ""
    prim = info["default_prim"]
    if prim:
        pm = re.search(rf'\bdef\s+\w*\s*"{re.escape(prim)}"', body)
        if pm:
            ps = body.find("{", pm.end())
            # the prim's own attributes come before its first child `def`
            nxt = body.find("\n    def ", ps + 1)
            seg = body[ps : nxt if nxt > 0 else len(body)] if ps >= 0 else ""
            if m := re.search(r"extentsHint\s*=\s*\[\(([^)]*)\),\s*\(([^)]*)\)\]", seg):
                lo = [float(x) for x in re.findall(_NUM, m[1])]
                hi = [float(x) for x in re.findall(_NUM, m[2])]
                if len(lo) == 3 and len(hi) == 3:
                    info["extents_hint"] = [lo, hi]
            if m := re.search(r"semantics:labels:class\s*=\s*\[([^\]]*)\]", seg):
                info["class_labels"] = re.findall(r'"([^"]*)"', m[1])
    return info


def write_sparse(path: str | Path, total_size: int, chunks: list[tuple[int, bytes]]) -> None:
    """A file of `total_size` bytes where only the given (offset, data) chunks are real, the rest is a hole (zeros).
    A usdc has its table of contents at the end: the head and the tail of the remote file are enough to open it."""
    with open(path, "wb") as f:
        f.truncate(total_size)
        for off, data in chunks:
            f.seek(off)
            f.write(data[: max(0, total_size - off)])
        if sys.platform == "darwin":  # APFS fills the hole in front of a write past it: punch the gaps out again
            f.flush()
            _punch_gaps(f.fileno(), total_size, chunks)


F_PUNCHHOLE = 99  # macOS <sys/fcntl.h>


def _punch_gaps(fd: int, total_size: int, chunks: list[tuple[int, bytes]]) -> None:
    """Deallocate the whole blocks between the written chunks (macOS F_PUNCHHOLE). Best effort: the file reads the
    same either way, so a filesystem that refuses keeps its blocks."""
    import fcntl
    import struct

    bs = os.fstatvfs(fd).f_frsize or 4096
    pos = 0
    gaps = []
    for off, data in sorted(chunks):
        gaps.append((pos, off))
        pos = max(pos, min(total_size, off + len(data)))
    gaps.append((pos, total_size))
    for a, b in gaps:
        a, b = -(-a // bs) * bs, b // bs * bs  # whole blocks only: a partial one still holds written bytes
        if b > a:
            try:  # struct fpunchhole {uint fp_flags; uint reserved; off_t fp_offset; off_t fp_length;}
                fcntl.fcntl(fd, F_PUNCHHOLE, struct.pack("IIqq", 0, 0, a, b - a))
            except OSError:
                return


def layer_info_from_usdc(path: str | Path, require_meta: bool = True) -> dict[str, Any] | None:
    """Layer info (same shape as layer_info_from_usda) from a usd/usdc file with usd-core; None when it cannot be
    opened or has no SimReady_Metadata (e.g. the part of the sparse file that was not fetched was needed)."""
    try:
        from pxr import Sdf
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("usd-core is needed to read usdc layers: uv sync --extra usd") from e
    try:
        layer = Sdf.Layer.FindOrOpen(str(path))
        if layer is None:
            return None
        cld = dict(layer.customLayerData)
        meta = dict(cld.get("SimReady_Metadata") or {}) or {k: v for k, v in cld.items() if not isinstance(v, dict)}
        prim_name = layer.defaultPrim or None
        info: dict[str, Any] = {
            "meta": _py(meta),
            "up_axis": layer.pseudoRoot.GetInfo("upAxis") if layer.pseudoRoot.HasInfo("upAxis") else None,
            "mpu": float(layer.pseudoRoot.GetInfo("metersPerUnit")) if layer.pseudoRoot.HasInfo("metersPerUnit") else None,
            "default_prim": prim_name,
            "extents_hint": None,
            "class_labels": [],
        }
        prim = layer.GetPrimAtPath("/" + prim_name) if prim_name else None
        if prim:
            if (a := prim.attributes.get("extentsHint")) and a.default is not None and len(a.default) == 2:
                info["extents_hint"] = [[float(x) for x in v] for v in a.default]
            if (a := prim.attributes.get("semantics:labels:class")) and a.default is not None:
                info["class_labels"] = [str(x) for x in a.default]
    except Exception:  # a hole where bytes were needed shows up as any of several errors
        return None
    return info if (info["meta"] or not require_meta) else None


def _py(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _py(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)) or (hasattr(v, "__len__") and not isinstance(v, str)):
        return [_py(x) for x in v]
    return v


# --- caption / tags ---------------------------------------------------------------------------------------------

_GENERIC = {"prop", "props", "asset", "assets", "object", "model", "simready", "other", ""}
_DROP_TOKEN = re.compile(r"^(?:sm|a\d{2}|c\d{2}|\d{1,3}|v\d+|main|simready|usd|usda|usdc)$")


_ID_TOKEN = re.compile(r"(?=[A-Za-z0-9]*\d)(?:[0-9a-f]{8}|[0-9A-Z]{8,12})")  # scan ids: a81e0115, 9ZPA5K020Z
_SOURCE_PREFIX = {"urbanverse"}  # a dataset's name on every asset says nothing about the kind
# words a query may use for the same kind; added to the tags (not the caption) of assets whose name has the key
_SYNONYMS = {"couch": ["sofa", "loveseat"], "loveseat": ["couch", "sofa"], "houseplant": ["plant", "potted plant"],
            "safety cone": ["safety cone", "traffic cone"], "traffic cone": ["safety cone", "traffic cone"],
            "surveillance camera": ["security camera", "cctv camera"], "terminal pos": ["payment terminal", "pos terminal"],
            "lunch box": ["bento"]}
_WHOLE_TAG = {"safety cone"}  # kept whole: split, a bare "safety" would put traffic cones under the "fire safety" kind
_NOT_BOOKCASE = {"wall", "gondola", "bin", "tray", "steel", "heavy", "duty", "rack", "stall"}
def name_words(asset_name: str) -> list[str]:
    """`sm_Xray_machine_HVgenerator_a01_01` -> [xray, machine, hvgenerator]; `DiningChair` -> [dining, chair];
    `urbanverse_surveillance_camera_a81e0115` -> [surveillance, camera]."""
    asset_name = "_".join(t for t in asset_name.rsplit("/", 1)[-1].split("_") if not _ID_TOKEN.fullmatch(t))
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", asset_name.rsplit("/", 1)[-1])
    words = [w.lower() for w in re.split(r"[^A-Za-z0-9]+", s) if w]
    while words and _DROP_TOKEN.match(words[-1]):
        words.pop()
    return [w for i, w in enumerate(words) if not (_DROP_TOKEN.match(w) and (i == 0 or w in ("sm",)))
            and w not in _SOURCE_PREFIX] or words
def synonym_tags(words: list[str]) -> list[str]:
    out = [s for k, v in _SYNONYMS.items() if set(k.split()) <= set(words) for s in v]
    # a plant is a houseplant in a layout (a plant pot / a vase of dried plants is not; "eggplant" is one word, no match)
    if "plant" in words and "vase" not in words and ("plant", "pot") not in pairwise(words):
        out.append("houseplant")
    # a free-standing shelf unit is a bookshelf for a layout (the packages name no bookcase); wall/bin ones are not
    if any(w in ("shelf", "shelving", "shelve") for w in words) and not _NOT_BOOKCASE & set(words):
        out += ["bookshelf", "bookcase"]
    return out


def synthesize_caption_tags(
    name: str, category: str | None, class_labels: list[str], qcode_label: str | None, description: str | None = None
) -> tuple[str, list[str]]:
    """The packages have no caption or tags: build them from the asset name, the class, the qcode label, the category."""
    words = name_words(name)
    title = " ".join(words) or name.lower()
    classes = [c.lower() for c in class_labels if c]
    parts = [title]
    for extra in (*classes, (qcode_label or "").lower()):
        if extra and extra not in parts and extra not in title:
            parts.append(extra)
    cat = (category or "").lower()
    if cat and cat not in _GENERIC and cat not in parts and cat not in title:
        parts.append(cat)
    caption = ", ".join(parts)
    if description and description.strip():
        caption = f"{caption}. {description.strip()}"
    tags: list[str] = []
    for t in [*words, *classes, (qcode_label or "").lower(), cat, *synonym_tags(words)]:
        for piece in ([t] if " " not in t or (t in _WHOLE_TAG and t not in " ".join(words)) else [t, *t.split()]):
            if piece and piece not in _GENERIC and piece not in tags:
                tags.append(piece)
    return caption, tags


# --- record -----------------------------------------------------------------------------------------------------


def _extents_bbox(meta: dict[str, Any], up_axis: str) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
    """asset_extents "(w, d, h)" (sizes only, no min/max): centred in the footprint, the bottom on the floor."""
    raw = meta.get("asset_extents")
    vals = raw if isinstance(raw, list) else [float(x) for x in re.findall(_NUM, str(raw or ""))]
    if len(vals) != 3 or not all(v >= 0 for v in vals):
        return None
    w, d, h = (float(v) for v in vals)
    if up_axis == "Y":  # width x, height y, depth z
        return (-w / 2, 0.0, -d / 2), (w / 2, h, d / 2)
    return (-w / 2, -d / 2, 0.0), (w / 2, d / 2, h)


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def build_row(
    pkg: dict[str, str],
    packaging: dict[str, Any],
    root: str,
    info: dict[str, Any],
    files: list[str],
    qcode_labels: dict[str, str] | None = None,
    usd_bytes: int | None = None,
    usda_bytes: int | None = None,
) -> dict[str, Any]:
    """One index row. pkg = parse_package_url(); packaging = the packaging.json; root = pick_root_usd(); info = layer
    info (layer_info_from_usda / _usdc; {} when the layer could not be read); files = the tree below the asset;
    usd_bytes = total size of the USD files in the package (None when unknown), a weight proxy;
    usda_bytes = the part of it in text layers (.usda), which take about 6x the bytes per face of binary ones."""
    meta = info.get("meta") or {}
    up = info.get("up_axis") or "Z"
    mpu = info.get("mpu") or 1.0
    hint = info.get("extents_hint")
    if hint and any(abs(a - b) > 0 for a, b in zip(*hint)):
        bmin, bmax, bbox_from = tuple(hint[0]), tuple(hint[1]), "extentsHint"
    elif (e := _extents_bbox(meta, up)) is not None:
        (bmin, bmax), bbox_from = e, "extents"
    else:
        bmin, bmax, bbox_from = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), "none"

    qcode = meta.get("qcode") or None
    qlabel = (qcode_labels or {}).get(qcode) if qcode else None
    labels = list(info.get("class_labels") or [])
    category = meta.get("category") or None
    asset_name = str(meta.get("asset_name") or pkg["asset"].rsplit("/", 1)[-1])
    caption, tags = synthesize_caption_tags(asset_name, category, labels, qlabel, meta.get("description"))

    variants: dict[str, str] = {}
    ph = ((meta.get("Variants") or {}).get("Physics") or {}).get("PhysX") or {}
    if ph.get("variantSetName") and ph.get("activateOption"):
        variants[str(ph["variantSetName"])] = str(ph["activateOption"])
    rbc = _f(meta.get("rigid_body_count"))

    rec = AssetRecord(
        id=pkg["id"],
        source=SOURCE,
        uri=f"{pkg['base']}/{quote(root)}",
        name=asset_name,
        bbox_min=bmin,  # type: ignore[arg-type]
        bbox_max=bmax,  # type: ignore[arg-type]
        up_axis=up,
        meters_per_unit=float(mpu),
        semantic_class=(labels[0] if labels else None) or qlabel or category,
        qcode=qcode,
        caption=caption,
        tags=tags,
        license=normalize_license(packaging.get("license")),
        author=meta.get("author") or None,
        mass_kg=_f(meta.get("mass")),
        rigid_body_count=int(rbc) if rbc is not None else None,
        thumbnail_url=thumbnail_url_for(pkg["base"], root, files),
        variant_selections=variants,
    )
    row = record_to_dict(rec)
    row.update(
        repo=pkg["repo"],
        commit=pkg["commit"],
        asset=pkg["asset"],
        package_id=packaging.get("package_id"),
        asset_license=meta.get("asset_license") or None,
        category=category,
        profile=meta.get("profile") or meta.get("asset_type") or None,
        bbox_from=bbox_from,
        qcode_label=qlabel,
        usd_bytes=usd_bytes,
        usda_bytes=usda_bytes,
    )
    return row


# ======================================================================================================================
# Fetching part (network). Steps: fetch (resumable, one checkpoint line per package) -> [bbox] -> build the index.
# ======================================================================================================================
import argparse
import gzip
import json
import subprocess
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import requests

API_PER_SEC = 1.4  # anonymous HF API limit is 500 / 300 s
USD_LADDER = (1 << 20, 4 << 20, 16 << 20)  # head+tail bytes tried for a usdc, widened when the metadata is not found
UA = "agentic-sim-world-gen-simready-index-builder/1.0"


class Http:
    """requests.Session with a global API rate limit, 429 waits (Retry-After) and a few retries; counts bytes."""

    def __init__(self, token: str | None = None) -> None:
        from requests.adapters import HTTPAdapter

        self.s = requests.Session()
        self.s.mount("https://", HTTPAdapter(pool_maxsize=32))
        self.s.headers["User-Agent"] = UA
        if token:
            self.s.headers["Authorization"] = f"Bearer {token}"
        self._lock = threading.Lock()
        self._next = 0.0
        self.bytes = 0
        self.requests = 0
        self.n429 = 0

    def _throttle(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self._next - now
            self._next = max(now, self._next) + 1.0 / API_PER_SEC
        if wait > 0:
            time.sleep(wait)

    def get(self, url: str, *, api: bool = False, headers: dict[str, str] | None = None, **kw: Any) -> requests.Response:
        last: Exception | None = None
        for attempt in range(6):
            if api:
                self._throttle()
            try:
                r = self.s.get(url, headers=headers, timeout=120, **kw)
            except requests.RequestException as e:
                last = e
                time.sleep(2 * (attempt + 1))
                continue
            with self._lock:
                self.requests += 1
                self.bytes += len(r.content)
            if r.status_code == 429:
                with self._lock:
                    self.n429 += 1
                time.sleep(min(float(r.headers.get("Retry-After") or 60) + 1, 330))
                continue
            if r.status_code >= 500:
                time.sleep(3 * (attempt + 1))
                continue
            return r
        raise RuntimeError(f"GET {url}: {last or 'gave up after retries'}")


def fetch_tree(http: Http, pkg: dict[str, str]) -> list[dict[str, Any]]:
    url: str | None = (
        f"{HF}/api/datasets/{pkg['repo']}/tree/{pkg['commit']}/{quote(pkg['asset'])}?recursive=true&expand=false"
    )
    out: list[dict[str, Any]] = []
    while url:
        r = http.get(url, api=True)
        if r.status_code != 200:
            raise RuntimeError(f"tree {r.status_code}")
        out += r.json()
        url = r.links.get("next", {}).get("url")
    return out


def _range(http: Http, url: str, a: int, b: int) -> tuple[bytes, int | None]:
    r = http.get(url, headers={"Range": f"bytes={a}-{b}"})
    if r.status_code not in (200, 206):
        raise RuntimeError(f"resolve {r.status_code}")
    total = None
    if "Content-Range" in r.headers:
        total = int(r.headers["Content-Range"].rsplit("/", 1)[-1])
    elif r.status_code == 200:
        total = len(r.content)
    return r.content, total


_USDC_LOCK = threading.Lock()


def read_root_layer(http: Http, url: str) -> tuple[dict[str, Any] | None, str]:
    """Layer info of the root USD, reading as little as possible. (info | None, how)"""
    head, total = _range(http, url, 0, HEAD_BYTES - 1)
    if head.startswith(b"#usda"):
        info = layer_info_from_usda(head)
        n = HEAD_BYTES
        while not info["meta"] and total and total > n and n < (1 << 20):
            n *= 4
            head, _ = _range(http, url, 0, n - 1)
            info = layer_info_from_usda(head)
        return info, "usda"
    if total is None or not head.startswith(b"PXR-USDC"):
        return None, "not usdc/usda"
    for rung, n in enumerate(USD_LADDER):
        if total <= 2 * n:
            data, _ = _range(http, url, 0, total - 1)
            chunks = [(0, data)]
        else:
            tail, _ = _range(http, url, total - n, total - 1)
            chunks = [(0, (head if n <= HEAD_BYTES else _range(http, url, 0, n - 1)[0])), (total - n, tail)]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "root.usdc"
            write_sparse(p, total, chunks)
            with _USDC_LOCK:
                info = layer_info_from_usdc(p, require_meta=False)
        # a layer that opens but has no SimReady_Metadata is accepted only after the wider read (a hole could hide it)
        if info is not None and (info["meta"] or rung >= 1 or total <= 2 * n):
            return info, f"usdc/{n >> 20}MB" + ("" if info["meta"] else " no-meta")
        if total <= 2 * n:
            break
    return None, "usdc unreadable"


def fetch_package(http: Http, pkg: dict[str, str]) -> dict[str, Any]:
    """One checkpoint record: {id, status: ok|skip|error, ...}."""
    rec: dict[str, Any] = {"id": pkg["id"], "pkg": pkg}
    tree = fetch_tree(http, pkg)
    files = tree_files(tree, pkg["asset"])
    sizes = {e["path"][len(pkg["asset"]) + 1 :]: e.get("size") for e in tree if e.get("type") == "file"}
    r = http.get(f"{pkg['base']}/{PACKAGING}")
    if r.status_code != 200:
        raise RuntimeError(f"packaging {r.status_code}")
    packaging = r.json()
    root_usds = None
    if ROOT_USDS in files:
        rr = http.get(f"{pkg['base']}/{ROOT_USDS}")
        if rr.status_code == 200:
            root_usds = [e if isinstance(e, str) else e.get("path", "") for e in rr.json().get("entries", [])]
    root, why = pick_root_usd(files, root_usds, pkg["asset"])
    rec["packaging"] = {k: packaging.get(k) for k in ("license", "package_id")}
    if root is None:
        return {**rec, "status": "skip", "reason": why}
    info, how = read_root_layer(http, f"{pkg['base']}/{quote(root)}")
    rec.update(
        root=root,
        how=how,
        root_size=sizes.get(root),
        files=[f for f in files if ".thumbs/256x256/" in f or (_is_usd(f) and not f.startswith("."))],
        usd_sizes={f: sizes.get(f) for f in files if _is_usd(f) and not f.startswith(".")},
    )
    if info is None:
        return {**rec, "status": "skip", "reason": f"root layer unreadable ({how})"}
    return {**rec, "status": "ok", "info": info}


def load_checkpoint(path: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                r = json.loads(line)
                out[r["id"]] = r
            except (ValueError, KeyError):
                pass
    return out


def collect_packages(sub_dir: Path, limit_per_dataset: int | None) -> tuple[list[dict[str, str]], list[str]]:
    rows: list[dict[str, str]] = []
    bad: list[str] = []
    for f in sorted(sub_dir.rglob("*")):
        if f.is_file() and f.suffix != ".md":
            r, b = parse_submissions(f.read_text())
            rows += r
            bad += b
    rows = dedupe(rows)
    if limit_per_dataset:
        seen: Counter[str] = Counter()
        keep = []
        for p in rows:
            if seen[p["repo"]] < limit_per_dataset:
                seen[p["repo"]] += 1
                keep.append(p)
        rows = keep
    return rows, bad


def run_fetch(http: Http, pkgs: list[dict[str, str]], ck: Path, workers: int) -> dict[str, dict[str, Any]]:
    done = load_checkpoint(ck)
    todo = [p for p in pkgs if done.get(p["id"], {}).get("status") not in ("ok", "skip")]
    print(f"fetch: {len(pkgs)} packages, {len(pkgs) - len(todo)} in checkpoint, {len(todo)} to do", flush=True)
    lock = threading.Lock()
    t0 = time.time()
    n = 0

    def work(p: dict[str, str]) -> None:
        nonlocal n
        try:
            rec = fetch_package(http, p)
        except Exception as e:  # retried on the next run
            rec = {"id": p["id"], "pkg": p, "status": "error", "reason": f"{type(e).__name__}: {e}"}
        with lock:
            done[p["id"]] = rec
            with ck.open("a") as f:
                f.write(json.dumps(rec) + "\n")
            n += 1
            if n % 100 == 0:
                print(f"  {n}/{len(todo)} {time.time() - t0:.0f}s {http.bytes / 1e6:.0f}MB 429={http.n429}", flush=True)

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, todo))
    return done


def fetch_qcode_labels(http: Http, qcodes: list[str], cache: Path) -> dict[str, str]:
    labels: dict[str, str] = json.loads(cache.read_text()) if cache.exists() else {}
    todo = sorted(q for q in set(qcodes) if q and q not in labels)
    for i in range(0, len(todo), 50):
        ids = todo[i : i + 50]
        r = http.get(
            "https://www.wikidata.org/w/api.php",
            params={"action": "wbgetentities", "ids": "|".join(ids), "props": "labels", "languages": "en", "format": "json"},
        )
        if r.status_code != 200:
            print(f"wikidata {r.status_code}", flush=True)
            continue
        for q, e in (r.json().get("entities") or {}).items():
            labels[q] = ((e.get("labels") or {}).get("en") or {}).get("value", "")
        time.sleep(0.5)
    cache.write_text(json.dumps(labels))
    return {k: v for k, v in labels.items() if v}


# --- --bbox: layers only (no textures), BBoxCache --------------------------------------------------------------------
def compute_bbox(http: Http, rec: dict[str, Any], work: Path) -> list[list[float]] | None:
    from pxr import Usd, UsdGeom

    pkg = rec["pkg"]
    with tempfile.TemporaryDirectory(dir=work) as d:
        for f in rec["files"]:
            if not _is_usd(f) or f.startswith("."):
                continue
            r = http.get(f"{pkg['base']}/{quote(f)}")
            if r.status_code != 200:
                continue
            p = Path(d) / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(r.content)
        root = Path(d) / rec["root"]
        if not root.exists():
            return None
        with _USDC_LOCK:
            stage = Usd.Stage.Open(str(root))
            prim = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
            if not prim:
                return None
            cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render], True)
            rng = cache.ComputeWorldBound(prim).ComputeAlignedRange()
            if rng.IsEmpty():
                return None
            return [list(map(float, rng.GetMin())), list(map(float, rng.GetMax()))]


def run_bbox(http: Http, done: dict[str, dict[str, Any]], path: Path, workers: int, work: Path, max_mb: float) -> None:
    got = load_checkpoint(path)
    todo = []
    for r in done.values():
        if r.get("status") != "ok" or r["id"] in got:
            continue
        info = r["info"]
        h = info.get("extents_hint")
        if h and any(abs(a - b) > 0 for a, b in zip(*h)):
            continue
        if _extents_bbox(info.get("meta") or {}, info.get("up_axis") or "Z") is not None:
            continue  # asset_extents is enough; --bbox is for the rows that would have no size
        if sum(v or 0 for v in (r.get("usd_sizes") or {}).values()) > max_mb * 1e6:
            continue
        todo.append(r)
    print(f"bbox: {len(todo)} packages", flush=True)
    lock = threading.Lock()

    def work_one(r: dict[str, Any]) -> None:
        try:
            box = compute_bbox(http, r, work)
        except Exception as e:
            print(f"  bbox {r['id']}: {e}", flush=True)
            return
        with lock, path.open("a") as f:
            f.write(json.dumps({"id": r["id"], "bbox": box}) + "\n")

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work_one, todo))


# A search would put these first for plain words such as "dining table", and the scene could then not be used commercially
_NON_COMMERCIAL = re.compile(r"(?:^|[-_ ])NC(?:[-_ ]|$)|non-?commercial", re.IGNORECASE)


# --- build ------------------------------------------------------------------------------------------------------
def build_index(
    done: dict[str, dict[str, Any]], order: list[dict[str, str]], qlabels: dict[str, str], boxes: dict[str, Any]
) -> tuple[list[dict[str, Any]], Counter[str]]:
    rows, dropped = [], Counter()
    for p in order:
        r = done.get(p["id"])
        if not r or r.get("status") != "ok":
            dropped[(r or {}).get("reason", "not fetched").split(" (")[0]] += 1
            continue
        if _NON_COMMERCIAL.search(str((r.get("packaging") or {}).get("license") or "")):
            dropped["non-commercial license"] += 1
            continue
        known = {f: v for f, v in (r.get("usd_sizes") or {}).items() if v is not None}
        row = build_row(
            r["pkg"], r["packaging"], r["root"], r["info"], r["files"], qlabels,
            usd_bytes=int(sum(known.values())) if known else None,
            usda_bytes=int(sum(v for f, v in known.items() if f.lower().endswith(".usda"))) if known else None,
        )
        b = (boxes.get(p["id"]) or {}).get("bbox")
        if b and row["bbox_from"] != "extentsHint":
            row["bbox_min"], row["bbox_max"], row["bbox_from"] = b[0], b[1], "usd"
        rows.append(row)
    return rows, dropped


SHIPPED = ROOT / "src/agentic_sim_world_gen/data/simready_central.jsonl.gz"
_SHA = re.compile(r"[0-9a-f]{40}")


def resolve_source_commit(given: str, submissions: Path) -> str | None:
    """--source-commit, or `git -C <submissions> rev-parse HEAD` when it is empty. None when it is not a 40-hex commit."""
    if not given:
        try:
            r = subprocess.run(
                ["git", "-C", str(submissions), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30
            )
        except (OSError, subprocess.SubprocessError):
            return None
        given = r.stdout.strip() if r.returncode == 0 else ""
    given = given.strip().lower()
    return given if _SHA.fullmatch(given) else None


def unfetched(done: dict[str, dict[str, Any]], pkgs: list[dict[str, str]]) -> list[str]:
    """ids of the packages with no usable checkpoint record (status error, or never fetched). skip is a decision."""
    return [p["id"] for p in pkgs if done.get(p["id"], {}).get("status") not in ("ok", "skip")]


def reusable_rows(path: Path, pkgs: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    """Rows of an existing index for the packages still listed at the same commit: a commit never changes its files."""
    want = {p["id"]: p["commit"] for p in pkgs}
    with gzip.open(path, "rt", encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    return {r["id"]: r for r in rows if r["id"] in want and r.get("commit") == want[r["id"]]
            and not _NON_COMMERCIAL.search(r.get("license") or "")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--submissions", type=Path, required=True, help="submissions/ of a simready-central checkout")
    ap.add_argument("--work", type=Path, default=Path("simready_work"), help="checkpoint directory")
    ap.add_argument("--out", type=Path, default=ROOT / "src/agentic_sim_world_gen/data/simready_central.jsonl.gz")
    ap.add_argument("--limit-per-dataset", type=int, default=0, help="trial: only the first N packages of each dataset")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--bbox", action="store_true", help="compute missing bboxes from the USD layers (no textures)")
    ap.add_argument("--bbox-max-mb", type=float, default=50, help="skip --bbox when the USD layers total more than this")
    ap.add_argument("--source-commit", default="", help="simready-central commit of --submissions (default: its git HEAD)")
    ap.add_argument("--reuse", type=Path, help="keep the rows of this index whose commit did not change, fetch only the rest "
                    "(not after a change of the row building rules)")
    ap.add_argument("--allow-errors", action="store_true", help="write the index even when packages are unfetched (errors in meta)")
    a = ap.parse_args(argv)
    meta_name = "simready_central.meta.json"
    if a.limit_per_dataset and (
        a.out.resolve() == SHIPPED.resolve()
        or a.out.with_name(meta_name).resolve() == SHIPPED.with_name(meta_name).resolve()
    ):
        print("--limit-per-dataset would overwrite the shipped index or its meta: give another --out directory", file=sys.stderr)
        return 2
    commit = resolve_source_commit(a.source_commit, a.submissions)
    if commit is None:
        print("no 40-hex source commit: give --source-commit, or a --submissions inside a git checkout", file=sys.stderr)
        return 2
    a.work.mkdir(parents=True, exist_ok=True)
    http = Http(os.environ.get("HF_TOKEN") or None)
    listed, bad = collect_packages(a.submissions, a.limit_per_dataset or None)
    kept = reusable_rows(a.reuse, listed) if a.reuse else {}
    pkgs = [p for p in listed if p["id"] not in kept]
    t0 = time.time()
    done = run_fetch(http, pkgs, a.work / "fetched.jsonl", a.workers)
    if a.bbox:
        run_bbox(http, done, a.work / "bbox.jsonl", a.workers, a.work, a.bbox_max_mb)
    qlabels = fetch_qcode_labels(
        http, [(r.get("info") or {}).get("meta", {}).get("qcode") for r in done.values() if r.get("status") == "ok"],
        a.work / "qcode_labels.json",
    )
    failed = unfetched(done, pkgs)
    if failed and not a.allow_errors:
        print(f"{len(failed)} package(s) with error / not fetched, nothing written (rerun, or --allow-errors): "
              f"{failed[:5]}", file=sys.stderr)
        return 1
    fresh, dropped = build_index(done, pkgs, qlabels, load_checkpoint(a.work / "bbox.jsonl"))
    by_id = {**kept, **{r["id"]: r for r in fresh}}
    rows = [by_id[p["id"]] for p in listed if p["id"] in by_id]
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(a.out, "wt", encoding="utf-8", compresslevel=9) as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    nz = sum(1 for r in rows if any(r["bbox_max"][i] > r["bbox_min"][i] for i in range(3)))
    meta = {
        "source": "https://github.com/NVIDIA-Omniverse/simready-central (Apache-2.0), submissions/",
        "source_commit": commit,
        "built": time.strftime("%Y-%m-%d"),
        "packages": len(listed),
        "rows": len(rows),
        "reused": len(kept),
        "dropped": dict(dropped),
        "errors": len(failed),
        "bbox_from": dict(Counter(r["bbox_from"] for r in rows)),
        "bbox_nonzero": nz,
        "non_package_lines": len(bad),
        "http_requests": http.requests,
        "http_bytes": http.bytes,
        "http_429": http.n429,
        "seconds": round(time.time() - t0),
    }
    a.out.with_name(meta_name).write_text(json.dumps(meta, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps(meta, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
