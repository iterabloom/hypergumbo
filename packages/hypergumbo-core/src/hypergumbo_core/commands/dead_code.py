# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo dead-code-maybe``: production callables no entry point reaches.

The candidates are production callables minus a BFS over
``_REACHABILITY_EDGE_TYPES`` edges plus five walk-only hops (class to
initializer for each constructed class, constructed type to each member
the language runs on its values, ``runs_with_type_hops``, member to its
container and file to its types and the files it imports,
``anchor_execution_edges``, holder to a callable it
holds as a value, ``value_reference_hops``, and caller to every overload of
one callable an unresolved call tied among, ``tied_overload_hops``), from
the ``--seeds`` set (plus ``view_func`` dispatch handlers), after which three false-positive demoters drop symbols in
generated files, methods reached by inheritance dispatch, and candidates
whose name appears in at least ``--cross-lang-threshold`` other-language
files. A second walk also steps from the caller of each unresolved call onto
the callables its facts admit (``unresolved_call_hops``); a candidate that
walk reaches is listed apart, not reported. An unreached callable is a candidate only if the run holds a call
edge onto some callable of its language and kind (``call_evidence_groups``);
the others are withheld and listed apart, with their groups. A callable a
runtime calls with no call the tree spells (the symbol fact
``called_by_runtime``) is withheld too, listed in
``called_by_runtime_withheld``. A candidate that
withheld code reaches (from a cross-language demotion, an override of a
reached method, a group with no call evidence or a callable a runtime
calls) is withheld with it, in
``withheld_reached_from_withheld``, with the rules it hangs from. The
candidates are listed most confident first (``dead_code_structure``: roots
before what hangs off them, fewest name mentions first), each carrying its
``hangs_off`` roots and ``name_mentions``.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Final

from ..axis_meta_keys import call_family_edge_types
# The construction pairs the walks read (INV-rolok, WI-satal, WI-jatob).
from ..construction import (
    initializer_hops as _construction_initializer_edges,
    runs_with_type_hops,
)
from ..dead_code_structure import candidate_roots, confidence_order, name_mentions
# INV-nosoz: one registry-backed answer to "is this an inheritance edge?"
from ..edge_types import is_inheritance_edge_record
from ..schema import DEAD_CODE_MAYBE_SCHEMA_VERSION
from .dead_code_evidence import (
    _bfs_reachable,
    _compute_cross_language_hits,
    _compute_ffi_signature_flag,
    _compute_path_shape_boost,
    call_evidence_groups,
    production_callables,
    tied_overload_hops,
    unresolved_call_hops,
    value_reference_hops,
)
from .output import add_schema_envelope
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)


# The edge types the dead-code BFS treats as conferring reachability.
#
# MODULE-LEVEL ON PURPOSE, so consumers — its closure gate
# (``test_dispatch_closure_gate``) among them — import THIS object instead of
# keeping a second copy of the literal that could silently disagree with
# it (history: INV-lalad).
# Making the drift impossible is stronger than detecting it.
#
# calls:          direct function/method calls (also covers FFI/IPC/RPC
#                 bridges via meta['bridge_kind']/['protocol'])
# dispatches_to:  interface/abstract method → concrete implementation
#                 (also covers HTTP routes via meta['dispatch_kind']='route')
# wraps:          middleware wrapper → inner handler
# instantiates:   object creation. Constructing an object makes its
#                 constructor reachable (INV-kahig). Without this type, on
#                 ``main -[instantiates]-> init -[calls]-> polish`` with
#                 seeds={main}, ``_bfs_reachable`` reaches ONLY ``main`` —
#                 both ``init`` and ``polish`` fall out as false dead code.
#
# The call-family half DERIVES from the registry (INV-lalad) rather than being
# restated here, so this set cannot silently disagree with taint's and
# verify-claims'. Local extras are UNIONED, never
# substituted — ``dispatches_to``/``wraps`` are reachability-conferring but are
# not call constructs.
_REACHABILITY_EDGE_TYPES: Final[frozenset[str]] = call_family_edge_types() | frozenset(
    {"dispatches_to", "wraps"}
)


@_restores_declaration
def cmd_dead_code_maybe(args: argparse.Namespace) -> int:
    """Find potentially dead code: production callables unreachable from seeds.

    Computes: dead = production_callables - reachable_from(seed_set)

    The seed set is selected via ``--seeds`` (default ``production``):
    - ``production``: entrypoints + exported public API (the default headline
      view; dispatch:F2).
    - ``entrypoints``: CLI mains, HTTP routes, framework hooks only (the strict
      entry-only cohort; surfaced as a disclosure bucket under the default).
    - ``tests``: test functions only.
    - ``exports``: symbols with ``is_exported=True`` (public API, WI-zimum).
    - ``all``: entrypoints + tests + exports.

    ``view_func`` framework-dispatch handlers (WI-vuton) seed every mode. Uses
    BFS over call/dispatches_to/wraps edges, from a constructed class onto
    its initializer (``construction.initializer_hops``), from a constructed
    type onto each member it contains whose ``runs_with_type`` fact says the
    language runs it on the type's values (a destructor, an operator, a
    conversion, an external trait's method;
    ``construction.runs_with_type_hops``), from a reached container onto the
    code anchored on it (``anchor_execution_edges``), from a reached holder
    onto a callable it holds as a value (``value_reference_hops``), and from
    a caller onto every overload of one callable a call was left tied among
    (``tied_overload_hops``). A member carrying ``runs_with_type`` on a
    constructed type is reached whether or not code uses it, so a dead
    ``operator=`` on a constructed class is not listed (a false all-clear);
    one on a type nothing constructs is. Unvisited
    production callables are flagged, most confident first (roots before what
    hangs off them, fewest name mentions first; ``dead_code_structure``,
    WI-jatob), each naming the roots it hangs off. Under the
    default ``production`` view the summary discloses two cohorts the headline
    folds away: ``entrypoint_only_dead`` (the strict entrypoint-only view) and
    ``test_only_reachable`` (functions reachable only once tests are seeded —
    the WI-jufih dead-code-vs-coverage contradiction).

    Each candidate additionally carries a ``reachability`` cohort (WI-jozah):
    ``test_only`` when the symbol becomes reachable once test code is seeded,
    ``unreachable`` when it does not, and ``null`` under a non-default seed mode
    where no test-seeded walk ran. ``test_only`` is the cohort with an action
    attached — the function has tests but no production caller, so its tests are
    load-bearing for nothing and a 100% coverage gate conceals the deadness.
    Carrying it per candidate makes that bucket selectable, not just countable.

    An unreached callable is reported only where the run can see callers of
    its kind in its language (``call_evidence_groups``, WI-konil). The
    unreached callables of a ``(language, kind)`` group no call edge lands on
    are withheld from ``dead_candidates`` and listed in
    ``no_call_evidence_withheld``, their groups in ``no_call_evidence_groups``
    (both always present): absence of the instrument is not evidence of no
    caller.

    An unresolved call is not read as no call (WI-foliz). A second walk also
    steps from the caller of each unresolved call onto the callables its
    facts admit (``unresolved_call_hops``). A callable still a candidate
    after every demoter, which that walk reaches, is withheld from
    ``dead_candidates`` and listed in ``unresolved_call_withheld`` (always
    present), counted in ``summary.withheld_unresolved_call``. The first
    walk's figures (``reachable_functions``, the disclosure buckets, each
    candidate's ``reachability``) do not move.

    A callable a runtime calls with no call the tree spells carries the
    symbol fact ``called_by_runtime`` (who calls it: an XPCOM refcount or
    QueryInterface member a macro made, a cycle-collection participant's
    method). Unreached, it is withheld from ``dead_candidates`` and listed in
    ``called_by_runtime_withheld`` (always present) with the fact as
    ``called_by``, counted in ``summary.withheld_called_by_runtime``.

    What only withheld code reaches (a cross-language demotion, an override
    of a reached method, a group with no call evidence, a callable a runtime
    calls) is withheld with it, listed in ``withheld_reached_from_withheld``
    with the rules it hangs from (WI-jatob).
    """
    repo_root = Path(args.path).resolve()

    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges = behavior_map.get("edges", [])
    # Identify production callable symbols (exclude test files); docs-prose:F4.
    production_symbols, test_symbols, exported_symbols = production_callables(nodes)

    if not production_symbols:
        print("No production functions found to analyze.", file=sys.stderr)
        return 0

    # Resolve the seed mode (dispatch:F2). The default is ``production``
    # (entrypoints + exported public API): seeded from entrypoints alone, most
    # callables read as dead, so the strict entrypoint-only view and
    # test-only reachability are kept as labeled disclosure buckets instead
    # (see the summary). ``--seeds`` defaults to
    # None at the argparse layer so an *omitted* flag (warn-worthy) is
    # distinguishable from an explicit ``--seeds entrypoints``.
    seeds_arg = getattr(args, "seeds", None)
    seeds_defaulted = seeds_arg is None
    seeds_mode = "production" if seeds_defaulted else seeds_arg

    # Component seed sets, composed per mode below. Computed once so the
    # disclosure buckets can re-BFS from alternate cohorts cheaply.
    entrypoint_seed_ids: set[str] = set()
    # The IR the entrypoint detection ran on, kept for the community-file
    # disclosure below (None when this seed mode detects no entrypoints).
    ir_nodes: "list[Any] | None" = None
    ir_edges: "list[Any]" = []
    min_conf = getattr(args, "min_confidence", 0.0)

    def _entry_seeds(ir_syms: "list[Any]", ir_rels: "list[Any]") -> set[str]:
        from ..entrypoints import apply_rank_floor, detect_entrypoint_candidates

        # WI-mitoj: every entry above the rank floor seeds, not the capped
        # overview -- the cap sizes a display list, and an entry it leaves
        # out would turn its whole call tree into dead-code candidates
        # decided by the rank order among equals. ADR-0039 ruling 3:
        # --min-confidence on entrypoint seeds is a prominence filter, so it
        # keys on rank_score, matching the entrypoint list's own ordering.
        return {
            ep.symbol_id
            for ep in apply_rank_floor(detect_entrypoint_candidates(
                ir_syms, ir_rels, repo_root=repo_root,
            ))
            if ep.rank_score >= min_conf
        }

    if seeds_mode in ("production", "entrypoints", "all"):
        from ..ir import Edge, Span, Symbol

        # Convert dict nodes/edges to IR objects for entrypoint detection
        ir_nodes = []
        for n in nodes:
            span_data = n.get("span") or {}
            sym = Symbol(
                id=n["id"],
                name=n.get("name", ""),
                kind=n.get("kind", ""),
                language=n.get("language", ""),
                # ADR-0031 Class B: a route marker's host language is here
                # (WI-mupal). Entrypoint detection ranks by
                # Symbol.host_language, and the rank floor keys on that
                # ranking, so dropping it would change which seeds survive.
                discovery_language=n.get("discovery_language"),
                protocol_origin=n.get("protocol_origin"),
                path=n.get("path", ""),
                span=Span(
                    start_line=span_data.get("start_line", 0),
                    end_line=span_data.get("end_line", 0),
                    start_col=span_data.get("start_col", 0),
                    end_col=span_data.get("end_col", 0),
                ),
                meta=n.get("meta"),
            )
            ir_nodes.append(sym)

        # This path reconstructs Edges from a previously-saved behavior map,
        # and ``Edge.from_dict`` is the one deserializer (WI-higap) — it
        # carries the sentinel fallback for legacy origin fields AND reads
        # back ``meta`` (and with it ``evidence_type``, which serialises
        # there), ``is_resolved``, ``dst_ref`` and ``confidence_source``. A
        # hand-built Edge would make every reconstructed edge claim the
        # ``ast_call_direct`` inference pathway it was never told (INV-nudoj).
        ir_edges = [Edge.from_dict(e) for e in edges]
        entrypoint_seed_ids = _entry_seeds(ir_nodes, ir_edges)

    # usage_contexts cross-reference (WI-vuton heuristic 2). A symbol that
    # appears as a callable-position (``view_func``) in a usage_context
    # is reached via the framework dispatcher even when no static call
    # edge exists. Route handlers, message-queue handlers, decorator-
    # registered callbacks etc. all surface here; without this seed, they
    # would be the largest false-positive class in the dead-code-maybe
    # report. Only ``view_func`` (and other future
    # callable-position kinds) seed the BFS — pure name references
    # (``arg_value``) do not represent dispatch sites and should NOT
    # produce reachability claims. Seeded in every mode.
    _CALLABLE_POSITIONS = frozenset({"view_func"})
    view_func_seed_ids: set[str] = set()
    for uc in behavior_map.get("usage_contexts", []) or []:
        if uc.get("position") not in _CALLABLE_POSITIONS:
            continue
        ref = uc.get("symbol_ref")
        if ref and ref in production_symbols:
            view_func_seed_ids.add(ref)

    # Compose the active seed set for the resolved mode.
    non_entry_seed_ids: set[str] = set(view_func_seed_ids)
    if seeds_mode in ("production", "exports", "all"):
        non_entry_seed_ids |= exported_symbols
    if seeds_mode in ("tests", "all"):
        non_entry_seed_ids |= test_symbols
    seed_ids: set[str] = set(non_entry_seed_ids)
    if seeds_mode in ("production", "entrypoints", "all"):
        seed_ids |= entrypoint_seed_ids

    # BFS from seeds through call-flow edges.
    call_graph: dict[str, list[str]] = {}
    for edge in edges:
        if edge.get("type") in _REACHABILITY_EDGE_TYPES:
            src = edge.get("src", "")
            dst = edge.get("dst", "")
            if src and dst:
                call_graph.setdefault(src, []).append(dst)

    # A construction edge that lands on a CLASS must still reach the code
    # that runs on construction (INV-rolok). Applied to the walk's own graph,
    # after seed detection, so no emitted edge and no other consumer moves.
    for _owner, _init in _construction_initializer_edges(nodes, edges):
        call_graph.setdefault(_owner, []).append(_init)
    # And a constructed type reaches the members the language runs on its
    # values with no call naming them (a destructor, an operator, a
    # conversion, an external trait's method: ``runs_with_type``), walk-only
    # as well. A dead one of those on a constructed type is not listed.
    for _owner, _member in runs_with_type_hops(nodes, edges):
        call_graph.setdefault(_owner, []).append(_member)
    # And code anchored on a file or class runs when its container does
    # (anchor_execution's contract; WI-fakuh), walk-only like the edges above.
    from ..anchor_execution import anchor_execution_edges

    for _container, _anchor in anchor_execution_edges(nodes, edges):
        call_graph.setdefault(_container, []).append(_anchor)
    # And a callable that reached code holds as a value (an argument, a dict
    # or object-literal entry, a callback) is not dead, walk-only as well.
    for _holder, _value in value_reference_hops(nodes, edges):
        call_graph.setdefault(_holder, []).append(_value)
    # And a call left tied among the overloads of one callable runs one of
    # them (ADR-0064 ruling 4), walk-only as well.
    for _caller, _candidate in tied_overload_hops(nodes, edges):
        call_graph.setdefault(_caller, []).append(_candidate)

    reachable = _bfs_reachable(seed_ids, call_graph)

    # The second walk (WI-foliz): the same graph, plus a step from the caller
    # of every unresolved call onto the callables its facts admit. What only
    # this walk reaches is listed apart below, never as a dead candidate.
    # ``reachable`` and every figure derived from it stay the first walk's.
    may_call_graph = {src: list(dsts) for src, dsts in call_graph.items()}
    for _caller, _callable in unresolved_call_hops(nodes, edges):
        may_call_graph.setdefault(_caller, []).append(_callable)
    may_reach = _bfs_reachable(seed_ids, may_call_graph)

    # dispatch:F2 disclosure buckets (computed for the production headline
    # view). ``entrypoint_only_dead`` exposes the strict entrypoint-only
    # cohort; ``test_only_reachable`` names production
    # functions dead under the production seeds yet reachable once test code is
    # also seeded — the WI-jufih dead-code-vs-coverage contradiction, disclosed
    # rather than silently absorbed.
    production_keys = set(production_symbols)
    # ADR-0069 (owner ruling, 2026-12-20): a community framework file in the
    # user's channel takes effect, and this lists, per file, the callables
    # reached only because it is installed, so a wrong row is easy to see.
    community_frameworks: "list[dict[str, Any]]" = []
    community_together: "list[str]" = []
    if ir_nodes is not None:
        from ..community_framework_effects import kept_reachable_by_community_files

        community_frameworks, community_together = kept_reachable_by_community_files(
            ir_nodes, ir_edges, detect_seeds=_entry_seeds,
            other_seeds=non_entry_seed_ids,
            walk=lambda seeds: _bfs_reachable(seeds, call_graph),
            reachable=reachable, production=production_keys,
        )
    entrypoint_only_dead: int | None = None
    test_only_reachable: int | None = None
    # The IDENTITIES, not only the count (WI-jozah): "reachable only from
    # tests" means the function has tests but no production caller, so the
    # tests are load-bearing for nothing and a 100% coverage gate is actively
    # concealing the deadness — the highest-value cohort in the report, which
    # a consumer must be able to filter, not just count. ``None`` rather
    # than an empty set under non-default seed modes, because "the test-seeded
    # walk did not run" and "it ran and found nobody" are different facts.
    test_only_ids: set[str] | None = None
    if seeds_mode == "production":
        reachable_entrypoint_only = _bfs_reachable(
            entrypoint_seed_ids | view_func_seed_ids, call_graph,
        )
        entrypoint_only_dead = len(production_keys - reachable_entrypoint_only)
        reachable_with_tests = _bfs_reachable(seed_ids | test_symbols, call_graph)
        test_only_ids = (reachable_with_tests - reachable) & production_keys
        test_only_reachable = len(test_only_ids)

    # Dead candidates = production symbols NOT reachable, in the groups the
    # run can see callers of (WI-konil). The rest of the unreached are
    # withheld and listed apart.
    group_of, evidenced_groups = call_evidence_groups(
        nodes, edges, production_keys | test_symbols,
    )
    withheld_no_evidence: list[dict[str, Any]] = []
    withheld_called_by_runtime: list[dict[str, Any]] = []
    dead_candidates = []
    exclude_annotated = getattr(args, "exclude_annotated", False)
    exclude_exports = getattr(args, "exclude_exports", False)

    # Propagate class-level annotations to contained methods (WI-rumij).
    # Spring frameworks typically annotate the controller class (@Controller,
    # @RestController, @Service) without re-annotating each handler method,
    # so methods report no annotations and slip past --exclude-annotated.
    # Build a class-meta-index keyed by class symbol ID, then for each
    # method, also check its containing class's meta when the method's own
    # meta is empty.
    from ..symbol_kinds import type_like_kind_names

    class_meta_by_id: dict[str, dict] = {}
    class_language_by_id: dict[str, Any] = {}
    for node in nodes:
        if node.get("kind") in type_like_kind_names():
            class_meta_by_id[node["id"]] = node.get("meta") or {}
            class_language_by_id[node["id"]] = node.get("language")
    method_to_class: dict[str, str] = {}
    for edge in edges:
        if edge.get("type") == "contains":
            src = edge.get("src", "")
            dst = edge.get("dst", "")
            if src in class_meta_by_id and dst:
                method_to_class[dst] = src

    from ..language_attributes import signalling_decorators

    def _has_annotation_signal(meta: dict, language: Any, on_type: bool = False) -> bool:
        # A language's own attribute (Swift's ``@available``,
        # ``@usableFromInline``) registers nothing: not a signal. On the
        # containing type, only one handing EVERY member to a runtime is.
        decorators = signalling_decorators(
            language, meta.get("decorators") or [], on_type=on_type,
        )
        return bool(decorators or meta.get("annotations") or meta.get("concepts"))

    for sym_id, node in production_symbols.items():
        if sym_id not in reachable:
            # Symbols in generated files are never actionable dead-code
            # targets — you regenerate them, not delete them manually
            # (WI-jifup). Unconditional drop (no opt-in flag) because there
            # is no use case in which the user wants "dead generated code"
            # surfaced. The ranking-side centrality penalty for generated
            # files (WI-tizij / WI-vubad) does not help here, because
            # dead-code-maybe does not use centrality at all.
            sc = node.get("supply_chain") or {}
            if sc.get("is_generated_file"):
                continue
            # --exclude-annotated: skip candidates with decorators,
            # annotations, or framework concepts (these are likely
            # framework-registered callbacks, not linker gaps).
            if exclude_annotated:
                meta = node.get("meta") or {}
                if _has_annotation_signal(meta, node.get("language")):
                    continue
                # Check containing class's annotations too (WI-rumij)
                parent_class_id = method_to_class.get(sym_id)
                if parent_class_id is not None:
                    parent_meta = class_meta_by_id.get(parent_class_id, {})
                    if _has_annotation_signal(
                        parent_meta, class_language_by_id.get(parent_class_id),
                        on_type=True,
                    ):
                        continue
            # Skip candidates that are part of the repo's public API
            # (WI-zafab filter 3) (Symbol.is_exported=True). Exported
            # symbols are reachable by external callers outside the
            # analysis scope — an unreached exported symbol is a
            # definitional false positive for the linker-gap bucket.
            if exclude_exports:
                sc = node.get("supply_chain") or {}
                if sc.get("is_exported"):
                    continue
            # A callable a runtime calls with no call the tree spells (the
            # symbol fact ``called_by_runtime``: an XPCOM refcount or
            # QueryInterface member a macro made, called by smart pointers
            # and XPCOM; a cycle-collection participant's method, called by
            # the collector) is withheld with the fact as its reason: its
            # caller is outside the tree, never a sign it is dead.
            if (node.get("meta") or {}).get("called_by_runtime"):
                withheld_called_by_runtime.append(node)
                continue
            if group_of[sym_id] not in evidenced_groups:
                withheld_no_evidence.append(node)
                continue
            dead_candidates.append(node)

    # WI-vuton heuristic 1: polymorphic dispatch demotion. A method
    # ``Sub.foo`` with zero in-edges in the static call graph is almost
    # certainly reached via virtual dispatch whenever a base-class method
    # ``Base.foo`` IS reachable — callers go through the base statically
    # and the runtime picks the override. Without this, every override of a
    # reachable interface method (the most architecturally important
    # code) would be flagged dead.
    #
    # Implementation: walk ``extends`` / ``inherits`` / ``implements``
    # edges to find each class's transitive ancestors; for each dead
    # method, look for a same-named (last-segment match) method on any
    # ancestor class that IS reachable. The last-segment match is
    # agnostic of the analyzer's qualified-name convention (e.g.
    # ``Cache.delete`` → ``delete``).
    # The edge family is resolved from the registry rather than re-listed
    # here (INV-nosoz), which also covers the Ruby-mixin half of
    # ``includes`` — so a method inherited via ``include SomeModule`` is not
    # reported dead.
    extends_graph: dict[str, set[str]] = {}
    for edge in edges:
        if is_inheritance_edge_record(edge):
            esrc = edge.get("src", "")
            edst = edge.get("dst", "")
            if esrc and edst:
                extends_graph.setdefault(esrc, set()).add(edst)

    class_to_methods: dict[str, list[dict]] = {}
    for edge in edges:
        if edge.get("type") != "contains":
            continue
        csrc = edge.get("src", "")
        cdst = edge.get("dst", "")
        if csrc not in class_meta_by_id or not cdst:
            continue
        method_node = production_symbols.get(cdst)
        if method_node is None or method_node.get("kind") != "method":
            continue
        class_to_methods.setdefault(csrc, []).append(method_node)

    def _ancestors_of(class_id: str) -> set[str]:
        seen: set[str] = set()
        stack = [class_id]
        while stack:
            cur = stack.pop()
            for parent in extends_graph.get(cur, ()):
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return seen

    def _method_basename(name: str) -> str:
        # Handle Ruby's ``Class#method`` separator (WI-kilal) in addition to
        # Python/Java/JS's ``Class.method``. Cross-language analyzers use
        # different conventions: Python ``ClassA.foo``, Ruby
        # ``ClassA#foo``. Strip whichever separator appears last in the
        # qualified name so the heuristic can match same-named methods
        # across an inheritance chain regardless of language.
        if not name:  # pragma: no cover - defensive: production callable Symbols always carry a non-empty name (matches the same guard at the caller a few lines below)
            return ""
        last_sep = max(name.rfind("."), name.rfind("#"))
        return name[last_sep + 1:] if last_sep >= 0 else name

    dispatch_inherited_ids: set[str] = set()
    for node in dead_candidates:
        if node.get("kind") != "method":
            continue
        class_id = method_to_class.get(node["id"])
        if not class_id:
            continue
        method_name = _method_basename(node.get("name", ""))
        if not method_name:  # pragma: no cover
            # Defensive guard: production callable Symbols always carry a
            # non-empty name (Span+name are required at construction).
            continue
        for ancestor_id in _ancestors_of(class_id):
            matched = False
            for ancestor_method in class_to_methods.get(ancestor_id, ()):
                if (
                    _method_basename(ancestor_method.get("name", "")) == method_name
                    and ancestor_method["id"] in reachable
                ):
                    dispatch_inherited_ids.add(node["id"])
                    matched = True
                    break
            if matched:
                break

    if dispatch_inherited_ids:
        dead_candidates = [
            n for n in dead_candidates if n["id"] not in dispatch_inherited_ids
        ]

    # Cross-language string collision: check if dead candidate names
    # appear as substrings in files of a different language.  A hit is
    # a near-certain signal of a missing cross-language reference
    # (HTTP path, RPC method, MQ topic, FFI name).
    cross_lang_hits: dict[str, int] = {}
    config_name_hits: dict[str, int] = {}
    if dead_candidates:
        cross_lang_hits, config_name_hits = _compute_cross_language_hits(
            dead_candidates, repo_root,
        )

    # dispatch:F7 (WI-gavub): consume cross_language_hits as a false-positive
    # DEMOTER, not merely a rank signal. A candidate whose name appears as a
    # string in >= ``--cross-lang-threshold`` other-language files is
    # near-certainly reached via a cross-language path the static call graph
    # misses (framework dispatch like Lit's ``*.render``, an HTTP route, an RPC
    # method, an FFI name) — i.e. NOT dead. The threshold stays > 1 so a single
    # coincidental hit does not exclude (some genuine dead code has low CLH); a
    # threshold <= 0 disables the demoter. Mirrors the dispatch_inherited_ids
    # demoter above (a hard exclusion: no per-candidate dead-confidence score
    # exists to demote proportionally yet).
    #
    # The threshold reads ONLY hits in files of a real other language: a
    # manifest substring is not dispatch evidence (INV-hugit). And the
    # demotions are RECORDED rather than dropped — a hard exclusion that
    # published only a count would leave a wrongly-demoted candidate
    # unreviewable, which is the fail-open direction for a demoter.
    cross_lang_threshold = getattr(args, "cross_lang_threshold", 3)
    cross_lang_demoted_ids: set[str] = set()
    cross_lang_demoted: list[dict[str, Any]] = []
    if cross_lang_threshold > 0:
        cross_lang_demoted = [
            n for n in dead_candidates
            if cross_lang_hits.get(n["id"], 0) >= cross_lang_threshold
        ]
        cross_lang_demoted_ids = {n["id"] for n in cross_lang_demoted}
        if cross_lang_demoted_ids:
            dead_candidates = [
                n for n in dead_candidates
                if n["id"] not in cross_lang_demoted_ids
            ]

    # What only withheld code reaches goes with it (owner ruling on WI-jatob).
    # A candidate the walk from the withheld callables reaches (a
    # cross-language demotion, an override of a reached method, a group with
    # no call evidence, a callable a runtime calls) has no way in but through
    # them: their reasoning
    # covers it, as the second walk's does for code below an unresolved
    # call. Listed apart with the reasons it hangs from, never dropped.
    withheld_by_reason = {
        "cross_language": cross_lang_demoted_ids,
        "dispatch_inherited": dispatch_inherited_ids,
        "no_call_evidence": {n["id"] for n in withheld_no_evidence},
        "called_by_runtime": {n["id"] for n in withheld_called_by_runtime},
    }
    through: dict[str, list[str]] = {}
    for reason, withheld_ids in sorted(withheld_by_reason.items()):
        for reached_id in _bfs_reachable(withheld_ids, call_graph):
            through.setdefault(reached_id, []).append(reason)
    withheld_from_withheld = [n for n in dead_candidates if n["id"] in through]
    dead_candidates = [n for n in dead_candidates if n["id"] not in through]

    # Path/name shape boost: candidates in cross-language directories
    # (api/, rpc/, proto/, ffi/, native/, bindings/, bridge/) or with
    # cross-language naming conventions (handler, _request, _response,
    # serialize, to_json, from_json) are more likely to be missing linker edges.
    shape_boosts: dict[str, int] = {}
    ffi_flags: dict[str, bool] = {}
    for node in dead_candidates:
        boost = _compute_path_shape_boost(node)
        if boost > 0:
            shape_boosts[node["id"]] = boost
        # FFI signature auto-flag (WI-hadap H2). An FFI-shaped candidate
        # is a "free hit" — definitional cross-language boundary.
        if _compute_ffi_signature_flag(node):
            ffi_flags[node["id"]] = True

    # FFI-flagged candidates add to the cross-language signal; ties are
    # ordered fewest signals first, so among otherwise-equal candidates
    # they come last.
    _FFI_RANK_BOOST = 10

    # WI-foliz, after every demoter above so that none of their buckets
    # moves: of what is still a candidate, the callables the second walk
    # reaches are listed apart. Reached once an unresolved call is read as a
    # call that may run what its facts admit is not known to be called, and
    # is not evidence of no caller either.
    withheld_unresolved_call = [n for n in dead_candidates if n["id"] in may_reach]
    dead_candidates = [n for n in dead_candidates if n["id"] not in may_reach]

    # The list stays whole and is shown most confident first
    # (dead_code_structure; owner ruling on WI-jatob). Ties fall to the signals of a
    # missed cross-language edge, fewest first, then the larger function.
    hangs_off = candidate_roots(call_graph, {n["id"] for n in dead_candidates})
    mentions = name_mentions(dead_candidates, nodes, repo_root)
    dead_candidates.sort(
        key=lambda n: (
            cross_lang_hits.get(n["id"], 0)
            + shape_boosts.get(n["id"], 0)
            + (_FFI_RANK_BOOST if ffi_flags.get(n["id"]) else 0),
            config_name_hits.get(n["id"], 0),
            -(n.get("line_span") or 1),
            n["id"],
        ),
    )
    by_candidate_id = {n["id"]: n for n in dead_candidates}
    dead_candidates = [
        by_candidate_id[r["id"]] for r in confidence_order([
            {"id": n["id"], "hangs_off": hangs_off[n["id"]],
             "name_mentions": mentions[n["id"]]}
            for n in dead_candidates
        ])
    ]

    def _reachability_of(symbol_id: str) -> str | None:
        """Which cohort a dead candidate is in — the per-item label (WI-jozah).

        BINARY (``test_only`` / ``unreachable``). A dead candidate is by
        definition unreachable from the PRODUCTION seeds, and those are a
        superset of the entrypoint seeds — so every dead candidate is
        entrypoint-only-dead by construction and an ``entrypoint_only`` label
        would partition nothing. ``entrypoint_only_dead`` stays a summary count
        of a different, larger cohort.

        ``None`` under non-default seed modes: no test-seeded walk ran, so the
        cohort is unknown rather than ``unreachable``. Defaulting there would
        assert a fact the tool did not compute, which is the shape of the defect
        this label exists to fix.
        """
        if test_only_ids is None:
            return None
        return "test_only" if symbol_id in test_only_ids else "unreachable"

    # The groups behind the withheld candidates: how many production
    # callables each has, and how many of them are withheld. Largest first.
    withheld_per_group = Counter(group_of[n["id"]] for n in withheld_no_evidence)
    callables_per_group = Counter(group_of[sym_id] for sym_id in production_symbols)
    no_evidence_groups = [
        {
            "language": language, "kind": kind,
            "callables": callables_per_group[(language, kind)],
            "withheld": withheld,
        }
        for (language, kind), withheld in sorted(
            withheld_per_group.items(), key=lambda item: (-item[1], item[0]),
        )
    ]

    # Summary stats
    total_production = len(production_symbols)
    total_reachable = len(reachable & set(production_symbols.keys()))
    total_dead = len(dead_candidates)
    total_entrypoints = len(seed_ids)

    if seeds_defaulted:
        print(
            "note: defaulting to --seeds production (entrypoints + exported "
            "public API; dispatch:F2). Use --seeds entrypoints for the strict "
            "entry-only view or --seeds all to also seed tests; the summary's "
            "entrypoint_only_dead / test_only_reachable buckets disclose both "
            "cohorts the default folds away.",
            file=sys.stderr,
        )

    if args.format == "json":
        output = {
            "summary": {
                "total_production_functions": total_production,
                "reachable_functions": total_reachable,
                "dead_candidates": total_dead,
                "seed_count": total_entrypoints,
                "seeds_mode": seeds_mode,
                "seeds_defaulted": seeds_defaulted,
                "dead_percent": round(total_dead / max(total_production, 1) * 100, 1),
                # dispatch:F2 disclosure buckets (non-null only in the
                # production headline view): the strict entrypoint-only dead
                # count, and production functions reachable only once tests are
                # seeded (WI-jufih). null under explicit non-default modes.
                "entrypoint_only_dead": entrypoint_only_dead,
                "test_only_reachable": test_only_reachable,
                # The SAME cohort counted over the emitted candidate list
                # rather than over all production symbols (WI-jozah). The two differ
                # and the difference is not an error — ``dead_candidates`` has
                # the FP demoters applied (generated files, cross-language name
                # hits, virtual-dispatch overrides, --exclude-* filters, no call
                # evidence, reached only from withheld code or through an
                # unresolved call), so a
                # test-only symbol can be demoted out of the list while still
                # counting toward ``test_only_reachable``.
                #
                # Both numbers are published because a consumer summing the
                # per-item labels gets the second and would otherwise read the
                # first as a contradiction. Two denominators, each stated, is
                # the L60 discipline — the failure mode is publishing one number
                # and letting the reader guess its scope. (A small fixture where
                # no demoter fires shows the two as equal.)
                "test_only_reachable_candidates": (
                    None if test_only_ids is None
                    else sum(
                        1 for n in dead_candidates if n["id"] in test_only_ids
                    )
                ),
                # How many symbols entered the reachable set via
                # framework-dispatch usage_contexts (view_func position) and
                # how many methods were demoted from dead via inheritance-
                # based virtual-dispatch reasoning. Surfaces the FP-class
                # corrections so consumers can audit them (WI-vuton).
                "demoted_view_func": len(view_func_seed_ids),
                "demoted_dispatch_inherited": len(dispatch_inherited_ids),
                # dispatch:F7 (WI-gavub): candidates excluded because their name
                # appears in >= cross_lang_threshold other-language files
                # (cross-language dispatch / missing-edge false positives).
                "demoted_cross_language": len(cross_lang_demoted_ids),
                # WI-konil: unreached callables NOT reported because no call
                # edge lands on any callable of their language and kind in
                # this run. Not in dead_candidates or dead_percent.
                "withheld_no_call_evidence": len(withheld_no_evidence),
                "withheld_called_by_runtime": len(withheld_called_by_runtime),
                # WI-foliz: unreached callables NOT reported because a walk
                # that reads each unresolved call as a call of what its
                # facts admit does reach them. Not in dead_candidates or
                # dead_percent.
                "withheld_unresolved_call": len(withheld_unresolved_call),
                # WI-jatob: candidates no other candidate alone calls, and
                # unreached callables withheld because only withheld code
                # reaches them (not in dead_candidates or dead_percent).
                "candidate_roots": sum(
                    1 for n in dead_candidates if not hangs_off[n["id"]]
                ),
                "withheld_reached_from_withheld": len(withheld_from_withheld),
                # ADR-0069: callables reached only because a community
                # framework file in the user's channel is installed.
                # Together, not summed per file: two files marking the same
                # callable each keep nothing alone.
                "kept_reachable_by_community_frameworks": len(community_together),
            },
            "dead_candidates": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                    "cross_language_hits": cross_lang_hits.get(n["id"], 0),
                    # Manifest substrings, kept and published but unable to
                    # demote on their own (INV-hugit).
                    "config_name_hits": config_name_hits.get(n["id"], 0),
                    "path_shape_boost": shape_boosts.get(n["id"], 0),
                    "ffi_signature": ffi_flags.get(n["id"], False),
                    # The cohort the summary counts, attached to the record
                    # so it can be selected on (WI-jozah).
                    "reachability": _reachability_of(n["id"]),
                    # WI-jatob: the roots it hangs off ([] for a root), and
                    # how often its name is written elsewhere (never demotes;
                    # null where the count was not taken).
                    "hangs_off": hangs_off[n["id"]],
                    "name_mentions": mentions[n["id"]],
                }
                for n in dead_candidates
            ],
            # The demoter's residue (INV-hugit), disclosed rather than
            # silently dropped — the treatment ``entrypoint_only_dead`` and
            # ``test_only_reachable_candidates`` already get. ALWAYS PRESENT,
            # empty when nothing was demoted: a reader must be able to tell
            # "the demoter ran and took nothing" from "this build has no such
            # bucket", which is this project's absent-versus-empty rule.
            "cross_language_demoted": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "id": n["id"],
                    "cross_language_hits": cross_lang_hits.get(n["id"], 0),
                    "config_name_hits": config_name_hits.get(n["id"], 0),
                }
                for n in cross_lang_demoted
            ],
            # WI-konil. ALWAYS PRESENT, empty when every unreached callable
            # sits in a group the run can see callers of: "nothing was
            # withheld" and "this build has no such rule" must read apart.
            "no_call_evidence_groups": no_evidence_groups,
            "no_call_evidence_withheld": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                }
                for n in withheld_no_evidence
            ],
            # ALWAYS PRESENT, empty when no unreached callable carries the
            # ``called_by_runtime`` fact; ``called_by`` is its reason.
            "called_by_runtime_withheld": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                    "called_by": n["meta"]["called_by_runtime"],
                }
                for n in withheld_called_by_runtime
            ],
            # WI-foliz. ALWAYS PRESENT, empty when no unreached callable is
            # reached through an unresolved call: "nothing was withheld" and
            # "this build has no such rule" must read apart.
            "unresolved_call_withheld": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                }
                for n in withheld_unresolved_call
            ],
            # WI-jatob. ALWAYS PRESENT, empty when no candidate is reached
            # only through withheld code; ``through`` names the withholding
            # rules whose callables reach it.
            "withheld_reached_from_withheld": [
                {
                    "name": n.get("name", ""),
                    "path": n.get("path", ""),
                    "language": n.get("language", ""),
                    "kind": n.get("kind", ""),
                    "line_span": n.get("line_span"),
                    "span": n.get("span"),
                    "id": n["id"],
                    "through": through[n["id"]],
                }
                for n in withheld_from_withheld
            ],
            # ADR-0069. ALWAYS PRESENT, empty when the user's frameworks.d
            # holds no community file; one entry per such file otherwise,
            # with an empty list when it keeps nothing reachable.
            "community_frameworks": [
                {
                    "file": f["file"],
                    "framework": f["framework"],
                    "kept_reachable": [
                        {"id": i, "name": production_symbols[i].get("name", ""),
                         "path": production_symbols[i].get("path", "")}
                        for i in f["kept_reachable"]
                    ],
                }
                for f in community_frameworks
            ],
            # ADR-0069. ALWAYS PRESENT: what the community framework files
            # keep reachable as a whole, including what two of them keep
            # alive between them and neither keeps alone.
            "community_frameworks_together": [
                {"id": i, "name": production_symbols[i].get("name", ""),
                 "path": production_symbols[i].get("path", "")}
                for i in community_together
            ],
        }
        print(json.dumps(
            add_schema_envelope(
                output, view="dead_code_maybe",
                schema_version=DEAD_CODE_MAYBE_SCHEMA_VERSION,
            ),
            indent=2,
        ))
    else:
        # Text format
        print(f"Dead Code Analysis (seeds: {seeds_mode})")
        print(f"{'=' * 50}")
        print(f"Production functions: {total_production}")
        print(f"Entrypoints/seeds:    {total_entrypoints}")
        print(f"Reachable:            {total_reachable}")
        print(f"Potentially dead:     {total_dead} "
              f"({total_dead / max(total_production, 1) * 100:.1f}%)")
        if seeds_mode == "production":
            # dispatch:F2 disclosure buckets.
            print(f"  entrypoint-only view would flag: {entrypoint_only_dead}")
            print(f"  reachable only from tests:       {test_only_reachable}")
        # The demoter's residue is disclosed in the text view too (INV-hugit),
        # and unconditionally — a reader of the default output must be able to
        # tell "nothing was demoted" from "this view does not say".
        print(f"  withheld by cross-language hits: "
              f"{len(cross_lang_demoted)}"
              f"{' (--cross-lang-threshold 0 to see them)' if cross_lang_demoted else ''}")
        # WI-konil, unconditionally for the same reason: a reader must be
        # able to tell "nothing was withheld" from "this view does not say".
        print(f"  withheld, no call evidence:      {len(withheld_no_evidence)}")
        print(f"  withheld, called by a runtime:   {len(withheld_called_by_runtime)}")
        for called_by, count in sorted(Counter(
            n["meta"]["called_by_runtime"] for n in withheld_called_by_runtime
        ).items()):
            print(f"    {called_by}: {count}")
        for group in no_evidence_groups:
            print(
                f"    {group['language']} {group['kind']}: {group['withheld']} of "
                f"{group['callables']} unreached, not reported: no call edge "
                f"lands on any {group['language']} {group['kind']} in this run"
            )
        # WI-foliz, unconditionally for the same reason.
        print(
            "  withheld, reached only through an unresolved call: "
            f"{len(withheld_unresolved_call)}"
        )
        print(
            "  withheld, reached only from withheld code: "
            f"{len(withheld_from_withheld)}"
        )
        # ADR-0069: shown whenever such a file is installed, so a wrong row
        # in a file someone else wrote is easy to spot and remove.
        groups = [
            (f"community file frameworks.d/{f['file']} "
             f"({f['framework'] or 'a framework hypergumbo does not ship'})",
             f["kept_reachable"])
            for f in community_frameworks
        ]
        if community_frameworks:
            groups.append(("community framework files together", community_together))
        for label, kept in groups:
            print(f"  kept reachable by {label}: {len(kept)}")
            for i in kept[:10]:
                node = production_symbols[i]
                print(f"    {node.get('name', '')}  {node.get('path', '')}")
            if len(kept) > 10:
                print(f"    ... and {len(kept) - 10} more")
        print()

        if dead_candidates:
            print(
                "Potentially dead functions, most confident first; under each, "
                "what only it reaches:"
            )
            print(f"{'─' * 70}")

            def _line(n: dict[str, Any], indent: str, width: int) -> str:
                count = mentions[n["id"]]
                # The cohort on the line itself (WI-jozah). A disclosure that
                # exists only under --json is half shipped, and "test-only" is
                # the annotation with an action attached — it says the function
                # has tests and no production caller.
                cohort = (
                    "  [test-only]"
                    if _reachability_of(n["id"]) == "test_only" else ""
                )
                return (
                    f"{indent}{n.get('name', '?'):<{width}} {n.get('path', '?'):<30} "
                    f"{n.get('line_span') or '?':>5} LOC  "
                    f"named elsewhere {'?' if count is None else count}{cohort}"
                )

            roots = [n for n in dead_candidates if not hangs_off[n["id"]]]
            root_position = {n["id"]: i for i, n in enumerate(roots)}
            below: dict[str, list[dict[str, Any]]] = {}
            for n in dead_candidates:
                if hangs_off[n["id"]]:
                    first = min(hangs_off[n["id"]], key=root_position.__getitem__)
                    below.setdefault(first, []).append(n)
            for root in roots[:50]:
                print(_line(root, "  ", 30))
                members = below.get(root["id"], [])
                for n in members[:5]:
                    print(_line(n, "      ", 26))
                if len(members) > 5:  # pragma: no cover
                    print(f"      ... and {len(members) - 5} more")

            if len(roots) > 50:  # pragma: no cover
                print(f"  ... and {len(roots) - 50} more roots")
        else:
            print("No potentially dead functions found.")

    return 0
