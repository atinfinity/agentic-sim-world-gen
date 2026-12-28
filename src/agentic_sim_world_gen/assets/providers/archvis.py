"""NVIDIA's Omniverse ArchVis assets, searched offline from a prebuilt index (scripts/build_archvis_index.py):
furniture, tableware, decor, office seating, warehouse racks. The files stay on NVIDIA's public bucket and are
referenced by URL, like the Isaac Sim assets. They are render models without colliders or rigid bodies:
AssetRecord.has_physics is False and collider=auto gives a box. Set AGENTIC_SIM_WORLD_GEN_ARCHVIS_INDEX to use another index file.
"""

from __future__ import annotations

import os
from pathlib import Path

from agentic_sim_world_gen.assets.providers.base import SizeFilter
from agentic_sim_world_gen.assets.providers.isaac_index import DATA, _load
from agentic_sim_world_gen.assets.providers.offline import search_records
from agentic_sim_world_gen.assets.record import AssetRecord


class ArchVisProvider:
    name = "archvis"

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.environ.get("AGENTIC_SIM_WORLD_GEN_ARCHVIS_INDEX") or DATA / "archvis.jsonl.gz")

    @property
    def available(self) -> bool:
        return self.path.exists()

    def records(self) -> tuple[AssetRecord, ...]:
        return _load(str(self.path), None) if self.available else ()

    def search(self, query: str, *, limit: int = 10, size: SizeFilter | None = None) -> list[AssetRecord]:
        return search_records(self.records(), query, limit, size)
