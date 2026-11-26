# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Swift analyzer followed by the shared linkers it hands its calls to.

Not a test module (the leading underscore keeps pytest from collecting it).
Since ADR-0064's batch 5d the Swift analyzer binds a call only where the
language's own evidence is in hand (a type its lexical scope declares, and the
init a construction's labels choose; ``self.init`` / ``super.init``); every
other call is reported with facts, and the linkers decide through each file's
import table. A test that pins WHERE a call lands therefore runs the linkers
that read those facts, in their registered order: ``inheritance`` (the
``extends`` edges the hierarchy walk follows), ``inherited_calls`` (a type's
member, a bare name through the table), ``receiver_type_dispatch`` and
``single_holder_name`` (the one method of a name, for a receiver nobody
typed). Nothing else of the pipeline runs: a test that needs it uses
``run_behavior_map``.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.linkers.inheritance import link_inheritance
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.receiver_type_dispatch import link_receiver_type_dispatch
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.single_holder_name import link_single_holder_name
from hypergumbo_lang_mainstream.swift import analyze_swift


def analyze_and_link(repo: Path) -> AnalysisResult:
    """``analyze_swift(repo)`` with the edges of the four linkers added."""
    result = analyze_swift(repo)
    edges = list(result.edges)
    for link in (
        link_inheritance, link_inherited_calls, link_receiver_type_dispatch,
        link_single_holder_name,
    ):
        edges += link(LinkerContext(
            repo_root=repo, symbols=result.symbols, edges=edges,
            import_scopes=result.import_scopes,
        )).edges
    result.edges = edges
    return result
