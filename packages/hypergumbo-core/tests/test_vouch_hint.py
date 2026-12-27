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


PULLED = "00-social--aaaaaaaa--bbbbbbbb.yaml"


def test_for_a_pulled_file_the_hint_is_the_whole_command_with_its_id(installed) -> None:
    installed("social")
    hint = pc.vouch_hint([PULLED])
    assert hint == " To see a pulled file's rows and vouch for it: `hypergumbo social vouch bbbbbbbb`."
    # A path names the same file, and a file twice is one command.
    assert pc.vouch_hint([f"/home/u/.config/hypergumbo/library_signatures.d/{PULLED}", PULLED]) == hint


def test_a_file_no_pull_made_gets_the_command_alone(installed) -> None:
    installed("social")
    for mine in ("mine.yaml", "00-social--aaaaaaaa--bbbbbbbb.yaml.bak", "00-social--AAAAAAAA--bbbbbbbb.yaml",
                 "00-social--aaaaaaaa--bbbbbbb.yaml", "x00-social--aaaaaaaa--bbbbbbbb.yaml"):
        assert pc.vouch_hint([mine]) == pc.vouch_hint()
    assert "`hypergumbo social vouch` shows its rows" in pc.vouch_hint()


def test_past_three_files_the_rest_are_counted_and_the_listing_command_named(installed) -> None:
    installed("social")
    files = [f"00-social--aaaaaaaa--{digit * 8}.yaml" for digit in "54321"]
    assert pc.vouch_hint(files) == (
        " To see a pulled file's rows and vouch for it: `hypergumbo social vouch 11111111`, "
        "`hypergumbo social vouch 22222222`, `hypergumbo social vouch 33333333`, "
        "and 2 more (`hypergumbo social vouched` lists them).")


def test_without_the_command_no_file_brings_it_up(installed) -> None:
    installed("other")
    assert pc.vouch_hint([PULLED]) == ""


def test_the_token_note_carries_the_hint_or_only_the_guide(installed) -> None:
    token = ls.community_token("zz.Type")
    installed()
    without = "\n".join(ls.community_type_note({token}))
    assert "catalog-inventory --guide" in without and "social" not in without
    installed("social")
    assert "`hypergumbo social vouch`" in "\n".join(ls.community_type_note({token}))
