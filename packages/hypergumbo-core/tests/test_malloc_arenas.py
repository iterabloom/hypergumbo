# SPDX-License-Identifier: AGPL-3.0-or-later
"""The CLI caps glibc's malloc arenas, unless the platform or the user says no."""
from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

from hypergumbo_core import malloc_arenas
from hypergumbo_core.malloc_arenas import ARENA_LIMIT, M_ARENA_MAX, limit_malloc_arenas


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("MALLOC_ARENA_MAX", raising=False)


def test_sets_the_arena_limit_through_mallopt(
    linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[int, int]] = []

    def mallopt(param: int, value: int) -> int:
        calls.append((param, value))
        return 1

    monkeypatch.setattr(ctypes, "CDLL", lambda _name: SimpleNamespace(mallopt=mallopt))
    assert limit_malloc_arenas() is True
    assert calls == [(M_ARENA_MAX, ARENA_LIMIT)] == [(-8, 2)]


def test_a_refused_parameter_is_reported(
    linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: SimpleNamespace(mallopt=lambda *_: 0))
    assert limit_malloc_arenas() is False


@pytest.mark.parametrize("error", [OSError, AttributeError])
def test_no_mallopt_changes_nothing(
    linux: None, monkeypatch: pytest.MonkeyPatch, error: type[Exception],
) -> None:
    def cdll(_name: object) -> object:
        raise error("no libc")

    monkeypatch.setattr(ctypes, "CDLL", cdll)
    assert limit_malloc_arenas() is False


def test_the_users_setting_stands(linux: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MALLOC_ARENA_MAX", "8")
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: pytest.fail("mallopt called"))
    assert limit_malloc_arenas() is False


def test_not_linux_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: pytest.fail("mallopt called"))
    assert limit_malloc_arenas() is False


def test_the_real_call_succeeds_on_glibc(linux: None) -> None:
    """The suite runs on glibc Linux, where the real ``mallopt`` takes it."""
    assert limit_malloc_arenas() is True


def test_cli_main_sets_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_core import cli

    called: list[bool] = []
    monkeypatch.setattr(cli, "limit_malloc_arenas", lambda: called.append(True) or True)
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert called == [True]
    assert malloc_arenas.limit_malloc_arenas is limit_malloc_arenas
