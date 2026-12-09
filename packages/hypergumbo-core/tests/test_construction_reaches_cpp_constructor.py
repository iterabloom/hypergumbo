# SPDX-License-Identifier: AGPL-3.0-or-later
"""A C++ construction reaches the constructor it calls.

The C++ analyzer lands ``C x(1);`` on the CLASS (or struct) node, as py /
java do. Two facts the walk was missing: a C++ constructor is named after its
class (``C::C``), so no fixed initializer name finds it; and C++ constructs a
``struct`` or a ``union`` as it does a ``class``. With them, a constructed
class reaches its constructors. When the argument count chose one, the
inherited-calls pass draws the construction a ``calls`` edge marked
``call_construct="constructor"`` straight to it, at the same caller and line,
and that construction then reaches the chosen constructor alone. The reading
is per site and per edge, in every language: any call-family edge from the
caller at the site's line to an initializer of the type is the site's choice
(the older shape, a second ``instantiates`` edge, included). A destructor
(``C::~C``) is not an initializer, as Swift's ``deinit`` is not.
"""
from __future__ import annotations

from typing import Any, Optional

from hypergumbo_core.construction import construction_calls, initializer_hops
from hypergumbo_core.symbol_kinds import is_initializer


def _n(nid: str, kind: str, name: str, lang: str = "cpp") -> dict[str, Any]:
    return {"id": nid, "kind": kind, "name": name, "language": lang, "path": "a.cc"}


def _e(src: str, dst: str, etype: str, line: Optional[int] = None,
       call_lines: Optional[list[int]] = None, construct: Optional[str] = None,
       ) -> dict[str, Any]:
    edge: dict[str, Any] = {"src": src, "dst": dst, "type": etype, "line": line}
    meta: dict[str, Any] = {}
    if call_lines:
        meta["call_lines"] = call_lines
    if construct:
        meta["call_construct"] = construct
    if meta:
        edge["meta"] = meta
    return edge


def _chosen(src: str, dst: str, line: int) -> dict[str, Any]:
    """The pass's edge to the initializer a construction selected."""
    return _e(src, dst, "calls", line, construct="constructor")


def test_a_cpp_constructor_is_the_member_named_after_its_class() -> None:
    assert is_initializer("method", "C::C", "cpp")
    assert is_initializer("method", "OnlineStream::Impl::Impl", "cpp")
    assert is_initializer("method", "V<T>::V", "cpp")
    assert not is_initializer("method", "C::~C", "cpp")
    assert not is_initializer("method", "C::run", "cpp")
    assert not is_initializer("method", "C", "cpp")
    # Scoped to C++: a java method named after its class is not one by name.
    assert not is_initializer("method", "C.C", "java")


NODES = [
    _n("main", "function", "main"),
    _n("S", "struct", "S"),
    _n("S0", "method", "S::S"), _n("S1", "method", "S::S"),
    _n("Sd", "method", "S::~S"), _n("Sr", "method", "S::run"),
    _n("K", "class", "K"), _n("K0", "method", "K::K"), _n("K1", "method", "K::K"),
]
CONTAINS = [_e(c, m, "contains") for c, m in (
    ("S", "S0"), ("S", "S1"), ("S", "Sd"), ("S", "Sr"), ("K", "K0"), ("K", "K1"),
)]


def test_a_constructed_struct_reaches_every_constructor_when_none_was_chosen() -> None:
    edges = [_e("main", "S", "instantiates", 3), *CONTAINS]
    assert initializer_hops(NODES, edges) == [("S", "S0"), ("S", "S1")]
    assert construction_calls(NODES, edges) == [("main", "S0", 3), ("main", "S1", 3)]


def test_a_chosen_constructor_is_the_only_one_reached() -> None:
    """The type edge and the marked ``calls`` edge at the same caller and
    line: the site reaches the chosen constructor alone, as the older shape
    (a second ``instantiates`` edge) did."""
    for chosen in (_chosen("main", "K1", 4), _e("main", "K1", "instantiates", 4)):
        edges = [_e("main", "K", "instantiates", 4), chosen, *CONTAINS]
        assert initializer_hops(NODES, edges) == [("K", "K1")], chosen
        assert construction_calls(NODES, edges) == [("main", "K1", 4)], chosen


def test_a_choice_is_read_only_at_its_own_caller_and_line() -> None:
    """Control: the same ``calls`` edge from another caller, or at another
    line, chooses nothing for this site, which reaches every constructor."""
    for chosen in (_chosen("main", "K1", 5), _chosen("other", "K1", 4)):
        edges = [_e("main", "K", "instantiates", 4), chosen, *CONTAINS]
        assert construction_calls(NODES, edges) == [
            ("main", "K0", 4), ("main", "K1", 4),
        ], chosen


def test_each_collapsed_construction_site_is_read_on_its_own() -> None:
    """One edge stands for the sites at lines 4 and 9; only line 4's chose."""
    edges = [
        _e("main", "K", "instantiates", 4, call_lines=[4, 9]),
        _chosen("main", "K1", 4), *CONTAINS,
    ]
    assert construction_calls(NODES, edges) == [
        ("main", "K0", 9), ("main", "K1", 4), ("main", "K1", 9),
    ]


def test_a_choice_folded_with_other_sites_is_read_at_each_of_its_lines() -> None:
    """The marked edge itself stands for the sites at lines 4 and 9 (a fold):
    both sites chose ``K1``; the site at line 12 chose none."""
    chosen = _chosen("main", "K1", 4)
    chosen["meta"]["call_lines"] = [4, 9]
    edges = [_e("main", "K", "instantiates", 4, call_lines=[4, 9, 12]), chosen, *CONTAINS]
    assert construction_calls(NODES, edges) == [
        ("main", "K0", 12), ("main", "K1", 4), ("main", "K1", 9), ("main", "K1", 12),
    ]


def test_the_shape_is_read_in_every_language() -> None:
    """The type edge with a marked ``calls`` edge beside it, in a language
    whose own analyzer draws it (C#, Ruby), or a backend's ``calls`` to the
    constructor it resolved (JavaScript): the site reaches that initializer
    alone. The rule reads the edge, not the language."""
    for lang, init_kind, names in (
        ("csharp", "constructor", ("C.C", "C.C")),
        ("ruby", "method", ("C#initialize", "C#initialize")),
        ("javascript", "constructor", ("C.constructor", "C.constructor")),
        ("java", "constructor", ("C.C", "C.C")),
    ):
        nodes = [
            _n("main", "method", "main", lang), _n("C", "class", "C", lang),
            _n("C0", init_kind, names[0], lang), _n("C1", init_kind, names[1], lang),
        ]
        contains = [_e("C", "C0", "contains"), _e("C", "C1", "contains")]
        plain = [_e("main", "C", "instantiates", 7), *contains]
        assert construction_calls(nodes, plain) == [
            ("main", "C0", 7), ("main", "C1", 7),
        ], lang
        for chosen in (_chosen("main", "C1", 7), _e("main", "C1", "calls", 7)):
            assert construction_calls(nodes, [*plain, chosen]) == [("main", "C1", 7)], lang


def test_other_languages_keep_class_only_and_every_initializer() -> None:
    """A python struct-like kind is not a construction target: a
    construction landing on one reaches none of its initializers."""
    nodes = [
        _n("main", "function", "main", "python"),
        _n("W", "class", "W", "python"),
        _n("Wi", "method", "W.__init__", "python"),
        _n("R", "struct", "R", "python"),
        _n("Ri", "method", "R.__init__", "python"),
    ]
    edges = [
        _e("main", "W", "instantiates", 2), _e("main", "Wi", "instantiates", 2),
        _e("main", "R", "instantiates", 3),
        _e("W", "Wi", "contains"), _e("R", "Ri", "contains"),
    ]
    assert initializer_hops(nodes, edges) == [("W", "Wi")]
