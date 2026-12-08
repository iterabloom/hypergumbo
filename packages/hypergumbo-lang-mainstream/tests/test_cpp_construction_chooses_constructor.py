# SPDX-License-Identifier: AGPL-3.0-or-later
"""cpp: a construction reaches the constructor its argument count admits.

The analyzer reports a construction as an ``instantiates`` stub naming the
type, with the number of arguments written. The inherited-calls linker binds
it to the class and, when exactly one declared constructor can take that
count, draws a ``calls`` edge straight to it from the same caller at the same
line, marked ``call_construct="constructor"``
(``hypergumbo_core.construction``); no ``instantiates`` edge lands on a
constructor. A constructor no construction's count
admits is then a dead-code candidate, where before every constructor of a
constructed class was reached.

Run through ``run_behavior_map``: the analyzer, every linker, the fold and
the dead-code walk, as a survey runs them.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe, run_behavior_map
from hypergumbo_core.symbol_kinds import is_initializer

HEADER = """\
#pragma once
class A {
public:
    A();
    A(int a, int b);
    A(const char *name, int a = 0);
    int get();
};
"""
DEFINITIONS = """\
#include "a.h"
A::A() {}
A::A(int a, int b) {}
A::A(const char *name, int a) {}
int A::get() { return 0; }
"""


def _map(tmp_path: Path, files: dict[str, str]) -> tuple[Path, dict[str, Any]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in files.items():
        (repo / name).write_text(text)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return out, json.loads(out.read_text())


def _dead_lines(out: Path, capsys: pytest.CaptureFixture[str]) -> set[tuple[str, int]]:
    """(name, declaration line) of every dead-code candidate."""
    capsys.readouterr()
    args = argparse.Namespace(
        path=str(out.parent / "repo"), input=str(out), format="json",
        seeds="entrypoints", min_confidence=0.0,
    )
    assert cmd_dead_code_maybe(args) == 0
    return {
        (c["name"], c["span"]["start_line"])
        for c in json.loads(capsys.readouterr().out)["dead_candidates"]
    }


def _constructions(data: dict[str, Any]) -> set[tuple[str, int, str, int]]:
    """(caller, line, target name, target's declaration line) of every resolved
    construction edge: an ``instantiates`` edge to the type, or the ``calls``
    edge marked ``call_construct="constructor"`` to the constructor chosen.
    The shape is asserted on the way: no ``instantiates`` edge lands on a
    constructor, and every marked ``calls`` edge does."""
    nodes = {n["id"]: n for n in data["nodes"]}
    found = set()
    for edge in data["edges"]:
        target = nodes.get(edge["dst"])
        marked = (edge.get("meta") or {}).get("call_construct") == "constructor"
        if target is None or not (
            edge["type"] == "instantiates" or (edge["type"] == "calls" and marked)
        ):
            continue
        initializer = is_initializer(target["kind"], target["name"], target["language"])
        assert initializer == (edge["type"] == "calls"), edge
        for line in (edge.get("meta") or {}).get("call_lines") or [edge["line"]]:
            found.add((
                nodes[edge["src"]]["name"], line, target["name"], target["span"]["start_line"],
            ))
    return found


def test_a_constructor_no_construction_can_call_is_a_candidate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """``D d;`` constructs its member ``C c`` with no argument: ``C()`` runs
    and ``C(int, int)`` does not."""
    out, data = _map(tmp_path, {"a.cpp": (
        "struct C {\n"
        "    C() {}\n"
        "    C(int a, int b) {}\n"
        "    int get() { return 0; }\n"
        "};\n"
        "struct D { C c; };\n"
        "int main() { D d; return d.c.get(); }\n"
    )})
    assert ("D", 6, "C::C", 2) in _constructions(data)
    assert ("D", 6, "C::C", 3) not in _constructions(data)
    dead = _dead_lines(out, capsys)
    assert ("C::C", 3) in dead
    assert ("C::C", 2) not in dead


def test_each_site_reaches_its_own_constructor_across_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Constructors declared in a header and defined out of class. A default
    written on the declaration counts (``B z("n", 1)`` takes ``B(const char*,
    int, int = 0)``); two sites in one function each reach their own."""
    out, data = _map(tmp_path, {
        "b.h": (
            "#pragma once\n"
            "class B {\n"
            "public:\n"
            "    B();\n"
            "    B(int a, int b, int c, int d);\n"
            "    B(const char *name, int a, int b = 0);\n"
            "    int get();\n"
            "};\n"
        ),
        "b.cpp": (
            '#include "b.h"\n'
            "B::B() {}\n"
            "B::B(int a, int b, int c, int d) {}\n"
            "B::B(const char *name, int a, int b) {}\n"
            "int B::get() { return 0; }\n"
        ),
        "main.cpp": (
            '#include "b.h"\n'
            "int main() {\n"
            "    B y;\n"
            '    B z("n", 1);\n'
            "    return y.get() + z.get();\n"
            "}\n"
        ),
    })
    sites = _constructions(data)
    assert {("main", 3, "B", 2), ("main", 4, "B", 2)} <= sites
    assert {("main", 3, "B::B", 2), ("main", 4, "B::B", 4)} <= sites
    assert ("main", 3, "B::B", 4) not in sites and ("main", 4, "B::B", 2) not in sites
    dead = _dead_lines(out, capsys)
    assert ("B::B", 3) in dead  # B(int, int, int, int): no site passes four
    assert ("B::B", 2) not in dead and ("B::B", 4) not in dead


def test_one_argument_may_be_a_copy_and_chooses_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """``features(features)`` in a member-initializer list copies a ``Flags``:
    the implicit copy constructor runs, not ``Flags(unsigned)``. One argument
    therefore chooses no constructor, and the construction reaches them all."""
    out, data = _map(tmp_path, {"a.cpp": (
        "struct Flags {\n"
        "    Flags() {}\n"
        "    Flags(unsigned bits) {}\n"
        "};\n"
        "struct Pass {\n"
        "    Flags features;\n"
        "    explicit Pass(Flags features) : features(features) {}\n"
        "};\n"
        "int main() {\n"
        "    Flags f;\n"
        "    Pass p(f);\n"
        "    return 0;\n"
        "}\n"
    )})
    sites = _constructions(data)
    assert ("Pass::Pass", 7, "Flags", 1) in sites
    assert not [s for s in sites if s[:2] == ("Pass::Pass", 7) and s[2] == "Flags::Flags"]
    assert ("main", 10, "Flags::Flags", 2) in sites
    assert not {name for name, _line in _dead_lines(out, capsys)} & {"Flags::Flags"}


def test_a_count_two_constructors_take_reaches_them_all(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """``A x(1, 2)``: ``A(int, int)`` and ``A(const char*, int = 0)`` both take
    two arguments, and argument types are not read. No constructor is chosen
    and none is called dead."""
    out, data = _map(tmp_path, {"a.h": HEADER, "a.cpp": DEFINITIONS, "main.cpp": (
        '#include "a.h"\n'
        "int main() {\n"
        "    A x(1, 2);\n"
        "    return x.get();\n"
        "}\n"
    )})
    sites = _constructions(data)
    assert ("main", 3, "A", 2) in sites
    assert not [site for site in sites if site[2] == "A::A"]
    assert not {name for name, _line in _dead_lines(out, capsys)} & {"A::A"}


def test_new_and_make_unique_choose_too(tmp_path: Path) -> None:
    _out, data = _map(tmp_path, {"a.cpp": (
        "#include <memory>\n"
        "struct A {\n"
        "    A() {}\n"
        "    A(int a, int b, int c) {}\n"
        "    int get() { return 0; }\n"
        "};\n"
        "int heap() {\n"
        "    A *p = new A();\n"
        "    return p->get();\n"
        "}\n"
        "int owned() {\n"
        "    auto p = std::make_unique<A>(1, 2, 3);\n"
        "    return p->get();\n"
        "}\n"
    )})
    sites = _constructions(data)
    assert ("heap", 8, "A::A", 3) in sites
    assert ("owned", 12, "A::A", 4) in sites
