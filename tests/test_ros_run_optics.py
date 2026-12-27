"""--optics of ros_run.py: /scan rays pass through glass and bounce off mirrors."""

import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "isaac" / "ros_run.py"
spec = importlib.util.spec_from_file_location("ros_run", SCRIPT)
rr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rr)


def world(*planes, robot=None):
    """cast() over planes x = c ("glass", 2.0) facing -X/+X, or y = c for a name ending in "_y"; `robot` is a plane met only with own=True."""

    def cast(o, d, length, own, skip):
        hits = []
        for name, c in [*planes, *([("robot", robot)] if own and robot is not None else [])]:
            a = int(name.endswith("_y"))
            if abs(d[a]) > 1e-9:
                t = (c - o[a]) / d[a]
                if name + str(c) not in skip and 0 < t <= length:
                    hits.append((t, name + str(c), tuple(-math.copysign(1, d[a]) * (i == a) for i in range(3))))
        return min(hits) if hits else None

    return cast


def kind(path):
    return next((k for k in ("glass", "mirror") if path.startswith(k)), "")


def ray(deg=0.0):
    a = math.radians(deg)
    return np.array([math.cos(a), math.sin(a), 0.0])


def test_plain_wall_and_nothing():
    assert rr.trace((0, 0, 0), ray(), 10, world(("wall", 3.0)), kind, 0) == pytest.approx(3.0)
    assert rr.trace((0, 0, 0), ray(), 2, world(("wall", 3.0)), kind, 0) == math.inf


def test_glass_is_passed_and_the_wall_behind_is_seen():
    w = world(("glass", 2.0), ("glass", 2.03), ("wall", 5.0))
    assert rr.trace((0, 0, 0), ray(), 10, w, kind, 0) == pytest.approx(5.0, abs=1e-6)
    assert rr.trace((0, 0, 0), ray(), 4, w, kind, 0) == math.inf


def test_glass_is_seen_near_its_normal():
    w = world(("glass", 2.0), ("wall", 5.0))
    assert rr.trace((0, 0, 0), ray(3), 10, w, kind, 5) == pytest.approx(2.0 / math.cos(math.radians(3)))
    assert rr.trace((0, 0, 0), ray(20), 10, w, kind, 5) == pytest.approx(5.0 / math.cos(math.radians(20)), abs=1e-6)


def test_mirror_shows_what_is_in_front_of_it_as_if_behind():
    w = world(("mirror", 2.0), ("back", -1.0))
    assert rr.trace((0, 0, 0), ray(), 10, w, kind, 0) == pytest.approx(5.0, abs=2e-3)


def test_robot_sees_itself_in_the_mirror():
    w = world(("mirror", 2.0), ("back", -1.0), robot=0.1)
    assert rr.trace((0, 0, 0), ray(), 10, w, kind, 0) == pytest.approx(3.9, abs=2e-3)


def test_two_mirrors_end():
    assert rr.trace((0, 0, 0), ray(), 1e6, world(("mirror", 1.0), ("mirror", -1.0)), kind, 0) == math.inf


def test_an_oblique_ray_leaves_the_mirror_at_the_same_angle():
    w = world(("mirror", 2.0), ("back", -1.0), ("side_y", 3.0))
    # 45 degrees: 2 m to the mirror at y = 2, then back towards -X and on to y = 3; straight back would never meet it
    assert rr.trace((0, 0, 0), ray(45), 10, w, kind, 0) == pytest.approx(3 * math.sqrt(2), abs=3e-3)


def test_a_pane_is_passed_again_on_the_way_back_and_can_be_seen_then():
    w = world(("glass", 1.0), ("mirror", 2.0), ("back", -1.0))
    assert rr.trace((0, 0, 0), ray(), 10, w, kind, 0) == pytest.approx(5.0, abs=3e-3)
    met = []

    def cast(o, d, length, own, skip):
        met.append(set(skip))
        return w(o, d, length, own, skip)

    rr.trace((0, 0, 0), ray(), 10, cast, kind, 0)
    assert met[1] and not met[2]  # behind the pane it is left out, after the mirror it is there again


@pytest.mark.parametrize(("panes", "length"), [(8, 20.0), (9, math.inf)])
def test_eight_panes_are_the_limit(panes, length):
    w = world(*(("glass", 1.0 + i) for i in range(panes)), ("wall", 20.0))
    assert rr.trace((0, 0, 0), ray(), 30, w, kind, 0) == pytest.approx(length, abs=1e-6)


def test_a_ray_that_starts_inside_a_pane_does_not_see_it():
    def cast(o, d, length, own, skip):  # PhysX: distance 0 and a normal against the ray
        return (5.0, "wall", (-1, 0, 0)) if "glass" in skip else (0.0, "glass", tuple(-d))

    assert rr.trace((0, 0, 0), ray(40), 10, cast, kind, 5) == pytest.approx(5.0)


def test_the_colliders_that_are_glass_or_mirror(capsys):
    pytest.importorskip("pxr")
    from pxr import Sdf, Usd, UsdGeom, UsdPhysics

    stage = Usd.Stage.CreateInMemory()

    def cube(path, collider=True, tag=None):
        p = UsdGeom.Cube.Define(stage, path).GetPrim()
        if collider:
            UsdPhysics.CollisionAPI.Apply(p)
        if tag:
            p.CreateAttribute(rr.OPTICS_ATTR, Sdf.ValueTypeNames.Token).Set(tag)
        return p

    UsdGeom.Xform.Define(stage, "/W/Door").GetPrim().SetCustomDataByKey("agentic_sim_world_gen:door", {"opening": "d"})
    cube("/W/Door/Panel_L/Collider", tag="glass")
    metal = cube("/W/Door/Panel_L/Frame_T", collider=False)
    UsdGeom.Xform.Define(stage, "/W/Hall").GetPrim().CreateAttribute(rr.OPTICS_ATTR, Sdf.ValueTypeNames.Token).Set("mirror")
    cube("/W/Hall/A")
    cube("/W/Hall/B", tag="glass")
    other = cube("/W/Hall/Frame_x", collider=False)
    cube("/W/Bare", collider=False, tag="glass")
    cube("/W/Typo", tag="glas")
    assert rr.optical(stage) == {"/W/Door/Panel_L/Collider": "glass", "/W/Hall/A": "mirror", "/W/Hall/B": "glass"}
    assert metal.HasAPI(UsdPhysics.CollisionAPI) and not other.HasAPI(UsdPhysics.CollisionAPI)
    err = capsys.readouterr().err
    assert "/W/Bare" in err and "/W/Typo" in err and "/W/Hall" not in err


class Query:
    """PhysX scene query over (distance, collider, rigid body), reported in no order, as raycast_all does."""

    def __init__(self, *hits):
        self.hits = hits

    def raycast_all(self, o, d, length, report):
        assert all(type(v) is float for v in (*o, *d, length))
        for dist, col, body in self.hits:
            if dist <= length and not report(
                    SimpleNamespace(distance=dist, collision=col, rigid_body=body, normal=(-1.0, 0.0, 0.0))):
                return


def test_the_nearest_hit_that_is_not_the_robot_or_a_passed_pane():
    sq = Query((3.0, "/W/Wall", ""), (0.1, "/World/Robot/base/col", "/World/Robot/base"), (1.0, "/W/Pane", ""),
               (9.0, "/W/Far", ""))

    def near(own=False, skip=(), length=5):
        h = rr.nearest_hit(sq, "/World/Robot", np.zeros(3), np.array([1, 0, 0]), length, own, set(skip))
        return h

    assert near() == (1.0, "/W/Pane", (-1.0, 0.0, 0.0))
    assert near(skip=["/W/Pane"])[:2] == (3.0, "/W/Wall")
    assert near(own=True)[:2] == (0.1, "/World/Robot/base/col")
    assert near(skip=["/W/Pane"], length=2) is None


def test_a_door_in_an_instance_says_that_its_frame_is_missed(capsys):
    pytest.importorskip("pxr")
    from pxr import Sdf, Usd, UsdGeom, UsdPhysics

    stage = Usd.Stage.CreateInMemory()
    UsdGeom.Xform.Define(stage, "/Src/Door").GetPrim().SetCustomDataByKey("agentic_sim_world_gen:door", {"opening": "d"})
    pane = UsdGeom.Cube.Define(stage, "/Src/Door/Panel_L/Collider").GetPrim()
    UsdPhysics.CollisionAPI.Apply(pane)
    pane.CreateAttribute(rr.OPTICS_ATTR, Sdf.ValueTypeNames.Token).Set("glass")
    UsdGeom.Cube.Define(stage, "/Src/Door/Panel_L/Frame_T")
    w = stage.DefinePrim("/W/A", "Xform")
    w.GetReferences().AddInternalReference("/Src")
    w.SetInstanceable(True)
    assert rr.optical(stage)["/W/A/Door/Panel_L/Collider"] == "glass"
    assert "/W/A/Door/Panel_L/Frame_T is in an instance" in capsys.readouterr().err


def test_masks_written_anew_leave_nothing_of_the_old_ones(tmp_path):
    from agentic_sim_world_gen import nav

    g = nav.Grid(0, 0, 0.05, 2, 2, [[nav.FREE] * 2 for _ in range(2)], source="keepout")
    (tmp_path / "nav.json").write_text(json.dumps({"files": {"pgm": "map.pgm"}}))
    nav.write_masks({"keepout": (g, {"cells": 0}), "speed": (g, {"zones": []})}, tmp_path)
    nav.write_masks({"keepout": (g, {"cells": 1})}, tmp_path)
    j = json.loads((tmp_path / "nav.json").read_text())
    assert j["files"] == {"pgm": "map.pgm", "keepout_pgm": "keepout_mask.pgm", "keepout_yaml": "keepout_mask.yaml"}
    nav.write_masks({}, tmp_path)
    assert json.loads((tmp_path / "nav.json").read_text()) == {"files": {"pgm": "map.pgm"}}
    assert "speed" not in j and j["keepout"] == {"cells": 1} and not (tmp_path / "speed_mask.pgm").exists()
