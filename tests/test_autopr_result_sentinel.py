# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the ``scripts/auto-pr`` AUTOPR_LAST_RESULT.json sentinel (WI-miriz).

Background
----------
A backgrounded ``auto-pr`` invocation can complete end-to-end — push, CI
poll, merge, branch cleanup — while the orchestrating agent's background
mechanism captures zero bytes of stdout. From the agent's perspective the
run never happened, so it would run ``auto-pr`` again and hit "commit is the
same as the old commit" rejections.

So ``auto-pr`` writes a final-state marker file at
``.git/AUTOPR_LAST_RESULT.json`` on every exit from an action subcommand
(``do_pr``, ``gov_cleanup``). External observers — and
the agent that backgrounded the script — check this file to discover
whether the run succeeded, without depending on captured stdout.

Strategy
--------
``auto-pr`` is a bash script. The relevant sentinel paths are:

  - ``do_pr`` exits before any network call: branch check, auth check
  - ``do_pr`` fails on a remote that does not answer
    (``AUTO_PR_SIMULATE_OUTAGE=1``), and refuses a queue file an older
    auto-pr left
  - ``gov_cleanup`` is exercised indirectly via the auth-error path

These paths require zero forge interaction, so we don't need a full
stub of the forge library.  We do need an isolated git repo (so ``REPO_ROOT``
points somewhere disposable) and ``AUTOPR_RESULT_FILE`` pointed at a
tmp file.

Each test invokes ``bash <REPO_ROOT>/scripts/auto-pr <args>`` directly
against the real script (not a copy), but inside a tmp git repo so the
script's branch / state checks see fixture state instead of the host
repo's actual state.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from _forge_github_harness import without_network


REPO_ROOT_REAL = Path(__file__).resolve().parent.parent
AUTO_PR_PATH = REPO_ROOT_REAL / "scripts" / "auto-pr"


def _init_fake_repo(tmp_path: Path, branch: str = "feature") -> Path:
    """Build a tiny fake git repo with the requested current branch.

    The fake repo has a single empty commit and the named branch checked
    out so ``git rev-parse --show-toplevel`` and ``git branch --show-current``
    return the expected values without touching the host repository.
    """
    fake_root = tmp_path / "fake-repo"
    fake_root.mkdir()

    def run(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=str(fake_root),
            check=True,
            capture_output=True,
        )

    run("init", "-q", "-b", "dev")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test")
    run("commit", "--allow-empty", "-m", "init")
    # auto-pr refuses a remote that is not a github.com repository, so the
    # URL is GitHub's. Nothing is fetched from it or pushed to it: the runs
    # below are given no network (``without_network``).
    run("remote", "add", "origin", "https://github.com/test/repo.git")
    if branch != "dev":
        run("checkout", "-q", "-b", branch)
    return fake_root


def _run_autopr(
    fake_root: Path,
    *args: str,
    sentinel: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Invoke the real ``scripts/auto-pr`` from inside a fake repo.

    Sentinel destination defaults to ``<fake-repo>/.git/AUTOPR_LAST_RESULT.json``
    (matching the production default), but tests can override via the
    ``sentinel`` parameter.
    """
    env = without_network(dict(os.environ))
    # Strip anything that might leak host state into the script.
    for k in (
        "HG_GITHUB_TOKEN", "HG_GITHUB_USER", "HYPERGUMBO_FORGE_BACKEND",
        "FORGEJO_USER", "FORGEJO_TOKEN",
        "SELFHOSTED_FORGEJO_USER", "SELFHOSTED_FORGEJO_TOKEN",
        "AUTO_PR_SIMULATE_OUTAGE",
    ):
        env.pop(k, None)
    if sentinel is not None:
        env["AUTOPR_RESULT_FILE"] = str(sentinel)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(AUTO_PR_PATH), "--foreground", *args],
        cwd=str(fake_root),
        capture_output=True,
        text=True,
        env=env,
    )


def _read_sentinel(path: Path) -> dict:
    assert path.exists(), f"sentinel not written to {path}"
    return json.loads(path.read_text())


# ---------------------------------------------------------------------------
# Schema invariants (apply to every sentinel write)
# ---------------------------------------------------------------------------


REQUIRED_KEYS = {
    "exit_code", "pr_number", "pr_url",
    "merged_sha", "timestamp", "final_state",
    # WI-nazoj: where an undeclared run died. Null on a declared run, and null
    # ALSO when the ERR trap could not see the abort (set -u, a bare exit, a
    # signal) -- so null never means "nothing went wrong"; final_state says that.
    "abort_site", "abort_command",
    # WI-katap: which signal killed the run, if one did. Recorded
    # INDEPENDENTLY of final_state, because a kill can arrive AFTER a decision
    # -- a run that merged and was then SIGTERMed during its housekeeping keeps
    # `merged` and still reports the signal here.
    "terminated_by",
}


def _assert_schema(payload: dict) -> None:
    assert set(payload.keys()) == REQUIRED_KEYS, (
        f"sentinel must have exactly {REQUIRED_KEYS}, got {set(payload.keys())}"
    )
    assert isinstance(payload["exit_code"], int)
    assert payload["pr_number"] is None or isinstance(payload["pr_number"], int)
    assert payload["pr_url"] is None or isinstance(payload["pr_url"], str)
    assert payload["merged_sha"] is None or isinstance(payload["merged_sha"], str)
    assert isinstance(payload["timestamp"], str)
    assert payload["timestamp"].endswith("Z"), (
        "timestamp must be ISO-8601 UTC with Z suffix"
    )
    assert payload["abort_site"] is None or isinstance(payload["abort_site"], str)
    assert payload["abort_command"] is None or isinstance(payload["abort_command"], str)
    assert payload["terminated_by"] is None or isinstance(payload["terminated_by"], str)
    assert isinstance(payload["final_state"], str)
    assert payload["final_state"] != "unknown", (
        "final_state must be set to a real terminal state, not 'unknown'"
    )


# ---------------------------------------------------------------------------
# do_pr exit paths
# ---------------------------------------------------------------------------


class TestDoPrSentinel:
    """do_pr writes a sentinel on every exit path."""

    def test_protected_branch_exit(self, tmp_path: Path) -> None:
        """Running auto-pr from dev exits 1 with failed_protected_branch."""
        fake = _init_fake_repo(tmp_path, branch="dev")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(
            fake, sentinel=sentinel,
            extra_env={"HG_GITHUB_TOKEN": "t"},
        )
        assert result.returncode == 1, result.stdout + result.stderr
        payload = _read_sentinel(sentinel)
        _assert_schema(payload)
        assert payload["final_state"] == "failed_protected_branch"
        assert payload["exit_code"] == 1
        assert payload["pr_number"] is None
        assert payload["merged_sha"] is None

    def test_auth_error_missing_token(self, tmp_path: Path) -> None:
        """Missing HG_GITHUB_TOKEN exits 1 with auth_error."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(fake, sentinel=sentinel)
        assert result.returncode == 1
        payload = _read_sentinel(sentinel)
        _assert_schema(payload)
        assert payload["final_state"] == "auth_error"

    def test_a_forgejo_token_is_not_a_credential(self, tmp_path: Path) -> None:
        """The older variable alone is the same as no credential."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(
            fake, sentinel=sentinel,
            extra_env={"FORGEJO_TOKEN": "t", "FORGEJO_USER": "u"},
        )
        assert result.returncode == 1
        assert _read_sentinel(sentinel)["final_state"] == "auth_error"


# ---------------------------------------------------------------------------
# flush_queue exit paths
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Non-action subcommands MUST NOT write a sentinel
# ---------------------------------------------------------------------------


class TestNothingIsQueued:
    """auto-pr had an offline queue (``.git/PR_QUEUE``) that kept a pull request for
    later when the remote did not answer. It has none now: such a run fails, and a
    queue file an older auto-pr left is refused with what to do about it."""

    OUTAGE = {"HG_GITHUB_TOKEN": "t", "AUTO_PR_SIMULATE_OUTAGE": "1",
              # The fake repo has no hypergumbo install, and no manifest is needed.
              "AUTO_PR_SKIP_MANIFEST": "1"}

    def test_a_remote_that_does_not_answer_fails_the_run_and_queues_nothing(
            self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(fake, sentinel=sentinel, extra_env=self.OUTAGE)
        assert result.returncode == 1, result.stdout + result.stderr
        payload = _read_sentinel(sentinel)
        _assert_schema(payload)
        assert payload["final_state"] == "failed_remote_unavailable"
        assert payload["exit_code"] == 1
        assert payload["pr_number"] is None and payload["merged_sha"] is None
        assert "nothing is queued" in result.stdout
        assert "the commits are on the local branch feature" in result.stdout
        assert not (fake / ".git" / "PR_QUEUE").exists()
        assert not (fake / ".git" / "PR_PENDING").exists()

    def test_a_queue_file_an_older_auto_pr_left_is_refused_with_its_branches(
            self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        left = ('{"vpr": 1, "branch": "someone/feat/first", "base": "dev", "sha": "a"}\n'
                '{"vpr": 2, "branch": "someone/feat/second", "base": "dev", "sha": "b"}\n')
        (fake / ".git" / "PR_QUEUE").write_text(left)
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(fake, sentinel=sentinel, extra_env=self.OUTAGE)
        out = result.stdout + result.stderr
        assert result.returncode == 1, out
        assert _read_sentinel(sentinel)["final_state"] == "failed_queue_left_over"
        assert ".git/PR_QUEUE holds 2 record(s)" in out
        assert "     someone/feat/first\n     someone/feat/second\n" in out
        assert "Check out its last branch (someone/feat/second)" in out
        assert "Remote unavailable" not in out, "refused before anything is tried"
        assert (fake / ".git" / "PR_QUEUE").read_text() == left, "the file is the person's to delete"
        assert not (fake / ".git" / "PR_PENDING").exists()

    def test_a_record_that_names_no_branch_is_still_counted_and_said(self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        (fake / ".git" / "PR_QUEUE").write_text('not json\n{"vpr": 2, "branch": "q-2"}')
        result = _run_autopr(fake, sentinel=tmp_path / "s.json", extra_env=self.OUTAGE)
        out = result.stdout + result.stderr
        assert result.returncode == 1 and "(a record with no branch name)" in out, out
        assert "Check out its last branch (q-2)" in out

    def test_an_empty_queue_file_is_no_queue(self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        (fake / ".git" / "PR_QUEUE").write_text("")
        sentinel = tmp_path / "sentinel.json"
        _run_autopr(fake, sentinel=sentinel, extra_env=self.OUTAGE)
        assert _read_sentinel(sentinel)["final_state"] == "failed_remote_unavailable"


class TestNonActionSubcommands:
    """help performs no auto-pr action, and neither does a command word of the
    offline queue auto-pr no longer has: neither may fabricate a sentinel that
    overrides a prior real run."""

    @pytest.mark.parametrize("word", ["list", "queue", "flush", "status", "prune"])
    def test_a_command_word_of_the_old_queue_is_refused_and_writes_no_sentinel(
            self, tmp_path: Path, word: str) -> None:
        """Refused by name: left to the default, the word would be a pull request's
        title."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(fake, word, sentinel=sentinel,
                             extra_env={"HG_GITHUB_TOKEN": "t", "AUTO_PR_SKIP_MANIFEST": "1"})
        assert result.returncode == 1, result.stdout + result.stderr
        assert f"auto-pr {word}: auto-pr no longer has an offline queue" in result.stdout
        assert not sentinel.exists()
        assert not (fake / ".git" / "PR_PENDING").exists()

    def test_and_it_says_so_when_a_queue_file_is_still_there(self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        (fake / ".git" / "PR_QUEUE").write_text('{"vpr": 1, "branch": "q-1"}\n')
        result = _run_autopr(fake, "flush", sentinel=tmp_path / "sentinel.json")
        assert result.returncode == 1 and ".git/PR_QUEUE is still here" in result.stdout
        assert (fake / ".git" / "PR_QUEUE").exists()

    @pytest.mark.parametrize("sub", ["help", "--help", "-h"])
    def test_help_does_not_write_sentinel(
        self, tmp_path: Path, sub: str,
    ) -> None:
        fake = _init_fake_repo(tmp_path, branch="dev")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(fake, sub, sentinel=sentinel)
        assert result.returncode == 0
        assert "Usage:" in result.stdout
        assert not sentinel.exists(), (
            "help must not write a sentinel — it would clobber the "
            "previous real run's result"
        )


# ---------------------------------------------------------------------------
# Sentinel idempotency / overwrite
# ---------------------------------------------------------------------------


class TestSentinelOverwrite:
    """Each run overwrites the prior sentinel — observers always see
    the most recent action's terminal state."""

    def test_second_run_overwrites_first(self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="dev")
        sentinel = tmp_path / "sentinel.json"

        # First run: protected branch failure
        _run_autopr(fake, sentinel=sentinel, extra_env={"HG_GITHUB_TOKEN": "t"})
        first = _read_sentinel(sentinel)
        assert first["final_state"] == "failed_protected_branch"

        # Second run, from a feature branch: no credential (a different state)
        subprocess.run(["git", "checkout", "-q", "-b", "feature"], cwd=fake, check=True)
        _run_autopr(fake, sentinel=sentinel, extra_env={"AUTO_PR_SKIP_MANIFEST": "1"})
        second = _read_sentinel(sentinel)
        assert second["final_state"] == "auth_error"
        # Timestamps differ — second is at least as recent as first.
        assert second["timestamp"] >= first["timestamp"]


# ---------------------------------------------------------------------------
# WI-bahuf: 'commit is the same as the old commit' → already-merged hint
# ---------------------------------------------------------------------------


class TestAlreadyMergedDetection:
    """auto-pr must detect Forgejo's 'same as old commit' rejection,
    look up the merged PR, and clean up locally without opening a second one.

    Because the rejection requires actually contacting Forgejo with a
    valid refs/for/ push, we use the AUTO_PR_SIMULATE_ALREADY_MERGED
    env var to inject a synthetic PUSH_OUTPUT and exercise the
    detection / cleanup pipeline.
    """

    def test_simulated_already_merged_with_head_in_base(
        self, tmp_path: Path,
    ) -> None:
        """HEAD on the feature branch == HEAD of dev (no extra commit) →
        handler proceeds, cleanup runs, sentinel records merged state."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        # Wire local origin so the fetch is a no-op and origin/dev is
        # local dev — feature == dev so the SHA is in origin/dev.
        subprocess.run(
            ["git", "remote", "set-url", "origin", str(fake)],
            cwd=str(fake), check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "branch", "-f", "origin/dev", "dev"],
            cwd=str(fake), check=True, capture_output=True,
        )

        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(
            fake, sentinel=sentinel,
            extra_env={
                "HG_GITHUB_TOKEN": "t",
                # origin is this repository's own path: the test hook is
                # what lets a local path stand for the GitHub repository.
                "HYPERGUMBO_FORGE_BACKEND": "github",
                "AUTO_PR_SIMULATE_ALREADY_MERGED": "1",
                "AUTO_PR_SKIP_MANIFEST": "1",
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Already merged" in result.stdout
        payload = _read_sentinel(sentinel)
        _assert_schema(payload)
        assert payload["final_state"] == "already_merged"
        assert payload["exit_code"] == 0
        # merged_sha must be set to the local HEAD
        head_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(fake), check=True, capture_output=True, text=True,
        ).stdout.strip()
        assert payload["merged_sha"] == head_sha
        # PR# is unset in this fixture (find_merged_pr fails against
        # the local origin pseudo-remote)
        assert payload["pr_number"] is None

    def test_simulated_already_merged_with_head_not_in_base(
        self, tmp_path: Path,
    ) -> None:
        """HEAD on feature has a commit NOT in dev → detection bails
        out with failed_already_merged_check."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        # Add a commit to feature that is NOT in dev
        subprocess.run(
            ["git", "commit", "--allow-empty", "-m", "feature work"],
            cwd=str(fake), check=True, capture_output=True,
        )
        # Local origin trick (no real upstream)
        subprocess.run(
            ["git", "remote", "set-url", "origin", str(fake)],
            cwd=str(fake), check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "branch", "-f", "origin/dev", "dev"],
            cwd=str(fake), check=True, capture_output=True,
        )

        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(
            fake, sentinel=sentinel,
            extra_env={
                "HG_GITHUB_TOKEN": "t",
                # origin is this repository's own path: the test hook is
                # what lets a local path stand for the GitHub repository.
                "HYPERGUMBO_FORGE_BACKEND": "github",
                "AUTO_PR_SIMULATE_ALREADY_MERGED": "1",
                "AUTO_PR_SKIP_MANIFEST": "1",
            },
        )
        assert result.returncode == 1, result.stdout + result.stderr
        payload = _read_sentinel(sentinel)
        _assert_schema(payload)
        assert payload["final_state"] == "failed_already_merged_check"

    def test_already_merged_simulation_requires_auth(
        self, tmp_path: Path,
    ) -> None:
        """Auth check fires before AUTO_PR_SIMULATE_ALREADY_MERGED is
        consumed — locks ordering."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(
            fake, sentinel=sentinel,
            extra_env={
                "AUTO_PR_SIMULATE_ALREADY_MERGED": "1",
                "AUTO_PR_SKIP_MANIFEST": "1",
            },
        )
        assert result.returncode == 1
        payload = _read_sentinel(sentinel)
        # Auth error fires first — already-merged path never runs.
        assert payload["final_state"] == "auth_error"


# ---------------------------------------------------------------------------
# INV-rahib convergence ledger
#
# The sentinel above answers "did my last run succeed?" and is deliberately
# overwritten (see TestSentinelOverwrite). Convergence is a property of the
# SEQUENCE of runs, so it gets its own append-only artifact rather than a
# second meaning bolted onto the sentinel — one fact, one home. Without it
# the invariant has nothing to be evaluated against.
# ---------------------------------------------------------------------------


class TestConvergenceLedger:
    """`.git/AUTOPR_HISTORY.jsonl` accumulates one record per invocation."""

    def test_two_runs_append_two_distinguishable_records(
        self, tmp_path: Path
    ) -> None:
        """Two runs with DIFFERENT terminal states produce two ledger lines.

        Deliberately not two identical runs: two lines of identical content
        would also be produced by a bug that wrote the same record twice, so
        the states are made to differ (protected-branch refusal, then an auth
        error on a feature branch) and both must appear, in order.
        """
        fake = _init_fake_repo(tmp_path, branch="dev")
        sentinel = tmp_path / "sentinel.json"
        ledger = tmp_path / "history.jsonl"
        env = {
            "AUTOPR_HISTORY_FILE": str(ledger),
            "HG_GITHUB_TOKEN": "t",
        }

        first = _run_autopr(fake, sentinel=sentinel, extra_env=env)
        assert first.returncode == 1, first.stdout + first.stderr

        subprocess.run(
            ["git", "checkout", "-q", "-b", "feature"],
            cwd=str(fake), check=True, capture_output=True,
        )
        second = _run_autopr(
            fake, sentinel=sentinel,
            extra_env={"AUTOPR_HISTORY_FILE": str(ledger)},
        )
        assert second.returncode == 1, second.stdout + second.stderr

        lines = [ln for ln in ledger.read_text().splitlines() if ln.strip()]
        assert len(lines) == 2, f"ledger must accumulate, got {lines}"
        records = [json.loads(ln) for ln in lines]
        assert records[0]["final_state"] == "failed_protected_branch"
        assert records[1]["final_state"] == "auth_error"
        for record in records:
            _assert_schema(record)

    def test_ledger_does_not_disturb_the_sentinel(self, tmp_path: Path) -> None:
        """The sentinel still holds exactly one object: the LAST run.

        Guards the boundary between the two artifacts. If the ledger were ever
        implemented by making the sentinel append-only, this fails — and so
        would every consumer that json.loads() it.
        """
        fake = _init_fake_repo(tmp_path, branch="dev")
        sentinel = tmp_path / "sentinel.json"
        ledger = tmp_path / "history.jsonl"
        env = {
            "AUTOPR_HISTORY_FILE": str(ledger),
            "HG_GITHUB_TOKEN": "t",
        }
        _run_autopr(fake, sentinel=sentinel, extra_env=env)
        _run_autopr(fake, sentinel=sentinel, extra_env=env)

        payload = _read_sentinel(sentinel)
        _assert_schema(payload)
        assert len(ledger.read_text().strip().splitlines()) == 2

    def test_unwritable_ledger_never_fails_the_run(self, tmp_path: Path) -> None:
        """A ledger that cannot be written degrades silently.

        The ledger is an observability artifact. Letting it turn a successful
        auto-pr into a failed one would trade a measurement gap for an outage,
        so the write is best-effort by construction.
        """
        fake = _init_fake_repo(tmp_path, branch="dev")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(
            fake, sentinel=sentinel,
            extra_env={
                "AUTOPR_HISTORY_FILE": str(tmp_path / "no" / "such" / "dir.jsonl"),
                "HG_GITHUB_TOKEN": "t",
            },
        )
        assert result.returncode == 1, result.stdout + result.stderr
        payload = _read_sentinel(sentinel)
        _assert_schema(payload)
        assert payload["final_state"] == "failed_protected_branch"
        assert not (tmp_path / "no").exists()
