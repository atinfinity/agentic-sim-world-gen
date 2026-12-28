"""Build the index of NVIDIA's Omniverse ArchVis assets (src/agentic_sim_world_gen/data/archvis.jsonl.gz).

    python scripts/build_archvis_index.py --cache DIR [--limit N]

The packs Residential, Commercial and Industrial are on the same public bucket as the Isaac Sim assets
(Assets/ArchVis/<pack>/). Only metadata is written: compose references the files by URL. Every USD layer (7.8 GB, no
textures) is mirrored into the cache once, because the bucket has no sizes: the bounding box, the units, the number
of rigid bodies and colliders and the faces are read from the files. A file that cannot be measured is left out.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from build_isaac_index import BUCKET, list_keys, main_assets, make_session, thumb

from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.scene.spec import record_to_dict

PREFIX = "Assets/ArchVis/"
PACKS = ("Residential", "Commercial", "Industrial")
# not single objects: a warehouse and its floor lines, a whole living room on a 100 m ground, the paint in a paint
# tray (a flat face), the loose parts of the Lemay sofa. A wall clock and
# a mirror that lie flat. No rugs: compose builds one of the asked size and color
SKIP = re.compile(r"^Industrial/(Buildings|Stages)/|/Appleseed_LivingRoom|/PaintTrayPaint\.|/Rugs/"
                  r"|/Lemay(BackPillow|RollArm|Seat|SideArm|Wedge)\.|/(Clock_Hucksbee|MirrorRound)\.")
# folders that do not say what the thing is: there the file name does ("Appleseed_CoffeeTable_Var01")
NAMED = re.compile(r"/(FurnitureSets|DiningSets|Furniture/Outdoors|GameRoom|Kitchenware|Seating|Storage)/")
KINDS = {"Commercial/Reception": "reception desk", "Commercial/Conference": "conference table"}
# which way the front points (0 = +X, 90 = +Y, as in agentic_sim_world_gen.layout.frame), read from views of the four sides. Most face
# -Y, a thing much longer along Y (racks, benches) faces +X; these do not follow that
FRONTS = (
    (0.0, re.compile(r"/Chairs/(Armchair|Chair_Array|Chair_Desk|Chair_Wire|Sedie_Chair)\.|/Table Lamps/Dylan\.")),
    (90.0, re.compile(r"/Appliances/(Dishwashers|Microwaves|Oven|Refrigerators|Vents)/|/(KitchenFaucets|Dispensers)/"
                      r"|/(Meramec_Chair|EastRural_Chair|Moline|TetriminoShelf(_Var01)?|PictureFrame02|Sad_CTD|SolFigurine"
                      r"|Curved_Half|L_Desk|bar_stool|square_plate|coffee_grinder|curtain_valance)\.")),
    (180.0, re.compile(r"/(Dutchtown_Sofa|Rockhill_Var01|Painting_01|ArcFloorLamp|BrassFloorLamp|BlackTableLamp|Colbert)\.")),
    (270.0, re.compile(r"/(WallSconce|WallCandle\w+|ArmentoRider|VintageFloorLamp|AshleyLamp|GardenSpotlight)\.")),
)
LICENSE = "NVIDIA-Omniverse-ArchVis"  # see agentic_sim_world_gen.license.KNOWN


def words(name: str) -> str:
    """"StorageAndOrganization" -> "storage and organization", "wall_oven" -> "wall oven"."""
    return " ".join(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).replace("_", " ").lower().split())


def kind(rel: str) -> list[str]:
    """The tag that names the thing when its folder does not."""
    folder, _, file = rel.rpartition("/")
    if folder in KINDS:
        return [KINDS[folder]]
    if "poster" in words(file):  # in the folder of the pictures
        return ["poster"]
    name = re.sub(r"( (var ?)?\d+| [a-z]| (var|variants|left|right|large|medium|small|big))+$", "", words(file.rsplit(".", 1)[0]))
    return [name] if NAMED.search(f"/{rel}") and " " in name else []


def front(r: AssetRecord) -> float:
    for deg, pattern in FRONTS:
        if pattern.search(r.id):
            return deg
    w, d, _ = r.size_m
    return 0.0 if d > 1.5 * w else 270.0


def record(key: str) -> AssetRecord:
    rel = key.removeprefix(PREFIX)
    parts = rel.split("/")
    return AssetRecord(
        id=f"archvis:{rel}", source="archvis", uri=BUCKET + quote(key), name=parts[-1],
        bbox_min=(0.0, 0.0, 0.0), bbox_max=(0.0, 0.0, 0.0), tags=list(dict.fromkeys([*kind(rel), *(words(p) for p in parts[:-1])])),
        license=LICENSE, thumbnail_url=BUCKET + quote(thumb(key).removeprefix(BUCKET)), raw={"category": "/".join(parts[:-1])})


def mirror(keys: list[tuple[str, int]], cache: Path) -> None:
    session = make_session()

    def fetch(ks: tuple[str, int]) -> None:
        k, size = ks
        p = cache / k
        if p.exists() and p.stat().st_size == size:
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        r = session.get(BUCKET + k, timeout=600)
        r.raise_for_status()
        tmp = p.with_suffix(p.suffix + ".part")
        tmp.write_bytes(r.content)
        tmp.replace(p)

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(fetch, keys))


def measure(r: AssetRecord, cache: Path) -> str | None:
    """Fill in what the file says; the reason when it cannot be used."""
    from pxr import Usd, UsdGeom, UsdPhysics

    stage = Usd.Stage.Open(str(cache / PREFIX / r.id.removeprefix("archvis:")))
    root = stage.GetDefaultPrim() if stage else None
    if not root:
        return "no default prim"
    rng = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render]
                            ).ComputeWorldBound(root).ComputeAlignedRange()
    if rng.IsEmpty():
        return "no geometry"
    r.bbox_min, r.bbox_max = (tuple(round(v, 4) for v in p) for p in (rng.GetMin(), rng.GetMax()))
    r.up_axis = str(UsdGeom.GetStageUpAxis(stage))
    r.meters_per_unit = round(UsdGeom.GetStageMetersPerUnit(stage), 6)
    r.front_deg = front(r)
    prims = list(Usd.PrimRange(root, Usd.TraverseInstanceProxies()))
    r.rigid_body_count = sum(p.HasAPI(UsdPhysics.RigidBodyAPI) for p in prims)
    r.polygons = sum(len(UsdGeom.Mesh(p).GetFaceVertexCountsAttr().Get() or ()) for p in prims if p.IsA(UsdGeom.Mesh))
    r.raw["colliders"] = sum(p.HasAPI(UsdPhysics.CollisionAPI) for p in prims)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "src" / "agentic_sim_world_gen" / "data" / "archvis.jsonl.gz")
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "agentic-sim-world-gen" / "archvis")
    ap.add_argument("--limit", type=int, help="only the first N assets of each pack (a trial)")
    a = ap.parse_args()
    session, rows = make_session(), []
    for pack in PACKS:
        keys = list_keys(f"{PREFIX}{pack}/", session)
        keys = [x for x in keys if not SKIP.search(x[0].removeprefix(PREFIX))]
        mains = main_assets(keys)[:a.limit]
        layers = [(k, s) for k, s in keys if k.endswith((".usd", ".usda", ".usdc")) and "/.thumbs/" not in k]
        mirror([x for x in layers if x[0] in set(mains)] if a.limit else layers, a.cache)
        left = 0
        for k in mains:
            r = record(k)
            if why := measure(r, a.cache):
                left += 1
                print(f"  left out {k}: {why}", flush=True)
                continue
            rows.append({**record_to_dict(r), **r.raw})
        print(f"{pack}: {len(layers)} USD files, {len(mains) - left} assets", flush=True)
    with gzip.open(a.out, "wt", encoding="utf-8") as f:
        f.writelines(json.dumps(d, ensure_ascii=False) + "\n" for d in rows)
    print(f"wrote {len(rows)} records -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
