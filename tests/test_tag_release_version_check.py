# SPDX-License-Identifier: AGPL-3.0-or-later
"""``tag-release`` compares the version of the packages the release ships, and
of no other.

THE DEFECT THIS PINS. Tagging 12.0.0, step 2 stopped with::

    Error: Package version mismatch in packages/hypergumbo-social/pyproject.toml
      Expected: 12.0.0
      Found:    0.1.0

The step walked every folder under ``packages/`` and skipped the tracker by
name. ``hypergumbo-social`` is built and tested here and is in no release: it
keeps its own version, and the first release prepared after it arrived could
not be tagged. Nothing had been signed or pushed, but the release commit was
already on ``main``.

WHY NO EARLIER CHECK SAW IT. ``test_release_package_lists.py`` holds four
release lists against the packages on disk (``bump-version``,
``release-check``, ``prepare-release``, ``release.yml``). ``tag-release`` was
not one of them, and it is the one script only a person runs, after
everything else has passed.

WHAT IS HELD NOW. The step's block is lifted from the script and run in a
throwaway tree, so the conditions are the script's own:

* a package in the folder that is not in the release is named with its
  version and not compared;
* every package of the release must be there and state the version;
* the list in the script is the lockstep set read from the filesystem, the
  same set the other four lists are held to, so a package added to the
  release reaches this script too.
"""
# covers: scripts/tag-release

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from test_release_package_lists import UNRELEASED, _lockstep

REPO_ROOT = Path(__file__).resolve().parent.parent
TAG_RELEASE = REPO_ROOT / "scripts" / "tag-release"


def _block() -> str:
    text = TAG_RELEASE.read_text(encoding="utf-8")
    start, end = "# >>> lockstep version check", "# <<< lockstep version check"
    assert text.count(start) == 1 and text.count(end) == 1
    return text[text.index(start):text.index(end)]


def _listed() -> "list[str]":
    found = re.search(r"LOCKSTEP_PACKAGES=\(\n(.*?)\n\s*\)", _block(), re.S)
    assert found, "LOCKSTEP_PACKAGES is not written one name to a line"
    return [line.strip().strip('"') for line in found.group(1).splitlines()]


def _tree(tmp_path: Path, versions: "dict[str, str]") -> Path:
    for name, version in versions.items():
        folder = tmp_path / "packages" / name
        folder.mkdir(parents=True)
        (folder / "pyproject.toml").write_text(
            f'[project]\nname = "{name}"\nversion = "{version}"\n', encoding="utf-8")
    return tmp_path


def _run(tree: Path, version: str = "9.9.9") -> subprocess.CompletedProcess:
    harness = "\n".join([
        "set -euo pipefail", "RED=''; GREEN=''; YELLOW=''; NC=''",
        f"VERSION='{version}'", _block(), "exit 0"])
    return subprocess.run(["bash", "-c", harness], cwd=tree, capture_output=True, text=True)


def _release(version: str = "9.9.9") -> "dict[str, str]":
    return {name: version for name in _listed()}


def test_a_package_that_is_in_no_release_is_named_and_not_compared(tmp_path: Path) -> None:
    """The 12.0.0 case: the sharing package at its own 0.1.0."""
    tree = _tree(tmp_path, {**_release(), "hypergumbo-social": "0.1.0",
                            "hypergumbo-tracker": "0.13.0"})
    done = _run(tree)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"All {len(_listed())} packages of the release state 9.9.9" in done.stdout
    assert "hypergumbo-social 0.1.0" in done.stdout
    assert "hypergumbo-tracker 0.13.0" in done.stdout
    assert "mismatch" not in done.stdout


def test_a_package_of_the_release_at_another_version_stops_the_tag(tmp_path: Path) -> None:
    versions = _release()
    versions["hypergumbo-lang-common"] = "9.9.8"
    done = _run(_tree(tmp_path, versions))
    assert done.returncode == 1
    assert "Package version mismatch in packages/hypergumbo-lang-common/pyproject.toml" in done.stdout
    assert "Expected: 9.9.9" in done.stdout and "Found:    9.9.8" in done.stdout


def test_a_package_of_the_release_that_is_missing_stops_the_tag(tmp_path: Path) -> None:
    versions = _release()
    del versions["hypergumbo-lang-scip-go"]
    done = _run(_tree(tmp_path, versions))
    assert done.returncode == 1
    assert "packages/hypergumbo-lang-scip-go/pyproject.toml is missing" in done.stdout


def test_the_list_is_the_lockstep_set_on_disk() -> None:
    """The set the other release lists are held to: every package under
    ``packages/`` but the tracker and those no release ships yet."""
    assert sorted(_listed()) == sorted(_lockstep())
    assert len(_listed()) == len(set(_listed()))


def test_the_script_names_no_package_that_is_not_released() -> None:
    text = TAG_RELEASE.read_text(encoding="utf-8")
    for name in UNRELEASED:
        assert name not in text, f"tag-release names {name}: wire every release list or none"


def test_the_live_tree_passes_at_core_s_version() -> None:
    """The check as the owner will run it: this repository, core's own version."""
    core = re.search(r'^version\s*=\s*"([^"]+)"', (
        REPO_ROOT / "packages" / "hypergumbo-core" / "pyproject.toml").read_text(
        encoding="utf-8"), re.M).group(1)
    done = _run(REPO_ROOT, core)
    assert done.returncode == 0, done.stdout + done.stderr
    for name in UNRELEASED:
        assert name in done.stdout
