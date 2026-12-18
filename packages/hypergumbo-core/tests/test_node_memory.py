# SPDX-License-Identifier: AGPL-3.0-or-later
"""The heap limit the Node.js indexers are started with."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.node_memory import machine_memory_mb, with_heap_limit


def test_two_thirds_of_the_machine_is_added_to_the_users_options() -> None:
    environ = {"NODE_OPTIONS": "--trace-warnings", "HOME": "/h"}
    assert with_heap_limit(environ, memory_mb=16384) == {
        "NODE_OPTIONS": "--trace-warnings --max-old-space-size=10922", "HOME": "/h"}
    assert environ["NODE_OPTIONS"] == "--trace-warnings", "the caller's mapping is not written"
    assert with_heap_limit({}, memory_mb=24576)["NODE_OPTIONS"] == "--max-old-space-size=16384"


@pytest.mark.parametrize("said", ["--max-old-space-size=2000", "--max_old_space_size=2000"])
def test_the_users_own_limit_is_kept(said: str) -> None:
    assert with_heap_limit({"NODE_OPTIONS": said}, memory_mb=65536) == {"NODE_OPTIONS": said}


def test_it_never_lowers_the_limit_and_says_nothing_when_memory_is_unknown(monkeypatch) -> None:
    assert with_heap_limit({}, memory_mb=6144) == {}, "two thirds is node's own default: nothing to raise"
    monkeypatch.setattr("os.sysconf", lambda _name: (_ for _ in ()).throw(ValueError("unknown")))
    assert machine_memory_mb() is None and with_heap_limit({}) == {}


def test_a_container_is_measured_by_its_own_limit(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("os.sysconf", lambda name: 4096 if name == "SC_PAGE_SIZE" else 8 * 1024 * 1024)
    limit = tmp_path / "memory.max"
    assert machine_memory_mb(limit) == 32768, "no cgroup file"
    limit.write_text("max\n")
    assert machine_memory_mb(limit) == 32768
    limit.write_text(f"{8 * 1024 ** 3}\n")
    assert machine_memory_mb(limit) == 8192
