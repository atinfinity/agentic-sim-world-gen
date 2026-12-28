"""service: tasks in words with known answers, and their score. See agentic_sim_world_gen.lang_tasks for the rules."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from agentic_sim_world_gen import atomic
from agentic_sim_world_gen import service as core

TASKS_DIR = "language_tasks"  # <scene>/language_tasks/tasks.json (for the agent) and answers.json (for the score)
FORMAT_VERSION = 1
RUNS = "nav2_eval/language_runs.json"  # written by agentic_sim_world_gen_ros's nav2_language_eval
SCORE = "nav2_eval/language_score.json"


def _world(scene: str | Path) -> tuple[Any, Path, list[dict[str, Any]]]:
    from agentic_sim_world_gen import lang_tasks
    from agentic_sim_world_gen.service.robot import mapped_robot
    from agentic_sim_world_gen.usd.robot import ROBOTS, camera_lens_pose

    s = core.load(scene)
    d = core._resolved_path(scene).parent
    places, _, robot, body = mapped_robot(d)
    if (cam := robot.get("camera")) and "lens" not in cam:  # a robot.json from before the lens was written
        if robot.get("model") not in ROBOTS:
            raise ValueError("ros/robot.json does not say where the camera is: run add_robot again")
        cam["lens"] = camera_lens_pose(ROBOTS[robot["model"]])
    return lang_tasks.World(s, robot, body), d, places


def _robot_hash(d: Path) -> str:
    """Of ros/robot.json: the start pose, the camera and the footprint decide what can be done, and the score."""
    return hashlib.sha256((d / "ros" / "robot.json").read_bytes()).hexdigest()[:16]


def make_language_tasks(scene: str | Path, seed: int = 0, count: int = 5) -> dict[str, Any]:
    """Tasks such as "Go to the kitchen." and "Find the trash can." with their answers, at most `count` of each kind:
    <scene>/language_tasks/tasks.json (only the words: what the agent under test gets) and answers.json. Needs
    nav_map and add_robot (with a camera for the tasks that need one). Same scene and seed, same tasks."""
    from agentic_sim_world_gen import lang_tasks
    from agentic_sim_world_gen.preview.page import scene_hash

    if count < 1:
        raise ValueError("count: 1 or more")
    world, d, places = _world(scene)
    tasks, skipped = lang_tasks.generate(world, places, seed, count)
    if not tasks:
        raise ValueError("no task can be made from this scene: "
                         + ("; ".join(f"{x['name']}: {x['reason']}" for x in skipped) or "no named zone or object"))
    made, robot = scene_hash(d), _robot_hash(d)
    head = {"format_version": FORMAT_VERSION, "fingerprint": lang_tasks.fingerprint(tasks, made, robot), "robot": robot}
    out = d / TASKS_DIR
    out.mkdir(exist_ok=True)
    words = [{"id": t["id"], "instruction": t["instruction"]} for t in tasks]
    files = {"tasks.json": {**head, "tasks": words},
             "answers.json": {**head, "made_from": made, "seed": seed, "tasks": tasks, "skipped": skipped}}
    for name, data in files.items():
        atomic.write(out / name, json.dumps(data, ensure_ascii=False, indent=1))
    by_kind = {k: sum(t["kind"] == k for t in tasks) for k in lang_tasks.KINDS}
    core._event(scene, f"言葉のタスクを {len(tasks)} 件作成（seed {seed}）：{TASKS_DIR}/tasks.json")
    return {"ok": True, "dir": str(out), "by_kind": by_kind, "tasks": tasks, "skipped": skipped}


def score_language(scene: str | Path, runs: str | Path | None = None) -> dict[str, Any]:
    """Score the runs of the tasks (default: nav2_eval/language_runs.json) against the answers, by kind of task.
    Writes nav2_eval/language_score.json, or <runs>_score.json next to other runs."""
    from agentic_sim_world_gen import lang_tasks
    from agentic_sim_world_gen.preview.page import scene_hash

    d = core._resolved_path(scene).parent
    src = Path(runs) if runs else d / RUNS
    try:
        answers = json.loads((d / TASKS_DIR / "answers.json").read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"no usable answers ({e}): run language-tasks first") from None
    try:
        data = json.loads(src.read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"no usable runs ({e}): run nav2_language_eval first") from None
    if data.get("fingerprint") != answers["fingerprint"]:
        raise ValueError(f"{src} is of other tasks than {TASKS_DIR}/answers.json: run them again")
    if answers["made_from"] != scene_hash(d):
        raise ValueError("the scene changed after its tasks were made: run nav_map and language-tasks again")
    world, _, _ = _world(scene)
    if answers.get("robot") != _robot_hash(d):
        raise ValueError("ros/robot.json changed after the tasks were made: run language-tasks and the agent again")
    rep = {"format_version": FORMAT_VERSION, "fingerprint": answers["fingerprint"], "agent": data.get("agent"),
           **lang_tasks.score(world, answers["tasks"], data["runs"], data.get("tasks"))}
    out = src.with_name(f"{src.stem}_score.json") if runs else d / SCORE
    atomic.write(out, json.dumps(rep, ensure_ascii=False, indent=1))
    return {"ok": True, "file": str(out), **rep}
