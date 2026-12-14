"""ros2/test_fixtures/world_fixture/ is the generated package that ros2/ci.sh builds and launches.
This test renders it again from ros2/agentic_sim_world_gen_ros/test/fixtures/scene_v1 and requires byte equality.

To regenerate after changing the templates (from the repository root):
    uv run python tests/test_ros2_pkg_fixture.py
"""

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCENE = ROOT / "ros2" / "agentic_sim_world_gen_ros" / "test" / "fixtures" / "scene_v1"
FIXTURE = ROOT / "ros2" / "test_fixtures" / "world_fixture"
SCENE_DIR = "/path/to/scenes/world_fixture"  # recorded in launch.py / agentic_sim_world_gen.json; not a real folder


def render() -> dict[str, bytes]:
    from agentic_sim_world_gen import ros2_pkg

    robot = json.loads((SCENE / "ros" / "robot.json").read_text())
    made_from = json.loads((SCENE / "nav" / "nav.json").read_text()).get("made_from")
    return ros2_pkg.render("world_fixture", robot, SCENE_DIR, SCENE / "nav", made_from)


def regenerate() -> None:
    from agentic_sim_world_gen import ros2_pkg

    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    ros2_pkg.write(render(), FIXTURE)


def test_fixture_matches_generator():
    want = render()
    have = {str(p.relative_to(FIXTURE)): p.read_bytes() for p in sorted(FIXTURE.rglob("*")) if p.is_file()}
    hint = "regenerate with: uv run python tests/test_ros2_pkg_fixture.py"
    assert set(have) == set(want), f"files differ: {sorted(set(have) ^ set(want))}; {hint}"
    bad = [k for k in want if have[k] != want[k]]
    assert not bad, f"{bad} differ from the generator; {hint}"


if __name__ == "__main__":
    regenerate()
    print(f"wrote {FIXTURE}", file=sys.stderr)
