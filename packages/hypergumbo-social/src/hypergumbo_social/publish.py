# SPDX-License-Identifier: AGPL-3.0-or-later
"""Publishing: check an overlay, sign it, and hand the envelope to relays.

ONLY THE FILE THE USER NAMES IS EVER SENT, AND ONLY ITS DATA. :func:`prepare`
reads that one file and nothing else: nothing derived from an analysed
repository, no survey, no path. The text is checked with the family's own
loader first, so a malformed overlay never leaves the machine. What is signed
and sent is the file re-emitted from its parsed form
(:func:`~hypergumbo_social.families.plain_data`): comments and formatting stay
behind, because a comment can carry a name, an email address or an internal
path. The command line shows that exact rewritten text and asks before anything
is written or sent. That is the main defence against
deanonymisation by content, and the reason the package does not behave like the
data thieves supply-chain scanners look for.

TWO DESTINATIONS.

* :func:`write_to_dir` stores the envelope at ``feeds/<author>/<sha>.json``
  under a local directory: the offline stand-in for a relay, used by tests and
  by anyone moving overlays by hand. Re-publishing the same overlay is a no-op.
* :func:`send_via_tor` POSTs it to ``http://<onion>/envelope`` on every relay in
  the user's relay list, through the local tor daemon's SOCKS port. One
  connection per relay, each with its own stream-isolation credentials, so each
  relay gets its own circuit; no persistent connection, no retry loop, no
  polling. A relay that refuses or cannot be reached is reported and the rest
  still get the envelope; the publish fails only when no relay accepted it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Sequence, Tuple

from . import socks5
from .envelope import Envelope, EnvelopeError, build_envelope, mirror_path, serialize
from .families import plain_data, shipped_state_sha256, validate_overlay
from .identity import Identity
from .lists import Relay

__all__ = [
    "MAX_ENVELOPE_BYTES",
    "PublishError",
    "RelayResult",
    "prepare",
    "send_via_tor",
    "write_to_dir",
]

#: The size cap relays enforce by default; publish refuses anything larger
#: rather than sending it to be refused.
MAX_ENVELOPE_BYTES = 64 * 1024


class PublishError(ValueError):
    """The overlay cannot be published."""


@dataclass(frozen=True)
class RelayResult:
    relay: str
    accepted: bool
    detail: str


def prepare(
    identity: Identity, family: str, overlay: Path, *,
    origin: str, parents: Sequence[str] = (),
) -> Envelope:
    """The signed envelope for ``overlay``, after the family's loader accepts it.

    With no ``parents``, the one parent is the family's shipped catalogue in
    this hypergumbo-core (:func:`families.shipped_state_sha256`).
    """
    try:
        text = overlay.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PublishError(f"cannot read {overlay}: {exc}") from exc
    validate_overlay(family, text)
    text = plain_data(text)
    validate_overlay(family, text)
    try:
        envelope = build_envelope(
            identity, family, text, origin=origin,
            parents=list(parents) or [shipped_state_sha256(family)])
    except EnvelopeError as exc:
        raise PublishError(str(exc)) from exc
    size = len(serialize(envelope))
    if size > MAX_ENVELOPE_BYTES:
        raise PublishError(
            f"the envelope is {size} bytes; relays accept at most {MAX_ENVELOPE_BYTES}")
    return envelope


def write_to_dir(envelope: Envelope, root: Path) -> Tuple[Path, bool]:
    """Store ``envelope`` under ``root``; (path, True) if written, False if present."""
    path = root / mirror_path(envelope)
    data = serialize(envelope)
    if path.is_file() and path.read_bytes() == data:
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path, True


Poster = Callable[..., Tuple[int, str]]


def send_via_tor(
    envelope: Envelope, relays: Sequence[Relay], proxy: Tuple[str, int],
    timeout: float = 120.0, poster: Poster = socks5.post,
) -> List[RelayResult]:
    """POST the envelope to every relay; one result per relay, in list order."""
    body = serialize(envelope)
    results = []
    for relay in relays:
        try:
            status, text = poster(proxy, relay.address, "/envelope", body,
                                  socks5.isolation_credentials(), timeout=timeout)
        except OSError as exc:
            results.append(RelayResult(relay.address, False, f"unreachable: {exc}"))
            continue
        accepted = status in (200, 201, 202)
        results.append(RelayResult(relay.address, accepted, f"{status} {text.strip()}"))
    return results
