# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``scripts/contribute`` pushes and publishes.

Four defects, each found by reading the script and two of them by running it:

- the vendor-attribution scrub ran after the ``gh`` arm, so a pull request
  created through ``gh`` was published with its title and body unscrubbed;
- a branch that changed ``.agent/tracker-workspace/`` was pushed with an extra
  commit made on a temporary branch, without a sign-off unless the repository's
  hooks were installed (CI's sign-off check then fails the pull request), with
  nothing to put the checkout back when the push failed, and with the workspace
  restored from whatever this clone last knew of upstream's dev;
- the check for uncommitted changes refused on tracker data that is waiting to
  sync, which is uncommitted by design;
- the REST arm's search for an existing pull request read one page.

The clean commit is now built without touching the checkout (a temporary
index, ``git commit-tree``), signed, against the merge-base with upstream's
dev as fetched by the run. These tests drive the real script against a fork
and an upstream that are local bare repositories, and the fake ``curl`` and
``gh`` of ``_forge_github_harness``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from _forge_github_harness import bindir_with_fakes, calls, fake_fork_repo, run_script

REPO_ROOT = Path(__file__).resolve().parent.parent
_WS = ".agent/tracker-workspace/.ops/.WI-a.ops"
_WS_NEW = ".agent/tracker-workspace/.ops/.WI-new.ops"
# The fork (origin) is a local bare repository, so the test hook is set: it
# lets a local path stand for the GitHub repository.
_ENV = {"HG_GITHUB_USER": "botuser", "HYPERGUMBO_FORGE_BACKEND": "github"}
_REST_FIXTURES = [
    {"match": "pulls?state=open", "code": 200, "body": "[]"},
    {"match": "POST", "code": 201, "body": json.dumps({"number": 5})},
]


def _brand_word() -> str:
    """A word the shipped pattern list scrubs."""
    for line in (REPO_ROOT / ".githooks" / "brand-patterns.txt").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "cs:")):
            return line
    raise AssertionError("no plain pattern in .githooks/brand-patterns.txt")


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _write(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(repo: Path, message: str, **files: str) -> str:
    for name, text in files.items():
        _write(repo, name, text)
    _git(repo, "add", "-f", *files)
    _git(repo, "commit", "-q", "-s", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def fork(tmp_path: Path) -> tuple[Path, Path, Path]:
    """(clone, fork bare, upstream bare). Upstream's dev carries one workspace
    log; the clone is on ``feature``, cut from it, with nothing committed."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "dev")
    _git(seed, "config", "user.email", "t@e.com")
    _git(seed, "config", "user.name", "T")
    _commit(seed, "seed", **{_WS: "1\n"})
    upstream = tmp_path / "up" / "hypergumbo.git"
    bare = tmp_path / "myuser" / "hypergumbo.git"
    for target in (upstream, bare):
        target.parent.mkdir(parents=True)
        _git(tmp_path, "clone", "-q", "--bare", str(seed), str(target))
    repo = tmp_path / "repo"
    _git(tmp_path, "clone", "-q", str(bare), str(repo))
    _git(repo, "config", "user.email", "t@e.com")
    _git(repo, "config", "user.name", "T")
    _git(repo, "remote", "add", "upstream", str(upstream))
    _git(repo, "checkout", "-q", "-b", "feature")
    # The harness logs its fake tools' calls into the repository; a second
    # run must not take those logs for the contributor's uncommitted work.
    (repo / ".git" / "info" / "exclude").write_text("curl.log\ngh.log\n")
    return repo, bare, upstream


def _contribute(repo: Path, tmp_path: Path, *argv: str, **env: str):
    bindir = tmp_path / "bin"
    if not bindir.exists():
        bindir_with_fakes(tmp_path)
    return run_script(
        "contribute", repo, argv, fixtures=_REST_FIXTURES, env=dict(_ENV, **env),
        bindir=bindir,
    )


def _pushed(bare: Path, spec: str) -> str:
    return _git(bare, "show", f"feature:{spec}")


# ── the published text ────────────────────────────────────────────────────


def test_the_gh_arm_publishes_scrubbed_text(tmp_path: Path) -> None:
    word = _brand_word()
    repo = fake_fork_repo(tmp_path, upstream="https://github.com/up/r.git")
    done, logs = run_script(
        "contribute", repo,
        ("--title", f"fix: x ({word})", "--body", f"Adds a thing.\nWritten with {word}."),
        env=dict(_ENV, CONTRIBUTE_NO_FETCH="1",
                 GH_PR_CREATE_URL="https://github.com/up/r/pull/42"),
        bindir=bindir_with_fakes(tmp_path, gh=True),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    create = [a for a in calls(logs["gh"]) if a[:2] == ["pr", "create"]]
    assert create, calls(logs["gh"])
    argv = create[0]
    title, body = argv[argv.index("--title") + 1], argv[argv.index("--body") + 1]
    assert word not in title and word not in body
    assert "Adds a thing." in body


# ── the workspace is left out of the push ─────────────────────────────────


def test_workspace_data_is_left_out_in_a_signed_commit_and_the_checkout_is_untouched(
    fork: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    repo, bare, _ = fork
    head = _commit(repo, "work", **{"code.txt": "c\n", _WS: "1\n2\n", _WS_NEW: "n\n"})
    # Tracker data waiting to sync: uncommitted, and it must stay.
    _write(repo, _WS, "1\n2\n3\n")
    done, _ = _contribute(repo, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    # What the fork received: the code, upstream's copy of the log, no new log.
    assert _pushed(bare, "code.txt") == "c"
    assert _pushed(bare, _WS) == "1"
    assert _WS_NEW not in _git(bare, "ls-tree", "-r", "--name-only", "feature")
    # One commit on top of the branch's own, signed off, so CI's check passes.
    assert _git(bare, "rev-parse", "feature~1") == head
    assert "Signed-off-by: T <t@e.com>" in _git(bare, "log", "-1", "--format=%B", "feature")
    # The checkout: same branch, same commit, no leftover branch, data intact.
    assert _git(repo, "branch", "--show-current") == "feature"
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "branch", "--format=%(refname:short)").split() == ["dev", "feature"]
    assert (repo / _WS).read_text(encoding="utf-8") == "1\n2\n3\n"
    assert (repo / _WS_NEW).read_text(encoding="utf-8") == "n\n"


def test_the_workspace_is_compared_with_where_the_branch_left_upstream(
    fork: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    repo, bare, upstream = fork
    # Upstream moves on after the branch was cut; this clone has not fetched.
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(upstream), str(other))
    _git(other, "config", "user.email", "t@e.com")
    _git(other, "config", "user.name", "T")
    _commit(other, "upstream sync", **{_WS: "1\nU\n"})
    _git(other, "push", "-q", "origin", "dev")
    # A branch that leaves the workspace alone is pushed as it is.
    head = _commit(repo, "work", **{"code.txt": "c\n"})
    done, _ = _contribute(repo, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _git(bare, "rev-parse", "feature") == head
    # One that changed it gets the copy it started from: not upstream's newer
    # one, which would show in the pull request as a change of this branch.
    _commit(repo, "more", **{_WS: "1\n2\n"})
    done, _ = _contribute(repo, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _pushed(bare, _WS) == "1"


def test_a_failed_push_leaves_the_checkout_as_it_was(
    fork: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    repo, _, _ = fork
    head = _commit(repo, "work", **{"code.txt": "c\n", _WS: "1\n2\n"})
    _git(repo, "remote", "set-url", "origin", str(tmp_path / "gone" / "hypergumbo.git"))
    done, _ = _contribute(repo, tmp_path)
    assert done.returncode != 0
    assert _git(repo, "branch", "--show-current") == "feature"
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "branch", "--format=%(refname:short)").split() == ["dev", "feature"]
    assert _git(repo, "status", "--porcelain") == ""


# ── uncommitted changes ───────────────────────────────────────────────────


def test_tracker_data_waiting_to_sync_does_not_stop_the_run(
    fork: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    repo, _, _ = fork
    _commit(repo, "work", **{"code.txt": "c\n"})
    _write(repo, _WS, "1\npending\n")
    _write(repo, ".agent/tracker/.ops/.WI-untracked.ops", "new\n")
    done, _ = _contribute(repo, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr


def test_an_uncommitted_change_to_anything_else_still_stops_it(
    fork: tuple[Path, Path, Path], tmp_path: Path,
) -> None:
    repo, bare, _ = fork
    _commit(repo, "work", **{"code.txt": "c\n"})
    _write(repo, "code.txt", "edited\n")
    done, _ = _contribute(repo, tmp_path)
    assert done.returncode == 1
    assert "Uncommitted changes" in done.stdout
    assert "feature" not in _git(bare, "branch", "--format=%(refname:short)").split()


# ── an existing pull request on a later page ──────────────────────────────


def test_an_existing_pull_request_is_found_past_the_first_page(tmp_path: Path) -> None:
    repo = fake_fork_repo(tmp_path, upstream="https://github.com/up/r.git")
    others = [{"number": n, "head": {"ref": f"b{n}", "repo": {"full_name": "x/y"}}}
              for n in range(1, 4)]
    ours = [{"number": 77, "head": {"ref": "feature",
                                    "repo": {"full_name": "myuser/hypergumbo"}}}]
    done, logs = run_script(
        "contribute", repo,
        fixtures=[
            {"match": "page=1&", "code": 200, "body": json.dumps(others)},
            {"match": "page=2&", "code": 200, "body": json.dumps(ours)},
            {"match": "pulls?state=open", "code": 200, "body": "[]"},
            {"match": "POST", "code": 201, "body": json.dumps({"number": 5})},
        ],
        env=dict(_ENV, CONTRIBUTE_NO_FETCH="1"), bindir=bindir_with_fakes(tmp_path),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PR #77 already exists" in done.stdout
    assert not [c for c in calls(logs["curl"]) if c["method"] == "POST"]


def test_the_search_stops_at_an_empty_page(tmp_path: Path) -> None:
    repo = fake_fork_repo(tmp_path, upstream="https://github.com/up/r.git")
    done, logs = run_script(
        "contribute", repo, fixtures=_REST_FIXTURES,
        env=dict(_ENV, CONTRIBUTE_NO_FETCH="1"), bindir=bindir_with_fakes(tmp_path),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    gets = [c for c in calls(logs["curl"]) if c["method"] == "GET"]
    assert len(gets) == 1, [c["url"] for c in gets]

