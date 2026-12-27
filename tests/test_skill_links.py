"""The links between the files of the world-gen skill point at files that exist."""
import re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / ".claude" / "skills" / "world-gen"


def test_links_resolve():
    n = 0
    for f in SKILL.glob("*.md"):
        for link in re.findall(r"\]\(([A-Za-z0-9_-]+\.md)(?:#[^)]*)?\)", f.read_text(encoding="utf-8")):
            assert (SKILL / link).exists(), (f.name, link)
            n += 1
    assert n  # the pattern still finds links
