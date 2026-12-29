# SPDX-License-Identifier: AGPL-3.0-or-later
"""Behavioral tests for ``scripts/contribute``, the fork-to-pull-request path.

``contribute`` is what an outside contributor runs: it pushes the branch to
their fork (``origin``) and opens the pull request on the ``upstream`` remote.
Both are GitHub's. With a working ``gh`` it uses ``gh pr create``, which also
makes the fork; with ``gh`` missing or unable to complete a request it falls
back to the REST API through the forge library.

How it is tested. The real script runs as a subprocess behind the harness's
fake ``curl`` and, where a test asks for one, fake ``gh``. The fork here is a
local bare repository, so the push is real and offline; a local path is not a
github.com URL, so every run sets ``HYPERGUMBO_FORGE_BACKEND=github``, the
test hook that lets a local path stand for the GitHub repository. What the
script does with a remote on another host is in ``test_forge_one_backend.py``.
Bash contributes no Python coverage.
"""

from __future__ import annotations

import json

from _forge_github_harness import (
    bindir_with_fakes,
    calls,
    fake_fork_repo,
    run_script,
)

# HG_GITHUB_USER deliberately DIFFERS from the fork owner ("myuser", the
# fake_fork_repo default) so the head-ref assertions prove the head derives from
# FORK_SLUG (FORK_OWNER) and not from $USER/HG_GITHUB_USER. The harness sets
# HG_GITHUB_TOKEN=tok.
# CONTRIBUTE_NO_FETCH: the upstream here is a URL nothing serves, and the run
# would otherwise try to fetch its dev.
_ENV = {
    "HG_GITHUB_USER": "botuser",
    "CONTRIBUTE_NO_FETCH": "1",
    "HYPERGUMBO_FORGE_BACKEND": "github",
}


def _val_after(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv else None

_GH_UP = "https://github.com/up/r.git"


def _gh_calls(logs):
    return calls(logs["gh"])


class TestGitHubGhArm:
    def test_gh_pr_create_invoked_with_cross_fork_head(self, tmp_path):
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path, gh=True)
        r, logs = run_script(
            "contribute", repo,
            env=dict(_ENV, GH_PR_CREATE_URL="https://github.com/up/r/pull/42"),
            bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "https://github.com/up/r/pull/42" in r.stdout
        assert "codeberg.org" not in r.stdout
        create = [a for a in _gh_calls(logs) if a[:2] == ["pr", "create"]]
        assert create, _gh_calls(logs)
        argv = create[0]
        assert "--repo" in argv and "up/r" in argv
        assert "--base" in argv and "dev" in argv
        # FORK_OWNER (myuser), NOT HG_GITHUB_USER (botuser).
        assert "myuser:feature" in argv
        # gh pr list must use the BARE branch for --head (gh maps it to the
        # bare headRefName) and select by head repo owner in the JSON.
        lst = [a for a in _gh_calls(logs) if a[:2] == ["pr", "list"]]
        assert lst, _gh_calls(logs)
        largv = lst[0]
        assert _val_after(largv, "--head") == "feature"
        assert any("headRepositoryOwner" in a for a in largv)

    def test_gh_existing_pr_short_circuits(self, tmp_path):
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path, gh=True)
        r, logs = run_script(
            "contribute", repo,
            env=dict(_ENV, GH_PR_LIST="7"),
            bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "already exists" in r.stdout
        assert "up/r/pull/7" in r.stdout
        subs = [a[:2] for a in _gh_calls(logs)]
        assert ["pr", "list"] in subs
        assert ["pr", "create"] not in subs

    def test_gh_create_failure_prints_compare_url(self, tmp_path):
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path, gh=True)
        r, _ = run_script(
            "contribute", repo,
            env=dict(_ENV, GH_EXIT="1"),
            bindir=bindir,
        )
        assert r.returncode == 1
        assert "Failed to create PR" in r.stdout
        assert "compare/dev...myuser:feature" in r.stdout


class TestGitHubFallbackWhenGhAbsent:
    def test_github_without_gh_falls_back_to_api_post(self, tmp_path):
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path)  # no gh
        r, logs = run_script(
            "contribute", repo,
            fixtures=[
                {"match": "pulls?state=open", "code": 200, "body": "[]"},
                {"match": "POST", "code": 201, "body": json.dumps({"number": 8})},
            ],
            env=_ENV, bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "https://github.com/up/r/pull/8" in r.stdout
        posts = [c for c in calls(logs["curl"]) if c["method"] == "POST"]
        assert posts and "api.github.com/repos/up/r/pulls" in posts[0]["url"]


class TestGitHubFallbackWhenGhIsBrokenNotAbsent:
    """PRESENCE IS NOT FUNCTION — the gap the absent-gh test above cannot see.

    ``TestGitHubFallbackWhenGhAbsent`` covers gh *missing*. The failure that
    actually occurred was gh **installed and non-functional**: Ubuntu's packaged
    build (2.45.0-1ubuntu0.3) emits a malformed User-Agent — ``GitHub CLI `` with
    a trailing space, version never injected — and api.github.com rejects it as
    an HTTP/2 PROTOCOL_ERROR, so every gh API call fails while ``command -v gh``
    succeeds. contribute took the gh arm and exited 1 with "Failed to create PR"
    even though the curl arm a few lines below, which auto-pr drives against the
    same API daily, would have worked.

    Same class as INV-rupid ("is the library importable" != "are the weights on
    disk") and WI-dojud ("is the binary present" != "is the backend on").
    """

    def test_broken_gh_falls_back_to_api_post_instead_of_failing(self, tmp_path):
        """The positive control: gh is on PATH, and every gh call fails.

        Before the fix this reached ``gh pr create``, which fails under
        GH_EXIT=1, and the script exited 1. The assertion that pins it is not
        merely rc==0 — it is that ``pr create`` was never attempted.
        """
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path, gh=True)   # gh PRESENT...
        r, logs = run_script(
            "contribute", repo,
            fixtures=[
                {"match": "pulls?state=open", "code": 200, "body": "[]"},
                {"match": "POST", "code": 201, "body": json.dumps({"number": 11})},
            ],
            # ...and non-functional: the usability probe fails, as does any
            # other gh call, exactly as the broken build behaves.
            env={**_ENV, "GH_AUTH_EXIT": "1", "GH_EXIT": "1"},
            bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "https://github.com/up/r/pull/11" in r.stdout

        subs = [c[:2] for c in _gh_calls(logs)]
        assert ["pr", "create"] not in subs, (
            f"took the gh arm despite gh being unusable: {subs}"
        )
        posts = [c for c in calls(logs["curl"]) if c["method"] == "POST"]
        assert posts and "api.github.com/repos/up/r/pulls" in posts[0]["url"]

    def test_broken_gh_says_why_it_fell_back(self, tmp_path):
        """A silent fallback reads as the script ignoring an installed gh."""
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path, gh=True)
        r, _ = run_script(
            "contribute", repo,
            fixtures=[
                {"match": "pulls?state=open", "code": 200, "body": "[]"},
                {"match": "POST", "code": 201, "body": json.dumps({"number": 12})},
            ],
            env={**_ENV, "GH_AUTH_EXIT": "1", "GH_EXIT": "1"},
            bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "cannot complete an API request" in r.stdout
        assert "gh auth status" in r.stdout

    def test_working_gh_still_takes_the_gh_arm(self, tmp_path):
        """NEGATIVE CONTROL. Without this, a probe that always returned false
        would pass every test above while silently retiring the gh arm."""
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path, gh=True)
        r, logs = run_script(
            "contribute", repo,
            env={**_ENV, "GH_AUTH_EXIT": "0"},
            bindir=bindir,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        subs = [c[:2] for c in _gh_calls(logs)]
        assert ["pr", "create"] in subs, f"gh arm was not taken: {subs}"
        assert "cannot complete an API request" not in r.stdout


class TestForkOwnerSetting:
    """The fork owner is read from HG_GITHUB_USER, the name the contributor
    docs give, and from nothing else."""

    def _run(self, tmp_path, env):
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path, gh=True)
        r, _logs = run_script(
            "contribute", repo, bindir=bindir,
            env={**env, "CONTRIBUTE_NO_FETCH": "1", "HYPERGUMBO_FORGE_BACKEND": "github"},
        )
        return r

    def test_hg_github_user_passes_the_guard(self, tmp_path):
        r = self._run(tmp_path, {"HG_GITHUB_USER": "botuser"})
        assert r.returncode == 0, r.stdout + r.stderr

    def test_the_older_name_alone_does_not_pass_the_guard(self, tmp_path):
        r = self._run(tmp_path, {"FORGEJO_USER": "botuser"})
        assert r.returncode == 1
        assert "HG_GITHUB_USER not set" in r.stdout

    def test_an_empty_hg_github_user_is_unset(self, tmp_path):
        r = self._run(tmp_path, {"HG_GITHUB_USER": "", "FORGEJO_USER": "botuser"})
        assert r.returncode == 1
        assert "HG_GITHUB_USER not set" in r.stdout

    def test_neither_set_names_hg_github_user(self, tmp_path):
        r = self._run(tmp_path, {})
        assert r.returncode == 1
        assert "HG_GITHUB_USER not set" in r.stdout
        assert "FORGEJO_USER" not in r.stdout


class TestMissingCredentialNamesTheSetting:
    """With no token the run stops and names HG_GITHUB_TOKEN, the one setting
    it reads."""

    def _run(self, tmp_path, extra):
        repo = fake_fork_repo(tmp_path, upstream=_GH_UP)
        bindir = bindir_with_fakes(tmp_path)
        env = {**_ENV, "HG_GITHUB_TOKEN": "", **extra}
        r, logs = run_script("contribute", repo, env=env, bindir=bindir)
        return r, logs

    def test_no_token_names_hg_github_token(self, tmp_path):
        r, logs = self._run(tmp_path, {})
        assert r.returncode == 1
        assert "no forge credential" in r.stdout
        assert "Set HG_GITHUB_TOKEN" in r.stdout
        assert "FORGEJO_TOKEN" not in r.stdout
        assert calls(logs["curl"]) == []

    def test_a_forgejo_token_alone_is_no_credential(self, tmp_path):
        r, logs = self._run(tmp_path, {"FORGEJO_TOKEN": "other"})
        assert r.returncode == 1
        assert "Set HG_GITHUB_TOKEN" in r.stdout
        assert calls(logs["curl"]) == []
