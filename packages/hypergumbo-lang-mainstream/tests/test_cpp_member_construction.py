# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""cpp: a constructor constructs its bases and its members (WI-rosog).

Before a C++ constructor's body runs, each direct base class and each data
member that is an object (not a pointer, a reference, an array or a
``static``) is constructed: with the arguments the member-initializer list
gives it (``: Base(x), m_(y)``), with a braced default member initializer
(``Member q{1, 2};``), or else by its default constructor. A class that
declares no constructor has an implicit one that does the same. The analyzer
reports each of these constructions as the ``instantiates`` stub a
declaration ``T x;`` gets, drawn from the constructor (from the class, for
the implicit one), so the construction hop of ``hypergumbo_core.construction``
reaches the base's and the member's constructors.

Reduced from the probe of the v21 closure re-run: ``Base()``, ``Member()``,
``Derived : Base { Member m; }``, ``main`` constructs ``Derived``, and
``dead-code-maybe`` listed ``Base::Base`` and ``Member::Member``.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe, run_behavior_map
from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _map(tmp_path: Path, files: dict[str, str]) -> tuple[Path, dict[str, Any]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in files.items():
        (repo / name).write_text(text)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return out, json.loads(out.read_text())


def _dead(out: Path, capsys: pytest.CaptureFixture[str]) -> set[str]:
    capsys.readouterr()
    args = argparse.Namespace(
        path=str(out.parent / "repo"), input=str(out), format="json",
        seeds="entrypoints", min_confidence=0.0,
    )
    assert cmd_dead_code_maybe(args) == 0
    return {c["name"] for c in json.loads(capsys.readouterr().out)["dead_candidates"]}


def _stubs(repo: Path) -> list[tuple[str, str, Any, int]]:
    """(caller name, constructed type as written, argument_count, line) of each
    unresolved ``instantiates`` stub of the analyzer."""
    result = analyze_cpp(repo)
    names = {s.id: s.name for s in result.symbols}
    return sorted(
        (names[e.src], e.dst.split(":")[-2], (e.meta or {}).get("argument_count"), e.line)
        for e in result.edges
        if e.edge_type == "instantiates" and not e.is_resolved and e.src in names
    )


def _write(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "src"
    repo.mkdir()
    for name, text in files.items():
        (repo / name).write_text(text)
    return repo


PROBE = """\
struct Base { Base() { x = 1; } int x; };
struct Member { Member() { y = 2; } int y; };
struct Derived : Base { Derived() { z = 3; } Member m; int z; int get() { return z; } };
struct Unused { Unused() {} };
int main() { Derived d; return d.get(); }
"""


def test_the_probe_reaches_the_base_and_member_constructors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    out, bm = _map(tmp_path, {"main.cpp": PROBE})
    names = {n["name"] for n in bm["nodes"]}
    assert {"Base::Base", "Member::Member", "Derived::Derived", "Unused::Unused"} <= names
    dead = _dead(out, capsys)
    assert "Base::Base" not in dead
    assert "Member::Member" not in dead
    assert "Derived::Derived" not in dead
    # Control: a constructor of a class nothing constructs stays a candidate.
    assert "Unused::Unused" in dead
    by_id = {n["id"]: n["name"] for n in bm["nodes"]}
    constructed = {
        (e["type"], by_id.get(e["dst"]), (e.get("meta") or {}).get("call_construct"))
        for e in bm["edges"]
        if e["type"] in ("instantiates", "calls") and by_id.get(e["src"]) == "Derived::Derived"
    }
    # Each class, and a marked ``calls`` to the one constructor of each that
    # takes no argument.
    assert {(t, n) for t, n, _ in constructed} == {
        ("instantiates", "Base"), ("instantiates", "Member"),
        ("calls", "Base::Base"), ("calls", "Member::Member"),
    }
    assert {c for t, _, c in constructed if t == "calls"} == {"constructor"}


def test_only_object_members_are_constructed(tmp_path: Path) -> None:
    repo = _write(tmp_path, {"a.cpp": """\
struct M { M() {} };
struct N { N() {} };
struct P { P() {} };
struct Q { Q() {} };
struct D {
  D() {}
  M obj;
  M obj2;
  std::string name;
  P *ptr;
  P &ref;
  P arr[2];
  static P shared;
  int n;
  const N fixed;
  Q copied = Q();
};
"""})
    stubs = [s for s in _stubs(repo) if s[0] == "D::D"]
    # ``obj`` and ``fixed`` are objects the constructor default-constructs;
    # the pointer, reference, array and static member are not constructed by
    # it, and ``copied``'s initializer is a call of its own.
    assert stubs == [("D::D", "M", 0, 6), ("D::D", "N", 0, 6)]
    assert _p_and_q_untouched(repo)


def _p_and_q_untouched(repo: Path) -> bool:
    """Control: no constructor draws a construction of P; Q's is the
    initializer's own call, from the file, not from ``D::D``."""
    stubs = _stubs(repo)
    return not [s for s in stubs if s[1] == "P"] and all(
        s[0] != "D::D" for s in stubs if s[1] == "Q"
    )


def test_the_initializer_list_gives_the_arguments(tmp_path: Path) -> None:
    repo = _write(tmp_path, {"a.cpp": """\
struct B { B(int) {} B() {} };
struct M { M(int, int) {} M() {} };
struct D : B {
  D(int x)
      : B(x),
        m_(x, x),
        p_(nullptr) {}
  D() {}
  M m_;
  M *p_;
  M q_{1, 2};
};
"""})
    by_ctor: dict[int, list[tuple[str, Any]]] = {}
    for caller, written, count, line in _stubs(repo):
        if caller == "D::D":
            by_ctor.setdefault(line, []).append((written, count))
    # The explicit base and member at their own lines, with their counts;
    # the base is not constructed a second time by default.
    assert by_ctor[5] == [("B", 1)]
    assert by_ctor[6] == [("M", 2)]
    # ``q_`` is not in the list: its braced default member initializer.
    assert by_ctor[4] == [("M", 2)]
    # The second constructor: the base and both object members by default
    # (``q_`` by its default member initializer), none for the pointer.
    assert sorted(by_ctor[8]) == [("B", 0), ("M", 0), ("M", 2)]


def test_a_delegating_constructor_constructs_its_own_class_only(tmp_path: Path) -> None:
    repo = _write(tmp_path, {"a.cpp": """\
struct B { B() {} };
struct M { M() {} };
struct D : B {
  D(int) {}
  D() : D(1) {}
  M m;
};
"""})
    stubs = [s for s in _stubs(repo) if s[0] == "D::D"]
    assert ("D::D", "D", 1, 5) in stubs
    assert [s for s in stubs if s[3] == 5] == [("D::D", "D", 1, 5)]
    assert sorted(s[1] for s in stubs if s[3] == 4) == ["B", "M"]


def test_a_deleted_constructor_constructs_nothing(tmp_path: Path) -> None:
    repo = _write(tmp_path, {"a.cpp": """\
struct M { M() {} };
struct D {
  D() = default;
  D(const D &) = delete;
  M m;
};
"""})
    stubs = [s for s in _stubs(repo) if s[0] == "D::D"]
    # The defaulted constructor constructs ``m``; the deleted one does not run.
    assert stubs == [("D::D", "M", 0, 3)]


def test_a_class_without_a_constructor_constructs_through_its_implicit_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    out, bm = _map(tmp_path, {"main.cpp": """\
struct Base { Base() {} };
struct Member { Member() {} };
struct Agg : Base { Member m; Member *p; int get() { return 0; } };
struct Untouched { Member m; };
int main() { Agg a; return a.get(); }
"""})
    by_id = {n["id"]: n["name"] for n in bm["nodes"]}
    constructed = {
        (by_id.get(e["src"]), by_id.get(e["dst"])) for e in bm["edges"]
        if e["type"] == "instantiates" and e.get("is_resolved")
    }
    assert ("Agg", "Base") in constructed
    assert ("Agg", "Member") in constructed
    dead = _dead(out, capsys)
    assert "Base::Base" not in dead
    assert "Member::Member" not in dead


def test_a_class_with_a_constructor_draws_no_implicit_one(tmp_path: Path) -> None:
    repo = _write(tmp_path, {"a.h": """\
struct M { M() {} };
struct D {
  D(int);
  M m;
};
""", "a.cpp": """\
#include "a.h"
D::D(int v) {}
"""})
    stubs = _stubs(repo)
    # The out-of-class definition constructs the member the header declares;
    # the class, which declares a constructor, draws nothing itself.
    assert ("D::D", "M", 0, 2) in stubs
    assert not [s for s in stubs if s[0] == "D"]


def test_a_defaulted_copy_constructor_copies_each_part(tmp_path: Path) -> None:
    repo = _write(tmp_path, {"a.cpp": """\
struct B { B() {} };
struct M { M() {} };
struct D : B {
  D(int) {}
  D(const D &) = default;
  M m;
};
"""})
    stubs = [s for s in _stubs(repo) if s[0] == "D::D" and s[3] == 5]
    assert stubs == [("D::D", "B", 1, 5), ("D::D", "M", 1, 5)]


def test_initializers_it_cannot_place_construct_nothing(tmp_path: Path) -> None:
    repo = _write(tmp_path, {"a.cpp": """\
template <class T> struct TB { TB(int) {} };
struct M { M() {} };
struct D : TB<int> {
  D()
      : TB<int>(1), /* the template base is not among the bases read */
        m(2) {}
  M m;
};
"""})
    stubs = [s for s in _stubs(repo) if s[0] == "D::D"]
    # ``TB<int>`` is no base the class's clause lists as a plain name, so the
    # initializer is not placed; the comment is not an initializer.
    assert stubs == [("D::D", "M", 1, 6)]


def test_two_definitions_of_one_class_that_disagree_are_not_used(tmp_path: Path) -> None:
    repo = _write(tmp_path, {"one.h": """\
struct M { M() {} };
struct N { N() {} };
struct D { D(); M m; };
""", "two.h": """\
struct D { D(); N n; };
""", "d.cpp": """\
#include "one.h"
D::D() {}
"""})
    # Which ``D`` the definition belongs to is not known: no construction.
    assert not [s for s in _stubs(repo) if s[0] == "D::D"]
