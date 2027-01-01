# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registered analyzer entry point for the scip-java backend.

Registered as ``scip_java``: a second BACKEND for the languages ``java`` and
``kotlin``, beside the tree-sitter ``java`` and ``kotlin`` analyzers
(ADR-0057 §10). Its ``Symbol.name`` is the declaration's own name (``area``,
never ``Circle.area``; ``<init>`` for a constructor) and its ``Symbol.span``
is the identifier TOKEN of the Definition occurrence, so the merge pass
tests token-inside-item against the syntax arms' item spans, under the JVM
key both sides declare (:mod:`hypergumbo_lang_mainstream.jvm_merge_key`).
No measured authority is declared. ``executes_analysed_code`` is TRUE: the
index comes from the repository's own Maven or Gradle build, so the opt-in
is a trust grant, never a config preference (ADR-0045 ruling 5).

Scala is NOT claimed. scip-java indexes Scala through sbt or a Scala
compiler plugin, and no Scala index has been recorded or measured here; a
claim nothing checks would put a second producer on a language whose
syntax arm declares no anchor.

When the gate is False the analyzer returns a skipped result with
``backend_disabled``, so the orchestrator records an honest
``skipped_passes`` entry. The gate is False both when the backend is not
opted in (the default) and when it is opted in but the launcher is missing
or does not answer ``--version``: that skip reads ``backend_disabled`` too,
and carries no install steps. ``dependency_unavailable`` is the skip of a
launcher that is gone by the time the index runs, after the gate found it,
and of a repository with no Maven or Gradle build at its root (there is
nothing to run). A build that fails and
writes no index is ``pass_crashed``, with the build's last lines in the
warning. A build that exits 0 and leaves no index is ``unreported``: not a
crash, not something to install. A build that fails in part and writes an index is a run, with the
failure in a warning: the index covers what compiled. A completed run that
produced nothing is NOT a skip: the pass ran, and says so, as ``unreported``
when the tree holds Java or Kotlin.

WHAT THIS ARM DOES NOT DO. It reads only what the build compiles: a source
set the build does not compile here (an Android variant without an SDK, a
module the build skips) is not in the index. A reference to the JDK, the
Kotlin standard library or a dependency is not an edge.
"""
from __future__ import annotations

import sys
import warnings
from pathlib import Path
from typing import Callable, Optional

from google.protobuf.message import DecodeError

from hypergumbo_core.analyze.base import AnalysisResult, run_recording_log
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    register_analyzer,
)
from hypergumbo_core.ir import PASS_VERSION, AnalysisRun, Edge, Symbol
from hypergumbo_core.pass_silence import (
    BACKEND_DISABLED,
    DEPENDENCY_UNAVAILABLE,
    PASS_CRASHED,
    UNREPORTED,
    silence_reason_for_candidates,
)
from hypergumbo_core.safety_zones import tmp_artifact_dir
from hypergumbo_core.supplied_index import take_supplied_index
from hypergumbo_lang_mainstream.java import find_java_files
from hypergumbo_lang_mainstream.jvm_merge_key import jvm_member_key
from hypergumbo_lang_mainstream.kotlin import find_kotlin_files

from hypergumbo_lang_scip_java.gate import should_use_scip_java_backend
from hypergumbo_lang_scip_java.invoke import (
    ScipJavaError,
    ScipJavaNoBuild,
    ScipJavaNoOutput,
    ScipJavaNotInstalled,
    ScipJavaRefused,
    run_scip_java_index,
)
from hypergumbo_lang_scip_java.translate import translate_scip_java_to_hg

IndexFn = Callable[..., bytes]
TranslateFn = Callable[..., "tuple[list[Symbol], list[Edge]]"]


def _silence_code_for(exc: Exception) -> str:
    """Map a failure onto the closed pass-silence axis.

    A launcher that is gone and a repository with no build are things the
    user can supply. A build that exits 0 and leaves no index is neither a
    crash nor a missing dependency, and the axis has no value for it: it is
    the declared residue, as for the other backends.
    """
    if isinstance(exc, (ScipJavaNotInstalled, ScipJavaNoBuild)):
        return DEPENDENCY_UNAVAILABLE
    if isinstance(exc, ScipJavaNoOutput):
        return UNREPORTED
    return PASS_CRASHED


def _emit_user_warning(message: str) -> None:
    warnings.warn(message, UserWarning, stacklevel=3)


def _has_sources(repo_root: Path) -> bool:
    """Whether the syntax arms see a Java or Kotlin file in ``repo_root``."""
    return any(True for _ in find_java_files(repo_root)) or any(
        True for _ in find_kotlin_files(repo_root)
    )


def analyze_jvm_with_scip_impl(
    repo_root: Path,
    *,
    index: Optional[IndexFn] = None,
    translate: Optional[TranslateFn] = None,
    gate: Optional[Callable[..., bool]] = None,
    log: Optional[Callable[[str], None]] = None,
) -> AnalysisResult:
    """The body of the registered analyzer, with every collaborator injectable."""
    decide = gate if gate is not None else should_use_scip_java_backend
    if not decide(repo_root=repo_root):
        return AnalysisResult(
            skipped=True,
            skip_reason="scip-java backend not enabled",
            skip_reason_code=BACKEND_DISABLED,
        )
    run = AnalysisRun.create(  # nosec B106 — a pass NAME, not a password
        pass_id="scip_java", version=PASS_VERSION,
    )
    do_index = index if index is not None else run_scip_java_index
    do_translate = translate if translate is not None else translate_scip_java_to_hg
    emit = log if log is not None else _emit_user_warning
    recorded = run_recording_log(run, emit)
    supplied = take_supplied_index("scip_java", repo_root, run=run, log=recorded)
    if supplied is None:
        # Said here, not after the analysis: this is the moment the code runs.
        sys.stderr.write(
            f"scip-java is running the build of {repo_root} as you: its scripts, its plugins, "
            "and whatever they download.\n"
            "  Disable per run: --backend tree-sitter\n",
        )
    try:
        # The scratch directory is the ``tmp_artifact`` zone's, not a raw
        # ``tempfile.TemporaryDirectory`` outside every zone.
        with tmp_artifact_dir(prefix="hypergumbo-scip-java-") as scratch:
            scip_bytes = supplied if supplied is not None else do_index(
                repo_root, scratch=Path(scratch), log=recorded)
        symbols, edges = do_translate(scip_bytes, run_id=run.execution_id, log=recorded)
    except (ScipJavaError, DecodeError) as exc:
        # A backend switched on by a trust grant or the environment never meets
        # the CLI's exit-2 gate. The gate already skips a missing launcher as
        # backend_disabled, so these install steps reach only a launcher that
        # went away after the gate found it.
        steps = (
            "\n\nTo set it up:  hypergumbo install-backend scip-java"
            if isinstance(exc, ScipJavaNotInstalled) and not isinstance(exc, ScipJavaRefused)
            else ""
        )
        emit(f"scip-java backend did not run on {repo_root}: {exc}{steps}")
        return AnalysisResult(
            skipped=True,
            skip_reason=f"scip-java backend: {exc}",
            skip_reason_code=_silence_code_for(exc),
        )
    if not symbols and _has_sources(repo_root):
        emit(
            f"scip-java backend produced no symbols for {repo_root} despite Java or "
            f"Kotlin files being present.",
        )
        run.silence_reason = UNREPORTED
    else:
        run.silence_reason = silence_reason_for_candidates(symbols)
    return AnalysisResult(run=run, symbols=symbols, edges=edges)


@register_analyzer(
    "scip_java",
    priority=45,
    languages=["java", "kotlin"],
    backend="scip",
    # The shared SCIP translation stamps this synthetic pass id (ADR-0044) on
    # every record it emits, not this analyzer's registration name.
    emits_origin="scip",
    # The index is written by the repository's own build: its build scripts
    # and declared plugins run. The trust store keys on this bit.
    executes_analysed_code=True,
    # The JVM key, shared with the java and kotlin analyzers, maps ``<init>``
    # to the constructor key. Nothing to declare under ``observes``: no
    # tracked attribute's default is a concrete value.
    merge=MergeAnchor(name_key=jvm_member_key, span_role=SPAN_ROLE_TOKEN, observes=()),
)
def analyze_jvm_with_scip(repo_root: Path) -> AnalysisResult:
    """Entry point for the SCIP-backed Java and Kotlin analyzer."""
    return analyze_jvm_with_scip_impl(repo_root)
