# SPDX-License-Identifier: MPL-2.0
"""``htrac git-hook``: the git hooks' entry point that restores journalled ops.

Each skip branch is pinned against a real repository whose pending op the
worktree has lost and the journal still holds, so "skipped" and "recovered"
are told apart by the op file itself, not by a stub: after a skipped run the
file is still gone, after a recovering run it is back.
"""
from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers import make_test_config
from hypergumbo_tracker import git_hooks, journal
from hypergumbo_tracker.cli import main
from hypergumbo_tracker.store import Store

_INV_FIELDS = {"statement": "s", "root_cause": "rc"}
_VCS = shutil.which("git") or "git"
_LOCAL = "0000 1111 refs/heads/dev\n"
_REMOTE = "0000 1111 refs/remotes/origin/dev\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 - binary resolved via shutil.which
        [_VCS, *args], cwd=repo, check=True, capture_output=True, text=True,
    )


def _dropped_op(tmp_path: Path) -> tuple[Path, Path]:
    """A repo whose one pending op is journalled and gone from the worktree."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    ops_dir = repo / ".agent" / "tracker-workspace" / ".ops"
    ops_dir.mkdir(parents=True)
    item_id = Store(ops_dir, config=make_test_config()).add(
        kind="invariant", fields=_INV_FIELDS, title="Pending",
    )
    ops_file = ops_dir / f".{item_id}.ops"
    ops_file.unlink()
    return repo, ops_file


def _run(
    monkeypatch: pytest.MonkeyPatch, cwd: Path, argv: list[str], stdin: str = "",
) -> int:
    monkeypatch.chdir(cwd)
    return git_hooks.run_hook(argv, stdin=io.StringIO(stdin))


@pytest.fixture()
def dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path]:
    monkeypatch.delenv("GIT_REFLOG_ACTION", raising=False)
    return _dropped_op(tmp_path)


class TestReferenceTransaction:
    def test_committed_local_ref_restores_the_op(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        assert _run(
            monkeypatch, repo, ["reference-transaction", "committed"], _LOCAL,
        ) == 0
        assert ops_file.exists()

    def test_no_refs_on_stdin_still_restores(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        _run(monkeypatch, repo, ["reference-transaction", "committed"], "\n")
        assert ops_file.exists()

    @pytest.mark.parametrize("state", ["prepared", "aborted", ""])
    def test_any_state_but_committed_does_nothing(
        self, state: str, dropped: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        argv = ["reference-transaction", state] if state else ["reference-transaction"]
        assert _run(monkeypatch, repo, argv, _LOCAL) == 0
        assert not ops_file.exists()

    @pytest.mark.parametrize(
        "action", ["merge origin/dev", "pull --ff-only", "rebase (start)"],
    )
    def test_merge_pull_rebase_do_nothing(
        self, action: str, dropped: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        monkeypatch.setenv("GIT_REFLOG_ACTION", action)
        _run(monkeypatch, repo, ["reference-transaction", "committed"], _LOCAL)
        assert not ops_file.exists()

    def test_a_reset_reflog_action_restores(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        monkeypatch.setenv("GIT_REFLOG_ACTION", "reset: moving to HEAD~1")
        _run(monkeypatch, repo, ["reference-transaction", "committed"], _LOCAL)
        assert ops_file.exists()

    def test_only_remote_tracking_refs_is_a_fetch_and_does_nothing(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        _run(
            monkeypatch, repo, ["reference-transaction", "committed"],
            _REMOTE + _REMOTE,
        )
        assert not ops_file.exists()

    def test_a_local_ref_among_remote_ones_restores(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        _run(
            monkeypatch, repo, ["reference-transaction", "committed"],
            _REMOTE + _LOCAL,
        )
        assert ops_file.exists()

    def test_a_held_suppression_lock_does_nothing(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        lock = journal.RecoverSuppressionLock(repo / ".git")
        assert lock.try_acquire()
        try:
            _run(monkeypatch, repo, ["reference-transaction", "committed"], _LOCAL)
        finally:
            lock.release()
        assert not ops_file.exists()

    def test_a_leftover_suppression_file_with_no_holder_restores(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        (repo / ".git" / journal.RECOVER_MARKER_NAME).write_text("pid=1\n")
        _run(monkeypatch, repo, ["reference-transaction", "committed"], _LOCAL)
        assert ops_file.exists()


class TestPostCheckout:
    def test_a_branch_checkout_restores_the_op(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        assert _run(monkeypatch, repo, ["post-checkout", "a", "b", "1"]) == 0
        assert ops_file.exists()

    @pytest.mark.parametrize("args", [["a", "b", "0"], ["a", "b"], []])
    def test_a_file_checkout_does_nothing(
        self, args: list[str], dropped: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        _run(monkeypatch, repo, ["post-checkout", *args])
        assert not ops_file.exists()

    def test_a_held_suppression_lock_does_nothing(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        lock = journal.RecoverSuppressionLock(repo / ".git")
        assert lock.try_acquire()
        try:
            _run(monkeypatch, repo, ["post-checkout", "a", "b", "1"])
        finally:
            lock.release()
        assert not ops_file.exists()


class TestNeverFailsAndPrintsNothing:
    def test_outside_the_top_of_a_working_tree_it_does_nothing(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """git runs a hook at the top of the working tree; anywhere else
        (a bare repository's git directory) there is nothing to restore."""
        repo, ops_file = dropped
        assert _run(monkeypatch, repo / ".agent", ["post-checkout", "a", "b", "1"]) == 0
        assert not ops_file.exists()

    def test_an_unknown_hook_name_does_nothing(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        assert _run(monkeypatch, repo, ["pre-commit"]) == 0
        assert _run(monkeypatch, repo, []) == 0
        assert not ops_file.exists()

    def test_an_error_is_swallowed(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo, _ = dropped

        def _boom(*a: object, **k: object) -> None:
            raise RuntimeError("journal unreadable")

        monkeypatch.setattr(journal, "recover", _boom)
        assert _run(monkeypatch, repo, ["post-checkout", "a", "b", "1"]) == 0
        assert capsys.readouterr() == ("", "")

    def test_an_unloadable_config_is_silent(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The journal-root lookup reports a bad config on stderr for the
        interactive commands; under a hook it says nothing and still restores."""
        repo, ops_file = dropped
        monkeypatch.delenv(journal.JOURNAL_ROOT_ENV)
        monkeypatch.setenv("HOME", str(repo.parent / "home"))
        cfg = repo / ".agent" / "tracker" / "config.yaml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text("statuses: [\n")
        _run(monkeypatch, repo, ["post-checkout", "a", "b", "1"])
        assert capsys.readouterr() == ("", "")

    def test_reads_stdin_from_the_process_by_default(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", io.StringIO(_REMOTE))
        git_hooks.run_hook(["reference-transaction", "committed"])
        assert not ops_file.exists()


class TestCliSubcommand:
    def test_htrac_git_hook_restores_and_exits_zero(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo, ops_file = dropped
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", io.StringIO(_LOCAL))
        with pytest.raises(SystemExit) as exc:
            main(["git-hook", "reference-transaction", "committed"])
        assert exc.value.code == 0
        assert ops_file.exists()
        assert capsys.readouterr() == ("", "")

    def test_post_checkout_arguments_pass_through(
        self, dropped: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, ops_file = dropped
        monkeypatch.chdir(repo)
        with pytest.raises(SystemExit) as exc:
            main(["git-hook", "post-checkout", "0" * 40, "1" * 40, "0"])
        assert exc.value.code == 0
        assert not ops_file.exists()
