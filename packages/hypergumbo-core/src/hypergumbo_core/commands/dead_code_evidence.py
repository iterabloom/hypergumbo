# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``dead-code-maybe`` weighs before it reports a callable.

The candidate universe (``production_callables``), the hops its walk takes
beside the graph's own edges (``value_reference_hops``, ``tied_overload_hops``,
``unresolved_call_hops``; ``tied_overload_edges`` and ``unresolved_call_edges``
yield the same pairs with the edge in place of its caller), the walk
(``_bfs_reachable``), the groups of callables the run can see callers of
(``call_evidence_groups``: an unreached callable of any other group is
withheld, not reported), and the signs that a candidate is reached some other
way: an FFI signature, a path shape, a mention of its name in another
language's files (``_compute_cross_language_hits``).
"""
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final, NamedTuple

from ..axis_meta_keys import call_family_edge_types
from ..candidates import every_site_tied, of_one_callable
from ..dead_code_structure import call_family as _call_family
from ..paths import is_test_node as _is_test_node


# FFI decorator / modifier markers (WI-hadap H2). Presence of any of
# these on a dead-code-maybe candidate is a "free hit" — the candidate
# is definitionally FFI-bound, so a missing linker edge is a
# high-confidence linker gap rather than a noise false positive.
#
# Lower-cased substring fragments of decorator names. Includes:
# - Rust: #[no_mangle], #[pyo3::*], #[napi], #[wasm_bindgen]
# - Python: @ctypes.CFUNCTYPE, @cffi.ffi, @cython.cclass
# - C/C++: JNIEXPORT (declared as a macro, surfaces as modifier/decorator)
# - C#: [DllImport]
#
# Match is substring-insensitive on the decorator/modifier name string
# so pkg.attr forms like ``pyo3::pyfunction`` or ``cython.cclass``
# match on their short name prefix.
_FFI_DECORATOR_FRAGMENTS = (
    "no_mangle",
    "pyo3",
    "napi",
    "wasm_bindgen",
    "cfunctype",
    "dllimport",
    "jniexport",
    "cython",
    "cffi",
    "ctypes",
    "nativegen",
)

# Exact-match modifier strings (as emitted by language analyzers).
_FFI_MODIFIER_EXACT = frozenset({
    "extern",
    "extern \"C\"",
    "native",   # Java native methods
    "dllimport",
})


def _compute_ffi_signature_flag(node: dict) -> bool:
    """Return True if *node* has an FFI-signaling decorator or modifier.

    A dead-code-maybe candidate with an FFI signature is almost certainly a missing cross-language linker edge — it's a
    "free hit" for the prospector. The symbol declares itself as the
    boundary of a language crossing (Rust #[pyo3], Python ctypes,
    C extern "C", C# [DllImport], Java native, etc.), so if nothing
    in the static call graph reaches it, a linker hasn't closed the
    gap yet.

    Checks the candidate's ``meta.decorators`` (list of
    ``{"name": str, ...}`` dicts) and ``meta.modifiers`` or
    top-level ``modifiers`` list. Match is substring-insensitive on
    the decorator name to cover qualified forms like
    ``pyo3::pyfunction`` or ``cython.cclass``.
    """
    meta = node.get("meta") or {}

    decorators = meta.get("decorators") or []
    if isinstance(decorators, list):
        for dec in decorators:
            if isinstance(dec, dict):
                dec_name = dec.get("name", "")
            elif isinstance(dec, str):
                dec_name = dec
            else:
                dec_name = ""
            dec_lower = dec_name.lower()
            for frag in _FFI_DECORATOR_FRAGMENTS:
                if frag in dec_lower:
                    return True

    modifiers = node.get("modifiers") or meta.get("modifiers") or []
    if isinstance(modifiers, list):
        for mod in modifiers:
            if isinstance(mod, str):
                if mod in _FFI_MODIFIER_EXACT or mod.lower() == "jniexport":
                    return True

    return False


def _compute_path_shape_boost(node: dict) -> int:
    """Boost score for candidates with cross-language path/name shapes.

    Candidates in directories named api/, rpc/, proto/, ffi/, native/,
    bindings/, bridge/, or with names containing handler, _request,
    _response, serialize, to_json, from_json are more likely to be
    missing cross-language linker edges than plain internal functions.

    Returns 1 per matching signal (path or name), capped at 2.
    """
    _PATH_SEGMENTS = {
        "api", "rpc", "proto", "ffi", "native", "bindings", "bridge",
    }
    _NAME_FRAGMENTS = (
        "handler", "_request", "_response", "serialize",
        "to_json", "from_json",
    )

    boost = 0
    path = (node.get("path") or "").lower()
    name = (node.get("name") or "").lower()

    # Path segment check
    path_parts = set(path.replace("\\", "/").split("/"))
    if path_parts & _PATH_SEGMENTS:
        boost += 1

    # Name fragment check
    for frag in _NAME_FRAGMENTS:
        if frag in name:
            boost += 1
            break  # only count one name match

    return boost


class CrossLanguageHits(NamedTuple):
    """Two tallies, because a manifest is not a language (INV-hugit).

    ``code`` counts hits in files of a real other language — the only kind
    that is evidence of cross-language DISPATCH, and the only kind the
    threshold reads. ``config`` counts hits in the manifest family
    (``.json`` / ``.yaml`` / ``.yml`` / ``.toml`` / ``.xml`` / ``.html``),
    which is still computed and published per candidate but decides nothing
    on its own.
    """

    code: dict[str, int]
    config: dict[str, int]


#: Extensions the collision scan reads but which are NOT a language. A YAML
#: file naming a Python symbol is a manifest, not a dispatcher (INV-hugit).
_CONFIG_PSEUDO_LANG = "config"


def _compute_cross_language_hits(
    dead_candidates: list[dict],
    repo_root: Path,
) -> CrossLanguageHits:
    """Count cross-language string collisions for dead-code candidates.

    For each dead candidate, checks whether its symbol name appears as a
    substring in files whose language differs from the candidate's language.
    A cross-language hit is a strong signal of a missing linker edge (HTTP
    path, RPC method, MQ topic, FFI name).

    Uses a simple inverted index: collect unique candidate names, then scan
    non-binary files in the repo for occurrences.  Only counts hits in
    files whose extension maps to a different language family.

    Hits in the ``config`` pseudo-language are tallied SEPARATELY and never
    reach the demoter's threshold (INV-hugit). Counted, manifest substrings
    would drive many demotions of symbols (e.g. a private helper) with no
    cross-language dispatch story at all. The rationale in the demoter's own
    comment is DISPATCH; a manifest mentioning a symbol is not that. The
    count is kept and published rather than discarded, so a reviewer can
    still see it.

    Returns a :class:`CrossLanguageHits` of two candidate-ID → count maps.
    """
    # Map file extensions to language families (coarse grouping)
    _EXT_TO_LANG: dict[str, str] = {
        ".py": "python", ".pyi": "python",
        ".go": "go",
        ".java": "java", ".kt": "kotlin", ".kts": "kotlin",
        ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
        ".ts": "typescript", ".tsx": "typescript",
        ".rs": "rust",
        ".rb": "ruby",
        ".c": "c", ".h": "c",
        ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
        ".cs": "csharp",
        ".swift": "swift",
        ".php": "php",
        ".scala": "scala",
        ".ex": "elixir", ".exs": "elixir",
        ".erl": "erlang",
        ".lua": "lua",
        # NOT a language — see CrossLanguageHits. These are scanned and
        # counted, but their tally is kept apart from the threshold.
        ".yaml": _CONFIG_PSEUDO_LANG, ".yml": _CONFIG_PSEUDO_LANG,
        ".json": _CONFIG_PSEUDO_LANG, ".toml": _CONFIG_PSEUDO_LANG,
        ".xml": _CONFIG_PSEUDO_LANG, ".html": _CONFIG_PSEUDO_LANG,
    }

    # Collect unique names from dead candidates, grouped by language
    name_to_candidates: dict[str, list[dict]] = {}
    for candidate in dead_candidates:
        name = candidate.get("name", "")
        # Use the short name (after last dot for methods)
        short_name = name.rsplit(".", 1)[-1] if "." in name else name
        # Skip very short names (too many false positives)
        if len(short_name) < 4:
            continue
        name_to_candidates.setdefault(short_name, []).append(candidate)

    if not name_to_candidates:
        return CrossLanguageHits({}, {})

    # Build set of names to search for
    search_names = set(name_to_candidates.keys())

    # Scan repo files for string occurrences
    hits: dict[str, int] = {}
    config_hits: dict[str, int] = {}
    try:
        for dirpath, _dirnames, filenames in os.walk(repo_root):
            rel_dir = os.path.relpath(dirpath, repo_root)
            # Skip hidden dirs, vendor, node_modules
            # (rel_dir "." is the root itself — not hidden)
            if rel_dir != "." and any(
                part.startswith(".") or part in ("vendor", "node_modules",
                    "third_party", "__pycache__")
                for part in rel_dir.split(os.sep)
            ):
                continue
            for fname in filenames:
                ext = os.path.splitext(fname)[1].lower()
                file_lang = _EXT_TO_LANG.get(ext)
                if not file_lang:
                    continue
                fpath = os.path.join(dirpath, fname)
                try:
                    content = open(fpath, encoding="utf-8", errors="ignore").read()
                except OSError:  # pragma: no cover
                    continue
                # Check each candidate name against this file
                for name in search_names:
                    if name in content:
                        for candidate in name_to_candidates[name]:
                            cand_lang = candidate.get("language", "")
                            # Only count if different language
                            if cand_lang and file_lang != cand_lang:
                                tally = (
                                    config_hits
                                    if file_lang == _CONFIG_PSEUDO_LANG
                                    else hits
                                )
                                tally[candidate["id"]] = (
                                    tally.get(candidate["id"], 0) + 1
                                )
    except OSError:  # pragma: no cover — repo_root unreadable
        pass

    return CrossLanguageHits(hits, config_hits)


#: The kinds of the dead-code candidate universe (``production_callables``),
#: also the dst kinds a value reference reaches (``value_reference_hops``).
_DEAD_CODE_CALLABLE_KINDS: Final[frozenset[str]] = frozenset({"function", "method"})


def production_callables(
    nodes: list[dict],
) -> tuple[dict[str, dict], set[str], set[str]]:
    """Classify function/method symbols for dead-code analysis (docs-prose:F4).

    Returns ``(production_symbols, test_symbols, exported_symbols)``:

    - ``production_symbols`` — non-test function/method nodes keyed by id (the
      dead-code candidate universe; ``dead = production_callables - reachable``).
    - ``test_symbols`` — function/method nodes under a test path.
    - ``exported_symbols`` — production symbols with ``supply_chain.is_exported``
      (public API, reachable by external callers outside the analysis scope —
      WI-zimum).

    A named function so the seed-cohort math in ``cmd_dead_code_maybe`` has
    a single source of truth.
    """
    production_symbols: dict[str, dict] = {}
    test_symbols: set[str] = set()
    exported_symbols: set[str] = set()
    for node in nodes:
        kind = node.get("kind", "")
        if kind not in _DEAD_CODE_CALLABLE_KINDS:
            continue
        # ADR-0031 Class-B synthetic linker stand-ins carry a truthy
        # protocol_origin (and language=None) (INV-disin). They are not real source callables
        # — they are placeholder targets synthesized by linkers — so they must
        # not enter the dead-code candidate universe. Left in, they are all but
        # certainly flagged dead because language-scoped seeds/entrypoints can never match
        # a language=None node. Keyed on protocol_origin (the canonical Class-B
        # marker, biconditional-enforced by the spec validator), NOT framework_role
        # and NOT language-is-None. (Route markers are Class B too, WI-mupal,
        # so they leave the candidate universe here: a marker is a stand-in for a
        # route, and its handler, a real callable, stays a candidate.)
        if node.get("protocol_origin"):
            continue
        path = node.get("path", "")
        if _is_test_node(path, node.get("meta")):
            test_symbols.add(node["id"])
        else:
            production_symbols[node["id"]] = node
            sc = node.get("supply_chain") or {}
            if sc.get("is_exported"):
                exported_symbols.add(node["id"])
    return production_symbols, test_symbols, exported_symbols


def value_reference_hops(
    nodes: list[dict], edges: list[dict],
) -> list[tuple[str, str]]:
    """Walk-only ``(holder, callable)`` pairs: a callable held as a VALUE.

    A function handed to other code as a value -- passed as an argument,
    stored in a dict or an object literal, given as a callback, read by name
    -- is recorded by every analyzer that sees it as a ``references`` edge
    from the code that holds it (python ``function_reference`` /
    ``ast_name_read``, js_ts ``object_field_reference`` /
    ``callback_argument_reference``, kotlin ``callable_reference``, ...), and
    never as a call: what calls it is the code it was handed to, usually
    outside the repository. A walk over call-family edges alone reads such
    a function, and everything only it calls, as dead, although deleting it
    breaks the code that holds it.

    THE RULE is the edge type and the dst's kind, not the evidence or the
    language: a ``references`` edge whose dst is a callable of the dead-code
    universe (``_DEAD_CODE_CALLABLE_KINDS``) becomes a hop from its src, so a
    REACHED holder reaches the value and an unreached holder reaches nothing.
    A ``references`` edge onto a type, a variable or an external is not a
    hop (a type reference is not a use of any callable), nor is an
    ``imports`` of a function (importing is not reading) or a
    ``module_attr_ref``. Like the construction and anchor hops these pairs
    join only the walk's own graph, after entrypoint detection: no emitted
    edge changes.
    """
    callable_ids = {
        n["id"] for n in nodes if n.get("kind") in _DEAD_CODE_CALLABLE_KINDS
    }
    return [
        (edge["src"], edge["dst"])
        for edge in edges
        if edge.get("type") == "references"
        and edge.get("src")
        and edge.get("dst") in callable_ids
    ]


def tied_overload_edges(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
) -> Iterator[tuple[dict[str, Any], str]]:
    """``(edge, candidate)`` for every pair of :func:`tied_overload_hops`: the
    unresolved edge itself, whose line says where the call is written."""
    qualified = {node["id"]: node.get("qualified_name") for node in nodes}
    for edge in edges:
        if edge.get("is_resolved") is not False:
            continue
        meta = edge.get("meta") or {}
        sites = meta.get("candidates_values")
        for ids in sites if isinstance(sites, list) else [meta.get("candidates")]:
            if isinstance(ids, list) and of_one_callable(ids, qualified.get):
                yield from ((edge, i) for i in ids)


def tied_overload_hops(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
) -> list[tuple[str, str]]:
    """Walk-only ``(caller, candidate)`` pairs: every overload an unresolved
    call was left tied among (ADR-0064 ruling 4).

    A call the shared resolution left among several overloads of one name
    on one type is an unresolved stub that keeps them in
    ``meta["candidates"]`` (``<key>_values`` per call site when collapsed
    sites disagree; :mod:`hypergumbo_core.candidates`). Where every
    candidate of a list is a declaration of ONE qualified name (overloads
    of one callable, the owner known), the call runs one of them, and a
    walk that asks what MAY run reaches each: read as no call, the one the
    call really runs would read dead. A list of declarations
    of different qualified names (two packages that each supply a name) is
    not a reach: which owner is meant is what was not known. Derived from
    the candidates' nodes; a cut list (``candidates_cut``) reaches the ones
    it lists. Like the other hops these pairs join only the walk's own
    graph: no emitted edge changes.
    """
    return [(edge["src"], i) for edge, i in tied_overload_edges(nodes, edges)]


def _bare_type_name(written: str | None) -> str:
    """The short name of a type as a call site or a member name writes it:
    no pointer or reference mark, no type arguments, no qualifier."""
    from ..member_names import member_short_name

    head = (written or "").strip().lstrip("*&")
    for opener in "<[( ":
        head = head.split(opener, 1)[0]
    return member_short_name(head) if head else ""


def _call_fact_values(meta: dict[str, Any], key: str) -> list[Any]:
    """One call-site fact of an edge: its value, or every value where the
    call sites collapsed into the edge disagree (``<key>_values``)."""
    values = meta.get(f"{key}_values")
    return list(values) if isinstance(values, list) else [meta.get(key)]


def _takes_argument_count(node: dict[str, Any], count: Any) -> bool:
    """Whether a declaration can take ``count`` arguments. True when either
    side states nothing: only two stated facts that disagree refuse."""
    parameters = (node.get("meta") or {}).get("parameters")
    if not isinstance(count, int) or not isinstance(parameters, list):
        return True
    if not all(isinstance(parameter, dict) for parameter in parameters):
        return True
    if any(
        "..." in f"{parameter.get('name', '')}{parameter.get('type', '')}"
        or str(parameter.get("name", "")).startswith("*")
        for parameter in parameters
    ):
        return True
    required = sum(1 for parameter in parameters if not parameter.get("default"))
    return required <= count <= len(parameters)


def unresolved_call_edges(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
) -> Iterator[tuple[dict[str, Any], str]]:
    """``(edge, callable)`` for every pair of :func:`unresolved_call_hops`,
    whose rules these are: the unresolved edge itself, whose line says where
    the call is written."""
    from ..member_names import member_owner, member_short_name
    from ..symbol_kinds import type_like_kind_names

    by_id = {node["id"]: node for node in nodes}
    qualified = {node["id"]: node.get("qualified_name") for node in nodes}
    type_kinds = type_like_kind_names()
    callables: dict[tuple[str, str], list[dict[str, Any]]] = {}
    declared_types: set[tuple[str, str]] = set()
    for node in nodes:
        if node.get("protocol_origin"):
            continue
        key = (_call_family(node.get("language")), member_short_name(node.get("name") or ""))
        if node.get("kind") in _DEAD_CODE_CALLABLE_KINDS:
            callables.setdefault(key, []).append(node)
        elif node.get("kind") in type_kinds:
            declared_types.add(key)

    call_family_types = call_family_edge_types()
    for edge in edges:
        if edge.get("is_resolved") is not False or edge.get("type") not in call_family_types:
            continue
        meta = edge.get("meta") or {}
        if every_site_tied(meta, qualified.get) and not any(
            _call_fact_values(meta, "candidates_cut")
        ):
            continue
        caller = by_id.get(edge.get("src", "")) or {}
        family = _call_family(meta.get("evidence_lang") or caller.get("language"))
        callee = (
            meta.get("callee_name")
            or (edge.get("dst_ref") or {}).get("name")
            or (by_id.get(edge.get("dst", "")) or {}).get("name")
            or ""
        )
        candidates = callables.get((family, member_short_name(callee)), []) if callee else []
        counts = _call_fact_values(meta, "argument_count")
        candidates = [
            node for node in candidates
            if any(_takes_argument_count(node, count) for count in counts)
        ]
        receiver_types = {
            _bare_type_name(written)
            for fact in ("receiver_type_hint", "qualifier")
            for written in _call_fact_values(meta, fact) if written
        } - {""}
        if receiver_types:
            in_tree = {name for name in receiver_types if (family, name) in declared_types}
            if not in_tree:
                continue
            own = [
                node for node in candidates
                if _bare_type_name(member_owner(node.get("name") or "")) in in_tree
            ]
            candidates = own or candidates
        yield from ((edge, node["id"]) for node in candidates)


def unresolved_call_hops(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
) -> list[tuple[str, str]]:
    """Walk-only ``(caller, callable)`` pairs: what an unresolved call may run
    (WI-foliz).

    A call the run did not bind is an edge to a stand-in. It keeps the
    callee's name and the facts read at the call site, and the run declined
    to choose among the declarations of that name: unresolved beats a guess
    (ADR-0064). The call still runs one of them, or something outside the
    tree. Read as "no call", it makes a function whose only recorded way in
    is such a call look unreached, with everything only it reaches.

    A call admits a function or method when all of these hold:

    * the same language family (``dead_code_structure.call_family``) and the same
      short name;
    * an argument count the declaration can take, where the call states one
      and the declaration states its parameters;
    * where the call states its receiver's type (``receiver_type_hint`` or
      ``qualifier``): the type is one the tree declares, and the callable is
      that type's own member if the type has a member of the name. A type
      with no such member narrows nothing, since the member may be an
      ancestor's. A type the tree does not declare admits nothing: the call
      runs code outside the tree.

    A call left tied among the overloads of ONE callable at every site it
    stands for (``candidates.every_site_tied``), with no list cut, admits
    nothing here: the first walk already reaches each of them
    (``tied_overload_hops``), and the tie says the call runs one of them, not
    a namesake elsewhere. A cut list (``candidates_cut``) does not name the
    declarations left out, which may be other callables: it admits as before.

    These pairs are for a walk that asks what MAY be reached. They are not
    evidence that any one of them is called, they join no emitted edge, and
    a common name (``get``, ``close``) admits every holder of it.
    """
    return [(edge["src"], i) for edge, i in unresolved_call_edges(nodes, edges)]


def call_evidence_groups(
    nodes: list[dict], edges: list[dict], callable_ids: set[str],
) -> tuple[dict[str, tuple[str, str]], set[tuple[str, str]]]:
    """Which ``(language, kind)`` groups of callables the run can see callers of.

    Returns ``(group_of, evidenced)``: each id in ``callable_ids`` (the
    view's own universe: production and test functions and methods, no
    stand-ins) mapped to its ``(language, kind)``, and the groups for which
    the run holds at least one call-family edge (``calls`` / ``instantiates``)
    landing on a member.

    That one edge is the POSITIVE evidence ``dead-code-maybe`` needs before
    it reads "no edge reaches this callable" as "nothing calls it" (WI-konil).
    An analyzer that emits no call edges onto a kind of symbol leaves every
    such symbol unreached: the instrument is absent, and its silence is not a
    finding. Only a call-family edge counts. A ``dispatches_to`` or ``wraps``
    edge shows that a linker connected a route or a decorator, not that the
    analyzer resolves call sites; a call landing on a linker stand-in or on
    another kind shows nothing about this one.

    What it does not measure: one edge clears its whole group, so an
    analyzer that resolves one call in a thousand is treated as seeing
    callers. The rule separates "no instrument" from "an instrument"; it
    does not grade the instrument.
    """
    group_of = {
        n["id"]: (n.get("language") or "", n.get("kind", ""))
        for n in nodes if n["id"] in callable_ids
    }
    call_family = call_family_edge_types()
    evidenced = {
        group_of[dst]
        for edge in edges
        if edge.get("type") in call_family
        and (dst := edge.get("dst", "")) in group_of
    }
    return group_of, evidenced


def _bfs_reachable(
    seed_ids: set[str], call_graph: dict[str, list[str]],
) -> set[str]:
    """Return all symbol ids reachable from *seed_ids* over *call_graph*."""
    reachable: set[str] = set()
    queue = list(seed_ids)
    visited: set[str] = set(seed_ids)
    while queue:
        current = queue.pop()
        reachable.add(current)
        for neighbor in call_graph.get(current, []):
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append(neighbor)
    return reachable
