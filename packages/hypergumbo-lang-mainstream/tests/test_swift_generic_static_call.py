# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A static call on a generic type reads as the same call on the type (``T<X>.f()`` as ``T.f()``).

tree-sitter-swift 0.7.6 gives ``EventLoopPromise<V>.makeUnleakablePromise(eventLoop: e)``
as a call on a navigation whose head is a ``user_type`` (the type, then its
``type_arguments``), with one type argument as with several, in a statement,
an argument, an operand or a ``return``. The readers name that head as the
type it writes, whole (``A.B<X>.f()`` is a call on ``A.B``), and never look it
up as a variable: the grammar read a type there.

The property every reading test checks: the generic spelling states exactly the
facts the plain spelling states (``T<X>.f(..)`` against ``T.f(..)``). The
controls are what must NOT be read as a call on a type.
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


class TestWhatIsNoCallOnAType:
    def test_controls(self, tmp_path: Path) -> None:
        """A comparison, parenthesised comparisons, a member READ on a generic
        type (no call), a member of a value, and the one form the grammar
        reads as a generic type though no Swift means it: ``p <`` (newline)
        ``q > .z(1)``, a head that names a variable."""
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
        # An operand of ``+`` is a call on the type like any other; a member
        # of a value states no owner.
        assert _stubs(edges, "make") == [
            {"qualifier": "Box", "receiver_type_hint": None, "argument_count": 1,
             "call_construct": "method", "enclosing_class": None, "stdlib_member_name": None},
            {"qualifier": None, "receiver_type_hint": None, "argument_count": 1,
             "call_construct": "method", "enclosing_class": None, "stdlib_member_name": None},
        ]
        # ``p<q>.z(1)`` as the grammar reads it: a call on a written type
        # ``p``. It is no type's spelling, so no owner is stated, and it is
        # not typed as the variable ``p`` (an ``Int``) either.
        assert _stubs(edges, "z") == [{
            "qualifier": None, "receiver_type_hint": None, "argument_count": 1,
            "call_construct": "method", "enclosing_class": None, "stdlib_member_name": None,
        }]
        assert [e.line for e in edges if e.dst.endswith(":z:unresolved")] == [16]
        assert not [e for e in edges if e.edge_type == "calls" and ":size:" in e.dst]
        assert not [e for e in edges
                    if e.edge_type == "calls" and (e.meta or {}).get("qualifier") in ("p", "q")]

    def test_a_value_chain_on_a_type_head_is_not_a_call_on_the_written_path(
        self, tmp_path: Path,
    ) -> None:
        """``Box<Int>.shared.put()`` and ``NS.shared.Inner.build()``: the
        receiver is a member of the type, not the type, and the path it
        writes names no type whole. No owner is stated from the path."""
        edges = _edges(tmp_path / "v", (
            "    Box<Int>.shared.put()\n"               # 15
            "    NS.shared.Inner.build()\n"             # 16
            "    return 0\n"
        ))
        (put,) = _stubs(edges, "put")
        (build,) = _stubs(edges, "build")
        assert put["qualifier"] is None and build["qualifier"] is None
        # Typed by its head, as any value chain on a type is.
        assert (put["receiver_type_hint"], build["receiver_type_hint"]) == ("Box", "NS")
