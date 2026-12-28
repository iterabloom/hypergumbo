# SPDX-License-Identifier: AGPL-3.0-or-later
"""Publishing: check an overlay, sign it, and hand the envelope to relays.

OF THE USER'S FILES, AN OVERLAY RECORD CARRIES ONLY THE ONE THEY NAME, AND ONLY
ITS DATA. :func:`prepare` reads no other file of theirs: nothing derived from
an analysed repository, no survey, no path. (An evidence record,
:func:`prepare_evidence`, is different: it reports a run on a repository, as
much of it as its disclosure level carries; see ``evidence.py``.) The text is
checked with the family's own
loader first, so a malformed overlay never leaves the machine. What is signed
and sent is the file re-emitted from its parsed form
(:func:`~hypergumbo_social.families.plain_data`): comments and formatting stay
behind, because a comment can carry a name, an email address or an internal
path. A file may hold only the keys and value shapes of ``fields.py``, the ones
a reader's ``pull`` accepts, so an author learns here, not from silence, that
free text such as ``notes:`` is refused. The command line shows that exact
rewritten text and asks before anything is written or sent. That is the main
defence against deanonymisation by content, and the reason the package does not
behave like the data thieves supply-chain scanners look for.

SCANNED BEFORE SIGNING. The rewritten text and its ``applies_to``, or an
evidence record's free text, go through the secret scan (``secret_scan.py``)
before anything is signed; a finding, or a scan that could not run, refuses.
``scan=None`` skips it, which the command line allows only with
``--without-secret-scan``.

TWO DESTINATIONS.

* :func:`write_to_dir` stores the record at its mirror path
  under a local directory: the offline stand-in for a relay, used by tests, by
  anyone moving overlays by hand, and to add a record to a checkout of a Git
  source, whose own review process takes it from there. A record already there
  byte for byte is not written again; the same overlay signed on another day
  replaces the earlier record at the same path.
* :func:`send_via_tor` POSTs it to ``http://<onion>/envelope`` on every relay in
  the user's relay list, through the local onion router's SOCKS port. One
  connection per relay, each with its own stream-isolation credentials, so each
  relay gets its own circuit; no persistent connection, no retry loop, no
  polling. A relay that refuses or cannot be reached is reported and the rest
  still get the envelope; the publish fails only when no relay accepted it.

Either way a copy goes to the local store under the cache
(:func:`write_to_store`), so ``suggest`` and ``adopt`` see the user's own
records. It is laid out as :func:`write_to_dir` lays out a directory, and is a
function of its own because the two are different places to core's
``safety_zones``: one the user named, one hypergumbo keeps.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, List, Mapping, Optional, Sequence, Tuple

from hypergumbo_core.safety_zones import (
    cache_mkdir,
    cache_write_bytes,
    user_out_mkdir,
    user_out_write_bytes,
)

from . import socks5, zones
from .envelope import (
    KIND_EVIDENCE,
    Envelope,
    EnvelopeError,
    build_envelope,
    canonical_bytes,
    mirror_path,
    serialize,
    sign_record,
)
from .evidence import free_text
from .families import plain_data, shipped_state_sha256, validate_overlay
from .identity import Identity
from .lists import Relay
from .secret_scan import Scanner, SecretScanError, check, gitleaks_scan

__all__ = [
    "MAX_ENVELOPE_BYTES",
    "MAX_EVIDENCE_BYTES",
    "PublishError",
    "RelayResult",
    "prepare",
    "prepare_evidence",
    "send_via_tor",
    "write_to_dir",
    "write_to_store",
]

#: The size cap relays enforce by default; publish refuses anything larger
#: rather than sending it to be refused.
MAX_ENVELOPE_BYTES = 64 * 1024
#: The smaller cap for evidence records (ADR-0069 answer 6).
MAX_EVIDENCE_BYTES = 8 * 1024


class PublishError(ValueError):
    """The overlay cannot be published."""


@dataclass(frozen=True)
class RelayResult:
    relay: str
    accepted: bool
    detail: str


def _scan(pieces: Sequence[Tuple[str, str]], scan: Optional[Scanner]) -> None:
    if scan is None:
        return
    try:
        check(pieces, scan)
    except SecretScanError as exc:
        raise PublishError(str(exc)) from exc


def _sized(envelope: Envelope, limit: int) -> Envelope:
    size = len(serialize(envelope))
    if size > limit:
        raise PublishError(f"the record is {size} bytes; relays accept at most {limit}")
    return envelope


def prepare(
    identity: Identity, family: str, overlay: Path, *,
    applies_to: Sequence[Mapping[str, str]], parents: Sequence[str] = (),
    scan: Optional[Scanner] = gitleaks_scan, role: str = "person",
    delegation: Sequence[Mapping[str, Any]] = (),
) -> Envelope:
    """The signed assertion for ``overlay``, after the family's loader accepts it
    and the secret scan finds nothing.

    With no ``parents``, the one parent is the family's shipped catalogue in
    this hypergumbo-core (:func:`families.shipped_state_sha256`).
    """
    try:
        text = overlay.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PublishError(f"cannot read {overlay}: {exc}") from exc
    validate_overlay(family, text, own_file=True, applies_to=applies_to)
    text = plain_data(text)
    validate_overlay(family, text, own_file=True, applies_to=applies_to)
    _scan([("the overlay", text),
           ("applies_to", "\n".join(canonical_bytes(c).decode() for c in applies_to))],
          scan)
    try:
        envelope = build_envelope(
            identity, family, text, applies_to=applies_to, role=role,
            delegation=delegation, parents=list(parents) or [shipped_state_sha256(family)])
    except EnvelopeError as exc:
        raise PublishError(str(exc)) from exc
    return _sized(envelope, MAX_ENVELOPE_BYTES)


def prepare_evidence(
    identity: Identity, body: Mapping[str, Any], *,
    scan: Optional[Scanner] = gitleaks_scan, role: str = "person",
    delegation: Sequence[Mapping[str, Any]] = (),
) -> Envelope:
    """The signed evidence record for ``body`` (``evidence.evidence_body``),
    after the secret scan finds nothing in its free text."""
    _scan(free_text(body), scan)
    try:
        envelope = sign_record(identity, KIND_EVIDENCE, body, role=role,
                               delegation=delegation)
    except EnvelopeError as exc:
        raise PublishError(str(exc)) from exc
    return _sized(envelope, MAX_EVIDENCE_BYTES)


def _place(envelope: Envelope, root: Path) -> Tuple[Path, bytes, bool]:
    """(a record's mirror path under ``root``, its bytes, whether they are
    already there)."""
    path = root / mirror_path(envelope)
    data = serialize(envelope)
    return path, data, path.is_file() and path.read_bytes() == data


def write_to_dir(envelope: Envelope, root: Path) -> Tuple[Path, bool]:
    """Store a record at its mirror path under ``root``, a directory the user
    named; (path, True) if written, False if already present."""
    path, data, present = _place(envelope, root)
    if not present:
        user_out_mkdir(path.parent, parents=True, exist_ok=True)
        user_out_write_bytes(path, data)
    return path, not present


def write_to_store(envelope: Envelope, store: Path) -> Tuple[Path, bool]:
    """:func:`write_to_dir` for the local store (``paths.store_dir``)."""
    path, data, present = _place(envelope, store)
    if not present:
        cache_mkdir(path.parent, parents=True, exist_ok=True)
        cache_write_bytes(path, data)
    return path, not present


Poster = Callable[..., Tuple[int, str]]


def send_via_tor(
    envelope: Envelope, relays: Sequence[Relay], proxy: Tuple[str, int],
    timeout: float = 120.0, poster: Optional[Poster] = None,
) -> List[RelayResult]:
    """POST the envelope to every relay, each through the declared send zone
    (``zones.send_record``); one result per relay, in list order. ``poster``
    stands in for the SOCKS client in tests; this module names no sender of
    its own, so the zone is the one way a record leaves."""
    results = []
    for relay in relays:
        try:
            status, text = zones.send_record(
                envelope, relay.address, proxy, socks5.isolation_credentials(),
                timeout=timeout, poster=poster)
        except OSError as exc:
            results.append(RelayResult(relay.address, False, f"unreachable: {exc}"))
            continue
        accepted = status in (200, 201, 202)
        results.append(RelayResult(relay.address, accepted, f"{status} {text.strip()}"))
    return results
