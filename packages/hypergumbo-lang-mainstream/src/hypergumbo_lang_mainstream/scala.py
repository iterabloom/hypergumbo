# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scala analysis pass using tree-sitter-scala.

This analyzer uses tree-sitter to parse Scala files and extract:
- Function definitions (def)
- Class definitions (class)
- Object definitions (object)
- Trait definitions (trait)
- Method definitions (inside classes/objects/traits)
- Secondary constructors (def this(...), kind=constructor)
- Anonymous classes (``new T { def m = .. }``): one ``class`` node per
  instance some emitted ``def`` is a member of, named by the chain from the
  nearest named type down to it (``Dec.emap.new Dec``,
  ``_scala_member_owner``), with ``meta["anonymous"]``, the types it
  instantiates as ``base_classes``, no qualified name, not exported. Its
  methods are named under it (``Dec.emap.new Dec.decode``), so a call typed
  ``T`` finds ``T``'s own ``m`` and the linkers reach the override by
  dispatch, as for a named subclass. The analyzer draws no edge for it:
  containment, ``implements`` and ``dispatches_to`` come from the linkers
- Scala 3 enums (kind=enum) with one ``field`` symbol per case, and
  ``given`` instances (kind=instance; the given's type, type parameters and
  ``using`` clauses hashed as a ``def``'s signature), so their bodies' val/var members have
  an owner (a ``def`` in an enum or given body is not owned by it). An
  anonymous given is named as the compiler names it (``given Ord[Long]`` is
  ``given_Ord_Long``, ``_scala_given_name``; WI-nugod). One the grammar did
  not parse whole (``given T with { .. }``) or one local to a body has no
  symbol.
- val/var declarations: ``field`` inside a class/object/trait/enum/given
  body, ``variable`` at top level (local bindings are skipped); a class
  parameter that is a member (``val`` / ``var``, or a case class's first
  clause) is a ``field`` too (WI-nugod)
- Not symbols: a ``def`` or ``val`` a structural type or a refinement lists
  (``r: { def close(): Unit }``), which declares nothing; read as a member,
  it would be a method of the type around it (WI-nugod)
- Function call relationships
- Import statements
- Annotations/decorators (into symbol meta["decorators"], for functions, methods, classes, and val/var fields)
- Inheritance: extends/with base classes and traits (into symbol meta["base_classes"], for classes,
  traits, objects and enums), one entry per parent in every form the grammar parses, by the
  name written with type and constructor arguments dropped: ``A``, a stable path
  (``IOApp.Simple``, ``a.b.C``), ``a.B[T]`` -> ``a.B``, ``a.B(x)`` -> ``a.B``, a
  projection ``Outer#Inner`` -> ``Outer.Inner``, Scala 3 ``extends A, B``, an annotated or
  parenthesised ``with`` compound (``_parent_type_names``). ``derives`` and self-types are not
  parents. A framework row keyed on the dotted name (http4s ``^IOApp\\.Simple$``) matches it
  as written; the inheritance linker binds a dotted parent only to an in-repo type whose
  qualified name fits the path (so ``EndpointTransput.Atom`` is not any other ``Atom``)

Modifiers (access/abstract/final/sealed/override/implicit/lazy/case) are
captured on Symbol.modifiers, and parameter/variable types -- declared, or
inferred from a declared return type (WI-gokop) -- are tracked to
disambiguate type-qualified method calls.

If tree-sitter with Scala support is not installed, the analyzer warns and
returns a skipped result (``skip_reason_code=DEPENDENCY_UNAVAILABLE``).

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract functions, classes, objects, traits, enums, givens and
   val/var members, with signatures. Each ``def``'s declared return type, and
   each typed member ``val`` or class parameter, feeds the base return-type
   registry (``_extract_scala_return_type_name``), qualified through the
   declaring file's imports; the element of a container it returns
   (``Seq[File]`` -> ``File``) feeds a scala-local element registry.
2. Pass 2: Extract call edges, import edges, each file's import table, and
   eta-expansion references edges
   - A name passed as a call argument (``handleWith(createItem)``,
     ``handleExceptions(handler)``, ``mapping(..)(Data.fromForm)``,
     ``f(this.handler)``, ``f(x = handler)``) gets a ``references`` edge from
     the code holding the call to the project function, method or field it
     names: the enclosing type's member, else the one top-level function of
     that name. A name a parameter, lambda, pattern or local ``val`` binds is
     that local value. Evidence ``eta_expansion`` for a function or method
     (with parameters or none: whether it has any is not read off the
     rendered signature, ADR-0058),
     ``ast_name_read`` for a field (its value).
     The explicit ``f _`` has its own emitter; both are anchored as calls are.
   - A method call's receiver is typed by :class:`_ScalaReceiverTyper`: the
     nearest lexical binder when its type can be said, else the declared
     map of what is in scope (``ScopedVarTypes``); an inferred ``val``, a call result, a chained
     receiver, a parameterless member, ``this`` and ``asInstanceOf[T]`` are
     typed through the registry, a companion's ``apply`` (``Foo(..)``, by
     argument count, else the case class ``Foo``), a summoner
     (``Show[Int]``, the ``apply`` with only implicit clauses) and a curried
     call (``f(a)(b)``, the ``def`` whose clauses it writes) through the
     declarations,
     and a ``for`` generator, a one-parameter
     lambda / ``case`` / ``_`` of an element-passing call and a ``.get`` /
     ``.head`` projection through the element registry. The
     registry also carries java.yaml's library-signature rows, read through
     ``library_signatures.ROW_PARENTS`` and keyed by the owner's qualified
     path, so a LIBRARY owner (its import, an inline path, or java.lang) is
     asked under that path first: ``Runtime.getRuntime().exec(c)`` reaches
     the ``subprocess`` row (WI-jubim).
   - WHICH DECLARATION A CALL MEANS (ADR-0064). The analyzer binds a call
     only on Scala's own scoping, read by POSITION: a bare ``f(..)`` is the
     ``def`` of that name the nearest block or type around the call declares
     (the type the call is written in: ``own_type``; a local ``def``, an
     enclosing type, the file's top: ``lexical_scope``); a member a
     one-name import of an object THIS file declares around the call brings
     in (``import Companion._`` in a class body: ``import``); ``this.m()``
     the type's own ``def m``; ``this(..)`` in a secondary constructor
     another ``def this``. Of overloads, the one that can take the argument
     count (:func:`_scala_taking`: a default or a repeated parameter makes a
     ``def`` take several counts, and the count prefers none); when several
     can, none: Scala chooses among them by
     their first clause's parameter types, which nothing here judges, so the
     call is a stub with them as ``candidates`` and the type declaring them
     as ``enclosing_class``, and the shared pass, which judges Scala
     (``argument_fit.judges``), binds one or keeps the tie (ADR-0064 ruling
     4). A call with no count (a sequence passed whole, ``f(xs: _*)``) can be
     any of them, so several are a tie as well. A name a parameter, a
     lambda, a ``case`` or ``for`` binder or a local ``val`` binds is a call
     of that value: no edge and no stub. A ``val`` is never a call's target
     (WI-jusus). Every other call is REPORTED with facts
     (``make_unresolved_edge``) and the shared linkers decide through each
     file's import table (:func:`_scala_import_scope`, handed over in
     ``AnalysisResult.import_scopes``): ``receiver_type_hint`` (the type the
     file establishes for the receiver; a return-type registry entry its
     declaring file wrote bare is written as the one declaration it can be
     there, :func:`_qualified_in_context`), ``qualifier`` (an untyped receiver
     path ending in a capitalised name: ``Factory.make()``, ``a.b.Util.f()``),
     ``enclosing_class`` with ``enclosing_class_id`` (the type found by
     position: a class and its companion share a name and a qualified name)
     for a bare call and ``this.m()``, ``super_receiver`` for ``super.m()``,
     and ``argument_count`` on every stub of a call that writes an argument
     clause (``meta["parameters"]`` of a ``def`` is its FIRST clause: a call
     writes one clause at a time); a sequence passed whole (``xs: _*``) and a
     parameterless library call written without parentheses carry none.
     ``new Foo(x)``
     is an unresolved ``instantiates`` stub of the type as written. ``xs map
     f`` (an alphanumeric infix operator) and ``f[T](x)`` are calls like
     ``xs.map(f)`` and ``f(x)``. A bare ``Foo(x)`` that names no ``def``
     around it (a case class's or a companion's ``apply``) is a bare stub
     too: the shared pass says whether ``Foo`` is a function or a type of the
     caller's package, of an import, or nothing. Nothing binds a callee by
     its name among the run's declarations. The receiver typer reads them by
     name, taking every declaration of the name when the file places none,
     only to type a receiver or a call's result, and to list as
     ``candidates`` a tie between a case class's synthesised ``apply`` and
     one its companion declares (``companion_tie``). Such a stub stays
     unresolved for the shared pass. The name step is off
     (``library_names_screened`` false): no screen of the standard
     library's member names is kept.
   - A reported method call's ``ExternalRef`` module slot carries the
     receiver's type when the file qualifies it (an import, or an inline
     ``java.io.File``), else the owner of a static call: the file's import
     (``Files.readAllBytes``), java.lang's closed list (``System.getenv``),
     ``scala._``'s implicit ``Console`` / ``Predef`` unless a project type or
     an import binds the name, or a fully-qualified inline path under
     ``scala`` / ``java`` / ``javax``. An import inside a block, a class or
     an object body, of a name the file does not also import at top level,
     is in force from the end of the import to the end of that body
     (``_block_scoped_imports``). The edge pass reads, at each node, the
     imports in force there (``_imports_in_force``), so this slot, the
     ``System`` / ``Console`` rules below and ``_is_project_type`` see a
     block's import only inside it. The table handed to the shared pass has
     one scope per file and records a block's import for the whole file
     (``_scala_import_scope``), leaving out a name two imports bind to
     different declarations.
   - A call in no function is anchored on the class/object/trait/enum whose
     body holds it (``_TYPE_BODY_NODES``), else on the file (INV-bamij).
     That type is then the enclosing class of its bare calls, so a ``val``
     initialiser or an ``object X extends App`` statement reaches the type's
     own methods (an akka ``val routes = ... complete(search(q))``). Reading
     the owner off the anchor's name as if it were a method's would leave
     every such call external.
   - A parameterless call written without parentheses
     (``Runtime.getRuntime.availableProcessors``) parses as a member access;
     it becomes an unresolved ``method`` call edge on its library owner only
     when a library row declares that member a method
     (``is_known_library_method``). Any other bare member access emits no
     call edge.
   - ``System.err.println(k)`` is a call on ``java.io.PrintStream`` stamped
     ``io_target_kind: std_stream`` (java.yaml's PrintStream rows require
     it), and ``System.out`` / ``.err`` / ``.in`` read as values become
     ``module_attr_ref`` edges through the shared
     ``emit_module_attribute_refs`` (WI-rabum, java's WI-dorus / WI-lozug).
     ``scala.Console`` (bare ``Console`` unless a project type or an import
     binds the name) is treated the same: ``Console.err.println(k)`` is a
     std-stream call and ``Console.out`` / ``.err`` / ``.in`` are attribute
     reads. Only those three stream FIELDS are attributes: scala writes
     ``System.currentTimeMillis`` without parentheses, and that is a call.

Identity (WI-tusad): every stable_id hashes the FULL chain of enclosing
scopes (``_scala_scope``: block packages, classes, objects, traits, enums,
givens, functions), never the nearest owner alone, which two nested
``object Inner`` (or ``class Inner``) in different outer types share. An
``object`` and a named ``given`` (``instance``) mint ``make_typed_stable_id``
over it; methods, fields and enum cases hash ``A.Inner.go``, not their emitted
name ``Inner.go``; classes, traits and enums mint
``overload_arity.scoped_table_stable_id`` over it, so deleting one outer class
does not move another's nested ``Inner``'s id or its members' (INV-fabih). For
a member of a top-level type, and a top-level type, the chain is the nearest
owner. Emitted names keep the nearest owner. A ``def`` labels the chain by
its name and hashed signature (``f(Int)Int``, ``this(String)``; ``()`` keeps
the bare name), a ``val`` / ``var`` by ``val p``, and a companion object
(one with a class, trait or enum of its name beside it) by ``companion A``,
as Kotlin's is, so the locals of two
overloads, two secondary constructors or two vals do not tie (history:
WI-finam).

Declared names (ADR-0064). Every symbol but the file's and an anonymous
class's (which no reference can name, ADR-0032: its ``qualified_name`` is
``None``) records its full declared name in ``qualified_name``: the header
package, then the names of the scopes around it (a braced package, a type, a
``def``, a package object), then its own (``a.b.Obj.Deferred.go``,
``a.util.f`` for a member of ``package object util``, ``a.b.C.this``). No
stable id hashes it, nor the header package, so writing it moves no id
(pinned in ``test_scala_call_facts.py``); ``Symbol.name`` keeps the nearest
owner. A member of an anonymous class keeps the same names-only chain, which
leaves the instance out (``anon.Dec.emap.decode``): the shared call pass
takes a caller's lexical, package and import scope from its qualified name,
so a member without one would have every call written in it unscoped. The
chain can equal a named member's (an instance a ``val`` of the companion
holds: ``anon.Dec.decode``, the trait's own ``decode``'s); ``Symbol.name``
does not share it.

The typed tier hashes a ``def``'s signature text (``_extract_scala_signature``,
normalized by ``normalize_scala_signature``) and a member ``val`` / ``var``'s
declared type. Every type is written as its source text whatever its node
kind, one parenthesised group per parameter clause with its ``implicit`` /
``using`` keyword, an extension method's receiver clauses first, and the return
type of a ``def`` with no parameter clause. A renderer that drops a type of
some kind makes two ``def``s differing only there share an id. Parameter names, default values, ``inline`` and parameter
annotations are not hashed. A ``def``'s own type-parameter clause is: each
type parameter is written as its position and the clause, bounds included,
goes in front of the signature (``normalize_with_type_parameters``;
``def f[T <: Number](x: T): Int`` hashes ``[$0 <: Number]($0)Int``), so two
overloads that differ only in a bound hash apart and renaming a type
parameter moves no id.

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides the Scala-specific extraction
logic, plus a per-run file-to-package map (reset at the start of each
``analyze()``, since the analyzer is a module singleton) that decides
whether a name is a project type (``_is_project_type``) for the module-slot
and ``System`` / ``Console`` rules above: an explicit import of a path outside
the project outranks a same-named project type.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-scala package for grammar
- Two-pass allows cross-file call resolution
- Same pattern as other tree-sitter analyzers for consistency

IMPORTED TYPE NAMES (WI-palus). Every type a typed
stable id hashes is written through the file's imports (selectors and renames) and ``java.lang._`` / ``scala._`` / ``Predef._``
(``_scala_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written.
"""
from __future__ import annotations

import dataclasses
from collections import Counter
from collections.abc import Callable, Container, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Final, Iterable, Iterator, NamedTuple, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.library_signatures import is_community_token
from hypergumbo_core.ir import Edge, ExternalRef, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    normalize_with_type_parameters,
    find_matching_paren,
    AnalysisResult,
    FileAnalysis,
    SymbolsAt,
    TreeSitterAnalyzer,
    ancestor_labels,
    layout_free,
    emit_module_attribute_refs,
    find_child_by_type,
    iter_tree,
    file_anchor_symbol,
    enclosing_declared_symbol,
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
    FileTypeNames,
    canonical_type_names,
    file_type_names,
    resolving_type_names,
)
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, narrow_by_arity, parameter_entry, scoped_table_stable_id,
)
from hypergumbo_core.paths import normalize_path
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.var_scope import ScopedVarTypes
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_lang_mainstream.jvm_implicit_imports import (
    JAVA_LANG_SYSTEM_FIELDS,
    PRINT_STREAM_TYPE,
    SCALA_SHADOWED_JAVA_LANG,
    STD_STREAM_TARGET_KIND,
    bare_system_is_java_lang,
    inline_qualified_owner,
    is_known_library_method,
    is_std_output_receiver,
    java_lang_system_aliases,
    scala_default_spellings,
    static_owner_module,
)

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("scala")

#: Templates whose BODY anchors a call that sits in no function (every
#: ``val`` in an ``object`` is an initialiser; INV-bamij).
_TYPE_BODY_NODES: frozenset[str] = frozenset({
    "object_definition", "class_definition", "trait_definition", "enum_definition",
})


def find_scala_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Scala files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _parent_type_names(type_node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The type names one parent-type node of an ``extends`` clause denotes.

    The name is the one written, type arguments dropped: ``A``, the stable
    path ``IOApp.Simple`` / ``a.b.C`` (a ``stable_type_identifier``), ``A``
    of ``A[T]`` and ``a.B`` of ``a.B[T]`` (a ``generic_type`` over either), a
    projection ``Outer#Inner`` written with the path separator, ``Outer.Inner``
    (the form the inheritance linker and a class's ``qualified_name`` use), the
    type under an annotation or one pair of parentheses, and each part of a
    ``with`` compound. Any other type node (a function, tuple or singleton
    type) names no parent class and yields nothing.
    """
    kind = type_node.type
    if kind in ("type_identifier", "stable_type_identifier", "projected_type"):
        return ["".join(node_text(type_node, source).split()).replace("#", ".")]
    if kind == "compound_type":
        return [n for c in type_node.named_children for n in _parent_type_names(c, source)]
    if kind in ("generic_type", "annotated_type") or (
        kind == "tuple_type" and type_node.named_child_count == 1
    ):
        return _parent_type_names(type_node.named_children[0], source)
    return []


def _extract_extends_clause(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Base class / trait names of a class, object, trait or enum's ``extends``.

    One entry per parent, in source order, by :func:`_parent_type_names`:
    ``extends A with b.C`` and Scala 3's ``extends A, b.C`` give
    ``["A", "b.C"]``. A parent's constructor arguments (``A(x)``) are an
    ``arguments`` sibling and are skipped. ``derives`` (type-class derivation)
    and a self-type (``self: T =>``) are not parents and are not read.
    """
    extends_clause = find_child_by_type(node, "extends_clause")
    if extends_clause is None:
        return []
    return [
        name
        for child in extends_clause.named_children
        for name in _parent_type_names(child, source)
    ]


def _extract_import_hints(
    tree: "tree_sitter.Tree",
    source: bytes,
) -> dict[str, str]:
    """Extract import statements for disambiguation.

    In Scala:
        import package.ClassName -> ClassName maps to package.ClassName
        import package.{A, B} -> A, B map to their full paths
        import package.{A => Alias} -> Alias maps to package.A

    Returns a dict mapping short names to full qualified paths.

    An import inside a block holds in that block (:func:`_block_scoped_imports`):
    it is in this file-wide map only when every block that imports the name
    imports the same path.
    """
    hints: dict[str, str] = {}
    for node in iter_tree(tree.root_node):
        if node.type == "import_declaration" and _is_top_level_import(node):
            hints.update(_import_declaration_hints(node, source))
    for name, spans in _block_scoped_imports(tree.root_node, source).items():
        paths = {span[2] for span in spans}
        if len(paths) == 1:
            hints[name] = paths.pop()
    return hints


def _import_declaration_hints(node: "tree_sitter.Node", source: bytes) -> dict[str, str]:
    """The short-name -> path hints ONE ``import_declaration`` makes."""
    hints: dict[str, str] = {}
    identifiers: list[str] = []
    has_selectors = False

    for child in node.children:
        if child.type == "identifier":
            identifiers.append(node_text(child, source))
        elif child.type == "namespace_selectors":
            has_selectors = True
            base_path = ".".join(identifiers)
            for selector in child.children:
                if selector.type == "arrow_renamed_identifier":
                    names = [sub for sub in selector.children if sub.type == "identifier"]
                    if len(names) >= 2:
                        original = node_text(names[0], source)
                        alias = node_text(names[-1], source)
                        full_path = f"{base_path}.{original}"
                        hints[alias] = full_path
                elif selector.type == "identifier":
                    name = node_text(selector, source)
                    full_path = f"{base_path}.{name}"
                    hints[name] = full_path

    if identifiers and not has_selectors:
        full_path = ".".join(identifiers)
        short_name = identifiers[-1]
        hints[short_name] = full_path

    return hints


def _scala_import_bindings(
    tree: "tree_sitter.Tree", source: bytes,
) -> list[tuple[str, str]]:
    """What each import binds, for a typed stable id (WI-palus): ``import
    a.b.Foo`` binds ``Foo``; ``import a.b.{X, Y => Z}`` binds ``X`` and ``Z``
    (to ``a.b.Y``); scala 3's ``import a.b.T as U`` binds ``U``. A wildcard
    (``a.b._``, ``a.b.*``, a ``_`` / ``*`` / ``given`` selector) and a hidden
    name (``Y => _``) bind nothing. (:func:`_import_declaration_hints`, the
    call resolver's map, reads a wildcard import as binding its package's last
    name and does not read ``as``.) The path is the import's text: a relative
    import keeps its relative path."""
    bindings: list[tuple[str, str]] = []
    for node in iter_tree(tree.root_node):
        if node.type != "import_declaration":
            continue
        prefix: list[str] = []
        for child in node.children:
            if child.type == "identifier":
                prefix.append(node_text(child, source))
            elif child.type == "as_renamed_identifier":
                names = [c for c in child.children if c.type == "identifier"]
                if len(names) == 2:
                    path = ".".join([*prefix, node_text(names[0], source)])
                    bindings.append((node_text(names[1], source), path))
                prefix = []
            elif child.type == "namespace_selectors":
                for selector in child.children:
                    if selector.type == "identifier":
                        name = node_text(selector, source)
                        bindings.append((name, ".".join([*prefix, name])))
                    elif selector.type == "arrow_renamed_identifier":
                        names = [c for c in selector.children if c.type == "identifier"]
                        if len(names) == 2:
                            path = ".".join([*prefix, node_text(names[0], source)])
                            bindings.append((node_text(names[1], source), path))
                prefix = []
            elif child.type == "namespace_wildcard":
                prefix = []
        if prefix:
            bindings.append((prefix[-1], ".".join(prefix)))
    return bindings


#: The node types that declare a type name in a Scala file.
_SCALA_TYPE_DECLARATION_NODES = frozenset({
    "class_definition", "object_definition", "trait_definition",
    "enum_definition", "type_definition",
})


def _scala_type_names(tree: "tree_sitter.Tree", source: bytes) -> FileTypeNames:
    """What the file's imports make a type name mean (WI-palus).

    Bound: :func:`_scala_import_bindings`. Defaults: ``java.lang._``,
    ``scala._`` and ``Predef._`` (:func:`jvm_implicit_imports.scala_default_spellings`),
    so ``scala.Int`` and ``java.lang.String`` are hashed as ``Int`` and
    ``String``. Declared: every class, object, trait, enum and type member the
    file declares, which keeps its name. ``'`` opens no string (a symbol
    literal). Root: ``_root_.``: ``Option[_root_.scala.Int]`` hashes as
    ``Option[Int]``, a default type spelled from the root folding like its
    other spellings (WI-jogih). A rooted chain that is no default is kept as
    written, the root included.
    """
    declared = set()
    for node in iter_tree(tree.root_node):
        if node.type in _SCALA_TYPE_DECLARATION_NODES:
            name = next(
                (c for c in node.children if c.type in ("identifier", "type_identifier")),
                None,
            )
            if name is not None:
                declared.add(node_text(name, source))
    return file_type_names(
        _scala_import_bindings(tree, source), declared=declared,
        defaults=scala_default_spellings(), quotes=_SCALA_QUOTES, root=_SCALA_ROOT,
    )


#: Scala's name for the root package (``_root_.scala.Int``): a chain written
#: after it is resolved from the root (``FileTypeNames.root``), so a default
#: type spelled from the root folds like its other spellings.
_SCALA_ROOT: Final = "_root_."


#: Where a TOP-LEVEL import sits: the file itself, or a braced package's body.
_TOP_LEVEL_IMPORT_PARENTS = ("compilation_unit",)


def _is_top_level_import(node: "tree_sitter.Node") -> bool:
    """Whether an ``import_declaration`` is in force for the whole file: at the
    top of the compilation unit, or in a package clause's body."""
    parent = node.parent
    if parent is None:  # pragma: no cover - an import always has a parent
        return True
    return parent.type in _TOP_LEVEL_IMPORT_PARENTS or (
        parent.type == "template_body" and parent.parent is not None
        and parent.parent.type == "package_clause")


def _block_scoped_imports(
    root: "tree_sitter.Node", source: bytes,
) -> "dict[str, list[tuple[int, int, str]]]":
    """Names imported ONLY inside a block, class or object body, mapped to
    where each such import applies -- from the end of the import to the end of
    its enclosing body -- and the path it names there.

    An import inside a block is in force in that block only: one used to
    REFUSE a binding (WI-tipoh) must not refuse ``zio.Promise`` calls elsewhere
    in the file, and two blocks that import one name from two packages mean two
    things by it (``import scala.util.Random.{nextInt => pick}`` in one
    method, ``import scala.math.{abs => pick}`` in another). A name also
    imported at top level is left out: the file-wide reading stands for it.
    """
    top: set[str] = set()
    scoped: dict[str, list[tuple[int, int, str]]] = {}
    for node in iter_tree(root):
        if node.type != "import_declaration" or node.parent is None:
            continue
        is_top = _is_top_level_import(node)
        for name, path in _import_declaration_hints(node, source).items():
            if is_top:
                top.add(name)
            else:
                scoped.setdefault(name, []).append(
                    (node.end_byte, node.parent.end_byte, path))
    return {name: spans for name, spans in scoped.items() if name not in top}


def _imports_in_force(
    file_aliases: "dict[str, str]",
    scoped: "dict[str, list[tuple[int, int, str]]]",
    at: "tree_sitter.Node",
) -> "dict[str, str]":
    """The import table a node reads: the file's, without the names imported
    only in blocks, plus those whose import is in force at ``at`` (the
    innermost one, when blocks nest)."""
    view = {name: path for name, path in file_aliases.items() if name not in scoped}
    for name, spans in scoped.items():
        in_force = [span for span in spans if span[0] <= at.start_byte < span[1]]
        if in_force:
            view[name] = min(in_force, key=lambda span: span[1] - span[0])[2]
    return view


def _extract_annotation_info(
    annotation_node: "tree_sitter.Node", source: bytes,
) -> dict[str, object]:
    """Extract annotation name, args, and kwargs from a Scala annotation node.

    Scala annotations have two forms:
    1. Simple: ``annotation → @ + type_identifier`` (e.g., ``@Inject``)
    2. With args: ``annotation → @ + type_identifier + arguments`` (e.g., ``@deprecated("old", "2.0")``)
    """
    name = ""
    args: list[object] = []
    kwargs: dict[str, object] = {}

    for child in annotation_node.children:
        if child.type == "type_identifier":
            name = node_text(child, source)
        elif child.type == "arguments":
            for arg_child in child.children:
                if arg_child.type == "string":
                    # Scala string node text includes quotes: strip them
                    raw = node_text(arg_child, source)
                    args.append(raw.strip('"'))
                elif arg_child.type == "identifier":
                    args.append(node_text(arg_child, source))
                elif arg_child.type == "assignment_expression":
                    # key = value (e.g., @Table(name = "users"))
                    parts = [c for c in arg_child.children if c.type != "="]
                    if len(parts) >= 2:
                        key = node_text(parts[0], source)
                        val_node = parts[1]
                        val = (
                            node_text(val_node, source).strip('"')
                            if val_node.type == "string"
                            else node_text(val_node, source)
                        )
                        kwargs[key] = val

    return {"name": name, "args": args, "kwargs": kwargs}


#: Types Scala imports IMPLICITLY -- ``scala.Predef._``, ``scala._``,
#: ``java.lang._`` -- which therefore appear in NO import line.
#:
#: WHY A GENERIC BASE IS DENIED WHEN IT IS ONE OF THESE. Type extraction reads
#: a ``generic_type``'s base, so ``val m: Map[String, X]`` would contribute
#: ``Map``. That name cannot qualify -- there is no import to look it up in --
#: so it adds NOTHING to the module slot. What it does instead is let the
#: receiver typing, whose registry is keyed by simple owner names, take the
#: name for a project type: in a project that declares its own ``Map`` with a
#: ``get``, every standard-library ``Map[K,V]`` receiver would be typed as
#: that ``Map`` and its ``.get`` calls bound there. A project that happens to
#: define no such collider is lucky, not safe.
#:
#: SCOPED TO THE GENERIC BASE, DELIBERATELY. An explicitly ANNOTATED bare
#: ``val x: Map = ...`` is untouched: the programmer wrote that name (the
#: INV-fahub / WI-bihit population), and narrowing it is a separate decision.
#: This denies only names that would be INVENTED from a type argument.
_SCALA_IMPLICIT_IMPORT_TYPES = frozenset({
    "Map", "List", "Set", "Seq", "Vector", "Array", "Option", "Some", "Either",
    "Left", "Right", "Iterable", "Iterator", "Stream", "Range", "String",
    "Int", "Long", "Boolean", "Double", "Float", "Char", "Byte", "Short",
    "Unit", "Any", "AnyRef", "AnyVal", "Nothing", "Null", "Throwable",
    "Exception", "Error", "Thread", "Class", "Object", "Tuple2", "Function1",
})

#: The objects ``scala._`` puts in scope with no import, by simple name
#: (WI-tunul). scala imports ``java.lang._``, then ``scala._``, then
#: ``Predef._``, so ``Console.println(k)`` is ``scala.Console``'s and a bare
#: ``println(k)`` is ``scala.Predef``'s unless something nearer binds the name.
_SCALA_IMPLICIT_OBJECTS: "dict[str, str]" = {
    "Console": "scala.Console", "Predef": "scala.Predef",
}

#: ``scala.Console``'s stream VALUES: the process's own stdout / stderr, the
#: PrintStreams ``System.out`` / ``System.err`` hold by default.
_SCALA_CONSOLE_STREAMS = frozenset({"out", "err"})

#: The type-node kinds a declared Scala type can take. ``type_identifier`` is
#: the bare one; a qualified (``java.io.File``) or generic (``Buffer[String]``)
#: type parses to one of the other two, and a site that does not read them
#: loses the hint entirely (WI-pokam).
_SCALA_TYPE_NODES = ("type_identifier", "stable_type_identifier", "generic_type")


class _ScalaFile(NamedTuple):
    """What an import check needs to know about one analysed file (WI-tipoh)."""

    #: Its package: ``""`` for the root package, ``None`` when unknown.
    package: "str | None"
    #: The simple names of the classes, objects and traits it declares.
    types: "frozenset[str]"


def _is_project_type(
    name: str,
    global_symbols: dict[str, Symbol],
    import_aliases: "dict[str, str] | None" = None,
    file_packages: "dict[str, _ScalaFile] | None" = None,
    project_packages: "frozenset[str]" = frozenset(),
) -> bool:
    """Whether ``name`` is a project class, object or trait for this file.

    A same-package type shadows a default import in scala, so a project
    ``object System`` must not be read as ``java.lang.System`` (WI-kilap). An
    EXPLICIT import of a path OUTSIDE the project outranks a same-named project
    type (WI-tipoh): ``import scala.sys.process.Process`` then
    ``Process.apply(c)`` is the stdlib's, whatever the project names
    ``Process``. An import of a PROJECT path keeps the name a project type even
    when the registry holds a different same-named one, so a call on it
    (``Utils.x`` on an imported ``org.apache.spark.util.Utils``) keeps the
    placeholder slot the Tier-2 linkers resolve from.
    """
    sym = global_symbols.get(name)
    if sym is None or sym.kind not in ("class", "object", "trait"):
        return False
    imported = (import_aliases or {}).get(name)
    if imported is None or not _import_names_elsewhere(sym, imported, file_packages, import_aliases):
        return True
    return _import_names_project_path(imported, project_packages)


def _package_readings(file_packages: "dict[str, _ScalaFile]") -> "frozenset[str]":
    """Every package the project declares, and every trailing run of its segments,
    which is what a RELATIVE import may start with."""
    readings: set[str] = set()
    for package, _types in file_packages.values():
        if package:
            segments = package.split(".")
            readings.update(".".join(segments[i:]) for i in range(len(segments)))
    return frozenset(readings)


def _import_names_project_path(imported: str, project_packages: "frozenset[str]") -> bool:
    """Whether some reading of the import's package part lies in a package the
    project declares. ``project_packages`` is :func:`_package_readings`."""
    parts = imported.removeprefix("_root_.").split(".")[:-1]
    return any(".".join(parts[:k]) in project_packages for k in range(1, len(parts) + 1))


def _scala_file_package(root: "tree_sitter.Node", source: bytes) -> "str | None":
    """The package a file's top-level definitions live in: ``""`` for the root
    package, ``None`` when one name cannot say.

    Chained header clauses make one package (``package org.apache.spark`` then
    ``package sql`` is ``org.apache.spark.sql``). A braced ``package a { ... }``
    counts only when it is the file's sole definition, since otherwise the
    file holds definitions in more than one package.
    """
    parts: list[str] = []
    braced = 0
    others = 0
    for child in root.children:
        if child.type == "package_clause":
            ident = find_child_by_type(child, "package_identifier")
            if ident is None:  # pragma: no cover - the grammar always names it
                return None
            parts.append(node_text(ident, source))
            if find_child_by_type(child, "template_body") is not None:
                braced += 1
        elif child.type not in ("import_declaration", "comment", "block_comment"):
            others += 1
    if braced and (braced > 1 or others):
        return None
    return ".".join(parts)


def _scala_header_package(root: "tree_sitter.Node", source: bytes) -> str:
    """The package the file's HEADER clauses name, ``""`` for none: ``package
    a.b`` is ``a.b``, and chained ``package a`` / ``package b`` is ``a.b``. A
    braced ``package c { ... }`` is not part of it: it is a scope of its own,
    and :func:`_scala_scope` labels it (counting it here as well would name
    a file's only class ``a.a.C``)."""
    return ".".join(
        node_text(ident, source)
        for child in root.children
        if child.type == "package_clause" and find_child_by_type(child, "template_body") is None
        and (ident := find_child_by_type(child, "package_identifier")) is not None
    )


#: How a file states its package, by the form of its package clauses
#: (:func:`_scala_package_form`).
_FORM_NONE: Final = "none"
_FORM_SINGLE: Final = "single"
_FORM_SINGLE_BRACED: Final = "single_braced"
_FORM_CHAINED: Final = "chained"


def _scala_package_form(root: "tree_sitter.Node", source: bytes) -> "tuple[str, str | None]":
    """The form of the file's package clauses, and the table's
    ``own_namespace`` that form gives (``ImportScope.own_namespace``).

    Scala makes visible the members of each package a clause OPENS, and not
    those of the packages it passes through: in a file headed ``package
    a.b`` the members of ``a.b`` are in scope and those of ``a`` are not; in
    a file headed ``package a`` then ``package b`` (chained clauses) both
    ``a`` and ``a.b`` are; a braced ``package c { }`` opens ``c`` inside it.
    So a file whose package is opened by ONE clause (``single``, or one
    braced package holding everything, ``single_braced``) names that package:
    the scope walk ends there. A file with no clause is in the unnamed
    package (``""``, ``none``). Any other form (``chained``: several
    clauses, chained or nested or side by side) opens several scopes, and
    the table names none (``None``): every enclosing package of a caller is
    then a scope, the prefixes a clause passed through included, which is
    more than Scala opens (``a`` of a chained ``package a.b`` / ``package
    c``).
    """
    header: list[str] = []
    braced: list["tree_sitter.Node"] = []
    others = 0
    for child in root.children:
        if child.type == "package_clause":
            ident = find_child_by_type(child, "package_identifier")
            if ident is None:  # pragma: no cover - the grammar always names it
                continue
            if find_child_by_type(child, "template_body") is None:
                header.append(node_text(ident, source))
            else:
                braced.append(child)
        elif child.type not in ("import_declaration", "comment", "block_comment"):
            others += 1
    if not header and not braced:
        return _FORM_NONE, ""
    if len(header) == 1 and not braced:
        return _FORM_SINGLE, header[0]
    if not header and len(braced) == 1 and not others and not any(
        n.type == "package_clause" for n in iter_tree(braced[0]) if n is not braced[0]
    ):
        ident = find_child_by_type(braced[0], "package_identifier")
        return _FORM_SINGLE_BRACED, node_text(ident, source) if ident is not None else ""
    return _FORM_CHAINED, None


def _scala_opened_packages(root: "tree_sitter.Node", source: bytes) -> list[str]:
    """The packages the file's HEADER clauses open, innermost first: ``package
    a.b`` opens ``a.b``; ``package a`` then ``package b.c`` opens ``a.b.c``
    and ``a`` (not ``a.b``, which a clause passes through); none opens the
    unnamed package, ``""``."""
    opened: list[str] = []
    for child in root.children:
        if child.type == "package_clause" and find_child_by_type(child, "template_body") is None:
            ident = find_child_by_type(child, "package_identifier")
            if ident is not None:
                opened.append(".".join(p for p in (opened[-1] if opened else "",
                                                   node_text(ident, source)) if p))
    return opened[::-1] or [""]


def _declared_at(symbol: Symbol) -> "tuple[int, int]":
    """Where a symbol's declaration starts, to take the last of several."""
    return (symbol.span.start_line, symbol.span.start_col) if symbol.span else (0, 0)


def _encloses(outer: "tree_sitter.Node", inner: "tree_sitter.Node") -> bool:
    """Whether ``inner`` lies strictly inside ``outer``."""
    return outer.start_byte <= inner.start_byte and inner.end_byte <= outer.end_byte and (
        outer.start_byte, outer.end_byte) != (inner.start_byte, inner.end_byte)


def _imported_original(imp: "tree_sitter.Node", local: str, source: bytes) -> "str | None":
    """The member name an import declaration binds to the local name
    ``local`` through its selectors: ``local`` itself for a wildcard (``_``,
    ``*``) or a plain selector, the original of a rename (``{f => local}``,
    ``f as local``); ``None`` when it does not bind ``local``. An import with
    no selector binds its last name, never a member of what precedes it."""
    selectors = [
        s for c in imp.children
        for s in (c.named_children if c.type == "namespace_selectors" else
                  [c] if c.type in ("namespace_wildcard", "as_renamed_identifier") else [])
    ]
    for selector in selectors:
        if selector.type == "namespace_wildcard" and node_text(selector, source) != "given":
            return local
        if selector.type == "identifier" and node_text(selector, source) == local:
            return local
        if selector.type in ("arrow_renamed_identifier", "as_renamed_identifier"):
            parts = selector.named_children
            if len(parts) == 2 and node_text(parts[1], source) == local:
                return node_text(parts[0], source)
    return None


class _TypeContext(NamedTuple):
    """Where a type a file writes bare may be declared: the packages the
    file opens (:func:`_scala_opened_packages`) and the modules its wildcard
    imports name, as written (``import sbt.internal.*``)."""

    opened: "tuple[str, ...]"
    wildcards: "tuple[str, ...]"


def _scala_type_context(root: "tree_sitter.Node", source: bytes) -> _TypeContext:
    """The :class:`_TypeContext` of one file."""
    wildcards: list[str] = []
    for node in iter_tree(root):
        if node.type == "import_declaration" and any(
            c.type == "namespace_wildcard" and node_text(c, source) != "given"
            for c in (*node.children, *(
                s for c in node.children if c.type == "namespace_selectors" for s in c.children))
        ):
            wildcards.append(".".join(
                node_text(c, source) for c in node.children if c.type == "identifier"))
    return _TypeContext(tuple(_scala_opened_packages(root, source)), tuple(wildcards))


def _qualified_in_context(
    written: str, context: _TypeContext, declared: "Container[str]",
) -> str:
    """A type the declaring file wrote BARE (its own package's, or one of
    its wildcard imports'), written as the one declaration of the
    repository it can be, so that another file reads it as the same type:
    the return-type registry hands it to every caller, and a caller whose
    imports differ would otherwise mean another type by that name, or none.
    A dotted name whose first name the declaring file means so
    (``Outer.Inner``, ``Outer`` a type of its package) is written from that
    declaration (``demo.lib.Outer.Inner``). Unchanged when it is a full name
    already, or when no declaration or two fit (a library's type stays as
    written)."""
    if "." in written:
        head, rest = written.split(".", 1)
        placed = f"{_qualified_in_context(head, context, declared)}.{rest}"
        return placed if written not in declared and placed in declared else written
    fits = {
        f"{module}.{written}"
        for module in (
            *context.opened,
            *context.wildcards,
            *(f"{p}.{w}" for p in context.opened if p for w in context.wildcards),
        )
        if module and f"{module}.{written}" in declared
    }
    return fits.pop() if len(fits) == 1 else written


def _scala_import_scope(
    root: "tree_sitter.Node",
    source: bytes,
    declared: "Container[str]",
    is_value: "Callable[[str, tree_sitter.Node], bool]",
    tally: "Counter[str] | None" = None,
) -> ImportScope:
    """The file's imports as the table the shared call resolution reads
    (ADR-0064), modules being namespaces (packages, objects).

    - ``import a.b.C``: ``add_named("a.b", "C")``; ``import a.b.{C, D => E}``
      binds ``C`` and ``E`` (to ``a.b.D``); Scala 3 ``import a.b.T as U``
      binds ``U``. ``{D => _}`` / ``T as _`` hide a name: nothing.
    - ``import a.b._``, ``a.b.*`` and a ``_`` / ``*`` selector bring every
      member of ``a.b`` (a package or an object): ``add_open_wildcard``.
      A ``given`` selector brings the givens: nothing recorded.
    - The path is PLACED first (Scala resolves an import's first name like
      any other): ``_root_.a.b`` is absolute; a first name an earlier import
      of the file binds (``import scala.collection.{mutable => cm}`` then
      ``import cm.AnyRefMap``) is what that import names; else the first
      name is looked for in the scopes around the import, innermost out (an
      enclosing object or type, a braced package, then the packages the
      header opens: :func:`_scala_opened_packages`), then in the members an
      earlier wildcard import brought, among the names the repository
      declares (``declared``: every prefix of every qualified name); else the
      path is absolute as written (a top-level package of the repository or
      a library's). A first name that is a local VALUE (``import ctx._``,
      ``is_value``) imports the members of a value, which no declaration
      holds: not recorded.
    - An import inside a block, a class or an object body applies there
      only; the table has one scope per file, so it is recorded for the
      file. A name two imports bind to different declarations is left out.
    - ``own_namespace`` by the form of the package clauses
      (:func:`_scala_package_form`). Scala's default imports (``java.lang._``,
      ``scala._``, ``Predef._``) declare nothing of a repository and are not
      recorded.

    ``tally`` counts, by reason, what was placed how and what was left out.
    """
    form, own = _scala_package_form(root, source)
    scope = ImportScope(own_namespace=own)
    count = tally if tally is not None else Counter()
    count[f"form:{form}"] += 1
    opened = _scala_opened_packages(root, source)
    header = opened[0]
    bound: dict[str, str] = {}
    wildcards: list[str] = []
    named: dict[str, set[tuple[str, str]]] = {}

    def place(segments: list[str], at: "tree_sitter.Node") -> "str | None":
        head, rest = segments[0], segments[1:]
        if head == "_root_":
            count["placed:absolute_root"] += 1
            return ".".join(rest)
        if is_value(head, at):
            count["left_out:import_of_a_value"] += 1
            return None
        if head in bound:
            count["placed:through_an_import"] += 1
            return ".".join([bound[head], *rest])
        chain = [part for part in _scala_scope(at, source, names_only=True) if part]
        around = [".".join(p for p in (header, *chain[:k]) if p) for k in range(len(chain), 0, -1)]
        for enclosing in [*around, *opened]:
            if enclosing and f"{enclosing}.{head}" in declared:
                count["placed:relative_to_an_enclosing_scope"] += 1
                return ".".join([enclosing, *segments])
        for module in wildcards:
            if f"{module}.{head}" in declared:
                count["placed:through_a_wildcard_import"] += 1
                return ".".join([module, *segments])
        count["placed:absolute_repository" if head in declared else "placed:absolute_library"] += 1
        return ".".join(segments)

    for node in iter_tree(root):
        if node.type != "import_declaration":
            continue
        segments: list[str] = []
        selectors: list["tree_sitter.Node"] = []
        for child in node.children:
            if child.type == "identifier":
                segments.append(node_text(child, source))
            elif child.type in ("namespace_selectors", "namespace_wildcard", "as_renamed_identifier"):
                selectors.extend(child.named_children if child.type == "namespace_selectors" else [child])
        if not segments:  # pragma: no cover - the grammar names what is imported
            continue
        if not selectors:  # ``import a.b.C``: the last name is the one bound
            selectors_named = [(segments[-1], segments[-1])]
            segments = segments[:-1]
        else:
            selectors_named = []
        if not segments:
            # ``import scala``, ``import util``: a package or object by itself.
            count["left_out:import_of_one_name"] += 1
            continue
        module = place(segments, node)
        if module is None:
            continue
        for selector in selectors:
            if selector.type == "namespace_wildcard":
                if node_text(selector, source) == "given":
                    count["left_out:given_selector"] += 1
                    continue
                scope.add_open_wildcard(module)
                if module not in wildcards:
                    wildcards.append(module)
                count["wildcard"] += 1
            elif selector.type == "identifier":
                selectors_named.append((node_text(selector, source),) * 2)
            elif selector.type in ("arrow_renamed_identifier", "as_renamed_identifier"):
                parts = selector.named_children
                if len(parts) == 2 and parts[1].type == "identifier":
                    selectors_named.append((node_text(parts[0], source), node_text(parts[1], source)))
                else:
                    count["left_out:hidden_name"] += 1
        for name, alias in selectors_named:
            named.setdefault(alias, set()).add((module, name))
            bound[alias] = f"{module}.{name}"
    for alias, targets in named.items():
        if len(targets) > 1:
            count["left_out:one_name_two_imports"] += 1
            continue
        (module, name), = targets
        scope.add_named(module, name, alias=alias if alias != name else None)
        count["named" if alias == name else "aliased"] += 1
    return scope


def _import_names_elsewhere(
    sym: Symbol,
    imported: "str | None",
    file_packages: "dict[str, _ScalaFile] | None",
    import_aliases: "dict[str, str] | None" = None,
) -> bool:
    """Whether the file's explicit import of a name cannot be the project symbol
    ``sym`` (the one ``global_symbols`` holds for the name,
    :func:`_is_project_type`) (WI-tipoh).

    An explicit import outranks a same-named project symbol in another package:
    ``import scala.sys.process.Process`` then ``Process(cmd)`` must not bind to
    an unrelated project ``case class Process``. That is the edge this refuses.

    WHY NOT AN EXACT QUALIFIED NAME, AS KOTLIN USES. An exact
    ``<package>.<name>`` against the import would withhold correct edges for
    three reasons:
    - a scala import may be RELATIVE, to an enclosing package, to a wildcard
      import, or to ``scala._`` (``import pekko.util.OptionVal`` inside
      ``org.apache.pekko``; ``collection.concurrent.TrieMap``);
    - a nested type's symbol name omits its enclosing object
      (``DataTypeMismatch`` in ``object TypeCheckResult``);
    - a package-object member's package omits the object (``truncatedString`` in
      ``package object util``).
    So the import CONTRADICTS the symbol only when no reading of it fits. It fits
    when it is a segment-aligned suffix of ``<package>.<name>``, or when it begins
    with some trailing run of the symbol's package segments. The first covers a
    path relative to a type in scope; the second covers the absolute path and
    every relative spelling of it, with nested types and package objects below.
    ``_root_.`` makes an import absolute. What this still refuses is a different
    package tree: ``scala.sys.process`` against ``build``,
    ``catalyst.expressions`` against ``sql.internal``, ``scaladsl`` against
    ``javadsl``. What it keeps, without deciding, is anything a relative reading
    could reach.

    A third reading covers an import relative to an OBJECT in scope, whose nested
    member's name omits the object; see the comment at the end.

    An import whose first segment is a name the file itself imported is read
    through that import first: ``import scala.collection.{mutable => cm}`` then
    ``import cm.{AnyRefMap}`` names ``scala.collection.mutable.AnyRefMap``.

    Nothing to contradict (no import, an import with no dot, a file whose package
    is unknown) is False.
    """
    if not imported or "." not in imported or file_packages is None:
        return False
    head, _, rest = imported.partition(".")
    through = (import_aliases or {}).get(head)
    if through and "." in through and not imported.startswith("_root_."):
        imported = f"{through}.{rest}"
    info = file_packages.get(sym.path)
    if info is None or info.package is None:
        return False
    package = info.package
    absolute = imported.startswith("_root_.")
    if absolute:
        imported = imported[len("_root_."):]
    qualified = f"{package}.{sym.name}" if package else sym.name
    if qualified == imported or (not absolute and ("." + qualified).endswith("." + imported)):
        return False
    segments = package.split(".") if package else []
    tails = [segments] if absolute else [segments[i:] for i in range(len(segments))]
    if any(tail and imported.startswith(".".join(tail) + ".") for tail in tails):
        return False
    # Relative to an object in scope: ``import SymDenotations.SymDenotation``
    # names a class nested in ``object SymDenotations``, and the nested class's
    # symbol name omits the object. The import fits when its leaf is the symbol
    # or a type enclosing it (a call on a value of the imported type returns a
    # member: ``SymDenotation.is``), and it passes through a type the symbol's
    # own file declares.
    parts = imported.split(".")
    return not (parts[-1] in sym.name.split(".")
                and any(part in info.types for part in parts[:-1]))


#: The roots a fully-qualified inline call is taken at its word for (INV-vokut):
#: the Scala standard library and the JDK, the packages scala.yaml and the JVM
#: rows it reaches describe. A root outside this set is left alone.
_INLINE_QUALIFIED_ROOTS: Final = frozenset({"scala", "java", "javax"})


def _inline_path(value: "tree_sitter.Node", source: bytes) -> "str | None":
    """The dotted text of a receiver built only of identifiers, else ``None``.

    ``scala.io.StdIn`` parses as nested ``field_expression`` nodes with an
    identifier at every level. A call, an index or a literal anywhere in the
    chain means the receiver is a value, not a path, and returns ``None``.
    """
    parts: list[str] = []
    node = value
    while node.type == "field_expression":
        field = node.child_by_field_name("field")
        inner = node.child_by_field_name("value")
        if field is None or inner is None or field.type != "identifier":
            return None
        parts.append(node_text(field, source))
        node = inner
    if node.type != "identifier":
        return None
    parts.append(node_text(node, source))
    return ".".join(reversed(parts))


def _is_parameterless_call_site(access: "tree_sitter.Node") -> bool:
    """Whether a ``field_expression`` stands alone: not a call's callee (that
    call is its own edge), not under a type application, not assigned to."""
    parent = access.parent
    if parent is None:  # pragma: no cover - an expression always has a parent
        return False
    if parent.type in ("call_expression", "generic_function"):
        return parent.child_by_field_name("function") != access
    if parent.type == "assignment_expression":
        return parent.child_by_field_name("left") != access
    return True


def _inline_qualified_owner(
    path: str, callee_name: str, bound: Container[str],
) -> "str | None":
    """The module slot a fully-qualified inline call states, or ``None`` (INV-vokut).

    scala's roots applied to the shared JVM rule
    (:func:`jvm_implicit_imports.inline_qualified_owner`), which kotlin uses
    with its own roots (INV-dupol).
    """
    return inline_qualified_owner(path, callee_name, bound, roots=_INLINE_QUALIFIED_ROOTS)


def _scala_static_owner(
    name: str, import_aliases: "dict[str, str]", *, is_project_type: bool,
) -> "str | None":
    """:func:`static_owner_module` for scala: the file's import, java.lang's
    closed list, then the objects ``scala._`` imports implicitly (WI-tunul).
    A project type or an import of the name keeps its own answer."""
    owner = static_owner_module(
        name, import_aliases, shadowed=SCALA_SHADOWED_JAVA_LANG,
        is_project_type=is_project_type,
    )
    if owner is None and not is_project_type and name not in import_aliases:
        owner = _SCALA_IMPLICIT_OBJECTS.get(name)
    return owner


def _qualify_scala_receiver(
    receiver_type: str,
    import_aliases: "dict[str, str]",
) -> "str | None":
    """The module-slot path for a receiver type, or ``None`` to keep the sentinel.

    The slot only ever carries a path THE FILE ITSELF DECLARES (WI-sigog). A
    bare name is looked up in the file's imports and left
    alone when it misses, because a simple name in the module slot asserts a
    module that does not exist and can collide with a catalogued entry of the
    same short name (INV-fazim).

    ONE case besides an import counts as "declares": an INLINE QUALIFICATION
    (WI-pokam). ``val b:
    java.io.File`` states the path at the use site, which is the same fact
    ``import java.io.File`` states at the top of the file — and it is precisely
    the case where there is NO import line to consult, so the alternative is not
    a safer answer but no answer. Nothing is invented and nothing is looked up:
    the name qualifies to itself.

    THE KNOWN IMPRECISION. Scala also writes
    a PATH-DEPENDENT type in type position (``val x: someObj.Inner``), which
    parses to the same ``stable_type_identifier`` node. That would put
    ``someObj.Inner`` in the slot, which is not a module. It is bounded rather
    than unbounded: a dotted name is far less collision-prone than the bare name
    INV-fazim refused, and a path that names nothing simply matches no catalogue
    row.

    A community type token (``library_signatures.is_community_token``) is
    the whole path of the library type it stands for, and names itself.
    """
    if is_community_token(receiver_type):
        return receiver_type
    imported: "str | None" = import_aliases.get(receiver_type)
    if imported:
        return imported
    return receiver_type if "." in receiver_type else None


def _declared_type_name(parent: "tree_sitter.Node", source: bytes) -> "str | None":
    """The NAME of the type declared as a direct child of ``parent``, or ``None``.

    THE ONE PLACE A DECLARED TYPE IS NAMED. A bare type parses to
    ``type_identifier``, a qualified type (``java.io.File``) to
    ``stable_type_identifier`` and a generic applied type (``Buffer[String]``)
    to ``generic_type``; a site that looks only for ``type_identifier`` gets
    ``None`` for the other two. Sharing the PREDICATE is not enough when callers
    can still walk different populations (INV-motos), so every site shares this
    WALK as well.

    WHAT EACH SHAPE CONTRIBUTES, and the two are deliberately different:

    * ``stable_type_identifier`` contributes the FULL DOTTED NAME. An inline
      qualification IS the static owner path (ADR-0050/0051), spelled by the file
      at the use site, and it is the one case where there is no import line to
      consult — so nothing is invented and nothing needs looking up.
    * ``generic_type`` contributes its BASE, recursively: the receiver's methods
      live on ``Buffer``, not on ``Buffer[String]``, and the type argument is not
      the receiver. ``java.util.List[String]`` therefore yields
      ``java.util.List`` and qualifies by the clause above.

    A tuple type, a function type and a wildcard yield ``None`` — deliberately,
    not by omission: none of them names a single owner a catalogue row could be
    keyed to, and INV-fazim's rule is that an unqualifiable type is left alone
    rather than written in bare.
    """
    for child in parent.children:
        if child.type in _SCALA_TYPE_NODES:
            return _type_node_name(child, source)
    return None


def _type_node_name(node: "tree_sitter.Node", source: bytes) -> "str | None":
    """The NAME one type node contributes, by :func:`_declared_type_name`'s rules.

    Split out so a type reached through a FIELD (a ``def``'s ``return_type``, a
    ``typed_pattern``'s type) is named by the same rules as one found among a
    declaration's children, rather than by a second copy of them.
    """
    if node.type in ("type_identifier", "stable_type_identifier"):
        return node_text(node, source)
    if node.type == "generic_type":
        base = _declared_type_name(node, source)
        # A base INVENTED from a type argument is refused when it is an
        # implicitly-imported name: it cannot qualify, so its only
        # reachable effect is a short-name mis-bind. See
        # :data:`_SCALA_IMPLICIT_IMPORT_TYPES`.
        if base is not None and base not in _SCALA_IMPLICIT_IMPORT_TYPES:
            return base
    return None


def _scala_type_parameter_names(node: "tree_sitter.Node", source: bytes) -> "set[str]":
    """The type parameters in scope at a member: its own and its enclosing type's.

    ``def get: T`` in ``class Box[T]`` names no type a caller could look up.
    """
    names: set[str] = set()
    current: "tree_sitter.Node | None" = node
    while current is not None:
        params = find_child_by_type(current, "type_parameters")
        if params is not None:
            names.update(node_text(c, source) for c in params.children if c.type == "identifier")
        if current.type in ("class_definition", "trait_definition"):
            break
        current = current.parent
    return names


def _registrable_type(name: "str | None", member: "tree_sitter.Node", source: bytes) -> "str | None":
    """``name`` as a return-type registry value, or ``None`` to register nothing.

    Two refusals, both about types the registry would INVENT for a caller that
    wrote no type at all. An implicitly-imported name (``String``, ``Int``,
    ``List``, ``Option``) cannot qualify, so its only reachable effect is the
    short-name mis-bind :data:`_SCALA_IMPLICIT_IMPORT_TYPES` describes (WI-pokam).
    A type parameter names nothing outside the declaration.
    """
    if name is None or name in _SCALA_IMPLICIT_IMPORT_TYPES:
        return None
    if name in _scala_type_parameter_names(member, source):
        return None
    return name


def _extract_scala_return_type_name(node: "tree_sitter.Node", source: bytes) -> "str | None":
    """The type a ``def``'s DECLARED return type names, for the registry (WI-gokop).

    Read off the ``return_type`` field and named by :func:`_type_node_name`, so a
    qualified type keeps its path and a generic one contributes its base
    (``Buffer[String]`` -> ``Buffer``), exactly as an annotation would. Then:

    * ``this.type`` -- the fluent-builder return -- names the enclosing type, the
      same resolution swift gives ``-> Self``;
    * a WRAPPER is NOT unwrapped. ``Future[T]`` and ``Try[T]`` register as
      ``Future`` / ``Try``, and ``Option[T]`` / ``Either[L, R]`` register nothing
      (implicit-import names), rather than any of them reading as ``T``: a
      receiver bound to ``opt()`` or ``fut()`` calls the WRAPPER's methods
      (``getOrElse``, ``map``), and typing it ``T`` would hand them to ``T``. Rust
      unwraps in its registry because ``?`` and ``.unwrap()`` project the value at
      nearly every use; Scala's projections -- ``for``, ``map``, ``case Some(x)``
      -- bind a NEW name, which is an element type, not this registry's answer;
    * a tuple, function, compound or other structural type names no single owner
      and registers nothing.

    Implicits are not resolved (ADR-0006 leaves them future work).
    """
    rt = node.child_by_field_name("return_type")
    if rt is None:
        return None
    if rt.type == "singleton_type":
        ident = find_child_by_type(rt, "identifier")
        if ident is not None and node_text(ident, source) == "this":
            return _get_enclosing_type(node, source)
        return None
    return _registrable_type(_type_node_name(rt, source), node, source)


def _scala_taking(declared: "Sequence[Symbol]", count: "int | None") -> "list[Symbol]":
    """Of ``declared``, the ``def`` s a call writing ``count`` arguments in a
    clause can be: each whose first clause takes the count
    (``overload_arity.narrow_by_arity``). A ``def`` takes every count from its
    required parameters to all of them (a default fills the rest), and with a
    repeated parameter any count from there up; one whose parameters are not
    stated (its first clause is ``implicit`` / ``using``, or it has none) can
    be any. A named argument is one argument (``k(b = 2, a = 1)`` writes two).
    An unknown count (a sequence passed whole): every one.

    The count prefers none of them (ADR-0064 rulings 3 and 4). Scala drops an
    alternative that needs a default only when one that needs none is
    APPLICABLE, and applicability is the argument types', which nothing here
    reads: ``k(1)`` among ``k(a: Int, b: Int = 0)`` and ``k(a: String)`` may
    be either. The one question every place that compares a count asks."""
    return narrow_by_arity(declared, count)


class _ScalaCallable(NamedTuple):
    """What a call needs to know of ONE ``def``, kept per symbol id, beside the
    return-type registry, which keeps one entry per ``<Owner>.<member>``.

    A curried call (``Retry[IO](policy)(client)``), a summoner (``Show[Int]``)
    and a companion ``apply`` overloaded by argument count each need to know
    WHICH declaration a call can be, and the registry cannot say: it holds the
    first overload's answer and no clauses. ``explicit`` and ``clauses`` count
    the ``def``'s own parameter clauses (an extension method's receiver clause
    is not written at a method call), ``implicit`` / ``using`` ones counted
    only in ``clauses``; ``in_object`` says the ``def`` is a member the body
    of an ``object`` declares (a companion's ``apply`` is what ``Name(..)``
    and ``Name[T]`` call; a class's own ``apply``, a local ``def`` and one of
    an anonymous class written in the object are not); ``returns`` is the type the
    registry would hold for it (:func:`_extract_scala_return_type_name`,
    qualified as the registry is), or ``None`` when it says none.
    """

    explicit: int
    clauses: int
    in_object: bool
    returns: "str | None"
    parameters: "list[dict[str, object]] | None" = None
    synthesised: bool = False

    def takes(self, written: int) -> bool:
        """Whether a call writing ``written`` argument clauses applies every
        clause: all the explicit ones, and of the implicit ones none or some
        passed by hand. Fewer is a partial application (a function value);
        more applies the result."""
        return self.explicit <= written <= self.clauses


def _scala_callable(
    node: "tree_sitter.Node", source: bytes, returns: "str | None",
) -> _ScalaCallable:
    """The :class:`_ScalaCallable` of a ``def`` node, whose registered return
    type the caller has already worked out (``returns``)."""
    clauses = [c for c in node.children if c.type == "parameters"]
    explicit = sum(
        1 for c in clauses if not any(k.type in _SCALA_CLAUSE_KEYWORDS for k in c.children))
    body = node.parent
    in_object = (
        body is not None and body.type == "template_body"
        and body.parent is not None and body.parent.type == "object_definition")
    return _ScalaCallable(explicit, len(clauses), in_object, returns)


def _scala_case_apply(
    node: "tree_sitter.Node", source: bytes, returns: str,
) -> _ScalaCallable:
    """The ``apply`` a ``case class`` node's companion is given by the
    compiler, as a :class:`_ScalaCallable` kept under the CLASS's id: its
    clauses are the class's parameter clauses (its ``parameters`` the first
    one's entries, :func:`_scala_clause_entries`, ``None`` when it is
    ``implicit``; none written is one empty clause), and it returns the
    class. It has no symbol of its own: a call
    it may be names the class."""
    clauses = [c for c in node.children if c.type == "class_parameters"]
    explicit = sum(
        1 for c in clauses if not any(k.type in _SCALA_CLAUSE_KEYWORDS for k in c.children))
    first = _scala_clause_entries(clauses[0], "class_parameter", source) if clauses else []
    return _ScalaCallable(max(explicit, 1), max(len(clauses), 1), True, returns, first, True)



def _class_parameter_member(node: "tree_sitter.Node", source: bytes) -> "str | None":
    """``Owner.param`` for a ``class_parameter``, or ``None`` when either is unnamed."""
    owner = node.parent.parent if node.parent is not None else None
    owner_name = find_child_by_type(owner, "identifier") if owner is not None else None
    param_name = find_child_by_type(node, "identifier")
    if owner_name is None or param_name is None:  # pragma: no cover - the grammar names both
        return None
    return f"{node_text(owner_name, source)}.{node_text(param_name, source)}"


def _is_member_parameter(node: "tree_sitter.Node") -> bool:
    """Whether a ``class_parameter`` is a member of its class (WI-nugod): one
    written ``val`` or ``var``, or one of a case class's first clause (Scala
    makes those ``val``s). Any other is a constructor argument the class
    body may read, no member a caller can reach, and gets no symbol."""
    if any(c.type in ("val", "var") for c in node.children):
        return True
    clause = node.parent
    owner = clause.parent if clause is not None else None
    if owner is None or owner.type != "class_definition":  # pragma: no cover - the grammar's only owner
        return False
    first = next((c for c in owner.children if c.type == "class_parameters"), None)
    return clause == first and any(c.type == "case" for c in owner.children)


def _class_parameter_field(
    node: "tree_sitter.Node",
    source: bytes,
    member: str,
    declared: "Callable[[tree_sitter.Node, str], str]",
    file_path: str,
    run_id: str,
    file_stable_id: str,
) -> Symbol:
    """The ``field`` symbol of a member class parameter (:func:`_is_member_parameter`),
    ``C.a`` for ``class C(val a: Int)``: hashed as a ``val a: Int`` of the class
    body is (its type through the file's imports, its visibility, its name and
    the scope chain), since the two declare one thing and cannot both be
    written."""
    name_node = node.child_by_field_name("name")
    name = node_text(name_node, source) if name_node is not None else member.rsplit(".", 1)[-1]
    type_node = node.child_by_field_name("type")
    param_type = node_text(type_node, source) if type_node is not None else None
    modifiers = _extract_modifiers_scala(node)
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1
    return Symbol(
        id=make_symbol_id("scala", str(file_path), start_line, end_line, member, "field"),
        name=member,
        kind="field",
        language="scala",
        qualified_name=declared(node, name),
        path=str(file_path),
        span=Span(
            start_line=start_line,
            end_line=end_line,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        ),
        origin=PASS_ID,
        origin_run_id=run_id,
        stable_id=make_typed_stable_id(
            "field", canonical_type_names(param_type or ""),
            visibility_from_modifiers(modifiers),
            name=name,
            qualified_name=_scala_scope_chain(node, source, name),
            file_stable_id=file_stable_id,
        ),
        signature=param_type,
        modifiers=modifiers,
        is_exported=not any(m in modifiers for m in ("private", "protected")),
        line_span=end_line - start_line + 1,
    )


def _extract_annotations_scala(
    node: "tree_sitter.Node", source: bytes,
) -> list[dict[str, object]]:
    """Extract annotations from a Scala declaration node.

    In Scala, annotations are direct children of the declaration, not
    wrapped in a ``modifiers`` node (unlike Java/Kotlin/Groovy).
    """
    decorators: list[dict[str, object]] = []
    for child in node.children:
        if child.type == "annotation":
            dec_info = _extract_annotation_info(child, source)
            if dec_info["name"]:
                decorators.append(dec_info)
    return decorators


def _get_enclosing_type(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Walk up the tree to find the enclosing class/object/trait name."""
    current = node.parent
    while current is not None:
        if current.type in ("class_definition", "object_definition", "trait_definition"):
            name_node = find_child_by_type(current, "identifier")
            if name_node:
                return node_text(name_node, source)
        current = current.parent
    return None  # a top-level ``def``


_SCALA_SCOPE_NODES: Final = frozenset({
    "class_definition", "object_definition", "trait_definition",
    "enum_definition", "given_definition", "function_definition",
})


def _scala_given_args(nodes: "list[tree_sitter.Node]", source: bytes) -> str:
    """The arguments' part of a synthesised given name: each argument's
    name without ITS arguments, joined by ``_`` (the compiler's
    ``extractArgs`` with ``followArgs = false``)."""
    return "_".join(_scala_given_type_name(n, source, follow_args=False) for n in nodes)


def _scala_given_type_name(node: "tree_sitter.Node", source: bytes, *, follow_args: bool) -> str:
    """The part of an anonymous given's synthesised name one type gives: a
    port of the Scala 3 compiler's ``NameExtractor`` (scala3's
    ``compiler/src/dotty/tools/dotc/ast/Desugar.scala``, ``inventGivenName``).

    A type name is its last segment (``a.b.Ord`` is ``Ord``) and a singleton
    ``x.type`` is ``x_type``. With ``follow_args`` (the given's own type) an
    applied type is its constructor and its arguments (``Ord[List[T]]`` is
    ``Ord_List``: an argument gives its constructor alone), an infix type its
    operator and operands (``|_A_B``), a function type ``A_to_R``; without it
    an infix type is its operator and a function type ``Function``. A tuple
    is its elements (``Int_String``); a parenthesised type is the type. Any
    other type (annotated, compound, ...) is the first part of it that names
    something. ``""`` when nothing does.
    """
    kind = node.type
    if kind == "type_identifier":
        return node_text(node, source)
    if kind in ("stable_type_identifier", "singleton_type"):
        last = node.named_children[-1] if node.named_children else None
        if last is None:  # pragma: no cover - the grammar names both
            return ""
        return node_text(last, source) + ("_type" if kind == "singleton_type" else "")
    if kind == "generic_type":
        head = node.child_by_field_name("type")
        args = node.child_by_field_name("type_arguments")
        name = _scala_given_type_name(head, source, follow_args=follow_args) if head is not None else ""
        if follow_args and args is not None and args.named_children:
            return f"{name}_{_scala_given_args(args.named_children, source)}"
        return name
    if kind == "tuple_type" and len(node.named_children) != 1:
        return _scala_given_args(node.named_children, source)
    if kind == "infix_type":
        operator = node.child_by_field_name("operator")
        op_name = node_text(operator, source) if operator is not None else ""
        operands = [n for n in (node.child_by_field_name("left"), node.child_by_field_name("right")) if n is not None]
        return f"{op_name}_{_scala_given_args(operands, source)}" if follow_args else op_name
    if kind == "function_type":
        params = node.child_by_field_name("parameter_types")
        result = node.child_by_field_name("return_type")
        if params is not None and params.named_children:
            if not follow_args:
                return "Function"
            body = _scala_given_type_name(result, source, follow_args=True) if result is not None else ""
            return f"{_scala_given_args(params.named_children, source)}_to_{body}"
    for child in node.named_children:
        name = _scala_given_type_name(child, source, follow_args=follow_args)
        if name:
            return name
    return ""


def _scala_given_name(node: "tree_sitter.Node", source: bytes) -> "str | None":
    """A ``given``'s name: the one it declares (``given intOrd: Ord[Int]``),
    else the one the compiler synthesises for an anonymous given (WI-nugod):
    ``given_`` and its type's part (:func:`_scala_given_type_name`):
    ``given Ord[Long]`` is ``given_Ord_Long``, ``given [T](using Ord[T]):
    Ord[List[T]]`` is ``given_Ord_List``. Code refers to an anonymous given by
    that name, and two in one scope with one name are a double definition,
    so the name tells declarations apart. ``None`` for an anonymous given the
    grammar did not parse whole, and for one local to a body. (A NAMED local
    given has its declared name.)"""
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return node_text(name_node, source)
    if node.has_error or _scala_property_scope(node, source)[0] is None:
        # A given the grammar did not parse: the type read may not be this
        # given's (``given T with { .. }`` takes the next given's type, the
        # Scala 3.6 ``given n: [T] => ...`` reads its name as a type). A
        # local given (in a ``def``'s body) is no member, as a local ``val``
        # is none (``_scala_property_scope``).
        return None
    given_type = node.child_by_field_name("return_type")
    if given_type is None:  # pragma: no cover - the grammar requires a given's type
        return None
    # A type that names nothing (a literal type) gives ``given_``, as the compiler's.
    return f"given_{_scala_given_type_name(given_type, source, follow_args=True)}"


#: The type forms whose members are no declarations: a structural type
#: (``r: { def close(): Unit }``) and a refinement (``AnyRef { def foo: Int }``)
#: list the members a value must HAVE (WI-nugod).
_SCALA_STRUCTURAL_TYPE_NODES: Final = frozenset({"structural_type", "refinement"})


def _in_structural_type(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` is a member listed by a structural type or a
    refinement (:data:`_SCALA_STRUCTURAL_TYPE_NODES`): such a ``def`` or
    ``val`` declares nothing, and read as a member it would be emitted as a
    method or a field of the type around it."""
    current = node.parent
    while current is not None:
        if current.type in _SCALA_STRUCTURAL_TYPE_NODES:
            return True
        if current.type in _SCALA_TYPE_DEF_TYPES:
            return False
        current = current.parent
    return False


def _scala_callable_hashed(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """What a ``def``'s typed stable_id hashes beside its name and scope: its
    normalized signature, or ``None`` when it does not normalize. The one
    reader for the ``def``'s own id and for its label in the scope chain of
    what it declares (:func:`_scala_callable_label`)."""
    return normalize_with_type_parameters(
        normalize_scala_signature, _extract_scala_signature(node, source), node, source)


def _scala_callable_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """A ``def``'s label in the scope chain (:func:`_scala_scope`): its name
    and what its own id hashes beside it (:func:`_scala_callable_hashed`),
    canonically spaced: ``f(Int)Int``, ``f(Int)(Int)Int``, ``this(String)``
    for a secondary constructor. A ``def`` whose hashed text is ``()`` (or
    that has none) is labelled by its bare name. A name alone is shared by
    two overloads and by every secondary constructor (``this``), so the
    declarations local to them would tie (history: WI-finam). The name is
    the grammar's ``name`` field, an operator's too (``&&``, an
    ``operator_identifier``): an operator has no ``identifier`` child, so
    reading one would label an operator ``def`` with nothing.
    """
    name_node = node.child_by_field_name("name")
    if name_node is None:  # pragma: no cover - the grammar names every def
        return None
    name = node_text(name_node, source)
    text = layout_free(_scala_callable_hashed(node, source) or "", separators=True)
    return name if text in ("", "()") else name + text


#: The word a companion object's label carries in the scope chain, the same
#: word Kotlin's companion object is labelled by
#: (``kotlin._KOTLIN_COMPANION_LABEL``).
_SCALA_COMPANION_WORD: Final = "companion"

#: The declarations an ``object`` of the same name is the companion of.
_SCALA_COMPANION_OWNERS: Final = frozenset({"class_definition", "trait_definition", "enum_definition"})


#: The word an anonymous class's label begins with, as the Java analyzer
#: labels one in its scope chain (``new Builder<String>``,
#: ``java._java_anonymous_label``).
_SCALA_ANONYMOUS_WORD: Final = "new"


def _scala_is_anonymous_class(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` is an anonymous class: a ``new`` with a body
    (``new T { .. }``, ``new { .. }``). A ``new T(..)`` without one is not."""
    return node.type == "instance_expression" and find_child_by_type(node, "template_body") is not None


def _scala_instance_parents(node: "tree_sitter.Node", source: bytes) -> "list[str]":
    """The types an anonymous class instantiates, by :func:`_parent_type_names`,
    the rule a named class's ``extends`` is read by: as written, path kept,
    type and constructor arguments dropped (``new cats.Foo[Int](x) with Bar``
    is ``["cats.Foo", "Bar"]``). Its ``base_classes``, and its label's types
    (:func:`_scala_anonymous_label`)."""
    return [n for c in node.named_children for n in _parent_type_names(c, source)]


def _scala_anonymous_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """An anonymous class's label: ``new`` and the types it instantiates
    (:func:`_scala_instance_parents`), each by its last segment, joined by
    `` with ``: ``new QueryParamDecoder`` for ``new QueryParamDecoder[U] {
    .. }``, ``new`` alone for ``new { .. }``. ``None`` for any other node, a
    ``new T(..)`` without a body included.

    Short names, so the label holds no ``.``, which would make a name split
    at it (``member_names``) find an owner type that is not the instance.

    Two of one label in one scope on one line (``(new T { .. }, new T {
    .. })``) would give two classes, and their members, one name, and the
    containment that reads names would put both classes' members under the
    first. Each after the first carries the column it starts at,
    ``new T@49``; one that no other of its label and scope precedes on its
    line has no column, so no other name changes."""
    base = _scala_anonymous_base_label(node, source)
    if base is None:
        return None
    if any(
        _scala_anonymous_base_label(other, source) == base
        and _scala_anonymous_scope(other) == _scala_anonymous_scope(node)
        for other in _scala_anonymous_before_on_row(node)
    ):
        return f"{base}@{node.start_point[1]}"
    return base


def _scala_anonymous_base_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """:func:`_scala_anonymous_label` without its column."""
    if not _scala_is_anonymous_class(node):
        return None
    names = [name.rsplit(".", 1)[-1] for name in _scala_instance_parents(node, source)]
    return " ".join([_SCALA_ANONYMOUS_WORD, " with ".join(names)]) if names else _SCALA_ANONYMOUS_WORD


def _scala_anonymous_scope(node: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """The nearest node above ``node`` that puts a part in a member owner's
    name (:func:`_scala_member_owner`): a ``def``, an anonymous class, a
    class, object or trait. Two anonymous classes under one such node have
    one owner chain."""
    current = node.parent
    while current is not None and not (
        current.type in ("function_definition", "class_definition",
                         "object_definition", "trait_definition")
        or _scala_is_anonymous_class(current)
    ):
        current = current.parent
    return current


def _scala_anonymous_before_on_row(node: "tree_sitter.Node") -> "list[tree_sitter.Node]":
    """The anonymous classes that start on the row ``node`` starts on, before
    it: the subtree of the nearest node above that starts on an earlier row
    (or the file), searched only where it reaches that row."""
    row = node.start_point[0]
    top = node.parent
    while top is not None and top.parent is not None and top.start_point[0] == row:
        top = top.parent
    found: list["tree_sitter.Node"] = []
    stack = [top] if top is not None else []
    while stack:
        current = stack.pop()
        for child in current.children:
            if child.start_byte >= node.start_byte or child.end_point[0] < row:
                continue
            if child.start_point[0] == row and _scala_is_anonymous_class(child):
                found.append(child)
            stack.append(child)
    return found


def _scala_named_type_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The name of a class, object or trait, ``None`` for any other node."""
    if node.type not in ("class_definition", "object_definition", "trait_definition"):
        return None
    name_node = find_child_by_type(node, "identifier")
    return node_text(name_node, source) if name_node is not None else None


def _scala_anonymous_class(node: "tree_sitter.Node", source: bytes) -> "tree_sitter.Node | None":
    """The anonymous class ``node`` is declared in: the nearest one above it
    when no named class, object or trait is nearer (the scope
    :func:`_scala_member_owner` names a ``def`` under), else ``None``."""
    current = node.parent
    while current is not None and _scala_named_type_name(current, source) is None:
        if _scala_is_anonymous_class(current):
            return current
        current = current.parent
    return None


def _scala_emitted_def_name(node: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """The name of a ``def`` the analyzer emits a symbol for, ``None`` for any
    other node: a ``def`` with a body, or an abstract one that is not a member
    a structural type lists (:func:`_in_structural_type`). The grammar's
    ``name`` field: an operator ``def &&`` is named by an
    ``operator_identifier``, and the first ``identifier`` child can be a
    parameter's or the body's (``A.this``, ``A.o``; WI-zumob)."""
    if node.type not in ("function_definition", "function_declaration"):
        return None
    name_node = node.child_by_field_name("name")
    if name_node is None or (node.type == "function_declaration" and _in_structural_type(node)):
        return None
    return name_node


def _scala_member_owner(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The owner a ``def``'s ``Symbol.name`` is dotted under, and the name of
    an anonymous class's own node (this function applied to its body), so
    the two cannot drift apart.

    The nearest named class, object or trait (:func:`_get_enclosing_type`),
    unless an anonymous class (``new T { .. }``, :func:`_scala_anonymous_class`)
    is nearer: then the chain from that named type down to it, each ``def``
    between by its name and each anonymous class by
    :func:`_scala_anonymous_label`. ``override def decode`` in
    ``new QueryParamDecoder[U] { .. }`` returned by ``def emapValidatedNel``
    of ``trait QueryParamDecoder`` is
    ``QueryParamDecoder.emapValidatedNel.new QueryParamDecoder.decode``, a
    member of the ``class`` node
    ``QueryParamDecoder.emapValidatedNel.new QueryParamDecoder``.

    A member of an anonymous instance of ``T`` is no member of the type the
    instance is written in, nor of ``T``: named under the instance's own
    class, whose ``base_classes`` are the types it instantiates, it shares
    no name with the enclosing type's own members (a factory in ``T`` or its
    companion returning ``new T { .. }``, an instance a ``val`` of any class
    holds), and a call typed ``T`` reaches it the way it reaches a named
    subclass's override: by dispatch, never as ``T``'s own member.

    ``Symbol.name`` only. The member's qualified name keeps the NAMES of the
    scopes (:func:`_scala_scope` with ``names_only``:
    ``anon.Dec.emap.decode``), where a label such as ``new Dec`` is no name a
    reference can use; the shared call pass scopes the member's calls by it.
    It can equal a named member's: ``anon.Dec.decode`` for an instance a
    ``val`` of ``object Dec`` holds. The anonymous class's own node has no
    qualified name.
    """
    chain: list[str] = []
    anonymous = False
    current = node.parent
    while current is not None:
        named = _scala_named_type_name(current, source)
        if named is not None:
            chain.append(named)
            break
        label = _scala_anonymous_label(current, source)
        if label is not None:
            anonymous = True
            chain.append(label)
        elif anonymous and current.type == "function_definition":
            name_node = current.child_by_field_name("name")
            if name_node is not None:
                chain.append(node_text(name_node, source))
        current = current.parent
    if not anonymous:
        return chain[0] if chain else None
    return ".".join(reversed(chain))


def _scala_is_companion(node: "tree_sitter.Node", name: str, source: bytes) -> bool:
    """Whether the ``object`` ``name`` is a companion: a class, trait or enum
    of the same name is declared in the same scope (Scala reference,
    "Companion objects": same name, same source file, same scope), so the
    two are siblings in one body."""
    parent = node.parent
    return parent is not None and any(
        sibling.type in _SCALA_COMPANION_OWNERS
        and (ident := find_child_by_type(sibling, "identifier")) is not None
        and node_text(ident, source) == name
        for sibling in parent.children
    )


def _scala_scope(
    node: "tree_sitter.Node", source: bytes, *, names_only: bool = False,
) -> list[str]:
    """The labels of every scope enclosing ``node``, outermost first: each
    block ``package a { ... }``, class, object, trait, enum, given and
    function, and each ``val`` / ``var`` binding one name (WI-tusad,
    INV-fabih).

    ``_get_enclosing_type`` keeps the nearest owner only, which two nested
    ``object Inner`` (or ``class Inner``) in classes ``A`` and ``B`` share, so
    hashing it alone would tie their ids and their members' ids. A header ``package a.b`` is no
    ancestor (the rest of the file is its sibling) and applies to the whole
    file, which the file anchor already identifies, so it is not in the chain;
    a block package can repeat within a file, so it is.

    A companion ``object A`` of a ``class A`` / ``trait A`` / ``enum A``
    in the same scope is labelled ``companion A`` (Kotlin's companion object
    is labelled by the same word): labelled ``A``, the two would share a
    label, so ``def m(x: Int)`` in both would tie (history: WI-zopan).

    A ``def`` is labelled by :func:`_scala_callable_label` (name and hashed
    signature) and a ``val`` / ``var`` by its keyword and name (``val p``):
    with a ``def`` labelled by its bare name and a ``val`` by nothing, the
    locals of two secondary constructors, of two overloads, or of the
    blocks bound to ``val p`` and ``val q`` would tie (history: WI-finam). A
    ``val`` that binds a pattern adds nothing.

    ``names_only`` gives the chain a reader sees instead of the one an id
    hashes: a ``def`` is its bare name, a ``val`` / ``var`` is no part of
    it, and a ``package object`` is (its members are the package's:
    ``a.util.f``). ``Symbol.qualified_name`` of every kind is built from
    that chain (``_declared`` in :func:`_extract_parsed_symbols`): the
    labels above are hash inputs, and a name such as ``pkg.Obj.val cache.Deferred`` or
    ``pkg.Obj.f[$0]()T.Local`` is not one a reader or a name lookup can use.
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        if not names_only and n.type in ("function_definition", "function_declaration"):
            return _scala_callable_label(n, source)
        if not names_only and n.type in ("val_definition", "var_definition"):
            name_node = find_child_by_type(n, "identifier")
            keyword = "val" if n.type == "val_definition" else "var"
            return f"{keyword} {node_text(name_node, source)}" if name_node is not None else None
        if n.type in _SCALA_SCOPE_NODES:
            name_node = find_child_by_type(n, "identifier")
            if name_node is None:
                return None
            name = node_text(name_node, source)
            if not names_only and n.type == "object_definition" and _scala_is_companion(n, name, source):
                return f"{_SCALA_COMPANION_WORD} {name}"
            return name
        if n.type == "package_clause" and find_child_by_type(n, "template_body") is not None:
            pkg = find_child_by_type(n, "package_identifier")
            return node_text(pkg, source) if pkg is not None else None
        if names_only and n.type == "package_object":
            # ``package object util`` in package ``a``: its members are
            # ``a.util.f``. Not a hash label, so it moves no id.
            name_node = find_child_by_type(n, "identifier")
            return node_text(name_node, source) if name_node is not None else None
        return None
    return ancestor_labels(node, label)


def _scala_scope_chain(node: "tree_sitter.Node", source: bytes, name: str) -> str:
    """``name`` qualified by :func:`_scala_scope` (``A.Inner``, ``A.Inner.go``):
    the qualified name every Scala member and nested object hashes."""
    return ".".join((*_scala_scope(node, source), name))


def _get_enclosing_function(
    node: "tree_sitter.Node",
    source: bytes,
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The function or method whose declaration contains ``node``.

    Keyed by the declaration's POSITION, not its short name: the ``apply`` of
    every companion in a file shares one, as do ``OneOf.show`` and
    ``WebSocketBodyOutput.show`` in one file, and a name-keyed lookup returns
    whichever registered last, naming a src that does not contain the call
    (INV-midag). A ``function_definition`` with no symbol (a local ``def``) is
    walked past.
    """
    current = node.parent
    while current is not None:
        if current.type == "function_definition":
            sym = symbol_declared_by(current, decl_index)
            if sym is not None:
                return sym
        current = current.parent
    return None


# Scope discrimination for a val/var (WI-jusus), so only a
# class/object/trait/enum/given-body val becomes a ``field`` and only a
# top-level val a ``variable``. Any LOCAL binding is NOT an API surface —
# emitting one is the function-local leak swift and go also guard against
# (INV-lanaz, INV-sidab). The local set must catch every non-body scope a val can sit
# directly under: a block/function/lambda, a ``case_clause`` (a braceless
# ``case _ => val w`` in a partial-function literal / match / try-catch — the
# *initializer* of a field or top-level val, which would otherwise climb to the
# body and leak; covers both Scala-2 ``case_block`` and Scala-3 ``indented_cases``
# chains since the val sits directly under ``case_clause``), and a Scala-3
# ``indented_block`` (a braceless nested initializer block).
_SCALA_LOCAL_SCOPE_TYPES = frozenset({
    "block", "function_definition", "function_declaration", "lambda_expression",
    "case_clause", "indented_block",
})
# Body nodes whose (named) owner makes a directly-contained val a field.
_SCALA_FIELD_BODY_TYPES = frozenset({
    "template_body", "enum_body", "with_template_body",
})
_SCALA_TYPE_DEF_TYPES = frozenset({
    "class_definition", "object_definition", "trait_definition",
    "enum_definition", "given_definition",
})

#: The only nodes a def that is part of its library's API sits under: the
#: bodies and definitions of named types, packages, an ``extension`` and the
#: file. Any other ancestor makes the def local: a def's body, a block, a
#: lambda, a ``case`` clause, a val's initializer, and the
#: ``instance_expression`` of an anonymous class (``new T { def m = .. }``),
#: whose members have no name a caller outside could write.
_SCALA_PUBLISHED_ANCESTOR_TYPES = _SCALA_FIELD_BODY_TYPES | _SCALA_TYPE_DEF_TYPES | frozenset({
    "package_object", "package_clause", "extension_definition", "compilation_unit",
})

#: The access modifiers that take a declaration out of the API. A qualified
#: one (``private[pkg]``) is read as the bare keyword
#: (:func:`_extract_modifiers_scala`): a user of the library is outside ``pkg``.
_SCALA_HIDING_MODIFIERS = frozenset({"private", "protected"})


def _scala_def_is_exported(node: "tree_sitter.Node", modifiers: list[str]) -> bool:
    """Whether a ``def`` is part of its library's API (``Symbol.is_exported``).

    Scala is public by default, so the rule is stated by what takes a def out:
    its own ``private`` / ``protected``, the same on a type it is declared in
    (at any depth), and being local (:data:`_SCALA_PUBLISHED_ANCESTOR_TYPES`).
    A member of an anonymous class is not exported: a caller reaches it through
    the type it implements, which is the call graph's matter and not this
    flag's.
    """
    if not _SCALA_HIDING_MODIFIERS.isdisjoint(modifiers):
        return False
    current = node.parent
    while current is not None:
        if current.type not in _SCALA_PUBLISHED_ANCESTOR_TYPES:
            return False
        if current.type in _SCALA_TYPE_DEF_TYPES and not _SCALA_HIDING_MODIFIERS.isdisjoint(
                _extract_modifiers_scala(current)):
            return False
        current = current.parent
    return True


def _scala_property_scope(
    node: "tree_sitter.Node", source: bytes
) -> tuple[Optional[str], Optional[str]]:
    """Classify a val/var by its nearest scope-defining ancestor (WI-jusus).

    Returns ``("field", owner)`` for a val/var directly in a NAMED
    class/object/trait/enum/given body, ``("variable", None)`` for a top-level
    val/var (reaches ``compilation_unit`` first), or ``(None, None)`` for a local
    binding (block/function/lambda/case/indented) OR an anonymous
    ``new Foo { val x = ... }`` / anonymous-given member (a body whose parent is
    not a NAMED type_definition — e.g. an ``instance_expression``). The NEAREST
    scope wins; the owner is the body's parent identifier (NOT
    ``_get_enclosing_type``, which would walk past an anonymous body to the outer
    type and mis-attribute the member).
    """
    current = node.parent
    while current is not None:
        if current.type in _SCALA_LOCAL_SCOPE_TYPES:
            return (None, None)
        if current.type in _SCALA_FIELD_BODY_TYPES:
            parent = current.parent
            if (
                parent is not None
                and parent.type in _SCALA_TYPE_DEF_TYPES
                and (nm := find_child_by_type(parent, "identifier")) is not None
            ):
                return ("field", node_text(nm, source))
            return (None, None)
        if current.type == "compilation_unit":
            return ("variable", None)
        current = current.parent  # pragma: no cover - a val's immediate parent is always a scope node in the bundled grammar
    return (None, None)  # pragma: no cover - every node is under compilation_unit


#: Named nodes of a ``parameters`` clause that are neither a parameter nor a
#: type: a comment between two parameters (``(/* c */ a: Int)``).
_SCALA_COMMENT_NODES: Final = frozenset({"comment", "block_comment"})

#: The clause keywords that change which arguments a clause takes: an
#: ``implicit`` or ``using`` clause is filled by the compiler, not the caller.
_SCALA_CLAUSE_KEYWORDS: Final = ("implicit", "using")


def _render_scala_param_clause(
    params: "tree_sitter.Node", source: bytes
) -> str:
    """Render one ``parameters`` clause as ``name: Type, ...``, keyword first.

    A parameter's type is its ``type`` field written as its source text,
    whatever node kind it is: a by-name ``=> T`` (``lazy_parameter_type``), a
    repeated ``T*`` (``repeated_parameter_type``), a path ``m.T``, a compound
    ``A with B``, a projection ``A#B``, a singleton ``x.type``, a structural
    ``{ def g: Int }``, an annotated ``Int @unchecked``, a literal ``1``, a
    named tuple or a type lambda. (A renderer that branches on a few kinds
    drops a parameter of any other kind whole.) A clause's ``implicit`` or
    ``using`` keyword is kept in front, and a ``using`` clause's anonymous
    parameters (``(using Ord[T])``, a bare type with no ``parameter`` node)
    are written as their types. The name is kept for display; the normalizer
    drops it. Defaults, ``inline`` and parameter annotations are not written.
    """
    keyword = next(
        (c.type for c in params.children if c.type in _SCALA_CLAUSE_KEYWORDS), None
    )
    items: list[str] = []
    for child in params.named_children:
        if child.type == "parameter":
            name = child.child_by_field_name("name")
            ptype = child.child_by_field_name("type")
            if name is not None and ptype is not None:
                items.append(f"{node_text(name, source)}: {node_text(ptype, source)}")
        elif keyword == "using" and child.type not in _SCALA_COMMENT_NODES:
            items.append(node_text(child, source))
    body = ", ".join(items)
    return f"{keyword} {body}" if keyword else body


def _scala_parameters_meta(
    node: "tree_sitter.Node", source: bytes,
) -> "list[dict[str, object]] | None":
    """``meta["parameters"]`` of a ``def`` (``overload_arity.parameter_entry``
    per parameter of its FIRST clause), or ``None`` (no key: the arity is
    not known).

    A call site writes one clause at a time: ``f(1)(2)`` is a call of ``f``
    with one argument, whose result is applied to the next, so the count a
    call stub carries (:func:`_scala_argument_count`) is compared with the
    first clause only. ``p: Int = 0`` has a default and ``xs: Int*`` takes
    any number. No key for a ``def`` with no clause (``def f: A => B`` is
    called ``f(x)``, an application of what it returns) or whose first clause
    is ``implicit`` / ``using`` (filled by the compiler, written by no
    caller), or a clause that does not parse.
    """
    return _scala_clause_entries(find_child_by_type(node, "parameters"), "parameter", source)


def _scala_clause_entries(
    clause: "tree_sitter.Node | None", parameter_type: str, source: bytes,
) -> "list[dict[str, object]] | None":
    """``overload_arity.parameter_entry`` per ``parameter_type`` node of one
    parameter clause (a ``def`` 's ``parameters``, a class's
    ``class_parameters``), or ``None`` for a clause that is absent, does not
    parse, or is ``implicit`` / ``using`` (:func:`_scala_parameters_meta`)."""
    if clause is None or clause.has_error or any(
        c.type in _SCALA_CLAUSE_KEYWORDS for c in clause.children
    ):
        return None
    entries: list[dict[str, object]] = []
    for param in clause.named_children:
        if param.type != parameter_type:
            continue
        name = param.child_by_field_name("name")
        ptype = param.child_by_field_name("type")
        entries.append(parameter_entry(
            node_text(name, source) if name is not None else "",
            node_text(ptype, source) if ptype is not None else None,
            default=param.child_by_field_name("default_value") is not None,
            variadic=ptype is not None and ptype.type == "repeated_parameter_type",
        ))
    return entries


def _scala_callable_meta(
    node: "tree_sitter.Node", source: bytes, annotations: "list[dict[str, object]]",
) -> "dict[str, object] | None":
    """A ``def``'s meta: its ``decorators`` and its ``parameters``
    (:func:`_scala_parameters_meta`), each when it has one."""
    meta: dict[str, object] = {"decorators": annotations} if annotations else {}
    parameters = _scala_parameters_meta(node, source)
    if parameters is not None:
        meta["parameters"] = parameters
    return meta or None


def _scala_argument_count(call: "tree_sitter.Node", source: bytes) -> "int | None":
    """How many arguments a ``call_expression`` writes in its one clause
    (:func:`_arguments_count`); a block argument (``f { .. }``) is one."""
    arguments = call.child_by_field_name("arguments")
    if arguments is None:  # pragma: no cover - the grammar gives every call its argument
        return None
    return _arguments_count(arguments, source) if arguments.type == "arguments" else 1


def _arguments_count(arguments: "tree_sitter.Node", source: bytes) -> "int | None":
    """How many arguments an ``arguments`` node holds, or ``None`` when that
    is not what the callee receives: a sequence passed whole (``xs: _*``,
    Scala 3 ``xs*``) fills a repeated parameter with any number."""
    count = 0
    for argument in arguments.named_children:
        if argument.type in _SCALA_COMMENT_NODES:
            continue
        if (argument.type == "ascription_expression" and find_child_by_type(
            argument, "repeated_parameter_type") is not None) or (
            argument.type == "postfix_expression"
            and node_text(argument.children[-1], source) == "*"
        ):
            return None
        count += 1
    return count


def _scala_created_type(node: "tree_sitter.Node", source: bytes) -> "str | None":
    """The type ``new T(..)`` constructs, as written with its type arguments
    removed (``a.b.Foo`` of ``new a.b.Foo[Int](1)``), the first of a
    ``new A with B``. ``None`` for a structural ``new { .. }``."""
    written = next((c for c in node.named_children if c.type in _SCALA_TYPE_NODES
                    or c.type == "compound_type"), None)
    while written is not None and written.type in ("generic_type", "compound_type"):
        written = written.named_children[0] if written.named_children else None
    if written is None or written.type not in ("type_identifier", "stable_type_identifier"):
        return None
    return "".join(node_text(written, source).split())


def _extract_scala_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a Scala function definition.

    Returns signature like:
    - "(x: Int, y: Int): Int" for regular functions
    - "(message: String)" for Unit functions (Unit omitted)
    - "(a: Int)(implicit ord: Ord[Int]): Int": one parenthesised group per
      parameter clause, so a curried ``def f(a: Int)(b: Int)`` is not the flat
      ``def f(a: Int, b: Int)``, and an ``implicit`` / ``using`` clause says so
    - "(): Int" for a parameterless ``def f: Int`` as for ``def f(): Int`` (the
      two cannot both be declared in one scope); "()" with no declared return
    - an extension method's receiver clauses first, as Scala 3 desugars it:
      ``extension (x: Int) def g(y: Int): Int`` reads "(x: Int)(y: Int): Int"

    Every parameter and the return type are written as their source text
    (:func:`_render_scala_param_clause`), whatever type node kind they are.
    """
    clauses = [c for c in node.children if c.type == "parameters"]
    if node.parent is not None and node.parent.type == "extension_definition":
        clauses = [c for c in node.parent.children if c.type == "parameters"] + clauses
    rendered = [_render_scala_param_clause(c, source) for c in clauses] or [""]
    signature = "".join(f"({c})" for c in rendered)

    rt = node.child_by_field_name("return_type")
    return_type = node_text(rt, source) if rt is not None else None
    if return_type and return_type != "Unit":
        signature += f": {return_type}"

    return signature


def _split_scala_clauses(signature: str) -> "tuple[list[str], str] | None":
    """Split ``(a)(b): R`` into its clause bodies ``["a", "b"]`` and ``": R"``.

    Counts round brackets only (a type's ``[`` / ``{`` never holds an
    unbalanced one), outside string literals (``find_matching_paren`` with
    Scala's quotes). None when a clause does not close.
    """
    clauses: list[str] = []
    i = 0
    while i < len(signature) and signature[i] == "(":
        j = find_matching_paren(signature, i, quotes=_SCALA_QUOTES)
        if j < 0:
            return None
        clauses.append(signature[i + 1:j])
        i = j + 1
    return clauses, signature[i:]


#: String-literal quotes in a Scala signature: no ``'``, which also opens a
#: Scala 2 symbol literal (``'sym``) that has no closing quote.
_SCALA_QUOTES = '"`'



def normalize_scala_signature(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a Scala signature for typed stable_id (spec §6 typed tier).

    Each parameter clause is normalized by the shared names-first normalizer
    and the results are concatenated: ``(a: Int)(using o: Ord): Int`` ->
    ``(Int)(using Ord)Int``. A clause's ``implicit`` / ``using`` keyword is
    lifted off before the shared normalizer reads the clause (it would take
    ``implicit o`` for a name) and put back in front of the clause's types. A
    one-clause signature without a keyword normalizes exactly as the shared
    normalizer alone does.

    Every type keeps a nested type's enclosing types and a singleton type
    whole (``keep_type_path``: ``Foo.Bar`` and ``Baz.Bar``, ``a.type`` and
    ``b.type`` hash apart), and a function, tuple or annotated type is
    written whole (the shared FQN strip does not cut it at its last dot).
    """
    from hypergumbo_core.analyze.base import normalize_signature_names_first
    split = _split_scala_clauses(signature) if signature else None
    if split is None or not split[0]:
        return normalize_signature_names_first(
            signature, type_params, return_sep=":", keep_type_path=True, quotes=_SCALA_QUOTES)
    clauses, rest = split
    parts: list[str] = []
    for index, clause in enumerate(clauses):
        keyword = next(
            (k for k in _SCALA_CLAUSE_KEYWORDS if clause.startswith(f"{k} ")), "")
        if keyword:
            clause = clause[len(keyword) + 1:]
        tail = rest if index == len(clauses) - 1 else ""
        normalized = normalize_signature_names_first(
            f"({clause}){tail}", type_params, return_sep=":", keep_type_path=True,
            quotes=_SCALA_QUOTES)
        assert normalized is not None  # a "(...)" text always normalizes
        parts.append(f"({keyword} {normalized[1:]}" if keyword else normalized)
    return "".join(parts)


# Scala modifier keywords extractable from the AST.
# tree-sitter-scala wraps access modifiers in ``modifiers`` → ``access_modifier``
# whose children are the keywords (private, protected, etc.).
SCALA_MODIFIER_KEYWORDS = {
    "private", "protected",
    "abstract", "final", "sealed",
    "override", "implicit", "lazy",
    "case",
}


def _extract_modifiers_scala(node: "tree_sitter.Node") -> list[str]:
    """Extract all modifiers from a Scala declaration node.

    Scala tree-sitter groups modifiers under a ``modifiers`` container.
    Access modifiers appear as ``access_modifier`` children wrapping
    the keyword (``private``, ``protected``).  Other modifiers like
    ``abstract``, ``sealed`` appear as direct keyword children inside
    ``modifiers``.  The ``case`` keyword is a direct child of the
    declaration node (not inside ``modifiers``).

    Returns a list of modifier strings like ``["private", "case"]``.
    """
    modifiers: list[str] = []
    for child in node.children:
        if child.type == "modifiers":
            for mod_node in child.children:
                if mod_node.type == "access_modifier":
                    for kw in mod_node.children:
                        if kw.type in SCALA_MODIFIER_KEYWORDS:
                            modifiers.append(kw.type)
                elif mod_node.type in SCALA_MODIFIER_KEYWORDS:
                    modifiers.append(mod_node.type)
        # ``case`` is a direct child, not inside modifiers
        elif child.type == "case":
            modifiers.append("case")
    return modifiers


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    element_types: "dict[str, str] | None" = None,
    callables: "dict[str, _ScalaCallable] | None" = None,
) -> FileAnalysis:
    """Extract symbols from a single Scala file, each type a stable id hashes
    written through the file's imports (:func:`_scala_type_names`)."""
    with resolving_type_names(_scala_type_names(tree, source)):
        return _extract_parsed_symbols(
            tree, source, file_path, run_id, element_types=element_types, callables=callables)


def _extract_parsed_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    element_types: "dict[str, str] | None" = None,
    callables: "dict[str, _ScalaCallable] | None" = None,
) -> FileAnalysis:
    """Extract symbols from a single Scala file.

    ``element_types`` (WI-gokop), when given, receives ``<Owner>.<member>`` ->
    the ELEMENT type of a container the member returns (``def files:
    Seq[File]`` -> ``File``), beside the return types this records in
    ``FileAnalysis.method_return_types``. First writer wins, as in the base
    aggregation of the latter. ``callables``, when given, receives each
    ``def``'s symbol id -> its :class:`_ScalaCallable` (every overload, not
    the first writer's).
    """
    analysis = FileAnalysis()
    # WI-gokop: a registered type is written as the DECLARING file names it, so a
    # library type is qualified through THIS file's imports (``FileWriter`` ->
    # ``java.io.FileWriter``) and a caller that never imports it -- inference
    # needs no import -- still gets the path. java's registry does the same
    # (WI-gajuh). Pass 2 keeps the path, which tells same-named project types
    # apart, and looks a member up by the simple name
    # (:meth:`_ScalaReceiverTyper._member`).
    import_hints = _extract_import_hints(tree, source)
    # WI-pivap, ADR-0064: the full declared name of every symbol, which the
    # inheritance linker checks an imported or qualified base against and the
    # shared call resolution finds a declaration by. The header package is
    # not hashed by any stable id, and neither is this name.
    file_package = _scala_header_package(tree.root_node, source)

    def _declared(node: "tree_sitter.Node", name: str) -> str:
        """``Symbol.qualified_name``: the file's header package and the NAMES
        of the scopes around ``node`` (a braced package, a type, a ``def``,
        a package object), not the labels its id hashes, then ``name``:
        ``a.b.Obj.Deferred.go``, ``a.b.f``, ``a.util.f`` for a member of
        ``package object util``, ``a.b.C.this`` for a secondary constructor."""
        chain = ".".join((*_scala_scope(node, source, names_only=True), name))
        return ".".join(p for p in (file_package, chain) if p)

    def _inheritance_meta(node: "tree_sitter.Node") -> dict[str, object]:
        """``base_classes`` of a class / object / trait / enum (its
        ``extends``) or of an anonymous class (the types it instantiates), and
        the import each BARE base came through (``base_class_imports``,
        WI-pivap); empty when it names no parent. A dotted base carries its
        own qualifier."""
        bases = (_scala_instance_parents(node, source) if _scala_is_anonymous_class(node)
                 else _extract_extends_clause(node, source))
        meta: dict[str, object] = {"base_classes": bases} if bases else {}
        imports = {b: import_hints[b] for b in bases if "." not in b and b in import_hints}
        if imports:
            meta["base_class_imports"] = imports
        return meta

    def _qualified(name: str) -> str:
        return name if "." in name else import_hints.get(name, name)

    def _register_type(key: str, name: "str | None") -> None:
        if name is not None:
            analysis.method_return_types.setdefault(key, _qualified(name))

    def _register_callable(symbol: Symbol, node: "tree_sitter.Node", key: str) -> None:
        """A ``def``'s return type, into the registry under ``key`` (first
        writer wins) and, with its clauses, into ``callables`` under its id."""
        returns = _extract_scala_return_type_name(node, source)
        _register_type(key, returns)
        if callables is not None:
            callables[symbol.id] = _scala_callable(
                node, source, _qualified(returns) if returns is not None else None)

    def _register_element(key: str, type_holder: "tree_sitter.Node | None") -> None:
        name = _declared_element(type_holder, source)
        if name is not None and element_types is not None:
            element_types.setdefault(key, _qualified(name))

    # The file-identity anchor for this file's symbols (WI-bokab). ``file_path`` is
    # the repo-relative path (the extract override passes ``rel_path``). Folded into
    # make_typed_stable_id's containing slot so same-name functions/methods in
    # different files hash distinctly.
    file_stable_id = make_file_stable_id("scala", normalize_path(file_path))

    # The anonymous classes that get a node: each one some emitted ``def`` is
    # named under, so every member's owner is a node and no node is empty.
    anonymous_classes = {
        (owner.start_byte, owner.end_byte)
        for candidate in iter_tree(tree.root_node)
        if _scala_emitted_def_name(candidate) is not None
        and (owner := _scala_anonymous_class(candidate, source)) is not None
    }

    for node in iter_tree(tree.root_node):
        if node.type == "function_definition":
            name_node = _scala_emitted_def_name(node)
            if name_node:
                func_name = node_text(name_node, source)
                enclosing_type = _scala_member_owner(node, source)
                # WI-rupum: Scala secondary constructors are parsed as
                # ``function_definition`` with identifier text "this" —
                # ``def this(arg) = this(...)``. These are not methods;
                # they're constructors, invoked by ``new ClassName(arg)``.
                # Read as methods, they would rank as top dead-code
                # candidates (``KafkaConfig.this``), because the static
                # call graph never reaches them.
                is_secondary_ctor = (
                    func_name == "this" and enclosing_type is not None
                )
                if is_secondary_ctor:
                    full_name = f"{enclosing_type}.this"
                    kind = "constructor"
                elif enclosing_type:
                    full_name = f"{enclosing_type}.{func_name}"
                    kind = "method"
                else:
                    full_name = func_name
                    kind = "function"

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                signature = _extract_scala_signature(node, source)
                modifiers = _extract_modifiers_scala(node)
                annotations = _extract_annotations_scala(node, source)
                meta = _scala_callable_meta(node, source, annotations)

                # Typed stable_id (spec §6 typed tier)
                norm_sig = _scala_callable_hashed(node, source)
                # INV-fabih: the FULL owner chain, not the nearest owner
                # (``full_name``), which two nested same-name owners share.
                stable_id = make_typed_stable_id(
                    kind, norm_sig, visibility_from_modifiers(modifiers),
                    name=func_name,
                    qualified_name=_scala_scope_chain(node, source, func_name),
                    file_stable_id=file_stable_id,
                ) if norm_sig else None

                # WI-rupum: secondary constructors are inherently part
                # of the public API of their enclosing class (something
                # calls them via ``new``) — mark is_exported=True so
                # dead-code-maybe's --seeds exports mode treats them
                # as reachable. The constructor kind ALSO excludes them
                # from the dead-code candidate list at the kind filter.
                # Any other def: :func:`_scala_def_is_exported`.
                symbol = Symbol(
                    id=make_symbol_id("scala", str(file_path), start_line, end_line, full_name, kind),
                    name=full_name,
                    kind=kind,
                    language="scala",
                    qualified_name=_declared(node, func_name),
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=stable_id,
                    signature=signature,
                    modifiers=modifiers,
                    meta=meta,
                    is_exported=is_secondary_ctor or _scala_def_is_exported(node, modifiers),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "scala"),
                    line_span=end_line - start_line + 1,
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[func_name] = symbol
                analysis.symbol_by_name[full_name] = symbol
                if not is_secondary_ctor:
                    _register_callable(symbol, node, full_name)
                    _register_element(full_name, node.child_by_field_name("return_type"))

        elif node.type == "function_declaration":
            name_node = _scala_emitted_def_name(node)
            if name_node:
                func_name = node_text(name_node, source)
                enclosing_type = _scala_member_owner(node, source)
                if enclosing_type:
                    full_name = f"{enclosing_type}.{func_name}"
                else:
                    full_name = func_name  # pragma: no cover - abstract methods are in traits

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                signature = _extract_scala_signature(node, source)
                modifiers = _extract_modifiers_scala(node)
                annotations = _extract_annotations_scala(node, source)
                meta = _scala_callable_meta(node, source, annotations)

                # Typed stable_id (spec §6 typed tier)
                norm_sig = _scala_callable_hashed(node, source)
                stable_id = make_typed_stable_id(
                    "method", norm_sig, visibility_from_modifiers(modifiers),
                    name=func_name,
                    qualified_name=_scala_scope_chain(node, source, func_name),
                    file_stable_id=file_stable_id,
                ) if norm_sig else None

                symbol = Symbol(
                    id=make_symbol_id("scala", str(file_path), start_line, end_line, full_name, "method"),
                    name=full_name,
                    kind="method",
                    language="scala",
                    qualified_name=_declared(node, func_name),
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=stable_id,
                    signature=signature,
                    modifiers=modifiers,
                    meta=meta,
                    is_exported=_scala_def_is_exported(node, modifiers),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "scala"),
                    line_span=end_line - start_line + 1,
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[func_name] = symbol
                analysis.symbol_by_name[full_name] = symbol
                _register_callable(symbol, node, full_name)
                _register_element(full_name, node.child_by_field_name("return_type"))

        elif node.type == "class_parameter":
            # WI-gokop: a class parameter is a member its owner's callers can
            # reach (always for a case class or a ``val`` parameter), and Scala
            # reads a member exactly as it calls a parameterless ``def``, so it
            # registers like one: ``box.boxed.write(..)`` types ``boxed``.
            member = _class_parameter_member(node, source)
            if member is not None:
                _register_type(
                    member, _registrable_type(_declared_type_name(node, source), node, source))
                _register_element(member, node)
                if _is_member_parameter(node):
                    symbol = _class_parameter_field(
                        node, source, member, _declared, file_path, run_id, file_stable_id)
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[member] = symbol

        elif node.type == "instance_expression" and (
                node.start_byte, node.end_byte) in anonymous_classes:
            # An anonymous class: a ``class`` node named as its members' owner
            # (:func:`_scala_member_owner` of its body), with the types it
            # instantiates as its bases. The source names no type, so it has no
            # qualified name and is no API; its stable_id is the class formula
            # over its scopes and its label, which no other id hashes.
            # (Both are set for every node in ``anonymous_classes``; the
            # fallbacks only type them.)
            body = find_child_by_type(node, "template_body")
            type_name = (_scala_member_owner(body, source) if body is not None else None) or (
                _SCALA_ANONYMOUS_WORD)
            label = _scala_anonymous_label(node, source) or _SCALA_ANONYMOUS_WORD
            start_line = node.start_point[0] + 1
            end_line = node.end_point[0] + 1
            class_meta = _inheritance_meta(node)
            class_meta["anonymous"] = True
            analysis.add_symbol(Symbol(
                id=make_symbol_id("scala", str(file_path), start_line, end_line, type_name, "class"),
                name=type_name,
                kind="class",
                language="scala",
                qualified_name=None,
                path=str(file_path),
                span=Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                origin_run_id=run_id,
                stable_id=scoped_table_stable_id(
                    kind="class", lang="scala", path=file_path, name=label,
                    scope=_scala_scope(node, source),
                ),
                meta=class_meta,
                is_exported=False,
            ), node)

        elif node.type == "class_definition":
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                type_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                annotations = _extract_annotations_scala(node, source)
                # Not named `meta`: that is a different construct's meta dict
                # earlier in this method (mypy [no-redef]). Typed
                # non-Optional and built up as a dict, then coerced to None only at
                # the Symbol via `or None`, so indexed assignment type-checks
                # instead of tripping [index] on the `| None` arm (WI-hokag).
                class_meta = _inheritance_meta(node)
                if annotations:
                    class_meta["decorators"] = annotations

                symbol = Symbol(
                    id=make_symbol_id("scala", str(file_path), start_line, end_line, type_name, "class"),
                    name=type_name,
                    kind="class",
                    language="scala",
                    qualified_name=_declared(node, type_name),
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    # INV-fabih: the table formula over the enclosing scopes
                    # (the backstop's own value for a top-level class).
                    stable_id=scoped_table_stable_id(
                        kind="class", lang="scala", path=file_path, name=type_name,
                        scope=_scala_scope(node, source),
                    ),
                    meta=class_meta or None,
                    modifiers=_extract_modifiers_scala(node),
                )
                analysis.add_symbol(symbol, node)
                if callables is not None and "case" in symbol.modifiers:
                    callables[symbol.id] = _scala_case_apply(node, source, _qualified(type_name))
                analysis.symbol_by_name[type_name] = symbol

        elif node.type == "object_definition":
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                type_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                modifiers = _extract_modifiers_scala(node)
                # An object's ``extends`` / ``with`` bases too, as classes and
                # traits record theirs: without an inheritance edge for
                # ``object Factory extends Base``, a call on the object to an
                # inherited member could never be walked to ``Base`` (WI-kipol).
                symbol = Symbol(
                    id=make_symbol_id("scala", str(file_path), start_line, end_line, type_name, "object"),
                    name=type_name,
                    kind="object",
                    language="scala",
                    qualified_name=_declared(node, type_name),
                    meta=_inheritance_meta(node) or None,
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=make_typed_stable_id(
                        "object", "", visibility_from_modifiers(modifiers),
                        name=type_name,
                        qualified_name=_scala_scope_chain(node, source, type_name),
                        file_stable_id=file_stable_id,
                    ),
                    modifiers=modifiers,
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[type_name] = symbol

        elif node.type == "trait_definition":
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                type_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol = Symbol(
                    id=make_symbol_id("scala", str(file_path), start_line, end_line, type_name, "trait"),
                    name=type_name,
                    kind="trait",
                    language="scala",
                    qualified_name=_declared(node, type_name),
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=scoped_table_stable_id(
                        kind="trait", lang="scala", path=file_path, name=type_name,
                        scope=_scala_scope(node, source),
                    ),
                    meta=_inheritance_meta(node) or None,
                    modifiers=_extract_modifiers_scala(node),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[type_name] = symbol

        elif node.type == "enum_definition":
            # WI-pujiz: emit the Scala 3 enum owner (kind="enum", in
            # CONTAINER_KINDS) so the containment linker roots the enum body's
            # val/var fields (Color.rgb -> Color). The `given` owner is emitted
            # below.
            #
            # The enum's CASES are emitted too (WI-dorop): without them a
            # reverse slice from the enum returns the container alone, which a
            # consumer reads as "this enum is dead". scala is not gated by the
            # emission-parity matrix (hypergumbo-core's
            # ``test_emission_parity_matrix.py``), so no matrix gate checks this.
            name_node = find_child_by_type(node, "identifier")
            if name_node:
                type_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                symbol = Symbol(
                    id=make_symbol_id("scala", str(file_path), start_line, end_line, type_name, "enum"),
                    name=type_name,
                    kind="enum",
                    language="scala",
                    qualified_name=_declared(node, type_name),
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=scoped_table_stable_id(
                        kind="enum", lang="scala", path=file_path, name=type_name,
                        scope=_scala_scope(node, source),
                    ),
                    # A Scala 3 enum extends traits / classes as a class does.
                    meta=_inheritance_meta(node) or None,
                    modifiers=_extract_modifiers_scala(node),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[type_name] = symbol

                # WI-dorop: one kind="field" per enum CASE, named
                # `Color.Red` — the `.` separator scala already uses for its
                # fields (`f"{owner}.{prop_name}"`) and methods, and one the
                # containment linker splits on.
                #
                # TWO member node types, not one: `simple_enum_case` (`case
                # Red`) and `full_enum_case` (`case Node(v: Int)`). And a
                # single `case Green, Blue` parses as ONE
                # `enum_case_definitions` holding TWO `simple_enum_case`
                # siblings, so the walk iterates CASES rather than
                # case-definition groups — a per-group loop would silently drop
                # every case after the first comma.
                #
                # Modifiers come from the ENUM, not the case: the `case`
                # keyword is a sibling token of the case node rather than a
                # child, so `_extract_modifiers_scala(case_node)` returns []
                # and a case has no visibility of its own to read.
                enum_modifiers = _extract_modifiers_scala(node)
                enum_chain = _scala_scope_chain(node, source, type_name)
                enum_body = find_child_by_type(node, "enum_body")
                for group in enum_body.children if enum_body else ():
                    if group.type != "enum_case_definitions":
                        continue
                    for case_node in group.children:
                        if case_node.type not in (
                            "simple_enum_case", "full_enum_case",
                        ):
                            continue
                        case_name_node = find_child_by_type(
                            case_node, "identifier",
                        )
                        if case_name_node is None:  # pragma: no cover - a case always names
                            continue
                        case_name = node_text(case_name_node, source)
                        case_full = f"{type_name}.{case_name}"
                        c_start = case_node.start_point[0] + 1
                        c_end = case_node.end_point[0] + 1
                        case_sym = Symbol(
                            id=make_symbol_id(
                                "scala", str(file_path), c_start, c_end,
                                case_full, "field",
                            ),
                            name=case_full,
                            kind="field",
                            language="scala",
                            qualified_name=_declared(case_node, case_name),
                            path=str(file_path),
                            span=Span(
                                start_line=c_start,
                                end_line=c_end,
                                start_col=case_node.start_point[1],
                                end_col=case_node.end_point[1],
                            ),
                            origin=PASS_ID,
                            origin_run_id=run_id,
                            modifiers=enum_modifiers,
                            stable_id=make_typed_stable_id(
                                "field", "",
                                visibility_from_modifiers(enum_modifiers),
                                name=case_name,
                                qualified_name=f"{enum_chain}.{case_name}",
                                file_stable_id=file_stable_id,
                            ),
                            line_span=c_end - c_start + 1,
                            # A case is as reachable as its enum; Scala has no
                            # per-case visibility modifier.
                            is_exported=not any(
                                m in enum_modifiers
                                for m in ("private", "protected")
                            ),
                        )
                        analysis.add_symbol(case_sym, case_node)
                        # Qualified name only — scala.py deliberately does not
                        # register short names (see the note on the member
                        # branches below).
                        analysis.symbol_by_name[case_full] = case_sym

        elif node.type == "given_definition":
            # A Scala 3
            # `given` is a typeclass / interface INSTANCE, the same construct
            # Haskell/Lean/PureScript already emit as kind="instance" (the
            # cross-language canonical). Per ADR-0027 a distinct source keyword
            # does NOT earn a new kind when a canonical role already fits (that
            # would fragment the canonical), so the NAMED
            # given owner is emitted as kind="instance"; `instance` is in
            # CONTAINER_KINDS, so the given body's val/var fields
            # (intOrd.cached -> intOrd) root under it. (WI-pujiz) An anonymous
            # given is named as the compiler names it (``given_Ord_Long``,
            # :func:`_scala_given_name`; WI-nugod).
            # Its members are not fields (``_scala_property_scope``) and
            # it labels no scope chain (``_scala_scope``): either would move ids.
            given_name = _scala_given_name(node, source)
            if given_name is not None:
                type_name = given_name
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                modifiers = _extract_modifiers_scala(node)

                symbol = Symbol(
                    id=make_symbol_id("scala", str(file_path), start_line, end_line, type_name, "instance"),
                    name=type_name,
                    kind="instance",
                    language="scala",
                    qualified_name=_declared(node, type_name),
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    # The given's type (and its type parameters and ``using``
                    # clauses) is hashed, read as a ``def``'s signature is
                    # (:func:`_scala_callable_hashed`): ``given a:
                    # Ordering[Int]`` -> ``()Ordering[Int]``, so retyping a
                    # given moves its id (history: WI-nugod).
                    stable_id=make_typed_stable_id(
                        "instance", _scala_callable_hashed(node, source) or "",
                        visibility_from_modifiers(modifiers),
                        name=type_name,
                        qualified_name=_scala_scope_chain(node, source, type_name),
                        file_stable_id=file_stable_id,
                    ),
                    modifiers=modifiers,
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[type_name] = symbol

        elif node.type in (
            "val_definition", "var_definition",
            "val_declaration", "var_declaration",
        ):
            # Emit a kind="field" Symbol for a
            # class/object/trait/enum/given-body val/var and a kind="variable"
            # Symbol for a top-level val/var. A local binding / anonymous-object
            # member is skipped (see _scala_property_scope). Documented fails-safe
            # deferrals (miss the symbol, never emit a WRONG one): a tuple-pattern
            # ``val (a, b) = t`` and a multi-name ``val a, b = 0`` (the name is an
            # ``identifiers`` container, no direct ``identifier`` child -> skipped);
            # and package-object members. Constructor ``val``/``var`` params are
            # the ``class_parameter`` branch's (WI-nugod). (history: WI-jusus)
            scope, owner = _scala_property_scope(node, source)
            name_node = find_child_by_type(node, "identifier")
            if scope is not None and name_node is not None and not _in_structural_type(node):
                prop_name = node_text(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                # The declared type, whatever its node kind (``List[Int]``,
                # ``m.T``, ``Int => Int``, ``A with B``): reading only a
                # ``type_identifier`` child would leave every other kind out
                # of the signature and the typed stable_id. The stable id hashes it
                # with each name written through the file's imports.
                type_node = node.child_by_field_name("type")
                prop_type = (
                    node_text(type_node, source) if type_node is not None else None
                )
                modifiers = _extract_modifiers_scala(node)
                annotations = _extract_annotations_scala(node, source)
                meta = {"decorators": annotations} if annotations else None

                if scope == "field":
                    full_name = f"{owner}.{prop_name}"
                    stable_id = make_typed_stable_id(
                        "field", canonical_type_names(prop_type or ""),
                        visibility_from_modifiers(modifiers),
                        name=prop_name,
                        qualified_name=_scala_scope_chain(node, source, prop_name),
                        file_stable_id=file_stable_id,
                    )
                else:
                    full_name = prop_name
                    stable_id = make_variable_stable_id(
                        "scala", str(file_path), prop_name
                    )

                symbol = Symbol(
                    id=make_symbol_id("scala", str(file_path), start_line, end_line, full_name, scope),
                    name=full_name,
                    kind=scope,
                    language="scala",
                    qualified_name=_declared(node, prop_name),
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    stable_id=stable_id,
                    signature=prop_type,
                    modifiers=modifiers,
                    meta=meta,
                    is_exported=not any(
                        m in modifiers for m in ("private", "protected")
                    ),
                    line_span=end_line - start_line + 1,
                )
                analysis.add_symbol(symbol, node)
                # Register a FIELD only under its qualified name (never its bare
                # short name): symbol_by_name is the edge pass's local_symbols
                # resolution index, and a short-name field/variable would shadow a
                # same-named callable (a call mis-resolving to a field, or a field
                # returned as an enclosing "function"). Short-name lookups
                # go through the NameResolver suffix index. A variable is never a
                # call target, so it is not registered here at all.
                if scope == "field":
                    analysis.symbol_by_name[full_name] = symbol
                    # WI-gokop: a typed (or constructed) member is read like a
                    # parameterless ``def``, so it registers like one.
                    _inst = find_child_by_type(node, "instance_expression")
                    _holder = _inst if _inst is not None else node
                    _register_type(full_name, _registrable_type(
                        _declared_type_name(_holder, source), node, source))
                    _register_element(full_name, _holder)

    return analysis


def _extract_param_types_scala(
    node: "tree_sitter.Node", source: bytes,
) -> dict[str, str]:
    """Extract parameter name → type mapping from a Scala function definition.

    Enables type inference for method calls on typed parameters, e.g.:
        def process(client: Client) = { client.send() }
    resolves client.send() → Client.send.

    Scala parameters use ``parameter`` nodes inside ``parameters`` with
    identifier (name) then type_identifier (type).
    """
    param_types: dict[str, str] = {}
    for child in node.children:
        if child.type == "parameters":
            for subchild in child.children:
                if subchild.type == "parameter":
                    param_name = None
                    for pc in subchild.children:
                        if pc.type == "identifier" and param_name is None:
                            param_name = node_text(pc, source)
                    param_type = _declared_type_name(subchild, source)
                    if param_name and param_type:
                        param_types[param_name] = param_type
    return param_types


#: WI-gokop. The scopes whose DIRECT children may declare a ``val`` / ``var`` that
#: a later expression reads. In a BLOCK-like scope a declaration is visible only
#: after it; in a TEMPLATE-like scope every member is visible everywhere in it.
_SCALA_BLOCK_SCOPES: Final = frozenset({"block", "indented_block", "case_clause"})
_SCALA_TEMPLATE_SCOPES: Final = frozenset({
    "template_body", "with_template_body", "enum_body", "compilation_unit",
})
_SCALA_VALUE_DEFS: Final = frozenset({
    "val_definition", "var_definition", "val_declaration", "var_declaration",
})
#: The types whose methods a ``this`` / bare call inside them belongs to.
_SCALA_OWNER_DEFS: Final = frozenset({"class_definition", "object_definition", "trait_definition"})


#: WI-gokop. Generic types whose ONE type argument is the element a ``for``
#: generator, an element-passing call's lambda, or a projection (``.get``,
#: ``.head``) hands out. ``Either`` is right-biased: its element is ``R``. A
#: ``Map`` hands out pairs, so it is not here.
_SCALA_ELEMENT_CONTAINERS: Final = frozenset({
    "List", "Seq", "IndexedSeq", "LinearSeq", "Vector", "Set", "SortedSet",
    "Iterable", "Iterator", "Array", "ArraySeq", "Stream", "LazyList", "Buffer",
    "ArrayBuffer", "ListBuffer", "Queue", "Option", "Some", "Future", "Try",
    "Success", "Either", "NonEmptyList",
})
#: Methods whose function argument receives ONE element of the receiver.
_SCALA_ELEMENT_PASSING: Final = frozenset({
    "map", "flatMap", "foreach", "filter", "filterNot", "withFilter", "exists",
    "forall", "find", "count", "takeWhile", "dropWhile", "partition", "span",
    "groupBy", "sortBy", "maxBy", "minBy", "maxByOption", "minByOption",
    "distinctBy", "tapEach", "collect", "collectFirst", "indexWhere",
})
#: Methods that return a container of the receiver's OWN elements.
_SCALA_ELEMENT_PRESERVING: Final = frozenset({
    "filter", "filterNot", "withFilter", "take", "drop", "takeRight", "dropRight",
    "takeWhile", "dropWhile", "distinct", "distinctBy", "reverse", "sorted",
    "sortBy", "sortWith", "tail", "init", "slice", "toList", "toSeq", "toVector",
    "toSet", "toIndexedSeq", "toArray", "toIterable", "iterator", "view",
    "headOption", "lastOption", "find",
})
#: Methods that return ONE element of the receiver -- the call-site projection
#: Rust's ``?`` / ``.unwrap()`` is, which is where Scala's wrapper is unwrapped.
_SCALA_ELEMENT_PROJECTING: Final = frozenset({
    "get", "head", "last", "getOrElse", "orNull", "next",
})


def _generic_element(generic: "tree_sitter.Node", source: bytes) -> "tree_sitter.Node | None":
    """The type node a container's element is, or ``None`` for any other type."""
    base = next((c for c in generic.children
                 if c.type in ("type_identifier", "stable_type_identifier")), None)
    targs = find_child_by_type(generic, "type_arguments")
    if base is None or targs is None:  # pragma: no cover - a generic type has both
        return None
    container = node_text(base, source).rsplit(".", 1)[-1]
    args = [c for c in targs.children if c.is_named]
    if container not in _SCALA_ELEMENT_CONTAINERS:
        return None
    if container == "Either":
        return args[-1] if len(args) == 2 else None
    return args[0] if len(args) == 1 else None


def _declared_element(node: "tree_sitter.Node | None", source: bytes) -> "str | None":
    """The element type a declaration's type states (``xs: Seq[File]`` -> ``File``).

    ``node`` is the declaration (its first type child is read, as
    :func:`_declared_type_name` reads it) or a type node itself. Refused like an
    inferred type (:func:`_registrable_type`): the element of ``Seq[String]``
    can qualify to nothing, and only invites the short-name mis-bind.
    """
    if node is None:
        return None
    if node.type not in _SCALA_TYPE_NODES:
        node = next((c for c in node.children if c.type in _SCALA_TYPE_NODES), None)
    if node is None or node.type != "generic_type":
        return None
    element = _generic_element(node, source)
    if element is None:
        return None
    return _registrable_type(_type_node_name(element, source), node, source)


def _pattern_binds(pattern: "tree_sitter.Node", name: str, source: bytes) -> "_Binder | None":
    """The binder a PATTERN makes for ``name``, or ``None`` when it binds none.

    A lowercase identifier in a Scala pattern is a binder; a capitalised one is a
    stable identifier the pattern COMPARES against (``case Foo =>``), so it binds
    nothing. ``case q: FileWriter`` (a ``typed_pattern``) declares the type;
    every other binder -- ``case Some(x)``, ``case h :: t``, a tuple -- binds a
    name whose type the pattern does not state.
    """
    if pattern.type == "identifier":
        text = node_text(pattern, source)
        return _Binder() if text == name and not text[:1].isupper() else None
    if pattern.type == "typed_pattern":
        bound = find_child_by_type(pattern, "identifier")
        if bound is not None and node_text(bound, source) == name:
            return _Binder(declared=pattern)
    for child in pattern.children:
        if child.type in _SCALA_TYPE_NODES:
            continue
        found = _pattern_binds(child, name, source)
        if found is not None:
            return found
    return None


#: The node types of a ``def`` a bare name can call.
_SCALA_DEF_NODES: Final = frozenset({"function_definition", "function_declaration"})


def _def_name(node: "tree_sitter.Node", source: bytes) -> "str | None":
    """The name a ``def`` declares (an operator's too), or ``None``."""
    name = node.child_by_field_name("name")
    return node_text(name, source) if name is not None else None


class _Binding(NamedTuple):
    """What :meth:`_ScalaReceiverTyper.nearest_binding` found: the scope node
    that binds the name, and either the value binder or the ``def`` nodes."""

    scope: "tree_sitter.Node"
    value: "_Binder | None"
    defs: "tuple[tree_sitter.Node, ...]"


class _Binder(NamedTuple):
    """What the binder of a name says about its value (WI-gokop).

    At most one field is set; none set is a binder of UNKNOWN type, which still
    shadows every same-named binding outside it.
    """

    #: A declaration whose own children carry the declared type: a parameter, a
    #: class parameter, a typed lambda binding, a ``typed_pattern``.
    declared: "tree_sitter.Node | None" = None
    #: A ``val`` / ``var`` definition: annotation, ``new``, else its initialiser.
    value_def: "tree_sitter.Node | None" = None
    #: An expression whose TYPE the name takes (``for { y = expr }``).
    expr: "tree_sitter.Node | None" = None
    #: A container expression whose ELEMENT the name takes: a ``for`` generator,
    #: or the receiver of an element-passing call (``xs.map(x => ..)``).
    element_of: "tree_sitter.Node | None" = None


def _element_passing_receiver(
    call_arg: "tree_sitter.Node", source: bytes,
) -> "tree_sitter.Node | None":
    """The receiver whose elements ``call_arg`` -- a function argument -- is passed.

    ``call_arg`` sits under ``arguments`` (``xs.map(x => ..)``) or is itself the
    block / case block argument (``xs.map { x => .. }``). The call must be
    ``recv.m`` with ``m`` in :data:`_SCALA_ELEMENT_PASSING`.
    """
    holder = call_arg.parent
    if holder is not None and holder.type == "arguments":
        holder = holder.parent
    elif holder is not None and holder.type == "block":
        holder = holder.parent
    if holder is None or holder.type != "call_expression":
        return None
    function = holder.child_by_field_name("function")
    if function is None or function.type != "field_expression":
        return None
    field = function.child_by_field_name("field")
    if field is None or node_text(field, source) not in _SCALA_ELEMENT_PASSING:
        return None
    return function.child_by_field_name("value")


def _this_owner(at: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """The class, object or trait ``this`` is at ``at``, by position: the
    nearest one around it. ``None`` outside any, and in an enum, a given or
    an anonymous class, whose ``this`` this file cannot name."""
    cur = at.parent
    while cur is not None:
        if cur.type in _SCALA_OWNER_DEFS:
            return cur
        if cur.type in ("enum_definition", "given_definition") or (
            cur.type == "instance_expression"
            and find_child_by_type(cur, "template_body") is not None
        ):
            return None
        cur = cur.parent
    return None


class _ScalaReceiverTyper:
    """The type of a receiver EXPRESSION, for one file of Pass 2 (WI-gokop).

    The ``var_types`` map is filled by DECLARATIONS only, which leaves
    every inferred binding untyped: ``val x = mk()``, ``mk().foo()``,
    ``a.b.foo()``, ``this.foo()``, ``for (y <- ys)``, ``xs.map(z => z.foo())``.
    This class types those.

    TWO SOURCES, IN THIS ORDER.

    1. A LEXICAL walk from the expression outwards finds the NEAREST binder of
       a name (:class:`_Binder`): a lambda parameter, a ``case`` pattern, a
       ``for`` enumerator, a parameter, a class parameter, or a ``val`` /
       ``var`` of an enclosing block or template. When that binder's type can
       be said, it is the answer, and it beats the map. The walk
       stops at the nearest binder either way, so a typed ``val`` OUTSIDE a
       lambda never types the lambda's same-named parameter.
    2. Otherwise the ``var_types`` map answers, with what is in scope where
       the walk stands: the enclosing functions' declared parameters and
       ``val``s, class parameters, and template ``val``s
       (``ScopedVarTypes``, INV-zabud). An untyped binder does not hide those:
       ``{ s => s.get(k) }`` inside ``def run(s: State)`` reads ``s`` as a
       ``State``. A name typed only in ANOTHER function is not an answer: a
       file-wide map would read every ``s`` in a file as whatever one
       function declared its own ``s`` to be. An INFERRED binding is never
       written to the map.

    TYPES. An INFERRED binding takes the type of its right-hand side, through the
    return-type registry the base analyzer aggregates from every file's
    ``method_return_types``. A call looks its callee up as ``<Owner>.<name>``:
    the receiver's type for ``r.m()``, the enclosing types (and an anonymous
    class's parent) for a bare ``m()``, then a top-level ``m``; each owner's
    base classes are walked when it does not declare the member.
    ``x.asInstanceOf[T]`` is a ``T``. A summoner ``Name[T]`` (no argument
    list) is ``Name.apply[T]`` with its implicit arguments: what the ``apply``
    of ``object Name`` that declares no explicit parameter clause returns.

    CLAUSES. A curried call ``f(a)(b)`` (``Retry[IO](policy)(client)``) is the
    result of applying every clause it writes, so it takes the return type of
    the ``def`` -- found as a one-clause call's is: on the receiver's type and
    its bases, the enclosing types, a top-level ``def``, a companion's
    ``apply`` -- whose explicit clauses it writes, with none, some or all of
    its ``implicit`` / ``using`` clauses passed by hand
    (:meth:`_ScalaCallable.takes`; of several, by the first clause's argument
    count). Writing more clauses than a ``def`` declares applies its result
    (``def f(a: Int): B => C`` called ``f(1)(b)``); writing fewer is a
    PARTIAL APPLICATION, a function value: neither types anything. That rule
    holds wherever the declarations are read (a curried call, a summoner, a
    companion's ``apply``, a one-clause call of a name its owner declares
    more than once: :meth:`_overloads_return`); a one-clause call ``f(a)`` of
    a ``def`` declared once keeps the registry's answer, which reads no
    clauses, so ``w.f(1)`` of a ``def f(a: Int)(b: Int): T`` is typed ``T``
    (compiled Scala 2 rejects such a call written without ``_``; Scala 3
    eta-expands it). The ELEMENT of a curried call's result is not read.

    A COMPANION'S ``apply``. A bare ``Foo(..)`` is what the ``apply`` of
    ``object Foo`` that the call can be returns: of several, the ones its
    argument count fits (:func:`_scala_taking`), and two that fit and return
    different types say nothing. A ``case class Foo`` 's synthesised ``apply``
    is one of them (:func:`_scala_case_apply`, counted on the class's first
    parameter clause): ``Foo(1)`` that it and a declared ``apply(s: String):
    Bar`` both take is a tie, typed nothing, and the call's stub lists both
    as ``candidates`` (:meth:`companion_tie`). A declared ``apply`` with the
    case class's own parameters replaces the synthesised one in the compiler
    (Scala 2.12.2 on, and Scala 3); whether two parameter lists are one is a
    judgment of types, not made here, so it too is a tie, whose two members
    return the class. When the companion
    declares no ``apply`` the call can be, a class ``Foo`` is the answer (a
    case class's synthesised ``apply`` constructs it); an ``object Foo`` with
    no class and no ``apply`` of its own is asked for an inherited one, and
    is not itself the answer. Which ``Foo``: the one this file's import, its
    package or a wildcard import makes visible (:meth:`_full_name`), else
    every declaration of the name. These read the ``def`` s themselves
    (:class:`_ScalaCallable`, every overload), not the registry's first
    writer, and the class among every symbol of the name: the run's
    one-per-name table holds whichever of a class and its companion was
    written last.

    ELEMENTS, the same walk one level down. A container's element type comes from
    a declaration (``xs: Seq[File]``) or from the element registry the analyzer
    fills beside the return-type one (``def files: Seq[File]``), and is carried
    through the calls that keep it (``xs.filter(..)``, ``.toList``). It types a
    ``for`` generator's binder, the parameter of a one-parameter lambda or
    ``case`` passed to an element-passing call (``map``, ``foreach``, ...), a
    placeholder ``_`` there, and a projection (``opt.get``, ``xs.head``). That is
    where a wrapper is unwrapped -- never for the wrapper itself.

    WHAT THE REGISTRY HOLDS: a type as its DECLARING file names it, qualified
    through that file's imports -- a library type and an imported project type
    alike. The qualified path is KEPT, because it is the only thing that tells
    two same-named project types apart: where many files declare a class
    ``Env``, ``env.tournament.version(id)`` must not bind to
    ``lila.challenge.Env.version``, and the call site checks the bind against
    ``lila.tournament.Env`` (:func:`_import_names_elsewhere`, WI-tipoh). The simple name is
    derived where a member is looked up (:meth:`_member`).

    KNOWN IMPRECISION, shared with every registry in the tree: keys are simple
    owner names, first writer wins, so two same-named types in different
    packages share one entry; a companion object and its class share one
    namespace. Implicit conversions, extension methods and type aliases are not
    resolved.
    """

    def __init__(
        self,
        source: bytes,
        registry: "dict[str, str]",
        elements: "dict[str, str]",
        var_types: "dict[str, str]",
        global_symbols: "dict[str, Symbol]",
        import_aliases: "dict[str, str]",
        file_packages: "dict[str, _ScalaFile] | None",
        project_packages: "frozenset[str]",
        symbols_by_name: "dict[str, list[Symbol]]",
        callables: "dict[str, _ScalaCallable]",
        context: _TypeContext,
        declared_names: "Container[str]",
    ) -> None:
        self._source = source
        self._symbols_by_name = symbols_by_name
        self._callables = callables
        self._context = context
        self._declared_names = declared_names
        self._registry = registry
        self._elements = elements
        self._var_types = var_types
        self._global_symbols = global_symbols
        self._import_aliases = import_aliases
        self._file_packages = file_packages
        self._project_packages = project_packages
        self._scopes: "dict[int, dict[str, list[tree_sitter.Node]]]" = {}
        self._memo: "dict[tuple[int, bool], str | None]" = {}
        self._active: "set[tuple[int, bool]]" = set()

    # -- names ---------------------------------------------------------------

    def receiver_type(self, name: str, at: "tree_sitter.Node") -> "str | None":
        """The type of the value ``name`` denotes at ``at``."""
        if name == "this":
            return self._this_type(at)
        binder = self._lexical(name, at)
        found = self._binder_type(binder) if binder is not None else None
        return found if found is not None else self._var_types.get(name)

    def _binder_type(self, binder: _Binder) -> "str | None":
        if binder.declared is not None:
            return _declared_type_name(binder.declared, self._source)
        if binder.value_def is not None:
            return self._value_def(binder.value_def, element=False)
        if binder.expr is not None:
            return self.expr_type(binder.expr)
        if binder.element_of is not None:
            return self.element_type(binder.element_of)
        return None

    def _binder_element(self, binder: _Binder) -> "str | None":
        if binder.declared is not None:
            return _declared_element(binder.declared, self._source)
        if binder.value_def is not None:
            return self._value_def(binder.value_def, element=True)
        if binder.expr is not None:
            return self.element_type(binder.expr)
        return None  # an element's own element is not tracked

    def _lexical(self, name: str, at: "tree_sitter.Node") -> "_Binder | None":
        hit = self.nearest_binding(name, at, defs=False)
        return hit.value if hit is not None else None

    def nearest_binding(
        self, name: str, at: "tree_sitter.Node", *, defs: bool,
    ) -> "_Binding | None":
        """The nearest declaration of ``name`` around ``at``, walking out:
        a VALUE binder (a lambda, ``case`` or ``for`` binder, a parameter, a
        class parameter, a ``val`` / ``var`` of a block or a template) or,
        with ``defs``, the ``def`` s of that name a block or a template
        declares (a block's anywhere in it: a local ``def`` may be called
        before it). ``None``: nothing in the file binds it here."""
        cur = at.parent
        while cur is not None:
            kind = cur.type
            hit: "_Binder | None" = None
            if kind == "lambda_expression":
                hit = self._lambda_binds(cur, name)
            elif kind == "case_clause":
                hit = self._case_binds(cur, name)
            elif kind == "for_expression":
                hit = self._for_binds(cur, name, at)
            elif kind in ("function_definition", "function_declaration"):
                hit = self._params_bind(cur, "parameters", "parameter", name)
            elif kind == "class_definition":
                hit = self._params_bind(cur, "class_parameters", "class_parameter", name)
            if hit is not None:
                return _Binding(cur, hit, ())
            if kind in _SCALA_BLOCK_SCOPES or kind in _SCALA_TEMPLATE_SCOPES:
                declared = tuple(
                    c for c in cur.children
                    if c.type in _SCALA_DEF_NODES and _def_name(c, self._source) == name
                ) if defs else ()
                if declared:
                    return _Binding(cur, None, declared)
                found = self._scope_value_def(cur, name, at)
                if found is not None:
                    pattern = found.child_by_field_name("pattern")
                    # A destructuring pattern states no per-name type.
                    if pattern is not None and pattern.type == "identifier":
                        return _Binding(cur, _Binder(value_def=found), ())
                    return _Binding(cur, _Binder(), ())
            cur = cur.parent
        return None

    def _lambda_binds(self, lam: "tree_sitter.Node", name: str) -> "_Binder | None":
        # The parameters are what precedes ``=>``; ``x => x`` must not read the
        # BODY ``x`` as a parameter. Only a ONE-parameter lambda takes an element.
        params: "list[tuple[str, tree_sitter.Node | None]]" = []
        for child in lam.children:
            if child.type == "=>":
                break
            if child.type == "identifier":
                params.append((node_text(child, self._source), None))
            elif child.type == "bindings":
                for bound in child.children:
                    ident = find_child_by_type(bound, "identifier")
                    if ident is not None:
                        params.append((node_text(ident, self._source), bound))
        for pname, binding in params:
            if pname != name:
                continue
            if binding is not None and any(c.type in _SCALA_TYPE_NODES for c in binding.children):
                return _Binder(declared=binding)
            if len(params) == 1:
                return _Binder(element_of=_element_passing_receiver(lam, self._source))
            return _Binder()
        return None

    def _case_binds(self, clause: "tree_sitter.Node", name: str) -> "_Binder | None":
        pattern = clause.child_by_field_name("pattern")
        hit = _pattern_binds(pattern, name, self._source) if pattern is not None else None
        if hit is None or hit != _Binder() or pattern is None or pattern.type != "identifier":
            return hit
        # ``xs.foreach { case x => .. }``: a WHOLE-pattern binder in a case block
        # passed to an element-passing call takes the element. A Scala 3
        # ``indented_cases`` / ``match`` is no element-passing call.
        block = clause.parent
        if block is None or block.type != "case_block":
            return hit
        return _Binder(element_of=_element_passing_receiver(block, self._source))

    def _for_binds(
        self, loop: "tree_sitter.Node", name: str, at: "tree_sitter.Node",
    ) -> "_Binder | None":
        # Enumerators bind in order, each visible to the ones after it and to the
        # body. A generator ``y <- ys`` binds an ELEMENT of ``ys``; a value
        # definition ``y = expr`` binds ``expr``'s type.
        hit: "_Binder | None" = None
        enumerators = find_child_by_type(loop, "enumerators")
        for enum in enumerators.children if enumerators is not None else ():
            if enum.type != "enumerator":
                continue
            if enum.start_byte <= at.start_byte < enum.end_byte:
                break
            named = [c for c in enum.children if c.is_named and c.type != "guard"]
            if not named:  # pragma: no cover - an enumerator always binds a pattern
                continue
            found = _pattern_binds(named[0], name, self._source)
            if found is None:
                continue
            hit = found
            if found == _Binder() and named[0].type == "identifier" and len(named) > 1:
                generator = any(c.type == "<-" for c in enum.children)
                hit = (_Binder(element_of=named[-1]) if generator
                       else _Binder(expr=named[-1]))
        return hit

    def _params_bind(
        self, owner: "tree_sitter.Node", list_type: str, param_type: str, name: str,
    ) -> "_Binder | None":
        for plist in owner.children:
            if plist.type != list_type:
                continue
            for param in plist.children:
                if param.type != param_type:
                    continue
                ident = find_child_by_type(param, "identifier")
                if ident is not None and node_text(ident, self._source) == name:
                    return _Binder(declared=param)
        return None

    def _scope_value_def(
        self, scope: "tree_sitter.Node", name: str, at: "tree_sitter.Node",
    ) -> "tree_sitter.Node | None":
        index = self._scopes.get(scope.id)
        if index is None:
            index = {}
            for child in scope.children:
                if child.type not in _SCALA_VALUE_DEFS:
                    continue
                pattern = child.child_by_field_name("pattern")
                for bound in _pattern_names(pattern, self._source) if pattern is not None else ():
                    index.setdefault(bound, []).append(child)
            self._scopes[scope.id] = index
        before_only = scope.type in _SCALA_BLOCK_SCOPES
        chosen: "tree_sitter.Node | None" = None
        for defn in index.get(name, ()):
            if defn.start_byte <= at.start_byte < defn.end_byte:
                continue  # its own initialiser
            if before_only and defn.end_byte > at.start_byte:
                break
            chosen = defn
            if not before_only:
                break
        return chosen

    def _value_def(self, defn: "tree_sitter.Node", *, element: bool) -> "str | None":
        """A ``val`` / ``var``'s type (or element type), memoised, cycle-safe."""
        key = (defn.id, element)
        if key in self._memo:
            return self._memo[key]
        if key in self._active:
            return None  # ``val a = b; val b = a``
        self._active.add(key)
        try:
            inst = find_child_by_type(defn, "instance_expression")
            if element:
                found = _declared_element(inst if inst is not None else defn, self._source)
            else:
                found = _declared_type_name(inst if inst is not None else defn, self._source)
            if found is None and inst is None and defn.child_by_field_name("type") is None:
                value = defn.child_by_field_name("value")
                if value is not None:
                    found = self.element_type(value) if element else self.expr_type(value)
        finally:
            self._active.discard(key)
        self._memo[key] = found
        return found

    def _this_type(self, at: "tree_sitter.Node") -> "str | None":
        owner = _this_owner(at)
        ident = find_child_by_type(owner, "identifier") if owner is not None else None
        return node_text(ident, self._source) if ident is not None else None

    # -- expressions -------------------------------------------------------------

    def expr_type(self, expr: "tree_sitter.Node") -> "str | None":
        """The type of a receiver expression, or ``None`` when it cannot be said."""
        kind = expr.type
        if kind == "identifier":
            return self.receiver_type(node_text(expr, self._source), expr)
        if kind == "wildcard":
            # A placeholder ``_`` used as a receiver is the parameter of the
            # function argument it sits in (``xs.map(_.foo())``).
            arg = self._placeholder_argument(expr)
            receiver = _element_passing_receiver(arg, self._source) if arg is not None else None
            return self.element_type(receiver) if receiver is not None else None
        if kind == "parenthesized_expression":
            inner = next((c for c in expr.children if c.is_named), None)
            return self.expr_type(inner) if inner is not None else None
        if kind == "instance_expression":
            return _declared_type_name(expr, self._source)
        if kind == "generic_function":
            return self._cast_type(expr) or self._summoned_type(expr)
        if kind in ("field_expression", "call_expression"):
            function = expr.child_by_field_name("function")
            if function is not None and function.type == "call_expression":
                return self._curried_type(expr)
            target = self._member_access(expr)
            if target is None:
                return None
            receiver, member = target
            if receiver is None:
                return self._bare_call_type(expr, member, element=False)
            owner = self._owner(receiver)
            if owner is not None and kind == "call_expression":
                overloaded, result = self._overloads_return(owner, member, expr)
                if overloaded:
                    return result
            found = self._member(owner, member, self._registry) if owner is not None else None
            if found is None and member in _SCALA_ELEMENT_PROJECTING:
                found = self.element_type(receiver)
            return found
        return None

    def _curried_type(self, call: "tree_sitter.Node") -> "str | None":
        """``f(a)(b)``: the result of applying every clause the call writes,
        so what the ``def`` that takes them all returns (the method, a
        companion's ``apply``; :meth:`_fitting`, which also picks by the first
        clause's argument count). A ``def`` declaring fewer clauses is applied
        to its result's ``apply`` (``def f(a: Int): B => C``), one declaring
        more is partially applied: neither types anything."""
        clauses, head = 1, call
        while (inner := head.child_by_field_name("function")) is not None \
                and inner.type == "call_expression":
            clauses, head = clauses + 1, inner
        target = self._member_access(head)
        if target is None:
            return None
        receiver, member = target
        count = _scala_argument_count(head, self._source)
        if receiver is not None:
            owner = self._owner(receiver)
            declared = self._declared_through_bases(owner, member) if owner is not None else []
            return self._one_return(self._fitting(declared, clauses, count))
        if self._lexical(member, head) is not None or member in self._var_types:
            return None  # an ``apply`` of a value
        for owner in self._enclosing_owners(head):
            declared = self._declared_through_bases(owner, member)
            if declared:
                return self._one_return(self._fitting(declared, clauses, count))
        top = [(s, c) for s in self._symbols_by_name.get(member, ())
               if s.kind == "function" and (c := self._callables.get(s.id)) is not None]
        if top:
            return self._one_return(self._fitting(top, clauses, count))
        if member[:1].isupper() and member not in _SCALA_IMPLICIT_IMPORT_TYPES:
            applies = self._declared(member, "apply", in_object=True)
            return self._one_return(self._fitting(applies, clauses, count))
        return None

    def element_type(self, expr: "tree_sitter.Node") -> "str | None":
        """The element type of a container expression, or ``None``."""
        kind = expr.type
        if kind == "identifier":
            name = node_text(expr, self._source)
            binder = self._lexical(name, expr) if name != "this" else None
            return self._binder_element(binder) if binder is not None else None
        if kind == "parenthesized_expression":
            inner = next((c for c in expr.children if c.is_named), None)
            return self.element_type(inner) if inner is not None else None
        if kind in ("field_expression", "call_expression"):
            target = self._member_access(expr)
            if target is None:
                return None
            receiver, member = target
            if receiver is None:
                return self._bare_call_type(expr, member, element=True)
            owner = self._owner(receiver)
            found = self._member(owner, member, self._elements) if owner is not None else None
            if found is None and member in _SCALA_ELEMENT_PRESERVING:
                found = self.element_type(receiver)
            return found
        return None

    def _member_access(
        self, expr: "tree_sitter.Node",
    ) -> "tuple[tree_sitter.Node | None, str] | None":
        """``(receiver, member)`` for ``r.m`` / ``r.m(..)``, ``(None, f)`` for a
        bare ``f(..)``, else ``None``. A type argument (``f[T](..)``) is skipped."""
        function: "tree_sitter.Node | None" = expr
        if expr.type == "call_expression":
            function = expr.child_by_field_name("function")
            if function is not None and function.type == "generic_function":
                function = function.child_by_field_name("function")
            if function is not None and function.type == "identifier":
                return None, node_text(function, self._source)
        if function is None or function.type != "field_expression":
            return None
        value = function.child_by_field_name("value")
        field = function.child_by_field_name("field")
        if value is None or field is None:  # pragma: no cover - the grammar sets both
            return None
        return value, node_text(field, self._source)

    def _placeholder_argument(self, wildcard: "tree_sitter.Node") -> "tree_sitter.Node | None":
        """The function argument a placeholder ``_`` receiver expands in.

        Up through the chain it is the receiver of (``_.a().b``) to the first
        node that is an argument; anything else ends the walk.
        """
        cur = wildcard
        while cur.parent is not None:
            parent = cur.parent
            if parent.type in ("arguments", "block"):
                return cur
            receiver_of = (
                parent.child_by_field_name("value") if parent.type == "field_expression"
                else parent.child_by_field_name("function")
                if parent.type in ("call_expression", "generic_function") else None)
            if receiver_of != cur:
                return None
            cur = parent
        return None  # pragma: no cover - a placeholder always sits in an expression

    def _cast_type(self, generic: "tree_sitter.Node") -> "str | None":
        function = generic.child_by_field_name("function")
        targs = generic.child_by_field_name("type_arguments")
        if (
            function is not None and targs is not None
            and function.type == "field_expression"
            and (field := function.child_by_field_name("field")) is not None
            and node_text(field, self._source) == "asInstanceOf"
        ):
            return _declared_type_name(targs, self._source)
        return None

    def _summoned_type(self, generic: "tree_sitter.Node") -> "str | None":
        """``Name[T]`` with no argument list (a summoner, ``Show[Int]``):
        ``Name.apply[T]`` with its implicit arguments, so what the ``apply`` of
        ``object Name`` with no explicit parameter clause returns. Nothing
        when the companion declares no such ``apply``, when its return type is
        not written or not registrable (its own type parameter, ``def
        apply[A](implicit a: A): A``), or when ``Name`` is a value in scope."""
        function = generic.child_by_field_name("function")
        if function is None or function.type != "identifier":
            return None
        name = node_text(function, self._source)
        if (
            name in _SCALA_IMPLICIT_IMPORT_TYPES or name in self._var_types
            or self._lexical(name, generic) is not None
        ):
            return None
        return self._one_return(self._fitting(self._declared(name, "apply", in_object=True), 0, None))

    def _bare_call_type(
        self, call: "tree_sitter.Node", name: str, *, element: bool,
    ) -> "str | None":
        registry = self._elements if element else self._registry
        if self._lexical(name, call) is not None or name in self._var_types:
            return None  # a call of a VALUE (a function, an ``apply``)
        for owner in self._enclosing_owners(call):
            if not element and call.type == "call_expression":
                overloaded, result = self._overloads_return(owner, name, call)
                if overloaded:
                    return result
            found = self._member(owner, name, registry)
            if found is not None:
                return found
        top = registry.get(name)
        if top is not None:
            return top
        # An implicitly-imported name (``Map(..)``, ``List(..)``) is the
        # standard library's, whatever the project calls a type: reading
        # ``Map(pairs*)`` as a project's own ``Map`` binds its ``.get`` calls
        # there -- the collider :data:`_SCALA_IMPLICIT_IMPORT_TYPES`
        # describes, reached another way.
        if name[:1].isupper() and name not in _SCALA_IMPLICIT_IMPORT_TYPES:
            if element:
                return self._member(name, "apply", registry)
            return self._companion_call_type(call, name)
        return None

    def _companion_call_type(self, call: "tree_sitter.Node", name: str) -> "str | None":
        """``Name(..)``: what the companion ``object Name``'s ``apply`` the call
        can be returns (by argument count, of several; two that fit equally
        and return different types say nothing), else the case class ``Name``
        its synthesised ``apply`` constructs. A companion whose ``apply`` s
        take no such call, and is no class's, says nothing; an object that
        declares no ``apply`` of its own is asked for an inherited one
        (:meth:`_member`).

        The class is looked for among every symbol of the name: the run's
        one-per-name table holds whichever of a class and its companion was
        written last, which is the object when it follows the class."""
        applies = self._declared(name, "apply", in_object=True)
        fitting = self._fitting(
            applies + self._case_applies(name) if applies else [], 1,
            _scala_argument_count(call, self._source))
        if fitting and not all(c.synthesised for _, c in fitting):
            return self._one_return(fitting)
        path = self._full_name(name)
        if any(
            s.kind == "class" and (path is None or s.qualified_name == path)
            for s in self._symbols_by_name.get(name, ())
        ) and _is_project_type(
            name, self._global_symbols, self._import_aliases,
            self._file_packages, self._project_packages,
        ):
            return name  # a case class's synthesised ``apply``
        return None if applies else self._member(name, "apply", self._registry)

    def _case_applies(self, name: str) -> "list[tuple[Symbol, _ScalaCallable]]":
        """The synthesised ``apply`` of each ``case class`` ``name`` names
        (:func:`_scala_case_apply`; the one this file places,
        :meth:`_full_name`, when it places one), each as the class symbol
        with the ``apply`` 's first clause as its ``meta["parameters"]``, so
        that it is counted (:func:`_scala_taking`) beside the declared
        ``apply`` s and stands for the class in a tie's ``candidates``."""
        path = self._full_name(name)
        return [
            (dataclasses.replace(s, meta={PARAMETERS_KEY: c.parameters}), c)
            for s in self._symbols_by_name.get(name, ())
            if s.kind == "class" and (path is None or s.qualified_name == path)
            and (c := self._callables.get(s.id)) is not None and c.synthesised
        ]

    def companion_tie(self, call: "tree_sitter.Node", name: str) -> "list[Symbol]":
        """``Name(..)`` that a case class's synthesised ``apply`` and an
        ``apply`` its companion declares can both be (by argument count): all
        of them, the class standing for its own; else empty."""
        applies = self._declared(name, "apply", in_object=True)
        cases = self._case_applies(name) if applies else []
        fitting = self._fitting(applies + cases, 1, _scala_argument_count(call, self._source))
        kinds = {c.synthesised for _, c in fitting}
        return [s for s, _ in fitting] if kinds == {True, False} else []

    def _full_name(self, owner: str) -> "str | None":
        """The full name of the type ``owner`` means in this file: as written
        when dotted, else this file's import of it, else the one declaration
        its package or a wildcard import makes visible
        (:func:`_qualified_in_context`); ``None`` when none of these says."""
        if "." in owner:
            return owner
        imported = self._import_aliases.get(owner)
        if imported is not None:
            return imported
        placed = _qualified_in_context(owner, self._context, self._declared_names)
        return placed if placed != owner else None

    def _declared(
        self, owner: str, member: str, *, in_object: bool = False, placed: bool = True,
    ) -> "list[tuple[Symbol, _ScalaCallable]]":
        """Every ``def`` ``owner.member`` names, each overload with its
        :class:`_ScalaCallable` (only an ``object``'s with ``in_object``).
        Symbols are named by the short owner name, so same-named owners of
        other packages are among them: when this file says which type the
        owner is (:meth:`_full_name`, asked when ``placed``), only that
        type's own are kept (none, when it is a library's)."""
        short = owner.rsplit(".", 1)[-1]
        found = [
            (s, c) for s in self._symbols_by_name.get(f"{short}.{member}", ())
            if (c := self._callables.get(s.id)) is not None and (c.in_object or not in_object)
        ]
        path = self._full_name(owner) if placed else None
        if path is None:
            return found
        return [(s, c) for s, c in found if s.qualified_name == f"{path}.{member}"]

    def _overloads_return(
        self, owner: str, member: str, call: "tree_sitter.Node",
    ) -> "tuple[bool, str | None]":
        """A one-clause call of ``member`` on ``owner`` (``w.f(1)``, or a bare
        ``f(1)`` in ``owner``) where ``owner`` declares more than one ``def``
        of the name (:meth:`_declared_through_bases`): ``(True, type)``, the
        type every overload that can take the call returns
        (:meth:`_fitting`, :meth:`_one_return`), ``None`` when they differ or
        say none. ``(False, None)`` when it declares one or none: the
        registry answers, as for any other call. The registry keeps one entry
        per ``<Owner>.<member>``, the first overload's, which is a pick by
        position among overloads."""
        declared = self._declared_through_bases(owner, member)
        if len(declared) < 2:
            return False, None
        count = _scala_argument_count(call, self._source)
        return True, self._one_return(self._fitting(declared, 1, count))

    @staticmethod
    def _fitting(
        declared: "list[tuple[Symbol, _ScalaCallable]]", clauses: int, argument_count: "int | None",
    ) -> "list[tuple[Symbol, _ScalaCallable]]":
        """Of ``declared``, the ones a call writing ``clauses`` argument
        clauses applies whole (:meth:`_ScalaCallable.takes`) and, when it
        writes any, whose first clause takes its first argument count
        (:func:`_scala_taking`)."""
        taking = [(s, c) for s, c in declared if c.takes(clauses)]
        if not clauses or not taking:
            return taking
        best = {s.id for s in _scala_taking([s for s, _ in taking], argument_count)}
        return [(s, c) for s, c in taking if s.id in best]

    @staticmethod
    def _one_return(fitting: "list[tuple[Symbol, _ScalaCallable]]") -> "str | None":
        """The type every declaration in ``fitting`` returns, or ``None`` when
        they differ (a tie names no one type) or say none."""
        returns = {c.returns for _, c in fitting}
        return returns.pop() if len(returns) == 1 else None

    def _owner(self, value: "tree_sitter.Node") -> "str | None":
        """The type a member access on ``value`` looks in: its value's type, or an
        object / type named bare when no binder in scope takes the name."""
        typed = self.expr_type(value)
        if typed is not None:
            return typed
        if value.type == "identifier":
            name = node_text(value, self._source)
            if (
                name[:1].isupper() and name not in _SCALA_IMPLICIT_IMPORT_TYPES
                and self._lexical(name, value) is None and name not in self._var_types
            ):
                return name
        return None

    def _enclosing_owners(self, at: "tree_sitter.Node") -> "list[str]":
        owners: list[str] = []
        cur = at.parent
        while cur is not None:
            if cur.type in _SCALA_OWNER_DEFS:
                ident = find_child_by_type(cur, "identifier")
                if ident is not None:
                    owners.append(node_text(ident, self._source))
            elif cur.type == "instance_expression" and (body := find_child_by_type(
                cur, "template_body",
            )) is not None:
                # The anonymous class itself: its own members are registered
                # under it (:func:`_scala_member_owner`), then the type it
                # instantiates.
                owners.append(_scala_member_owner(body, self._source) or _SCALA_ANONYMOUS_WORD)
                parent = _declared_type_name(cur, self._source)
                if parent is not None:
                    owners.append(parent)
            cur = cur.parent
        return owners

    def _member(self, owner: str, member: str, registry: "dict[str, str]") -> "str | None":
        """``owner.member``'s registered entry, through ``owner``'s base classes.

        A LIBRARY owner is asked first under its qualified path (WI-jubim): the
        registry carries java.yaml's rows (``library_signatures.ROW_PARENTS``)
        keyed the way java keys them, ``java.lang.Runtime.getRuntime``, so
        ``Runtime.getRuntime().exec(c)`` reaches the ``subprocess`` row. The path
        is the one the module slot gets -- the file's import, an inline path, or
        java.lang's closed list -- and a project type has none, so an analysed
        row is never displaced by a library one.
        """
        library = self._library_owner(owner)
        if library is not None:
            found = registry.get(f"{library}.{member}")
            if found is not None:
                return found
        for cls in self._lineage(owner):
            found = registry.get(f"{cls}.{member}")
            if found is not None:
                return found
        return None

    def _lineage(self, owner: str) -> "Iterator[str]":
        """``owner``'s short name, then its base classes' (``meta["base_classes"]``
        of the run's symbol of each name), breadth first, each once, at most 32."""
        queue = [owner.rsplit(".", 1)[-1]]
        seen: set[str] = set()
        while queue and len(seen) < 32:
            cls = queue.pop(0)
            if cls in seen:
                continue
            seen.add(cls)
            yield cls
            sym = self._global_symbols.get(cls)
            queue.extend((sym.meta or {}).get("base_classes", []) if sym is not None else [])

    def _declared_through_bases(
        self, owner: str, member: str,
    ) -> "list[tuple[Symbol, _ScalaCallable]]":
        """The ``def`` s ``member`` names on ``owner`` (:meth:`_declared`), else
        on the nearest of its base classes that declares it (:meth:`_lineage`).
        A base is named as its declaring file wrote it, which this file's
        imports do not place, so its declarations are not narrowed. An owner
        this file places outside the repository (a library's) has none."""
        path = self._full_name(owner)
        if path is not None and path not in self._declared_names:
            return []
        for depth, cls in enumerate(self._lineage(owner)):
            declared = self._declared(owner if depth == 0 else cls, member, placed=depth == 0)
            if declared:
                return declared
        return []

    def library_member_owner(self, value: "tree_sitter.Node") -> "str | None":
        """The qualified library path a member access on ``value`` is looked up
        under -- the owner :meth:`_member` asks the rows with -- or ``None``."""
        owner = self._owner(value)
        return self._library_owner(owner) if owner is not None else None

    def _library_owner(self, owner: str) -> "str | None":
        """The qualified path a library row would key ``owner`` under, or ``None``."""
        if "." in owner:
            return owner
        return _scala_static_owner(
            owner, self._import_aliases,
            is_project_type=_is_project_type(
                owner, self._global_symbols, self._import_aliases,
                self._file_packages, self._project_packages),
        )


def _pattern_names(pattern: "tree_sitter.Node", source: bytes) -> "list[str]":
    """Every name a value-definition PATTERN binds (``val (a, b) = ..`` binds two)."""
    if pattern.type == "identifier":
        return [node_text(pattern, source)]
    names: list[str] = []
    for child in pattern.children:
        if child.type not in _SCALA_TYPE_NODES:
            names.extend(_pattern_names(child, source))
    return names


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    local_symbols: dict[str, Symbol],
    global_symbols: dict[str, Symbol],
    run_id: str,
    resolver: "NameResolver",
    import_aliases: dict[str, str],
    file_symbols: "list[Symbol] | None" = None,
    file_packages: "dict[str, _ScalaFile] | None" = None,
    project_packages: "frozenset[str]" = frozenset(),
    method_return_type_registry: "dict[str, str] | None" = None,
    element_registry: "dict[str, str] | None" = None,
    symbols_by_name: "dict[str, list[Symbol]] | None" = None,
    import_scopes: "dict[str, ImportScope] | None" = None,
    declared_names: "Container[str]" = frozenset(),
    callables: "dict[str, _ScalaCallable] | None" = None,
) -> list[Edge]:
    """Extract call and import edges from a file.

    Types a method call's receiver to disambiguate ``x.bar()``: from declared
    types (parameters, annotations, ``new``) and, through
    ``method_return_type_registry``, from inferred ones -- a call result, a
    chained receiver, a parameterless member, ``this`` (WI-gokop,
    :class:`_ScalaReceiverTyper`).

    ``file_packages`` maps each analysed file to its package and the types it
    declares (:class:`_ScalaFile`). It lets :func:`_is_project_type` check
    the project type ``global_symbols`` holds for a name against the file's
    explicit import, which outranks a same-named project symbol in another
    package (WI-tipoh).
    ``project_packages`` (:func:`_package_readings`) says whether an import names
    a project path at all.
    """
    _caller_path = str(file_path)
    # Every declaration of this file, by position (INV-midag): ``local_symbols``
    # keeps ONE symbol per name.
    decl_symbols = (
        file_symbols if file_symbols is not None
        else list({s.id: s for s in local_symbols.values()}.values()))
    decl_index = symbols_at(decl_symbols)
    #: This file's declarations by name (``Owner.member``, a top-level ``f``).
    decl_by_name: dict[str, Symbol] = {s.name: s for s in decl_symbols}
    edges: list[Edge] = []
    file_id = make_file_id("scala", str(file_path))
    file_anchor = file_anchor_symbol("scala", str(file_path), PASS_ID, run_id)
    # Filled by declarations as the walk reaches them. A local or a parameter
    # closes with the function that declares it (``ScopedVarTypes``,
    # INV-zabud); a class parameter and a ``val`` of a template are bound for
    # the file.
    var_types = ScopedVarTypes()
    _scoped_imports = _block_scoped_imports(tree.root_node, source)
    # This pass's own copy of the import table, whose CONTENTS each call swaps
    # to the imports in force where the call is (``_imports_in_force``); the
    # name is never rebound, so every helper below reads the current view.
    _file_aliases = dict(import_aliases)
    import_aliases = dict(import_aliases)
    typer = _ScalaReceiverTyper(
        source, method_return_type_registry or {}, element_registry or {}, var_types,
        global_symbols, import_aliases, file_packages, project_packages,
        symbols_by_name or {}, callables or {},
        _scala_type_context(tree.root_node, source), declared_names,
    )

    # ADR-0064: the file's import table, for the shared call resolution.
    if import_scopes is not None:
        import_scopes[_caller_path] = _scala_import_scope(
            tree.root_node, source, declared_names,
            lambda name, at: typer._lexical(name, at) is not None,
        )

    def _applies(name: str, at: "tree_sitter.Node") -> bool:
        """Whether the file's import of ``name`` is in force at ``at``: always
        for a top-level import; for a block-scoped one, only inside its block
        and after it."""
        spans = _scoped_imports.get(name)
        return spans is None or any(lo <= at.start_byte < hi for lo, hi, _ in spans)

    def _bare_system_at(at: "tree_sitter.Node", *, is_local: bool) -> bool:
        """Whether a bare ``System`` at ``at`` is java.lang's (WI-rabum)."""
        return bare_system_is_java_lang(
            import_aliases,
            is_project_type=_is_project_type(
                "System", global_symbols,
                import_aliases if _applies("System", at) else None,
                file_packages, project_packages),
            is_local=is_local,
        )

    def _bare_console_at(at: "tree_sitter.Node", *, is_local: bool) -> bool:
        """Whether a bare ``Console`` at ``at`` is ``scala.Console`` (WI-tunul)."""
        return not is_local and _scala_static_owner(
            "Console", import_aliases,
            is_project_type=_is_project_type(
                "Console", global_symbols,
                import_aliases if _applies("Console", at) else None,
                file_packages, project_packages),
        ) == "scala.Console"

    def _std_output_at(receiver: str, at: "tree_sitter.Node") -> bool:
        """Whether a call's receiver is the process's stdout / stderr: java's
        ``System.out`` / ``.err`` (WI-rabum) or ``Console.out`` / ``.err``."""
        spelled = "".join(receiver.split())
        head, _, stream = spelled.rpartition(".")
        if stream in _SCALA_CONSOLE_STREAMS and head in ("Console", "scala.Console"):
            return head == "scala.Console" or _bare_console_at(
                at, is_local="Console" in var_types)
        return is_std_output_receiver(
            receiver, bare_system_is_java_lang=_bare_system_at(
                at, is_local="System" in var_types))

    def _anchor(at: "tree_sitter.Node") -> "tuple[Symbol, Optional[str]]":
        """The symbol code at ``at`` belongs to, and the type it is in.

        INV-bamij: code in no function is anchored on the class / object /
        trait / enum whose body holds it, else on the file. The type is the
        owner a bare (implicit-``this``) name is looked up on: for code in a
        method, the method's owner (``Owner.member``); for code anchored on a
        type (a ``val`` initialiser, an ``object X extends App`` statement),
        that type itself, whose name has no member part to drop; ``None`` for
        a top-level def or the file.
        """
        enclosing_function = _get_enclosing_function(at, source, decl_index)
        type_anchor = (
            None if enclosing_function is not None
            else enclosing_declared_symbol(at, decl_index, _TYPE_BODY_NODES)
        )
        anchored = enclosing_function or type_anchor or file_anchor
        if type_anchor is not None:
            return anchored, type_anchor.name.split(".")[-1]
        if enclosing_function is not None:
            # The nearest NAMED type around the method's declaration, not the
            # owner its name is dotted under: a method of an anonymous class
            # (``Dec.emap.new Dec.decode``, :func:`_scala_member_owner`) has no
            # type of its own a name can find, and a bare name in it is still
            # the named type's member (``sum(as)`` in ``new Group[A] { .. }``
            # of ``trait AdditiveGroup``), as it was when the method was named
            # under that type.
            declaration: "tree_sitter.Node | None" = at.parent
            while declaration is not None and (
                    symbol_declared_by(declaration, decl_index) is not enclosing_function):
                declaration = declaration.parent
            if declaration is None:  # pragma: no cover - the walk that found the function passed it
                return anchored, None
            return anchored, _get_enclosing_type(declaration, source)
        return anchored, None

    def _named_value(arg: "tree_sitter.Node", owner: "str | None") -> "Symbol | None":
        """The project function, method or field an argument NAMES, if any.

        ``f(handler)``, ``f(Obj.handler)``, ``f(this.handler)``, ``f(x = handler)``:
        a name passed as a value -- a function or method (by automatic
        eta-expansion, or a parameterless one by its value), or a field. A bare name is the enclosing
        type's member, else the one top-level function of that name in the
        project; a name a parameter, lambda, pattern or local ``val`` binds is
        that local value and names nothing here. ``Obj.member`` must name
        exactly one project symbol.
        """
        if arg.type == "assignment_expression":
            named = arg.named_children
            if len(named) != 2:
                return None  # pragma: no cover - the grammar gives name = value
            arg = named[1]
        target: "Symbol | None" = None
        if arg.type == "identifier":
            name = node_text(arg, source)
            binder = typer._lexical(name, arg)
            if binder is not None and not (
                binder.value_def is not None and binder.value_def.parent is not None
                and binder.value_def.parent.type in _SCALA_TEMPLATE_SCOPES
            ):
                return None  # a local value of that name
            if owner is not None:
                target = decl_by_name.get(f"{owner}.{name}")
            if target is None:
                tops = [
                    s for s in (symbols_by_name or {}).get(name, ())
                    if s.kind == "function"
                ]
                target = tops[0] if len(tops) == 1 else None
        elif arg.type == "field_expression":
            value = arg.child_by_field_name("value")
            field = arg.child_by_field_name("field")
            if value is None or field is None or value.type != "identifier":
                return None
            qualifier = node_text(value, source)
            member = node_text(field, source)
            if qualifier == "this":
                target = decl_by_name.get(f"{owner}.{member}") if owner else None
            elif typer._lexical(qualifier, arg) is None and qualifier not in var_types:
                found = (symbols_by_name or {}).get(f"{qualifier}.{member}", ())
                target = found[0] if len(found) == 1 else None
        if target is None or target.kind not in ("function", "method", "field"):
            return None
        return target

    def _resolved(caller: Symbol, target: Symbol, at: "tree_sitter.Node", scoped: str) -> Edge:
        """A call this analyzer binds itself, on Scala's scoping by position."""
        return Edge.create(
            src=caller.id,
            dst=target.id,
            edge_type="calls",
            line=at.start_point[0] + 1,
            evidence_type="ast_call",
            origin=PASS_ID,
            origin_run_id=run_id,
            meta={"call_construct": "function"},
            resolved_by=scoped,
        )

    def _members_meant(
        declared: "list[Symbol]", caller: Symbol, argument_count: "int | None",
    ) -> "list[Symbol]":
        """Which of the ``def`` s of one name that one scope declares a call
        means, by position: the ones that can take the argument count
        (:func:`_scala_taking`), the caller itself left out when another
        remains (none taking it: all of them). One is the callee.
        Several, with the count known, are a TIE (ADR-0064 ruling 4): Scala
        chooses among overloads by their first clause's parameter types,
        which this analyzer does not judge, so the call is handed over
        (:func:`_tie_stub`). With no count (a sequence passed whole,
        ``f(xs: _*)``), every one can take the call: several are a tie too."""
        taking = _scala_taking(declared, argument_count) or declared
        fitting = [s for s in taking if s.id != caller.id] or taking
        return sorted(fitting, key=_declared_at)

    def _member_named(
        defs: "Iterable[tree_sitter.Node]", caller: Symbol, argument_count: "int | None",
    ) -> "list[Symbol]":
        """The ``def`` s a name means among the ``def`` s of that name one
        scope declares (:func:`_members_meant`). A ``val`` is never a call's
        target (WI-jusus): ``defs`` holds ``def`` s only."""
        declared = [s for d in defs if (s := symbol_declared_by(d, decl_index)) is not None]
        if not declared:
            return []  # pragma: no cover - every ``def`` with a name has a symbol
        return _members_meant(declared, caller, argument_count)

    def _own_member(
        owner: "tree_sitter.Node", name: str, caller: Symbol, argument_count: "int | None",
    ) -> "list[Symbol]":
        """``this.name(..)``: the members ``name`` the type ``owner`` itself
        declares in its body that the call means, found by position
        (:func:`_member_named`); empty when it declares none."""
        body = next((c for c in owner.children if c.type in _SCALA_TEMPLATE_SCOPES), None)
        defs = [c for c in body.children
                if c.type in _SCALA_DEF_NODES and _def_name(c, source) == name] if body else []
        return _member_named(defs, caller, argument_count) if defs else []

    def _tie_stub(
        call: "tree_sitter.Node", callee_name: str, caller: Symbol,
        argument_count: "int | None", tied: "list[Symbol]",
        owner: "tree_sitter.Node | None", call_construct: "str | None" = None,
    ) -> None:
        """A call left among the overloads ``tied`` (:func:`_members_meant`):
        unresolved, with them as its ``candidates``, and with the type that
        declares them (``owner``; ``None`` at a file's top or in a block) as
        ``enclosing_class``, its id stamped, so that the shared pass looks
        among the same overloads, judges them, and binds one or keeps the
        tie."""
        name_node = find_child_by_type(owner, "identifier") if owner is not None else None
        owner_name = node_text(name_node, source) if name_node is not None else None
        edges.append(_class_id_stamped(make_unresolved_edge(
            "scala", caller.id, callee_name, call.start_point[0] + 1, PASS_ID, run_id,
            enclosing_class=owner_name, call_construct=call_construct,
            argument_count=argument_count, candidates=[s.id for s in tied],
        ), owner, owner_name))

    def _class_id_stamped(stub: Edge, owner: "tree_sitter.Node | None", name: "str | None") -> Edge:
        """``stub`` with the id of the type it is written in (``enclosing_class_id``),
        found by position, when that type is the ``enclosing_class`` named on
        it: a class and its companion object share a name AND a qualified
        name, and only the position says which one's body holds the call."""
        declared = symbol_declared_by(owner, decl_index) if owner is not None else None
        if declared is not None and declared.name.split(".")[-1] == name and stub.meta is not None:
            stub.meta["enclosing_class_id"] = declared.id  # java.py stamps it so too
        return stub

    def _same_file_object(name: str, at: "tree_sitter.Node") -> "tree_sitter.Node | None":
        """The ``object name`` a one-name path written at ``at`` means, when
        this file declares it in a scope around ``at`` (by position)."""
        cur = at.parent
        while cur is not None:
            if cur.type in _SCALA_BLOCK_SCOPES or cur.type in _SCALA_TEMPLATE_SCOPES:
                for child in cur.children:
                    if child.type == "object_definition" and (
                        (ident := find_child_by_type(child, "identifier")) is not None
                        and node_text(ident, source) == name
                    ):
                        return child
            cur = cur.parent
        return None

    def _imported_member(
        call: "tree_sitter.Node", callee_name: str, caller: Symbol,
        argument_count: "int | None",
    ) -> "tuple[list[Symbol], tree_sitter.Node, tree_sitter.Node] | None":
        """``f(..)`` where an import in a scope around the call, written
        before it, brings ``f`` from an object THIS file declares around it
        (``import Companion._`` in a class's body; ``import Obj.{f => g}``):
        the object's members the call means, found by position
        (:func:`_own_member`), the scope the import is in, and the object.
        Only a one-name path, so that the object is read off the file and
        not looked up."""
        cur = call.parent
        while cur is not None:
            if cur.type in _SCALA_BLOCK_SCOPES or cur.type in _SCALA_TEMPLATE_SCOPES:
                for imp in cur.children:
                    if imp.type != "import_declaration" or imp.end_byte > call.start_byte:
                        continue
                    path = [c for c in imp.children if c.type == "identifier"]
                    original = _imported_original(imp, callee_name, source)
                    if len(path) != 1 or original is None:
                        continue
                    owner = _same_file_object(node_text(path[0], source), imp)
                    if owner is None:
                        continue
                    members = _own_member(owner, original, caller, argument_count)
                    if members:
                        return members, cur, owner
            cur = cur.parent
        return None

    def _bare_call(
        call: "tree_sitter.Node", callee_name: str, caller: Symbol,
        enclosing_type: "str | None", argument_count: "int | None",
    ) -> None:
        """``f(..)``: the declaration Scala's scoping gives the name around
        the call, by position (a local ``def``, a member of the type the call
        is in or of one around it, a ``def`` at the top of the file), else a
        stub the linkers resolve through the enclosing type's ancestors and
        the file's table. A name a parameter or a local value binds is a call
        of that value: no declaration, and no stub (no stub fact says "the
        callee is a local value")."""
        binding = typer.nearest_binding(callee_name, call, defs=True)
        if callee_name == "this":
            # ``this(..)`` in a secondary constructor calls another
            # constructor of its class: another ``def this`` the count fits,
            # else the primary one, which has no symbol.
            others = [s for d in (binding.defs if binding is not None else ())
                      if (s := symbol_declared_by(d, decl_index)) is not None and s != caller]
            fitting = _scala_taking(others, argument_count)
            meant = _members_meant(fitting, caller, argument_count) if fitting else []
            if len(meant) == 1:
                edges.append(_resolved(caller, meant[0], call, resolved_by.OWN_TYPE))
            elif meant:
                _tie_stub(call, callee_name, caller, argument_count, meant, None)
            return
        imported = _imported_member(call, callee_name, caller, argument_count)
        if binding is not None and imported is not None and _encloses(binding.scope, imported[1]):
            binding = None  # the import is in a nearer scope than the declaration
        if binding is not None and not binding.defs and binding.scope.type not in (
            _SCALA_TEMPLATE_SCOPES
        ):
            return  # a local value: no declaration, and no stub
        if binding is not None and binding.defs:
            meant = _member_named(binding.defs, caller, argument_count)
            if not meant:
                return  # pragma: no cover - see _member_named
            declarer = binding.scope.parent
            if len(meant) > 1:
                _tie_stub(call, callee_name, caller, argument_count, meant,
                          declarer if declarer is not None
                          and declarer.type in _SCALA_OWNER_DEFS else None)
                return
            owner = _this_owner(call)
            own_body = owner is not None and declarer == owner
            edges.append(_resolved(
                caller, meant[0], call,
                resolved_by.OWN_TYPE if own_body else resolved_by.LEXICAL_SCOPE))
            return
        if imported is not None:
            if len(imported[0]) > 1:
                _tie_stub(call, callee_name, caller, argument_count, imported[0], imported[2])
            else:
                edges.append(_resolved(caller, imported[0][0], call, resolved_by.IMPORT))
            return
        # The module slot: the file's import of the name, where it is in force
        # (an import in another block does not name this call's module).
        path_hint = import_aliases.get(callee_name) if _applies(callee_name, call) else None
        # ``Name(..)`` a case class's synthesised ``apply`` and a declared
        # one can both be: a tie (ADR-0064 ruling 4), its candidates them.
        tied = typer.companion_tie(call, callee_name) if callee_name[:1].isupper() else []
        edges.append(_class_id_stamped(make_unresolved_edge(
            "scala", caller.id, callee_name, call.start_point[0] + 1, PASS_ID, run_id,
            module_hint=path_hint or "external",
            dst_ref=(
                ExternalRef(lang="scala", module_path=path_hint, name=callee_name)
                if path_hint else None
            ),
            enclosing_class=enclosing_type,
            argument_count=argument_count,
            candidates=[s.id for s in tied] or None,
        ), _this_owner(call), enclosing_type))

    def _receiver_call(
        call: "tree_sitter.Node", value: "tree_sitter.Node", callee_name: str,
        caller: Symbol, argument_count: "int | None",
    ) -> None:
        """``recv.m(..)`` (or the infix ``recv m arg``): bound here only when
        the receiver is ``this`` and its type declares ``m`` (position);
        otherwise reported with the facts the site has. ``super.m()``:
        ``enclosing_class`` and ``super_receiver``; ``this.m()``:
        ``enclosing_class``; a receiver whose type the file establishes:
        ``receiver_type_hint``, the type as the file names it; an untyped
        capitalised receiver (``Factory.make()``, ``a.b.Util.f()``):
        ``qualifier``, the owner as written."""
        line = call.start_point[0] + 1
        receiver_name: "str | None" = None
        inline_path: "str | None" = None
        receiver_type: "str | None" = None
        stdio_receiver = False
        if value.type == "identifier":
            receiver_name = node_text(value, source)
            if receiver_name in ("this", "super"):
                owner = _this_owner(call)
                if receiver_name == "this" and owner is not None:
                    members = _own_member(owner, callee_name, caller, argument_count)
                    if len(members) == 1:
                        edges.append(_resolved(caller, members[0], call, resolved_by.OWN_TYPE))
                        return
                    if members:
                        _tie_stub(call, callee_name, caller, argument_count, members, owner,
                                  call_construct="method")
                        return
                name_node = find_child_by_type(owner, "identifier") if owner is not None else None
                owner_name = node_text(name_node, source) if name_node is not None else None
                edges.append(_class_id_stamped(make_unresolved_edge(
                    "scala", caller.id, callee_name, line, PASS_ID, run_id,
                    enclosing_class=owner_name, super_receiver=receiver_name == "super",
                    call_construct="method", argument_count=argument_count,
                ), owner, owner_name))
                return
            receiver_type = typer.receiver_type(receiver_name, call)
        elif _std_output_at(node_text(value, source), call):
            receiver_type = PRINT_STREAM_TYPE
            stdio_receiver = True
        else:
            inline_path = _inline_path(value, source)
            # WI-gokop: a call result, a member, a cast.
            receiver_type = typer.expr_type(value)
        qualifier: "str | None" = None
        written = receiver_name or inline_path
        if receiver_type is None and written:
            head = written.split(".", 1)[0]
            if (
                written.rsplit(".", 1)[-1][:1].isupper() and head not in var_types
                and typer._lexical(head, call) is None
            ):
                qualifier = written
        # The module slot carries only a path THE FILE ITSELF DECLARES
        # (WI-sigog, INV-linub L3): the receiver type's import or inline path
        # (java's ``_qualify_receiver_type``), else the owner of a static call
        # (WI-kilap: the file's import, java.lang's closed list, ``scala._``'s
        # objects; INV-dibij), else a fully qualified inline path (INV-vokut).
        # ``call_construct="method"`` is what both taint gates read: an untyped
        # method call matches no catalogued entry and registers no barrier.
        typed_module = (
            _qualify_scala_receiver(receiver_type, import_aliases)
            if receiver_type else None
        )
        owner_name = receiver_type or receiver_name or ""
        if typed_module is None and "." not in owner_name:
            typed_module = _scala_static_owner(
                owner_name, import_aliases,
                is_project_type=_is_project_type(
                    owner_name, global_symbols,
                    import_aliases if _applies(owner_name, call) else None,
                    file_packages, project_packages),
            )
        if typed_module is None and inline_path is not None:
            typed_module = _inline_qualified_owner(
                inline_path, callee_name,
                bound=set(var_types) | set(import_aliases),
            )
        stub = make_unresolved_edge(
            "scala", caller.id, callee_name, line, PASS_ID, run_id,
            module_hint=typed_module or "external",
            receiver_type_hint=receiver_type, qualifier=qualifier,
            call_construct="method", argument_count=argument_count,
        )
        if stdio_receiver:
            stub.meta = {**(stub.meta or {}), "io_target_kind": STD_STREAM_TARGET_KIND}
        edges.append(stub)

    _in_force_key: "tuple[tuple[int, int], ...] | None" = None
    for node in iter_tree(tree.root_node):
        var_types.close_scopes_before(node)
        if _scoped_imports:
            key = tuple(
                (lo, hi) for spans in _scoped_imports.values()
                for lo, hi, _ in spans if lo <= node.start_byte < hi
            )
            if key != _in_force_key:
                _in_force_key = key
                import_aliases.clear()
                import_aliases.update(_imports_in_force(_file_aliases, _scoped_imports, node))
        if node.type == "import_declaration":
            identifiers = [child for child in node.children if child.type == "identifier"]
            if identifiers:
                import_path = ".".join(node_text(id_node, source) for id_node in identifiers)
                edges.append(Edge.create(
                    src=file_id,
                    dst=f"scala:{import_path}:0-0:package:package",
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    evidence_type="import_statement",
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # Track param types from function definitions
        elif node.type in ("function_definition", "function_declaration"):
            var_types.open_scope(node)
            param_types = _extract_param_types_scala(node, source)
            for pname, ptype in param_types.items():
                var_types[pname] = ptype

        # Track val receiver types: `val repo = new UserRepository()`
        # (constructor) and `val repo: UserRepository = f()` (annotation).
        # Threading the annotation-typed val lets a call on a receiver typed
        # only by annotation be reported with its type
        # (``receiver_type_hint``), which the linkers resolve, rather than
        # untyped (INV-fahub, WI-bihit).
        elif node.type == "val_definition":
            var_node = find_child_by_type(node, "identifier")
            if var_node:
                inst_node = find_child_by_type(node, "instance_expression")
                # BOTH paths go through ``_declared_type_name``, so a qualified
                # or generic type is read in both: a bare-``type_identifier``
                # lookup would lose ``new java.io.File("p")`` exactly as it
                # loses ``val b: java.io.File`` (WI-pokam).
                type_name = _declared_type_name(
                    inst_node if inst_node is not None else node, source,
                )
                if type_name is not None:
                    var_types[node_text(var_node, source)] = type_name

        # Track class-constructor parameter types: `class C(val svc: Service)`.
        # A constructor-param receiver (`svc.process()`) is typed, so its
        # call is reported with that type (INV-fahub, WI-bihit). The
        # `class_parameter` node is visited before the class body's calls
        # (pre-order DFS), so var_types is populated in time.
        elif node.type == "class_parameter":
            pname_node = find_child_by_type(node, "identifier")
            ptype_name = _declared_type_name(node, source)
            if pname_node is not None and ptype_name is not None:
                var_types.bind_outer(node_text(pname_node, source), ptype_name)

        elif node.type == "call_expression":
            # INV-bamij: a call in no function is anchored on the template that
            # holds it (an ``object``'s ``val`` initialiser), else the file.
            # ADR-0064: bound here only on Scala's scoping by position
            # (``_bare_call``, ``this.m()``); every other call is reported.
            anchored, enclosing_type = _anchor(node)
            function = node.child_by_field_name("function")
            if function is not None and function.type == "generic_function":
                function = function.child_by_field_name("function")  # ``f[T](x)``
            argument_count = _scala_argument_count(node, source)
            if function is not None and function.type == "identifier":
                _bare_call(node, node_text(function, source), anchored, enclosing_type,
                           argument_count)
            elif function is not None and function.type == "field_expression":
                value = function.child_by_field_name("value")
                field = function.child_by_field_name("field")
                if value is not None and field is not None:
                    _receiver_call(node, value, node_text(field, source), anchored,
                                   argument_count)

        # ``xs map f``: a call of ``map`` on ``xs`` with one argument (a tuple
        # on the right is several). An operator (``a + b``) is not read.
        elif node.type == "infix_expression":
            operator = node.child_by_field_name("operator")
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if operator is not None and operator.type == "identifier" and left is not None:
                _receiver_call(
                    node, left, node_text(operator, source), _anchor(node)[0],
                    len(right.named_children)
                    if right is not None and right.type == "tuple_expression" else 1,
                )

        # ``new Foo(x)``: a construction of the type as written, which the
        # shared pass binds through the file's table (ADR-0064).
        elif node.type == "instance_expression":
            created = _scala_created_type(node, source)
            if created is not None:
                arguments = node.child_by_field_name("arguments")
                edges.append(make_unresolved_edge(
                    "scala", _anchor(node)[0].id, created, node.start_point[0] + 1,
                    PASS_ID, run_id, instantiates=True,
                    argument_count=(
                        _arguments_count(arguments, source) if arguments is not None else 0
                    ),
                ))

        # WI-bojud-sator: a parameterless call written without parentheses
        # (``Runtime.getRuntime.availableProcessors``, ``System.currentTimeMillis``)
        # parses as a member access, not a call_expression, so it needs this arm.
        # Only an access the library is KNOWN to declare as a method counts: the
        # same node is a field read (``System.out``) or a ``val`` everywhere else.
        elif node.type == "field_expression" and _is_parameterless_call_site(node):
            value = node.child_by_field_name("value")
            field = node.child_by_field_name("field")
            accessed = node_text(field, source) if field is not None else ""
            owner = typer.library_member_owner(value) if value is not None else None
            if owner is None and value is not None and (path := _inline_path(value, source)):
                owner = _inline_qualified_owner(
                    path, accessed, bound=set(var_types) | set(import_aliases))
            if owner is not None and is_known_library_method("scala", f"{owner}.{accessed}"):
                edges.append(make_unresolved_edge(
                    "scala",
                    (
                        _get_enclosing_function(node, source, decl_index)
                        or enclosing_declared_symbol(node, decl_index, _TYPE_BODY_NODES)
                        or file_anchor
                    ).id,
                    accessed, node.start_point[0] + 1, PASS_ID, run_id,
                    module_hint=owner, call_construct="method",
                ))

        # A name passed as a value (``handleWith(createItem)``,
        # ``handleExceptions(handler)``, ``mapping(..)(Data.fromForm)``): a
        # reference from the code holding the call to what it names
        # (:func:`_named_value`). A function or method is ``eta_expansion``
        # whatever its parameters (ADR-0058: arity is not parsed out of the
        # rendered signature); a field is a value read.
        elif node.type == "arguments":
            holder, owner = _anchor(node)
            for arg in node.named_children:
                target = _named_value(arg, owner)
                if target is None or target.id == holder.id:
                    continue
                edges.append(Edge.create(
                    src=holder.id,
                    dst=target.id,
                    edge_type="references",
                    line=arg.start_point[0] + 1,
                    evidence_type=(
                        "ast_name_read" if target.kind == "field" else "eta_expansion"
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        # Scala eta-expansion: ``transform _`` produces a postfix_expression
        # whose second child is identifier("_").  This is a first-class
        # reference to the function, not a call.
        elif node.type == "postfix_expression":
            children = node.named_children
            if (
                len(children) == 2
                and children[1].type == "identifier"
                and node_text(children[1], source) == "_"
                and children[0].type == "identifier"
            ):
                ref_name = node_text(children[0], source)
                # Anchored as calls are: a ``val`` initialiser's ``f _`` is the
                # class's or object's reference.
                current_function, _owner = _anchor(node)
                if current_function is not None:
                    target = local_symbols.get(ref_name)
                    if target is None:  # pragma: no cover — cross-file
                        lookup = resolver.lookup(ref_name, caller_path=_caller_path)
                        if lookup.found and lookup.symbol is not None:
                            target = lookup.symbol
                    if (
                        target is not None
                        and target.kind in ("function", "method")
                        and target.id != current_function.id
                    ):
                        edges.append(Edge.create(
                            src=current_function.id,
                            dst=target.id,
                            edge_type="references",
                            line=node.start_point[0] + 1,
                            evidence_type="eta_expansion",
                            origin=PASS_ID,
                            origin_run_id=run_id,
                        ))

    # WI-rabum: ``System.out`` / ``.err`` / ``.in`` READ as values, through the
    # shared emitter java uses (WI-lozug). java.yaml's ``java.lang.System``
    # attribute rows (logging; ipc_recv) reach scala through _CATALOG_PARENTS
    # and need an edge to match. ``attribute_names`` keeps a parameterless CALL
    # (``System.currentTimeMillis``) from being recorded as a field read.
    emit_module_attribute_refs(
        tree.root_node, source,
        {
            **java_lang_system_aliases(
                bare_system_is_java_lang=_bare_system_at(tree.root_node, is_local=False)),
            # WI-tunul: scala.Console's ``out`` / ``err`` / ``in`` are rowed too.
            "scala.Console": "scala.Console",
            **({"Console": "scala.Console"}
               if _bare_console_at(tree.root_node, is_local=False) else {}),
        },
        file_anchor, "scala", edges,
        node_kinds=("field_expression",),
        object_field_names=("value",),
        property_field_names=("field",),
        pass_id=PASS_ID,
        run_id=run_id,
        call_node_kinds=("call_expression",),
        call_function_field_names=("function",),
        carrier_call_kinds=("call_expression", "instance_expression"),
        attribute_names=JAVA_LANG_SYSTEM_FIELDS,
        enclosing_symbols=decl_symbols,
    )
    return edges


class _ScalaPass1State(NamedTuple):
    """What Pass 1 of a run of files adds to the run (forked workers): each
    file's package, the element types (first writer kept), the callables by
    symbol id, and the declaring file's type context of each registry entry
    (first writer kept)."""

    file_packages: "dict[str, _ScalaFile]"
    element_types: dict[str, str]
    callables: "dict[str, _ScalaCallable]"
    type_contexts: "dict[tuple[str, str], _TypeContext]"


class ScalaAnalyzer(TreeSitterAnalyzer):
    """Scala language analyzer using tree-sitter-scala."""

    lang = "scala"
    file_patterns: ClassVar[list[str]] = ["*.scala"]
    grammar_module = "tree_sitter_scala"
    #: Pass 1 only adds to the tables of :class:`_ScalaPass1State`; Pass 2
    #: of a file reads the run's tables and leaves its import table as its
    #: effect, so both passes may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads what :meth:`pass2_facts` returns; it may run in forked
    #: workers.
    declares_pass2_facts: ClassVar[bool] = True
    #: Each analysed file's package, for this run only (WI-tipoh). Reset by
    #: :meth:`analyze`; ``None`` outside a run.
    _file_packages: "Optional[dict[str, _ScalaFile]]" = None
    #: :func:`_package_readings` of ``_file_packages``, built on the first file of
    #: Pass 2, when every package is known.
    _project_packages: "Optional[frozenset[str]]" = None
    #: Every symbol of this run by name, same-named ones in other packages kept
    #: side by side (WI-kipol). Reset by :meth:`analyze`.
    _symbols_by_name: "Optional[dict[str, list[Symbol]]]" = None
    #: ``<Owner>.<member>`` -> the element type of the container it returns, for
    #: this run only (WI-gokop). Reset by :meth:`analyze`.
    _element_types: "Optional[dict[str, str]]" = None
    #: Each ``def``'s symbol id -> its :class:`_ScalaCallable`, for this run
    #: only. Reset by :meth:`analyze`.
    _callables: "Optional[dict[str, _ScalaCallable]]" = None
    #: Every name the run's declarations make: each prefix of each qualified
    #: name (``a``, ``a.b``, ``a.b.C``, ``a.b.C.m``), which places a relative
    #: import (:func:`_scala_import_scope`). Reset by :meth:`analyze`.
    _declared_names: "Optional[set[str]]" = None
    #: Each file's import table (ADR-0064), for the run's result.
    _import_scopes: "Optional[dict[str, ImportScope]]" = None
    #: The declaring file's :class:`_TypeContext` of each registry entry,
    #: (``"returns"`` / ``"elements"``, key), until :meth:`_qualify_registries`.
    _type_contexts: "Optional[dict[tuple[str, str], _TypeContext]]" = None

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract functions, classes, objects, traits from a Scala file."""
        known_elements = len(self._element_types or {})
        known_callables = len(self._callables or {})
        analysis = _extract_symbols_from_file(
            tree, source, rel_path, run.execution_id, element_types=self._element_types,
            callables=self._callables)
        if self._type_contexts is not None:
            context = _scala_type_context(tree.root_node, source)
            for key in analysis.method_return_types:
                self._type_contexts.setdefault(("returns", key), context)
            for key in list(self._element_types or {})[known_elements:]:
                self._type_contexts.setdefault(("elements", key), context)
            for key in list(self._callables or {})[known_callables:]:
                self._type_contexts.setdefault(("callables", key), context)
        if self._file_packages is not None:
            self._file_packages[rel_path] = _ScalaFile(
                _scala_file_package(tree.root_node, source),
                frozenset(s.name.split(".")[-1] for s in analysis.symbols
                          if s.kind in ("class", "object", "trait")),
            )
        return analysis

    def get_import_aliases(
        self, tree: "tree_sitter.Tree", source: bytes,
    ) -> dict[str, str]:
        """Extract Scala import hints for disambiguation."""
        return _extract_import_hints(tree, source)

    def register_symbol(
        self, symbol: Symbol, global_symbols: dict,
    ) -> None:
        """Register symbol by qualified name only.

        The ``NameResolver`` suffix index handles short-name lookups. Every
        symbol is also kept by name in ``_symbols_by_name`` (WI-kipol), where a
        same-named one in another package does not replace it.
        """
        global_symbols[symbol.name] = symbol
        if self._symbols_by_name is not None:
            self._symbols_by_name.setdefault(symbol.name, []).append(symbol)
        if self._declared_names is not None and symbol.qualified_name:
            parts = symbol.qualified_name.split(".")
            self._declared_names.update(".".join(parts[:k]) for k in range(1, len(parts) + 1))

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict,
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and import edges from a Scala file."""
        self._qualify_registries()
        return _extract_edges_from_file(
            tree, source, rel_path,
            local_symbols, global_symbols,
            run.execution_id, resolver, import_aliases,
            file_symbols=self.file_symbols(local_symbols),
            file_packages=self._file_packages,
            project_packages=self._project_package_readings(),
            method_return_type_registry=self._method_return_type_registry,
            element_registry=self._element_types,
            symbols_by_name=self._symbols_by_name,
            callables=self._callables,
            import_scopes=self._import_scopes,
            declared_names=self._declared_names or frozenset(),
        )

    def fresh_pass1_state(self) -> _ScalaPass1State:
        """Empty Pass-1 tables, put on ``self`` for a forked worker."""
        state = _ScalaPass1State({}, {}, {}, {})
        (self._file_packages, self._element_types, self._callables,
         self._type_contexts) = state
        return state

    def merge_pass1_state(self, state: _ScalaPass1State) -> None:
        """Add a worker's Pass-1 tables to the run's, in file order: an
        element type or a type context already known keeps its first
        writer, as Pass 1 here would have."""
        assert self._file_packages is not None and self._element_types is not None
        assert self._callables is not None and self._type_contexts is not None
        self._file_packages.update(state.file_packages)
        for key, element in state.element_types.items():
            self._element_types.setdefault(key, element)
        self._callables.update(state.callables)
        for context_key, context in state.type_contexts.items():
            self._type_contexts.setdefault(context_key, context)

    def pass2_facts(self) -> tuple[()]:
        """Pass 2 reads the run's tables from ``self``. Two steps that the
        first file of Pass 2 would take run here instead, in this process:
        the registries are qualified (they change the run's tables, which a
        worker's copy would keep to itself) and the project's package
        readings are built."""
        self._qualify_registries()
        self._project_package_readings()
        return ()

    def extract_file_edges(
        self, facts: tuple[()], tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict,
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> "tuple[list[Edge], tuple[str, Optional[ImportScope]]]":
        """Pass 2 of one file; its effect is its import table."""
        edges = self.extract_edges_from_file(
            tree, source, file_path, rel_path, local_symbols, global_symbols,
            run, import_aliases, resolver,
        )
        return edges, (rel_path, (self._import_scopes or {}).get(rel_path))

    def merge_file_effects(
        self, facts: tuple[()], effects: "tuple[str, Optional[ImportScope]]",
    ) -> None:
        """Add a file's import table to the run's."""
        rel_path, scope = effects
        if scope is not None and self._import_scopes is not None:
            self._import_scopes[rel_path] = scope

    def _qualify_registries(self) -> None:
        """Once every declaration is known (the first file of Pass 2): each
        registered type its declaring file wrote bare is written as the one
        declaration it can be there (:func:`_qualified_in_context`). The
        registries are the first writer's, keyed as the contexts are; a
        :class:`_ScalaCallable`'s ``returns`` is written the same way."""
        if self._type_contexts is None or not self._type_contexts:
            return
        declared: "Container[str]" = self._declared_names or frozenset()
        for kind, registry in (
            ("returns", self._method_return_type_registry), ("elements", self._element_types or {}),
        ):
            for key, written in registry.items():
                context = self._type_contexts.get((kind, key))
                if context is not None:
                    registry[key] = _qualified_in_context(written, context, declared)
        callables = self._callables or {}
        for key, callable_ in callables.items():
            context = self._type_contexts.get(("callables", key))
            if context is not None and callable_.returns is not None:
                callables[key] = callable_._replace(
                    returns=_qualified_in_context(callable_.returns, context, declared))
        self._type_contexts = {}

    def _project_package_readings(self) -> "frozenset[str]":
        if self._project_packages is None:
            self._project_packages = _package_readings(self._file_packages or {})
        return self._project_packages

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """The base two-pass analysis, with the per-run package map reset first.

        ``_analyzer`` is a module singleton, so a map kept from an earlier run
        would answer for a same-named path in this one.
        """
        self._file_packages = {}
        self._project_packages = None
        self._symbols_by_name = {}
        self._element_types = {}
        self._callables = {}
        self._declared_names = set()
        self._import_scopes = {}
        self._type_contexts = {}
        result = super().analyze(repo_root, max_files)
        # A file with no import has an empty table, which still tells the
        # linkers that its calls are reported for them to resolve.
        result.import_scopes = dict(self._import_scopes)
        return result


_analyzer = ScalaAnalyzer()


def is_scala_tree_sitter_available() -> bool:
    """Check if tree-sitter with Scala grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("scala")
def analyze_scala(repo_root: Path) -> AnalysisResult:
    """Analyze Scala files in a repository."""
    return _analyzer.analyze(repo_root)
