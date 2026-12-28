# SPDX-License-Identifier: AGPL-3.0-or-later
"""Property tests for the v1 envelope: no golden files, only invariants."""

from __future__ import annotations

import json

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from hypergumbo_social import envelope as env
from hypergumbo_social.envelope import (
    EnvelopeError,
    build_envelope,
    mirror_path,
    parse,
    payload_sha256,
    serialize,
    verify_envelope,
)
from hypergumbo_social.identity import Identity
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_IDENT = Identity(Ed25519PrivateKey.generate())
_OTHER = Identity(Ed25519PrivateKey.generate())
_PROPS = settings(max_examples=40, deadline=None,
                  suppress_health_check=[HealthCheck.too_slow])


_PARENT = "ab" * 32
APPLIES = [{"kind": "convention", "language": "python"}]


def _make(payload="a: 1\n", family="frameworks", ident=_IDENT, parents=(_PARENT,),
          applies_to=APPLIES):
    return build_envelope(ident, family, payload, applies_to=applies_to,
                          parents=parents, created_day="2026-12-04")


@_PROPS
@given(st.text())
def test_sign_verify_round_trips_and_hash_matches(payload):
    e = _make(payload)
    assert verify_envelope(e) is e
    assert e["payload_sha256"] == payload_sha256(payload)
    assert parse(serialize(e)) == e


@_PROPS
@given(st.text())
def test_reserialization_is_byte_stable(payload):
    data = serialize(_make(payload))
    assert serialize(parse(data)) == data


_MUTATIONS = {
    "v": 2, "kind": "other", "family": "taint_sinks", "author": _OTHER.public_key_hex,
    "created_day": "2026-12-05", "license": "CC0-1.0", "role": "agent",
    "delegation": [{"x": 1}], "sig_alg": "ed448",
    "parents": ["cd" * 32], "attestation_sha256": "0" * 64,
    "payload_sha256": "0" * 64, "payload": "b: 2\n", "sig": "00" * 64,
    "applies_to": [{"kind": "convention", "language": "go"}],
}


@pytest.mark.parametrize("field", sorted(env.FIELDS))
def test_changing_any_single_field_breaks_verification(field):
    e = _make()
    e[field] = _MUTATIONS[field]
    with pytest.raises(EnvelopeError):
        verify_envelope(e)


def test_resigning_with_another_key_under_the_same_author_fails():
    e = _make()
    e["sig"] = _OTHER.sign(env.signed_bytes(e))
    with pytest.raises(EnvelopeError, match="signature"):
        verify_envelope(e)


@pytest.mark.parametrize("change,match", [
    (lambda e: e.update(v=True), "version"),
    (lambda e: e.pop("sig"), "missing"),
    (lambda e: e.update(extra=1), "extra"),
    (lambda e: e.update(family="Bad-Family"), "family"),
    (lambda e: e.update(author="nothex"), "author"),
    (lambda e: e.update(created_day="yesterday"), "created_day"),
    (lambda e: e.update(created_day="2026-12-04T23:54:00Z"), "created_day"),
    (lambda e: e.update(role="robot"), "role"),
    (lambda e: e.update(delegation=[{"x": 1}]), "carries no delegation"),
    (lambda e: e.update(role="agent"), "delegation"),
    (lambda e: e.update(sig_alg="ed448"), "signature algorithm"),
    (lambda e: e.update(parents=[]), "parents"),
    (lambda e: e.update(parents="ab" * 32), "parents"),
    (lambda e: e.update(parents=["AB" * 32]), "parents"),
    (lambda e: e.update(parents=[_PARENT, _PARENT]), "parents"),
    (lambda e: e.update(parents=[f"{i:064x}" for i in range(env.MAX_PARENTS + 1)]), "parents"),
    (lambda e: e.update(attestation_sha256="0" * 64), "attestation"),
    (lambda e: e.update(applies_to=[]), "applies_to"),
    (lambda e: e.update(applies_to=[{"kind": "convention"}]), "applies_to"),
    (lambda e: e.update(payload=5), "payload must be text"),
    (lambda e: e.update(payload_sha256=7), "payload_sha256"),
    (lambda e: e.update(sig=None), "signature"),
])
def test_malformed_fields_are_refused_by_name(change, match):
    e = _make()
    change(e)
    with pytest.raises(EnvelopeError, match=match):
        verify_envelope(e)


@pytest.mark.parametrize("data", [b"\xff", b"{not json", b"[1, 2]"])
def test_parse_refuses_non_envelopes(data):
    with pytest.raises(EnvelopeError):
        parse(data)


def test_canonical_form_has_sorted_keys_no_whitespace_and_raw_utf8():
    e = _make("name: café\n")
    data = serialize(e)
    # The only spaces are inside values: the payload and the license expression.
    assert b" " not in data.replace("name: café".encode(), b"").replace(
        env.LICENSE.encode(), b"")
    assert "café".encode() in data
    assert list(json.loads(data)) == sorted(e)


def test_build_uses_the_current_time_when_none_is_given():
    e = build_envelope(_IDENT, "frameworks", "a: 1\n", applies_to=APPLIES,
                       parents=[_PARENT])
    verify_envelope(e)


def test_up_to_max_parents_sign_and_verify():
    parents = [f"{i:064x}" for i in range(env.MAX_PARENTS)]
    e = _make(parents=parents)
    assert parse(serialize(e))["parents"] == parents


def test_the_signature_covers_role_parents_attestation_and_algorithm():
    from hypergumbo_social import attestation

    e = _make()
    assert e["attestation_sha256"] == attestation.CURRENT
    signed = json.loads(env.signed_bytes(e))
    assert {"role", "delegation", "sig_alg", "parents", "attestation_sha256"} <= set(signed)
    assert e["role"] == "person" and e["delegation"] == [] and e["sig_alg"] == "ed25519"


def test_the_attestation_hash_names_its_text():
    from hypergumbo_social import attestation

    assert attestation.ACCEPTED[attestation.CURRENT] == attestation.TEXT_V1
    assert attestation.sha256_of(attestation.TEXT_V1) == attestation.CURRENT


def test_mirror_path_is_author_then_content_address():
    e = _make()
    assert mirror_path(e) == f"feeds/{e['author']}/{env.assertion_sha256(e)}.json"


def test_the_signed_date_carries_no_time_of_day():
    e = build_envelope(_IDENT, "frameworks", "a: 1\n", applies_to=APPLIES,
                       parents=[_PARENT])
    assert len(e["created_day"]) == 10 and "T" not in e["created_day"]
