# SPDX-License-Identifier: AGPL-3.0-or-later
"""Behavioral tests for how ``scripts/auto-pr`` pushes and opens a pull request.

A push to GitHub opens no pull request, so auto-pr does it in two steps
(``_autopr_github_push_create``): a plain branch push, then ``create_pr``
through the forge library, reusing an open pull request for the branch if
there is one. The same helper serves a direct run and a flush of the offline
queue. On a CI run that never starts, the pull request is closed and reopened
to trigger a new one; after a rebase the head is pushed with
``--force-with-lease``; and after the merge the merged tip is fetched, because
a rebase merge gives the commits new ids.

The real script runs as a subprocess behind the harness's fake ``curl``. The
push itself is replaced by the ``AUTO_PR_SIMULATE_GH_PUSH`` seam. The last
class reads the script's text for the wiring no run here reaches. Bash
contributes no Python coverage.
"""

from __future__ import annotations

import json
import re
import subprocess

from _forge_github_harness import (
    REPO_ROOT,
    bindir_with_fakes,
    calls,
    fake_repo,
    run_script,
)

AUTO_PR = REPO_ROOT / "scripts" / "auto-pr"

_BASE_ENV = {"AUTO_PR_SKIP_MANIFEST": "1"}


class TestDoPrGitHubPush:
    def test_push_create_identifies_pr_no_vpr(self, tmp_path):
        repo = fake_repo(tmp_path, "https://github.com/test/repo.git", branch="feature")
        bindir = bindir_with_fakes(tmp_path)
        r, logs = run_script(
            AUTO_PR, repo, ("--foreground", "--title", "fix: x", "--description", "y"),
            fixtures=[
                {"match": "POST", "code": 201, "body": json.dumps({"number": 7777})},
                {"match": "GET", "code": 200, "body": "[]"},
            ],
            env=dict(_BASE_ENV, AUTO_PR_SIMULATE_GH_PUSH="ok"),
            bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "github push identified PR #7777" in r.stdout
        assert not (repo / ".git" / "PR_QUEUE").exists()
        posts = [c for c in calls(logs["curl"]) if c["method"] == "POST"]
        assert posts and "api.github.com/repos/test/repo/pulls" in posts[0]["url"]

    def test_push_failure_queues_vpr(self, tmp_path):
        repo = fake_repo(tmp_path, "https://github.com/test/repo.git", branch="feature")
        bindir = bindir_with_fakes(tmp_path)
        r, _ = run_script(
            AUTO_PR, repo, ("--foreground", "--title", "fix: x", "--description", "y"),
            fixtures=[{"match": "GET", "code": 200, "body": "[]"}],
            env=dict(_BASE_ENV, AUTO_PR_SIMULATE_GH_PUSH="fail"),
            bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert (repo / ".git" / "PR_QUEUE").exists()


class TestFlushQueueGitHubPush:
    def test_flush_identifies_pr_no_parse_abort(self, tmp_path):
        # Regression for the set -o pipefail abort: on github, flush's
        # identification consumed parse_pr_from_push("") — which returns
        # non-zero on no match — killing the script. The github arm must
        # consume FALLBACK_PR_NUM instead.
        repo = fake_repo(tmp_path, "https://github.com/test/repo.git", branch="feature")
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
        ).stdout.strip()
        queue = {
            "vpr": 1, "branch": "feature", "base": "dev",
            "title": "t: x", "desc": "d", "sha": head,
            "ts": "2026-01-01T00:00:00+00:00",
        }
        (repo / ".git" / "PR_QUEUE").write_text(json.dumps(queue) + "\n")
        bindir = bindir_with_fakes(tmp_path)
        r, _ = run_script(
            AUTO_PR, repo, ("flush",),
            fixtures=[
                {"match": "POST", "code": 201, "body": json.dumps({"number": 55})},
                {"match": "GET", "code": 200, "body": "[]"},
            ],
            env=dict(_BASE_ENV, AUTO_PR_SIMULATE_GH_PUSH="ok"),
            bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        # Reaching this line means we got PAST the identification block.
        assert "Created PR #55 (contains 1 vPRs)" in r.stdout
        assert "flush identified PR #55" in r.stdout


def _extract_func(name: str, path=None) -> str:
    text = (path or AUTO_PR).read_text()
    m = re.search(rf"^{name}\(\) \{{.*?^\}}", text, re.M | re.S)
    assert m, f"function {name} not found in {path or AUTO_PR}"
    return m.group(0)


def _pr_web_url() -> str:
    # Taken from the library, its one home: auto-pr and merge-pr both call it.
    fn = _extract_func("pr_web_url", path=REPO_ROOT / "scripts/lib/forgejo-api.sh")
    r = subprocess.run(
        ["bash", "-c", fn + "\nREPO_SLUG=o/r\npr_web_url 5\n"],
        capture_output=True, text=True,
    )
    return r.stdout.strip()


class TestPrWebUrl:
    def test_the_link_is_githubs_pull_singular(self):
        assert _pr_web_url() == "https://github.com/o/r/pull/5"


class TestStructuralGates:
    """The wiring no run in this file reaches, read from the script's text
    (bash has no coverage gate): the push sites, the reopen on a stuck run,
    the forced push after a rebase, and the merged tip in the sentinel."""

    def test_helpers_present(self):
        text = AUTO_PR.read_text()
        assert "_autopr_github_push_create() {" in text
        # ``pr_web_url`` has one home, the shared library: a private copy in
        # one script and a literal link in another can disagree.
        assert "_autopr_pr_web_url" not in text, (
            "the private copy is back; it belongs in scripts/lib/forgejo-api.sh"
        )
        lib = (REPO_ROOT / "scripts" / "lib" / "forgejo-api.sh").read_text()
        assert "pr_web_url() {" in lib

    def test_no_script_writes_a_pull_request_link_by_hand(self):
        """A printed link is checked by nothing, so it is built in one place:
        the scripts call ``pr_web_url`` and spell no ``/pull/`` link themselves."""
        for name in ("auto-pr", "merge-pr"):
            text = (REPO_ROOT / "scripts" / name).read_text()
            assert "$REPO_SLUG/pull" not in text, (
                f"scripts/{name} spells a pull request link; call pr_web_url instead"
            )

    def test_do_pr_and_flush_gate_github_push(self):
        text = AUTO_PR.read_text()
        # Both primary pushes route through the github helper.
        assert text.count('_autopr_github_push_create "$push_remote"') == 2

    def test_recovery_and_force_push_gated(self):
        text = AUTO_PR.read_text()
        # A run that never started: the pull request is closed, then reopened.
        assert text.count("""api_patch "$API_BASE/pulls/$PR_NUM" '{"state": "open"}'""") == 2
        # After a rebase the head is pushed with a lease, never a bare force.
        assert "push origin \"HEAD:refs/heads/$BRANCH\" --force-with-lease" in text

    def test_merged_sha_recaptured_for_github(self):
        text = AUTO_PR.read_text()
        assert text.count('rev-parse --verify "origin/$BASE_BRANCH^{commit}" 2>/dev/null || echo "$LOCAL_SHA"') == 1
        assert text.count('rev-parse --verify "origin/$base_branch^{commit}" 2>/dev/null || echo "$tip_sha"') == 1
        # Both do_pr AND flush_queue recapture the merged SHA (not LOCAL_SHA/tip_sha).
        assert text.count('_autopr_state_merged_sha="$_merged_sha"') == 2
