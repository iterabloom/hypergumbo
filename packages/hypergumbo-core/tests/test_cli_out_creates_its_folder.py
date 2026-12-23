# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--out`` writes where the user said, creating the folder when it is not there.

Four commands did (``survey``, ``sketch``, ``slice``, ``compact``) and three
did not (``jank``, ``split-suggest``, ``backend-agreement``): the same flag
exited 0 on one command and 70 with "internal error ... This is a bug" on
another. Each of the three is run here through ``main``, and a check over the
CLI module's source keeps a new writer from skipping the step: a function
that calls one of the ``user_out`` writers either creates the folder itself
(``user_out_mkdir``) or writes through ``_write_out_file``, which does.
"""
from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import pytest

from hypergumbo_core import cli
from hypergumbo_core.cli import main

from test_backend_agreement import _artifact
from test_jank_joins import _repo_and_map
from test_split_suggest import F, two_features

WRITERS = {"user_out_write", "user_out_open_json_dump", "user_out_open_json_dump_gzip"}


def test_split_suggest_out_into_a_folder_that_is_not_there(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    nodes, edges = two_features()
    survey = tmp_path / "survey.json"
    survey.write_text(json.dumps({"nodes": nodes, "edges": edges}))
    out = tmp_path / "reports" / "today" / "split.txt"
    monkeypatch.chdir(tmp_path)
    assert main(["split-suggest", F, str(tmp_path), "--input", str(survey),
                 "--out", str(out)]) == 0
    assert out.read_text() == capsys.readouterr().out


def test_jank_out_into_a_folder_that_is_not_there(git_repo, tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    _repo_and_map(git_repo)
    out = tmp_path / "reports" / "today" / "jank.json"
    assert main(["jank", str(git_repo.root), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["view"] == "jank"


def test_backend_agreement_out_into_a_folder_that_is_not_there(tmp_path: Path) -> None:
    artifact = tmp_path / "survey.json"
    artifact.write_text(json.dumps(_artifact()))
    out = tmp_path / "reports" / "today" / "agreement.md"
    assert main(["backend-agreement", str(artifact), "--out", str(out)]) == 0
    assert "kind: backend_agreement" in out.read_text()


def _called(fn: ast.AST) -> set[str]:
    return {n.func.id for n in ast.walk(fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}


def test_every_function_that_writes_a_user_named_file_creates_its_folder() -> None:
    tree = ast.parse(inspect.getsource(cli))
    writers = {
        fn.name: _called(fn) for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and _called(fn) & WRITERS
    }
    assert len(writers) >= 5  # the check reaches the functions it is about
    assert "_write_out_file" in writers
    assert sorted(name for name, calls in writers.items() if "user_out_mkdir" not in calls) == []
