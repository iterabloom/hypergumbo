# SPDX-License-Identifier: AGPL-3.0-or-later
"""C# analysis pass using tree-sitter-c-sharp.

This analyzer uses tree-sitter to parse C# files and extract:
- Class declarations, and record declarations (``record``, ``record class``,
  ``record struct``) as kind ``record`` through the same branch: bases,
  attributes and members like a class's, so their members are not bare
  names (WI-zukat)
- Interface declarations
- Struct declarations
- Enum declarations
- Method declarations (inside classes/structs); an extension method (first
  parameter ``this T x``) records ``meta["extension_receiver"]``, ``T`` as
  written, which the ``receiver_type_dispatch`` linker reads to bind
  ``x.M()`` on a receiver whose ``receiver_type_hint`` names ``T``
- Constructor declarations
- A method and a local function record ``meta["return_type"]``, the type
  their declaration returns as written, type arguments kept (``Task<User>``,
  ``Foo?``, ``Outer.Inner``; ``_csharp_return_type``), no key for ``void``;
  the shared pass reads it to type a receiver a stub says is the method's
  result (``receiver_origin``)
- Every method, constructor, operator, conversion operator and destructor
  records ``meta["parameters"]`` (``_csharp_parameters``: one
  ``overload_arity.parameter_entry`` per parameter its declaration node
  lists, ``[]`` for none; the key is left out when the list does not parse
  or holds a preprocessor directive, ``#if`` / ``#else`` around a
  parameter, which ``overload_arity`` reads as an unknown arity):
  ``int p = 0`` has a default,
  ``params T[] xs`` and ``__arglist`` are variadic, an extension method's
  ``this`` parameter is the receiver. An indexer, a property, a field and an
  event write no key. Every call stub records ``argument_count``, the
  arguments its list writes (``_argument_count``), and every call and
  construction stub ``arguments``, what the caller's code says each one is
  (``_argument_entries``: its label, a literal's or a declared variable's
  type, the type a ``new`` / cast / ``typeof`` / ``this`` writes, or the
  shape of a lambda, a method group or ``null``), which the shared pass
  judges against each overload's parameter types. A method and a local
  function record ``meta["type_arity"]``, how many type parameters they
  declare themselves, and every call stub ``type_argument_count``, how many
  type arguments the call writes (``_type_argument_count``; a bare
  ``M<T>()`` is a call too): overloads that differ only in their generic
  arity (``Handle()`` / ``Handle<TException>()``) are told apart by it,
  here and in the shared pass (``overload_arity.by_type_arguments``;
  WI-tosut part b). The shared pass leaves
  out the overloads that cannot take that many, and so does the analyzer's
  own bind (``members`` in ``_extract_edges_from_file``), which binds a
  call only when ONE overload is left (``one``): of several, the
  arguments' types decide, which only the shared pass judges, so the stub
  is handed over with its facts and a tie there stays unresolved with its
  candidates (ADR-0064 ruling 4)
- Property declarations, whose stable_id is the ADR-0035 producer formula
  (``make_typed_stable_id`` over the declared type and the namespace/type
  chain), not the backstop floor key (WI-tusad). Methods, constructors,
  fields, enum members and the WI-binap members hash the FULL chain of block
  namespaces and types (``_csharp_scope``: ``A.Inner.Go``, not the emitted
  nearest-owner name ``Inner.Go``), and classes, interfaces, structs and
  enums mint ``overload_arity.scoped_table_stable_id`` over it, so two nested
  ``class Inner``, or two in sibling namespace blocks, do not share one
  bare-name table key and deleting the first does not move the second's ids
  (INV-fabih). A file-scoped namespace is single per file and not in the
  chain.
- A class, record or interface (not a ``struct``) records its base list in
  ``meta["base_classes"]``; the inheritance linker turns it into ``extends``
  / ``implements`` edges; an interface records its bases too, so
  ``interface IChild : IBase`` gets its edge (WI-ruzid).
  The emitted ``qualified_name`` carries every enclosing namespace, the
  file-scoped one included (``A.B.C.Go``, ``N.M.K``).
- Every type symbol (class, record, interface, struct, enum) records
  ``meta["type_arity"]``, the number of type parameters its declaration
  takes, ``0`` for a non-generic one and never omitted: ``Policy`` and
  ``Policy<TResult>`` share ``name`` and ``qualified_name`` and are two types,
  which the ``inherited_calls`` linker tells apart by this count and the type
  arguments a hint carries (ADR-0064). Not hashed: no id moves.
- Indexers (``subscript``, named ``Type.this[]``), operators and conversion
  operators (``method``, ``Type.operator+`` / ``Type.operator int``),
  destructors (``method``, ``Type.~Type``) and events declared with
  ``add`` / ``remove`` accessors (``event``) (WI-binap)
- Field declarations, one ``field`` symbol per declarator (WI-jusus)
- The signature of a method, constructor, indexer and operator
  (``_format_csharp_params``) writes each parameter's modifiers (``ref``,
  ``out``, ``in``, ``this``, ``scoped``, ``readonly``), its type as written
  whatever node kind spells it (a tuple, ``A::B``, ``delegate*<int, void>``,
  ``scoped Span<int>``) and its name, a ``params`` array (which the grammar
  puts in the parameter list, not in a ``parameter`` node) and ``__arglist``;
  the method's return type is its ``returns`` field, whatever its kind. This
  text is hashed into the typed stable_id (``normalize_csharp_signature``,
  the types-first family's rule applied one type at a time, keeping the
  modifiers and tuple types, and each type's qualifier as written), so
  ``F(ref int x)`` and ``F(int x)`` do not share an id, nor ``F(A.B x)`` and
  ``F(C.B x)``. Before, only seven type node kinds
  were written and the rest of the parameter, or the return type, was
  dropped.
- Enum members, each a ``field`` symbol named ``Enum.Member`` (WI-duguk)
- Delegates (``type``, named as a type is, hashing the delegate's
  signature), local functions (``function``, named ``Type.Member.Local``,
  their chain labelling each enclosing member by name and hashed signature,
  an accessor by its keyword), the properties a positional record's
  parameters declare (``R.A``, minted as the property they declare) and
  field-like events (``event``, one per declarator) (WI-lusof)
- The halves of one ``partial`` declaration in one file (a partial class's
  two bodies, a partial method's declaration and implementation) are ONE
  symbol, the first half, which keeps its ids and absorbs the others' base
  lists, attributes and modifiers (``_merge_partial_halves``; WI-lusof).
  Halves in two files stay two symbols (their paths differ).
- Function call relationships (including chained field type resolution)
- ``decorated_by`` edges from C# attributes
- ``references`` edges for method-group references (a method named as a
  value rather than invoked), tagged ``meta.ref_construct="method_group"``
- Using directives (imports)
- Object instantiation. ``new T(..)`` is ONE ``instantiates`` edge, to the
  type ``T``; where one constructor of ``T`` is found, a ``calls`` edge from
  the same caller at the same line goes to it, marked
  ``call_construct="constructor"``. A construction, unlike a call, is still
  bound here by name: this file's declarations first, else the run's, and
  only a kind a ``new`` constructs (``_CONSTRUCTED_KINDS``; a property or
  method of the name is none, WI-hovul) of the type arity it writes
  (``_builds``). Of several constructors of the name in the run, those of
  the type arity the construction writes are kept (``new Policy<int>()``
  builds ``Policy<TResult>``; ``_constructor_owners``; none kept: the type
  of that arity declares none), then those that take its argument count
  (``overload_arity.best_by_arity``): one left is the constructor, whose
  declaring type takes the ``instantiates`` edge; several are a tie the
  arguments' types decide, so the construction becomes an unresolved stub
  of the type carrying the tied constructors as ``candidates`` (ADR-0064
  ruling 4), which the shared pass binds to the type. A type that declares
  no constructor gets the type edge alone. A type no declaration of the
  run names (``new List<int>()``), or one written through its namespace
  (``new System.Text.StringBuilder()``), becomes an unresolved stub of the
  type as written, which the linkers bind.
- ADR-0015 dataflow annotation on the emitted edges

If tree-sitter with C# support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
1. Check if tree-sitter-c-sharp is available
2. If not available, return skipped result (not an error)
3. Two-pass analysis:
   - Pass 1: Parse all files, extract all symbols into global registry, and
     read each file's ``using`` directives once (``_csharp_usings``): the
     stable-id type names, the base hints, and the table handed to the
     linkers in ``AnalysisResult.import_scopes`` (ADR-0064, piece b), which
     says which usings are in scope in the file: its own, then those of its
     project, every ``global using`` of the project's files and the MSBuild
     ``<Using>`` items of its project files (``_csharp_project_usings``)
   - Pass 2: Detect calls, instantiations, using directives and method-group
     references
     - A call is bound here only on C#'s own evidence in this file: the
       enclosing type's own method (``own_type``) or a method of the
       receiver's known type (``receiver_type``). Every other call is
       emitted unresolved with the facts the shared pass reads
       (``receiver_type_hint``, ``qualifier``, ``enclosing_class``,
       ``super_receiver``, and ``receiver_origin`` for a receiver that is a
       call's result; see ``_extract_edges_from_file``), and ``inherited_calls`` decides from
       the file's table; neither the file's short-name table nor a run-wide
       lookup of the callee's name binds a call (ADR-0064). An unresolved
       call's module slot is the receiver only when that names a type
       (``_csharp_unresolved_module``), else ``external``.
     - A null-conditional call ``x?.M()`` is a call of ``M`` on ``x``, read
       as ``x.M()`` is (the same typing of ``x``, the same stub facts), except
       that ``x`` is never a type (C# refuses ``T?.M()``): no ``qualifier``,
       no module slot (``_call_parts``; WI-mozub). Left as they were:
       ``x?.y?.M()`` and ``x?.y.M()`` (a call on the property read ``x?.y``,
       stating nothing, as ``x.y.M()`` does), ``x?[i].M()`` (an indexer's
       result), ``x?[i]()`` and ``x?.F()()`` (a delegate's call: no name).
     - A call, object creation or method-group reference is credited to the
       member whose declaration contains it, found by POSITION
       (``_CSHARP_MEMBER_BODY_NODES``, INV-midag): a method, constructor,
       property (its accessors and its initialiser), indexer, operator,
       destructor, event or local function. A lambda has no symbol and is
       walked past (WI-binap). A bare call to a local function in scope is
       bound to it (``lexical_scope``; WI-lusof).
     - A call in no member (a field initialiser's lambda) is anchored on its
       enclosing type (``_CSHARP_TYPE_BODY_NODES``), else on the file
       (INV-bamij). An object creation or method-group reference there is
       still dropped.
4. Annotate each file's edges with ADR-0015 dataflow access modes
5. Post-pass over all symbols: turn attribute metadata into ``decorated_by`` edges

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-c-sharp package for grammar
- Two-pass lets an object creation (``new T()``), a method-group
  reference and an attribute land on a type or member another file
  declares; a call is bound across files by the shared linkers, not here
  (ADR-0064)
- Same pattern as other language analyzers for consistency

Population of ``is_exported`` follows C#'s access-modifier rule: a type
or member is considered exported only when its declaration carries the
``public`` keyword (internal / protected / private items are not). An
enum member has no modifier of its own and inherits its enum's status,
and a property declared by a positional record's parameter is public by
C#'s rule, so it is minted with ``public``.

IMPORTED TYPE NAMES (stable-id scheme v17, WI-palus). Every type a typed
stable id hashes is written through the file's ``using`` aliases
(``_csharp_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written, up to the rules below.

BUILT-IN TYPE NAMES (stable-id scheme v19, WI-juzom). The same table holds the
language's alias table (``_CSHARP_KEYWORD_TYPES``) as its defaults: a keyword
type and its framework spelling (``string`` / ``System.String`` /
``global::System.String``, and a bare ``String`` under ``using System;``) are
one type with one spelling in the hash, the keyword.

LATER HASH RULES (stable-id scheme v21), each detailed in its
function's docstring:

- ``System.Nullable<T>``, and a bare ``Nullable<T>`` under ``using System;``
  where the file neither declares nor aliases ``Nullable``, is hashed as
  ``T?`` (``_csharp_nullable_sugar``); ``int?`` is left as written.
- ``global::`` is left out of a path whose head the file neither declares
  nor aliases (``_csharp_type_names``, ``root_optional``), so
  ``global::App.Model`` and ``App.Model`` hash alike; where the file
  declares or aliases the head, the root tells the two apart and is kept.
- The ``#if`` / ``#elif`` / ``#else`` branches open at a declaration are in
  its scope chain (``_csharp_scope``), so two alternatives of one
  declaration do not tie.
- A tuple type is hashed without its element names, at any depth
  (``_csharp_without_tuple_names``): C# cannot overload on them.
- A member that explicitly implements an interface (``void IA.F()``) has
  that interface, written through the file's names, lead the name its
  stable id hashes and its label in its locals' chain
  (``_csharp_hashed_member_name``), so ``IA.F`` and ``IB.F`` of one class
  do not tie; its displayed name is unchanged.
"""
from __future__ import annotations

from functools import partial
from pathlib import Path
import re
import xml.etree.ElementTree as ET  # nosec B405 - reading the analysed repository's project files
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Iterable, Iterator, NamedTuple, Optional, TypeAlias

from hypergumbo_core.dataflow import annotate_dataflow as _annotate_dataflow, get_dataflow_config as _get_dataflow_config
from hypergumbo_core.discovery import find_files
from hypergumbo_core.arguments import argument_entry
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.type_visibility import written_arity
from hypergumbo_core.ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.qualified_name_axis import separator_for_language
from hypergumbo_core import resolved_by
from hypergumbo_core.symbol_resolution import HolderRegistry, NameResolver
from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    claim_declaration_silence,
    skipping_failed_file,
    normalize_with_type_parameters,
    declared_type_parameters,
    find_matching_paren,
    split_params_top_level,
    record_partial_parse,
    stamp_shape_ids,
    AnalysisResult,
    FileAnalysis as _BaseFileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    find_child_by_type,
    iter_tree,
    enclosing_declared_symbol,
    symbol_declared_by,
    file_anchor_symbol,
    make_file_id,
    make_file_stable_id,
    make_symbol_id,
    make_typed_stable_id,
    make_unresolved_edge,
    node_text,
    populate_docstrings_from_tree,
    visibility_from_modifiers,
    SymbolsAt,
    symbols_at,
    declares_async,
    FileTypeNames,
    canonical_type_names,
    file_type_names,
    resolving_type_names,
)
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, best_by_arity, by_type_arguments, declared_around, parameter_entry,
    scoped_stable_id, scoped_table_stable_id,
)
from hypergumbo_core.paths import normalize_path
from hypergumbo_core.analyze.c_family import c_family_with_guards
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.var_scope import ScopedBindings, ScopedVarTypes
from hypergumbo_core.receiver_origin import DEPTH_CAP, call_origin
from hypergumbo_lang_mainstream.symbol_introspection import (
    compute_cyclomatic_complexity,
    extract_preceding_doc_comment,
)
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("csharp")


def find_csharp_files(repo_root: Path) -> Iterator[Path]:
    """Yield all C# files in the repository."""
    yield from find_files(repo_root, ["*.cs"])



def _extract_annotations(
    node: "tree_sitter.Node", source: bytes
) -> list[dict[str, object]]:
    """Extract all C# attributes from a node (class, interface, method, etc).

    C# attributes appear in attribute_list children. Each attribute may have:
    - name: The attribute name (e.g., "HttpGet", "Route", "ApiController")
    - args: Positional arguments from attribute_argument_list
    - kwargs: Named arguments (name = value pairs)

    Returns list of attribute info dicts: [{"name": str, "args": list, "kwargs": dict}]
    """
    annotations: list[dict[str, object]] = []

    for child in node.children:
        if child.type == "attribute_list":
            # attribute_list contains one or more attributes
            for attr in child.children:
                if attr.type == "attribute":
                    attr_info: dict[str, object] = {"name": "", "args": [], "kwargs": {}}

                    # Get the attribute name (may be qualified like System.Serializable)
                    for attr_child in attr.children:
                        if attr_child.type == "identifier":
                            attr_info["name"] = node_text(attr_child, source)
                        elif attr_child.type == "qualified_name":
                            attr_info["name"] = node_text(attr_child, source)

                    # Extract arguments from attribute_argument_list
                    arg_list = find_child_by_type(attr, "attribute_argument_list")
                    if arg_list:
                        args: list[str] = []
                        kwargs: dict[str, str] = {}

                        for arg in arg_list.children:
                            if arg.type == "attribute_argument":
                                # Named argument detection. In tree-sitter-c-sharp
                                # 0.23.5 (the pinned version), `Name = "Get"` is
                                # a flat sequence of `identifier`, `=`, <value>
                                # children directly under `attribute_argument`,
                                # with no `assignment_expression` wrapper.
                                # Detect by presence of the `=` token as a
                                # direct child.
                                if find_child_by_type(arg, "=") is not None:
                                    # Named argument: name = value
                                    name_node = find_child_by_type(
                                        arg, "identifier"
                                    )
                                    arg_name = (
                                        node_text(name_node, source)
                                        if name_node
                                        else ""
                                    )

                                    # Value is the first string_literal after =
                                    for arg_child in arg.children:
                                        if arg_child.type == "string_literal":
                                            value = node_text(arg_child, source)
                                            if value.startswith('"') and value.endswith(
                                                '"'
                                            ):
                                                value = value[1:-1]
                                            if arg_name:
                                                kwargs[arg_name] = value
                                            break
                                else:
                                    # Positional argument
                                    for arg_child in arg.children:
                                        if arg_child.type == "string_literal":
                                            value = node_text(arg_child, source)
                                            # Strip quotes from string literals
                                            if value.startswith('"') and value.endswith(
                                                '"'
                                            ):
                                                value = value[1:-1]
                                            args.append(value)
                                            break
                                        else:
                                            # Non-string literal (e.g., number, bool)
                                            value = node_text(arg_child, source)
                                            args.append(value)
                                            break

                        attr_info["args"] = args
                        attr_info["kwargs"] = kwargs

                    if attr_info["name"]:
                        annotations.append(attr_info)

    return annotations


# C# modifiers that can appear on declarations.
# tree-sitter-c-sharp wraps each keyword in a ``modifier`` node whose
# single child has the keyword as its node type.
CSHARP_MODIFIERS = {
    "public", "private", "protected", "internal",
    "static", "abstract", "virtual", "override",
    "sealed", "async", "readonly", "extern",
    "partial", "unsafe", "volatile", "new",
}


def _extract_modifiers(node: "tree_sitter.Node") -> list[str]:
    """Extract all modifiers from a C# declaration node.

    In tree-sitter-c-sharp, each modifier keyword is wrapped in a separate
    ``modifier`` child node.  For example ``public static void Foo()``
    produces two ``modifier`` children: one containing ``public`` and one
    containing ``static``.

    Returns a list of modifier strings like ``["public", "static"]``.
    """
    modifiers: list[str] = []
    for child in node.children:
        if child.type == "modifier":
            for kw in child.children:
                if kw.type in CSHARP_MODIFIERS:
                    modifiers.append(kw.type)
    return modifiers


def _find_children_by_type(node: "tree_sitter.Node", type_name: str) -> list["tree_sitter.Node"]:
    """Find all children of given type."""
    return [child for child in node.children if child.type == type_name]


def _csharp_extension_receiver(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The type of a method's first parameter as written when that parameter
    carries the ``this`` modifier (an extension method: ``x.M()`` on a ``T``
    receiver calls ``static M(this T x)`` of another, static, class), else
    None. The value is the text of the parameter's type node, modifiers such
    as ``ref`` left off (``this ref Span<T> s`` gives ``Span<T>``), the
    spelling Kotlin's analyzer writes for ``fun Receiver.name()``."""
    params = node.child_by_field_name("parameters")
    if params is None:
        return None  # pragma: no cover - a method declares parameters
    first = next((c for c in params.children if c.type == "parameter"), None)
    if first is None or not any(
        m.type == "modifier" and node_text(m, source) == "this" for m in first.children
    ):
        return None
    type_node = first.child_by_field_name("type")
    if type_node is None:
        return None  # pragma: no cover - a ``this`` parameter has a type
    return node_text(type_node, source)


def _extract_csharp_signature(
    node: "tree_sitter.Node", source: bytes, is_constructor: bool = False
) -> Optional[str]:
    """Extract function signature from a C# method or constructor declaration.

    Returns signature like:
    - "(int x, int y) int" for regular methods
    - "(string msg)" for void methods (no return type shown)
    - "(string name, int age)" for constructors (no return type)

    Args:
        node: The method_declaration or constructor_declaration node.
        source: The source code bytes.
        is_constructor: True if this is a constructor (no return type).

    Returns:
        The signature string, or None if extraction fails.
    """
    params_node = node.child_by_field_name("parameters")
    if params_node is None:
        return None  # pragma: no cover - a method and a constructor declare parameters

    signature = _format_csharp_params(params_node, source)

    # The declared return type, whatever node kind spells it (a tuple, an
    # alias-qualified name and a function pointer included); ``void`` and a
    # constructor's absent one are omitted. A local function and a delegate
    # write it in their ``type`` field, a method in ``returns``.
    returns = None if is_constructor else (
        node.child_by_field_name("type")
        if node.type in ("local_function_statement", "delegate_declaration")
        else node.child_by_field_name("returns")
    )
    if returns is not None:
        return_type = node_text(returns, source)
        if return_type != "void":
            signature += f" {return_type}"

    return signature


def _csharp_return_type(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The return type a method or a local function declares, AS WRITTEN:
    the text of its type node (a method's ``returns``, a local function's
    ``type``), whatever node kind spells it, every run of whitespace written
    as one space: ``Task<User>``, ``IEnumerable<T>``, ``Foo?``, ``int?``,
    ``Outer.Inner``, ``global::A.B``, ``Foo[]``, ``(int, string)``, ``ref
    Foo``. ``None`` for ``void``.

    Read from the node, never from ``Symbol.signature`` (ADR-0058), and kept
    whole (ADR-0064 step 1, ruling 3): a reader strips what it does not want.
    C# writes a return type on every method and local function (only a
    lambda's is inferred), so "no key" means ``void``. The shared pass reads
    it from the callee's place to type a receiver a stub's
    ``receiver_origin`` says is the callee's result; it does not unwrap a
    ``Task<T>``, and neither does C#: only ``await`` does, and a receiver
    reached through ``await`` states no origin."""
    field = "type" if node.type == "local_function_statement" else "returns"
    written = node.child_by_field_name(field)
    if written is None:
        return None  # pragma: no cover - the grammar requires the type
    text = " ".join(node_text(written, source).split())
    return None if text == "void" else text


class _CSharpParameter(NamedTuple):
    """One declared parameter, read from its declaration node
    (:func:`_csharp_parameter_nodes`)."""

    modifiers: list[str]
    type_node: Optional["tree_sitter.Node"]
    name_node: "tree_sitter.Node"
    params: bool
    default: bool


def _csharp_parameter_nodes(
    params_node: "tree_sitter.Node", source: bytes,
) -> list[_CSharpParameter]:
    """The parameters of a ``parameter_list`` or an indexer's
    ``bracketed_parameter_list``, in order.

    A ``params`` array is not a ``parameter`` node: the grammar puts its
    ``params`` token, its ``type`` and its ``name`` in the list itself, so it
    is read from those. ``__arglist`` is a parameter with a name and no type.
    A default value is the ``=`` the grammar keeps inside the parameter.
    """
    found: list[_CSharpParameter] = []
    for child in params_node.children:
        if child.type == "parameter":
            name_node = child.child_by_field_name("name")
            if name_node is None:
                continue  # pragma: no cover - the grammar names every parameter
            found.append(_CSharpParameter(
                modifiers=[node_text(m, source) for m in child.children if m.type == "modifier"],
                type_node=child.child_by_field_name("type"),
                name_node=name_node,
                params=False,
                default=any(c.type == "=" for c in child.children),
            ))
        elif child.type == "params":
            array_type = params_node.child_by_field_name("type")
            array_name = params_node.child_by_field_name("name")
            if array_type is None or array_name is None:
                continue  # pragma: no cover - the grammar requires both
            found.append(_CSharpParameter(
                modifiers=["params"], type_node=array_type, name_node=array_name,
                params=True, default=False,
            ))
    return found


def _format_csharp_params(params_node: "tree_sitter.Node", source: bytes) -> str:
    """``(int x, ref Foo y)`` for a ``parameter_list`` or an indexer's
    ``bracketed_parameter_list``: each parameter as its modifiers, its type
    and its name, the type as written whatever node kind spells it
    (:func:`_csharp_parameter_nodes`). A default value is not written.
    """
    params: list[str] = []
    for param in _csharp_parameter_nodes(params_node, source):
        words = list(param.modifiers)
        if param.type_node is not None:
            words.append(node_text(param.type_node, source))
        words.append(node_text(param.name_node, source))
        params.append(" ".join(words))
    return f"({', '.join(params)})"


def _csharp_parameters(node: "tree_sitter.Node", source: bytes) -> dict[str, object]:
    """``{"parameters": [...]}`` for a method, constructor, operator,
    conversion operator or destructor: one ``overload_arity.parameter_entry``
    per parameter its declaration node lists, the empty list for none
    (WI-tosut).

    The type is the type node as written (modifiers such as ``ref`` left
    off). ``int p = 0`` has a default (a call may omit it); ``params T[] xs``
    and ``__arglist`` take any number of arguments (variadic); the ``this``
    parameter of an extension method is the receiver, which ``x.F(1)`` does
    not write among its arguments and ``Ext.F(x, 1)`` does. Read here, from
    the node, never back out of ``Symbol.signature`` (ADR-0058).

    A list the parser could not read, or one holding a preprocessor
    directive (``#if A`` / ``#else`` around a parameter, Serilog's
    ``GetEffectiveLevel``), says no count: the grammar reads both branches
    as parameters, or a parameter that may not be compiled. The key is then
    not written, which ``overload_arity`` reads as an unknown arity, never
    left out: ``{}``.
    """
    params_node = node.child_by_field_name("parameters")
    if params_node is None:
        return {}  # pragma: no cover - every callable form declares a parameter list
    if params_node.has_error or any(
        c.type.startswith("preproc") or any(g.type.startswith("preproc") for g in c.children)
        for c in params_node.children
    ):
        return {}
    entries: list[dict[str, object]] = []
    for param in _csharp_parameter_nodes(params_node, source):
        name = node_text(param.name_node, source)
        entries.append(parameter_entry(
            name,
            node_text(param.type_node, source) if param.type_node is not None else None,
            default=param.default,
            variadic=param.params or name == "__arglist",
            receiver="this" in param.modifiers,
        ))
    return {PARAMETERS_KEY: entries}


#: WI-binap: member declarations with a body that holds calls, beyond the
#: method and the constructor, and the registry kind each is emitted as. An
#: indexer is Swift's ``subscript``; an operator and a destructor are methods,
#: as C++ emits ``operator==`` and ``~S``.
_CSHARP_BODY_MEMBER_DECLS: dict[str, str] = {
    "indexer_declaration": "subscript",
    "operator_declaration": "method",
    "conversion_operator_declaration": "method",
    "destructor_declaration": "method",
    "event_declaration": "event",
}

#: INV-midag / WI-binap: every declaration whose BODY makes it the enclosing
#: member of a call in it, found by POSITION. A property owns its accessors and
#: its initialiser. A local function owns its body (WI-lusof: it has a
#: symbol); a lambda has none and is walked past to the member that declares
#: it.
_CSHARP_MEMBER_BODY_NODES: frozenset[str] = frozenset({
    "method_declaration", "constructor_declaration", "property_declaration",
    "local_function_statement", *_CSHARP_BODY_MEMBER_DECLS,
})

#: What a local variable or a parameter is scoped to (INV-zabud): a member, a
#: local function or lambda inside one, and C#'s local scopes inside those: a
#: block, and a statement that declares its own variables (``for``,
#: ``foreach``, ``using (...)``, ``catch (...)``, a ``while`` condition's
#: pattern, a ``case`` label's or a switch arm's pattern). A pattern or
#: ``out`` variable of an ``if`` condition or of an expression statement is in
#: the enclosing block's scope, as in C#: no scope node for those. A local
#: declared in one ``case`` section and used in another (C# scopes it to the
#: whole switch block) is not seen there.
_CSHARP_VARIABLE_SCOPE_NODES: frozenset[str] = _CSHARP_MEMBER_BODY_NODES | {
    "local_function_statement", "lambda_expression", "anonymous_method_expression",
    "block", "for_statement", "foreach_statement", "using_statement",
    "catch_clause", "while_statement", "switch_section", "switch_expression_arm",
}


def _csharp_body_member(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[tuple[str, str, str]]:
    """``(kind, name, signature)`` for a ``_CSHARP_BODY_MEMBER_DECLS`` node.

    Names follow the source spelling: ``this[]``, ``operator+``,
    ``operator int`` (a conversion operator, named by its target type, since
    C# forbids an implicit and an explicit one to the same type), ``~A`` and
    the event's own name. Signatures are a method's: ``(int i) int``; an
    event's is its delegate type, as a field's is its type.
    """
    kind = _CSHARP_BODY_MEMBER_DECLS[node.type]
    type_node = node.child_by_field_name("type")
    type_text = node_text(type_node, source) if type_node is not None else None
    if node.type == "event_declaration":
        name_node = node.child_by_field_name("name")
        if name_node is None or type_text is None:
            return None  # pragma: no cover - the grammar requires both
        return kind, node_text(name_node, source), type_text
    if node.type == "destructor_declaration":
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return None  # pragma: no cover - the grammar requires it
        name = f"~{node_text(name_node, source)}"
    elif node.type == "indexer_declaration":
        name = "this[]"
    elif node.type == "operator_declaration":
        op_node = node.child_by_field_name("operator")
        if op_node is None:
            return None  # pragma: no cover - the grammar requires it
        name = f"operator{node_text(op_node, source)}"
    else:  # conversion_operator_declaration: named by its target type
        name = f"operator {type_text}"
    params_node = node.child_by_field_name("parameters")
    if params_node is None:
        return None  # pragma: no cover - every form here declares parameters
    signature = _format_csharp_params(params_node, source)
    if type_text and type_text != "void":
        signature += f" {type_text}"
    return kind, name, signature


def _body_member_meta(
    node: "tree_sitter.Node", source: bytes, kind: str, annotations: list[dict[str, object]],
) -> Optional[dict[str, object]]:
    """The meta of a ``_CSHARP_BODY_MEMBER_DECLS`` symbol: its annotations,
    and the parameters of the ones emitted as methods (an operator, a
    conversion operator, a destructor; WI-tosut). An indexer (``subscript``)
    is reached by ``x[i]``, which no call stub counts, and an event takes
    none: neither writes the key."""
    meta: dict[str, object] = {"annotations": annotations} if annotations else {}
    if kind == "method":
        meta.update(_csharp_parameters(node, source))
    return meta or None


#: The parameter modifiers ``_format_csharp_params`` writes before a type.
_CSHARP_PARAMETER_MODIFIERS: frozenset[str] = frozenset({
    "this", "scoped", "ref", "out", "in", "readonly", "params",
})

#: Modifiers written before a return type: ``ref`` and ``ref readonly``.
_CSHARP_RETURN_MODIFIERS: frozenset[str] = frozenset({"ref", "readonly"})


def _is_csharp_tuple_type(text: str) -> bool:
    """True when ``text`` is a tuple type, ``(int, string)``: it opens with a
    parenthesis that closes at its end (a nullable or array tuple,
    ``(int, int)?`` / ``(int, int)[]``, does not)."""
    close = find_matching_paren(text, 0)
    return close > 0 and close == len(text) - 1


def _tuple_element_type(element: str) -> str:
    """One tuple element without its name: ``int a`` -> ``int``,
    ``Dictionary<int, string> d`` -> ``Dictionary<int, string>``, ``int`` as
    it is. The name is the identifier after the element's last space outside
    every bracket."""
    element = element.strip()
    depth, cut = 0, -1
    for index, ch in enumerate(element):
        if ch in "<([":
            depth += 1
        elif ch in ">)]":
            depth -= 1
        elif ch.isspace() and depth == 0:
            cut = index
    if cut >= 0 and re.fullmatch(r"@?[A-Za-z_]\w*", element[cut + 1:]):
        return element[:cut].rstrip()
    return element


def _csharp_without_tuple_names(text: str) -> str:
    """``text`` with every tuple type's element names left out, at any depth
    (WI-lusof): ``(int a, (string s, int n) b) t`` -> ``(int, (string,
    int)) t``. C# cannot overload on element names (CS0111) and converts
    between tuples that differ only in them, so they are no identity input:
    renaming one moved the id. In a C# type text every parenthesised group
    is a tuple type (a function pointer's types are in ``<>``), so a
    parameter's text (``ref (int a, int b) t``) can be passed whole. A tuple
    without names is written as it was, up to spacing, which the hash does
    not read (``layout_free``)."""
    out: list[str] = []
    index = 0
    while index < len(text):
        close = find_matching_paren(text, index) if text[index] == "(" else -1
        if close < 0:
            out.append(text[index])
            index += 1
            continue
        elements = split_params_top_level(text[index + 1:close])
        out.append("(" + ", ".join(
            _csharp_without_tuple_names(_tuple_element_type(e)) for e in elements
        ) + ")")
        index = close + 1
    return "".join(out)


def _csharp_hashed_type(text: str) -> str:
    """A type as a C# stable id hashes it outside a signature (a property's,
    a field's, an explicit interface's): its tuple element names left out
    (:func:`_csharp_without_tuple_names`), then written through the file's
    names (:func:`canonical_type_names`)."""
    return _csharp_nullable_sugar(canonical_type_names(_csharp_without_tuple_names(text)))


#: ``System.Nullable<`` as a type name chain opens it (not after a ``.``,
#: a word character or ``::``): the long form of a nullable value type.
_CSHARP_NULLABLE = re.compile(r"(?<![\w.:])System\.Nullable\s*<")


def _csharp_nullable_sugar(text: str) -> str:
    """``text`` with every ``System.Nullable<T>`` written as ``T?`` (WI-zagon
    part 2, owner decision C5, scheme v21: the sugar is the canonical
    spelling), at any depth. It reads a text already written through the
    file's names (:func:`canonical_type_names`), where a bare ``Nullable``
    is ``System.Nullable`` under ``using System;`` unless the file declares
    or aliases its own (:func:`_csharp_type_names`), and ``global::`` is
    gone. ``int?`` itself is left as written, so only the long forms move."""
    while True:
        match = _CSHARP_NULLABLE.search(text)
        if match is None:
            return text
        depth, end = 0, -1
        for index in range(match.end() - 1, len(text)):
            if text[index] == "<":
                depth += 1
            elif text[index] == ">":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        if end < 0:
            return text  # an unclosed argument list: left as written
        argument = text[match.end():end].strip()
        text = f"{text[:match.start()]}{argument}?{text[end + 1:]}"


def _csharp_explicit_interface(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The interface an explicit interface implementation names (``IA`` of
    ``void IA.F()``, ``N.IList<int>`` of ``N.IList<int>.Add``), as hashed
    (:func:`_csharp_hashed_type`), or None for any other member."""
    spec = find_child_by_type(node, "explicit_interface_specifier")
    if spec is None:
        return None
    return _csharp_hashed_type(node_text(spec, source).rstrip().rstrip(".").rstrip())


def _csharp_hashed_member_name(node: "tree_sitter.Node", source: bytes, name: str) -> str:
    """The name a member's stable id hashes: its own, led by the interface
    it explicitly implements (WI-lusof: ``void IA.F()`` and ``void IB.F()``
    of one class tied as ``F``; they hash ``IA.F`` and ``IB.F``). The
    displayed name stays the member's own."""
    interface = _csharp_explicit_interface(node, source)
    return name if interface is None else f"{interface}.{name}"


def _normalize_csharp_type(
    text: str, type_params: list[str] | None, *, parameter: bool,
) -> str:
    """One parameter (``ref Foo x``) or return type (``Foo``), normalized.

    The types-first family's rule (``normalize_signature_types_first``,
    shared with Java, Dart and Groovy) is applied to the type itself, with
    ``keep_qualifier``: a C# type is hashed AS WRITTEN, its namespace or
    enclosing types included (``A.B`` and ``C.B`` hash apart; WI-ririg owner
    ruling). Until the WI-ririg commit the family's FQN strip cut a type's head
    to its last segment. A ``using`` alias is written as the type it names, and
    a framework spelling of a built-in type as its keyword (``System.String``
    -> ``string``; :func:`_csharp_type_names`). A parameter's modifiers (``ref``, ``out``, ...) are taken off
    first and put back, a return type's ``ref`` / ``ref readonly`` likewise,
    and a tuple type is kept whole; the family would otherwise read a
    modifier as the type and a tuple's element as its name. A tuple's
    element names are left out first (:func:`_csharp_without_tuple_names`).
    """
    from hypergumbo_core.analyze.base import (
        normalize_generic_params,
        normalize_signature_types_first,
    )

    text = _csharp_without_tuple_names(text)
    modifiers: list[str] = []
    if parameter:
        # A modifier comes off only while a type and a name remain after it:
        # ``scoped`` is a contextual keyword, so ``scoped x`` is a parameter of
        # type ``scoped``.
        head, _, rest = text.partition(" ")
        while head in _CSHARP_PARAMETER_MODIFIERS and len(rest.split()) >= 2:
            modifiers.append(head)
            text = rest
            head, _, rest = text.partition(" ")
        words = text.rsplit(None, 1)
        type_text = words[0]
    else:
        # A ``ref`` / ``ref readonly`` return comes off the same way (v15 cut
        # ``ref System.Int32`` to ``Int32``, losing the ``ref``).
        head, _, rest = text.partition(" ")
        while head in _CSHARP_RETURN_MODIFIERS and rest.strip():
            modifiers.append(head)
            text = rest.strip()
            head, _, rest = text.partition(" ")
        type_text = text
    if _is_csharp_tuple_type(type_text):
        written = normalize_generic_params(
            canonical_type_names(type_text, skip=type_params or ()), type_params or [])
    else:
        shared = normalize_signature_types_first(
            f"({text})" if parameter else f"() {text}", type_params,
            skip_void_return=False, keep_qualifier=True,
        )
        assert shared is not None  # the text opens with its own parameter list
        written = shared[1:-1] if parameter else shared[2:]
    return " ".join([*modifiers, _csharp_nullable_sugar(written)])


def normalize_csharp_signature(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a C# signature for typed stable_id (spec §6 typed tier).

    ``(Type name, ...) Return`` becomes ``(Type,...)Return`` by the
    types-first family's rule: names dropped, every type as written (its
    qualifier included: no FQN strip in C#), declared type parameters by
    position, ``void`` omitted. Each parameter and the return type are
    normalized one at a time (``_normalize_csharp_type``), which keeps the
    parameter modifiers and tuple types.
    """
    if not signature:
        return None
    close = find_matching_paren(signature, 0)
    if close < 0:
        return None
    params = [
        _normalize_csharp_type(p, type_params, parameter=True)
        for p in split_params_top_level(signature[1:close]) if p
    ]
    normalized = f"({','.join(params)})"
    returned = signature[close + 1:].strip()
    if returned and returned.lower() != "void":
        normalized += _normalize_csharp_type(returned, type_params, parameter=False)
    return normalized


def _extract_csharp_return_type_name(signature: str | None) -> str | None:
    """The type a call's result has, read from the callee's signature
    ``(params) ReturnType`` (``void`` omitted), in the spelling of a local's
    declared type (:func:`_declared_type`): type arguments kept
    (``Policy<TResult>``), a qualifier kept (``Acme.Conn``), ``?`` removed;
    only a type whose name opens with a capital (a predefined type such as
    ``string`` is not read from a return).

    A ``Task<T>`` is a ``Task<T>``: the call's result IS the task. Only
    ``await`` unwraps it, and the two readers of this act on ``var x = F()``
    and ``F().M()``, never through an ``await``. Unwrapping here typed the
    task as its result (``var t = GetAsync(); t.Greet()`` bound
    ``User.Greet``, which does not compile against a ``Task<User>``) and
    kept an extension method on the task (``.CastResult<..>()`` on a
    ``Task<T>``) from being found.

    Examples:
        ``"() ServiceClient"`` → ``"ServiceClient"``
        ``"(string name, int age) User"`` → ``"User"``
        ``"() Policy<TResult>"`` → ``"Policy<TResult>"``
        ``"() Task<User>"`` → ``"Task<User>"``
        ``"()"`` → ``None``
        ``"() string"`` → ``None`` (lowercase = primitive)
        ``"() Item[]"`` → ``None`` (an array: :func:`_declared_type`)
    """
    if not signature:
        return None
    close = find_matching_paren(signature, 0)
    returned = _declared_type(signature[close + 1:]) if close >= 0 else None
    if not returned or not returned[0].isupper():
        return None
    return returned


def _declared_return_type(method: "Symbol") -> str | None:
    """The type ``method``'s declaration returns, as a receiver's type.

    THE ONE PLACE this analyzer reads a return type out of a rendered
    signature (ADR-0058: the fact's home is ``Symbol.meta["return_type"]``,
    which this analyzer writes, :func:`_csharp_return_type`; the read is
    declared in ``signature_axis.LEGACY_VALUE_PARSERS``). Both readers, the
    ``var x = M()`` tracker and the receiver of a chained call ``M().N()``,
    go through it, so the migration has one site to move.

    KEPT, for a repository type too, though the shared pass types the same
    receivers from the ``receiver_origin`` a stub would state: a receiver the
    pass types from an origin is looked up on the type and its ancestors
    only, and the extension-method linker reads a stub's own
    ``receiver_type_hint``. Without this typing an extension method called on
    a call's result stays unbound (``GetRateLimiter(..)`` then
    ``rateLimiter.ShouldPermitNExecutions()``, an extension of ``IRateLimiter``).
    """
    return _extract_csharp_return_type_name(method.signature)


def _track_csharp_return_type(
    resolved_sym: "Symbol",
    node: "tree_sitter.Node",
    source: bytes,
    var_types: dict[str, str],
) -> None:
    """Track variable type from a resolved method's return type annotation.

    When ``var client = factory.GetClient()`` resolves to ``Factory.GetClient``
    with signature ``() ServiceClient``, this sets ``var_types["client"] = "ServiceClient"``
    so that subsequent ``client.Fetch()`` resolves via type inference. Only
    for ``var``: a declaration that writes its type is typed by it
    (:func:`_local_declarations`), not by what it is assigned.

    The callee is always a declaration of the caller's own file (the only
    calls this analyzer binds), so the return type is written in the caller's
    scope; where that type is declared does not matter here: a call on the
    variable whose method this file does not hold carries the type to the
    linker as ``receiver_type_hint``.

    The invocation_expression is the declarator's value:
    ``variable_declaration (type: implicit_type) > variable_declarator``.
    """
    if resolved_sym.kind not in ("method", "function"):
        return  # pragma: no cover - callers resolve to methods and local functions
    ret_name = _declared_return_type(resolved_sym)
    if not ret_name:
        return
    declarator = node.parent
    declaration = declarator.parent if declarator is not None else None
    written = declaration.child_by_field_name("type") if declaration is not None else None
    if declarator is not None and declarator.type == "variable_declarator" and (
        written is not None and written.type == "implicit_type"
    ):
        name_node = declarator.child_by_field_name("name")
        if name_node is not None:
            var_types[node_text(name_node, source)] = ret_name


def _extract_method_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract the method name from a method declaration.

    In C#, method_declaration has: [modifiers] return_type method_name(params)
    The return_type might be an identifier (e.g., 'Product') or predefined_type (e.g., 'int').
    The method_name is always an identifier after the return type.
    """
    identifiers = _find_children_by_type(node, "identifier")
    # If return type is a predefined_type (int, void, etc.), first identifier is method name
    # If return type is an identifier (custom type), second identifier is method name
    has_predefined_type = find_child_by_type(node, "predefined_type") is not None
    has_generic_name = find_child_by_type(node, "generic_name") is not None

    if has_predefined_type or has_generic_name:
        # Return type is predefined (int, void, etc.) or generic (Task<T>)
        # First identifier is method name
        if identifiers:
            return node_text(identifiers[0], source)
    else:
        # Return type is a custom type (an identifier)
        # Second identifier is method name
        if len(identifiers) >= 2:
            return node_text(identifiers[1], source)
        elif identifiers:  # pragma: no cover - defensive fallback
            # Fallback: only one identifier means no custom return type detected
            return node_text(identifiers[0], source)
    return None  # pragma: no cover - defensive


# Use the base FileAnalysis; using_aliases maps to import_aliases
FileAnalysis: TypeAlias = _BaseFileAnalysis


def _get_enclosing_class(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Walk up the tree to find the nearest enclosing type's name (class,
    interface, struct, enum or record: ``_CSHARP_TYPE_DECLS``).

    Args:
        node: The current node.
        source: Source bytes for extracting text.

    Returns:
        The name of the enclosing type, or None if not inside a type.
    """
    current = node.parent
    while current is not None:
        if current.type in _CSHARP_TYPE_DECLS:
            name_node = find_child_by_type(current, "identifier")
            if name_node:
                return node_text(name_node, source)
        current = current.parent
    return None  # pragma: no cover - defensive


def _get_csharp_class_ancestors(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Walk up the tree to find all enclosing class/interface/struct names.

    Returns the chain from outermost to innermost (excluding the current
    node itself). Used to build qualified names for nested types.
    """
    ancestors: list[str] = []
    current = node.parent
    while current is not None:
        if current.type in (
            "class_declaration", "interface_declaration",
            "struct_declaration", "enum_declaration", "record_declaration",
        ):
            name_node = find_child_by_type(current, "identifier")
            if name_node:
                ancestors.append(node_text(name_node, source))
        current = current.parent
    return list(reversed(ancestors))


def _get_csharp_enclosing_namespace(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """The namespace ``node`` sits in, every enclosing one joined outermost
    first (``A.B`` for ``namespace A { namespace B {``), or None.

    Handles both block-style ``namespace Foo.Bar { ... }`` and the C# 10
    file-scoped ``namespace Foo.Bar;``, which the grammar parses as an
    earlier SIBLING of the declarations it covers, not their ancestor. Both
    are joined, so ``qualified_name`` reads ``A.B.C.Go`` (not ``B.C.Go``)
    and ``N.M.K`` (not ``K``) (WI-tusad).
    """
    def name_of(n: "tree_sitter.Node") -> Optional[str]:
        # The name child can be an identifier or qualified_name
        for child in n.children:
            if child.type in ("qualified_name", "identifier"):
                return node_text(child, source)
        return None  # pragma: no cover - a namespace declaration is named
    chain = ancestor_labels(
        node, lambda n: name_of(n) if n.type == "namespace_declaration" else None,
    )
    root = node
    while root.parent is not None:
        root = root.parent
    file_scoped = [
        name_of(c) for c in root.children
        if c.type == "file_scoped_namespace_declaration"
        and c.start_byte < node.start_byte
    ]
    chain = [n for n in file_scoped[-1:] if n] + chain
    return ".".join(chain) if chain else None


#: Type declarations a C# member or nested type can sit in.
_CSHARP_TYPE_DECLS: frozenset[str] = frozenset({
    "class_declaration", "interface_declaration", "struct_declaration",
    "enum_declaration", "record_declaration",
})


def _csharp_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The block namespaces and types enclosing ``node``, outermost first: what
    a member's and a nested type's stable_id hash beside its own name
    (INV-fabih).

    A block ``namespace A { ... }`` can repeat within a file (two ``class
    Inner`` in namespaces ``A`` and ``B``), so it is a scope; a file-scoped
    ``namespace A;`` is single per file, already identified by the file
    anchor, and left out. Types: every enclosing class, interface, struct,
    enum and record, not only the nearest (``_get_enclosing_class``), which
    two nested ``Inner`` share.

    Members (WI-lusof, with local functions): a declaration inside a
    member's body (a local function) has that member in its chain, labelled
    by what tells it from its siblings (:func:`_csharp_member_label`): a
    callable by its name and hashed signature, so the locals of two
    overloads do not tie (the WI-finam rule of Kotlin and Dart), a property
    or an event by its name, an accessor by its keyword (``get``, ``set``,
    ``init``, ``add``, ``remove``). A lambda or an anonymous method has no
    name and adds nothing. Nothing else C# declares sits in a member, so no
    other symbol's chain holds a member label.

    Conditional compilation (WI-zisam, owner decision C2, scheme v21): the
    ``#if`` / ``#elif`` / ``#else`` branches open at ``node`` are in the
    chain at the level each opens in, named as C's and C++'s are
    (``analyze.c_family.c_family_with_guards`` over
    ``c_family_open_guards``: ``#if FAST``, ``#if FAST #else``), so two
    alternatives of one declaration no longer tie. A declaration in no
    branch has the chain it had.
    """
    scopes: list[tuple[int, str]] = []

    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type == "namespace_declaration" or n.type in _CSHARP_TYPE_DECLS:
            name = n.child_by_field_name("name")
            found = node_text(name, source) if name is not None else None
        else:
            found = _csharp_member_label(n, source)
        if found is not None:
            scopes.append((n.start_byte, found))
        return found
    ancestor_labels(node, label)
    return c_family_with_guards(node, source, scopes)


#: Member declarations whose body can declare a symbol (a local function),
#: and which therefore label the scope chain of what they declare.
_CSHARP_CALLABLE_SCOPE_NODES: frozenset[str] = frozenset({
    "method_declaration", "constructor_declaration", "local_function_statement",
    "indexer_declaration", "operator_declaration", "conversion_operator_declaration",
    "destructor_declaration",
})


def _csharp_member_name(n: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The short name of a member or local-function declaration (``Run``,
    ``this[]``, ``operator+``, ``~A``, a property's or an event's name), None
    for any other node and for an accessor."""
    if n.type in _CSHARP_BODY_MEMBER_DECLS:
        found = _csharp_body_member(n, source)
        return found[1] if found is not None else None
    if n.type in _CSHARP_CALLABLE_SCOPE_NODES or n.type == "property_declaration":
        name = n.child_by_field_name("name")
        return node_text(name, source) if name is not None else None
    return None


def _csharp_enclosing_member_names(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The short names of the members and local functions enclosing ``node``
    up to its nearest type, outermost first: ``["Outer", "L1"]`` for a local
    function in ``L1`` in method ``Outer``. A local function's displayed
    name is its type, these and its own (``C.Outer.L1.L2``)."""
    names: list[str] = []
    current = node.parent
    while current is not None and current.type not in _CSHARP_TYPE_DECLS:
        name = _csharp_member_name(current, source)
        if name is not None:
            names.append(name)
        current = current.parent
    names.reverse()
    return names


def _csharp_member_label(n: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The scope label of a member (:func:`_csharp_scope`): a callable's
    name followed by its hashed signature text (``F(int)``, ``this[](int)int``),
    a property's or an event's name, an accessor's keyword; None for any
    other node."""
    if n.type == "accessor_declaration":
        keyword = n.child_by_field_name("name")
        return node_text(keyword, source) if keyword is not None else None
    name = _csharp_member_name(n, source)
    if name is None or n.type in ("property_declaration", "event_declaration"):
        return name
    if n.type in _CSHARP_BODY_MEMBER_DECLS:
        found = _csharp_body_member(n, source)
        signature = found[2] if found is not None else None
    else:
        signature = _extract_csharp_signature(
            n, source, is_constructor=n.type == "constructor_declaration")
    hashed = normalize_with_type_parameters(normalize_csharp_signature, signature, n, source)
    return _csharp_hashed_member_name(n, source, name) + (hashed or "()")


def _csharp_member_chain(node: "tree_sitter.Node", source: bytes, name: str) -> str:
    """``name`` qualified by :func:`_csharp_scope`, the qualified name a member
    hashes (``A.Inner.Go``; the emitted name stays ``Inner.Go``)."""
    return ".".join((*_csharp_scope(node, source), name))


def _make_csharp_qualified_name(
    namespace: Optional[str], ancestors: list[str], name: str
) -> str:
    """Build a C# qualified name from namespace + class chain + symbol name."""
    sep = separator_for_language("csharp")  # "."
    parts: list[str] = []
    if namespace:
        parts.append(namespace)
    parts.extend(ancestors)
    parts.append(name)
    return sep.join(parts)


class _CSharpUsings(NamedTuple):
    """What one file's ``using`` directives say, read in ONE walk
    (:func:`_csharp_usings`), in the shapes three readers need.

    - ``namespaces``, ``type_aliases``: a ``using N;`` and a ``using A = X.Y;``
      whose target is a qualified name, ``using static`` left out (WI-pivap).
      Read by the stable-id type names (:func:`_csharp_type_names`) and the
      base hints the inheritance linker reads (:func:`_csharp_base_hints`).
    - ``path_hints``: local name to a dotted path, the shape the run-wide
      ``NameResolver`` takes as a path hint; read by the ``new T()`` lookup
      only (``using A.B.C;`` gives ``C``, ``using static`` is not told apart).
    - ``scope``: the table handed to the linkers (ADR-0064, piece b). Here
      it holds the file's own directives; :func:`_csharp_project_usings`
      adds the usings of its project before it is handed over.
    - ``project_wide``: the file's ``global using`` directives as
      ``(target, alias)`` (``alias`` ``None`` for a namespace), which are in
      scope in every file of its project.
    """

    namespaces: list[str]
    type_aliases: dict[str, str]
    path_hints: dict[str, str]
    scope: ImportScope
    project_wide: list[tuple[str, Optional[str]]]


#: A dotted path of identifiers: what an alias target must be to name a type
#: or namespace the table can point at (a tuple alias, C# 12, is not one).
_DOTTED_PATH = re.compile(r"@?[A-Za-z_]\w*(\.@?[A-Za-z_]\w*)*")


def _strip_type_arguments(text: str) -> str:
    """``A.B<C<D>>.E`` -> ``A.B.E``: every balanced ``<...>`` removed, and a
    leading ``global::`` (the global namespace, already where a full name
    starts)."""
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(depth - 1, 0)
        elif depth == 0:
            out.append(ch)
    stripped = "".join(out).replace(" ", "")
    return stripped[len("global::"):] if stripped.startswith("global::") else stripped


def _written_type(text: str) -> str:
    """A type or qualifier as the source writes it, in the spelling a hint
    carries (ADR-0064): the type arguments of its LAST segment kept
    (``Policy<TResult>``, ``Cache<int>``), those of an enclosing segment
    dropped (``Outer<int>.Inner`` -> ``Outer.Inner``: the shared pass reads
    every argument after the first ``<`` as the last segment's, and an
    enclosing type's arguments are not the named type's own), whitespace and
    a leading ``global::`` removed (:func:`_strip_type_arguments`)."""
    text = "".join(text.split())
    if text.startswith("global::"):
        text = text[len("global::"):]
    depth, cut = 0, -1
    for index, ch in enumerate(text):
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        elif ch == "." and depth == 0:
            cut = index
    if cut < 0:
        return text
    return f"{_strip_type_arguments(text[:cut])}.{text[cut + 1:]}"


#: A declared type that gives a variable no type a hint can carry: ``var``
#: (implicit; :func:`_initializer_type` reads the forms that write it) and
#: ``dynamic`` (bound at run time).
_CSHARP_UNTYPED_DECLARATIONS = frozenset({"var", "dynamic"})


def _declared_type(text: str) -> Optional[str]:
    """THE RULE for a variable's type: the type its declaration writes, in
    the spelling a hint carries (:func:`_written_type`: type arguments of the
    named type kept, ``global::`` and whitespace dropped), a ``ref`` /
    ``ref readonly`` and trailing ``?`` removed (``Foo?`` is a ``Foo``). None
    for ``var`` and ``dynamic``, an array (``Foo[]``: its methods are not
    ``Foo``'s), a tuple, a pointer or a function pointer: none of them is a
    type whose methods a repository declares.

    A predefined type (``int``, ``string``, ``object``) IS kept: nothing in a
    repository declares one, but a repository declares extension methods on
    them (``static void M(this string s)``), and the receiver-type-dispatch
    linker matches the receiver's spelling; the shared pass finds no
    declaration for it and leaves the call alone.

    Every declaration site reads its type through this one function: a local
    (:func:`_local_declarations`), a parameter, a field, a cast or ``as``, a
    ``new``, a method's declared return (:func:`_extract_csharp_return_type_name`).
    """
    words = text.split()
    while len(words) > 1 and words[0] in ("ref", "readonly", "scoped"):
        words.pop(0)
    text = "".join(words).rstrip("?")
    if (
        text in _CSHARP_UNTYPED_DECLARATIONS
        or text.startswith(("(", "delegate*"))
        or text.endswith(("]", "*"))
    ):
        return None
    return _written_type(text) or None


def _add_using(scope: ImportScope, target: str, alias: Optional[str]) -> None:
    """``using target;`` (``alias`` ``None``) or ``using alias = target;`` into
    the table. ``target`` is a dotted path, type arguments already stripped.

    An alias the table already binds is kept: a project's usings are added
    after the file's own, and C# rejects one alias declared twice in a
    compilation unit (CS1537), so a second binding is never the meaning.
    """
    if alias is None:
        scope.add_open_wildcard(target)
        return
    if scope.named(alias) is not None:
        return
    module, _, name = target.rpartition(".")
    if _DOTTED_PATH.fullmatch(target) is None:
        # Not a type or namespace path (a tuple): the alias still
        # shadows, and names nothing the repository declares.
        module, name = "", target
    scope.add_named(module=module, name=name, alias=alias)


def _csharp_usings(tree: "tree_sitter.Tree", source: bytes) -> _CSharpUsings:
    """Every ``using`` directive of a file, read once (see :class:`_CSharpUsings`).

    The table (``scope``): ``using N;`` and ``global using N;`` bring every
    type of namespace ``N`` into scope (``add_open_wildcard``); an alias
    ``using A = X.Y.Z;`` names one type or namespace (``add_named(module=
    "X.Y", name="Z", alias="A")``, ``module=""`` for ``using A = B;``), its
    type arguments dropped. ``using static X.T;`` brings T's static MEMBERS
    into scope by bare name, which the table cannot say: nothing is recorded
    for it, and a bare call to such a member stays unresolved. A ``global
    using`` (not ``static``) is also listed in ``project_wide``.
    """
    namespaces: list[str] = []
    type_aliases: dict[str, str] = {}
    path_hints: dict[str, str] = {}
    scope = ImportScope()
    project_wide: list[tuple[str, Optional[str]]] = []
    for node in iter_tree(tree.root_node):
        if node.type != "using_directive":
            continue
        static = any(c.type == "static" for c in node.children)
        is_global = any(c.type == "global" for c in node.children)
        qualified = find_child_by_type(node, "qualified_name")
        first_id = find_child_by_type(node, "identifier")
        equals = next((i for i, c in enumerate(node.children) if c.type == "="), None)
        if equals is not None:
            if first_id is None or equals + 1 >= len(node.children):
                continue  # pragma: no cover - the grammar names an alias and its target
            alias = node_text(first_id, source)
            if qualified is not None:
                path_hints[alias] = node_text(qualified, source)
                if not static:
                    type_aliases[alias] = node_text(qualified, source)
            target = _strip_type_arguments(node_text(node.children[equals + 1], source))
            _add_using(scope, target, alias)
            if is_global:
                project_wide.append((target, alias))
            continue
        if qualified is not None:
            full_path = node_text(qualified, source)
            if "." in full_path:
                path_hints[full_path.rsplit(".", 1)[-1]] = full_path
        elif first_id is not None:
            path_hints[node_text(first_id, source)] = node_text(first_id, source)
        target_node = qualified or first_id
        if static or target_node is None:
            continue
        namespaces.append(node_text(target_node, source))
        target = _strip_type_arguments(node_text(target_node, source))
        _add_using(scope, target, None)
        if is_global:
            project_wide.append((target, None))
    return _CSharpUsings(namespaces, type_aliases, path_hints, scope, project_wide)


#: The MSBuild files whose ``<Using>`` items the files of a C# project see.
_MSBUILD_USING_FILES = ["*.csproj", "Directory.Build.props", "Directory.Build.targets"]


def _xml_local_name(name: str) -> str:
    """An element or attribute name without its XML namespace, lower-cased
    (an old-style project file puts every element in the MSBuild 2003
    namespace; MSBuild reads item and attribute names case-insensitively)."""
    return name.rpartition("}")[2].lower()


def _msbuild_usings(path: Path) -> Optional[list[tuple[bool, str, Optional[str]]]]:
    """The ``<Using>`` items of one MSBuild file, in document order, as
    ``(include, target, alias)``: ``include`` is False for ``<Using
    Remove="N" />``. ``None`` when the file cannot be read or is not XML.

    ``Include`` / ``Remove`` may list several items (``A;B``). An item whose
    value is no dotted path (an MSBuild property ``$(X)``, a wildcard) names
    nothing this reader can evaluate and is skipped. ``Static="true"`` is
    ``global using static``, which the table cannot say: skipped. A
    ``Condition`` on the item, its ``ItemGroup`` or a ``Choose`` around it
    is not evaluated (see :func:`_csharp_project_usings`).
    """
    try:
        root = ET.fromstring(path.read_bytes())  # noqa: S314  # nosec B314 - a project file of the analysed repository
    except (OSError, ET.ParseError):
        return None
    items: list[tuple[bool, str, Optional[str]]] = []
    for element in root.iter():
        if _xml_local_name(element.tag) != "using":
            continue
        attrs = {_xml_local_name(k): v.strip() for k, v in element.attrib.items()}
        if attrs.get("static", "").lower() == "true":
            continue
        for key, include in (("include", True), ("remove", False)):
            for value in attrs.get(key, "").split(";"):
                target = _strip_type_arguments(value.strip())
                if _DOTTED_PATH.fullmatch(target) is None:
                    continue
                items.append((include, target, (attrs.get("alias") or None) if include else None))
    return items


def _csharp_project_usings(
    repo_root: Path, usings: dict[Path, _CSharpUsings], run: AnalysisRun,
) -> None:
    """Add to each file's table (``usings[f].scope``) the usings in scope in
    it that are not written in it: C#'s table is "the usings in scope in
    this file", and two kinds of using apply to every file of a project.

    WHICH PROJECT. A file belongs to the project of the nearest directory at
    or above it, within ``repo_root``, that holds a ``*.csproj``: a file
    under two nested projects belongs to the inner one (SDK projects compile
    every ``.cs`` below them, and a repository nests a project in another
    only by excluding it from the outer one). A directory with two
    ``.csproj`` files is ONE project whose MSBuild usings are those of both
    (the two build the same files; a using either declares is in scope in
    some build). Files with no such directory form one group of their own:
    a Unity tree has no project file in the repository and its editor
    compiles every loose script into one assembly (``Assembly-CSharp``).
    Not followed: ``<Compile Include="..\\X.cs">`` items that link a file
    from outside the project's directory, and a project file above
    ``repo_root``.

    1. ``global using`` directives (namespace and alias) of every file of a
       project, in every file of it (``_CSharpUsings.project_wide``).
       ``global using static`` is not recorded, like ``using static``.
    2. MSBuild ``<Using Include="N" />`` items (``Alias="A"`` too, and
       ``<Using Remove="N" />``), which the SDK writes into a generated
       file of ``global using`` lines: read from every
       ``Directory.Build.props`` from ``repo_root`` down to the project's
       directory, then the project file, then every
       ``Directory.Build.targets`` likewise: the order MSBuild evaluates
       them in, so a ``Remove`` removes what was included before it. MSBuild
       itself imports only the NEAREST ``Directory.Build.*``, and an outer
       one only through an ``<Import>`` in it; every one is read here, so a
       using of an outer file that no import reaches is read as in scope.
       A ``Condition`` (on the item, its ``ItemGroup``, a ``Choose``) is not
       evaluated: the using is in scope, a namespace that is in scope in
       some build configuration. ``<Import Project=...>`` is not followed.
       The SDK's implicit usings (``<ImplicitUsings>enable``) are not added:
       they are ``System.*`` namespaces, where the repository declares
       nothing. A file that is not XML is skipped and named in a warning of
       the run.

    Each file's table gets them after its own usings, in a fixed order (the
    files of a project by path), whatever order the files were read in.
    """
    by_dir: dict[Path, list[Path]] = {}
    for path in sorted(find_files(repo_root, _MSBUILD_USING_FILES)):
        by_dir.setdefault(path.parent, []).append(path)
    projects = {d for d, paths in by_dir.items() if any(p.suffix.lower() == ".csproj" for p in paths)}
    read: dict[Path, Optional[list[tuple[bool, str, Optional[str]]]]] = {}

    def msbuild_usings(project: Path) -> list[tuple[str, Optional[str]]]:
        above = [d for d in (project, *project.parents) if d.is_relative_to(repo_root)][::-1]
        files = [p for d in above for p in by_dir.get(d, ()) if p.name == "Directory.Build.props"]
        files += [p for p in by_dir[project] if p.suffix.lower() == ".csproj"]
        files += [p for d in above for p in by_dir.get(d, ()) if p.name == "Directory.Build.targets"]
        kept: dict[tuple[str, Optional[str]], None] = {}
        for path in files:
            if path not in read:
                read[path] = _msbuild_usings(path)
            for include, target, alias in read[path] or ():
                if include:
                    kept[(target, alias)] = None
                else:
                    for key in [k for k in kept if k[0] == target]:
                        del kept[key]
        return list(kept)

    groups: dict[Optional[Path], list[Path]] = {}
    for cs_file in sorted(usings):
        project = next((d for d in cs_file.parents if d in projects), None)
        groups.setdefault(project, []).append(cs_file)
    for project, members in groups.items():
        in_scope = [u for f in members for u in usings[f].project_wide]
        if project is not None:
            in_scope += msbuild_usings(project)
        for cs_file in members:
            for target, alias in in_scope:
                _add_using(usings[cs_file].scope, target, alias)
    unread = sorted(str(p.relative_to(repo_root)) for p, items in read.items() if items is None)
    if unread:
        run.warnings.append(
            f"csharp: {len(unread)} MSBuild file(s) are not XML; their <Using> items "
            f"were not read: {', '.join(unread[:5])}"
        )


def _extract_base_list(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract base classes and interfaces from base_list (META-001).

    C# syntax: class User : BaseModel, IEntity, IDisposable { }
    AST structure:
        class_declaration
            identifier "User"
            base_list
                identifier "BaseModel"
                identifier "IEntity"
                identifier "IDisposable"

    Returns list of base type names.
    """
    base_classes: list[str] = []

    for child in node.children:
        if child.type == "base_list":
            for base_child in child.children:
                # A record's ``: Base(X)`` passes its primary constructor's
                # arguments on: the type is the node's first child.
                if base_child.type == "primary_constructor_base_type":
                    base_child = base_child.children[0]
                if base_child.type in ("identifier", "generic_name", "qualified_name"):
                    base_name = node_text(base_child, source)
                    # Strip generic parameters: List<int> -> List
                    if "<" in base_name:
                        base_name = base_name.split("<")[0]
                    if base_name:
                        base_classes.append(base_name)
            break

    return base_classes


#: The node types that declare a type name in a C# file.
_CSHARP_TYPE_DECLARATION_NODES = frozenset({
    "class_declaration", "struct_declaration", "interface_declaration",
    "enum_declaration", "record_declaration", "record_struct_declaration",
    "delegate_declaration",
})


#: C#'s keyword types, by the ``System`` type each one aliases (C# language
#: specification, "Simple types" and the ``object`` / ``string`` reference
#: types; ``nint`` / ``nuint`` are aliases of ``System.IntPtr`` /
#: ``System.UIntPtr`` since C# 11). Not listed: ``dynamic``, which the
#: specification gives its own conversions rather than an alias, and ``void``,
#: whose ``System.Void`` cannot be written as a type.
_CSHARP_KEYWORD_TYPES: dict[str, str] = {
    "Boolean": "bool", "Byte": "byte", "SByte": "sbyte", "Char": "char",
    "Decimal": "decimal", "Double": "double", "Single": "float",
    "Int16": "short", "UInt16": "ushort", "Int32": "int", "UInt32": "uint",
    "Int64": "long", "UInt64": "ulong", "IntPtr": "nint", "UIntPtr": "nuint",
    "Object": "object", "String": "string",
}


def _csharp_type_names(
    tree: "tree_sitter.Tree", source: bytes, usings: _CSharpUsings,
) -> FileTypeNames:
    """What the file's ``using`` directives make a type name mean (WI-palus,
    scheme v17), and which spelling of a built-in type is hashed (WI-juzom,
    scheme v19).

    Bound: each alias, ``using Str = System.String;`` (and ``global using``),
    to what it names (:func:`_csharp_usings`), so ``Str`` and
    ``System.String`` hash alike, and ``Gen.List`` under ``using Gen =
    System.Collections.Generic;`` is ``System.Collections.Generic.List``. A
    ``using System;`` imports a namespace and binds no other name the file
    writes: ``Date`` and ``Foo.Date`` stay apart (a type is hashed as written,
    WI-ririg). It does bind the bare framework names of the built-in types
    (``String``, ``Int32``, ...) that the file neither aliases nor declares.
    Defaults: the alias table (``_CSHARP_KEYWORD_TYPES``), so
    ``System.String``, ``global::System.String`` and that bare ``String`` are
    hashed as the keyword ``string``, the spelling C# code writes most. A
    ``String`` the file declares keeps its name, and so does a ``Nullable``
    (under ``using System;`` a bare ``Nullable`` is bound to
    ``System.Nullable``, whose ``System.Nullable<T>`` the hash writes as
    ``T?``: :func:`_csharp_nullable_sugar`). Declared: every type the file
    declares.

    ``global::`` (the root namespace) is left out of a path whose head the
    file neither declares nor aliases (WI-jogih, scheme v21; Rust's leading
    ``::`` takes the same rule, ``root_optional``): ``global::App.Model`` and
    ``App.Model`` name one type there and hash alike. Before, it was taken off
    only before a built-in type. Where the file declares or aliases the head,
    the root is what tells the two apart, and it is kept.
    """
    namespaces, aliases = usings.namespaces, usings.type_aliases
    declared = set()
    for node in iter_tree(tree.root_node):
        if node.type in _CSHARP_TYPE_DECLARATION_NODES:
            name = node.child_by_field_name("name")
            if name is not None:
                declared.add(node_text(name, source))
    bindings = list(aliases.items())
    if "System" in namespaces:
        bindings += [(n, f"System.{n}") for n in _CSHARP_KEYWORD_TYPES if n not in aliases]
        # WI-zagon part 2: a bare ``Nullable<T>`` is ``System.Nullable<T>``,
        # which the hash writes as ``T?`` (``_csharp_nullable_sugar``).
        if "Nullable" not in aliases:
            bindings.append(("Nullable", "System.Nullable"))
    return file_type_names(
        bindings, declared=declared, root="global::", root_optional=True,
        defaults={f"System.{n}": kw for n, kw in _CSHARP_KEYWORD_TYPES.items()},
    )


def _csharp_base_hints(
    base_classes: list[str], ns_name: str | None,
    using_namespaces: list[str], using_aliases: dict[str, str],
) -> dict[str, object]:
    """Meta the inheritance linker reads to check a BARE base (WI-pivap):
    ``visible_namespaces`` (the enclosing namespace chain, the ``using``
    namespaces and the global namespace) and ``base_class_imports`` (a base
    written as a ``using`` alias)."""
    chain = (ns_name or "").split(".") if ns_name else []
    visible = [".".join(chain[:i]) for i in range(len(chain), 0, -1)]
    hints: dict[str, object] = {
        "visible_namespaces": [*visible, *using_namespaces, ""],
    }
    imports = {b: using_aliases[b] for b in base_classes if b in using_aliases}
    if imports:
        hints["base_class_imports"] = imports
    return hints


def _csharp_symbol(
    node: "tree_sitter.Node", run: AnalysisRun, file_path: Path, *,
    name: str, kind: str, **fields: object,
) -> Symbol:
    """A C# symbol declared by ``node``: its node id, span and provenance;
    ``fields`` are the rest of the ``Symbol``."""
    start_line, end_line = node.start_point[0] + 1, node.end_point[0] + 1
    return Symbol(
        id=make_symbol_id("csharp", str(file_path), start_line, end_line, name, kind),
        name=name,
        kind=kind,
        language="csharp",
        path=str(file_path),
        span=Span(
            start_line=start_line, end_line=end_line,
            start_col=node.start_point[1], end_col=node.end_point[1],
        ),
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        line_span=end_line - start_line + 1,
        **fields,  # type: ignore[arg-type]
    )


def _csharp_field_like_events(
    node: "tree_sitter.Node", source: bytes, run: AnalysisRun, file_path: Path,
    file_stable_id: str,
) -> list[Symbol]:
    """The ``event`` symbols of an ``event_field_declaration``, one per
    declarator (``event H E1, E2;``), named ``Type.E1``; each mints the
    formula of an event with accessors (kind, delegate type hashed as a
    field's type is, visibility, name and chain)."""
    var_decl = find_child_by_type(node, "variable_declaration")
    type_node = var_decl.child_by_field_name("type") if var_decl is not None else None
    enclosing = _get_enclosing_class(node, source)
    if var_decl is None or type_node is None or enclosing is None:
        return []  # pragma: no cover - the grammar puts an event in a type, typed
    type_text = node_text(type_node, source)
    modifiers = _extract_modifiers(node)
    annotations = _extract_annotations(node, source)
    ns_name = _get_csharp_enclosing_namespace(node, source)
    cls_ancestors = _get_csharp_class_ancestors(node, source)
    found: list[Symbol] = []
    for declarator in var_decl.children:
        name_node = declarator.child_by_field_name("name") if declarator.type == "variable_declarator" else None
        if name_node is None:
            continue
        e_name = node_text(name_node, source)
        found.append(_csharp_symbol(
            node, run, file_path, name=f"{enclosing}.{e_name}", kind="event",
            meta={"annotations": annotations} if annotations else None,
            stable_id=make_typed_stable_id(
                "event", _csharp_hashed_type(type_text), visibility_from_modifiers(modifiers),
                name=e_name, qualified_name=_csharp_member_chain(node, source, e_name),
                file_stable_id=file_stable_id,
            ),
            signature=type_text,
            docstring=extract_preceding_doc_comment(node, source, "csharp"),
            modifiers=modifiers,
            is_exported="public" in modifiers,
            qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, e_name),
        ))
    return found


def _csharp_delegate(
    node: "tree_sitter.Node", source: bytes, run: AnalysisRun, file_path: Path,
    file_stable_id: str,
) -> Optional[Symbol]:
    """A ``delegate_declaration`` as a ``type`` symbol, named as a type is
    (``D``, qualified ``N.C.D``), whose signature is the delegate's
    (``(int x) int``). Its stable id hashes that signature over the
    namespace/type chain: ``D`` and ``D<T>`` are two types."""
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return None  # pragma: no cover - the grammar names a delegate
    name = node_text(name_node, source)
    signature = _extract_csharp_signature(node, source)
    norm_sig = normalize_with_type_parameters(normalize_csharp_signature, signature, node, source)
    modifiers = _extract_modifiers(node)
    annotations = _extract_annotations(node, source)
    meta: dict[str, object] = {"type_arity": len(declared_type_parameters(node, source)[0])}
    if annotations:
        meta["annotations"] = annotations
    return _csharp_symbol(
        node, run, file_path, name=name, kind="type",
        meta=meta,
        stable_id=make_typed_stable_id(
            "type", norm_sig or "()", visibility_from_modifiers(modifiers),
            name=name, qualified_name=_csharp_member_chain(node, source, name),
            file_stable_id=file_stable_id,
        ),
        signature=signature,
        docstring=extract_preceding_doc_comment(node, source, "csharp"),
        modifiers=modifiers,
        is_exported="public" in modifiers,
        qualified_name=_make_csharp_qualified_name(
            _get_csharp_enclosing_namespace(node, source),
            _get_csharp_class_ancestors(node, source), name,
        ),
    )


def _csharp_local_function(
    node: "tree_sitter.Node", source: bytes, run: AnalysisRun, file_path: Path,
    file_stable_id: str,
) -> Optional[Symbol]:
    """A ``local_function_statement`` as a ``function`` symbol, named by its
    type, the members and local functions it sits in and its own name
    (``C.Outer.Local``; a top-level statement's is ``Local``). Its stable id
    is a method's formula over the chain that labels each enclosing member
    (:func:`_csharp_scope`). A local function has no access modifier."""
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return None  # pragma: no cover - the grammar names a local function
    name = node_text(name_node, source)
    owners = _csharp_enclosing_member_names(node, source)
    cls_ancestors = _get_csharp_class_ancestors(node, source)
    signature = _extract_csharp_signature(node, source)
    norm_sig = normalize_with_type_parameters(normalize_csharp_signature, signature, node, source)
    annotations = _extract_annotations(node, source)
    meta: dict[str, object] = {"annotations": annotations} if annotations else {}
    meta.update(_csharp_parameters(node, source))
    meta["type_arity"] = len(declared_type_parameters(node, source)[0])
    return_type = _csharp_return_type(node, source)
    if return_type is not None:
        meta["return_type"] = return_type
    return _csharp_symbol(
        node, run, file_path, name=".".join([*cls_ancestors[-1:], *owners, name]),
        kind="function",
        meta=meta or None,
        stable_id=make_typed_stable_id(
            "function", norm_sig or "()", "",
            name=name, qualified_name=_csharp_member_chain(node, source, name),
            file_stable_id=file_stable_id, is_async=declares_async(node),
        ),
        signature=signature,
        docstring=extract_preceding_doc_comment(node, source, "csharp"),
        modifiers=_extract_modifiers(node),
        is_exported=False,
        qualified_name=_make_csharp_qualified_name(
            _get_csharp_enclosing_namespace(node, source), [*cls_ancestors, *owners], name,
        ),
        cyclomatic_complexity=compute_cyclomatic_complexity(node, "csharp"),
    )


def _csharp_record_properties(
    node: "tree_sitter.Node", source: bytes, run: AnalysisRun, file_path: Path,
    file_stable_id: str,
) -> list[tuple[Symbol, "tree_sitter.Node"]]:
    """The properties a positional record's parameters declare (``record
    R(int A)`` declares ``public int A { get; init; }``; a ``record struct``
    one ``{ get; set; }``), each with the node of its parameter. A parameter
    whose name the body declares as a property or a field declares nothing:
    that member is the one. Each mints the formula of the property it
    declares (kind, type, ``public``, name, chain), so writing it out keeps
    its id. A class's or a struct's primary-constructor parameter is no
    member and is not read here."""
    params_node = find_child_by_type(node, "parameter_list")
    if params_node is None:
        return []
    record = node.child_by_field_name("name")
    body = node.child_by_field_name("body")
    declared: set[str] = set()
    for member in body.children if body is not None else ():
        if member.type == "property_declaration":
            prop_name = member.child_by_field_name("name")
            if prop_name is not None:
                declared.add(node_text(prop_name, source))
        elif member.type == "field_declaration":
            var_decl = find_child_by_type(member, "variable_declaration")
            for declarator in var_decl.children if var_decl is not None else ():
                d_name = declarator.child_by_field_name("name") if declarator.type == "variable_declarator" else None
                if d_name is not None:
                    declared.add(node_text(d_name, source))
    if record is None:
        return []  # pragma: no cover - the grammar names a record
    record_name = node_text(record, source)
    ns_name = _get_csharp_enclosing_namespace(node, source)
    cls_ancestors = [*_get_csharp_class_ancestors(node, source), record_name]
    found: list[tuple[Symbol, "tree_sitter.Node"]] = []
    for param in _csharp_parameter_nodes(params_node, source):
        p_name = node_text(param.name_node, source)
        if param.type_node is None or p_name in declared:
            continue  # pragma: no branch - a record parameter is typed
        p_node = param.name_node.parent if param.name_node.parent is not None else param.name_node
        type_text = node_text(param.type_node, source)
        found.append((_csharp_symbol(
            p_node, run, file_path, name=f"{record_name}.{p_name}", kind="property",
            stable_id=make_typed_stable_id(
                "property", _csharp_hashed_type(type_text), "public",
                name=p_name, qualified_name=_csharp_member_chain(p_node, source, p_name),
                file_stable_id=file_stable_id,
            ),
            signature=type_text,
            modifiers=["public"],
            is_exported=True,
            qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, p_name),
        ), p_node))
    return found


def _absorb_partial_half(kept: Symbol, other: Symbol) -> None:
    """Fold a later half of a partial declaration into the kept one: the
    modifiers either writes, a base list or attribute list as the union of
    both (a list value gains the other's items it lacks, a mapping the
    other's keys), any other meta value the kept half lacks, and the
    docstring when the kept half has none."""
    kept.modifiers = list(dict.fromkeys([*(kept.modifiers or []), *(other.modifiers or [])]))
    kept.is_exported = bool(kept.is_exported or other.is_exported)
    if other.meta:
        meta = dict(kept.meta or {})
        for key, value in other.meta.items():
            mine = meta.get(key)
            if mine is None:
                meta[key] = value
            elif isinstance(mine, list) and isinstance(value, list):
                meta[key] = [*mine, *(v for v in value if v not in mine)]
            elif isinstance(mine, dict) and isinstance(value, dict):
                meta[key] = {**value, **mine}
        kept.meta = meta
    if kept.docstring is None:
        kept.docstring = other.docstring


def _merge_partial_halves(analysis: FileAnalysis) -> SymbolsAt:
    """WI-lusof: the halves of ONE ``partial`` declaration in one file are
    one symbol. Halves are symbols that write ``partial`` and share a kind,
    a stable id and a type arity (one name, signature and chain: a partial class's two
    ``class P``, a partial method's declaration and implementation); before
    this pass the occurrence split gave each its own id. The first half in
    source order is kept, with the node id and the stable id it had (the
    split gave the first of a group the unsuffixed id), and absorbs the others
    (:func:`_absorb_partial_half`); the others are removed. Halves in two
    files differ by path and stay two symbols.

    Returns where each removed half was declared, mapped to the kept
    symbol, so a call in a removed half's body is credited to it
    (``_extract_edges_from_file``).
    """
    # The type arity is part of the key: ``partial class Policy`` and
    # ``partial class Policy<TResult>`` mint one stable id (the table formula
    # holds no arity) and are two types, never halves of one.
    groups: dict[tuple[str, str, object], list[Symbol]] = {}
    for sym in analysis.symbols:
        if sym.stable_id is not None and "partial" in (sym.modifiers or []):
            groups.setdefault(
                (sym.kind, sym.stable_id, (sym.meta or {}).get("type_arity")), [],
            ).append(sym)
    def declared_at(sym: Symbol) -> tuple[int, int, int, int]:
        """Where ``sym`` is declared, the order the occurrence split reads."""
        span = sym.span
        if span is None:
            return (0, 0, 0, 0)  # pragma: no cover - every C# symbol has a span
        return (span.start_line, span.start_col, span.end_line, span.end_col)

    absorbed: SymbolsAt = {}
    removed: dict[str, Symbol] = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        kept, *others = sorted(group, key=lambda s: (declared_at(s), s.id))
        for other in others:
            _absorb_partial_half(kept, other)
            absorbed[declared_at(other)[:2]] = kept
            removed[other.id] = kept
    if removed:
        analysis.symbols[:] = [s for s in analysis.symbols if s.id not in removed]
        for sid in removed:
            analysis.node_for_symbol.pop(sid, None)
        for key, sym in list(analysis.symbol_by_name.items()):
            if sym.id in removed:
                analysis.symbol_by_name[key] = removed[sym.id]
    return absorbed


def _extract_symbols_from_file(
    file_path: Path,
    parser: "tree_sitter.Parser",
    run: AnalysisRun,
    rel_path: str,
) -> tuple[FileAnalysis, Optional[_CSharpUsings], SymbolsAt]:
    """Extract symbols from a single C# file, what its ``using``
    directives say (:func:`_csharp_usings`; ``None`` for a file that could not
    be read), and where each partial half merged into another was declared
    (:func:`_merge_partial_halves`).

    Uses iterative tree traversal to avoid RecursionError on deeply nested code.

    ``rel_path`` is the repo-relative path of ``file_path`` (computed by the
    ``analyze()`` override, which holds ``repo_root``). It is the
    file-identity input (WI-bokab, v7) — folded into ``make_typed_stable_id``'s
    ``containing_stable_id`` slot so same-``(kind, name, qualified_name)`` methods
    and constructors in different files hash distinctly. ``file_path`` itself is
    ABSOLUTE here (it comes from ``find_csharp_files(repo_root)``), so it must NOT
    be used for the anchor — folding an absolute path would make stable_ids
    location-dependent.
    """
    try:
        source = file_path.read_bytes()
        tree = parser.parse(source)
    except (OSError, IOError) as e:  # pragma: no cover - IO errors hard to trigger in tests
        run.record_failed_file(str(file_path), f"{type(e).__name__}: {e}")
        return FileAnalysis(), None, {}
    record_partial_parse(run, rel_path, tree)  # WI-bulaz
    usings = _csharp_usings(tree, source)
    # WI-palus: every type a stable id hashes is written through the aliases.
    with resolving_type_names(_csharp_type_names(tree, source, usings)):
        analysis = _extract_parsed_symbols(file_path, source, tree, run, rel_path, usings)
    return analysis, usings, _merge_partial_halves(analysis)


def _extract_parsed_symbols(
    file_path: Path,
    source: bytes,
    tree: "tree_sitter.Tree",
    run: AnalysisRun,
    rel_path: str,
    usings: _CSharpUsings,
) -> FileAnalysis:
    """The symbols of one parsed C# file (:func:`_extract_symbols_from_file`)."""

    # File-identity anchor for this file's symbols (WI-bokab, v7). Built from the
    # repo-relative ``rel_path`` (NOT the absolute ``file_path``) so it byte-matches
    # the file Symbol's own stable_id (``populate_kind_stable_ids`` computes the same
    # value from the normalized repo-relative path). Folded into
    # make_typed_stable_id's containing slot below.
    file_stable_id = make_file_stable_id("csharp", normalize_path(rel_path))

    using_namespaces, using_type_aliases = usings.namespaces, usings.type_aliases
    analysis = FileAnalysis(import_aliases=usings.path_hints)

    def extract_name_from_declaration(node: "tree_sitter.Node") -> Optional[str]:
        """Extract the declared name from a declaration node.

        Uses the grammar's ``name`` field, which points at the member/type name
        unambiguously. A bare first-``identifier`` scan is WRONG for
        ``property_declaration``: a user-defined return type (``WaveInfo``,
        ``FeatureConfig``) is itself an ``identifier`` that PRECEDES the property
        name, so the first identifier is the type, not the member. Predefined /
        array / generic return types are non-``identifier`` nodes, which is why
        the old scan only misfired on user-typed properties. Every declaration
        kind routed here (class/interface/struct/enum/constructor/property) tags
        its name with a ``name`` field, so this is a strict correction with no
        behavior change for the non-property kinds.
        """
        name_node = node.child_by_field_name("name")
        if name_node:
            return node_text(name_node, source)
        return None  # pragma: no cover - defensive

    for node in iter_tree(tree.root_node):
        # Class or record declaration. A record (``record``, ``record class``,
        # ``record struct``) is a type with a class's bases, attributes and
        # members, emitted as kind "record", so its members are not bare and
        # their calls do not bind to other classes (WI-zukat).
        if node.type in ("class_declaration", "record_declaration"):
            type_kind = "record" if node.type == "record_declaration" else "class"
            name = extract_name_from_declaration(node)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Extract annotations for FRAMEWORK_PATTERNS phase
                annotations = _extract_annotations(node, source)
                # Extract base classes/interfaces (META-001)
                base_classes = _extract_base_list(node, source)

                # How many type parameters it takes (ADR-0064): ``Policy`` and
                # ``Policy<TResult>`` share a name and a qualified name and are
                # two types. Written on every type symbol, 0 included.
                meta: dict[str, object] = {
                    "type_arity": len(declared_type_parameters(node, source)[0]),
                }
                if annotations:
                    meta["annotations"] = annotations
                if base_classes:
                    meta["base_classes"] = base_classes

                class_modifiers = _extract_modifiers(node)
                ns_name = _get_csharp_enclosing_namespace(node, source)
                if base_classes:
                    meta.update(_csharp_base_hints(
                        base_classes, ns_name, using_namespaces, using_type_aliases,
                    ))
                cls_ancestors = _get_csharp_class_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("csharp", str(file_path), start_line, end_line, name, type_kind),
                    name=name,
                    kind=type_kind,
                    language="csharp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta=meta,
                    # INV-fabih: the table formula over the enclosing block
                    # namespaces and types (the backstop's value at top level).
                    # A record is no table kind, so it mints the ADR-0035
                    # producer formula over the same chain, as Java's does.
                    stable_id=(scoped_stable_id if type_kind == "record" else scoped_table_stable_id)(
                        kind=type_kind, lang="csharp", path=rel_path, name=name,
                        scope=_csharp_scope(node, source),
                    ),
                    modifiers=class_modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="public" in class_modifiers,
                    qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[name] = symbol
                # WI-lusof: a positional record's parameters are its
                # properties.
                if type_kind == "record":
                    for p_sym, p_node in _csharp_record_properties(
                        node, source, run, file_path, file_stable_id,
                    ):
                        analysis.add_symbol(p_sym, p_node)
                        analysis.symbol_by_name[p_sym.name] = p_sym

        # Interface declaration
        elif node.type == "interface_declaration":
            name = extract_name_from_declaration(node)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                iface_modifiers = _extract_modifiers(node)
                # WI-ruzid: ``interface IChild : IBase`` records its bases as
                # a class does; the inheritance linker turns an interface
                # source's bases into ``extends`` edges (WI-kalug).
                iface_bases = _extract_base_list(node, source)
                ns_name = _get_csharp_enclosing_namespace(node, source)
                cls_ancestors = _get_csharp_class_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("csharp", str(file_path), start_line, end_line, name, "interface"),
                    name=name,
                    kind="interface",
                    language="csharp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    # INV-fabih: the table formula over the enclosing block
                    # namespaces and types (the backstop's value at top level).
                    stable_id=scoped_table_stable_id(
                        kind="interface", lang="csharp", path=rel_path, name=name,
                        scope=_csharp_scope(node, source),
                    ),
                    modifiers=iface_modifiers,
                    meta={
                        "type_arity": len(declared_type_parameters(node, source)[0]),
                        **({
                            "base_classes": iface_bases,
                            **_csharp_base_hints(
                                iface_bases, ns_name, using_namespaces, using_type_aliases,
                            ),
                        } if iface_bases else {}),
                    },
                    line_span=end_line - start_line + 1,
                    is_exported="public" in iface_modifiers,
                    qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[name] = symbol

        # Struct declaration
        elif node.type == "struct_declaration":
            name = extract_name_from_declaration(node)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                struct_modifiers = _extract_modifiers(node)
                ns_name = _get_csharp_enclosing_namespace(node, source)
                cls_ancestors = _get_csharp_class_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("csharp", str(file_path), start_line, end_line, name, "struct"),
                    name=name,
                    kind="struct",
                    language="csharp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    # INV-fabih: the table formula over the enclosing block
                    # namespaces and types (the backstop's value at top level).
                    stable_id=scoped_table_stable_id(
                        kind="struct", lang="csharp", path=rel_path, name=name,
                        scope=_csharp_scope(node, source),
                    ),
                    meta={"type_arity": len(declared_type_parameters(node, source)[0])},
                    modifiers=struct_modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="public" in struct_modifiers,
                    qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[name] = symbol

        # Enum declaration
        elif node.type == "enum_declaration":
            name = extract_name_from_declaration(node)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                enum_modifiers = _extract_modifiers(node)
                ns_name = _get_csharp_enclosing_namespace(node, source)
                cls_ancestors = _get_csharp_class_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("csharp", str(file_path), start_line, end_line, name, "enum"),
                    name=name,
                    kind="enum",
                    language="csharp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    # INV-fabih: the table formula over the enclosing block
                    # namespaces and types (the backstop's value at top level).
                    stable_id=scoped_table_stable_id(
                        kind="enum", lang="csharp", path=rel_path, name=name,
                        scope=_csharp_scope(node, source),
                    ),
                    # An enum takes no type parameters (C# has no generic enum).
                    meta={"type_arity": 0},
                    modifiers=enum_modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="public" in enum_modifiers,
                    qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[name] = symbol

                # WI-duguk: the enum's MEMBERS. Without them the enum is a
                # container with nothing in it, so the containment linker roots
                # nothing and `slice --reverse` from the enum returns the
                # container alone. Named `Color.Red` to match the class-field
                # branch below, whose `.` the containment linker splits on.
                # An explicitly-valued member (`Green = 2`) carries the literal
                # after its identifier and is otherwise the same node.
                member_list = find_child_by_type(
                    node, "enum_member_declaration_list",
                )
                enum_chain = _csharp_member_chain(node, source, name)
                for member in member_list.children if member_list else ():
                    if member.type != "enum_member_declaration":
                        continue
                    m_name_node = find_child_by_type(member, "identifier")
                    if m_name_node is None:  # pragma: no cover - always named
                        continue
                    m_name = node_text(m_name_node, source)
                    m_full = f"{name}.{m_name}"
                    m_start = member.start_point[0] + 1
                    m_end = member.end_point[0] + 1
                    m_qualified = _make_csharp_qualified_name(
                        ns_name, [*cls_ancestors, name], m_name,
                    )
                    m_sym = Symbol(
                        id=make_symbol_id(
                            "csharp", str(file_path), m_start, m_end,
                            m_full, "field",
                        ),
                        name=m_full,
                        kind="field",
                        language="csharp",
                        path=str(file_path),
                        span=Span(
                            start_line=m_start,
                            end_line=m_end,
                            start_col=member.start_point[1],
                            end_col=member.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        stable_id=make_typed_stable_id(
                            "field", name,
                            visibility_from_modifiers(enum_modifiers),
                            name=m_name, qualified_name=f"{enum_chain}.{m_name}",
                            file_stable_id=file_stable_id,
                        ),
                        modifiers=enum_modifiers,
                        line_span=m_end - m_start + 1,
                        # A member is as reachable as its enum; C# has no
                        # per-member access modifier.
                        is_exported="public" in enum_modifiers,
                        qualified_name=m_qualified,
                    )
                    analysis.add_symbol(m_sym, member)
                    analysis.symbol_by_name[m_full] = m_sym

        # Method declaration
        elif node.type == "method_declaration":
            name = _extract_method_name(node, source)
            if name:
                current_class = _get_enclosing_class(node, source)
                if current_class:
                    full_name = f"{current_class}.{name}"
                else:
                    full_name = name  # pragma: no cover - should always be in class

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Extract all annotations for FRAMEWORK_PATTERNS phase
                annotations = _extract_annotations(node, source)

                # Build meta dict
                meta = None
                if annotations:
                    meta = {"annotations": annotations}
                # An extension method (``static R M(this T x, ...)``): its
                # receiver's type as written, which the receiver-type dispatch
                # linker matches against a call's ``receiver_type_hint``.
                receiver_type = _csharp_extension_receiver(node, source)
                if receiver_type is not None:
                    meta = {**(meta or {}), "extension_receiver": receiver_type}
                # The parameters it declares, and how many type parameters
                # it declares itself, for overload choice (WI-tosut).
                meta = {
                    **(meta or {}), **_csharp_parameters(node, source),
                    "type_arity": len(declared_type_parameters(node, source)[0]),
                }
                # The declared return type as written (none for ``void``),
                # which the shared call resolution reads (ADR-0064 step 1).
                return_type = _csharp_return_type(node, source)
                if return_type is not None:
                    meta["return_type"] = return_type

                # Extract signature
                signature = _extract_csharp_signature(node, source, is_constructor=False)
                modifiers = _extract_modifiers(node)

                # Typed stable_id (spec §6 typed tier)
                norm_sig = normalize_with_type_parameters(
                    normalize_csharp_signature, signature, node, source)
                # INV-fabih: the full namespace/type chain, not the nearest
                # owner (``full_name``) two nested owners share.
                hashed_name = _csharp_hashed_member_name(node, source, name)
                stable_id = make_typed_stable_id(
                    "method", norm_sig, visibility_from_modifiers(modifiers),
                    name=hashed_name,
                    qualified_name=_csharp_member_chain(node, source, hashed_name),
                    file_stable_id=file_stable_id,
                    is_async=declares_async(node),
                ) if norm_sig else None

                ns_name = _get_csharp_enclosing_namespace(node, source)
                cls_ancestors = _get_csharp_class_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("csharp", str(file_path), start_line, end_line, full_name, "method"),
                    name=full_name,
                    kind="method",
                    language="csharp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta=meta,
                    stable_id=stable_id,
                    signature=signature,
                    docstring=extract_preceding_doc_comment(node, source, "csharp"),
                    modifiers=modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="public" in modifiers,
                    qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, name),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "csharp"),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[name] = symbol
                analysis.symbol_by_name[full_name] = symbol

        # Constructor declaration
        elif node.type == "constructor_declaration":
            name = extract_name_from_declaration(node)
            if name:
                current_class = _get_enclosing_class(node, source)
                full_name = f"{current_class}.{name}" if current_class else name

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Extract signature (constructors have no return type)
                signature = _extract_csharp_signature(node, source, is_constructor=True)
                modifiers = _extract_modifiers(node)

                # Typed stable_id (spec §6 typed tier)
                norm_sig = normalize_with_type_parameters(
                    normalize_csharp_signature, signature, node, source)
                stable_id = make_typed_stable_id(
                    "constructor", norm_sig, visibility_from_modifiers(modifiers),
                    name=name, qualified_name=_csharp_member_chain(node, source, name),
                    file_stable_id=file_stable_id,
                ) if norm_sig else None

                ns_name = _get_csharp_enclosing_namespace(node, source)
                cls_ancestors = _get_csharp_class_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("csharp", str(file_path), start_line, end_line, full_name, "constructor"),
                    name=full_name,
                    kind="constructor",
                    language="csharp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta=_csharp_parameters(node, source) or None,
                    stable_id=stable_id,
                    signature=signature,
                    docstring=extract_preceding_doc_comment(node, source, "csharp"),
                    modifiers=modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="public" in modifiers,
                    qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, name),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "csharp"),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[name] = symbol
                analysis.symbol_by_name[full_name] = symbol

        # Property declaration
        elif node.type == "property_declaration":
            name = extract_name_from_declaration(node)
            if name:
                current_class = _get_enclosing_class(node, source)
                full_name = f"{current_class}.{name}" if current_class else name

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                prop_modifiers = _extract_modifiers(node)
                ns_name = _get_csharp_enclosing_namespace(node, source)
                cls_ancestors = _get_csharp_class_ancestors(node, source)
                prop_qualified = _make_csharp_qualified_name(ns_name, cls_ancestors, name)
                prop_type = node.child_by_field_name("type")
                symbol = Symbol(
                    id=make_symbol_id("csharp", str(file_path), start_line, end_line, full_name, "property"),
                    name=full_name,
                    kind="property",
                    language="csharp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    # The block namespaces and types around it (a file-scoped
                    # namespace is single per file: the file anchor has it).
                    stable_id=make_typed_stable_id(
                        "property",
                        _csharp_hashed_type(node_text(prop_type, source))
                        if prop_type is not None else "",
                        visibility_from_modifiers(prop_modifiers),
                        name=_csharp_hashed_member_name(node, source, name),
                        qualified_name=_csharp_member_chain(
                            node, source, _csharp_hashed_member_name(node, source, name)),
                        file_stable_id=file_stable_id,
                    ),
                    modifiers=prop_modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="public" in prop_modifiers,
                    qualified_name=prop_qualified,
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[name] = symbol
                analysis.symbol_by_name[full_name] = symbol

        # Indexer / operator / conversion operator / destructor / event with
        # accessors -- member forms with a body, given a symbol so their calls
        # are not credited to the class (WI-binap).
        elif node.type in _CSHARP_BODY_MEMBER_DECLS:
            body_member = _csharp_body_member(node, source)
            if body_member is not None:
                m_kind, m_name, m_signature = body_member
                current_class = _get_enclosing_class(node, source)
                full_name = f"{current_class}.{m_name}" if current_class else m_name
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                modifiers = _extract_modifiers(node)
                annotations = _extract_annotations(node, source)
                ns_name = _get_csharp_enclosing_namespace(node, source)
                cls_ancestors = _get_csharp_class_ancestors(node, source)
                # The event's "signature" is its delegate type, hashed as a
                # field's type is (WI-ruros: it was hashed as written, so an
                # alias or a keyword spelling moved it); the others' parameter
                # lists normalise like a method's.
                norm_sig = (
                    _csharp_hashed_type(m_signature) if m_kind == "event"
                    else normalize_csharp_signature(m_signature) or m_signature
                )
                symbol = Symbol(
                    id=make_symbol_id("csharp", str(file_path), start_line, end_line, full_name, m_kind),
                    name=full_name,
                    kind=m_kind,
                    language="csharp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta=_body_member_meta(node, source, m_kind, annotations),
                    stable_id=make_typed_stable_id(
                        m_kind, norm_sig, visibility_from_modifiers(modifiers),
                        name=_csharp_hashed_member_name(node, source, m_name),
                        qualified_name=_csharp_member_chain(
                            node, source, _csharp_hashed_member_name(node, source, m_name)),
                        file_stable_id=file_stable_id,
                    ),
                    signature=m_signature,
                    docstring=extract_preceding_doc_comment(node, source, "csharp"),
                    modifiers=modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported="public" in modifiers,
                    qualified_name=_make_csharp_qualified_name(ns_name, cls_ancestors, m_name),
                    cyclomatic_complexity=(
                        None if m_kind == "event"
                        else compute_cyclomatic_complexity(node, "csharp")
                    ),
                )
                analysis.add_symbol(symbol, node)
                # Only the qualified name: none of these is called by a bare name
                # (``this[]``, ``operator+``, ``~A``), and an event with accessors
                # cannot be invoked at all (CS0079).
                analysis.symbol_by_name[full_name] = symbol

        # Field declarations — WI-jusus (emission-parity F5): emit a kind="field"
        # Symbol per declarator AND populate class_field_types for chained-call
        # resolution. C# field attributes ([Inject] DI, EF [Column]/[Key] ORM)
        # live in attribute_list and flow through meta["annotations"] into
        # _extract_attribute_edges as decorated_by edges (anchored on the field).
        # Properties are a separate property_declaration -> kind="property".
        elif node.type == "field_declaration":
            enclosing = _get_enclosing_class(node, source)
            if enclosing:
                var_decl = find_child_by_type(node, "variable_declaration")
                if var_decl:
                    # Full declared type (signature): the first child of the
                    # variable_declaration (identifier / predefined_type /
                    # generic_name / qualified_name / array_type, ...).
                    type_node = var_decl.children[0] if var_decl.children else None
                    field_type = (
                        node_text(type_node, source) if type_node is not None else None
                    )
                    # A user type as written, type arguments kept (for
                    # class_field_types chained resolution).
                    type_name = None
                    type_id = find_child_by_type(var_decl, "identifier")
                    if type_id:
                        type_name = node_text(type_id, source)
                    else:
                        gen_name = find_child_by_type(var_decl, "generic_name")
                        if gen_name:
                            type_name = node_text(gen_name, source)
                    modifiers = _extract_modifiers(node)
                    annotations = _extract_annotations(node, source)
                    ns_name = _get_csharp_enclosing_namespace(node, source)
                    cls_ancestors = _get_csharp_class_ancestors(node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    for var_declarator in var_decl.children:
                        if var_declarator.type != "variable_declarator":
                            continue
                        name_node = find_child_by_type(var_declarator, "identifier")
                        if name_node is None:
                            continue  # pragma: no cover - a declarator always names a field
                        field_name = node_text(name_node, source)
                        full_name = f"{enclosing}.{field_name}"
                        qualified = _make_csharp_qualified_name(
                            ns_name, cls_ancestors, field_name,
                        )
                        f_sym = Symbol(
                            id=make_symbol_id("csharp", str(file_path), start_line, end_line, full_name, "field"),
                            name=full_name,
                            kind="field",
                            language="csharp",
                            path=str(file_path),
                            span=Span(
                                start_line=start_line,
                                end_line=end_line,
                                start_col=node.start_point[1],
                                end_col=node.end_point[1],
                            ),
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            meta={"annotations": annotations} if annotations else None,
                            stable_id=make_typed_stable_id(
                                "field", _csharp_hashed_type(field_type or ""),
                                visibility_from_modifiers(modifiers),
                                name=field_name,
                                qualified_name=_csharp_member_chain(node, source, field_name),
                                file_stable_id=file_stable_id,
                            ),
                            signature=field_type,
                            modifiers=modifiers,
                            line_span=end_line - start_line + 1,
                            is_exported="public" in modifiers,
                            qualified_name=qualified,
                        )
                        analysis.add_symbol(f_sym, node)
                        analysis.symbol_by_name[field_name] = f_sym
                        analysis.symbol_by_name[full_name] = f_sym
                        if type_name:
                            if enclosing not in analysis.class_field_types:
                                analysis.class_field_types[enclosing] = {}
                            analysis.class_field_types[enclosing][field_name] = type_name

        # WI-lusof: a field-like event (``event H E1, E2;``), one ``event``
        # symbol per declarator, minted as an event with accessors is, so
        # rewriting one form as the other keeps its id.
        elif node.type == "event_field_declaration":
            symbol_list = _csharp_field_like_events(node, source, run, file_path, file_stable_id)
            for e_sym in symbol_list:
                analysis.add_symbol(e_sym, node)
                analysis.symbol_by_name[e_sym.name] = e_sym

        # WI-lusof: a delegate type, a type symbol named as a type is.
        elif node.type == "delegate_declaration":
            d_sym = _csharp_delegate(node, source, run, file_path, file_stable_id)
            if d_sym is not None:
                analysis.add_symbol(d_sym, node)
                analysis.symbol_by_name[d_sym.name] = d_sym

        # WI-lusof: a local function (in a member's body or a top-level
        # statement). Not entered in ``symbol_by_name``: a call reaches it by
        # lexical scope (``_extract_edges_from_file``), never by a name a
        # member of the type could share.
        elif node.type == "local_function_statement":
            l_sym = _csharp_local_function(node, source, run, file_path, file_stable_id)
            if l_sym is not None:
                analysis.add_symbol(l_sym, node)

    # Post-pass (INV-jahiv) to populate docstrings on any
    # symbols (e.g. class/interface/struct/enum/property) whose emit
    # site does not call extract_preceding_doc_comment inline. CSharp
    # overrides analyze() and bypasses the base run_pipeline path, so
    # we re-implement the same post-pass here.
    populate_docstrings_from_tree(tree.root_node, source, analysis.symbols)

    return analysis


def _enclosing_member(node: "tree_sitter.Node", decl_index: SymbolsAt) -> Optional[Symbol]:
    """The member whose declaration contains ``node``: a method, constructor,
    property, indexer, operator, destructor or event (``_CSHARP_MEMBER_BODY_NODES``).

    Keyed by the declaration's POSITION, not its name (INV-midag). The short
    name is shared by overloads, by two indexers (both ``this[]``), and by one
    method name in two classes of one file: livebook's ElixirKit.cs defines
    ``Stop`` / ``Subscribe`` in both ``API`` and ``Release`` / ``Client``. A
    name lookup would return whichever registered last.
    """
    return enclosing_declared_symbol(node, decl_index, _CSHARP_MEMBER_BODY_NODES)


#: INV-bamij: type declarations whose BODY anchors a call in no method (a
#: static field's lambda or initialiser).
_CSHARP_TYPE_BODY_NODES: frozenset[str] = frozenset({
    "class_declaration", "struct_declaration", "interface_declaration",
    "record_declaration", "enum_declaration",
})


def _csharp_unresolved_module(
    receiver_name: Optional[str],
    var_types: dict[str, str],
    local_symbols: dict[str, Symbol],
    enclosing_class: Optional[str],
) -> str:
    """The module slot for a call nothing resolved (INV-bamij's csharp half).

    The receiver's own spelling only when it names a TYPE: capitalised, not a
    tracked local, and not a member of the enclosing class (C# spells
    properties in PascalCase too, so ``Config.Load()`` may be a call on a
    property, and a member name in the slot is INV-kotob's defect). Anything
    else is ``external``.
    """
    if (
        receiver_name
        and receiver_name[:1].isupper()
        and receiver_name not in var_types
        and f"{enclosing_class}.{receiver_name}" not in local_symbols
    ):
        return receiver_name
    return "external"


#: A declaration of a variable, by the field that names it (a
#: ``variable_declarator`` and a lambda's ``implicit_parameter`` are read
#: apart): what makes ``x`` in ``x.M()`` a variable and not a type. Each of
#: these names its type in its ``type`` field. A ``params`` parameter is no
#: ``parameter`` node: its type and name are fields of the parameter list.
_CSHARP_LOCAL_NAME_FIELDS: dict[str, str] = {
    "parameter": "name", "parameter_list": "name", "foreach_statement": "left",
    "catch_declaration": "name", "declaration_pattern": "name",
    "declaration_expression": "name", "recursive_pattern": "name",
}

#: ``var x = e`` where ``e`` writes the type it has, by the field of ``e``
#: that writes it: ``new Foo<int>(...)``, ``(Foo)y``, ``y as Foo``.
_CSHARP_TYPE_WRITING_EXPRESSIONS: dict[str, str] = {
    "object_creation_expression": "type", "cast_expression": "type",
    "as_expression": "right",
}


def _initializer_value(declarator: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The value a ``variable_declarator`` binds (the node after its ``=``;
    the grammar gives it no field name), or None for ``Foo x;``."""
    children = declarator.children
    equals = next((i for i, c in enumerate(children) if c.type == "="), len(children))
    return children[equals + 1] if equals + 1 < len(children) else None


def _initializer_type(declarator: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The type of ``var x = e`` when ``e`` writes it (a ``new``, a cast, an
    ``as``), else None. A call's result is typed apart, when this file binds
    the call (:func:`_track_csharp_return_type`)."""
    value = _initializer_value(declarator)
    field = _CSHARP_TYPE_WRITING_EXPRESSIONS.get(value.type) if value is not None else None
    written = value.child_by_field_name(field) if value is not None and field is not None else None
    return _declared_type(node_text(written, source)) if written is not None else None


class _Declared(NamedTuple):
    """One variable a declaration node declares (:func:`_local_declarations`):
    its type as a receiver's (THE RULE, :func:`_declared_type`) and as an
    argument entry states it (:func:`_argument_type`); None when the
    declaration gives none."""

    name: str
    typed: Optional[str]
    argument: Optional[str]


def _argument_type(text: str) -> Optional[str]:
    """The type an argument entry states for a value declared or written as
    ``text`` (``meta["arguments"]``; WI-tosut): THE RULE's spelling
    (:func:`_declared_type`), except that an ARRAY is kept, its rank written
    without its sizes (``int[3]`` -> ``int[]``, ``Foo[2, 4]`` -> ``Foo[,]``):
    an array is no receiver whose methods a repository declares, but it is
    an argument ``argument_fit`` tells from a ``string`` or a ``byte``. An
    array of a nullable element (``int?[]``), a pointer's, a tuple's: None.
    """
    words = text.split()
    while len(words) > 1 and words[0] in ("ref", "readonly", "scoped"):
        words.pop(0)
    joined = "".join(words)
    depth, cut = 0, -1
    for index, ch in enumerate(joined):
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        elif ch == "[" and depth == 0:
            cut = index
            break
    if cut < 0:
        return _declared_type(joined)
    element, rank = joined[:cut], joined[cut:]
    element_type = None if element.endswith("?") else _declared_type(element)
    if element_type is None or not rank.endswith("]"):
        return None
    return element_type + re.sub(
        r"\[([^\]]*)\]", lambda m: "[" + "," * m.group(1).count(",") + "]", rank,
    )


def _transparent(node: "tree_sitter.Node") -> "tree_sitter.Node":
    """``node`` seen through what does not change the value's type for a
    call on it: parentheses (``(F()).M()``) and the null-forgiving ``!``
    (``F()!.M()``, ``x!.M()``). NOT seen through: ``await`` (the value is
    the task's result, not the call's: a receiver reached through it is
    typed from no declared return type), a cast and ``as`` (they write a
    type of their own), ``?.``."""
    while True:
        if node.type == "parenthesized_expression":
            inner = next((c for c in node.named_children if c.type != "comment"), None)
        elif node.type == "postfix_unary_expression" and node.children[-1].type == "!":
            inner = node.named_children[0] if node.named_children else None
        else:
            return node
        if inner is None:
            return node  # pragma: no cover - the grammar requires the operand
        node = inner


def _local_declarations(
    node: "tree_sitter.Node", source: bytes,
) -> list[_Declared]:
    """The variables ``node`` declares, each with its type by THE RULE
    (:func:`_declared_type`, None when the declaration gives none) and as an
    argument states it (:func:`_argument_type`; for ``var x = e``, the type
    ``e`` writes, as for a receiver): a local
    (``Foo x = e;``, ``Foo x;``, ``Foo x = new();``, several declarators,
    ``using Foo x = e;``, ``using (Foo x = e)``, ``for (Foo x = e; ...)``),
    ``var x = e`` typed by ``e`` when ``e`` writes its type
    (:func:`_initializer_type`), ``var (a, b)`` (untyped), a parameter (of a
    member, a local function or a lambda, explicitly typed or not), a
    ``foreach (Foo x in e)``, ``catch (Foo ex)``, a pattern (``e is Foo x``,
    ``case Foo x:``, ``Foo { } x``) and ``out Foo x``. A field declares its
    variables the same way (a ``variable_declarator``). Empty for any other
    node. Each is a declaration by the grammar, so a name found here IS a
    variable; a variable this misses is only not known to be one."""
    if node.type == "implicit_parameter":
        return [_Declared(node_text(node, source), None, None)]
    if node.type == "variable_declarator":
        tuple_pattern = find_child_by_type(node, "tuple_pattern")
        if tuple_pattern is not None:
            return [_Declared(node_text(c, source), None, None) for c in tuple_pattern.children
                    if c.type == "identifier"]
        declaration = node.parent
        written = declaration.child_by_field_name("type") if declaration is not None else None
        if written is None:
            typed = argument = None  # pragma: no cover - a declarator is in a declaration that writes a type
        elif written.type == "implicit_type":
            typed = argument = _initializer_type(node, source)
        else:
            typed = _declared_type(node_text(written, source))
            argument = _argument_type(node_text(written, source))
        return [_Declared(node_text(n, source), typed, argument)
                for n in _find_children_by_type(node, "identifier")[:1]]
    field = _CSHARP_LOCAL_NAME_FIELDS.get(node.type)
    named = node.child_by_field_name(field) if field is not None else None
    if named is not None and named.type == "identifier":
        written = node.child_by_field_name("type")
        text = node_text(written, source) if written is not None else None
        return [_Declared(
            node_text(named, source),
            _declared_type(text) if text is not None else None,
            _argument_type(text) if text is not None else None,
        )]
    return []


def _local_function_in_scope(
    node: "tree_sitter.Node", name: str, source: bytes,
) -> Optional["tree_sitter.Node"]:
    """The declaration of the local function called ``name`` visible at
    ``node``, or None: the one declared in the nearest block (or top-level
    statement) that encloses ``node``. C# makes a local function visible
    throughout its block, before its declaration too, and it hides a member
    of the same name; it cannot be overloaded (CS0128), so the name is the
    whole key. A call to it is bound to its symbol (WI-lusof)."""
    current = node.parent
    while current is not None and current.type not in _CSHARP_TYPE_DECLS:
        for child in current.children:
            if child.type == "global_statement" and child.named_children:
                child = child.named_children[0]
            if child.type == "local_function_statement":
                declared = child.child_by_field_name("name")
                if declared is not None and node_text(declared, source) == name:
                    return child
        current = current.parent
    return None


def _dotted_receiver(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The receiver as a dotted name when it can name a type or a namespace
    path (``Util``, ``Ns.Util``, ``Cache<int>``, ``Ns.Gen<int>``), in the
    spelling of :func:`_written_type`, else None (a call, ``this``, an
    indexer, a literal ...)."""
    if node.type in ("identifier", "generic_name"):
        return _written_type(node_text(node, source))
    if node.type == "member_access_expression":
        expression = node.child_by_field_name("expression")
        name = node.child_by_field_name("name")
        if expression is None or name is None or name.type not in ("identifier", "generic_name"):
            return None  # pragma: no cover - the grammar names a member by one of the two
        owner = _dotted_receiver(expression, source)
        return _written_type(f"{owner}.{node_text(name, source)}") if owner else None
    return None


def _constructed_type_as_written(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The type an ``object_creation_expression`` names when it is not a bare
    identifier: a generic name (``new List<int>()`` -> ``List``) or one
    written through its namespace (``new System.Text.StringBuilder()``), type
    arguments dropped as the other languages' construction stubs drop them; a
    keyword type is its keyword (``new object()``). None for any other form
    (``new int?(5)``, a tuple type)."""
    for child in node.children:
        if child.type in (
            "generic_name", "qualified_name", "alias_qualified_name", "predefined_type",
        ):
            return _strip_type_arguments(_written_type(node_text(child, source)))
    return None


#: The kinds of the C# symbols that declare constructors: what a ``new``
#: whose constructor is found constructs.
_CONSTRUCTOR_OWNER_KINDS: frozenset[str] = frozenset({"class", "struct", "record"})

#: The kinds a ``new T(..)`` constructs: a type that declares constructors,
#: an ``enum`` (``new E()`` is its zero value) and a delegate type (kind
#: ``type``: ``new D(M)``). A property, field, method or interface that
#: shares the name is no construction target (WI-hovul).
_CONSTRUCTED_KINDS: frozenset[str] = _CONSTRUCTOR_OWNER_KINDS | {"enum", "type"}


def _constructed_types(symbols: Iterable[Symbol]) -> dict[str, Symbol]:
    """The types among ``symbols`` a ``new`` can build, by name, every
    holder of a name kept (``HolderRegistry``): ``Builder`` and
    ``Builder<T>`` share the name, and a plain registry keeps the last."""
    types: dict[str, Symbol] = HolderRegistry()
    for symbol in symbols:
        if symbol.kind in _CONSTRUCTED_KINDS:
            types[symbol.name] = symbol
    return types


def _builds(symbol: Symbol, written_arity: int) -> bool:
    """Whether a ``new`` naming ``symbol``'s name with ``written_arity`` type
    arguments can construct ``symbol``: a kind a ``new`` constructs, of the
    type arity written (``new Builder()`` is not ``Builder<T>``)."""
    return (
        symbol.kind in _CONSTRUCTED_KINDS
        and _type_arity_of(symbol, written_arity) == written_arity
    )


def _constructor_owners(symbols: list[Symbol]) -> dict[str, Symbol]:
    """For each constructor of one file's ``symbols``, the type that declares
    it: the tightest type symbol of the constructor's name that encloses it.
    A construction that finds the constructor lands its ``instantiates``
    edge on this type, and its type arity (``meta["type_arity"]``) tells
    ``Policy()`` from ``Policy<TResult>()``, which share the name
    ``Policy.Policy``. A constructor no type encloses (none, in valid C#) is
    left out."""
    types = [s for s in symbols if s.span is not None and s.kind in _CONSTRUCTOR_OWNER_KINDS]
    owners: dict[str, Symbol] = {}
    for ctor in symbols:
        span = ctor.span
        if ctor.kind != "constructor" or span is None:
            continue
        owner = ctor.name.rsplit(".", 1)[-1]
        around = [t for t in types if t.name.rsplit(".", 1)[-1] == owner
                  and t.span is not None and t.span.encloses(span)]
        if around:
            owners[ctor.id] = min(around, key=lambda t: t.span.end_line - t.span.start_line
                                  if t.span is not None else 0)
    return owners


def _constructed_arity(node: "tree_sitter.Node") -> int:
    """How many type arguments ``new T<..>(..)`` writes for its type
    (``new Box<int>()`` 1, ``new Box()`` 0). A type written through its
    namespace is reported as written and bound by the linkers, not here."""
    written = node.child_by_field_name("type")
    listed = (find_child_by_type(written, "type_argument_list")
              if written is not None and written.type == "generic_name" else None)
    return len(listed.named_children) if listed is not None else 0


def _type_arity_of(type_symbol: Optional[Symbol], written: int) -> int:
    """The type arity of ``type_symbol`` (``meta["type_arity"]``): the type
    a construction may build, or the one that declares a constructor;
    ``written``, the arity the construction writes, when no type or arity is
    known, so the candidate stays one."""
    arity = (type_symbol.meta or {}).get("type_arity") if type_symbol is not None else None
    return arity if isinstance(arity, int) else written


def _construction_edge(
    caller: Symbol, constructed: Symbol, node: "tree_sitter.Node", run: AnalysisRun,
    by: Optional[str], score: Optional[float] = None,
) -> Edge:
    """The ``instantiates`` edge of ``new T(..)`` to the type ``constructed``:
    the one edge of a construction site, whatever constructor runs."""
    return Edge.create(
        src=caller.id,
        dst=constructed.id,
        edge_type="instantiates",
        line=node.start_point[0] + 1,
        evidence_type="ast_call",
        resolution_score=score,
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        meta={"call_construct": "constructor"},
        resolved_by=by,
    )


def _construction_stub(
    caller: Symbol, written: str, node: "tree_sitter.Node", run: AnalysisRun,
    stated: "_ArgumentsOf", candidates: Optional[list[str]] = None,
) -> Edge:
    """The unresolved ``instantiates`` stub of ``new written(...)``: the type
    as written, the number of arguments (none for ``new T { .. }``), what
    each is (``stated``, :func:`_argument_entries`), and the constructors
    the count left tied (``candidates``), when it left several."""
    arguments = find_child_by_type(node, "argument_list")
    entries = stated(arguments) if arguments is not None else []
    return make_unresolved_edge(
        "csharp", caller.id, written, node.start_point[0] + 1,
        PASS_ID, run.execution_id,
        instantiates=True,
        call_construct="constructor",
        argument_count=len(entries),
        arguments=entries,
        candidates=candidates,
    )


def _resolve_member_chain(
    node: "tree_sitter.Node",
    source: bytes,
    field_type_registry: dict[str, dict[str, str]],
    enclosing_class: str | None,
) -> str | None:
    """Resolve a chained member_access_expression rooted at ``this`` to a type.

    Walks nested ``member_access_expression`` nodes to decompose a receiver like
    ``this._inner._db`` into segments [``_inner``, ``_db``], then iteratively
    resolves through ``field_type_registry`` starting from ``enclosing_class``.

    Returns the resolved type name, or None if resolution fails at any step.
    """
    if not field_type_registry or enclosing_class is None:
        return None  # pragma: no cover - caller checks registry exists

    # Decompose the chain leaf-to-root.
    segments: list[str] = []
    cur = node
    while cur.type == "member_access_expression":
        ids = _find_children_by_type(cur, "identifier")
        if ids:
            segments.append(node_text(ids[-1], source))
        else:
            return None  # pragma: no cover - valid C# always has identifiers
        # Descend into the nested member_access_expression (the receiver part)
        inner = find_child_by_type(cur, "member_access_expression")
        if inner:
            cur = inner
        else:
            # Check if the remaining child is ``this``
            this_node = find_child_by_type(cur, "this")
            if this_node:
                break
            return None  # pragma: no cover - non-this base (e.g. foo._x)

    # Must be rooted at ``this``
    if cur.type == "member_access_expression":
        if not find_child_by_type(cur, "this"):
            return None  # pragma: no cover - defensive
    elif cur.type != "this":  # pragma: no cover - defensive
        return None

    # Segments were collected leaf-to-root; reverse to walk root-to-leaf.
    segments.reverse()

    # Walk the chain starting from enclosing class. The registry is keyed by
    # the bare type name; a field's type is kept as written (``Box<int>``),
    # so the next step looks it up without its arguments.
    current_type = enclosing_class
    for field_name in segments:
        fields = field_type_registry.get(_strip_type_arguments(current_type))
        if fields is None:
            return None
        next_type = fields.get(field_name)
        if next_type is None:
            return None
        current_type = next_type

    return current_type


def _argument_count(call: "tree_sitter.Node") -> Optional[int]:
    """How many arguments an ``invocation_expression`` writes (WI-tosut): the
    ``argument`` nodes of its argument list. A named argument, ``out var x``
    and ``ref x`` are arguments; a comment in the list is not; a generic
    method's type arguments are in its name, not here; the receiver of
    ``x.F(1)`` is not one. The grammar gives every invocation an argument
    list; a method group (``Select(Parse)``) is no invocation."""
    arguments = call.child_by_field_name("arguments")
    if arguments is None:
        return None  # pragma: no cover - the grammar requires the list
    return sum(1 for c in arguments.children if c.type == "argument")


class _CallParts(NamedTuple):
    """What an ``invocation_expression`` calls (:func:`_call_parts`)."""

    #: The receiver as written (``x`` of ``x.M()`` and of ``x?.M()``), None
    #: for a bare call.
    receiver: Optional["tree_sitter.Node"]
    #: The node naming the method (an ``identifier`` or a ``generic_name``),
    #: None for a callee that names none.
    name: Optional["tree_sitter.Node"]
    #: Written ``x?.M()``: the receiver is a value, never a type.
    conditional: bool


def _call_parts(call: "tree_sitter.Node") -> _CallParts:
    """The receiver and the method name of an invocation: ``x.M()`` /
    ``x.M<T>()``; a bare ``M()`` / ``M<T>()``; and the null-conditional
    ``x?.M()`` (the grammar's ``conditional_access_expression`` whose last
    part is a member binding: its ``condition`` is the receiver), which
    calls ``M`` on ``x`` as ``x.M()`` does when ``x`` is not null (WI-mozub).
    ``x?.y?.M()`` is a call on ``x?.y``, a property read, as ``x.y.M()`` is
    on ``x.y``. No name for any other callee: a delegate's call ``f()()``,
    an indexer's ``x?[i]()``."""
    function = call.child_by_field_name("function")
    if function is None:
        return _CallParts(None, None, False)  # pragma: no cover - the grammar requires it
    if function.type == "member_access_expression":
        return _CallParts(
            function.child_by_field_name("expression"),
            function.child_by_field_name("name"), False,
        )
    if function.type == "conditional_access_expression":
        binding = function.named_children[-1] if function.named_children else None
        if binding is not None and binding.type == "member_binding_expression":
            return _CallParts(
                function.child_by_field_name("condition"),
                binding.child_by_field_name("name"), True,
            )
        return _CallParts(None, None, False)
    if function.type in ("identifier", "generic_name"):
        return _CallParts(None, function, False)
    return _CallParts(None, None, False)


def _callee_name_node(call: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The node naming the method an ``invocation_expression`` calls
    (:func:`_call_parts`): the member's name of ``x.M()``, ``x.M<T>()`` and
    ``x?.M()``, or the callee of a bare ``M()`` / ``M<T>()``; None for any
    other callee (a delegate's call ``f()()``)."""
    return _call_parts(call).name


def _type_argument_count(call: "tree_sitter.Node") -> int:
    """How many explicit type arguments an invocation writes (WI-tosut part
    b): the types of the callee's ``type_argument_list`` (``Handle<Ex>()``
    1, ``Pair<A, B>()`` 2), 0 for a callee written without one, whose type
    arguments are inferred. The shared pass keeps the overloads that declare
    that many type parameters (``overload_arity.by_type_arguments``)."""
    name = _callee_name_node(call)
    listed = find_child_by_type(name, "type_argument_list") if name is not None else None
    return len(listed.named_children) if listed is not None else 0


#: The type C# gives a literal of a kind that has one, in C#'s own name
#: (``argument_fit``'s C# table reads these names). An integer or a real
#: literal is typed by its value and suffix (:func:`_numeric_literal_type`).
_CSHARP_LITERAL_TYPES: dict[str, str] = {
    "boolean_literal": "bool", "character_literal": "char",
    "string_literal": "string", "verbatim_string_literal": "string",
    "raw_string_literal": "string", "interpolated_string_expression": "string",
}

#: The integer types in C#'s order for a literal (spec 6.4.5.3): the first
#: that holds the value among those its suffix allows.
_CSHARP_INTEGER_LITERAL_TYPES: tuple[tuple[str, int, frozenset[str]], ...] = (
    ("int", 2**31 - 1, frozenset({""})),
    ("uint", 2**32 - 1, frozenset({"", "u"})),
    ("long", 2**63 - 1, frozenset({"", "l"})),
    ("ulong", 2**64 - 1, frozenset({"", "u", "l", "ul", "lu"})),
)

#: A real literal's type by its suffix; no suffix is ``double``.
_CSHARP_REAL_SUFFIXES: dict[str, str] = {"f": "float", "d": "double", "m": "decimal"}

#: A construction, an array creation, a cast, ``default(T)``, ``out T x``
#: and ``e as T`` write the type they have, by the field that holds it.
_CSHARP_TYPED_EXPRESSIONS: dict[str, str] = {
    "object_creation_expression": "type", "array_creation_expression": "type",
    "cast_expression": "type", "default_expression": "type",
    "declaration_expression": "type", "as_expression": "right",
}


def _numeric_literal_type(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """An ``integer_literal``'s or a ``real_literal``'s type: an integer by
    its suffix and the first of ``int`` / ``uint`` / ``long`` / ``ulong``
    that holds its value (None past ``ulong``); a real by its suffix
    (``f`` float, ``m`` decimal, else double)."""
    text = node_text(node, source).replace("_", "").lower()
    if node.type == "real_literal":
        return _CSHARP_REAL_SUFFIXES.get(text[-1], "double")
    digits = text.rstrip("ul")
    suffix = text[len(digits):]
    base = 16 if digits.startswith("0x") else 2 if digits.startswith("0b") else 10
    value = int(digits[2:] if base != 10 else digits, base)
    return next((name for name, limit, suffixes in _CSHARP_INTEGER_LITERAL_TYPES
                 if suffix in suffixes and value <= limit), None)


def _this_type(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The type ``this`` is at ``node``: the nearest enclosing type
    declaration's name with its type parameters as written (``Outer<T,U>``),
    the spelling of a hint (:func:`_written_type`); None outside a type."""
    current = node.parent
    while current is not None and current.type not in _CSHARP_TYPE_DECLS:
        current = current.parent
    name = current.child_by_field_name("name") if current is not None else None
    if current is None or name is None:
        return None
    parameters = find_child_by_type(current, "type_parameter_list")
    clause = node_text(parameters, source) if parameters is not None else ""
    return _written_type(node_text(name, source) + clause)


class _ArgumentReader(NamedTuple):
    """What the edge walk knows of the names an argument may be
    (:func:`_argument_value`): ``variable(name)`` is the type an argument
    entry states for a variable, ``""`` for one declared with no type a
    stated type can carry, None for a name no variable has; ``method(name)``
    says the name is a method group (a method of the enclosing type, a local
    function in scope); ``this`` is the type ``this`` is."""

    variable: Callable[[str], Optional[str]]
    method: Callable[[str], bool]
    this: Optional[str]


def _named_value(name: str, reader: _ArgumentReader) -> dict[str, Any]:
    """A name as an argument: a variable's type, a method group's shape."""
    typed = reader.variable(name)
    if typed is None:
        return {"shape": "lambda"} if reader.method(name) else {}
    return {"type_": typed} if typed else {}


def _argument_value(
    node: "tree_sitter.Node", source: bytes, reader: _ArgumentReader,
) -> dict[str, Any]:
    """What an argument's expression states (``argument_entry``'s ``type_``
    or ``shape``): see :func:`_argument_entries`. ``{}`` for anything else."""
    kind = node.type
    if kind == "parenthesized_expression" and node.named_children:
        return _argument_value(node.named_children[0], source, reader)
    if kind in _CSHARP_LITERAL_TYPES:
        # ``"x"u8`` is a ReadOnlySpan<byte>, no string.
        return {} if node_text(node, source).endswith("u8") else {
            "type_": _CSHARP_LITERAL_TYPES[kind]}
    if kind in ("integer_literal", "real_literal"):
        literal = _numeric_literal_type(node, source)
        return {"type_": literal} if literal else {}
    if kind == "prefix_unary_expression" and node.named_children:
        operand = node.named_children[-1]
        operator = node_text(node.children[0], source)
        if operator in ("-", "+") and operand.type in ("integer_literal", "real_literal"):
            literal = _numeric_literal_type(operand, source)
            if literal and not (operator == "-" and literal in ("uint", "ulong")):
                return {"type_": literal}
        return {}
    if kind == "null_literal":
        return {"shape": "null"}
    if kind in ("lambda_expression", "anonymous_method_expression"):
        # How many parameters it declares: ``x => ..`` 1, ``(a, b) => ..``
        # 2; an anonymous method with no list (``delegate { }``) takes any
        # delegate and states none.
        declared = node.child_by_field_name("parameters")
        if declared is None:
            return {"shape": "lambda"}
        arity = 1 if declared.type == "implicit_parameter" else sum(
            1 for c in declared.children if c.type == "parameter")
        return {"shape": "lambda", "arity": arity}
    if kind in _CSHARP_TYPED_EXPRESSIONS:
        written = node.child_by_field_name(_CSHARP_TYPED_EXPRESSIONS[kind])
        typed = _argument_type(node_text(written, source)) if written is not None else None
        return {"type_": typed} if typed else {}
    if kind == "typeof_expression":
        return {"type_": "System.Type"}
    if kind == "this":
        return {"type_": reader.this} if reader.this else {}
    if kind == "invocation_expression":
        function = node.child_by_field_name("function")
        named_of = function is not None and function.type == "identifier" and (
            node_text(function, source) == "nameof")
        return {"type_": "string"} if named_of else {}
    if kind == "identifier":
        return _named_value(node_text(node, source), reader)
    if kind == "member_access_expression":
        owner = node.child_by_field_name("expression")
        name = node.child_by_field_name("name")
        if owner is not None and owner.type == "this" and name is not None and (
            name.type == "identifier"
        ):
            return _named_value(node_text(name, source), reader)
    return {}


def _argument_entries(
    arguments: "tree_sitter.Node", source: bytes, reader: _ArgumentReader,
) -> list[dict[str, Any]]:
    """``meta["arguments"]`` of a call's or a construction's argument list
    (WI-tosut; ADR-0064 step 1): one ``arguments.argument_entry`` per
    ``argument`` node, in order, so its length is ``argument_count``.

    An entry states the argument's LABEL (``f(timeout: 1)``) and at most one
    of: a TYPE in C#'s own name, as the caller's code writes it -- a
    literal's (``"x"`` string, ``1`` int, ``1L`` long, ``2u`` uint, ``1.0``
    double, ``1f`` float, ``1m`` decimal, ``'c'`` char, ``true`` bool, an
    interpolated string, ``nameof(..)`` string, a signed numeric literal),
    the declared type of a parameter, local or field (:func:`_local_declarations`:
    ``var x = new T()`` / a cast / ``as`` typed by what they write, never by
    a call's result), ``new T(..)``, an array creation (``new int[3]`` is
    ``int[]``), a cast, ``e as T``, ``default(T)``, ``out T x``,
    ``typeof(X)`` (``System.Type``, written in full so that no repository
    type named ``Type`` is meant) and ``this`` (the enclosing type, its type
    parameters kept); or a SHAPE -- ``null``, and ``lambda`` for a lambda,
    an anonymous method or a method group (a name the enclosing type
    declares as a method, or a local function in scope, that no variable
    hides); a lambda and an anonymous method with a parameter list also
    state how many parameters they declare (``arity``), which a delegate of
    another count cannot take. A method group states no count: its
    overloads may be declared in another part of a partial type. ``ref`` / ``out`` / ``in`` arguments state their variable's type.

    Everything else states nothing (``{}``): a call's result (C# states no
    ``origin`` here), ``var`` of anything else, ``dynamic``, a tuple, a
    pointer, a target-typed ``new()``, ``new[] { .. }``, an operator, and
    the ``default`` literal, which is no null: it converts to every type,
    a value type included, where ``null`` would be a definite mismatch.
    """
    entries: list[dict[str, Any]] = []
    for argument in arguments.children:
        if argument.type != "argument":
            continue
        label = argument.child_by_field_name("name")
        # Error recovery can invent a zero-width name (``N( : is )``): the
        # source writes no label there, so the entry states none.
        if label is not None and label.start_byte == label.end_byte:
            label = None
        # The value is the argument's last child: after a label's ``:`` and
        # a ``ref`` / ``out`` / ``in``. ``this`` is an anonymous node.
        value = argument.children[-1] if argument.children else None
        stated = _argument_value(value, source, reader) if (
            value is not None and value != label
        ) else {}
        entries.append(argument_entry(
            label=node_text(label, source) if label is not None else None, **stated,
        ))
    return entries


#: The argument list of a call or a construction to its ``meta["arguments"]``.
_ArgumentsOf: TypeAlias = Callable[["tree_sitter.Node"], list[dict[str, Any]]]


def _extract_edges_from_file(
    file_path: Path,
    parser: "tree_sitter.Parser",
    local_symbols: dict[str, Symbol],
    global_symbols: dict[str, Symbol],
    run: AnalysisRun,
    resolver: NameResolver | None = None,
    using_aliases: dict[str, str] | None = None,
    field_type_registry: dict[str, dict[str, str]] | None = None,
    global_ctors: dict[str, list[Symbol]] | None = None,
    ctor_owners: dict[str, Symbol] | None = None,
    type_resolver: NameResolver | None = None,
    file_symbols: list[Symbol] | None = None,
    absorbed: SymbolsAt | None = None,
) -> list[Edge]:
    """Extract call, import, and instantiation edges from a file.

    Uses iterative tree traversal to avoid RecursionError on deeply nested code.

    A variable's type is the type its declaration writes
    (:func:`_local_declarations`, :func:`_declared_type`): a local
    (``Database db = ...``, ``using``, ``foreach``, ``catch``, a pattern,
    ``out Database db``), a parameter, a field; ``var db = new Database()``,
    ``var db = (Database)o`` and ``o as Database``; and ``var db = GetDb()``
    when this file binds the call: the type GetDb's declaration returns.

    A CALL IS BOUND HERE ONLY ON EVIDENCE C# ITSELF USES (ADR-0064): the
    enclosing type's own method in this file (``own_type``), and a method of
    the receiver's known type in this file (``receiver_type``). The file's
    table is keyed by the bare type name (``Box.Get``): the one place a type
    is looked up without its arguments, and only where the file's type of
    that name takes as many type parameters as the receiver's type is
    written with (``type_method``). Anything else
    is emitted unresolved WITH the facts the shared pass reads, and the
    ``inherited_calls`` linker decides from the file's ``using`` table
    (``AnalysisResult.import_scopes``) and the caller's namespaces:

    - a receiver of known type: ``receiver_type_hint``, the type as written,
      its type arguments kept (``Policy<TResult>``; :func:`_written_type`);
    - a receiver that names a type or a namespace path (``Util.Helper()``,
      ``Ns.Util.Helper()``, ``Cache<int>.Create()``) and is no variable or
      member known here: ``qualifier``, the receiver as written;
    - a bare call, ``this.M()``: ``enclosing_class``, unless a local
      function or a local variable of that name is in scope (then it calls
      nothing the graph holds);
    - ``base.M()``: ``enclosing_class`` and ``super_receiver``, always (the
      walk starts at the parent, so the caller's own override is skipped);
    - a receiver none of these says anything about, when it is a call's
      result: ``receiver_origin`` (ADR-0064 step 1), the producing call as a
      stub of it would state it (``call_origin_of``), for an inline call
      (``F().M()``, ``a.B().M()``, a chain to ``DEPTH_CAP`` calls) and a
      ``var`` local whose initializer is a call (``var_origins``, scoped as
      ``var_types``), seen through parentheses and ``!``. Not through
      ``await`` (the producing call's declared type is the task's), a cast,
      ``as``, or a property read (``F().Prop.M()``: the fact has no property
      link).

    Every stub of a call says how many arguments it writes
    (``argument_count``), what each is (``arguments``) and how many type
    arguments it writes (``type_argument_count``). The analyzer's own bind
    takes, of the overloads of the name in its file, the ones that can take
    them (``members``), and binds only when ONE is left (``one``): of
    several, the arguments' types decide, which only the shared pass
    judges, so the stub is handed over with its facts and a tie there stays
    unresolved with its candidates (ADR-0064 ruling 4, INV-jutog); of none,
    the stub is handed over too, so the shared pass can reach an overload an
    ancestor declares (WI-tosut). A call left among overloads that all
    declare one return type still types its result (``tied_return``): a
    chained call's receiver, a ``var`` it initialises.

    Neither the file's short-name table nor a run-wide lookup of the callee's
    name is a reason to bind a call any more: a name looked up among every
    declaration was wrong about half the time when the name had a second
    holder (ADR-0064, the sample). ``new T()`` (R10 to R12) is unchanged.

    Args:
        using_aliases: Local name -> dotted path, the ``new T()`` lookup's path hint.
        field_type_registry: Aggregated class→{field→type} map for chained field resolution.
    """
    # Every declaration of this file, by position (INV-midag): ``local_symbols``
    # keeps ONE symbol per name.
    decl_index = symbols_at(
        file_symbols if file_symbols is not None
        else list({s.id: s for s in local_symbols.values()}.values()))
    # A merged partial half's body is the kept half's (WI-lusof).
    decl_index.update(absorbed or {})
    if resolver is None:  # pragma: no cover - defensive
        resolver = NameResolver(global_symbols)
    if using_aliases is None:  # pragma: no cover - defensive default
        using_aliases = {}
    if global_ctors is None:  # pragma: no cover - defensive default
        global_ctors = {}
    if ctor_owners is None:  # pragma: no cover - defensive default
        ctor_owners = {}
    if type_resolver is None:  # pragma: no cover - defensive default
        type_resolver = NameResolver(_constructed_types(global_symbols.values()))
    try:
        source = file_path.read_bytes()
        tree = parser.parse(source)
    except (OSError, IOError):  # pragma: no cover - IO errors hard to trigger in tests
        return []

    _caller_path = str(file_path)
    edges: list[Edge] = []
    file_id = make_file_id("csharp", str(file_path))
    file_anchor = file_anchor_symbol("csharp", str(file_path), PASS_ID, run.execution_id)
    current_function: Optional[Symbol]
    # Variable types for type inference: var_name -> type as written ("" for
    # a local of no type, which hides an outer one). A local or a parameter
    # closes with the block, statement, member, local function or lambda that
    # binds it (``ScopedVarTypes``, INV-zabud); a field is bound for the file.
    var_types = ScopedVarTypes()
    # Every local name declared so far in the open functions, typed or not
    # (``_local_declarations``): a receiver or a bare callee of that name is
    # a variable, never a type or a member.
    declared_locals = ScopedVarTypes()
    # The type an argument entry states for each variable (``_Declared.
    # argument``; "" for one of no such type), scoped as ``var_types``. Kept
    # apart from it: a call's result types a receiver here (the return type
    # of a call this file binds), never an argument.
    argument_types = ScopedVarTypes()
    # Where each ``var`` local of no type the analyzer knows CAME FROM, when
    # its initializer is a call (``receiver_origin``; ADR-0064 step 1),
    # scoped as ``var_types``. Every local a scope declares hides the name
    # here first, so an outer ``var`` of the name does not answer for it.
    var_origins: ScopedBindings[dict[str, Any]] = ScopedBindings()

    def is_method_group(name: str, at: "tree_sitter.Node") -> bool:
        """``name``, which no variable in scope has, names a method: a local
        function in scope, or a method of the enclosing type."""
        if _local_function_in_scope(at, name, source) is not None:
            return True
        enclosing = _get_enclosing_class(at, source)
        found = local_symbols.get(f"{enclosing}.{name}") if enclosing else None
        return found is not None and found.kind == "method"

    def stated_arguments(arguments: "tree_sitter.Node") -> list[dict[str, Any]]:
        """``meta["arguments"]`` of an argument list (:func:`_argument_entries`)."""
        return _argument_entries(arguments, source, _ArgumentReader(
            variable=lambda name: (
                argument_types.get(name, "") if name in argument_types
                or name in declared_locals else None
            ),
            method=lambda name: is_method_group(name, arguments),
            this=_this_type(arguments, source),
        ))

    def get_callee_name(node: "tree_sitter.Node") -> Optional[str]:
        """The name of the method an invocation calls: the member's name of
        ``x.M()`` and ``x?.M()`` (``M`` of ``x.M<T>()`` too), the identifier
        of ``M()`` and of ``M<T>()``; None for any other callee
        (:func:`_call_parts`)."""
        name = _callee_name_node(node)
        if name is not None and name.type == "generic_name":
            name = find_child_by_type(name, "identifier")
        return node_text(name, source) if name is not None else None

    def bind(
        caller: Symbol, call: "tree_sitter.Node", callee: Symbol,
        mark: str, meta: dict[str, object],
    ) -> None:
        """A resolved call edge, and the type its result gives a variable."""
        edges.append(Edge.create(
            src=caller.id,
            dst=callee.id,
            edge_type="calls",
            line=call.start_point[0] + 1,
            evidence_type="ast_call",
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            meta=meta,
            resolved_by=mark,
        ))
        _track_csharp_return_type(callee, call, source, var_types)

    # How many type parameters each type of this file takes, by its name: a
    # call on a ``Policy<int>`` receiver is bound here only when ``Policy``
    # is a type of this file of one type parameter, and of no other arity.
    local_arities: dict[str, set[int]] = {}
    for declared in decl_index.values():
        arity = (declared.meta or {}).get("type_arity")
        if isinstance(arity, int):
            local_arities.setdefault(declared.name, set()).add(arity)

    # Every declaration of this file by its name, in the order Pass 1 emitted
    # them (the source's): the overloads ``local_symbols`` collapses to the
    # last one registered.
    declared_by_name: dict[str, list[Symbol]] = {}
    for declared in decl_index.values():
        declared_by_name.setdefault(declared.name, []).append(declared)

    def members(key: str, call: "tree_sitter.Node") -> list[Symbol]:
        """The overloads of the member ``key`` (``Type.M``) of this file
        that ``call`` can reach by the number of arguments it writes
        (WI-tosut, ``overload_arity.best_by_arity`` over each overload's
        ``meta["parameters"]``), and of those the ones declaring as many
        type parameters as the call writes type arguments
        (``overload_arity.by_type_arguments``). Empty when none can."""
        chosen = local_symbols.get(key)
        if chosen is None:
            return []
        overloads = declared_by_name.get(key) or [chosen]
        return by_type_arguments(best_by_arity(
            overloads, _argument_count(call),
            caller_id=declared_around(overloads, _caller_path, call.start_point[0] + 1),
        ), _type_argument_count(call))

    def type_members(written: str, callee: str, call: "tree_sitter.Node") -> list[Symbol]:
        """The overloads of the method ``callee`` of this file's type that
        ``written`` names (its table is keyed by the bare name, ``Type.M``),
        when the number of type arguments written is the type's arity here,
        that take the arguments ``call`` writes (:func:`members`)."""
        bare = _strip_type_arguments(written)
        if local_arities.get(bare, {written_arity(written)}) != {written_arity(written)}:
            return []
        return members(f"{bare}.{callee}", call)

    def one(found: list[Symbol]) -> Optional[Symbol]:
        """THE ANALYZER BINDS ONLY ONE (ADR-0064 ruling 4, INV-jutog): of
        several overloads the count and the written type arguments leave,
        the arguments' types decide, which this file does not judge; the
        call is handed to the shared pass with its facts (``arguments``),
        and a tie there stays unresolved with its candidates."""
        return found[0] if len(found) == 1 else None

    def file_targets(call: "tree_sitter.Node") -> list[Symbol]:
        """The declarations of this file a call may reach on C#'s own
        evidence: a bare / ``this.`` call to the enclosing type's method, or
        a call on a receiver of known type to that type's method. (``base.M()``
        never reaches the enclosing type's own ``M``.)"""
        callee = get_callee_name(call)
        receiver = _call_parts(call).receiver
        if callee is None or (receiver is not None and receiver.type == "base"):
            return []
        if receiver is None or receiver.type == "this":
            enclosing = _get_enclosing_class(call, source)
            return members(f"{enclosing}.{callee}", call) if enclosing else []
        owner = receiver_type(receiver)
        return type_members(owner, callee, call) if owner else []

    def tied_return(found: list[Symbol]) -> Optional[Symbol]:
        """Of several overloads a call is left among, one standing for all
        when every one is a method declaring one return type: the call's
        result has that type whichever is meant (as the shared pass types a
        receiver from a tied producing call)."""
        returns = {_declared_return_type(s) if s.kind == "method" else None for s in found}
        return found[0] if len(found) > 1 and len(returns) == 1 and None not in returns else None

    def receiver_type(receiver: "tree_sitter.Node") -> Optional[str]:
        """The receiver's type as the source writes it, when this file knows
        it: a typed variable, parameter or field (``var_types``), ``this._f``,
        ``new T(...)``, or a call this file resolves whose declared return
        type is a type name (``GetDb().Execute()``), the overloads it is
        left among all declaring that one. Seen through parentheses and
        ``!`` (:func:`_transparent`)."""
        receiver = _transparent(receiver)
        if receiver.type == "identifier":
            return var_types.get(node_text(receiver, source)) or None
        if receiver.type == "member_access_expression":
            owner = receiver.child_by_field_name("expression")
            name = receiver.child_by_field_name("name")
            if owner is not None and owner.type == "this" and name is not None:
                return var_types.get(node_text(name, source)) or None
            return None
        if receiver.type == "object_creation_expression":
            created = receiver.child_by_field_name("type")
            return node_text(created, source) if created is not None else None
        if receiver.type == "invocation_expression":
            found = file_targets(receiver)
            called = one(found) or tied_return(found)
            if called is not None and called.kind == "method":
                return _declared_return_type(called)
        return None

    def known_receiver_type(
        receiver: "tree_sitter.Node", enclosing: Optional[str],
    ) -> tuple[Optional[str], bool]:
        """The type of an explicit receiver this file knows, and whether it
        was found through a ``this.`` field chain (R1, else R3)."""
        if receiver.type == "member_access_expression" and field_type_registry:
            chained = _resolve_member_chain(receiver, source, field_type_registry, enclosing)
            if chained is not None:
                return chained, True
        return receiver_type(receiver), False

    def stated_qualifier(receiver: "tree_sitter.Node", enclosing: Optional[str]) -> Optional[str]:
        """A receiver that can name a type or a namespace path, as written,
        when it is no variable and no member of the enclosing type known
        here: the ``qualifier`` a stub states (``Util.Helper()``)."""
        qualifier = _dotted_receiver(receiver, source)
        if qualifier is not None:
            head = qualifier.split(".", 1)[0]
            if (
                head in var_types or head in declared_locals
                or f"{enclosing}.{head}" in local_symbols
            ):
                return None
        return qualifier

    def call_origin_of(call: "tree_sitter.Node", budget: int) -> Optional[dict[str, Any]]:
        """The ``receiver_origin`` of a value that is the result of the
        invocation ``call``: the call stated as its own stub states it (its
        callee, ``argument_count``, and of ``qualifier`` /
        ``receiver_type_hint`` / ``enclosing_class`` / ``super_receiver`` /
        ``call_construct`` what that stub would carry), and, when its own
        receiver is untyped and itself a call's result, that receiver's
        origin, at most ``budget`` calls deep in all.

        A bare or ``this.`` call states its enclosing type even where the
        analyzer binds it to the type's own method: that is what the call
        is. None (no origin at all) where a stub of ``call`` would state
        nothing the shared pass can answer from: a call this file binds by
        lexical scope (a local function) or one a local of that name hides,
        a call in no type, a receiver nothing types or names that is not a
        call's result (a property read, an indexer, a cast, ``await``), a
        callee that is no name (a delegate's ``f()()``), a chain past the
        cap: a chain cut short would read its last link as a call with no
        receiver and type the wrong call."""
        if budget <= 0:
            return None
        callee = get_callee_name(call)
        if callee is None:
            return None
        receiver, _, conditional = _call_parts(call)
        count = _argument_count(call)
        enclosing = _get_enclosing_class(call, source)
        if receiver is None or receiver.type in ("this", "base"):
            if receiver is None and (
                callee in declared_locals
                or _local_function_in_scope(call, callee, source) is not None
            ):
                return None
            if not enclosing:
                return None
            return call_origin(
                callee, argument_count=count, enclosing_class=enclosing,
                super_receiver=receiver is not None and receiver.type == "base",
            )
        known, _ = known_receiver_type(receiver, enclosing)
        if known is not None:
            return call_origin(
                callee, argument_count=count, receiver_type_hint=_written_type(known),
                call_construct="method",
            )
        qualifier = None if conditional else stated_qualifier(receiver, enclosing)
        if qualifier is not None:
            return call_origin(
                callee, argument_count=count, qualifier=qualifier, call_construct="method",
            )
        inner = origin_of(receiver, budget - 1)
        if inner is None:
            return None
        return call_origin(callee, argument_count=count, call_construct="method", receiver=inner)

    def origin_of(receiver: "tree_sitter.Node", budget: int) -> Optional[dict[str, Any]]:
        """Where an untyped receiver came from (:func:`call_origin_of`), seen
        through parentheses and ``!``: an inline call, or a ``var`` local
        bound to one (``var_origins``). None for anything else."""
        receiver = _transparent(receiver)
        if receiver.type == "invocation_expression":
            return call_origin_of(receiver, budget)
        if receiver.type == "identifier":
            return var_origins.get(node_text(receiver, source))
        return None

    def bind_var_origin(declarator: "tree_sitter.Node", name: str) -> None:
        """``var name = F(..)`` in a scope: where the local's value came
        from, when the declaration writes no type and the value (seen
        through parentheses and ``!``) is a call. A tuple deconstruction
        (``var (a, b) = F()``) binds no single value."""
        named = declarator.child_by_field_name("name")
        declaration = declarator.parent
        written = declaration.child_by_field_name("type") if declaration is not None else None
        value = _initializer_value(declarator)
        if (
            named is None or node_text(named, source) != name
            or written is None or written.type != "implicit_type" or value is None
        ):
            return
        value = _transparent(value)
        if value.type == "invocation_expression":
            origin = call_origin_of(value, DEPTH_CAP)
            if origin is not None:
                var_origins[name] = origin

    for node in iter_tree(tree.root_node):
        var_types.close_scopes_before(node)
        declared_locals.close_scopes_before(node)
        argument_types.close_scopes_before(node)
        var_origins.close_scopes_before(node)
        if node.type in _CSHARP_VARIABLE_SCOPE_NODES:
            var_types.open_scope(node)
            declared_locals.open_scope(node)
            argument_types.open_scope(node)
            var_origins.open_scope(node)
        # A declaration: its type by THE RULE (``_declared_type``). A local or
        # a parameter, typed or not, hides an outer variable of its name (a
        # field's type does not reach a local that shadows it). Outside every
        # scope only a field (or a top-level statement's local) is bound, for
        # the file; a delegate's or a record's parameter list declares nothing
        # a body reads here.
        in_scope = declared_locals.scope_end is not None
        for local_name, local_type, argument_type in _local_declarations(node, source):
            if in_scope:
                declared_locals[local_name] = ""
                var_types[local_name] = local_type or ""
                argument_types[local_name] = argument_type or ""
                var_origins.hide(local_name)
                if local_type is None and node.type == "variable_declarator":
                    bind_var_origin(node, local_name)
            elif node.type == "variable_declarator":
                if local_type:
                    var_types[local_name] = local_type
                if argument_type:
                    argument_types[local_name] = argument_type
        # Using directive
        if node.type == "using_directive":
            # Get the namespace being imported
            name_node = find_child_by_type(node, "identifier")
            if not name_node:
                name_node = find_child_by_type(node, "qualified_name")
            if name_node:
                import_path = node_text(name_node, source)
                edges.append(Edge.create(
                    src=file_id,
                    dst=f"csharp:{import_path}:0-0:namespace:namespace",
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    evidence_type="using_directive",
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                ))

        # Invocation expression (method call)
        elif node.type == "invocation_expression":
            # INV-bamij: a call in no method is anchored on its type, else file.
            current_function = (
                _enclosing_member(node, decl_index)
                or enclosing_declared_symbol(node, decl_index, _CSHARP_TYPE_BODY_NODES)
                or file_anchor
            )
            callee_name = get_callee_name(node)
            if callee_name is None:
                continue
            line = node.start_point[0] + 1
            argument_count = _argument_count(node)
            listed = node.child_by_field_name("arguments")
            arguments = stated_arguments(listed) if listed is not None else None
            type_arguments = _type_argument_count(node)
            enclosing_cls = _get_enclosing_class(node, source)
            receiver, _, conditional = _call_parts(node)

            # ``base.M()`` calls the BASE type's M, never the enclosing type's
            # own (the override it is usually written in): the linker walks
            # the enclosing type's ancestors, starting at its parent
            # (``super_receiver``), whether or not the own type declares M.
            if receiver is not None and receiver.type == "base":
                edges.append(make_unresolved_edge(
                    "csharp", current_function.id, callee_name, line,
                    PASS_ID, run.execution_id,
                    enclosing_class=enclosing_cls, super_receiver=True,
                    argument_count=argument_count,
                    arguments=arguments,
                    type_argument_count=type_arguments,
                ))
                continue

            # A bare call, ``this.M()``: the enclosing type's own method in
            # this file; else the linker walks the type's ancestors from the
            # caller's own type (ADR-0029). A local function or a local
            # variable of that name hides every member: the call reaches
            # nothing the graph holds.
            if receiver is None or receiver.type == "this":
                # A local function in scope is the callee, by lexical scope
                # (WI-lusof: it has a symbol now).
                local_function = (
                    _local_function_in_scope(node, callee_name, source)
                    if receiver is None else None
                )
                local_target = (
                    symbol_declared_by(local_function, decl_index)
                    if local_function is not None else None
                )
                if local_target is not None:
                    bind(current_function, node, local_target, resolved_by.LEXICAL_SCOPE,
                         {"call_construct": "function"})
                    continue
                hidden = receiver is None and (
                    callee_name in declared_locals or local_function is not None
                )
                found = (
                    members(f"{enclosing_cls}.{callee_name}", node)
                    if enclosing_cls and not hidden else []
                )
                own = one(found)
                if own is None and tied_return(found) is not None:
                    _track_csharp_return_type(found[0], node, source, var_types)
                if own is not None:
                    bind(current_function, node, own, resolved_by.OWN_TYPE,
                         {"call_construct": "method"})
                else:
                    edges.append(make_unresolved_edge(
                        "csharp", current_function.id, callee_name, line,
                        PASS_ID, run.execution_id,
                        enclosing_class=None if hidden else enclosing_cls,
                        argument_count=argument_count,
                        arguments=arguments,
                        type_argument_count=type_arguments,
                    ))
                continue

            # An explicit receiver. The module slot keeps its old spelling: a
            # receiver identifier (``this._f``'s field) when it names a type.
            receiver_name: Optional[str] = None
            if receiver.type == "identifier":
                receiver_name = node_text(receiver, source)
            elif receiver.type == "member_access_expression":
                owner = receiver.child_by_field_name("expression")
                field_name = receiver.child_by_field_name("name")
                if owner is not None and owner.type == "this" and field_name is not None:
                    receiver_name = node_text(field_name, source)
            # ``x?.M()``: ``x`` is a value (C# refuses ``T?.M()`` for a type
            # ``T``), so it names no type: no module slot, no qualifier.
            unresolved_module = "external" if conditional else _csharp_unresolved_module(
                receiver_name, var_types, local_symbols, enclosing_cls,
            )

            # The receiver's type: a field chain from ``this`` (R1), else what
            # this file knows of the receiver (R3).
            meta: dict[str, object] = {"call_construct": "method"}
            known_type, via_chain = known_receiver_type(receiver, enclosing_cls)
            if via_chain:
                meta["receiver"] = "field_chain"
            else:
                meta["resolution_quality"] = "type_inferred"
            if known_type is not None:
                found = type_members(known_type, callee_name, node)
                target = one(found)
                if target is None and tied_return(found) is not None:
                    _track_csharp_return_type(found[0], node, source, var_types)
                if target is not None:
                    bind(current_function, node, target, resolved_by.RECEIVER_TYPE, meta)
                else:
                    edges.append(make_unresolved_edge(
                        "csharp", current_function.id, callee_name, line,
                        PASS_ID, run.execution_id,
                        module_hint=unresolved_module,
                        receiver_type_hint=_written_type(known_type),
                        call_construct="method",
                        argument_count=argument_count,
                        arguments=arguments,
                        type_argument_count=type_arguments,
                    ))
                continue

            # No type known. A receiver that can name a type or a namespace
            # path is handed over as written; the linker binds it only if a
            # type of that name is visible from the caller. A name this file
            # knows as a variable, or as a member of the enclosing type, is
            # not a type: the call stays unresolved with no owner.
            # A receiver that is a call's result, or a ``var`` local bound to
            # one, says where it came from (``receiver_origin``), for the
            # shared pass to resolve that call and read its return type.
            qualifier = None if conditional else stated_qualifier(receiver, enclosing_cls)
            edges.append(make_unresolved_edge(
                "csharp", current_function.id, callee_name, line,
                PASS_ID, run.execution_id,
                module_hint=unresolved_module,
                call_construct="method",
                qualifier=qualifier,
                argument_count=argument_count,
                arguments=arguments,
                type_argument_count=type_arguments,
                receiver_origin=(
                    origin_of(receiver, DEPTH_CAP) if qualifier is None else None
                ),
            ))

        # Object creation expression (new ClassName())
        elif node.type == "object_creation_expression":
            current_function = _enclosing_member(node, decl_index)
            type_node = find_child_by_type(node, "identifier")
            type_name = node_text(type_node, source) if type_node else None
            # ``new Box<int>()`` names ``Box``; ``new System.Text.StringBuilder()``
            # names a type through its namespace, which no table of this file
            # is keyed by: it is reported as written and the linkers bind it.
            written_type = type_name or _constructed_type_as_written(node, source)
            if type_name is None and written_type is not None and "." not in written_type:
                type_name = written_type
            if current_function is not None and written_type and not type_name:
                edges.append(_construction_stub(
                    current_function, written_type, node, run, stated_arguments,
                ))

            if current_function is not None and type_name:
                # A construction has ONE ``instantiates`` edge, to the type
                # it constructs; the constructor it runs, where exactly one
                # is found, is a ``calls`` edge from the same caller at the
                # same line marked ``call_construct="constructor"``
                # (``_construction_edge`` draws the type's), so a reverse slice from a
                # constructor ("who constructs this?") arrives through that
                # call, and one from the type through ``instantiates``. The
                # constructor is the ``Type.Type`` symbol (same-file map
                # first, then the global registry for cross-file); C# forbids
                # a non-ctor member named the same as its enclosing type
                # (CS0542), so this key only ever resolves to a constructor,
                # and the type is the one that declares it
                # (``_constructor_owners``). A type that declares no explicit
                # constructor gets the type edge alone (the implicit default
                # ctor has no node).
                # WI-mivav: global_symbols/local_symbols are keyed by name and
                # last-write-wins, so overloaded constructors collapse to one
                # anchor. When several ctors share this key, the ones that
                # take this `new X(...)`'s arguments with the least help
                # (``overload_arity.best_by_arity`` over each one's
                # ``meta["parameters"]``, a default and ``params`` counted;
                # WI-tosut): ONE is the constructor; SEVERAL are a tie the
                # arguments' types decide, which this file does not judge,
                # so the construction is handed to the shared pass as a stub
                # of the type with its arguments and the tied constructors as
                # its candidates (ADR-0064 ruling 4), which the pass binds to
                # the type; NONE falls back to the collapsed pick.
                # WI-hovul: with no constructor found, the type is looked up
                # by name among the kinds a ``new`` constructs, of the type
                # arity written (``_builds``): a property, field or method of
                # the name (Polly's ``PolicyBuilder.ExceptionPredicates``
                # beside the class ``ExceptionPredicates``) is no target, nor
                # is ``Builder<T>`` for ``new Builder()``.
                ctor_key = f"{type_name}.{type_name}"
                ctor = local_symbols.get(ctor_key) or global_symbols.get(ctor_key)
                overloads = global_ctors.get(ctor_key)
                # The constructors of the type of the arity written
                # (``new Policy<int>()`` builds ``Policy<TResult>``, never
                # ``Policy``): one left is the constructor; none left means
                # the type of that arity declares none (Polly's
                # ``new ResiliencePipelineBuilder()`` beside
                # ``ResiliencePipelineBuilder<TResult>``, whose constructor is
                # the only one of the name), and the type is looked up below.
                arity = _constructed_arity(node)
                of_arity = [c for c in overloads or ()
                            if _type_arity_of(ctor_owners.get(c.id), arity) == arity]
                of_the_arity_alone = False
                if overloads and not of_arity and any(
                    _builds(t, arity) for t in type_resolver.holders(type_name)
                ):
                    ctor, overloads = None, None
                elif of_arity and overloads and len(of_arity) < len(overloads):
                    overloads = of_arity
                    if len(of_arity) == 1:
                        ctor, of_the_arity_alone = of_arity[0], True
                # The file's table first, else the run-wide one (last writer);
                # a constructor taken from the run's list for its arity is
                # the run-wide name's, whichever file declares it.
                _by = (
                    resolved_by.SAME_FILE
                    if ctor_key in local_symbols and not of_the_arity_alone
                    else resolved_by.NAME
                )
                tied: list[Symbol] = []
                if overloads and len(overloads) > 1:
                    arg_list = find_child_by_type(node, "argument_list")
                    arg_count = (
                        sum(1 for c in arg_list.children if c.type == "argument")
                        if arg_list is not None else 0
                    )
                    matches = best_by_arity(overloads, arg_count)
                    if len(matches) == 1:
                        ctor = matches[0]
                        # By arity among every same-keyed ctor of the run.
                        _by = resolved_by.NAME
                    elif matches:
                        tied = matches
                    elif ctor is None:  # pragma: no cover - global_symbols has the key
                        ctor = overloads[0]
                in_file_type = local_symbols.get(type_name)
                if tied:
                    edges.append(_construction_stub(
                        current_function, type_name, node, run, stated_arguments,
                        candidates=[c.id for c in tied],
                    ))
                elif ctor is not None:
                    declaring_type = ctor_owners.get(ctor.id)
                    if declaring_type is not None:
                        edges.append(_construction_edge(
                            current_function, declaring_type, node, run, _by,
                        ))
                    else:  # pragma: no cover - every constructor is in its type
                        edges.append(_construction_stub(
                            current_function, type_name, node, run, stated_arguments,
                        ))
                    edges.append(Edge.create(
                        src=current_function.id,
                        dst=ctor.id,
                        edge_type="calls",
                        line=node.start_point[0] + 1,
                        evidence_type="ast_call",
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        meta={"call_construct": "constructor"},
                        resolved_by=_by,
                    ))
                elif in_file_type is not None and _builds(in_file_type, arity):
                    edges.append(_construction_edge(
                        current_function, in_file_type, node, run, resolved_by.SAME_FILE,
                    ))
                else:
                    # Use import path for disambiguation
                    import_hint = using_aliases.get(type_name)
                    lookup_result = type_resolver.lookup(
                        type_name, path_hint=import_hint, caller_path=_caller_path,
                        admit=partial(_builds, written_arity=arity),
                    )
                    if lookup_result.found and lookup_result.symbol is not None:
                        edges.append(_construction_edge(
                            current_function, lookup_result.symbol, node, run,
                            lookup_result.resolved_by, lookup_result.confidence,
                        ))
                    else:
                        # No type of the run has the name: a library's
                        # (``new List<int>()``). Still a construction.
                        edges.append(_construction_stub(
                            current_function, type_name, node, run, stated_arguments,
                        ))

        # Method group references: bare identifier in argument or assignment
        # that resolves to a function/method symbol.
        # Pattern 1: argument containing only an identifier — items.ForEach(Process)
        elif node.type == "argument":
            id_node = find_child_by_type(node, "identifier")
            if id_node and len(node.named_children) == 1:
                ref_name = node_text(id_node, source)
                target = local_symbols.get(ref_name)
                if target is None and resolver is not None:
                    lookup = resolver.lookup(ref_name, caller_path=_caller_path)
                    if lookup.found and lookup.symbol is not None:
                        target = lookup.symbol
                if target is not None and target.kind in ("function", "method"):
                    current_function = _enclosing_member(node, decl_index)
                    if current_function is not None and target.id != current_function.id:
                        edges.append(Edge.create(
                            src=current_function.id,
                            dst=target.id,
                            edge_type="references",
                            line=node.start_point[0] + 1,
                            evidence_type="ast_call",
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            meta={"ref_construct": "method_group"},
                        ))

        # Pattern 2: variable_declarator with RHS identifier — Action handler = Handle
        elif node.type == "variable_declarator":
            children = node.children
            eq_idx = next(
                (i for i, c in enumerate(children) if c.type == "="), -1,
            )
            if eq_idx >= 0 and eq_idx + 1 < len(children):
                rhs = children[eq_idx + 1]
                if rhs.type == "identifier":
                    ref_name = node_text(rhs, source)
                    target = local_symbols.get(ref_name)
                    if target is None and resolver is not None:
                        lookup = resolver.lookup(ref_name, caller_path=_caller_path)
                        if lookup.found and lookup.symbol is not None:
                            target = lookup.symbol
                    if target is not None and target.kind in ("function", "method"):
                        current_function = _enclosing_member(node, decl_index)
                        if (
                            current_function is not None
                            and target.id != current_function.id
                        ):
                            edges.append(Edge.create(
                                src=current_function.id,
                                dst=target.id,
                                edge_type="references",
                                line=node.start_point[0] + 1,
                                evidence_type="ast_call",
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                meta={"ref_construct": "method_group"},
                            ))

    return edges


# Standard .NET/C# attributes that carry no architectural information.
# Suppressed from unresolved decorated_by edges to avoid dangling edges (WI-divob).
_STANDARD_CSHARP_ATTRIBUTES = frozenset({
    # System
    "Obsolete", "Serializable", "NonSerialized", "Flags",
    "CLSCompliant", "ThreadStatic", "MTAThread", "STAThread",
    # System.Diagnostics
    "Conditional", "DebuggerDisplay", "DebuggerStepThrough",
    "DebuggerHidden", "DebuggerBrowsable",
    # System.Runtime
    "MethodImpl", "DllImport", "StructLayout", "MarshalAs",
    # System.ComponentModel
    "Description", "Category", "Browsable", "EditorBrowsable",
    "DefaultValue",
    # Testing
    "Test", "TestFixture", "SetUp", "TearDown", "TestCase",
    "Fact", "Theory", "InlineData", "ClassData",
    # Code analysis
    "SuppressMessage", "ExcludeFromCodeCoverage",
    # Compiler
    "CallerMemberName", "CallerFilePath", "CallerLineNumber",
    "CompilerGenerated",
})


def _extract_attribute_edges(
    symbols: list[Symbol],
    global_symbols: dict[str, Symbol],
    run: AnalysisRun,
) -> list[Edge]:
    """Extract decorated_by edges from C# attribute metadata.

    For each symbol (class, interface, method) with annotations metadata,
    creates decorated_by edges to attribute types that exist in the
    analyzed codebase. This enables visibility of attribute patterns
    like ASP.NET Core's [ApiController], [HttpGet], [Service], etc.

    Args:
        symbols: All extracted symbols
        global_symbols: Map of name -> Symbol for attribute lookup
        run: Current analysis run for provenance

    Returns:
        List of decorated_by edges for attribute relationships
    """
    edges: list[Edge] = []

    for sym in symbols:
        if sym.meta is None:
            continue

        # C# uses "annotations" instead of "decorators" for historical reasons
        annotations = sym.meta.get("annotations")
        if not annotations or not isinstance(annotations, list):
            continue

        for annotation in annotations:
            if not isinstance(annotation, dict):  # pragma: no cover
                continue

            attr_name = annotation.get("name")
            if not attr_name or not isinstance(attr_name, str):  # pragma: no cover
                continue

            # Try to resolve the attribute to a symbol
            # C# attributes may be referenced with or without "Attribute" suffix
            attr_sym = global_symbols.get(attr_name)
            if not attr_sym:
                attr_sym = global_symbols.get(f"{attr_name}Attribute")

            line = sym.span.start_line if sym.span else 0

            if attr_sym:
                edge = Edge.create(
                    src=sym.id,
                    dst=attr_sym.id,
                    edge_type="decorated_by",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_attribute",
                )
                edges.append(edge)
            elif attr_name not in _STANDARD_CSHARP_ATTRIBUTES:
                # Only emit unresolved edges for non-standard attributes
                # (likely framework attributes like [ApiController]).
                # Standard attributes ([Obsolete], [Test], etc.) carry no
                # architectural information and would create dangling edges.
                dst_id = f"csharp:unresolved:0-0:{attr_name}:unresolved"
                edge = Edge.create(
                    src=sym.id,
                    dst=dst_id,
                    edge_type="decorated_by",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_attribute",
                    is_resolved=False,
                )
                edges.append(edge)

    return edges


class CSharpAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based C# analyzer.

    Uses tree-sitter-c-sharp to parse C# files and extract classes, interfaces,
    structs, enums, methods, constructors, properties, call edges, import edges,
    instantiation edges, and attribute (decorated_by) edges.

    Overrides ``analyze`` for two reasons:
    1. ``_extract_symbols_from_file`` does its own file reading/parsing
    2. ``_extract_attribute_edges`` post-processing requires all symbols+global_symbols
    """

    lang = "csharp"
    file_patterns: ClassVar[list[str]] = ["*.cs"]
    #: ``analyze`` shares both passes' files among forked workers.
    own_loop_in_workers = True
    grammar_module = "tree_sitter_c_sharp"

    def register_symbol(
        self,
        symbol: Symbol,
        global_symbols: dict,
    ) -> None:
        """Register symbol by qualified name only.

        The ``NameResolver`` suffix index handles short-name lookups.
        """
        global_symbols[symbol.name] = symbol

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run C# analysis with attribute edge post-processing.

        The C# analyzer uses ``_extract_symbols_from_file`` which reads files
        internally, and adds an ``_extract_attribute_edges`` post-processing step.
        """
        import time as _time
        import warnings as _warnings

        start_time = _time.time()
        run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

        if not self._check_grammar_available():
            _warnings.warn(
                f"{self.lang} analysis skipped: grammar not available. "
                f"Install the required tree-sitter grammar package.",
                UserWarning,
                stacklevel=2,
            )
            run.duration_ms = int((_time.time() - start_time) * 1000)
            return AnalysisResult(
                run=run,
                skipped=True,
                skip_reason=f"{self.lang} tree-sitter grammar not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        parser = self._create_parser()

        # Pass 1: Extract all symbols
        file_analyses: dict[Path, FileAnalysis] = {}
        # What each file's ``using`` directives say; its table (ADR-0064,
        # piece b) is handed over once its project's usings are added.
        file_usings: dict[Path, _CSharpUsings] = {}
        # Where each merged partial half was declared (WI-lusof).
        file_absorbed: dict[Path, SymbolsAt] = {}
        files_skipped = 0

        def symbols_of(
            cs_file: Path,
        ) -> tuple[FileAnalysis, Optional[_CSharpUsings], SymbolsAt]:
            # Compute the repo-relative path here (where repo_root is in scope)
            # and thread it down (WI-bokab, v7). ``cs_file`` from
            # find_csharp_files(repo_root) is ABSOLUTE; folding it would make
            # stable_ids location-dependent (the absolute-path regression trap).
            rel_path = str(cs_file.relative_to(repo_root))
            # A file whose reading raises is skipped as an unreadable one is:
            # the guard records it, and it gets no usings table.
            analysis: FileAnalysis = FileAnalysis()
            usings: Optional[_CSharpUsings] = None
            absorbed: SymbolsAt = {}
            with skipping_failed_file(run, rel_path, "symbols"):
                analysis, usings, absorbed = _extract_symbols_from_file(cs_file, parser, run, rel_path)
            if usings is not None:
                # WI-lutob: this override bypasses the base analyze()'s loop,
                # so it runs that loop's shape step itself. Pass 2 parses the
                # file again, so the nodes go once the shapes are stamped.
                stamp_shape_ids(analysis)
                analysis.release_tree_nodes()
            return analysis, usings, absorbed

        # Each file's Pass 1 reads only the file, so forked workers may share
        # the files out (``files_in_workers``); they are taken in file order.
        cs_files = list(find_csharp_files(repo_root))
        symbol_outcomes = (
            files_in_workers(cs_files, symbols_of, run) if max_files is None else None
        )
        for index, cs_file in enumerate(cs_files):
            if max_files is not None and len(file_analyses) >= max_files:
                break  # pragma: no cover
            analysis, usings, absorbed = file_outcome(
                symbol_outcomes, index, cs_file, symbols_of, run,
            )
            if usings is not None:
                file_usings[cs_file] = usings
            file_absorbed[cs_file] = absorbed
            # Only an unreadable file (no usings table) is skipped. A parsed
            # file that declares nothing, a top-level-statements Program.cs,
            # still reaches the edge pass, which anchors its calls on the
            # file (INV-zopiz).
            if usings is None:
                files_skipped += 1
            else:
                file_analyses[cs_file] = analysis

        # The usings in scope in each file, by the path ``Symbol.path``
        # spells; every file read gets a table, an empty one too: its presence
        # says this analyzer hands its calls over.
        _csharp_project_usings(repo_root, file_usings, run)
        import_scopes = {str(f): u.scope for f, u in file_usings.items()}

        # Build global symbol registry
        global_symbols: dict[str, Symbol] = {}
        # WI-mivav: multi-value ctor registry (global_symbols collapses
        # overloads); keyed by the `Type.Type` name so the object-creation site
        # can pick the arity-matching overload.
        global_ctors: dict[str, list[Symbol]] = {}
        ctor_owners: dict[str, Symbol] = {}
        for analysis in file_analyses.values():
            for symbol in analysis.symbols:
                self.register_symbol(symbol, global_symbols)
                if symbol.kind == "constructor":
                    global_ctors.setdefault(symbol.name, []).append(symbol)
            ctor_owners.update(_constructor_owners(analysis.symbols))
        # The run's types a ``new`` can build, every holder of a name kept
        # (``Builder`` beside ``Builder<T>``), for the type lookup.
        type_resolver = NameResolver(_constructed_types(
            s for analysis in file_analyses.values() for s in analysis.symbols
        ))

        # Aggregate field type registry for chained this.field.field.Method()
        field_type_registry: dict[str, dict[str, str]] = {}
        for analysis in file_analyses.values():
            for class_name, fields in analysis.class_field_types.items():
                if class_name not in field_type_registry:
                    field_type_registry[class_name] = {}
                for fname, ftype in fields.items():
                    field_type_registry[class_name].setdefault(fname, ftype)

        # Pass 2: Extract edges
        resolver = NameResolver(global_symbols)
        all_symbols: list[Symbol] = []
        all_edges: list[Edge] = []

        def edges_of(item: tuple[Path, FileAnalysis]) -> Optional[list[Edge]]:
            cs_file, analysis = item
            found: Optional[list[Edge]] = None
            # A file whose edges raise keeps its symbols and adds no edge.
            with skipping_failed_file(run, str(cs_file.relative_to(repo_root)), "edges"):
                edges = _extract_edges_from_file(
                    cs_file, parser, analysis.symbol_by_name, global_symbols, run, resolver,
                    using_aliases=analysis.import_aliases,
                    field_type_registry=field_type_registry,
                    global_ctors=global_ctors,
                    ctor_owners=ctor_owners,
                    type_resolver=type_resolver,
                    file_symbols=analysis.symbols,
                    absorbed=file_absorbed[cs_file],
                )
                # ADR-0015 Tier 1: annotate edges with dataflow access modes
                try:
                    _cs_source = cs_file.read_bytes()
                    _cs_tree = parser.parse(_cs_source)
                    _cs_df = _get_dataflow_config("csharp")
                    if _cs_df is not None:
                        edges = _annotate_dataflow(edges, _cs_tree, _cs_source, _cs_df)
                except (OSError, IOError):  # pragma: no cover
                    pass
                found = edges
            return found

        # Each file's Pass 2 returns its edges, so forked workers may share the
        # files out; they are added in file order.
        edge_items = list(file_analyses.items())
        edge_outcomes = files_in_workers(edge_items, edges_of, run)
        for index, item in enumerate(edge_items):
            all_symbols.extend(item[1].symbols)
            found = file_outcome(edge_outcomes, index, item, edges_of, run)
            if found is not None:
                all_edges.extend(found)

        # Extract attribute edges (INV-012: annotations metadata -> decorated_by edges)
        attribute_edges = _extract_attribute_edges(all_symbols, global_symbols, run)
        all_edges.extend(attribute_edges)

        run.files_analyzed = len(file_analyses)
        run.files_skipped = files_skipped
        run.duration_ms = int((_time.time() - start_time) * 1000)

        # A file read with nothing declared or called is a stated silence,
        # not ``unreported`` (WI-lisan; reachable since INV-zopiz).
        claim_declaration_silence(run, all_symbols, all_symbols, all_edges)
        return AnalysisResult(
            symbols=all_symbols,
            edges=all_edges,
            run=run,
            import_scopes=import_scopes,
        )


_analyzer = CSharpAnalyzer()


def is_csharp_tree_sitter_available() -> bool:
    """Check if tree-sitter with C# grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("csharp")
def analyze_csharp(repo_root: Path) -> AnalysisResult:
    """Analyze all C# files in a repository.

    Returns a AnalysisResult with symbols, edges, and provenance.
    If tree-sitter-c-sharp is not available, returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
