"""SimReady Central assets, searched offline from the shipped index (src/agentic_sim_world_gen/data/simready_central.jsonl.gz).

The index is built from NVIDIA's official submissions (scripts/build_simready_index.py): metadata and URLs only,
the USD files stay on Hugging Face and are fetched when composed. AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX replaces the index.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
from functools import lru_cache
from pathlib import Path

from agentic_sim_world_gen.assets.providers.base import SizeFilter
from agentic_sim_world_gen.assets.providers.offline import search_records
from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.scene.spec import record_from_dict

DATA = Path(__file__).resolve().parents[2] / "data"
# The bundled index has no mesh face counts (polygons null), but it carries usd_bytes (USD file sizes of the package).
# A face costs about this many USD bytes; it turns usd_bytes into a polygons estimate so the stock and draw weight
# guards see heavy scanned assets. Measured (USD bytes / faces of the finest meshes): scanned table tennis racket
# 68 (126.8 MB, 1.87 M faces), scanned football 57 (89.4 MB, 1.58 M), a light soccer ball 22 (0.3 MB, 12.7 k).
# 60 keeps both scans far above STOCK_FACES_MAX and the ball far below it.
BYTES_PER_FACE = 60
# Text layers (.usda, usda_bytes of usd_bytes) spell every number out: 277-480 bytes a face, median 345, over 35
# ForgeCAD geometry.usda files (the CAD gondola: 239 MB, 613 k faces). At 60 that gondola counted as 4 M faces,
# and twelve of them alone filled DRAW_BUDGET. With both rates the estimate is 0.9-1.6x the real faces (median
# per dataset, 101 cached packages of 8 datasets).
BYTES_PER_FACE_USDA = 345

log = logging.getLogger(__name__)
_warned: set[str] = set()  # index paths already reported missing (once per path per process)


def index_path() -> Path:
    return Path(os.environ.get("AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX") or DATA / "simready_central.jsonl.gz")


@lru_cache(maxsize=4)
def _load(path: str) -> tuple[AssetRecord, ...]:
    out = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            rec = record_from_dict(d)
            # keys the index carries beyond the record (repo, commit, category, ...) stay readable as raw
            rec.raw = {k: v for k, v in d.items() if k not in rec.__dataclass_fields__}
            if rec.polygons is None and (ub := rec.raw.get("usd_bytes")):
                text = min(int(rec.raw.get("usda_bytes") or 0), int(ub))
                rec.polygons = (int(ub) - text) // BYTES_PER_FACE + text // BYTES_PER_FACE_USDA
                rec.raw["polygons_from"] = "usd_bytes"
            out.append(rec)
    return tuple(out)


class SimReadyCentralProvider:
    name = "simready-central"

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else index_path()

    @property
    def available(self) -> bool:
        return self.path.exists()

    def _warn_missing(self) -> None:
        key = str(self.path)
        if key in _warned:
            return
        _warned.add(key)
        env = os.environ.get("AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX")
        if env and self.path == Path(env):
            why = f"AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX points to a file that does not exist ({self.path}): check the variable"
        elif self.path == DATA / "simready_central.jsonl.gz":
            why = f"the bundled index {self.path} is missing: the installation is incomplete"
        else:
            why = f"the index file {self.path} does not exist"
        log.warning("SimReady Central index not found, so no SimReady candidates: %s", why)

    def records(self) -> tuple[AssetRecord, ...]:
        if not self.available:
            self._warn_missing()
            return ()
        return _load(str(self.path))

    def search(self, query: str, *, limit: int = 10, size: SizeFilter | None = None) -> list[AssetRecord]:
        return search_records(self.records(), query, limit, size)
