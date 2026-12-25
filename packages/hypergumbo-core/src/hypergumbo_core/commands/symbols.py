# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo symbols``: the ranked table of a survey's symbols.
"""
import argparse
import shutil
from pathlib import Path
from typing import Any

from rich.table import Table

from ..edge_types import is_inheritance_edge_record
from ..ir import Edge, Symbol, is_external_boundary
from ..paths import is_test_node as _is_test_node
from ..pipe_console import PipeConsole
from ..ranking import rank_symbols
from ..selection.filters import is_excluded_kind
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


# Default minimum widths for the Symbol and File columns in `cmd_symbols`.
# Roughly twice what Rich's auto-fit picks in narrow (~80-col) hosts like
# Google Colab — wide enough to show full identifiers and short paths
# without ellipsis on common-case content.
_SYMBOLS_DEFAULT_SYMBOL_WIDTH = 60
_SYMBOLS_DEFAULT_FILE_WIDTH = 80
_SYMBOLS_MAX_COL_WIDTH = 1000
# Rich's per-column padding (default (0, 1) => 2 chars * 6 columns) plus a
# small safety margin, added to the DATA-DRIVEN content widths of the four
# inner columns (Kind / In / Out / Deg) to force the console wide enough that
# none is squeezed. A fixed overhead would under-budget the numeric columns
# once In/Deg reach 4 digits, and Rich would proportionally squeeze them into
# "10…" — destroying the rank the `symbols` command exists to surface
# (INV-ripoh).
_SYMBOLS_COLUMN_PADDING = 14


def _symbols_column_config(
    *, col_width: int | None, wrap: bool,
) -> tuple[int, int, str, bool]:
    """Resolve Symbol/File column widths and overflow strategy for ``cmd_symbols``.

    Returns ``(symbol_width, file_width, overflow, no_wrap)``:

    - When ``col_width`` is ``None`` the columns use the wider-than-default
      minimums (60/80) so output stays readable in narrow hosts (Colab).
    - When ``col_width`` is set both columns use it, clamped to
      ``[1, _SYMBOLS_MAX_COL_WIDTH]`` (1000-char sanity bound).
    - ``wrap=True`` switches the overflow strategy to ``"fold"`` (mid-token
      wrap) and disables ``no_wrap``; otherwise content is truncated with
      ``"ellipsis"``.
    """
    if col_width is None:
        symbol_w = _SYMBOLS_DEFAULT_SYMBOL_WIDTH
        file_w = _SYMBOLS_DEFAULT_FILE_WIDTH
    else:
        bounded = max(1, min(col_width, _SYMBOLS_MAX_COL_WIDTH))
        symbol_w = bounded
        file_w = bounded
    overflow = "fold" if wrap else "ellipsis"
    no_wrap = not wrap
    return symbol_w, file_w, overflow, no_wrap


def _symbols_population_line(
    nodes: list[dict[str, Any]],
    ranked_rows: list[tuple[str, str, int, int, int, str, str]],
    hidden_by_kind: int,
) -> str:
    """The population ``symbols`` ranks, said under its table (WI-kojof).

    ``sketch`` ranks only key declarations outside tests and ``compact``
    seeds from the same set, while this table ranks every node of the map a
    kind does not hide, external stand-ins included; the three answer
    "which symbols matter" over three populations, so each says which. The
    line is counts, read off the run, so it cannot drift from the filter:
    the nodes ranked (before ``--limit``), how many of them are external
    stand-ins (:func:`ir.is_external_boundary`), the nodes a kind hides by
    default, and the ones the options given (``--kind``, ``--language``,
    ``--exclude-tests``, ``--max-per-file``) left out."""
    ranked_ids = {row[6] for row in ranked_rows}
    external = sum(
        1 for node in nodes if node["id"] in ranked_ids and is_external_boundary(node)
    )
    by_options = len(nodes) - hidden_by_kind - len(ranked_rows)
    return (
        f"Ranked {len(ranked_rows)} of the map's {len(nodes)} nodes, "
        f"{external} of them external stand-ins; {hidden_by_kind} hidden by "
        f"kind (--kind <kind> lists one), {by_options} left out by the options given."
    )


@_restores_declaration
def cmd_symbols(args: argparse.Namespace) -> int:
    """Display symbol catalog with connectivity information.

    Shows a table of symbols in ``ranking.rank_symbols()`` order, edges below
    confidence 0.5 dropped.  Connectors (symbols with both incoming and
    outgoing edges) rank above pure sinks (high in-degree but low out-degree,
    like error sentinels and no-op stubs).

    Base formula: ``in_degree * (1 + ln(1 + out_degree))``, same as
    ``ranking.compute_centrality()``; pure sinks get 0.5x, then the ranking
    module's damping and dampeners apply.  This prevents trivial stubs with
    100+ in-degree from dominating rankings over genuine architectural hubs.

    Uses Rich for auto-adjusting column widths and proper text wrapping.
    """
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
    edges_raw = behavior_map.get("edges", [])

    # Build node ID set and ID->path mapping for filtering
    node_ids = {n["id"] for n in nodes}
    node_paths: dict[str, str] = {n["id"]: n.get("path", "") for n in nodes}
    node_meta: dict[str, Any] = {n["id"]: n.get("meta") for n in nodes}

    # Check exclude_tests flag before computing degrees
    exclude_tests = getattr(args, "exclude_tests", False)

    # Convert to IR objects for rank_symbols()
    ir_symbols = [Symbol.from_dict(n) for n in nodes]
    ir_edges = [Edge.from_dict(e) for e in edges_raw]

    # Get canonical ranking from rank_symbols().
    # min_edge_confidence=0.5 excludes low-confidence edges (unresolved
    # bare calls, 0.40) that inflate in-degree for common method
    # names via name-collision false positives (e.g. .labels(), .rules()).
    ranked = rank_symbols(ir_symbols, ir_edges, min_edge_confidence=0.5)
    rank_by_id: dict[str, int] = {rs.symbol.id: rs.rank for rs in ranked}

    # Minimum edge confidence for degree *display* counts.
    # Low-confidence edges (unresolved bare calls, 0.40) inflate
    # in-degree for common method names like .Lock(), .get(), .setValue().
    _MIN_EDGE_CONFIDENCE = 0.5

    # Compute in-degree and out-degree for display (In/Out/Deg columns).
    # This filtering is for display counts only — sort order comes from
    # rank_symbols() above.
    in_degree: dict[str, int] = {n["id"]: 0 for n in nodes}
    out_degree: dict[str, int] = {n["id"]: 0 for n in nodes}

    for edge in edges_raw:
        src = edge.get("src", "")
        dst = edge.get("dst", "")

        # Filter low-confidence edges to prevent method name collision
        # artifacts (inflated in-degree on common method names)
        if edge.get("confidence", 1.0) < _MIN_EDGE_CONFIDENCE:
            continue

        # If excluding tests, skip edges involving test files.
        # Inheritance edges are always preserved because they reflect
        # architectural importance of the target (base class / interface /
        # mixin), regardless of where the source lives. The family comes
        # from the registry, so Solidity ``inherits`` and Ruby mixin edges
        # count too, not only ``extends`` / ``implements`` (INV-nosoz).
        if exclude_tests:
            if not is_inheritance_edge_record(edge):
                src_path = node_paths.get(src, _extract_path_from_symbol_id(src))
                dst_path = node_paths.get(dst, _extract_path_from_symbol_id(dst))
                if _is_test_node(src_path, node_meta.get(src)) or _is_test_node(dst_path, node_meta.get(dst)):
                    continue

        if src in node_ids:
            out_degree[src] = out_degree.get(src, 0) + 1
        if dst in node_ids:
            in_degree[dst] = in_degree.get(dst, 0) + 1

    # Build list of symbols with their degrees
    # Tuple: (name, kind, in_degree, out_degree, total_degree, path, node_id)
    symbol_rows: list[tuple[str, str, int, int, int, str, str]] = []
    hidden_by_kind = 0

    for node in nodes:
        node_id = node["id"]
        name = _format_symbol_display_name(node, node_id)
        kind = node.get("kind", "")
        path = node.get("path", "")
        lang = node.get("language", "")
        ind = in_degree.get(node_id, 0)
        outd = out_degree.get(node_id, 0)
        degree = ind + outd

        # Apply filters. Dual-shape predicate: a node whose excluded role is
        # carried as meta.framework_role (kind=function|method, the ADR-0027
        # §"Phase 3" framework_role fold) is excluded the same as one whose
        # kind is that role (WI-jukav).
        #
        # The default silent kind-exclusion (file / variable / CSS
        # kinds / npm packages — low-value for a connectivity table) must NOT
        # override an EXPLICIT `--kind file` / `--kind variable`. Suppress the
        # pre-filter only when the user did not ask for this exact kind; the
        # `--kind` mismatch filter below still hides everything else (WI-sufuh).
        if is_excluded_kind(kind, node.get("meta"), language=lang or None) and not (
            args.kind and kind == args.kind
        ):
            hidden_by_kind += 1
            continue
        if args.kind and kind != args.kind:
            continue
        if args.language and lang != args.language:
            continue
        if exclude_tests and _is_test_node(path, node.get("meta")):
            continue

        symbol_rows.append((name, kind, ind, outd, degree, path, node_id))

    # Sort by canonical rank_symbols() position (lower rank = more important)
    symbol_rows.sort(key=lambda r: (rank_by_id.get(r[6], len(nodes)), r[0]))

    # Apply --max-per-file limit if specified
    max_per_file = getattr(args, "max_per_file", None)
    if max_per_file is not None:
        file_counts: dict[str, int] = {}
        filtered_rows: list[tuple[str, str, int, int, int, str, str]] = []
        for row in symbol_rows:
            path = row[5]
            count = file_counts.get(path, 0)
            if count < max_per_file:
                filtered_rows.append(row)
                file_counts[path] = count + 1
        symbol_rows = filtered_rows

    # Output
    total_count = len(symbol_rows)
    limit = args.limit if not args.all else None

    if limit and total_count > limit:
        display_rows = symbol_rows[:limit]
        omitted = total_count - limit
    else:
        display_rows = symbol_rows
        omitted = 0

    if not display_rows:
        print("No symbols found.")
        print(_symbols_population_line(nodes, symbol_rows, hidden_by_kind))
        cached_set = {input_path} if was_cached else set()
        artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
        _print_output_summary(
            "symbols", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
        )
        return 0

    # Resolve Symbol/File column-width controls. Defaults widen the two
    # text columns so narrow hosts (e.g. Google Colab, where Rich detects
    # ~80 cols) don't squeeze them into ellipsized stubs.
    symbol_width, file_width, overflow, no_wrap_flag = _symbols_column_config(
        col_width=getattr(args, "col_width", None),
        wrap=getattr(args, "wrap", False),
    )

    # Force the console width wide enough to fit Symbol + File at their
    # requested widths plus the four narrow inner columns (Kind / In / Out
    # / Deg) and Rich's per-column padding. In a wider terminal we honor
    # that, so the table can grow naturally; in a narrow terminal (Colab,
    # CI logs) the table overflows the viewport — a horizontal scroll is
    # the correct trade-off when the user has explicitly asked for wide
    # columns.
    detected_width = shutil.get_terminal_size(fallback=(120, 24)).columns
    # Data-driven widths for the four inner columns: each must be at least as
    # wide as its widest cell (or its header), so the required console width
    # reflects the actual values and Rich never squeezes a numeric column into
    # an ellipsis (INV-ripoh). Header labels floor the numeric widths.
    kind_width = max((len(r[1]) for r in display_rows), default=4)
    in_width = max([len("In")] + [len(str(r[2])) for r in display_rows])
    out_width = max([len("Out")] + [len(str(r[3])) for r in display_rows])
    deg_width = max([len("Deg")] + [len(str(r[4])) for r in display_rows])
    required_width = (
        symbol_width + file_width
        + kind_width + in_width + out_width + deg_width
        + _SYMBOLS_COLUMN_PADDING
    )
    # PipeConsole, not rich's Console: a reader leaving the pipe is a
    # BrokenPipeError main() answers with 141, not rich's SystemExit(1).
    console = PipeConsole(width=max(detected_width, required_width))
    table = Table(show_header=True, header_style="bold", box=None)

    table.add_column(
        "Symbol", style="cyan",
        width=symbol_width, no_wrap=no_wrap_flag, overflow=overflow,
    )
    table.add_column("Kind", style="green", min_width=kind_width, no_wrap=True)
    table.add_column("In", justify="right", style="yellow",
                     min_width=in_width, no_wrap=True)
    table.add_column("Out", justify="right", style="yellow",
                     min_width=out_width, no_wrap=True)
    table.add_column("Deg", justify="right", style="bold yellow",
                     min_width=deg_width, no_wrap=True)
    table.add_column(
        "File", style="dim",
        width=file_width, no_wrap=no_wrap_flag, overflow=overflow,
    )

    # Add rows
    for name, kind, ind, outd, degree, path, _nid in display_rows:
        table.add_row(name, kind, str(ind), str(outd), str(degree), path)

    console.print(table)

    # Show omitted message
    if omitted > 0:
        console.print(
            f"\n[dim]{omitted} additional symbols omitted for brevity; "
            "run with --all to show them[/dim]"
        )
    console.print(f"[dim]{_symbols_population_line(nodes, symbol_rows, hidden_by_kind)}[/dim]")

    # Output summary
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "symbols", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
    )
    return 0
