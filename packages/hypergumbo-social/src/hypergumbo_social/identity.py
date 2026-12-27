# SPDX-License-Identifier: AGPL-3.0-or-later
"""The user's signing identity: one ed25519 key, and nothing else.

THE PUBLIC KEY IS THE WHOLE IDENTITY. There is no account, no server
registration and no name: an author is the 64-hex-character public key that
verifies their envelopes, and following someone means pasting that key. The
private key lives in ``identity.private.key`` as the 32-byte seed in hex, one
line, so a user can back it up or move it by copying one short file.

TWO FILES, NAMED FOR WHAT MAY BE DONE WITH THEM. The seed and the public key
are both 64 hex characters on one line, and nothing inside either file says
which it is; the names do. ``identity.public.key`` holds the public key,
readable by anyone on the machine, and exists so that a person asked for "their
key" has a file to copy that is safe to give out. It is written once, by
``social init``, and NEVER READ: the public key is derived from the private
seed every time, so a stale or edited copy changes nothing about who signs. A
key made before that file existed has none, and ``social whoami`` prints the
same value.

A KEY UNDER THE OLD NAME IS LEFT WHERE IT IS. The private file used to be
called ``identity.key``. A folder that holds that name and not the new one is
refused, by ``init`` as much as by a command that signs, with the exact ``mv``
to run. Nothing here renames, copies or rewrites a private key file: the person
who holds the key moves it.

WRITTEN ONLY BY ``social init``. Nothing writes to the user's config during
analysis (ADR-0047 ruling 4), and a second ``init`` refuses rather than
overwrites: replacing a key silently would orphan every envelope already
published under it, and followers would see a stranger. The file is created
with ``O_EXCL`` and mode 0600 in one call
(``hypergumbo_core.safety_zones.user_config_create_private``), so there is no
moment at which it exists with wider permissions, and its directory is created
0700.

NOT AN ONION-ROUTER KEY. This signing key is deliberately not an onion-service key. Onion
services derive blinded keys from their identity key, and using one key for two
protocols is a known hazard; if identities are ever served as onion addresses,
the two keys will sign each other instead.
"""

from __future__ import annotations

import shlex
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
from hypergumbo_core.safety_zones import (
    user_config_create_private,
    user_config_mkdir,
    user_config_publish,
)

from .paths import OLD_PRIVATE_KEY_NAME, PRIVATE_KEY_NAME

__all__ = [
    "Identity",
    "IdentityError",
    "create_identity",
    "is_public_key_hex",
    "load_identity",
    "verify_signature",
    "write_public_key",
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
        """The private seed in hex, as stored in ``identity.private.key``."""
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


def _under_the_old_name(path: Path) -> None:
    """Refuse when ``path`` is the private key file, it is absent, and the
    folder holds the file under its old name. The message carries the rename
    and no byte of either file."""
    old = path.with_name(OLD_PRIVATE_KEY_NAME)
    if path.name != PRIVATE_KEY_NAME or path.exists() or not old.is_file():
        return
    raise IdentityError(
        f"{old} is a private key file under its old name, and {path} does not "
        "exist. Nothing was changed. To keep that identity, rename the file "
        f"yourself: mv {shlex.quote(str(old))} {shlex.quote(str(path))}")


def create_identity(path: Path) -> Identity:
    """Generate a key and write it to ``path`` (0600); refuse if it exists, or
    if the folder holds a key under the old name."""
    _under_the_old_name(path)
    if path.exists():
        raise IdentityError(
            f"{path} already exists; refusing to replace an identity "
            f"(move it away first if you really mean to start over)."
        )
    user_config_mkdir(path.parent, mode=0o700)
    identity = Identity(Ed25519PrivateKey.generate())
    user_config_create_private(path, identity.seed_hex() + "\n")
    return identity


def write_public_key(path: Path, identity: Identity) -> None:
    """Write ``identity``'s public key to ``path``, one line, replacing what
    is there (a symlink at ``path`` is replaced, not followed): a copy for
    people, never read back. Its mode follows the umask; the folder it is in
    is the owner's alone either way."""
    user_config_publish(path, identity.public_key_hex + "\n")


def load_identity(path: Path) -> Identity:
    """Read the key at ``path``."""
    _under_the_old_name(path)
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
