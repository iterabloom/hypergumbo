# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a construction runs: its initializer, and the members the language runs
on the constructed type (INV-rolok, WI-satal, WI-jatob).

THE GRAPH SHAPE. ruby resolves ``Klass.new`` to ``Klass#initialize``, and
csharp lands a construction on a ``constructor`` symbol, so a walk over their
``instantiates`` edges enters the initializer. py / js_ts / java / dart / cpp /
rust / kotlin land the edge on the TYPE node (Kotlin's construction is a call
the inherited-calls linker binds to the type, :func:`constructed_by_a_call`), and every edge leaving a type node
(``contains``, ``extends``, ``decorated_by``) is non-traversable, so a walk
arrives at the type and stops. What the initializer does (open a file, launch
a program, send a request with the constructor's arguments) is unreachable
from the code that constructed the object unless the walk is handed the step
from the type to it. The gap is in the graph shape, not in one consumer's
edge-type set, so every walk that treats ``instantiates`` as reachability
reads its steps from here.

WHY THE GRAPH IS NOT RE-POINTED. Re-pointing the emitted ``instantiates`` dst
at the initializer (csharp's shape) would take the class hint away from
``linkers/method_call_recovery``, which keys it on ``e.dst in class_ids``, and
minting real edges changes the seeds ``detect_entrypoints`` finds. So each walk
reads pairs from here, in its own terms, after the graph is built, and no
emitted edge changes:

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
  as ``constructor`` symbols, which the predicate accepts, but the containment
  linker does not root a ``constructor`` at its class, so java and dart get no
  pairs. Kotlin's are named ``C.constructor``, which the containment linker
  roots at ``C``, so Kotlin gets them. Rust has no initializer (``T::new`` is
  an ordinary associated function), so it gets none either;
* for :func:`runs_with_type_hops`, the member carries the symbol meta key
  ``runs_with_type`` with a value of ``RUNS_WITH_TYPE_VALUES`` (``destructor``,
  ``operator``, ``conversion``, ``trait_impl``), which each analyzer writes
  from the grammar. A destructor of a type nothing constructs stays unreached.
  The cost runs the other way: a member that carries the fact on a constructed
  type is reached whether or not any code uses it, so a dead ``operator=`` on
  a constructed class is not listed as dead (a false all-clear).

Which kinds a construction lands on is per language
(``_CONSTRUCTED_TYPES_BY_LANGUAGE``): a ``class`` or a ``struct`` in C++, a
``struct`` or an ``enum`` in Rust, a ``class`` in every other language. The C++
analyzer also emits ``union`` symbols, and a ``union`` is not in the table, so
a construction landing on one reaches neither its constructors nor its
members. A C++ constructor is the member named after its class
(``is_initializer``). When a construction selects exactly one declared
constructor (:func:`chosen_initializer`, the one chooser: none when an
undeclared initializer competes, :func:`undeclared_initializer_competes`;
else the call's screen where its language has one, then its argument count,
then its stated types, over the initializers the inherited-calls linker finds
for the type) the
inherited-calls linker also draws an ``instantiates`` edge straight to it at
the same caller and line, and that construction reaches it alone
(``_CHOSEN_INITIALIZER_LANGUAGES``); otherwise it reaches every constructor.
A Kotlin call that selects an ``operator fun invoke`` the class contains
(a companion's or an instance's, which the map does not tell apart) draws no
such edge and so reaches every constructor, though none may run. A
destructor is no initializer.

Edges and nodes arrive in three shapes across the consumers (behavior-map
dicts, ``Edge`` objects, ``Symbol`` objects), read through one accessor each so
the rule has one home, and the constructed types are found once
(``_constructed_types``) for both kinds of pair.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Optional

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
#: has no ``class``, and a ``trait`` is never constructed. Every other
#: language keeps ``class`` alone.
_CONSTRUCTED_KINDS: frozenset[str] = frozenset({"class"})
_CONSTRUCTED_TYPES_BY_LANGUAGE: dict[str, frozenset[str]] = {
    "cpp": frozenset({"class", "struct"}),
    "rust": frozenset({"struct", "enum"}),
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
#: initializer (:func:`chosen_initializer`) is drawn a second
#: ``instantiates`` edge straight to it (C++ ``C x(1, 2)`` ->
#: ``C::C(int, int)``, at the same caller and line) by the inherited-calls
#: linker, where it binds the construction to its type. Such a construction
#: reaches the chosen constructor alone; one that selects none (no companion
#: edge) reaches every constructor of the class. A language joins only with
#: its row of ``_UNDECLARED_INITIALIZER_ROWS``.
_CHOSEN_INITIALIZER_LANGUAGES: frozenset[str] = frozenset({"cpp", "kotlin"})

#: Languages that write a construction as a call of the type's name (Kotlin
#: ``Request(url)``, no ``new``): a call the inherited-calls linker binds to
#: a type of the language it constructs (:func:`constructed_by_a_call`) is an
#: ``instantiates`` edge, as a ``new`` is in Java. Scala and Swift write a
#: construction as a call too and are not listed. In Scala a call of a type's
#: name runs its companion's ``apply`` (a case class's synthesized one, or one
#: written), not a constructor, and a construction is written ``new Foo``,
#: which is ``instantiates`` already. In Swift the call runs an ``init``, but
#: the initializers that can compete with the declared ones (a struct's
#: memberwise init, inherited designated inits, inits a protocol supplies) are
#: not stated by the map, so a Swift call stays ``calls`` until they are.
_CONSTRUCTED_BY_A_CALL_LANGUAGES: frozenset[str] = frozenset({"kotlin"})


#: What a call states, as the inherited-calls pass holds it: the stub's own
#: ``meta`` (``argument_count``; ``arguments`` when the analyzer stated them,
#: read through ``arguments.stated``), or ``None``.
_Stated = Optional[Mapping[str, Any]]

#: A language's row: whether an initializer the source does not declare
#: could run for a construction of ``constructed``, given the initializers
#: found for it and what the call states.
_UndeclaredInitializerRow = Callable[["Symbol", Sequence["Symbol"], _Stated], bool]


def _cpp_copy_or_move_may_run(
    constructed: "Symbol", initializers: Sequence["Symbol"], stated: _Stated,
) -> bool:
    """C++'s row. C++ gives nearly every class a copy and a move constructor,
    each of one argument, so a construction passing one argument may be a
    copy (``features(features)`` in a member-initializer list) and its count
    does not say that a declared one-parameter constructor runs; a count the
    call does not state may be one. Measured on binaryen ``src``: of 14
    one-argument constructions read where one declared constructor took the
    count, 3 were copies. The type and its initializers are not read."""
    count = (stated or {}).get("argument_count")
    return count is None or count == 1


def _kotlin_none_competes(
    constructed: "Symbol", initializers: Sequence["Symbol"], stated: _Stated,
) -> bool:
    """Kotlin's row: none. Every constructor that can run is written, the
    primary in the class header and each secondary in the body, and each is
    a ``constructor`` symbol; a class that writes none has only the one
    Kotlin synthesizes, and then no constructor is among the candidates, so
    there is nothing to choose. (What else a call of the type's name can
    run, an ``operator fun invoke``, is a candidate, not a competitor.)"""
    return False


#: The row of each language that draws the chosen-initializer edge
#: (:func:`undeclared_initializer_competes`).
_UNDECLARED_INITIALIZER_ROWS: dict[str, _UndeclaredInitializerRow] = {
    "cpp": _cpp_copy_or_move_may_run,
    "kotlin": _kotlin_none_competes,
}


def chooses_initializer(language: str) -> bool:
    """Whether a construction in ``language`` is drawn a second ``instantiates``
    edge straight to the one initializer it selects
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
) -> bool:
    """Whether an initializer the source does NOT declare could run for a
    construction of the type ``constructed``, whose declared initializers
    are ``initializers``, by a call stating ``stated``. Then no declared
    initializer is known to be the one that runs, and none is chosen,
    whatever the declared ones say.

    The constructed type's language picks the row
    (``_UNDECLARED_INITIALIZER_ROWS``), a function of the type, its
    initializers and the call's facts (C++: :func:`_cpp_copy_or_move_may_run`).
    A language with no row knows of no undeclared initializer, and none
    competes."""
    row = _UNDECLARED_INITIALIZER_ROWS.get(constructed.language or "")
    return row is not None and row(constructed, initializers, stated)


def chosen_initializer(
    constructed: "Symbol",
    initializers: Sequence["Symbol"],
    stated: _Stated,
    *,
    screen: Optional[Callable[[list["Symbol"]], list["Symbol"]]] = None,
    prefer: Optional[Callable[[list["Symbol"], Optional[int]], list["Symbol"]]] = None,
    after: Optional[Callable[[list["Symbol"]], list["Symbol"]]] = None,
) -> Optional["Symbol"]:
    """The ONE declared initializer of the type ``constructed`` that a
    construction stating ``stated`` selects, or ``None``.

    ``initializers`` are the type's own, as the caller finds them (the
    inherited-calls pass: the ones the method index puts under it by its own
    name, and the ones declared under its qualified name). In order:

    1. none when an undeclared initializer competes
       (:func:`undeclared_initializer_competes`);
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
    if undeclared_initializer_competes(constructed, initializers, stated):
        return None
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
    return candidates[0] if len(candidates) == 1 else None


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
        # An unresolved/external dst has no node behind it; a dst that is
        # ALREADY a callable is the ruby/csharp shape and needs no hop.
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
    """``(caller, class, line, initializers it reaches)`` per construction.

    A construction reaches every initializer of its class, except in a
    ``_CHOSEN_INITIALIZER_LANGUAGES`` language when the same caller has an
    ``instantiates`` edge at the same line straight to one of them: the
    analyzer chose that constructor by the argument count, and the
    construction reaches it alone.
    """
    nodes = list(nodes)
    inits = _initializers_of_constructed_classes(nodes, edges)
    if not inits:
        return []
    by_id = {_node(n, "id"): n for n in nodes}
    direct: dict[tuple[str, Optional[int]], set[str]] = {}
    for edge in edges:
        if _edge(edge, "type") == "instantiates":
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
        if _node(by_id[owner], "language") not in _CHOSEN_INITIALIZER_LANGUAGES:
            out.append((src, owner, _edge(edge, "line"), members))
            continue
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
