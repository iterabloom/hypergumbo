# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo explain``: one symbol, its source, its callers and its callees.

The edge tables are split by edge type (``_EXPLAIN_EDGE_LABELS``), and
``_print_edge_provenance`` says what each edge rests on.
"""
import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from ..ir import Symbol
from ..paths import is_test_node as _is_test_node
from ..slice import (
    AmbiguousEntryError,
    prefer_definitions,
    qualified_name_ends_with,
    raise_if_ambiguous,
)
from .output import (
    _extract_path_from_symbol_id,
    _format_symbol_display_name,
    _print_output_summary,
)
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)


# One row of the explain edge table: (in_degree, name, path, line, id,
# node, edge_type, edge_dict). Written out at three sites otherwise.
_ExplainEdgeRow = tuple[
    int, str, str, int, str, Optional[Dict[str, Any]], str, Dict[str, Any],
]


def _extract_source_lines(
    repo_root: Path,
    rel_path: str,
    start_line: int,
    end_line: int,
) -> Optional[str]:
    """Extract source code lines from a file.

    Args:
        repo_root: Repository root directory.
        rel_path: Relative path to the source file.
        start_line: Starting line number (1-indexed).
        end_line: Ending line number (1-indexed, inclusive).

    Returns:
        Source code as string, or None if file not found/unreadable.
    """
    file_path = repo_root / rel_path
    if not file_path.exists():
        return None

    try:
        lines = file_path.read_text(errors="replace").splitlines()
        # Convert to 0-indexed, handle out-of-range
        start_idx = max(0, start_line - 1)
        end_idx = min(len(lines), end_line)
        if start_idx >= len(lines):
            return None  # pragma: no cover - out-of-range line numbers
        return "\n".join(lines[start_idx:end_idx])
    except (OSError, IOError):  # pragma: no cover - rare I/O errors
        return None  # pragma: no cover


def _estimate_tokens(text: str) -> int:
    """Estimate token count using shared heuristic from token_budget module.

    Delegates to the shared implementation for consistency across
    sketch, explain, and other commands.

    Args:
        text: Source text to estimate.

    Returns:
        Estimated token count.
    """
    from ..selection.token_budget import estimate_tokens as _shared_estimate_tokens
    return _shared_estimate_tokens(text)


# Explain sections partition by edge TYPE, not just direction, so a section's
# label matches the edge semantics of its entries (a "Called by" count must
# mean callers, not callers+containers+instantiators summed; INV-rarol). Maps
# edge_type -> (incoming label, outgoing label). Unmapped types fall back to a
# direction-qualified canonical-name label.
_EXPLAIN_EDGE_LABELS: Dict[str, tuple[str, str]] = {
    "calls": ("Called by", "Calls"),
    "contains": ("Contained by", "Contains"),
    "instantiates": ("Instantiated by", "Instantiates"),
    "references": ("Referenced by", "References"),
    "module_attr_ref": ("Attr-referenced by", "Attr-references"),
    "extends": ("Extended by", "Extends"),
    "implements": ("Implemented by", "Implements"),
    "inherits": ("Inherited by", "Inherits"),
    "overrides": ("Overridden by", "Overrides"),
    "imports": ("Imported by", "Imports"),
    "decorated_by": ("Decorated by", "Decorates"),
    "dispatches_to": ("Dispatched-to by", "Dispatches to"),
    "uses": ("Used by", "Uses"),
}


def _explain_edge_labels(etype: str) -> tuple[str, str]:
    """Return ``(incoming_label, outgoing_label)`` for an edge type (WI-dazob).

    Three cases, in order: a hand-curated friendly label wins; a type that is
    absent from the friendly table but registered in the edge-type registry
    falls back to a direction-qualified canonical-name label (legitimate but
    unstyled); a type registered nowhere is flagged ``unrecognized`` so a
    renamed/old-substrate edge type is not silently presented as a valid
    relationship.
    """
    labels = _EXPLAIN_EDGE_LABELS.get(etype)
    if labels is not None:
        return labels
    from ..edge_types import find_edge_type

    if find_edge_type(etype) is not None:
        return (f"Incoming '{etype}'", f"Outgoing '{etype}'")
    return (
        f"Incoming (unrecognized edge type '{etype}')",
        f"Outgoing (unrecognized edge type '{etype}')",
    )


def _render_explain_edge_sections(
    items: Sequence[_ExplainEdgeRow],
    direction: str,
    default_label: str,
    show_provenance: bool,
    nodes_by_id: Dict[str, Dict[str, Any]],
) -> None:
    """Print explain edge sections grouped by edge type (INV-rarol).

    ``items`` are the caller/callee tuples
    ``(in_degree, name, path, line, id, node, edge_type, edge_dict)``.
    ``direction`` is ``"in"`` (incoming) or ``"out"`` (outgoing). Each section
    header names the actual relationship (``Called by`` counts only ``calls``;
    ``Instantiated by`` lists ``instantiates``), so the count matches the
    entries' semantics instead of summing mixed edge types under one direction
    label. Types are rendered in a stable (alphabetical) order.
    """
    if not items:
        print(f"  {default_label}: (none)")
        return
    by_type: Dict[str, list[_ExplainEdgeRow]] = {}
    for it in items:
        by_type.setdefault(it[6] or "", []).append(it)
    for etype in sorted(by_type):
        group = by_type[etype]
        inc_label, out_label = _explain_edge_labels(etype)
        label = inc_label if direction == "in" else out_label
        print(f"  {label} ({len(group)}):")
        # For a registered-but-unstyled edge type, surface the registry
        # description (EdgeTypeSpec.description) so its meaning is not left
        # implicit behind a bare quoted type name (WI-dazob).
        # Friendly-labelled and unrecognized types are skipped.
        if etype not in _EXPLAIN_EDGE_LABELS:
            from ..edge_types import find_edge_type

            spec = find_edge_type(etype)
            if spec is not None:
                print(f"    ({spec.description})")
        for item in group:
            print(f"    - {item[1]} ({item[2]}:{item[3]})")
            if show_provenance:
                _print_edge_provenance(item[7], nodes_by_id)


def _print_edge_provenance(
    edge_dict: Dict[str, Any],
    nodes_by_id: Dict[str, Dict[str, Any]],
) -> None:
    """Print derivation chain details for an edge (--provenance mode)."""
    derived_from = edge_dict.get("derived_from")
    if derived_from == []:
        # An EMPTY list is a linker's positive statement (INV-rukor) that it
        # read no existing graph record — a file-scan pass that minted both
        # ends. ``None`` below is the absence of any statement; folding the two
        # would tell the reader an analyzer made this edge.
        print(
            "      (this pass consumed no existing graph record — it built the "
            "edge from its own source scan)"
        )
        return
    if not derived_from:
        # --provenance must have a VISIBLE effect even on edges with no
        # derivation chain; otherwise `explain --provenance` would match the
        # no-flag form for the analyzer-produced edges that dominate most
        # symbols (INV-rarol). derived_from is recorded on linker-inferred
        # edges (and a C++ call made through a function template); say so. Extending it to every edge is
        # deferred (declared-fields:F5).
        print("      (no derivation chain — analyzer-produced edge)")
        return
    # An endpoints-only value is not a derivation chain (WI-latup). Most
    # edges carrying ``derived_from`` (containment-linker's above all) hold
    # EXACTLY the edge's own ``[src, dst]``. Printing those as "Derived from:
    # <src>, <dst>" would read as a recorded derivation while edges carrying
    # nothing get the honest "(no derivation chain)" — the uninformative rows
    # would look documented. Restating the endpoints tells a reader nothing
    # the edge did not already give them.
    #
    # Kept DISTINCT from the no-value case above rather than folded into it: a
    # linker did run here and did record something, and collapsing the two would
    # hide that. A subset of the endpoints (the inheritance linker passes a
    # one-element list holding the edge's own source) carries no more than the
    # pair, so the test is ``issubset``, not equality.
    #
    # Every linker site whose value restates only its endpoints DECLARES why
    # in the source (enforced by test_edge_derived_from.py, INV-rukor) — honest
    # (a containment edge is decided by parent and child alone), or a known
    # gap marked ``incomplete``. The reader still sees only the value, so the
    # message says what was recorded, not that nothing else existed.
    endpoints = {edge_dict.get("src"), edge_dict.get("dst")}
    if set(derived_from) <= endpoints:
        print(
            "      (derivation chain names only this edge's own endpoints — "
            "no consumed input beyond them was recorded)"
        )
        return
    resolved = []
    for sym_id in derived_from:
        node = nodes_by_id.get(sym_id)
        if node:
            resolved.append(f"{node.get('name', sym_id)} ({node.get('kind', '?')})")
        else:
            resolved.append(sym_id)
    print(f"      Derived from: {', '.join(resolved)}")


@_restores_declaration
def cmd_explain(args: argparse.Namespace) -> int:
    """Explain a symbol with its callers and callees."""
    repo_root = Path(args.path).resolve()

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges = behavior_map.get("edges", [])

    # Field-presence guard (WI-dazob). A substrate emitted by a different schema
    # version may legitimately lack consumer fields (supply_chain, origin,
    # docstring) that this renderer reads — which otherwise looks identical to a
    # symbol for which the field is genuinely inapplicable. Signal the schema
    # drift once so a consumer diffing explain output can tell "code changed"
    # from "substrate schema changed". Gated on the version (not per-node
    # absence, which would false-fire on nearly every real symbol).
    from ..schema import SCHEMA_VERSION

    substrate_version = behavior_map.get("schema_version")
    if substrate_version is not None and substrate_version != SCHEMA_VERSION:
        print(
            f"Warning: substrate schema_version {substrate_version!r} differs "
            f"from this build's {SCHEMA_VERSION!r}; consumer fields "
            f"(supply_chain, origin, docstring) may be absent due to schema "
            f"drift rather than genuine inapplicability.",
            file=sys.stderr,
        )

    # Build lookup tables
    nodes_by_id = {n["id"]: n for n in nodes}

    # Compute in-degree for sorting callers/callees by importance
    in_degree: dict[str, int] = {n["id"]: 0 for n in nodes}
    for edge in edges:
        dst = edge.get("dst", "")
        if dst in in_degree:
            in_degree[dst] += 1

    # Get flags
    exclude_tests = getattr(args, "exclude_tests", False)
    with_source = getattr(args, "with_source", False)
    token_budget = getattr(args, "tokens", None)
    show_provenance = getattr(args, "provenance", False)
    # Disambiguation / bounding flags (parity with `symbols`; WI-nanut).
    language_filter = getattr(args, "language", None)
    file_filter = getattr(args, "file", None)
    first_only = getattr(args, "first", False)
    section_limit = getattr(args, "limit", None)

    # Restrict the *matching* pool (not the graph) by language/file so
    # a spec that would be ambiguous across the whole map can be pinned to one
    # symbol. The full `nodes`/`nodes_by_id`/`in_degree` still back the
    # caller/callee display — filtering the match pool, like find_entry_nodes.
    match_pool = nodes
    if language_filter:
        match_pool = [
            n for n in match_pool if n.get("language") == language_filter
        ]
    if file_filter:
        match_pool = [
            n for n in match_pool
            if n.get("path", "").endswith(file_filter)
            or n.get("path", "").endswith("/" + file_filter)
        ]

    # Find matching symbols using priority-based matching (same rules as
    # slice --entry for consistency — WI-gipop).
    # Priority: exact ID → exact path → path suffix → exact name → qualified
    # name → partial name
    spec = args.symbol
    matches = [n for n in match_pool if n.get("id") == spec]
    if not matches:
        matches = [n for n in match_pool if n.get("path") == spec]
    if not matches and ("/" in spec or "\\" in spec):
        matches = [
            n for n in match_pool
            if n.get("path", "").endswith(spec)
            or n.get("path", "").endswith("/" + spec)
        ]
    if not matches:
        matches = [n for n in match_pool if n.get("name") == spec]
    if not matches:
        matches = [
            n for n in match_pool if qualified_name_ends_with(n.get("qualified_name"), spec)
        ]
    if not matches:
        # Case-insensitive name match (NOT present in slice's find_entry_nodes;
        # kept here deliberately, WI-dazob).
        pattern = spec.lower()
        matches = [n for n in match_pool if n.get("name", "").lower() == pattern]
    if not matches:
        # Partial name match (contains)
        matches = [n for n in match_pool if spec in n.get("name", "")]

    if not matches:
        print(f"Error: No symbol found matching '{args.symbol}'", file=sys.stderr)
        return 1

    # Enforce the SAME ambiguity policy as `slice` — a name-based spec
    # resolving to symbols in >1 file is ambiguous (INV-nogof). `--first` is
    # the opt-in escape that picks the top match; `--language`/`--file`
    # (applied above) narrow the pool so the spec resolves unambiguously.
    #
    # The shared AmbiguousEntryError offers `--language` ONLY when the
    # language axis actually splits the candidates, because suggesting it to
    # an all-python ambiguity sends the user round a loop (WI-kutam). It
    # does not offer `--file` either, and deliberately: THIS command has that
    # flag and `slice` does not, so naming it in a message the two SHARE would
    # be inapplicable advice one command over. The full node ID is the remedy
    # both can act on, and it is always printed.
    # A boundary placeholder (``external_symbol``) yields to a real
    # definition of the name, as in ``slice --entry`` (prefer_definitions).
    matches = prefer_definitions(matches, kind=lambda n: str(n.get("kind", "")))
    if first_only:
        matches = matches[:1]
    else:
        try:
            raise_if_ambiguous(spec, [Symbol.from_dict(n) for n in matches])
        except AmbiguousEntryError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1

    # --limit caps how many sections print for a non-ambiguous
    # multi-match (same-file duplicate definitions); None shows all.
    display_matches = matches if section_limit is None else matches[:section_limit]

    # What follows quotes the repository: names, whole docstrings and, by
    # default, source. Like a sketch, explain is read by language models, so
    # it opens with the sketch's line saying that quoted text is data, not
    # instructions -- the same constant, once, before the first quoted text.
    from ..sketch import QUOTED_TEXT_NOTICE

    print(QUOTED_TEXT_NOTICE)
    print()

    # Agent instruction files (and the files they @-import) are named, never
    # quoted: the sketch's rule, applied to every source dump below.
    from ..agent_instructions import find_instruction_files

    instruction_files = find_instruction_files(repo_root)

    def _held_back_reason(file_path: str) -> Optional[str]:
        rel = file_path
        if os.path.isabs(rel):
            rel = os.path.relpath(rel, repo_root)
        held = instruction_files.get(Path(rel).as_posix())
        return None if held is None else held.reason()

    def _quotable_source(file_path: str, start: int, end: int) -> Optional[str]:
        if _held_back_reason(file_path) is not None:
            return None
        return _extract_source_lines(repo_root, file_path, start, end)

    # Display each match
    for i, node in enumerate(display_matches):
        if i > 0:
            print("\n" + "=" * 60 + "\n")

        symbol_id = node.get("id", "")
        name = node.get("name", "")
        kind = node.get("kind", "")
        lang = node.get("language", "")
        path = node.get("path", "")
        span = node.get("span") or {}
        start_line = span.get("start_line", 0)
        end_line = span.get("end_line", 0)

        print(f"{name} ({kind})")
        print(f"  Location: {path}:{start_line}-{end_line}")
        print(f"  Language: {lang}")

        # Surface the captured docstring (the human-written intent) so
        # `explain` reports what a symbol is for (WI-kipod), not only its
        # location, metrics, and call graph. Absent for symbols the
        # analyzer captured no doc comment for.
        docstring = node.get("docstring")
        if docstring and _held_back_reason(path) is None:
            print(f"  Docstring: {docstring}")

        # Show origin passes (PROV wasAttributedTo)
        node_origin = node.get("origin")
        if node_origin:
            if isinstance(node_origin, list):
                print(f"  Origin: {', '.join(node_origin)}")
            else:
                print(f"  Origin: {node_origin}")

        # What an interface definition says of who may call it
        access = (node.get("meta") or {}).get("access_attributes")
        if access:
            print(f"  Access: [{', '.join(access)}]")

        # Show complexity and LOC if available
        complexity = node.get("cyclomatic_complexity")
        loc = node.get("line_span")
        if complexity is not None or loc is not None:
            metrics = []
            if complexity is not None:
                metrics.append(f"complexity: {complexity}")
            if loc is not None:
                metrics.append(f"lines: {loc}")
            print(f"  Metrics: {', '.join(metrics)}")

        # Show supply chain info if available
        supply_chain = node.get("supply_chain", {})
        if supply_chain:
            tier_name = supply_chain.get("tier_name", "")
            reason = supply_chain.get("reason", "")
            if tier_name:
                sc_info = tier_name
                if reason:
                    sc_info += f" ({reason})"
                print(f"  Supply chain: {sc_info}")

        # Track sources shown for deduplication in with_source mode
        sources_shown: set[str] = set()
        tokens_used = 0

        # Defer all source dumps until after the call-graph
        # summaries print so 'Called by' / 'Calls' appear at the top of
        # the output rather than after hundreds of source lines. The
        # queried-symbol source is precomputed here and printed below
        # the two summaries. (WI-dubum)
        queried_symbol_source: Optional[str] = None
        queried_symbol_source_tokens = 0
        if with_source:
            queried_symbol_source = _quotable_source(path, start_line, end_line)
            if queried_symbol_source:
                queried_symbol_source_tokens = _estimate_tokens(queried_symbol_source)
                # Queried symbol is always shown; reserve its tokens.
                tokens_used += queried_symbol_source_tokens
                sources_shown.add(symbol_id)

        # Find callers (edges where dst = this symbol)
        # Tuple: (in_degree, name, path, line, src_id, src_node, edge_type, edge_dict)
        callers: list[tuple[int, str, str, int, str, Optional[Dict[str, Any]], str, Dict[str, Any]]] = []
        for edge in edges:
            if edge.get("dst") == symbol_id:
                src_id = edge.get("src", "")
                src_node = nodes_by_id.get(src_id)
                src_name = _format_symbol_display_name(src_node, src_id)
                # Extract path from node, or fall back to parsing the symbol ID
                src_path = (
                    src_node.get("path", "")
                    if src_node
                    else _extract_path_from_symbol_id(src_id)
                )
                # Skip test files if --exclude-tests
                if exclude_tests and _is_test_node(src_path, src_node.get("meta") if src_node else None):
                    continue
                src_line = edge.get("line", 0)
                src_in_degree = in_degree.get(src_id, 0)
                edge_type = edge.get("type", "")
                callers.append((src_in_degree, src_name, src_path, src_line, src_id, src_node, edge_type, edge))

        # Sort callers by in-degree (descending), then by name for stability
        callers.sort(key=lambda x: (-x[0], x[1]))

        # Find callees (edges where src = this symbol)
        # Tuple: (in_degree, name, path, line, dst_id, dst_node, edge_type, edge_dict)
        callees: list[tuple[int, str, str, int, str, Optional[Dict[str, Any]], str, Dict[str, Any]]] = []
        for edge in edges:
            if edge.get("src") == symbol_id:
                dst_id = edge.get("dst", "")
                dst_node = nodes_by_id.get(dst_id)
                dst_name = _format_symbol_display_name(dst_node, dst_id)
                # Extract path from node, or fall back to parsing the symbol ID
                dst_path = (
                    dst_node.get("path", "")
                    if dst_node
                    else _extract_path_from_symbol_id(dst_id)
                )
                # Skip test files if --exclude-tests
                if exclude_tests and _is_test_node(dst_path, dst_node.get("meta") if dst_node else None):
                    continue
                edge_line = edge.get("line", 0)
                dst_in_degree = in_degree.get(dst_id, 0)
                edge_type = edge.get("type", "")
                callees.append((dst_in_degree, dst_name, dst_path, edge_line, dst_id, dst_node, edge_type, edge))

        # Sort callees by in-degree (descending), then by name for stability
        callees.sort(key=lambda x: (-x[0], x[1]))

        # In with_source mode, prepare all source items first for budget calculation
        # Each item: (in_degree, symbol_id, display_name, path, start, end, is_module_level, source, tokens)
        caller_source_items: list[tuple[int, str, str, str, int, int, bool, str, int]] = []
        callee_source_items: list[tuple[int, str, str, str, int, int, bool, str, int]] = []

        if with_source:
            # Track IDs added to caller list for deduplication
            caller_ids_added: set[str] = set()

            # Prepare caller source items
            for caller_in_degree, caller_name, caller_path, caller_line, caller_id, caller_node, _et, _ed in callers:
                if caller_id in sources_shown:
                    continue
                is_module_level = (
                    caller_node is not None and caller_node.get("kind") == "file"
                ) or caller_id.endswith(":file:file")

                if is_module_level:
                    start, end = caller_line, caller_line
                elif caller_node:
                    caller_span = caller_node.get("span") or {}
                    start = caller_span.get("start_line", 0)
                    end = caller_span.get("end_line", 0)
                    if not (start and end):  # pragma: no cover
                        continue
                else:  # pragma: no cover
                    continue

                source = _quotable_source(caller_path, start, end)
                if source:
                    tokens = _estimate_tokens(source)
                    caller_source_items.append((
                        caller_in_degree, caller_id, caller_name, caller_path,
                        start, end, is_module_level, source, tokens
                    ))
                    caller_ids_added.add(caller_id)

            # Prepare callee source items (skip if already in caller list)
            for callee_in_degree, callee_name, callee_path, callee_line, callee_id, callee_node, _et, _ed in callees:
                if callee_id in sources_shown or callee_id in caller_ids_added:
                    continue
                is_module_level = (
                    callee_node is not None and callee_node.get("kind") == "file"
                ) or callee_id.endswith(":file:file")

                if is_module_level:
                    start, end = callee_line, callee_line
                elif callee_node:
                    callee_span = callee_node.get("span") or {}
                    start = callee_span.get("start_line", 0)
                    end = callee_span.get("end_line", 0)
                    if not (start and end):  # pragma: no cover
                        continue
                else:  # pragma: no cover
                    continue

                source = _quotable_source(callee_path, start, end)
                if source:
                    tokens = _estimate_tokens(source)
                    callee_source_items.append((
                        callee_in_degree, callee_id, callee_name, callee_path,
                        start, end, is_module_level, source, tokens
                    ))

            # Determine which items to show based on budget
            # Omission order: module-level first, then ascending in-degree (least important first)
            all_items = caller_source_items + callee_source_items
            items_to_show: set[str] = set()  # symbol IDs to show

            if token_budget is None:
                # No budget - show all
                items_to_show = {item[1] for item in all_items}
            else:
                remaining_budget = token_budget - tokens_used
                total_tokens = sum(item[8] for item in all_items)

                if total_tokens <= remaining_budget:
                    # All fit - show all
                    items_to_show = {item[1] for item in all_items}
                else:
                    # Need to omit some. Start with all items, then omit one at a time
                    # in omission order until we fit in budget.
                    # Omission order: module-level first, then ascending in-degree
                    items_to_show = {item[1] for item in all_items}
                    current_total = total_tokens

                    sorted_for_omission = sorted(
                        all_items,
                        key=lambda x: (not x[6], x[0])  # module-level first, then in-degree asc
                    )

                    for item in sorted_for_omission:
                        if current_total <= remaining_budget:
                            break
                        # Omit this item
                        items_to_show.discard(item[1])
                        current_total -= item[8]

        # Print both summaries before any source dumps so the call-graph
        # signal isn't buried beneath hundreds of lines of source code.
        # Display incoming/outgoing summaries, partitioned by edge type so each
        # section label matches its entries' relationship (INV-rarol).
        print()
        _render_explain_edge_sections(
            callers, "in", "Called by", show_provenance, nodes_by_id)
        print()
        _render_explain_edge_sections(
            callees, "out", "Calls", show_provenance, nodes_by_id)

        # Now print all source dumps (queried symbol → callers → callees)
        # after both summaries.
        if with_source:
            held_reason = _held_back_reason(path)
            if held_reason is not None:
                print(
                    f"\n  [Source held back: {path} is an agent instruction file "
                    f"({held_reason})]"
                )
            elif queried_symbol_source:
                print(f"\n  Source ({path}:{start_line}-{end_line}):")
                for line in queried_symbol_source.splitlines():
                    print(f"    {line}")
            else:
                print(f"\n  [Source unavailable: {path}]")

        # Show caller sources (after both summaries)
        if with_source and caller_source_items:
            caller_module_omitted = 0
            caller_regular_omitted = 0
            for _item_in_degree, item_id, item_name, item_path, item_start, item_end, is_mod, source, _ in caller_source_items:
                if item_id not in items_to_show:
                    if is_mod:
                        caller_module_omitted += 1
                    else:
                        caller_regular_omitted += 1
                    continue

                loc_str = f"{item_path}:{item_start}" if item_start == item_end else f"{item_path}:{item_start}-{item_end}"
                label = "(module level) " if is_mod else ""
                print(f"\n  Source for {item_name} {label}({loc_str}):")
                for line in source.splitlines():
                    print(f"    {line}")
                sources_shown.add(item_id)

            if caller_module_omitted > 0:
                print(f"\n  [{caller_module_omitted} module-level call(s) omitted for brevity]")
            if caller_regular_omitted > 0:
                print(f"\n  [{caller_regular_omitted} caller source(s) omitted for brevity]")

        # Show callee sources (after Calls list)
        if with_source and callee_source_items:
            callee_module_omitted = 0
            callee_regular_omitted = 0
            for _item_in_degree, item_id, item_name, item_path, item_start, item_end, is_mod, source, _ in callee_source_items:
                if item_id not in items_to_show:
                    if is_mod:
                        callee_module_omitted += 1
                    else:
                        callee_regular_omitted += 1
                    continue

                loc_str = f"{item_path}:{item_start}" if item_start == item_end else f"{item_path}:{item_start}-{item_end}"
                label = "(module level) " if is_mod else ""
                print(f"\n  Source for {item_name} {label}({loc_str}):")
                for line in source.splitlines():
                    print(f"    {line}")
                sources_shown.add(item_id)

            if callee_module_omitted > 0:
                print(f"\n  [{callee_module_omitted} module-level call(s) omitted for brevity]")
            if callee_regular_omitted > 0:
                print(f"\n  [{callee_regular_omitted} callee source(s) omitted for brevity]")

    # Output summary (always at the end)
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "explain", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
    )
    return 0
