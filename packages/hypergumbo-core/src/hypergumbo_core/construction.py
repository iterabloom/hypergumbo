# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a construction runs: its initializer, and the members the language runs
on the constructed type (INV-rolok, WI-satal, WI-jatob).

THE GRAPH SHAPE. Every analyzer lands a construction's ``instantiates`` edge
on the TYPE node (a Kotlin or Swift construction is a call bound to the type,
:func:`constructed_by_a_call`: by the inherited-calls linker, or by the Swift
analyzer where the call's own file declares the type), one edge per
construction, never on a callable. The initializer a construction selects,
where one is selected, is a separate ``calls`` edge from the same caller at
the same line, marked ``call_construct="constructor"``: drawn by the
inherited-calls linker (C++, Kotlin, Swift across files) or by the analyzer
(Swift in file, C#, Ruby, F#). Every edge leaving a type node
(``contains``, ``extends``, ``decorated_by``) is non-traversable, so a walk
arrives at the type and stops. What the initializer does (open a file, launch
a program, send a request with the constructor's arguments) is unreachable
from the code that constructed the object unless the walk is handed the step
from the type to it. The gap is in the graph shape, not in one consumer's
edge-type set, so every walk that treats ``instantiates`` as reachability
reads its steps from here.

WHY THE GRAPH IS NOT RE-POINTED. Landing the ``instantiates`` edge on the
initializer would take the class hint away from
``linkers/method_call_recovery``, which keys it on ``e.dst in class_ids``, and
name no type at all where the initializer is inherited, and minting an edge
from every type to its initializers would change the seeds
``detect_entrypoints`` finds. So each walk reads pairs from here, in its own
terms, after the graph is built, and no emitted edge changes:

* :func:`initializer_hops` -- ``(class, initializer)`` pairs, for a walk that
  has already arrived at the class (dead code, slice);
* :func:`construction_calls` -- ``(caller, initializer, line)`` triples, for a
  walk that reads calls (taint, io_boundary), because ``Runner(cmd)`` IS a call
  of ``Runner.__init__``;
* :func:`runs_with_type_hops` -- ``(type, member)`` pairs onto the members the
  language runs on values of the type with no call naming them, for the
  dead-code walk alone. Slicing does not read them, in either direction:
  :func:`initializer_hops` is the only pair ``slice.py`` follows.

THE LICENCE IS THE CONJUNCTION. ``contains`` alone confers nothing: making it
traversable would make every method of every class reachable. A pair is minted
only where the type is the dst of a construction edge AND the member, read off
a ``contains`` edge from the type, qualifies:

* for :func:`initializer_hops`, the member is an initializer
  (:func:`symbol_kinds.is_initializer`). java and dart emit their initializers
  as ``constructor`` symbols, which the predicate accepts, and the containment
  linker roots a ``constructor`` at its class (a Dart named constructor
  ``C.named`` too), so java and dart get pairs; neither chooses among its
  constructors, so a construction reaches every one. Kotlin's are named
  ``C.constructor``, which the containment linker roots at ``C``, so Kotlin
  gets them. Swift's are named ``T.init``, which it
  roots at the type of that name: an init in the type's body at that type,
  one in an ``extension`` at the FIRST type of the name, which is another
  type's where several share it (or where a repository type shadows the
  library type the extension extends), so a Swift construction that selects
  no init reaches such an init too. Rust has no initializer (``T::new`` is
  an ordinary associated function), so it gets none;
* for :func:`runs_with_type_hops`, the member carries the symbol meta key
  ``runs_with_type`` with a value of ``RUNS_WITH_TYPE_VALUES`` (``destructor``,
  ``operator``, ``conversion``, ``trait_impl``), which each analyzer writes
  from the grammar. A destructor of a type nothing constructs stays unreached.
  The cost runs the other way: a member that carries the fact on a constructed
  type is reached whether or not any code uses it, so a dead ``operator=`` on
  a constructed class is not listed as dead (a false all-clear).

Which kinds a construction lands on is per language
(``_CONSTRUCTED_TYPES_BY_LANGUAGE``): a ``class`` or a ``struct`` in C++, a
``struct`` or an ``enum`` in Rust, a ``class``, a ``struct`` or an ``enum`` in
Swift, a ``class`` in every other language. The C++
analyzer also emits ``union`` symbols, and a ``union`` is not in the table, so
a construction landing on one reaches neither its constructors nor its
members. A C++ constructor is the member named after its class
(``is_initializer``). When a construction selects exactly one declared
constructor (:func:`chosen_initializer`, the one chooser: none when an
undeclared initializer competes, :func:`undeclared_initializer_competes`;
else the call's screen where its language has one, then its argument count,
then its stated types, over the initializers the inherited-calls linker finds
for the type; ``_CHOSEN_INITIALIZER_LANGUAGES``) the inherited-calls linker
also draws a ``calls`` edge marked ``call_construct="constructor"`` straight
to it at the same caller and line, and that construction reaches it alone;
otherwise it reaches every constructor. The reading is per site and per
edge, not per language (``_constructions``): any call-family edge from the
caller at the site's line to an initializer of the type is the site's
choice, whichever producer drew it (a SCIP backend's ``calls`` to a
constructor, an analyzer that draws the pass's shape, or one that still
draws the initializer as ``instantiates``).
A Kotlin call that selects an ``operator fun invoke`` the class contains
(a companion's or an instance's, which the map does not tell apart) draws no
such edge and so reaches every constructor, though none may run. A Swift
construction's candidates are the inits :func:`initializers_by_name` places
under the type, and its row (:func:`_swift_undeclared_may_run`) names the
inits the source does not declare (memberwise, inherited, a macro's, a
library protocol's); the Swift analyzer asks the same chooser for a
construction it resolves in file. A destructor is no initializer.

Edges and nodes arrive in three shapes across the consumers (behavior-map
dicts, ``Edge`` objects, ``Symbol`` objects), read through one accessor each so
the rule has one home, and the constructed types are found once
(``_constructed_types``) for both kinds of pair.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple, Optional

from .argument_fit import cannot_bind
from .arguments import stated as stated_arguments
from .axis_meta_keys import call_family_edge_types
from .language_attributes import is_language_attribute
from .symbol_kinds import is_initializer

if TYPE_CHECKING:
    from .ir import Symbol

_EDGE_ATTR = {"type": "edge_type", "src": "src", "dst": "dst", "line": "line"}


def _edge(edge: Any, key: str) -> Any:
    """One field of an edge, whether it is a behavior-map dict or an ``Edge``."""
    if isinstance(edge, Mapping):
        return edge.get(key)
    return getattr(edge, _EDGE_ATTR[key], None)


def _node(node: Any, key: str) -> Any:
    """One field of a node, whether it is a behavior-map dict or a ``Symbol``."""
    if isinstance(node, Mapping):
        return node.get(key)
    return getattr(node, key, None)


#: The type kinds a construction can land on, by the constructed type's
#: language. C++ constructs a ``struct`` exactly as it does a ``class``; a
#: ``union`` (a symbol the C++ analyzer emits) is not listed. Rust constructs
#: a ``struct`` with a struct expression and an ``enum`` with a variant; it
#: has no ``class``, and a ``trait`` is never constructed. Swift constructs a
#: ``class``, a ``struct`` and an ``enum`` alike, by a call of its name (an
#: ``actor`` is emitted as a ``class``). Every other language keeps ``class``
#: alone.
_CONSTRUCTED_KINDS: frozenset[str] = frozenset({"class"})
_CONSTRUCTED_TYPES_BY_LANGUAGE: dict[str, frozenset[str]] = {
    "cpp": frozenset({"class", "struct"}),
    "rust": frozenset({"struct", "enum"}),
    "swift": frozenset({"class", "struct", "enum"}),
}

#: The values of the symbol meta key ``runs_with_type`` (``axis_meta_keys``):
#: how the language runs a member on values of its owner type with no call
#: expression naming it. ``destructor``: when a value is destroyed;
#: ``operator``: for an operator expression on a value; ``conversion``: for a
#: conversion of a value; ``trait_impl``: it implements a contract declared
#: outside the tree, which code outside the tree calls on a value. A closed
#: set: another value confers nothing.
RUNS_WITH_TYPE_VALUES: frozenset[str] = frozenset({
    "destructor", "operator", "conversion", "trait_impl",
})

#: Languages in which a construction that selects exactly one declared
#: initializer (:func:`chosen_initializer`) is drawn a ``calls`` edge marked
#: ``call_construct="constructor"`` straight to it (C++ ``C x(1, 2)`` ->
#: ``C::C(int, int)``, at the same caller and line) by the inherited-calls
#: linker, where it binds the construction to its type. Such a construction
#: reaches the chosen constructor alone; one that selects none (no companion
#: edge) reaches every constructor of the class. A language joins only with
#: its row of ``_UNDECLARED_INITIALIZER_ROWS``.
_CHOSEN_INITIALIZER_LANGUAGES: frozenset[str] = frozenset({"cpp", "kotlin", "swift"})

#: Languages that write a construction as a call of the type's name (Kotlin
#: ``Request(url)``, Swift ``Session()``, no ``new``): a call the
#: inherited-calls linker binds to a type of the language it constructs
#: (:func:`constructed_by_a_call`) is an ``instantiates`` edge, as a ``new``
#: is in Java. Scala writes a construction as a call too and is not listed:
#: a call of a type's name runs its companion's ``apply`` (a case class's
#: synthesized one, or one written), not a constructor, and a construction is
#: written ``new Foo``, which is ``instantiates`` already.
_CONSTRUCTED_BY_A_CALL_LANGUAGES: frozenset[str] = frozenset({"kotlin", "swift"})


#: What a call states, as the inherited-calls pass holds it: the stub's own
#: ``meta`` (``argument_count``; ``arguments`` when the analyzer stated them,
#: read through ``arguments.stated``), or ``None``.
_Stated = Optional[Mapping[str, Any]]

class ConstructionWorld(NamedTuple):
    """What the run knows of one language's types and initializers by name,
    for :func:`initializers_by_name` and a row that reads more than the
    constructed type, its initializers and the call:

    * ``types_named``: the types of the language of a last name (``Result``
      for ``Holder.Result``), so a written supertype name may be looked up;
    * ``initializers_named``: every initializer of the language whose
      owner's last name is the name, wherever it is declared (in a type's
      body, in an extension of it);
    * ``chain``: the chain of types a symbol's source writes, outermost
      first, without the module its file's declarations are named under
      (``Holder.Result`` of ``App.Holder.Result``; ``Holder.Result.init`` of
      an init);
    * ``sees``: whether the file at the first path can name what the file at
      the second declares (one module, or the first imports the second's);
      ``None`` where the builder cannot tell, and then
      :func:`initializers_by_name` asks no file what it sees;
    * ``same_module``: whether the two files are of one module, whose own
      declaration of a name shadows an imported one's; ``None`` where the
      builder cannot tell.

    The inherited-calls pass and the Swift analyzer each build one from
    their own tables, the same facts from each."""

    types_named: Callable[[str], Sequence["Symbol"]]
    initializers_named: Callable[[str], Sequence["Symbol"]]
    chain: Callable[["Symbol"], str]
    sees: Optional[Callable[[str, str], bool]] = None
    same_module: Optional[Callable[[str, str], bool]] = None


def world_of(
    symbols: Iterable["Symbol"], import_scopes: Mapping[str, Any], language: str,
    type_kinds: Iterable[str],
) -> ConstructionWorld:
    """The run's :class:`ConstructionWorld` for ``language``, built from its
    symbols and the import tables its analyzer handed over (a file's
    ``ImportScope``: ``own_namespace``, the module its declarations are named
    under, and ``wildcard_modules``, the modules it opens): every type of
    ``type_kinds`` by its last name, every initializer by its owner's last
    name (``Bag`` for ``Bag.init``, ``Inner`` for ``Outer.Inner.init``), and
    a symbol's chain without the module its file's table names. One builder
    for the inherited-calls pass and the type-hierarchy linker, so a
    construction's initializer and a protocol's default implementation are
    placed under their type by one rule."""
    kinds = frozenset(type_kinds)
    types: dict[str, list["Symbol"]] = {}
    inits: dict[str, list["Symbol"]] = {}
    for symbol in symbols:
        if symbol.language != language:
            continue
        if symbol.kind in kinds:
            types.setdefault(_last(symbol.name), []).append(symbol)
        elif is_initializer(symbol.kind, symbol.name, language):
            owner = symbol.name.rsplit(".", 1)[0]
            inits.setdefault(owner.rsplit(".", 1)[-1], []).append(symbol)

    def chain(symbol: "Symbol") -> str:
        # The qualified name without the module the file's declarations are
        # named under (the table's own namespace).
        scope = import_scopes.get(symbol.path)
        module = scope.own_namespace if scope is not None else None
        qualified = symbol.qualified_name or symbol.name
        return qualified[len(module) + 1:] if module and qualified.startswith(
            f"{module}.") else qualified

    def modules(path: str, declared: str) -> Optional[tuple[str, str, frozenset[str]]]:
        # The two files' modules and the first's open imports (the tables'
        # own namespace and wildcard modules). The analyzer gives every file
        # a table, and the pass binds no Swift call of a file without one,
        # so both are there; were one not, the file is of no module and sees
        # nothing.
        scope, other = import_scopes.get(path), import_scopes.get(declared)
        if scope is None or other is None:  # pragma: no cover - every Swift file has a table
            return None
        return (
            scope.own_namespace or "", other.own_namespace or "",
            frozenset(scope.wildcard_modules),
        )

    def same_module(path: str, declared: str) -> bool:
        both = modules(path, declared)
        return both is not None and both[0] == both[1]

    def sees(path: str, declared: str) -> bool:
        # One module, or ``path`` imports ``declared``'s.
        both = modules(path, declared)
        return both is not None and (both[0] == both[1] or both[1] in both[2])

    return ConstructionWorld(
        types_named=lambda name: types.get(name, []),
        initializers_named=lambda name: inits.get(name, []),
        chain=chain,
        sees=sees,
        same_module=same_module,
    )


#: A language's row: whether an initializer the source does not declare
#: could run for a construction of ``constructed``, given the initializers
#: found for it, what the call states and the run (``None`` when the caller
#: has no tables to offer).
_UndeclaredInitializerRow = Callable[
    ["Symbol", Sequence["Symbol"], _Stated, Optional[ConstructionWorld]], bool,
]


def _cpp_copy_or_move_may_run(
    constructed: "Symbol", initializers: Sequence["Symbol"], stated: _Stated,
    world: Optional[ConstructionWorld] = None,
) -> bool:
    """C++'s row. C++ gives nearly every class a copy and a move constructor,
    each of one argument, so a construction passing one argument may be a
    copy (``features(features)`` in a member-initializer list) and its count
    does not say that a declared one-parameter constructor runs; a count the
    call does not state may be one. Measured on binaryen ``src``: of 14
    one-argument constructions read where one declared constructor took the
    count, 3 were copies. The type, its initializers and the run are not
    read."""
    count = (stated or {}).get("argument_count")
    return count is None or count == 1


def _kotlin_none_competes(
    constructed: "Symbol", initializers: Sequence["Symbol"], stated: _Stated,
    world: Optional[ConstructionWorld] = None,
) -> bool:
    """Kotlin's row: none. Every constructor that can run is written, the
    primary in the class header and each secondary in the body, and each is
    a ``constructor`` symbol; a class that writes none has only the one
    Kotlin synthesizes, and then no constructor is among the candidates, so
    there is nothing to choose. (What else a call of the type's name can
    run, an ``operator fun invoke``, is a candidate, not a competitor.)"""
    return False


#: An initializer a library protocol supplies: its argument labels, its
#: parameters as an initializer symbol states them (``arg_labels``,
#: ``parameters``), and whether the protocol REQUIRES it. A required one
#: (``init(from:)``, ``init?(rawValue:)``, a literal initializer) is either
#: synthesized or written, and written it is a declared initializer: a
#: declared one of the same labels whose parameter is of the type the
#: protocol demands (:func:`_required_type`) is it, and nothing competes;
#: one of another type is an overload beside it, and it competes. One a
#: protocol EXTENSION gives (a collection's ``init(_:)``) runs beside the
#: declared ones and always competes.
_SupplyShape = tuple[tuple[Optional[str], ...], tuple[Mapping[str, Any], ...], bool]


def _shape(
    labels: tuple[Optional[str], ...], *, required: bool, variadic_last: bool = False,
) -> _SupplyShape:
    """One supplied initializer: every parameter of unknown type, none defaulted."""
    params = tuple(
        {
            "name": label or f"p{i}", "type": "_", "default": False,
            **({"variadic": True} if variadic_last and i == len(labels) - 1 else {}),
        }
        for i, label in enumerate(labels)
    )
    return labels, params, required


_DECODABLE = (_shape(("from",), required=True),)

#: The one spelling of a parameter type a required shape is compared by:
#: whitespace collapsed, a leading ``any`` and ``Swift.`` dropped
#: (``any Swift.Decoder`` is ``Decoder``).
_ANY_OR_SWIFT = re.compile(r"^(?:any\s+)?(?:Swift\.)?")


def _one_spelling(written: str) -> str:
    return _ANY_OR_SWIFT.sub("", " ".join(written.split()))


#: The requirement's own name for an enum's raw type, which a declared
#: ``init?(rawValue:)`` may write instead of the type.
_RAW_VALUE_NAMES = frozenset({"RawValue", "Self.RawValue"})


def _required_type(
    labels: tuple[Optional[str], ...], raw: Optional[str],
) -> tuple[bool, frozenset[str]]:
    """The parameter type a REQUIRED supplied initializer of ``labels``
    demands: whether the protocol fixes one, and its spellings. ``raw``:
    the type is an enum whose clause's FIRST name is a library type that is
    no protocol the row knows (``_swift_library_name``), its raw type.

    ============================  ==========================================
    shape                         the type its one parameter must be
    ============================  ==========================================
    ``init(from:)`` (Decodable)   ``Decoder`` (``any Decoder``, ``Swift.Decoder``)
    ``init?(rawValue:)``, an      the enum's raw type, ``raw`` (``Swift.``
    enum with a raw type          aside), or ``RawValue`` / ``Self.RawValue``
    ``init?(rawValue:)``, other   not fixed: ``RawValue`` is the type the
    (a struct; an enum whose      declared init takes
    first name is a protocol,
    known or of the repository)
    a literal's, ``init()``,      not fixed (the associated type is the
    ``CodingKey``'s               declared init's), or no parameter
    ============================  ==========================================

    What remains: a library protocol the tables do not list, written first
    in an enum's clause, is read as its raw type, and a declared
    ``init?(rawValue:)`` of the conformance's type is then not the required
    one (a lost edge, never a wrong one); a raw type the clause writes as a
    repository ``typealias`` is read by its alias name and matches no
    declared init (lost the same way)."""
    if labels == ("from",):
        return True, frozenset({"Decoder"})
    if labels == ("rawValue",) and raw is not None:
        return True, frozenset({_one_spelling(raw)}) | _RAW_VALUE_NAMES
    return False, frozenset()


def _is_the_required(
    init: "Symbol", labels: tuple[Optional[str], ...], demanded: tuple[bool, frozenset[str]],
) -> bool:
    """Whether the declared ``init`` IS the required supplied initializer of
    ``labels``: the same labels, and where the protocol fixes the parameter's
    type (``demanded``, :func:`_required_type`), that type written; a type
    not written or not readable is not it."""
    from .overload_arity import PARAMETERS_KEY

    meta = init.meta or {}
    if tuple(meta.get("arg_labels") or ()) != labels:
        return False
    fixed, wanted = demanded
    if not fixed:
        return True
    parameters: list[Any] = list(meta.get(PARAMETERS_KEY) or [])
    only = parameters[0] if len(parameters) == 1 else None
    written = only.get("type") if isinstance(only, Mapping) else None
    return isinstance(written, str) and _one_spelling(written) in wanted
_RAW_VALUE = (_shape(("rawValue",), required=True),)
_COLLECTION_DEFAULTS = (
    _shape((), required=True), _shape((None,), required=False),
    _shape(("repeating", "count"), required=False),
)
_SET_DEFAULTS = (
    _shape((), required=True), _shape((None,), required=False),
    _shape(("arrayLiteral",), required=False, variadic_last=True),
)

#: Library protocols whose conformance supplies initializers a type need not
#: declare, with each one's shape.
_SWIFT_SUPPLIED_INITIALIZERS: dict[str, tuple[_SupplyShape, ...]] = {
    "Decodable": _DECODABLE,
    "Codable": _DECODABLE,
    "RawRepresentable": _RAW_VALUE,
    # An enum conforming to ``CodingKey`` gets both synthesized.
    "CodingKey": (_shape(("stringValue",), required=True), _shape(("intValue",), required=True)),
    "RangeReplaceableCollection": _COLLECTION_DEFAULTS,
    "SetAlgebra": _SET_DEFAULTS,
    # OptionSet gives ``init()`` itself (where its raw value is an integer).
    "OptionSet": (_shape((), required=False),) + _SET_DEFAULTS[1:] + _RAW_VALUE,
    **{
        f"ExpressibleBy{kind}Literal": (_shape((label,), required=True),)
        for kind, label in (
            ("Array", "arrayLiteral"), ("Dictionary", "dictionaryLiteral"),
            ("String", "stringLiteral"), ("Integer", "integerLiteral"),
            ("Float", "floatLiteral"), ("Boolean", "booleanLiteral"),
            ("Nil", "nilLiteral"), ("UnicodeScalar", "unicodeScalarLiteral"),
            ("ExtendedGraphemeCluster", "extendedGraphemeClusterLiteral"),
            ("StringInterpolation", "stringInterpolation"),
        )
    },
}

#: Library protocols whose extensions give a conforming type more
#: initializers than are listed by label here (the integer and
#: floating-point families: ``init(_:)``, ``init(exactly:)``,
#: ``init(clamping:)``, ``init(truncatingIfNeeded:)`` and their generic
#: forms): any call may run one of them.
_SWIFT_INITIALIZER_FAMILIES: frozenset[str] = frozenset({
    "BinaryInteger", "FixedWidthInteger", "SignedInteger", "UnsignedInteger",
    "SignedNumeric", "Numeric", "BinaryFloatingPoint", "FloatingPoint",
})

#: Library protocols known to give a conforming type no initializer, so a
#: class whose clause names one first has no library superclass by it. A
#: library name in none of the three tables, first in a class's clause, may
#: be its superclass (``NSObject``, ``UIViewController``), whose initializers
#: the class may inherit.
_SWIFT_PROTOCOLS_SUPPLYING_NONE: frozenset[str] = frozenset({
    "Sendable", "Equatable", "Hashable", "Comparable", "Identifiable",
    "Error", "LocalizedError", "CustomNSError", "CustomStringConvertible",
    "CustomDebugStringConvertible", "CustomReflectable", "CaseIterable",
    "Encodable", "Sequence", "Collection", "BidirectionalCollection",
    "RandomAccessCollection", "MutableCollection", "IteratorProtocol",
    "AsyncSequence", "AsyncIteratorProtocol", "Actor", "AnyObject",
    "ObservableObject", "Strideable", "AdditiveArithmetic",
    "TextOutputStream", "TextOutputStreamable", "LosslessStringConvertible",
    "NSObjectProtocol",
})

#: Every library protocol a Swift row can name; a library name outside it is
#: not known to be a protocol.
_SWIFT_KNOWN_PROTOCOLS: frozenset[str] = (
    _SWIFT_PROTOCOLS_SUPPLYING_NONE | frozenset(_SWIFT_SUPPLIED_INITIALIZERS)
    | _SWIFT_INITIALIZER_FAMILIES
)

#: How deep a row follows a type's repository protocols to what they refine.
_SWIFT_SUPERTYPE_DEPTH = 8


def _inside(member: "Symbol", owner: "Symbol") -> bool:
    """Whether ``member`` is written inside ``owner``'s body: the same file,
    and its span within the owner's."""
    inner, outer = member.span, owner.span
    return (
        member.path == owner.path and inner is not None and outer is not None
        and (outer.start_line, outer.start_col) <= (inner.start_line, inner.start_col)
        and (inner.end_line, inner.end_col) <= (outer.end_line, outer.end_col)
    )


def _start(symbol: "Symbol") -> tuple[int, int]:
    """Where ``symbol``'s span starts (``(0, 0)`` with no span): the later of
    two nested declarations is the inner one."""
    span = symbol.span
    return (span.start_line, span.start_col) if span is not None else (0, 0)


def _last(name: str) -> str:
    """The last segment of a dotted type name (``Decodable`` of ``Swift.Decodable``)."""
    return name.rsplit(".", 1)[-1]


def _swift_supertypes(
    constructed: "Symbol", world: Optional[ConstructionWorld],
) -> tuple[list[str], list["Symbol"], list["Symbol"]]:
    """Every supertype name of ``constructed``: its ``base_classes``, then
    the supertypes of each repository protocol and each repository CLASS
    among them (what a protocol refines, a superclass's own superclass and
    conformances), breadth first and bounded; the repository protocols met
    on the way; and the repository classes (the superclass chain, a name
    several classes of the run share counting each)."""
    names: list[str] = []
    protocols: list["Symbol"] = []
    classes: list["Symbol"] = []
    queue = [(name, 0) for name in (constructed.meta or {}).get("base_classes") or []]
    while queue:
        name, depth = queue.pop(0)
        if name in names:
            continue
        names.append(name)
        if world is None or depth >= _SWIFT_SUPERTYPE_DEPTH:
            continue
        for found in world.types_named(_last(name)):
            met = protocols if found.kind == "protocol" else classes if found.kind == "class" else None
            if met is None or found in met or found is constructed:
                continue
            met.append(found)
            queue += [
                (base, depth + 1) for base in (found.meta or {}).get("base_classes") or []
            ]
    return names, protocols, classes


def _swift_library_name(name: str, world: Optional[ConstructionWorld]) -> bool:
    """Whether a supertype name a Swift clause writes may be a library CLASS:
    neither a type of the run nor a known library protocol
    (``_SWIFT_KNOWN_PROTOCOLS``; ``NSObject``, ``UIViewController``)."""
    return _last(name) not in _SWIFT_KNOWN_PROTOCOLS and not (
        world is not None and bool(world.types_named(_last(name)))
    )


def attribute_may_add_initializers(declared: "Symbol") -> bool:
    """Whether the Swift type ``declared`` carries an attribute that is not
    the language's own (``language_attributes.is_language_attribute``, the
    table ``dead-code-maybe --exclude-annotated`` reads too): it may be a
    macro whose expansion adds initializers (``@DependencyClient``,
    ``@MemberwiseInit``, ``@Reducer``), and what it adds is not known. The
    first rule of Swift's competitor row (:func:`_swift_undeclared_may_run`),
    asked also by the ``super.init`` walk (the inherited-calls pass's
    ``_designated_initializers``), so the two read one rule."""
    decorators = (declared.meta or {}).get("decorators") or []
    return any(
        not isinstance(d, Mapping) or not is_language_attribute("swift", str(d.get("name")))
        for d in decorators
    )


def _swift_undeclared_may_run(
    constructed: "Symbol", initializers: Sequence["Symbol"], stated: _Stated,
    world: Optional[ConstructionWorld] = None,
) -> bool:
    """Swift's row: whether an initializer the source does not declare may
    run for a call of the type's name. Each rule is Swift's own:

    * An attribute on the type that is not the language's own may be a
      macro whose expansion adds initializers
      (:func:`attribute_may_add_initializers`): what it adds is not known,
      so it competes.
    * A ``struct`` whose BODY declares no init has the memberwise
      initializer (and ``init()`` when every stored property has a value);
      an init declared in an extension does not take it away. The
      memberwise initializer labels every parameter with its property's
      name, so it competes only for a call whose every argument is labelled
      or is the trailing closure (a call of no argument included; one whose
      arguments are not stated, too): ``S(x)`` cannot be it.
    * A ``class`` whose body declares no designated init (none, or only
      ``convenience`` ones) inherits its superclass's designated inits, or
      has ``init()``. One whose clause names first a library type that is no
      known protocol (``NSObject``) may inherit that superclass's
      convenience inits, which the run does not see; so may one any of whose
      repository ancestor classes does (``Leaf: Mid``, ``Mid: LibBase``).
    * A conformance, written on the type or on any extension of it
      (``base_classes``), directly or through a repository protocol that
      refines it, to a library protocol that supplies initializers
      (``_SWIFT_SUPPLIED_INITIALIZERS``: ``init(from:)`` of ``Decodable``,
      ``init(_:)`` of a ``RangeReplaceableCollection``, ...), whose labels
      the call's arguments can bind (``argument_fit.cannot_bind``; any, when
      the call states none). A required one is answered by a declared init
      of the same labels whose parameter is of the type the protocol demands
      (:func:`_required_type`: ``Decoder`` for ``init(from:)``, an enum's
      raw type for ``init?(rawValue:)``); a declared one of another type, or
      of a type not written, is an overload, and the synthesized one still
      competes. An integer or floating-point protocol supplies
      too many to list: any call competes.
    * An ``enum`` whose clause names anything that is neither a repository
      protocol nor a known library protocol may have a raw type, and with it
      ``init?(rawValue:)``.
    * An initializer an extension of a repository protocol among the type's
      supertypes declares, whose labels the call can bind.
    * An initializer a repository ANCESTOR class declares (its body, its
      extensions; its conformances are among the supertypes above), whose
      labels the call can bind: a subclass inherits its superclass's
      designated inits when it declares none, and its convenience inits
      when it overrides every designated one, and which of the two holds is
      not proved here. Where an ancestor's inits cannot be told apart
      (:func:`initializers_by_name` answers ``None``), it competes.

    Failable, ``convenience`` and ``required`` inits are declared ones,
    candidates like any other. ``world`` ``None``: no repository type is
    seen, so every supertype the clause names is a library one."""
    # Imported here, as the count rule is (``initializers_left``): the
    # schema generator imports this module with no site-packages on the path.
    from .overload_arity import PARAMETERS_KEY

    if attribute_may_add_initializers(constructed):
        return True
    own = [i for i in initializers if _inside(i, constructed)]
    arguments = stated_arguments(stated)
    if constructed.kind == "struct" and not own and (
        arguments is None
        or all(a.get("label") or a.get("trailing") is True for a in arguments)
    ):
        return True
    bases = list((constructed.meta or {}).get("base_classes") or [])

    def unknown(name: str) -> bool:
        return _swift_library_name(name, world)

    if constructed.kind == "class" and (
        all("convenience" in (i.modifiers or []) for i in own)
        or (bases and unknown(bases[0]))
    ):
        return True
    names, protocols, ancestors = _swift_supertypes(constructed, world)
    if any(_last(name) in _SWIFT_INITIALIZER_FAMILIES for name in names):
        return True
    # A repository ancestor whose clause names first a library type that is
    # no known protocol: the constructed class may inherit that class's
    # convenience inits through it, as through its own first base.
    if any(
        (first := ((ancestor.meta or {}).get("base_classes") or [None])[0]) is not None
        and unknown(first)
        for ancestor in ancestors
    ):
        return True
    shapes = [shape for name in names for shape in _SWIFT_SUPPLIED_INITIALIZERS.get(_last(name), ())]
    # A raw type is written first in an enum's clause: a first name that is
    # a protocol the row knows or a repository type is none.
    raw = bases[0] if constructed.kind == "enum" and bases and unknown(bases[0]) else None
    if constructed.kind == "enum" and any(unknown(base) for base in bases):
        shapes += _RAW_VALUE

    def shapes_of(inits: Iterable["Symbol"]) -> list[_SupplyShape]:
        return [
            (tuple((i.meta or {}).get("arg_labels") or ()),
             tuple((i.meta or {}).get(PARAMETERS_KEY) or ()), False)
            for i in inits
        ]

    for protocol in protocols:
        if world is not None:
            shapes += shapes_of(
                i for i in world.initializers_named(protocol.name) if not _inside(i, protocol)
            )
    for ancestor in ancestors:
        inherited = initializers_by_name(ancestor, world) if world is not None else None
        if inherited is None:
            return True
        shapes += shapes_of(inherited)
    return any(
        not (required and any(
            _is_the_required(i, labels, _required_type(labels, raw))
            for i in initializers
        ))
        and (arguments is None or not cannot_bind(arguments, list(labels), list(params)))
        for labels, params, required in shapes
    )


#: The row of each language that draws the chosen-initializer edge
#: (:func:`undeclared_initializer_competes`).
_UNDECLARED_INITIALIZER_ROWS: dict[str, _UndeclaredInitializerRow] = {
    "cpp": _cpp_copy_or_move_may_run,
    "kotlin": _kotlin_none_competes,
    "swift": _swift_undeclared_may_run,
}


def chooses_initializer(language: str) -> bool:
    """Whether a construction in ``language`` is drawn a ``calls`` edge, marked
    ``call_construct="constructor"``, straight to the one initializer it selects
    (``_CHOSEN_INITIALIZER_LANGUAGES``). The linker that draws the edge and the
    walks that read it ask here, so the set has one home."""
    return language in _CHOSEN_INITIALIZER_LANGUAGES


def rules_out_by_stated_types(language: str) -> bool:
    """Whether a construction in ``language`` drops an initializer its stated
    argument types definitely contradict (an ``argument_fit`` ``MISMATCH``,
    never an unknown), also when it is the only one the count leaves.

    Keyed on the languages that write a construction as a call
    (``_CONSTRUCTED_BY_A_CALL_LANGUAGES``): there a call of the type's name
    may run something that is no constructor (a companion's ``invoke``, an
    extension ``invoke`` on the companion declared anywhere), so a
    constructor the arguments cannot take is not what ran. C++ is not: a
    declaration or ``new`` always runs a constructor, and its implicit
    conversions (a converting constructor, a user conversion operator) are
    not modelled, so a mismatch there may be a conversion. (The C++ analyzer
    states no argument types for a construction, so on C++ the key decides
    nothing yet; it is the rule for when it does.)"""
    return language in _CONSTRUCTED_BY_A_CALL_LANGUAGES


def undeclared_initializer_competes(
    constructed: "Symbol", initializers: Sequence["Symbol"], stated: _Stated,
    world: Optional[ConstructionWorld] = None,
) -> bool:
    """Whether an initializer the source does NOT declare could run for a
    construction of the type ``constructed``, whose declared initializers
    are ``initializers``, by a call stating ``stated``. Then no declared
    initializer is known to be the one that runs, and none is chosen,
    whatever the declared ones say.

    The constructed type's language picks the row
    (``_UNDECLARED_INITIALIZER_ROWS``), a function of the type, its
    initializers, the call's facts and the run's tables (``world``; C++:
    :func:`_cpp_copy_or_move_may_run`, Swift: :func:`_swift_undeclared_may_run`).
    A language with no row knows of no undeclared initializer, and none
    competes."""
    row = _UNDECLARED_INITIALIZER_ROWS.get(constructed.language or "")
    return row is not None and row(constructed, initializers, stated, world)


def initializers_by_name(
    constructed: "Symbol", world: ConstructionWorld, caller_path: Optional[str] = None,
) -> Optional[list["Symbol"]]:
    """The initializers of ``constructed`` in a language whose initializers
    are named after their type and may be declared in an ``extension`` in
    any file (Swift's ``T.init``), read from ``world``; ``None`` when they
    cannot be told, and then no initializer is chosen.

    An initializer written inside the body of a type of the name belongs to
    the innermost such type around it. One inside none is an extension's:
    an extension is written at file scope and names its type by the whole
    chain (``extension Holder.Result``), so its initializer belongs to the
    type whose chain is its owner's (``world.chain``). An extension whose
    chain no type of the run has extends a type the run does not declare (a
    library type a repository type of the same last name shadows: Swift's
    ``Result`` beside ``PathMonitor.Result``), and its initializers are no
    candidate. Two types of one chain (one declared twice under ``#if``, or
    in two modules: swift-nio's ``NIOFS`` and ``_NIOFileSystem``, two apps of
    one repository) are told apart by the CALL: where an extension declares
    an init for that chain, the holder is the type the chain names in the
    call's file (``caller_path``; :func:`_named_in`: a type of the file's own
    module shadows an imported one, else the one type of a module it
    imports), and its extension inits are those, in files the call sees,
    whose extension names it the same way from its own file. An extension
    whose own file leaves the name undecided, and which sees the holder,
    may extend it: its initializer is an unseen competitor, and none is
    chosen (an unresolved call beats a guess among the rest). Undecided in
    the call's file (two of its own module, as in a tree with no manifest;
    two imported and none its own), or no call, ``sees`` or ``same_module``
    to ask: ``None``.

    The containment linker's ``contains`` edges are not read: it roots an
    extension's member at the FIRST type of the owner's last name, which is
    another type's where several hold it."""
    holders = list(world.types_named(_last(constructed.name)))
    own: list["Symbol"] = []
    extension: list["Symbol"] = []
    for init in world.initializers_named(_last(constructed.name)):
        around = [h for h in holders if _inside(init, h)]
        if around:
            if max(around, key=_start) is constructed:
                own.append(init)
        elif world.chain(init).rsplit(".", 1)[0] == world.chain(constructed):
            extension.append(init)
    namesakes = [h for h in holders if world.chain(h) == world.chain(constructed)]
    if extension and len(namesakes) != 1:
        sees = world.sees
        if sees is None or caller_path is None or _named_in(
            caller_path, namesakes, world,
        ) is not constructed:
            return None
        decided: list["Symbol"] = []
        for init in extension:
            if not sees(caller_path, init.path):
                continue
            extended = _named_in(init.path, namesakes, world)
            if extended is constructed:
                decided.append(init)
            elif extended is None and sees(init.path, constructed.path):
                # It may extend the type constructed: an unseen competitor.
                return None
        extension = decided
    return own + extension


def _named_in(
    path: str, namesakes: Sequence["Symbol"], world: ConstructionWorld,
) -> Optional["Symbol"]:
    """The one of ``namesakes`` (types of one chain) that the chain names
    in the file at ``path``, or ``None`` when it is undecided there: Swift
    looks in the file's own module first, so a type of its own module
    shadows an imported one; only where the module declares none does it
    take the one type of a module the file imports. Two of its own module,
    or none and two imported, decide nothing; so does a world that cannot
    tell modules (no ``same_module`` or ``sees``)."""
    for near in (world.same_module, world.sees):
        if near is None:
            return None
        seen = [h for h in namesakes if near(path, h.path)]
        if seen:
            return seen[0] if len(seen) == 1 else None
    return None


def chosen_initializer(
    constructed: "Symbol",
    initializers: Sequence["Symbol"],
    stated: _Stated,
    *,
    screen: Optional[Callable[[list["Symbol"]], list["Symbol"]]] = None,
    prefer: Optional[Callable[[list["Symbol"], Optional[int]], list["Symbol"]]] = None,
    after: Optional[Callable[[list["Symbol"]], list["Symbol"]]] = None,
    world: Optional[ConstructionWorld] = None,
) -> Optional["Symbol"]:
    """The ONE declared initializer of the type ``constructed`` that a
    construction stating ``stated`` selects, or ``None``: the one
    :func:`initializers_left` leaves, when it leaves one."""
    left = initializers_left(
        constructed, initializers, stated, screen=screen, prefer=prefer, after=after, world=world,
    )
    return left[0] if len(left) == 1 else None


def initializers_left(
    constructed: "Symbol",
    initializers: Sequence["Symbol"],
    stated: _Stated,
    *,
    screen: Optional[Callable[[list["Symbol"]], list["Symbol"]]] = None,
    prefer: Optional[Callable[[list["Symbol"], Optional[int]], list["Symbol"]]] = None,
    after: Optional[Callable[[list["Symbol"]], list["Symbol"]]] = None,
    world: Optional[ConstructionWorld] = None,
) -> list["Symbol"]:
    """The declared initializers of the type ``constructed`` a construction
    stating ``stated`` may run: one is the choice (:func:`chosen_initializer`),
    several a tie, none no choice.

    ``initializers`` are the type's own, as the caller finds them (the
    inherited-calls pass: the ones the method index puts under it by its own
    name and the ones declared under its qualified name; in Kotlin the ones
    written in the type's body; in Swift :func:`initializers_by_name`). In
    order:

    1. none when an undeclared initializer competes
       (:func:`undeclared_initializer_competes`, which may ask ``world``);
    2. ``screen``: what the call can run at all, in a language whose table
       reads a call's labels or a member's modifiers (the inherited-calls
       pass's ``overload_arity.screened``: labels, static or instance,
       access). It runs BEFORE the count, so a lone initializer taking the
       count with the wrong labels is not chosen;
    3. the count (``stated["argument_count"]``): ``prefer`` where the
       language ranks the ones that take it and the facts show the preferred
       one can (``best_by_arity_shown``), else every one that can take it
       (``overload_arity.narrow_by_arity``; one of unknown arity can take any
       count), with no preference;
    4. ``after``, over the ones still several: the stated types
       (``overload_arity.best_by_arguments``).

    Exactly one left is the choice; none or several choose nothing (a tie
    stays a tie), and the construction then reaches every initializer of its
    type (:func:`initializer_hops`)."""
    if undeclared_initializer_competes(constructed, initializers, stated, world):
        return []
    return initializers_taking(initializers, stated, screen=screen, prefer=prefer, after=after)


def initializers_taking(
    initializers: Sequence["Symbol"],
    stated: _Stated,
    *,
    screen: Optional[Callable[[list["Symbol"]], list["Symbol"]]] = None,
    prefer: Optional[Callable[[list["Symbol"], Optional[int]], list["Symbol"]]] = None,
    after: Optional[Callable[[list["Symbol"]], list["Symbol"]]] = None,
) -> list["Symbol"]:
    """Of ``initializers``, the ones a call stating ``stated`` takes, by
    steps 2 to 4 of :func:`initializers_left` (the screen, the count, the
    stated types), with no competitor row: one is the choice, several a tie.

    The caller weighs the initializers the source does not declare first,
    or knows there are none: a Swift ``super.init(..)``, whose candidates
    are the designated initializers the superclass's body declares or
    inherits, the walk having stopped with none at a class the run cannot
    see or whose attribute may add initializers
    (:func:`attribute_may_add_initializers`; the inherited-calls pass,
    ``delegation_edges``)."""
    # Imported here, not at the top: ``slice`` imports this module, the schema
    # generator imports ``slice`` with no site-packages on the path, and
    # ``overload_arity`` reaches ``yaml`` through the analyzers' base module.
    from .overload_arity import narrow_by_arity

    count = (stated or {}).get("argument_count")
    candidates = list(initializers)
    if screen is not None:
        candidates = screen(candidates)
    candidates = (
        prefer(candidates, count) if prefer is not None
        else narrow_by_arity(candidates, count)
    )
    if len(candidates) > 1 and after is not None:
        candidates = after(candidates)
    return candidates


def _is_constructed_type(node: Any) -> bool:
    """Whether ``node`` is a type a construction edge can land on."""
    kinds = _CONSTRUCTED_TYPES_BY_LANGUAGE.get(
        _node(node, "language") or "", _CONSTRUCTED_KINDS,
    )
    return _node(node, "kind") in kinds


def constructed_by_a_call(constructed: Any, caller_language: str) -> bool:
    """Whether a call written in ``caller_language`` that names the type
    ``constructed`` constructs it: the language writes a construction as a
    call (``_CONSTRUCTED_BY_A_CALL_LANGUAGES``), the type is of that
    language, and it is a kind a construction lands on
    (``_CONSTRUCTED_TYPES_BY_LANGUAGE``; a Kotlin ``interface`` called with a
    lambda is a SAM conversion, no construction)."""
    return (
        caller_language in _CONSTRUCTED_BY_A_CALL_LANGUAGES
        and _node(constructed, "language") == caller_language
        and _is_constructed_type(constructed)
    )


def _edge_lines(edge: Any) -> list[Optional[int]]:
    """Every call site an edge stands for: its ``meta["call_lines"]`` when a
    collapse of several sites recorded them, else its one ``line``."""
    meta = edge.get("meta") if isinstance(edge, Mapping) else getattr(edge, "meta", None)
    lines = (meta or {}).get("call_lines")
    return list(lines) if lines else [_edge(edge, "line")]


def _constructed_types(by_id: Mapping[Any, Any], edges: list[Any]) -> set[str]:
    """The ids of the types some ``instantiates`` edge lands on."""
    constructed: set[str] = set()
    for edge in edges:
        if _edge(edge, "type") != "instantiates":
            continue
        target = by_id.get(_edge(edge, "dst") or "")
        # An unresolved/external dst has no node behind it. An
        # ``instantiates`` edge to a callable (against the registry's rule
        # that the dst is a type; no analyzer draws one) names no constructed
        # type; a walk enters the callable through the edge itself.
        if target is not None and _is_constructed_type(target):
            constructed.add(_node(target, "id"))
    return constructed


def _members_of_constructed_types(
    nodes: Iterable[Any], edges: list[Any], accept: Callable[[Any], bool],
) -> dict[str, list[str]]:
    """``type id -> [member ids]``: for every type some edge constructs, the
    members it ``contains`` that ``accept`` takes."""
    by_id = {_node(n, "id"): n for n in nodes}
    constructed = _constructed_types(by_id, edges)
    if not constructed:
        return {}
    members: dict[str, list[str]] = {}
    for edge in edges:
        if _edge(edge, "type") != "contains":
            continue
        owner = _edge(edge, "src") or ""
        if owner not in constructed:
            continue
        member = by_id.get(_edge(edge, "dst") or "")
        if member is not None and accept(member):
            members.setdefault(owner, []).append(_node(member, "id"))
    return members


def _is_initializer_node(node: Any) -> bool:
    """:func:`symbol_kinds.is_initializer` on a node of any shape."""
    return is_initializer(
        _node(node, "kind") or "", _node(node, "name") or "",
        _node(node, "language") or "",
    )


def _runs_with_type(node: Any) -> bool:
    """Whether the node's ``runs_with_type`` fact is a value of
    ``RUNS_WITH_TYPE_VALUES``. An absent key, or any other value, is not."""
    value = (_node(node, "meta") or {}).get("runs_with_type")
    return isinstance(value, str) and value in RUNS_WITH_TYPE_VALUES


def _initializers_of_constructed_classes(
    nodes: Iterable[Any], edges: list[Any],
) -> dict[str, list[str]]:
    """``class id -> [initializer ids]`` for every class some edge constructs."""
    return _members_of_constructed_types(nodes, edges, _is_initializer_node)


def _constructions(
    nodes: Iterable[Any], edges: list[Any],
) -> list[tuple[str, str, Optional[int], list[str]]]:
    """``(caller, class, line, initializers it reaches)`` per construction
    site: per line of an ``instantiates`` edge to a constructed type (each
    of its ``call_lines`` when a fold of several sites recorded them).

    A site reaches the initializer it chose alone, and every initializer of
    its class when it chose none. Its choice is a call-family edge from the
    same caller, at the same line (any of that edge's ``call_lines``), to an
    initializer of the constructed type: the ``calls`` edge marked
    ``call_construct="constructor"`` the inherited-calls pass draws where
    :func:`chosen_initializer` selects one (or an analyzer of the same
    shape), a backend's ``calls`` to the constructor it resolved, or an
    ``instantiates`` edge to the initializer in a map an older version
    wrote. The rule reads the edge, not the language: whichever
    producer drew the choice, the site reaches what it ran.
    """
    nodes = list(nodes)
    inits = _initializers_of_constructed_classes(nodes, edges)
    if not inits:
        return []
    family = call_family_edge_types()
    direct: dict[tuple[str, Optional[int]], set[str]] = {}
    for edge in edges:
        if _edge(edge, "type") in family:
            for line in _edge_lines(edge):
                direct.setdefault(
                    (_edge(edge, "src") or "", line), set(),
                ).add(_edge(edge, "dst") or "")
    out: list[tuple[str, str, Optional[int], list[str]]] = []
    for edge in edges:
        if _edge(edge, "type") != "instantiates":
            continue
        owner = _edge(edge, "dst") or ""
        members = inits.get(owner)
        if not members:
            continue
        src = _edge(edge, "src") or ""
        for line in _edge_lines(edge):
            chosen = [m for m in members if m in direct.get((src, line), ())]
            out.append((src, owner, line, chosen or members))
    return out


def initializer_hops(nodes: Iterable[Any], edges: list[Any]) -> list[tuple[str, str]]:
    """``(class, initializer)`` for every constructed class, sorted for a stable A/B."""
    return sorted({
        (owner, init)
        for _src, owner, _line, members in _constructions(nodes, edges)
        for init in members
    })


def construction_calls(
    nodes: Iterable[Any], edges: list[Any],
) -> list[tuple[str, str, Optional[int]]]:
    """``(constructing caller, initializer, line)`` for every construction of a
    class whose initializer the graph holds. Sorted for a stable A/B."""
    calls = {
        (src, init, line)
        for src, _owner, line, members in _constructions(nodes, edges)
        for init in members
    }
    return sorted(calls, key=lambda c: (c[0], c[1], c[2] or 0))


def runs_with_type_hops(nodes: Iterable[Any], edges: list[Any]) -> list[tuple[str, str]]:
    """``(type, member)`` for every constructed type and every member it
    ``contains`` that carries a ``runs_with_type`` value of
    ``RUNS_WITH_TYPE_VALUES``: a member the language runs on values of the type
    with no call naming it. Sorted for a stable A/B."""
    return sorted(
        (owner, member)
        for owner, members in _members_of_constructed_types(
            nodes, edges, _runs_with_type,
        ).items()
        for member in members
    )
