"""Build the offline index of nvidia/USDCraft-10K for agentic_sim_world_gen.usdcraft.

    uv run python scripts/build_usdcraft_index.py                        # manifest.csv of the latest commit
    uv run python scripts/build_usdcraft_index.py --manifest manifest.csv --rev <sha> --bbox-dir <download dir>
    uv run python scripts/build_usdcraft_index.py --base src/agentic_sim_world_gen/data/usdcraft.jsonl.gz --bbox-dir <dir>

The manifest (one row per object, 7.8 MB) has no sizes: each record takes the size its prompt states
("52 x 41 x 31 cm") when there is one. --bbox-dir is a folder with objects downloaded as in the dataset
(rigid/<group>/<category>/<object>/{meta.json, physx/model.usdc}, e.g. `hf download nvidia/USDCraft-10K
--repo-type dataset --include "rigid/kitchen_dining/R002_refrigerator/*" --local-dir <dir>`): the bounding box of
those is measured with usd-core and replaces the prompt's size, and meta.json adds scene, material and tips_over;
a corner piece ("corner" in its title or path) gets corner_deg, the open corner of its footprint.
Run Python that opens downloaded files with -I.

--base starts from an existing index (its rev, its measured records) instead of the manifest and measures the objects
of --bbox-dir on top: the cache of fetched objects (~/.cache/agentic-sim-world-gen/usdcraft/<rev>) has the dataset layout.

Writes src/agentic_sim_world_gen/data/usdcraft.jsonl.gz (see agentic_sim_world_gen.usdcraft for the record).
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agentic_sim_world_gen import usdcraft as uc

API = f"https://huggingface.co/api/datasets/{uc.REPO}"
UA = {"User-Agent": "agentic-sim-world-gen (build_usdcraft_index.py)"}


def latest_rev() -> str:
    r = requests.get(API, headers=UA, timeout=60)
    r.raise_for_status()
    return r.json()["sha"]


def add_measured(rec: dict, d: Path) -> bool:
    """bbox (and meta.json's scene, material, tips_over) of a downloaded object; False when it is not there."""
    usd = d / uc.ENTRY
    if not usd.is_file():
        return False
    box = uc.measure(usd)
    if box is None:
        return False
    rec["bbox"], rec["size_source"] = box, "measured"
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    rec.pop("corner_deg", None)  # measured again: a --base record does not keep an old value
    if uc.corner_named(rec):
        try:
            c = uc.corner_deg(usd)
        except Exception as e:  # one bad model does not stop the rebuild
            print(f"{rec['id']}: corner_deg failed: {e}", file=sys.stderr)
            c = None
        if c is not None:
            rec["corner_deg"] = c
    for k in ("scene", "material", "tips_over", "size_class"):
        if meta.get(k) is not None:
            rec[k] = meta[k]
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=uc.DATA / uc.INDEX_NAME)
    ap.add_argument("--rev", help="dataset commit (default: the latest); the records' URLs are pinned to it")
    ap.add_argument("--manifest", type=Path, help="a downloaded manifest.csv of --rev instead of fetching it")
    ap.add_argument("--base", type=Path, help="an existing index to start from instead of the manifest")
    ap.add_argument("--bbox-dir", type=Path, help="folder of downloaded objects to measure (dataset layout)")
    a = ap.parse_args()
    if a.base:
        if a.rev or a.manifest:
            sys.exit("--base keeps the index's rev and records: leave out --rev and --manifest")
        with gzip.open(a.base, "rt", encoding="utf-8") as f:
            recs = [json.loads(line) for line in f if line.strip()]
        rows, rev = recs, recs[0]["rev"]
        if not uc.REV_RE.match(rev) or any(x.get("rev") != rev for x in recs):
            sys.exit(f"--base: the records must share one 40-hex rev, not {rev!r}")
    else:
        rev = a.rev or latest_rev()
        if not uc.REV_RE.match(rev):
            sys.exit(f"--rev must be a 40-hex commit, not {rev!r}")
        rows, recs = manifest_records(a, rev)
    if a.bbox_dir:
        for rec in recs:
            add_measured(rec, a.bbox_dir / rec["path"])
    n_meas = sum(1 for x in recs if x.get("size_source") == "measured")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(a.out, "wt", encoding="utf-8") as f:
        for x in recs:
            f.write(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n")
    n_prompt = sum(1 for x in recs if x.get("size_source") == "prompt")
    n_corner = sum(1 for x in recs if x.get("corner_deg") is not None)
    print(f"{len(recs)} of {len(rows)} objects @ {rev[:12]}: {n_meas} measured, {n_prompt} sized from the prompt, "
          f"{len(recs) - n_meas - n_prompt} without size, {n_corner} corner pieces -> {a.out} "
          f"({a.out.stat().st_size // 1024} kB)")


def manifest_records(a: argparse.Namespace, rev: str) -> tuple[list[dict], list[dict]]:
    """The manifest's rows and the index records of them."""
    if a.manifest:
        text = a.manifest.read_text(encoding="utf-8")
    else:
        r = requests.get(f"{uc.BASE}{rev}/manifest.csv", headers=UA, timeout=120)
        r.raise_for_status()
        text = r.text
    rows = list(csv.DictReader(io.StringIO(text)))
    return rows, [x for x in (uc.from_manifest(row, rev) for row in rows) if x]


if __name__ == "__main__":
    main()
