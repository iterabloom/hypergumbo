# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo repeat-finder``: groups of structurally identical code.

``_cluster_repeats`` groups the nodes of a survey by language and ``shape_id``
and sorts the groups into buckets (``RepeatFindings``); the rest prints them.
"""
import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..paths import is_test_node as _is_test_node
from ..schema import REPEAT_FINDER_SCHEMA_VERSION, identity_digest
from .output import _read_view_wants_json, add_schema_envelope
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)


# -- repeat-finder: structural-clone / refactoring-lead detection (WI-vogij) ---

# The kinds compared whether or not they carry a complexity figure (owner
# rulings 1 and 3 on WI-gifak): a class (only Python's analyzer
# gives one a figure) and a function or method (an unmeasured one goes to the
# unknown-complexity bucket, below). Any other node is compared exactly when
# it carries a complexity figure: constructor, getter, setter, subscript,
# macro, subroutine, mixin, procedure, whatever an analyzer measures. The set
# is read from the node, not kept as one more list of callable kinds.
_ALWAYS_COMPARED_KINDS = frozenset({"class", "function", "method"})
_FUNCTION_KINDS = frozenset({"function", "method"})


def _repeat_compares(node: dict[str, Any]) -> bool:
    """Whether ``repeat-finder`` compares this node, shape or no shape.

    A synthetic linker stand-in (``protocol_origin``) is a placeholder target,
    not a real implementation, and is never compared or counted.
    """
    if node.get("protocol_origin"):
        return False
    if node.get("kind") in _ALWAYS_COMPARED_KINDS:
        return True
    return node.get("cyclomatic_complexity") is not None


class RepeatFindings(NamedTuple):
    """What :func:`_cluster_repeats` found, bucket by bucket."""

    production: list[dict[str, Any]]
    tests: list[dict[str, Any]]
    #: Function and method clusters whose complexity was not measured: not
    #: dropped as trivial, not read as complex enough for the headline.
    unknown_complexity: list[dict[str, Any]]
    #: Per ``(language, kind)``: how many compared nodes it saw and how many of
    #: them had no ``shape_id``, so were compared with nothing. Only groups
    #: with at least one; largest first. ALWAYS a list (absent != empty).
    no_shape_groups: list[dict[str, Any]]
    #: How many nodes the run compared, shape or no shape.
    considered: int
    #: Compared nodes WITH a shape but no language: a shape is comparable only
    #: within one language, so these join no cluster either.
    no_language: int


def _repeat_span_start(node: dict) -> int:
    """Best-effort start line for deterministic member ordering.

    ``span`` is always a ``{start_line, end_line}`` dict in the survey schema,
    so no non-dict guard is needed.
    """
    return (node.get("span") or {}).get("start_line") or 0


def _build_repeat_cluster(
    language: str, shape_id: str, members: list[dict], prod: list[dict]
) -> dict:
    """Assemble one structural-clone cluster record.

    All members share a ``shape_id`` and therefore an identical control-flow
    skeleton, so ``cyclomatic_complexity`` is invariant across the measured
    members (it counts only structural, name/literal-independent nodes). The
    cluster's figure is the largest among the members that carry one (so the
    order of the members never matters), and ``None`` only when none does. ``line_span`` is formatting-sensitive (blank lines, wrapped
    expressions), so the representative size is the *largest* member — the
    widest extraction scope. ``duplication_burden`` = the count of the relevant
    members (production members for a production cluster, else all members) *
    that representative size, i.e. roughly how much duplicated code a single
    extract-helper would remove.
    """
    kinds = sorted({m.get("kind") for m in members if m.get("kind")})
    cc = _cluster_complexity(members)
    rep_line_span = max((m.get("line_span") or 0) for m in members) or 1
    is_test_only = len(prod) < 2
    burden_count = len(members) if is_test_only else len(prod)
    ordered = sorted(members, key=lambda m: (m.get("path") or "", _repeat_span_start(m)))
    return {
        "shape_id": shape_id,
        "language": language,
        "kinds": kinds,
        "member_count": len(members),
        "production_member_count": len(prod),
        "cyclomatic_complexity": cc,
        "complexity_known": cc is not None,
        "line_span": rep_line_span,
        "duplication_burden": burden_count * rep_line_span,
        "is_test_only": is_test_only,
        "members": [
            {
                "id": m.get("id"),
                "name": m.get("name"),
                "kind": m.get("kind"),
                "path": m.get("path"),
                "span": m.get("span"),
                "line_span": m.get("line_span"),
            }
            for m in ordered
        ],
    }


def _cluster_complexity(members: list[dict[str, Any]]) -> Optional[int]:
    """The largest complexity figure a member carries, or ``None`` if none does."""
    figures = [m["cyclomatic_complexity"] for m in members
               if m.get("cyclomatic_complexity") is not None]
    return max(figures) if figures else None


def _no_shape_groups(compared: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per ``(language, kind)`` of the compared nodes: how many had no shape.

    A node with no ``shape_id`` is compared with nothing, so a language whose
    analyzer gives its callables no shape is invisible to the command; this is
    the count that keeps "no clusters" from reading as "no duplicates" there
    (WI-gifak). A node with no language is counted under ``None``. A node
    with a shape and no language is counted apart (``RepeatFindings.no_language``).
    """
    considered: Counter[tuple[Any, Any]] = Counter()
    no_shape: Counter[tuple[Any, Any]] = Counter()
    for node in compared:
        key = (node.get("language"), node.get("kind"))
        considered[key] += 1
        if not node.get("shape_id"):
            no_shape[key] += 1
    return [
        {"language": language, "kind": kind,
         "considered": considered[(language, kind)], "no_shape": n}
        for (language, kind), n in sorted(
            no_shape.items(),
            key=lambda item: (-item[1], item[0][0] or "", item[0][1] or ""),
        )
    ]


def _cluster_repeats(nodes: list[dict[str, Any]], min_complexity: int) -> RepeatFindings:
    """Group compared nodes into structural-clone clusters (WI-vogij, WI-gifak).

    Ranks each bucket by descending duplication burden (then ``shape_id`` for
    a stable order). Grouping is by ``(language, shape_id)``: the language key
    enforces the within-language contract (spec §6 shape_id), since shape_id
    algorithms differ per language and a hash is only comparable within one. A
    group of >=2 members is a clone cluster. Compared: what
    :func:`_repeat_compares` admits. A compared node without a shape_id joins
    no cluster and is counted in ``no_shape_groups``; one with a shape but no
    language joins none either and is counted in ``no_language``. Trivial
    clusters (complexity, :func:`_cluster_complexity`, below
    ``min_complexity``) are dropped as noise — a straight-line stub is not a
    refactoring lead. A cluster with fewer than two production (non-test)
    members is test-dominated and lands in the test bucket, whatever its
    complexity. Of the production clusters, one of functions and methods
    whose complexity no member carries is neither dropped nor headlined: it
    goes to ``unknown_complexity`` (owner ruling 3). The rest headline.
    """
    compared = [node for node in nodes if _repeat_compares(node)]
    groups: dict[tuple[str, str], list[dict]] = {}
    no_language = 0
    for node in compared:
        shape_id = node.get("shape_id")
        language = node.get("language")
        if not shape_id:
            continue
        if not language:
            no_language += 1
            continue
        groups.setdefault((language, shape_id), []).append(node)

    production: list[dict] = []
    tests: list[dict] = []
    unknown: list[dict[str, Any]] = []
    for (language, shape_id), members in groups.items():
        if len(members) < 2:
            continue
        cc = _cluster_complexity(members)
        if cc is not None and cc < min_complexity:
            continue
        prod = [m for m in members if not _is_test_node(m.get("path", ""), m.get("meta"))]
        record = _build_repeat_cluster(language, shape_id, members, prod)
        if record["is_test_only"]:
            tests.append(record)
        elif cc is None and _FUNCTION_KINDS.issuperset(record["kinds"]):
            unknown.append(record)
        else:
            production.append(record)

    for bucket in (production, tests, unknown):
        bucket.sort(key=lambda c: (-c["duplication_burden"], c["shape_id"]))
    return RepeatFindings(
        production, tests, unknown, _no_shape_groups(compared), len(compared),
        no_language,
    )


def _emit_repeat_finder_json(
    found: RepeatFindings, min_complexity: int, include_tests: bool,
    include_unknown: bool,
) -> int:
    """Emit the repeat-finder view as canonical enveloped JSON."""
    production = found.production
    clusters = (
        production
        + (found.tests if include_tests else [])
        + (found.unknown_complexity if include_unknown else [])
    )
    payload = {
        "summary": {
            "production_clusters": len(production),
            "production_clone_nodes": sum(c["production_member_count"] for c in production),
            "test_only_clusters": len(found.tests),
            "unknown_complexity_clusters": len(found.unknown_complexity),
            "not_compared_no_shape": sum(g["no_shape"] for g in found.no_shape_groups),
            "not_compared_no_language": found.no_language,
            "min_complexity": min_complexity,
            "languages": sorted({c["language"] for c in production}),
        },
        "clusters": clusters,
        # WI-gifak. ALWAYS PRESENT, empty when every compared node has a
        # shape: "nothing was missed" and "this view does not say" must read
        # apart.
        "no_shape_groups": found.no_shape_groups,
    }
    print(json.dumps(
        add_schema_envelope(
            payload, view="repeat_finder", schema_version=REPEAT_FINDER_SCHEMA_VERSION
        ),
        indent=2,
    ))
    return 0


def _print_repeat_cluster(cluster: dict) -> None:
    """Print one clone cluster as a refactoring-lead block."""
    kinds = "/".join(cluster["kinds"]) or "symbol"
    short = identity_digest(cluster["shape_id"])[:8]
    cc = cluster["cyclomatic_complexity"]
    cc_str = f"cc {cc}" if cc is not None else "cc ?"
    print(
        f"▸ {cluster['member_count']} {kinds} · shape {short}… · {cluster['language']} · "
        f"{cc_str} · ~{cluster['line_span']} LOC · burden {cluster['duplication_burden']}"
    )
    for m in cluster["members"]:
        span = m.get("span") or {}
        start = span.get("start_line", "?")
        end = span.get("end_line", "?")
        print(f"    {m.get('path')}:{start}-{end}  {m.get('name')}")
    print("  → candidate extract-helper / shared implementation")
    print()


def _print_repeat_buckets(
    found: RepeatFindings, include_tests: bool, include_unknown: bool, limit: int,
) -> None:
    """The two disclosure buckets, each shown on request or counted in a line."""
    if include_tests and found.tests:
        print(f"Test-only clone clusters ({len(found.tests)}):")
        print()
        for c in found.tests[:limit]:
            _print_repeat_cluster(c)
    elif found.tests:
        print(
            f"+ {len(found.tests)} test-only clone cluster(s) hidden "
            "(--include-tests to show)."
        )
    unknown = found.unknown_complexity
    if include_unknown and unknown:
        print(f"Clusters of unknown complexity ({len(unknown)}):")
        print()
        for c in unknown[:limit]:
            _print_repeat_cluster(c)
    elif unknown:
        print(
            f"+ {len(unknown)} function/method cluster(s) of unknown complexity "
            "hidden (--include-unknown-complexity to show)."
        )


def _print_no_shape_groups(found: RepeatFindings) -> None:
    """Always printed (WI-gifak): what the command saw and could not compare."""
    groups = found.no_shape_groups
    missed = sum(g["no_shape"] for g in groups)
    print()
    print(
        f"Not compared, no shape: {missed} of {found.considered} "
        "function(s), method(s), class(es) and other measured callables"
    )
    for g in groups:
        language = g["language"] or "(no language)"
        print(
            f"  {language} {g['kind']}: {g['no_shape']} of {g['considered']} "
            "have no shape, so no clone of them can be found"
        )
    if found.no_language:
        print(
            f"Not compared, no language: {found.no_language} with a shape but "
            "no language (a shape is compared only within one language)"
        )


def _emit_repeat_finder_text(
    found: RepeatFindings, min_complexity: int,
    include_tests: bool, include_unknown: bool, limit: int,
) -> int:
    """Emit the repeat-finder view as a human-readable refactoring-lead report."""
    print("Repeat finder — structurally-identical implementations")
    print("(same skeleton, different names/literals; within-language)")
    print()
    production = found.production
    if not production:
        print(
            f"No structural-clone clusters found (min complexity {min_complexity}; "
            "pass --min-complexity 1 to include straight-line clones)."
        )
    else:
        total_nodes = sum(c["production_member_count"] for c in production)
        suffix = f", showing top {limit}:" if len(production) > limit else ":"
        print(f"{len(production)} production clone cluster(s) ({total_nodes} nodes){suffix}")
        print()
        for c in production[:limit]:
            _print_repeat_cluster(c)
        more = len(production) - limit
        if more > 0:
            print(f"… and {more} more production cluster(s) (--format json for the full list).")
            print()
    _print_repeat_buckets(found, include_tests, include_unknown, limit)
    _print_no_shape_groups(found)
    return 0


@_restores_declaration
def cmd_repeat_finder(args: argparse.Namespace) -> int:
    """Find structurally-identical implementations — refactoring leads (WI-vogij).

    Groups nodes by ``(language, shape_id)``: a cluster of >=2 nodes is a set of
    structural clones (same control-flow / nesting skeleton, differing only in
    identifiers and literals; spec §6). This activates ``shape_id``'s one
    non-redundant capability over ``fingerprint`` (ADR-0035 §1) — clustering
    structural clones — surfacing candidate copy-paste / extract-helper
    refactoring leads. Within-language only (spec §6 shape_id; enforced by the language
    key).

    Default filtering keeps the signal dense: trivial clusters (representative
    cyclomatic_complexity below ``--min-complexity``, default 2) are dropped,
    and only production clones (>=2 production members) are the headline —
    test-only clone clusters (parametrized tests are structurally identical by
    design) are a labeled disclosure bucket, shown with ``--include-tests``.
    Production function clusters with no complexity figure form a second
    bucket, shown with ``--include-unknown-complexity``, and each run reports
    how many nodes had no shape. Clusters rank by duplication burden
    (production member count, or every member for a test-only cluster, *
    representative LOC).
    """
    repo_root = Path(args.path).resolve()
    input_path, _was_cached, _generated = _get_or_run_analysis(
        repo_root, explicit_input=args.input, show_progress=True,
        minimal=getattr(args, "minimal", False),
    )
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    min_complexity = getattr(args, "min_complexity", 2)
    include_tests = getattr(args, "include_tests", False)
    include_unknown = getattr(args, "include_unknown_complexity", False)
    limit = getattr(args, "limit", 20)
    found = _cluster_repeats(nodes, min_complexity)
    if _read_view_wants_json(args):
        return _emit_repeat_finder_json(found, min_complexity, include_tests, include_unknown)
    return _emit_repeat_finder_text(
        found, min_complexity, include_tests, include_unknown, limit
    )
