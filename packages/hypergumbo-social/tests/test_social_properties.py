# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two of the social invariants, as properties.

A BUCKETED COUNT PASSES ONLY IF EVERY VALUE IN ITS RANGE PASSES. A record
at the quantitative or contextual level carries its counts rounded to 1-2-5
ranges. A policy rule reads the low end for a floor and the high end for a
ceiling, so a rounded record is admitted only where the exact record would
have been, whatever the true counts were inside the ranges. And rounding
never hides a lost true finding: zero is a range of its own.

A REFUSED KEY NEVER INSTALLS OR COUNTS. With any mix of assertions and
evidence in a mirror, any follow list, any evidence keys and any refused
keys, ``pull`` installs exactly what it would install in a world where the
refused keys had signed nothing at all: not as authors, not as witnesses
whose record admits an assertion, not as witnesses whose record vetoes
one, and not through an agent that answers to a refused person.

The other two invariants are held where their code is: arrival order in
``test_retractions.py`` (any mix, in any order, from any mirrors), and a
community row never making a verdict cleaner in core's
``test_community_rows_never_clean_a_verdict.py``.
"""

from __future__ import annotations

import itertools
from functools import lru_cache

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from hypergumbo_social import cli
from hypergumbo_social.envelope import assertion_sha256, build_envelope
from hypergumbo_social.evidence import bucket, evidence_body
from hypergumbo_social.paths import catalogue_home, policy_path
from hypergumbo_social.policy import Rule, contradicts, passes
from hypergumbo_social.publish import prepare_evidence, write_to_dir
from hypergumbo_social.pull import PREFIX
from hypergumbo_social.roles import answerable, delegate

from social_helpers import APPLIES, clean_scan, new_identity, summary_overlay

_READ = ("removed", "added", "true_findings_lost")  # the counts a rule reads


def _assertion(ident, fn="zz.f", **more):
    return build_envelope(ident, "function_summaries", summary_overlay(fn),
                          applies_to=list(APPLIES), parents=["ab" * 32], **more)


def _record(subject, ident, level="contextual", *, removed=19, added=0, lost=0):
    body = evidence_body(
        subject, disclosure=level, conclusion="supports", executed=True,
        counts={"before": removed + 100, "after": 100 + added, "removed": removed,
                "added": added, "true_findings_lost": lost, "reviewed": removed,
                "reviewed_of": removed + added},
        adjudication="human", adjudication_detail="read", limitations="",
        environment={"hypergumbo_version": "1", "catalogue_state": "cd" * 32,
                     "command": "dead-code-maybe"},
        observed=list(APPLIES), reproduction="x", repository={"url": "u", "commit": "c"},
        catalogue=[])
    return prepare_evidence(ident, body, scan=clean_scan)


# -- a bucketed count passes only if every value in its range passes ------------------

@lru_cache(maxsize=None)
def _pair():
    author, witness = new_identity(), new_identity()
    return _assertion(author), witness


_count = st.one_of(st.integers(0, 12), st.integers(0, 12_000))
#: A rule's threshold is drawn NEAR the count it is compared with, so that it
#: falls inside the count's range often: that is where a rule reading the
#: wrong end of a range gives a different answer.
_near = st.one_of(st.integers(-6, 6), st.integers(-3_000, 3_000))


@lru_cache(maxsize=None)
def _exact(removed: int, added: int, lost: int):
    subject, witness = _pair()
    return _record(subject, witness, "full", removed=removed, added=added, lost=lost)


def _inside(data, pair) -> "list[int]":
    """The ends of a range and one value drawn between them. An open range
    (above 10,000) is tried up to 5,000 past its low end."""
    low, high = pair
    top = low + 5_000 if high is None else high
    return sorted({low, top, data.draw(st.integers(low, top))})


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(removed=_count, added=_count, lost=st.one_of(st.just(0), _count),
       floor_by=_near, lost_cap_by=_near, added_cap_by=st.one_of(st.none(), _near),
       level=st.sampled_from(["quantitative", "contextual"]), data=st.data())
def test_a_rounded_record_passes_only_where_every_count_in_its_ranges_would(
        removed, added, lost, floor_by, lost_cap_by, added_cap_by, level, data):
    subject, witness = _pair()
    rule = Rule(
        min_disclosure="quantitative", removed_at_least=max(0, removed + floor_by),
        max_true_findings_lost=max(0, lost + lost_cap_by),
        max_added=None if added_cap_by is None else max(0, added + added_cap_by))
    rounded = _record(subject, witness, level, removed=removed, added=added, lost=lost)
    ranges = rounded["observations"]["counts"]
    assert ranges["removed"] == bucket(removed), "reach: the counts are rounded"
    if not passes(rule, rounded, subject):
        return
    for values in itertools.product(*(_inside(data, ranges[key]) for key in _READ)):
        exact = _exact(*values)
        assert exact["observations"]["counts"]["removed"] == [values[0], values[0]]
        assert passes(rule, exact, subject), (values, ranges)


def test_the_property_above_reaches_its_passing_branch():
    """Reach: a rounded record does pass a rule its ranges satisfy, and one
    value outside a range is enough to fail the exact record."""
    subject, witness = _pair()
    rule = Rule(min_disclosure="quantitative", removed_at_least=11, max_added=5)
    assert passes(rule, _record(subject, witness, removed=15, added=4), subject)
    assert not passes(rule, _record(subject, witness, "full", removed=10, added=4), subject)
    assert not passes(rule, _record(subject, witness, "full", removed=15, added=6), subject)


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(lost=_count, level=st.sampled_from(["quantitative", "contextual", "sanitized", "full"]))
def test_rounding_never_hides_a_lost_true_finding(lost, level):
    subject, witness = _pair()
    record = _record(subject, witness, level, lost=lost)
    assert contradicts(record) == (lost >= 1)
    # ...and no rule that vetoes on a lost finding admits it (the default cap is 0).
    assert not (lost >= 1 and passes(Rule(min_disclosure="quantitative"), record, subject))


# -- a refused key never installs or counts -----------------------------------------------

@lru_cache(maxsize=None)
def _cast():
    """Four people and an agent that answers to the first; what they signed.

    Assertions: two each by the first three people, one the second and third
    both signed (the same rows), one by the agent. Evidence: a passing record
    by each of the last two people on every assertion that is not their own,
    and a record that lost a true finding by the fourth person on two of
    them."""
    people = [new_identity() for _ in range(4)]
    agent = new_identity()
    assertions = [_assertion(person, f"zz.f{n}{i}")
                  for n, person in enumerate(people[:3]) for i in range(2)]
    assertions += [_assertion(people[1], "zz.shared"), _assertion(people[2], "zz.shared")]
    assertions.append(_assertion(
        agent, "zz.by_agent", role="agent", created_day="2026-12-20",
        delegation=[delegate(people[0], "person", agent.public_key_hex,
                             created_day="2026-12-01")]))
    evidence = [_record(subject, witness)
                for subject in assertions for witness in people[2:]
                if answerable(subject) != witness.public_key_hex]
    evidence += [_record(subject, people[3], "full", lost=1) for subject in assertions[:2]]
    keys = [identity.public_key_hex for identity in (*people, agent)]
    return keys, assertions, evidence


def test_the_cast_is_what_the_property_needs():
    keys, assertions, evidence = _cast()
    assert assertion_sha256(assertions[6]) == assertion_sha256(assertions[7])
    assert assertions[6]["author"] != assertions[7]["author"]
    assert answerable(assertions[8]) == keys[0] and assertions[8]["author"] == keys[4]
    assert any(contradicts(record) for record in evidence)


def _installed_after_pull(root, monkeypatch, capsys, records, follows, refused, policy):
    """Pull ``records`` from a mirror into an empty home; the installed files."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(root / "cache"))
    mirror = root / "mirror"
    mirror.mkdir(parents=True)
    for record in records:
        write_to_dir(record, mirror)

    def run(*argv):
        code = cli.main(list(argv), ask=lambda prompt: "n")
        said = capsys.readouterr()
        assert code == 0, (argv, said.err)
        return said.out

    for key in follows:
        run("follow", key)
    for key in refused:
        run("refuse", key)  # this also unfollows it
    if policy is not None:
        policy_path().parent.mkdir(parents=True, exist_ok=True)
        policy_path().write_text(policy)
    run("pull", "--from-dir", str(mirror))
    return sorted(str(p.relative_to(catalogue_home()))
                  for p in catalogue_home().rglob(f"{PREFIX}*"))


def _policy(evidence_keys, veto) -> str:
    listed = ", ".join(f'"{key}"' for key in evidence_keys)
    return (f"evidence_keys = [{listed}]\n[[rule]]\n"
            + ("" if veto else "veto_true_findings_lost = false\n"))


_WORLDS = itertools.count()


@settings(max_examples=40, deadline=None,
          suppress_health_check=[HealthCheck.too_slow,
                                 HealthCheck.function_scoped_fixture])
@given(data=st.data())
def test_a_refused_key_takes_no_part_in_what_pull_installs(
        data, tmp_path, monkeypatch, capsys):
    keys, assertions, evidence = _cast()
    people = keys[:4]
    # Most of what the cast signed is in the mirror: a draw leaves a few
    # records out, so that the routes by which a key can count stay open.
    left_out = data.draw(st.lists(st.sampled_from(assertions + evidence), max_size=6,
                                  unique_by=id))
    records = [r for r in assertions + evidence if all(r is not gone for gone in left_out)]
    # A reader can follow an agent's key as well as a person's.
    follows = data.draw(st.lists(st.sampled_from(keys), unique=True, max_size=3))
    refused = data.draw(st.lists(st.sampled_from(keys), unique=True, min_size=1, max_size=2))
    evidence_keys = data.draw(st.lists(st.sampled_from([*people, "follows"]), unique=True,
                                       min_size=1, max_size=3))
    veto = data.draw(st.booleans())
    with_a_rule = data.draw(st.sampled_from([True, True, True, False]))

    def policy(listed):
        return _policy(listed, veto) if with_a_rule else None

    def signed_by_a_refused_key(record) -> bool:
        return record["author"] in refused or answerable(record) in refused

    number = next(_WORLDS)
    actual = _installed_after_pull(
        tmp_path / f"refusing{number}", monkeypatch, capsys, records, follows, refused,
        policy(evidence_keys))
    # The world in which the refused keys signed nothing and are on no list.
    never_signed = _installed_after_pull(
        tmp_path / f"absent{number}", monkeypatch, capsys,
        [r for r in records if not signed_by_a_refused_key(r)],
        [k for k in follows if k not in refused], [],
        policy([k for k in evidence_keys if k not in refused]))
    assert actual == never_signed
    assert not any(PREFIX + key[:8] in name for key in refused for name in actual)


def test_the_property_above_is_not_about_empty_homes(tmp_path, monkeypatch, capsys):
    """Reach: with nobody refused the cast installs through each route, and
    refusing a witness changes what is installed."""
    keys, assertions, evidence = _cast()
    everything = assertions + evidence
    by_follow = _installed_after_pull(tmp_path / "a", monkeypatch, capsys, everything,
                                      [keys[0]], [], None)
    assert len(by_follow) == 3  # two of the person's own, one by their agent
    by_policy = _installed_after_pull(tmp_path / "b", monkeypatch, capsys, everything,
                                      [], [], _policy([keys[2]], veto=True))
    assert by_policy and by_policy != by_follow
    without_the_witness = _installed_after_pull(
        tmp_path / "c", monkeypatch, capsys, everything, [], [keys[2]],
        _policy([keys[2]], veto=True))
    assert without_the_witness == []
