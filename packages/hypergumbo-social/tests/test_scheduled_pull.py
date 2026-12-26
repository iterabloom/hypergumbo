# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pull from a timer: allowed by one question, never installed, silent
unless there is something to see.

ADR-0069, "A scheduled pull is allowed, never installed". Each test that
shows a scheduled pull doing or printing NOTHING also shows the same pull
doing or printing something when the one condition changes, so a pass
cannot come from the mode never working.
"""

from __future__ import annotations

import pytest

from hypergumbo_social import cli, lists
from hypergumbo_social.envelope import assertion_sha256, build_envelope
from hypergumbo_social.paths import catalogue_home, offers_path, store_dir
from hypergumbo_social.publish import write_to_dir
from hypergumbo_social.pull import PREFIX

from social_helpers import APPLIES, new_identity, retraction, summary_overlay

KEY_QUESTION = "Follow the project's key? [y/N] "
QUESTION = "Allow scheduled pulls? [y/N] "


class _Person:
    """Stands for the person: records each question; answers by question."""

    def __init__(self, **answers):
        self.answers, self.prompts = answers, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.answers.get("schedule" if prompt == QUESTION else "key", "")


def _assertion(ident, fn):
    return build_envelope(ident, "function_summaries", summary_overlay(fn),
                          applies_to=list(APPLIES), parents=["ab" * 32])


@pytest.fixture
def social(xdg, capsys, tmp_path, monkeypatch):
    """Run a social command; ``(exit code, stdout, stderr, the person)``."""
    made = iter(range(100))

    def go(*argv, records=None, terminal=False, person=None):
        monkeypatch.setattr(cli, "_is_terminal", lambda: terminal)
        argv = list(argv)
        if records is not None:
            root = tmp_path / f"mirror{next(made)}"
            root.mkdir()
            for record in records:
                write_to_dir(record, root)
            argv += ["--from-dir", str(root)]
        person = person or _Person()
        capsys.readouterr()
        code = cli.main(argv, ask=person)
        said = capsys.readouterr()
        return code, said.out, said.err, person
    return go


def _installed():
    return sorted(p.name for p in catalogue_home().rglob(f"{PREFIX}*"))


def _answer():
    return lists.read_offers(offers_path()).get(lists.OFFER_SCHEDULED_PULL)


# -- off unless allowed -------------------------------------------------------------------

def test_a_scheduled_pull_does_nothing_until_it_is_allowed(social):
    author = new_identity()
    work = _assertion(author, "zz.f")
    social("follow", author.public_key_hex)
    code, out, err, _ = social("pull", "--scheduled", records=[work])
    assert code == cli.EXIT_USAGE and out == ""
    assert "not allowed" in err and "social schedule on" in err
    # Nothing fetched into the store, nothing installed.
    assert not store_dir().exists() or not any(store_dir().rglob("*.json"))
    assert _installed() == []
    # The same pull once allowed installs the file.
    assert social("schedule", "on")[0] == 0
    code, out, err, _ = social("pull", "--scheduled", records=[work])
    assert (code, out, err) == (0, "", "") and len(_installed()) == 1


def test_an_answer_of_no_keeps_it_off_and_off_stops_a_timer_left_behind(social):
    social("schedule", "on")
    assert social("pull", "--scheduled", records=[])[0] == 0
    social("schedule", "off")
    assert _answer() == "no"
    assert social("pull", "--scheduled", records=[])[0] == cli.EXIT_USAGE


# -- the question -----------------------------------------------------------------------------

def test_the_first_pull_at_a_terminal_asks_once_and_enter_means_no(social):
    _code, out, _err, person = social("pull", records=[], terminal=True)
    assert person.prompts == [KEY_QUESTION, QUESTION]  # after the key's question
    assert "off unless you say yes" in out and "installs no timer" in out
    assert "Publishing is never scheduled" in out or "never scheduled" in out
    assert _answer() == "no" and "scheduled pulls not allowed" in out
    # Not put again.
    assert social("pull", records=[], terminal=True)[3].prompts == []


def test_a_yes_is_remembered_and_says_where_the_timer_lines_are(social):
    _code, out, _err, person = social("pull", records=[], terminal=True,
                                      person=_Person(schedule="y"))
    assert QUESTION in person.prompts and _answer() == "yes"
    assert "`hypergumbo social schedule` prints the timer lines" in out
    # A yes here did not follow the project's key: the answers are separate.
    assert lists.read_follows(cli.paths.follows_path()) == []


def test_it_is_asked_of_a_reader_who_already_follows_someone(social):
    social("follow", new_identity().public_key_hex)
    assert social("pull", records=[], terminal=True)[3].prompts == [QUESTION]


def test_no_terminal_is_not_asked_and_nothing_is_remembered(social):
    assert social("pull", records=[], terminal=False)[3].prompts == []
    assert _answer() is None
    # The person is still asked later.
    assert QUESTION in social("pull", records=[], terminal=True)[3].prompts


def test_a_scheduled_pull_asks_nothing_even_at_a_terminal(social):
    social("schedule", "on")
    lists.record_offer(offers_path(), lists.OFFER_SCHEDULED_PULL, True)
    code, _out, _err, person = social("pull", "--scheduled", records=[], terminal=True)
    assert code == 0 and person.prompts == []
    # The project-key question is still owed to a person, and still put.
    assert social("pull", records=[], terminal=True)[3].prompts == [KEY_QUESTION]


# -- the schedule command -----------------------------------------------------------------------

def test_schedule_shows_the_setting_and_the_lines_only_when_allowed(social):
    code, out, _err, _ = social("schedule")
    assert code == 0 and out.startswith("scheduled pulls: not allowed (never asked)")
    assert "--scheduled" not in out
    code, out, _err, _ = social("schedule", "on")
    assert code == 0 and out.startswith("scheduled pulls: allowed")
    assert "17 */6 * * * hypergumbo social pull --from-git --scheduled" in out
    assert "ExecStart=hypergumbo social pull --from-git --scheduled" in out
    assert "add ONE of these yourself" in out and "never" in out
    assert social("schedule")[1] == out  # showing it again says the same
    code, out, _err, _ = social("schedule", "off")
    assert out.startswith("scheduled pulls: not allowed;") and "(never asked)" not in out


def test_schedule_writes_only_the_answer(social, xdg):
    social("schedule", "on")
    written = sorted(p.relative_to(xdg).as_posix() for p in xdg.rglob("*") if p.is_file())
    assert written == ["hypergumbo/social/offers.toml"]


@pytest.mark.parametrize("command", [("publish",), ("evidence", "dead-code")])
def test_what_leaves_the_machine_has_no_scheduled_mode(command, social):
    code, out, _err, _ = social(*command, "--help")
    assert code == 0 and "usage:" in out and "--scheduled" not in out
    # Control: pull has the mode, and its help says so.
    assert "--scheduled" in social("pull", "--help")[1]


# -- silent unless there is something to see ------------------------------------------------------

def test_new_work_from_a_key_with_nothing_on_record_prints_nothing(social):
    social("schedule", "on")
    author = new_identity()
    social("follow", author.public_key_hex)
    code, out, err, _ = social("pull", "--scheduled", records=[_assertion(author, "zz.a")])
    assert (code, out, err) == (0, "", "")
    assert len(_installed()) == 1
    # The same arrival through an ordinary pull is reported.
    other = _assertion(author, "zz.b")
    out = social("pull", records=[other])[1]
    assert "installed " in out and "1 installed" in out


def test_new_work_from_a_key_with_withdrawn_work_is_shown(social):
    social("schedule", "on")
    author, quiet = new_identity(), new_identity()
    for key in (author, quiet):
        social("follow", key.public_key_hex)
    old = _assertion(author, "zz.old")
    social("pull", "--scheduled", records=[old])
    new, unrelated = _assertion(author, "zz.new"), _assertion(quiet, "zz.other")
    code, out, err, _ = social("pull", "--scheduled", records=[
        new, unrelated, retraction(author, assertion_sha256(old))])
    assert code == 0 and err == ""
    lines = out.splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("installed ") and assertion_sha256(new)[:8] in lines[0]
    assert lines[1] == (f"on record for {author.public_key_hex[:8]}, who answers for "
                        "new work above:")
    assert lines[2].endswith("withdrawn by its author")
    # The other person's new file is installed and not printed; no totals.
    assert assertion_sha256(unrelated)[:8] not in out and " unchanged" not in out
    assert len(_installed()) == 2


def test_a_rejected_record_is_not_printed_by_a_scheduled_pull(social, tmp_path):
    social("schedule", "on")
    author = new_identity()
    social("follow", author.public_key_hex)
    work = _assertion(author, "zz.a")
    forged = dict(work, payload=work["payload"] + "\n")
    root = tmp_path / "bad"
    write_to_dir(work, root)
    place = next(root.rglob("*.json"))
    import json

    place.write_text(json.dumps(forged))
    code, out, err, _ = social("pull", "--scheduled", "--from-dir", str(root))
    assert (code, out, err) == (0, "", "")
    # An ordinary pull of the same directory says what it rejected.
    assert "rejected" in social("pull", "--from-dir", str(root))[2]


def test_a_fetch_that_fails_is_still_an_error(social):
    social("schedule", "on")
    code, out, err, _ = social("pull", "--from-git", "--scheduled")
    assert code == cli.EXIT_USAGE and out == "" and "nothing to pull from" in err
