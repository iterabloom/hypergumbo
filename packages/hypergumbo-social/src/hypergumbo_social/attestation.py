# SPDX-License-Identifier: AGPL-3.0-or-later
"""The statement a publisher signs with every envelope.

A record carries ``attestation_sha256``, the sha256 of the UTF-8 text below,
inside the signed bytes, and so does each delegation, where the person accepts
the statement for everything the agent signs (``roles.py``): the signature then covers both the overlay and the
exact words the publisher agreed to. ``publish`` prints the text before it asks.

WHY A HASH AND NOT THE TEXT. Every envelope would otherwise repeat the same
paragraph. The hash names it exactly, and :data:`ACCEPTED` is the list a reader
or a relay checks it against.

CHANGING THE TEXT. Add a new version beside the old one and point
:data:`CURRENT` at it. Remove an old version from :data:`ACCEPTED` only on
purpose: every envelope signed under it is refused from then on.

WHAT IT IS FOR. A clear record of what each publisher said about their right to
share and the terms they share under, kept so the collection's licensing can be
decided later with that record in hand. It enforces nothing on readers: a
signature binds only the signer.

The wording is a draft for the owner to review before any release.
"""

from __future__ import annotations

import hashlib
from typing import Dict

__all__ = ["ACCEPTED", "CURRENT", "TEXT_V1", "sha256_of"]

TEXT_V1 = """\
hypergumbo-social publisher attestation, version 1

By signing this record as a person, or by delegating to an agent that signs
it for me, I certify that:
1. I have the right to submit this content.
2. I offer it under the licenses this record names: as part of a database,
   under the Open Database License 1.0 (ODbL-1.0), and its contents under
   the Database Contents License 1.0 (DbCL-1.0). It may be included in
   collections of catalogue overlays.
3. I understand that the record is public and permanent: relays and their
   mirrors keep it, and it cannot be withdrawn.
4. I answer for it. If an AI agent or another program produced it, I operate
   that program or delegated to it, and I accept these terms for its output.
"""


def sha256_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


#: Every attestation a reader accepts, by hash.
ACCEPTED: Dict[str, str] = {sha256_of(TEXT_V1): TEXT_V1}
#: The one ``publish`` signs.
CURRENT = sha256_of(TEXT_V1)
