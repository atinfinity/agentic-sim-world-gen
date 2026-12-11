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
