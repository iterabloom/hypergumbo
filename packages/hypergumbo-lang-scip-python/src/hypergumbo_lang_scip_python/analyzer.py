# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registered analyzer entry point for the scip-python backend.

Registered as ``scip_python``: a second BACKEND for the language ``python``,
beside the ast-based ``python`` analyzer (ADR-0057 §10). The registry can
see that the two are producers for one language and how their records
pair: this arm's ``Symbol.name`` is the SCIP descriptor name as emitted
(``area``, never ``Shape.area``) and its ``Symbol.span`` is the identifier
TOKEN of the Definition occurrence, so the merge pass tests token-inside-item
against the syntax arm's item span. No measured authority is declared: the
first two-arm table showed the arms agree on ``kind`` 4,721 times out of
4,723. What the program is and what it may run is its description
(:mod:`hypergumbo_core.type_backends`); the gate, the run and what a skip
says are :mod:`hypergumbo_core.backend_runner`'s.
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
from hypergumbo_core.backend_runner import BackendArm, Log, run_backend
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.scip.sites import SiteTable
from hypergumbo_core.type_backends import type_backend

from hypergumbo_lang_scip_python.invoke import run_scip_python_index
from hypergumbo_lang_scip_python.translate import translate_scip_python_to_hg

SCIP_PYTHON = type_backend("scip_python")


def _index(repo_root: Path, scratch: Path, log: Log) -> bytes:
    return run_scip_python_index(repo_root, cwd=scratch, project_name=repo_root.name or "project")


def _translate(
    scip_bytes: bytes, repo_root: Path, *, run_id: str, log: Log, sites: SiteTable,
) -> Tuple[List[Symbol], List[Edge]]:
    return translate_scip_python_to_hg(scip_bytes, run_id=run_id, log=log)


ARM = BackendArm(
    name=SCIP_PYTHON.name, index=_index, translate=_translate,
    has_sources=lambda repo_root: next(iter(find_files(repo_root, ["*.py"])), None) is not None,
)


@register_analyzer(
    "scip_python",
    priority=45,
    languages=["python"],
    backend="scip",
    # The shared SCIP translation stamps this synthetic pass id (ADR-0044) on
    # every record it emits, not this analyzer's registration name. Declared
    # so a consumer joining Edge.origin back to the registry reads a
    # statement, not a coincidence.
    emits_origin="scip",
    executes_analysed_code=SCIP_PYTHON.runs_code is not None,
    starts_programs_in_project=SCIP_PYTHON.starts_programs_in_project,
    # Nothing to declare under ``observes``: no tracked attribute's default is
    # a concrete value.
    merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN, observes=()),
)
def analyze_python_with_scip(repo_root: Path) -> AnalysisResult:
    """The SCIP-backed Python analyzer (see the module docstring)."""
    return run_backend(ARM, repo_root)
