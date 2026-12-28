# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/check-formal-model`` accepts a model only when Lean did, and says so
in a stamp.

The script is the one place Lean is run on the model of the sharing package's
invariants; CI has no Lean and trusts the stamp the script writes
(``CHECKED.json``). So what the script refuses is what CI can be fooled by,
and each refusal is tried here with a stand-in ``lake``: a shell script that
answers ``--version``, ``build`` and ``env lean Audit.lean`` with what the
test tells it to. No Lean is needed to run this file.

Tried: no ``lake``; a ``lake`` of another version; a proof left open in the
text; a build that fails; a build that warns; an audit that answers for fewer
theorems than it was asked; a theorem resting on ``sorryAx``; a stamp that is
missing or no longer matches; and the clean case, written and re-read.

The last test runs nothing: it holds the script's own list of the model's
files equal to the list in the committed stamp.
"""
# covers: scripts/check-formal-model

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check-formal-model"

_LAKE = """#!/bin/sh
case "$1" in
  --version) echo "Lake version 5.0.0-src+abc (Lean version ${STUB_LEAN:-4.37.1})" ;;
  build) printf '%s\\n' "${STUB_BUILD:-Build completed successfully (3 jobs).}"
         exit "${STUB_BUILD_RC:-0}" ;;
  env) printf '%s\\n' "$STUB_AUDIT"; exit "${STUB_AUDIT_RC:-0}" ;;
esac
"""

_CLEAN_AUDIT = (
    "'M.first' depends on axioms: [propext,\n Classical.choice,\n Quot.sound]\n"
    "'M.second' does not depend on any axioms")


@pytest.fixture
def model(tmp_path: Path) -> Path:
    root = tmp_path / "formal"
    (root / "M").mkdir(parents=True)
    (root / "lean-toolchain").write_text("leanprover/lean4:v4.37.1\n", encoding="utf-8")
    (root / "lakefile.toml").write_text('name = "M"\n', encoding="utf-8")
    (root / "lake-manifest.json").write_text("{}\n", encoding="utf-8")
    (root / "M" / "Basic.lean").write_text("theorem first : True := trivial\n", encoding="utf-8")
    (root / "Audit.lean").write_text(
        "/- a `sorry` would show here -/\n#print axioms first\n#print axioms second\n",
        encoding="utf-8")
    (root / ".lake").mkdir()
    (root / ".lake" / "Cached.lean").write_text("sorry\n", encoding="utf-8")
    return root


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    path = tmp_path / "bin" / "lake"
    path.parent.mkdir()
    path.write_text(_LAKE, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _run(model: Path, lake: "Path | None", *args: str,
         **stub: str) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin", "STUB_AUDIT": _CLEAN_AUDIT, **stub}
    command = [sys.executable, str(SCRIPT), "--model", str(model), *args]
    if lake is not None:
        command += ["--lake", str(lake)]
    return subprocess.run(command, env=env, capture_output=True, text=True)


# -- which lake ---------------------------------------------------------------------

def test_no_lake_is_exit_two(model: Path) -> None:
    done = _run(model, None)
    assert done.returncode == 2 and "no lake found" in done.stderr


def test_lake_is_taken_from_the_environment_and_from_path(model: Path, lake: Path) -> None:
    command = [sys.executable, str(SCRIPT), "--model", str(model), "--write"]
    by_setting = subprocess.run(
        command, capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "HYPERGUMBO_LAKE": str(lake), "STUB_AUDIT": _CLEAN_AUDIT})
    by_path = subprocess.run(
        command, capture_output=True, text=True,
        env={"PATH": f"{lake.parent}{os.pathsep}/usr/bin:/bin", "STUB_AUDIT": _CLEAN_AUDIT})
    assert by_setting.returncode == 0 and by_path.returncode == 0


def test_another_lean_version_is_exit_two(model: Path, lake: Path) -> None:
    done = _run(model, lake, STUB_LEAN="4.36.0")
    assert done.returncode == 2
    assert "pins Lean 4.37.1" in done.stderr and "4.36.0" in done.stderr
    assert not (model / "CHECKED.json").exists()


def test_a_lake_that_cannot_be_run_is_exit_two(model: Path, tmp_path: Path) -> None:
    done = _run(model, tmp_path / "bin" / "absent")
    assert done.returncode == 2 and "could not be run" in done.stderr


# -- what is refused ----------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "theorem open : False := by sorry\n", "example : 1 = 1 := by native_decide\n",
    "axiom anything : False\n"])
def test_a_proof_left_open_in_the_text_is_refused(model: Path, lake: Path, line: str) -> None:
    (model / "M" / "Basic.lean").write_text(line, encoding="utf-8")
    done = _run(model, lake, "--write")
    assert done.returncode == 1 and "M/Basic.lean says" in done.stderr
    assert not (model / "CHECKED.json").exists()


def test_the_audit_file_may_name_the_word(model: Path, lake: Path) -> None:
    """Its comment says what a ``sorry`` would look like; the build cache is not read."""
    assert _run(model, lake, "--write").returncode == 0


def test_a_failed_build_is_refused(model: Path, lake: Path) -> None:
    done = _run(model, lake, "--write", STUB_BUILD_RC="1", STUB_BUILD="error: build failed")
    assert done.returncode == 1 and "did not pass clean" in done.stderr
    assert "error: build failed" in done.stderr
    assert not (model / "CHECKED.json").exists()


def test_a_build_that_warns_is_refused(model: Path, lake: Path) -> None:
    done = _run(model, lake, "--write",
                STUB_BUILD="warning: M/Basic.lean:3:0: unused variable\nBuild completed")
    assert done.returncode == 1 and "did not pass clean" in done.stderr


def test_an_audit_that_answers_for_fewer_theorems_is_refused(model: Path, lake: Path) -> None:
    done = _run(model, lake, "--write",
                STUB_AUDIT="'M.first' depends on axioms: [propext]")
    assert done.returncode == 1 and "answered for 1 of 2 theorems" in done.stderr


def test_an_audit_that_fails_is_refused(model: Path, lake: Path) -> None:
    done = _run(model, lake, "--write", STUB_AUDIT_RC="1")
    assert done.returncode == 1 and "the audit answered" in done.stderr


def test_an_audit_that_asks_nothing_is_refused(model: Path, lake: Path) -> None:
    (model / "Audit.lean").write_text("import M\n", encoding="utf-8")
    done = _run(model, lake, "--write", STUB_AUDIT="")
    assert done.returncode == 1 and "0 of 0 theorems" in done.stderr


def test_a_theorem_resting_on_an_open_proof_is_refused(model: Path, lake: Path) -> None:
    done = _run(model, lake, "--write", STUB_AUDIT=(
        "'M.first' depends on axioms: [propext, sorryAx]\n"
        "'M.second' does not depend on any axioms"))
    assert done.returncode == 1 and "M.first rests on sorryAx" in done.stderr
    assert not (model / "CHECKED.json").exists()


# -- the stamp ----------------------------------------------------------------------

def test_without_a_stamp_the_plain_run_fails_and_writes_nothing(model: Path, lake: Path) -> None:
    done = _run(model, lake)
    assert done.returncode == 1 and "does not match it" in done.stderr
    assert not (model / "CHECKED.json").exists()


def test_the_stamp_holds_the_version_the_hashes_and_the_axioms(model: Path, lake: Path) -> None:
    done = _run(model, lake, "--write")
    assert done.returncode == 0 and "2 theorems audited" in done.stdout
    stamp = json.loads((model / "CHECKED.json").read_text(encoding="utf-8"))
    assert stamp["lean"] == "4.37.1"
    assert stamp["theorems"] == {
        "first": ["Classical.choice", "Quot.sound", "propext"], "second": []}
    assert sorted(stamp["files"]) == [
        "Audit.lean", "M/Basic.lean", "lake-manifest.json", "lakefile.toml", "lean-toolchain"]
    assert stamp["files"]["M/Basic.lean"] == hashlib.sha256(
        (model / "M" / "Basic.lean").read_bytes()).hexdigest()


def test_a_written_stamp_matches_until_a_file_changes(model: Path, lake: Path) -> None:
    assert _run(model, lake, "--write").returncode == 0
    again = _run(model, lake)
    assert again.returncode == 0 and "CHECKED.json matches" in again.stdout
    (model / "M" / "Basic.lean").write_text(
        "theorem first : True := trivial\n-- a comment\n", encoding="utf-8")
    after = _run(model, lake)
    assert after.returncode == 1 and "does not match it" in after.stderr


def test_writing_twice_gives_the_same_bytes(model: Path, lake: Path) -> None:
    _run(model, lake, "--write")
    first = (model / "CHECKED.json").read_bytes()
    _run(model, lake, "--write")
    assert (model / "CHECKED.json").read_bytes() == first


# -- the committed model ------------------------------------------------------------

def test_the_committed_stamp_lists_the_files_the_script_would_hash(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "dont_write_bytecode", True)  # no cache beside the script
    loader = importlib.machinery.SourceFileLoader("check_formal_model", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    stamp = json.loads((module.MODEL / "CHECKED.json").read_text(encoding="utf-8"))
    assert module.hashes(module.MODEL) == stamp["files"]
    assert module.pinned_version(module.MODEL) == stamp["lean"]
    assert set(module.STANDARD_AXIOMS) == {"propext", "Classical.choice", "Quot.sound"}
