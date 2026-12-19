# SPDX-License-Identifier: AGPL-3.0-or-later
"""OCaml analysis pass using tree-sitter-ocaml.

This analyzer uses tree-sitter to parse OCaml files and extract:
- Function declarations (let bindings)
- Type definitions (type declarations)
- Module definitions
- Open statements (imports)
- Function call relationships

If tree-sitter with OCaml support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration.
The base class handles grammar checking, file discovery,
and result assembly. This module overrides _create_parser() because
tree-sitter-ocaml uses language_ocaml() instead of the standard language().

1. Check if tree-sitter-ocaml is available
2. If not available, return skipped result (not an error)
3. Two-pass analysis:
   - Pass 1: Parse all files, extract their symbols
   - Pass 2: Bind each call the caller's own file decides, report the rest
     with its facts, and hand over each file's import table
4. Detect function calls and open statements

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-ocaml package for grammar
- Same pattern as other tree-sitter analyzers for consistency

OCaml-Specific Considerations
-----------------------------
- OCaml has `let` bindings for function definitions
- Types are defined with `type` keyword
- Modules are defined with `module X = struct ... end`
- `open Module` brings module into scope
- Function application uses whitespace (no parens needed)

Scope and identity (INV-kagib, WI-tusad)
----------------------------------------
Every ``let`` binding of a structure is its own symbol: each ``and``-joined
binding of a ``let rec ... and ...``, a shadowing redefinition of a name, and a
same-name binding in another module. Before, a per-file set of seen names kept
only the first, so ``module B``'s ``run`` was absent from the graph whenever
``module A`` also bound one. A binding inside ``module A = struct ... end`` is
named ``A.run`` (nested modules chain: ``A.C.deep``), the way OCaml code outside
the module refers to it; a top-level binding keeps its bare name. Type and
module symbols are emitted per declaration and named the same way (``A.t``,
``A.C``; WI-tusad scheme bump, INV-fabih): they kept their bare names, so
``type t`` in modules ``A`` and ``B`` shared one table key and deleting the
first moved the second's id. Their ids are the backstop's type/module table
formula over that name.

A ``let`` local to an expression (``let g z = z in ...``) is emitted only when it
binds a function (it has parameters or its body is a ``fun`` / ``function``),
named bare, with the enclosing bindings in its scope chain (``f/g``); a local
value binding (``let x = 1 in``) is a variable, not a function, and is not
emitted. The first binding of a definition spans the whole ``value_definition``
(as before); a later ``and`` binding spans its own ``let_binding``.

Each binding records its parameters in ``meta["parameters"]`` (an optional
``?x`` parameter is a default; the empty list for a value) and mints the
ADR-0035 producer stable_id through ``overload_arity.declared_arity_stable_id``
over the scope chain, so deleting an earlier same-name binding moves no other
binding's id. Calls are anchored on the enclosing binding by its declaration
position, never its name; a call in no emitted binding (``let () = ...``) has
the file for its caller.

A binding's ``shape_id`` (spec section 6) is hashed from its ``let_binding``:
name, parameters and body, without the ``and`` bindings its
``value_definition`` also holds. It is handed to the shared shape step through
``FileAnalysis.add_symbol``'s ``shape_from``, so the docstring keeps coming
from the position lookup.

Calls (ADR-0064, batch 5e)
--------------------------
A compilation unit is a file: ``foo.ml`` is the module ``Foo``, and every
declaration records ``Foo.<name>`` (``Foo.A.run``) in ``qualified_name``, which
no stable id hashes (the id takes the name and the scope chain; a local
function gets none: it is no component of a module). The analyzer binds a call
only where OCaml's scoping makes a declaration of the caller's OWN file the
callee (``_OcamlScopes``): a bare name to the binding in scope at the call
(``lexical_scope``), ``M.f`` with ``M`` a structure of the file in scope there
(``qualified``). A name bound to a value that is no declaration (a parameter, a
pattern, an ``external``) is no call of one, and gets no edge. Every other call
is a stub (``make_unresolved_edge``) with the qualifier as written; the file's
import table (``_file_import_scope``: a table of FILES) says which file each
module name it writes stands for and which files its top-level ``open`` /
``include`` bring in, and the shared linkers decide through it. Before, every
call was looked up by its name among all the run's declarations, the last one
registered winning (``Lwt.return`` was bound to a functor's ``Make.return``,
``List.length`` to the one ``length`` of the tree). No argument count is
reported: a curried call may write fewer or more arguments than the function
declares parameters.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterable, Iterator, NamedTuple, Optional

from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.ir import Edge, Span, StableId, Symbol, make_pass_id
from hypergumbo_core import resolved_by
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    ShapeSource,
    SymbolsAt,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, declared_arity, declared_arity_stable_id, parameter_entry,
)

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("ocaml")


def find_ocaml_files(repo_root: Path) -> Iterator[Path]:
    """Yield all OCaml files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _get_type_name(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract type name from type_binding node."""
    type_constructor = find_child_by_type(node, "type_constructor")
    if type_constructor:
        return node_text(type_constructor, source)
    return ""  # pragma: no cover


def _get_module_name(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract module name from module_binding node."""
    module_name = find_child_by_type(node, "module_name")
    if module_name:
        return node_text(module_name, source)
    return ""  # pragma: no cover


def _get_open_module_path(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract module path from open_module node."""
    module_path = find_child_by_type(node, "module_path")
    if module_path:
        return node_text(module_path, source)
    return ""  # pragma: no cover


def _extract_ocaml_signature(
    let_binding: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from an OCaml let binding.

    OCaml function syntax: let name param1 param2 = body
    Returns signature string like "(param1, param2)" or None.
    """
    params: list[str] = []
    found_name = False

    for child in let_binding.children:
        if child.type == "value_name" and not found_name:
            found_name = True
            continue
        if not found_name:  # pragma: no cover - value_name is always first
            continue  # pragma: no cover

        # Stop at = sign (start of function body)
        if child.type == "=":
            break

        # Collect parameter nodes
        if child.type == "parameter":
            # Extract the value_pattern from inside the parameter
            param_text = node_text(child, source).strip()
            if param_text:
                params.append(param_text)
        elif child.type == "parenthesized_pattern":  # pragma: no cover - rare pattern
            # Pattern like (x, y) or (x : int)
            params.append(node_text(child, source))  # pragma: no cover
        elif child.type == "typed_pattern":  # pragma: no cover - rare pattern
            # Pattern like (x : int)
            params.append(node_text(child, source))  # pragma: no cover
        elif child.type == "unit_pattern":  # pragma: no cover - rare pattern
            # Pattern like ()
            params.append("()")  # pragma: no cover
        elif child.type == "wildcard_pattern":  # pragma: no cover - rare pattern
            # Pattern like _
            params.append("_")  # pragma: no cover

    if params:
        return "(" + ", ".join(params) + ")"
    return None  # No params = value, not function


#: Parents of a ``value_definition`` that make it a structure-level binding
#: (top of the file or a ``struct ... end`` body), as opposed to a local
#: ``let ... in`` (parent ``let_expression``).
_OCAML_STRUCTURE_PARENTS = frozenset({"compilation_unit", "structure"})

#: Bodies that make a parameterless binding a function (``let f = fun x -> x``).
_OCAML_FUNCTION_BODIES = frozenset({"fun_expression", "function_expression"})


def _ocaml_let_bindings(value_def: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """Every ``let_binding`` of a ``value_definition`` (``let ... and ...``)."""
    return [c for c in value_def.children if c.type == "let_binding"]


def _ocaml_symbol_node(let_binding: "tree_sitter.Node") -> "tree_sitter.Node":
    """The node a binding's symbol spans and is keyed by.

    The first binding of a definition spans the whole ``value_definition`` (the
    span it always had); a later ``and`` binding spans its own ``let_binding``.
    """
    value_def = let_binding.parent
    if value_def is not None and _ocaml_let_bindings(value_def)[0] == let_binding:
        return value_def
    return let_binding


def _ocaml_module_chain(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Names of the modules enclosing ``node``, outermost first."""
    chain: list[str] = []
    current = node.parent
    while current is not None:
        if current.type == "module_binding":
            name = _get_module_name(current, source)
            if name:
                chain.append(name)
        current = current.parent
    return list(reversed(chain))


def _ocaml_is_function_binding(let_binding: "tree_sitter.Node") -> bool:
    """True when the binding takes parameters or its body is a function."""
    return any(
        c.type == "parameter" or c.type in _OCAML_FUNCTION_BODIES
        for c in let_binding.children
    )


def _ocaml_parameters(
    let_binding: "tree_sitter.Node", source: bytes,
) -> list[dict[str, object]]:
    """``meta["parameters"]`` of a ``let_binding``: one entry per ``parameter``.

    The entry's name is the parameter as written (``x``, ``~l``, ``(a, b)``);
    an optional ``?x`` / ``?(x = 1)`` parameter is a default.
    """
    entries: list[dict[str, object]] = []
    for child in let_binding.children:
        if child.type == "=":
            break
        if child.type == "parameter":
            text = node_text(child, source).strip()
            entries.append(parameter_entry(text, default=text.startswith("?")))
    return entries


def _ocaml_binding_names(
    let_binding: "tree_sitter.Node", source: bytes,
) -> Optional[tuple[str, str]]:
    """``(symbol name, scope chain)`` of a binding, or None when not emitted.

    A structure-level binding is named with its module chain (``A.run``) and
    that is its scope chain. A local binding is emitted only when it binds a
    function: named bare, its chain is the enclosing binding's chain plus
    ``/name``. A binding without a ``value_name`` (``let () = ...``, a pattern,
    an operator) is not emitted, as before.
    """
    value_name = find_child_by_type(let_binding, "value_name")
    value_def = let_binding.parent
    if value_name is None or value_def is None:
        return None
    name = node_text(value_name, source)
    if value_def.parent is None or value_def.parent.type in _OCAML_STRUCTURE_PARENTS:
        qualified = ".".join([*_ocaml_module_chain(value_def, source), name])
        return qualified, qualified
    if not _ocaml_is_function_binding(let_binding):
        return None
    current: Optional["tree_sitter.Node"] = value_def.parent
    while current is not None:
        if current.type == "let_binding":
            outer = _ocaml_binding_names(current, source)
            if outer is not None:
                return name, f"{outer[1]}/{name}"
        current = current.parent
    return name, name  # a local of `let () = ...`: no named binding encloses it


def _extract_symbols_from_tree(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
) -> FileAnalysis:
    """Extract all symbols from a parsed OCaml file.

    Detects:
    - value_definition: every let binding (see the module docstring for scope)
    - type_definition: type declarations
    - module_definition: module declarations
    """
    analysis = FileAnalysis()
    module = ocaml_module_name(file_path)

    def add_symbol(
        node: "tree_sitter.Node",
        name: str,
        kind: str,
        signature: Optional[str] = None,
        cc_node: "Optional[tree_sitter.Node]" = None,
        meta: Optional[dict[str, object]] = None,
        stable_id: Optional[StableId] = None,
        declared: bool = True,
        shape_from: Optional[ShapeSource] = None,
    ) -> None:
        start_line = node.start_point[0] + 1
        end_line = node.end_point[0] + 1
        span = Span(
            start_line=start_line,
            end_line=end_line,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        )
        sym_id = make_symbol_id("ocaml", file_path, start_line, end_line, name, kind)
        sym = Symbol(
            id=sym_id,
            stable_id=stable_id,
            name=name,
            kind=kind,
            language="ocaml",
            path=file_path,
            span=span,
            origin=PASS_ID,
            origin_run_id=run_id,
            signature=signature,
            meta=meta,
            # The declared name (ADR-0064): the file's module, then the chain
            # of modules the name already carries (``Foo.A.run``). A local
            # function is no component of any module and gets none. Not a
            # stable-id input: the id hashes ``name`` and the scope chain.
            qualified_name=(
                f"{module}.{name}" if module is not None and declared else None
            ),
            # INV-loguk: CC only for callables (kind=="function"); type/module
            # subtrees would otherwise aggregate. LOC likewise callable-only.
            cyclomatic_complexity=(
                compute_cyclomatic_complexity(cc_node or node, "ocaml")
                if kind == "function" else None
            ),
            line_span=(end_line - start_line + 1) if kind == "function" else None,
        )
        # Two same-name declarations on one line are two symbols with one
        # location id: the later takes its ``@<column>`` (ADR-0036 Ruling 1),
        # before the edge pass reads an id off a symbol.
        analysis.add_symbol(sym, shape_from=shape_from)
        analysis.symbol_by_name[name] = sym

    for node in iter_tree(tree.root_node):
        if node.type == "value_definition":
            for let_binding in _ocaml_let_bindings(node):
                names = _ocaml_binding_names(let_binding, source)
                if names is None:
                    continue
                name, chain = names
                meta: dict[str, object] = {
                    PARAMETERS_KEY: _ocaml_parameters(let_binding, source),
                }
                add_symbol(
                    _ocaml_symbol_node(let_binding), name, "function",
                    signature=_extract_ocaml_signature(let_binding, source),
                    meta=meta,
                    declared=node.parent is None
                    or node.parent.type in _OCAML_STRUCTURE_PARENTS,
                    stable_id=declared_arity_stable_id(
                        kind="function", lang="ocaml", path=file_path,
                        name=name.rsplit(".", 1)[-1], qualified_name=chain,
                        arity=declared_arity(meta),
                    ),
                    # The binding alone: name, parameters and body. Its
                    # ``value_definition`` also holds the ``and`` bindings.
                    shape_from=let_binding,
                )

        elif node.type == "type_definition":
            # Type definition
            type_binding = find_child_by_type(node, "type_binding")
            if type_binding:
                name = _get_type_name(type_binding, source)
                if name:
                    # INV-fabih: named with the module chain (``A.t``) like a
                    # binding, so the backstop's table formula over the name
                    # tells two modules' ``type t`` apart.
                    add_symbol(node, ".".join([*_ocaml_module_chain(node, source), name]), "type")

        elif node.type == "module_definition":
            # Module definition
            module_binding = find_child_by_type(node, "module_binding")
            if module_binding:
                name = _get_module_name(module_binding, source)
                if name:
                    add_symbol(node, ".".join([*_ocaml_module_chain(node, source), name]), "module")

    return analysis


def _find_enclosing_ocaml_function(
    node: "tree_sitter.Node",
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The emitted binding whose ``let_binding`` contains ``node``.

    Keyed by the binding's declaration POSITION (INV-midag), never its name:
    ``A.run`` and ``B.run`` are both ``run`` in the tree. A local value binding
    has no symbol and is walked past to the function holding it. ``None`` for
    a call in no emitted binding (``let () = ...``, a top-level expression):
    the file is then the caller.
    """
    current = node.parent
    while current:
        if current.type == "let_binding":
            sym = symbol_declared_by(_ocaml_symbol_node(current), decl_index)
            if sym is not None:
                return sym
        current = current.parent
    return None


# ---------------------------------------------------------------------------
# What a name means at a call: OCaml's own scoping, read from the file.
# ---------------------------------------------------------------------------

#: A file's module name is its basename, capitalised (``cI_ACL.ml`` is
#: ``CI_ACL``); a basename that is no module name (``foo-bar.ml``) names no
#: module, and its declarations get no qualified name.
_OCAML_MODULE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_']*\Z")

#: The four ``Stdlib`` printers the analyzer has always left without an edge
#: or a stub when the file does not define the name itself.
_OCAML_UNREPORTED_PRINTERS = frozenset({
    "print_int", "print_string", "print_endline", "print_newline",
})

#: How many aliases / functor applications a module path is followed through.
_OCAML_MODULE_DEPTH = 8


def ocaml_module_name(path: str) -> Optional[str]:
    """The compilation unit a ``.ml`` file is: ``lib/foo_bar.ml`` is
    ``Foo_bar``, or ``None`` when the basename is not a module name."""
    stem = path.rsplit("/", 1)[-1]
    stem = stem[:-3] if stem.endswith(".ml") else stem
    if not _OCAML_MODULE_NAME.match(stem):
        return None
    return stem[0].upper() + stem[1:]


def _module_path_segments(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """``A.B`` of a ``module_path`` as its names: ``["A", "B"]``."""
    return [part for part in "".join(node_text(node, source).split()).split(".") if part]


def _pattern_names(node: "tree_sitter.Node", source: bytes) -> set[str]:
    """The value names a pattern binds (``x``, ``(a, b)``, ``~f``, ``Some s``,
    ``?(d = 1)``): its ``value_pattern`` / ``value_name`` nodes, not a name
    used in an expression inside it (a default) or in a path."""
    names: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in ("value_pattern", "value_name"):
            names.add(node_text(current, source))
        elif current.type != "value_path" and not current.type.endswith("_expression"):
            stack.extend(current.children)
    return names


def _is_rec(value_def: "tree_sitter.Node") -> bool:
    return any(c.type == "rec" for c in value_def.children)


def _after_token(node: "tree_sitter.Node", child: "tree_sitter.Node", token: str) -> bool:
    """Is ``child`` written after ``node``'s own ``token`` child (a binding's
    body after its ``=``, a ``fun``'s after its ``->``)."""
    seen = False
    for c in node.children:
        if c == child:
            return seen
        seen = seen or c.type == token
    return False  # pragma: no cover - ``child`` is always a child of ``node``


def _module_binding_name(binding: "tree_sitter.Node", source: bytes) -> str:
    return _get_module_name(binding, source)


def _module_bindings(item: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The ``module_binding`` nodes of a ``module_definition`` (``module rec
    A = .. and B = ..`` has several)."""
    return [c for c in item.children if c.type == "module_binding"]


def _module_body(binding: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """What a ``module_binding`` binds: the node after its ``=``."""
    seen = False
    for c in binding.children:
        if seen and c.is_named:
            return c
        seen = seen or c.type == "="
    return None


#: What a name means where it is written (``_OcamlScopes.value_meaning``).
#: ``BOUND``: a declaration the analyzer emitted, the callee. ``LOCAL``: a
#: value with no symbol (a parameter, a pattern, a local value, an
#: ``external`` primitive): not a call of a declaration, no edge.
#: ``UNLISTED``: an open whose names the analyzer cannot list (a file of the
#: tree, a library, a functor parameter), met on the way out. ``REPORTED``:
#: nothing in the file decides it; a stub, with ``qualifier`` the module the
#: name is looked up in first, if any.
_BOUND, _LOCAL, _UNLISTED, _REPORTED = "bound", "local", "unlisted", "reported"


class _Meaning(NamedTuple):
    kind: str
    symbol: Optional[Symbol] = None
    qualifier: Optional[str] = None
    #: An unlisted open that is a top-level item of the file (the file's
    #: table carries it as a wildcard).
    top_level: bool = False


def _opened_expression(opened: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The module an ``open`` / ``include`` / ``M.(e)`` names: its first
    module expression (``M``, ``A.B``, ``Make(X)``, ``struct .. end``)."""
    return next((c for c in opened.children if c.type in _OCAML_MODULE_EXPRESSIONS), None)


#: The node types of a module expression an open or an include may name.
_OCAML_MODULE_EXPRESSIONS = frozenset({"module_path", "module_application", "structure"})


#: A module path's meaning (``_OcamlScopes.module_meaning``): a structure of
#: this file, a module of another file or a library, or one the analyzer
#: cannot see into (a functor parameter, a first-class module, a structure
#: whose ``include`` it cannot list).
_STRUCT, _ELSEWHERE, _OPAQUE = "struct", "elsewhere", "opaque"


class _OcamlScopes:
    """OCaml's own rule for a name, applied to one file (the manual's
    chapter on the module system and on expressions; from memory, not
    re-read in this session):

    * a bare value name is the innermost binding around the use: a parameter,
      a ``fun`` / ``match`` pattern, a ``for`` index, a ``let ... in`` (its
      own bindings only after ``in``, or inside them too when ``rec``), then
      the items written EARLIER in each enclosing structure, the last first
      (a later binding of a name shadows an earlier one; a non-``rec``
      binding does not see itself), then the implicit ``Stdlib``;
    * ``open M`` / ``include M`` / ``let open M in`` / ``M.(e)`` bring every
      name of M into scope from there on. M a structure of this file: its
      names are read. Any other M (a file of the tree, a library, a functor
      parameter): its names are not known here, so a name reaching such an
      open is not bound by the analyzer;
    * ``M.f``: M is the innermost module binding of that name (an earlier
      ``module M = ...`` of an enclosing structure, ``let module M = .. in``,
      a functor parameter), followed through aliases (``module P = M``) and
      functor applications (``module N = Make(X)`` has ``Make``'s items),
      else a compilation unit or a library, which the file's import table and
      the shared linkers decide.
    """

    def __init__(self, source: bytes, decl_index: SymbolsAt) -> None:
        self.source = source
        self.decl_index = decl_index

    # -- values ------------------------------------------------------------

    def value_meaning(self, call: "tree_sitter.Node", name: str) -> _Meaning:
        """What the bare ``name`` at ``call`` means.

        The first binding found outward decides, unless an open whose names
        the analyzer cannot list lies between it and the use: that open may
        supply the name, so the call is reported with the open's module as
        the place the name is looked up first (the linkers bind it there or
        nowhere). Nothing in the file: reported bare, and the file's table
        (its top-level opens) decides; an unlisted open that is not a
        top-level item still qualifies it.
        """
        first_open: Optional[_Meaning] = None
        for found in self._outward(call, name):
            if found.kind != _UNLISTED:
                if first_open is not None:
                    return _Meaning(_REPORTED, qualifier=first_open.qualifier)
                return found
            first_open = first_open or found
        if first_open is None or first_open.top_level:
            return _Meaning(_REPORTED)
        return _Meaning(_REPORTED, qualifier=first_open.qualifier)

    def _outward(self, call: "tree_sitter.Node", name: str) -> Iterator[_Meaning]:
        """Every binding of ``name`` and every unlisted open around ``call``,
        innermost first."""
        child, current = call, call.parent
        while current is not None:
            yield from self._scope_bindings(current, child, name)
            child, current = current, current.parent

    def _scope_bindings(
        self, scope: "tree_sitter.Node", child: "tree_sitter.Node", name: str,
    ) -> Iterator[_Meaning]:
        kind = scope.type
        if (kind == "let_binding" and _after_token(scope, child, "=")) or (
            kind == "fun_expression" and _after_token(scope, child, "->")
        ):
            if any(
                c.type == "parameter" and name in _pattern_names(c, self.source)
                for c in scope.children
            ):
                yield _Meaning(_LOCAL)
        elif kind == "match_case":
            if scope.children[0] != child and name in _pattern_names(scope.children[0], self.source):
                yield _Meaning(_LOCAL)
        elif kind == "for_expression":
            index = find_child_by_type(scope, "value_pattern")
            if index is not None and index != child and node_text(index, self.source) == name:
                yield _Meaning(_LOCAL)
        elif kind == "let_expression":
            value_def = find_child_by_type(scope, "value_definition")
            if value_def is not None and (value_def != child or _is_rec(value_def)):
                found = self._definition_meaning(value_def, name)
                if found is not None:
                    yield found
        elif kind == "let_open_expression":
            opened = find_child_by_type(scope, "open_module")
            if opened is not None and opened != child:
                yield from self._opened_bindings(opened, name, top_level=False)
        elif kind == "local_open_expression":
            path = find_child_by_type(scope, "module_path")
            if path is not None and path != child:
                yield from self._opened_bindings(scope, name, top_level=False)
        elif kind in _OCAML_STRUCTURE_PARENTS:
            found = (
                self._definition_meaning(child, name)
                if child.type == "value_definition" and _is_rec(child) else None
            )
            if found is not None:
                yield found
            items = scope.children
            position = next(i for i, c in enumerate(items) if c == child)
            for previous in reversed(items[:position]):
                yield from self._item_bindings(
                    previous, name, top_level=kind == "compilation_unit",
                )

    def _definition_meaning(
        self, value_def: "tree_sitter.Node", name: str,
    ) -> Optional[_Meaning]:
        """The last binding of ``name`` in ``let ... and ...``, if any: the
        symbol of a binding named by its ``value_name``, a value of a
        pattern (``let (a, b) = ..``) or of a binding not emitted."""
        for binding in reversed(_ocaml_let_bindings(value_def)):
            head = binding.children[0]
            if head.type == "value_name":
                if node_text(head, self.source) == name:
                    sym = symbol_declared_by(_ocaml_symbol_node(binding), self.decl_index)
                    return _Meaning(_BOUND, sym) if sym is not None else _Meaning(_LOCAL)
            elif name in _pattern_names(head, self.source):
                return _Meaning(_LOCAL)
        return None

    def _item_bindings(
        self, item: "tree_sitter.Node", name: str, top_level: bool,
    ) -> Iterator[_Meaning]:
        if item.type == "value_definition":
            found = self._definition_meaning(item, name)
            if found is not None:
                yield found
        elif item.type == "external":
            declared = find_child_by_type(item, "value_name")
            if declared is not None and node_text(declared, self.source) == name:
                yield _Meaning(_LOCAL)
        elif item.type in ("open_module", "include_module"):
            yield from self._opened_bindings(item, name, top_level=top_level)

    def _opened_bindings(
        self, opened: "tree_sitter.Node", name: str, top_level: bool,
    ) -> Iterator[_Meaning]:
        """An open around the use (``open M``, ``include M``, ``let open M
        in``, ``M.(e)``). M a structure of this file: its own binding of the
        name, if it has one. Any other M: an unlisted open."""
        expression = _opened_expression(opened)
        if expression is None:  # pragma: no cover - an open always names a module
            return
        # The module the name is looked up in first, as a path: the functor
        # of an application (``include Set.Make(X)``: ``Set.Make``).
        owner = (
            find_child_by_type(expression, "module_path")
            if expression.type == "module_application" else expression
        )
        written = (
            "".join(node_text(owner, self.source).split())
            if owner is not None and owner.type == "module_path" else None
        )
        meaning, structure = self.expression_meaning(opened, expression)
        if meaning == _STRUCT and structure is not None:
            found = self._member(structure, name, 0)
            if found is not None:
                yield found if found.kind != _UNLISTED else _Meaning(_UNLISTED, qualifier=written)
            return
        yield _Meaning(_UNLISTED, qualifier=written, top_level=top_level)

    def member_meaning(
        self, structure: "tree_sitter.Node", name: str, qualifier: str,
    ) -> _Meaning:
        """``name`` as a component of the structure ``structure`` (``M.f``
        with ``M`` a structure of this file); reported with ``qualifier``
        when it binds no such name, or an ``include`` the analyzer cannot
        list might supply it."""
        found = self._member(structure, name, 0)
        if found is None or found.kind == _UNLISTED:
            return _Meaning(_REPORTED, qualifier=qualifier)
        return found

    def _member(
        self, structure: "tree_sitter.Node", name: str, depth: int,
    ) -> Optional[_Meaning]:
        """The last item of ``structure`` that binds ``name``: a binding, an
        ``external``, or an ``include`` of a structure of this file (its
        items are copied in) that binds it. ``None`` when none does;
        ``UNLISTED`` when an ``include`` the analyzer cannot list comes
        after the last item that does."""
        for item in reversed(structure.children):
            if item.type in ("value_definition", "external"):
                for found in self._item_bindings(item, name, top_level=False):
                    return found
            elif item.type == "include_module":
                meaning, included = self.expression_meaning(item, _opened_expression(item))
                if meaning != _STRUCT or included is None or depth >= _OCAML_MODULE_DEPTH:
                    return _Meaning(_UNLISTED)
                inner = self._member(included, name, depth + 1)
                if inner is not None:
                    return inner
        return None

    # -- modules -----------------------------------------------------------

    def module_meaning(
        self, at: "tree_sitter.Node", segments: list[str], depth: int = 0,
    ) -> tuple[str, Optional["tree_sitter.Node"]]:
        """The module ``A.B`` written at ``at`` means: ``(_STRUCT, structure)``
        of this file, ``(_ELSEWHERE, None)`` (not declared here: a file of
        the tree or a library) or ``(_OPAQUE, None)``."""
        if depth > _OCAML_MODULE_DEPTH:
            return _OPAQUE, None
        binding = self._module_binding(at, segments[0])
        if binding is None:
            return _ELSEWHERE, None
        if binding.type == "module_parameter":
            return _OPAQUE, None
        return self._descend(binding, segments[1:], depth)

    def _descend(
        self, binding: "tree_sitter.Node", rest: list[str], depth: int,
    ) -> tuple[str, Optional["tree_sitter.Node"]]:
        meaning, body = self.expression_meaning(binding, _module_body(binding), depth)
        if meaning != _STRUCT or body is None or not rest:
            return meaning, body
        for item in reversed(body.children):
            if item.type == "module_definition":
                for inner in _module_bindings(item):
                    if _module_binding_name(inner, self.source) == rest[0]:
                        return self._descend(inner, rest[1:], depth + 1)
        return _OPAQUE, None

    def expression_meaning(
        self, at: "tree_sitter.Node", expression: Optional["tree_sitter.Node"],
        depth: int = 0,
    ) -> tuple[str, Optional["tree_sitter.Node"]]:
        """What a module expression written at ``at`` is: a structure
        (``struct .. end``), a path (an alias, resolved where it is
        written), a functor application (``Make(X)`` has the items of
        ``Make``'s body), or something the analyzer cannot see into."""
        if expression is None or depth > _OCAML_MODULE_DEPTH:
            return _OPAQUE, None
        if expression.type == "structure":
            return _STRUCT, expression
        if expression.type == "module_path":
            return self.module_meaning(
                at, _module_path_segments(expression, self.source), depth + 1,
            )
        if expression.type == "module_application":
            functor = find_child_by_type(expression, "module_path")
            applied, structure = (
                self.module_meaning(at, _module_path_segments(functor, self.source), depth + 1)
                if functor is not None else (_OPAQUE, None)
            )
            return (_STRUCT, structure) if applied == _STRUCT else (_OPAQUE, None)
        return _OPAQUE, None

    def _module_binding(
        self, at: "tree_sitter.Node", name: str,
    ) -> Optional["tree_sitter.Node"]:
        """The innermost module binding of ``name`` around ``at``: a
        ``module_binding`` (an earlier item of an enclosing structure, a
        ``let module``), a ``module_parameter`` of an enclosing functor, or
        ``None`` when the file binds no such module there."""
        child, current = at, at.parent
        while current is not None:
            kind = current.type
            if kind == "let_module_expression":
                defined = find_child_by_type(current, "module_definition")
                if defined is not None and defined != child:
                    for binding in _module_bindings(defined):
                        if _module_binding_name(binding, self.source) == name:
                            return binding
            elif kind == "module_binding":
                for c in current.children:
                    if c.type == "module_parameter" and c != child and any(
                        p.type == "module_name" and node_text(p, self.source) == name
                        for p in c.children
                    ):
                        return c
            elif kind in _OCAML_STRUCTURE_PARENTS:
                items = current.children
                index = next(i for i, c in enumerate(items) if c == child)
                for previous in reversed(items[:index]):
                    if previous.type == "module_definition":
                        for binding in _module_bindings(previous):
                            if _module_binding_name(binding, self.source) == name:
                                return binding
            child, current = current, current.parent
        return None


def _module_index(paths: Iterable[str]) -> dict[str, list[str]]:
    """Module name -> the files of the run that are that compilation unit."""
    index: dict[str, list[str]] = {}
    for path in paths:
        name = ocaml_module_name(path)
        if name is not None:
            index.setdefault(name, []).append(path)
    return index


def _file_import_scope(
    tree: "tree_sitter.Tree", source: bytes, file_path: str,
    modules: dict[str, list[str]], declared_modules: dict[str, set[str]],
) -> tuple[ImportScope, Counter[str]]:
    """The file's import table (ADR-0064): which file of the tree each module
    name it writes stands for, and the files its top-level ``open`` /
    ``include`` bring in wholesale. A table of FILES: an OCaml compilation
    unit is a file, ``foo.ml`` the module ``Foo``.

    Left out, and counted by reason (the second value): a name of no file of
    the tree (a library: ``Lwt``, ``List``); a name two files of the tree
    share, unless exactly one of them is in the caller's own directory (two
    ``frame.ml`` in two dune libraries: a file beside one of them means that
    one; a file beside neither cannot tell, since which one its build sees
    is the build's, not the language's); a name the file binds itself anywhere
    (a ``module M = ..``, a functor parameter: a table per file has no
    scopes); the file's own name; an ``open`` / ``include`` that is not a
    top-level item (a local open, one inside a submodule) or names a path
    of several segments.

    A top-level ``open`` / ``include`` of a file of the tree brings that
    file's own modules into scope, and they shadow a compilation unit of the
    same name (``open Datakit_client`` makes ``Path`` its ``Path``, not
    ``path.ml``): a module name a file so opened declares at its top level
    (``declared_modules``) is left out too, and so is every name a library's
    open might supply that no file of the tree shows (not known here).
    """
    scope = ImportScope(module_kind=MODULES_ARE_FILES)
    left_out: Counter[str] = Counter()
    own = ocaml_module_name(file_path)
    binders: Counter[str] = Counter()
    heads: set[str] = set()
    for node in iter_tree(tree.root_node):
        if node.type == "module_binding":
            binders[_module_binding_name(node, source)] += 1
        elif node.type == "module_parameter":
            parameter = find_child_by_type(node, "module_name")
            if parameter is not None:
                binders[node_text(parameter, source)] += 1
        elif node.type == "module_path" and (
            node.parent is None or node.parent.type != "module_path"
        ):
            heads.add(_module_path_segments(node, source)[0])

    def tree_file(name: str, bound_here: bool) -> Optional[str]:
        files = modules.get(name, [])
        if name == own:
            left_out["the file's own module"] += 1
        elif bound_here:
            left_out["a module the file binds itself"] += 1
        elif not files:
            left_out["no file of the tree (a library)"] += 1
        elif len(files) > 1:
            # Several files are that compilation unit. The one beside the
            # caller is the one a build of the caller's directory sees first
            # (a dune library's or executable's own modules come before
            # those of another library).
            beside = [f for f in files if os.path.dirname(f) == os.path.dirname(file_path)]
            if len(beside) == 1:
                return beside[0]
            left_out["two files of the tree"] += 1
        else:
            return files[0]
        return None

    # A top-level alias or open names its module where it is written
    # (``module Path = Path`` re-exports the file ``path.ml``).
    scopes = _OcamlScopes(source, {})

    def written_file(at: "tree_sitter.Node", path: Optional["tree_sitter.Node"]) -> Optional[str]:
        target = _module_path_segments(path, source) if path is not None else []
        if len(target) != 1:
            left_out["an alias or open of no single module name"] += 1
            return None
        meaning = scopes.module_meaning(at, target)[0]
        return tree_file(target[0], meaning != _ELSEWHERE)

    aliases: dict[str, str] = {}
    for item in tree.root_node.children:
        if item.type == "module_definition":
            for binding in _module_bindings(item):
                alias, body = _module_binding_name(binding, source), _module_body(binding)
                if body is None or body.type != "module_path" or binders[alias] != 1:
                    continue
                file = written_file(binding, body)
                if file is not None:
                    aliases[alias] = file
        elif item.type in ("open_module", "include_module"):
            file = written_file(item, find_child_by_type(item, "module_path"))
            if file is not None:
                scope.add_open_wildcard(file)
    opened = set().union(*(declared_modules.get(f, set()) for f in scope.wildcard_modules))
    for alias, file in aliases.items():
        scope.add_namespace(file, alias)
    for head in sorted(heads):
        if head in opened:
            left_out["a module a file the file opens declares"] += 1
        elif scope.namespace(head) is None:
            file = tree_file(head, head in binders)
            if file is not None:
                scope.add_namespace(file, head)
    for node in iter_tree(tree.root_node):
        if node.type in ("open_module", "include_module", "local_open_expression") and (
            node.parent is None or node.parent.type != "compilation_unit"
        ):
            left_out["an open that is not a top-level item"] += 1
    return scope, left_out


def _extract_edges_from_tree(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    file_symbols: list[Symbol],
    run_id: str,
) -> list[Edge]:
    """Extract call and import edges from a parsed OCaml file.

    Detects:
    - open_module: Import statements
    - application_expression: Function application (calls)

    A call is bound here only where OCaml's scoping makes a declaration of
    THIS file the callee (``_OcamlScopes``): a bare name to the binding in
    scope (``lexical_scope``), ``M.f`` with ``M`` a structure of the file to
    its component (``qualified``). A name bound to a value that is no
    declaration (a parameter, a pattern) is not a call of one: no edge. Every
    other call is reported (``make_unresolved_edge``) with the qualifier as
    written, and the file's import table lets the shared linkers decide.
    """
    edges: list[Edge] = []
    file_id = make_file_id("ocaml", file_path)
    decl_index = symbols_at([s for s in file_symbols if s.kind == "function"])
    file_symbol = next((s for s in file_symbols if s.kind == "file"), None)
    scopes = _OcamlScopes(source, decl_index)

    for node in iter_tree(tree.root_node):
        if node.type == "open_module":
            # Open statement (import)
            module_path = _get_open_module_path(node, source)
            if module_path:
                module_id = f"ocaml:{module_path}:0-0:module:module"
                edge = Edge.create(
                    src=file_id,
                    dst=module_id,
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="open",
                )
                edges.append(edge)

        elif node.type == "application_expression":
            head = node.children[0] if node.children else None
            if head is None or head.type != "value_path":
                continue
            value_name = find_child_by_type(head, "value_name")
            if value_name is None:
                continue
            callee_name = node_text(value_name, source)
            caller = _find_enclosing_ocaml_function(node, decl_index) or file_symbol
            if caller is None:  # pragma: no cover - Pass 2 always has the file symbol
                continue
            path = find_child_by_type(head, "module_path")
            if path is None:
                found = scopes.value_meaning(node, callee_name)
                mark = resolved_by.LEXICAL_SCOPE
            else:
                found = _Meaning(_REPORTED, qualifier="".join(node_text(path, source).split()))
                written, structure = scopes.module_meaning(
                    node, _module_path_segments(path, source),
                )
                if written == _STRUCT and structure is not None:
                    found = scopes.member_meaning(structure, callee_name, found.qualifier or "")
                mark = resolved_by.QUALIFIED
            line = node.start_point[0] + 1
            if found.kind == _BOUND and found.symbol is not None:
                edges.append(Edge.create(
                    src=caller.id,
                    dst=found.symbol.id,
                    edge_type="calls",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="ast_call",
                    resolution_score=1.0,
                    meta={"call_construct": "application"},
                    resolved_by=mark,
                ))
            elif found.kind == _REPORTED and not (
                found.qualifier is None and callee_name in _OCAML_UNREPORTED_PRINTERS
            ):
                edges.append(make_unresolved_edge(
                    "ocaml", caller.id, callee_name, line, PASS_ID, run_id,
                    module_hint=found.qualifier or "external",
                    qualifier=found.qualifier,
                    call_construct="application",
                ))

    return edges


class OcamlAnalyzer(TreeSitterAnalyzer):
    """OCaml language analyzer using tree-sitter-ocaml.

    Overrides _create_parser() because tree-sitter-ocaml uses language_ocaml()
    instead of the standard language() entry point.
    """

    lang = "ocaml"
    file_patterns: ClassVar[list[str]] = ["*.ml"]
    grammar_module = "tree_sitter_ocaml"
    create_file_symbols = True
    #: Pass 1 keeps nothing between files, and Pass 2 of a file only adds
    #: its import table: both passes may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    pass2_file_tables: ClassVar[tuple[str, ...]] = ("_import_scopes",)

    def _create_parser(self) -> "tree_sitter.Parser":
        """Create parser using OCaml's non-standard language_ocaml() entry point."""
        import tree_sitter
        import tree_sitter_ocaml

        lang = tree_sitter.Language(tree_sitter_ocaml.language_ocaml())
        return tree_sitter.Parser(lang)

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract OCaml symbols from a single file."""
        return _extract_symbols_from_tree(tree, source, rel_path, run.execution_id)

    def analyze(
        self, repo_root: Path, max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """The base two passes, with every file's import table handed over.

        The run's compilation units are known before Pass 2 (``foo.ml`` is
        ``Foo``), so that each file's table can say which file a module name
        it writes stands for (``_file_import_scope``).
        """
        paths = [
            str(p.relative_to(repo_root)) for p in self._find_source_files(repo_root)
        ][:max_files]
        self._modules = _module_index(paths)
        self._declared_modules: dict[str, set[str]] = {}
        self._import_scopes: dict[str, ImportScope] = {}
        result = super().analyze(repo_root, max_files)
        result.import_scopes = self._import_scopes
        return result

    def register_symbol(self, symbol: Symbol, global_symbols: dict[str, Symbol]) -> None:
        """The base registry, and the modules each file declares at its top
        level, which a file that opens it sees (``_file_import_scope``)."""
        super().register_symbol(symbol, global_symbols)
        if symbol.kind == "module" and "." not in symbol.name:
            self._declared_modules.setdefault(symbol.path, set()).add(symbol.name)

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and import edges from an OCaml file, and its table."""
        self._import_scopes[rel_path] = _file_import_scope(
            tree, source, rel_path, self._modules, self._declared_modules,
        )[0]
        return _extract_edges_from_tree(
            tree, source, rel_path, self.file_symbols(local_symbols), run.execution_id,
        )


_analyzer = OcamlAnalyzer()


def is_ocaml_tree_sitter_available() -> bool:
    """Check if tree-sitter with OCaml grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("ocaml")
def analyze_ocaml(repo_root: Path) -> AnalysisResult:
    """Analyze OCaml files in a repository.

    Returns an AnalysisResult with symbols, edges, and provenance.
    If tree-sitter-ocaml is not available, returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
