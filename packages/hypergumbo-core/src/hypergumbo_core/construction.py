# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a construction runs: its initializer, and the members the language runs
on the constructed type (INV-rolok, WI-satal, WI-jatob).

THE GRAPH SHAPE. ruby resolves ``Klass.new`` to ``Klass#initialize``, and
csharp lands a construction on a ``constructor`` symbol, so a walk over their
``instantiates`` edges enters the initializer. py / js_ts / java / dart / cpp /
rust land the edge on the TYPE node, and every edge leaving a type node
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
  pairs. Rust has no initializer (``T::new`` is an ordinary associated
  function), so it gets none either;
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
(``is_initializer``). When the argument count admits one
constructor the inherited-calls linker also draws an ``instantiates`` edge
straight to it at the same caller and line, and that construction reaches it
alone (``_CHOSEN_INITIALIZER_LANGUAGES``); otherwise it reaches every
constructor. A destructor is no initializer.

Edges and nodes arrive in three shapes across the consumers (behavior-map
dicts, ``Edge`` objects, ``Symbol`` objects), read through one accessor each so
the rule has one home, and the constructed types are found once
(``_constructed_types``) for both kinds of pair.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, Optional

from .symbol_kinds import is_initializer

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

#: Languages in which a construction whose argument count admits exactly one
#: declared constructor is drawn a second ``instantiates`` edge straight to it
#: (C++ ``C x(1)`` -> ``C::C(int)``, at the same caller and line) by the
#: inherited-calls linker, where it binds the construction to its type. Such a
#: construction reaches the chosen constructor alone; one the count does not
#: choose (no companion edge) reaches every constructor of the class. A count
#: of one never chooses in C++ (``count_can_choose``).
_CHOSEN_INITIALIZER_LANGUAGES: frozenset[str] = frozenset({"cpp"})


#: Argument counts an initializer with NO declaration takes, per language. C++
#: gives nearly every class a copy and a move constructor, each of one
#: argument, so a construction passing one argument may be a copy
#: (``features(features)`` in a member-initializer list) and its count does
#: not say that a declared one-parameter constructor runs. Measured on
#: binaryen ``src``: of 14 one-argument constructions read where one declared
#: constructor took the count, 3 were copies.
_COUNTS_AN_UNDECLARED_INITIALIZER_TAKES: dict[str, frozenset[int]] = {
    "cpp": frozenset({1}),
}


def chooses_initializer(language: str) -> bool:
    """Whether a construction in ``language`` is drawn a second ``instantiates``
    edge straight to the one initializer its argument count admits
    (``_CHOSEN_INITIALIZER_LANGUAGES``). The linker that draws the edge and the
    walks that read it ask here, so the set has one home."""
    return language in _CHOSEN_INITIALIZER_LANGUAGES


def count_can_choose(language: str, argument_count: Optional[int]) -> bool:
    """Whether ``argument_count`` arguments can single out one DECLARED
    initializer of a type of ``language``: the language draws the second edge,
    the count is known, and no undeclared initializer takes that count
    (``_COUNTS_AN_UNDECLARED_INITIALIZER_TAKES``)."""
    return (
        chooses_initializer(language)
        and argument_count is not None
        and argument_count not in _COUNTS_AN_UNDECLARED_INITIALIZER_TAKES.get(language, ())
    )


def _is_constructed_type(node: Any) -> bool:
    """Whether ``node`` is a type a construction edge can land on."""
    kinds = _CONSTRUCTED_TYPES_BY_LANGUAGE.get(
        _node(node, "language") or "", _CONSTRUCTED_KINDS,
    )
    return _node(node, "kind") in kinds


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
