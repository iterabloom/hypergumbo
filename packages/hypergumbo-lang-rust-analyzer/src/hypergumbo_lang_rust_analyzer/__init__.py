# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo SCIP-backed Rust analyzer.

An optional fidelity backend. Its parts:

- :func:`translate_scip_to_hg` (``translate.py``) converts a serialized
  SCIP ``Index`` blob into ``(symbols, edges)`` using the in-core shim
  modules plus the ``rust.py`` stable-id parity helper.
- ``crate_units.py`` tells ``translate.py`` which crate targets each file
  belongs to, so a moniker that several targets share resolves inside the
  reference's own crate.
- ``invoke.py`` shells out to ``rust-analyzer scip`` to produce that blob.
- ``analyzer.py`` registers the backend with the analyzer registry at
  priority 45 (lower runs earlier, so before ``rust.py``'s default 50);
  the two are peer backends for ``rust``.

Whether it runs, how a run ends and what that says are every backend's
(:mod:`hypergumbo_core.backend_runner`); what hypergumbo knows of it, and where
the user's choice is read, is its entry in :mod:`hypergumbo_core.type_backends`.

SAFETY: ``rust-analyzer`` executes ``build.rs``. Never point this backend
at an untrusted repository.
"""

from hypergumbo_lang_rust_analyzer.invoke import (
    run_rust_analyzer_scip,
)
from hypergumbo_lang_rust_analyzer.translate import (
    reassign_rust_stable_ids,
    translate_scip_to_hg,
)

__version__ = "12.0.0"

# Module paths for analyzer discovery via entry-points (ADR-0012 Step 1).
# Importing the listed module triggers the @register_analyzer decorator.
ANALYZER_MODULES = [
    "hypergumbo_lang_rust_analyzer.analyzer",
]

__all__ = [
    "ANALYZER_MODULES",
    "__version__",
    "reassign_rust_stable_ids",
    "run_rust_analyzer_scip",
    "translate_scip_to_hg",
]
