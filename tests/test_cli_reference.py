"""docs/cli.md and docs/en/cli.md are generated from the parser (scripts/make_cli_reference.py)."""

import argparse
from pathlib import Path

import pytest

from agentic_sim_world_gen.cli import build_parser
from agentic_sim_world_gen.cli_reference import intro_of, render, subcommands

DOCS = Path(__file__).resolve().parents[1] / "docs"
CLI_MDS = [DOCS / "cli.md", DOCS / "en" / "cli.md"]


@pytest.mark.parametrize("path", CLI_MDS, ids=lambda p: str(p.relative_to(DOCS)))
def test_reference_is_up_to_date(path):
    text = path.read_text(encoding="utf-8")
    assert text == render(build_parser(), intro_of(text)), "run scripts/make_cli_reference.py"


def test_both_languages_share_the_body():
    bodies = [p.read_text(encoding="utf-8").split("\n## ", 1)[1] for p in CLI_MDS]
    assert bodies[0] == bodies[1]


@pytest.mark.parametrize("path", CLI_MDS, ids=lambda p: str(p.relative_to(DOCS)))
def test_every_subcommand_has_a_heading(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    names = subcommands(build_parser())
    assert len(names) > 10
    for n in names:
        assert f"## agentic-sim-world-gen {n}" in lines


def test_render_lists_arguments_and_defaults():
    ap = argparse.ArgumentParser(prog="x")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("go", help="run it")
    p.add_argument("name")
    p.add_argument("--n", type=int, default=3, help="how many")
    p.add_argument("--flag", action="store_true", help="on")
    text = render(ap)
    assert "## x go\n\nrun it" in text
    assert "x go name [--n N] [--flag]" in text
    assert "- `--n N` — how many (default: `3`)" in text
    assert "- `--flag` — on" in text
    assert text == render(ap)
