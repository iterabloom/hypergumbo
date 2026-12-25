# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test helpers: valid onion addresses, fresh identities, small overlays."""

from __future__ import annotations

from pathlib import Path

import hypergumbo_core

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


_CORE = Path(hypergumbo_core.__file__).parent

#: A shipped file per family that its own loader accepts (the families test
#: pins that each one validates, so a renamed file fails loudly).
SAMPLE_FILES = {
    "dataflow_patterns": "dataflow_patterns/python.yaml",
    "frameworks": "frameworks/flask.yaml",
    "function_summaries": "function_summaries/python_django.yaml",
    "io_primitives": "io_primitives_overlays/go-web-frameworks.yaml",
    "library_signatures": "library_signatures/go.yaml",
    "taint_sanitizers": "taint_sanitizers/encryption.yaml",
    "taint_sinks": "taint_sinks/code_execution.yaml",
    "taint_sources": "taint_sources/crypto.yaml",
}


def sample_overlay(family: str) -> str:
    """The text of a shipped, loadable overlay for ``family``."""
    return (_CORE / SAMPLE_FILES[family]).read_text(encoding="utf-8")
