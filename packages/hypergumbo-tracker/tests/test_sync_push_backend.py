# SPDX-License-Identifier: MPL-2.0
"""``htrac sync`` through a remote that tests and merges what is pushed to it.

Such a remote is no forge: it has no pull requests and no API. A pushed branch
is judged there and, when it passes, the remote itself moves its base branch
to the branch's tip. What it found is left at ``refs/results/heads/<branch>``,
a commit holding ``result.json`` (``state``, ``tip``, ``detail``).

Every test here runs the real ``preflight_check`` and ``do_sync`` on real
repositories: a bare one for the remote, a clone for the checkout, and a
thread standing in for the remote's worker, which answers each pushed tip
with the next word of a plan (:class:`Home`).
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from helpers import make_test_config, make_test_config_dict
from hypergumbo_tracker import cli, git_hooks, journal, sync
from hypergumbo_tracker.setup import _check_sync_prerequisites, _recovery_hook_script
from hypergumbo_tracker.store import Store

OPS = ".agent/tracker/.ops"
WORKSPACE_OPS = ".agent/tracker-workspace/.ops"
TOKENS = ("HG_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", "FORGEJO_TOKEN", "FORGEJO_USER")


def _git(repo: Path, *args: str, stdin: str | None = None, check: bool = True) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=check, capture_output=True, text=True, input=stdin,
    )
    return done.stdout.strip()


class Home:
    """The remote, and a stand-in for the worker that judges what is pushed to it."""

    def __init__(self, tmp_path: Path) -> None:
        self.bare = tmp_path / "home.git"
        # Shared, as a repository several accounts push to is made. git then sets
        # receive.denyNonFastForwards on it: no branch there can be replaced by a
        # push, forced or leased.
        _git(tmp_path, "init", "-q", "--bare", "--shared=group", "-b", "dev", str(self.bare))
        assert _git(self.bare, "config", "--get", "receive.denyNonFastForwards") == "true"
        self.scratch = tmp_path / "scratch"
        self.scratch.mkdir()
        _git(self.scratch, "init", "-q", "-b", "dev")
        _git(self.scratch, "config", "user.email", "o@example.invalid")
        _git(self.scratch, "config", "user.name", "Other")
        _git(self.scratch, "remote", "add", "origin", str(self.bare))
        (self.scratch / "README").write_text("x\n")
        _git(self.scratch, "add", "README")
        _git(self.scratch, "commit", "-qm", "base")
        _git(self.scratch, "push", "-q", "origin", "dev")
        self.judged: dict[str, str] = {}
        self.words: list[str] = []

    def keeps_results(self) -> None:
        """Mark the remote as one that judges pushes: it has the worker's notes."""
        _git(self.bare, "update-ref", "refs/notes/ci", self.ref("refs/heads/dev"))

    def ref(self, name: str) -> str:
        return _git(self.bare, "rev-parse", "--verify", "--quiet", name, check=False)

    def sync_branches(self) -> dict[str, str]:
        out = _git(self.bare, "for-each-ref", "--format=%(refname:short) %(objectname)",
                   "refs/heads/tracker-sync/")
        return dict(line.split() for line in out.splitlines())

    def show(self, spec: str) -> str:
        return _git(self.bare, "show", spec)

    def leave(self, branch: str, state: str, tip: str, detail: str = "") -> None:
        """Leave a result as the worker does: a commit holding result.json and log.txt."""
        result = _git(self.bare, "hash-object", "-w", "--stdin",
                      stdin=json.dumps({"state": state, "tip": tip, "detail": detail}))
        log = _git(self.bare, "hash-object", "-w", "--stdin", stdin="the run's log\n")
        tree = _git(self.bare, "mktree",
                    stdin=f"100644 blob {log}\tlog.txt\n100644 blob {result}\tresult.json\n")
        commit = _git(self.bare, "-c", "user.name=worker", "-c", "user.email=w@example.invalid",
                      "commit-tree", tree, "-m", f"{state} {time.monotonic_ns()}")
        _git(self.bare, "update-ref", f"refs/results/heads/{branch}", commit)

    def another_merge(self, files: dict[str, str]) -> str:
        """Somebody else's change reaches the remote's dev."""
        _git(self.scratch, "pull", "-q", "origin", "dev")
        for name, text in files.items():
            path = self.scratch / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            _git(self.scratch, "add", "-f", name)
        _git(self.scratch, "commit", "-qm", "another merge")
        _git(self.scratch, "push", "-q", "origin", "dev")
        return self.ref("refs/heads/dev")

    def _judge(self, branch: str, tip: str, word: str) -> None:
        dev = self.ref("refs/heads/dev")
        if word == "move-during":
            # The trunk moved while the run was under way: the worker finds out at
            # the end, and has another word for it.
            self.another_merge({f"docs/{len(self.words)}.md": "theirs\n"})
            self.leave(branch, "stale-after-run", tip, "the trunk moved during the run")
            return
        if word == "move":
            self.another_merge({f"docs/{len(self.words)}.md": "theirs\n"})
            word, dev = "merge", self.ref("refs/heads/dev")
        if word == "merge":
            behind = subprocess.run(
                ["git", "-C", str(self.bare), "merge-base", "--is-ancestor", dev, tip],  # noqa: S607
                check=False).returncode != 0
            if behind:
                self.leave(branch, "stale", tip, "the trunk moved")
            elif _git(self.bare, "rev-parse", f"{tip}^{{tree}}") == _git(self.bare, "rev-parse", f"{dev}^{{tree}}"):
                self.leave(branch, "no-changes", tip, "it changes no file")
            else:
                _git(self.bare, "update-ref", "refs/heads/dev", tip, dev)
                self.leave(branch, "merged", tip)
        elif word != "silent":
            self.leave(branch, word, tip, f"the {word} sentence")

    @contextmanager
    def worker(self, *plan: str) -> Iterator[None]:
        """Answer each pushed tip with the next word of ``plan`` (then ``merge``):
        ``merge``, ``move`` (the trunk moves first, so the answer is stale),
        ``move-during`` (it moves during the run), ``silent``, or a state to leave
        as it is."""
        words = list(plan)
        stop = threading.Event()
        errors: list[BaseException] = []

        def work() -> None:
            try:
                while not stop.is_set():
                    for branch, tip in self.sync_branches().items():
                        if self.judged.get(branch) != tip:
                            word = words.pop(0) if words else "merge"
                            self.words.append(word)
                            self.judged[branch] = tip
                            self._judge(branch, tip, word)
                    time.sleep(0.02)
            except BaseException as error:  # shown by the test's own thread
                errors.append(error)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=30)
        assert errors == [], errors


@pytest.fixture()
def home(tmp_path: Path) -> Home:
    remote = Home(tmp_path)
    remote.keeps_results()
    return remote


@pytest.fixture()
def repo(tmp_path: Path, home: Home, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout on ``dev`` whose ``origin`` is ``home``, with one op-log to sync
    and no forge token anywhere."""
    for name in TOKENS:
        monkeypatch.delenv(name, raising=False)
    checkout = tmp_path / "repo"
    _git(tmp_path, "clone", "-q", str(home.bare), str(checkout))
    _git(checkout, "config", "user.email", "a@example.invalid")
    _git(checkout, "config", "user.name", "Agent")
    tracker = checkout / ".agent" / "tracker"
    tracker.mkdir(parents=True)
    (tracker / "config.yaml").write_text(
        yaml.dump(make_test_config_dict(sync={"remote": "origin", "branch": "dev"})))
    write_ops(checkout, ".WI-a.ops", "one\ntwo\n")
    (checkout / WORKSPACE_OPS).mkdir(parents=True)
    (checkout / WORKSPACE_OPS / ".WI-w.ops").write_text("mine\n")
    return checkout


def write_ops(checkout: Path, name: str, text: str) -> None:
    ops = checkout / OPS
    ops.mkdir(parents=True, exist_ok=True)
    (ops / name).write_text(text)


def preflight(checkout: Path) -> sync.PreflightResult:
    with patch.object(sync, "validate_all") as validate:
        validate.return_value.ok = True
        return sync.preflight_check(checkout)


def run_sync(checkout: Path, timeout: float = 20) -> sync.SyncResult:
    pre = preflight(checkout)
    assert pre.ok, pre.error
    return sync.do_sync(checkout, pre, ci_poll_interval=0.05, ci_timeout=timeout)


# ── which remote is one ─────────────────────────────────────────────────────

class TestWhichRemoteIsOne:
    def test_a_remote_that_is_no_forge_and_keeps_results_needs_no_token(self, repo: Path) -> None:
        pre = preflight(repo)
        assert pre.ok, pre.error
        assert pre.backend == "push" and pre.push_remote == "origin"
        assert pre.api_base == "" and pre.forgejo_token == ""

    def test_a_result_ref_marks_it_as_well_as_the_notes(self, repo: Path, home: Home) -> None:
        _git(home.bare, "update-ref", "-d", "refs/notes/ci")
        home.leave("some/branch", "merged", home.ref("refs/heads/dev"))
        assert preflight(repo).backend == "push"

    def test_a_remote_that_is_no_forge_and_keeps_none_is_refused_as_before(
            self, repo: Path, home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
        """A plain bare repository judges nothing: a branch pushed there would wait
        for a word that never comes, and stay there."""
        _git(home.bare, "update-ref", "-d", "refs/notes/ci")
        without = preflight(repo)
        assert not without.ok and without.error == sync.no_forge_token_message(
            sync.github_token_names(repo))
        monkeypatch.setenv("HG_GITHUB_TOKEN", "t")
        with_token = preflight(repo)
        assert not with_token.ok
        assert "could not parse a forge API URL from remote 'origin'" in with_token.error
        assert "refs/results" in with_token.error, "and it says what would have marked it"
        assert home.sync_branches() == {}

    def test_a_forge_is_asked_nothing_of_the_kind(
            self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HG_GITHUB_TOKEN", "t")
        _git(repo, "remote", "set-url", "origin", "https://github.com/someone/project.git")
        asked: list[tuple[str, ...]] = []
        real = sync._git

        def recording(root: Path, *args: str, **kw: Any) -> Any:
            asked.append(args)
            return real(root, *args, **kw)

        with patch.object(sync, "_git", side_effect=recording):
            pre = preflight(repo)
        assert pre.ok and pre.backend == "github"
        assert not [call for call in asked if "ls-remote" in call]

    def test_a_remote_that_does_not_answer_is_not_one(
            self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HG_GITHUB_TOKEN", "t")
        _git(repo, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))
        pre = preflight(repo)
        assert not pre.ok and "could not parse a forge API URL" in pre.error

    def test_setup_asks_for_no_token_there(self, repo: Path) -> None:
        checked = _check_sync_prerequisites(repo / ".agent", repo, make_test_config(
            sync_remote="origin", sync_branch="dev"))
        said = checked.message + "".join(checked.details)
        assert "token" not in said and "Could not parse" not in said, said

    def test_setup_still_names_a_remote_that_is_neither(self, repo: Path, home: Home) -> None:
        _git(home.bare, "update-ref", "-d", "refs/notes/ci")
        checked = _check_sync_prerequisites(repo / ".agent", repo, make_test_config(
            sync_remote="origin", sync_branch="dev"))
        said = checked.message + "".join(checked.details)
        assert "Could not parse a forge API URL from remote 'origin'" in said


# ── the sync itself ─────────────────────────────────────────────────────────

class TestTheRemoteMergesIt:
    def test_the_ops_reach_the_remote_s_base_and_the_checkout_follows(
            self, repo: Path, home: Home) -> None:
        before = home.ref("refs/heads/dev")
        with home.worker():
            result = run_sync(repo)
        assert result.success and result.exit_code == 0, result.error
        merged = home.ref("refs/heads/dev")
        assert merged != before and result.merged_sha == merged
        assert result.pr_number == 0 and result.pr_url == "" and result.files_synced == 2
        assert home.show(f"refs/heads/dev:{OPS}/.WI-a.ops") == "one\ntwo"
        assert home.show(f"refs/heads/dev:{WORKSPACE_OPS}/.WI-w.ops") == "mine"
        # The commit is the base's child, holding tracker data alone, signed off.
        assert _git(home.bare, "rev-parse", f"{merged}^") == before
        assert _git(home.bare, "diff", "--name-only", before, merged).split() == [
            f"{WORKSPACE_OPS}/.WI-w.ops", f"{OPS}/.WI-a.ops"]
        assert "Signed-off-by: Agent <a@example.invalid>" in home.show(f"{merged}")
        # The checkout: still on dev, now at the merged commit, nothing left to sync.
        assert _git(repo, "branch", "--show-current") == "dev"
        assert _git(repo, "rev-parse", "HEAD") == merged
        assert sync.pending_sync_lines(repo) == 0
        assert _git(repo, "status", "--porcelain", "--", OPS) == ""

    def test_nothing_of_the_sync_is_left_behind(self, repo: Path, home: Home) -> None:
        with home.worker():
            assert run_sync(repo).success
        assert home.sync_branches() == {}, "the pushed branch is removed once merged"
        assert _git(repo, "for-each-ref", "refs/heads/tracker-sync/",
                    "refs/tracker-sync-result/") == ""
        assert not (repo / ".git" / "tmp-sync-index").exists()
        assert not sync.check_sync_gate_held(repo / ".git" / "TRACKER_SYNC_PENDING")[0]

    def test_no_credential_is_offered_and_no_forge_is_asked(
            self, repo: Path, home: Home) -> None:
        asked: list[tuple[str, ...]] = []
        real = sync._git

        def recording(root: Path, *args: str, **kw: Any) -> Any:
            asked.append(args)
            return real(root, *args, **kw)

        with home.worker(), patch.object(sync, "_git", side_effect=recording), \
                patch.object(sync, "_api_call") as api:
            assert run_sync(repo).success
        assert not api.called
        assert not [call for call in asked if any("credential.helper" in arg for arg in call)]

    def test_from_a_feature_branch_the_checkout_is_not_moved(self, repo: Path, home: Home) -> None:
        _git(repo, "checkout", "-q", "-b", "someone/feat/work")
        (repo / "work.txt").write_text("in progress\n")
        with home.worker():
            result = run_sync(repo)
        assert result.success, result.error
        assert _git(repo, "branch", "--show-current") == "someone/feat/work"
        assert (repo / "work.txt").read_text() == "in progress\n"
        assert home.show(f"refs/heads/dev:{OPS}/.WI-a.ops") == "one\ntwo"
        assert _git(home.bare, "diff", "--name-only", "refs/heads/dev~1", "refs/heads/dev").split() == [
            f"{WORKSPACE_OPS}/.WI-w.ops", f"{OPS}/.WI-a.ops"], "none of the feature branch went with it"

    def test_ops_the_remote_already_holds_are_a_sync_done_with_no_push(
            self, repo: Path, home: Home) -> None:
        """An earlier sync timed out and merged later: the ops are in the remote's
        base and still look pending here."""
        home.another_merge({f"{OPS}/.WI-a.ops": "one\ntwo\n", f"{WORKSPACE_OPS}/.WI-w.ops": "mine\n"})
        dev = home.ref("refs/heads/dev")
        result = run_sync(repo)
        assert result.success, result.error
        assert result.merged_sha == dev and home.sync_branches() == {}
        assert _git(repo, "rev-parse", "HEAD") == dev
        assert sync.pending_sync_lines(repo) == 0

    def test_ops_that_reach_the_base_while_the_sync_is_under_way_end_it_the_same(
            self, repo: Path, home: Home) -> None:
        """The remote's base comes to hold these very ops after the commit was built.
        The remote answers "stale"; built again on the new base the commit adds
        nothing, and the sync is done with nothing left at the remote."""
        real = sync._merge_by_push
        raced: list[str] = []

        def the_base_takes_the_ops_first(*args: Any, **kw: Any) -> Any:
            raced.append(home.another_merge(
                {f"{OPS}/.WI-a.ops": "one\ntwo\n", f"{WORKSPACE_OPS}/.WI-w.ops": "mine\n"}))
            return real(*args, **kw)

        with home.worker(), patch.object(sync, "_merge_by_push",
                                          side_effect=the_base_takes_the_ops_first):
            result = run_sync(repo)
        assert result.success, result.error
        assert home.words == ["merge"] and result.merged_sha == raced[0]
        assert home.ref("refs/heads/dev") == raced[0] and home.sync_branches() == {}
        assert sync.pending_sync_lines(repo) == 0


class TestTheBaseMovedAtTheRemote:
    def test_the_commit_is_built_again_on_the_new_base_and_merged(
            self, repo: Path, home: Home) -> None:
        with home.worker("move"):
            result = run_sync(repo)
        assert result.success, result.error
        assert home.words == ["move", "merge"]
        dev = home.ref("refs/heads/dev")
        assert result.merged_sha == dev
        assert home.show(f"refs/heads/dev:{OPS}/.WI-a.ops") == "one\ntwo"
        assert home.show("refs/heads/dev:docs/1.md") == "theirs"
        assert _git(repo, "rev-parse", "HEAD") == dev

    def test_a_base_that_moved_during_the_remote_s_run_is_followed_the_same_way(
            self, repo: Path, home: Home) -> None:
        with home.worker("move-during"):
            result = run_sync(repo)
        assert result.success, result.error
        assert home.words == ["move-during", "merge"] and result.merged_sha == home.ref("refs/heads/dev")
        assert home.show("refs/heads/dev:docs/1.md") == "theirs"

    def test_op_logs_the_other_merge_added_are_kept(self, repo: Path, home: Home) -> None:
        """The new base holds an op-log this checkout has never seen. Staging is
        additive: the commit built on the new base keeps it."""
        real = home._judge
        moved: list[bool] = []

        def other_ops_first(branch: str, tip: str, word: str) -> None:
            if not moved:
                moved.append(True)
                home.another_merge({f"{OPS}/.WI-b.ops": "theirs\n"})
            real(branch, tip, word)

        with patch.object(home, "_judge", side_effect=other_ops_first), home.worker():
            result = run_sync(repo)
        assert result.success, result.error
        assert home.show(f"refs/heads/dev:{OPS}/.WI-a.ops") == "one\ntwo"
        assert home.show(f"refs/heads/dev:{OPS}/.WI-b.ops") == "theirs"

    def test_the_word_about_the_tip_before_the_rebuild_is_not_taken_for_the_new_one(
            self, repo: Path, home: Home) -> None:
        """After the second push the result ref still says "stale", about the first
        commit, until the worker gets to the second."""
        with home.worker("move", "silent"):
            result = run_sync(repo, timeout=2)
        assert not result.success and result.exit_code == 2, "stale was not read twice"
        assert home.words == ["move", "silent"]

    def test_a_base_that_never_stops_moving_ends_the_sync(self, repo: Path, home: Home) -> None:
        with home.worker(*["move"] * 20):
            result = run_sync(repo)
        assert not result.success and result.exit_code == 1
        assert "moved" in result.error and len(home.words) == sync.PUSH_MAX_REBUILDS + 1

    def test_the_rebuilt_commit_replaces_this_sync_s_own_with_no_forced_push(
            self, repo: Path, home: Home) -> None:
        """The remote is a shared repository, which refuses every non-fast-forward
        push to a branch. The earlier commit is removed (and only while the branch
        is still that commit), then the new one is pushed as a new branch."""
        pushes: list[tuple[str, ...]] = []
        real = sync._git

        def recording(root: Path, *args: str, **kw: Any) -> Any:
            if "push" in args:
                pushes.append(args)
            return real(root, *args, **kw)

        with home.worker("move"), patch.object(sync, "_git", side_effect=recording):
            assert run_sync(repo).success
        assert "--force" not in [arg for call in pushes for arg in call]
        first, removal, second, tidy = pushes
        assert first[-1].endswith(":refs/heads/" + first[-1].split(":refs/heads/")[1])
        assert not [arg for arg in first + second if arg.startswith("--force")]
        old_tip = first[-1].split(":")[0]
        assert f"--force-with-lease={first[-1].split(':', 1)[1]}:{old_tip}" in removal
        assert removal[-1].startswith(":refs/heads/tracker-sync/")
        assert second[-1].split(":")[0] != old_tip and tidy[-1].startswith(":refs/heads/tracker-sync/")

    def test_a_branch_somebody_else_moved_is_not_replaced(self, repo: Path, home: Home) -> None:
        real = home._judge
        theirs: list[str] = []

        def somebody_takes_the_branch(branch: str, tip: str, word: str) -> None:
            real(branch, tip, word)
            if not theirs:
                _git(home.bare, "update-ref", f"refs/heads/{branch}", home.ref("refs/heads/dev"))
                theirs.append(home.ref("refs/heads/dev"))
                home.judged[branch] = theirs[0]

        with patch.object(home, "_judge", side_effect=somebody_takes_the_branch), home.worker("move"):
            result = run_sync(repo)
        assert not result.success and result.exit_code == 1
        assert "could not be replaced with the rebuilt sync commit" in result.error
        assert list(home.sync_branches().values()) == theirs


class TestTheRemoteDoesNotMergeIt:
    def _fails(self, repo: Path, home: Home, word: str) -> sync.SyncResult:
        with home.worker(word):
            result = run_sync(repo)
        assert not result.success
        # Nothing was merged, so nothing local is cleaned up: the ops are still here.
        assert (repo / OPS / ".WI-a.ops").read_text() == "one\ntwo\n"
        assert _git(repo, "status", "--porcelain", "--", OPS) != ""
        assert _git(repo, "for-each-ref", "refs/heads/tracker-sync/") == ""
        return result

    def test_a_red_run(self, repo: Path, home: Home) -> None:
        result = self._fails(repo, home, "red")
        assert result.exit_code == 1
        assert "the run at origin failed" in result.error and "the red sentence" in result.error
        assert "log.txt" in result.error, "and where its log is"

    def test_a_change_held_for_an_owner(self, repo: Path, home: Home) -> None:
        result = self._fails(repo, home, "awaiting-approval")
        assert result.exit_code == 1
        assert "origin holds the sync for its owner's approval" in result.error
        assert "sync does not wait for one" in result.error
        assert len(home.sync_branches()) == 1, "it stays there for the owner to decide"

    @pytest.mark.parametrize("word", ["machine-failure", "error"])
    def test_a_run_that_judged_nothing_is_not_a_failure_of_the_ops(
            self, repo: Path, home: Home, word: str) -> None:
        result = self._fails(repo, home, word)
        assert result.exit_code == 3 and "could not judge" in result.error

    @pytest.mark.parametrize("word", ["refused", "fallback", "blocked-scheduled-red", "a-later-word"])
    def test_any_other_word_is_not_a_merge(self, repo: Path, home: Home, word: str) -> None:
        result = self._fails(repo, home, word)
        assert result.exit_code == 1
        assert f"origin did not merge it: {word}" in result.error

    def test_no_word_in_time(self, repo: Path, home: Home) -> None:
        with home.worker("silent"):
            result = run_sync(repo, timeout=1)
        assert not result.success and result.exit_code == 2
        assert "no result from origin in 1s" in result.error and "stays queued" in result.error
        assert len(home.sync_branches()) == 1
        assert (repo / OPS / ".WI-a.ops").read_text() == "one\ntwo\n"

    def test_a_push_the_remote_refuses(self, repo: Path, home: Home) -> None:
        hook = home.bare / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'not from you' >&2\nexit 1\n")
        hook.chmod(0o755)
        with patch.object(sync.time, "sleep"):
            result = run_sync(repo)
        assert not result.success and result.exit_code == 1
        assert result.error.startswith("push failed after 3 attempts: ")
        assert "not from you" in result.error, "the remote's own reason is carried"
        assert (repo / OPS / ".WI-a.ops").read_text() == "one\ntwo\n"

    def test_a_result_that_could_not_be_fetched_is_looked_for_again(
            self, repo: Path, home: Home) -> None:
        real = sync._git
        failed: list[bool] = []

        def failing_once(root: Path, *args: str, **kw: Any) -> Any:
            if "fetch" in args and any("refs/results/heads/" in a for a in args) \
                    and home.judged and not failed:
                failed.append(True)
                return subprocess.CompletedProcess(args, 128, "", "the connection dropped")
            return real(root, *args, **kw)

        with home.worker(), patch.object(sync, "_git", side_effect=failing_once):
            result = run_sync(repo)
        assert failed and result.success, result.error

    @pytest.mark.parametrize("damaged", ["not json", "[1, 2]", None])
    def test_a_result_that_cannot_be_read_is_looked_for_again_until_the_time_is_up(
            self, repo: Path, home: Home, damaged: str | None) -> None:
        with home.worker("silent"):
            pre = preflight(repo)
            assert pre.ok, pre.error
            done: list[sync.SyncResult] = []
            thread = threading.Thread(target=lambda: done.append(
                sync.do_sync(repo, pre, ci_poll_interval=0.05, ci_timeout=2)))
            thread.start()
            waited_from = time.monotonic()
            while not home.sync_branches():
                assert time.monotonic() - waited_from < 30, "nothing was pushed"
                time.sleep(0.02)
            branch = next(iter(home.sync_branches()))
            blob = _git(home.bare, "hash-object", "-w", "--stdin", stdin=damaged or "a log")
            name = "result.json" if damaged else "log.txt"
            tree = _git(home.bare, "mktree", stdin=f"100644 blob {blob}\t{name}\n")
            commit = _git(home.bare, "-c", "user.name=w", "-c", "user.email=w@example.invalid",
                          "commit-tree", tree, "-m", "damaged")
            _git(home.bare, "update-ref", f"refs/results/heads/{branch}", commit)
            thread.join(timeout=30)
        assert done and not done[0].success and done[0].exit_code == 2


class TestACommitThatCannotBeBuilt:
    def test_ops_that_could_not_be_staged_are_not_taken_for_ops_the_remote_holds(
            self, repo: Path, home: Home) -> None:
        """``git add`` refuses the whole command when one of the two ops directories
        is absent, and stages neither. The index then holds the base's tree, which
        reads exactly like "the remote has these ops already"."""
        (repo / WORKSPACE_OPS / ".WI-w.ops").unlink()
        (repo / WORKSPACE_OPS).rmdir()
        result = run_sync(repo)
        assert not result.success and result.exit_code == 1
        assert result.error.startswith("the ops could not be staged: ")
        assert home.sync_branches() == {} and (repo / OPS / ".WI-a.ops").read_text() == "one\ntwo\n"

    def test_the_same_when_the_commit_is_built_again(self, repo: Path, home: Home) -> None:
        real = home._judge

        def a_directory_goes_meanwhile(branch: str, tip: str, word: str) -> None:
            if (repo / WORKSPACE_OPS).exists():
                (repo / WORKSPACE_OPS / ".WI-w.ops").unlink()
                (repo / WORKSPACE_OPS).rmdir()
            real(branch, tip, word)

        with patch.object(home, "_judge", side_effect=a_directory_goes_meanwhile), home.worker("move"):
            result = run_sync(repo)
        assert not result.success and result.exit_code == 1
        assert result.error.startswith("the ops could not be staged: ")

    @pytest.mark.parametrize("step", ["read-tree", "write-tree", "commit-tree"])
    def test_a_plumbing_step_that_fails_while_building_again_ends_the_sync_saying_which(
            self, repo: Path, home: Home, step: str) -> None:
        real = sync._git
        seen: list[bool] = []

        def failing_the_second_time(root: Path, *args: str, **kw: Any) -> Any:
            if step in args:
                seen.append(True)
                if len(seen) == 2:
                    return subprocess.CompletedProcess(args, 1, "", "the disk is full")
            return real(root, *args, **kw)

        with home.worker("move"), patch.object(sync, "_git", side_effect=failing_the_second_time):
            result = run_sync(repo)
        assert not result.success and result.exit_code == 1
        assert result.error == f"{step} failed: the disk is full"


class TestWhatIsLeftAtTheRemote:
    def test_a_branch_whose_ops_all_reached_the_base_is_removed_by_the_prune(
            self, repo: Path, home: Home) -> None:
        """A sync that timed out leaves its branch queued; it merges later, and the
        branch then adds nothing."""
        with home.worker("silent"):
            assert run_sync(repo, timeout=1).exit_code == 2
        (branch, tip), = home.sync_branches().items()
        _git(home.bare, "update-ref", "refs/heads/dev", tip)          # judged later, and merged
        _git(repo, "fetch", "-q", "origin")
        assert sync.prune_superseded_sync_branches(repo) == [branch]
        assert home.sync_branches() == {branch: tip}, "a dry run removes nothing"
        with patch.object(sync, "_api_call") as api:
            assert sync.prune_superseded_sync_branches(repo, dry_run=False) == [branch]
        assert home.sync_branches() == {} and not api.called

    def test_a_branch_that_holds_ops_the_base_lacks_is_not(self, repo: Path, home: Home) -> None:
        with home.worker("silent"):
            assert run_sync(repo, timeout=1).exit_code == 2
        _git(repo, "fetch", "-q", "origin")
        assert sync.prune_superseded_sync_branches(repo, dry_run=False) == []
        assert len(home.sync_branches()) == 1

    def test_a_branch_somebody_moved_since_the_fetch_is_left(self, repo: Path, home: Home) -> None:
        with home.worker("silent"):
            assert run_sync(repo, timeout=1).exit_code == 2
        (branch, tip), = home.sync_branches().items()
        _git(home.bare, "update-ref", "refs/heads/dev", tip)
        _git(repo, "fetch", "-q", "origin")
        newer = home.another_merge({"docs/later.md": "later\n"})
        _git(home.bare, "update-ref", f"refs/heads/{branch}", newer)
        assert sync.prune_superseded_sync_branches(repo, dry_run=False) == [branch]
        assert home.sync_branches() == {branch: newer}


# ── what the commands say ───────────────────────────────────────────────────

class TestWhatIsSaid:
    def test_a_merge_with_no_pull_request_is_not_called_pr_zero(self) -> None:
        by_push = sync.SyncResult(success=True, files_synced=2, merged_sha="0123456789abcdef")
        assert by_push.how() == "a push the remote merged as 0123456789ab"
        assert sync.SyncResult(success=True, pr_number=41).how() == "PR #41"

    def test_htrac_sync_says_so(self, repo: Path, home: Home, monkeypatch: pytest.MonkeyPatch,
                                capsys: pytest.CaptureFixture[str]) -> None:
        monkeypatch.chdir(repo)
        real = sync.do_sync

        def polling_fast(**kw: Any) -> sync.SyncResult:
            return real(ci_poll_interval=0.05, **kw)

        args = cli._build_parser().parse_args(["sync", "--timeout", "20"])
        with home.worker(), patch.object(sync, "validate_all") as validate, \
                patch.object(sync, "do_sync", side_effect=polling_fast):
            validate.return_value.ok = True
            code = cli._cmd_sync(args)
        out = capsys.readouterr()
        assert code == 0, out.err
        assert out.out.strip() == (
            f"synced 2 file(s) via a push the remote merged as {home.ref('refs/heads/dev')[:12]}")


# ── a branch cut before a sync, checked out after it ────────────────────────

class TestACheckoutAfterASync:
    """The recovery hooks put back ops a checkout dropped. An op the sync target
    already holds was not dropped: the branch is only older than the merge, and
    writing the op back left the checkout dirty, so that neither ``git rebase``
    nor ``git checkout dev`` would run."""

    @pytest.fixture()
    def older(self, repo: Path, home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """``repo`` with the hooks, one item merged, a ``feature`` branch cut,
        and then a note on that item and a new item, both pending."""
        package = str(Path(sync.__file__).resolve().parents[1])
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
            part for part in (package, os.environ.get("PYTHONPATH", "")) if part))
        monkeypatch.setenv(journal.JOURNAL_ROOT_ENV, str(tmp_path / "journal"))
        monkeypatch.delenv("GIT_REFLOG_ACTION", raising=False)
        (repo / WORKSPACE_OPS / ".WI-w.ops").unlink()      # no op-log a Store could read
        store = Store(repo / WORKSPACE_OPS, config=make_test_config())
        self.noted = self.add(store, "noted")
        with home.worker():
            assert run_sync(repo).success
        _git(repo, "branch", "feature")
        for name in git_hooks.HOOK_NAMES:
            hook = repo / ".git" / "hooks" / name
            hook.write_text(_recovery_hook_script(name, None))
            hook.chmod(0o755)
        store.discuss(self.noted, "a note made after the branch was cut")
        self.new = self.add(store, "new")
        return repo

    @staticmethod
    def add(store: Store, title: str) -> str:
        return store.add(kind="invariant", fields={"statement": "s", "root_cause": "r"}, title=title)

    @staticmethod
    def file(checkout: Path, item: str) -> Path:
        return checkout / WORKSPACE_OPS / f".{item}.ops"

    def merge(self, how: str, checkout: Path, home: Home) -> None:
        """Bring the pending ops into ``dev`` there and here."""
        if how == "push":
            with home.worker():
                assert run_sync(checkout).success
            return
        # A forge's rebase merge: the same content under a commit this checkout
        # never made; the sync then takes its own copies for the merged ones.
        names = [self.file(checkout, item) for item in (self.noted, self.new)]
        home.another_merge({str(p.relative_to(checkout)): p.read_text() for p in names})
        lock = journal.RecoverSuppressionLock(checkout / ".git")       # as the sync does
        assert lock.try_acquire()
        names[1].unlink()
        _git(checkout, "checkout", "--", str(names[0]))
        _git(checkout, "pull", "-q", "--ff-only", "origin", "dev")
        lock.release()

    def dirty(self, checkout: Path) -> str:
        return _git(checkout, "status", "--porcelain", "--", ".agent/tracker-workspace")

    @pytest.mark.parametrize("how", ["push", "pull request"])
    def test_merged_ops_are_not_written_into_an_older_branch(
            self, older: Path, home: Home, how: str) -> None:
        self.merge(how, older, home)
        assert self.dirty(older) == ""
        _git(older, "checkout", "-q", "feature")
        assert self.dirty(older) == ""
        assert not self.file(older, self.new).exists()
        _git(older, "checkout", "-q", "dev")
        assert "a note made after" in self.file(older, self.noted).read_text()
        _git(older, "checkout", "-q", "feature")
        _git(older, "rebase", "-q", "dev")
        assert self.file(older, self.new).exists() and self.dirty(older) == ""

    def test_an_op_that_is_really_pending_still_comes_back(self, older: Path, home: Home) -> None:
        self.merge("push", older, home)
        store = Store(older / WORKSPACE_OPS, config=make_test_config())
        store.discuss(self.new, "not synced yet")
        _git(older, "checkout", "-q", "-f", "feature")
        text = self.file(older, self.new).read_text()
        assert "not synced yet" in text and "op: create" in text, \
            "with the merged ops it builds on, or the file could not be read"
        assert self.dirty(older) == f"?? {self.file(older, self.new).relative_to(older)}"
