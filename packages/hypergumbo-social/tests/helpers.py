# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test helpers: valid onion addresses, fresh identities, small overlays."""

from __future__ import annotations

import os

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from hypergumbo_social.identity import Identity
from hypergumbo_social.lists import onion_address_for


#: A domain every test assertion can use: about Python, tied to no library.
APPLIES = [{"kind": "convention", "language": "python"}]


def clean_scan(text: str) -> list:
    """A secret scanner that ran and found nothing (no gitleaks in tests)."""
    return []


def onion() -> str:
    """A random, well-formed v3 onion address."""
    return onion_address_for(os.urandom(32))


def new_identity() -> Identity:
    return Identity(Ed25519PrivateKey.generate())


def summary_overlay(function: str, provenance: str = "") -> str:
    """A function_summaries overlay naming one function."""
    head = f"provenance: {provenance}\n" if provenance else ""
    return (head + "summaries:\n"
            f"  - function: \"{function}\"\n"
            "    param_to_return: {0: true}\n")
