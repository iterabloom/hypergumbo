# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bridge linker: Cgo for connecting Go C function calls to C/C++ implementations.

This linker creates ``calls`` edges (tagged ``meta.bridge_kind="cgo"``) between
Go functions that call C functions via the ``import "C"`` pseudo-package and the
corresponding C/C++ function implementations found in the repository.

How It Works
------------
1. Find unresolved edges from the Go analyzer with dst pattern ``go:C:0-0:{name}:unresolved``
   (these are created when Go code calls ``C.funcName()`` and the Go analyzer can't resolve them)
2. Build a lookup table from C/C++ function symbols by name
3. Match the unresolved function names to C/C++ function symbols
4. Create ``calls`` edges (``meta.bridge_kind="cgo"``) linking the Go caller to
   the C/C++ implementation

Cgo Mechanism
-------------
Go's cgo allows calling C code from Go using a special pseudo-package:

    // #include <stdio.h>
    // #include "mylib.h"
    import "C"

    func main() {
        C.puts(C.CString("hello"))
        C.myFunction(42)
    }

The Go analyzer creates ``go:C:0-0:puts:unresolved`` and
``go:C:0-0:myFunction:unresolved`` edges for these calls. This linker
resolves them to the actual C function symbols.

C++ functions accessible via cgo must use ``extern "C"`` linkage, so they
appear as regular C-style function symbols and are matched the same way.

Dataflow Annotation
-------------------
Bridge edges are annotated with ``data_direction="src_to_dst"`` (Go caller
passes data to C — ADR-0038 ruling 3, the post-eviction home of the former
``access_mode="write"`` / ``dest_access_mode="read"`` direction pair). This is Tier 2
(explicit linker) annotation — Tier 1 automatic annotation cannot work across
language boundaries because no single-language AST spans the FFI call.

Why This Design
---------------
- Follows the same analyze-then-link pattern as JNI linker
- Uses the Go analyzer's existing unresolved edge mechanism (no Go analyzer changes needed)
- Simple name matching: unlike JNI, cgo uses the raw C function name with no encoding
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .. import resolved_by
from ..ir import AnalysisRun, Edge, PASS_VERSION, Symbol, make_pass_id
from ..type_backends import producers_of
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    register_linker,
)

PASS_ID = make_pass_id("cgo-linker")

# The prefix identifying cgo edges (calls to the C pseudo-package) created by
# the Go analyzer. ADR-0037 ruling 4: the resolution verdict comes from
# ``Edge.is_resolved``, so there is no ``:unresolved`` suffix constant.
CGO_UNRESOLVED_PREFIX = "go:C:0-0:"


def _count_go_cgo_calls(ctx: LinkerContext) -> int:
    """Count unresolved Go edges that target the C pseudo-package."""
    count = 0
    for edge in ctx.edges:
        # ADR-0037 ruling 4: identify cgo edges by the C-pseudo-package prefix +
        # the resolution VERDICT (Edge.is_resolved), not the ``:unresolved`` suffix.
        if edge.dst.startswith(CGO_UNRESOLVED_PREFIX) and not edge.is_resolved:
            count += 1
    return count


def _count_c_cpp_functions(ctx: LinkerContext) -> int:
    """Count C/C++ function symbols available for linking."""
    count = 0
    for sym in ctx.symbols:
        if sym.language in ("c", "cpp") and sym.kind == "function":
            count += 1
    return count


CGO_REQUIREMENTS = [
    LinkerRequirement(
        name="go_cgo_calls",
        description="Go cgo calls (C.funcName() via import \"C\")",
        check=_count_go_cgo_calls,
        languages=("go",),
    ),
    LinkerRequirement(
        name="c_cpp_functions",
        description="C/C++ function implementations",
        check=_count_c_cpp_functions,
        languages=("c", "cpp"),
    ),
]


@dataclass
class CgoLinkResult:
    """Result of cgo linking."""

    edges: list[Edge] = field(default_factory=list)
    run: AnalysisRun | None = None


def _build_c_function_lookup(c_symbols: list[Symbol]) -> dict[str, list[Symbol]]:
    """Build a multi-value lookup table from function name to C/C++ symbols.

    Maps bare function names to all matching C/C++ symbol definitions.
    Multi-value indexing surfaces cross-file collisions (e.g. two C files
    each declaring ``MyFunc`` — common with static / inline linkage or
    duplicate-include compile-time errors that the static analyzer
    happily indexes) so INV-zuhub fallback annotation can downgrade the
    resulting cgo bridge edges.

    Cgo can call functions from both C (.c) and C++ (.cpp) files, as long
    as C++ functions use ``extern "C"`` linkage.
    """
    lookup: dict[str, list[Symbol]] = {}

    for sym in c_symbols:
        if sym.language not in ("c", "cpp") or sym.kind != "function":
            continue

        lookup.setdefault(sym.name, []).append(sym)

    return lookup


def link_cgo(
    go_symbols: list[Symbol],
    c_symbols: list[Symbol],
    edges: list[Edge],
) -> CgoLinkResult:
    """Link Go cgo C function calls to their C/C++ implementations.

    Args:
        go_symbols: Symbols from Go analyzer (used for context, not directly matched)
        c_symbols: Symbols from C and C++ analyzers
        edges: All edges including unresolved cgo calls from Go analyzer

    Returns:
        CgoLinkResult with ``calls`` edges (``meta.bridge_kind="cgo"``).
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    result_edges: list[Edge] = []

    # Build lookup for C/C++ functions
    c_lookup = _build_c_function_lookup(c_symbols)

    # Find unresolved cgo edges and resolve them
    for edge in edges:
        # Only process unresolved edges targeting the C pseudo-package.
        # ADR-0037 ruling 4: the resolution verdict is Edge.is_resolved, not the
        # ``:unresolved`` suffix (WI-pubiv's boundary-id remap rewrites it).
        if not edge.dst.startswith(CGO_UNRESOLVED_PREFIX):
            continue
        if edge.is_resolved:  # pragma: no cover - cgo C-package edges are unresolved
            continue

        # Extract the function name from "go:C:0-0:funcName:<kind>": strip the
        # prefix, then drop the trailing kind slot (robust whether the suffix is
        # ``:unresolved`` pre-remap or ``:external_symbol`` post-remap).
        func_name = edge.dst[len(CGO_UNRESOLVED_PREFIX):].rsplit(":", 1)[0]

        if not func_name:
            continue  # pragma: no cover - defensive for malformed edge

        # Match to C/C++ function. INV-zuhub: when multiple in-tree
        # C/C++ symbols share the same name (cross-file collision —
        # common pattern from per-file static helpers or duplicate
        # forward-declared shims), pick the deterministic-by-id
        # candidate and downgrade the edge to ``confidence <= 0.5``
        # with the disambiguation_fallback flag.
        candidates = c_lookup.get(func_name)
        if not candidates:
            continue
        is_fallback = len(candidates) > 1
        c_sym = (
            candidates[0] if len(candidates) == 1
            else min(candidates, key=lambda s: s.id)
        )
        confidence = 0.5 if is_fallback else 0.90
        edge_meta: dict[str, object] = {"bridge_kind": "cgo"}
        if is_fallback:
            edge_meta["disambiguation_fallback"] = True
        # ADR-0023 §6 Phase 3 (WI-mifor-vabul): emit canonical
        # 'calls' + meta['bridge_kind']='cgo'. The bridge mechanism
        # is meta information; the language pair is recoverable
        # from src.language='go' + dst.language='c'.
        result_edges.append(Edge.create(
            src=edge.src,
            dst=c_sym.id,
            edge_type="calls",
            line=edge.line,
            confidence=confidence,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="cgo_call",
            data_direction="src_to_dst",
            meta=edge_meta,
            derived_from=[edge.src, c_sym.id, edge.id],
            resolved_by=resolved_by.KEY_MATCH,
        ))

    run.duration_ms = int((time.time() - start_time) * 1000)

    return CgoLinkResult(edges=result_edges, run=run)


@register_linker(
    "cgo-linker",
    priority=15,  # After JNI (10), before protocol linkers
    description="Go/C/C++ cgo bridge - links C.funcName() calls to C/C++ implementations",
    requirements=CGO_REQUIREMENTS,
    activation=LinkerActivation(language_pairs=[("go", "c"), ("go", "cpp")]),
    # CNF: anchor (go) AND any-of-impls (c/cpp).
    depends_on=[producers_of("go"), ["c", "cpp"]],
)
def cgo_linker(ctx: LinkerContext) -> LinkerResult:
    """Cgo linker for registry-based dispatch.

    Wraps link_cgo() to use the LinkerContext/LinkerResult interface.
    """
    go_symbols = [s for s in ctx.symbols if s.language == "go"]
    c_symbols = [s for s in ctx.symbols if s.language in ("c", "cpp")]

    result = link_cgo(go_symbols, c_symbols, ctx.edges)

    return LinkerResult(
        symbols=[],
        edges=result.edges,
        run=result.run,
    )
