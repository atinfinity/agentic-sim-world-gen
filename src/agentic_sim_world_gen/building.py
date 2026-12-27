"""A building: finished scenes stacked as floors, joined by elevators. Pure Python, no pxr.

building.json: {"name": "office", "start": "F1", "floors": [{"name": "F1", "scene": "f1"}, {"name": "F2", "scene": "f2"}]}
from the ground up. `scene` is a scene folder, relative to building.json. `height` [m] of a floor is from its floor to
the next one's (default: just enough for its walls, its ceiling and the next floor's slab). `start` is the floor the
robot and the cars start on (default: the first).

An elevator is an opening of style "elevator" with the same id on two floors or more. The floors keep their own x, y,
so the opening must be at the same place in each scene; check() says where it is not.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentic_sim_world_gen import elevator
from agentic_sim_world_gen.layout.room import RoomGeometry

SAME = 0.005  # [m] how far apart the floors may have an elevator; also the step at its door
SPARE = 0.02  # [m] between a floor's ceiling and the slab above it


class Floor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$", description="also a ROS 2 name and a prim name: F1, not 1F")
    scene: str
    height: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class Building(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    floors: list[Floor] = Field(min_length=2)
    start: str | None = None

    @model_validator(mode="after")
    def _names(self):
        names = [f.name for f in self.floors]
        if len({n.lower() for n in names}) != len(names):
            raise ValueError(f"floor names must differ (also in lower case): {', '.join(names)}")
        if self.start is None:
            self.start = names[0]
        elif self.start not in names:
            raise ValueError(f"start {self.start!r} is not a floor; one of: {', '.join(names)}")
        return self


def load(path: str | Path) -> tuple[Path, Building]:
    """(the building's folder, building.json) from the folder or the file. ValueError if it cannot be used."""
    p = Path(path).expanduser().absolute()
    p = p / "building.json" if p.is_dir() else p
    try:
        return p.parent, Building.model_validate(json.loads(p.read_text(encoding="utf-8")))
    except OSError as e:
        raise ValueError(f"cannot read {p}: {e.strerror}") from e
    except ValueError as e:  # JSON and pydantic
        raise ValueError(f"{p}: {e}") from e


def heights(b: Building, rooms: list[Any]) -> tuple[list[float], list[str]]:
    """(z of each floor [m], problems)."""
    zs, bad = [0.0], []
    for f, room, above in zip(b.floors, rooms, rooms[1:]):
        need = max(w.height for w in RoomGeometry(room).walls) + room.wall_thickness + above.wall_thickness + SPARE
        need = math.ceil(need * 100 - 1e-6) / 100
        if f.height is not None and f.height < need - 1e-9:
            bad.append(f"floor {f.name}: height {f.height} m is too low, its walls and ceiling need {need} m")
        zs.append(round(zs[-1] + (f.height or need), 4))
    return zs, bad


def elevators(b: Building, rooms: list[Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """The elevators with the floors they serve, and what is wrong with them (each problem names the floor).
    A row: {id, center, yaw, size, height, floors: [{index, name, wall, door_width}]} (elevator.car_frame's frame)."""
    from agentic_sim_world_gen.layout.validate import overlap_depth

    geoms = [RoomGeometry(r) for r in rooms]
    bad: list[str] = []
    found: dict[str, list[tuple[int, Any, Any]]] = {}
    for k, g in enumerate(geoms):
        for w, o in elevator.openings(g):
            found.setdefault(o.id, []).append((k, w, o))
    out = []
    shafts: list[tuple[str, Any, int, int]] = []  # id, outline, lowest and highest floor served
    for oid, at in found.items():
        names = [b.floors[k].name for k, _, _ in at]
        if len(at) < 2:
            bad.append(f"elevator {oid} is only on floor {names[0]}: give another floor an opening of style elevator "
                       "with this id")
            continue
        frames = [elevator.car_frame(geoms[k], w, o) for k, w, o in at]
        first = frames[0]
        for (k, w, o), name, f in zip(at, names, frames):
            off = math.dist(first["center"], f["center"])
            turn = abs((f["yaw"] - first["yaw"] + 180.0) % 360.0 - 180.0)
            if off > SAME or turn > 0.1 or f["size"] != first["size"]:
                bad.append(f"elevator {oid}: on floor {name} the car would be {off:.3f} m away from floor {names[0]}'s, "
                           f"turned by {turn:.0f} deg, size {f['size']} against {first['size']}; move the opening "
                           "(or the wall) so that they are the same")
            z = geoms[k].ground_z(elevator.landing(geoms[k], w, o, 0.0))
            if abs(z) > SAME:
                bad.append(f"elevator {oid}: floor {name} is {z:.2f} m high in front of the door; it must be 0")
        for k, g in enumerate(geoms):
            x0, y0, x1, y1 = g.slab
            if (d := overlap_depth(first["outline"], [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])) > SAME:
                bad.append(f"elevator {oid}: its shaft would go {d:.2f} m into floor {b.floors[k].name}; put it on an "
                           "outside wall that no floor reaches past")
        low, high = at[0][0], at[-1][0]
        for other, outline, lo, hi in shafts:
            if low <= hi and lo <= high and (d := overlap_depth(first["outline"], outline)) > SAME:
                bad.append(f"elevator {oid}: its shaft would go {d:.2f} m into that of elevator {other}; move one of them")
        shafts.append((oid, first["outline"], low, high))
        out.append({"id": oid, "center": first["center"], "yaw": first["yaw"], "size": first["size"],
                    "height": max(o.resolved(w.height)[1] for _, w, o in at) + elevator.CAR_HEAD,
                    "floors": [{"index": k, "name": n, "wall": w.id, "door_width": f["door_width"]}
                               for (k, w, _), n, f in zip(at, names, frames)]})
    if not found:
        bad.append("no elevator: give a door on an outside wall of each floor style elevator and the same id")
    return out, bad


def check(b: Building, rooms: list[Any]) -> dict[str, Any]:
    """{z: [m per floor], elevators, problems} for the floors' rooms (Room, in b.floors order)."""
    bad = [f"floor {f.name} is outdoors; only rooms can be stacked" for f, r in zip(b.floors, rooms) if r.outdoor]
    bad += [f"floor {f.name} has a site around it; only the lowest floor can" for f, r in zip(b.floors[1:], rooms[1:])
            if not r.outdoor and r.site is not None]
    if bad:
        return {"z": [], "elevators": [], "problems": bad}
    zs, low = heights(b, rooms)
    lifts, wrong = elevators(b, rooms)
    return {"z": zs, "elevators": lifts, "problems": low + wrong}
