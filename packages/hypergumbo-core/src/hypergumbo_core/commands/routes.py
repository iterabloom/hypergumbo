# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo routes``: list the API routes of a survey.
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..paths import is_test_node as _is_test_node
from ..routes import protocol_method_token
from ..schema import READ_VIEW_SCHEMA_VERSION
from .output import _print_output_summary, add_schema_envelope
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)


# HTTP methods that indicate API routes
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


# Endpoint-shaped node kinds that aren't HTTP routes but live in the same
# "entrypoint to the codebase" mental space. Used by ``cmd_routes`` to hint
# at related kinds when the routes list is empty — without this, a repo with
# only websocket_endpoint or mq_subscriber nodes would print "No API routes
# found" with no signal that any endpoints were detected at all. WI-tidip.
_RELATED_ENDPOINT_KINDS: tuple[str, ...] = (
    "websocket_endpoint",
    "graphql_resolver",
    "db_query",
    "event_publisher",
    "event_subscriber",
    "mq_publisher",
    "mq_subscriber",
    "http_client",
    "subprocess_call",
)


def _count_related_endpoint_kinds(
    nodes: Sequence[Mapping[str, Any]],
) -> list[tuple[str, int]]:
    """Count nodes by kind for the endpoint-shaped fallback hint.

    Returns a list of ``(kind, count)`` tuples in the canonical order
    declared in ``_RELATED_ENDPOINT_KINDS``, omitting kinds with zero
    matches. Returns an empty list when no related nodes are present so
    callers can leave the existing single-line message unchanged.

    Every value but ``db_query`` and ``subprocess_call`` is a framework role,
    carried in ``meta["framework_role"]=<value>`` (ADR-0027; audit-findings
    0013). The matching here checks ``meta.framework_role`` first, falling
    back to ``kind``. ``db_query`` and ``subprocess_call`` nodes are
    ``kind="call_site"`` with ``meta["call_kind"]``, so neither check counts
    them.
    """
    counts: dict[str, int] = dict.fromkeys(_RELATED_ENDPOINT_KINDS, 0)
    for node in nodes:
        framework_role = (node.get("meta") or {}).get("framework_role")
        kind = node.get("kind")
        bucket = framework_role if framework_role in counts else kind
        if bucket in counts:
            counts[bucket] += 1
    return [(k, c) for k in _RELATED_ENDPOINT_KINDS if (c := counts[k]) > 0]


def _route_json_record(route: Mapping[str, Any]) -> dict[str, Any]:
    """Build a structured route record for ``routes --format json`` (INV-jutuj).

    Mirrors the field-extraction the text renderer does (route-marker symbols
    carry authoritative ``meta.route_path``/``http_method``; concept-enriched
    symbols carry them under ``meta.concepts[].path``/``method``), so the JSON
    and text views agree on what each route is.
    """
    meta = route.get("meta") or {}
    route_path = None
    method = None
    controller_action = None
    if meta.get("framework_role") == "route":
        route_path = meta.get("route_path")
        method = meta.get("http_method") or protocol_method_token(meta.get("route_protocol"))
    if route_path is None:
        for concept in meta.get("concepts", []) or []:
            if isinstance(concept, dict) and concept.get("concept") == "route":
                route_path = concept.get("path")
                method = concept.get("method")
                controller_action = concept.get("controller_action")
                break
    if controller_action is None:
        controller_action = meta.get("controller_action")
    return {
        "id": route.get("id", ""),
        "name": route.get("name", ""),
        "path": route.get("path", ""),
        "language": route.get("language"),
        "span": route.get("span") or {},
        "method": (method or "").upper(),
        "route_path": route_path,
        "controller_action": controller_action,
    }


@_restores_declaration
def cmd_routes(args: argparse.Namespace) -> int:
    """Display API routes/endpoints from the behavior map."""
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


    # Find route handlers - symbols with route concepts in meta.concepts
    # OR symbols carrying meta.framework_role == "route" (analyzers emit
    # route markers directly; the kind is "function" per the ADR-0027 fold).
    # Tests are excluded by default; --include-tests opts in (WI-godos).
    # The --exclude-tests flag is kept as a no-op alias for backward
    # compatibility with existing scripts.
    exclude_tests = not getattr(args, "include_tests", False)
    routes: list[dict[str, Any]] = []
    for node in nodes:
        is_route = False

        # Check 1: concept enrichment (YAML patterns)
        meta = node.get("meta") or {}
        concepts = meta.get("concepts", [])
        for concept in concepts:
            if isinstance(concept, dict) and concept.get("concept") == "route":
                is_route = True
                break

        # Check 2: the route marker analyzers stamp directly on the symbol
        if not is_route and (node.get("meta") or {}).get("framework_role") == "route":
            is_route = True

        if is_route:
            # Apply language filter
            if args.language and node.get("language") != args.language:
                continue
            # Exclude routes from test files unless --include-tests is set:
            # test directories can hold most of a repo's route registrations.
            if exclude_tests and _is_test_node(node.get("path", ""), node.get("meta")):
                continue
            routes.append(node)

    # Deduplicate routes by (method, path, file).  Routes from different
    # files are always kept even if they share the same (method, path) —
    # they represent different registrations (e.g. v1 deprecation vs v2
    # go-swagger handlers).  Within a file, only the first entry for each
    # (method, path) is shown.
    seen_route_keys: set[str] = set()
    deduped_routes: list[dict[str, Any]] = []
    for node in routes:
        meta = node.get("meta") or {}
        route_path = None
        method = None
        # For route-marker symbols, always use meta.route_path/http_method.
        # These are the authoritative values from the analyzer.  Concept
        # enrichment (Phase 3) can attach multiple concepts with different
        # methods when a handler is reused across GET/POST — using the
        # concept method would cause dedup collisions.
        if (node.get("meta") or {}).get("framework_role") == "route":
            route_path = meta.get("route_path")
            method = meta.get("http_method") or protocol_method_token(meta.get("route_protocol"))
        if route_path is None:
            for concept in meta.get("concepts", []):
                if isinstance(concept, dict) and concept.get("concept") == "route":
                    route_path = concept.get("path")
                    method = concept.get("method")
                    break
        if route_path and method:
            key = f"{method.upper()}:{route_path}:{node.get('path', '')}"
            if key in seen_route_keys:
                continue
            seen_route_keys.add(key)
        deduped_routes.append(node)
    routes = deduped_routes

    # JSON output (parity with test-coverage / dead-code-maybe; INV-jutuj).
    # Handles empty and non-empty uniformly; the run summary goes to stderr so
    # stdout stays pure JSON.
    if getattr(args, "format", "text") == "json":
        output = add_schema_envelope(
            {"routes": [_route_json_record(r) for r in routes]},
            view="routes",
            schema_version=READ_VIEW_SCHEMA_VERSION,
        )
        print(json.dumps(output, indent=2))
        cached_set = {input_path} if was_cached else set()
        artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
        _print_output_summary(
            "routes", artifacts=artifacts, stdout_output=True,
            file=sys.stderr, cached_artifacts=cached_set,
        )
        return 0

    if not routes:
        print("No API routes found in the behavior map.")
        related_counts = _count_related_endpoint_kinds(nodes)
        if related_counts:
            print()
            print("The behavior map contains other endpoint-shaped symbols:")
            for kind, count in related_counts:
                print(f"  - {count} {kind} node(s)")
            print()
            print(
                "To inspect them, view the JSON output (`hypergumbo survey`) "
                "or use `hypergumbo explain <name>`."
            )
        cached_set = {input_path} if was_cached else set()
        artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
        _print_output_summary(
            "routes", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
        )
        return 0

    # Group routes by path
    routes_by_path: dict[str, list[dict[str, Any]]] = {}
    for route in routes:
        path = route.get("path", "unknown")
        if path not in routes_by_path:
            routes_by_path[path] = []
        routes_by_path[path].append(route)

    # Output routes grouped by file
    total_routes = len(routes)
    print(f"Found {total_routes} API route(s):\n")

    def _route_sort_key(route: Mapping[str, Any]) -> tuple[Any, str, Any]:
        # Stable within-file order. Sort by (start_line, method, route_path)
        # so the same logical routes render identically across full vs
        # compact behavior maps (compact reorders nodes by centrality, which
        # must not leak into the routes display; WI-jajas).
        span = route.get("span") or {}
        meta = route.get("meta", {}) or {}
        method = (meta.get("http_method") or protocol_method_token(meta.get("route_protocol")) or "") if meta.get("framework_role") == "route" else ""
        route_path = meta.get("route_path") or ""
        if not method:
            for concept in meta.get("concepts", []) or []:
                if isinstance(concept, dict) and concept.get("concept") == "route":
                    method = concept.get("method") or method
                    route_path = route_path or (concept.get("path") or "")
                    break
        return (span.get("start_line", 0), (method or "").upper(), route_path)

    for file_path in sorted(routes_by_path.keys()):
        file_routes = sorted(routes_by_path[file_path], key=_route_sort_key)
        print(f"{file_path}:")
        for route in file_routes:
            name = route.get("name", "")
            span = route.get("span") or {}
            line = span.get("start_line", 0)
            meta = route.get("meta", {}) or {}

            # Extract route info from direct meta fields (route-marker
            # symbols from analyzers) or concept metadata (YAML enrichment).
            # Route markers use meta.route_path/http_method as the
            # authoritative source — concept methods can be wrong when a
            # handler is shared across multiple HTTP methods.
            route_path = None
            method = None
            controller_action = None
            if (route.get("meta") or {}).get("framework_role") == "route":
                route_path = meta.get("route_path")
                method = meta.get("http_method") or protocol_method_token(meta.get("route_protocol"))
            if route_path is None:
                concepts = meta.get("concepts", [])
                for concept in concepts:
                    if isinstance(concept, dict) and concept.get("concept") == "route":
                        route_path = concept.get("path")
                        method = concept.get("method")
                        controller_action = concept.get("controller_action")
                        break
            # controller_action may also be in top-level meta (Rails routes)
            if controller_action is None:
                controller_action = meta.get("controller_action")

            # Display label: prefer controller_action, fall back to symbol name
            display_target = controller_action or name

            method = method.upper() if method else ""
            if route_path:
                # Normalize: ensure paths start with /
                # (defense-in-depth; framework_patterns already normalizes)
                if route_path and not route_path.startswith("/"):  # pragma: no cover
                    route_path = "/" + route_path
                print(f"  [{method}] {route_path} -> {display_target} (line {line})")
            else:
                print(f"  [{method}] {name} (line {line})")
        print()

    # Output summary (always at the end)
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "routes", artifacts=artifacts, stdout_output=True, cached_artifacts=cached_set
    )
    return 0
