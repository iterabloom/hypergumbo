# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which git remote is GitHub: ``origin``, or a remote named ``github``.

How it works. The scripts that talk to GitHub's API, or that must reach GitHub
itself with git (the pull of ``main`` before a tag, the push of the tag), ask
``forge_remote`` (``scripts/lib/forge-remote.sh``) for the remote's NAME:

* ``origin``, when origin's URL is a github.com repository. That is every
  checkout cloned from GitHub, and for those nothing here changes anything: a
  second remote named ``github`` is not read at all.
* ``github``, when origin is some other repository and a remote of that name
  exists. A checkout can take its branches from a repository that is not
  GitHub's and still name GitHub, and only that remote is then asked.
* ``origin`` otherwise, which the forge library then refuses.

Why the refusals are tested again here. A remote named ``github`` is a name
somebody typed, not a proof: its URL is held to the same rule as origin's, and
one that is not a github.com repository is refused with no request made.
``auto-pr`` beside a remote named ``github`` merges through origin and opens no
pull request (``tests/test_autopr_gate.py``): it never pushes to one of the two
and opens a pull request on the other. ``prepare-release`` there merges its
release commit through origin the same way and opens the pull request from dev
to main on GitHub only once GitHub's dev holds that commit
(``tests/test_release_gate.py``).

The tests run the real scripts as subprocesses behind the harness's fake
``curl`` and a recording ``git`` (bash contributes no Python coverage).
"""
# covers: scripts/lib/forge-remote.sh
# covers: scripts/lib/forgejo-api.sh
# covers: scripts/auto-pr
# covers: scripts/merge-pr
# covers: scripts/ci-debug
# covers: scripts/list-my-prs
# covers: scripts/verify-tracker-pr
# covers: scripts/prepare-release
# covers: scripts/tag-release
# covers: scripts/release-check
# covers: scripts/release

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _forge_github_harness import (
    SCRIPTS,
    bindir_with_fakes,
    calls,
    fake_repo,
    run_lib,
    run_script,
)

#: A repository that is not GitHub's, as a checkout's ``origin``.
ELSEWHERE = "git@example.invalid:x.git"
NOT_GITHUB = [ELSEWHERE, "https://gitea.example.invalid/someone/project.git",
              "https://notgithub.com.example.invalid/someone/project.git"]
GITHUB = "git@github.com:owner/repo.git"
API = "https://api.github.com/repos/owner/repo"

_GIT_SHIM = """#!/usr/bin/env bash
printf '%s\\t%s\\n' "${{HG_GIT_CRED_TOKEN:+CRED}}" "$*" >> "$GIT_LOG"
exec {real_git} "$@"
"""


def _recording_git(tmp_path: Path) -> tuple[Path, Path]:
    """The harness's fake tools plus a git that notes each command. (bindir, log)."""
    bindir = bindir_with_fakes(tmp_path)
    real_git = shutil.which("git")
    assert real_git
    shim = bindir / "git"
    shim.write_text(_GIT_SHIM.format(real_git=real_git))
    shim.chmod(0o755)
    return bindir, tmp_path / "git.log"


def _git_commands(log: Path) -> list[str]:
    if not log.exists():
        return []
    return [ln.split("\t", 1)[1] for ln in log.read_text().splitlines() if "\t" in ln]


def _repo(tmp_path: Path, origin: str | None, github: str | None, *, branch: str | None = None) -> Path:
    """A checkout with the two remotes as given (``None``: no such remote)."""
    repo = fake_repo(tmp_path, origin or ELSEWHERE, branch=branch)
    if origin is None:
        subprocess.run(["git", "remote", "remove", "origin"], cwd=repo, check=True)
    if github is not None:
        subprocess.run(["git", "remote", "add", "github", github], cwd=repo, check=True)
    return repo


_SHOW = 'detect_api_base; echo "rc=$? remote=[${FORGE_REMOTE:-}] backend=[${FORGE_BACKEND:-}] api=[${API_BASE:-}]"'


class TestWhichRemoteIsAsked:
    @pytest.mark.parametrize("origin", NOT_GITHUB)
    def test_the_remote_named_github_when_origin_is_another_repository(
            self, tmp_path: Path, origin: str) -> None:
        res, _ = run_lib(_repo(tmp_path, origin, GITHUB), _SHOW, bindir=bindir_with_fakes(tmp_path))
        assert f"rc=0 remote=[github] backend=[github] api=[{API}]" in res.stdout, res.stdout + res.stderr

    def test_origin_when_origin_is_github_s_whatever_else_is_named(self, tmp_path: Path) -> None:
        """Every checkout cloned from GitHub: a second remote changes nothing for it."""
        repo = _repo(tmp_path, "git@github.com:mine/fork.git", GITHUB)
        res, _ = run_lib(repo, _SHOW, bindir=bindir_with_fakes(tmp_path))
        assert "rc=0 remote=[origin] backend=[github] api=[https://api.github.com/repos/mine/fork]" in res.stdout

    def test_origin_when_no_remote_is_named_github(self, tmp_path: Path) -> None:
        res, _ = run_lib(_repo(tmp_path, GITHUB, None), _SHOW, bindir=bindir_with_fakes(tmp_path))
        assert f"rc=0 remote=[origin] backend=[github] api=[{API}]" in res.stdout

    def test_the_name_alone_is_printed_by_forge_remote(self, tmp_path: Path) -> None:
        for where, (origin, github, name) in enumerate([
                (ELSEWHERE, GITHUB, "github"), (GITHUB, GITHUB, "origin"),
                (ELSEWHERE, None, "origin"), (None, GITHUB, "github"), (None, None, "origin")]):
            sub = tmp_path / str(where)
            sub.mkdir()
            res, _ = run_lib(_repo(sub, origin, github), 'echo "name=[$(forge_remote)]"')
            assert f"name=[{name}]" in res.stdout, (origin, github, res.stdout + res.stderr)

    def test_the_small_file_can_be_sourced_alone(self, tmp_path: Path) -> None:
        """``tag-release`` and ``release-check`` take the name without the API library."""
        repo = _repo(tmp_path, ELSEWHERE, GITHUB)
        res = subprocess.run(
            ["bash", "-c", f'set -euo pipefail; source "{SCRIPTS}/lib/forge-remote.sh"; forge_remote'],
            cwd=repo, capture_output=True, text=True)
        assert res.stdout.strip() == "github", res.stderr


class TestARemoteNamedGithubIsHeldToTheSameRule:
    @pytest.mark.parametrize("github", NOT_GITHUB)
    def test_one_that_is_not_github_s_is_refused_with_no_request(
            self, tmp_path: Path, github: str) -> None:
        bindir = bindir_with_fakes(tmp_path)
        res, log = run_lib(_repo(tmp_path, ELSEWHERE, github), _SHOW, bindir=bindir)
        assert "rc=1 remote=[github] backend=[] api=[]" in res.stdout, res.stdout + res.stderr
        assert github.split("//")[-1] in res.stderr and "is not a github.com repository" in res.stderr
        assert calls(log) == []

    def test_the_test_hook_does_not_admit_one_on_another_host(self, tmp_path: Path) -> None:
        bindir = bindir_with_fakes(tmp_path)
        res, log = run_lib(_repo(tmp_path, ELSEWHERE, NOT_GITHUB[1]), _SHOW, bindir=bindir,
                           env={"HYPERGUMBO_FORGE_BACKEND": "github"})
        assert "rc=1 remote=[github] backend=[] api=[]" in res.stdout
        assert calls(log) == []

    def test_with_the_test_hook_two_local_repositories_stand_in_for_the_pair(
            self, tmp_path: Path) -> None:
        """What a test of a checkout with both remotes needs: a local path is never
        GitHub's by its URL, so the remote named ``github`` is the one asked."""
        repo = _repo(tmp_path, str(tmp_path / "home.git"), str(tmp_path / "owner" / "repo.git"))
        res, _ = run_lib(repo, _SHOW, env={"HYPERGUMBO_FORGE_BACKEND": "github"})
        assert f"rc=0 remote=[github] backend=[github] api=[{API}]" in res.stdout, res.stderr

    def test_the_refusal_says_how_github_is_named(self, tmp_path: Path) -> None:
        res, _ = run_lib(_repo(tmp_path, ELSEWHERE, None), "detect_api_base || true")
        assert "is not a github.com repository" in res.stderr
        assert "a remote named 'github'" in res.stderr


#: Each script that only ASKS GitHub, with arguments that take it to its first request.
SCRIPTS_THAT_ASK = [
    ("merge-pr", ("123",)),
    ("ci-debug", ("runs",)),
    ("ci-debug", ("status",)),
    ("list-my-prs", ()),
    ("verify-tracker-pr", ("123",)),
]

_CREDENTIALS = {"HG_GITHUB_TOKEN": "gh-token", "HG_GITHUB_USER": "someone"}


class TestTheScriptsThatAskGitHub:
    @pytest.mark.parametrize(("script", "argv"), SCRIPTS_THAT_ASK)
    def test_each_asks_the_repository_the_remote_named_github_names(
            self, tmp_path: Path, script: str, argv: tuple[str, ...]) -> None:
        repo = _repo(tmp_path, ELSEWHERE, GITHUB, branch="someone/feat/a-change")
        bindir, git_log = _recording_git(tmp_path)
        res, logs = run_script(script, repo, argv, bindir=bindir,
                               env=dict(_CREDENTIALS, GIT_LOG=str(git_log)))
        out = res.stdout + res.stderr
        assert "is not a github.com repository" not in out, out
        asked = [c["url"] for c in calls(logs["curl"])]
        assert asked, out
        assert [u for u in asked if not (u or "").startswith(API + "/")] == [], asked
        assert [c for c in _git_commands(git_log) if re.search(r"(^|\s)push(\s|$)", c)] == []

    @pytest.mark.parametrize(("script", "argv"), SCRIPTS_THAT_ASK)
    def test_each_still_refuses_when_no_remote_is_github_s(
            self, tmp_path: Path, script: str, argv: tuple[str, ...]) -> None:
        repo = _repo(tmp_path, ELSEWHERE, NOT_GITHUB[1], branch="someone/feat/a-change")
        bindir, git_log = _recording_git(tmp_path)
        res, logs = run_script(script, repo, argv, bindir=bindir,
                               env=dict(_CREDENTIALS, GIT_LOG=str(git_log)))
        assert res.returncode != 0
        assert "is not a github.com repository" in res.stdout + res.stderr
        assert calls(logs["curl"]) == []


#: ``auto-pr`` with an origin that is not GitHub's. Beside a remote named ``github`` it
#: merges through origin (``tests/test_autopr_gate.py``); it never pushes a branch to
#: one of the two and opens a pull request for it on the other.

def _auto_pr(tmp_path: Path, repo: Path, argv: tuple[str, ...]) -> tuple[str, int, str, list, list[str]]:
    bindir, git_log = _recording_git(tmp_path)
    sentinel = tmp_path / "result.json"
    env = dict(_CREDENTIALS, GIT_LOG=str(git_log), AUTOPR_RESULT_FILE=str(sentinel),
               AUTOPR_HISTORY_FILE=str(tmp_path / "history.jsonl"), AUTO_PR_SKIP_MANIFEST="1")
    res, logs = run_script("auto-pr", repo, argv, bindir=bindir, env=env)
    state = json.loads(sentinel.read_text())["final_state"]
    return res.stdout + res.stderr, res.returncode, state, calls(logs["curl"]), _git_commands(git_log)


class TestAutoPrNeverMixesTheTwoRemotes:
    @pytest.mark.parametrize("origin", [ELSEWHERE, None])
    def test_a_run_goes_to_origin_and_asks_github_nothing(
            self, tmp_path: Path, origin: str | None) -> None:
        """origin cannot be reached from here, so the run ends there: it does not
        fall back to a pull request on the remote named ``github``."""
        repo = _repo(tmp_path, origin, GITHUB, branch="someone/feat/a-change")
        out, code, state, asked, commands = _auto_pr(tmp_path, repo, ("--foreground", "--title", "a change"))
        assert code == 1 and state == "failed_gate_unreachable", out
        assert asked == []
        assert [c for c in commands if re.search(r"(^|\s)push(\s|$)", c)] == []
        assert not (repo / ".git" / "PR_QUEUE").exists()

    def test_a_queue_file_an_older_auto_pr_left_is_refused_before_anything_is_pushed(
            self, tmp_path: Path) -> None:
        """Its records are local branches: a run beside it would deliver its own branch
        and leave theirs forgotten."""
        repo = _repo(tmp_path, ELSEWHERE, GITHUB, branch="someone/feat/a-change")
        (repo / ".git" / "PR_QUEUE").write_text(
            '{"vpr":1,"branch":"someone/feat/earlier","base":"dev","title":"a change",'
            '"desc":"","sha":"0","ts":"2026-01-01T00:00:00Z"}\n')
        out, code, state, asked, commands = _auto_pr(
            tmp_path, repo, ("--foreground", "--title", "a change"))
        assert code == 1 and state == "failed_queue_left_over", out
        assert "Check out its last branch (someone/feat/earlier)" in out
        assert asked == []
        assert [c for c in commands if re.search(r"(^|\s)(push|ls-remote|fetch)(\s|$)", c)] == []

    def test_gov_cleanup_by_number_asks_github_and_pushes_nothing(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, ELSEWHERE, GITHUB, branch="someone/feat/a-change")
        out, code, state, asked, commands = _auto_pr(tmp_path, repo, ("gov-cleanup", "123"))
        assert code == 1 and state == "failed_pr_lookup", out
        assert [c["url"] for c in asked] == [f"{API}/pulls/123"]
        assert [c for c in commands if re.search(r"(^|\s)push(\s|$)", c)] == []

    @pytest.mark.parametrize("argv", [("--foreground", "--title", "a change"), ("gov-cleanup", "123")])
    def test_with_no_remote_named_github_an_origin_that_is_not_github_s_is_refused(
            self, tmp_path: Path, argv: tuple[str, ...]) -> None:
        repo = _repo(tmp_path, ELSEWHERE, None, branch="someone/feat/a-change")
        out, code, state, asked, commands = _auto_pr(tmp_path, repo, argv)
        assert code != 0 and state == "refused_remote_not_github", out
        assert asked == []
        assert [c for c in commands if re.search(r"(^|\s)(push|ls-remote)(\s|$)", c)] == []


class TestPrepareReleaseNamesGitHubAsTheOtherScriptsDo:
    """Its release commit merges through origin (auto-pr) and its pull request to main
    is opened on GitHub, so it needs GitHub named: as origin, or as the remote
    ``github`` beside another origin. What it then asks of the two before it starts
    is in tests/test_release_gate.py."""

    def _run(self, tmp_path: Path, origin: str | None, github: str | None) -> subprocess.CompletedProcess[str]:
        text = (SCRIPTS / "prepare-release").read_text()
        block = text[text.index("# >>> forge check"):text.index("# <<< forge check")]
        repo = _repo(tmp_path, origin, github)
        script = tmp_path / "block.sh"
        script.write_text("set -euo pipefail\nRED=''; NC=''\n"
                          f"SCRIPT_DIR='{SCRIPTS}'\n{block}\necho REACHED-STEP-2\n")
        res, _ = run_script(script, repo, bindir=bindir_with_fakes(tmp_path), env=_CREDENTIALS)
        return res

    def test_a_remote_named_github_beside_another_origin_passes(self, tmp_path: Path) -> None:
        res = self._run(tmp_path, ELSEWHERE, GITHUB)
        assert res.returncode == 0 and "REACHED-STEP-2" in res.stdout, res.stdout + res.stderr

    @pytest.mark.parametrize("github", [None, ELSEWHERE])
    def test_another_origin_with_no_github_named_or_a_remote_github_that_is_not_is_refused(
            self, tmp_path: Path, github: str | None) -> None:
        res = self._run(tmp_path, ELSEWHERE, github)
        assert res.returncode == 1, res.stdout + res.stderr
        assert "is not a github.com repository" in res.stdout + res.stderr
        assert "REACHED-STEP-2" not in res.stdout

    def test_an_origin_that_is_github_s_passes(self, tmp_path: Path) -> None:
        res = self._run(tmp_path, GITHUB, None)
        assert res.returncode == 0 and "REACHED-STEP-2" in res.stdout, res.stderr


# ── merge-pr: what it pulls after the merge ─────────────────────────────────

_SHA = "a1" * 20
_PULL = f"{API}/pulls/42"


def _pull_request(merged: bool) -> dict:
    return {"match": f"GET {_PULL}", "code": 200,
            "body": json.dumps({"state": "closed" if merged else "open", "merged": merged,
                                "title": "t", "body": "b",
                                "head": {"sha": _SHA, "ref": "feat"}, "base": {"ref": "dev"}})}


_MERGE = [
    {"match": f"PUT {_PULL}/merge", "code": 200, "body": json.dumps({"merged": True})},
    {"match": f"/commits/{_SHA}/status", "code": 200,
     "body": json.dumps({"state": "success", "statuses": []})},
]

#: In front of the harness's curl: the pull request is open until the merge is asked
#: for, and merged from then on (the harness's answers do not change during a run).
_CURL_THAT_MERGES = """#!/usr/bin/env bash
case " $* " in *" -X PUT "*"/merge"*) touch "$MERGED_FLAG" ;; esac
if [[ -e "$MERGED_FLAG" ]]; then export CURL_FIXTURES="$CURL_FIXTURES_MERGED"; fi
exec "$(dirname "$0")/curl.harness" "$@"
"""


class TestMergePrAfterTheMerge:
    def _merge(self, tmp_path: Path, origin: str, github: str | None,
               *argv: str) -> tuple[str, list[str]]:
        repo = _repo(tmp_path, origin, github)
        bindir, git_log = _recording_git(tmp_path)
        (bindir / "curl").rename(bindir / "curl.harness")
        (bindir / "curl").write_text(_CURL_THAT_MERGES)
        (bindir / "curl").chmod(0o755)
        res, logs = run_script(
            "merge-pr", repo, ("42", *argv), fixtures=[*_MERGE, _pull_request(False)], bindir=bindir,
            env=dict(_CREDENTIALS, GIT_LOG=str(git_log), MERGED_FLAG=str(tmp_path / "merged"),
                     CURL_FIXTURES_MERGED=json.dumps([*_MERGE, _pull_request(True)])))
        out = res.stdout + res.stderr
        assert [c for c in calls(logs["curl"]) if c["method"] == "PUT"], out   # it merged
        return out, _git_commands(git_log)

    def test_the_base_is_pulled_from_origin_when_origin_is_github(self, tmp_path: Path) -> None:
        out, commands = self._merge(tmp_path, GITHUB, None)
        assert "pull origin dev" in commands, commands
        assert "merged successfully" in out

    def test_nothing_is_pulled_when_the_merge_was_on_another_repository_than_origin(
            self, tmp_path: Path) -> None:
        """The merge is on GitHub, and the base branch here follows origin, which has
        the merge only when something brings it there. A pull from origin would get
        nothing and say nothing; a pull from GitHub would take the local branch off
        the repository it follows."""
        out, commands = self._merge(tmp_path, ELSEWHERE, GITHUB)
        assert [c for c in commands if c.startswith("pull")] == [], commands
        assert "merged successfully" in out
        assert "origin is another repository" in out and "Nothing was pulled" in out

    @pytest.mark.parametrize(("origin", "github", "remote"), [
        (GITHUB, None, "origin"), (ELSEWHERE, GITHUB, "github")])
    def test_a_squash_s_note_is_for_the_commit_on_github(
            self, tmp_path: Path, origin: str, github: str | None, remote: str) -> None:
        """The squashed commit is on GitHub: it is looked for there, not on an origin
        that is another repository and does not have it."""
        _, commands = self._merge(tmp_path, origin, github, "--squash")
        fetched = [c for c in commands if c.startswith("fetch")]
        assert fetched and all(c.startswith(f"fetch {remote} dev") for c in fetched), commands


# ── ci-debug cron-status: whose dev the verdicts are on ─────────────────────

class TestCronStatusWalksGitHubsDev:
    def _walked(self, tmp_path: Path, origin: str, github: str | None) -> str:
        repo = _repo(tmp_path, origin, github)
        for name in ["origin"] + (["github"] if github else []):
            subprocess.run(["git", "update-ref", f"refs/remotes/{name}/dev", "HEAD"], cwd=repo, check=True)
        flows = repo / ".woodpecker"
        flows.mkdir()
        (flows / "full-suite.yml").write_text("when:\n  - event: cron\n")
        res, _ = run_script("ci-debug", repo, ("cron-status",), bindir=bindir_with_fakes(tmp_path),
                            env=_CREDENTIALS)
        return res.stdout + res.stderr

    def test_origin_s_when_origin_is_github(self, tmp_path: Path) -> None:
        assert "walking origin/dev" in self._walked(tmp_path, GITHUB, None)

    def test_the_remote_named_github_s_otherwise(self, tmp_path: Path) -> None:
        """The verdicts are statuses on GitHub's commits; another repository's dev
        can hold commits GitHub has not seen."""
        assert "walking github/dev" in self._walked(tmp_path, ELSEWHERE, GITHUB)


# ── tag-release: main and the tags are GitHub's ─────────────────────────────

TAG_RELEASE = SCRIPTS / "tag-release"
BASH = shutil.which("bash") or "/bin/bash"


def _tag_release_code() -> str:
    return "\n".join(ln for ln in TAG_RELEASE.read_text().splitlines()
                     if not ln.lstrip().startswith("#"))


class TestTagReleaseNamesGitHub:
    def _credentials(self, tmp_path: Path, origin: str, github: str | None,
                     git_exit: int) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        """The script's own lines that name the remote, then its credential check,
        with a git that answers ``remote get-url`` truly and fails ``ls-remote``."""
        text = TAG_RELEASE.read_text()
        block = text[text.index("# >>> github remote"):text.index("# <<< github remote")]
        function = re.search(r"^verify_push_credentials\(\) \{\n.*?^\}$", text, re.S | re.M)
        assert function
        repo = _repo(tmp_path, origin, github)
        real_git = shutil.which("git")
        bindir = tmp_path / "stubs"
        bindir.mkdir()
        log = tmp_path / "git-args.log"
        (bindir / "git").write_text(
            f'#!{BASH}\necho "$*" >> "{log}"\n'
            f'if [[ "$1" == ls-remote ]]; then exit {git_exit}; fi\nexec {real_git} "$@"\n')
        (bindir / "git").chmod(0o755)
        # No login and none to be had: the real gh would wait for a person.
        (bindir / "gh").write_text(f"#!{BASH}\nexit 1\n")
        (bindir / "gh").chmod(0o755)
        script = "\n".join([
            "set -euo pipefail", "RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''", "DRY_RUN=false",
            'run() { "$@"; }', f"SCRIPT_DIR='{SCRIPTS}'", 'ALLOWED_SEATS=("someone")',
            block, function.group(0), "verify_push_credentials"])
        res = subprocess.run([BASH, "-c", script], cwd=repo, capture_output=True, text=True,
                             timeout=30, env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path)})
        return res, log.read_text().splitlines()

    def test_the_credential_probe_asks_the_remote_named_github(self, tmp_path: Path) -> None:
        res, commands = self._credentials(tmp_path, ELSEWHERE, GITHUB, 0)
        assert res.returncode == 0, res.stdout + res.stderr
        assert "ls-remote --heads github" in commands
        assert "Authenticated to github" in res.stdout

    def test_it_asks_origin_when_origin_is_github(self, tmp_path: Path) -> None:
        res, commands = self._credentials(tmp_path, GITHUB, None, 0)
        assert res.returncode == 0 and "ls-remote --heads origin" in commands

    @pytest.mark.parametrize(("github", "said"), [
        ("git@github.com:owner/repo.git", "ssh github whose key is not accepted"),
        ("https://github.com/owner/repo.git", "https github with no working credential helper"),
    ])
    def test_a_probe_that_fails_reads_that_remote_s_url_and_names_it(
            self, tmp_path: Path, github: str, said: str) -> None:
        """The failing arm reads the URL to tell ssh from https. Run from the script's
        own lines, under ``set -u``: a name the script never set would end it there."""
        res, _ = self._credentials(tmp_path, ELSEWHERE, github, 128)
        out = res.stdout + res.stderr
        assert "unbound variable" not in out, out
        assert res.returncode == 1 and said in out, out

    def test_main_and_the_tag_go_to_the_named_remote_and_never_to_origin_by_name(self) -> None:
        code = _tag_release_code()
        dev_sync = code.index("Optional: Sync dev with main")
        before = code[:dev_sync]
        assert re.findall(r"git (?:fetch|pull|push|ls-remote)[^\n]*\borigin\b", before) == []
        for wanted in ['git fetch "$GH_REMOTE" main', 'git pull "$GH_REMOTE" main',
                       'git push "$GH_REMOTE" "$TAG"', 'git push "$GH_REMOTE" ":refs/tags/$TAG"']:
            assert wanted in before, wanted

    def test_the_remote_is_named_before_the_first_step(self) -> None:
        text = TAG_RELEASE.read_text()
        assert text.index("# <<< github remote") < text.index("Step 1: Switch to main")


# ── release-check: main is compared with GitHub's main ──────────────────────

RELEASE_CHECK = SCRIPTS / "release-check"


class TestReleaseCheckComparesWithTheRightRemote:
    def _run(self, tmp_path: Path, branch: str, github_at: str, origin_at: str) -> str:
        """The script's marked block in a checkout whose two remotes are local
        repositories holding ``branch`` at the given commits."""
        text = RELEASE_CHECK.read_text()
        block = text[text.index("# >>> up to date"):text.index("# <<< up to date")]
        repo = tmp_path / "repo"
        repo.mkdir()

        def git(*args: str, cwd: Path = repo) -> str:
            return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                                  text=True).stdout.strip()

        git("init", "-q", "-b", branch)
        git("config", "user.email", "t@e.com")
        git("config", "user.name", "T")
        git("commit", "--allow-empty", "-m", "one")
        git("commit", "--allow-empty", "-m", "two")
        at = {"tip": git("rev-parse", "HEAD"), "behind": git("rev-parse", "HEAD~1")}
        for name, where in (("origin", origin_at), ("github", github_at)):
            bare = tmp_path / f"{name}.git"
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
            git("remote", "add", name, str(bare))
            git("push", "-q", name, f"{at[where]}:refs/heads/{branch}")
        script = "\n".join([
            "set -uo pipefail", f"SCRIPT_DIR='{SCRIPTS}'", f"CURRENT_BRANCH='{branch}'",
            'pass() { echo "PASS: $1"; }', 'warn() { echo "WARN: $1"; }', 'fail() { echo "FAIL: $1"; }',
            block])
        res = subprocess.run([BASH, "-c", script], cwd=repo, capture_output=True, text=True, timeout=60)
        return res.stdout + res.stderr

    def test_on_main_the_remote_named_github_decides(self, tmp_path: Path) -> None:
        """origin's copy of main can be behind GitHub's just after the release pull
        request is merged; the tag is made on GitHub's."""
        out = self._run(tmp_path, "main", github_at="tip", origin_at="behind")
        assert "PASS: Branch up to date with github" in out, out

    def test_on_main_a_checkout_behind_github_is_not_passed_by_origin(self, tmp_path: Path) -> None:
        text = self._run(tmp_path, "main", github_at="behind", origin_at="tip")
        assert "PASS" not in text and "ahead of github" in text, text

    def test_on_any_other_branch_origin_decides(self, tmp_path: Path) -> None:
        out = self._run(tmp_path, "release/v1.2.3", github_at="behind", origin_at="tip")
        assert "PASS: Branch up to date with origin" in out, out


# ── scripts/release: the old one-step release ───────────────────────────────

class TestTheOldReleaseScriptRefuses:
    @pytest.mark.parametrize("argv", [(), ("1.2.3",), ("--dry-run", "1.2.3"), ("--help",)])
    def test_it_does_nothing_and_says_what_to_run(self, tmp_path: Path, argv: tuple[str, ...]) -> None:
        repo = _repo(tmp_path, GITHUB, None)
        bindir, git_log = _recording_git(tmp_path)
        res, logs = run_script("release", repo, argv, bindir=bindir,
                               env=dict(_CREDENTIALS, GIT_LOG=str(git_log)))
        out = res.stdout + res.stderr
        assert res.returncode == 1, out
        assert "prepare-release" in out and "tag-release" in out
        assert _git_commands(git_log) == [] and calls(logs["curl"]) == []

    def test_it_holds_no_push(self) -> None:
        code = "\n".join(ln for ln in (SCRIPTS / "release").read_text().splitlines()
                         if not ln.lstrip().startswith("#"))
        assert "git push" not in code and "git pull" not in code
