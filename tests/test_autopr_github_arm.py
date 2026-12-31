# SPDX-License-Identifier: AGPL-3.0-or-later
"""Behavioral tests for how ``scripts/auto-pr`` pushes and opens a pull request.

A push to GitHub opens no pull request, so auto-pr does it in two steps
(``_autopr_github_push_create``): a plain branch push, then ``create_pr``
through the forge library, reusing an open pull request for the branch if
there is one. A push or a create that fails ends the run: nothing is queued
for later. On a CI run that never starts, the pull request is closed and reopened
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

    def test_a_push_that_fails_ends_the_run_and_queues_nothing(self, tmp_path):
        repo = fake_repo(tmp_path, "https://github.com/test/repo.git", branch="feature")
        bindir = bindir_with_fakes(tmp_path)
        r, _ = run_script(
            AUTO_PR, repo, ("--foreground", "--title", "fix: x", "--description", "y"),
            fixtures=[{"match": "GET", "code": 200, "body": "[]"}],
            env=dict(_BASE_ENV, AUTO_PR_SIMULATE_GH_PUSH="fail",
                     AUTOPR_RESULT_FILE=str(tmp_path / "result.json")),
            bindir=bindir,
        )
        assert r.returncode == 1, r.stdout + r.stderr
        assert "GitHub push/PR-create failed. Nothing is queued" in r.stdout
        assert "the commits are on the local\n   branch feature" in r.stdout
        assert json.loads((tmp_path / "result.json").read_text())["final_state"] == (
            "failed_remote_unavailable")
        assert not (repo / ".git" / "PR_QUEUE").exists()
        assert not (repo / ".git" / "PR_PENDING").exists()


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

    def test_the_push_goes_through_the_one_helper(self):
        text = AUTO_PR.read_text()
        assert text.count('_autopr_github_push_create "$push_remote"') == 1

    def test_recovery_and_force_push_gated(self):
        text = AUTO_PR.read_text()
        # A run that never started: the pull request is closed, then reopened.
        assert text.count("""api_patch "$API_BASE/pulls/$PR_NUM" '{"state": "open"}'""") == 2
        # After a rebase the head is pushed with a lease, never a bare force.
        assert "push origin \"HEAD:refs/heads/$BRANCH\" --force-with-lease" in text

    def test_merged_sha_recaptured_for_github(self):
        text = AUTO_PR.read_text()
        assert text.count('rev-parse --verify "origin/$BASE_BRANCH^{commit}" 2>/dev/null || echo "$LOCAL_SHA"') == 1
        # The sentinel gets the merged tip as fetched, not the commit that was pushed.
        assert text.count('_autopr_state_merged_sha="$_merged_sha"') == 1
