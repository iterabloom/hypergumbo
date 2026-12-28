# SPDX-License-Identifier: AGPL-3.0-or-later
"""Beside a key's new work, what else that key has on record with this reader.

Owner ruling, 2026-12-24: who did what is remembered and may be acted on, and
there is NO number per key. ``pull`` and ``suggest`` list the acts (an
assertion its author withdrew; an assertion one of the reader's evidence keys
contradicted) and never count, sum or rank them.
"""

from __future__ import annotations

import re

import pytest

from hypergumbo_social import cli
from hypergumbo_social.envelope import assertion_sha256, build_envelope, record_sha256
from hypergumbo_social.evidence import evidence_body
from hypergumbo_social.paths import policy_path
from hypergumbo_social.publish import prepare_evidence, write_to_dir
from hypergumbo_social.roles import delegate

from social_helpers import (
    APPLIES,
    clean_scan,
    new_identity,
    retraction,
    summary_overlay,
)


def _assertion(ident, fn, **signing):
    return build_envelope(ident, "function_summaries", summary_overlay(fn),
                          applies_to=list(APPLIES), parents=["ab" * 32], **signing)


def _evidence(subject, ident, conclusion="supports", lost=0):
    body = evidence_body(
        subject, disclosure="full", conclusion=conclusion, executed=True,
        counts={"before": 120, "after": 101, "removed": 19, "added": 0,
                "true_findings_lost": lost, "reviewed": 19, "reviewed_of": 19},
        adjudication="human", adjudication_detail="read", limitations="",
        environment={"hypergumbo_version": "1", "catalogue_state": "cd" * 32,
                     "command": "dead-code-maybe"},
        observed=list(APPLIES), reproduction=None, repository={"url": "u", "commit": "c"},
        catalogue=[])
    return prepare_evidence(ident, body, scan=clean_scan)


def _trust_evidence_of(*keys):
    policy_path().parent.mkdir(parents=True, exist_ok=True)
    listed = ", ".join(f'"{k.public_key_hex}"' for k in keys)
    policy_path().write_text(f"evidence_keys = [{listed}]\n")


@pytest.fixture
def pulled(xdg, capsys, tmp_path):
    made = iter(range(100))

    def go(*records):
        root = tmp_path / f"mirror{next(made)}"
        root.mkdir()
        for record in records:
            write_to_dir(record, root)
        assert cli.main(["pull", "--from-dir", str(root)]) == 0
        return capsys.readouterr().out
    return go


def _lines(out):
    """The on-record block of a pull's output: its heading and its lines."""
    return [line for line in out.splitlines()
            if line.startswith(("on record for", "  "))]


def test_new_work_by_a_key_with_nothing_on_record_adds_no_line(pulled):
    author = new_identity()
    assert cli.main(["follow", author.public_key_hex]) == 0
    out = pulled(_assertion(author, "zz.one"))
    assert "1 installed" in out and _lines(out) == []


def test_a_withdrawn_assertion_is_listed_beside_the_authors_new_work(pulled):
    author = new_identity()
    old, new = _assertion(author, "zz.old"), _assertion(author, "zz.new")
    assert cli.main(["follow", author.public_key_hex]) == 0
    first = pulled(old, retraction(author, assertion_sha256(old)))
    assert _lines(first) == [], "there is no new work for it to stand beside"
    out = pulled(new)
    key8, sha8 = author.public_key_hex[:8], assertion_sha256(old)[:8]
    assert _lines(out) == [
        f"on record for {key8}, who answers for new work above:",
        f"  {key8}/{sha8} (function_summaries): withdrawn by its author"]
    # No new work, no block: the next pull installs nothing and says nothing.
    assert _lines(pulled()) == []


def test_a_contradiction_counts_only_from_an_evidence_key(pulled):
    author, witness, stranger = new_identity(), new_identity(), new_identity()
    old = _assertion(author, "zz.old")
    against = _evidence(old, witness, conclusion="contradicts")
    lost = _evidence(old, witness, lost=1)
    noise = _evidence(old, stranger, conclusion="contradicts")
    praise = _evidence(old, witness)
    assert cli.main(["follow", author.public_key_hex]) == 0
    pulled(old, against, lost, noise, praise)
    # The reader has named no evidence key: nobody's word is on record.
    assert _lines(pulled(_assertion(author, "zz.new"))) == []
    _trust_evidence_of(witness)
    out = pulled(_assertion(author, "zz.newer"))
    key8, sha8 = author.public_key_hex[:8], assertion_sha256(old)[:8]
    who = witness.public_key_hex[:8]
    assert sorted(_lines(out)[1:]) == sorted(
        f"  {key8}/{sha8} (function_summaries): contradicted by evidence "
        f"{record_sha256(record)[:8]} by {who}" for record in (against, lost))
    assert stranger.public_key_hex[:8] not in "".join(_lines(out))


def test_an_agents_acts_are_on_its_persons_record(pulled):
    person = new_identity()
    agent = new_identity()
    signing = {"role": "agent",
               "delegation": [delegate(person, "person", agent.public_key_hex)]}
    by_agent = _assertion(agent, "zz.agent", **signing)
    assert cli.main(["follow", person.public_key_hex]) == 0
    pulled(by_agent, retraction(agent, assertion_sha256(by_agent), **signing))
    out = pulled(_assertion(person, "zz.person"))
    assert _lines(out)[0] == (
        f"on record for {person.public_key_hex[:8]}, who answers for new work above:")
    assert "withdrawn by its author" in _lines(out)[1]
    assert f"{agent.public_key_hex[:8]} for {person.public_key_hex[:8]}" in _lines(out)[1]


def test_another_persons_record_is_not_shown(pulled):
    one, two = new_identity(), new_identity()
    old = _assertion(one, "zz.old")
    for ident in (one, two):
        assert cli.main(["follow", ident.public_key_hex]) == 0
    pulled(old, retraction(one, assertion_sha256(old)))
    assert _lines(pulled(_assertion(two, "zz.new"))) == []
    # Control: new work by the one who withdrew does show it.
    assert len(_lines(pulled(_assertion(one, "zz.newer")))) == 2


def test_no_number_per_key(pulled):
    """Three acts are three lines; no line of the block counts them."""
    author = new_identity()
    olds = [_assertion(author, f"zz.old{i}") for i in range(3)]
    assert cli.main(["follow", author.public_key_hex]) == 0
    pulled(*olds, *(retraction(author, assertion_sha256(o)) for o in olds))
    block = _lines(pulled(_assertion(author, "zz.new")))
    assert len(block) == 4
    for line in block:
        rest = line.replace(author.public_key_hex[:8], "")
        for old in olds:
            rest = rest.replace(assertion_sha256(old)[:8], "")
        assert not re.search(r"\d", rest), line


def test_suggest_shows_the_record_under_each_suggestion(pulled, tmp_path, capsys, monkeypatch):
    from hypergumbo_social import experiment

    author = new_identity()
    old, new = _assertion(author, "zz.old"), _assertion(author, "zz.new")
    pulled(old, new, retraction(author, assertion_sha256(old)))
    monkeypatch.setattr(experiment, "repo_facts", lambda repo: ({}, {"python"}))
    repo = tmp_path / "repo"
    repo.mkdir()
    assert cli.main(["suggest", str(repo)]) == 0
    out = capsys.readouterr().out
    key8 = author.public_key_hex[:8]
    assert assertion_sha256(new)[:16] in out, "reach: the new assertion is suggested"
    assert (f"    on record for {key8}: {key8}/{assertion_sha256(old)[:8]} "
            "(function_summaries): withdrawn by its author") in out
