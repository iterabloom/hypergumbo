# SPDX-License-Identifier: AGPL-3.0-or-later
"""Groovy analysis pass using tree-sitter-groovy.

This analyzer uses tree-sitter to parse Groovy files and extract:
- Class declarations
- Interface declarations
- Enum declarations
- Record declarations (Groovy 4, ``kind="record"``, scheme v21, WI-fanup):
  each component a ``field``, each method ``R.m`` hashing the record in its
  scope (before: no record symbol, its methods bare ``rm``, two records'
  ``rm`` tied)
- Method declarations (inside classes and enums; an enum's are named
  ``Color.label``, WI-nomah)
- Top-level function definitions (def keyword)
- Constructors (``kind="constructor"``, ``A.A`` as in Java, the signature
  hashed as a method's is) and fields (``kind="field"``, one per declarator,
  ``A.name``; a Groovy property, declared with no access modifier, is a
  field too, as Kotlin's and Scala's are), WI-fanup. Before, neither was a
  symbol: a constructor's calls had the class for caller.
- Local closures (``def h = { -> 1 }`` in a method, a constructor, a
  closure or a script's top level; WI-rivin): a ``function`` symbol named
  by the variable (``_emit_groovy_local_closure``), its typed stable id
  hashing its name and ``_groovy_local_scope`` (the enclosing types,
  callables by name and signature, and closure-binding locals), so an
  ``h`` in each of two overloads does not tie. A field's closure is the
  field's.
- The signature of a method or function (``_extract_groovy_signature``)
  writes each parameter as ``Type name``, the type as its source text
  whatever node kind spells it (a primitive, a qualified ``java.util.List``,
  a generic, an array, with dimensions written after the name), a varargs
  parameter as ``Type... name``, and the return type. This text is hashed
  into the typed stable_id (``normalize_groovy_signature``: the types-first
  rule, a varargs parameter hashed as its array type). Before, a primitive
  or qualified parameter type was dropped and the parameter NAME hashed in
  its place, such a return type was dropped, and a varargs parameter was
  dropped whole. Untyped parameters (``def f(x)``) do not parse in
  tree-sitter-groovy 0.1.2; since scheme v21 (WI-fanup) a list holding a
  parse error is read from its text (``_groovy_written_parameters``), an
  untyped parameter written ``def x``. Before, ``def f(x)`` wrote ``()`` and
  ``f(a, b)`` hashed ``a`` as a type.
- Identity over the FULL type chain (``_groovy_scope``; INV-fabih): methods
  hashed their emitted nearest-owner name (``Inner.go``) and types the
  backstop's bare-name table key, so two nested ``class Inner`` tied;
  classes, traits, interfaces and enums now mint
  ``overload_arity.scoped_table_stable_id``, and a record
  ``overload_arity.scoped_stable_id`` (``record`` is no table kind)
- Inheritance metadata for the inheritance linker: a class's
  ``base_classes`` (extends and implements, generics stripped) and
  ``base_class_imports`` (the single-type import each bare base came
  through), and a package-qualified ``qualified_name`` on every type
- Annotations as ``meta.decorators`` on classes and methods
- Function call relationships
- Import statements

Traits (stable-id scheme v21, WI-fanup): tree-sitter-groovy 0.1.2 has no
trait rule and parses ``trait X {`` as the call ``trait X`` and a closure,
losing the trait and its members. The analyzer parses each file with every
``trait`` keyword spelled ``class`` (``parse_source``, five bytes for five)
and emits such a class as ``kind="trait"``: its members, its nested types and
the types after it are read as declared. This moved ids (members of a trait
now hash the trait in their scope chain; methods the grammar's recovery had
put under the class before the trait are the trait's).

The same grammar ends an enum's body after its constants unless a ``;``
follows them (``RED, GREEN;``): without it the enum closes early and its
methods parse as top-level ``function_definition`` nodes, which are emitted
as ``function`` symbols whose declared name is the script class's (the enum
is not in hand). With the ``;`` they are the enum's ``method``s. The grammar
loses a class in other places too, on constructs not traced one by one (on
gradle's ``TestNGClassIntegrationTest.groovy`` the class from its annotation
to its first string-named Spock method is one ``ERROR`` node): the methods
it then finds at the top of the file are emitted as functions or class-less
methods, and the calls outside them have the file for caller. A Spock
feature method named by a string (``def "it works"() {..}``) parses as a
constructor with an error in its name and gets no symbol: its calls have the
class for caller.

It also handles Gradle build files (.gradle) which use Groovy DSL.

If tree-sitter with Groovy support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses the TreeSitterAnalyzer base class for two-pass orchestration:
1. extract_symbols_from_file: extracts classes, traits, interfaces, enums,
   records, methods, constructors, fields, functions and local closures.
   Every symbol carries its declared name in ``qualified_name``:
   ``package.Outer.Inner`` for a type, ``package.Outer.Inner.m`` for a
   method, and for a method or ``def`` function outside every type the class
   its script compiles to, named after the file (``package.Build.f``,
   ``_groovy_script_class``). ``Symbol.name`` is unchanged (``Inner.m``,
   ``f``): it is written into ``id`` (and, for a function, hashed into the
   stable id), and ``qualified_name`` is in neither (ADR-0064,
   batch 5d, "no id moves"). Methods and functions carry
   ``meta["parameters"]`` (``_groovy_parameters``) when the grammar parsed
   their parameter list.
2. get_import_aliases: extracts 'import X as Y' aliases (a stub's module hint)
3. extract_edges_from_file: import edges, calls and constructions, and the
   file's import table (``_groovy_import_scope``), handed to the linkers in
   ``AnalysisResult.import_scopes``

Calls (ADR-0064: the analyzer binds on the language's own evidence in hand
and reports every other call with facts; the ``inherited_calls`` linker
decides through the caller's file's table):

- Bound here, ``lexical_scope``: a bare ``h()`` naming a closure that a
  local holds in scope (declared before the call in a block, closure or
  script that holds it; the nearest first), checked before the type's own
  methods, which such a local shadows (``local_closure``).
- Bound here, ``own_type``: a bare ``m()`` or ``this.m()`` whose method the
  type around the call declares, that type found by POSITION and its methods
  among the declarations inside its span; outside every type, a ``def``
  function (or method) the script itself declares. Of several overloads, the
  ones that take the arguments written (``overload_arity.best_by_arity``),
  the last declared.
- Reported: a bare call the type does not declare (``enclosing_class``: the
  hierarchy walk, then a function or a statically imported member the name
  means from the file); ``super.m()`` (``super_receiver``); a receiver whose
  declaration writes a type, a parameter, a local, a field, a ``for`` or
  ``catch`` variable, a typed closure parameter, ``def x = new T()`` or
  ``new T().m()`` (``receiver_type_hint``, the type as written); a receiver
  that names a type, ``Util.m()`` or ``a.b.Util.m()``
  (``qualifier``); ``new T()`` (an unresolved ``instantiates`` stub, the type
  as written); anything else, an untyped receiver, with no fact. Every stub
  says how many arguments it writes (``argument_count``).
- The caller is found by position: the method, function, constructor or
  local closure around the call, else the type whose body holds it (a
  field initialiser, an initializer block), else the file (a script's top
  level, every ``.gradle`` DSL call).
- Not bound by name: no call is looked up in a run-wide table, and no
  library names are screened (``ImportScope.library_names_screened`` is
  False: the name step does not run for Groovy).
- Not a call: a "call" named by a reserved word (``extends B`` as this
  grammar reads it) and ``{ Item i -> ..}``, which
  it reads as the call ``Item i``.

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-groovy package for grammar
- Two passes: every file's symbols exist before any file's calls are read
- Same pattern as Kotlin/Java/Scala analyzers for consistency
- Gradle build files are analyzed as Groovy code

IMPORTED TYPE NAMES (stable-id scheme v17, WI-palus). Every type a typed
stable id hashes is written through the file's single-type imports and the default imports
(``_groovy_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import AnalysisRun, Edge, ExternalRef, Span, Symbol, make_pass_id
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, best_by_arity, declared_around, parameter_entry, scoped_stable_id,
    scoped_table_stable_id,
)
from hypergumbo_core.paths import normalize_path
from hypergumbo_core import resolved_by
from hypergumbo_core.symbol_resolution import NameResolver
from hypergumbo_core.analyze.base import (
    normalize_with_type_parameters,
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    enclosing_declared_symbol,
    file_anchor_symbol,
    find_child_by_type,
    iter_tree,
    layout_free,
    make_file_id,
    make_file_stable_id,
    make_symbol_id,
    make_typed_stable_id,
    make_unresolved_edge,
    canonical_type_names,
    find_matching_paren,
    split_params_top_level,
    without_comments,
    node_text,
    SymbolsAt,
    symbol_declared_by,
    symbols_at,
    visibility_from_modifiers,
    FileTypeNames,
    file_type_names,
    resolving_type_names,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.var_scope import ScopedVarTypes
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_lang_mainstream.jvm_implicit_imports import groovy_default_spellings

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("groovy")

#: What a local variable or a parameter is scoped to (INV-zabud).
_GROOVY_VARIABLE_SCOPE_NODES = frozenset({
    "method_declaration", "constructor_declaration", "function_definition", "closure",
})


def find_groovy_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Groovy files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.

    Includes both .groovy files and .gradle build files.
    """
    yield from _analyzer._find_source_files(repo_root)


def is_groovy_tree_sitter_available() -> bool:
    """Check if tree-sitter with Groovy grammar is available."""
    return _analyzer._check_grammar_available()


# Groovy modifiers that can appear on declarations.
# tree-sitter-groovy places keyword nodes directly inside a ``modifiers``
# container (same pattern as Java).
GROOVY_MODIFIERS = {
    "public", "private", "protected",
    "static", "abstract", "final",
    "synchronized", "native", "transient",
    "volatile", "strictfp", "default",
}


def _extract_modifiers_groovy(node: "tree_sitter.Node") -> list[str]:
    """Extract all modifiers from a Groovy declaration node.

    Groovy tree-sitter uses a ``modifiers`` container whose children are
    keyword tokens (e.g. ``public``, ``static``), same pattern as Java.

    Returns a list of modifier strings like ``["public", "static"]``.
    """
    modifiers: list[str] = []
    for child in node.children:
        if child.type == "modifiers":
            for kw in child.children:
                if kw.type in GROOVY_MODIFIERS:
                    modifiers.append(kw.type)
    return modifiers


def _extract_base_classes_groovy(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract base class and interface names from class declaration.

    Handles:
    - class Foo extends Bar
    - class Foo implements IBar
    - class Foo extends Bar implements IBaz, IQux
    - Generic types: List<String> -> List

    Args:
        node: class_declaration node
        source: Source code bytes

    Returns:
        List of base class/interface names (without generic params)
    """
    base_classes: list[str] = []

    for child in node.children:
        # superclass clause: class Foo extends Bar
        if child.type == "superclass":
            for sub in child.children:
                if sub.type == "type_identifier":
                    base_classes.append(node_text(sub, source))
                elif sub.type == "generic_type":
                    # Generic type: List<String> -> extract just the type name
                    type_id = find_child_by_type(sub, "type_identifier")
                    if type_id:
                        base_classes.append(node_text(type_id, source))
        # super_interfaces clause: class Foo implements IBar, IBaz
        elif child.type == "super_interfaces":
            type_list = find_child_by_type(child, "type_list")
            if type_list:
                for sub in type_list.children:
                    if sub.type == "type_identifier":
                        base_classes.append(node_text(sub, source))
                    elif sub.type == "generic_type":
                        type_id = find_child_by_type(sub, "type_identifier")
                        if type_id:
                            base_classes.append(node_text(type_id, source))

    return base_classes


def _extract_annotations_groovy(
    node: "tree_sitter.Node", source: bytes,
) -> list[dict[str, object]]:
    """Extract annotations from a Groovy declaration node.

    Groovy wraps annotations in a ``modifiers`` node, using
    ``marker_annotation`` for no-arg annotations and ``annotation``
    for parameterized ones.
    """
    decorators: list[dict[str, object]] = []
    for child in node.children:
        if child.type == "modifiers":
            for mod_child in child.children:
                if mod_child.type in ("marker_annotation", "annotation"):
                    name = ""
                    args: list[object] = []
                    kwargs: dict[str, object] = {}
                    for part in mod_child.children:
                        if part.type == "identifier":
                            name = node_text(part, source)
                        elif part.type == "annotation_argument_list":
                            for arg in part.children:
                                if arg.type == "string_literal":
                                    # Groovy string_literal uses
                                    # string_fragment (not string_content)
                                    frag = find_child_by_type(
                                        arg, "string_fragment",
                                    )
                                    if frag:
                                        args.append(node_text(frag, source))
                                    else:  # pragma: no cover — defensive
                                        args.append(node_text(arg, source))
                                elif arg.type == "element_value_pair":
                                    parts = [
                                        c for c in arg.children if c.type != "="
                                    ]
                                    if len(parts) >= 2:
                                        key = node_text(parts[0], source)
                                        val_node = parts[1]
                                        if val_node.type == "string_literal":
                                            frag = find_child_by_type(
                                                val_node, "string_fragment",
                                            )
                                            val = (
                                                node_text(frag, source)
                                                if frag
                                                else node_text(val_node, source)
                                            )
                                        else:
                                            val = node_text(val_node, source)
                                        kwargs[key] = val
                    if name:
                        decorators.append(
                            {"name": name, "args": args, "kwargs": kwargs}
                        )
    return decorators


def _find_child_by_field(node: "tree_sitter.Node", field_name: str) -> Optional["tree_sitter.Node"]:  # pragma: no cover
    """Find child by field name."""
    return node.child_by_field_name(field_name)


def _get_enclosing_class(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Walk up the tree to find the nearest enclosing type's name (class,
    interface, trait or enum: ``_GROOVY_TYPE_DECLS``; WI-nomah: enum was
    missing, so an enum's methods were emitted bare)."""
    current = node.parent
    while current is not None:
        if current.type in _GROOVY_TYPE_DECLS:
            name_node = find_child_by_type(current, "identifier")
            if name_node:
                return node_text(name_node, source)
        current = current.parent
    return None


#: Groovy type declarations a member or nested type can sit in. A
#: ``record`` (Groovy 4) is one since scheme v21 (WI-fanup): before, its
#: methods were emitted bare (``rm``) and hashed no owner, so two records'
#: ``rm`` tied.
_GROOVY_TYPE_DECLS = frozenset({
    "class_declaration", "interface_declaration", "trait_declaration",
    "enum_declaration", "record_declaration",
})


def _groovy_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The types enclosing ``node``, outermost first (INV-fabih).

    What a method's and a nested type's stable_id hash beside its own name:
    the emitted name keeps the nearest owner (``Inner.go``), which two nested
    ``class Inner`` in ``A`` and ``B`` share, and types had the backstop's
    bare-name table key, so the two tied and deleting the first moved the
    second's ids. Top-level types and their members keep their values.
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type not in _GROOVY_TYPE_DECLS:
            return None
        name_node = find_child_by_type(n, "identifier")
        return node_text(name_node, source) if name_node is not None else None
    return ancestor_labels(node, label)


#: The declarations a call's caller can be, innermost first: a method, a
#: script function, a constructor (WI-fanup).
_GROOVY_CALLABLE_DECLS = frozenset({
    "method_declaration", "function_definition", "constructor_declaration",
})


def _get_enclosing_function_groovy(
    node: "tree_sitter.Node",
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The method, function, constructor or local closure (WI-rivin) whose
    declaration contains ``node``.

    Keyed by the declaration's POSITION, not its name (INV-midag, WI-mapor).
    Overloads and one method name in two classes of a file share a name, and
    the name lookup returned whichever registered last.
    """
    current = node.parent
    while current is not None:
        if current.type in _GROOVY_CALLABLE_DECLS or (
            current.type == "variable_declarator" and _groovy_local_closure(current)
        ):
            sym = symbol_declared_by(current, decl_index)
            if sym is not None:
                return sym
        current = current.parent
    return None


def _groovy_parameter_text(
    param: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """One parameter of a ``formal_parameters`` list as ``Type name``.

    The type is the source text of the parameter's ``type`` field whatever
    its node kind (``type_identifier``, ``scoped_type_identifier``,
    ``generic_type``, ``array_type``, ``integral_type``,
    ``floating_point_type``, ``boolean_type``), with any dimensions written
    after the name (``String a[]`` is ``String[] a``). A varargs parameter
    (``spread_parameter``, which has no fields: its type is its first
    named child that is not ``modifiers``, and its declarator follows the
    ``...``) is written ``Type... name``. Modifiers (``final``) and annotations are not written:
    neither changes the type or the overload set. A parameter with a default
    value is written ``Type name = ...``: its PRESENCE is part of the
    signature (Groovy compiles one overload per default, so ``f(int x = 1)``
    is also ``f()``) and the value is not (scheme v21, as TypeScript and
    Python hash it; WI-fanup). A receiver parameter (``C this``) and a parameter the grammar
    could not parse (an ``ERROR`` node: an untyped ``x`` in ``f(x)``) give
    ``None``.
    """
    if param.type == "formal_parameter":
        type_node = param.child_by_field_name("type")
        name_node = param.child_by_field_name("name")
        name = node_text(name_node, source) if name_node is not None else ""
        if not name:
            # A recovered parameter whose name is MISSING (``f(String x, y)``
            # parses ``y`` as a type with an empty name): left out as before.
            return None
        if type_node is None:  # pragma: no cover - the grammar requires a type
            return name
        type_text = node_text(type_node, source)
        dims = param.child_by_field_name("dimensions")
        if dims is not None:
            type_text += node_text(dims, source)
        default = f" = {_GROOVY_DEFAULT_WRITTEN}" if any(c.type == "=" for c in param.children) else ""
        return f"{type_text} {name}{default}"
    if param.type == "spread_parameter":
        spread_type = next(
            (c for c in param.named_children if c.type != "modifiers"), None,
        )
        declarator = find_child_by_type(param, "variable_declarator")
        spread_name = (
            declarator.child_by_field_name("name") if declarator is not None else None
        )
        if spread_type is None or spread_name is None:
            return None  # pragma: no cover - the grammar requires both
        return f"{node_text(spread_type, source)}... {node_text(spread_name, source)}"
    return None


#: A Groovy identifier, a declared parameter name.
_GROOVY_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*")

#: An annotation's ``@`` and its (dotted) name.
_GROOVY_ANNOTATION_RE = re.compile(r"@[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")

#: ``Type... name``: a varargs parameter as written.
_GROOVY_WRITTEN_VARARGS_RE = re.compile(r"^(.*\S)\s*\.\.\.\s*([A-Za-z_$][\w$]*)$", re.S)


def _groovy_written_parameter(piece: str) -> Optional[str]:
    """One parameter as written (``final x``, ``@A x = 1``, ``int a``,
    ``String... xs``), rendered as :func:`_groovy_parameter_text` renders a
    parsed one: ``Type name``, ``Type... name``, `` = ...`` after a default;
    an untyped parameter is ``def name`` (Groovy's spelling of the dynamic
    type: ``g(x)`` and ``g(def x)`` are one method). Annotations and the
    ``final`` modifier are dropped, as for a parsed one. ``None`` for a text
    that is not one parameter."""
    rest = without_comments(piece).strip()
    while rest.startswith("@"):
        annotation = _GROOVY_ANNOTATION_RE.match(rest)
        if annotation is None:
            return None
        after = rest[annotation.end():].lstrip()
        if after.startswith("("):
            close = find_matching_paren(after, 0)
            if close < 0:  # pragma: no cover - a part split at top-level commas closes its parens
                return None
            after = after[close + 1:].lstrip()
        rest = after
    while rest.startswith("final") and rest[5:6].isspace():
        rest = rest[5:].lstrip()
    declared, eq, _ = rest.partition("=")
    declared = declared.strip()
    default = f" = {_GROOVY_DEFAULT_WRITTEN}" if eq else ""
    varargs = _GROOVY_WRITTEN_VARARGS_RE.match(declared)
    if varargs is not None:
        return f"{varargs.group(1).strip()}... {varargs.group(2)}{default}"
    words = declared.rsplit(None, 1)
    if not words or not _GROOVY_NAME_RE.fullmatch(words[-1]):
        return None
    head = words[0] if len(words) == 2 else "def"
    return f"{head} {words[-1]}{default}"


def _groovy_written_parameters(params_node: "tree_sitter.Node", source: bytes) -> Optional[list[str]]:
    """The parameters of a list the grammar did not parse, read from its text
    (WI-fanup): tree-sitter-groovy 0.1.2 does not parse an untyped parameter
    (``def g(x)`` holds an ``ERROR``; ``f(a, b)`` one parameter of type ``a``
    named ``b``; ``f(int a, b)`` a ``b`` that is a type with a MISSING name),
    but the list node spans its parentheses exactly, so its text, split at
    its top-level commas, is the list as written. ``None`` when a part is not
    one parameter (:func:`_groovy_written_parameter`)."""
    text = node_text(params_node, source)
    if not (text.startswith("(") and text.endswith(")")):  # pragma: no cover - the grammar's list spans its parens
        return None
    written: list[str] = []
    for piece in split_params_top_level(text[1:-1]):
        param = _groovy_written_parameter(piece)
        if param is None:
            return None
        written.append(param)
    return written


def _extract_groovy_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract method signature from a method_declaration or function_definition node.

    Returns signature in format: (Type param, Type param2): ReturnType
    Omits void return types.

    Every parameter is written by ``_groovy_parameter_text`` and the return
    type is the source text of the declaration's ``type`` field whatever its
    node kind, with any dimensions written after the parameter list
    (``String f()[]`` returns ``String[]``). A ``def`` method of a class has a
    ``def`` type; a script-level ``def f()`` has the ``def`` keyword and no
    type, so it writes no return type. This text is hashed into the typed
    stable_id (``normalize_groovy_signature``): a type left out here is one the
    id cannot see. Before, only ``type_identifier``, ``array_type`` and
    ``generic_type`` were written; a primitive or qualified parameter was
    written as its name alone, such a return type and a varargs parameter
    were dropped.
    """
    params: list[str] = []
    params_node = node.child_by_field_name("parameters")
    written = (
        _groovy_written_parameters(params_node, source)
        if params_node is not None and params_node.has_error else None
    )
    if written is not None:
        params = written
    elif params_node is not None:
        for param in params_node.named_children:
            text = _groovy_parameter_text(param, source)
            if text is not None:
                params.append(text)

    signature = f"({', '.join(params)})"

    type_node = node.child_by_field_name("type")
    if type_node is not None and type_node.type != "void_type":
        return_type = node_text(type_node, source)
        dims = node.child_by_field_name("dimensions")
        if dims is not None:
            return_type += node_text(dims, source)
        signature += f": {return_type}"

    return signature


#: What a default value is written as (:func:`_groovy_parameter_text`), the
#: spelling TypeScript's ``_DEFAULT_VALUE_HASHED`` hashes.
_GROOVY_DEFAULT_WRITTEN = "..."

#: `` name = ...`` followed by the next parameter or the list's end: a
#: parameter with a default (:func:`normalize_groovy_signature`).
_GROOVY_DEFAULT_RE = re.compile(r"\s+([A-Za-z_$][\w$]*)\s*=\s*\.\.\.(?=\s*[,)])")

#: ``Type... name`` followed by the next parameter or the list's end: how
#: ``_groovy_parameter_text`` writes a varargs parameter.
_GROOVY_VARARGS_RE = re.compile(r"\.\.\.(\s+[A-Za-z_$][\w$]*)(?=\s*[,)])")


def normalize_groovy_signature(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a Groovy signature for typed stable_id (spec §6 typed tier).

    The types-first family's rule (``normalize_signature_types_first``,
    shared with Java, C# and Dart): names dropped, a qualified type's head
    stripped to its simple name, generic arguments as written, the return
    type after ``:``. One Groovy step comes first: a varargs parameter
    ``T... xs`` is written ``T[] xs``, the type Groovy (like Java) gives it,
    so ``f(T... x)`` and ``f(T[] x)``, one method, hash as one, while
    ``f(Object o)`` and ``f(Object... os)``, a legal overload pair, hash
    apart (the shared rule alone erases the marker, hashing both as
    ``(Object)``). Only a ``...`` followed by a parameter name and then
    ``,`` or ``)`` is rewritten; a signature without one reaches the shared
    rule unchanged. A nested type keeps its enclosing types, as in Java
    (``keep_type_path``: ``Foo.Bar`` and ``Baz.Bar`` hash apart). A
    parameter with a default (``int x = ...``) is hashed as its type with
    ``=`` after it (``(int=)``): ``k(int x)`` and ``k(int x = 7)`` hash apart,
    ``h(int x = 5)`` and ``h(int x = 6)`` alike (scheme v21).
    """
    from hypergumbo_core.analyze.base import normalize_signature_types_first
    if signature and "..." in signature:
        signature = _GROOVY_DEFAULT_RE.sub(r"= \1", signature)
        signature = _GROOVY_VARARGS_RE.sub(r"[]\1", signature)
    return normalize_signature_types_first(
        signature, type_params, skip_void_return=False, return_sep=":",
        keep_type_path=True,
    )


def _groovy_callable_hashed(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """What a method's, function's or constructor's typed stable id hashes
    beside its name and scope: its normalized signature. The one reader for
    the callable's own id and for its label in a local's scope chain
    (:func:`_groovy_callable_label`)."""
    return normalize_with_type_parameters(
        normalize_groovy_signature, _extract_groovy_signature(node, source), node, source)


def _groovy_callable_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """A callable's label in a local's scope chain (:func:`_groovy_local_scope`):
    its name and hashed signature, canonically spaced (``f(int)``), as Java's
    ``_java_callable_label``: the locals of two overloads ``f(int)`` and
    ``f(String)`` would tie under the name alone. A callable whose hashed
    text is ``()`` keeps its bare name."""
    name_node = node.child_by_field_name("name")
    if name_node is None:  # pragma: no cover - the grammar names every callable
        return None
    text = layout_free(_groovy_callable_hashed(node, source) or "", separators=True)
    name = node_text(name_node, source)
    return name if text in ("", "()") else name + text


def _groovy_local_closure(node: "tree_sitter.Node") -> bool:
    """Whether a ``variable_declarator`` binds a closure to a local variable
    (``def h = { -> 1 }`` in a method, a constructor, a closure or a script's
    top level; WI-rivin). A field's closure is the field's (a ``field``
    symbol)."""
    value = node.child_by_field_name("value")
    return (
        value is not None and value.type == "closure"
        and node.parent is not None and node.parent.type == "local_variable_declaration"
    )


def _groovy_local_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The scopes enclosing a local closure, outermost first: the types by
    name (:func:`_groovy_scope`), each method, function or constructor by
    :func:`_groovy_callable_label`, and each closure-binding local by its
    name. What a local closure's stable id hashes beside its own name: the
    type chain alone is shared by every method of a type."""
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type in _GROOVY_TYPE_DECLS:
            name_node = find_child_by_type(n, "identifier")
            return node_text(name_node, source) if name_node is not None else None
        if n.type in _GROOVY_CALLABLE_DECLS:
            return _groovy_callable_label(n, source)
        if n.type == "variable_declarator" and _groovy_local_closure(n):
            name_node = n.child_by_field_name("name")
            return node_text(name_node, source) if name_node is not None else None
        return None
    return ancestor_labels(node, label)


def _groovy_package(tree: "tree_sitter.Tree", source: bytes) -> str:
    """The file's ``package`` name, or ``""`` (WI-pivap)."""
    for child in tree.root_node.children:
        if child.type == "package_declaration":
            name = find_child_by_type(child, "scoped_identifier") or find_child_by_type(
                child, "identifier",
            )
            if name is not None:
                return str(node_text(name, source))
    return ""


def _groovy_type_imports(tree: "tree_sitter.Tree", source: bytes) -> dict[str, str]:
    """Single-type imports: the name each binds (its alias, else its last
    segment) -> the fully qualified class. Wildcard imports bind no single
    name and are skipped (WI-pivap)."""
    bound: dict[str, str] = {}
    for node in tree.root_node.children:
        if node.type != "import_declaration":
            continue
        path = find_child_by_type(node, "scoped_identifier")
        if path is None or find_child_by_type(node, "asterisk") is not None:
            continue
        full = node_text(path, source)
        alias = None
        seen_as = False
        for child in node.children:
            if child.type == "as":
                seen_as = True
            elif seen_as and child.type == "identifier":
                alias = node_text(child, source)
        bound[alias or full.rsplit(".", 1)[-1]] = full
    return bound


def _groovy_type_names(tree: "tree_sitter.Tree", source: bytes) -> FileTypeNames:
    """What the file's imports make a type name mean (WI-palus, scheme v17).

    Bound: the single-type imports (:func:`_groovy_type_imports`; an alias
    binds its alias, a wildcard nothing). Defaults: groovy's default imports
    whose type lists are on hand (:func:`jvm_implicit_imports.groovy_default_spellings`:
    ``java.lang``, ``java.util``, ``java.io``, ``java.net``, ``BigInteger``,
    ``BigDecimal``), so ``java.util.List`` is hashed as ``List``. Declared:
    every type the file declares, which keeps its name.
    """
    declared = set()
    for node in iter_tree(tree.root_node):
        if node.type in _GROOVY_TYPE_DECLS:
            name = find_child_by_type(node, "identifier")
            if name is not None:
                declared.add(node_text(name, source))
    return file_type_names(
        _groovy_type_imports(tree, source).items(), declared=declared,
        defaults=groovy_default_spellings(),
    )


def _groovy_qualified_name(
    package: str, node: "tree_sitter.Node", source: bytes, name: str,
) -> str:
    """``package.Outer.Name``: what the inheritance linker checks an imported
    or qualified base against (WI-pivap)."""
    return ".".join(p for p in (package, *_groovy_scope(node, source), name) if p)


def _groovy_member_qualified_name(
    package: str, node: "tree_sitter.Node", source: bytes, name: str, file_path: Path,
) -> str:
    """The declared name of a method or function: ``package.Outer.Inner.m``,
    and for one declared outside every type, a member of the class its script
    compiles to (``package.Build.f``, :func:`_groovy_script_class`): a
    script's ``def f()`` and ``void g()`` are that class's methods. The
    member's own name is kept even when empty (this grammar reads ``default
    m(..) {..}`` in an interface as a method with no name, ``Symbol.name``
    ``Owner.``): dropping it would give the method its owner's declared name."""
    scope = _groovy_scope(node, source) or [_groovy_script_class(file_path)]
    return ".".join([*(p for p in (package, *scope) if p), name])


def _extract_import_aliases(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> dict[str, str]:
    """Extract import aliases for disambiguation.

    In Groovy:
        import java.util.List as JList -> JList maps to java.util.List

    Returns a dict mapping alias names to fully qualified module paths.
    """
    aliases: dict[str, str] = {}

    for node in iter_tree(tree.root_node):
        if node.type != "import_declaration":
            continue

        # Check if this import has an alias (has 'as' keyword)
        has_as = False
        module_path = None
        alias_name = None

        for child in node.children:
            if child.type == "scoped_identifier":
                module_path = node_text(child, source)
            elif child.type == "as":
                has_as = True
            elif child.type == "identifier" and has_as:
                # This identifier comes after 'as', so it's the alias
                alias_name = node_text(child, source)

        if has_as and module_path and alias_name:
            aliases[alias_name] = module_path

    return aliases


def _groovy_script_class(file_path: Path) -> str:
    """The class a Groovy script compiles to: named after its file
    (``Build.groovy`` holds ``class Build``; Groovy reference, "Program
    structure", section "Scripts versus classes"). A top-level ``def f()`` is a
    method of that class, so its declared name is ``package.Build.f``. A dot
    in the file's stem (``a.b.gradle``) would split the name, and is written
    ``_``. In a file where the grammar closed a class early (a ``def`` method
    of a class parsed as a top-level function, see the module docstring) the
    file is named after that class, and the name is the method's own."""
    return file_path.stem.replace(".", "_")


def _groovy_parameters(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[list[dict[str, object]]]:
    """``meta["parameters"]`` of a method or function: one
    ``overload_arity.parameter_entry`` per declared parameter, in order, the
    type as written. A parameter with a default value (``int b = 2``) has
    ``default=True``. A varargs parameter (``T... xs``) is variadic, and so is
    a LAST parameter of an array type: Groovy calls such a method with any
    number of trailing arguments (Groovy reference, "Object orientation",
    section "Varargs"). ``None`` (no key: the arity is unknown, never
    ``[]``) when the grammar did not parse the list: tree-sitter-groovy
    0.1.2 reads an untyped ``def f(x)`` as an error, and a count taken from
    what it did parse would exclude the method from calls that reach it."""
    params_node = node.child_by_field_name("parameters")
    if params_node is None or params_node.has_error:
        return None
    declared = [c for c in params_node.named_children if c.type in ("formal_parameter", "spread_parameter")]
    entries: list[dict[str, object]] = []
    for index, param in enumerate(declared):
        last = index == len(declared) - 1
        if param.type == "spread_parameter":
            declarator = find_child_by_type(param, "variable_declarator")
            name_node = declarator.child_by_field_name("name") if declarator is not None else None
            type_node = next((c for c in param.named_children if c.type != "modifiers"), None)
            entries.append(parameter_entry(
                node_text(name_node, source) if name_node is not None else "",
                node_text(type_node, source) if type_node is not None else None,
                variadic=True,
            ))
            continue
        name_node = param.child_by_field_name("name")
        type_node = param.child_by_field_name("type")
        type_text = node_text(type_node, source) if type_node is not None else None
        dims = param.child_by_field_name("dimensions")
        if type_text is not None and dims is not None:
            type_text += node_text(dims, source)
        entries.append(parameter_entry(
            node_text(name_node, source) if name_node is not None else "",
            type_text,
            default=any(c.type == "=" for c in param.children),
            variadic=last and bool(type_text) and type_text.endswith("[]"),
        ))
    return entries


def _groovy_argument_count(call: "tree_sitter.Node") -> Optional[int]:
    """How many arguments a call or a ``new`` writes, as Groovy passes them:
    the named nodes of its argument list, where every ``name: value`` pair
    together is ONE argument (Groovy collects named arguments into a ``Map``
    passed first), plus each closure written after the list (a trailing
    closure is the last argument). ``None`` when the site does not say: a
    spread ``*list`` (an ``ERROR`` node in this grammar) or an argument list
    the grammar did not parse."""
    count = 0
    named = False
    for child in call.children:
        if child.type == "closure":
            count += 1
        elif child.type == "argument_list":
            for arg in child.named_children:
                if arg.type == "ERROR" or arg.is_missing:
                    return None
                if arg.type == "map_item":
                    named = True
                elif arg.type not in ("comment", "line_comment", "block_comment"):
                    count += 1
    return count + (1 if named else 0)


def _groovy_import_scope(tree: "tree_sitter.Tree", source: bytes) -> ImportScope:
    """The file's imports as the table the shared call resolution reads
    (ADR-0064, piece b), in Java's shape: a Groovy name is a declared name
    (``package a.b`` declares ``a.b.C``), and packages do not nest, so the
    file's package is the table's ``own_namespace`` (``""``: the unnamed
    package).

    - ``import a.b.C`` binds ``C``: ``add_named("a.b", "C")``;
      ``import a.b.C as D`` binds ``D`` to it (``alias``).
    - ``import a.b.*`` brings every type of a package: ``add_open_wildcard``.
    - ``import static a.b.C.m`` (``as n``) brings C's static members named
      ``m``, a static nested type among them: ``add_named("a.b.C", "m")``,
      as Java's adapter records it; ``import static a.b.C.*`` is
      ``add_open_wildcard("a.b.C")``.

    Not recorded: Groovy's default imports (``java.lang``, ``java.util``,
    ``java.io``, ``java.net``, ``java.math``' two types, ``groovy.lang``,
    ``groovy.util``), which name libraries; ``import C`` of a type of the
    unnamed package (one segment: no module to bind it in; counted by the
    batch report). Imports stand at the top of a file only: the root's
    children are all that is read.
    """
    scope = ImportScope(own_namespace=_groovy_package(tree, source))
    for node in tree.root_node.children:
        if node.type != "import_declaration":
            continue
        star = find_child_by_type(node, "asterisk") is not None
        written = find_child_by_type(node, "scoped_identifier") or (
            # ``import util.*``: a one-segment package is an identifier.
            find_child_by_type(node, "identifier") if star else None
        )
        if written is None:
            continue
        path = node_text(written, source)
        if star:
            scope.add_open_wildcard(path)
            continue
        alias = None
        seen_as = False
        for child in node.children:
            if child.type == "as":
                seen_as = True
            elif seen_as and child.type == "identifier":
                alias = node_text(child, source)
        module, _, name = path.rpartition(".")
        scope.add_named(module=module, name=name, alias=alias)
    return scope


#: Groovy's reserved words (Groovy reference, "Syntax", section "Keywords";
#: written from that table as remembered, not checked against the page). A
#: bare call can have none of them for its name: where tree-sitter-groovy 0.1.2
#: reads one as a call it is a declaration or a statement it did not parse
#: (``extends B`` is the call ``extends``,
#: an ``if`` after an error the call ``if``), and no stub is made.
_GROOVY_KEYWORDS = frozenset({
    "abstract", "as", "assert", "boolean", "break", "byte", "case", "catch", "char", "class",
    "const", "continue", "def", "default", "do", "double", "else", "enum", "extends", "false",
    "final", "finally", "float", "for", "goto", "if", "implements", "import", "in",
    "instanceof", "int", "interface", "long", "native", "new", "null", "non-sealed",
    "package", "permits", "private", "protected", "public", "record", "return", "sealed",
    "short", "static", "strictfp", "super", "switch", "synchronized", "this", "threadsafe",
    "throw", "throws", "trait", "transient", "true", "try", "var", "void", "volatile",
    "while", "yield",
})


def _dotted_names(node: "tree_sitter.Node", source: bytes) -> Optional[list[str]]:
    """The names of ``a`` or ``a.b.C`` (an identifier, or a field access of
    identifiers only), or ``None`` for any other expression (``this.x``,
    ``f().x``, ``xs[0]``)."""
    if node.type == "identifier":
        return [node_text(node, source)]
    if node.type != "field_access":
        return None
    *owner, last = node.named_children
    head = _dotted_names(owner[0], source) if len(owner) == 1 and last.type == "identifier" else None
    return None if head is None else [*head, node_text(last, source)]


def _written_after_a_dot(call: "tree_sitter.Node") -> bool:
    """Whether a receiver-less ``method_invocation`` comes right after a
    ``.``, itself alone or at the end of an error node: tree-sitter-groovy
    0.1.2 does not parse ``a?.b()`` or ``a*.b()``, and leaves ``b()`` after
    the dot with its receiver in the error. Such a call has a receiver."""
    before = call.prev_sibling
    while before is not None and before.type == "ERROR" and before.children:
        before = before.children[-1]
    return before is not None and before.type == "."


#: Node kinds that write a TYPE a receiver can be typed by (a class name, a
#: qualified one, a generic one). A primitive, an array or ``def`` types
#: nothing a method of the repository can be looked up on.
_GROOVY_TYPE_NODES = frozenset({"type_identifier", "scoped_type_identifier", "generic_type"})


def _groovy_written_type(type_node: Optional["tree_sitter.Node"], source: bytes) -> str:
    """The type a declaration writes, as written (``Foo``, ``a.b.Foo``,
    ``List<Foo>``), or ``""`` when it writes none a call could be looked up
    on (``def``, a primitive, an array)."""
    if type_node is None or type_node.type not in _GROOVY_TYPE_NODES:
        return ""
    text = node_text(type_node, source)
    return "" if text == "def" else text


#: ``trait`` where it opens a declaration (``trait T {``, ``abstract trait
#: T``): not after a name character, a ``$`` or a dot, and followed by a name.
_GROOVY_TRAIT_KEYWORD_RE = re.compile(rb"(?<![\w$.])trait(?=[ \t\r\n]+[A-Za-z_$])")


def _groovy_parse_bytes(source: bytes) -> bytes:
    """The bytes the grammar parses: ``source`` with each ``trait`` keyword
    spelled ``class`` (WI-fanup).

    tree-sitter-groovy 0.1.2 has no trait rule: ``trait T { int t() {..} }``
    parsed as the call ``trait T`` and a closure, whose methods came out as
    local variables and errors (no symbol for the trait or its members), and
    inside a class's error recovery as methods of the class before it. A
    trait's body is a class body (Groovy reference, "Traits"), so the grammar
    reads it right as one. Both words are five bytes, so every span is the
    file's; the analyzer reads text from the real bytes and tells a trait
    from a class by its keyword there (:func:`_groovy_is_trait`). A ``trait``
    in a string or a comment changes nothing: the literal stays one node.
    """
    return _GROOVY_TRAIT_KEYWORD_RE.sub(b"class", source)


def _groovy_is_trait(node: "tree_sitter.Node", source: bytes) -> bool:
    """Whether a ``class_declaration`` is a trait: its keyword reads ``trait``
    in the real bytes (:func:`_groovy_parse_bytes`)."""
    keyword = find_child_by_type(node, "class")
    return keyword is not None and node_text(keyword, source) == "trait"


#: The bodies whose ``field_declaration`` declares a member of the type.
_GROOVY_MEMBER_BODIES = frozenset({"class_body", "interface_body", "enum_body_declarations"})

def _groovy_field_symbol(
    name: str,
    written: str,
    modifiers: list[str],
    annotations: list[dict[str, object]],
    declaration: "tree_sitter.Node",
    span_node: "tree_sitter.Node",
    owner: str,
    package: str,
    source: bytes,
    file_path: Path,
    file_stable_id: str,
    run: AnalysisRun,
    analysis: FileAnalysis,
) -> None:
    """Add one ``field`` symbol ``Owner.name`` to ``analysis``: a member
    field's declarator, or a record's component (a ``private final`` field,
    as Java emits it). The typed stable id hashes the type as written
    (through the file's imports), the visibility, the name and the types
    enclosing ``declaration``; the symbol spans ``span_node``."""
    full_name = f"{owner}.{name}"
    start_line = span_node.start_point[0] + 1
    end_line = span_node.end_point[0] + 1
    symbol = Symbol(
        id=make_symbol_id("groovy", str(file_path), start_line, end_line, full_name, "field"),
        name=full_name,
        kind="field",
        language="groovy",
        qualified_name=_groovy_member_qualified_name(package, declaration, source, name, file_path),
        path=str(file_path),
        span=Span(
            start_line=start_line,
            end_line=end_line,
            start_col=span_node.start_point[1],
            end_col=span_node.end_point[1],
        ),
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        stable_id=make_typed_stable_id(
            "field", canonical_type_names(written), visibility_from_modifiers(modifiers),
            name=name, qualified_name=".".join((*_groovy_scope(declaration, source), name)),
            file_stable_id=file_stable_id,
        ),
        signature=written or None,
        modifiers=modifiers,
        meta={"decorators": list(annotations)} if annotations else None,
        line_span=end_line - start_line + 1,
    )
    analysis.add_symbol(symbol, span_node)
    analysis.symbol_by_name[full_name] = symbol


class GroovyAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based Groovy analyzer.

    Uses tree-sitter-groovy to parse .groovy and .gradle files.
    Extracts classes, interfaces, enums, methods, top-level functions,
    import statements, and call edges.

    Overrides ``get_import_aliases`` for Groovy's 'import X as Y' syntax,
    and ``analyze`` to hand over each file's import table.
    """

    lang = "groovy"
    file_patterns: ClassVar[list[str]] = ["*.groovy", "*.gradle"]
    grammar_module = "tree_sitter_groovy"
    #: Pass 1 keeps nothing between files, and Pass 2 of a file only adds
    #: its import table: both passes may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    pass2_file_tables: ClassVar[tuple[str, ...]] = ("_import_scopes",)
    #: Each file's import table, filled in Pass 2 and handed over by
    #: :meth:`analyze` (``AnalysisResult.import_scopes``).
    _import_scopes: "dict[str, ImportScope]"

    def __init__(self) -> None:
        super().__init__()
        self._import_scopes = {}

    def parse_source(
        self, parser: "tree_sitter.Parser", source: bytes,
    ) -> "tuple[bytes, tree_sitter.Tree]":
        """The real bytes, and the parse of :func:`_groovy_parse_bytes` of
        them (a trait read as a class). Length-preserving and idempotent:
        Pass 2's re-parse of the returned bytes gives the same tree."""
        return source, parser.parse(_groovy_parse_bytes(source))

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """Extract symbols from a single Groovy file.

        Detects class, interface, trait, and enum declarations, method declarations
        inside classes, and top-level function definitions (def keyword). Each
        type a stable id hashes is written through the file's imports
        (:func:`_groovy_type_names`).
        """
        with resolving_type_names(_groovy_type_names(tree, source)):
            return self._extract_parsed_symbols(tree, source, file_path, rel_path, run)

    def _extract_parsed_symbols(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """The symbols of one parsed Groovy file (:meth:`extract_symbols_from_file`)."""
        analysis = FileAnalysis()
        # WI-bokab (v7): file-identity anchor for this file's symbols. ``rel_path``
        # is the repo-relative path (the base orchestration loop passes it as
        # ``str(source_file.relative_to(repo_root))``). Folded into
        # make_typed_stable_id's containing slot so same-name methods/functions in
        # different files hash distinctly.
        file_stable_id = make_file_stable_id("groovy", normalize_path(rel_path))
        package = _groovy_package(tree, source)
        type_imports = _groovy_type_imports(tree, source)

        for node in iter_tree(tree.root_node):
            # Class declaration
            if node.type == "class_declaration":
                name_node = find_child_by_type(node, "identifier")

                if name_node:
                    class_name = node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1

                    # Extract base classes and interfaces
                    base_classes = _extract_base_classes_groovy(node, source)
                    annotations = _extract_annotations_groovy(node, source)
                    meta: dict[str, object] | None = {}
                    if base_classes:
                        meta["base_classes"] = base_classes
                        # WI-pivap: the import each bare base came through.
                        base_imports = {
                            b: type_imports[b] for b in base_classes
                            if "." not in b and b in type_imports
                        }
                        if base_imports and meta is not None:
                            meta["base_class_imports"] = base_imports
                    if annotations:
                        meta["decorators"] = annotations
                    if not meta:
                        meta = None

                    # A trait parses as a class (``_groovy_parse_bytes``).
                    type_kind = "trait" if _groovy_is_trait(node, source) else "class"
                    symbol = Symbol(
                        id=make_symbol_id("groovy", str(file_path), start_line, end_line, class_name, type_kind),
                        name=class_name,
                        kind=type_kind,
                        language="groovy",
                        qualified_name=_groovy_qualified_name(package, node, source, class_name),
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
                        # INV-fabih: the table formula over the enclosing types.
                        stable_id=scoped_table_stable_id(
                            kind=type_kind, lang="groovy", path=rel_path,
                            name=class_name, scope=_groovy_scope(node, source),
                        ),
                        modifiers=_extract_modifiers_groovy(node),
                    )
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[class_name] = symbol

            # Interface declaration
            elif node.type == "interface_declaration":
                name_node = find_child_by_type(node, "identifier")

                if name_node:
                    iface_name = node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1

                    symbol = Symbol(
                        id=make_symbol_id("groovy", str(file_path), start_line, end_line, iface_name, "interface"),
                        name=iface_name,
                        kind="interface",
                        language="groovy",
                        qualified_name=_groovy_qualified_name(package, node, source, iface_name),
                        path=str(file_path),
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        # INV-fabih: the table formula over the enclosing types.
                        stable_id=scoped_table_stable_id(
                            kind="interface", lang="groovy", path=rel_path,
                            name=iface_name, scope=_groovy_scope(node, source),
                        ),
                        modifiers=_extract_modifiers_groovy(node),
                    )
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[iface_name] = symbol

            # Enum declaration
            elif node.type == "enum_declaration":
                name_node = find_child_by_type(node, "identifier")

                if name_node:
                    enum_name = node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1

                    symbol = Symbol(
                        id=make_symbol_id("groovy", str(file_path), start_line, end_line, enum_name, "enum"),
                        name=enum_name,
                        kind="enum",
                        language="groovy",
                        qualified_name=_groovy_qualified_name(package, node, source, enum_name),
                        path=str(file_path),
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        # INV-fabih: the table formula over the enclosing types.
                        stable_id=scoped_table_stable_id(
                            kind="enum", lang="groovy", path=rel_path,
                            name=enum_name, scope=_groovy_scope(node, source),
                        ),
                        modifiers=_extract_modifiers_groovy(node),
                    )
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[enum_name] = symbol

            # Record (Groovy 4; WI-fanup): a type, and each component a field.
            elif node.type == "record_declaration":
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    self._emit_groovy_record(
                        node, source, node_text(name_node, source), package, type_imports,
                        file_path, rel_path, file_stable_id, run, analysis,
                    )

            # Method declaration (inside class/trait)
            elif node.type == "method_declaration":
                name_node = find_child_by_type(node, "identifier")

                if name_node:
                    method_name = node_text(name_node, source)
                    current_class = _get_enclosing_class(node, source)
                    if current_class:
                        full_name = f"{current_class}.{method_name}"
                    else:  # a script's method, or one whose class the grammar closed early
                        full_name = method_name

                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    signature = _extract_groovy_signature(node, source)
                    modifiers = _extract_modifiers_groovy(node)
                    annotations = _extract_annotations_groovy(node, source)
                    method_meta: dict[str, object] = {}
                    if annotations:
                        method_meta["decorators"] = annotations
                    parameters = _groovy_parameters(node, source)
                    if parameters is not None:
                        method_meta[PARAMETERS_KEY] = parameters

                    # Typed stable_id (spec §6 typed tier)
                    norm_sig = _groovy_callable_hashed(node, source)
                    stable_id = make_typed_stable_id(
                        "method", norm_sig, visibility_from_modifiers(modifiers),
                        name=method_name,
                        qualified_name=".".join((*_groovy_scope(node, source), method_name)),
                        file_stable_id=file_stable_id,
                    ) if norm_sig else None

                    symbol = Symbol(
                        id=make_symbol_id("groovy", str(file_path), start_line, end_line, full_name, "method"),
                        name=full_name,
                        kind="method",
                        language="groovy",
                        qualified_name=_groovy_member_qualified_name(package, node, source, method_name, file_path),
                        path=str(file_path),
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        stable_id=stable_id,
                        signature=signature,
                        modifiers=modifiers,
                        meta=method_meta or None,
                        cyclomatic_complexity=compute_cyclomatic_complexity(node, "groovy"),
                        line_span=end_line - start_line + 1,
                    )
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[full_name] = symbol

            # Constructor (WI-fanup): ``A(int x) {..}``, named ``A.A`` as in Java.
            elif node.type == "constructor_declaration":
                name_node = node.child_by_field_name("name")
                owner = _get_enclosing_class(node, source)
                ctor_name = node_text(name_node, source) if name_node is not None else ""
                # A constructor is named after its class; this grammar also reads
                # a Spock ``def "it works"() {..}`` as a constructor named ``def``.
                if owner is not None and ctor_name == owner:
                    full_name = f"{owner}.{ctor_name}"
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    signature = _extract_groovy_signature(node, source)
                    modifiers = _extract_modifiers_groovy(node)
                    annotations = _extract_annotations_groovy(node, source)
                    ctor_meta: dict[str, object] = {}
                    if annotations:
                        ctor_meta["decorators"] = annotations
                    parameters = _groovy_parameters(node, source)
                    if parameters is not None:
                        ctor_meta[PARAMETERS_KEY] = parameters
                    norm_sig = _groovy_callable_hashed(node, source)
                    symbol = Symbol(
                        id=make_symbol_id("groovy", str(file_path), start_line, end_line, full_name, "constructor"),
                        name=full_name,
                        kind="constructor",
                        language="groovy",
                        qualified_name=_groovy_member_qualified_name(package, node, source, ctor_name, file_path),
                        path=str(file_path),
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        stable_id=make_typed_stable_id(
                            "constructor", norm_sig, visibility_from_modifiers(modifiers),
                            name=ctor_name,
                            qualified_name=".".join((*_groovy_scope(node, source), ctor_name)),
                            file_stable_id=file_stable_id,
                        ) if norm_sig else None,
                        signature=signature,
                        modifiers=modifiers,
                        meta=ctor_meta or None,
                        cyclomatic_complexity=compute_cyclomatic_complexity(node, "groovy"),
                        line_span=end_line - start_line + 1,
                    )
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[full_name] = symbol

            # Field or property (WI-fanup): one symbol per declarator. An
            # interface's constant is a ``constant_declaration`` of the same shape.
            elif node.type in ("field_declaration", "constant_declaration") and (
                node.parent is not None and node.parent.type in _GROOVY_MEMBER_BODIES
            ):
                owner = _get_enclosing_class(node, source)
                if owner is not None:
                    self._emit_groovy_fields(
                        node, source, owner, package, file_path, file_stable_id, run, analysis,
                    )

            # A closure bound to a local (WI-rivin): ``def h = { -> 1 }``.
            elif node.type == "variable_declarator" and _groovy_local_closure(node):
                self._emit_groovy_local_closure(
                    node, source, package, file_path, file_stable_id, run, analysis,
                )

            # Function definition (def keyword at top level)
            elif node.type == "function_definition":
                name_node = find_child_by_type(node, "identifier")
                current_class = _get_enclosing_class(node, source)

                if name_node and current_class is None:
                    func_name = node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    signature = _extract_groovy_signature(node, source)
                    modifiers = _extract_modifiers_groovy(node)

                    # Typed stable_id (spec §6 typed tier)
                    norm_sig = _groovy_callable_hashed(node, source)
                    stable_id = make_typed_stable_id(
                        "function", norm_sig, visibility_from_modifiers(modifiers),
                        name=func_name, qualified_name=func_name,
                        file_stable_id=file_stable_id,
                    ) if norm_sig else None

                    symbol = Symbol(
                        id=make_symbol_id("groovy", str(file_path), start_line, end_line, func_name, "function"),
                        name=func_name,
                        kind="function",
                        language="groovy",
                        qualified_name=_groovy_member_qualified_name(package, node, source, func_name, file_path),
                        path=str(file_path),
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        stable_id=stable_id,
                        signature=signature,
                        modifiers=modifiers,
                        meta=(
                            {PARAMETERS_KEY: parameters}
                            if (parameters := _groovy_parameters(node, source)) is not None else None
                        ),
                        cyclomatic_complexity=compute_cyclomatic_complexity(node, "groovy"),
                        line_span=end_line - start_line + 1,
                    )
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[func_name] = symbol

        return analysis

    @staticmethod
    def _emit_groovy_fields(
        node: "tree_sitter.Node",
        source: bytes,
        owner: str,
        package: str,
        file_path: Path,
        file_stable_id: str,
        run: AnalysisRun,
        analysis: FileAnalysis,
    ) -> None:
        """One ``field`` symbol per declarator of a member ``field_declaration``
        (``String a, b`` declares two), named ``Owner.a`` as methods are. A
        Groovy property (a field declared with no access modifier, which gets
        a generated getter and setter) is a ``field`` too, as Kotlin's and
        Scala's properties are: the containment linker roots a ``field`` at
        its type, and no reader of this map tells the two apart. The typed stable id
        hashes the declared type (``def`` as written) through the file's
        imports, the visibility, the name and the enclosing types, as Java's
        fields do. Registered under the dotted name only, so a field never
        shadows a same-named method in a name lookup."""
        modifiers = _extract_modifiers_groovy(node)
        annotations = _extract_annotations_groovy(node, source)
        type_node = node.child_by_field_name("type")
        field_type = node_text(type_node, source) if type_node is not None else ""
        for declarator in node.children:
            if declarator.type != "variable_declarator":
                continue
            name_node = declarator.child_by_field_name("name")
            if name_node is None:  # pragma: no cover - a declarator always names its variable
                continue
            dims = declarator.child_by_field_name("dimensions")
            written = field_type + node_text(dims, source) if dims is not None else field_type
            _groovy_field_symbol(
                node_text(name_node, source), written, modifiers, annotations, node, declarator,
                owner, package, source, file_path, file_stable_id, run, analysis,
            )

    @staticmethod
    def _emit_groovy_record(
        node: "tree_sitter.Node",
        source: bytes,
        record_name: str,
        package: str,
        type_imports: dict[str, str],
        file_path: Path,
        rel_path: str,
        file_stable_id: str,
        run: AnalysisRun,
        analysis: FileAnalysis,
    ) -> None:
        """A ``record R(int x, String y) {..}``: a ``kind="record"`` symbol (its
        stable id the ADR-0035 producer formula over its type chain, as Java's
        record, ``record`` being no table kind) and a ``field`` per component
        (``R.x``; Groovy, like Java, makes each a ``private final`` field).
        Its methods are ``R.m`` (a record is in :data:`_GROOVY_TYPE_DECLS`)."""
        start_line = node.start_point[0] + 1
        end_line = node.end_point[0] + 1
        base_classes = _extract_base_classes_groovy(node, source)
        meta: dict[str, object] = {}
        if base_classes:
            meta["base_classes"] = base_classes
            base_imports = {
                b: type_imports[b] for b in base_classes if "." not in b and b in type_imports
            }
            if base_imports:
                meta["base_class_imports"] = base_imports
        annotations = _extract_annotations_groovy(node, source)
        if annotations:
            meta["decorators"] = annotations
        symbol = Symbol(
            id=make_symbol_id("groovy", str(file_path), start_line, end_line, record_name, "record"),
            name=record_name,
            kind="record",
            language="groovy",
            qualified_name=_groovy_qualified_name(package, node, source, record_name),
            path=str(file_path),
            span=Span(
                start_line=start_line,
                end_line=end_line,
                start_col=node.start_point[1],
                end_col=node.end_point[1],
            ),
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            meta=meta or None,
            stable_id=scoped_stable_id(
                kind="record", lang="groovy", path=rel_path,
                name=record_name, scope=_groovy_scope(node, source),
            ),
            modifiers=_extract_modifiers_groovy(node),
        )
        analysis.add_symbol(symbol, node)
        analysis.symbol_by_name[record_name] = symbol
        components = node.child_by_field_name("parameters")
        for component in components.named_children if components is not None else ():
            if component.type != "formal_parameter":
                continue
            name_node = component.child_by_field_name("name")
            type_node = component.child_by_field_name("type")
            if name_node is None or type_node is None:  # pragma: no cover - the grammar requires both
                continue
            _groovy_field_symbol(
                node_text(name_node, source), node_text(type_node, source),
                ["private", "final"], _extract_annotations_groovy(component, source),
                component, component, record_name, package, source, file_path,
                file_stable_id, run, analysis,
            )

    @staticmethod
    def _emit_groovy_local_closure(
        node: "tree_sitter.Node",
        source: bytes,
        package: str,
        file_path: Path,
        file_stable_id: str,
        run: AnalysisRun,
        analysis: FileAnalysis,
    ) -> None:
        """The ``function`` symbol of a closure bound to a local variable
        (:func:`_groovy_local_closure`), named by the variable (``h``), as
        JavaScript names an arrow function bound to a ``const``. Its typed
        stable id hashes its name and :func:`_groovy_local_scope` (the
        enclosing types, callables by name and signature, and closure-binding
        locals), so the ``h`` of ``f(int)`` and the ``h`` of ``f(String)``
        stay apart. The closure's parameters are not hashed: this grammar
        reads typed closure parameters as a declaration and a call, and a
        local is told apart from another by its name and scope alone."""
        name_node = node.child_by_field_name("name")
        if name_node is None:  # pragma: no cover - a declarator always names its variable
            return
        name = node_text(name_node, source)
        start_line = node.start_point[0] + 1
        end_line = node.end_point[0] + 1
        symbol = Symbol(
            id=make_symbol_id("groovy", str(file_path), start_line, end_line, name, "function"),
            name=name,
            kind="function",
            language="groovy",
            qualified_name=_groovy_member_qualified_name(package, node, source, name, file_path),
            path=str(file_path),
            span=Span(
                start_line=start_line,
                end_line=end_line,
                start_col=node.start_point[1],
                end_col=node.end_point[1],
            ),
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            stable_id=make_typed_stable_id(
                "function", "", "",
                name=name, qualified_name=".".join((*_groovy_local_scope(node, source), name)),
                file_stable_id=file_stable_id,
            ),
            cyclomatic_complexity=compute_cyclomatic_complexity(node, "groovy"),
            line_span=end_line - start_line + 1,
        )
        analysis.add_symbol(symbol, node)

    def get_import_aliases(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
    ) -> dict[str, str]:
        """Extract import alias to module path mappings.

        Handles Groovy's 'import X as Y' syntax: a call written on the alias
        (``Y.m()``) says which module its callee lives in (the stub's
        ``module_hint``).
        """
        return _extract_import_aliases(tree, source)

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """The base two-pass analysis, with every file's import table in the
        result (``_groovy_import_scope``; ADR-0064): a file with no import has
        an empty one, which still tells the linkers that this file's calls are
        reported for them to resolve."""
        self._import_scopes = {}
        result = super().analyze(repo_root, max_files)
        result.import_scopes = dict(self._import_scopes)
        return result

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
        """Extract call, construction and import edges from a file, and keep
        its import table for the run's result.

        The module docstring ("Calls") says which calls are bound here and
        which are reported, with what. ``global_symbols`` and ``resolver`` are
        the base class's run-wide name tables: no call is looked up in them.
        """
        self._import_scopes[str(file_path)] = _groovy_import_scope(tree, source)
        file_symbols = self.file_symbols(local_symbols)
        # Every declaration of this file, by position (INV-midag).
        decl_index = symbols_at(file_symbols)
        # A type's own methods by ``Owner.m`` and a script's functions by
        # name: the candidates of the two binds this analyzer makes, each
        # then narrowed by POSITION (``own_member``) and arity.
        methods_named: dict[str, list[Symbol]] = {}
        script_functions: dict[str, list[Symbol]] = {}
        # Closures bound to locals (WI-rivin), by name: seen by a bare call
        # in the scope they are declared in only (``local_closure``), never
        # as the script's functions.
        local_closures: dict[str, list[tuple["tree_sitter.Node", Symbol]]] = {}
        for node in iter_tree(tree.root_node):
            if node.type == "variable_declarator" and _groovy_local_closure(node):
                closure_sym = symbol_declared_by(node, decl_index)
                if closure_sym is not None:
                    local_closures.setdefault(closure_sym.name, []).append((node, closure_sym))
        closure_ids = {sym.id for found in local_closures.values() for _, sym in found}
        for sym in file_symbols:
            if sym.id in closure_ids:
                continue
            if sym.kind == "function" or (sym.kind == "method" and "." not in sym.name):
                # Declared outside every type: a method of the script class
                # (a method's name is ``Owner.m`` inside a type).
                script_functions.setdefault(sym.name, []).append(sym)
            elif sym.kind == "method":
                methods_named.setdefault(sym.name, []).append(sym)

        edges: list[Edge] = []
        caller_path = str(file_path)
        file_id = make_file_id("groovy", caller_path)
        # A call outside every method, function and type (a script's top
        # level, every ``.gradle`` DSL call) is the file's (INV-bamij).
        file_anchor = file_anchor_symbol("groovy", caller_path, PASS_ID, run.execution_id)
        # The variables in scope: name -> the type its declaration writes, or
        # ``""`` for one declared with no type a method could be looked up on
        # (``def x``, an untyped closure parameter, a primitive). A local or a
        # parameter closes with the method or closure that binds it
        # (``ScopedVarTypes``, INV-zabud); a field is bound for the file.
        var_types = ScopedVarTypes()

        def caller_of(node: "tree_sitter.Node") -> Symbol:
            """The method, function or constructor holding ``node``, by
            position; else the type whose body holds it (a field initialiser or
            an initializer block: no symbol of their own); else the file."""
            return (
                _get_enclosing_function_groovy(node, decl_index)
                or enclosing_declared_symbol(node, decl_index, _GROOVY_TYPE_DECLS)
                or file_anchor
            )

        def last_fitting(candidates: list[Symbol], call: "tree_sitter.Node") -> Optional[Symbol]:
            """Of ``candidates``, the ones that take the arguments ``call``
            writes with the least help (``overload_arity.best_by_arity``), the
            LAST declared of them: overloads of one arity are told apart by
            their argument types, which are not read (WI-tosut), and the
            hierarchy linker's method index keeps the last one too. ``None``
            when none can take the call."""
            ordered = sorted(
                candidates,
                key=lambda s: (s.span.start_line, s.span.start_col) if s.span else (0, 0),
            )
            fitting = best_by_arity(
                ordered, _groovy_argument_count(call),
                caller_id=declared_around(ordered, caller_path, call.start_point[0] + 1),
            )
            return fitting[-1] if fitting else None

        def own_member(call: "tree_sitter.Node", callee: str) -> Optional[Symbol]:
            """The method ``callee`` of the type whose body holds ``call``, or
            of the SCRIPT when no type does: the type found by POSITION, its
            methods among the declarations inside its span (``Owner.m`` is the
            nearest owner's simple name, so a nested type's methods are not
            the outer type's). A script's ``def`` functions are methods of the
            class the script compiles to. Groovy declares both in the file
            itself: this is the language's own evidence. A member the type
            inherits is the linker's walk."""
            owner = enclosing_declared_symbol(call, decl_index, _GROOVY_TYPE_DECLS)
            if owner is None:
                if _get_enclosing_class(call, source) is not None:
                    return None  # pragma: no cover - every parsed type declaration with a name has a symbol
                return last_fitting(script_functions.get(callee, []), call)
            span = owner.span
            inside = [
                s for s in methods_named.get(f"{owner.name}.{callee}", ())
                if span is not None and s.span is not None
                and span.start_line <= s.span.start_line <= span.end_line
            ]
            return last_fitting(inside, call)

        def local_closure(call: "tree_sitter.Node", callee: str) -> Optional[Symbol]:
            """The closure a bare ``callee(..)`` calls when a local of that
            name holds one in scope: declared before the call in a block (or
            closure, or script) that holds the call, the nearest such
            declaration first. A local shadows a method of the same name."""
            best: Optional[tuple["tree_sitter.Node", Symbol]] = None
            for declarator, sym in local_closures.get(callee, ()):
                home = declarator.parent.parent if declarator.parent is not None else None
                if (
                    home is not None and declarator.end_byte <= call.start_byte
                    and home.start_byte <= call.start_byte < home.end_byte
                    and (best is None or declarator.start_byte > best[0].start_byte)
                ):
                    best = (declarator, sym)
            return best[1] if best is not None else None

        def bind(
            caller: Symbol, target: Symbol, node: "tree_sitter.Node", construct: str,
            how: str = resolved_by.OWN_TYPE,
        ) -> None:
            edges.append(Edge.create(
                src=caller.id,
                dst=target.id,
                edge_type="calls",
                line=node.start_point[0] + 1,
                evidence_type="ast_call",
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                meta={"call_construct": construct},
                resolved_by=how,
            ))

        def report(
            caller: Symbol, callee: str, node: "tree_sitter.Node", *,
            construct: Optional[str], receiver: Optional[str] = None,
            enclosing_class: Optional[str] = None, super_receiver: bool = False,
            receiver_type_hint: Optional[str] = None, qualifier: Optional[str] = None,
            instantiates: bool = False,
        ) -> None:
            """The call as a stub with what the site says (ADR-0064). A
            receiver written as an import alias (``import a.b.C as D;
            D.m()``) names the module the callee lives in."""
            hint = import_aliases.get(receiver) if receiver else None
            edges.append(make_unresolved_edge(
                "groovy", caller.id, callee, node.start_point[0] + 1, PASS_ID, run.execution_id,
                module_hint=hint or "external",
                dst_ref=ExternalRef(lang="groovy", module_path=hint, name=callee) if hint else None,
                call_construct=construct,
                argument_count=_groovy_argument_count(node),
                enclosing_class=enclosing_class,
                super_receiver=super_receiver,
                receiver_type_hint=receiver_type_hint,
                qualifier=qualifier,
                instantiates=instantiates,
            ))

        def bare_call(node: "tree_sitter.Node", callee: str, caller: Symbol) -> None:
            """``m(..)`` with no receiver: a closure a local of that name holds
            (:func:`local_closure`, ``lexical_scope``); else the enclosing
            type's own method (or the script's own function) when the file
            declares one that takes
            the call; else a stub with the enclosing type's simple name, for
            the hierarchy walk and, failing it, the function or statically
            imported member the name means from the file (the linker)."""
            if callee in _GROOVY_KEYWORDS:
                return
            closure = local_closure(node, callee)
            if closure is not None:
                bind(caller, closure, node, "function", resolved_by.LEXICAL_SCOPE)
                return
            target = own_member(node, callee)
            if target is not None:
                bind(caller, target, node, "function")
            else:
                report(caller, callee, node, construct="function",
                       enclosing_class=_get_enclosing_class(node, source))

        def owner_written(receiver: "tree_sitter.Node") -> Optional[str]:
            """``Util`` in ``Util.m()``, ``a.b.Util`` in ``a.b.Util.m()``: an
            owner the call names, when the receiver is a name or a dotted path
            of names whose first is no variable in scope and whose last is
            spelled as a type (Groovy and Java name a type with an upper-case
            initial and a variable, a property or a package with a lower-case
            one: Groovy style guide, Java naming conventions, JLS 6.1). The
            linker decides which declaration it means from the file's table;
            ``None`` for anything else (a variable, a property, an expression):
            a receiver nobody here can type."""
            parts = _dotted_names(receiver, source)
            if not parts or parts[0] in var_types or parts[0] == "it" or not parts[-1][:1].isupper():
                return None
            return ".".join(parts)

        def bind_variable(name_node: Optional["tree_sitter.Node"], type_text: str) -> None:
            if name_node is not None:
                name = node_text(name_node, source)
                if name:
                    var_types[name] = type_text

        for node in iter_tree(tree.root_node):
            var_types.close_scopes_before(node)
            if node.type in _GROOVY_VARIABLE_SCOPE_NODES:
                var_types.open_scope(node)

            # The variables a declaration brings into scope, with the type it
            # writes (``""``: declared, no type). A parameter whose type the
            # grammar read as its name (an untyped ``f(x)``) is still a variable.
            if node.type == "formal_parameter":
                type_node = node.child_by_field_name("type")
                name_node = node.child_by_field_name("name")
                if name_node is not None and node_text(name_node, source):
                    bind_variable(name_node, _groovy_written_type(type_node, source))
                else:
                    bind_variable(type_node, "")
            elif node.type == "spread_parameter":
                declarator = find_child_by_type(node, "variable_declarator")
                if declarator is not None:
                    bind_variable(declarator.child_by_field_name("name"), "")
            elif node.type == "variable_declarator" and node.parent is not None and (
                node.parent.type in ("local_variable_declaration", "field_declaration")
            ):
                # ``Foo f = ..`` writes its type; ``def g = new G()`` takes the
                # constructed one.
                declared = next(
                    (c for c in node.parent.named_children if c.type in _GROOVY_TYPE_NODES), None,
                )
                written = _groovy_written_type(declared, source)
                ctor = find_child_by_type(node, "object_creation_expression")
                if not written and ctor is not None:
                    written = _groovy_written_type(
                        next((c for c in ctor.named_children if c.type in _GROOVY_TYPE_NODES), None),
                        source,
                    )
                bind_variable(find_child_by_type(node, "identifier"), written)
            elif node.type == "enhanced_for_statement":
                bind_variable(
                    find_child_by_type(node, "identifier"),
                    _groovy_written_type(
                        next((c for c in node.named_children if c.type in _GROOVY_TYPE_NODES), None),
                        source,
                    ),
                )
            elif node.type == "catch_formal_parameter":
                catch_type = find_child_by_type(node, "catch_type")
                bind_variable(
                    find_child_by_type(node, "identifier"),
                    _groovy_written_type(
                        catch_type.named_children[0] if catch_type is not None and catch_type.named_children
                        else None,
                        source,
                    ),
                )
            elif node.type == "lambda_expression" and not (
                node.prev_sibling is not None and node.prev_sibling.type == "juxt_function_call"
            ):
                # ``{ x -> ..}``: the name before the arrow. (``{ a, b -> ..}``
                # parses as a declaration of ``a`` and ``b``, read above; typed
                # parameters, with the call before the arrow, below.)
                for child in node.children:
                    if child.type == "->":
                        break
                    if child.type == "identifier":
                        bind_variable(child, "")

            elif node.type == "import_declaration":
                # Get the scoped identifier being imported
                id_node = find_child_by_type(node, "scoped_identifier")
                if not id_node:  # pragma: no cover - grammar fallback
                    id_node = find_child_by_type(node, "identifier")
                if id_node:
                    import_path = node_text(id_node, source)
                    edges.append(Edge.create(
                        src=file_id,
                        dst=f"groovy:{import_path}:0-0:package:package",
                        edge_type="imports",
                        line=node.start_point[0] + 1,
                        evidence_type="import_statement",
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                    ))

            elif node.type == "object_creation_expression":
                # ``new T(..)``: the type as written, its type arguments
                # removed, for the linker to name through the file's table.
                type_node = next((c for c in node.named_children if c.type in _GROOVY_TYPE_NODES), None)
                if type_node is not None:
                    report(
                        caller_of(node), node_text(type_node, source).split("<", 1)[0].strip(), node,
                        construct=None, instantiates=True,
                    )

            elif node.type == "juxt_function_call":
                # ``println "x"``, ``apply plugin: 'java'``: a bare call with no
                # parentheses. A closure's typed parameters are not one:
                # ``{ Item i -> ..}`` parses as the call ``Item i`` followed by
                # the arrow, ``{ Conn c, Row r -> ..}`` as ``Conn c, Row`` and
                # then ``r ->``. Read as ``Type name`` pairs.
                callee_node = find_child_by_type(node, "identifier")
                after = node.next_sibling
                if after is not None and after.type == "lambda_expression" and (
                    node.parent is not None and node.parent.type == "closure"
                ):
                    arguments = find_child_by_type(node, "argument_list")
                    words = [callee_node] if callee_node is not None else []
                    words += [c for c in (arguments.named_children if arguments else ()) if c.type == "identifier"]
                    for child in after.children:
                        if child.type == "->":
                            break
                        if child.type == "identifier":
                            words.append(child)
                    for type_node, name_node in zip(words[0::2], words[1::2], strict=False):
                        bind_variable(name_node, node_text(type_node, source))
                    if len(words) % 2:
                        bind_variable(words[-1], "")
                    continue
                if callee_node is not None:
                    bare_call(node, node_text(callee_node, source), caller_of(node))

            elif node.type == "method_invocation":
                caller = caller_of(node)
                head = node.children[0] if node.children else None
                dot = next((i for i, c in enumerate(node.children) if c.type == "."), None)
                callee_node = (
                    next((c for c in node.children[dot + 1:] if c.type == "identifier"), None)
                    if dot is not None else head if head is not None and head.type == "identifier" else None
                )
                if callee_node is None:  # pragma: no cover - the grammar names the method with an identifier
                    # (``obj."$name"()`` parses as a template expression, no call)
                    continue
                callee = node_text(callee_node, source)
                if dot is None and _written_after_a_dot(node):
                    # ``a?.b()``, ``a*.b()``: the grammar lost the receiver to
                    # an error node and left ``b()`` after a dot. A call on a
                    # receiver nobody here can type.
                    report(caller, callee, node, construct="method")
                    continue
                if dot is None:
                    bare_call(node, callee, caller)
                    continue
                receiver = node.children[0]
                enclosing = _get_enclosing_class(node, source)
                if receiver.type == "this":
                    # ``this.m()``: the enclosing type's (or the script's) own
                    # member; else the hierarchy walk from that type.
                    target = own_member(node, callee)
                    if target is not None:
                        bind(caller, target, node, "method")
                    else:
                        report(caller, callee, node, construct="method", enclosing_class=enclosing)
                elif receiver.type == "super":
                    # ``super.m()``: the parent's, never the type's own ``m``.
                    report(
                        caller, callee, node, construct="method",
                        enclosing_class=enclosing, super_receiver=enclosing is not None,
                    )
                elif receiver.type == "identifier" and var_types.get(node_text(receiver, source)):
                    report(
                        caller, callee, node, construct="method",
                        receiver_type_hint=var_types[node_text(receiver, source)],
                    )
                elif receiver.type == "object_creation_expression":
                    # ``new T().m()``: the receiver is a T.
                    constructed = _groovy_written_type(
                        next((c for c in receiver.named_children if c.type in _GROOVY_TYPE_NODES), None),
                        source,
                    )
                    report(
                        caller, callee, node, construct="method",
                        receiver_type_hint=constructed or None,
                    )
                else:
                    owner = owner_written(receiver)
                    if owner is not None:
                        report(
                            caller, callee, node, construct="function",
                            receiver=node_text(receiver, source), qualifier=owner,
                        )
                    else:
                        report(
                            caller, callee, node, construct="method",
                            receiver=node_text(receiver, source),
                        )

        return edges


_analyzer = GroovyAnalyzer()


@register_analyzer("groovy")
def analyze_groovy(repo_root: Path) -> AnalysisResult:
    """Analyze all Groovy files in a repository.

    Returns a AnalysisResult with symbols, edges, and provenance.
    If tree-sitter-groovy is not available, returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
