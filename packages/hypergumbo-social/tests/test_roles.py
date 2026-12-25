# SPDX-License-Identifier: AGPL-3.0-or-later
"""Person and agent keys: delegations, chains, and what readers do with them."""

from __future__ import annotations

import copy
import json

import pytest

from hypergumbo_social import cli, roles
from hypergumbo_social.envelope import EnvelopeError, build_envelope, parse, serialize
from hypergumbo_social.identity import create_identity
from hypergumbo_social.paths import catalogue_home, delegation_path, identity_path, role_path
from hypergumbo_social.policy import Policy, Rule, passes
from hypergumbo_social.publish import write_to_dir
from hypergumbo_social.pull import PullReport, collect, install, is_followed
from hypergumbo_social.roles import (
    DelegationError,
    Signer,
    answerable,
    check_chain,
    delegate,
    load_signer,
    signed_by,
)

from social_helpers import APPLIES, clean_scan, new_identity, summary_overlay

DAY = "2026-12-20"


def _agent_record(agent, chain, fn="zz.f", day=DAY):
    return build_envelope(agent, "function_summaries", summary_overlay(fn), applies_to=APPLIES,
                          parents=["ab" * 32], created_day=day, role="agent", delegation=chain)


def test_an_agent_record_carries_its_chain_and_answers_to_a_person():
    person, agent = new_identity(), new_identity()
    chain = [delegate(person, "person", agent.public_key_hex, created_day="2026-12-01")]
    record = _agent_record(agent, chain)
    assert parse(serialize(record)) == record
    assert answerable(record) == person.public_key_hex
    assert signed_by(record) == f"{agent.public_key_hex[:8]} for {person.public_key_hex[:8]}"


def test_a_sub_delegation_chain_ends_at_the_person():
    person, lead, worker = new_identity(), new_identity(), new_identity()
    top = delegate(person, "person", lead.public_key_hex, created_day="2026-12-01")
    sub = delegate(lead, "agent", worker.public_key_hex, created_day="2026-12-02")
    assert check_chain(worker.public_key_hex, [sub, top], DAY) == person.public_key_hex
    record = _agent_record(worker, [sub, top])
    assert answerable(parse(serialize(record))) == person.public_key_hex


def _tampered(statement, **change):
    s = copy.deepcopy(statement)
    s.update(change)
    return s


@pytest.mark.parametrize("make,message", [
    (lambda p, a, top: [], "1 to 4"),
    (lambda p, a, top: "x", "1 to 4"),
    (lambda p, a, top: [top] * 5, "1 to 4"),
    (lambda p, a, top: [{"v": 1}], "wrong fields"),
    (lambda p, a, top: [_tampered(top, v=2)], "version or kind"),
    (lambda p, a, top: [_tampered(top, kind="vouch")], "version or kind"),
    (lambda p, a, top: [_tampered(top, sig_alg="rsa")], "signature algorithm"),
    (lambda p, a, top: [_tampered(top, principal_role="boss")], "principal_role"),
    (lambda p, a, top: [_tampered(top, agent="x")], "agent is not a public key"),
    (lambda p, a, top: [_tampered(top, created_day="soon")], "created_day"),
    (lambda p, a, top: [_tampered(top, expires_day="2026-13-40")], "expires_day"),
    (lambda p, a, top: [_tampered(top, expires_day="2026-11-01")], "1 to 1095 days"),
    (lambda p, a, top: [_tampered(top, attestation_sha256="0" * 64)], "attestation"),
    (lambda p, a, top: [_tampered(top, sig="00" * 64)], "does not verify"),
    (lambda p, a, top: [delegate(p, "person", new_identity().public_key_hex,
                                 created_day="2026-12-01")], "do not link"),
    (lambda p, a, top: [delegate(p, "agent", a.public_key_hex, created_day="2026-12-01")],
     "only the last"),
    (lambda p, a, top: [delegate(p, "person", a.public_key_hex, created_day="2027-01-01")],
     "not in force"),
    (lambda p, a, top: [delegate(p, "person", a.public_key_hex, created_day="2026-12-01",
                                 days=5)], "not in force"),
])
def test_broken_chains_are_refused_by_name(make, message):
    person, agent = new_identity(), new_identity()
    top = delegate(person, "person", agent.public_key_hex, created_day="2026-12-01")
    chain = make(person, agent, top)
    with pytest.raises(DelegationError, match=message):
        check_chain(agent.public_key_hex, chain, DAY)
    if isinstance(chain, list):  # the builder itself only takes a list
        with pytest.raises(EnvelopeError, match="delegation"):
            _agent_record(agent, chain)


def test_a_loop_in_the_chain_is_refused():
    a, b = new_identity(), new_identity()
    ab = delegate(b, "agent", a.public_key_hex, created_day="2026-12-01")
    ba = delegate(a, "person", b.public_key_hex, created_day="2026-12-01")
    with pytest.raises(DelegationError, match="twice"):
        check_chain(a.public_key_hex, [ab, ba], DAY)


@pytest.mark.parametrize("kwargs,message", [
    ({"principal_role": "boss"}, "principal_role"),
    ({"agent_key": "nothex"}, "another 64-hex"),
    ({"days": 0}, "1 to 1095"),
])
def test_delegate_refuses_bad_input(kwargs, message):
    person = new_identity()
    args = {"principal_role": "person", "agent_key": new_identity().public_key_hex}
    args.update(kwargs)
    with pytest.raises(DelegationError, match=message):
        delegate(person, args["principal_role"], args["agent_key"],
                 days=kwargs.get("days", 365))


def test_a_person_cannot_delegate_to_itself():
    person = new_identity()
    with pytest.raises(DelegationError, match="another"):
        delegate(person, "person", person.public_key_hex)


def test_signer_files(xdg):
    ident = create_identity(identity_path())
    assert load_signer(ident, role_path(), delegation_path()).role == "person"
    role_path().write_text("boss\n")
    with pytest.raises(DelegationError, match="person or agent"):
        load_signer(ident, role_path(), delegation_path())
    role_path().write_text("agent\n")
    delegation_path().write_text("{not json")
    with pytest.raises(DelegationError, match="not JSON"):
        load_signer(ident, role_path(), delegation_path())
    delegation_path().write_text("{}")
    with pytest.raises(DelegationError, match="list"):
        load_signer(ident, role_path(), delegation_path())
    with pytest.raises(DelegationError, match="no delegation"):
        Signer(ident, "agent").require_chain()


# -- readers --------------------------------------------------------------------

def test_following_the_person_installs_what_their_agent_signs(xdg):
    person, agent, stranger = new_identity(), new_identity(), new_identity()
    record = _agent_record(agent, [delegate(person, "person", agent.public_key_hex,
                                            created_day="2026-12-01")])
    assert is_followed(record, {person.public_key_hex})
    assert is_followed(record, {agent.public_key_hex})
    assert not is_followed(record, {stranger.public_key_hex})
    write_to_dir(record, xdg.parent / "m")
    found = collect(xdg.parent / "m", PullReport())
    report = install(found, {person.public_key_hex}, catalogue_home(), PullReport())
    assert len(report.installed) == 1
    assert report.present[0][0].startswith(signed_by(record))
    again = install(found, {person.public_key_hex}, catalogue_home(), PullReport())
    assert again.removed == [] and again.unchanged == 1


def test_a_persons_agent_is_not_another_author_for_the_policy():
    from hypergumbo_social.evidence import evidence_body
    from hypergumbo_social.publish import prepare_evidence

    person, agent, witness = new_identity(), new_identity(), new_identity()
    chain = [delegate(person, "person", agent.public_key_hex)]
    subject = build_envelope(person, "function_summaries", summary_overlay("zz.p"),
                             applies_to=APPLIES, parents=["ab" * 32])
    counts = dict.fromkeys(("before", "after", "added", "true_findings_lost"), 0)
    counts.update(removed=3, reviewed=3, reviewed_of=3)
    body = evidence_body(subject, disclosure="full", conclusion="supports", executed=True,
                         counts=counts, adjudication="agent", adjudication_detail="d",
                         environment={"hypergumbo_version": "1", "catalogue_state": "cd" * 32,
                                      "command": "c"},
                         repository={"url": "u", "commit": "c"}, catalogue=[])
    own = prepare_evidence(agent, body, scan=clean_scan, role="agent", delegation=chain)
    other = prepare_evidence(witness, body, scan=clean_scan)
    assert not passes(Rule(), own, subject)
    assert passes(Rule(), other, subject)
    policy = Policy(evidence_keys=frozenset({person.public_key_hex}))
    assert policy.counts_evidence_from(own, set())


# -- the commands -----------------------------------------------------------------

def run(capsys, *argv, ask=lambda p: "n"):
    code = cli.main(list(argv), ask=ask)
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def two_homes(tmp_path, monkeypatch):
    """Switch between a person's home and an agent's home."""
    monkeypatch.setattr("hypergumbo_social.secret_scan.gitleaks_scan", clean_scan)

    def use(name):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / name / "config"))
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / name / "cache"))
    return use


def test_init_delegate_accept_publish(two_homes, tmp_path, capsys):
    two_homes("person")
    run(capsys, "init")
    person_key = run(capsys, "whoami")[1].splitlines()[0]
    assert "role: person" in run(capsys, "whoami")[1]

    two_homes("agent")
    code, out, _ = run(capsys, "init", "--agent")
    assert code == 0 and "(agent key)" in out and "social delegate" in out
    agent_key = run(capsys, "whoami")[1].splitlines()[0]
    assert "with no delegation yet" in run(capsys, "whoami")[1]
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.agent"))
    publish = ("publish", str(src), "--family", "function_summaries",
               "--applies-to", "convention:python", "--to-dir", str(tmp_path / "m"), "--yes")
    code, _, err = run(capsys, *publish)
    assert code == 2 and "agent key with no delegation" in err
    code, _, err = run(capsys, "delegate", person_key)
    assert code == 2 and "no delegation" in err

    two_homes("person")
    code, out, _ = run(capsys, "delegate", agent_key, "--days", "30")
    assert code == 0 and json.loads(out)[0]["agent"] == agent_key
    grant = tmp_path / "grant.json"
    assert run(capsys, "delegate", agent_key, "--out", str(grant))[0] == 0
    code, _, err = run(capsys, "accept-delegation", str(grant))
    assert code == 2 and "only an agent key" in err

    two_homes("agent")
    bad = tmp_path / "bad.json"
    bad.write_text("[]")
    assert run(capsys, "accept-delegation", str(bad))[0] == 2
    code, out, _ = run(capsys, "accept-delegation", str(grant))
    assert code == 0 and person_key in out
    assert f"role: agent for {person_key}" in run(capsys, "whoami")[1]
    code, out, _ = run(capsys, *publish)
    assert code == 0 and f"as an agent acting for the person {person_key}" in out
    (path,) = (tmp_path / "m" / "feeds").rglob("*.json")
    record = parse(path.read_bytes())
    assert record["role"] == "agent" and answerable(record) == person_key

    # The agent can delegate onward; the sub-agent's records still end at the person.
    two_homes("worker")
    run(capsys, "init", "--agent")
    worker_key = run(capsys, "whoami")[1].splitlines()[0]
    two_homes("agent")
    sub = tmp_path / "sub.json"
    assert run(capsys, "delegate", worker_key, "--out", str(sub))[0] == 0
    two_homes("worker")
    code, out, _ = run(capsys, "accept-delegation", str(sub))
    assert code == 0 and person_key in out

    # A reader who follows the person installs the agent's overlay.
    two_homes("reader")
    run(capsys, "follow", person_key)
    code, out, _ = run(capsys, "pull", "--from-dir", str(tmp_path / "m"))
    assert code == 0 and "1 installed" in out


def test_roles_module_is_listed_in_the_hygiene_import(two_homes):
    assert roles.MAX_CHAIN == 4 and roles.SIG_ALGS == ("ed25519",)
