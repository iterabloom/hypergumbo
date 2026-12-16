# SPDX-License-Identifier: AGPL-3.0-or-later
"""How many threads the analyzer and linker pools get, and the cap a person
sets with ``HYPERGUMBO_MAX_WORKERS``.

The cap exists so the incremental oracle can run one tree with different
worker counts and show that the output does not depend on them; it must never
change what is analysed, only how many threads do it.
"""
from __future__ import annotations

import pytest

from hypergumbo_core.worker_count import ENV, worker_count


def test_the_pool_is_no_larger_than_the_tasks_or_the_cpus() -> None:
    assert worker_count(3, environ={}, cpus=8) == 3
    assert worker_count(30, environ={}, cpus=8) == 8
    assert worker_count(0, environ={}, cpus=8) == 1
    assert worker_count(5, environ={}, cpus=None) == 1


def test_the_environment_caps_the_pool() -> None:
    assert worker_count(30, environ={ENV: "2"}, cpus=8) == 2
    assert worker_count(1, environ={ENV: "4"}, cpus=8) == 1


@pytest.mark.parametrize("value", ["", "zero", "0", "-3"])
def test_an_unusable_cap_is_ignored(value: str) -> None:
    assert worker_count(30, environ={ENV: value}, cpus=8) == 8


def test_the_live_environment_is_read_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "1")
    assert worker_count(30) == 1
