# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""The in-file initializer choice binds by the shared rule (``argument_fit.binds``).

WI-hinos. Swift's label rule (labels in declaration order, defaults and
variadics skipped, a trailing closure binding forward) was written in
swift.py for the initializer a construction runs; the shared pass needs the
same rule for the overloads of a method, so it lives once in core and this
analyzer calls it. One reading moved with it: a trailing closure may bind a
parameter whose written type does not say whether it takes a closure (a type
alias, a type parameter), where the swift.py copy refused any type written
without an arrow. A value type (``Int``, ``[T]``, a tuple) or ``some P`` still
cannot take one.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.swift import analyze_swift

SRC = (
    "typealias Handler = () -> Void\n"                                     # 1
    "final class T {\n"                                                    # 2
    "    init(a: Int, h: Handler) { }\n"                                   # 3
    "    init(b: Int, n: Int) { }\n"                                       # 4
    "    init(c: Int, r: some Sequence) { }\n"                             # 5
    "}\n"                                                                  # 6
    "func go() {\n"                                                        # 7
    "    _ = T(a: 1) { }\n"                                                # 8
    "    _ = T(b: 1) { }\n"                                                # 9
    "    _ = T(c: 1) { }\n"                                                # 10
    "}\n"
)


def test_a_trailing_closure_binds_a_type_alias_parameter(tmp_path: Path) -> None:
    (tmp_path / "a.swift").write_text(SRC)
    lands: dict[int, list[str]] = {}
    for e in analyze_swift(tmp_path).edges:
        if e.edge_type in ("instantiates", "calls") and e.line in (8, 9, 10):
            lands.setdefault(e.line, []).append(f"{e.edge_type} {e.dst}")
    # Reach: the alias-typed init is run (a ``calls`` beside the type's
    # ``instantiates``); controls: an ``Int`` and a ``some P`` parameter take
    # no closure, so those constructions bind no init and land on the type
    # alone.
    assert {line: sorted(dsts) for line, dsts in lands.items()} == {
        8: ["calls swift:a.swift:3-3:T.init:constructor", "instantiates swift:a.swift:2-6:T:class"],
        9: ["instantiates swift:a.swift:2-6:T:class"],
        10: ["instantiates swift:a.swift:2-6:T:class"],
    }


AUTO = (
    "final class R {\n"                                                             # 1
    "    func v(t: @escaping @Sendable @autoclosure () -> S, n: @autoclosure () -> Int,"
    " c: @escaping () -> Void, a: @autoclosure @escaping () -> String) { }\n"       # 2
    "}\n"
)


def test_an_autoclosure_parameter_keeps_the_attribute_in_its_type(tmp_path: Path) -> None:
    """WI-hinos. ``@autoclosure`` changes what an argument is (an expression
    of the result type, which the compiler wraps), so the parameter's type
    keeps it, at its head, wherever the attribute is written; ``@escaping``
    and ``@Sendable`` change nothing the arguments are judged by and stay out."""
    (tmp_path / "r.swift").write_text(AUTO)
    (v,) = [s for s in analyze_swift(tmp_path).symbols if s.name == "R.v"]
    assert [p["type"] for p in v.meta["parameters"]] == [
        "@autoclosure () -> S", "@autoclosure () -> Int", "() -> Void", "@autoclosure () -> String",
    ]
