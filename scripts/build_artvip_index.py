"""Build the index of ArtVIP (src/agentic_sim_world_gen/data/artvip.jsonl.gz): furniture, appliances, tools with doors, drawers, lids
and buttons that move (X-Humanoid, Apache-2.0).

    python scripts/build_artvip_index.py --cache DIR [--limit N]

Only metadata is written: compose references the files on Hugging Face by URL, pinned to REVISION. The USD layers (4.9 GB,
no textures) are mirrored into the cache once: the size, the bodies, the joints and the faces are read from the files.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from build_isaac_index import make_session

from agentic_sim_world_gen.assets.record import AssetRecord
from agentic_sim_world_gen.scene.spec import record_to_dict

REPO = "X-Humanoid/ArtVIP"
REVISION = "513d8958ce75772606490ce28d64139f14c65a42"
BASE = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}/"
PREFIX = "Articulated_objects/"
MAX_M = 5.0  # larger ones are not objects of a room: a subway car, a production line, a row of doors
# left out by hand, by the folder of the object: why
SKIP = {"carton_7": "a cardboard box of 3.8 m", "stapler_4": "a stapler of 1.75 m",
        "dryer_washer_3": "a second small machine floats above it", "IV_pole": "a ceiling rail comes with it",
        "basket_7": "a hand basket of 1.2 m", "floor lamp004": "a floor lamp of 3.5 m",
        "flip_shoe_cabinet_1": "a flap whose limits start at 60 degrees: it cannot be shut",
        # their joints to the world are not where (or not turned as) the part is, so it jumps on Play
        "storage_cabinet_11": "a part jumps 22 cm on Play", "rice_cooker_4": "a part jumps on Play",
        "microwave_4": "it jumps 3 cm on Play", "clock001": "it jumps 1.6 cm on Play",
        **dict.fromkeys(("refrigerator_9", "D1_2", "S1_3", "double_door_5"), "it turns by 90 or 180 degrees on Play")}
MINI_FRIDGES = {"refrigerator_2", "refrigerator_3"}  # 30 cm high
# folders that say less than the name of the object
VAGUE = {"small instrument", "machine", "glassware", "cutter", "forklift", "security equipment", "holder", "letter tray",
         "cabinet", "table", "basket", "airfryer", "cash register"}
KINDS = {"sound": "speaker", "knife": "utility knife", "folder": "file folder", "double door": "filing cabinet",
         "drawers": "filing cabinet", "sliding door": "filing cabinet", "sickbed": "hospital bed", "dolly": "pallet jack",
         "airfryer": "air fryer", "micke": "desk", "shool desk": "school desk", "workbench": "desk",
         "blue shopping basket": "shopping basket", "aoi zenith": "inspection machine", "glassware": "erlenmeyer flask", "stand": "phone stand",
         "letter disk": "letter tray", "shelf": "letter tray", "dryeroven": "drying oven", "bakingchamber": "air fryer",
         "computer stand": "laptop stand", "s": "drawer cabinet", "d": "drawer cabinet", "cnc machine tools": "cnc machine",
         "cubby": "cabinet"}
ALSO = {"tea table": ["coffee table"], "gas cooker": ["cooktop", "gas stove"], "range hood": ["extractor hood"],
        "trash can": ["dustbin"], "agv": ["mobile robot"], "aed": ["defibrillator"], "display chiller": ["display refrigerator"],
        "laptop": ["notebook computer"], "standing fan": ["electric fan"], "table fan": ["electric fan"]}
# IKEA_NAME_words_size: the first of these in the name says what it is
NOUNS = ("shoe cabinet", "bedside table", "dressing table", "side table", "chest of drawers", "wardrobe", "sideboard", "desk",
         "cabinet")
# which way the front points (0 = +X, 90 = +Y, as in agentic_sim_world_gen.layout.frame), by folder/object, read from views of the four
# sides. The others face -Y
FRONTS = {
    0.0: {
        "Medical_equipment/delivery_bed", "Medical_equipment/sickbed", "showerhead/showerhead",
        "trash_can/steping_dustbin_20", "trash_can/stepping_dustbin_9", "trash_can/trash_can_6", "machine/machine015",
        "microscope/microscope002", "cupboard/cupboard_1", "wardrobe/open_wardrobe_9", "large_scale_steamer/steamer",
        "refrigerator/fridge", "cash_register/cash register", "coffee machine/coffee_machine_5",
        "cabinet/bedside_table", "faucet/faucet_1", "drawers/chest_of_drawers_1", "table/workbench01",
        "table/workbench02", "letter_tray/Collected_shelf", "wardrobe/open_wardrobe_21", "cabinet/Collected_D1_3",
        "cabinet/Collected_S1_2", "cabinet/D1_1", "cabinet/cabinet_4"},
    90.0: {
        "Medical_equipment/anesthesia_machine", "Medical_equipment/medical_cart001", "jewelry_box/jewelry_box_2",
        "toolbox/drawer_kit_10", "machine/machine003_1", "rice cooker/rice_cooker_22", "table/table", "table/table_1",
        "table/workbench04", "table/workbench05", "shoe_cabinet/shoe_cabinet_5"},
    180.0: {
        "lab_cabinet/lab_cabinet003", "lab_cabinet/lab_cabinet004", "cabinet/storage_cabinet_19", "faucet/faucet_7",
        "faucet/faucet_9", "shoe_cabinet/shoe_cabinet_2", "table/table_6", "cabinet/cabinet_3", "cabinet/cabinet_8"},
}


def words(name: str) -> str:
    """"model_drawer_box_25" -> "drawer box", "EKET_Cabinet_with_door_35x35cm" -> "eket cabinet with door"."""
    name = re.sub(r"\(\d+\)|\b\d+x\d+(x\d+)?cm\b", " ", name.replace("_", " "), flags=re.IGNORECASE)
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    out = re.sub(r"\d+\b", " ", name).lower().split()
    return " ".join(w for w in out if w not in ("model", "collected", "l", "4f", "t"))


def kind(rel: str) -> tuple[str, list[str]]:
    """What the object is, and the other words it can be found by."""
    group, *mid, item, _ = rel.split("/")
    if item in MINI_FRIDGES:
        return "mini fridge", ["cooler box"]
    name = words(item)
    if group == "Ikea_furniture":
        what = re.sub(r"chest of \d* ?drawers", "chest of drawers", name.replace("chest of  drawers", "chest of drawers"))
        noun = next((n for n in NOUNS if n in what), KINDS.get(name, "cabinet"))
        return noun, [what]
    folder = words(mid[-1]) if mid else name
    if folder in VAGUE or not mid:
        noun = KINDS.get(name, name)
    else:
        noun = KINDS.get(folder, folder)
    return noun, [x for x in (*ALSO.get(noun, ()), *([name] if name not in KINDS else ()), *map(words, mid)) if x != noun]


def front(rel: str) -> float:
    return next((deg for deg, items in FRONTS.items() if "/".join(rel.split("/")[-3:-1]) in items), 270.0)


def moving(joints: list) -> dict[str, int]:
    """How the parts move, by joint: hinged (a door, a lid, a knob with stops), sliding (a drawer), spinning (a wheel, a
    fan: no stops), buttons (slides less than 3 cm). One side may be the world (the door of oven_1)."""
    from pxr import UsdPhysics

    out = dict.fromkeys(("hinged", "sliding", "spinning", "buttons"), 0)
    for p in joints:
        j = UsdPhysics.RevoluteJoint(p) or UsdPhysics.PrismaticJoint(p)
        if not j or not (j.GetBody0Rel().GetTargets() or j.GetBody1Rel().GetTargets()):
            continue
        lo, hi = j.GetLowerLimitAttr().Get(), j.GetUpperLimitAttr().Get()
        travel = hi - lo if lo is not None and hi is not None else math.inf
        if travel <= 0:  # locked
            continue
        if p.IsA(UsdPhysics.RevoluteJoint):
            out["hinged" if travel < 360 else "spinning"] += 1
        else:
            out["sliding" if travel >= 0.03 else "buttons"] += 1
    return {k: v for k, v in out.items() if v}


def listing(session) -> list[tuple[str, int]]:
    url, out = f"https://huggingface.co/api/datasets/{REPO}/tree/{REVISION}/{PREFIX}?recursive=true", []
    while url:
        r = session.get(url, timeout=60)
        r.raise_for_status()
        out += [(x["path"], x["size"]) for x in r.json() if x["type"] == "file"]
        url = r.links.get("next", {}).get("url")
    return out


def mirror(files: list[tuple[str, int]], cache: Path, session) -> None:
    def fetch(f: tuple[str, int]) -> None:
        path, size = f
        p = cache / path
        if p.exists() and p.stat().st_size == size:
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        r = session.get(BASE + quote(path), timeout=600)
        r.raise_for_status()
        tmp = p.with_suffix(p.suffix + ".part")
        tmp.write_bytes(r.content)
        tmp.replace(p)

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(fetch, files))


def measure(path: str, cache: Path, thumbs: set[str]) -> AssetRecord | str:
    """The record of a file, or why it is not one."""
    from pxr import Usd, UsdGeom, UsdPhysics

    stage = Usd.Stage.Open(str(cache / path))
    root = stage.GetDefaultPrim() if stage else None
    if not root:
        return "no default prim"
    prims = list(Usd.PrimRange(root, Usd.TraverseInstanceProxies()))
    bodies = sum(p.HasAPI(UsdPhysics.RigidBodyAPI) for p in prims)
    if not bodies:
        return "no rigid body (a part of another file)"
    rel = path.removeprefix(PREFIX)
    if rel.split("/")[-2] in SKIP:
        return SKIP[rel.split("/")[-2]]
    rng = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render]
                            ).ComputeWorldBound(root).ComputeAlignedRange()
    lo, hi = (tuple(round(v, 4) for v in p) for p in (rng.GetMin(), rng.GetMax()))
    if max(b - a for a, b in zip(lo, hi)) > MAX_M:
        return "too large"
    noun, tags = kind(rel)
    folder, _, file = path.rpartition("/")
    thumb = f"{folder}/.thumbs/256x256/{file}.png"
    masses = [UsdPhysics.MassAPI(p).GetMassAttr().Get() or 0 for p in prims if p.HasAPI(UsdPhysics.RigidBodyAPI)]
    # units: a few files (model.usda over asset.usdc) do not state theirs, which reads as cm, Y-up; they are m, Z-up like
    # the rest, and a reference does not convert units anyway
    return AssetRecord(
        id=f"artvip:{rel}", source="artvip", uri=BASE + quote(path), name=rel.split("/")[-2] + "/" + file,
        bbox_min=lo, bbox_max=hi, up_axis="Z", meters_per_unit=1.0, semantic_class=noun, tags=list(dict.fromkeys(tags)),
        license="Apache-2.0", author="X-Humanoid", mass_kg=round(sum(masses), 3) if all(masses) else None,
        rigid_body_count=bodies, front_deg=front(rel), thumbnail_url=BASE + quote(thumb) if thumb in thumbs else None,
        polygons=sum(len(UsdGeom.Mesh(p).GetFaceVertexCountsAttr().Get() or ()) for p in prims if p.IsA(UsdGeom.Mesh)),
        moving_parts=moving([p for p in prims if p.IsA(UsdPhysics.Joint)]) or None)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "src" / "agentic_sim_world_gen" / "data" / "artvip.jsonl.gz")
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "agentic-sim-world-gen" / "artvip")
    ap.add_argument("--limit", type=int, help="only the first N objects (a trial)")
    a = ap.parse_args()
    session = make_session()
    files = listing(session)
    layers = sorted(f for f in files if f[0].endswith((".usd", ".usda", ".usdc")) and "/.thumbs/" not in f[0])
    mirror(layers, a.cache, session)
    thumbs = {p for p, _ in files if "/.thumbs/" in p}
    rows: list[AssetRecord] = []
    # /resource/ holds the parts; a model.usda reads an asset.usdc beside it
    mains = [p for p, _ in layers if "/resource/" not in p and not p.endswith("/asset.usdc")]
    for path in mains[:a.limit]:
        r = measure(path, a.cache, thumbs)
        if isinstance(r, str):
            print(f"  left out {path}: {r}", flush=True)
        else:
            rows.append(r)
    with a.out.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as f:
        f.write("".join(json.dumps(record_to_dict(r), ensure_ascii=False) + "\n" for r in rows).encode())
    print(f"wrote {len(rows)} records -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
