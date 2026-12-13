# SPDX-License-Identifier: MPL-2.0
"""``htrac setup`` says whether journalled ops are restored automatically.

The package installs no git hooks (owner ruling D4), so a standalone
repository has no automatic recovery: setup says so in a line of its own and
names ``htrac reconcile``, and where the journal is. Hypergumbo's checkout,
whose ``.githooks`` run the tracker's ``recover``, is reported as installed.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from helpers import make_test_config
from hypergumbo_tracker import journal
from hypergumbo_tracker.cli import main
from hypergumbo_tracker.setup import _check_recovery_hooks

_NOT_INSTALLED = (
    "Automatic recovery: not installed; run `htrac reconcile` after "
    "git reset --hard, git checkout, git clean or git stash"
)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    return repo


def test_no_repo_is_skipped() -> None:
    assert _check_recovery_hooks(None, make_test_config()).status == "ok"


def test_without_hooks_says_not_installed_and_where_the_journal_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(journal.JOURNAL_ROOT_ENV)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _repo(tmp_path)
    result = _check_recovery_hooks(repo, make_test_config(state_dir="xdg"))
    assert result.status == "warn"
    assert result.message == _NOT_INSTALLED
    journal_dir = (
        tmp_path / "state" / "hypergumbo-tracker" / "journal"
        / journal._repo_id(repo.resolve())
    )
    assert f"journal at {journal_dir}" in result.details[0]


@pytest.mark.parametrize(
    "where, name, body",
    [
        (".githooks", "reference-transaction", "./scripts/tracker recover >/dev/null"),
        (".githooks", "post-checkout", "htrac recover || true"),
        (".git/hooks", "post-checkout", "exec htrac recover"),
    ],
)
def test_a_hook_running_recover_counts_as_installed(
    where: str, name: str, body: str, tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    if where == ".githooks":
        _git_config(repo, "core.hooksPath", ".githooks")
    hook = repo / where / name
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{body}\n")
    result = _check_recovery_hooks(repo, make_test_config())
    assert result.status == "ok"
    assert result.message == f"Automatic recovery: installed ({where}/{name})"
    assert any("git clean or git stash" in d for d in result.details)


def test_a_hook_that_does_not_recover_does_not_count(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".githooks")
    (repo / ".githooks").mkdir()
    (repo / ".githooks" / "post-checkout").write_text("#!/bin/sh\necho hi\n")
    assert _check_recovery_hooks(repo, make_test_config()).message == _NOT_INSTALLED


def test_setup_prints_the_line_in_a_fresh_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_human_uid: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(repo)
    with pytest.raises(SystemExit):
        main(["setup"])
    lines = capsys.readouterr().out.splitlines()
    assert sum(_NOT_INSTALLED in line for line in lines) == 1


def test_hypergumbo_s_own_hooks_count_as_installed(tmp_path: Path) -> None:
    """The hooks hypergumbo's checkout ships are recognised (copied, not run)."""
    hypergumbo = Path(__file__).resolve().parents[3]
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".githooks")  # as setup check 19b sets it
    (repo / ".githooks").mkdir()
    for name in ("reference-transaction", "post-checkout"):
        (repo / ".githooks" / name).write_text(
            (hypergumbo / ".githooks" / name).read_text()
        )
    result = _check_recovery_hooks(repo, make_test_config())
    assert result.message == (
        "Automatic recovery: installed "
        "(.githooks/reference-transaction, .githooks/post-checkout)"
    )


def _git_config(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "config", *args], check=True)  # noqa: S607


def test_a_hook_outside_core_hookspath_does_not_count(tmp_path: Path) -> None:
    """git runs hooks only from core.hooksPath when it is set: a recover hook
    left in .git/hooks is never run (the review's repro, hooksPath=.husky)."""
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".husky")
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\nhtrac recover\n")
    assert _check_recovery_hooks(repo, make_test_config()).message == _NOT_INSTALLED


def test_a_hook_in_core_hookspath_counts(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".husky")
    (repo / ".husky").mkdir()
    (repo / ".husky" / "post-checkout").write_text("#!/bin/sh\nhtrac recover\n")
    (repo / ".githooks").mkdir()
    (repo / ".githooks" / "reference-transaction").write_text("htrac recover\n")
    result = _check_recovery_hooks(repo, make_test_config())
    assert result.message == "Automatic recovery: installed (.husky/post-checkout)"


def test_githooks_without_hookspath_does_not_count(tmp_path: Path) -> None:
    """``.githooks/`` is only a directory until core.hooksPath names it."""
    repo = _repo(tmp_path)
    (repo / ".githooks").mkdir()
    (repo / ".githooks" / "post-checkout").write_text("htrac recover\n")
    assert _check_recovery_hooks(repo, make_test_config()).message == _NOT_INSTALLED


def test_an_absolute_core_hookspath_is_named_absolute(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    hooks = tmp_path / "shared-hooks"
    hooks.mkdir()
    (hooks / "post-checkout").write_text("#!/bin/sh\nhtrac recover\n")
    _git_config(repo, "core.hooksPath", str(hooks))
    result = _check_recovery_hooks(repo, make_test_config())
    assert result.message == f"Automatic recovery: installed ({hooks}/post-checkout)"


def test_hooks_dir_outside_a_repository_is_git_hooks(tmp_path: Path) -> None:
    from hypergumbo_tracker.setup import _hooks_dir

    plain = tmp_path / "plain"
    plain.mkdir()
    assert _hooks_dir(plain) == plain / ".git" / "hooks"
