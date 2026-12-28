# SPDX-License-Identifier: AGPL-3.0-or-later
"""The refused-keys list: the mirror of follow.

A refused key's assertions never install and its evidence never counts,
whatever the follow list, the policy or an earlier adoption says. Each test
names one way a refused key's work could still take effect and shows it does
not.
"""

from __future__ import annotations

import pytest
from social_helpers import APPLIES, clean_scan, new_identity, summary_overlay

from hypergumbo_social import cli, lists
from hypergumbo_social.envelope import assertion_sha256, build_envelope
from hypergumbo_social.evidence import evidence_body
from hypergumbo_social.paths import (
    catalogue_home,
    follows_path,
    policy_path,
    refused_path,
    store_dir,
)
from hypergumbo_social.policy import Policy, Rule, decide
from hypergumbo_social.publish import prepare_evidence, write_to_dir
from hypergumbo_social.pull import PREFIX, PullReport, install, is_refused
from hypergumbo_social.roles import delegate

KEY = "ab" * 32


def _assertion(ident, fn="zz.f"):
    return build_envelope(ident, "function_summaries", summary_overlay(fn),
                          applies_to=list(APPLIES), parents=["ab" * 32])


def _record(subject, ident, lost=0):
    body = evidence_body(
        subject, disclosure="full" if lost else "contextual", conclusion="supports",
        executed=True,
        counts={"before": 120, "after": 101, "removed": 19, "added": 0,
                "true_findings_lost": lost, "reviewed": 19, "reviewed_of": 19},
        adjudication="human", adjudication_detail="read", limitations="",
        environment={"hypergumbo_version": "1", "catalogue_state": "cd" * 32,
                     "command": "dead-code-maybe"},
        observed=list(APPLIES), reproduction="x", repository={"url": "u", "commit": "c"},
        catalogue=[])
    return prepare_evidence(ident, body, scan=clean_scan)


def _installed():
    return sorted(p.name for p in catalogue_home().rglob(f"{PREFIX}*"))


def run(capsys, *argv):
    code = cli.main(list(argv), ask=lambda p: "n")
    out = capsys.readouterr()
    return code, out.out, out.err


# -- the list ----------------------------------------------------------------------

def test_the_refused_list_adds_once_relabels_and_removes(tmp_path):
    path = tmp_path / "refused.toml"
    assert lists.read_refused(path) == []
    assert lists.add_refused(path, KEY.upper(), "spam") is True
    assert lists.add_refused(path, KEY) is False
    assert lists.add_refused(path, KEY, "spam") is False
    assert lists.add_refused(path, KEY, "published a wrong row twice") is True
    assert lists.read_refused(path) == [lists.Refused(KEY, "published a wrong row twice")]
    lists.remove_refused(path, KEY)
    assert lists.read_refused(path) == []


@pytest.mark.parametrize("call", [
    lambda p: lists.add_refused(p, "not a key"),
    lambda p: lists.remove_refused(p, KEY),
])
def test_a_malformed_key_and_an_unlisted_key_are_errors(tmp_path, call):
    # A typo in ``unrefuse`` must not leave the user believing a key is trusted again.
    with pytest.raises(lists.ListError):
        call(tmp_path / "refused.toml")


def test_a_malformed_refused_file_is_refused_by_name(tmp_path):
    path = tmp_path / "refused.toml"
    path.write_text('[[refused]]\nkey = "zz"\n')
    with pytest.raises(lists.ListError, match="malformed key"):
        lists.read_refused(path)


# -- install -----------------------------------------------------------------------

def test_a_refused_key_does_not_install_though_followed(xdg):
    # The command line keeps a key off both lists; ``install`` does not rely on it.
    author = new_identity()
    env = _assertion(author)
    key = (author.public_key_hex, assertion_sha256(env))
    report = install({key: env}, {author.public_key_hex}, catalogue_home(), PullReport(),
                     refused={author.public_key_hex})
    assert report.installed == [] and report.refused == 1 and report.not_followed == 0
    assert _installed() == []


def test_a_refused_key_does_not_install_through_the_policy_or_an_adoption(xdg):
    author = new_identity()
    env = _assertion(author)
    sha = assertion_sha256(env)
    report = install({(author.public_key_hex, sha): env}, set(), catalogue_home(),
                     PullReport(), {sha: "policy rule 1"}, refused={author.public_key_hex})
    assert report.installed == [] and report.because == {} and _installed() == []


def test_the_same_rows_from_a_key_that_is_not_refused_still_install(xdg):
    bad, good = new_identity(), new_identity()
    one, two = _assertion(bad), _assertion(good)
    sha = assertion_sha256(one)
    assert sha == assertion_sha256(two)
    envelopes = {(bad.public_key_hex, sha): one, (good.public_key_hex, sha): two}
    report = install(envelopes, {good.public_key_hex}, catalogue_home(), PullReport(),
                     refused={bad.public_key_hex})
    assert len(report.installed) == 1 and report.refused == 1
    assert _installed() == [f"{PREFIX}{good.public_key_hex[:8]}--{sha[:8]}.yaml"]


def test_refusing_removes_what_the_key_had_installed(xdg):
    author = new_identity()
    env = _assertion(author)
    envelopes = {(author.public_key_hex, assertion_sha256(env)): env}
    install(envelopes, {author.public_key_hex}, catalogue_home(), PullReport())
    assert len(_installed()) == 1
    # Still on the follow list: the refusal alone must remove the file.
    report = install(envelopes, {author.public_key_hex}, catalogue_home(), PullReport(),
                     refused={author.public_key_hex})
    assert _installed() == [] and len(report.removed) == 1
    assert report.removed == report.removed_refused


def test_refusing_a_person_refuses_what_their_agent_signs(xdg):
    person, lead, agent = new_identity(), new_identity(), new_identity()
    env = build_envelope(agent, "function_summaries", summary_overlay("zz.f"),
                         applies_to=list(APPLIES), parents=["ab" * 32], role="agent",
                         created_day="2026-12-20", delegation=[
                             delegate(lead, "agent", agent.public_key_hex,
                                      created_day="2026-12-02"),
                             delegate(person, "person", lead.public_key_hex,
                                      created_day="2026-12-01")])
    # The signing key, the person it answers to, and the agent in between.
    for key in (agent, person, lead):
        assert is_refused(env, {key.public_key_hex})
    assert not is_refused(env, {KEY})
    key = (agent.public_key_hex, assertion_sha256(env))
    # The reader follows the agent key directly and refuses the person behind it.
    report = install({key: env}, {agent.public_key_hex}, catalogue_home(), PullReport(),
                     refused={person.public_key_hex})
    assert report.installed == [] and report.refused == 1


# -- evidence ----------------------------------------------------------------------

def test_a_refused_keys_evidence_admits_nothing_and_vetoes_nothing():
    author, witness, liar = new_identity(), new_identity(), new_identity()
    a, b = _assertion(author, "zz.a"), _assertion(author, "zz.b")
    assertions = {(author.public_key_hex, assertion_sha256(e)): e for e in (a, b)}
    evidence = {"1": _record(a, liar), "2": _record(b, witness),
                "3": _record(b, liar, lost=1)}
    keys = frozenset({witness.public_key_hex, liar.public_key_hex})
    policy = Policy(evidence_keys=keys, rules=(Rule(),))
    # Not refused: the liar's record admits a, and its lost-finding record vetoes b.
    assert list(decide(policy, assertions, evidence, set())) == [assertion_sha256(a)]
    # Refused: neither of its records counts, in either direction.
    refused = {liar.public_key_hex}
    assert list(decide(policy, assertions, evidence, set(), refused)) == [assertion_sha256(b)]


def test_the_policy_never_admits_an_assertion_a_refused_key_signed():
    author, witness = new_identity(), new_identity()
    a = _assertion(author)
    assertions = {(author.public_key_hex, assertion_sha256(a)): a}
    policy = Policy(evidence_keys=frozenset({witness.public_key_hex}), rules=(Rule(),))
    evidence = {"1": _record(a, witness)}
    assert decide(policy, assertions, evidence, set())
    assert decide(policy, assertions, evidence, set(), {author.public_key_hex}) == {}


# -- the commands ------------------------------------------------------------------

@pytest.fixture
def world(xdg):
    """A store with one assertion by ``author`` and passing evidence by ``witness``."""
    author, witness = new_identity(), new_identity()
    env = _assertion(author)
    for record in (env, _record(env, witness)):
        write_to_dir(record, store_dir())
    return author, witness, env


def test_refuse_unrefuse_and_the_list(xdg, capsys):
    code, out, _ = run(capsys, "refuse", KEY, "--label", "wrong twice")
    assert code == 0 and out.startswith("refused")
    assert run(capsys, "refuse", KEY)[1].startswith("already refused")
    assert run(capsys, "refused")[1] == f"{KEY}  wrong twice\n"
    assert run(capsys, "unrefuse", KEY)[0] == 0
    assert run(capsys, "refused")[1] == ""
    assert run(capsys, "unrefuse", KEY)[0] == 2
    assert run(capsys, "refuse", "nope")[0] == 2


def test_refusing_a_followed_key_unfollows_it_and_says_so(xdg, capsys):
    run(capsys, "follow", KEY)
    code, out, _ = run(capsys, "refuse", KEY)
    assert code == 0 and "no longer followed" in out
    assert lists.read_follows(follows_path()) == []
    assert [r.key for r in lists.read_refused(refused_path())] == [KEY]


def test_following_a_refused_key_is_an_error_that_names_the_way_out(xdg, capsys):
    run(capsys, "refuse", KEY)
    code, _, err = run(capsys, "follow", KEY)
    assert code == 2 and "unrefuse" in err
    assert lists.read_follows(follows_path()) == []


def test_pull_installs_nothing_from_a_refused_key_and_removes_what_it_had(
        world, capsys, tmp_path):
    author, witness, env = world
    empty = str(tmp_path / "empty")
    run(capsys, "follow", author.public_key_hex)
    assert "1 installed" in run(capsys, "pull", "--from-dir", empty)[1]
    # Refusing removes what the key installed at once, and says which file.
    code, out, _ = run(capsys, "refuse", author.public_key_hex)
    assert code == 0 and out.count("removed   ") == 1 and _installed() == []
    code, out, _ = run(capsys, "pull", "--from-dir", empty)
    assert code == 0 and _installed() == []
    assert "0 installed" in out and "0 removed" in out and "1 from keys you refuse" in out
    # Not listed as evidence either: nothing of the key's is installed to list it under.
    assert "evidence " not in out


def test_pull_removes_the_files_of_a_key_added_to_the_refused_list_by_hand(
        world, capsys, tmp_path):
    """The list is the reader's own file: a key written into it without the
    command still has its files removed, by the next pull, which says why."""
    author, witness, env = world
    empty = str(tmp_path / "empty")
    run(capsys, "follow", author.public_key_hex)
    assert "1 installed" in run(capsys, "pull", "--from-dir", empty)[1]
    lists.add_refused(refused_path(), author.public_key_hex)
    code, out, _ = run(capsys, "pull", "--from-dir", empty)
    assert code == 0 and _installed() == []
    assert "(signed by a key you refuse)" in out and "1 removed" in out


def test_pull_does_not_count_or_show_a_refused_witness(world, capsys, tmp_path):
    author, witness, env = world
    empty = str(tmp_path / "empty")
    policy_path().parent.mkdir(parents=True, exist_ok=True)
    policy_path().write_text(f'evidence_keys = ["{witness.public_key_hex}"]\n[[rule]]\n')
    code, out, _ = run(capsys, "pull", "--from-dir", empty)
    assert "1 installed" in out and "policy rule 1" in out and "evidence  " in out
    # The witness's evidence was all that admitted the file: it goes at once.
    code, out, _ = run(capsys, "refuse", witness.public_key_hex)
    assert code == 0 and out.count("removed   ") == 1 and _installed() == []
    code, out, _ = run(capsys, "pull", "--from-dir", empty)
    assert code == 0 and _installed() == [] and "0 removed" in out
    run(capsys, "follow", author.public_key_hex)
    out = run(capsys, "pull", "--from-dir", empty)[1]
    assert "1 installed" in out and "evidence  " not in out
    assert "1 evidence record(s) from keys you refuse not shown" in out


def test_suggest_leaves_out_what_only_refused_keys_signed(world, capsys, tmp_path,
                                                          monkeypatch):
    from hypergumbo_social import experiment

    monkeypatch.setattr(experiment, "repo_facts", lambda repo: ({}, {"python"}))
    author, witness, env = world
    repo = tmp_path / "repo"
    repo.mkdir()
    assert "1 stored assertion(s) apply" in run(capsys, "suggest", str(repo))[1]
    run(capsys, "refuse", witness.public_key_hex)
    out = run(capsys, "suggest", str(repo))[1]
    assert "1 stored assertion(s) apply" in out and "evidence:" not in out
    run(capsys, "refuse", author.public_key_hex)
    out = run(capsys, "suggest", str(repo))[1]
    assert "0 stored assertion(s) apply" in out
    assert "1 left out: signed only by keys you refuse" in out


def test_adopt_refuses_an_assertion_signed_by_a_refused_key(world, capsys):
    author, witness, env = world
    run(capsys, "refuse", author.public_key_hex)
    sha = assertion_sha256(env)
    code, _, err = run(capsys, "adopt", sha[:10])
    assert code == 1 and "a key you refuse" in err
    assert _installed() == []
    # The same rows from a key that is not refused can be adopted, as that key's.
    other = new_identity()
    write_to_dir(_assertion(other), store_dir())
    code, out, _ = run(capsys, "adopt", sha[:10])
    assert code == 0 and _installed() == [f"{PREFIX}{other.public_key_hex[:8]}--{sha[:8]}.yaml"]
    out = run(capsys, "pull", "--from-dir", str(store_dir().parent / "none"))[1]
    assert "0 removed" in out and "1 from keys you refuse" in out


def test_policy_command_counts_refused_keys(xdg, capsys):
    assert run(capsys, "policy")[1].endswith("refused keys: none\n")
    run(capsys, "refuse", KEY)
    assert run(capsys, "policy")[1].endswith(
        "refused keys: 1 (their assertions never install, their evidence never counts)\n")
