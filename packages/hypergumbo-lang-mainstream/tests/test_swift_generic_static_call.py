# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A static call on a generic type reads as the same call on the type (``T<X>.f()`` as ``T.f()``).

tree-sitter-swift parses ``EventLoopPromise<V>.makeUnleakablePromise(eventLoop: e)``
(ONE type argument, then a member call) as a comparison,
``EventLoopPromise < (V > .makeUnleakablePromise(..))``: the call is then an
implicit member call ``.makeUnleakablePromise(..)`` with no receiver, and a
local bound to it is untyped (swift-nio ``EventLoopFuture.swift`` 633 and 765,
``next._setValue(..)``). With two type arguments, or a chain after the call,
the grammar gives the right tree, a navigation on a ``user_type``
(``Box<Int, Int>.make()``), whose head the readers did not name either.

The comparison is re-read only in the shape real Swift cannot mean as a
comparison: ``<`` whose right operand is, unparenthesised, a ``>`` comparison
(Swift's comparison operators do not associate, so ``a < b > c`` never
type-checks), whose left operand is a type spelled ``T`` or ``A.B``, and whose
last operand is the call ``.f(..)``. The controls below are comparisons that
must stay comparisons.

The property every reading test checks: the generic spelling states exactly the
facts the plain spelling states (``T<X>.f(..)`` against ``T.f(..)``).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.swift import analyze_swift

DECLS = (
    "final class Box<T> {\n"                                         # 1
    "    init(_ x: Int) { }\n"                                       # 2
    "    init(a: Int) { }\n"                                         # 3
    "    static func make(a: Int) -> Box<T> { fatalError() }\n"      # 4
    "    func put() { }\n"                                           # 5
    "}\n"                                                            # 6
    "enum NS {\n"                                                    # 7
    "    final class Inner<T> {\n"                                   # 8
    "        static func build() -> Inner<T> { fatalError() }\n"     # 9
    "        func put() { }\n"                                       # 10
    "    }\n"                                                        # 11
    "}\n"                                                            # 12
)
_FACTS = ("qualifier", "receiver_type_hint", "argument_count", "call_construct",
          "enclosing_class", "stdlib_member_name")


def _edges(root: Path, body: str) -> list[Edge]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.swift").write_text(
        DECLS + "func g(_ x: Any) { }\nfunc go(p: Int, q: Int) async throws -> Any {\n" + body + "}\n",
    )
    return analyze_swift(root).edges


def _stubs(edges: list[Edge], method: str) -> list[dict[str, object]]:
    return [
        {k: (e.meta or {}).get(k) for k in _FACTS}
        for e in edges
        if e.edge_type == "calls" and e.dst.endswith(f":{method}:unresolved")
    ]


def _resolved(
    edges: list[Edge], needle: str, edge_type: str = "calls",
) -> list[tuple[int | None, str]]:
    return sorted(
        ((e.line, e.dst) for e in edges
         if e.edge_type == edge_type and needle in e.dst and not e.dst.endswith(":unresolved")),
        key=lambda r: r[0] or 0,
    )


class TestTheGenericSpellingReadsAsThePlainOne:
    @pytest.mark.parametrize(("generic", "plain"), [
        ("    let b = Box<Int>.make(a: 1)\n", "    let b = Box.make(a: 1)\n"),
        ("    let b = try Box<Int>.make(a: 1)\n", "    let b = try Box.make(a: 1)\n"),
        ("    let b = await Box<Int>.make(a: 1)\n", "    let b = await Box.make(a: 1)\n"),
        ("    let b = Box<[Int]>.make(a: 1)\n", "    let b = Box.make(a: 1)\n"),
        ("    let b = Box<[Int: Int]>.make(a: 1)\n", "    let b = Box.make(a: 1)\n"),
        ("    let b = Box<(Int, Int)>.make(a: 1)\n", "    let b = Box.make(a: 1)\n"),
        ("    let b = Box<Int, Int>.make(a: 1)\n", "    let b = Box.make(a: 1)\n"),
        ("    let b = Box<Int>.make(a: 1) { 2 }\n", "    let b = Box.make(a: 1) { 2 }\n"),
        ("    let b = Box<\n        Int\n    >\n    .make(a: 1)\n", "    let b = Box\n\n\n    .make(a: 1)\n"),
    ])
    def test_a_local_bound_to_it(self, tmp_path: Path, generic: str, plain: str) -> None:
        use = "    b.put()\n    return b\n"
        g_edges = _edges(tmp_path / "g", generic + use)
        p_edges = _edges(tmp_path / "p", plain + use)
        made = _stubs(g_edges, "make")
        # Reach: the call is read, on the type, typed like the plain spelling.
        assert made and made[0]["qualifier"] == "Box"
        assert made == _stubs(p_edges, "make")
        assert _stubs(g_edges, "put") == _stubs(p_edges, "put")
        assert _stubs(g_edges, "put")[0]["receiver_type_hint"] == "Box"
        # The line is the call's, as for the plain spelling.
        assert [e.line for e in g_edges if e.dst.endswith(":make:unresolved")] == [
            e.line for e in p_edges if e.dst.endswith(":make:unresolved")
        ]

    @pytest.mark.parametrize(("generic", "plain"), [
        ("    Box<Int>.make(a: 1)\n    return 0\n", "    Box.make(a: 1)\n    return 0\n"),
        ("    g(Box<Int>.make(a: 1))\n    return 0\n", "    g(Box.make(a: 1))\n    return 0\n"),
        ("    return Box<Int>.make(a: 1)\n", "    return Box.make(a: 1)\n"),
        ("    Box<Int>.make(a: 1).put()\n    return 0\n", "    Box.make(a: 1).put()\n    return 0\n"),
        ("    let n = NS.Inner<Int>.build()\n    return n\n", "    let n = NS.Inner.build()\n    return n\n"),
    ])
    def test_other_positions(self, tmp_path: Path, generic: str, plain: str) -> None:
        g_edges = _edges(tmp_path / "g", generic)
        p_edges = _edges(tmp_path / "p", plain)
        for method in ("make", "build", "put"):
            assert _stubs(g_edges, method) == _stubs(p_edges, method)
        assert _stubs(g_edges, "make") or _stubs(g_edges, "build")
        assert all(s["qualifier"] or s["receiver_type_hint"]
                   for s in _stubs(g_edges, "make") + _stubs(g_edges, "build") + _stubs(g_edges, "put"))

    def test_an_explicit_init_is_a_construction(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "i", (
            "    let c = Box<Int>.init(4)\n"                 # 15
            "    c.put()\n"                                  # 16
            "    let d = Box<Int, Int>.init(a: 1)\n"         # 17
            "    d.put()\n"                                  # 18
            "    return 0\n"
        ))
        assert _resolved(edges, "Box.init") == [
            (15, "swift:a.swift:2-2:Box.init:constructor"),
            (17, "swift:a.swift:3-3:Box.init:constructor"),
        ]
        assert [line for line, _dst in _resolved(edges, ":Box:", "instantiates")] == [15, 17]
        assert _resolved(edges, "Box.init", "instantiates") == []
        assert [s["receiver_type_hint"] for s in _stubs(edges, "put")] == ["Box", "Box"]
        assert not _stubs(edges, "init")


class TestComparisonsStayComparisons:
    def test_controls(self, tmp_path: Path) -> None:
        """A comparison, a value-spelled head (``p < q > .z(1)`` is no valid
        Swift, but its head names no type), parenthesised comparisons and a
        member READ on a generic type (no call) are not re-read."""
        edges = _edges(tmp_path / "c", (
            "    let x = p < q\n"                       # 15
            "    let y = p <\n"                          # 16
            "        q > .z(1)\n"                        # 17
            "    let w = (p < q) == (q > p)\n"          # 18
            "    let s = MemoryLayout<Int>.size\n"      # 19
            "    let t = p + Box<Int>.make(a: 1)\n"     # 20
            "    let u = p.Box<Int>.make(a: 1)\n"       # 21
            "    return (x, y, w, s, t, u)\n"
        ))
        # The left operand of ``<`` must itself be the type: an operand of
        # ``+`` (left unread, a gap) or a member of a value is not.
        assert _stubs(edges, "make") == [{
            "qualifier": None, "receiver_type_hint": None, "argument_count": 1,
            "call_construct": "method", "enclosing_class": None, "stdlib_member_name": None,
        }] * 2
        # ``.z(1)`` stays the implicit member call it was: no owner stated,
        # on its own line (a re-read call is on its type's line).
        assert _stubs(edges, "z") == [{
            "qualifier": None, "receiver_type_hint": None, "argument_count": 1,
            "call_construct": "method", "enclosing_class": None, "stdlib_member_name": None,
        }]
        assert [e.line for e in edges if e.dst.endswith(":z:unresolved")] == [17]
        assert not [e for e in edges if e.edge_type == "calls" and ":size:" in e.dst]
        assert not [e for e in edges
                    if e.edge_type == "calls" and (e.meta or {}).get("qualifier") in ("p", "q")]
