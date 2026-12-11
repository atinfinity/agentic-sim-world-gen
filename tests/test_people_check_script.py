"""scripts/isaac/check_people.py, parent side: the children (Isaac Sim) are played by a script of answers.

The parent is run in a subprocess with `subprocess.run` replaced: a child's answer comes from a scenario JSON
(`list`: the seat listing's report or null for none; `seats`: per seat id the report, the exit code, or `slow`;
`shot` / `frames` make a child write the still / the recorded frame it was asked for, `record_report` is the
report of the recording run when it differs), and every child command is logged. ffmpeg is not played: it is the
real call, so a test puts an executable of its own first on PATH (`fake_ffmpeg`). Nothing here needs Isaac Sim.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "isaac" / "check_people.py"

FAKE_PARENT = """
import json, runpy, subprocess, sys
from pathlib import Path

real_run = subprocess.run
SCENARIO = json.loads(Path(sys.argv[1]).read_text())
LOG = Path(sys.argv[1]).with_suffix(".log")


def fake_run(cmd, *a, **kw):  # stands in for one child process
    if cmd[0] == "ffmpeg":
        return real_run(cmd, *a, **kw)
    args = cmd[2:]  # after the interpreter and the script
    with LOG.open("a") as f:
        f.write(json.dumps(args) + "\\n")
    out = Path(args[args.index("--report") + 1])
    if "--list-seats" in args:
        if SCENARIO["list"] is not None:
            out.write_text(json.dumps(SCENARIO["list"]))
        return subprocess.CompletedProcess(cmd, SCENARIO.get("list_rc", 0))
    spec = SCENARIO["seats"][args[args.index("--one-seat") + 1]]
    if spec.get("slow"):  # a real process that outlives the timeout the parent passes
        return real_run([sys.executable, "-c", "import time; time.sleep(30)"], *a, **kw)
    recording = "--record-dir" in args
    report = spec.get("record_report") if recording and "record_report" in spec else spec.get("report")
    if report is not None:
        out.write_text(json.dumps(report))
    if spec.get("shot") and "--shot" in args:
        shot = Path(args[args.index("--shot") + 1])
        shot.parent.mkdir(parents=True, exist_ok=True)  # the real child makes the directory too
        shot.write_bytes(b"png")
    if spec.get("frames") and recording:
        d = Path(args[args.index("--record-dir") + 1])
        d.mkdir(parents=True, exist_ok=True)
        (d / "00000.png").write_bytes(b"x")
    return subprocess.CompletedProcess(cmd, spec.get("rc", 0))


subprocess.run = fake_run
sys.argv = sys.argv[2:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def sat(name):
    return {"seats": [{"seat": name, "status": "sat", "sideslip_frames": 0, "jumps": 0}], "fps": 60.0}


def fake_ffmpeg(tmp_path, fail=False):
    """A directory with an `ffmpeg` that writes its last argument (or, with `fail`, prints to stderr and exits 1);
    pass it to run_parent as `path`. Without `path` the real PATH is used."""
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    exe = d / "ffmpeg"
    body = ("import sys\nprint('boom', file=sys.stderr)\nsys.exit(1)\n" if fail else
            "import sys\nopen(sys.argv[-1], 'wb').write(b'mp4')\n")
    exe.write_text(f"#!{sys.executable}\n{body}")
    exe.chmod(0o755)
    return str(d)


def run_parent(tmp_path, scenario, *args, path=None):
    """Run the parent on `scenario`; return (process, report, the child commands as lists of arguments). `path`:
    the PATH the parent gets (a directory, "" for an empty PATH); default: the real one."""
    sc = tmp_path / "scenario.json"
    sc.write_text(json.dumps(scenario))
    parent = tmp_path / "parent.py"
    parent.write_text(FAKE_PARENT)
    out = tmp_path / "out.json"
    r = subprocess.run([sys.executable, str(parent), str(sc), str(SCRIPT), "x.usda", "--report", str(out), *args],
                       capture_output=True, text=True, timeout=120,
                       env=None if path is None else {"PATH": path})
    log = sc.with_suffix(".log")
    cmds = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return r, json.loads(out.read_text()), cmds


def started(cmds):
    """The seat ids whose children were started."""
    return [c[c.index("--one-seat") + 1] for c in cmds if "--one-seat" in c]


def test_all_seats_sat_exit_0(tmp_path):
    sc = {"list": {"seat_ids": ["a", "b"]}, "seats": {"a": {"report": sat("a")}, "b": {"report": sat("b")}}}
    r, rep, cmds = run_parent(tmp_path, sc)
    assert r.returncode == 0, r.stderr
    assert "errors" not in rep and [x["seat"] for x in rep["seats"]] == ["a", "b"]
    assert started(cmds) == ["a", "b"]


def test_empty_listing_is_not_no_report(tmp_path):
    msg = "no seats found (spec needs `actors` and objects with `seat`)"
    r, rep, cmds = run_parent(tmp_path, {"list": {"seat_ids": [], "seats": [], "error": msg}, "list_rc": 1, "seats": {}})
    assert r.returncode == 1
    assert rep["errors"] == [msg]
    assert started(cmds) == [] and rep["seats"] == []


def test_empty_listing_without_a_child_message_gets_the_default(tmp_path):
    r, rep, cmds = run_parent(tmp_path, {"list": {"seat_ids": []}, "list_rc": 1, "seats": {}})
    assert r.returncode == 1
    assert rep["errors"] == ["no seats found"]
    assert started(cmds) == []


def test_seat_is_named_when_the_listing_is_empty(tmp_path):
    msg = "no seats found (spec needs `actors` and objects with `seat`)"
    r, rep, cmds = run_parent(tmp_path, {"list": {"seat_ids": [], "error": msg}, "list_rc": 1, "seats": {}},
                              "--seat", "x", "--seat", "x", "--seat", "y")
    assert r.returncode == 1
    assert rep["errors"][0] == msg and len(rep["errors"]) == 3  # a repeated name is said once
    assert "'x'" in rep["errors"][1] and "'y'" in rep["errors"][2]
    assert all("no seats" in e for e in rep["errors"][1:])
    assert started(cmds) == []


def test_listing_without_a_report_says_no_report(tmp_path):
    r, rep, cmds = run_parent(tmp_path, {"list": None, "list_rc": 3, "seats": {}})
    assert r.returncode == 1
    assert len(rep["errors"]) == 1 and "exit 3" in rep["errors"][0] and "no report" in rep["errors"][0]
    assert started(cmds) == []


def test_unknown_seat_is_named_and_not_started(tmp_path):
    sc = {"list": {"seat_ids": ["a", "b"]}, "seats": {"a": {"report": sat("a")}, "b": {"report": sat("b")}}}
    r, rep, cmds = run_parent(tmp_path, sc, "--seat", "a", "--seat", "nosuch")
    assert r.returncode == 1
    assert len(rep["errors"]) == 1 and "nosuch" in rep["errors"][0]
    assert "--list-seats" in cmds[0]  # asked first, even though --seat was given
    assert started(cmds) == ["a"]  # the known seat still runs, the unknown one has no child
    assert [x["seat"] for x in rep["seats"]] == ["a"]


def test_known_seat_alone_is_not_an_error(tmp_path):
    sc = {"list": {"seat_ids": ["a", "b"]}, "seats": {"b": {"report": sat("b")}}}
    r, rep, cmds = run_parent(tmp_path, sc, "--seat", "b")
    assert r.returncode == 0 and "errors" not in rep
    assert started(cmds) == ["b"]


def test_hung_child_is_an_error_and_the_next_seat_runs(tmp_path):
    sc = {"list": {"seat_ids": ["slow", "b"]}, "seats": {"slow": {"slow": True}, "b": {"report": sat("b")}}}
    t0 = time.monotonic()
    r, rep, cmds = run_parent(tmp_path, sc, "--child-timeout", "1")
    assert time.monotonic() - t0 < 10  # the sleeping child lives 30 s
    assert r.returncode == 1
    rows = {x["seat"]: x["status"] for x in rep["seats"]}
    assert rows == {"slow": "error: timed out after 1 s", "b": "sat"}
    assert rep["errors"] == ["slow: timed out after 1 s"]
    assert started(cmds) == ["slow", "b"]


def test_front_dist_and_full_track_reach_the_child(tmp_path):
    sc = {"list": {"seat_ids": ["a"]}, "seats": {"a": {"report": sat("a")}}}
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    *_, cmds = run_parent(tmp_path / "x", sc, "--seat", "a", "--front-dist", "0.4", "--full-track")
    child = next(c for c in cmds if "--one-seat" in c)
    assert child[child.index("--front-dist") + 1] == "0.4" and "--full-track" in child
    *_, cmds = run_parent(tmp_path / "y", sc, "--seat", "a")
    child = next(c for c in cmds if "--one-seat" in c)
    assert child[child.index("--front-dist") + 1] == "0.6" and "--full-track" not in child
