# SPDX-License-Identifier: AGPL-3.0-or-later
"""A pull request into a branch other than dev or main (WI-hodah).

Some steps of the pull-request tooling are right only for a linear branch
that merges into dev or main. Run for a long-lived target, they do harm: a
test manifest computed against a stale local copy of the target covers the
wrong diff; a pull request is closed and reopened waiting for a CI run the
workflow never starts for that target; and a rebase onto a target that moved,
pushed by force, flattens a branch that holds a merge commit.

``scripts/lib/pr-target.sh`` answers the questions those steps ask first. The
tests here run its functions in real git repositories, and check that
``auto-pr``, ``smart-test``, ``merge-pr`` and ``lib/forgejo-api.sh`` ask them
at the steps that matter, and that a run into dev keeps the trunk flow.
"""

# covers: scripts/lib/pr-target.sh, scripts/auto-pr, scripts/merge-pr, scripts/smart-test, scripts/lib/forgejo-api.sh, .woodpecker/woodpecker.yml

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from _forge_github_harness import bindir_with_fakes, calls, fake_repo, run_script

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
    # The bare name gives the stale local branch.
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


# ── the rest of the tooling: the queue, merge-pr, the cleanup, tracker data ──

_OPS = ".agent/tracker-workspace/.ops/.WI-a.ops"


def _auto_pr_fn(call: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Source auto-pr without running it, then run ``call`` in ``cwd``."""
    full = dict(_GIT_ENV, AUTOPR_SOURCE_ONLY="1", **env)
    return subprocess.run(
        ["bash", "-c", f'source "{AUTO_PR}"\n{call}\n'],
        cwd=cwd, env=full, capture_output=True, text=True, check=False,
    )


def _write(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit_file(repo: Path, name: str, text: str) -> str:
    _write(repo, name, text)
    _git(repo, "add", "-f", name)
    _git(repo, "commit", "-q", "-m", f"{name}: {text.strip()}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def tracked(tmp_path: Path) -> tuple[Path, Path]:
    """(upstream, clone): dev carries one tracker op log; ``topic`` is a
    long-lived branch one commit past dev."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q", "-b", "dev")
    _commit_file(upstream, _OPS, "1\n")
    _git(upstream, "checkout", "-q", "-b", "topic")
    _commit_file(upstream, "topic.txt", "t\n")
    _git(upstream, "checkout", "-q", "dev")
    repo = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(upstream), str(repo))
    return upstream, repo


def test_tracker_data_a_branch_committed_is_taken_out_of_its_pull_request(
    tracked: tuple[Path, Path],
) -> None:
    _, repo = tracked
    _git(repo, "checkout", "-q", "-b", "work")
    _write(repo, "code.txt", "c\n")
    _write(repo, _OPS, "1\n2\n")
    _write(repo, ".agent/tracker-workspace/.ops/.WI-new.ops", "n\n")
    _git(repo, "add", "-f", "code.txt", _OPS, ".agent/tracker-workspace/.ops/.WI-new.ops")
    _git(repo, "commit", "-q", "-m", "work with tracker data")
    done = _auto_pr_fn('_autopr_exclude_tracker_ops "dev" "PR"', repo)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Excluding tracker ops" in done.stdout
    # The commit carries the base's copy and not the new log; the code stays.
    assert _git(repo, "show", f"HEAD:{_OPS}") == "1"
    assert _git(repo, "ls-tree", "-r", "--name-only", "HEAD").count(".WI-new.ops") == 0
    assert _git(repo, "show", "HEAD:code.txt") == "c"
    # The working tree keeps what was appended: it flows through tracker sync.
    assert (repo / _OPS).read_text(encoding="utf-8") == "1\n2\n"


def test_a_last_commit_of_tracker_data_alone_is_refused_not_emptied(
    tracked: tuple[Path, Path],
) -> None:
    _, repo = tracked
    _git(repo, "checkout", "-q", "-b", "work")
    _commit_file(repo, "code.txt", "c\n")
    head = _commit_file(repo, _OPS, "1\n2\n")
    done = _auto_pr_fn('_autopr_exclude_tracker_ops "dev" "PR"', repo)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "holds tracker ops and nothing else" in done.stdout
    assert _git(repo, "rev-parse", "HEAD") == head


def test_tracker_data_is_not_reverted_to_a_stale_local_copy_of_the_target(
    tracked: tuple[Path, Path],
) -> None:
    upstream, repo = tracked
    stale = _git(repo, "rev-parse", "dev")
    _commit_file(upstream, _OPS, "1\n2\n")
    _git(repo, "fetch", "-q", "origin")
    _git(repo, "checkout", "-q", "-b", "work", "origin/dev")
    head = _commit_file(repo, "code.txt", "c\n")
    assert _git(repo, "rev-parse", "dev") == stale
    done = _auto_pr_fn('_autopr_exclude_tracker_ops "dev" "PR"', repo)
    assert done.returncode == 0, done.stdout + done.stderr
    # Against local dev the log differs; against the branch's own base it does
    # not. Nothing is amended, and the commit keeps the newer log.
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "show", f"HEAD:{_OPS}") == "1\n2"


def test_tracker_data_a_merge_brought_in_stays_in_the_merge(
    tracked: tuple[Path, Path],
) -> None:
    upstream, repo = tracked
    _commit_file(upstream, _OPS, "1\n2\n")
    _git(repo, "fetch", "-q", "origin")
    _git(repo, "checkout", "-q", "-b", "merge-dev", "origin/topic")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge dev into topic", "origin/dev")
    head = _git(repo, "rev-parse", "HEAD")
    done = _auto_pr_fn('_autopr_exclude_tracker_ops "topic" "PR"', repo)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "show", f"HEAD:{_OPS}") == "1\n2"


def test_both_exclusion_sites_use_the_one_function() -> None:
    body = _body(AUTO_PR)
    assert body.count('_autopr_exclude_tracker_ops "') >= 2
    # With its trailing slash this pathspec matches no file, so a site that
    # used it would exclude nothing.
    assert "'.agent/tracker*/.ops/'" not in body


def test_the_cleanup_after_a_merge_into_another_branch_never_checks_it_out(
    tracked: tuple[Path, Path],
) -> None:
    upstream, repo = tracked
    _git(repo, "branch", "topic", "origin/topic")
    stale = _git(repo, "rev-parse", "topic")
    _git(repo, "checkout", "-q", "-b", "work", "origin/topic")
    work = _commit_file(repo, "w.txt", "w\n")
    # A human merges work into topic upstream, with a merge commit.
    _git(upstream, "fetch", "-q", str(repo), "work")
    _git(upstream, "checkout", "-q", "topic")
    _git(upstream, "merge", "-q", "--no-ff", "-m", "Merge work", work)
    _git(upstream, "checkout", "-q", "dev")
    done = _auto_pr_fn('cleanup_local "work" "topic"', repo)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _git(repo, "branch", "--show-current") == "dev"
    assert "work" not in _git(repo, "branch", "--format=%(refname:short)").split()
    # The local copy of the target is brought up to the remote, not left stale.
    assert _git(repo, "rev-parse", "topic") == _git(repo, "rev-parse", "origin/topic") != stale


def test_the_cleanup_after_a_merge_into_dev_checks_dev_out_as_before(
    tracked: tuple[Path, Path],
) -> None:
    upstream, repo = tracked
    _git(repo, "checkout", "-q", "-b", "work")
    work = _commit_file(repo, "w.txt", "w\n")
    _git(upstream, "checkout", "-q", "--detach")
    _git(repo, "push", "-q", "origin", f"{work}:refs/heads/dev")
    _git(upstream, "checkout", "-q", "dev")
    done = _auto_pr_fn('cleanup_local "work" "dev"', repo)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _git(repo, "branch", "--show-current") == "dev"
    assert _git(repo, "rev-parse", "dev") == work
    assert "work" not in _git(repo, "branch", "--format=%(refname:short)").split()


def test_a_pull_request_into_another_branch_is_never_queued(tmp_path: Path) -> None:
    repo = fake_repo(tmp_path, "https://github.com/test/repo.git", branch="feature")
    done, _ = run_script(
        AUTO_PR, repo, ("--foreground", "--title", "fix: x", "--description", "y"),
        fixtures=_FIXTURES,
        env=dict(_BASE_ENV, BASE_BRANCH="team/feat/long-lived",
                 AUTO_PR_SIMULATE_OUTAGE="1", AUTO_PR_SIMULATE_GH_PUSH=""),
        bindir=bindir_with_fakes(tmp_path),
    )
    assert done.returncode == 1, done.stdout + done.stderr
    assert "not queued" in done.stdout
    assert not (repo / ".git" / "PR_QUEUE").exists()
    result = json.loads((repo / ".git" / "AUTOPR_LAST_RESULT.json").read_text())
    assert result["final_state"] == "failed_not_queued_outside_trunk"


def test_a_queue_waiting_for_dev_is_left_alone_by_a_run_into_another_branch(
    tmp_path: Path,
) -> None:
    repo = fake_repo(tmp_path, "https://github.com/test/repo.git", branch="feature")
    entry = {"vpr": 1, "branch": "earlier", "base": "dev", "title": "t", "desc": "d",
             "sha": "0" * 40, "ts": "2026-01-01T00:00:00+00:00"}
    queue = repo / ".git" / "PR_QUEUE"
    queue.write_text(json.dumps(entry) + "\n")
    before = queue.read_text()
    out = _run_auto_pr_in(repo, tmp_path, BASE_BRANCH="team/feat/long-lived")
    assert "github push identified PR #7777" in out
    assert queue.read_text() == before


def _run_auto_pr_in(repo: Path, tmp_path: Path, **env: str) -> str:
    done, _ = run_script(
        AUTO_PR, repo, ("--foreground", "--title", "fix: x", "--description", "y"),
        fixtures=_FIXTURES, env=dict(_BASE_ENV, **env),
        bindir=bindir_with_fakes(tmp_path),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def test_a_queue_for_another_branch_is_not_flushed(tmp_path: Path) -> None:
    repo = fake_repo(tmp_path, "https://github.com/test/repo.git", branch="feature")
    head = _git(repo, "rev-parse", "HEAD")
    entry = {"vpr": 1, "branch": "feature", "base": "team/feat/long-lived",
             "title": "t", "desc": "d", "sha": head, "ts": "2026-01-01T00:00:00+00:00"}
    (repo / ".git" / "PR_QUEUE").write_text(json.dumps(entry) + "\n")
    done, logs = run_script(
        AUTO_PR, repo, ("flush",), fixtures=_FIXTURES, env=dict(_BASE_ENV),
        bindir=bindir_with_fakes(tmp_path),
    )
    assert done.returncode == 1, done.stdout + done.stderr
    assert "is not dev or main" in done.stdout
    assert not [c for c in calls(logs["curl"]) if c["method"] == "POST"]


_SHA = "a1" * 20
_PULL = "https://api.github.com/repos/o/r/pulls/42"


def _pull(base: str) -> dict[str, object]:
    return {"match": f"GET {_PULL}", "code": 200, "body": json.dumps({
        "state": "open", "merged": False, "title": "t", "body": "b",
        "head": {"sha": _SHA, "ref": "feat"}, "base": {"ref": base}})}


def test_merge_pr_does_not_merge_into_another_branch(tmp_path: Path) -> None:
    repo = fake_repo(tmp_path, "https://github.com/o/r.git")
    done, logs = run_script(
        "merge-pr", repo, ("42",),
        fixtures=[
            {"match": f"PUT {_PULL}/merge", "code": 200, "body": '{"merged": true}'},
            {"match": f"/commits/{_SHA}/status", "code": 200,
             "body": '{"state": "success", "statuses": []}'},
            _pull("team/feat/long-lived"),
        ],
        env={"HYPERGUMBO_FORGE_BACKEND": "github", "HG_GITHUB_TOKEN": "tok"},
        bindir=bindir_with_fakes(tmp_path),
    )
    assert done.returncode == 1, done.stdout + done.stderr
    assert "not dev or main" in done.stdout
    assert "gov-cleanup 42" in done.stdout
    assert not [c for c in calls(logs["curl"]) if c["method"] == "PUT"]


def test_the_merge_note_names_the_branch_merged_into(tmp_path: Path) -> None:
    log = tmp_path / "tracker.log"
    stub = tmp_path / "tracker"
    stub.write_text(f'#!/usr/bin/env bash\necho "$@" >> "{log}"\n')
    stub.chmod(0o755)
    work = tmp_path / "w"
    work.mkdir()
    _git(work, "init", "-q", "-b", "dev")
    for base, word in (("main", "main SHA"), ("", "dev SHA")):
        done = _auto_pr_fn(
            '_autopr_append_tracker_discussion "WI-x" "7" "abcdef1234567890"', work,
            AUTOPR_TRACKER_CMD=str(stub), **({"BASE_BRANCH": base} if base else {}))
        assert done.returncode == 0, done.stdout + done.stderr
        assert word in log.read_text().splitlines()[-1]
