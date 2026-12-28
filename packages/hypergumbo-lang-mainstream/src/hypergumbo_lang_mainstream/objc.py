# SPDX-License-Identifier: AGPL-3.0-or-later
"""Objective-C analyzer using tree-sitter.

This analyzer extracts classes, protocols, methods, properties and C
functions from Objective-C source files (.m, .mm, .h). It uses tree-sitter-objc for parsing
when available, falling back gracefully when the grammar is not installed.

Node types handled:
- class_interface: @interface declarations
- class_implementation: @implementation definitions
- protocol_declaration: @protocol definitions
- method_declaration: Method declarations in interfaces
- method_definition: Method implementations
- property_declaration: @property declarations
- function_definition: C functions (WI-rivin), named by their function
  declarator; a send in one is drawn from it
- preproc_include: #import statements
- message_expression: [receiver message] method calls

Pre-parse rewrite (history: WI-lafom):
tree-sitter-objc does not preprocess, so an Apple SDK macro that expands to
syntax is a syntax error to it, and its error recovery falls back to C: a
``@property`` under a ``NS_ASSUME_NONNULL_BEGIN`` becomes ``@`` plus a C
``function_declarator``, and no ``property_declaration`` node is produced at
all. No published grammar release fixes this, so
:func:`_objc_macro_parse` (reached by both passes through
:func:`_objc_parse`) retries a failing file through a
byte-length-preserving rewrite of the three macro families that actually break
the parse (``NS_ASSUME_NONNULL_BEGIN``/``_END`` in the wrapping position,
``NS_ENUM``/``NS_OPTIONS``/``NS_CLOSED_ENUM``, and availability/deprecation
macros such as ``API_AVAILABLE(...)``), keeping the result only when it
strictly reduces ERROR nodes. **Both passes below go through it and both use the
bytes it returns**: Pass 2 re-reads and re-parses the file, so rewriting in Pass 1
alone would desynchronise the two passes' spans.

Members under ``#ifdef`` (WI-rivin part 2): tree-sitter-objc reads the members
of an ``@implementation`` / ``@interface`` / ``@protocol`` under ``#if`` as
Objective-C but under ``#ifdef`` / ``#ifndef`` as C, so they were no symbols.
:func:`_objc_parse` reparses such a file with those keywords spelled ``#if``
(same bytes; :func:`_objc_member_branch_respelling`) and keeps the parse when
it has less damage, while the branches are still named from the directives as
written.

Preprocessor branches in identity (WI-sifar, scheme v19): a class, protocol,
method, property or C function hashes the ``#if`` / ``#ifdef`` / ``#else``
branches open at it (``_objc_branch_slot`` over ``c_family_open_guards``), so
two whole ``@implementation Foo`` under ``#ifdef A`` and its ``#else`` no
longer tie; a declaration outside every branch, and every declaration of a
header whose only conditional is its include guard, hashes what it did.

Objective-C++ (a ``.mm``, or a header holding C++ too; ``objcxx.py``). The
file is read by both analyzers, and each construct has one owner. Every
function outside an ObjC container (``@interface`` / ``@implementation`` /
``@protocol`` .. ``@end``) is C++'s, so this analyzer emits no symbol for it:
the C++ analyzer names it as C++ does (``nsCocoaWindow::Show``, a method of
its class, where this grammar saw a C function ``Show``). A message send in
such a function is drawn from that C++ symbol: :func:`_objcxx_cpp_callers`
runs the C++ analyzer's own symbol pass over the file's C++ view, so the id
is the one the C++ analyzer emits. A send outside every container and
function is drawn from the file.

The other way, a C++ call in an ObjC method of an Objective-C++ file
(``mGeckoChild->DispatchEvent(e)`` in ``[ChildView keyDown:]``) is bound here
when the language gives its target in hand, among the C++ functions and
methods of the run's Objective-C++ files (:func:`_objcxx_cpp_call`): a call on
an instance variable, a ``self->`` one, a property's ``_name``, a parameter or
a local whose declared class is ``C`` binds ``C::name``; a qualified call
``A::f(..)`` binds ``A::f`` (the qualifier may be broken over lines); a bare
call ``f(..)`` binds the free function ``f`` of the same file when it is
global, in an anonymous namespace, or in a namespace a using-directive above
the call opens (:func:`_objcxx_bare_visible`), never one of another named namespace.
One definition (in a ``.mm`` or C++ source) of that name binds; else its one
declaration; two (overloads) or none: no edge. Nothing else is emitted for a
C++ call: an unresolved one is no edge, as before.

Three-pass analysis:
- Pass 1: Extract all symbols from all files; per file, the methods of each class
  by selector and side (``FileAnalysis.members``) and the declared classes of
  properties and instance variables. The parts of one class in one file
  (``@interface``, class extension, ``@implementation``, under the same
  branches) are then merged into one class symbol: the first part is kept,
  its base classes and protocols joined by the others'
  (``_objc_merge_class_parts``). A named category hashes ``Foo(Extra)``, so
  it merges apart from its class. A send in a merged-away part's body is
  still drawn from the class, and where a same-name category shares the
  file, the kept class gets ``contains`` edges to that part's members
  (``_objc_merged_part_contains``).
- Pass 1.5: Propagate each class's base_classes into its methods' meta['parent_base_classes'] (so .m @implementation methods inherit the .h @interface bases for framework pattern matching)
- Pass 2: Emit #import edges and one call edge per message send.

Which sends the analyzer binds, and what it reports (ADR-0064, batch 5d).
Objective-C has one flat namespace of classes and no overloading: a method is
its class, its selector (labels and colons) and its side (``-`` instance,
``+`` class). A send is bound here only on what the language gives in hand:

* ``[self sel]``: the class the send is written in, found by POSITION, and its
  method of that selector and of the caller's side declared or defined in THIS
  file (a definition before a declaration; two of either: not bound). Marked
  ``own_type``. ``[[self class] sel]`` is the same with the class side.
* ``[Foo sel]`` with ``Foo`` a class name: the class method ``+sel`` of ``Foo``
  declared or defined in THIS file, by the same rule. Marked ``qualified``.

Every other send goes out as an unresolved stub with its facts, and the shared
linkers decide through the file's table (an empty one, of namespaces: an
``#import`` names a file of text, ``@class`` a name, neither binds one):
``enclosing_class`` for a send to ``self`` the file does not answer
(``super_receiver`` for ``super``); ``qualifier`` for a class message; the
declared class in ``receiver_type_hint`` for a receiver whose type the code
states (a local, a parameter of a method, of a C function or of a block, a
fast-enumeration variable, an instance variable or the ``_name`` a property
synthesises, ``self.<property>``, a nested send whose return type is
registered or whose selector is of the ``alloc`` / ``new`` / ``init`` family,
which returns its receiver's class); nothing for ``id`` or any receiver nobody
types. Deleted: the bind by selector among the methods of the caller's file
whatever the receiver, and the bind by selector among every file's methods
(the suffix index split a keyword selector so that ``[self y:1]`` reached
``setX:y:``).

A send in a C function is drawn from that function. A send outside every
method and C function (a file-scope initialiser) is anchored on the class or
protocol whose body holds it, else on the file.

A keyword selector: the stub's id folds its ``:`` to ``.`` (``make_symbol_id``),
so ``setX:y:`` is whole only in ``meta["callee_name"]``, which is where the
inherited-calls linker reads a stub's callee (``stub_callee_name``). Of a type
declared several times the linker asks the declarations in source files before
those in headers, and binds the first that holds the method: a ``.m`` file's
``@implementation`` definition before a header ``@interface``'s declaration.

Declared names: Objective-C has no package or namespace. ``qualified_name`` is
the name each kind already carries (``Foo``, ``Foo.setX:y:``, ``Foo.prop``),
and a protocol's member is named after its protocol (``P.sel``) there only:
``Symbol.name`` and every id stay as they were (no hash input moves).

Receiver typing (history: WI-higob, WI-garar): an unresolved send whose receiver is
lowercase still gets a class. It comes from the receiver's declaration in
the enclosing body -- a typed parameter, local or fast-enumeration variable
(``_objc_declared_receiver_types``) -- from the return class of a nested
send ``[[obj make] frob]`` (``_objc_send_result_class``), or from the
declared type of a ``self.<property>`` receiver (``_self_property_type``).
Return classes come from a registry aggregated in Pass 1 and merged with
``load_library_signatures("objc")``, in-repo declarations first. The class
is carried in ``receiver_type_hint``, and becomes the module hint only when
it is not a class the repo declares.

ONE GUARD, BOTH ARMS (history: WI-dason). The module slot asserts an EXTERNAL owner
(ADR-0051), so a class the repo declares never fills it -- whichever arm found
the class: the declared-receiver arm or the class-MESSAGE arm (``[Svc alloc]``,
``[DDLog log:...]``). A project class rides in ``receiver_type_hint`` (a typed
receiver) or ``qualifier`` (a class message, the caller's own class included)
only, which sends the stub to ``inherited_calls`` Site 2 on THAT class.

A non-class type KEYWORD (``__auto_type``, ``instancetype``; :data:`_OBJC_NON_CLASS_TYPE_SPELLINGS`)
is not a declared class at all: the declaration is read the way ``id x = ...``
is, so the class its initialiser's send returns types it (the registered return
class, else the receiver's class for a selector of the ``alloc`` / ``new`` /
``init`` family) or nothing does. A nullability qualifier the grammar misreads
as a type (``nonnull``; :data:`_OBJC_NULLABILITY_QUALIFIERS`) is skipped for
the class after it.
"""

from __future__ import annotations

import bisect
import itertools
import math
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Iterable, Optional, Sequence

from hypergumbo_core.library_signatures import load_library_signatures
from hypergumbo_core.discovery import classify_dot_m_file, find_files
from hypergumbo_core.ir import (
    AnalysisRun, Edge, ExternalRef, PASS_VERSION, Span, Symbol, make_pass_id,
)
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core import resolved_by
from hypergumbo_lang_mainstream.header_owner import headers_owned_by, is_objcxx_header
from hypergumbo_lang_mainstream.cpp_xpcom import mentions_table_macro, run_foreign_definitions
from hypergumbo_lang_mainstream.objcxx import (
    CxxFunction, cxx_functions, objcxx_scan, shared_cxx_functions,
)
from hypergumbo_lang_mainstream import cpp as _cpp
from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    record_partial_parse,
    skipping_failed_file,
    AnalysisResult,
    TreeSitterAnalyzer,
    enclosing_declared_symbol,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    symbols_at,
    distinguish_same_line_ids,
)
from hypergumbo_core.analyze.c_family import (
    c_family_declarator, c_family_reparse, c_family_scope_chain,
)
from hypergumbo_core.overload_arity import nested_qualified_name
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE, PASS_CRASHED

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("objc")


def _is_objc_tree_sitter_available_legacy() -> bool:  # pragma: no cover - replaced by TreeSitterAnalyzer
    """Unused stub; availability is checked by TreeSitterAnalyzer._check_grammar_available."""
    pass


def find_objc_files(root: Path) -> list[Path]:
    """Find Objective-C files, disambiguating .m and .h files via content.

    Extensions:
    - .m: Shared with MATLAB and Wolfram — classified by content
    - .mm: Objective-C++ (unambiguous)
    - .h: Shared with C and C++ — only the headers ``header_owner`` gives to
      ObjC (those carrying an ObjC marker; an unmarked header goes to C or
      C++ even in a pure-ObjC project), so no header is parsed by two
      grammars (WI-somod).
    """
    result = list(find_files(root, ["*.mm"]))
    result.extend(headers_owned_by(root, "objc"))
    # Ambiguous .m files — only include if classified as Objective-C
    result.extend(p for p in find_files(root, ["*.m"]) if classify_dot_m_file(p) == "objc")
    return result


def _extract_type_name(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract type name from a type_name node, handling pointers."""
    parts: list[str] = []
    for child in node.children:
        if child.type in ("primitive_type", "type_identifier"):
            parts.append(node_text(child, source))
        elif child.type == "abstract_pointer_declarator":
            parts.append("*")
    return "".join(parts)


#: Spellings that sit where a declaration's class would and are NOT classes
#: (WI-dason). ``__auto_type`` is clang's type-inference keyword and
#: ``instancetype`` the related-result-type keyword; both parse as a
#: ``type_identifier``, so without this list a receiver declared with one
#: would carry the KEYWORD as its class. ``id`` and ``Class`` are the same
#: family; the grammar parses them as non-``type_identifier`` nodes, and they
#: are listed so that a grammar change cannot start typing a receiver as ``id``.
_OBJC_NON_CLASS_TYPE_SPELLINGS: frozenset[str] = frozenset(
    {"__auto_type", "instancetype", "id", "Class"}
)

#: Nullability QUALIFIERS the grammar does not know, so they parse as a
#: ``type_identifier`` AHEAD of the class they qualify (WI-dason):
#: ``(nonnull NSString *)path`` reads ``nonnull`` first. Unlike a keyword they
#: do not mean "no class": the class is the NEXT ``type_identifier``. ``nullable`` / ``_Nonnull`` / ``__nonnull`` and the
#: rest parse as ``type_qualifier`` and never reach here.
_OBJC_NULLABILITY_QUALIFIERS: frozenset[str] = frozenset(
    {"nonnull", "null_unspecified", "null_resettable"}
)


def _objc_declared_class(
    type_identifiers: "Iterable[tree_sitter.Node]", source: bytes,
) -> str | None:
    """The class a declaration names, given its ``type_identifier`` nodes in
    document order, or ``None`` (WI-dason).

    A nullability qualifier is skipped; the first other spelling is the
    declared type, and a keyword in :data:`_OBJC_NON_CLASS_TYPE_SPELLINGS`
    means the declaration names no class at all.
    """
    for node in type_identifiers:
        text = node_text(node, source)
        if text in _OBJC_NULLABILITY_QUALIFIERS:
            continue
        return None if text in _OBJC_NON_CLASS_TYPE_SPELLINGS else text
    return None


def _objc_return_class(signature: str | None, owner: str | None) -> str | None:
    """The bare class an objc signature returns, or ``None``.

    WI-higob. :func:`_extract_objc_signature` renders ``(...): NSString*``; the
    part after ``: `` minus the pointer star is the class. ``instancetype`` /
    ``id`` carry no class of their own: ``instancetype`` IS the owner, ``id``
    is unknown. Primitives (``BOOL``, ``NSInteger``) and ``void`` are not
    receiver types the catalogue keys by and yield ``None``.
    """
    if not signature or ": " not in signature:
        return None
    ret = signature.rsplit(": ", 1)[1].replace("*", "").strip()
    if ret == "instancetype":
        return owner
    if not ret or ret == "id" or not ret[:1].isupper() or ret.isupper():
        return None
    return ret


def _extract_objc_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract method signature from an Objective-C method declaration/definition.

    Returns signature like:
    - "(int x, int y): int" for methods with return type
    - "(NSString* message)" for void methods (void omitted)
    - "(): NSString*" for no-params methods with return type

    Args:
        node: The method_declaration or method_definition node.
        source: The source code bytes.

    Returns:
        The signature string, or None if extraction fails.
    """
    params: list[str] = []
    return_type: Optional[str] = None

    for child in node.children:
        if child.type == "method_type":
            # This is the return type
            type_name_node = find_child_by_type(child, "type_name")
            if type_name_node:
                return_type = _extract_type_name(type_name_node, source)
        elif child.type == "method_parameter":
            # Extract parameter type and name
            param_type = None
            param_name = None
            for subchild in child.children:
                if subchild.type == "method_type":
                    type_name_node = find_child_by_type(subchild, "type_name")
                    if type_name_node:
                        param_type = _extract_type_name(type_name_node, source)
                elif subchild.type == "identifier":
                    param_name = node_text(subchild, source)
            if param_type and param_name:
                params.append(f"{param_type} {param_name}")

    params_str = ", ".join(params)
    signature = f"({params_str})"

    if return_type and return_type != "void":
        signature += f": {return_type}"

    return signature


@dataclass
class FileAnalysis:
    """Intermediate analysis result for a single file."""

    symbols: list[Symbol] = field(default_factory=list)
    #: ``(class, selector, is a class method)`` -> the file's methods of that
    #: class with that selector and side, each with whether it is a
    #: DEFINITION (a ``method_definition``; else a declaration). The one table
    #: an analyzer bind reads (:func:`_own_member`): the language's own
    #: evidence for ``[self sel]`` and ``[Foo sel]`` is the class, which
    #: position or the receiver names, and this file's declaration of the
    #: method on it. ``-m`` and ``+m`` share ``Symbol.name`` (``Foo.m``); the
    #: side is kept here, not on the symbol.
    members: dict[tuple[str, str, bool], list[tuple[Symbol, bool]]] = field(default_factory=dict)
    #: ``<Class>.<ivar>`` -> the class an instance variable is declared with
    #: (``@interface Foo { NSString *_name; }``, or in the ``@implementation``'s
    #: braces). Aggregated across files like ``property_types``.
    ivar_types: dict[str, str] = field(default_factory=dict)
    #: ``<Class>.<selector>`` -> the bare class a method returns
    #: (``instancetype`` resolved to the class), keyed the way every other
    #: analyzer's return-type registry is, so ``load_library_signatures``
    #: rows merge into it (WI-higob, WI-lalot).
    method_return_types: dict[str, str] = field(default_factory=dict)
    #: ``<Class>.<property>`` -> the bare class the ``@property`` declares
    #: (WI-garar). Aggregated across pass 1 the way ``method_return_types``
    #: is, because ObjC declares properties in the ``@interface`` and
    #: implements methods in the ``@implementation`` and those are
    #: idiomatically DIFFERENT FILES -- ``session`` declared in ``Foo.h`` and
    #: sent ``[self.session …]`` from ``Foo.m`` -- so a per-file map resolves
    #: neither.
    property_types: dict[str, str] = field(default_factory=dict)


def _extract_class_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract class name from class_interface or class_implementation node.

    The identifier that follows ``@interface`` / ``@implementation``, met by
    walking the children from the first and stopping there: ``node.children``
    would build the list of every member of the class, and this runs for each
    send and each C++ call in it."""
    child = node.child(0)
    while child is not None:
        if child.type == "identifier":
            return node_text(child, source)
        child = child.next_sibling
    return None  # pragma: no cover


def _objc_category_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """The category name of ``@interface Cls (Cat)`` / ``@implementation Cls (Cat)``, else ``None``.

    tree-sitter-objc shapes a category as the same ``class_interface`` /
    ``class_implementation`` node with ``( identifier )`` after the class
    identifier, so the class symbol minted for it carries the FRAMEWORK class's
    name. The result is stored as the class symbol's ``meta["category"]``,
    which ``analyze`` reads to keep ``UIImage`` / ``NSData`` out of the
    project-class set: a category extends a class the repo does not define
    (WI-higob).
    """
    seen_paren = False
    for child in node.children:
        if child.type == "(":
            seen_paren = True
        elif seen_paren and child.type == "identifier":
            return node_text(child, source)
    return None


def _extract_base_classes_objc(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract base classes/protocols from Objective-C class interface.

    Objective-C uses single inheritance and multiple protocol conformance:
        @interface Dog : Animal <MyProtocol>      -> ["Animal", "MyProtocol"]
        @interface Cat : Animal <A, B>            -> ["Animal", "A", "B"]

    The AST structure:
    - First identifier = class name
    - Second identifier (after `:`) = superclass
    - parameterized_arguments contains protocol conformance
    """
    base_classes: list[str] = []
    seen_class_name = False
    seen_colon = False

    for child in node.children:
        if child.type == "identifier":
            if not seen_class_name:
                # First identifier is the class name, skip it
                seen_class_name = True
            elif seen_colon:
                # Identifier after `:` is the superclass
                base_classes.append(node_text(child, source))
        elif child.type == ":":
            seen_colon = True
        elif child.type == "parameterized_arguments":
            # Protocol conformance: <ProtocolA, ProtocolB>
            for param_child in child.children:
                if param_child.type == "type_name":
                    type_id = find_child_by_type(param_child, "type_identifier")
                    if type_id:
                        base_classes.append(node_text(type_id, source))

    return base_classes


def _extract_protocol_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract protocol name from protocol_declaration node."""
    for child in node.children:
        if child.type == "identifier":
            return node_text(child, source)
    return None  # pragma: no cover


def _extract_method_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract method selector from method_declaration or method_definition.

    Objective-C selectors include colons for keyword parts:
    ``-(void)setX:(int)x Y:(int)y`` → ``setX:Y:``

    The tree-sitter-objc AST interleaves identifier (selector keyword) and
    method_parameter nodes: ``identifier(setX) method_parameter(:int x)
    identifier(Y) method_parameter(:int y)``.  An identifier followed by a
    method_parameter is a keyword part and gets ``:`` appended.
    """
    parts: list[str] = []
    children = node.children
    for i, child in enumerate(children):
        if child.type == "identifier":
            name = node_text(child, source)
            # Keyword selector: identifier followed by method_parameter
            next_child = children[i + 1] if i + 1 < len(children) else None
            if next_child is not None and next_child.type == "method_parameter":
                parts.append(name + ":")
            else:
                parts.append(name)

    if parts:
        return "".join(parts)
    return None  # pragma: no cover


def _extract_property_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract property name from property_declaration node."""
    # Property declaration has a struct_declaration child with the var name
    struct_decl = find_child_by_type(node, "struct_declaration")
    if struct_decl:
        for child in struct_decl.children:
            if child.type == "struct_declarator":
                # May be pointer_declarator or identifier
                for decl_child in child.children:
                    if decl_child.type == "pointer_declarator":
                        for ptr_child in decl_child.children:
                            if ptr_child.type == "identifier":
                                return node_text(ptr_child, source)
                    elif decl_child.type == "identifier":
                        return node_text(decl_child, source)
    return None  # pragma: no cover


def _extract_property_type(node: "tree_sitter.Node", source: bytes) -> str | None:
    """The declared class of a ``property_declaration``, or ``None``.

    WI-garar. The type sits one node from the name
    :func:`_extract_property_name` reads::

        property_declaration
          @property  property_attributes_declaration
          struct_declaration
            type_identifier(NSURLSession)      <- this
            struct_declarator -> pointer_declarator -> identifier(session)

    ``None`` for a property whose type is not a plain class name -- ``id``, a
    block type, a primitive -- which is the honest answer rather than a guess:
    an unqualifiable name in the module slot asserts a type that does not exist
    (INV-fazim).
    """
    struct_decl = find_child_by_type(node, "struct_declaration")
    if struct_decl is None:  # pragma: no cover - a property always declares one
        return None
    # THE LAST ``type_identifier``, NOT THE FIRST. A property may carry a MACRO
    # where a type would sit -- ``@property (strong) IBOutlet UIImageView *v;``
    # parses to TWO ``type_identifier`` children, ``IBOutlet`` then
    # ``UIImageView`` -- and taking the first would write the macro into the
    # module slot as though it were a class. The type adjacent to the
    # declarator is the type.
    # ``IBInspectable`` and the ``__weak`` / ``__block`` qualifiers take the
    # same shape.
    return _declared_member_class(struct_decl, source)


def _self_property_type(
    receiver: "tree_sitter.Node | None",
    source: bytes,
    enclosing_class: str | None,
    property_types: dict[str, str],
) -> str | None:
    """The declared class of a ``self.<property>`` receiver, or ``None``.

    Deliberately narrow in two ways, each pinned by a sentinel test
    (WI-garar):

    * the chain root must be ``self``. ``other.prop`` would need ``other``
      typed first, which is a different (and more speculative) inference.
    * the lookup is keyed on the DECLARING class only, so a property inherited
      from a superclass is not resolved. Walking the base chain has its own
      false-positive surface -- a subclass may redeclare -- and is not
      attempted here.
    """
    if receiver is None or receiver.type != "field_expression":
        return None
    if enclosing_class is None:  # a send outside every method has no ``self``
        return None
    root = next((c for c in receiver.children if c.type == "identifier"), None)
    if root is None or node_text(root, source) != "self":
        return None
    field = next(
        (c for c in receiver.children if c.type == "field_identifier"), None,
    )
    if field is None:  # pragma: no cover - a field_expression always names one
        return None
    return property_types.get(f"{enclosing_class}.{node_text(field, source)}")


def _is_class_method(node: "tree_sitter.Node") -> bool:
    """Whether a ``method_declaration`` / ``method_definition`` is a class
    method (``+``); an instance method (``-``) otherwise. ``[self m]`` in a
    ``+`` method sends to the class, so it means ``+m``; in a ``-`` method,
    ``-m``. The side is not in ``Symbol.name`` (``-m`` and ``+m`` share
    ``Foo.m``, a stable-id input that this batch does not change)."""
    return any(child.type == "+" for child in node.children)


def _enclosing_protocol_objc(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The ``@protocol`` a declaration is written in, or ``None``."""
    current = node.parent
    while current is not None:
        if current.type == "protocol_declaration":
            return _extract_protocol_name(current, source)
        current = current.parent
    return None  # pragma: no cover - the grammar parses no method outside a class or protocol


def _declared_member_qualified_name(
    node: "tree_sitter.Node", source: bytes, name: str, member: str,
) -> str:
    """The declared name of a method or property (ADR-0064, batch 5d): ``name``
    (already ``Class.member``), or ``Protocol.member`` for a protocol's member,
    whose ``Symbol.name`` is the bare member. Objective-C has no namespace, so
    nothing goes in front of the class. Written to ``qualified_name`` only:
    ``name`` is a stable-id input and stays as it was."""
    if name != member:
        return name
    protocol = _enclosing_protocol_objc(node, source)
    return f"{protocol}.{member}" if protocol else name


def _declared_member_class(
    struct_decl: "tree_sitter.Node", source: bytes,
) -> str | None:
    """The class a ``struct_declaration`` (a ``@property``'s or an instance
    variable's) declares, or ``None``: its LAST ``type_identifier`` (a macro
    such as ``IBOutlet`` may sit before the type), unless that is a type
    keyword (:data:`_OBJC_NON_CLASS_TYPE_SPELLINGS`). ``id``, a block type or
    a primitive has none."""
    type_nodes = [c for c in struct_decl.children if c.type == "type_identifier"]
    if not type_nodes:
        return None
    text = node_text(type_nodes[-1], source)
    return None if text in _OBJC_NON_CLASS_TYPE_SPELLINGS else text


def _ivar_types(node: "tree_sitter.Node", source: bytes, owner: str) -> dict[str, str]:
    """``<owner>.<ivar>`` -> declared class, for the instance variables in the
    braces of a ``class_interface`` / ``class_implementation`` ``node``."""
    found: dict[str, str] = {}
    block = find_child_by_type(node, "instance_variables")
    if block is None:
        return found
    for ivar in block.children:
        struct_decl = find_child_by_type(ivar, "struct_declaration")
        if ivar.type != "instance_variable" or struct_decl is None:
            continue
        declared = _declared_member_class(struct_decl, source)
        if declared is None:
            continue
        for declarator in struct_decl.children:
            if declarator.type != "struct_declarator":
                continue
            name = _first_descendant(declarator, "identifier")
            if name is not None:
                found.setdefault(f"{owner}.{node_text(name, source)}", declared)
    return found


def _get_enclosing_class_objc(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Walk up the tree to find enclosing class/implementation name."""
    current = node.parent
    while current is not None:
        if current.type in ("class_interface", "class_implementation"):
            return _extract_class_name(current, source)
        current = current.parent
    return None


def _objc_branch_slot(
    node: "tree_sitter.Node", source: bytes, name: str,
    branches: "Optional[tree_sitter.Node]" = None,
) -> str:
    """The qualified-name slot an Objective-C stable id hashes: the
    preprocessor branches open at ``node`` (``c_family_open_guards``,
    WI-sifar) and ``name``, or ``""`` outside every branch, so only a guarded
    declaration's id differs from what it was. Two ``@implementation Foo``
    (or ``@interface``, ``@protocol``) under ``#ifdef A`` and its ``#else``
    tied, with their methods and properties, until scheme v19; a whole-file
    include guard is not a branch.

    ``branches`` is the root of the tree whose directives name the branches,
    when it is not ``node``'s own (``_objc_parse``: a member-branch reparse
    spells ``#ifdef`` as ``#if``): the branches are read at ``node``'s first
    byte there."""
    if branches is not None:
        at = branches.descendant_for_byte_range(node.start_byte, node.start_byte + 1)
        if at is not None and at.start_byte == node.start_byte:
            node = at
    return nested_qualified_name(
        c_family_scope_chain(node, source, types=False, guards=True), name,
    )


def _extract_symbols_from_file(
    file_path: Path,
    parser: "tree_sitter.Parser",
    run: AnalysisRun,
    repo_rel_path: str,
    objcxx_containers: list[tuple[int, int]] | None = None,
) -> FileAnalysis:
    """Extract symbols from a single Objective-C file.

    ``objcxx_containers``: the file is Objective-C++, with these ObjC
    containers (``objcxx_scan``); a function outside every one of them is the
    C++ analyzer's (module docstring).

    Uses iterative traversal to avoid RecursionError on deeply nested code.

    ``repo_rel_path`` is the repo-relative path of this file (computed in
    ``analyze()`` via ``relative_to(repo_root)``). ``file_path`` / the legacy
    ``rel_path`` local below are absolute (``find_objc_files`` yields absolute
    paths), so the file-identity anchor MUST be derived from
    ``repo_rel_path`` — folding the absolute path would make stable_ids
    location-dependent (WI-bokab).
    """
    analysis = FileAnalysis()
    rel_path = str(file_path)
    # File-identity anchor for this file's symbols (WI-bokab). Folded into
    # compute_stable_id's containing slot so same-(kind, name, qualified_name)
    # symbols in different files hash distinctly. Uses the repo-relative path
    # (NOT the absolute ``rel_path`` above) so the id is location-independent.
    file_stable_id = _analyzer._file_anchor(repo_rel_path)

    try:
        source = file_path.read_bytes()
    except (OSError, IOError):  # pragma: no cover
        return analysis

    containers = objcxx_containers
    source, tree, branch_tree = _objc_parse(parser, source)
    # The tree whose directives name the branches, when it is another one
    # (a member-branch reparse, WI-rivin part 2).
    branches = branch_tree.root_node if branch_tree is not tree else None
    # Recorded AFTER the macro-rewrite retry, so only the damage the retry
    # could not repair is reported (WI-bulaz).
    record_partial_parse(run, repo_rel_path, tree)

    for node in iter_tree(tree.root_node):
        if node.type in ("class_interface", "class_implementation"):
            class_name = _extract_class_name(node, source)
            if class_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                # A named category is its own symbol, and its stable id
                # hashes ``Foo(Extra)``: the category name, so the category
                # no longer ties with its class or another category (WI-juzit,
                # decision C3). Its name stays the class's (``Foo``, the
                # category in ``meta["category"]``): a category adds methods
                # to the class, and receivers typed by the class find them
                # through the class's name.
                _category = _objc_category_name(node, source)
                hashed_name = f"{class_name}({_category})" if _category else class_name
                symbol_id = make_symbol_id("objc", rel_path, start_line, end_line, class_name, "class")

                # Extract base classes/protocols for inheritance linker
                base_classes = _extract_base_classes_objc(node, source)
                _class_meta: dict[str, Any] = {}
                if base_classes:
                    _class_meta["base_classes"] = base_classes
                if _category:
                    _class_meta["category"] = _category
                meta = _class_meta or None

                symbol = Symbol(
                    id=symbol_id,
                    name=class_name,
                    qualified_name=class_name,
                    kind="class",
                    language="objc",
                    path=rel_path,
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta=meta,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="class", name=hashed_name, file_stable_id=file_stable_id,
                        qualified_name=_objc_branch_slot(node, source, hashed_name, branches),
                    ),
                    shape_id=_analyzer.compute_shape_id(node),
                )
                analysis.symbols.append(symbol)
                for _key, _ivar_class in _ivar_types(node, source, class_name).items():
                    analysis.ivar_types.setdefault(_key, _ivar_class)

        elif node.type == "protocol_declaration":
            protocol_name = _extract_protocol_name(node, source)
            if protocol_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("objc",
                    rel_path, start_line, end_line, protocol_name, "protocol"
                )

                symbol = Symbol(
                    id=symbol_id,
                    name=protocol_name,
                    qualified_name=protocol_name,
                    kind="protocol",
                    language="objc",
                    path=rel_path,
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="protocol", name=protocol_name, file_stable_id=file_stable_id,
                        qualified_name=_objc_branch_slot(node, source, protocol_name, branches),
                    ),
                    shape_id=_analyzer.compute_shape_id(node),
                )
                analysis.symbols.append(symbol)

        elif node.type in ("method_declaration", "method_definition"):
            method_name = _extract_method_name(node, source)
            if method_name:
                # Prefix with class name if inside a class
                current_class = _get_enclosing_class_objc(node, source)
                full_name = f"{current_class}.{method_name}" if current_class else method_name
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("objc", rel_path, start_line, end_line, full_name, "method")

                # Extract signature
                signature = _extract_objc_signature(node, source)
                # WI-higob: the return-type registry's producer side.
                _ret_class = _objc_return_class(signature, current_class)
                if _ret_class is not None:
                    analysis.method_return_types.setdefault(full_name, _ret_class)

                symbol = Symbol(
                    id=symbol_id,
                    name=full_name,
                    qualified_name=_declared_member_qualified_name(
                        node, source, full_name, method_name,
                    ),
                    kind="method",
                    language="objc",
                    path=rel_path,
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    signature=signature,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="method", name=full_name, file_stable_id=file_stable_id,
                        qualified_name=_objc_branch_slot(node, source, full_name, branches),
                    ),
                    shape_id=_analyzer.compute_shape_id(node),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "objc"),
                    line_span=end_line - start_line + 1,
                )
                analysis.symbols.append(symbol)
                if current_class:
                    analysis.members.setdefault(
                        (current_class, method_name, _is_class_method(node)), [],
                    ).append((symbol, node.type == "method_definition"))

        elif node.type == "function_definition":
            # A C function in an Objective-C file (WI-rivin part 3): a free
            # function, inside an ``@implementation`` too, named by its
            # declarator (``c_family_declarator``; a macro-call shape names
            # nothing, and so does a recovered ``Class)aClass { .. }`` with
            # no function declarator, the tail of a method header).
            shape = c_family_declarator(node)
            leaf = shape.name if shape.function_declarator is not None else None
            if containers is not None and not _objcxx_in_container(node.start_byte, containers):
                leaf = None  # Objective-C++: the C++ analyzer's
            if leaf is not None and leaf.type == "identifier":
                fn_name = node_text(leaf, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                analysis.symbols.append(Symbol(
                    id=make_symbol_id("objc", rel_path, start_line, end_line, fn_name, "function"),
                    name=fn_name,
                    qualified_name=fn_name,
                    kind="function",
                    language="objc",
                    path=rel_path,
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="function", name=fn_name, file_stable_id=file_stable_id,
                        qualified_name=_objc_branch_slot(node, source, fn_name, branches),
                    ),
                    shape_id=_analyzer.compute_shape_id(node),
                    cyclomatic_complexity=compute_cyclomatic_complexity(node, "objc"),
                    line_span=end_line - start_line + 1,
                ))

        elif node.type == "property_declaration":
            prop_name = _extract_property_name(node, source)
            if prop_name:
                current_class = _get_enclosing_class_objc(node, source)
                full_name = f"{current_class}.{prop_name}" if current_class else prop_name
                start_line = node.start_point[0] + 1
                symbol_id = make_symbol_id("objc", rel_path, start_line, start_line, full_name, "property")

                symbol = Symbol(
                    id=symbol_id,
                    name=full_name,
                    qualified_name=_declared_member_qualified_name(
                        node, source, full_name, prop_name,
                    ),
                    kind="property",
                    language="objc",
                    path=rel_path,
                    span=Span(
                        start_line=start_line,
                        end_line=start_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="property", name=full_name, file_stable_id=file_stable_id,
                        qualified_name=_objc_branch_slot(node, source, full_name, branches),
                    ),
                    shape_id=_analyzer.compute_shape_id(node),
                )
                analysis.symbols.append(symbol)
                # WI-garar: keep the DECLARED CLASS too, keyed the way
                # the call site can ask for it.
                _prop_type = _extract_property_type(node, source)
                if _prop_type is not None and current_class:
                    analysis.property_types.setdefault(
                        f"{current_class}.{prop_name}", _prop_type,
                    )

    # Two same-name declarations on one line are two symbols with one location
    # id: the later takes its ``@<column>`` (ADR-0036 Ruling 1), before the
    # edge pass reads an id off a symbol.
    distinguish_same_line_ids(analysis.symbols)
    return analysis


def _extract_import_path(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract import path from preproc_include node."""
    # Check for system_lib_string (<...>)
    for child in node.children:
        if child.type == "system_lib_string":
            text = node_text(child, source)
            # Remove angle brackets
            return text.strip("<>")
        elif child.type == "string_literal":
            # Local import "..."
            for str_child in child.children:
                if str_child.type == "string_content":
                    return node_text(str_child, source)
    return None  # pragma: no cover


_MESSAGE_PUNCTUATION = frozenset({"[", "]", ":", "comment"})


def _message_receiver_node(
    node: "tree_sitter.Node",
) -> "tree_sitter.Node | None":
    """The child of a ``message_expression`` that IS the receiver.

    ONE fact with ONE home (WI-garar). Three places need to know which child
    is the receiver -- the selector extractor, the receiver extractor, and the
    emit site that types a nested receiver -- and all three ask this helper, so
    they agree by construction. Each deciding for itself would encode the same
    unstated assumption -- that a receiver is either a bare identifier or a
    nested send -- and every other receiver shape would desynchronise the parse
    in a DIFFERENT way at each site.

    The grammar flattens a message send, receiver first::

        message_expression
          [  <receiver>  identifier(sel) : <arg>  identifier(sel2) : <arg2>  ]

    so the receiver is simply the first child that is not the opening bracket.
    It may be an ``identifier``, a ``field_expression`` (``self.session``), a
    nested ``message_expression``, or a subscript / call / string-literal /
    cast expression.

    Returns ``None`` for a malformed send with nothing but punctuation.
    """
    for child in node.children:
        if child.type in _MESSAGE_PUNCTUATION:
            continue
        return child
    return None  # pragma: no cover - a send always has a receiver


def _extract_message_selector(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract the selector from a message_expression.

    ``[receiver selectorPart1:arg selectorPart2:arg2]`` → ``selectorPart1:selectorPart2:``

    The tree-sitter-objc grammar flattens keyword messages — selector keywords,
    colons, and arguments are all direct children of ``message_expression``::

        message_expression
          [ identifier(receiver) identifier(removeItemAtPath) : identifier(path) identifier(error) : &err ]

    Selector keywords are identifiers followed by ``:``; argument identifiers
    follow ``:`` and must be skipped.  Simple messages like ``[obj doSomething]``
    have a single identifier after the receiver with no colon.
    """
    parts: list[str] = []
    receiver = _message_receiver_node(node)
    children = node.children

    for i, child in enumerate(children):
        # Skip the receiver BY NODE IDENTITY, not as "the first ``identifier``
        # child": for every receiver that is not an identifier, the first
        # identifier is the SELECTOR, and skipping it would return the first
        # ARGUMENT as the selector -- ``[self.session dataTaskWithRequest:req]``
        # would yield ``req``. Asking the one helper which child is the receiver
        # makes the two extractors agree by construction (WI-garar).
        if child is receiver:
            continue
        if child.type != "identifier":
            continue
        # Check if NEXT sibling is ":"
        next_child = children[i + 1] if i + 1 < len(children) else None
        if next_child is not None and next_child.type == ":" and (
            source[next_child.end_byte:next_child.end_byte + 1] == b":"
            or source[max(child.start_byte - 2, 0):child.start_byte] == b"::"
        ):
            # Objective-C++: a C++ name in an argument (``[d setObject:
            # nsCocoaUtils::ToNSString(s) forKey:k]``) is read as keywords
            # by a grammar with no ``::``; its parts are no keyword.
            continue
        if next_child is not None and next_child.type == ":":
            # Keyword part: identifier before ":"
            parts.append(node_text(child, source) + ":")
        elif not parts:
            # Simple message (no colons) like [obj doSomething]
            parts.append(node_text(child, source))
        # Otherwise it's an argument identifier — skip

    if parts:
        return "".join(parts)
    return None  # pragma: no cover


def _extract_message_receiver(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract the receiver identifier from a ``message_expression``.

    Returns the receiver name when it is a simple identifier (e.g.,
    ``self``, ``NSString``, ``viewModel``). Returns None for nested
    message receivers like ``[[obj alloc] init]`` — there is no single
    receiver name to attribute the call to.

    The unresolved-edge path uses this with the ObjC convention that class
    names are PascalCase: a receiver whose first letter is uppercase is a
    class-message target, and becomes the ``module_path`` of the structured
    ``dst_ref`` unless the repo declares that class. A lowercase receiver
    (``self``, ``super``, a local) has no class of its own; it is typed, if
    at all, from its declaration in the enclosing body (WI-nigah, WI-higob).
    """
    receiver = _message_receiver_node(node)
    if receiver is not None and receiver.type == "identifier":
        return node_text(receiver, source)
    return None


#: The declarations a send is anchored on, nearest first (INV-bamij, by
#: POSITION: ``enclosing_declared_symbol``): its method or C function (a
#: symbol since WI-rivin), else the class or protocol whose body holds it. A
#: send in none of them has the FILE for its caller.
_OBJC_CALLER_NODES = frozenset({
    "method_definition", "function_definition", "class_implementation", "class_interface",
    "protocol_declaration",
})


def _enclosing_method_node(node: "tree_sitter.Node") -> "tree_sitter.Node | None":
    """The ``method_definition`` that holds ``node`` (through any block), or
    ``None`` for a send in a C function or at file scope."""
    current = node.parent
    while current is not None:
        if current.type == "method_definition":
            return current
        current = current.parent
    return None


def _own_member(
    members: dict[tuple[str, str, bool], list[tuple[Symbol, bool]]],
    owner: str,
    selector: str,
    class_side: bool,
) -> Symbol | None:
    """The method ``selector`` of class ``owner`` on that side (``+`` when
    ``class_side``) that THIS file declares, or ``None``.

    A class's declarations in one file (``@interface``, a class extension,
    categories, the ``@implementation``) are one class: Objective-C has one
    namespace of classes. A definition is preferred to a declaration of the
    same method (they are one method; the body is what runs). Two definitions
    (two ``#if`` branches, a category redefining a method) or, with no
    definition, two declarations: not chosen here, the send is reported.
    """
    found = members.get((owner, selector, class_side), [])
    definitions = [sym for sym, is_definition in found if is_definition]
    candidates = definitions or [sym for sym, _ in found]
    return candidates[0] if len(candidates) == 1 else None


def _first_descendant(node: "tree_sitter.Node", kind: str) -> "tree_sitter.Node | None":
    """The first descendant of ``kind`` in document order, or ``None``."""
    for sub in iter_tree(node):
        if sub.type == kind:
            return sub
    return None


#: The method families whose result is the receiver's class (clang's
#: "related result types", the Objective-C ARC specification's method
#: families): ``+alloc`` / ``+new`` on a class give an instance of that class,
#: ``-init`` an object of the receiver's type, whatever the declaration
#: writes (``id``) or wherever it is declared (``NSObject``). A selector is in
#: a family when its first word, leading underscores skipped, is the family's
#: name and is not followed by a lowercase letter (``initWithURL:`` is,
#: ``initialize`` is not).
_OBJC_RELATED_RESULT_FAMILY = re.compile(r"_*(?:alloc|new|init)(?![a-z])")


def _objc_send_result_class(
    msg: "tree_sitter.Node",
    source: bytes,
    types: dict[str, str],
    registry: dict[str, str],
) -> str | None:
    """The class a ``message_expression`` RETURNS, or ``None``.

    WI-higob. The receiver's class is the declared map's answer for a
    lowercase receiver (``self`` included: the method's class), the name
    itself for a class message, or -- for a nested receiver ``[[obj make]
    frob]`` -- this function on the inner send. The registry, keyed
    ``<class>.<selector>``, answers first; else a selector of the ``alloc``
    / ``new`` / ``init`` family returns the receiver's class
    (:data:`_OBJC_RELATED_RESULT_FAMILY`), so ``[[Foo alloc] initWithX:x]``
    is a ``Foo``.

    The nested receivers are walked in a loop, innermost first: a send
    nested a few hundred deep would exhaust Python's recursion limit.
    """
    chain = [msg]
    receiver = _extract_message_receiver(msg, source)
    while receiver is None:
        inner = next((c for c in chain[-1].children if c.type == "message_expression"), None)
        if inner is None:
            return None
        chain.append(inner)
        receiver = _extract_message_receiver(inner, source)
    owner = receiver if receiver[:1].isupper() else types.get(receiver)
    for send in reversed(chain):
        selector = _extract_message_selector(send, source)
        if owner is None or not selector:
            return None
        registered = registry.get(f"{owner}.{selector}")
        if registered is None and _OBJC_RELATED_RESULT_FAMILY.match(selector):
            registered = owner
        owner = registered
    return owner


def _objc_declared_receiver_types(
    root: "tree_sitter.Node", source: bytes, registry: dict[str, str] | None = None,
) -> list[tuple[int, int, dict[str, str]]]:
    """Per method / function body: ``(start_byte, end_byte, {receiver name: declared class})``.

    WI-higob (objc). Three declaration shapes carry a receiver's class:
    a typed parameter ``(NSFileManager *)fm`` (``method_parameter`` ->
    ``type_identifier`` + trailing ``identifier``), a local
    ``NSFileManager *x = ...`` (``declaration`` -> ``type_identifier`` +
    the identifier under its declarator), and a fast-enumeration loop
    ``for (NSString *p in paths)`` (``for_statement``, whose direct children
    carry the same ``type_identifier`` + ``pointer_declarator`` pair), and a
    parameter of a C function or of a block, ``^(NSData *d)``
    (``parameter_declaration``, the same pair).
    ``id obj`` has no ``type_identifier`` and stays untyped. Last declaration
    wins within a body, which is what a rebinding means in straight-line code.
    """
    spans: list[tuple[int, int, dict[str, str]]] = []
    for node in iter_tree(root):
        if node.type not in ("method_definition", "function_definition"):
            continue
        types: dict[str, str] = {}
        if node.type == "method_definition":
            # ``self`` in a method is an object of the method's class (in a
            # class method, the class itself: ``[self alloc]`` is an
            # instance of it). Read only for a NESTED send's receiver; a send
            # to ``self`` takes its own route in ``_extract_edges_from_file``.
            own_class = _get_enclosing_class_objc(node, source)
            if own_class is not None:
                types["self"] = own_class
        for sub in iter_tree(node):
            if sub.type == "method_parameter":
                t_cls = _objc_declared_class(
                    (d for d in iter_tree(sub) if d.type == "type_identifier"),
                    source,
                )
                names = [c for c in sub.children if c.type == "identifier"]
                if t_cls is not None and names:
                    types[node_text(names[-1], source)] = t_cls
            elif sub.type in ("declaration", "for_statement", "parameter_declaration"):
                # WI-higob: `for (NSString *p in paths)` declares `p`'s class in
                # exactly the shape a local declaration uses -- a direct
                # `type_identifier` plus a `pointer_declarator` -- so it reads
                # through the same branch. A C-style `for (int i = 0; ...)` wraps
                # its own `declaration` child, which `iter_tree` reaches on its
                # own, and contributes no direct `type_identifier` here.
                # WI-dason: a non-class keyword (``__auto_type x = ...``) is no
                # declared class, so it falls to the registry branch below; a
                # leading ``nonnull`` is skipped for the class after it.
                t = _objc_declared_class(
                    (c for c in sub.children if c.type == "type_identifier"),
                    source,
                )
                # ...but ONLY the declarator binds in a fast-enumeration loop. The
                # COLLECTION is also a direct `identifier` child of the
                # `for_statement`, so accepting `identifier` here would type `paths`
                # itself as `NSString`, keying `[paths count]` on NSString rather than
                # NSArray.
                _binders = (
                    ("pointer_declarator",) if sub.type == "for_statement"
                    else ("init_declarator", "pointer_declarator", "identifier")
                )
                for c in sub.children:
                    if c.type in _binders:
                        name = c if c.type == "identifier" else _first_descendant(c, "identifier")
                        if name is None:  # pragma: no cover - a declarator always names something
                            continue
                        if t is not None:
                            types[node_text(name, source)] = t
                            continue
                        # WI-higob: ``id x = [obj sel]`` -- no declared class;
                        # the registry knows what ``sel`` returns. WI-dason:
                        # ``__auto_type x = [obj sel]`` is the same case.
                        msg = next((m for m in c.children if m.type == "message_expression"), None)
                        if msg is not None and registry:
                            ret = _objc_send_result_class(msg, source, types, registry)
                            if ret is not None:
                                types[node_text(name, source)] = ret
        spans.append((node.start_byte, node.end_byte, types))
    return spans


def _objc_receiver_types_at(
    spans: list[tuple[int, int, dict[str, str]]], node: "tree_sitter.Node",
) -> dict[str, str]:
    """The innermost body's declared-receiver map holding ``node`` (``{}`` outside any)."""
    best: dict[str, str] = {}
    best_len: int | None = None
    for start, end, types in spans:
        if start <= node.start_byte < end and (best_len is None or end - start < best_len):
            best, best_len = types, end - start
    return best


def _receiver_declared_class(
    name: str,
    types_here: dict[str, str],
    enclosing_class: str | None,
    ivar_types: dict[str, str],
    property_types: dict[str, str],
) -> str | None:
    """The class the code declares a receiver identifier ``name`` with, or
    ``None``: a local or parameter of the body (``types_here``), else, inside
    a method of ``enclosing_class``, an instance variable of that class, else
    the ``_name`` ivar a ``@property name`` synthesises (the compiler's default
    name). Only the class itself is looked at: an ivar of a superclass, or a
    property synthesised under another name (``@synthesize p = q;``), is not."""
    declared = types_here.get(name)
    if declared is not None or enclosing_class is None:
        return declared
    ivar = ivar_types.get(f"{enclosing_class}.{name}")
    if ivar is not None or not name.startswith("_"):
        return ivar
    return property_types.get(f"{enclosing_class}.{name[1:]}")


def _objc_merge_class_parts(symbols: list[Symbol]) -> list[tuple[Symbol, Symbol]]:
    """Merge the parts of one class in one file into one symbol (WI-juzit,
    decision C3), in place; return each merged-away part with the symbol
    that holds it now.

    Objective-C has one namespace of classes, and the ``@interface``, class
    extension (``@interface Foo ()``) and ``@implementation`` of ``Foo`` in a
    file each minted a ``class Foo``: one hashed text, so one pre-split id,
    told apart only by order. Those parts are exactly the file's class
    symbols that share a stable id: same name (a named category's id hashes
    ``Foo(Extra)``, so the parts of one category merge apart from the
    class), same branches, same file. The FIRST part in span order is kept
    (it holds the group's id, so no id renumbers) with its span; the others'
    base classes and protocols join its ``meta["base_classes"]``, in order.
    """
    groups: dict[Optional[str], list[Symbol]] = {}
    for sym in symbols:
        if sym.kind == "class" and sym.stable_id is not None:
            groups.setdefault(sym.stable_id, []).append(sym)
    merged: list[tuple[Symbol, Symbol]] = []
    dropped: set[int] = set()
    for parts in groups.values():
        if len(parts) < 2:
            continue
        parts.sort(key=lambda p: (p.span.start_line, p.span.start_col) if p.span else (0, 0))
        kept = parts[0]
        bases: list[str] = []
        for part in parts:
            for base in (part.meta or {}).get("base_classes", []):
                if base not in bases:
                    bases.append(base)
        if bases:
            kept.meta = {**(kept.meta or {}), "base_classes": bases}
        for part in parts[1:]:
            dropped.add(id(part))
            merged.append((part, kept))
    symbols[:] = [s for s in symbols if id(s) not in dropped]
    return merged


def _objc_merged_part_positions(
    merged: list[tuple[Symbol, Symbol]],
) -> dict[tuple[int, int], Symbol]:
    """Each merged-away part's position with the symbol that holds it now,
    for Pass 2's position index (a send in a removed part's body)."""
    return {
        (part.span.start_line, part.span.start_col): kept
        for part, kept in merged if part.span is not None
    }


def _objc_merged_part_contains(
    symbols: list[Symbol], merged: list[tuple[Symbol, Symbol]], run: AnalysisRun,
) -> list[Edge]:
    """``contains`` edges from the kept class symbol to the members of its
    merged-away parts, in a file that also holds a same-name class symbol
    (a category of the class, whose name is the class's).

    The kept symbol has the first part's span. With a second ``Foo`` in the
    file, the containment linker picks among same-file containers by span,
    and none holds a member of a merged-away part (the ``@implementation``
    after the ``@interface``): it rooted the member at the file. The analyzer
    knows the member's part, so it says where the member belongs; the linker
    places only what no edge placed. With no other ``Foo`` in the file the
    linker's name match already reaches the one class, and nothing is
    emitted. A part is a category's when the kept symbol is (its parts merge
    with each other), so a category's members stay the category's. A member
    inside a part's span is that part's (a method of an ``@implementation``
    is named by its class), so the span decides alone.
    """
    edges: list[Edge] = []
    for part, kept in merged:
        if part.span is None or not any(
            s.kind == "class" and s.name == kept.name and s is not kept for s in symbols
        ):
            continue
        for member in symbols:
            if (
                member.kind in ("method", "property") and member.span is not None
                and part.span.start_line <= member.span.start_line
                and member.span.end_line <= part.span.end_line
            ):
                edges.append(Edge.create(
                    src=kept.id, dst=member.id, edge_type="contains",
                    line=member.span.start_line, evidence_type="enclosing_scope",
                    origin=PASS_ID, origin_run_id=run.execution_id,
                ))
    return edges


def _extract_edges_from_file(
    file_path: Path,
    parser: "tree_sitter.Parser",
    analysis: FileAnalysis,
    run: AnalysisRun,
    project_classes: frozenset[str] = frozenset(),
    method_return_types: dict[str, str] | None = None,
    property_types: dict[str, str] | None = None,
    ivar_types: dict[str, str] | None = None,
    merged_parts: dict[tuple[int, int], Symbol] | None = None,
    objcxx_callers: "_ObjCxxCallers | None" = None,
    objcxx_index: "dict[str, list[CxxFunction]] | None" = None,
) -> list[Edge]:
    """The ``imports`` edges and one call edge per message send of a file.

    ``objcxx_callers``: the file is Objective-C++; a send outside its ObjC
    containers is drawn from the C++ function holding it, else the file.

    A send is bound only to the method the language gives in hand: ``[self
    sel]`` and ``[Foo sel]`` to the class's own method of that side declared
    in this file (:func:`_own_member`). Every other send is an unresolved stub
    with its facts (module docstring). The caller is found by POSITION
    (``_OBJC_CALLER_NODES``), the file when no declaration holds the send.

    Uses iterative traversal to avoid RecursionError on deeply nested code.
    """
    edges: list[Edge] = []
    rel_path = str(file_path)
    file_id = make_file_id("objc", rel_path)
    # A merged-away class part's body still draws its sends from its class
    # (``_objc_merge_class_parts``).
    decl_index = {**(merged_parts or {}), **symbols_at(analysis.symbols)}

    try:
        source = file_path.read_bytes()
    except (OSError, IOError):  # pragma: no cover
        return edges

    source, tree = _objc_parse_source(parser, source)
    _registry = method_return_types or {}
    _properties = property_types or {}
    _ivars = ivar_types or {}
    _recv_spans = _objc_declared_receiver_types(tree.root_node, source, _registry)

    def bound(callee: Symbol, src: str, line: int, scoped_by: str) -> Edge:
        return Edge.create(
            src=src, dst=callee.id, edge_type="calls", line=line,
            evidence_type="message_send", origin=PASS_ID,
            origin_run_id=run.execution_id, resolved_by=scoped_by,
        )

    for node in iter_tree(tree.root_node):
        # Handle imports
        if node.type == "preproc_include":
            # Check if it's #import (not #include)
            has_import = any(c.type == "#import" for c in node.children)
            if has_import:
                import_path = _extract_import_path(node, source)
                if import_path:
                    line = node.start_point[0] + 1
                    # A full id, not the bare header path: a bare path is not
                    # an id, and finalize's 4-part fallback would render it
                    # with the PATH in the lang slot and ``<unknown>`` in the
                    # path slot (``Foundation/Foundation.h:<unknown>:0-0:...``),
                    # which the validator flags as
                    # non_canonical_language_prefix (INV-dulah). Same shape as
                    # cpp's include edge: lang, header path, empty span, the
                    # ``header`` name/kind pair.
                    edges.append(Edge.create(
                        src=file_id,
                        dst=f"objc:{import_path}:0-0:header:header",
                        edge_type="imports",
                        line=line,
                        evidence_type="import_statement",
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                    ))
            continue
        if node.type == "call_expression" and objcxx_callers is not None and objcxx_index:
            cxx_edge = _objcxx_cpp_call(
                node, source, decl_index, objcxx_index, rel_path, run,
                lambda name, owner, at: _receiver_declared_class(
                    name, _objc_receiver_types_at(_recv_spans, at), owner, _ivars, _properties,
                ),
            )
            if cxx_edge is not None:
                edges.append(cxx_edge)
            continue
        if node.type != "message_expression":
            continue
        selector = _extract_message_selector(node, source)
        if not selector:  # pragma: no cover - a send always names a selector
            continue
        line = node.start_point[0] + 1
        caller = enclosing_declared_symbol(node, decl_index, _OBJC_CALLER_NODES)
        caller_id = caller.id if caller is not None else file_id
        if objcxx_callers is not None and not _objcxx_in_container(
            node.start_byte, objcxx_callers.containers,
        ):
            cxx_caller = objcxx_callers.caller_at(node)
            caller_id = cxx_caller.id if cxx_caller is not None else file_id
        method_node = _enclosing_method_node(node)
        # The class the send is written in, by position. ``self``, ``super``
        # and an instance variable mean something only inside its methods.
        enclosing = _get_enclosing_class_objc(node, source)
        in_method = method_node is not None and enclosing is not None
        recv_node = _message_receiver_node(node)
        receiver = _extract_message_receiver(node, source)
        types_here = _objc_receiver_types_at(_recv_spans, node)

        # ``[[self class] m]``: ``-class`` (NSObject) returns the class of the
        # receiver, so this is a class message to the method's class.
        to_own_class = (
            in_method and recv_node is not None and recv_node.type == "message_expression"
            and _extract_message_receiver(recv_node, source) == "self"
            and _extract_message_selector(recv_node, source) == "class"
        )
        if in_method and (receiver in ("self", "super") or to_own_class):
            if receiver != "super":
                own = _own_member(
                    analysis.members, enclosing, selector,
                    to_own_class or _is_class_method(method_node),
                )
                if own is not None:
                    edges.append(bound(own, caller_id, line, resolved_by.OWN_TYPE))
                    continue
            edges.append(make_unresolved_edge(
                "objc", caller_id, selector, line, PASS_ID, run.execution_id,
                enclosing_class=enclosing,
                super_receiver=receiver == "super",
                call_construct="method",
            ))
            continue

        if receiver is not None and receiver[:1].isupper() and receiver not in types_here:
            # A class message (``[Foo make]``, ``[Foo alloc]``): the receiver
            # NAMES a class. Its class method in this file binds; otherwise the
            # linker reads the name through the file's table (``qualifier``).
            # A class the repository does not declare is also the module
            # (WI-nigah): the IO catalogue keys its rows by class.
            own = _own_member(analysis.members, receiver, selector, True)
            if own is not None:
                edges.append(bound(own, caller_id, line, resolved_by.QUALIFIED))
                continue
            external = receiver not in project_classes
            edges.append(make_unresolved_edge(
                "objc", caller_id, selector, line, PASS_ID, run.execution_id,
                module_hint=receiver if external else "external",
                dst_ref=ExternalRef(lang="objc", module_path=receiver, name=selector)
                if external else None,
                qualifier=receiver,
                call_construct="method",
            ))
            continue

        # A receiver whose class the code states: a declared identifier
        # (WI-higob), a nested send's registered return class (WI-higob; the
        # RECEIVER position only, WI-garar), a ``self.<property>`` (WI-garar).
        # Anything else (``id``, a cast, a subscript) is untyped.
        if receiver is not None:
            declared = _receiver_declared_class(
                receiver, types_here, enclosing if in_method else None,
                _ivars, _properties,
            )
        elif recv_node is not None and recv_node.type == "message_expression":
            declared = _objc_send_result_class(recv_node, source, types_here, _registry)
        else:
            declared = _self_property_type(
                recv_node, source, enclosing if in_method else None, _properties,
            )
        # WI-dason: a project class is a symbol, not a module; only a class
        # the repository does not declare fills the module slot.
        external = declared is not None and declared not in project_classes
        edges.append(make_unresolved_edge(
            "objc", caller_id, selector, line, PASS_ID, run.execution_id,
            module_hint=declared if external and declared else "external",
            dst_ref=ExternalRef(lang="objc", module_path=declared, name=selector)
            if external and declared else None,
            receiver_type_hint=declared,
            call_construct="method",
        ))

    return edges


#: ``NS_ASSUME_NONNULL_BEGIN`` / ``_END``. Harmless in isolation -- the grammar
#: reads a lone one as an expression -- but WRAPPING a declaration it breaks the
#: parse, and every modern Apple-style header wraps its declarations in a pair.
_OBJC_ASSUME_NONNULL = re.compile(rb"\bNS_ASSUME_NONNULL_(?:BEGIN|END)\b")

#: ``NS_ENUM`` / ``NS_OPTIONS`` / ``NS_CLOSED_ENUM``. A leading ``typedef`` is part
#: of the match and is CONSUMED: ``typedef enum S { ... };`` is a typedef with no
#: declarator and yields a MISSING ``type_identifier`` -- a NEW parse failure
#: inside the fix for parse failures.
#: ``enum S { ... };`` parses clean and keeps the tag name.
_OBJC_NS_ENUM = re.compile(
    rb"(?:\btypedef\s+)?\bNS_(?:ENUM|OPTIONS|CLOSED_ENUM)\s*\(\s*"
    rb"[A-Za-z_][A-Za-z0-9_ *]*,\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)"
)


#: Availability / deprecation attribute macros, matched PREFIX-TOLERANTLY. An
#: exact list of Apple's names -- ``API_AVAILABLE``, ``NS_DEPRECATED`` and so on
#: -- misses a project's own wrappers, and silently: a name search over an
#: incomplete vocabulary does not error, it returns clean. A project prefix
#: such as ``AF_API_AVAILABLE`` is therefore matched too, and one such wrapper
#: can account for nearly every ERROR node in a file.
_OBJC_AVAILABILITY = re.compile(
    rb"\b(?:[A-Z][A-Z0-9_]*_)?"
    rb"(?:API|NS)_(?:AVAILABLE|UNAVAILABLE|DEPRECATED)[A-Z0-9_]*"
    rb"\s*\((?:[^()]|\([^()]*\))*\)"
)


def _objc_blank(match: "re.Match[bytes]") -> bytes:
    """Replace a match with spaces, KEEPING ITS NEWLINES.

    Byte length alone is not enough. tree-sitter derives a node's row from the
    newlines before it, so blanking a macro that spans lines -- and
    ``API_DEPRECATED("msg",\n ios(9, 13))`` does -- preserves every byte offset
    and still shifts every following line number up. Every span the analyzer
    reports after that point would name the wrong line in the real file.
    """
    return bytes(b if b == 0x0A else 0x20 for b in match.group(0))


def _objc_rewrite_unparseable(source: bytes) -> bytes:
    """Rewrite the three macro families tree-sitter-objc cannot parse.

    tree-sitter-objc does not preprocess, so a macro that expands to syntax is
    a syntax error to it, and no published grammar release fixes that. Hence a
    pre-parse rewrite behind :meth:`TreeSitterAnalyzer.parse_source`, the
    route the Swift analyzer takes too (INV-bisok; history: WI-lafom).

    Confirm a rule by parsing a MINIMAL SNIPPET with and without the
    construct, never by reading the source at the first ERROR node's line.
    That line is where error recovery re-parented TO, and reading it as the
    cause misattributes the failure. ``@property (class, ...)``, ``nullable``,
    generics, block properties, ``NS_DESIGNATED_INITIALIZER``,
    ``NS_SWIFT_NAME``, ``FOUNDATION_EXPORT`` and a LONE
    ``NS_ASSUME_NONNULL_BEGIN`` all parse with ZERO ERROR nodes and need no rule.

    Price a rule on ERROR NODES, not on whole files: a file with two ERROR
    nodes in one corner has all its other method bodies back, so a rule can
    remove most of a corpus's ERROR nodes while barely moving the count of
    failing files.

    One rule is deliberately ABSENT: blanking any ``SHOUTY(...)`` before a
    ``;`` makes a few more files parse but SHEDS real ``property_declaration``
    nodes, and a count bought by shrinking the denominator is pure loss.

    What remains unparsed after this is one characterised family, not handled
    here: a BARE, argument-less project macro in a declaration-attribute
    position (``DD_SENDABLE``, ``NS_STRING_ENUM``, ``QuickSpecBegin``). Every
    rule here blanks a macro APPLIED TO ARGUMENTS, whose extent the parens
    delimit exactly; a bare identifier has no such delimiter.
    """
    out = _OBJC_ASSUME_NONNULL.sub(_objc_blank, source)

    def _enum(match: "re.Match[bytes]") -> bytes:
        replacement = b"enum " + match.group(1)
        padding = len(match.group(0)) - len(replacement)
        if padding < 0:  # pragma: no cover - `enum X` is always the shorter form
            return match.group(0)
        # The newlines a multi-line `NS_ENUM(\n  NSInteger, S)` spans are put
        # back, for the reason :func:`_objc_blank` states.
        newlines = match.group(0).count(b"\n")
        if newlines > padding:  # pragma: no cover - the pad is 20+ bytes wide
            return match.group(0)
        return replacement + b" " * (padding - newlines) + b"\n" * newlines

    out = _OBJC_NS_ENUM.sub(_enum, out)
    return _OBJC_AVAILABILITY.sub(_objc_blank, out)


def _objc_count_errors(tree: "tree_sitter.Tree") -> int:
    return sum(1 for n in iter_tree(tree.root_node) if n.type == "ERROR")


#: The Objective-C bodies whose members tree-sitter-objc reads as Objective-C
#: under ``#if`` and as C under ``#ifdef`` / ``#ifndef`` (WI-rivin part 2).
_OBJC_MEMBER_BODIES = frozenset({
    "class_interface", "class_implementation", "implementation_definition",
    "protocol_declaration",
})
#: The nodes of one conditional, which a member body may hold nested.
_OBJC_CONDITIONALS = frozenset({
    "preproc_if", "preproc_ifdef", "preproc_elif", "preproc_elifdef", "preproc_else",
})


def _objc_member_branch_respelling(tree: "tree_sitter.Tree", source: bytes) -> bytes:
    """``source`` with each ``#ifdef X`` / ``#ifndef X`` that opens a
    conditional in an Objective-C body (directly, or nested in another
    conditional there) spelled ``#if    X`` / ``#if     X``: the same bytes
    but the directive keyword, so every span stays where it is. The
    condition is not kept (``#ifndef`` is not negated): the respelled parse
    is read for its members only, and the branches are named from the parse
    of the bytes as written (:func:`_objc_parse`).

    tree-sitter-objc's ``#if`` holds Objective-C members and its ``#ifdef``
    holds C only: ``- (int)run { .. }`` under ``#ifdef FAST`` in an
    ``@implementation`` is an ``expression_statement`` (``-(int)run`` and a
    MISSING ``;``) and a ``compound_statement``, ``@property int p;`` an
    ``@`` expression, and no member is emitted (WI-rivin part 2). A
    conditional at file scope or in a function holds C either way and is
    left as written.
    """
    out = bytearray(source)
    for node in iter_tree(tree.root_node):
        if node.type != "preproc_ifdef" or not node.children:
            continue
        owner = node.parent
        while owner is not None and owner.type in _OBJC_CONDITIONALS:
            owner = owner.parent
        if owner is None or owner.type not in _OBJC_MEMBER_BODIES:
            continue
        keyword = node.children[0]
        out[keyword.start_byte:keyword.end_byte] = b"#if".ljust(
            keyword.end_byte - keyword.start_byte,
        )
    return bytes(out)


def _objc_parse(
    parser: "tree_sitter.Parser", source: bytes,
) -> "tuple[bytes, tree_sitter.Tree, tree_sitter.Tree]":
    """:func:`_objc_parse_source`, and the tree whose directives name the
    branches a declaration hashes (``_objc_branch_slot``).

    The tree to read is, for a file whose Objective-C body holds an ``#ifdef``
    or ``#ifndef`` the grammar reads as C, the parse of
    :func:`_objc_member_branch_respelling`, kept only when it has strictly
    less damage (``c_family_reparse``); the bytes returned are the
    file's own either way (the respelling only changes directive keywords,
    which the analyzer reads from the tree, never from the bytes). The
    branches are still read off the parse of those bytes, so ``#ifdef FAST``
    is hashed as ``#ifdef FAST``, and a member's id is the one it gets when
    the same branch wraps its whole class. Every other file: the parse, and
    the same tree twice.
    """
    source, tree = _objc_macro_parse(parser, source)
    if not tree.root_node.has_error:
        return source, tree, tree
    respelled = _objc_member_branch_respelling(tree, source)
    return source, c_family_reparse(parser, tree, source, respelled), tree


def _objc_parse_source(
    parser: "tree_sitter.Parser", source: bytes,
) -> "tuple[bytes, tree_sitter.Tree]":
    """The bytes to record for a file and the tree to read it from: the
    macro retry (:func:`_objc_macro_parse`), then the member-branch reparse
    (:func:`_objc_parse`). Both are pure functions of the bytes, so Pass 2's
    reparse of the returned bytes gives the same tree."""
    source, tree, _branches = _objc_parse(parser, source)
    return source, tree


def _objc_macro_parse(
    parser: "tree_sitter.Parser", source: bytes,
) -> "tuple[bytes, tree_sitter.Tree]":
    """Parse, and retry once through :func:`_objc_rewrite_unparseable`.

    Guarded twice, which is what makes the hook safe rather than a licence to
    edit source: the rewrite runs ONLY on a file that already fails to parse, and
    its result is kept ONLY when it strictly reduces ERROR nodes. So a file the
    grammar handles is byte-identical through here -- which is what stops a macro
    NAME inside a string, a comment or a ``#define`` from being rewritten in any
    file whose parse those bytes did not already break.

    Both ObjC passes call this (through :func:`_objc_parse`), and both use the
    bytes it returns. They must: Pass 2 re-reads the file and re-parses it, so a
    rewrite applied in Pass 1 alone would desynchronise the two passes' spans.
    """
    tree = parser.parse(source)
    if not tree.root_node.has_error:
        return source, tree
    rewritten = _objc_rewrite_unparseable(source)
    if rewritten == source:
        return source, tree
    retry = parser.parse(rewritten)
    if _objc_count_errors(retry) < _objc_count_errors(tree):
        return rewritten, retry
    return source, tree


def _objc_import_scope() -> ImportScope:
    """The table of one Objective-C file (ADR-0064, batch 5d): EMPTY, of
    namespaces.

    Objective-C has one flat namespace of class and protocol names and none of
    its import forms binds a name: ``#import`` / ``#include`` paste a file's
    text, ``@import M;`` loads a module, ``@class X;`` declares that a class
    exists. The linkers find a written class name among the declarations by
    the declared-name rule (``type_visibility``), every one of which is in
    the global namespace. The table's presence says that this analyzer has
    adopted the shared pass.

    ``library_names_screened`` stays False: the analyzer has no screen of the
    Foundation / UIKit selectors, so the single-holder name linker binds no
    Objective-C send (before the pass, 1 send of the two trees of batch 5d was
    bound by name).
    """
    return ImportScope(library_names_screened=False)


def _is_objcxx(path: Path) -> bool:
    """A ``.mm``, or a header holding ObjC and C++ (``header_owner``)."""
    return path.suffix == ".mm" or (path.suffix == ".h" and is_objcxx_header(path))


def _objcxx_in_container(byte: int, containers: list[tuple[int, int]]) -> bool:
    """Whether ``byte`` sits in an ObjC container (``objcxx_scan``). The
    spans come in file order and do not overlap: a binary search."""
    i = bisect.bisect_right(containers, (byte, math.inf)) - 1
    return i >= 0 and byte < containers[i][1]


@dataclass
class _ObjCxxCallers:
    """An Objective-C++ file's ObjC containers, and its C++ functions and
    methods as the C++ analyzer emits them."""

    containers: list[tuple[int, int]]
    functions: Sequence[CxxFunction]
    _by_start: list[CxxFunction] = field(init=False, repr=False)
    _starts: list[tuple[int, int]] = field(init=False, repr=False)
    _ends: list[tuple[int, int]] = field(init=False, repr=False)
    _reach: list[tuple[int, int]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """The functions by start, with each one's end and the furthest end
        of it and every function before it (``caller_at``'s search)."""
        order = sorted(
            (i for i, f in enumerate(self.functions) if f.span is not None),
            key=lambda i: (_span_start(self.functions[i]), -i),
        )
        self._by_start = [self.functions[i] for i in order]
        self._starts = [_span_start(f) for f in self._by_start]
        self._ends = [_span_end(f) for f in self._by_start]
        self._reach = list(itertools.accumulate(self._ends, max))

    def caller_at(self, node: "tree_sitter.Node") -> CxxFunction | None:
        """The innermost C++ function holding ``node``: of those starting at
        or before it, the latest that has not ended, searched back from the
        last such start while any earlier function reaches past it."""
        at = (node.start_point[0] + 1, node.start_point[1])
        i = bisect.bisect_right(self._starts, at) - 1
        while i >= 0 and self._reach[i] > at:
            if self._ends[i] > at:
                return self._by_start[i]
            i -= 1
        return None


def _span_start(function: CxxFunction) -> tuple[int, int]:
    """``function``'s first line and column."""
    span = function.span
    if span is None:  # pragma: no cover - filtered out by the caller
        return (0, 0)
    return (span.start_line, span.start_col)


def _span_end(function: CxxFunction) -> tuple[int, int]:
    """``function``'s last line and its end column."""
    span = function.span
    if span is None:  # pragma: no cover - filtered out by the caller
        return (0, 0)
    return (span.end_line, span.end_col)


#: A qualifier chain ending right before a call's name: ``nsCocoaUtils::``,
#: a line break around a ``::`` included.
_OBJCXX_QUALIFIER = re.compile(rb"((?:[A-Za-z_]\w*\s*::\s*)+)$")

#: C++ definition files: a definition there wins over a header's declaration.
_OBJCXX_SOURCE_SUFFIXES = (".mm", ".cpp", ".cc", ".cxx")


def _objcxx_index(callers: Iterable[_ObjCxxCallers]) -> dict[str, list[CxxFunction]]:
    """The C++ functions and methods of the run's Objective-C++ files, by
    their name and their qualified name."""
    index: dict[str, list[CxxFunction]] = {}
    for file_callers in callers:
        for sym in file_callers.functions:
            for key in {sym.name, sym.qualified_name or sym.name}:
                index.setdefault(key, []).append(sym)
    return index


def _objcxx_target(candidates: list[CxxFunction]) -> CxxFunction | None:
    """The one definition of a name, else its one declaration; else None."""
    defined = [s for s in candidates if s.path.endswith(_OBJCXX_SOURCE_SUFFIXES)]
    pool = defined or candidates
    return pool[0] if len({s.id for s in pool}) == 1 else None


def _objcxx_cpp_call(
    node: "tree_sitter.Node",
    source: bytes,
    decl_index: Any,
    index: dict[str, list[CxxFunction]],
    rel_path: str,
    run: AnalysisRun,
    declared_class: Any,
) -> Edge | None:
    """The edge of a C++ call in an ObjC method of an Objective-C++ file, when
    its target is given in hand (module docstring); else None."""
    method_node = _enclosing_method_node(node)
    owner = _get_enclosing_class_objc(node, source)
    caller = enclosing_declared_symbol(node, decl_index, _OBJC_CALLER_NODES)
    if method_node is None or owner is None or caller is None or caller.kind != "method":
        return None
    function = node.child_by_field_name("function")
    if function is None:  # pragma: no cover - a call always has its function
        return None
    key: str | None = None
    scope = ""
    if function.type == "field_expression":
        receiver = function.child_by_field_name("argument")
        field_node = function.child_by_field_name("field")
        if receiver is not None and receiver.type == "field_expression":
            # ``self->mIvar->f()``: the ivar of the method's own class.
            base = receiver.child_by_field_name("argument")
            if base is None or node_text(base, source) != "self":
                return None
            receiver = receiver.child_by_field_name("field")
        if receiver is None or field_node is None or receiver.type not in ("identifier", "field_identifier"):
            return None
        cls = declared_class(node_text(receiver, source), owner, node)
        if cls is None:
            return None
        key, scope = f"{cls}::{node_text(field_node, source)}", resolved_by.RECEIVER_TYPE
    elif function.type == "identifier":
        name = node_text(function, source)
        # The chain ends at the name: a bounded look back, not the file.
        head = source[max(function.start_byte - 256, 0):function.start_byte]
        qualifier = _OBJCXX_QUALIFIER.search(head) if head.rstrip().endswith(b"::") else None
        if qualifier is not None:
            chain = re.sub(rb"\s", b"", qualifier.group(1)).decode("ascii")
            key, scope = (chain + name).lstrip(":"), resolved_by.QUALIFIED
        else:
            same_file = [
                s for s in index.get(name, ())
                if s.kind == "function" and s.path == rel_path
                and _objcxx_bare_visible(s, source[:function.start_byte])
            ]
            target = _objcxx_target(same_file)
            if target is None:
                return None
            return Edge.create(
                src=caller.id, dst=target.id, edge_type="calls", line=node.start_point[0] + 1,
                evidence_type="ast_call", origin=PASS_ID, origin_run_id=run.execution_id,
                resolved_by=resolved_by.SAME_FILE,
            )
    if key is None:
        return None
    target = _objcxx_target(index.get(key, []))
    if target is None:
        return None
    return Edge.create(
        src=caller.id, dst=target.id, edge_type="calls", line=node.start_point[0] + 1,
        evidence_type="ast_call", origin=PASS_ID, origin_run_id=run.execution_id,
        resolved_by=scope,
    )


#: A using-directive: ``using namespace ui::detail;``.
_OBJCXX_USING_NAMESPACE = re.compile(rb"\busing\s+namespace\s+((?:\w+\s*::\s*)*\w+)\s*;")


def _objcxx_bare_visible(function: CxxFunction, before: bytes) -> bool:
    """Whether a bare call can mean ``function``: it is global, in anonymous
    namespaces only, or in a namespace a using-directive written in
    ``before`` (the file up to the call) opens. A function of a named
    namespace is not what an unqualified name in an ObjC method means."""
    qualified = function.qualified_name or function.name
    scope = qualified[: -len(function.name)].removesuffix("::")
    if all(part.startswith("(anonymous") for part in scope.split("::") if part):
        return True
    opened = {
        re.sub(rb"\s", b"", m.group(1)).decode("ascii", "replace")
        for m in _OBJCXX_USING_NAMESPACE.finditer(before)
    }
    named = "::".join(part for part in scope.split("::") if not part.startswith("(anonymous"))
    return named in opened


def _objcxx_cpp_callers(
    path: Path, rel_path: str, run: AnalysisRun, foreign: Callable[[], frozenset[str]],
) -> _ObjCxxCallers:
    """The C++ analyzer's functions and methods of ``path``, read by its own
    parse and symbol pass over the file's C++ view, so each id is the one
    it emits; under the run's FileIndex, the record the C++ analyzer's pass
    kept (``objcxx.shared_cxx_functions``), so the run reads the file through
    the C++ front end once. None when the C++ grammar is missing: sends are
    then drawn from the file. ``foreign()``: the run's XPCOM table names the
    tree defines itself (``cpp_xpcom.run_foreign_definitions``), asked only
    of a file that names a table macro, the parse of no other depending on
    it."""
    try:
        source = path.read_bytes()
    except OSError:  # pragma: no cover - read moments ago by pass 1
        return _ObjCxxCallers([], [])
    regions = objcxx_scan(source)
    if not _cpp._analyzer._check_grammar_available():  # pragma: no cover - cpp ships with objc
        return _ObjCxxCallers(regions.containers, [])

    def read() -> tuple[CxxFunction, ...]:
        view, tree = _cpp._analyzer.parse_source(
            _cpp._analyzer._create_parser(), regions.cpp_view,
            foreign() if mentions_table_macro(source) else frozenset(),
        )
        return cxx_functions(_cpp._extract_symbols_from_tree(tree, view, path, rel_path, run).symbols)

    return _ObjCxxCallers(regions.containers, shared_cxx_functions(path, read))


class ObjCAnalyzer(TreeSitterAnalyzer):
    """Objective-C analyzer using tree-sitter-objc.

    Overrides ``analyze()`` because Objective-C uses a custom two-pass
    structure with per-file FileAnalysis and run-wide registries of return,
    property and instance-variable types.
    """

    lang = "objc"
    file_patterns: ClassVar[list[str]] = ["*.m", "*.mm", "*.h"]
    #: ``analyze`` shares both passes' files among forked workers.
    own_loop_in_workers = True
    grammar_module = "tree_sitter_objc"

    def parse_source(
        self, parser: "tree_sitter.Parser", source: bytes,
    ) -> "tuple[bytes, tree_sitter.Tree]":
        """The base-class hook, so the contract holds for any caller that uses it.

        ``analyze()`` is overridden here and its two passes call
        :func:`_objc_parse_source` directly, so this override exists to keep the
        template method and the ObjC passes from being two homes for one fact.
        """
        return _objc_parse_source(parser, source)

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run Objective-C analysis with two-pass symbol/edge extraction."""
        if not self._check_grammar_available():
            warnings.warn(
                f"{self.lang} analysis skipped: grammar not available. "
                f"Install the required tree-sitter grammar package.",
                UserWarning,
                stacklevel=2,
            )
            return AnalysisResult(
                skipped=True,
                skip_reason=f"{self.lang} tree-sitter grammar not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        try:
            parser = self._create_parser()
        except Exception as e:
            return AnalysisResult(
                skipped=True,
                skip_reason=f"Failed to load Objective-C parser: {e}",
                skip_reason_code=PASS_CRASHED,
            )

        run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

        all_files = find_objc_files(repo_root)
        if not all_files:  # pragma: no cover - no ObjC files in test
            return AnalysisResult(run=run)

        # Pass 1: Extract symbols from all files
        all_symbols: list[Symbol] = []
        file_analyses: dict[Path, FileAnalysis] = {}

        merged_parts: dict[Path, list[tuple[Symbol, Symbol]]] = {}
        # Objective-C++: each file's ObjC containers and C++ functions, read
        # once: a function outside the containers is C++'s, a send in one is
        # drawn from it, and a C++ call in an ObjC method can bind one.
        foreign: list[frozenset[str]] = []

        def run_foreign() -> frozenset[str]:
            """The run's XPCOM foreign set, found on first need."""
            if not foreign:
                foreign.append(run_foreign_definitions(
                    repo_root, lambda: _cpp.find_cpp_files(repo_root),
                ))
            return foreign[0]

        # One file's exception records that file as failed and skips it.
        _cxx_callers: dict[Path, _ObjCxxCallers] = {}
        failed: set[Path] = set()
        for objc_file in all_files:
            if not _is_objcxx(objc_file):
                continue
            rel = str(objc_file.relative_to(repo_root))
            with skipping_failed_file(run, rel, "objective-c++ scan"):
                _cxx_callers[objc_file] = _objcxx_cpp_callers(objc_file, rel, run, run_foreign)
            if objc_file not in _cxx_callers:
                failed.add(objc_file)
        def symbols_of(objc_file: Path) -> tuple[FileAnalysis, list[tuple[Symbol, Symbol]]] | None:
            """Pass 1 of one file: its analysis and its merged class parts
            (``None`` when the reading raised)."""
            # Repo-relative path for the file-identity anchor (WI-bokab).
            # ``find_objc_files`` yields absolute paths, so we derive the
            # repo-relative form here (where ``repo_root`` is in scope) and
            # thread it down — folding an absolute path would make stable_ids
            # location-dependent.
            repo_rel_path = str(objc_file.relative_to(repo_root))
            found: tuple[FileAnalysis, list[tuple[Symbol, Symbol]]] | None = None
            # One file that raises (a nesting too deep for a recursive
            # reading, a shape no reader expected) is that file's failure,
            # not the end of every file's ObjC.
            with skipping_failed_file(run, repo_rel_path, "symbols"):
                analysis = _extract_symbols_from_file(
                    objc_file, parser, run, repo_rel_path,
                    objcxx_containers=_cxx_callers[objc_file].containers
                    if objc_file in _cxx_callers else None,
                )
                # One class in one file is one symbol (WI-juzit, decision C3).
                found = (analysis, _objc_merge_class_parts(analysis.symbols))
            return found

        # Each file's Pass 1 reads only the file (and its Objective-C++
        # reading, made above in this process, where the run keeps it for the
        # C++ analyzer), so forked workers may share the files out
        # (``files_in_workers``); they are taken in file order. A file's
        # analysis and its merged parts come back together, one object.
        symbol_files = [f for f in all_files if f not in failed]
        symbol_outcomes = files_in_workers(symbol_files, symbols_of, run)
        for index, objc_file in enumerate(symbol_files):
            found = file_outcome(symbol_outcomes, index, objc_file, symbols_of, run)
            if found is None:
                continue
            analysis, merged_parts[objc_file] = found
            file_analyses[objc_file] = analysis
            all_symbols.extend(analysis.symbols)
        # A file the C++ reading or pass 1 dropped is skipped, not "analysed,
        # nothing found".
        run.files_analyzed = len(file_analyses)
        run.files_skipped = len(all_files) - len(file_analyses)

        # Pass 1.5: Propagate parent_base_classes to methods
        # Class @interface (in .h) declares base_classes; methods in
        # @implementation (in .m) need those as parent_base_classes for
        # framework pattern matching (e.g., UIKit lifecycle hooks).
        class_bases: dict[str, list[str]] = {}
        for sym in all_symbols:
            if sym.kind == "class" and sym.meta and sym.meta.get("base_classes"):
                class_bases[sym.name] = sym.meta["base_classes"]

        for sym in all_symbols:
            if sym.kind == "method" and "." in sym.name:
                class_name = sym.name.rsplit(".", 1)[0]
                bases = class_bases.get(class_name)
                if bases:
                    if sym.meta is None:
                        sym.meta = {}
                    sym.meta["parent_base_classes"] = bases

        # Pass 2: Extract edges
        all_edges: list[Edge] = []

        # WI-higob: a class the repo DECLARES (not merely extends with a
        # category) -- `UIImage (Transform)` does not make UIImage a project
        # class, and its catalogued rows stay reachable through the slot.
        _project_classes = frozenset(
            sym.name for sym in all_symbols
            if sym.kind == "class" and not (sym.meta or {}).get("category")
        )
        # WI-higob: aggregate the per-file return-type maps, first writer
        # wins (the base analyzer's rule); library rows are added to this
        # same dict next.
        _method_return_types: dict[str, str] = {}
        for analysis in file_analyses.values():
            for _key, _ret in analysis.method_return_types.items():
                _method_return_types.setdefault(_key, _ret)
        # WI-lalot: the library rows. Merged AFTER the analysed ones, so an
        # in-repo declaration always wins.
        for _key, _ret in load_library_signatures("objc").items():
            _method_return_types.setdefault(_key, _ret)
        # WI-garar: the property-type map is GLOBAL for the same
        # reason `_method_return_types` is -- the declaration and the call site
        # are routinely in different files. First writer wins. Instance
        # variables likewise (declared in the header's ``@interface``).
        _property_types: dict[str, str] = {}
        _ivar_types: dict[str, str] = {}
        for analysis in file_analyses.values():
            for _key, _ptype in analysis.property_types.items():
                _property_types.setdefault(_key, _ptype)
            for _key, _ptype in analysis.ivar_types.items():
                _ivar_types.setdefault(_key, _ptype)
        _cxx_index = _objcxx_index(_cxx_callers.values())

        def edges_of(item: tuple[Path, FileAnalysis]) -> list[Edge] | None:
            """Pass 2 of one file: its edges (``None`` when they raised)."""
            objc_file, analysis = item
            found: list[Edge] | None = None
            # The same for its edges: its symbols stay, its edges go.
            with skipping_failed_file(run, str(objc_file.relative_to(repo_root)), "edges"):
                edges = _extract_edges_from_file(
                    objc_file, parser, analysis, run,
                    project_classes=_project_classes,
                    method_return_types=_method_return_types,
                    property_types=_property_types,
                    ivar_types=_ivar_types,
                    merged_parts=_objc_merged_part_positions(merged_parts[objc_file]),
                    objcxx_callers=_cxx_callers.get(objc_file),
                    objcxx_index=_cxx_index,
                )
                edges.extend(_objc_merged_part_contains(
                    analysis.symbols, merged_parts[objc_file], run,
                ))
                found = edges
            return found

        # Pass 2 of a file reads the run-wide tables (made before the workers
        # fork) and changes nothing but its own edges, so forked workers may
        # share the files out; the edges are added in file order.
        edge_items = list(file_analyses.items())
        edge_outcomes = files_in_workers(edge_items, edges_of, run)
        for index, item in enumerate(edge_items):
            edges = file_outcome(edge_outcomes, index, item, edges_of, run)
            if edges is not None:
                all_edges.extend(edges)

        return AnalysisResult(
            symbols=all_symbols,
            edges=all_edges,
            run=run,
            import_scopes={str(objc_file): _objc_import_scope() for objc_file in all_files},
        )


_analyzer = ObjCAnalyzer()


def is_objc_tree_sitter_available() -> bool:
    """Check if tree-sitter with Objective-C grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("objc", find_files=find_objc_files)
def analyze_objc(root: Path) -> AnalysisResult:
    """Analyze Objective-C files in a directory."""
    return _analyzer.analyze(root)
