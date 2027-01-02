# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo SCIP-backed Go analyzer (scip-go).

A type-checker backend for Go: scip-go loads a module's packages through the
Go toolchain's own loader and writes what every name refers to. It executes
nothing from the analysed repository. Its parts:

- ``modules.py`` lists the repository's Go modules and makes each module's
  index a piece of one index of the repository.
- ``invoke.py`` shells out to ``scip-go index`` once per module, with the Go
  toolchain told to download nothing, compile no C and write nothing into
  the repository.
- ``translate.py`` turns the joined index into ``(symbols, edges)`` through
  the shared importer, plus what scip-go's output needs: an interface's
  methods are methods, a member of an outside type that the source calls is
  a call, and an outside callee keeps the package and type it is declared in.
- ``analyzer.py`` registers ``scip_go`` beside the ``go`` analyzer with the
  merge anchor the ADR-0057 pass pairs on.

Whether it runs, how a run ends and what that says are every backend's
(:mod:`hypergumbo_core.backend_runner`); what hypergumbo knows of it, and where
the user's choice is read, is its entry in :mod:`hypergumbo_core.type_backends`.
"""
from hypergumbo_lang_scip_go.invoke import (
    index_modules,
    run_scip_go_index,
)
from hypergumbo_lang_scip_go.translate import translate_scip_go_to_hg

__version__ = "12.0.0"

#: Module paths for analyzer discovery via entry-points (ADR-0012 Step 1).
ANALYZER_MODULES = [
    "hypergumbo_lang_scip_go.analyzer",
]

__all__ = [
    "ANALYZER_MODULES",
    "index_modules",
    "run_scip_go_index",
    "translate_scip_go_to_hg",
]
