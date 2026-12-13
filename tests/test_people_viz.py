"""people_viz: what to look at after a people check: offline, matplotlib on Agg."""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import pytest
from test_people_check_script import fake_ffmpeg, run_parent

from agentic_sim_world_gen import people_check as pc
from agentic_sim_world_gen import people_viz as pv

FPS = 24.0


def seat_row(name, jump_at=None, slide=None, status="sat", n=240, sit_start=100):
    """One seat's row, made by pc.count_run from a synthetic track (walk along +x, then sit; a jump of 0.3 m
    sideways at frame `jump_at`, a sideways drift over the frames `slide`)."""
    track, y = [], 0.0
    for i in range(n):
        if slide and slide[0] <= i < slide[1]:
            y += 0.6 / FPS
        if jump_at is not None and i >= jump_at:
            y_off = 0.3
        else:
            y_off = 0.0
        track.append((1.0 * i / FPS, y + y_off))
    row = {"seat": name, "status": status, "frames": n}
    row.update(pc.count_run(track, FPS, sit_start=sit_start, yaw=[0.0] * n, seat_yaw=0.0))
    return row


def report(*rows):
    return {"usd": "x.usda", "fps": FPS, "spawn": [0.0, 0.0], "seats": list(rows)}


def test_all_seated_gives_one_plot():
    v = pv.choose(report(seat_row("a"), seat_row("b")), "auto")
    assert [(x["kind"], x["seat"], x["file"], x["reason"]) for x in v] == [
        ("plot", None, "plot.png", "all seated, no jumps")]


def test_none_is_empty():
    assert pv.choose(report(seat_row("a", jump_at=120)), "none") == []


def test_jump_gives_a_clip_centred_on_it():
    row = seat_row("a", jump_at=120)
    assert row["jumps"] == 1
    v = pv.choose(report(row, seat_row("b")), "auto")
    assert len(v) == 1 and v[0]["kind"] == "video" and v[0]["seat"] == "a"
    assert v[0]["frames"] == [120 - 48, 120 + 48] and v[0]["file"] == "clip_a_1.mp4" and "jump" in v[0]["reason"]


def test_big_slide_gives_a_clip_small_one_does_not():
    big = seat_row("a", slide=(110, 170))  # 60 frames sideways at 0.6 m/s
    small = seat_row("b", slide=(110, 115))
    v = pv.choose(report(big, small), "auto")
    assert [(x["kind"], x["seat"]) for x in v] == [("video", "a")]
    a, b = v[0]["frames"]
    assert a <= big["sideslip_ranges"][0]["start"] - 48 + 1 or a == 0
    assert b - a + 1 <= 8 * FPS and "slide" in v[0]["reason"]


def test_clip_is_capped_and_centred_on_the_problem():
    big = seat_row("a", slide=(100, 200), n=300, sit_start=50)  # 100 frames > 8 s * 24 = 192 once padded
    v = pv.choose(report(big), "auto")
    a, b = v[0]["frames"]
    assert b - a + 1 == 192
    (r,) = big["sideslip_ranges"]
    assert abs((a + b) / 2 - (r["start"] + r["end"]) / 2) <= 1


def test_close_jumps_merge_far_ones_stay_and_two_at_most():
    wins = pv.clip_windows([(100, 100, "j1"), (110, 110, "j2"), (400, 400, "j3"), (900, 900, "j4")], FPS, 1200)
    assert len(wins) == 2  # j1+j2 merged, then the two longest of three; j3 and j4 are the same length -> j3 first
    assert wins[0]["frames"][0] < wins[1]["frames"][0]
    assert wins[0]["what"] == "j1, j2"


def test_window_is_clamped_to_the_track():
    (w,) = pv.clip_windows([(5, 5, "j")], FPS, 100)
    assert w["frames"] == [0, 53]
    (w,) = pv.clip_windows([(99, 99, "j")], FPS, 100)
    assert w["frames"][1] == 100


def test_not_seated_gives_shot_and_plot_with_seat_name():
    v = pv.choose(report(seat_row("a", status="move FAILED"), seat_row("b")), "auto")
    assert [(x["kind"], x["seat"]) for x in v] == [("shot", "a"), ("plot", None)]
    assert "a" in v[1]["reason"] and "FAILED" in v[0]["reason"]


def test_error_row_has_no_shot_only_the_reason_in_the_plot():
    rep = report({"seat": "e", "status": "error: child failed (exit 1)"}, seat_row("b"))
    v = pv.choose(rep, "auto")
    assert [(x["kind"], x["seat"]) for x in v] == [("plot", None)] and "e" in v[0]["reason"]


def test_explicit_modes_give_only_their_kind_for_every_seat():
    rep = report(seat_row("a"), seat_row("b", jump_at=130))
    assert [(x["kind"], x["seat"]) for x in pv.choose(rep, "plot")] == [("plot", None)]
    assert [(x["kind"], x["seat"]) for x in pv.choose(rep, "shot")] == [("shot", "a"), ("shot", "b")]
    v = pv.choose(rep, "video")
    assert [(x["kind"], x["seat"]) for x in v] == [("video", "a"), ("video", "b")]
    assert v[0]["frames"] == [100 - 48, 100 + 48] and "sit_start" in v[0]["reason"]
    assert v[1]["frames"] == [130 - 48, 130 + 48]


def test_bad_mode():
    with pytest.raises(ValueError):
        pv.choose(report(), "everything")


def test_camera_azimuth_is_in_front_and_to_the_side():
    assert pv.camera_azimuth(0.0) == pytest.approx(30.0)
    assert pv.camera_azimuth(-math.pi / 2) == pytest.approx(300.0)
    assert 0 <= pv.camera_azimuth(7.0) < 360


def test_ffmpeg_cmd_half_speed():
    cmd = pv.ffmpeg_cmd("/t/frames", 24.0, "/o/c.mp4")
    assert cmd[0] == "ffmpeg" and cmd[cmd.index("-framerate") + 1] == "12"
    assert cmd[cmd.index("-i") + 1] == "/t/frames/%05d.png" and cmd[-1] == "/o/c.mp4"


def test_viz_lines():
    lines = pv.viz_lines([{"kind": "video", "file": "clip_a_1.mp4", "reason": "a: jump 0.30 m", "frames": [72, 168],
                           "reproduced": True}, {"kind": "plot", "file": "plot.png", "reason": "x", "error": "no mpl"}])
    assert lines[0] == "video clip_a_1.mp4 — a: jump 0.30 m frames 72-168 reproduced=true"
    assert lines[1].endswith("ERROR: no mpl")


FIXTURE = Path(__file__).parent / "fixtures" / "people_report.json"


def test_plot_writes_a_png(tmp_path):
    out = pv.plot(json.loads(FIXTURE.read_text()), tmp_path / "sub" / "plot.png")
    assert out.stat().st_size > 1000 and out.read_bytes()[:4] == b"\x89PNG"


def test_plot_without_scene_and_with_a_seat_filter(tmp_path):
    rep = json.loads(FIXTURE.read_text())
    del rep["scene"]
    assert pv.plot(rep, tmp_path / "a.png").stat().st_size > 1000
    assert pv.plot(rep, tmp_path / "b.png", seats=[rep["seats"][0]["seat"]]).stat().st_size > 1000


def test_plot_survives_a_row_without_a_route(tmp_path):
    rep = json.loads(FIXTURE.read_text())
    rep["seats"].append({"seat": "e", "status": "error: child failed (exit 1)"})
    assert pv.plot(rep, tmp_path / "c.png").stat().st_size > 1000


SCRIPT = Path(__file__).parents[1] / "scripts" / "isaac" / "check_people.py"


def run_script(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=120)


def test_script_draws_the_plot_from_a_report_without_isaac(tmp_path):
    r = run_script("--viz", "plot", "--from-report", str(FIXTURE), "--viz-dir", str(tmp_path / "v"))
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "v" / "plot.png").stat().st_size > 1000
    assert "plot " in r.stdout and "plot.png" in r.stdout


def test_script_from_report_writes_viz_into_the_report_and_defaults_the_dir(tmp_path):
    src = tmp_path / "people.json"
    src.write_text(FIXTURE.read_text())
    r = run_script("--viz", "plot", "--from-report", str(src), "--report", str(tmp_path / "out.json"))
    assert r.returncode == 0, r.stderr
    viz = json.loads((tmp_path / "out.json").read_text())["viz"]
    assert [v["kind"] for v in viz] == ["plot"] and Path(viz[0]["file"]) == tmp_path / "people_viz" / "plot.png"
    assert Path(viz[0]["file"]).exists()


def test_script_viz_needs_somewhere_to_write():
    r = run_script("--viz", "plot", "scene.usda")
    assert r.returncode == 2 and "--report or --viz-dir" in r.stderr


def test_script_needs_a_scene_without_from_report():
    r = run_script("--viz", "none")
    assert r.returncode == 2 and "usd" in r.stderr


def test_grid_rows_marks_navmesh_cells_in_the_scene_layout():
    floor = [1.0, 2.0, 1.3, 2.2]  # 6 x 4 cells of 0.05 m
    assert pv.grid_origin(floor, 0.05) == [1.025, 2.025]

    def closest(x, y):  # the navmesh is the left half (x < 1.15); elsewhere the nearest point is 0.1 m away
        return (x, y, 0.0) if x < 1.15 else (x - 0.1, y, 0.0)
    rows = pv.grid_rows(closest, floor, 0.05)
    assert rows == ["111000"] * 4
    assert pv.grid_rows(lambda x, y: None, floor, 0.05) == ["000000"] * 4


def test_grid_rows_row_j_is_y_and_char_i_is_x():
    floor = [0.0, 0.0, 0.2, 0.1]
    rows = pv.grid_rows(lambda x, y: (x, y) if (x > 0.1 and y < 0.05) else None, floor, 0.05)
    assert rows == ["0011", "0000"]


def test_keep_files_keeps_the_shots_the_plan_wants():
    plan = pv.choose(report(seat_row("a"), seat_row("b", status="sit timeout")), "auto")
    keep, drop = pv.keep_files(plan, ["/o/shot_a.png", "/o/shot_b.png"])
    assert keep == ["/o/shot_b.png"] and drop == ["/o/shot_a.png"]
    keep, drop = pv.keep_files(pv.choose(report(seat_row("a")), "shot"), ["shot_a.png"])
    assert keep == ["shot_a.png"] and drop == []
    assert pv.keep_files(pv.choose(report(seat_row("a")), "auto"), ["shot_a.png"]) == ([], ["shot_a.png"])


def test_parse_record_and_child_args():
    assert pv.parse_record("72:168") == (72, 168)
    for bad in ("5", "9:3", "-1:4", "a:b"):
        with pytest.raises(ValueError):
            pv.parse_record(bad)
    assert pv.child_args("c1", ["--seconds", "40"]) == ["--one-seat", "c1", "--seconds", "40"]
    assert pv.child_args("c1", ["--seconds", "40"], shot="/o/shot_c1.png") == [
        "--one-seat", "c1", "--seconds", "40", "--shot", "/o/shot_c1.png"]
    assert pv.child_args("c1", [], record=(72, 168), record_dir="/t/f") == [
        "--one-seat", "c1", "--record", "72:168", "--record-dir", "/t/f"]
    with pytest.raises(ValueError):
        pv.child_args("c1", [], record=(1, 2))


def test_reproduced_needs_a_problem_inside_the_clip():
    row = seat_row("a", jump_at=120)
    assert row["jumps"] == 1
    assert pv.reproduced(row, 70, 170)
    assert not pv.reproduced(row, 0, 100)
    assert not pv.reproduced(seat_row("b"), 0, 239)
    slide = seat_row("c", slide=(110, 170))
    assert pv.reproduced(slide, 150, 239) and not pv.reproduced(slide, 0, 90)


def test_record_name_and_normal_mode(tmp_path):
    import os

    assert pv.record_name(75, 72) == "00003.png"
    assert pv.record_log_line(75, 72, 90) == "00003.png track=75 app=90"
    f = tmp_path / "a.png"
    f.write_bytes(b"x")
    f.chmod(0o600)
    pv.normal_mode(f)
    mask = os.umask(0)
    os.umask(mask)
    assert (f.stat().st_mode & 0o777) == 0o666 & ~mask


def two_seats():
    """Scenario: a sat but jumped (a clip), b did not sit (a shot); both children write what they are asked for."""
    a, b = seat_row("a", jump_at=120), seat_row("b", status="move timeout")
    return {"list": {"seat_ids": ["a", "b"]},
            "seats": {"a": {"report": {"seats": [a], "fps": FPS}, "shot": True, "frames": True},
                      "b": {"report": {"seats": [b], "fps": FPS}, "shot": True, "frames": True}}}


def test_script_keeps_the_report_when_ffmpeg_is_missing(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    r, rep, _ = run_parent(tmp_path, two_seats(), "--viz", "video", "--seat", "a", path=str(empty))
    video = [v for v in rep["viz"] if v["kind"] == "video"]
    assert len(video) == 1 and video[0]["error"].startswith("ffmpeg could not run")
    assert [x["seat"] for x in rep["seats"]] == ["a"]  # the numbers are kept
    assert r.returncode == 1  # a viz error counts like an error


def test_ffmpeg_failure_is_a_viz_error_and_exit_1(tmp_path):
    r, rep, _ = run_parent(tmp_path, two_seats(), "--viz", "video", "--seat", "a", path=fake_ffmpeg(tmp_path, fail=True))
    assert r.returncode == 1
    assert "errors" not in rep and [x["seat"] for x in rep["seats"]] == ["a"]
    assert "ffmpeg failed (exit 1): boom" in rep["viz"][0]["error"]
    assert "ERROR: ffmpeg failed" in r.stdout


def test_auto_keeps_the_shot_of_the_seat_that_did_not_sit_and_makes_the_clip(tmp_path):
    r, rep, cmds = run_parent(tmp_path, two_seats(), "--viz", "auto", path=fake_ffmpeg(tmp_path))
    assert r.returncode == 0, r.stderr  # b did not sit but nothing is an error
    d = tmp_path / "people_viz"
    assert not (d / "shot_a.png").exists()  # a sat: auto shoots every seat, only the wanted ones stay
    assert (d / "shot_b.png").exists()
    assert sorted(v["kind"] for v in rep["viz"]) == ["plot", "shot", "video"]
    clip = next(v for v in rep["viz"] if v["kind"] == "video")
    assert clip["seat"] == "a" and Path(clip["file"]) == d / "clip_a_1.mp4" and Path(clip["file"]).read_bytes() == b"mp4"
    assert clip["reproduced"] is True  # the recording run counted the jump again
    assert "reproduced=true" in r.stdout
    rec = [c for c in cmds if "--record" in c]
    assert len(rec) == 1 and "--one-seat" in rec[0] and rec[0][rec[0].index("--one-seat") + 1] == "a"


def test_clip_is_not_reproduced_when_the_recording_run_does_not_jump(tmp_path):
    sc = two_seats()
    sc["seats"]["a"]["record_report"] = {"seats": [seat_row("a")], "fps": FPS}
    r, rep, _ = run_parent(tmp_path, sc, "--viz", "video", "--seat", "a", path=fake_ffmpeg(tmp_path))
    assert r.returncode == 0
    assert rep["viz"][0]["reproduced"] is False


def test_shot_that_was_not_taken_is_an_error_and_exit_1(tmp_path):
    sc = two_seats()
    sc["seats"]["b"]["shot"] = False
    r, rep, _ = run_parent(tmp_path, sc, "--viz", "shot", "--seat", "b")
    assert r.returncode == 1
    assert rep["viz"][0]["error"].startswith("the shot was not taken")
    assert "the shot was not taken" in r.stdout


def test_clean_viz_exits_0(tmp_path):
    r, rep, _ = run_parent(tmp_path, two_seats(), "--viz", "auto", path=fake_ffmpeg(tmp_path))
    assert r.returncode == 0 and not any("error" in v for v in rep["viz"])


def test_together_and_one_seat_do_not_support_viz(tmp_path):
    r = run_script("--together", "--viz", "auto", "x.usda", "--report", str(tmp_path / "r.json"))
    assert r.returncode == 2 and "--together does not support --viz" in r.stderr
    r = run_script("--one-seat", "a", "--viz", "plot", "x.usda", "--report", str(tmp_path / "r.json"))
    assert r.returncode == 2 and "--one-seat does not support --viz" in r.stderr


def test_together_viz_is_refused_before_the_missing_report_check():
    r = run_script("--together", "--viz", "auto", "x.usda")  # no --report, no --viz-dir
    assert r.returncode == 2 and "--together does not support --viz" in r.stderr
    assert "--viz needs --report" not in r.stderr


def test_choose_without_seats_says_no_seats_checked():
    plan = pv.choose(report(), "auto")
    assert [(v["kind"], v["reason"]) for v in plan] == [("plot", "no seats checked")]
    assert pv.choose(report(seat_row("a")), "auto")[0]["reason"] == "all seated, no jumps"


def test_nothing_made_line():
    assert pv.nothing_made_line(["video"]).startswith("viz: nothing made (video skipped")
    assert pv.nothing_made_line(["shot", "video"]).startswith("viz: nothing made (shot, video skipped")
    assert pv.nothing_made_line([]).startswith("viz: nothing made (")


def test_from_report_says_so_when_it_made_nothing(tmp_path):
    src = tmp_path / "people.json"
    src.write_text(json.dumps(report(seat_row("a", jump_at=120))))  # all sat, one jump: auto wants a video
    out = tmp_path / "out.json"
    r = run_script("--viz", "auto", "--from-report", str(src), "--report", str(out))
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == pv.nothing_made_line(["video"])
    rep = json.loads(out.read_text())
    assert rep["viz"] == [] and rep["viz_skipped"] == ["video"]


def test_nothing_made_without_a_skip_still_says_so(tmp_path):
    r, rep, _ = run_parent(tmp_path, {"list": {"seat_ids": ["a"]}, "seats": {"a": {"report": {"seats": [{"seat": "a", "status": "error: boom"}], "fps": FPS}}}},
                           "--viz", "shot")
    assert r.returncode == 0 and rep["viz"] == [] and "viz_skipped" not in rep  # no track: no shot
    assert r.stdout.strip().splitlines()[-1] == pv.nothing_made_line([])
