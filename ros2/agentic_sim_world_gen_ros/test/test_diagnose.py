"""diagnose.py (pure, no ROS): a healthy robot in the scene_v1 map, then one thing broken at a time."""

import json
import math
from collections import deque
from pathlib import Path

import pytest
from agentic_sim_world_gen_ros import diagnose as dg
from agentic_sim_world_gen_ros.outputs import OutputsError

FIXTURE = Path(__file__).parent / "fixtures" / "scene_v1"
ROBOT = json.loads((FIXTURE / "ros" / "robot.json").read_text())
GRID = dg.read_map(FIXTURE / "nav" / "map.yaml")
INF, NAN = math.inf, math.nan
NOW = 20.0
Q0 = (1.0, 0.0, 0.0, 0.0)


def yaw_q(deg):
    a = math.radians(deg) / 2
    return (math.cos(a), 0.0, 0.0, math.sin(a))


def cast(x, y, yaw_deg, grid=GRID, rmax=8.0):
    """Ranges of 360 rays from a place in the map to its occupied cells."""
    out = []
    for i in range(360):
        a = math.radians(yaw_deg + i)
        r = next((k * 0.02 for k in range(8, int(rmax / 0.02))
                  if grid.value(x + math.cos(a) * k * 0.02, y + math.sin(a) * k * 0.02) == "occupied"), INF)
        out.append(r)
    return out


def scan(ranges, stamp=NOW, frame="base_scan"):
    return {"frame": frame, "stamp": stamp, "angle_min": 0.0, "angle_increment": math.radians(1), "range_min": 0.16,
            "range_max": 8.0, "ranges": list(ranges)}


def seen(ranges=None, moved=((0.0, 0.0, 0.0), 0.0), nodes=("isaac",)):
    """Everything received, 4 s of it; the robot is at `moved` (xyz, yaw) in odom, on the start pose without it."""
    names = [n for n in ROBOT["topics"] if n != "cmd_vel"]
    s = dg.Seen(rows=[{"name": n, "topic": ROBOT["topics"][n], "publishers": 1, "received": True} for n in names])
    s.clock = [(100 + k * 0.1, NOW - 4 + k * 0.1) for k in range(41)]
    s.tf["base_link"] = deque((NOW - 4 + k * 0.1, "odom", moved[0], yaw_q(moved[1])) for k in range(41))
    s.tf_static["base_scan"] = ("base_link", (-0.032, 0.0, 0.17), Q0)
    s.nodes = list(nodes)
    s.scans = [scan(ranges if ranges is not None else HOME, NOW - 0.4 + 0.2 * k) for k in range(3)]
    return s


START = ROBOT["pose"]
A = math.radians(START["yaw_deg"])
SENSOR = START["x"] - 0.032 * math.cos(A), START["y"] - 0.032 * math.sin(A), START["yaw_deg"]
HOME = cast(*SENSOR)
HALL = dg.Grid(-10.0, -10.0, 0.05, 480, 480, bytes([254]) * 480 * 480)  # the walls are out of the LiDAR's range


def codes(s, grid=GRID, robot=ROBOT, **k):
    return [p["code"] for p in dg.diagnose(s, robot, grid, **k)["problems"]]


def off_map(out):
    return out["robot"]["scan_off_map"]


def test_healthy():
    out = dg.diagnose(seen(), ROBOT, GRID)
    assert out["problems"] == [] and out["notes"] == [dg.NO_LOCALIZER]
    assert (out["robot"]["x"], out["robot"]["y"], out["robot"]["yaw_deg"]) == (2.005, 0.305, 112.9)
    assert out["robot"]["map"] == "free" and off_map(out) < 0.05


def test_every_problem_says_what_to_do():
    s = seen([INF] * 360)
    s.scans[-1]["stamp"] = NOW - 9
    problems = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert len(problems) == 2 and all(p["what"] and p["next"] for p in problems)


# --- /clock ---


def test_nothing_runs():
    s = seen()
    for r in s.rows:
        r.update(publishers=0, received=False)
    s.clock, s.scans, s.tf = [], [], {}
    out = dg.diagnose(s, ROBOT, GRID)
    assert [p["code"] for p in out["problems"]] == ["not_running"]  # not one problem per topic
    assert "ROS_DOMAIN_ID" in out["problems"][0]["what"]


def _silent_clock():
    s = seen()
    for r in s.rows:
        r["received"] = r["name"] == "tf_static"
    s.clock, s.scans, s.tf = [], [], {}
    return s


def test_clock_silent_but_the_simulator_is_heard():
    assert codes(_silent_clock()) == ["sim_stopped"]


def test_the_scan_frame_has_another_name():
    s = _silent_clock()
    s.tf_static = {"front_2d_lidar": s.tf_static["base_scan"]}
    robot = {**ROBOT, "frames": {**ROBOT["frames"], "base_scan": "front_2d_lidar"}}
    assert codes(s, robot=robot) == ["sim_stopped"]


def test_clock_went_silent():
    s = seen()  # the last /clock is from wall time 104
    s.wall = 104.2
    assert dg.diagnose(s, ROBOT, GRID)["notes"] == [dg.NO_LOCALIZER]
    s.wall = 105.5
    out = dg.diagnose(s, ROBOT, GRID)
    assert out["problems"] == [] and "/clock" in out["notes"][0]
    s.wall = 106.5
    p = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert [x["code"] for x in p] == ["sim_stopped"] and "went silent 2.5 s ago" in p[0]["what"]


def test_slow_simulation_is_not_silent():
    s = seen()
    s.clock = [(100 + k * 1.5, NOW - 4 + k) for k in range(5)]  # a message every 1.5 s, the last one at 106
    s.wall = 109.0
    assert codes(s) == []
    s.wall = 111.0
    assert codes(s) == ["sim_stopped"]


@pytest.mark.parametrize("name", ["clock", "scan"])
def test_another_message_type(name):
    s = seen()
    next(r for r in s.rows if r["name"] == name).update(received=False, type="std_msgs/msg/String")
    setattr(s, {"clock": "clock", "scan": "scans"}[name], [])
    p = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert [x["code"] for x in p] == [f"{name}_type"] and "std_msgs/msg/String" in p[0]["what"]


def test_clock_silent_and_nothing_heard():
    s = _silent_clock()
    s.tf_static = {}
    out = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert [p["code"] for p in out] == ["no_data"] and "UDPv4" in out[0]["next"]


def test_clock_stands_still():
    s = seen()
    s.clock = [(100 + k * 0.2, 7.0) for k in range(10)]
    assert codes(s) == ["sim_stopped"]
    s.clock[-1] = (102.0, 7.02)
    assert "sim_stopped" not in codes(s)
    s.clock = [(100 + k * 0.01, 7.0) for k in range(10)]  # 0.1 s of wall time says nothing
    assert "sim_stopped" not in codes(s)


def test_two_simulations():
    s = seen()
    next(r for r in s.rows if r["name"] == "clock")["publishers"] = 2
    s.clock = sorted(s.clock + [(w + 0.05, t + 500) for w, t in s.clock])
    assert codes(s) == ["two_simulations"]


# --- topics and tf ---


def test_no_publisher_and_silent_camera():
    s = seen()
    scan_row = next(r for r in s.rows if r["name"] == "scan")
    scan_row.update(received=False, publishers=0)
    s.scans = []
    p = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert [x["code"] for x in p] == ["scan_missing"] and "nothing publishes" in p[0]["what"]
    s = seen()
    s.rows.append({"name": "camera_image", "topic": "/camera/image_raw", "publishers": 1, "received": False})
    p = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert [x["code"] for x in p] == ["camera_image_missing"] and p[0]["next"] == dg.LOST


def test_a_slow_lidar_gets_more_time():
    robot = {**ROBOT, "lidar": {**ROBOT["lidar"], "hz": 0.5}}
    s = seen()
    s.scans = [scan(HOME, NOW - 4)]
    s.tf["base_link"] = deque((NOW - 9 + k * 0.1, *e[1:]) for k, e in enumerate(list(s.tf["base_link"]) * 3) if k <= 90)
    assert codes(s, robot=robot) == [] and codes(s) == ["scan_stale"]
    s.scans = []
    next(r for r in s.rows if r["name"] == "scan")["received"] = False
    assert codes(s, robot=robot) == [] and codes(s) == ["scan_missing"]


def test_the_tf_at_the_time_of_the_scan_is_used():
    s = seen()  # the robot has just been put elsewhere: the scans are from before
    s.tf["base_link"] = deque((t, p, (1.0, 0.0, 0.0) if t > NOW - 0.05 else xyz, q) for t, p, xyz, q in s.tf["base_link"])
    s.scans = s.scans[:2]
    out = dg.diagnose(s, ROBOT, GRID)
    assert out["problems"] == [] and out["robot"]["x"] == 2.005
    s.tf["base_link"] = deque(e for e in s.tf["base_link"] if e[0] > NOW - 0.05)
    assert "no usable tf" in dg.diagnose(s, ROBOT, GRID)["notes"][0]



def test_scan_silent():
    s = seen()
    s.scans = []
    next(r for r in s.rows if r["name"] == "scan")["received"] = False
    assert codes(s) == ["scan_missing"]
    s.clock = [(100 + k * 0.1, NOW - 0.5 + k * 0.0125) for k in range(41)]  # slow: 0.5 s of sim time
    out = dg.diagnose(s, ROBOT, GRID)
    assert out["problems"] == [] and "/scan" in out["notes"][0] and "timeout_s" in out["notes"][0]


def test_tf_link_missing():
    s = seen()
    s.tf_static = {}
    p = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert [x["code"] for x in p] == ["tf_broken"] and "parent of base_scan" in p[0]["what"]
    s = seen()
    s.tf = {"wheel": s.tf["base_link"]}
    assert "parent of base_link" in dg.diagnose(s, ROBOT, GRID)["problems"][0]["what"]


def test_tf_link_stale():
    s = seen()
    s.tf["base_link"] = deque(e for e in s.tf["base_link"] if e[0] < NOW - 2)
    p = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert [x["code"] for x in p] == ["tf_stale"] and "odom -> base_link" in p[0]["what"]


def test_tf_not_a_number():
    s = seen()
    s.tf["base_link"].append((NOW, "odom", (NAN, 0.0, 0.0), Q0))
    out = dg.diagnose(s, ROBOT, GRID)
    assert [p["code"] for p in out["problems"]] == ["tf_nan"] and out["robot"] is None


def test_map_link_only_with_a_localizer():
    assert codes(seen(nodes=["isaac", "rviz"])) == []
    s = seen(nodes=["amcl"])
    assert codes(s) == ["tf_broken"]
    s.clock = s.clock[-6:]  # 0.5 s of sim time: AMCL may just not have had its turn
    out = dg.diagnose(s, ROBOT, GRID)
    assert out["problems"] == [] and "map -> odom" in out["notes"][0]
    s = seen(nodes=["map_to_odom"])
    s.tf_static["odom"] = ("map", (0.0, 0.0, 0.0), Q0)
    assert codes(s) == []


def test_no_localizer_is_said():
    """A frozen or dead Nav2 is not in the list of nodes: ok alone would hide it (seen with SIGSTOP and SIGKILL)."""
    s = seen(nodes=["isaac"])
    assert dg.diagnose(s, ROBOT, GRID)["notes"] == [dg.NO_LOCALIZER]
    s.scans = []
    assert dg.NO_LOCALIZER in dg.diagnose(s, ROBOT, GRID)["notes"]
    s = seen(nodes=["map_to_odom"])
    s.tf_static["odom"] = ("map", (0.0, 0.0, 0.0), Q0)
    assert dg.diagnose(s, ROBOT, GRID)["notes"] == []


def test_map_link_stale():
    s = seen(nodes=["amcl"])
    s.tf["odom"] = deque([(NOW + 1, "map", (0.0, 0.0, 0.0), Q0)])  # AMCL dates it 1 s ahead
    assert codes(s) == []
    s.tf["odom"] = deque([(NOW - 5, "map", (0.0, 0.0, 0.0), Q0)])
    assert codes(s) == ["tf_stale"]
    s.nodes = ["slam_toolbox"]
    assert codes(s) == []


def test_stamp_of_another_clock():
    s = seen(nodes=["amcl"])
    s.tf["odom"] = deque([(1.7e9, "map", (0.0, 0.0, 0.0), Q0)])
    p = dg.diagnose(s, ROBOT, GRID)["problems"]
    assert [x["code"] for x in p] == ["tf_stale"] and "use_sim_time" in p[0]["next"]


def test_scan_stale():
    s = seen()
    s.scans = [scan(HOME, NOW - 3)]
    assert codes(s) == ["scan_stale"]


# --- what /scan shows ---


def test_scan_blocked():
    assert codes(seen([0.165] * 200 + HOME[200:])) == ["scan_blocked"]
    assert codes(seen([0.165] * 150 + HOME[150:])) == []  # a wall at the robot's side


def test_scan_all_inf():
    assert codes(seen([INF] * 360)) == ["scan_empty"]
    out = dg.diagnose(seen([INF] * 360), ROBOT, HALL)  # a robot in an open place
    assert out["problems"] == [] and "no hit" in out["notes"][0]


@pytest.mark.parametrize(("grid", "moved"), [(None, 0.0), (GRID, -9.0)])
def test_scan_all_inf_with_nothing_to_compare(grid, moved):
    """No map (a building, a yard), or outside the map's room."""
    out = dg.diagnose(seen([INF] * 360, moved=((moved, 0.0, 0.0), 0.0)), ROBOT, grid)
    assert out["problems"] == [] and any("every range of /scan is inf" in n for n in out["notes"])


def test_one_all_inf_scan_does_not_hide_a_mismatch():
    for k in range(3):
        s = seen(cast(SENSOR[0], SENSOR[1], SENSOR[2] + 90))
        s.scans[k]["ranges"] = [INF] * 360
        assert codes(s) == ["scan_map_mismatch"]
    s = seen()
    s.scans[2]["ranges"] = [INF] * 360
    assert codes(s) == []


def test_a_person_in_an_open_hall_is_fine():
    """All 31 hits are on something the map does not have, but the other 329 rays agree with it."""
    out = dg.diagnose(seen([0.9 if i < 31 else INF for i in range(360)]), ROBOT, HALL)
    assert out["problems"] == [] and out["robot"]["scan_off_map"] == 1.0 and out["robot"]["scan_hit"] == 0.09
    assert codes(seen([0.9 if i < 120 else INF for i in range(360)]), HALL) == ["scan_map_mismatch"]


@pytest.mark.parametrize(("dx", "dy", "turn"), [(1.0, 0, 0), (0.6, 0.6, 0), (0, 0, 90), (0, 0, 40)])
def test_scan_from_another_place(dx, dy, turn):
    out = dg.diagnose(seen(cast(SENSOR[0] - dx, SENSOR[1] + dy, SENSOR[2] + turn)), ROBOT, GRID)
    assert [p["code"] for p in out["problems"]] == ["scan_map_mismatch"], out
    assert "compose_scene" in out["problems"][0]["next"]


def test_stale_usd_is_the_cause():
    p = dg.diagnose(seen(cast(SENSOR[0], SENSOR[1], SENSOR[2] + 90)), ROBOT, GRID, stale_usd="compose it again")["problems"]
    assert [x["code"] for x in p] == ["scan_map_mismatch"] and p[0]["next"].startswith("compose it again")


def test_robot_that_drove():
    """The place comes from odom, not from the start pose: 1 m ahead and turned."""
    x, y = START["x"] + math.cos(A), START["y"] + math.sin(A)
    b = math.radians(START["yaw_deg"] + 50)
    ranges = cast(x - 0.032 * math.cos(b), y - 0.032 * math.sin(b), START["yaw_deg"] + 50)
    out = dg.diagnose(seen(ranges, moved=((1.0, 0.0, 0.0), 50.0)), ROBOT, GRID)
    assert out["problems"] == [] and off_map(out) < 0.05
    assert codes(seen(ranges)) == ["scan_map_mismatch"]


def test_odometry_that_drifts_on_purpose():
    """/odom says 1 m ahead while the robot has not moved: the place is the one of /ground_truth/odom."""
    s = seen(moved=((1.0, 0.0, 0.0), 50.0))
    assert codes(s) == ["scan_map_mismatch"]
    s.truth.extend(seen().tf["base_link"])
    out = dg.diagnose(s, ROBOT, GRID)
    assert out["problems"] == [] and off_map(out) < 0.05 and out["robot"]["x"] == 2.005
    assert any("/ground_truth/odom" in n for n in out["notes"])


def test_robot_in_a_wall():
    robot = {**ROBOT, "pose": {**START, "x": 1.5, "y": 2.9}}  # inside the shelf, where the map is occupied
    p = dg.diagnose(seen(cast(*SENSOR)), robot, GRID)["problems"]
    assert [x["code"] for x in p] == ["scan_map_mismatch"] and "inside a wall" in p[0]["what"]
    p = dg.diagnose(seen([INF] * 360), robot, GRID)["problems"]
    assert [x["code"] for x in p] == ["scan_empty"] and "occupied" in p[0]["what"]


# --- a scene that is all right ---


def test_rays_that_pass_are_fine():
    """Glass (inf), an open door and the space under a table: the scan sees farther than the map."""
    assert codes(seen([INF if i % 3 else r for i, r in enumerate(HOME)])) == []
    assert codes(seen([r + 1.5 if i % 2 and r < 0.6 else r for i, r in enumerate(HOME)])) == []


def test_a_wall_ten_centimeters_off_is_fine():
    """The map has cells of 5 cm and bounding boxes, the scan has the real shapes."""
    assert codes(seen([r - 0.1 for r in HOME])) == []


def test_a_shut_door_or_a_person_is_fine():
    assert codes(seen([0.4 if 100 <= i < 250 else r for i, r in enumerate(HOME)])) == []


def test_what_stands_outside_a_glass_front_is_named():
    """With --optics the rays pass three glass walls and hit the building across the street. Looks like a robot in
    another place (the map ends at the walls), so it stays a problem, but the hint names it."""
    n = 80
    cells = bytes(205 if min(i, j, n - 1 - i, n - 1 - j) < 19 else 0 if min(i, j, n - 1 - i, n - 1 - j) == 19 else 254
                  for j in range(n) for i in range(n))
    grid = dg.Grid(0.0, 0.0, 0.1, n, n, cells)
    robot = {**ROBOT, "pose": {**START, "x": 4.032, "y": 4.0, "yaw_deg": 0.0}}
    ranges = cast(4.0, 4.0, 0.0, grid)
    out = dg.diagnose(seen([r if i < 90 else r + 1.5 for i, r in enumerate(ranges)]), robot, grid)
    assert [p["code"] for p in out["problems"]] == ["scan_map_mismatch"] and "glass front" in out["problems"][0]["next"]


def test_few_hits_are_said():
    out = dg.diagnose(seen([r if i < 19 else INF for i, r in enumerate(HOME)]), ROBOT, GRID)
    assert out["problems"] == [] and "only 19 rays" in out["notes"][0]


def test_mirrors_are_fine():
    """139 of 360 returns behind the wall, the worst seen with --optics."""
    assert codes(seen([r + 2.0 if i < 139 else r for i, r in enumerate(HOME)])) == []


def test_one_scan_during_a_reset_is_fine():
    s = seen()
    s.scans[1]["ranges"] = s.scans[2]["ranges"] = cast(SENSOR[0] - 0.6, SENSOR[1] + 0.6, SENSOR[2])
    assert codes(s) == []


def test_no_map_and_outside_the_map():
    out = dg.diagnose(seen(), ROBOT, None)
    assert out["problems"] == [] and "nav/map.yaml" in out["notes"][0]
    out = dg.diagnose(seen([1.0] * 360, moved=((-9.0, 0.0, 0.0), 0.0)), ROBOT, GRID)
    assert out["problems"] == [] and "outside" in out["notes"][0]
    out = dg.diagnose(seen(), ROBOT, None, no_map="cannot read it")
    assert "cannot read it" in out["notes"][0] and not any("has no nav/map.yaml" in n for n in out["notes"])


def test_read_map_errors(tmp_path):
    (tmp_path / "map.yaml").write_text("image: map.pgm\nresolution: 0.05\norigin: [0, 0, 0]\n")
    with pytest.raises(OutputsError, match="map.yaml"):
        dg.read_map(tmp_path / "map.yaml")
    (tmp_path / "map.pgm").write_bytes(b"P5\n# c\n4 4\n255\n\x00")
    with pytest.raises(OutputsError, match="cut short"):
        dg.read_map(tmp_path / "map.yaml")


# --- limits, and values that are not numbers ---


@pytest.mark.parametrize(("bent", "off", "want"), [(11, 0.49, []), (12, 0.53, ["scan_map_mismatch"])])
def test_mismatch_limit(bent, off, want):
    """`bent` of 20 rays end at 60 % of their way."""
    out = dg.diagnose(seen([r * 0.6 if i % 20 < bent and r * 0.6 > 0.2 else r for i, r in enumerate(HOME)]), ROBOT, GRID)
    assert off_map(out) == off and [p["code"] for p in out["problems"]] == want


@pytest.mark.parametrize(("behind", "want"), [(0.85, []), (1.15, ["tf_stale"])])
def test_stale_limit(behind, want):
    s = seen()
    s.tf["base_link"] = deque((t - behind, *e) for t, *e in s.tf["base_link"])
    assert codes(s, None) == want
    s = seen()
    s.scans = [scan(HOME, NOW - behind)]
    assert codes(s) == ["scan_stale" for _ in want]


def test_not_a_number_before_a_reset():
    """The robot blew up and /reset_pose brought it back: the scans from before are left out."""
    s = seen()
    s.tf["base_link"] = deque((t, p, (NAN, 0.0, 0.0) if t < NOW - 0.3 else xyz, q) for t, p, xyz, q in s.tf["base_link"])
    out = dg.diagnose(s, ROBOT, GRID)
    assert out["problems"] == [] and out["robot"]["map"] == "free"


@pytest.mark.parametrize("bad", [NAN, INF])
def test_nothing_finite_to_compare(bad):
    s = seen()
    s.tf_static["base_scan"] = ("base_link", (bad, 0.0, 0.0), Q0)
    t = seen()
    for x in t.scans:
        x["angle_min"] = bad
    for out in (dg.diagnose(s, ROBOT, GRID), dg.diagnose(t, ROBOT, GRID)):
        assert out["robot"] is None and "no usable tf" in out["notes"][0]


@pytest.mark.parametrize("rmax", [INF, 1e9])
def test_no_range_limit(rmax):
    for ranges, want in ((HOME, []), ([INF] * 360, ["scan_empty"])):
        s = seen(ranges)
        for x in s.scans:
            x["range_max"] = rmax
        assert codes(s) == want


def test_undecided():
    s = seen()  # the last /clock is from wall time 104
    for wall, want in ((104.4, False), (104.6, True), (105.9, True), (106.1, False)):
        s.wall = wall
        assert dg.undecided(s) is want
    s.clock = []
    assert dg.undecided(s) is False
