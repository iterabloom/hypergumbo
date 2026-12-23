# SPDX-License-Identifier: AGPL-3.0-or-later
"""A pull request into a branch other than dev or main (WI-hodah).

``scripts/auto-pr`` and ``scripts/smart-test`` treated every target as dev.
Opening a pull request that merged dev into a long-lived branch showed what
that costs: the test manifest was computed against a stale local copy of the
target, the pull request was closed and reopened three times waiting for a CI
run the workflow never starts for that target, and a moved target would have
had the merge branch rebased and pushed by force.

``scripts/lib/pr-target.sh`` answers the questions those steps now ask first.
The tests here run its functions in real git repositories, and check that the
two scripts ask them at the steps that matter. For dev and main every answer
is what the old code assumed.
"""

# covers: scripts/lib/pr-target.sh, scripts/auto-pr, scripts/smart-test, scripts/lib/forgejo-api.sh, .woodpecker/woodpecker.yml

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from _forge_github_harness import bindir_with_fakes, fake_repo, run_script

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "lib" / "pr-target.sh"
AUTO_PR = REPO_ROOT / "scripts" / "auto-pr"
SMART_TEST = REPO_ROOT / "scripts" / "smart-test"
FORGE_LIB = REPO_ROOT / "scripts" / "lib" / "forgejo-api.sh"
WORKFLOW = REPO_ROOT / ".woodpecker" / "woodpecker.yml"

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
    "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"),
}


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=_GIT_ENV, capture_output=True, text=True,
        check=True,
    )
    return done.stdout.strip()


def _lib(call: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run ``call`` in bash with the library sourced."""
    return subprocess.run(
        ["bash", "-c", f'source "{LIB}"; {call}'],
        cwd=cwd or REPO_ROOT, env=_GIT_ENV, capture_output=True, text=True,
        check=False,
    )


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def stale_target(tmp_path: Path) -> tuple[Path, str, str]:
    """A clone whose local ``topic`` is one commit behind ``origin/topic``,
    on a work branch started from the remote tip: (repo, stale, remote)."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q", "-b", "dev")
    _commit(upstream, "a")
    _git(upstream, "checkout", "-q", "-b", "topic")
    stale = _commit(upstream, "b")
    repo = tmp_path / "repo"
    _git(tmp_path, "clone", "-q", str(upstream), str(repo))
    _git(repo, "checkout", "-q", "topic")
    remote = _commit(upstream, "c")
    _git(repo, "fetch", "-q", "origin")
    _git(repo, "checkout", "-q", "-b", "work", "origin/topic")
    _commit(repo, "d")
    assert _git(repo, "rev-parse", "topic") == stale
    return repo, stale, remote


# ── the name and the ref ──────────────────────────────────────────────────


@pytest.mark.parametrize(("given", "name"), [
    ("dev", "dev"),
    ("origin/dev", "dev"),
    ("refs/heads/team/feat/x", "team/feat/x"),
    ("refs/remotes/origin/team/feat/x", "team/feat/x"),
    ("team/feat/x", "team/feat/x"),
])
def test_the_target_name_drops_a_remote_or_ref_prefix(given: str, name: str) -> None:
    assert _lib(f'pr_target_name "{given}"').stdout.strip() == name


def test_the_base_ref_is_the_remote_branch_not_a_stale_local_copy(
    stale_target: tuple[Path, str, str],
) -> None:
    repo, stale, remote = stale_target
    ref = _lib('pr_target_remote_ref "topic"', repo).stdout.strip()
    assert ref == "origin/topic"
    assert _git(repo, "merge-base", "HEAD", ref) == remote
    # What the bare name gave: the stale local branch.
    assert _git(repo, "merge-base", "HEAD", "topic") == stale


def test_the_base_ref_is_the_name_as_given_where_there_is_no_remote_branch(
    stale_target: tuple[Path, str, str],
) -> None:
    repo, _, _ = stale_target
    assert _lib('pr_target_remote_ref "work"', repo).stdout.strip() == "work"
    assert _lib('pr_target_remote_ref "origin/topic"', repo).stdout.strip() == "origin/topic"


@pytest.mark.parametrize(("given", "trunk"), [
    ("dev", True), ("main", True), ("origin/dev", True),
    ("develop", False), ("team/feat/x", False), ("release/1.x", False),
])
def test_dev_and_main_are_the_trunk(given: str, trunk: bool) -> None:
    assert (_lib(f'pr_target_is_trunk "{given}"').returncode == 0) is trunk


# ── does CI build pull requests into the target ───────────────────────────


def _ci_built(target: str, workflow: Path) -> bool:
    return _lib(f'pr_target_ci_built "{target}" "{workflow}"').returncode == 0


def test_the_shipped_workflow_builds_dev_and_main_and_no_other_target() -> None:
    assert _ci_built("dev", WORKFLOW)
    assert _ci_built("main", WORKFLOW)
    assert _ci_built("origin/dev", WORKFLOW)
    assert not _ci_built("team/feat/long-lived", WORKFLOW)


@pytest.mark.parametrize(("when", "target", "built"), [
    ("when:\n  - event: [push, pull_request]\n    branch: [main, dev]\n", "dev", True),
    ("when:\n  - event: [push, pull_request]\n    branch: [main, dev]\n", "x", False),
    # A scalar, a block list, a glob.
    ("when:\n  - event: pull_request\n    branch: dev\n", "dev", True),
    ("when:\n  - event: pull_request\n    branch: dev\n", "main", False),
    ("when:\n  - event: pull_request\n    branch:\n      - main\n      - dev\n", "dev", True),
    ("when:\n  - event: pull_request\n    branch:\n      - main\n      - dev\n", "x", False),
    ("when:\n  - event: pull_request\n    branch: 'release/*'\n", "release/1.x", True),
    # Pushes limited to the trunk, pull requests built for any target.
    ("when:\n  - event: push\n    branch: [main, dev]\n  - event: pull_request\n", "x", True),
    # An entry for pushes alone says nothing of pull requests.
    ("when:\n  - event: push\n    branch: [x]\n", "x", False),
    # No filter at all.
    ("steps:\n  a:\n    image: b\n", "x", True),
])
def test_the_workflows_branch_filter_decides(
    tmp_path: Path, when: str, target: str, built: bool,
) -> None:
    workflow = tmp_path / "w.yml"
    workflow.write_text("# c\n" + when + "clone:\n  git:\n    image: g\n", encoding="utf-8")
    assert _ci_built(target, workflow) is built


def test_a_workflow_that_cannot_be_read_is_not_read_as_no_ci(tmp_path: Path) -> None:
    assert _ci_built("x", tmp_path / "absent.yml")


# ── a branch that holds a merge commit ────────────────────────────────────


def test_a_merge_commit_since_the_base_is_seen(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    _commit(repo, "a")
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "b")
    _git(repo, "checkout", "-q", "dev")
    _commit(repo, "c")
    _git(repo, "checkout", "-q", "-b", "linear")
    _commit(repo, "d")
    assert _lib('pr_branch_has_merges "dev"', repo).returncode == 1
    _git(repo, "checkout", "-q", "-b", "merged", "dev")
    _git(repo, "merge", "-q", "--no-ff", "-m", "m", "side")
    assert _lib('pr_branch_has_merges "dev"', repo).returncode == 0


# ── the scripts ask ───────────────────────────────────────────────────────


def _body(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_smart_test_takes_its_base_from_the_remote_branch() -> None:
    body = _body(SMART_TEST)
    load = body.index('lib/pr-target.sh"')
    normalised = body.index('BASE_BRANCH="$(pr_target_remote_ref "$BASE_BRANCH")"')
    first_use = body.index("start_graph_rebuild() {")
    assert load < normalised < first_use


def test_auto_pr_hands_the_manifest_run_the_remote_base() -> None:
    body = _body(AUTO_PR)
    assert re.search(
        r'BASE_BRANCH="\$\(pr_target_remote_ref "\$BASE_BRANCH"\)" \\?\s*'
        r'"\$SCRIPT_DIR/smart-test" --manifest', body)


def test_auto_pr_does_not_amend_a_merge_commit_with_the_manifest() -> None:
    body = _body(AUTO_PR)
    refresh = body[body.index("Manifest updated"):body.index("Manifest up to date")]
    assert "_autopr_head_is_merge" in refresh
    assert "ci: test manifest refreshed by auto-pr" in refresh


def test_auto_pr_rebases_no_branch_that_holds_a_merge_commit() -> None:
    body = _body(AUTO_PR)
    block = body[body.index("proactive rebase if"):]
    block = block[:block.index("git rebase")]
    assert 'pr_branch_has_merges "origin/$BASE_BRANCH"' in block
    lib = _body(FORGE_LIB)
    local = lib[:lib.index('git rebase "origin/$base_branch" --quiet')]
    # Before the tracker-data backup the rebase needs, so a refusal leaves
    # nothing to restore.
    backup = local.rindex("ops_backup=$(mktemp")
    assert 'pr_branch_has_merges "origin/$base_branch"' in local[backup - 1200:backup]


def test_auto_pr_stops_before_the_ci_poll_for_a_target_outside_the_trunk() -> None:
    body = _body(AUTO_PR)
    # In do_pr (the queue-flush path, earlier in the file, polls too).
    do_pr = body[body.index("\ndo_pr() {"):]
    stop = do_pr.index("_autopr_finish_outside_trunk ")
    poll = do_pr.index('echo "⏳ Polling CI Status..."')
    hung = do_pr.index("Hung-run retry")
    assert stop < poll < hung
    finish = body[body.index("_autopr_finish_outside_trunk() {"):]
    finish = finish[:finish.index("\n}\n")]
    # It reports, and neither closes, reopens nor merges.
    assert '"state"' not in finish
    assert "do_merge" not in finish
    assert "no CI for this target" in finish


def test_the_scheduled_gate_is_asked_only_for_the_trunk() -> None:
    body = _body(AUTO_PR)
    call = body.index('_scheduled_run_gate "$BASE_BRANCH"')
    assert "pr_target_is_trunk" in body[call - 400:call]


def test_no_message_calls_another_target_dev() -> None:
    body = _body(AUTO_PR)
    assert "dev advanced during CI poll" not in body
    assert "$BASE_BRANCH advanced during CI poll" in body


# ── a run against a target outside the trunk says what it will do ──────────

_BASE_ENV = {
    "FORGEJO_USER": "u",
    "AUTO_PR_SKIP_MANIFEST": "1",
    "HYPERGUMBO_FORGE_BACKEND": "github",
    "AUTO_PR_SIMULATE_GH_PUSH": "ok",
}
_FIXTURES = [
    {"match": "POST", "code": 201, "body": '{"number": 7777}'},
    {"match": "GET", "code": 200, "body": "[]"},
]


def _run_auto_pr(tmp_path: Path, **env: str) -> str:
    repo = fake_repo(tmp_path, "https://github.com/test/repo.git", branch="feature")
    done, _ = run_script(
        AUTO_PR, repo, ("--foreground", "--title", "fix: x", "--description", "y"),
        fixtures=_FIXTURES, env=dict(_BASE_ENV, **env),
        bindir=bindir_with_fakes(tmp_path),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def test_a_run_into_another_branch_says_it_will_not_merge(tmp_path: Path) -> None:
    out = _run_auto_pr(tmp_path, BASE_BRANCH="team/feat/long-lived")
    assert "feature → team/feat/long-lived" in out
    assert "is not dev or main" in out
    assert "does not merge, rebase, close or re-push" in out


def test_a_run_into_dev_says_nothing_new(tmp_path: Path) -> None:
    out = _run_auto_pr(tmp_path)
    assert "feature → dev" in out
    assert "is not dev or main" not in out
    assert "no CI" not in out
