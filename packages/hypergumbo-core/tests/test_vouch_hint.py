# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core names the vouch command only when that command is installed.

A message that tells the reader to vouch for a community file ends with one
sentence naming the command that does it for a pulled file. A reader without
the optional package must never be pointed at a command that does not exist,
and asking whether it exists must load nothing of that package.
"""
from __future__ import annotations

import pytest

from hypergumbo_core import library_signatures as ls
from hypergumbo_core import plugin_commands as pc


class _Entry:
    def __init__(self, name: str) -> None:
        self.name = name

    def load(self):  # pragma: no cover - the point of the test is that it is not called
        raise AssertionError("asking which commands are installed loaded one")


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch):
    def set_to(*names: str) -> None:
        monkeypatch.setattr(pc, "entry_points", lambda group: [_Entry(n) for n in names])
        pc.installed_commands.cache_clear()
    yield set_to
    pc.installed_commands.cache_clear()


def test_the_installed_words_are_read_without_loading_anything(installed) -> None:
    installed("social", "other")
    assert pc.installed_commands() == frozenset({"social", "other"})


def test_the_hint_names_the_command_only_when_it_is_installed(installed) -> None:
    installed("other")
    assert pc.vouch_hint() == ""
    installed("social")
    assert "`hypergumbo social vouch`" in pc.vouch_hint()
    assert pc.vouch_hint().startswith(" ")  # it follows a sentence


def test_the_token_note_carries_the_hint_or_only_the_guide(installed) -> None:
    token = ls.community_token("zz.Type")
    installed()
    without = "\n".join(ls.community_type_note({token}))
    assert "catalog-inventory --guide" in without and "social" not in without
    installed("social")
    assert "`hypergumbo social vouch`" in "\n".join(ls.community_type_note({token}))
