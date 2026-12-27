"""scripts/isaac/traverse.py: the parts that need no Isaac Sim."""

import importlib.util
import math
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "isaac" / "traverse.py"
spec = importlib.util.spec_from_file_location("traverse", SCRIPT)
traverse = importlib.util.module_from_spec(spec)
spec.loader.exec_module(traverse)


def test_lanes():
    ln = traverse.parse_lane("rug:10@45/0.3")
    assert (ln["kind"], ln["h"], ln["angle"], ln["mu"]) == ("rug", 0.01, 45, (0.3, 0.3))
    assert traverse.parse_lane("cable:3.5")["h"] == pytest.approx(0.0035)
    assert traverse.parse_lane("cables:6")["mu"] == (0.5, 0.5)
    assert traverse.parse_lane("flat")["kind"] == "flat"
    assert traverse.parse_lane("usd:/a/b.usdc@60")["usd"] == "/a/b.usdc"
    soft = traverse.parse_lane("rigid:/a/b.usdc@45")
    assert (soft["kind"], soft["usd"], soft["angle"]) == ("rigid", "/a/b.usdc", 45)
    for bad in ("rigid:", "rigid:x.usdc/0.3", "rug", "rug:0", "rug:200", "rug:10@5", "rope:3", "cable:x", "flat@45", "flat/0.9", "usd:x.usdc/0.3"):
        with pytest.raises(ValueError):
            traverse.parse_lane(bad)


def test_the_bevel_is_the_rugs():
    pytest.importorskip("pxr")
    from agentic_sim_world_gen.usd import rug

    for t in (0.004, 0.012, 0.03):
        sec = traverse.rug_section(1.0, t, square=False)
        assert sec[1][0] - sec[2][0] == pytest.approx(rug.bevel({"t": t, "d": 1.0}), abs=1e-4)
    from agentic_sim_world_gen.materials import CATEGORY

    c = CATEGORY["Carpet"]
    assert traverse.MU["rug"] == (c["static_friction"], c["dynamic_friction"])


def test_reach():
    assert traverse.reach(0.2, 0.1, 90) == pytest.approx(0.2)
    assert traverse.reach(0.2, 0.1, 45) == pytest.approx(0.2 * math.sqrt(2) + 0.1)


def test_summary():
    t = np.arange(0, 4, 1 / 60)
    x = 0.5 * t
    r = traverse.summarize(t, x, 0 * t, 0 * t, x, 0.5, 1.0)
    assert r["over"] and r["slowest"] == pytest.approx(0.5) and r["slip_mm"] == 0
    turned = traverse.summarize(t, x, 0 * t, (100 * t / 2 + 180) % 360 - 180, x, 0.5, 1.0)["yaw"]
    assert turned == pytest.approx(50 * t[-1], abs=0.1)  # past 180 degrees: no jump
    stuck = np.minimum(x, 0.8)
    r = traverse.summarize(t, stuck, 0 * t + 2, 0 * t, x, 0.5, 1.0)
    assert not r["over"] and r["slowest"] == 0 and r["tilt"] == 2 and r["slip_mm"] > 1000
    assert "over 1/2" in traverse.line("rug:5", 0.5, [r, {**r, "over": True}])
    text = traverse.line("flat", 1.0, [{**r, "turned": 350.0}, {**r, "turned": 300.0}], "rad/s")
    assert "turned at least 300 deg" in text and "slowest" not in text and "stopped" not in text
    r = traverse.summarize([0, 1 / 60], [0, 0], [70, 71], [0, 0], [0, 0], 0.5, 1.0)  # fell at once
    assert not r["over"] and r["slowest"] is None and r["tilt"] == 71


def test_wheels_that_sink_through_are_not_over():
    x = np.linspace(-0.5, 0.5, 101)
    on = 0.023 + 0.007 * (np.abs(x) < 0.3)
    assert traverse.ride(x, on, 0.3) == pytest.approx(0.007)
    hop = 0.023 + 0.006 * (np.abs(np.abs(x) - 0.3) < 0.05)  # lifted at the edges only
    assert traverse.ride(x, hop, 0.3) == 0
    wide = 0.023 + 0.006 * (np.abs(x) > 0.155)  # a long hop at both edges, on the floor between them
    assert traverse.ride(x, [0.023, *wide[1:]], 0.3) == 0
    middle = 0.023 + 0.006 * (np.abs(x) < 0.145)  # only the middle half counts
    assert traverse.ride(x, middle, 0.3) == pytest.approx(0.006)
    assert traverse.ride(x[:10], on[:10], 0.3) is None  # stopped before it
    # measured: the nodes of the settled 12 mm rug reach 7 mm, Nova Carter rides on it at 4.1 mm
    assert not traverse.sank(0.0041, 0.007) and traverse.sank(0.0003, 0.007)
    assert traverse.sank(0.0, -0.013) and not traverse.sank(0.007, -0.001)  # settled into the floor
    assert not traverse.sank(None, 0.012)
    assert type(traverse.sank(0.007, np.float32(0.012))) is bool  # goes into the JSON
    run = {"over": True, "slowest": 0.2, "tilt": 1, "yaw": 1, "slip_mm": 1, "x": 1.0}
    text = traverse.line("usd:rug", 0.2, [run, {**run, "over": False, "through": True}])
    assert "over 1/2" in text and "through 1" in text and "stopped" not in text


def test_bent():
    p = np.random.default_rng(0).uniform(-1, 1, (50, 3))
    c, s = math.cos(0.7), math.sin(0.7)
    moved = p @ np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]]) + [3, -2, 0.1]
    assert traverse.bent(p, moved) == pytest.approx(0, abs=1e-9)
    moved[7, 2] += 0.2
    assert 0.15 < traverse.bent(p, moved) <= 0.2
    flat = p * [1, 1, 0]  # a sheet that turned over is not bent either, and a mirror image is not a turn
    assert traverse.bent(flat, flat * [1, -1, 1]) == pytest.approx(0, abs=1e-9)
    assert traverse.bent(p, p * [1, -1, 1]) > 0.1


RUG = """#usda 1.0
(
    defaultPrim = "Asset"
)
def Xform "Asset"
{
    def Xform "Rug" (prepend apiSchemas = ["OmniPhysicsDeformableBodyAPI", "PhysxBaseDeformableBodyAPI", "MaterialBindingAPI"])
    {
        float omniphysics:mass = 5.5
        double3 xformOp:translate = (1, 2, 0)
        uniform token[] xformOpOrder = ["xformOp:translate"]
        rel material:binding:physics = </Asset/Phys>
        def Mesh "Sim" (prepend apiSchemas = ["OmniPhysicsSurfaceDeformableSimAPI", "PhysicsCollisionAPI"])
        {
            uniform token purpose = "guide"
            float3 xformOp:scale = (2, 2, 2)
            uniform token[] xformOpOrder = ["xformOp:scale"]
            float physxCollision:restOffset = 0.006
            int[] faceVertexCounts = [3]
            int[] faceVertexIndices = [0, 1, 2]
            point3f[] points = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        }
        def Mesh "Skin" (prepend apiSchemas = ["MaterialBindingAPI"])
        {
            rel material:binding = </Asset/Wool>
        }
    }
    def Material "Wool"
    {
    }
    def Material "Phys"
    {
    }
}
"""


def test_a_rug_becomes_one_mesh(tmp_path):
    pytest.importorskip("pxr")
    from pxr import Usd, UsdGeom, UsdShade

    (tmp_path / "rug.usda").write_text(RUG)
    out = traverse.single_mesh(str(tmp_path / "rug.usda"))
    stage = Usd.Stage.Open(out)
    rug = stage.GetPrimAtPath("/Asset/Rug")
    assert rug.IsA(UsdGeom.Mesh) and not rug.GetChildren()
    names = rug.GetPrimTypeInfo().GetAppliedAPISchemas()
    assert {"OmniPhysicsDeformableBodyAPI", "OmniPhysicsSurfaceDeformableSimAPI", "PhysicsCollisionAPI"} <= set(names)
    assert rug.GetAttribute("omniphysics:mass").Get() == 5.5
    assert rug.GetAttribute("physxCollision:restOffset").Get() == pytest.approx(0.006)
    assert UsdGeom.Imageable(rug).ComputePurpose() == "default"
    assert UsdGeom.Xformable(rug).GetLocalTransformation().Transform((1, 1, 0)) == (3, 4, 0)
    assert UsdShade.MaterialBindingAPI(rug).ComputeBoundMaterial("physics")[0].GetPath() == "/Asset/Phys"
    assert UsdShade.MaterialBindingAPI(rug).ComputeBoundMaterial()[0].GetPath() == "/Asset/Wool"
    assert traverse.single_mesh(out) == out  # nothing left to do
    assert traverse.is_soft(out)
    Path(out).unlink()
