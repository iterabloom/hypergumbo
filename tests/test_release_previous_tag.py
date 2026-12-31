# SPDX-License-Identifier: AGPL-3.0-or-later
"""Behavioral test: the release scripts find the previous release by version.

Release tags are made on ``main``, after ``dev`` is merged into it, and
``prepare-release`` and ``bump-version`` run on ``dev``. A tag on a merge
commit of ``main`` is never an ancestor of ``dev``, so ``git describe`` on
``dev`` finds only the last tag that was (here v6.1.0): the CHANGELOG link
definition then compared v6.1.0 with the new release, and bump-version's
tracker warning diffed against v6.1.0.

``scripts/lib/release-tags.sh`` answers by version instead of by ancestry:
the highest ``vX.Y.Z`` tag below the release being made. These tests build
a repository laid out like this one (the newer tags on a branch that is not
checked out) and run the helper, the two scripts' call sites, and
bump-version itself against it.
"""

# covers: scripts/lib/release-tags.sh, scripts/bump-version, scripts/prepare-release

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "lib" / "release-tags.sh"
PREPARE_RELEASE = REPO_ROOT / "scripts" / "prepare-release"
BUMP_VERSION = REPO_ROOT / "scripts" / "bump-version"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
        env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
             "HOME": str(repo), "PATH": "/usr/bin:/bin"},
    ).stdout.strip()


def _commit(repo: Path, name: str) -> None:
    (repo / name).write_text(name)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)


def _split_repo(tmp_path: Path) -> Path:
    """dev holds v6.1.0; v9.2.0, v10.0.0 and v11.0.0 sit on main only.

    Also present: a pre-release tag and a tag that is not a release, which
    must never be answered.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    _commit(repo, "a")
    _git(repo, "tag", "v6.1.0")
    _git(repo, "checkout", "-q", "-b", "main")
    for tag in ("v9.2.0", "v10.0.0", "v11.0.0", "v12.0.0-rc1"):
        _commit(repo, tag)
        _git(repo, "tag", tag)
    _git(repo, "tag", "vnext")
    _git(repo, "checkout", "-q", "dev")
    _commit(repo, "b")
    assert _git(repo, "describe", "--tags", "--abbrev=0", "--match", "v*") == "v6.1.0"
    return repo


def _previous(repo: Path, version: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f'source "{LIB}"; previous_release_tag "$1"', "_", version],
        cwd=repo, capture_output=True, text=True,
    )


def test_the_highest_release_below_the_version_is_found_off_the_branch(tmp_path: Path) -> None:
    repo = _split_repo(tmp_path)
    assert _previous(repo, "11.1.0").stdout.strip() == "v11.0.0"


def test_the_version_being_released_is_not_its_own_previous(tmp_path: Path) -> None:
    repo = _split_repo(tmp_path)
    assert _previous(repo, "11.0.0").stdout.strip() == "v10.0.0"


def test_versions_compare_as_numbers_not_text(tmp_path: Path) -> None:
    repo = _split_repo(tmp_path)
    # "10.0.0" sorts before "9.2.0" as text.
    assert _previous(repo, "10.0.1").stdout.strip() == "v10.0.0"
    assert _previous(repo, "10.0.0").stdout.strip() == "v9.2.0"


def test_pre_release_and_non_release_tags_are_never_answered(tmp_path: Path) -> None:
    repo = _split_repo(tmp_path)
    assert _previous(repo, "13.0.0").stdout.strip() == "v11.0.0"


def test_no_release_below_the_version_answers_nothing(tmp_path: Path) -> None:
    repo = _split_repo(tmp_path)
    result = _previous(repo, "1.0.0")
    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_neither_script_takes_the_previous_tag_from_git_describe() -> None:
    for script in (PREPARE_RELEASE, BUMP_VERSION):
        text = script.read_text(encoding="utf-8")
        assert "git describe" not in text, script.name
        assert "lib/release-tags.sh" in text, script.name
        assert "previous_release_tag" in text, script.name


def test_prepare_release_link_names_the_previous_release(tmp_path: Path) -> None:
    """The shipped PREV_TAG line, run verbatim in the split repository."""
    repo = _split_repo(tmp_path)
    line = next(
        ln for ln in PREPARE_RELEASE.read_text(encoding="utf-8").splitlines()
        if ln.strip().startswith('PREV_TAG="${PREV_TAG:-')
    )
    result = subprocess.run(
        ["bash", "-c", f'source "{LIB}"; VERSION=11.1.0; {line}\necho "$PREV_TAG"'],
        cwd=repo, capture_output=True, text=True,
    )
    assert result.stdout.strip() == "v11.0.0", result.stderr


def test_bump_version_warns_against_the_previous_release(tmp_path: Path) -> None:
    """bump-version without --tracker names the release the tracker changed since."""
    repo = _split_repo(tmp_path)
    (repo / "scripts" / "lib").mkdir(parents=True)
    shutil.copy2(BUMP_VERSION, repo / "scripts")
    shutil.copy2(LIB, repo / "scripts" / "lib")
    tracker = repo / "packages" / "hypergumbo-tracker"
    (tracker / "src").mkdir(parents=True)
    (tracker / "pyproject.toml").write_text('[project]\nname = "hypergumbo-tracker"\nversion = "0.13.0"\n')
    core = repo / "packages" / "hypergumbo-core"
    core.mkdir(parents=True)
    (core / "pyproject.toml").write_text('[project]\nname = "hypergumbo-core"\nversion = "11.0.0"\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "scripts and tracker manifest")
    (tracker / "src" / "m.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "tracker change")

    result = subprocess.run(
        [str(repo / "scripts" / "bump-version"), "11.1.0"],
        input="n\n", capture_output=True, text=True, cwd=repo, timeout=60,
    )
    out = result.stdout + result.stderr
    assert "hypergumbo-tracker source changed since v11.0.0" in out, out
