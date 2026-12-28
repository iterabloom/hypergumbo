# SPDX-License-Identifier: AGPL-3.0-or-later
"""Evidence and retraction records: buckets, disclosure levels, strict reading."""

from __future__ import annotations

import copy

import pytest
from hypothesis import given, HealthCheck, settings
from hypothesis import strategies as st

from hypergumbo_social import envelope as env
from hypergumbo_social.envelope import (
    KIND_EVIDENCE,
    EnvelopeError,
    assertion_sha256,
    build_envelope,
    mirror_path,
    parse,
    record_id,
    record_sha256,
    serialize,
    sign_record,
    verify_envelope,
)
from hypergumbo_social.evidence import (
    COUNT_KEYS,
    DISCLOSURE,
    bucket,
    describe,
    evidence_body,
    free_text,
    privacy_warnings,
)

from social_helpers import APPLIES, new_identity, summary_overlay

IDENT = new_identity()
PYDANTIC = {"kind": "package", "ecosystem": "pypi", "name": "pydantic", "versions": ">=2"}
SUBJECT = build_envelope(IDENT, "function_summaries", summary_overlay("x.f"),
                         applies_to=[PYDANTIC], parents=["ab" * 32])
COUNTS = {"before": 120, "after": 101, "removed": 19, "added": 0,
          "true_findings_lost": 0, "reviewed": 19, "reviewed_of": 19}
ENVIRONMENT = {"hypergumbo_version": "2.1.0", "catalogue_state": "cd" * 32,
               "command": "dead-code-maybe --strict"}
#: what experiment.catalogue_files gives: two pulled files, one of the user's own
CATALOGUE = [{"family": "frameworks", "tier": "yours", "sha256": "ee" * 32},
             {"family": "frameworks", "tier": "community", "assertion": "aa" * 32},
             {"family": "library_signatures", "tier": "community", "assertion": "bb" * 32}]


def body(level="contextual", **over):
    kwargs = {
        "disclosure": level, "conclusion": "supports", "executed": True, "counts": COUNTS,
        "adjudication": "agent", "adjudication_detail": "every removed candidate read",
        "limitations": "one repository", "environment": ENVIRONMENT,
        "observed": [PYDANTIC, {"kind": "runtime", "language": "python", "versions": "3.12"}],
        "reproduction": "class M(BaseModel): ...",
        "repository": {"url": "u", "commit": "c"}, "catalogue": CATALOGUE}
    kwargs.update(over)
    return evidence_body(SUBJECT, **kwargs)


def record(level="contextual", **over):
    return sign_record(IDENT, KIND_EVIDENCE, body(level, **over), "2026-12-20")


def test_buckets_are_1_2_5_with_zero_exact():
    assert [bucket(n) for n in (0, 1, 2, 3, 5, 6, 19, 102, 10000, 10001)] == [
        [0, 0], [1, 2], [1, 2], [3, 5], [3, 5], [6, 10], [11, 20], [101, 200],
        [5001, 10000], [10001, None]]
    with pytest.raises(ValueError):
        bucket(-1)


@settings(max_examples=80, deadline=None,
          suppress_health_check=[HealthCheck.too_slow])
@given(st.integers(min_value=0, max_value=50_000))
def test_every_count_falls_in_its_bucket(n):
    low, high = bucket(n)
    assert low <= n and (high is None or n <= high)
    assert bucket(low) == [low, high]


@pytest.mark.parametrize("level", sorted(DISCLOSURE))
def test_each_level_carries_exactly_its_fields_and_verifies(level):
    form, has_env, has_observed, has_repro, has_repo = DISCLOSURE[level]
    r = record(level)
    assert parse(serialize(r)) == r
    assert r["subject"] == assertion_sha256(SUBJECT)
    assert r["observations"]["counts_form"] == form
    assert (r["environment"] is not None) == has_env
    assert (r["observed"] is not None) == has_observed
    assert (r["reproduction"] is not None) == has_repro
    assert (r["repository"] is not None) == has_repo
    counts = r["observations"]["counts"]
    if form is None:
        assert counts is None
    elif form == "exact":
        assert counts["removed"] == [19, 19]
    else:
        assert counts["removed"] == [11, 20] and counts["true_findings_lost"] == [0, 0]
    assert mirror_path(r) == f"evidence/{r['subject']}/{record_sha256(r)}.json"
    assert record_id(r) == record_sha256(r)


def test_contextual_keeps_only_conditions_the_assertion_names():
    assert record("contextual")["observed"] == [PYDANTIC]
    assert len(record("sanitized")["observed"]) == 2
    assert record("contextual", observed=None)["observed"] == []


def test_counts_must_name_every_key_when_the_level_carries_them():
    with pytest.raises(EnvelopeError, match="exactly"):
        body("quantitative", counts={"before": 1})
    with pytest.raises(EnvelopeError, match="exactly"):
        body("full", counts=None)
    assert body("minimal", counts=None)["observations"]["counts"] is None
    with pytest.raises(EnvelopeError, match="disclosure"):
        body("secret")


def test_free_text_lists_what_a_person_wrote():
    labels = [label for label, _ in free_text(body("full"))]
    assert labels == ["limitations", "adjudication detail", "environment.catalogue_state",
                      "environment.command", "environment.hypergumbo_version",
                      "repository.commit", "repository.url"]
    assert ("the reproduction", "class M(BaseModel): ...") in free_text(body("sanitized"))
    assert [label for label, _ in free_text(body("minimal"))] == [
        "limitations", "adjudication detail"]


def test_describe_shows_observations_and_the_reading_never_a_score():
    line = describe(record("contextual"))
    assert "removed 11-20, added 0, true findings lost 0 (11-20 of 11-20 reviewed, agent)" in line
    assert "their reading: supports" in line and "disclosure contextual" in line
    assert "removed 19" in describe(record("full"))
    assert "not run" in describe(record("quantitative", executed=False))
    assert "removed" not in describe(record("minimal"))


def test_a_bucket_with_no_top_reads_as_more_than():
    from hypergumbo_social.evidence import _count

    assert _count([10001, None]) == "more than 10000"


@pytest.mark.parametrize("text,label", [
    ("contact me at a.b@example.org", "an email address"),
    ("see https://example.org/x", "a URL"),
    ("ran in /home/alice/work", "a home directory"),
    ("ran in ~/work", "a home directory"),
    ("built from /srv/build/x", "an absolute path"),
    (r"built from C:\build\x", "an absolute path"),
])
def test_privacy_warnings_name_the_match(text, label):
    found = privacy_warnings(text)
    assert any(line.startswith(label) for line in found)


def test_one_match_is_named_once():
    assert privacy_warnings("ran in /home/alice/work") == ["a home directory: '/home/alice/work'"]


def test_plain_prose_gets_no_privacy_warning():
    assert privacy_warnings("one repository, pydantic 2, no tests run") == []


def _mutated(change):
    r = copy.deepcopy(record("full"))
    change(r)
    r["sig"] = IDENT.sign(env.signed_bytes(r))
    return r


@pytest.mark.parametrize("change,message", [
    (lambda r: r.update(subject="x"), "subject"),
    (lambda r: r.update(evidence_v=2), "evidence_v"),
    (lambda r: r.update(evidence_v=True), "evidence_v"),
    (lambda r: r.update(method="vibes"), "method"),
    (lambda r: r.update(conclusion="great"), "conclusion"),
    (lambda r: r.update(disclosure="secret"), "disclosure"),
    (lambda r: r.update(observations=[]), "observations"),
    (lambda r: r["observations"].update(executed="yes"), "executed"),
    (lambda r: r["observations"].update(counts_form="bucketed-125"), "counts_form"),
    (lambda r: r["observations"]["counts"].update(removed=[19, 20]), "count removed"),
    (lambda r: r["observations"]["counts"].update(removed=[True, True]), "count removed"),
    (lambda r: r["observations"]["counts"].pop("added"), "counts must give"),
    (lambda r: r["observations"].update(adjudication={"method": "oracle", "detail": ""}),
     "adjudication"),
    (lambda r: r["observations"]["adjudication"].update(detail="x" * 201), "detail"),
    (lambda r: r["observations"].update(limitations="x" * 501), "limitations"),
    (lambda r: r.update(environment=None), "environment must give"),
    (lambda r: r["environment"].update(catalogue_state="x"), "environment must give"),
    (lambda r: r["environment"].update(command=""), "environment.command"),
    (lambda r: r.update(observed=[{"kind": "nope"}]), "observed"),
    (lambda r: r.update(reproduction="x"), "carries no reproduction"),
    (lambda r: r.update(repository={"url": "u"}), "repository must give"),
    (lambda r: r["repository"].update(commit=""), "repository.commit"),
])
def test_malformed_evidence_is_refused_by_name(change, message):
    with pytest.raises(EnvelopeError, match=message):
        verify_envelope(_mutated(change))


@pytest.mark.parametrize("level,change,message", [
    ("minimal", lambda r: r["observations"].update(counts={}), "carries no counts"),
    ("quantitative", lambda r: r["observations"]["counts"].update(removed=[19, 19]),
     "count removed"),
    ("minimal", lambda r: r.update(environment=dict(ENVIRONMENT)), "no environment"),
    ("minimal", lambda r: r.update(observed=[]), "no observed"),
    ("sanitized", lambda r: r.update(reproduction=""), "reproduction"),
    ("sanitized", lambda r: r.update(repository={"url": "u", "commit": "c"}),
     "no repository"),
])
def test_each_level_refuses_what_it_does_not_carry(level, change, message):
    r = copy.deepcopy(record(level))
    change(r)
    r["sig"] = IDENT.sign(env.signed_bytes(r))
    with pytest.raises(EnvelopeError, match=message):
        verify_envelope(r)


def test_an_evidence_record_with_a_wrong_field_set_is_refused():
    r = record()
    r.pop("observed")
    with pytest.raises(EnvelopeError, match="missing"):
        verify_envelope(r)


def _retraction(**over):
    fields = {"withdrawn": [assertion_sha256(SUBJECT)], "replaced_by": [], "reason": "wrong"}
    fields.update(over)
    return sign_record(IDENT, env.KIND_RETRACTION, fields, "2026-12-20")


def test_a_retraction_is_defined_and_verifies():
    r = _retraction()
    assert parse(serialize(r)) == r
    assert mirror_path(r) == f"retractions/{r['author']}/{record_sha256(r)}.json"


@pytest.mark.parametrize("over,message", [
    ({"withdrawn": []}, "withdrawn"),
    ({"replaced_by": ["x"]}, "replaced_by"),
    ({"reason": "it broke"}, "reason"),
    ({"reason": ["wrong"]}, "reason"),
    ({"reason": 5}, "reason"),
])
def test_malformed_retractions_are_refused(over, message):
    with pytest.raises(EnvelopeError, match=message):
        _retraction(**over)


@pytest.mark.parametrize("reason", ["", "wrong", "replaced"])
def test_a_retractions_reason_is_a_word_of_a_closed_list(reason):
    assert _retraction(reason=reason)["reason"] == reason


def test_an_unknown_kind_is_refused():
    r = record()
    r["kind"] = "rating"
    with pytest.raises(EnvelopeError, match="unsupported envelope kind"):
        verify_envelope(r)


def test_the_same_rows_for_two_domains_are_two_assertions():
    other = build_envelope(IDENT, "function_summaries", summary_overlay("x.f"),
                           applies_to=APPLIES, parents=["ab" * 32])
    assert other["payload_sha256"] == SUBJECT["payload_sha256"]
    assert assertion_sha256(other) != assertion_sha256(SUBJECT)
    assert mirror_path(other) != mirror_path(SUBJECT)


def test_count_keys_are_the_ones_the_adr_names():
    assert set(COUNT_KEYS) == {"before", "after", "removed", "added", "true_findings_lost",
                               "reviewed", "reviewed_of"}
