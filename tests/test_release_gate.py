# SPDX-License-Identifier: AGPL-3.0-or-later
"""A release from a checkout whose origin is not GitHub's.

In such a checkout a change merges at origin first and a job on origin's machine
publishes ``dev`` to GitHub some minutes later, commit ids unchanged. A release
is made on GitHub all the same: ``main`` and the tags live there, and the pull
request from ``dev`` to ``main`` is opened there. Left as they were, the
release scripts would cut a release from a ``dev`` GitHub does not hold yet,
open that pull request before the release commit had reached GitHub (which
proposes a ``main`` without the version bump), and end by pushing straight to
``dev``, which only origin's worker moves.

What is run here
----------------
* ``scripts/lib/release-gate.sh``, each function, in a clone with two real
  repositories for remotes: one stands for origin, one for GitHub. "Published"
  is a push of origin's ``dev`` to the second, as the sync job makes.
* The blocks of ``scripts/prepare-release`` and ``scripts/tag-release`` that
  call it, lifted from the scripts between their markers, so the conditions
  are the scripts' own. ``prepare-release`` changes directory to its own
  checkout and ``tag-release`` signs a tag, so neither is run whole.
* One run of the real ``auto-pr`` against the real push guard and worker, for
  the shape ``tag-release`` hands it: a branch whose tip is a merge commit.

Both questions the library asks are about one commit id on both sides, and
both are asked of the remotes themselves. The tests for that give the clone a
copy of a remote's branch that says the opposite of what the remote holds.
"""
# covers: scripts/lib/release-gate.sh
# covers: scripts/prepare-release
# covers: scripts/tag-release

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from test_autopr_gate import Gate

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
CORE_MANIFEST = "packages/hypergumbo-core/pyproject.toml"
RELEASE = "chore: release 9.9.9"

_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
    # A local path counts as GitHub's for the forge check only with this (the
    # library's own test hook). Which remote stands for GitHub is decided by
    # the remotes' names and URLs, with or without it.
    "HYPERGUMBO_FORGE_BACKEND": "github",
    "RELEASE_SYNC_POLL": "0.2",
}
_LIBS = (f'source "{SCRIPTS}/lib/forgejo-api.sh"\n'
         f'source "{SCRIPTS}/lib/release-gate.sh"\n')


def _git(repo: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=repo, env=_ENV, capture_output=True,
                          text=True, check=check)
    return done.stdout.strip()


class World:
    """A clone on ``dev`` whose ``origin`` is one bare repository and whose remote
    ``github`` is another, the two level at the start."""

    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home.git"
        self.hub = tmp_path / "hub.git"
        self.work = tmp_path / "work"
        for bare in (self.home, self.hub):
            subprocess.run(["git", "init", "-q", "--bare", "-b", "dev", str(bare)], check=True)
        self.work.mkdir()
        _git(self.work, "init", "-q", "-b", "dev")
        self.commit({CORE_MANIFEST: self._manifest("9.9.8"), "README.md": "x\n"}, "before")
        _git(self.work, "remote", "add", "origin", str(self.home))
        _git(self.work, "remote", "add", "github", str(self.hub))
        self.merge_at_home()
        self.publish()
        _git(self.work, "fetch", "-q", "origin")
        _git(self.work, "fetch", "-q", "github")

    @staticmethod
    def _manifest(version: str) -> str:
        return f'[project]\nname = "hypergumbo-core"\nversion = "{version}"\n'

    def commit(self, files: dict[str, str], message: str) -> str:
        for name, text in files.items():
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-s", "-m", message)
        return _git(self.work, "rev-parse", "HEAD")

    def release_commit(self, version: str = "9.9.9", subject: str = RELEASE) -> str:
        return self.commit({CORE_MANIFEST: self._manifest(version)}, subject)

    def merge_at_home(self) -> str:
        """The clone's HEAD becomes origin's dev, as the worker's merge makes it. The
        clone's copy of origin's branch is NOT refreshed."""
        _git(self.work, "push", "-q", str(self.home), "HEAD:refs/heads/dev")
        return _git(self.work, "rev-parse", "HEAD")

    def publish(self) -> None:
        """GitHub's dev becomes origin's dev, as the sync job makes it. The clone's
        copy of GitHub's branch is NOT refreshed."""
        subprocess.run(["git", "push", "-q", str(self.hub), "refs/heads/dev:refs/heads/dev"],
                       cwd=self.home, env=_ENV, check=True, capture_output=True)

    def tip(self, bare: Path) -> str:
        return _git(bare, "rev-parse", "refs/heads/dev")

    def sh(self, body: str, env: dict[str, str] | None = None,
           libs: bool = True) -> subprocess.CompletedProcess[str]:
        script = "set -euo pipefail\nRED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''\n" + (
            _LIBS if libs else "") + body
        return subprocess.run(["bash", "-c", script, "prepare-release"], cwd=self.work,
                              env={**_ENV, **(env or {})}, capture_output=True, text=True)


@pytest.fixture()
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def _block(script: str, name: str) -> str:
    text = (SCRIPTS / script).read_text(encoding="utf-8")
    start, end = f"# >>> {name}", f"# <<< {name}"
    assert text.count(start) == 1 and text.count(end) == 1, name
    return text[text.index(start):text.index(end)]


# ── which checkout this is ───────────────────────────────────────────────────

class TestWhichCheckoutThisIs:
    def test_an_origin_that_is_not_github_s_beside_a_remote_named_github(self, world: World) -> None:
        assert world.sh("release_gate_mode").returncode == 0

    def test_an_origin_that_is_github_s_is_not_one_whatever_else_is_named(self, world: World) -> None:
        _git(world.work, "remote", "set-url", "origin", "git@github.com:owner/repo.git")
        assert world.sh("release_gate_mode").returncode == 1

    def test_an_origin_that_is_not_github_s_with_no_remote_named_github(self, world: World) -> None:
        _git(world.work, "remote", "remove", "github")
        assert world.sh("release_gate_mode").returncode == 1


# ── before a release starts: the two are level ───────────────────────────────

class TestAReleaseStartsLevel:
    def test_level_and_it_says_at_which_commit(self, world: World) -> None:
        done = world.sh('release_require_level; echo "AT=$RELEASE_LEVEL_AT"')
        assert done.returncode == 0, done.stdout + done.stderr
        assert f"AT={world.tip(world.home)}" in done.stdout

    def test_origin_ahead_is_refused_with_both_commits_and_the_distance(self, world: World) -> None:
        world.commit({"a.txt": "1\n"}, "one")
        world.commit({"b.txt": "2\n"}, "two")
        home = world.merge_at_home()
        done = world.sh("release_require_level")
        assert done.returncode == 1, done.stdout
        assert "GitHub's dev is not origin's dev" in done.stdout
        assert f"origin: {home[:12]}" in done.stdout
        assert f"GitHub: {world.tip(world.hub)[:12]}" in done.stdout
        assert "origin is 2 commit(s) ahead" in done.stdout

    def test_github_is_asked_itself_when_this_clone_s_copy_says_level(self, world: World) -> None:
        """The copy of GitHub's dev here is made to name origin's new commit: only a
        question to GitHub shows it is not there."""
        world.commit({"a.txt": "1\n"}, "one")
        home = world.merge_at_home()
        _git(world.work, "update-ref", "refs/remotes/github/dev", home)
        _git(world.work, "update-ref", "refs/remotes/origin/dev", home)
        assert world.sh("release_require_level").returncode == 1

    def test_and_when_this_clone_s_copies_say_apart_and_the_two_are_level(self, world: World) -> None:
        old = world.tip(world.hub)
        world.commit({"a.txt": "1\n"}, "one")
        world.merge_at_home()
        world.publish()
        _git(world.work, "update-ref", "refs/remotes/github/dev", old)
        assert world.sh("release_require_level").returncode == 0

    def test_a_github_that_does_not_answer_is_refused_as_that(self, world: World) -> None:
        _git(world.work, "remote", "set-url", "github", str(world.hub) + "-gone")
        done = world.sh("release_require_level")
        assert done.returncode == 1 and "GitHub did not answer" in done.stdout, done.stdout

    def test_an_origin_that_does_not_answer_is_refused_as_that(self, world: World) -> None:
        _git(world.work, "remote", "set-url", "origin", str(world.home) + "-gone")
        done = world.sh("release_require_level")
        assert done.returncode == 1 and "origin did not answer" in done.stdout, done.stdout

    def test_a_remote_with_no_dev_is_refused(self, world: World) -> None:
        _git(world.hub, "update-ref", "-d", "refs/heads/dev")
        done = world.sh("release_require_level")
        assert done.returncode == 1 and "dev is missing" in done.stdout, done.stdout


# ── after the release commit merged at origin: has GitHub got it ─────────────

class TestTheWaitForGitHub:
    def test_it_ends_when_github_s_dev_is_that_commit(self, world: World) -> None:
        world.release_commit()
        tip = world.merge_at_home()
        publisher = threading.Timer(1.0, world.publish)
        publisher.start()
        try:
            done = world.sh(f"release_wait_published {tip}", env={"RELEASE_SYNC_WAIT": "30"})
        finally:
            publisher.join()
        assert done.returncode == 0, done.stdout + done.stderr
        assert f"GitHub's dev is {tip[:12]}" in done.stdout

    def test_it_gives_up_at_its_limit_and_says_what_github_has(self, world: World) -> None:
        world.release_commit()
        tip = world.merge_at_home()
        started = time.monotonic()
        done = world.sh(f"release_wait_published {tip}", env={"RELEASE_SYNC_WAIT": "2"})
        assert done.returncode == 1, done.stdout
        assert 1 <= time.monotonic() - started < 20  # bash counts whole seconds
        assert f"After 2 s GitHub's dev is '{world.tip(world.hub)[:12]}', not {tip[:12]}" in done.stdout

    def test_another_commit_on_github_is_not_taken_for_it(self, world: World) -> None:
        """GitHub's dev moves, but to a commit that is not the one waited for."""
        world.commit({"a.txt": "1\n"}, "an earlier change")
        world.merge_at_home()
        world.publish()
        world.release_commit()
        tip = world.merge_at_home()
        done = world.sh(f"release_wait_published {tip}", env={"RELEASE_SYNC_WAIT": "1"})
        assert done.returncode == 1, done.stdout

    def test_a_github_that_does_not_answer_is_waited_for_and_then_given_up_on(self, world: World) -> None:
        world.release_commit()
        tip = world.merge_at_home()
        _git(world.work, "remote", "set-url", "github", str(world.hub) + "-gone")
        done = world.sh(f"release_wait_published {tip}", env={"RELEASE_SYNC_WAIT": "1"})
        assert done.returncode == 1 and "GitHub's dev is ''" in done.stdout, done.stdout

    def test_a_limit_or_an_interval_that_is_no_number_falls_back(self, world: World) -> None:
        tip = world.tip(world.home)
        done = world.sh(f"release_wait_published {tip}",
                        env={"RELEASE_SYNC_WAIT": "soon", "RELEASE_SYNC_POLL": "often"})
        assert done.returncode == 0, done.stdout + done.stderr
        assert "(up to 900 s, asking every 20 s)" in done.stdout


# ── --resume: has the release commit merged at origin ────────────────────────

class TestWhetherTheReleaseCommitMerged:
    def _ask(self, world: World, subject: str = RELEASE, version: str = "9.9.9") -> int:
        return world.sh(f"release_commit_merged '{subject}' '{version}'").returncode

    def test_it_has_and_origin_is_asked_not_this_clone_s_copy(self, world: World) -> None:
        world.release_commit()
        world.merge_at_home()
        assert _git(world.work, "rev-parse", "origin/dev") != world.tip(world.home)
        assert self._ask(world) == 0

    def test_a_commit_on_top_of_it_does_not_hide_it(self, world: World) -> None:
        world.release_commit()
        world.commit({".ci/affected-tests.txt": "# manifest\n"}, "ci: test manifest")
        world.merge_at_home()
        assert self._ask(world) == 0

    def test_it_has_not(self, world: World) -> None:
        assert self._ask(world) == 1

    def test_it_is_on_this_branch_only(self, world: World) -> None:
        world.release_commit()
        assert self._ask(world) == 1

    def test_a_release_commit_of_another_version_is_not_it(self, world: World) -> None:
        world.release_commit(version="9.9.7")
        world.merge_at_home()
        assert self._ask(world) == 1

    def test_the_tracker_s_version_in_the_subject_counts(self, world: World) -> None:
        world.release_commit(subject="chore: release 9.9.9 (tracker 2.0.0)")
        world.merge_at_home()
        assert self._ask(world) == 1
        assert self._ask(world, subject="chore: release 9.9.9 (tracker 2.0.0)") == 0

    def test_an_origin_that_does_not_answer_is_not_a_yes(self, world: World) -> None:
        world.release_commit()
        world.merge_at_home()
        _git(world.work, "fetch", "-q", "origin")
        _git(world.work, "remote", "set-url", "origin", str(world.home) + "-gone")
        assert self._ask(world) == 1


def test_no_search_in_the_library_can_end_its_writer_early() -> None:
    """Its callers run under ``set -o pipefail``. A pipeline into a reader that stops at
    its first match (``grep -q``, ``head``) ends the writer with SIGPIPE now and then,
    and the pipeline then fails ON A MATCH: "the release commit merged" was answered
    no, some of the time, for a commit that was there."""
    code = [line for line in (SCRIPTS / "lib" / "release-gate.sh").read_text().splitlines()
            if not line.lstrip().startswith("#")]
    assert [line for line in code if "| grep -q" in line or "| head" in line] == []


# ── prepare-release: its blocks ──────────────────────────────────────────────

def _prepare(world: World, block: str, *, resume: bool = False, resume_at: str | None = None,
             dry_run: bool = False, no_pr: bool = False, tracker: str = "",
             env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    message = RELEASE + (f" (tracker {tracker})" if tracker else "")
    head = "\n".join([
        f"SCRIPT_DIR='{SCRIPTS}'", "VERSION='9.9.9'",
        f"TRACKER_VERSION='{tracker}'", f"RESUME={'true' if resume else 'false'}",
        f"DRY_RUN={'true' if dry_run else 'false'}", f"NO_PR={'true' if no_pr else 'false'}",
        "RELEASE_BRANCH='release/v9.9.9'", f"COMMIT_MSG='{message}'",
        "CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)",
        f"RESUME_AT='{resume_at}'" if resume_at else "",
        'run() { "$@"; }',
    ])
    return world.sh(f"{head}\n{block}\necho \"REACHED resume_at=${{RESUME_AT:-}}\"\n", env=env)


class TestPrepareReleaseForgeCheck:
    def test_a_remote_named_github_beside_another_origin_is_a_checkout_to_release_from(
            self, world: World) -> None:
        done = _prepare(world, _block("prepare-release", "forge check"))
        assert done.returncode == 0 and "REACHED" in done.stdout, done.stdout + done.stderr

    def test_another_origin_with_nothing_named_github_is_not(self, world: World) -> None:
        _git(world.work, "remote", "remove", "github")
        _git(world.work, "remote", "set-url", "origin", "git@git.example.invalid:owner/repo.git")
        done = _prepare(world, _block("prepare-release", "forge check"))
        assert done.returncode == 1 and "REACHED" not in done.stdout
        assert "is not a github.com repository" in done.stdout + done.stderr

    def test_a_remote_named_github_that_is_not_github_s_is_not(self, world: World) -> None:
        _git(world.work, "remote", "set-url", "github", "git@git.example.invalid:owner/repo.git")
        done = _prepare(world, _block("prepare-release", "forge check"))
        assert done.returncode == 1 and "REACHED" not in done.stdout


class TestWhereAResumeContinues:
    BLOCK = "resume point"

    def test_on_dev_with_the_release_commit_merged_at_origin_it_is_the_wait(self, world: World) -> None:
        world.release_commit()
        world.merge_at_home()
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume=True)
        assert done.returncode == 0 and "REACHED resume_at=publish" in done.stdout, done.stdout

    def test_on_dev_with_nothing_merged_it_is_refused_and_says_where_to_resume(
            self, world: World) -> None:
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume=True)
        assert done.returncode == 1 and "REACHED" not in done.stdout, done.stdout
        assert "check out 'release/v9.9.9'" in done.stdout

    def test_on_the_release_branch_it_is_the_checks(self, world: World) -> None:
        _git(world.work, "checkout", "-q", "-b", "release/v9.9.9")
        world.release_commit()
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume=True)
        assert "REACHED resume_at=checks" in done.stdout, done.stdout + done.stderr

    def test_without_resume_nothing_is_asked(self, world: World) -> None:
        _git(world.work, "remote", "set-url", "origin", str(world.home) + "-gone")
        done = _prepare(world, _block("prepare-release", self.BLOCK))
        assert "REACHED resume_at=checks" in done.stdout, done.stdout + done.stderr

    def test_where_origin_is_github_s_a_resume_on_dev_is_still_refused_by_the_checks(
            self, world: World) -> None:
        """One dev, nothing to wait for: the release-branch requirement stands."""
        _git(world.work, "remote", "set-url", "origin", "git@github.com:owner/repo.git")
        both = _block("prepare-release", self.BLOCK) + "\n" + _block("prepare-release", "resume checks")
        done = _prepare(world, both, resume=True)
        assert done.returncode == 1 and "--resume continues on 'release/v9.9.9'" in done.stdout

    def test_a_resume_at_the_wait_skips_the_release_branch_checks(self, world: World) -> None:
        world.release_commit()
        world.merge_at_home()
        both = _block("prepare-release", self.BLOCK) + "\n" + _block("prepare-release", "resume checks")
        done = _prepare(world, both, resume=True)
        assert done.returncode == 0 and "REACHED resume_at=publish" in done.stdout, done.stdout


class TestPrepareReleaseLevelCheck:
    BLOCK = "level check"

    def test_level_it_goes_on_and_says_at_which_commit(self, world: World) -> None:
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks")
        assert done.returncode == 0 and "REACHED" in done.stdout, done.stdout + done.stderr
        assert f"GitHub's dev is origin's dev ({world.tip(world.home)[:12]})" in done.stdout

    def test_origin_ahead_it_stops_before_anything_is_changed(self, world: World) -> None:
        world.commit({"a.txt": "1\n"}, "one")
        world.merge_at_home()
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks")
        assert done.returncode == 1 and "REACHED" not in done.stdout, done.stdout

    def test_a_resume_at_the_wait_does_not_ask_origin_is_ahead_by_the_release_commit(
            self, world: World) -> None:
        world.release_commit()
        world.merge_at_home()
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="publish")
        assert done.returncode == 0 and "REACHED" in done.stdout, done.stdout

    def test_where_origin_is_github_s_neither_remote_is_asked(self, world: World) -> None:
        _git(world.work, "remote", "set-url", "origin", "git@github.com:owner/repo.git")
        _git(world.work, "remote", "set-url", "github", str(world.hub) + "-gone")
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks")
        assert done.returncode == 0 and "REACHED" in done.stdout, done.stdout + done.stderr

    def test_it_comes_before_the_first_step_that_writes(self) -> None:
        text = (SCRIPTS / "prepare-release").read_text()
        assert text.index("# >>> level check") < text.index("Step 2: Bump version")
        assert text.index("# <<< resume point") < text.index("# >>> resume checks")


class TestPrepareReleaseWaitsBeforeThePullRequest:
    BLOCK = "wait for the sync"

    def test_published_the_run_goes_on_to_the_pull_request(self, world: World) -> None:
        world.release_commit()
        world.merge_at_home()
        world.publish()
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks")
        assert done.returncode == 0 and "REACHED" in done.stdout, done.stdout + done.stderr
        assert "Step 6b" in done.stdout

    def test_origin_s_dev_is_waited_for_even_when_this_clone_has_not_fetched_it(
            self, world: World) -> None:
        """What is waited for is the commit origin holds now. The clone's own dev here
        is one commit behind it, and GitHub is level with that older commit."""
        behind = world.tip(world.hub)
        world.release_commit()
        world.merge_at_home()
        _git(world.work, "reset", "-q", "--hard", behind)
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks",
                        env={"RELEASE_SYNC_WAIT": "1"})
        assert done.returncode == 1 and "REACHED" not in done.stdout, done.stdout

    def test_not_published_in_time_it_stops_with_no_pull_request_and_says_how_to_go_on(
            self, world: World) -> None:
        world.release_commit()
        world.merge_at_home()
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks",
                        tracker="2.0.0", env={"RELEASE_SYNC_WAIT": "1"})
        assert done.returncode == 1 and "REACHED" not in done.stdout, done.stdout
        assert "merged at origin and is not on GitHub yet" in done.stdout
        assert "No pull request to main was opened" in done.stdout
        assert "prepare-release 9.9.9 --tracker 2.0.0 --resume" in done.stdout

    def test_an_origin_that_does_not_answer_stops_it_too(self, world: World) -> None:
        _git(world.work, "remote", "set-url", "origin", str(world.home) + "-gone")
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks")
        assert done.returncode == 1 and "origin did not answer" in done.stdout, done.stdout
        assert "prepare-release 9.9.9 --resume" in done.stdout

    @pytest.mark.parametrize("skip", ["dry_run", "no_pr"])
    def test_a_dry_run_and_a_run_that_opens_no_pull_request_wait_for_nothing(
            self, world: World, skip: str) -> None:
        world.release_commit()
        world.merge_at_home()
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks",
                        env={"RELEASE_SYNC_WAIT": "1"}, **{skip: True})
        assert done.returncode == 0 and "Step 6b" not in done.stdout, done.stdout

    def test_where_origin_is_github_s_there_is_nothing_to_wait_for(self, world: World) -> None:
        _git(world.work, "remote", "set-url", "origin", "git@github.com:owner/repo.git")
        done = _prepare(world, _block("prepare-release", self.BLOCK), resume_at="checks")
        assert done.returncode == 0 and "Step 6b" not in done.stdout, done.stdout + done.stderr

    def test_the_pull_request_is_opened_only_after_the_wait(self) -> None:
        text = (SCRIPTS / "prepare-release").read_text()
        merged = text.index("./scripts/auto-pr --foreground")
        assert merged < text.index("# >>> wait for the sync")
        assert text.index("# <<< wait for the sync") < text.index('create_pr "dev" "main"')


class TestStepsFiveAndSixOnAResume:
    """Steps 5 and 6 of the script, as written, with stand-ins for the two scripts
    they call that record the call."""

    @staticmethod
    def _steps() -> str:
        text = (SCRIPTS / "prepare-release").read_text()
        start = text.index('echo "━━━ Step 5: Run release checks ━━━"')
        return text[start:text.index("# >>> wait for the sync")]

    def _run(self, world: World, resume_at: str, *, merges: bool = True) -> tuple[
            subprocess.CompletedProcess[str], list[str]]:
        calls = world.work.parent / "calls"
        stand_ins = world.work / "scripts"
        stand_ins.mkdir(exist_ok=True)
        for name, code in (("release-check", 0), ("auto-pr", 0 if merges else 1)):
            (stand_ins / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\nexit {code}\n')
            (stand_ins / name).chmod(0o755)
        done = _prepare(world, self._steps(), resume_at=resume_at)
        return done, (calls.read_text().splitlines() if calls.exists() else [])

    def test_a_first_run_checks_and_then_merges(self, world: World) -> None:
        done, calls = self._run(world, "checks")
        assert done.returncode == 0, done.stdout + done.stderr
        assert calls == ["release-check ", "auto-pr --foreground"]

    def test_a_resume_at_the_wait_does_neither_again(self, world: World) -> None:
        done, calls = self._run(world, "publish")
        assert done.returncode == 0 and calls == [], done.stdout + done.stderr
        assert done.stdout.count("done by the earlier run (--resume)") == 2

    def test_a_merge_that_fails_ends_the_run(self, world: World) -> None:
        done, calls = self._run(world, "checks", merges=False)
        assert done.returncode == 1 and "REACHED" not in done.stdout
        assert "Failed to push release commit to dev" in done.stdout


def test_the_handoff_says_to_wait_for_the_server_s_own_run_where_a_status_came_with_the_commit() -> None:
    text = (SCRIPTS / "prepare-release").read_text()
    handoff = text[text.index("HANDOFF TO HUMAN"):]
    assert "if release_gate_mode; then" in handoff
    assert "Wait for the CI server's own run of this pull request" in handoff


# ── tag-release: main goes back into dev ─────────────────────────────────────

class TestTagReleaseSyncsDevWithMain:
    BLOCK = "sync dev with main"

    @staticmethod
    def _release_on_main(world: World) -> str:
        """GitHub's main: dev, and one commit made on main that dev lacks."""
        _git(world.work, "checkout", "-q", "-b", "main")
        tip = world.commit({"RELEASED.md": "9.9.9\n"}, "a commit made on main")
        # Pushed by path: this clone's copy of GitHub's main is not told, as when the
        # owner merged the release pull request in the web UI.
        _git(world.work, "push", "-q", str(world.hub), "main:refs/heads/main")
        _git(world.work, "checkout", "-q", "dev")
        _git(world.work, "branch", "-q", "-D", "main")
        return tip

    def _run(self, world: World, *, gh_remote: str = "github",
             merges: bool = True) -> tuple[subprocess.CompletedProcess[str], Path]:
        seen = world.work.parent / "auto-pr-saw"
        stand_ins = world.work.parent / "stand-ins"
        stand_ins.mkdir(exist_ok=True)
        (stand_ins / "auto-pr").write_text(
            "#!/bin/sh\n"
            f'{{ echo "args: $*"; echo "branch: $(git rev-parse --abbrev-ref HEAD)"; '
            f'echo "parents: $(git log -1 --format=%P)"; git log -1 --format=%B; }} > "{seen}"\n'
            f"exit {0 if merges else 1}\n")
        (stand_ins / "auto-pr").chmod(0o755)
        head = (f"SCRIPT_DIR='{stand_ins}'\nGH_REMOTE='{gh_remote}'\nTAG='v9.9.9'\n"
                'run() { "$@"; }\nif true; then\n')
        return world.sh(head + _block("tag-release", self.BLOCK) + "\nfi\n", libs=False), seen

    def test_where_origin_is_not_github_s_the_merge_goes_to_origin_as_a_branch(
            self, world: World) -> None:
        main = self._release_on_main(world)
        dev = world.tip(world.home)
        done, seen = self._run(world)
        assert done.returncode == 0, done.stdout + done.stderr
        saw = seen.read_text()
        assert "args: --foreground --title chore: merge main (v9.9.9) into dev" in saw
        assert "branch: chore/merge-main-v9.9.9-into-dev" in saw
        assert f"parents: {dev} {main}" in saw, "a merge commit whose first parent is dev"
        assert "chore: merge main (v9.9.9) into dev" in saw and "Signed-off-by: " in saw
        assert world.tip(world.home) == dev, "dev at origin is moved by its worker, not by this"
        assert "dev synced with main (merged at origin" in done.stdout

    def test_main_is_read_from_github_when_origin_s_copy_of_it_is_behind(self, world: World) -> None:
        """origin has a main too, one release behind: it is not what is merged."""
        _git(world.work, "push", "-q", "origin", "dev:refs/heads/main")
        main = self._release_on_main(world)
        _, seen = self._run(world)
        assert main in seen.read_text()

    def test_a_merge_that_does_not_go_through_is_said_and_the_tag_stands(self, world: World) -> None:
        self._release_on_main(world)
        done, _ = self._run(world, merges=False)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "did not go through" in done.stdout and "never rebase it" in done.stdout

    def test_nothing_to_merge_is_said_and_nothing_is_made(self, world: World) -> None:
        _git(world.work, "push", "-q", "github", "dev:refs/heads/main")
        done, seen = self._run(world)
        assert done.returncode == 0 and "already in sync" in done.stdout, done.stdout + done.stderr
        assert not seen.exists()
        assert _git(world.work, "rev-parse", "--abbrev-ref", "HEAD") == "dev"

    def test_where_origin_is_github_s_the_merge_is_pushed_to_dev_as_it_always_was(
            self, world: World) -> None:
        _git(world.work, "push", "-q", "origin", "dev:refs/heads/main")
        _git(world.work, "checkout", "-q", "-b", "main")
        main = world.commit({"RELEASED.md": "9.9.9\n"}, "a commit made on main")
        _git(world.work, "push", "-q", "origin", "main:refs/heads/main")
        _git(world.work, "checkout", "-q", "dev")
        done, seen = self._run(world, gh_remote="origin")
        assert done.returncode == 0 and "dev synced with main" in done.stdout, done.stdout + done.stderr
        assert not seen.exists(), "auto-pr is not asked"
        assert world.tip(world.home) == main


@pytest.fixture()
def gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Gate:
    return Gate(tmp_path, monkeypatch)


def test_a_branch_whose_tip_is_a_merge_commit_goes_through_the_real_gate(gate: Gate) -> None:
    """The shape tag-release hands to auto-pr, against the real push guard and worker:
    the worker fast-forwards dev to the merge commit, and nothing rebases it."""
    main = gate.lab.clone(None)
    main.git("checkout", "--quiet", "-B", "main", "origin/dev")
    released = main.commit({"RELEASED.md": "9.9.9\n"}, "a commit made on main")
    main.git("push", "--quiet", str(gate.github), "main:refs/heads/main")
    gate.agent.git("fetch", "--quiet", "github", "main")
    dev = gate.lab.dev()
    gate.agent.start("chore/merge-main-v9.9.9-into-dev")
    gate.agent.git("merge", "--quiet", "github/main", "--no-edit", "--signoff", "--no-ff",
                   "-m", "chore: merge main (v9.9.9) into dev")
    tip = gate.agent.sha()
    assert gate.agent.git("log", "-1", "--format=%P").stdout.split() == [dev, released]
    done = gate.run("--title", "chore: merge main (v9.9.9) into dev")
    assert done.returncode == 0 and gate.state() == "merged", done.stdout + done.stderr
    assert gate.lab.dev() == tip
