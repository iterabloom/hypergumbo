# SPDX-License-Identifier: AGPL-3.0-or-later
"""Haskell analysis pass using tree-sitter-haskell.

This analyzer uses tree-sitter to parse Haskell files and extract:
- Function declarations (with and without type signatures)
- Data type definitions (including records), and ``newtype`` declarations as
  the same kind ``data``
- Type class definitions
- Instance declarations, and standalone ``deriving instance`` declarations as
  the same kind ``instance``, each named by its class and its type
  (``Yesod Foo``, ``Yesod (App a)``: :func:`_instance_head`)
- Import statements, and the module's export list — parsed into a tri-state
  that drives ``is_exported`` (an explicit list, an open module, or absent),
  with an instance exported when the list names its class or its type, each
  looked up as a word of the instance's name
- Function call relationships (including external edges for I/O boundary
  matching). A resolved call's confidence interpolates in the ast_call band
  from the resolver grade times a short-name penalty (1-char x 0.15, 2-char
  x 0.50) — single-letter Haskell binders would otherwise dominate the call
  graph with false resolutions. External calls take the ast_call unresolved
  base
- ``implements`` edges from a typeclass instance to its class
- ``meta["base_classes"]`` on an instance symbol: the class it is an instance
  of, as written (``Yesod``, ``Y.Yesod``). Haskell has no inheritance; ``instance
  Yesod App`` is how a program says "App is a Yesod", so this is what a
  framework row's ``base_class:`` reads (yesod.yaml's application rows). It sits
  on the instance, not on ``data App``: the instance is where the membership is
  declared, the symbol the ``implements`` edge leaves from, and always in the
  file being read, while the type may live in another module or package. Only
  the instance HEAD's class counts: context constraints (``Yesod m =>``), a
  class's superclasses and ``deriving`` clauses are not recorded (a standalone
  ``deriving instance`` is an instance, so it records its class)

If tree-sitter with Haskell support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract functions, data types, type classes, instances with signatures
2. Pass 2: Extract call edges and import edges using NameResolver

Which declaration a call means (ADR-0064). The shared lookup reads every
declaration of the name; the evidence handed to it is a FILE PATH, because its
hints match holders' paths: module ``A.B.C`` is ``A/B/C.hs``
(``_hs_module_file``). A qualified call (``M.f``, ``Data.Map.f``) passes the
module its qualifier names, through an ``as`` alias, as the single
``path_hint``: the call site naming where its target is, which the caller's
own file never overrules. A bare call to a name several declarations hold
passes the file's import scope for that name as ``path_hints``: the module of
an unqualified import list naming it, and every module imported unqualified
with no list or with a ``hiding`` list that does not name it
(``_HsImports.scope``). A name one declaration holds binds to it as before,
whatever the imports say. The unresolved stand-in's module hint below stays
the alias's module NAME: the I/O catalogue rows modules by name, not by file.

Unresolved calls (especially to Prelude and stdlib functions like readFile,
writeFile, putStrLn) produce external edges in the format
``haskell:{module}:0-0:{name}:function`` so the I/O boundary tagging pass
(ADR-0016) can match them against ``io_primitives/haskell.yaml``. Qualified
calls resolved through import aliases carry the full module name as the
module hint for precise matching. An unresolved bare name that the I/O
catalogue's gate refuses as ambiguous (``HASKELL_GATED_NAMES``) gets its
module hint from the file's unqualified imports or the implicit Prelude
(``_hs_bare_call_module``); other bare names keep ``external``.

Two more call-edge features:

- Bare zero-argument monadic actions (``x <- getLine``, a bare ``do``
  statement, the argument of a combinator in ``_HS_ACTION_COMBINATORS``
  such as ``liftIO getCurrentTime``) emit ``calls`` edges with
  ``call_construct="monadic_action"``. Locally bound names and ``return``
  are skipped.
- A handle-taking read (``hGetLine``, ``hGetContents``, ...) stamps
  ``meta["io_target_kind"]``: ``std_stream`` for stdin/stdout/stderr,
  ``host_path`` for a handle from ``openFile``/``openBinaryFile`` (inline
  or via a local binding). An unrecognised handle gets no stamp.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-haskell package for grammar (grammar_module)
- Two-pass allows cross-file call resolution
- Same pattern as other tree-sitter analyzers for consistency
- External edges bridge Haskell's stdlib to the I/O boundary catalog

Haskell-Specific Considerations
-------------------------------
- Haskell has top-level functions with optional type signatures
- Data types can be simple enums or records with named fields
- Type classes define interfaces, instances implement them
- import statements bring modules into scope (qualified or unqualified)
- Function application uses whitespace (no parens needed)
- Only ``return`` is excluded from call edges (monadic lift, not a real call);
  I/O primitives like putStrLn, print, readFile are kept as edges

Identity
--------
A function is one symbol per name (its equations fold into it, see INV-midag
below), so a module-level name never repeats in a file. Its arity is the number
of patterns of its first equation (every equation of a Haskell function has the
same number; a ``bind`` such as ``g = \\x -> x`` has none), recorded as
``meta["arity"]``: patterns are not parameter names, so there is no
``meta["parameters"]`` list. Functions, data types and instances mint the
ADR-0035 producer stable_id through ``overload_arity.declared_arity_stable_id``
(data types and instances with no arity; an instance's name, ``Shape Int`` or
``Shape (Maybe a)``, carries the type that tells it from another instance of
the class).
Classes keep their table-formula ids. (history: WI-tusad)

Shapes (spec section 6 ``shape_id``): the grammar gives a function no node
of its own, so its shape is hashed from the run of its type signature and
every equation of its name, in source order (:func:`_hs_declaration_run`). A
type class is shaped from its whole declaration only when it holds a default
method (:func:`_hs_class_has_code`); a class of signatures alone, a data type
and an instance get none.

``Symbol.qualified_name`` is ``<Module>.<name>`` for every named top-level
declaration (function, data, class, instance), the module as the file's
``module X.Y where`` header writes it, ``Main`` for a file with no header
(Haskell 2010 report §5.1), ``None`` when a damaged header leaves it unknown.
It is what tells ``Main.main``, the program start, from a ``main`` defined in
any other module. The stable-id formula's ``qualified_name`` input stays the
bare name, so no id moved when the field was filled. Instances and classes
carry one too, although nothing refers to an instance by name: the
containment linker reads a qualified name's prefix (here the MODULE) as an
owner in the same file whose own qualified name is that prefix or absent, and
a class or class-named instance spelled like its module would otherwise be
taken for it. (history: WI-mulaj)
"""
from __future__ import annotations

from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, NamedTuple, Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    ShapeSource,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    node_text,
)
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.ir import AnalysisRun, Edge, Span, StableId, Symbol, make_pass_id
from hypergumbo_core.symbol_resolution import NameResolver
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import (
    ARITY_KEY, declared_arity, declared_arity_stable_id,
)
from hypergumbo_core.qualified_name_axis import separator_for_language

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("haskell")


def _short_name_penalty(name: str) -> float:
    """Confidence penalty for short callee names in Haskell call resolution.

    Single-letter names (f, g, x, n) are almost always lambda parameters
    or local bindings in Haskell FP code, not cross-file calls. Two-letter
    names (fn, xs) are also often parameters. Applying a penalty makes
    false positive edges easily filterable by downstream consumers.
    """
    n = len(name)
    if n <= 1:
        return 0.15
    if n == 2:
        return 0.50
    return 1.0


def find_haskell_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Haskell files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)



def _get_function_name(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract function name from function or bind node.

    Handles both 'function' (pattern matching) and 'bind' (simple binding) nodes.
    """
    # First child that's a 'variable' is typically the function name
    for child in node.children:
        if child.type == "variable":
            return node_text(child, source)
    return ""  # pragma: no cover - fallback for unparseable


def _get_module_name(import_node: "tree_sitter.Node", source: bytes) -> str:
    """Extract module name from import node."""
    module_node = find_child_by_type(import_node, "module")
    if module_node:
        return node_text(module_node, source)
    return ""  # pragma: no cover


def _extract_haskell_signature(
    sig_node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract type signature from a Haskell signature node.

    Haskell type signatures look like:
        add :: Int -> Int -> Int

    The signature node contains:
    - variable (function name)
    - :: token
    - function/type (the type expression)

    Returns the type part like ":: Int -> Int -> Int".
    """
    # Find the :: token and everything after it
    found_colons = False
    type_parts: list[str] = []

    for child in sig_node.children:
        if child.type == "::":
            found_colons = True
            type_parts.append("::")
        elif found_colons:
            # Collect the type expression
            type_text = node_text(child, source).strip()
            if type_text:
                type_parts.append(type_text)

    if type_parts:
        return " ".join(type_parts)
    return None  # pragma: no cover - defensive, called only when signature exists


#: The module a file with no ``module`` header is (Haskell 2010 report §5.1:
#: the header is then ``module Main (main) where``). Not ``_HS_IMPLICIT_MODULE``,
#: which is the module every file IMPORTS implicitly (Prelude).
_HS_HEADERLESS_MODULE = "Main"


def _file_module_name(tree: "tree_sitter.Tree", source: bytes) -> Optional[str]:
    """The module this file is, as its header writes it, or ``None``.

    The header is a top-level node; pragmas, comments and a ``#!`` line
    (``runghc`` / ``stack`` scripts) before it are sibling nodes, and an export
    list split over lines is a child of it, so none of them is in the way.
    A file with no header is ``Main``. FAIL CLOSED when there is no header but
    the parser could not read what precedes the first import or declaration
    (a damaged ``module ... where``): the module is then unknown, and calling
    it ``Main`` would make its ``main`` a program start.
    """
    for child in tree.root_node.children:
        if child.type == "header":
            module_node = child.child_by_field_name("module")
            return node_text(module_node, source) if module_node else None
        if child.type in ("imports", "declarations"):
            break
        if child.type == "ERROR":
            return None
    return _HS_HEADERLESS_MODULE


def _extract_module_exports(tree: "tree_sitter.Tree", source: bytes) -> Optional[set[str]]:
    """Parse the module header's optional export list.

    Returns a set of exported names when the module declares
    ``module Foo.Bar (a, b, Type(..)) where``; returns None when no
    export list is present (``module Foo.Bar where``) — Haskell's
    default is to export every top-level binding in that case.

    The caller uses the tri-state to decide the ``is_exported`` flag:
    - None → mark all module-level symbols as exported (WI-buvun).
    - a set → mark only names in the set as exported; others are
      module-private.
    """
    for node in iter_tree(tree.root_node):
        if node.type != "header":
            continue
        exports_node = find_child_by_type(node, "exports")
        if exports_node is None:
            return None
        names: set[str] = set()
        for child in exports_node.children:
            if child.type != "export":
                continue
            # Each `export` has either a `variable` (fn/value) or a
            # `name` (type / constructor). Both count as exported.
            var = find_child_by_type(child, "variable")
            if var is not None:
                names.add(node_text(var, source))
                continue
            type_name = find_child_by_type(child, "name")
            if type_name is not None:
                names.add(node_text(type_name, source))
        return names
    return None  # pragma: no cover - every Haskell file has a header


def _instance_head(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[tuple[str, str]]:
    """``(class as written, instance type name)`` of an ``instance`` node.

    ONE READER FOR BOTH PASSES: the symbol pass names the instance symbol from
    this, and the edge pass finds that symbol again by the same name, so the
    two cannot disagree about which instances exist.

    The class is the HEAD's class: the ``name`` (``instance Yesod App``) or
    ``qualified`` (``instance Y.Yesod App``) child of the node itself. A
    context (``Yesod m => YesodSubDispatch Sub m``) is a child node of its own,
    so its constraint classes are never read as the instance's class.

    The type name is the first BARE type name of the head's type patterns
    (``Yesod Foo``, ``RenderMessage App FormMessage`` -> ``App``), the name an
    instance has always had. When the patterns hold no bare type name
    (``(App a)``, ``[T]``, ``s (StateT s m)``) it is the type patterns, each
    layout-free (:func:`_hs_layout_free_text`), one space apart: ``Yesod (App
    a)``, ``MonadState s (StateT s m)``. Before
    stable-id scheme v21 such an instance was named by the class alone, so a
    second one of the class in the file was dropped as a duplicate name, and
    with the class declared in the same file none was emitted (the class
    holds that name). (history: WI-kovoj-lurit)
    """
    class_node = find_child_by_type(node, "name") or find_child_by_type(
        node, "qualified",
    )
    if class_node is None:
        return None  # pragma: no cover - the grammar always gives a head class
    type_name = ""
    type_patterns = find_child_by_type(node, "type_patterns")
    if type_patterns:
        inner_name = find_child_by_type(type_patterns, "name")
        type_name = node_text(inner_name, source) if inner_name else " ".join(
            _hs_layout_free_text(pattern, source)
            for pattern in type_patterns.named_children if not pattern.is_extra
        )
    return node_text(class_node, source), type_name


def _hs_layout_free_text(node: "tree_sitter.Node", source: bytes) -> str:
    """*node*'s tokens in one spacing: no comment, no layout, nothing merged.

    The tokens are the parser's leaves; a comment (``{- -}``, ``--``) is a
    tree-sitter EXTRA and is left out. They are joined by one space, except
    after ``(``, ``[`` and a promotion tick ``'`` and before ``)``, ``]`` and
    ``,``: ``( App   a )`` and ``(App a)`` are both ``(App a)``, ``'[ ]`` is
    ``'[]``. A bracket, a comma and a lone tick are tokens of their own, so
    dropping a space beside one never joins two other tokens, and two
    different heads stay two names. (The stable id writes the name through
    core's ``layout_free``, which does join a tick to its neighbour, so
    ``Context '[]`` and ``Context' []`` share a stable id before the
    occurrence split.)

    The NAME is not written through :func:`hypergumbo_core.analyze.base.layout_free`:
    its spacing is the C family's, and it would show Haskell's promoted
    ``Context '[]`` and the primed ``Context' []`` alike (``Context'[]``) and
    cut ``:<|>`` into ``: <|>``. Not the PureScript / Lean sibling's ``" ".join(text.split())``
    either: that keeps ``( App a )`` apart from ``(App a)`` and keeps
    comments.
    """
    leaves: list[str] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if current.is_extra:
            continue
        if current.child_count == 0:
            leaves.append(node_text(current, source))
        stack.extend(reversed(current.children))
    text = leaves[0] if leaves else ""
    for previous, leaf in pairwise(leaves):
        glued = previous in ("(", "[", "'") or leaf in (")", "]", ",")
        text += leaf if glued else f" {leaf}"
    return text


#: Declarations of a type, kind ``data``. A ``newtype`` is a ``data`` with one
#: constructor of one field, so it is the same kind of symbol.
_HS_DATA_DECLARATIONS = frozenset({"data_type", "newtype"})

#: Declarations of an instance, kind ``instance``. A standalone ``deriving
#: instance Eq Foo`` declares the same instance ``instance Eq Foo where`` does,
#: with a body the compiler writes; its head is read by ``_instance_head``.
_HS_INSTANCE_DECLARATIONS = frozenset({"instance", "deriving_instance"})

#: Kinds minted here with the producer formula (``class`` takes its table
#: formula downstream).
_HS_PRODUCER_KINDS = frozenset({"function", "data", "instance"})

#: A function's definitions: equations with arguments, a binding without.
_HS_EQUATIONS = frozenset({"function", "bind"})


def _hs_declaration_run(
    node: "tree_sitter.Node", name: str, source: bytes,
) -> list["tree_sitter.Node"]:
    """What a function's ``shape_id`` is hashed from: its type signature and
    every equation, in source order (WI-gifak D8).

    The grammar gives a function no node of its own: the ``signature`` and
    each equation (``function`` / ``bind``) are siblings in the module's
    ``declarations``, so the shape is the run of them that name ``name``. A
    signature naming several functions (``f, g :: Int``) names none of them
    here, as it gives none a ``signature``.
    """
    siblings = node.parent.children if node.parent is not None else [node]
    return [
        sibling for sibling in siblings
        if (sibling.type in _HS_EQUATIONS or sibling.type == "signature")
        and _get_function_name(sibling, source) == name
    ]


def _hs_class_has_code(node: "tree_sitter.Node") -> bool:
    """Whether a type class holds code: a default method's equation.

    A class of method signatures alone has no body to hash, so it gets no
    ``shape_id`` (WI-gifak rule (i)).
    """
    body = find_child_by_type(node, "class_declarations")
    return body is not None and any(c.type in _HS_EQUATIONS for c in body.children)


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    shapes: dict[str, ShapeSource],
) -> list[Symbol]:
    """Extract all symbols from a parsed Haskell file.

    Detects:
    - function/bind: Function definitions
    - data_type: Data type definitions
    - class: Type class definitions
    - instance: Instance declarations

    ``shapes`` receives, per symbol id, what its ``shape_id`` is hashed from
    (``FileAnalysis.shape_from_for_symbol``): a function's signature and
    equations (:func:`_hs_declaration_run`), and a class that holds a default
    method.
    """
    symbols: list[Symbol] = []
    seen_names: set[str] = set()

    # Parse the module header's export list so module-level symbols carry
    # is_exported correctly; the `exports` and `tests` seed sets for
    # `dead-code-maybe` depend on it. (history: WI-buvun)
    exported_names = _extract_module_exports(tree, source)
    # Every named top-level declaration is ``<Module>.<name>`` (WI-mulaj): the
    # module is what tells ``Main.main``, a program start, from a ``main`` of
    # any other module. ``None`` when the module is unknown.
    module_name = _file_module_name(tree, source)
    qualifier = (
        f"{module_name}{separator_for_language('haskell')}" if module_name else None
    )

    # First pass: collect type signatures
    type_signatures: dict[str, str] = {}

    for node in iter_tree(tree.root_node):
        if node.type == "signature":
            # Get function name from variable child
            var_node = find_child_by_type(node, "variable")
            if var_node:
                name = node_text(var_node, source)
                sig = _extract_haskell_signature(node, source)
                if sig:
                    type_signatures[name] = sig

    # INV-midag: a function is written as consecutive EQUATIONS, one per
    # pattern, and each is its own ``function``/``bind`` node. The symbol is
    # emitted once per name, from the first equation, so its span must run to
    # the LAST one. Otherwise every call in a later equation is anchored to the
    # right function but falls outside its span. Haskell requires a function's
    # equations to be adjacent, so first-to-last is exactly the function.
    last_equation_end: dict[str, tuple[int, int]] = {}
    for node in iter_tree(tree.root_node):
        if node.type in ("function", "bind") and (
            node.parent is None or node.parent.type == "declarations"
        ):
            eq_name = _get_function_name(node, source)
            if eq_name:
                end = (node.end_point[0], node.end_point[1])
                last_equation_end[eq_name] = max(last_equation_end.get(eq_name, end), end)

    def add_symbol(
        node: "tree_sitter.Node",
        name: str,
        kind: str,
        signature: Optional[str] = None,
        instance_class: Optional[str] = None,
        shape_from: Optional[ShapeSource] = None,
    ) -> None:
        """Add a symbol if not already seen.

        *instance_class* is an instance's class as written; it becomes the
        symbol's ``base_classes``. *shape_from* is what its ``shape_id`` is
        hashed from, if it has one.
        """
        if not name or name in seen_names:
            return  # pragma: no cover - skip empty/duplicate names
        seen_names.add(name)

        end_row, end_col = (
            last_equation_end.get(name, (node.end_point[0], node.end_point[1]))
            if kind == "function" else (node.end_point[0], node.end_point[1])
        )
        start_line = node.start_point[0] + 1
        end_line = end_row + 1
        span = Span(
            start_line=start_line,
            end_line=end_line,
            start_col=node.start_point[1],
            end_col=end_col,
        )
        sym_id = make_symbol_id("haskell", file_path, start_line, end_line, name, kind)
        if shape_from is not None:
            shapes[sym_id] = shape_from
        # WI-buvun: is_exported tri-state. No export list = all top-level
        # bindings are exported (Haskell default). With a list, only
        # names explicitly in it are exported. Instances aren't named in
        # the export list the same way, so one is exported when the list
        # names its class or its type.
        if exported_names is None:
            is_exported = True
        elif kind == "instance":
            # Instance: exported iff its class/type name is exported.
            # `name` here is "ClassName TypeName"; match either.
            parts = name.split()
            is_exported = any(p in exported_names for p in parts)
        else:
            is_exported = name in exported_names

        meta: Optional[dict[str, object]] = None
        stable_id: Optional[StableId] = None
        if kind in _HS_PRODUCER_KINDS:
            if kind == "function":
                patterns = find_child_by_type(node, "patterns")
                meta = {ARITY_KEY: patterns.named_child_count if patterns else 0}
            elif instance_class:
                # ``instance Yesod App`` is Haskell's "App is a Yesod": the
                # class membership a framework row's ``base_class:`` reads,
                # on the symbol the ``implements`` edge already leaves from.
                meta = {"base_classes": [instance_class]}
            stable_id = declared_arity_stable_id(
                kind=kind, lang="haskell", path=file_path, name=name,
                qualified_name=name, arity=declared_arity(meta),
            )

        symbols.append(Symbol(
            id=sym_id,
            stable_id=stable_id,
            meta=meta,
            name=name,
            kind=kind,
            language="haskell",
            path=file_path,
            span=span,
            origin=PASS_ID,
            origin_run_id=run_id,
            signature=signature,
            is_exported=is_exported,
            # The Symbol field only: the stable id above keeps the bare name
            # as its ``qualified_name`` input, so no id moves.
            qualified_name=f"{qualifier}{name}" if qualifier else None,
            # INV-loguk: CC gated to the callable kind so data/class/instance
            # subtrees don't aggregate; LOC likewise only for callables.
            cyclomatic_complexity=(
                compute_cyclomatic_complexity(node, "haskell")
                if kind == "function" else None
            ),
            line_span=(end_line - start_line + 1) if kind == "function" else None,
        ))

    # Second pass: extract symbols
    # Only extract module-level definitions — where-clause local bindings
    # (parent chain includes local_binds) produce orphan symbols since
    # they have no external callers.
    for node in iter_tree(tree.root_node):
        if node.type == "function":
            # Function with pattern matching — only module-level
            if node.parent and node.parent.type != "declarations":
                continue
            name = _get_function_name(node, source)
            if name:
                # Look up type signature
                sig = type_signatures.get(name)
                add_symbol(
                    node, name, "function", signature=sig,
                    shape_from=_hs_declaration_run(node, name, source),
                )

        elif node.type == "bind":
            # Simple binding (like main = ...) — only module-level
            if node.parent and node.parent.type != "declarations":
                continue
            name = _get_function_name(node, source)
            if name:
                sig = type_signatures.get(name)
                add_symbol(
                    node, name, "function", signature=sig,
                    shape_from=_hs_declaration_run(node, name, source),
                )

        elif node.type in _HS_DATA_DECLARATIONS:
            # Data type definition (``data``, or a ``newtype``: one
            # constructor with one field, a type all the same)
            name_node = find_child_by_type(node, "name")
            if name_node:
                name = node_text(name_node, source)
                add_symbol(node, name, "data")

        elif node.type == "class":
            # Type class definition
            name_node = find_child_by_type(node, "name")
            if name_node:
                name = node_text(name_node, source)
                add_symbol(
                    node, name, "class",
                    shape_from=node if _hs_class_has_code(node) else None,
                )

        elif node.type in _HS_INSTANCE_DECLARATIONS:
            # Instance declaration
            head = _instance_head(node, source)
            if head:
                class_name, type_name = head
                instance_name = f"{class_name} {type_name}".strip()
                add_symbol(
                    node, instance_name, "instance", instance_class=class_name,
                )

    return symbols


#: Handle-taking READ functions whose boundary the handle argument decides.
#:
#: WI-lipis. ``haskell.yaml`` declares every one of these under BOTH ``fs_read``
#: and ``ipc_recv``, because ``hGetLine stdin`` and ``hGetLine h`` are the same
#: row and different crossings (INV-bagok / INV-zumin class (b)). This set is
#: the producer half of that: it decides which calls are worth asking about.
#:
#: NO PER-FUNCTION ARGUMENT INDEX, unlike the C sibling, and the asymmetry is
#: real rather than an omission -- every function here takes its Handle FIRST
#: (``hGet h n``, ``hGetSome h n``), whereas C puts the stream third in
#: ``fgets`` and first in ``fscanf``. A shared "last argument" rule would get
#: ``fscanf`` wrong in the direction that INVENTS a crossing.
_HS_HANDLE_READERS: frozenset[str] = frozenset({
    "hGetContents", "hGetLine", "hGetChar",
    "hGet", "hGetSome", "hGetNonBlocking",
})

#: Standard streams. A read here crosses ``ipc_recv`` via ``std_stream``.
_HS_STD_HANDLES: frozenset[str] = frozenset({"stdin", "stdout", "stderr"})

#: Calls that produce a ``Handle`` over a PATH.
#:
#: ``hDuplicate`` and friends are deliberately absent: they take a Handle whose
#: nature was established wherever THAT handle came from, so classifying them
#: here could assert a filesystem read over a standard stream. (history:
#: INV-vaduk)
_HS_PATH_HANDLE_PRODUCERS: tuple[str, ...] = ("openFile", "openBinaryFile")


def _hs_classify_handle_text(text: str) -> Optional[str]:
    """``io_target_kind`` for an expression that produces a ``Handle``.

    ONE PLACE, so an inline handle and a resolved binding cannot drift into
    disagreeing about what ``openFile`` is -- the same reason the C and Go
    siblings each have exactly one such function.

    FAIL CLOSED: an expression this cannot name returns ``None`` and the call
    is left classified exactly as the catalogue's first-declared row says. The
    direction here ADDS findings, so an unrecognised handle must not guess.
    """
    stripped = text.strip().strip("()").strip()
    if stripped in _HS_STD_HANDLES:
        return "std_stream"
    parts = stripped.split()
    if len(parts) > 1 and parts[0] in _HS_PATH_HANDLE_PRODUCERS:
        return "host_path"
    return None


#: Node types that can be the top-level definition enclosing a call.
#:
#: BOTH ARE REQUIRED. Haskell spells a definition with NO arguments
#: (``f = do ...``) as ``bind`` and one WITH arguments (``f p = do ...``) as
#: ``function`` -- and the second is the common shape for exactly the code this
#: seam is about, since a ``Handle`` usually arrives as a parameter or is opened
#: from one. Searching only ``bind`` would silently abstain on every
#: parameterised function, a false NEGATIVE in the direction that loses a source.
_HS_DEFINITION_TYPES: frozenset[str] = frozenset({"bind", "function"})


def _hs_enclosing_definition(
    node: "tree_sitter.Node",
) -> Optional["tree_sitter.Node"]:
    """The OUTERMOST definition ancestor of *node*.

    OUTERMOST, not nearest. Haskell spells both a top-level definition and a
    ``do`` statement as ``bind``, so taking the first match walking up would
    scope the search to the single statement the call sits in, where no earlier
    binding can ever be found.
    """
    outermost: Optional["tree_sitter.Node"] = None
    current = node.parent
    while current is not None:
        if current.type in _HS_DEFINITION_TYPES:
            outermost = current
        current = current.parent
    return outermost


def _hs_binding_rhs(
    node: "tree_sitter.Node", source: bytes, name: str,
) -> Optional[str]:
    """Text of the LAST binding of *name* at or above *node*'s line.

    Deliberately smaller than a reaching-def solver and its answers are a
    SUBSET of one: the enclosing definition only, textual line order only, no
    branch or guard reasoning. The analyzer runs before any DDG exists, so the
    alternative is not "use the solver" but "answer nothing".

    ORDER IS THE POINT, and both directions are pinned by tests. A scan taking
    the last match in the FILE would read a rebinding BELOW the call as if it
    reached it; one taking the first would miss a rebinding above it.
    """
    body = _hs_enclosing_definition(node)
    if body is None:  # pragma: no cover - see below
        # DEFENSIVE. Every call the analyzer emits an edge for sits inside a
        # ``bind`` or a ``function``, because the edge needs a CALLER and the
        # caller symbol comes from one of those nodes; with both in
        # ``_HS_DEFINITION_TYPES`` this cannot be reached. Kept because the
        # walk can return None and that must be handled where it is read.
        return None
    use_line = node.start_point[0]
    best_line = -1
    best_text: Optional[str] = None
    stack = [body]
    while stack:
        current = stack.pop()
        stack.extend(current.children)
        if current.type != "bind" or len(current.children) < 3:
            continue
        target = current.children[0]
        if target.type != "variable" or node_text(target, source) != name:
            continue
        # A MONADIC BIND, not a definition. Haskell spells both ``h <- expr``
        # and ``f = expr`` as ``bind``, and only the first one binds a value in
        # this scope: a definition's second child is a ``match`` holding the
        # whole right-hand side including the ``=``. Requiring the ``<-`` token
        # is what keeps ``f = do ...`` from being read as a binding of ``f``.
        if current.children[1].type != "<-":
            continue
        line = current.start_point[0]
        if line > use_line or line < best_line:
            continue
        best_line = line
        best_text = node_text(current.children[2], source)
    return best_text


def _hs_handle_target_kind(
    node: "tree_sitter.Node", source: bytes, callee_name: str,
) -> Optional[str]:
    """``io_target_kind`` for a handle-taking read at *node*, or ``None``.

    *node* is the ``apply`` whose first child named ``callee_name``, so the
    handle is ``children[1]`` -- true for both arities in this family, because
    ``hGet h n`` parses as ``apply(apply(hGet, h), n)`` and the edge is emitted
    at the INNER apply.
    """
    if callee_name not in _HS_HANDLE_READERS or len(node.children) < 2:
        return None
    arg_text = node_text(node.children[1], source)
    direct = _hs_classify_handle_text(arg_text)
    if direct is not None:
        return direct
    bound = _hs_binding_rhs(node, source, arg_text.strip())
    if bound is None:
        return None
    return _hs_classify_handle_text(bound)


def _hs_call_meta(
    node: "tree_sitter.Node", source: bytes, callee_name: str,
) -> dict[str, str]:
    """Edge ``meta`` for one application, with the handle's origin when known.

    ONE BUILDER FOR BOTH BRANCHES on purpose. The resolved and unresolved arms
    below construct the same edge from the same AST node and differ only in
    ``dst``; giving each its own meta literal is how the two drift, and a
    stamp that reached only the unresolved arm would be invisible in exactly
    the repositories that resolve their own helpers.
    """
    meta = {"call_construct": "application"}
    kind = _hs_handle_target_kind(node, source, callee_name)
    if kind is not None:
        meta["io_target_kind"] = kind
    return meta


#: Monadic combinators whose ARGUMENT is an action they run.
#:
#: A NAME LIST IS UNAVOIDABLE HERE and the reason is the same one that makes
#: this whole seam necessary: ``f act`` runs ``act`` for some ``f`` and passes
#: it as a value for others, and nothing in the syntax says which. ``mapM_
#: getLine`` does not run ``getLine``. So the choice is a list or nothing, and
#: the list is kept to combinators whose ONLY purpose is to run the action.
#:
#: ``liftIO`` is by far the most common combinator in this position, typically
#: as ``liftIO getCurrentTime``. ``fmap``/``mapM``/``traverse`` are
#: deliberately ABSENT: they take a function and a container, so their first
#: argument is exactly the passed-as-a-value case.
_HS_ACTION_COMBINATORS: frozenset[str] = frozenset({
    "void", "forever", "liftIO", "try", "replicateM", "replicateM_",
})

#: Node types that BIND a name inside a definition, so a use of that name is
#: not a call to anything the analyzer can name.
_HS_PATTERN_TYPES: frozenset[str] = frozenset({"patterns"})


def _hs_bare_identifier(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[tuple[str, Optional[str]]]:
    """``(name, qualifier)`` if *node* is a bare identifier, else ``None``.

    A ``qualified`` node keeps its qualifier (an alias, or a module name)
    separate rather than folded into the
    name, because the catalogue rows ``Data.Text.IO``'s ``getLine`` under a
    DIFFERENT boundary note from Prelude's and the alias is what tells them
    apart. Folding would produce ``T.getLine``, a module-qualified name in the
    NAME slot (history: INV-januj).
    """
    if node.type == "variable":
        return node_text(node, source), None
    if node.type == "qualified":
        module_node = find_child_by_type(node, "module")
        var_node = find_child_by_type(node, "variable")
        if var_node is None:
            return None  # pragma: no cover - the grammar always pairs them
        return node_text(var_node, source), _hs_qualifier(module_node, source)
    return None


def _hs_qualifier(
    module_node: Optional["tree_sitter.Node"], source: bytes,
) -> Optional[str]:
    """The qualifier a ``qualified`` node writes, every part joined
    (``M``, ``Data.Map``), or ``None`` when it writes none."""
    if module_node is None:
        return None  # pragma: no cover - the grammar always pairs them
    parts = [node_text(c, source) for c in module_node.children if c.type == "module_id"]
    return ".".join(parts) or None


def _hs_collect_variables(node: "tree_sitter.Node", source: bytes) -> set[str]:
    """Every ``variable`` name at or under *node* -- a pattern's bound names.

    A pattern is not always one identifier (``(a, b) <- act``), so the whole
    subtree is taken rather than the first child.
    """
    names: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        stack.extend(current.children)
        if current.type == "variable":
            names.add(node_text(current, source))
    return names


def _hs_locally_bound_names(
    definition: "tree_sitter.Node", source: bytes,
) -> set[str]:
    """Names bound INSIDE *definition*: ``<-`` binders, parameters, let/where.

    FAIL CLOSED, the same rule ``_hs_classify_handle_text`` states for the
    handle seam: this walker feeds a seam that ADDS edges, so a name the
    definition binds for itself is left alone rather than guessed at. A
    ``pat <- act`` site often names something bound in the enclosing
    definition -- ``act <- mkAction`` then ``act`` -- and an edge there would
    assert a call to a local value.

    THE DEFINITION'S OWN NAME IS NOT COLLECTED. A top-level ``main = do ...``
    is spelled ``bind`` exactly like a ``let`` binding, so this looks only at
    ``bind`` nodes carrying ``<-`` and at ``bind``/``function`` nodes under a
    ``local_binds``; collecting every ``bind`` would suppress self-recursion.

    THE COST IS A KNOWN FALSE NEGATIVE: ``let g = getLine`` then ``s <- g``
    really does run ``getLine``, and this abstains. Resolving it needs
    ``_hs_binding_rhs``-style origin chasing, which is a separate seam.
    """
    names: set[str] = set()
    stack = [definition]
    while stack:
        current = stack.pop()
        stack.extend(current.children)
        if current.type in _HS_PATTERN_TYPES:
            names |= _hs_collect_variables(current, source)
        elif current.type == "bind" and any(
            child.type == "<-" for child in current.children
        ):
            names |= _hs_collect_variables(current.children[0], source)
        elif current.type == "local_binds":
            for child in current.children:
                if child.type in _HS_DEFINITION_TYPES and child.children:
                    names |= _hs_collect_variables(child.children[0], source)
    return names


def _hs_action_operands(
    node: "tree_sitter.Node", source: bytes,
) -> list["tree_sitter.Node"]:
    """Sub-nodes of *node* that a bare identifier would be EXECUTED in.

    Three positions: the action of ``pat <- act``, a bare ``do`` statement,
    and the argument of a combinator in ``_HS_ACTION_COMBINATORS``
    (``liftIO act``). These are where a bare identifier is a catalogued action
    most often and a name bound in the enclosing definition least often, and
    together they hold the large majority of catalogued sites.

    THE INFIX OPERATORS ARE EXCLUDED DELIBERATELY, NOT BY OVERSIGHT. Operands
    of ``<$>``, ``>>=``, ``=<<``, ``<*>``, ``*>`` and ``<*`` are just as much
    execution positions semantically -- but Haskell spells ``fmap`` over
    Maybe, lists and Either with the same operators it spells IO with, and
    without types the two are indistinguishable. Their operands are wrong-edge
    sites (a locally bound or non-IO value) markedly more often than the
    covered positions', and they add few catalogued sites. ``test_infix_operand_is_deliberately_excluded`` pins the
    exclusion. (history: INV-fofoj)
    """
    kind = node.type
    if kind == "bind" and any(child.type == "<-" for child in node.children):
        return [node.children[-1]]
    if kind == "exp" and node.parent is not None and node.parent.type == "do":
        named = [child for child in node.children if child.is_named]
        return named if len(named) == 1 else []
    if kind == "apply":
        named = [child for child in node.children if child.is_named]
        if len(named) == 2:
            head = _hs_bare_identifier(named[0], source)
            if head is not None and head[0] in _HS_ACTION_COMBINATORS:
                return [named[1]]
    return []


def _derive_haskell_gated_names() -> frozenset[str]:
    """Catalogued haskell names the F3 gate REFUSES without a module hint.

    ``gate_named_entry`` ends with ``if name in ambiguous_names: return None``,
    so a bare AMBIGUOUS name reaches nothing while a bare unambiguous one still
    matches through the permissive short-name path. So these are the only
    names a module hint can HELP: stamping any other name switches module
    filtering on for a call that already classifies -- buying nothing and
    risking the fallback, which moves verdicts the wrong way. (history:
    WI-lokun, WI-lajus)

    Derived from the catalogue rather than listed, so a row added to
    ``ambiguous_names`` later is covered without editing this module.
    """
    from hypergumbo_core.io_boundary import load_catalog

    catalog = load_catalog("haskell")
    named = {p.name for p in catalog.primitives if p.name}
    return frozenset(named & set(catalog.ambiguous_names or ()))


HASKELL_GATED_NAMES: frozenset[str] = _derive_haskell_gated_names()

#: Haskell imports ``Prelude`` implicitly, so it appears in NO import line.
_HS_IMPLICIT_MODULE = "Prelude"


def _hs_unqualified_import_decls(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> Iterator[tuple[str, Optional[str], list[str]]]:
    """Each import that is not ``qualified``: ``(module, list kind, names)``.

    The list kind is ``None`` for an import with no list (every export comes
    into scope), ``"hiding"`` for ``import M hiding (...)`` and ``"only"`` for
    ``import M (...)``; ``names`` are the names the list writes. A
    ``qualified`` import puts no bare name in scope, so it is not yielded.
    """
    for node in iter_tree(tree.root_node):
        if node.type != "import":
            continue
        kinds = [c.type for c in node.children]
        if "qualified" in kinds:
            continue
        module_node = next(
            (c for c in node.children if c.type == "module"), None,
        )
        if module_node is None:  # pragma: no cover - defensive: a damaged import line
            continue
        import_list = next(
            (c for c in node.children if c.type == "import_list"), None,
        )
        names = [] if import_list is None else [
            node_text(c, source)
            for c in import_list.children
            if c.type == "import_name"
        ]
        kind = None if import_list is None else ("hiding" if "hiding" in kinds else "only")
        yield node_text(module_node, source), kind, names


def _extract_unqualified_imports(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> tuple[dict[str, str], set[str]]:
    """Which module brings each UNQUALIFIED name into scope, and what Prelude hides.

    Returns ``(explicit, prelude_hidden)``:

    * ``explicit`` maps a name listed in an unqualified ``import M (name)`` to
      ``M``. A ``qualified`` import is skipped deliberately -- it does NOT put
      the bare name in scope, so a bare occurrence cannot have come from it.
    * ``prelude_hidden`` is the set from ``import Prelude hiding (...)``, which
      is the case that makes an otherwise-safe implicit-Prelude inference wrong.

    Two imports cannot legally claim the same unqualified name in a module that
    actually uses it, so a later entry overwriting an earlier one is not a case
    worth arbitrating here.
    """
    explicit: dict[str, str] = {}
    prelude_hidden: set[str] = set()

    for module_name, kind, names in _hs_unqualified_import_decls(tree, source):
        if kind == "hiding":
            if module_name == _HS_IMPLICIT_MODULE:
                prelude_hidden.update(names)
        elif kind == "only":
            for name in names:
                explicit[name] = module_name
    return explicit, prelude_hidden


def _extract_open_imports(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> dict[str, frozenset[str]]:
    """Each module imported unqualified with no list or a ``hiding`` list,
    mapped to the names it hides: every other export of it is in scope."""
    return {
        module_name: frozenset(names)
        for module_name, kind, names in _hs_unqualified_import_decls(tree, source)
        if kind != "only"
    }


def _hs_module_file(module: str) -> str:
    """The file a module lives in, as the shared lookup's hints match a
    holder's path: ``A.B.C`` is ``A/B/C.hs`` (the Haskell convention)."""
    return module.replace(".", "/") + ".hs"


class _HsImports(NamedTuple):
    """One file's import context, read once per file (scoping is file-wide)."""

    #: ``import ... as A``: alias -> module name.
    aliases: dict[str, str]
    #: A name an unqualified import list writes -> that import's module.
    explicit: dict[str, str]
    #: The names ``import Prelude hiding (...)`` hides.
    prelude_hidden: set[str]
    #: :func:`_extract_open_imports`.
    open_modules: dict[str, frozenset[str]]

    def module_of(self, qualifier: str) -> str:
        """The module a written qualifier names: an alias's, else itself."""
        return self.aliases.get(qualifier, qualifier)

    def scope(self, name: str) -> list[str]:
        """The files of the modules that can bring bare ``name`` into scope."""
        modules = [m for m, hidden in self.open_modules.items() if name not in hidden]
        if name in self.explicit:
            modules.append(self.explicit[name])
        return [_hs_module_file(m) for m in modules]


def _hs_bare_call_module(
    callee_name: str,
    explicit: dict[str, str],
    prelude_hidden: set[str],
    prelude_exports: frozenset[str],
) -> Optional[str]:
    """The module a BARE call's name came from, or None to stay ``external``.

    Only two routes count as evidence, and everything else abstains:

    (a) an unqualified import list names it -- ``import Network.Socket.ByteString
        (recv)`` then bare ``recv``.
    (b) the IMPLICIT Prelude: ``print`` is catalogued under ``Prelude`` and
        Prelude is in no import line at all. Taken only when nothing else
        claims the name and ``import Prelude hiding (...)`` does not hide
        it -- ``import Data.Text.IO (readFile)`` beside
        ``import Prelude hiding (readFile)`` must yield ``Data.Text.IO``,
        never ``Prelude``.

    Abstaining is the safe direction: ``external`` keeps the permissive
    short-name path, and a WRONG module hint would switch module filtering on
    and kill it.

    ROUTE (b) ALSO COVERS THE base-compat IDIOM, where its name misleads:
    ``import Prelude ()`` + ``import Prelude.Compat`` (servant writes this),
    where the empty import list SUPPRESSES the implicit Prelude and the name
    arrives re-exported from ``Prelude.Compat``. Stamping ``Prelude`` is still
    correct, because ``Prelude.Compat`` re-exports ``Prelude.print`` verbatim
    and the catalogue rows a function's HOME module, not whichever module
    re-exported it into a given file. Route (b) is therefore better read as
    "the name's home module is Prelude and nothing in this file claims
    otherwise" than as a claim about the implicit import specifically.
    """
    if callee_name in explicit:
        return explicit[callee_name]
    if callee_name in prelude_hidden:
        return None
    if callee_name in prelude_exports:
        return _HS_IMPLICIT_MODULE
    return None


def _derive_haskell_prelude_exports() -> frozenset[str]:
    """Catalogued names whose module is ``Prelude``.

    The catalogue is not a model of Prelude's full export list and is not
    treated as one: it is only consulted for names that ALREADY have a row,
    which is the only population a module hint could help anyway.
    """
    from hypergumbo_core.io_boundary import load_catalog

    return frozenset(
        p.name for p in load_catalog("haskell").primitives
        if p.module == _HS_IMPLICIT_MODULE and p.name
    )


HASKELL_PRELUDE_EXPORTS: frozenset[str] = _derive_haskell_prelude_exports()


def _hs_emit_call_edge(
    node: "tree_sitter.Node",
    source: bytes,
    callee_name: str,
    qualifier: Optional[str],
    meta: dict[str, str],
    local_symbols: dict[str, Symbol],
    resolver: NameResolver,
    run_id: str,
    imports: _HsImports,
) -> Optional[Edge]:
    """One ``calls`` edge from *node*, resolved when the resolver knows it.

    ONE BUILDER FOR BOTH CALL POSITIONS. An application and a bare monadic
    action differ only in which AST node carries the name and in *meta*'s
    ``call_construct``; giving each its own copy is how the resolved/external
    split, the confidence numbers and the ``is_resolved`` flag (WI-nurun)
    drift apart between them -- the same reasoning ``_hs_call_meta`` records
    for its two arms.

    The evidence is a file (module docstring): the qualifier's module as the
    one ``path_hint``; for a bare name several declarations hold, the file's
    import scope for it as ``path_hints``.
    """
    caller = _find_enclosing_function_haskell(node, source, local_symbols)
    if caller is None:
        return None
    if qualifier:
        lookup_result = resolver.lookup(
            callee_name, path_hint=_hs_module_file(imports.module_of(qualifier)),
        )
    else:
        scope = imports.scope(callee_name) if len(resolver.holders(callee_name)) > 1 else []
        lookup_result = resolver.lookup(callee_name, path_hints=scope or None)
    # ADR-0039 ruling 6: a resolved callee's match quality (the resolver's
    # grade times the short-name penalty) interpolates in the ast_call band.
    resolution_score: float | None = None
    if lookup_result.found and lookup_result.symbol:
        dst: str = lookup_result.symbol.id
        resolution_score = (
            lookup_result.confidence * _short_name_penalty(callee_name)
        )
    else:
        # Unresolved call -- a synthetic external node so I/O boundary tagging
        # can match stdlib calls (readFile, putStrLn, getLine). The module hint
        # comes from a qualified import when there is one, otherwise
        # "external" so the tagger uses unfiltered short-name matching (not
        # "?" which would fail module filtering and return None).
        # A bare AMBIGUOUS name is refused outright by the F3 gate when it has
        # no module hint, so unstamped `print err` would reach nothing while
        # `putStrLn "x"` -- unambiguous, same module, same file -- classifies
        # fine. Only that population is stamped, and only from the file's own
        # import context; everything else keeps `external` and the permissive
        # short-name path it exists to enable. (history: WI-lokun)
        module_hint = imports.aliases.get(qualifier) if qualifier else None
        if not module_hint and callee_name in HASKELL_GATED_NAMES:
            module_hint = _hs_bare_call_module(
                callee_name, imports.explicit, imports.prelude_hidden,
                HASKELL_PRELUDE_EXPORTS,
            )
        dst = f"haskell:{module_hint if module_hint else 'external'}:0-0:{callee_name}:function"
        # An external callee is unresolved (ADR-0037); flagged so, it derives
        # the ast_call unresolved base instead of a hand-kept literal.
    return Edge.create(
        src=caller.id,
        dst=dst,
        edge_type="calls",
        line=node.start_point[0] + 1,
        origin=PASS_ID,
        origin_run_id=run_id,
        evidence_type="ast_call",
        resolution_score=resolution_score,
        is_resolved=resolution_score is not None,
        meta=meta,
        resolved_by=(
            lookup_result.resolved_by if resolution_score is not None else None
        ),
    )


def _find_enclosing_function_haskell(
    node: "tree_sitter.Node",
    source: bytes,
    local_symbols: dict[str, Symbol],
) -> Optional[Symbol]:
    """Find the function that contains this node by walking up parents."""
    current = node.parent
    while current:
        if current.type in ("function", "bind"):
            name = _get_function_name(current, source)
            if name in local_symbols:
                return local_symbols[name]
        current = current.parent
    return None  # pragma: no cover - no enclosing function


def _extract_import_aliases(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> dict[str, str]:
    """Extract import aliases for disambiguation.

    In Haskell:
        import qualified Data.Map as M -> M maps to Data.Map

    Returns a dict mapping alias names to full module paths.
    """
    aliases: dict[str, str] = {}

    for node in iter_tree(tree.root_node):
        if node.type != "import":
            continue

        # Check for 'as' keyword followed by alias
        module_name: Optional[str] = None
        alias_name: Optional[str] = None
        has_as = False

        for child in node.children:
            if child.type == "module" and not has_as:
                # This is the main module being imported
                module_name = node_text(child, source)
            elif child.type == "as":
                has_as = True
            elif child.type == "module" and has_as:
                # This is the alias
                alias_name = node_text(child, source)

        if module_name and alias_name:
            aliases[alias_name] = module_name

    return aliases


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    file_symbols: list[Symbol],
    resolver: NameResolver,
    run_id: str,
    import_aliases: dict[str, str] | None = None,
) -> list[Edge]:
    """Extract call, import, and implements edges from a parsed Haskell file.

    Args:
        import_aliases: Optional dict mapping module aliases to full paths.

    Detects:
    - import: Import statements
    - apply: Function application (calls)
    - instance: Typeclass instance → typeclass 'implements' edges
    """
    if import_aliases is None:  # pragma: no cover - defensive default
        import_aliases = {}
    #: Which module brings each UNQUALIFIED name into scope, per file. Computed
    #: once here rather than per call site: it is a property of the file's
    #: import block, and Haskell's scoping is file-wide (WI-lokun).
    imports = _HsImports(
        import_aliases, *_extract_unqualified_imports(tree, source),
        _extract_open_imports(tree, source),
    )
    edges: list[Edge] = []
    file_id = make_file_id("haskell", file_path)

    # Build local symbol map for this file (name -> symbol)
    local_symbols = {s.name: s for s in file_symbols}
    #: Locally-bound names per enclosing definition, computed once.
    bound_name_cache: dict[tuple[int, int], set[str]] = {}

    for node in iter_tree(tree.root_node):
        if node.type == "import":
            # Import statement
            module_name = _get_module_name(node, source)
            if module_name:
                module_id = f"haskell:{module_name}:0-0:module:module"
                edge = Edge.create(
                    src=file_id,
                    dst=module_id,
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="import",
                )
                edges.append(edge)

        elif node.type in _HS_INSTANCE_DECLARATIONS:
            # Typeclass instance → typeclass 'implements' edge
            head = _instance_head(node, source)
            if head:
                class_name, type_name = head
                # Build instance symbol name to find the src symbol
                instance_name = f"{class_name} {type_name}".strip()
                instance_sym = local_symbols.get(instance_name)
                if instance_sym:
                    # Try to resolve the typeclass. A qualified class
                    # (``S.Shape``) is looked up by its own name, with the
                    # alias's module as the hint, as a qualified call is.
                    # An unqualified class has no alias and so no hint.
                    alias, _, bare_class = class_name.rpartition(".")
                    class_lookup = resolver.lookup(
                        bare_class,
                        path_hint=_hs_module_file(imports.module_of(alias)) if alias else None,
                    )
                    if class_lookup.found and class_lookup.symbol:
                        class_sym = class_lookup.symbol
                    else:
                        # Look in local symbols (same-file typeclass)
                        class_sym = local_symbols.get(class_name)  # pragma: no cover
                    if class_sym:
                        edge = Edge.create(
                            src=instance_sym.id,
                            dst=class_sym.id,
                            edge_type="implements",
                            line=node.start_point[0] + 1,
                            origin=PASS_ID,
                            origin_run_id=run_id,
                            evidence_type="typeclass_instance",
                        )
                        edges.append(edge)

        elif node.type == "apply":
            # Function application
            # First child is typically the function being called
            if node.children:
                first_child = node.children[0]
                callee_name = None
                qualifier: Optional[str] = None

                if first_child.type == "variable":
                    callee_name = node_text(first_child, source)
                elif first_child.type == "qualified":
                    # Qualified call: M.lookup
                    module_node = find_child_by_type(first_child, "module")
                    var_node = find_child_by_type(first_child, "variable")
                    if module_node and var_node:
                        qualifier = _hs_qualifier(module_node, source)
                        callee_name = node_text(var_node, source)
                elif first_child.type == "apply":  # pragma: no cover - curried application
                    # Curried application - get innermost function
                    innermost = first_child  # pragma: no cover
                    while innermost.children and innermost.children[0].type == "apply":  # pragma: no cover
                        innermost = innermost.children[0]  # pragma: no cover
                    if innermost.children and innermost.children[0].type == "variable":  # pragma: no cover
                        callee_name = node_text(innermost.children[0], source)  # pragma: no cover

                # Skip 'return' (monadic lift, not a real call) but keep
                # I/O primitives like putStrLn, print, readFile, writeFile
                # so they produce edges matchable by the I/O boundary catalog.
                if callee_name and callee_name != "return":
                    call_edge = _hs_emit_call_edge(
                        node, source, callee_name, qualifier,
                        _hs_call_meta(node, source, callee_name),
                        local_symbols, resolver, run_id, imports,
                    )
                    if call_edge is not None:
                        edges.append(call_edge)

        # A zero-argument IO action is a BARE IDENTIFIER, not an application,
        # so none of the branches above can see it. Without this loop
        # ``getLine`` would emit no edge while ``readProcess "uname" [] ""`` in
        # the identical flow shape emits one, leaving every catalogued
        # zero-argument row (getLine, getArgs, getEnvironment, exitFailure,
        # getCurrentTime) unreachable however it is classified.
        # (history: INV-fofoj)
        for operand in _hs_action_operands(node, source):
            identifier = _hs_bare_identifier(operand, source)
            if identifier is None:
                continue
            action_name, action_qualifier = identifier
            if action_name == "return":
                continue
            definition = _hs_enclosing_definition(operand)
            if definition is None:  # pragma: no cover - an edge needs a caller
                continue
            key = (definition.start_byte, definition.end_byte)
            # KEYED ON BYTE SPAN, NOT ``id()``: tree-sitter hands out a fresh
            # ``Node`` object per access, so identity never matches itself.
            if key not in bound_name_cache:
                bound_name_cache[key] = _hs_locally_bound_names(definition, source)
            if action_name in bound_name_cache[key]:
                continue
            action_edge = _hs_emit_call_edge(
                operand, source, action_name, action_qualifier,
                {"call_construct": "monadic_action"},
                local_symbols, resolver, run_id, imports,
            )
            if action_edge is not None:
                edges.append(action_edge)

    return edges


class HaskellAnalyzer(TreeSitterAnalyzer):
    """Haskell language analyzer using tree-sitter-haskell.

    Extracts functions, data types, type classes, instances, imports,
    and function call relationships from Haskell source files.
    """

    lang = "haskell"
    file_patterns: ClassVar[list[str]] = ["*.hs"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    grammar_module = "tree_sitter_haskell"
    create_file_symbols = True

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """Extract functions, data types, classes, instances from a Haskell file."""
        analysis = FileAnalysis()

        file_symbols = _extract_symbols_from_file(
            tree, source, rel_path, run.execution_id,
            analysis.shape_from_for_symbol,
        )
        analysis.symbols.extend(file_symbols)

        # Build symbol_by_name for edge resolution
        for sym in file_symbols:
            analysis.symbol_by_name[sym.name] = sym

        return analysis

    def get_import_aliases(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
    ) -> dict[str, str]:
        """Extract Haskell import aliases (import qualified ... as ...)."""
        return _extract_import_aliases(tree, source)

    def extract_edges_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict[str, Symbol],
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> list[Edge]:
        """Extract call and import edges from a Haskell file."""
        file_symbols = list(local_symbols.values())
        return _extract_edges_from_file(
            tree, source, rel_path, file_symbols,
            resolver, run.execution_id,
            import_aliases=import_aliases,
        )


_analyzer = HaskellAnalyzer()


def is_haskell_tree_sitter_available() -> bool:
    """Check if tree-sitter with Haskell grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("haskell")
def analyze_haskell(repo_root: Path) -> AnalysisResult:
    """Analyze Haskell files in a repository."""
    return _analyzer.analyze(repo_root)
