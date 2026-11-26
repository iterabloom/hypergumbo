# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Scala analyzer followed by the shared linkers it hands its calls to.

Not a test module (the leading underscore keeps pytest from collecting it).
Since ADR-0064's batch 5d the Scala analyzer binds a call only on Scala's own
scoping, read by position (a ``def`` of a block or a type around the call,
``this.m()`` on the type's own member, a member a same-file object's import
brings in); every other call is reported with facts, and the linkers decide
through each file's import table. A test that pins WHERE such a call lands
runs the linkers that read those facts, in their registered order:
``inheritance`` (the ``extends`` edges the hierarchy walk follows, which the
Scala analyzer leaves to it), ``inherited_calls`` (a type's member, a bare
name through the table, a construction), ``receiver_type_dispatch`` and
``single_holder_name``. Nothing else of the pipeline runs: a test that needs
it uses ``run_behavior_map``.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.linkers.inheritance import link_inheritance
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.receiver_type_dispatch import link_receiver_type_dispatch
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.single_holder_name import link_single_holder_name
from hypergumbo_lang_mainstream.scala import analyze_scala


def analyze_and_link(repo: Path) -> AnalysisResult:
    """``analyze_scala(repo)`` with the edges of the call linkers added."""
    result = analyze_scala(repo)
    edges = list(result.edges)
    for link in (link_inheritance, link_inherited_calls, link_receiver_type_dispatch,
                 link_single_holder_name):
        edges += link(LinkerContext(
            repo_root=repo, symbols=result.symbols, edges=edges,
            import_scopes=result.import_scopes,
        )).edges
    result.edges = edges
    return result
