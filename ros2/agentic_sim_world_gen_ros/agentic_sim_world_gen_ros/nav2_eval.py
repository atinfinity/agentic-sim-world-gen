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
  true_pose() -> (x, y, yaw_deg) | None   ground truth in the map frame (robot.json pose + /ground_truth/odom, else /odom)
  amcl_pose() -> (x, y) | None            latest /amcl_pose, or None if none arrived yet
  localized_pose() -> (x, y) | None       where Nav2 has the robot now (map->odom + /odom), also between /amcl_pose
  now() -> float            sim time from /clock
  people() -> [(x, y)] | None   the people walking about (ros_run.py --people), None without them
Only used with reset_start (see _reset_start):
  request_reset() -> bool   publish /reset_pose; False if nobody subscribes (a package from an old ros_run)
  odom_pose() -> (x, y, yaw_deg) | None   latest /odom pose (the robot returns to its start at 0, 0, 0; so must the true one)
  send_initial_pose() -> None   publish /initialpose at the robot.json pose, stamped with the latest /clock
  clear_costmaps() -> bool  clear the global and local costmaps; False if a service is missing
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
# no answer / TF_ERROR: Nav2 is still starting. TIMEOUT: the costmap was not current in time (seen on Isaac Sim when
# reset_start clears it right after the start); a blocked route is NO_VALID_PATH (208)
TRANSIENT_CODES = (None, 202, 207)
RESET_WAIT_S = 5.0  # sim seconds for /odom to return to the origin and settle after /reset_pose
RESET_POS_M = 0.05
RESET_YAW_DEG = 3.0
RESET_SETTLE_S = 0.5  # sim seconds between the two odom reads that must agree
RESET_SETTLE_M = 0.01
# Nav2 reports the end of a drive while the robot may still turn. Reset then, it turned 3.3 deg on its start pose
STILL_WAIT_S = 3.0  # sim seconds at most to wait for it to stand still
STILL_S = 0.3
STILL_DEG = 1.0
# AMCL stamps map->odom 1 s ahead (transform_tolerance), so for that long after /initialpose TF still gives the pose it
# made up at the jump: a plan then starts metres away from the robot
TF_SETTLE_S = 1.5
FREEZE_S = 3.0  # sim seconds within which the robot, on its way, neither moved nor turned: it froze
FREEZE_M = 0.05
FREEZE_DEG = 10.0
PERSON_RADIUS_M = 0.15  # the capsule collider of a character
NEAR_N = 2
ROUTE_NEAR_M = 1.0
STALE_MAP_MSG = "the map in the ROS 2 package differs from nav/map.pgm: rerun ros2-pkg and restart bringup"
# costmap filter masks: nav/ has them only when the scene has keepout areas / speed limits, and the package's
# maps/ must have the same ones (a mask missing on either side differs too)
MASK_FILES = ("keepout_mask.pgm", "keepout_mask.yaml", "speed_mask.pgm", "speed_mask.yaml")


class EvalError(Exception):
    """The evaluation cannot run (message is user-facing)."""


def time_limit_s(length_m: float) -> float:
    return length_m / SPEED_M_S * LIMIT_FACTOR + LIMIT_BASE_S


def check_map_fresh(nav_map: str | Path, pkg_map: str | Path) -> None:
    """Raise EvalError unless both map images are byte-identical, and so are the costmap filter masks next to them
    (MASK_FILES in nav/ and in the package's maps/)."""
    try:
        a = Path(nav_map).read_bytes()
        b = Path(pkg_map).read_bytes()
    except OSError as e:
        raise EvalError(f"cannot compare maps: {e}") from None
    if a != b:
        raise EvalError(STALE_MAP_MSG)
    for name in MASK_FILES:
        fa, fb = Path(nav_map).parent / name, Path(pkg_map).parent / name
        try:
            same = fa.is_file() == fb.is_file() and (not fa.is_file() or fa.read_bytes() == fb.read_bytes())
        except OSError as e:
            raise EvalError(f"cannot compare maps: {e}") from None
        if not same:
            raise EvalError(f"{name}: {STALE_MAP_MSG.replace('nav/map.pgm', 'nav/' + name)}")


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


def _wait_still(client: Any, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    """Until the robot stands still, or STILL_WAIT_S."""
    t0, w0 = client.now(), clock()
    prev, since = client.true_pose(), t0
    while client.now() - t0 < STILL_WAIT_S and clock() - w0 < STILL_WAIT_S * 3:
        sleep(0.1)
        p, now = client.true_pose(), client.now()
        if p is None or prev is None or now - since < STILL_S:
            prev = prev or p
            continue
        if _dist(p[:2], prev[:2]) <= RESET_SETTLE_M and abs((p[2] - prev[2] + 180.0) % 360.0 - 180.0) <= STILL_DEG:
            return
        prev, since = p, now


def _reset_start(
    client: Any, clock: Callable[[], float], sleep: Callable[[float], None], localize: bool = True
) -> str | None:
    """Put the robot back on its start pose. Returns None on success, else "reset" or "localization" (the failed part).

    Order matters (the jump must not confuse Nav2): cancel the goal, wait until the robot stands still, request the
    reset and drop the held amcl_pose, wait until /odom is back at the origin and still, send /initialpose (stamped after the jump), wait for AMCL and until
    TF follows it (TF_SETTLE_S), then clear both costmaps (the local one is in odom coordinates and keeps old obstacles;
    the global one may have been marked from the wrong pose).
    localize=False (first goal): Nav2 may still be starting, so a costmap clear failure is tolerated and the caller
    waits for AMCL itself.
    """
    client.cancel()
    _wait_still(client, clock, sleep)
    if not client.request_reset():
        return "reset"
    t0, w0 = client.now(), clock()
    prev: tuple[tuple[float, float, float], float] | None = None
    while True:
        p, now = client.odom_pose(), client.now()
        home = (
            p is not None
            and math.hypot(p[0], p[1]) <= RESET_POS_M
            and abs((p[2] + 180.0) % 360.0 - 180.0) <= RESET_YAW_DEG
        )
        if home:
            if prev is None:
                prev = (p, now)
            elif now - prev[1] >= RESET_SETTLE_S:
                if _dist(p[:2], prev[0][:2]) <= RESET_SETTLE_M:
                    break
                prev = (p, now)
        else:
            prev = None
        if now - t0 >= RESET_WAIT_S or clock() - w0 >= RESET_WAIT_S * 3:
            return "reset"
        sleep(0.1)
    client.send_initial_pose()
    if localize and not _wait_localized(client, sleep)[0]:
        return "localization"
    t0, w0 = client.now(), clock()
    while client.now() - t0 < TF_SETTLE_S and clock() - w0 < TF_SETTLE_S * 10:
        sleep(0.1)
    if not client.clear_costmaps() and localize:
        return "reset"
    return None


class DriveWatch:
    """While the robot drives: how often it froze (FREEZE_S), how near a person came to it, and how far off Nav2's
    localization was."""

    def __init__(self, robot_radius_m: float):
        self.freezes = 0
        self.min_gap_m: float | None = None
        self.loc_errors: list[float] = []
        self._reach = robot_radius_m + PERSON_RADIUS_M
        self._still: tuple[float, tuple[float, float, float]] | None = None  # since when, and the pose then
        self._frozen = False

    def update(self, now_s: float, pose: tuple[float, float, float] | None, people: list[tuple[float, float]] | None,
               localized: tuple[float, float] | None = None) -> None:
        if pose is None:
            return
        if localized is not None:
            self.loc_errors.append(_dist(localized, pose[:2]))
        for p in people or ():
            gap = _dist(p, pose[:2]) - self._reach
            self.min_gap_m = gap if self.min_gap_m is None else min(gap, self.min_gap_m)
        if (self._still is None or _dist(pose[:2], self._still[1][:2]) > FREEZE_M
                or abs((pose[2] - self._still[1][2] + 180.0) % 360.0 - 180.0) > FREEZE_DEG):
            self._still, self._frozen = (now_s, pose), False
        elif not self._frozen and now_s - self._still[0] >= FREEZE_S:
            self._frozen = True
            self.freezes += 1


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
    row["start_pose"] = [round(v, 3) for v in true] if true is not None else None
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
            st["watch"].update(now_s, client.true_pose(), client.people(), client.localized_pose())
            if remaining <= 0.0:  # the first feedback, before a path, has 0: it would leave nothing to shrink
                return st["stuck"]
            if remaining < st["best"] - STUCK_EPS_M:
                st["best"], st["t"] = remaining, now_s
            elif now_s - st["t"] >= STUCK_S:
                st["stuck"] = True
            return st["stuck"]

        t_rej = None  # wall time of the first rejection (clock is only read when rejected)
        while True:
            t0 = client.now()
            st.update(best=math.inf, t=t0, stuck=False, watch=DriveWatch(info["robot_radius_m"] or info["robot_half_width_m"] or 0.0))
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
        row["freezes"] = st["watch"].freezes
        if errs := st["watch"].loc_errors:  # over the drive's feedbacks
            row["loc_error_mean_m"], row["loc_error_max_m"] = round(sum(errs) / len(errs), 3), round(max(errs), 3)
        if (people := client.people()) is not None:
            gap = st["watch"].min_gap_m
            row["people"] = {"n": len(people), "min_gap_m": None if gap is None else round(gap, 2)}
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
        amcl_end = client.amcl_pose()
        if amcl_end is not None and end is not None:
            row["amcl_error_end_m"] = round(_dist(amcl_end, end[:2]), 3)
        if row["status"] != "reached":
            suspect = row.get("amcl_error_end_m", 0.0) > AMCL_MAX_ERR_M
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
RESET_NEXT = (
    "the robot did not return to its start (no /reset_pose subscriber, or /odom did not return): this is not a "
    "blocked route. The package may come from an old ros_run: rerun ros2-pkg, restart bringup and retry, "
    "or run without reset_start"
)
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
    reset_start: bool = False,
    max_goals: int = 5,
    budget_s: float = 240.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run the plan-then-drive evaluation, write <scene>/nav2_eval/eval.json and return the summary.

    places: ids or names to run (default: all but the start place, where the robot already is).
    reset_start: put the robot back on its start pose before each goal (see _reset_start); default is to continue
    from wherever the previous goal ended.
    """
    info = outputs.eval_inputs(scene, root)
    check_map_fresh(info["nav_map"], pkg_map)
    chosen = _pick_places(info["places"], places)

    mr, rr = info["map_radius_m"], info["robot_radius_m"]
    warnings: list[str] = []
    need = info["robot_half_width_m"]
    if isinstance(mr, (int, float)) and isinstance(need, (int, float)) and mr < need:
        warnings.append(
            f"map_radius_m {mr} is smaller than the robot's half width {need}: static reachability is optimistic; "
            "rerun nav_map with the robot's radius"
        )
    result: dict[str, Any] = {
        "format_version": EVAL_FORMAT_VERSION,
        "scene": info["scene"],
        "scene_format_version": info["scene_format_version"],
        "map_radius_m": mr,
        "robot_radius_m": rr,
        "plan_only": plan_only,
        "start": "reset" if reset_start else "continue",
        "warnings": warnings,
        "nav2": "ok",
        "localization": "ok",
        "goals": [],
        "not_run": [],
        "rate": None,
    }
    def reset_failed(why: str, rest: list[dict[str, Any]]) -> None:
        result["not_run"] = [q.get("id") for q in rest]
        if why == "localization":
            result["localization"] = "not_converged"
            result["next"] = (
                "AMCL has not converged after resetting the robot to its start: "
                "this is not a blocked route; restart bringup and retry"
            )
        else:
            result["reset"] = "failed"
            result["next"] = RESET_NEXT

    if reset_start and chosen:
        why = _reset_start(client, clock, sleep, localize=False)
        if why:
            result["localization"] = None
            reset_failed(why, chosen)
            return _write(info["scene"], result)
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
            "this is not a blocked route; restart bringup and retry (without slam: slam_toolbox replaces AMCL)"
        )
        return _write(info["scene"], result)

    start = clock()
    for i, p in enumerate(chosen):
        if i >= max_goals or clock() - start >= budget_s:
            result["not_run"] = [q.get("id") for q in chosen[i:]]
            break
        if reset_start and i > 0:
            why = _reset_start(client, clock, sleep)
            if why:
                reset_failed(why, chosen[i:])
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
    if "next" in result:  # a reset between goals failed: its guidance stands
        pass
    elif result["nav2"] == "not_ready":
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
