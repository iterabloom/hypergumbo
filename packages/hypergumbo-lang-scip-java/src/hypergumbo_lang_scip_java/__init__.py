# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo SCIP-backed Java and Kotlin analyzer (scip-java).

The fourth optional fidelity backend, and the second, after rust-analyzer,
whose indexing EXECUTES the analysed repository's code: scip-java runs the
project's own Maven or Gradle build with a compiler plugin attached. Its
parts mirror ``hypergumbo_lang_scip_typescript``:

- ``invoke.py`` picks the build (Maven or Gradle), the goals (compile, never
  test), the proxy the JVMs need, and shells out to ``scip-java index``.
- ``translate.py`` turns the index into ``(symbols, edges)`` through the
  shared importer, after reading the positions scip-java writes in the
  typed range fields and folding the members the compiler generates into
  the declaration at their position.
- ``gate.py`` answers "did the user ask?" — flag > environment > the
  per-repository trust grant (ADR-0045) — and whether the launcher is there.
- ``analyzer.py`` registers ``scip_java`` beside the ``java`` and ``kotlin``
  analyzers with the merge anchor the ADR-0057 pass pairs on.
"""
from hypergumbo_lang_scip_java.gate import should_use_scip_java_backend
from hypergumbo_lang_scip_java.invoke import (
    ScipJavaError,
    ScipJavaInvocationFailed,
    ScipJavaNoBuild,
    ScipJavaNoOutput,
    ScipJavaNotInstalled,
    ScipJavaRefused,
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
    "ScipJavaError",
    "ScipJavaInvocationFailed",
    "ScipJavaNoBuild",
    "ScipJavaNoOutput",
    "ScipJavaNotInstalled",
    "ScipJavaRefused",
    "run_scip_java_index",
    "should_use_scip_java_backend",
    "translate_scip_java_to_hg",
]
