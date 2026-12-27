"""Named places of a generated world for OpenSCENARIO: the external methods of the .osc files here."""

import json
import math
from pathlib import Path


def pose(path, name):
    """The pose_3d of a place (its name or id) in a nav/places.json. A relative path starts at this file's folder."""
    path = Path(__file__).parent / path
    places = json.loads(path.read_text(encoding="utf-8"))["places"]
    for p in places:
        if name in (p["name"], p["id"]):
            return {"position": {"x": p["x"], "y": p["y"], "z": 0.0},
                    "orientation": {"roll": 0.0, "pitch": 0.0, "yaw": math.radians(p["yaw_deg"])}}
    raise ValueError(f"no place {name!r} in {path}; it has: {', '.join(p['name'] for p in places)}")


def position(path, name):
    """The position_3d of a place."""
    return pose(path, name)["position"]
