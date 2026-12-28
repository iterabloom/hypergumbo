# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test helpers: valid onion addresses, fresh identities, small overlays."""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from hypergumbo_social.envelope import KIND_RETRACTION, sign_record, signed_bytes
from hypergumbo_social.identity import Identity


#: A domain every test assertion can use: about Python, tied to no library.
APPLIES = [{"kind": "convention", "language": "python"}]


def clean_scan(text: str) -> list:
    """A secret scanner that ran and found nothing (no gitleaks in tests)."""
    return []


def onion() -> str:
    """A random, well-formed v3 onion address, built from the onion router's rule itself
    (base32 of key, two checksum bytes and the version byte) and not from the
    package's own code, so ``lists.is_onion_v3`` is checked against a second
    derivation."""
    pubkey, version = os.urandom(32), b"\x03"
    checksum = hashlib.sha3_256(b".onion checksum" + pubkey + version).digest()[:2]
    return base64.b32encode(pubkey + checksum + version).decode("ascii").lower() + ".onion"


def new_identity() -> Identity:
    return Identity(Ed25519PrivateKey.generate())


def summary_overlay(function: str, provenance: str = "") -> str:
    """A function_summaries overlay naming one function."""
    head = f"provenance: {provenance}\n" if provenance else ""
    return (head + "summaries:\n"
            f"  - function: \"{function}\"\n"
            "    param_to_return: {0: true}\n")


#: One small overlay per family that uses every key a shared file of the family
#: may hold (``hypergumbo_social.fields``) and that the family's own loader in
#: core accepts. The shipped files are not the samples: most hold a key a shared
#: file may not (``retrieved:``, ``notes:``, dataflow's grammar sections).
SAMPLE_OVERLAYS = {
    "frameworks": r"""
id: flask
language: python
patterns:
  - concept: route
    decorator: '^zz_app\.route$'
    extract_path: 'args[0]|kwargs.rule'
    extract_method: kwargs.methods
  - concept: controller
    base_class: '^ZzView$'
    parent_base_class: '^ZzBase$'
  - concept: middleware
    annotation: '^@ZzFilter$'
    parameter_type: '^ZzRequest$'
    adopts: '^Zz\.Plug$'
  - concept: route
    usage:
      kind: '^call$'
      name: '^zz_app\.add_url_rule$'
      position: '^args\[1\]$'
    extract:
      path: metadata.route_path
      method: metadata.methods
""",
    "dataflow_patterns": r"""
language: python
library_patterns:
  - match: '\.zz_append\('
    access_mode: mutate
""",
    "function_summaries": """
summaries:
  - function: zz.models.filter
    param_to_return: {0: true, 1: true}
    param_to_self: {0: false}
    mutates_self: false
    side_effect: true
""",
    "io_primitives": """
language: go
net_send:
  - module: github.com/zz/web.Context
    methods: [JSON, String]
    functions: [Push]
    attributes: [Writer]
    simultaneous: false
    boundary_ruling: unruled
    requires_target_kind: net_stream
    resource_naming:
      Push: {names: [0], content: [1], danger: true}
env_read:
  - module: github.com/zz/web
    functions: [Opener]
    abstains_to: env_read
    returns_handle: true
""",
    "library_signatures": """
language: go
signatures:
  zz.Dial: zz.Conn
package_variables:
  zz.Default: zz.Conn
tuple_returns:
  zz.Open: zz.Reader,zz.Writer
member_types:
  zz.Conn.Out: zz.Writer
""",
    "taint_sanitizers": """
transforms:
  - input_taint: plaintext
    output_taint: ciphertext
    functions:
      go: [github.com/zz/box.Seal]
""",
    "taint_sinks": """
zone: code_execution
sinks:
  python:
    - module: zz.engine
      functions: [run]
      methods: [Engine.run]
""",
    "taint_sources": """
taint_label: plaintext
sources:
  go:
    - module: github.com/zz/box
      functions: [Open]
      methods: [Box.Open]
      return_tainted: true
      argument_tainted: [0]
      start_at: caller
""",
}


def sample_overlay(family: str) -> str:
    """A small overlay of ``family`` that may be shared and that loads."""
    return SAMPLE_OVERLAYS[family].lstrip("\n")


def retraction(identity: Identity, *hashes: str, **over) -> dict:
    """A signed retraction of the records with these hashes, by ``identity``.

    ``reason`` and ``replaced_by`` replace those fields; ``role``,
    ``delegation`` and ``created_day`` go to ``sign_record``."""
    body = {"withdrawn": list(hashes), "replaced_by": over.pop("replaced_by", []),
            "reason": over.pop("reason", "")}
    return sign_record(identity, KIND_RETRACTION, body, **over)


def resigned(identity: Identity, record: dict, **change) -> dict:
    """``record`` with fields changed and a signature that verifies, unchecked:
    what a client with other rules could put in a mirror."""
    altered = {**record, **change}
    altered["sig"] = identity.sign(signed_bytes(altered))
    return altered
