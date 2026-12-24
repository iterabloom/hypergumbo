# SPDX-License-Identifier: AGPL-3.0-or-later
"""The user's signing identity: one ed25519 key, and nothing else.

THE PUBLIC KEY IS THE WHOLE IDENTITY. There is no account, no server
registration and no name: an author is the 64-hex-character public key that
verifies their envelopes, and following someone means pasting that key. The
private key lives in ``identity.key`` as the 32-byte seed in hex, one line, so
a user can back it up or move it by copying one short file.

WRITTEN ONLY BY ``social init``. Nothing writes to the user's config during
analysis (ADR-0047 ruling 4), and a second ``init`` refuses rather than
overwrites: replacing a key silently would orphan every envelope already
published under it, and followers would see a stranger. The file is created
with ``O_EXCL`` and mode 0600 in one call, so there is no moment at which it
exists with wider permissions, and its directory is created 0700.

NOT A TOR KEY. This signing key is deliberately not an onion-service key. Onion
services derive blinded keys from their identity key, and using one key for two
protocols is a known hazard; if identities are ever served as onion addresses,
the two keys will sign each other instead.
"""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

__all__ = [
    "Identity",
    "IdentityError",
    "create_identity",
    "is_public_key_hex",
    "load_identity",
    "verify_signature",
]

_HEX = frozenset("0123456789abcdef")


class IdentityError(Exception):
    """The identity file is missing, already exists, or is not a key."""


def is_public_key_hex(text: object) -> bool:
    """True for a lower-case 64-hex-character string (an ed25519 public key)."""
    return isinstance(text, str) and len(text) == 64 and set(text) <= _HEX


class Identity:
    """A loaded signing key."""

    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self._key = private_key

    @property
    def public_key_hex(self) -> str:
        """The identity, as the rest of the system names it."""
        raw = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        return raw.hex()

    def sign(self, message: bytes) -> str:
        """The ed25519 signature of ``message``, in hex."""
        return self._key.sign(message).hex()

    def seed_hex(self) -> str:
        """The private seed in hex, as stored in ``identity.key``."""
        raw = self._key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        return raw.hex()


def verify_signature(public_key_hex: str, message: bytes, signature_hex: str) -> bool:
    """True when ``signature_hex`` is ``public_key_hex``'s signature of ``message``.

    Any malformed input (not hex, wrong length, not a curve point) answers
    False rather than raising: a caller deciding whether to trust bytes from the
    network wants one yes-or-no, not an exception taxonomy.
    """
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        key.verify(bytes.fromhex(signature_hex), message)
    except (ValueError, TypeError, InvalidSignature):
        return False
    return True


def create_identity(path: Path) -> Identity:
    """Generate a key and write it to ``path`` (0600); refuse if it exists."""
    if path.exists():
        raise IdentityError(
            f"{path} already exists; refusing to replace an identity "
            f"(move it away first if you really mean to start over)."
        )
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    identity = Identity(Ed25519PrivateKey.generate())
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(identity.seed_hex() + "\n")
    return identity


def load_identity(path: Path) -> Identity:
    """Read the key at ``path``."""
    if not path.is_file():
        raise IdentityError(
            f"no identity at {path}; run `hypergumbo social init` first.")
    text = path.read_text(encoding="ascii", errors="replace").strip()
    try:
        seed = bytes.fromhex(text)
        if len(seed) != 32:
            raise ValueError("wrong length")
        return Identity(Ed25519PrivateKey.from_private_bytes(seed))
    except ValueError as exc:
        raise IdentityError(f"{path} does not hold an identity key ({exc}).") from exc
