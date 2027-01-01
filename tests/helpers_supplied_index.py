# SPDX-License-Identifier: AGPL-3.0-or-later
"""Surveys of a recorded sample project, for the ``--scip-index`` tests of the five backends.

The claim those tests share: a survey fed an index with ``--scip-index`` has
the nodes and edges of the survey in which the backend ran its indexer and got
the same bytes. :func:`survey` runs the real command in process, and
:func:`graph` is what two surveys are compared by: every node and edge whole,
with the id of the run that emitted it replaced by the run's pass, because run
ids are random. :func:`refuse_launches` makes starting any program but ``git``
an error, which is the proof that a supplied index launches nothing: a
backend's program, its ``--version`` probe and a build all go through
``subprocess.Popen``.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, List

import pytest

from hypergumbo_core import partial_install_warnings
from hypergumbo_core.cli import main


def copy_of(project: Path, to: Path) -> Path:
    """The sample's sources without the index that is kept beside them."""
    shutil.copytree(project, to, ignore=shutil.ignore_patterns("index.scip"))
    return to


def survey(root: Path, *options: str) -> dict[str, Any]:
    """The behavior map of ``hypergumbo survey root options...``."""
    out = root.parent / "map.json"
    assert main(["survey", str(root), "--out", str(out), *options]) == 0
    found: dict[str, Any] = json.loads(out.read_text())
    return found


def graph(behavior_map: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The nodes and the edges, each as one comparable line, sorted."""
    passes = {run["execution_id"]: run["pass"] for run in behavior_map["analysis_runs"]}

    def line(record: dict[str, Any]) -> str:
        text = json.dumps(record, sort_keys=True)
        for run_id, name in passes.items():
            text = text.replace(run_id, name)
        return text

    return (sorted(map(line, behavior_map["nodes"])), sorted(map(line, behavior_map["edges"])))


def supplied_run(behavior_map: dict[str, Any], backend: str) -> dict[str, Any]:
    """The record of the one run of ``backend``."""
    (run,) = [run for run in behavior_map["analysis_runs"] if run["pass"] == backend]
    found: dict[str, Any] = run
    return found


def left_out(run: dict[str, Any]) -> List[str]:
    """The run's warnings about documents of a supplied index it did not use."""
    return [warning for warning in run.get("warnings", []) if "were left out" in warning]


def refuse_launches(monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    """Make starting any program but ``git`` raise, for a run that supplies ``backend``'s index.

    Every survey asks ``rust-analyzer --version`` for the line that tells a Rust
    user about that backend, whatever the repository holds. With another
    backend's index it still does, so the answer is given here instead; with
    rust-analyzer's own index the question must not be asked, and is refused.
    """
    if backend != "rust_analyzer":
        monkeypatch.setattr(
            partial_install_warnings, "is_rust_analyzer_available", lambda **_: False)
    real = subprocess.Popen

    class Refusing(real):  # type: ignore[type-arg,misc]
        def __init__(self, args: Any, *rest: Any, **options: Any) -> None:
            program = Path(args if isinstance(args, str) else args[0]).name
            if program != "git":
                raise AssertionError(f"a program was launched: {args}")
            super().__init__(args, *rest, **options)

    monkeypatch.setattr(subprocess, "Popen", Refusing)
