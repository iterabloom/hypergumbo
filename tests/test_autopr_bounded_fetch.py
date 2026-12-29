# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scripts' own look at the remote is bounded, and what they could not look at
they neither drop nor present as known.

``auto-pr``, ``merge-pr`` and the forge library fetch from the remote before they
decide: is this queued change already merged, has the base moved, what is the merged
tip. Those fetches are made to look, and "the remote did not answer" is an answer the
caller handles. Three rules, each tested here against the real scripts:

* **A fetch ends.** ``git_net`` (``scripts/lib/git-net.sh``) runs git under a
  bound (``HG_GIT_NET_TIMEOUT``, 30 seconds unless set) and ends everything git
  started with it. With the network cut and packets dropped, an unbounded fetch waits
  for minutes, once per call.
* **A run told it has no network does not try.** ``HG_CI_NETWORK=none`` is how a
  pipeline step learns it; git is then not started at all.
* **One fetch per base branch**, however many queued entries name it.

And for the queue, when the fetch did not happen (not tried, no answer, refused):

* ``prune`` keeps every entry it could not check. An entry whose commit is not in
  this clone is dropped only after a fetch that worked still did not bring it; an
  entry whose content is in the base as last fetched is dropped either way, because
  that is shown, not assumed.
* ``list`` and ``status`` say that their view of what is merged may be out of date.

The remote is a stand-in ``ssh`` (``ssh_stand_in`` in the harness): one that never
answers, one that refuses, one that answers from a bare repository on disk. Nothing
leaves the machine.

Bash contributes no Python coverage (Tier B); these drive the real scripts.
"""
# covers: scripts/auto-pr
# covers: scripts/merge-pr
# covers: scripts/lib/forgejo-api.sh
# covers: scripts/lib/git-net.sh

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest
from _forge_github_harness import (
    REPO_ROOT,
    SSH_ORIGIN,
    bindir_with_fakes,
    fake_repo,
    run_lib,
    run_script,
    ssh_stand_in,
    ssh_starts,
)

AUTO_PR = REPO_ROOT / "scripts" / "auto-pr"
BASE_ENV = {"AUTO_PR_SKIP_MANIFEST": "1", "HYPERGUMBO_FORGE_BACKEND": "github"}
GONE = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
#: The bound the tests give a fetch, and how long a command with one or two such
#: fetches may take in all. An unbounded fetch of the never-answering stand-in takes
#: two minutes.
BOUND = "2"
SOON = 40.0


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


def _queue(repo: Path, *entries: tuple[str, str]) -> None:
    """Queue ``(sha, base)`` entries, in order."""
    lines = [json.dumps({"vpr": n, "branch": f"q-{n}", "base": base, "title": f"t{n}",
                         "desc": "d", "sha": sha, "ts": "2026-08-01T00:00:00-04:00"})
             for n, (sha, base) in enumerate(entries, 1)]
    (repo / ".git" / "PR_QUEUE").write_text("\n".join(lines) + "\n")


def _queued(repo: Path) -> list[str]:
    path = repo / ".git" / "PR_QUEUE"
    if not path.exists():
        return []
    return [json.loads(line)["sha"] for line in path.read_text().splitlines() if line]


def _repo(tmp_path: Path) -> Path:
    """A clone whose origin is reached through ssh, with ``origin/dev`` as last fetched."""
    repo = fake_repo(tmp_path, SSH_ORIGIN)
    (repo / "src.py").write_text("v1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    return repo


def _remote_of(repo: Path, tmp_path: Path) -> Path:
    """A bare repository holding ``repo``'s dev, for the stand-in to answer from."""
    bare = tmp_path / "remote.git"
    _git(repo, "init", "-q", "--bare", "-b", "dev", str(bare))
    _git(repo, "push", "-q", str(bare), "dev:dev")
    return bare


def _unmerged(repo: Path) -> str:
    _git(repo, "checkout", "-q", "-b", "q-live")
    (repo / "src.py").write_text("UNMERGED\n")
    _git(repo, "commit", "-q", "-am", "feat: unmerged")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "dev")
    return sha


def _merged(repo: Path) -> str:
    """A commit whose content is in ``origin/dev`` as this clone last fetched it."""
    (repo / "other.py").write_text("merged\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: merged")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    return sha


def _auto_pr(repo: Path, command: str, env: dict[str, str]):
    started = time.monotonic()
    done, _ = run_script(AUTO_PR, repo, (command,), env={**BASE_ENV, **env}, timeout=90)
    return done, time.monotonic() - started


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class TestGitNet:
    """The helper itself, through the library."""

    SNIPPET = 'git_net fetch origin dev --quiet; echo "rc=$? why=[$GIT_NET_WHY]"'

    def test_a_run_told_it_has_no_network_does_not_start_git(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        env, log = ssh_stand_in(tmp_path, "hang")
        done, _ = run_lib(repo, self.SNIPPET, env={**env, "HG_CI_NETWORK": "none"})
        assert "rc=125 why=[not tried: this run was told it has no network " \
               "(HG_CI_NETWORK=none)]" in done.stdout, done.stdout + done.stderr
        assert ssh_starts(log) == []

    def test_a_remote_that_never_answers_ends_at_the_bound(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        env, log = ssh_stand_in(tmp_path, "hang")
        started = time.monotonic()
        done, _ = run_lib(repo, self.SNIPPET, env={**env, "HG_GIT_NET_TIMEOUT": BOUND})
        took = time.monotonic() - started
        assert f"rc=124 why=[no answer in {BOUND} s]" in done.stdout, done.stdout + done.stderr
        assert took < SOON, f"took {took:.0f}s"
        (start,) = ssh_starts(log)
        pid = int(start.split()[0])
        deadline = time.monotonic() + 10
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _alive(pid), "what git started outlived the bound"

    def test_a_remote_that_answers_is_fetched(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        bare = _remote_of(repo, tmp_path)
        _git(repo, "update-ref", "-d", "refs/remotes/origin/dev")
        env, log = ssh_stand_in(tmp_path, bare)
        done, _ = run_lib(repo, self.SNIPPET, env=env)
        assert "rc=0 why=[]" in done.stdout, done.stdout + done.stderr
        assert _git(repo, "rev-parse", "refs/remotes/origin/dev") == _git(repo, "rev-parse", "dev")
        assert len(ssh_starts(log)) == 1

    def test_a_remote_that_refuses_is_a_failure_and_not_a_wait(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        env, _log = ssh_stand_in(tmp_path, "refuse")
        done, _ = run_lib(repo, self.SNIPPET, env=env)
        assert "rc=128 why=[git exited 128]" in done.stdout, done.stdout + done.stderr

    @pytest.mark.parametrize("value", ["", "soon", "0", "-5", "1.5"])
    def test_a_bound_that_is_not_a_number_of_seconds_is_the_default(
            self, tmp_path: Path, value: str) -> None:
        repo = _repo(tmp_path)
        env, _log = ssh_stand_in(tmp_path, _remote_of(repo, tmp_path))
        done, _ = run_lib(repo, self.SNIPPET + '; echo "limit=$(git_net_limit)"',
                          env={**env, "HG_GIT_NET_TIMEOUT": value})
        assert "rc=0 why=[]" in done.stdout and "limit=30" in done.stdout, done.stdout


class TestPruneKeepsWhatItCouldNotCheck:
    NOT_FETCHED = {
        "hang": f"no answer in {BOUND} s",
        "refuse": "git exited 128",
        "none": "HG_CI_NETWORK=none",
    }

    def _env(self, tmp_path: Path, how: str) -> tuple[dict[str, str], Path]:
        env, log = ssh_stand_in(tmp_path, "hang" if how == "none" else how)
        env["HG_GIT_NET_TIMEOUT"] = BOUND
        if how == "none":
            env["HG_CI_NETWORK"] = "none"
        return env, log

    @pytest.mark.parametrize("how", ["hang", "refuse", "none"])
    def test_an_entry_whose_commit_is_not_here_is_kept(self, tmp_path: Path, how: str) -> None:
        """Its commit may be in the base by now, or may be the only copy's name. Without
        a fetch that cannot be told, and dropping it would lose the entry for good."""
        repo = _repo(tmp_path)
        _queue(repo, (GONE, "dev"))
        env, log = self._env(tmp_path, how)
        done, took = _auto_pr(repo, "prune", env)
        said = done.stdout + done.stderr
        assert done.returncode == 0, said
        assert took < SOON, f"took {took:.0f}s"
        assert _queued(repo) == [GONE], said
        assert "origin/dev was not fetched" in said and self.NOT_FETCHED[how] in said, said
        assert "1 entry could not be checked and is kept" in said, said
        assert "dropping" not in said.lower()
        assert len(ssh_starts(log)) == (0 if how == "none" else 1)

    def test_after_a_fetch_that_worked_it_is_dropped_and_said_loudly(
            self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        env, _log = ssh_stand_in(tmp_path, _remote_of(repo, tmp_path))
        _queue(repo, (GONE, "dev"))
        done, _took = _auto_pr(repo, "prune", env)
        said = done.stdout + done.stderr
        assert done.returncode == 0, said
        assert _queued(repo) == [], said
        assert "unresolvable" in said.lower()
        assert "was not fetched" not in said

    def test_a_fetch_brings_the_commit_and_shows_it_merged(self, tmp_path: Path) -> None:
        """The case the keeping is for: the entry's commit is on the remote's base and
        not in this clone. Unfetched it is unknown; fetched it is plainly merged."""
        repo = _repo(tmp_path)
        other = tmp_path / "elsewhere"
        _git(repo, "clone", "-q", str(repo), str(other))
        (other / "new.py").write_text("merged elsewhere\n")
        _git(other, "add", "-A")
        _git(other, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-q", "-m", "x")
        merged = _git(other, "rev-parse", "HEAD")
        bare = tmp_path / "remote.git"
        _git(other, "init", "-q", "--bare", "-b", "dev", str(bare))
        _git(other, "push", "-q", str(bare), "HEAD:dev")
        _queue(repo, (merged, "dev"))

        env, _log = self._env(tmp_path, "none")
        done, _took = _auto_pr(repo, "prune", env)
        assert _queued(repo) == [merged], done.stdout

        env, _log = ssh_stand_in(tmp_path, bare)
        done, _took = _auto_pr(repo, "prune", env)
        assert _queued(repo) == [], done.stdout
        assert "content already in origin" in done.stdout

    def test_what_is_shown_merged_is_dropped_and_the_rest_kept_in_order(
            self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        merged = _merged(repo)
        live = _unmerged(repo)
        _queue(repo, (GONE, "dev"), (merged, "dev"), (live, "dev"))
        env, _log = self._env(tmp_path, "none")
        done, _took = _auto_pr(repo, "prune", env)
        said = done.stdout + done.stderr
        assert done.returncode == 0, said
        assert _queued(repo) == [GONE, live], said
        assert "content already in origin" in said
        assert "1 entry could not be checked and is kept" in said

    def test_nothing_to_prune_still_says_the_view_may_be_old(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        live = _unmerged(repo)
        _queue(repo, (live, "dev"))
        env, _log = self._env(tmp_path, "none")
        done, _took = _auto_pr(repo, "prune", env)
        assert _queued(repo) == [live]
        assert "origin/dev was not fetched" in done.stdout
        assert "may be out of date" in done.stdout


class TestOneFetchPerBase:
    @pytest.mark.parametrize("command", ["prune", "list", "status"])
    def test_however_many_entries_name_it(self, tmp_path: Path, command: str) -> None:
        repo = _repo(tmp_path)
        live = _unmerged(repo)
        _git(repo, "update-ref", "refs/remotes/origin/main", "dev")
        env, log = ssh_stand_in(tmp_path, "refuse")
        _queue(repo, (live, "dev"), (GONE, "dev"), (live, "main"), (GONE, "dev"), (live, "main"))
        done, _took = _auto_pr(repo, command, env)
        assert done.returncode == 0, done.stdout + done.stderr
        fetched = [re.search(r"upload-pack", line) is not None for line in ssh_starts(log)]
        assert fetched == [True, True], ssh_starts(log)

    def test_the_whole_queue_waits_one_bound_per_base_not_per_entry(
            self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        live = _unmerged(repo)
        env, log = ssh_stand_in(tmp_path, "hang")
        _queue(repo, *[(live, "dev")] * 12)
        done, took = _auto_pr(repo, "list", {**env, "HG_GIT_NET_TIMEOUT": BOUND})
        assert done.returncode == 0, done.stdout + done.stderr
        assert len(ssh_starts(log)) == 1
        assert took < SOON, f"took {took:.0f}s"


class TestListSaysWhenItsViewMayBeOld:
    @pytest.mark.parametrize("command", ["list", "status"])
    @pytest.mark.parametrize("how", ["hang", "refuse", "none"])
    def test_a_fetch_that_did_not_happen_is_said(self, tmp_path: Path, command: str,
                                                 how: str) -> None:
        repo = _repo(tmp_path)
        merged = _merged(repo)
        live = _unmerged(repo)
        _queue(repo, (merged, "dev"), (live, "dev"), (GONE, "dev"))
        env, _log = ssh_stand_in(tmp_path, "hang" if how == "none" else how)
        env["HG_GIT_NET_TIMEOUT"] = BOUND
        if how == "none":
            env["HG_CI_NETWORK"] = "none"
        done, took = _auto_pr(repo, command, env)
        said = done.stdout + done.stderr
        assert done.returncode == 0, said
        assert took < SOON, f"took {took:.0f}s"
        assert "origin/dev was not fetched" in said, said
        assert TestPruneKeepsWhatItCouldNotCheck.NOT_FETCHED[how] in said, said
        assert "may be out of date" in said, said
        assert "1 entry could not be checked" in said, said
        assert _queued(repo) == [merged, live, GONE], "looking changes nothing"

    @pytest.mark.parametrize("command", ["list", "status"])
    def test_a_fetch_that_worked_is_not_remarked_on(self, tmp_path: Path,
                                                    command: str) -> None:
        repo = _repo(tmp_path)
        live = _unmerged(repo)
        env, _log = ssh_stand_in(tmp_path, _remote_of(repo, tmp_path))
        _queue(repo, (live, "dev"))
        done, _took = _auto_pr(repo, command, env)
        said = done.stdout + done.stderr
        assert done.returncode == 0, said
        assert "not fetched" not in said and "out of date" not in said, said

    def test_list_marks_an_unchecked_entry(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        env, _log = ssh_stand_in(tmp_path, "refuse")
        _queue(repo, (GONE, "dev"))
        done, _took = _auto_pr(repo, "list", env)
        assert "NOT CHECKED" in done.stdout, done.stdout


class TestAWholeRun:
    """A run that opens a pull request, the push simulated as in the tests of the
    push. Before it pushes it asks ``scripts/scheduled-gate``, whose one fetch of the
    verdict has a limit of its own."""

    def _run(self, tmp_path: Path, **extra: str):
        repo = fake_repo(tmp_path, SSH_ORIGIN, branch="feature")
        bindir = bindir_with_fakes(tmp_path)
        env, log = ssh_stand_in(tmp_path, "hang")
        started = time.monotonic()
        done, _logs = run_script(
            AUTO_PR, repo, ("--foreground", "--title", "fix: x", "--description", "y"),
            fixtures=[
                {"match": "POST", "code": 201, "body": json.dumps({"number": 7777})},
                {"match": "GET", "code": 200, "body": "[]"},
            ],
            env={"AUTO_PR_SKIP_MANIFEST": "1", "AUTO_PR_SIMULATE_GH_PUSH": "ok", **env,
                 "HG_GIT_NET_TIMEOUT": "1", **extra},
            bindir=bindir, timeout=150)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "github push identified PR #7777" in done.stdout
        return ssh_starts(log), time.monotonic() - started

    def test_against_a_remote_that_never_answers_it_ends(self, tmp_path: Path) -> None:
        starts, took = self._run(tmp_path)
        assert starts, "the run did look at the remote"
        assert took < 60, f"took {took:.0f}s for {len(starts)} fetch(es)"

    def test_told_it_has_no_network_it_looks_at_nothing(self, tmp_path: Path) -> None:
        starts, took = self._run(tmp_path, HG_CI_NETWORK="none")
        assert starts == [], starts
        assert took < 15, f"took {took:.0f}s"


CODE_WITH_FETCH = re.compile(r"^\s*(?!#)(?!echo\b).*\bgit\s+(?:-C\s+\S+\s+)?fetch\b")


@pytest.mark.parametrize("script", ["scripts/auto-pr", "scripts/merge-pr",
                                    "scripts/lib/forgejo-api.sh"])
def test_every_fetch_these_scripts_make_is_bounded(script: str) -> None:
    """A fetch added later with plain ``git fetch`` would wait as these once did."""
    unbounded = []
    for number, line in enumerate((REPO_ROOT / script).read_text().splitlines(), 1):
        code = line.split(" #")[0]
        if CODE_WITH_FETCH.match(code) and "git_net fetch" not in code \
                and "timeout " not in code:
            unbounded.append(f"{script}:{number}: {line.strip()}")
    assert unbounded == []
