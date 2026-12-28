"""nav2_people_eval and the measures it compares."""

import json
import shutil

import pytest
from agentic_sim_world_gen_ros import people_eval, procs
from agentic_sim_world_gen_ros.nav2_eval import DriveWatch, EvalError
from test_nav2_eval import ALL, FIXTURE, PKG_MAP, FakeClient


def drive(poses, people=None, radius=0.1):
    w = DriveWatch(radius)
    for t, pose in poses:
        w.update(t, pose, people)
    return w


def test_a_freeze_counts_once():
    still = [(t * 0.5, (0.0, 0.0, 0.0)) for t in range(40)]
    assert drive(still[:6]).freezes == 0
    assert drive(still).freezes == 1


def test_two_freezes():
    way = [(t, (0.0, 0.0, 0.0)) for t in range(5)] + [(5, (0.5, 0.0, 0.0))] + [(t, (1.0, 0.0, 0.0)) for t in range(6, 12)]
    assert drive(way).freezes == 2


def test_turning_and_creeping_are_not_freezes():
    assert drive([(t, (0.0, 0.0, 6.0 * t % 360)) for t in range(60)]).freezes == 0
    assert drive([(t, (0.03 * t, 0.0, 0.0)) for t in range(60)]).freezes == 0


def test_gap_to_the_nearest_person():
    assert drive([(0, (0.0, 0.0, 0.0)), (1, (0.5, 0.0, 0.0))], [(1.0, 0.0), (5.0, 5.0)]).min_gap_m == pytest.approx(0.25)
    assert drive([(0, (0.0, 0.0, 0.0))]).min_gap_m is None


class Client(FakeClient):
    """A robot that resets, with n people 1 m from the start. They are there from the third look on."""

    def __init__(self, n, script=None):
        super().__init__(script)
        self.n, self.looks, self.started = n, 0, True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def clock_seen(self):
        self.looks += 1
        return self.looks >= 3

    def people(self):
        return [(1.0, 0.0)] * self.n if self.n and self.looks >= 3 else None

    def request_reset(self):
        self._true = (0.0, 0.0, 0.0)
        return True

    def odom_pose(self):
        self.t += 0.3
        return (0.0, 0.0, 0.0)

    def send_initial_pose(self):
        pass

    def clear_costmaps(self):
        return True


@pytest.fixture
def bringups(tmp_path, monkeypatch):
    shutil.copytree(FIXTURE, tmp_path / "s1")
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_OUT", str(tmp_path))
    (tmp_path / "pkg" / "maps").mkdir(parents=True)
    shutil.copy(PKG_MAP, tmp_path / "pkg" / "maps")
    monkeypatch.setattr(people_eval.outputs, "ros2_package",
                        lambda scene: {"scene": str(tmp_path / "s1"), "name": "s1", "path": str(tmp_path / "pkg")})
    log = []
    monkeypatch.setattr(procs, "status", lambda: {"state": "running" if log and log[-1] != "stop" else "none",
                                                   "log": str(tmp_path / "log"), "log_tail": "tail"})
    monkeypatch.setattr(procs, "start", lambda scene, name, args: log.append(args))
    monkeypatch.setattr(procs, "stop", lambda: log.append("stop"))
    return log


def compare(bringups, script=None, client=Client, **kw):
    now = [0.0]
    return people_eval.compare("s1", "/v/bin/python", [0, 2], 5, clock=lambda: now[0],
                               sleep=lambda s: now.__setitem__(0, now[0] + s),
                               make_client=lambda scene: client(int(bringups[-1]["people"]), script), **kw)


def test_a_row_per_number(bringups):
    r = compare(bringups, places=ALL)
    assert [b if b == "stop" else (b["people"], b["people_seed"]) for b in bringups] == [("0", "5"), "stop", ("2", "5"), "stop"]
    a, b = r["rows"]
    assert (a["people"], b["people"]) == (0, 2) and a["tried"] == b["tried"] == a["reached"] == 3
    assert a["min_gap_m"] is None and b["min_gap_m"] is not None
    assert json.loads(open(r["people_json"]).read())["rows"] == r["rows"]
    lines = people_eval.table(r["rows"]).splitlines()
    assert len(lines) == 3 and "3/3" in lines[1] and len({len(ln) for ln in lines}) == 1


def test_repeat(bringups):
    r = compare(bringups, places=["room"], repeat=4)
    assert [row["tried"] for row in r["rows"]] == [4, 4]


def test_people_that_never_come(bringups):
    class Nobody(Client):
        def people(self):
            return None

    with pytest.raises(EvalError, match="run ros2-pkg"):
        compare(bringups, client=Nobody)
    assert bringups[-1] == "stop"


def test_the_bringup_ends(bringups, monkeypatch, tmp_path):
    (tmp_path / "log").write_text("a\n[ros_run] ros_run: --people: the scene has no navmesh\n" + "b\n" * 50)
    real = procs.status
    monkeypatch.setattr(procs, "status", lambda: {**real(), "state": "exited"})
    with pytest.raises(EvalError, match="the scene has no navmesh"):
        compare(bringups)
    assert bringups[-1] == "stop"


def test_a_bringup_that_dies_while_driving_gives_no_row(bringups, monkeypatch, tmp_path):
    old = tmp_path / "s1" / "nav2_eval" / "people.json"
    old.parent.mkdir(exist_ok=True)
    old.write_text('{"rows": ["old"]}')
    dead, real = [], procs.status
    monkeypatch.setattr(procs, "status", lambda: {**real(), **({"state": "exited"} if dead else {})})

    class Dies(Client):
        def odom_pose(self):
            dead.append(1)
            return super().odom_pose()

    with pytest.raises(EvalError, match="ended during the drives"):
        compare(bringups, client=Dies)
    assert bringups[-1] == "stop" and json.loads(old.read_text())["rows"] == []


def test_a_running_bringup_is_left_alone(bringups):
    bringups.append({"people": "0"})
    with pytest.raises(EvalError, match="stop it first"):
        compare(bringups)
    assert len(bringups) == 1


@pytest.mark.parametrize("people", ["a", "-1", ""])
def test_bad_numbers(people):
    with pytest.raises(SystemExit):
        people_eval.main(["s1", "--isaac-python", "p", f"--people={people}"])
