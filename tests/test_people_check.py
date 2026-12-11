"""people_check: counting sideslip, jumps and furniture motion on synthetic tracks: offline."""
from __future__ import annotations

import itertools
import math

from agentic_sim_world_gen import people_check as pc

FPS = 60.0


def straight(n=120, speed=1.2):
    return [(speed * i / FPS, 0.0) for i in range(n)]


def test_clean_walk_has_nothing():
    r = pc.count_motion(straight(), FPS)
    assert r["sideslip_frames"] == 0 and r["jumps"] == 0


def test_sideslip_counted():
    tr = straight()
    # drift sideways at 0.5 m/s for frames 60..89 (the body faces +x): 30 steps, one run
    out = []
    y = 0.0
    for i, (x, _) in enumerate(tr):
        if 60 <= i < 90:
            y += 0.5 / FPS
        out.append((x, y))
    r = pc.count_motion(out, FPS, yaw=[0.0] * len(out))
    assert 28 <= r["sideslip_frames"] <= 32 and r["sideslip_runs"] == 1 and r["jumps"] == 0  # smoothed: +-1 frame
    assert 0.45 < r["max_lateral_speed"] < 0.55


def test_jump_counted():
    out = [(x, y + (0.3 if i >= 70 else 0.0)) for i, (x, y) in enumerate(straight())]
    r = pc.count_motion(out, FPS, yaw=[0.0] * len(out))
    assert r["jumps"] == 1 and r["jump_list"][0]["frame"] == 70
    assert r["jump_list"][0]["lateral"] > 0.15
    assert r["sideslip_frames"] > 0  # 0.3 m in one frame is also a fast sideslip (smoothed over the window)


def test_jump_after_standing_still():
    out = [(0.0, 0.0)] * 30 + [(0.0, 0.3)] * 10
    r = pc.count_motion(out, FPS, seat_yaw=0.0)
    assert r["jumps"] == 1 and r["jump_list"][0]["frame"] == 30


def test_jump_boundary():
    def run(step):
        return pc.count_motion([(0.01 * i, 0.0) for i in range(30)] + [(0.29, step)], FPS, seat_yaw=0.0,
                               slide_speed=1e9)["jumps"]
    assert run(0.14) == 0
    assert run(0.16) == 1


def test_turn_is_not_sideslip():
    r, w, n = 0.5, 1.2 / 0.5, 200  # 1.2 m/s on a circle of 0.5 m, body facing the way it goes
    pts = [(r * math.sin(w * i / FPS), r * (1 - math.cos(w * i / FPS))) for i in range(n)]
    yaw = [w * i / FPS for i in range(n)]
    res = pc.count_motion(pts, FPS, yaw=yaw)
    assert res["sideslip_frames"] == 0 and res["jumps"] == 0


def test_slide_against_facing_counted():
    # facing +x but sliding straight along +y at 0.5 m/s for 20 steps
    tr = [(0.0, 0.5 * max(0, min(i, 40) - 20) / FPS) for i in range(60)]
    r = pc.count_motion(tr, FPS, yaw=[0.0] * 60)
    assert 18 <= r["sideslip_frames"] <= 22 and r["sideslip_runs"] == 1


def test_slide_boundary_and_override():
    def run(speed, **kw):  # constant sideways drift over the whole track: every frame has this speed
        tr = [(0.02 * i, i * speed / FPS) for i in range(40)]
        return pc.count_motion(tr, FPS, yaw=[0.0] * 40, **kw)["sideslip_frames"]
    assert run(0.1) == 0
    assert run(0.24) == 0
    assert run(0.26) == 39  # steps 1..39
    assert run(0.4) == 39
    assert run(0.4, slide_speed=1.0) == 0


def test_hip_sway_is_not_sideslip():
    # walking at 1.2 m/s along +x with the hips swaying sideways 0.03 m amplitude at 1 Hz
    out = [(1.2 * i / FPS, 0.03 * math.sin(2 * math.pi * i / FPS)) for i in range(240)]
    r = pc.count_motion(out, FPS, yaw=[0.0] * len(out))
    assert r["sideslip_frames"] == 0 and r["jumps"] == 0


def test_jump_uses_seat_yaw_slide_uses_yaw():
    # the body faces +x, the seat faces +y; a 0.3 m step along +y is lateral for the body (a jump only if
    # measured across the body), along the seat's facing: no jump, but a sideslip across the body
    out = [(0.0, 0.0)] * 30 + [(0.0, 0.3)] * 30
    both = pc.count_motion(out, FPS, yaw=[0.0] * 60, seat_yaw=math.pi / 2)
    assert both["jumps"] == 0 and both["sideslip_frames"] > 0
    body_only = pc.count_motion(out, FPS, yaw=[0.0] * 60)
    assert body_only["jumps"] == 1


def test_furniture_counts_and_fixed_excluded():
    still = [(1.0, 1.0, 0.4)] * 10
    moved = [(2.0, 1.0, 0.4)] * 5 + [(2.0, 1.0005, 0.4)] * 5
    seat = [(0.0, 0.0, 0.4)] + [(0.1, 0.0, 0.4)] * 9
    r = pc.count_furniture({"table": still, "chair": moved, "bench": seat}, fixed=["bench"])
    assert r["moved"] == ["chair"] and r["moved_frames"] == 1
    assert abs(r["max_final_offset"] - 0.0005) < 1e-9
    assert "bench" not in r["items"]


def test_slow_creep_still_listed():
    creep = [(0.00005 * i, 0.0) for i in range(11)]  # 0.05 mm per frame, 0.5 mm in total
    r = pc.count_furniture({"a": creep})
    assert r["moved_frames"] == 0 and r["moved"] == ["a"]


def test_furniture_boundary():
    def run(d, **kw):
        return pc.count_furniture({"a": [(0.0, 0.0), (d, 0.0)]}, **kw)["moved_frames"]
    assert run(0.00009) == 0
    assert run(0.00011) == 1
    assert run(0.00011, move_tol=0.001) == 0


def run_rows():
    """The rows of a --together run of two seats: the furniture figure is the run's, the same on both."""
    fur = {"watched": 3, "moved": ["cup", "plate"], "max_final_offset": 0.0123, "furniture_scope": "run"}
    return [{"seat": "chair1", "status": "SUCCEEDED", "sideslip_frames": 0, "jumps": 0, "max_lateral_step": 0.01, **fur},
            {"seat": "chair2", "status": "SUCCEEDED", "sideslip_frames": 4, "jumps": 1, "max_lateral_step": 0.2, **fur}]


def cells(line):
    return line.split()


def test_table_rows_sat_not_seated_error():
    rows = [{"seat": "chair1", "status": "SUCCEEDED", "sideslip_frames": 2, "jumps": 1, "max_lateral_step": 0.25,
             "moved": ["a"], "max_final_offset": 0.002},
            {"seat": "chair2", "status": "move timeout", "sideslip_frames": 7, "jumps": 0, "max_lateral_step": 0.0,
             "moved": [], "max_final_offset": 0.0},
            {"seat": "chair3", "status": "error: child failed (exit 1)"}]
    head, *body = pc.table(rows).splitlines()
    assert cells(head) == ["seat", "status", "slide", "jumps", "sit_step[m]", "furn_moved", "furn_off[mm]"]
    assert len(body) == 3
    assert cells(body[0]) == ["chair1", "SUCCEEDED", "2", "1", "0.25", "1", "2.0"]
    assert cells(body[1]) == ["chair2", "move", "timeout", "7", "0", "0.0", "0", "0.0"]
    assert body[2].split(None, 1)[0] == "chair3" and "error: child failed (exit 1)" in body[2]
    assert cells(body[2])[-5:] == ["0", "0", "0.0", "0", "0.0"]  # a row with nothing but a status prints zeros


def test_table_run_scope_prints_the_furniture_once():
    _head, *body = pc.table(run_rows()).splitlines()
    assert len(body) == 3  # two seats and the total
    for line, seat in zip(body[:2], ("chair1", "chair2"), strict=True):
        c = cells(line)
        assert c[0] == seat and c[-2:] == ["run", "run"] and len(c) == 7
    assert "12.3" not in body[0] and "12.3" not in body[1]
    assert body[2].startswith("furniture (whole run)") and "moved 2" in body[2] and "12.3 mm" in body[2]
    assert "cup" in body[2] and "plate" in body[2]


def test_table_seat_scope_has_no_total_line():
    row = {"seat": "c", "status": "SUCCEEDED", "watched": 2, "furniture_scope": "seat", "moved": ["a"],
           "max_final_offset": 0.005}
    lines = pc.table([row]).splitlines()
    assert len(lines) == 2 and cells(lines[1])[-2:] == ["1", "5.0"]


def test_table_nothing_watched_reads_n_a():
    row = {"seat": "c", "status": "SUCCEEDED", "watched": 0, "moved": [], "max_final_offset": 0.0}
    assert cells(pc.table([row]).splitlines()[1])[-2:] == ["n/a", "n/a"]
    run = [{**r, "watched": 0, "moved": [], "max_final_offset": 0.0} for r in run_rows()]
    lines = pc.table(run).splitlines()
    assert all(cells(x)[-2:] == ["n/a", "n/a"] for x in lines[1:3])
    assert lines[3].startswith("furniture (whole run): n/a")


def test_table_watched_but_still_reads_zero():
    row = {"seat": "c", "status": "SUCCEEDED", "watched": 4, "moved": [], "max_final_offset": 0.0}
    assert cells(pc.table([row]).splitlines()[1])[-2:] == ["0", "0.0"]


def test_table_report_without_watched_is_as_before():
    row = {"seat": "c", "status": "SUCCEEDED", "moved": [], "max_final_offset": 0.0}
    assert cells(pc.table([row]).splitlines()[1])[-2:] == ["0", "0.0"]


def test_count_furniture_watched():
    assert pc.count_furniture({})["watched"] == 0  # nothing to measure
    assert pc.count_furniture({"seat": [(0.0, 0.0)] * 5}, fixed=["seat"])["watched"] == 0
    still = pc.count_furniture({"cup": [(0.0, 0.0, 0.4)] * 10})
    assert still["watched"] == 1 and still["moved"] == [] and still["max_final_offset"] == 0.0
    assert pc.count_furniture({"cup": [(0.0, 0.0), (0.5, 0.0)], "box": [(0.0, 0.0)] * 2})["watched"] == 2


def test_furniture_result_scope():
    poses = {"cup": [(0.0, 0.0), (0.5, 0.0)]}
    fur, scope = pc.furniture_result(poses, 2)
    assert scope == "run" and fur["watched"] == 1 and fur["moved"] == ["cup"]
    assert pc.furniture_result(poses, 1)[1] == "seat"
    assert pc.furniture_result(poses, 2, move_tol=1.0)[0]["moved"] == []  # move_tol is passed on


def test_jump_only_in_sit_section():
    # a big lateral step (0.3 m) while walking (frame 40), a small one (0.05 m) after sit was issued (frame 100)
    tr = [(0.01 * i, 0.3 if i >= 40 else 0.0) for i in range(150)]
    tr = [(x, y + (0.05 if i >= 100 else 0.0)) for i, (x, y) in enumerate(tr)]
    r = pc.count_run(tr, FPS, sit_start=90, yaw=[0.0] * len(tr), seat_yaw=0.0)
    assert r["jumps"] == 0 and abs(r["max_lateral_step"] - 0.05) < 1e-3
    assert abs(r["walk_max_lateral_step"] - 0.3) < 1e-3
    # same track, but the big step is inside the sit section: now it is a jump, reported with whole-track frame
    r = pc.count_run(tr, FPS, sit_start=30, yaw=[0.0] * len(tr), seat_yaw=0.0)
    assert r["jumps"] == 1 and r["jump_list"][0]["frame"] == 40
    # never sat: no sit section, no jumps
    r = pc.count_run(tr, FPS, sit_start=None, yaw=[0.0] * len(tr), seat_yaw=0.0)
    assert r["jumps"] == 0 and r["walk_max_lateral_step"] > 0.29


def test_pick_spawn_clear_and_nearest_to_center():
    everywhere = lambda x, y: (x, y)
    box = (-0.3, -0.3, 0.3, 0.3)  # the centre is inside an object
    x, y = pc.pick_spawn((0.0, 0.0), everywhere, [box])
    assert abs(math.hypot(x, y) - 0.9) < 0.3  # nearest grid point 0.6 m or more from the box
    assert max(box[0] - x, x - box[2], box[1] - y, y - box[3]) >= 0.6
    assert pc.pick_spawn((0.0, 0.0), everywhere, []) == (0.0, 0.0)


def test_pick_spawn_needs_navmesh_and_may_fail():
    off_mesh = lambda x, y: (x + 1.0, y) if x < 0 else (x, y)  # snapped far = not on the navmesh
    x, _ = pc.pick_spawn((0.0, 0.0), off_mesh, [])
    assert x >= 0
    assert pc.pick_spawn((0.0, 0.0), lambda x, y: None, []) is None
    assert pc.pick_spawn((0.0, 0.0), lambda x, y: (x, y), [(-100, -100, 100, 100)]) is None


def test_sideslip_ranges_phase_and_route():
    # 3 s at 60 fps: walks along x, slides sideways in frames 20-39 (walk) and 80-139 (sit issued at frame 100)
    tr = []
    x = y = 0.0
    for i in range(180):
        x += 0.01
        if 20 <= i < 40 or 80 <= i < 140:
            y += 0.02
        tr.append((x, y))
    yaw = [0.0] * len(tr)
    r = pc.count_run(tr, FPS, sit_start=100, yaw=yaw, seat_yaw=0.0, route_points=30)
    rg = r["sideslip_ranges"]
    assert [x["phase"] for x in rg] == ["walk", "walk", "sit"]
    assert rg[0]["start"] >= 10 and rg[0]["end"] <= 50
    assert rg[1]["end"] == 99 and rg[2]["start"] == 100 and rg[2]["end"] <= 150
    assert sum(x["frames"] for x in rg) == r["sideslip_frames"]
    assert abs(rg[2]["t_start"] - 100 / FPS) < 1e-3
    rt = r["route"]
    assert len(rt) <= 35 and rt[0][0] == 0.0 and abs(rt[-1][0] - 179 / FPS) < 1e-3
    assert any(abs(p[0] - 100 / FPS) < 1e-3 for p in rt) and r["sit_start"] == 100
    ts = [p[0] for p in rt]
    assert ts == sorted(set(ts))
    # never sat: everything is walk
    r = pc.count_run(tr, FPS, sit_start=None, yaw=yaw, seat_yaw=0.0)
    assert r["sit_start"] is None and {x["phase"] for x in r["sideslip_ranges"]} == {"walk"}
    assert r["sideslip_frames"] == sum(x["frames"] for x in r["sideslip_ranges"])
    # sat from the first frame: everything is sit
    r = pc.count_run(tr, FPS, sit_start=0, yaw=yaw, seat_yaw=0.0)
    assert r["sideslip_ranges"] and {x["phase"] for x in r["sideslip_ranges"]} == {"sit"}
    assert r["sideslip_frames"] == sum(x["frames"] for x in r["sideslip_ranges"])
    assert r["route"][0][0] == 0.0
    assert pc.thin_route([], FPS) == [] and len(pc.thin_route(tr, FPS, 1000)) == 180


def test_sit_start_at_last_frame_and_past_the_end():
    # slides sideways in frames 20-39 and again 120-179 (up to the last frame of 180)
    tr = []
    x = y = 0.0
    for i in range(180):
        x += 0.01
        if 20 <= i < 40 or i >= 120:
            y += 0.02
        tr.append((x, y))
    n = len(tr)
    yaw = [0.0] * n
    whole = pc.count_run(tr, FPS, sit_start=None, yaw=yaw, seat_yaw=0.0)["sideslip_ranges"]
    assert whole[-1]["end"] == n - 1 and {x["phase"] for x in whole} == {"walk"}
    # sit issued at the last frame: only that frame is "sit", the range crossing it is split in two
    r = pc.count_run(tr, FPS, sit_start=n - 1, yaw=yaw, seat_yaw=0.0, route_points=30)
    rg = r["sideslip_ranges"]
    assert [x["phase"] for x in rg] == ["walk", "walk", "sit"]
    assert (rg[1]["start"], rg[1]["end"]) == (whole[-1]["start"], n - 2)
    assert (rg[2]["start"], rg[2]["end"], rg[2]["frames"]) == (n - 1, n - 1, 1)
    assert abs(rg[2]["t_start"] - (n - 1) / FPS) < 1e-3 and rg[2]["t_end"] == rg[2]["t_start"]
    assert sum(x["frames"] for x in rg) == r["sideslip_frames"]
    assert r["sit_start"] == n - 1 and r["jumps"] == 0 and r["jump_list"] == []  # a one-frame sit section has no step
    rt = r["route"]
    assert [p[0] for p in rt].count(round((n - 1) / FPS, 4)) == 1  # the last frame is kept once, not twice
    assert rt[0][0] == 0.0 and abs(rt[-1][0] - (n - 1) / FPS) < 1e-3 and all(a[0] < b[0] for a, b in itertools.pairwise(rt))
    # sit issued past the end (never reached): nothing is "sit", the ranges are those of the whole walk
    for k in (n, n + 50):
        r = pc.count_run(tr, FPS, sit_start=k, yaw=yaw, seat_yaw=0.0, route_points=30)
        rg = r["sideslip_ranges"]
        assert {x["phase"] for x in rg} == {"walk"}
        assert [(x["start"], x["end"]) for x in rg] == [(x["start"], x["end"]) for x in whole]
        assert sum(x["frames"] for x in rg) == r["sideslip_frames"]
        assert r["jumps"] == 0 and r["jump_list"] == [] and r["sit_start"] == k
        rt = r["route"]
        assert [p[0] for p in rt].count(round((n - 1) / FPS, 4)) == 1  # the last frame once, no frame >= len(track)
        assert rt[0][0] == 0.0 and abs(rt[-1][0] - (n - 1) / FPS) < 1e-3 and all(a[0] < b[0] for a, b in itertools.pairwise(rt))
