# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rollout step 1 end to end: the secret scan, relays and pull with evidence."""

from __future__ import annotations

import pytest

from hypergumbo_social.envelope import assertion_sha256, mirror_path, serialize
from hypergumbo_social.evidence import evidence_body
from hypergumbo_social.paths import catalogue_home, store_dir
from hypergumbo_social.publish import PublishError, prepare, prepare_evidence, write_to_dir
from hypergumbo_social.pull import (
    PullReport,
    collect,
    collect_evidence,
    evidence_by_subject,
    install,
    keep,
    merge,
)
from hypergumbo_social.relay.server import RelayStore
from hypergumbo_social.secret_scan import SecretScanError, check

from social_helpers import APPLIES, clean_scan, new_identity, retraction, summary_overlay

DAY = 86400.0


class Clock:
    t = 1_800_000_000.0

    def __call__(self):
        return self.t


def _assertion(tmp_path, ident, fn="zz.f"):
    src = tmp_path / f"{fn}.yaml"
    src.write_text(summary_overlay(fn))
    return prepare(ident, "function_summaries", src, applies_to=APPLIES,
                   scan=clean_scan)


def _body(subject, level="quantitative", limitations="one repository", **over):
    kwargs = {"disclosure": level, "conclusion": "supports", "executed": True,
              "counts": {"before": 9, "after": 7, "removed": 2, "added": 0,
                         "true_findings_lost": 0, "reviewed": 2, "reviewed_of": 2},
              "adjudication": "human", "adjudication_detail": "read both",
              "limitations": limitations}
    kwargs.update(over)
    return evidence_body(subject, **kwargs)


def _evidence(subject, ident, **over):
    return prepare_evidence(ident, _body(subject, **over), scan=clean_scan)


# -- the secret scan -----------------------------------------------------------

def test_check_maps_each_finding_to_its_piece_and_line():
    pieces = [("the overlay", "a: 1\nb: 2\n"), ("applies_to", "x"), ("empty", "")]

    def scan(text):
        assert text == "a: 1\nb: 2\nx"
        return [("generic-api-key", "Generic API Key", 2), ("aws", "AWS", 3),
                ("odd", "Odd", 9)]

    with pytest.raises(SecretScanError) as err:
        check(pieces, scan)
    text = str(err.value)
    assert "generic-api-key (Generic API Key) at line 2 of the overlay" in text
    assert "aws (AWS) at line 1 of applies_to" in text
    assert "odd (Odd) at line 9;" not in text and "at line 9" in text
    assert "Nothing was signed or sent" in text


def test_check_refuses_when_no_scan_happened_and_passes_a_clean_one():
    with pytest.raises(SecretScanError, match="install-gitleaks"):
        check([("x", "y")], lambda text: None)
    check([("x", "y")], clean_scan)
    check([("x", "")], lambda text: pytest.fail("nothing to scan"))


def test_publish_refuses_before_signing_on_a_finding(tmp_path):
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.key"))
    seen = []

    def scan(text):
        seen.append(text)
        return [("generic-api-key", "Generic API Key", 3)]

    with pytest.raises(PublishError, match="line 3 of the overlay"):
        prepare(new_identity(), "function_summaries", src, applies_to=APPLIES, scan=scan)
    assert '"convention"' in seen[0] and "zz.key" in seen[0]
    unscanned = prepare(new_identity(), "function_summaries", src, applies_to=APPLIES, scan=None)
    assert unscanned["applies_to"] == APPLIES


def test_evidence_text_is_scanned_and_capped(tmp_path, monkeypatch):
    subject = _assertion(tmp_path, new_identity())
    with pytest.raises(PublishError, match="line 1 of limitations"):
        prepare_evidence(new_identity(), _body(subject, limitations="token"),
                         scan=lambda text: [("r", "R", 1)])
    with pytest.raises(PublishError, match="conclusion"):
        prepare_evidence(new_identity(), _body(subject, conclusion="great"), scan=None)
    monkeypatch.setattr("hypergumbo_social.publish.MAX_EVIDENCE_BYTES", 10)
    with pytest.raises(PublishError, match="at most 10"):
        _evidence(subject, new_identity())


# -- relays -------------------------------------------------------------------

@pytest.fixture
def relay(tmp_path):
    return RelayStore(tmp_path / "relay", clock=Clock(), log=lambda _: None,
                      evidence_daily_cap=3, evidence_subject_cap=2)


def test_relay_stores_evidence_at_its_path_and_commits_it(relay, tmp_path):
    subject = _assertion(tmp_path, new_identity())
    record = _evidence(subject, new_identity())
    assert relay.accept(serialize(subject)) == (202, "accepted")
    assert relay.accept(serialize(record)) == (202, "accepted")
    assert relay.accept(serialize(record)) == (200, "duplicate")
    assert (relay.repo / mirror_path(record)).is_file()
    assert relay.flush() == 2


def test_evidence_alone_is_committed_too(relay, tmp_path):
    record = _evidence(_assertion(tmp_path, new_identity()), new_identity())
    relay.accept(serialize(record))
    assert relay.flush() == 1


def test_evidence_has_its_own_caps_and_size_limit(relay, tmp_path):
    ident = new_identity()
    a, b = (_assertion(tmp_path, new_identity(), fn) for fn in ("zz.a", "zz.b"))
    assert relay.accept(serialize(_evidence(a, ident, conclusion="supports")))[0] == 202
    assert relay.accept(serialize(_evidence(a, ident, conclusion="boundary")))[0] == 202
    status, why = relay.accept(serialize(_evidence(a, ident, conclusion="inconclusive")))
    assert status == 429 and "about one assertion" in why
    assert relay.accept(serialize(_evidence(b, ident, conclusion="supports")))[0] == 202
    status, why = relay.accept(serialize(_evidence(b, ident, conclusion="boundary")))
    assert status == 429 and "3 evidence records" in why
    # The evidence budget is not the assertion budget.
    assert relay.accept(serialize(_assertion(tmp_path, ident, "zz.c")))[0] == 202
    relay._clock.t += DAY
    assert relay.accept(serialize(_evidence(b, ident, conclusion="boundary")))[0] == 202
    small = RelayStore(tmp_path / "small", log=lambda _: None, evidence_max_bytes=100)
    status, why = small.accept(serialize(_evidence(a, ident)))
    assert status == 413 and "evidence record" in why


def test_relay_stores_retractions_at_their_path_and_commits_them(relay):
    record = retraction(new_identity(), "ab" * 32)
    assert relay.accept(serialize(record)) == (202, "accepted")
    assert relay.accept(serialize(record)) == (200, "duplicate")
    assert (relay.repo / mirror_path(record)).is_file()
    assert relay.flush() == 1


def test_a_retraction_counts_against_the_assertion_cap(tmp_path):
    """ADR-0069 answer 3: retractions count against the relay's cap."""
    store = RelayStore(tmp_path / "relay", clock=Clock(), log=lambda _: None, daily_cap=2)
    ident = new_identity()
    assert store.accept(serialize(_assertion(tmp_path, ident)))[0] == 202
    assert store.accept(serialize(retraction(ident, "ab" * 32)))[0] == 202
    late = serialize(retraction(ident, "cd" * 32))
    status, why = store.accept(late)
    assert status == 429 and "2 assertions and retractions" in why
    # The evidence budget is separate, and so is another author's.
    assert store.accept(serialize(_evidence(_assertion(tmp_path, ident), ident)))[0] == 202
    assert store.accept(serialize(retraction(new_identity(), "cd" * 32)))[0] == 202
    store._clock.t += DAY
    assert store.accept(late) == (202, "accepted")


def test_a_retraction_larger_than_any_real_one_is_refused(relay):
    """Padding is legal JSON, so only the size check can refuse this one."""
    data = serialize(retraction(new_identity(), "ab" * 32))
    status, why = relay.accept(data + b" " * (8 * 1024))
    assert status == 413 and "retraction" in why
    assert relay.accept(data + b" ")[0] == 202


# -- pull -------------------------------------------------------------------------

def test_pull_collects_evidence_groups_it_and_keeps_a_store(xdg, tmp_path):
    author, witness = new_identity(), new_identity()
    subject = _assertion(tmp_path, author)
    records = [_evidence(subject, witness, conclusion=c) for c in ("supports", "boundary")]
    for m in ("m1", "m2"):
        write_to_dir(subject, tmp_path / m)
        for r in records:
            write_to_dir(r, tmp_path / m)
    # A misplaced record and a record of the wrong kind are rejected.
    wrong = tmp_path / "m1" / "evidence" / ("0" * 64) / "x.json"
    wrong.parent.mkdir(parents=True)
    wrong.write_bytes(serialize(records[0]))
    stray = tmp_path / "m1" / "evidence" / "f" / "y.json"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(serialize(subject))

    report = PullReport()
    roots = [tmp_path / "m1", tmp_path / "m2"]
    assertions = merge(collect(r, report) for r in roots)
    evidence = merge(collect_evidence(r, report) for r in roots)
    assert len(evidence) == 2 and len(report.rejected) == 2
    grouped = evidence_by_subject(evidence)
    assert list(grouped) == [assertion_sha256(subject)]
    assert sorted(e["conclusion"] for e in grouped[assertion_sha256(subject)]) == [
        "boundary", "supports"]
    assert keep(store_dir(), assertions, evidence) == 3
    assert keep(store_dir(), assertions, evidence) == 0
    assert (store_dir() / mirror_path(records[0])).is_file()

    install(assertions, {author.public_key_hex}, catalogue_home(), report)
    assert report.present == [(f"{author.public_key_hex[:8]}/"
                               f"{assertion_sha256(subject)[:8]} (function_summaries)",
                               assertion_sha256(subject))]
    again = install(assertions, {author.public_key_hex}, catalogue_home(), PullReport())
    assert again.unchanged == 1 and len(again.present) == 1


def test_an_oversized_evidence_file_is_skipped_unread(xdg, tmp_path):
    record = _evidence(_assertion(tmp_path, new_identity()), new_identity())
    path, _ = write_to_dir(record, tmp_path / "m")
    path.write_bytes(b" " * (8 * 1024 + 1))
    report = PullReport()
    assert collect_evidence(tmp_path / "m", report) == {}
    assert "larger than" in report.rejected[0]
    assert collect_evidence(tmp_path / "nothing", report) == {}
