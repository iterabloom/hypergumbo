# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""cpp: a member the language runs by itself carries ``meta["runs_with_type"]``.

C++ runs a destructor when a value is destroyed, an operator member for an
operator expression on a value (``a == b``, ``a = b``, ``f(x)``, ``v[i]``,
``out << v``, ``new C``), and a conversion function for a conversion
(``if (c)``, ``T t = c``). No call expression names any of them, so no
``calls`` edge lands on them. The analyzer records the fact from the
grammar's name leaf (``destructor_name`` -> ``destructor``,
``operator_name`` -> ``operator``, ``operator_cast`` -> ``conversion``) on a
symbol of kind ``method``; the dead-code reader's hop reads it.

What does not carry it: a constructor (the construction hop reaches it), an
ordinary method, a member deleted with ``= delete`` (it never runs), a free
operator function (no owner type), and a ``friend`` operator defined in the
class body (a free function too).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.cpp import analyze_cpp

KEY = "runs_with_type"

IN_CLASS = """\
struct C {
  C() {}
  C(const C&) = default;
  C& operator=(const C&) = delete;
  C& operator=(C&&) = default;
  ~C() {}
  void reset() {}
  operator bool() const { return true; }
  template <class T> operator T() const { return T(); }
  int operator()(int x) const { return x; }
  int operator[](int i) const { return i; }
  bool operator==(const C&) const { return true; }
  static void* operator new(unsigned long n) { return nullptr; }
  friend bool operator!=(const C&, const C&) { return false; }
  int v;
};
"""

OUT_OF_CLASS = """\
namespace ns {
struct D { D(); ~D(); bool operator==(const D&) const; operator int() const;
  D& operator<<(int); };
D::D() {}
D::~D() {}
bool D::operator==(const D&) const { return true; }
D::operator int() const { return 0; }
D& D::operator<<(int) { return *this; }
}
ns::D::~D() {}
"""

TEMPLATE = """\
template <class T> struct B {
  ~B() {}
  bool operator==(const B&) const { return true; }
  void f() {}
};
template <class T> bool B<T>::operator<(const B<T>&) const { return true; }
template <class T> B<T>::~B() {}
"""

FREE = """\
struct E {};
bool operator==(const E&, const E&) { return true; }
int helper(int x) { return x; }
"""


def _symbols(tmp_path: Path, text: str) -> dict[tuple[str, int], Any]:
    (tmp_path / "a.cpp").write_text(text)
    return {
        (s.name, s.span.start_line): s for s in analyze_cpp(tmp_path).symbols
        if s.kind in ("method", "function")
    }


def _value(symbols: dict[tuple[str, int], Any], name: str, line: int) -> Any:
    sym = symbols[(name, line)]  # reach: the symbol is emitted
    return (sym.meta or {}).get(KEY)


@pytest.mark.parametrize(("name", "line", "kind", "value"), [
    ("C::~C", 6, "method", "destructor"),
    ("C::operator=", 5, "method", "operator"),
    ("C::operator bool", 8, "method", "conversion"),
    ("C::operator T", 9, "method", "conversion"),
    ("C::operator()", 10, "method", "operator"),
    ("C::operator[]", 11, "method", "operator"),
    ("C::operator==", 12, "method", "operator"),
    ("C::operator new", 13, "method", "operator"),
])
def test_in_class_members_the_language_runs(
    tmp_path: Path, name: str, line: int, kind: str, value: str,
) -> None:
    symbols = _symbols(tmp_path, IN_CLASS)
    assert symbols[(name, line)].kind == kind
    assert _value(symbols, name, line) == value


@pytest.mark.parametrize(("name", "line", "kind"), [
    ("C::C", 2, "method"),           # a constructor
    ("C::C", 3, "method"),           # a defaulted copy constructor
    ("C::operator=", 4, "method"),   # deleted: it never runs
    ("C::reset", 7, "method"),       # an ordinary method
    ("operator!=", 14, "function"),  # a friend defined in the body is free
])
def test_in_class_members_without_the_fact(
    tmp_path: Path, name: str, line: int, kind: str,
) -> None:
    symbols = _symbols(tmp_path, IN_CLASS)
    assert symbols[(name, line)].kind == kind
    assert _value(symbols, name, line) is None


@pytest.mark.parametrize(("name", "line", "value"), [
    ("D::D", 4, None),
    ("D::~D", 5, "destructor"),
    ("D::operator==", 6, "operator"),
    ("D::operator int", 7, "conversion"),
    ("D::operator<<", 8, "operator"),
    ("ns::D::~D", 10, "destructor"),
])
def test_out_of_class_definitions(
    tmp_path: Path, name: str, line: int, value: str | None,
) -> None:
    symbols = _symbols(tmp_path, OUT_OF_CLASS)
    assert symbols[(name, line)].kind == "method"
    assert _value(symbols, name, line) == value


def test_declarations_without_a_body_emit_no_symbol(tmp_path: Path) -> None:
    """``~D();``, ``bool operator==(const D&) const;`` and ``operator int()
    const;`` in the class body declare members whose definitions stand
    elsewhere; the analyzer emits a symbol for the definition only, so the
    fact sits on the definition."""
    symbols = _symbols(tmp_path, OUT_OF_CLASS)
    assert {line for (_, line) in symbols} == {4, 5, 6, 7, 8, 10}


@pytest.mark.parametrize(("name", "line", "value"), [
    ("B::~B", 2, "destructor"),
    ("B::operator==", 3, "operator"),
    ("B::f", 4, None),
    ("B::operator<", 6, "operator"),
    ("B::~B", 7, "destructor"),
])
def test_template_class_members(
    tmp_path: Path, name: str, line: int, value: str | None,
) -> None:
    symbols = _symbols(tmp_path, TEMPLATE)
    assert symbols[(name, line)].kind == "method"
    assert _value(symbols, name, line) == value


def test_a_free_operator_and_a_function_have_no_owner_and_no_fact(tmp_path: Path) -> None:
    symbols = _symbols(tmp_path, FREE)
    assert symbols[("operator==", 2)].kind == "function"
    assert _value(symbols, "operator==", 2) is None
    assert _value(symbols, "helper", 3) is None


def test_a_pure_virtual_destructor_carries_the_fact(tmp_path: Path) -> None:
    """``virtual ~I() = 0;`` is a ``function_definition`` with a
    ``pure_virtual_clause`` in the grammar, and a method symbol."""
    symbols = _symbols(tmp_path, "struct I { virtual ~I() = 0; virtual void g() {} };\n")
    assert _value(symbols, "I::~I", 1) == "destructor"
    assert _value(symbols, "I::g", 1) is None


def test_a_constructed_type_contains_its_language_run_members(tmp_path: Path) -> None:
    """The edges the dead-code hop starts from: ``use`` constructs ``C``
    (``instantiates``), and ``C`` ``contains`` its destructor and operator,
    which carry the fact."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.cpp").write_text(
        "struct C { ~C() {} bool operator==(const C&) const { return true; } };\n"
        "void use() { C c; }\n",
    )
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    [cls] = [i for i, n in nodes.items() if n["name"] == "C" and n["kind"] == "struct"]
    constructed = {e["dst"] for e in data["edges"] if e["type"] == "instantiates"}
    assert cls in constructed
    held = {
        nodes[e["dst"]]["name"]: (nodes[e["dst"]].get("meta") or {}).get(KEY)
        for e in data["edges"]
        if e["type"] == "contains" and e["src"] == cls and e["dst"] in nodes
    }
    assert held == {"C::~C": "destructor", "C::operator==": "operator"}
