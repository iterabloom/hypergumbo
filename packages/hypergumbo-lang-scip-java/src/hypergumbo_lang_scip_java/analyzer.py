# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registered analyzer entry point for the scip-java backend.

Registered as ``scip_java``: a second BACKEND for the languages ``java`` and
``kotlin``, beside the tree-sitter ``java`` and ``kotlin`` analyzers
(ADR-0057 §10). Its ``Symbol.name`` is the declaration's own name (``area``,
never ``Circle.area``; ``<init>`` for a constructor) and its ``Symbol.span``
is the identifier TOKEN of the Definition occurrence, so the merge pass
tests token-inside-item against the syntax arms' item spans, under the JVM
key both sides declare (:mod:`hypergumbo_lang_mainstream.jvm_merge_key`).
No measured authority is declared.

Scala is NOT claimed. scip-java indexes Scala through sbt or a Scala
compiler plugin, and no Scala index has been recorded or measured here; a
claim nothing checks would put a second producer on a language whose
syntax arm declares no anchor.

What the program is and what it may run is its description
(:mod:`hypergumbo_core.type_backends`); the gate, the run and what a skip
says are :mod:`hypergumbo_core.backend_runner`'s. A build that fails in part
and writes an index is a run, with the failure in a warning: the index covers
what compiled.

WHAT THIS ARM DOES NOT DO. It reads only what the build compiles: a source
set the build does not compile here (an Android variant without an SDK, a
module the build skips) is not in the index. A reference to the JDK, the
Kotlin standard library or a dependency is not an edge.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Tuple

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    register_analyzer,
)
from hypergumbo_core.backend_runner import BackendArm, Log, run_backend
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.scip.sites import SiteTable
from hypergumbo_core.type_backends import type_backend
from hypergumbo_lang_mainstream.java import find_java_files
from hypergumbo_lang_mainstream.jvm_merge_key import jvm_member_key
from hypergumbo_lang_mainstream.kotlin import find_kotlin_files

from hypergumbo_lang_scip_java.invoke import run_scip_java_index
from hypergumbo_lang_scip_java.translate import translate_scip_java_to_hg

SCIP_JAVA = type_backend("scip_java")


def _has_sources(repo_root: Path) -> bool:
    """Whether the syntax arms see a Java or Kotlin file in ``repo_root``."""
    return any(True for _ in find_java_files(repo_root)) or any(
        True for _ in find_kotlin_files(repo_root)
    )


def _index(repo_root: Path, scratch: Path, log: Log) -> bytes:
    # Said here, not after the analysis: this is the moment the code runs.
    sys.stderr.write(
        f"scip-java is running the build of {repo_root} as you: its scripts, its plugins, "
        "and whatever they download.\n"
        "  Disable per run: --backend tree-sitter\n",
    )
    return run_scip_java_index(repo_root, scratch=scratch, log=log)


def _translate(
    scip_bytes: bytes, repo_root: Path, *, run_id: str, log: Log, sites: SiteTable,
) -> Tuple[List[Symbol], List[Edge]]:
    return translate_scip_java_to_hg(scip_bytes, run_id=run_id, log=log)


ARM = BackendArm(
    name=SCIP_JAVA.name, index=_index, translate=_translate, has_sources=_has_sources,
)


@register_analyzer(
    "scip_java",
    priority=45,
    languages=["java", "kotlin"],
    backend="scip",
    # The shared SCIP translation stamps this synthetic pass id (ADR-0044) on
    # every record it emits, not this analyzer's registration name. Declared
    # so a consumer joining Edge.origin back to the registry reads a
    # statement, not a coincidence.
    emits_origin="scip",
    executes_analysed_code=SCIP_JAVA.runs_code is not None,
    starts_programs_in_project=SCIP_JAVA.starts_programs_in_project,
    # The JVM key, shared with the java and kotlin analyzers, maps ``<init>``
    # to the constructor key. Nothing to declare under ``observes``: no
    # tracked attribute's default is a concrete value.
    merge=MergeAnchor(name_key=jvm_member_key, span_role=SPAN_ROLE_TOKEN, observes=()),
)
def analyze_jvm_with_scip(repo_root: Path) -> AnalysisResult:
    """The SCIP-backed Java and Kotlin analyzer (see the module docstring)."""
    return run_backend(ARM, repo_root)
