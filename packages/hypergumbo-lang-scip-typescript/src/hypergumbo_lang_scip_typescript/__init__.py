# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo SCIP-backed TypeScript and JavaScript analyzer (scip-typescript).

An optional fidelity backend that executes nothing from the analysed
repository. Its parts:

- ``invoke.py`` finds the projects to index (the repository's own
  ``tsconfig.json`` files, then a scratch project for the files they leave
  out) and shells out to ``scip-typescript index``.
- ``translate.py`` turns the index into ``(symbols, edges)`` through the
  shared importer, after reading the kind each symbol's hover text states
  and dropping the symbols the syntax arm never models.
- ``analyzer.py`` registers ``scip_typescript`` beside the ``javascript``
  analyzer with the merge anchor the ADR-0057 pass pairs on.

Whether it runs, how a run ends and what that says are every backend's
(:mod:`hypergumbo_core.backend_runner`); what hypergumbo knows of it, and where
the user's choice is read, is its entry in :mod:`hypergumbo_core.type_backends`.
"""
from hypergumbo_lang_scip_typescript.invoke import (
    run_scip_typescript_index,
)
from hypergumbo_lang_scip_typescript.translate import translate_scip_typescript_to_hg

__version__ = "12.0.0"

#: Module paths for analyzer discovery via entry-points (ADR-0012 Step 1).
ANALYZER_MODULES = [
    "hypergumbo_lang_scip_typescript.analyzer",
]

__all__ = [
    "ANALYZER_MODULES",
    "run_scip_typescript_index",
    "translate_scip_typescript_to_hg",
]
