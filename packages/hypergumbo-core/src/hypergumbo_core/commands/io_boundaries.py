# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo io-boundaries``: where a repository's code reaches the outside.

``cmd_io_boundaries`` tags the edges of a survey and prints them by boundary
type or by file, with what could not be traced.
``_rehydrate_io_boundary_edges`` rebuilds a survey's edges for the boundary
classifier; ``verify-claims`` reads them through it too.
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, TYPE_CHECKING

from ..cli_arguments import _reject_unknown_choice
from ..ir import ExternalRef
from ..paths import is_test_node as _is_test_node
from ..supply_chain import collect_first_party_package_names
from .io_catalogs import _resolve_io_catalogs
from .output import _extract_path_from_symbol_id, _read_view_wants_json
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..io_boundary import IoChain


def _rehydrate_io_boundary_edges(raw_edges: list) -> list:
    """Rebuild lightweight edge objects for the consumer-time io-boundary
    classification, preserving ``is_resolved`` + ``dst_ref`` (WI-kumol).

    ``compute_boundary_map`` reads ``edge.dst_ref`` (the structured
    external-target lookup, WI-tihup) and ``edge.meta`` (the ADR-0028 receiver
    gate keys on its call construct); it does not read ``is_resolved``
    (INV-toguh), which is kept so the object carries what ``Edge`` does. Both
    CLI commands that load a *persisted* behavior_map — ``io-boundaries`` and
    ``verify-claims`` — must reconstruct these from the serialized edge dict.
    Without ``dst_ref`` the lookup falls back to the dst id's path slot.
    ``is_resolved`` defaults to True and ``dst_ref`` to
    None so an older map lacking the keys classifies as the classifier always
    has for such edges. (The ``slice --io-boundary`` path does not use this
    facade — it operates on real ``Edge`` objects.)
    """
    from dataclasses import dataclass as _dc

    @_dc
    class _IoBoundaryEdge:
        src: str
        dst: str
        edge_type: str
        meta: Optional[Dict[str, Any]] = None
        is_resolved: bool = True
        dst_ref: Optional[ExternalRef] = None

    return [
        _IoBoundaryEdge(
            src=e.get("src", ""),
            dst=e.get("dst", ""),
            edge_type=e.get("type", ""),
            meta=dict(e.get("meta", {})) if e.get("meta") else None,
            is_resolved=e.get("is_resolved", True),
            dst_ref=ExternalRef.from_dict(e["dst_ref"]) if e.get("dst_ref") else None,
        )
        for e in raw_edges
    ]


@_restores_declaration
def cmd_io_boundaries(args: argparse.Namespace) -> int:
    """Display I/O boundary map for a repository (ADR-0016).

    Identifies call edges that reach I/O primitives and groups them by
    boundary type: ``fs_read``, ``fs_write``, ``net_send``, ``net_recv``,
    ``subprocess``, ``env_read``, ``host_info_read``, ``env_write``,
    ``ipc_send``, ``ipc_recv``, ``browser_storage_write``,
    ``browser_storage_read``, ``db_read``, ``db_write``, ``process_send``,
    ``logging``, ``navigation_read``, ``command_line_read``, and the
    disclosed-only ``net_listen``, ``ipc_listen``, ``db_compose``,
    ``command_launch`` and ``external_potential``, counted apart from the
    total. ``env_read`` is a
    CONFIGURATION read (environment variables, system properties, argv) and ``host_info_read`` is a host
    DESCRIPTION read (``runtime.GOOS``, ``os.uname``, ``navigator.platform``,
    ``pwd.getpwnam``); they are separate boundaries because each derives a
    different taint label (INV-tutar). Attribute-style primitives
    (``os.environ``, ``sys.argv``) are included via ``module_attr_ref``
    edges. Loads a cached behavior map or auto-runs analysis if needed.

    A ``--boundary`` or ``--primitive`` value that names nothing exits 2: an
    empty map with exit 0 reads as "this repository does no such I/O", which
    a misspelling cannot establish. A boundary type is checked before any
    analysis; a primitive is checked against the rows of the catalogues
    loaded for this repository's languages and the calls in its map (an
    ``external_potential`` call is named by no row).
    """
    repo_root = Path(args.path).resolve()

    boundary_filter = getattr(args, "boundary", None)
    if boundary_filter is not None:
        from ..io_boundary import KNOWN_IO_BOUNDARIES

        rejected = _reject_unknown_choice(
            boundary_filter, KNOWN_IO_BOUNDARIES,
            subcommand="io-boundaries", noun="I/O boundary type (--boundary)",
            list_valid=True,
        )
        if rejected is not None:
            return rejected

    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=getattr(args, "input", None),
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    behavior_map = _load_command_substrate(input_path)
    raw_edges = behavior_map.get("edges", [])

    # Build lightweight edge objects for the tagging pass. Carry meta +
    # dst_ref so the ADR-0028 receiver gate / dst_ref lookup fire (WI-kumol).
    edges = _rehydrate_io_boundary_edges(raw_edges)

    # Detect languages in the graph
    from ..io_boundary import IoPrimitiveOverlayError, compute_boundary_map

    languages = {
        node.get("language") for node in behavior_map.get("nodes", [])
    } - {None, ""}

    # One resolver for every view (WI-tobit). Unsupported languages (no
    # catalog) are tracked apart from supported-but-zero-matches ones, so
    # "zero I/O detected" isn't silently indistinguishable from "language has
    # no catalog at all" (INV-javam).
    try:
        resolved = _resolve_io_catalogs(args, languages, repo_root=repo_root)
    except IoPrimitiveOverlayError as exc:
        # A bad overlay is NOT "no extra primitives" — that would read as a
        # clean repo. Fail loudly, like a bad --taint-sources path does.
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    catalogs = resolved.catalogs
    unsupported_languages = resolved.unsupported

    # Extract entrypoint IDs for reverse-trace
    entrypoint_ids = {
        ep.get("symbol_id", ep.get("node_id", ""))
        for ep in behavior_map.get("entrypoints", [])
    }

    # Build node lookup for human-readable caller names AND for IoChain
    # tier surfacing — passing nodes_by_id into compute_boundary_map lets
    # each chain carry its dst's supply_chain.tier so verify-claims /
    # sketch / external consumers can distinguish "first-party calls
    # first-party I/O" from "first-party calls tier-3 wrapper that may
    # reach the network" without per-library catalog growth.
    nodes_by_id: Dict[str, Any] = {n["id"]: n for n in behavior_map.get("nodes", [])}

    # Compute boundary map with entrypoint tracing AND tier lookup
    bmap = compute_boundary_map(
        edges, catalogs,
        entrypoint_ids=entrypoint_ids or None,
        nodes_by_id=nodes_by_id,
        # The names this repo publishes itself under (INV-vivok), so an
        # unresolved call into one is listed as the repository's own, by the
        # predicate verify-claims suppresses it by (WI-tobit).
        first_party_packages=collect_first_party_package_names(repo_root),
    )

    # Apply boundary/primitive/exclude-tests filters
    primitive_filter = getattr(args, "primitive", None)
    if primitive_filter:
        rejected = _reject_unknown_choice(
            primitive_filter,
            frozenset(
                p.qualified_name
                for catalog in catalogs.values() for p in catalog.primitives
            ) | frozenset(
                c.primitive for e in bmap.entries.values() for c in e.chains
            ),
            subcommand="io-boundaries",
            noun="I/O primitive (--primitive) in the catalogues loaded for "
                 "this repository or among its calls",
        )
        if rejected is not None:
            return rejected
    # Production-only is the default (WI-sifif). Tests can opt in to showing
    # everything by overriding exclude_tests=False; CLI users do the same via
    # --include-tests.
    exclude_tests = getattr(args, "exclude_tests", True)

    from ..io_boundary import (
        BoundaryMapEntry,
        _build_reverse_graph,
        compute_leaf_rollups,
    )

    # When the filter path rebuilds BoundaryMapEntry it must also recompute
    # the leaf-caller roll-ups (WI-rubir, WI-darad) for the surviving
    # chain subset; otherwise leaf_callers / entry_points_per_leaf are
    # silently dropped (they default to empty on the dataclass), and
    # because exclude_tests=True is the default, every normal CLI
    # invocation hits this path.
    reverse_graph_for_filter: Optional[Dict[str, set[str]]] = None

    def _ensure_reverse_graph() -> Dict[str, set[str]]:
        nonlocal reverse_graph_for_filter
        if reverse_graph_for_filter is None:
            reverse_graph_for_filter = _build_reverse_graph(edges)
        return reverse_graph_for_filter

    def _is_test_chain(chain: Any) -> bool:
        src_node = nodes_by_id.get(chain.io_edge_src)
        if src_node:
            return _is_test_node(src_node.get("path", ""), src_node.get("meta"))
        return False

    # The calls whose I/O is UNKNOWN because their source was not analysed
    # (WI-pogar, ADR-0016 §7). Taken from the UNFILTERED bucket on purpose --
    # ``--boundary net_send`` asks about network sends, and an untraced call
    # may be one, so the disclosure must not vanish with the bucket it lives
    # in. Only the test filter applies: a test's untraced call is not a
    # production one, the same rule every chain here follows.
    untraced_chains = [
        c for c in (
            bmap.entries["external_potential"].chains
            if "external_potential" in bmap.entries else []
        )
        if not (exclude_tests and _is_test_chain(c))
    ]

    filtered_entries: Dict[str, BoundaryMapEntry] = {}
    for btype, entry in bmap.entries.items():
        if boundary_filter and btype != boundary_filter:
            continue

        chains = entry.chains

        # Filter by primitive
        if primitive_filter:
            chains = [c for c in chains if c.primitive == primitive_filter]

        # Filter out chains where the source symbol is in a test file
        if exclude_tests:
            chains = [c for c in chains if not _is_test_chain(c)]

        if not chains and (primitive_filter or exclude_tests):
            continue

        if primitive_filter or exclude_tests:
            leaf_callers, entry_points_per_leaf = compute_leaf_rollups(
                chains,
                _ensure_reverse_graph(),
                entrypoint_ids or None,
            )
            filtered_entries[btype] = BoundaryMapEntry(
                boundary=entry.boundary,
                chains=chains,
                entry_points=sorted({ep for c in chains for ep in c.entry_points}),
                primitives_used=sorted({c.primitive for c in chains}),
                leaf_callers=leaf_callers,
                entry_points_per_leaf=entry_points_per_leaf,
            )
        else:
            filtered_entries[btype] = entry

    # Output
    if _read_view_wants_json(args):
        if boundary_filter or primitive_filter or exclude_tests:
            from ..io_boundary import (
                IO_BOUNDARIES_SCHEMA_VERSION,
                _DISCLOSED_ONLY_BOUNDARIES,
                disclosed_chain_count,
                untraced_modules,
            )

            # total_io_edges is the real/verified surface (excl
            # external_potential AND command_launch); both are disclosed
            # separately — same split as BoundaryMap.to_dict so the filtered
            # and unfiltered JSON paths agree (INV-pubom, WI-huhit, WI-foduh,
            # WI-javoh).
            filtered_total = sum(
                len(e.chains)
                for k, e in filtered_entries.items()
                if k not in _DISCLOSED_ONLY_BOUNDARIES
            )
            # ADR-0049. THIS PATH REBUILDS THE ENVELOPE BY HAND, so a new
            # disclosed-only bucket has to be added in BOTH homes or the two
            # JSON paths disagree (INV-pubom); the envelope key-lock test
            # catches that drift. The count itself
            # comes from the one helper ``BoundaryMap`` uses (WI-fasap).
            output = {
                # Pin the io-boundaries envelope schema_version on
                # the filtered path too; the unfiltered path inherits it
                # from ``BoundaryMap.to_dict``.
                "schema_version": IO_BOUNDARIES_SCHEMA_VERSION,
                "total_io_edges": filtered_total,
                "external_potential_edges": disclosed_chain_count(
                    filtered_entries, "external_potential"),
                "command_launch_edges": disclosed_chain_count(
                    filtered_entries, "command_launch"),
                "net_listen_edges": disclosed_chain_count(
                    filtered_entries, "net_listen"),
                "db_compose_edges": disclosed_chain_count(
                    filtered_entries, "db_compose"),
                "ipc_listen_edges": disclosed_chain_count(
                    filtered_entries, "ipc_listen"),
                # From ``untraced_chains``, not ``filtered_entries`` -- see
                # where that list is built (WI-pogar).
                "untraced_modules": untraced_modules(untraced_chains),
                "boundaries": {
                    k: v.to_dict() for k, v in sorted(filtered_entries.items())
                },
            }
        else:
            output = bmap.to_dict()
        # Expose the unsupported-language signal to programmatic consumers
        # (INV-javam). Empty list when every detected language has a catalog.
        output["unsupported_languages"] = unsupported_languages
        print(json.dumps(output, indent=2, sort_keys=True))
        return 0

    # Text-output suppression of the `external_potential` bucket (WI-mibag).
    # The bucket can dominate on large repos (nearly every chain) and drown
    # out the per-primitive signal —
    # but it remains useful, so JSON callers still get everything and
    # users can opt back in via `--show-external-potential` or by
    # targeting the bucket with `--boundary external_potential`.
    show_ep = getattr(args, "show_external_potential", False)
    ep_targeted = (boundary_filter == "external_potential")
    display_entries = filtered_entries
    if not show_ep and not ep_targeted and "external_potential" in filtered_entries:
        display_entries = {
            k: v for k, v in filtered_entries.items()
            if k != "external_potential"
        }

    if not display_entries and untraced_chains:
        # "No I/O boundary calls detected." over a call whose source was never
        # read is the "no I/O" ADR-0016 §7 forbids (WI-pogar). Say what is true:
        # nothing was CLASSIFIED, and the disclosure below says what is unknown.
        print("No classified I/O boundary calls detected.")
    elif getattr(args, "by_file", False):
        _print_io_boundaries_by_file(display_entries, nodes_by_id, repo_root)
    else:
        _print_io_boundaries_by_type(display_entries, nodes_by_id, bmap, repo_root)
    if untraced_chains:
        _print_untraced_disclosure(
            untraced_chains,
            bucket_shown="external_potential" in display_entries,
        )
    _print_unsupported_languages_notice(unsupported_languages)
    from ..library_signatures import community_type_note, tokens_in
    for line in community_type_note(tokens_in(nodes_by_id)):
        print(line)

    return 0


#: How the untraced disclosure names each ``untraced_modules`` group.
_UNTRACED_GROUP_LABELS: tuple[tuple[str, str], ...] = (
    ("third_party", "untraced dependency"),
    ("unknown", "dependency or runtime module (this language's standard "
                "library is not enumerated)"),
    ("stdlib", "standard-library module the catalogue has not enumerated"),
)
#: The ``first_party`` group's line (WI-tobit): printed apart, because these
#: calls are not into unanalysed source and verify-claims does not count them.
_UNTRACED_FIRST_PARTY_LABEL = (
    "the repository's own module, reached by a call the analysis did not "
    "resolve (not counted above, nor by verify-claims)"
)


def _print_untraced_disclosure(
    untraced_chains: list[Any], *, bucket_shown: bool,
) -> None:
    """Say that calls into unanalysed source have UNKNOWN I/O (WI-pogar).

    ADR-0016 §7: installed dependency source is not parsed by default, so a
    chain into it stops at a boundary stub, and the absence of a chain there is
    not the absence of I/O. These calls are the ``external_potential`` bucket,
    and this notice says what that bucket means rather than only that it
    holds unclassified calls into named external modules.

    Modules are grouped by the ``dst_ecosystem`` stamp so a dependency (the
    ``--trace-deps`` / overlay errand) is not confused with a runtime module
    the catalogue has not enumerated (a catalogue errand); where the language
    enumerates no standard library hypergumbo says it cannot tell. Printed
    whenever the population is non-empty, whatever ``--boundary`` or
    ``--primitive`` asked about.
    """
    from ..io_boundary import (
        ECOSYSTEM_THIRD_PARTY,
        ECOSYSTEM_UNKNOWN,
        UNTRACED_FIRST_PARTY,
        untraced_modules,
    )
    from ..verify_claims import _render_capped_names

    groups = untraced_modules(untraced_chains)
    n_calls = sum(1 for c in untraced_chains if not c.first_party)
    n_modules = sum(len(groups[key]) for key, _ in _UNTRACED_GROUP_LABELS)
    if n_calls:
        print(
            f"  I/O unknown: {n_calls} call(s) into {n_modules} "
            f"module(s) whose source was not analysed and that no catalogue "
            f"row classifies (the external_potential bucket, excluded from the "
            f"headline total) -- untraced, NOT evidence of no I/O.",
        )
    for key, label in _UNTRACED_GROUP_LABELS:
        if groups[key]:
            print(f"    {label}: {_render_capped_names(groups[key])}")
    if groups[UNTRACED_FIRST_PARTY]:
        print(
            f"  {_UNTRACED_FIRST_PARTY_LABEL}: "
            f"{_render_capped_names(groups[UNTRACED_FIRST_PARTY])}",
        )
    # The pointer to the listing goes with the I/O-unknown headline: when
    # every untraced call is into the repository's own code there is no
    # unknown I/O call to list, and the first-party line already names the
    # modules (WI-tobit).
    hint = (
        "" if bucket_shown or not n_calls else
        " Pass --show-external-potential to list the call sites (or use "
        "--boundary external_potential)."
    )
    dependency_note = (
        " Installed dependency source is not traced by default; "
        "set trace_deps = [\"<pkg>\", ...] (or \"all\") in the "
        "configuration to trace it, or classify these calls with an "
        "--io-primitives overlay."
        if groups[ECOSYSTEM_THIRD_PARTY] or groups[ECOSYSTEM_UNKNOWN] else ""
    )
    if hint or dependency_note:
        print(f"  {(dependency_note + hint).strip()}")


def _print_unsupported_languages_notice(
    unsupported_languages: list[str],
) -> None:
    """Emit an explicit notice when the repo contains languages with no I/O
    primitive catalog (INV-javam).

    Without this, the human-readable output for an unsupported language
    is indistinguishable from a genuinely I/O-free codebase — and
    downstream taint-flow trivially passes every claim on those
    languages (false security confidence). The notice runs to stderr so
    piping the boundary report to a file / grep / jq is unaffected.
    """
    if not unsupported_languages:
        return
    langs = ", ".join(unsupported_languages)
    print(
        f"\nNote: no I/O primitive catalog for language(s): {langs}. "
        "Zero boundaries reported for these languages does NOT mean "
        "the code is I/O-free — it means hypergumbo cannot detect I/O "
        "for this language yet.",
        file=sys.stderr,
    )


def _format_io_caller(
    symbol_id: str,
    nodes_by_id: Dict[str, Any],
    repo_root: Optional[Path] = None,
) -> str:
    """Format a symbol ID into a readable 'name (file:line)' string.

    Looks up the symbol in the node index for structured data; falls back
    to parsing the symbol ID string directly.
    """
    node = nodes_by_id.get(symbol_id)
    if node:
        name = node.get("name", "?")
        fpath = node.get("path", "")
        line = (node.get("span") or {}).get("start_line", "")
        display_path = _relativize(fpath, repo_root)
        if display_path and line:
            return f"{name} ({display_path}:{line})"
        if display_path:
            return f"{name} ({display_path})"
        return name

    # Fallback: parse from symbol ID
    parts = symbol_id.split(":")
    if len(parts) >= 5:
        name = parts[-2]
        raw_path = _extract_path_from_symbol_id(symbol_id)
        display_path = _relativize(raw_path, repo_root) if raw_path else ""
        span = parts[2] if len(parts) >= 3 else ""
        line = span.split("-")[0] if "-" in span else span
        if display_path and line:
            return f"{name} ({display_path}:{line})"
        if display_path:  # pragma: no cover — path extraction requires span pattern
            return f"{name} ({display_path})"
        return name
    return symbol_id


def _relativize(path: str, repo_root: Optional[Path]) -> str:
    """Make a path relative to repo_root if possible, for shorter display."""
    if not path or not repo_root:
        return path
    try:
        return str(Path(path).relative_to(repo_root))
    except ValueError:
        return path


def _print_io_boundaries_by_type(
    entries: Dict[str, Any],
    nodes_by_id: Dict[str, Any],
    bmap: Any,
    repo_root: Path,
) -> None:
    """Print I/O boundaries grouped by boundary type with call-site detail."""
    from ..io_boundary import is_high_risk

    if not entries:
        print("No I/O boundary calls detected.")
        return

    # The headline canonical count is the REAL/verified I/O surface (excl
    # external_potential), matching JSON total_io_edges regardless of
    # --show-external-potential; external_potential is disclosed separately
    # (WI-huhit, WI-foduh).
    total = sum(
        len(e.chains) for k, e in entries.items() if k != "external_potential"
    )
    ep_n = (
        len(entries["external_potential"].chains)
        if "external_potential" in entries
        else 0
    )
    ep_note = (
        f"; +{ep_n} external_potential [unverified, excluded from total]"
        if ep_n
        else ""
    )
    print(f"I/O Boundary Map ({total} boundary calls{ep_note})\n")

    for boundary_type in sorted(entries.keys()):
        entry = entries[boundary_type]
        has_risk = any(is_high_risk(c.primitive) for c in entry.chains)
        risk_marker = " [HIGH RISK]" if has_risk else ""
        print(f"  {boundary_type}: {len(entry.chains)} call(s){risk_marker}")

        # Per-primitive counts and call sites
        prim_counts: Dict[str, int] = {}
        chains_by_prim: Dict[str, list["IoChain"]] = {}
        for chain in entry.chains:
            prim_counts[chain.primitive] = prim_counts.get(chain.primitive, 0) + 1
            chains_by_prim.setdefault(chain.primitive, []).append(chain)

        for prim in sorted(prim_counts.keys()):
            count = prim_counts[prim]
            risk_flag = " *** HIGH RISK ***" if is_high_risk(prim) else ""
            # The tier tag describes the boundary destination, not the
            # caller (WI-vumos). Render it on the primitive header line so the
            # referent is unambiguous. All chains hitting the same
            # primitive share the same dst, so we read tier from any one
            # of them.
            prim_tier_tag = ""
            for chain in chains_by_prim[prim]:
                if chain.dst_external_boundary and chain.dst_tier_name:
                    prim_tier_tag = (
                        f"  [tier-{chain.dst_tier} {chain.dst_tier_name}]"
                    )
                    break
            # An unclassified call into dependency source that was not
            # analysed -- its I/O is unknown, not absent (ADR-0016 §7, WI-pogar).
            if any(
                c.boundary == "external_potential"
                and c.dst_ecosystem == "third_party"
                for c in chains_by_prim[prim]
            ):
                prim_tier_tag += "  [untraced dependency]"
            print(f"    {prim} ({count}){risk_flag}{prim_tier_tag}")
            for chain in chains_by_prim[prim]:
                caller = _format_io_caller(chain.io_edge_src, nodes_by_id, repo_root)
                # external_potential chains for in_progress
                # source languages flag the absence-of-catalog-hit as
                # unreliable so the user knows the language's stdlib is
                # not yet provenance-validated. The unreliable flag stays
                # per-caller because it depends on the SOURCE language,
                # not the dst — different callers of the same primitive
                # from different source languages may differ.
                unreliable_tag = (
                    "  [unreliable]"
                    if chain.dst_classification_unreliable
                    else ""
                )
                print(f"      <- {caller}{unreliable_tag}")
                if chain.entry_points:
                    ep_names = [
                        _format_io_caller(ep, nodes_by_id, repo_root)
                        for ep in chain.entry_points
                    ]
                    print(f"         reachable from: {', '.join(ep_names)}")

        if entry.entry_points:
            print(f"    ({len(entry.entry_points)} entry point(s) reach this boundary)")
        print()


def _print_io_boundaries_by_file(
    entries: Dict[str, Any],
    nodes_by_id: Dict[str, Any],
    repo_root: Path,
) -> None:
    """Print I/O boundaries grouped by source file."""
    from collections import defaultdict

    from ..io_boundary import is_high_risk

    if not entries:
        print("No I/O boundary calls detected.")
        return

    # Group all chains by source file
    chains_by_file: Dict[str, list["IoChain"]] = defaultdict(list)
    for entry in entries.values():
        for chain in entry.chains:
            raw_path = _extract_path_from_symbol_id(chain.io_edge_src)
            display_path = _relativize(raw_path, repo_root) if raw_path else "unknown"
            chains_by_file[display_path].append(chain)

    # Canonical count excludes external_potential (matches JSON
    # total_io_edges); external_potential disclosed separately (WI-huhit, WI-foduh).
    total = sum(
        len(e.chains) for k, e in entries.items() if k != "external_potential"
    )
    ep_n = (
        len(entries["external_potential"].chains)
        if "external_potential" in entries
        else 0
    )
    ep_note = (
        f"; +{ep_n} external_potential [unverified, excluded from total]"
        if ep_n
        else ""
    )
    print(f"I/O Boundary Map by File ({total} boundary calls{ep_note})\n")

    for filepath in sorted(chains_by_file.keys()):
        file_chains = chains_by_file[filepath]
        has_risk = any(is_high_risk(c.primitive) for c in file_chains)
        risk_marker = " [HIGH RISK]" if has_risk else ""
        print(f"  {filepath}: {len(file_chains)} call(s){risk_marker}")
        for chain in file_chains:
            caller = _format_io_caller(chain.io_edge_src, nodes_by_id, repo_root)
            risk_flag = " *** HIGH RISK ***" if is_high_risk(chain.primitive) else ""
            print(f"    [{chain.boundary}] {chain.primitive} <- {caller}{risk_flag}")
            if chain.entry_points:
                ep_names = [
                    _format_io_caller(ep, nodes_by_id, repo_root)
                    for ep in chain.entry_points
                ]
                print(f"      reachable from: {', '.join(ep_names)}")
        print()
