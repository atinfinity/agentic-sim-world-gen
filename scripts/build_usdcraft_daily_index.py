"""Build the offline index of nvidia/USDCraft-Daily-10K for agentic_sim_world_gen.usdcraft.

    uv run python scripts/build_usdcraft_daily_index.py --work <dir>              # the latest commit
    uv run python scripts/build_usdcraft_daily_index.py --work <dir> --rev <sha> --manifest manifest.csv

The manifest (one row per object) has no sizes, so every model.usdc is downloaded (14 GB in all), measured with usd-core
and deleted again. The measurements go to <dir>/measured-<rev>.jsonl, one line per object: run it again to go on after a
stop, or to try again what failed or did not match its sha256. An object that could not be opened, has no visible geometry, does not match its
sha256 or is larger than MAX_SIZE is left out, and named.

Writes src/agentic_sim_world_gen/data/usdcraft_daily.jsonl.gz (see agentic_sim_world_gen.usdcraft for the record).
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import sys
import tempfile
import time
from multiprocessing import Pool
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agentic_sim_world_gen import usdcraft as uc
from agentic_sim_world_gen import usdcraft_soft

UA = {"User-Agent": "agentic-sim-world-gen (build_usdcraft_daily_index.py)"}
MAX_SIZE = 30.0  # m
_session: requests.Session | None = None


def get(url: str) -> bytes:
    global _session
    _session = _session or requests.Session()
    for k in range(6):
        try:
            r = _session.get(url, headers=UA, timeout=180)
            if r.status_code != 429:
                r.raise_for_status()
                return r.content
        except requests.RequestException as e:
            if k == 5:
                raise uc.FetchError(f"{url}: {e}") from e
        time.sleep(10 * (k + 1))
    raise uc.FetchError(f"{url}: too many requests")


def total_mass(stage) -> float | None:
    """The authored masses of the rigid and the deformable bodies (kg); None when a body has none."""
    total = 0.0
    for p in stage.Traverse():
        op = p.GetMetadata("apiSchemas")
        apis = op.GetAddedOrExplicitItems() if op else []
        for api, attr in (("PhysicsRigidBodyAPI", "physics:mass"), ("OmniPhysicsDeformableBodyAPI", "omniphysics:mass")):
            if api in apis:
                m = p.GetAttribute(attr).Get() or 0.0
                if m <= 0:
                    return None
                total += m
    return total


def measure(rec: dict) -> dict:
    from pxr import Usd

    out: dict = {"id": rec["id"]}
    try:
        data = get(uc.uri_of(rec))
        out["sha_ok"] = hashlib.sha256(data).hexdigest() == rec["sha256"]
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "model.usdc"
            f.write_bytes(data)
            out["bbox"] = uc.measure(f)
            stage = Usd.Stage.Open(str(f))
            m, out["soft"] = total_mass(stage), usdcraft_soft.needed(stage)
            if m and out["bbox"] and usdcraft_soft.believable(m, *out["bbox"]):
                out["mass"] = float(f"{m:.4g}")
            if uc.corner_named(rec) and (c := uc.corner_deg(f)) is not None:
                out["corner_deg"] = c
    except Exception as e:  # one bad object does not stop the rest
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    return out


def read_measured(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:  # the line a killed run was writing: measured again
            continue
    return {m["id"]: m for m in rows if "error" not in m}


def why_not(m: dict | None) -> str | None:
    """Why a measured object is left out of the index, or None."""
    if m is None:
        return "not measured"
    if not m.get("sha_ok"):
        return "sha256 differs"
    if not m.get("bbox"):
        return "no visible geometry"
    size = [b - a for a, b in zip(*m["bbox"])]
    return f"{max(size):.1f} m large" if max(size) > MAX_SIZE else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True, help="folder for the measurements")
    ap.add_argument("--rev", help="dataset commit (default: the latest); the records' URLs are pinned to it")
    ap.add_argument("--manifest", type=Path, help="a downloaded manifest.csv of --rev instead of fetching it")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--out", type=Path, default=uc.DATA / uc.DAILY_INDEX_NAME)
    a = ap.parse_args()
    rev = a.rev or json.loads(get(f"https://huggingface.co/api/datasets/{uc.DAILY_REPO}"))["sha"]
    if not uc.REV_RE.match(rev):
        sys.exit(f"--rev must be a 40-hex commit, not {rev!r}")
    raw = a.manifest.read_bytes() if a.manifest else get(f"{uc.DAILY_BASE}{rev}/manifest.csv")
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8"))))
    recs = [x for x in (uc.from_manifest(row, rev) for row in rows) if x]
    a.work.mkdir(parents=True, exist_ok=True)
    log = a.work / f"measured-{rev[:12]}.jsonl"
    done = read_measured(log)
    todo = [x for x in recs if why_not(done.get(x["id"])) in ("not measured", "sha256 differs")]
    with Pool(a.jobs) as pool, log.open("a", encoding="utf-8") as f:
        f.write("\n")  # never onto a line that was cut off
        for i, m in enumerate(pool.imap_unordered(measure, todo), 1):
            f.write(json.dumps(m) + "\n")
            f.flush()
            if "error" in m:
                print(f"{m['id']}: {m['error']}", file=sys.stderr)
            if i % 500 == 0:
                print(f"{i} of {len(todo)} measured", flush=True)
    done = read_measured(log)
    kept = []
    for x in recs:
        m = done.get(x["id"])
        if why := why_not(m):
            print(f"left out {x['id']} ({x['category']}): {why}", file=sys.stderr)
            continue
        kept.append({**x, "bbox": m["bbox"], "size_source": "measured",
                     **{k: m[k] for k in ("mass", "corner_deg") if m.get(k) is not None},
                     **({"soft": True} if m["soft"] else {})})
    with gzip.open(a.out, "wt", encoding="utf-8") as f:
        for x in kept:
            f.write(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"{len(kept)} of {len(rows)} objects @ {rev[:12]}, {sum(1 for x in kept if 'mass' in x)} with a mass, "
          f"{sum(1 for x in kept if 'corner_deg' in x)} corner pieces -> {a.out} ({a.out.stat().st_size // 1024} kB)")


if __name__ == "__main__":
    main()
