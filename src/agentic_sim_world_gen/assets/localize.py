"""Download referenced Hugging Face assets to a local cache.

Fallback for when Isaac Sim cannot reference https://huggingface.co URLs directly
(redirects to the HF CDN, offline machines, etc.).
"""

from __future__ import annotations

import glob
import re
from pathlib import Path
from urllib.parse import unquote

from agentic_sim_world_gen.scene.spec import ResolvedScene

_HF_RE = re.compile(
    r"^https://huggingface\.co/datasets/(?P<repo>[^/]+/[^/]+)/resolve/(?P<rev>[0-9a-f]{40})/(?P<path>.+)$"
)

# Datasets whose top folder holds many assets: only the folder of the one file is fetched (ArtVIP: 5 GB otherwise)
_OWN_FOLDER = {"X-Humanoid/ArtVIP"}


def parse_hf_url(url: str) -> tuple[str, str, str] | None:
    """Return (repo_id, revision, path_in_repo) for a pinned HF dataset URL."""
    m = _HF_RE.match(url)
    if not m:
        return None
    return m["repo"], m["rev"], m["path"]


def _fetched_by_localize(a) -> bool:
    """A Hugging Face asset that localize downloads (and that pxr cannot open before). USDCraft's objects are fetched
    by compose itself (agentic_sim_world_gen.usdcraft.scene_ref), so their tints and screens apply there."""
    return a.source != "usdcraft" and parse_hf_url(a.uri) is not None


def localize(scene: ResolvedScene, cache_dir: str | Path | None = None,
             only: set[str] | None = None, cached_only: bool = False) -> dict[str, str]:
    """Download the selected asset of every placement (or of the objects in `only`). Returns {url: local_path}.
    An asset already in the cache is used without asking the Hub; cached_only: nothing is downloaded, an asset not
    in the cache is left out."""
    from huggingface_hub import snapshot_download  # optional dependency: pip install .[hf]

    out: dict[str, str] = {}
    for p in scene.placements:
        a = p.asset
        if a is None or (only is not None and p.object_id not in only) or a.uri in out:
            continue
        parsed = parse_hf_url(a.uri)
        if not parsed or not _fetched_by_localize(a):  # USDCraft: compose fetches its one object; the
            continue  # snapshot below would take the whole rigid/ folder (24 GB)
        repo, rev, path = parsed
        path = unquote(path)
        # <logical-asset-name>/...
        asset_dir = path.rsplit("/", 1)[0] if repo in _OWN_FOLDER else path.split("/", 1)[0]
        kw = dict(repo_id=repo, repo_type="dataset", revision=rev, allow_patterns=[f"{glob.escape(asset_dir)}/**"],
                  cache_dir=str(cache_dir) if cache_dir else None)
        local = None
        try:
            local = Path(snapshot_download(**kw, local_files_only=True)) / path
        except Exception:  # not in the cache yet
            pass
        if local is None or not local.exists():
            if cached_only:
                continue
            local = Path(snapshot_download(**kw)) / path
        out[a.uri] = str(local)
    return out


def screened_remote(scene: ResolvedScene, by_place: bool = False) -> set[str]:
    """Objects whose asset declares no screen and is a Hugging Face URL, with a screen image or switched off with
    set_screen "off" (ObjectSpec.screen_on false): compose finds the screen in the asset's materials,
    so the asset must be local like a tinted one. by_place: those switched off only by room.place
    (validate.screen_dark): compose_scene takes them from the cache, never downloads them."""
    from agentic_sim_world_gen.layout.validate import screen_dark

    objs = {o.id: o for o in scene.spec.objects}
    place = scene.spec.room.place

    def wanted(o, a) -> bool:
        if by_place:
            return o.screen is None and o.screen_on is None and bool(screen_dark(o, a, place))
        return o.screen is not None or o.screen_on is False

    return {p.object_id for p in scene.placements
            if (o := objs.get(p.object_id)) is not None and p.asset is not None and not p.asset.screens
            and wanted(o, p.asset) and _fetched_by_localize(p.asset)}


def tinted_remote(scene: ResolvedScene) -> set[str]:
    """Objects with a tint whose asset is a Hugging Face URL: the composing pxr cannot open https, so their
    materials are not there to repaint unless the asset is local (#31)."""
    tinted = {o.id for o in scene.spec.objects if o.tint}
    return {p.object_id for p in scene.placements
            if p.object_id in tinted and p.asset is not None and _fetched_by_localize(p.asset)}
