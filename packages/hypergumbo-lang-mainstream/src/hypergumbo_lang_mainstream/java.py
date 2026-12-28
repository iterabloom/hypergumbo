# SPDX-License-Identifier: AGPL-3.0-or-later
"""Java analysis pass using tree-sitter-java.

This analyzer uses tree-sitter-java to parse Java files and extract:
- Class declarations (symbols)
- Interface declarations (symbols), and annotation type declarations
  (``@interface``), emitted as ``kind="interface"``, whose elements
  (``int v() default 1;``) are emitted as methods
- Enum declarations (symbols)
- Record declarations (Java 16; ``kind="record"``), a type like any other
  (``_JAVA_ANNOTATED_TYPE_DECLARATIONS``, ``_JAVA_TYPE_SYMBOL_KINDS``)
- Method declarations (symbols)
- Constructor declarations (symbols), including a record's compact
  constructor (``public R { ... }``), whose signature is read off the
  record's component list (``_JAVA_CONSTRUCTOR_NODES``)
- Field symbols (``kind="field"``): one per declarator of a class field or
  interface constant, one per enum constant, and one per record component
  (a ``private final`` field, JLS 8.10.3; ``_java_field_symbol``)
- stable_ids over the types AND methods enclosing a symbol
  (``_java_hash_scope``): a local class in two methods, or an anonymous
  class's members in two methods, share one emitted dotted name, so hashing
  the method chain too keeps their ids distinct and keeps them from moving
  when the other method is deleted. Outside a method body, an initializer
  or an enum constant's body the two chains are equal. A ``record`` (no table kind) mints the producer
  formula over that chain (``_java_type_stable_id``; INV-fabih). A method
  or constructor labels the chain by name and hashed signature
  (``_java_callable_label``; overloads differ), and the field or variable an
  initializer binds, an anonymous class (``new Builder<String>``) and an enum
  constant's body are labels too, so anonymous-class members in two fields
  of one type, two overloads or two enum constants do not tie. A
  ``static {}`` initializer and a branch arm (``if``, ``else``, ``try``,
  ``catch``, ``finally`` or a plain ``{}`` block, by keyword alone) are
  labels too, so same-named local classes in the two arms of one ``if`` do
  not tie
- A method's or constructor's typed stable_id hashes its signature text
  (``_extract_java_signature``), which writes every parameter and return
  type as its source text whatever the type's node kind; a type left out
  there is one the id cannot see, so two overloads differing only in it
  would tie. ``normalize_java_signature`` hashes ``T...`` as ``T[]``.
- ``meta["parameters"]`` on every method and constructor symbol: one
  ``overload_arity.parameter_entry`` per declared parameter (``T... xs`` is
  ``variadic``; a receiver parameter ``Outer this`` is not listed), the empty
  list for none, read off the declaration node by the same reader as the
  signature (``_java_declared_parameters``)
- Method call relationships (edges); every call and ``new T(..)`` stub says
  how many arguments it writes (``argument_count``, ``_java_argument_count``),
  which the shared pass narrows a name's overloads by, and what each one is
  (``meta["arguments"]``, ``hypergumbo_core.arguments``), which it chooses
  among the overloads left by: a literal's type, a variable's or field's
  declared type as written (``this.f`` included), a static field's type
  (``Type.FIELD`` or a statically imported field), ``this`` as its own type,
  a construction (an array's too), a cast, a class literal
  (``java.lang.Class``), an operator whose result type is definite
  (``instanceof`` included), a ternary whose two branches agree, an array's
  ``.length`` and element, a call's return type where the analyzer types the
  call, else the call's origin (the receiver's builder,
  ``_receiver_origin``); ``null`` and a lambda as shapes. The variables
  come from their own map
  (``named_entries`` in ``_extract_edges``), scoped by Java's block, lambda,
  ``for``, ``catch`` and type-body scopes: ``var_types`` holds a receiver's
  type NAME, never a primitive or an array, and is scoped by method only
- Inheritance relationships: this analyzer emits ``extends`` / ``implements``
  edges for classes only. A record's ``implements`` and an interface's
  ``extends`` and an enum's ``implements`` reach the graph through
  ``meta["base_classes"]``, which the core ``inheritance`` linker turns into
  edges. Without it an enum would read as having no ancestor at all, and the
  shared overload choice would judge an argument of the enum's type a
  definite mismatch for a parameter of the interface it implements.
- Instantiation: new ClassName() and ``ClassName::new``, reported as
  unresolved ``instantiates`` stubs naming the type as written
- Method references: ``Type::method`` / ``var::method`` / ``this::method``
  (``references`` edges) to the method that the ONE type the file means
  declares: ``Type`` (``var``'s declared type) read through the file's import
  table by the shared rule (``_visible_java_type``), ``this`` the enclosing
  type. A library type, a tie, an inherited member and ``super::m`` bind
  nothing (WI-sokuh)
- Annotations: ``decorated_by`` edges to the annotation type, resolved when
  the type the annotation's name means from the file (the same rule) is a
  project type (an ``@interface`` is emitted as an ``interface``) and
  unresolved otherwise; a standard annotation such as ``@Override`` gets no
  unresolved edge
- Static field reads on imported classes and ``System`` (``System.out``):
  ``module_attr_ref`` edges, so I/O catalog ``attributes:`` entries match
- Import relationships: file → external ref, one per import declaration (edges)
- Native method declarations for JNI bridge detection

The exported :func:`java_callable_name` (``Outer.Inner.m``) is the one naming
rule for methods and constructors, shared with ``java_def_use``'s DDG spec so
the ids it mints are the ids emitted here (WI-gotun).

Per-file scope threading includes regular ``imports``,
``static_imports`` (``import static pkg.Type.member;``) and
``wildcard_imports`` (``import java.util.*;``), so call resolution can
canonicalize unqualified method references to the imported owner.

Import edges (INV-gojit)
------------------------
Beyond the resolution dicts above, every ``import`` declaration also
emits one ``imports`` edge (:func:`_extract_import_edges`) from the
file node to a structured external ref — at parity with every other
mainstream analyzer, which all surface imports as graph edges (the
emission-parity matrix's ``(java, edge_imports)`` cell).

Structured external targets
---------------------------
Cross-file / cross-package call edges populate ``Edge.dst_ref`` with
the canonical ``(lang, module_path, name)`` triple, resolved through
the static-import scope, the explicit-import scope (WI-tihup), the
receiver's declared type, a fully-qualified receiver, or the
wildcard / ``java.lang`` implicit-import candidates. Java has no
import aliases; a wildcard import's ``imports`` edge names ``*``.

Rich Metadata Extraction (ADR-3aaa)
-----------------------------------
Symbols include rich metadata in the `meta` field:

- **decorators**: List of annotation info dicts with:
  - name: Annotation name (e.g., "Entity", "Table", "GetMapping")
  - args: Positional arguments (e.g., ["/users"] for @GetMapping("/users"))
  - kwargs: Keyword arguments (e.g., {"name": "users"} for @Table(name = "users"))
  - Supports string, integer, float, boolean, and array values

- **base_classes**: List of extended/implemented classes/interfaces
  - Includes generic type parameters (e.g., "Repository<User, Long>")
  - Combines extends clause and implements clause

Methods also carry ``return_type``, the declared type as written
(``List<Owner>``, ``int``; none for ``void``), plus ``inferred_return_type``
when an ``Object`` return is really ``return new X(...)``, ``parent_base_classes``
(the enclosing class's bases, for lifecycle-hook patterns) and ``is_native``.
Classes carry ``fields`` (field name to declared type).

Example:
    @Entity
    @Table(name = "users")
    public class User extends BaseModel implements Serializable {}

    Results in meta:
    {
        "decorators": [
            {"name": "Entity", "args": [], "kwargs": {}},
            {"name": "Table", "args": [], "kwargs": {"name": "users"}}
        ],
        "base_classes": ["BaseModel", "Serializable"]
    }

If tree-sitter-java is not installed, the analyzer gracefully degrades:
it emits a ``UserWarning`` and returns a skipped result.

How It Works
------------
1. Check if tree-sitter and tree-sitter-java are available
2. If not available, warn and return a result with ``skipped=True`` and
   ``skip_reason_code=DEPENDENCY_UNAVAILABLE`` (no Java analysis)
3. Two-pass analysis:
   - Pass 1: Parse all files, extract all symbols into global registry,
     populate per-file import / static-import / wildcard-import scope
   - Between the passes: build the repo-wide class-parent and class-field maps
     and a method return-type registry of LIBRARY return types: an analysed
     method's row is written only when every declaration of its name returns
     one and the same library type, qualified through the declaring file's
     imports, and the library signatures fill the keys left over. A receiver
     assigned from such a call (``var w = f.makeWriter(); w.write()``) or a
     chain followed link by link (``s.getOutputStream().write(b)``) gets
     typed. A repository return type is not registered: that receiver states
     where it came from (``receiver_origin``), and the shared pass reads the
     return type off the callee it resolves
   - Pass 2: Detect calls/inheritance. Resolve base classes against the
     run-wide symbol registries, and method references and annotations
     through the file's import table (``_visible_java_type``);
     bind a call only to the enclosing class's own member and report the
     rest for the shared pass (step 4), with canonical ``dst_ref`` for
     cross-translation-unit edges
4. Detect method calls, inheritance, and instantiation patterns
   (ADR-0064: the analyzer binds only on Java's own evidence and REPORTS the
   rest for the shared pass). A ``this.m()`` / bare ``m()`` call binds the
   enclosing class's own member, which Java declares in the same file, found
   by the call's position (of several overloads, the ones that can take the
   arguments written, ``overload_arity`` over their ``meta["parameters"]``,
   and of those the ones with exactly as many parameters; several left,
   told apart only by their types, or none of them takes it: none is bound,
   and the shared pass chooses by the arguments); one that the class does not
   declare is emitted unresolved with an ``enclosing_class`` hint, and
   ``super.m()`` always is, with ``super_receiver``. A typed-receiver or
   inherited-field call is emitted unresolved with a ``receiver_type_hint`` /
   ``inherited_field_receiver`` hint, a call on a receiver that names a
   project type (``Util.m()``, ``util.Util.m()``) with ``qualifier``, and a
   ``new T()`` / ``T::new`` as an unresolved ``instantiates`` stub. A call on
   a receiver none of these types (the result of a call the registry does not
   type, a ``var`` local bound to one, a literal) carries ``receiver_origin``
   instead, saying where the receiver came from (``_receiver_origin``,
   ADR-0064 step 1), so the shared pass can resolve the producing call and
   read its return type. The file's
   imports go to the linkers as one ``ImportScope`` per file
   (``AnalysisResult.import_scopes``, :func:`_java_import_scope`), and the
   Tier-2 ``inherited_calls`` linker says through it which declaration a name
   means and walks the hierarchy. Colliding base-class names resolve same-file, then
   import, then same-package (Java needs no import for a class of its own
   package), then first by id (``_resolve_base_class_java``).
   A class's OWN facts are found by its declaration's POSITION
   (``_java_symbol_declared_by`` over the run-wide ``(path, line, col)``
   index), never by its dotted name, which carries no package: the source of
   its ``extends`` / ``implements`` edges, its ``meta["fields"]``, the start
   of the inherited-field walk (parents and field tables keyed by symbol id),
   the member a ``this.m()`` binds, and the ``enclosing_class_id`` stamped
   beside the ``enclosing_class`` hint on an unresolved call, so the
   ``inherited_calls`` linker starts its walk at exactly this class.
   Keyed by name, ``a.Foo`` and ``b.Foo`` would share one entry and both
   files' facts would go to whichever registered last (WI-gikuk).
   A call, ``new`` or method reference (``Type::m``, ``Type::new``) in no
   method or constructor (a field initialiser, an initialiser block) is
   anchored on the enclosing class / interface / enum / record, else the file
   (``_get_enclosing_type_symbol``, INV-bamij). An unresolved call
   with a receiver token is stamped ``call_construct="function"`` when the receiver
   provably names a TYPE (``Files.readAllBytes(p)``), else ``method``; a bare
   ``m(x)`` stays unstamped (``_java_call_construct``, WI-fuvaj). Receivers
   are typed from constructors, library return types (the registry of step 3),
   parameters, fields, declared
   locals (including ``catch``, for-each, try-with-resources and typed lambda
   parameters), record components and a ``new X().m()`` receiver; the
   ``_ParsedFile`` docstring lists the variable-binding sources and their
   scoping, and a record component binds file-wide as a field does
5. Stamp ``io_target_kind`` on stream reads from the receiver's binding, and
   annotate edges with dataflow access modes (ADR-0015). ``System.in`` reads
   are ``std_stream``, a file or buffer constructor at the root of a
   decorator chain ``host_path`` / ``in_memory``, and
   ``Process.getInputStream()`` / ``getErrorStream()`` ``pipe`` (WI-kanor);
   ``net_stream`` is never stamped. ``System.out`` / ``System.err`` (unless
   shadowed) are typed ``java.io.PrintStream`` and their writes stamped
   ``std_stream`` (WI-dorus). Each ``calls`` edge of a method call carries
   ``callee_token``, the line and byte column of the method's name
   (``_stamp_callee_token``); ``Edge.line`` is where the call expression
   starts
6. Parse Gradle/Maven dependencies so boundary nodes can be tier-classified

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Java support is separate from other languages to keep modules focused
- Two-pass allows cross-file call resolution and inheritance tracking
- Same pattern as C/PHP/JS analyzers for consistency
- Uses iterative traversal to avoid RecursionError on deeply nested code

Population of ``is_exported`` follows Java's access-modifier rule: a type
or member is considered exported only when its declaration carries the
``public`` keyword (package-private / protected / private items are not).
Two exceptions: a direct member of an interface or annotation type (method,
constant or nested type) is implicitly public and is exported without the
keyword unless it is declared ``private`` (JLS 9.4-9.6), and an enum
constant (which has no access modifier of its own) is exported when its enum
is.

IMPORTED TYPE NAMES (history: WI-palus). Every type a typed
stable id hashes is written through the file's single-type imports and ``java.lang``
(``_java_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written.
"""
from __future__ import annotations

import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Iterable, Iterator, NamedTuple, Optional, TypeAlias

from hypergumbo_core.dataflow import annotate_dataflow as _annotate_dataflow, get_dataflow_config as _get_dataflow_config
from hypergumbo_core.library_signatures import is_community_token, load_library_signatures
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import (
    AnalysisRun, Edge, ExternalRef, NodeId, PASS_VERSION, Span, StableId, Symbol,
    callee_name_of, make_pass_id,
)
from hypergumbo_core.qualified_name_axis import separator_for_language
from hypergumbo_core import resolved_by
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.type_visibility import visible_declarations, without_type_arguments
from hypergumbo_core.symbol_resolution import NameResolver
from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    normalize_with_type_parameters,
    skipping_failed_file,
    AnalysisResult,
    TreeSitterAnalyzer,
    ancestor_labels,
    distinguish_same_line_ids,
    emit_module_attribute_refs,
    symbols_by_path_index,
    symbols_for_path,
    populate_docstrings_from_tree,
    iter_tree,
    file_anchor_symbol,
    layout_free,
    make_file_id,
    record_partial_parse,
    make_file_stable_id,
    make_symbol_id as _base_make_symbol_id,
    make_typed_stable_id,
    make_unresolved_edge,
    node_text as _node_text,
    visibility_from_modifiers,
    FileTypeNames,
    canonical_type_names,
    file_type_names,
    resolving_type_names,
)
from hypergumbo_core.overload_arity import (
    best_by_arity, declared_around, parameter_entry, scoped_stable_id, scoped_table_stable_id,
)
from hypergumbo_core.paths import normalize_path
from hypergumbo_lang_mainstream.import_bound_bases import external_base_edge, external_import_fqn
from hypergumbo_lang_mainstream.jvm_merge_key import jvm_member_key
from hypergumbo_lang_mainstream.jvm_implicit_imports import (
    IMPLICIT_IMPORT_PACKAGE,
    JAVA_LANG_TYPES,
    PRINT_STREAM_TYPE,
    STD_STREAM_TARGET_KIND,
    bare_system_is_java_lang,
    is_std_output_receiver,
    java_lang_default_spellings,
)
from hypergumbo_core.analyze.registry import SPAN_ROLE_ITEM, MergeAnchor, register_analyzer
from hypergumbo_core.analyze.var_scope import ScopedBindings, ScopedVarTypes
from hypergumbo_core.receiver_origin import DEPTH_CAP, builtin_value_origin, call_origin
from hypergumbo_core.arguments import LAMBDA, NULL, argument_entry
from hypergumbo_lang_mainstream.symbol_introspection import (
    compute_cyclomatic_complexity,
    extract_preceding_doc_comment,
)
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("java")

# Backwards compatibility alias
JavaAnalysisResult: TypeAlias = AnalysisResult


def find_java_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Java files in the repository."""
    yield from find_files(repo_root, ["*.java"])


class JavaTreeSitterAnalyzer(TreeSitterAnalyzer):
    """TreeSitterAnalyzer wrapper for Java files.

    Overrides ``analyze()`` entirely because Java analysis uses a complex
    two-pass approach with annotations, JNI detection, class resolution,
    position-based symbol lookup, and per-symbol file imports disambiguation.
    The base class provides grammar availability checking via
    ``_check_grammar_available()``.
    """

    lang = "java"
    file_patterns: ClassVar[list[str]] = ["*.java"]
    #: ``_analyze_java_impl`` shares both passes' files among forked workers.
    own_loop_in_workers = True
    grammar_module = "tree_sitter_java"

    def analyze(self, repo_root: Path, max_files: int | None = None) -> AnalysisResult:
        """Run the Java analysis using the existing analyze_java logic."""
        return _analyze_java_impl(repo_root)


_java_analyzer = JavaTreeSitterAnalyzer()


def is_java_tree_sitter_available() -> bool:
    """Check if tree-sitter and Java grammar are available."""
    return _java_analyzer._check_grammar_available()


def _make_symbol_id(path: str, start_line: int, end_line: int, name: str, kind: str) -> NodeId:
    """Generate location-based ID."""
    return _base_make_symbol_id("java", path, start_line, end_line, name, kind)


def _find_identifier_in_children(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Find identifier name in node's children."""
    for child in node.children:
        if child.type == "identifier":
            return _node_text(child, source)
    return None


def _get_class_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract class/interface/enum name from declaration."""
    return _find_identifier_in_children(node, source)


def _extract_java_package(
    root: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract the Java package name from the top-level ``package`` declaration.

    Returns ``None`` for files without a package declaration (the default
    unnamed package).
    """
    for child in root.children:
        if child.type == "package_declaration":
            for sub in child.children:
                if sub.type in ("scoped_identifier", "identifier"):
                    return _node_text(sub, source)
    return None


def _make_java_qualified_name(
    package: Optional[str], ancestors: list[str], name: str
) -> str:
    """Build a Java qualified name from package, class ancestors, and symbol name."""
    sep = separator_for_language("java")  # always "."
    parts: list[str] = []
    if package:
        parts.append(package)
    parts.extend(ancestors)
    parts.append(name)
    return sep.join(parts)


#: The declarations that name a type a member can be qualified by.
#: ``record_declaration`` (Java 16) is one: a method, constructor or field whose
#: only enclosing type is a record would otherwise have no ancestors and emit no
#: symbol at all (WI-pidos).
_JAVA_NAMED_TYPE_NODES: frozenset[str] = frozenset({
    "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration",
})

#: The type declarations emitted by one arm, with the symbol kind each takes.
#: Enums have their own arm (they also emit their constants). An annotation
#: type (``@interface Ann``) is an interface (JLS 9.6) and emitted as one
#: (WI-sikab); it is NOT in :data:`_JAVA_NAMED_TYPE_NODES`, so a class or
#: constant nested in it keeps the name (and id) it had without it. Its
#: elements are named on it by :func:`_java_member_ancestors`.
_JAVA_ANNOTATED_TYPE_DECLARATIONS: dict[str, str] = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "record_declaration": "record",
    "annotation_type_declaration": "interface",
}

#: An annotation type's element (``int v() default 1;``): a method of the
#: annotation interface with no parameters (JLS 9.6.1), emitted as a method.
_JAVA_ANNOTATION_ELEMENT = "annotation_type_element_declaration"

#: Symbol kinds that name a type: what ``class_symbols`` is built from and
#: what a type lookup may resolve to. Derived, so a type arm added above is a
#: type everywhere.
_JAVA_TYPE_SYMBOL_KINDS: frozenset[str] = (
    frozenset(_JAVA_ANNOTATED_TYPE_DECLARATIONS.values()) | {"enum"}
)

#: Constructors. A record's COMPACT constructor (``public R { ... }``) has no
#: parameter list of its own; its parameters are the record's components.
_JAVA_CONSTRUCTOR_NODES: frozenset[str] = frozenset({
    "constructor_declaration", "compact_constructor_declaration",
})

#: Every declaration that owns a callable body.
_JAVA_CALLABLE_NODES: frozenset[str] = _JAVA_CONSTRUCTOR_NODES | {"method_declaration"}

#: Comments, which the grammar places among an argument list's named nodes.
_JAVA_COMMENT_NODES: frozenset[str] = frozenset({"line_comment", "block_comment"})


def _java_argument_count(call: "tree_sitter.Node") -> Optional[int]:
    """How many arguments a ``method_invocation`` or an
    ``object_creation_expression`` writes: the named nodes of its argument
    list that are not comments. A receiver is not an argument (``a.m(x)``
    writes one). Java has no spread, no named and no default argument: an
    array passed to a varargs parameter is one argument as written, which the
    variadic parameter admits. A method reference (``T::new``, ``this::m``)
    writes no argument list and is not asked: its stub says nothing."""
    written = _java_argument_nodes(call)
    return None if written is None else len(written)


def _java_argument_nodes(call: "tree_sitter.Node") -> Optional[list["tree_sitter.Node"]]:
    """The arguments a call or a construction writes, in order: the named
    nodes of its argument list that are not comments (what
    :func:`_java_argument_count` counts)."""
    arguments = call.child_by_field_name("arguments")
    if arguments is None:  # pragma: no cover - the grammar gives both node kinds an argument list
        return None
    return [c for c in arguments.named_children if c.type not in _JAVA_COMMENT_NODES]


#: The literal node kinds and the type each one is (JLS 3.10). An integer
#: literal ending ``l`` / ``L`` is a ``long``, a floating-point one ending
#: ``f`` / ``F`` a ``float`` (:func:`_java_literal_type`). A text block is a
#: ``string_literal`` to the grammar.
_JAVA_LITERAL_TYPES: dict[str, str] = {
    "string_literal": "String", "character_literal": "char",
    "true": "boolean", "false": "boolean",
    "decimal_integer_literal": "int", "hex_integer_literal": "int",
    "octal_integer_literal": "int", "binary_integer_literal": "int",
    "decimal_floating_point_literal": "double", "hex_floating_point_literal": "double",
}


def _java_literal_type(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The type of the literal ``node`` in Java's own name; ``None`` for a
    node that is no literal (the null literal has no type: it is a shape)."""
    kind = _JAVA_LITERAL_TYPES.get(node.type)
    suffix = _node_text(node, source)[-1:]
    if kind == "int" and suffix in ("l", "L"):
        return "long"
    if kind == "double" and suffix in ("f", "F"):
        return "float"
    return kind


#: What each numeric type is promoted to in an arithmetic or a unary
#: expression (JLS 5.6, unboxing first), and the promoted types by width.
_JAVA_PROMOTED: dict[str, str] = {
    "byte": "int", "short": "int", "char": "int", "int": "int",
    "long": "long", "float": "float", "double": "double",
    "Byte": "int", "Short": "int", "Character": "int", "Integer": "int",
    "Long": "long", "Float": "float", "Double": "double",
}
_JAVA_PROMOTED_WIDTH: tuple[str, ...] = ("int", "long", "float", "double")


def _java_promoted(types: list[Optional[str]]) -> Optional[str]:
    """The type numeric promotion gives operands of ``types`` (one operand:
    unary promotion; two: binary); ``None`` when one is not numeric."""
    promoted = [_JAVA_PROMOTED.get(t or "") for t in types]
    if None in promoted:
        return None
    return max(promoted, key=lambda t: _JAVA_PROMOTED_WIDTH.index(t or "int"))


#: Binary operators whose result is a ``boolean`` whatever the operands.
_JAVA_BOOLEAN_OPERATORS: frozenset[str] = frozenset({
    "==", "!=", "<", ">", "<=", ">=", "&&", "||",
})
#: Binary operators whose result is the operands' promoted numeric type
#: (``+`` is a string concatenation when an operand is a ``String``).
_JAVA_ARITHMETIC_OPERATORS: frozenset[str] = frozenset({"+", "-", "*", "/", "%"})
#: Unary operators whose result is the operand's promoted numeric type.
_JAVA_NUMERIC_UNARY_OPERATORS: frozenset[str] = frozenset({"-", "+", "~"})
#: What a method of ``java.lang.String`` returns, the same type for every
#: overload of the name (JDK 17). ``String`` is final, so a call on a value
#: of that type is the JDK's method and no override's: the one library
#: return type an argument is stated by (``_call_result_type``).
_JAVA_STRING_METHOD_RESULTS: dict[str, str] = {
    **dict.fromkeys(("getBytes",), "byte[]"),
    **dict.fromkeys(("toCharArray",), "char[]"),
    **dict.fromkeys(("split",), "String[]"),
    **dict.fromkeys(("charAt",), "char"),
    **dict.fromkeys((
        "length", "indexOf", "lastIndexOf", "compareTo", "compareToIgnoreCase",
        "hashCode", "codePointAt",
    ), "int"),
    **dict.fromkeys((
        "isEmpty", "isBlank", "equals", "equalsIgnoreCase", "startsWith", "endsWith",
        "contains", "matches",
    ), "boolean"),
    **dict.fromkeys((
        "toLowerCase", "toUpperCase", "trim", "strip", "stripLeading", "stripTrailing",
        "substring", "concat", "replace", "replaceAll", "replaceFirst", "intern",
        "repeat", "toString", "formatted",
    ), "String"),
}
#: The final methods of ``java.lang.Enum`` an enum is called with and no
#: argument, and what they return: no enum can declare another.
_JAVA_ENUM_METHOD_RESULTS: dict[str, str] = {"name": "String", "ordinal": "int"}
#: The static methods of ``java.lang.String`` that return a ``String``.
_JAVA_STRING_STATIC_RESULTS: frozenset[str] = frozenset({
    "valueOf", "format", "join", "copyValueOf",
})
#: How deep an argument's expression is read for its type: past it, the
#: argument states nothing (a long concatenation is a deep left spine).
_JAVA_EXPRESSION_BUDGET: int = 32

#: The bodies of the type declarations whose ``this`` is the declared type
#: (an anonymous class's and an enum constant's body are no such type), and
#: every kind of type body, which holds its own fields.
_JAVA_NAMED_TYPE_DECLARATIONS: frozenset[str] = frozenset({
    "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration",
})
_JAVA_TYPE_BODIES: frozenset[str] = frozenset({
    "class_body", "interface_body", "enum_body", "annotation_type_body",
})
#: The nodes a local variable's scope ends with, beside a method or a
#: constructor (JLS 6.3): a block, a lambda, a ``for``, a ``catch``, a
#: ``try`` with resources, a switch block or rule, a type body (whose fields
#: shadow the names around it).
_JAVA_NAME_SCOPES: frozenset[str] = _JAVA_TYPE_BODIES | {
    "block", "lambda_expression", "for_statement", "enhanced_for_statement",
    "catch_clause", "try_with_resources_statement", "switch_block", "switch_rule",
}


def _java_written_type(type_node: "tree_sitter.Node", source: bytes, dims: str = "") -> str:
    """A declared type as written, dimensions written after the name
    appended (``char c[]`` is ``char[]``), every run of whitespace one space
    (as :func:`_java_return_type` writes a return type)."""
    return " ".join((_extract_type_text(type_node, source) + dims).split())


def _get_method_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract method name from method_declaration or constructor_declaration."""
    return _find_identifier_in_children(node, source)


def java_callable_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The symbol name of a method or constructor: ``Outer.Inner.m``.

    None for a callable with no enclosing class, interface, enum or record,
    which the analyzer emits no symbol for; a method of an anonymous class
    takes the name of the named type around it, and an annotation type's
    element the annotation type's (:func:`_java_member_ancestors`).
    Shared with ``java_def_use``'s DDG spec (WI-gotun) so the ids the DDG mints
    are the ids this analyzer emitted; two copies of the rule could drift.
    """
    name = _get_method_name(node, source)
    ancestors = _java_member_ancestors(node, source)
    if name and ancestors:
        return f"{'.'.join(ancestors)}.{name}"
    return None


def _extract_type_text(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract type text from a type node, handling generics and arrays."""
    return _node_text(node, source)


class _JavaParameter(NamedTuple):
    """One declared parameter: its type as written (a varargs parameter's
    element type), its name, whether it takes any number of arguments, the
    text the signature writes for it, and the node that declares it (a record
    component's field is spanned and annotated by it)."""

    type: str
    name: str
    variadic: bool
    written: str
    node: "tree_sitter.Node"


def _java_declared_parameters(
    params_node: "tree_sitter.Node", source: bytes,
) -> list[_JavaParameter]:
    """The parameters a ``formal_parameters`` node declares, in order.

    The one reader of a parameter list: the signature text
    (:func:`_extract_java_signature`, which the stable_id hashes) and
    ``meta["parameters"]`` (:func:`_java_parameters`, which overload selection
    reads) are both built from it, so the two cannot disagree about which
    parameters a callable declares.

    Every type is written as its source text, whatever its node kind (the
    grammar's ``_unannotated_type``). Dimensions written after a parameter's
    name (``int x[]``) are appended to its type. A parameter is named by
    whatever names it (an ``identifier`` or ``_``). A varargs parameter with
    an annotation before ``...`` (``String @A ... xs``), which the grammar
    leaves as an ERROR node, is written as its source text, whitespace
    collapsed; its type is the text before ``...`` and its name the text
    after. A receiver parameter (``Outer this``) is not read: it is not a
    formal parameter (JLS 8.4) and no call writes an argument for it.
    """
    params: list[_JavaParameter] = []
    for child in params_node.named_children:
        if child.type == "formal_parameter":
            type_node = child.child_by_field_name("type")
            name_node = child.child_by_field_name("name")
            if type_node is None or name_node is None:
                continue  # pragma: no cover - the grammar requires both
            param_type = _extract_type_text(type_node, source)
            dims = child.child_by_field_name("dimensions")
            if dims is not None:
                # Array notation after the name: String args[]
                param_type += _node_text(dims, source)
            name = _node_text(name_node, source)
            params.append(_JavaParameter(param_type, name, False, f"{param_type} {name}", child))
        elif child.type == "spread_parameter":
            # Varargs: String... args. The type is the one named child that
            # is neither a modifier nor the declarator.
            spread_type = next(
                (c for c in child.named_children
                 if c.type not in ("modifiers", "variable_declarator")),
                None,
            )
            declarator = next(
                (c for c in child.named_children if c.type == "variable_declarator"),
                None,
            )
            spread_name = (
                declarator.child_by_field_name("name") if declarator is not None else None
            )
            if spread_type is None or spread_name is None:
                continue  # pragma: no cover - the grammar requires both
            element = _extract_type_text(spread_type, source)
            name = _node_text(spread_name, source)
            params.append(_JavaParameter(element, name, True, f"{element}... {name}", child))
        elif child.type == "ERROR" and "..." in _node_text(child, source):
            # tree-sitter-java cannot parse an annotation before a varargs
            # marker (`String @Nullable ... keys`) and leaves an ERROR node.
            text = " ".join(_node_text(child, source).split())
            element, _, name = text.partition("...")
            params.append(_JavaParameter(element.strip(), name.strip(), True, text, child))
    return params


def _java_parameters(node: "tree_sitter.Node", source: bytes) -> list[dict[str, Any]]:
    """``meta["parameters"]`` of a method or constructor declaration: one
    ``overload_arity.parameter_entry`` per declared parameter, in order (the
    empty list for none), read off the declaration node, never off
    ``Symbol.signature`` (ADR-0058). A compact constructor's parameters are
    its record's components (:func:`_java_signature_node`). Java has no
    default arguments; the varargs parameter is ``variadic``."""
    params_node = _java_signature_node(node).child_by_field_name("parameters")
    if params_node is None:  # an annotation type's element declares none
        return []
    return [
        parameter_entry(p.name, p.type, variadic=p.variadic)
        for p in _java_declared_parameters(params_node, source)
    ]


def _java_signature_node(node: "tree_sitter.Node") -> "tree_sitter.Node":
    """The node whose parameter list is a callable's: the declaration itself,
    or for a record's compact constructor (``public R { ... }``), which writes
    none, the record declaration whose components it takes."""
    if (
        node.type == "compact_constructor_declaration"
        and node.parent is not None and node.parent.parent is not None
    ):
        return node.parent.parent
    return node


def _extract_java_signature(
    node: "tree_sitter.Node", source: bytes, is_constructor: bool = False
) -> Optional[str]:
    """Extract function signature from a Java method or constructor declaration.

    Returns signature like:
    - "(int a, int b) int" for regular methods
    - "(String message)" for void methods (no return type shown)
    - "(String name, int age)" for constructors (no return type)
    - "(String fmt, Object... args) String" for a variable-arity parameter

    Every type is written as its source text, whatever its node kind (the
    grammar's ``_unannotated_type``: the primitive kinds, ``type_identifier``,
    ``scoped_type_identifier``, ``generic_type``, ``array_type``). Dimensions
    written after a parameter's name (``int x[]``) or after the parameter list
    (``int f()[]``) are appended to the type they belong to. A parameter is
    written with whatever names it (an ``identifier`` or ``_``). A varargs
    parameter with an annotation before ``...`` (``String @A ... xs``), which
    the grammar leaves as an ERROR node, is written as its source text. This
    text is what ``normalize_java_signature`` hashes, so a type left out here
    is a type the stable_id cannot see: two declarations differing only there
    would share one id. A receiver parameter (``Outer this``) is left out on
    purpose: it is not a formal parameter and not part of the method's
    signature (JLS 8.4).

    An annotation type's element (``int v() default 1;``) writes no
    parameter list node and declares no parameter: ``() int``.

    Args:
        node: The method_declaration or constructor_declaration node (or the
            record_declaration whose components a compact constructor takes,
            or an annotation type's element).
        source: The source code bytes.
        is_constructor: True if this is a constructor (no return type).

    Returns:
        The signature string, or None if extraction fails.
    """
    params_node = node.child_by_field_name("parameters")
    if params_node is None and node.type != _JAVA_ANNOTATION_ELEMENT:
        return None  # pragma: no cover

    params = [
        p.written for p in _java_declared_parameters(params_node, source)
    ] if params_node is not None else []
    params_str = ", ".join(params)
    signature = f"({params_str})"

    # Add return type for methods (not constructors), but omit void
    type_node = None if is_constructor else node.child_by_field_name("type")
    if type_node is not None and type_node.type != "void_type":
        return_type = _extract_type_text(type_node, source)
        dims = node.child_by_field_name("dimensions")
        if dims is not None:
            # Dimensions after the parameter list: int f()[]
            return_type += _node_text(dims, source)
        signature += f" {return_type}"

    return signature


def normalize_java_signature(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a Java signature for typed stable_id (spec §6 typed tier).

    A variable-arity parameter ``T... xs`` is written as ``T[] xs`` first:
    its type IS ``T[]`` (JLS 8.4.1), so ``f(T... x)`` and ``f(T[] x)`` are one
    signature (a class cannot declare both) and hash as one. The shared
    types-first normalizer would instead erase the marker, hashing
    ``log(Object... os)`` as ``(Object)``, the text of ``log(Object o)``: a
    legal overload pair would tie. Outside a string inside a type
    annotation (``@A("...")``, rewritten too: the hash stays deterministic),
    ``...`` appears nowhere else in the text ``_extract_java_signature``
    writes.

    A nested type keeps its enclosing types (``keep_type_path``):
    ``Foo.Bar`` and ``Baz.Bar`` are two types, which hashing both as ``Bar``
    would tie; a package qualifier (lower-case by convention) is still cut.
    """
    from hypergumbo_core.analyze.base import normalize_signature_types_first
    if signature:
        signature = signature.replace("...", "[]")
    return normalize_signature_types_first(signature, type_params, keep_type_path=True)


def _java_return_type(node: "tree_sitter.Node", source: bytes) -> str | None:
    """The return type a method (or an annotation type's element) declares,
    AS WRITTEN: the ``type`` node's text, type arguments, package path, outer
    type and array brackets kept (``Response<User>``, ``List<String>[]``,
    ``java.util.List<String>``, ``Map.Entry<K, V>``, ``T``), with dimensions
    written after the parameter list appended (``int f()[]`` is ``int[]``)
    and every run of whitespace written as one space. ``None`` for ``void``
    and for a declaration with no type node (a constructor).

    Read from the node, never from ``Symbol.signature`` (ADR-0058: the
    signature is a hash input, not a fact's home), and kept whole (ADR-0064
    step 1, ruling 3): a reader that wants the type's name alone strips the
    rest (``type_visibility.without_type_arguments``). A primitive is
    written too (``int``): it is a declared return type, so "no key" means
    only "declares none"; no declaration can be named ``int``, so no reader
    types a receiver from it, and the return-type registry skips it
    (``_JAVA_PRIMITIVE_TYPES``)."""
    type_node = node.child_by_field_name("type")
    if type_node is None or type_node.type == "void_type":
        return None
    written = _extract_type_text(type_node, source)
    dims = node.child_by_field_name("dimensions")
    if dims is not None:
        written += _node_text(dims, source)
    return " ".join(written.split())


def _infer_return_type_from_body(
    method_node: "tree_sitter.Node", source: bytes
) -> str | None:
    """Infer concrete return type from 'return new X(...)' in a method body.

    When a Java method declares return type Object but always returns a specific
    type via 'return new TokenEndpoint(...)', infer 'TokenEndpoint' as the
    concrete type.  This enables JAX-RS subresource locator path chaining for
    methods like keycloak's OIDCLoginProtocolService.token() which returns
    Object but constructs a TokenEndpoint.

    Only infers when ALL return statements in the method body return the same
    concrete type via 'new X(...)'.  Returns None if there are multiple
    different types or non-new returns.
    """
    body = method_node.child_by_field_name("body")
    if body is None:
        return None

    inferred_type: str | None = None
    for child in _walk_tree(body):
        if child.type != "return_statement":
            continue
        # return_statement children: "return" keyword, then the expression
        expr = None
        for rc in child.children:
            if rc.type not in ("return", ";"):
                expr = rc
                break
        if expr is None:
            # Bare "return;" — can't infer
            return None
        if expr.type == "object_creation_expression":
            # "new X(...)" — extract X
            type_node = expr.child_by_field_name("type")
            if type_node is None:  # pragma: no cover
                return None
            type_name = _node_text(type_node, source)
            if inferred_type is None:
                inferred_type = type_name
            elif inferred_type != type_name:
                # Multiple different types — can't infer a single one
                return None
        else:
            # Non-new return (e.g., return someVariable;) — can't infer
            return None

    return inferred_type


def _walk_tree(node: "tree_sitter.Node"):
    """Yield all descendant nodes (depth-first) without recursion.

    Used by _infer_return_type_from_body to find return statements in a
    method body without deep recursion on large ASTs.
    """
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        # Reverse children so left-to-right order is preserved
        stack.extend(reversed(current.children))


#: The receivers that are a literal of the language (JLS 15.8.1-2): a call on
#: one is a call on a ``String`` or a ``Class``, never on a repository type.
_JAVA_LITERAL_RECEIVERS: frozenset[str] = frozenset({"string_literal", "class_literal"})


#: ``java.lang`` types an argument may be stated by from another file's
#: declaration: a name no import can make mean another type in practice.
_JAVA_BUILTIN_REFERENCE_TYPES: frozenset[str] = frozenset({
    "String", "Boolean", "Byte", "Short", "Character", "Integer", "Long", "Float", "Double",
})


#: Java's primitive types (JLS 4.2): a declared return type, never a type a
#: receiver can be looked up on.
_JAVA_PRIMITIVE_TYPES: frozenset[str] = frozenset({
    "boolean", "byte", "char", "short", "int", "long", "float", "double",
})


#: The parameter type nodes that bind a receiver type.
_JAVA_PARAM_TYPE_NODES: frozenset[str] = frozenset({
    "type_identifier", "scoped_type_identifier", "generic_type", "array_type",
})


def _extract_param_types(
    node: "tree_sitter.Node", source: bytes
) -> dict[str, str]:
    """Extract parameter name -> type mapping from a method/constructor declaration.

    This enables type inference for method calls on parameters, e.g.:
        void process(Client client) {
            client.send();  // resolves to Client.send
        }

    A parameter whose type is spelled with its package (``javax.crypto.Cipher c``)
    binds that qualified name, which ``_qualify_receiver_type`` takes as its own
    module, exactly as a declared LOCAL of the same spelling does through
    :func:`_declared_type_name` (WI-halin).

    Returns:
        Dict mapping parameter names to their type names, as the source spells
        them (``Client``, or ``javax.crypto.Cipher``), generics and array
        brackets stripped.
    """
    param_types: dict[str, str] = {}

    # Find formal_parameters node
    params_node = None
    for child in node.children:
        if child.type == "formal_parameters":
            params_node = child
            break

    if params_node is None:  # pragma: no cover
        return param_types

    # Extract parameter types
    for child in params_node.children:
        if child.type == "formal_parameter":
            param_type = None
            param_name = None
            for subchild in child.children:
                if subchild.type in _JAVA_PARAM_TYPE_NODES:
                    # Extract just the base type name (e.g., "Client" from "Client<T>")
                    param_type = _extract_type_text(subchild, source)
                    # Strip generic parameters for lookup
                    if "<" in param_type:
                        param_type = param_type.split("<")[0]
                    # Strip array brackets
                    if "[" in param_type:
                        param_type = param_type.split("[")[0]
                elif subchild.type == "identifier":
                    param_name = _node_text(subchild, source)
            if param_type and param_name:
                param_types[param_name] = param_type
        elif child.type == "spread_parameter":  # pragma: no cover
            # Varargs: String... args - rarely used
            param_type = None
            param_name = None
            for subchild in child.children:
                if subchild.type in _JAVA_PARAM_TYPE_NODES:
                    param_type = _extract_type_text(subchild, source)
                    if "<" in param_type:
                        param_type = param_type.split("<")[0]
                elif subchild.type == "variable_declarator":
                    for vchild in subchild.children:
                        if vchild.type == "identifier":
                            param_name = _node_text(vchild, source)
                elif subchild.type == "identifier":
                    param_name = _node_text(subchild, source)
            if param_type and param_name:
                param_types[param_name] = param_type

    return param_types


def _has_native_modifier(node: "tree_sitter.Node", source: bytes) -> bool:
    """Check if a method declaration has the 'native' modifier."""
    for child in node.children:
        if child.type == "modifiers":
            modifiers_text = _node_text(child, source)
            if "native" in modifiers_text:
                return True
    return False


# Java modifiers that can appear on methods
JAVA_METHOD_MODIFIERS = {
    "public", "private", "protected",
    "static", "final", "abstract",
    "native", "synchronized", "strictfp",
}


# JLS 9.4 / 9.5 / 9.6: a member of an interface or annotation type is
# implicitly public unless it is declared ``private`` (Java 9 interface helpers).
_JAVA_IMPLICITLY_PUBLIC_BODIES = ("interface_body", "annotation_type_body")


def _java_is_exported(node: "tree_sitter.Node", modifiers: list[str]) -> bool:
    """Whether a declaration is exported: ``public``, or an interface member.

    Reading ``"public" in modifiers`` alone would mark every keyword-less
    interface method package-private, so dead-code-maybe would treat an
    interface's whole API as unexported (WI-fimim). Only a DIRECT member counts:
    a method of a class nested in an interface keeps the class rule.
    """
    if "public" in modifiers:
        return True
    parent = node.parent
    return (
        parent is not None
        and parent.type in _JAVA_IMPLICITLY_PUBLIC_BODIES
        and "private" not in modifiers
    )


def _extract_modifiers(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract all modifiers from a declaration (class, interface, enum, method).

    Returns a list of modifier strings like ["public", "static", "abstract"].

    Tree-sitter-java uses modifier keywords as node types directly (e.g., "public",
    "static", "native"), so we can match against the node type.  Works for class,
    interface, enum, method, and constructor declarations.
    """
    del source  # unused - modifiers are captured via node types
    modifiers: list[str] = []
    for child in node.children:
        if child.type == "modifiers":
            # The modifiers node contains individual modifier nodes
            for mod_child in child.children:
                # tree-sitter-java uses modifier keywords as node types
                if mod_child.type in JAVA_METHOD_MODIFIERS:
                    modifiers.append(mod_child.type)
    return modifiers


def _get_java_parser() -> Optional["tree_sitter.Parser"]:
    """Get tree-sitter parser for Java."""
    try:
        import tree_sitter
        import tree_sitter_java
    except ImportError:
        return None

    parser = tree_sitter.Parser()
    lang_ptr = tree_sitter_java.language()
    parser.language = tree_sitter.Language(lang_ptr)
    return parser


@dataclass
class _ParsedFile:
    """Holds parsed file data for two-pass analysis.

    Type inference sources for variable method call resolution (e.g., stub.method()):
    1. Direct constructor calls: stub = new Client() → var_types['stub'] = 'Client'
    2. LIBRARY return types, read through ``method_return_type_registry``:
       w = F.makeWriter() where makeWriter returns FileWriter →
       var_types['w'] = 'java.io.FileWriter', QUALIFIED through the
       DECLARING file's imports (WI-gajuh). A repository return type is not
       read here: the receiver states where it came from (``receiver_origin``)
    3. Parameter type annotations: void process(Client client) → var_types['client'] = 'Client'
    4. Field declarations: private Repository repo → var_types['repo'] = 'Repository'
    5. DECLARED local types (INV-vugon): ``OutputStream o = <anything>``,
       ``catch (IOException e)``, ``for (File f : files)``, ``try (T r = …)``
       and an explicitly typed lambda parameter ``(File f) -> …`` bind the
       declared type whatever the initializer's shape. A constructor
       initializer (1) still narrows it afterwards; a return-type inference
       (2) never overrides it.

    Source 4 is file-wide; sources 1, 2, 3 and 5 are unbound when the method
    that binds them ends (``ScopedVarTypes``), so a local or a parameter named
    like a field cannot retype the field in a sibling method, and a parameter
    of one method does not type a same-named local of the next (INV-zabud).
    """

    path: Path
    tree: "tree_sitter.Tree"
    source: bytes
    # Maps simple class name -> fully qualified name (from imports)
    imports: dict[str, str] | None = None
    # Maps local-name -> source-module (from ``import static X.local_name``).
    # Powers the ExternalRef on bare-call sites whose callable came
    # in via static import (WI-hudud).
    static_imports: dict[str, str] | None = None
    # Wildcard packages (``import java.util.*;`` → ``"java.util"``).
    # Insertion-ordered; consulted as a fallback when a bare class
    # receiver is not in ``imports`` (WI-tuhok).
    wildcard_imports: list[str] | None = None


def _extract_imports(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> dict[str, str]:
    """Extract import mappings from a parsed Java tree.

    Tracks:
    - import com.example.ClassName; -> ClassName: com.example.ClassName
    - import static com.example.ClassName.method; -> (not tracked here;
      see :py:func:`_extract_static_imports`)

    Returns dict mapping simple class name -> fully qualified name.
    """
    imports: dict[str, str] = {}

    for node in iter_tree(tree.root_node):
        if node.type != "import_declaration":
            continue

        # Skip static imports for now (they import methods, not classes)
        is_static = any(c.type == "static" for c in node.children)
        if is_static:
            continue

        # Find the scoped_identifier (the fully qualified name)
        for child in node.children:
            if child.type == "scoped_identifier":
                full_name = _node_text(child, source)
                # Extract simple name (last part of qualified name)
                simple_name = full_name.split(".")[-1]
                imports[simple_name] = full_name
                break

    return imports


def _extract_static_imports(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> dict[str, str]:
    """Extract ``import static`` mappings: local_name -> source_module (WI-hudud).

    Pattern: ``import static java.util.Collections.singletonList;`` →
    ``{"singletonList": "java.util.Collections"}``.

    Powers the ExternalRef on bare-call sites whose callable was brought
    into scope by a static import.
    """
    static_imports: dict[str, str] = {}

    for node in iter_tree(tree.root_node):
        if node.type != "import_declaration":
            continue
        is_static = any(c.type == "static" for c in node.children)
        if not is_static:
            continue
        for child in node.children:
            if child.type == "scoped_identifier":
                full_name = _node_text(child, source)
                parts = full_name.rsplit(".", 1)
                if len(parts) == 2:
                    source_module, local_name = parts
                    static_imports[local_name] = source_module
                break
    return static_imports


#: The package JLS 7.3 imports into every compilation unit whether or not it is
#: written. Not a heuristic and not a class list — the language guarantees it.
_IMPLICIT_IMPORT_PACKAGE = IMPLICIT_IMPORT_PACKAGE


def _fully_qualified_type_reference(chain_text: str) -> "str | None":
    """``java.nio.file.Files`` -> itself; ``this.svc`` / ``a.b`` -> ``None``.

    A receiver written as a dotted chain is EITHER a field-access expression
    (``this.svc``, ``config.client``) OR a fully-qualified type name
    (``java.nio.file.Files``). Only the second names a module, and it must not be
    flattened to its last component, or a wildcard could overwrite the package
    the source spelled out (INV-hahak).

    The discriminator is java's own package/type spelling convention: package
    components are lowercase and a type is capitalised. That inference is applied
    HERE, inside the java analyzer, where the convention is java's. Applied
    language-agnostically, "is it capitalised" is degenerate wherever module
    names are capitalised (haskell, swift, objc, elixir), which is why
    ``io_boundary._module_matches`` asks instead whether a component's case
    DISAGREES with the one it follows. Nothing here is offered to those
    languages.

    Requires at least one leading component so a bare ``Files`` is not mistaken
    for a qualified name, and rejects ``this``-rooted chains outright.
    """
    parts = chain_text.split(".")
    if len(parts) < 2:
        return None
    if not parts[-1][:1].isupper():
        return None
    if any(not p or not p[0].islower() or not p.isidentifier() for p in parts[:-1]):
        return None
    return chain_text


def _wildcard_candidate_slot(
    wildcard_imports: list[str], receiver_name: str,
) -> str:
    """The module slot for a capitalised receiver resolved through wildcards.

    Every wildcard is a CANDIDATE, not a blanket file-level prefix: taking only
    the first wildcard would put the wrong package in the module slot, and since
    the file still parses and the edge is still emitted, that error surfaces
    only as a silent catalogue miss (INV-hahak).

    THE DOMINANT CASE IS ``java.lang`` AND IT IS NOT A HEURISTIC. JLS 7.3 makes
    ``java.lang.*`` implicitly imported, so ``System``, ``String``, ``Integer``,
    ``Math`` and ``Thread`` are in scope in every file having never been written.
    Without the ``java.lang`` candidate, a file carrying ANY wildcard would
    mis-attribute all of them -- ``System.currentTimeMillis`` and
    ``System.nanoTime``, both catalogued ``host_info_read``, among them.

    ALSO SERVES THE FILE WITH NO WILDCARD AT ALL (INV-suril). With an empty
    ``wildcard_imports`` the loop below yields exactly one candidate,
    ``java.lang.<name>``, which is what JLS 7.3 says is in scope there -- the
    rule is unconditional and never required a wildcard. The caller admits only
    a name in the closed :data:`_JAVA_LANG_TYPES` list on that path, so the
    single candidate is always one the source really does have in scope.

    EMITS THE DISJUNCTION THE SITUATION ACTUALLY IS, reusing cpp's comma-joined
    slot contract (INV-funuf) — ``_module_hint_candidates``
    splits on commas and asks an ANY question over the disjuncts, and
    ``module_hint_disjuncts`` asks the ALL question for the coverage gate. A
    single-wildcard file still yields two disjuncts rather than one, which is
    honest: the class may come from the wildcard OR from java.lang.

    THE UNQUALIFIED CLASS NAME IS DELIBERATELY NOT A CANDIDATE. Offering bare
    ``Files`` would match any catalogue row whose module ends in ``.Files``, so a
    project's own ``Files`` class would reach ``java.nio.file.Files`` (the
    INV-dijor false-positive shape). Every candidate here names a package that
    is genuinely in scope.
    """
    seen: set[str] = set()
    parts: list[str] = []
    for package in [*wildcard_imports, _IMPLICIT_IMPORT_PACKAGE]:
        candidate = f"{package}.{receiver_name}"
        if candidate not in seen:
            seen.add(candidate)
            parts.append(candidate)
    return ",".join(parts)


def _declared_type_name(
    type_node: "tree_sitter.Node | None", source: bytes,
) -> str | None:
    """The receiver-typing name a DECLARED type carries, or ``None``.

    ``List<String>`` names ``List``, ``Map.Entry<K, V>`` names
    ``Map.Entry``, ``java.io.Writer`` names itself (INV-vugon). ``var`` carries no type
    (only an inference can bind it); a primitive or an array has no methods a
    catalogue row could be written against, so neither binds anything.
    """
    if type_node is None:
        return None
    if type_node.type == "generic_type":
        base = next(
            (
                c for c in type_node.children
                if c.type in ("type_identifier", "scoped_type_identifier")
            ),
            None,
        )
        if base is None:  # pragma: no cover - the grammar always supplies a base
            return None
        type_node = base
    if type_node.type not in ("type_identifier", "scoped_type_identifier"):
        return None
    text = _node_text(type_node, source)
    return None if text == "var" else text


#: The public types of ``java.lang`` (JDK 17), which JLS 7.3 imports into every
#: compilation unit. The closed list lives in :mod:`jvm_implicit_imports` since
#: kotlin and scala read it too; the rationale is there.
_JAVA_LANG_TYPES: frozenset[str] = JAVA_LANG_TYPES


# ---------------------------------------------------------------------------
# A READ's boundary is its RECEIVER'S ORIGIN (WI-tusav).
#
# ``java.io.BufferedReader.readLine`` and ``java.util.Scanner.nextLine`` read
# whatever stream the receiver was built over: a fixed ``fs_read`` would report
# the canonical stdin idiom as a FILESYSTEM read. INV-zumin class (b) rules that
# out: the boundary is a property of the stream, not of the method.
#
# THE SHAPE IS GO'S, ONE CONSTRUCTOR DEEPER. Go resolves a receiver's
# binding to a wrapper CALL and classifies that call's argument; java's wrapper
# is a NESTED CONSTRUCTOR -- ``new BufferedReader(new InputStreamReader(System.in))``
# -- so the walk unwraps a decorator CHAIN instead of taking one argument. The
# unwrap is an explicit bounded loop, not recursion, per the standing ruling on
# deep walks.
# ---------------------------------------------------------------------------

#: Expressions that NAME a standard stream.
#:
#: ``System.in`` only. ``System.out`` / ``System.err`` are the WRITE direction:
#: java.yaml rows them as attributes under ``logging`` (audit-findings 0021),
#: and this set is the read direction.
_JAVA_STD_STREAM_EXPRS: frozenset[str] = frozenset({
    "System.in", "java.lang.System.in",
})

#: ``java.lang.System.out`` and ``.err`` are declared ``java.io.PrintStream``
#: (WI-dorus). The spellings and the type live in :mod:`jvm_implicit_imports`,
#: shared with kotlin and scala.
_JAVA_PRINT_STREAM = PRINT_STREAM_TYPE


def _java_std_output_receiver(
    object_node: "tree_sitter.Node",
    source: bytes,
    var_types: dict[str, str],
    imports: dict[str, str],
    class_symbols: dict[str, Symbol],
    project_class_names: frozenset[str],
) -> bool:
    """Whether a call's receiver is the process's own ``System.out`` / ``.err``.

    The field fixes the receiver's type, so such a call is typed
    ``java.io.PrintStream`` rather than left in the ``external`` module slot as
    an untyped-receiver site, and the FIELD NAME (``out``) is never taken as the
    receiver -- a local named ``out`` must not lend ``System.out`` its own type
    (WI-dorus). A bare ``System`` counts only when nothing in scope shadows it: a
    local, a project class, or an import of some other ``System``; the
    fully-qualified spelling names java.lang's outright.
    """
    return is_std_output_receiver(
        _node_text(object_node, source),
        bare_system_is_java_lang=bare_system_is_java_lang(
            imports,
            is_project_type=(
                "System" in class_symbols or "System" in project_class_names),
            is_local="System" in var_types,
        ),
    )


#: Constructors whose argument is a filesystem PATH or ``File``.
_JAVA_PATH_STREAM_TYPES: frozenset[str] = frozenset({
    "File", "FileInputStream", "FileReader", "RandomAccessFile",
})

#: Stream DECORATORS: the target kind is their FIRST argument's.
_JAVA_STREAM_WRAPPER_TYPES: frozenset[str] = frozenset({
    "BufferedInputStream", "BufferedReader", "DataInputStream",
    "InputStreamReader", "LineNumberReader", "PushbackReader", "Scanner",
})

#: Constructors over an in-process buffer. ``in_memory`` crosses NOTHING, and
#: the core seam answers it from ``_NON_CROSSING_TARGET_KINDS`` rather than from
#: a boundary map, so stamping it suppresses a source instead of selecting a row.
_JAVA_MEMORY_STREAM_TYPES: frozenset[str] = frozenset({
    "ByteArrayInputStream", "CharArrayReader", "StringReader",
})

#: The READ methods whose boundary the receiver's origin decides.
#:
#: A NAME TABLE, like c's ``_C_STREAM_ARG_INDEX`` and go's
#: ``_GO_TARGET_ARGUMENT_INDEX``, and it is what keeps the binding walk off every
#: other method call in the file. Every name here is also in java.yaml's
#: ``ambiguous_names``, so the module slot still has to agree before a row matches.
_JAVA_STREAM_READ_METHODS: frozenset[str] = frozenset({
    "next", "nextInt", "nextLine", "read", "readLine",
})

#: Decorator hops before the unwrap gives up. A real chain is two or three
#: (``BufferedReader`` over ``InputStreamReader`` over ``System.in``); the budget
#: exists so a pathological or cyclic binding cannot spin.
_JAVA_STREAM_UNWRAP_BUDGET: int = 8


def _java_created_type_name(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """The type an ``object_creation_expression`` names, as the source spells it.

    Generic arguments are stripped and a package path is KEPT, so
    ``new java.io.FileOutputStream(p)`` names ``java.io.FileOutputStream`` and
    ``new ArrayList<String>()`` names ``ArrayList`` -- the receiver-typing
    spelling :func:`_qualify_receiver_type` accepts, the same one a declared
    type carries (:func:`_declared_type_name`).
    """
    type_node = node.child_by_field_name("type")
    if type_node is None:  # pragma: no cover - the grammar always fields a type
        return None
    return _node_text(type_node, source).strip().split("<", 1)[0].strip() or None


def _java_object_creation_type(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """Short type name of an ``object_creation_expression``, or ``None``.

    Generic arguments and any package qualification are stripped, so
    ``new java.io.FileReader(p)`` and ``new Scanner<String>(x)`` answer the same
    as their bare spellings -- the tables below are keyed on short names because
    that is what an import makes the source say.
    """
    text = _java_created_type_name(node, source)
    return None if text is None else text.rsplit(".", 1)[-1]


def _java_enclosing_body(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The method or constructor body containing *node*, or ``None``."""
    current = node.parent
    while current is not None:
        if current.type in _JAVA_CALLABLE_NODES:
            return current.child_by_field_name("body")
        current = current.parent
    return None


def _java_last_binding(
    node: "tree_sitter.Node", source: bytes, name: str,
) -> Optional["tree_sitter.Node"]:
    """RHS of the LAST binding of *name* at or above *node*'s line.

    Deliberately smaller than a reaching-def solver and its answers are a SUBSET
    of one: the enclosing method only, textual line order only, no branch or loop
    reasoning -- the same contract ``_c_binding_rhs`` and ``_go_last_binding``
    carry, and for the same reason (the analyzer runs before any DDG exists, so
    the alternative is not "use the solver" but "answer nothing").

    ORDER IS THE POINT, and both directions are pinned by tests: taking the last
    match in the FILE would read a rebinding BELOW the call as if it reached it;
    taking the first would miss a rebinding above it.

    A FIELD IS NOT FOUND HERE, and that is deliberate rather than a gap. The walk
    is scoped to the method body, so a field receiver abstains -- its binding is
    in another scope and may be written by any method on the class.
    """
    body = _java_enclosing_body(node)
    if body is None:
        return None
    use_line = node.start_point[0]
    best_line = -1
    best: Optional["tree_sitter.Node"] = None
    stack = [body]
    while stack:
        current = stack.pop()
        stack.extend(current.children)
        if current.type == "variable_declarator":
            left = current.child_by_field_name("name")
            right = current.child_by_field_name("value")
        elif current.type == "assignment_expression":
            left = current.child_by_field_name("left")
            right = current.child_by_field_name("right")
        else:
            continue
        if left is None or right is None:
            continue
        if current.start_point[0] > use_line:
            continue
        if current.start_point[0] < best_line:
            continue
        if _node_text(left, source).strip() != name:
            continue
        best_line = current.start_point[0]
        best = right
    return best


#: The ``java.lang.Process`` accessors whose stream the CHILD fills (WI-kanor).
#: ``getOutputStream`` is absent: it is the write end (the child's stdin), and
#: this resolver answers READS only.
_JAVA_PROCESS_READ_STREAMS: frozenset[str] = frozenset({
    "getInputStream", "getErrorStream",
})


def _java_declared_type_of(
    node: "tree_sitter.Node", source: bytes, name: str,
) -> Optional[str]:
    """Short DECLARED type of *name* in *node*'s enclosing method, or ``None``.

    A parameter or a local declaration at or above *node*'s line, the last one
    winning (the ``_java_last_binding`` order). Unlike a stream wrapper, whose
    target is a property of its constructor ARGUMENT, a ``Process`` is a
    ``Process`` however it was obtained -- so its declared type answers even
    for a parameter, where the binding walk has nothing to read.
    """
    current = node.parent
    while current is not None and current.type not in _JAVA_CALLABLE_NODES:
        current = current.parent
    if current is None:
        return None
    use_line = node.start_point[0]
    best_line = -1
    best: Optional[str] = None
    stack = [current]
    while stack:
        cur = stack.pop()
        stack.extend(cur.children)
        if cur.type == "formal_parameter":
            names = [cur.child_by_field_name("name")]
        elif cur.type == "local_variable_declaration":
            names = [
                d.child_by_field_name("name")
                for d in cur.children if d.type == "variable_declarator"
            ]
        else:
            continue
        if cur.start_point[0] > use_line or cur.start_point[0] < best_line:
            continue
        if not any(
            n is not None and _node_text(n, source) == name for n in names
        ):
            continue
        declared = _declared_type_name(cur.child_by_field_name("type"), source)
        best_line = cur.start_point[0]
        best = None if declared is None else declared.rsplit(".", 1)[-1]
    return best


def _java_is_process(
    node: "tree_sitter.Node", source: bytes, hops: int = 1,
) -> bool:
    """True when *node* provably evaluates to a ``java.lang.Process``.

    Three proofs, and nothing else: a name DECLARED ``Process``; the two
    launches that return one, ``new ProcessBuilder(..).start()`` (or ``.start()``
    on a name declared ``ProcessBuilder``) and ``Runtime.getRuntime().exec(..)``
    (or ``.exec(..)`` on a name declared ``Runtime``); and a ``var`` local bound
    to one of those, one hop back. A ``start()`` / ``exec(..)`` on anything else
    -- a ``Thread``, a project class -- proves nothing.
    """
    if node.type == "identifier":
        name = _node_text(node, source)
        if _java_declared_type_of(node, source, name) == "Process":
            return True
        if hops <= 0:
            return False
        bound = _java_last_binding(node, source, name)
        return bound is not None and _java_is_process(bound, source, hops - 1)
    if node.type != "method_invocation":
        return False
    method = node.child_by_field_name("name")
    obj = node.child_by_field_name("object")
    if method is None or obj is None:
        return False
    method_name = _node_text(method, source)
    if method_name == "start":
        if obj.type == "object_creation_expression":
            return _java_object_creation_type(obj, source) == "ProcessBuilder"
        return obj.type == "identifier" and _java_declared_type_of(
            obj, source, _node_text(obj, source),
        ) == "ProcessBuilder"
    if method_name == "exec":
        if _node_text(obj, source).replace(" ", "") in (
            "Runtime.getRuntime()", "java.lang.Runtime.getRuntime()",
        ):
            return True
        return obj.type == "identifier" and _java_declared_type_of(
            obj, source, _node_text(obj, source),
        ) == "Runtime"
    return False


def _java_stream_kind_of(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """``io_target_kind`` for an expression that PRODUCES a readable stream.

    Unwraps the decorator chain until a constructor NAMES the target -- or, for
    a child process's output, until the chain reaches ``getInputStream()`` /
    ``getErrorStream()`` on a provable ``Process`` (``pipe``, WI-kanor). Anything
    not provable abstains: INV-zumin's rule is one answer per call site or none,
    and this direction selects a MINTING boundary (``ipc_recv`` over ``fs_read``),
    so abstention is the only safe default.

    ``net_stream`` IS NEVER RETURNED, and that is a correctness requirement
    rather than an omission. ``_narrow_by_target_kind`` keeps only rows whose
    boundary equals the resolved one, so stamping a kind java.yaml has no row for
    would empty the candidate list and DELETE the classification -- a removal,
    which is the direction that loses findings silently.
    """
    current: Optional["tree_sitter.Node"] = node
    for _ in range(_JAVA_STREAM_UNWRAP_BUDGET):
        if current is None:
            return None
        text = _node_text(current, source).strip()
        if text in _JAVA_STD_STREAM_EXPRS:
            return "std_stream"
        if current.type == "identifier":
            # ONE more binding hop, taken AT THIS NODE'S LINE so a rebinding
            # between the wrapper and the read is not misread as the origin.
            current = _java_last_binding(current, source, text)
            continue
        if current.type == "method_invocation":
            # ``p.getInputStream()`` on a Process is the pipe the CHILD
            # writes (ADR-0049 ruling 1: the read through it returns bytes
            # the far side chose). Any other accessor -- a socket's
            # ``getInputStream`` included -- abstains.
            accessor = current.child_by_field_name("name")
            owner = current.child_by_field_name("object")
            if (
                accessor is not None
                and owner is not None
                and _node_text(accessor, source) in _JAVA_PROCESS_READ_STREAMS
                and _java_is_process(owner, source)
            ):
                return "pipe"
            return None
        if current.type != "object_creation_expression":
            return None
        type_name = _java_object_creation_type(current, source)
        if type_name in _JAVA_PATH_STREAM_TYPES:
            return "host_path"
        if type_name in _JAVA_MEMORY_STREAM_TYPES:
            return "in_memory"
        if type_name not in _JAVA_STREAM_WRAPPER_TYPES:
            return None
        args = current.child_by_field_name("arguments")
        if args is None:  # pragma: no cover - a creation always fields arguments
            return None
        actual = [c for c in args.children if c.is_named]
        if not actual:
            return None
        current = actual[0]
    return None


def _java_receiver_stream_kind(
    node: "tree_sitter.Node", source: bytes, receiver: str,
) -> Optional[str]:
    """``io_target_kind`` for a read whose RECEIVER was bound to a stream.

    The bytes cross at ``in.readLine()``, on a receiver whose declared type puts
    the edge in the ``java.io.BufferedReader`` slot; the constructor that chose
    the stream transferred nothing (ADR-0049) and, in java, emits no call edge at
    all. So the boundary has to be recovered from the receiver's binding, which
    is what this does.
    """
    binding = _java_last_binding(node, source, receiver)
    if binding is None:
        return None
    return _java_stream_kind_of(binding, source)


def _qualify_receiver_type(
    type_name: str,
    imports: dict[str, str],
    wildcard_imports: list[str] | None,
    class_symbols: dict[str, Symbol],
    project_class_names: frozenset[str],
) -> str | None:
    """The module slot a receiver's TYPE names, or ``None`` when the file gives no path.

    INV-vugon / ADR-0051: the slot carries the static owner path of the
    called method -- the type that declares it -- and only a path the source
    actually establishes:

    - an imported simple name → its import (``Connection`` → ``java.sql.Connection``);
    - an inline package path → itself (``java.sql.Connection``), by the same
      spelling test :func:`_fully_qualified_type_reference` applies to receivers;
    - a nested type on an imported outer (``Map.Entry`` → ``java.util.Map.Entry``);
    - a bare name in :data:`_JAVA_LANG_TYPES` → ``java.lang.<name>`` (JLS 7.3;
      a single-type import shadows it and is handled first, an on-demand
      import cannot shadow it -- JLS 6.4.1);
    - any other bare name, when the file has wildcard imports → the comma-joined
      disjunction of those packages, the INV-hahak "ANY" contract the static
      receiver slot already uses.

    A project class is left alone: it is not a module, and the Tier-2
    ``inherited_calls`` linker resolves it from ``receiver_type_hint``. An
    unqualifiable name is left alone rather than written in bare -- a simple
    name in the module slot asserts a module that does not exist (INV-fazim)
    -- and, unlike :func:`_wildcard_candidate_slot`, it is NOT sent to
    ``java.lang`` on the strength of being capitalised: that slot serves a
    static receiver the source spelled as a type, this one a declared type the
    source may have forgotten to import.

    A community type token (``library_signatures.is_community_token``) is the
    whole path of the library type it stands for, and names itself.
    """
    if is_community_token(type_name):
        return type_name
    if type_name in imports:
        return imports[type_name]
    if "." in type_name:
        if _fully_qualified_type_reference(type_name) is not None:
            return type_name
        outer, _, inner = type_name.partition(".")
        if outer in imports:
            return f"{imports[outer]}.{inner}"
        return None
    if type_name in class_symbols or type_name in project_class_names:
        return None
    if type_name in _JAVA_LANG_TYPES:
        return f"{_IMPLICIT_IMPORT_PACKAGE}.{type_name}"
    if wildcard_imports:
        return ",".join(f"{package}.{type_name}" for package in wildcard_imports)
    return None


def _inherited_field_module(
    current_class_id: str,
    field_name: str,
    class_parents: dict[str, str],
    class_fields: dict[str, dict[str, str]],
    class_symbols: dict[str, Symbol],
    sym_file_imports: dict[str, dict[str, str]] | None,
    project_class_names: frozenset[str],
    depth_cap: int = 8,
) -> str | None:
    """The qualified LIBRARY type of ``field_name`` declared in an ancestor of a class.

    INV-vugon. Walks ``class_parents`` (child class symbol ID -> parent class
    symbol ID) from ``current_class_id`` up to ``depth_cap`` with a cycle
    guard and returns the first ancestor's declared type for the field
    (``class_fields`` is keyed by class symbol ID too), qualified through THAT
    ancestor's file imports (``sym_file_imports``, keyed by symbol id).
    ``None`` when no ancestor declares it, when the type is a project class
    (the Tier-2 ``inherited_calls`` linker resolves those from
    ``inherited_field_receiver``), or when the declaring file gives no path.

    Every key is a symbol ID, never the class's dotted name. That name has
    no package: keyed by it, ``a.Foo`` and ``b.Foo`` would share one chain
    entry and one field table, and a field inherited from ``y.Base`` could
    be typed from ``x.Base`` (WI-gikuk). ``class_symbols`` (by name) is read
    only to ask whether a TYPE name is a project class.
    """
    seen: set[str] = set()
    cls = current_class_id
    for _ in range(depth_cap):
        parent = class_parents.get(cls)
        if parent is None or parent in seen:
            return None
        seen.add(parent)
        field_type = class_fields.get(parent, {}).get(field_name)
        if field_type is not None:
            if field_type in class_symbols or field_type in project_class_names:
                return None
            return _qualify_receiver_type(
                field_type, (sym_file_imports or {}).get(parent, {}), None,
                class_symbols, project_class_names,
            )
        cls = parent
    return None


def _registry_lookup(
    registry: dict[str, str], owner_slot: str, method_name: str,
) -> str | None:
    """``registry["<owner>.<method>"]`` over each disjunct of ``owner_slot``.

    WI-gajuh. The owner slot may be a comma-joined disjunction (the wildcard /
    ``java.lang`` shape); the first disjunct with a row wins.
    """
    for owner in owner_slot.split(","):
        hit = registry.get(f"{owner}.{method_name}")
        if hit is not None:
            return hit
    return None


def _extract_wildcard_imports(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> list[str]:
    """Extract wildcard-import packages: ``import java.util.*;`` → ``"java.util"`` (WI-tuhok).

    Tree-sitter-java represents ``import java.util.*;`` as an
    ``import_declaration`` whose children include a ``scoped_identifier``
    (the package path ``java.util``) and a sibling ``asterisk`` child.
    The package's class set is implicit (any capitalised bare name
    introduced by the file may originate from this package), so we keep
    insertion order in a list; a bare class receiver resolved through
    wildcards gets every wildcard package plus ``java.lang`` as a
    comma-joined disjunction (:func:`_wildcard_candidate_slot`).

    Static wildcards (``import static java.util.Arrays.*;``) are
    intentionally excluded — they introduce **methods** into scope, not
    class names, and belong to the static-import resolver (WI-hudud).
    """
    wildcards: list[str] = []
    for node in iter_tree(tree.root_node):
        if node.type != "import_declaration":
            continue
        if any(c.type == "static" for c in node.children):
            # Static wildcard imports introduce methods, not classes.
            continue
        if not any(c.type == "asterisk" for c in node.children):
            continue
        for child in node.children:
            if child.type == "scoped_identifier":
                wildcards.append(_node_text(child, source))
                break
    return wildcards


def _java_import_scope(tree: "tree_sitter.Tree", source: bytes) -> ImportScope:
    """The file's imports as the table the shared call resolution reads
    (ADR-0064, piece b): which declaration a name written in this file means
    is decided there, by the declared-name rule (``type_visibility``).

    - ``import a.b.Foo;`` names one declaration: ``add_named("a.b", "Foo")``.
    - ``import a.b.*;`` brings every type of a package: ``add_open_wildcard``.
    - ``import static a.b.Util.helper;`` brings the static members named
      ``helper`` of ``a.b.Util``, a static nested type among them (JLS 7.5.3):
      ``add_named("a.b.Util", "helper")``: a bare call ``helper()`` means
      that method, a type written ``helper`` that nested type.
    - ``import static a.b.Util.*;`` brings Util's static members, its static
      nested types among them: ``add_open_wildcard("a.b.Util")``.

    The file's package is the table's ``own_namespace``: Java packages do not
    nest (JLS 7.1), so a name is looked for in the caller's enclosing types
    and its own package, never in a parent package. Not recorded:
    ``java.lang``, imported into every file (JLS 7.3) and declared
    nowhere in a repository; ``import Foo;``, a type of the unnamed package,
    which a file of a named package cannot import (JLS 7.5). Java has no
    import aliases. Imports stand at the top of a compilation unit only, so
    the root's children are all that is read.
    """
    scope = ImportScope(own_namespace=_extract_java_package(tree.root_node, source) or "")
    for node in tree.root_node.children:
        if node.type != "import_declaration":
            continue
        written = next(
            (c for c in node.children if c.type in ("scoped_identifier", "identifier")), None,
        )
        if written is None:  # pragma: no cover - the grammar always names what is imported
            continue
        path = _node_text(written, source)
        if any(c.type == "asterisk" for c in node.children):
            # ``import util.*;``: a one-segment package is an identifier.
            scope.add_open_wildcard(path)
        elif written.type == "identifier":
            continue
        else:
            module, _, name = path.rpartition(".")
            scope.add_named(module=module, name=name)
    return scope


def _extract_import_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    run: AnalysisRun,
) -> list[Edge]:
    """Emit one ``imports`` edge per Java ``import`` declaration (INV-gojit).

    Name resolution consumes import declarations separately
    (:func:`_extract_imports` and siblings build simple-name → FQN dicts);
    this surfaces each declaration as a graph edge, as every mainstream
    analyzer does: a file → external-ref ``imports`` edge with a structured
    :class:`ExternalRef` (``dst_ref`` populated per ADR-0037).

    The module slot carries the **full import specifier** — a Java ``import``
    names a fully-qualified TYPE or static member, not a package, so the
    specifier as written IS the module path (at parity with Go/C#, whose
    import edges also carry the full import path). This matters downstream:
    ``refine_frameworks`` prefix-matches import modules against framework
    patterns, and the full path resolves both package-level patterns
    (``org.springframework.boot`` ← ``import org.springframework.boot.X``)
    and type-level patterns (``android.app.activity`` ← exact). The simple
    ``name`` is the last dotted segment.

    - regular   ``import com.example.Foo;``     → module ``com.example.Foo``,  name ``Foo``
    - static    ``import static a.b.C.member;`` → module ``a.b.C.member``,     name ``member``
    - wildcard  ``import a.b.*;``               → module ``a.b``,              name ``*``

    Static declarations carry the registered ``import_static`` evidence type;
    all others carry ``import_declaration``. Confidence matches the sibling
    analyzers (0.95). The ``src`` is the :func:`make_file_id` file node,
    backstopped by the WI-ramuv dangling-endpoint file-symbol synthesizer.
    """
    edges: list[Edge] = []
    file_id = make_file_id("java", str(file_path))
    for node in iter_tree(tree.root_node):
        if node.type != "import_declaration":
            continue
        scoped = next(
            (c for c in node.children if c.type == "scoped_identifier"), None
        )
        if scoped is None:
            continue  # pragma: no cover - well-formed imports always have one
        full_name = _node_text(scoped, source)
        is_static = any(c.type == "static" for c in node.children)
        is_wildcard = any(c.type == "asterisk" for c in node.children)
        # The import specifier itself is the module path (full FQN); for a
        # wildcard the scoped path is the package and the member is ``*``.
        module_path = full_name
        name = "*" if is_wildcard else full_name.rpartition(".")[2]
        edges.append(Edge.create(
            src=file_id,
            dst=f"java:{module_path}:0-0:{name}:symbol",
            edge_type="imports",
            line=node.start_point[0] + 1,
            evidence_type="import_static" if is_static else "import_declaration",
            confidence=0.95,
            dst_ref=ExternalRef(
                lang="java", module_path=module_path, name=name,
            ),
            origin=PASS_ID,
            origin_run_id=run.execution_id,
        ))
    return edges


def _get_class_ancestors(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Walk up the tree to find enclosing class/interface/enum names.

    Returns a list of class names from outermost to innermost (excluding current node).
    Used to build qualified names for nested types without recursion.
    """
    ancestors: list[str] = []
    current = node.parent
    while current is not None:
        if current.type in _JAVA_NAMED_TYPE_NODES:
            name = _get_class_name(current, source)
            if name:
                ancestors.append(name)
        current = current.parent
    # Reverse because we walked from inner to outer
    return list(reversed(ancestors))


def _java_member_ancestors(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The named types a method's name is dotted under: those of
    :func:`_get_class_ancestors`, and for an annotation type's element the
    annotation type it belongs to, innermost (``Ann.v``; WI-sikab).

    The annotation type is added for its elements only: it is no ancestor to
    :func:`_get_class_ancestors` (see :data:`_JAVA_ANNOTATED_TYPE_DECLARATIONS`).
    """
    ancestors = _get_class_ancestors(node, source)
    owner = _java_element_owner(node, source)
    return ancestors + [owner] if owner is not None else ancestors


def _java_element_owner(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The name of the annotation type declaring ``node`` when ``node`` is an
    element of one (``int v();`` in ``@interface Ann { ... }`` is ``Ann``),
    else None."""
    body = node.parent
    if node.type != _JAVA_ANNOTATION_ELEMENT or body is None or body.parent is None:
        return None
    return _get_class_name(body.parent, source)


def _java_callable_hashed(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The normalized signature a method's or constructor's typed stable_id
    hashes: its signature text (a compact constructor's read off its record's
    components) through :func:`normalize_java_signature`, its own type
    parameters by position. The one reader for the symbol's id and for its
    label in the scope chain (:func:`_java_callable_label`), so the two
    cannot disagree."""
    signature = _extract_java_signature(
        _java_signature_node(node), source,
        is_constructor=node.type in _JAVA_CONSTRUCTOR_NODES,
    )
    return normalize_with_type_parameters(
        normalize_java_signature, signature, node, source)


def _java_callable_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """A method's or constructor's label in the scope chain: its name and
    its hashed signature, canonically spaced (``o(int)int``, ``A(String)``).

    A name alone is shared by every overload, so with it anonymous and local
    classes declared in ``o(int)`` and in ``o(String)`` would tie with their
    members (WI-hamuk). A callable whose hashed text is ``()`` (``void m()``,
    ``A()``) keeps its bare name, so what it declares hashes as under a
    name-only label; a name followed by ``(`` is never a bare name, so the two
    spellings cannot meet.
    """
    name = _get_method_name(node, source)
    if name is None:  # pragma: no cover - a declaration always names itself
        return None
    text = layout_free(_java_callable_hashed(node, source) or "", separators=True)
    return name if text in ("", "()") else name + text


def _java_anonymous_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """An anonymous class's label in the scope chain: ``new`` and the type it
    instantiates as written, each name through the file's imports
    (:func:`_java_type_names`), canonically spaced (``new Builder<String>``);
    ``None`` for an ``object_creation_expression`` without a body."""
    if not any(c.type == "class_body" for c in node.children):
        return None
    type_node = node.child_by_field_name("type")
    if type_node is None:  # pragma: no cover - a creation always names its type
        return None
    return "new " + layout_free(canonical_type_names(_node_text(type_node, source)))


#: The scope label of each branch arm (decision C1), by the arm's keyword: an
#: ``if`` statement's ``consequence`` and ``alternative`` fields, a ``try``
#: statement's ``body`` field, and the clause nodes themselves. No Java name
#: is a keyword, so none of these meets a type's, a member's or a variable's
#: label.
_JAVA_IF_ARM_LABELS: dict[str, str] = {"consequence": "if", "alternative": "else"}
_JAVA_TRY_STATEMENTS: frozenset[str] = frozenset({"try_statement", "try_with_resources_statement"})
_JAVA_CLAUSE_LABELS: dict[str, str] = {"catch_clause": "catch", "finally_clause": "finally"}
#: A block statement directly inside another block is a plain block, ``{}``;
#: a method's, constructor's, lambda's or initializer's own body is not one.
_JAVA_PLAIN_BLOCK_PARENTS: frozenset[str] = frozenset({"block", "constructor_body"})
_JAVA_PLAIN_BLOCK_LABEL = "{}"


def _java_branch_arm_label(n: "tree_sitter.Node") -> Optional[str]:
    """The keyword label of ``n`` when it is a branch arm (decision C1), else
    None: ``if`` / ``else`` for an ``if`` statement's two arms (braced or
    not: an anonymous class in a braceless arm is scoped by it too), ``try``
    for a ``try`` block, ``catch`` / ``finally`` for those clauses, ``{}`` for
    a plain block statement. Read off the node's place in the tree only."""
    clause = _JAVA_CLAUSE_LABELS.get(n.type)
    if clause is not None:
        return clause
    parent = n.parent
    if parent is None:
        return None  # the file's root node
    if parent.type == "if_statement":
        for field, label in _JAVA_IF_ARM_LABELS.items():
            if parent.child_by_field_name(field) == n:
                return label
        return None
    if parent.type in _JAVA_TRY_STATEMENTS:
        return "try" if parent.child_by_field_name("body") == n else None
    if n.type == "block" and parent.type in _JAVA_PLAIN_BLOCK_PARENTS:
        return _JAVA_PLAIN_BLOCK_LABEL
    return None


#: The scope label of a ``static {}`` initializer. It meets no other label:
#: a type, a field or a method is named by an identifier, an anonymous class
#: by ``new`` and a type, a branch arm by its keyword or by ``{}`` alone
#: (history: WI-nivap).
_JAVA_STATIC_INITIALIZER_LABEL = "static {}"


def _java_hash_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The scopes enclosing ``node``, outermost first (INV-fabih): types,
    methods and constructors, the field or variable an initializer binds,
    an anonymous class, an enum constant's body, a ``static {}`` initializer
    and a branch arm.

    What a Java stable_id hashes. :func:`_get_class_ancestors` (the emitted
    name's chain) skips methods, so a local class ``Inner`` in methods ``a``
    and ``b`` -- or an anonymous class's ``run`` in two methods -- share
    ``N.Inner`` with their members; hashing the method chain keeps them from
    tying, and keeps deleting one method from moving the other's ids. For
    every symbol not inside a method body, an initializer or an enum
    constant's body the two chains are equal.

    Labels (history: WI-hamuk, WI-nivap):

    - a type by its name; a method or constructor by
      :func:`_java_callable_label` (name and hashed signature, so two
      overloads differ); a ``variable_declarator`` (a field or a local) by the
      name it binds; an anonymous class by :func:`_java_anonymous_label`; an
      enum constant by its name. Without the signature, declarator,
      anonymous-class and enum-constant labels, ``build`` of
      ``A = new Builder<String>() {...}`` and of
      ``B = new Builder<String>() {...}``, ``run`` of ``new Runnable() {...}``
      and of ``new Thread() {...}`` in one method, and ``apply`` of
      ``PLUS { ... }`` and ``MINUS { ... }`` would tie (split only by
      occurrence order). Two anonymous classes of one type that bind no name
      in one scope (``submit(new Runnable() {...})`` twice) do share a chain.
    - a ``static {}`` initializer by :data:`_JAVA_STATIC_INITIALIZER_LABEL`:
      ``static`` is a declared fact, and without it what a static and an
      instance initializer declare (an anonymous class bound to ``r`` in
      each, a local class ``L`` in each) would tie. An instance ``{}``
      initializer has no keyword and is unlabelled, so what it declares
      hashes as if the initializer were absent; two static initializers
      declaring the same thing tie.
    - a branch arm by its keyword alone (:func:`_java_branch_arm_label`,
      decision C1): an ``if`` statement's consequence ``if`` and its
      alternative ``else``, a ``try`` block ``try``, a ``catch`` clause
      ``catch``, a ``finally`` clause ``finally``, and a plain block
      statement ``{}``, so same-named local classes in the ``if`` and
      ``else`` blocks of one method, and their members, do not tie. The
      condition, the caught type and an ordinal are never hashed, so two
      ``catch`` clauses of one ``try`` declaring the same thing tie. A loop,
      a ``switch``, a ``synchronized`` block and a lambda body (a closure)
      are no label: decision C1 names none of them.
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if n.type in _JAVA_NAMED_TYPE_NODES:
            return _get_class_name(n, source)
        if n.type == "method_declaration" or n.type in _JAVA_CONSTRUCTOR_NODES:
            return _java_callable_label(n, source)
        if n.type == "object_creation_expression":
            return _java_anonymous_label(n, source)
        if n.type in ("variable_declarator", "enum_constant"):
            name_node = n.child_by_field_name("name")
            return _node_text(name_node, source) if name_node is not None else None
        if n.type == "static_initializer":
            return _JAVA_STATIC_INITIALIZER_LABEL
        return _java_branch_arm_label(n)
    # An annotation type's element is scoped by its annotation type, which
    # labels nothing else (:data:`_JAVA_ANNOTATED_TYPE_DECLARATIONS`).
    owner = _java_element_owner(node, source)
    chain = ancestor_labels(node, label)
    return chain + [owner] if owner is not None else chain


def _java_type_stable_id(
    kind: str, name: str, ancestors: list[str], hash_scope: list[str],
    file_path: Path, repo_root: Optional[Path],
) -> Optional[StableId]:
    """A Java type's stable_id (INV-fabih; see :func:`_java_hash_scope`).

    A class, interface or enum outside any method body keeps the backstop's
    table value over its dotted name (None here: the backstop stamps it); one
    inside a method (a local type) mints that table formula over the method
    chain too. A ``record`` is no table kind, so the backstop would give it the
    FLOOR key, which two local records of one name share; every record instead
    mints the ADR-0035 producer formula over its full chain.
    """
    path = str(file_path.relative_to(repo_root)) if repo_root is not None else str(file_path)
    if kind == "record":
        return scoped_stable_id(kind="record", lang="java", path=path, name=name, scope=hash_scope)
    if hash_scope == ancestors:
        return None
    return scoped_table_stable_id(
        kind=kind, lang="java", path=path, name=".".join((*hash_scope, name)),
    )



def _get_parent_class_base_classes(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Get base classes of the immediate parent class/interface containing this node.

    Walks up the tree to find the first enclosing class/interface declaration,
    then extracts its base classes (extends/implements).

    This is used to enrich method metadata with parent class inheritance info,
    enabling framework patterns to match methods by their parent class's base classes
    (e.g., matching onCreate() in classes that extend Activity).

    Args:
        node: The node to start from (typically a method_declaration).
        source: The source code bytes.

    Returns:
        List of base class names, or empty list if no parent class or no base classes.
    """
    current = node.parent
    while current is not None:
        if current.type in (
            "class_declaration", "interface_declaration", "record_declaration",
            "annotation_type_declaration",
        ):
            return _extract_base_classes(current, source)
        current = current.parent
    return []  # pragma: no cover - defensive: methods always inside a class in valid Java


def _java_value_to_python(
    node: "tree_sitter.Node", source: bytes
) -> str | int | float | bool | list | None:
    """Convert a Java tree-sitter AST node to a Python value representation.

    Handles strings, numbers, booleans, and identifiers.
    Returns the value or a string representation for identifiers.
    """
    if node.type == "string_literal":
        # Strip quotes from string literals
        text = _node_text(node, source)
        return text.strip('"')
    elif node.type in ("decimal_integer_literal", "hex_integer_literal"):
        text = _node_text(node, source)
        try:
            if text.startswith("0x") or text.startswith("0X"):
                return int(text, 16)
            return int(text)
        except ValueError:  # pragma: no cover
            return text
    elif node.type in ("decimal_floating_point_literal",):
        text = _node_text(node, source)
        try:
            return float(text.rstrip("fFdD"))
        except ValueError:  # pragma: no cover
            return text
    elif node.type in ("true", "false"):
        return node.type == "true"
    elif node.type == "identifier":
        return _node_text(node, source)
    elif node.type == "field_access":
        # Handle Enum.VALUE or Class.constant
        return _node_text(node, source)
    elif node.type in ("array_initializer", "element_value_array_initializer"):
        # Handle array values: {value1, value2}
        result = []
        for child in node.children:
            if child.type not in ("{", "}", ","):
                result.append(_java_value_to_python(child, source))
        return result
    # For other types, return the text representation
    return _node_text(node, source)  # pragma: no cover


def _extract_annotation_info(
    annotation_node: "tree_sitter.Node", source: bytes
) -> dict[str, object]:
    """Extract full annotation information including arguments.

    Returns a dict with:
    - name: annotation name (e.g., "Entity", "Table")
    - args: list of positional arguments (string values without names)
    - kwargs: dict of keyword arguments (name=value pairs)
    """
    name = ""
    args: list[object] = []
    kwargs: dict[str, object] = {}

    for child in annotation_node.children:
        if child.type == "identifier":
            name = _node_text(child, source)
        elif child.type == "annotation_argument_list":
            for arg_child in child.children:
                if arg_child.type == "element_value_pair":
                    # Named argument: @Annotation(key = value)
                    key = None
                    value = None
                    found_key = False
                    for pair_child in arg_child.children:
                        if pair_child.type == "identifier" and not found_key:
                            key = _node_text(pair_child, source)
                            found_key = True
                        elif pair_child.type not in ("=", "identifier") or found_key:
                            if pair_child.type != "=":
                                value = _java_value_to_python(pair_child, source)
                    if key and value is not None:
                        kwargs[key] = value
                elif arg_child.type not in ("(", ")", ","):
                    # Positional argument: @Annotation("value"),
                    # @Annotation(CONSTANT), @Annotation("a" + "b")
                    args.append(_java_value_to_python(arg_child, source))

    return {"name": name, "args": args, "kwargs": kwargs}


def _extract_annotations(
    node: "tree_sitter.Node", source: bytes
) -> list[dict[str, object]]:
    """Extract all annotations from a Java node (class, interface, method, etc).

    Annotations appear in a 'modifiers' child node.

    Returns list of annotation info dicts: [{"name": str, "args": list, "kwargs": dict}]
    """
    decorators: list[dict[str, object]] = []

    for child in node.children:
        if child.type == "modifiers":
            for mod_child in child.children:
                if mod_child.type in ("annotation", "marker_annotation"):
                    dec_info = _extract_annotation_info(mod_child, source)
                    if dec_info["name"]:
                        decorators.append(dec_info)

    return decorators


def _extract_base_classes(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Extract base classes/interfaces from a Java class or interface declaration.

    Handles:
    - extends clause: class Foo extends Bar
    - implements clause: class Foo implements IBar, IBaz
    - interface extends: interface Foo extends IBar, IBaz
    - generic types: class Foo extends Bar<T>

    Returns list of base class/interface names.
    """
    base_classes: list[str] = []

    for child in node.children:
        if child.type == "superclass":
            # extends clause for classes
            for super_child in child.children:
                if super_child.type == "type_identifier":
                    base_classes.append(_node_text(super_child, source))
                elif super_child.type == "generic_type":
                    base_classes.append(_node_text(super_child, source))
        elif child.type == "super_interfaces":
            # implements clause for classes
            for iface_child in child.children:
                if iface_child.type == "type_list":
                    for type_child in iface_child.children:
                        if type_child.type == "type_identifier":
                            base_classes.append(_node_text(type_child, source))
                        elif type_child.type == "generic_type":
                            base_classes.append(_node_text(type_child, source))
        elif child.type == "extends_interfaces":
            # extends clause for interfaces
            for ext_child in child.children:
                if ext_child.type == "type_list":
                    for type_child in ext_child.children:
                        if type_child.type == "type_identifier":
                            base_classes.append(_node_text(type_child, source))
                        elif type_child.type == "generic_type":
                            base_classes.append(_node_text(type_child, source))

    return base_classes


def _java_field_symbol(
    field_name: str,
    span_node: "tree_sitter.Node",
    ancestors: list[str],
    field_type: Optional[str],
    modifiers: list[str],
    decorators: list[dict[str, object]],
    is_exported: bool,
    package_name: Optional[str],
    file_stable_id: str,
    file_path: Path,
    run: AnalysisRun,
    hash_scope: Optional[list[str]] = None,
) -> Symbol:
    """One ``kind="field"`` Symbol, for a declared field or a record component.

    ``hash_scope`` is the chain the stable_id hashes when it is not
    ``ancestors`` (a field of a local class; :func:`_java_hash_scope`).

    Class-scoped canonical identity (name + qualified_name + file fold):
    same-named fields in different classes/files stay distinct even when the
    type slot is empty. ``decorators`` is copied, because ``@Foo int a, b;``
    must not alias one list across both fields. The type is hashed as
    written, each name through the file's imports (:func:`_java_type_names`).
    """
    full_name = f"{'.'.join(ancestors)}.{field_name}"
    span = Span(
        start_line=span_node.start_point[0] + 1,
        end_line=span_node.end_point[0] + 1,
        start_col=span_node.start_point[1],
        end_col=span_node.end_point[1],
    )
    qualified_name = _make_java_qualified_name(package_name, ancestors, field_name)
    return Symbol(
        id=_make_symbol_id(str(file_path), span.start_line, span.end_line, full_name, "field"),
        name=full_name,
        kind="field",
        language="java",
        path=str(file_path),
        span=span,
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        meta={"decorators": list(decorators)} if decorators else None,
        stable_id=make_typed_stable_id(
            "field", canonical_type_names(field_type or ""),
            visibility_from_modifiers(modifiers),
            name=field_name,
            qualified_name=(
                qualified_name if hash_scope is None
                else _make_java_qualified_name(package_name, hash_scope, field_name)
            ),
            file_stable_id=file_stable_id,
        ),
        signature=field_type,
        modifiers=modifiers,
        is_exported=is_exported,
        qualified_name=qualified_name,
        line_span=span.end_line - span.start_line + 1,
    )


#: The node types that declare a type name in a Java file.
_JAVA_TYPE_DECLARATION_NODES: frozenset[str] = _JAVA_NAMED_TYPE_NODES | {
    "annotation_type_declaration",
}


def _java_type_names(tree: "tree_sitter.Tree", source: bytes) -> FileTypeNames:
    """What the file's imports make a type name mean (WI-palus).

    Bound: each single-type import (``import java.util.List;`` binds ``List``,
    :func:`_extract_imports`). A type-import-on-demand (``import java.util.*;``)
    binds nothing, and neither does a static import (it imports members).
    Defaults: ``java.lang`` (JLS 7.3), through the closed list
    :data:`jvm_implicit_imports.JAVA_LANG_TYPES`, so ``java.lang.String`` is
    hashed as ``String``. Declared: every type the file declares, which keeps
    its name. :func:`_extract_symbols` hashes the file's types through this.
    """
    declared = {
        name for node in iter_tree(tree.root_node)
        if node.type in _JAVA_TYPE_DECLARATION_NODES
        and (name := _get_class_name(node, source))
    }
    return file_type_names(
        _extract_imports(tree, source).items(), declared=declared,
        defaults=java_lang_default_spellings(),
    )


def _extract_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    run: AnalysisRun,
    repo_root: Optional[Path] = None,
) -> list[Symbol]:
    """Extract symbols from a parsed Java tree (pass 1), each hashed type
    written through the file's imports (:func:`_java_type_names`).

    Two overloads or constructors on one line are two symbols with one
    location id: the later takes its ``@<column>`` (ADR-0036 Ruling 1), here,
    before the edge pass reads an id off a symbol."""
    with resolving_type_names(_java_type_names(tree, source)):
        symbols = _extract_file_symbols(tree, source, file_path, run, repo_root)
    distinguish_same_line_ids(symbols)
    return symbols


def _extract_file_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    run: AnalysisRun,
    repo_root: Optional[Path] = None,
) -> list[Symbol]:
    """Extract symbols from a parsed Java tree (pass 1).

    Uses iterative traversal to avoid RecursionError on deeply nested code.

    When ``repo_root`` is provided, the file-identity anchor is folded into
    each method/constructor's typed stable_id ``containing_stable_id`` slot so
    two symbols sharing ``(kind, name, qualified_name)`` in DIFFERENT files hash
    distinctly (WI-bokab). The anchor MUST be derived from the repo-relative
    path (``file_path`` here is the ABSOLUTE path yielded by
    ``find_java_files`` — folding it would make the stable_id
    location-dependent). When ``repo_root`` is ``None`` (the single-file
    ``_analyze_java_file`` test helper, which has no repo_root in scope) the
    anchor is empty and the fold is a no-op, since ``make_typed_stable_id``
    only folds a non-empty anchor.
    """
    symbols: list[Symbol] = []
    package_name = _extract_java_package(tree.root_node, source)

    # File-identity anchor for this file's symbols (WI-bokab). Byte-matches
    # the file node's own stable_id (``populate_kind_stable_ids`` →
    # ``make_file_stable_id("java", <normalized repo-relative path>)``), so a
    # child symbol's anchor resolves to its declaring file. Computed once and
    # reused across every make_typed_stable_id call below.
    file_stable_id = ""
    if repo_root is not None:
        try:
            rel_path = str(file_path.relative_to(repo_root))
            file_stable_id = make_file_stable_id("java", normalize_path(rel_path))
        except ValueError:  # pragma: no cover - defensive: file always under repo_root
            pass

    for node in iter_tree(tree.root_node):
        # Class, interface and record declarations: one shape, three kinds.
        if node.type in _JAVA_ANNOTATED_TYPE_DECLARATIONS:
            name = _get_class_name(node, source)
            if name:
                type_kind = _JAVA_ANNOTATED_TYPE_DECLARATIONS[node.type]
                ancestors = _get_class_ancestors(node, source)
                full_name = ".".join(ancestors + [name]) if ancestors else name
                span = Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )

                # Extract annotations and base class metadata
                meta: dict[str, object] | None = None
                decorators = _extract_annotations(node, source)
                base_classes = _extract_base_classes(node, source)
                if decorators or base_classes:
                    meta = {}
                    if decorators:
                        meta["decorators"] = decorators
                    if base_classes:
                        meta["base_classes"] = base_classes

                modifiers = _extract_modifiers(node, source)
                hash_scope = _java_hash_scope(node, source)
                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, full_name, type_kind),
                    stable_id=_java_type_stable_id(
                        type_kind, name, ancestors, hash_scope, file_path, repo_root,
                    ),
                    name=full_name,
                    kind=type_kind,
                    language="java",
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta=meta,
                    modifiers=modifiers,
                    shape_id=_java_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    is_exported=_java_is_exported(node, modifiers),
                    qualified_name=_make_java_qualified_name(package_name, ancestors, name),
                )
                symbols.append(symbol)

                # A record's components ARE its fields (each is a private
                # final field; JLS 8.10.3), so they are emitted as the field
                # declarations a class spells out would be (WI-pidos). They
                # are read by the one parameter-list reader, so a varargs
                # component (``String... xs``, a ``spread_parameter``) is a
                # field too, of the array type (JLS 8.10.1: ``String[]``).
                components = (
                    node.child_by_field_name("parameters")
                    if node.type == "record_declaration" else None
                )
                for component in (
                    _java_declared_parameters(components, source) if components else ()
                ):
                    symbols.append(_java_field_symbol(
                        component.name, component.node, ancestors + [name],
                        component.type + "[]" if component.variadic else component.type,
                        ["private", "final"], _extract_annotations(component.node, source),
                        False, package_name, file_stable_id, file_path, run,
                        hash_scope=[*hash_scope, name],
                    ))

        # Enum declarations
        elif node.type == "enum_declaration":
            name = _get_class_name(node, source)
            if name:
                ancestors = _get_class_ancestors(node, source)
                full_name = ".".join(ancestors + [name]) if ancestors else name
                span = Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                modifiers = _extract_modifiers(node, source)
                hash_scope = _java_hash_scope(node, source)
                # ``enum E implements I``: the interfaces, for the inheritance
                # linker (an enum extends nothing else).
                enum_bases = _extract_base_classes(node, source)
                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, full_name, "enum"),
                    stable_id=_java_type_stable_id(
                        "enum", name, ancestors, hash_scope, file_path, repo_root,
                    ),
                    name=full_name,
                    kind="enum",
                    language="java",
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    modifiers=modifiers,
                    shape_id=_java_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    is_exported=_java_is_exported(node, modifiers),
                    qualified_name=_make_java_qualified_name(package_name, ancestors, name),
                    meta={"base_classes": enum_bases} if enum_bases else None,
                )
                symbols.append(symbol)

                # The enum's CONSTANTS. Without them the enum is a container
                # with nothing in it, so the containment linker roots nothing
                # and `slice --reverse` from the enum returns the container
                # alone (WI-duguk).
                #
                # Only DIRECT `enum_constant` children of the `enum_body` are
                # read: the body's other child is `enum_body_declarations`,
                # holding the enum's methods and fields, which keep flowing
                # through their own branches. A constant with arguments
                # (`RED("r")`) carries an argument_list after its identifier and
                # is otherwise the same node.
                enum_body = next(
                    (c for c in node.children if c.type == "enum_body"), None,
                )
                const_ancestors = ancestors + [name]
                for const in enum_body.children if enum_body else ():
                    if const.type != "enum_constant":
                        continue
                    const_name_node = const.child_by_field_name("name")
                    if const_name_node is None:  # pragma: no cover - always named
                        continue
                    const_name = _node_text(const_name_node, source)
                    const_full = f"{'.'.join(const_ancestors)}.{const_name}"
                    const_span = Span(
                        start_line=const.start_point[0] + 1,
                        end_line=const.end_point[0] + 1,
                        start_col=const.start_point[1],
                        end_col=const.end_point[1],
                    )
                    const_qualified = _make_java_qualified_name(
                        package_name, const_ancestors, const_name,
                    )
                    symbols.append(Symbol(
                        id=_make_symbol_id(
                            str(file_path), const_span.start_line,
                            const_span.end_line, const_full, "field",
                        ),
                        name=const_full,
                        kind="field",
                        language="java",
                        path=str(file_path),
                        span=const_span,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        stable_id=make_typed_stable_id(
                            "field", name,
                            visibility_from_modifiers(modifiers),
                            name=const_name,
                            qualified_name=_make_java_qualified_name(
                                package_name, [*hash_scope, name], const_name,
                            ),
                            file_stable_id=file_stable_id,
                        ),
                        # A constant is implicitly `public static final` and is
                        # as reachable as its enum; Java has no per-constant
                        # access modifier.
                        is_exported=_java_is_exported(node, modifiers),
                        qualified_name=const_qualified,
                        line_span=const_span.end_line - const_span.start_line + 1,
                    ))

        # Method declarations, and an annotation type's elements (WI-sikab),
        # which are its methods (JLS 9.6.1).
        elif node.type in ("method_declaration", _JAVA_ANNOTATION_ELEMENT):
            name = _get_method_name(node, source)
            ancestors = _java_member_ancestors(node, source)
            callable_name = java_callable_name(node, source)
            if name and callable_name:
                full_name = callable_name
                span = Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                # Check for native modifier
                is_native = _has_native_modifier(node, source)

                # Extract all modifiers for the modifiers field
                modifiers = _extract_modifiers(node, source)

                # Build meta dict (annotated once, above; annotating it again
                # here would be a mypy no-redef). Every method declares its
                # parameters, the empty list included: an absent key would
                # read as an unknown arity (``overload_arity``).
                meta = {"parameters": _java_parameters(node, source)}

                # Extract all annotations for rich metadata
                # Route detection is handled by YAML patterns (ADR-3aaa v1.0.x)
                decorators = _extract_annotations(node, source)
                if decorators:
                    meta["decorators"] = decorators

                if is_native:
                    meta["is_native"] = True

                # Extract parent class base_classes for lifecycle hook detection (ADR-3aaa v1.1.x)
                # This enables YAML patterns to match methods like onCreate() in Activity subclasses
                parent_base_classes = _get_parent_class_base_classes(node, source)
                if parent_base_classes:
                    meta["parent_base_classes"] = parent_base_classes

                # Extract signature
                signature = _extract_java_signature(node, source, is_constructor=False)

                # The declared return type as written (``_java_return_type``),
                # read by the return-type registry, the JAX-RS
                # subresource-locator chain and the shared call resolution.
                ret_type_name = _java_return_type(node, source)
                if ret_type_name:
                    meta["return_type"] = ret_type_name

                    # When return type is Object, infer concrete type from
                    # "return new X(...)" in the method body.  Common in JAX-RS
                    # subresource locators (keycloak: token() returns Object but
                    # body is "return new TokenEndpoint(...)").
                    if ret_type_name == "Object":
                        inferred = _infer_return_type_from_body(node, source)
                        if inferred:
                            meta["inferred_return_type"] = inferred

                # Typed stable_id (spec §6 typed tier)
                norm_sig = _java_callable_hashed(node, source)
                stable_id = make_typed_stable_id(
                    "method", norm_sig, visibility_from_modifiers(modifiers),
                    name=name,
                    qualified_name=_make_java_qualified_name(
                        package_name, _java_hash_scope(node, source), name,
                    ),
                    file_stable_id=file_stable_id,
                ) if norm_sig else None

                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, full_name, "method"),
                    name=full_name,
                    kind="method",
                    language="java",
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta=meta,
                    stable_id=stable_id,
                    signature=signature,
                    docstring=extract_preceding_doc_comment(node, source, "java"),
                    modifiers=modifiers,
                    shape_id=_java_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    is_exported=_java_is_exported(node, modifiers),
                    qualified_name=_make_java_qualified_name(package_name, ancestors, name),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "java"),
                )
                symbols.append(symbol)

        # Constructor declarations
        elif node.type in _JAVA_CONSTRUCTOR_NODES:
            name = _get_method_name(node, source)
            ancestors = _get_class_ancestors(node, source)
            callable_name = java_callable_name(node, source)
            if name and callable_name:
                full_name = callable_name
                span = Span(
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                )
                # Extract signature (constructors have no return type). A
                # compact constructor's parameters are the record's components,
                # so its signature is read off the record declaration.
                signature = _extract_java_signature(
                    _java_signature_node(node), source, is_constructor=True,
                )

                # Extract modifiers for constructors too
                modifiers = _extract_modifiers(node, source)

                # Typed stable_id (spec §6 typed tier)
                norm_sig = _java_callable_hashed(node, source)
                stable_id = make_typed_stable_id(
                    "constructor", norm_sig, visibility_from_modifiers(modifiers),
                    name=name,
                    qualified_name=_make_java_qualified_name(
                        package_name, _java_hash_scope(node, source), name,
                    ),
                    file_stable_id=file_stable_id,
                ) if norm_sig else None

                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), span.start_line, span.end_line, full_name, "constructor"),
                    name=full_name,
                    kind="constructor",
                    language="java",
                    path=str(file_path),
                    span=span,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={"parameters": _java_parameters(node, source)},
                    stable_id=stable_id,
                    signature=signature,
                    docstring=extract_preceding_doc_comment(node, source, "java"),
                    modifiers=modifiers,
                    shape_id=_java_analyzer.compute_shape_id(node),
                    line_span=span.end_line - span.start_line + 1,
                    is_exported=_java_is_exported(node, modifiers),
                    qualified_name=_make_java_qualified_name(package_name, ancestors, name),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "java"),
                )
                symbols.append(symbol)

        # Class / interface / enum FIELD declarations (WI-jusus). A
        # field_declaration declares one or more fields (`int a, b;`);
        # interface constants parse as a distinct `constant_declaration` node of
        # the same shape (implicitly public static final). Emit a kind="field"
        # Symbol per declarator, mirroring the method branch. Field annotations
        # (Spring @Autowired/@Inject DI, JPA @Column ORM) live in the `modifiers`
        # child and flow through meta["decorators"] into _extract_annotation_edges
        # as decorated_by edges (anchored on the field).
        elif node.type in ("field_declaration", "constant_declaration"):
            ancestors = _get_class_ancestors(node, source)
            if ancestors:
                modifiers = _extract_modifiers(node, source)
                decorators = _extract_annotations(node, source)
                type_node = node.child_by_field_name("type")
                field_type = _node_text(type_node, source) if type_node is not None else None
                for declarator in node.children:
                    if declarator.type != "variable_declarator":
                        continue
                    name_node = declarator.child_by_field_name("name")
                    if name_node is None:
                        continue  # pragma: no cover - a declarator always names a field
                    # `int a[], b;`: dimensions after a name belong to that
                    # field's type alone (a is int[], b is int).
                    dims = declarator.child_by_field_name("dimensions")
                    symbols.append(_java_field_symbol(
                        _node_text(name_node, source), declarator, ancestors,
                        field_type + _node_text(dims, source)
                        if field_type is not None and dims is not None else field_type,
                        modifiers, decorators,
                        # interface constants are implicitly public static final;
                        # class/enum fields export only with an explicit `public`.
                        _java_is_exported(node, modifiers),
                        package_name, file_stable_id, file_path, run,
                        hash_scope=_java_hash_scope(node, source),
                    ))

    return symbols


def _get_enclosing_method(
    node: "tree_sitter.Node",
    file_path: Path,
    symbol_by_position: dict[tuple[str, int, int], Symbol],
) -> Optional[Symbol]:
    """The method or constructor whose body contains ``node``, by POSITION.

    Returns None outside any method. The innermost callable declaration node
    is looked up in the run-wide position index
    (:func:`_java_symbol_declared_by`), so two files, or two classes in one
    file, that declare a same-named method each anchor their own calls
    (WI-gikuk). There is no name fallback: the index holds every symbol the
    run declares, and a name lookup could only pick some other class's twin.
    """
    current = node.parent
    while current is not None:
        if current.type in _JAVA_CALLABLE_NODES:
            return _java_symbol_declared_by(current, file_path, symbol_by_position)
        current = current.parent
    return None


#: Type declarations whose BODY anchors a call that sits in no method or
#: constructor (a static or instance field initialiser, a ``static {}`` or
#: instance initialiser block, a lambda bound to a field; INV-bamij).
_JAVA_TYPE_BODY_NODES: frozenset[str] = _JAVA_NAMED_TYPE_NODES


def _get_enclosing_type_symbol(
    node: "tree_sitter.Node",
    file_path: Path | None,
    symbol_by_position: dict[tuple[str, int, int], Symbol] | None,
) -> Optional[Symbol]:
    """The class / interface / enum / record whose body holds ``node``.

    By position, keyed the way :func:`_get_enclosing_method` keys its position
    index (file path, line, column); a type with no symbol is walked past
    (INV-bamij).
    """
    if not symbol_by_position or file_path is None:
        return None
    current = node.parent
    while current is not None:
        if current.type in _JAVA_TYPE_BODY_NODES:
            sym = _java_symbol_declared_by(current, file_path, symbol_by_position)
            if sym is not None:
                return sym
        current = current.parent
    return None


def _java_symbol_declared_by(
    node: "tree_sitter.Node",
    file_path: Path,
    symbol_by_position: dict[tuple[str, int, int], Symbol],
) -> Optional[Symbol]:
    """The symbol whose declaration node is ``node``, by POSITION (WI-gikuk).

    Java's run-wide twin of core ``symbol_declared_by``: the index is keyed
    ``(path, start_line, start_col)`` across every file, the way
    :func:`_get_enclosing_method` keys it, so one dict serves every file of
    the run. A Java symbol's span starts at its declaration node (annotations
    are inside the node's ``modifiers``), so the node's start IS the key.
    """
    return symbol_by_position.get(
        (str(file_path), node.start_point[0] + 1, node.start_point[1]),
    )


def _java_position_index(
    symbols: Iterable[Symbol],
) -> dict[tuple[str, int, int], Symbol]:
    """``(path, start_line, start_col) -> symbol`` over ``symbols``."""
    return {
        (s.path, s.span.start_line, s.span.start_col): s
        for s in symbols if s.span is not None
    }


def _is_import_class_mismatch(
    type_name: str,
    resolved_sym: "Symbol",
    imports: dict[str, str],
) -> bool:
    """Whether a method found under ``<type_name>.<m>`` belongs to another
    class than the one the file imports under ``type_name``.

    When the run-wide table answers ``Logger.info`` with a project
    ``Logger``'s method but the file imports ``org.slf4j.Logger``, the
    answer is not the file's (INV-finak). Read only for the return-type
    cascade (``_peek_return_type_owner``): no call is bound on it.

    Returns True when the answer should be **skipped** (import points elsewhere).
    """
    if type_name not in imports:
        return False  # No import → can't disprove; allow the edge

    import_fqn = imports[type_name]
    # Convert FQN to path segments: "org.slf4j.Logger" → "org/slf4j/Logger"
    fqn_as_path = import_fqn.replace(".", "/")
    resolved_path = resolved_sym.path or ""
    resolved_no_ext = resolved_path.rsplit(".java", 1)[0]

    # If resolved class path ends with the import FQN path, they match
    if resolved_no_ext.endswith(fqn_as_path):
        return False  # Import matches resolved symbol → allow the edge

    # Try shorter match: last 2 segments (package + class)
    fqn_parts = import_fqn.split(".")
    if len(fqn_parts) >= 2:
        short_path = "/".join(fqn_parts[-2:])
        if resolved_no_ext.endswith(short_path):
            return False  # Short match → allow the edge

    # Import FQN doesn't match resolved symbol → skip the edge
    return True


class _JavaReferenceIndex(NamedTuple):
    """The run's declarations a method reference or an annotation can name.

    ``types_by_short``: every type by the LAST segment of its name (a nested
    ``Outer.Inner`` under ``Inner`` too), the candidates
    ``type_visibility.visible_declarations`` walks the file's scopes over.
    ``methods_by_qualified``: every method by its package-qualified name
    (``b.Foo.m``), so the member of the ONE type the file means is found by
    that type's identity, never by the package-less ``Foo.m`` a namesake in
    another package also has (WI-sokuh). ``fields_by_qualified``: every
    field (an enum constant too) the same way, for an argument
    ``Type.FIELD`` (:func:`_java_declared_field`).
    """

    types_by_short: dict[str, list[Symbol]]
    methods_by_qualified: dict[str, list[Symbol]]
    fields_by_qualified: dict[str, list[Symbol]]


def _java_reference_index(symbols: Iterable[Symbol]) -> _JavaReferenceIndex:
    """Index ``symbols`` for :func:`_visible_java_type` and :func:`_java_declared_method`."""
    types: dict[str, list[Symbol]] = {}
    methods: dict[str, list[Symbol]] = {}
    fields: dict[str, list[Symbol]] = {}
    for sym in symbols:
        if sym.kind in _JAVA_TYPE_SYMBOL_KINDS:
            types.setdefault(sym.name.rpartition(".")[2], []).append(sym)
        elif sym.kind == "method" and sym.qualified_name:
            methods.setdefault(sym.qualified_name, []).append(sym)
        elif sym.kind == "field" and sym.qualified_name:
            fields.setdefault(sym.qualified_name, []).append(sym)
    return _JavaReferenceIndex(types, methods, fields)


def _visible_java_type(
    written: str,
    caller: Symbol,
    scope: ImportScope,
    index: _JavaReferenceIndex,
) -> Symbol | None:
    """The ONE project type ``written`` means from ``caller``'s place in its
    file, or ``None``.

    The rule is the shared pass's (``type_visibility.visible_declarations``
    over the file's import table): the caller's enclosing types and its
    package, the file's imports, a qualified path as written. It is the rule
    a ``Foo.m()`` call is bound by in the ``inherited_calls`` linker, so a
    method reference and an annotation in the same file cannot mean a
    different ``Foo``. ``None`` when no project type of the name is visible
    (a library's type: ``import org.springframework...Service``), when two
    are (a tie), or when the rule cannot judge: unresolved beats a guess
    (ADR-0064 ruling 3).
    """
    seen, _ = visible_declarations(
        without_type_arguments("".join(written.split())),
        caller.qualified_name, scope,
        lambda short: index.types_by_short.get(short, ()),
        caller_path=caller.path,
    )
    return seen[0] if seen and len(seen) == 1 else None


def _java_declared_method(
    owner: Symbol, member: str, index: _JavaReferenceIndex,
) -> Symbol | None:
    """The method ``member`` that the type ``owner`` itself declares, or
    ``None`` (it declares none: an inherited member is not looked for here).

    Java declares a type's members in the type's own file, so the candidates
    are the methods with the type's qualified name plus ``member`` in that
    file. Of overloads, the last declared: a method reference writes no
    arguments, and ``this::m`` takes the last declaration too.
    """
    declared = [
        m for m in index.methods_by_qualified.get(f"{owner.qualified_name}.{member}", ())
        if m.path == owner.path
    ]
    return declared[-1] if declared else None


def _java_declared_field(
    owner: Symbol, member: str, index: _JavaReferenceIndex,
) -> Symbol | None:
    """The field (or enum constant) ``member`` that the type ``owner``
    itself declares, in the type's own file; ``None`` for one it does not
    declare (an inherited one is not looked for) or two of the name."""
    declared = [
        f for f in index.fields_by_qualified.get(f"{owner.qualified_name}.{member}", ())
        if f.path == owner.path
    ]
    return declared[0] if len(declared) == 1 else None


def _java_static_field_type(field: Symbol, owner: Symbol, written_owner: str) -> str | None:
    """The type an argument ``Owner.FIELD`` states, from the field the owner
    declares: an enum constant, or a field of the owner's own type, is the
    owner AS THE CALL WRITES IT (so the caller's place resolves it); a field
    of a builtin type (a primitive, ``String``, a box, an array of one) is
    that type. Any other field type is written from the declaring file's
    place, which the caller's may not see: ``None``."""
    declared = field.signature
    if declared is None:
        return written_owner if owner.kind == "enum" else None
    head = without_type_arguments(declared).strip()
    if head == owner.name.rpartition(".")[2]:
        return written_owner
    element = head.split("[", 1)[0].strip()
    if element in _JAVA_PRIMITIVE_TYPES or element in _JAVA_BUILTIN_REFERENCE_TYPES:
        return " ".join(declared.split())
    return None


def _java_external_base(
    base_name: str,
    src_sym: Symbol,
    class_by_name: dict[str, list[Symbol]] | None,
    sym_file_imports: dict[str, dict[str, str]] | None,
) -> str | None:
    """The imported FQN of an external base, or None (WI-pivap)."""
    if class_by_name is None or sym_file_imports is None:
        return None
    return external_import_fqn(base_name, src_sym, class_by_name, sym_file_imports)


def _resolve_base_class_java(
    base_name: str,
    child_sym: Symbol,
    class_by_name: dict[str, list[Symbol]],
    sym_file_imports: dict[str, dict[str, str]],
) -> Symbol | None:
    """Resolve a base class/interface name to a specific Symbol, disambiguating collisions.

    When multiple classes share the same name (e.g., test stubs named 'Model'),
    uses a priority cascade:

    1. Same-file match: base class defined in the same file as the child
    2. Import match: child's file has ``import com.example.models.Model`` and a
       candidate's fully qualified name or file path matches
    3. Same-package match (WI-gikuk): the candidate whose package-qualified
       name is ``<child's package>.<base_name>``. Java needs no import for a
       class of its own package, so ``package b; class Foo extends Base``
       with ``a.Base`` and ``b.Base`` in the repo is ``b.Base``, whatever the
       by-id pick would choose. After the import tier because a single-type
       import shadows a same-package class.
    4. First by ID: deterministic fallback (sorted by symbol ID)

    Args:
        base_name: The base class/interface name to resolve (e.g., 'Model')
        child_sym: The child class symbol (for file context)
        class_by_name: Multi-value lookup: name -> list of Symbol candidates
        sym_file_imports: Maps symbol ID -> file-level imports dict
            (simple name -> fully qualified name)

    Returns:
        The resolved base class/interface Symbol, or None if no match found.
    """
    candidates = class_by_name.get(base_name)
    if not candidates:
        return None

    # A base the file imports from a package no in-repo class lives in is
    # external, however many in-repo namesakes there are (WI-pivap).
    if external_import_fqn(base_name, child_sym, class_by_name, sym_file_imports):
        return None

    if len(candidates) == 1:
        return candidates[0]

    child_path = child_sym.path or ""

    # 1. Same-file match: prefer base defined in the same file
    same_file = [c for c in candidates if c.path == child_path]
    if len(same_file) == 1:
        return same_file[0]

    # 2. Import match: check if child's file imports resolve to a candidate
    imports = sym_file_imports.get(child_sym.id, {})
    if base_name in imports:
        fqn = imports[base_name]
        # Convert FQN to path segments for matching against file paths
        # e.g., "com.example.models.Model" -> "com/example/models/Model"
        fqn_as_path = fqn.replace(".", "/")
        for cand in candidates:
            cand_path = cand.path or ""
            cand_no_ext = cand_path.rsplit(".java", 1)[0]
            if cand_no_ext.endswith(fqn_as_path):
                return cand
        # Try matching just the last package segment + class name
        # e.g., "com.example.models.Model" -> "models/Model"
        fqn_parts = fqn.split(".")
        if len(fqn_parts) >= 2:
            short_path = "/".join(fqn_parts[-2:])
            for cand in candidates:
                cand_path = cand.path or ""
                cand_no_ext = cand_path.rsplit(".java", 1)[0]
                if cand_no_ext.endswith(short_path):
                    return cand

    # 3. Same-package match, by package-qualified name.
    child_qn = child_sym.qualified_name or ""
    child_package = (
        child_qn[: -len(child_sym.name) - 1] if child_qn.endswith(f".{child_sym.name}") else ""
    )
    same_package_qn = f"{child_package}.{base_name}" if child_package else base_name
    same_package = [c for c in candidates if c.qualified_name == same_package_qn]
    if len(same_package) == 1:
        return same_package[0]

    # 4. Deterministic fallback: first by symbol ID (sorted for stability)
    candidates_sorted = sorted(candidates, key=lambda c: c.id)
    return candidates_sorted[0]


def _java_call_construct(
    object_node: Optional["tree_sitter.Node"],
    receiver_name: Optional[str],
    explicit_fq_module: Optional[str],
    var_types: dict[str, str],
    imports: dict[str, str],
    type_params: set[str],
) -> Optional[str]:
    """``call_construct`` for a java call: ``function`` for a call on a TYPE.

    ``Files.readAllBytes(p)`` and ``System.getenv(k)`` -- static calls on a
    named class -- are not receiver calls. ``base.py`` defines ``method`` as "a
    call on a receiver", ADR-0059 files a call on a named owner as a function,
    and the ``unknown_receiver_scope`` caveat counts ``method`` edges as its
    DENOMINATOR ("N of M method call site(s)"), so a static call stamped
    ``method`` would inflate M and understate the untyped share (WI-fuvaj; go's
    twin is INV-tanom).

    A receiver names a type when the source says so and nothing in scope
    shadows it: a fully-qualified type path (``java.nio.file.Files.x()``), or
    a bare identifier that is a single-type import or a ``java.lang`` class and
    is not a bound variable or a type parameter. ``var_types`` is scoped per
    method (INV-vugon), so a local named like a class is still a receiver. A
    capitalised name that is neither imported nor java.lang (a constant field
    inherited from a superclass, a class from a wildcard import) stays
    ``method``: the stamp claims "a call on a type" only where it can show it.

    ``None`` for a bare call ``m(x)``, which is not syntactically a call on
    anything (see the phantom-barrier note at the call site).
    """
    if object_node is None:
        return None
    if explicit_fq_module is not None:
        return "function"
    if (
        object_node.type == "identifier"
        and receiver_name is not None
        and receiver_name not in var_types
        and receiver_name not in type_params
        and (receiver_name in imports or receiver_name in _JAVA_LANG_TYPES)
    ):
        return "function"
    return "method"


def _stamp_callee_token(
    edges: list[Edge], first_new: int, call: "tree_sitter.Node", source: bytes,
) -> None:
    """Stamp ``callee_token`` on the ``calls`` edges the ``method_invocation``
    ``call`` produced (``edges[first_new:]``): the line (1-indexed) and the
    column (UTF-8 bytes) of the method's name.

    ``Edge.line`` is where the call EXPRESSION starts, which for a call on a
    receiver is where the receiver starts: every call of a chain written over
    several lines has the chain's first line, and only the token tells where
    ``toString`` of ``b.append("a")...toString()`` is written, which is what a
    semantic backend's index records. Only an edge whose callee the token
    names gets it (its callee's last name segment is the token's text). The
    meta dict is replaced, not mutated: producers share dict literals.
    """
    token = call.child_by_field_name("name")
    if token is None:  # pragma: no cover - the grammar always fields a name
        return
    text = _node_text(token, source)
    for edge in edges[first_new:]:
        name = callee_name_of(
            edge.dst, meta=edge.meta,
            dst_ref_name=edge.dst_ref.name if edge.dst_ref is not None else None,
        )
        if edge.edge_type == "calls" and name.rsplit(".", 1)[-1] == text:
            edge.meta = {
                **(edge.meta or {}),
                "callee_token": [token.start_point[0] + 1, token.start_point[1]],
            }


def _twin_rank(edge: Edge) -> int:
    """How much an unresolved call stub states about its receiver, for
    :func:`_strongest_twin_first`: 0 for a receiver it names (a type, a
    qualifier, an enclosing class, an inherited field), the number of calls
    of a stated ``receiver_origin`` (1 for a builtin value), and one past
    the cap for a stub that states nothing."""
    meta = edge.meta or {}
    if any(key in meta for key in (
        "receiver_type_hint", "qualifier", "enclosing_class", "super_receiver",
        "inherited_field_receiver",
    )):
        return 0
    origin = meta.get("receiver_origin")
    depth = 0
    while origin is not None:
        depth, origin = depth + 1, origin.get("receiver")
    return depth or DEPTH_CAP + 1


def _strongest_twin_first(edges: list[Edge]) -> list[Edge]:
    """``edges`` with each group of TWIN stubs (one caller calling one name on
    one line: one edge id) ordered by :func:`_twin_rank`, in the positions
    the group held. Every link of a chain starts on the chain's line, so the
    same name called twice in a builder chain is a pair of twins, and the
    graph keeps the first of them; the walk meets the outermost link first,
    which is the one most likely past the ``receiver_origin`` depth cap. Any
    twin's call is the pair's call, so the one that states the most is
    kept."""
    slots: dict[str, list[int]] = {}
    for position, edge in enumerate(edges):
        if edge.edge_type == "calls" and not edge.is_resolved:
            slots.setdefault(edge.id, []).append(position)
    ordered = list(edges)
    for positions in slots.values():
        if len(positions) > 1:
            twins = sorted((edges[p] for p in positions), key=_twin_rank)
            for position, twin in zip(positions, twins, strict=True):
                ordered[position] = twin
    return ordered


def _extract_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    run: AnalysisRun,
    global_symbols: dict[str, Symbol],
    class_symbols: dict[str, Symbol],
    imports: dict[str, str] | None = None,
    resolver: NameResolver | None = None,
    symbol_by_position: dict[tuple[str, int, int], Symbol] | None = None,
    class_by_name: dict[str, list[Symbol]] | None = None,
    sym_file_imports: dict[str, dict[str, str]] | None = None,
    class_parents: dict[str, str] | None = None,
    class_fields: dict[str, dict[str, str]] | None = None,
    static_imports: dict[str, str] | None = None,
    wildcard_imports: list[str] | None = None,
    method_return_type_registry: dict[str, str] | None = None,
    project_class_names: frozenset[str] | None = None,
    file_symbols: list[Symbol] | None = None,
    reference_index: _JavaReferenceIndex | None = None,
    import_scope: ImportScope | None = None,
) -> list[Edge]:
    """Extract edges from a parsed Java tree (pass 2).

    Uses global symbol registry to resolve cross-file references.
    Uses iterative traversal to avoid RecursionError on deeply nested code.
    Optionally uses NameResolver for suffix-based matching and confidence tracking.

    Handles (module docstring, step 4: what is bound here, what is reported):
    - Direct method calls: method(), this.method(), bound to the enclosing
      type's own member; super.method() reported
    - Qualified method calls: ClassName.method(), reported with ``qualifier``
    - Variable method calls: variable.method() (with type inference), reported
      with ``receiver_type_hint``
    - Object instantiation: new ClassName() and ClassName::new, reported

    Type inference tracks types from (the numbered list on ``_ParsedFile``):
    - Constructor calls: stub = new Client() -> stub has type Client
    - Method/constructor parameters: void process(Client client) -> client has type Client
    - Declared locals, catch parameters and for-each variables (INV-vugon)
    - ``method_return_type_registry`` (WI-gajuh): ``<Owner>.<method>`` -> the
      returned type, consulted for an assigned call (``var w = F.make()``) and
      for a chained receiver (``s.getOutputStream().write(b)``). Library rows
      (WI-lalot) and the repository methods declared to return a library
      type share the dict; a value is a qualified path, never a repository
      type (that is the shared pass's to read, ``receiver_origin``).
    - ``receiver_origin``: where a receiver none of the above types came
      from (a call, a ``var`` local bound to one, a literal), for the shared
      pass (``_receiver_origin``).

    ``project_class_names`` is the set of simple names of every project class
    (nested ones included); it is derived from ``class_symbols`` when absent.

    ``file_symbols`` is every symbol THIS file declares and ``symbol_by_position``
    every symbol of the run by ``(path, line, col)``; both are derived from the
    name-keyed registries when absent. A class's own facts (the source of its
    ``extends`` / ``implements`` edges, the start of its inherited-field walk,
    the member a ``this.m()`` binds) come from these, by position and file,
    never from ``class_symbols`` by its package-less name (WI-gikuk).

    ``reference_index`` (every type and method of the run,
    :func:`_java_reference_index`) and ``import_scope`` (this file's table,
    :func:`_java_import_scope`) are what a method reference is bound through
    (:func:`_visible_java_type`); both are derived when absent.
    """
    if import_scope is None:
        import_scope = _java_import_scope(tree, source)
    if imports is None:
        imports = {}
    if resolver is None:
        resolver = NameResolver(global_symbols)
    if method_return_type_registry is None:
        method_return_type_registry = {}
    if project_class_names is None:
        project_class_names = frozenset(k.rsplit(".", 1)[-1] for k in class_symbols)
    if symbol_by_position is None or file_symbols is None:
        # A direct call with name-keyed registries only (a test): index what
        # they hold.
        held = list(
            {s.id: s for s in [*global_symbols.values(), *class_symbols.values()]}.values(),
        )
        if symbol_by_position is None:
            symbol_by_position = _java_position_index(held)
        if file_symbols is None:
            file_symbols = [s for s in held if s.path == str(file_path)]
    if reference_index is None:
        reference_index = _java_reference_index(symbol_by_position.values())
    # This file's members by name, for a method reference ``this::m`` (last
    # declaration wins for an overload; WI-gikuk).
    own_members: dict[str, Symbol] = {
        s.name: s for s in file_symbols if s.kind in ("method", "constructor")
    }
    # Every method of each name, for a call on the enclosing type
    # (``helper()`` / ``this.helper()``; ``_own_member``). A constructor is
    # never what a method invocation calls (``this(..)`` is another node).
    members_by_name: dict[str, list[Symbol]] = {}
    for s in file_symbols:
        if s.kind == "method" and s.span is not None:
            members_by_name.setdefault(s.name, []).append(s)

    def _own_member(call: "tree_sitter.Node", method_name: str) -> Symbol | None:
        """The member ``method_name`` of the type whose body holds ``call``:
        that type found by POSITION, its member among the declarations inside
        its span (two local classes ``L`` of one file share the name
        ``Outer.L``). Java declares a type's members in the type's own file,
        so this is the language's own evidence; a member the type inherits is
        the linker's walk.

        The members that take the number of arguments written with the least
        help (``overload_arity.best_by_arity`` over the ``meta["parameters"]``
        each declares: the fixed-arity ones, JLS 15.12.2.2-3, before the
        variable-arity phase 15.12.2.4): the member when ONE is left. Several
        left (one arity, told apart by their types) bind none: the call is
        reported with the enclosing type and its arguments
        (``meta["arguments"]``), and the shared pass chooses among the
        type's overloads by the arguments' types, or leaves the call
        unresolved among them (ADR-0064 ruling 4: one place decides; the
        last declared, which this answered before, was a guess). NONE admitted (also
        when the type declares one member of the name, which cannot take the
        call: ``m(x, y)`` in a type declaring ``m(a)`` and inheriting
        ``m(a, b)``): no member is bound (``None``), and the call is reported
        with the enclosing type for the linker, which walks the type's
        ancestors for an inherited overload that takes it.
        """
        owner = _get_enclosing_type_symbol(call, file_path, symbol_by_position)
        if owner is None or owner.span is None:  # pragma: no cover - current_class implies one
            return None
        inside = sorted(
            (
                s for s in members_by_name.get(f"{owner.name}.{method_name}", ())
                if s.span is not None
                and owner.span.start_line <= s.span.start_line <= owner.span.end_line
            ),
            key=lambda s: (s.span.start_line, s.span.start_col) if s.span else (0, 0),
        )
        written = _java_argument_count(call)
        inside = best_by_arity(
            inside, written,
            caller_id=declared_around(inside, str(file_path), call.start_point[0] + 1),
        )
        return inside[0] if len(inside) == 1 else None

    edges: list[Edge] = []
    # A call in no method is anchored on its type, else the file (INV-bamij).
    file_anchor = file_anchor_symbol("java", str(file_path), PASS_ID, run.execution_id)
    current_method: Optional[Symbol]
    _caller_path = str(file_path)
    # Variable types for type inference: var_name -> class_name. A LOCAL or a
    # PARAMETER closes with its method (``ScopedVarTypes``; INV-vugon,
    # INV-zabud): without that, ``File f = new File(p)`` in one method would
    # type a sibling's use of a ``Socket f`` field, and ``void a(Other db)``
    # would type ``var db = Lib.make()`` in the next method. Scopes nest: an
    # anonymous class body's method sits inside the enclosing method's span
    # and closes alone. Fields and record components are bound for the file.
    var_types = ScopedVarTypes()
    # (scope, name) of every local whose type the source DECLARED: an inferred
    # type never replaces one (see ``_bind_declarator``).
    declared_locals: set[tuple[int, str]] = set()
    # Where each ``var`` local the analyzer could not type CAME FROM
    # (``receiver_origin``; ADR-0064 step 1), ``None`` for a ``var`` local of
    # no stated origin: a local either way, so never an inherited field.
    # Scoped exactly like ``var_types``; the map that binds a local hides the
    # name in the other (``ScopedBindings.hide``), so the two never both
    # answer for one name.
    var_origins: ScopedBindings[dict[str, Any] | None] = ScopedBindings()
    # Type parameters seen so far in the file (``<T>``): a bare ``T`` is not a
    # class in any package, so it must never be sent to the ``java.lang`` slot.
    type_params: set[str] = set()

    def _bind(name: str, type_name: str, *, local: bool) -> None:
        if local:
            var_types[name] = type_name
            var_origins.hide(name)
        else:
            var_types.bind_outer(name, type_name)

    def _bind_declarator(
        declarator: "tree_sitter.Node", type_name: str, *, exact: bool,
    ) -> None:
        """Bind the variable a ``variable_declarator`` introduces.

        A declarator under ``local_variable_declaration`` is a local (scoped to
        the method); under ``field_declaration`` it is a field (file-wide).

        ``exact`` says whether ``type_name`` is the object's own class (the
        declaration itself, or a ``new T()`` initializer) or an INFERENCE from
        a resolved call's return type. An inference never overrides a type the
        source declared: the lookup behind it is name-keyed, so an enum
        constant's covariant override (``Connection getConnectable()`` under
        ``abstract Connectable getConnectable()``) or an anonymous class's
        ``get()`` reached through a chained receiver can answer for the wrong
        method -- ``String ksmConfig = group.getAttributes().get(k)`` could be
        retyped ``Future``. A declared type is the one fact the source states
        outright.
        """
        name_node = declarator.child_by_field_name("name")
        if name_node is None:  # pragma: no cover - the grammar always names one
            return
        name = _node_text(name_node, source)
        parent = declarator.parent
        is_local = parent is not None and parent.type == "local_variable_declaration"
        scope = var_types.scope_end
        if is_local and scope is not None:
            if exact:
                declared_locals.add((scope, name))
            elif (scope, name) in declared_locals:
                return
        _bind(name, type_name, local=is_local)

    def _registry_owner(type_name: str) -> str:
        """The registry key prefix for a receiver of ``type_name``.

        A project class is keyed bare, the way Pass 1 names its methods
        (``Client.send``); anything else is keyed by the qualified path the
        file establishes, so a library row (``java.net.Socket.getOutputStream``)
        is reached from ``Socket s`` plus ``import java.net.Socket``.
        """
        if type_name in class_symbols or type_name in type_params:
            return type_name
        return _qualify_receiver_type(
            type_name, imports, wildcard_imports, class_symbols,
            project_class_names,
        ) or type_name

    def _static_type_owner(obj: "tree_sitter.Node") -> str | None:
        """The registry owner when ``obj`` NAMES A TYPE -- a static call's receiver.

        ``Cipher.getInstance(..)`` is called on a TYPE, so its owner is the
        path the file establishes for that type (WI-halin), the same slot the
        unresolved emit writes for the call itself: a project class bare (the
        way Pass 1 keys its methods), a single-type import, an inline package
        path (``java.nio.file.Files``), or -- for a CAPITALISED name -- the
        wildcard / ``java.lang`` disjunction (:func:`_wildcard_candidate_slot`).
        A type parameter is never a type here, and the caller takes a bound
        variable first (so a local named ``Files`` stays the local); a
        lowercase name is never sent to a wildcard package. ``None`` for
        anything else.
        """
        if obj.type == "field_access":
            return _fully_qualified_type_reference(_node_text(obj, source))
        if obj.type != "identifier":
            return None
        name = _node_text(obj, source)
        if name in type_params:
            return None
        if name in class_symbols:
            return name
        if name in imports:
            return imports[name]
        if name[:1].isupper() and (wildcard_imports or name in _JAVA_LANG_TYPES):
            return _wildcard_candidate_slot(wildcard_imports or [], name)
        return None

    def _named_type(obj: "tree_sitter.Node") -> str | None:
        """The receiver as written when it NAMES A TYPE of the repository: an
        identifier or a dotted chain of identifiers (``Util``, ``util.Util``,
        ``Outer.Inner``) whose last name is a project type's and whose first
        is not a variable, ``this`` or a type parameter. Which declaration it
        means is the linker's question (the file's imports, its package, the
        path as written); this only says that the call names an owner. A name
        no project type has (``Arrays``, ``Math``) is a library's and is not
        handed over."""
        if obj.type not in ("identifier", "field_access"):
            return None
        written = "".join(_node_text(obj, source).split())
        parts = written.split(".")
        if (
            not all(part.isidentifier() for part in parts)
            or parts[0] in ("this", "super")
            or parts[0] in var_types
            or parts[0] in var_origins
            or parts[0] in type_params
            or parts[-1] not in project_class_names
        ):
            return None
        return written

    def _peek_return_type_owner(type_name: str, method_name: str) -> Symbol | None:
        """The method ``<type_name>.<method_name>`` as the run-wide name table
        holds it, read ONLY for its return type: the cascade below types
        ``var w = f.makeWriter(); w.write()`` from it when that type is a
        LIBRARY type (the registry holds no other). It binds no call. The
        table is keyed by the package-less name, so the method may be a
        namesake's. ``None`` when the file imports a different class of that
        name (INV-finak)."""
        lookup_result = resolver.lookup(f"{type_name}.{method_name}", caller_path=_caller_path)
        if lookup_result.symbol is None or _is_import_class_mismatch(
            type_name, lookup_result.symbol, imports,
        ):
            return None
        return lookup_result.symbol

    def _call_return_type(
        call: "tree_sitter.Node", current_class: str | None,
    ) -> str | None:
        """What the ``method_invocation`` ``call`` returns, per the registry.

        Reads the whole chain, rooted at any receiver whose type the file
        establishes -- nothing (``inner(..).method()``), a typed variable, a
        project class or other static type (``Cipher.getInstance(..)``,
        ``Runtime.getRuntime().exec(c)``), a constructor
        (``new Socket(h, p).getOutputStream()``) or ``this`` -- and each
        link's answer becomes the next link's owner (WI-gajuh, WI-halin). The
        walk is an explicit loop over the chain the parser already built, so a
        long builder chain costs one step per link and no recursion; the first
        link the registry does not know ends it with ``None``.
        """
        links: list["tree_sitter.Node"] = []
        root: "tree_sitter.Node | None" = call
        while root is not None and root.type == "method_invocation":
            links.append(root)
            root = root.child_by_field_name("object")
        owner: str | None
        if root is None or root.type == "this":
            owner = current_class
        elif root.type == "identifier" and _node_text(root, source) in var_types:
            owner = _registry_owner(var_types[_node_text(root, source)])
        elif root.type == "object_creation_expression":
            created = _java_created_type_name(root, source)
            owner = None if created is None else _registry_owner(created)
        else:
            owner = _static_type_owner(root)
        returned: str | None = None
        for link in reversed(links):
            link_name = link.child_by_field_name("name")
            if owner is None or link_name is None:
                return None
            returned = _registry_lookup(
                method_return_type_registry, owner, _node_text(link_name, source),
            )
            owner = None if returned is None else _registry_owner(returned)
        return returned
    # Track class inheritance: child_class_name -> parent_class_name
    # Uses global map if provided (for cross-file inheritance), plus
    # augmented with per-file extends relationships discovered during traversal.
    if class_parents is None:
        class_parents = {}
    else:
        # Copy to avoid mutating the shared dict
        class_parents = dict(class_parents)

    def _emit_base(
        src_sym: Symbol, base_name: str, edge_type: str, evidence: str, line: int,
    ) -> Symbol | None:
        """Emit ``src_sym``'s ``extends`` / ``implements`` edge to ``base_name``.

        The base is resolved through ``src_sym``'s OWN file (same file, then
        its imports; :func:`_resolve_base_class_java`), or is an external
        base its import names. Returns the in-repo base it bound, else None.
        """
        dst_sym = None
        if class_by_name is not None and sym_file_imports is not None:
            dst_sym = _resolve_base_class_java(
                base_name, src_sym, class_by_name, sym_file_imports,
            )
        elif base_name in class_symbols:
            dst_sym = class_symbols[base_name]
        ext = _java_external_base(base_name, src_sym, class_by_name, sym_file_imports)
        if ext is not None:
            edges.append(external_base_edge(src_sym, ext, edge_type, line, PASS_ID, run))
            return None
        if dst_sym is None or dst_sym.id == src_sym.id:
            return None
        edges.append(Edge.create(
            src=src_sym.id,
            dst=dst_sym.id,
            edge_type=edge_type,
            line=line,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type=evidence,
        ))
        return dst_sym

    class _CallFacts(NamedTuple):
        """What the file says about one ``method_invocation``: the facts its
        unresolved stub states (``make_unresolved_edge``), the enclosing type's
        own member it binds to when there is one, and the method whose return
        type the cascade reads (``resolved_sym``). Computed by
        :func:`_call_facts` and nowhere else, so that a call can be stated the
        same way where it is the stub and where it is where another call's
        receiver came from."""

        method_name: str
        object_node: "tree_sitter.Node | None"
        receiver_name: str | None
        current_class: str | None
        own_member: Symbol | None
        resolved_sym: Symbol | None
        receiver_type_hint: str | None
        inherited_field_receiver: str | None
        enclosing_class: str | None
        qualifier: str | None
        super_receiver: bool
        call_construct: str | None
        module: str
        ext_ref: ExternalRef | None
        stdio_receiver: bool
        receiver_origin: dict[str, Any] | None

    def _call_facts(
        node: "tree_sitter.Node", origin_budget: int = DEPTH_CAP,
    ) -> _CallFacts | None:
        """The facts of the ``method_invocation`` ``node`` (:class:`_CallFacts`),
        read from the bindings the walk holds when it is asked; ``None`` for a
        call with no name. Binds nothing and emits nothing.

        ``receiver_origin``: where a receiver nothing else types came from
        (:func:`_receiver_origin`), stating at most ``origin_budget`` calls."""
        # Use tree-sitter named fields: "name" is the method, "object"
        # is the receiver.  This correctly handles field_access receivers
        # like `this.svc.process()` where the object child is a
        # field_access node rather than a simple identifier.
        name_node = node.child_by_field_name("name")
        object_node = node.child_by_field_name("object")

        method_name = _node_text(name_node, source) if name_node else None
        receiver_name = None
        explicit_fq_module: str | None = None
        stdio_receiver = False

        if object_node is not None:
            if object_node.type == "identifier":
                receiver_name = _node_text(object_node, source)
            elif object_node.type == "field_access":
                # e.g. this.svc → extract "svc" (rightmost identifier)
                # and use it for type-inference lookup
                fa_field = object_node.child_by_field_name("field")
                fa_obj = object_node.child_by_field_name("object")
                # A chain that spells a PACKAGE PATH is a
                # fully-qualified type reference, not a receiver
                # expression, and the source states it outright.
                # Keeping only ``Files`` from ``java.nio.file.Files``
                # would let the wildcard fallback below re-attribute a
                # call whose own package is written at the call site
                # (INV-hahak).
                fq_type = _fully_qualified_type_reference(
                    _node_text(object_node, source),
                )
                if fq_type is not None:
                    explicit_fq_module = fq_type
                if fa_field:
                    receiver_name = _node_text(fa_field, source)
                # ``System.out.println(x)`` is a call on a PrintStream
                # INSTANCE, not on a type named by a path, and its
                # receiver is not a variable named ``out`` (WI-dorus).
                if _java_std_output_receiver(
                    object_node, source, var_types, imports,
                    class_symbols, project_class_names,
                ):
                    stdio_receiver = True
                    explicit_fq_module = None
                # If the object is "this", treat the field as the
                # receiver for type inference (this.repo → "repo")
                if (
                    fa_obj
                    and fa_obj.type == "this"
                    and fa_field
                ):
                    receiver_name = _node_text(fa_field, source)

        if not method_name:
            return None
        # A ``var`` local of the method (``var_origins``): a variable, so
        # never a type (JLS 6.4.2) nor an inherited field.
        local_receiver = (
            object_node is not None and object_node.type == "identifier"
            and receiver_name in var_origins
        )
        # Get class context
        ancestors = _get_class_ancestors(node, source)
        current_class = ".".join(ancestors) if ancestors else None
        own_member: Symbol | None = None
        resolved_sym: Symbol | None = None
        # Hints captured when the Site-2 (typed-receiver) or
        # Site-3 (inherited-field-receiver) paths are entered.
        # When the call ultimately falls through to the final
        # unresolved emit, these are threaded into
        # ``make_unresolved_edge`` so the Tier-2
        # ``inherited_calls`` linker can resolve typed-receiver
        # and inherited-field calls. ``None`` whenever the call
        # didn't enter that path (WI-sivuk).
        pr4_receiver_type_hint: str | None = None
        pr4_inherited_field_receiver: str | None = None
        pr4_enclosing_class_hint: str | None = None
        pr4_qualifier: str | None = None
        pr4_super_receiver = False
        if stdio_receiver:
            # The field's declared type; the cases below that
            # look the receiver up BY NAME are skipped for it.
            pr4_receiver_type_hint = _JAVA_PRINT_STREAM

        # A CHAINED receiver -- ``s.getOutputStream().write(b)``
        # -- has no name to look up, but the inner call has an
        # owner and a method, and the registry says what that
        # returns (WI-gajuh; ADR-0006's "Chained" column for
        # Java). Only the final unresolved emit reads this hint
        # (``receiver_name`` stays ``None`` for the cases below).
        if (
            object_node is not None
            and object_node.type == "method_invocation"
            and method_return_type_registry
        ):
            pr4_receiver_type_hint = _call_return_type(
                object_node, current_class,
            )
        # A CONSTRUCTOR receiver --
        # ``new FileOutputStream(p).write(b)`` -- is the one
        # expression whose type the source writes outright
        # (WI-halin).
        elif (
            object_node is not None
            and object_node.type == "object_creation_expression"
        ):
            pr4_receiver_type_hint = _java_created_type_name(
                object_node, source,
            )

        # Case 1: this.method() or method(): the enclosing
        # type's OWN member, which Java declares in this file
        # (WI-gikuk), found by the call's position
        # (``_own_member``). A receiver EXPRESSION -- a
        # constructor, a chained call, a cast, a literal -- also
        # leaves ``receiver_name`` at ``None``, but reading that as
        # an implicit ``this`` would bind
        # ``new FileOutputStream(p).write(b)`` to the ENCLOSING
        # class's own ``write`` as a resolved call, and the sink
        # edge would never be emitted (WI-halin).
        if object_node is None or object_node.type == "this":
            if current_class:
                own_member = _own_member(node, method_name)
                if own_member is not None:
                    # Bound by the walk (``_CallFacts.own_member``).
                    resolved_sym = own_member
                # A member the type inherits: the Tier-2
                # ``inherited_calls`` linker walks the extends
                # + implements chain from the type named by
                # ``enclosing_class`` / ``enclosing_class_id``
                # (WI-dukog), so the final unresolved emit
                # below carries the hint. ``resolved_sym``
                # stays None: no return type is inferred
                # from a member found by the linker. Stated for
                # an own member too, which draws no stub: it is
                # what the call is, where another call's receiver
                # is its result (``_receiver_origin``).
                pr4_enclosing_class_hint = current_class

        # ``super.m()`` names the PARENT's ``m``: never the type's
        # own ``m``, which is the usual caller of it. Reported
        # for the linker, which starts its walk at the enclosing
        # type's parents (``super_receiver``).
        elif object_node.type == "super":
            if current_class:
                pr4_enclosing_class_hint = current_class
                pr4_super_receiver = True

        # Case 3: variable.method() -- Site 2 typed receiver. A
        # VARIABLE is looked at before a type of the same name:
        # in an expression a simple name means the variable
        # (JLS 6.4.2). The analyzer stashes the type its
        # declaration writes as ``receiver_type_hint``; the
        # Tier-2 ``inherited_calls`` linker (``_resolve_site2``)
        # decides which type that name means from this file
        # (its import table, ADR-0064) and finds the method.
        #
        # The resolver is asked ``<Type>.<method>`` only to read
        # a RETURN TYPE (``resolved_sym``), for the cascade below
        # that types ``var w = f.makeWriter(); w.write()`` with a
        # library type. It binds nothing.
        elif (
            receiver_name and receiver_name in var_types
            and not stdio_receiver
        ):
            type_class_name = var_types[receiver_name]
            pr4_receiver_type_hint = type_class_name
            resolved_sym = _peek_return_type_owner(
                type_class_name, method_name,
            )

        # Case 2: ``Type.m()`` / ``pkg.Type.m()``: the receiver
        # NAMES a type (``_named_type``). Reported with the
        # receiver as written as ``qualifier``: the linker binds
        # the call only if that name means a type visible from
        # this file (its imports, its package, a qualified
        # path), and never a namesake it cannot see, which a
        # run-wide ``Type.m`` lookup would bind (ADR-0064).
        elif (
            not stdio_receiver
            and (pr4_qualifier := _named_type(object_node)) is not None
            and receiver_name is not None
        ):
            resolved_sym = _peek_return_type_owner(
                receiver_name, method_name,
            )

        # Case 3.5: inherited field.method() — Site 3.
        # The parent-chain field walk belongs to the linker's
        # ``_walk_parents_for_field`` helper (WI-puvil). The
        # analyzer stashes the receiver name and the
        # enclosing class so the linker can walk the
        # ``extends`` edges emitted by ``inheritance.py``
        # and consult each parent's ``meta["fields"]``.
        if (
            own_member is None
            and receiver_name
            and not stdio_receiver
            and not local_receiver
            and receiver_name not in var_types
            and pr4_qualifier is None
            and receiver_name not in class_symbols
            and class_fields
            and current_class
        ):
            pr4_inherited_field_receiver = receiver_name
            pr4_enclosing_class_hint = current_class
            # A field DECLARED in an ancestor is a declared type
            # too (INV-vugon). The linker resolves a PROJECT-class
            # field type from ``inherited_field_receiver``; this
            # carries a LIBRARY type's module, so
            # ``conn.commit()`` on an inherited
            # ``java.sql.Connection`` field gets that module slot.
            # Qualified through the DECLARING (parent) file's
            # imports, never this file's; a project-class type is
            # left to the linker's own walk. The walk starts at
            # the enclosing class found by POSITION (its chain is
            # keyed by symbol id; WI-gikuk).
            enclosing_type = _get_enclosing_type_symbol(
                node, file_path, symbol_by_position,
            )
            inherited_module = (
                _inherited_field_module(
                    enclosing_type.id, receiver_name, class_parents,
                    class_fields, class_symbols, sym_file_imports,
                    project_class_names,
                )
                if enclosing_type is not None else None
            )
            if inherited_module is not None:
                pr4_receiver_type_hint = inherited_module

        # WI-hudud: bare call (no receiver) whose name was
        # brought into scope by ``import static X.method``.
        # Look up the static-import source module and emit
        # an unresolved edge with structured dst_ref so
        # consumers can match on (module_path, name).
        ext_ref: ExternalRef | None = None
        # Disclosure parity: a call WITH A RECEIVER is a method
        # call whether or not the receiver's type resolved,
        # and this stamp is what
        # ``verify_claims.untyped_receiver_sites`` selects on.
        # Setting it only in the typed branch below would make
        # the key mean "a method call whose receiver I typed",
        # and a clean boundary verdict would disclose nothing
        # about the untyped sites. python and go stamp it
        # unconditionally too (INV-fibis).
        #
        # IT COSTS NOTHING ON THE RECALL SIDE, and
        # ``gate_named_entry`` is where you can see why: with
        # no module hint it refuses a method-kind hit EITHER
        # WAY — through the ``call_construct == "method"`` arm
        # with the stamp, and through the ``non_method`` filter
        # without it. What the stamp buys is that the verdict
        # can SAY SO.
        # A RECEIVER THE ANALYZER CANNOT NAME IS STILL A
        # RECEIVER (INV-pirot). ``receiver_name`` answers a
        # different question -- "what identifier can I look
        # this receiver's type up under" -- and it is ``None``
        # for every receiver EXPRESSION: ``new File(x).mkdirs()``,
        # ``get().mkdirs()``, ``((File) o).mkdirs()``,
        # ``f.getParentFile().mkdirs()``. The construct is
        # therefore derived from ``object_node``, not from
        # ``receiver_name``: one variable, one question.
        # Otherwise those four shapes would reach the
        # unresolved emit with a BARE short callee name and no
        # stamp.
        #
        # THAT IS THE FAIL-OPEN DIRECTION, not a disclosure
        # nicety. ``taint._register_sanitizer_callers`` refuses
        # an unresolved bare-name sanitizer match ONLY on
        # ``call_construct == "method"``; without the key the
        # edge reaches the permit branch and registers a
        # PHANTOM BARRIER, and a barrier earns ``sanitized``,
        # which DROPS the flow from the claim's violation set.
        # A missing stamp deletes findings.
        #
        # ``this`` IS INCLUDED. The receiver object is known
        # (the enclosing class), but an edge only reaches this
        # emit BECAUSE the call did not resolve --
        # and a ``this.m()`` that does not resolve is one whose
        # ``m`` is NOT on the enclosing class. The analyzer
        # knows which object; it does not know which type
        # declares the method, which is exactly the want of
        # receiver evidence the two taint gates read this key
        # for. (The supertype may still be first-party -- Site 1
        # of the ``inherited_calls`` linker exists to recover
        # those later from ``enclosing_class`` -- so the honest
        # statement is "not established HERE", not "external".
        # The linker reads ``enclosing_class`` and
        # ``inherited_field_receiver``, never this key, so the
        # stamp does not disturb that recovery.) Unstamped,
        # ``this.doFinal(plain)`` would register the catalogued
        # ``javax.crypto.Cipher.doFinal`` as a barrier on its
        # caller. python, go, objc, rust, scala and swift stamp
        # an explicit ``this`` / ``self`` receiver too.
        #
        # THE RECALL COST IS NIL. ``gate_named_entry`` returns
        # ``None`` immediately for ``call_construct ==
        # "method"``, so the stamp can only refuse a
        # FUNCTION-kind catalogue hit; java.yaml's
        # function-kind entries are its statics, and a call on
        # a type is stamped ``function`` (WI-fuvaj), while a
        # ``this.`` receiver is not a type and stamps
        # ``method``.
        #
        # AN IMPLICIT ``this`` -- a bare ``m(p)`` with no
        # receiver token -- STAYS UNSTAMPED, and that is not the
        # same omission. ``call_construct`` names the SYNTACTIC
        # construct (ADR-0024, audit-findings 0012), a bare call
        # is not syntactically a method call, and stamping it
        # would file a resolution fact under a construct name --
        # the leak the concept audits exist to prevent. java has
        # no free functions, so that shape IS a live
        # phantom-barrier surface; it needs a signal of its own,
        # not this one.
        pr4_call_construct = "method" if local_receiver else _java_call_construct(
            object_node, receiver_name, explicit_fq_module,
            var_types, imports, type_params,
        )
        # A static import names a BARE call (and
        # ``this.m()``), never a call on a receiver
        # expression such as ``make().assertEquals(x)``
        # (WI-halin).
        if (
            (object_node is None or object_node.type == "this")
            and static_imports is not None
            and method_name in static_imports
        ):
            ext_ref = ExternalRef(
                lang="java",
                module_path=static_imports[method_name],
                name=method_name,
            )
            module = static_imports[method_name]
            # ``unresolved_name`` is already ``method_name``:
            # the name slot names the callee in EVERY branch
            # (WI-nakut).
        else:
            # Use import path as module hint when available
            module = (
                imports.get(receiver_name, "external")
                if receiver_name and not local_receiver
                else "external"
            )
            # Populate dst_ref when the receiver
            # was imported (e.g. ``Arrays.asList`` after
            # ``import java.util.Arrays;``). The module
            # path is the receiver's fully qualified import
            # path; the name is just the method.
            if (
                receiver_name
                and receiver_name != "this"
                and not local_receiver
                and receiver_name in imports
            ):
                ext_ref = ExternalRef(
                    lang="java",
                    module_path=imports[receiver_name],
                    name=method_name,
                )
            # A typed LOCAL receiver
            # (``File f = new File(p); f.createNewFile()``;
            # INV-linub). The type is already inferred into
            # ``var_types`` and threaded out as
            # ``receiver_type_hint`` for the Tier-2
            # ``inherited_calls`` / ``receiver_type_dispatch``
            # linkers, which resolve PROJECT-INTERNAL symbols;
            # this branch carries it to the external surface
            # as the module slot.
            #
            # Without it taint would match nothing:
            # ``io_boundary.gate_named_entry`` opens with
            # ``if call_construct == "method": return None``,
            # so with no module hint a method call matches
            # NOTHING — not a method-kind entry, not even a
            # function-kind one — and most of java's
            # catalogued sinks are method-kind. Emitting the
            # edge is not enough; naming the receiver's TYPE
            # is what lets it match.
            #
            # The module slot only ever carries a path the file
            # actually establishes. An unqualifiable type is left
            # alone rather than written in bare — a simple name
            # in the module slot asserts a module that does not
            # exist and can collide with a catalogued entry of
            # the same short name, which is the bare-name
            # category error INV-fazim documents from the other
            # direction.
            #
            # ``call_construct="method"`` is NOT decoration and
            # must not be dropped. The callee is the SHORT NAME
            # ``doFinal`` (WI-nakut), and
            # ``_register_sanitizer_callers`` matches sanitizers
            # on the SHORT NAME while never consulting the module
            # hint. Without this flag the short name alone would
            # make ``com.example.Widget.doFinal`` bind the
            # catalogued ``javax.crypto.Cipher.doFinal`` — a
            # PHANTOM BARRIER, which earns `sanitized` and
            # DELETES a real flow. The flag costs
            # nothing on the sink side because
            # ``_lookup_named_entry`` returns from its
            # module-filter branch before ``gate_named_entry``
            # ever sees it.
            #
            # "A path the file establishes" is
            # :func:`_qualify_receiver_type`'s set: an import,
            # an inline ``java.sql.Connection``, a nested
            # ``Map.Entry`` on an imported outer, and the JLS
            # 7.3 ``java.lang`` implicit import that
            # ``Runtime rt = Runtime.getRuntime(); rt.exec(cmd)``
            # -- a catalogued subprocess sink -- needs
            # (INV-vugon). A ``receiver_name`` of ``None`` is
            # the CHAINED receiver typed from the registry.
            elif (
                receiver_name != "this"
                and pr4_receiver_type_hint
                and pr4_receiver_type_hint not in type_params
                and (
                    typed_module := _qualify_receiver_type(
                        pr4_receiver_type_hint, imports,
                        wildcard_imports, class_symbols,
                        project_class_names,
                    )
                ) is not None
            ):
                module = typed_module
                # ``unresolved_name`` is already ``method_name``
                # (WI-nakut) and ``call_construct`` is set once,
                # above, for every receiver-bearing call: one
                # fact, one home. The reasoning above about the
                # PHANTOM BARRIER is why the stamp must not be
                # dropped.
                ext_ref = ExternalRef(
                    lang="java",
                    module_path=module,
                    name=method_name,
                )
            # A receiver that spells its own package
            # (``java.nio.file.Files.readAllBytes(p)``) names
            # its module outright (INV-hahak).
            elif explicit_fq_module is not None:
                module = explicit_fq_module
                ext_ref = ExternalRef(
                    lang="java",
                    module_path=explicit_fq_module,
                    name=method_name,
                )
            # A capitalised receiver that is not explicitly
            # imported: ``import java.util.*;`` +
            # ``Arrays.asList(...)`` gets the wildcard /
            # ``java.lang`` disjunction
            # (:func:`_wildcard_candidate_slot`; WI-tuhok,
            # INV-hahak). The capitalisation gate separates
            # classes (``Arrays``) from locals (``localVar``).
            #
            # The SAME JLS 7.3 rule applies in a file that
            # carries no wildcard at all (INV-suril): a file
            # with only single-type imports -- the style every
            # java linter enforces -- still has ``java.lang`` in
            # scope, so a static call on an implicitly imported
            # class (``System.currentTimeMillis()``,
            # ``System.getenv(k)``) gets the ``java.lang`` slot
            # rather than the ``external`` placeholder, which
            # matches no catalogue row. Several of those calls
            # are ``env_read``, so this reaches the taint SOURCE
            # side and not only the io map.
            #
            # THE CLOSED JLS LIST IS WHAT MAKES IT SAFE. Without
            # a wildcard, only a name in :data:`_JAVA_LANG_TYPES`
            # takes this branch, so an unqualifiable
            # ``Helper.doThing()`` still gets NO module rather
            # than a guessed one (INV-fazim).
            #
            # NO PROJECT-CLASS GUARD HERE. A repo defining its
            # own ``System`` reports the call with that
            # ``qualifier`` too, and the shared pass binds it
            # where that class is visible from this file (its
            # package, an import); where it is not, ``app.P``
            # calling ``System.currentTimeMillis()`` without
            # importing ``other.System`` means java.lang's, by
            # JLS 6.5, which is this slot.
            elif (
                receiver_name
                and receiver_name != "this"
                and not local_receiver
                and receiver_name[:1].isupper()
                and (
                    wildcard_imports
                    or receiver_name in _JAVA_LANG_TYPES
                )
            ):
                # ``or []`` is the INV-suril case spelled out:
                # no wildcards, so java.lang is the only
                # candidate the helper yields.
                wildcard_module = _wildcard_candidate_slot(
                    wildcard_imports or [], receiver_name,
                )
                module = wildcard_module
                ext_ref = ExternalRef(
                    lang="java",
                    module_path=wildcard_module,
                    name=method_name,
                )
        # WHERE AN UNTYPED RECEIVER CAME FROM (``receiver_origin``; ADR-0064
        # step 1), stated only where nothing above says what it is: a call
        # the registry did not type, a ``var`` local, a literal.
        receiver_origin: dict[str, Any] | None = None
        if object_node is not None and pr4_receiver_type_hint is None:
            if object_node.type == "method_invocation":
                receiver_origin = _receiver_origin(object_node, origin_budget)
            elif local_receiver and receiver_name is not None:
                receiver_origin = var_origins[receiver_name]
            elif object_node.type in _JAVA_LITERAL_RECEIVERS:
                receiver_origin = builtin_value_origin()
        return _CallFacts(
            method_name=method_name, object_node=object_node,
            receiver_name=receiver_name, current_class=current_class,
            own_member=own_member, resolved_sym=resolved_sym,
            receiver_type_hint=pr4_receiver_type_hint,
            inherited_field_receiver=pr4_inherited_field_receiver,
            enclosing_class=pr4_enclosing_class_hint, qualifier=pr4_qualifier,
            super_receiver=pr4_super_receiver, call_construct=pr4_call_construct,
            module=module, ext_ref=ext_ref, stdio_receiver=stdio_receiver,
            receiver_origin=receiver_origin,
        )

    def _receiver_origin(
        call: "tree_sitter.Node", budget: int,
    ) -> dict[str, Any] | None:
        """The ``receiver_origin`` of a receiver that is the result of the
        ``method_invocation`` ``call``: the call stated as its own stub states
        it (:func:`_call_facts`), chained through its receiver's origin when
        that receiver is itself untyped. ``None`` (no origin at all) when the
        chain would hold more than ``budget`` calls, when ``call``'s stub says
        its receiver is an inherited field (no origin can state that), and
        when its receiver is untyped and of no stated origin (a cast, an
        untyped lambda parameter, a link too deep): a chain cut short would
        read the last link as a call with no receiver, and type the wrong
        call."""
        if budget <= 0:
            return None
        facts = _call_facts(call, budget - 1)
        if facts is None or facts.inherited_field_receiver is not None:
            return None
        receiver = facts.object_node
        if (
            receiver is not None and receiver.type not in ("this", "super")
            and not (facts.receiver_type_hint or facts.qualifier)
            and facts.receiver_origin is None
        ):
            return None
        return call_origin(
            facts.method_name,
            argument_count=_java_argument_count(call),
            qualifier=facts.qualifier,
            receiver_type_hint=facts.receiver_type_hint,
            enclosing_class=facts.enclosing_class,
            super_receiver=facts.super_receiver,
            call_construct=facts.call_construct,
            receiver=facts.receiver_origin,
        )

    def _bind_var_origin(declarator: "tree_sitter.Node") -> None:
        """A ``var`` local inside a method: where its value came from (a
        call's result, a literal; else ``None``), and the name hidden from
        ``var_types`` (a field of that name does not type it). An analyzer
        typing of the value, visited after (a constructor, a library row),
        binds ``var_types`` and hides this in turn."""
        name_node = declarator.child_by_field_name("name")
        value = declarator.child_by_field_name("value")
        if name_node is None or value is None:  # pragma: no cover - ``var`` needs both
            return
        origin: dict[str, Any] | None = None
        if value.type == "method_invocation":
            origin = _receiver_origin(value, DEPTH_CAP)
        elif value.type in _JAVA_LITERAL_RECEIVERS:
            origin = builtin_value_origin()
        name = _node_text(name_node, source)
        var_types.hide(name)
        var_origins[name] = origin

    # WHAT A NAME PASSED AS AN ARGUMENT IS (``meta["arguments"]``; ADR-0064
    # step 1): the argument entry each variable in scope states, its type AS
    # WRITTEN (``byte[]``, ``List<String>``: ``var_types`` holds a receiver's
    # type NAME and no primitive or array), a ``var`` local's initializer's
    # entry, and ``{}`` for a name of no stated type (an untyped lambda
    # parameter, a pattern variable), which hides the same name around it.
    # Scoped by Java's own scopes (``_JAVA_NAME_SCOPES``): a local closes with
    # its block, and a type body's fields, bound when the body opens (they
    # are in scope in the whole body), close with it. ``own_fields``: each
    # type body's own fields, which ``this.f`` names.
    named_entries: ScopedBindings[dict[str, Any]] = ScopedBindings()
    own_fields: dict[int, dict[str, str]] = {}
    file_type_parameters: list[frozenset[str]] = []

    def _type_parameters() -> frozenset[str]:
        """Every type parameter the file declares (``<T>``): a type written
        as one is no type an argument definitely has. Read once, when first
        asked."""
        if not file_type_parameters:
            file_type_parameters.append(frozenset(
                _node_text(n.named_children[0], source)
                for n in iter_tree(tree.root_node)
                if n.type == "type_parameter" and n.named_children
            ))
        return file_type_parameters[0]

    def _definite(written: str | None) -> str | None:
        """``written``, unless it is no type (a type parameter, ``var``)."""
        if not written:
            return None
        head = without_type_arguments(written).split("[", 1)[0].strip()
        return None if head == "var" or head in _type_parameters() else written

    def _bind_named(name_node: "tree_sitter.Node | None", entry: dict[str, Any]) -> None:
        if name_node is not None:
            named_entries[_node_text(name_node, source)] = entry

    def _typed(written: str | None) -> dict[str, Any]:
        definite = _definite(written)
        return {} if definite is None else argument_entry(type_=definite)

    def _open_type_body(body: "tree_sitter.Node") -> None:
        """Bind the fields a type body declares, its record's components
        and its enum's constants, for the whole body."""
        fields: dict[str, str] = {}
        owner = body.parent
        if owner is not None and owner.type == "record_declaration":
            components = owner.child_by_field_name("parameters")
            for component in (components.named_children if components is not None else []):
                type_node = component.child_by_field_name("type")
                name_node = component.child_by_field_name("name")
                if component.type == "formal_parameter" and type_node and name_node:
                    fields[_node_text(name_node, source)] = _java_written_type(type_node, source)
        enum_name = (
            owner.child_by_field_name("name")
            if owner is not None and owner.type == "enum_declaration" else None
        )
        members = list(body.named_children)
        for member in list(members):
            if member.type == "enum_body_declarations":
                members.extend(member.named_children)
            elif member.type == "enum_constant" and enum_name is not None:
                constant = member.child_by_field_name("name")
                if constant is not None:
                    fields[_node_text(constant, source)] = _node_text(enum_name, source)
        for member in members:
            type_node = member.child_by_field_name("type")
            if member.type not in ("field_declaration", "constant_declaration") or type_node is None:
                continue
            for declarator in member.children_by_field_name("declarator"):
                name_node = declarator.child_by_field_name("name")
                dims = declarator.child_by_field_name("dimensions")
                if name_node is not None:
                    fields[_node_text(name_node, source)] = _java_written_type(
                        type_node, source, _node_text(dims, source) if dims else "",
                    )
        own_fields[body.start_byte] = fields
        for name, written in fields.items():
            named_entries[name] = _typed(written)

    def _bind_parameters(callable_node: "tree_sitter.Node") -> None:
        params_node = _java_signature_node(callable_node).child_by_field_name("parameters")
        for param in _java_declared_parameters(params_node, source) if params_node else []:
            named_entries[param.name] = _typed(
                " ".join(param.type.split()) + ("[]" if param.variadic else ""),
            )

    def _named_body(node: "tree_sitter.Node") -> "tree_sitter.Node | None":
        """The body of the type ``this`` is at ``node``: the innermost type
        body around it, when a named type declares it; ``None`` inside an
        anonymous class or an enum constant's body."""
        current = node.parent
        while current is not None and current.type not in _JAVA_TYPE_BODIES:
            current = current.parent
        if current is None or current.parent is None:  # pragma: no cover - a type body has an owner
            return None
        return current if current.parent.type in _JAVA_NAMED_TYPE_DECLARATIONS else None

    def _expression_type(node: "tree_sitter.Node", budget: int = _JAVA_EXPRESSION_BUDGET) -> str | None:
        """The type the expression ``node`` definitely has, as the file
        states it; ``None`` when it does not say."""
        while node.type == "parenthesized_expression" and node.named_child_count == 1:
            node = node.named_children[0]
        literal = _java_literal_type(node, source)
        if literal is not None or budget <= 0:
            return literal
        kind = node.type
        if kind == "identifier":
            name = _node_text(node, source)
            if name not in named_entries and static_imports and name in static_imports:
                return _static_field_type(None, name, static_imports[name])
            return named_entries.get(name, {}).get("type")
        if kind == "this":
            body = _named_body(node)
            owner_name = body.parent.child_by_field_name("name") if body and body.parent else None
            return _node_text(owner_name, source) if owner_name is not None else None
        if kind == "field_access":
            obj, field = node.child_by_field_name("object"), node.child_by_field_name("field")
            if obj is None or field is None:  # pragma: no cover - the grammar fields both
                return None
            if _node_text(field, source) == "length" and obj.type != "this":
                held = _expression_type(obj, budget - 1)
                return "int" if held is not None and held.endswith("[]") else None
            if obj.type != "this":
                written = _named_type(obj)
                if written is None or written.split(".", 1)[0] in named_entries:
                    return None
                return _static_field_type(obj, _node_text(field, source), written)
            body = _named_body(node)
            if body is None:
                return None
            return _definite(own_fields.get(body.start_byte, {}).get(_node_text(field, source)))
        if kind == "class_literal":
            return "java.lang.Class"
        if kind == "object_creation_expression":
            created = node.child_by_field_name("type")
            return _definite(_java_written_type(created, source)) if created else None
        if kind == "array_creation_expression":
            element = node.child_by_field_name("type")
            brackets = sum(
                _node_text(d, source).count("[")
                for d in node.children_by_field_name("dimensions")
            )
            return _definite(_java_written_type(element, source, "[]" * brackets)) if element else None
        if kind == "cast_expression":
            cast_types = node.children_by_field_name("type")
            return _definite(_java_written_type(cast_types[0], source)) if len(cast_types) == 1 else None
        if kind == "instanceof_expression":
            return "boolean"
        if kind in ("binary_expression", "unary_expression"):
            return _operator_type(node, budget - 1)
        if kind == "ternary_expression":
            branches = [
                _expression_type(b, budget - 1) if b is not None else None
                for b in (node.child_by_field_name("consequence"),
                          node.child_by_field_name("alternative"))
            ]
            return branches[0] if branches[0] == branches[1] else None
        if kind == "array_access":
            array = node.child_by_field_name("array")
            held = _expression_type(array, budget - 1) if array is not None else None
            return held[:-2].rstrip() if held is not None and held.endswith("[]") else None
        if kind == "method_invocation":
            return _call_result_type(node, budget - 1)
        return None

    def _operator_type(node: "tree_sitter.Node", budget: int) -> str | None:
        """A binary or a unary expression's type: ``boolean`` for a
        comparison or a logical operator, ``String`` for ``+`` with a
        ``String`` operand (JLS 15.18.1), else the operands' promoted
        numeric type for an arithmetic operator."""
        operator_node = node.child_by_field_name("operator")
        operator = _node_text(operator_node, source) if operator_node is not None else ""
        if operator in _JAVA_BOOLEAN_OPERATORS or (
            operator == "!" and node.type == "unary_expression"
        ):
            return "boolean"
        fields = ("operand",) if node.type == "unary_expression" else ("left", "right")
        operands = [
            _expression_type(o, budget) if (o := node.child_by_field_name(f)) is not None else None
            for f in fields
        ]
        if node.type == "binary_expression" and operator == "+" and any(
            t in ("String", "java.lang.String") for t in operands
        ):
            return "String"
        numeric = (
            _JAVA_NUMERIC_UNARY_OPERATORS if node.type == "unary_expression"
            else _JAVA_ARITHMETIC_OPERATORS
        )
        return _java_promoted(operands) if operator in numeric else None

    def _place(node: "tree_sitter.Node") -> Symbol:
        """The symbol a name written at ``node`` is read from."""
        return (
            _get_enclosing_method(node, file_path, symbol_by_position)
            or _get_enclosing_type_symbol(node, file_path, symbol_by_position)
            or file_anchor
        )

    def _project_type(written: str, at: "tree_sitter.Node") -> Symbol | None:
        """The ONE project type ``written`` means at ``at`` (the rule a
        method reference is bound by, :func:`_visible_java_type`)."""
        return _visible_java_type(written, _place(at), import_scope, reference_index)

    def _static_field_type(obj: "tree_sitter.Node | None", member: str, written: str) -> str | None:
        """The type of the field ``member`` the ONE project type ``written``
        declares (:func:`_java_static_field_type`): ``Type.FIELD``, ``obj``
        the receiver that names the type; a statically imported field,
        ``obj`` ``None`` and ``written`` the import's type path, which is
        then how the type is written."""
        if obj is None:
            owners = [
                t for t in reference_index.types_by_short.get(written.rpartition(".")[2], ())
                if t.qualified_name == written
            ]
            owner = owners[0] if len(owners) == 1 else None
        else:
            owner = _project_type(written, obj)
        found = _java_declared_field(owner, member, reference_index) if owner else None
        return _java_static_field_type(found, owner, written) if found and owner else None

    def _enum_typed(obj: "tree_sitter.Node | None", call: "tree_sitter.Node") -> bool:
        """Whether the receiver of ``call`` is an enum: a value whose stated
        type means a project enum, or, for a bare or ``this.`` call, the
        enum (or an enum constant's body) whose body holds the call."""
        if obj is not None and obj.type != "this":
            written = _expression_type(obj, _JAVA_EXPRESSION_BUDGET - 1)
            owner = _project_type(written, obj) if written else None
            return owner is not None and owner.kind == "enum"
        body = call.parent
        while body is not None and body.type not in _JAVA_TYPE_BODIES:
            body = body.parent
        if body is None:  # pragma: no cover - a call is written in a type body
            return False
        return body.type == "enum_body" or (
            body.parent is not None and body.parent.type == "enum_constant"
        )

    def _names_java_lang_string(obj: "tree_sitter.Node") -> bool:
        """Whether the receiver ``obj`` names ``java.lang.String``: written
        qualified, or ``String`` where no variable and no project type
        takes the name."""
        written = "".join(_node_text(obj, source).split())
        if written == "java.lang.String":
            return True
        return (
            written == "String" and obj.type == "identifier"
            and written not in named_entries and written not in var_types
            and written not in project_class_names
        )

    def _call_result_type(call: "tree_sitter.Node", budget: int) -> str | None:
        """What a call the analyzer types itself returns: a method of
        ``java.lang.String`` on a String or on the type
        (``_JAVA_STRING_METHOD_RESULTS``), the type the enclosing type's own
        member it binds declares (``meta["return_type"]``), a statically
        imported method's (:func:`_static_import_result`); ``None`` for any
        other call (its origin says where the value came from). The
        return-type registry is not read: it is built for typing a RECEIVER,
        skips array and primitive return types, and so keeps a row for a
        name whose overloads return different types (``encode(String)``
        returns ``byte[]``, ``encode(byte[])`` a ``String``: the row says
        ``String`` for both)."""
        obj, name = call.child_by_field_name("object"), call.child_by_field_name("name")
        method = _node_text(name, source) if name is not None else ""
        if obj is not None and method in _JAVA_STRING_METHOD_RESULTS and _expression_type(
            obj, budget,
        ) in ("String", "java.lang.String"):
            return _JAVA_STRING_METHOD_RESULTS[method]
        if obj is not None and method in _JAVA_STRING_STATIC_RESULTS and _names_java_lang_string(obj):
            return "String"
        if method in _JAVA_ENUM_METHOD_RESULTS and _java_argument_count(call) == 0 and _enum_typed(
            obj, call,
        ):
            return _JAVA_ENUM_METHOD_RESULTS[method]
        facts = _call_facts(call)
        if facts is None:
            return None
        if facts.own_member is not None:
            return _definite((facts.own_member.meta or {}).get("return_type"))
        if obj is None and static_imports and method in static_imports:
            return _static_import_result(call, method, static_imports[method])
        return None

    def _static_import_result(call: "tree_sitter.Node", method: str, module: str) -> str | None:
        """A bare call of a statically imported method: the type every
        overload of the name its type declares returns, when that is one
        builtin type (a return type of another kind is written from the
        declaring file's place). ``None`` when the enclosing type declares
        a method of the name (its member shadows the import, JLS 6.4.1)."""
        owner = _get_enclosing_type_symbol(call, file_path, symbol_by_position)
        if owner is not None and members_by_name.get(f"{owner.name}.{method}"):
            return None
        types = [
            t for t in reference_index.types_by_short.get(module.rpartition(".")[2], ())
            if t.qualified_name == module
        ]
        if len(types) != 1:
            return None
        returns = {
            (m.meta or {}).get("return_type")
            for m in reference_index.methods_by_qualified.get(f"{module}.{method}", ())
            if m.path == types[0].path
        }
        (written,) = returns if len(returns) == 1 else (None,)
        element = without_type_arguments(written or "").split("[", 1)[0].strip()
        builtin = element in _JAVA_PRIMITIVE_TYPES or element in _JAVA_BUILTIN_REFERENCE_TYPES
        return written if builtin else None

    def _argument_entry(node: "tree_sitter.Node") -> dict[str, Any]:
        """What the call's code states about the argument ``node``
        (:mod:`hypergumbo_core.arguments`): its type, its shape, the origin
        of a call's result, or nothing."""
        while node.type == "parenthesized_expression" and node.named_child_count == 1:
            node = node.named_children[0]
        if node.type == "null_literal":
            return argument_entry(shape=NULL)
        if node.type in ("lambda_expression", "method_reference"):
            return argument_entry(shape=LAMBDA)
        if node.type == "identifier" and _node_text(node, source) in named_entries:
            return dict(named_entries[_node_text(node, source)])
        typed = _expression_type(node)
        if typed is not None:
            return argument_entry(type_=typed)
        if node.type == "method_invocation":
            origin = _receiver_origin(node, DEPTH_CAP)
            if origin is not None:
                return argument_entry(origin=origin)
        return {}

    def _arguments_of(call: "tree_sitter.Node") -> list[dict[str, Any]] | None:
        """``meta["arguments"]`` of a call or a construction stub."""
        written = _java_argument_nodes(call)
        return None if written is None else [_argument_entry(a) for a in written]

    def _bind_local(node: "tree_sitter.Node") -> None:
        """Bind the names a declaration in a method introduces (a local, a
        ``for`` / ``catch`` / resource variable, a lambda parameter, a
        pattern variable) to the entry each states."""
        kind = node.type
        if kind == "local_variable_declaration":
            type_node = node.child_by_field_name("type")
            is_var = type_node is not None and _node_text(type_node, source) == "var"
            for declarator in node.children_by_field_name("declarator"):
                value = declarator.child_by_field_name("value")
                dims = declarator.child_by_field_name("dimensions")
                if is_var:
                    entry = _argument_entry(value) if value is not None else {}
                    entry.pop("shape", None)
                else:
                    entry = _typed(_java_written_type(
                        type_node, source, _node_text(dims, source) if dims else "",
                    )) if type_node is not None else {}
                _bind_named(declarator.child_by_field_name("name"), entry)
        elif kind in ("enhanced_for_statement", "resource"):
            type_node = node.child_by_field_name("type")
            _bind_named(
                node.child_by_field_name("name"),
                _typed(_java_written_type(type_node, source)) if type_node is not None else {},
            )
        elif kind == "catch_formal_parameter":
            catch_type = next((c for c in node.named_children if c.type == "catch_type"), None)
            alternatives = catch_type.named_children if catch_type is not None else []
            _bind_named(
                node.child_by_field_name("name"),
                _typed(_java_written_type(alternatives[0], source)) if len(alternatives) == 1 else {},
            )
        elif kind == "lambda_expression":
            params = node.child_by_field_name("parameters")
            if params is not None and params.type == "identifier":
                _bind_named(params, {})
            for param in (params.named_children if params is not None else []):
                if param.type == "identifier":
                    _bind_named(param, {})
                elif param.type == "formal_parameter":
                    type_node = param.child_by_field_name("type")
                    _bind_named(
                        param.child_by_field_name("name"),
                        _typed(_java_written_type(type_node, source)) if type_node else {},
                    )
        elif kind == "instanceof_expression":
            _bind_named(node.child_by_field_name("name"), {})
        elif kind in ("type_pattern", "record_pattern_component"):
            _bind_named(next(
                (c for c in reversed(node.named_children) if c.type == "identifier"), None,
            ), {})

    for node in iter_tree(tree.root_node):
        var_types.close_scopes_before(node)
        var_origins.close_scopes_before(node)
        named_entries.close_scopes_before(node)
        if node.type in _JAVA_NAME_SCOPES or node.type in _JAVA_CALLABLE_NODES:
            named_entries.open_scope(node)
        if node.type in _JAVA_TYPE_BODIES:
            _open_type_body(node)
        elif node.type in _JAVA_CALLABLE_NODES:
            _bind_parameters(node)
        else:
            _bind_local(node)
        # Check for extends (superclass) / implements in class declarations
        if node.type == "class_declaration":
            # The edge's SOURCE is the class this declaration node declares,
            # by position (WI-gikuk). ``class_symbols`` is keyed by the dotted
            # name without a package, so ``a.Foo`` and ``b.Foo`` (or two
            # methods' local ``class L``) share one entry there: both files'
            # edges would start at whichever registered last, and the base
            # resolver would read THAT class's file imports.
            decl_sym = _java_symbol_declared_by(node, file_path, symbol_by_position)
            if decl_sym is not None:
                for child in node.children:
                    if child.type == "superclass":
                        # superclass contains "extends" keyword and type_identifier
                        for subchild in child.children:
                            if subchild.type == "type_identifier":
                                dst_sym = _emit_base(
                                    decl_sym, _node_text(subchild, source),
                                    "extends", "ast_extends", child.start_point[0] + 1,
                                )
                                if dst_sym is not None:
                                    # Record parent for inherited field resolution
                                    class_parents[decl_sym.id] = dst_sym.id
                    elif child.type == "super_interfaces":
                        # super_interfaces contains "implements" and type_list
                        for subchild in child.children:
                            if subchild.type != "type_list":
                                continue
                            for type_node in subchild.children:
                                if type_node.type == "type_identifier":
                                    _emit_base(
                                        decl_sym, _node_text(type_node, source),
                                        "implements", "ast_implements",
                                        type_node.start_point[0] + 1,
                                    )

        # Method/constructor declarations - extract parameter types for type inference
        elif node.type in _JAVA_CALLABLE_NODES:
            # Open this method's local scope. Without it, ``File f = new
            # File(p)`` in one method would leave ``f`` bound to ``File`` for
            # every later method in the file, typing a sibling's use of a
            # ``Socket f`` FIELD as ``java.io.File`` (INV-vugon).
            var_types.open_scope(node)
            var_origins.open_scope(node)
            # Parameter types, for method call resolution; they close with
            # the method like its locals (INV-zabud).
            for param_name, param_type in _extract_param_types(node, source).items():
                var_types[param_name] = param_type
                var_origins.hide(param_name)

        # Class field declarations — track field types for method call resolution
        # Java: private Repository repo; → var_types["repo"] = "Repository"
        # Read through ``_declared_type_name`` so a generic
        # (``Map<String, String> attrs``) or inline-qualified
        # (``java.io.File f``) field binds its base type too (INV-vugon).
        elif node.type == "field_declaration":
            declared = _declared_type_name(node.child_by_field_name("type"), source)
            if declared is not None:
                for child in node.children:
                    if child.type == "variable_declarator":
                        _bind_declarator(child, declared, exact=True)

        # A record's components are its fields:
        # ``record Connector(CountDownLatch latch, JChannel ch)`` binds ``latch``
        # file-wide the way a field declaration does.
        elif node.type == "record_declaration":
            components = node.child_by_field_name("parameters")
            for component in (components.children if components is not None else []):
                if component.type != "formal_parameter":
                    continue
                declared = _declared_type_name(
                    component.child_by_field_name("type"), source,
                )
                name_node = component.child_by_field_name("name")
                if declared is not None and name_node is not None:
                    _bind(_node_text(name_node, source), declared, local=False)

        # A DECLARED local type is a receiver-typing source (INV-vugon). The
        # INITIALIZER alone (``new T()``, or a library return type) often
        # types nothing, so ``OutputStream o =
        # sock.getOutputStream(); o.write(b)`` is typed from the declaration
        # one token to the left. The declaration is bound first (pre-order),
        # so a constructor initializer visited afterwards still narrows it to
        # the concrete type.
        elif node.type == "local_variable_declaration":
            local_type = node.child_by_field_name("type")
            declared = _declared_type_name(local_type, source)
            if declared is not None:
                for child in node.children:
                    if child.type == "variable_declarator":
                        _bind_declarator(child, declared, exact=True)
            # ``var x = <expr>`` declares no type: where the value came from
            # is recorded instead, in a method only (a block outside one
            # opens no scope, and a binding there would outlive it).
            elif (
                local_type is not None and _node_text(local_type, source) == "var"
                and var_origins.scope_end is not None
            ):
                for child in node.children:
                    if child.type == "variable_declarator":
                        _bind_var_origin(child)

        # ``catch (IOException e)`` — one declared type binds; a multi-catch
        # (``A | B e``) declares no single type and binds nothing.
        elif node.type == "catch_formal_parameter":
            catch_type = next(
                (c for c in node.children if c.type == "catch_type"), None,
            )
            name_node = node.child_by_field_name("name")
            if catch_type is not None and name_node is not None:
                alternatives = [c for c in catch_type.children if c.is_named]
                if len(alternatives) == 1:
                    declared = _declared_type_name(alternatives[0], source)
                    if declared is not None:
                        _bind(_node_text(name_node, source), declared, local=True)

        # ``for (File f : files)``, and ``try (LDAPQuery q = make())`` -- a
        # try-with-resources ``resource`` carries the same type/name fields.
        elif node.type in ("enhanced_for_statement", "resource"):
            declared = _declared_type_name(node.child_by_field_name("type"), source)
            name_node = node.child_by_field_name("name")
            if declared is not None and name_node is not None:
                _bind(_node_text(name_node, source), declared, local=True)

        # ``(String s) -> s.trim()``: a lambda's EXPLICITLY typed parameters
        # bind like any declaration. ``s -> s.trim()`` declares nothing and
        # stays untyped -- a lambda parameter is the one binding form in
        # valid Java whose type is never written at the binding.
        elif node.type == "lambda_expression":
            params = node.child_by_field_name("parameters")
            if params is not None and params.type == "formal_parameters":
                for lambda_param in params.children:
                    if lambda_param.type != "formal_parameter":
                        continue
                    declared = _declared_type_name(
                        lambda_param.child_by_field_name("type"), source,
                    )
                    name_node = lambda_param.child_by_field_name("name")
                    if declared is not None and name_node is not None:
                        _bind(_node_text(name_node, source), declared, local=True)

        # ``<T>`` on a class or method: ``T`` is not a class in any package.
        elif node.type == "type_parameter":
            for child in node.children:
                if child.type in ("identifier", "type_identifier"):
                    type_params.add(_node_text(child, source))
                    break

        # Method invocations — use tree-sitter field names for reliable extraction
        elif node.type == "method_invocation":
            current_method = (
                _get_enclosing_method(node, file_path, symbol_by_position)
                or _get_enclosing_type_symbol(node, file_path, symbol_by_position)
                or file_anchor
            )
            facts = _call_facts(node)
            edges_before_call = len(edges)
            if facts is not None:
                if facts.own_member is not None:
                    # The resolver's grade, not a fixed confidence: it
                    # interpolates in the ast_call_direct pathway band, whose
                    # ceiling is 0.85 (ADR-0039 ruling 6; INV-zatug).
                    edges.append(Edge.create(
                        src=current_method.id,
                        dst=facts.own_member.id,
                        edge_type="calls",
                        line=node.start_point[0] + 1,
                        resolution_score=NameResolver.CONFIDENCE_EXACT,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="ast_call_direct",
                        resolved_by=resolved_by.OWN_TYPE,
                    ))

                # Return type inference: if the resolved method has
                # a return type and the call is in a variable assignment,
                # track the variable's type from that return type.
                #
                # Read through the registry, whose value is qualified
                # through the DECLARING file's imports, so
                # ``var w = F.makeWriter()`` in a file that never imports
                # ``FileWriter`` still binds ``java.io.FileWriter``
                # (WI-gajuh). The registry is the ONE home for a return
                # type -- parsing the signature here would read the same
                # fact through the caller's imports, the wrong file's
                # answer for a library type -- so a method the registry
                # does not know (``Object``, a type its own file gives no
                # path for, a repository type) binds nothing; the local
                # then keeps the origin ``_bind_var_origin`` recorded.
                if facts.resolved_sym and facts.resolved_sym.kind == "method":
                    ret_name = method_return_type_registry.get(facts.resolved_sym.name)
                    if ret_name:
                        parent_node = node.parent
                        if parent_node and parent_node.type == "variable_declarator":
                            _bind_declarator(parent_node, ret_name, exact=False)
                # A method that is not a project symbol can only be typed
                # from a LIBRARY row -- ``java.net.Socket.getOutputStream``
                # -> ``java.io.OutputStream`` (WI-gajuh). Read through the
                # same chain walk the chained receiver uses, so ``var c =
                # Cipher.getInstance(..)`` (a static owner) binds as well as
                # ``var o = s.getOutputStream()`` (a typed variable;
                # WI-halin).
                elif facts.resolved_sym is None and method_return_type_registry:
                    parent_node = node.parent
                    if (
                        parent_node is not None
                        and parent_node.type == "variable_declarator"
                    ):
                        library_ret = _call_return_type(node, facts.current_class)
                        if library_ret is not None:
                            _bind_declarator(parent_node, library_ret, exact=False)

                # Emit unresolved external edge when no resolution strategy succeeded
                if facts.own_member is None:
                    # THE NAME SLOT NAMES THE CALLEE: ``mkdirs``, never
                    # ``u.mkdirs``; ``println``, never ``out.println``
                    # (WI-nakut). A receiver-prefixed name is a string no
                    # catalogue has ever keyed. ADR-0050/0051 rule a
                    # receiver VARIABLE out of the MODULE slot; this is the
                    # same category error one slot over, and the receiver's
                    # own evidence already has homes that are not the name:
                    # ``receiver_type_hint``, ``inherited_field_receiver``,
                    # ``enclosing_class``.
                    #
                    # Every branch below emits the same short name, so the
                    # slot's content never depends on WHICH BRANCH FIRED,
                    # and it matches what go, kotlin, python, rust and
                    # scala emit for the same construct.
                    #
                    # A SHORT NAME MOVES NO VERDICT. ``receiver_name`` is
                    # assigned only inside ``if object_node is not None``,
                    # so every edge whose receiver the name leaves out
                    # carries ``call_construct="method"``
                    # -- or ``"function"`` for a call on a TYPE (WI-fuvaj),
                    # and every such edge has a NAMED module slot (the
                    # import, the java.lang slot or the written FQ path),
                    # so it is matched through the module filter and never
                    # reaches the no-context gate below;
                    # ``gate_named_entry`` opens with
                    # ``if call_construct == "method": return None`` for
                    # EVERY kind, and ``_register_sanitizer_callers``
                    # refuses an unresolved bare-name sanitizer match on the
                    # same stamp -- which is exactly the PHANTOM BARRIER
                    # ``make_unresolved_edge``'s docstring names as the
                    # hazard of "a name-shortening improvement". Both
                    # directions are pinned as refutation cells in
                    # ``test_java_unresolved_callee_name.py``.
                    #
                    # WHAT THE SHORT NAME BUYS: an edge whose short name IS a
                    # catalogued method-kind row becomes attributable to a
                    # boundary by the boundary-scoped ``untyped_receiver``
                    # caveat, and the UNSCOPED caveat's distinct-method
                    # COUNT is not inflated by one entry per receiver
                    # spelling (``a.get``, ``b.get``, ...).
                    #
                    # NO CAPITALISATION EXEMPTION. A Capitalised receiver
                    # does not reliably name a TYPE: it is often a
                    # SCREAMING_CASE static FIELD -- ``ALL.getName``,
                    # ``CONFIG.getName``, ``BAD_FILTERS.get``,
                    # ``DESCRIPTOR.get``, ``INSTANCE.add`` -- a receiver
                    # variable by every criterion that matters.
                    unresolved_name = facts.method_name
                    _unresolved_edge = make_unresolved_edge(
                        "java", current_method.id, unresolved_name,
                        node.start_point[0] + 1, PASS_ID, run.execution_id,
                        module_hint=facts.module,
                        dst_ref=facts.ext_ref,
                        enclosing_class=facts.enclosing_class,
                        receiver_type_hint=facts.receiver_type_hint,
                        inherited_field_receiver=(
                            facts.inherited_field_receiver
                        ),
                        call_construct=facts.call_construct,
                        qualifier=facts.qualifier,
                        super_receiver=facts.super_receiver,
                        receiver_origin=facts.receiver_origin,
                        argument_count=_java_argument_count(node),
                        arguments=_arguments_of(node),
                    )
                    # The enclosing class's id, found by position, beside
                    # its package-less name, so the inherited_calls linker
                    # starts at exactly this class rather than at every
                    # ``Foo`` (WI-gikuk, WI-supat).
                    if facts.enclosing_class is not None:
                        _enclosing_type = _get_enclosing_type_symbol(
                            node, file_path, symbol_by_position,
                        )
                        if _enclosing_type is not None and _unresolved_edge.meta is not None:
                            _unresolved_edge.meta["enclosing_class_id"] = _enclosing_type.id
                    # Stamp the receiver's ORIGIN on the read, so
                    # java.yaml's dual fs_read/ipc_recv rows can be narrowed
                    # (WI-tusav). Set on the edge rather than threaded
                    # through ``make_unresolved_edge`` because that helper
                    # is shared by every analyzer -- the same place c.py
                    # and go.py put theirs.
                    # A CONSTRUCTOR receiver is typed too, which selects the
                    # same dual rows, so its origin is read from the
                    # constructor itself (WI-halin).
                    if (
                        facts.method_name in _JAVA_STREAM_READ_METHODS
                        and facts.object_node is not None
                    ):
                        _target_kind = (
                            _java_receiver_stream_kind(
                                node, source, facts.receiver_name,
                            )
                            if facts.receiver_name
                            else _java_stream_kind_of(facts.object_node, source)
                        )
                        if _target_kind is not None:
                            # Rebuilt rather than indexed: ``Edge.meta`` is
                            # Optional, and `meta[k] = v` on it is the
                            # ratchet's `index` code. `or {}` narrows
                            # without adding an unreachable branch the 100%
                            # gate would then have to cover.
                            _unresolved_edge.meta = {
                                **(_unresolved_edge.meta or {}),
                                "io_target_kind": _target_kind,
                            }
                    # The WRITE twin -- a PrintStream method on
                    # System.out / System.err writes the process's own
                    # standard stream, which is what java.yaml's
                    # ``requires_target_kind: std_stream`` rows wait for
                    # (WI-dorus).
                    if facts.stdio_receiver:
                        _unresolved_edge.meta = {
                            **(_unresolved_edge.meta or {}),
                            "io_target_kind": STD_STREAM_TARGET_KIND,
                        }
                    edges.append(_unresolved_edge)
            _stamp_callee_token(edges, edges_before_call, node, source)

        # Object creation: new ClassName()
        elif node.type == "object_creation_expression":
            current_method = (
                _get_enclosing_method(node, file_path, symbol_by_position)
                or _get_enclosing_type_symbol(node, file_path, symbol_by_position)
                or file_anchor
            )
            # ``new T(..)`` is REPORTED with the type as written (package
            # kept, type arguments removed): which declaration ``T`` means is
            # the shared pass's question, answered through the file's import
            # table (ADR-0064); a run-wide lookup of the bare name would bind
            # a namesake. A generic (``new Box<T>()``), a qualified
            # (``new a.b.C()``) and an inner (``outer.new Inner()``) creation
            # are reported too.
            created = _java_created_type_name(node, source)
            if created is not None:
                edges.append(make_unresolved_edge(
                    "java", current_method.id, created,
                    node.start_point[0] + 1, PASS_ID, run.execution_id,
                    instantiates=True, argument_count=_java_argument_count(node),
                    arguments=_arguments_of(node),
                ))

            # Track variable type for type inference
            # Check if this new expression is part of a variable assignment
            # Java variable declarations: Type varName = new Type();
            # The declaration (visited first) bound the declared type;
            # the constructor narrows it to the concrete one. The type is read
            # as written, so ``var f = new java.io.FileOutputStream(p)`` and
            # ``var xs = new ArrayList<String>()`` bind too (WI-halin).
            parent = node.parent
            if (
                created is not None
                and parent is not None
                and parent.type == "variable_declarator"
            ):
                _bind_declarator(parent, created, exact=True)

        # Method references: App::transform, this::process, Class::new
        # Creates a "references" edge from the enclosing method to the
        # referenced method.  Constructor references (::new) create
        # "instantiates" edges instead.
        elif node.type == "method_reference":
            # A reference in no method (a field initializer,
            # ``static Supplier<Integer> F = M::run;``) is anchored on its
            # type, else the file, as a method_invocation there is (META-mino).
            current_method = (
                _get_enclosing_method(node, file_path, symbol_by_position)
                or _get_enclosing_type_symbol(node, file_path, symbol_by_position)
                or file_anchor
            )
            children = [c for c in node.children if c.is_named]
            if len(children) >= 2:
                class_node = children[0]
                method_node = children[1]
                class_name = _node_text(class_node, source)
                method_name = _node_text(method_node, source)
            elif len(children) == 1:
                # Only class part, method is anonymous (::new)
                class_name = _node_text(children[0], source)
                method_name = "new"
            else:  # pragma: no cover
                class_name = None
                method_name = None

            if class_name and method_name == "new":
                # ``T::new`` constructs a ``T``: reported as ``new T()`` is,
                # with the type as written (type arguments removed); the
                # shared pass says which declaration it means. An array
                # constructor (``int[]::new``) constructs no declared type.
                created_ref = without_type_arguments("".join(class_name.split()))
                if not created_ref.endswith("]"):
                    edges.append(make_unresolved_edge(
                        "java", current_method.id, created_ref,
                        node.start_point[0] + 1, PASS_ID, run.execution_id,
                        instantiates=True,
                    ))

            elif class_name and method_name:
                # ``this::m`` is THIS type's own ``m``, found by the call's
                # position as a ``this.m()`` is (``own_members``); a type
                # that declares no ``m`` binds nothing here. ``Type::m`` and
                # ``var::m`` are the ``m`` that the ONE type the file means
                # declares (``_visible_java_type``: the shared pass's rule,
                # the one a ``Type.m()`` call is bound by), a variable read
                # as its declared type first (JLS 6.4.2). A type the file
                # does not see (a library's), a tie, or a member the type
                # only inherits binds nothing: unresolved beats a guess
                # (ADR-0064 ruling 3; WI-sokuh). ``super::m`` is not bound.
                target: Symbol | None = None
                if class_name == "this":
                    owner = (
                        current_method.name
                        if current_method.kind in _JAVA_TYPE_SYMBOL_KINDS
                        else current_method.name.rpartition(".")[0]
                    )
                    target = own_members.get(f"{owner}.{method_name}") if owner else None
                elif class_name != "super":
                    meant = _visible_java_type(
                        var_types.get(class_name) or class_name,
                        current_method, import_scope, reference_index,
                    )
                    if meant is not None:
                        target = _java_declared_method(meant, method_name, reference_index)

                if target is not None:
                    edge = Edge.create(
                        src=current_method.id,
                        dst=target.id,
                        edge_type="references",
                        line=node.start_point[0] + 1,
                        resolution_score=NameResolver.CONFIDENCE_EXACT,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="method_reference",
                    )
                    edges.append(edge)

    return _strongest_twin_first(edges)


# Standard Java/JDK annotations that carry no architectural information.
# Suppressed from unresolved decorated_by edges to avoid creating dangling
# edges to nonexistent nodes (INV-miniz / WI-divob).
_STANDARD_JAVA_ANNOTATIONS = frozenset({
    # java.lang
    "Override", "Deprecated", "SuppressWarnings", "SafeVarargs",
    "FunctionalInterface",
    # java.lang.annotation
    "Retention", "Target", "Documented", "Inherited", "Repeatable",
    # javax.annotation / jakarta.annotation
    "Nullable", "Nonnull", "NonNull", "CheckForNull",
    "Generated", "PostConstruct", "PreDestroy", "Resource",
    # Common testing annotations (never architectural)
    "Test", "BeforeEach", "AfterEach", "BeforeAll", "AfterAll",
    "ParameterizedTest", "RepeatedTest", "DisplayName", "Disabled",
    "Nested", "Tag", "ExtendWith", "RunWith",
    # Common quality/nullability annotations
    "NotNull", "NotEmpty", "NotBlank", "Valid",
    "VisibleForTesting", "Beta", "Internal",
    # Lombok (code generation, not architecture)
    "Getter", "Setter", "Data", "Builder", "NoArgsConstructor",
    "AllArgsConstructor", "RequiredArgsConstructor", "Value",
    "ToString", "EqualsAndHashCode", "Slf4j", "Log", "Log4j",
    "Log4j2", "CommonsLog",
})


def _extract_annotation_edges(
    symbols: list[Symbol],
    import_scopes: dict[str, ImportScope],
    index: _JavaReferenceIndex,
    run: AnalysisRun,
) -> list[Edge]:
    """Extract decorated_by edges from annotation metadata.

    For each symbol (class, interface, method) with decorators metadata,
    creates decorated_by edges to annotation types that exist in the
    analyzed codebase. This enables visibility of annotation patterns
    like Spring's @Service, @Controller, @GetMapping, etc.

    The annotation's name is the type the symbol's FILE means by it
    (:func:`_visible_java_type`: its enclosing types and package, its
    imports, a qualified path), never the run-wide namesake: an imported
    ``org.springframework.stereotype.Service`` is not a project class
    ``p.Service``, and ``import p.Ann`` is not ``q.Ann`` (WI-sokuh). A name
    no project type answers is emitted unresolved, as before.

    Args:
        symbols: All extracted symbols
        import_scopes: Each file's import table, by the path symbols carry
        index: The run's types, for :func:`_visible_java_type`
        run: Current analysis run for provenance

    Returns:
        List of decorated_by edges for annotation relationships
    """
    edges: list[Edge] = []

    for sym in symbols:
        if sym.meta is None:
            continue

        decorators = sym.meta.get("decorators")
        if not decorators or not isinstance(decorators, list):
            continue

        for decorator in decorators:
            if not isinstance(decorator, dict):  # pragma: no cover
                continue

            dec_name = decorator.get("name")
            if not dec_name or not isinstance(dec_name, str):  # pragma: no cover
                continue

            scope = import_scopes.get(sym.path or "")
            annotation_sym = (
                _visible_java_type(dec_name, sym, scope, index) if scope is not None else None
            )

            line = sym.span.start_line if sym.span else 0

            if annotation_sym:
                edge = Edge.create(
                    src=sym.id,
                    dst=annotation_sym.id,
                    edge_type="decorated_by",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_annotation",
                )
                edges.append(edge)
            elif dec_name not in _STANDARD_JAVA_ANNOTATIONS:
                # Only emit unresolved edges for non-standard annotations
                # (likely project or framework annotations like @Service).
                # Standard annotations (@Override, @Deprecated, etc.) carry
                # no architectural information and would create dangling edges
                # to nonexistent nodes.
                dst_id = f"java:unresolved:0-0:{dec_name}:unresolved"
                edge = Edge.create(
                    src=sym.id,
                    dst=dst_id,
                    edge_type="decorated_by",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_annotation",
                    is_resolved=False,
                )
                edges.append(edge)

    return edges


def _java_rel(path: Path, repo_root: Path) -> str:
    """``path`` as the run records files: relative to ``repo_root`` when absolute."""
    return str(path.relative_to(repo_root)) if path.is_absolute() else str(path)


def _analyze_java_file(
    file_path: Path,
    run: AnalysisRun,
) -> tuple[list[Symbol], list[Edge], bool]:
    """Analyze a single Java file (single-pass, used for testing).

    Returns (symbols, edges, success).
    """
    parser = _get_java_parser()
    if parser is None:
        return [], [], False

    try:
        source = file_path.read_bytes()
        tree = parser.parse(source)
    except (OSError, IOError):
        return [], [], False

    symbols = _extract_symbols(tree, source, file_path, run)
    populate_docstrings_from_tree(tree.root_node, source, symbols)

    # Build symbol registries for edge extraction
    global_symbols: dict[str, Symbol] = {}
    class_symbols: dict[str, Symbol] = {}

    for sym in symbols:
        global_symbols[sym.name] = sym
        if sym.kind in _JAVA_TYPE_SYMBOL_KINDS:
            class_symbols[sym.name] = sym

    edges = _extract_edges(
        tree, source, file_path, run, global_symbols, class_symbols,
        symbol_by_position=_java_position_index(symbols),
        file_symbols=symbols,
    )
    return symbols, edges, True


# Second producer for Java: the scip-java backend (``scip_java``), anchored on
# the identifier token. This arm's records are items, and a constructor named
# ``Circle.Circle`` keys as a constructor, not as its class
# (:mod:`.jvm_merge_key`); ``test_registry_merge_contract`` pins the shape.
@register_analyzer(
    "java",
    capture_symbols_as="java",
    merge=MergeAnchor(name_key=jvm_member_key, span_role=SPAN_ROLE_ITEM, observes=()),
)
def analyze_java(repo_root: Path) -> JavaAnalysisResult:
    """Analyze all Java files in a repository.

    Uses a two-pass approach:
    1. Parse all files and extract symbols into global registry
    2. Detect calls/inheritance and resolve against global symbol registry

    Returns a JavaAnalysisResult with symbols, edges, and provenance.
    If tree-sitter-java is not available, emits a ``UserWarning`` and returns
    a result with ``skipped=True``.
    """
    return _java_analyzer.analyze(repo_root)


@dataclass
class _JavaFileSymbols:
    """What Pass 1 of one Java file found. Its tree goes only as far as the
    process that parsed it: a forked worker sends the rest back, and the
    file is parsed again where it arrives (``tree`` is then ``None``)."""

    source: bytes
    imports: dict[str, str]
    static_imports: dict[str, str]
    wildcard_imports: list[str]
    symbols: list[Symbol]
    tree: Optional["tree_sitter.Tree"] = None

    def __getstate__(self) -> dict[str, Any]:
        return {**self.__dict__, "tree": None}


def _analyze_java_impl(repo_root: Path) -> JavaAnalysisResult:
    """Internal implementation of Java analysis.

    Called by JavaTreeSitterAnalyzer.analyze() after grammar availability
    has been checked by the base class.
    """
    start_time = time.time()

    # Create analysis run for provenance
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    # Check for tree-sitter-java availability
    if not _java_analyzer._check_grammar_available():
        skip_reason = "java analysis skipped: grammar not available. " \
                      "Install the required tree-sitter grammar package."
        warnings.warn(skip_reason, UserWarning, stacklevel=3)
        run.duration_ms = int((time.time() - start_time) * 1000)
        return JavaAnalysisResult(
            run=run,
            skipped=True,
            skip_reason="java tree-sitter grammar not available",
            skip_reason_code=DEPENDENCY_UNAVAILABLE,
        )

    parser = _get_java_parser()
    if parser is None:
        skip_reason = "java analysis skipped: grammar not available. " \
                      "Install the required tree-sitter grammar package."
        warnings.warn(skip_reason, UserWarning, stacklevel=3)
        run.duration_ms = int((time.time() - start_time) * 1000)
        return JavaAnalysisResult(
            run=run,
            skipped=True,
            skip_reason="java tree-sitter grammar not available",
            skip_reason_code=DEPENDENCY_UNAVAILABLE,
        )

    # Pass 1: Parse all files and extract symbols
    parsed_files: list[_ParsedFile] = []
    all_symbols: list[Symbol] = []

    files_analyzed = 0
    files_skipped = 0

    def symbols_of(file_path: Path) -> _JavaFileSymbols | None:
        """Pass 1 of one file (``None`` for a file that is skipped)."""
        try:
            source = file_path.read_bytes()
        except (OSError, IOError) as e:  # pragma: no cover - IO errors hard to trigger in tests
            run.record_failed_file(
                str(file_path.relative_to(repo_root)),
                f"{type(e).__name__}: {e}",
            )
            return None
        # A file that raises is skipped whole: its parsed file and its
        # symbols are added together, last.
        found: _JavaFileSymbols | None = None
        with skipping_failed_file(run, str(file_path.relative_to(repo_root)), "symbols"):
            tree = parser.parse(source)
            record_partial_parse(run, str(file_path.relative_to(repo_root)), tree)  # WI-bulaz
            file_imports = _extract_imports(tree, source)
            file_static_imports = _extract_static_imports(tree, source)
            file_wildcard_imports = _extract_wildcard_imports(tree, source)
            symbols = _extract_symbols(tree, source, file_path, run, repo_root=repo_root)
            populate_docstrings_from_tree(tree.root_node, source, symbols)
            found = _JavaFileSymbols(
                source, file_imports, file_static_imports, file_wildcard_imports, symbols,
                tree,
            )
        return found

    # Each file's Pass 1 reads only the file, so forked workers may share the
    # files out (``files_in_workers``). A worker's file comes back without
    # its tree, so it is parsed again here: the same bytes, the same tree.
    java_files = list(find_java_files(repo_root))
    symbol_outcomes = files_in_workers(java_files, symbols_of, run)
    for index, file_path in enumerate(java_files):
        found = file_outcome(symbol_outcomes, index, file_path, symbols_of, run)
        if found is None:
            files_skipped += 1
            continue
        parsed_files.append(_ParsedFile(
            path=file_path, tree=found.tree or parser.parse(found.source), source=found.source,
            imports=found.imports, static_imports=found.static_imports,
            wildcard_imports=found.wildcard_imports,
        ))
        all_symbols.extend(found.symbols)
        files_analyzed += 1

    # Build global symbol registries
    global_symbols: dict[str, Symbol] = {}
    class_symbols: dict[str, Symbol] = {}
    # Multi-value lookup for extends/implements disambiguation (INV-015)
    class_by_name: dict[str, list[Symbol]] = {}

    # Position-based lookup for enclosing method and type resolution in
    # monorepos (WI-gikuk): an enclosing symbol is found by where it is
    # declared, never by its name.
    symbol_by_position = _java_position_index(all_symbols)

    for sym in all_symbols:
        global_symbols[sym.name] = sym
        if sym.kind in _JAVA_TYPE_SYMBOL_KINDS:
            class_symbols[sym.name] = sym
            if sym.name not in class_by_name:
                class_by_name[sym.name] = []
            class_by_name[sym.name].append(sym)

    # Build per-symbol file imports for extends/implements disambiguation
    # Maps symbol ID -> file-level imports (simple_name -> fqn)
    #
    # Uses a path-to-symbol-IDs index: two linear passes, O(n+m), rather
    # than scanning every symbol for every file, O(n*m), which takes minutes
    # on a large repo.
    sym_file_imports: dict[str, dict[str, str]] = {}
    syms_by_path: dict[str, list[str]] = {}
    file_symbols_by_path: dict[str, list[Symbol]] = {}
    for sym in all_symbols:
        syms_by_path.setdefault(sym.path, []).append(sym.id)
        file_symbols_by_path.setdefault(sym.path, []).append(sym)
    _symbols_by_path = symbols_by_path_index(all_symbols)
    for pf in parsed_files:
        file_imports = pf.imports or {}
        if file_imports:
            for sym_id in syms_by_path.get(str(pf.path), []):
                sym_file_imports[sym_id] = file_imports

    # Build global class inheritance map for inherited field resolution.
    # Maps child class symbol ID -> parent class symbol ID.
    # Build global class field types for inherited field resolution.
    # Maps class symbol ID -> {field_name: type_name}
    #
    # Both are keyed by the class SYMBOL, found by its declaration's position
    # (WI-gikuk). Keyed by the dotted class name, which has no package, two
    # same-named classes in two packages would merge their field tables and
    # keep one parent between them (last file wins).
    global_class_parents: dict[str, str] = {}
    global_class_fields: dict[str, dict[str, str]] = {}
    for pf in parsed_files:
        for node in iter_tree(pf.tree.root_node):
            if node.type == "class_declaration":
                src_sym = _java_symbol_declared_by(node, pf.path, symbol_by_position)
                if src_sym is None:  # pragma: no cover - Pass 1 emits every class
                    continue
                for child in node.children:
                    if child.type == "superclass":
                        for subchild in child.children:
                            if subchild.type == "type_identifier":
                                # Resolve the parent through the child's file
                                dst_sym = _resolve_base_class_java(
                                    _node_text(subchild, pf.source), src_sym,
                                    class_by_name, sym_file_imports,
                                )
                                if dst_sym is not None:
                                    global_class_parents[src_sym.id] = dst_sym.id
                                break
            # Collect field declarations per class, through
            # ``_declared_type_name``, so a generic or inline-qualified field
            # registers its base type for the inherited-field walk, the same
            # reading ``_extract_edges`` gives the file's own fields (INV-vugon).
            elif node.type == "field_declaration":
                owner_sym = _get_enclosing_type_symbol(node, pf.path, symbol_by_position)
                declared_field_type = _declared_type_name(
                    node.child_by_field_name("type"), pf.source,
                )
                if owner_sym is not None and declared_field_type is not None:
                    for child in node.children:
                        if child.type != "variable_declarator":
                            continue
                        vc = child.child_by_field_name("name")
                        if vc is None:  # pragma: no cover - the grammar always names one
                            continue
                        global_class_fields.setdefault(owner_sym.id, {})[
                            _node_text(vc, pf.source)
                        ] = declared_field_type

    # Attach the global_class_fields data to each class symbol's
    # ``meta["fields"]`` so the Tier-2 ``inherited_calls`` linker can walk
    # parents and resolve ``field.method()`` Site-3 calls without re-parsing
    # the AST. This is the single source of truth for "what fields does this
    # class have?": the linker's ``_walk_parents_for_field`` helper reads
    # this meta off the parent class symbols it finds via the ``extends``
    # edges emitted by ``inheritance.py`` (WI-puvil).
    type_by_id: dict[str, Symbol] = {
        s.id: s for s in all_symbols if s.kind in _JAVA_TYPE_SYMBOL_KINDS
    }
    for cls_id, fields_dict in global_class_fields.items():
        cls_sym = type_by_id.get(cls_id)
        if cls_sym is None:  # pragma: no cover - keyed by a type symbol's id
            continue
        if cls_sym.meta is None:
            cls_sym.meta = {}
        cls_sym.meta["fields"] = dict(fields_dict)

    # The method return-type registry is the ONE interface Pass 2 reads a
    # LIBRARY return type through (WI-gajuh), so ``var w = F.makeWriter();
    # w.write()`` types ``w`` across files, and the stub's module slot names
    # ``java.io.FileWriter`` for the I/O-boundary catalogue, which the shared
    # pass (it binds repository methods only) cannot restore. A repository
    # return type is the shared pass's to read (``receiver_origin``).
    #
    # THE CONTRACT, which the library-signature loader below feeds with
    # the same shape: key ``<Owner>.<method>`` -- a project class bare, the
    # way Pass 1 names its methods (``F.makeWriter``); a library owner by its
    # qualified path (``java.net.Socket.getOutputStream``). Value: the
    # returned type's name, QUALIFIED through the DECLARING file's imports
    # (``java.io.FileWriter``) so the caller's imports are never consulted for
    # another file's answer. A return type the declaring file gives no path
    # for is not registered, nor is a repository type. A type
    # parameter is not told apart: ``<T> T get()`` in a file with a wildcard
    # import registers ``T`` as a member of that package.
    project_class_names = frozenset(k.rsplit(".", 1)[-1] for k in class_symbols)
    file_scope: dict[str, tuple[dict[str, str], list[str]]] = {
        str(pf.path): (pf.imports or {}, pf.wildcard_imports or [])
        for pf in parsed_files
    }
    # Every repository type by its qualified path (``q.Outer.Inner``).
    project_type_paths = frozenset(
        sym.qualified_name for sym in all_symbols
        if sym.kind in _JAVA_TYPE_SYMBOL_KINDS and sym.qualified_name
    )
    method_return_type_registry: dict[str, str] = {}
    # Each key's answers, one per declaration of a reference return type:
    # the library type's path, or ``None`` for one the registry does not
    # hold (a repository type, a type its file gives no path for). The key
    # is the package-less name, blind to arity: a row is written only where
    # every declaration of the name gives one and the same library type, so
    # ``ScanParams match(String)`` beside ``String match()`` types no
    # ``match(..)`` call as a ``String``, and two namesake classes that
    # disagree type neither.
    answers: dict[str, set[str | None]] = {}
    for sym in all_symbols:
        if sym.kind != "method" or not sym.meta:
            continue
        ret = sym.meta.get("inferred_return_type") or sym.meta.get("return_type")
        # ``return_type`` is the type as written (``List<Owner>``): the row
        # holds the type's name, so the type arguments go. An array of a
        # type (``List<Owner>[]``) is not that type, and a primitive is no
        # type a receiver is looked up on.
        if (
            not ret or ret == "Object" or str(ret).endswith("]")
            or ret in _JAVA_PRIMITIVE_TYPES
        ):
            continue
        ret_text = without_type_arguments(str(ret))
        # A REPOSITORY type is not registered (ADR-0064 step 1): a receiver
        # that is such a call's result states where it came from
        # (``receiver_origin``), and the shared pass resolves the producing
        # call and reads this return type from the callee's own place, where
        # a run-wide row keyed by the package-less method name could answer
        # for a namesake. Written bare (``Client``), the declaring file gives
        # it no path (``_qualify_receiver_type`` leaves a project class
        # alone); written nested or qualified (``Outer.Inner``, ``p.Client``),
        # its path is a repository type's.
        declaring_imports, declaring_wildcards = file_scope.get(sym.path, ({}, []))
        qualified = _qualify_receiver_type(
            ret_text, declaring_imports, declaring_wildcards, class_symbols,
            project_class_names,
        )
        answers.setdefault(sym.name, set()).add(
            None if qualified in project_type_paths else qualified,
        )
    for key, given in answers.items():
        (only,) = given if len(given) == 1 else (None,)
        if only is not None:
            method_return_type_registry[key] = only

    # The library rows (WI-lalot). They ship ALREADY fully qualified and so
    # deliberately bypass the `_qualify_receiver_type` step above, which resolves
    # an analysed return type against its DECLARING FILE's imports -- a catalogue
    # row has no declaring file. Merged after the analysed rows, so an in-repo
    # declaration always wins.
    for _lib_key, _lib_ret in load_library_signatures("java").items():
        method_return_type_registry.setdefault(_lib_key, _lib_ret)

    # Pass 2: Extract edges using global symbol registry
    # Build resolvers ONCE and share across all files — the registry is frozen
    # after Pass 1, so the suffix index only needs to be built once.
    resolver = NameResolver(global_symbols)
    # Each file's import table, read by the shared call resolution
    # (``import_scopes`` on the result) and by the method references and
    # annotations bound here (``_visible_java_type``).
    import_scopes = {
        str(pf.path): _java_import_scope(pf.tree, pf.source) for pf in parsed_files
    }
    reference_index = _java_reference_index(all_symbols)
    all_edges: list[Edge] = []

    def edges_of(pf: _ParsedFile) -> list[Edge] | None:
        # A file whose edges raise keeps its symbols and adds no edge.
        found: list[Edge] | None = None
        with skipping_failed_file(run, _java_rel(pf.path, repo_root), "edges"):
            edges = _extract_edges(
                pf.tree, pf.source, pf.path, run,
                global_symbols, class_symbols, pf.imports or {},
                resolver=resolver,
                symbol_by_position=symbol_by_position,
                class_by_name=class_by_name,
                sym_file_imports=sym_file_imports,
                class_parents=global_class_parents,
                class_fields=global_class_fields,
                static_imports=pf.static_imports or {},
                wildcard_imports=pf.wildcard_imports or [],
                method_return_type_registry=method_return_type_registry,
                project_class_names=project_class_names,
                file_symbols=file_symbols_by_path.get(str(pf.path), []),
                reference_index=reference_index,
                import_scope=import_scopes[str(pf.path)],
            )
            # Emit module_attr_ref edges for field_access nodes whose base
            # resolves to an imported class or to ``System`` (an implicit
            # java.lang import; WI-lozug).  Pairs with the
            # ``attributes:`` entries in io_primitives/java.yaml
            # (System.out, System.err under logging;
            # System.in under ipc_recv).
            #
            # Deliberate deviation from Go/JS: the callee-skip logic is
            # disabled by passing node kinds that do not occur in Java.
            # The io_boundary pipeline tags callee names against the
            # primitives catalog, and ``println`` / ``print`` are not in
            # the catalog.  If ``System.out`` were skipped when it is the
            # receiver of a method_invocation (the dominant usage
            # pattern), the ``attributes: [out]`` entry would never match.
            # A ``calls`` edge for ``println`` and a ``module_attr_ref``
            # edge for ``System.out`` target different catalog lookups,
            # so no double-count occurs downstream.
            java_imports = {
                **(pf.imports or {}),
                "System": "System",
            }
            file_caller = Symbol(
                id=make_file_id("java", str(pf.path)),
                name=pf.path.name,
                kind="module",
                language="java",
                path=str(pf.path),
                span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                line_span=1,
            )
            emit_module_attribute_refs(
                pf.tree.root_node,
                pf.source,
                java_imports,
                file_caller,
                "java",
                edges,
                node_kinds=("field_access",),
                object_field_names=("object",),
                property_field_names=("field",),
                pass_id=PASS_ID,
                run_id=run.execution_id,
                call_node_kinds=("__never_match_java__",),
                call_function_field_names=("__unused__",),
                # Record the call a stream is handed to, or whose receiver it is
                # (``System.out.println(x)``: the field_access is the
                # method_invocation's ``object``; INV-hopib).
                carrier_call_kinds=("method_invocation", "object_creation_expression"),
                carrier_receiver_fields=("object",),
                # Anchor each read to the callable that performs it (INV-fafol).
                enclosing_symbols=symbols_for_path(
                    _symbols_by_path, str(pf.path),
                    str(pf.path.relative_to(repo_root))
                    if pf.path.is_absolute() else str(pf.path),
                ),
            )
            # ADR-0015 Tier 1: annotate edges with dataflow access modes
            _java_df = _get_dataflow_config("java")
            if _java_df is not None:
                edges = _annotate_dataflow(edges, pf.tree, pf.source, _java_df)
            # Surface import declarations as `imports` edges (kept out of the
            # dataflow pass above — imports carry no read/write access mode;
            # INV-gojit).
            edges.extend(_extract_import_edges(pf.tree, pf.source, pf.path, run))
            found = edges
        return found

    # Each file's Pass 2 returns its edges, so forked workers may share the
    # files out (``files_in_workers``); they are added here in file order.
    edge_outcomes = files_in_workers(parsed_files, edges_of, run)
    for index, pf in enumerate(parsed_files):
        found = file_outcome(edge_outcomes, index, pf, edges_of, run)
        if found is not None:
            all_edges.extend(found)

    # Extract annotation edges (INV-012: decorators metadata -> decorated_by edges)
    annotation_edges = _extract_annotation_edges(
        all_symbols, import_scopes, reference_index, run,
    )
    all_edges.extend(annotation_edges)

    run.files_analyzed = files_analyzed
    run.files_skipped = files_skipped
    run.duration_ms = int((time.time() - start_time) * 1000)

    # Parse Gradle/Maven deps for the boundary nodes' directness stamp
    from hypergumbo_lang_mainstream.jvm_deps import parse_jvm_dependencies
    jvm_manifest = parse_jvm_dependencies(repo_root)

    return JavaAnalysisResult(
        symbols=all_symbols,
        edges=all_edges,
        run=run,
        dependency_manifest=jvm_manifest if jvm_manifest.entries else None,
        # Every file's imports, for the shared call resolution (ADR-0064): a
        # file with no import still hands over an empty table, which says
        # that its calls are reported for that pass to resolve.
        import_scopes=import_scopes,
    )
