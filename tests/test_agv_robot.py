"""iw.hub, an AGV whose root is at its axle and that lifts a cart."""

import ast
import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics
from test_arm_robot import Art, inner, run_inner
from test_robot_layer import scene  # noqa: F401  (fixture)

from agentic_sim_world_gen import footprint, service
from agentic_sim_world_gen.usd.robot import ROBOTS

ISAAC = Path(__file__).resolve().parent.parent / "scripts" / "isaac"
SPEC = ROBOTS["iw_hub"]


@pytest.fixture(scope="module")
def rr():
    spec = importlib.util.spec_from_file_location("ros_run_agv", ISAAC / "ros_run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_it_stands_on_its_wheels(scene, rr):  # noqa: F811
    r = service.add_robot(scene, model="iw_hub", pose=(1.5, 1.5, 0.0), others=[(3.0, 3.0, 0.0)], force=True)
    assert r["ok"], r
    info = json.loads((scene / "ros" / "robot.json").read_text())
    assert info["pose"]["z"] == pytest.approx(0.01 + SPEC["drive"]["wheel_radius"])
    (other,) = info["others"]
    assert other["pose"]["z"] == info["pose"]["z"] and other["topics"]["lift_command"] == "/robot2/lift/command"
    assert info["lift"] == SPEC["lift"] and rr.load_robot(scene / "ros" / "robot.usda")["lift"] == SPEC["lift"]
    del info["lift"]["speed"], info["topics"]["lift_position"]
    (scene / "ros" / "robot.json").write_text(json.dumps(info))
    with pytest.raises(ValueError, match=r"lacks lift.speed, topics.lift_position"):
        rr.load_robot(scene / "ros" / "robot.usda")


def test_its_frames_are_added(scene):  # noqa: F811
    """The asset has no base_link and no base_scan; its own links stay overs."""
    assert service.add_robot(scene, model="iw_hub", pose=(1.5, 1.5, 0.0), camera=True, force=True)["ok"]
    layer = Sdf.Layer.FindOrOpen(str(scene / "ros" / "robot.usda"))
    assert layer.GetPrimAtPath("/World/Robot/chassis").specifier == Sdf.SpecifierOver
    at = {}
    for name in ("base_link", "base_scan"):
        prim = layer.GetPrimAtPath(f"/World/Robot/chassis/{name}")
        assert prim.specifier == Sdf.SpecifierDef and prim.typeName == "Xform"
        at[name] = layer.GetAttributeAtPath(f"{prim.path}.xformOp:translate").default
    assert at["base_link"][2] == -SPEC["root_z"]  # on the ground
    assert at["base_scan"][2] - at["base_link"][2] == pytest.approx(SPEC["lidar"]["z"])


def test_its_size():
    assert footprint.problem(SPEC["footprint"], SPEC["radius"]) is None
    (cx, cy, cz), (a, b) = SPEC["lift"]["plate"]["centre"], SPEC["lift"]["plate"]["size"]
    xs, ys = [p[0] for p in SPEC["footprint"]], [p[1] for p in SPEC["footprint"]]
    assert min(xs) <= cx - a / 2 and cx + a / 2 <= max(xs) and abs(cy) + b / 2 <= max(ys)
    assert cz <= SPEC["height"] and SPEC["lidar"]["z"] < cz


def test_lift_drive(rr):
    d = rr.LiftDrive(0.04, 0.02)
    assert not d.step(0.1)  # down, and it stays down
    d.command(1.0)
    assert d.goal == 0.04
    assert d.step(0.5) and d.target == pytest.approx(0.01)
    d.command(math.nan)
    for _ in range(10):
        d.step(0.5)
    assert d.target == 0.04 and not d.step(0.5)
    d.command(-1.0)
    d.step(0.5)
    assert d.target == pytest.approx(0.03)


def test_what_is_on_the_lift(rr):
    """The box that is asked about lies on the raised plate, turned with the robot; the robot itself is no load."""
    asked = []

    class Query:
        def overlap_box(self, half, at, rot, hit, _any):
            asked.append((half, at, rot))
            assert all(hit(SimpleNamespace(rigid_body=b)) for b in ("/World/Robot/lift", "", "/World/Objects/cart", "/World/Robot2/lift"))

    q = (math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5))  # 90 deg to the left
    assert rr.on_lift(Query(), SPEC["lift"], 0.04, (2.0, 1.0, 0.0), q, "/World/Robot") == {"/World/Objects/cart", "/World/Robot2/lift"}
    ((half, at, rot),) = asked
    assert half == pytest.approx((0.505, 0.325, rr.LOAD_GAP / 2)) and rot == pytest.approx((0, 0, q[3], q[0]))
    assert at == pytest.approx((2.0, 1.0 - 0.256, 0.227 + 0.04 + rr.LOAD_GAP / 2))


def test_a_ray_passes_the_load(rr):
    hits = [SimpleNamespace(collision=c, rigid_body=b, distance=d, normal=(1.0, 0.0, 0.0))
            for c, b, d in (("/leg", "/World/Objects/cart", 0.4), ("/wall", "", 2.0))]
    sq = SimpleNamespace(raycast_all=lambda o, d, length, hit: [hit(h) for h in hits])
    ray = ("/World/Robot", (0, 0, 0), (1, 0, 0), 5.0, False, set())
    assert rr.nearest_hit(sq, *ray)[1] == "/leg"
    assert rr.nearest_hit(sq, *ray, {"/World/Objects/cart"})[1] == "/wall"


def test_which_body_moves(rr):
    stage = Usd.Stage.CreateInMemory()
    root, base = (stage.DefinePrim(p, "Xform") for p in ("/World/Robot", "/World/Robot/chassis/base_link"))
    assert rr.moving_body(root, base, False) == root  # no body at all
    chassis = stage.GetPrimAtPath("/World/Robot/chassis")
    UsdPhysics.RigidBodyAPI.Apply(chassis)
    assert rr.moving_body(root, base, False) == chassis  # iw.hub
    assert rr.moving_body(root, base, True) == base  # slides
    UsdPhysics.RigidBodyAPI.Apply(root)
    assert rr.moving_body(root, base, False) == root  # the root is a body: TurtleBot3


def test_the_lift_in_a_run(rr):
    """/lift/command to the joint, /lift/position and the cart that /scan does not show, and a reset: the functions of play_world()."""
    top = json.loads(json.dumps(SPEC["topics"]))
    subs, sent, asked, awake = {}, {}, [], []

    class Node:
        def create_publisher(self, _type, topic, _qos):
            return SimpleNamespace(publish=lambda m: sent.setdefault(topic, []).append(m))

        def create_subscription(self, _type, topic, on, _qos):
            subs[topic] = on

    class Lift(Art):
        """The lift is joint 2, behind the wheels, and hangs 1 mm behind its target."""

        def set_dof_position_targets(self, p, dof_indices=None):
            assert dof_indices == [2] and awake
            awake.clear()
            self.arm = p[0][0]
            self.at = [7.0, 8.0, self.arm - 0.001]

    class Query:
        def overlap_box(self, half, at, rot, hit, _any):
            asked.append(at[2])
            hit(SimpleNamespace(rigid_body="/World/Objects/cart"))

        def raycast_all(self, o, d, length, hit):
            for body, dist in (("/World/Robot/chassis", 0.1), ("/World/Objects/cart", 0.4), ("", 2.0)):
                hit(SimpleNamespace(rigid_body=body, distance=dist, collision="/c", normal=(1.0, 0.0, 0.0)))

    def message(**fields):
        return SimpleNamespace(header=SimpleNamespace(), **fields)

    art = Lift([7.0, 8.0, 0.0])
    b = SimpleNamespace(art=art, moves=art, arm=None, lift=rr.LiftDrive(SPEC["lift"]["max"], SPEC["lift"]["speed"]), load=set(), i_lift=[2],
                        i_drive=[0, 1], n_dof=3, start=[0.0] * 3, cmd={"v": 0.0, "vy": 0.0, "w": 0.0}, targets=None, wake=lambda: awake.append(1),
                        reset={"req": False, "w0": None}, prev=None, drift=None, pos=None, path="/World/Robot", base_off=(0.0, 0.0, 0.0),
                        base_q=(1.0, 0.0, 0.0, 0.0), scan_off=(0.35, 0.0, 0.15), local=[(1.0, 0.0, 0.0)], tilt=0.0, p0=None, drop_rng=None,
                        scan_s=0.0, nscan=0, pub_scan=SimpleNamespace(publish=lambda m: sent.setdefault("/scan", []).append(m)))
    ns = {"b": b, "bots": [b], "stop": [], "arm": None, "lift": SPEC["lift"], "sliding": False, "lifts": [], "node": Node(), "top": top,
          "robot": {"radius": SPEC["radius"]}, "drive": SPEC["drive"], "st": {"t": 0.0, "k": 0}, "rclpy": SimpleNamespace(spin_once=lambda *a, **k: None),
          "apply_reset": lambda *a: None, "sq": Query(), "Float32": lambda data: SimpleNamespace(data=data), "Clock": message, "LaserScan": message,
          "pub_clock": SimpleNamespace(publish=lambda m: None), "to_time": lambda t: t, "odom_every": 10**9, "scan_every": 1, "lift_every": 1,
          "scan_rays": lambda *a: ((0.0, 0.0, 0.15), [(1.0, 0.0, 0.0)]), "n": 1, "optics": None, "rmin": 0.1, "rmax": 20.0,
          "frames": SPEC["frames"], "lidar": SPEC["lidar"], "args": SimpleNamespace(scan_drop=0.0, glass_seen_deg=0.0)}
    ns["st"]["k"] = 1  # k % odom_every is not 0: /odom is not part of this
    wired = next(n for n in ast.walk(inner("connect")) if isinstance(n, ast.If) and ast.unparse(n.test) == "b.lift")
    exec(compile(ast.Module([wired], []), "ros_run.py", "exec"), vars(rr) | ns)  # noqa: S102
    on_pre, _, on_post = run_inner(rr, ns, "on_pre", "sense", "on_post")

    def run(steps):
        for _ in range(steps):
            on_pre(0.1, None)
            on_post(0.1, None)
        return sent["/lift/position"][-1].data, sent["/scan"][-1].ranges[0]

    assert run(1) == (0.0, pytest.approx(0.4)) and not asked  # down: the legs of the cart are seen
    subs["/lift/command"](SimpleNamespace(data=0.04))
    assert run(30) == (pytest.approx(0.039), 2.0) and art.arm == pytest.approx(0.04)
    assert asked[-1] == pytest.approx(SPEC["lift"]["plate"]["centre"][2] + 0.039 + rr.LOAD_GAP / 2)  # where it is, not where it should be
    ns["optics"] = {"/glass": "glass"}  # --optics follows each ray another way
    through, = run_inner(rr, ns, "sense")
    through(b, 0.0)
    assert sent["/scan"][-1].ranges[0] == 2.0
    b.reset["req"] = True
    assert run(30)[1] == pytest.approx(0.4) and art.arm == 0.0


def test_its_body_and_its_joints(rr):
    """find() and join() of play_world(): the body that moves is not the root, and the lift is the joint of its name."""
    stage = Usd.Stage.CreateInMemory()
    for p in ("/World/Robot", "/World/Robot/chassis", "/World/Robot/chassis/base_link", "/World/Robot/chassis/base_scan"):
        stage.DefinePrim(p, "Xform")
    chassis = stage.GetPrimAtPath("/World/Robot/chassis")
    UsdPhysics.ArticulationRootAPI.Apply(stage.GetPrimAtPath("/World/Robot"))
    UsdPhysics.RigidBodyAPI.Apply(chassis)
    UsdGeom.Xformable(chassis).AddTranslateOp().Set(Gf.Vec3d(0, 0, 0.09))
    UsdGeom.Xformable(stage.GetPrimAtPath("/World/Robot/chassis/base_link")).AddTranslateOp().Set(Gf.Vec3d(0, 0, -0.08))
    names = ["swivel_joint", SPEC["lift"]["joint"], *(SPEC["drive"][k] for k in rr.DRIVE_KEYS[:2])]
    ended = []

    class Ended(Exception):
        pass

    def finish(code, why):
        ended.append((code, why))
        raise Ended

    ns = {"stage": stage, "args": SimpleNamespace(usd="robot.usda"), "finish": finish, "Usd": Usd, "UsdGeom": UsdGeom, "UsdPhysics": UsdPhysics, "np": np,
          "xc": UsdGeom.XformCache(), "base_name": "base_link", "scan_name": "base_scan", "sliding": False, "arm": None, "lift": SPEC["lift"],
          "Articulation": lambda path: SimpleNamespace(path=path, dof_names=names), "RigidPrim": lambda path: SimpleNamespace(path=path),
          "drive_joints": names[2:], "arm_joints": [], "lift_joints": [SPEC["lift"]["joint"]], "physx": None, "stage_id": 0,
          "PhysicsSchemaTools": SimpleNamespace(sdfPathToInt=str), "app": SimpleNamespace(update=lambda: None), "timeline": SimpleNamespace(is_stopped=lambda: False)}
    find, join = run_inner(rr, ns, "find", "join")
    b = SimpleNamespace(path="/World/Robot")
    find(b)
    assert b.body == chassis and b.tracked.GetPath() == "/World/Robot" and b.base_off == pytest.approx((0, 0, -0.08))
    join(b)
    assert b.art.path == "/World/Robot" and b.moves.path == "/World/Robot/chassis"
    assert b.i_lift == [1] and b.i_drive == [2, 3]
    b.lift.command(1.0)
    b.lift.step(1.0)
    assert (b.lift.goal, b.lift.target) == (SPEC["lift"]["max"], pytest.approx(SPEC["lift"]["speed"]))
    names[1] = "another_joint"
    with pytest.raises(Ended):
        join(b)
    assert ended[-1][0] == 1 and "lift_joint" in ended[-1][1]
