# SPDX-License-Identifier: AGPL-3.0-or-later
"""No ``git`` a test starts reaches the network.

The root ``conftest.py`` sets ``GIT_ALLOW_PROTOCOL=file`` for the whole session
(``_hg_git_stays_off_the_network``). These tests show the setting is there, that
without it git does connect (so the listener used here can be reached), and that
with it git makes no connection, fails at once, and still works on a path on disk.

The connection is watched, not assumed: git is pointed at a local port as its proxy,
and the port notes everything that reaches it (``Listener`` in
``tests/_forge_github_harness.py``). Nothing here leaves the machine either way.
"""
# covers: conftest.py

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import _forge_github_harness as H

REAL_URL = "https://github.com/test/repo.git"


def _git(cwd: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, env={**env, "GIT_TERMINAL_PROMPT": "0"},
                          capture_output=True, text=True, timeout=60)


def test_the_session_allows_git_local_paths_only() -> None:
    assert os.environ.get("GIT_ALLOW_PROTOCOL") == "file"


def test_without_the_setting_git_connects(tmp_path: Path) -> None:
    """Proves the need, and that the listener can be reached at all."""
    listener = H.Listener()
    try:
        env = {**os.environ, **listener.as_gits_proxy()}
        env.pop("GIT_ALLOW_PROTOCOL")
        done = _git(tmp_path, "ls-remote", REAL_URL, env=env)
    finally:
        listener.close()
    assert done.returncode != 0
    assert len(listener.hits) == 1 and b"github.com" in listener.hits[0]


def test_with_it_git_makes_no_connection_and_fails_at_once(tmp_path: Path) -> None:
    repo = H.fake_repo(tmp_path, REAL_URL)
    listener = H.Listener()
    try:
        env = {**os.environ, **listener.as_gits_proxy()}
        for command in (("ls-remote", REAL_URL), ("fetch", "origin", "dev"),
                        ("push", "origin", "HEAD:refs/heads/x"), ("pull", "origin", "dev"),
                        ("clone", REAL_URL, str(tmp_path / "copy")),
                        ("ls-remote", "git@github.com:test/repo.git"),
                        ("ls-remote", "git://github.com/test/repo.git")):
            started = time.monotonic()
            done = _git(repo, *command, env=env)
            assert done.returncode != 0, command
            assert "not allowed" in done.stderr, (command, done.stderr)
            assert time.monotonic() - started < 20, command
    finally:
        listener.close()
    assert listener.hits == []


def test_a_remote_that_is_a_path_on_disk_works(tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "dev", str(bare)], check=True)
    repo = H.fake_repo(tmp_path, str(bare))
    env = dict(os.environ)
    assert _git(repo, "push", "--quiet", "origin", "dev", env=env).returncode == 0
    assert _git(repo, "fetch", "--quiet", "origin", "dev", env=env).returncode == 0
    copy = tmp_path / "copy"
    assert _git(tmp_path, "clone", "--quiet", f"file://{bare}", str(copy), env=env).returncode == 0
    assert (copy / ".git").is_dir()
