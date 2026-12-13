"""`agentic-sim-world-gen --version` prints the package version, which must match pyproject.toml."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from agentic_sim_world_gen import __version__
from agentic_sim_world_gen.cli import main


def test_version_flag_prints_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert capsys.readouterr().out.strip() == f"agentic-sim-world-gen {__version__}"


def test_version_matches_pyproject():
    root = Path(__file__).resolve().parents[1]
    meta = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert re.fullmatch(r"\d+\.\d+\.\d+.*", __version__)
    assert meta["project"]["version"] == __version__
