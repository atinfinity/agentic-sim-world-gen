"""A robot that slides on base joints and carries an arm (ridgeback_franka)."""

import ast
import importlib.util
import json
import math
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from pxr import Sdf, Usd
from test_robot_layer import scene  # noqa: F401  (fixture)

from agentic_sim_world_gen import footprint, service
from agentic_sim_world_gen.usd.robot import ROBOTS

ISAAC = Path(__file__).resolve().parent.parent / "scripts" / "isaac"
SPEC = ROBOTS["ridgeback_franka"]
ARM = SPEC["arm"]


@pytest.fixture(scope="module")
def rr():
    spec = importlib.util.spec_from_file_location("ros_run", ISAAC / "ros_run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def drives(rr):
    names = [*ARM["joints"], *ARM["fingers"]]
    return rr.JointDrives(names, ARM["fingers"], [(-2.0, 2.0)] * 7 + [(0.0, 0.04)] * 2, [*ARM["home"], 0.04, 0.04])


def test_robot_json(scene, rr):  # noqa: F811
    r = service.add_robot(scene, model="ridgeback_franka")
    assert r["ok"], r
    info = json.loads((scene / "ros" / "robot.json").read_text())
    assert info["arm"] == ARM and info["drive"] == SPEC["drive"] and info["footprint"] == SPEC["footprint"]
    assert info["topics"]["joint_command"] == "/joint_command"
    assert rr.slides(rr.load_robot(scene / "ros" / "robot.usda"))
    del info["arm"]["home"], info["topics"]["joint_states"], info["drive"]["yaw_joint"]
    (scene / "ros" / "robot.json").write_text(json.dumps(info))
    with pytest.raises(ValueError, match=r"lacks drive.yaw_joint, arm.home, topics.joint_states"):
        rr.load_robot(scene / "ros" / "robot.usda")


def test_the_second_robot_has_its_own_arm_topics(scene):  # noqa: F811
    r = service.add_robot(scene, model="ridgeback_franka", pose=(1.5, 1.5, 0.0), others=[(3.0, 3.0, 0.0)], force=True)
    assert r["ok"], r
    (other,) = json.loads((scene / "ros" / "robot.json").read_text())["others"]
    assert other["topics"]["joint_states"] == "/robot2/joint_states" and other["topics"]["joint_command"] == "/robot2/joint_command"


def test_the_fingers_are_rubber(scene):  # noqa: F811
    """at PhysX's default friction the handle of a door slipped out of them."""
    assert service.add_robot(scene, model="ridgeback_franka", pose=(1.5, 1.5, 0.0), others=[(3.0, 3.0, 0.0)], force=True)["ok"]
    lay = Sdf.Layer.FindOrOpen(str(scene / "ros" / "robot.usda"))
    for robot in ("/World/Robot", "/World/Robot2"):
        m = f"{robot}/RubberMaterial"
        assert [lay.GetAttributeAtPath(f"{m}.{n}").default for n in
                ("physics:staticFriction", "physics:dynamicFriction", "physxMaterial:frictionCombineMode")] == [1.0, 1.0, "max"]
        for finger in ("panda_leftfinger", "panda_rightfinger"):
            b = lay.GetRelationshipAtPath(f"{robot}/{finger}.material:binding:physics")
            assert list(b.targetPathList.GetAddedOrExplicitItems()) == [Sdf.Path(m)]


def test_the_overlapping_foot_of_the_arm_does_not_push_the_body(scene):  # noqa: F811
    r = service.add_robot(scene, model="ridgeback_franka", pose=(1.5, 1.5, 0.0), others=[(3.0, 3.0, 0.0)], force=True)
    assert r["ok"], r
    layer = Sdf.Layer.FindOrOpen(str(scene / "ros" / "robot.usda"))
    robots = ["/World/Robot", json.loads((scene / "ros" / "robot.json").read_text())["others"][0]["prim"]]
    for robot in robots:  # each robot's own bodies
        rel = layer.GetRelationshipAtPath(f"{robot}/base_link.physics:filteredPairs")
        assert list(rel.targetPathList.GetAddedOrExplicitItems()) == [Sdf.Path(f"{robot}/panda_link0")]
        assert "PhysicsFilteredPairsAPI" in str(layer.GetPrimAtPath(f"{robot}/base_link").GetInfo("apiSchemas"))


def test_wheels_or_base_joints(rr):
    assert rr.slides({"drive": SPEC["drive"]}) and not rr.slides({"drive": ROBOTS["turtlebot3_burger"]["drive"]})
    assert not rr.slides({}) and not rr.slides({"drive": None})


def test_slide_targets(rr):
    """The x and y joints stay in the frame of the start; /cmd_vel is in the robot's."""
    assert rr.slide_targets(0.5, 0.2, 0.3, 0.0) == pytest.approx((0.5, 0.2, 0.3))
    assert rr.slide_targets(0.5, 0.0, 0.0, math.pi / 2) == pytest.approx((0.0, 0.5, 0.0))
    assert rr.slide_targets(0.0, 0.2, 0.0, math.pi / 2) == pytest.approx((-0.2, 0.0, 0.0))
    assert rr.slide_targets(0.5, 0.2, 0.0, 0.7 + 4 * math.pi) == pytest.approx(rr.slide_targets(0.5, 0.2, 0.0, 0.7))


def test_joint_command(drives):
    unknown = drives.command(["panda_joint4", "nope", "panda_joint1", "panda_joint2"], [-1.5, 1.0, 9.0, math.nan])
    assert unknown == ["nope"]
    assert drives.goal == [2.0, -0.8, 0.0, -1.5, *ARM["home"][4:], 0.04, 0.04]  # held to its limit; nan and the others stay
    assert drives.command(["panda_joint3"], []) == []  # a command of speeds only
    drives.reset()
    assert drives.goal == drives.home


def test_a_command_for_a_later_time_is_reached_evenly(drives):
    """Two steps without a new command do not stop the arm, so that it does not jump after them."""
    now, dt, seen = drives.home, 1 / 60, []
    for k in range(12):
        if k not in (4, 5):  # these commands are late
            drives.command(["panda_joint1"], [0.01 * k + 0.06], due=(k + 6) * dt)
        seen.append(drives.targets(now, k * dt, dt)[0])
    assert seen == pytest.approx([0.01 * (k + 1) for k in range(12)])
    assert [drives.targets(now, k * dt, dt)[0] for k in range(12, 20)][-3:] == pytest.approx([0.17] * 3)  # there, and it stays


def test_a_command_without_a_time_or_with_wall_time_counts_at_once(drives):
    for q, due in ((0.5, 0.0), (0.6, 9.9), (0.7, 1.8e9)):
        drives.command(["panda_joint1"], [q], due)
        assert drives.targets(drives.home, 10.0, 1 / 60)[0] == q


def test_the_fingers_close_together(drives):
    """One finger's command is for both, and an object that is off the middle is not pushed further to the side."""
    drives.command(["panda_finger_joint1"], [0.0])
    assert drives.goal[7:] == [0.0, 0.0]
    now = [*ARM["home"], 0.03, 0.01]
    assert drives.targets(now)[7:] == pytest.approx([0.015, 0.015])
    assert drives.targets([*ARM["home"], 0.002, 0.002])[7:] == [0.0, 0.0]
    drives.command(["panda_finger_joint2"], [0.04])
    assert drives.targets(now)[7:] == [0.04, 0.04]


def test_reset_puts_the_joints_back(rr):
    calls = {}

    class Art:
        def __getattr__(self, name):
            return lambda *a: calls.__setitem__(name, a)

    rr.apply_joint_reset(Art(), [0.0, 1.0])
    assert calls == {"set_dof_positions": ([[0.0, 1.0]],), "set_dof_velocities": ([[0.0, 0.0]],),
                     "set_dof_position_targets": ([[0.0, 1.0]],), "set_dof_velocity_targets": ([[0.0, 0.0]],)}


def _hand(q):
    """Origins of the arm's joints, the flange and the fingertips in base_link (Franka's DH table, arm at x 0.3, z 0.28)."""
    import numpy as np

    dh = [(0, .333, 0), (0, 0, -math.pi / 2), (0, .316, math.pi / 2), (.0825, 0, math.pi / 2), (-.0825, .384, -math.pi / 2),
          (0, 0, math.pi / 2), (.088, 0, math.pi / 2)]
    t = np.eye(4)
    t[:3, 3] = 0.3, 0.0, 0.28
    out = []
    for (a, d, al), th in zip(dh, q):
        c, s, ca, sa = math.cos(th), math.sin(th), math.cos(al), math.sin(al)
        t = t @ np.array([[c, -s, 0, a], [s * ca, c * ca, -sa, -d * sa], [s * sa, c * sa, ca, d * ca], [0, 0, 0, 1]])
        out.append(t[:3, 3])
    return [*out, *((t @ np.array([0, 0, z, 1]))[:3] for z in (0.107, 0.21))]


def test_the_arm_at_home_is_above_the_body():
    """The Nav2 footprint is the body's: nothing may stick out of it while the robot drives. 0.07 m: half a link."""
    pts = _hand(ARM["home"])
    front = max(x for x, _ in SPEC["footprint"])
    assert max(p[0] for p in pts) + 0.07 < front and min(p[0] for p in pts) - 0.07 > -front
    assert max(abs(p[1]) for p in pts) < 0.01 and max(p[2] for p in pts) + 0.07 <= SPEC["height"]
    assert footprint.problem(SPEC["footprint"], SPEC["radius"]) is None


def test_traverse_refuses_it(scene, monkeypatch, capsys):  # noqa: F811
    service.add_robot(scene, model="ridgeback_franka")
    spec = importlib.util.spec_from_file_location("traverse", ISAAC / "traverse.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(sys, "argv", ["traverse.py", str(scene / "ros" / "robot.usda"), "--lanes", "flat"])
    assert mod.main() == 1
    assert "has no wheels" in capsys.readouterr().err


def test_a_world_without_the_foot_of_the_arm_is_refused(rr):
    """Before the running world is closed."""
    stage = Usd.Stage.CreateInMemory()
    robot = {"frames": {"base_link": "base_link", "base_scan": "front_laser"}, "arm": ARM}
    for p in ("base_link", "front_laser"):
        stage.DefinePrim(f"/World/Robot/{p}")
    assert "panda_link0" in rr.missing_prim(stage, robot, ["/World/Robot"])
    stage.DefinePrim("/World/Robot/panda_link0")
    assert rr.missing_prim(stage, robot, ["/World/Robot"]) is None


class Values(list):
    def numpy(self):
        return np.array(self)


class Art:
    """The joints of a robot that slides: x, y, yaw, the arm, the fingers."""

    def __init__(self, at):
        self.at, self.speeds, self.arm = at, None, None

    def get_world_poses(self):
        return Values([[0.0] * 3]), Values([[1.0, 0.0, 0.0, 0.0]])

    def get_dof_positions(self):
        return Values([self.at])

    def set_dof_positions(self, p):
        self.at = list(p[0])

    def set_dof_velocities(self, v):
        pass

    def set_dof_velocity_targets(self, v):
        self.speeds = list(v[0])

    def set_dof_position_targets(self, p, dof_indices=None):
        self.arm = list(p[0]) if dof_indices else list(p[0][3:])


def inner(name):
    """A function in play_world(), which needs Isaac Sim as a whole."""
    tree = ast.parse((ISAAC / "ros_run.py").read_text())
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def run_inner(rr, ns, *names):
    ns = vars(rr) | ns
    exec(compile(ast.Module([inner(n) for n in names], []), "ros_run.py", "exec"), ns)  # noqa: S102
    return [ns[n] for n in names]


def test_a_step_of_the_run(rr, drives):
    """/cmd_vel to the base joints of a robot that has turned, and a reset that forgets the command of the arm."""
    start = [0.0] * 3 + drives.home
    b = types.SimpleNamespace(art=Art([1.0, 2.0, math.pi / 2, *drives.home]), arm=drives, arm_targets=None, start=start, n_dof=12,
                              i_drive=[0, 1, 2], i_arm=list(range(3, 12)), cmd={"v": 0.0, "vy": 0.0, "w": 0.0}, targets=None,
                              reset={"req": False, "w0": None}, prev=None, drift=None, pos=None, wake=lambda: None, path="/World/Robot", lift=None)
    on_cmd, on_pre = run_inner(rr, {"b": b, "bots": [b], "stop": [], "arm": ARM, "sliding": True, "lifts": [], "node": None,
                                    "robot": {"radius": 0.62}, "drive": SPEC["drive"], "st": {"t": 1.0},
                                    "rclpy": types.SimpleNamespace(spin_once=lambda *a, **k: None)}, "_on_cmd", "on_pre")

    def cmd(v, vy, w):
        xyz = lambda x, y, z: types.SimpleNamespace(x=x, y=y, z=z)
        on_cmd(types.SimpleNamespace(linear=xyz(v, vy, 0.0), angular=xyz(0.0, 0.0, w)))
        on_pre(0.01, None)
        return b.art.speeds[:3]

    assert cmd(0.5, 0.0, 0.0) == pytest.approx([0.0, 0.5, 0.0])
    assert cmd(0.0, 0.2, 0.3) == pytest.approx([-0.2, 0.0, 0.3])
    drives.command(["panda_joint1"], [1.0])
    on_pre(0.01, None)
    assert b.art.arm[0] == 1.0
    b.reset["req"] = True
    on_pre(0.01, None)
    on_pre(0.01, None)
    assert b.art.at == pytest.approx(start) and b.art.arm == pytest.approx(drives.home) and b.art.speeds == [0.0] * 12
    drives.command(["panda_joint2"], [0.5])  # the next command of another joint does not bring the old one back
    on_pre(0.01, None)
    assert b.art.arm[:2] == [0.0, 0.5]


@pytest.mark.parametrize("sliding", [True, False])
def test_whose_pose_is_the_robots(rr, sliding):
    """The root of a robot that slides is fixed to the world. (Which body moves: tests/test_agv_robot.py)"""
    lines = [n for n in ast.walk(inner("play_world")) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "b.moves"]
    assert len(lines) == 1
    body = types.SimpleNamespace(GetPath=lambda: "base_link") if sliding else "root"
    b = types.SimpleNamespace(body=body, tracked="root", art="art")
    exec(compile(ast.Module(lines, []), "ros_run.py", "exec"), {"b": b, "RigidPrim": lambda path: f"body {path}"})  # noqa: S102
    assert b.moves == ("body base_link" if sliding else "art")
