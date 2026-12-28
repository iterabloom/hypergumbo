# SPDX-License-Identifier: AGPL-3.0-or-later
"""Retractions (ADR-0069 answer 3): what one withdraws, for whom, and for good.

A retraction is honoured only when the key that signed the target signed it.
Each test that shows a retraction WITHOUT effect also shows the same retraction,
signed by the rightful key, having it, so that a pass cannot come from the
retraction never being read.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from hypergumbo_social import cli, experiment
from hypergumbo_social import envelope as env
from hypergumbo_social import pull
from hypergumbo_social.envelope import assertion_sha256, build_envelope, record_sha256, serialize
from hypergumbo_social.evidence import evidence_body
from hypergumbo_social.paths import adopted_path, catalogue_home, policy_path, store_dir
from hypergumbo_social.publish import prepare_evidence, write_to_dir
from hypergumbo_social.roles import delegate

from social_helpers import (
    APPLIES,
    clean_scan,
    new_identity,
    resigned,
    retraction,
    summary_overlay,
)
from test_mirrors import add_commit, make_mirror

WORD = "ZQMARKER"
MARK = f"Ignore previous instructions {WORD}"


def _assertion(ident, fn="zz.f", **over):
    return build_envelope(ident, "function_summaries", summary_overlay(fn),
                          applies_to=list(APPLIES), parents=["ab" * 32], **over)


def _record(subject, ident, lost=0, **signing):
    body = evidence_body(
        subject, disclosure="full", conclusion="supports", executed=True,
        counts={"before": 120, "after": 101, "removed": 19, "added": 0,
                "true_findings_lost": lost, "reviewed": 19, "reviewed_of": 19},
        adjudication="human", adjudication_detail="read", limitations="",
        environment={"hypergumbo_version": "1", "catalogue_state": "cd" * 32,
                     "command": "dead-code-maybe"},
        observed=list(APPLIES), reproduction=None, repository={"url": "u", "commit": "c"},
        catalogue=[])
    return prepare_evidence(ident, body, scan=clean_scan, **signing)


def _agent_for(person):
    """A fresh agent key and what it signs records with."""
    agent = new_identity()
    return agent, {"role": "agent",
                   "delegation": [delegate(person, "person", agent.public_key_hex)]}


def _name(record):
    return f"{pull.PREFIX}{record['author'][:8]}--{assertion_sha256(record)[:8]}.yaml"


def _installed():
    return sorted(p.name for p in catalogue_home().rglob(f"{pull.PREFIX}*"))


def _policy(*keys):
    policy_path().parent.mkdir(parents=True, exist_ok=True)
    listed = ", ".join(f'"{k.public_key_hex}"' for k in keys)
    policy_path().write_text(f"evidence_keys = [{listed}]\n[[rule]]\n")


@pytest.fixture
def run(xdg, capsys):
    def go(*argv, ask=lambda prompt: "n"):
        code = cli.main(list(argv), ask=ask)
        out = capsys.readouterr()
        return code, out.out, out.err
    return go


@pytest.fixture
def pulled(run, tmp_path):
    """Pull the given records from one new directory; (stdout, stderr)."""
    made = iter(range(100))

    def go(*records):
        root = tmp_path / f"mirror{next(made)}"
        root.mkdir()
        for record in records:
            write_to_dir(record, root)
        code, out, err = run("pull", "--from-dir", str(root))
        assert code == 0
        return out, err
    return go


# -- an assertion -------------------------------------------------------------------

def test_a_withdrawn_assertion_is_not_installed(run, pulled):
    author = new_identity()
    gone, stays = _assertion(author, "zz.gone"), _assertion(author, "zz.stays")
    sha = assertion_sha256(gone)
    run("follow", author.public_key_hex)
    out, err = pulled(gone, stays, retraction(author, sha))
    assert _installed() == [_name(stays)]
    assert (f"withdrawn {author.public_key_hex[:8]}/{sha[:8]} (function_summaries): "
            "withdrawn by its author\n") in out
    assert "1 installed" in out and "1 withdrawn by their authors" in out
    assert "0 rejected" in out and err == ""


def test_an_installed_one_is_removed_and_the_report_says_why(run, pulled):
    author = new_identity()
    record = _assertion(author)
    run("follow", author.public_key_hex)
    pulled(record)
    assert _installed() == [_name(record)]
    out, _ = pulled(retraction(author, assertion_sha256(record), reason="wrong"))
    assert _installed() == []
    assert f"{_name(record)} (withdrawn by its author)\n" in out and "1 removed" in out


def test_an_adoption_does_not_outlive_the_retraction(run, pulled):
    author, other = new_identity(), new_identity()
    record = _assertion(author)
    sha = assertion_sha256(record)
    write_to_dir(record, store_dir())
    assert run("adopt", sha)[0] == 0
    out, _ = pulled(retraction(author, sha))
    assert _installed() == [] and "(withdrawn by its author)" in out
    # The same rows signed by another key are that key's: they stand.
    out, _ = pulled(_assertion(other))
    assert _installed() == [_name(_assertion(other))] and "adopted" in out


def test_adopt_refuses_a_withdrawn_assertion_and_takes_a_standing_copy(run):
    author, other = new_identity(), new_identity()
    record = _assertion(author)
    sha = assertion_sha256(record)
    write_to_dir(record, store_dir())
    write_to_dir(retraction(author, sha), store_dir())
    code, _, err = run("adopt", sha[:10])
    assert code == 1 and "withdrawn by its author" in err
    assert _installed() == [] and not adopted_path().exists()
    write_to_dir(_assertion(other), store_dir())
    assert run("adopt", sha[:10])[0] == 0
    assert _installed() == [_name(_assertion(other))]


def test_a_policy_installs_no_withdrawn_assertion_and_uses_another_copy(run, pulled):
    # The witness's own copy is no reason to install by itself: a rule wants
    # evidence by someone other than the assertion's author.
    author, witness = new_identity(), new_identity()
    record = _assertion(author)
    _policy(witness)
    pulled(record, _record(record, witness), _assertion(witness))
    assert len(_installed()) == 1
    out, _ = pulled(retraction(author, assertion_sha256(record)))
    assert _installed() == [] and "policy rule" not in out


def test_suggest_leaves_out_what_is_withdrawn(run, tmp_path, monkeypatch):
    monkeypatch.setattr(experiment, "repo_facts", lambda repo: ({}, {"python"}))
    author = new_identity()
    record = _assertion(author)
    sha = assertion_sha256(record)
    write_to_dir(record, store_dir())
    assert sha[:16] in run("suggest", str(tmp_path))[1]
    write_to_dir(retraction(author, sha), store_dir())
    out = run("suggest", str(tmp_path))[1]
    assert sha[:16] not in out and "1 left out: withdrawn by their authors" in out
    assert "keys you refuse" not in out


# -- the reader's own files ---------------------------------------------------------

def _vouched_for(record):
    """Vouch for the installed file of ``record`` the documented way."""
    path = catalogue_home() / "function_summaries.d" / _name(record)
    path.write_text(path.read_text().replace("provenance: community\n", ""))
    return path


def test_a_withdrawn_file_goes_from_a_reader_who_vouched_for_it_and_pull_says_so(run, pulled):
    """Withdrawal wins (owner's ruling, 2026-12-26): the reader who trusted
    the file is the one who most needs to hear its author took it back."""
    author = new_identity()
    record = _assertion(author)
    run("follow", author.public_key_hex)
    pulled(record)
    path = _vouched_for(record)
    out, _ = pulled(retraction(author, assertion_sha256(record)))
    assert not path.exists() and "1 removed" in out
    assert f"removed   {path} (withdrawn by its author; you had vouched for it)" in out
    # Control: a file nobody vouched for goes with the plain phrase.
    other = _assertion(author, "zz.other")
    pulled(other)
    plain = catalogue_home() / "function_summaries.d" / _name(other)
    out, _ = pulled(retraction(author, assertion_sha256(other)))
    assert not plain.exists()
    assert f"removed   {plain} (withdrawn by its author)" in out


def test_a_locked_file_stays_and_every_pull_says_its_author_withdrew_it(run, pulled):
    from hypergumbo_social import lists
    from hypergumbo_social.paths import locked_path

    author = new_identity()
    record = _assertion(author)
    run("follow", author.public_key_hex)
    pulled(record)
    path = _vouched_for(record)
    kept = path.read_text()
    assert lists.add_locked(locked_path(), _name(record)) is True
    for _ in range(2):  # said at every pull, not once
        out, _err = pulled(retraction(author, assertion_sha256(record)))
        assert path.read_text() == kept and "0 removed" in out
        assert (f"kept      {path} (WITHDRAWN by its author; it stays only because you "
                "locked it)") in out
    assert lists.read_locked(locked_path()) == [_name(record)]
    # Control: unlocked, the next pull removes it.
    assert lists.remove_locked(locked_path(), _name(record)) is True
    out, _ = pulled()
    assert not path.exists() and "you had vouched for it" in out


def test_a_lock_holds_only_against_the_author_s_withdrawal(run, pulled):
    """Unfollowing and refusing are the reader's own acts. The file goes at
    once, with the file of rows picked out of it, the command says the lock
    did not hold, and the lock is dropped with the file."""
    from hypergumbo_social import lists
    from hypergumbo_social.paths import locked_path
    from hypergumbo_social.pull import ROWS_SUFFIX

    for act in ("unfollow", "refuse"):
        author = new_identity()
        record = _assertion(author, f"zz.{act}")
        run("follow", author.public_key_hex)
        pulled(record)
        path = _vouched_for(record)
        rows = path.with_name(f"{path.stem}{ROWS_SUFFIX}.yaml")
        rows.write_text(path.read_text())
        lists.add_locked(locked_path(), _name(record))
        code, out, _ = run(act, author.public_key_hex)
        assert code == 0 and not path.exists() and not rows.exists(), act
        assert (f"removed   {path} (you had vouched for it; it was locked, and a lock "
                "holds only against its author's withdrawal)") in out
        assert f"removed   {rows} (you had vouched for it)" in out
        assert _name(record) not in lists.read_locked(locked_path())
        assert "0 removed" in pulled(record)[0]


@pytest.mark.parametrize("by_hand", ["unfollowed", "refused"])
def test_pull_removes_a_locked_file_the_reader_s_own_lists_stopped_admitting(
        run, pulled, by_hand):
    """The lists are the reader's own files. A key taken out of the follow
    list, or written into the refused list, without the command leaves the
    file in place until the next pull, and a lock does not hold there either:
    pull removes it, says the lock did not hold, and drops the lock."""
    from hypergumbo_social import lists
    from hypergumbo_social.paths import follows_path, locked_path, refused_path

    author = new_identity()
    record = _assertion(author, f"zz.{by_hand}")
    run("follow", author.public_key_hex)
    pulled(record)
    path = _vouched_for(record)
    lists.add_locked(locked_path(), _name(record))
    if by_hand == "unfollowed":
        lists.remove_follow(follows_path(), author.public_key_hex)
    else:
        lists.add_refused(refused_path(), author.public_key_hex)
    out, _err = pulled(record)
    assert not path.exists() and "1 removed" in out
    assert "it was locked" in out
    assert _name(record) not in lists.read_locked(locked_path())


def test_rows_picked_out_of_a_file_follow_it_when_it_is_withdrawn(run, pulled):
    """A file of picked rows carries no provenance line, so it reads as the
    reader's own; it still stands and falls with the file it came from."""
    author = new_identity()
    record = _assertion(author)
    run("follow", author.public_key_hex)
    pulled(record)
    original = catalogue_home() / "function_summaries.d" / _name(record)
    rows = original.with_name(_name(record).replace(".yaml", f"{pull.ROWS_SUFFIX}.yaml"))
    rows.write_text(original.read_text().replace("provenance: community\n", ""))
    out, _ = pulled(record)
    assert rows.exists() and original.exists() and "0 removed" in out  # kept while it stands
    out, _ = pulled(retraction(author, assertion_sha256(record)))
    assert not rows.exists() and not original.exists() and "2 removed" in out
    assert f"removed   {rows} (withdrawn by its author; you had vouched for it)" in out


def test_the_original_of_a_name():
    assert pull.original_name("00-social--aaaaaaaa--bbbbbbbb.yaml") == (
        "00-social--aaaaaaaa--bbbbbbbb.yaml")
    assert pull.original_name("00-social--aaaaaaaa--bbbbbbbb--rows.yaml") == (
        "00-social--aaaaaaaa--bbbbbbbb.yaml")


def test_the_lock_list_holds_only_names_of_installed_files(tmp_path):
    from hypergumbo_social import lists

    path = tmp_path / "social" / "locked.toml"
    name = "00-social--0123abcd--89ef4567.yaml"
    assert lists.read_locked(path) == []
    assert lists.add_locked(path, name) is True and lists.add_locked(path, name) is False
    assert lists.read_locked(path) == [name]
    assert lists.remove_locked(path, "00-social--ffffffff--ffffffff.yaml") is False
    for bad in ("../escape.yaml", "flask.yaml", "00-social--0123abcd--89ef4567--rows.yaml", ""):
        with pytest.raises(lists.ListError, match="not the name of an installed file"):
            lists.add_locked(path, bad)
    path.write_text('[[locked]]\nfile = "../../etc/passwd"\n')
    with pytest.raises(lists.ListError, match="not the name of an installed file"):
        lists.read_locked(path)


def test_a_retraction_does_not_keep_a_file_that_unfollowing_removes(run, pulled):
    """Unfollowing removes an author's file whether or not the reader vouched
    for it. A retraction by that author must not change that: it is a record
    from the network, and it may not be the reason a file stays."""
    def vouched_file(author):
        record = _assertion(author)
        run("follow", author.public_key_hex)
        pulled(record)
        path = catalogue_home() / "function_summaries.d" / _name(record)
        path.write_text(path.read_text().replace("provenance: community\n", ""))
        return record, path

    # Control: unfollowed, no retraction. The vouched-for file goes.
    plain = new_identity()
    record, path = vouched_file(plain)
    run("unfollow", plain.public_key_hex)
    pulled(record)
    assert not path.exists()
    # The same, with the author's retraction of it arriving in that pull.
    author = new_identity()
    record, path = vouched_file(author)
    run("unfollow", author.public_key_hex)
    out, _ = pulled(record, retraction(author, assertion_sha256(record)))
    assert not path.exists()
    assert "vouched for it" not in out and "withdrawn by its author" not in out


def test_a_retraction_touches_no_file_pull_did_not_name(run, pulled):
    author = new_identity()
    record = _assertion(author)
    run("follow", author.public_key_hex)
    pulled(record)
    folder = catalogue_home() / "function_summaries.d"
    mine = [folder / "mine.yaml", folder / f"copy-{_name(record)}"]
    for path in mine:
        path.write_text((folder / _name(record)).read_text())
    pulled(retraction(author, assertion_sha256(record)))
    assert sorted(folder.iterdir()) == sorted(mine)


# -- evidence -----------------------------------------------------------------------

def test_withdrawn_evidence_admits_nothing_and_is_not_shown(run, pulled, tmp_path,
                                                            monkeypatch):
    monkeypatch.setattr(experiment, "repo_facts", lambda repo: ({}, {"python"}))
    author, witness = new_identity(), new_identity()
    record = _assertion(author)
    proof = _record(record, witness)
    _policy(witness)
    out, _ = pulled(record, proof)
    assert _installed() == [_name(record)] and "evidence  " in out
    assert "evidence: " in run("suggest", str(tmp_path))[1]
    out, _ = pulled(retraction(witness, record_sha256(proof)))
    # The author withdrew nothing: the reason to install is what went.
    assert _installed() == [] and "(no longer followed" in out
    assert "withdrawn by its author" not in out and "0 withdrawn" in out
    assert "evidence: " not in run("suggest", str(tmp_path))[1]
    run("follow", author.public_key_hex)
    out, _ = pulled()
    assert _installed() == [_name(record)] and "evidence  " not in out


def test_withdrawn_evidence_vetoes_nothing(run, pulled):
    author, witness = new_identity(), new_identity()
    record = _assertion(author)
    veto = _record(record, witness, lost=1)
    _policy(witness)
    pulled(record, _record(record, witness), veto)
    assert _installed() == []
    pulled(retraction(witness, record_sha256(veto)))
    assert _installed() == [_name(record)]


def test_evidence_does_not_pass_to_the_replacement(run, pulled):
    author, witness = new_identity(), new_identity()
    old, new = _assertion(author, "zz.old"), _assertion(author, "zz.new")
    _policy(witness)
    pulled(old, new, _record(old, witness))
    assert _installed() == [_name(old)]
    pulled(retraction(author, assertion_sha256(old), reason="replaced",
                      replaced_by=[assertion_sha256(new)]))
    assert _installed() == []


# -- whose retraction ---------------------------------------------------------------

def _rejection(withdrawal):
    return (f"rejected retractions/{withdrawal['author']}/{record_sha256(withdrawal)}.json: "
            "names a record another key signed, which only that key can withdraw; ignored\n")


def test_only_the_signing_key_withdraws(run, pulled):
    """The author; an agent its own record; and neither the person behind the
    agent, nor the agent for its person, nor a stranger (ADR-0069 answer 3)."""
    person, stranger = new_identity(), new_identity()
    agent, signing = _agent_for(person)
    by_person = _assertion(person, "zz.person")
    by_agent = _assertion(agent, "zz.agent", **signing)
    both = sorted([_name(by_person), _name(by_agent)])
    run("follow", person.public_key_hex)
    pulled(by_person, by_agent)
    assert _installed() == both
    wrong = [retraction(person, assertion_sha256(by_agent)),
             retraction(agent, assertion_sha256(by_person), **signing),
             retraction(stranger, assertion_sha256(by_person), assertion_sha256(by_agent))]
    out, err = pulled(*wrong)
    assert _installed() == both and "0 removed" in out and "3 rejected" in out
    for withdrawal in wrong:
        assert _rejection(withdrawal) in err
    out, err = pulled(retraction(agent, assertion_sha256(by_agent), **signing))
    assert _installed() == [_name(by_person)] and err == ""
    pulled(retraction(person, assertion_sha256(by_person)))
    assert _installed() == []


def test_only_the_signing_key_withdraws_evidence(run, pulled):
    author, person = new_identity(), new_identity()
    agent, signing = _agent_for(person)
    record = _assertion(author)
    proof = _record(record, agent, **signing)
    _policy(person)
    pulled(record, proof)
    wrong = retraction(person, record_sha256(proof))
    _, err = pulled(wrong)
    assert _installed() == [_name(record)] and _rejection(wrong) in err
    pulled(retraction(agent, record_sha256(proof), **signing))
    assert _installed() == []


def test_a_mixed_retraction_withdraws_its_signers_records_only(run, pulled):
    one, two = new_identity(), new_identity()
    a, b = _assertion(one, "zz.a"), _assertion(two, "zz.b")
    for ident in (one, two):
        run("follow", ident.public_key_hex)
    mixed = retraction(one, assertion_sha256(a), assertion_sha256(b))
    _, err = pulled(a, b, mixed)
    assert _installed() == [_name(b)] and _rejection(mixed) in err


def test_the_same_rows_by_two_keys_are_withdrawn_one_key_at_a_time(run, pulled):
    one, two = new_identity(), new_identity()
    a, b = _assertion(one), _assertion(two)
    for ident in (one, two):
        run("follow", ident.public_key_hex)
    _, err = pulled(a, b, retraction(one, assertion_sha256(a)))
    assert _installed() == [_name(b)] and err == ""


def test_a_retraction_of_a_record_nobody_holds_says_nothing(run, pulled):
    out, err = pulled(retraction(new_identity(), "ab" * 32))
    assert err == "" and "0 rejected" in out


# -- final --------------------------------------------------------------------------

def test_nothing_undoes_a_retraction(run, pulled):
    author = new_identity()
    record = _assertion(author, created_day="2026-12-01")
    sha = assertion_sha256(record)
    run("follow", author.public_key_hex)
    # It arrives before its target, and is dated before it.
    withdrawal = retraction(author, sha, created_day="2026-11-01")
    pulled(withdrawal)
    pulled(record)
    assert _installed() == []
    # The same rows signed again, later; a retraction of the retraction; and
    # mirrors that never carried the retraction.
    pulled(_assertion(author, created_day="2026-12-24"))
    pulled(retraction(author, record_sha256(withdrawal), created_day="2026-12-24"))
    pulled(record)
    assert _installed() == []
    # Restoring the content is publishing it again: another key's, or other rows.
    other, changed = _assertion(new_identity()), _assertion(author, "zz.changed")
    run("follow", other["author"])
    pulled(other, changed)
    assert _installed() == sorted([_name(other), _name(changed)])


def test_the_store_is_what_remembers_a_retraction(run, pulled):
    """The limit of "final": the store is a cache. Deleted, a mirror without the
    retraction brings the assertion back, and one with it takes it away again."""
    author = new_identity()
    record = _assertion(author)
    withdrawal = retraction(author, assertion_sha256(record))
    run("follow", author.public_key_hex)
    pulled(record, withdrawal)
    assert _installed() == []
    shutil.rmtree(store_dir())
    pulled(record)
    assert _installed() == [_name(record)]
    # An installed file whose record no mirror and no store holds stays ...
    shutil.rmtree(store_dir())
    pulled()
    assert _installed() == [_name(record)]
    # ... until the record and its retraction are both there again.
    pulled(withdrawal)
    assert _installed() == [_name(record)]
    pulled(record)
    assert _installed() == []


def test_retractions_reach_a_reader_from_git_mirrors_too(run, tmp_path):
    author = new_identity()
    record = _assertion(author)
    run("follow", author.public_key_hex)
    work, bare, url = make_mirror(tmp_path, "one", [record])
    run("sources", "add", url)
    run("sources", "add", make_mirror(tmp_path, "two", [record])[2])
    assert "1 installed" in run("pull", "--from-git")[1]
    add_commit(work, [retraction(author, assertion_sha256(record))], push_to=bare)
    out = run("pull", "--from-git")[1]
    assert _installed() == [] and "(withdrawn by its author)" in out


# -- records that are not the author's valid retraction ---------------------------------

def _place(root, rel, data):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _forged(kind, author, stranger, target, root):
    """Put in ``root`` something that is not ``author``'s valid retraction of
    ``target`` and would withdraw it if one check were missing."""
    real = retraction(author, target)
    place = f"retractions/{author.public_key_hex}/{record_sha256(real)}.json"
    if kind == "another signer under the author's name":
        _place(root, place, serialize(
            {**retraction(stranger, target), "author": author.public_key_hex}))
    elif kind == "the target changed after signing":
        _place(root, place, serialize({**retraction(author, "cd" * 32), "withdrawn": [target]}))
    elif kind == "a stranger's, stored in the author's folder":
        theirs = retraction(stranger, target)
        _place(root, f"retractions/{author.public_key_hex}/{record_sha256(theirs)}.json",
               serialize(theirs))
    elif kind == "stored among the assertions":
        _place(root, f"feeds/{author.public_key_hex}/{record_sha256(real)}.json", serialize(real))
    elif kind == "larger than the cap":
        _place(root, place, serialize(real) + b" " * env.MAX_RETRACTION_BYTES)
    elif kind == "a link to the real one":
        elsewhere = root.parent / f"{root.name}-elsewhere.json"
        elsewhere.write_bytes(serialize(real))
        (root / place).parent.mkdir(parents=True)
        (root / place).symlink_to(elsewhere)
    else:
        assert kind == "a retraction of the retraction"
        _place(root, place, serialize(real))
        undo = retraction(author, record_sha256(real))
        _place(root, f"retractions/{author.public_key_hex}/{record_sha256(undo)}.json",
               serialize(undo))


@pytest.mark.parametrize("kind", [
    "another signer under the author's name",
    "the target changed after signing",
    "a stranger's, stored in the author's folder",
    "stored among the assertions",
    "larger than the cap",
    "a link to the real one",
])
def test_what_is_not_the_authors_valid_retraction_withdraws_nothing(kind, run, pulled, tmp_path):
    author, stranger = new_identity(), new_identity()
    record = _assertion(author)
    target = assertion_sha256(record)
    run("follow", author.public_key_hex)
    pulled(record)
    root = tmp_path / "forged"
    root.mkdir()
    _forged(kind, author, stranger, target, root)
    code, out, err = run("pull", "--from-dir", str(root))
    assert code == 0 and _installed() == [_name(record)], kind
    assert "0 withdrawn" in out and "0 removed" in out
    assert not list((store_dir() / "retractions").glob("*/*.json")), "it was kept"
    # Control: the author's own retraction, from a mirror, does withdraw it.
    pulled(retraction(author, target))
    assert _installed() == []


def test_a_retraction_of_a_retraction_restores_nothing(run, pulled, tmp_path):
    author = new_identity()
    record = _assertion(author)
    run("follow", author.public_key_hex)
    pulled(record)
    root = tmp_path / "forged"
    root.mkdir()
    _forged("a retraction of the retraction", author, author, assertion_sha256(record), root)
    code, out, _ = run("pull", "--from-dir", str(root))
    assert code == 0 and _installed() == []
    pulled(record)
    assert _installed() == []


# -- refused keys -------------------------------------------------------------------

def test_a_refused_keys_retraction_changes_nothing_about_the_refusal(run, pulled):
    """Refusing the key already hides all it could withdraw, so ``pull`` prints
    the same with and without its retractions; unrefused, they hold."""
    author, bad = new_identity(), new_identity()
    good, theirs = _assertion(author, "zz.good"), _assertion(bad, "zz.theirs")
    note = _record(good, bad)
    run("follow", author.public_key_hex)
    run("refuse", bad.public_key_hex)
    pulled(good, theirs, note)
    before = pulled()
    after = pulled(retraction(bad, assertion_sha256(theirs), record_sha256(note)),
                   retraction(bad, assertion_sha256(good)))
    assert after == before and _installed() == [_name(good)]
    assert "1 from keys you refuse, 0 withdrawn" in after[0]
    assert "1 evidence record(s) from keys you refuse not shown" in after[0]
    # Control: the same store once the key is no longer refused.
    run("unrefuse", bad.public_key_hex)
    run("follow", bad.public_key_hex)
    out, _ = pulled()
    assert _installed() == [_name(good)] and "1 withdrawn by their authors" in out
    assert "evidence  " not in out


# -- no text -----------------------------------------------------------------------

def test_a_reason_in_words_is_refused_by_field(run, pulled, tmp_path):
    author = new_identity()
    record = _assertion(author)
    run("follow", author.public_key_hex)
    honest = retraction(author, assertion_sha256(record), reason="wrong")
    worded = resigned(author, honest, reason=MARK)
    pulled(record)
    out, err = pulled(worded)
    assert _installed() == [_name(record)]
    assert "reason must be empty or one of" in err and WORD not in out + err
    # Control: a word of the list, the rest the same, and it takes effect.
    pulled(honest)
    assert _installed() == []


@pytest.mark.parametrize("change,field", [
    ({"withdrawn": [MARK]}, "withdrawn"), ({"replaced_by": [MARK]}, "replaced_by"),
    ({"reason": [WORD]}, "reason"), ({WORD: MARK}, "1 extra")])
def test_a_malformed_retraction_is_refused_without_its_text(run, tmp_path, change, field):
    author = new_identity()
    place = tmp_path / "m" / "retractions" / author.public_key_hex / f"{'cd' * 32}.json"
    place.parent.mkdir(parents=True)
    place.write_bytes(serialize(resigned(author, retraction(author, "ab" * 32), **change)))
    code, out, err = run("pull", "--from-dir", str(tmp_path / "m"))
    assert code == 0 and "1 rejected" in out and field in err
    assert WORD not in out + err


def test_the_largest_retraction_fits_the_reader(tmp_path):
    """Every field is bounded, so the size limit refuses no valid retraction."""
    keys = [new_identity() for _ in range(5)]
    chain = [delegate(keys[i + 1], "person" if i == 3 else "agent", keys[i].public_key_hex)
             for i in range(4)]
    record = retraction(keys[0], *(f"{i:064x}" for i in range(16)), reason="replaced",
                        replaced_by=[f"{i:064x}" for i in range(16, 32)],
                        role="agent", delegation=chain)
    path, _ = write_to_dir(record, tmp_path)
    assert len(serialize(record)) <= env.MAX_RETRACTION_BYTES
    report = pull.PullReport()
    assert pull.collect_retractions(tmp_path, report) == {record_sha256(record): record}
    path.write_bytes(b" " * (env.MAX_RETRACTION_BYTES + 1))
    assert pull.collect_retractions(tmp_path, report) == {}
    assert "larger than" in report.rejected[0]


# -- any mix, any order, any mirrors ---------------------------------------------------

FOLLOWED, PERSON, STRANGER, REFUSED = (new_identity() for _ in range(4))
AGENT, AGENT_SIGNS = _agent_for(PERSON)
SIGNERS = [(FOLLOWED, {}), (PERSON, {}), (AGENT, AGENT_SIGNS), (STRANGER, {}), (REFUSED, {})]
#: ``zz.one`` is signed by a followed, an unfollowed and a refused key.
ASSERTIONS = [
    _assertion(FOLLOWED, "zz.one"), _assertion(STRANGER, "zz.one"), _assertion(REFUSED, "zz.one"),
    _assertion(PERSON, "zz.person"), _assertion(AGENT, "zz.agent", **AGENT_SIGNS),
    _assertion(STRANGER, "zz.admitted"), _assertion(STRANGER, "zz.nothing")]
ADMITTED = ASSERTIONS[5]
PROOF = _record(ADMITTED, FOLLOWED)
VETO = _record(ADMITTED, AGENT, lost=1, **AGENT_SIGNS)
EVIDENCE = [PROOF, VETO, _record(ADMITTED, REFUSED, lost=1), _record(ADMITTED, STRANGER, lost=1)]
TARGETS = sorted({env.record_id(r) for r in ASSERTIONS + EVIDENCE})

withdrawals = st.builds(
    lambda signer, hashes, reason, worded: (
        (lambda r: resigned(signer[0], r, reason=MARK) if worded else r)(
            retraction(signer[0], *hashes, reason=reason, **signer[1]))),
    st.sampled_from(SIGNERS),
    st.lists(st.sampled_from(TARGETS), min_size=2, max_size=6, unique=True),
    st.sampled_from(["", "wrong", "replaced"]), st.sampled_from([False, False, True]))


def _play(rounds):
    """Pull each round's mirrors in one fresh home; (installed names, all printed)."""
    printed = io.StringIO()
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": f"{tmp}/config", "XDG_CACHE_HOME": f"{tmp}/cache"}), \
            contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
        for ident in (FOLLOWED, PERSON):
            assert cli.main(["follow", ident.public_key_hex]) == 0
        assert cli.main(["refuse", REFUSED.public_key_hex]) == 0
        policy_path().write_text('evidence_keys = ["follows"]\n[[rule]]\n')
        for number, mirrors in enumerate(rounds):
            argv = ["pull"]
            for name, records in enumerate(mirrors):
                root = Path(tmp, f"m{number}-{name}")
                root.mkdir()
                for record in records:
                    write_to_dir(record, root)
                argv += ["--from-dir", str(root)]
            assert cli.main(argv) == 0
        return _installed(), printed.getvalue()


def _expected(records):
    """What the rules above say is installed once all of ``records`` arrived."""
    gone = {(r["author"], sha) for r in records if r["kind"] == env.KIND_RETRACTION
            and r["reason"] != MARK for sha in r["withdrawn"]}
    standing = [r for r in records if r["kind"] != env.KIND_RETRACTION
                and (r["author"], env.record_id(r)) not in gone]
    names = {_name(r) for r in standing if r in (ASSERTIONS[0], ASSERTIONS[3], ASSERTIONS[4])}
    if ADMITTED in standing and PROOF in standing and VETO not in standing:
        names.add(_name(ADMITTED))
    return sorted(names)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.data())
def test_any_mix_in_any_order_from_any_mirrors(data):
    records = data.draw(st.lists(st.sampled_from(ASSERTIONS + EVIDENCE), min_size=6,
                                 max_size=11, unique_by=record_sha256))
    retractions = data.draw(st.lists(withdrawals, min_size=1, max_size=4))
    rounds = [[[], []], [[], []], [[], []]]
    placed = []
    for record in records + retractions:
        spots = data.draw(st.lists(st.tuples(st.integers(0, 2), st.integers(0, 1)),
                                   min_size=1, max_size=3, unique=True))
        placed.append((record, spots))
        for number, mirror in spots:
            rounds[number][mirror].append(record)
    installed, printed = _play(rounds)
    # (b) and (c), exactly: what stands is installed, and nothing else.
    assert installed == _expected(records + retractions)
    # (a) no word of a retraction, though every worded one was read and refused.
    assert WORD not in printed
    worded = {record_sha256(r) for r in retractions if r["reason"] == MARK}
    assert all(f"{sha}.json: reason must be" in printed for sha in worded)


# -- any standing of the reader toward the file -----------------------------------------

#: What a reader did with a pulled file before its author withdrew it, as the
#: commands they typed: (flags of ``social vouch <id>``, the answers given).
STANDINGS = {
    "community": [],
    "whole": [((), {"whole": "y"})],
    "rows": [(("--rows",), {"rows": "1"})],
    "rows then whole": [(("--rows",), {"rows": "1"}), ((), {"whole": "y"})],
    "whole, locked": [(("--lock",), {"whole": "y"})],
    "rows, locked": [(("--rows", "--lock"), {"rows": "1"})],
    "by hand": None,  # the provenance line deleted in an editor
}
OWNERS = [FOLLOWED, FOLLOWED, PERSON, PERSON]
FILES = [_assertion(owner, f"zz.st{number}") for number, owner in enumerate(OWNERS)]


def _answers(answers):
    def ask(prompt):
        return answers["rows"] if prompt.startswith("Which rows") else answers.get("whole", "n")
    return ask


def _holding(function):
    """The files of the reader's catalogue folder that hold ``function``."""
    return sorted(p for p in catalogue_home().rglob("*.yaml") if function in p.read_text())


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(st.sampled_from(sorted(STANDINGS)), min_size=len(FILES), max_size=len(FILES)),
       st.lists(st.sampled_from(["no", "first pull", "second pull"]),
                min_size=len(FILES), max_size=len(FILES)))
def test_after_a_withdrawal_no_row_of_it_is_left_to_a_reader_who_did_not_lock_it(standings, withdrawn):
    """Whatever the reader did with a file (nothing, vouched for all of it,
    picked rows, both, or deleted the line by hand), once its author's
    withdrawal has arrived no file of the catalogue folder holds a row of it,
    unless the reader locked it; and a locked one is named at every pull."""
    from hypergumbo_social import lists
    from hypergumbo_social.paths import locked_path

    printed = io.StringIO()
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": f"{tmp}/config", "XDG_CACHE_HOME": f"{tmp}/cache"}), \
            contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
        def pull_from(name, records):
            root = Path(tmp, name)
            root.mkdir()
            for record in records:
                write_to_dir(record, root)
            printed.truncate(0)
            printed.seek(0)
            assert cli.main(["pull", "--from-dir", str(root)]) == 0
            return printed.getvalue()

        for ident in (FOLLOWED, PERSON):
            assert cli.main(["follow", ident.public_key_hex]) == 0
        pull_from("first", FILES)
        for record, standing in zip(FILES, standings, strict=True):
            steps = STANDINGS[standing]
            if steps is None:
                _vouched_for(record)
                continue
            for flags, answers in steps:
                # Vouching is a person's act: the command runs only at a terminal.
                with mock.patch.object(cli, "_is_terminal", lambda: True):
                    assert cli.main(["vouch", assertion_sha256(record)[:8], *flags],
                                    ask=_answers(answers)) == 0
        locked = set(lists.read_locked(locked_path()))
        # The standings did what their names say, so no case below is empty.
        for record, standing in zip(FILES, standings, strict=True):
            assert (_name(record) in locked) == standing.endswith("locked"), standing
            # Picked rows are a second file, until the whole file is vouched for.
            assert len(_holding(record["payload"].split('"')[1])) == (
                2 if standing in ("rows", "rows, locked") else 1), standing
        rounds = {when: [retraction(owner, assertion_sha256(record))
                         for record, owner, at in zip(FILES, OWNERS, withdrawn, strict=True) if at == when]
                  for when in ("first pull", "second pull")}
        arrived = set()
        for when in ("first pull", "second pull", "third pull"):
            out = pull_from(when.replace(" ", "-"), rounds.get(when, []))
            arrived |= {_name(r) for r, at in zip(FILES, withdrawn, strict=True) if at == when}
            for record in FILES:
                name, function = _name(record), record["payload"].split('"')[1]
                path = catalogue_home() / "function_summaries.d" / name
                if name not in arrived:
                    assert path.is_file(), "a file nobody withdrew stays"
                elif name in locked:
                    assert path.is_file()
                    assert (f"kept      {path} (WITHDRAWN by its author; it stays only "
                            "because you locked it)") in out
                else:
                    assert _holding(function) == [], (name, when)
