# SPDX-License-Identifier: AGPL-3.0-or-later
"""Our own scripts say which map they want, so an installed backend changes none of them.

An installed type-checker backend is on by default, and one that runs the
analysed code stops a run that has no terminal. Every script that starts an
analysis therefore turns them off first (``scripts/lib/plain_map.py``, or the
same three variables in a shell script).
"""
# covers: scripts/*
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS / "lib"))
from plain_map import BACKENDS_OFF, plain_map  # noqa: E402

#: A command line that analyses, in Python or shell. ``--input`` reads a map.
_ANALYSES = re.compile(
    r"""["'](?:hypergumbo|hypergumbo_core)["'],\s*["'](?:run|survey|sketch|slice|verify-claims|dead-code-maybe|io-boundaries|symbols)["']"""
    r"""(?!,\s*["']--input)|cli\.run_survey\($|run_all_analyzers\(repo_root"""
    r"""|^[^#`]*(?:-m hypergumbo_core|\bhypergumbo|\$STABLE_HG) (?:run|survey|sketch|slice|verify-claims) (?!-)["$.]""",
    re.M)


def test_it_turns_them_off_where_nobody_has_said() -> None:
    environ = {"HYPERGUMBO_SCIP_PYTHON": "1"}
    plain_map(environ)
    assert environ == {"HYPERGUMBO_SCIP_PYTHON": "1", "HYPERGUMBO_SCIP_JAVA": "0", "HYPERGUMBO_RUST_ANALYZER": "0"}


def _scripts_that_analyse() -> "list[Path]":
    found = []
    for path in sorted(p for p in SCRIPTS.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        text = path.read_text(encoding="utf-8", errors="replace")
        if _ANALYSES.search(text):
            found.append(path)
    return found


def test_the_search_finds_the_scripts_it_is_about() -> None:
    names = {path.name for path in _scripts_that_analyse()}
    assert {"bakeoff-broad", "bakeoff-deep", "generate-architecture", "check-self-claims", "integration-test",
            "typed-self-map", "measure-survey-phase-split.py", "measure-analyzer-scaling.py"} <= names


@pytest.mark.parametrize("path", _scripts_that_analyse(), ids=lambda p: p.name)
def test_every_script_that_analyses_says_which_map(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert ("plain_map()" in text or "run_cli_json" in text or '"--backend", "tree-sitter"' in text
            or all(name in text for name in BACKENDS_OFF)), f"{path.name} takes whatever backends the machine has"
