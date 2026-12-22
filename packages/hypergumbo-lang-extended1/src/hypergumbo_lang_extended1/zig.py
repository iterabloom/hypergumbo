# SPDX-License-Identifier: AGPL-3.0-or-later
"""Zig language analyzer using tree-sitter.

This module provides static analysis for Zig source code, extracting symbols
(functions, methods, structs, enums, unions, error sets, tests, container
fields and variables) and edges (imports, calls).

Implementation approach:
- Two-pass analysis: First pass collects all symbols, second pass extracts edges
  with cross-file resolution using the symbol table from pass 1.
- Uses tree-sitter-zig grammar for parsing
- Handles error sets and test blocks; ``comptime`` has no special handling

Calls: an import alias (``const m = @import("m")``) is passed as a path hint;
a weak method match is deferred to an unresolved edge carrying
``enclosing_class`` (``defer_bare_method_call``); a callee found nowhere gets
an unresolved ``zig:<caller file>:0-0:<name>:function`` placeholder at the
``ast_call_direct`` unresolved confidence (0.5). Builtins (``@intCast``,
``@as``) parse as ``builtin_function``, not ``call_expression``, so they never
become call edges; only ``@import`` is read, as an import. Fields and
variables are not registered for call resolution.

Identity (WI-tusad): every symbol is qualified, for hashing, by the full chain
of containers and functions enclosing it (``A.Inner.run``; the emitted name
keeps the immediate container only, ``Inner.run``). Functions and methods mint
the ADR-0035 producer stable_id through ``compute_stable_id`` (parameter count
and flags from the ``parameters`` node); fields, unions, error sets and tests
through ``overload_arity.declared_arity_stable_id`` with no arity. Before, none
of them computed a stable_id and rode the backstop floor key (kind, file,
name). Structs and enums keep the table formula, over that chain
(``overload_arity.scoped_table_stable_id``; INV-fabih: two nested ``const
Inner = struct`` shared one bare-name table key, so deleting the first moved
the second's id); top-level ones keep their values. Variables (module level
only) keep the backstop's table formula.

Shape (spec §6 ``shape_id``, WI-gifak): a function or method with a body
carries the shape of its whole ``function_declaration``, computed by the
shared shape step from the node handed to ``FileAnalysis.add_symbol``. An
``extern fn`` declaration has no body and carries none.

The enclosing function of a call is the ``function_declaration`` that
contains it, found by POSITION in this file (``symbol_declared_by``;
INV-musij, WI-kosar). Before, it was looked up by name through the repo-wide
resolver, which handed back whichever same-named function registered last,
so two files defining ``run`` had one file's calls credited to the other's.

Known gap: an ``@import`` bound by a ``variable_declaration`` emits its import
edge twice, once from each branch.

Uses TreeSitterAnalyzer base class for two-pass orchestration.
The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Zig-specific extraction logic.

Zig grammar key patterns:
- function_declaration: fn name(params) return_type { body }
- variable_declaration: const/var name = value (used for structs, enums, etc.)
- struct_declaration: struct { fields... methods... }
- enum_declaration: enum { variants... }
- union_declaration: union(enum) { fields... }
- error_set_declaration: error { errors... }
- test_declaration: test "name" { body }
- builtin_function: @import("module") for imports
- call_expression: func(args) or obj.method(args)
"""

from pathlib import Path
from typing import Iterator, Optional, TYPE_CHECKING, ClassVar

from hypergumbo_core.ir import Edge, NodeId, Span, StableId, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    ExternalRef,
    FileAnalysis,
    SymbolsAt,
    TreeSitterAnalyzer,
    defer_bare_method_call,
    resolved_by_for_bare_call,
    defer_unresolved_tie,
    tie_candidates,
    find_child_by_type,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import declared_arity_stable_id, scoped_table_stable_id

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("zig")



def find_zig_files(root: Path) -> Iterator[Path]:
    """Find all Zig files in the given directory.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(root)


def _get_function_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function name from a function_declaration node."""
    # Look for identifier child that is the function name
    for child in node.children:
        if child.type == "identifier":
            return node_text(child, source)
    return None  # pragma: no cover - defensive


def _get_struct_name_from_variable(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract name from a variable_declaration that defines a struct/enum/union."""
    # Pattern: const Name = struct { ... }
    for child in node.children:
        if child.type == "identifier":
            return node_text(child, source)
    return None


def _is_zig_import_decl(node: "tree_sitter.Node", source: bytes) -> bool:
    """True when a variable_declaration binds an ``@import(...)`` module alias.

    Import aliases (``const std = @import("std")``) are represented as import
    edges, not as ``kind="variable"`` data anchors.
    """
    builtin = find_child_by_type(node, "builtin_function")
    if builtin is None:
        return False
    builtin_id = find_child_by_type(builtin, "builtin_identifier")
    return builtin_id is not None and node_text(builtin_id, source) == "@import"


def _zig_field_type(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract the declared type text of a ``container_field`` (``x: T``)."""
    seen_colon = False
    for child in node.children:
        if child.type == ":":
            seen_colon = True
        elif seen_colon and child.type != ",":
            return node_text(child, source)
    return None  # pragma: no cover - a container_field always declares a type


def _get_import_module(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract module name from @import builtin call."""
    # Pattern: @import("module")
    args_node = find_child_by_type(node, "arguments")
    if args_node is None:
        return None  # pragma: no cover - defensive

    for child in args_node.children:
        if child.type == "string":
            text = node_text(child, source)
            # Remove quotes
            return text.strip('"')
    return None  # pragma: no cover - defensive


def _get_call_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function/method name from a call_expression."""
    # Can be: identifier(args) or field_expression(args)
    for child in node.children:
        if child.type == "identifier":
            return node_text(child, source)
        elif child.type == "field_expression":
            # obj.method() - get the method name
            for fc in child.children:
                if fc.type == "identifier":
                    # Get the last identifier (method name)
                    pass
            # Find the last identifier which is the method name
            last_id = None
            for fc in child.children:
                if fc.type == "identifier":
                    last_id = node_text(fc, source)
            return last_id
    return None  # pragma: no cover - defensive



def _extract_zig_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a function_declaration node.

    Returns signature in format: (param: Type, param2: Type2) ReturnType
    Omits void return types.
    """
    params: list[str] = []
    return_type: Optional[str] = None

    # Find parameters node
    params_node = find_child_by_type(node, "parameters")
    if params_node:
        for child in params_node.children:
            if child.type == "parameter":
                param_name = None
                param_type = None
                for pc in child.children:
                    if pc.type == "identifier":
                        param_name = node_text(pc, source)
                    elif pc.type in (
                        "primitive_type",
                        "type_identifier",
                        "pointer_type",
                        "optional_type",
                        "error_union_type",
                        "builtin_type",
                        "array_type",
                        "slice_type",
                    ):
                        param_type = node_text(pc, source)
                if param_name and param_type:
                    params.append(f"{param_name}: {param_type}")
                elif param_name == "self":  # pragma: no cover - self always has type
                    # Handle self parameter (just "self" without type annotation)
                    params.append("self")

    # Find return type - look for type after parameters
    found_params = False
    for child in node.children:
        if child.type == "parameters":
            found_params = True
            continue
        if found_params and child.type in (
            "primitive_type",
            "type_identifier",
            "pointer_type",
            "optional_type",
            "error_union_type",
            "builtin_type",
            "array_type",
            "slice_type",
        ):
            return_type = node_text(child, source)
            break

    params_str = ", ".join(params)
    signature = f"({params_str})"

    if return_type and return_type != "void":
        signature += f" {return_type}"

    return signature


def _extract_symbols_from_tree(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    analysis: FileAnalysis,
    symbol_table: dict[str, Symbol],
    run: "AnalysisRun",
    analyzer: TreeSitterAnalyzer,
) -> None:
    """Extract symbols from an AST using iterative traversal.

    This avoids nested function closure issues with loop variables.
    ``chain`` is every container and function enclosing a node, outermost
    first: the scope the stable_id hashes (WI-tusad).

    Every symbol goes through ``analysis.add_symbol``, which gives a second
    declaration on one line its ``@<column>`` id as it is added (ADR-0036
    Ruling 1). A function or method with a ``body`` hands its whole
    ``function_declaration`` over as ``shape_from`` (name, parameters,
    return type and body), so the shared shape step hashes it (WI-gifak). An
    ``extern fn`` has no body and so no shape: a node holding only a name
    and parameter types would give every such declaration of one signature
    one shape.
    """
    file_anchor = analyzer._file_anchor(rel_path)

    def scoped_id(kind: str, name: str, chain: tuple[str, ...]) -> StableId:
        return declared_arity_stable_id(
            kind=kind, lang="zig", path=rel_path, name=name,
            qualified_name=".".join((*chain, name)), arity=None,
        )

    # Stack: (node, container_name, chain)
    stack: list[tuple["tree_sitter.Node", Optional[str], tuple[str, ...]]] = [
        (root_node, None, ()),
    ]

    while stack:
        node, container, chain = stack.pop()
        child_chain = chain

        if node.type == "function_declaration":
            name = _get_function_name(node, source)
            if name:
                # Determine if it's a method (has self parameter)
                is_method = False
                params_node = find_child_by_type(node, "parameters")
                if params_node:
                    for param in params_node.children:
                        if param.type == "parameter":
                            param_id = find_child_by_type(param, "identifier")
                            if param_id and node_text(param_id, source) == "self":
                                is_method = True
                                break

                kind = "method" if is_method and container else "function"
                qualified_name = f"{container}.{name}" if container else name
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                sym = Symbol(
                    id=make_symbol_id("zig", rel_path, start_line, end_line, qualified_name, kind),
                    stable_id=analyzer.compute_stable_id(
                        node, kind, name=name,
                        qualified_name=".".join((*chain, name)),
                        file_stable_id=file_anchor,
                    ),
                    name=qualified_name,
                    kind=kind,
                    language="zig",
                    path=rel_path,
                    span=Span(
                        start_line=start_line,
                        start_col=node.start_point[1],
                        end_line=end_line,
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    signature=_extract_zig_signature(node, source),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "zig"),
                    line_span=end_line - start_line + 1,
                )
                analysis.add_symbol(
                    sym, shape_from=node if node.child_by_field_name("body") else None,
                )
                symbol_table[qualified_name] = sym
                child_chain = (*chain, name)

        elif node.type == "variable_declaration":
            # Check if this defines a struct, enum, union, or error set
            var_name = _get_struct_name_from_variable(node, source)
            if var_name:
                struct_node = find_child_by_type(node, "struct_declaration")
                enum_node = find_child_by_type(node, "enum_declaration")
                union_node = find_child_by_type(node, "union_declaration")
                error_node = find_child_by_type(node, "error_set_declaration")

                kind = None
                inner_node = None
                if struct_node:
                    kind = "struct"
                    inner_node = struct_node
                elif enum_node:
                    kind = "enum"
                    inner_node = enum_node
                elif union_node:
                    kind = "union"
                    inner_node = union_node
                elif error_node:
                    kind = "error_set"
                    inner_node = error_node

                if kind:
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    sym = Symbol(
                        id=make_symbol_id("zig", rel_path, start_line, end_line, var_name, kind),
                        # INV-fabih: structs and enums keep the table formula,
                        # over the enclosing chain (two ``const Inner = struct``
                        # in ``A`` and ``B`` shared one bare-name key).
                        stable_id=(
                            scoped_id(kind, var_name, chain)
                            if kind in ("union", "error_set")
                            else scoped_table_stable_id(
                                kind=kind, lang="zig", path=rel_path,
                                name=var_name, scope=chain,
                            )
                        ),
                        name=var_name,
                        kind=kind,
                        language="zig",
                        path=rel_path,
                        span=Span(
                            start_line=start_line,
                            start_col=node.start_point[1],
                            end_line=end_line,
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                    )
                    analysis.add_symbol(sym)
                    symbol_table[var_name] = sym

                    # Process nested declarations with updated container
                    if inner_node:
                        for child in reversed(inner_node.children):
                            stack.append((child, var_name, (*chain, var_name)))
                    continue  # Don't process other children

                # WI-jusus: a module-level const/var that is NOT a type
                # declaration is a variable data anchor. Locals live under a
                # `block`; aggregate-associated consts under a struct/union/enum
                # body — only source_file-parented declarations are module
                # variables. @import aliases are represented as imports.
                elif (
                    node.parent is not None
                    and node.parent.type == "source_file"
                    and not _is_zig_import_decl(node, source)
                ):
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    sym = Symbol(
                        id=make_symbol_id(
                            "zig", rel_path, start_line, end_line, var_name, "variable"
                        ),
                        name=var_name,
                        kind="variable",
                        language="zig",
                        path=rel_path,
                        span=Span(
                            start_line=start_line,
                            start_col=node.start_point[1],
                            end_line=end_line,
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                    )
                    analysis.add_symbol(sym)

        elif node.type == "container_field":
            # WI-jusus: struct/union members are data anchors. `container` is
            # the enclosing type name threaded down when its declaration pushed
            # the aggregate body onto the stack.
            field_id = find_child_by_type(node, "identifier")
            if field_id is not None:
                fname = node_text(field_id, source)
                qualified = f"{container}.{fname}" if container else fname
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                sym = Symbol(
                    id=make_symbol_id(
                        "zig", rel_path, start_line, end_line, qualified, "field"
                    ),
                    stable_id=scoped_id("field", fname, chain),
                    name=qualified,
                    kind="field",
                    language="zig",
                    path=rel_path,
                    span=Span(
                        start_line=start_line,
                        start_col=node.start_point[1],
                        end_line=end_line,
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    signature=_zig_field_type(node, source),
                )
                analysis.add_symbol(sym)

        elif node.type == "test_declaration":
            # Extract test name from string
            string_node = find_child_by_type(node, "string")
            if string_node:
                test_name = node_text(string_node, source).strip('"')
                sym_name = f"test \"{test_name}\""
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                sym = Symbol(
                    id=make_symbol_id("zig", rel_path, start_line, end_line, sym_name, "test"),
                    stable_id=scoped_id("test", sym_name, chain),
                    name=sym_name,
                    kind="test",
                    language="zig",
                    path=rel_path,
                    span=Span(
                        start_line=start_line,
                        start_col=node.start_point[1],
                        end_line=end_line,
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                )
                analysis.add_symbol(sym)

        # Add children to stack (in reverse to maintain order)
        for child in reversed(node.children):
            stack.append((child, container, child_chain))


def _extract_edges_from_tree(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    edges: list[Edge],
    resolver: "NameResolver",
    run: "AnalysisRun",
    import_aliases: Optional[dict[str, str]] = None,
    decl_index: Optional[SymbolsAt] = None,
) -> dict[str, str]:
    """Extract edges from an AST using iterative traversal.

    This avoids nested function closure issues with loop variables.

    ``decl_index`` maps a declaration's start position to its symbol
    (``symbols_at`` over this file's symbols); it is how a call finds the
    function that contains it. Without one, no call has an enclosing function.

    Returns a dict of import aliases (var_name -> module_path) for path_hint resolution.
    In Zig, imports look like: const std = @import("std");
    So 'std' becomes an alias for the "std" module.
    """
    if import_aliases is None:
        import_aliases = {}
    if decl_index is None:
        decl_index = {}

    # Stack: (node, container_name, current_function_sym)
    stack: list[tuple["tree_sitter.Node", Optional[str], Optional[Symbol]]] = [
        (root_node, None, None)
    ]

    while stack:
        node, container, current_function_sym = stack.pop()

        if node.type == "function_declaration":
            name = _get_function_name(node, source)
            if name:
                # The declaration's own symbol, by position: Pass 1 emitted it
                # from this same node, so its start identifies it exactly where
                # a name does not (two structs' ``go``, two files' ``run``).
                func_sym = symbol_declared_by(node, decl_index)

                # Process children with updated function context
                for child in reversed(node.children):
                    stack.append((child, container, func_sym))
                continue

        elif node.type == "variable_declaration":
            # Check for struct/enum/union to update container context
            var_name = _get_struct_name_from_variable(node, source)
            struct_node = find_child_by_type(node, "struct_declaration")
            enum_node = find_child_by_type(node, "enum_declaration")
            union_node = find_child_by_type(node, "union_declaration")

            if var_name and (struct_node or enum_node or union_node):
                inner_node = struct_node or enum_node or union_node
                if inner_node:
                    for child in reversed(inner_node.children):
                        stack.append((child, var_name, current_function_sym))
                continue

            # Also check for @import in variable declarations
            builtin_node = find_child_by_type(node, "builtin_function")
            if builtin_node:
                builtin_id = find_child_by_type(builtin_node, "builtin_identifier")
                if builtin_id and node_text(builtin_id, source) == "@import":
                    module_name = _get_import_module(builtin_node, source)
                    if module_name:
                        # Track the import alias (e.g., const std = @import("std"))
                        if var_name:
                            import_aliases[var_name] = module_name

                        # Create file-level import edge
                        src_id: NodeId = make_symbol_id("zig", rel_path, 0, 0, "file", "file")
                        dst_id = f"zig:{module_name}:0-0:{module_name}:module"
                        line = node.start_point[0] + 1
                        edge = Edge.create(
                            src=src_id,
                            dst=dst_id,
                            edge_type="imports",
                            line=line,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            evidence_type="ast_import",
                        )
                        edges.append(edge)

        elif node.type == "builtin_function":
            # Handle @import at other locations
            builtin_id = find_child_by_type(node, "builtin_identifier")
            if builtin_id and node_text(builtin_id, source) == "@import":
                module_name = _get_import_module(node, source)
                if module_name:
                    src_id = (
                        current_function_sym.id if current_function_sym
                        else make_symbol_id("zig", rel_path, 0, 0, "file", "file")
                    )
                    dst_id = f"zig:{module_name}:0-0:{module_name}:module"
                    line = node.start_point[0] + 1
                    edge = Edge.create(
                        src=src_id,
                        dst=dst_id,
                        edge_type="imports",
                        line=line,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="ast_import",
                    )
                    edges.append(edge)

        elif node.type == "call_expression":
            if current_function_sym:
                call_name = _get_call_name(node, source)
                if call_name:
                    # Check if this is a field_expression call (e.g., std.debug.print)
                    # to get path_hint from import aliases
                    path_hint: Optional[str] = None
                    field_node = find_child_by_type(node, "field_expression")
                    if field_node:
                        # Get the first identifier (receiver)
                        first_id = find_child_by_type(field_node, "identifier")
                        if first_id:
                            receiver = node_text(first_id, source)
                            if receiver in import_aliases:
                                path_hint = import_aliases[receiver]

                    # Try to resolve the target using NameResolver with path_hint
                    lookup_result = resolver.lookup(call_name, path_hint=path_hint)
                    line = node.start_point[0] + 1
                    _sym = lookup_result.symbol
                    # INV-fahub: a bare / chained-receiver call that resolves
                    # only via a weak short-name (suffix) match to a DIFFERENT
                    # struct's method is the cross-class magnet — dozens of call
                    # sites collapsing onto one arbitrary same-named method. The
                    # Zig analyzer infers no receiver type, so such a match is
                    # untrustworthy. Withhold it (INV-nogof) and defer to the
                    # inherited_calls Site-1 walker (INV-nilud) by emitting an
                    # unresolved edge carrying the enclosing struct name; the
                    # walker recovers it iff the method is on the enclosing
                    # struct's linearization. Same-struct implicit-``self`` calls
                    # and free-function/object binds are NOT deferred.
                    if (
                        lookup_result.found
                        and _sym is not None
                        and defer_bare_method_call(
                            _sym.kind, _sym.name,
                            lookup_result.match_type, container,
                        )
                    ) or defer_unresolved_tie(lookup_result):
                        edges.append(make_unresolved_edge(
                            "zig", current_function_sym.id, call_name,
                            line, PASS_ID, run.execution_id,
                            module_hint=path_hint or "external",
                            dst_ref=(
                                ExternalRef(
                                    lang="zig", module_path=path_hint,
                                    name=call_name,
                                )
                                if path_hint else None
                            ),
                            enclosing_class=container,
                            candidates=tie_candidates(lookup_result),
                        ))
                    else:
                        # ADR-0039 ruling 6: the resolver's grade
                        # interpolates in the ast_call_direct band; a
                        # placeholder target is unresolved (ADR-0037).
                        resolution_score: float | None = None
                        _by: str | None = None
                        if lookup_result.found and _sym is not None:
                            dst_id = _sym.id
                            resolution_score = lookup_result.confidence
                            # ``a.b()`` names a receiver, so only a bare
                            # call can be the enclosing container's own.
                            _by = (
                                lookup_result.resolved_by if field_node
                                else resolved_by_for_bare_call(
                                    _sym.kind, _sym.name,
                                    lookup_result.resolved_by, container,
                                )
                            )
                        else:
                            # Create placeholder ID for unresolved call
                            dst_id = f"zig:{rel_path}:0-0:{call_name}:function"

                        edge = Edge.create(
                            src=current_function_sym.id,
                            dst=dst_id,
                            edge_type="calls",
                            line=line,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            evidence_type="ast_call_direct",
                            resolution_score=resolution_score,
                            is_resolved=resolution_score is not None,
                            resolved_by=_by,
                        )
                        edges.append(edge)

        # Add children to stack (in reverse to maintain order)
        for child in reversed(node.children):
            stack.append((child, container, current_function_sym))

    return import_aliases


class ZigAnalyzer(TreeSitterAnalyzer):
    """Zig language analyzer using tree-sitter-zig."""

    lang = "zig"
    file_patterns: ClassVar[list[str]] = ["*.zig"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    grammar_module = "tree_sitter_zig"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract function, struct, enum, union, error set, and test symbols."""
        analysis = FileAnalysis()
        symbol_table: dict[str, Symbol] = {}

        # ``add_symbol`` gives the later of two same-name declarations on one
        # line its ``@<column>`` (ADR-0036 Ruling 1), before the edge pass
        # reads an id off a symbol.
        _extract_symbols_from_tree(
            tree.root_node, source, rel_path, analysis, symbol_table, run,
            self,
        )

        # Populate symbol_by_name for callable symbols
        for sym in analysis.symbols:
            if sym.kind in ("function", "method"):
                analysis.symbol_by_name[sym.name] = sym

        return analysis

    def register_symbol(self, symbol: Symbol, global_symbols: dict[str, Symbol]) -> None:
        """Register a symbol for cross-file resolution, skipping data anchors.

        WI-jusus: ``field`` and ``variable`` symbols are data anchors, never
        call/instantiate targets, so they must not enter the resolution
        registry — otherwise a bare-name module variable would clobber a
        same-named function's slot (turning a real call into a false negative)
        or a call could falsely resolve to a struct field. They still reach
        output/search/centrality via ``analysis.symbols``, which the base
        orchestrator collects independently of this registry.
        """
        if symbol.kind in ("field", "variable"):
            return
        global_symbols[symbol.name] = symbol

    def get_import_aliases(
        self, tree: "tree_sitter.Tree", source: bytes,
    ) -> dict[str, str]:
        """Extract Zig import aliases (const X = @import("Y"))."""
        aliases: dict[str, str] = {}
        from hypergumbo_core.analyze.base import iter_tree as _iter_tree

        for node in _iter_tree(tree.root_node):
            if node.type == "variable_declaration":
                var_name = _get_struct_name_from_variable(node, source)
                builtin_node = find_child_by_type(node, "builtin_function")
                if builtin_node and var_name:
                    builtin_id = find_child_by_type(builtin_node, "builtin_identifier")
                    if builtin_id and node_text(builtin_id, source) == "@import":
                        module_name = _get_import_module(builtin_node, source)
                        if module_name:
                            aliases[var_name] = module_name
        return aliases

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract import and call edges from a Zig file."""
        edges: list[Edge] = []
        decl_index = symbols_at(self.file_symbols(local_symbols))
        _extract_edges_from_tree(
            tree.root_node, source, rel_path, edges, resolver, run, import_aliases,
            decl_index=decl_index,
        )
        return edges


_analyzer = ZigAnalyzer()


def is_zig_tree_sitter_available() -> bool:
    """Check if tree-sitter and tree-sitter-zig are available."""
    return _analyzer._check_grammar_available()


@register_analyzer("zig")
def analyze_zig(root: Path) -> AnalysisResult:
    """Analyze Zig files in the given directory."""
    return _analyzer.analyze(root)
