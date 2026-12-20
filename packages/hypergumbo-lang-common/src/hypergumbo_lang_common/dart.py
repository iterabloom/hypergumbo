# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dart/Flutter analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse Dart files and extract:
- Class declarations (including abstract classes)
- Function declarations (top-level and methods)
- Constructor declarations (named and unnamed)
- Getter and setter declarations
- Enum declarations
- Mixin declarations
- Extension declarations
- Typedefs (``typedef F = ...`` and ``typedef int F(int x)``; kind
  ``type_alias``)
- Field declarations (class/mixin/extension/enum-body values; WI-jusus)
- Top-level variable declarations (module constants/state; WI-jusus)
- Import and export statements
- Function call relationships
- Inheritance edges from the ``extends`` / ``implements`` / ``with`` / mixin
  ``on`` clauses of classes, mixins and enums (WI-lahub)

If tree-sitter with Dart support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract classes, functions, methods, constructors, getters,
   setters, enums, mixins, extensions, typedefs, fields, top-level variables;
   record each type's heritage clauses, and each file's directives,
   top-level declarations and import table
2. Pass 2: Detect calls, imports and instantiations, every call shape read by
   one reader (``_DartCalls``) on Dart's own scoping rule, written out in the
   "Calls" block below (ADR-0064): a local function, a method the enclosing
   type declares, a function of the caller's library and a construction
   whose class the library declares or an import names are bound; every
   other call is an unresolved edge with the facts in hand (the receiver's
   written type, the qualifier, the enclosing class, ``super``, the argument
   count), for the shared linkers, which read the file's table. No name is
   looked up among the run's declarations.
3. post_process: resolve the heritage clauses over every class and mixin of the
   run into ``extends`` / ``implements`` / ``includes`` edges. The analyzer
   labels these itself rather than leaving them to the shared inheritance
   linker: Dart has no interface kind, so only the clause separates
   ``extends`` from ``implements`` (see the "Inheritance" block below). A
   part file is given its library's table.

Identity (WI-tusad): functions and methods hash their normalized signature
(``make_typed_stable_id``). Constructors, getters, setters, mixins and
extensions record no signature; they take the same formula with an empty one,
over the owner-qualified name (``Mod.Mod.named``). Before, they computed none
and rode the backstop floor key (kind, file, name). A typedef records no
signature either and hashes its name alone, as Dart has no overloading
(``_UNSIGNED_PRODUCER_KINDS``). A function declared by a
bare ``function_signature`` (top level, or local to another function's body)
hashes its full scope chain (``_dart_scope``; INV-fabih), so a local function
in two functions no longer ties; the top-level ones keep their values. A
constructor's body labels that chain by the constructor's whole name
(``C.a``), a setter's by ``p=`` and an operator's by ``operator +``
(``_dart_member_label``), so the locals of two named constructors, of a
getter and its setter, or of two operators do not tie (they did until
scheme v19, WI-finam).

The hashed signature text writes every type. A function's return type is its
source text, whatever node kind spells it (``List<int>``, ``int?``,
``p.Foo``, ``int Function(int)``, ``(int, String)``, ``Function``); before,
it was the first ``type_identifier`` only, so ``List<int> f()`` and
``List<String> f()`` hashed one text. A field's type is the whole run of type
nodes before its name (it was a lone ``type_identifier``; ``String?``,
``List<T>``, function and record types hashed the empty text).

The hashed text holds types and the names a caller writes, and is read
from the syntax tree (``_dart_hashed_signature``), one parameter at a time:
each parameter's annotations, modifiers and type, with every positional
parameter name in it left out
(its own; an untyped ``x`` reads ``dynamic``; the names inside a function
type, ``void Function(int n)`` -> ``void Function(int)``, at any depth and
in a return or field type too); an old-style function-typed parameter as the
function type it declares (``int g(int a)`` -> ``int Function(int)``); a
named or optional group as its bracket, its parameters and its closing
bracket; a default value left out, value and presence. The parameters are
joined by ``,`` and the return type follows. A type's library prefix is
stripped as the types-first family's shared rule strips it, with two
exceptions. Where that strip would cut at a dot inside a function or record
type (``int Function(p.A)`` -> ``A)``), the type is written as is. Where it
would take a modifier with the prefix (``required p.Foo`` -> ``Foo``), the
modifiers are set aside, the type's prefix is stripped, and the modifiers are
written back in front of it (``required Foo``). Until scheme v16 the text
was the displayed signature put through the shared rule, which drops each comma-separated piece's last word: in a
``[int c, String? d]`` group it kept ``c`` and lost the ``]`` (``[`` is a
bracket to the split, so the group was one piece), a named group lost its
``}``, function-type parameter names and an untyped parameter's name were
hashed, and a bracket inside an annotation's string (``@A("x)")``)
unbalanced the split. A default value is still DISPLAYED, written ``...``
whole (``_dart_group_text`` reads it from the tree).

A NAMED parameter is hashed with its name, as ``name:Type`` (stable-id v17):
``void f({required int count})`` -> ``({count:required int})``, and inside
a function type ``void Function({int z})`` -> ``void Function({z:int})``.
A caller writes that name (``f(count: 1)``), so renaming it changes the API,
as renaming a Swift argument label does, and both go through the shared
``labelled_parameter`` so they are spelled alike. Until v17 the names were
left out, and ``f({int a})`` / ``f({int b})`` shared an id. Left as they
were: modifiers that are not types (``final``, ``covariant``, ``const``) and
annotations stay in the text, and a record type's positional field names
too. A constructor hashes no parameter at all (see "Identity" above).

SHAPES (spec §6 ``shape_id``; WI-gifak decisions D5, D8). No one node spans a
Dart callable: the grammar gives its head (``function_signature``, or the
``method_signature`` holding a method's, an accessor's, a constructor's or an
operator's) and its ``function_body`` as SIBLINGS. Each callable hands that
run, head then body, to the shared shape step (``FileAnalysis.add_symbol``'s
``shape_from``; ``_dart_body_run``), so its shape covers the parameters and
the body: the body alone would put two callables differing only in their
parameters in one cluster. A declaration with no body of its own (``Mod();``,
an abstract or ``external`` member, a redirecting constructor, a constructor
with only an initializer list) gets no shape. A class, mixin, extension or
enum is shaped from its declaration node. The node is handed over as
``shape_from`` only: docstrings keep coming from the base class's position
match, as before.

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Dart-specific
extraction logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack for Dart grammar
- Two-pass allows cross-file call resolution
- Same pattern as other tree-sitter analyzers for consistency

Dart-Specific Considerations
----------------------------
- Dart has classes, mixins, extensions, and enums
- Methods are always inside the body of a class, mixin, extension, enum or
  extension type
- Constructors can be named (User.guest) or unnamed (User)
- Import/export statements have various forms:
  - import 'dart:io';
  - import 'package:flutter/material.dart';
  - import 'local.dart';
  - export 'src/models.dart';
  - import 'package:foo/foo.dart' show Bar;

AST Structure Notes
-------------------
- method_signature contains function_signature (for regular methods)
  or getter_signature/setter_signature (for accessors)
- function_signature and function_body are siblings at the same level
- Imports: import_or_export > library_import > import_specification >
  configurable_uri > uri > string_literal
- A postfix expression is a run of SIBLINGS: its head (an identifier,
  ``this``, ``super``, a ``new`` expression...), then one ``selector`` per
  ``.m`` / ``?.m`` / ``!`` / ``(args)``; a call is a selector holding an
  ``argument_part``, read wherever it stands (a statement, an initializer, a
  ``return``, an argument, an interpolation)

IMPORTED TYPE NAMES (stable-id scheme v17, WI-palus). Every type a typed
stable id hashes is written through the file's prefixed imports and ``show`` lists
(``_dart_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Final, Iterable, Iterator, NamedTuple, Optional

from hypergumbo_core.discovery import find_files
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import Edge, NodeId, Span, Symbol, make_pass_id
from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.base import (
    LABEL_SEPARATOR,
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    layout_free,
    enclosing_declared_symbol,
    find_child_by_type,
    iter_tree,
    labelled_parameter,
    make_file_id,
    make_file_stable_id,
    make_symbol_id,
    make_typed_stable_id,
    make_unresolved_edge,
    make_variable_stable_id,
    node_text,
    symbol_declared_by,
    symbols_at,
    visibility_from_modifiers,
    declares_async,
    FileTypeNames,
    canonical_type_names,
    file_type_names,
    normalize_type,
    resolving_type_names,
    ShapeSource,
)
from hypergumbo_core.own_member import own_members
from hypergumbo_core.paths import normalize_path
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.var_scope import ScopedVarTypes
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity

from hypergumbo_core.symbol_indexes import SymbolByName
from hypergumbo_core.type_visibility import declaring_files

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun, UsageContext
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("dart")

#: Kinds that record no signature yet mint the producer stable_id over their
#: owner-qualified name (WI-tusad). Classes and enums take the backstop's
#: table formula. A ``typedef`` (``type_alias``) hashes its name and no type,
#: as a constructor hashes no parameter list: Dart has no overloading, so a
#: type would separate nothing.
_UNSIGNED_PRODUCER_KINDS = frozenset({
    "constructor", "getter", "setter", "mixin", "extension", "type_alias",
})


def find_dart_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Dart files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _find_next_sibling_by_type(node: "tree_sitter.Node", type_name: str) -> Optional["tree_sitter.Node"]:
    """Find next sibling of given type."""
    current = node.next_sibling
    while current:
        if current.type == type_name:
            return current
        current = current.next_sibling
    return None


def _get_combined_span(
    start_node: "tree_sitter.Node",
    end_node: Optional["tree_sitter.Node"],
) -> tuple[int, int, int, int]:
    """Get span covering from start_node to end_node (or just start_node if no end)."""
    start_line = start_node.start_point[0] + 1
    start_col = start_node.start_point[1]
    if end_node:
        end_line = end_node.end_point[0] + 1
        end_col = end_node.end_point[1]
    else:
        end_line = start_node.end_point[0] + 1
        end_col = start_node.end_point[1]
    return start_line, end_line, start_col, end_col


#: Comment nodes the grammar may place between the parts of a declaration.
_DART_COMMENT_NODE_TYPES = frozenset({"comment", "documentation_comment"})

#: The node kinds that spell a type where the grammar writes it as a run of
#: siblings rather than one node: a field's or variable's type, before its
#: value list (``p.Foo<int>?`` is ``type_identifier`` ``.`` ``type_identifier``
#: ``type_arguments`` ``nullable_type``; a function type and a record type are
#: one node each).
_DART_TYPE_PART_NODE_TYPES = frozenset({
    "type_identifier", ".", "type_arguments", "nullable_type",
    "function_type", "record_type",
})


def _dart_type_text(
    parts: list["tree_sitter.Node"], source: bytes, *, hashed: bool = False,
) -> Optional[str]:
    """The type spelled by a run of sibling nodes, comments left out, or None.

    The parts are joined without a space: in Dart they are adjacent tokens
    (``p`` ``.`` ``Foo`` ``<int>`` ``?``), and a function or record type is a
    single part written as in the source. ``hashed``: each part as the hash
    reads it, its function types' parameter names left out
    (:func:`_dart_types_text`).
    """
    texts = [
        _dart_types_text([n], source) if hashed else node_text(n, source)
        for n in parts if n.type not in _DART_COMMENT_NODE_TYPES
    ]
    return "".join(texts) if texts else None


def _dart_return_type(
    func_sig_node: "tree_sitter.Node", source: bytes, *, hashed: bool = False,
) -> Optional[str]:
    """The declared return type of a ``function_signature`` or an
    ``operator_signature``, as written (``hashed``: as the hash reads it,
    :func:`_dart_type_text`).

    Every child before the ``name`` field (an operator's: before its
    ``operator`` keyword) is part of it, whatever node kind spells it: a plain
    or prefixed name, type arguments, ``?``, a function type, a record type,
    ``void``. None when no return type is declared.
    """
    name = func_sig_node.child_by_field_name("name") or next(
        (c for c in func_sig_node.children if c.type == "operator"), None)
    if name is None:  # pragma: no cover - the grammar names every function_signature
        return None
    return _dart_type_text(
        [c for c in func_sig_node.children if c.end_byte <= name.start_byte], source,
        hashed=hashed,
    )


def _extract_dart_signature(
    func_sig_node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a Dart function_signature node.

    Dart function signatures look like:
        int add(int x, int y)
        String greet(String name, {bool loud = false})
        void main()

    Returns signature like "(int x, int y) int" or "(String name, {bool loud = ...}) String".
    Each parameter is its source text, a default value written ``...``
    whole (:func:`_dart_group_text`); the return type is its source text
    whatever node kind spells it (``List<int>?``, ``p.Foo``, ``int
    Function(int)``, ``(int, String)``), and ``void`` is omitted.
    """
    params: list[str] = []
    return_type = _dart_return_type(func_sig_node, source)

    for child in func_sig_node.children:
        if child.type == "formal_parameter_list":
            # Extract parameters
            for param_child in child.children:
                if param_child.type == "formal_parameter":
                    param_text = node_text(param_child, source).strip()
                    if param_text:
                        params.append(param_text)
                elif param_child.type == "optional_formal_parameters":
                    params.append(_dart_group_text(param_child, source))

    sig = "(" + ", ".join(params) + ")"
    if return_type and return_type != "void":
        sig += f" {return_type}"
    return sig


#: The tokens that may follow a default value in a parameter group.
_DART_GROUP_SEPARATORS = frozenset({",", "}", "]"})


def _dart_group_text(group: "tree_sitter.Node", source: bytes) -> str:
    """A named or optional parameter group's source text, each default value
    written ``...`` whole.

    The grammar puts a default in the group, after its ``formal_parameter``:
    an ``=`` (or Dart 2's ``:``) and the expression. Everything from the end
    of the parameter to the next ``,``, ``}`` or ``]`` of the group is written
    `` = ...`` (`` : ...``), so the default is replaced however many commas,
    brackets or strings it holds, and the rest of the group is kept as
    written. Until WI-doboh a regex replaced the default only up to its first
    ``,``, ``}`` or ``]``: ``{Size s = const Size(1, 2)}`` was written
    ``{Size s = ..., 2)}``. A default with none of those characters is written
    as the regex wrote it.
    """
    children = group.children
    out: list[bytes] = []
    pos = group.start_byte
    for index, child in enumerate(children):
        if child.type not in ("=", ":") or index == 0 or pos > child.start_byte:
            continue
        end = next((c.start_byte for c in children[index + 1:] if c.type in _DART_GROUP_SEPARATORS),
                   group.end_byte)
        out += [source[pos:children[index - 1].end_byte], b" = ..." if child.type == "=" else b": ..."]
        pos = end
    out.append(source[pos:group.end_byte])
    return b"".join(out).decode("utf-8", errors="replace").strip()


#: Words that may stand before a parameter's type (``required``, ``covariant``
#: and ``final`` in Dart; ``const`` and ``late`` are accepted by the grammar).
_DART_PARAMETER_MODIFIERS: frozenset[str] = frozenset({
    "required", "covariant", "final", "const", "late",
})

#: A library prefix at the head of a type: ``p.`` in ``p.Foo``.
_DART_LIBRARY_PREFIX = re.compile(r"(?:[A-Za-z_$][\w$]*\.)+")


def _dart_type_is_kept(text: str) -> bool:
    """True when ``strip_at_last_dot`` keeps every part of ``text`` but a
    library prefix (``p.Foo<q.Bar>?`` -> ``Foo<q.Bar>?``), or changes nothing.

    The strip keeps what follows the last dot of the text before its first
    ``<`` (or ``[``). On a function type or a record type that dot can sit
    inside the type (``int Function(p.A)`` -> ``A)``), and before a modifier
    it takes the modifier too (``required p.Foo`` -> ``Foo``).
    """
    from hypergumbo_core.analyze.base import strip_at_last_dot

    stripped = strip_at_last_dot(text)
    if stripped == text:
        return True
    prefix = _DART_LIBRARY_PREFIX.match(text)
    return prefix is not None and text[prefix.end():] == stripped


def _normalize_dart_type(text: str) -> str:
    """One type, normalized: its library prefix stripped when the shared FQN
    strip takes off that prefix only (or nothing), else the type as written (a
    function type's or a record type's inner types are kept as a generic's
    arguments are); every other name written through the file's imports
    (:func:`_dart_type_names`, ``normalize_type``)."""
    text = text.strip()
    return normalize_type(text) if _dart_type_is_kept(text) else canonical_type_names(text)


def _dart_import_bindings(tree: "tree_sitter.Tree", source: bytes) -> list[tuple[str, str]]:
    """What each import binds, for a typed stable id (WI-palus): ``import 'x.dart'
    as p;`` binds the prefix ``p`` to ``import("x.dart")``, so ``p.Foo`` is
    ``import("x.dart").Foo``; ``import 'x.dart' show Foo;`` binds ``Foo`` to
    ``import("x.dart").Foo``. An import with neither binds no name it spells
    (every exported name, unlisted), and neither does a prefixed import's
    ``show`` list (its names are reached through the prefix). Read from the
    one reader of the file's directives (:func:`_dart_directives`), the one
    the call reader's table is built from (WI-bujit)."""
    bindings: list[tuple[str, str]] = []
    for directive in _dart_directives(tree, source):
        if directive.kind != "import" or directive.uri is None:
            continue
        if directive.prefix is not None:
            bindings.append((directive.prefix, f'import("{directive.uri}")'))
        else:
            bindings += [(shown, f'import("{directive.uri}").{shown}') for shown in directive.show]
    return bindings


#: The node types that declare a type name in a Dart file.
_DART_TYPE_DECLARATION_NODES = frozenset({
    "class_definition", "mixin_declaration", "enum_declaration",
    "extension_declaration", "type_alias",
})


def _dart_type_names(tree: "tree_sitter.Tree", source: bytes) -> FileTypeNames:
    """What the file's imports make a type name mean (WI-palus, scheme v17).

    Bound: :func:`_dart_import_bindings`. Declared: every class, mixin, enum,
    extension and typedef the file declares, which keeps its name. No
    defaults: ``dart:core`` is imported into every file, but its types are
    written with a prefix only after an explicit ``import 'dart:core' as
    core;``, which binds the prefix like any other.
    """
    declared = set()
    for node in iter_tree(tree.root_node):
        if node.type in _DART_TYPE_DECLARATION_NODES:
            name = find_child_by_type(node, "identifier")
            if name is None:
                name = find_child_by_type(node, "type_identifier")
            if name is not None:
                declared.add(node_text(name, source))
    return file_type_names(_dart_import_bindings(tree, source), declared=declared)


def _dart_parameter_name(param: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The identifier that names a ``formal_parameter``, or None.

    The grammar marks it as the ``name`` field, except in two forms: an
    untyped ``x`` (its lone ``identifier``) and an old-style function-typed
    ``int g(int a)``, whose name ``g`` stands before its parameter list. A
    ``this.x`` / ``super.x`` parameter (constructors only) names none here.
    """
    name = param.child_by_field_name("name")
    if name is not None:
        return name
    named = [c for c in param.children if c.type == "identifier"]
    return named[0] if named else None


def _dart_is_old_style(param: "tree_sitter.Node") -> bool:
    """True for an old-style function-typed parameter (``int g(int a)``): its
    own ``formal_parameter_list`` follows its name."""
    return any(c.type == "formal_parameter_list" for c in param.children)


#: The nodes whose ``typed_identifier`` declares a function type's parameter
#: (``int n`` in ``void Function(int n, {String s})``); a record type's named
#: field is a ``typed_identifier`` too, and is a field, not a parameter.
_DART_PARAMETER_TYPE_NODES = frozenset({"normal_parameter_type", "named_parameter_types"})

#: The tokens that end the run of nodes one member of a parameter list or
#: group owns, going backwards from it (``required``, an annotation and a
#: comment are the member's own).
_DART_MEMBER_DELIMITERS = frozenset({"(", "[", "{", ","})


def _dart_is_named_group(group: Optional["tree_sitter.Node"]) -> bool:
    """True for a ``{...}`` group of a parameter list or of a function type's
    parameter types: the parameters a caller passes by NAME."""
    return (group is not None
            and group.type in ("optional_formal_parameters", "named_parameter_types")
            and group.children[0].type == "{")


def _dart_label_start(member: "tree_sitter.Node") -> int:
    """Where a named parameter's label goes: before the first node the member
    owns (``required``, an annotation), comments aside, or before the member."""
    start = member.start_byte
    before = member.prev_sibling
    while before is not None and before.type not in _DART_MEMBER_DELIMITERS:
        if before.type not in _DART_COMMENT_NODE_TYPES:
            start = before.start_byte
        before = before.prev_sibling
    return start


def _dart_types_text(nodes: list["tree_sitter.Node"], source: bytes) -> str:
    """The source text from the first of ``nodes`` to the last, with every
    parameter NAME inside them left out, and comments.

    A name is a ``formal_parameter``'s (:func:`_dart_parameter_name`) or a
    function type's parameter's (``n`` of ``void Function(int n)``), at any
    depth (``Map<String, void Function(int u)>``). An old-style
    function-typed parameter's own name is written ``Function``, so ``int
    g(int a)`` reads ``int Function(int)``, the type it declares, and an
    untyped ``x`` (a parameter that is its name alone) reads ``dynamic``, its
    type: left out, ``f(x)`` would read as ``f()``. Each other name goes with
    the whitespace before it, as a comment does. A record type's field names
    are kept: a named field's name is part of the record type.

    A NAMED parameter's name (in a ``{...}`` group: ``z`` of ``void
    Function({required int z})``, ``b`` of ``int g({int b})``) is a caller's
    to write, so it is written again as the parameter's label, before what
    the parameter owns: ``{z:required int}`` (``labelled_parameter``'s
    spelling). The parameter ``nodes`` ends with is the caller's to label
    (:func:`_dart_hashed_group`).
    """
    edits: list[tuple[int, int, str]] = []
    for top in nodes:
        for node in iter_tree(top):
            if node.type in _DART_COMMENT_NODE_TYPES:
                before = node.prev_sibling
                edits.append((before.end_byte if before is not None else node.start_byte,
                              node.end_byte, ""))
                continue
            name: Optional["tree_sitter.Node"] = None
            if node.type == "formal_parameter":
                name = _dart_parameter_name(node)
            elif (node.type == "typed_identifier" and node.parent is not None
                  and node.parent.type in _DART_PARAMETER_TYPE_NODES):
                name = node.children[-1]
            if name is None:
                continue
            # A named parameter: its name goes before it as its label. The
            # parameter ``nodes`` ends with is labelled by its group instead
            # (:func:`_dart_hashed_group`).
            if _dart_is_named_group(node.parent) and node not in nodes:
                label_at = _dart_label_start(node)
                edits.append((label_at, label_at, node_text(name, source) + LABEL_SEPARATOR))
            if node.type == "formal_parameter" and _dart_is_old_style(node):
                edits.append((name.start_byte, name.end_byte, "Function"))
            else:
                before = name.prev_sibling
                if before is None:
                    # An untyped ``x`` (also inside ``int g(x)``): its type.
                    edits.append((name.start_byte, name.end_byte, "dynamic"))
                else:
                    edits.append((before.end_byte, name.end_byte, ""))
    out: list[bytes] = []
    pos = nodes[0].start_byte
    for start, end, text in sorted(edits):
        out += [source[pos:start], text.encode()]
        pos = end
    out.append(source[pos:nodes[-1].end_byte])
    return b"".join(out).decode("utf-8", errors="replace").strip()


def _dart_hashed_parameter(nodes: list["tree_sitter.Node"], source: bytes) -> str:
    """One parameter's hashed text: its annotations, modifiers and type,
    without its name (:func:`_dart_types_text`); its type's library prefix
    stripped when that is all the shared strip takes, a modifier set aside
    while it is (``required p.Foo`` -> ``required Foo``)."""
    text = _dart_types_text(nodes, source)
    if _dart_type_is_kept(text):
        return _normalize_dart_type(text)
    modifiers: list[str] = []
    word, _, after = text.partition(" ")
    while word in _DART_PARAMETER_MODIFIERS and after.strip():
        modifiers.append(word)
        text = after.lstrip()
        word, _, after = text.partition(" ")
    return " ".join([*modifiers, _normalize_dart_type(text)])


def _dart_hashed_group(group: "tree_sitter.Node", source: bytes) -> str:
    """A named or optional parameter group's hashed text: its bracket, each
    parameter's hashed text (with what stands before it in the group: an
    annotation, ``required``), and its closing bracket. A default value is
    left out, value and presence (it follows the parameter, up to the next
    ``,``); a comment between parameters too.

    In a ``{...}`` group each parameter is hashed with its name, through
    :func:`~hypergumbo_core.analyze.base.labelled_parameter` (``count:required
    int``): a caller writes it (``f(count: 1)``), so it is identity, as a
    Swift argument label is. An ``[...]`` group's names are a caller's to
    leave out, and are."""
    members: list[str] = []
    pending: list["tree_sitter.Node"] = []
    in_default = False
    named = _dart_is_named_group(group)
    for child in group.children[1:-1]:
        if child.type == ",":
            pending, in_default = [], False
        elif child.type == "formal_parameter":
            name = _dart_parameter_name(child) if named else None
            members.append(labelled_parameter(
                node_text(name, source) if name is not None else None,
                _dart_hashed_parameter([*pending, child], source)))
            pending, in_default = [], True
        elif not in_default and (pending or child.type not in _DART_COMMENT_NODE_TYPES):
            pending.append(child)
    return node_text(group.children[0], source) + ",".join(members) + node_text(
        group.children[-1], source)


def _dart_hashed_signature(func_sig_node: "tree_sitter.Node", source: bytes) -> str:
    """The text a Dart function's or method's typed stable_id hashes, read
    from its ``function_signature``: types only, every group closed.

    ``(P,...)R``: each parameter of the list as :func:`_dart_hashed_parameter`
    writes it, a named or optional group as :func:`_dart_hashed_group` does,
    joined by ``,``; then the return type (comments and function-type
    parameter names left out, its library prefix stripped as a parameter's;
    ``void`` or none: nothing). No positional parameter's name is in the
    text, so renaming one moves no id, and a default value is not either; a
    named parameter's name is (:func:`_dart_hashed_group`). Each part is read
    from the tree, so a string in an annotation (``@A("x)")``) or a default
    holds no separator, and layout is the hash's own concern (``layout_free``).
    """
    params: list[str] = []
    plist = next((c for c in func_sig_node.children if c.type == "formal_parameter_list"), None)
    for child in plist.children if plist is not None else ():
        if child.type == "formal_parameter":
            params.append(_dart_hashed_parameter([child], source))
        elif child.type == "optional_formal_parameters":
            params.append(_dart_hashed_group(child, source))
    returned = _dart_return_type(func_sig_node, source, hashed=True) or ""
    if returned.lower() == "void":
        returned = ""
    return f"({','.join(params)})" + (_normalize_dart_type(returned) if returned else "")


def _extract_dart_return_type_name(signature: str | None) -> str | None:
    """Extract the return type name from a Dart function signature.

    Dart signatures use the format ``(params) ReturnType`` where void is omitted.
    Returns the head of the type when it is a simple uppercase identifier
    (filters out primitive types like ``int`` and ``String``), with its type
    arguments and a ``?`` taken off. A function type (``Function``,
    ``Foo Function()``), a record type and a prefixed type give None.

    Examples:
        ``"() ServiceClient"`` → ``"ServiceClient"``
        ``"(String name, int age) User"`` → ``"User"``
        ``"() User?"`` → ``"User"``
        ``"() List<String>"`` → ``"List"``
        ``"()"`` → ``None``
        ``"() int"`` → ``None`` (lowercase = primitive)
    """
    if not signature:
        return None
    paren_idx = signature.rfind(")")
    if paren_idx < 0 or paren_idx == len(signature) - 1:
        return None
    ret_part = signature[paren_idx + 1:].strip().split("<", 1)[0].rstrip("?")
    if ret_part and ret_part != "Function" and ret_part.isidentifier() and ret_part[0].isupper():
        return ret_part
    return None


#: The declarations whose members a Dart member symbol is named and hashed
#: under (:func:`_dart_owner_label`).
_DART_OWNER_TYPES: Final = frozenset({
    "class_definition", "mixin_declaration", "extension_declaration",
    "enum_declaration", "extension_type_declaration",
})


def _dart_owner_label(n: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The label ``n`` gives the members it declares, or None when ``n`` is
    no owner (:data:`_DART_OWNER_TYPES`).

    A class, mixin, named extension, enum or extension type is labelled by
    its name; an unnamed extension (``extension on String``) by the type it
    extends, as written without comments and in canonical spacing
    (``String``, ``List<int>``), the receiver its methods are called on. Until
    scheme v21 an enum and an extension type were no owner and an unnamed
    extension had no name, so their methods were named and hashed bare: the
    ``m`` of two enums, of two extension types and the ``ext`` of two unnamed
    extensions tied (WI-zahub). Two unnamed extensions on one type still
    share a label (the members of both are the type's).
    """
    if n.type not in _DART_OWNER_TYPES:
        return None
    name_node = find_child_by_type(n, "identifier")
    if name_node is not None:
        return node_text(name_node, source)
    on = next((c for c in n.children if c.type == "on"), None)
    if on is None:  # pragma: no cover - only an unnamed extension has no name
        return None
    extended = [c for c in n.children if c.start_byte > on.start_byte and c.type != "extension_body"]
    text = _dart_type_text(extended, source)
    return layout_free(text) if text else None


def _find_enclosing_class(
    node: "tree_sitter.Node",
    source: bytes,
) -> Optional[str]:
    """The label of the nearest declaration that owns ``node``
    (:func:`_dart_owner_label`): a class, mixin, extension, enum or
    extension type."""
    current = node.parent
    while current:
        label = _dart_owner_label(current, source)
        if label is not None:
            return label
        current = current.parent
    return None


def _dart_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The owners (:func:`_dart_owner_label`: classes, mixins, extensions,
    enums, extension types) and functions enclosing ``node``, outermost first
    (INV-fabih).

    A local function (``int inner() => 1;`` in a function body) was emitted
    under its bare name (``C.inner`` inside a method of ``C``), so two local
    ``inner`` in ``a`` and ``b`` tied and deleting the first moved the second.
    tree-sitter-dart puts a function's body BESIDE its signature, so an
    enclosing function is read off the ``function_body`` ancestor's preceding
    signature. A top-level function or a method of a top-level class keeps
    its value: there the chain is its owner-qualified name.

    A body is labelled by the name that tells its member from the others
    (:func:`_dart_member_label`): a constructor by its whole name (``C.a``),
    a setter by ``p=``, an operator by ``operator +``. Until scheme v19 it
    was the signature's first identifier, which every constructor of ``C``
    shares and a getter shares with its setter, and an operator has none, so
    the locals of two named constructors, of a getter and its setter, or of
    two operators tied (WI-finam).
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type in _DART_OWNER_TYPES:
            return _dart_owner_label(n, source)
        if n.type == "function_body" and n.prev_named_sibling is not None:
            sig = n.prev_named_sibling
            if sig.type == "method_signature":
                sig = next((c for c in sig.named_children), sig)
            return _dart_member_label(sig, source)
        return None
    return ancestor_labels(node, label)


#: Signatures whose whole dotted name names a constructor (``C.named``).
_DART_CONSTRUCTOR_SIGNATURES: Final = frozenset({
    "constructor_signature", "factory_constructor_signature",
    "redirecting_factory_constructor_signature",
})

#: The signatures a constructor symbol is emitted for: those above and a
#: ``const`` constructor's, which has no body to label (WI-fohuj, WI-zahub).
_DART_CONSTRUCTOR_NODES: Final = _DART_CONSTRUCTOR_SIGNATURES | {"constant_constructor_signature"}


def _dart_constructor_name(sig: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """A constructor's name, its identifiers joined (``C``, ``C.named``):
    ``const`` and ``factory`` are keywords, and a redirecting factory's target
    (``= D.other``) is a ``type_identifier``, so neither is read into it."""
    names = [node_text(c, source) for c in sig.children if c.type == "identifier"]
    return ".".join(names) if names else None


def _dart_type_alias_name(alias: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The name a ``typedef`` declares: the last ``type_identifier`` before
    its type parameters, its ``=`` (``typedef F = int Function(int)``) or its
    parameter list (``typedef int F(int x)``, whose return type comes first)."""
    name: Optional[str] = None
    for child in alias.children:
        if child.type in ("=", "type_parameters", "formal_parameter_list"):
            break
        if child.type == "type_identifier":
            name = node_text(child, source)
    return name


def _dart_member_label(sig: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The scope label of the body after signature ``sig``
    (:func:`_dart_scope`): its name, which Dart keeps unique among a type's
    members once a constructor is read whole (``C``, ``C.a``), a setter as
    ``p=`` (the name Dart gives it beside its getter ``p``) and an operator
    as ``operator`` and its token (``operator +``). Dart has no overloading,
    so the name is the whole discriminant."""
    if sig.type in _DART_CONSTRUCTOR_SIGNATURES:
        return _dart_constructor_name(sig, source)
    if sig.type == "operator_signature":
        # The text between ``operator`` and the parameter list, whatever
        # nodes the grammar makes of it (``+``, ``==``, ``[]``, ``[]=``, ``~``).
        keyword = next((c for c in sig.children if c.type == "operator"), None)
        params = find_child_by_type(sig, "formal_parameter_list")
        if keyword is None or params is None:  # pragma: no cover - grammar shape
            return None
        token = source[keyword.end_byte:params.start_byte].decode("utf-8", "replace")
        return f"operator {layout_free(token)}"
    name_node = find_child_by_type(sig, "identifier")
    if name_node is None:  # pragma: no cover - every other signature names itself
        return None
    name = node_text(name_node, source)
    return f"{name}=" if sig.type == "setter_signature" else name



# WI-jusus (emission-parity): value-declaration list nodes and the contexts that
# make them fields vs top-level variables. In tree-sitter-dart a value declaration
# is an ``initialized_identifier_list`` (var/typed) or ``static_final_declaration_list``
# (const/static/final-inferred). Inside a type BODY (wrapped in a ``declaration``) it is
# a field; directly under ``program`` it is a top-level variable. Function-/method-/
# for-/lambda-/if-block locals use a DISTINCT node (``local_variable_declaration`` →
# ``initialized_variable_definition``) and never match these, so the swift-INV-lanaz /
# go-INV-sidab local-leak class is structurally impossible here (verified by AST probe).
_DART_VALUE_LIST_TYPES = frozenset(
    {"initialized_identifier_list", "static_final_declaration_list"}
)
# The single-name item wrapper inside each list (one per comma-separated name).
_DART_VALUE_ITEM_TYPES = frozenset(
    {"initialized_identifier", "static_final_declaration"}
)
# Type-body node types (class_body serves both class and mixin declarations).
_DART_FIELD_BODY_TYPES = frozenset({"class_body", "extension_body", "enum_body"})
_DART_TYPE_DECL_TYPES = frozenset(
    {
        "class_definition",
        "mixin_declaration",
        "extension_declaration",
        "enum_declaration",
    }
)


def _dart_type_owner(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Nearest enclosing type name for a field: a class, mixin, named
    extension or enum.

    Narrower than ``_find_enclosing_class``, which also labels an unnamed
    extension (by the type it extends) and an extension type; a field of
    either gets no owner here and is not emitted.
    """
    current = node.parent
    while current is not None:
        if current.type in _DART_TYPE_DECL_TYPES:
            name_node = find_child_by_type(current, "identifier")
            if name_node is not None:
                return node_text(name_node, source)
            return None  # pragma: no cover - a named type decl always has an identifier
        current = current.parent
    return None  # pragma: no cover - a field-scope list is always under a type decl


def _dart_value_list_has_error_sibling(list_node: "tree_sitter.Node") -> bool:
    """True when a record/list/map *pattern* declaration mis-parsed into this list.

    Dart-3 pattern declarations (``var (a, b) = pair;``, ``final [x, y] = list;``,
    ``final {'k': v} = map;``) are not supported by the bundled grammar; they
    mis-parse and salvage the RHS / first binding as an
    ``initialized_identifier_list``. Every such mis-parse leaves an ``ERROR`` node
    among the list's preceding siblings (back to the ``;`` boundary); a well-formed
    const/var/field/multi-name declaration never does. Skipping on that signal is
    fails-safe — it also drops the rare ``abstract``/``external`` field (which this
    grammar likewise parses under an ``ERROR``), a documented deferral: miss the
    symbol, never emit a wrong one.
    """
    sibling = list_node.prev_sibling
    while sibling is not None and sibling.type != ";":
        if sibling.type == "ERROR":
            return True
        sibling = sibling.prev_sibling
    return False


def _dart_value_type(
    list_node: "tree_sitter.Node", source: bytes, *, hashed: bool = False,
) -> Optional[str]:
    """The declared type for a value list, as written (``hashed``: as the
    hash reads it, :func:`_dart_type_text`), or None.

    The grammar writes the type as the run of siblings before the list
    (``_DART_TYPE_PART_NODE_TYPES``): ``int``, ``p.Foo``, ``List<String>``,
    ``int?``, ``void Function()``, ``(int, String)``. A modifier (``final``,
    ``late``, ``static``, ``const``, ``covariant``), ``var`` (``inferred_type``)
    or anything before the declaration ends the run; ``final x`` and
    ``var x`` declare no type and give None. Comments inside the run are
    left out.
    """
    parts: list["tree_sitter.Node"] = []
    sibling = list_node.prev_sibling
    while sibling is not None and (
        sibling.type in _DART_TYPE_PART_NODE_TYPES or sibling.type in _DART_COMMENT_NODE_TYPES
    ):
        parts.append(sibling)
        sibling = sibling.prev_sibling
    return _dart_type_text(parts[::-1], source, hashed=hashed)


def _dart_value_names(
    list_node: "tree_sitter.Node", source: bytes
) -> list[tuple[str, "tree_sitter.Node"]]:
    """(name, identifier_node) for each comma-separated name in a value list."""
    out: list[tuple[str, "tree_sitter.Node"]] = []
    for item in list_node.children:
        if item.type in _DART_VALUE_ITEM_TYPES:
            name_node = find_child_by_type(item, "identifier")
            if name_node is not None:
                out.append((node_text(name_node, source), item))
    return out


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    analysis: FileAnalysis,
) -> list[Symbol]:
    """Add every symbol of a parsed Dart file to ``analysis``, each type a
    stable id hashes written through the file's imports
    (:func:`_dart_type_names`); return the file's symbols."""
    with resolving_type_names(_dart_type_names(tree, source)):
        _extract_parsed_symbols(tree, source, file_path, run_id, analysis)
    return analysis.symbols


def _dart_body_run(
    head: "tree_sitter.Node", body: Optional["tree_sitter.Node"],
) -> Optional[list["tree_sitter.Node"]]:
    """What a callable's ``shape_id`` is computed from: its declaration head
    and its ``function_body``, the two SIBLINGS the grammar gives one
    declaration as (WI-gifak decision D8), or None when it has no body.

    The body counts only when it is the head's NEXT sibling (comments
    between them aside). ``_find_next_sibling_by_type`` scans every later
    sibling, so for a body-less top-level declaration (``external int a();``)
    it returns the NEXT function's body; that body is not this callable's.
    The head stays in the run: two callables differing only in their
    parameter lists must not share a shape. No body, no shape (decision D5).
    """
    if body is None:
        return None
    following = head.next_named_sibling
    while following is not None and following.type in _DART_COMMENT_NODE_TYPES:
        following = following.next_named_sibling
    return [head, body] if following == body else None


def _extract_parsed_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    analysis: FileAnalysis,
) -> None:
    """Add all symbols of a parsed Dart file to ``analysis``, each callable
    with a body handing over its (head, body) run for its shape
    (:func:`_dart_body_run`), each class, mixin, extension and enum its
    declaration node."""

    def add(symbol: Symbol, shape_from: Optional[ShapeSource] = None) -> None:
        analysis.add_symbol(symbol, shape_from=shape_from)

    # WI-bokab (v7): file-identity anchor for this file's symbols. ``file_path`` is
    # the repo-relative path (DartAnalyzer.extract_symbols_from_file passes ``rel_path``).
    # Folded into make_typed_stable_id's containing slot so same-name methods/functions
    # in different files hash distinctly. Matches the file Symbol's own stable_id
    # (make_file_stable_id("dart", normalize_path(p))).
    file_stable_id = make_file_stable_id("dart", normalize_path(file_path))

    def make_symbol(
        start_line: int,
        end_line: int,
        start_col: int,
        end_col: int,
        name: str,
        kind: str,
        prefix: Optional[str] = None,
        signature: Optional[str] = None,
        hashed_signature: Optional[str] = None,
        complexity: bool = False,
        def_node: Optional["tree_sitter.Node"] = None,
        scope_node: Optional["tree_sitter.Node"] = None,
    ) -> Symbol:
        """Create a Symbol with given span.

        ``scope_node``, when given, is the declaration whose full scope chain
        (:func:`_dart_scope`) the stable_id hashes instead of ``prefix.name``.

        ``complexity=True`` (callable kinds) populates cyclomatic_complexity
        (walked from ``def_node`` — the function_body when present, else the
        signature node) and line_span, per INV-loguk. Gated so non-callable
        kinds (class/mixin/extension/enum) don't aggregate their whole subtree.
        """
        full_name = f"{prefix}.{name}" if prefix else name
        span = Span(
            start_line=start_line,
            end_line=end_line,
            start_col=start_col,
            end_col=end_col,
        )
        sym_id = make_symbol_id("dart", file_path, start_line, end_line, full_name, kind)
        # Dart visibility: underscore-prefixed names are library-private
        modifiers = ["private"] if name.startswith("_") else []

        hashed_name = (
            ".".join((*_dart_scope(scope_node, source), name))
            if scope_node is not None else full_name
        )

        # Typed stable_id (spec §6 typed tier). Dart writes ``async`` / ``async*`` on
        # the function BODY, which ``def_node`` is when the symbol has one.
        is_async = def_node is not None and declares_async(def_node)
        stable_id = None
        if hashed_signature:
            stable_id = make_typed_stable_id(
                kind, hashed_signature, visibility_from_modifiers(modifiers),
                name=name, qualified_name=hashed_name,
                file_stable_id=file_stable_id,
                is_async=is_async,
            )
        if stable_id is None and kind in _UNSIGNED_PRODUCER_KINDS:
            # WI-tusad: constructors, getters, setters, mixins and extensions
            # carry no signature here and rode the backstop floor key. Dart
            # has no overloading (a named constructor is its own name), so the
            # owner-qualified name is the whole discriminant.
            stable_id = make_typed_stable_id(
                kind, "", visibility_from_modifiers(modifiers),
                name=name, qualified_name=full_name,
                file_stable_id=file_stable_id,
                is_async=is_async,
            )

        return Symbol(
            id=sym_id,
            name=full_name,
            kind=kind,
            language="dart",
            path=file_path,
            span=span,
            origin=PASS_ID,
            origin_run_id=run_id,
            stable_id=stable_id,
            signature=signature,
            modifiers=modifiers,
            cyclomatic_complexity=(
                compute_cyclomatic_complexity(def_node, "dart") if complexity else None
            ),
            line_span=(end_line - start_line + 1) if complexity else None,
        )

    def operator_symbol(
        sig: "tree_sitter.Node",
        holder: "tree_sitter.Node",
        body: Optional["tree_sitter.Node"],
        class_name: Optional[str],
    ) -> Symbol:
        """A method symbol for ``operator_signature`` ``sig`` (``holder`` is
        the node its span starts at): named as its body's scope label names it
        (``operator +``, :func:`_dart_member_label`), its signature and hashed
        text read as a function's (:func:`_dart_return_type` stops at the
        ``operator`` keyword). Unary and binary ``-`` share the name; their
        parameter lists tell them apart."""
        start_line, end_line, start_col, end_col = _get_combined_span(holder, body)
        return make_symbol(
            start_line, end_line, start_col, end_col,
            _dart_member_label(sig, source) or "operator", "method", class_name,
            signature=_extract_dart_signature(sig, source),
            hashed_signature=_dart_hashed_signature(sig, source),
            complexity=True, def_node=(body if body is not None else holder),
        )

    for node in iter_tree(tree.root_node):
        # Class declaration
        if node.type == "class_definition":
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                name = node_text(name_node, source)
                start_line, end_line, start_col, end_col = _get_combined_span(node, None)
                add(make_symbol(start_line, end_line, start_col, end_col, name, "class"), node)
            continue

        # Mixin declaration
        if node.type == "mixin_declaration":
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                name = node_text(name_node, source)
                start_line, end_line, start_col, end_col = _get_combined_span(node, None)
                add(make_symbol(start_line, end_line, start_col, end_col, name, "mixin"), node)
            continue

        # Extension declaration
        if node.type == "extension_declaration":
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                name = node_text(name_node, source)
                start_line, end_line, start_col, end_col = _get_combined_span(node, None)
                add(make_symbol(start_line, end_line, start_col, end_col, name, "extension"), node)
            continue

        # Enum declaration
        if node.type == "enum_declaration":
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                name = node_text(name_node, source)
                start_line, end_line, start_col, end_col = _get_combined_span(node, None)
                add(make_symbol(start_line, end_line, start_col, end_col, name, "enum"), node)
            continue

        # Method signature (inside class body) - contains function_signature, getter, or setter
        if node.type == "method_signature":
            class_name = _find_enclosing_class(node, source)

            # Check for getter_signature
            getter_sig = find_child_by_type(node, "getter_signature")
            if getter_sig:
                name_node = find_child_by_type(getter_sig, "identifier")
                if name_node:
                    name = node_text(name_node, source)
                    # Find the function_body sibling
                    body = _find_next_sibling_by_type(node, "function_body")
                    start_line, end_line, start_col, end_col = _get_combined_span(node, body)
                    add(make_symbol(start_line, end_line, start_col, end_col, name, "getter", class_name, complexity=True, def_node=(body if body is not None else node)), _dart_body_run(node, body))
                continue

            # Check for setter_signature
            setter_sig = find_child_by_type(node, "setter_signature")
            if setter_sig:
                name_node = find_child_by_type(setter_sig, "identifier")
                if name_node:
                    name = node_text(name_node, source)
                    body = _find_next_sibling_by_type(node, "function_body")
                    start_line, end_line, start_col, end_col = _get_combined_span(node, body)
                    add(make_symbol(start_line, end_line, start_col, end_col, name, "setter", class_name, complexity=True, def_node=(body if body is not None else node)), _dart_body_run(node, body))
                continue

            # A constructor with a body: a factory (``factory C.f() => ...``)
            # or a generative one (``C(..) { ... }``, with or without an
            # initializer list); a body-less one sits in a ``declaration``
            # (the branch below).
            ctor_sig = next((c for c in node.children if c.type in _DART_CONSTRUCTOR_NODES), None)
            if ctor_sig is not None:
                ctor_name = _dart_constructor_name(ctor_sig, source)
                if ctor_name:
                    body = _find_next_sibling_by_type(node, "function_body")
                    start_line, end_line, start_col, end_col = _get_combined_span(node, body)
                    add(make_symbol(start_line, end_line, start_col, end_col, ctor_name, "constructor", class_name, complexity=True, def_node=(body if body is not None else node)), _dart_body_run(node, body))
                continue

            # An operator, named as its body's scope label names it
            # (``operator +``), hashed as a method (WI-zahub).
            op_sig = find_child_by_type(node, "operator_signature")
            if op_sig is not None:
                body = _find_next_sibling_by_type(node, "function_body")
                add(operator_symbol(op_sig, node, body, class_name), _dart_body_run(node, body))
                continue

            # Regular function_signature inside method_signature
            func_sig = find_child_by_type(node, "function_signature")
            if func_sig:
                name_node = find_child_by_type(func_sig, "identifier")
                if name_node:
                    name = node_text(name_node, source)
                    body = _find_next_sibling_by_type(node, "function_body")
                    start_line, end_line, start_col, end_col = _get_combined_span(node, body)
                    sig = _extract_dart_signature(func_sig, source)
                    add(make_symbol(start_line, end_line, start_col, end_col, name, "method", class_name, signature=sig, hashed_signature=_dart_hashed_signature(func_sig, source), complexity=True, def_node=(body if body is not None else node)), _dart_body_run(node, body))
            continue

        # Top-level function_signature (not inside method_signature)
        if node.type == "function_signature" and (node.parent is None or node.parent.type != "method_signature"):
            class_name = _find_enclosing_class(node, source)
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                name = node_text(name_node, source)
                # Find the function_body sibling
                body = _find_next_sibling_by_type(node, "function_body")
                start_line, end_line, start_col, end_col = _get_combined_span(node, body)
                sig = _extract_dart_signature(node, source)
                add(make_symbol(start_line, end_line, start_col, end_col, name, "function" if not class_name else "method", class_name, signature=sig, hashed_signature=_dart_hashed_signature(node, source), complexity=True, def_node=(body if body is not None else node), scope_node=node), _dart_body_run(node, body))
            continue

        # A constructor in a ``declaration``, which has no body of its own: a
        # generative one with no body (``K();``, or an initializer list
        # alone), a ``const`` one, a redirecting or ``external`` one.
        if node.type in _DART_CONSTRUCTOR_NODES and (node.parent is None or node.parent.type != "method_signature"):
            class_name = _find_enclosing_class(node, source)
            ctor_name = _dart_constructor_name(node, source)
            if ctor_name:
                body = _find_next_sibling_by_type(node, "function_body")
                start_line, end_line, start_col, end_col = _get_combined_span(node, body)
                add(make_symbol(start_line, end_line, start_col, end_col, ctor_name, "constructor", class_name, complexity=True, def_node=(body if body is not None else node)), _dart_body_run(node, body))
            continue

        # An abstract operator (``A operator *(A o);``), in a ``declaration``.
        if node.type == "operator_signature" and (node.parent is None or node.parent.type != "method_signature"):
            add(operator_symbol(node, node, None, _find_enclosing_class(node, source)))
            continue

        # A ``typedef``: a ``type_alias`` hashing its name (WI-zahub).
        if node.type == "type_alias":
            alias_name = _dart_type_alias_name(node, source)
            if alias_name:
                start_line, end_line, start_col, end_col = _get_combined_span(node, None)
                add(make_symbol(start_line, end_line, start_col, end_col, alias_name, "type_alias"))
            continue

        # Value declarations (WI-jusus emission-parity): field / top-level variable.
        # A field carries its owner as prefix (Owner.name); a top-level variable is
        # bare. Locals never reach here (distinct node type). A field or variable
        # is never a call's or a construction's target: the edge pass reads no
        # run-wide registry, and a name bound to a value is a call of what the
        # value holds, which makes no edge (the "Calls" block).
        if node.type in _DART_VALUE_LIST_TYPES:
            parent = node.parent
            if parent is None:  # pragma: no cover - a list node always has a parent
                continue
            if (
                parent.type == "declaration"
                and parent.parent is not None
                and parent.parent.type in _DART_FIELD_BODY_TYPES
            ):
                scope = "field"
            elif parent.type == "program":
                scope = "variable"
            else:  # pragma: no cover - a value list is only ever under a type
                continue      # body's `declaration` or directly under `program`
            # Pattern-declaration mis-parse guard (var (a, b) = x; etc.).
            if _dart_value_list_has_error_sibling(node):
                continue
            owner = _dart_type_owner(node, source) if scope == "field" else None
            if scope == "field" and owner is None:  # pragma: no cover - always named
                continue
            vtype = _dart_value_type(node, source)
            hashed_type = _dart_value_type(node, source, hashed=True)
            for value_name, item in _dart_value_names(node, source):
                full_name = (
                    f"{owner}.{value_name}" if scope == "field" else value_name
                )
                v_modifiers = ["private"] if value_name.startswith("_") else []
                v_start = item.start_point[0] + 1
                v_end = item.end_point[0] + 1
                if scope == "field":
                    v_stable_id = make_typed_stable_id(
                        "field", _normalize_dart_type(hashed_type) if hashed_type else "",
                        visibility_from_modifiers(v_modifiers),
                        name=value_name, qualified_name=full_name,
                        file_stable_id=file_stable_id,
                    )
                else:
                    v_stable_id = make_variable_stable_id(
                        "dart", file_path, value_name
                    )
                add(Symbol(
                    id=make_symbol_id(
                        "dart", file_path, v_start, v_end, full_name, scope
                    ),
                    name=full_name,
                    kind=scope,
                    language="dart",
                    path=file_path,
                    span=Span(
                        start_line=v_start,
                        end_line=v_end,
                        start_col=item.start_point[1],
                        end_col=item.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=v_stable_id,
                    signature=vtype,
                    modifiers=v_modifiers,
                    is_exported=not value_name.startswith("_"),
                ))
            continue


def _extract_import_path(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract the import path from an import/export directive using iterative traversal."""
    for n in iter_tree(node):
        if n.type == "string_literal":
            text = node_text(n, source)
            # Remove quotes
            return text.strip("'\"")
    return None  # pragma: no cover - no string literal found


# ---------------------------------------------------------------------------
# Calls (ADR-0064: an analyzer binds on its language's evidence, reports the rest)
# ---------------------------------------------------------------------------
#
# WHAT A NAME AT A CALL MEANS IN DART (the Dart Language Specification,
# dartLangSpec.tex: the section "Libraries and Scripts" and its subsections
# "Imports", "Exports", "Parts"; the subsections "Lexical Lookup",
# "Unqualified Invocation", "Function Expression Invocation" and "Postfix
# Expressions"):
#
# 1. the innermost declaration around the use: a parameter, a local variable
#    or a local function of an enclosing block or function (a closure sees the
#    locals of the function around it);
# 2. a member DECLARED by the enclosing class, mixin, enum or extension (an
#    inherited member is not in the lexical scope). A static member is what
#    the lookup yields; for an INSTANCE member of a class or mixin the lookup
#    "yields nothing" and the call is ``this.m()``, dispatched on the object
#    at run time ("Lexical Lookup"), so a subclass's override may be what
#    runs;
# 3. a top-level declaration of the caller's LIBRARY: its own file and the
#    files ``part`` joins to it (``part of`` names the library back);
# 4. the names the library's imports bring in: every public name of an
#    imported library (and of what it ``export``s), a ``show`` list only those
#    names, a ``hide`` list all but those; ``import 'x' as p`` puts the names
#    behind the prefix ``p`` only;
# 5. a name found nowhere lexically, inside an instance member, is
#    ``this.name``: an inherited member.
#
# What the analyzer BINDS, on that evidence in hand: a local function (1,
# ``lexical_scope``), a method the enclosing type declares (2, ``own_type``:
# for an instance method a STATIC-TARGET APPROXIMATION of the ``this.m()``
# Dart dispatches, the declaration the enclosing type itself provides),
# a top-level function of the library (3, ``same_module``), and a
# construction whose class is the library's (``same_module``) or the one an
# import names (``import``: the shared layer reads no ``instantiates`` stub of
# a table of files, so the analyzer follows the import, as the JavaScript
# analyzer does). A construction may be written without ``new`` / ``const``:
# an invocation whose name denotes a class "is treated as ``new i``" (or
# ``const i`` in a constant context: "Unqualified Invocation", "Function
# Expression Invocation", "Postfix Expressions"). ``C(..)`` is one when ``C``
# names a class by the steps above,
# ``p.C(..)`` when ``p`` is an import prefix and ``C`` its class, and
# ``C.named(..)`` when the class ``C`` declares the constructor ``named``
# (else ``C.m(..)`` is a static method: reported). A name bound to a VALUE (a
# parameter, a local variable, a field, a getter, a top-level variable) is a
# call of what the value holds: no edge.
#
# What it REPORTS (``make_unresolved_edge``, with the facts in hand) for the
# shared linkers, which read the file's table (``_dart_import_scope``): a bare
# name the library does not declare (the linker reads the imports; inside a
# type, ``enclosing_class`` for 5); ``p.f()`` on an import prefix and
# ``C.m()`` on a type (``qualifier``); ``this.m()`` (``enclosing_class``),
# ``super.m()`` (``super_receiver``); a method on a receiver whose declared or
# constructed type is known (``receiver_type_hint``, the type as written); a
# method on any other receiver (no fact). Every stub carries
# ``argument_count`` unless its merged sites disagree.
#
# NOT READ: a call of a call's result (``f()()``), an index or a parenthesised
# expression as the callee, a cascade section that is not ``..m(args)``, an
# annotation's arguments, ``this(..)`` / ``super(..)`` in an initializer
# list. A call in a constructor's body or initializer list is the
# constructor's; in a field initializer the type's; at the top level the
# file's.

#: Node types whose declaration is a library's top-level TYPE, and its kind.
_DART_TOP_LEVEL_TYPES: Final[dict[str, str]] = {
    "class_definition": "class", "mixin_declaration": "mixin",
    "enum_declaration": "enum", "extension_declaration": "extension",
    "extension_type_declaration": "class", "type_alias": "type_alias",
}

#: The kinds a type name may be (a construction, a qualifier ``C.m()``).
_DART_TYPE_KINDS: Final = frozenset(_DART_TOP_LEVEL_TYPES.values())

#: Symbol kinds a call is attributed to when it is in their body.
_DART_CALLER_KINDS: Final = frozenset({"function", "method", "getter", "setter", "constructor"})

#: Declarations a call outside every function is attributed to (a field's
#: initialiser, INV-bamij); the file otherwise.
_DART_ANCHOR_TYPES: Final = frozenset({
    "class_definition", "mixin_declaration", "enum_declaration", "extension_declaration",
})


@dataclass(frozen=True)
class _DartDirective:
    """One directive of a file, as written. ``kind``: ``import``,
    ``export``, ``part``, ``part_of`` or ``library``; ``uri`` its (first,
    default) uri; ``name`` a ``library`` / ``part of`` dotted name."""

    kind: str
    uri: Optional[str] = None
    prefix: Optional[str] = None
    show: tuple[str, ...] = ()
    hide: tuple[str, ...] = ()
    conditional: bool = False
    name: Optional[str] = None


def _dart_dotted(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The text of a directive's ``dotted_identifier_list`` (``my.lib``), or None."""
    dotted = find_child_by_type(node, "dotted_identifier_list")
    return node_text(dotted, source) if dotted is not None else None


def _dart_directives(tree: "tree_sitter.Tree", source: bytes) -> list[_DartDirective]:
    """Every directive of the file, in order: the one reader of Dart's
    imports, exports and parts."""
    out: list[_DartDirective] = []
    for node in iter_tree(tree.root_node):
        if node.type == "library_name":
            out.append(_DartDirective("library", name=_dart_dotted(node, source)))
        elif node.type == "part_directive":
            out.append(_DartDirective("part", uri=_extract_import_path(node, source)))
        elif node.type == "part_of_directive":
            has_uri = find_child_by_type(node, "uri") is not None
            out.append(_DartDirective(
                "part_of", uri=_extract_import_path(node, source) if has_uri else None,
                name=_dart_dotted(node, source),
            ))
        elif node.type in ("import_specification", "library_export"):
            children = node.children
            prefix = next((
                node_text(c, source) for i, c in enumerate(children)
                if c.type == "identifier" and i and children[i - 1].type == "as"
            ), None)
            shown: list[str] = []
            hidden: list[str] = []
            for combinator in (c for c in children if c.type == "combinator"):
                names = [node_text(n, source) for n in combinator.children if n.type == "identifier"]
                (shown if combinator.children[0].type == "show" else hidden).extend(names)
            uri_node = find_child_by_type(node, "configurable_uri")
            out.append(_DartDirective(
                "import" if node.type == "import_specification" else "export",
                uri=_extract_import_path(node, source), prefix=prefix,
                show=tuple(shown), hide=tuple(hidden),
                conditional=uri_node is not None
                and find_child_by_type(uri_node, "configuration_uri") is not None,
            ))
    return out


#: ``name:`` in a ``pubspec.yaml``: the package a ``package:`` uri names.
_DART_PUBSPEC_NAME = re.compile(r"^name:\s*['\"]?([A-Za-z_]\w*)", re.MULTILINE)


def _dart_packages(repo_root: Path) -> dict[str, str]:
    """Package name -> the package's directory relative to ``repo_root``
    (``""`` at the root), from each ``pubspec.yaml`` of the tree: the
    package configuration that a ``package:<name>/<path>`` uri is read
    through maps it to ``<directory>/lib/<path>``. A name two pubspecs
    declare is left out (which one a build sees is not written in the tree)."""
    found: dict[str, list[str]] = {}
    for pubspec in find_files(repo_root, ["pubspec.yaml"]):
        match = _DART_PUBSPEC_NAME.search(pubspec.read_text(encoding="utf-8", errors="replace"))
        if match is not None:
            directory = pubspec.parent.relative_to(repo_root).as_posix()
            found.setdefault(match.group(1), []).append("" if directory == "." else directory)
    return {name: dirs[0] for name, dirs in found.items() if len(dirs) == 1}


def _dart_uri_file(uri: str, from_rel: str, packages: dict[str, str]) -> Optional[str]:
    """The tree file a uri names, as ``Symbol.path`` spells it, or None (a
    ``dart:`` library, a package no pubspec of the tree declares, another
    scheme, a path above the tree). A relative uri is read from the
    directory of the file that writes it."""
    if uri.startswith("package:"):
        package, _, rest = uri[len("package:"):].partition("/")
        root = packages.get(package)
        return posixpath.normpath(posixpath.join(root, "lib", rest)) if root is not None and rest else None
    if ":" in uri:
        return None
    path = posixpath.normpath(posixpath.join(posixpath.dirname(from_rel), uri))
    return None if path == ".." or path.startswith("../") else path


def _dart_import_scope(
    directives: list[_DartDirective], rel: str, packages: dict[str, str],
    *, own: Optional[str] = None,
) -> ImportScope:
    """The table of the library whose file ``rel`` holds ``directives``
    (ADR-0064; its modules are FILES). ``own``: the part file the table is
    for, left out of the library's parts.

    An import with no combinator: a wildcard on the file it names; ``show``:
    the names it lists; ``as p``: a namespace binding, and the imports that
    share a prefix one namespace group, the union of what they provide (a
    name two of them provide as different declarations is a conflict: Dart
    Language Specification, section "Imports", step one for prefixed
    imports, and "Conflict Merging of Namespaces"); ``export``: a
    re-export of the names it lists, else of every name; each ``part``: a
    wildcard (its declarations are the library's). Left out: a ``dart:``
    library and a package no pubspec of the tree declares. READ WIDER THAN
    WRITTEN, the table having no form for them: ``hide`` (the hidden names
    stay in the wildcard), a ``show`` behind a prefix, a conditional import
    (its default uri only).
    """
    scope = ImportScope(module_kind=MODULES_ARE_FILES)
    prefixes: dict[str, list[str]] = {}
    for directive in directives:
        if directive.uri is None or directive.kind not in ("import", "export", "part"):
            continue
        target = _dart_uri_file(directive.uri, rel, packages)
        if target is None or target == own:
            continue
        if directive.kind == "part":
            scope.add_open_wildcard(target)
        elif directive.kind == "export":
            for name in directive.show:
                scope.add_reexport(target, name)
            if not directive.show:
                scope.add_reexport_all(target)
        elif directive.prefix is not None:
            group = prefixes.setdefault(directive.prefix, [])
            group += [target] if target not in group else []
        elif directive.show:
            for name in directive.show:
                scope.add_named(target, name)
        else:
            scope.add_open_wildcard(target)
    for prefix, targets in prefixes.items():
        for target in targets:
            if len(targets) == 1:
                scope.add_namespace(target, prefix)
            else:
                scope.add_namespace_group(target, prefix)
    return scope


def _dart_import_uris(directives: list[_DartDirective]) -> dict[str, str]:
    """A prefix, and a name an unprefixed ``show`` lists, -> the uri of its
    import: the module a stub of a call through it names."""
    uris: dict[str, str] = {}
    for directive in directives:
        if directive.kind == "import" and directive.uri is not None:
            for name in (directive.prefix,) if directive.prefix else directive.show:
                uris[name] = directive.uri
    return uris


class _TopLevel(NamedTuple):
    """One declaration a name means: its kind (a type kind, ``function``, or
    ``value`` for a variable, a getter, a setter, a parameter), its symbol,
    and a variable's written type."""

    kind: str
    symbol: Optional[Symbol]
    type: Optional[str] = None


@dataclass
class _DartRunFacts:
    """What one run's first pass records for its second: the packages of the
    tree; per file its directives, its top-level declarations by name, its
    symbols and its table (a part's table is its library's, set once every
    edge is read)."""

    packages: dict[str, str]
    directives: dict[str, list[_DartDirective]] = field(default_factory=dict)
    top_level: dict[str, dict[str, list[_TopLevel]]] = field(default_factory=dict)
    symbols: dict[str, list[Symbol]] = field(default_factory=dict)
    import_scopes: dict[str, ImportScope] = field(default_factory=dict)

    def library_of(self, rel: str) -> str:
        """The library file ``rel`` is a part of; ``rel`` when it is no part,
        or its library is not in the tree or not one file."""
        for directive in self.directives.get(rel, ()):
            if directive.kind != "part_of":
                continue
            if directive.uri is not None:
                library = _dart_uri_file(directive.uri, rel, self.packages)
            else:
                named = [f for f, ds in self.directives.items()
                         if any(d.kind == "library" and d.name == directive.name for d in ds)]
                library = named[0] if len(named) == 1 else None
            return library if library in self.directives else rel
        return rel

    def library_files(self, rel: str) -> list[str]:
        """The files of ``rel``'s library: the library file, then its parts."""
        library = self.library_of(rel)
        files = [library]
        for directive in self.directives.get(library, ()):
            if directive.kind == "part" and directive.uri is not None:
                part = _dart_uri_file(directive.uri, library, self.packages)
                if part is not None and part in self.directives and part not in files:
                    files.append(part)
        return files if rel in files else [*files, rel]

    def scope_of(self, rel: str) -> ImportScope:
        """The file's table: its own, or, for a part, its library's with a
        wildcard on the library file."""
        library = self.library_of(rel)
        if library == rel:
            return self.import_scopes.get(rel) or ImportScope(module_kind=MODULES_ARE_FILES)
        scope = _dart_import_scope(self.directives[library], library, self.packages, own=rel)
        scope.add_open_wildcard(library)
        return scope


def _dart_top_level(
    tree: "tree_sitter.Tree", source: bytes, symbols: list[Symbol],
) -> dict[str, list[_TopLevel]]:
    """The file's top-level declarations, by name."""
    index = symbols_at(symbols)
    out: dict[str, list[_TopLevel]] = {}

    def add(name: Optional[str], kind: str, node: "tree_sitter.Node", written: Optional[str] = None) -> None:
        if name:
            out.setdefault(name, []).append(_TopLevel(kind, symbol_declared_by(node, index), written))

    for node in tree.root_node.children:
        kind = _DART_TOP_LEVEL_TYPES.get(node.type)
        ident = find_child_by_type(node, "identifier")
        if kind == "type_alias":
            add(_dart_type_alias_name(node, source), kind, node)
        elif kind is not None:
            add(_dart_owner_label(node, source), kind, node)
        elif node.type in ("function_signature", "getter_signature", "setter_signature") and ident:
            add(node_text(ident, source), "function" if node.type == "function_signature" else "value", node)
        elif node.type in _DART_VALUE_LIST_TYPES:
            written = _dart_written_type(_dart_value_type_nodes(node), source)
            for name, item in _dart_value_names(node, source):
                add(name, "value", item, written)
    return out


def _dart_value_type_nodes(list_node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The siblings before a value list that write its type (``final`` and
    ``var`` end the run: :func:`_dart_value_type`)."""
    parts: list["tree_sitter.Node"] = []
    sibling = list_node.prev_sibling
    while sibling is not None and sibling.type in _DART_TYPE_PART_NODE_TYPES:
        parts.append(sibling)
        sibling = sibling.prev_sibling
    return parts[::-1]


def _dart_written_type(nodes: Iterable["tree_sitter.Node"], source: bytes) -> Optional[str]:
    """The named type a run of type nodes writes, its library prefix kept and
    its type arguments and ``?`` dropped (``p.Db<int>?`` -> ``p.Db``); None
    for no type, ``dynamic``, a function type and a record type."""
    parts = [n for n in nodes if n.type in _DART_TYPE_PART_NODE_TYPES]
    if any(n.type in ("function_type", "record_type") for n in parts):
        return None
    text = ".".join(node_text(n, source) for n in parts if n.type == "type_identifier")
    return text if text and text != "dynamic" else None


def _dart_parameters(
    plist: Optional["tree_sitter.Node"], source: bytes,
) -> list[tuple[str, Optional[str]]]:
    """``(name, written type)`` per parameter of a ``formal_parameter_list``,
    its ``[...]`` / ``{...}`` group included; a ``this.x`` / ``super.x``
    parameter names none (it initialises a field)."""
    found: list[tuple[str, Optional[str]]] = []
    for child in plist.children if plist is not None else ():
        members = (
            [c for c in child.children if c.type == "formal_parameter"]
            if child.type == "optional_formal_parameters" else [child]
        )
        for param in members:
            name = _dart_parameter_name(param) if param.type == "formal_parameter" else None
            if name is not None:
                found.append((node_text(name, source), _dart_written_type(
                    [c for c in param.children if c.end_byte <= name.start_byte], source)))
    return found


def _dart_argument_count(holder: "tree_sitter.Node") -> int:
    """How many arguments a call writes, named ones included (``holder``:
    the call's ``argument_part``, or a construction)."""
    arguments = find_child_by_type(holder, "arguments")
    return sum(1 for c in (arguments.children if arguments is not None else ())
               if c.type in ("argument", "named_argument"))


def _dart_member_name(selector: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """``m`` of a ``.m`` / ``?.m`` selector (or of ``super``'s own ``.m``),
    or None for another selector (an index)."""
    access = selector if selector.type == "unconditional_assignable_selector" else next(
        (c for c in selector.children
         if c.type in ("unconditional_assignable_selector", "conditional_assignable_selector")),
        None,
    )
    name = find_child_by_type(access, "identifier") if access is not None else None
    return node_text(name, source) if name is not None else None


def _dart_is_call(node: "tree_sitter.Node") -> bool:
    """A selector that applies arguments: ``(..)``."""
    return node.type == "selector" and find_child_by_type(node, "argument_part") is not None


def _dart_chain(
    end: "tree_sitter.Node",
) -> tuple[Optional["tree_sitter.Node"], list["tree_sitter.Node"]]:
    """The head of the postfix expression ``end`` closes, and the selectors
    between them, in order (``a.b!.c()``, from ``()``: ``a``, [``.b``,
    ``.c``]; a ``!`` is left out, it changes no type's name). The grammar
    writes a postfix expression as siblings: the head, then a selector each."""
    selectors: list["tree_sitter.Node"] = []
    node = end.prev_sibling
    while node is not None and node.type in ("selector", "unconditional_assignable_selector"):
        if node.type != "selector" or node.named_child_count:
            selectors.append(node)
        node = node.prev_sibling
    return node, selectors[::-1]


class _DartSpan(NamedTuple):
    """A function's span, from its signature to the end of its body (the
    grammar writes them as siblings, so no one node holds both)."""

    start_byte: int
    end_byte: int
    parent: None = None


def _dart_function_span(node: "tree_sitter.Node") -> Optional[_DartSpan]:
    """The span of the function ``node`` begins (a signature, a closure),
    or None when ``node`` begins none."""
    if node.type == "function_expression":
        return _DartSpan(node.start_byte, node.end_byte)
    if node.type not in ("method_signature", "function_signature", "getter_signature",
                         "setter_signature", *_DART_CONSTRUCTOR_NODES) or (
            node.parent is not None and node.parent.type == "method_signature"):
        return None
    after = node.next_sibling
    if after is not None and after.type == "function_body":
        return _DartSpan(node.start_byte, after.end_byte)
    holder = node.parent if node.parent is not None and node.parent.type == "declaration" else node
    return _DartSpan(node.start_byte, holder.end_byte)


def _dart_field_types(owner: "tree_sitter.Node", source: bytes) -> dict[str, Optional[str]]:
    """The written type of each field ``owner`` (a class, mixin, enum,
    extension or extension type) declares in its body, by name (None when a
    field declares none)."""
    body = next((c for c in owner.children
                 if c.type in ("class_body", "extension_body", "enum_body")), None)
    types: dict[str, Optional[str]] = {}
    for item in body.children if body is not None and owner.type in _DART_OWNER_TYPES else ():
        for value_list in (c for c in item.children if c.type in _DART_VALUE_LIST_TYPES):
            written = _dart_written_type(
                [c for c in item.children if c.end_byte <= value_list.start_byte], source)
            types.update((name, written) for name, _item in _dart_value_names(value_list, source))
    return types


#: The symbol kinds a call in a type's body may name as the type's member:
#: a method binds; a field's or a getter's value is called (no edge).
_DART_MEMBER_KINDS: Final = frozenset({"method", "getter", "field"})


def _dart_members_named(symbols: list[Symbol]) -> dict[str, list[Symbol]]:
    """The file's type members by owner-qualified name (``C.m``), for
    ``own_member.own_members``. Left out: a local function, which Dart names
    like a method of the type around it (``C.inner``), told by its span lying
    inside another callable's."""
    callables = [s for s in symbols if s.span is not None and s.kind in _DART_CALLER_KINDS]
    named: dict[str, list[Symbol]] = {}
    for symbol in symbols:
        span = symbol.span
        if symbol.kind not in _DART_MEMBER_KINDS or span is None or any(
                outer is not symbol and outer.span is not None
                and (outer.span.start_line, outer.span.start_col) < (span.start_line, span.start_col)
                and span.end_line <= outer.span.end_line
                for outer in callables):
            continue
        named.setdefault(symbol.name, []).append(symbol)
    return named


def _dart_returned_type(resolved_sym: Symbol) -> Optional[str]:
    """The class a function or method the analyzer found declares it returns
    (:func:`_extract_dart_return_type_name`): the type of a local its call
    initialises."""
    return _extract_dart_return_type_name(resolved_sym.signature)


@dataclass
class _DartStub:
    """A call reported for the shared linkers (``make_unresolved_edge``)."""

    src: NodeId
    name: str
    line: int
    call_construct: str
    module_hint: str
    argument_count: int
    enclosing_class: Optional[str] = None
    receiver_type_hint: Optional[str] = None
    qualifier: Optional[str] = None
    super_receiver: bool = False
    instantiates: bool = False


class _DartCalls:
    """The call reader of one file: each call shape goes through
    :meth:`read_node`, which binds it (the rule above) or reports it.

    ``facts``: the run's first-pass record; ``symbols``: every symbol of the
    file. ``var_types``: a local's or a parameter's written type, by name,
    each closing with the function that binds it (``ScopedVarTypes``,
    WI-donoz: one dict per file typed a function's untyped local with the
    type another function had given a local or a parameter of that name)."""

    def __init__(
        self, source: bytes, rel: str, symbols: list[Symbol],
        facts: _DartRunFacts, run_id: str,
    ) -> None:
        self.source = source
        self.facts = facts
        self.run_id = run_id
        self.index = symbols_at(symbols)
        self.file_id = make_file_id("dart", rel)
        self.library = facts.library_files(rel)
        self.scope = facts.scope_of(rel)
        directives = facts.directives.get(facts.library_of(rel), [])
        self.uris = _dart_import_uris(directives)
        self.prefixes = {d.prefix for d in directives if d.kind == "import" and d.prefix}
        self.var_types = ScopedVarTypes()
        self.edges: list[Edge] = []
        self.stubs: list[_DartStub] = []
        self.members_named = _dart_members_named(symbols)
        self.fields: dict[tuple[int, int], dict[str, Optional[str]]] = {}
        self.imported: dict[tuple[str, Optional[str]], list[Symbol]] = {}

    # -- where a call is ---------------------------------------------------

    def caller(self, node: "tree_sitter.Node") -> Optional[NodeId]:
        """The id of the symbol whose body holds ``node`` (a function, method,
        getter, setter or constructor, a constructor's initializer list
        included), else of the type whose body does, else the file's; None in
        an annotation."""
        current = node.parent
        while current is not None:
            if current.type == "annotation":
                return None
            decl: Optional["tree_sitter.Node"] = None
            if current.type == "function_body":
                decl = current.prev_named_sibling
            elif current.type == "method_signature":
                decl = current
            elif current.type == "declaration":
                decl = next((c for c in current.children if c.type in _DART_CONSTRUCTOR_NODES), None)
            sym = symbol_declared_by(decl, self.index) if decl is not None else None
            if sym is not None:
                return sym.id if sym.kind in _DART_CALLER_KINDS else None
            current = current.parent
        anchor = enclosing_declared_symbol(node, self.index, _DART_ANCHOR_TYPES)
        return anchor.id if anchor is not None else self.file_id

    def owner(self, node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
        """The class, mixin, enum, extension or extension type around ``node``."""
        current = node.parent
        while current is not None and current.type not in _DART_OWNER_TYPES:
            current = current.parent
        return current

    def own(self, node: "tree_sitter.Node", name: str) -> tuple[bool, Optional[Symbol]]:
        """Whether the type around ``node`` declares a member ``name`` (the
        shared rule, ``own_member.own_members``), and its method if it is
        one. Binding an instance method so is a static-target approximation:
        Dart reads the call as ``this.m()``, dispatched at run time ("Lexical
        Lookup")."""
        found = own_members(node, name, self.index, _DART_ANCHOR_TYPES, self.members_named)
        return bool(found), next((s for s in found if s.kind == "method"), None)

    def field_type(self, node: "tree_sitter.Node", name: str) -> Optional[str]:
        """The written type of the field ``name`` the type around ``node``
        declares, read once per type."""
        owner = self.owner(node)
        key = (owner.start_byte, owner.end_byte) if owner is not None else (0, 0)
        if owner is not None and key not in self.fields:
            self.fields[key] = _dart_field_types(owner, self.source)
        return self.fields.get(key, {}).get(name)

    def local(self, name: str, node: "tree_sitter.Node") -> Optional[_TopLevel]:
        """``name``'s innermost local declaration around ``node``:
        ``("function", symbol)`` for a local function, ``("value", None)``
        for a parameter or a local variable; None when it is no local."""
        current = node
        while current.parent is not None and current.type not in _DART_OWNER_TYPES:
            parent = current.parent
            if parent.type == "block":
                found: Optional[_TopLevel] = None
                for statement in parent.children:
                    if statement.start_byte >= node.start_byte:
                        break
                    found = self.declared_in(statement, name) or found
                if found is not None:
                    return found
            elif parent.type in ("for_statement", "try_statement"):
                # A loop variable is in the loop's scope; a catch parameter in
                # the block after its clause.
                holder = (find_child_by_type(parent, "for_loop_parts") if parent.type == "for_statement"
                          else current.prev_sibling)
                if holder is not None and self.declared_in(holder, name):
                    return _TopLevel("value", None)
            if any(p == name for p, _ in self.parameters(current)):
                return _TopLevel("value", None)
            current = parent
        return None

    def parameters(self, node: "tree_sitter.Node") -> list[tuple[str, Optional[str]]]:
        """The parameters in scope in ``node`` when it is a function's body (a
        function, method, local function, closure, setter, constructor)."""
        if node.type not in ("function_body", "function_expression_body"):
            return []
        sig = node.prev_named_sibling
        if sig is not None and sig.type == "method_signature":
            sig = next((c for c in sig.children if c.type.endswith("signature")), None)
        plist = sig if sig is not None and sig.type == "formal_parameter_list" else (
            find_child_by_type(sig, "formal_parameter_list") if sig is not None else None)
        return _dart_parameters(plist, self.source)

    def declared_in(self, statement: "tree_sitter.Node", name: str) -> Optional[_TopLevel]:
        """``name`` declared by one statement: a local function (with its
        symbol), a local variable, a loop variable or a catch parameter."""
        if statement.type == "local_function_declaration":
            sig = next((n for n in iter_tree(statement) if n.type == "function_signature"), None)
            ident = find_child_by_type(sig, "identifier") if sig is not None else None
            if ident is not None and node_text(ident, self.source) == name:
                return _TopLevel("function", symbol_declared_by(sig, self.index))
            return None
        names: list["tree_sitter.Node"] = []
        for child in [statement, *statement.children] if statement.type == "for_loop_parts" else [statement]:
            if child.type == "local_variable_declaration":
                for definition in (c for c in child.children if c.type == "initialized_variable_definition"):
                    names += [c for c in definition.children if c.type == "identifier"][:1]
                    names += [i for c in definition.children if c.type == "initialized_identifier"
                              for i in c.children if i.type == "identifier"][:1]
            elif child.type == "for_loop_parts":
                names += [c for c in child.children if c.type == "identifier"
                          and c.next_sibling is not None and c.next_sibling.type == "in"]
            elif child.type == "catch_clause":
                parameters = find_child_by_type(child, "catch_parameters")
                names += [c for c in (parameters.children if parameters is not None else ())
                          if c.type == "identifier"]
        return _TopLevel("value", None) if any(node_text(n, self.source) == name for n in names) else None

    def library_decls(self, name: str) -> list[_TopLevel]:
        """The top-level declarations of ``name`` in the caller's library."""
        return [d for f in self.library for d in self.facts.top_level.get(f, {}).get(name, [])]

    def imported_types(self, name: str, prefix: Optional[str] = None) -> list[Symbol]:
        """The types ``name`` means through the file's imports (behind
        ``prefix`` when given), re-exports followed (``declaring_files``),
        asked once per file and name."""
        if (name, prefix) not in self.imported:
            self.imported[(name, prefix)] = self._imported_types(name, prefix)
        return self.imported[(name, prefix)]

    def _imported_types(self, name: str, prefix: Optional[str]) -> list[Symbol]:
        if prefix is not None:
            # Every file of the prefix (one namespace when imports share it).
            asked = [(module, name) for module in self.scope.namespaces(prefix)]
        else:
            bound = self.scope.named(name)
            asked = ([(bound.module, bound.name)] if bound is not None
                     else [(m, name) for m in self.scope.wildcard_modules])

        def declares(file: str, wanted: str) -> bool:
            return any(d.kind in _DART_TYPE_KINDS for d in self.facts.top_level.get(file, {}).get(wanted, []))

        found: list[Symbol] = []
        for module, wanted in asked:
            for file, declared in declaring_files(module, wanted, declares, self.facts.import_scopes):
                found += [d.symbol for d in self.facts.top_level[file][declared]
                          if d.kind in _DART_TYPE_KINDS and d.symbol is not None and d.symbol not in found]
        return found

    def type_named(self, name: str, prefix: Optional[str] = None) -> Optional[tuple[Symbol, str]]:
        """The one class a construction of ``name`` (behind ``prefix``) means
        and what scoped it: the library's (``same_module``), else the one the
        imports name (``import``); None when none, or two."""
        if prefix is None:
            own = [d.symbol for d in self.library_decls(name) if d.kind in _DART_TYPE_KINDS]
            if own:
                return (own[0], resolved_by.SAME_MODULE) if len(own) == 1 and own[0] is not None else None
        found = self.imported_types(name, prefix)
        return (found[0], resolved_by.IMPORT) if len(found) == 1 else None

    def method_of(self, written: Optional[str], name: Optional[str]) -> Optional[Symbol]:
        """The method ``name`` the class ``written`` (``C``, ``p.C``)
        declares, when the type means one class (:meth:`type_named`)."""
        prefix, _, type_name = (written or "").rpartition(".")
        found = self.type_named(type_name, prefix or None) if type_name and name else None
        if found is None:
            return None
        owner = found[0]
        return next((
            s for s in self.facts.symbols.get(owner.path, ())
            if s.kind == "method" and s.name == f"{owner.name}.{name}"
            and owner.span is not None and s.span is not None
            and owner.span.start_line <= s.span.start_line <= owner.span.end_line
        ), None)

    def construction_of(self, written: str, name: str) -> Optional[tuple[Symbol, str]]:
        """The class ``written.name(..)`` constructs, and what scoped it:
        ``p.C(..)`` (``written`` an import prefix, ``name`` its class), or a
        named constructor the class ``written`` declares (``C.named(..)``,
        ``p.C.named(..)``). None for anything else (a static method)."""
        if written in self.prefixes:
            return self.type_named(name, written)
        prefix, _, type_name = written.rpartition(".")
        found = self.type_named(type_name, prefix or None)
        if found is None:
            return None
        owner = found[0]
        named = f"{owner.name}.{owner.name}.{name}"
        return found if any(s.kind == "constructor" and s.name == named
                            for s in self.facts.symbols.get(owner.path, ())) else None

    def constructs(self, name: str, decls: list[_TopLevel]) -> bool:
        """A bare ``name(..)`` is a construction: ``name`` is a type of the
        library, or, the library declaring nothing of the name, one its
        imports name (such an invocation "is treated as ``new i``":
        "Unqualified Invocation")."""
        return any(d.kind in _DART_TYPE_KINDS for d in decls) or (
            not decls and bool(self.imported_types(name)))

    # -- what a receiver is ------------------------------------------------

    def receiver(
        self, head: "tree_sitter.Node", selectors: list["tree_sitter.Node"],
    ) -> tuple[str, Optional[str]]:
        """What ``head`` + ``selectors`` is as a receiver: ``("this",
        None)``, ``("super", None)``, ``("qualifier", written)`` (an import
        prefix or a type: the call names its owner) or ``("value", written
        type or None)``."""
        if head.type in ("this", "super") and not selectors:
            return (head.type, None)
        if head.type in ("new_expression", "const_object_expression") and not selectors:
            return ("value", self.constructed_type(head))
        if head.type == "this" and len(selectors) == 1:
            return ("value", self.field_type(head, _dart_member_name(selectors[0], self.source) or ""))
        if head.type != "identifier":
            return ("value", None)
        text = node_text(head, self.source)
        if selectors:
            member = _dart_member_name(selectors[0], self.source)
            if len(selectors) == 1 and member is not None and self.imported_types(member, text):
                return ("qualifier", f"{text}.{member}")
            constructed = (len(selectors) == 1 and _dart_is_call(selectors[0]) and self.local(text, head) is None
                           and self.constructs(text, self.library_decls(text)))
            return ("value", text if constructed else None)
        if self.local(text, head) is not None:
            return ("value", self.var_types.get(text))
        if self.own(head, text)[0]:
            return ("value", self.field_type(head, text))
        decls = self.library_decls(text)
        if self.scope.namespaces(text) or any(d.kind in _DART_TYPE_KINDS for d in decls) or (
                not decls and self.imported_types(text)):
            return ("qualifier", text)
        values = [d.type for d in decls if d.kind == "value"]
        return ("value", values[0] if len(values) == 1 else None)

    # -- the reader --------------------------------------------------------

    def read_node(self, node: "tree_sitter.Node") -> None:
        """One node of the walk: a call selector, a cascade call or a
        construction is read; a declaration types its name; a function
        opens the scope its parameters and locals close with.

        Not named ``read``: ``scripts/check-allowlist-commands`` binds a
        method called on an unknown receiver (``response.read()``) to every
        class that defines that name when few do, so a ``read`` here would
        put the analyzer registry inside the install commands' reach."""
        self.var_types.close_scopes_before(node)
        scope = _dart_function_span(node)
        if scope is not None:
            self.var_types.open_scope(scope)
        arguments = find_child_by_type(node, "argument_part") if node.type == "selector" else None
        if arguments is not None:
            head, selectors = _dart_chain(node)
            if head is not None:
                self.call(head, selectors, arguments)
        elif node.type == "cascade_section":
            self.cascade(node)
        elif node.type in ("new_expression", "const_object_expression"):
            self.construction(node)
        elif node.type == "initialized_variable_definition":
            self.declare(node)
        elif node.type == "formal_parameter_list":
            for name, written in _dart_parameters(node, self.source):
                if written:
                    self.var_types[name] = written
        elif node.type == "for_loop_parts":
            loop = next((c for c in node.children if c.next_sibling is not None
                         and c.next_sibling.type == "in"), None)
            written = _dart_written_type(
                [c for c in node.children if loop is not None and c.end_byte <= loop.start_byte],
                self.source)
            if loop is not None and written:
                self.var_types[node_text(loop, self.source)] = written

    def declare(self, node: "tree_sitter.Node") -> None:
        """``T x = ..`` types ``x`` as ``T``; ``var x = new T(..)`` or
        ``T(..)`` as ``T``; ``var x = f(..)`` as ``f``'s declared return
        type when ``f`` is a local function or a function of the library;
        ``var x = r.m(..)`` as ``m``'s when the class of ``r`` declares it."""
        ident = find_child_by_type(node, "identifier")
        if ident is None:  # pragma: no cover - the grammar names every definition
            return
        written = _dart_written_type([c for c in node.children if c.end_byte <= ident.start_byte], self.source)
        after = [c for c in node.children if c.start_byte > ident.end_byte and c.type != "="]
        if written is None and after and after[0].type in ("new_expression", "const_object_expression"):
            written = self.constructed_type(after[0])
        elif written is None and len(after) >= 2 and after[0].type == "identifier" and _dart_is_call(after[1]):
            _, written = self.receiver(after[0], after[1:2])
            callee = node_text(after[0], self.source)
            local = self.local(callee, after[0])
            decls = [local] if local is not None else self.library_decls(callee)
            if written is None and len(decls) == 1 and decls[0].kind == "function" and decls[0].symbol is not None:
                written = _dart_returned_type(decls[0].symbol)
        elif written is None and len(after) >= 3 and after[0].type == "identifier" and _dart_is_call(after[2]):
            what, receiver_type = self.receiver(after[0], [])
            member = _dart_member_name(after[1], self.source)
            built = (self.construction_of(receiver_type, member)
                     if what == "qualifier" and receiver_type is not None and member is not None else None)
            method = self.method_of(receiver_type, member) if what == "value" else None
            # The type as written: ``p.C`` for ``p.C(..)``, ``C`` for ``C.named(..)``.
            written = (f"{receiver_type}.{member}" if receiver_type in self.prefixes else receiver_type) if (
                built is not None) else (_dart_returned_type(method) if method is not None else None)
        if written:
            self.var_types[node_text(ident, self.source)] = written

    def call(
        self, head: "tree_sitter.Node", selectors: list["tree_sitter.Node"],
        arguments: "tree_sitter.Node",
    ) -> None:
        """``f(..)``, ``r.m(..)``, ``p.f(..)``, ``C.m(..)``, ``this.m(..)``,
        ``super.m(..)``: the callee is the head or the last selector's name."""
        if not selectors:
            if head.type == "identifier":
                self.bare(node_text(head, self.source), head, arguments)
            return
        name = _dart_member_name(selectors[-1], self.source)
        if name is not None:
            self.member_call(name, head, selectors[:-1], arguments)

    def cascade(self, section: "tree_sitter.Node") -> None:
        """``r..m(..)``: a method of the cascade's target ``r``."""
        named = [c for c in section.children if c.type not in ("..", "?..")]
        if [c.type for c in named] != ["cascade_selector", "argument_part"]:
            return
        ident = find_child_by_type(named[0], "identifier")
        first = section
        while first.prev_sibling is not None and first.prev_sibling.type == "cascade_section":
            first = first.prev_sibling
        head, selectors = _dart_chain(first)
        if ident is not None and head is not None:
            self.member_call(node_text(ident, self.source), head, selectors, named[1])

    def bare(self, name: str, head: "tree_sitter.Node", arguments: "tree_sitter.Node") -> None:
        """``f(..)``: a local function, the enclosing type's method, the
        library's function; else reported, for the imports and the hierarchy."""
        caller = self.caller(head)
        if caller is None:
            return
        local = self.local(name, head)
        if local is not None:
            if local.symbol is not None:
                self.bind(caller, local.symbol, head, resolved_by.LEXICAL_SCOPE)
            return
        declared, method = self.own(head, name)
        if declared:
            if method is not None:
                self.bind(caller, method, head, resolved_by.OWN_TYPE)
            return
        decls = self.library_decls(name)
        if len(decls) == 1 and decls[0].kind == "function" and decls[0].symbol is not None:
            self.bind(caller, decls[0].symbol, head, resolved_by.SAME_MODULE)
        elif self.constructs(name, decls):
            self.instantiate(self.type_named(name), name, head, arguments)
        elif not (len(decls) == 1 and decls[0].kind == "value"):
            self.report(
                caller, name, head, arguments, call_construct="function",
                module_hint=self.uris.get(name),
                enclosing_class=_find_enclosing_class(head, self.source),
            )

    def member_call(
        self, name: str, head: "tree_sitter.Node", selectors: list["tree_sitter.Node"],
        arguments: "tree_sitter.Node",
    ) -> None:
        """``name`` called on the receiver ``head`` + ``selectors``."""
        caller = self.caller(head)
        if caller is None:
            return
        what, written = self.receiver(head, selectors)
        if what == "this":
            declared, method = self.own(head, name)
            if method is not None:
                self.bind(caller, method, head, resolved_by.OWN_TYPE, construct="method")
            elif not declared:
                self.report(caller, name, head, arguments, call_construct="method",
                            enclosing_class=_find_enclosing_class(head, self.source))
        elif what == "super":
            self.report(caller, name, head, arguments, call_construct="method",
                        enclosing_class=_find_enclosing_class(head, self.source), super_receiver=True)
        elif what == "qualifier" and written is not None:
            built = self.construction_of(written, name)
            if built is not None:
                self.bind(caller, built[0], head, built[1], instantiates=True)
            else:
                self.report(caller, name, head, arguments, call_construct="function",
                            qualifier=written, module_hint=self.uris.get(written.partition(".")[0]))
        else:
            self.report(caller, name, head, arguments, call_construct="method",
                        receiver_type_hint=written)

    def constructed(self, node: "tree_sitter.Node") -> tuple[Optional[str], Optional[str]]:
        """The import prefix and the class a ``new`` / ``const`` expression
        names. The grammar reads ``new p.C()`` as it reads ``new C.named()``
        (a type, then an identifier): the first is a prefix when the
        library's imports declare it one."""
        types = [node_text(c, self.source) for c in node.children if c.type == "type_identifier"]
        named = find_child_by_type(node, "identifier")
        if len(types) == 1 and named is not None and types[0] in self.prefixes:
            return types[0], node_text(named, self.source)
        return (types[0] if len(types) > 1 else None), (types[-1] if types else None)

    def construction(self, node: "tree_sitter.Node") -> None:
        """``new C(..)``, ``const p.C.named(..)``: an ``instantiates`` edge to
        the class the name means, else a stub of the type as written."""
        prefix, name = self.constructed(node)
        if name is not None:
            self.instantiate(self.type_named(name, prefix), name, node, node, prefix)

    def instantiate(
        self, found: Optional[tuple[Symbol, str]], name: str,
        at: "tree_sitter.Node", arguments: "tree_sitter.Node", prefix: Optional[str] = None,
    ) -> None:
        """An ``instantiates`` edge, from the caller of ``at``, to the class
        found, else a stub of the type as written."""
        caller = self.caller(at)
        if caller is None:
            return
        if found is not None:
            self.bind(caller, found[0], at, found[1], instantiates=True)
        else:
            self.report(caller, name, at, arguments, call_construct="constructor",
                        qualifier=prefix, instantiates=True,
                        module_hint=self.uris.get(prefix or name))

    def constructed_type(self, node: "tree_sitter.Node") -> Optional[str]:
        """The type a ``new`` / ``const`` expression constructs, as written
        (``p.C``)."""
        prefix, name = self.constructed(node)
        return f"{prefix}.{name}" if prefix and name else name

    # -- emission ----------------------------------------------------------

    def bind(
        self, caller: NodeId, target: Symbol, at: "tree_sitter.Node", scoped: str,
        *, instantiates: bool = False, construct: str = "function",
    ) -> None:
        """A resolved edge, marked with what scoped it."""
        self.edges.append(Edge.create(
            src=caller, dst=target.id, edge_type="calls" if not instantiates else "instantiates",
            line=at.start_point[0] + 1,
            origin=PASS_ID, origin_run_id=self.run_id, evidence_type="ast_call",
            resolution_score=1.0,
            meta={"call_construct": "constructor" if instantiates else construct},
            resolved_by=scoped,
        ))

    def report(
        self, caller: NodeId, name: str, at: "tree_sitter.Node", arguments: "tree_sitter.Node",
        *, call_construct: str, module_hint: Optional[str] = None,
        enclosing_class: Optional[str] = None, receiver_type_hint: Optional[str] = None,
        qualifier: Optional[str] = None, super_receiver: bool = False, instantiates: bool = False,
    ) -> None:
        """A call for the shared linkers, emitted by :meth:`finish`."""
        self.stubs.append(_DartStub(
            src=caller, name=name, line=at.start_point[0] + 1, call_construct=call_construct,
            module_hint=module_hint or "external", argument_count=_dart_argument_count(arguments),
            enclosing_class=enclosing_class, receiver_type_hint=receiver_type_hint,
            qualifier=qualifier, super_receiver=super_receiver, instantiates=instantiates,
        ))

    def finish(self) -> list[Edge]:
        """The edges: binds, then stubs. The stubs of one callee from one
        caller are ONE edge after finalize, which keeps the first's facts and
        every site's line: a group whose sites write different argument
        counts states none (WI-sodor)."""
        counts: dict[tuple[NodeId, str, str, bool], set[int]] = {}
        for stub in self.stubs:
            counts.setdefault((stub.src, stub.name, stub.module_hint, stub.instantiates), set()).add(
                stub.argument_count)
        for stub in self.stubs:
            agreed = len(counts[(stub.src, stub.name, stub.module_hint, stub.instantiates)]) == 1
            self.edges.append(make_unresolved_edge(
                "dart", stub.src, stub.name, stub.line, PASS_ID, self.run_id,
                module_hint=stub.module_hint, call_construct=stub.call_construct,
                enclosing_class=stub.enclosing_class, receiver_type_hint=stub.receiver_type_hint,
                qualifier=stub.qualifier, super_receiver=stub.super_receiver,
                instantiates=stub.instantiates,
                argument_count=stub.argument_count if agreed else None,
            ))
        return self.edges


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    file_symbols: list[Symbol],
    facts: _DartRunFacts,
    run_id: str,
) -> list[Edge]:
    """The import and call-family edges of one file (the calls: :class:`_DartCalls`)."""
    edges: list[Edge] = []
    file_id = make_file_id("dart", file_path)
    calls = _DartCalls(source, file_path, file_symbols, facts, run_id)
    for node in iter_tree(tree.root_node):
        if node.type == "import_or_export":
            import_path = _extract_import_path(node, source)
            if import_path:
                edges.append(Edge.create(
                    src=file_id,
                    dst=f"dart:{import_path}:0-0:module:module",
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    evidence_type="import",
                ))
        else:
            calls.read_node(node)
    return edges + calls.finish()


# ---------------------------------------------------------------------------
# Inheritance (WI-lahub)
# ---------------------------------------------------------------------------
#
# Dart spells four type-to-type relations, each in its own clause:
#
#   class C extends B with M1, M2 implements I, J { }   (also enum: with/implements)
#   mixin M on B, B2 implements I { }
#
# The analyzer emits these edges itself instead of handing a base list to the
# shared ``inheritance`` linker, because only the CLAUSE separates
# ``extends`` from ``implements`` in Dart: the language has no ``interface``
# kind (every class declares an implicit interface, and ``abstract class`` is
# what an interface is written as), so the linker's label — keyed on whether
# the TARGET is an interface/trait/protocol — would print every Dart
# ``implements`` as ``extends``. Its maps also index no ``mixin`` kind, so a
# ``with`` clause would vanish there.
#
# Clause -> label:
#   extends    -> ``extends``     (ast_extends)
#   implements -> ``implements``  (ast_implements), whatever the source kind:
#                 Dart writes it ``implements`` from a class, an enum and a
#                 mixin alike, and none of those is an abstract-by-kind source
#   with       -> ``includes``    (ast_includes) — a mixin application, the
#                 relation Ruby's ``include`` already carries in this graph
#   on         -> ``extends``     (ast_extends) — a mixin's superclass
#                 constraint: ``super`` inside the mixin IS that type, and the
#                 mixin's members override its members
#
# ``extension E on T`` is NOT inheritance (static extension members), and a
# type-parameter bound (``class G<T extends Num>``) names no base; neither is
# read. A base is resolved over every class and mixin of the run: the
# candidate in the same file, else the only candidate, else the first by id
# flagged as an INV-zuhub fallback (confidence 0.5 +
# ``meta["disambiguation_fallback"]``) — the cascade
# ``inheritance.resolve_target_symbol`` applies. A base with no in-tree
# candidate and no in-tree symbol of that name keeps its relationship as an
# unresolved edge to the ``external`` sentinel module
# (``dart:external:0-0:<Name>:unresolved``), the shape that linker's WI-jubag
# Approach C mints for every other OO language; an in-tree name of another
# kind (a function, a typedef the analyzer does not emit as a type) is
# dropped rather than turned into a false external.

#: Declaration node -> the kind Pass 1 emits for it.
_DART_HERITAGE_DECLS: dict[str, str] = {
    "class_definition": "class",
    "mixin_declaration": "mixin",
    "enum_declaration": "enum",
}

#: Kinds a Dart heritage clause can name (a ``mixin class`` is kind class).
_DART_SUPERTYPE_KINDS = frozenset({"class", "mixin"})

#: Edge label -> evidence type.
_DART_HERITAGE_EVIDENCE: dict[str, str] = {
    "extends": "ast_extends",
    "implements": "ast_implements",
    "includes": "ast_includes",
}

#: Tokens that may continue a mixin's ``on`` clause.
_DART_TYPE_LIST_TOKENS = frozenset({"type_identifier", ".", ",", "type_arguments"})


@dataclass(frozen=True)
class _HeritageRef:
    """One base named in one heritage clause of one declared type."""

    src: Symbol
    base: str  # the type's own name: ``p.Mx<T>`` -> ``Mx``
    edge_type: str
    line: int


def _dart_type_list(
    nodes: Iterable["tree_sitter.Node"], source: bytes,
) -> list[tuple[str, int]]:
    """``(name, line)`` per comma-separated type in a heritage clause.

    The grammar lays a clause out flat — ``implements p . Other
    type_arguments , Shape`` — so a qualified type is consecutive
    ``type_identifier`` tokens joined by ``.``; its LAST one is the type.
    Type arguments are a nested node and name no base.
    """
    groups: list[list["tree_sitter.Node"]] = [[]]
    for node in nodes:
        if node.type == ",":
            groups.append([])
        elif node.type == "type_identifier":
            groups[-1].append(node)
    return [
        (node_text(group[-1], source), group[0].start_point[0] + 1)
        for group in groups
        if group
    ]


def _dart_mixin_on_clause(decl: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The tokens of a mixin's ``on`` clause (the grammar does not wrap it)."""
    tokens: list["tree_sitter.Node"] = []
    in_clause = False
    for child in decl.children:
        if child.type == "on":
            in_clause = True
        elif in_clause and child.type in _DART_TYPE_LIST_TOKENS:
            tokens.append(child)
        elif in_clause:
            break
    return tokens


def _dart_heritage_clauses(
    decl: "tree_sitter.Node", source: bytes,
) -> list[tuple[str, str, int]]:
    """``(edge_type, base, line)`` for every base a type declaration names."""
    out: list[tuple[str, str, int]] = []

    def add(edge_type: str, nodes: Iterable["tree_sitter.Node"]) -> None:
        out.extend((edge_type, n, ln) for n, ln in _dart_type_list(nodes, source))

    for child in decl.children:
        if child.type == "superclass":
            add("extends", child.children)
            mixins = find_child_by_type(child, "mixins")
            if mixins is not None:
                add("includes", mixins.children)
        elif child.type == "mixins":
            add("includes", child.children)
        elif child.type == "interfaces":
            add("implements", child.children)
    if decl.type == "mixin_declaration":
        add("extends", _dart_mixin_on_clause(decl))
    return out


def _collect_heritage(
    tree: "tree_sitter.Tree", source: bytes, symbols: list[Symbol],
) -> list[_HeritageRef]:
    """Pass-1 record of every heritage clause, keyed to its declared symbol.

    The declaration is matched to its symbol by POSITION (``symbols_at``):
    Pass 1 spans a class/mixin/enum from its declaration node's start.
    """
    index = symbols_at(symbols)
    refs: list[_HeritageRef] = []
    for node in iter_tree(tree.root_node):
        kind = _DART_HERITAGE_DECLS.get(node.type)
        if kind is None:
            continue
        sym = symbol_declared_by(node, index)
        if sym is None or sym.kind != kind:
            # ``class A = B with M;`` (a mixin application class) gets no
            # symbol from Pass 1, so there is no source to hang its edges on.
            continue
        refs.extend(
            _HeritageRef(sym, base, edge_type, line)
            for edge_type, base, line in _dart_heritage_clauses(node, source)
        )
    return refs


def _pick_supertype(
    ref: _HeritageRef, candidates: list[Symbol],
) -> tuple[Optional[Symbol], bool]:
    """``(target, is_fallback)``: same file, else the only one, else first by id."""
    others = [c for c in candidates if c.id != ref.src.id]
    if not others:
        return None, False
    if len(others) == 1:
        return others[0], False
    same_file = [c for c in others if c.path == ref.src.path]
    if len(same_file) == 1:
        return same_file[0], False
    return min(others, key=lambda c: c.id), True


def _heritage_edges(
    refs: list[_HeritageRef], symbols: list[Symbol], run: "AnalysisRun",
) -> list[Edge]:
    """Resolve the run's heritage records into inheritance edges."""
    supertypes = SymbolByName()
    for sym in symbols:
        if sym.kind in _DART_SUPERTYPE_KINDS:
            supertypes.add(sym)
    intree_names = {s.name for s in symbols}

    edges: list[Edge] = []
    for ref in refs:
        target, is_fallback = _pick_supertype(ref, supertypes.lookup(ref.base))
        if target is not None:
            dst: str = target.id
        elif ref.base in intree_names:
            continue  # an in-tree name: not a supertype, and not an external
        else:
            dst = f"dart:external:0-0:{ref.base}:unresolved"
        edges.append(Edge.create(
            src=ref.src.id,
            dst=dst,
            edge_type=ref.edge_type,
            line=ref.line,
            confidence=0.5 if is_fallback else 0.95,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type=_DART_HERITAGE_EVIDENCE[ref.edge_type],
            is_resolved=target is not None,
            meta={"disambiguation_fallback": True} if is_fallback else None,
        ))
    return edges



class DartAnalyzer(TreeSitterAnalyzer):
    """Dart language analyzer using tree-sitter-language-pack."""

    lang = "dart"
    file_patterns: ClassVar[list[str]] = ["*.dart"]
    language_pack_name = "dart"
    create_file_symbols = True
    #: Pass 1 only adds to the heritage records and the run facts' per-file
    #: tables; Pass 2 reads them and keeps nothing: both passes may run in
    #: forked workers.
    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads the run facts from ``self`` and writes nothing. Pass 2 may
    #: run in forked workers.
    declares_pass2_facts: ClassVar[bool] = True

    #: WI-lahub: heritage clauses recorded in Pass 1, resolved in
    #: ``post_process`` once every file's classes and mixins exist. A list only
    #: while ``analyze()`` runs (None outside it), so a run never replays the
    #: previous one's records. Per-run instance state, like the base class's
    #: ``_field_type_registry``: one analyzer instance serves one run at a time.
    _heritage_refs: Optional[list[_HeritageRef]] = None

    #: ADR-0064: each file's directives, top-level declarations and table,
    #: recorded in Pass 1 for the call reader of Pass 2; the tables are handed
    #: over in ``AnalysisResult.import_scopes``. Set only while ``analyze()``
    #: runs, as ``_heritage_refs``.
    _facts: Optional[_DartRunFacts] = None

    def analyze(
        self, repo_root: Path, max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """The base two-pass run, bracketed by the run's records, with one
        ``ImportScope`` per file handed over (ADR-0064)."""
        self._heritage_refs = []
        self._facts = _DartRunFacts(packages=_dart_packages(repo_root))
        try:
            result = super().analyze(repo_root, max_files)
            result.import_scopes = self._facts.import_scopes
            return result
        finally:
            self._heritage_refs = None
            self._facts = None

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract symbols from a Dart file, recording its heritage clauses,
        its directives, its top-level declarations and its table."""
        analysis = FileAnalysis()
        # ``add_symbol`` gives a second same-name declaration on one line its
        # ``@<column>`` (ADR-0036 Ruling 1) before the edge pass reads an id
        # off a symbol, and keys each shape source by the final id.
        symbols = _extract_symbols_from_file(
            tree, source, rel_path, run.execution_id, analysis)
        for sym in symbols:
            analysis.symbol_by_name[sym.name] = sym
        if self._heritage_refs is not None:
            self._heritage_refs.extend(_collect_heritage(tree, source, symbols))
        if self._facts is not None:
            directives = _dart_directives(tree, source)
            self._facts.directives[rel_path] = directives
            self._facts.top_level[rel_path] = _dart_top_level(tree, source, symbols)
            self._facts.symbols[rel_path] = symbols
            self._facts.import_scopes[rel_path] = _dart_import_scope(
                directives, rel_path, self._facts.packages)
        return analysis

    def fresh_pass1_state(self) -> "tuple[list[_HeritageRef], _DartRunFacts]":
        """Empty Pass-1 records, put on ``self`` for a forked worker. A
        worker sends them back with its files' analyses, in one message, so
        the symbols they hold are those analyses' symbols."""
        packages = self._facts.packages if self._facts is not None else {}
        self._heritage_refs, self._facts = [], _DartRunFacts(packages=packages)
        return self._heritage_refs, self._facts

    def merge_pass1_state(self, state: "tuple[list[_HeritageRef], _DartRunFacts]") -> None:
        """Add a worker's records to the run's, in file order."""
        refs, facts = state
        if self._heritage_refs is not None:
            self._heritage_refs.extend(refs)
        if self._facts is not None:
            self._facts.directives.update(facts.directives)
            self._facts.top_level.update(facts.top_level)
            self._facts.symbols.update(facts.symbols)
            self._facts.import_scopes.update(facts.import_scopes)


    def post_process(
        self,
        symbols: list[Symbol],
        edges: list[Edge],
        usage_contexts: list["UsageContext"],
        run: "AnalysisRun",
    ) -> tuple[list[Symbol], list[Edge], list["UsageContext"]]:
        """Resolve the run's heritage clauses into inheritance edges, and give
        each part file its library's table (once every edge is read, so no
        file's calls saw a part's table half made)."""
        if self._facts is not None:
            facts = self._facts
            parts = [rel for rel in facts.directives if facts.library_of(rel) != rel]
            for rel in parts:
                facts.import_scopes[rel] = facts.scope_of(rel)
        edges = edges + _heritage_edges(self._heritage_refs or [], symbols, run)
        return symbols, edges, usage_contexts

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call, import, and instantiation edges from a Dart file.

        The run-wide registry and resolver are not read: a call the file does
        not bind on Dart's rule goes to the shared linkers (ADR-0064)."""
        facts = self._facts if self._facts is not None else _DartRunFacts(packages={})
        return _extract_edges_from_file(
            tree, source, rel_path,
            # Every symbol of the file: ``local_symbols`` keeps one per name,
            # and a call is anchored on its declaration by position.
            self.file_symbols(local_symbols), facts, run.execution_id,
        )


_analyzer = DartAnalyzer()


def is_dart_tree_sitter_available() -> bool:
    """Check if tree-sitter with Dart grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("dart")
def analyze_dart(repo_root: Path) -> AnalysisResult:
    """Analyze Dart files in a repository.

    Returns an AnalysisResult with symbols, edges, and provenance.
    If tree-sitter-language-pack is not available, returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
