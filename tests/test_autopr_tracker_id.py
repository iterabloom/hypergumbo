# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the ``scripts/auto-pr`` ``--tracker-id`` flag.

A tracker discussion entry written before the merge can only cite the
feature-branch commit SHA. That SHA survives true fast-forward merges but is
changed by rebase-before-merge and squash-fallback, so it is not a
guaranteed-durable identifier.

``auto-pr`` already knows two durable identifiers post-merge (``PR_NUM`` and
``_autopr_state_merged_sha``, both surfaced in the WI-miriz sentinel). The
``--tracker-id`` flag lets a caller hand auto-pr a tracker item ID; on
successful merge, auto-pr appends a tracker discussion entry to that item
carrying the PR number and the merged SHA.

Test strategy
-------------
The test file exercises four surfaces:

1. **Arg parsing.** Existing failure paths (protected-branch, simulated
   outage) should still fail the same way when ``--tracker-id WI-foo`` is
   added. The flag must not break any existing code path.

2. **The post-merge helper in isolation.** The helper that invokes
   ``scripts/tracker discuss`` is factored into a shell function that tests
   source via ``AUTOPR_SOURCE_ONLY=1`` (a test-only short-circuit that skips
   main dispatch). Tests stub the tracker binary via ``AUTOPR_TRACKER_CMD``
   and assert the stub was called with the expected arguments.

3. **No-op and failure tolerance.** Empty tracker_id must skip the discuss
   call entirely; a failing tracker binary must not propagate non-zero exit
   back to auto-pr's caller.

Integration of the helper with the actual merge-success sites (do_pr,
flush_queue, already-merged recovery) is validated structurally by grep: a
single point of truth (``_autopr_finish_merged``, the only caller of the
helper) is called from all three sites.

4. **WI-kifuh: the record runs outside auto-pr's own PR_PENDING gate.**
   ``tracker discuss`` runs the tracker's auto-sync, which waits up to 900 s
   for ``.git/PR_PENDING`` to clear and then skips the sync. A record made
   before the cleanup that removes the gate would make the discuss child wait
   on its own parent, so ``_autopr_finish_merged`` runs cleanup first, then
   the record; the real extracted functions are driven against a real git repo
   and a tracker stub that logs whether the gate exists at call time.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
from _forge_github_harness import without_network


REPO_ROOT_REAL = Path(__file__).resolve().parent.parent
AUTO_PR_PATH = REPO_ROOT_REAL / "scripts" / "auto-pr"


def _init_fake_repo(tmp_path: Path, branch: str = "feature") -> Path:
    """Build a tiny fake git repo with the requested current branch.

    Same helper as test_autopr_result_sentinel.py's: auto-pr's branch /
    remote checks need realistic state, but the tests must not touch the
    host repository.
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
    env = without_network(dict(os.environ))
    for k in (
        "HG_GITHUB_TOKEN", "HG_GITHUB_USER", "HYPERGUMBO_FORGE_BACKEND",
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


def _make_tracker_stub(tmp_path: Path, *, exit_code: int = 0) -> tuple[Path, Path]:
    """Create a stub ``tracker`` binary that logs its arguments.

    Returns ``(stub_path, log_path)``. ``log_path`` is one line per
    invocation; each line is the space-joined argv (discuss <id> <msg>).
    The stub exits with ``exit_code``.
    """
    stub = tmp_path / "tracker-stub"
    log = tmp_path / "tracker-stub.log"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$@" >> "{log}"\n'
        f"exit {exit_code}\n"
    )
    stub.chmod(0o755)
    return stub, log


# ---------------------------------------------------------------------------
# Arg parsing: --tracker-id must not break existing failure paths
# ---------------------------------------------------------------------------


class TestTrackerIdArgAccepted:
    """``--tracker-id WI-foo`` is a valid flag; existing paths unchanged."""

    def test_protected_branch_exit_with_tracker_id(self, tmp_path: Path) -> None:
        """Running from dev still exits 1 when --tracker-id is supplied."""
        fake = _init_fake_repo(tmp_path, branch="dev")
        sentinel = tmp_path / "sentinel.json"
        result = _run_autopr(
            fake,
            "--tracker-id",
            "WI-foo-bar-baz-quux-fuzz-fizz-buzz-barn",
            sentinel=sentinel,
            extra_env={"HG_GITHUB_TOKEN": "t"},
        )
        assert result.returncode == 1, result.stdout + result.stderr

    def test_simulated_outage_with_tracker_id_queues_vpr(self, tmp_path: Path) -> None:
        """AUTO_PR_SIMULATE_OUTAGE + --tracker-id still queues a vPR.

        The tracker-discuss helper must NOT fire on the vPR-queue path
        because no merge happened yet. The stub log must remain empty.
        """
        fake = _init_fake_repo(tmp_path, branch="feature")
        sentinel = tmp_path / "sentinel.json"
        stub, log = _make_tracker_stub(tmp_path)
        result = _run_autopr(
            fake,
            "--tracker-id",
            "WI-foo-bar-baz-quux-fuzz-fizz-buzz-barn",
            sentinel=sentinel,
            extra_env={
                "HG_GITHUB_TOKEN": "t",
                "AUTO_PR_SIMULATE_OUTAGE": "1",
                "AUTO_PR_SKIP_MANIFEST": "1",
                "AUTOPR_TRACKER_CMD": str(stub),
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (fake / ".git" / "PR_QUEUE").exists()
        # Helper must not have been invoked — no merge happened.
        assert not log.exists() or log.read_text() == "", (
            f"tracker-discuss helper fired on a vPR-queue path: {log.read_text()}"
        )

    def test_missing_tracker_id_value_errors(self, tmp_path: Path) -> None:
        """``--tracker-id`` with no following value should fail loudly, not silently."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--tracker-id",  # no value
            extra_env={"HG_GITHUB_TOKEN": "t"},
        )
        # Any non-zero exit is acceptable — the behavior we're ruling out is
        # silently treating the next positional arg as a tracker ID.
        assert result.returncode != 0, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# Helper function in isolation (via AUTOPR_SOURCE_ONLY)
# ---------------------------------------------------------------------------


def _invoke_helper(
    *,
    tracker_id: str,
    pr_num: str,
    merged_sha: str,
    tracker_cmd: str,
    cwd: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Source auto-pr with AUTOPR_SOURCE_ONLY=1, then invoke the helper.

    ``cwd`` is required, and is a directory of the test's own (``tmp_path``),
    never the checkout the tests run from: sourcing auto-pr resolves
    ``REPO_ROOT`` from the working directory, reads that root's ``.env``,
    and refuses a linked worktree before the source-only return, so a helper
    run from the checkout would read its secrets file and fail whenever the
    suite runs in a worktree."""
    env = without_network(dict(os.environ))
    for k in (
        "HG_GITHUB_TOKEN", "HG_GITHUB_USER", "HYPERGUMBO_FORGE_BACKEND",
        "SELFHOSTED_FORGEJO_USER", "SELFHOSTED_FORGEJO_TOKEN",
    ):
        env.pop(k, None)
    env["AUTOPR_SOURCE_ONLY"] = "1"
    env["AUTOPR_TRACKER_CMD"] = tracker_cmd
    if extra_env:
        env.update(extra_env)
    script = (
        f'source "{AUTO_PR_PATH}"\n'
        f'_autopr_append_tracker_discussion '
        f'"{tracker_id}" "{pr_num}" "{merged_sha}"\n'
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd),
    )


class TestHelperBehavior:
    """``_autopr_append_tracker_discussion`` behavior in isolation."""

    def test_calls_tracker_with_expected_message(self, tmp_path: Path) -> None:
        stub, log = _make_tracker_stub(tmp_path)
        result = _invoke_helper(
            tracker_id="WI-foo-bar-baz-quux-fuzz-fizz-buzz-barn",
            pr_num="2789",
            merged_sha="abcdef1234567890",
            tracker_cmd=str(stub),
            cwd=tmp_path,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert log.exists(), "tracker stub was not called"
        logged = log.read_text().strip()
        # Expected shape: `discuss WI-foo... Merged as PR #2789, dev SHA abcdef123456.`
        assert logged.startswith("discuss WI-foo-bar-baz-quux-fuzz-fizz-buzz-barn"), logged
        assert "PR #2789" in logged
        # Short SHA — 12 chars is the conventional auto-pr length.
        assert "abcdef123456" in logged
        assert "dev SHA" in logged

    def test_empty_tracker_id_is_noop(self, tmp_path: Path) -> None:
        stub, log = _make_tracker_stub(tmp_path)
        result = _invoke_helper(
            tracker_id="",
            pr_num="2789",
            merged_sha="abcdef1234567890",
            tracker_cmd=str(stub),
            cwd=tmp_path,
        )
        assert result.returncode == 0
        assert not log.exists() or log.read_text() == "", (
            "helper invoked tracker even though tracker_id was empty"
        )

    def test_tolerates_tracker_failure(self, tmp_path: Path) -> None:
        """A failing tracker binary must not break auto-pr."""
        stub, log = _make_tracker_stub(tmp_path, exit_code=1)
        result = _invoke_helper(
            tracker_id="WI-foo-bar-baz-quux-fuzz-fizz-buzz-barn",
            pr_num="2789",
            merged_sha="abcdef1234567890",
            tracker_cmd=str(stub),
            cwd=tmp_path,
        )
        # Helper returns 0 even when the underlying tracker call fails.
        assert result.returncode == 0, result.stdout + result.stderr
        assert log.exists(), "stub should still have been invoked"


# ---------------------------------------------------------------------------
# Structural: the helper is wired into all three merge-success sites
# ---------------------------------------------------------------------------


class TestWiring:
    """A single point of truth (the helper) is called from every merge site.

    We grep the script rather than running it end-to-end because the real
    merge paths require forge interaction. This test catches the class of
    bug where someone adds a new merge-success site and forgets to call
    the helper.
    """

    def test_helper_defined_once(self) -> None:
        content = AUTO_PR_PATH.read_text()
        defs = [
            line for line in content.splitlines()
            if "_autopr_append_tracker_discussion()" in line
        ]
        assert len(defs) == 1, f"helper must be defined exactly once, found {len(defs)}"

    # Window size for "is the helper called from the merge-success site?"
    # scans below. Comments and warnings between the marker and the call put
    # the call up to ~20 lines past the marker; 25 absorbs that plus modest
    # growth while still asserting the call is "near" the marker.
    _HELPER_CALL_WINDOW = 25

    def _merge_site_calls_helper(self, func_name: str) -> None:
        """Assert ``func_name``'s FINAL merge-success site calls the helper.

        Scoped to the function body (via the ``name() {`` … column-0 ``}``
        delimiters) so do_pr and flush_queue can't cross-match — both
        record the merged SHA via a ``_merged_sha`` local, so a line-window
        marker alone is ambiguous. The final site is distinguished from the
        recovery gates (which also set ``_autopr_state_final="merged"``) by the
        nearby ``_autopr_state_merged_sha=`` sentinel assignment, which only the
        final site has.
        """
        lines = AUTO_PR_PATH.read_text().splitlines()
        start = next(
            (i for i, ln in enumerate(lines) if ln.startswith(f"{func_name}() {{")),
            None,
        )
        assert start is not None, f"{func_name} not found"
        end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
        body = lines[start:end + 1]
        for i, line in enumerate(body):
            if '_autopr_state_final="merged"' in line and any(
                "_autopr_state_merged_sha=" in b for b in body[i:i + 8]
            ):
                window = "\n".join(body[i:i + self._HELPER_CALL_WINDOW])
                # WI-kifuh: the record is made through _autopr_finish_merged,
                # which owns the cleanup-then-record order.
                assert "_autopr_finish_merged" in window, (
                    f"{func_name} merge-success site does not call helper: {window}"
                )
                return
        pytest.fail(f"{func_name} merge-success marker not found")

    def test_helper_called_from_do_pr(self) -> None:
        """The do_pr merge-success site calls the helper."""
        self._merge_site_calls_helper("do_pr")

    def test_helper_called_from_flush_queue(self) -> None:
        """The flush_queue merge-success site calls the helper."""
        self._merge_site_calls_helper("flush_queue")


# ---------------------------------------------------------------------------
# WI-kifuh: the --tracker-id write runs OUTSIDE auto-pr's own PR_PENDING gate
# ---------------------------------------------------------------------------
#
# `tracker discuss` runs `_maybe_auto_sync`. With pending ops over the
# threshold, that waits up to 900 s for `.git/PR_PENDING` to clear, then
# SKIPS the sync. auto-pr is the process that clears the file, so a discuss
# call made while auto-pr still holds the gate stalls auto-pr for the full
# wait and then does not sync. auto-pr therefore records the merge only AFTER
# the post-merge cleanup has removed the gate, on all three merge-success
# paths, through one function that owns the order (`_autopr_finish_merged`).
#
# The tests below drive the REAL extracted functions against a real git repo
# and a tracker stub that records, at the instant it is called, whether
# PR_PENDING exists and what auto-sync threshold it was handed. Recording the
# gate's presence is the property itself: `_maybe_auto_sync` waits iff the
# file exists (tracker cli.py), so "absent when called" is "cannot wait".


_TID = "WI-foo-bar-baz-quux-fuzz-fizz-buzz-barn"
_SHA = "abcdef1234567890"


def _git_in(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, timeout=30,
    )


def _build_merged_repo(tmp_path: Path, *, collide: bool = False) -> Path:
    """A repo where auto-pr sits the instant after its merge has landed.

    feat/x's commit is already on origin/dev (the merge), PR_PENDING holds the
    PR number as auto-pr writes it, and a one-line vPR queue names feat/x for
    the flush path. ``collide=True`` dirties a file that differs between
    feat/x and dev, so the post-merge ``git checkout`` refuses -- the
    pending-``.ops`` shape that makes cleanup fail part-way.
    """
    repo = tmp_path / "work"
    server = tmp_path / "srv.git"
    repo.mkdir()
    subprocess.run(["git", "init", "--bare", "-q", "-b", "dev", str(server)],
                   check=True, capture_output=True, timeout=30)
    _git_in(repo, "init", "-q", "-b", "dev")
    for k, v in (("user.email", "t@example.invalid"), ("user.name", "t"),
                 ("commit.gpgsign", "false")):
        _git_in(repo, "config", k, v)
    (repo / "ops.txt").write_text("A\n")
    _git_in(repo, "add", "ops.txt")
    _git_in(repo, "commit", "-qm", "base")
    _git_in(repo, "remote", "add", "origin", str(server))
    _git_in(repo, "push", "-q", "origin", "dev")
    _git_in(repo, "checkout", "-qb", "feat/x")
    (repo / "ops.txt").write_text("B\n")
    _git_in(repo, "commit", "-qam", "feature")
    # The merge: feat/x lands on the server's dev.
    _git_in(repo, "push", "-q", "origin", "feat/x:dev")
    if collide:
        (repo / "ops.txt").write_text("C\n")
    (repo / ".git" / "PR_PENDING").write_text("123\n")
    (repo / ".git" / "PR_QUEUE").write_text('{"branch": "feat/x"}\n')
    return repo


def _gate_probe_stub(tmp_path: Path, repo: Path) -> tuple[Path, Path]:
    """A tracker stub logging ``<held|released> <threshold> <argv>``."""
    stub = tmp_path / "tracker-probe"
    log = tmp_path / "tracker-probe.log"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'if [ -e "{repo}/.git/PR_PENDING" ]; then g=held; else g=released; fi\n'
        f'echo "$g ${{TRACKER_AUTO_SYNC_THRESHOLD-unset}} $*" >> "{log}"\n'
    )
    stub.chmod(0o755)
    return stub, log


def _run_sourced(repo: Path, stub: Path, body: str) -> subprocess.CompletedProcess[str]:
    """Source auto-pr inside ``repo`` (so REPO_ROOT is the fixture) and run ``body``.

    cwd is the fixture, never the host checkout: sourcing runs ``load_env``,
    which would otherwise read the host repository's ``.env``.
    """
    env = {k: v for k, v in os.environ.items() if k not in (
        "HG_GITHUB_TOKEN", "HG_GITHUB_USER", "HYPERGUMBO_FORGE_BACKEND", "SELFHOSTED_FORGEJO_USER",
        "SELFHOSTED_FORGEJO_TOKEN", "TRACKER_AUTO_SYNC_THRESHOLD",
        "HG_GITHUB_TOKEN", "GITHUB_TOKEN",
    )}
    env["AUTOPR_SOURCE_ONLY"] = "1"
    env["AUTOPR_TRACKER_CMD"] = str(stub)
    script = (
        f'source "{AUTO_PR_PATH}"\n'
        f'TRACKER_ID="{_TID}"\n'
        f"{body}\n"
        'echo "TAIL-RC=$?"\n'
    )
    return subprocess.run(
        ["bash", "-c", script], cwd=str(repo), capture_output=True, text=True,
        stdin=subprocess.DEVNULL, env=env, timeout=90,
    )


class TestRecordRunsOutsideGate:
    """WI-kifuh: the merge is recorded only after PR_PENDING is gone."""

    def test_control_old_order_records_inside_the_gate(self, tmp_path: Path) -> None:
        """Non-vacuity floor: the fixture's gate is up when the tail starts.

        The reversed order (record, then clean up) must be observed as
        ``held`` by the probe. Without this a ``released`` below could mean
        the fixture never raised the gate at all.
        """
        repo = _build_merged_repo(tmp_path)
        stub, log = _gate_probe_stub(tmp_path, repo)
        r = _run_sourced(repo, stub, (
            'TRACKER_AUTO_SYNC_THRESHOLD=80 "$AUTOPR_TRACKER_CMD" discuss "$TRACKER_ID" x\n'
            'cleanup_local feat/x dev'
        ))
        assert "TAIL-RC=0" in r.stdout, r.stdout + r.stderr
        assert log.read_text().split()[0] == "held"

    def test_do_pr_tail_records_after_gate_released(self, tmp_path: Path) -> None:
        """do_pr / already-merged shape: cleanup_local, then the record."""
        repo = _build_merged_repo(tmp_path)
        stub, log = _gate_probe_stub(tmp_path, repo)
        r = _run_sourced(repo, stub, (
            f'_autopr_finish_merged "$TRACKER_ID" 123 {_SHA} '
            'cleanup_local feat/x dev'
        ))
        assert "TAIL-RC=0" in r.stdout, r.stdout + r.stderr
        lines = log.read_text().splitlines()
        assert len(lines) == 1, lines
        state, threshold, *argv = lines[0].split()
        # released: _maybe_auto_sync has no file to wait on. unset: the write
        # was NOT handed a disabled auto-sync -- it can sync normally.
        assert (state, threshold) == ("released", "unset"), lines[0]
        assert argv[:2] == ["discuss", _TID]
        assert "PR #123" in lines[0] and _SHA[:12] in lines[0]
        assert not (repo / ".git" / "PR_PENDING").exists()

    def test_flush_tail_records_after_gate_released(self, tmp_path: Path) -> None:
        """flush_queue shape: _autopr_flush_cleanup, then the record."""
        repo = _build_merged_repo(tmp_path)
        stub, log = _gate_probe_stub(tmp_path, repo)
        r = _run_sourced(repo, stub, (
            f'_autopr_finish_merged "$TRACKER_ID" 123 {_SHA} '
            '_autopr_flush_cleanup dev'
        ))
        assert "TAIL-RC=0" in r.stdout, r.stdout + r.stderr
        assert log.read_text().split()[:2] == ["released", "unset"]
        assert not (repo / ".git" / "PR_QUEUE").exists(), "flush cleanup did not run"

    def test_record_still_runs_when_cleanup_fails(self, tmp_path: Path) -> None:
        """A cleanup whose checkout fails (dirty .ops) must not lose the record.

        cleanup_local removes the gate as its FIRST step, so even a failed
        checkout leaves the record ungated; the INV-rahib boundary keeps the
        tail's exit 0.
        """
        repo = _build_merged_repo(tmp_path, collide=True)
        stub, log = _gate_probe_stub(tmp_path, repo)
        r = _run_sourced(repo, stub, (
            f'_autopr_finish_merged "$TRACKER_ID" 123 {_SHA} '
            'cleanup_local feat/x dev'
        ))
        assert "TAIL-RC=0" in r.stdout, r.stdout + r.stderr
        # Reach first: the checkout really refused. (Not the boundary's
        # "housekeeping failed" line: inside `_autopr_post_merge`'s `if !`,
        # bash switches `set -e` off for the whole callee, so a failed
        # checkout does not abort cleanup_local and that line never prints.)
        assert "would be overwritten by checkout" in r.stderr, (
            "fixture no longer makes cleanup fail; this test would be vacuous"
        )
        assert log.read_text().split()[:2] == ["released", "unset"]

    def test_record_inside_a_held_gate_does_not_wait(self, tmp_path: Path) -> None:
        """Belt and braces: if the helper is ever reached with the gate up,
        it records with auto-sync disabled (returns at once) and says so,
        instead of handing the tracker a 900 s wait on its own caller."""
        repo = _build_merged_repo(tmp_path)
        stub, log = _gate_probe_stub(tmp_path, repo)
        r = _run_sourced(repo, stub, (
            f'_autopr_append_tracker_discussion "$TRACKER_ID" 123 {_SHA}'
        ))
        assert "TAIL-RC=0" in r.stdout, r.stdout + r.stderr
        assert log.read_text().split()[:2] == ["held", "0"]
        assert "WI-kifuh" in r.stderr, r.stderr


class TestSingleRecordSite:
    """The order lives in ONE function; every merge site goes through it."""

    @staticmethod
    def _code_lines() -> list[str]:
        return [
            ln for ln in AUTO_PR_PATH.read_text().splitlines()
            if not ln.lstrip().startswith("#")
        ]

    def test_helper_is_called_only_from_finish_merged(self) -> None:
        lines = self._code_lines()
        calls = [
            i for i, ln in enumerate(lines)
            if "_autopr_append_tracker_discussion" in ln
            and "_autopr_append_tracker_discussion()" not in ln
        ]
        assert len(calls) == 1, [lines[i] for i in calls]
        start = next(i for i, ln in enumerate(lines)
                     if ln.startswith("_autopr_finish_merged() {"))
        end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
        assert start < calls[0] < end, "the record is made outside _autopr_finish_merged"

    @pytest.mark.parametrize("func, cleanup", [
        ("do_pr", "cleanup_local"),
        ("flush_queue", "_autopr_flush_cleanup"),
        ("_autopr_handle_already_merged", "cleanup_local"),
    ])
    def test_merge_site_uses_finish_merged(self, func: str, cleanup: str) -> None:
        lines = self._code_lines()
        start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{func}() {{"))
        end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
        # Join backslash continuations so a call split over lines reads as one.
        body = "\n".join(lines[start:end]).replace("\\\n", " ")
        assert re.search(
            rf'_autopr_finish_merged\s+"\$TRACKER_ID".*\s{cleanup}\s', body,
        ), f"{func} does not route its {cleanup} + record through _autopr_finish_merged"
        # No direct cleanup call left beside it, gated or not.
        assert not re.search(rf"_autopr_post_merge\s+{cleanup}\s", body), (
            f"{func} still calls {cleanup} outside _autopr_finish_merged"
        )
