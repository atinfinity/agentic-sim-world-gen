"""Build the kind table (src/agentic_sim_world_gen/data/kinds.json.gz): kind -> assets per source that match it strongly.

    PYTHONPATH=src python scripts/build_kind_table.py              # score the indexes, write the table
    PYTHONPATH=src python scripts/build_kind_table.py --show "floor lamp" "bench"
SimReady Central is read from the shipped index (src/agentic_sim_world_gen/data/simready_central.jsonl.gz, built from NVIDIA's
official submissions by build_simready_index.py), the Isaac index too; both offline. Rebuild this table after
either index changes.
The listed kinds (KINDS below, the search-eval queries, the decor table) are kept in the table even when absent.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from agentic_sim_world_gen.assets import kinds
from agentic_sim_world_gen.assets.providers.isaac_index import IsaacIndexProvider
from agentic_sim_world_gen.assets.providers.simready_central import SimReadyCentralProvider

ROOT = Path(__file__).resolve().parents[1]

# kinds people ask for (SKILL.md size table and examples, issue reports); absent ones stay in the table as {}
KINDS = (
    # home
    "sofa", "couch", "loveseat", "armchair", "bed", "single bed", "double bed", "bunk bed", "crib", "futon",
    "dining table", "dining chair", "coffee table", "side table", "kitchen table", "tv stand", "tv", "television",
    "bookshelf", "bookcase", "wardrobe", "dresser", "nightstand", "chest of drawers", "shoe rack", "coat rack",
    "floor lamp", "desk lamp", "table lamp", "pendant light", "ceiling light", "curtain", "rug", "carpet",
    "cushion", "throw pillow", "pillow", "blanket", "mirror", "clock", "wall clock", "picture frame", "painting",
    "vase", "potted plant", "candle", "remote control", "fruit bowl", "mug", "cup", "plate", "bowl", "kettle",
    "refrigerator", "microwave oven", "washing machine", "dishwasher", "oven", "stove", "rice cooker", "toaster",
    "sink", "toilet", "bathtub", "shower", "kotatsu", "tatami", "air conditioner", "heater", "fan", "vacuum cleaner",
    "piano", "guitar", "bicycle", "stroller", "umbrella stand", "trash can", "laundry basket",
    # office / school
    "office desk", "office chair", "conference table", "whiteboard", "projector", "projection screen", "filing cabinet",
    "locker", "computer monitor", "laptop", "keyboard", "printer", "copier", "phone", "desk organizer", "pen holder",
    "document tray", "partition", "sofa bench", "bench", "stool", "school desk", "blackboard", "podium",
    # shop / food
    "store shelf", "gondola shelf", "checkout counter", "cash register", "shopping cart", "shopping basket",
    "vending machine", "refrigerated display case", "freezer", "showcase", "mannequin", "clothes rack", "hanger",
    "bread", "bento", "drink can", "pet bottle", "coffee machine", "bar stool", "menu board", "digital signage",
    # warehouse / factory / datacenter
    "pallet", "warehouse rack", "pallet rack", "cardboard box", "hand truck", "forklift", "conveyor", "klt bin",
    "plastic storage bin", "drum barrel", "ibc tote", "workbench", "tool cabinet", "ladder", "fire extinguisher",
    "server rack", "air handler", "ups", "cable tray", "traffic cone", "safety barrier",
    # hospital / outdoor
    "hospital bed", "wheelchair", "iv pole", "car", "truck", "bus", "street lamp", "tree", "park bench",
    "bus stop", "mailbox", "fence", "bollard", "planter", "picnic table", "trash bin", "bicycle rack",
)


def listed_kinds() -> list[str]:
    from agentic_sim_world_gen.scene.decor import TABLE as DECOR

    out = list(KINDS)
    for q in json.loads((ROOT / "scripts/search_eval/data/queries.json").read_text()):
        out += [q["q"], *q["alt"]]
    for d in DECOR:
        out += [x for x in (d.query, *d.alt) if x]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=kinds.DATA / "kinds.json.gz")
    ap.add_argument("--show", nargs="*", help="print the table's answer for these queries and exit")
    a = ap.parse_args(argv)
    if a.show is not None:
        t = kinds.load(a.out)
        for q in a.show:
            print(q, "->", kinds.lookup(q, t), kinds.other_kinds(q, t))
        return 0
    simready = list(SimReadyCentralProvider().records())
    isaac = list(IsaacIndexProvider().records())
    empty = [n for n, recs in (("SimReady", simready), ("Isaac", isaac)) if not recs]
    if empty:
        print(f"no {' / '.join(empty)} index (missing or 0 assets): table not written", file=sys.stderr)
        return 1
    built = dt.date.today().isoformat()
    t = kinds.build({"simready-central": simready, "isaac": isaac}, listed_kinds(), built,
                    notes={"simready-central": f"src/agentic_sim_world_gen/data/simready_central.jsonl.gz ({len(simready)} assets)",
                           "isaac": "src/agentic_sim_world_gen/data/isaac_6.1.jsonl.gz (also scored at run time)"})
    kinds.write(t, a.out)
    absent = [k for k in t["listed"] if not t["kinds"].get(k)]
    print(f"{a.out}: {len(simready)} SimReady + {len(isaac)} Isaac assets, {len(t['kinds'])} kinds, "
          f"{len(t['listed'])} listed, {len(absent)} listed absent, {a.out.stat().st_size / 1024:.0f} kB")
    print("absent:", ", ".join(absent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
