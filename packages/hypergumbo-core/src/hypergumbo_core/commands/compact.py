# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo compact``: the compact projection of a survey.
"""
import argparse
import json
import sys
from pathlib import Path

from ..compact import CompactConfig, format_compact_behavior_map
from ..ir import Edge, Symbol
from ..safety_zones import user_out_mkdir, user_out_open_json_dump
from .substrate import _load_command_substrate, _restores_declaration


@_restores_declaration
def cmd_compact(args: argparse.Namespace) -> int:
    """Convert a behavior map to compact form with coverage-based truncation.

    Reads an existing behavior map JSON and outputs a compact version with:
    - A connected core by default; ``--no-connectivity`` takes top symbols
      by centrality coverage
    - Summary of omitted symbols (bag-of-words, path patterns, kinds)
    - Induced subgraph edges (only edges between included symbols)

    This is useful for post-processing large behavior maps into LLM-friendly
    formats without re-running the full analysis.
    """
    # Cross-flag numeric coherence (single-flag ranges are enforced by the
    # argparse type= validators). max < min is a configuration error (WI-vusaf).
    if args.max_symbols < args.min_symbols:
        print(
            f"Error: --max-symbols ({args.max_symbols}) must be >= "
            f"--min-symbols ({args.min_symbols})",
            file=sys.stderr,
        )
        return 2

    input_path = Path(args.input).resolve()

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges_data = behavior_map.get("edges", [])

    # Convert to Symbol and Edge objects for compact module
    symbols = [Symbol.from_dict(n) for n in nodes]
    edges = [Edge.from_dict(e) for e in edges_data]

    # Configure compact mode
    config = CompactConfig(
        target_coverage=args.coverage,
        max_symbols=args.max_symbols,
        min_symbols=args.min_symbols,
        # The symbol budget is filled from one GLOBAL ranking, not
        # per-language floors (WI-kolal, D12). language_proportional floors
        # would (a) break --max-symbols containment monotonicity via
        # non-monotonic remainder redistribution and (b) diverge from a
        # global ordering.
        language_proportional=False,
    )

    # Connectivity-aware "connected core" is the DEFAULT for compact;
    # --no-connectivity opts into centrality-ranked selection (WI-zulij;
    # compact departs from D12's centrality-ranked default here). Compact's
    # output is consumed as a GRAPH (its in-tree diagnostic,
    # hypergumbo_diag.analyze_compact, scores it on connected components), and
    # centrality-ranked crops leave far more isolated nodes, more so as the
    # budget grows. sketch keeps
    # centrality-ranked — it is a reading surface, not a graph.
    connectivity_aware = getattr(args, "connectivity", True)

    # Generate compact behavior map
    compact_map = format_compact_behavior_map(
        behavior_map, symbols, edges, config,
        force_include_entrypoints=True,
        connectivity_aware=connectivity_aware,
    )

    # Output
    out_path = Path(args.out).resolve() if args.out else None

    if out_path:
        user_out_mkdir(out_path.parent, parents=True, exist_ok=True)
        user_out_open_json_dump(out_path, compact_map)
        print(f"Compact behavior map written to: {out_path}")
    else:
        print(json.dumps(compact_map, indent=2, sort_keys=True))

    return 0
