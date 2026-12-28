# SPDX-License-Identifier: AGPL-3.0-or-later
"""C analysis pass using tree-sitter-c.

This analyzer uses tree-sitter-c to parse C files and extract:
- Function definitions and declarations (symbols)
- Struct declarations (symbols)
- Typedef declarations (symbols)
- Enum declarations (symbols)
- Function call relationships (edges)
- Function-pointer references and callback-argument calls (edges)
- Dispatch tables from array initializers (static or not, at file scope or
  inside a function) and designated-struct initializers (dispatches_to
  edges), plus a ``references`` edge with
  ``meta.ref_construct="dispatch_table"`` from each function whose body
  names an array dispatch table to that table. The table is emitted
  as a ``kind=variable`` symbol by the id those edges use, once it holds a
  function, so the edges' src is a node and they are kept in the map
  (WI-dirij). An array of function POINTERS (``static int
  (*cmds[])(int) = { f }``) is found through its function / parenthesized /
  pointer declarator wrappers.
- stdio global references (stdout/stderr/stdin) as module_attr_ref edges
- ``meta.unfollowed_construct`` on a call site through which taint cannot
  follow a value (INV-nohob): ``out_parameter_call`` (the callee writes
  through a pointer parameter, a pass-1 fact per function), ``non_local_store``
  (a copy-family call into the caller's pointer parameter or a name it does
  not declare), ``macro_call`` (a function-like macro the file's include
  closure defines) and ``variadic_call`` (arguments in a project function's
  ``...`` tail). ``taint.find_unfollowed_escapes`` withholds a clean verdict
  whose source value reaches one. A plain ASSIGNMENT into such memory is not
  a call, so it is recorded on the function instead:
  ``meta.non_local_store_lines``.
- ``is_exported`` on a function definition, not ``static``, whose name the
  file or a repository header it reaches declares with an export macro or
  attribute (``include_closure.exported_functions``); left unset on any other

The analyzer also extracts function signatures (``_extract_c_signature``)
and applies ADR-0015 Tier 1 dataflow annotation to the resulting edges.

Call-edge details:

- **Which function a name means** (``_CNames``, ADR-0064): C's own rule, in
  its order. The file's own definition; else the one definition in a file
  its includes reach (``include_closure.reached``: a header's ``static
  inline``, a ``.c`` file included as text); else the one definition another
  file can link to, a ``static`` function of another file not being one;
  else no bind. Two programs of one repository that each define
  ``usage``, two test modules that each define ``on_event``, call their own;
  a name that several platform files define (``osdep-linux.c``,
  ``osdep-darwin.c``) is unresolved from a third file, because which one is
  linked is the build's knowledge. The mark says which step answered:
  ``same_file``, ``import``, ``name``. A call these steps leave open goes
  to the shared linkers with the file's table (``_c_file_table``): the
  files its includes reach, where a header the C++ analyzer owns holds the
  function. Every site that turns a name into a
  function asks there: a call, a pointer variable's held function, a
  callback argument, ``&f``, a dispatch-table entry. NOT READ: a ``static``
  spelled by a macro (``MEM_STATIC``), which is taken for a function other
  files can link to; ``extern`` and ``__attribute__((weak))``.
- **An included header outranks another file's definition**: a call whose
  name a header the file can see declares (``declared_by_an_included_header``,
  asked of the C catalogue) is not captured by a same-named definition in
  another file -- that is an interposer or platform shim of the same
  contract -- so it stays the unresolved libc call. A definition in the
  calling file still wins.
- **Calls through a function-pointer variable**: a call ``p()`` through a
  pointer the file initialises or assigns (``int (*p)(int) = f;``,
  ``p = &f;``) is a ``calls`` edge (``evidence_type="function_pointer"``) to
  every function it is given, each scored ``1/n``; a held name the rule above
  gives to libc is an unresolved edge, and with no nameable target the call
  keeps its own unresolved edge.
- **Include-set module hint**: an unresolved call (no in-repo definition)
  whose name is in the C catalogue's ``ambiguous_names`` (send, recv, read,
  write, open, close, ...) gets ``module_hint`` set to the comma-joined
  headers the file can see: its own ``#include`` lines, quoted and angled,
  and everything a header found in the repository includes, transitively
  (``include_closure``, INV-zikul). The catalogue matches the call through
  any of them, and the coverage gate needs every one enumerated. Two or more
  headers are written as a ``module-set-`` handle, stored once in the map
  (``hypergumbo_core.module_sets``, INV-jahuf).
  Other unresolved calls keep the ``external`` hint; stamping them too was
  measured to lose matches, because a hint disables the short-name fallback.
- **I/O stamps**: ``stamp_io_mode_from_call`` records a literal mode
  argument (``fopen(p, "w")``) as ``io_mode`` on the edges a call produced,
  and ``_c_stream_target_kind`` / ``_c_socket_target_kind`` set
  ``io_target_kind`` from where the stream or socket descriptor argument
  came from; when that origin cannot be proven, nothing is stamped.
- **Enclosing function**: found by position (``symbols_at`` /
  ``symbol_declared_by`` on the ``function_definition`` node), not by name,
  so ``#ifdef`` / ``#else`` definitions of one name in one file anchor to the
  right alternative. The dispatch-table body scan uses the same lookup.
- **Function names at any declarator depth**: ``c_family_declarator``
  (``hypergumbo_core.analyze.c_family``, shared with cpp.py, cuda.py and
  objc.py) walks the whole declarator chain (``char **f()``,
  ``int (f)(int)``, a function returning a function pointer), so no
  definition is left without a symbol and its calls unemitted because its
  name sat under a second ``pointer_declarator`` (WI-saduj).
- **Block scope in identity** (INV-punig, scheme v9): a ``struct``,
  ``enum``, ``typedef`` or prototype declared inside a function, and a GNU
  nested function, hash the functions around it (``_block_scope``), so
  ``struct inner`` in ``a()`` and in ``b()`` are two identities; a
  file-scope declaration hashes no chain.
- **Preprocessor branches in identity** (WI-sifar, scheme v19): the
  ``#if`` / ``#ifdef`` / ``#ifndef`` / ``#elif`` / ``#else`` branches open at
  a declaration join that chain at the level they open in
  (``c_family_open_guards``), so ``open_file`` under ``#ifdef _WIN32`` and
  under its ``#else`` are two identities. A branch is hashed as written, not
  evaluated; ``#if 0`` is a branch like any other; a whole-file include
  guard is not one, so renaming its macro moves no id.
- **A definition with no honest name** (WI-tikop): one named by a macro
  tree-sitter cannot expand -- ``TEST_BEGIN(test_x) {..}``,
  ``int PFX(f)(args)``, ``LUALIB_API int (f)(args)`` -- gets no symbol (a
  name read off the macro would be invented). With no return type written,
  ``PFX(f)(args)`` is read as a function ``f``. Every edge drawn from inside
  a definition with no symbol (calls, callback arguments, ``&f``, a
  dispatch-table use) comes from the nearest enclosing definition that has a
  symbol, else the file anchor, and carries
  ``meta["src_stands_in_for"] = "unnamed_definition"``
  (``hypergumbo_core.analyze.edge_source``), so those calls are neither
  dropped nor silently credited to a named outer definition.

If tree-sitter-c is not installed, the analyzer warns and returns a
skipped result.

How It Works
------------
1. Check if tree-sitter and tree-sitter-c are available
2. If not available, return a skipped result (not an error, just no C analysis)
3. Take only the .h files ``header_owner`` gives to C: not an ObjC header,
   and not any header in a repo holding C++ files (WI-rizas, WI-somod)
4. Two-pass analysis:
   - Pass 1: Parse all files, extract all symbols into global registry
   - Pass 2: Detect calls and resolve against global symbol registry
5. Detect function calls, function-pointer references, and dispatch-table /
   designated-initializer function-pointer edges
6. Declaration dedup: a function prototype (``declaration`` modifier) whose
   name also has a definition is removed, and edges that pointed at the
   prototype are remapped to the definition (the last definition of that
   name in analysis order: headers first, then ``.c`` files). Which
   definition a call is bound to is ``_CNames``'s rule, above; it asks for a
   prototype only when no definition is the file's own, reached by its
   includes or linkable from another file

Why This Design
---------------
- Optional dependency keeps base install lightweight
- C support is separate from other languages to keep modules focused
- Two-pass allows cross-file call resolution
- .h dedup: C, C++ and ObjC all claim .h, and each header must be parsed by
  exactly one grammar: otherwise a C/C++ repo's headers are analyzed twice,
  inflating C orphans, and the C grammar fails on ObjC headers (WI-rizas,
  WI-somod). ``header_owner`` holds the one rule.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Collection, Iterator, Mapping, NamedTuple, Optional

from hypergumbo_core import kept_work, resolved_by
from hypergumbo_core.discovery import find_files
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.module_sets import module_slot
from hypergumbo_core.ir import AnalysisRun, Edge, NodeId, Span, Symbol, UsageContext, make_pass_id
from hypergumbo_core.own_file_first import declaration_in, declaration_meant, record_declaration
from hypergumbo_core.symbol_resolution import NameResolver
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    iter_tree,
    iter_tree_with_context,
    file_anchor_symbol,
    make_file_id,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    stamp_io_mode_from_call,
    symbols_at,
    SymbolsAt,
)
from hypergumbo_core.analyze.c_family import (
    c_family_array_declarator,
    c_family_declarator,
    c_family_declares_local,
    c_family_file_scope_variables,
    c_family_has_c_linkage,
    c_family_is_macro_argument_list,
    c_family_is_static,
    c_family_is_value_operand,
    c_family_scope_chain,
)
from hypergumbo_core.analyze.edge_source import anchor_in_definitions, mark_stand_in
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_lang_mainstream.header_owner import headers_owned_by
from hypergumbo_lang_mainstream.include_closure import IncludeClosure
from hypergumbo_lang_mainstream.symbol_introspection import (
    compute_cyclomatic_complexity,
)
from hypergumbo_core.overload_arity import nested_qualified_name

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("c")

# ADR-0015: Dataflow config for C — loaded once at module level


def _remap_edge_ids(
    edges: list[Edge], id_remap: dict[str, NodeId],
) -> list[Edge]:
    """Rewrite edge src/dst that reference removed declaration symbol IDs."""
    from dataclasses import replace

    result: list[Edge] = []
    for edge in edges:
        new_src = id_remap.get(edge.src, edge.src)
        new_dst = id_remap.get(edge.dst, edge.dst)
        if new_src != edge.src or new_dst != edge.dst:
            result.append(replace(edge, src=new_src, dst=new_dst))
        else:
            result.append(edge)
    return result


def find_c_files(repo_root: Path) -> Iterator[Path]:
    """Yield the C files of the repository: the headers ``header_owner``
    gives to C, then the ``.c`` sources, so that definitions can replace
    declarations when building the symbol registry."""
    yield from headers_owned_by(repo_root, "c")
    yield from find_files(repo_root, ["*.c"])


def _find_identifier_in_children(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Find identifier name in node's children."""
    for child in node.children:
        if child.type in ("identifier", "type_identifier"):
            return node_text(child, source)
    return None


def _get_function_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The name a C ``function_definition`` defines, at any declarator depth
    (or the one a parameter-list macro hides, :func:`_c_macro_listed_name`)."""
    shape = c_family_declarator(node)
    if shape.function_declarator is None or shape.name is None:
        return None
    hidden = _c_macro_listed_name(node, shape.function_declarator, source)
    if hidden is not None:
        return hidden
    if shape.name.type in ("identifier", "type_identifier"):
        return str(node_text(shape.name, source))
    return None  # pragma: no cover - only a malformed (ERROR) leaf is neither


def _c_macro_listed_name(
    owner: "tree_sitter.Node", function_declarator: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """The name a K&R-compatibility parameter-list macro hides, or None.

    zlib declares ``ZEXTERN const char * ZEXPORT z_zlibVersion _Z_OF((void))``
    (``OF``, ``__P`` and ``Z_ARG`` are the same idiom): the macro takes the
    real parameter list, doubly parenthesised. tree-sitter reads the macro as
    the function (``_Z_OF``), its argument as ONE parameter with a MISSING
    type and an abstract function declarator, and the real name as the
    declaration's type; the function was named ``_Z_OF`` (WI-virir form 2).
    That shape is read as the function its type names. No C parameter has a
    missing type around a bare parenthesised list, so a real function never
    matches."""
    params = function_declarator.child_by_field_name("parameters")
    entries = [c for c in params.named_children if c.type != "comment"] if params else []
    if len(entries) != 1 or entries[0].type != "parameter_declaration":
        return None
    kind = entries[0].child_by_field_name("type")
    inner = entries[0].child_by_field_name("declarator")
    if kind is None or not kind.is_missing or inner is None or inner.type != "abstract_function_declarator":
        return None
    real = owner.child_by_field_name("type")
    if real is None or real.type != "type_identifier":
        return None
    return str(node_text(real, source))


def _find_function_declarator(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The function's own ``function_declarator``: for a definition, at any depth
    (:func:`c_family_declarator`); for a prototype, the first one among the
    declaration's declarators (``int a, f(int);``), which is the only shape
    ``_extract_symbols`` emits a prototype for."""
    if node.type == "declaration":
        return next((c for c in node.children if c.type == "function_declarator"), None)
    return c_family_declarator(node).function_declarator


def _extract_c_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a C function definition or declaration.

    Returns signature like "(int x, char* name) int" or "(void) void".
    """
    if node.type not in ("function_definition", "declaration"):
        return None  # pragma: no cover

    # Find function_declarator
    func_decl = _find_function_declarator(node)
    if not func_decl:
        return None  # pragma: no cover

    # Find parameter_list
    param_list = None
    for child in func_decl.children:
        if child.type == "parameter_list":
            param_list = child
            break

    if not param_list:
        return None  # pragma: no cover

    # Extract parameters
    param_strs: list[str] = []
    for child in param_list.children:
        if child.type == "parameter_declaration":
            # Get full text of parameter and clean it
            param_text = node_text(child, source).strip()
            param_strs.append(param_text)

    # Build signature with parameters
    sig = "(" + ", ".join(param_strs) + ")"

    # A function returning a function pointer: its return type is spelled around
    # the name (``int (*f(void))(int)``), so no return type is rendered rather
    # than a false ``int``.
    shape = c_family_declarator(node)
    if shape.returns_function:
        return sig

    # Extract return type (before the function_declarator)
    return_type_parts: list[str] = []
    for child in node.children:
        if child.type in ("function_declarator", "pointer_declarator"):
            break
        if child.type in ("primitive_type", "type_identifier", "sized_type_specifier",
                          "storage_class_specifier", "type_qualifier"):
            return_type_parts.append(node_text(child, source))

    if return_type_parts:
        # One ``*`` per pointer level: ``char **f()`` returns ``char**``.
        return_type = " ".join(return_type_parts) + "*" * shape.pointer_depth
        if return_type and return_type != "void":
            sig += f" {return_type}"

    return sig


def _function_pointer_name(declarator: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The variable a function-POINTER declarator declares, else None.

    ``(*name)(args)`` parses as function_declarator -> parenthesized_declarator
    -> pointer_declarator -> identifier; a plain function prototype has no
    parenthesized pointer and is not one.
    """
    if declarator.type != "function_declarator":
        return None
    inner = declarator.child_by_field_name("declarator")
    if inner is None or inner.type != "parenthesized_declarator":
        return None
    pointer = next((c for c in inner.named_children if c.type == "pointer_declarator"), None)
    name = pointer.child_by_field_name("declarator") if pointer is not None else None
    return node_text(name, source) if name is not None and name.type == "identifier" else None


def _function_named_by(value: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """``f`` for a value ``f`` or ``&f``, else None."""
    if value.type == "pointer_expression":
        operand = value.child_by_field_name("argument")
        if operand is None or not node_text(value, source).lstrip().startswith("&"):
            return None
        value = operand
    return node_text(value, source) if value.type == "identifier" else None


def _function_pointer_targets(
    root: "tree_sitter.Node", source: bytes,
) -> dict[str, list[str]]:
    """Each function-pointer variable of the file -> the names it is given (INV-nohob).

    A declaration initialising one (``int (*p)(int) = f;``, file scope or
    local) and an assignment to a declared one (``p = f;`` / ``p = &f;``)
    each add their right-hand name. Several are all kept: the call through the
    pointer may reach any of them. A pointer declared without a known value (a
    parameter, an ``extern``) has no entry. Names are file-wide, as the call
    arm's own lookup is.
    """
    declared: set[str] = set()
    targets: dict[str, list[str]] = {}

    def _add(name: str, target: Optional[str]) -> None:
        if target is not None and target not in targets.setdefault(name, []):
            targets[name].append(target)

    for node in iter_tree(root):
        if node.type == "init_declarator":
            declarator = node.child_by_field_name("declarator")
            value = node.child_by_field_name("value")
            name = _function_pointer_name(declarator, source) if declarator is not None else None
            if name is not None:
                declared.add(name)
                if value is not None:
                    _add(name, _function_named_by(value, source))
        elif node.type == "declaration":
            for child in node.children:
                name = _function_pointer_name(child, source)
                if name is not None:
                    declared.add(name)
    for node in iter_tree(root):
        if node.type != "assignment_expression":
            continue
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is not None and right is not None and left.type == "identifier":
            name = node_text(left, source)
            if name in declared:
                _add(name, _function_named_by(right, source))
    return {name: found for name, found in targets.items() if found}


#: Calls that write their FIRST argument (the destination): the copy family
#: (INV-nohob). A tainted value copied into a pointer parameter or a global
#: leaves the function's own variables, where the walk does not follow it.
_C_COPY_INTO_FIRST_ARG = frozenset({
    "strcpy", "strncpy", "strlcpy", "stpcpy", "stpncpy", "strcat", "strncat",
    "strlcat", "memcpy", "memmove", "sprintf", "snprintf", "vsprintf",
    "vsnprintf", "wcscpy", "wcsncpy",
})

#: Expression wrappers between a destination and the variable it is rooted at.
_C_ROOT_WRAPPERS = {
    "field_expression": "argument",
    "subscript_expression": "argument",
    "pointer_expression": "argument",
    "cast_expression": "value",
}


def _c_expression_root(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The variable an lvalue-ish expression is rooted at: ``c`` for
    ``c->f.g[i]``, ``*c``, ``&c``, ``(c)``, ``(char *)c``; else None."""
    current: Optional["tree_sitter.Node"] = node
    while current is not None and current.type != "identifier":
        if current.type == "parenthesized_expression":
            current = current.named_children[0] if current.named_children else None
        elif current.type in _C_ROOT_WRAPPERS:
            current = current.child_by_field_name(_C_ROOT_WRAPPERS[current.type])
        else:
            return None
    return node_text(current, source) if current is not None else None


def _c_parameters(definition: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The ``parameter_list`` of a ``function_definition``."""
    declarator = definition.child_by_field_name("declarator")
    while declarator is not None and declarator.type != "function_declarator":
        declarator = declarator.child_by_field_name("declarator")
    return declarator.child_by_field_name("parameters") if declarator is not None else None


def _c_parameter_names(
    definition: "tree_sitter.Node", source: bytes,
) -> tuple[set[str], set[str]]:
    """``(pointer parameters, value parameters)`` of a definition, by name.
    An array parameter (``char buf[]``) is a pointer."""
    pointers: set[str] = set()
    values: set[str] = set()
    params = _c_parameters(definition)
    for param in params.named_children if params is not None else []:
        declarator = param.child_by_field_name("declarator")
        name = _c_declarator_name(declarator, source) if declarator is not None else None
        if name is None:
            continue
        if declarator is not None and declarator.type in ("pointer_declarator", "array_declarator"):
            pointers.add(name)
        else:
            values.add(name)
    return pointers, values


def _c_copy_destination_root(call: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The variable a copy-family call writes into, else None."""
    function = call.child_by_field_name("function")
    if function is None or function.type != "identifier" or (
        node_text(function, source) not in _C_COPY_INTO_FIRST_ARG
    ):
        return None
    args = call.child_by_field_name("arguments")
    first = args.named_children[0] if args is not None and args.named_children else None
    return _c_expression_root(first, source) if first is not None else None


def _c_function_facts(
    definition: "tree_sitter.Node", source: bytes,
) -> tuple[bool, Optional[int]]:
    """``(writes through a pointer parameter, fixed arity if variadic)`` (INV-nohob).

    A write THROUGH a pointer parameter is an assignment whose target is
    rooted at it but is not the bare name (``c->f = v``, ``*c = v``,
    ``c[i] = v`` -- ``c = v`` only re-points the local copy), or a copy-family
    call whose destination is rooted at it.
    """
    pointers, _values = _c_parameter_names(definition, source)
    params = _c_parameters(definition)
    variadic = (
        sum(1 for c in params.named_children if c.type == "parameter_declaration")
        if params is not None and any(c.type == "variadic_parameter" for c in params.children)
        else None
    )
    body = definition.child_by_field_name("body")
    writes = False
    for node in iter_tree(body) if body is not None and pointers else []:
        if node.type == "assignment_expression":
            left = node.child_by_field_name("left")
            writes = (
                left is not None and left.type != "identifier"
                and _c_expression_root(left, source) in pointers
            )
        elif node.type == "call_expression":
            writes = _c_copy_destination_root(node, source) in pointers
        if writes:
            break
    return writes, variadic


def _c_locals(definition: "tree_sitter.Node", source: bytes) -> set[str]:
    """The names a definition's body declares."""
    names: set[str] = set()
    body = definition.child_by_field_name("body")
    for node in iter_tree(body) if body is not None else []:
        if node.type == "declaration":
            for child in node.children:
                if child.type in ("identifier", "init_declarator", "pointer_declarator", "array_declarator"):
                    name = _c_declarator_name(child, source)
                    if name is not None:
                        names.add(name)
    return names


def _c_non_local_store_lines(definition: "tree_sitter.Node", source: bytes) -> list[int]:
    """The lines where a definition ASSIGNS memory it does not own (INV-nohob 3/3).

    A name the function does not declare (``g = v``, ``g.f = v``: a global or
    an ``extern``), or anything reached THROUGH a pointer parameter (``c->f =
    v``, ``*c = v``, ``c[i] = v``). Not a local (static ones included: their
    storage outlives the call but no other function names it), a value
    parameter, or a pointer parameter re-pointed (``c = v``).
    """
    pointers, values = _c_parameter_names(definition, source)
    owned = values | _c_locals(definition, source)
    body = definition.child_by_field_name("body")
    lines: list[int] = []
    for node in iter_tree(body) if body is not None else []:
        if node.type != "assignment_expression":
            continue
        left = node.child_by_field_name("left")
        root = _c_expression_root(left, source) if left is not None else None
        if root is None or root in owned:
            continue
        if root in pointers and left is not None and left.type == "identifier":
            continue
        line = node.start_point[0] + 1
        if line not in lines:
            lines.append(line)
    return lines


def _c_stores_non_locally(call: "tree_sitter.Node", source: bytes) -> bool:
    """Whether a copy-family call writes memory its function does not own:
    through a pointer parameter, or into a name the function does not declare
    (a global, an ``extern``)."""
    root = _c_copy_destination_root(call, source)
    if root is None:
        return False
    definition = call.parent
    while definition is not None and definition.type != "function_definition":
        definition = definition.parent
    if definition is None:  # pragma: no cover - a call outside any function is a misparse (c_family_is_not_a_call)
        return True
    pointers, values = _c_parameter_names(definition, source)
    return root in pointers or (
        root not in values and root not in _c_locals(definition, source)
    )


def _unfollowed_call_kind(
    call: "tree_sitter.Node", callee_facts: Optional[tuple[bool, Optional[int]]],
) -> Optional[str]:
    """``out_parameter_call`` / ``variadic_call`` for a call to an analysed
    project function, from its pass-1 facts (INV-nohob); else None."""
    if callee_facts is None:
        return None
    writes, variadic = callee_facts
    if writes:
        return "out_parameter_call"
    args = call.child_by_field_name("arguments")
    count = len(args.named_children) if args is not None else 0
    return "variadic_call" if variadic is not None and count > variadic else None


def _get_c_parser() -> Optional["tree_sitter.Parser"]:
    """Get tree-sitter parser for C."""
    try:
        import tree_sitter
        import tree_sitter_c
    except ImportError:
        return None

    parser = tree_sitter.Parser()
    lang_ptr = tree_sitter_c.language()
    parser.language = tree_sitter.Language(lang_ptr)
    return parser



def _block_scope(node: "tree_sitter.Node", source: bytes, name: str) -> str:
    """The qualified-name slot of a C declaration: the functions it is
    declared inside (a block-scope ``struct``, ``enum``, ``typedef`` or
    prototype; a GNU nested function), ``""`` at file scope.

    C scopes a tag or typedef declared in a block to that block, so ``struct
    inner`` in ``a()`` and in ``b()`` are two declarations (INV-punig, scheme
    v9); a tag declared inside another ``struct`` is file-scope in C (C11
    6.2.1), so struct nesting is no part of the chain. A file-scope
    declaration hashes ``""``.

    The preprocessor branches open at ``node`` are in the chain too, at the
    level they open in (``c_family_open_guards``, WI-sifar): ``#ifdef _WIN32
    int open_file()`` and ``#else int open_file()`` tied until scheme v19.
    The file's include guard is not a branch.
    """
    return nested_qualified_name(
        c_family_scope_chain(node, source, types=False, functions=True, guards=True), name,
    )


def _extract_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    run: AnalysisRun,
    node_for_symbol: dict[str, "tree_sitter.Node"] | None = None,
    file_stable_id: str = "",
) -> list[Symbol]:
    """Extract symbols from a parsed C tree (pass 1).

    Uses iterative traversal to avoid RecursionError on deeply nested code.
    Optionally populates *node_for_symbol* to enable base-class shape_id
    auto-wiring (spec §6 shape_id).

    ``file_stable_id`` is the file-identity anchor for this file's symbols
    (``CAnalyzer._file_anchor(rel_path)``, derived from the repo-relative
    path; WI-bokab, scheme v7). It is folded into ``compute_stable_id``'s
    ``containing_stable_id`` slot so two same-``(kind, name)`` symbols in
    different files hash distinctly — C carries no enclosing-scope containing,
    so the fold is purely additive. The single-pass ``_analyze_c_file`` test
    path has only an absolute ``file_path`` in scope and passes the
    empty-string default; a single-file path cannot collide cross-file.
    """
    # Every symbol goes through ``add_symbol``: two prototypes of one name on
    # one line are two symbols with one location id, and the later takes its
    # ``@<column>`` (ADR-0036 Ruling 1) before its node is keyed by it.
    analysis = FileAnalysis(
        node_for_symbol=node_for_symbol if node_for_symbol is not None else {},
    )

    for node in iter_tree(tree.root_node):
        # Function definitions
        if node.type == "function_definition":
            name = _get_function_name(node, source)
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                signature = _extract_c_signature(node, source)
                symbol = Symbol(
                    id=make_symbol_id("c", str(file_path), span.start_line, span.end_line, name, "function"),
                    name=name,
                    kind="function",
                    language="c",
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    signature=signature,
                    # A non-static C function is the one a foreign
                    # ``extern "C"`` declaration (Rust, cgo) links to by name.
                    meta=(
                        {"c_linkage": True}
                        if c_family_has_c_linkage(node, source, default_c=True)
                        else None
                    ),
                    # INV-loguk: analytical fields, uniform with the other
                    # mainstream callable analyzers.
                    line_span=span.end_line - span.start_line + 1,
                    cyclomatic_complexity=compute_cyclomatic_complexity(
                        node, "c",
                    ),
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="function", name=name,
                        qualified_name=_block_scope(node, source, name),
                        file_stable_id=file_stable_id,
                    ),
                )
                analysis.add_symbol(symbol, node)

        # Function declarations (prototypes)
        elif node.type == "declaration":
            # Check if this is a function declaration
            for child in node.children:
                if child.type == "function_declarator":
                    # A macro call read as a prototype (an argument list
                    # holding a literal) names no function (WI-virir form 3).
                    name = None if c_family_is_macro_argument_list(
                        next((c for c in child.children if c.type == "parameter_list"), None),
                    ) else (
                        _c_macro_listed_name(node, child, source)
                        or _find_identifier_in_children(child, source)
                    )
                    if name:
                        span = Span(
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        )
                        signature = _extract_c_signature(node, source)
                        symbol = Symbol(
                            id=make_symbol_id("c", str(file_path), span.start_line, span.end_line, name, "function"),
                            name=name,
                            kind="function",
                            language="c",
                            path=str(file_path),
                            span=span,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            signature=signature,
                            modifiers=["declaration"],
                            # INV-loguk: a bodyless prototype is straight-line
                            # (the walker finds no decision points → CC == 1)
                            # spanning its declaration line(s).
                            line_span=span.end_line - span.start_line + 1,
                            cyclomatic_complexity=compute_cyclomatic_complexity(
                                node, "c",
                            ),
                            stable_id=_analyzer.compute_stable_id(
                                node, kind="function", name=name,
                                qualified_name=_block_scope(node, source, name),
                                file_stable_id=file_stable_id,
                            ),
                        )
                        analysis.add_symbol(symbol, node)

        # Struct definitions (with body only — skip references like
        # ``struct stat sb;`` and forward declarations ``struct Foo;``)
        elif node.type == "struct_specifier":
            has_body = any(c.type == "field_declaration_list" for c in node.children)
            name = _find_identifier_in_children(node, source) if has_body else None
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                symbol = Symbol(
                    id=make_symbol_id("c", str(file_path), span.start_line, span.end_line, name, "struct"),
                    name=name,
                    kind="struct",
                    language="c",
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="struct", name=name,
                        qualified_name=_block_scope(node, source, name),
                        file_stable_id=file_stable_id,
                    ),
                )
                analysis.add_symbol(symbol, node)

        # Enum definitions (with body only — skip references like
        # ``enum Color c;`` and forward declarations ``enum Color;``)
        elif node.type == "enum_specifier":
            has_body = any(c.type == "enumerator_list" for c in node.children)
            name = _find_identifier_in_children(node, source) if has_body else None
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                symbol = Symbol(
                    id=make_symbol_id("c", str(file_path), span.start_line, span.end_line, name, "enum"),
                    name=name,
                    kind="enum",
                    language="c",
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="enum", name=name,
                        qualified_name=_block_scope(node, source, name),
                        file_stable_id=file_stable_id,
                    ),
                )
                analysis.add_symbol(symbol, node)

        # Typedef declarations, named by the identifier their declarator
        # declares at any depth: ``typedef U32 Table[16];`` is ``Table``,
        # ``typedef int (*handler_fn)(int);`` ``handler_fn``, not the base
        # type (WI-virir form 1). Only the first declarator is read, and a
        # declarator parse recovery damaged names nothing: ``typedef
        # uint32_t __attribute__((may_alias)) aliased_u32;`` reads as a
        # function ``__attribute__`` whose name is left outside the typedef.
        elif node.type == "type_definition":
            declarator = node.child_by_field_name("declarator")
            leaf = c_family_declarator(node).name
            name = (
                node_text(leaf, source)
                if leaf is not None and leaf.type == "type_identifier"
                and declarator is not None and not declarator.has_error else None
            )
            if name:
                span = Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                symbol = Symbol(
                    id=make_symbol_id("c", str(file_path), span.start_line, span.end_line, name, "typedef"),
                    name=name,
                    kind="typedef",
                    language="c",
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="typedef", name=name,
                        qualified_name=_block_scope(node, source, name),
                        file_stable_id=file_stable_id,
                    ),
                )
                analysis.add_symbol(symbol, node)

    return analysis.symbols


#: The declaration a C call is drawn from.
_C_DEFINITIONS = frozenset({"function_definition"})


def _get_enclosing_function(
    node: "tree_sitter.Node",
    decl_index: SymbolsAt,
    file_anchor: Symbol,
) -> tuple[Optional[Symbol], bool]:
    """The symbol an edge at ``node`` is drawn from, and whether it stands in.

    Keyed by the declaration's POSITION, not its name (INV-midag). A name
    lookup goes wrong twice: across files one name is defined many times (git
    defines ``cmd_main`` once per binary), and within one file an
    ``#ifdef``/``#else`` pair defines one name twice (tmux's
    compat/closefrom.c) while ``local_symbols`` keeps only one of them, so the
    other alternative's calls would be anchored to it. The
    ``function_definition`` node IS the symbol's node.

    The innermost definition decides (``anchor_in_definitions``). Outside every
    definition: ``file_anchor``. Inside a definition with no symbol -- its name comes from a macro
    tree-sitter cannot expand, ``TEST_BEGIN(test_x) {..}`` or ``PFX(f)(args)``
    -- the nearest enclosing definition that has one, else the file anchor,
    with ``True`` so the caller marks the edges as standing in, rather than
    dropping them or drawing them from a named outer definition with nothing
    to say so (WI-tikop).
    """
    return anchor_in_definitions(
        node, decl_index, _C_DEFINITIONS, top_level=file_anchor, fallback=file_anchor,
    )


def c_family_is_not_a_call(node: "tree_sitter.Node") -> bool:
    """Is this ``call_expression`` syntax that does not call anything?

    Two shapes tree-sitter parses as calls, which would otherwise reach the
    file anchor because file-scope calls are emitted: a GNU attribute argument
    (``__attribute__ ((format (printf, 2, 3)))``, under an
    ``attribute_specifier``) and a preprocessor predicate
    (``#if __has_attribute(x)``, in a ``preproc_if`` / ``preproc_elif``
    condition). Shared by the cpp analyzer, whose grammar gives the same
    shapes. (INV-bamij)
    """
    current = node
    while current.parent is not None:
        parent = current.parent
        if parent.type == "attribute_specifier":
            return True
        if parent.type in ("preproc_if", "preproc_elif"):
            if parent.child_by_field_name("condition") == current:
                return True
        current = parent
    return False


_C_AMBIGUOUS_CACHE: frozenset[str] | None = None


def _c_ambiguous_names() -> frozenset[str]:
    """The short names ``c.yaml`` declares too generic to match without module
    context, read from the shipped catalogue rather than restated here.

    A hand-copied list is a second home for one fact and drifts by default
    (LIVE rule 10): the day someone adds ``poll`` to ``ambiguous_names`` the
    copy keeps yesterday's answer and nothing errors. ``py_deps.py`` sets the
    precedent for a language package reading the catalogue directly. Cached
    because it is consulted once per unresolved call site.
    """
    global _C_AMBIGUOUS_CACHE
    kept_work.used(_c_ambiguous_names)
    if _C_AMBIGUOUS_CACHE is None:
        from hypergumbo_core.io_boundary import load_catalog

        with kept_work.filling(_c_ambiguous_names):
            _C_AMBIGUOUS_CACHE = frozenset(load_catalog("c").ambiguous_names or ())
    return _C_AMBIGUOUS_CACHE


#: The score of a name bound to the function it means. It is the value the
#: run-wide lookup gave an exact key, and is not what ADR-0064's O1 asks about.
_EXACT_MATCH = NameResolver.CONFIDENCE_EXACT

#: Registry key of a prototype (the space: no C name holds one). A name is
#: asked for as a prototype only when nothing defines it.
_PROTOTYPE = "prototype of "

class _Meant(NamedTuple):
    """The function a name means from one file, and what scoped the choice
    (a ``resolved_by`` value); both None when no one function is meant."""

    symbol: Optional[Symbol]
    resolved_by: Optional[str]


_NOTHING = _Meant(None, None)


def _c_register(registry: dict[str, Symbol], symbol: Symbol, internal: bool) -> None:
    """Record a function for :class:`_CNames`. ``internal``: it is
    ``static``, so no other file can link to it; a file that INCLUDES its
    file has it, and finds it there (step 2 of the rule).

    Only functions are recorded: every reader of the registry asks which
    FUNCTION a name means, and a struct, typedef or enum of that name is no
    answer (a call of a type's name is not a call of a function). Of two
    ``#if`` alternatives of one name in one file the first is kept, as it
    was before the rule: to a caller they are one function.
    """
    if symbol.kind != "function":
        return
    key = _PROTOTYPE + symbol.name if "declaration" in symbol.modifiers else symbol.name
    if declaration_in(registry, key, symbol.path) is None:
        record_declaration(registry, key, symbol, seen_from_other_files=not internal)


class _CNames:
    """Which function a name means in ONE file, by C's own rule (ADR-0064).

    1. The file's own definition (``same_file``): a ``static`` function, and
       a program's own helper where several programs of a repository each
       define the name.
    2. The one definition in a file the includes reach (``import``): a
       ``static inline`` of a header, a ``.c`` file included as text. Two
       such are two alternatives the build picks from: no bind.
    3. The one definition another file can link to (``name``: found among
       every function of the repository, nothing scoped it; ``import`` is
       step 2's). A ``static`` function of another file is not one.
       Several: no bind, for which of several programs or platform files is
       linked with this one is the build's knowledge, not the source's.
    A prototype is asked the same way, and only for a name nothing defines.

    One instance per file; an answer is computed once per name. Every site
    of this module that turns a name into a function asks here: a call, a
    function held by a pointer variable, a callback argument, ``&f``, a
    dispatch-table entry.
    """

    def __init__(
        self, registry: dict[str, Symbol], caller_path: str, visible: Collection[str],
    ) -> None:
        self._registry = registry
        self._caller_path = caller_path
        self._visible = visible
        self._answers: dict[str, _Meant] = {}

    def meant(self, name: str) -> _Meant:
        answer = self._answers.get(name)
        if answer is None:
            answer = self._answers[name] = self._ask(name)
        return answer

    def _ask(self, name: str) -> _Meant:
        for key in (name, _PROTOTYPE + name):
            own = declaration_in(self._registry, key, self._caller_path)
            if own is not None:
                return _Meant(own, resolved_by.SAME_FILE)
            seen = [
                found for found in (
                    declaration_in(self._registry, key, path) for path in self._visible
                ) if found is not None
            ]
            if seen:
                return _Meant(seen[0], resolved_by.IMPORT) if len(seen) == 1 else _NOTHING
            linked, declared = declaration_meant(self._registry, key, self._caller_path)
            if linked is not None:
                return _Meant(linked, resolved_by.NAME)
            if declared:
                return _NOTHING
        return _NOTHING


def _c_file_table(reached: list[Path], repo_root: Path) -> ImportScope:
    """The file's table for the shared linkers (ADR-0064), of FILES: every
    repository file its includes reach (``IncludeClosure.reached``), each
    brought in wholesale, as ``#include`` is textual.

    What it is for: a call :class:`_CNames` left open. In a tree that holds
    C++ files the C++ analyzer owns every header (``header_owner``), so the
    ``static inline`` function of a header this file includes is a C++
    symbol, which the registry of C symbols does not hold. The shared linker
    asks the files of this table for the name and binds the ONE function it
    finds, whichever of the two analyzers owns the file
    (``type_visibility.callable_in_a_named_file``); two are the
    alternatives the build picks from, and no bind. An include that several
    repository files could answer reaches all of them, so such a name ties.

    The analyzer's own steps run first and are not undone: a name no reached
    C file defines but another ``.c`` file does is bound there by step 3
    (``name``) before the linker is asked about a reached C++ header.
    ``library_names_screened`` stays False: the name step is off for C."""
    scope = ImportScope(module_kind=MODULES_ARE_FILES)
    for path in reached:
        scope.add_open_wildcard(path.relative_to(repo_root).as_posix())
    return scope


def _extract_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    run: AnalysisRun,
    global_symbols: dict[str, Symbol],
    local_symbols: dict[str, Symbol] | None = None,
    file_symbols: list[Symbol] | None = None,
    table_symbols: list[Symbol] | None = None,
    file_stable_id: str = "",
    include_closure: IncludeClosure | None = None,
    function_facts: Mapping[str, tuple[bool, Optional[int]]] | None = None,
) -> list[Edge]:
    """Extract edges from a parsed C tree (pass 2).

    ``table_symbols`` receives the dispatch-table variables the edges are drawn
    from (WI-dirij); ``file_stable_id`` is their stable_id anchor, as Pass 1's.

    ``global_symbols`` is the run's registry of functions as ``_c_register``
    fills it; a name is turned into a function by ``_CNames`` alone.
    Identifies the enclosing function by position through
    ``symbols_at(file_symbols)`` (this file's declarations only), so it stays
    correct when multiple files, or two ``#ifdef`` alternatives in one file,
    define functions with the same name; the function that uses a dispatch
    table is found the same way. ``local_symbols`` is consulted only when
    ``file_symbols`` is omitted, to rebuild this file's declaration list.
    ``include_closure`` is the run's include graph; without one (a direct
    call) the file's own directory stands in for the repository.
    Uses iterative traversal to avoid RecursionError on deeply nested code.
    """
    # Every declaration of this file, by position (INV-midag). Without the
    # per-file list (a direct call), the local dict plus this file's entries of
    # the global registry is the best available.
    if file_symbols is None:
        str_path = str(file_path)
        file_symbols = list({
            s.id: s for s in [*(local_symbols or {}).values(), *global_symbols.values()]
            if s.path == str_path
        }.values())
    decl_index = symbols_at(file_symbols)

    edges: list[Edge] = []
    _caller_path = str(file_path)
    # INV-bamij: the anchor of last resort for a call in no function (a C++ or
    # GNU-extension global initialiser, a macro expansion at file scope).
    file_anchor = file_anchor_symbol("c", str(file_path), PASS_ID, run.execution_id)
    # Declared once: the call arm assigns a Symbol, the reference arm an Optional.
    current_function: Optional[Symbol]

    # Pre-collect the ``#include`` headers so the unresolved-call emit path
    # can attribute a bare call to the file's include set (WI-lajus). C has no
    # namespaces, so ``c.yaml`` lists send/recv/read/write/open/close under
    # ``ambiguous_names`` and ``gate_named_entry`` refuses them outright with no
    # module evidence -- correctly, since a project-local ``send()`` exists in
    # the wild (fluent-bit's vendored nuttx shim). The evidence that lifts the
    # ambiguity is the file's own include set, and it is only consulted below on
    # the branch where the repo-wide resolver found NO in-repo definition, so a
    # project that defines its own ``send`` never reaches the stamp.
    #
    # THE STAMP IS RESTRICTED TO ``ambiguous_names`` AND THAT RESTRICTION IS
    # LOAD-BEARING. A module hint SUPPRESSES the permissive short-name
    # fallback, so stamping every unresolved call makes PARTIAL evidence worse
    # than none: a file that reaches ``fprintf`` transitively through a quoted
    # project header carries a slot naming only unrelated system headers, the
    # module filter refuses it, and a row the fallback would match stops
    # matching. Names outside ``ambiguous_names`` never need the hint -- they
    # match by short name -- so they keep the ``external`` sentinel and the
    # fallback.
    #
    # The mechanism is the one cpp.py uses (WI-rupik / WI-mafik):
    # _module_hint_candidates (INV-funuf) splits the slot on commas and
    # normalises ``stdio.h`` to the ``stdio`` spelling c.yaml declares.
    #
    # THE SET IS EVERY HEADER THE FILE CAN SEE, not its own angle includes
    # (INV-zikul). The coverage gate reads this slot as the COMPLETE list of
    # the call's possible homes (INV-zimud's ALL), so a header left out is a
    # false all-clear, not partial evidence: a file including ``<errno.h>``
    # and ``"net.h"`` (which includes ``<sys/socket.h>``) must carry
    # ``sys/socket.h`` too, or a real ``send()`` reads as ``errno.h``'s and
    # passes the gate. Quoted includes
    # and everything an in-repo header reaches are in the set; see
    # ``include_closure`` for what an unfound or unread header contributes
    # (its name, never nothing).
    if include_closure is None:
        include_closure = IncludeClosure(file_path.parent)
    visible_headers = include_closure.stamp(file_path, source)
    # INV-nohob: what each function-pointer variable of this file holds.
    pointer_targets = _function_pointer_targets(tree.root_node, source)
    # INV-nohob's disclosure: the function-like macros a call here can be a use
    # of, and each analysed function's facts (pass 1).
    visible_macros = include_closure.visible_macros(file_path, source)
    names = _CNames(
        global_symbols, _caller_path,
        [str(path) for path in include_closure.reached(file_path, source)],
    )
    facts = function_facts or {}
    # INV-jahuf: two or more headers are a handle, stored once (cpp's twin).
    _include_hint = module_slot(visible_headers) if visible_headers else None
    # Imported here, as ``_c_ambiguous_names`` imports the catalogue loader.
    from hypergumbo_core.io_boundary import declared_by_an_included_header

    # META-mino: the file's file-scope variables, computed on the first value
    # reference (a variable shadows a same-named function elsewhere).
    _file_scope_vars: Optional[frozenset[str]] = None
    for node in iter_tree(tree.root_node):
        # Function calls: func_name(...)
        if node.type == "call_expression":
            # INV-bamij: the file anchor is for a call in no function at all,
            # or one standing in for a definition the analyzer could not name
            # (WI-tikop); never for syntax that calls nothing.
            current_function, _stands_in = _get_enclosing_function(
                node, decl_index, file_anchor,
            )
            if current_function is file_anchor and c_family_is_not_a_call(node):
                current_function = None
            # INV-kaduh. Recorded before the branch and applied after it, so
            # every edge this ONE call produces carries the mode — rather than
            # at each Edge.create inside, which is the shape that drifts.
            _edges_before_call = len(edges)
            if current_function is not None:
                # Get the function being called
                func_node = node.child_by_field_name("function")
                callee_name = None
                if func_node and func_node.type == "identifier":
                    callee_name = node_text(func_node, source)
                    lookup_result = names.meant(callee_name)
                    if (
                        lookup_result.symbol is not None
                        # WI-rimon: a definition in ANOTHER file does not
                        # capture a call whose declaring header this file
                        # includes -- it is an interposer or a platform shim
                        # of that same contract, and the call is the libc one.
                        and not (
                            lookup_result.symbol.path != _caller_path
                            and declared_by_an_included_header(
                                "c", callee_name, visible_headers,
                            )
                        )
                    ):
                        _unfollowed = _unfollowed_call_kind(
                            node, facts.get(lookup_result.symbol.id),
                        )
                        edge = Edge.create(
                            src=current_function.id,
                            dst=lookup_result.symbol.id,
                            edge_type="calls",
                            line=node.start_point[0] + 1,
                            resolution_score=_EXACT_MATCH,
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            evidence_type="ast_call_direct",
                            resolved_by=lookup_result.resolved_by,
                            meta=(
                                {"unfollowed_construct": _unfollowed}
                                if _unfollowed is not None else None
                            ),
                        )
                        edges.append(edge)
                    elif callee_name in pointer_targets:
                        # INV-nohob: a call through a pointer variable the file
                        # initialises or assigns calls what it holds -- every
                        # one of them, when it is given several. A held name is
                        # resolved as a direct call to it would be, WI-rimon's
                        # rule included: jemalloc's fallback
                        # ``pthread_create_fptr = pthread_create`` holds libc's
                        # pthread_create, not an in-repo one.
                        # A held name that is neither (a parameter, ``NULL``)
                        # calls nothing we can name; with no held name left the
                        # call keeps its unresolved edge.
                        held = pointer_targets[callee_name]
                        _before_held = len(edges)
                        for target in held:
                            _held_lookup = names.meant(target)
                            _sym = _held_lookup.symbol
                            _libc = declared_by_an_included_header("c", target, visible_headers)
                            if _sym is not None and not (
                                _sym.path != _caller_path and _libc
                            ):
                                edges.append(Edge.create(
                                    src=current_function.id,
                                    dst=_sym.id,
                                    edge_type="calls",
                                    line=node.start_point[0] + 1,
                                    resolution_score=1.0 / len(held),
                                    origin=PASS_ID,
                                    origin_run_id=run.execution_id,
                                    evidence_type="function_pointer",
                                    resolved_by=_held_lookup.resolved_by,
                                ))
                            elif _libc:
                                edges.append(make_unresolved_edge(
                                    "c", current_function.id, target,
                                    node.start_point[0] + 1, PASS_ID, run.execution_id,
                                    module_hint=(
                                        _include_hint
                                        if _include_hint and target in _c_ambiguous_names()
                                        else "external"
                                    ),
                                ))
                        if len(edges) == _before_held:
                            edges.append(make_unresolved_edge(
                                "c", current_function.id, callee_name,
                                node.start_point[0] + 1, PASS_ID, run.execution_id,
                                module_hint="external",
                            ))
                    else:
                        # WI-lajus: the include set is the module evidence.
                        # Semantics is "this call could be from any of the
                        # included headers"; _module_hint_candidates splits on
                        # commas and asks ANY. Absent an include set the slot
                        # stays the ``external`` sentinel -- a missing input
                        # must not read as a resolved one.
                        _hint = (
                            _include_hint
                            if _include_hint
                            and callee_name in _c_ambiguous_names()
                            else "external"
                        )
                        _edge = make_unresolved_edge(
                            "c", current_function.id, callee_name,
                            node.start_point[0] + 1, PASS_ID, run.execution_id,
                            module_hint=_hint,
                        )
                        # INV-nohob: a macro's expansion and a copy into memory
                        # the function does not own are where the walk loses
                        # a value; taint withholds a clean verdict on them.
                        _unfollowed = (
                            "macro_call" if callee_name in visible_macros
                            else "non_local_store" if _c_stores_non_locally(node, source)
                            else None
                        )
                        if _unfollowed is not None:
                            _edge.meta = {**(_edge.meta or {}), "unfollowed_construct": _unfollowed}
                        edges.append(_edge)

                # Callback argument detection: bare identifiers in the
                # argument list that resolve to known functions are likely
                # function pointer callbacks (pthread_create, qsort, signal,
                # atexit, etc.).
                arg_list = node.child_by_field_name("arguments")
                if arg_list:
                    for arg in arg_list.children:
                        if arg.type != "identifier":
                            continue
                        arg_name = node_text(arg, source)
                        # Skip the called function name itself (would
                        # duplicate the direct call edge).
                        if arg_name == callee_name:
                            continue
                        cb_lookup = names.meant(arg_name)
                        if (
                            cb_lookup.symbol is not None
                            and cb_lookup.symbol.id != current_function.id
                        ):
                            edges.append(Edge.create(
                                src=current_function.id,
                                dst=cb_lookup.symbol.id,
                                edge_type="calls",
                                line=node.start_point[0] + 1,
                                resolution_score=_EXACT_MATCH,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="function_pointer_arg",
                                resolved_by=cb_lookup.resolved_by,
                            ))

            stamp_io_mode_from_call(
                edges, _edges_before_call, node, source, "c",
            )
            # WI-lipis: the stream argument's origin, recorded the same way and
            # in the same place as the mode -- once over the edges THIS call
            # produced, keyed on the call node rather than a line, because two
            # calls can share a line.
            _kind = _c_stream_target_kind(node, source)
            if _kind is None:
                # WI-baran: a socket transfer's descriptor, by the family the
                # descriptor was created with -- the same hop, one table over.
                _kind = _c_socket_target_kind(node, source)
            if _kind is not None:
                for _edge in edges[_edges_before_call:]:
                    _edge.meta = dict(_edge.meta or {})
                    _edge.meta["io_target_kind"] = _kind
            if _stands_in and current_function is not None:
                mark_stand_in(edges, _edges_before_call, current_function.id)

        # Explicit function pointer: &process
        elif node.type == "pointer_expression":
            children = node.children
            if children and node_text(children[0], source) == "&":
                ident = next(
                    (c for c in node.children if c.type == "identifier"), None,
                )
                if ident:
                    ref_name = node_text(ident, source)
                    # A file-scope ``&f`` (``int (*g)(void) = &f;``) is anchored
                    # on the file, so a function reached only through a global
                    # pointer does not look dead (META-mino); one in a
                    # definition the analyzer could not name is stood in for,
                    # as a call is.
                    current_function, _stands_in = anchor_in_definitions(
                        node, decl_index, _C_DEFINITIONS,
                        top_level=file_anchor, fallback=file_anchor,
                    )
                    if current_function:
                        lookup_result = names.meant(ref_name)
                        if (
                            lookup_result.symbol is not None
                            and lookup_result.symbol.id != current_function.id
                        ):
                            edges.append(Edge.create(
                                src=current_function.id,
                                dst=lookup_result.symbol.id,
                                edge_type="references",
                                line=node.start_point[0] + 1,
                                resolution_score=_EXACT_MATCH,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="function_pointer",
                            ))
                            if _stands_in:
                                mark_stand_in(edges, len(edges) - 1, current_function.id)

        # META-mino: a function named as a VALUE -- a pointer initialiser
        # (``int (*g)(void) = f;``, at file scope too), an assignment
        # (``h = f;``), a return operand. An initializer-list or designated
        # element is left to the dispatch-table pass below, which already
        # links ``{ f }`` / ``{ .run = f }`` from the table; a call argument is
        # the ``function_pointer_arg`` arm's. A pointer the file calls also
        # gets that call's ``calls`` edge; this one says the function is HELD.
        elif (
            node.type == "identifier"
            and c_family_is_value_operand(node)
            and node.parent is not None
            and node.parent.type not in ("initializer_list", "initializer_pair")
        ):
            ref_name = node_text(node, source)
            lookup_result = names.meant(ref_name)
            # The lookup is the cheap filter: only a name that IS some function
            # pays for the local-declaration walk.
            if lookup_result.symbol is not None:
                if _file_scope_vars is None:
                    _file_scope_vars = c_family_file_scope_variables(tree.root_node, source)
                current_function, _stands_in = anchor_in_definitions(
                    node, decl_index, _C_DEFINITIONS,
                    top_level=file_anchor, fallback=file_anchor,
                )
                if (
                    current_function is not None
                    and lookup_result.symbol.id != current_function.id
                    and not c_family_declares_local(
                        node, ref_name, source, _file_scope_vars,
                    )
                ):
                    edges.append(Edge.create(
                        src=current_function.id,
                        dst=lookup_result.symbol.id,
                        edge_type="references",
                        line=node.start_point[0] + 1,
                        resolution_score=_EXACT_MATCH,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="function_reference",
                    ))
                    if _stands_in:
                        mark_stand_in(edges, len(edges) - 1, current_function.id)

    # Dispatch table detection: function pointers in static array initializers.
    # Pattern: static struct Foo table[] = { { "name", func_ptr }, ... };
    # Identifiers in initializer lists that resolve to known functions
    # become dispatches_to edges, reducing orphan rate for C codebases.
    #
    # After detecting dispatch tables, we also scan function bodies for
    # references to the dispatch table variable (e.g., get_builtin accessing
    # commands[]), creating `references` edges carrying
    # meta.ref_construct='dispatch_table' to complete the chain:
    # cmd_main -> get_builtin -> commands[] -> cmd_add, cmd_commit, ...
    dispatch_tables: dict[str, str] = {}  # variable name -> stable ID
    # WI-dirij: the table each dispatches_to edge starts at, emitted once it
    # holds a function (a data-only array is no node), by the edges' own id.
    emitted_tables: dict[str, Symbol] = {}

    def _table_symbol(declarator: "tree_sitter.Node", name: str) -> NodeId:
        line = declarator.start_point[0] + 1
        table_id = make_symbol_id("c", str(file_path), line, line, name, "variable")
        if table_symbols is not None and table_id not in emitted_tables:
            symbol = Symbol(
                id=table_id,
                name=name,
                kind="variable",
                language="c",
                path=str(file_path),
                span=Span(
                    start_line=line, end_line=line,
                    start_col=declarator.start_point[1], end_col=declarator.end_point[1],
                ),
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                stable_id=_analyzer.compute_stable_id(
                    declarator, kind="variable", name=name,
                    qualified_name=_block_scope(declarator, source, name),
                    file_stable_id=file_stable_id,
                ),
            )
            emitted_tables[table_id] = symbol
            table_symbols.append(symbol)
        return table_id

    for node in iter_tree(tree.root_node):
        if node.type != "init_declarator":
            continue
        # Must be a declaration's declarator (at file scope or in a function body)
        if not node.parent or node.parent.type != "declaration":
            continue  # pragma: no cover - defensive
        # Look for array declarator with initializer list. WI-dirij: through
        # the wrappers an array of function POINTERS adds --
        # ``static int (*cmds[])(int)`` is function_declarator ->
        # parenthesized_declarator -> pointer_declarator -> array_declarator.
        array_decl = None
        init_list = None
        for child in node.children:
            if child.type == "initializer_list":
                init_list = child
            elif array_decl is None:
                array_decl = c_family_array_declarator(child)
        if array_decl is None or init_list is None:
            continue

        # Get the array variable name
        array_name = None
        for child in array_decl.children:
            if child.type == "identifier":
                array_name = node_text(child, source)
                break
        if not array_name:
            continue  # pragma: no cover - defensive

        # Build a stable src ID for the dispatch table (array variable)
        array_line = node.start_point[0] + 1
        array_src_id = make_symbol_id(
            "c", str(file_path), array_line, array_line, array_name, "variable",
        )
        array_node = node

        # Scan nested initializer lists for identifiers that match functions
        seen_funcs: set[str] = set()
        for inner_node in iter_tree(init_list):
            if inner_node.type != "identifier":
                continue
            ident_name = node_text(inner_node, source)
            if ident_name in seen_funcs:
                continue
            # Only link to known function symbols
            lookup_result = names.meant(ident_name)
            if lookup_result.symbol is None:
                continue
            seen_funcs.add(ident_name)
            _table_symbol(array_node, array_name)
            edges.append(Edge.create(
                src=array_src_id,
                dst=lookup_result.symbol.id,
                edge_type="dispatches_to",
                line=inner_node.start_point[0] + 1,
                resolution_score=_EXACT_MATCH,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="dispatch_table_initializer",
            ))

        # Only record tables that actually have function pointer entries
        if seen_funcs:
            dispatch_tables[array_name] = array_src_id

    # Designated initializer function pointer detection:
    # Pattern: static struct ops tcp_ops = { .connect = tcp_connect, ... };
    # Creates edges from the struct variable to each function pointer target.
    for node in iter_tree(tree.root_node):
        if node.type != "initializer_pair":
            continue
        field_des = None
        value_ident = None
        for child in node.children:
            if child.type == "field_designator":
                field_des = child
            elif child.type == "identifier":
                value_ident = child
        if field_des is None or value_ident is None:
            continue
        func_name = node_text(value_ident, source)
        lookup_result = names.meant(func_name)
        if lookup_result.symbol is None:
            continue
        parent = node.parent
        grandparent = parent.parent if parent else None
        if grandparent is None or grandparent.type != "init_declarator":
            continue  # pragma: no cover — valid C has parent init_declarator
        var_name = None
        for child in grandparent.children:
            if child.type == "identifier":
                var_name = node_text(child, source)
                break
        if not var_name:
            continue  # pragma: no cover — init_declarator has identifier
        var_src_id = _table_symbol(grandparent, var_name)
        field_name = node_text(field_des, source).lstrip(".")
        edges.append(Edge.create(
            src=var_src_id,
            dst=lookup_result.symbol.id,
            edge_type="dispatches_to",
            line=value_ident.start_point[0] + 1,
            resolution_score=_EXACT_MATCH,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="designated_init_fptr",
            meta={"field": field_name},
        ))

    # Scan function bodies for references to discovered dispatch table
    # variables, creating `references` edges carrying
    # meta.ref_construct='dispatch_table'.  This connects
    # lookup functions (e.g., get_builtin) to the dispatch table variable,
    # completing the chain from the caller through to the dispatched targets.
    if dispatch_tables:
        for node in iter_tree(tree.root_node):
            if node.type != "function_definition":
                continue
            # Scan function body for dispatch table variable references
            body = node.child_by_field_name("body")
            if body is None:
                continue  # pragma: no cover - defensive
            # The referring function, by the definition's POSITION (INV-midag):
            # by name, a reference in the first of two ``#ifdef`` alternatives
            # would be attributed to the second (WI-saduj). A definition with no
            # symbol is stood in for, as a call in it is (WI-tikop).
            func_sym, _stands_in = _get_enclosing_function(body, decl_index, file_anchor)
            if func_sym is None:  # pragma: no cover - the fallback is the file anchor
                continue
            _edges_before_scan = len(edges)
            seen_tables: set[str] = set()
            for inner in iter_tree(body):
                if inner.type != "identifier":
                    continue
                name = node_text(inner, source)
                if name in dispatch_tables and name not in seen_tables:
                    seen_tables.add(name)
                    # A function referencing a dispatch-table data symbol
                    # (not dispatcher→target) is a canonical 'references'
                    # edge + meta['ref_construct']='dispatch_table'
                    # (ADR-0023 §6, audit-findings 0001; WI-vasik-jofiv).
                    edges.append(Edge.create(
                        src=func_sym.id,
                        dst=dispatch_tables[name],
                        edge_type="references",
                        line=inner.start_point[0] + 1,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="dispatch_table_reference",
                        meta={"ref_construct": "dispatch_table"},
                    ))
            if _stands_in:
                mark_stand_in(edges, _edges_before_scan, func_sym.id)

    return edges


def _analyze_c_file(
    file_path: Path,
    run: AnalysisRun,
) -> tuple[list[Symbol], list[Edge], bool]:
    """Analyze a single C file (legacy single-pass, used for testing).

    Returns (symbols, edges, success).
    """
    parser = _get_c_parser()
    if parser is None:
        return [], [], False

    try:
        source = file_path.read_bytes()
        tree = parser.parse(source)
    except (OSError, IOError):
        return [], [], False

    symbols = _extract_symbols(tree, source, file_path, run)

    # One file: every function is its own file's, linkage does not matter.
    global_symbols: dict[str, Symbol] = {}
    for sym in symbols:
        _c_register(global_symbols, sym, internal=False)
    edges = _extract_edges(tree, source, file_path, run, global_symbols)
    return symbols, edges, True


# Bare-identifier C stdio globals (WI-gotuv; ``_C_STDIO_GLOBALS`` below).
# Map of identifier name to the c.yaml module under which the matching
# ``attributes:`` entry lives. These are extern ``FILE *`` declared in
# ``<stdio.h>`` — they are referenced in code as bare identifiers
# (``fprintf(stdout, ...)``), never as a member-expression.  The
# ``emit_module_attribute_refs`` helper (WI-gapam) only matches member /
# scoped shapes and so will not produce edges for these.  This module emits
# ``module_attr_ref`` edges for non-shadowed references, which then get
# tagged as ``ipc_send`` / ``ipc_recv`` by ``io_boundary.tag_io_boundaries``
# against the ``attributes:`` entries in ``io_primitives/c.yaml``.
#: Which ARGUMENT of a stdio read carries the ``FILE *``.
#:
#: ``c.yaml`` declares these reads under BOTH ``fs_read`` and ``ipc_recv``,
#: because the boundary is a property of the stream argument (INV-bagok /
#: INV-zumin class (b)); a call whose stream origin is not recovered abstains
#: to ``fs_read``, the DEFAULT. This table is how a call site selects the
#: row. (WI-lipis)
#:
#: THE INDEX IS PER FUNCTION and reading the wrong one silently classifies some
#: other argument as the stream -- ``fread(buf, 1, n, stdin)`` puts it fourth
#: while ``fscanf(stdin, ...)`` puts it first, and a single "last argument" rule
#: would get ``fscanf`` wrong in the direction that INVENTS a crossing.
_C_STREAM_ARG_INDEX: dict[str, int] = {
    # POSIX getline(&buf, &n, stream) takes its stream THIRD, exactly as fgets
    # does (WI-bapuk).
    "getline": 2,
    "fgets": 2,
    "fscanf": 0,
    "fread": 3,
    "getc": 0,
    "fgetc": 0,
}

#: Standard streams. A read here crosses ``ipc_recv`` via ``std_stream``.
_C_STD_STREAMS: frozenset[str] = frozenset({"stdin", "stdout", "stderr"})

#: Calls that produce a ``FILE *`` over a PATH. ``fdopen`` is deliberately
#: absent: it takes a descriptor whose nature was established wherever that
#: descriptor came from, which is INV-vaduk's whole point, so classifying it
#: here would assert a filesystem read over a socket.
_C_PATH_STREAM_PRODUCERS: tuple[str, ...] = ("fopen", "freopen")

#: Calls that produce a ``FILE *`` over a PIPE TO A CHILD PROCESS (WI-kanor).
#: ``popen`` returns a handle the child fills, and a read through it returns
#: bytes the far side chose (ADR-0049 ruling 1), so the read -- not the launch --
#: is where the crossing is represented. ``pipe`` reads as ``ipc_recv``, the kind
#: go's ``cmd.StdoutPipe()`` already takes (WI-suhug).
_C_PIPE_STREAM_PRODUCERS: tuple[str, ...] = ("popen",)


def _c_declarator_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The identifier a (possibly pointer/array) declarator declares."""
    current = node
    while True:
        if current.type == "identifier":
            return node_text(current, source)
        nxt = current.child_by_field_name("declarator")
        if nxt is None:
            return None
        current = nxt


def _c_enclosing_body(
    node: "tree_sitter.Node",
) -> Optional["tree_sitter.Node"]:
    """The body of the ``function_definition`` containing *node*, if any."""
    current = node.parent
    while current is not None:
        if current.type == "function_definition":
            return current.child_by_field_name("body")
        current = current.parent
    return None


def _c_classify_stream_text(text: str) -> Optional[str]:
    """``io_target_kind`` for an expression that produces a ``FILE *``.

    ONE PLACE, so an inline ``fgets(b, 8, fopen(p, "r"))`` and a resolved
    binding cannot drift into disagreeing about what ``fopen`` is -- the same
    reason ``_go_classify_handle_text`` is one place.
    """
    stripped = text.strip()
    if stripped in _C_STD_STREAMS:
        return "std_stream"
    head = stripped.split("(", 1)[0].strip()
    if head in _C_PATH_STREAM_PRODUCERS and "(" in stripped:
        return "host_path"
    if head in _C_PIPE_STREAM_PRODUCERS and "(" in stripped:
        return "pipe"
    return None


def _c_binding_rhs(
    node: "tree_sitter.Node", source: bytes, name: str,
) -> Optional[str]:
    """Text of the LAST binding of *name* at or above *node*'s line.

    Deliberately smaller than a reaching-def solver and its answers are a
    SUBSET of one: the enclosing function only, textual line order only, no
    branch or loop reasoning. The analyzer runs before any DDG exists, so the
    alternative is not "use the solver" but "answer nothing".

    ORDER IS THE POINT. A scan taking the last match in the FILE would read a
    rebinding BELOW the call as if it reached it; one taking the first would
    miss a rebinding above it. Both are pinned by tests.
    """
    body = _c_enclosing_body(node)
    if body is None:
        return None
    use_line = node.start_point[0]
    best_line = -1
    best_text: Optional[str] = None
    stack = [body]
    while stack:
        current = stack.pop()
        stack.extend(current.children)
        if current.type not in ("init_declarator", "assignment_expression"):
            continue
        if current.start_point[0] > use_line or current.start_point[0] < best_line:
            continue
        left = current.child_by_field_name(
            "declarator",
        ) or current.child_by_field_name("left")
        right = current.child_by_field_name(
            "value",
        ) or current.child_by_field_name("right")
        if left is None or right is None:  # pragma: no cover - see below
            # DEFENSIVE. tree-sitter-c gives ``init_declarator`` both a
            # ``declarator`` and a ``value``, and ``assignment_expression``
            # both a ``left`` and a ``right``, on every shape reachable here --
            # including the malformed ones (``int a = ;`` still yields two
            # fields). Kept because a field lookup that can return None must be
            # handled where it is read, and marked because no C source can
            # exercise it.
            continue
        if _c_declarator_name(left, source) != name:
            continue
        best_line = current.start_point[0]
        best_text = node_text(right, source).strip()
    return best_text


def _c_stream_target_kind(
    call_node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """``io_target_kind`` for a stdio read call, or None to stay silent.

    Returns None for everything not provable -- a parameter, a value from a
    function this file does not bind. A ``popen`` pipe is provable (``pipe``).
    INV-zumin's ruling is that a call site gets ONE answer or NONE, and an
    unstamped edge keeps the catalogue's default classification
    (``read_boundary_for_target_kind`` answers ``known=False``).
    """
    func_node = call_node.child_by_field_name("function")
    if func_node is None or func_node.type != "identifier":
        return None
    index = _C_STREAM_ARG_INDEX.get(node_text(func_node, source))
    if index is None:
        return None
    args = call_node.child_by_field_name("arguments")
    if args is None:  # pragma: no cover - a call always carries arguments
        return None
    actual = [c for c in args.children if c.is_named]
    if index >= len(actual):
        return None
    arg_text = node_text(actual[index], source)
    direct = _c_classify_stream_text(arg_text)
    if direct is not None:
        return direct
    bare = arg_text.strip()
    if not bare.isidentifier():
        return None
    rhs = _c_binding_rhs(call_node, source, bare)
    return None if rhs is None else _c_classify_stream_text(rhs)


#: Which ARGUMENT of a socket transfer carries the descriptor (WI-baran).
#:
#: All six take it FIRST, unlike the stdio table above, and the table keeps
#: that table's shape anyway so the two lookups read alike and a seventh
#: name with a different position has a place to go. ``connect`` is absent
#: on purpose: it transmits nothing but the connection (ADR-0049's deferred
#: shape) and stays single-rowed in ``c.yaml``.
_C_SOCKET_FD_INDEX: dict[str, int] = {
    "send": 0, "sendto": 0, "sendmsg": 0,
    "recv": 0, "recvfrom": 0, "recvmsg": 0,
}

#: Address families whose endpoint is ANOTHER PROCESS on this host (a
#: ``pipe`` target kind: ``ipc_send`` / ``ipc_recv``) ...
_C_LOCAL_SOCKET_FAMILIES: frozenset[str] = frozenset({
    "AF_UNIX", "AF_LOCAL", "PF_UNIX", "PF_LOCAL",
})
#: ... and whose endpoint is THE NETWORK (``net_stream``). Everything else --
#: ``PF_NETLINK`` and ``PF_PACKET`` talk to the kernel, ``AF_VSOCK`` to a
#: hypervisor, a variable to nobody the analyzer can name -- is neither, and
#: a call over it stamps nothing rather than guessing: INV-zumin's one answer
#: or none, and the catalogue's ``abstains_to`` row gives the default answer.
_C_NETWORK_SOCKET_FAMILIES: frozenset[str] = frozenset({
    "AF_INET", "AF_INET6", "PF_INET", "PF_INET6",
})

#: Calls whose RESULT is a connected descriptor of the LISTENER's family.
_C_ACCEPTORS: frozenset[str] = frozenset({"accept", "accept4"})


def _c_call_head_and_first_arg(text: str) -> Optional[tuple[str, str]]:
    """``("socket", "AF_UNIX")`` for ``socket(AF_UNIX, SOCK_STREAM, 0)``; None
    when *text* is not a plain ``identifier(...)`` call.

    Only the FIRST argument is cut out, at depth zero, so ``socket(PF_PACKET,
    SOCK_RAW, htons(ETH_P_ALL))`` yields ``PF_PACKET`` and not the ``htons``
    call's inside.
    """
    stripped = text.strip()
    open_idx = stripped.find("(")
    if open_idx <= 0 or not stripped.endswith(")"):
        return None
    head = stripped[:open_idx].strip()
    if not head.isidentifier():
        return None
    depth = 0
    first: list[str] = []
    for ch in stripped[open_idx + 1:-1]:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            break
        first.append(ch)
    return head, "".join(first).strip()


def _c_socketpair_binds(
    call_node: "tree_sitter.Node", source: bytes, name: str,
) -> bool:
    """Whether a ``socketpair(.., .., .., name)`` call precedes *call_node* in
    its function.

    ``socketpair`` fills an ARRAY through its fourth argument, so the pair is
    never the value of an assignment and :func:`_c_binding_rhs` cannot see
    it; the call itself is the binding. Textual line order, enclosing
    function only, the same limits as the helper it stands beside.
    """
    body = _c_enclosing_body(call_node)
    if body is None:
        return False
    use_line = call_node.start_point[0]
    stack = [body]
    while stack:
        current = stack.pop()
        stack.extend(current.children)
        if current.type != "call_expression" or current.start_point[0] >= use_line:
            continue
        func = current.child_by_field_name("function")
        args = current.child_by_field_name("arguments")
        if func is None or args is None or node_text(func, source) != "socketpair":
            continue
        actual = [c for c in args.children if c.is_named]
        if len(actual) >= 4 and node_text(actual[3], source).strip() == name:
            return True
    return False


def _c_classify_socket_text(
    text: str, call_node: "tree_sitter.Node", source: bytes, depth: int,
) -> Optional[str]:
    """``io_target_kind`` for an expression that PRODUCES a socket descriptor.

    ``socket(FAMILY, ..)`` answers from the family alone. ``accept(l, ..)`` /
    ``accept4`` answer with the family of ``l`` -- one more hop through
    :func:`_c_socket_kind_of_expression`, and only from depth zero, so an
    accept of an accept is not chased. ONE PLACE, for the reason
    :func:`_c_classify_stream_text` is: an inline producer and a resolved
    binding cannot drift into disagreeing about what ``socket`` is.
    """
    parsed = _c_call_head_and_first_arg(text)
    if parsed is None:
        return None
    head, first = parsed
    if head == "socket":
        if first in _C_LOCAL_SOCKET_FAMILIES:
            return "pipe"
        if first in _C_NETWORK_SOCKET_FAMILIES:
            return "net_stream"
        return None
    if head in _C_ACCEPTORS and depth == 0:
        return _c_socket_kind_of_expression(first, call_node, source, depth=1)
    return None


def _c_socket_kind_of_expression(
    arg_text: str, call_node: "tree_sitter.Node", source: bytes, depth: int = 0,
) -> Optional[str]:
    """``io_target_kind`` for a descriptor-valued expression at *call_node*.

    Inline producer first; then ``sv[0]`` / ``sv[1]`` against a preceding
    ``socketpair(.., sv)``; then a bare identifier through its last binding.
    Anything else -- a parameter, a struct field, an arithmetic expression --
    is None, and None is an answer (the ``abstains_to`` row).
    """
    direct = _c_classify_socket_text(arg_text, call_node, source, depth)
    if direct is not None:
        return direct
    bare = arg_text.strip()
    element = re.fullmatch(r"(\w+)\[[01]\]", bare)
    if element is not None:
        return "pipe" if _c_socketpair_binds(call_node, source, element.group(1)) else None
    if not bare.isidentifier():
        return None
    rhs = _c_binding_rhs(call_node, source, bare)
    return None if rhs is None else _c_classify_socket_text(rhs, call_node, source, depth)


def _c_socket_target_kind(
    call_node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """``io_target_kind`` for a socket send/recv call, or None to stay silent.

    Where the descriptor was created decides the boundary -- INV-vaduk's
    rule for ``unistd.read`` / ``write``, applied one hop back through the
    descriptor variable (a bare identifier or a ``socketpair`` element) --
    and where it cannot be recovered (a parameter, a struct field) the call
    stamps nothing and keeps the catalogue's classification (``c.yaml``
    declares ``abstains_to: net_*``). (WI-baran)
    """
    func_node = call_node.child_by_field_name("function")
    if func_node is None or func_node.type != "identifier":
        return None
    index = _C_SOCKET_FD_INDEX.get(node_text(func_node, source))
    if index is None:
        return None
    args = call_node.child_by_field_name("arguments")
    if args is None:  # pragma: no cover - a call always carries arguments
        return None
    actual = [c for c in args.children if c.is_named]
    if index >= len(actual):
        return None
    return _c_socket_kind_of_expression(node_text(actual[index], source), call_node, source)


_C_STDIO_GLOBALS: dict[str, str] = {
    "stdout": "stdio",
    "stderr": "stdio",
    "stdin": "stdio",
}


def _terminal_declarator_name(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """Walk ``declarator`` field children down to the terminal identifier.

    Tree-sitter-c nests declarators: ``int *foo[3]`` parses as
    ``declaration → init_declarator → array_declarator →
    pointer_declarator → identifier``.  Each non-terminal level carries
    its inner declarator under the ``declarator`` field.  Walk that
    field repeatedly until it returns ``None``, then read the terminal
    node — which is normally an ``identifier``.  Returns ``None`` for
    declaration shapes whose terminal node isn't an identifier
    (function pointers, abstract declarators, etc.).
    """
    cur = node
    while True:
        nxt = cur.child_by_field_name("declarator")
        if nxt is None:
            break
        cur = nxt
    if cur.type == "identifier":
        return node_text(cur, source)
    return None  # pragma: no cover -- abstract / function-pointer declarators


def _emit_stdio_identifier_refs(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    run: AnalysisRun,
    edges_out: list[Edge],
) -> None:
    """Emit ``module_attr_ref`` edges for non-shadowed bare references to
    well-known C stdio globals (``stdout`` / ``stderr`` / ``stdin``).

    Pairs with ``c.yaml``'s ``attributes:`` entries under ``ipc_send`` /
    ``ipc_recv``.  ``io_boundary.tag_io_boundaries`` already handles the
    matching — this just produces the edges to be tagged.

    Skips identifier references that are shadowed by a local declaration
    or parameter of the same name in the enclosing function (or by a
    file-scope declaration when the reference is at top level), so a
    function with ``FILE *stdout = NULL;`` doesn't produce a false
    positive.

    The edge dst format matches the WI-gapam convention used by
    Go / JS / Java / Rust:
    ``c:stdio:0-0:stdio.<name>:attribute``.  Confidence 0.85,
    evidence_type ``module_identifier_reference``.  Caller src is the
    file-level pseudo-symbol (``make_file_id``).
    """
    root = tree.root_node
    file_id = make_file_id("c", str(file_path))
    func_kinds = {"function_definition"}
    decl_kinds = {"declaration", "parameter_declaration"}

    # Pre-pass: collect names declared locally that shadow stdio globals.
    # Key = enclosing function node id, or None for file-scope declarations.
    shadows: dict[Optional[int], set[str]] = {None: set()}
    for node, ctx in iter_tree_with_context(root, func_kinds):
        if node.type not in decl_kinds:
            continue
        name = _terminal_declarator_name(node, source)
        if name is None:
            continue
        if name not in _C_STDIO_GLOBALS:
            continue
        ctx_key: Optional[int] = ctx.id if ctx is not None else None
        shadows.setdefault(ctx_key, set()).add(name)

    file_scope_shadows = shadows[None]

    # Main pass: emit for unshadowed identifier references.
    for node, ctx in iter_tree_with_context(root, func_kinds):
        if node.type != "identifier":
            continue
        name = node_text(node, source)
        if name not in _C_STDIO_GLOBALS:
            continue
        if name in file_scope_shadows:
            continue
        if ctx is not None and name in shadows.get(ctx.id, set()):
            continue
        module = _C_STDIO_GLOBALS[name]
        qname = f"{module}.{name}"
        edges_out.append(Edge.create(
            src=file_id,
            dst=f"c:{module}:0-0:{qname}:attribute",
            edge_type="module_attr_ref",
            line=node.start_point[0] + 1,
            evidence_type="module_identifier_reference",
            origin=PASS_ID,
            origin_run_id=run.execution_id,
        ))


class CAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based C analyzer.

    Uses tree-sitter-c to parse C files and extract functions, structs, enums,
    typedefs, and call edges, in the base two-pass loop, which may run each
    pass in forked workers. File discovery takes only the .h files
    ``header_owner`` gives to C (avoids duplicates with the C++ and ObjC
    analyzers). Overrides ``register_symbol`` to record
    each function for the name rule (``_c_register``), with the linkage pass 1
    read for it; a prototype is recorded apart from a definition and is
    asked only when the name finds no definition.
    """

    lang = "c"
    file_patterns: ClassVar[list[str]] = ["*.h", "*.c"]
    grammar_module = "tree_sitter_c"
    #: WI-dirij: the current file's dispatch-table variables, filled by Pass 2
    #: (``analyze`` sets a list per file; None collects nothing).
    _table_symbols: Optional[list[Symbol]] = None
    #: INV-zikul: the run's include graph, live only inside ``analyze()``.
    _include_closure: Optional[IncludeClosure] = None
    #: INV-nohob: each analysed function's pass-1 facts, by symbol id.
    _function_facts: Optional[dict[str, tuple[bool, Optional[int]]]] = None
    #: Ids of the ``static`` functions (internal linkage), live between
    #: pass 1 and the registry it feeds.
    _internal_linkage: Optional[set[str]] = None

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """Extract symbols from a single C file."""
        analysis = FileAnalysis()
        # File-identity anchor (WI-bokab, v7) from the repo-relative ``rel_path``
        # (NOT the absolute ``file_path``). Folded into compute_stable_id's
        # containing slot so same-(kind, name) symbols in different files hash
        # distinctly. Reuses the base ``_file_anchor`` helper.
        symbols = _extract_symbols(
            tree, source, file_path, run,
            node_for_symbol=analysis.node_for_symbol,
            file_stable_id=self._file_anchor(rel_path),
        )
        analysis.symbols = symbols
        for sym in symbols:
            analysis.symbol_by_name[sym.name] = sym
        # INV-nohob: what the call sites into each function need (pass 2),
        # and the lines where each one stores into memory it does not own.
        by_id: dict[str, Symbol] = {s.id: s for s in symbols}
        for sym_id, node in analysis.node_for_symbol.items():
            if node.type == "function_definition":
                if self._function_facts is not None:
                    self._function_facts[sym_id] = _c_function_facts(node, source)
                if self._internal_linkage is not None and c_family_is_static(node, source):
                    self._internal_linkage.add(sym_id)
                stores = _c_non_local_store_lines(node, source)
                if stores and sym_id in by_id:
                    by_id[sym_id].meta = {
                        **(by_id[sym_id].meta or {}),
                        "non_local_store_lines": stores,
                    }
        return analysis

    def register_symbol(
        self,
        symbol: Symbol,
        global_symbols: dict,
    ) -> None:
        """Record a function for the name rule (``_c_register``), with the
        linkage pass 1 read for it."""
        _c_register(
            global_symbols, symbol,
            internal=symbol.id in (self._internal_linkage or ()),
        )

    def extract_edges_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict,
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> list[Edge]:
        """Extract call edges from a single C file."""
        edges = _extract_edges(
            tree, source, file_path, run, global_symbols,
            local_symbols=local_symbols,
            file_symbols=self.file_symbols(local_symbols),
            table_symbols=self._table_symbols,
            file_stable_id=self._file_anchor(rel_path),
            include_closure=self._include_closure,
            function_facts=self._function_facts,
        )
        _emit_stdio_identifier_refs(tree, source, file_path, run, edges)
        return edges

    #: Pass 1 of a file only adds to the run's function facts and its set of
    #: ``static`` functions, so it may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads what :meth:`pass2_facts` returns; it may run in forked
    #: workers.
    declares_pass2_facts: ClassVar[bool] = True

    #: Live only inside ``analyze()``: the repository root, each file's
    #: table for the linkers, the files' dispatch-table symbols (by file, in
    #: file order) and the ids of the functions a library's headers export.
    _repo_root: Optional[Path] = None
    _import_scopes: Optional[dict[str, ImportScope]] = None
    _file_tables: Optional[list[tuple[str, list[Symbol]]]] = None
    _exported_ids: Optional[set[str]] = None

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """The base two-pass loop (so its passes can run in forked workers),
        with the run's state set up around it.

        Pass 1 adds each function's facts (``_c_function_facts``) and the ids
        of the ``static`` ones to the run (:meth:`fresh_pass1_state`,
        :meth:`merge_pass1_state`); the registry reads the second. Pass 2
        reads both and the include graph (:meth:`pass2_facts`), and leaves
        per file its table for the linkers, its dispatch-table symbols and
        the functions a library's headers export (:class:`_CFileEffects`),
        merged in file order. :meth:`post_process` places each file's table
        symbols after the file's own and drops declarations that a
        definition replaces.
        """
        self._repo_root = repo_root
        self._function_facts = {}
        self._internal_linkage = set()
        # INV-zikul: one include graph per run, so each header is read once.
        self._include_closure = IncludeClosure(repo_root)
        self._import_scopes = {}
        self._file_tables = []
        self._exported_ids = set()
        try:
            result = super().analyze(repo_root, max_files)
            result.import_scopes = self._import_scopes
            return result
        finally:
            self._repo_root = None
            self._function_facts = None
            self._internal_linkage = None
            self._include_closure = None
            self._import_scopes = None
            self._file_tables = None
            self._exported_ids = None
            self._table_symbols = None

    def _find_source_files(self, repo_root: Path) -> Iterator[Path]:
        """``find_c_files``: only the headers ``header_owner`` gives to C,
        then the sources."""
        return find_c_files(repo_root)

    def fresh_pass1_state(self) -> tuple[dict[str, tuple[bool, Optional[int]]], set[str]]:
        self._function_facts = {}
        self._internal_linkage = set()
        return self._function_facts, self._internal_linkage

    def merge_pass1_state(
        self, state: tuple[dict[str, tuple[bool, Optional[int]]], set[str]],
    ) -> None:
        facts, statics = state
        assert self._function_facts is not None and self._internal_linkage is not None
        self._function_facts.update(facts)
        self._internal_linkage.update(statics)

    def pass2_facts(self) -> "_CPass2Facts":
        assert self._include_closure is not None and self._function_facts is not None
        assert self._repo_root is not None and self._internal_linkage is not None
        return _CPass2Facts(
            self._repo_root, self._include_closure, self._function_facts,
            self._internal_linkage,
        )

    def extract_file_edges(
        self,
        facts: "_CPass2Facts",
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict[str, Symbol],
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> tuple[list[Edge], "_CFileEffects"]:
        """Pass 2 of one C file: its table for the linkers, the functions
        its library's headers export, then its edges and dispatch tables."""
        reached = facts.include_closure.reached(file_path, source)
        file_scope = _c_file_table(reached, facts.repo_root)
        # A definition its library declares with an export macro is
        # public API (``include_closure``, EXPORTED FUNCTIONS). ``static``
        # is internal linkage, whatever a header says of the name.
        exported = facts.include_closure.exported_functions(file_path, source, reached)
        exported_ids: list[str] = []
        for symbol in (self._current_file_symbols or ()) if exported else ():
            if (
                symbol.kind == "function"
                and symbol.name in exported
                and "declaration" not in symbol.modifiers
                and symbol.id not in facts.internal_linkage
            ):
                symbol.is_exported = True
                exported_ids.append(symbol.id)
        self._table_symbols = []
        try:
            edges = self.extract_edges_from_file(
                tree, source, file_path, rel_path, local_symbols, global_symbols,
                run, import_aliases, resolver,
            )
            tables = self._table_symbols
        finally:
            self._table_symbols = None
        return edges, _CFileEffects(rel_path, str(file_path), file_scope, tables, exported_ids)

    def merge_file_effects(self, facts: "_CPass2Facts", effects: "_CFileEffects") -> None:
        assert self._import_scopes is not None and self._file_tables is not None
        assert self._exported_ids is not None
        self._import_scopes[effects.rel_path] = effects.file_scope
        self._file_tables.append((effects.path, effects.table_symbols))
        self._exported_ids.update(effects.exported_ids)

    def post_process(
        self,
        symbols: list[Symbol],
        edges: list[Edge],
        usage_contexts: list[UsageContext],
        run: AnalysisRun,
    ) -> tuple[list[Symbol], list[Edge], list[UsageContext]]:
        """Mark what libraries export, put each file's dispatch-table
        symbols right after the file's own (where a serial Pass 2 appended
        them), then drop each declaration-only function a definition of
        the same name replaces, pointing its edges at the definition.
        Declarations in headers would otherwise be orphan nodes, since
        calls resolve to the definition."""
        exported_ids = self._exported_ids or set()
        for symbol in symbols:
            if symbol.id in exported_ids:
                symbol.is_exported = True
        all_symbols = _with_file_tables(symbols, self._file_tables or [])

        definition_by_name: dict[str, Symbol] = {}
        for sym in all_symbols:
            if sym.kind == "function" and "declaration" not in sym.modifiers:
                definition_by_name[sym.name] = sym

        # Build a remap table: declaration ID → definition ID.
        id_remap: dict[str, NodeId] = {}
        kept: list[Symbol] = []
        for sym in all_symbols:
            if (
                sym.kind == "function"
                and "declaration" in sym.modifiers
                and sym.name in definition_by_name
            ):
                id_remap[sym.id] = definition_by_name[sym.name].id
            else:
                kept.append(sym)

        # Rewrite edge src/dst that reference removed declaration IDs
        if id_remap:
            edges = _remap_edge_ids(edges, id_remap)
        return kept, edges, usage_contexts


class _CPass2Facts(NamedTuple):
    """What Pass 2 of a C file reads besides the symbol registry."""

    repo_root: Path
    include_closure: IncludeClosure
    function_facts: dict[str, tuple[bool, Optional[int]]]
    internal_linkage: set[str]


class _CFileEffects(NamedTuple):
    """What Pass 2 of one C file leaves for the run (merged in file order)."""

    rel_path: str
    path: str  # the file's ``Symbol.path``
    file_scope: ImportScope
    table_symbols: list[Symbol]
    exported_ids: list[str]


def _with_file_tables(
    symbols: list[Symbol], file_tables: list[tuple[str, list[Symbol]]],
) -> list[Symbol]:
    """``symbols`` (each file's in one run, files in Pass-2 order) with each
    file's dispatch-table symbols inserted after the file's own: where a
    serial Pass 2 appended them. ``file_tables`` holds one entry per file
    whose Pass 2 finished, in the same order. A file with tables and no
    symbol of its own gets them before the next file's symbols."""
    order = {path: index for index, (path, _) in enumerate(file_tables)}
    out: list[Symbol] = []
    flushed = 0

    def flush(upto: int) -> None:
        nonlocal flushed
        while flushed < upto:
            out.extend(file_tables[flushed][1])
            flushed += 1

    previous: Optional[str] = None
    for symbol in symbols:
        if symbol.path != previous:
            if previous in order:
                flush(order[previous] + 1)
            if symbol.path in order:
                flush(order[symbol.path])
            previous = symbol.path
        out.append(symbol)
    flush(len(file_tables))
    return out


_analyzer = CAnalyzer()


def is_c_tree_sitter_available() -> bool:
    """Check if tree-sitter and C grammar are available."""
    return _analyzer._check_grammar_available()


@register_analyzer("c", capture_symbols_as="c", find_files=find_c_files)
def analyze_c(repo_root: Path) -> AnalysisResult:
    """Analyze all C files in a repository.

    Uses a two-pass approach:
    1. Parse all files and extract symbols into global registry
    2. Detect calls and resolve against global symbol registry

    Returns a AnalysisResult with symbols, edges, and provenance.
    If tree-sitter-c is not available, warns and returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
