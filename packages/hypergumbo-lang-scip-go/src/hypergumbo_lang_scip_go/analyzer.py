# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registered analyzer entry point for the scip-go backend.

Registered as ``scip_go``: a second BACKEND for the language ``go``, beside
the tree-sitter ``go`` analyzer (ADR-0057 §10). The registry can see that the
two are producers for one language and how their records pair: this arm's
``Symbol.name`` is the SCIP descriptor name as emitted (``Put``, never
``Store.Put``) and its ``Symbol.span`` is the identifier TOKEN of the
Definition occurrence, so the merge pass tests token-inside-item against the
syntax arm's item span. No measured authority is declared. What the program
is and what it may run is its description
(:mod:`hypergumbo_core.type_backends`); the gate, the run and what a skip
says are :mod:`hypergumbo_core.backend_runner`'s.

ONE RUN PER MODULE. The repository's modules are the syntax arm's
(:func:`.modules.repository_modules`); each is indexed by itself and the
indexes are joined (:func:`.invoke.index_modules`). The translation reads
the repository's source for one question the index cannot answer
(:func:`.translate.called_outside_members`), through a reader that opens
only files under the repository root. A tree with no ``go.mod`` has nothing
this backend can index. When it holds Go files outside any module the run
records that and warns nobody, since nothing is wrong with the repository.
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
from hypergumbo_core.backend_runner import (
    BackendArm,
    Log,
    NothingToIndex,
    repository_reader,
    run_backend,
)
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.scip.sites import SiteTable
from hypergumbo_core.type_backends import type_backend
from hypergumbo_lang_mainstream.go import find_go_files

from hypergumbo_lang_scip_go.invoke import index_modules
from hypergumbo_lang_scip_go.modules import place_module, repository_modules
from hypergumbo_lang_scip_go.translate import translate_scip_go_to_hg

SCIP_GO = type_backend("scip_go")


def _index(repo_root: Path, scratch: Path, log: Log) -> bytes:
    modules = repository_modules(repo_root)
    if not modules:
        raise NothingToIndex("it holds Go files and no go.mod")
    return index_modules(repo_root, modules, cwd=scratch, log=log)


def _place_supplied(scip_bytes: bytes, repo_root: Path) -> bytes:
    """A given index's paths are the repository's already; its module versions are not yet."""
    return place_module(
        scip_bytes, "", frozenset(module.path for module in repository_modules(repo_root)))


def _translate(
    scip_bytes: bytes, repo_root: Path, *, run_id: str, log: Log, sites: SiteTable,
) -> Tuple[List[Symbol], List[Edge]]:
    return translate_scip_go_to_hg(
        scip_bytes, run_id=run_id, read_source=repository_reader(repo_root), log=log)


ARM = BackendArm(
    name=SCIP_GO.name, index=_index, translate=_translate, place_supplied=_place_supplied,
    has_sources=lambda repo_root: next(iter(find_go_files(repo_root)), None) is not None,
)


@register_analyzer(
    "scip_go",
    priority=45,
    languages=["go"],
    backend="scip",
    # The shared SCIP translation stamps this synthetic pass id (ADR-0044) on
    # every record it emits, not this analyzer's registration name. Declared
    # so a consumer joining Edge.origin back to the registry reads a
    # statement, not a coincidence.
    emits_origin="scip",
    executes_analysed_code=SCIP_GO.runs_code is not None,
    starts_programs_in_project=SCIP_GO.starts_programs_in_project,
    # Nothing to declare under ``observes``: no tracked attribute's default is
    # a concrete value.
    merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN, observes=()),
)
def analyze_go_with_scip(repo_root: Path) -> AnalysisResult:
    """The SCIP-backed Go analyzer (see the module docstring)."""
    return run_backend(ARM, repo_root)
