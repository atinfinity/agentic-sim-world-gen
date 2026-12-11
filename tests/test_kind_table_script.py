"""scripts/build_kind_table.py refuses to write a table when the SimReady or the Isaac index is missing or empty (#130)."""

from __future__ import annotations

import gzip
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "src" / "agentic_sim_world_gen" / "data"
SCRIPT = ROOT / "scripts" / "build_kind_table.py"


def _run(tmp_path, *, simready, isaac):
    out = tmp_path / "kinds.json.gz"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
           "AGENTIC_SIM_WORLD_GEN_SIMREADY_INDEX": str(simready), "AGENTIC_SIM_WORLD_GEN_ISAAC_INDEX": str(isaac)}
    r = subprocess.run([sys.executable, str(SCRIPT), "--out", str(out)], capture_output=True, text=True, env=env,
                       cwd=tmp_path)
    return r, out


def _empty(tmp_path):
    p = tmp_path / "empty.jsonl.gz"
    with gzip.open(p, "wt") as f:
        f.write("")
    return p


@pytest.mark.parametrize("bad", ["missing", "empty"])
@pytest.mark.parametrize("which", ["simready", "isaac"])
def test_missing_or_empty_index_writes_no_table(tmp_path, which, bad):
    stub = tmp_path / "nope.jsonl.gz" if bad == "missing" else _empty(tmp_path)
    idx = {"simready": DATA / "simready_central.jsonl.gz", "isaac": DATA / "isaac_6.1.jsonl.gz"}
    idx[which] = stub
    r, out = _run(tmp_path, **idx)
    assert r.returncode == 1, r.stderr
    assert not out.exists()
    assert "table not written" in r.stderr and "Traceback" not in r.stderr
    assert {"simready": "SimReady", "isaac": "Isaac"}[which] in r.stderr



def _first_rows(src, dst, n):
    with gzip.open(src, "rt") as f, gzip.open(dst, "wt") as g:
        for _ in range(n):
            g.write(f.readline())


def test_two_small_indexes_write_the_table_and_exit_0(tmp_path):
    sr, isaac = tmp_path / "sr.jsonl.gz", tmp_path / "isaac.jsonl.gz"
    _first_rows(DATA / "simready_central.jsonl.gz", sr, 2)
    _first_rows(DATA / "isaac_6.1.jsonl.gz", isaac, 2)
    r, out = _run(tmp_path, simready=sr, isaac=isaac)
    assert r.returncode == 0, r.stderr
    assert out.exists() and out.stat().st_size > 0
    assert "2 SimReady + 2 Isaac assets" in r.stdout
