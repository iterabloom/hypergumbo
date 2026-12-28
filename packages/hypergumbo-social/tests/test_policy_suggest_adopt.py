# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rollout step 3: the install policy, suggest, adopt and unadopt."""

from __future__ import annotations

import pytest

from hypergumbo_social import cli, experiment, lists
from hypergumbo_social.envelope import assertion_sha256, build_envelope
from hypergumbo_social.evidence import evidence_body
from hypergumbo_social.paths import adopted_path, catalogue_home, policy_path, store_dir
from hypergumbo_social.policy import Policy, Rule, decide, describe_policy, load_policy, passes
from hypergumbo_social.publish import prepare_evidence, write_to_dir
from hypergumbo_social.pull import PREFIX, PullReport, install

from social_helpers import clean_scan, new_identity, summary_overlay

PYDANTIC = {"kind": "package", "ecosystem": "pypi", "name": "pydantic", "versions": ">=2"}
GO = {"kind": "convention", "language": "go"}


def _assertion(ident=None, fn="zz.f", applies_to=(PYDANTIC, GO)):
    return build_envelope(ident or new_identity(), "function_summaries", summary_overlay(fn),
                          applies_to=list(applies_to), parents=["ab" * 32])


def _counts(removed=19, added=0, lost=0):
    return {"before": 120, "after": 120 - removed + added, "removed": removed,
            "added": added, "true_findings_lost": lost, "reviewed": removed,
            "reviewed_of": removed + added}


def _record(subject, ident, level="contextual", conclusion="supports", executed=True,
            **counts):
    body = evidence_body(
        subject, disclosure=level, conclusion=conclusion, executed=executed,
        counts=None if level == "minimal" else _counts(**counts),
        adjudication="human", adjudication_detail="read", limitations="",
        environment={"hypergumbo_version": "1", "catalogue_state": "cd" * 32,
                     "command": "dead-code-maybe"},
        observed=[PYDANTIC], reproduction="x", repository={"url": "u", "commit": "c"},
        catalogue=[])
    return prepare_evidence(ident, body, scan=clean_scan)


# -- the policy file ---------------------------------------------------------------

def test_no_policy_file_means_follows_only(xdg):
    policy = load_policy(policy_path())
    assert policy == Policy()
    assert describe_policy(policy)[-1].startswith("evidence rules: none")


def test_a_policy_file_reads_keys_and_rules(xdg):
    key = "e" * 64
    policy_path().parent.mkdir(parents=True)
    policy_path().write_text(
        f'evidence_keys = ["follows", "{key}"]\n\n[[rule]]\n\n[[rule]]\n'
        'min_disclosure = "full"\nconclusions = ["supports", "boundary"]\n'
        'removed_at_least = 0\nmax_added = 2\nother_author = false\n'
        'veto_true_findings_lost = false\n')
    policy = load_policy(policy_path())
    assert policy.evidence_keys == {key} and policy.follows_count
    assert policy.rules[0] == Rule()
    assert policy.rules[1].max_added == 2 and policy.rules[1].conclusions == (
        "supports", "boundary")
    record = {"author": "f" * 64, "role": "person"}
    assert policy.counts_evidence_from(record, {"f" * 64})
    assert not policy.counts_evidence_from(record, set())
    assert policy.counts_evidence_from({"author": key, "role": "person"}, set())
    lines = describe_policy(policy)
    assert "the keys you follow, " + key in lines[1]
    assert "added at most 2" in lines[3] and "vetoed" not in lines[3]


@pytest.mark.parametrize("text,message", [
    ("nope = 1\n", "unknown setting"),
    ("evidence_keys = \"follows\"\n", "must be a list"),
    ("evidence_keys = [\"me\"]\n", "not a public key"),
    ("rule = 3\n", r"written \[\[rule\]\]"),
    ("rule = [3]\n", "must be a table"),
    ("[[rule]]\nspeed = 1\n", "unknown setting"),
    ("[[rule]]\nmethod = \"vibes\"\n", "method"),
    ("[[rule]]\nmin_disclosure = \"some\"\n", "min_disclosure"),
    ("[[rule]]\nconclusions = []\n", "conclusions"),
    ("[[rule]]\nconclusions = [\"great\"]\n", "conclusions"),
    ("[[rule]]\nmax_added = -1\n", "max_added"),
    ("[[rule]]\nremoved_at_least = true\n", "removed_at_least"),
    ("[[rule]]\nother_author = 1\n", "other_author"),
    ("[[[\n", "not valid TOML"),
])
def test_a_malformed_policy_is_refused_by_name(xdg, text, message):
    policy_path().parent.mkdir(parents=True)
    policy_path().write_text(text)
    with pytest.raises(lists.ListError, match=message):
        load_policy(policy_path())


# -- one record against one rule ---------------------------------------------------

def test_passes_reads_each_observation_and_buckets_conservatively():
    author, witness = new_identity(), new_identity()
    subject = _assertion(author)
    rule = Rule()
    assert passes(rule, _record(subject, witness), subject)
    assert not passes(rule, _record(subject, author), subject)           # self
    assert passes(Rule(other_author=False), _record(subject, author), subject)
    assert not passes(rule, _record(subject, witness, level="quantitative"), subject)
    assert not passes(rule, _record(subject, witness, level="minimal"), subject)
    assert not passes(Rule(min_disclosure="minimal"), _record(subject, witness, level="minimal"),
                      subject)
    assert not passes(rule, _record(subject, witness, conclusion="boundary"), subject)
    assert not passes(rule, _record(subject, witness, executed=False), subject)
    assert not passes(rule, _record(subject, witness, removed=0), subject)
    assert not passes(rule, _record(subject, witness, lost=1), subject)
    assert not passes(Rule(method="other"), _record(subject, witness), subject)
    # A bucket passes an upper limit only by its high end.
    assert not passes(Rule(max_added=1), _record(subject, witness, added=1), subject)
    assert passes(Rule(max_added=2), _record(subject, witness, added=1), subject)
    assert passes(Rule(max_added=1), _record(subject, witness, level="full", added=1),
                  subject)
    big = _record(subject, witness, added=20000)
    assert not passes(Rule(max_added=50000), big, subject)
    # ...and a lower limit by its low end: 3-5 does not promise 4.
    assert not passes(Rule(removed_at_least=4), _record(subject, witness, removed=4), subject)


def test_decide_admits_on_one_record_and_never_on_a_count():
    author, witness, stranger = new_identity(), new_identity(), new_identity()
    a, b, c = (_assertion(author, fn) for fn in ("zz.a", "zz.b", "zz.c"))
    assertions = {(author.public_key_hex, assertion_sha256(e)): e for e in (a, b, c)}
    records = [_record(a, witness), _record(b, witness, conclusion="boundary"),
               _record(b, stranger), _record(c, witness), _record(c, witness, lost=1,
                                                                    level="full")]
    evidence = {str(i): r for i, r in enumerate(records)}
    policy = Policy(evidence_keys=frozenset({witness.public_key_hex}), rules=(Rule(),))
    chosen = decide(policy, assertions, evidence, set())
    # a: one passing record. b: the passing record is from a key outside the
    # set. c: a passing record, vetoed by a record that lost a true finding.
    assert list(chosen) == [assertion_sha256(a)]
    assert chosen[assertion_sha256(a)].startswith("policy rule 1: evidence ")
    unvetoed = Policy(evidence_keys=frozenset({witness.public_key_hex}),
                      rules=(Rule(veto_true_findings_lost=False),))
    assert assertion_sha256(c) in decide(unvetoed, assertions, evidence, set())
    via_follows = Policy(follows_count=True, rules=(Rule(),))
    assert decide(via_follows, assertions, evidence, {stranger.public_key_hex}) == {
        assertion_sha256(b): decide(via_follows, assertions, evidence,
                                    {stranger.public_key_hex})[assertion_sha256(b)]}
    assert decide(Policy(), assertions, evidence, set()) == {}


# -- install with reasons ----------------------------------------------------------

def test_install_places_an_extra_assertion_once_and_keeps_it(xdg):
    one, two = new_identity(), new_identity()
    env1, env2 = _assertion(one), _assertion(two)  # same rows, same domain
    sha = assertion_sha256(env1)
    assert sha == assertion_sha256(env2)
    envelopes = {(one.public_key_hex, sha): env1, (two.public_key_hex, sha): env2}
    report = install(envelopes, set(), catalogue_home(), PullReport(), {sha: "adopted"})
    assert len(report.installed) == 1 and report.not_followed == 1
    assert report.because == {sha: "adopted"}
    again = install(envelopes, set(), catalogue_home(), PullReport(), {sha: "adopted"})
    assert again.unchanged == 1 and again.removed == []
    gone = install(envelopes, set(), catalogue_home(), PullReport(), {})
    assert len(gone.removed) == 1


# -- the commands ------------------------------------------------------------------

def run(capsys, *argv):
    code = cli.main(list(argv), ask=lambda p: "n")
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def world(xdg, tmp_path, monkeypatch):
    """A store with two assertions about pydantic and one about go, and evidence."""
    monkeypatch.setattr(experiment, "repo_facts",
                        lambda repo: ({"pypi": {"pydantic"}}, {"python"}))
    author, witness = new_identity(), new_identity()
    py = _assertion(author, "zz.py")
    other = _assertion(author, "zz.other", applies_to=(PYDANTIC,))
    go_only = _assertion(author, "zz.go", applies_to=(GO,))
    for env in (py, other, go_only, _record(py, witness), _record(py, author, lost=1,
                                                                  level="full")):
        write_to_dir(env, store_dir())
    repo = tmp_path / "repo"
    repo.mkdir()
    return author, witness, py, other, repo


def test_suggest_lists_matches_with_their_evidence_and_installs_nothing(world, capsys):
    author, witness, py, other, repo = world
    code, out, _ = run(capsys, "suggest", str(repo))
    assert code == 0 and "2 stored assertion(s) apply" in out
    assert "zz.go" not in out
    head = next(x for x in out.splitlines() if x.startswith(assertion_sha256(py)[:16]))
    assert "[not installed]" in head and author.public_key_hex[:8] in head
    assert "applies here: package:pypi:pydantic:>=2 (declared, versions not checked)" in out
    assert "not seen here: convention:go" in out
    lines = [x for x in out.splitlines() if x.strip().startswith("evidence:")]
    assert len(lines) == 2
    assert all("(not from one of your evidence keys)" in x for x in lines)
    assert not list(catalogue_home().rglob(f"{PREFIX}*"))
    assert run(capsys, "suggest", str(repo / "nope"))[0] == 2


def test_policy_admits_on_pull_and_suggest_says_why(world, capsys, tmp_path):
    author, witness, py, other, repo = world
    policy_path().parent.mkdir(parents=True, exist_ok=True)
    policy_path().write_text(f'evidence_keys = ["{witness.public_key_hex}"]\n[[rule]]\n')
    code, out, _ = run(capsys, "policy")
    assert code == 0 and "rule 1:" in out and "absent" not in out
    code, out, _ = run(capsys, "pull", "--from-dir", str(tmp_path / "empty"))
    assert code == 0 and "1 installed" in out and "because" in out
    assert "policy rule 1" in out
    _, out, _ = run(capsys, "suggest", str(repo))
    head = next(x for x in out.splitlines() if x.startswith(assertion_sha256(py)[:16]))
    assert "[installed: policy rule 1" in head
    # Following the author is the other way in, and suggest says so.
    run(capsys, "follow", author.public_key_hex)
    _, out, _ = run(capsys, "suggest", str(repo))
    assert "[installed: you follow its author]" in out


def test_adopt_installs_one_and_pull_keeps_it_until_unadopted(world, capsys, tmp_path):
    author, witness, py, other, repo = world
    sha = assertion_sha256(other)
    code, out, _ = run(capsys, "adopt", sha[:10], "--repo", str(repo))
    assert code == 0 and "installed" in out
    assert "package:pypi:pydantic:>=2: declared, versions not checked" in out
    (entry,) = lists.read_adopted(adopted_path())
    assert entry.hash == sha and entry.basis.startswith("package:pypi")
    assert "already adopted" in run(capsys, "adopt", sha[:10])[1]
    code, out, _ = run(capsys, "pull", "--from-dir", str(tmp_path / "empty"))
    assert "0 removed" in out and "because" in out and "adopted (package:pypi" in out
    assert run(capsys, "unadopt", "abc")[0] == 2
    # Un-adopting removes the file at once; the next pull has nothing to remove.
    code, out, _ = run(capsys, "unadopt", sha[:8])
    assert code == 0 and out.count("removed   ") == 1
    code, out, _ = run(capsys, "pull", "--from-dir", str(tmp_path / "empty"))
    assert "0 removed" in out and "adopted (package:pypi" not in out


def test_adopt_without_a_repo_and_of_a_nonmatching_repo(world, capsys, monkeypatch):
    author, witness, py, other, repo = world
    assert "no repository checked" in run(capsys, "adopt", assertion_sha256(py)[:8])[1]
    monkeypatch.setattr(experiment, "repo_facts", lambda repo: ({}, set()))
    out = run(capsys, "adopt", assertion_sha256(other)[:8], "--repo", str(repo))[1]
    assert "nothing it names was seen" in out


def test_adopt_refuses_what_would_not_install(xdg, capsys):
    env = build_envelope(new_identity(), "cfg_nodes", "a: 1\n", applies_to=[GO], parents=["ab" * 32])
    write_to_dir(env, store_dir())
    code, _, err = run(capsys, "adopt", assertion_sha256(env)[:8])
    assert code == 1 and "cannot be shared" in err
    assert lists.read_adopted(adopted_path()) == []


def test_a_malformed_adopted_list_is_refused(xdg, capsys):
    adopted_path().parent.mkdir(parents=True)
    adopted_path().write_text('[[adopted]]\nhash = "nothex"\n')
    with pytest.raises(lists.ListError, match="malformed"):
        lists.read_adopted(adopted_path())
    with pytest.raises(lists.ListError, match="not adopted"):
        adopted_path().write_text("")
        lists.remove_adopted(adopted_path(), "a" * 64)


def test_policy_command_with_no_file(xdg, capsys):
    code, out, _ = run(capsys, "policy")
    assert code == 0 and "absent: the default applies" in out
