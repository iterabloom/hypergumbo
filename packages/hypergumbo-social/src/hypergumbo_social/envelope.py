# SPDX-License-Identifier: AGPL-3.0-or-later
"""The signed, content-addressed records of hypergumbo-social (format v1).

THREE KINDS (ADR-0069). An **assertion** (``kind: catalogue-overlay``) is one
overlay and the domain it claims to hold in. An **evidence** record
(``kind: evidence``, its fields in ``evidence.py``) reports one experiment
about one assertion. A **retraction** (``kind: retraction``) withdraws records
the same key signed (ADR-0069 answer 3); ``pull.py`` says what a reader does
with one.

COMMON FIELDS, on every kind::

    v                   1
    kind                "catalogue-overlay", "evidence" or "retraction"
    author              the signer's ed25519 public key, hex
    created_day         "YYYY-MM-DD", the UTC day it was signed (see WHY A DAY)
    license             "ODbL-1.0 AND LicenseRef-DbCL-1.0" (the only value v1
                        accepts: the database under ODbL, its contents under
                        the Database Contents License)
    attestation_sha256  sha256 of the statement the signer agrees to
                        (``attestation.py``); must be one a reader accepts
    role                "person" or "agent": the signer's relationship to the
                        record (``roles.py``, after ADR-0067)
    delegation          [] for a person; for an agent, the signed delegations
                        from the author to the person it acts for
    sig_alg             "ed25519", the only algorithm v1 accepts
    sig                 the signature, over the canonical JSON of every other field

THE ASSERTION adds::

    family          the catalogue family, e.g. "frameworks"
    parents         1 to 16 distinct sha256 hashes of the catalogue states
                    the overlay builds on (see PARENTS below)
    applies_to      1 to 16 conditions saying where it holds (``applies_to.py``)
    payload_sha256  sha256 of ``payload``'s UTF-8 bytes, hex
    payload         the overlay YAML, as text

A RETRACTION adds ``withdrawn`` (1 to 16 hashes of records by the same
author), ``replaced_by`` (0 to 16 assertion hashes) and ``reason`` (empty, or a
word of :data:`RETRACTION_REASONS`). The reason is a closed list because a
retraction is read before anybody has decided to trust its signer: a sentence
there would be a stranger's text in every reader's store.

CANONICAL JSON is sorted keys, no whitespace, UTF-8 (non-ASCII kept as is):
:func:`canonical_bytes`. The signature covers the canonical form, so two
writers that order or space their JSON differently produce the same signed
bytes, and a record is stored in canonical form too (:func:`serialize`), so
re-serializing a parsed record gives back the same bytes.

CONTENT ADDRESSED. An assertion's identity is the sha256 of the canonical JSON
of its ``payload`` and ``applies_to`` together (:func:`assertion_sha256`), so
the same rows stated for two domains are two assertions and never collide.
Any other record's identity is the sha256 of its signed bytes
(:func:`record_sha256`). Records are stored (:func:`mirror_path`) at::

    feeds/<author>/<assertion hash>.json
    evidence/<subject assertion hash>/<record hash>.json
    retractions/<author>/<record hash>.json

Re-publishing the same assertion lands on the same path. A relay keeps the
record it has; a local directory or store takes the new one when its bytes
differ (another ``created_day``, say). The same record reaching a reader from
several relays merges to one file.

STRICT ON READ. :func:`verify_envelope` rejects an unknown ``v`` or ``kind``,
any missing or extra field, any license but the one v1 allows, and any record
whose hash or signature does not check out. It never guesses: a record from a
newer client is refused, not half-read. An error names the field that is wrong
and never repeats its value or an extra field's name: ``pull`` prints these
errors for records of authors nobody follows, before the signature is checked,
and an AI agent may read them.

PARENTS. A parent names a catalogue state by hash: the shipped catalogue of
the publisher's hypergumbo-core for that family
(``families.shipped_state_sha256``), which is the default, or the hash of
another assertion the overlay was built from. The chain says what each overlay
came from. It is a record, not a check: a reader does not need to hold the
parents to accept an assertion.

ROLE AND ATTESTATION. Both are inside the signed bytes, so neither can be
changed or stripped without breaking the signature. Who answers for a record
always ends at a person key: the author, or the person an agent's delegation
chain names, who accepted the attestation for that agent when signing the
delegation. A person who signs work an agent drafted takes responsibility for
it by signing as a person; there is no "mixed" label. This replaced a flat
``origin`` label (human, agent, mixed, steward-generated) before any release
(owner ruling, 2026-12-20).

WHY A DAY. Relays commit in batches so that the mirror does not show when
anyone uploaded, and a signed time to the second would undo that: every reader
would see the moment each record was signed, which is close to the moment it
was sent. The signed date is the UTC day only.

UNRELEASED FORMAT. ``parents``, ``attestation_sha256``, ``applies_to``,
``role``, ``delegation``, ``sig_alg`` and the evidence and retraction kinds were
added, ``origin`` was removed, and
``created_utc`` (to the second) became ``created_day``, before any release, so
the format kept its version number 1. Once a release ships, any change to a
field set takes a new version.

WHY THE LICENSE IS FIXED, AND WHY ODbL. A record is catalogue data, and the
shipped catalogue data is ODbL-1.0, with its individual entries under the
Database Contents License (owner rulings, 2026-12-20; LICENSING.md). The DbCL
is not on the SPDX list, hence ``LicenseRef-DbCL-1.0``.
Overlays are mostly edits of the seeds ``init-catalogs`` copies out, so a looser
license could not be honoured, and with one allowed value there is no
per-author choice to get wrong. The ODbL suits data: its share-alike applies
when a derived database is used publicly, and it binds as a contract as well
as through copyright. The code that handles records stays AGPL-3.0-or-later.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional, Sequence

from . import attestation
from .identity import Identity, is_public_key_hex, verify_signature
from .roles import ROLES, SIG_ALGS, DelegationError, check_chain

__all__ = [
    "COMMON_FIELDS",
    "FIELDS",
    "KIND",
    "KIND_EVIDENCE",
    "KIND_RETRACTION",
    "LICENSE",
    "MAX_PARENTS",
    "MAX_RETRACTION_BYTES",
    "RETRACTION_FIELDS",
    "RETRACTION_REASONS",
    "VERSION",
    "EnvelopeError",
    "assertion_sha256",
    "build_envelope",
    "canonical_bytes",
    "mirror_path",
    "parse",
    "payload_sha256",
    "record_id",
    "record_sha256",
    "serialize",
    "sign_record",
    "signed_bytes",
    "verify_envelope",
]

VERSION = 1
KIND = "catalogue-overlay"
KIND_EVIDENCE = "evidence"
KIND_RETRACTION = "retraction"
LICENSE = "ODbL-1.0 AND LicenseRef-DbCL-1.0"
MAX_PARENTS = 16
#: Why a record was withdrawn: not said, its content is wrong, or
#: ``replaced_by`` names what to use instead.
RETRACTION_REASONS = ("", "wrong", "replaced")
#: The size cap for a retraction, on relays and in ``pull``. Every field is
#: bounded, and the largest valid one is under it (a test builds that one).
MAX_RETRACTION_BYTES = 8 * 1024
COMMON_FIELDS = frozenset({
    "v", "kind", "author", "created_day", "license", "attestation_sha256",
    "role", "delegation", "sig_alg", "sig",
})
#: The assertion's fields.
FIELDS = COMMON_FIELDS | {
    "family", "parents", "applies_to", "payload_sha256", "payload",
}
RETRACTION_FIELDS = COMMON_FIELDS | {"withdrawn", "replaced_by", "reason"}

_DAY_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
_SHA_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_FAMILY_RE = re.compile(r"\A[a-z][a-z0-9_]*\Z")

Envelope = Dict[str, Any]


class EnvelopeError(ValueError):
    """A record is malformed, unsupported, or fails verification."""


def canonical_bytes(obj: Any) -> bytes:
    """Sorted keys, no whitespace, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def payload_sha256(payload: str) -> str:
    """The sha256 of an overlay's text."""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def signed_bytes(envelope: Envelope) -> bytes:
    """The bytes ``sig`` covers: the canonical JSON of every other field."""
    return canonical_bytes({k: v for k, v in envelope.items() if k != "sig"})


def is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA_RE.match(value))


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def sign_record(
    identity: Identity, kind: str, body: Mapping[str, Any],
    created_day: Optional[str] = None, *, role: str = "person",
    delegation: Sequence[Mapping[str, Any]] = (),
) -> Envelope:
    """``body`` with the common fields added, signed by ``identity`` in
    ``role`` (an agent passes its delegation chain), verified.

    It signs the current attestation (``attestation.CURRENT``).
    """
    envelope: Envelope = {
        "v": VERSION,
        "kind": kind,
        "author": identity.public_key_hex,
        "created_day": created_day or _today_utc(),
        "license": LICENSE,
        "attestation_sha256": attestation.CURRENT,
        "role": role,
        "delegation": [dict(s) for s in delegation],
        "sig_alg": "ed25519",
        **body,
    }
    envelope["sig"] = identity.sign(signed_bytes(envelope))
    verify_envelope(envelope)
    return envelope


def build_envelope(
    identity: Identity, family: str, payload: str, *,
    parents: Sequence[str], applies_to: Sequence[Mapping[str, str]],
    created_day: Optional[str] = None, role: str = "person",
    delegation: Sequence[Mapping[str, Any]] = (),
) -> Envelope:
    """Wrap ``payload`` in a signed v1 assertion authored by ``identity``."""
    return sign_record(identity, KIND, {
        "family": family,
        "parents": list(parents),
        "applies_to": [dict(c) for c in applies_to],
        "payload_sha256": payload_sha256(payload),
        "payload": payload,
    }, created_day, role=role, delegation=delegation)


def _hash_list(value: Any, name: str, low: int) -> None:
    if (not isinstance(value, list) or not low <= len(value) <= MAX_PARENTS
            or not all(is_sha256(p) for p in value)
            or len(set(value)) != len(value)):
        raise EnvelopeError(f"{name} must be {low} to {MAX_PARENTS} distinct sha256 hex hashes")


def _fields_for(kind: Any) -> "frozenset[str]":
    if kind == KIND:
        return frozenset(FIELDS)
    if kind == KIND_EVIDENCE:
        from .evidence import FIELDS as EVIDENCE_FIELDS

        return COMMON_FIELDS | EVIDENCE_FIELDS
    if kind == KIND_RETRACTION:
        return RETRACTION_FIELDS
    raise EnvelopeError("unsupported envelope kind")


def verify_envelope(envelope: Any) -> Envelope:
    """Return ``envelope`` if it is a valid, correctly signed v1 record.

    Raises :class:`EnvelopeError` naming the first problem found. The checks
    run from the cheapest to the signature, so junk is refused before any
    cryptography.
    """
    if not isinstance(envelope, dict):
        raise EnvelopeError("an envelope must be a JSON object")
    fields = _fields_for(envelope.get("kind"))
    keys = set(envelope)
    if keys != fields:
        raise EnvelopeError(f"envelope fields wrong (missing {sorted(fields - keys)}, "
                            f"{len(keys - fields)} extra)")
    if envelope["v"] != VERSION or isinstance(envelope["v"], bool):
        raise EnvelopeError(f"unsupported envelope version; this client reads v{VERSION}")
    if envelope["license"] != LICENSE:
        raise EnvelopeError(
            f"the record's license is not accepted; v1 allows only {LICENSE}")
    if not is_public_key_hex(envelope["author"]):
        raise EnvelopeError("author is not a 64-hex-character public key")
    created = envelope["created_day"]
    if not isinstance(created, str) or not _DAY_RE.match(created):
        raise EnvelopeError("malformed created_day")
    if envelope["attestation_sha256"] not in attestation.ACCEPTED:
        raise EnvelopeError("attestation_sha256 names no attestation this client accepts")
    if envelope["sig_alg"] not in SIG_ALGS:
        raise EnvelopeError("unsupported signature algorithm")
    _check_role(envelope)
    if envelope["kind"] == KIND:
        _check_assertion(envelope)
    elif envelope["kind"] == KIND_EVIDENCE:
        from .evidence import check_body

        check_body(envelope)
    else:
        _check_retraction(envelope)
    sig = envelope["sig"]
    if not isinstance(sig, str) or not verify_signature(
            envelope["author"], signed_bytes(envelope), sig):
        raise EnvelopeError("signature does not verify")
    return envelope


def _check_role(envelope: Envelope) -> None:
    role = envelope["role"]
    if role not in ROLES:
        raise EnvelopeError(f"role must be one of {', '.join(ROLES)}")
    if role == "person":
        if envelope["delegation"] != []:
            raise EnvelopeError("a person's record carries no delegation")
        return
    try:
        check_chain(envelope["author"], envelope["delegation"], envelope["created_day"])
    except DelegationError as exc:
        raise EnvelopeError(f"delegation: {exc}") from exc


def _check_assertion(envelope: Envelope) -> None:
    from .applies_to import AppliesToError, validate

    family = envelope["family"]
    if not isinstance(family, str) or not _FAMILY_RE.match(family):
        raise EnvelopeError("malformed family")
    _hash_list(envelope["parents"], "parents", 1)
    try:
        validate(envelope["applies_to"])
    except AppliesToError as exc:
        raise EnvelopeError(f"applies_to: {exc}") from exc
    payload = envelope["payload"]
    if not isinstance(payload, str):
        raise EnvelopeError("payload must be text")
    sha = envelope["payload_sha256"]
    if not is_sha256(sha) or sha != payload_sha256(payload):
        raise EnvelopeError("payload_sha256 does not match the payload")


def _check_retraction(envelope: Envelope) -> None:
    _hash_list(envelope["withdrawn"], "withdrawn", 1)
    _hash_list(envelope["replaced_by"], "replaced_by", 0)
    if envelope["reason"] not in RETRACTION_REASONS:
        raise EnvelopeError(
            f"reason must be empty or one of {', '.join(RETRACTION_REASONS[1:])}")


def assertion_sha256(envelope: Mapping[str, Any]) -> str:
    """An assertion's identity: its payload and ``applies_to`` together."""
    return hashlib.sha256(canonical_bytes(
        {"applies_to": envelope["applies_to"], "payload": envelope["payload"]},
    )).hexdigest()


def record_sha256(envelope: Envelope) -> str:
    """An evidence record's or a retraction's identity: its signed bytes."""
    return hashlib.sha256(signed_bytes(envelope)).hexdigest()


def record_id(envelope: Envelope) -> str:
    """The hash a record is stored under and referred to by."""
    return assertion_sha256(envelope) if envelope["kind"] == KIND else record_sha256(envelope)


def serialize(envelope: Envelope) -> bytes:
    """The stored form: canonical JSON of the whole record."""
    return canonical_bytes(envelope)


def parse(data: bytes) -> Envelope:
    """Parse and verify stored bytes; raise :class:`EnvelopeError` on anything else.

    Anything else includes JSON on which a check itself raises: a list where a
    word belongs (``TypeError``, unhashable), a lone surrogate, which has no
    UTF-8 form, a day after which there is no day. One such record in a mirror
    is one rejected record, not the end of the ``pull`` that reads it.
    """
    try:
        obj = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise EnvelopeError("not a JSON document") from None
    try:
        return verify_envelope(obj)
    except (TypeError, UnicodeEncodeError, OverflowError):
        raise EnvelopeError("a field holds a value of the wrong kind") from None


def mirror_path(envelope: Envelope) -> str:
    """Where a record is stored, relative to a mirror's root."""
    if envelope["kind"] == KIND:
        return f"feeds/{envelope['author']}/{assertion_sha256(envelope)}.json"
    if envelope["kind"] == KIND_EVIDENCE:
        return f"evidence/{envelope['subject']}/{record_sha256(envelope)}.json"
    return f"retractions/{envelope['author']}/{record_sha256(envelope)}.json"
