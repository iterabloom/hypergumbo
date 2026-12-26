# SPDX-License-Identifier: AGPL-3.0-or-later
"""The git a social command starts is never one the typed-in directory supplies.

``social pull --from-git`` and the relay start git. Started by its bare name,
git is whatever the inherited ``PATH`` finds first, and a relative entry
(``bin``, ``.``, ``node_modules/.bin``) is looked up from the working
directory: the directory the command is typed in, very often a repository
somebody else wrote. A ``git`` planted there ran in git's place.

The launches are tested by what they start, not by how they are written. A
``git`` that writes a marker is planted in a relative ``PATH`` entry of the
working directory; the control arm starts git by its bare name, as both
launches were written, and must write the marker; the launch under test must
not, and must reach the real git. A last test reads the package's source and
fails for any launch whose program is a name written in the call, so a launch
added later is resolved the same way or that test is red.
"""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from hypergumbo_core import tool_path
from hypergumbo_social import mirrors, zones
from hypergumbo_social.relay.server import RelayStore

_REAL_RUN = subprocess.run
#: Found before any test plants a `git` on PATH.
_REAL_GIT = shutil.which("git")
SRC = Path(__file__).resolve().parents[1] / "src" / "hypergumbo_social"


@pytest.fixture
def planted(tmp_path, monkeypatch):
    """Stand in a directory whose relative ``PATH`` entry ``bin`` holds a ``git``
    that writes a marker; yield the marker."""
    typed_in = tmp_path / "typed_in"
    (typed_in / "bin").mkdir(parents=True)
    marker = tmp_path / "MARKER"
    script = typed_in / "bin" / "git"
    script.write_text(f"#!/bin/sh\necho ran > '{marker}'\nexit 1\n")
    script.chmod(0o755)
    monkeypatch.chdir(typed_in)
    monkeypatch.setenv("PATH", "bin" + os.pathsep + os.environ["PATH"])
    # THE CONTROL: a bare-name launch, as these were written, starts the planted file.
    _REAL_RUN(["git", "--version"], capture_output=True, check=False)
    assert marker.exists(), "the planted git was not reachable: the test proves nothing"
    marker.unlink()
    return marker


def test_pull_does_not_start_a_git_planted_where_the_command_is_typed(planted, tmp_path):
    """A real launch of a subcommand the fetch zone permits: the real git
    answers (a clone of an empty local repository), the planted one never runs."""
    origin = tmp_path / "origin"
    _REAL_RUN([_REAL_GIT, "init", "--quiet", str(origin)], check=True, capture_output=True)
    zones.mirror_git("clone", "--quiet", "--", str(origin), str(tmp_path / "copy"))
    assert (tmp_path / "copy" / ".git").is_dir(), "the real git did not run"
    assert not planted.exists()


def test_the_relay_does_not_start_a_git_found_inside_its_store(tmp_path, monkeypatch):
    """The relay starts git IN its store, so that is where a relative ``PATH``
    entry is looked up: the planted file stands there."""
    store_dir = tmp_path / "store"
    (store_dir / "bin").mkdir(parents=True)
    marker = tmp_path / "MARKER"
    script = store_dir / "bin" / "git"
    script.write_text(f"#!/bin/sh\necho ran > '{marker}'\nexit 1\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", "bin" + os.pathsep + os.environ["PATH"])
    # THE CONTROL: a bare-name launch started in the store runs the planted file.
    _REAL_RUN(["git", "--version"], cwd=store_dir, capture_output=True, check=False)
    assert marker.exists(), "the planted git was not reachable: the test proves nothing"
    marker.unlink()
    store = RelayStore(store_dir)
    assert (store.repo / ".git").is_dir(), "the real git made the store"
    assert not marker.exists()


def test_the_child_gets_a_path_without_relative_entries(planted, monkeypatch):
    seen = {}

    def record(cmd, **kwargs):
        seen.update(cmd=cmd, **kwargs)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(zones.subprocess, "run", record)
    zones.mirror_git("clone", "--", "https://example.invalid/x.git", "somewhere")
    assert os.path.isabs(seen["cmd"][0])
    entries = seen["env"]["PATH"].split(os.pathsep)
    assert entries and all(os.path.isabs(entry) for entry in entries)
    # A launch given no directory of its own starts in no repository.
    assert seen["cwd"] == tool_path.neutral_directory()


def test_a_clone_is_told_where_to_put_the_cache_by_an_absolute_path(tmp_path, monkeypatch):
    """The clone starts elsewhere, so a relative cache root cannot stay relative."""
    seen = []

    def record(*args, cwd=None, timeout=300.0):
        seen.append((args, cwd))
        raise OSError("stop here")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(zones, "mirror_git", record)
    with pytest.raises(OSError, match="stop here"):
        mirrors.sync_mirror("https://example.invalid/x.git", Path("cache"))
    (args, cwd), = seen
    assert args[0] == "clone" and cwd is None
    assert os.path.isabs(args[-1]) and args[-1].startswith(str(tmp_path / "cache"))


def test_no_git_on_the_path_is_one_plain_error(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(OSError, match="git was not found"):
        zones.mirror_git("clone")
    with pytest.raises(OSError, match="git was not found"):
        RelayStore(tmp_path / "store")


def test_a_git_inside_the_declared_repository_is_refused(tmp_path, monkeypatch):
    """With a repository declared (``tool_path.set_analysis_root``), core's rule
    applies as it does to every launch: a program inside it is not started."""
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    marker = tmp_path / "MARKER"
    script = repo / "bin" / "git"
    script.write_text(f"#!/bin/sh\necho ran > '{marker}'\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(repo / "bin"))
    previous = tool_path.set_analysis_root(repo)
    try:
        with pytest.raises(OSError, match="git was not found"):
            zones.mirror_git("clone")
    finally:
        tool_path.restore_analysis_root(previous)
    assert not marker.exists()


def _launches_naming_a_program() -> list[str]:
    """``file:line`` of every ``subprocess`` call in the package whose program
    is a string written in the call."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess" and node.args):
                continue
            first = node.args[0]
            program = first.elts[0] if isinstance(first, (ast.List, ast.Tuple)) and first.elts \
                else first
            if isinstance(program, ast.Constant) and isinstance(program.value, str):
                found.append(f"{path.relative_to(SRC)}:{node.lineno}")
    return found


def test_no_launch_in_the_package_names_its_program_in_the_call():
    assert _launches_naming_a_program() == []


def test_the_scan_sees_a_bare_name_launch(tmp_path, monkeypatch):
    """REACH: the scan above finds the form it forbids."""
    (tmp_path / "bad.py").write_text(
        "import subprocess\nsubprocess.run(['git', 'status'])\nsubprocess.run('ls')\n")
    monkeypatch.setattr("test_social_git_launch.SRC", tmp_path)
    assert _launches_naming_a_program() == ["bad.py:2", "bad.py:3"]
