# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests that the GitHub-arm harness actually isolates the tools it fakes.

``tests/_forge_github_harness.py`` stubs the network by putting fake ``curl``
and (optionally) ``gh`` binaries on ``PATH``. A directory merely **prepended**
to the inherited ``PATH`` intercepts only the tools it remembers to fake —
anything else falls through to the real binary.

Concretely: ``bindir_with_fakes(gh=False)`` places no fake ``gh``; with a
prepend, ``/usr/bin/gh`` stays resolvable, ``scripts/contribute``'s
``gh_is_usable`` probe finds it, and the class literally named
``TestGitHubFallbackWhenGhAbsent`` runs with ``gh`` present. On a machine with
``gh`` installed the real binary calls ``https://api.github.com`` and the test
fails (HTTP 401); on a runner with no ``gh`` it passes for a reason that has
nothing to do with the code under test.

No PATH-*prepend* trick can fix this. A shim satisfies ``command -v``; a
directory or a dangling symlink named ``gh`` is skipped and the search
continues to the real one; and ``gh`` lives in ``/usr/bin`` here, so dropping
its directory would also drop ``git``, ``sed`` and ``awk``. The harness
therefore builds a **shadow directory** — one symlink per executable found on
the inherited ``PATH``, minus ``gh`` — and runs scripts with ``PATH`` set to
the fake bindir plus that shadow. The only ``gh`` reachable from a harnessed
script is a fake one the test asked for.

These tests pin the guarantee itself rather than any single caller, because
the failure mode is silent: an un-faked tool *works*, so nothing looks wrong.
"""

# covers: tests/_forge_github_harness.py

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import _forge_github_harness as H


def _probe(env: dict, cmd: str) -> bool:
    """True when ``cmd`` resolves on the PATH carried by ``env``."""
    return subprocess.run(
        ["bash", "-c", f"command -v {cmd} >/dev/null 2>&1"],
        env=env,
    ).returncode == 0


class TestGhIsGenuinelyAbsent:
    """``gh=False`` must mean ``gh`` cannot be found, not merely un-faked."""

    def test_real_gh_is_not_reachable(self, tmp_path: Path) -> None:
        bindir = H.bindir_with_fakes(tmp_path)  # gh=False
        env, _ = H._base_env(bindir, tmp_path, None)
        assert not _probe(env, "gh"), (
            "a real gh is reachable from the harness PATH, so any test "
            "asserting the no-gh fallback is measuring the wrong branch"
        )

    def test_the_fake_gh_is_reachable_when_requested(self, tmp_path: Path) -> None:
        """Positive control: the isolation must not break gh=True."""
        bindir = H.bindir_with_fakes(tmp_path, gh=True)
        env, _ = H._base_env(bindir, tmp_path, None)
        assert _probe(env, "gh")

    def test_ordinary_tools_still_resolve(self, tmp_path: Path) -> None:
        """Isolation must not cost the scripts their actual dependencies.

        scripts/contribute invokes all of these; losing one would turn a
        genuine assertion into a spurious failure.
        """
        bindir = H.bindir_with_fakes(tmp_path)
        env, _ = H._base_env(bindir, tmp_path, None)
        for tool in (
            "git", "sed", "awk", "grep", "head", "tail",
            "tr", "wc", "dirname", "python3",
        ):
            assert _probe(env, tool), f"{tool} unreachable under harness PATH"

    def test_git_actually_runs(self, tmp_path: Path) -> None:
        """`command -v` resolving is not the same as the binary working."""
        bindir = H.bindir_with_fakes(tmp_path)
        env, _ = H._base_env(bindir, tmp_path, None)
        r = subprocess.run(
            ["bash", "-c", "git --version"],
            env=env, capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr
        assert "git version" in r.stdout


class TestCredentialScrub:
    """The harness must not hand a live token to a subprocess."""

    def test_gh_native_token_vars_are_scrubbed(self, tmp_path: Path) -> None:
        """``gh`` reads GH_TOKEN / GITHUB_TOKEN, so the scrub removes them.

        Scrubbing only FORGEJO_TOKEN and HG_GITHUB_TOKEN, which ``gh`` does
        not consult, would pass the two it does straight through.
        """
        bindir = H.bindir_with_fakes(tmp_path)
        marker = "sentinel-not-a-real-token"
        for var in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN"):
            os.environ[var] = marker
        try:
            env, _ = H._base_env(bindir, tmp_path, None)
            leaked = [v for v in ("GH_TOKEN", "GITHUB_TOKEN",
                                  "GH_ENTERPRISE_TOKEN") if v in env]
            assert not leaked, f"harness passes {leaked} through to subprocesses"
        finally:
            for var in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN"):
                os.environ.pop(var, None)


class TestShadowDirectoryIsRemoved:
    """The shadow directory must not outlive the process that built it.

    It holds one symlink per executable on ``PATH`` (thousands). Left behind
    by every test process, these directories exhaust a tmpfs ``/tmp``'s
    inodes, and unrelated tests then fail with ``No space left on device``
    while ``df`` shows free blocks.
    """

    _PROBE = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import _forge_github_harness as H; print(H._gh_free_path())"
    )

    def _run(self, tmp_path: Path, tail: str = "") -> Path:
        r = subprocess.run(
            [sys.executable, "-c", self._PROBE + tail, str(Path(H.__file__).parent)],
            capture_output=True, text=True,
            env={**os.environ, "TMPDIR": str(tmp_path)},
        )
        shadow = Path(r.stdout.strip())
        # Reach before absence: the path printed must be the one the process
        # built under this test's own temp root, or "gone" proves nothing.
        assert shadow.name == "bin" and shadow.parent.parent == tmp_path, r.stderr
        return shadow

    def test_gone_after_a_normal_exit(self, tmp_path: Path) -> None:
        shadow = self._run(tmp_path)
        assert not shadow.parent.exists(), f"{shadow.parent} was left behind"

    def test_gone_after_sys_exit_and_after_an_uncaught_error(self, tmp_path: Path) -> None:
        for tail in ("; sys.exit(3)", "; raise RuntimeError('x')"):
            shadow = self._run(tmp_path, tail)
            assert not shadow.parent.exists(), f"{tail}: {shadow.parent} left behind"

    def test_exists_while_the_process_runs(self, tmp_path: Path) -> None:
        """Positive control: removal must happen at exit, not before use."""
        shadow = self._run(
            tmp_path,
            "; import os; assert os.path.islink(os.path.join(H._gh_free_path(), 'git'))",
        )
        assert not shadow.parent.exists()


class TestGitCannotReachTheNetwork:
    """A harnessed script's ``git`` is the real one, and the throwaway repo's origin is
    a real URL (``https://github.com/test/repo.git``): backend detection reads it.

    Left as it is, every ``git fetch origin`` a script makes is a connection to the
    real github.com. With the internet up it is refused in a fraction of a second, so
    nothing shows. With the internet cut and packets dropped, the connection waits
    for minutes: a test with a 90 second limit fails, and one that stays under its
    limit passes a minute late. Both were seen in a pipeline run with no network.

    So the harness lets git use local paths and nothing else. The failure a script
    sees is the one it saw before (the fetch did not work), at once and everywhere.
    """

    COMMANDS = (
        "git fetch origin dev --quiet",
        "git ls-remote origin",
        "git push origin HEAD:refs/heads/x",
        "git pull origin dev",
    )

    def test_no_git_command_of_a_harnessed_script_connects(self, tmp_path: Path) -> None:
        repo = H.fake_repo(tmp_path, "https://github.com/test/repo.git")
        listener = H.Listener()
        try:
            for command in self.COMMANDS:
                started = time.monotonic()
                done, _ = H.run_lib(repo, f'{command}; echo "rc=$?"',
                                    env=listener.as_gits_proxy())
                took = time.monotonic() - started
                assert "rc=0" not in done.stdout, f"{command}: {done.stdout}{done.stderr}"
                assert "rc=" in done.stdout
                assert took < 20, f"{command} took {took:.0f}s"
        finally:
            listener.close()
        assert listener.hits == [], (
            f"a harnessed script's git made {len(listener.hits)} connection(s): "
            f"{listener.hits[:3]}")

    def test_the_listener_does_see_a_git_that_is_not_harnessed(self, tmp_path: Path) -> None:
        """Without this the test above would pass with a listener nothing can reach."""
        repo = H.fake_repo(tmp_path, "https://github.com/test/repo.git")
        listener = H.Listener()
        try:
            env = {**os.environ, **listener.as_gits_proxy(), "GIT_TERMINAL_PROMPT": "0"}
            env.pop("GIT_ALLOW_PROTOCOL", None)
            done = subprocess.run(["git", "ls-remote", "origin"], cwd=repo, env=env,
                                  capture_output=True, text=True, timeout=60)
        finally:
            listener.close()
        assert done.returncode != 0
        assert len(listener.hits) == 1 and b"github.com" in listener.hits[0]

    def test_an_ssh_origin_is_refused_without_starting_ssh(self, tmp_path: Path) -> None:
        repo = H.fake_repo(tmp_path, "git@github.com:test/repo.git")
        bindir = H.bindir_with_fakes(tmp_path)
        ran = tmp_path / "ssh-ran"
        (bindir / "ssh").write_text(f"#!/bin/sh\necho ran > {ran}\nexit 255\n")
        (bindir / "ssh").chmod(0o755)
        done, _ = H.run_lib(repo, 'git fetch origin dev; echo "rc=$?"', bindir=bindir)
        assert "rc=0" not in done.stdout and "rc=" in done.stdout
        assert not ran.exists(), "git started ssh for a harnessed script"

    def test_a_local_remote_still_works(self, tmp_path: Path) -> None:
        """Tests that give the repo a bare repository on disk as its remote keep it."""
        bare = tmp_path / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "dev", str(bare)], check=True)
        repo = H.fake_repo(tmp_path, str(bare))
        done, _ = H.run_lib(
            repo, 'git push --quiet origin dev && git fetch --quiet origin dev; echo "rc=$?"')
        assert "rc=0" in done.stdout, done.stdout + done.stderr
        assert subprocess.run(["git", "rev-parse", "refs/remotes/origin/dev"], cwd=repo,
                              capture_output=True, text=True).stdout.strip()
