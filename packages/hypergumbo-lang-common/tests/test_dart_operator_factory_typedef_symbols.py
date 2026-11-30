# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/dart.py
"""A Dart operator, factory constructor, ``const`` constructor and
``typedef`` each emit a symbol.

The symbol walk had branches for ``function_signature``,
``constructor_signature``, getters and setters only. An
``operator_signature``, a ``factory_constructor_signature`` (with a body, or
``external``), a ``redirecting_factory_constructor_signature``
(``factory P.r() = Q;``), a ``constant_constructor_signature`` and a
``type_alias`` fell through, so ``P.make`` of ``factory P.make()`` was no
symbol and a call to it had nothing to land on (WI-zahub, WI-fohuj).

Each is emitted by the branch of its sibling form: an operator as a method
named as its body's scope label already names it (``operator +``), hashing
its parameter types and return type as a method does; a factory and a
``const`` constructor as a constructor named by its identifiers (``P.make``),
hashing no parameter list, as a generative constructor does; a typedef as a
``type_alias`` hashing its name. Dart names are unique in a scope (no
overloading; a factory and a generative constructor cannot share a name), so
no new symbol ties with another, and no symbol that was emitted before moves.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_common.dart import analyze_dart

_OLD = (
    "class P {\n"
    "  final int x;\n"
    "  P(this.x);\n"
    "  external P.ext();\n"
    "  static int sm() => 1;\n"
    "}\n"
    "abstract class A {\n"
    "  int run();\n"
    "}\n"
    "int helper() => 2;\n"
)

_NEW = (
    "class P {\n"
    "  final int x;\n"
    "  P(this.x);\n"
    "  const P.c({required this.x});\n"
    "  P operator +(P o) => this;\n"
    "  bool operator ==(Object o) => true;\n"
    "  int operator [](int i) { helper(); return 1; }\n"
    "  void operator []=(int i, int v) {}\n"
    "  P operator -() => this;\n"
    "  P operator -(P o) => this;\n"
    "  factory P.make({required int count}) => P(count);\n"
    "  factory P.redir(int x) = P;\n"
    "  const factory P.cr(int x) = P;\n"
    "  external P.ext();\n"
    "  external factory P.extf();\n"
    "  static int sm() => 1;\n"
    "}\n"
    "class Q {\n"
    "  Q._();\n"
    "  factory Q() => Q._();\n"
    "}\n"
    "abstract class A {\n"
    "  A operator *(A o);\n"
    "  const A();\n"
    "  int run();\n"
    "}\n"
    "typedef F = int Function(int);\n"
    "typedef void G(int x);\n"
    "typedef L<T> = List<T>;\n"
    "typedef p.R Hp(int x);\n"
    "int helper() => 2;\n"
)


def _analyze(root: Path, text: str):  # type: ignore[no-untyped-def]
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.dart").write_text(text)
    return analyze_dart(root)


def _symbols(root: Path, text: str) -> list[Symbol]:
    return [s for s in _analyze(root, text).symbols if s.kind != "file"]


def _by_name(symbols: list[Symbol]) -> dict[str, list[Symbol]]:
    out: dict[str, list[Symbol]] = {}
    for s in symbols:
        out.setdefault(s.name, []).append(s)
    return out


def test_operators_are_methods(tmp_path: Path) -> None:
    found = _by_name(_symbols(tmp_path / "r", _NEW))
    for name in ("P.operator +", "P.operator ==", "P.operator []", "P.operator []=",
                 "A.operator *"):
        assert [s.kind for s in found.get(name, [])] == ["method"], name
    assert found["P.operator +"][0].signature == "(P o) P"
    assert found["P.operator []="][0].signature == "(int i, int v)"
    # Unary and binary minus are two operators of one name: two ids.
    minus = found["P.operator -"]
    assert [s.signature for s in minus] == ["() P", "(P o) P"]
    assert len({s.stable_id for s in minus}) == 2
    ops = [s for s in found.values() for s in s if "operator" in s.name]
    assert None not in {s.stable_id for s in ops}
    assert len({s.stable_id for s in ops}) == len(ops) == 7


def test_an_operator_hashes_its_types_not_its_parameter_names(tmp_path: Path) -> None:
    def plus(tag: str, text: str) -> Symbol:
        found = _by_name(_symbols(tmp_path / tag, f"class P {{\n  {text}\n}}\n"))
        return found["P.operator +"][0]
    base = plus("a", "P operator +(P o) => this;")
    assert plus("b", "P operator +(P other) => this;").stable_id == base.stable_id
    assert plus("c", "P operator +(int o) => this;").stable_id != base.stable_id
    assert plus("d", "int operator +(P o) => 1;").stable_id != base.stable_id
    # Another operator token is another id.
    other = _by_name(_symbols(tmp_path / "e", "class P {\n  P operator *(P o) => this;\n}\n"))
    assert other["P.operator *"][0].stable_id != base.stable_id


def test_factories_and_const_constructors_are_constructors(tmp_path: Path) -> None:
    found = _by_name(_symbols(tmp_path / "r", _NEW))
    for name in ("P.P.make", "P.P.redir", "P.P.cr", "P.P.extf", "P.P.c", "Q.Q", "A.A"):
        assert [s.kind for s in found.get(name, [])] == ["constructor"], name
        assert found[name][0].stable_id is not None
    # The redirect target is no part of the name.
    assert not any(n.endswith("redir.P") for n in found)
    ctors = [s for s in found.values() for s in s if s.kind == "constructor"]
    assert len({s.stable_id for s in ctors}) == len(ctors) == 10


def test_a_factory_hashes_as_the_generative_constructor_of_its_name(tmp_path: Path) -> None:
    # Dart lets a constructor turn from generative to factory without its
    # callers noticing; its identity does not change either.
    factory = _by_name(_symbols(tmp_path / "f", "class P {\n  factory P.make() => P._();\n  P._();\n}\n"))
    generative = _by_name(_symbols(tmp_path / "g", "class P {\n  P.make();\n  P._();\n}\n"))
    assert factory["P.P.make"][0].stable_id == generative["P.P.make"][0].stable_id


def test_typedefs_are_type_aliases(tmp_path: Path) -> None:
    found = _by_name(_symbols(tmp_path / "r", _NEW))
    for name in ("F", "G", "L", "Hp"):
        assert [s.kind for s in found.get(name, [])] == ["type_alias"], name
    # An old-style typedef's return type comes before its name.
    assert "p" not in found and "R" not in found
    ids = {found[n][0].stable_id for n in ("F", "G", "L", "Hp")}
    assert None not in ids and len(ids) == 4
    assert found["F"][0].span.start_line == 27


def test_a_call_in_an_operator_body_has_the_operator_as_caller(tmp_path: Path) -> None:
    # (Dart reads calls in expression statements only: ``=> helper()`` gives
    # no edge from a method either.)
    result = _analyze(tmp_path / "r", _NEW)
    index = next(s for s in result.symbols if s.name == "P.operator []")
    helper = next(s for s in result.symbols if s.name == "helper")
    assert any(
        e.src == index.id and e.dst == helper.id and e.edge_type == "calls"
        for e in result.edges
    )


def test_the_symbols_emitted_before_keep_their_ids(tmp_path: Path) -> None:
    old = _by_name(_symbols(tmp_path / "o", _OLD))
    new = _by_name(_symbols(tmp_path / "n", _NEW))
    assert set(old) == {"P", "P.x", "P.P", "P.P.ext", "P.sm", "A", "A.run", "helper"}
    for name, (sym,) in old.items():
        assert [s.stable_id for s in new[name]] == [sym.stable_id], name
