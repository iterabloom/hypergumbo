# SPDX-License-Identifier: AGPL-3.0-or-later
"""V language analyzer using tree-sitter.

This module provides static analysis for V source code, extracting symbols
(functions, structs, enums, interfaces) and edges (imports, calls).

V is a statically typed compiled programming language designed to be simple,
fast, and safe. It aims to be a pragmatic alternative to C with modern features.

Implementation approach:
- Uses TreeSitterAnalyzer base class for two-pass orchestration
- Uses tree-sitter-language-pack for V grammar
- Handles V-specific constructs: pub visibility (meta ``is_public``), structs
  (kind ``struct``), unions (kind ``union``), enums and interfaces; ``module``
  declarations are not handled

Identity (WI-tusad): a plain function mints ``compute_stable_id``. A method
``fn (b B) run(x int)`` has no name of its own beyond ``run``, and its first
parameter list is the RECEIVER, which ``compute_stable_id`` reads as the
parameters; so ``fn (a A) run()`` and ``fn (b B) run(x int)`` tied and the
per-file split numbered them. A method now hashes its receiver type as scope
(``B/run``) and its declared parameters (``meta["parameters"]``, written for
every function, receiver excluded) through
``overload_arity.node_declared_arity_stable_id``: the stable_id scheme bump.
A struct, union, enum or interface named by ONE capital letter (``struct A {}``)
is recovered from the ``ERROR`` the grammar makes of it
(``_recover_single_letter_type``); it emitted nothing before (a union, until
stable-id scheme v19).
A method's ``signature`` shows its receiver TYPE and declared parameters
(``fn (B) (x) int``); it listed the receiver variable among the parameters
(``fn(b, x) int``), so renaming that variable changed it.

Key constructs extracted:
- function_declaration: fn name(params) return_type { body } (kind
  ``function``), or fn (r T) name(params) ... with a receiver (kind ``method``)
- struct_declaration: struct Name { fields } (kind ``struct``), or
  union Name { fields } (kind ``union``)
- enum_declaration: enum Name { variants }
- interface_declaration: interface Name { methods }
- import_declaration: import module
- call_expression: func(args), and selector calls recv.method(args)

Kinds and identity (WI-lilab, stable-id scheme v19): a struct is kind
``struct`` and a union kind ``union``, the registered kinds (ADR-0027) for
these constructs (Go, Rust, C, Zig and Odin report ``struct``; Zig, F# and
Odin report ``union``); both were
``class`` before v19, and the stable id hashed ``struct`` for both. Every
stable id hashes the Symbol's kind: a function or method hashed the role
word ``fn``, a union ``struct``; a struct's stable id did not move (its node
id did). A function declared with a receiver (``fn (p Point) norm()``) is
kind ``method``, as the Go analyzer reports one (:func:`_function_kind`); it
was ``function`` before v19. It is NAMED ``Point.norm``, as Go names one
(:func:`_display_name`); the stable id hashes the bare ``norm`` and the
receiver-scoped ``Point/norm`` beside it, so the rename moved node ids only.

Calls: ``f(x)`` goes through the shared lookup (``NameResolver.lookup``,
ADR-0064): one declaration of ``f`` in the run binds it (``resolved_by``
``name``); several bind only the one in the caller's own file
(``same_file``), else the call is a refused tie, an unresolved edge, as a
name nothing declares is. ``x.m(...)`` on an imported
module (``os.getenv``) is an unresolved call of that module; on a variable
whose struct type the caller writes (the receiver, a typed parameter,
``x := T{...}``) it binds ``T.m`` (``resolved_by="receiver_type"``), and is an
unresolved method call otherwise (:func:`_selector_call_edge`). The grammar
does not parse a generic receiver (``fn (s Stack[T]) push``) or a generic
function in ``[T]`` syntax (``fn id[T](x T) T``): it turns the declaration
and everything after it in the file into one ``ERROR``, so those
declarations emit no symbols.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import Edge, NodeId, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    make_unresolved_edge,
    SymbolsAt,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, nested_qualified_name, node_declared_arity_stable_id,
    parameter_entry,
)

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("v")


def find_v_files(root: Path) -> Iterator[Path]:
    """Find all V files in the given directory.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(root)



def _get_identifier(node: "tree_sitter.Node") -> Optional[str]:
    """Get the identifier name from a node's children."""
    for child in node.children:
        if child.type == "identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _get_type_identifier(node: "tree_sitter.Node") -> Optional[str]:
    """Get the type identifier from a node's children."""
    for child in node.children:
        if child.type == "type_identifier":
            return _get_node_text(child)
    return None  # pragma: no cover


def _is_public(node: "tree_sitter.Node") -> bool:
    """Check if a declaration is public (has 'pub' keyword)."""
    for child in node.children:
        if child.type == "pub":
            return True
    return False


def _extract_function_params(params: Optional["tree_sitter.Node"]) -> list[str]:
    """The parameter names of a declared parameter list (never the receiver's:
    a method's signature read ``fn(b, x)``, so renaming the receiver variable
    rewrote it)."""
    names: list[str] = []
    for param_child in params.children if params is not None else ():
        if param_child.type == "parameter_declaration":
            for param_part in param_child.children:
                if param_part.type == "identifier":
                    names.append(_get_node_text(param_part))
                    break
    return names


def _receiver_and_parameter_lists(
    node: "tree_sitter.Node",
) -> tuple[Optional["tree_sitter.Node"], Optional["tree_sitter.Node"]]:
    """``(receiver list, parameter list)`` of a function declaration.

    A method ``fn (b B) run(x int)`` has two ``parameter_list`` children, the
    receiver's before the name; a plain function has one, after it.
    """
    receiver: Optional["tree_sitter.Node"] = None
    params: Optional["tree_sitter.Node"] = None
    seen_name = False
    for child in node.children:
        if child.type == "identifier":
            seen_name = True
        elif child.type == "parameter_list":
            if seen_name:
                params = child
            else:
                receiver = child
    return receiver, params


def _function_kind(node: "tree_sitter.Node") -> str:
    """``method`` for a function declared with a receiver, else ``function``.

    The Go analyzer reports a function with a receiver as ``method``; V's
    ``fn (p Point) norm()`` is the same construct. A call edge starts on the
    symbol itself (:func:`_find_enclosing_function` finds it by position), so
    the two cannot disagree.
    """
    receiver, _ = _receiver_and_parameter_lists(node)
    return "function" if receiver is None else "method"


def _receiver_type(receiver: "tree_sitter.Node") -> str:
    """The receiver's type name (``B`` for ``(b B)``, ``(mut b &B)``)."""
    for decl in receiver.children:
        if decl.type == "parameter_declaration":
            for part in decl.children:
                if part.type not in ("identifier", "mutable_identifier"):
                    return _get_node_text(part).lstrip("&").strip()
    return ""  # pragma: no cover - a receiver always declares a type


def _parameter_entries(params: Optional["tree_sitter.Node"]) -> list[dict[str, object]]:
    """``meta["parameters"]`` for a V parameter list: typed, ``mut`` kept in the
    type (it changes how the argument is passed), ``...T`` variadic."""
    entries: list[dict[str, object]] = []
    if params is None:
        return entries  # pragma: no cover - the grammar always has a list
    for decl in params.children:
        if decl.type != "parameter_declaration":
            continue
        name, type_, mutable = "", "", False
        for part in decl.children:
            if part.type == "identifier":
                name = _get_node_text(part)
            elif part.type == "mutable_identifier":
                mutable = True
                name = _get_node_text(part).split()[-1]
            else:
                type_ = _get_node_text(part)
        variadic = type_.startswith("...")
        entries.append(parameter_entry(
            name, ("mut " if mutable else "") + type_.removeprefix("..."),
            variadic=variadic,
        ))
    return entries


def _extract_return_type(node: "tree_sitter.Node") -> Optional[str]:
    """Extract return type from a function declaration."""
    saw_params = False
    for child in node.children:
        if child.type == "parameter_list":
            saw_params = True
        elif saw_params and child.type in ("builtin_type", "type_identifier", "pointer_type"):
            return _get_node_text(child).strip()
        elif child.type == "block":
            break  # Stop at function body
    return None


#: Declaration keywords whose single-letter name the grammar misreads. Each
#: keyword is the emitted kind, which the node id's kind slot (ADR-0036 Ruling 2)
#: and the stable id both carry, as in the regular branches below.
_V_TYPE_KEYWORDS: frozenset[str] = frozenset({"struct", "union", "enum", "interface"})


def _recover_single_letter_type(
    node: "tree_sitter.Node",
) -> Optional[tuple[str, str, "tree_sitter.Node", bool]]:
    """``(keyword, name, body, is_public)`` of a type declaration the grammar
    could not parse because its name is ONE capital letter, else None.

    tree-sitter-v lexes a lone capital (``A``) as a ``type_placeholder`` (the
    ``T`` of a generic), so ``struct A {}`` / ``enum E {...}`` / ``interface
    I {...}`` became an ``ERROR`` holding the keyword, followed by a
    ``type_initializer`` (``A {}`` read as a struct literal) or a ``block``,
    and no symbol was emitted (the gate fixture's ``struct A {}`` among them).
    ``node`` is the ``ERROR``; ``body`` is the sibling ending the declaration.
    """
    kids = node.children
    keyword = next((c for c in kids if c.type in _V_TYPE_KEYWORDS), None)
    if keyword is None:
        return None
    body = node.next_sibling
    if kids[-1].type == "type_placeholder":
        placeholder = kids[-1]
        if body is None or body.type != "block":
            return None
    elif (
        body is not None and body.type == "type_initializer"
        and body.named_children and body.named_children[0].type == "type_placeholder"
    ):
        placeholder = body.named_children[0]
    else:
        return None
    return (
        keyword.type, _get_node_text(placeholder), body,
        any(c.type == "pub" for c in kids),
    )


def _body_member_lines(body: "tree_sitter.Node") -> int:
    """Members of a recovered declaration's body, one per non-empty line (the
    grammar garbles the members themselves: ``y string`` reads as two names).
    A ``type_initializer`` body (``A {...}``) is read from its braces on."""
    if body.type == "type_initializer":
        body = body.named_children[-1]
    return sum(
        1 for line in _get_node_text(body).splitlines()
        if line.strip() not in ("", "{", "}", "{}")
    )


def _count_struct_fields(node: "tree_sitter.Node") -> int:
    """Count fields in a struct declaration."""
    for child in node.children:
        if child.type == "struct_field_declaration_list":
            count = 0
            for field_child in child.children:
                if field_child.type == "struct_field_declaration":
                    count += 1
            return count
    return 0  # pragma: no cover


def _count_enum_variants(node: "tree_sitter.Node") -> int:
    """Count variants in an enum declaration."""
    for child in node.children:
        if child.type == "enum_member_declaration_list":
            count = 0
            for member_child in child.children:
                if member_child.type == "enum_member":
                    count += 1
            return count
    return 0  # pragma: no cover


def _display_name(node: "tree_sitter.Node", name: str) -> str:
    """``Symbol.name`` of a function declaration: ``Point.norm`` for a method.

    The Go analyzer names a method ``<receiver type>.<name>``
    (``Point.norm``); V's ``fn (p Point) norm()`` is the same construct and is
    named the same way, so the containment linker roots it at its struct
    (the name's prefix) and a bare ``norm()`` cannot bind it by name. The
    STABLE id keeps hashing the bare ``name`` beside the receiver-scoped
    ``Point/norm``, as Go's does, so no stable id moved with the rename.
    The symbol and the caller id of a call edge
    (:func:`_find_enclosing_function`) both read this, so they cannot
    disagree.
    """
    receiver, _ = _receiver_and_parameter_lists(node)
    return name if receiver is None else f"{_receiver_type(receiver)}.{name}"


def _enclosing_function_node(
    node: "tree_sitter.Node",
) -> Optional["tree_sitter.Node"]:
    """The named function declaration *node* is written in, or None."""
    current = node.parent
    while current is not None:
        if current.type == "function_declaration" and _get_identifier(current):
            return current
        current = current.parent
    return None  # pragma: no cover


def _find_enclosing_function(
    node: "tree_sitter.Node", functions_at: SymbolsAt,
) -> Optional[NodeId]:
    """The id of the enclosing function: the symbol its declaration node
    declares, found by POSITION (two functions of one name on one line are
    two symbols, ``@<column>`` on the later)."""
    current = _enclosing_function_node(node)
    if current is None:
        return None  # pragma: no cover
    sym = symbol_declared_by(current, functions_at)
    return sym.id if sym is not None else None


def _declared_type_name(type_node: "tree_sitter.Node") -> Optional[str]:
    """``Point`` for a type written ``Point`` or ``&Point``, else None."""
    if type_node.type == "pointer_type":
        type_node = next(
            (c for c in type_node.named_children if c.type == "type_identifier"),
            type_node,
        )
    return _get_node_text(type_node) if type_node.type == "type_identifier" else None


def _bound_name(target: "tree_sitter.Node") -> Optional[str]:
    """The variable a ``:=`` target or parameter binds (``p``, ``mut p``)."""
    if target.type == "identifier":
        return _get_node_text(target)
    if target.type in ("mutable_identifier", "mutable_expression"):
        inner = next((c for c in target.children if c.type == "identifier"), None)
        return _get_node_text(inner) if inner is not None else None
    return None


def _written_receiver_type(
    function: "tree_sitter.Node", variable: str, before_line: int,
) -> Optional[str]:
    """The struct type the caller WRITES for *variable*, or None.

    Three spellings, each the language's own evidence of the type: the
    method's receiver (``fn (p Point)``), a typed parameter (``q &Point``),
    and ``p := Point{...}`` (or ``&Point{...}``, ``mut p := ...``) in the
    enclosing function at or above the call. V forbids shadowing, so two
    ``:=`` of one name sit in disjoint blocks (``if`` / ``else``); when they
    write different types none is taken. Anything else (a field, a call's
    result) is not read: the call then stays unresolved rather than guessing
    among methods of one name.
    """
    for plist in _receiver_and_parameter_lists(function):
        for decl in plist.children if plist is not None else ():
            if decl.type != "parameter_declaration" or not decl.named_children:
                continue
            if _bound_name(decl.named_children[0]) == variable:
                return _declared_type_name(decl.named_children[-1])
    written: set[Optional[str]] = set()
    stack = [function]
    while stack:
        current = stack.pop()
        stack.extend(current.children)
        if current.type != "short_var_declaration" or current.start_point[0] > before_line:
            continue
        sides = [c for c in current.children if c.type == "expression_list"]
        if len(sides) != 2 or len(sides[0].named_children) != 1:
            continue
        if _bound_name(sides[0].named_children[0]) != variable:
            continue
        values = sides[1].named_children
        written.add(
            _declared_type_name(values[0].named_children[0])
            if len(values) == 1 and values[0].type == "type_initializer" else None
        )
    return written.pop() if len(written) == 1 else None


#: V's interop namespaces: ``C.printf()`` calls the C function, a module no
#: import line names.
_V_INTEROP_MODULES: frozenset[str] = frozenset({"C", "JS"})


def _imported_modules(root: "tree_sitter.Node") -> dict[str, str]:
    """Name a file calls a module by -> the module: ``os`` -> ``os``,
    ``http`` -> ``net.http``, and an alias (``import encoding.json as j``)
    -> ``encoding.json``."""
    modules = {name: name for name in _V_INTEROP_MODULES}
    for decl in root.children:
        if decl.type != "import_declaration":
            continue
        path = next((c for c in decl.children if c.type == "import_path"), None)
        if path is None:
            continue  # pragma: no cover - the grammar always gives a path
        alias = next((c for c in decl.children if c.type == "import_alias"), None)
        alias_name = (
            next((c for c in alias.children if c.type == "module_identifier"), None)
            if alias is not None else None
        )
        full = _get_node_text(path)
        modules[
            _get_node_text(alias_name) if alias_name is not None else full.rsplit(".", 1)[-1]
        ] = full
    return modules


def _selector_call_edge(
    call: "tree_sitter.Node", selector: "tree_sitter.Node", caller_id: NodeId,
    symbols: tuple[dict[str, Symbol], dict[str, Symbol]],
    modules: dict[str, str], run: "AnalysisRun",
) -> Edge:
    """The ``calls`` edge of ``x.m(...)``.

    On an imported module (``os.getenv``): an unresolved call of that module.
    On a variable whose struct type the caller writes
    (:func:`_written_receiver_type`): the method ``T.m`` when the run
    declares it, bound on that evidence (``resolved_by="receiver_type"``, the
    one mark of a typed bind: the ``resolution_quality`` spellings are folded
    into it, audit 0030); *symbols* is
    (this file's, the run's), so the caller's own file's ``T.m`` comes first.
    Otherwise an
    unresolved METHOD call: the method is not chosen by its name among the
    methods of every type.
    """
    member = selector.named_children[-1]
    method = _get_node_text(member)
    target = selector.named_children[0]
    line = call.start_point[0] + 1
    variable = _get_node_text(target) if target.type == "identifier" else None
    if variable is not None and variable in modules:
        return make_unresolved_edge(
            "v", caller_id, method, line, PASS_ID, run.execution_id,
            module_hint=modules[variable], call_construct="function",
        )
    function = _enclosing_function_node(call)
    written = (
        _written_receiver_type(function, variable, call.start_point[0])
        if variable is not None and function is not None else None
    )
    key = f"{written}.{method}"
    callee = (symbols[0].get(key) or symbols[1].get(key)) if written else None
    if callee is not None:
        return Edge.create(
            src=caller_id,
            dst=callee.id,
            edge_type="calls",
            line=line,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="ast_call",
            evidence_lang="v",
            meta={"call_construct": "method"},
            resolved_by=resolved_by.RECEIVER_TYPE,
        )
    return make_unresolved_edge(
        "v", caller_id, method, line, PASS_ID, run.execution_id,
        call_construct="method",
    )


class VAnalyzer(TreeSitterAnalyzer):
    """Analyzer for V source files using TreeSitterAnalyzer base class."""

    lang = "v"
    file_patterns: ClassVar[list[str]] = ["*.v"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "v"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract function, struct, enum, and interface symbols from a V file."""
        analysis = FileAnalysis()
        rel_parts = Path(rel_path).parts
        repo_root = file_path
        for _ in rel_parts:
            repo_root = repo_root.parent

        # WI-bokab (v7): file-identity anchor for this file's symbols. ``rel_path`` is
        # the repo-relative path threaded from the base extract loop; folded into
        # compute_stable_id's containing slot so same-(kind, name, qualified_name)
        # symbols in different files hash distinctly. Computed once and reused.
        file_stable_id = self._file_anchor(rel_path)

        self._extract_symbols_recursive(
            tree.root_node, file_path, repo_root, rel_path, run, analysis,
            file_stable_id,
        )
        return analysis

    def _extract_symbols_recursive(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        rel_path: str, run: "AnalysisRun", analysis: FileAnalysis,
        file_stable_id: str,
    ) -> None:
        """Extract symbols from a syntax tree node recursively."""
        if node.type == "function_declaration":
            name = _get_identifier(node)
            if name:
                return_type = _extract_return_type(node)
                is_pub = _is_public(node)
                receiver, param_list = _receiver_and_parameter_lists(node)
                params = _extract_function_params(param_list)
                kind = _function_kind(node)

                # A method shows its receiver TYPE, never the receiver
                # variable's name: ``fn (B) (x) int``.
                signature = f"fn({', '.join(params)})" if receiver is None else (
                    f"fn ({_receiver_type(receiver)}) ({', '.join(params)})"
                )
                if return_type:
                    signature += f" {return_type}"
                meta: dict[str, object] = {
                    "is_public": is_pub,
                    PARAMETERS_KEY: _parameter_entries(param_list),
                }
                if receiver is None:
                    stable_id = self.compute_stable_id(
                        node, kind=kind, name=name, file_stable_id=file_stable_id,
                    )
                else:
                    # A method: the receiver type scopes it, and its arity is
                    # the declared parameter list, not the receiver list
                    # compute_stable_id would read (WI-tusad scheme bump).
                    stable_id = node_declared_arity_stable_id(
                        self, node, kind=kind, name=name, meta=meta,
                        file_stable_id=file_stable_id,
                        qualified_name=nested_qualified_name(
                            [_receiver_type(receiver)], name,
                        ),
                    )

                display = _display_name(node, name)
                sym = Symbol(
                    id=make_symbol_id("v", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, display, kind),
                    stable_id=stable_id,
                    name=display,
                    kind=kind,
                    language="v",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    signature=signature,
                    meta=meta,
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "v"),
                    line_span=node.end_point[0] - node.start_point[0] + 1,
                )
                analysis.add_symbol(sym, node)
                analysis.symbol_by_name[display] = sym

        elif node.type == "struct_declaration":
            name = _get_type_identifier(node)
            if name:
                field_count = _count_struct_fields(node)
                is_pub = _is_public(node)
                # The grammar parses ``union U {...}`` as a struct_declaration
                # whose keyword child is ``union``.
                kind = "union" if any(c.type == "union" for c in node.children) else "struct"
                sym = Symbol(
                    id=make_symbol_id("v", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, kind),
                    stable_id=self.compute_stable_id(node, kind=kind, name=name, file_stable_id=file_stable_id),
                    name=name,
                    kind=kind,
                    language="v",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={"is_public": is_pub, "field_count": field_count},
                )
                analysis.add_symbol(sym, node)

        elif node.type == "enum_declaration":
            name = _get_type_identifier(node)
            if name:
                variant_count = _count_enum_variants(node)
                is_pub = _is_public(node)
                sym = Symbol(
                    id=make_symbol_id("v", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "enum"),
                    stable_id=self.compute_stable_id(node, kind="enum", name=name, file_stable_id=file_stable_id),
                    name=name,
                    kind="enum",
                    language="v",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={"is_public": is_pub, "variant_count": variant_count},
                )
                analysis.add_symbol(sym, node)

        elif node.type == "interface_declaration":
            name = _get_type_identifier(node)
            if name:
                is_pub = _is_public(node)
                sym = Symbol(
                    id=make_symbol_id("v", rel_path, node.start_point[0] + 1, node.end_point[0] + 1, name, "interface"),
                    stable_id=self.compute_stable_id(node, kind="interface", name=name, file_stable_id=file_stable_id),
                    name=name,
                    kind="interface",
                    language="v",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={"is_public": is_pub},
                )
                analysis.add_symbol(sym, node)

        elif node.type == "ERROR" and (recovered := _recover_single_letter_type(node)):
            keyword, name, body, is_pub = recovered
            kind = keyword
            rec_meta: dict[str, object] = {"is_public": is_pub}
            if keyword in ("struct", "union"):
                rec_meta["field_count"] = _body_member_lines(body)
            elif keyword == "enum":
                rec_meta["variant_count"] = _body_member_lines(body)
            sym = Symbol(
                id=make_symbol_id("v", rel_path, node.start_point[0] + 1, body.end_point[0] + 1, name, kind),
                stable_id=self.compute_stable_id(node, kind=kind, name=name, file_stable_id=file_stable_id),
                name=name,
                kind=kind,
                language="v",
                path=rel_path,
                span=Span(
                    start_line=node.start_point[0] + 1,
                    end_line=body.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=body.end_point[1],
                ),
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                meta=rec_meta,
            )
            analysis.add_symbol(sym, node)

        # Recursively process children
        for child in node.children:
            self._extract_symbols_recursive(
                child, path, repo_root, rel_path, run, analysis, file_stable_id
            )

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract import and call edges from a V file."""
        edges: list[Edge] = []
        # Callers by declaration POSITION (:func:`symbols_at`), not a rebuilt id.
        functions_at = symbols_at([
            s for s in self.file_symbols(local_symbols) if s.kind in ("function", "method",)
        ])
        self._extract_edges_recursive(
            tree.root_node, rel_path, resolver,
            global_symbols, run, edges, _imported_modules(tree.root_node),
            local_symbols,
            functions_at,
        )
        return edges

    def _extract_edges_recursive(
        self, node: "tree_sitter.Node", rel_path: str, resolver: "NameResolver",
        global_symbols: dict[str, Symbol],
        run: "AnalysisRun", edges: list[Edge], modules: dict[str, str],
        local_symbols: dict[str, Symbol],
        functions_at: SymbolsAt,
    ) -> None:
        """Extract edges from a syntax tree node recursively."""
        if node.type == "import_declaration":
            for child in node.children:
                if child.type == "import_path":
                    import_path = _get_node_text(child)
                    line = node.start_point[0] + 1
                    edge = Edge.create(
                        # The file's node -> the module's stand-in (it was
                        # ``file:<path>`` -> ``v:import:<module>``, no
                        # id at either end, WI-tatop).
                        src=make_file_id("v", rel_path),
                        dst=make_module_import_dst("v", import_path),
                        edge_type="imports",
                        line=line,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="ast_import",
                        evidence_lang="v",
                    )
                    edges.append(edge)

        elif node.type == "call_expression":
            caller_id = _find_enclosing_function(node, functions_at)
            callee = node.named_children[0] if node.named_children else None
            if caller_id and callee is not None and callee.type == "selector_expression":
                edges.append(_selector_call_edge(
                    node, callee, caller_id, (local_symbols, global_symbols),
                    modules, run,
                ))
            elif caller_id:
                callee_name = _get_identifier(node)

                if callee_name:
                    # The shared lookup: a name several files declare
                    # binds only the caller's own (ADR-0064).
                    lookup = resolver.lookup(
                        callee_name, allow_suffix=False, caller_path=rel_path,
                    )
                    if lookup.symbol is not None:
                        edge = Edge.create(
                            src=caller_id,
                            dst=lookup.symbol.id,
                            edge_type="calls",
                            line=node.start_point[0] + 1,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            evidence_type="ast_call_direct",
                            evidence_lang="v",
                            resolved_by=lookup.resolved_by,
                        )
                    else:
                        edge = make_unresolved_edge(
                            "v", caller_id, callee_name,
                            node.start_point[0] + 1,
                            PASS_ID, run.execution_id,
                        )
                    edges.append(edge)

        # Recursively process children
        for child in node.children:
            self._extract_edges_recursive(
                child, rel_path, resolver, global_symbols, run, edges,
                modules, local_symbols,
                functions_at,
            )


_analyzer = VAnalyzer()


def is_v_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with V support is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("v", language_state="no_taxonomy_spec")  # WI-futin
def analyze_v(repo_root: Path) -> AnalysisResult:
    """Analyze V source files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
