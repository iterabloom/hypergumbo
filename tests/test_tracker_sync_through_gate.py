# SPDX-License-Identifier: AGPL-3.0-or-later
"""The tracker's sync, merged by the real push guard and worker.

``htrac sync`` has a path for a remote that is no forge and merges what is
pushed to it (``hypergumbo_tracker.sync``, backend ``push``). The tracker
package tests that path against a stand-in for such a remote, because the
package is published on its own and cannot depend on this repository's
scripts. This file is the other half: the tracker's real ``preflight_check``
and ``do_sync`` against the real ``pre-receive`` guard and worker of
``scripts/homelab``, so the two agree on the one thing they share, the result
the worker leaves at ``refs/results/heads/<branch>``.

The lab's repository is given ``receive.denyNonFastForwards``, as a repository
made with ``git init --bare --shared`` has: no branch there can be replaced by
a push, forced or leased.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from _homelab_harness import Clone, Lab, gitio, lab_config, make_lab
from hypergumbo_tracker import sync

OPS = ".agent/tracker/.ops"
WORKSPACE_OPS = ".agent/tracker-workspace/.ops"
TOKENS = ("HG_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", "FORGEJO_TOKEN", "FORGEJO_USER")


@pytest.fixture()
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    made = make_lab(tmp_path, monkeypatch)
    gitio.git(made.bare, "config", "receive.denyNonFastForwards", "true")
    for name in TOKENS:
        monkeypatch.delenv(name, raising=False)
    # The tracker's own git calls push as this agent.
    monkeypatch.setenv(lab_config.PUSHER_VARIABLE, "agent-a")
    return made


@pytest.fixture()
def checkout(lab: Lab) -> Clone:
    """An agent's clone on ``dev`` with ops to sync, of a lab that has judged one
    change already (so it shows the refs such a remote keeps)."""
    agent = lab.clone("agent-a")
    agent.git("config", "user.name", "Agent")
    agent.git("config", "user.email", "agent@example.invalid")
    agent.work("someone/feat/first", {"src/first.py": "x = 1\n"})
    lab.drain()
    agent.git("fetch", "--quiet", "origin")
    agent.git("checkout", "--quiet", "-B", "dev", "origin/dev")
    for folder, name, text in ((OPS, ".WI-a.ops", "one\ntwo\n"), (WORKSPACE_OPS, ".WI-w.ops", "mine\n")):
        (agent.path / folder).mkdir(parents=True)
        (agent.path / folder / name).write_text(text)
    return agent


@contextmanager
def the_worker(lab: Lab, before: Callable[[], None] | None = None) -> Iterator[None]:
    """Drain the lab's queue as the worker does, calling ``before`` ahead of each look."""
    stop = threading.Event()
    errors: list[BaseException] = []

    def work() -> None:
        try:
            while not stop.is_set():
                # The hook sees an entry before the worker takes it: the queue is read
                # first, and the worker takes what is queued only in a round whose
                # first reading was not empty (tests/test_autopr_gate.py, Gate.run).
                queued = lab.queue()
                if before is not None:
                    before()
                if queued or before is None:
                    lab.drain()
                time.sleep(0.05)
        except BaseException as error:  # shown by the test's own thread
            errors.append(error)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=60)
    assert errors == [], errors


def run_sync(agent: Clone) -> sync.SyncResult:
    with patch.object(sync, "validate_all") as validate:
        validate.return_value.ok = True
        pre = sync.preflight_check(agent.path, remote="origin")
    assert pre.ok, pre.error
    assert pre.backend == sync.PUSH_BACKEND
    return sync.do_sync(agent.path, pre, base_branch="dev", ci_poll_interval=0.1, ci_timeout=60)


def sync_branches(lab: Lab) -> list[str]:
    return [ref for ref in lab.refs() if ref.startswith("refs/heads/tracker-sync/")]


def test_the_lab_is_recognised_as_a_remote_that_merges_what_is_pushed(
        lab: Lab, checkout: Clone) -> None:
    assert sync.merges_what_is_pushed(checkout.path, "origin")


def test_the_ops_are_pushed_judged_and_merged_with_no_forge(lab: Lab, checkout: Clone) -> None:
    before = lab.dev()
    with the_worker(lab), patch.object(sync, "_api_call") as api:
        result = run_sync(checkout)
    assert result.success, result.error
    assert not api.called
    merged = lab.dev()
    assert result.merged_sha == merged and merged != before
    assert lab.show(f"refs/heads/dev:{OPS}/.WI-a.ops") == "one\ntwo"
    assert lab.show(f"refs/heads/dev:{WORKSPACE_OPS}/.WI-w.ops") == "mine"
    assert lab.note(merged) is not None, "the worker ran it and recorded a green"
    assert lab.approvals() == [], "tracker data is no governed path: nobody was asked"
    assert sync_branches(lab) == [], "the pushed branch is removed once merged"
    assert checkout.sha() == merged
    assert checkout.git("status", "--porcelain", "--", OPS, WORKSPACE_OPS).stdout == ""


def test_a_trunk_that_moves_first_is_followed_without_a_forced_push(
        lab: Lab, checkout: Clone) -> None:
    """The worker answers "stale"; the sync builds its commit again on the new trunk.
    On this repository a forced push would be refused, so the earlier commit is
    removed and the new one pushed as a new branch, which the guard queues again."""
    moved: list[str] = []

    def somebody_else_merges_first() -> None:
        if not moved and lab.queue():
            other = lab.clone(None)
            other.git("checkout", "--quiet", "-B", "dev", "origin/dev")
            moved.append(other.commit({"docs/other.md": "theirs\n"}, "somebody else's change"))
            lab.bring(other.path, "dev")

    with the_worker(lab, somebody_else_merges_first):
        result = run_sync(checkout)
    assert result.success, result.error
    assert moved and gitio.is_ancestor(lab.bare, moved[0], lab.dev())
    assert result.merged_sha == lab.dev()
    assert lab.show(f"refs/heads/dev:{OPS}/.WI-a.ops") == "one\ntwo"
    assert lab.show("refs/heads/dev:docs/other.md") == "theirs"
    assert sync_branches(lab) == []


def test_a_red_run_is_a_failed_sync_that_keeps_the_ops(lab: Lab, checkout: Clone) -> None:
    lab.plan(steps={"lint": 0, "pytest": 1})
    before = lab.dev()
    with the_worker(lab):
        result = run_sync(checkout)
    assert not result.success and result.exit_code == 1
    assert "the run at origin failed" in result.error
    assert lab.dev() == before
    assert (checkout.path / OPS / ".WI-a.ops").read_text() == "one\ntwo\n"
