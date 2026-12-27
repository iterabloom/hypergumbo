# SPDX-License-Identifier: AGPL-3.0-or-later
"""Handler slices: the per-route-handler forward slices a survey writes.

``_emit_handler_slices`` writes one slice file per route handler in
``<stem>.slices/`` next to the map, up to the ``--max-handler-slices`` cap, the
map's ``features`` entries, and an index that also lists the handlers over the
cap. Handlers in test files are left out.
"""
import json
from pathlib import Path

from ..ir import Edge, Symbol
from ..paths import is_test_node as _is_test_node
from ..record_dicts import select_dicts
from ..routes import is_route, method_token, route_of
from ..safety_zones import user_out_mkdir, user_out_open_json_dump, user_out_write
from .output import _sanitize_filename_part, add_schema_envelope


# ---------------------------------------------------------------------------
# Handler slices (WI-sihok): per-route-handler forward slices emitted by `survey`
# ---------------------------------------------------------------------------

# Default cap on per-handler forward slices written alongside the behavior
# map. Matches the philosophy of the budget tiers (survey.4k/16k/64k.json):
# bounded output without requiring manual selection. Users with more
# handlers can raise the cap via --max-handler-slices or consult
# <stem>.slices/slice.handler.index.json for the overflow list.
_DEFAULT_MAX_HANDLER_SLICES = 25

# Forward-slice parameters for per-handler slices, matching the top-entry
# forward-slice tuning in scripts/bakeoff-deep (hub threshold: WI-sivun).
_HANDLER_SLICE_MAX_HOPS = 10
_HANDLER_SLICE_MAX_FILES = 200
_HANDLER_SLICE_HUB_THRESHOLD = 100


def _is_route_symbol(symbol: Symbol) -> bool:
    """Return True if the symbol represents a route/handler.

    Delegates to the canonical accessor :func:`hypergumbo_core.routes.is_route`
    (WI-tosul / target-D): a route is either the ADR-0027 marker
    (``meta.framework_role == 'route'``, e.g. Go) or a ``concept == 'route'``
    entry (framework-YAML enrichment, e.g. FastAPI ``@app.get``).
    """
    return is_route(symbol)


def _is_route_marker(symbol: Symbol) -> bool:
    """Return True for a framework-materialized route *marker* node.

    A route marker (``meta.framework_role == "route"``, e.g. an analyzer's
    standalone ``GET:/health:route`` node) is a registration stub with
    essentially no outbound edges — distinct from the concept-enriched
    *function* handler (matched via ``meta.concepts``), which carries the real
    call graph. When both map to the same ``(method, path)`` slice filename,
    preferring the non-marker keeps the informative slice instead of the
    degenerate marker one (INV-nubub).
    """
    return (symbol.meta or {}).get("framework_role") == "route"


def _extract_route_info(symbol: Symbol) -> dict[str, str] | None:
    """Pull (method, path) out of a route symbol's metadata.

    Returns None unless a complete ``(method, path)`` pair is available —
    downstream code uses the return value to decide whether to emit a
    route-qualified filename or a handler-name fallback. Delegates to the
    canonical accessor :func:`hypergumbo_core.routes.route_of` (marker-first:
    framework_role, then concept). The accessor normalizes the ``'WS'`` sentinel into
    ``protocol='websocket'``; this wrapper reconstructs the raw ``'WS'``
    method to preserve its established ``{method, path}`` contract.
    """
    info = route_of(symbol)
    if info is None:
        return None
    method = method_token(info)
    path = info["path"]
    if method and path:
        return {"method": str(method), "path": str(path)}
    return None


def _handler_slice_filename(symbol: Symbol, route_info: dict | None) -> str:
    """Build the filename for a handler slice.

    Preferred form is `slice.handler.<METHOD>.<path-sanitized>.json` when
    route metadata is available — (method, path) is framework-agnostic and
    globally unique in practice, which handler names are not. Falls back to
    `slice.handler.<handler-name>.json` when metadata is incomplete.
    """
    if route_info:
        method = _sanitize_filename_part(
            str(route_info["method"]).upper(), max_len=10
        )
        path_part = _sanitize_filename_part(str(route_info["path"]))
        return f"slice.handler.{method}.{path_part}.json"
    name_part = _sanitize_filename_part(symbol.name or "unnamed")
    return f"slice.handler.{name_part}.json"


def _emit_handler_slices(
    behavior_map: dict,
    all_symbols: list[Symbol],
    all_edges: list[Edge],
    repo_root: Path,
    out_dir: Path,
    max_handler_slices: int = _DEFAULT_MAX_HANDLER_SLICES,
    enabled: bool = True,
) -> list[Path]:
    """Emit one forward slice JSON per detected route handler (WI-sihok).

    Writes up to `max_handler_slices` files named
    `slice.handler.<METHOD>.<path>.json` to `out_dir`, plus a companion
    `slice.handler.index.json` that lists *every* detected handler — the
    emitted ones and any dropped by the cap — so LLM/agent consumers can
    discover what is available and what to re-derive on demand. Returns the
    list of written paths (handler slices + index file).

    Detection matches cmd_routes (concept=route OR meta.framework_role=route) and excludes
    test-file handlers. Handlers are deduplicated by symbol id; when the
    same id is registered under multiple routes, all registrations appear
    in the emitted file's meta.routes list. Slice parameters mirror the
    forward-slice tuning in ``scripts/bakeoff-deep``.

    When `enabled=False`, returns an empty list without touching the
    filesystem — the caller opts out via --no-handler-slices.
    """
    if not enabled:
        return []

    from ..slice import AmbiguousEntryError, SliceQuery, slice_graph

    # Step 1: collect route symbols, excluding test-file handlers. Order is
    # preserved from all_symbols, which run_survey passes in emission order
    # (not ranked), so the cap keeps the first handlers emitted.
    handlers: list[Symbol] = []
    for sym in all_symbols:
        if not _is_route_symbol(sym):
            continue
        if sym.path and _is_test_node(sym.path, sym.meta):
            continue
        handlers.append(sym)

    # Step 2: group by symbol id so a single handler registered under
    # multiple routes emits once with a merged routes list. Preserves the
    # insertion order.
    id_to_routes: dict[str, list[dict]] = {}
    id_order: list[str] = []
    id_to_symbol: dict[str, Symbol] = {}
    for h in handlers:
        if h.id not in id_to_routes:
            id_to_routes[h.id] = []
            id_order.append(h.id)
            id_to_symbol[h.id] = h
        info = _extract_route_info(h)
        if info and info not in id_to_routes[h.id]:
            id_to_routes[h.id].append(info)

    # Step 2b (INV-nubub): collapse distinct ids that resolve to the SAME
    # on-disk slice filename. The framework route marker
    # (meta.framework_role == "route", ~0 outbound edges) and the
    # concept-enriched function handler (the real call graph) for one
    # (method, path) are different ids but produce the same filename; grouping
    # by id alone would let both reach the write step, and the second writer
    # would silently clobber the first on disk, possibly leaving only the
    # degenerate marker slice. Keep ONE slice per filename -- prefer the non-marker so the
    # informative function slice wins -- and merge every colliding id's routes
    # into the survivor.
    fname_order: list[str] = []
    fname_to_symbol: dict[str, Symbol] = {}
    fname_to_routes: dict[str, list[dict]] = {}
    for hid in id_order:
        sym = id_to_symbol[hid]
        routes = id_to_routes[hid]
        primary = routes[0] if routes else None
        fname = _handler_slice_filename(sym, primary)
        if fname not in fname_to_routes:
            fname_order.append(fname)
            fname_to_symbol[fname] = sym
            fname_to_routes[fname] = list(routes)
            continue
        if _is_route_marker(fname_to_symbol[fname]) and not _is_route_marker(sym):
            fname_to_symbol[fname] = sym
        for info in routes:
            if info not in fname_to_routes[fname]:
                fname_to_routes[fname].append(info)

    # Pre-compute out-degree for the index file (gives consumers a quick
    # "how many callees does this handler have?" signal without re-scanning).
    out_degree: dict[str, int] = {}
    for e in all_edges:
        out_degree[e.src] = out_degree.get(e.src, 0) + 1

    user_out_mkdir(out_dir, parents=True, exist_ok=True)

    written: list[Path] = []
    index_entries: list[dict] = []

    for rank, fname in enumerate(fname_order):
        handler = fname_to_symbol[fname]
        handler_id = handler.id
        routes = fname_to_routes[fname]

        entry: dict = {
            "id": handler_id,
            "name": handler.name,
            "path": handler.path,
            "routes": routes,
            "out_degree": out_degree.get(handler_id, 0),
        }

        if rank >= max_handler_slices:
            entry["emitted"] = False
            entry["reason"] = (
                f"over cap ({max_handler_slices}); re-run with "
                f"hypergumbo slice --entry {handler_id}"
            )
            index_entries.append(entry)
            continue

        query = SliceQuery(
            entrypoint=handler_id,
            max_hops=_HANDLER_SLICE_MAX_HOPS,
            max_files=_HANDLER_SLICE_MAX_FILES,
            min_confidence=0.0,
            exclude_tests=True,
            exclude_utility=False,
            reverse=False,
            max_tier=None,
            language=None,
            hub_threshold=_HANDLER_SLICE_HUB_THRESHOLD,
            exclude_imports=True,
            dataflow=False,
        )
        try:
            result = slice_graph(all_symbols, all_edges, query)
        except AmbiguousEntryError:  # pragma: no cover - defensive: id is an exact match
            entry["emitted"] = False
            entry["reason"] = "ambiguous entry id"
            index_entries.append(entry)
            continue

        filename = fname  # the group key (one slice file per (method, path))
        out_path = out_dir / filename

        node_ids_set = set(result.node_ids)
        edge_ids_set = set(result.edge_ids)
        inline_nodes = select_dicts(
            behavior_map.get("nodes", []), ("id",), node_ids_set.__contains__,
        )
        inline_edges = select_dicts(
            behavior_map.get("edges", []), ("id",), edge_ids_set.__contains__,
        )

        # Append the spec-shape entry to behavior_map["features"] (index-only;
        # WI-bujim). Full denormalized slice content
        # (inline nodes/edges/meta) lives in the per-slice file written
        # below; features[] holds just IDs + query + summary so consumers
        # can discover what slices exist via the behavior map alone, and
        # diff across commits using the query-derived stable id.
        #
        # But keep a degenerate route *marker* (framework_role="route" whose
        # forward slice recovers nothing beyond itself) OUT of features[]
        # (WI-rijop) — it is a content-free twin of the real concept-handler
        # feature and would double-populate the array. The per-slice file and
        # index entry below are still written for completeness.
        if not (
            _is_route_marker(handler)
            and len(result.node_ids) <= 1
            and not result.edge_ids
        ):
            behavior_map.setdefault("features", []).append(result.to_dict())

        feature_dict = result.to_dict()
        feature_dict["nodes"] = inline_nodes
        feature_dict["edges"] = inline_edges
        feature_dict["meta"] = {
            "entry_kind": "handler",
            "routes": routes,
            "slice_params": {
                "max_hops": _HANDLER_SLICE_MAX_HOPS,
                "max_files": _HANDLER_SLICE_MAX_FILES,
                "hub_threshold": _HANDLER_SLICE_HUB_THRESHOLD,
                "exclude_tests": True,
                "exclude_imports": True,
            },
        }

        output = add_schema_envelope(
            {"feature": feature_dict},
            view="slice",
            schema_version=behavior_map.get("schema_version", "0.1.0"),
        )
        user_out_open_json_dump(out_path, output)

        entry["emitted"] = True
        entry["file"] = filename
        entry["node_count"] = len(result.node_ids)
        entry["edge_count"] = len(result.edge_ids)
        index_entries.append(entry)
        written.append(out_path)

    index_path = out_dir / "slice.handler.index.json"
    user_out_write(
        index_path,
        json.dumps(
            add_schema_envelope(
                {
                    "max_handler_slices": max_handler_slices,
                    "handlers": index_entries,
                },
                view="handler_slice_index",
                schema_version=behavior_map.get("schema_version", "0.1.0"),
            ),
            indent=2,
            sort_keys=True,
        )
    )
    written.append(index_path)
    return written
