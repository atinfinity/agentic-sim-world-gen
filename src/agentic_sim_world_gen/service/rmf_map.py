"""service: a scene or a building as an Open-RMF building map. The rules are in agentic_sim_world_gen.rmf_map."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import building as _b
from agentic_sim_world_gen import elevator, nav
from agentic_sim_world_gen import rmf_map as _r
from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.layout.room import RoomGeometry
from agentic_sim_world_gen.ros2_pkg import normalize_name
from agentic_sim_world_gen.service.isaac import NAV_DIR, _nav_args

PX = 1600  # the pictures' long side, about
LEVEL = "L1"  # the only level of a single scene


def _floor(d: Path) -> dict[str, Any]:
    """What nav_map found on this floor: {scene, places, grid, rep, robot, fresh}. ValueError without a map."""
    from agentic_sim_world_gen.preview.page import scene_hash

    out = d / NAV_DIR
    try:
        places = [(p["name"], (float(p["x"]), float(p["y"]))) for p in json.loads((out / "places.json").read_text())["places"]]
        made = json.loads((out / "nav.json").read_text()).get("made_from")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"no usable {out / 'places.json'} and nav.json; run nav_map on {d} first") from e
    args = _nav_args(out)
    if "robot_radius" not in args:
        raise ValueError(f"{out / 'nav.json'} does not say the robot's size; run nav_map on {d} again")
    s = core.load(d)
    robot = nav.Robot(radius=args["robot_radius"], **{to: args[k] for k, to in (("robot_height", "height"),
                      ("min_height", "min_height"), ("step", "step")) if k in args})
    g, _ = nav.build(s, robot, args.get("resolution", nav.RESOLUTION))
    rep = nav.reach(g, s, robot, args.get("start"))
    ok, keep = rep["_center"], nav.masks(g, s).get("keepout")
    if keep:  # Nav2 does not drive there either
        ok = [[v and m != nav.OCCUPIED for v, m in zip(row, mask)] for row, mask in zip(ok, keep[0].cells)]
    return {"places": places, "grid": g, "rep": rep, "ok": ok, "robot": robot,
            "geom": RoomGeometry(s.spec.room), "fresh": made == scene_hash(d)}


def rmf_map(path: str | Path, with_doors: bool = True) -> dict[str, Any]:
    """Write the Open-RMF building map of a scene (<scene>/nav/<name>.building.yaml) or, when `path` is a
    building.json or a folder with one, of the building (<building>/<name>.building.yaml: a level per floor and its
    elevators as lifts; the places and doors get the floor's name in front), and a picture of each level's lanes.
    with_doors=False leaves the automatic doors out: RMF then drives through them without asking a door adapter."""
    try:
        from agentic_sim_world_gen.usd.door import prim_name
    except ImportError:
        return {"ok": False, "error": "rmf_map needs pxr; install usd-core (the `usd` extra)"}
    p = Path(path).expanduser()
    whole = p.name == "building.json" or (p / "building.json").exists()
    lifts: list[dict[str, Any]] = []
    try:
        if whole:
            root, b = _b.load(p)
            name, start = normalize_name(b.name), b.start
            dirs = {f.name: core._resolved_path(root / f.scene).parent for f in b.floors}
            chk = _b.check(b, [core.load(d).spec.room for d in dirs.values()])
            if chk["problems"]:
                return {"ok": False, "error": "; ".join(chk["problems"]), "problems": chk["problems"]}
            zs, lifts, out = chk["z"], chk["elevators"], root
        else:
            d = core._resolved_path(p).parent
            name, start, dirs, zs, out = normalize_name(d.resolve().name), LEVEL, {LEVEL: d}, [0.0], d / NAV_DIR
        floors = {n: _floor(d) for n, d in dirs.items()}
    except (ValueError, FileNotFoundError) as e:
        return {"ok": False, "error": str(e)}

    warnings: list[str] = []
    levels, report, pictures = {}, [], {}
    for (n, f), z in zip(floors.items(), zs):
        pre, say = (f"{n}_", f"floor {n}: ") if whole else ("", "")
        geom, g = f["geom"], f["grid"]
        if not f["fresh"]:
            warnings.append(f"{say}nav/ was made from another version of the scene; run nav_map and this again")
        ways = elevator.openings(geom)
        if ways and not whole:
            warnings.append(f"elevator {', '.join(o.id for _, o in ways)} is left out: it needs a building "
                            "(run this on the building.json)")
        stops = {o.id: (elevator.landing(geom, w, o, f["robot"].radius), elevator.car_frame(geom, w, o)["center"])
                 for w, o in ways} if whole else {}
        places = [(pre + name_, at) for name_, at in f["places"]]
        net, rep = _r.lanes(g, f["ok"], places + [(None, land) for land, _ in stops.values()], _r.doors(geom) if with_doors else [],
                            f["robot"].radius)
        for oid, (land, car) in stops.items():
            if not _r.car_lane(net, land, car):
                warnings.append(f"{say}no lane into elevator {oid}: a robot of radius {f['robot'].radius} m does not "
                                "get from the front of its door into the car")
        if rep["lost"]:
            warnings.append(f"{say}the robot cannot stand at {', '.join(rep['lost'])} (or it is a keepout area): left out")
        if rep["close"]:
            warnings.append(f"{say}no room to begin the lane through {', '.join(pre + n for n in rep['close'])} clear of the "
                            "door: RMF may send the robot into the doorway before it asks for the door")
        for a, twin in rep["same"]:
            warnings.append(f"{say}{a} is at the same spot as {twin or 'the front of an elevator'}: left out")
        if len(rep["groups"]) > 1:
            warnings.append(f"{say}the lanes are in {len(rep['groups'])} parts with no way between them: "
                            + " | ".join(", ".join(x or "elevator" for x in part) for part in rep["groups"]))
        if not net.edges:
            warnings.append(f"{say}no lane: RMF needs two places or more (nav/places.json)")
        levels[n] = lv = _r.level(net, geom, z, pre, with_doors)
        report.append({"name": n, "elevation": z, "places": len(net.names) - sum(v is None for v in net.names.values()),
                       "lanes": len(lv["lanes"]), "doors": [d[2]["name"][1] for d in lv["doors"]]})
        im = nav.image(g, f["rep"], PX)
        _r.draw(im, g, lv, max(1, PX // max(g.nx, g.ny)))
        pictures[out / (f"rmf_map_{n}.png" if whole else "rmf_map.png")] = im
    from agentic_sim_world_gen import atomic
    used = {"Looks"}  # as in usd/building.py: the <id> of ros_run.py's /elevators/<id>/
    lift_rows = {prim_name(r["id"], used): _r.lift(r, start) for r in lifts}
    dest = out / f"{name}.building.yaml"
    atomic.write(dest, _r.dump(name, levels, lift_rows, start))
    for file, im in pictures.items():
        im.save(file)
    n_doors = sum(len(r["doors"]) for r in report)
    return {"ok": True, "name": name, "levels": report, "lifts": list(lift_rows),
            "files": {"building_yaml": str(dest), **{f"png_{r['name']}": str(x) for r, x in zip(report, pictures)}},
            "summary": f"{name}: {len(levels)} level(s), {sum(r['places'] for r in report)} place(s), "
                       f"{sum(r['lanes'] for r in report)} lane(s), {n_doors} door(s), {len(lifts)} lift(s) -> {dest}",
            **({"warnings": warnings} if warnings else {})}
