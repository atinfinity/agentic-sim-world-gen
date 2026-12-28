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

    def localized_pose(self):
        return self._true[0] + 0.03, self._true[1] + 0.04

    def people(self):
        return None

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
    # a polygon robot is compared by its half width: 0.04 m is below the map's 0.05 m, whatever its radius
    ros = root / "s1" / "ros" / "robot.json"
    r = json.loads(ros.read_text())
    ros.write_text(json.dumps({**r, "radius": 0.66, "footprint": [[0.1, 0.04], [0.1, -0.04], [-0.6, -0.04], [-0.6, 0.04]]}))
    assert run(root, FakeClient())["warnings"] == []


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


def test_first_zero_feedback_is_not_progress(root):
    # Nav2's first feedback has distance_remaining 0 (no path yet); a drive shrinking after it is not stuck
    fb = [(0.1, 0.0)] + [(5.0, 4.0 - i) for i in range(4)]
    g = run(root, FakeClient({(1.5, 2.13): {"feedback": fb}}))["goals"][2]
    assert g["status"] == "reached"


def test_first_zero_feedback_then_no_progress_is_stuck(root):
    fb = [(0.1, 0.0)] + [(5.0, 1.5)] * 4  # 0 is skipped; 1.5 never shrinks after it: stuck after 15 s
    c = FakeClient({(1.5, 2.13): {"feedback": fb, "end": (1.5, 1.6, 0.0)}})
    g = run(root, c)["goals"][2]
    assert g["status"] == "stuck" and c.cancels == 1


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
    with pytest.raises(EvalError, match="ros2-pkg"):
        run(root, FakeClient(), pkg_map=stale)
    assert not (root / "s1" / "nav2_eval").exists()


def _fail(code):
    return {"ok": False, "length_m": None, "error_code": code, "error_msg": "e"}


OK = {"ok": True, "length_m": 2.0, "error_code": 0, "error_msg": ""}


def test_ready_wait_then_reached(root):
    c = FakeClient({(1.5, 2.13): {"plan_seq": [_fail(202), _fail(207), OK]}})
    r = run(root, c, places=["dock:shelf", "room"])
    assert r["nav2"] == "ok" and r["ready_wait_s"] > 0
    assert r["goals"][0]["status"] == "reached"
    assert all(g["status"] != "plan_failed" for g in r["goals"])


@pytest.mark.parametrize("code", [202, 207, None])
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


def test_stale_masks(root, tmp_path):  #: the package's costmap filter masks must match nav/'s
    pkg = tmp_path / "pkg" / "maps"
    pkg.mkdir(parents=True)
    shutil.copy(PKG_MAP, pkg / "map.pgm")
    nav = root / "s1" / "nav"
    (nav / "keepout_mask.pgm").write_bytes(b"P5\n1 1\n255\n\x00")
    with pytest.raises(EvalError, match="keepout_mask.pgm.*ros2-pkg"):  # only nav/ has it
        run(root, FakeClient(), pkg_map=pkg / "map.pgm")
    (pkg / "keepout_mask.pgm").write_bytes(b"P5\n1 1\n255\n\xfe")
    with pytest.raises(EvalError, match="keepout_mask.pgm"):  # different
        run(root, FakeClient(), pkg_map=pkg / "map.pgm")
    shutil.copy(nav / "keepout_mask.pgm", pkg / "keepout_mask.pgm")
    (pkg / "speed_mask.yaml").write_text("mode: raw\n")
    with pytest.raises(EvalError, match="speed_mask.yaml"):  # only the package has it
        run(root, FakeClient(), pkg_map=pkg / "map.pgm")
    (pkg / "speed_mask.yaml").unlink()
    assert run(root, FakeClient(), pkg_map=pkg / "map.pgm")["rate"] is not None


class ResetClient(FakeClient):
    """FakeClient plus the reset interface; records every call in self.calls."""

    def __init__(self, script=None, start=(1.0, 2.0, 90.0), subscribers=True, odom_ok=True, clear_ok=True, amcl_ok=True):
        super().__init__(script, true=start)
        self.start, self.subscribers, self.odom_ok, self.clear_ok, self.amcl_ok = start, subscribers, odom_ok, clear_ok, amcl_ok
        self.calls = []
        self._odom = (5.0, 5.0, 0.0)
        self._held = True

    def plan(self, goal):
        self.calls.append("plan")
        return super().plan(goal)

    def go(self, goal, limit_s, on_feedback):
        self.calls.append("go")
        return super().go(goal, limit_s, on_feedback)

    def cancel(self):
        self.calls.append("cancel")
        super().cancel()

    def amcl_pose(self):
        if not self.amcl_ok:
            return None
        return super().amcl_pose()

    def request_reset(self):
        self.calls.append("request_reset")
        if not self.subscribers:
            return False
        self._true = self.start
        self._odom = (0.0, 0.0, 0.0) if self.odom_ok else (3.0, 0.0, 0.0)
        return True

    def odom_pose(self):
        return self._odom

    def send_initial_pose(self):
        self.calls.append("initialpose")

    def clear_costmaps(self):
        self.calls.append("clear")
        return self.clear_ok


def _dock_rows(r):
    return [g for g in r["goals"] if g["id"] == "dock:shelf"]


def _last_segment(calls):
    i = len(calls) - 1 - calls[::-1].index("request_reset")
    return calls[i - 1:]  # from the cancel before the last request_reset


@pytest.mark.parametrize("first", [
    {},  # reached
    {"end": (0.5, 0.5, 0.0), "feedback": [(1.0, 3.0), (20.0, 3.0)]},  # stuck
    {"feedback": [(1.0, 3.0), (20.0, 3.0)], "end": (3.0, 1.0, 10.0)},  # stuck elsewhere
])
def test_reset_start_same_start_pose_and_calls(root, first):
    ref = ResetClient()
    run(root, ref, reset_start=True)
    c = ResetClient({(2.005, 0.305): first}) if first else ResetClient()
    r = run(root, c, reset_start=True)
    assert r["goals"][0]["id"] == "door" and r["goals"][0]["status"] == ("stuck" if first else "reached")
    last = r["goals"][-1]
    assert last["id"] == "dock:shelf" and last["start_pose"] == [1.0, 2.0, 90.0]
    assert [g["start_pose"] for g in r["goals"]] == [[1.0, 2.0, 90.0]] * 3
    assert _last_segment(c.calls) == _last_segment(ref.calls)
    assert r["start"] == "reset" and "reset" not in r
    assert c.calls[:4] == ["cancel", "request_reset", "initialpose", "clear"]
    assert c.calls.count("request_reset") == 3 and c.calls.index("request_reset") < c.calls.index("plan")


def test_reset_start_false_unchanged(root):
    c = FakeClient()
    r = run(root, c)
    assert r["start"] == "continue" and "reset" not in r
    assert [g["status"] for g in r["goals"]] == ["reached"] * 3


def test_reset_start_plan_only(root):
    c = ResetClient()
    r = run(root, c, reset_start=True, plan_only=True)
    assert [g["status"] for g in r["goals"]] == ["planned"] * 3
    assert c.calls.count("request_reset") == 3 and "go" not in c.calls


def test_reset_no_subscriber(root):
    r = run(root, ResetClient(subscribers=False), reset_start=True)
    assert r["reset"] == "failed" and r["goals"] == [] and r["not_run"] == ALL
    assert "ros2-pkg" in r["next"] and r["rate"] is None


def test_reset_odom_does_not_return(root):
    r = run(root, ResetClient(odom_ok=False), reset_start=True)
    assert r["reset"] == "failed" and r["not_run"] == ALL and r["goals"] == []


def test_reset_not_converged_mid_loop(root):
    c = ResetClient()
    orig = c.send_initial_pose
    state = {"n": 0}

    def initial():
        orig()
        state["n"] += 1
        if state["n"] == 2:
            c.amcl_ok = False

    c.send_initial_pose = initial
    r = run(root, c, reset_start=True)
    assert r["localization"] == "not_converged" and len(r["goals"]) == 1
    assert r["not_run"] == ALL[1:] and "AMCL" in r["next"]
    assert r["nav2"] == "ok" and "reset" not in r


def test_reset_clear_failure_mid_loop(root):
    c = ResetClient()
    calls = {"n": 0}
    orig = c.clear_costmaps

    def clear():
        calls["n"] += 1
        orig()
        return calls["n"] != 2

    c.clear_costmaps = clear
    r = run(root, c, reset_start=True)
    assert r["reset"] == "failed" and len(r["goals"]) == 1 and r["not_run"] == ALL[1:]
    assert "ros2-pkg" in r["next"]


def test_reset_ignores_stale_amcl_before_initialpose(root):
    class Stale(ResetClient):
        """amcl_pose is a stale far-off pose until send_initial_pose drops it (then follows the true pose)."""

        stale = True

        def amcl_pose(self):
            return (9.0, 9.0) if self.stale else super().amcl_pose()

        def send_initial_pose(self):
            super().send_initial_pose()
            self.stale = False

    r = run(root, Stale(), reset_start=True)
    assert r.get("localization") != "not_converged" and [g["status"] for g in r["goals"]] == ["reached"] * 3


def test_reset_start_waits_until_tf_follows_amcl_before_clearing_and_planning(root):
    """AMCL stamps map->odom 1 s ahead: for that long after /initialpose Nav2 still believes the pose of the jump."""
    class Late(ResetClient):
        since = None

        def send_initial_pose(self):
            super().send_initial_pose()
            self.since = self.t

        def clear_costmaps(self):
            assert self.t - self.since > 1.0
            return super().clear_costmaps()

        def plan(self, goal):
            assert self.t - self.since > 1.0
            return super().plan(goal)

    r = run(root, Late(), reset_start=True)
    assert r["rate"] == 1.0 and len(r["goals"]) == 3


def test_reset_start_waits_until_the_robot_stands_still(root):
    """Nav2 may report the end of a drive while the robot still turns; reset then, it turns on from the start pose."""
    class Turning(ResetClient):
        stop = 0.0
        at_reset = ()

        def go(self, *a):
            res = super().go(*a)
            self.stop = self.t + 1.0
            return res

        def true_pose(self):
            x, y, yaw = super().true_pose()
            return x, y, yaw - 45.0 * max(0.0, self.stop - self.t)

        def request_reset(self):
            self.at_reset += (self.t >= self.stop,)
            return super().request_reset()

    c = Turning()
    r = run(root, c, reset_start=True)
    assert len(r["goals"]) == 3 and c.at_reset == (True, True, True)
