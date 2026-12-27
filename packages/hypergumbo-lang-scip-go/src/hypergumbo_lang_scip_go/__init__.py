# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo SCIP-backed Go analyzer (scip-go).

A type-checker backend for Go: scip-go loads a module's packages through the
Go toolchain's own loader and writes what every name refers to. It executes
nothing from the analysed repository. Its parts mirror the other SCIP
backends:

- ``modules.py`` lists the repository's Go modules and makes each module's
  index a piece of one index of the repository.
- ``invoke.py`` shells out to ``scip-go index`` once per module, with the Go
  toolchain told to download nothing, compile no C and write nothing into
  the repository.
- ``translate.py`` turns the joined index into ``(symbols, edges)`` through
  the shared importer, plus what scip-go's output needs: an interface's
  methods are methods, a member of an outside type that the source calls is
  a call, and an outside callee keeps the package and type it is declared in.
- ``gate.py`` answers "did the user ask?" (flag > environment > config
  tiers, a preference, ADR-0045 ruling 5) and whether the program is there.
- ``analyzer.py`` registers ``scip_go`` beside the ``go`` analyzer with the
  merge anchor the ADR-0057 pass pairs on.
"""
from hypergumbo_lang_scip_go.gate import should_use_scip_go_backend
from hypergumbo_lang_scip_go.invoke import (
    ScipGoError,
    ScipGoInvocationFailed,
    ScipGoNoOutput,
    ScipGoNotInstalled,
    ScipGoRefused,
    index_modules,
    run_scip_go_index,
)
from hypergumbo_lang_scip_go.translate import translate_scip_go_to_hg

__version__ = "11.5.2"

#: Module paths for analyzer discovery via entry-points (ADR-0012 Step 1).
ANALYZER_MODULES = [
    "hypergumbo_lang_scip_go.analyzer",
]

__all__ = [
    "ANALYZER_MODULES",
    "ScipGoError",
    "ScipGoInvocationFailed",
    "ScipGoNoOutput",
    "ScipGoNotInstalled",
    "ScipGoRefused",
    "index_modules",
    "run_scip_go_index",
    "should_use_scip_go_backend",
    "translate_scip_go_to_hg",
]
