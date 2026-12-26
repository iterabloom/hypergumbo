# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one-time offer to follow the hypergumbo project's key.

The project's key is never followed unasked (``lists.py``, OFFERS). The first
``social pull`` that finds the follow list empty asks a person at a terminal,
once; Enter means no; the answer is remembered either way. Each test that
shows the question NOT being put also shows it being put when the one
condition changes, so a pass cannot come from the question never existing.
"""

from __future__ import annotations

import pytest

from hypergumbo_social import cli, lists
from hypergumbo_social.envelope import build_envelope
from hypergumbo_social.identity import is_public_key_hex
from hypergumbo_social.paths import catalogue_home, follows_path, offers_path
from hypergumbo_social.publish import write_to_dir

from social_helpers import APPLIES, new_identity, summary_overlay

QUESTION = "Follow the project's key? [y/N] "


class _Asked:
    """Stands for the person: records each time THIS question is put and
    gives the answer. The first pull at a terminal also asks about scheduled
    pulls (``test_scheduled_pull.py``); that one is answered with Enter."""

    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def __call__(self, prompt):
        if prompt != QUESTION:
            return ""
        self.prompts.append(prompt)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.fixture
def pull(xdg, capsys, tmp_path, monkeypatch):
    """Run ``social pull`` on an empty directory; (the asker, stdout)."""
    root = tmp_path / "mirror"
    root.mkdir()

    def go(answer="", terminal=True, records=()):
        monkeypatch.setattr(cli, "_is_terminal", lambda: terminal)
        for record in records:
            write_to_dir(record, root)
        asked = _Asked(answer)
        assert cli.main(["pull", "--from-dir", str(root)], ask=asked) == 0
        return asked, capsys.readouterr().out
    return go


def _followed():
    return [(f.key, f.label) for f in lists.read_follows(follows_path())]


def _answers():
    """What is remembered, leaving out the other question's answer."""
    if not offers_path().exists():
        return {}
    return {name: answer for name, answer in lists.read_offers(offers_path()).items()
            if name != lists.OFFER_SCHEDULED_PULL}


def test_the_key_is_a_public_key():
    assert is_public_key_hex(lists.PROJECT_KEY)


def test_yes_follows_the_key_and_is_not_asked_again(pull, capsys):
    asked, out = pull("y")
    assert asked.prompts == [QUESTION]
    assert lists.PROJECT_KEY in out and "following the project's key" in out
    assert _followed() == [(lists.PROJECT_KEY, lists.PROJECT_LABEL)]
    # Unfollowed again, the list is empty once more: the question is not repeated.
    assert cli.main(["unfollow", lists.PROJECT_KEY]) == 0
    capsys.readouterr()
    asked, out = pull("y")
    assert asked.prompts == [] and _followed() == [] and lists.PROJECT_KEY not in out


@pytest.mark.parametrize("answer", ["", "n", "no", "maybe", "  ", EOFError()])
def test_anything_but_yes_declines_and_is_remembered(answer, pull):
    asked, out = pull(answer)
    assert asked.prompts == [QUESTION] and "not followed" in out
    assert _followed() == []
    assert _answers() == {lists.OFFER_PROJECT_KEY: "no"}
    asked, out = pull("y")
    assert asked.prompts == [] and _followed() == []


def test_nobody_at_a_terminal_is_not_asked_and_nothing_is_remembered(pull):
    asked, out = pull("y", terminal=False)
    assert asked.prompts == [] and _followed() == [] and lists.PROJECT_KEY not in out
    assert not offers_path().exists()
    # Control: the person, later, at a terminal, is asked.
    asked, _ = pull("y")
    assert asked.prompts == [QUESTION]


def test_a_reader_who_follows_someone_is_not_asked(pull):
    other = new_identity()
    assert cli.main(["follow", other.public_key_hex]) == 0
    asked, _ = pull("y")
    assert asked.prompts == [] and _answers() == {}
    assert _followed() == [(other.public_key_hex, "")]
    # Control: with the list empty, the first pull asks.
    assert cli.main(["unfollow", other.public_key_hex]) == 0
    asked, _ = pull("y")
    assert asked.prompts == [QUESTION]


def test_a_reader_who_refuses_the_key_is_not_asked(pull):
    assert cli.main(["refuse", lists.PROJECT_KEY]) == 0
    asked, _ = pull("y")
    assert asked.prompts == [] and _followed() == [] and _answers() == {}
    # Control: un-refused, the question is put.
    assert cli.main(["unrefuse", lists.PROJECT_KEY]) == 0
    asked, _ = pull("y")
    assert asked.prompts == [QUESTION] and _followed() == [
        (lists.PROJECT_KEY, lists.PROJECT_LABEL)]


def test_a_yes_installs_in_the_same_pull(pull, monkeypatch):
    """The answer takes effect at once. The project's private key is not here,
    so a key made for the test stands in for it."""
    project = new_identity()
    monkeypatch.setattr(lists, "PROJECT_KEY", project.public_key_hex)
    record = build_envelope(project, "function_summaries", summary_overlay("zz.f"),
                            applies_to=list(APPLIES), parents=["ab" * 32])
    _, out = pull("y", records=[record])
    assert len(list(catalogue_home().rglob("00-social--*"))) == 1 and "1 installed" in out


def test_a_no_installs_nothing(pull, monkeypatch):
    project = new_identity()
    monkeypatch.setattr(lists, "PROJECT_KEY", project.public_key_hex)
    record = build_envelope(project, "function_summaries", summary_overlay("zz.f"),
                            applies_to=list(APPLIES), parents=["ab" * 32])
    _, out = pull("n", records=[record])
    assert not list(catalogue_home().rglob("00-social--*")) and "0 installed" in out


def test_a_row_that_is_no_answer_is_no_answer(xdg, pull):
    """Only yes and no are answers: a hand-edited file with another word, or
    another question's row, leaves this question to be put."""
    offers_path().parent.mkdir(parents=True)
    offers_path().write_text(
        f'[[offer]]\nname = "{lists.OFFER_PROJECT_KEY}"\nanswer = "later"\n'
        '\n[[offer]]\nname = "something-else"\nanswer = "yes"\n')
    assert lists.read_offers(offers_path()) == {"something-else": "yes"}
    asked, _ = pull("n")
    assert asked.prompts == [QUESTION]
    assert _answers() == {lists.OFFER_PROJECT_KEY: "no", "something-else": "yes"}


def test_is_terminal_asks_both_ends(monkeypatch):
    class _End:
        def __init__(self, tty):
            self._tty = tty

        def isatty(self):
            return self._tty

    for stdin, stdout, expected in [(True, True, True), (True, False, False),
                                    (False, True, False), (False, False, False)]:
        monkeypatch.setattr(cli.sys, "stdin", _End(stdin))
        monkeypatch.setattr(cli.sys, "stdout", _End(stdout))
        assert cli._is_terminal() is expected
