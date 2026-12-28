# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo slice``: the subgraph reachable from an entry point.

The walk is :mod:`hypergumbo_core.slice`; this module resolves the entry,
applies the I/O-boundary filter, and writes the result. ``--files`` is a
separate mode with no entry: it lists the files that depend on a list of
changed files, and its walk is ``graph_rows.dependent_files``.
"""
import argparse
import math
import sys
from pathlib import Path
from typing import Any, Dict, List

from ..entrypoints import (
    PROGRAM_START_KINDS,
    builds_go_module_binary,
    detect_entrypoints,
    go_build_ignored,
    path_rank_penalties,
)
from ..ir import Edge, Symbol
from ..paths import is_test_node as _is_test_node
from ..safety_zones import user_out_mkdir, user_out_open_json_dump, user_out_write
from ..slice import AmbiguousEntryError, SliceQuery, rank_slice_nodes, slice_graph
from ..supply_chain import own_package_name
from .io_catalogs import _resolve_io_catalogs
from .output import _print_output_summary, _sanitize_filename_part, add_schema_envelope
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)


def _edge_from_dict(d: Dict[str, Any]) -> Edge:
    """Reconstruct an Edge from its dict representation."""
    return Edge.from_dict(d)


def _handle_files_mode(
    args: argparse.Namespace,
    nodes: List[Symbol],
    edges: List[Edge],
    repo_root: Path,
) -> int:
    """Handle --files mode: find files that depend on changed files.

    This is used for smart test selection. Given a list of changed files,
    finds all symbols in those files, performs reverse slices to find
    dependent code, and outputs the list of dependent file paths.

    Args:
        args: Parsed command-line arguments (needs args.files, args.output)
        nodes: All symbols from the behavior map
        edges: All edges from the behavior map
        repo_root: Repository root path

    Returns:
        0 on success, 1 on error
    """
    from ..graph_rows import dependent_files

    # Read changed files from the input file
    files_path = Path(args.files)
    if not files_path.exists():
        print(f"Error: Files list not found: {args.files}", file=sys.stderr)
        return 1

    changed_files = [
        line.strip()
        for line in files_path.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    if not changed_files:
        print("No changed files in input", file=sys.stderr)
        return 1

    # Edge index for reverse traversal (target -> sources). The walk itself
    # (seeding by path, the hop limit, which file a visit names) is
    # graph_rows.dependent_files, shared with the walk over a STORED graph so
    # the two cannot answer differently.
    reverse_edge_index: Dict[str, List[str]] = {}
    for edge in edges:
        reverse_edge_index.setdefault(edge.dst, []).append(edge.src)
    max_hops = getattr(args, "max_hops", None) or 10  # Generous default for test selection
    output_lines = dependent_files(
        changed_files, [(node.id, node.path) for node in nodes], reverse_edge_index, max_hops)

    # Write output
    output_text = "\n".join(output_lines)
    if output_text:
        output_text += "\n"

    if args.output:
        output_path = Path(args.output)
        user_out_mkdir(output_path.parent, parents=True, exist_ok=True)
        user_out_write(output_path, output_text)
        print(f"[hypergumbo slice --files] Found {len(output_lines)} dependent files")
        print(f"  Output: {output_path}")
    else:
        # Write to stdout
        sys.stdout.write(output_text)

    return 0


def _apply_io_boundary_filter(
    result: Any, nodes: list, edges: list, category: str,
    *, args: argparse.Namespace, repo_root: "Path | None",
) -> int:
    """Filter ``result`` in place to edges reaching the named I/O boundary
    ``category``, computed ephemerally.

    io-boundary is not a persisted field (WI-fakuv / WI-puvun):
    ``compute_boundary_map`` derives it on demand and stamps
    ``meta['io_boundary']`` onto the slice's edges *in memory*. We keep only the
    edges that reach ``category`` -- by :func:`io_boundary.boundaries_of`, the
    same reading ``io-boundaries`` makes, so a call true for two boundaries is
    kept for both (WI-votat) -- plus their endpoint nodes and the slice's entry
    nodes, and return the count of kept edges. This is the slice-scoped,
    on-demand twin of ``hypergumbo io-boundaries``.

    The catalogues come from :func:`_resolve_io_catalogs`, the resolver
    io-boundaries and verify-claims call, so ``slice`` reads the same overlays
    (the user's ``io_primitives.d``, ``config.toml``, an opted-in
    ``.hypergumbo.toml``, ``--io-primitives``), honours
    ``--no-default-overlays``, and prints the same notices (WI-tobit). A bad
    overlay raises :class:`~.io_boundary.IoPrimitiveOverlayError` for
    ``cmd_slice`` to report.
    """
    from ..io_boundary import boundaries_of, compute_boundary_map

    catalogs = _resolve_io_catalogs(
        args, {n.language for n in nodes}, repo_root=repo_root,
    ).catalogs
    slice_edge_ids = set(result.edge_ids)
    slice_edges = [e for e in edges if e.id in slice_edge_ids]
    # Stamps meta['io_boundary'] on slice_edges in place (consumer-time).
    compute_boundary_map(slice_edges, catalogs)
    kept_edge_ids = {
        e.id for e in slice_edges if category in boundaries_of(e.meta)
    }
    keep_nodes = set(result.entry_nodes)
    for edge in slice_edges:
        if edge.id in kept_edge_ids:
            keep_nodes.add(edge.src)
            keep_nodes.add(edge.dst)
    result.edge_ids = {eid for eid in result.edge_ids if eid in kept_edge_ids}
    result.node_ids = {nid for nid in result.node_ids if nid in keep_nodes}
    return len(result.edge_ids)


def _own_go_program_mains(
    entrypoints: List[Any], symbols: Dict[str, Symbol], repo_root: Path,
) -> List[Any]:
    """The program starts that build the repository's own Go binary.

    ``slice --entry auto`` prefers these over every other entry point. A
    repository holds tool mains beside its program (podman's binding
    generator, lazygit's test injector, forgejo's ``build/`` scripts), and
    a tool that calls many functions directly outscores a program whose
    ``main`` is a thin wrapper. What tells them apart is the build, not the
    call graph: Go names a main package's binary after its directory (the
    module root's after the module path), so the binary carrying the root
    go.mod's module name is the repository's own program
    (``entrypoints.builds_go_module_binary``).

    A main counts when it is a program start in production code
    (``path_rank_penalties`` empty), its file is in a build
    (``go_build_ignored`` false), the nearest go.mod above it is the one at
    ``repo_root`` (a nested go.mod is another module, kserve's ``qpext``),
    and its directory builds that module's binary. Empty when there is no
    go.mod at ``repo_root`` or no main matches; the pick is then the
    score's alone.
    """
    module_path = own_package_name(repo_root / "go.mod")
    if module_path is None:
        return []
    own: List[Any] = []
    for ep in entrypoints:
        sym = symbols[ep.symbol_id]
        if (
            ep.kind not in PROGRAM_START_KINDS
            or sym.language != "go"
            or path_rank_penalties(sym)
            or go_build_ignored(sym)
        ):
            continue
        # Node paths are relative to the repository root (the map's contract).
        package_dir = Path(sym.path).parent
        if any(
            (repo_root / d / "go.mod").is_file()
            for d in (package_dir, *package_dir.parents) if d != Path(".")
        ):
            continue  # a nested go.mod: another module's binary
        if builds_go_module_binary(
            "" if package_dir == Path(".") else package_dir.as_posix(), module_path,
        ):
            own.append(ep)
    return own


@_restores_declaration
def cmd_slice(args: argparse.Namespace) -> int:
    """Execute the slice command."""
    path_arg = Path(args.path).resolve()
    out_path_arg = args.out  # None when --out omitted → auto-name (INV-fapid)

    # Smart detection: if path is a .json file, treat it as --input automatically
    # This provides better UX: `hypergumbo slice results.json` just works
    if path_arg.suffix == ".json" and path_arg.is_file() and not args.input:
        args.input = str(path_arg)
        # Use parent directory as repo_root (or cwd if file is in cwd)
        repo_root = path_arg.parent if path_arg.parent != Path.cwd() else Path.cwd()
    else:
        repo_root = path_arg

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    behavior_map = _load_command_substrate(input_path)

    # Reconstruct Symbol and Edge objects from the behavior map
    nodes = [Symbol.from_dict(n) for n in behavior_map.get("nodes", [])]
    edges = [_edge_from_dict(e) for e in behavior_map.get("edges", [])]

    # Handle --files mode: find all files that depend on changed files
    # Used for smart test selection
    if getattr(args, "files", None):
        return _handle_files_mode(args, nodes, edges, repo_root)

    # Handle --list-entries: show detected entrypoints and exit
    if args.list_entries:
        entrypoints = detect_entrypoints(nodes, edges, repo_root=repo_root)

        # Apply --exclude-tests and --max-tier filters to entrypoint list
        # Build lookup from symbol_id to Symbol for filtering
        symbol_lookup: Dict[str, Symbol] = {node.id: node for node in nodes}
        exclude_tests = getattr(args, "exclude_tests", False)
        max_tier = getattr(args, "max_tier", None)

        filtered_entrypoints = []
        for ep in entrypoints:
            sym = symbol_lookup.get(ep.symbol_id)
            if sym is None:
                continue  # pragma: no cover - symbol should exist

            # Filter out test code if --exclude-tests (checks both path and annotations)
            if exclude_tests and sym.path and _is_test_node(sym.path, sym.meta):
                continue  # pragma: no cover - test penalty in detect_entrypoints filters first

            # Filter out entries with tier > max_tier if --max-tier set
            if max_tier is not None and sym.supply_chain_tier > max_tier:
                continue

            filtered_entrypoints.append(ep)

        if not filtered_entrypoints:
            filter_msg = ""
            if exclude_tests:
                filter_msg += " (--exclude-tests active)"
            if max_tier is not None:
                filter_msg += f" (--max-tier {max_tier} active)"
            print(f"[hypergumbo slice] No entrypoints detected{filter_msg}")
        else:
            filter_msg = ""
            if exclude_tests:
                filter_msg += " [excluding tests]"
            if max_tier is not None:
                filter_msg += f" [max-tier {max_tier}]"
            print(f"[hypergumbo slice] Detected {len(filtered_entrypoints)} entrypoint(s){filter_msg}:")
            for ep in filtered_entrypoints:
                print(f"  [{ep.kind.value}] {ep.label} (confidence: {ep.confidence:.2f})")
                print(f"    {ep.symbol_id}")
        _print_output_summary("slice --list-entries", stdout_output=True)
        return 0

    # Handle --entry auto: use detected entrypoints
    entry = args.entry
    if entry == "auto":
        entrypoints = detect_entrypoints(nodes, edges, repo_root=repo_root)

        # Apply --exclude-tests and --max-tier filters to entry candidates
        exclude_tests = getattr(args, "exclude_tests", False)
        max_tier = getattr(args, "max_tier", None)
        if exclude_tests or max_tier is not None:
            symbol_lookup = {node.id: node for node in nodes}
            filtered = []
            for ep in entrypoints:
                sym = symbol_lookup.get(ep.symbol_id)
                if sym is None:
                    continue  # pragma: no cover
                if exclude_tests and sym.path and _is_test_node(sym.path, sym.meta):
                    continue  # pragma: no cover - test penalty in detect_entrypoints filters first
                if max_tier is not None and sym.supply_chain_tier > max_tier:
                    continue
                filtered.append(ep)
            entrypoints = filtered

        if not entrypoints:
            print("Error: No entrypoints detected. Use --entry to specify manually.",
                  file=sys.stderr)
            return 1

        # Score entries by both confidence and graph connectivity
        # Well-connected entries produce richer slices
        edge_src_counts: Dict[str, int] = {}
        for e in edges:
            edge_src_counts[e.src] = edge_src_counts.get(e.src, 0) + 1

        # Program starts are canonical application roots and should be
        # preferred over route handlers that may have more edges but
        # lead to dead ends (route-node edges rather than useful call edges).
        # The same kinds the entry list puts first among ties: the
        # program-start role of the entrypoint-kind registry (a guard-only
        # __main__.py is a root too, WI-tuvun; so is Electron's main script).
        _MAIN_KINDS = PROGRAM_START_KINDS

        auto_symbols: Dict[str, Symbol] = {node.id: node for node in nodes}

        def entry_score(ep: Any) -> float:
            """Score = rank_score * connectivity_boost * kind_boost * path factors.

            connectivity_boost = 1 + log(1 + outgoing_edges)
            kind_boost = 2.0 for a program start, 1.0 otherwise
            path factors = the entry list's own penalties for a test (x 0.1),
            example / utility (x 0.5) or vendored (x 0.3) file
            (``path_rank_penalties``), applied to the WHOLE score.

            In rank_score those penalties act on the base only: the
            connectivity boost is added after them and the score clamps at
            1.0. So a program's main that is a thin wrapper (main -> run)
            sits at 1.0 with two out-edges, while an example main with many
            direct calls climbs back close to it, and a score that
            multiplies by the out-degree again would pick the example.
            Applied to the whole score, the penalty keeps the seed in
            production code whenever production code competes.

            Program starts (``PROGRAM_START_KINDS``, the registry's
            program-start role) get a 2x boost because they are the
            canonical application root.  Route handlers with more edges often point
            to dead-end route nodes rather than useful call chains.

            ADR-0039 ruling 3: keys on rank_score (ranking prominence) — the
            slice auto-entry wants the most prominent entrypoint, not the most
            reliably-detected one.
            """
            out_edges = edge_src_counts.get(ep.symbol_id, 0)
            connectivity_boost = 1 + math.log(1 + out_edges)
            kind_boost = 2.0 if ep.kind in _MAIN_KINDS else 1.0
            score = ep.rank_score * connectivity_boost * kind_boost
            # Entry points are detected from these nodes: the id is there.
            for factor in path_rank_penalties(auto_symbols[ep.symbol_id]):
                score *= factor
            return score

        # The repository's own program first, when its build names one
        # (``_own_go_program_mains``); the score picks among those, or among
        # all entries when there is none.
        own_program = _own_go_program_mains(entrypoints, auto_symbols, repo_root)
        best = max(own_program or entrypoints, key=entry_score)
        entry = best.symbol_id
        out_edges = edge_src_counts.get(entry, 0)
        print(f"[hypergumbo slice] Auto-detected entry: {best.label}")
        print(f"  {entry}")
        if out_edges > 0:
            print(f"  (selected for connectivity: {out_edges} outgoing edges)")

    # Generate output path with entry name when --out is omitted. Keyed on
    # the None default sentinel, NOT the literal "slice.json" string, so an
    # explicit `--out slice.json` is honoured rather than overridden (INV-fapid).
    if out_path_arg is None:
        # Extract short name from entry (e.g., "main" from "python:src/main.py:1-5:main:function")
        entry_parts = entry.split(":")
        short_name = entry_parts[-2] if len(entry_parts) >= 2 else entry_parts[0]
        safe_name = _sanitize_filename_part(short_name)
        # Write to cache dir (like `run`) so slice output doesn't pollute
        # the repo root or bust the results cache via untracked-file hash.
        from ..sketch_embeddings import _get_results_cache_dir

        cache_dir = _get_results_cache_dir(repo_root)
        direction = ".reverse" if args.reverse else ""
        out_path = cache_dir / f"slice.{safe_name}{direction}.json"
    else:
        out_path = Path(out_path_arg)

    # Build slice query
    max_tier = getattr(args, "max_tier", None)
    exclude_utility = getattr(args, "exclude_utility", False)
    hub_threshold_raw = getattr(args, "hub_threshold", 50)
    hub_threshold = hub_threshold_raw if hub_threshold_raw else None
    exclude_imports = getattr(args, "exclude_imports", False)
    # When the user doesn't specify --max-hops, leave it as None (unlimited).
    # max_files and hub_threshold are sufficient to bound slice size; an
    # artificial hop limit only causes the slice to undershoot the file budget.
    max_hops = args.max_hops
    query = SliceQuery(
        entrypoint=entry,
        max_hops=max_hops,
        max_files=args.max_files,
        min_confidence=args.min_confidence,
        exclude_tests=args.exclude_tests,
        exclude_utility=exclude_utility,
        reverse=args.reverse,
        max_tier=max_tier,
        language=args.language,
        hub_threshold=hub_threshold,
        exclude_imports=exclude_imports,
        dataflow=getattr(args, "dataflow", False),
    )

    # Perform slice
    try:
        result = slice_graph(nodes, edges, query)
    except AmbiguousEntryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if not result.entry_nodes:
        print(
            f"Error: No symbol found matching '{query.entrypoint}'",
            file=sys.stderr,
        )
        return 1

    # --io-boundary: ephemerally classify the slice's edges by I/O boundary and
    # keep only those reaching the requested category (WI-fakuv filter half).
    io_boundary_filter = getattr(args, "io_boundary", None)
    if io_boundary_filter is not None:
        from ..io_boundary import KNOWN_IO_BOUNDARIES

        if io_boundary_filter not in KNOWN_IO_BOUNDARIES:
            print(
                f"Error: unknown --io-boundary category '{io_boundary_filter}'. "
                f"Valid: {', '.join(sorted(KNOWN_IO_BOUNDARIES))}",
                file=sys.stderr,
            )
            return 2
        from ..io_boundary import IoPrimitiveOverlayError

        try:
            kept = _apply_io_boundary_filter(
                result, nodes, edges, io_boundary_filter,
                args=args, repo_root=repo_root,
            )
        except IoPrimitiveOverlayError as exc:
            # A bad overlay is bad input, as in io-boundaries: never a slice
            # that silently classified with fewer rows than asked for.
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(
            f"[hypergumbo slice] --io-boundary {io_boundary_filter}: "
            f"{kept} edge(s) reach this boundary"
        )

    # Rank slice nodes by importance (centrality + tier weighting).
    # For reverse slices, downweight test file callers so production callers
    # rank higher — matches the 90% entrypoint penalty (0.1 multiplier).
    test_weight = 0.1 if query.reverse else None
    ranked_node_ids = rank_slice_nodes(
        result, nodes, edges, first_party_priority=True, test_weight=test_weight,
    )

    # Build output with ranked node ordering
    feature_dict = result.to_dict()
    feature_dict["node_ids"] = ranked_node_ids  # Replace with ranked order

    # --group-by-module validation and implied flags
    group_by_module = getattr(args, "group_by_module", False)
    if group_by_module and getattr(args, "flat", False):
        print("Error: --group-by-module cannot be used with --flat", file=sys.stderr)
        return 1

    # --flat and --group-by-module both imply --inline
    use_inline = (
        getattr(args, "inline", False)
        or getattr(args, "flat", False)
        or group_by_module
    )

    # If --inline (or --flat), include full node/edge objects for self-contained output
    if use_inline:
        # Filter nodes and edges from behavior map to include only those in slice
        node_ids_set = set(result.node_ids)
        edge_ids_set = set(result.edge_ids)

        # Build lookup for ordering inline nodes by rank
        node_rank = {nid: i for i, nid in enumerate(ranked_node_ids)}

        # Get inline nodes and sort by rank
        inline_nodes = [
            n for n in behavior_map.get("nodes", [])
            if n.get("id") in node_ids_set
        ]
        inline_nodes.sort(key=lambda n: node_rank.get(n.get("id", ""), 999999))

        feature_dict["edges"] = [
            e for e in behavior_map.get("edges", [])
            if e.get("id") in edge_ids_set
        ]

        if group_by_module:
            # Group nodes by file path
            modules: dict[str, list[dict[str, Any]]] = {}
            for node in inline_nodes:
                path = node.get("path", "<unknown>")
                modules.setdefault(path, []).append(node)

            # Sort modules by best rank (module with highest-ranked node first)
            sorted_modules = dict(sorted(
                modules.items(),
                key=lambda item: node_rank.get(item[1][0].get("id", ""), 999999),
            ))

            feature_dict["modules"] = {
                path: {"node_count": len(mod_nodes), "nodes": mod_nodes}
                for path, mod_nodes in sorted_modules.items()
            }

            # Build module-level edge summary (cross-file only)
            node_to_module = {
                n.get("id", ""): path
                for path, mod_nodes in sorted_modules.items()
                for n in mod_nodes
            }
            module_edge_counts: dict[tuple[str, str], dict[str, Any]] = {}
            for e in feature_dict.get("edges", []):
                src_mod = node_to_module.get(e.get("src", ""))
                dst_mod = node_to_module.get(e.get("dst", ""))
                if src_mod and dst_mod and src_mod != dst_mod:
                    key = (src_mod, dst_mod)
                    if key not in module_edge_counts:
                        module_edge_counts[key] = {"count": 0, "types": set()}
                    module_edge_counts[key]["count"] += 1
                    module_edge_counts[key]["types"].add(e.get("type", ""))
            feature_dict["module_edges"] = [
                {
                    "src_module": s,
                    "dst_module": d,
                    "count": info["count"],
                    "types": sorted(info["types"]),
                }
                for (s, d), info in sorted(module_edge_counts.items())
            ]
        else:
            feature_dict["nodes"] = inline_nodes

    # If --flat, output simple structure (nodes/edges at top level)
    # Otherwise, use standard wrapper structure
    if getattr(args, "flat", False):
        output = {
            "nodes": feature_dict["nodes"],
            "edges": feature_dict["edges"],
        }
    else:
        output = add_schema_envelope(
            {"feature": feature_dict},
            view="slice",
            schema_version=behavior_map.get("schema_version", "0.1.0"),
        )

    # Write output
    user_out_mkdir(out_path.parent, parents=True, exist_ok=True)
    user_out_open_json_dump(out_path, output)

    mode = "reverse" if args.reverse else "forward"
    print(f"[hypergumbo slice] Wrote {mode} slice to {out_path}")
    print(f"  entry: {entry}")
    print(f"  nodes: {len(result.node_ids)}")
    print(f"  edges: {len(result.edge_ids)}")
    if group_by_module:
        print(f"  modules: {len(feature_dict.get('modules', {}))}")
    if result.limits_hit:
        print(f"  limits hit: {', '.join(result.limits_hit)}")
        # The flag alone hides how much the limit cost; print the frontier
        # it stopped (a lower bound -- see slice._limits_detail; WI-mibuj).
        for limit, counts in result.limits_detail.items():
            line = (
                f"    {limit} (cap {counts['cap']}): "
                f"{counts['nodes_omitted']} node(s), "
                f"{counts['edges_omitted']} edge(s), "
                f"{counts['files_omitted']} file(s) omitted at the frontier"
            )
            if "nodes_not_expanded" in counts:
                line += f"; {counts['nodes_not_expanded']} node(s) not expanded"
            print(line)

    # Output summary (always at the end)
    cached_set = {input_path} if was_cached else set()
    # Include generated analysis files + the slice output
    all_artifacts = (generated_files + [input_path, out_path]) if not was_cached else [input_path, out_path]
    _print_output_summary("slice", artifacts=all_artifacts, cached_artifacts=cached_set)

    return 0
