# SPDX-License-Identifier: AGPL-3.0-or-later
"""WI-hirol: every route by which a C++ call-family edge is bound states its mark.

``Edge.resolved_by`` names what scoped the choice of the target
(:mod:`hypergumbo_core.resolved_by`). One fixture tree holds one caller per
route; each test finds that caller's edge (it must exist) and pins the value.
Since ADR-0064 the analyzer binds only its own class's member that its file
defines (``own_type``) and REPORTS every other call; the shared linkers bind
the rest through the file's import table and the caller's declared name, so
the fixture is mapped whole (``run_behavior_map``):

- a bare call to a function the caller's namespaces declare: ``same_module``;
- ``init()`` / ``this->init()`` on the caller's own class: ``own_type``
  (this file's member, the analyzer; another file's, the hierarchy walk);
- ``ns::f()`` / ``Tool::helper()``, a call that names its owner:
  ``qualified``;
- a receiver whose declaration names its class (a local, a field chain):
  ``receiver_type``;
- ``instantiates``: what scoped the class (``std::make_unique<Box::Nested>``
  names its owner: ``qualified``; a bare type name: ``same_module``). No
  edge goes to a constructor (the shared linkers choose none).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core.cli import run_behavior_map

_FILES = {
    'src/a.cpp': (
        '#include <memory>\n'
        '#include "far.h"\n'
        '\n'
        'namespace ns {\n'
        'void helper_ns() {}\n'
        '}\n'
        '\n'
        'class Widget {\n'
        'public:\n'
        '    Widget() {}\n'
        '    Widget(int x) {}\n'
        '    void draw() {}\n'
        '};\n'
        '\n'
        'class Inner {\n'
        'public:\n'
        '    void run() {}\n'
        '};\n'
        '\n'
        'class Outer {\n'
        'public:\n'
        '    Inner inner;\n'
        '    void go() { this->inner.run(); }\n'
        '};\n'
        '\n'
        'class Parser {\n'
        'public:\n'
        '    void init() {}\n'
        '    void bare_own() { init(); }\n'
        '    void this_own() { this->init(); }\n'
        '    void bare_own_far() { setup_far(); }\n'
        '};\n'
        '\n'
        'void free_local() {}\n'
        'void call_free_local() { free_local(); }\n'
        'void call_ns_local() { ns::helper_ns(); }\n'
        'void call_far() { far_function(); }\n'
        'void call_ns_far() { farns::far_ns_fn(); }\n'
        'void call_declared() { Widget w; w.draw(); }\n'
        'void call_field_chain(Outer o) { o.inner.run(); }\n'
        'void take(void (*cb)()) {}\n'
        'void call_cb() { take(far_function); }\n'
        'void new_local() { Widget* w = new Widget(1); }\n'
        'void new_far() { Far* f = new Far(); }\n'
        'void make_qualified() { auto t = std::make_unique<farns::Thing>(); }\n'
        'void stack_local() { Widget w(1); }\n'
        'void stack_far() { Far f; }\n'
        'void literal_local() { auto w = Widget{1}; }\n'
        'class Box {\n'
        'public:\n'
        '    class Nested;\n'
        '};\n'
        'class Box::Nested {\n'
        'public:\n'
        '    Nested() {}\n'
        '};\n'
        'void make_nested() { auto n = std::make_unique<Box::Nested>(); }\n'
        'void make_plain() { auto n = std::make_unique<Inner>(); }\n'
        'class Tool {\n'
        'public:\n'
        '    static void helper() {}\n'
        '};\n'
        'void call_static_local() { Tool::helper(); }\n'
        'void call_static_far() { Gadget::reset(); }\n'
    ),
    'src/far.cpp': (
        '#include "far.h"\n'
        'void far_function() {}\n'
        'namespace farns {\n'
        'void far_ns_fn() {}\n'
        'class Thing { public: Thing() {} };\n'
        '}\n'
        'class Far { public: Far() {} };\n'
        'void Parser::setup_far() {}\n'
        'class Gadget { public: static void reset() {} };\n'
        'class Other { public: static void reset() {} void setup_far() {} };\n'
    ),
    'src/far.h': (
        'void far_function();\n'
    ),
}


def _map(repo: Path) -> dict:
    out = repo.parent / f"{repo.name}.map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


@pytest.fixture(scope="module")
def analysis(tmp_path_factory: pytest.TempPathFactory):
    repo = tmp_path_factory.mktemp("cpp_mark") / "proj"
    for rel, text in _FILES.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return _map(repo)


def _edge(analysis, caller: str, callee: str, edge_type: str):
    """The one resolved edge of ``edge_type`` from ``caller`` to ``callee``."""
    names = {n["id"]: n["name"] for n in analysis["nodes"]}
    found = [
        e for e in analysis["edges"]
        if e["type"] == edge_type and e.get("is_resolved")
        and names.get(e["src"]) == caller and names.get(e["dst"]) == callee
    ]
    assert len(found) == 1, (caller, callee, [
        (e["type"], e["dst"], e.get("is_resolved")) for e in analysis["edges"]
        if names.get(e["src"]) == caller
    ])
    return found[0]


@pytest.mark.parametrize(("caller", "callee", "mark"), [
    ("call_free_local", "free_local", "same_module"),
    ("call_ns_local", "helper_ns", "qualified"),
    ("Parser::bare_own", "Parser::init", "own_type"),
    ("Parser::this_own", "Parser::init", "own_type"),
    ("Parser::bare_own_far", "Parser::setup_far", "own_type"),
    ("call_static_local", "Tool::helper", "qualified"),
    ("call_static_far", "Gadget::reset", "qualified"),
    ("call_far", "far_function", "same_module"),
    ("call_ns_far", "far_ns_fn", "qualified"),
    ("call_declared", "Widget::draw", "receiver_type"),
    ("Outer::go", "Inner::run", "receiver_type"),
    ("call_cb", "far_function", "same_module"),
])
def test_call_route_states_its_mark(analysis, caller, callee, mark) -> None:
    edge = _edge(analysis, caller, callee, "calls")
    assert edge["meta"]["resolved_by"] == mark


@pytest.mark.parametrize(("caller", "callee", "mark"), [
    ("new_local", "Widget", "same_module"),
    ("new_far", "Far", "same_module"),
    ("make_plain", "Inner", "same_module"),
    ("make_qualified", "Thing", "qualified"),
    ("stack_local", "Widget", "same_module"),
    ("stack_far", "Far", "same_module"),
    ("literal_local", "Widget", "same_module"),
])
def test_instantiates_route_states_its_mark(analysis, caller, callee, mark) -> None:
    edge = _edge(analysis, caller, callee, "instantiates")
    assert edge["meta"]["resolved_by"] == mark


def test_a_type_declared_twice_is_one_type(analysis) -> None:
    """``class Nested;`` in ``Box`` and ``class Box::Nested { .. }`` declare
    one type, ``Box::Nested``. The forward declaration mints no symbol
    (WI-rosog), so the shared lookup binds the definition."""
    nodes = {n["id"]: n for n in analysis["nodes"]}
    assert not [n for n in analysis["nodes"] if n["name"] == "Nested"]
    edge = _edge(analysis, "make_nested", "Box::Nested", "instantiates")
    assert nodes[edge["dst"]]["qualified_name"] == "Box::Nested"
    assert edge["meta"]["resolved_by"] == "qualified"


def test_a_class_the_file_table_holds_is_same_file(tmp_path) -> None:
    """``Plain p;`` of a class with no constructor, in the caller's own
    (global) namespace: the class the caller's scope sees."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "p.cpp").write_text(
        "class Plain { public: int x; };\nvoid f() { Plain p; }\n",
    )
    edge = _edge(_map(repo), "f", "Plain", "instantiates")
    assert edge["meta"]["resolved_by"] == "same_module"
