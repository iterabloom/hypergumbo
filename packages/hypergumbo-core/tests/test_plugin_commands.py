# SPDX-License-Identifier: AGPL-3.0-or-later
"""Commands an optional package registers in ``hypergumbo.commands``."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hypergumbo_core import plugin_commands
from hypergumbo_core.plugin_commands import GROUP, plugin_command


class _EntryPoint:
    def __init__(self, name, handler):
        self.name = name
        self._handler = handler
        self.loaded = False

    def load(self):
        self.loaded = True
        return self._handler


@pytest.fixture
def registered(monkeypatch):
    """Install fake entry points; return the list so a test can add more."""
    eps: list = []

    def fake_entry_points(group):
        assert group == GROUP
        return list(eps)

    monkeypatch.setattr(plugin_commands, "entry_points", fake_entry_points)
    return eps


def test_claimed_word_returns_its_handler(registered):
    calls = []
    registered.append(_EntryPoint("social", lambda args: calls.append(args) or 7))
    handler = plugin_command(["social", "init"], {"sketch"})
    assert handler is not None
    assert handler(["init"]) == 7
    assert calls == [["init"]]


def test_unclaimed_word_and_empty_argv_return_none(registered):
    registered.append(_EntryPoint("social", lambda args: 0))
    assert plugin_command(["nope"]) is None
    assert plugin_command([]) is None


def test_builtin_name_is_never_handed_over(registered):
    ep = _EntryPoint("sketch", lambda args: 99)
    registered.append(ep)
    assert plugin_command(["sketch", "."], {"sketch"}) is None
    assert not ep.loaded


def test_only_the_matching_entry_point_is_loaded(registered):
    other = _EntryPoint("broken", lambda args: 0)
    mine = _EntryPoint("social", lambda args: 0)
    registered.extend([other, mine])
    plugin_command(["social"])
    assert mine.loaded and not other.loaded


def test_cli_main_dispatches_to_a_registered_command(monkeypatch):
    from hypergumbo_core import cli

    seen = SimpleNamespace(args=None)

    def handler(args):
        seen.args = args
        return 3

    monkeypatch.setattr(
        plugin_commands, "entry_points",
        lambda group: [_EntryPoint("zz-plugin", handler)])
    assert cli.main(["zz-plugin", "--debug", "x"]) == 3
    assert seen.args == ["--debug", "x"]
