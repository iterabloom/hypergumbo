# SPDX-License-Identifier: AGPL-3.0-or-later
"""A pull that installs files leaves core the note its next analysis reads.

``hypergumbo_core.shared_files_notice`` owns the note and prints the line;
this package only says how many files it installed. Checked here: a pull
that installs leaves the count, a scheduled pull (which prints nothing)
leaves it too, a pull that installs nothing leaves none, and core then says
the line once, naming this package's listing command.
"""
from __future__ import annotations

import io

import pytest

from hypergumbo_core import plugin_commands, shared_files_notice as notice
from hypergumbo_social import cli
from hypergumbo_social.envelope import build_envelope
from hypergumbo_social.publish import write_to_dir

from social_helpers import APPLIES, new_identity, summary_overlay
from test_mirrors import make_mirror


def _record(ident, fn):
    return build_envelope(ident, "function_summaries", summary_overlay(fn),
                          applies_to=list(APPLIES), parents=["ab" * 32])


@pytest.fixture
def pull(xdg, capsys, tmp_path):
    made = iter(range(100))

    def go(*records):
        root = tmp_path / f"mirror{next(made)}"
        root.mkdir()
        for record in records:
            write_to_dir(record, root)
        assert cli.main(["pull", "--from-dir", str(root)], ask=lambda prompt: "n") == 0
        return capsys.readouterr().out
    return go


def _count() -> int:
    return int(notice.note_path().read_text().split()[1])


def test_a_pull_that_installs_leaves_the_count_and_one_that_does_not_leaves_none(pull):
    author = new_identity()
    assert cli.main(["follow", author.public_key_hex]) == 0
    assert "0 installed" in pull()
    assert not notice.note_path().exists()
    first, second = _record(author, "zz.a"), _record(author, "zz.b")
    assert "2 installed" in pull(first, second)
    assert _count() == 2
    # The same records again install nothing and add nothing.
    assert "0 installed" in pull(first, second)
    assert _count() == 2


def test_a_scheduled_pull_prints_nothing_and_leaves_the_note(xdg, capsys, tmp_path, monkeypatch):
    """A scheduled pull reads Git sources and is the silent one: the note is
    how its reader learns that files arrived."""
    author = new_identity()
    _work, _bare, url = make_mirror(tmp_path, "scheduled", [_record(author, "zz.a")])
    for argv in (["follow", author.public_key_hex], ["schedule", "on"],
                 ["sources", "add", url]):
        assert cli.main(argv, ask=lambda prompt: "y") == 0
    monkeypatch.setattr(cli, "_is_terminal", lambda: False)
    capsys.readouterr()
    assert cli.main(["pull", "--from-git", "--scheduled"], ask=lambda prompt: "n") == 0
    said = capsys.readouterr()
    assert said.out == "" and said.err == ""
    assert _count() == 1


def test_core_then_says_it_once_and_names_this_package_s_listing_command(pull):
    plugin_commands.installed_commands.cache_clear()
    assert "social" in plugin_commands.installed_commands()
    author = new_identity()
    assert cli.main(["follow", author.public_key_hex]) == 0
    pull(_record(author, "zz.a"))
    said = io.StringIO()
    notice.announce(said)
    assert said.getvalue().startswith("hypergumbo: 1 shared catalogue file(s) arrived")
    assert said.getvalue().rstrip().endswith("`hypergumbo social vouched` lists them.")
    again = io.StringIO()
    notice.announce(again)
    assert again.getvalue() == ""
