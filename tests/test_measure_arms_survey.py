# SPDX-License-Identifier: AGPL-3.0-or-later
"""One real ``measure-arms survey`` of a three-file tree, end to end.

The unit tests of ``scripts/measure-arms`` stand a fake command in for the
analysis; this one runs the real ``python -m hypergumbo_core survey`` with
the script's own flags, through the import probe and the pinned
``PYTHONPATH``, so a flag the CLI no longer takes, a probe that cannot import
the checkout, or a map ``compare`` cannot read fails here. The tree is written
to the test's temporary directory (a tree under a directory named ``tests``
or ``fixtures`` is excluded from analysis).

NEEDS THE INSTALLED PACKAGES (the analysis imports hypergumbo_core), so the
cron's test-agent-infra step ignores this file and test-all-packages runs it;
tests/test_full_suite_agent_infra_ignores.py pins the pair.
"""
# covers: scripts/measure-arms
from __future__ import annotations

import gzip
import importlib.machinery
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "measure-arms"

TREE = {
    "app/main.py": "from app.util import helper\n\n\ndef main():\n    return helper(1)\n",
    "app/util.py": "def helper(x):\n    return twice(x)\n\n\ndef twice(x):\n    return 2 * x\n",
    "app/box.py": "class Box:\n    def open(self):\n        return self.size()\n\n"
                  "    def size(self):\n        return 3\n",
}


def _load():
    loader = importlib.machinery.SourceFileLoader("measure_arms_real", str(SCRIPT))
    spec = importlib.util.spec_from_loader("measure_arms_real", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["measure_arms_real"] = mod
    loader.exec_module(mod)
    return mod


def test_a_real_survey_of_a_small_tree(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ma = _load()
    tree = tmp_path / "proj"
    for rel, text in TREE.items():
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(text)
    trees = tmp_path / "trees.txt"
    trees.write_text(f"proj python {tree}\n")
    arm = tmp_path / "arm"
    # --allow-dirty: the test must not depend on the state of the checkout it runs in.
    # No test gate: the checkout is the real repository's, whose pre-PR run may be the one
    # running this test (tests/test_prepr_gate_lib.py has the gate's cases).
    assert ma.run_survey(trees, arm, allow_dirty=True, min_gb=0, mem_wait_s=0,
                         gate=lambda root, who: None) == 0, \
        (arm / "proj.survey.log").read_text()
    entry = json.loads((arm / ma.MANIFEST).read_text())["trees"]["proj"]
    assert re.fullmatch(r"[0-9a-f]{16}", entry["analyzer_identity"])
    assert entry["commit"] == ma._git(REPO_ROOT, "rev-parse", "HEAD")
    data = json.loads(gzip.decompress((arm / "proj.json.gz").read_bytes()))
    assert {n["path"] for n in data["nodes"] if n.get("kind") == "function"} >= {"app/util.py"}
    # the map is one compare reads: the arm against itself, with resolved calls in it; a
    # comparison of one commit with itself is marked and never counts in `covered`
    assert ma.run_compare(arm, arm) == 0
    (row,) = ma.read_rows(arm / ma.MEASURED)
    assert row["comparison"] == "self"
    assert int(row["calls_before"]) >= 2  # helper -> twice, open -> size at least
    assert (row["gained"], row["lost"], row["repointed"], row["retyped"]) == ("0", "0", "0", "0")
    assert "proj" in capsys.readouterr().out
