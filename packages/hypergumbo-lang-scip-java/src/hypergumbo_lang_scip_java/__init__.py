# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo SCIP-backed Java and Kotlin analyzer (scip-java).

An optional fidelity backend whose indexing EXECUTES the analysed
repository's code: scip-java runs the project's own Maven or Gradle build
with a compiler plugin attached. Its parts:

- ``invoke.py`` picks the build (Maven or Gradle), the goals (compile, never
  test), the proxy the JVMs need, and shells out to ``scip-java index``.
- ``translate.py`` turns the index into ``(symbols, edges)`` through the
  shared importer, after reading the positions scip-java writes in the
  typed range fields and folding the members the compiler generates into
  the declaration at their position.
- ``analyzer.py`` registers ``scip_java`` beside the ``java`` and ``kotlin``
  analyzers with the merge anchor the ADR-0057 pass pairs on.

Whether it runs, how a run ends and what that says are every backend's
(:mod:`hypergumbo_core.backend_runner`); what hypergumbo knows of it, and where
the user's choice is read, is its entry in :mod:`hypergumbo_core.type_backends`.
"""
from hypergumbo_lang_scip_java.invoke import (
    run_scip_java_index,
)
from hypergumbo_lang_scip_java.translate import translate_scip_java_to_hg

__version__ = "12.0.0"

#: Module paths for analyzer discovery via entry-points (ADR-0012 Step 1).
ANALYZER_MODULES = [
    "hypergumbo_lang_scip_java.analyzer",
]

__all__ = [
    "ANALYZER_MODULES",
    "run_scip_java_index",
    "translate_scip_java_to_hg",
]
