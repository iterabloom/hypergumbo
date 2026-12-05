# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo SCIP-backed TypeScript and JavaScript analyzer (scip-typescript).

The third optional fidelity backend, the second that executes nothing from
the analysed repository, and the one that is on by default when its binary
is installed. Its parts mirror ``hypergumbo_lang_scip_python``:

- ``invoke.py`` finds the projects to index (the repository's own
  ``tsconfig.json`` files, then a scratch project for the files they leave
  out) and shells out to ``scip-typescript index``.
- ``translate.py`` turns the index into ``(symbols, edges)`` through the
  shared importer, after reading the kind each symbol's hover text states
  and dropping the symbols the syntax arm never models.
- ``gate.py`` answers "is the backend on?" — flag > environment > config
  tiers (a preference, ADR-0045 ruling 5) > a default of on — and whether
  the binary is there.
- ``analyzer.py`` registers ``scip_typescript`` beside the ``javascript``
  analyzer with the merge anchor the ADR-0057 pass pairs on.
"""
from hypergumbo_lang_scip_typescript.gate import should_use_scip_typescript_backend
from hypergumbo_lang_scip_typescript.invoke import (
    ScipTypescriptError,
    ScipTypescriptInvocationFailed,
    ScipTypescriptNoFiles,
    ScipTypescriptNoOutput,
    ScipTypescriptNotInstalled,
    ScipTypescriptRefused,
    run_scip_typescript_index,
)
from hypergumbo_lang_scip_typescript.translate import translate_scip_typescript_to_hg

__version__ = "10.0.0"

#: Module paths for analyzer discovery via entry-points (ADR-0012 Step 1).
ANALYZER_MODULES = [
    "hypergumbo_lang_scip_typescript.analyzer",
]

__all__ = [
    "ANALYZER_MODULES",
    "ScipTypescriptError",
    "ScipTypescriptInvocationFailed",
    "ScipTypescriptNoFiles",
    "ScipTypescriptNoOutput",
    "ScipTypescriptNotInstalled",
    "ScipTypescriptRefused",
    "run_scip_typescript_index",
    "should_use_scip_typescript_backend",
    "translate_scip_typescript_to_hg",
]
