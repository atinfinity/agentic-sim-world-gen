"""USDCraft-10K's articulated objects and USDCraft-Daily-10K's everyday ones (clothes, bedding, cushions,
food, cables), searched offline from two prebuilt indexes (scripts/build_usdcraft_index.py,
scripts/build_usdcraft_daily_index.py).

Not a default source: AGENTIC_SIM_WORLD_GEN_SOURCES=+usdcraft adds it. Records are named by object_id ("ds_R002_03"), so
CompositeProvider keeps them apart although every file is model.usdc; their uri is the Hugging Face resolve URL of
physx/model.usdc, fetched when a scene is composed (agentic_sim_world_gen.usdcraft.scene_ref), or earlier when
its shape is needed to place something (local_usd). Set AGENTIC_SIM_WORLD_GEN_USDCRAFT_INDEX
to use another index file instead of both.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from agentic_sim_world_gen import usdcraft as uc
from agentic_sim_world_gen.assets.providers.base import SizeFilter
from agentic_sim_world_gen.assets.providers.offline import search_records
from agentic_sim_world_gen.assets.record import AssetRecord


class USDCraftProvider:
    name = "usdcraft"

    def __init__(self, path: str | Path | None = None):
        self.paths = (Path(path),) if path else uc.index_paths()

    @property
    def available(self) -> bool:
        return any(p.exists() for p in self.paths)

    def records(self) -> tuple[AssetRecord, ...]:
        """The index's objects with a size (measured, from the prompt, or from a fetched copy). Those with
        none are left out: a zero box would be placed as a point, through walls and other objects."""
        files = tuple((str(p), p.stat().st_mtime) for p in self.paths if p.exists())
        return _built(files, str(uc.cache_root()), uc.fetched_stamp()) if files else ()

    def search(self, query: str, *, limit: int = 10, size: SizeFilter | None = None) -> list[AssetRecord]:
        return search_records(self.records(), query, limit, size)


@lru_cache(maxsize=4)
def _built(files: tuple[tuple[str, float], ...], cache: str, fetched: tuple) -> tuple[AssetRecord, ...]:
    """Built once per set of index files and set of fetched objects (fetched_stamp), not on every search."""
    got = uc.measured()  # a fetched object's measured bbox replaces the index's
    out = []
    for r in (r for path, mtime in files for r in uc._load(path, mtime)):
        m = got.get(f"{r.get('rev')}/{r['path']}")
        if r.get("bbox") or (m and m.get("bbox")):
            out.append(uc.to_asset_record(r, m))
    return tuple(out)
