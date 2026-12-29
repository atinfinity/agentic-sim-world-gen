"""Drawers and doors that a robot can open: what the .json beside the MoveIt scene says of them, which springs compose
takes away, and the place on its joint that ros_run.py finds for a pose. No network, no Isaac Sim."""

import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

pytest.importorskip("pxr")
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics
from test_moveit_scene import composed, cube, fake, read  # noqa: F401

from agentic_sim_world_gen import service
from agentic_sim_world_gen.usd import moving_parts, reset_parts


def _ros_run():
    spec = importlib.util.spec_from_file_location("ros_run", Path(__file__).resolve().parents[1] / "scripts/isaac/ros_run.py")
    rr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rr)
    return rr


def body(st, path, at, size):
    x = UsdGeom.Xform.Define(st, path)
    x.AddTranslateOp().Set(Gf.Vec3d(*at))
    UsdPhysics.RigidBodyAPI.Apply(x.GetPrim())
    cube(st, f"{path}/Box", (0, 0, 0), size)
    return path


def joint(st, path, cls, b0, b1, axis, lo, hi, at=(0, 0, 0)):
    j = cls.Define(st, path)
    for rel, b in ((j.CreateBody0Rel(), b0), (j.CreateBody1Rel(), b1)):
        rel.SetTargets([Sdf.Path(b)] if b else [])
    if cls is not UsdPhysics.FixedJoint:
        j.CreateAxisAttr(axis)
        j.CreateLowerLimitAttr(lo)
        j.CreateUpperLimitAttr(hi)
    j.CreateLocalPos0Attr(Gf.Vec3f(*at))
    return j


def chest(st, top="/World/Objects/chest/Asset"):
    """At (2, 1), turned by 90 deg: a drawer that opens along the chest's -y, a door hinged at its left, a button."""
    x = UsdGeom.Xform.Define(st, "/World/Objects/chest")
    x.AddTranslateOp().Set(Gf.Vec3d(2, 1, 0))
    x.AddRotateZOp().Set(90)
    main = body(st, f"{top}/Main", (0, 0, 0.5), (0.8, 0.4, 1))
    drawer = body(st, f"{top}/Drawer", (0, -0.21, 0.8), (0.7, 0.02, 0.2))
    knob = body(st, f"{top}/Knob", (0, -0.24, 0.8), (0.03, 0.03, 0.03))
    door = body(st, f"{top}/Door", (0, -0.21, 0.3), (0.7, 0.02, 0.5))
    button = body(st, f"{top}/Button", (0.3, -0.21, 0.95), (0.02, 0.02, 0.02))
    joint(st, f"{top}/J0", UsdPhysics.FixedJoint, "/World/Objects/chest", main, None, 0, 0)
    joint(st, f"{top}/J1", UsdPhysics.PrismaticJoint, main, drawer, "Y", -0.3, 0)
    joint(st, f"{top}/J2", UsdPhysics.FixedJoint, drawer, knob, None, 0, 0)
    joint(st, f"{top}/J3", UsdPhysics.RevoluteJoint, main, door, "Z", -90, 0, (-0.35, -0.2, -0.2))
    joint(st, f"{top}/J4", UsdPhysics.PrismaticJoint, main, button, "Y", 0, 0.01)
    return top


def test_what_moves_is_in_the_file_beside_the_scene(tmp_path):
    d = composed(tmp_path)
    st = Usd.Stage.Open(str(d / "scene.usda"))
    top = chest(st)
    st.Save()
    r = service.moveit_scene(d)
    assert r["ok"] and [m["name"] for m in r["moving"]] == ["Drawer", "Door"] and "triangles" not in r["moving"][0]
    drawer, door = json.loads((d / "moveit" / "my_room.json").read_text())["moving"]
    assert (drawer["object"], drawer["path"], drawer["kind"], drawer["opens"]) == ("chest", f"{top}/Drawer", "slide", 0.3)
    assert drawer["axis"] == pytest.approx([1, 0, 0])  # -y of the chest, in the scene
    pts, tris = read(d / "moveit" / "my_room.scene")[1]["chest"]

    def heights(row):
        own = [pts[i][2] for a, b in row["triangles"] for t in tris[a:b] for i in t]
        return sum(b - a for a, b in row["triangles"]), min(own), max(own)

    assert heights(drawer) == (24, pytest.approx(0.7), pytest.approx(0.9))  # the knob goes with it
    assert heights(door) == (12, pytest.approx(0.05), pytest.approx(0.55))
    assert door["kind"] == "turn" and door["opens"] == 90
    assert door["axis"] == pytest.approx([0, 0, -1]) and door["at"][:2] == pytest.approx([2.2, 0.65])
    # by the right hand about this axis the free end goes out of the chest (+x)
    free = Gf.Vec3d(2.21, 1.35, 0) - Gf.Vec3d(*door["at"][:2], 0)
    assert Gf.Rotation(Gf.Vec3d(*door["axis"]), 45).TransformDir(free)[0] > 0.4
    # in the frame of an arm at (3, 1) that looks at the chest
    assert service.moveit_scene(d, at=[3, 1, 0.5, 180])["ok"]
    drawer, door = json.loads((d / "moveit" / "my_room.json").read_text())["moving"]
    assert drawer["axis"] == pytest.approx([-1, 0, 0]) and door["at"] == pytest.approx([0.8, 0.35, -0.2])


def test_which_side_of_a_joint_moves():
    st = Usd.Stage.CreateInMemory()
    a, b = (body(st, f"/World/Objects/o/{n}", (0, 0, 0), (1, 1, 1)) for n in "AB")
    j = joint(st, "/World/Objects/o/J", UsdPhysics.PrismaticJoint, a, b, "X", 0, 0.3)
    (row,) = moving_parts.read(st)
    assert row["path"] == b and row["axis"] == (1, 0, 0)
    fixed = joint(st, "/World/Objects/o/F", UsdPhysics.FixedJoint, None, b, None, 0, 0)
    (row,) = moving_parts.read(st)  # b is the one that is fastened
    assert row["path"] == a and row["axis"] == (-1, 0, 0) and row["opens"] == pytest.approx(0.3)
    joint(st, "/World/Objects/o/G", UsdPhysics.FixedJoint, None, a, None, 0, 0)
    assert moving_parts.read(st) == []
    fixed.CreateJointEnabledAttr(False)
    assert len(moving_parts.read(st)) == 1
    j.GetUpperLimitAttr().Set(math.inf)
    assert moving_parts.read(st) == []


@pytest.mark.parametrize("cls, axis, lo, hi, up, metres, want", [
    (UsdPhysics.PrismaticJoint, "Y", -0.3, 0, "Z", 1, True), (UsdPhysics.PrismaticJoint, "Z", 0, 0.3, "Z", 1, False),
    (UsdPhysics.PrismaticJoint, "Y", 0, 0.3, "Y", 1, False), (UsdPhysics.PrismaticJoint, "X", 0, 4, "Z", 0.01, None),
    (UsdPhysics.PrismaticJoint, "X", 0, 30, "Z", 0.01, True), (UsdPhysics.RevoluteJoint, "Z", 0, 90, "Z", 1, True),
    (UsdPhysics.RevoluteJoint, "X", 0, 90, "Z", 1, False), (UsdPhysics.RevoluteJoint, "Z", 0, 20, "Z", 1, None),
    (UsdPhysics.RevoluteJoint, "Z", -math.inf, math.inf, "Z", 1, None)])
def test_what_stays_where_it_is_left(cls, axis, lo, hi, up, metres, want):
    """Not a lid or a lift, which would fall, and not a button."""
    st = Usd.Stage.CreateInMemory()
    how = reset_parts.opens(joint(st, "/J", cls, None, None, axis, lo, hi).GetPrim(), up, metres)
    assert (how and how[3]) is want


@pytest.mark.parametrize("cls, value", [(UsdPhysics.PrismaticJoint, -0.2), (UsdPhysics.RevoluteJoint, 1.2)])
def test_the_place_on_the_joint_of_a_pose(cls, value):
    rr = _ros_run()
    st = Usd.Stage.CreateInMemory()
    a, b = (body(st, f"/{n}", (0, 0, 0), (1, 1, 1)) for n in "AB")
    j = joint(st, "/J", cls, a, b, "Y", -2, 2, (0.1, 0.2, 0.3))
    j.CreateLocalPos1Attr(Gf.Vec3f(-0.4, 0, 0.1))
    turn = Gf.Quatf(Gf.Rotation(Gf.Vec3d(1, 2, 3), 40).GetQuat())
    j.CreateLocalRot0Attr(turn)
    j.CreateLocalRot1Attr(turn)
    frame = [Gf.Matrix4d(Gf.Rotation(Gf.Quatd(turn)), Gf.Vec3d(*p)) for p in ((0.1, 0.2, 0.3), (-0.4, 0, 0.1))]
    slide = cls is UsdPhysics.PrismaticJoint
    moved = Gf.Matrix4d().SetTranslate((0, value, 0)) if slide else Gf.Matrix4d().SetRotate(Gf.Rotation(Gf.Vec3d(0, 1, 0), math.degrees(value)))
    parent = Gf.Matrix4d(Gf.Rotation(Gf.Vec3d(0, 0, 1), 70), Gf.Vec3d(3, 4, 5))
    child = frame[1].GetInverse() * moved * frame[0] * parent
    assert rr.joint_value(j.GetPrim(), parent, child) == pytest.approx((value, 0, 0), abs=1e-5)
    # 0.1 m across the axis
    across = frame[1].GetInverse() * moved * Gf.Matrix4d().SetTranslate((0.1, 0, 0)) * frame[0] * parent
    assert rr.joint_value(j.GetPrim(), parent, across) == pytest.approx((value, 0.1, 0), abs=1e-5)


@pytest.mark.parametrize("cls, lo, hi, ask, want", [
    (UsdPhysics.PrismaticJoint, 0, 0.3, 0.2, 0.2), (UsdPhysics.PrismaticJoint, 0, 0.3, 0.31, 0.3), (UsdPhysics.PrismaticJoint, 0, 0.3, 1.0, "ends before"),
    (UsdPhysics.RevoluteJoint, -90, 0, -60, -60), (UsdPhysics.RevoluteJoint, -90, 0, 60, "ends before"),
    (UsdPhysics.RevoluteJoint, 0, 200, 185, 185), (UsdPhysics.RevoluteJoint, -200, 200, 170, 170),
    (UsdPhysics.RevoluteJoint, 0, 360, -1, 0), (UsdPhysics.PrismaticJoint, 0, 0.3, None, "does not let it")])
def test_a_pose_is_set_on_the_joint(cls, lo, hi, ask, want):
    rr = _ros_run()
    st = Usd.Stage.CreateInMemory()
    a, b = (body(st, f"/{n}", (0, 0, 0), (1, 1, 1)) for n in "AB")
    UsdPhysics.ArticulationRootAPI.Apply(st.GetPrimAtPath(a))
    joint(st, "/J", cls, a, b, "Z", lo, hi)
    slide = cls is UsdPhysics.PrismaticJoint
    unit = 1 if slide else math.radians(1)
    did = {}

    def arr(v):
        return NS(numpy=lambda: np.array(v, dtype=float), device="cpu")

    art = NS(count=1, link_paths=[[a, b]], dof_paths=[["/other", "/J"]], get_link_transforms=lambda: arr([[[3, 0, 0, 0, 0, 0, 1], [0] * 7]]),
             get_dof_limits=lambda: arr([[[-9, 9], [lo * unit, hi * unit]]]), get_dof_positions=lambda: arr([[7, 0]]),
             get_dof_velocities=lambda: arr([[8, 5]]), set_dof_positions=lambda v, i: did.update(at=(v, i)), set_dof_velocities=lambda v, i: did.update(speed=(v, i)))
    half = 0 if slide or ask is None else math.radians(ask) / 2
    pose = NS(position=NS(x=3 if ask is not None else 3.1, y=0, z=ask if slide and ask else 0), orientation=NS(x=0, y=0, z=math.sin(half), w=math.cos(half)))
    r = rr.set_joint(st, NS(create_articulation_view=lambda p: art), b, pose, lambda v, kind, device: np.array(v).tolist())
    if isinstance(want, str):
        assert want in r and not did
    else:
        assert r == "" and did["at"] == ([[7, pytest.approx(want * unit)]], [0]) and did["speed"] == ([[8, 0]], [0])
    view = NS(create_articulation_view=lambda p: art)
    assert rr.set_joint(st, view, a, pose, None) is None  # what the part is on
    art.link_paths = [[b, a]]
    assert "physics:body0" in rr.set_joint(st, view, a, pose, None)  # the part itself, on a joint drawn the other way round


def test_what_compose_has_switched_off_does_not_open():
    st = Usd.Stage.CreateInMemory()
    a, b = (body(st, f"/World/Objects/o/{n}", (0, 0, 0), (1, 1, 1)) for n in "AB")
    joint(st, "/World/Objects/o/J", UsdPhysics.PrismaticJoint, a, b, "X", 0, 0.3)
    assert moving_parts.read(st)
    for p in (a, b):
        UsdPhysics.RigidBodyAPI(st.GetPrimAtPath(p)).CreateRigidBodyEnabledAttr(False)
    assert moving_parts.read(st) == []


def test_the_arm_starts_at_home_with_play():
    """The asset's own joint positions stretch the arm out: inside the furniture that the robot stands in front of."""
    rr = _ros_run()
    stage = Usd.Stage.CreateInMemory()
    robot = stage.DefinePrim("/World/Robot")
    turn = UsdPhysics.RevoluteJoint.Define(stage, "/World/Robot/link0/panda_joint2").GetPrim()
    slide = UsdPhysics.PrismaticJoint.Define(stage, "/World/Robot/hand/panda_finger_joint1").GetPrim()
    wheel = UsdPhysics.RevoluteJoint.Define(stage, "/World/Robot/base/wheel").GetPrim()
    other = UsdPhysics.RevoluteJoint.Define(stage, "/World/Other/panda_joint2").GetPrim()
    rr.start_joints(robot, {"panda_joint2": -0.8, "panda_finger_joint1": 0.04})
    for joint, kind, value in ((turn, "angular", math.degrees(-0.8)), (slide, "linear", 0.04)):
        assert f"PhysicsJointStateAPI:{kind}" in joint.GetMetadata("apiSchemas").GetAddedOrExplicitItems()  # not a schema of usd-core
        assert joint.GetAttribute(f"state:{kind}:physics:position").Get() == pytest.approx(value)
        assert joint.GetAttribute(f"drive:{kind}:physics:targetPosition").Get() == pytest.approx(value)
    for joint in (wheel, other):
        assert not joint.HasAttribute("state:angular:physics:position")
