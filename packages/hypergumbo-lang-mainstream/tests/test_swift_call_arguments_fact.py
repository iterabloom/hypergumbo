# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A Swift call stub states its arguments (``meta["arguments"]``), and a type member says it is one.

WI-hinos. The shared pass chose among a Swift type's overloads by argument
COUNT and then by listing order, because a Swift stub said nothing else about
its arguments (ADR-0064, step 1, ruling 2: "Swift's labels ride here"). A
stub now states one entry per argument in the order written: the ``label``
the call writes, and ``shape: lambda`` for a closure literal, parenthesised
or trailing (the first trailing closure unlabelled, a further one with its
label), with ``trailing`` saying whether it is the unlabelled trailing one. No ``type`` is stated: a Swift literal takes the type its context
expects. ``argument_count`` is the list's length.

A ``class func`` written without another modifier parses its ``class``
outside the grammar's ``modifiers`` node: the symbol now lists it, so a type
member (``static`` / ``class``) is one by its modifiers alone.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.swift import analyze_swift

DECLS = (
    "final class K {\n"
    "    init(a: Int, b: () -> Int) { }\n"
    "    func m(_ x: Int, y: Int, f: () -> Int, g: () -> Int) { }\n"
    "    static func s() { }\n"
    "    class func c() { }\n"
    "    final class func fc() { }\n"
    "    func i() { }\n"
    "}\n"
)


def _stubs(root: Path, body: str, method: str) -> list[Edge]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.swift").write_text(DECLS + "func go(k: K) async throws {\n" + body + "}\n")
    return [
        e for e in analyze_swift(root).edges
        if e.edge_type == "calls" and e.dst.endswith(f":{method}:unresolved")
    ]


LAMBDA = {"shape": "lambda"}
#: A closure in the parentheses, and the unlabelled trailing closure.
PAREN = {**LAMBDA, "trailing": False}
TRAIL = {**LAMBDA, "trailing": True}
KEY_PATH = {"shape": "key_path"}


class TestTheStubStatesItsArguments:
    @pytest.mark.parametrize(("call", "method", "expected"), [
        ("    k.m(1, y: 2, f: { 3 }, g: { 4 })\n", "m",
         [{}, {"label": "y"}, {"label": "f", **PAREN}, {"label": "g", **PAREN}]),
        ("    k.m(1, y: 2) { 3 } g: { 4 }\n", "m",
         [{}, {"label": "y"}, TRAIL, {"label": "g", **PAREN}]),
        ("    k.m({ 1 }, y: 2)\n", "m", [PAREN, {"label": "y"}]),
        ("    let v = k.m(1, y: 2) { 3 }\n    _ = v\n", "m", [{}, {"label": "y"}, TRAIL]),
        ("    let v = try await k.m(1, y: 2) { 3 }\n    _ = v\n", "m", [{}, {"label": "y"}, TRAIL]),
        ("    k.i()\n", "i", []),
        ("    let v: K = .make(a: 1) { 2 }\n    _ = v\n", "make", [{"label": "a"}, TRAIL]),
        ("    unknown(p: 1, nil, \"s\")\n", "unknown", [{"label": "p"}, {}, {}]),
        ("    let b = Box<Int>.make(a: [1])\n    _ = b\n", "make", [{"label": "a"}]),
        # A key-path literal, of one component or several, rooted or not; a
        # call on a key path is another value; an implicit member is not one.
        ("    k.m(\\.a, y: \\K.b.c, f: \\.d?.e)\n", "m",
         [KEY_PATH, {"label": "y", **KEY_PATH}, {"label": "f", **KEY_PATH}]),
        ("    k.m(\\.a.appending(path: \\.b), .c)\n", "m", [{}, {}]),
        # A subscript component (brackets) is part of the key path; a
        # subscript of a value is not one.
        ("    k.m(\\.path[id: 0].detail, y: \\.xs[1])\n", "m",
         [KEY_PATH, {"label": "y", **KEY_PATH}]),
        ("    k.m(xs[0], y: f(0), z: g { 1 })\n", "m", [{}, {"label": "y"}, {"label": "z"}]),
    ])
    def test_entries(self, tmp_path: Path, call: str, method: str, expected: list[dict[str, str]]) -> None:
        stubs = _stubs(tmp_path / "s", call, method)
        # Reach: the call is reported, and its count agrees with the list.
        assert len(stubs) == 1
        meta = stubs[0].meta or {}
        assert meta.get("arguments") == expected
        assert meta.get("argument_count") == len(expected)

    def test_per_call_site(self, tmp_path: Path) -> None:
        """Each site states its own list (the key is per call site; the
        pipeline's merge keeps sites that differ apart)."""
        stubs = _stubs(tmp_path / "p", "    unknown(a: 1)\n    unknown(b: 1)\n", "unknown")
        assert sorted(((e.line, str((e.meta or {}).get("arguments"))) for e in stubs),
                      key=lambda r: r[0] or 0) == [
            (10, str([{"label": "a"}])), (11, str([{"label": "b"}])),
        ]


class TestATypeMemberSaysSo:
    def test_class_func_lists_class(self, tmp_path: Path) -> None:
        tmp_path.mkdir(exist_ok=True)
        (tmp_path / "a.swift").write_text(DECLS)
        mods = {s.name: s.modifiers for s in analyze_swift(tmp_path).symbols}
        assert mods["K.s"] == ["static"]
        assert mods["K.c"] == ["class"]
        assert mods["K.fc"] == ["final", "class"]
        # Controls: an instance member, an initialiser and the class itself
        # list no ``class`` (the type's own ``class`` keyword is its kind).
        assert mods["K.i"] == []
        assert mods["K.init"] == []
        assert mods["K"] == ["final"]

    def test_a_type_member_is_static(self, tmp_path: Path) -> None:
        """The registered ``meta["static"]`` (no implicit self receiver) on a
        ``static`` / ``class`` method and on a protocol's ``static``
        requirement, the fact the shared pass reads; absent otherwise."""
        tmp_path.mkdir(exist_ok=True)
        (tmp_path / "a.swift").write_text(
            DECLS + "protocol P {\n    static func ps()\n    func pi()\n}\n",
        )
        static = {
            s.name: (s.meta or {}).get("static") for s in analyze_swift(tmp_path).symbols
        }
        assert {n: static[n] for n in ("K.s", "K.c", "K.fc", "P.ps")} == dict.fromkeys(
            ("K.s", "K.c", "K.fc", "P.ps"), True,
        )
        assert [static[n] for n in ("K.i", "K.init", "K.m", "P.pi", "K")] == [None] * 5

    def test_a_type_property_is_static(self, tmp_path: Path) -> None:
        """A ``static let`` / ``static var`` / ``class var`` is a type member
        as a ``static func`` is (the description's "static field"); an
        instance property and a top-level binding are not."""
        tmp_path.mkdir(exist_ok=True)
        (tmp_path / "a.swift").write_text(
            "final class T {\n"
            "    static var handler: () -> Void = { }\n"
            "    static let shared = T()\n"
            "    class var made: Int { return 1 }\n"
            "    var own: () -> Void = { }\n"
            "    var computed: Int { return 1 }\n"
            "}\n"
            "let top = 1\n",
        )
        static = {
            s.name: (s.meta or {}).get("static") for s in analyze_swift(tmp_path).symbols
        }
        assert [static[n] for n in ("T.handler", "T.shared", "T.made")] == [True] * 3
        assert [static[n] for n in ("T.own", "T.computed", "top")] == [None] * 3

    def test_a_callable_records_its_attributes(self, tmp_path: Path) -> None:
        """``meta["decorators"]``: each ``@attribute`` of a function, method,
        initialiser or function requirement by name, in order, without its
        arguments; absent when it has none. The pass reads
        ``_disfavoredOverload``."""
        tmp_path.mkdir(exist_ok=True)
        (tmp_path / "a.swift").write_text(
            "struct S {\n"
            "    @_disfavoredOverload @available(*, deprecated, message: \"x\")\n"
            "    public func f() {}\n"
            "    func f(_ x: Int) {}\n"
            "    @inlinable init(a: Int) {}\n"
            "}\n"
            "@discardableResult func top() -> Int { 1 }\n"
            "protocol P { @_disfavoredOverload func g() }\n"
        )
        attributes = {
            s.id.split(":")[2] + " " + s.name: (s.meta or {}).get("decorators")
            for s in analyze_swift(tmp_path).symbols
        }
        assert attributes == {
            "1-6 S": None,
            "2-3 S.f": [{"name": "_disfavoredOverload"}, {"name": "available"}],
            "4-4 S.f": None,
            "5-5 S.init": [{"name": "inlinable"}],
            "7-7 top": [{"name": "discardableResult"}],
            "8-8 P": None,
            "8-8 P.g": [{"name": "_disfavoredOverload"}],
        }


class TestAClosureSaysWhetherItIsTrailing:
    """Each closure entry says whether it is the call's unlabelled TRAILING
    closure (``trailing``), so the shared judge binds it one way: written in
    the parentheses it binds by its label, written after them forward to a
    parameter that can take it. A labelled further trailing closure binds by
    its label: not the trailing one."""

    def test_trailing(self, tmp_path: Path) -> None:
        body = (
            "    k.m(1, y: 2, f: { 3 }, g: { 4 })\n"
            "    k.m(1, y: 2) { 3 } g: { 4 }\n"
            "    k.m({ 1 }, y: 2)\n"
        )
        flags = [
            [(a.get("label"), a.get("trailing")) for a in (e.meta or {})["arguments"]
             if a.get("shape") == "lambda"]
            for e in sorted(_stubs(tmp_path, body, "m"), key=lambda e: e.line)
        ]
        assert flags == [
            [("f", False), ("g", False)],
            [(None, True), ("g", False)],
            [(None, False)],
        ]


class TestAClosureStatesItsParameterCount:
    """A closure that writes ``in`` states how many parameters it declares
    (``arity``, the contract's lambda count); one that does not (``{ $0 }``,
    ``{ 1 }``) states none: its parameters are the context's."""

    def test_arity(self, tmp_path: Path) -> None:
        body = (
            "        k.m(1, y: 2, f: { _, r, _ in 1 }, g: { [weak self] in 1 })\n"
            "        k.m(1, y: 2, f: { (a: Int, b) -> Int in a }, g: { $0 })\n"
            "        k.m(1, y: 2, f: { () in 1 }) { x in x }\n"
        )
        lam = [
            [a for a in (e.meta or {})["arguments"] if a.get("shape") == "lambda"]
            for e in sorted(_stubs(tmp_path, body, "m"), key=lambda e: e.line)
        ]
        assert lam == [
            [{"label": "f", **PAREN, "arity": 3}, {"label": "g", **PAREN, "arity": 0}],
            [{"label": "f", **PAREN, "arity": 2}, {"label": "g", **PAREN}],
            [{"label": "f", **PAREN, "arity": 0}, {**TRAIL, "arity": 1}],
        ]


class TestALabelTheParserInventedStatesNoLabel:
    """Error recovery can give a call a label of zero width: a MISSING
    identifier before a ``:`` with no name in front of it, in the
    parentheses or between trailing closures. Such a label spells nothing,
    so the entry states none, and the closure after it is still a closure
    (``shape: lambda``, its ``arity`` when it writes ``in``, not the
    unlabelled trailing one). The contract refuses an empty label
    (``arguments.argument_entry``), and the refusal ended the whole Swift
    pass on one file."""

    def test_a_trailing_closure_after_a_nameless_label(self, tmp_path: Path) -> None:
        stubs = _stubs(tmp_path / "s", "    k.m { } : T { _ in }\n", "m")
        assert [(e.meta or {})["arguments"] for e in stubs] == [
            [TRAIL, {**PAREN, "arity": 1}],
        ]

    @pytest.mark.parametrize(("source", "expected"), [
        ("$0 [ : T", [{}]),
        ("\\.a [ : _", [{}]),
        ("self ( : { a in a }", [{**PAREN, "arity": 1}]),
    ])
    def test_a_nameless_label_in_the_brackets(
        self, source: str, expected: list[dict[str, object]],
    ) -> None:
        import tree_sitter
        import tree_sitter_swift

        from hypergumbo_lang_mainstream.swift import _swift_call_arguments

        parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_swift.language()))
        text = source.encode()
        call = parser.parse(text).root_node.children[0]
        assert call.type == "call_expression"
        assert _swift_call_arguments(call, text)[0] == expected


class TestATryOrAwaitWithNoOperand:
    """``await = } { }``: error recovery leaves an ``await`` with no operand
    in front of a trailing closure, so the head of a split call
    (``_swift_split_call_head``) is no call."""

    def test_the_file_is_analysed(self, tmp_path: Path) -> None:
        tmp_path.mkdir(exist_ok=True)
        (tmp_path / "a.swift").write_text("await = } { }\nfunc ok() { }\n")
        result = analyze_swift(tmp_path)
        assert "ok" in {s.name for s in result.symbols}
