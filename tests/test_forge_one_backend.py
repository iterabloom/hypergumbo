# SPDX-License-Identifier: AGPL-3.0-or-later
"""The merge and release scripts talk to one forge, GitHub, and to nothing else.

How it works. ``scripts/lib/forgejo-api.sh`` decides where the API is from the
URL of ``origin``. A URL whose host is github.com gives ``api.github.com``. Any
other URL is refused: a message on stderr that names the remote and what was
expected, a non-zero status, and no request to any host. There is no second
forge to fall back to and no default address.

Why the refusal is tested this hard. The rule it replaces took every URL that
did not contain ``github.com`` for a Forgejo remote and, for one it did not
recognise, addressed codeberg.org with a token and a repository name cut from
the URL. A checkout whose ``origin`` is a private repository would then have
sent that token, and for a URL with one path piece the remote's host name, to
an outside service. So each script is run here in a repository whose ``origin``
is not GitHub's, behind the harness's fake ``curl``, and the curl log is read:
it must be empty.

A token can also leave by a push: ``git_with_token`` hands git a credential
helper, and git offers it to whatever HTTPS host the remote names. So a ``git``
stand-in in front of the real one records every git command and whether it
carried the credential, and that log is read too.

The tests run the real scripts as subprocesses (bash contributes no Python
coverage), with ``PATH`` replaced by the harness so no real ``curl`` or ``gh``
is reachable. ``prepare-release`` is the exception: it changes directory to
the checkout it lives in, so it is never run whole here; its forge check is a
marked block, and the block is run.
"""
# covers: scripts/lib/forgejo-api.sh
# covers: scripts/lib/github-api.sh
# covers: scripts/auto-pr
# covers: scripts/merge-pr
# covers: scripts/ci-debug
# covers: scripts/contribute
# covers: scripts/list-my-prs
# covers: scripts/verify-tracker-pr
# covers: scripts/prepare-release
# covers: scripts/tag-release
# covers: scripts/release

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _forge_github_harness import (
    LIB,
    SCRIPTS,
    bindir_with_fakes,
    calls,
    fake_fork_repo,
    fake_repo,
    run_lib,
    run_script,
)

#: A stand-in for ``git``: one line for each command, marked CRED when the
#: command was given the token (``git_with_token`` sets the variable for that
#: one process), then the real git.
_GIT_SHIM = """#!/usr/bin/env bash
printf '%s\\t%s\\n' "${{HG_GIT_CRED_TOKEN:+CRED}}" "$*" >> "$GIT_LOG"
exec {real_git} "$@"
"""


def _bindir_recording_git(tmp_path: Path, *, gh: bool = False) -> tuple[Path, Path]:
    """The harness's fake tools plus the recording git. Returns (bindir, git log)."""
    bindir = bindir_with_fakes(tmp_path, gh=gh)
    real_git = shutil.which("git")
    assert real_git
    shim = bindir / "git"
    shim.write_text(_GIT_SHIM.format(real_git=real_git))
    shim.chmod(0o755)
    return bindir, tmp_path / "git.log"


def _git_commands(log: Path) -> list[tuple[bool, str]]:
    """(carried the token, the command line) for each git command recorded."""
    if not log.exists():
        return []
    rows = [ln.split("\t", 1) for ln in log.read_text().splitlines() if "\t" in ln]
    return [(cred == "CRED", args) for cred, args in rows]


def _assert_nothing_left(git_log: Path, curl_log: Path | None) -> None:
    """No request, no push, and the token given to no git command."""
    assert calls(curl_log) == [], calls(curl_log)
    commands = _git_commands(git_log)
    assert [args for cred, args in commands if cred] == []
    assert [args for _, args in commands if re.search(r"(^|\s)(push|ls-remote)(\s|$)", args)] == []

#: Remotes that are not GitHub's. The first is the shape of a private
#: repository reached over SSH with one path piece; the second and third are
#: the forges the old rule knew; the fourth only CONTAINS the name github.com.
NOT_GITHUB = [
    "git@example.invalid:x.git",
    "git@codeberg.org:someone/project.git",
    "https://gitea.example.invalid/someone/project.git",
    "https://notgithub.com.example.invalid/someone/project.git",
]

GITHUB = [
    ("git@github.com:owner/repo.git", "owner/repo"),
    ("https://github.com/owner/repo.git", "owner/repo"),
    ("https://github.com/owner/repo", "owner/repo"),
    ("ssh://git@ssh.github.com:443/owner/repo.git", "owner/repo"),
]


class TestTheLibraryRefusesARemoteThatIsNotGitHub:
    @pytest.mark.parametrize("origin", NOT_GITHUB)
    def test_detect_api_base_refuses_and_sets_no_address(self, tmp_path: Path, origin: str) -> None:
        repo = fake_repo(tmp_path, origin)
        bindir = bindir_with_fakes(tmp_path)
        res, log = run_lib(
            repo,
            'detect_api_base; rc=$?; echo "rc=$rc backend=[${FORGE_BACKEND:-}] api=[${API_BASE:-}]"',
            bindir=bindir,
        )
        assert "rc=1 backend=[] api=[]" in res.stdout, res.stdout + res.stderr
        assert calls(log) == []

    def test_the_message_names_the_remote_and_what_was_expected(self, tmp_path: Path) -> None:
        repo = fake_repo(tmp_path, "git@example.invalid:x.git")
        res, _ = run_lib(repo, "detect_api_base || true", bindir=bindir_with_fakes(tmp_path))
        assert "git@example.invalid:x.git" in res.stderr
        assert "github.com" in res.stderr
        assert "no request" in res.stderr.lower()

    def test_a_credential_in_the_url_is_not_printed(self, tmp_path: Path) -> None:
        repo = fake_repo(tmp_path, "https://someone:s3cr3t-value@example.invalid/a/b.git")
        res, _ = run_lib(repo, "detect_api_base || true", bindir=bindir_with_fakes(tmp_path))
        assert "s3cr3t-value" not in res.stderr + res.stdout
        assert "example.invalid/a/b.git" in res.stderr

    def test_no_codeberg_address_is_ever_derived(self, tmp_path: Path) -> None:
        repo = fake_repo(tmp_path, "git@example.invalid:x.git")
        res, _ = run_lib(
            repo,
            'detect_api_base || true; echo "api=[${API_BASE:-}] web=[$(pr_web_url 7)]"',
            bindir=bindir_with_fakes(tmp_path),
            env={"FORGEJO_API_BASE": "https://forge.example.invalid/api/v1"},
        )
        assert "codeberg" not in res.stdout.lower()
        assert "forge.example.invalid" not in res.stdout
        assert "api=[]" in res.stdout


class TestTheLibraryAcceptsGitHub:
    @pytest.mark.parametrize(("origin", "slug"), GITHUB)
    def test_the_api_address_is_githubs(self, tmp_path: Path, origin: str, slug: str) -> None:
        repo = fake_repo(tmp_path, origin)
        res, _ = run_lib(
            repo,
            'detect_api_base; echo "rc=$? backend=[$FORGE_BACKEND] api=[$API_BASE] web=[$(pr_web_url 7)]"',
            bindir=bindir_with_fakes(tmp_path),
        )
        assert f"rc=0 backend=[github] api=[https://api.github.com/repos/{slug}]" in res.stdout, res.stderr
        assert f"web=[https://github.com/{slug}/pull/7]" in res.stdout


class TestTheCredentialIsTheGitHubTokenAlone:
    def test_the_github_token_is_used(self, tmp_path: Path) -> None:
        repo = fake_repo(tmp_path, "git@github.com:owner/repo.git")
        res, _ = run_lib(
            repo,
            'detect_api_base; resolve_forge_token; echo "tok=[$FORGE_TOKEN]"',
            env={"HG_GITHUB_TOKEN": "gh-token", "FORGEJO_TOKEN": "other-token"},
        )
        assert "tok=[gh-token]" in res.stdout

    def test_a_forgejo_token_is_never_a_fallback(self, tmp_path: Path) -> None:
        repo = fake_repo(tmp_path, "git@github.com:owner/repo.git")
        res, _ = run_lib(
            repo,
            'detect_api_base; resolve_forge_token; echo "tok=[$FORGE_TOKEN]"',
            env={"HG_GITHUB_TOKEN": "", "FORGEJO_TOKEN": "other-token"},
        )
        assert "tok=[]" in res.stdout


class TestTheTestHookNamesOneForge:
    """``HYPERGUMBO_FORGE_BACKEND=github`` lets a test use a local bare
    repository as ``origin``, and does nothing else: a remote on another host
    is refused with the hook set exactly as without it."""

    @pytest.mark.parametrize("prefix", ["", "file://"])
    def test_a_local_path_counts_as_github_with_the_hook(self, tmp_path: Path, prefix: str) -> None:
        repo = fake_repo(tmp_path, prefix + str(tmp_path / "bare.git"))
        res, _ = run_lib(
            repo,
            'detect_forge_backend; echo "rc=$? backend=[$FORGE_BACKEND]"',
            env={"HYPERGUMBO_FORGE_BACKEND": "github"},
        )
        assert "rc=0 backend=[github]" in res.stdout, res.stderr

    def test_a_local_path_is_refused_without_the_hook(self, tmp_path: Path) -> None:
        repo = fake_repo(tmp_path, str(tmp_path / "bare.git"))
        res, _ = run_lib(repo, 'detect_forge_backend; echo "rc=$? backend=[${FORGE_BACKEND:-}]"')
        assert "rc=1 backend=[]" in res.stdout

    @pytest.mark.parametrize("origin", NOT_GITHUB)
    def test_the_hook_does_not_admit_a_remote_on_another_host(self, tmp_path: Path, origin: str) -> None:
        repo = fake_repo(tmp_path, origin)
        bindir = bindir_with_fakes(tmp_path)
        res, log = run_lib(
            repo,
            'detect_api_base; echo "rc=$? backend=[${FORGE_BACKEND:-}] api=[${API_BASE:-}]"',
            bindir=bindir,
            env={"HYPERGUMBO_FORGE_BACKEND": "github"},
        )
        assert "rc=1 backend=[] api=[]" in res.stdout, res.stdout + res.stderr
        assert calls(log) == []

    @pytest.mark.parametrize("value", ["forgejo", "gitea", "codeberg", "GitHub "])
    def test_any_other_value_is_refused(self, tmp_path: Path, value: str) -> None:
        repo = fake_repo(tmp_path, "git@github.com:owner/repo.git")
        res, _ = run_lib(
            repo,
            'detect_forge_backend; echo "rc=$? backend=[${FORGE_BACKEND:-}]"',
            env={"HYPERGUMBO_FORGE_BACKEND": value},
        )
        assert "rc=1 backend=[]" in res.stdout
        assert "HYPERGUMBO_FORGE_BACKEND" in res.stderr


#: Each script, with arguments that take it as far as finding its forge.
SCRIPTS_THAT_NAME_A_FORGE = [
    ("merge-pr", ("123",)),
    ("ci-debug", ("runs",)),
    ("ci-debug", ("status",)),
    ("list-my-prs", ()),
    ("verify-tracker-pr", ("123",)),
    ("auto-pr", ("--foreground", "--title", "a change")),
    ("auto-pr", ("flush",)),
    ("auto-pr", ("gov-cleanup", "123")),
]

_CREDENTIALS = {"HG_GITHUB_TOKEN": "gh-token", "HG_GITHUB_USER": "someone",
                "FORGEJO_TOKEN": "other-token", "FORGEJO_USER": "someone"}


class TestEveryScriptRefusesWithNoRequest:
    @pytest.mark.parametrize(("script", "argv"), SCRIPTS_THAT_NAME_A_FORGE)
    @pytest.mark.parametrize("origin", NOT_GITHUB)
    @pytest.mark.parametrize("hook", [None, "github"])
    def test_it_stops_with_the_message_and_sends_nothing(
        self, tmp_path: Path, script: str, argv: tuple[str, ...], origin: str, hook: str | None
    ) -> None:
        repo = fake_repo(tmp_path, origin, branch="someone/feat/a-change")
        bindir, git_log = _bindir_recording_git(tmp_path)
        env = dict(_CREDENTIALS, GIT_LOG=str(git_log))
        if hook:
            env["HYPERGUMBO_FORGE_BACKEND"] = hook
        if argv == ("flush",):
            # A queue with one entry, so the flush has something to send.
            (repo / ".git" / "PR_QUEUE").write_text(
                '{"vpr":1,"branch":"someone/feat/a-change","base":"dev","title":"a change",'
                '"desc":"","sha":"0","ts":"2026-01-01T00:00:00Z"}\n'
            )
        sentinel = tmp_path / "result.json"
        env["AUTOPR_RESULT_FILE"] = str(sentinel)
        env["AUTOPR_HISTORY_FILE"] = str(tmp_path / "history.jsonl")
        res, logs = run_script(script, repo, argv, bindir=bindir, env=env)
        out = res.stdout + res.stderr
        assert res.returncode != 0, out
        assert "is not a github.com repository" in out, out
        assert "codeberg.org/api" not in out
        _assert_nothing_left(git_log, logs["curl"])
        if script == "auto-pr":
            # A named outcome, not an undeclared abort, and nothing queued.
            assert json.loads(sentinel.read_text())["final_state"] == "refused_remote_not_github"
            assert "CONVERGENCE VIOLATION" not in out
            if argv != ("flush",):
                assert not (repo / ".git" / "PR_QUEUE").exists()


class TestContributeRefusesEitherRemote:
    """``contribute`` opens the pull request on ``upstream`` and pushes, with
    the token, to ``origin`` (the fork): each must be GitHub's."""

    def _run(self, tmp_path: Path, repo: Path) -> tuple[subprocess.CompletedProcess[str], Path, dict]:
        bindir, git_log = _bindir_recording_git(tmp_path, gh=True)
        res, logs = run_script(
            "contribute", repo, ("--title", "a change"), bindir=bindir, env=dict(_CREDENTIALS, GIT_LOG=str(git_log))
        )
        return res, git_log, logs

    @pytest.mark.parametrize("upstream", NOT_GITHUB)
    def test_an_upstream_that_is_not_github(self, tmp_path: Path, upstream: str) -> None:
        repo = fake_repo(tmp_path, "git@github.com:someone/fork.git", upstream=upstream, branch="feature")
        res, git_log, logs = self._run(tmp_path, repo)
        out = res.stdout + res.stderr
        assert res.returncode != 0, out
        assert "is not a github.com repository" in out, out
        _assert_nothing_left(git_log, logs["curl"])
        assert calls(logs["gh"]) == []

    @pytest.mark.parametrize("origin", NOT_GITHUB)
    def test_a_fork_that_is_not_github(self, tmp_path: Path, origin: str) -> None:
        repo = fake_repo(tmp_path, origin, upstream="git@github.com:owner/repo.git", branch="feature")
        res, git_log, logs = self._run(tmp_path, repo)
        out = res.stdout + res.stderr
        assert res.returncode != 0, out
        assert "is not a github.com repository" in out, out
        _assert_nothing_left(git_log, logs["curl"])
        assert calls(logs["gh"]) == []

    def test_a_local_fork_is_refused_without_the_hook(self, tmp_path: Path) -> None:
        repo = fake_fork_repo(tmp_path, upstream="https://github.com/owner/repo.git")
        res, git_log, logs = self._run(tmp_path, repo)
        assert res.returncode != 0
        assert "is not a github.com repository" in res.stdout + res.stderr
        _assert_nothing_left(git_log, logs["curl"])

    def test_the_older_user_name_variable_is_not_read(self, tmp_path: Path) -> None:
        repo = fake_repo(tmp_path, "git@github.com:someone/fork.git",
                         upstream="git@github.com:owner/repo.git", branch="feature")
        bindir, git_log = _bindir_recording_git(tmp_path, gh=True)
        res, _ = run_script(
            "contribute", repo, ("--title", "a change"), bindir=bindir,
            env={"HG_GITHUB_TOKEN": "gh-token", "FORGEJO_USER": "someone", "GIT_LOG": str(git_log)},
        )
        assert res.returncode != 0
        assert "HG_GITHUB_USER not set" in res.stdout + res.stderr


class TestPrepareReleaseAsksBeforeItChangesAnything:
    """The script changes directory to its own checkout, so only its marked
    forge check is run here, in a throwaway repository."""

    @staticmethod
    def _block() -> str:
        text = (SCRIPTS / "prepare-release").read_text()
        start, end = "# >>> forge check", "# <<< forge check"
        assert text.count(start) == 1 and text.count(end) == 1
        return text[text.index(start):text.index(end)]

    def _run(self, tmp_path: Path, origin: str) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
        repo = fake_repo(tmp_path, origin)
        bindir, git_log = _bindir_recording_git(tmp_path)
        script = tmp_path / "block.sh"
        script.write_text(
            "set -euo pipefail\nRED=''; NC=''\n"
            f"SCRIPT_DIR='{SCRIPTS}'\n{self._block()}\necho REACHED-STEP-2\n"
        )
        res, logs = run_script(script, repo, bindir=bindir, env=dict(_CREDENTIALS, GIT_LOG=str(git_log)))
        return res, git_log, logs["curl"]

    @pytest.mark.parametrize("origin", NOT_GITHUB)
    def test_a_remote_that_is_not_github_stops_it(self, tmp_path: Path, origin: str) -> None:
        res, git_log, curl_log = self._run(tmp_path, origin)
        out = res.stdout + res.stderr
        assert res.returncode == 1, out
        assert "is not a github.com repository" in out
        assert "REACHED-STEP-2" not in out
        _assert_nothing_left(git_log, curl_log)

    def test_a_github_remote_passes(self, tmp_path: Path) -> None:
        res, _, _ = self._run(tmp_path, "git@github.com:owner/repo.git")
        assert res.returncode == 0, res.stdout + res.stderr
        assert "REACHED-STEP-2" in res.stdout

    def test_the_check_comes_before_the_first_step_that_writes(self) -> None:
        text = (SCRIPTS / "prepare-release").read_text()
        assert text.index("# >>> forge check") < text.index("Step 2: Bump version")

    def test_no_second_way_to_open_the_pull_request(self) -> None:
        text = (SCRIPTS / "prepare-release").read_text()
        assert "FORGE_LABEL" not in text
        assert text.count("create_pr ") == 1


class TestNoScriptChoosesAnotherForge:
    """Static: the shell sources hold no second forge to choose."""

    FILES = [
        "lib/forgejo-api.sh",
        "lib/github-api.sh",
        "lib/secret-args.sh",
        "auto-pr",
        "merge-pr",
        "ci-debug",
        "contribute",
        "prepare-release",
        "tag-release",
        "release",
        "list-my-prs",
        "verify-tracker-pr",
    ]

    #: Functions that existed only for the other forge.
    GONE = [
        "print_desync_recovery_hint",
        "_merge_failure_is_desync",
        "_attempt_desync_resync_push",
        "_find_run_number_via_runs",
        "_find_run_number_via_tasks",
        "_find_job_from_html",
        "_find_job_from_log_probe",
        "parse_pr_from_push",
        "_autopr_branch_push_fallback",
        "_autopr_is_already_merged_rejection",
        "_ops_union_restore_file",
        "_ops_union_restore_dir",
        "_pr_landed_in_base",
    ]

    @staticmethod
    def _code(path: Path) -> str:
        """The file without its comment lines (a comment may tell the history)."""
        return "\n".join(ln for ln in path.read_text().splitlines() if not ln.lstrip().startswith("#"))

    @pytest.mark.parametrize("name", FILES)
    def test_no_codeberg_address_in_code(self, name: str) -> None:
        assert not re.search(r"codeberg\.org", self._code(SCRIPTS / name)), name

    @pytest.mark.parametrize("name", FILES)
    def test_no_branch_on_a_forgejo_backend(self, name: str) -> None:
        code = self._code(SCRIPTS / name)
        assert not re.search(r"FORGE_BACKEND:-forgejo", code), name
        assert not re.search(r"FORGE_BACKEND[^\n]*[!=]=\s*\"?forgejo", code), name

    @pytest.mark.parametrize("name", FILES)
    def test_no_agit_push(self, name: str) -> None:
        assert "refs/for/" not in self._code(SCRIPTS / name), name

    @pytest.mark.parametrize("name", FILES)
    def test_no_forgejo_variable_is_read(self, name: str) -> None:
        assert not re.search(r"FORGEJO_(TOKEN|USER|API_BASE)", self._code(SCRIPTS / name)), name

    @pytest.mark.parametrize("name", FILES)
    def test_the_functions_of_the_other_forge_are_gone(self, name: str) -> None:
        text = (SCRIPTS / name).read_text()
        assert [fn for fn in self.GONE if re.search(rf"\b{fn}\b", text)] == [], name

    def test_the_library_file_is_the_one_the_harness_sources(self) -> None:
        assert LIB == SCRIPTS / "lib" / "forgejo-api.sh"
