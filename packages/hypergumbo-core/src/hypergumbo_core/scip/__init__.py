# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP (Source Code Intelligence Protocol) → hypergumbo IR translation shim.

This subpackage hosts the language-agnostic translator that walks a SCIP
index and emits hypergumbo ``Symbol`` / ``Edge`` objects. SCIP is
Sourcegraph's protobuf-backed index format; rust-analyzer, scip-python,
scip-typescript, scip-go, scip-java, and scip-clang all emit it. By anchoring
on SCIP rather than on a specific indexer we keep the bulk of the
translation code shared across language-backend packages
(hypergumbo-lang-rust-analyzer and friends, per the
``docs/hypergumbo-spec.md`` roadmap).

Why it lives in ``hypergumbo-core`` rather than in a per-language
package: the SCIP wire format is identical across indexers. Only the
descriptor-to-stable_id mapping and the interpretation of trait-
dispatch-style descriptor chains are language-specific, and those sit
behind helper hooks exposed by the per-language packages
(e.g. ``hypergumbo_lang_mainstream.rust_scip``). Keeping the translator
in core lets a single upgrade reach every SCIP-backed analyzer.

WI-mafut Phase 1 (``descriptor.py``: ``parse_scip_symbol``) and Phase 2
Slices B-D (``index.py`` -> Symbols, ``edges.py`` -> relationship Edges,
``calls.py`` -> Occurrence call/reference Edges) are implemented and
consumed by hypergumbo-lang-rust-analyzer, hypergumbo-lang-scip-python,
hypergumbo-lang-scip-typescript and hypergumbo-lang-scip-java; ``resolve.py``
picks the record a SCIP symbol names for the edge builders; ``sites.py`` builds the table of what an
index references at each token, which the scip-typescript backend hands to
the site-resolution linker.
The package root re-exports only the descriptor API; import the
translators from their submodules.
"""
from .descriptor import (
    DescriptorKind,
    ScipDescriptor,
    ScipSymbol,
    parse_scip_symbol,
)

__all__ = [
    "DescriptorKind",
    "ScipDescriptor",
    "ScipSymbol",
    "parse_scip_symbol",
]
