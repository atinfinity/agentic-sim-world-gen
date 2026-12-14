"""Closed-loop Nav2 evaluation of a scene's places (pure Python, no ROS import).

The Nav2 side is a client object passed in (agentic_sim_world_gen_ros.nav2_client in production,
a scripted fake in tests). A goal is a dict {"x": m, "y": m, "yaw_deg": deg} in the map frame.

Client interface (all times are sim seconds):
  plan(goal) -> {"ok": bool, "length_m": float | None, "error_code": int, "error_msg": str}
      ComputePathToPose from the current pose (use_start=false).
  go(goal, limit_s, on_feedback) -> {"status": str, "error_code": int, "error_msg": str}
      NavigateToPose. status is one of "succeeded", "aborted", "canceled", "timeout".
      The client itself returns "timeout" (after cancelling) once now() passes the start by
      limit_s. on_feedback(distance_remaining_m, now_s) -> bool is called on every feedback;
      when it returns True the client cancels the goal and returns "canceled".
      The end position is NOT returned: this module calls true_pose() after go() returns.
  cancel() -> None          cancel any running goal (called as a safety net after a failed go)
  true_pose() -> (x, y, yaw_deg) | None   ground truth in the map frame (robot.json pose + /odom)
  amcl_pose() -> (x, y) | None            latest /amcl_pose, or None if none arrived yet
  now() -> float            sim time from /clock
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import outputs

EVAL_FORMAT_VERSION = 1
EVAL_DIR = "nav2_eval"
EVAL_FILE = "eval.json"

REACH_TOL_M = 0.35  # a true end position within this of the goal counts as reached
SPEED_M_S = 0.2
LIMIT_FACTOR = 3.0
LIMIT_BASE_S = 30.0
STUCK_S = 15.0  # sim seconds without distance_remaining shrinking
STUCK_EPS_M = 0.02
AMCL_WAIT_S = 10.0
AMCL_MAX_ERR_M = 0.5
READY_WAIT_S = 60.0  # wall seconds to wait for Nav2 (TF, costmaps) to accept the first plan
READY_POLL_S = 2.0
TRANSIENT_CODES = (None, 202)  # no answer / TF_ERROR: Nav2 is still starting
NEAR_N = 2
ROUTE_NEAR_M = 1.0
STALE_MAP_MSG = "the map in the ROS 2 package differs from nav/map.pgm: rerun ros2-package and restart bringup"


class EvalError(Exception):
    """The evaluation cannot run (message is user-facing)."""


def time_limit_s(length_m: float) -> float:
    return length_m / SPEED_M_S * LIMIT_FACTOR + LIMIT_BASE_S


def check_map_fresh(nav_map: str | Path, pkg_map: str | Path) -> None:
    """Raise EvalError unless both map images are byte-identical."""
    try:
        a = Path(nav_map).read_bytes()
        b = Path(pkg_map).read_bytes()
    except OSError as e:
        raise EvalError(f"cannot compare maps: {e}") from None
    if a != b:
        raise EvalError(STALE_MAP_MSG)


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def nearest_objects(objects: list[dict[str, Any]], at: tuple[float, float], n: int = NEAR_N) -> list[dict[str, Any]]:
    rows = sorted(({"id": o["id"], "dist_m": round(_dist((o["x"], o["y"]), at), 2)} for o in objects),
                  key=lambda r: r["dist_m"])
    return rows[:n]


def tight_route(routes: list[dict[str, Any]], at: tuple[float, float]) -> dict[str, Any] | None:
    best = None
    for r in routes:
        d = _dist(tuple(r["at"]), at)
        if d <= ROUTE_NEAR_M and (best is None or d < best[0]):
            best = (d, r)
    if best is None:
        return None
    r = best[1]
    return {"to": r.get("to"), "width_m": r.get("width_m"), "narrowest_at": r["at"]}


def _wait_localized(client: Any, sleep: Callable[[float], None]) -> tuple[bool, float | None]:
    """Wait up to AMCL_WAIT_S sim seconds (and 3x that in wall time, if /clock stalls) for /amcl_pose.

    Returns (ok, error_m).
    """
    t0, w0 = client.now(), time.monotonic()
    while True:
        amcl, true = client.amcl_pose(), client.true_pose()
        if amcl is not None and true is not None:
            err = _dist(amcl, true[:2])
            return err <= AMCL_MAX_ERR_M, round(err, 3)
        if client.now() - t0 >= AMCL_WAIT_S or time.monotonic() - w0 >= AMCL_WAIT_S * 3:
            return False, None
        sleep(0.2)


def _transient(plan: dict[str, Any]) -> bool:
    return not plan.get("ok") and plan.get("error_code") in TRANSIENT_CODES


def _goal_of(place: dict[str, Any]) -> dict[str, float]:
    return {"x": float(place["x"]), "y": float(place["y"]), "yaw_deg": float(place.get("yaw_deg") or 0.0)}


def _wait_ready(
    client: Any, goal: dict[str, float], clock: Callable[[], float], sleep: Callable[[float], None]
) -> tuple[dict[str, Any], float]:
    """Plan to goal until the failure is not transient (Nav2 still starting) or READY_WAIT_S wall seconds pass.

    Returns (last plan result, seconds waited). A transient result at the end means not ready.
    """
    t0 = clock()
    while True:
        plan = client.plan(goal)
        waited = clock() - t0
        if not _transient(plan) or waited >= READY_WAIT_S:
            return plan, waited
        sleep(READY_POLL_S)


class _NotReady(Exception):
    def __init__(self, plan: dict[str, Any]):
        self.plan = plan


def _pick_places(places: list[dict[str, Any]], wanted: list[str] | None) -> list[dict[str, Any]]:
    if not wanted:  # the robot starts on its start place: trying it would always pass at 0 m
        return [p for p in places if p.get("kind") != "start"]
    by_key = {}
    for p in places:
        by_key[p.get("id")] = p
        by_key.setdefault(p.get("name"), p)
    missing = [w for w in wanted if w not in by_key]
    if missing:
        have = ", ".join(str(p.get("id")) for p in places)
        raise EvalError(f"unknown places {missing}; available ids: {have}")
    return [by_key[w] for w in wanted]


def _eval_one(
    client: Any,
    place: dict[str, Any],
    info: dict[str, Any],
    plan_only: bool,
    plan: dict[str, Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """plan: an already obtained plan result to reuse.

    Raises _NotReady if planning keeps failing transiently, or if navigate_to_pose keeps rejecting the goal
    for READY_WAIT_S wall seconds (bt_navigator can come up after the planner).
    """
    goal = _goal_of(place)
    gxy = (goal["x"], goal["y"])
    row: dict[str, Any] = {"id": place.get("id"), "name": place.get("name"), "goal": goal}
    amcl, true = client.amcl_pose(), client.true_pose()
    row["amcl_error_m"] = round(_dist(amcl, true[:2]), 3) if amcl is not None and true is not None else None
    t0 = client.now()
    stop = gxy

    suspect = False
    if plan is None:
        plan = client.plan(goal)
        if _transient(plan):
            sleep(READY_POLL_S)
            plan = client.plan(goal)
            if _transient(plan):
                raise _NotReady(plan)
    if not plan.get("ok"):
        row.update(status="plan_failed", error_code=plan.get("error_code"), error_msg=plan.get("error_msg"))
    elif plan_only:
        row.update(status="planned", length_m=plan.get("length_m"))
        row["elapsed_s"] = round(client.now() - t0, 1)
        return row
    else:
        length = float(plan.get("length_m") or 0.0)
        limit = time_limit_s(length)
        row.update(length_m=round(length, 2), limit_s=round(limit, 1))
        st: dict[str, Any] = {}

        def on_feedback(remaining: float, now_s: float) -> bool:
            if remaining < st["best"] - STUCK_EPS_M:
                st["best"], st["t"] = remaining, now_s
            elif now_s - st["t"] >= STUCK_S:
                st["stuck"] = True
            return st["stuck"]

        t_rej = None  # wall time of the first rejection (clock is only read when rejected)
        while True:
            t0 = client.now()
            st.update(best=math.inf, t=t0, stuck=False)
            res = client.go(goal, limit, on_feedback)
            if res.get("status") != "rejected":
                break
            t_rej = clock() if t_rej is None else t_rej
            if clock() - t_rej >= READY_WAIT_S:
                raise _NotReady(res)
            sleep(READY_POLL_S)
        end = client.true_pose()
        row["elapsed_s"] = round(client.now() - t0, 1)
        row["end"] = [round(end[0], 3), round(end[1], 3)] if end else None
        if end:
            stop = (end[0], end[1])
            row["dist_to_goal_m"] = round(_dist(stop, gxy), 3)
        got = res.get("status")
        if st["stuck"]:
            row["status"] = "stuck"
        elif got == "timeout":
            row["status"] = "timeout"
        elif got == "succeeded":
            if end is not None and row["dist_to_goal_m"] <= REACH_TOL_M:
                row["status"] = "reached"
            else:
                row["status"] = "off_goal"
        else:
            row["status"] = "nav_failed"
        if row["status"] != "reached":
            amcl_end = client.amcl_pose()
            if amcl_end is not None and end is not None:
                row["amcl_error_end_m"] = round(_dist(amcl_end, end[:2]), 3)
                suspect = row["amcl_error_end_m"] > AMCL_MAX_ERR_M
            row["error_code"] = res.get("error_code")
            row["error_msg"] = res.get("error_msg")
            client.cancel()
    if suspect:
        row["suspect"] = "localization"  # AMCL was off at the end: the failure says nothing about the objects
    elif row["status"] != "reached":
        row["near"] = nearest_objects(info["objects"], stop)
        row["static"] = "reachable"  # places.json goals are reachable on the static map
        tr = tight_route(info["routes"], stop)
        if tr:
            row["tight_route"] = tr
    return row


NOT_READY_NEXT = (
    "Nav2 is still starting; this is not a placement problem. Rerun with the same arguments in about 60 s "
    "(the first start can take over 6 minutes)"
)
LOCALIZATION_NEXT = "the robot's localization (AMCL) drifted while driving: do not move objects; check bringup and retry"
NEXT_HINT = (
    "move the objects listed in near with move_object (set_layout to widen), then run nav_map, "
    "ros2_package, bringup_stop/bringup_start and nav2_eval again"
)


def evaluate(
    scene: str,
    client: Any,
    *,
    root: str | None = None,
    pkg_map: str | Path,
    places: list[str] | None = None,
    plan_only: bool = False,
    max_goals: int = 5,
    budget_s: float = 240.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run the plan-then-drive evaluation, write <scene>/nav2_eval/eval.json and return the summary.

    places: ids or names to run (default: all but the start place, where the robot already is).
    """
    info = outputs.eval_inputs(scene, root)
    check_map_fresh(info["nav_map"], pkg_map)
    chosen = _pick_places(info["places"], places)

    mr, rr = info["map_radius_m"], info["robot_radius_m"]
    warnings: list[str] = []
    if isinstance(mr, (int, float)) and isinstance(rr, (int, float)) and mr < rr:
        warnings.append(
            f"map_radius_m {mr} is smaller than robot_radius_m {rr}: static reachability is optimistic; "
            "rerun nav_map with the robot's radius"
        )
    result: dict[str, Any] = {
        "format_version": EVAL_FORMAT_VERSION,
        "scene": info["scene"],
        "scene_format_version": info["scene_format_version"],
        "map_radius_m": mr,
        "robot_radius_m": rr,
        "plan_only": plan_only,
        "warnings": warnings,
        "nav2": "ok",
        "localization": "ok",
        "goals": [],
        "not_run": [],
        "rate": None,
    }
    if chosen:
        plan0, waited = _wait_ready(client, _goal_of(chosen[0]), clock, sleep)
    else:
        plan0, waited = None, 0.0
    result["ready_wait_s"] = round(waited, 1)
    if plan0 is not None and _transient(plan0):
        result["nav2"] = "not_ready"
        result["ready_error"] = {"error_code": plan0.get("error_code"), "error_msg": plan0.get("error_msg")}
        result["localization"] = None  # not checked: Nav2 never became ready
        result["not_run"] = [p.get("id") for p in chosen]
        result["next"] = NOT_READY_NEXT
        return _write(info["scene"], result)

    ok, err = _wait_localized(client, sleep)
    result["amcl_error_m"] = err
    if not ok:
        result["localization"] = "not_converged"
        result["not_run"] = [p.get("id") for p in chosen]
        result["next"] = (
            "AMCL has not converged (no /amcl_pose within 10 s or error over 0.5 m): "
            "this is not a blocked route; restart bringup and retry"
        )
        return _write(info["scene"], result)

    start = clock()
    for i, p in enumerate(chosen):
        if i >= max_goals or clock() - start >= budget_s:
            result["not_run"] = [q.get("id") for q in chosen[i:]]
            break
        try:
            row = _eval_one(client, p, info, plan_only, plan0 if i == 0 else None, sleep, clock)
        except _NotReady as nr:
            result["nav2"] = "not_ready"
            result["ready_error"] = {"error_code": nr.plan.get("error_code"), "error_msg": nr.plan.get("error_msg")}
            result["not_run"] = [q.get("id") for q in chosen[i:]]
            break
        result["goals"].append(row)

    tried = result["goals"]
    good = "planned" if plan_only else "reached"
    n_ok = sum(1 for g in tried if g["status"] == good)
    result["tried"] = len(tried)
    result["reached" if not plan_only else "planned"] = n_ok
    result["rate"] = round(n_ok / len(tried), 3) if tried else None
    failed = [g for g in tried if g["status"] != good]
    if result["nav2"] == "not_ready":
        result["next"] = NOT_READY_NEXT
    elif failed and all(g.get("suspect") for g in failed):
        result["next"] = LOCALIZATION_NEXT
    elif failed:
        result["next"] = NEXT_HINT
    elif result["not_run"]:
        result["next"] = f"call nav2_eval again with places={result['not_run']} for the rest"
    else:
        result["next"] = "all tried places passed"
    return _write(info["scene"], result)


def _write(scene_dir: str, result: dict[str, Any]) -> dict[str, Any]:
    out = Path(scene_dir) / EVAL_DIR
    out.mkdir(parents=True, exist_ok=True)
    path = out / EVAL_FILE
    path.write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    result["eval_json"] = str(path)  # not in the file itself
    return result
