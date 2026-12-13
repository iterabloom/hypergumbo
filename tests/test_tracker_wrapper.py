# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``scripts/tracker``: which hypergumbo-tracker the wrapper runs.

The wrapper runs the repository's own ``.venv/bin/hypergumbo-tracker`` when
it exists and the invoking user owns it, so a shell without the venv
activated does not run some other installed copy. A repo venv owned by
another user is NOT run (two-user mode, INV-hivog: the human must not execute
agent-modifiable code by way of this wrapper); the wrapper says so on stderr
and falls back to PATH, as it did before. With no repo venv it runs PATH's
copy, silently.

Each case copies the wrapper into a scratch repository and puts stub
``hypergumbo-tracker`` programs in the venv and on PATH that print which one
ran.
"""
# covers: scripts/tracker
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

WRAPPER = Path(__file__).resolve().parent.parent / "scripts" / "tracker"


def _stub(path: Path, label: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho "{label} $*"\n')
    path.chmod(0o755)


def _repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(WRAPPER, repo / "scripts" / "tracker")
    path_dir = tmp_path / "bin"
    _stub(path_dir / "hypergumbo-tracker", "path")
    return repo, path_dir


def _run(repo: Path, path_dir: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PATH": f"{path_dir}:/usr/bin:/bin"}
    return subprocess.run(["bash", str(repo / "scripts" / "tracker"), "show", "X"],
                          capture_output=True, text=True, env=env, cwd=tmp_cwd(repo))


def tmp_cwd(repo: Path) -> Path:
    # Run from outside the repository: the wrapper finds its venv from its
    # own location, not from the working directory.
    return repo.parent


def test_repo_venv_owned_by_the_user_is_preferred(tmp_path: Path) -> None:
    repo, path_dir = _repo(tmp_path)
    _stub(repo / ".venv" / "bin" / "hypergumbo-tracker", "venv")
    result = _run(repo, path_dir)
    assert result.returncode == 0
    assert result.stdout == "venv show X\n"
    assert result.stderr == ""


def test_no_repo_venv_runs_path_silently(tmp_path: Path) -> None:
    repo, path_dir = _repo(tmp_path)
    result = _run(repo, path_dir)
    assert result.returncode == 0
    assert result.stdout == "path show X\n"
    assert result.stderr == ""


def test_repo_venv_owned_by_another_user_is_not_run(tmp_path: Path) -> None:
    """A venv entry point another user owns falls back to PATH, said on stderr.
    The stand-in for "another user's file" is a symlink to a root-owned
    program, so the case cannot be built when the tests run as root."""
    if os.geteuid() == 0:
        pytest.skip("as root every file is the invoker's own: no other owner to point at")
    target = Path(shutil.which("true") or "/bin/true").resolve()
    assert target.stat().st_uid != os.geteuid()
    repo, path_dir = _repo(tmp_path)
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "hypergumbo-tracker").symlink_to(target)
    result = _run(repo, path_dir)
    assert result.returncode == 0
    assert result.stdout == "path show X\n"
    assert "owned by another user" in result.stderr


def test_the_module_fallback_never_imports_from_the_working_directory(
    tmp_path: Path,
) -> None:
    """With no tracker on PATH the wrapper falls back to ``python3``. Plain
    ``-c``/``-m`` put the working directory first on ``sys.path``, so a
    ``hypergumbo_tracker`` package in the repository it is typed in would
    run in place of the installed one. The fallback runs isolated (``-I``)."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(WRAPPER, repo / "scripts" / "tracker")
    marker = tmp_path / "planted-ran"
    planted = repo / "hypergumbo_tracker"
    planted.mkdir()
    for name in ("__init__.py", "cli.py"):
        (planted / name).write_text(f"open({str(marker)!r}, 'w').close()\n")
    env = {**os.environ, "PATH": "/usr/bin:/bin"}
    env.pop("PYTHONPATH", None)
    subprocess.run(
        ["bash", str(repo / "scripts" / "tracker"), "--help"],
        cwd=repo, env=env, capture_output=True, text=True, check=False,
    )
    assert not marker.exists()
