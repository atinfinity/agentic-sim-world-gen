"""service: the Isaac Sim part (moved from service/__init__.py). Names defined in service/__init__.py are read through
`core` at call time, so `monkeypatch.setattr(service, ...)` reaches them; names of another submodule through that
module (`_photos.<name>`: `core.<name>` is the re-exported copy, which a patch of the module does not change). Names
defined here, and what this module imports (`solve`, `check`, ...), are looked up here: patch `service.isaac` for
those."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import isaac_worker
from agentic_sim_world_gen import service as core
from agentic_sim_world_gen.scene.spec import Assumption, InputRef, ResolvedScene, SdgSpec
from agentic_sim_world_gen.service import photos as _photos
from agentic_sim_world_gen.service import read as _read

# --- Isaac Sim --------------------------------------------------------------

CHECK_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "isaac" / "check_scene.py"


FRONT_VIEWS_SCRIPT = CHECK_SCRIPT.with_name("front_views.py")


RENDER_VIEW_SCRIPT = CHECK_SCRIPT.with_name("render_view.py")


SDG_SCRIPT = CHECK_SCRIPT.with_name("sdg.py")


NAV_MAP_SCRIPT = CHECK_SCRIPT.with_name("nav_map.py")
URDF_SCRIPT = CHECK_SCRIPT.with_name("import_urdf.py")
# Part of the cache key of a converted URDF: the extension (Isaac Sim 6.1) and the importer settings import_urdf.py uses.
URDF_IMPORTER = "isaacsim.asset.importer.urdf 3.11.10; fix_base=False merge_fixed_joints=False wheels=velocity"


def isaac_python() -> Path | None:
    """ISAACSIM_PYTHON (python of a venv with the pip package `isaacsim`) wins over
    ISAACSIM_PATH/python.sh (standalone install, default ~/isaacsim)."""
    if env := os.environ.get("ISAACSIM_PYTHON"):
        py = Path(env).expanduser()
        return py if py.exists() else None
    root = Path(os.environ.get("ISAACSIM_PATH", "~/isaacsim")).expanduser()
    py = root / "python.sh"
    return py if py.exists() else None


_isaac_groups: set[int] = set()  # process groups of the Isaac Sim runs under way
_isaac_starting = threading.Lock()  # held from before a process starts until its group is in _isaac_groups


def stop_running() -> None:
    """Kill the Isaac Sim runs under way (for a signal handler: the process is about to end)."""
    isaac_worker.kill()
    known = _isaac_starting.acquire(timeout=5)  # another thread may be starting one (the MCP server's tools)
    try:
        for pgid in list(_isaac_groups):
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    finally:
        if known:
            _isaac_starting.release()


def _hold_signals() -> Callable[[], None]:
    """Keep signals that have a Python handler waiting until the returned function is called. A handler that raises while
    Popen returns would lose the process just started: nobody would know which group to kill."""
    if threading.current_thread() is not threading.main_thread():  # handlers run in the main thread only
        return lambda: None
    got: list[int] = []
    old = {s: h for s in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM) if callable(h := signal.getsignal(s))}
    holding = True

    def handler(n: int, frame: Any) -> None:
        if holding:
            got.append(n)
        else:  # another signal cut release() short, and this handler is still there
            old[n](n, frame)

    for s in old:
        signal.signal(s, handler)

    def release() -> None:
        nonlocal holding
        holding = False
        for s, h in old.items():
            signal.signal(s, h)
        for n in dict.fromkeys(got):
            signal.raise_signal(n)

    return release


def _run_isaac(script: Path, args: list[str], timeout_s: int) -> tuple[subprocess.CompletedProcess | None, dict[str, Any]]:
    """Run a script of scripts/isaac with Isaac Sim's Python. Returns (process, error dict or {})."""
    py = isaac_python()
    if py is None:
        return None, {
            "ok": False,
            "error": "Isaac Sim not found (set ISAACSIM_PATH to the folder with python.sh, "
            "or ISAACSIM_PYTHON to the python of a venv with the pip package isaacsim)",
        }
    if (done := isaac_worker.run(py, script, args, timeout_s)) is not None:  # the Kit that stays up
        return done, {}
    cmd = [str(py), str(script), *args]
    # A process group of its own: python.sh starts Python as a child, which a kill of the shell alone would leave
    # running (it holds its GPU memory and goes on writing its files).
    release = _hold_signals()
    try:
        with _isaac_starting:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                                 stdin=subprocess.DEVNULL)  # DEVNULL: never block on the EULA prompt
            _isaac_groups.add(p.pid)
    except BaseException:
        release()
        raise
    with p:
        try:
            release()
            out, errors = p.communicate(timeout=timeout_s)
        except BaseException:  # a timeout, or Ctrl-C, which does not reach the new group by itself
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            raise
        finally:
            _isaac_groups.discard(p.pid)
    return subprocess.CompletedProcess(cmd, p.returncode, out, errors), {}


def _isaac_mode() -> dict[str, Any]:
    """For a result: how the Isaac Sim call just made ran, when the worker is on."""
    return {"isaac": dict(isaac_worker.last)} if isaac_worker.last else {}


def _isaac_failure(proc: subprocess.CompletedProcess) -> dict[str, Any]:
    out = proc.stdout + proc.stderr
    err: dict[str, Any] = {"stderr_tail": out[-3000:]}
    if "EULA not accepted" in out:
        err["error"] = "Isaac Sim EULA not accepted: set OMNI_KIT_ACCEPT_EULA=YES (accepts the NVIDIA Omniverse EULA)"
    elif proc.returncode in (-9, 137):  # SIGKILL: on a big scene this is the kernel OOM killer
        err["error"] = (
            f"Isaac Sim exited with {proc.returncode} (killed): probably out of memory. Do not rerun the same check: "
            "it dies the same way. Look at draw_load for the heavy assets, then swap them for lighter ones "
            "(select_asset), cut the shelf fill (set_fill rows=1), or pass force"
        )
    else:  # the last line says why (a missing check_scene.py ...): finish's `next` read "the check failed: None"
        lines = [x for x in out.strip().splitlines() if x.strip() and "Warning: in _ReportErrors" not in x]
        err["error"] = f"Isaac Sim exited with {proc.returncode}: {lines[-1][-300:] if lines else 'no output'}"
    return err


def urdf_cache_root() -> Path:
    return Path(os.environ.get("AGENTIC_SIM_WORLD_GEN_CACHE", "~/.cache/agentic-sim-world-gen")).expanduser() / "urdf"


def urdf_cache_key(urdf: str | Path, uspec: Any, wheels: list[str], packages: dict[str, str]) -> str:
    """sha256 of what the conversion depends on: URDF and mesh bytes (local and package:// ones), the wheel joints,
    the package roots, the importer settings and import_urdf.py."""
    from agentic_sim_world_gen.urdf_robot import hash_inputs

    h = hashlib.sha256(hash_inputs(uspec, urdf).encode())
    h.update(URDF_IMPORTER.encode())
    h.update(URDF_SCRIPT.read_bytes() if URDF_SCRIPT.exists() else b"")
    for w in wheels:
        h.update(b"\0wheel:" + w.encode())
    for name, root in sorted(packages.items()):
        h.update(f"\0package:{name}".encode())
        for m in sorted(uspec.meshes):
            if m.startswith(f"package://{name}/"):
                f = Path(root) / m[len(f"package://{name}/"):]
                h.update(m.encode())
                if f.is_file():
                    h.update(f.read_bytes())
    return h.hexdigest()


def convert_urdf(urdf: str | Path, uspec: Any, wheels: list[str], packages: dict[str, str],
                 timeout_s: int = 900) -> dict[str, Any]:
    """Convert `urdf` to USD with import_urdf.py (Isaac Sim), or find it in AGENTIC_SIM_WORLD_GEN_CACHE/urdf/<key>/ (the same
    URDF and meshes are not converted twice). Returns {"ok": True, "dir": <cache>/usd, "result": <import_urdf.py's
    JSON>, "cached": bool} or {"ok": False, "error": ...}; nothing is left in the cache on a failure."""
    from agentic_sim_world_gen import atomic

    key = urdf_cache_key(urdf, uspec, wheels, packages)
    final = urdf_cache_root() / key
    done = final / "result.json"
    if done.exists():
        return {"ok": True, "dir": final / "usd", "result": json.loads(done.read_text()), "cached": True}
    tmp = atomic.temp_for(final)
    tmp.mkdir(parents=True)
    try:
        args = [str(Path(urdf).resolve()), "--usd-dir", str(tmp / "usd"), "--out", str(tmp / "result.json")]
        for w in wheels:
            args += ["--wheel-joint", w]
        for name, root in packages.items():
            args += ["--package", f"{name}={root}"]
        try:
            proc, err = _run_isaac(URDF_SCRIPT, args, timeout_s)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"URDF conversion failed: Isaac Sim took more than {timeout_s} s"}
        if err:
            return err
        assert proc is not None
        res_file = tmp / "result.json"
        result = json.loads(res_file.read_text()) if res_file.exists() else None
        if proc.returncode != 0 or not result or not result.get("ok"):
            if result and result.get("error"):
                return {"ok": False, "error": f"URDF conversion failed: {result['error']}",
                        "stderr_tail": (proc.stdout + proc.stderr)[-3000:]}
            return {"ok": False, **_isaac_failure(proc)}
        try:
            os.rename(tmp, final)
        except OSError:  # another process converted the same URDF meanwhile: use its copy
            if not done.exists():
                raise
        return {"ok": True, "dir": final / "usd", "result": result, "cached": False}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


LIVE_DEFAULT = "127.0.0.1:8226"


def _live_address() -> tuple[str, int]:
    """AGENTIC_SIM_WORLD_GEN_ISAAC_LIVE=host:port of a running Isaac Sim's python_server (default 127.0.0.1:8226)."""
    host, _, port = os.environ.get("AGENTIC_SIM_WORLD_GEN_ISAAC_LIVE", LIVE_DEFAULT).rpartition(":")
    return host or "127.0.0.1", int(port)


def live_available(timeout_s: float = 0.5) -> bool:
    """Is a python_server listening (Isaac Sim started with --enable isaacsim.code_editor.python_server)?"""
    import socket

    try:
        with socket.create_connection(_live_address(), timeout=timeout_s):
            return True
    except OSError:
        return False


def live_exec(code: str, timeout_s: float = 900) -> dict[str, Any]:
    """Run Python in the running Isaac Sim (python_server; top-level await is allowed) and return its
    reply {status, output, ename, evalue, traceback}. The server runs arbitrary code, so it must stay on
    loopback. AGENTIC_SIM_WORLD_GEN_ISAAC_TOKEN is sent when the server was started with require_auth."""
    import socket

    envelope: dict[str, Any] = {"code": code, "timeout": timeout_s}
    if token := os.environ.get("AGENTIC_SIM_WORLD_GEN_ISAAC_TOKEN"):
        envelope["auth_token"] = token
    payload = json.dumps(envelope)
    with socket.create_connection(_live_address(), timeout=10) as sock:
        sock.settimeout(timeout_s + 30)
        sock.sendall(payload.encode())
        sock.shutdown(socket.SHUT_WR)
        chunks = []
        while data := sock.recv(65536):
            chunks.append(data)
    return json.loads(b"".join(chunks).decode())


_LIVE_CHECK = """
import importlib, sys
import omni.kit.app
_dir = {scripts!r}
if _dir not in sys.path:
    sys.path.insert(0, _dir)
import view, check_core
importlib.reload(view)
importlib.reload(check_core)  # pick up edits without restarting Isaac Sim

async def _step():
    await omni.kit.app.get_app().next_update_async()

_r = await check_core.run({usd!r}, _step, steps={steps}, screenshot={shot!r}, gif={gif!r},
                          report_path={report!r}, live=True, orbit_dir={orbit_dir!r}, orbit_frames={orbit},
                          probe_path={probe!r})
print("agentic-sim-world-gen-check:", "error" if "error" in _r else "ok")
"""


ORBIT_DIR = "check_orbit"  # the settled room shot from all around (NN.jpg), for the preview's viewer


def _check_key(draft: bool, gif: bool, orbit: int, mode: str) -> str:
    """The kind of check run whose times make one estimate: what is done and how Isaac Sim is reached
    (live: no start-up; worker: started once)."""
    what = "draft" if draft else "full" + (":gif" if gif else "")
    return f"check:{what}{':orbit' if orbit else ''}:{mode}"


def check_in_isaac(scene: str | Path, steps: int = 240, timeout_s: int = 900, gif: bool = False,
                   live: bool = False, orbit: int = 24, draft: bool = False, force: bool = False) -> dict[str, Any]:
    """Open scene.usda in Isaac Sim, run physics, take a screenshot (and record check.gif). orbit > 0: also
    shoot the settled room from that many directions around it into check_orbit/ (drag-to-rotate on the
    preview page; about 6 s for 24 on an RTX 2080 Ti).
    draft=True: no physics, only the screenshot and the orbit of the room as laid out, to show the user
    a first draft; the report has physics = False and lists nothing as moved (run the full check later).
    live=True: use the Isaac Sim that is already running (python_server on AGENTIC_SIM_WORLD_GEN_ISAAC_LIVE), so the
    scene shows up on its screen and there is no start-up wait; falls back to headless when none is running.
    A scene drawing more than decor.DRAW_BUDGET faces is not opened (status draw_load) unless force."""
    if not force and (heavy := core._draw_view(core.load(scene))):
        return {"ok": False, "verdict": "failed", "error": "too heavy to open: " + heavy["draw_hint"],
                "draw_load": heavy["draw_load"],
                "next": "lighten the scene as draw_hint says, or pass force=true to try anyway"}
    if draft:
        steps, gif = 0, False
    text = "Isaac Sim で叩き台の 3D を撮影中（物理なし）…" if draft else "Isaac Sim でチェック中（物理を回してスクショ）…"
    from agentic_sim_world_gen.preview.page import mark, scene_hash

    d = core._resolved_path(scene).parent
    made_from = scene_hash(d)  # before the run: an edit while it checks leaves the check stale
    guess = "live" if live and live_available() else "worker" if isaac_worker.enabled() else "headless"
    with core._long_step(scene, _check_key(draft, gif, orbit, guess), text) as step:
        # no scene.usda: the check fails anyway, so leave the nav outputs alone
        probe, probe_err = (None, None) if draft or steps <= 0 or not (d / "scene.usda").exists() \
            else _purpose_probe(scene)
        r = _check_in_isaac(scene, steps, timeout_s, gif, live, max(0, int(orbit)), probe)
        # remembered under the way it really ran (a live call falls back to headless), without the worker's start;
        # from this run's result: isaac_worker.last stays from an earlier worker run when this one is live
        w = r.get("isaac") or {}
        # the worker failed and it ran one-shot: the time holds the worker's start and a part of the job too
        fell_back = w.get("mode") == "one-shot" and bool(w.get("why"))
        w = w if w.get("mode") == "worker" else {}
        ran = "live" if r.get("mode") == "live" else "worker" if w else "headless"
        step.update(ok=bool(r.get("ok")) and not fell_back, key=_check_key(draft, gif, orbit, ran),
                    minus_s=w.get("start_s") or 0)
    if (rep := r.get("report")) is not None:
        mark(d, "check", made_from)
    rep = rep or {}
    from agentic_sim_world_gen import purpose_check
    from agentic_sim_world_gen.preview.page import prim_summary, with_unresolved

    if rep and probe_err:  # the purpose checks could not be set up: not run is not passed
        rep["probe_error"] = f"could not prepare the purpose checks: {probe_err}"
    elif rep and probe is not None and rep.get("probe") is None and not rep.get("probe_error"):
        rep["probe_error"] = "the purpose checks were asked for but the report has no results"
    had = rep.get("unresolved")
    rep = with_unresolved(rep)  # objects whose USD did not load: a failure even in a draft
    probed = rep.get("probe") is not None or bool(rep.get("probe_error"))
    if probed:  # the purpose checks count toward the verdict
        rep.update(purpose_check.judge(rep))
    if probed or (rep.get("unresolved") or []) != (had or []):
        try:  # status and the preview page read check.json
            (d / "check.json").write_text(
                json.dumps(rep, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        except (OSError, ValueError):
            pass

    try:
        labels = {o.id: o.label or o.id for o in core.load(scene).spec.objects}
    except Exception:  # fall back to prim names
        labels = {}
    bad = [(label, rep[k]) for k, label in (("unstable", "物理で動いた"), ("sunk", "床を抜けた"),
                                            ("no_collider", "当たり判定なし"),
                                            ("unresolved", "USD を読み込めなかった"), *purpose_check.LABELS.items())
           if rep.get(k)]
    where = "開いている Isaac Sim" if r.get("mode") == "live" else "headless"
    draft = draft and not rep.get("unresolved")  # a load failure is no draft look
    n = sum(len(v) for _, v in bad)
    # Ok only says the run worked; verdict says whether the scene passed (24 bodies moved, result "ok")
    r["verdict"] = "failed" if not r.get("ok") else "draft" if draft else "needs_fix" if bad else "passed"
    if not r.get("ok"):
        text, level = f"チェック失敗（{where}）：{r.get('error')}", "bad"
    elif draft:
        text, level = f"叩き台の 3D を撮影（{where}、物理は未確認）", None
        if rep.get("no_collider"):
            text += "：当たり判定なし " + prim_summary(labels, rep["no_collider"])
        r["next"] = "physics not checked: after the user agrees, run check_in_isaac() without draft"
    elif bad:
        text = f"チェックで問題 {n} 件（{where}）：" + "／".join(
            f"{label} " + prim_summary(labels, v) for label, v in bad)
        level = "bad"
        r["next"] = (f"NOT passed: {n} problems (bodies moved, sank, have no collider or have a USD that did not "
                     "load (unresolved): report.problems; purpose checks: blocked_paths / grasp_static / grasp_mass "
                     "/ not_seen, report.purpose_detail). Fix them (unresolved: check the uri in report.problems, "
                     "and if it is right, check again; move apart, collider, another candidate, set_fill to fewer "
                     "items, widen the aisle, move what hides the target) and check again before telling the user "
                     "the scene is done")
    else:
        text, level = f"チェック完了（{where}）：問題なし", "ok"
    core._event(scene, text, level=level)
    if rep:
        try:  # ids some other object's fill.on names: the fixtures stocked with products
            hosts = {o.fill.on for o in core.load(scene).spec.objects if o.fill is not None}
        except (OSError, ValueError):
            hosts = set()
        r["report"] = summarize_report(rep, core._resolved_path(scene).parent.resolve() / "check.json",
                                       fill_hosts=hosts)
    return r


_REPORT_LISTS = ("unstable", "sunk", "no_collider", "unresolved", "static", "selected", "blocked_paths",
                 "grasp_static", "grasp_mass", "not_seen")


_LIST_MAX = 20  # longer lists are grouped by object id (fill / array members)


_GROUPS_MAX = 12  # and at most this many groups are listed (33 kB of sdf_to_hull paths)


_DETAIL_MAX = 20


_QUIET_M = 0.01  # groups that moved less are only counted


_DROP_MIN = 3  # a group whose moved bodies (at least this many) all went down by the same height


_DROP_SPREAD = 0.01  # within this [m]


def _group_names(names: list[str]) -> list[str]:
    if len(names) <= _LIST_MAX:
        return names
    counts: dict[str, int] = {}
    for n in names:
        counts[n.split("/")[0]] = counts.get(n.split("/")[0], 0) + 1
    out = [f"{k}/* ({c})" if c > 1 or k not in names else k for k, c in counts.items()]
    if len(out) > _GROUPS_MAX:
        out = out[:_GROUPS_MAX] + [f"... {len(out) - _GROUPS_MAX} more objects (full_report)"]
    return out


def summarize_report(rep: dict[str, Any], path: Path, fill_hosts: set[str] | frozenset[str] = frozenset()
                     ) -> dict[str, Any]:
    """Short form of check.json for the tool result: a scene with filled shelves has ~1000 bodies and the
    per-object report is 300k characters. Keeps the problem lists (grouped by object id when long), per-object
    details only for problem bodies, per-group counts / largest move of the groups that moved, the number of SDF
    colliders made hulls, and the orbit's folder and frame count. The full report stays in check.json."""
    objs: dict[str, dict[str, Any]] = rep.get("objects") or {}
    out: dict[str, Any] = {k: v for k, v in rep.items() if k != "objects"}
    for k in _REPORT_LISTS:
        if isinstance(out.get(k), list):
            out[k] = _group_names(out[k])
    if isinstance(h := out.get("sdf_to_hull"), dict) and isinstance(h.get("objects"), list):
        out["sdf_to_hull"] = {**h, "hulled": len(h["objects"]), "objects": _group_names(h["objects"])}
    if isinstance(o := out.get("orbit"), dict):  # the cameras are for preview notes, read from check.json
        out["orbit"] = {k: v for k, v in o.items() if k not in ("frames", "azimuth_deg", "cameras")}
        if isinstance(o.get("frames"), list):
            out["orbit"]["frames"] = len(o["frames"])
    groups: dict[str, dict[str, Any]] = {}
    drops: dict[str, list[float | None]] = {}  # per group: how far each unstable body went down
    for name, o in objs.items():
        g = groups.setdefault(name.split("/")[0], {"count": 0, "max_displacement_m": 0.0})
        g["count"] += 1
        d = o.get("max_displacement_m")
        if d is None and o.get("stable") is False:  # exploded
            g["max_displacement_m"] = None
        elif d is not None and g["max_displacement_m"] is not None:
            g["max_displacement_m"] = max(g["max_displacement_m"], d)
        if o.get("stable") is False:
            g["unstable"] = g.get("unstable", 0) + 1
            mb = o.get("moved_body") or {}
            if len(mb.get("from") or ()) == 3 and len(mb.get("to") or ()) == 3:
                drops.setdefault(name.split("/")[0], []).append(mb["from"][2] - mb["to"][2])
            else:
                drops.setdefault(name.split("/")[0], []).append(None)
    far = max(objs.items(), key=lambda kv: kv[1].get("max_displacement_m") or 0, default=None)
    bad = [n for n in dict.fromkeys(n for k in ("unstable", "sunk", "no_collider", "unresolved")
                         for n in rep.get(k) or [])
           if n in objs]
    moved = {k: g for k, g in groups.items()
             if g.get("unstable") or g["max_displacement_m"] is None or g["max_displacement_m"] >= _QUIET_M}
    out.update(objects_total=len(objs), groups=dict(list(moved.items())[:_GROUPS_MAX]),
               problems={n: objs[n] for n in bad[:_DETAIL_MAX]}, full_report=str(path))
    if len(moved) > _GROUPS_MAX:
        out["groups_omitted"] = len(moved) - _GROUPS_MAX
    if quiet := len(groups) - len(moved):
        out["groups_still"] = quiet  # objects that moved less than _QUIET_M
    if len(bad) > _DETAIL_MAX:
        out["problems_omitted"] = len(bad) - _DETAIL_MAX
    if fixtures := [k for k, g in moved.items() if k in fill_hosts and g.get("unstable")]:
        out["fixtures_moved"] = fixtures  # fill hosts (shelves) that moved, apart from the product groups
    if far and far[1].get("max_displacement_m"):
        out["max_displacement"] = {"object": far[0], "m": far[1]["max_displacement_m"]}
    if dropped := _dropped(drops):
        out["dropped"] = dropped
        out["dropped_hint"] = (
            "each of these groups went straight down by the same height and stopped: what they stand on (a shelf "
            "board) has its collider that much below where the board was found in the mesh. They rest on the "
            "collider now, so this is not a layout problem; nothing to move")
    return out


def _dropped(drops: dict[str, list[float | None]]) -> dict[str, dict[str, Any]]:
    """Groups whose unstable bodies all sank by the same height (100 boxes 4.1-4.3 cm onto a rack's deck)."""
    out = {}
    for g, dz in drops.items():
        if len(dz) < _DROP_MIN or None in dz:
            continue
        lo, hi = min(dz), max(dz)  # type: ignore[type-var]
        if lo >= _QUIET_M and hi - lo <= _DROP_SPREAD:
            out[g] = {"count": len(dz), "m": round(sorted(dz)[len(dz) // 2], 3)}  # type: ignore[type-var]
    return out


def _nav_args(nav_dir: Path) -> dict[str, Any]:
    """The nav_map arguments the map in nav_dir was made with (from nav.json), to make it again the same way.
    An older nav.json without resolution_arg / start_arg leaves them to nav_map's defaults (its resolution is
    the cell size used, coarsened for a large room, not the argument)."""
    try:
        rep = json.loads((nav_dir / "nav.json").read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(rep, dict):
        return {}
    rb = rep.get("robot") or {}
    out: dict[str, Any] = {arg: v for arg, v in (("robot_radius", rb.get("radius")), ("robot_height", rb.get("height")),
                                                 ("min_height", rb.get("min_height")), ("step", rb.get("step")),
                                                 ("resolution", rep.get("resolution_arg")))
                           if isinstance(v, (int, float))}
    if isinstance(st := rep.get("start_arg"), list) and len(st) == 2:
        out["start"] = (float(st[0]), float(st[1]))
    return out


def _purpose_probe(scene: str | Path) -> tuple[Path | None, str | None]:
    """The purpose checks' probe file (agentic_sim_world_gen.purpose_check) and, when it could not be made, why.
    A robot purpose first gets (or refreshes) nav/goals.json from nav_map, whose paths are swept; a refresh makes
    the map again with the arguments the last one was made with (start, robot_height, min_height, resolution),
    and the robot's radius from the purpose, else that of the last map."""
    from agentic_sim_world_gen import purpose_check
    from agentic_sim_world_gen.scene import purpose as P

    d = core._resolved_path(scene).parent.resolve()
    try:
        s = core.load(scene)
        pu = s.spec.purpose
        prev = _nav_args(d / NAV_DIR)
        radius = (pu.robot_radius if pu else None) or prev.get("robot_radius") or _read.DEFAULT_ROBOT_RADIUS
        if pu is not None and P.get(pu.name).robot:
            goals, res = d / NAV_DIR / "goals.json", core._resolved_path(scene)
            try:
                old = json.loads(goals.read_text())
                stale = goals.stat().st_mtime < res.stat().st_mtime or old.get("robot_radius") != radius
            except (OSError, ValueError):
                stale = True
            if stale:  # missing, older than the scene, or made for another robot
                r = nav_map(scene, **{**prev, "robot_radius": radius})
                if not r.get("ok"):
                    raise RuntimeError(f"nav_map: {r.get('error')}")
        return purpose_check.write(s, d, radius), None
    except Exception as e:  # the plain check still runs, and the verdict says the purpose checks did not
        why = f"{type(e).__name__}: {e}"
        core._event(scene, f"用途のチェックを用意できなかった（{why}）", level="bad")
        return None, why


def _check_in_isaac(scene: str | Path, steps: int, timeout_s: int, gif: bool, live: bool,
                    orbit: int = 0, probe: Path | None = None) -> dict[str, Any]:
    d = core._resolved_path(scene).parent.resolve()  # absolute: the live Isaac Sim has its own cwd
    usd = d / "scene.usda"
    if not usd.exists():
        return {"ok": False, "error": f"{usd} not found; run compose_scene first"}
    report, shot, anim = d / "check.json", d / "check.png", d / "check.gif"
    report.unlink(missing_ok=True)  # never return a stale report
    orbit_dir = d / ORBIT_DIR
    shutil.rmtree(orbit_dir, ignore_errors=True)  # nor stale orbit frames
    note: dict[str, Any] = {}
    if live:
        host, port = _live_address()
        if steps > 0 and (risky := _live_risk(scene)):
            note["live_fallback"] = (f"objects overlap ({risky}): they can blow up in PhysX, which breaks the GPU "
                                     "physics of the open Isaac Sim (CUDA error 700); ran headless instead")
        elif live_available():
            return _check_live(usd, report, shot, anim if gif else None, steps, timeout_s,
                               orbit_dir if orbit else None, orbit, probe)
        else:
            note["live_fallback"] = (f"no Isaac Sim python_server on {host}:{port} (start Isaac Sim with "
                                     "--enable isaacsim.code_editor.python_server); ran headless instead")
    args = [str(usd), "--steps", str(steps), "--screenshot", str(shot), "--report", str(report)]
    if gif:
        args += ["--gif", str(anim)]
    if orbit:
        args += ["--orbit-dir", str(orbit_dir), "--orbit-frames", str(orbit)]
    if probe:
        args += ["--probe", str(probe)]
    proc, err = _run_isaac(CHECK_SCRIPT, args, timeout_s)
    if proc is None:
        return {**err, **note}
    result: dict[str, Any] = {"ok": proc.returncode == 0 and report.exists(), "returncode": proc.returncode, **note,
                              **_isaac_mode()}
    if report.exists():
        result["report"] = json.loads(report.read_text())
        if "error" in result["report"]:
            result.update(ok=False, error=result["report"]["error"])
        result["screenshot"] = str(shot) if shot.exists() else None
        if gif:
            result["gif"] = str(anim) if anim.exists() else None
    else:
        result.update(_isaac_failure(proc))
    return result


def _live_risk(scene: str | Path) -> str:
    """Overlapping footprints, counting chairs tucked under desks: in a windowed Isaac Sim a blow-up
    (e.g. a chair whose back is inside the desk top) stops the GPU physics for the session and can
    crash the app, so such scenes go to the headless check (a crash there is harmless)."""
    from agentic_sim_world_gen.layout.validate import check

    hits = [i for i in check(core.load(scene), allow_tuck=False) if i.kind == "overlap"]
    return ", ".join(f"{a} / {b}" for a, b in (i.objects for i in hits))


def _check_live(usd: Path, report: Path, shot: Path, anim: Path | None, steps: int, timeout_s: int,
                orbit_dir: Path | None = None, orbit: int = 0, probe: Path | None = None) -> dict[str, Any]:
    code = _LIVE_CHECK.format(scripts=str(CHECK_SCRIPT.parent), usd=str(usd.resolve()), steps=int(steps),
                              shot=str(shot), gif=str(anim) if anim else None, report=str(report),
                              orbit_dir=str(orbit_dir) if orbit_dir else None, orbit=int(orbit),
                              probe=str(probe) if probe else None)
    try:
        reply = live_exec(code, timeout_s)
    except (OSError, ValueError) as e:  # connection dropped / not JSON
        return {"ok": False, "mode": "live", "error": f"python_server: {e}"}
    result: dict[str, Any] = {"ok": reply.get("status") == "ok" and report.exists(), "mode": "live"}
    if report.exists():
        result["report"] = json.loads(report.read_text())
        if "error" in result["report"]:
            result.update(ok=False, error=result["report"]["error"])
        result["screenshot"] = str(shot) if shot.exists() else None
        if anim:
            result["gif"] = str(anim) if anim.exists() else None
    else:
        result["error"] = f"{reply.get('ename', '')}: {reply.get('evalue', '')}".strip(": ") or "no report"
        result["output_tail"] = (reply.get("output") or "")[-3000:]
        if tb := reply.get("traceback"):
            result["traceback"] = tb[-20:] if isinstance(tb, list) else str(tb)[-3000:]
    return result


def front_targets(usd: str | Path, ids: list[str] | None = None, fill: bool = False) -> dict[str, Any]:
    """Pick the object prims of scene.usda that front_views shoots (those with agentic_sim_world_gen:facing_deg).
    Fill items (products on shelves) are left out unless fill=True or their fill object is named in ids.
    ids: object ids (a whole array / fill group) or "<group>/<item>" for one item.
    Reads scene.usda only (no composition), so it is fast and does not fetch the assets."""
    from pxr import Sdf

    layer = Sdf.Layer.FindOrOpen(str(usd))
    root = layer.GetPrimAtPath("/World/Objects") if layer else None
    if root is None:
        return {"ok": False, "error": f"no /World/Objects in {usd}"}
    found: list[tuple[str, bool]] = []  # (id relative to /World/Objects, is a fill item)

    def walk(spec: Any, rel: str, in_fill: bool) -> None:
        wg = dict(spec.customData).get("agentic_sim_world_gen", {})
        if "facing_deg" in wg:
            found.append((rel, in_fill))
        for c in spec.nameChildren:
            walk(c, f"{rel}/{c.name}", in_fill or "fill" in wg)

    for c in root.nameChildren:
        walk(c, c.name, False)
    if ids:
        top = {r.split("/", 1)[0] for r, _ in found}
        unknown = [i for i in ids if i not in top and i not in {r for r, _ in found}]
        if unknown:
            return {"ok": False, "error": f"unknown object ids {unknown}; objects: {sorted(top)}"}
        chosen = [r for r, _ in found if r in ids or r.split("/", 1)[0] in ids]
    else:
        chosen = [r for r, f in found if fill or not f]
    return {"ok": True, "ids": chosen, "skipped_fill": sum(1 for r, f in found if f and r not in chosen)}


def front_stage(usd: Path, ids: list[str], path: Path) -> int:
    """Write a layer over scene.usda with every object that is not shot (nor holds one) deactivated, so
    Isaac Sim never loads their assets: opening a whole store took 28 s of 44 s for one shelf.
    Returns how many prims were deactivated."""
    from pxr import Sdf

    keep = {"/World/Objects/" + i for i in ids}
    src = Sdf.Layer.FindOrOpen(str(usd))
    layer = Sdf.Layer.CreateAnonymous(".usda")  # CreateNew fails while a layer of that name is still open
    layer.subLayerPaths.append(usd.name if usd.parent.resolve() == path.parent.resolve() else str(usd.resolve()))
    off = 0

    def walk(spec: Any) -> None:
        nonlocal off
        for c in spec.nameChildren:
            p = str(c.path)
            if p in keep:
                continue
            if any(k.startswith(p + "/") for k in keep):
                walk(c)
            else:
                Sdf.CreatePrimInLayer(layer, c.path).active = False
                off += 1

    if root := src.GetPrimAtPath("/World/Objects"):
        walk(root)
    layer.Export(str(path))
    return off


def front_views(scene: str | Path, around: bool = False, ids: list[str] | None = None, fill: bool = False,
                timeout_s: int = 900) -> dict[str, Any]:
    """Render objects from the side their front is assumed to face (around=True: 4 sides) in
    Isaac Sim headless, as one contact sheet front_views.png. Fill items are skipped by default
    (see front_targets). Only the objects shot are loaded: about 11 s to start Isaac Sim, 1-3 s to open
    the scene (6-7 s more when SimReady assets are referenced by URL, not localized) and 0.8 s per tile;
    `seconds` in the result says where the time went."""
    d = core._resolved_path(scene).parent
    usd = d / "scene.usda"
    if not usd.exists():
        return {"ok": False, "error": f"{usd} not found; run compose_scene first"}
    if isaac_python() is None:
        return _run_isaac(FRONT_VIEWS_SCRIPT, [], timeout_s)[1]  # the "Isaac Sim not found" error
    sel = front_targets(usd, ids, fill)
    if not sel["ok"]:
        return sel
    if not sel["ids"]:
        return {"ok": False, "error": "no objects to shoot", "skipped_fill": sel["skipped_fill"]}
    targets = d / "front_views_targets.json"
    targets.write_text(json.dumps(sel["ids"]))
    sheet = d / "front_views.png"
    if sheet.exists():
        sheet.unlink()
    stage = d / "front_views_stage.usda"
    front_stage(usd, sel["ids"], stage)
    args = [str(stage), "--out", str(sheet), "--targets", str(targets)] + (["--around"] if around else [])
    proc, err = _run_isaac(FRONT_VIEWS_SCRIPT, args, timeout_s)
    stage.unlink(missing_ok=True)
    if proc is None:
        return err
    result: dict[str, Any] = {"ok": proc.returncode == 0 and sheet.exists(), "returncode": proc.returncode,
                              "objects": len(sel["ids"]), "skipped_fill": sel["skipped_fill"], **_isaac_mode()}
    if sheet.exists():
        result["image"] = str(sheet)
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith("{") and '"seconds"' in line:
                result["seconds"] = json.loads(line)["seconds"]
                break
    else:
        result.update(_isaac_failure(proc))
    return result


def compare_photo(scene: str | Path, input_id: str | None = None, timeout_s: int = 900) -> dict[str, Any]:
    """Render scene.usda from the photos' cameras (/World/Cameras/<id>) in Isaac Sim (one run) and put
    each photo and its render side by side: compare_<id>.png for one input_id, else every photo with a
    camera, one row each, in compare.png."""
    d = core._resolved_path(scene).parent
    s = core.load(scene)
    photos = [i for i in s.spec.inputs if i.camera is not None and (input_id is None or i.id == input_id)]
    if not photos:
        return {"ok": False, "error": f"no input {input_id or ''} with a camera; set one with set_input"}
    missing = [i.id for i in photos if not i.path or not Path(i.path).exists()]
    if missing:
        return _compare_failed(d, {"ok": False, "error": f"photo file of input {missing} not found"})
    usd = d / "scene.usda"
    if not usd.exists():
        return {"ok": False, "error": f"{usd} not found; run compose_scene first"}
    sheet = d / (f"compare_{photos[0].id}.png" if input_id else "compare.png")
    jobs = []
    for i in photos:
        render = d / f"render_{i.id}.png"
        jobs.append({"camera": f"/World/Cameras/{i.id}", "out": str(render), "photo": i.path,
                     "size": list(i.size_px) if i.size_px else None})
    if sheet.exists():
        sheet.unlink()
    jf = d / "compare_jobs.json"
    jf.write_text(json.dumps(jobs))
    proc, err = _run_isaac(RENDER_VIEW_SCRIPT, [str(usd), "--jobs", str(jf), "--compare", str(sheet)],
                           timeout_s + 60 * (len(jobs) - 1))
    if proc is None:
        return _compare_failed(d, err)
    result: dict[str, Any] = {"ok": proc.returncode == 0 and sheet.exists(), "returncode": proc.returncode,
                              **_isaac_mode(), "inputs": [i.id for i in photos],
                              "cameras": {i.id: i.camera.model_dump() for i in photos}}
    if len(photos) == 1:
        result.update(input=photos[0].id, camera=photos[0].camera.model_dump())
    if w := [x for i in photos for x in _photos._camera_warnings(s, i.id)] + _photos._placement_warnings(s, d):
        result["warnings"] = w
    if sheet.exists():
        n = _record_compare(d, photos)
        result.update(round=n, hint=_round_hint(n))
        result.update(renders={i.id: j["out"] for i, j in zip(photos, jobs)}, image=str(sheet))
        if len(photos) == 1:
            result["render"] = jobs[0]["out"]
        if result["ok"]:  # only a round the agent sees moves what it last saw
            result.update(_changed_rows(d, photos, jobs))
        full_m: dict[str, Any] = {}
        for i in photos:  # sizes to compare, not only colors
            m = measure_photo(d, i.id)
            if m.get("ok"):
                full_m[i.id] = {k: m[k] for k in ("camera", "across", "arrays_in_view", "notes")}
        result["measure"] = {k: _measure_short(v) for k, v in full_m.items()}
        same = [n for n in (next(iter(result["measure"].values()))["notes"] if result["measure"] else [])
                if len(result["measure"]) > 1 and all(n in v["notes"] for v in result["measure"].values())]
        if any(v.get("arrays_in_view") for v in result["measure"].values()):
            same.append("arrays_in_view: compare the units in view with the units you count in the photo")
        if same:  # the same advice under each of 8 photos: once
            result["measure_notes"] = same
            for v in result["measure"].values():
                v["notes"] = [n for n in v["notes"] if n not in same]
        if full_m:  # the gaps of every line were 24k characters a call; they stay in the file
            (d / COMPARE_MEASURE).write_text(json.dumps(full_m, ensure_ascii=False, indent=1))
            result["measure_file"] = str(d / COMPARE_MEASURE)
    else:
        result.update(_isaac_failure(proc))
        _compare_failed(d, result)
    return result


RENDER_DIFF_LEVEL = 24  # a pixel differs from the render last shown by more than this (0-255, gray) ...


RENDER_DIFF_FRAC = 0.001  # ... in more than this fraction of the render (RENDER_DIFF_W wide): the render changed


RENDER_DIFF_W = 256


CHANGED_SHEET = "compare_changed.jpg"


SHOWN_JSON = "compare_shown.json"  # per input: what its last shown row was made of (camera, photo file)


def _render_diff(prev: Path, now: Path) -> float | None:
    """The fraction of the render that changed since it was last shown, None when they cannot be compared."""
    from PIL import Image, ImageChops

    try:
        a, b = Image.open(prev).convert("L"), Image.open(now).convert("L")
    except OSError:
        return None
    if a.size != b.size:
        return None
    size = (RENDER_DIFF_W, max(1, round(RENDER_DIFF_W * a.height / a.width)))
    diff = ImageChops.difference(a.resize(size), b.resize(size))
    hist = diff.histogram()
    return sum(hist[RENDER_DIFF_LEVEL + 1:]) / (size[0] * size[1])


def _row_key(i: InputRef) -> str:
    """What else makes a row: its camera and its photo file (a camera turned toward a bare wall changes few pixels;
    set_input can swap the photo under the same id)."""
    p = Path(i.path) if i.path else None
    st = p.stat() if p and p.exists() else None
    return json.dumps([i.camera.model_dump() if i.camera else None, i.path,
                       st and st.st_size, st and st.st_mtime_ns], sort_keys=True)


def _changed_rows(d: Path, photos: list[InputRef], jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """The compare sheets of a long run were 7 rows a round, and most rows did not change between rounds. The
    MCP tool shows only the rows that changed since the agent last saw them (compare_changed.jpg); compare.png keeps
    every row. Each row is compared with the render last shown (render_<id>.shown.png): a hidden row keeps its
    baseline, so many small changes add up and come back; a failed round moves nothing."""
    f = d / SHOWN_JSON
    try:
        keys = json.loads(f.read_text()) if f.exists() else {}
    except (OSError, ValueError):
        keys = {}
    same = []
    if len(photos) >= 2:
        for i, j in zip(photos, jobs):
            shown = Path(j["out"]).with_suffix(".shown.png")
            if keys.get(i.id) != _row_key(i) or not shown.exists():
                continue
            v = _render_diff(shown, Path(j["out"]))
            if v is not None and v <= RENDER_DIFF_FRAC:
                same.append(i.id)
    show = [(i, j) for i, j in zip(photos, jobs) if i.id not in same]
    for i, j in show:  # what the agent sees now
        if Path(j["out"]).exists():
            shutil.copyfile(j["out"], Path(j["out"]).with_suffix(".shown.png"))
            keys[i.id] = _row_key(i)
    f.write_text(json.dumps(keys, indent=1))
    sheet = d / CHANGED_SHEET
    if sheet.exists():
        sheet.unlink()
    if not same:
        return {}
    out: dict[str, Any] = {"unchanged": same,
                           "unchanged_hint": f"the renders of {', '.join(same)} did not change since you last saw them: "
                                             "only the other rows are shown"
                                             + (f" ({CHANGED_SHEET})" if show else " (none changed)")
                                             + "; compare.png has every row (Read it after a compaction)"}
    if any(Path(j["out"]).exists() for _, j in show):
        _side_by_side([(i.id, Path(i.path), Path(j["out"])) for i, j in show if Path(j["out"]).exists()], sheet)
        out["image_changed"] = str(sheet)
    return out


def _side_by_side(rows: list[tuple[str, Path, Path]], out: Path, h: int = 360) -> Path:
    """One row per photo: the photo and its render, labeled (the rows of compare.png without the credits)."""
    from PIL import Image, ImageDraw

    blocks = []
    for rid, photo, render in rows:
        tiles = [Image.open(x).convert("RGB") for x in (photo, render)]
        tiles = [t.resize((round(h * t.width / t.height), h)) for t in tiles]
        b = Image.new("RGB", (sum(t.width for t in tiles) + 8, h + 22), "white")
        draw = ImageDraw.Draw(b)
        x = 0
        for t, label in zip(tiles, (f"photo: {rid}", "render")):
            b.paste(t, (x, 22))
            draw.text((x + 6, 5), label, fill="black")
            x += t.width + 8
        blocks.append(b)
    sheet = Image.new("RGB", (max(b.width for b in blocks), sum(b.height for b in blocks) + 10 * (len(blocks) - 1)),
                      "white")
    y = 0
    for b in blocks:
        sheet.paste(b, (0, y))
        y += b.height + 10
    sheet.save(out, quality=85)
    return out


COMPARE_JSON = "compare.json"


COMPARE_MEASURE = "compare_measure.json"  # compare_photo's measure with every gap


_UNITS_NOTE = re.compile(r"^\S+: \d+ of \d+ units in view")


def _measure_short(m: dict[str, Any]) -> dict[str, Any]:
    """compare_photo's measure of one photo without the gap lists (1.7k characters a photo, 8 photos a call):
    the free width at the camera and on each line ahead and what bounds it. measure_photo(input_id) or
    measure_file has the gaps."""
    def line(r: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in r.items() if k != "gaps"}

    cam = {k: v for k, v in (m.get("camera") or {}).items() if k not in ("position", "hfov_deg")}  # in `cameras`
    if isinstance(cam.get("stands"), dict):
        cam["stands"] = line(cam["stands"])
    notes = [n for n in m.get("notes") or [] if not (isinstance(n, str) and _UNITS_NOTE.match(n))]  # arrays_in_view
    return {**m, "camera": cam, "across": [line(r) for r in m.get("across") or []], "notes": notes}


COMPARE_FAILURES = 2  # failed compare_photo calls after which finish no longer waits for one


def _compare_failed(d: Path, result: dict[str, Any]) -> dict[str, Any]:
    """Count a compare_photo that made no comparison (finish must not wait forever for one that cannot run)."""
    f = d / COMPARE_JSON
    try:
        old = json.loads(f.read_text())
    except (OSError, ValueError):
        old = {}
    old["failed"] = int(old.get("failed", 0)) + 1
    try:
        f.write_text(json.dumps(old, indent=1))
    except OSError:
        pass
    return result


COMPARE_ROUNDS = 3  # compare_photo rounds to aim for (a photo trial took 80 turns of small fixes)


def _round_hint(n: int) -> str:
    """What to do after compare round n."""
    if n < COMPARE_ROUNDS:
        return (f"compare round {n} of about {COMPARE_ROUNDS}: list every difference you see in this comparison (framing, "
                "widths - use measure / floor_pairs -, rows and their unit counts, big objects, what hangs on the walls or lies "
                "on the floor - pictures, a clock, rugs, curtains, light fixtures -, wall / floor colors, light) "
                "and fix them all before the next compare_photo, in as few calls as you can (add_objects, one set_room); "
                "do not compare after each small fix")
    return (f"compare round {n}: the layout and proportions are what count now. Fix only what is clearly wrong (a wrong "
            "wall or floor color, a big object, rug, curtain or picture missing or in the wrong place, a width off by 20 %+), "
            "compare once more if "
            "you did, then report and list the small differences that remain instead of fixing them one by one")


def _photo_inputs(s: ResolvedScene) -> list[InputRef]:
    return [i for i in s.spec.inputs if i.kind != "reference" and i.camera is not None]


SMALL_MOVE_M = 0.15  # moves up to this far (and turns up to SMALL_TURN_DEG) since compare_photo do not stop finish


SMALL_TURN_DEG = 10.0


POSE_KEYS = ("position", "z", "yaw_deg", "facing_deg")


# object fields that do not change what the photos' renders show: who placed it, where it was seen, its label, and
# the layout relation (the solver writes its result into position / z / yaw; moving an object drops the relation)
NOT_SEEN = ("label", "seen_in", "placed_by_user", "alt_queries", "layout")


def _layout_shape(d: Path) -> dict[str, Any] | None:
    """The scene as compare_photo saw it, split in two: each object's pose (position, z, yaw, facing) and a hash
    of everything else that shows in a render (the room, the assets, the objects' other fields)."""
    from agentic_sim_world_gen.preview.page import NOT_IN_USD

    try:
        data = json.loads((d / "scene.resolved.json").read_text(encoding="utf-8"))
        spec = data.get("spec", {})
        for k in NOT_IN_USD:
            spec.pop(k, None)
        poses, arrays = {}, []
        for o in spec.get("objects", []):
            poses[o["id"]] = [o.get(k) for k in POSE_KEYS]
            if o.get("array"):
                arrays.append(o["id"])
            if isinstance(o.get("fill"), dict) and isinstance(o["fill"].get("slots"), list):
                # the products' places are in world coordinates, written again when their shelf moves: the shelf's
                # own pose is compared; here only how many there are
                o["fill"]["slots"] = len(o["fill"]["slots"])
            for k in (*POSE_KEYS, *NOT_SEEN):
                o.pop(k, None)
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None
    rest = hashlib.sha1(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    return {"rest": rest, "poses": poses, "arrays": arrays}


def _small_moves(was: dict[str, Any] | None, now: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """The objects that moved a little since the comparison, or None when anything else changed: an object
    added / removed / swapped, the room, an asset, a move over SMALL_MOVE_M or a turn over SMALL_TURN_DEG."""
    if not was or not now or was.get("rest") != now.get("rest") or set(was.get("poses", {})) != set(now["poses"]):
        return None
    out = []
    for oid, (p1, z1, yaw1, f1) in now["poses"].items():
        p0, z0, yaw0, f0 = was["poses"][oid]
        if [p0, z0, yaw0, f0] == [p1, z1, yaw1, f1]:
            continue
        if (p0 is None) != (p1 is None) or (f0 is None) != (f1 is None):
            return None
        dist = math.dist((*(p0 or (0, 0)), z0 or 0.0), (*(p1 or (0, 0)), z1 or 0.0))
        turn = max(abs((a - b + 180) % 360 - 180) for a, b in ((yaw0 or 0.0, yaw1 or 0.0), (f0 or 0.0, f1 or 0.0)))
        # a row of units turns about its middle: a few degrees move its far ends a lot (8 racks, 9 deg: 0.6 m)
        if dist > SMALL_MOVE_M or turn > SMALL_TURN_DEG or (turn and oid in now.get("arrays", [])):
            return None
        out.append({"id": oid, "moved_m": round(dist, 3), **({"turned_deg": round(turn, 1)} if turn else {})})
    return out


def _record_compare(d: Path, photos: list[InputRef]) -> int:
    """What compare_photo last compared: the scene it rendered (and its layout) and each photo's camera then, and
    how many rounds of comparing there were. Returns that count."""
    from agentic_sim_world_gen.preview.page import scene_hash

    f = d / COMPARE_JSON
    try:
        old = json.loads(f.read_text())
    except (OSError, ValueError):
        old = {}
    cams = {**old.get("cameras", {}), **{i.id: i.camera.model_dump(mode="json") for i in photos}}
    made = scene_hash(d)
    # the same scene and cameras again (a retry) is not a new round
    n = int(old.get("rounds", 0)) + (0 if old.get("made_from") == made and old.get("cameras") == cams else 1)
    f.write_text(json.dumps({"made_from": made, "cameras": cams, "rounds": max(n, 1), "shape": _layout_shape(d)},
                            indent=1))
    return max(n, 1)


def _compare_state(s: ResolvedScene, d: Path) -> dict[str, Any]:
    """Whether the scene was compared with its photos since the last change (a trial never compared, another
    moved the photo's camera instead of the register and did not compare again)."""
    photos = _photo_inputs(s)
    if not photos:
        return {}
    try:
        rec = json.loads((d / COMPARE_JSON).read_text())
    except (OSError, ValueError):
        rec = {}
    # finish waits for a comparison only when one can be made: the photo files are here, compare_photo has
    # not failed COMPARE_FAILURES times, and no assumption says the photos cannot be compared
    gate = (all(i.path and Path(i.path).exists() for i in photos) and int(rec.get("failed", 0)) < COMPARE_FAILURES
            and not core._assumed(s, core.PHOTO_COMPARE_ITEMS))
    stop = ("finish() stops here while Isaac Sim is at hand; if compare_photo cannot run, set_assumptions([{item: "
            "\"photo_compare\", value: <why>}])")
    if "made_from" not in rec:
        return {"photo_compare": {"compared": False, **({"stops_finish": True} if gate else {}),
                                  **({"failed": rec["failed"]} if rec.get("failed") else {})},
                "photo_compare_hint": "the scene has never been compared with the photo(s): compose_scene, then "
                                      "compare_photo and fix what differs before reporting"
                                      + (f" ({stop})" if gate else "")}
    from agentic_sim_world_gen.preview.page import scene_hash

    out: dict[str, Any] = {"compared": True, "rounds": int(rec.get("rounds", 1))}
    cams = rec.get("cameras", {})
    moved = [i.id for i in photos if i.id in cams and cams[i.id] != i.camera.model_dump(mode="json")]
    never = [i.id for i in photos if i.id not in cams]
    if moved:
        out["camera_moved"] = moved
    if never:
        out["not_compared"] = never
    small = None
    if rec.get("made_from") != scene_hash(d):
        out["stale"] = True
        small = None if moved or never else _small_moves(rec.get("shape"), _layout_shape(d))
        if small:
            out["small_moves"] = small
    hint = ""
    if moved:
        hint = (f"the camera of {', '.join(moved)} moved after the last comparison. A photo's camera is where the photo "
                "was taken: to change where things are, move the objects, not the camera (set it back unless you were "
                "fixing its pose to the photo). ")
    if small:  # a few cm off what was compared (a nudge, the physics fixes) - not worth a render
        hint += ("since the last compare_photo only small moves: " + ", ".join(
            f"{m['id']} {m['moved_m'] * 100:.0f} cm" + (f" {m['turned_deg']:g} deg" if m.get("turned_deg") else "")
            for m in small[:8]) + (f" and {len(small) - 8} more" if len(small) > 8 else "")
            + " (within " + f"{SMALL_MOVE_M * 100:.0f} cm / {SMALL_TURN_DEG:g} deg; not compared again)")
    elif small is None and (moved or never or out.get("stale")):  # [] - only labels and the like changed
        hint += "The scene changed since the last compare_photo: compose_scene and compare_photo again before reporting"
        if out["rounds"] >= COMPARE_ROUNDS:
            hint += (f" (round {out['rounds'] + 1}: the last one - then report what still differs instead of fixing "
                     "small offsets)")
        if out["rounds"] <= COMPARE_ROUNDS and gate:  # the hint alone was read past; the last round included
            out["stops_finish"] = True
            hint += "; " + stop
    return {"photo_compare": out, **({"photo_compare_hint": hint} if hint else {})}


NAV_DIR = "nav"


def _stamp_nav(js: Path, made: str | None) -> None:
    """Set nav.json's made_from (the scene it was made from), or take it out: then the map counts as stale."""
    from agentic_sim_world_gen import atomic

    try:
        body = json.loads(js.read_text())
        body.pop("made_from", None)
    except (OSError, ValueError, AttributeError, TypeError):  # none yet, or broken: about to be written
        if made is not None:
            raise
        return
    atomic.write(js, json.dumps({**body, **({"made_from": made} if made else {})}, indent=1))  # ASCII: nav.write uses the locale's encoding


def nav_map(scene: str | Path, robot_radius: float | None = None, robot_height: float = 1.2, min_height: float = 0.05,
            resolution: float = 0.05, start: tuple[float, float] | None = None, isaac: bool = False,
            step: float = 0.02, timeout_s: int = 900) -> dict[str, Any]:
    """A navigation map for a robot: <scene>/nav/map.{pgm,yaml,png} + nav.json from the objects' bounding
    boxes, and with isaac=true also map_isaac.* + nav_isaac.json from Isaac Sim (PhysX overlap boxes against the
    colliders; needs scene.usda). Reports where a robot of that size reaches from the doors (or start).
    Also world.sdf, the bbox map's things as a Gazebo world.
    robot_radius: explicit value, else spec.purpose.robot_radius, else DEFAULT_ROBOT_RADIUS."""
    from agentic_sim_world_gen import atomic, gazebo, nav, nav_goals
    from agentic_sim_world_gen.layout.room import RoomGeometry
    from agentic_sim_world_gen.preview.page import scene_hash

    d = core._resolved_path(scene).parent
    s = core.load(scene)
    robot_radius = robot_radius or (s.spec.purpose.robot_radius if s.spec.purpose else None) or _read.DEFAULT_ROBOT_RADIUS
    robot = nav.Robot(radius=robot_radius, height=robot_height, min_height=min_height, step=step)
    if robot.min_height >= robot.height:
        return {"ok": False, "error": f"min_height {min_height} must be below robot_height {robot_height}"}
    g, warnings = nav.build(s, robot, resolution)
    out = d / NAV_DIR
    made = scene_hash(d)
    rep = nav.reach(g, s, robot, start)
    # the arguments as given (resolution is coarsened for a large room), so that a refresh for the purpose
    # checks makes the map the same way
    rep["resolution_arg"] = resolution
    if start is not None:
        rep["start_arg"] = [float(start[0]), float(start[1])]
    # keepout / speed masks for Nav2's costmap filters: only when the scene has keep-clear areas or speed limits
    mk = nav.masks(g, s)
    # start / goal poses, paths and the Nav2 template, on the bbox map (also with isaac=true)
    ps = nav_goals.poses(g, s, rep, robot)
    sdf = gazebo.world(s, robot)  # the same things as boxes, for Gazebo
    # everything is worked out before the first write, and nav.json has no made_from (= stale) until after the last
    # one, so a write that fails cannot leave a mix of old and new files that looks fresh
    _stamp_nav(out / "nav.json", None)
    files = nav.write(g, rep, out)
    files.update(nav.write_masks(mk, out))
    files["sdf"] = str(out / "world.sdf")
    atomic.write(files["sdf"], sdf)
    result: dict[str, Any] = {"ok": True, "summary": nav.summary(rep), "files": files,
                              "robot_radius": robot_radius,
                              **{k: v for k, v in rep.items()
                                 if not k.startswith("_") and k not in ("made_from", "start_arg", "resolution_arg")},
                              **{k: v[1] for k, v in mk.items()}}
    files.update(nav_goals.write_nav2(ps, out, Path(files["yaml"]).name))
    files.update(nav_goals.write_places(ps, robot, out, RoomGeometry(s.spec.room).ground_z))
    if ps["starts"]:
        from PIL import Image

        im = Image.open(files["png"]).convert("RGB")
        nav_goals.draw(im, g, ps, max(1, 900 // max(g.nx, g.ny)))
        im.save(out / "goals.png")
        files["goals_png"] = str(out / "goals.png")
    _stamp_nav(out / "nav.json", made)
    result["goals"] = {"summary": nav_goals.summary(ps), "starts": ps["starts"],
                       "goals": [{k: v for k, v in x.items() if k != "path"} for x in ps["goals"]],
                       **{k: ps[k] for k in ("no_dock", "more_objects", "no_paths") if k in ps}}
    warnings += nav.in_keepout(mk, ps)
    if start is not None and not any(x.get("at") for x in rep["starts"]):
        warnings.append(f"start {list(start)} is not a spot where the robot fits (within 1 m); nothing is reachable")
    if isaac:
        usd = d / "scene.usda"
        if not usd.exists():
            return {**result, "ok": False, "error": f"{usd} not found; run compose_scene first (the bbox map is written)"}
        ground = nav.ground(g, s.spec.room, robot.min_height)
        raw, err = _collider_map(usd, g, robot.band(), out, "isaac", timeout_s, ground=ground)
        if raw is None:
            return {**result, **err, "ok": False}
        gi = nav.with_occupancy(g, raw)
        ri = nav.reach(gi, s, robot, start)
        ri["made_from"] = made
        result["isaac"] = {"summary": nav.summary(ri), "files": nav.write(gi, ri, out, "map_isaac"),
                           **{k: v for k, v in ri.items() if k in ("free_m2", "reachable_m2", "reachable",
                                                                     "unreachable_zones", "unreachable_objects", "pockets",
                                                                     "need_width", "routes")}}
        result["compare"] = str(_nav_compare(out))
    if warnings:
        result["warnings"] = warnings
    core._event(d, "ナビ用の地図：" + nav_ja(rep) + ("（Isaac Sim でも作成）" if isaac else ""))
    return result


def _collider_map(usd: Path, g: Any, band: tuple[float, float], out: Path, stem: str,
                  timeout_s: int, exact: bool = False,
                  ground: list[float] | None = None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The cells of the nav.Grid that a collider is in, in a height band, from Isaac Sim: (its output, {}) or
    (None, the error). ground: the floor's height in each cell, where the band starts (None: 0). exact: only the surfaces of the SDF colliders, not their convex hulls. Leaves <stem>_job.json and <stem>_raw.json in `out`."""
    job = {"min": [g.x0, g.y0], "res": g.res, "dims": [g.nx, g.ny], "band": list(band), "exact": exact}
    if ground:
        job["ground"] = ground
    jf, raw = out / f"{stem}_job.json", out / f"{stem}_raw.json"
    jf.write_text(json.dumps(job))
    raw.unlink(missing_ok=True)
    proc, err = _run_isaac(NAV_MAP_SCRIPT, [str(usd), "--job", str(jf), "--out", str(raw)], timeout_s)
    if proc is None:
        return None, err
    if proc.returncode != 0 or not raw.exists():
        return None, {"error": "Isaac Sim collider map failed", **_isaac_failure(proc)}
    return json.loads(raw.read_text()), {}


def nav_ja(rep: dict[str, Any]) -> str:
    s = f"半径 {rep['robot']['radius']} m のロボットが床の {rep['reachable']:.0%} に届く"
    if z := rep.get("unreachable_zones"):
        s += f"・行けない部屋 {len(z)}"
    if o := rep.get("unreachable_objects"):
        s += f"・近づけない物 {len(o)}"
    if p := rep.get("pockets"):
        s += f"・入れない空き {len(p)}"
    return s


def _nav_compare(out: Path) -> Path:
    """map.png | map_isaac.png side by side with labels."""
    from PIL import Image, ImageDraw

    a, b = Image.open(out / "map.png"), Image.open(out / "map_isaac.png")
    pad = 28
    im = Image.new("RGB", (a.width + b.width + 12, max(a.height, b.height) + pad), "white")
    im.paste(a, (0, pad))
    im.paste(b, (a.width + 12, pad))
    dr = ImageDraw.Draw(im)
    dr.text((6, 8), "bbox (objects' boxes)", fill="black")
    dr.text((a.width + 18, 8), "Isaac Sim (colliders)", fill="black")
    path = out / "compare.png"
    im.save(path)
    return path


def _check_view(d: Path) -> dict[str, Any]:
    """Status: the latest Isaac Sim check, so the agent does not have to open check.json."""
    from agentic_sim_world_gen.preview.page import STATE, scene_hash

    try:
        rep = json.loads((d / "check.json").read_text())
    except (OSError, ValueError):
        return {}
    from agentic_sim_world_gen.preview.page import PHYSICS_KINDS, with_unresolved

    rep = with_unresolved(rep)
    counts = {k: len(rep.get(k) or []) for k, _ in PHYSICS_KINDS}
    draft = rep.get("physics") is False and not counts["unresolved"]  # a load failure is no draft
    out: dict[str, Any] = {"verdict": "draft" if draft else "needs_fix" if any(counts.values()) else "passed",
                           **{k: v for k, v in counts.items() if v}}
    try:
        made = (json.loads((d / STATE).read_text()).get("made_from") or {}).get("check")
    except (OSError, ValueError):
        made = None
    if made and made != scene_hash(d):
        out["stale"] = "the scene changed since; run check_in_isaac again"
    return {"last_check": out}


def _nav_view(d: Path) -> dict[str, Any]:
    """status: the latest navigation maps and whether the scene changed since."""
    from agentic_sim_world_gen.preview.page import scene_hash

    out = {}
    now = scene_hash(d)
    for key, name in (("bbox", "nav.json"), ("isaac", "nav_isaac.json")):
        f = d / NAV_DIR / name
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        out[key] = {k: r[k] for k in ("robot", "reachable", "free_m2", "reachable_m2", "unreachable_zones",
                                      "unreachable_objects", "pockets", "need_width", "routes") if k in r}
        out[key]["map"] = str(d / NAV_DIR / r["files"]["yaml"])
        if r.get("made_from") != now:
            out[key]["stale"] = "the scene changed since; run nav_map again"
    try:
        r = json.loads((d / NAV_DIR / "map3d.json").read_text())
    except (OSError, ValueError):
        pass
    else:
        out["map_3d"] = {"files": [str(d / NAV_DIR / f) for f in r["files"].values()], "resolution": r["resolution"]}
        if r.get("made_from") != now:
            out["map_3d"]["stale"] = "the scene changed since; run nav_map with map_3d again"
    return {"nav": out} if out else {}


PHOTO_AISLE_BASIS = "写真の実測"  # basis of the aisle assumption measure_photo records


AISLE_STEP = 0.05  # an array aisle this close to the measured width [m] is left as it is


def measure_photo(scene: str | Path, input_id: str | None = None,
                  floor_pairs: list[list[float]] | None = None, known: list[dict[str, Any]] | None = None,
                  aisle_pair: int | None = None) -> dict[str, Any]:
    """Widths as the photo's camera sees them: free width across the view at the camera and ahead, what the
    camera sees (pixel boxes, array units in view), and for pixel pairs read off the photo the metric floor distance
    next to the scene's free width on the same line. known = [{pair: index, m, from}]: widths counted off the photo,
    set against the other estimates; {pair, kind, count} and {kind, line | box}: things of known size counted
    across a pair / seen in the photo, the width worked out here. Pure Python (no Isaac Sim).
    aisle_pair: the index of the floor pair that spans an aisle. Its width (best_m, with range_m) becomes
    what the layout aims at: SceneSpec.photo_aisle, the assumption 「aisle」 (a guess, basis 「写真の実測」), the
    aisle of the array whose rows stand on both sides of the pair, and the usability widths
    (layout.usability.photo_aisle). The
    result's `aisle` says what changed and the scene's width against the photo's on that line (`ratio`)."""
    from agentic_sim_world_gen.photo_measure import measure

    out = measure(core.load(scene), input_id, floor_pairs, known, scene_dir=core._resolved_path(scene).parent)
    if aisle_pair is None or not out.get("ok"):
        return out
    rows = out.get("floor_pairs") or []
    if not 0 <= aisle_pair < len(rows) or "error" in rows[aisle_pair]:
        out["aisle"] = {"error": f"aisle_pair {aisle_pair}: no measured floor pair with that index"}
        return out
    out["aisle"] = _use_photo_aisle(scene, out["input"], rows[aisle_pair])
    return out


def _use_photo_aisle(scene: str | Path, input_id: str, row: dict[str, Any]) -> dict[str, Any]:
    from agentic_sim_world_gen.layout import usability
    from agentic_sim_world_gen.photo_measure import line_width
    from agentic_sim_world_gen.scene.conflicts import AISLE_ITEMS, _stated
    from agentic_sim_world_gen.scene.spec import Assumption, PhotoAisle

    d = core._resolved_path(scene).parent
    s = core.load(scene)
    m = row.get("best_m") or row["photo_m"]
    lo, hi = row.get("range_m") or (m, m)
    lo, hi = min(lo, m), max(hi, m)  # best_m may be the median of several estimates, outside the geometry's range
    got: dict[str, Any] = {"m": m, "range_m": [lo, hi], "scene_m_was": row["scene_m"],
                           "ratio_was": round(row["scene_m"] / m, 2)}
    said = _stated(s, AISLE_ITEMS)
    if said is not None and said[1].given:
        got["kept"] = (f"the user said the aisle is {said[0]:g} m (assumption {said[1].item!r}): nothing was changed; "
                       f"the photo measures {m:g} m - tell them when the two differ")
        return got
    s.spec.photo_aisle = PhotoAisle(m=m, range_m=(lo, hi), input=input_id, points=[tuple(p[:2]) for p in row["points"]])
    _, t_lo, t_hi = usability.photo_aisle(s)
    # the rows on both sides of the measured line belong to one array: its aisle is the measured one
    sides = [str(n).split(".")[0] for n in row.get("scene_by") or [] if n and "." in str(n)]
    arrays = []
    for o in s.spec.objects:
        if len(sides) == 2 and sides[0] == sides[1] == o.id and o.array is not None and o.array.rows > 1 \
                and abs(o.array.aisle - m) > AISLE_STEP:
            arrays.append({"object": o.id, "aisle_was": o.array.aisle, "aisle": m})
            o.array = o.array.model_copy(update={"aisle": m})
    row_ = Assumption(item="aisle", value=f"{m:g} m（{lo:g}〜{hi:g} m）", basis=f"{PHOTO_AISLE_BASIS}（{input_id}）")
    s.spec.assumptions = [a for a in s.spec.assumptions if a.key() != row_.key()] + [row_]
    core._save(s, d, f"通路幅を写真の実測 {m:g} m に")
    w, by = line_width(core.load(scene), *s.spec.photo_aisle.points)
    got.update(scene_m=w, scene_by=by, ratio=round(w / m, 2), ok=t_lo <= w <= t_hi)
    if arrays:
        got["arrays"] = arrays
    if row.get("single") or row.get("disagree"):
        got["warning"] = ("one estimate only" if row.get("single") else "the estimates disagree") + \
            ": count shelf units / floor tiles across the aisle and pass `known` before trusting this width"
    if not got["ok"]:
        got["next"] = (f"the scene is {w:g} m there against {m:g} m in the photo: move the rows "
                       f"{'closer' if w > m else 'apart'} (set_array aisle / move_object / set_room); issue `photo_aisle` "
                       "stays until the widths agree")
    return got


def _photo_aisle_view(s: ResolvedScene) -> dict[str, Any]:
    """The aisle measured in a photo next to the scene's width on the same line, as it is now."""
    from agentic_sim_world_gen.layout import usability
    from agentic_sim_world_gen.photo_measure import line_width

    t = usability.photo_aisle(s)
    if t is None or s.spec.room.outdoor or len(s.spec.photo_aisle.points) != 2:
        return {}
    w, by = line_width(s, *s.spec.photo_aisle.points)
    return {"photo_aisle": {"photo_m": t[0], "range_m": [t[1], t[2]], "scene_m": w, "ratio": round(w / t[0], 2),
                            "scene_by": by, "ok": t[1] <= w <= t[2]}}


def generate_data(scene: str | Path, sdg: SdgSpec | dict[str, Any] | None = None, dry_run: bool = False,
                  timeout_s: int | None = None) -> dict[str, Any]:
    """Synthetic data with Replicator: recompose scene.usda (semantic labels), plan the frames
    (agentic_sim_world_gen.sdg) into sdg/plan.json and run scripts/isaac/sdg.py. `sdg` replaces the saved settings.
    dry_run only writes and returns the plan (no Isaac Sim needed)."""
    import shutil

    from agentic_sim_world_gen.sdg import plan

    d = core._resolved_path(scene).parent.resolve()
    s = core.load(scene)
    if sdg is not None:
        s.spec.sdg = sdg if isinstance(sdg, SdgSpec) else SdgSpec.model_validate(sdg)
        core._save(s, d)
    cfg = s.spec.sdg or SdgSpec()
    pl = plan(s, cfg)
    out = d / "sdg"
    out.mkdir(parents=True, exist_ok=True)
    (out / "plan.json").write_text(json.dumps(pl, indent=1, ensure_ascii=False), encoding="utf-8")
    head = {"plan": str(out / "plan.json"), "frames": len(pl["frames"]), "classes": sorted(set(pl["classes"].values()) - {""}),
            "plan_warnings": pl["warnings"]}
    if pl.get("materials"):
        head["materials"] = {t: [c["name"] for c in cands] for t, cands in pl["materials"].items()}
    if dry_run:
        return {"ok": True, **head, "sample_frames": pl["frames"][:3]}
    core.compose_scene(d)
    for sub in ("basic", "coco", "kitti", "bag"):  # bag: made from basic by sdg_bag
        shutil.rmtree(out / sub, ignore_errors=True)
    for f in ("summary.json", "sheet.jpg", "frames.json"):
        (out / f).unlink(missing_ok=True)
    sheet = out / "sheet.jpg"
    proc, err = _run_isaac(SDG_SCRIPT, [str(d / "scene.usda"), "--plan", str(out / "plan.json"), "--out", str(out),
                                        "--sheet", str(sheet)],
                           timeout_s or 600 + 10 * len(pl["frames"]))  # startup + asset loading, then ~1 s/frame
    if proc is None:
        return err
    summ = out / "summary.json"
    if not summ.exists():
        return {"ok": False, "returncode": proc.returncode, **head, **_isaac_failure(proc)}
    r = json.loads(summ.read_text(encoding="utf-8"))
    bad = [f for f in r.pop("per_frame") if not f.get("ok")]
    n_ok = r.pop("ok")
    return {
        **head,
        **r,  # "classes" becomes the per-class box counts
        "ok": proc.returncode == 0 and n_ok == r["frames"],
        "frames_ok": n_ok,
        "bad_frames": bad[:10],
        "output": {w: str(out / w) for w in pl["writers"]},
        "summary": str(summ),
        **({"image": str(sheet)} if sheet.exists() else {}),
    }


def fit_photos(request: dict[str, Any] | Any, out_dir: str | Path | None = None, depth: bool = False,
               apply: bool | None = None) -> dict[str, Any]:
    """Room size, openings and the photo cameras from landmarks picked in several photos of one room
    (agentic_sim_world_gen.photo_fit). With out_dir, the request and the result go to photo_fit.json.
    `room` holds Room fields (width, depth, height, openings) and each camera PhotoCamera fields
    (position, look_at, hfov_deg) for create_scene / set_room / set_input.
    apply (default: when out_dir is a scene folder): write the room (size, the openings fitted, the height when
    fitted) and each photo input's camera into that scene in one save, recorded in the history and as guessed
    assumptions (basis 「写真から当てはめ」); the result's `applied` says what, and warnings name cameras that end
    up inside an object or outside the room.
    depth=true: the photos with `image` get a depth map (agentic_sim_world_gen.depth, MoGe-2 in AGENTIC_SIM_WORLD_GEN_DEPTH_PYTHON; kept as
    <stem>.depth.npz) and their points / lines / surfaces the depth at their pixel; it sets the scale without a
    ceiling landmark.
    A fitted height outside the room's range (FitRequest.place / height_range; the scene's place when out_dir is a
    scene folder; no place or one not listed: no range) or suspect is fitted again held at a typical one;
    `height_refit` has both fits and the one taken (the held one when the landmarks fit it about as well and nothing
    measured in meters fits it worse). apply writes a held height only when the request gave it."""
    from agentic_sim_world_gen.photo_fit import FitRequest, fit

    info = None
    if depth:
        from agentic_sim_world_gen import depth as dp

        raw = request.model_dump(mode="json") if isinstance(request, FitRequest) else json.loads(json.dumps(request))
        images = [c["image"] for c in (raw.get("photos") or {}).values() if isinstance(c, dict) and c.get("image")]
        if not images:
            return {"ok": False, "error": "depth=true needs `image` (the photo's path) on the photos"}
        made = dp.run(images)
        if not made["ok"]:
            return made
        info = dp.fill(raw)
        request = raw
    try:
        req = request if isinstance(request, FitRequest) else FitRequest.model_validate(request)
    except Exception as e:  # pydantic ValidationError: say what is wrong, do not raise
        return {"ok": False, "error": str(e)}
    scene = None  # loaded once: its place for the fit, then apply
    if out_dir is not None and core._resolved_path(out_dir).exists():
        try:
            scene = core.load(out_dir)
        except Exception as e:  # a broken scene: say so, do not raise
            return {"ok": False, "error": f"out_dir: the scene could not be read ({e})"}
        if req.place is None and scene.spec.room.place is not None:
            # the scene's place sets the wall heights a fitted height is held to
            req = req.model_copy(update={"place": scene.spec.room.place})
    r = fit(req)
    if info is not None and r.get("ok"):
        from agentic_sim_world_gen import depth as dp

        r["depth"] = info
        if hint := dp.fov_hint(info, req.hfov_deg if not any(c.hfov_deg for c in req.photos.values()) else
                               next(c.hfov_deg for c in req.photos.values() if c.hfov_deg)):
            r["warnings"].append(hint + f"; the fit used {next(iter(r['cameras'].values()))['hfov_deg']}")
        if not any(o.depth for c in req.photos.values() for o in [*c.points, *c.lines, *c.surfaces]):
            r["warnings"].append("depth=true but no pixel got a depth (no maps / no points)")
    if r.get("ok") and not any(lo.object for lo in req.locate):
        r["warnings"].append("no furniture located: add `locate` with `object` (the scene id) for each piece of "
                             "furniture the photos show - 2-4 pixels where it meets the floor, z=0 (`edge` front / back) - and "
                             "place_from_photos with the scene folder instead of guessing by relations")
    if out_dir is not None and r.get("ok"):
        p = Path(out_dir)
        p.mkdir(parents=True, exist_ok=True)
        f = p / "photo_fit.json"
        f.write_text(json.dumps({"request": req.model_dump(mode="json"), "result": r}, ensure_ascii=False, indent=1))
        r["file"] = str(f)
    if apply is None:
        apply = scene is not None
    if apply and r.get("ok"):
        if scene is None:
            r["warnings"].append("apply: out_dir is not a scene folder (no scene.resolved.json) - nothing applied")
        else:
            r["applied"] = _apply_fit(out_dir, req, r, scene)
            r["warnings"] += r["applied"].pop("warnings")
    return r


FIT_BASIS = "写真から当てはめ"  # the assumptions fit_photos(apply) records


def _apply_fit(scene: str | Path, req: Any, r: dict[str, Any], s: Any = None) -> dict[str, Any]:
    """fit_photos' room and cameras into the scene: Room width / depth (and height when fitted), the fitted
    openings merged by id (style / clearance kept, the scene's other openings left alone), each photo input's
    camera; one save with one history line, and the room size, openings and cameras as guessed assumptions.
    s: the scene already loaded."""
    from agentic_sim_world_gen.scene.plan import Opening
    from agentic_sim_world_gen.scene.spec import PhotoCamera, Room
    from agentic_sim_world_gen.scene.walls import WALL_JA

    s = s if s is not None else core.load(scene)
    d = core._resolved_path(scene).parent
    room, warnings, done = r["room"], [], {}
    parts = []
    if s.spec.room.plan is not None or s.spec.room.outdoor:
        warnings.append("apply: the scene's room is a floor plan / a site - fit_photos fits a rectangular room, "
                        "so the room was left as it is (only the cameras were applied)")
    else:
        data = s.spec.room.model_dump()
        data.update(width=room["width"], depth=room["depth"])
        suspect = room.get("height_fitted") and room.get("height_suspect")
        # held at the height the request gave: the size was fitted at it, so the scene gets both; a typical
        # height held does not replace the scene's (set_room's, say): kept, as any height the fit did not fit
        held = ((r.get("height_refit") or {}).get("adopted") == "held" and "height" in req.model_fields_set
                and abs(req.height - room["height"]) <= 0.01)
        if suspect:  # the ceiling's landmarks are likely misread: the room's size is used, its height not
            warnings.append(f"apply: the fitted height {room['height']} m is suspect (see scale.height_suspect) - the "
                            f"scene's {s.spec.room.height} m was kept; fit again with fit_height=false, or set_room(height="
                            f"{room['height']}) if the ceiling really is that high")
        elif room.get("height_fitted") or held:
            data["height"] = room["height"]
        elif abs(room["height"] - s.spec.room.height) > 0.01:
            warnings.append(f"apply: the fit used the height {room['height']} m but the scene's room is "
                            f"{s.spec.room.height} m (kept) - give the scene's height in the request, or fit it")
        ops = {o["id"] or f"{o['kind']}_{i + 1}": o for i, o in enumerate(data.get("openings") or [])}
        for o in room["openings"]:
            old = ops.get(o["id"], {})
            ops[o["id"]] = Opening.model_validate({**old, **{k: o[k] for k in ("id", "kind", "wall", "offset", "width")},
                                                   "height": o["height"], "sill": o.get("sill")}).model_dump()
        data["openings"] = list(ops.values())
        s.spec.room = Room.model_validate(data)
        h = s.spec.room.height
        done["room"] = {"width": room["width"], "depth": room["depth"], "height": h,
                        "openings": [o["id"] for o in room["openings"]]}
        parts.append(f"部屋 {room['width']:.2f} × {room['depth']:.2f} m・天井 {h:.2f} m"
                     + ("（高さも推定）" if room.get("height_fitted") and not suspect else
                        "（推定した高さが外れたので高さを固定）" if held else ""))
        if room["openings"]:
            parts.append(f"開口 {len(room['openings'])}")
    inputs = {i.id: i for i in s.spec.inputs}
    cams, missing = [], []
    for cid, c in r["cameras"].items():
        inp = inputs.get(cid)
        if inp is None or inp.kind == "reference":
            missing.append(cid)
            continue
        inp.camera = PhotoCamera(position=c["position"], look_at=c["look_at"], hfov_deg=c["hfov_deg"])
        cams.append(cid)
    if missing:
        warnings.append(f"apply: no photo input with the id of {', '.join(missing)} - their cameras were not written "
                        "(the photo ids in the request must be the scene's input ids; add them with set_input)")
    done["cameras"] = cams
    if cams:
        parts.append(f"カメラ {len(cams)} 台")
    rows = []
    if "room" in done:
        rows.append(Assumption(item="size", value=parts[0].removeprefix("部屋 ") + f"（rms {r['rms_px']} px）",
                               basis=FIT_BASIS))
        if room["openings"]:
            rows.append(Assumption(item="openings", basis=FIT_BASIS, value="、".join(
                f"{o['id']}：{WALL_JA.get(o['wall'], o['wall'])}の壁 {o['offset']:.2f} m・幅 {o['width']:.2f} m"
                for o in room["openings"])))
    if cams:
        rows.append(Assumption(item="cameras", basis=FIT_BASIS, value=f"{len(cams)} 台（{', '.join(cams)}）"))
    keys = {a.key() for a in rows}
    prev = {a.key(): a for a in s.spec.assumptions}
    for a in rows:
        if a.key() in prev:
            a.options = list(prev[a.key()].options)
    s.spec.assumptions = [a for a in s.spec.assumptions if a.key() not in keys] + rows
    out = core._save(s, d, "写真から当てはめ：" + ("・".join(parts) or "変更なし"))
    warnings += _photos._camera_warnings(s)
    done["issues"] = len(out.get("issues", []))
    done["warnings"] = warnings
    return done
