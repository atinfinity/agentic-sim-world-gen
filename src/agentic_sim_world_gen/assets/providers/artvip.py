"""ArtVIP (X-Humanoid, Apache-2.0), searched offline from a prebuilt index (scripts/build_artvip_index.py):
furniture, appliances, tools and medical equipment whose doors, drawers, lids and buttons move. The files stay on Hugging
Face and are referenced by URL, pinned to one commit. Each is fastened to the world where it stands: compose moves that
joint along (agentic_sim_world_gen.usd.reset_parts.place_world_joints) and keeps doors and drawers shut on Play (shut_drives). Set AGENTIC_SIM_WORLD_GEN_ARTVIP_INDEX to use another index file.
"""

from __future__ import annotations

import os
from pathlib import Path

from agentic_sim_world_gen.assets.providers.base import SizeFilter
from agentic_sim_world_gen.assets.providers.isaac_index import DATA, _load
from agentic_sim_world_gen.assets.providers.offline import search_records
from agentic_sim_world_gen.assets.record import AssetRecord


class ArtVIPProvider:
    name = "artvip"

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.environ.get("AGENTIC_SIM_WORLD_GEN_ARTVIP_INDEX") or DATA / "artvip.jsonl.gz")

    @property
    def available(self) -> bool:
        return self.path.exists()

    def records(self) -> tuple[AssetRecord, ...]:
        return _load(str(self.path), None) if self.available else ()

    def search(self, query: str, *, limit: int = 10, size: SizeFilter | None = None) -> list[AssetRecord]:
        return search_records(self.records(), query, limit, size)
