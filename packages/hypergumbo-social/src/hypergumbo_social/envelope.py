# SPDX-License-Identifier: AGPL-3.0-or-later
"""The signed, content-addressed envelope one overlay travels in (format v1).

FORMAT. One JSON object with exactly these fields::

    v               1
    kind            "catalogue-overlay"
    family          the catalogue family, e.g. "frameworks"
    author          the publisher's ed25519 public key, hex
    created_day     "YYYY-MM-DD", the UTC day it was signed (see WHY A DAY)
    license         "AGPL-3.0-or-later" (the only value v1 accepts)
    origin          who produced the payload: "human", "agent", "mixed"
                    or "steward-generated"
    parents         1 to 16 distinct sha256 hex hashes of the catalogue
                    states the overlay builds on (see PARENTS below)
    attestation_sha256
                    sha256 of the statement the publisher signs
                    (``attestation.py``); must be one a reader accepts
    payload_sha256  sha256 of ``payload``'s UTF-8 bytes, hex
    payload         the overlay YAML, as text
    sig             ed25519 over the canonical JSON of every other field

CANONICAL JSON is sorted keys, no whitespace, UTF-8 (non-ASCII kept as is):
:func:`canonical_bytes`. The signature covers the canonical form, so two
writers that order or space their JSON differently produce the same signed
bytes, and an envelope is stored in canonical form too (:func:`serialize`), so
re-serializing a parsed envelope gives back the same bytes.

CONTENT ADDRESSED. An envelope is stored at ``feeds/<author>/<payload_sha256>.json``
(:func:`mirror_path`). Re-publishing the same overlay lands on the same path, so
it is a no-op everywhere, and the same overlay reaching a reader from several
relays merges to one file.

STRICT ON READ. :func:`verify_envelope` rejects an unknown ``v`` or ``kind``, any
missing or extra field, any license but the one v1 allows, and any envelope
whose hash or signature does not check out. It never guesses: an envelope from
a newer client is refused, not half-read.

PARENTS. A parent names a catalogue state by hash: the shipped catalogue of
the publisher's hypergumbo-core for that family
(``families.shipped_state_sha256``), which is the default, or the
``payload_sha256`` of another envelope the overlay was built from. The chain
says what each overlay came from. It is a record, not a check: a reader does
not need to hold the parents to accept an envelope.

ORIGIN AND ATTESTATION. Both are inside the signed bytes, so neither can be
changed or stripped without breaking the signature. They exist to keep the
collection's licensing choices open later: what the publisher stated, about
what kind of work, under which words.

WHY A DAY. Relays commit in batches so that the mirror does not show when
anyone uploaded, and a signed time to the second would undo that: every reader
would see the moment each overlay was signed, which is close to the moment it
was sent. The signed date is the UTC day only.

UNRELEASED FORMAT. ``origin``, ``parents`` and ``attestation_sha256`` were added,
and ``created_utc`` (to the second) became ``created_day``, before any release,
so the format kept its version number 1. Once a release
ships, any change to the field set takes a new version.

WHY THE LICENSE IS FIXED. Shipped catalogue files are AGPL-3.0-or-later, and
overlays are mostly edits of the seeds ``init-catalogs`` copies out, so a
looser license could not be honoured (owner ruling, 2026-12-05). With one
allowed value there is no per-author choice to get wrong.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence

from . import attestation
from .identity import Identity, is_public_key_hex, verify_signature

__all__ = [
    "FIELDS",
    "KIND",
    "LICENSE",
    "MAX_PARENTS",
    "ORIGINS",
    "VERSION",
    "EnvelopeError",
    "build_envelope",
    "canonical_bytes",
    "mirror_path",
    "parse",
    "payload_sha256",
    "serialize",
    "signed_bytes",
    "verify_envelope",
]

VERSION = 1
KIND = "catalogue-overlay"
LICENSE = "AGPL-3.0-or-later"
ORIGINS = ("human", "agent", "mixed", "steward-generated")
MAX_PARENTS = 16
FIELDS = frozenset({
    "v", "kind", "family", "author", "created_day", "license", "origin",
    "parents", "attestation_sha256", "payload_sha256", "payload", "sig",
})

_DAY_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
_SHA_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_FAMILY_RE = re.compile(r"\A[a-z][a-z0-9_]*\Z")

Envelope = Dict[str, Any]


class EnvelopeError(ValueError):
    """An envelope is malformed, unsupported, or fails verification."""


def canonical_bytes(obj: Any) -> bytes:
    """Sorted keys, no whitespace, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def payload_sha256(payload: str) -> str:
    """The content address of an overlay's text."""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def signed_bytes(envelope: Envelope) -> bytes:
    """The bytes ``sig`` covers: the canonical JSON of every other field."""
    return canonical_bytes({k: v for k, v in envelope.items() if k != "sig"})


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def build_envelope(
    identity: Identity, family: str, payload: str, *,
    origin: str, parents: Sequence[str],
    created_day: Optional[str] = None,
) -> Envelope:
    """Wrap ``payload`` in a signed v1 envelope authored by ``identity``.

    It signs the current attestation (``attestation.CURRENT``).
    """
    envelope: Envelope = {
        "v": VERSION,
        "kind": KIND,
        "family": family,
        "author": identity.public_key_hex,
        "created_day": created_day or _today_utc(),
        "license": LICENSE,
        "origin": origin,
        "parents": list(parents),
        "attestation_sha256": attestation.CURRENT,
        "payload_sha256": payload_sha256(payload),
        "payload": payload,
    }
    envelope["sig"] = identity.sign(signed_bytes(envelope))
    verify_envelope(envelope)
    return envelope


def verify_envelope(envelope: Any) -> Envelope:
    """Return ``envelope`` if it is a valid, correctly signed v1 envelope.

    Raises :class:`EnvelopeError` naming the first problem found. The checks
    run from the cheapest to the signature, so junk is refused before any
    cryptography.
    """
    if not isinstance(envelope, dict):
        raise EnvelopeError("an envelope must be a JSON object")
    keys = set(envelope)
    if keys != FIELDS:
        missing, extra = sorted(FIELDS - keys), sorted(keys - FIELDS)
        raise EnvelopeError(f"envelope fields wrong (missing {missing}, extra {extra})")
    if envelope["v"] != VERSION or isinstance(envelope["v"], bool):
        raise EnvelopeError(f"unsupported envelope version {envelope['v']!r}")
    if envelope["kind"] != KIND:
        raise EnvelopeError(f"unsupported envelope kind {envelope['kind']!r}")
    if envelope["license"] != LICENSE:
        raise EnvelopeError(
            f"license {envelope['license']!r} is not accepted; v1 allows only {LICENSE}")
    family = envelope["family"]
    if not isinstance(family, str) or not _FAMILY_RE.match(family):
        raise EnvelopeError(f"malformed family {family!r}")
    if not is_public_key_hex(envelope["author"]):
        raise EnvelopeError("author is not a 64-hex-character public key")
    created = envelope["created_day"]
    if not isinstance(created, str) or not _DAY_RE.match(created):
        raise EnvelopeError(f"malformed created_day {created!r}")
    if envelope["origin"] not in ORIGINS:
        raise EnvelopeError(
            f"origin {envelope['origin']!r} is not one of {', '.join(ORIGINS)}")
    parents = envelope["parents"]
    if (not isinstance(parents, list) or not 1 <= len(parents) <= MAX_PARENTS
            or not all(isinstance(p, str) and _SHA_RE.match(p) for p in parents)
            or len(set(parents)) != len(parents)):
        raise EnvelopeError(
            f"parents must be 1 to {MAX_PARENTS} distinct sha256 hex hashes")
    if envelope["attestation_sha256"] not in attestation.ACCEPTED:
        raise EnvelopeError("attestation_sha256 names no attestation this client accepts")
    payload = envelope["payload"]
    if not isinstance(payload, str):
        raise EnvelopeError("payload must be text")
    sha = envelope["payload_sha256"]
    if not isinstance(sha, str) or not _SHA_RE.match(sha) or sha != payload_sha256(payload):
        raise EnvelopeError("payload_sha256 does not match the payload")
    sig = envelope["sig"]
    if not isinstance(sig, str) or not verify_signature(
            envelope["author"], signed_bytes(envelope), sig):
        raise EnvelopeError("signature does not verify")
    return envelope


def serialize(envelope: Envelope) -> bytes:
    """The stored form: canonical JSON of the whole envelope."""
    return canonical_bytes(envelope)


def parse(data: bytes) -> Envelope:
    """Parse and verify stored bytes; raise :class:`EnvelopeError` on anything else."""
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise EnvelopeError(f"not a JSON document ({exc})") from exc
    return verify_envelope(obj)


def mirror_path(envelope: Envelope) -> str:
    """``feeds/<author>/<payload_sha256>.json``, relative to a mirror's root."""
    return f"feeds/{envelope['author']}/{envelope['payload_sha256']}.json"
