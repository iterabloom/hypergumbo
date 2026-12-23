# SPDX-License-Identifier: AGPL-3.0-or-later
"""Swift analysis pass using tree-sitter-swift.

This analyzer uses tree-sitter to parse Swift files and extract:
- Function declarations (func)
- Class declarations (class)
- Struct declarations (struct)
- Protocol declarations (protocol)
- Enum declarations (enum)
- Method declarations (inside classes/structs)
- Computed properties and subscripts, whose stable_id is the ADR-0035
  producer formula (``make_typed_stable_id`` over the type or, for a
  subscript, the parameter types; WI-tusad)
- A signature text (``_swift_callable_signature``; a property's annotation)
  writes every type AS WRITTEN -- ``some P``, ``any P``, ``A & B``,
  ``repeat each T``, ``~Copyable``, and the ``inout`` / ``borrowing`` /
  ``consuming`` / ``@escaping`` / ``@autoclosure`` / type attribute / ``...`` /
  ``!`` beside a type -- and ``normalize_swift_signature`` keeps those
  decorations beside the core, which is also hashed as written, its
  qualifier included (``Feature.State`` and ``Other.State`` differ; see
  IMPORTED TYPE NAMES below), so ``f(x: some P)`` never hashes as ``f()``.
  A function's and an ``init``'s argument labels are hashed
  (``labels=True``: ``f(from:)`` is not ``f(to:)``; an ``_`` parameter
  hashes its type alone, an operator's parameter names and every internal
  name are left out), and so are ``static`` / ``class`` (one word) and an
  operator's ``prefix`` / ``postfix`` in the ``decorators`` slot
  (``_swift_member_decorators``), so ``static func f()`` and ``func f()``
  do not tie. Default values and ``throws`` are not hashed; a
  declaration's own generic clause leads the hashed text by position
  (``normalize_with_type_parameters``). A function type's parameter names
  are not hashed either, in any type (``_swift_without_function_type_names``:
  ``(_ x: Int) -> Void`` reads ``(Int) -> Void``; a tuple's labels, which are
  its type, stay), so renaming a callback's inner parameter does not move
  the id
- Every stable_id hashes the FULL chain of enclosing types and functions
  (``_swift_scope``), so two nested ``class Inner`` in different outer types
  do not tie, and deleting one outer type does not move the other's ids;
  types mint ``overload_arity.scoped_table_stable_id`` (INV-fabih). An
  ``init`` / ``deinit`` is scoped as a method of its type is, so the inits of
  two function-local ``struct Inner`` in ``f`` and ``g`` differ. Every
  declaration that owns code labels the chain: a type by its name, a
  ``func`` / ``init`` / ``deinit`` / ``subscript`` by its name and hashed
  text, its decorators and ``async`` written in front
  (``_swift_callable_label``, so the locals of ``func f()`` and
  ``func f() async`` do not tie), a property by its name, a setter /
  observer by its word -- so a local function in an ``init``, an accessor
  or one of two overloads is scoped by that callable. A branch arm adds its
  keyword (``if``, ``else``, ``guard``, ``do``, ``catch``), so ``if a {
  struct L }`` and ``else { struct L }`` do not tie; two same-named locals of
  two unbound closures, or of two arms with one keyword, still share a
  chain. An extension's ``where`` clause joins its label (``Array where
  Element: P``), so the same member in two differently constrained
  extensions of one type does not tie. The ``#if`` branches open at each
  level join the chain too (``_swift_branches``: ``#if os(iOS)``, ``#if
  os(iOS) #else``), so ``#if DEBUG func g()`` and ``#else func g()`` do not
  tie; a guard is hashed as written, so editing it moves what it guards
- Names are read whole, ``$`` included (``_$isIdentityEqual``, ``A$B``):
  tree-sitter-swift accepts ``$`` only at an identifier's start, so
  ``SwiftAnalyzer.parse_source`` parses a copy with every inner ``$`` spelled
  ``_`` (``_swift_parse_bytes``, one byte for one) and names are read from
  the real bytes; parsed as written, ``func _$foo`` would be named ``_``.
  A backquoted name is read without its backquotes (``_swift_name``:
  ``func \\`default\\`()`` is ``S.default``, reached by ``self.default()``),
  and so is it hashed in the stable id; a raw identifier that is no
  identifier without them keeps them
- Initialisers (``constructor``, ``Type.init``, with ``meta["arg_labels"]`` and
  ``meta["parameters"]``) and deinitialisers (``method``, ``Type.deinit``)
- A type's supertypes (``meta["base_classes"]``): its declaration's clause,
  each name read whole (``Swift.Decodable``), then the conformances each
  ``extension`` of it writes in any file, where exactly one type the
  extension's file can see (its module, or one it imports: ``_swift_sees``)
  answers the name it writes
  (``_swift_extended_type``);
  joined once Pass 1 has read every file and before Pass 2 reads a call, so
  the analyzer's own ancestor walk and the linkers see the same supertypes;
  and its attributes (``meta["decorators"]``, as a callable's:
  ``@DependencyClient``, ``@MainActor``)
- Enum cases and protocol requirements as ``field`` / member symbols (a
  requirement's id hashes ``async``, as a method's does)
- Stored properties (``field``) and top-level bindings (``variable``)
- Route-marker symbols, extracted per file and appended in ``post_process``
- Function call relationships, and ``references`` edges where a symbol is
  named without being called. A subscript (``xs[0]``, ``r.headers["age"]``)
  is also a ``call_expression`` to the grammar, with ``value_arguments``
  opened by ``[``; it is a member access, so it emits no call and types no
  receiver -- as a call it would land on a field, on a parameter, or on a
  same-named free function (WI-dimad)
- Import statements
- Usage contexts for Vapor/Hummingbird route and webSocket registrations

If tree-sitter with Swift support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extract functions, classes, structs, protocols, enums with signatures.
   Each function's declared return type feeds the base return-type registry
   (``_swift_return_type_name``), each class-level property's type the
   field-type registry (``_register_swift_field_type``), and each
   declaration's argument labels ``meta["arg_labels"]`` and parameters
   ``meta["parameters"]`` (ADR-0058's arity home). A function, method or
   function requirement also records the return type it declares, as
   written, in ``meta["return_type"]`` (ADR-0058's per-symbol home of the
   fact; none for an initialiser or where no ``->`` is written), and one
   declared ``async`` lists ``async`` in ``Symbol.modifiers``. Every symbol's
   ``qualified_name`` is its FULL declared name, the module first
   (``App.Outer.Inner.go``): the module is the build target the file belongs
   to (:class:`_SwiftModules`: a SwiftPM target by its manifest or the
   ``Sources/<T>`` / ``Tests/<T>`` layout, an Xcode target's folder, else the
   tree's one unnamed module, which adds nothing). The module is in no
   symbol id and no stable id (ADR-0064).
2. Pass 2: Extract call, import and ``references`` edges, and each file's
   import table (:func:`_swift_import_scope`, ADR-0064): a table of
   NAMESPACES whose own namespace is the file's module, with ``import Other``
   an open wildcard when ``Other`` is a module of the tree.
   A receiver is typed before anything else: locals, parameters (a closure's
   annotated ones too) and every ``let`` / ``var`` clause of an ``if`` /
   ``guard`` / ``while`` condition from a scope map per callable body --
   function, closure, initialiser, subscript, accessor, protocol requirement
   -- and per block (``_SWIFT_BLOCK_NODES``), in which a binding is visible
   only from the end of its declaration and the innermost visible binding
   decides. A declaration no reader can type -- an unannotated closure
   parameter, a loop variable, a ``catch`` / ``case let`` / tuple name, a local
   whose initialiser nothing types -- still SHADOWS and answers "unknown",
   never the outer name's type (WI-silos). A declaration in no scope is a
   type's MEMBER, recorded under its owning type, or a true global; a bare
   name not bound locally resolves to the enclosing type's members (through
   its bases) before the file's globals, so one type's property never types
   another type's receiver (WI-tagir). Every expression -- a receiver and a
   binding's initialiser alike -- is typed by one walker
   (``_swift_receiver_expr_type``) by what it EVALUATES to: a call result
   through the return-type registry, walking the owner's bases (a method
   inherited from a test base, XCTest's ``expectation``); a member chain
   (``config.fileManager``) through the head's type and that type's declared
   member; a literal by its default type; ``??`` and ``?:`` by the type every
   operand agrees on; a cast, a force unwrap or a constructor (``_T()``,
   ``Self()``, ``T.init()``) by the type it names (WI-hojib).
   - ADR-0064: the analyzer BINDS a call only on what Swift's own scoping
     puts in its hand -- a construction whose type this file declares in view
     (below), and ``self.init`` / ``super.init``. Every other call is
     REPORTED (``make_unresolved_edge``) with what the call site says, and
     the shared linkers bind it through the file's table: a typed receiver's
     type (``receiver_type_hint``), the owner a call names (``qualifier``:
     ``Kid.make()``, ``Util.helper()``), the enclosing type of a ``self.m()``,
     ``Self.m()``, ``super.m()`` (``super_receiver``) or bare ``m()``
     (``enclosing_class``; not for a call of a local value, which shadows
     every member), how many arguments it writes (``argument_count``), and
     what it writes of each (``arguments``: the label, ``shape: lambda``
     for a closure and ``shape: key_path`` for a key-path literal; no
     literal's type, WI-hinos). A
     call on a receiver nobody types carries ``stdlib_member_name`` when the
     standard library defines that name on its types
     (:data:`_SWIFT_LIBRARY_MEMBER_NAMES`). The single-holder name linker
     does not run for Swift (:data:`_LIBRARY_NAMES_SCREENED`): a call on a
     receiver nobody types stays unresolved, though one declaration of the
     tree holds its name. An EXTERNAL receiver type (``FileManager``)
     fills the stub's module slot, a project type rides only in the facts.
     An implicit member call (``.make()``) is reported with its name.
   - A ``references`` edge, unlike a call, is not reported but bound here,
     by short name: a function named as a value (``xs.map(process)``,
     ``let handler = transform``) is this file's declaration of that name,
     else the one the run's ``NameResolver`` suffix lookup returns; only a
     function or method counts. Its source is found by position, as a
     call's is below, and a reference in no function, initialiser,
     subscript or accessor draws no edge. The scope map is not asked, so a
     local or parameter of that name does not shadow the declaration.
   - A call's source is the declaration whose body holds it, found by
     POSITION (INV-midag): a function, subscript, ``init`` or ``deinit``, or
     the property owning a computed accessor or a ``willSet`` / ``didSet``
     observer -- not the property's initialiser, which stays on the type
     (WI-sogof); a call in no function is anchored on its enclosing class or
     protocol body, else the file (INV-bamij).
   - A construction of a type this file declares in view -- ``T(...)`` once
     ``T`` resolves to a type, ``T.init(...)``, ``Self.init(...)`` and a
     ``self.init(...)`` outside an initializer (on the metatype, in a type
     member) -- is an ``instantiates`` edge
     to the type, and a ``calls`` edge, same caller and line, marked
     ``call_construct="constructor"``, to the ``init`` the
     core's chooser selects (``construction.chosen_initializer``, the rule the
     inherited-calls pass applies across files): among the inits
     ``construction.initializers_by_name`` places under the type (its body's,
     and its extensions' wherever they are, an extension placed by the chain
     it names; of two types of one chain, the one the call's file names, its
     own module's before an imported one's, ``_swift_sees``; none where an
     extension's own file leaves its type undecided and it may be that one),
     none where an init the source does not declare may run
     (``construction``'s Swift row: a struct's memberwise init, a class's
     inherited ones, a macro's, a library protocol's, read from the type's
     ``base_classes`` and ``decorators``); then the call's screen
     (``_swift_init_narrowing``: the labels in Swift's order by
     ``argument_fit.binds`` -- defaults may be omitted, a variadic absorbs, a
     trailing closure binds forward to a parameter that can take one -- the
     member's reach; never ``@_disfavoredOverload``, which with the types
     unknown says nothing of which init runs), Swift's rank of an exact
     binding before a defaulted one where the facts show it, then the stated
     arguments. A closure binds no parameter whose type the run declares as
     a class, struct or enum (``_swift_closure_named``; a generic parameter,
     a typealias, a protocol or a type the run does not declare may take
     one): the analyzer's own oracle, which the pass does not have. Several
     left, or none, leave the type edge alone: no init is picked by
     position (ADR-0064 rulings 3, 4).
   - Constructions the SYNTAX shows, whichever file declares the type: a
     generic ``T<X>(..)`` (``constructor_expression``: Swift writes no type
     arguments on a function call), ``T.init(..)`` on a type's spelling,
     ``Self(..)`` (where this file declares the enclosing type), and an
     implicit ``.init(..)`` that initializes a declaration with a written
     named type (``let x: T = .init(..)``, a property or a local; not an
     optional, whose ``.init`` may be ``Optional``'s). The type this file
     declares in view is drawn as above; any other is an unresolved
     ``instantiates`` stub of the spelled name, which the pass binds as a
     bare ``T(..)`` and a library type's stays on the stand-in
     (``_construct_spelled``). An implicit ``.init`` in argument or return
     position states no type and is reported as before; a function reference
     ``T.init(x:)`` runs nothing and is no construction; a top-level
     statement the grammar could not read (a multi-line ``where`` clause
     recovered as ``Content == WithViewStore<..> { body }``) draws none.
     A ``T`` that is a generic parameter where the call is written (of an
     enclosing function or type, or of the type an enclosing extension
     extends: ``_a_type_parameter``) names no repository type, whatever
     the run declares under that name: ``T(..)``, ``T.init(..)`` and
     ``let x: T = .init(..)`` draw nothing and report nothing.
   - ``self.init`` in an initializer and ``super.init`` run an init without
     constructing (a delegation), where the call's POSITION gives the type (the enclosing
     type's declaration -- in an extension, the extended type where this file
     declares it in view -- or the class's superclass): a ``calls`` edge to
     the init the analyzer's own rule chooses among that type's
     (``_choose_init``: the labels, an exact binding before a defaulted one
     where the facts show it, never ``@_disfavoredOverload``; an init in the
     body of another same-named type is not a candidate, one in an
     extension is when the extension sees the type and the call's file sees
     the extension, ``_swift_sees``), else a reported call. A delegation is
     no construction: the core's chooser and its competitor row are not
     asked. A delegating ``self.init`` never runs its own init. ``T.init`` of a type the run does
     not declare (an extension of ``OperationQueue``) takes only an exact
     binding among its extensions' inits, and only for a call that labels
     every argument (one at least), since its own are unseen: ``String.init(n)``
     runs the standard library's ``init(_:)``, whatever an extension adds.
   - The type a construction names is found by Swift's lexical scoping
     (WI-kipof): the innermost block, type body or file around the call that
     declares it in this file (``T`` for ``T(...)``, ``T.init`` and a
     superclass; ``T.U`` through ``T``'s body; a ``U`` that a LOCAL ``T``'s
     body does not declare names no type, since no extension can add one). A
     bare ``T(...)`` naming a type this file does not declare in view is
     reported as a bare call, and the shared lookup binds it to the type its
     name means through the file's table (``inherited_calls``'
     ``_BARE_CALL_MAY_NAME_A_TYPE``), as Kotlin's, and draws the same two
     edges by the same chooser.

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Swift-specific extraction
logic -- plus one override of ``parse_source``, which parses a copy with
every inner ``$`` spelled ``_`` (see above) and gives a backtick raw
identifier containing spaces (Swift 6.1's spelling for a test name) one
canonical, underscored spelling, so a symbol's name and id do not depend on
the grammar release (INV-bisok).

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- Uses tree-sitter-swift package for grammar
- Two-pass allows cross-file call resolution
- Same pattern as other tree-sitter analyzers for consistency

Population of ``is_exported`` follows Swift's default-internal rule: a
declaration is exported only when its modifier list contains ``public`` or
``open``; ``internal`` (the implicit default), ``fileprivate``, and
``private`` items are not exported. Three emitters are exempt and set
``is_exported=True`` unconditionally, because the construct carries no
modifier list of its own: enum cases, protocol requirements, and the
route-marker symbols added in ``post_process``. A type recovered from an
ERROR node carries no modifiers and leaves ``is_exported`` unset (``None``).

IMPORTED TYPE NAMES. Every type a typed
stable id hashes is written through the file's kind imports (``import struct Foundation.URL``)
(``_swift_type_names``, read once per file and set with ``resolving_type_names``), so an
imported and a qualified spelling of one type hash alike; a name nothing
binds, or the file declares, is hashed as written. ``Swift.X`` is written
``X`` unless the file declares ``X``, and a dictionary's key type is
rewritten like any other. (history: WI-palus, WI-juzom)
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Iterator, NamedTuple, Optional

from hypergumbo_core.ir import Edge, Span, Symbol, UsageContext, make_pass_id
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.qualified_name_axis import separator_for_language
from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.base import (
    normalize_with_type_parameters,
    constructed_from_callee,
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    declared_type_parameters,
    find_child_by_type,
    iter_tree,
    labelled_parameter,
    layout_free,
    file_anchor_symbol,
    enclosing_declared_symbol,
    make_file_id,
    make_file_stable_id,
    make_route_symbol,
    make_symbol_id,
    make_typed_stable_id,
    make_unresolved_edge,
    node_text,
    symbol_declared_by,
    symbols_at,
    SymbolsAt,
    visibility_from_modifiers,
    declares_async,
    FileTypeNames,
    canonical_type_names,
    file_type_names,
    resolving_type_names,
)
from hypergumbo_core.argument_fit import (
    AUTOCLOSURE, EXACT, FITS, NOT_DECLARED, Named, TypeWorld, binds, bound_types, verdicts,
)
from hypergumbo_core.argument_fit import shown as shown_verdicts
from hypergumbo_core.arguments import KEY_PATH, LAMBDA, argument_entry
from hypergumbo_core.construction import (
    ConstructionWorld, chosen_initializer, initializers_by_name,
)
from hypergumbo_core.overload_arity import (
    OverloadChoice, best_by_arguments, best_by_arity_shown, choose_overload, parameter_entry,
    scoped_table_stable_id, screened,
)
from hypergumbo_core.paths import normalize_path
from hypergumbo_core.symbol_kinds import type_like_kind_names
from hypergumbo_core.type_visibility import without_type_arguments
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_lang_mainstream.symbol_introspection import (
    compute_cyclomatic_complexity,
    extract_preceding_doc_comment,
)

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("swift")

#: INV-bamij: declarations whose BODY anchors a call that sits in no function.
_TYPE_BODY_NODES: frozenset[str] = frozenset({"class_declaration", "protocol_declaration"})

#: WI-mofil: the nodes whose body is a receiver-typing SCOPE -- one map each,
#: looked up innermost-first. Every callable body, not only ``func``: a closure,
#: an initialiser / deinitialiser, a subscript, and each property accessor
#: (``computed_property`` is the shorthand getter's body and holds ``get`` /
#: ``set``; ``willSet`` / ``didSet`` are clauses of their own).
#: A ``protocol_function_declaration`` too: it has no body, but without a
#: scope of its own its parameters would land in the FILE-level map and type a
#: same-named receiver in every function of the file (WI-silos).
_SWIFT_SCOPE_NODES: frozenset[str] = frozenset({
    "function_declaration", "lambda_literal", "init_declaration",
    "deinit_declaration", "subscript_declaration", "computed_property",
    "computed_getter", "computed_setter", "willset_clause", "didset_clause",
    "protocol_function_declaration",
})

#: WI-silos: the BLOCK scopes inside a callable body. A ``statements`` node is
#: every brace-delimited body (``if`` / ``else`` / ``for`` / ``while`` / ``do`` /
#: ``catch`` / ``repeat`` / ``switch`` case / ``guard``'s ``else``), so a local
#: declared in one ends with it. The four constructs that bind a name OUTSIDE
#: their body are scopes too, so the name covers what Swift lets it cover: an
#: ``if`` / ``while`` condition clause binds the rest of the condition and the
#: body (an ``if``'s ``else`` is excluded by position, see ``_bind``); a ``for``
#: loop variable binds its ``where`` clause and body, not the sequence; a
#: ``catch`` / ``case`` pattern binds its body. ``guard`` is deliberately NOT
#: here: its clauses bind the rest of the ENCLOSING block.
_SWIFT_BLOCK_NODES: frozenset[str] = frozenset({
    "statements", "if_statement", "while_statement", "for_statement",
    "catch_block", "switch_entry",
})

#: WI-kipof: the bodies that make a type declared in them LOCAL -- visible
#: only inside that body. Every scope with a body (a protocol requirement has
#: none, and nothing is declared in it).
_SWIFT_LOCAL_BODY_NODES: frozenset[str] = _SWIFT_SCOPE_NODES - {"protocol_function_declaration"}


def _swift_is_local_declaration(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` is declared inside a function, closure, initialiser,
    deinitialiser, subscript or accessor, at any depth (WI-kipof): Swift makes
    such a type visible inside that body only."""
    current = node.parent
    while current is not None:
        if current.type in _SWIFT_LOCAL_BODY_NODES:
            return True
        current = current.parent
    return False


#: WI-sogof: the kinds a bare call ``T(...)`` CONSTRUCTS -- every nominal type
#: kind (a protocol's ``init`` requirement is never constructed by name, so
#: including it costs nothing).
_SWIFT_CONSTRUCTIBLE_KINDS: frozenset[str] = type_like_kind_names()

#: WI-sogof: the declarations a ``self.init`` names by position (an
#: ``extension`` parses as one too, but emits no symbol and is walked past).
_SWIFT_TYPE_DECL_NODES: frozenset[str] = frozenset({"class_declaration"})

#: A scope's key in the receiver-typing map: ``(node type, start byte, end byte)``.
_ScopeKey = tuple[str, int, int]


def find_swift_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Swift files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


#: SwiftPM's directories of a target that names no ``path:`` (``Sources/<T>``
#: for a target, ``Tests/<T>`` for a test target, ``Plugins/<T>`` for a plugin),
#: with the alternative spellings SwiftPM also accepts for sources (``Source``,
#: ``src``, ``srcs``). Written from SwiftPM's package-layout rules as
#: remembered (``PackageBuilder``'s predefined directories), not checked
#: against its source here.
_SWIFTPM_SOURCE_DIRS: tuple[str, ...] = ("Sources", "Source", "src", "srcs")
_SWIFTPM_TEST_DIRS: tuple[str, ...] = ("Tests", *_SWIFTPM_SOURCE_DIRS)
_SWIFTPM_PLUGIN_DIRS: tuple[str, ...] = ("Plugins",)

#: The target declarations of a ``Package.swift`` and the directories each
#: kind's sources live in by default.
_SWIFTPM_TARGET_RE = re.compile(
    r"\.(target|testTarget|executableTarget|macro|plugin|systemLibrary)\s*\(",
)
_SWIFTPM_DEFAULT_DIRS: dict[str, tuple[str, ...]] = {
    "testTarget": _SWIFTPM_TEST_DIRS, "plugin": _SWIFTPM_PLUGIN_DIRS,
}
_SWIFTPM_ARGUMENT_RE = {
    key: re.compile(rf"\b{key}\s*:\s*\"([^\"]+)\"") for key in ("name", "path")
}
#: A native target of an Xcode project (``project.pbxproj``): its name.
_PBX_TARGET_RE = re.compile(r"isa = PBXNativeTarget;[^}]*?\n\s*name = (\"[^\"]*\"|[^;]*);")

#: How a file's module was found (``_SwiftModules.rule_of``), for the counts
#: the adapter reports.
MODULE_RULE_MANIFEST_PATH = "manifest_path"
MODULE_RULE_MANIFEST_TARGET = "manifest_target"
MODULE_RULE_LAYOUT = "swiftpm_layout"
MODULE_RULE_XCODE = "xcode_folder"
MODULE_RULE_DOCC = "docc_catalog"
MODULE_RULE_NONE = "unnamed"


def _swift_call_text(text: str, start: int) -> str:
    """The text of the call whose ``(`` is at ``start``, up to its matching
    ``)``, string literals skipped."""
    depth, i, quoted = 0, start, False
    while i < len(text):
        char = text[i]
        if quoted:
            if char == "\\":
                i += 1
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
        i += 1
    return text[start:]


def _swiftpm_targets(manifest: str) -> list[tuple[str, tuple[str, ...], str]]:
    """The targets a ``Package.swift`` declares, each with the directories
    (relative to the package) its sources may be in: its ``path:``, else its
    kind's default directories followed by its name. A target is read only
    where the manifest writes it as a literal call (``.target(name: "X",
    ...)``); a target built in a loop or from a variable is not read."""
    targets: list[tuple[str, tuple[str, ...], str]] = []
    for match in _SWIFTPM_TARGET_RE.finditer(manifest):
        call = _swift_call_text(manifest, match.end() - 1)
        name = _SWIFTPM_ARGUMENT_RE["name"].search(call)
        if name is None:
            continue
        path = _SWIFTPM_ARGUMENT_RE["path"].search(call)
        if path is not None:
            targets.append((name.group(1), (path.group(1).strip("/"),), MODULE_RULE_MANIFEST_PATH))
            continue
        targets.append((name.group(1), tuple(
            f"{d}/{name.group(1)}"
            for d in _SWIFTPM_DEFAULT_DIRS.get(match.group(1), _SWIFTPM_SOURCE_DIRS)
        ), MODULE_RULE_MANIFEST_TARGET))
    return targets


class _SwiftModules:
    """Which module (build target) each Swift file of a tree is compiled
    into: the name every declaration of the file is qualified by, and the
    scope its bare names are looked up in (every file of a module sees the
    others' declarations with no import).

    Swift writes no module in the source: it is the target the build puts
    the file in. The rule, first that applies:

    1. SwiftPM. The nearest directory at or above the file (inside the
       tree) holding a ``Package.swift`` is the package. A target of its
       manifest with a ``path:`` takes the files under that path (the longest
       path that holds the file); a target without one takes
       ``Sources/<name>`` (``Tests/<name>`` for a test target, ``Plugins/<name>``
       for a plugin; ``_SWIFTPM_SOURCE_DIRS``) — ``manifest_path`` /
       ``manifest_target``.
    2. The SwiftPM layout without a target the manifest names (a target the
       regex cannot read, or no manifest in the tree):
       ``<package>/Sources/<T>/..`` or ``<package>/Tests/<T>/..`` is module
       ``T``, the package being the tree's root when no ``Package.swift`` is
       found — ``swiftpm_layout``.
    3. Xcode. The nearest directory above the file holding a ``.xcodeproj``:
       the folder directly below it that holds the file is the module when one
       of the project's native targets has that name, Xcode's layout for a
       target's sources. Which files a target compiles is the project file's
       build phases, which are not read — ``xcode_folder``.
    0. A file inside a documentation catalog (a directory ``<name>.docc``)
       is compiled into no target: a catalog is a resource, and its Swift
       files are tutorial snapshots, each a copy of the code at one step. It
       goes to the unnamed module (4) — ``docc_catalog``.
    4. Otherwise the file is in the tree's one UNNAMED module (``""``): its
       declarations keep their type chain alone as their qualified name, and
       every file of it sees the others. A tree analysed from inside one
       target's source directory (``Alamofire/Source``) is this case, and it
       is one module — ``unnamed``.

    Nothing above the analysed tree is read.
    """

    def __init__(self, repo_root: Path) -> None:
        self._root = repo_root
        self._packages: dict[Path, Optional[list[tuple[str, tuple[str, ...], str]]]] = {}
        self._projects: dict[Path, Optional[set[str]]] = {}
        self.rule_of: dict[str, str] = {}
        self.module_of: dict[str, str] = {}

    def _ancestors(self, rel_path: str) -> list[Path]:
        """The file's directories, nearest first, up to the tree's root."""
        parts = Path(rel_path).parts[:-1]
        return [self._root.joinpath(*parts[:n]) for n in range(len(parts), -1, -1)]

    def _package(self, directory: Path) -> Optional[list[tuple[str, tuple[str, ...], str]]]:
        if directory not in self._packages:
            manifest = directory / "Package.swift"
            self._packages[directory] = (
                _swiftpm_targets(manifest.read_text(encoding="utf-8", errors="replace"))
                if manifest.is_file() else None
            )
        return self._packages[directory]

    def _project_targets(self, directory: Path) -> Optional[set[str]]:
        if directory not in self._projects:
            projects = sorted(directory.glob("*.xcodeproj/project.pbxproj"))
            self._projects[directory] = {
                match.group(1).strip().strip('"')
                for project in projects
                for match in _PBX_TARGET_RE.finditer(
                    project.read_text(encoding="utf-8", errors="replace"),
                )
            } if projects else None
        return self._projects[directory]

    def module(self, rel_path: str) -> str:
        """The module of the file at ``rel_path`` (relative to the tree's
        root), by the rule of the class docstring; ``""`` is the unnamed one."""
        if rel_path not in self.module_of:
            rule, module = self._find(rel_path)
            self.rule_of[rel_path], self.module_of[rel_path] = rule, module
        return self.module_of[rel_path]

    def _find(self, rel_path: str) -> tuple[str, str]:
        if any(part.endswith(".docc") for part in Path(rel_path).parts[:-1]):
            return MODULE_RULE_DOCC, ""
        absolute = self._root / rel_path
        ancestors = self._ancestors(rel_path)
        package = next((d for d in ancestors if self._package(d) is not None), None)
        inside = absolute.relative_to(package or self._root).as_posix()
        best: tuple[int, str, str] | None = None
        for name, dirs, rule in (self._package(package) or ()) if package is not None else ():
            for d in dirs:
                if inside.startswith(f"{d}/") and (best is None or len(d) > best[0]):
                    best = (len(d), rule, name)
        if best is not None:
            return best[1], best[2]
        head, _, rest = inside.partition("/")
        if head in ("Sources", "Tests") and "/" in rest:
            return MODULE_RULE_LAYOUT, rest.partition("/")[0]
        for directory in ancestors[1:]:
            targets = self._project_targets(directory)
            if targets is None:
                continue
            folder = absolute.relative_to(directory).parts[0]
            if folder in targets:
                return MODULE_RULE_XCODE, folder
            break
        return MODULE_RULE_NONE, ""


#: The import keywords that name a type (``import struct Foundation.URL``).
_SWIFT_TYPE_IMPORT_KEYWORDS = frozenset({"struct", "class", "enum", "protocol", "typealias"})
#: ... and every keyword that makes an import name ONE declaration of a
#: module (``import func Lib.helper``) rather than the whole module.
_SWIFT_KIND_IMPORT_KEYWORDS = _SWIFT_TYPE_IMPORT_KEYWORDS | {"func", "var", "let"}


def _swift_imports(tree: "tree_sitter.Tree", source: bytes) -> list[tuple[str, Optional[str]]]:
    """The file's imports, in order: the path as written (``Foundation``,
    ``Foundation.URL``) and the kind keyword of an import of one declaration
    (``struct`` in ``import struct Foundation.URL``), ``None`` for a module.
    ``@testable`` and ``@_exported`` are not read: they change what is
    visible, not what is named."""
    found: list[tuple[str, Optional[str]]] = []
    for node in iter_tree(tree.root_node):
        if node.type != "import_declaration":
            continue
        path = find_child_by_type(node, "identifier")
        if path is not None:
            kind = next(
                (c.type for c in node.children if c.type in _SWIFT_KIND_IMPORT_KEYWORDS), None,
            )
            found.append((node_text(path, source), kind))
    return found


#: THE SCREEN OF LIBRARY NAMES (ADR-0064): methods the Swift standard library
#: defines on its own types, so a call of one on a receiver this analyzer
#: cannot type (``items.append(x)``, ``s.hasPrefix("a")``, ``r.get()``) is the
#: library's at least as likely as the repository's one method of that name.
#: Such a call is handed over with ``stdlib_member_name`` and the
#: single-holder name linker does not bind it by its name. A typed, qualified
#: or ``self`` call is decided through its type whatever its name.
#:
#: The instance methods the standard library's reference documents, type by
#: type as grouped below (developer.apple.com/documentation/swift); a name is
#: added from that reference, never because analysed repositories call it.
#: Methods only: a property is not called. Not screened: a method the
#: reference documents only as a type's ``static func`` (``Task.sleep``,
#: ``Task.detached``: written on the type, so the call carries a qualifier;
#: ``allocate`` and ``makeStream`` are of that kind and stay listed for a call
#: on a metatype value); Foundation, Dispatch, Combine, SwiftUI and UIKit
#: members (their modules are libraries of the platform, not the standard
#: library), and the standard library's global functions (``print``, ``min``,
#: ``zip``): a bare call is never bound by its name in a language of declared
#: names. One entry is unverified: ``appending`` (``KeyPath.appending(path:)``),
#: since the reference's KeyPath pages list no members.
_SWIFT_LIBRARY_MEMBER_NAMES: frozenset[str] = frozenset({
    # Sequence (and LazySequenceProtocol, AsyncSequence, which repeat these)
    "makeIterator", "next", "map", "compactMap", "flatMap", "filter", "forEach",
    "reduce", "contains", "allSatisfy", "first", "min", "max", "sorted",
    "reversed", "enumerated", "joined", "split", "prefix", "suffix",
    "dropFirst", "dropLast", "drop", "starts", "elementsEqual",
    "lexicographicallyPrecedes", "shuffled", "withContiguousStorageIfAvailable",
    "makeAsyncIterator", "makeBorrowingIterator",
    # Collection, BidirectionalCollection, RandomAccessCollection
    "index", "formIndex", "distance", "firstIndex", "lastIndex", "last",
    "randomElement", "popFirst", "popLast", "trimPrefix",
    # MutableCollection, RangeReplaceableCollection
    "append", "insert", "remove", "removeAll", "removeFirst", "removeLast",
    "removeSubrange", "replaceSubrange", "reserveCapacity", "swapAt", "sort",
    "reverse", "partition", "shuffle",
    # Array / ContiguousArray: unsafe buffer access
    "withUnsafeBufferPointer", "withUnsafeMutableBufferPointer",
    "withUnsafeBytes", "withUnsafeMutableBytes",
    "withContiguousMutableStorageIfAvailable",
    # Array: counting, differences, subranges, identity
    "count", "difference", "applying", "indices", "removeSubranges",
    "removingSubranges", "moveSubranges", "isTriviallyIdentical",
    # Dictionary
    "updateValue", "removeValue", "merge", "merging", "mapValues",
    "compactMapValues",
    # Set, SetAlgebra, OptionSet
    "union", "formUnion", "intersection", "formIntersection", "subtracting",
    "subtract", "symmetricDifference", "formSymmetricDifference", "isSubset",
    "isSuperset", "isDisjoint", "isStrictSubset", "isStrictSuperset", "update",
    # String, Substring, StringProtocol, Character (and the string processing
    # algorithms of Swift 5.7)
    "hasPrefix", "hasSuffix", "lowercased", "uppercased", "write",
    "replacing", "ranges", "firstRange", "firstMatch", "wholeMatch",
    "prefixMatch", "matches", "trimmingPrefix", "withCString", "withUTF8",
    "withMutableCharacters", "makeContiguousUTF8",
    # Optional, Result
    "get", "mapError", "flatMapError", "take",
    # Equatable, Hashable, Hasher
    "hash", "combine", "finalize",
    # Numeric, BinaryInteger, FloatingPoint, Strideable
    "advanced", "addingReportingOverflow", "subtractingReportingOverflow",
    "multipliedReportingOverflow", "dividedReportingOverflow",
    "quotientAndRemainder", "isMultiple", "signum", "negate", "squareRoot",
    "rounded", "round", "truncatingRemainder", "remainder", "formRemainder",
    "formSquareRoot", "addProduct", "addingProduct", "isEqual", "isLess",
    "isLessThanOrEqualTo", "isTotallyOrdered", "formTruncatingRemainder",
    # FixedWidthInteger
    "dividingFullWidth", "multipliedFullWidth", "remainderReportingOverflow",
    # Encoder / Decoder and their containers (Codable)
    "encode", "decode", "encodeIfPresent", "decodeIfPresent", "encodeNil",
    "decodeNil", "container", "nestedContainer", "unkeyedContainer",
    "singleValueContainer", "nestedUnkeyedContainer", "superEncoder",
    "superDecoder", "encodeConditional",
    # Unsafe pointers and raw buffers
    "withMemoryRebound", "load", "storeBytes", "copyMemory", "initialize",
    "deinitialize", "deallocate", "allocate", "assumingMemoryBound",
    "bindMemory", "move", "moveInitialize", "copyBytes", "alignedUp",
    "alignedDown", "loadUnaligned", "pointer", "extracting",
    "initializeElement", "deinitializeElement", "moveElement",
    "initializeMemory", "moveInitializeMemory", "moveUpdate", "moveAssign",
    "assign",
    # Concurrency (shipped with the standard library): Task, TaskGroup,
    # AsyncStream / AsyncThrowingStream and their continuations,
    # CheckedContinuation / UnsafeContinuation
    "cancel", "addTask", "addTaskUnlessCancelled", "waitForAll", "cancelAll",
    "yield", "finish", "resume", "makeStream", "getResult", "nextResult",
    "escalatePriority", "add", "async", "asyncUnlessCancelled", "spawn",
    "spawnUnlessCancelled", "addImmediateTask",
    "addImmediateTaskUnlessCancelled",
    # KeyPath
    "appending",
})

#: ``ImportScope.library_names_screened`` for every Swift file's table: OFF,
#: so the single-holder name linker binds no Swift call (ADR-0064 O1). Even
#: behind the screen above, binding a call to the one declaration that holds
#: its name is a guess -- an enum case built through an implicit member lands
#: on a same-named function, a library method on the project's one method of
#: that name -- and an unresolved call beats a guessed one. The screen still
#: marks its stubs (``stdlib_member_name``).
_LIBRARY_NAMES_SCREENED = False


def _swift_import_scope(
    tree: "tree_sitter.Tree", source: bytes, module: str, tree_modules: set[str],
) -> ImportScope:
    """The file's import table for the shared call resolution (ADR-0064).

    A table of NAMESPACES whose own namespace is the file's module
    (:class:`_SwiftModules`): every file of a module sees the others'
    declarations with no import, and a module is no scope of another.
    ``import Other`` brings in every name of ``Other`` (``add_open_wildcard``)
    and ``import struct Other.T`` / ``import func Other.f`` the one
    declaration (``add_named``), when ``Other`` is a module of the analysed
    tree. An import of a library (``Foundation``, ``SwiftUI``, a package
    dependency) is not recorded: nothing it names is declared in the tree; nor
    is an import of a submodule (``import Darwin.C``), which no rule of
    :class:`_SwiftModules` names. The standard library's ``Swift`` module,
    imported implicitly, is not either.
    """
    scope = ImportScope(own_namespace=module, library_names_screened=_LIBRARY_NAMES_SCREENED)
    for path, kind in _swift_imports(tree, source):
        head, _, rest = path.partition(".")
        if head not in tree_modules or head == module:
            continue
        if kind is not None and rest:
            owner, _, name = path.rpartition(".")
            scope.add_named(owner, name)
        elif kind is None and not rest:
            scope.add_open_wildcard(head)
    return scope


#: A name qualified by the standard library's module, ``Swift.Int``. A match
#: inside a longer chain (``M.Swift.Int``) only adds a spelling no chain of
#: the file starts with, which rewrites nothing.
_SWIFT_STDLIB_QUALIFIED_RE = re.compile(r"\bSwift\.([^\W\d]\w*)")


def _swift_type_names(tree: "tree_sitter.Tree", source: bytes) -> FileTypeNames:
    """What the file's imports make a type name mean, and the standard
    library's names (history: WI-palus, WI-juzom).

    Bound: a kind import of one type, ``import struct Foundation.URL``, binds
    ``URL`` to ``Foundation.URL``. A module import (``import Foundation``) binds
    no name the file writes: every public name of the module comes in, unlisted,
    so ``Date`` and ``Foundation.Date`` stay apart (a type is hashed as
    written, WI-ririg). Defaults: ``Swift`` is the standard library's module,
    whose every name a file sees unqualified, so each ``Swift.X`` the file
    writes is written ``X`` (``Swift.Int`` and ``Int`` hash alike) -- unless
    the file declares an ``X`` (then its ``Int`` is not ``Swift.Int``) or a
    type named ``Swift``. Declared: every class, struct, enum, actor, protocol
    and typealias the file declares, which keeps its name. No labels: a name
    before ``:`` in a Swift type is a dictionary's key type.
    """
    bindings = [
        (full.rsplit(".", 1)[-1], full) for full, kind in _swift_imports(tree, source)
        if kind in _SWIFT_TYPE_IMPORT_KEYWORDS
    ]
    declared = set()
    for node in iter_tree(tree.root_node):
        if node.type in ("class_declaration", "protocol_declaration", "typealias_declaration"):
            name = node.child_by_field_name("name")
            if name is not None and name.type == "type_identifier":
                declared.add(_swift_name(name, source))
    defaults: dict[str, str] = {}
    if b"Swift." in source:  # a declared ``Swift`` keeps its chains (``resolve``)
        text = source.decode("utf-8", errors="replace")
        defaults = {m.group(0): m.group(1) for m in _SWIFT_STDLIB_QUALIFIED_RE.finditer(text)}
    return file_type_names(bindings, declared=declared, defaults=defaults, labels=False)


#: A backquoted identifier that Swift also accepts without its backquotes
#: (`default`, `Type`, `run` in backquotes): the backquotes only escape a
#: keyword, so `run` backquoted and run bare are one name. A raw identifier
#: that is no identifier without them (a.b or 1st in backquotes) is not
#: matched and keeps them: no unquoted spelling of it exists.
_SWIFT_ESCAPED_IDENTIFIER_RE = re.compile(r"`([^\W\d][\w$]*)`")


def _swift_unescaped(text: str) -> str:
    """``text`` with the backquotes of each escaped identifier in it taken
    off (WI-balib): ``\\`default\\``` reads ``default``, and a dotted name
    each segment (an extension of ``Outer.\\`Type\\```). A raw identifier that
    needs its backquotes keeps them."""
    return _SWIFT_ESCAPED_IDENTIFIER_RE.sub(r"\1", text)


def _swift_name(node: "tree_sitter.Node", source: bytes) -> str:
    """The NAME an identifier node spells, backquotes of an escaped
    identifier off (:func:`_swift_unescaped`).

    ``func \\`default\\`()`` declares the method a call spells
    ``self.default()`` or ``self.\\`default\\`()``; read with ``node_text`` the
    declaration would be ``S.\\`default\\``` and only the backquoted call would
    reach it. Every place that compares a declared name with a used one -- a
    symbol's name and its owner's, a call's callee and receiver, a local
    binding and its use, a reference -- reads names through here, so the two
    sides agree whatever either writes. The stable id hashes the name read
    here too, in a symbol's own ``name`` slot and in the scope labels of
    what it encloses (a type, a callable, a property, a subscript's argument
    labels, the file's declared type names): ``func \\`run\\`()`` and ``func
    run()`` are one function, and adding backquotes that are not needed does
    not move its id. (history: WI-balib)
    """
    return _swift_unescaped(node_text(node, source))


def _find_child_by_field(node: "tree_sitter.Node", field_name: str) -> Optional["tree_sitter.Node"]:
    """Find child by field name."""
    return node.child_by_field_name(field_name)


_CLASS_KEYWORDS = frozenset({"class", "struct", "enum", "protocol"})


def _recover_class_from_error_node(
    node: "tree_sitter.Node", source: bytes,
) -> tuple[str, str] | None:
    """Try to recover a class/struct/enum/protocol name from an ERROR node.

    tree-sitter-swift fails on certain patterns (preprocessor directives like
    #if/#else/#endif, _$ identifiers, @dynamicMemberLookup) and produces ERROR
    nodes instead of proper class_declaration nodes. When this happens, the
    ERROR node still contains the keyword (class/struct/enum/protocol) and
    a simple_identifier with the type name.

    Returns (name, kind) or None if recovery isn't possible.
    """
    # Look for a class/struct/enum/protocol keyword child followed by a name
    keyword_kind: str | None = None
    for child in node.children:
        if child.type in _CLASS_KEYWORDS:
            keyword_kind = child.type
            continue
        if keyword_kind and child.type == "simple_identifier":
            name = _swift_name(child, source)
            if name:
                return (name, keyword_kind)
            return None
        # type_identifier also works (some grammar versions)
        if keyword_kind and child.type == "type_identifier":
            name = _swift_name(child, source)
            if name:
                return (name, keyword_kind)
            return None
    return None


def _extract_base_classes_swift(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract base classes/protocols from Swift type declaration.

    Swift uses the same syntax for class inheritance and protocol conformance:
        class Dog: Animal { }           -> ["Animal"]
        class Car: Vehicle, Drivable { } -> ["Vehicle", "Drivable"]
        struct Point: Equatable { }      -> ["Equatable"]

    The AST has `inheritance_specifier` nodes containing `user_type` with one
    `type_identifier` per dotted segment. A name is read WHOLE, its dotted
    qualifier kept: ``Swift.Decodable`` is ``Swift.Decodable`` (read by its
    first segment it would be ``Swift``, a module, which no reader can tell
    from a supertype), ``Outer.Inner`` is ``Outer.Inner``. Type arguments
    are not part of the name (``Base<Int>`` is ``Base``), as a reader of a
    supertype looks a declaration up by its name.
    """
    base_classes: list[str] = []

    for child in node.children:
        if child.type == "inheritance_specifier":
            user_type = find_child_by_type(child, "user_type")
            name = _swift_user_type_name(user_type, source) if user_type else ""
            if name:
                base_classes.append(name)

    return base_classes


def _swift_type_meta(node: "tree_sitter.Node", source: bytes) -> Optional[dict[str, Any]]:
    """A type declaration's meta: its supertypes as its own clause writes
    them (``base_classes``; an extension's are joined later,
    :func:`_swift_state_extension_conformances`) and its attributes
    (``decorators``, :func:`_swift_attributes`: ``@DependencyClient``,
    ``@MainActor``, ``@available``), each when it has any. A macro
    attribute may add members the source does not write, initializers among
    them, so a reader that must know every initializer of a type reads it."""
    base_classes = _extract_base_classes_swift(node, source)
    attributes = _swift_attributes(node, source)
    meta: dict[str, Any] = {
        **({"base_classes": base_classes} if base_classes else {}),
        **({"decorators": attributes} if attributes else {}),
    }
    return meta or None


def _swift_user_type_name(user_type: "tree_sitter.Node", source: bytes) -> str:
    """The name a ``user_type`` writes, every dotted segment kept and its type
    arguments left out (``Swift.Decodable``, ``Outer.Inner`` for
    ``Outer<X>.Inner``), or ``""``: a supertype in an inheritance clause and
    the type an ``extension`` names are read alike."""
    return ".".join(
        _swift_name(part, source)
        for part in user_type.children if part.type == "type_identifier"
    )


class _SwiftExtension(NamedTuple):
    """An ``extension`` that writes conformances: its file, the type name it
    writes (:func:`_swift_user_type_name`) and the names in its inheritance
    clause (:func:`_extract_base_classes_swift`)."""

    path: str
    name: str
    conformances: list[str]


def _swift_extensions(tree_root: "tree_sitter.Node", source: bytes, path: str) -> list[_SwiftExtension]:
    """Every ``extension`` of the file at ``path`` that writes a conformance,
    in source order. A conditional one (``where Element: Decodable``) is
    listed like any other: which instantiations it holds for is not read."""
    found: list[_SwiftExtension] = []
    if b"extension" not in source:
        return found
    for node in iter_tree(tree_root):
        if node.type != "class_declaration":
            continue
        kind = node.child_by_field_name("declaration_kind")
        named = node.child_by_field_name("name")
        if kind is None or kind.type != "extension" or named is None:
            continue
        conformances = _extract_base_classes_swift(node, source)
        name = _swift_user_type_name(named, source) if named.type == "user_type" else ""
        if conformances and name:
            found.append(_SwiftExtension(path, name, conformances))
    return found


def _swift_extended_type(
    extension: _SwiftExtension,
    type_decls: dict[str, list[Symbol]],
    local_types: set[str],
    typealiases: set[str],
    module_of: Callable[[str], str],
    file_imports: dict[str, set[str]],
    modules: set[str],
) -> Optional[Symbol]:
    """The ONE type of the run an ``extension`` extends, or ``None``.

    A type answers the extension's written name when its chain of types
    (:func:`_swift_type_chain`, no module) is that name, or, the name's first
    segment being a module of the tree (``extension Alamofire.HTTPHeaders``),
    the rest of the name in that module; and the extension can see it
    (:func:`_swift_sees`: the extension's own module, or a module its file
    imports; never because the TYPE's file imports the extension's module). A top-level ``extension Result`` is therefore not answered by a
    nested ``PathMonitor.Result``: Swift resolves the name at file scope. A
    local type is answered by nothing (no extension reaches into a body).
    None when no type answers (an extension of a library type, which no
    symbol of the run carries), when several do (namesakes in two visible
    modules, a type declared twice under ``#if``), when the name is also a
    typealias of the run (the type it stands for is not read), or when the
    one that answers is a protocol, whose extension writes no conformance."""
    written = extension.name
    if written.rsplit(".", 1)[-1] in typealiases:
        return None
    spellings: set[tuple[Optional[str], str]] = {(None, written)}
    head, _, rest = written.partition(".")
    if rest and head in modules:
        spellings.add((head, rest))
    answers = [
        decl for decl in type_decls.get(written.rsplit(".", 1)[-1], ())
        if decl.id not in local_types
        and any(
            _swift_type_chain(decl, module_of) == chain
            and (module is None or module_of(decl.path) == module)
            for module, chain in spellings
        )
        and _swift_sees(extension.path, decl.path, module_of, file_imports)
    ]
    if len(answers) != 1 or answers[0].kind == "protocol":
        return None
    return answers[0]


def _swift_state_extension_conformances(
    extensions: list[_SwiftExtension],
    type_decls: dict[str, list[Symbol]],
    local_types: set[str],
    typealiases: set[str],
    module_of: Callable[[str], str],
    file_imports: dict[str, set[str]],
    modules: set[str],
) -> None:
    """Join each extension's conformances to the ``base_classes`` of the one
    type it extends (:func:`_swift_extended_type`): after the declaration's
    own entries, in the order the extensions are read, each name once. A
    conformance is a conformance wherever it is written, so every reader of
    ``base_classes`` (the inheritance linker, the shared pass's ancestors,
    the analyzer's own ancestor walk, framework ``base_class:`` rows) sees
    it. The inheritance edge drawn from such an entry carries the type's
    declaration line, not the extension's."""
    for extension in extensions:
        target = _swift_extended_type(
            extension, type_decls, local_types, typealiases, module_of, file_imports, modules,
        )
        if target is None:
            continue
        bases = list((target.meta or {}).get("base_classes") or [])
        for name in extension.conformances:
            if name not in bases:
                bases.append(name)
        target.meta = {**(target.meta or {}), "base_classes": bases}


def _subscript_name(node: "tree_sitter.Node", source: bytes) -> str:
    """A subscript's name by its ARGUMENT LABELS, as Swift names it:
    ``subscript(key:)`` for ``subscript(key k: K)``, ``subscript(_:)`` for
    ``subscript(i: Int)`` and ``subscript(_ i: Int)``.

    A subscript parameter takes no argument label unless it writes two names
    (``key k``): ``s[0]`` calls ``subscript(i: Int)``, ``s[key: "a"]`` calls
    ``subscript(key k: String)``. The one name of an unlabelled parameter is
    the internal name, which no caller writes, so it is not the subscript's
    name, and renaming ``i`` does not move its id. The name is the symbol's,
    its stable id's and the scope label of what it declares. (history:
    WI-sorir)
    """
    labels: list[str] = []
    for child in node.children:
        if child.type == "parameter":
            ids = [c for c in child.children if c.type == "simple_identifier"]
            label = _swift_hashed_label(_swift_name(ids[0], source)) if len(ids) > 1 else None
            labels.append(f"{label or '_'}:")
    if labels:
        return f"subscript({''.join(labels)})"
    return "subscript()"  # pragma: no cover - subscripts always have params


def _extract_subscript_signature(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """Extract signature from a subscript_declaration node.

    Returns a signature like ``(index: Int) -> JSON``; the shape and the type
    texts are :func:`_swift_callable_signature`'s.
    """
    return _swift_callable_signature(node, source)


#: Comments the grammar may attach inside a type's span; never part of it.
_SWIFT_COMMENT_NODES = frozenset({"comment", "multiline_comment"})

#: What follows a declaration's return type and is not part of it: the body,
#: a ``where`` clause, a protocol property's ``{ get }``, a default value.
_SWIFT_TYPE_TAIL_STOP = frozenset({
    "function_body", "type_constraints", "computed_property",
    "protocol_property_requirements", "{", ";", "=", "ERROR",
})


def _swift_span_text(nodes: "list[tree_sitter.Node]", source: bytes) -> Optional[str]:
    """The source text from the first to the last of ``nodes``, comments
    excluded at either end; ``None`` for none. One node gives exactly its
    ``node_text``."""
    kept = [n for n in nodes if n.type not in _SWIFT_COMMENT_NODES]
    if not kept:  # pragma: no cover - defensive: a ``:`` / ``->`` the grammar left with no type
        return None
    return source[kept[0].start_byte:kept[-1].end_byte].decode("utf-8", errors="replace")


def _swift_parameter_type_text(param: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """A parameter's type as written: everything after its ``:``.

    That is the type node AND what the grammar keeps beside it -- a
    parameter modifier (``inout``, ``borrowing``, ``consuming``,
    ``@escaping``, ``@autoclosure``), a type attribute (``@Sendable``), and
    the ``...`` of a variadic or the ``!`` of an implicitly unwrapped
    optional. A default value is not in the parameter node. Reading only a
    fixed list of type node kinds instead loses ``inout``, ``...`` and
    ``!``, and drops a parameter typed ``some P``, ``any P``, ``A & B``,
    ``repeat each T`` or ``~Copyable`` from the signature.
    """
    kids = param.children
    colon = next((i for i, c in enumerate(kids) if c.type == ":"), None)
    if colon is None:  # pragma: no cover - defensive: a declaration's parameter has a type
        return None
    return _swift_span_text(kids[colon + 1:], source)


def _swift_return_type_text(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The return type after ``->`` as written (``some View``, ``any P``,
    ``A & B``, an ``!``), up to the body or ``where`` clause."""
    kids = node.children
    arrow = next((i for i, c in enumerate(kids) if c.type == "->"), None)
    if arrow is None:
        return None
    tail: "list[tree_sitter.Node]" = []
    for child in kids[arrow + 1:]:
        if child.type in _SWIFT_TYPE_TAIL_STOP:
            break
        tail.append(child)
    return _swift_span_text(tail, source)


def _swift_annotation_type_text(
    type_ann: "tree_sitter.Node | None", source: bytes,
) -> Optional[str]:
    """A ``type_annotation``'s type as written (``: some View`` -> ``some View``,
    ``: Int!`` -> ``Int!``, ``: @Sendable () -> Void`` whole)."""
    if type_ann is None:
        return None
    return _swift_span_text([c for c in type_ann.children if c.type != ":"], source)


def _swift_callable_signature(node: "tree_sitter.Node", source: bytes) -> str:
    """``(label: Type, ...) -> Return`` for a function, init, subscript or
    protocol requirement: each parameter's first identifier (its argument
    label, or its name when it has none) and its type as written, and the
    return type as written. A parameter with no type is left out."""
    params: list[str] = []
    for child in node.children:
        if child.type != "parameter":
            continue
        name_node = find_child_by_type(child, "simple_identifier")
        param_type = _swift_parameter_type_text(child, source)
        if name_node is not None and param_type:
            params.append(f"{node_text(name_node, source)}: {param_type}")
    signature = f"({', '.join(params)})"
    return_type = _swift_return_type_text(node, source)
    if return_type:
        signature += f" -> {return_type}"
    return signature


# Node types whose DIRECT ``property_declaration`` children are stored properties
# of a type body (struct/class/actor/extension -> ``class_body``; enum ->
# ``enum_class_body``). A binding whose direct parent is anything else — most
# importantly ``statements`` (a method/init/closure body) — is a LOCAL, not a
# field. Keying field-eligibility off this direct parent (rather than merely
# "has some enclosing type") is what distinguishes a stored property from a
# method-local ``let``/``var``, which also parses as ``property_declaration`` and
# also has an enclosing type (INV-lanaz).
_STORED_PROPERTY_BODY_TYPES = frozenset({"class_body", "enum_class_body"})


def _get_enclosing_type(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Walk up the tree to find the enclosing type name.

    tree-sitter-swift models struct/class/enum/actor AND ``extension`` all as
    ``class_declaration``. Read the grammar's ``name`` field rather than
    scanning direct children for a ``type_identifier``: an ``extension``'s
    extended type is wrapped in a ``user_type`` node, so a direct-child
    ``type_identifier`` search returns None, which would demote every
    extension member to a bare file-level symbol (method->function, and
    names/qualified-names without their ``Type.`` prefix). The ``name`` field
    points at the right node for both plain types and extensions (WI-kudir).
    """
    current = node.parent
    while current is not None:
        if current.type in ("class_declaration", "protocol_declaration"):
            name_node = current.child_by_field_name("name")
            if name_node:
                return _swift_name(name_node, source)
        current = current.parent
    return None  # pragma: no cover - defensive


def _get_swift_type_ancestors(
    node: "tree_sitter.Node", source: bytes
) -> list[str]:
    """Walk up the tree collecting all enclosing class/struct/enum/protocol names.

    Returns the chain from outermost to innermost (excluding the current
    node itself).
    """
    chain: list[str] = []
    current = node.parent
    while current is not None:
        if current.type in ("class_declaration", "protocol_declaration"):
            # ``name`` field (not a direct ``type_identifier`` scan) so that
            # ``extension T``'s user_type-wrapped name resolves (WI-kudir).
            name_node = current.child_by_field_name("name")
            if name_node:
                chain.append(_swift_name(name_node, source))
        current = current.parent
    return list(reversed(chain))


#: Type declarations whose name opens a scope a Swift stable_id hashes (not
#: ``_SWIFT_SCOPE_NODES``, the type bodies a field/variable is classified by).
#: tree-sitter-swift models class/struct/enum/actor and ``extension`` all as
#: ``class_declaration``.
_SWIFT_ID_TYPE_SCOPE_NODES = frozenset({"class_declaration", "protocol_declaration"})

#: The accessor bodies that label a scope, by the word they are labelled
#: with. A getter -- ``get { }`` or a shorthand body -- adds nothing: it is
#: the property's only accessor when there is one, and writing ``get { }``
#: around a shorthand body is layout, not a new scope.
_SWIFT_ACCESSOR_LABELS: dict[str, str] = {
    "computed_setter": "set", "computed_modify": "_modify",
    "willset_clause": "willSet", "didset_clause": "didSet",
}


def _swift_callable_hashed(
    node: "tree_sitter.Node", source: bytes,
) -> tuple[Optional[str], str]:
    """What a ``func``, ``init``, ``deinit`` or ``subscript`` declaration's
    typed stable_id hashes beside its name and scope: its normalized
    signature (``None`` when the signature text does not normalize) and its
    ``decorators`` (:func:`_swift_member_decorators`).

    Argument labels are in the signature of a function that is not an
    operator and of an ``init`` (``normalize_swift_signature(labels=True)``),
    not of a subscript or an operator. The one reader for the symbol's own id
    and for its label in the scope chain of what it declares
    (:func:`_swift_callable_label`), so the two cannot disagree.
    """
    labels = node.type == "init_declaration" or (
        node.type == "function_declaration" and not _swift_is_operator(node)
    )
    hashed = normalize_with_type_parameters(
        normalize_swift_signature, _swift_callable_signature(node, source), node, source,
        labels=labels,
    )
    return hashed, _swift_member_decorators(node)


def _swift_callable_label(node: "tree_sitter.Node", source: bytes) -> str:
    """A callable's label in the scope chain (:func:`_swift_scope`): its name
    and what its own id hashes beside it (:func:`_swift_callable_hashed`),
    canonically spaced (``layout_free``), its decorators and ``async``
    first, as :func:`~hypergumbo_lang_mainstream.py.python_callable_label`
    writes them: ``f(from:Int)Int``, ``init(a:Int)``, ``static g``,
    ``async f``, ``subscript(_:)(Int)Int``. Swift overloads ``func f()`` with
    ``func f() async``, whose own ids differ by ``async``, so their labels
    differ by it too and what they declare does not tie.

    A name alone is shared by two ``init``s of a type, two overloads, a
    ``static`` and an instance ``func``, and two subscripts; labelled by name
    alone, the declarations local to them would tie. A callable whose hashed
    text is ``()`` with no decorator -- ``func f()``, ``init()``, ``deinit``
    -- keeps its bare name; a name followed by ``(`` is never a bare name, so
    the two spellings cannot meet. (history: WI-lijuv, WI-podor)
    """
    if node.type == "init_declaration":
        name = "init"
    elif node.type == "deinit_declaration":
        name = "deinit"
    elif node.type == "subscript_declaration":
        name = _subscript_name(node, source)
    else:
        name_node = node.child_by_field_name("name")
        name = _swift_name(name_node, source) if name_node is not None else ""
    hashed, decorators = _swift_callable_hashed(node, source)
    text = layout_free(hashed or "", separators=True)
    label = name if text in ("", "()") else name + text
    words = [decorators] if decorators else []
    if declares_async(node):
        words.append("async")
    return " ".join((*words, label))


def _swift_property_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """A ``property_declaration``'s label in the scope chain: its (first)
    bound name, ``static`` first for a type property; ``None`` for a pattern
    that binds no single name (``let (a, b) = ...``). A computed property's
    body, an observer, and an initialiser closure are code the property owns,
    so what they declare is scoped by it (without it, two computed
    properties' local ``func calc`` would tie, as would the locals of two
    closures bound to ``let a`` and ``let b``).
    """
    pat = find_child_by_type(node, "pattern")
    id_node = find_child_by_type(pat, "simple_identifier") if pat is not None else None
    if id_node is None:
        return None
    decorators = _swift_member_decorators(node)
    name = _swift_name(id_node, source)
    return f"{decorators} {name}" if decorators else name


def _swift_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The labels of the declarations enclosing ``node``, outermost first:
    what every Swift stable_id hashes beside the symbol's own name
    (INV-fabih).

    The full chain is needed because a nearest-owner name (``Inner.go``) is
    shared by two nested ``class Inner`` in ``A`` and ``B``, a bare type name
    by every same-named type, and a type-only chain by two function-local
    ``struct Inner``. The emitted ``qualified_name`` is the module and the
    type chain (:func:`_make_swift_qualified_name`), and no stable id reads
    it. An ``init`` / ``deinit`` hashes this
    chain too (:func:`_swift_lifecycle_symbol`).

    Every declaration that owns code is a label, by what identifies it among
    its siblings: a type by its name; a ``func``, ``init``, ``deinit`` or
    ``subscript`` by :func:`_swift_callable_label` (name, hashed signature,
    ``static``); a property by :func:`_swift_property_label`; a setter /
    ``_modify`` / ``willSet`` / ``didSet`` by its word. With only types and
    ``func`` names as labels, a local function's scope would be its TYPE
    when it sits in an ``init``, an accessor or a subscript, and two
    same-named locals of two inits, two overloads, two properties or a
    getter and a setter would tie. A branch arm is labelled by its keyword
    (:func:`_swift_arm_label`: ``if``, ``else``, ``guard``, ``do``,
    ``catch``). A closure has no name and adds nothing: two same-named
    locals of two unbound closures, or of two arms with one keyword in one
    body, still share a chain (split by occurrence order).

    An extension with a ``where`` clause is labelled by the extended type's
    name followed by the clause (:func:`_swift_extension_clause`), each name
    written through the file's imports (:func:`_swift_type_names`):
    ``extension Array where Element: P`` and the same extension with
    ``Element: Q`` may each declare an ``f()``, and the two are different
    functions, which a name-only label would make tie. An extension without
    a clause is labelled by the bare name.

    The ``#if`` branches enclosing a declaration are in the chain too
    (:func:`_swift_branches`), at the level they open in, so ``#if os(iOS)
    func f()`` and ``#else func f()`` in one type do not tie. A declaration
    outside every ``#if`` gets no branch label. (history: WI-podor, WI-lijuv,
    WI-lonoh, WI-kosug)
    """
    def label(n: "tree_sitter.Node") -> Optional[str]:
        arm = _swift_arm_label(n)
        if arm is not None:
            return arm
        if n.type in _SWIFT_CALLABLE_DECL_NODES:
            return _swift_callable_label(n, source)
        if n.type == "property_declaration":
            return _swift_property_label(n, source)
        if n.type in _SWIFT_ACCESSOR_LABELS:
            return _SWIFT_ACCESSOR_LABELS[n.type]
        if n.type not in _SWIFT_ID_TYPE_SCOPE_NODES:
            return None
        name_node = n.child_by_field_name("name")
        name = (
            canonical_type_names(_swift_name(name_node, source))
            if name_node is not None else None
        )
        clause = canonical_type_names(_swift_extension_clause(n, source) or "")
        return f"{name} {clause}" if name is not None and clause else name
    # ancestor_labels' walk, with each level's #if branches (innermost
    # last) placed after the label of the node that holds the directives.
    labels: list[str] = []
    child, current = node, node.parent
    while current is not None:
        labels.extend(reversed(_swift_branches(child, current, source)))
        own = label(current)
        if own is not None:
            labels.append(own)
        child, current = current, current.parent
    labels.reverse()
    return labels


#: The statements that make a body a branch ARM, by the keyword that labels
#: it. An ``if``'s arms are told apart by position (:func:`_swift_arm_label`).
#: (history: WI-lijuv)
_SWIFT_ARM_KEYWORDS: dict[str, str] = {
    "guard_statement": "guard", "do_statement": "do", "catch_block": "catch",
}


def _swift_arm_label(node: "tree_sitter.Node") -> Optional[str]:
    """The scope label of a branch arm, by its KEYWORD only, or ``None``.

    ``if a { struct L {} } else { struct L {} }`` declares two types, and so
    do two ``do { }`` / ``catch { }`` bodies; with no label between them and
    the function they sit in, they would tie. A body
    (``statements``) is labelled by the statement that owns it: an ``if``'s
    by ``if`` before its ``else`` and ``else`` after it, a ``guard``'s by
    ``guard``, a ``do``'s by ``do``, a ``catch`` clause's by ``catch``; and an
    ``if`` that is another's ``else if`` by ``else``. So the arms of ``if a
    {} else if b {} else {}`` are ``if``, ``else if`` and ``else else``.

    Never the condition text or an ordinal (ADR-0035): editing a condition
    or adding an arm moves nothing, and two arms with one keyword in one
    scope (two ``do`` blocks) still tie, an accepted limit. A closure, a
    loop body and a ``switch`` case are not arms here. (history: WI-lijuv)
    """
    parent = node.parent
    if parent is None:
        return None
    if node.type == "statements":
        if parent.type == "if_statement":
            after_else = any(
                c.type == "else" and c.end_byte <= node.start_byte for c in parent.children
            )
            return "else" if after_else else "if"
        return _SWIFT_ARM_KEYWORDS.get(parent.type)
    if node.type == "if_statement" and parent.type == "if_statement":
        return "else"
    return None


def _swift_branches(
    child: "tree_sitter.Node", parent: "tree_sitter.Node", source: bytes,
) -> list[str]:
    """The ``#if`` branches open at ``child`` among ``parent``'s children,
    outermost first (WI-kosug).

    tree-sitter-swift parses ``#if`` / ``#elseif`` / ``#else`` / ``#endif``
    as ``directive`` siblings of the declarations they enclose, so the open
    branches are read by walking the earlier siblings. A branch is named by
    its chain's ``#if`` condition and, after the first, its own:
    ``#if os(iOS)``, ``#if os(iOS) #elseif os(macOS)``, ``#if os(iOS)
    #else``; each condition in canonical spacing (``layout_free``), as
    written (not evaluated). Adding or removing another ``#elseif`` branch
    leaves a branch's name alone. A stray ``#elseif`` / ``#else`` /
    ``#endif`` with no open ``#if`` (error recovery) is ignored.
    """
    if not any(c.type == "directive" for c in parent.children):
        return []
    stack: list[tuple[str, str]] = []  # (the chain's "#if X", the open branch)
    for sibling in parent.children:
        if sibling.start_byte >= child.start_byte:
            break
        if sibling.type != "directive" or sibling.child_count == 0:
            continue
        keyword = sibling.children[0]
        condition = layout_free(source[keyword.end_byte:sibling.end_byte].decode("utf-8", "replace"))
        if keyword.type == "#if":
            head = f"#if {condition}"
            stack.append((head, head))
        elif not stack:
            continue
        elif keyword.type == "#elseif":
            stack[-1] = (stack[-1][0], f"{stack[-1][0]} #elseif {condition}")
        elif keyword.type == "#else":
            stack[-1] = (stack[-1][0], f"{stack[-1][0]} #else")
        elif keyword.type == "#endif":
            stack.pop()
    return [branch for _head, branch in stack]


def _swift_extension_clause(decl: "tree_sitter.Node", source: bytes) -> str:
    """The ``where`` clause of an ``extension`` declaration, whitespace-collapsed,
    or ``""`` (no clause, or not an extension).

    Read with :func:`declared_type_parameters`, the reader of a declaration's
    own clause (WI-bubak). An extension declares no type parameters, so the
    names in its clause are the extended type's and are kept as written:
    ``where Key: P`` and ``where Value: P`` constrain different parameters. A
    type's own declaration is not read here: a ``struct`` cannot be declared
    twice, so its clause separates nothing, and hashing it would move every
    member of every generic type. ``extension Array<Int>`` needs nothing: the
    type arguments are part of the extension's name text.
    """
    kind = decl.child_by_field_name("declaration_kind")
    if kind is None or kind.type != "extension":
        return ""
    return declared_type_parameters(decl, source)[1]


def _swift_chain(node: "tree_sitter.Node", source: bytes, name: str) -> str:
    """``name`` qualified by :func:`_swift_scope` (``A.Inner.go``)."""
    return ".".join((*_swift_scope(node, source), name))


def _make_swift_qualified_name(
    ancestors: list[str], name: str
) -> str:
    """Build a Swift qualified name within its module: ``Type1.Type2.symbol_name``.

    Swift writes no module in the source (it is the build target), so this is
    the type-ancestor chain plus the symbol name; the module the file belongs
    to (:class:`_SwiftModules`) is put in front by
    :func:`_extract_symbols_from_file`.
    """
    sep = separator_for_language("swift")  # "."
    parts: list[str] = list(ancestors)
    parts.append(name)
    return sep.join(parts)


#: WI-sogof: the declarations whose BODY is a call's source -- each has a
#: symbol of its own, found by position.
_SWIFT_CALLABLE_DECL_NODES: frozenset[str] = frozenset({
    "function_declaration", "subscript_declaration",
    "init_declaration", "deinit_declaration",
})

#: ... and the accessor bodies a ``property_declaration`` owns: a computed
#: property's getter / setter, and a stored property's ``willSet`` / ``didSet``.
#: The PROPERTY is the source, but only through these: a call in a stored
#: property's initialiser is not in either and stays on the type (INV-bamij).
_SWIFT_PROPERTY_BODY_NODES: frozenset[str] = frozenset({
    "computed_property", "willset_didset_block",
})


def _get_enclosing_function(
    node: "tree_sitter.Node",
    source: bytes,
    decl_index: SymbolsAt,
) -> Optional[Symbol]:
    """The function, initialiser, deinitialiser, subscript or property accessor
    whose declaration contains ``node``.

    Keyed by the declaration's POSITION, not its name: every overload of a
    method shares its qualified name (Alamofire's ``Session.webSocketRequest``,
    ``HTTPHeaders.add``), so a name key would anchor a call to an overload
    that does not contain it (INV-midag). A declaration with no symbol is
    walked past. An ``init`` / ``deinit`` and a stored property's
    ``willSet`` / ``didSet`` observers count, so their calls are not credited
    to the enclosing type (WI-sogof).
    """
    current = node.parent
    while current is not None:
        decl = None
        if current.type in _SWIFT_CALLABLE_DECL_NODES:
            decl = current
        elif (
            current.type in _SWIFT_PROPERTY_BODY_NODES
            and current.parent is not None
            and current.parent.type == "property_declaration"
        ):
            decl = current.parent
        sym = symbol_declared_by(decl, decl_index) if decl is not None else None
        if sym is not None:
            return sym
        current = current.parent
    return None  # pragma: no cover - defensive


def _swift_bare_type(text: str) -> str | None:
    """``FileManager`` for ``FileManager``, ``FileManager?``, ``Result<T, E>``; ``None`` otherwise.

    WI-higob. The registry's VALUE must be the receiver-typing name the
    catalogue keys by, so an optional is unwrapped and generic arguments are
    dropped; a collection, tuple or function type is not a receiver type
    the catalogue knows and yields ``None``.
    """
    t = text.strip().rstrip("?!").strip()
    if "<" in t:
        t = t.split("<", 1)[0]
    if not t or not _swift_is_type_spelling(t) or any(c in t for c in "[]()-> ,"):
        return None
    return t


def _swift_metatype(written: str | None) -> str | None:
    """``Box`` for a metatype ``Box.Type`` (``Box.Type?``, ``any P.Type``),
    the type a value of it IS: a call on it is a call on that type, never on
    a value of it. ``None`` for any other spelling."""
    text = (written or "").strip().rstrip("?!").strip()
    if text.startswith("any "):
        text = text[4:].strip()
    if not text.endswith(".Type"):
        return None
    return text[: -len(".Type")] or None


def _swift_is_type_spelling(name: str) -> bool:
    """Is ``name`` spelled like a TYPE (``FileManager``, ``_URLEncodedFormDecoder``)?

    WI-hojib. Swift spells types capitalised and values lowercase, and a leading
    underscore marks an implementation-private name of EITHER kind: hummingbird's
    ``_URLEncodedFormDecoder`` is a type, Kingfisher's ``_config`` a value, so the
    underscore is skipped: read by its first character alone, an underscored name
    would be neither -- a constructor ``_URLEncodedFormDecoder(...)`` would type
    nothing, and a value head ``_storage.p.m()`` would not be recognised as a
    value chain. This is the one rule;
    :func:`_swift_is_value_spelling` is its counterpart.
    """
    return name.lstrip("_")[:1].isupper()


def _swift_is_value_spelling(name: str) -> bool:
    """Is ``name`` spelled like a VALUE (``session``, ``_config``)? See
    :func:`_swift_is_type_spelling`."""
    return name.lstrip("_")[:1].islower()


#: WI-hojib: a literal's DEFAULT type -- what it evaluates to with no contextual
#: type, which is the case for an unannotated binding (``var rfc1123 = ""``) and
#: for a literal receiver (``"x".write(toFile:...)``). A collection literal is not
#: here: ``_swift_bare_type`` refuses collections as receiver types, and ``nil``
#: and a regex literal name no catalogue receiver.
_SWIFT_LITERAL_TYPES: dict[str, str] = {
    "line_string_literal": "String",
    "multi_line_string_literal": "String",
    "raw_string_literal": "String",
    "integer_literal": "Int",
    "hex_literal": "Int",
    "oct_literal": "Int",
    "bin_literal": "Int",
    "real_literal": "Double",
    "boolean_literal": "Bool",
}


def _swift_type_parameter_names(
    node: "tree_sitter.Node", source: bytes,
) -> set[str]:
    """The generic parameter names in scope at a declaration.

    WI-higob. ``func map<U>(...) -> U`` returns a name that is a type only
    INSIDE the declaration; at a call site it names nothing, so registering it
    puts a meaningless module in the slot. Every enclosing node's own
    ``type_parameters`` is read, whatever declares them: a function, an
    init, a type, a protocol REQUIREMENT (``protocol_function_declaration``:
    swift-nio's ``Selectable.withUnsafeHandle<T>`` returns ``T``), a
    subscript, a typealias. The constraint in ``<V: Codable>`` is
    nested under a ``user_type`` rather than being a direct child, so reading
    the first ``type_identifier`` of each ``type_parameter`` takes the parameter
    name and never its bound.
    """
    names: set[str] = set()
    cur: "tree_sitter.Node | None" = node
    while cur is not None:
        params = find_child_by_type(cur, "type_parameters")
        if params is not None:
            for tp in params.children:
                if tp.type == "type_parameter":
                    ident = find_child_by_type(tp, "type_identifier")
                    if ident is not None:
                        names.add(node_text(ident, source))
        if cur.type == "protocol_declaration":
            # WI-hojib: a protocol's ``associatedtype`` is its generic parameter
            # (hummingbird's ``associatedtype Responder: HTTPResponder`` then
            # ``var responder: Responder { get }``): a conformer binds it.
            body = find_child_by_type(cur, "protocol_body")
            for decl in (body.children if body is not None else []):
                if decl.type == "associatedtype_declaration":
                    ident = find_child_by_type(decl, "type_identifier")
                    if ident is not None:
                        names.add(node_text(ident, source))
        cur = cur.parent
    return names


def _swift_return_type_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """The bare declared return type of a ``function_declaration``, or ``None``.

    WI-higob. Mirrors :func:`_extract_swift_signature`'s
    walk -- the type node after the parameter list's closing paren -- but
    keeps only what :func:`_swift_bare_type` admits, so the registry never
    carries ``[String]`` or ``() -> Void`` as a receiver type.

    Two spellings name a type only from INSIDE the declaration, and taken
    literally would put a meaningless module in the slot when a chained
    receiver reads this registry: ``Self`` (every fluent ``-> Self`` builder,
    common on Alamofire) resolves to the enclosing type, which is what it
    means; a generic PARAMETER resolves to nothing and is refused.
    """
    found_closing_paren = False
    for child in node.children:
        if child.type == ")":
            found_closing_paren = True
        elif found_closing_paren and child.type in ("user_type", "optional_type"):
            name = _swift_bare_type(node_text(child, source))
            if name == "Self":
                return _get_enclosing_type(node, source)
            if name is not None and name in _swift_type_parameter_names(node, source):
                return None
            return name
    return None

def _swift_member_declaration(node: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """The type declaration ``node`` is a MEMBER of, or ``None``.

    The first ``class_declaration`` (class / struct / enum / actor / extension)
    or ``protocol_declaration`` up the parent chain, provided no callable body
    (``_SWIFT_SCOPE_NODES``) and no ERROR node comes first. Every callable body
    stops the walk, not only ``function_declaration``: a ``let`` inside an
    ``init``, a closure or an accessor is a local, never a FIELD of the
    enclosing type (WI-tagir). Error recovery re-parents declarations
    arbitrarily (INV-bisok), so a chain through an ERROR is not trusted either.
    """
    cur = node.parent
    while cur is not None:
        if cur.type in _SWIFT_SCOPE_NODES or cur.type == "ERROR":
            return None
        if cur.type in ("class_declaration", "protocol_declaration"):
            return cur
        cur = cur.parent
    return None


def _swift_member_type(
    node: "tree_sitter.Node", source: bytes, vtype: str | None,
) -> str | None:
    """A member's type as a TYPE, or ``None`` when it is a generic parameter.

    WI-hojib. ``class Box<T> { var value: T }`` declares ``value`` of whatever
    ``T`` is bound to at the use; ``T`` names no type, and registering it would
    put ``T`` in the module slot when a member chain (``box.value.m()``) reads
    the member. The same refusal ``_swift_return_type_name`` makes for a return
    type. A parameter of an EXTERNAL generic type an extension adds members to
    (``extension Result { var success: Success? }``) is not declared in the
    file and is not caught here.
    """
    if vtype is None:
        return None
    bare = vtype.split("<", 1)[0].rstrip("?!")
    return None if bare in _swift_type_parameter_names(node, source) else vtype


def _register_swift_field_type(
    node: "tree_sitter.Node", source: bytes, analysis: FileAnalysis,
) -> None:
    """Record a typed MEMBER property in ``analysis.class_field_types``.

    WI-higob. A ``property_declaration`` that is a member of a
    ``class_declaration`` (class / struct / enum / extension) is registered
    with its declared, constructed or singleton type (``_extract_var_type``)
    under the type's name, so a method in ANOTHER file -- an extension, a
    subclass -- can type a bare ``session`` receiver through the base
    aggregation (``_field_type_registry``). Membership is
    :func:`_swift_member_declaration`'s.

    WI-tagir: a protocol's property requirement (``protocol_property_declaration``,
    ``var identifier: String { get }``) is a member of the protocol, and so of
    every conformer through the base walk -- a protocol extension's bare
    ``identifier`` is that requirement, never a same-named property of some
    other type in the file. WI-hojib: a generic parameter is not a type
    (:func:`_swift_member_type`).
    """
    decl = _swift_member_declaration(node)
    name_node = decl.child_by_field_name("name") if decl is not None else None
    if name_node is None:
        return
    owner = _swift_name(name_node, source)
    vname, vtype = _extract_var_type(node, source)
    vtype = _swift_member_type(node, source, vtype)
    if vname and vtype:
        analysis.class_field_types.setdefault(owner, {}).setdefault(vname, vtype)


def _swift_parameter_labels(
    node: "tree_sitter.Node", source: bytes,
) -> list[str | None]:
    """The ARGUMENT LABELS a declaration requires, in order.

    INV-fatap. A Swift parameter carries an external label and an internal name:
    ``removeItem(atPath p: String)`` is called ``removeItem(atPath:)``. The label
    is the FIRST ``simple_identifier`` of the ``parameter`` node -- the only one
    when the two coincide (``plain(x: Int)``) -- and ``_`` means the argument is
    passed with no label at all, recorded as ``None`` so it compares equal to a
    call that omits one.
    """
    labels: list[str | None] = []
    for child in node.children:
        if child.type == "parameter":
            ids = [c for c in child.children if c.type == "simple_identifier"]
            label = _swift_name(ids[0], source) if ids else None
            labels.append(None if label == "_" else label)
    return labels


def _is_subscript(call: "tree_sitter.Node", source: bytes) -> bool:
    """Whether this ``call_expression`` is a subscript: tree-sitter-swift
    gives ``xs[0]`` and ``r.headers["age"]`` the same node as a call, the
    bracket being the only difference (WI-dimad)."""
    suffix = find_child_by_type(call, "call_suffix")
    args = find_child_by_type(suffix, "value_arguments") if suffix is not None else None
    return args is not None and source[args.start_byte:args.start_byte + 1] == b"["


def _swift_split_call_head(
    call: "tree_sitter.Node", source: bytes,
) -> "tree_sitter.Node | None":
    """The call a trailing-closure WRAPPER completes, or ``None``.

    tree-sitter-swift gives ``T(a: 1) { ... }`` as ONE ``call_expression``
    (callee, then a ``call_suffix`` holding the arguments and the closures) in
    a statement, a ``return`` or an argument, but as TWO when it initialises a
    ``let`` / ``var`` in a body: an inner ``T(a: 1)`` and an outer
    ``call_expression`` whose ``call_suffix`` holds only the trailing
    closures; a ``try`` / ``await`` in front lands between them
    (``call(try(call T(a)), {..})``). Swift has one call there: a closure
    written after a call's parentheses is that call's trailing closure, and
    calling a call's RESULT takes parentheses (``f(a)(b)``), so the outer
    node is the call and the inner one is its callee and parenthesised
    arguments.

    The shape, read off the grammar's nodes and nothing else: the outer
    ``call_suffix`` holds a closure and no parenthesised arguments, and the
    call's first child, under any ``try`` / ``await``, is a
    ``call_expression`` that is not a subscript. Every reader of a call's callee, receiver and arguments
    (:func:`_swift_call_head`) reads the head through the outer node, and the
    call walk skips the head itself (:func:`_swift_is_split_call_head`), so
    the call is read once, with all its arguments.
    """
    suffix = find_child_by_type(call, "call_suffix")
    if (
        suffix is None
        or find_child_by_type(suffix, "value_arguments") is not None
        or find_child_by_type(suffix, "lambda_literal") is None
    ):
        return None
    first = call.children[0]
    while first.type in ("try_expression", "await_expression"):
        if not first.named_children:
            # ``await = } { }``: error recovery leaves the operand out.
            return None
        first = first.named_children[-1]
    generic = _swift_generic_comparison_call(first, source)
    if generic is not None:
        first = generic[0]  # ``T<X>.f(a) { .. }``
    if first.type != "call_expression" or _is_subscript(first, source):
        return None
    return first


def _swift_call_head(call: "tree_sitter.Node", source: bytes) -> "tree_sitter.Node":
    """The node that holds a call's callee and parenthesised arguments: the
    call itself, or the head of a split trailing-closure call
    (:func:`_swift_split_call_head`)."""
    return _swift_split_call_head(call, source) or call


def _swift_is_split_call_head(node: "tree_sitter.Node", source: bytes) -> bool:
    """Is ``node`` the head of a split trailing-closure call? The call walk
    reads that call at its outer node, so the head is not a call of its own."""
    parent = node.parent
    if _swift_generic_head(node, source) is not None:
        parent = node.parent.parent.parent  # type: ignore[union-attr]
    while parent is not None and parent.type in ("try_expression", "await_expression"):
        parent = parent.parent
    if parent is None or parent.type != "call_expression":
        return False
    head = _swift_split_call_head(parent, source)
    return head is not None and head.id == node.id


def _swift_type_path(node: "tree_sitter.Node", source: bytes) -> str | None:
    """``T`` or ``A.B`` when ``node`` is a name, or a chain of names, each
    spelled as a type; else ``None``."""
    if node.type == "simple_identifier":
        name = _swift_name(node, source)
        return name if _swift_is_type_spelling(name) else None
    if node.type != "navigation_expression" or len(node.children) != 2:
        return None
    head = _swift_type_path(node.children[0], source)
    member = node.children[1].named_children
    if head is None or len(member) != 1 or member[0].type != "simple_identifier":
        return None
    name = _swift_name(member[0], source)
    return f"{head}.{name}" if _swift_is_type_spelling(name) else None


def _swift_written_type(node: "tree_sitter.Node", source: bytes) -> str | None:
    """The WHOLE type a call's receiver writes, without its type arguments
    (``A.B`` for ``A.B``, ``A.B<Int>`` and ``A.B<Int, String>``; ``T`` for
    ``T`` and ``T<X>``), when every name in it is spelled as a type; else
    ``None`` (a value, or a value chain on a type: ``FileManager.default``).

    A static call on a nested type states this path or nothing: its head
    ``A`` is another type (``A.B<Int>.make()`` runs ``B``'s ``make``, never
    ``A``'s)."""
    if node.type == "user_type":
        path = without_type_arguments(node_text(node, source))
        names = path.split(".")
        return path if all(_swift_is_type_spelling(n) for n in names) else None
    return _swift_type_path(node, source)


def _swift_type_head_member(
    receiver: "tree_sitter.Node | None", source: bytes, head: str,
    member_lookup: "Callable[[str, str], tuple[bool, str | None]]",
) -> str:
    """The type of a value chain on a type head (INV-kotob): ``T.self`` is a
    ``T.Type``; ``T.m`` is the declared type of ``T``'s member ``m`` where
    the run records one (``class var kind: Box.Type``); any other chain is
    read as a ``T`` (``FileManager.default``, ``URLSession.shared``)."""
    if (
        receiver is not None and receiver.type == "navigation_expression"
        and len(receiver.children) == 2
        and receiver.children[0].type == "simple_identifier"
    ):
        suffix = receiver.children[1].named_children
        member = _swift_name(suffix[0], source) if len(suffix) == 1 else ""
        if member == "self":
            return f"{head}.Type"
        found, declared = member_lookup(head, member) if member else (False, None)
        if found and declared is not None:
            return declared
    return head


def _swift_generic_comparison_call(
    node: "tree_sitter.Node", source: bytes,
) -> "tuple[tree_sitter.Node, tree_sitter.Node] | None":
    """``(call, type)`` when ``node`` is a static call on a generic type that
    the grammar parsed as a comparison, else ``None``.

    tree-sitter-swift parses ``T<X>.f(..)`` (one type argument, the call
    directly after it) as ``T < (X > .f(..))``: two comparisons, the second
    the right operand of the first, its own right operand an implicit member
    call. Swift's comparison operators do not associate, so ``a < b > c``
    without parentheses is never a valid pair of comparisons: the only Swift
    that tree spells is the generic call. The rule, on the grammar's nodes:
    a ``comparison_expression`` of exactly ``L < R``; ``R`` a
    ``comparison_expression`` of exactly ``X > C``; ``C`` a
    ``call_expression`` whose callee is ``.name``; ``L`` a name or a chain of
    names spelled as a type (``_swift_type_path``: ``T``, ``A.B``). ``X`` is
    anything: the type argument is not read. Not re-read, so they keep their
    reading: a value-spelled head (``p < q > .z()``), a member read with no
    call (``MemoryLayout<T>.size``), a chain after the call (the grammar
    parses ``T<X>.f().g()`` right, on a ``user_type``), and the type
    arguments the grammar splits otherwise (``T<X?>``, ``T<U<V>>``).
    """
    kids = node.children
    if node.type != "comparison_expression" or len(kids) != 3 or kids[1].type != "<":
        return None
    rest = kids[2].children
    if kids[2].type != "comparison_expression" or len(rest) != 3 or rest[1].type != ">":
        return None
    call = rest[2]
    callee = call.children[0] if call.type == "call_expression" else None
    if (
        callee is None
        or callee.type != "prefix_expression"
        or [c.type for c in callee.children] != [".", "simple_identifier"]
        or _swift_type_path(kids[0], source) is None
    ):
        return None
    return call, kids[0]


def _swift_generic_head(call: "tree_sitter.Node", source: bytes) -> "tree_sitter.Node | None":
    """The TYPE node a re-read generic static call is made on
    (:func:`_swift_generic_comparison_call`), or ``None``."""
    outer = call.parent.parent if call.parent is not None else None
    hit = _swift_generic_comparison_call(outer, source) if outer is not None else None
    return hit[1] if hit is not None and hit[0].id == call.id else None


def _swift_call_line(call: "tree_sitter.Node", source: bytes) -> int:
    """The line a call is reported on: its callee's, or its type's for a
    re-read generic static call, as for ``T.f()``."""
    head = _swift_call_head(call, source)
    return (_swift_generic_head(head, source) or head).start_point[0] + 1


#: The node types a parameter's declared TYPE parses as. ``some P``, ``any P``
#: and ``P & Q`` are read too: a parameter whose type is not read is assumed
#: able to take a trailing closure, which would admit ``init(_ r: some Reducer)``
#: beside the closure inits for TCA's ``Reduce { ... }``.
_SWIFT_TYPE_NODES: frozenset[str] = frozenset({
    "user_type", "array_type", "dictionary_type",
    "optional_type", "tuple_type", "function_type",
    "opaque_type", "existential_type", "protocol_composition_type",
})


#: The modifiers that make a Swift member a TYPE member, called on the type
#: (``T.m()``) and never on a value.
_SWIFT_TYPE_MEMBER_WORDS: frozenset[str] = frozenset({"static", "class"})


def _swift_static_meta(modifiers: list[str]) -> dict[str, bool]:
    """``{"static": True}`` for a ``static`` / ``class`` member, else ``{}``.

    WI-hinos. The registered ``meta["static"]`` (no implicit self receiver),
    the fact the rust analyzer writes for an associated function: the shared
    pass reads it, not the modifier words (``overload_arity.reaches``), so a
    call on a value does not reach a type member. A ``class func`` lists its
    ``class`` among the modifiers even where the grammar parses it outside
    them."""
    return {"static": True} if _SWIFT_TYPE_MEMBER_WORDS & set(modifiers) else {}


def _swift_attributes(node: "tree_sitter.Node", source: bytes) -> list[dict[str, str]]:
    """A declaration's attributes in the registered ``meta["decorators"]``:
    ``{"name": <attribute name>}`` for each ``@attribute`` among its
    modifiers, in order, without the ``@``, the arguments or the type
    arguments, its dotted qualifier kept (:func:`_swift_user_type_name`:
    ``@available(*, deprecated)`` is ``available``, ``@Generic<Int>`` is
    ``Generic``, ``@Foo.Bar`` is ``Foo.Bar``). A type and a callable write
    theirs alike; the name is what ``language_attributes`` looks up.

    WI-hinos. Swift's attributes are its decorators. The shared pass reads
    ``_disfavoredOverload`` (``overload_arity.disfavoured``): an overload so
    marked loses to any other that can take the call."""
    names: list[dict[str, str]] = []
    for child in node.children:
        if child.type == "modifiers":
            for attribute in child.children:
                if attribute.type != "attribute":
                    continue
                named = find_child_by_type(attribute, "user_type")
                if named is not None:
                    names.append({"name": _swift_user_type_name(named, source)})
    return names


def _swift_callable_meta(
    node: "tree_sitter.Node", source: bytes, modifiers: list[str],
) -> dict[str, Any]:
    """A callable's meta: the labels a call must supply to reach it
    (``arg_labels``, INV-fatap), its parameters (ADR-0058's arity home), and
    when they hold, that it is a type member (``static``) and its attributes
    (``decorators``), and the return type it declares as written
    (``return_type``, ADR-0058's home of the fact; read by
    :func:`_swift_return_type_text`, the one reader the ``signature`` text
    uses too; none for an initialiser or where no ``->`` is written). One
    writer for a method, a function, an initialiser and a protocol's
    function requirement, the overloads the pass chooses among."""
    attributes = _swift_attributes(node, source)
    return_type = _swift_return_type_text(node, source)
    return {
        "arg_labels": _swift_parameter_labels(node, source),
        "parameters": _swift_parameter_entries(node, source),
        **_swift_static_meta(modifiers),
        **({"decorators": attributes} if attributes else {}),
        **({"return_type": return_type} if return_type else {}),
    }


def _swift_parameter_entries(
    node: "tree_sitter.Node", source: bytes,
) -> list[dict[str, Any]]:
    """A declaration's parameters in ADR-0058's arity home (``meta["parameters"]``).

    WI-sogof. One :func:`~hypergumbo_core.overload_arity.parameter_entry` per
    ``parameter`` node, in order: the INTERNAL name (the last identifier; the
    label is ``meta["arg_labels"]``'s), the declared type, ``default`` when the
    grammar's ``default_value`` field follows the parameter, and ``variadic``
    for ``T...``. The construction chooser reads ``default`` and ``variadic``,
    which ``arg_labels`` cannot carry: a defaulted parameter may be omitted, a
    variadic one takes any number of unlabelled arguments.

    The type is written without its attributes, but for ``@autoclosure``,
    kept at its head (``@autoclosure () -> S``) wherever it was written: it
    alone changes what an argument is (an expression of the result type,
    which the compiler wraps; ``argument_fit._argument_side``), where
    ``@escaping`` / ``@Sendable`` change nothing an argument is judged by.
    """
    entries: list[dict[str, Any]] = []
    kids = node.children
    for i, child in enumerate(kids):
        if child.type != "parameter":
            continue
        ids = [c for c in child.children if c.type == "simple_identifier"]
        ptype = next((c for c in child.children if c.type in _SWIFT_TYPE_NODES), None)
        # ``= <expr>`` follows the parameter as siblings, up to the next ``,``.
        default = False
        for j in range(i + 1, len(kids)):
            if kids[j].type in (",", ")", "parameter"):
                break
            default = default or node.field_name_for_child(j) == "default_value"
        written = node_text(ptype, source) if ptype is not None else None
        if written is not None and any(
            AUTOCLOSURE in node_text(c, source).split()
            for c in child.children if c.type in ("parameter_modifiers", "type_modifiers")
        ):
            written = f"{AUTOCLOSURE} {written}"
        entries.append(parameter_entry(
            _swift_name(ids[-1], source) if ids else "_",
            written,
            default=default,
            variadic=any(c.type == "..." for c in child.children),
        ))
    return entries


def _swift_call_arguments(
    call: "tree_sitter.Node", source: bytes,
) -> tuple[list[dict[str, Any]], Optional[int]]:
    """Every argument a call passes, in order, as ``meta["arguments"]``
    entries (:mod:`hypergumbo_core.arguments`), and the index of the
    unlabelled trailing closure (``None`` when the call writes none).

    WI-sogof, WI-hinos. The parenthesised arguments, then each trailing
    closure: the first is unlabelled and may bind any function-typed
    parameter, a further one carries its label (``V(x: 1) { } other: { }``).
    A call the grammar splits (:func:`_swift_split_call_head`) has its
    parenthesised arguments in the head and its closures in its own suffix:
    both are read. An entry states the argument's ``label`` where the call
    writes one, ``shape: lambda`` for a closure literal, parenthesised or
    trailing, and ``shape: key_path`` for a key-path literal
    (:func:`_swift_is_key_path`); it states no ``type``: every Swift literal takes the type the
    context expects (``ExpressibleBy...Literal``), and ``nil`` is not
    stated either (an implicitly unwrapped ``T!`` takes it, which the shared
    judge does not read as optional). Each closure entry states whether it
    is the unlabelled trailing closure (``trailing``), so the shared judge
    binds it one way (``argument_fit.bindings``): a closure in the
    parentheses binds by its label, the trailing one forward to a parameter
    that can take a closure. A closure that writes
    its parameter list states their count (``arity``,
    :func:`_swift_closure_arity`).
    """
    # A generic construction ``T<X>(..) { }`` (``constructor_expression``)
    # holds its arguments and closures in one ``constructor_suffix``.
    suffix_type = "constructor_suffix" if call.type == "constructor_expression" else "call_suffix"
    suffix = find_child_by_type(_swift_call_head(call, source), suffix_type)
    args = find_child_by_type(suffix, "value_arguments") if suffix is not None else None
    entries: list[dict[str, Any]] = []
    for arg in (args.children if args is not None else []):
        if arg.type == "value_argument":
            label = find_child_by_type(arg, "value_argument_label")
            value = arg.named_children[-1] if arg.named_children else None
            closure = value is not None and value.type == "lambda_literal"
            entries.append(argument_entry(
                label=_swift_label(label, source),
                shape=LAMBDA if closure else KEY_PATH if _swift_is_key_path(value) else None,
                arity=_swift_closure_arity(value) if closure and value is not None else None,
                trailing=False if closure else None,
            ))
    trailing: Optional[int] = None
    pending: str | None = None
    closures = find_child_by_type(call, suffix_type)
    for child in closures.children if closures is not None else []:
        if child.type == "simple_identifier":
            pending = _swift_label(child, source)
        elif child.type == "lambda_literal":
            first = pending is None and trailing is None
            if first:
                trailing = len(entries)
            entries.append(argument_entry(
                label=pending, shape=LAMBDA, arity=_swift_closure_arity(child),
                trailing=first,
            ))
            pending = None
    return entries, trailing


def _swift_label(node: "tree_sitter.Node | None", source: bytes) -> str | None:
    """The argument label ``node`` spells (:func:`_swift_name`), or ``None``
    when there is none to read: no node, or one of zero width. Error
    recovery invents an identifier of no text before a ``:`` that has no
    name in front of it (``f { } : T { }``, ``x[ : y``); it labels nothing,
    and the contract refuses an empty label (``arguments.argument_entry``)."""
    if node is None or node.start_byte == node.end_byte:
        return None
    return _swift_name(node, source)


def _swift_written_type_of_value(call: "tree_sitter.Node", source: bytes) -> str | None:
    """The type written on the declaration ``call`` initializes, ``T`` in
    ``let x: T = .init(..)`` (a property or a local; a ``try`` / ``await``
    in front is looked through), without its type arguments; ``None`` when
    the call is no declaration's value, or the declaration writes no type
    or one that is not a named type (an optional, whose ``.init`` may be
    ``Optional``'s, a collection, a tuple, a function type)."""
    value = call
    while value.parent is not None and value.parent.type in ("try_expression", "await_expression"):
        value = value.parent
    decl = value.parent
    if decl is None or decl.type != "property_declaration":
        return None
    for clause in _swift_declaration_clauses(decl):
        if clause and clause[-1].id == value.id:
            written = next((c for c in clause if c.type == "type_annotation"), None)
            named = list(written.named_children) if written is not None else []
            if len(named) == 1 and named[0].type == "user_type":
                return without_type_arguments(node_text(named[0], source))
    return None


def _swift_in_unread_top_level(node: "tree_sitter.Node") -> bool:
    """Is ``node`` inside a top-level statement the parser could not read?
    A generic declaration's ``where`` clause the grammar does not take
    (``Content == WithViewStore<..> { body }``) is recovered as a
    top-level expression, its type and the declaration's body read as a
    construction with a trailing closure."""
    top = node
    while top.parent is not None and top.parent.parent is not None:
        top = top.parent
    return top.parent is not None and top.has_error


def _swift_is_function_reference(call: "tree_sitter.Node") -> bool:
    """Is ``call`` a function REFERENCE written with its argument labels,
    ``T.init(x:)`` / ``f(_:y:)``, not a call? The grammar parses it as a
    call whose every argument is a label with no value; a call of no
    argument (``T.init()``) is a call."""
    suffix = find_child_by_type(call, "call_suffix")
    args = find_child_by_type(suffix, "value_arguments") if suffix is not None else None
    written = [a for a in (args.children if args is not None else []) if a.type == "value_argument"]
    return bool(written) and all(
        [c.type for c in a.named_children] == ["value_argument_label"] for a in written
    )


def _swift_is_key_path(value: "tree_sitter.Node | None") -> bool:
    """Is ``value`` a key-path literal: ``\\.path``, ``\\Root.a.b``, ``\\.a?.b``,
    ``\\.path[id: 0].detail``? The grammar writes the first component as a
    ``key_path_expression``, each further one as a ``navigation_expression``
    on it, and a subscript component as a ``call_expression`` whose
    arguments are bracketed; a call on a key path
    (``\\.a.appending(path:)``, parenthesised) is not one, its result being
    another value."""
    while value is not None and (
        value.type == "navigation_expression" or _swift_is_subscript(value)
    ):
        value = (
            value.child_by_field_name("target") if value.type == "navigation_expression"
            else value.named_children[0]
        )
    return value is not None and value.type == "key_path_expression"


def _swift_is_subscript(node: "tree_sitter.Node") -> bool:
    """A ``call_expression`` whose arguments are in brackets (``a[i]``,
    ``\\.path[id: 0]``): a subscript, not a call."""
    if node.type != "call_expression":
        return False
    suffix = find_child_by_type(node, "call_suffix")
    if suffix is None:  # pragma: no cover - a call_expression has a call_suffix
        return False
    # ``g { }``: a trailing closure alone, no argument list.
    arguments = find_child_by_type(suffix, "value_arguments")
    return arguments is not None and arguments.children[0].type == "["


def _swift_closure_arity(closure: "tree_sitter.Node") -> Optional[int]:
    """How many parameters a closure literal declares, where it writes them:
    a closure with ``in`` declares exactly those its list names
    (``{ _, r, _ in }`` 3, ``{ (a, b) -> Int in }`` 2, ``{ () in }`` and
    ``{ [weak self] in }`` 0); one without (``{ $0 }``, ``{ 1 }``) takes the
    parameters its context gives, so ``None``. The contract's lambda
    ``arity`` (:mod:`hypergumbo_core.arguments`), which the shared judge
    holds against a function type's parameter count."""
    if not any(c.type == "in" for c in closure.children):
        return None
    signature = find_child_by_type(closure, "lambda_function_type")
    names = (
        find_child_by_type(signature, "lambda_function_type_parameters")
        if signature is not None else None
    )
    return sum(c.type == "lambda_parameter" for c in names.children) if names is not None else 0


def _swift_init_binding(
    init: Symbol, arguments: tuple[list[dict[str, Any]], Optional[int]],
    named: Optional[Named] = None,
) -> Optional[bool]:
    """How a call passing ``arguments`` (:func:`_swift_call_arguments`: the
    entries and the trailing closure's index) binds to the initialiser
    ``init``.

    ``None``: it cannot. ``True``: EXACTLY -- every parameter takes an
    argument. ``False``: only by leaving a defaulted parameter to its default
    or a variadic one empty.

    WI-sogof, WI-hinos. Swift's rule (labels in declaration order, defaults
    and variadics, a trailing closure binding forward to a parameter that can
    take one) is the shared pass's, written once:
    ``argument_fit.binds``, which the pass applies to the overloads of a
    method. A parameter whose type does not say whether it takes a closure
    (a type parameter, a type alias, no type read) may take it.

    The exact/defaulted distinction is Swift's own ranking: given ``init()``
    and ``init(x: Int = 0)``, ``T()`` calls ``init()``. Alamofire relies on it
    -- ``extension OperationQueue``'s all-defaulted ``convenience init``
    calls ``self.init()``, which the compiler binds to Foundation's ``init()``
    rather than to itself -- as does ``HTTPHeaders()`` beside the variadic
    ``init(dictionaryLiteral:)``.

    ``named``: what the run knows of a parameter's type name
    (:func:`_swift_closure_named`), so that a closure does not bind a
    parameter of a struct the run declares.
    """
    meta = init.meta or {}
    entries, trailing = arguments
    return binds(
        entries, meta.get("arg_labels", []), meta.get("parameters", []), trailing=trailing,
        named=named,
    )


#: The world an init's arguments are judged in by the analyzer: no type it
#: can name (a Swift stub states none), so only a closure's verdicts are known.
_NO_TYPES = TypeWorld(
    argument_type=lambda written: NOT_DECLARED,
    parameter_type=lambda written, callee: NOT_DECLARED,
    ancestors=lambda ids: frozenset(),
    is_class=lambda ids: False,
)


class _SwiftInitNarrowing(NamedTuple):
    """A call's ``screen``, ``prefer`` and ``after`` for the core's
    initializer choice (``construction.chosen_initializer``), as the
    analyzer judges a construction it resolves in file: the steps the inherited-calls pass builds for a stub
    (its ``_Narrowing``), from the same functions, with the analyzer's
    oracle in place of the pass's type world."""

    screen: Callable[[list[Symbol]], list[Symbol]]
    prefer: Callable[[list[Symbol], Optional[int]], list[Symbol]]
    after: Callable[[list[Symbol]], list[Symbol]]
    stated: dict[str, Any]


def _swift_init_narrowing(
    arguments: tuple[list[dict[str, Any]], Optional[int]],
    named_of: Callable[[Symbol], Optional[Named]],
    caller: Symbol,
) -> _SwiftInitNarrowing:
    """How the initializers of a call passing ``arguments``
    (:func:`_swift_call_arguments`) written in ``caller`` are narrowed:

    * ``screen``: the ones the arguments bind (:func:`_swift_init_binding`,
      with ``named_of(init)``, what the run knows of a parameter's type name,
      so a closure binds no parameter of a struct the run declares), then
      the pass's screen (``overload_arity.screened``: reach, labels, a
      definite ``MISMATCH``; not ``@_disfavoredOverload``, which with the
      types unknown decides no initializer);
    * ``prefer``: Swift's rank for the count where the facts show it
      (``overload_arity.best_by_arity_shown``);
    * ``after``: the stated arguments (``overload_arity.best_by_arguments``).

    The judge is :func:`hypergumbo_core.argument_fit.verdicts` in a world of
    no type (``_NO_TYPES``): the analyzer states no argument's type, so only
    a closure's and a key path's verdicts are known. ``caller`` is set aside
    by the count where another remains, as the pass sets it aside."""
    entries = arguments[0]

    def labels(init: Symbol) -> Any:
        return (init.meta or {}).get("arg_labels")

    def params(init: Symbol) -> Any:
        return (init.meta or {}).get("parameters") or []

    def judge(stated: Any, init: Symbol) -> list[str]:
        return verdicts(stated, params(init), language="swift", world=_NO_TYPES,
                        labels=labels(init))

    def screen(candidates: list[Symbol]) -> list[Symbol]:
        binding = [
            init for init in candidates
            if _swift_init_binding(init, arguments, named_of(init)) is not None
        ]
        return screened(binding, entries, judge, language="swift", on_type=None,
                        caller_path=caller.path, caller_id=caller.id, disfavour=False)

    def prefer(candidates: list[Symbol], count: Optional[int]) -> list[Symbol]:
        return best_by_arity_shown(
            candidates, count, entries, judge,
            lambda init: bound_types(entries, labels(init), params(init)),
            caller_id=caller.id,
        )

    def after(candidates: list[Symbol]) -> list[Symbol]:
        return best_by_arguments(candidates, entries, judge)

    return _SwiftInitNarrowing(
        screen, prefer, after, {"argument_count": len(entries), "arguments": entries},
    )


def _swift_not_outranked(
    exact: list[Symbol], loose: list[Symbol], arguments: list[dict[str, Any]],
) -> list[Symbol]:
    """The inits needing a default (``loose``) that an exact binding does
    NOT outrank, by the pass's rule (``overload_arity.best_by_arity_shown``):
    Swift's rank holds where an exact one is shown to take the call (every
    argument ``EXACT`` or ``FITS``; a call of no argument) or a loose one
    meets the arguments at the same written types as an exact one; else the
    loose one stays beside them, and the choice is left open."""

    def labels(init: Symbol) -> Any:
        return (init.meta or {}).get("arg_labels")

    def params(init: Symbol) -> Any:
        return (init.meta or {}).get("parameters")

    def shown(init: Symbol) -> bool:
        found = verdicts(arguments, params(init) or [], language="swift", world=_NO_TYPES,
                         labels=labels(init))
        return all(v in (EXACT, FITS) for v in shown_verdicts(arguments, found))

    if any(shown(init) for init in exact):
        return []
    readings = [bound_types(arguments, labels(init), params(init)) for init in exact]
    return [
        init for init in loose
        if (own := bound_types(arguments, labels(init), params(init))) is None
        or own not in readings
    ]


#: The kinds of a Swift type no closure is a value of (an ``actor`` is
#: emitted as a ``class``); a ``protocol`` is not one of them: what conforms
#: to it is not read here.
_SWIFT_VALUE_TYPE_KINDS: frozenset[str] = frozenset({"class", "struct", "enum"})


def _swift_closure_named(
    generic: "frozenset[str] | set[str]",
    typealiases: "frozenset[str] | set[str]",
    type_decls: dict[str, list[Symbol]],
) -> Named:
    """What the run knows of a type NAME an init's parameter is written
    with (``argument_fit.takes_closure``'s ``named``): ``False`` -- no
    closure is a value of it -- when every type the run declares under that
    name is a class, struct or enum; ``None`` (not known) for a generic
    parameter in scope (``generic``), a name the run declares a typealias of
    anywhere (``typealiases``: it may name a function type, in this file or
    another), a protocol, and a type the run does not declare."""

    def named(name: str) -> Optional[bool]:
        if name in generic or name in typealiases:
            return None
        decls = type_decls.get(name)
        if decls and all(d.kind in _SWIFT_VALUE_TYPE_KINDS for d in decls):
            return False
        return None

    return named


def _no_module(path: str) -> str:
    """The module of every file when no tree's modules are known: the unnamed one."""
    return ""


def _swift_type_chain(symbol: Symbol, module_of: Callable[[str], str]) -> str:
    """``symbol``'s qualified name without its module (``Outer.Inner.go`` for
    ``App.Outer.Inner.go``): the chain of types the source writes."""
    qualified = symbol.qualified_name or symbol.name
    module = module_of(symbol.path)
    return qualified[len(module) + 1:] if module and qualified.startswith(f"{module}.") else qualified


def _swift_owner_matches(init: Symbol, owner: str, module_of: Callable[[str], str]) -> bool:
    """Whether ``init`` may belong to the type spelled ``owner`` (dotted, outermost
    first, no module).

    WI-sogof. Inits are gathered by their owner's LAST name segment, so
    ``Outer.Inner`` and ``Other.Inner`` share a bucket. One is excluded when
    neither dotted owner is a suffix of the other: an ``extension Inner``
    (owner ``Inner``) may extend either, an init declared inside
    ``Other.Inner`` is not ``Outer.Inner``'s. The init's module is not part of
    the comparison (``module_of``): ``App.Inner`` written in an ``extension
    Inner`` is not a suffix of ``Outer.Inner``, while ``Inner`` is.
    """
    declared = _swift_type_chain(init, module_of).rsplit(".", 1)[0]
    return (
        declared == owner
        or declared.endswith("." + owner)
        or owner.endswith("." + declared)
    )


def _swift_sees(
    path: str, declared_path: str, module_of: Callable[[str], str],
    file_imports: dict[str, set[str]],
) -> bool:
    """Whether the file at ``path`` can name what the file at
    ``declared_path`` declares: the two are in one module, or ``path``
    imports ``declared_path``'s module.

    Asked from the side that resolves the name. An extension resolves the
    type it writes from its own file, so a conformance is tied to a type
    only when the extension's file sees the type's
    (:func:`_swift_extended_type`). An ``init`` declared in an extension is
    a candidate for a call when the extension sees the type it extends AND
    the CALL's file sees the extension (``_choose_init``): a call cannot run
    an init of a module it does not import, and an extension elsewhere names
    some other type of that name. That the type's file imports the
    extension's module is neither."""
    return (
        module_of(path) == module_of(declared_path)
        or module_of(declared_path) in file_imports.get(path, ())
    )


def _swift_declaring_type(
    init: Symbol, type_decls: dict[str, list[Symbol]],
) -> Optional[Symbol]:
    """The type declaration whose BODY holds ``init``, or ``None`` (an extension).

    WI-sogof. The innermost declaration of the init's owner name, in the init's
    file, whose span contains the init's.
    """
    owner = init.name.rsplit(".", 1)[0].rsplit(".", 1)[-1]
    best: Optional[Symbol] = None
    for decl in type_decls.get(owner, ()):
        if (
            decl.path == init.path
            and decl.span is not None and init.span is not None
            and decl.span.start_line <= init.span.start_line
            and init.span.end_line <= decl.span.end_line
            and (best is None or best.span is None or decl.span.start_line >= best.span.start_line)
        ):
            best = decl
    return best


def _extract_swift_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a Swift function declaration.

    Returns signature like:
    - "(x: Int, y: Int) -> Int" for regular functions
    - "(message: String)" for void functions (no return type shown)
    - "(x: inout Int, y: some P...) -> some View": every type as written
      (:func:`_swift_callable_signature`)

    Args:
        node: The function_declaration node.
        source: The source code bytes.

    Returns:
        The signature string, or None if extraction fails.
    """
    return _swift_callable_signature(node, source)


#: The prefixes a Swift type text may carry before its core type: an
#: attribute (``@escaping``, ``@Sendable``, ``@convention(c)``), an ownership
#: or passing modifier, ``some`` / ``any``, a pack's ``repeat each``. Each is
#: written once, followed by one space, in front of its core. A suppressed
#: constraint's ``~`` is not here: the grammar reads ``~`` before one type
#: identifier only.
_SWIFT_TYPE_PREFIX_RE = re.compile(
    r"@\w+(?:\([^()]*\))?\s*"
    r"|(?:inout|borrowing|consuming|__owned|__shared|sending|isolated"
    r"|some|any|repeat|each)\s+"
)


def _swift_top_level_split(text: str, sep: str) -> list[str]:
    """``text`` split at ``sep`` outside ``()``, ``[]`` and ``<>`` (the ``>``
    of ``->`` is not a bracket)."""
    parts: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(text):
        if ch in "([<":
            depth += 1
        elif ch in ")]" or (ch == ">" and (i == 0 or text[i - 1] != "-")):
            depth = max(0, depth - 1)
        elif ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


#: What follows a function type's parameter list: its effects, then ``->``
#: (``(Int) async throws(E) -> Void``). A tuple type is followed by none.
_SWIFT_FUNCTION_ARROW_RE = re.compile(
    r"\s*(?:(?:async|throws|rethrows|reasync)\b\s*(?:\([^()]*\)\s*)?)*->")
#: A function-type parameter's names and its ``:`` (``_ x: `` in ``(_ x:
#: Int) -> Void``; Swift requires the ``_``, a parser takes ``x: `` too).
_SWIFT_FUNCTION_PARAMETER_NAME_RE = re.compile(
    r"(?:(?:`[^`]*`|[^\W\d]\w*)\s+)?(?:`[^`]*`|[^\W\d]\w*)\s*:\s*")


def _swift_without_function_type_names(text: str, *, declaration: bool = False) -> str:
    """``text`` (a type, or a signature when ``declaration``) with each
    function type's parameter names left out: ``(_ x: Int) -> Void`` reads
    ``(Int) -> Void``, at any depth
    (:func:`~hypergumbo_core.analyze.base.drop_function_type_parameter_names`).

    A Swift function type cannot carry argument labels (``_`` is required
    before a name), so these names are documentation; a declaration's own
    argument labels are another matter, hashed by
    :func:`normalize_swift_signature`. A tuple type's element labels are its
    type (``(x: Int, y: Int)``): a tuple is not followed by ``->`` and keeps
    them.
    """
    from hypergumbo_core.analyze.base import drop_arrow_function_type_parameter_names

    return drop_arrow_function_type_parameter_names(
        text, _SWIFT_FUNCTION_ARROW_RE, _SWIFT_FUNCTION_PARAMETER_NAME_RE, declaration=declaration)


#: The standard library's generic types that Swift also writes as sugar, and
#: the sugar each folds to from its type arguments; ``None`` for an argument
#: count the sugar has no spelling for. The sugar is canonical, so folding
#: changes the hashed text of the rarer long form only. (history: WI-zagon)
_SWIFT_SUGAR: dict[str, Callable[[list[str]], Optional[str]]] = {
    "Array": lambda args: f"[{args[0]}]" if len(args) == 1 else None,
    "Dictionary": lambda args: f"[{args[0]}: {args[1]}]" if len(args) == 2 else None,
    "Optional": lambda args: _swift_optional_sugar(args[0]) if len(args) == 1 else None,
}
#: A long form's head: one of :data:`_SWIFT_SUGAR`'s names, not a member
#: (``Foo.Array<T>``) or a longer name, followed by its ``<``.
_SWIFT_SUGAR_HEAD_RE = re.compile(r"(?<![\w.$])(Array|Dictionary|Optional)\s*<")
#: The type names the file being read declares (:func:`_swift_type_names`):
#: a declared ``Optional`` is the file's own type, never folded.
_SWIFT_DECLARED_TYPES: ContextVar[frozenset[str]] = ContextVar(
    "_SWIFT_DECLARED_TYPES", default=frozenset())


def _swift_optional_sugar(wrapped: str) -> str:
    """``T?`` for ``Optional<T>``, parenthesised where Swift needs it: a
    function type, ``some P`` / ``any P`` or ``A & B`` (``(any P)?``)."""
    bare = all(
        len(_swift_top_level_split(wrapped, sep)) == 1 for sep in (" ", "&", "-")
    )
    return f"{wrapped}?" if bare else f"({wrapped})?"


def _swift_closing_angle(text: str, opening: int) -> int:
    """The index of the ``>`` closing the ``<`` at ``opening``, or -1 (the
    ``>`` of ``->`` closes nothing)."""
    depth = 0
    for i in range(opening, len(text)):
        ch = text[i]
        if ch in "<([":
            depth += 1
        elif ch in ")]" or (ch == ">" and text[i - 1] != "-"):
            depth -= 1
            if depth == 0:
                return i if ch == ">" else -1
    return -1


def _swift_sugared(text: str) -> str:
    """``text`` (a type, or a signature) with every standard-library long
    form written as its sugar, at any depth: ``Array<Int>`` -> ``[Int]``,
    ``Optional<Int>`` -> ``Int?``, ``Dictionary<String, [Int]>`` ->
    ``[String: [Int]]`` (history: WI-zagon).

    The two spellings name one type, so they hash alike. Run after :func:`canonical_type_names`, so ``Swift.Optional<Int>`` is folded
    too. A long form whose name the file declares (its own ``Optional``)
    or that has an argument count no sugar spells is kept, its arguments
    still folded.
    """
    declared = _SWIFT_DECLARED_TYPES.get()
    out: list[str] = []
    at = 0
    while (match := _SWIFT_SUGAR_HEAD_RE.search(text, at)) is not None:
        opening = match.end() - 1
        close = _swift_closing_angle(text, opening)
        name = match.group(1)
        if close < 0 or name in declared:
            out.append(text[at:match.end()])
            at = match.end()
            continue
        args = [_swift_sugared(a.strip()) for a in _swift_top_level_split(text[opening + 1:close], ",")]
        sugar = _SWIFT_SUGAR[name](args)
        if sugar is None:
            out.append(text[at:match.end()])
            at = match.end()
            continue
        out.append(text[at:match.start()] + sugar)
        at = close + 1
    out.append(text[at:])
    return "".join(out)


def _swift_hashed_types(text: str, *, skip: list[str] | tuple[()] = ()) -> str:
    """``text`` as a typed stable id hashes its types: each name through the
    file's imports (:func:`canonical_type_names`), then each standard-library
    long form as its sugar (:func:`_swift_sugared`)."""
    return _swift_sugared(canonical_type_names(text, skip=skip))


def _swift_normalize_type(raw_type: str, type_params: list[str] | None) -> str:
    """One type of a Swift signature, normalized for the typed stable_id.

    Every type is hashed AS WRITTEN, its qualifier included: ``Feature.State``
    and ``Other.State`` hash apart (the hash is spelling-dependent), except
    the standard library's module qualifier in an analyzed file
    (``Swift.Int`` is ``Int``). Cutting a qualified type to its last segment
    (``strip_fqn_prefix``) would make two overloads on two same-named nested
    types tie, and read a metatype ``Int.Type`` as ``Type``. A name the file
    imports by kind (``import struct Foundation.URL``) is written as the path it
    names (:func:`_swift_type_names`). Declared type parameters are written as
    their position. The decorations around the
    core -- prefixes matched by ``_SWIFT_TYPE_PREFIX_RE``, a variadic's
    ``...``, and the members of a top-level ``A & B`` -- are taken off and
    written back with single spaces (``A&B`` -> ``A & B``), so the hashed
    text does not depend on how they are spaced. (history: WI-ririg,
    WI-juzom)
    """
    from hypergumbo_core.analyze.base import normalize_generic_params

    def core(text: str) -> str:
        written = text.strip()
        return normalize_generic_params(written, type_params) if type_params else written

    rest = _swift_hashed_types(
        _swift_without_function_type_names(raw_type.strip()), skip=type_params or ())
    prefixes: list[str] = []
    while (match := _SWIFT_TYPE_PREFIX_RE.match(rest)) is not None:
        prefixes.append(" ".join(match.group(0).split()))
        rest = rest[match.end():].lstrip()
    suffix = ""
    if rest.endswith("...") and len(rest) > 3:
        suffix, rest = "...", rest[:-3].rstrip()
    members = _swift_top_level_split(rest, "&")
    body = " & ".join(core(m) for m in members) if len(members) > 1 else core(rest)
    head = "".join(p + " " for p in prefixes)
    return head + body + suffix


def _swift_hashed_label(written: str) -> Optional[str]:
    """An argument label as a typed stable_id hashes it: ``None`` for ``_``
    (the argument is passed with no label), and a backquoted label without
    its backquotes (``\\`default\\` x`` and ``default x`` declare the label a call
    spells ``default:``)."""
    label = written.strip().strip("`")
    return None if label in ("", "_") else label


def normalize_swift_signature(
    signature: str | None,
    type_params: list[str] | None = None,
    *,
    labels: bool = False,
) -> str | None:
    """Normalize a Swift signature for typed stable_id (spec §6 typed tier).

    The names-first shape (``(name: Type, ...) -> Ret`` -> ``(Type,...)Ret``)
    of ``normalize_signature_names_first``, with each type through
    :func:`_swift_normalize_type`, which writes it as written (no FQN strip)
    and keeps a decorated type's decoration.

    ``labels``: the word before each parameter's ``:`` is its ARGUMENT LABEL
    (:func:`_swift_callable_signature` writes the first identifier, the label
    or the name when the two coincide), and it is kept through the shared
    :func:`~hypergumbo_core.analyze.base.labelled_parameter`:
    ``(from: Int) -> Int`` -> ``(from:Int)Int``, ``(_: Int)`` -> ``(Int)``.
    A call names its callee by these labels, so ``f(from:)`` and ``f(to:)``
    are two functions, not one ``(Int)Int``. A function or an ``init`` passes it; a subscript does not (its word is the
    internal name unless a second one is written, and the subscript's name
    carries its labels, :func:`_subscript_name`), nor does an operator (an
    operator's parameters take no labels).
    """
    from hypergumbo_core.analyze.base import find_matching_paren, split_params_top_level

    if not signature or not signature.startswith("("):
        return None
    close = find_matching_paren(signature, 0)
    if close < 0:
        return None
    rest = signature[close + 1:].strip()
    return_str = rest[2:].strip() if rest.startswith("->") else rest
    types: list[str] = []
    for param in split_params_top_level(signature[1:close]):
        param = param.strip()
        if not param:
            continue  # pragma: no cover - the renderer writes no empty parameter
        colon = param.find(":")
        if colon < 0:  # pragma: no cover - the renderer writes ``label: Type``
            types.append(param)
            continue
        hashed = _swift_normalize_type(param[colon + 1:], type_params)
        types.append(
            labelled_parameter(_swift_hashed_label(param[:colon]), hashed) if labels else hashed,
        )
    normalized = f"({','.join(types)})"
    return normalized + _swift_normalize_type(return_str, type_params) if return_str else normalized


# Swift modifier keywords extractable from the AST.
# tree-sitter-swift wraps modifiers in a ``modifiers`` container whose
# children are ``visibility_modifier`` (etc.) nodes wrapping the keyword.
SWIFT_MODIFIER_KEYWORDS = {
    "public", "private", "internal", "open", "fileprivate",
    "static", "class", "final", "override",
    "mutating", "nonmutating", "lazy",
    # WI-sogof: an initialiser's kind -- a ``convenience`` init must delegate
    # to a designated one, a ``required`` one is inherited by every subclass.
    "convenience", "required",
}

_SWIFT_MODIFIER_NODE_TYPES = {
    "visibility_modifier", "ownership_modifier", "mutation_modifier",
    "member_modifier", "function_modifier", "property_modifier",
    "inheritance_modifier",
}


def _extract_modifiers_swift(node: "tree_sitter.Node") -> list[str]:
    """Extract all modifiers from a Swift declaration node.

    Swift tree-sitter groups modifiers under a ``modifiers`` container.
    Each child is a typed wrapper (e.g. ``visibility_modifier``) whose
    single child is the keyword token (e.g. ``public``).

    A declaration that says ``async`` after its parameters (a function, a
    method, an initialiser, a function requirement) lists ``async`` too: the
    word C# records in the same field, and Kotlin ``suspend``. It is read by
    :func:`declares_async`, the reader the stable id hashes it by, so an
    ``async`` closure in the body or an ``async`` function type of a
    parameter does not make the declaration async.

    Returns a list of modifier strings like ``["public", "static"]``.
    """
    modifiers: list[str] = []
    for child in node.children:
        if child.type == "modifiers":
            for mod_node in child.children:
                if mod_node.type in _SWIFT_MODIFIER_NODE_TYPES:
                    for kw in mod_node.children:
                        if kw.type in SWIFT_MODIFIER_KEYWORDS:
                            modifiers.append(kw.type)
                # Some modifiers appear as direct keyword children
                elif mod_node.type in SWIFT_MODIFIER_KEYWORDS:  # pragma: no cover
                    modifiers.append(mod_node.type)
    if declares_async(node):
        modifiers.append("async")
    return modifiers


#: The declaration words a member's typed stable_id hashes in its
#: ``decorators`` slot, by the word it is hashed as. ``static`` and ``class``
#: both make a TYPE member and are hashed alike: a type cannot declare both
#: for one signature, and turning ``class func`` into ``static func`` changes
#: whether a subclass may override it, not which function it is.
_SWIFT_HASHED_DECLARATION_WORDS: dict[str, str] = {
    "static": "static", "class": "static", "prefix": "prefix", "postfix": "postfix",
}


def _swift_member_decorators(node: "tree_sitter.Node") -> str:
    """The ``decorators`` slot of a member's typed stable_id: ``static`` for a
    type member (``static`` / ``class``), and an operator's ``prefix`` /
    ``postfix``, comma-joined and sorted; ``""`` for an instance member.

    A type may declare ``static func f()`` beside ``func f()``, ``static var
    x`` beside ``var x`` (stored or computed), a ``static subscript`` beside a
    ``subscript``, and a protocol may require both; and ``prefix func -(v:
    V)`` beside ``postfix func -(v: V)``. Each pair is two members with one
    name and one signature, which only this slot tells apart. An instance
    member hashes ``""``. Read from the node, not :func:`_extract_modifiers_swift`:
    a bare ``class func f()`` parses its ``class`` OUTSIDE ``modifiers``
    (``final class func`` inside), and ``prefix`` / ``postfix`` are not
    modifiers the symbol lists.
    """
    words: set[str] = set()
    for child in node.children:
        if child.type == "class":
            words.add("static")
        elif child.type == "modifiers":
            for kw in (k for mod in child.children for k in mod.children):
                if kw.type in _SWIFT_HASHED_DECLARATION_WORDS:
                    words.add(_SWIFT_HASHED_DECLARATION_WORDS[kw.type])
    return ",".join(sorted(words))


def _swift_is_operator(node: "tree_sitter.Node") -> bool:
    """Whether a ``function_declaration`` declares an operator (``func +``):
    its name is an operator token, not an identifier. An operator's
    parameters take no argument labels -- ``a + b`` passes none -- so the
    words before their ``:`` are names, which a typed stable_id leaves out."""
    name = node.child_by_field_name("name")
    return name is not None and name.type != "simple_identifier"


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    module: str = "",
) -> FileAnalysis:
    """Extract symbols from a single Swift file, each type a stable id hashes
    written through the file's imports (:func:`_swift_type_names`) and each
    standard-library long form as its sugar (:func:`_swift_sugared`, which
    reads the file's declared type names from ``_SWIFT_DECLARED_TYPES``).

    ``module``: the module the file is compiled into (:class:`_SwiftModules`),
    written in front of every symbol's ``qualified_name`` (ADR-0064:
    ``App.Outer.Inner.go``). It is in no stable id and no symbol id (both hash
    ``Symbol.name`` and :func:`_swift_scope`), so it changes neither; ``""``,
    the unnamed module, adds nothing.
    """
    names = _swift_type_names(tree, source)
    declared = _SWIFT_DECLARED_TYPES.set(names.declared)
    try:
        with resolving_type_names(names):
            analysis = _extract_parsed_symbols(tree, source, file_path, run_id)
    finally:
        _SWIFT_DECLARED_TYPES.reset(declared)
    for symbol in analysis.symbols:
        node = analysis.node_for_symbol.get(symbol.id)
        qualified = symbol.qualified_name or symbol.name
        if node is not None:
            qualified = _swift_local_chain(node, source, qualified)
        symbol.qualified_name = f"{module}.{qualified}" if module else qualified
    return analysis


#: The declarations that own a body a LOCAL declaration can sit in, by the
#: name they give the scope (a closure has none, and adds nothing).
_SWIFT_NAMED_BODY_NODES: frozenset[str] = frozenset({
    "function_declaration", "init_declaration", "deinit_declaration", "subscript_declaration",
})


def _swift_local_chain(node: "tree_sitter.Node", source: bytes, qualified: str) -> str:
    """``qualified`` (the type chain and the name) with the functions,
    initialisers and subscripts that enclose the declaration put in their
    places (``shadowing.Shadow`` for a ``struct Shadow`` declared in ``func
    shadowing()``, ``Outer.run.helper`` for a local ``func helper`` of
    ``Outer.run``). Swift makes a local declaration visible inside that body
    only, and the shared lookup reads the scopes of a name from its qualified
    name: without the function, a local ``Shadow`` would be the module's
    ``Shadow`` to every file. A declaration in no body keeps ``qualified``."""
    labels: list[tuple[bool, str]] = []
    current = node.parent
    while current is not None:
        if current.type in ("class_declaration", "protocol_declaration"):
            name = current.child_by_field_name("name")
            if name is not None:
                labels.append((False, _swift_name(name, source)))
        elif current.type in _SWIFT_NAMED_BODY_NODES:
            if current.type == "init_declaration":
                labels.append((True, "init"))
            elif current.type == "deinit_declaration":
                labels.append((True, "deinit"))
            elif current.type == "subscript_declaration":
                labels.append((True, _subscript_name(current, source)))
            else:
                name = current.child_by_field_name("name")
                labels.append((True, _swift_name(name, source) if name is not None else ""))
        current = current.parent
    if not any(is_body for is_body, _ in labels):
        return qualified
    labels.reverse()
    types = ".".join(text for is_body, text in labels if not is_body)
    own = qualified[len(types) + 1:] if types and qualified.startswith(f"{types}.") else qualified
    return ".".join([*(text for _, text in labels if text), own])


def _extract_parsed_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
) -> FileAnalysis:
    """Extract symbols from a single Swift file."""
    analysis = FileAnalysis()
    # File-identity anchor for this file's symbols. ``file_path`` is the
    # repo-relative path (the extract override passes ``rel_path``). Folded into
    # make_typed_stable_id's containing slot so same-name functions/methods in
    # different files hash distinctly. Uses make_file_stable_id("swift", ...) — the
    # same value the file Symbol's own stable_id carries (history: WI-bokab).
    file_stable_id = make_file_stable_id("swift", normalize_path(file_path))

    for node in iter_tree(tree.root_node):
        # WI-higob: a class-level property's type joins the repo-wide
        # field-type registry (a separate ``if`` so the kind chain below
        # is untouched).
        if node.type in ("property_declaration", "protocol_property_declaration"):
            _register_swift_field_type(node, source, analysis)
        # Function declaration
        if node.type == "function_declaration":
            name_node = _find_child_by_field(node, "name")
            if not name_node:  # pragma: no cover - grammar fallback
                name_node = find_child_by_type(node, "simple_identifier")

            if name_node:
                func_name = _swift_name(name_node, source)
                enclosing_type = _get_enclosing_type(node, source)
                if enclosing_type:
                    full_name = f"{enclosing_type}.{func_name}"
                    kind = "method"
                else:
                    full_name = func_name
                    kind = "function"

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Extract signature
                signature = _extract_swift_signature(node, source)
                # WI-higob: the return-type registry's producer side. Keyed the
                # way java / kotlin / go key theirs (``<Owner>.<method>``, a
                # free function by its bare name), first writer wins in the
                # base aggregation, and the library-signature loader
                # (``load_library_signatures``; WI-lalot) feeds the same dict.
                _ret_type = _swift_return_type_name(node, source)
                if _ret_type is not None:
                    analysis.method_return_types.setdefault(full_name, _ret_type)
                modifiers = _extract_modifiers_swift(node)
                if any(c.type == "class" for c in node.children):
                    # A bare ``class func`` parses its ``class`` outside
                    # ``modifiers``: listed too, so a type member is one by
                    # its modifiers alone (WI-hinos: a call on an instance
                    # cannot reach it).
                    modifiers.append("class")

                # Typed stable_id (spec §6 typed tier): argument labels and
                # ``static`` / ``class`` / ``prefix`` / ``postfix`` hashed.
                norm_sig, decorators = _swift_callable_hashed(node, source)
                # INV-fabih: the full scope chain, not the nearest owner
                # (``full_name``) two nested owners share.
                stable_id = make_typed_stable_id(
                    kind, norm_sig, visibility_from_modifiers(modifiers),
                    decorators=decorators,
                    name=func_name, qualified_name=_swift_chain(node, source, func_name),
                    file_stable_id=file_stable_id,
                    is_async=declares_async(node),
                ) if norm_sig else None

                type_ancestors = _get_swift_type_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("swift", str(file_path), start_line, end_line, full_name, kind),
                    name=full_name,
                    kind=kind,
                    language="swift",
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
                    docstring=extract_preceding_doc_comment(node, source, "swift"),
                    modifiers=modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported=any(m in modifiers for m in ("public", "open")),
                    qualified_name=_make_swift_qualified_name(type_ancestors, func_name),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "swift"),
                    # INV-fatap: the labels a call must supply to reach THIS
                    # declaration. Carried as data rather than re-parsed from
                    # ``signature``, whose parameter types contain commas.
                    # ADR-0064: and its parameters (ADR-0058's arity home),
                    # by which the linkers keep the overloads that can take
                    # the number of arguments a call writes.
                    meta=_swift_callable_meta(node, source, modifiers),
                )
                analysis.add_symbol(symbol, node)
                # Register by qualified name only (AMB-METHOD invariant).
                # Methods are NOT registered by bare name to prevent
                # short-name collisions when multiple types define the
                # same method (append, filter, get). Bare calls fall
                # through to the NameResolver which handles ambiguity.
                # Top-level functions: full_name == func_name, so they're
                # still registered by their bare name.
                analysis.symbol_by_name[full_name] = symbol

        # Class declaration (class, struct, enum, protocol in tree-sitter-swift)
        elif node.type == "class_declaration":
            is_struct = find_child_by_type(node, "struct") is not None
            is_enum = find_child_by_type(node, "enum") is not None
            is_protocol = find_child_by_type(node, "protocol") is not None

            if is_struct:
                kind = "struct"
            elif is_enum:
                kind = "enum"
            elif is_protocol:  # pragma: no cover - protocols use protocol_declaration
                kind = "protocol"
            else:
                kind = "class"

            name_node = find_child_by_type(node, "type_identifier")

            if name_node:
                type_name = _swift_name(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                meta = _swift_type_meta(node, source)

                type_modifiers = _extract_modifiers_swift(node)
                type_ancestors = _get_swift_type_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("swift", str(file_path), start_line, end_line, type_name, kind),
                    name=type_name,
                    kind=kind,
                    language="swift",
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
                    # (the backstop's own value for a top-level type).
                    stable_id=scoped_table_stable_id(
                        kind=kind, lang="swift", path=file_path, name=type_name,
                        scope=_swift_scope(node, source),
                    ),
                    meta=meta,
                    modifiers=type_modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported=any(m in type_modifiers for m in ("public", "open")),
                    qualified_name=_make_swift_qualified_name(type_ancestors, type_name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[type_name] = symbol

        # Standalone protocol declaration (for older grammar versions)
        elif node.type == "protocol_declaration":
            name_node = find_child_by_type(node, "type_identifier")

            if name_node:
                type_name = _swift_name(name_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                meta = _swift_type_meta(node, source)

                proto_modifiers = _extract_modifiers_swift(node)
                type_ancestors = _get_swift_type_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("swift", str(file_path), start_line, end_line, type_name, "protocol"),
                    name=type_name,
                    kind="protocol",
                    language="swift",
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
                        kind="protocol", lang="swift", path=file_path, name=type_name,
                        scope=_swift_scope(node, source),
                    ),
                    meta=meta,
                    modifiers=proto_modifiers,
                    line_span=end_line - start_line + 1,
                    is_exported=any(m in proto_modifiers for m in ("public", "open")),
                    qualified_name=_make_swift_qualified_name(type_ancestors, type_name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[type_name] = symbol

        # ERROR node recovery: tree-sitter-swift fails on certain patterns
        # (preprocessor directives, _$ identifiers, @dynamicMemberLookup) and
        # produces ERROR nodes instead of class_declaration. Recover the class
        # name from the ERROR node's children when possible.
        elif node.type == "ERROR":
            recovered = _recover_class_from_error_node(node, source)
            if recovered:
                type_name, kind = recovered
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                type_ancestors = _get_swift_type_ancestors(node, source)
                symbol = Symbol(
                    id=make_symbol_id("swift", str(file_path), start_line, end_line, type_name, kind),
                    name=type_name,
                    kind=kind,
                    language="swift",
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
                        kind=kind, lang="swift", path=file_path, name=type_name,
                        scope=_swift_scope(node, source),
                    ),
                    line_span=end_line - start_line + 1,
                    qualified_name=_make_swift_qualified_name(type_ancestors, type_name),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[type_name] = symbol

        # Enum CASES, emitted as kind="field" (a case is a named value of the
        # type), the same choice the D and Nim analyzers make. Without them an
        # enum's only members are its methods and computed properties, and a
        # reverse slice from the enum returns it alone (WI-duguk).
        #
        # ``case green, blue`` is a SINGLE enum_entry carrying TWO
        # simple_identifier children, so this emits per IDENTIFIER, not per
        # entry — a per-entry loop drops every case after the first comma. An
        # associated-value case (``case rgb(Int, Int)``) keeps its types in a
        # sibling ``enum_type_parameters`` node, so the direct-child scan reads
        # the bare case name and nothing else.
        elif node.type == "enum_entry":
            enclosing_type = _get_enclosing_type(node, source)
            if enclosing_type:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                modifiers = _extract_modifiers_swift(node)
                type_ancestors = _get_swift_type_ancestors(node, source)
                for child in node.children:
                    if child.type != "simple_identifier":
                        continue
                    case_name = _swift_name(child, source)
                    full_name = f"{enclosing_type}.{case_name}"
                    qualified = _make_swift_qualified_name(
                        type_ancestors, case_name,
                    )
                    sym = Symbol(
                        id=make_symbol_id(
                            "swift", str(file_path), start_line, end_line,
                            full_name, "field",
                        ),
                        name=full_name,
                        kind="field",
                        language="swift",
                        path=str(file_path),
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        modifiers=modifiers,
                        stable_id=make_typed_stable_id(
                            "field", "",
                            visibility_from_modifiers(modifiers),
                            name=case_name,
                            qualified_name=_swift_chain(node, source, case_name),
                            file_stable_id=file_stable_id,
                        ),
                        line_span=end_line - start_line + 1,
                        # A case is as reachable as its enum; Swift has no
                        # per-case access modifier.
                        is_exported=True,
                        qualified_name=qualified,
                    )
                    analysis.add_symbol(sym, child)
                    analysis.symbol_by_name[full_name] = sym

        # Protocol REQUIREMENTS, so a reverse slice from a protocol finds more
        # than the container (WI-duguk).
        # A function requirement is a method; a property requirement is a
        # ``kind="property"`` rather than a ``field`` because ``{ get }`` is a
        # computed-access contract and never storage.
        elif node.type in (
            "protocol_function_declaration", "protocol_property_declaration",
        ):
            is_function = node.type == "protocol_function_declaration"
            if is_function:
                id_node = find_child_by_type(node, "simple_identifier")
            else:
                pat = find_child_by_type(node, "pattern")
                id_node = (
                    find_child_by_type(pat, "simple_identifier") if pat else None
                )
            enclosing_type = _get_enclosing_type(node, source)
            if id_node is not None and enclosing_type:
                member_name = _swift_name(id_node, source)
                full_name = f"{enclosing_type}.{member_name}"
                kind = "method" if is_function else "property"
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                modifiers = _extract_modifiers_swift(node)

                if is_function:
                    signature = _extract_swift_signature(node, source)
                    # WI-higob's registry, fed by a requirement as by a
                    # method (``<Protocol>.<method>``): a value typed by the
                    # protocol has the result its requirement declares.
                    _ret_type = _swift_return_type_name(node, source)
                    if _ret_type is not None:
                        analysis.method_return_types.setdefault(full_name, _ret_type)
                else:
                    # The declared type is the whole contract of a property
                    # requirement; read it from the same type_annotation slot
                    # the stored-property branch uses.
                    signature = _swift_annotation_type_text(
                        find_child_by_type(node, "type_annotation"), source,
                    )

                type_ancestors = _get_swift_type_ancestors(node, source)
                qualified = _make_swift_qualified_name(type_ancestors, member_name)
                sym = Symbol(
                    id=make_symbol_id(
                        "swift", str(file_path), start_line, end_line,
                        full_name, kind,
                    ),
                    name=full_name,
                    kind=kind,
                    language="swift",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    signature=signature,
                    modifiers=modifiers,
                    stable_id=make_typed_stable_id(
                        kind,
                        _swift_hashed_types(_swift_without_function_type_names(
                            signature or "", declaration=is_function)),
                        visibility_from_modifiers(modifiers),
                        decorators=_swift_member_decorators(node),
                        name=member_name,
                        qualified_name=_swift_chain(node, source, member_name),
                        file_stable_id=file_stable_id,
                        # WI-lijuv: ``func f()`` and ``func f() async`` are
                        # two requirements, as two such methods are.
                        is_async=is_function and declares_async(node),
                    ),
                    line_span=end_line - start_line + 1,
                    # Reachable exactly when the protocol is; a requirement
                    # carries no access modifier of its own.
                    is_exported=True,
                    qualified_name=qualified,
                    # WI-hinos: a function requirement's labels and parameters,
                    # as a method's, so the pass screens it by the call's
                    # labels and count like any overload.
                    meta=(
                        _swift_callable_meta(node, source, modifiers) if is_function
                        else _swift_static_meta(modifiers) or None
                    ),
                )
                analysis.add_symbol(sym, node)
                analysis.symbol_by_name[full_name] = sym

        # Computed property (var x: T { get { ... } })
        elif node.type == "property_declaration" and find_child_by_type(node, "computed_property"):
            pat = find_child_by_type(node, "pattern")
            if pat:
                id_node = find_child_by_type(pat, "simple_identifier")
                if id_node:
                    prop_name = _swift_name(id_node, source)
                    enclosing_type = _get_enclosing_type(node, source)
                    full_name = f"{enclosing_type}.{prop_name}" if enclosing_type else prop_name

                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    modifiers = _extract_modifiers_swift(node)

                    # Extract return type from type_annotation
                    ret_type = _swift_annotation_type_text(
                        find_child_by_type(node, "type_annotation"), source,
                    )
                    signature = f"() -> {ret_type}" if ret_type else None

                    type_ancestors = _get_swift_type_ancestors(node, source)
                    prop_qualified = _make_swift_qualified_name(type_ancestors, prop_name)
                    symbol = Symbol(
                        id=make_symbol_id("swift", str(file_path), start_line, end_line, full_name, "property"),
                        name=full_name,
                        kind="property",
                        language="swift",
                        path=str(file_path),
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        signature=signature,
                        modifiers=modifiers,
                        # The ADR-0035 producer formula (WI-tusad).
                        stable_id=make_typed_stable_id(
                            "property",
                            _swift_hashed_types(_swift_without_function_type_names(
                                signature or "", declaration=True)),
                            visibility_from_modifiers(modifiers),
                            decorators=_swift_member_decorators(node),
                            name=prop_name,
                            qualified_name=_swift_chain(node, source, prop_name),
                            file_stable_id=file_stable_id,
                        ),
                        line_span=end_line - start_line + 1,
                        is_exported=any(m in modifiers for m in ("public", "open")),
                        qualified_name=prop_qualified,
                        # A ``static`` / ``class var`` is a type member.
                        meta=_swift_static_meta(modifiers) or None,
                    )
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[full_name] = symbol

        # STORED properties / top-level bindings (history: WI-jusus).
        # A non-computed property_declaration (no computed_property child; those
        # match the branch above as kind="property") is either a STORED
        # property of a type body -> kind="field", or a top-level let/var ->
        # kind="variable". Swift reuses one property_declaration node for both AND
        # for method-/init-/closure-local bindings; the DIRECT parent
        # discriminates. A stored property's parent is a type body
        # (class_body/enum_class_body); a top-level binding's parent is
        # source_file; a local binding's parent is `statements`. We must gate on
        # the direct parent — NOT merely on `_get_enclosing_type` being truthy,
        # because a local inside a *method* also has an enclosing type and would
        # otherwise leak in as a field (INV-lanaz). Locals are skipped
        # (module-level-only contract).
        elif node.type == "property_declaration":
            pat = find_child_by_type(node, "pattern")
            id_node = find_child_by_type(pat, "simple_identifier") if pat else None
            parent_type = node.parent.type if node.parent is not None else ""
            is_top_level = parent_type == "source_file"
            enclosing_type = (
                _get_enclosing_type(node, source)
                if parent_type in _STORED_PROPERTY_BODY_TYPES
                else None
            )
            if id_node is not None and (enclosing_type or is_top_level):
                prop_name = _swift_name(id_node, source)
                if enclosing_type:
                    kind = "field"
                    full_name = f"{enclosing_type}.{prop_name}"
                else:
                    kind = "variable"
                    full_name = prop_name

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                modifiers = _extract_modifiers_swift(node)

                # Declared type from type_annotation (None for inferred `let x = 5`).
                prop_type = _swift_annotation_type_text(
                    find_child_by_type(node, "type_annotation"), source,
                )

                type_ancestors = _get_swift_type_ancestors(node, source)
                qualified = _make_swift_qualified_name(type_ancestors, prop_name)
                sym = Symbol(
                    id=make_symbol_id("swift", str(file_path), start_line, end_line, full_name, kind),
                    name=full_name,
                    kind=kind,
                    language="swift",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    signature=prop_type,
                    modifiers=modifiers,
                    meta={
                        **(
                            {"constructed_from": _sw_cf}
                            if (_sw_cf := constructed_from_callee(
                                _swift_call_head(_sw_init, source)
                                if (_sw_init := find_child_by_type(node, "call_expression"))
                                is not None else None,
                                source))
                            else {}
                        ),
                        # A ``static let`` / ``static var`` is a type member.
                        **(_swift_static_meta(modifiers) if enclosing_type else {}),
                    } or None,
                    stable_id=make_typed_stable_id(
                        kind, _swift_hashed_types(_swift_without_function_type_names(prop_type or "")),
                        visibility_from_modifiers(modifiers),
                        decorators=_swift_member_decorators(node),
                        name=prop_name,
                        qualified_name=_swift_chain(node, source, prop_name),
                        file_stable_id=file_stable_id,
                    ),
                    line_span=end_line - start_line + 1,
                    is_exported=any(m in modifiers for m in ("public", "open")),
                    qualified_name=qualified,
                )
                analysis.add_symbol(sym, node)
                analysis.symbol_by_name[full_name] = sym

        # Subscript declaration
        elif node.type == "subscript_declaration":
            sub_label = _subscript_name(node, source)
            enclosing_type = _get_enclosing_type(node, source)
            full_name = f"{enclosing_type}.{sub_label}" if enclosing_type else sub_label

            start_line = node.start_point[0] + 1
            end_line = node.end_point[0] + 1
            modifiers = _extract_modifiers_swift(node)
            signature = _extract_subscript_signature(node, source)

            type_ancestors = _get_swift_type_ancestors(node, source)
            sub_qualified = _make_swift_qualified_name(type_ancestors, sub_label)
            symbol = Symbol(
                id=make_symbol_id("swift", str(file_path), start_line, end_line, full_name, "subscript"),
                name=full_name,
                kind="subscript",
                language="swift",
                path=str(file_path),
                span=Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                origin_run_id=run_id,
                signature=signature,
                modifiers=modifiers,
                # The producer formula over the parameter types, so two
                # subscript overloads stay apart (WI-tusad).
                stable_id=make_typed_stable_id(
                    "subscript",
                    _swift_callable_hashed(node, source)[0]
                    or _swift_hashed_types(
                        _swift_without_function_type_names(signature or "", declaration=True)),
                    visibility_from_modifiers(modifiers),
                    decorators=_swift_member_decorators(node),
                    name=sub_label,
                    qualified_name=_swift_chain(node, source, sub_label),
                    file_stable_id=file_stable_id,
                ),
                line_span=end_line - start_line + 1,
                is_exported=any(m in modifiers for m in ("public", "open")),
                qualified_name=sub_qualified,
                cyclomatic_complexity=compute_cyclomatic_complexity(node, "swift"),
            )
            analysis.add_symbol(symbol, node)
            analysis.symbol_by_name[full_name] = symbol

        # Initialisers and deinitialisers get symbols of their own, so their
        # bodies' calls are not credited to the type (INV-bamij's fallback) and
        # a construction can land on the init it runs (WI-sogof).
        elif node.type in ("init_declaration", "deinit_declaration"):
            lifecycle = _swift_lifecycle_symbol(node, source, file_path, run_id, file_stable_id)
            if lifecycle is not None:
                analysis.add_symbol(lifecycle, node)
                analysis.symbol_by_name[lifecycle.name] = lifecycle

    return analysis


def _swift_lifecycle_symbol(
    node: "tree_sitter.Node", source: bytes, file_path: str, run_id: str,
    file_stable_id: str,
) -> Optional[Symbol]:
    """The symbol of an ``init`` / ``deinit`` declaration, or ``None`` outside a type.

    WI-sogof. An ``init`` -- designated, ``convenience``, ``required``,
    failable, or a protocol's requirement -- is ``kind="constructor"``, the
    registry's "Constructor / __init__ / init method" (and what
    :func:`~hypergumbo_core.symbol_kinds.is_initializer` keys on), named
    ``Type.init``: every init of a type shares that name, as overloaded methods
    share theirs, and is told apart by position (INV-midag) and by its argument
    labels (``meta["arg_labels"]``) and parameters (``meta["parameters"]``). A
    ``deinit`` is ``kind="method"`` named ``Type.deinit``: the registry has no
    destructor kind, and C++ / C# emit theirs as ``method`` (WI-binap). A
    declaration error recovery left outside any type is not emitted.

    The stable_id hashes :func:`_swift_scope` -- the enclosing types AND
    functions -- as a method of the same type does; the emitted
    ``qualified_name`` stays the type chain. Outside every function the two
    chains are equal, so only a function-local type's lifecycle ids differ
    from the type-chain formula.
    """
    enclosing_type = _get_enclosing_type(node, source)
    if not enclosing_type:
        return None
    is_init = node.type == "init_declaration"
    member = "init" if is_init else "deinit"
    kind = "constructor" if is_init else "method"
    full_name = f"{enclosing_type}.{member}"
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1
    modifiers = _extract_modifiers_swift(node)
    signature = _extract_swift_signature(node, source)
    qualified = _make_swift_qualified_name(_get_swift_type_ancestors(node, source), member)
    # A protocol's requirement carries no access modifier of its own and is as
    # reachable as the protocol, like the other requirements (WI-duguk).
    is_requirement = node.parent is not None and node.parent.type == "protocol_body"
    return Symbol(
        id=make_symbol_id("swift", str(file_path), start_line, end_line, full_name, kind),
        name=full_name,
        kind=kind,
        language="swift",
        path=str(file_path),
        span=Span(
            start_line=start_line,
            end_line=end_line,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        ),
        origin=PASS_ID,
        origin_run_id=run_id,
        # INV-fabih: the full type/function chain, as every other member
        # hashes. The type chain alone (``qualified``) is shared by two
        # ``struct Inner`` local to different functions, and by a local type
        # and a top-level one of its name.
        stable_id=make_typed_stable_id(
            kind,
            _swift_callable_hashed(node, source)[0] or "",
            visibility_from_modifiers(modifiers),
            name=member, qualified_name=_swift_chain(node, source, member),
            file_stable_id=file_stable_id,
            is_async=declares_async(node),
        ),
        signature=signature,
        docstring=extract_preceding_doc_comment(node, source, "swift"),
        modifiers=modifiers,
        line_span=end_line - start_line + 1,
        is_exported=is_requirement or any(m in modifiers for m in ("public", "open")),
        qualified_name=qualified,
        cyclomatic_complexity=compute_cyclomatic_complexity(node, "swift"),
        meta=_swift_callable_meta(node, source, modifiers) if is_init else None,
    )


def _swift_call_is_value_chain(call_node: "tree_sitter.Node", source: bytes) -> bool:
    """Is this call ``v.p.m()`` -- a member chain of 2+ hops on a VALUE head?

    WI-sulas. The receiver of such a call is ``v.p``, not ``v``, so the head
    must not name it. A ``self`` head (``self.a`` is typed as the enclosing
    type's field by :func:`_swift_receiver_expr_type`) and a
    TYPE head (``URLSession.shared.dataTask``, capitalised) are not value chains
    here. Depth counts the nested ``navigation_expression`` nodes down the
    operand side: ``v.m`` is 1, ``v.p.m`` is 2.
    """
    nav = find_child_by_type(_swift_call_head(call_node, source), "navigation_expression")
    depth = 0
    node: "tree_sitter.Node | None" = nav
    while node is not None and node.type == "navigation_expression":
        depth += 1
        node = node.children[0] if node.children else None
    if depth < 2 or node is None or node.type != "simple_identifier":
        return False
    head = _swift_name(node, source)
    return head != "self" and _swift_is_value_spelling(head)


def _extract_call_target(
    call_node: "tree_sitter.Node",
    source: bytes,
) -> tuple[str, str | None, bool]:
    """Extract the method name, receiver hint and receiver PRESENCE.

    For bare function calls like ``print("x")``, returns
    ``("print", None, False)``. For navigation calls like
    ``session.request(url)``, returns ``("request", "session", True)``. For
    chained calls like ``URLSession.shared.dataTask(with: url)``, returns
    ``("dataTask", "URLSession", True)``.

    THE THIRD ELEMENT IS NOT REDUNDANT WITH THE SECOND (INV-pirot). The hint is
    the first *simple_identifier* in the navigation chain, and a receiver that
    is an EXPRESSION contributes none: ``(o as! T).createFile(...)``,
    ``make().createFile(...)``, ``T(x).createFile(...)`` all walk to
    ``("createFile", None, True)``. Reading a ``None`` hint as "no receiver"
    would make every one of those a bare call, which is the shape that reaches
    the unresolved emit with no ``call_construct`` and lets a bare short name
    bind a catalogued sanitizer as a phantom barrier.

    Returns:
        (callee_name, receiver_hint, has_receiver) — callee_name is empty
        string if no identifier could be extracted.
    """
    # A split trailing-closure call is read at its head (``_swift_call_head``).
    call_node = _swift_call_head(call_node, source)
    generic = _swift_generic_head(call_node, source)
    if generic is not None:
        # ``T<X>.f()`` re-read from the grammar's comparison: ``T.f()``,
        # ``A.B<X>.f()`` as ``A.B.f()`` (the whole type, never ``A``).
        callee = call_node.children[0].children[1]
        return (_swift_name(callee, source), _swift_type_path(generic, source), True)
    # Case 1: Direct call — call_expression has a simple_identifier child
    id_node = find_child_by_type(call_node, "simple_identifier")
    if id_node:
        return (_swift_name(id_node, source), None, False)

    # Case 2: Navigation call — call_expression has a navigation_expression child
    nav_node = find_child_by_type(call_node, "navigation_expression")
    if not nav_node:
        # A call of no named callee: an immediately invoked closure
        # (``{ .. }()``), a call of a call's result (``mk()()``).
        return ("", None, False)

    # Walk the navigation chain to find the last navigation_suffix's identifier
    # (that's the method being called) and the first identifier (the receiver).
    method_name = ""
    receiver_parts: list[str] = []

    def _walk_nav(n: "tree_sitter.Node") -> None:
        nonlocal method_name
        for child in n.children:
            if child.type == "simple_identifier":
                # Collect as receiver part; the last one seen at the
                # top-level navigation_suffix is the method name.
                receiver_parts.append(_swift_name(child, source))
            elif child.type == "navigation_suffix":
                suffix_id = find_child_by_type(child, "simple_identifier")
                if suffix_id:
                    method_name = _swift_name(suffix_id, source)
            elif child.type == "navigation_expression":
                _walk_nav(child)
            elif child.type == "user_type":
                # ``Box<A, B>.make()``: the generic type, ``A.B<X, Y>.make()``
                # the whole of it (never ``A``).
                receiver_parts.append(without_type_arguments(node_text(child, source)))

    _walk_nav(nav_node)

    if method_name:
        # receiver_hint is the first identifier in the chain
        # (e.g. "URLSession" from URLSession.shared.dataTask)
        receiver_hint = receiver_parts[0] if receiver_parts else None
        # A VALUE CHAIN IS NOT TYPED BY ITS HEAD (WI-sulas). For ``v.p.m()``
        # the receiver is ``v.p``, and naming ``v`` would make the emit site
        # stamp typeof(v): ``ch.pipeline.addHandler`` would put ``Channel`` in
        # the module slot (the receiver is a ChannelPipeline), and
        # ``s.db.save()`` with ``s: Store`` would resolve to ``Store.save``.
        # With no hint the receiver EXPRESSION is typed by the walker that
        # types expression receivers, which answers or stays silent. Not
        # affected: a single hop (``v.m()``), a ``self`` head (``self.a`` is
        # typed as the enclosing type's field by ``_swift_receiver_expr_type``)
        # and a TYPE head (``URLSession.shared.dataTask``).
        if receiver_hint is not None and _swift_call_is_value_chain(call_node, source):
            receiver_hint = None
        # ``nav_node`` exists, so there IS a receiver expression -- whether or
        # not it contributed an identifier we can name.
        return (method_name, receiver_hint, True)

    # Fallback: if no navigation_suffix found, use the first simple_identifier
    if receiver_parts:  # pragma: no cover - navigation_expression always has suffix
        return (receiver_parts[0], None, False)

    return ("", None, False)  # pragma: no cover


def _swift_implicit_member(call: "tree_sitter.Node", source: bytes) -> str | None:
    """The member an IMPLICIT member call names (``.make()``, ``.run { }``,
    ``.init(x: 1)``: a ``prefix_expression`` of a ``.`` and a name), or
    ``None`` for any other call. Its owner is the type the context expects,
    which the call does not write."""
    head = _swift_call_head(call, source)
    prefix = find_child_by_type(head, "prefix_expression")
    if (
        prefix is None or not prefix.children or prefix.children[0].type != "."
        or _swift_generic_head(head, source) is not None
    ):
        return None
    name = find_child_by_type(prefix, "simple_identifier")
    return _swift_name(name, source) if name is not None else None


def _swift_nav_receiver(
    call: "tree_sitter.Node",
    source: bytes,
) -> "tree_sitter.Node | None":
    """The receiver EXPRESSION node of a navigation call, or ``None``.

    WI-higob. ``_extract_call_target`` reports the receiver's first
    *simple_identifier*, which a receiver that is an expression does not have.
    This returns the node itself so its type can be computed rather than named.
    """
    head = _swift_call_head(call, source)
    generic = _swift_generic_head(head, source)
    if generic is not None:
        return generic
    nav = find_child_by_type(head, "navigation_expression")
    if nav is None:  # pragma: no cover - the caller only asks about nav calls
        return None
    return next(
        (c for c in nav.children if c.is_named and c.type != "navigation_suffix"),
        None,
    )


class _SwiftTyping(NamedTuple):
    """What the expression walker may ask about names, bound to ONE position.

    The four lookups below are the whole of what an expression's type depends
    on, each walking base classes, so the walker types what is reached through
    a base class or a second hop, not only a bare name, ``self.<property>`` and
    ``<owner>.<method>`` on the enclosing type (WI-hojib):

    * ``name``: a bare name -- the innermost visible binding, then the enclosing
      type's members, then the file's globals (``_type_of``);
    * ``field``: a member of the enclosing type (``self.<property>``);
    * ``member``: ``(type, name)`` -- the declared type of that type's member;
    * ``returns``: ``(type, method)`` -- what that type's method returns, and with
      type ``None`` what a free function of that name returns.
    """

    name: Callable[[str], "str | None"]
    field: Callable[[str], "str | None"]
    member: Callable[[str, str], "str | None"]
    returns: Callable[["str | None", str], "str | None"]


#: How many calls and member steps :func:`_swift_receiver_expr_type` and
#: :func:`_swift_call_type` follow into one expression. A chain longer than
#: this names no type: the two recurse into each other once per step, and a
#: generated chain thousands of steps long exhausted Python's stack and lost
#: its file's edges.
_SWIFT_TYPE_WALK_DEPTH = 64


def _swift_receiver_expr_type(
    node: "tree_sitter.Node | None",
    source: bytes,
    env: _SwiftTyping,
    depth: int = 0,
) -> str | None:
    """The TYPE an expression evaluates to, or ``None`` when nothing names it.

    WI-higob. The wrappers that carry no type of their own -- ``try``,
    ``await``, parentheses -- are stripped; a cast names its type outright; a
    call is typed by :func:`_swift_call_type`, which recurses back here for its
    own receiver, so ``a.b().c().d()`` is walked rather than one level being
    special-cased. A generic constructor (``constructor_expression``) names
    its type as a plain one does, and a bare name is looked up in the scope
    map (WI-mofil). A parenthesised TUPLE (more than one element) is not a
    receiver type the catalogue knows and yields ``None``, as does a cast to a
    collection (``o as! [String]``) -- ``_swift_bare_type`` is the one rule for
    which spellings are receiver types.

    A ``self.<property>`` head is typed here too (WI-dodop). ``self`` parses as
    ``self_expression`` rather than ``simple_identifier``, so
    ``_extract_call_target`` collects nothing into ``receiver_parts`` and
    reports ``receiver_hint=None`` -- without this, writing ``self.`` in front
    of a property would lose the type for the IDENTICAL call (``db.write(x)``
    typed, ``self.db.write(x)`` not); vapor writes ``self.`` often.

    ``env.field`` and NOT ``env.name`` for that case, and the distinction
    is load-bearing: ``name`` consults scoped locals BEFORE the enclosing type's
    members, but ``self.db`` means the FIELD whatever a local happens to be
    called. Resolving it through ``name`` would stamp a confidently wrong type on
    a shadowed name -- and ``method_call_recovery`` step 3a treats a stamped
    ``receiver_type_hint`` as grounds to REFUTE a class hint, so a wrong stamp
    does not merely fail to help, it DELETES a correct recovery.

    The rest is typed by what each expression evaluates to (WI-hojib):

    * a member chain on a value (``config.fileManager``, ``self.inner.session``)
      is the head's type, then that type's DECLARED member (``env.member``,
      through its bases). A member the head's type does not declare, or a head
      that is a TYPE (``FileManager.default``, a static member), names nothing.
      An optional chain (``a?.b``) parses as the same node and evaluates to the
      wrapped type, which is what an optional's reader already strips to;
    * a literal is its default type (``_SWIFT_LITERAL_TYPES``);
    * ``a ?? b`` and ``c ? a : b`` are the type EVERY operand agrees on. One
      known operand does not decide: a literal's type is contextual (``""`` is
      a Substring beside a Substring), and an upcast to a protocol is invisible
      from the operand that is not upcast.
    """
    if depth > _SWIFT_TYPE_WALK_DEPTH:
        return None
    while node is not None:
        if node.type in ("try_expression", "await_expression", "tuple_expression"):
            # ``try_operator`` is a NAMED child of ``try_expression``; the
            # ``await`` keyword and the parentheses are not.
            inner = [
                c for c in node.children
                if c.is_named and c.type != "try_operator"
            ]
            node = inner[0] if len(inner) == 1 else None
            continue
        if node.type == "postfix_expression" and any(
            c.type == "bang" for c in node.children
        ):
            # WI-silos: a force unwrap ``x!`` evaluates to ``x``'s type, which
            # an optional's reader already strips to the wrapped type
            # (``let m = self.manager!``). Only ``!``: another postfix
            # operator (``a...``, a partial range) changes the type.
            inner = [c for c in node.children if c.is_named and c.type != "bang"]
            node = inner[0] if len(inner) == 1 else None
            continue
        if node.type == "as_expression":
            cast_to = find_child_by_type(node, "user_type")
            return (
                _swift_bare_type(node_text(cast_to, source))
                if cast_to is not None else None
            )
        if node.type == "constructor_expression":
            # WI-mofil: a GENERIC constructor (``ManagedAtomic<Bool>(false)``)
            # parses as ``constructor_expression``, not ``call_expression``, so
            # it needs this arm to be typed as ``Store()`` is. Its ``user_type``
            # names the type; a collection (``[String](...)``) has none and
            # stays a refusal, through the same ``_swift_bare_type`` rule.
            built = find_child_by_type(node, "user_type")
            return (
                _swift_bare_type(node_text(built, source))
                if built is not None else None
            )
        if node.type in _SWIFT_LITERAL_TYPES:
            return _SWIFT_LITERAL_TYPES[node.type]
        if node.type in ("nil_coalescing_expression", "ternary_expression"):
            operands = node.named_children
            if node.type == "ternary_expression":
                operands = operands[1:]  # the condition is not a value of the result
            types = [_swift_receiver_expr_type(o, source, env, depth + 1) for o in operands]
            if types and types[0] is not None and all(t == types[0] for t in types):
                return types[0]
            return None
        if node.type == "simple_identifier":
            # WI-mofil: a bare NAME (``let t = s``, ``guard let fm = maybe``)
            # evaluates to whatever the scope map says that name is.
            return env.name(_swift_name(node, source))
        if node.type == "call_expression":
            if _is_subscript(node, source):
                return None  # an element's type is not tracked
            return _swift_call_type(node, source, env, depth + 1)
        generic = _swift_generic_comparison_call(node, source)
        if generic is not None:
            return _swift_call_type(generic[0], source, env, depth + 1)  # ``T<X>.f()``
        if node.type == "navigation_expression":
            head = node.children[0] if node.children else None
            suffix = find_child_by_type(node, "navigation_suffix")
            ident = (
                find_child_by_type(suffix, "simple_identifier")
                if suffix is not None else None
            )
            if head is None or ident is None:
                return None
            member = _swift_name(ident, source)
            if head.type == "self_expression":
                return env.field(member)
            owner = _swift_receiver_expr_type(head, source, env, depth + 1)
            return env.member(owner, member) if owner is not None else None
        return None
    return None


def _swift_call_type(
    call: "tree_sitter.Node",
    source: bytes,
    env: _SwiftTyping,
    depth: int = 0,
) -> str | None:
    """The TYPE a ``call_expression`` evaluates to, or ``None``.

    WI-higob. A bare capitalised callee is a constructor and evaluates to its
    own type; a method call is looked up in the return-type registry under
    ``<owner>.<method>``, where the owner is the receiver's type -- from the
    scope map for a named receiver, from the head itself for a capitalised one,
    and from :func:`_swift_receiver_expr_type` when the receiver is an
    expression. A bare lowercase callee is looked up on the enclosing type
    and then as a free function. Recursion terminates on the AST: each step
    descends into a strictly smaller subtree, and stops after
    ``_SWIFT_TYPE_WALK_DEPTH`` steps (``depth`` counts them).

    WI-hojib. ``env.returns`` walks the owner's BASES: Alamofire's test
    subclasses call ``stored(Session())``, declared on ``BaseTestCase``, and
    XCTest's ``expectation(description:)`` is declared on ``XCTestCase`` (a
    library row), and the enclosing type's own key would miss both. A ``self``
    receiver is the implicit self -- ``self.m()`` is the call ``m()`` -- and
    ``init`` constructs its owner (``self.init()`` in a static method,
    ``T.init(...)``). A constructor spelled ``_T(...)`` is a constructor
    (``_swift_is_type_spelling``), and ``Self(...)`` constructs the enclosing
    type, as a ``-> Self`` return type does.
    """
    callee_name, receiver_hint, has_receiver = _extract_call_target(call, source)
    if not callee_name:
        # ``{ .. }()``, ``mk()()``: no callee is named, no type is known.
        return None
    if has_receiver:
        owner = env.name(receiver_hint) if receiver_hint else None
        if owner is None and receiver_hint is not None and _swift_is_type_spelling(receiver_hint):
            # A type the receiver writes is the owner, ``A.B`` read as the
            # registry keys it (``B``); a value chain on a type head
            # (``FileManager.default``) is typed by its head.
            written = _swift_written_type(_swift_nav_receiver(call, source), source)
            owner = written.rsplit(".", 1)[-1] if written is not None else receiver_hint
        if owner is None and receiver_hint is None:
            receiver = _swift_nav_receiver(call, source)
            if receiver is not None and receiver.type == "self_expression":
                owner = _get_enclosing_type(call, source)
            else:
                owner = _swift_receiver_expr_type(receiver, source, env, depth + 1)
        if owner == "Self":
            # ``Self.init(...)`` / ``Self.make()``: the enclosing type, as a
            # ``-> Self`` return type names it -- never a type called ``Self``.
            owner = _get_enclosing_type(call, source)
        if owner is None:
            return None
        # Generics are stripped the same way the module slot strips them:
        # the registry is keyed by the bare owner name.
        owner = owner.split("<", 1)[0]
        if callee_name == "init":
            return owner
        return env.returns(owner, callee_name)
    if callee_name == "Self":
        return _get_enclosing_type(call, source)
    if _swift_is_type_spelling(callee_name):
        return callee_name  # a constructor evaluates to its own type
    enclosing = _get_enclosing_type(call, source)
    found = env.returns(enclosing, callee_name) if enclosing else None
    return found if found is not None else env.returns(None, callee_name)


def _swift_call_result_type(
    node: "tree_sitter.Node",
    source: bytes,
    env: _SwiftTyping,
    children: "list[tree_sitter.Node] | None" = None,
) -> str | None:
    """The type of the expression a ``property_declaration`` is initialised with.

    WI-higob. ``let s = store.session()`` looks up ``<type of store>.session``;
    ``let s = Store.make()`` looks up ``Store.make``; a bare ``let s =
    makeSession()`` inside a type looks up ``<enclosing type>.makeSession`` and
    then the free function. The initialiser is typed by the shared expression
    walker, so a chained initialiser (``let s = Store().session()``) and a cast
    (``let fm = o as! FileManager``) are typed by the same rule that types a
    chained RECEIVER. Anything the registry does
    not hold yields ``None`` -- the local stays untyped, which is what an
    unknown result means.

    ``children`` (WI-silos) restricts the read to one clause of a
    multi-binding declaration (``_swift_declaration_clauses``). The walker's
    field resolver (WI-silos) types a ``self.<property>`` initialiser the way
    the emit site types a ``self.<property>`` receiver: one walker, one answer.
    """
    for child in node.children if children is None else children:
        vtype = _swift_receiver_expr_type(child, source, env)
        if vtype is not None:
            return vtype
    return None


def _swift_condition_bindings(
    node: "tree_sitter.Node",
) -> list[tuple["tree_sitter.Node", "tree_sitter.Node | None", "tree_sitter.Node | None"]]:
    """Every ``let`` / ``var`` clause of an ``if`` / ``guard`` / ``while`` condition.

    Returns ``(name, annotation, rhs)`` per clause; ``annotation`` is the
    clause's ``type_annotation`` node and ``rhs`` the expression after its
    ``=``, either ``None`` when absent (``if let s`` shorthand has neither).

    WI-mofil. The grammar lays a condition out FLAT -- clauses are runs of
    siblings separated by top-level ``,`` tokens, ending at the body's
    ``statements`` (or ``{`` / ``else``). Taking the condition's FIRST
    ``simple_identifier`` and its FIRST ``=`` would go wrong: in ``if flag, let
    s = f()`` it would type ``flag`` as ``f()``'s result, in ``if let a = f(),
    let b = g()`` it would never bind ``b``, and in ``if case let .some(x) = y``
    it would bind the case NAME ``some``. A clause is read here only when it OPENS
    with ``let`` / ``var`` followed by a name; a ``case`` clause (an enum
    payload, typed by nothing here) and a boolean clause bind nothing.
    """
    clauses: list[list["tree_sitter.Node"]] = [[]]
    for child in node.children:
        if child.type in ("statements", "{", "else"):
            break
        if child.type == ",":
            clauses.append([])
        else:
            clauses[-1].append(child)
    out: list[tuple["tree_sitter.Node", "tree_sitter.Node | None", "tree_sitter.Node | None"]] = []
    for clause in clauses:
        # The keyword (``if`` / ``guard`` / ``while``) opens the first clause.
        body = [c for c in clause if c.type not in ("if", "guard", "while")]
        if (
            len(body) < 2
            or body[0].type != "value_binding_pattern"
            or body[1].type != "simple_identifier"
        ):
            continue
        annotation = next((c for c in body[2:3] if c.type == "type_annotation"), None)
        eq = next((i for i, c in enumerate(body) if c.type == "="), None)
        rhs = (
            next((c for c in body[eq + 1:] if c.is_named), None)
            if eq is not None else None
        )
        out.append((body[1], annotation, rhs))
    return out


def _swift_pattern_names(
    pattern: "tree_sitter.Node", *, binding: bool,
) -> list["tree_sitter.Node"]:
    """The ``simple_identifier`` nodes a ``pattern`` BINDS (WI-silos).

    ``binding`` says whether the context already binds a bare name -- a
    declaration's pattern, a ``for`` loop variable -- or whether a ``let`` /
    ``var`` must say so, as in a ``case`` pattern, where a bare name is an
    EXPRESSION pattern that reads the outer name (``case .third(g)``). A
    ``value_binding_pattern`` child turns binding on for its pattern and every
    pattern nested in it (``case let .other(w, k)``). A name is bound only when
    it is its pattern's whole content: a pattern that also holds a ``.`` or a
    type is an enum-case or type pattern, and its identifier is the CASE name
    (``.some``), never a variable.
    """
    binding = binding or any(c.type == "value_binding_pattern" for c in pattern.children)
    named = [c for c in pattern.named_children if c.type != "value_binding_pattern"]
    if (
        binding
        and len(named) == 1
        and named[0].type == "simple_identifier"
        and not any(c.type == "." for c in pattern.children)
    ):
        return [named[0]]
    out: list["tree_sitter.Node"] = []
    for c in named:
        if c.type == "pattern":
            out.extend(_swift_pattern_names(c, binding=binding))
    return out


def _swift_condition_case_names(node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """Every name a ``case`` clause of an ``if`` / ``guard`` / ``while`` condition binds.

    WI-silos. The grammar lays a case clause out FLAT, like the rest of the
    condition: ``if case let .some(x) = y`` is ``case``, a
    ``value_binding_pattern``, ``.``, the case name, then ``pattern`` (``x``);
    ``guard case .a(let p, var q) = r`` puts each ``let`` inside its own
    ``pattern``. A clause runs from ``case`` to its ``=``; a ``let`` / ``var``
    between them makes every pattern after it binding. The commas inside a
    payload are top-level tokens here, which is why this does not reuse
    ``_swift_condition_bindings``' comma split.
    """
    out: list["tree_sitter.Node"] = []
    in_case = False
    case_let = False
    for child in node.children:
        if child.type in ("statements", "{", "else"):
            break
        if child.type == "case":
            in_case, case_let = True, False
        elif child.type == "=":
            in_case = False
        elif in_case and child.type == "value_binding_pattern":
            case_let = True
        elif in_case and child.type == "pattern":
            out.extend(_swift_pattern_names(child, binding=case_let))
    return out


def _swift_declaration_clauses(node: "tree_sitter.Node") -> list[list["tree_sitter.Node"]]:
    """A ``property_declaration``'s children, split into one list per declared clause.

    WI-silos. ``let a = FileManager(), b = bar()`` is ONE declaration node whose
    children run ``pattern = expr , pattern = expr``. Read whole, the
    declaration reader would take the LAST pattern's name and the FIRST
    constructor's type, stamping ``FileManager`` on ``b`` and leaving ``a``
    unbound. A comma
    inside an initialiser is nested in its expression, so a top-level ``,``
    separates clauses. A single-clause declaration yields its children
    unchanged.
    """
    clauses: list[list["tree_sitter.Node"]] = [[]]
    for child in node.children:
        if child.type == ",":
            clauses.append([])
        else:
            clauses[-1].append(child)
    return clauses


def _extract_var_type(
    node: "tree_sitter.Node",
    source: bytes,
    children: "list[tree_sitter.Node] | None" = None,
) -> tuple[str | None, str | None]:
    """Extract variable name and type from a property_declaration node.

    Returns (var_name, type_name). Type is inferred from:
    1. Explicit type annotation: ``let x: Store = ...`` → ("x", "Store")
    2. Constructor call: ``let x = Store()`` → ("x", "Store")
    3. No type available: ``let x = compute()`` → ("x", None)

    ``children`` (WI-silos) restricts the read to one clause of a
    multi-binding declaration (``_swift_declaration_clauses``).
    """
    var_name: str | None = None
    type_name: str | None = None

    for child in node.children if children is None else children:
        if child.type == "pattern":
            # The pattern contains the variable name
            id_node = find_child_by_type(child, "simple_identifier")
            if id_node:
                var_name = _swift_name(id_node, source)
            elif child.named_child_count == 0:  # pragma: no cover
                # pattern IS the identifier text
                var_name = _swift_name(child, source)  # pragma: no cover
        elif child.type == "type_annotation":
            # Explicit type: `: Store`, `: String`, `: Int`
            type_node = find_child_by_type(child, "user_type")
            if type_node:
                type_name = node_text(type_node, source)
            else:
                # WI-higob: ``var task: URLSessionTask?`` -- an optional
                # annotation names its wrapped type; the receiver typing is
                # the same (the call is ``task?.resume()`` or follows a
                # ``guard let``).
                opt_node = find_child_by_type(child, "optional_type")
                if opt_node is not None:
                    type_name = _swift_bare_type(node_text(opt_node, source))
        elif child.type == "call_expression" and type_name is None:
            # Constructor call: `Store()`, `URLSession()`, and
            # `Store(a) { .. }`, which the grammar splits here
            # (``_swift_call_head``). Extract the type from the constructor name
            id_node = find_child_by_type(_swift_call_head(child, source), "simple_identifier")
            if id_node:
                ctor_name = _swift_name(id_node, source)
                # Constructor calls start with uppercase (WI-hojib: after any
                # leading ``_`` -- ``_URLEncodedFormDecoder(...)``).
                if ctor_name == "Self":
                    # WI-hojib: ``Self(...)`` constructs the enclosing type,
                    # as a ``-> Self`` return type names it.
                    type_name = _get_enclosing_type(node, source)
                elif ctor_name and _swift_is_type_spelling(ctor_name):
                    type_name = ctor_name
        elif child.type == "navigation_expression" and type_name is None:
            # INV-kotob: ``Type.member`` with a capitalised head and a
            # lowercase member is a singleton (``FileManager.default``,
            # ``URLSession.shared``) or an enum case (``Method.get``), and
            # its value IS a ``Type``. A nested head (``A.b.c``) or a
            # capitalised member (``String.Encoding``) is left untyped.
            head = find_child_by_type(child, "simple_identifier")
            suffix = find_child_by_type(child, "navigation_suffix")
            member = find_child_by_type(suffix, "simple_identifier") if suffix else None
            if head is not None and member is not None:
                head_text = _swift_name(head, source)
                member_text = _swift_name(member, source)
                if _swift_is_type_spelling(head_text) and member_text == "self":
                    # ``Box.self`` is the type itself: a ``Box.Type``.
                    type_name = f"{head_text}.Type"
                elif (
                    _swift_is_type_spelling(head_text)
                    and _swift_is_value_spelling(member_text)
                ):
                    type_name = head_text

    return (var_name, type_name)


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    local_symbols: dict[str, Symbol],
    global_symbols: dict[str, Symbol],
    run_id: str,
    resolver: "NameResolver",
    method_return_type_registry: dict[str, str] | None = None,
    field_type_registry: dict[str, dict[str, str]] | None = None,
    file_symbols: "list[Symbol] | None" = None,
    initializers: dict[str, list[Symbol]] | None = None,
    type_decls: dict[str, list[Symbol]] | None = None,
    local_types: "set[str] | frozenset[str] | None" = None,
    module_of: "Callable[[str], str] | None" = None,
    file_imports: "dict[str, set[str]] | None" = None,
    type_parameters: "dict[str, frozenset[str]] | None" = None,
    typealiases: "set[str] | frozenset[str] | None" = None,
) -> list[Edge]:
    """Extract call and import edges from a file.

    ``method_return_type_registry`` (WI-higob): ``<Owner>.<method>`` -> the
    bare type the method returns, aggregated over the repo in Pass 1 and
    also fed with library rows (``load_library_signatures``; WI-lalot). Read when a local is
    bound to a call result so ``let s = store.session()`` types ``s``.
    ``field_type_registry`` (WI-higob): ``<Type>`` -> ``{property: type}`` for
    every class-level property in the repo, read for a bare receiver inside
    a type's method that no scope types -- BEFORE the file's globals
    (WI-tagir) -- and for a member chain's member (WI-hojib), through the
    owning type and its base classes, after this file's own members.
    ``initializers`` (WI-sogof): every ``init`` symbol of the run by its owner's
    last name segment, and ``type_decls`` every nominal type symbol by name --
    the construction chooser's candidates, and the declarations that tell
    same-named types' inits apart. ``local_types`` (WI-kipof): the ids of every
    type of the run declared inside a function, closure or accessor -- never
    visible by name outside it, so never a construction's type unless this
    file's lexical lookup reaches it. ``module_of``: the module of a file by
    its path (:class:`_SwiftModules`; ``""`` for every file when not given),
    and ``file_imports`` the modules each file imports: an ``init`` declared
    in an extension is a delegation's candidate when the extension sees the
    type and the call's file sees the extension (:func:`_swift_sees`).
    ``type_parameters``:
    the generic parameter names in scope at each init and type of the run,
    by symbol id, and ``typealiases`` every typealias name the run declares:
    what an init's parameter type may be, for a closure argument
    (:func:`_swift_closure_named`).
    """
    # Every declaration of this file, by position (INV-midag): ``local_symbols``
    # keeps ONE symbol per qualified name, and overloads share one.
    decl_index = symbols_at(
        file_symbols if file_symbols is not None
        else list({s.id: s for s in local_symbols.values()}.values()))
    if method_return_type_registry is None:
        method_return_type_registry = {}
    if field_type_registry is None:
        field_type_registry = {}
    if initializers is None:
        initializers = {}
    if type_decls is None:
        type_decls = {}
    if local_types is None:
        local_types = frozenset()
    if module_of is None:
        module_of = _no_module
    if file_imports is None:
        file_imports = {}
    if type_parameters is None:
        type_parameters = {}
    if typealiases is None:
        typealiases = frozenset()
    _caller_path = str(file_path)
    edges: list[Edge] = []
    file_id = make_file_id("swift", str(file_path))
    file_anchor = file_anchor_symbol("swift", str(file_path), PASS_ID, run_id)

    # Build variable → type mapping for receiver type tracking (ADR-0017 §1c)
    var_types: dict[str, str] = {}
    # Receiver types are SCOPED: one map per scope (``_is_scope``: every
    # callable body and block, ``_SWIFT_SCOPE_NODES`` / ``_SWIFT_BLOCK_NODES``),
    # true globals in ``var_types``, so a ``let s`` in one method never types
    # ``s.fileExists`` in the next (WI-higob; kotlin keeps a scope stack for
    # the same reason, objc keys by body span). Lookups walk innermost-first,
    # then the enclosing type's members, then the file level.
    # Scope membership follows the exact PARENT CHAIN, never byte-span
    # containment: in a file tree-sitter recovers with ERROR nodes
    # (INV-bisok) a function_declaration's span can swallow the
    # class body, and a class property bound by span would land in that
    # function, hidden from every method outside it. A declaration whose chain
    # reaches a class / protocol / ERROR before any scope is a type member or
    # a global (``_bind``).
    # A scoped binding is VISIBLE FROM a byte offset -- the end of its
    # declaration -- and a lookup takes the latest binding visible at the use
    # (WI-mofil). Keyed by name alone, a later ``let container = KDC<K>(...)``
    # would retype a use of the field ``container`` above it, and
    # ``let s = s.session()`` would read its own initialiser's ``s`` as the
    # local. File-level declarations stay position-free: a global is visible
    # throughout.
    # A binding is ``(visible_from, visible_to, type)`` and its TYPE MAY BE
    # ``None`` (WI-silos). A declaration the pass cannot type -- an unannotated
    # closure parameter, a local no registry types, a loop variable, a
    # ``catch`` / ``case let`` / tuple name -- is still a declaration: it
    # SHADOWS, and the innermost visible binding answers, typed or not. With no
    # entry for it, the lookup would fall THROUGH to the outer binding or the
    # field and stamp that type on a different variable.
    # ``visible_to`` closes an ``if`` clause's binding at the ``else``. Keys are
    # ``(type, start, end)``: a block and the ``if`` that is its only statement
    # share a span, and a closure called as a block's first statement shares
    # its start.
    _scoped_types: dict[_ScopeKey, dict[str, list[tuple[int, int, str | None]]]] = {}
    # WI-tagir: this file's type MEMBERS, by owning type: ``{owner: {name: type
    # | None}}``. ``var_types`` holds true globals only.
    _file_members: dict[str, dict[str, str | None]] = {}
    # ... and by the DECLARATION that holds them, for the lookup from inside it.
    _decl_members: dict[_ScopeKey, dict[str, str | None]] = {}
    _forever = len(source) + 1

    def _is_scope(n: "tree_sitter.Node") -> bool:
        if n.type in _SWIFT_SCOPE_NODES:
            return True
        # WI-silos: a block is a scope, but not one error recovery built: a
        # ``statements`` directly under an ERROR is not a body the source
        # wrote, and the ERROR rule below applies to it instead.
        return n.type in _SWIFT_BLOCK_NODES and not (
            n.type == "statements" and n.parent is not None and n.parent.type == "ERROR"
        )

    def _function_ancestors(n: "tree_sitter.Node", *, through_errors: bool) -> list[_ScopeKey]:
        # ERROR nodes cut both ways. A DECLARATION under one is file-level:
        # error recovery cannot be trusted to have attached it to the right
        # function (a class property can land under ERRORs inside a function
        # whose span swallowed the class). A LOOKUP walks through them: a call
        # inside an error-recovered body still belongs to the function that
        # encloses it, and stopping at the ERROR would lose that function's
        # own parameters (``request.logger.info`` with ``request`` a parameter).
        chain: list[_ScopeKey] = []
        cur = n.parent
        while cur is not None:
            # Every callable BODY is a scope -- its parameters and locals are
            # invisible outside it, so a closure-local ``let`` stays out of the
            # enclosing function's map and an init / subscript / accessor
            # local never types that name across the file (WI-mofil). So is
            # every BLOCK (``_SWIFT_BLOCK_NODES``; WI-silos).
            if _is_scope(cur):
                chain.append((cur.type, cur.start_byte, cur.end_byte))
            elif cur.type in ("class_declaration", "protocol_declaration"):
                break
            elif cur.type == "ERROR" and not through_errors:
                break
            cur = cur.parent
        return chain

    def _bind(
        n: "tree_sitter.Node", name: str, vtype: str | None, visible_from: int,
        visible_to: int = _forever,
    ) -> None:
        # The binding lands in the innermost scope enclosing ``n``.
        # A declaration in no scope is a type's MEMBER or a true global, kept
        # in separate maps (WI-tagir). A member is recorded
        # under its declaration (``_decl_members``) and its owner's name
        # (``_file_members``), typed or not -- an untyped member is still that
        # type's member and shadows a same-named global inside it -- first
        # writer winning by name, as in Pass 1's registry. A global stays
        # typed-only and position-free.
        chain = _function_ancestors(n, through_errors=False)
        if not chain:
            decl = _swift_member_declaration(n)
            name_node = decl.child_by_field_name("name") if decl is not None else None
            if decl is None or name_node is None:
                if vtype is not None:
                    var_types[name] = vtype
                return
            vtype = _swift_member_type(n, source, vtype)
            _decl_members.setdefault(
                (decl.type, decl.start_byte, decl.end_byte), {},
            ).setdefault(name, vtype)
            _file_members.setdefault(_swift_name(name_node, source), {}).setdefault(name, vtype)
            return
        _scoped_types.setdefault(chain[0], {}).setdefault(name, []).append(
            (visible_from, visible_to, vtype),
        )

    def _enclosing_decl(n: "tree_sitter.Node") -> "tuple[str, _ScopeKey] | None":
        # The innermost type declaration around a USE: its name, and its key in
        # ``_decl_members``. Through ERROR nodes, as ``_get_enclosing_type``.
        cur = n.parent
        while cur is not None and cur.type not in ("class_declaration", "protocol_declaration"):
            cur = cur.parent
        name_node = cur.child_by_field_name("name") if cur is not None else None
        if cur is None or name_node is None:
            return None
        return _swift_name(name_node, source), (cur.type, cur.start_byte, cur.end_byte)

    def _mro(owner: str) -> Iterator[str]:
        # WI-higob: a type, then its bases breadth-first (class symbols carry
        # ``base_classes``), bounded and cycle-safe. An EXTERNAL base
        # (``XCTestCase``) is yielded by name -- its library rows are keyed by
        # it -- but has no symbol, so the walk stops there. WI-tagir: a dotted
        # spelling (``extension OfflineRetrier.State``, an annotation
        # ``URLEncodedFormEncoder.NilEncoding``) is the nested type declared by
        # its last segment, which is the name its declaration registers under.
        queue = [owner.split("<", 1)[0]]
        seen: set[str] = set()
        while queue and len(seen) < 32:
            cls = queue.pop(0)
            if cls in seen:
                continue
            seen.add(cls)
            yield cls
            if "." in cls:
                queue.insert(0, cls.rsplit(".", 1)[1])
            sym = global_symbols.get(cls) or local_symbols.get(cls)
            for base in ((sym.meta or {}).get("base_classes", []) if sym is not None else []):
                if base not in seen:
                    queue.append(base)

    def _member_lookup(
        owner: str, name: str, decl: "_ScopeKey | None" = None,
    ) -> tuple[bool, str | None]:
        # WI-tagir: is ``name`` a member of ``owner`` (or a base), and of what
        # type? The enclosing DECLARATION's own members first -- three nested
        # ``Inner`` classes in one file (Alamofire Combine.swift) each have
        # their own ``request`` -- then this file's members by type name (the
        # binding pass types a call-result initialiser, which Pass 1 cannot),
        # then the repo-wide field registry. ``(True, None)`` is a member
        # nothing types.
        if decl is not None and name in _decl_members.get(decl, {}):
            return True, _decl_members[decl][name]
        for cls in _mro(owner):
            mine = _file_members.get(cls)
            if mine is not None and name in mine:
                return True, mine[name]
            hit = field_type_registry.get(cls, {}).get(name)
            if hit is not None:
                return True, hit
        return False, None

    def _member_type(owner: str, name: str) -> str | None:
        return _member_lookup(owner, name)[1]

    def _returns(owner: str | None, callee: str) -> str | None:
        # WI-hojib: what ``<owner>.<callee>`` returns, through the owner's bases
        # (``stored`` on ``BaseTestCase``, ``expectation`` on ``XCTestCase``);
        # with no owner, what the free function ``callee`` returns.
        if owner is None:
            return method_return_type_registry.get(callee)
        for cls in _mro(owner):
            hit = method_return_type_registry.get(f"{cls}.{callee}")
            if hit is not None:
                return hit
        return None

    def _local_binding(name: str, n: "tree_sitter.Node") -> tuple[int, int, str | None] | None:
        # The innermost LOCAL declaration of ``name`` visible at ``n`` (a
        # local, a parameter, a closure parameter, a condition binding), or
        # ``None``. WI-silos: the innermost visible binding DECIDES, typed or
        # not.
        at = n.start_byte
        for key in _function_ancestors(n, through_errors=True):
            visible = [
                b for b in _scoped_types.get(key, {}).get(name, ())
                if b[0] <= at < b[1]
            ]
            if visible:
                return max(visible, key=lambda b: b[0])
        return None

    def _type_of(name: str, n: "tree_sitter.Node") -> str | None:
        # Swift's unqualified lookup order: the innermost visible local, then
        # the enclosing type's members (and its bases'), then the file's
        # globals. Members are kept apart from globals and looked up by the
        # enclosing type, so type A's ``store`` never types B's (WI-tagir).
        local = _local_binding(name, n)
        if local is not None:
            # An untyped local answers "unknown" -- never the outer name's type.
            return local[2]
        enclosing = _enclosing_decl(n)
        if enclosing is not None:
            found, vtype = _member_lookup(enclosing[0], name, enclosing[1])
            if found:
                return vtype
        return var_types.get(name)

    def _typing_at(at: "tree_sitter.Node") -> _SwiftTyping:
        # The walker's lookups, bound to one position. ``field`` is
        # deliberately NOT ``name`` (WI-dodop): ``self.db`` names the enclosing
        # type's member whatever a local in scope is called.
        enclosing = _enclosing_decl(at)

        def _name(nm: str) -> str | None:
            return _type_of(nm, at)

        def _field(nm: str) -> str | None:
            if enclosing is None:
                return None
            return _member_lookup(enclosing[0], nm, enclosing[1])[1]

        return _SwiftTyping(_name, _field, _member_type, _returns)

    # INV-kotob: every declared NAME, typed or not, so a capitalised variable
    # (``let AF = Session.default``) is never mistaken for a type reference.
    declared_names: set[str] = set()

    def _declare(at: "tree_sitter.Node", name_node: "tree_sitter.Node", visible_from: int,
                 visible_to: int = _forever) -> None:
        # WI-silos: a name no reader types, bound as what it is -- unknown.
        name = _swift_name(name_node, source)
        declared_names.add(name)
        _bind(at, name, None, visible_from, visible_to)

    def _named_of(generic: frozenset[str]) -> Callable[[Symbol], Named]:
        # What the run knows of an init's parameter type names: its own
        # generic parameters and ``generic`` (the built type's) are not known.
        def named_of(init: Symbol) -> Named:
            return _swift_closure_named(
                type_parameters.get(init.id, frozenset()) | generic, typealiases, type_decls,
            )
        return named_of

    def _choose_init(
        owner: str, call: "tree_sitter.Node", built: Symbol | None,
        delegating_from: Symbol | None = None,
    ) -> OverloadChoice | None:
        # WI-sogof: the init a call that RUNS an init of the type ``built``
        # (spelled ``owner``, dotted, outermost first, no module) without
        # constructing it runs: a delegating ``self.init``, a ``super.init``,
        # or ``T.init`` on a type the run does not declare. A construction
        # of a type the run declares is chosen by ``_construction_init``
        # instead. The rule is the analyzer's own, not the core's chooser:
        # a delegation is no construction, and its answers are the ones the
        # analyzer gave before constructions asked the core.
        # * An init in the body of a different declaration of that name is
        #   not its: a project may declare many same-named types (vapor nests
        #   a ``Storage`` class in each extension of ``Application``; a test
        #   target may declare a ``Foo`` per file). An init in an extension
        #   is a candidate when the extension sees the type AND the caller's
        #   file sees the extension (``_swift_sees``).
        # * ``built`` is ``None`` for a type the run does not DECLARE (Alamofire's
        #   ``extension OperationQueue``): its candidates are the inits of the
        #   extensions of it that the CALLER's file sees, and only an exact
        #   binding of a call that labels every argument (one at least) is
        #   evidence, since its own inits are unseen.
        # * A delegating ``self.init`` never runs the init it is in.
        # * An exact binding outranks one that needs defaults, as in Swift
        #   (``_swift_init_binding``), only where the facts show it takes the
        #   call or the other meets the same types (``_swift_not_outranked``).
        # * A closure binds no parameter of a class, struct or enum the run
        #   declares (``_swift_closure_named``).
        # * ``@_disfavoredOverload`` is not read: with the argument types
        #   unknown it does not say which init runs.
        # None -- a memberwise, inherited or library init, which has no
        # symbol -- is ``None``; several in the deciding tier are an
        # ``ambiguous`` choice, whose ``admitted`` are the tie. Either way the
        # caller falls back to its default landing (a reported call, which
        # states the tie as its ``candidates``): no init is picked by
        # position (ADR-0064 rulings 3, 4).
        args = _swift_call_arguments(call, source)
        if built is None and (not args[0] or not all(a.get("label") for a in args[0])):
            # A type the run does not declare has initializers the run does
            # not see (``String(n)`` is the standard library's ``init(_:)``):
            # an extension's init is chosen only for a call that labels every
            # argument, as the extension writes it.
            return None
        built_generic = type_parameters.get(built.id, frozenset()) if built else frozenset()
        named_of = _named_of(built_generic)
        exact: list[Symbol] = []
        loose: list[Symbol] = []
        for init in initializers.get(owner.rsplit(".", 1)[-1], ()):
            if init is delegating_from or not _swift_owner_matches(init, owner, module_of):
                continue
            declared_in = _swift_declaring_type(init, type_decls)
            if declared_in is not None and (built is None or declared_in.id != built.id):
                continue
            if declared_in is None and not (
                (built is None or _swift_sees(init.path, built.path, module_of, file_imports))
                and _swift_sees(_caller_path, init.path, module_of, file_imports)
            ):
                continue
            binding = _swift_init_binding(init, args, named_of(init))
            if binding is not None:
                (exact if binding else loose).append(init)
        if built is None:
            loose = []
        elif exact and loose:
            exact = exact + _swift_not_outranked(exact, loose, args[0])
        choice = choose_overload([exact, loose], None)
        return None if choice.symbol is None else choice

    #: The run's Swift types and initializers by name, for the core's
    #: construction rules: the tables the pass reads, from the analyzer's.
    world = ConstructionWorld(
        types_named=lambda name: type_decls.get(name, []),
        initializers_named=lambda name: initializers.get(name, []),
        chain=lambda symbol: _swift_type_chain(symbol, module_of),
        sees=lambda path, declared: _swift_sees(path, declared, module_of, file_imports),
        same_module=lambda path, declared: module_of(path) == module_of(declared),
    )

    def _construction_init(
        constructed: Symbol, call: "tree_sitter.Node", caller: Symbol,
    ) -> Symbol | None:
        # A construction of a type the run declares (``T(..)``, ``T.init(..)``):
        # the ONE init the core's chooser selects
        # (``construction.chosen_initializer``), among the inits
        # ``construction.initializers_by_name`` places under the type, with
        # the competitor row and the analyzer's narrowing -- the rule the
        # pass applies to a construction it binds across files.
        placed = initializers_by_name(constructed, world, caller.path)
        if placed is None:
            return None
        args = _swift_call_arguments(call, source)
        narrowing = _swift_init_narrowing(
            args, _named_of(type_parameters.get(constructed.id, frozenset())), caller,
        )
        return chosen_initializer(
            constructed, placed, narrowing.stated, screen=narrowing.screen,
            prefer=narrowing.prefer, after=narrowing.after, world=world,
        )

    def _draw_construction(
        named: Symbol, call: "tree_sitter.Node", caller: Symbol, line: int, by: str,
    ) -> None:
        # A call whose position names the type ``named`` (a bare ``T(..)``,
        # ``T.init(..)``) constructs it: the lexical walk answers only a
        # ``class_declaration`` (a class, struct, enum or actor; a protocol
        # is declared otherwise), each a kind a construction lands on
        # (``construction.constructed_by_a_call``). One ``instantiates`` edge
        # to the type at every site; where the core chooses one init
        # (``_construction_init``), a ``calls`` edge to it from the same
        # caller at the same line, marked ``call_construct="constructor"``:
        # the call runs the init the construction selected, as the pass
        # draws one bound across files. No ``instantiates`` edge lands on an
        # init.
        edges.append(Edge.create(
            src=caller.id,
            dst=named.id,
            edge_type="instantiates",
            line=line,
            evidence_type="ast_call",
            origin=PASS_ID,
            origin_run_id=run_id,
            meta={"call_construct": "function"},
            resolved_by=by,
        ))
        chosen = _construction_init(named, call, caller)
        if chosen is not None:
            edges.append(Edge.create(
                src=caller.id,
                dst=chosen.id,
                edge_type="calls",
                line=line,
                evidence_type="ast_call",
                origin=PASS_ID,
                origin_run_id=run_id,
                meta={"call_construct": "constructor"},
                resolved_by=by,
            ))

    def _construct_spelled(
        spelled: str, call: "tree_sitter.Node", caller: Symbol, line: int,
    ) -> None:
        # A construction the SYNTAX shows, of the type spelled ``spelled``
        # (``T`` or ``A.B``, type arguments dropped): ``T<X>(..)``,
        # ``T.init(..)``, ``let x: T = .init(..)``. The type this file
        # declares where the call sees it is drawn (``_draw_construction``);
        # a spelling that names no type (a ``U`` a local ``T`` does not
        # declare) draws nothing; any other is reported as an
        # ``instantiates`` stub of that name, which the pass binds as a
        # bare ``T(..)`` (a library type's stays on the stand-in). A ``T``
        # that is a generic parameter in scope constructs no type the run
        # can name, and nothing is reported (``_a_type_parameter``).
        if _a_type_parameter(spelled, call):
            return
        segments = spelled.split(".")
        if all(_swift_is_type_spelling(seg) for seg in segments) and segments[0] not in declared_names:
            built, final_miss = _lexical_walk(spelled, call)
            if built is not None:
                _draw_construction(built, call, caller, line, resolved_by.LEXICAL_SCOPE)
                return
            if final_miss:
                return
        arguments = _swift_call_arguments(call, source)[0]
        edges.append(make_unresolved_edge(
            "swift", caller.id, spelled, line, PASS_ID, run_id,
            instantiates=True, argument_count=len(arguments), arguments=arguments,
        ))

    def _undeclared(owner: str) -> bool:
        # A type the run declares no symbol for: a library's.
        return owner.rsplit(".", 1)[-1] not in type_decls

    def _a_type_parameter(spelled: str, at: "tree_sitter.Node") -> bool:
        # The first name of ``spelled`` is a generic parameter where ``at``
        # is written: of an enclosing declaration (a function, a type,
        # ``_swift_type_parameter_names``), or of the type an enclosing
        # ``extension`` extends, as the run declares it. Such a name is
        # whatever type the use binds, never the repository type it shares
        # a name with.
        head = without_type_arguments(spelled).split(".", 1)[0]
        if head in _swift_type_parameter_names(at, source):
            return True
        cur = at.parent
        while cur is not None:
            kind = cur.child_by_field_name("declaration_kind") if cur.type == "class_declaration" else None
            named = cur.child_by_field_name("name") if kind is not None else None
            if kind is not None and kind.type == "extension" and named is not None and named.type == "user_type":
                extended = _swift_user_type_name(named, source).rsplit(".", 1)[-1]
                return any(
                    head in type_parameters.get(decl.id, frozenset())
                    for decl in type_decls.get(extended, [])
                )
            cur = cur.parent
        return False

    def _own_type_at(at: "tree_sitter.Node") -> tuple[str | None, Symbol | None]:
        # The type ``self`` / ``Self`` is at ``at``: the enclosing type's
        # declaration (inside an extension, the extended type where this
        # file declares it in view, ``_lexical_type``), spelled, and its
        # symbol when known.
        owner = ".".join(_get_swift_type_ancestors(at, source)) or None
        built = enclosing_declared_symbol(at, decl_index, _SWIFT_TYPE_DECL_NODES)
        if built is None and owner is not None:
            # In an ``extension``, which has no symbol: the type it
            # extends, where this file declares it in view.
            decl = at.parent
            while decl is not None and decl.type not in _SWIFT_ID_TYPE_SCOPE_NODES:
                decl = decl.parent
            built = _lexical_type(owner, decl) if decl is not None else None
        # The type's own chain when its declaration is known: a LOCAL
        # type's holds its function (``Host.f.K``), which the type
        # ancestors (``Host.K``) do not.
        return (_swift_type_chain(built, module_of) if built is not None else owner), built

    def _init_owner(call: "tree_sitter.Node") -> tuple[str | None, Symbol | None]:
        # WI-sogof: the type an explicit ``.init(...)`` constructs, and its
        # symbol when its POSITION gives one -- ``self.init`` / ``Self.init``
        # the enclosing type (inside an extension, the extended type where
        # this file declares it in view, ``_lexical_type``), ``super.init`` the
        # class's superclass (Swift writes it first), ``T.init`` /
        # ``Outer.T.init`` the type named -- with its symbol when this file
        # declares it where the call can see it (WI-kipof). A receiver that is
        # a declared variable (a metatype value) or any other expression
        # names nothing.
        receiver = _swift_nav_receiver(call, source)
        if receiver is None:  # pragma: no cover - a .init call has a receiver
            return None, None
        spelled = _swift_name(receiver, source)
        if receiver.type == "self_expression" or spelled == "Self":
            return _own_type_at(call)
        if receiver.type == "super_expression":
            decl = call.parent
            while decl is not None and decl.type != "class_declaration":
                decl = decl.parent
            bases = _extract_base_classes_swift(decl, source) if decl is not None else []
            # WI-kipof: the superclass as the class's declaration sees it.
            return (
                (bases[0], _lexical_type(bases[0], decl)) if bases and decl is not None
                else (None, None)
            )
        if receiver.type == "user_type":
            spelled = without_type_arguments(spelled)  # ``Box<A, B>.init``
        segments = spelled.split(".")
        if (
            receiver.type in ("simple_identifier", "navigation_expression", "user_type")
            and all(_swift_is_type_spelling(seg) for seg in segments)
            and segments[0] not in declared_names
        ):
            # WI-kipof: ``T.init`` / ``T.U.init`` names the type its position
            # sees, when this file declares one there; a ``U`` a local ``T``
            # does not declare names nothing.
            built, final_miss = _lexical_walk(spelled, call)
            return (None, None) if final_miss else (spelled, built)
        return None, None

    # WI-kipof: this file's nominal types by name, then by the node that
    # HOLDS each declaration (a block, a type body, the file), and each type's
    # own body -- Swift's lexical scopes for a type name. Filled by the
    # binding walk below, read by the call walk after it.
    _types_in: dict[str, dict[_ScopeKey, list[Symbol]]] = {}
    _type_body: dict[str, _ScopeKey] = {}

    def _lexical_walk(spelled: str, at: "tree_sitter.Node") -> tuple[Symbol | None, bool]:
        # WI-kipof: the type ``spelled`` (``T`` or ``T.U``) names at ``at``:
        # the innermost enclosing block, type body or file of THIS file that
        # declares ``T`` (the last of several there, as a redeclaration under
        # ``#if`` leaves one), then each ``U`` declared in the body of the
        # type before it. ``None`` when this file declares no visible ``T``,
        # or when a ``U`` is not declared in the body before it -- and then
        # the second value says whether that miss is FINAL: the body was a
        # LOCAL type's, which no ``extension`` can add a member to, so the
        # spelling names no type at all.
        head, *rest = spelled.split(".")
        found: Symbol | None = None
        scopes = _types_in.get(head, {})
        cur = at.parent
        while cur is not None and found is None:
            hits = scopes.get((cur.type, cur.start_byte, cur.end_byte))
            found = hits[-1] if hits else None
            cur = cur.parent
        owner = found
        for seg in rest:
            body = _type_body.get(found.id) if found is not None else None
            hits = _types_in.get(seg, {}).get(body) if body is not None else None
            found = hits[-1] if hits else None
            if found is None:
                break
            owner = found
        return found, found is None and owner is not None and owner.id in local_types

    def _lexical_type(spelled: str, at: "tree_sitter.Node") -> Symbol | None:
        return _lexical_walk(spelled, at)[0]

    for node in iter_tree(tree.root_node):
        if node.type == "class_declaration" and node.parent is not None:
            _decl = symbol_declared_by(node, decl_index)
            _body = find_child_by_type(node, "class_body") or find_child_by_type(
                node, "enum_class_body",
            )
            if _decl is not None and _decl.kind in _SWIFT_CONSTRUCTIBLE_KINDS:
                _holder = node.parent
                _types_in.setdefault(_decl.name, {}).setdefault(
                    (_holder.type, _holder.start_byte, _holder.end_byte), [],
                ).append(_decl)
                if _body is not None:
                    _type_body[_decl.id] = (_body.type, _body.start_byte, _body.end_byte)
        if node.type == "property_declaration":
            # WI-silos: one clause at a time (``let a = X(), b = y()``), and a
            # clause whose pattern the reader does not name (a tuple) still
            # declares every name in it.
            for clause in _swift_declaration_clauses(node):
                vname, vtype = _extract_var_type(node, source, clause)
                if vname is None:
                    for pat in (c for c in clause if c.type == "pattern"):
                        for nm in _swift_pattern_names(pat, binding=True):
                            _declare(node, nm, clause[-1].end_byte)
                    continue
                declared_names.add(vname)
                if vtype is None:
                    # WI-higob: a call RESULT takes the callee's declared return
                    # type from the registry (in-repo and library rows).
                    vtype = _swift_call_result_type(
                        node, source, _typing_at(node), clause,
                    )
                _bind(node, vname, vtype, clause[-1].end_byte)
        elif node.type in ("if_statement", "guard_statement", "while_statement"):
            # WI-higob: `if let x = <expr>` / `guard let x = <expr>` bind a name
            # to an expression whose type the expression walker computes.
            # WI-mofil: EVERY `let`/`var` clause binds, a clause annotation
            # names the type outright, and `while let` binds the same way. A
            # shorthand clause (`if let s`) has no RHS and re-binds `s` to
            # itself, which the outer declaration already types -- so it binds
            # nothing, and the outer binding answers.
            # WI-silos: the name binds where its NAME node sits: an `if` /
            # `while` clause into that statement's scope (the rest of the
            # condition and the body), a `guard` clause into the enclosing
            # block. An `if` clause's binding ends at the `else`.
            _else = next((c for c in node.children if c.type == "else"), None)
            _until = (
                _else.start_byte
                if _else is not None and node.type == "if_statement" else _forever
            )
            for _name, _ann, _rhs in _swift_condition_bindings(node):
                _bound = _swift_name(_name, source)
                declared_names.add(_bound)
                if _ann is None and _rhs is None:
                    continue
                _bt = (
                    _swift_bare_type(node_text(_ann, source).lstrip(":"))
                    if _ann is not None else None
                )
                if _bt is None and _rhs is not None:
                    # WI-silos: with the field resolver, as at the emit
                    # site -- `if let body = self.body` is the field's type.
                    _bt = _swift_receiver_expr_type(_rhs, source, _typing_at(_rhs))
                _bind(_name, _bound, _bt, (_rhs or _ann or _name).end_byte, _until)
            for _nm in _swift_condition_case_names(node):
                _declare(_nm, _nm, _nm.end_byte, _until)
        elif node.type == "for_statement":
            # WI-silos: the loop variable binds the `where` clause and the body,
            # NOT the sequence after `in` (`for s in s.tasks` reads the outer
            # `s`). Its element type is not tracked here (WI-bodav); it only
            # shadows.
            _kids = node.children
            _in = next((i for i, c in enumerate(_kids) if c.type == "in"), None)
            _pat = next((c for c in _kids if c.type == "pattern"), None)
            if _in is not None and _pat is not None and _in + 1 < len(_kids):
                _seq_end = _kids[_in + 1].end_byte
                _loop_binds = not any(c.type == "case" for c in _pat.children)
                for _nm in _swift_pattern_names(_pat, binding=_loop_binds):
                    _declare(_pat, _nm, _seq_end)
        elif node.type == "catch_block":
            # WI-silos: `catch let e` / `catch E.bad(let m)` bind the body.
            for _pat in (c for c in node.children if c.type == "pattern"):
                for _nm in _swift_pattern_names(_pat, binding=False):
                    _declare(_pat, _nm, _pat.end_byte)
        elif node.type == "switch_pattern":
            # WI-silos: a `case` payload bound by `let` / `var` binds its body.
            for _pat in (c for c in node.children if c.type == "pattern"):
                for _nm in _swift_pattern_names(_pat, binding=False):
                    _declare(node, _nm, node.end_byte)
        elif node.type in ("parameter", "lambda_parameter"):
            # WI-mofil: an ANNOTATED closure parameter (`{ (fm: FileManager)
            # in ... }`) has the parameter's layout and binds the same way,
            # into the closure's own scope.
            # Function/method parameter types join the receiver map, so a
            # param-typed receiver (`func handle(client: Client)` → its
            # ``client.foo()`` calls) resolves via the type-qualified path
            # instead of misbinding to an arbitrary same-named def below
            # (INV-fahub, WI-votar).
            # WI-silos: an UNANNOTATED closure parameter, or a parameter whose
            # type the reader does not extract (`[String]`, a function type),
            # binds too, untyped: it is not the outer name it shadows.
            pname, ptype = _swift_param_name_and_type(node, source)
            if pname:
                declared_names.add(pname)
                _bind(node, pname, ptype, node.end_byte)

    for node in iter_tree(tree.root_node):
        if node.type == "import_declaration":
            id_node = find_child_by_type(node, "identifier")
            if id_node:
                import_path = node_text(id_node, source)
                edges.append(Edge.create(
                    src=file_id,
                    dst=f"swift:{import_path}:0-0:module:module",
                    edge_type="imports",
                    line=node.start_point[0] + 1,
                    evidence_type="import_statement",
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

        elif (
            node.type == "call_expression"
            and not _is_subscript(node, source)
            and not _swift_is_split_call_head(node, source)
        ):
            # A split trailing-closure call (``let s = T(a) { .. }``) is read
            # once, at its outer node, with every argument; its head is no
            # call of its own (``_swift_split_call_head``).
            # INV-bamij: a call in no function (a top-level statement, a
            # closure bound to a global ``let``) is anchored on the file.
            current_function: Optional[Symbol] = (
                _get_enclosing_function(node, source, decl_index)
                or enclosing_declared_symbol(node, decl_index, _TYPE_BODY_NODES)
                or file_anchor
            )
            if current_function is not None:
                # INV-fahub Site-1: enclosing type short name for a bare /
                # implicit-``self`` call, so a deferred bare→method call can be
                # recovered by the inherited_calls MRO walker (inherited) or left
                # external (cross-class magnet).
                _enclosing_type = _get_enclosing_type(node, source)
                callee_name, receiver_hint, has_receiver = _extract_call_target(
                    node, source,
                )
                # ``.make()`` / ``.run { }``: a member of the type the context
                # expects, which nothing here names.
                _implicit = _swift_implicit_member(node, source)
                if _implicit is not None:
                    callee_name, has_receiver = _implicit, True
                if callee_name:
                    resolved = False
                    # The callee's line: a split call's outer node starts at
                    # a ``try`` / ``await`` in front, the head at the callee
                    # (a re-read ``T<X>.f()`` at ``T``, as ``T.f()``).
                    _line = _swift_call_line(node, source)
                    # Every stub says how many arguments the call writes, a
                    # trailing closure one each (``overload_arity``: the
                    # linkers keep the overloads that can take that many).
                    _arguments = _swift_call_arguments(node, source)[0]
                    _arg_count = len(_arguments)
                    # The type the call is written in, as the index of types
                    # names it: an extension's ``Outer.Inner`` (or
                    # ``Array<Int>``) is the type ``Inner`` (``Array``).
                    _owner_type = (
                        without_type_arguments(_enclosing_type).rsplit(".", 1)[-1]
                        if _enclosing_type else None
                    )
                    _receiver = (
                        _swift_nav_receiver(node, source)
                        if has_receiver and _implicit is None else None
                    )

                    # WI-sogof: ``T.init(...)`` / ``self.init(...)`` /
                    # ``super.init(...)`` run an init, chosen among the
                    # type's by labels -- where the call's POSITION gives the
                    # type (``_init_owner``: the enclosing type's declaration,
                    # its superclass or a ``T`` this file declares in view).
                    # ``T.init(...)`` of a type this file declares in view is
                    # a construction (``_draw_construction``); the others run
                    # an init without constructing (``_choose_init``). Any
                    # other ``.init`` is reported below.
                    _is_init_call = has_receiver and callee_name == "init" and _implicit is None
                    if (
                        _is_init_call and _receiver is not None
                        and _receiver.type in ("simple_identifier", "navigation_expression", "user_type")
                        and _a_type_parameter(_swift_name(_receiver, source), node)
                    ):
                        # ``T.init(..)`` of a generic parameter ``T``: no
                        # type the run can name, nothing reported.
                        _is_init_call, resolved = False, True
                    _init_choice = None
                    _init_by = resolved_by.QUALIFIED  # ``T.init``: the type named
                    if _is_init_call:
                        _owner, _built = _init_owner(node)
                        _own_type = _receiver is not None and (
                            _receiver.type in ("self_expression", "super_expression")
                            or node_text(_receiver, source) == "Self"
                        )
                        # Only ``self.init`` written in an initializer, and
                        # ``super.init`` (which Swift allows nowhere else),
                        # delegate. ``Self.init(..)``, and ``self.init(..)``
                        # on the metatype in a type member, construct the
                        # enclosing type as ``T(..)`` does.
                        _delegates = _receiver is not None and (
                            _receiver.type == "super_expression"
                            or (_receiver.type == "self_expression"
                                and current_function.kind == "constructor")
                        )
                        if _own_type:
                            # The enclosing type, or its superclass.
                            _init_by = resolved_by.OWN_TYPE
                        # ``T.init(x:)`` names an init without running it:
                        # no construction here, a reference to the init.
                        if not _delegates and _built is not None and not _swift_is_function_reference(node):
                            _draw_construction(
                                _built, node, current_function, _line, _init_by,
                            )
                            resolved = True
                        if not resolved:
                            _init_choice = _choose_init(
                                _owner, node, _built,
                                delegating_from=(
                                    current_function
                                    if _receiver is not None
                                    and _receiver.type == "self_expression"
                                    else None
                                ),
                            ) if _owner and (_built is not None or _undeclared(_owner)) else None
                    if (
                        _is_init_call and not resolved and not _own_type and _owner
                        and _built is None
                        and (_init_choice is None or not (_init_choice.ambiguous or _init_choice.symbol))
                        and not _swift_is_function_reference(node)
                    ):
                        # ``T.init(..)`` of a type this file does not declare
                        # in view constructs it, as ``T(..)`` does.
                        _construct_spelled(_owner, node, current_function, _line)
                        resolved = True
                    if (
                        _init_choice is not None and not _init_choice.ambiguous
                        and _init_choice.symbol is not None
                    ):
                        edges.append(Edge.create(
                            src=current_function.id,
                            dst=_init_choice.symbol.id,
                            edge_type="calls",
                            line=_line,
                            evidence_type="ast_call",
                            origin=PASS_ID,
                            origin_run_id=run_id,
                            meta={"call_construct": "function"},
                            resolved_by=_init_by,
                        ))
                        resolved = True

                    # ``let x: T = .init(..)``: the declaration's written type
                    # is the one constructed. In argument or return position
                    # an implicit ``.init`` states no type and is reported.
                    if not resolved and _implicit == "init":
                        _written = _swift_written_type_of_value(node, source)
                        if _written is not None:
                            _construct_spelled(_written, node, current_function, _line)
                            resolved = True

                    if not resolved and has_receiver:
                        # ADR-0064: a call on a receiver is REPORTED, with what
                        # the call site says, and the linkers bind it (the
                        # receiver's type through the caller's file's table,
                        # the method on that type through its hierarchy):
                        # * ``self.m()`` / ``super.m()``: the enclosing type
                        #   (``enclosing_class``; the parent for ``super``,
                        #   ``super_receiver``);
                        # * ``Self.m()``: a call on the type, stated as
                        #   ``T.m()`` written with the enclosing type's name
                        #   (``qualifier``), so it reaches type members
                        #   (WI-hinos);
                        # * ``T.m()`` with ``T`` a type's spelling and no
                        #   variable of that name: the owner as written
                        #   (``qualifier``) -- a type, or a module;
                        # * a typed receiver -- a local, parameter or member
                        #   (``_type_of``), the head of ``T.x.m()``, an
                        #   expression the walker types -- its type
                        #   (``receiver_type_hint``);
                        # * anything else: nothing but the name, and
                        #   ``stdlib_member_name`` when the standard library
                        #   defines that name on its types (the screen).
                        # INV-fahub (WI-votar): a method call never falls
                        # through to a bare-name bind. ``call_construct`` is
                        # ``"method"``: both taint gates read it (an untyped
                        # method call matches no catalogued entry).
                        _self_type = (
                            _receiver is not None and receiver_hint == "Self"
                            and _receiver.type == "simple_identifier"
                        )
                        _self_like = _receiver is not None and (
                            _receiver.type in ("self_expression", "super_expression")
                            or (_self_type and _owner_type is None)
                        )
                        receiver_type = (
                            _type_of(receiver_hint, node)
                            if receiver_hint and not (_self_like or _self_type) else None
                        )
                        _qualifier: str | None = _owner_type if _self_type else None
                        # INV-kotob: the chain head ``FileManager`` in
                        # ``FileManager.default.fileExists(...)`` is the TYPE
                        # itself -- unless the file declares a variable of
                        # that spelling (``let AF = Session.default``). One
                        # hop (``Kid.make()``) names the callee's OWNER.
                        if (
                            receiver_type is None
                            and receiver_hint
                            and not (_self_like or _self_type)
                            and _swift_is_type_spelling(receiver_hint)
                            and receiver_hint not in declared_names
                        ):
                            # A receiver that WRITES a type (``Kid``,
                            # ``Box<A, B>``, ``A.B``, ``A.B<X>``) is a call on
                            # that type, stated whole (``_swift_written_type``);
                            # a value chain on a type head
                            # (``FileManager.default``) is typed by its head.
                            _written = (
                                _swift_written_type(_receiver, source)
                                if _receiver is not None else None
                            )
                            if _written is not None:
                                _qualifier = _written
                            else:
                                receiver_type = _swift_type_head_member(
                                    _receiver, source, receiver_hint, _member_lookup,
                                )
                        # WI-higob: the receiver is an EXPRESSION and names
                        # nothing -- ``store.session().resume()``,
                        # ``Store().session()``, ``(o as! FileManager).x()``,
                        # any of them under ``try`` / ``await``. The walker
                        # types it as the SAME call one binding apart is.
                        if receiver_type is None and receiver_hint is None and not (
                            _self_like or _implicit is not None
                        ):
                            receiver_type = _swift_receiver_expr_type(
                                _receiver, source, _typing_at(node),
                            )
                        # A METATYPE value (``let t = Box.self``, ``p:
                        # Box.Type``, ``Box.kind`` of type ``Box.Type``) is
                        # the type: the call is stated as ``Box.f()`` is,
                        # never as a call on a ``Box`` value.
                        _meta_of = _swift_metatype(receiver_type)
                        if _meta_of is not None:
                            receiver_type, _qualifier = None, _meta_of
                        # The stub's module slot (WI-huzuv, INV-kotob): the
                        # receiver's TYPE when the run declares no type of
                        # that name (the catalogue keys swift rows by bare
                        # type, ``FileManager``), else ``external``. A PROJECT
                        # type rides in the facts only.
                        # A nested type (``A.B``) is declared under its own
                        # name, ``B``.
                        _bare_type = without_type_arguments(receiver_type or _qualifier or "")
                        _declared_as = _bare_type.rsplit(".", 1)[-1]
                        _external_type = (
                            _bare_type
                            if _bare_type
                            and _declared_as not in local_symbols
                            and _declared_as not in global_symbols
                            else None
                        )
                        _stub = make_unresolved_edge(
                            "swift", current_function.id, callee_name, _line,
                            PASS_ID, run_id,
                            module_hint=_external_type or "external",
                            call_construct="method",
                            receiver_type_hint=receiver_type or None,
                            qualifier=_qualifier,
                            enclosing_class=_owner_type if _self_like else None,
                            super_receiver=_self_like and _receiver is not None
                            and _receiver.type == "super_expression",
                            stdlib_member_name=(
                                not (receiver_type or _qualifier or _self_like)
                                and callee_name in _SWIFT_LIBRARY_MEMBER_NAMES
                            ),
                            argument_count=_arg_count, arguments=_arguments,
                            # ``T.init(v)`` that several of ``T``'s inits
                            # take alike: the tie, stated (ADR-0064 ruling 3).
                            candidates=(
                                [init.id for init in _init_choice.admitted]
                                if _init_choice is not None and _init_choice.ambiguous
                                else None
                            ),
                        )
                        # WI-sulas: say the receiver is a member chain, so the
                        # method-call-recovery linker does not read a class the
                        # caller instantiates as this call's receiver (it would
                        # guess ``router.middlewares.add`` into ``Router.add``).
                        if receiver_hint is None and _swift_call_is_value_chain(node, source):
                            (_stub.meta or {})["receiver"] = "field_chain"
                        edges.append(_stub)
                        resolved = True

                    # ``Self(..)`` constructs the enclosing type, where this
                    # file declares it in view (in a protocol's extension
                    # ``Self`` is the conforming type, which nothing names).
                    if not resolved and not has_receiver and callee_name == "Self":
                        _self_built = _own_type_at(node)[1]
                        if _self_built is not None and _self_built.kind in _SWIFT_CONSTRUCTIBLE_KINDS:
                            _draw_construction(
                                _self_built, node, current_function, _line, resolved_by.OWN_TYPE,
                            )
                            resolved = True

                    # WI-kipof: a bare ``T(...)`` names the type its position
                    # sees -- the innermost block, type body or file of this
                    # file declaring ``T`` -- and constructs it
                    # (``_draw_construction``).
                    # A bare ``T(..)`` of a generic parameter ``T``: nothing
                    # the run can name, nothing reported.
                    if not resolved and _a_type_parameter(callee_name, node):
                        resolved = True
                    if not resolved:
                        _lexical = _lexical_type(callee_name, node)
                        if _lexical is not None:
                            _draw_construction(
                                _lexical, node, current_function, _line,
                                resolved_by.LEXICAL_SCOPE,
                            )
                            resolved = True

                    if not resolved:
                        # ADR-0064: a bare call is reported; the linkers
                        # look it up from the caller's place -- the
                        # enclosing type's members and its ancestors
                        # (``enclosing_class``), then the functions and TYPES
                        # of the caller's module and of the modules it
                        # imports (the file's table): a bare ``T(...)`` naming
                        # a type this file does not declare in view is a
                        # construction the shared lookup binds to that type,
                        # as Kotlin's (``_BARE_CALL_MAY_NAME_A_TYPE``).
                        # A call of a LOCAL value (``{ send in send(.a) }``,
                        # a closure parameter or a ``let``) is no member's
                        # call: the local shadows every member, and the
                        # stub says nothing of the enclosing type.
                        edges.append(make_unresolved_edge(
                            "swift", current_function.id, callee_name,
                            _line, PASS_ID, run_id,
                            enclosing_class=(
                                None if _local_binding(callee_name, node) is not None
                                else _owner_type
                            ),
                            argument_count=_arg_count, arguments=_arguments,
                        ))

        # A generic construction ``T<X>(..)``: Swift writes no type arguments
        # on a function call, so the syntax alone says it constructs ``T``.
        elif node.type == "constructor_expression":
            _built_type = find_child_by_type(node, "user_type")
            _caller = (
                _get_enclosing_function(node, source, decl_index)
                or enclosing_declared_symbol(node, decl_index, _TYPE_BODY_NODES)
            )
            if _built_type is not None and not (_caller is None and _swift_in_unread_top_level(node)):
                _construct_spelled(
                    without_type_arguments(node_text(_built_type, source)), node,
                    _caller or file_anchor, node.start_point[0] + 1,
                )

        # Function references in non-call contexts (INV-dinur).
        # Pattern 1: value_argument with bare simple_identifier — map(process)
        elif node.type == "value_argument":
            id_node = find_child_by_type(node, "simple_identifier")
            if id_node and len(node.named_children) == 1:
                ref_name = _swift_name(id_node, source)
                target = local_symbols.get(ref_name)
                if target is None:
                    lookup = resolver.lookup(ref_name, caller_path=_caller_path)
                    if lookup.found and lookup.symbol is not None:
                        target = lookup.symbol
                if target is not None and target.kind in ("function", "method"):
                    current_function = _get_enclosing_function(
                        node, source, decl_index,
                    )
                    if current_function is not None and target.id != current_function.id:
                        edges.append(Edge.create(
                            src=current_function.id,
                            dst=target.id,
                            edge_type="references",
                            line=node.start_point[0] + 1,
                            evidence_type="function_reference",
                            origin=PASS_ID,
                            origin_run_id=run_id,
                        ))

        # Pattern 2: property_declaration with RHS simple_identifier after =
        # let handler = transform
        elif node.type == "property_declaration":
            children = node.children
            eq_idx = next(
                (i for i, c in enumerate(children) if c.type == "="), -1,
            )
            if eq_idx >= 0 and eq_idx + 1 < len(children):
                rhs = children[eq_idx + 1]
                if rhs.type == "simple_identifier":
                    ref_name = _swift_name(rhs, source)
                    target = local_symbols.get(ref_name)
                    if target is None:
                        lookup = resolver.lookup(ref_name, caller_path=_caller_path)
                        if lookup.found and lookup.symbol is not None:
                            target = lookup.symbol
                    if target is not None and target.kind in ("function", "method"):
                        current_function = _get_enclosing_function(
                            node, source, decl_index,
                        )
                        if (
                            current_function is not None
                            and target.id != current_function.id
                        ):
                            edges.append(Edge.create(
                                src=current_function.id,
                                dst=target.id,
                                edge_type="references",
                                line=node.start_point[0] + 1,
                                evidence_type="function_reference",
                                origin=PASS_ID,
                                origin_run_id=run_id,
                            ))

    return edges


# ---------------------------------------------------------------------------
# Usage context extraction (Vapor / Hummingbird route detection)
# ---------------------------------------------------------------------------

_VAPOR_HTTP_METHODS = frozenset({"get", "post", "put", "delete", "patch"})
_VAPOR_RECEIVERS = frozenset({"app", "routes", "router"})
# Methods that RETURN a RoutesBuilder (chainable prefix / closure group).
_VAPOR_GROUP_METHODS = frozenset({"grouped", "group"})
# Valid HTTP methods for the explicit ``.on(.VERB, …)`` form — gates against
# generic ``.on(.someEvent)`` DSLs that are not routes.
_VAPOR_ON_HTTP_METHODS = frozenset({
    "GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE", "CONNECT",
})
# The extractor only runs on files that import a supported web framework —
# the root anchor is a bare name (`app`/`routes`/`router`), so this import gate
# is what keeps a same-named non-builder variable from fabricating routes.
_VAPOR_FRAMEWORK_IMPORTS = frozenset({"Vapor", "Hummingbird"})


def _swift_imports_vapor(root_node: "tree_sitter.Node", source: bytes) -> bool:
    """True when the file imports Vapor or Hummingbird (the route-pass gate)."""
    for node in iter_tree(root_node):
        if node.type == "import_declaration":
            id_node = find_child_by_type(node, "identifier")
            if id_node is not None and node_text(id_node, source) in _VAPOR_FRAMEWORK_IMPORTS:
                return True
    return False


def _swift_nav_receiver_method(
    nav_node: "tree_sitter.Node", source: bytes,
) -> tuple[Optional["tree_sitter.Node"], Optional[str]]:
    """Split a ``navigation_expression`` (``RECEIVER.method``) into (receiver, method).

    The receiver is the sole non-suffix child — a ``simple_identifier`` for a
    bare receiver, or a nested ``call_expression`` / ``navigation_expression``
    for a grouped chain. The ``.`` token and interleaved comments are skipped.
    """
    method: Optional[str] = None
    suffix = find_child_by_type(nav_node, "navigation_suffix")
    if suffix is not None:
        method_id = find_child_by_type(suffix, "simple_identifier")
        if method_id is not None:
            method = node_text(method_id, source)
    receiver = next(
        (child for child in nav_node.children
         if child.type not in ("navigation_suffix", ".", "comment", "multiline_comment")),
        None,
    )
    return receiver, method


def _swift_string_segments(
    call_suffix: Optional["tree_sitter.Node"], source: bytes,
) -> list[str]:
    """Unlabeled string-literal path segments of a call (skips ``use:``/middleware)."""
    segments: list[str] = []
    if call_suffix is None:  # pragma: no cover - well-formed Swift always has one
        return segments
    value_args = find_child_by_type(call_suffix, "value_arguments")
    if value_args is None:
        return segments
    for arg in value_args.children:
        if arg.type != "value_argument":
            continue
        if find_child_by_type(arg, "value_argument_label") is not None:
            continue
        str_lit = find_child_by_type(arg, "line_string_literal")
        if str_lit is None:
            continue
        text_node = find_child_by_type(str_lit, "line_str_text")
        if text_node is None:  # pragma: no cover - empty string literal
            continue
        seg = node_text(text_node, source).strip("/")
        if seg:
            segments.append(seg)
    return segments


def _swift_on_verb_and_segments(
    call_suffix: Optional["tree_sitter.Node"], source: bytes,
) -> tuple[Optional[str], list[str]]:
    """Parse a Vapor ``.on(.VERB, "path"…, use:)`` call into (verb, path segments)."""
    verb: Optional[str] = None
    segments: list[str] = []
    if call_suffix is None:  # pragma: no cover - well-formed Swift always has one
        return verb, segments
    value_args = find_child_by_type(call_suffix, "value_arguments")
    if value_args is None:  # pragma: no cover - `.on()` always has arguments
        return verb, segments
    for arg in value_args.children:
        if arg.type != "value_argument":
            continue
        if find_child_by_type(arg, "value_argument_label") is not None:
            continue
        prefix_expr = find_child_by_type(arg, "prefix_expression")
        if prefix_expr is not None:
            if verb is None:
                verb_id = find_child_by_type(prefix_expr, "simple_identifier")
                if verb_id is not None:
                    verb = node_text(verb_id, source).upper()
            continue
        str_lit = find_child_by_type(arg, "line_string_literal")
        if str_lit is not None:
            text_node = find_child_by_type(str_lit, "line_str_text")
            if text_node is not None:
                seg = node_text(text_node, source).strip("/")
                if seg:
                    segments.append(seg)
    return verb, segments


def _swift_labeled_argument(
    call_suffix: Optional["tree_sitter.Node"], label: str, source: bytes,
) -> Optional["tree_sitter.Node"]:
    """The expression a call passes under ``label`` (``use:``, ``onUpgrade:``)."""
    value_args = (
        find_child_by_type(call_suffix, "value_arguments")
        if call_suffix is not None else None
    )
    for arg in (value_args.children if value_args is not None else []):
        if arg.type != "value_argument":
            continue
        label_node = find_child_by_type(arg, "value_argument_label")
        if label_node is None or node_text(label_node, source) != label:
            continue
        return next(
            (c for c in arg.children
             if c.type not in ("value_argument_label", ":", "comment")),
            None,
        )
    return None


def _swift_handler_reference(
    expr: Optional["tree_sitter.Node"], source: bytes,
    symbol_by_name: dict[str, Symbol],
) -> tuple[Optional[Symbol], Optional[str]]:
    """The function or method a handler argument names, and its name.

    ``hello`` / ``self.feed``. Swift's rule: inside a type a bare name is the
    type's member first (implicit ``self``), then a top-level function;
    ``self.f`` is the member. Returns ``(symbol, name)`` when this file
    declares it, ``(None, name)`` for a name to resolve once every file is
    known, ``(None, None)`` for any other expression (a closure, a member of
    another value): nothing is guessed.
    """
    if expr is None:
        return None, None
    owner = _get_enclosing_type(expr, source)
    if expr.type == "simple_identifier":
        name = node_text(expr, source)
        candidates = ([f"{owner}.{name}"] if owner else []) + [name]
    elif expr.type == "navigation_expression":
        receiver, member = _swift_nav_receiver_method(expr, source)
        if (
            owner is None or member is None or receiver is None
            or receiver.type != "self_expression"
        ):
            return None, None
        name = f"{owner}.{member}"
        candidates = [name]
    else:
        return None, None
    for key in candidates:
        found = symbol_by_name.get(key)
        if found is not None and found.kind in ("function", "method"):
            return found, name
    return None, name


def _swift_lambda_param_name(
    call_suffix: Optional["tree_sitter.Node"], source: bytes,
) -> Optional[str]:
    """Name of a trailing closure's first parameter (the sub-builder), if any."""
    if call_suffix is None:  # pragma: no cover - callers pass a real suffix
        return None
    lam = find_child_by_type(call_suffix, "lambda_literal")
    if lam is None:
        return None
    lft = find_child_by_type(lam, "lambda_function_type")
    if lft is None:
        return None
    for node in iter_tree(lft):
        if node.type == "lambda_parameter":
            id_node = find_child_by_type(node, "simple_identifier")
            if id_node is not None:
                return node_text(id_node, source)
    return None  # pragma: no cover - a lambda_parameter always wraps an identifier


def _swift_param_name_and_type(
    param_node: "tree_sitter.Node", source: bytes,
) -> tuple[Optional[str], Optional[str]]:
    """Internal parameter name (last identifier before the type) and its type
    text: the whole type it writes, without type arguments (``A.B`` for
    ``A.B<X>``, a metatype ``Box.Type`` as written), never only its head."""
    idents = [c for c in param_node.children if c.type == "simple_identifier"]
    name = _swift_name(idents[-1], source) if idents else None
    ptype: Optional[str] = None
    user_type = find_child_by_type(param_node, "user_type")
    if user_type is not None:
        ptype = without_type_arguments(node_text(user_type, source))
    else:
        # WI-higob: an optional parameter (``t: URLSessionTask?``) is typed
        # by its wrapped type, as an optional property is.
        opt_node = find_child_by_type(param_node, "optional_type")
        if opt_node is not None:
            ptype = _swift_bare_type(node_text(opt_node, source))
    return name, ptype


def _swift_is_builder_type(ptype: Optional[str]) -> bool:
    """True when a parameter type denotes a Vapor route builder root."""
    if ptype is None:
        return False
    return "RoutesBuilder" in ptype or ptype == "Application"


def _swift_rhs_after_equals(
    node: "tree_sitter.Node",
) -> Optional["tree_sitter.Node"]:
    """The initializer expression following the last ``=`` in a binding node."""
    eq_index: Optional[int] = None
    for i, child in enumerate(node.children):
        if child.type == "=":
            eq_index = i
    if eq_index is None or eq_index + 1 >= len(node.children):
        return None
    return node.children[eq_index + 1]


def _extract_vapor_usage_contexts(
    root_node: "tree_sitter.Node",
    source: bytes,
    file_path: Path,
    symbol_by_name: dict[str, Symbol],
    run_id: str = "",
) -> tuple[list[UsageContext], list[Symbol]]:
    """Extract UsageContext records and route symbols for Vapor/Hummingbird routes.

    Handles the full grouped-builder surface a RouteCollection controller uses
    (INV-povit), not just a bare receiver + verb:

    - bare verb: ``app.get("hello") { req in ... }`` / ``routes.post("users", use: h)``
    - method-chained groups: ``app.grouped("api").grouped("users").get(use: h)``
      (a ``.grouped(<Middleware>)`` link contributes no path segment)
    - closure groups: ``routes.group("todos") { todos in todos.get(use: h) }``
    - variable-bound builders: ``let g = routes.grouped("x"); g.get(use: h)``
      (tracked forward through the block; reassignment updates/invalidates)
    - explicit method: ``app.on(.GET, "stream", use: h)``
    - the ``Application.routes`` property and a differently-named
      ``RoutesBuilder`` parameter as builder roots.
    - WebSocket routes: ``app.webSocket("chat", onUpgrade: handler)`` on any
      builder above, recorded (position ``kwargs[onUpgrade]``) only when the
      handler is a name: an inline closure has no symbol.

    A route's ``use:`` handler and a WebSocket route's ``onUpgrade:`` handler
    are resolved by :func:`_swift_handler_reference` (implicit ``self`` first
    inside a type, then a top-level function; ``self.f``). The route's goes on
    its marker (``handler_ref``, for the route-handler linker's
    ``dispatches_to``), the WebSocket handler on the context; one this file
    does not declare is left to the name resolver (``metadata["handler"]``).

    The receiver chain is resolved recursively to an accumulated group-path
    prefix (``resolve_builder``); the root anchor is a reserved receiver name
    (``app``/``routes``/``router``) or a bound builder variable, and the pass
    only runs on files that import Vapor/Hummingbird — together these gate out
    ``.grouped``/``.get`` chains on unrelated types. Non-literal path segments
    and un-tracked builder aliases fail safe (a miss, never a wrong route).

    Creates both UsageContext records (for framework pattern matching) and
    route-marker Symbol objects so routes appear in ``hypergumbo routes``.

    Returns:
        Tuple of (UsageContext list, Symbol list).
    """
    contexts: list[UsageContext] = []
    route_symbols: list[Symbol] = []

    # Root-anchored on a framework import: the whole extractor is gated so a
    # same-named non-builder variable (`app`/`routes`/`router`) in a non-web
    # file cannot fabricate routes.
    if not _swift_imports_vapor(root_node, source):
        return contexts, route_symbols

    def resolve_builder(
        node: Optional["tree_sitter.Node"], bindings: dict[str, Optional[list[str]]],
    ) -> Optional[list[str]]:
        """Accumulated group-path prefix if ``node`` is a Vapor RoutesBuilder.

        Returns ``None`` when ``node`` is not a builder rooted at a reserved
        receiver / bound builder variable — that ``None`` is the false-positive
        guard for arbitrary ``.grouped``/``.group`` chains on other types.
        """
        if node is None:  # pragma: no cover - defensive
            return None
        if node.type == "simple_identifier":
            name = node_text(node, source)
            if name in bindings:  # a binding wins over the reserved names
                # ``None`` is an explicit shadow — the name was rebound to a
                # non-builder in this scope, so it is no longer a route builder.
                bound = bindings[name]
                return list(bound) if bound is not None else None
            if name in _VAPOR_RECEIVERS:
                return []
            return None
        if node.type == "navigation_expression":
            # `app.routes` — the Application's RoutesBuilder (no path segment).
            recv, method = _swift_nav_receiver_method(node, source)
            if method == "routes":
                return resolve_builder(recv, bindings)
            return None
        if node.type == "call_expression":
            nav = find_child_by_type(node, "navigation_expression")
            if nav is None:
                return None
            recv, method = _swift_nav_receiver_method(nav, source)
            if method not in _VAPOR_GROUP_METHODS:
                return None
            base = resolve_builder(recv, bindings)
            if base is None:
                return None
            call_suffix = find_child_by_type(node, "call_suffix")
            return base + _swift_string_segments(call_suffix, source)
        return None

    def receiver_display(receiver: Optional["tree_sitter.Node"]) -> str:
        """A readable ``<name>`` for context_name — the root anchor of a chain."""
        node = receiver
        while node is not None:
            if node.type == "simple_identifier":
                return node_text(node, source)
            if node.type == "navigation_expression":
                node, _ = _swift_nav_receiver_method(node, source)
                continue
            if node.type == "call_expression":
                nav = find_child_by_type(node, "navigation_expression")
                node = nav
                continue
            return "route"  # pragma: no cover - defensive
        return "route"  # pragma: no cover - defensive

    def emit_route(
        segments: list[str], http_method: str,
        receiver: Optional["tree_sitter.Node"], method_name: str,
        node: "tree_sitter.Node", handler_suffix: Optional["tree_sitter.Node"],
    ) -> None:
        route_path = "/".join(segments)
        span = Span(
            start_line=node.start_point[0] + 1,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )
        # The ``use:`` handler this file declares goes on the MARKER
        # (``handler_ref``), from which the route-handler linker draws its
        # dispatches_to edge. Not on the context: the vapor.yaml route row
        # would then stamp ``route`` on the handler and the materializer mint
        # a second marker for the same route.
        handler, _ = _swift_handler_reference(
            _swift_labeled_argument(handler_suffix, "use", source), source,
            symbol_by_name,
        )
        contexts.append(UsageContext.create(
            kind="call",
            context_name=f"{receiver_display(receiver)}.{method_name}",
            position="args[last]",
            path=str(file_path),
            span=span,
            metadata={"route_path": route_path, "http_method": http_method},
        ))
        route_symbols.append(make_route_symbol(
            language="swift",
            path=str(file_path),
            span=span,
            method=http_method,
            # Vapor route components arrive without the leading slash; the
            # factory normalizes only an EMPTY path to "/", so the leading
            # slash is supplied here for the name and route_path to carry it.
            route_path=f"/{route_path}" if route_path else "/",
            origin=PASS_ID,
            origin_run_id=run_id,
            is_exported=True,
            handler_ref=handler.id if handler is not None else None,
        ))

    def emit_websocket(
        segments: list[str], receiver: Optional["tree_sitter.Node"],
        node: "tree_sitter.Node", handler_suffix: Optional["tree_sitter.Node"],
    ) -> None:
        """A ``webSocket(path, onUpgrade: handler)`` registration, recorded
        only for a handler this analyzer can name: an inline closure has no
        symbol, and its body's calls already belong to the enclosing
        function."""
        handler, handler_name = _swift_handler_reference(
            _swift_labeled_argument(handler_suffix, "onUpgrade", source), source,
            symbol_by_name,
        )
        if handler_name is None:
            return
        contexts.append(UsageContext.create(
            kind="call",
            context_name=f"{receiver_display(receiver)}.webSocket",
            position="kwargs[onUpgrade]",
            path=str(file_path),
            span=Span(
                start_line=node.start_point[0] + 1,
                start_col=node.start_point[1],
                end_line=node.end_point[0] + 1,
                end_col=node.end_point[1],
            ),
            symbol_ref=handler.id if handler is not None else None,
            metadata={"route_path": "/".join(segments), "handler": handler_name},
        ))

    def handle_call(call: "tree_sitter.Node", bindings: dict[str, Optional[list[str]]]) -> None:
        # A trailing-closure call ``f(args) { }`` is one call_expression, or --
        # in an initializer -- a head ``f(args)`` inside an outer call whose
        # suffix holds just the closures (``_swift_call_head``). The path is
        # read from the head's suffix, the closures from the call's own.
        head = _swift_call_head(call, source)
        nav = find_child_by_type(head, "navigation_expression")
        path_suffix = find_child_by_type(head, "call_suffix")
        closure_suffix = find_child_by_type(call, "call_suffix")
        # Bindings used when descending into a trailing closure — extended only
        # for a `.group(...) { param in … }` sub-builder closure.
        descend_bindings = bindings
        if nav is not None:
            receiver, method = _swift_nav_receiver_method(nav, source)
            if method in _VAPOR_HTTP_METHODS:
                prefix = resolve_builder(receiver, bindings)
                if prefix is not None:
                    emit_route(
                        prefix + _swift_string_segments(path_suffix, source),
                        method.upper(), receiver, method, call, path_suffix,
                    )
            elif method == "on":
                prefix = resolve_builder(receiver, bindings)
                if prefix is not None:
                    verb, on_segs = _swift_on_verb_and_segments(path_suffix, source)
                    if verb in _VAPOR_ON_HTTP_METHODS:
                        emit_route(
                            prefix + on_segs, verb, receiver, method, call, path_suffix,
                        )
            elif method == "webSocket":
                prefix = resolve_builder(receiver, bindings)
                if prefix is not None:
                    emit_websocket(
                        prefix + _swift_string_segments(path_suffix, source),
                        receiver, call, path_suffix,
                    )
            elif method in _VAPOR_GROUP_METHODS:
                prefix = resolve_builder(receiver, bindings)
                if prefix is not None:
                    param = _swift_lambda_param_name(closure_suffix, source)
                    if param is not None:
                        this_prefix = prefix + _swift_string_segments(path_suffix, source)
                        descend_bindings = {**bindings, param: this_prefix}
        # `handle_call` OWNS this call: descend into its trailing closure exactly
        # once (with any group binding) so nested route calls are found without
        # double-processing.
        if closure_suffix is not None:
            walk(closure_suffix, descend_bindings)

    def process_stmt(
        child: "tree_sitter.Node", bindings: dict[str, Optional[list[str]]],
    ) -> dict[str, Optional[list[str]]]:
        """Process one node, returning bindings visible to LATER siblings.

        A ``None`` value means a builder-capable name was shadowed/invalidated
        (see the reassignment cases below); the return type mirrors the
        ``bindings`` param, which already carries that Optional.
        """
        kind = child.type
        if kind == "property_declaration":
            result = bindings
            pattern = find_child_by_type(child, "pattern")
            name_id = (
                find_child_by_type(pattern, "simple_identifier")
                if pattern is not None else None
            )
            if name_id is not None:
                name = node_text(name_id, source)
                rhs = _swift_rhs_after_equals(child)
                prefix = resolve_builder(rhs, bindings) if rhs is not None else None
                if prefix is not None:
                    result = {**bindings, name: prefix}
                elif name in bindings or name in _VAPOR_RECEIVERS:
                    # A `let`/`var` binding a builder-capable name to a
                    # non-builder shadows it (kills the reserved-name anchor).
                    result = {**bindings, name: None}
            # Descend into the initializer/computed body so a route registered
            # there (e.g. `let route = app.get(...)`) is still found.
            walk(child, bindings)
            return result
        if kind == "assignment":
            result = bindings
            target = find_child_by_type(child, "directly_assignable_expression")
            name_id = (
                find_child_by_type(target, "simple_identifier")
                if target is not None else None
            )
            if name_id is not None:
                name = node_text(name_id, source)
                if name in bindings or name in _VAPOR_RECEIVERS:
                    rhs = _swift_rhs_after_equals(child)
                    # ``None`` when reassigned to a non-builder — invalidate /
                    # shadow (fail safe), never keep a stale prefix.
                    result = {
                        **bindings,
                        name: resolve_builder(rhs, bindings) if rhs is not None else None,
                    }
            walk(child, bindings)
            return result
        if kind == "function_declaration":
            # Seed a differently-named RoutesBuilder/Application parameter as a
            # builder root; seeds are scoped to this function's body.
            seeds = dict(bindings)
            for param in child.children:
                if param.type != "parameter":
                    continue
                pname, ptype = _swift_param_name_and_type(param, source)
                if pname is not None and pname != "_" and _swift_is_builder_type(ptype):
                    seeds[pname] = []
            walk(child, seeds)
            return bindings
        if kind == "call_expression":
            handle_call(child, bindings)
            return bindings
        walk(child, bindings)
        return bindings

    def walk(node: "tree_sitter.Node", bindings: dict[str, Optional[list[str]]]) -> None:
        current = bindings
        for child in node.children:
            current = process_stmt(child, current)

    walk(root_node, {})
    return contexts, route_symbols


def _swift_canonical_raw_identifiers(
    tree: "tree_sitter.Tree", source: bytes,
) -> bytes | None:
    """Spell every raw identifier that contains a space with underscores.

    INV-bisok. A backtick RAW IDENTIFIER containing spaces is Swift 6.1's spelling
    for a test name: ``func `posts are returned for an anonymous user`()``.
    tree-sitter-swift 0.7.4 parses it as a ``simple_identifier`` whose text keeps
    the spaces; 0.7.3 cannot parse it at all. The underscored NAME is canonical,
    so a symbol's name and id do not depend on which grammar release is
    installed: every space inside a ``simple_identifier`` that starts with a
    backtick becomes an underscore, byte for byte, so every span still points at
    the real file.

    Only identifier leaves are touched, never string contents (a string's
    ``line_str_text`` is another node type), so ``"use `a b` here"`` survives.
    Returns ``None`` when there is nothing to rewrite.
    """
    spans = [
        (n.start_byte, n.end_byte) for n in iter_tree(tree.root_node)
        if n.type == "simple_identifier"
        and source[n.start_byte:n.start_byte + 1] == b"`"
        and b" " in source[n.start_byte:n.end_byte]
    ]
    if not spans:
        return None
    out = bytearray(source)
    for start, end in spans:
        out[start:end] = source[start:end].replace(b" ", b"_")
    return bytes(out)


#: A ``$`` after an identifier character (``_$foo``, ``a$b``, ``trail$``):
#: Swift reads it as part of the identifier, tree-sitter-swift only at an
#: identifier's start. A byte of 0x80 or above is part of a UTF-8 letter.
_SWIFT_INNER_DOLLAR_RE = re.compile(rb"(?<=[\w\x80-\xff])\$")


def _swift_parse_bytes(source: bytes) -> bytes:
    """The bytes the grammar parses: ``source`` with every ``$`` that follows
    an identifier character spelled ``_`` (WI-jujog).

    tree-sitter-swift accepts ``$`` only at the start of an identifier
    (``$0``, ``$binding``), so parsed as written ``func _$isIdentityEqual``
    reads as ``_`` and an ERROR node: the function would be named ``_``,
    ``struct A$B`` would be ``A``, ``var _$reg`` would be a wildcard pattern
    emitting nothing, and a call ``_$m()`` would call ``_``. Spelled ``_``, the grammar reads one identifier;
    the substitution is one byte for one, so every span is unchanged, and
    the analyzer reads every name from the real bytes (``_$isIdentityEqual``).
    A ``$`` in a string or a comment changes nothing the analyzer reads: the
    literal or comment stays one node.
    """
    return _SWIFT_INNER_DOLLAR_RE.sub(b"_", source)


class _SwiftPass1State(NamedTuple):
    """What Pass 1 of a run of files adds to the run (forked workers): each
    file's imported modules, the conformance-writing extensions in file
    order, the local types, the generic parameters by symbol id, the
    typealias names, and each file's module and the rule that found it
    (``_SwiftModules``: Pass 2 reads the set of the run's named modules)."""

    file_imports: dict[str, set[str]]
    extensions: list["_SwiftExtension"]
    local_types: set[str]
    type_parameters: dict[str, frozenset[str]]
    typealiases: set[str]
    module_of: dict[str, str]
    rule_of: dict[str, str]


class SwiftAnalyzer(TreeSitterAnalyzer):
    """Swift language analyzer using tree-sitter-swift."""

    def parse_source(
        self, parser: "tree_sitter.Parser", source: bytes,
    ) -> "tuple[bytes, tree_sitter.Tree]":
        """Parse the grammar's spelling of ``source``; re-spell raw identifiers.

        The tree is always the parse of :func:`_swift_parse_bytes` of the
        returned bytes (WI-jujog: a ``$`` inside an identifier), and the
        returned bytes are the real file, or, when a raw identifier needed
        canonical spelling, that spelling (INV-bisok, see
        :func:`_swift_canonical_raw_identifiers`). Both rewrites are
        length-preserving, so every span is unchanged, and both are
        idempotent, so Pass 2's re-parse of the returned bytes through this
        hook gives the same tree.
        """
        tree = parser.parse(_swift_parse_bytes(source))
        canonical = _swift_canonical_raw_identifiers(tree, source)
        if canonical is None:
            return source, tree
        return canonical, parser.parse(_swift_parse_bytes(canonical))

    lang = "swift"
    file_patterns: ClassVar[list[str]] = ["*.swift"]
    grammar_module = "tree_sitter_swift"
    #: Pass 1 only adds to the tables of :class:`_SwiftPass1State`; Pass 2
    #: of a file reads the run's tables and leaves its import table and its
    #: route symbols as effects, so both passes may run in forked workers.
    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads what :meth:`pass2_facts` returns; it may run in forked
    #: workers.
    declares_pass2_facts: ClassVar[bool] = True

    def __init__(self) -> None:
        super().__init__()
        self._pending_route_symbols: list[Symbol] = []
        #: WI-sogof: every ``init`` of the run, by its owner's LAST name segment
        #: (``Inner`` for ``Outer.Inner.init``). ``global_symbols`` keeps one
        #: symbol per name and every init of a type is named ``Type.init``, so
        #: the construction chooser needs them all from here. Filled in
        #: :meth:`register_symbol`, read in Pass 2, and cleared in
        #: :meth:`post_process` so a second analysis in the same process does
        #: not inherit the first one's declarations (the base clears its own
        #: registries for the same reason).
        self._initializers: dict[str, list[Symbol]] = {}
        #: ... and every nominal TYPE, by name, so an init can be traced to the
        #: declaration whose body holds it (``_swift_declaring_type``).
        self._type_decls: dict[str, list[Symbol]] = {}
        #: WI-kipof: the ids of the run's LOCAL types (declared in a function,
        #: closure or accessor), which no name lookup outside that body may
        #: answer with. Filled in Pass 1, where the declaration nodes are.
        self._local_types: set[str] = set()
        #: The generic parameter names in scope at each init and type of the
        #: run, by symbol id, and every typealias name the run declares:
        #: whether a closure can be a value of an init parameter's type
        #: (``_swift_closure_named``). Filled in Pass 1, where the nodes are.
        self._type_parameters: dict[str, frozenset[str]] = {}
        self._typealiases: set[str] = set()
        #: ADR-0064: the module of every file (``_SwiftModules``, set by
        #: :meth:`analyze` for its tree), each file's import table, and the
        #: modules each file imports (read in Pass 1, for an ``init`` declared
        #: in an extension). Cleared by :meth:`analyze` when the run ends.
        self._modules: _SwiftModules | None = None
        self._import_scopes: dict[str, ImportScope] = {}
        self._file_imports: dict[str, set[str]] = {}
        #: Every ``extension`` of the run that writes a conformance, read in
        #: Pass 1 (:func:`_swift_extensions`). Pass 2's first file joins them
        #: to the types they extend (:func:`_swift_state_extension_conformances`)
        #: and empties the list, BEFORE any call is read: the analyzer's own
        #: ancestor walk reads ``base_classes`` from Pass 2's first call on,
        #: so in-file and cross-file answers see the same supertypes.
        self._extensions: list[_SwiftExtension] = []
        #: The route symbols of the file in Pass 2 (``extract_file_edges``),
        #: sent back with its effects; ``None`` outside that path.
        self._file_route_symbols: list[Symbol] | None = None

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """The base two-pass analysis, with each file's module found by
        :class:`_SwiftModules` and every file's import table in the result
        (``AnalysisResult.import_scopes``): a file with no ``import`` has an
        empty one, which still tells the linkers that this file's calls are
        reported for them to resolve."""
        self._modules = _SwiftModules(repo_root)
        try:
            result = super().analyze(repo_root, max_files)
            result.import_scopes = dict(self._import_scopes)
        finally:
            self._modules = None
            self._import_scopes = {}
            self._file_imports = {}
            self._extensions = []
            self._file_route_symbols = None
        return result

    def _module(self, rel_path: str) -> str:
        """The module of the file at ``rel_path``; ``""`` outside :meth:`analyze`."""
        return self._modules.module(rel_path) if self._modules is not None else ""

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract functions, classes, structs, protocols, enums from a Swift file."""
        analysis = _extract_symbols_from_file(
            tree, source, rel_path, run.execution_id, self._module(rel_path),
        )
        self._file_imports[rel_path] = {
            path for path, kind in _swift_imports(tree, source) if kind is None
        }
        self._extensions.extend(_swift_extensions(tree.root_node, source, rel_path))
        for sym in analysis.symbols:
            node = analysis.node_for_symbol.get(sym.id)
            if node is None:  # pragma: no cover - every symbol the extractor emits has its node
                continue
            if sym.kind in _SWIFT_CONSTRUCTIBLE_KINDS and _swift_is_local_declaration(node):
                self._local_types.add(sym.id)
            if sym.kind == "constructor" or sym.kind in _SWIFT_CONSTRUCTIBLE_KINDS:
                generic = _swift_type_parameter_names(node, source)
                if generic:
                    self._type_parameters[sym.id] = frozenset(generic)
        if b"typealias" in source:
            for node in iter_tree(tree.root_node):
                if node.type == "typealias_declaration":
                    name = node.child_by_field_name("name")
                    if name is not None:
                        self._typealiases.add(_swift_name(name, source))
        return analysis

    def register_symbol(
        self, symbol: Symbol, global_symbols: dict,
    ) -> None:
        """Register symbol by its name (``Type.method``; a type by its bare name).

        The ``NameResolver`` suffix index handles short-name lookups. This is
        also the one place every init and every type of the run is still
        visible: the line below overwrites by name, so the construction
        chooser's tables are filled here.
        """
        if symbol.kind == "constructor":
            owner = symbol.name.rsplit(".", 1)[0]
            self._initializers.setdefault(owner.rsplit(".", 1)[-1], []).append(symbol)
        elif symbol.kind in _SWIFT_CONSTRUCTIBLE_KINDS:
            self._type_decls.setdefault(symbol.name, []).append(symbol)
        global_symbols[symbol.name] = symbol

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict,
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call and import edges from a Swift file, and its import
        table (:func:`_swift_import_scope`) for the linkers."""
        named_modules = self._join_extensions()
        self._import_scopes[rel_path] = _swift_import_scope(
            tree, source, self._module(rel_path), named_modules,
        )
        return _extract_edges_from_file(
            tree, source, rel_path,
            local_symbols, global_symbols,
            run.execution_id, resolver,
            module_of=self._module,
            file_imports=self._file_imports,
            method_return_type_registry=self._method_return_type_registry,
            field_type_registry=self._field_type_registry,
            file_symbols=self.file_symbols(local_symbols),
            initializers=self._initializers,
            type_decls=self._type_decls,
            local_types=self._local_types,
            type_parameters=self._type_parameters,
            typealiases=self._typealiases,
        )

    def fresh_pass1_state(self) -> _SwiftPass1State:
        """Empty Pass-1 tables, put on ``self`` for a forked worker."""
        state = _SwiftPass1State({}, [], set(), {}, set(), {}, {})
        (self._file_imports, self._extensions, self._local_types,
         self._type_parameters, self._typealiases) = state[:5]
        if self._modules is not None:
            self._modules.module_of, self._modules.rule_of = state.module_of, state.rule_of
        return state

    def merge_pass1_state(self, state: _SwiftPass1State) -> None:
        """Add a worker's Pass-1 tables to the run's, in file order."""
        self._file_imports.update(state.file_imports)
        self._extensions.extend(state.extensions)
        self._local_types.update(state.local_types)
        self._type_parameters.update(state.type_parameters)
        self._typealiases.update(state.typealiases)
        if self._modules is not None:
            self._modules.module_of.update(state.module_of)
            self._modules.rule_of.update(state.rule_of)

    def _join_extensions(self) -> set[str]:
        """Join the run's conformance extensions to the types they extend
        (:func:`_swift_state_extension_conformances`) once, and empty the
        list; the run's named modules."""
        modules = self._modules.module_of if self._modules is not None else {}
        named_modules = {m for m in modules.values() if m}
        extensions, self._extensions = self._extensions, []
        if extensions:
            _swift_state_extension_conformances(
                extensions, self._type_decls, self._local_types, self._typealiases,
                self._module, self._file_imports, named_modules,
            )
        return named_modules

    def pass2_facts(self) -> tuple[()]:
        """Pass 2 reads the run's tables from ``self``. The extensions are
        joined here, in this process, before any file's Pass 2: that join
        writes the ``base_classes`` of Pass-1 symbols, which a worker's copy
        would keep to itself."""
        self._join_extensions()
        return ()

    def extract_file_edges(
        self, facts: tuple[()], tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict,
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> tuple[list[Edge], tuple[str, ImportScope, list[Symbol]]]:
        """Pass 2 of one file; its effects are its path and its route
        symbols, which :meth:`extract_usage_contexts_from_file` adds to the
        list returned here (it runs after this, on the same file), and its
        import table."""
        edges = self.extract_edges_from_file(
            tree, source, file_path, rel_path, local_symbols, global_symbols,
            run, import_aliases, resolver,
        )
        self._file_route_symbols = []
        return edges, (rel_path, self._import_scopes[rel_path], self._file_route_symbols)

    def merge_file_effects(
        self, facts: tuple[()], effects: tuple[str, ImportScope, list[Symbol]],
    ) -> None:
        """Add a file's import table and route symbols to the run's."""
        rel_path, scope, route_symbols = effects
        self._import_scopes[rel_path] = scope
        self._pending_route_symbols.extend(route_symbols)

    def extract_usage_contexts_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, symbol_by_name: dict[str, Symbol],
    ) -> list[UsageContext]:
        """Extract Vapor/Hummingbird route usage contexts and stash route symbols."""
        run_id = getattr(self, "_current_run_id", "")
        contexts, route_symbols = _extract_vapor_usage_contexts(
            tree.root_node, source, file_path, symbol_by_name, run_id,
        )
        if self._file_route_symbols is not None:
            # Pass 2 through extract_file_edges: the file's effects carry them.
            self._file_route_symbols.extend(route_symbols)
        else:
            self._pending_route_symbols.extend(route_symbols)
        return contexts

    def post_process(
        self, symbols: list[Symbol], edges: list[Edge],
        usage_contexts: list[UsageContext], run: "AnalysisRun",
    ) -> tuple[list[Symbol], list[Edge], list[UsageContext]]:
        """Add stashed route symbols to the final result, and reset per-run state."""
        symbols.extend(self._pending_route_symbols)
        self._pending_route_symbols = []
        # INV-fatap: the analyzer is a module-level singleton, so the label map
        # must not survive into the next repository's analysis (the base clears
        # its field / return-type registries at the same point, for the same
        # reason).
        self._initializers = {}
        self._type_decls = {}
        self._local_types = set()
        self._type_parameters = {}
        self._typealiases = set()
        return symbols, edges, usage_contexts


_analyzer = SwiftAnalyzer()


def is_swift_tree_sitter_available() -> bool:
    """Check if tree-sitter with Swift grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("swift")
def analyze_swift(repo_root: Path) -> AnalysisResult:
    """Analyze Swift files in a repository."""
    return _analyzer.analyze(repo_root)
