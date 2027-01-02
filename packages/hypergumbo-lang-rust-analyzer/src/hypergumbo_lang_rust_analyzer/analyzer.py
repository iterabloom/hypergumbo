# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registered analyzer entry point for the rust-analyzer backend.

Registered as ``rust_analyzer``: a second BACKEND for the language ``rust``,
not a language of its own, beside the tree-sitter ``rust`` analyzer, which
runs either way (ADR-0057 §10). The merge anchor says how their records pair:
this arm's ``Symbol.name`` is the SCIP descriptor name as emitted (never
``::``-qualified) and its ``Symbol.span`` is the identifier TOKEN
rust-analyzer puts in the Definition ``range``, so the merge pass tests
token-inside-item against the tree-sitter arm. No authority is declared: on
``kind``, the one attribute measured, this arm is the less accurate one. What
the program is and what it may run is its description
(:mod:`hypergumbo_core.type_backends`); the gate, the run and what a skip
says are :mod:`hypergumbo_core.backend_runner`'s.

THE STABLE-ID PARITY HELPER is called inside
:func:`~hypergumbo_lang_rust_analyzer.translate.translate_scip_to_hg`. It
does not make the emitted Symbols deduplicable against the tree-sitter
output: rust-analyzer supplies the identifier-token span and the helper needs
the item span, so it abstains for every multi-line function and the
SCIP-derived id stays. It reads source through a reader anchored at the
repository root: rust-analyzer's paths are relative to the workspace it
indexed, and read against the process's own directory they would be missing
whenever a survey runs from anywhere else.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    as_emitted,
    register_analyzer,
)
from hypergumbo_core.backend_runner import BackendArm, Log, repository_reader, run_backend
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.scip.sites import SiteTable
from hypergumbo_core.type_backends import type_backend

from hypergumbo_lang_rust_analyzer.invoke import run_rust_analyzer_scip
from hypergumbo_lang_rust_analyzer.translate import translate_scip_to_hg

RUST_ANALYZER = type_backend("rust_analyzer")


def _translate(
    scip_bytes: bytes, repo_root: Path, *, run_id: str, log: Log, sites: SiteTable,
) -> Tuple[List[Symbol], List[Edge]]:
    return translate_scip_to_hg(
        scip_bytes, repository_reader(repo_root), run_id=run_id, log=log, sites=sites)


ARM = BackendArm(
    name=RUST_ANALYZER.name, translate=_translate,
    index=lambda repo_root, scratch, log: run_rust_analyzer_scip(repo_root, cwd=scratch),
    has_sources=lambda repo_root: next(iter(find_files(repo_root, ["*.rs"])), None) is not None,
)


@register_analyzer(
    "rust_analyzer",
    priority=45,
    languages=["rust"],
    backend="scip",
    # The shared SCIP translation stamps this synthetic pass id (ADR-0044) on
    # every record it emits, not this analyzer's registration name. Declared
    # so a consumer joining Edge.origin back to the registry reads a
    # statement, not a coincidence.
    emits_origin="scip",
    executes_analysed_code=RUST_ANALYZER.runs_code is not None,
    starts_programs_in_project=RUST_ANALYZER.starts_programs_in_project,
    # Nothing to declare under ``observes``: no tracked attribute's default is
    # a concrete value.
    merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN, observes=()),
)
def analyze_rust_with_scip(repo_root: Path) -> AnalysisResult:
    """The SCIP-backed Rust analyzer (see the module docstring)."""
    return run_backend(ARM, repo_root)
