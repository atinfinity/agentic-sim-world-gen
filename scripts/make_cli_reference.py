"""Write docs/cli.md and docs/en/cli.md: every subcommand with its arguments, from the parser in agentic_sim_world_gen.cli.

Run this after changing a subcommand's arguments or help:
    python scripts/make_cli_reference.py
The body is the same in both files; only the paragraph under the title is per language, and it is kept
from the existing file. tests/test_cli_reference.py fails while a file is out of date.
"""

from pathlib import Path

from agentic_sim_world_gen.cli import build_parser
from agentic_sim_world_gen.cli_reference import intro_of, render

DOCS = Path(__file__).resolve().parents[1] / "docs"
OUTS = [DOCS / "cli.md", DOCS / "en" / "cli.md"]

if __name__ == "__main__":
    for out in OUTS:
        intro = intro_of(out.read_text(encoding="utf-8")) if out.exists() else None
        out.write_text(render(build_parser(), *([intro] if intro else [])), encoding="utf-8")
        print(out, out.stat().st_size)
