# SPDX-License-Identifier: AGPL-3.0-or-later
"""pull --from-git's transport: whole mirrors, any one enough, rewrites refused."""

from __future__ import annotations

import subprocess

import pytest

from hypergumbo_social import mirrors, zones
from hypergumbo_social.envelope import build_envelope, mirror_path, serialize
from hypergumbo_social.lists import Relay
from hypergumbo_social.mirrors import mirror_cache, sync_all, sync_mirror

from social_helpers import APPLIES, new_identity, onion, summary_overlay


def _run(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   cwd=cwd, check=True, capture_output=True)


def make_mirror(tmp_path, name, envelopes):
    """A bare repository (file:// URL) holding ``envelopes`` in one commit."""
    work = tmp_path / f"{name}-work"
    work.mkdir()
    _run(work, "init", "--quiet")
    add_commit(work, envelopes)
    bare = tmp_path / f"{name}.git"
    _run(tmp_path, "clone", "--quiet", "--bare", str(work), str(bare))
    # A machine may create every repository with non-fast-forward pushes
    # denied (a template or a system setting). These tests rewrite a mirror's
    # history on purpose, so the mirror says for itself that it allows it.
    _run(bare, "config", "receive.denyNonFastForwards", "false")
    return work, bare, f"file://{bare}"


def add_commit(work, envelopes, push_to=None):
    for env in envelopes:
        path = work / mirror_path(env)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(serialize(env))
    _run(work, "add", "-A")
    _run(work, "commit", "--quiet", "--allow-empty", "-m", "batch")
    if push_to:
        _run(work, "push", "--quiet", "--force", str(push_to), "HEAD:refs/heads/"
             + subprocess.run(["git", "branch", "--show-current"], cwd=work,
                              capture_output=True, text=True).stdout.strip())


def _env(fn):
    return build_envelope(new_identity(), "function_summaries", summary_overlay(fn),
                          applies_to=APPLIES, parents=["ab" * 32])


def test_first_clone_then_incremental_fetch(tmp_path):
    a, b = _env("zz.a"), _env("zz.b")
    work, bare, url = make_mirror(tmp_path, "m", [a])
    cache = tmp_path / "cache"
    path = sync_mirror(url, cache)
    assert path == mirror_cache(cache, url) and (path / mirror_path(a)).is_file()
    add_commit(work, [b], push_to=bare)
    sync_mirror(url, cache)
    assert (path / mirror_path(b)).is_file()


def test_rewritten_history_is_refused_and_cache_kept(tmp_path):
    a = _env("zz.a")
    work, bare, url = make_mirror(tmp_path, "m", [a])
    cache = tmp_path / "cache"
    sync_mirror(url, cache)
    _run(work, "commit", "--quiet", "--amend", "--allow-empty", "-m", "rewritten")
    add_commit(work, [_env("zz.c")], push_to=bare)
    with pytest.raises(OSError, match="rewritten"):
        sync_mirror(url, cache)
    assert (mirror_cache(cache, url) / mirror_path(a)).is_file()


def test_sync_all_tolerates_down_mirrors_and_skips_publish_only(tmp_path):
    _, _, url = make_mirror(tmp_path, "up", [_env("zz.a")])
    relays = [Relay(onion()), Relay(onion(), f"file://{tmp_path}/missing.git"),
              Relay(onion(), url)]
    results, ok = sync_all(relays, tmp_path / "cache")
    assert ok == 1 and [r.path is None for r in results] == [True, False]


def test_disallowed_protocol_is_refused_by_git(tmp_path):
    with pytest.raises(OSError):
        sync_mirror("ext::sh -c touch% /tmp/pwned", tmp_path / "cache")


def test_git_timeout_counts_as_a_down_mirror(tmp_path, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(mirrors, "sync_mirror", slow)
    results, ok = sync_all([Relay(onion(), "https://x.invalid/m.git")], tmp_path)
    assert ok == 0 and results[0].path is None


def test_git_error_without_output_still_says_which_command(tmp_path, monkeypatch):
    class Done:
        returncode, stdout, stderr = 1, "", ""

    monkeypatch.setattr(zones.subprocess, "run", lambda *a, **k: Done())
    with pytest.raises(OSError, match="git clone failed"):
        zones.mirror_git("clone")
