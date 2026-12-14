"""nav2_eval with a scripted fake Nav2 client (no rclpy, so never skipped)."""

import json
import shutil
from pathlib import Path

import pytest
from agentic_sim_world_gen_ros.nav2_eval import EvalError, evaluate

FIXTURE = Path(__file__).parent / "fixtures" / "scene_v1"
PKG_MAP = Path(__file__).parent.parent.parent / "test_fixtures" / "world_fixture" / "maps" / "map.pgm"


class FakeClient:
    """Scripted per place id: plan result, go result, end position, feedback distances."""

    def __init__(self, script=None, amcl="follow", true=(0.0, 0.0, 0.0)):
        self.t = 0.0
        self.script = script or {}
        self._amcl, self._true = amcl, true  # amcl None here means "follows the true pose"
        self.plans = 0
        self.cancels = 0
        self.goal = None

    def now(self):
        return self.t

    def amcl_pose(self):
        return self._true[:2] if self._amcl == "follow" else self._amcl

    def true_pose(self):
        return self._true

    def cancel(self):
        self.cancels += 1

    def plan(self, goal):
        self.goal = goal
        self.plans += 1
        s = self.script.get((goal["x"], goal["y"]), {})
        seq = s.get("plan_seq")
        if seq:
            return seq.pop(0) if len(seq) > 1 else seq[0]
        return s.get("plan", {"ok": True, "length_m": 2.0, "error_code": 0, "error_msg": ""})

    def go(self, goal, limit_s, on_feedback):
        s = self.script.get((goal["x"], goal["y"]), {})
        self.limit_s = limit_s
        seq = s.get("go_seq")
        res = (seq.pop(0) if len(seq) > 1 else seq[0]) if seq else s.get("go", {"status": "succeeded", "error_code": 0, "error_msg": ""})
        if res["status"] == "rejected":
            return res
        for dt, remaining in s.get("feedback", [(1.0, 1.0)]):
            self.t += dt
            if on_feedback(remaining, self.t):
                res = {"status": "canceled", "error_code": 0, "error_msg": ""}
                break
        self._true = s.get("end", (goal["x"], goal["y"], 0.0))
        return res


ALL = ["door", "room", "dock:shelf"]  # the fixture's start place is skipped unless named


@pytest.fixture
def root(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    return tmp_path


def run(root, client, **kw):
    kw.setdefault("pkg_map", PKG_MAP)
    kw.setdefault("places", ALL)
    kw.setdefault("clock", lambda: client.t)
    kw.setdefault("sleep", lambda s: setattr(client, "t", client.t + s))
    return evaluate("s1", client, root=str(root), **kw)


def test_all_reached(root):
    r = run(root, FakeClient())
    assert r["rate"] == 1.0 and r["tried"] == 3 and r["not_run"] == []
    assert [g["status"] for g in r["goals"]] == ["reached"] * 3
    data = json.loads((root / "s1" / "nav2_eval" / "eval.json").read_text())
    assert list(data)[0] == "format_version" and data["format_version"] == 1
    assert data["scene_format_version"] == 1
    assert data["map_radius_m"] == 0.25 and data["robot_radius_m"] == 0.105
    assert "eval_json" not in data
    # map 0.25 >= robot 0.105: conservative, no warning
    assert data["warnings"] == []


def test_radius_warning(root):
    p = root / "s1" / "nav" / "robot.json"
    d = json.loads(p.read_text())
    d["radius"] = 0.05
    p.write_text(json.dumps(d))
    assert len(run(root, FakeClient())["warnings"]) == 1


def test_plan_failed(root):
    fail = {"ok": False, "length_m": None, "error_code": 204, "error_msg": "no path"}
    r = run(root, FakeClient({(1.5, 2.13): {"plan": fail}}))
    g = r["goals"][2]
    assert g["status"] == "plan_failed" and g["error_code"] == 204 and g["static"] == "reachable"
    assert g["near"][0]["id"] == "shelf"
    assert "move_object" in r["next"]
    assert r["rate"] == pytest.approx(0.667, abs=1e-3)


def test_stuck(root):
    fb = [(5.0, 1.5)] * 4  # never shrinks: stuck after 15 s
    c = FakeClient({(1.5, 2.13): {"feedback": fb, "end": (1.5, 1.6, 0.0)}})
    g = run(root, c)["goals"][2]
    assert g["status"] == "stuck" and g["end"] == [1.5, 1.6] and g["near"] and c.cancels == 1
    assert g["dist_to_goal_m"] == 0.53


def test_off_goal_and_nav_failed_and_timeout(root):
    abort = {"status": "aborted", "error_code": 105, "error_msg": "x"}
    c = FakeClient(
        {
            (2.005, 0.305): {"end": (3.0, 0.3, 0.0)},
            (1.755, 1.205): {"go": abort},
            (1.5, 2.13): {"go": {"status": "timeout", "error_code": 0, "error_msg": ""}},
        }
    )
    st = [g["status"] for g in run(root, c)["goals"]]
    assert st == ["off_goal", "nav_failed", "timeout"]
    assert c.limit_s == 2.0 / 0.2 * 3 + 30


def test_budget_and_max_goals_not_run(root):
    r = run(root, FakeClient(), max_goals=1)
    assert r["tried"] == 1 and r["not_run"] == ["room", "dock:shelf"] and r["rate"] == 1.0
    ticks = iter(range(100))
    r = run(root, FakeClient(), budget_s=2.5, clock=lambda: next(ticks))
    assert r["tried"] == 2 and r["not_run"] == ["dock:shelf"]
    assert "places=" in r["next"]


def test_places_select_and_unknown(root):
    assert run(root, FakeClient(), places=["dock:shelf"])["tried"] == 1
    with pytest.raises(EvalError):
        run(root, FakeClient(), places=["nope"])


def test_start_place_skipped_by_default(root):
    r = run(root, FakeClient(), places=None)
    assert [g["id"] for g in r["goals"]] == ["room", "dock:shelf"]
    r = run(root, FakeClient(), places=["door"])
    assert [g["id"] for g in r["goals"]] == ["door"]


def test_plan_only(root):
    c = FakeClient()
    r = run(root, c, plan_only=True)
    assert r["rate"] == 1.0 and r["goals"][0]["status"] == "planned" and c.cancels == 0


def test_not_converged(root):
    r = run(root, FakeClient(amcl=(2.0, 0.0)))
    assert r["localization"] == "not_converged" and r["goals"] == [] and r["rate"] is None
    r = run(root, FakeClient(amcl=None))
    assert r["localization"] == "not_converged" and r["amcl_error_m"] is None


def test_stale_map(root, tmp_path):
    stale = tmp_path / "stale.pgm"
    stale.write_bytes(PKG_MAP.read_bytes() + b"x")
    with pytest.raises(EvalError, match="ros2-package"):
        run(root, FakeClient(), pkg_map=stale)
    assert not (root / "s1" / "nav2_eval").exists()


def _fail(code):
    return {"ok": False, "length_m": None, "error_code": code, "error_msg": "e"}


OK = {"ok": True, "length_m": 2.0, "error_code": 0, "error_msg": ""}


def test_ready_wait_then_reached(root):
    c = FakeClient({(1.5, 2.13): {"plan_seq": [_fail(202), _fail(202), OK]}})
    r = run(root, c, places=["dock:shelf", "room"])
    assert r["nav2"] == "ok" and r["ready_wait_s"] > 0
    assert r["goals"][0]["status"] == "reached"
    assert all(g["status"] != "plan_failed" for g in r["goals"])


@pytest.mark.parametrize("code", [202, None])
def test_not_ready(root, code):
    c = FakeClient({(1.5, 2.13): {"plan": _fail(code)}})
    r = run(root, c, places=["dock:shelf", "room"])
    assert r["nav2"] == "not_ready" and r["goals"] == [] and r["rate"] is None and r["localization"] is None
    assert r["not_run"] == ["dock:shelf", "room"]
    assert r["ready_error"]["error_code"] == code and "60 s" in r["next"]
    data = json.loads((root / "s1" / "nav2_eval" / "eval.json").read_text())
    assert data["nav2"] == "not_ready" and data["ready_wait_s"] >= 60


def test_not_transient_failure_does_not_wait(root):
    c = FakeClient({(1.5, 2.13): {"plan": _fail(208)}})
    r = run(root, c, places=["dock:shelf"])
    assert r["nav2"] == "ok" and r["ready_wait_s"] == 0
    assert r["goals"][0]["status"] == "plan_failed" and r["goals"][0]["error_code"] == 208
    assert c.plans == 1


def test_not_ready_mid_loop(root):
    c = FakeClient({(1.5, 2.13): {"plan": _fail(202)}})
    r = run(root, c, places=["door", "dock:shelf", "room"])
    assert r["nav2"] == "not_ready" and len(r["goals"]) == 1 and r["goals"][0]["status"] == "reached"
    assert len(r["not_run"]) == 2 and r["rate"] == 1.0 and r["tried"] == 1
    assert r["ready_error"]["error_code"] == 202


def test_suspect_localization(root):
    fb = [(5.0, 1.5)] * 4
    bad = FakeClient({(1.5, 2.13): {"feedback": fb, "end": (1.5, 1.6, 0.0)}})
    bad.amcl_pose = lambda: (2.3, 1.6) if bad._true[1] == 1.6 else (0.0, 0.0)
    g = run(root, bad, places=["dock:shelf"])
    row = g["goals"][0]
    assert row["status"] == "stuck" and row["amcl_error_end_m"] == 0.8
    assert row["suspect"] == "localization" and "near" not in row
    assert "do not move objects" in g["next"]
    ok = FakeClient({(1.5, 2.13): {"feedback": fb, "end": (1.5, 1.6, 0.0)}})
    ok.amcl_pose = lambda: (1.6, 1.6) if ok._true[1] == 1.6 else (0.0, 0.0)
    row = run(root, ok, places=["dock:shelf"])["goals"][0]
    assert row["amcl_error_end_m"] == 0.1 and "suspect" not in row and row["near"]


REJ = {"status": "rejected", "error_code": None, "error_msg": "navigate_to_pose rejected the goal"}


def test_nav_rejected_waits_then_reached(root):
    c = FakeClient({(1.5, 2.13): {"go_seq": [REJ, REJ, {"status": "succeeded", "error_code": 0, "error_msg": ""}]}})
    r = run(root, c, places=["dock:shelf"])
    assert r["nav2"] == "ok" and r["goals"][0]["status"] == "reached"


def test_nav_rejected_keeps_not_ready(root):
    c = FakeClient({(1.5, 2.13): {"go": REJ}})
    r = run(root, c, places=["dock:shelf", "room"])
    assert r["nav2"] == "not_ready" and r["goals"] == [] and r["not_run"] == ["dock:shelf", "room"]
    assert r["ready_error"]["error_msg"] == REJ["error_msg"] and r["rate"] is None
