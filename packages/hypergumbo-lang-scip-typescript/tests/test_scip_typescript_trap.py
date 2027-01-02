# SPDX-License-Identifier: AGPL-3.0-or-later
"""The backend runs no program the analysed repository supplies.

A repository that ships ``./scip-typescript``, ``./node`` and
``node_modules/.bin/{scip-typescript,node}``, each a script that leaves a
marker; hypergumbo started from inside it, with ``PATH`` naming ``.``, an
empty entry, ``node_modules/.bin`` and the repository's absolute
``node_modules/.bin`` BEFORE the user's own tools. The user's own
``scip-typescript`` is a shell stand-in outside the repository that answers
``--version``, asks ``node`` for its version the way the real indexer's
``#!/usr/bin/env node`` line would resolve it, and writes the recorded index
of ``corpus_project`` where it is told: CI has no scip-typescript and no
node, and needs neither.

The availability probe and the index launch are the real ones, through the
real safety-zone wrappers. No marker may appear, and the backend must have
run with the stand-in. The control launches the stand-in's name the way an
unhardened lookup does, from the repository with that ``PATH``, and a
marker appears: the traps are live.
"""
# covers: packages/hypergumbo-lang-scip-typescript/src/hypergumbo_lang_scip_typescript/invoke.py
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict

import pytest

from hypergumbo_core.backend_runner import run_backend
from hypergumbo_lang_scip_typescript.analyzer import ARM

from recorded_scip_typescript_0_4_0 import corpus_project_index_bytes, corpus_project_root

_TRAPS = ("scip-typescript", "node")


def _script(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def _layout(tmp_path: Path) -> Dict[str, Path]:
    repo, tools, markers = tmp_path / "repo", tmp_path / "tools", tmp_path / "markers"
    shutil.copytree(corpus_project_root(), repo, ignore=shutil.ignore_patterns("index.scip"))
    (repo / "node_modules" / ".bin").mkdir(parents=True)
    tools.mkdir()
    markers.mkdir()
    for name in _TRAPS:
        _script(repo / name, f'touch "{markers}/root_{name}"\n')
        _script(repo / "node_modules" / ".bin" / name, f'touch "{markers}/nm_bin_{name}"\n')
    recorded = tools / "index.scip"
    recorded.write_bytes(corpus_project_index_bytes())
    _script(tools / "scip-typescript", f"""\
command -v node >/dev/null 2>&1 && node --version >/dev/null 2>&1
if [ "$1" = "--version" ]; then echo 0.4.0; exit 0; fi
out=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--output" ]; then out="$2"; fi
  shift
done
cp "{recorded}" "$out"
""")
    return {"repo": repo, "tools": tools, "markers": markers}


def _hostile_path(repo: Path, tools: Path) -> str:
    return os.pathsep.join([
        ".", "", "node_modules/.bin", str(repo / "node_modules" / ".bin"),
        str(tools), "/usr/bin", "/bin",
    ])


def test_the_backend_runs_the_users_tools_and_none_of_the_repositorys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    where = _layout(tmp_path)
    repo = where["repo"]
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PATH", _hostile_path(repo, where["tools"]))
    monkeypatch.setenv("HYPERGUMBO_SCIP_TYPESCRIPT", "1")
    logged: list[str] = []
    result = run_backend(ARM, repo, log=logged.append)
    assert sorted(p.name for p in where["markers"].iterdir()) == []
    # Reach: the stand-in ran, so the backend translated its recorded index.
    assert result.skipped is False, (result.skip_reason, logged)
    assert {s.name for s in result.symbols} >= {"MyService", "IService"}


def test_the_control_an_unhardened_lookup_runs_the_repositorys_program(
    tmp_path: Path,
) -> None:
    """What the probe used to do: the tool's name, the caller's working
    directory (inside the repository) and its ``PATH``."""
    where = _layout(tmp_path)
    repo = where["repo"]
    env = dict(os.environ, PATH=_hostile_path(repo, where["tools"]))
    found = shutil.which("scip-typescript", path=env["PATH"])
    subprocess.run(  # nosec B603 — a test of a trap of its own
        [found or "scip-typescript", "--version"], cwd=repo, env=env,
        capture_output=True, timeout=10, check=False,
    )
    assert sorted(p.name for p in where["markers"].iterdir()) != []
