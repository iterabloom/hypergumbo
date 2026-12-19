# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clojure analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse Clojure files and extract:
- Namespace definitions (ns)
- Function definitions (defn, defn-)
- Variable definitions (def, defonce)
- Macro definitions (defmacro)
- Protocol definitions (defprotocol)
- Record/type definitions (defrecord, deftype)
- Multimethod definitions (defmulti) and their implementations (defmethod,
  emitted as ``method`` — a first-class callable kind here)
- Per-symbol ``meta`` (visibility, and ``constructed_from`` for def forms
  whose value is a constructor call), cyclomatic complexity and line span
- A ``shape_id`` for each callable (``defn``, ``defmacro``, ``defmethod``),
  hashed from its whole def form, the body forms included (spec §6
  ``shape_id``; :func:`_extract_symbols_from_file`). The grammar gives every
  form as a list of symbols, so the shape keeps the text of the control-flow
  forms (:data:`_CLOJURE_SHAPE_KEYWORDS`): ``(if c a b)`` and ``(max c a b)``
  are two skeletons, ``(max c a b)`` and ``(min c a b)`` one.
- Function call relationships: a call in a ``defn`` starts at it (found
  by position); a call that runs when the namespace loads (a top-level
  form, a ``def`` value, a script's guarded block) starts at the file node
  (INV-foluz; :func:`_call_anchor`); a call in another body form
  (``defmethod``, ``defmacro``, ...) makes no edge and no stub
- A Babashka script's main guard, ``(when (= *file* (System/getProperty
  "babashka.file")) ...)``: the file node carries the ``main_guard`` concept
  (framework ``babashka``), the entry kind of Python's ``if __name__ ==
  "__main__":`` (ADR-0063, a program start)
- Require/import statements
- UsageContext records for framework pattern matching (Ring/Compojure routes)

If tree-sitter with Clojure support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Parse all files, extract their symbols, and note which files
   declare each namespace (an ``ns`` form)
2. Pass 2: Extract each file's calls and its table of imports

The base class handles grammar checking, parser creation and result
assembly. This module provides the Clojure-specific extraction logic and
overrides ``_find_source_files`` so ``.edn`` data files are not parsed as
source and a ``.bb`` file is read when it is a Babashka script rather than
BitBake, and ``analyze`` so that the tables are handed over.

Call resolution (ADR-0064)
--------------------------
The analyzer binds a call only on what Clojure's own rule gives it in the
file (:class:`_FileCalls`): an unqualified symbol is a local, else a var of
the current namespace, else a var referred into it. A local called as a
function makes no edge; a var of the namespace is bound (``same_module``),
as is ``ns/f`` written with the current namespace (``qualified``) and a
construction of the namespace's own record or type. Every other call is an
unresolved stub with the facts of its site (``qualifier`` as written,
``call_construct``, ``argument_count``, ``instantiates``), and each file
hands over one ``ImportScope`` of FILES (:func:`_tables`): one file is
one namespace, found by its ``ns`` form at the path the namespace names,
the platform's load order deciding between ``.clj``, ``.cljs``, ``.cljc``
and a Babashka script's ``.bb`` (Babashka looks for ``.bb`` first, then
``.clj``, then ``.cljc``). A ``.cljc`` file is compiled for the JVM and for ClojureScript;
where the two builds do not load the same files (``log.clj`` and
``log.cljs``, or two branches of a reader conditional), the table carries
one table per build, and a call is bound to each build's callee (owner
ruling 2026-11-29). The shared linkers bind a stub through that table.
There is no
run-wide lookup by name and no screen of ``clojure.core`` names: with no
binding in the table, a core call stays open whatever the tree declares
(the shared name step is off: ``library_names_screened`` is False).

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Uses tree-sitter-language-pack for grammar (clojure)
- Two passes give pass 2 every file's namespace
- Same pattern as other tree-sitter analyzers for consistency

Clojure-Specific Considerations
-------------------------------
- Clojure is a Lisp with S-expression syntax
- defn creates public functions, defn- creates private functions
- ns declares namespace with :require for imports
- Macros are first-class and common in idiomatic Clojure
- Protocols provide interface-like polymorphism
- Records are value types implementing protocols
- Multimethods provide ad-hoc polymorphism via dispatch function

Callable identity (WI-tusad)
----------------------------
``defn``/``defn-``, ``defmacro``, ``defmethod`` and ``defmulti`` mint the
ADR-0035 producer stable_id at construction, through
``overload_arity.declared_arity_stable_id``, instead of riding the backstop
floor (where two same-name forms in one file null each other). Inputs:

- the scope chain: the var's namespace-qualified name ``ns/name`` (every def
  form interns a namespace-level var, however deeply it is nested), from the
  file's latest ``(ns ...)`` form, or the bare name before any;
- for a ``defmethod``, its dispatch value, appended to that chain with its
  whitespace and commas collapsed (``area :circle``), so the methods of one
  multimethod hash apart and reformatting a vector value moves nothing;
- the parameters, written to ``meta["parameters"]``. A multi-arity form is
  ONE node whose arity bodies merge into one list: the longest fixed body's
  parameters, those past the shortest body's count marked ``default``, and a
  ``& rest`` as the variadic entry. So ``([x] ...) ([x y] ...)`` admits one or
  two arguments, and a later ``(defn run ([x] x) ([x y] ...))`` hashes apart
  from an earlier ``(defn run [x] x)``. Non-contiguous arities (``[x]`` and
  ``[x y z]``) merge to one to three, which ``narrow_by_arity`` reads as a
  superset. A ``defmulti`` declares no parameters (its dispatch function
  does), so it takes the zero-parameter formula.

Visibility is not an input: ``defn`` -> ``defn-`` is the same var.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, NamedTuple, Optional

from hypergumbo_core.discovery import classify_dot_bb_file, find_files
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import Edge, NodeId, Span, StableId, Symbol, UsageContext, make_pass_id
from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.axis_meta_keys import write_meta_key
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, declared_arity, declared_arity_stable_id, parameter_entry,
)

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("clojure")

# INV-loguk: Clojure callable kinds get non-null cyclomatic_complexity /
# line_span via the homoiconic head-symbol walker. Non-callable def forms
# (variable/protocol/record/type/multimethod) and the ns ``module`` symbol
# share the emit site and stay None.
_CLOJURE_CALLABLE_KINDS: frozenset[str] = frozenset({"function", "macro", "method"})

#: The words whose text a callable's ``shape_id`` keeps
#: (``FileAnalysis.shape_keywords``): Clojure's control-flow special forms
#: (clojure.org, "Special Forms": ``if``, ``do``, ``let``, ``loop``, ``recur``,
#: ``fn``, ``try``/``catch``/``finally``, ``throw``) and the ``clojure.core``
#: macros that branch, loop or bind for a body. The grammar gives each as a
#: plain symbol, so without them ``(if c a b)`` and ``(max c a b)`` would be
#: one skeleton. Ordinary function names are never listed.
_CLOJURE_SHAPE_KEYWORDS: frozenset[str] = frozenset({
    "if", "if-not", "if-let", "if-some", "when", "when-not", "when-let",
    "when-some", "when-first", "cond", "condp", "cond->", "cond->>", "case",
    "loop", "recur", "do", "let", "letfn", "fn", "doseq", "dotimes", "for",
    "while", "try", "catch", "finally", "throw", "and", "or",
})

#: Where those words count (``FileAnalysis.shape_keyword_heads``): only as the
#: first named child of a list form, its operator. A parameter or local
#: spelled ``case`` (in a ``[case]`` vector, or as an argument) is a name.
_CLOJURE_SHAPE_KEYWORD_HEADS: frozenset[str] = frozenset({"list_lit"})


def find_clojure_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Clojure files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)




def _get_sym_name(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract symbol name from sym_lit node."""
    name_node = find_child_by_type(node, "sym_name")
    if name_node:
        return node_text(name_node, source)
    return node_text(node, source)  # pragma: no cover - fallback for unusual nodes


def _extract_clojure_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a Clojure defn form.

    Clojure functions use vector syntax for parameters:
    (defn name [param1 param2] body) -> [param1, param2]
    (defn name [x y & rest] body) -> [x, y, & rest]

    Returns signature string like "[x, y]" or None if not found.
    """
    # Find the vector literal (vec_lit) containing parameters
    # It should be after the function name
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 3:
        return None  # pragma: no cover - malformed defn

    # children[0] = defn/defn-, children[1] = name, children[2+] = docstring/params/body
    for i in range(2, len(children)):
        child = children[i]
        if child.type == "vec_lit":
            # Extract parameter names from vector
            params: list[str] = []
            for vec_child in child.children:
                if vec_child.type == "sym_lit":
                    param_name = _get_sym_name(vec_child, source)
                    params.append(param_name)
            if params:
                return "[" + ", ".join(params) + "]"
            return "[]"

    return None  # pragma: no cover - no params found



def _clojure_constructed_from(
    inner: "list[tree_sitter.Node]", source: bytes,
) -> "str | None":
    """The callee of a ``def``'s value form, for ``meta['constructed_from']``.

    ``(def app (make-c))`` -> ``"make-c"``. Clojure has no ``new`` keyword in
    idiomatic code — objects come from factory functions — so the same rule
    the other analyzers apply (record the callee of a call-valued binding)
    lands on the s-expression's head symbol.

    ``inner`` is the def form's children; index 2 is the value form when
    present. A value that is not a call (``(def n 3)``) or whose head is not
    a plain symbol (``(def x ((f) 1))``) yields None rather than a guess.
    """
    if len(inner) < 3:
        return None
    value = inner[2]
    if value.type != "list_lit":
        return None
    head = next(
        (c for c in value.children if c.type not in ("(", ")")), None,
    )
    if head is None or head.type != "sym_lit":
        return None
    return _get_sym_name(head, source) or None



def _clojure_def_meta(
    visibility: str,
    constructed_from: "str | None",
    parameters: "list[dict[str, object]] | None" = None,
) -> "dict[str, object] | None":
    """Assemble a def's meta, omitting the dict entirely when empty.

    Kept as a helper so adding a key later cannot silently drop another —
    the shape that made a conditional literal fragile.
    """
    meta: dict[str, object] = {}
    if visibility == "private":
        meta["visibility"] = visibility
    if constructed_from:
        meta["constructed_from"] = constructed_from
    if parameters is not None:
        meta[PARAMETERS_KEY] = parameters
    return meta or None


#: Kinds whose stable_id the producer mints (see the module docstring).
_CLOJURE_IDENTITY_KINDS: frozenset[str] = frozenset(
    {"function", "macro", "method", "multimethod"}
)

#: Kinds whose form carries a parameter vector (or several arity bodies).
_CLOJURE_PARAMETER_KINDS: frozenset[str] = frozenset(
    {"function", "macro", "method"}
)

#: Children of a parameter vector that are not parameters.
_NON_PARAMETER_NODES: frozenset[str] = frozenset(
    {"[", "]", "meta_lit", "old_meta_lit", "comment", "dis_expr"}
)


def _collapse(text: str) -> str:
    """``text`` with commas (whitespace in Clojure) and runs of space collapsed."""
    return " ".join(text.replace(",", " ").split())


def _vector_parameters(
    vec: "tree_sitter.Node", source: bytes,
) -> list[dict[str, object]]:
    """``meta["parameters"]`` entries of one parameter vector ``[x {:keys [a]} & more]``.

    Each form is one parameter (a destructuring map or vector included, named
    by its collapsed text); the form after ``&`` is the variadic one.
    """
    entries: list[dict[str, object]] = []
    rest = False
    for child in vec.children:
        if child.type in _NON_PARAMETER_NODES:
            continue
        if child.type == "sym_lit":
            name = _get_sym_name(child, source)
            if name == "&":
                rest = True
                continue
        else:
            name = _collapse(node_text(child, source))
        entries.append(parameter_entry(name, variadic=rest))
    return entries


def _merge_arity_bodies(
    bodies: "list[list[dict[str, object]]]",
) -> list[dict[str, object]]:
    """One parameter list for a multi-arity form (see the module docstring)."""
    if len(bodies) == 1:
        return bodies[0]
    fixed = [[e for e in body if not e.get("variadic")] for body in bodies]
    required = min(len(f) for f in fixed)
    longest = max(fixed, key=len)
    merged = [
        parameter_entry(str(e["name"]), default=i >= required)
        for i, e in enumerate(longest)
    ]
    merged.extend(
        next(([e] for body in bodies for e in body if e.get("variadic")), []),
    )
    return merged


def _clojure_parameters(
    forms: "list[tree_sitter.Node]", source: bytes,
) -> "list[dict[str, object]] | None":
    """The parameters of a callable def form from the forms after its name.

    ``forms`` starts after the name (after the dispatch value of a
    ``defmethod``). A docstring and an attribute map are skipped; then either
    one parameter vector or a run of ``([params] body)`` arity bodies follows.
    None when neither does (a malformed or macro-generated form).
    """
    rest = [f for f in forms if f.type not in ("str_lit", "map_lit")]
    if rest and rest[0].type == "vec_lit":
        return _vector_parameters(rest[0], source)
    bodies: list[list[dict[str, object]]] = []
    for form in rest:
        if form.type != "list_lit":
            break
        head = next((c for c in form.children if c.type != "("), None)
        if head is None or head.type != "vec_lit":
            break
        bodies.append(_vector_parameters(head, source))
    return _merge_arity_bodies(bodies) if bodies else None


def _is_def_form(sym_name: str) -> tuple[str, str] | None:
    """Check if a symbol name is a def-like form.

    Returns (kind, "public"|"private") if it's a def form, None otherwise.
    """
    defs = {
        "def": ("variable", "public"),
        "defonce": ("variable", "public"),
        "defn": ("function", "public"),
        "defn-": ("function", "private"),
        "defmacro": ("macro", "public"),
        "defprotocol": ("protocol", "public"),
        "defrecord": ("record", "public"),
        "deftype": ("type", "public"),
        "defmulti": ("multimethod", "public"),
        "defmethod": ("method", "public"),
    }
    return defs.get(sym_name)


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    analysis: FileAnalysis,
) -> None:
    """Add every symbol of a parsed Clojure file to ``analysis``.

    A callable (``defn``, ``defmacro``, ``defmethod``) hands over its whole
    def form, head and body forms both, for its ``shape_id``
    (``FileAnalysis.add_symbol``'s ``shape_from``; spec §6 ``shape_id``). Shape
    only: the docstring is left to the base loop's position lookup, as before.

    Detects:
    - ns (namespace)
    - defn, defn- (functions)
    - def, defonce (variables)
    - defmacro (macros)
    - defprotocol (protocols)
    - defrecord, deftype (records/types)
    - defmulti (multimethods)

    ``add_symbol`` gives a second same-name declaration on one line its
    ``@<column>`` (ADR-0036 Ruling 1) before the edge pass reads an id.
    """
    current_ns = ""

    for node in iter_tree(tree.root_node):
        if node.type == "list_lit":
            children = node.children
            # Skip parens
            inner = [c for c in children if c.type not in ("(", ")")]

            if inner and inner[0].type == "sym_lit":
                first_sym = _get_sym_name(inner[0], source)

                # Handle ns (namespace) form
                if first_sym == "ns" and len(inner) > 1:
                    if inner[1].type == "sym_lit":
                        ns_name = _get_sym_name(inner[1], source)
                        current_ns = ns_name
                        start_line = node.start_point[0] + 1
                        end_line = node.end_point[0] + 1
                        span = Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        )
                        sym_id = make_symbol_id("clojure", file_path, start_line, end_line, ns_name, "module")
                        analysis.add_symbol(Symbol(
                            id=sym_id,
                            name=ns_name,
                            qualified_name=ns_name,
                            kind="module",
                            language="clojure",
                            path=file_path,
                            span=span,
                            origin=PASS_ID,
                            origin_run_id=run_id,
                        ))

                # Handle def forms
                def_info = _is_def_form(first_sym)
                if def_info and len(inner) > 1:
                    kind, visibility = def_info
                    if inner[1].type == "sym_lit":
                        def_name = _get_sym_name(inner[1], source)
                        start_line = node.start_point[0] + 1
                        end_line = node.end_point[0] + 1
                        span = Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        )
                        sym_id = make_symbol_id("clojure", file_path, start_line, end_line, def_name, kind)

                        # Extract signature for functions
                        signature = None
                        if kind == "function":
                            signature = _extract_clojure_signature(node, source)

                        is_callable = kind in _CLOJURE_CALLABLE_KINDS
                        parameters: "list[dict[str, object]] | None" = None
                        stable_id: "StableId | None" = None
                        if kind in _CLOJURE_IDENTITY_KINDS:
                            qualified = (
                                f"{current_ns}/{def_name}" if current_ns else def_name
                            )
                            after_name = inner[2:]
                            if kind == "method" and after_name:
                                qualified += " " + _collapse(
                                    node_text(after_name[0], source),
                                )
                                after_name = after_name[1:]
                            if kind in _CLOJURE_PARAMETER_KINDS:
                                parameters = _clojure_parameters(after_name, source)
                            stable_id = declared_arity_stable_id(
                                kind=kind, lang="clojure", path=file_path,
                                name=def_name, qualified_name=qualified,
                                arity=declared_arity(
                                    None if parameters is None
                                    else {PARAMETERS_KEY: parameters},
                                ),
                            )
                        analysis.add_symbol(Symbol(
                            id=sym_id,
                            stable_id=stable_id,
                            name=def_name,
                            qualified_name=_declared_name(kind, current_ns, def_name),
                            kind=kind,
                            language="clojure",
                            path=file_path,
                            span=span,
                            origin=PASS_ID,
                            origin_run_id=run_id,
                            signature=signature,
                            meta=_clojure_def_meta(
                                visibility,
                                _clojure_constructed_from(inner, source),
                                parameters,
                            ),
                            cyclomatic_complexity=(
                                compute_cyclomatic_complexity(node, "clojure")
                                if is_callable else None
                            ),
                            line_span=(
                                end_line - start_line + 1 if is_callable else None
                            ),
                        ), shape_from=node if is_callable else None)


def _declared_name(kind: str, namespace: str, name: str) -> Optional[str]:
    """``Symbol.qualified_name`` of a def form: ``ns/name``, the var as
    Clojure writes it qualified (``/`` separates a namespace from a name; the
    name is not a stable-id input, ``ns/name`` already is). ``None`` before any
    ``ns`` form, and for a ``defmethod``, which interns no var (it adds a
    method to a multimethod declared by ``defmulti``, often in another
    namespace)."""
    return f"{namespace}/{name}" if namespace and kind != "method" else None


def _find_enclosing_defn(
    node: "tree_sitter.Node", source: bytes, defn_at: dict[tuple[int, int], Symbol],
) -> Symbol | None:
    """The innermost ``defn`` / ``defn-`` around ``node``, found by POSITION
    (``defn_at``: the file's functions by the line and column their form
    starts at). Two ``defn`` of one name in a file are two symbols, and a call
    in the first is the first's."""
    current = node.parent
    while current:
        if current.type == "list_lit":
            inner = [c for c in current.children if c.type not in ("(", ")")]
            if (
                inner and inner[0].type == "sym_lit"
                and _get_sym_name(inner[0], source) in ("defn", "defn-")
            ):
                sym = defn_at.get((current.start_point[0] + 1, current.start_point[1]))
                if sym is not None:
                    return sym
        current = current.parent
    return None


#: Forms whose body does not run when the file loads: it runs when the var
#: they define is invoked (a macro, a method, a test the runner calls), or
#: never (``comment``, the rich-comment block). A call inside one other than
#: ``defn`` / ``defn-`` (whose symbol is the anchor) is left without an
#: anchor, as before: anchoring it on the file would claim it runs at load.
#: A ``fn`` literal is not here: one bound to a top-level name is anchored on
#: the file, INV-foluz's rule for a function literal at module level.
_DEFERRED_BODY_FORMS = frozenset({
    "defmacro", "defmethod", "defmulti", "defprotocol", "defrecord", "deftype",
    "extend-type", "extend-protocol", "reify", "proxy", "deftest", "comment",
})


def _call_anchor(
    node: "tree_sitter.Node", source: bytes,
    defn_at: dict[tuple[int, int], Symbol], file_id: NodeId,
) -> Optional[NodeId]:
    """The id a call at ``node`` starts at, or ``None`` for no edge.

    Inside a ``defn`` / ``defn-``: that function. Inside another form whose
    body runs later (:data:`_DEFERRED_BODY_FORMS`): ``None``. Anywhere else
    the call runs when the namespace loads (a top-level form, a ``def``
    value, a script's ``(when (= *file* ...) ...)``), so it is anchored on
    the file node (INV-foluz, ``base.file_anchor_symbol``'s rule), which is
    reached when the file is (``anchor_execution``). These calls used to make
    no edge at all.
    """
    caller = _find_enclosing_defn(node, source, defn_at)
    if caller is not None:
        return caller.id
    current = node.parent
    while current is not None:
        if current.type == "list_lit":
            inner = [c for c in current.children if c.type not in ("(", ")")]
            if inner and inner[0].type == "sym_lit" and (
                _get_sym_name(inner[0], source) in _DEFERRED_BODY_FORMS | {"defn", "defn-"}
            ):
                return None
        current = current.parent
    return file_id


#: Threading macros: each step after the first argument is a call, and a
#: bare symbol step (``(-> z f)``) calls that function with no parentheses.
#: ``cond->`` / ``cond->>`` alternate a test and a step, so only every second
#: argument after the first is a step.
_THREADING_FORMS = frozenset({"->", "->>", "some->", "some->>"})
_COND_THREADING_FORMS = frozenset({"cond->", "cond->>"})

#: Children of a form that are not forms of their own: a comment, a ``#_``
#: discarded form, a metadata prefix.
_NOT_FORMS = frozenset({"comment", "dis_expr", "meta_lit", "old_meta_lit"})


def _forms(node: "tree_sitter.Node") -> "list[tree_sitter.Node]":
    """The forms of a list, vector or map, in order (no brackets, comments,
    discarded forms or metadata)."""
    return [c for c in node.children if c.is_named and c.type not in _NOT_FORMS]


def _kwd_name(node: "tree_sitter.Node", source: bytes) -> str:
    """``require`` for ``:require``; ``""`` for a form that is not a keyword."""
    name = find_child_by_type(node, "kwd_name") if node.type == "kwd_lit" else None
    return node_text(name, source) if name is not None else ""


def _steps(head: str, forms: "list[tree_sitter.Node]") -> "list[tree_sitter.Node]":
    """The forms a threading form (``doto`` too) passes its value into."""
    if head in _THREADING_FORMS or head == "doto":
        return forms[2:]
    if head in _COND_THREADING_FORMS:
        return forms[3::2]
    return []


def _threaded_callees(head: str, forms: "list[tree_sitter.Node]") -> "list[tree_sitter.Node]":
    """The bare symbols a threading form calls (``topmost`` in
    ``(-> z (find-pred p) topmost)``). A parenthesised step is a list of its
    own, and the walk reaches it as a call already."""
    if head == "doto":
        return []
    return [step for step in _steps(head, forms) if step.type == "sym_lit"]


def _argument_count(call: "tree_sitter.Node", forms: "list[tree_sitter.Node]", source: bytes) -> int:
    """How many arguments the list ``call`` passes its head: the forms after
    the head, and the value a threading form or ``doto`` puts first when the
    list is one of its steps."""
    count = len(forms) - 1
    parent = call.parent
    if parent is not None and parent.type == "list_lit":
        outer = _forms(parent)
        if outer and outer[0].type == "sym_lit" and call in _steps(_get_sym_name(outer[0], source), outer):
            count += 1
    return count


#: Clojure's special forms: no var is called, so a list headed by one makes no
#: edge and no stub. From the reference's "Special Forms" page (which lists
#: ``let``, ``fn`` and ``loop`` with them, macros over ``let*``, ``fn*`` and
#: ``loop*``) and its "Java Interop" page (``.``, ``new``, ``set!``), plus the
#: starred forms the core macros expand to. Written from memory: the reference
#: (clojure.org) is not on the allowlist. ``new`` is read as a construction
#: before this list is asked.
_SPECIAL_FORMS = frozenset({
    "def", "if", "do", "let", "let*", "quote", "var", "fn", "fn*", "loop", "loop*",
    "recur", "throw", "try", "catch", "finally", "monitor-enter", "monitor-exit",
    ".", "new", "set!", "letfn*", "case*", "deftype*", "reify*", "import*",
})

#: Kinds whose form interns a var in the namespace of its file, so that a bare
#: call of the name in that namespace calls it. A ``defmethod`` adds a method
#: to a multimethod's var (the ``defmulti`` is the var); a ``defrecord`` /
#: ``deftype`` defines a class (constructed, not called); a protocol's own
#: name is a map that no code calls.
_VAR_KINDS = frozenset({"function", "macro", "variable", "multimethod"})

#: Kinds a ``(Name. x)`` / ``(new Name x)`` of the namespace constructs.
_CLASS_KINDS = frozenset({"record", "type"})

#: Forms that bind locals: their parameter vectors (``fn`` and the def forms
#: of a callable) or their binding vector (``let`` and its kin). A call of a
#: name one of them binds calls the local value, not a var. ``binding`` is not
#: here: it rebinds vars.
_FN_FORMS = frozenset({"fn", "fn*", "bound-fn", "defn", "defn-", "defmacro", "defmethod"})
_LET_FORMS = frozenset({
    "let", "let*", "loop", "loop*", "when-let", "if-let", "when-some", "if-some",
    "when-first", "with-open", "with-local-vars", "dotimes", "for", "doseq",
})

#: ``%``, ``%1``, ``%&``: the arguments of a ``#(...)`` literal.
_ANON_ARGUMENT = re.compile(r"^%(\d+|&)?$")


def _pattern_names(pattern: "tree_sitter.Node", source: bytes, names: set[str]) -> None:
    """The locals a binding form binds (``x``, ``[a & more]``, ``{:keys [k]
    :as m}``, ``{v :v}``) into ``names``. In a map the keys are the binding
    forms and the values the keys looked up; ``:or`` holds defaults. A form
    after ``:-`` is a schema (Malli / Plumatic), not a name."""
    if pattern.type == "sym_lit":
        name = _get_sym_name(pattern, source)
        if name != "&":
            names.add(name)
    elif pattern.type == "vec_lit":
        forms = _forms(pattern)
        skip = False
        for form in forms:
            if skip:
                skip = False
            elif _kwd_name(form, source) == "-":
                skip = True
            else:
                _pattern_names(form, source, names)
    elif pattern.type == "map_lit":
        forms = _forms(pattern)
        for key, value in zip(forms[::2], forms[1::2], strict=False):
            keyword = _kwd_name(key, source)
            if keyword.rpartition("/")[2] in ("keys", "strs", "syms"):
                names.update(
                    _get_sym_name(s, source) for s in _forms(value) if s.type == "sym_lit"
                )
            elif keyword == "as":
                _pattern_names(value, source, names)
            elif key.type != "kwd_lit":
                _pattern_names(key, source, names)


def _fn_parameters(
    forms: "list[tree_sitter.Node]", start: int, child: "tree_sitter.Node",
    source: bytes, names: set[str],
) -> None:
    """The parameters a fn-like form (``forms``, its name and the like before
    ``start``) binds for ``child``, the form of it the call is in: a single
    parameter vector, or the arity body ``([x] ..)`` that holds the call. A
    docstring, an attribute map and a ``:- schema`` before them are skipped."""
    rest = forms[start:]
    index = 0
    while index < len(rest):
        form = rest[index]
        if _kwd_name(form, source) == "-":
            index += 2
            continue
        if form.type == "vec_lit":
            if any(child == f for f in rest[index + 1:]):
                _pattern_names(form, source, names)
            return
        if form.type == "list_lit":
            if child == form:
                body = _forms(form)
                if body and body[0].type == "vec_lit":
                    _pattern_names(body[0], source, names)
            index += 1
            continue
        index += 1


def _bindings_before(
    bindings: "list[tree_sitter.Node]", stop: "tree_sitter.Node | None",
    source: bytes, names: set[str],
) -> None:
    """The locals of a binding vector's pairs before the one holding ``stop``
    (all of them when ``stop`` is None). ``for`` / ``doseq`` modifiers:
    ``:let [..]`` binds, ``:when`` / ``:while`` do not."""
    for pattern, value in zip(bindings[::2], bindings[1::2], strict=False):
        if stop is not None and stop in (pattern, value):
            return
        keyword = _kwd_name(pattern, source)
        if keyword == "let" and value.type == "vec_lit":
            _bindings_before(_forms(value), None, source, names)
        elif not keyword:
            _pattern_names(pattern, source, names)


def _locals_at(node: "tree_sitter.Node", source: bytes) -> set[str]:
    """The local names in scope at ``node``: every form around it that binds
    a local (:data:`_FN_FORMS`, :data:`_LET_FORMS`, ``letfn``, ``as->``,
    ``catch``) and the position of ``node`` in it. A ``let`` binding is in
    scope in the bindings after it and in the body."""
    names: set[str] = set()
    path = [node]
    current = node.parent
    while current is not None:
        if current.type == "list_lit":
            forms = _forms(current)
            child = path[-1]
            if forms and forms[0].type == "sym_lit" and child != forms[0]:
                _bind(_get_sym_name(forms[0], source), forms, path, source, names)
        path.append(current)
        current = current.parent
    return names


def _bind(
    head: str, forms: "list[tree_sitter.Node]", path: "list[tree_sitter.Node]",
    source: bytes, names: set[str],
) -> None:
    """What the form ``(head ..)`` binds for the call at the bottom of
    ``path`` (``path[-1]`` is the form's child on the way down)."""
    child = path[-1]
    inner = path[-2] if len(path) > 1 else None
    if head in _FN_FORMS:
        start = 3 if head == "defmethod" else 2
        if head in ("fn", "fn*", "bound-fn"):
            start = 1
            if len(forms) > 1 and forms[1].type == "sym_lit":
                names.add(_get_sym_name(forms[1], source))
                start = 2
        _fn_parameters(forms, start, child, source, names)
    elif head in _LET_FORMS and len(forms) > 1 and forms[1].type == "vec_lit":
        if child == forms[1]:
            _bindings_before(_forms(forms[1]), inner, source, names)
        else:
            _bindings_before(_forms(forms[1]), None, source, names)
    elif head == "letfn" and len(forms) > 1 and forms[1].type == "vec_lit":
        specs = [s for s in _forms(forms[1]) if s.type == "list_lit"]
        for spec in specs:
            spec_forms = _forms(spec)
            if spec_forms and spec_forms[0].type == "sym_lit":
                names.add(_get_sym_name(spec_forms[0], source))
        if child == forms[1] and inner in specs and len(path) > 2:
            _fn_parameters(_forms(inner), 1, path[-3], source, names)
    elif head in ("as->", "catch") and len(forms) > 3 and forms[2].type == "sym_lit":
        if any(child == f for f in forms[3:]):
            names.add(_get_sym_name(forms[2], source))


class _Call(NamedTuple):
    """One callee of one call site: the declaration the analyzer binds it to
    (``target``, with the rule that scoped it), or, with no target, a stub's
    facts."""

    name: str
    line: int
    target: Optional[Symbol] = None
    scoped: str = ""
    instantiates: bool = False
    call_construct: Optional[str] = None
    qualifier: Optional[str] = None
    argument_count: Optional[int] = None


class _FileCalls:
    """The callees of one file's calls: what the analyzer binds and what it
    reports (:meth:`call`; :func:`_extract_edges_from_file` makes the edges).

    Clojure resolves an unqualified symbol to a local binding, else a var of
    the current namespace, else a var referred into it (``:refer``, ``:use``,
    ``clojure.core``). The analyzer has the first two in hand and binds the
    second (``same_module``: one file is one namespace, and its latest ``ns``
    form says which; a later ``def`` of a name replacing an earlier one is the
    language's rule). A qualified ``x/f`` names its namespace through the
    file's own aliases: it is bound here only when ``x`` is the current
    namespace itself (``qualified``). Everything else is a stub with the facts
    of its site, for the shared linkers and the file's table
    (:func:`_file_table`): a bare name, ``x/f`` with ``qualifier``, a Java
    method ``(.m o)`` (``call_construct="method"``), a construction ``(Foo.
    x)`` / ``(new Foo x)`` (``instantiates``, bound here to a record or type
    of the namespace). A local called as a function, a special form and a
    field read ``(.-f o)`` make nothing.
    """

    def __init__(self, source: bytes, file_symbols: list[Symbol]) -> None:
        self.source = source
        self.own: dict[tuple[str, str], Symbol] = {}
        self.classes: dict[tuple[str, str], Symbol] = {}
        for sym in file_symbols:
            table = self.own if sym.kind in _VAR_KINDS else (
                self.classes if sym.kind in _CLASS_KINDS else None
            )
            if table is not None:
                table[(_namespace_of(sym), sym.name)] = sym
        #: Where each ``ns`` form starts, in order: a form belongs to the last
        #: one before it.
        self.namespaces = sorted(
            ((s.span.start_line, s.span.start_col), s.name)
            for s in file_symbols if s.kind == "module" and s.span is not None
        )

    def namespace_at(self, node: "tree_sitter.Node") -> str:
        """The namespace current at ``node``: its file's latest ``ns`` form."""
        at = (node.start_point[0] + 1, node.start_point[1])
        current = ""
        for start, name in self.namespaces:
            if start > at:
                break
            current = name
        return current

    def call(self, node: "tree_sitter.Node", forms: "list[tree_sitter.Node]") -> list[_Call]:
        """The callees of the list ``node`` (``forms``, headed by a symbol):
        its head, and the bare steps of a threading form."""
        head = _get_sym_name(forms[0], self.source)
        qualified = find_child_by_type(forms[0], "sym_ns") is not None
        count = _argument_count(node, forms, self.source)
        if head == "new" and not qualified:
            if len(forms) > 1 and forms[1].type == "sym_lit":
                return [self.construct(forms[1], _get_sym_name(forms[1], self.source), count - 1)]
            return []
        found = [self.callee(forms[0], count)]
        found += [self.callee(step, 1) for step in _threaded_callees(head, forms)]
        return [c for c in found if c is not None]

    def callee(self, sym: "tree_sitter.Node", count: int) -> Optional[_Call]:
        """One symbol in call position, passed ``count`` arguments."""
        name = _get_sym_name(sym, self.source)
        line = sym.start_point[0] + 1
        ns_node = find_child_by_type(sym, "sym_ns")
        if ns_node is not None:
            qualifier = node_text(ns_node, self.source)
            own = self.own.get((qualifier, name)) if qualifier == self.namespace_at(sym) else None
            if own is not None:
                return _Call(name, line, own, resolved_by.QUALIFIED)
            return _Call(name, line, call_construct="function", qualifier=qualifier,
                         argument_count=count)
        if name in _SPECIAL_FORMS:
            return None
        if len(name) > 1 and name.endswith(".") and not name.startswith("."):
            return self.construct(sym, name[:-1], count)
        if len(name) > 1 and name.startswith(".") and name != "..":
            if name.startswith(".-"):
                return None
            return _Call(name[1:], line, call_construct="method", argument_count=max(count - 1, 0))
        if _ANON_ARGUMENT.match(name) or name in _locals_at(sym, self.source):
            return None
        own = self.own.get((self.namespace_at(sym), name))
        if own is not None:
            return _Call(name, line, own, resolved_by.SAME_MODULE)
        return _Call(name, line, call_construct="function", argument_count=count)

    def construct(self, sym: "tree_sitter.Node", name: str, count: int) -> _Call:
        """``(Name. x)`` / ``(new Name x)``: the namespace's record or type of
        that name, else an ``instantiates`` stub (a Java class)."""
        line = sym.start_point[0] + 1
        own = self.classes.get((self.namespace_at(sym), name))
        if own is not None:
            return _Call(name, line, own, resolved_by.SAME_MODULE, instantiates=True)
        return _Call(name, line, instantiates=True, argument_count=count)


def _counts_agree(found: "list[tuple[NodeId, _Call]]") -> set[tuple[NodeId, str, bool]]:
    """The (caller, name, construction) groups of stubs whose sites all write
    one argument count. The stubs of one name from one caller are ONE edge
    after finalize (``deduplicate_edges`` keeps the first's facts and the
    lines of all), so a group whose counts differ states none (WI-sodor): the
    survivor would state one site's count for the others."""
    counts: dict[tuple[NodeId, str, bool], set[Optional[int]]] = {}
    for caller, call in found:
        counts.setdefault((caller, call.name, call.instantiates), set()).add(call.argument_count)
    return {key for key, seen in counts.items() if len(seen) == 1}


def _namespace_of(sym: Symbol) -> str:
    """The namespace a def form interned its var in (``""`` before any ``ns``)."""
    qualified = sym.qualified_name or ""
    return qualified[: -len(sym.name) - 1] if qualified.endswith(f"/{sym.name}") else ""


#: Babashka's script guard, the counterpart of Python's
#: ``if __name__ == "__main__":`` (the condition of a top-level ``when`` /
#: ``if``, whitespace collapsed, either operand order).
_BABASHKA_GUARD = re.compile(
    r'^\(= (?:\*file\* \(System/getProperty "babashka\.file"\)'
    r'|\(System/getProperty "babashka\.file"\) \*file\*)\)$'
)


def _has_babashka_main_guard(root: "tree_sitter.Node", source: bytes) -> bool:
    """Whether a top-level ``(when|if (= *file* (System/getProperty
    "babashka.file")) ...)`` runs the file's code only when Babashka runs
    the file as a script."""
    for form in root.children:
        if form.type != "list_lit":
            continue
        inner = [c for c in form.children if c.type not in ("(", ")")]
        if (
            len(inner) >= 2 and inner[0].type == "sym_lit"
            and _get_sym_name(inner[0], source) in ("when", "if")
            and _BABASHKA_GUARD.match(" ".join(node_text(inner[1], source).split()))
        ):
            return True
    return False


class _Require(NamedTuple):
    """One namespace a file loads, and the names it binds for it (a libspec)."""

    namespace: str
    #: ``:as`` / ``:as-alias``: the alias ``x`` of ``x/f``.
    alias: Optional[str]
    #: ``(name in the namespace, local name)``: ``:refer`` / ``:only`` (and
    #: ``:refer-macros``), ``:rename`` applied.
    refers: tuple[tuple[str, str], ...]
    #: Every public var referred: ``:refer :all``, a ``:use`` without ``:only``
    #: (its ``:exclude`` is not expressed).
    refer_all: bool


#: The ``ns`` clauses that load namespaces, and whether one refers every var
#: of what it loads by default (``:use``).
_NS_LOAD_CLAUSES = {"require": False, "require-macros": False, "use": True, "use-macros": True}
#: The same as top-level calls, ``(require '[a.b :as ab])``.
_LOAD_CALLS = {"require": False, "use": True}


def _requires(
    root: "tree_sitter.Node", source: bytes, platform: Optional[str] = None,
) -> list[_Require]:
    """The namespaces a file loads: the ``:require`` / ``:use`` clauses (and
    their ``-macros`` forms) of its ``ns`` forms, and top-level ``(require
    'x)`` / ``(use 'x)`` calls. Reader conditionals are read in all their
    branches (a ``.cljc`` file is compiled for each platform), or, with
    ``platform``, in the one branch that platform's build reads."""
    found: list[_Require] = []
    for node in iter_tree(root):
        if node.type != "list_lit":
            continue
        forms = _forms(node)
        if not forms or forms[0].type != "sym_lit":
            continue
        head = _get_sym_name(forms[0], source)
        if head == "ns":
            for clause in forms[2:]:
                clause_forms = _forms(clause) if clause.type == "list_lit" else []
                keyword = _kwd_name(clause_forms[0], source) if clause_forms else ""
                if keyword in _NS_LOAD_CLAUSES:
                    found += _libspecs(
                        clause_forms[1:], "", _NS_LOAD_CLAUSES[keyword], source, platform,
                    )
        elif head in _LOAD_CALLS and node.parent is not None and node.parent.type == "source":
            quoted = [
                _forms(f)[0] for f in forms[1:] if f.type == "quoting_lit" and _forms(f)
            ]
            found += _libspecs(quoted, "", _LOAD_CALLS[head], source, platform)
    return found


def _unconditional(
    forms: "list[tree_sitter.Node]", source: bytes, platform: Optional[str] = None,
) -> "list[tree_sitter.Node]":
    """``forms`` with each reader conditional ``#?(:clj a :cljs b)`` replaced by
    the forms of all its branches (``#?@`` splices a vector's forms). With
    ``platform``, by the one branch its build reads: the first whose feature
    is the platform's or ``:default``, or nothing."""
    out: list[tree_sitter.Node] = []
    for form in forms:
        if form.type not in ("read_cond_lit", "splicing_read_cond_lit"):
            out.append(form)
            continue
        feature = ""
        for branch in _forms(form):
            if branch.type == "kwd_lit":
                feature = _kwd_name(branch, source)
                continue
            if platform is not None and feature not in (platform, "default"):
                continue
            spliced = form.type == "splicing_read_cond_lit" and branch.type == "vec_lit"
            out.extend(_forms(branch) if spliced else [branch])
            if platform is not None:
                break
    return out


def _libspecs(
    forms: "list[tree_sitter.Node]", prefix: str, use: bool, source: bytes,
    platform: Optional[str] = None,
) -> list[_Require]:
    """The libspecs of one load clause: ``a.b``, ``[a.b :as x :refer [f]]``,
    and the prefix lists ``(a [b :as x] c)`` / ``[a [b :as x]]`` (a vector is a
    libspec when its second form is a keyword or it has one form). A string
    (a ClojureScript npm module) names no namespace of the tree."""
    found: list[_Require] = []
    for form in _unconditional(forms, source, platform):
        if form.type == "sym_lit":
            found.append(_Require(_joined(prefix, _get_sym_name(form, source)), None, (), use))
        elif form.type in ("vec_lit", "list_lit"):
            items = _forms(form)
            if not items or items[0].type != "sym_lit":
                continue
            namespace = _joined(prefix, _get_sym_name(items[0], source))
            if form.type == "vec_lit" and (len(items) == 1 or items[1].type == "kwd_lit"):
                found.append(_libspec_options(namespace, items[1:], use, source, platform))
            else:
                found += _libspecs(items[1:], namespace, use, source, platform)
    return found


def _joined(prefix: str, name: str) -> str:
    return f"{prefix}.{name}" if prefix else name


def _libspec_options(
    namespace: str, options: "list[tree_sitter.Node]", use: bool, source: bytes,
    platform: Optional[str] = None,
) -> _Require:
    """A libspec ``[namespace & options]``: ``:as`` / ``:as-alias``, ``:refer``
    (a vector or ``:all``), ``:refer-macros``, ``:only``, ``:rename``."""
    alias: Optional[str] = None
    referred: list[str] = []
    refer_all = use
    renames: dict[str, str] = {}
    for key, value in zip(options[::2], options[1::2], strict=False):
        keyword = _kwd_name(key, source)
        if keyword in ("as", "as-alias") and value.type == "sym_lit":
            alias = _get_sym_name(value, source)
        elif keyword in ("refer", "refer-macros", "only"):
            if _kwd_name(value, source) == "all":
                refer_all = True
            elif value.type in ("vec_lit", "list_lit"):
                referred += [
                    _get_sym_name(s, source)
                    for s in _unconditional(_forms(value), source, platform)
                    if s.type == "sym_lit"
                ]
                refer_all = refer_all and keyword != "only"
        elif keyword == "rename" and value.type == "map_lit":
            pairs = _forms(value)
            renames.update(
                (_get_sym_name(old, source), _get_sym_name(new, source))
                for old, new in zip(pairs[::2], pairs[1::2], strict=False)
                if old.type == "sym_lit" and new.type == "sym_lit"
            )
    names = referred + [old for old in renames if refer_all and old not in referred]
    return _Require(
        namespace, alias, tuple((name, renames.get(name, name)) for name in names), refer_all,
    )


#: The files a platform loads for a namespace, in the order it looks for them
#: (``clojure.core/load``: ``.clj`` before ``.cljc``; ClojureScript: ``.cljs``
#: before ``.cljc``; Babashka: ``.bb`` first).
_LOAD_ORDER = {
    "clj": (".clj", ".cljc"), "cljs": (".cljs", ".cljc"), "bb": (".bb", ".clj", ".cljc"),
}


def _platforms(path: str) -> tuple[str, ...]:
    """The platforms a file is compiled for: a ``.cljc`` file for both."""
    suffix = Path(path).suffix
    if suffix == ".cljc":
        return ("clj", "cljs")
    return {".cljs": ("cljs",), ".bb": ("bb",)}.get(suffix, ("clj",))


def _path_fits(path: str, namespace: str) -> bool:
    """Whether ``path`` is where a classpath root puts ``namespace``
    (``a.b-c`` is ``a/b_c``), with the tree's root anywhere on that path: the
    tree may be a classpath root, a directory above one or one inside one."""
    stem = path.rsplit(".", 1)[0]
    wanted = namespace.replace(".", "/").replace("-", "_")
    return stem == wanted or stem.endswith(f"/{wanted}") or wanted.endswith(f"/{stem}")


def _namespace_file(
    namespace: str, platforms: tuple[str, ...], namespace_files: dict[str, list[str]],
) -> Optional[str]:
    """The file of the tree that builds for ``platforms`` load for
    ``namespace``: among the files whose ``ns`` form declares it at a path
    that fits it, the one each platform loads first. ``None``: no file of the
    tree declares it (a library, or a namespace outside the tree), or two do
    (a tie at one platform, or two platforms loading two files)."""
    fitting = [f for f in namespace_files.get(namespace, ()) if _path_fits(f, namespace)]
    chosen: set[str] = set()
    for platform in platforms:
        for suffix in _LOAD_ORDER[platform]:
            hits = [f for f in fitting if f.endswith(suffix)]
            if hits:
                chosen.update(hits)
                break
    return chosen.pop() if len(chosen) == 1 else None


def _file_table(
    requires: list[_Require], platforms: tuple[str, ...],
    namespace_files: dict[str, list[str]],
) -> ImportScope:
    """A table for the shared linkers (ADR-0064), of FILES: a namespace is one
    file. Each loaded namespace of the tree binds its full name and its alias
    to its file (``x/f``: ``add_namespace``), each referred var its local name
    (``add_named``), ``:refer :all`` / ``:use`` the file wholesale
    (``add_open_wildcard``). Left out: a namespace no single file of the tree
    is loaded for by ``platforms`` (:func:`_namespace_file`), and a local name
    two libspecs bind to different namespaces (the branches of a reader
    conditional): a tie the linkers would not see."""
    namespaces: dict[str, set[Optional[str]]] = {}
    named: dict[str, set[Optional[tuple[str, str]]]] = {}
    wildcards: list[str] = []
    for require in requires:
        file = _namespace_file(require.namespace, platforms, namespace_files)
        for local in (require.namespace, require.alias):
            if local:
                namespaces.setdefault(local, set()).add(file)
        for name, local in require.refers:
            named.setdefault(local, set()).add((file, name) if file else None)
        if require.refer_all and file is not None and file not in wildcards:
            wildcards.append(file)
    scope = ImportScope(module_kind=MODULES_ARE_FILES)
    for local, files in namespaces.items():
        if len(files) == 1 and None not in files:
            scope.add_namespace(next(iter(files)) or "", local)
    for local, bindings in named.items():
        bound = next(iter(bindings))
        if len(bindings) == 1 and bound is not None:
            scope.add_named(bound[0], bound[1], alias=local)
    for file in wildcards:
        scope.add_open_wildcard(file)
    return scope


def _tables(
    root: "tree_sitter.Node", source: bytes, path: str,
    namespace_files: dict[str, list[str]],
) -> ImportScope:
    """The table of the file at ``path``: what every build of the file agrees
    on (:func:`_file_table` over all its platforms, every branch of a reader
    conditional read). A ``.cljc`` file is compiled once per platform, and a
    build reads its own branch and loads its own platform's file: where the
    builds' tables are not that one table, each is handed over beside it
    (``ImportScope.build_variants``, the JVM's first), and a call the common
    table does not bind reaches each build's callee."""
    platforms = _platforms(path)
    scope = _file_table(_requires(root, source), platforms, namespace_files)
    if len(platforms) > 1:
        builds = tuple(
            _file_table(_requires(root, source, platform), (platform,), namespace_files)
            for platform in platforms
        )
        if any(build != scope for build in builds):
            scope.build_variants = builds
    return scope


def _require_edges(
    inner: "list[tree_sitter.Node]", source: bytes, file_id: NodeId, run_id: str,
) -> list[Edge]:
    """The ``imports`` edges of an ``ns`` form (``inner``: its children but the
    parentheses): one per vector or symbol of a ``:require`` clause, to the
    namespace written first. Unchanged by ADR-0064; the file's table reads the
    whole libspec grammar (:func:`_requires`)."""
    edges: list[Edge] = []
    for child in inner:
        if child.type == "list_lit":
            list_inner = [c for c in child.children if c.type not in ("(", ")")]
            if list_inner and list_inner[0].type == "kwd_lit":
                kwd_text = node_text(list_inner[0], source)
                if kwd_text == ":require":
                    # Process require forms
                    for req in list_inner[1:]:
                        if req.type == "vec_lit":
                            # [namespace :as alias] or [namespace :refer [...]]
                            vec_inner = [c for c in req.children if c.type not in ("[", "]")]
                            if vec_inner and vec_inner[0].type == "sym_lit":
                                req_ns = _get_sym_name(vec_inner[0], source)
                                module_id = f"clojure:{req_ns}:0-0:module:module"
                                edge = Edge.create(
                                    src=file_id,
                                    dst=module_id,
                                    edge_type="imports",
                                    line=req.start_point[0] + 1,
                                    origin=PASS_ID,
                                    origin_run_id=run_id,
                                    evidence_type="require",
                                )
                                edges.append(edge)
                        elif req.type == "sym_lit":
                            # Simple require: just namespace
                            req_ns = _get_sym_name(req, source)
                            module_id = f"clojure:{req_ns}:0-0:module:module"
                            edge = Edge.create(
                                src=file_id,
                                dst=module_id,
                                edge_type="imports",
                                line=req.start_point[0] + 1,
                                origin=PASS_ID,
                                origin_run_id=run_id,
                                evidence_type="require",
                            )
                            edges.append(edge)
    return edges


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    file_symbols: list[Symbol],
    run_id: str,
) -> list[Edge]:
    """Extract call and import edges from a parsed Clojure file.

    Detects:
    - Function calls (list_lit starting with sym_lit; :class:`_FileCalls`)
    - require statements (:require in ns form)
    """
    edges: list[Edge] = []
    file_id = make_file_id("clojure", file_path)
    defn_at = {
        (s.span.start_line, s.span.start_col): s
        for s in file_symbols if s.kind == "function" and s.span is not None
    }
    calls = _FileCalls(source, file_symbols)
    stubs: list[tuple[NodeId, _Call]] = []

    for node in iter_tree(tree.root_node):
        if node.type != "list_lit":
            continue
        inner = [c for c in node.children if c.type not in ("(", ")")]
        if inner and inner[0].type == "sym_lit" and _get_sym_name(inner[0], source) == "ns":
            edges += _require_edges(inner, source, file_id, run_id)
            continue
        forms = _forms(node)
        if forms and forms[0].type == "sym_lit":
            head = _get_sym_name(forms[0], source)
            if head != "ns" and not _is_def_form(head):
                caller_id = _call_anchor(node, source, defn_at, file_id)
                if not caller_id:
                    continue
                for call in calls.call(node, forms):
                    if call.target is None:
                        stubs.append((caller_id, call))
                    elif call.instantiates:
                        edges.append(Edge.create(
                            src=caller_id, dst=call.target.id, edge_type="instantiates",
                            line=call.line, origin=PASS_ID, origin_run_id=run_id,
                            evidence_type="ast_new", resolution_score=1.0,
                            resolved_by=call.scoped,
                        ))
                    else:
                        edges.append(Edge.create(
                            src=caller_id, dst=call.target.id, edge_type="calls",
                            line=call.line, origin=PASS_ID, origin_run_id=run_id,
                            evidence_type="ast_call", resolution_score=1.0,
                            meta={"call_construct": "function"}, resolved_by=call.scoped,
                        ))

    agreeing = _counts_agree(stubs)
    for caller, call in stubs:
        edges.append(make_unresolved_edge(
            "clojure", caller, call.name, call.line, PASS_ID, run_id,
            call_construct=call.call_construct, qualifier=call.qualifier,
            instantiates=call.instantiates,
            argument_count=(
                call.argument_count
                if (caller, call.name, call.instantiates) in agreeing else None
            ),
        ))
    return edges


def _extract_usage_contexts(
    root_node: "tree_sitter.Node",
    source: bytes,
    file_path: str,
) -> list[UsageContext]:
    """Extract UsageContext records for function calls in a Clojure file.

    Emits a UsageContext for every S-expression call ``(name args...)``, skipping
    ``def``-family forms (defn, def, defmacro, etc.) and the ``ns`` form since
    those define symbols rather than use frameworks.

    For Ring/Compojure patterns like ``(GET "/users" [] handler)``, the first
    string-literal argument is captured as ``metadata["url"]`` so the
    ring-compojure.yaml ``extract.path = "metadata.url"`` rule can pick it up.
    """
    # Forms that define symbols — not framework usage
    _DEF_FORMS = frozenset({
        "ns", "def", "defonce", "defn", "defn-", "defmacro",
        "defprotocol", "defrecord", "deftype", "defmulti", "defmethod",
    })

    contexts: list[UsageContext] = []

    for node in iter_tree(root_node):
        if node.type != "list_lit":
            continue

        inner = [c for c in node.children if c.type not in ("(", ")")]
        if not inner or inner[0].type != "sym_lit":
            continue

        call_name = _get_sym_name(inner[0], source)

        # Skip def-family forms
        if call_name in _DEF_FORMS:
            continue

        span = Span(
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        )

        # Extract first string-literal argument as url metadata
        metadata: dict[str, object] = {}
        args = inner[1:]  # skip the function name
        if args:
            first_arg = args[0]
            if first_arg.type == "str_lit":
                # Strip surrounding quotes
                raw = node_text(first_arg, source)
                url = raw.strip('"')
                metadata["url"] = url

        ctx = UsageContext.create(
            kind="call",
            context_name=call_name,
            position="args[0]",
            path=file_path,
            span=span,
            metadata=metadata if metadata else None,
        )
        contexts.append(ctx)

    return contexts


class _ClojurePass1State(NamedTuple):
    """What Pass 1 of a run of files adds to the run (forked workers): the
    files declaring each namespace, and the files with a main guard."""

    namespace_files: dict[str, list[str]]
    main_guard_paths: set[str]


class ClojureAnalyzer(TreeSitterAnalyzer):
    """Clojure language analyzer using tree-sitter-language-pack.

    Handles .clj, .cljs and .cljc files, and .bb files that are Babashka
    scripts. .edn matches the file patterns, but ``_find_source_files``
    drops it before parsing (it is data). The analyzer uses
    create_file_symbols=True so the base class creates file-level symbols
    automatically.
    """

    lang = "clojure"
    file_patterns: ClassVar[list[str]] = ["*.clj", "*.cljs", "*.cljc", "*.edn"]
    #: Files of the current run with a Babashka main guard (Pass 1 -> post_process).
    _main_guard_paths: set[str]
    language_pack_name = "clojure"
    create_file_symbols = True
    #: Pass 1 only adds to the namespace files and the main-guard paths
    #: (:class:`_ClojurePass1State`), and Pass 2 of a file only adds its
    #: import table: both passes may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    pass2_file_tables: ClassVar[tuple[str, ...]] = ("_import_scopes",)

    def __init__(self) -> None:
        super().__init__()
        self._reset_run()

    def _reset_run(self) -> None:
        """The state one run keeps between its passes: the files declaring
        each namespace (pass 1, read by pass 2) and each file's table (pass 2,
        handed over in the result), and the files with a main guard (pass 1,
        read by post_process)."""
        self._namespace_files: dict[str, list[str]] = {}
        self._main_guard_paths = set()
        self._import_scopes: dict[str, ImportScope] = {}

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """The base pipeline, with one ``ImportScope`` per file handed over in
        ``AnalysisResult.import_scopes`` (ADR-0064)."""
        self._reset_run()
        try:
            result = super().analyze(repo_root, max_files)
            result.import_scopes = self._import_scopes
            return result
        finally:
            self._reset_run()

    def _find_source_files(self, repo_root: Path) -> Iterator[Path]:
        """Yield Clojure source files, skipping .edn data files.

        A ``.bb`` file is a Babashka script when ``classify_dot_bb_file``
        says so (the extension is also BitBake's, whose analyzer reads the
        rest). The analyzer is registered with this finder
        (``find_files=``, INV-hokig) so the profile counts what the pass
        reads: the taxonomy cannot glob ``.bb`` for Clojure, and a tree
        whose only Clojure is Babashka scripts would otherwise count zero
        clojure files and the pass would be skipped.
        """
        for path in find_files(repo_root, [*self.file_patterns, "*.bb"]):
            if path.suffix == ".edn":
                continue
            if path.suffix == ".bb" and classify_dot_bb_file(path) != "clojure":
                continue
            yield path

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract symbols from a Clojure file."""
        analysis = FileAnalysis(
            shape_keywords=_CLOJURE_SHAPE_KEYWORDS,
            shape_keyword_heads=_CLOJURE_SHAPE_KEYWORD_HEADS,
        )
        _extract_symbols_from_file(tree, source, rel_path, run.execution_id, analysis)
        for sym in analysis.symbols:
            analysis.symbol_by_name[sym.name] = sym
            if sym.kind == "module":
                self._namespace_files.setdefault(sym.name, []).append(rel_path)
        if _has_babashka_main_guard(tree.root_node, source):
            self._main_guard_paths.add(rel_path)
        return analysis

    def fresh_pass1_state(self) -> "_ClojurePass1State":
        """Empty Pass-1 tables, put on ``self`` for a forked worker."""
        state = _ClojurePass1State({}, set())
        self._namespace_files, self._main_guard_paths = state
        return state

    def merge_pass1_state(self, state: "_ClojurePass1State") -> None:
        """Add a worker's namespace files and main-guard paths to the run's,
        in file order."""
        for name, paths in state.namespace_files.items():
            self._namespace_files.setdefault(name, []).extend(paths)
        self._main_guard_paths.update(state.main_guard_paths)

    def post_process(
        self,
        symbols: list[Symbol],
        edges: list[Edge],
        usage_contexts: list[UsageContext],
        run: "AnalysisRun",
    ) -> tuple[list[Symbol], list[Edge], list[UsageContext]]:
        """Stamp the ``main_guard`` concept on a guarded script's file node.

        A Babashka script whose top-level code runs under
        :func:`_has_babashka_main_guard` is run as a program the way a Python
        module under ``if __name__ == "__main__":`` is, and takes the same
        concept (ADR-0063's ``main_guard``, a program start; framework
        ``babashka``). The base class creates the file node after Pass 1, so
        the stamp waits for it here.
        """
        for sym in symbols:
            if sym.kind == "file" and sym.path in self._main_guard_paths:
                if sym.meta is None:
                    sym.meta = {}
                write_meta_key(
                    sym.meta, "concepts",
                    [{"concept": "main_guard", "framework": "babashka"}],
                )
        self._main_guard_paths = set()
        return symbols, edges, usage_contexts

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and import edges from a Clojure file, and its table.

        The run-wide registry and resolver are not read: a call the file does
        not bind itself goes to the shared linkers (ADR-0064)."""
        self._import_scopes[rel_path] = _tables(
            tree.root_node, source, rel_path, self._namespace_files,
        )
        return _extract_edges_from_file(
            tree, source, rel_path,
            # Every symbol of the file: ``local_symbols`` keeps one per name,
            # and a call is anchored on its ``defn`` by position.
            self.file_symbols(local_symbols), run.execution_id,
        )

    def extract_usage_contexts_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, symbol_by_name: dict[str, Symbol],
    ) -> list[UsageContext]:
        """Extract usage contexts for YAML framework pattern matching."""
        return _extract_usage_contexts(
            tree.root_node, source, str(file_path),
        )


_analyzer = ClojureAnalyzer()


def is_clojure_tree_sitter_available() -> bool:
    """Check if tree-sitter with Clojure grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("clojure", find_files=find_clojure_files)
def analyze_clojure(repo_root: Path) -> AnalysisResult:
    """Analyze Clojure files in a repository.

    Returns an AnalysisResult with symbols, edges, and provenance.
    If tree-sitter-language-pack is not available, returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
