# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/change_reach.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code.py
"""The links a change travels along, the roles of test code, and the walk over them.

The maps here are written by hand, a node or an edge a line, so each test shows
the one fact its rule reads.
"""
from __future__ import annotations

from typing import Any

import pytest

from hypergumbo_core import cli
from hypergumbo_core.change_reach import (
    MARK_TIES_CALL,
    REACHABILITY_EDGE_TYPES,
    Step,
    change_steps,
    nearest,
    open_constructions,
    roles_of_test_code,
    runs_when_constructed,
)
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.ranking import compute_transitive_test_coverage
from hypergumbo_core.resolved_by import RESOLVED_BY_VALUES
from hypergumbo_core.slice import SliceQuery, slice_graph

Row = dict[str, Any]


def _node(
    name: str, path: str = "app.py", line: int = 1, *, kind: str = "function",
    language: str | None = "python", mark: str | None = None, **more: Any,
) -> Row:
    meta = {"concepts": [{"concept": mark}]} if mark else {}
    return {
        "id": name, "name": name.split("@")[0], "kind": kind, "language": language,
        "path": path, "span": {"start_line": line, "end_line": line}, "meta": meta, **more,
    }


def _edge(
    src: str, dst: str, kind: str = "calls", line: int | None = 1, *,
    by: str | None = None, resolved: bool = True, **meta: Any,
) -> Row:
    if by:
        meta["resolved_by"] = by
    return {
        "id": f"{src}-{kind}-{dst}-{line}", "src": src, "dst": dst, "type": kind,
        "line": line, "is_resolved": resolved, "meta": meta,
    }


def _links(nodes: list[Row], edges: list[Row]) -> dict[tuple[str, str], Step]:
    return {(step.src, step.dst): step for step in change_steps(nodes, edges)}


def test_the_edge_types_are_one_object_with_dead_code_maybe() -> None:
    assert cli._REACHABILITY_EDGE_TYPES is REACHABILITY_EDGE_TYPES


def test_every_way_a_target_is_chosen_is_placed() -> None:
    """A value nobody placed would read as inferred without a word."""
    assert set(MARK_TIES_CALL) == set(RESOLVED_BY_VALUES)


NODES = [
    _node("a"), _node("b"), _node("C", kind="class"), _node("app.py", kind="file"),
    _node("v", kind="variable"), _node("out", kind="external_symbol"),
]


@pytest.mark.parametrize("kind", ["calls", "dispatches_to", "wraps", "references", "decorated_by"])
def test_a_use_of_a_function_is_a_link(kind: str) -> None:
    link = _links(NODES, [_edge("a", "b", kind, 7)])["a", "b"]
    assert (link.relation, link.line, link.edge_id) == (kind, 7, f"a-{kind}-b-7")


@pytest.mark.parametrize("kind", [
    "imports", "extends", "contains", "uses", "overrides", "implements", "module_attr_ref",
])
def test_an_import_or_an_inheritance_is_no_link(kind: str) -> None:
    assert _links(NODES, [_edge("a", "b", kind)]) == {}


def test_a_grpc_implementation_is_a_link() -> None:
    link = _links(NODES, [_edge("a", "b", "implements", protocol="grpc")])["a", "b"]
    assert not link.declared


def test_what_is_no_link() -> None:
    edges = [
        _edge("a", "out", resolved=False),  # not tied to a target
        _edge("a", "a"),  # recursion
        _edge("a", "gone"),  # an end the map does not hold
        _edge("gone", "a"),
        _edge("a", "v", "references"),  # a value, not a function
        _edge("a", "gone", "references"),
    ]
    assert _links(NODES, edges) == {}


def test_a_file_that_lists_a_function_does_not_run_it() -> None:
    """``module.exports = { b }`` holds ``b``; ``b()`` at module level runs it,
    and a function that holds ``b`` may hand it on."""
    assert _links(NODES, [_edge("app.py", "b", "references"), _edge("C", "b", "references")]) == {}
    assert set(_links(NODES, [_edge("app.py", "b"), _edge("a", "b", "references")])) == {
        ("app.py", "b"), ("a", "b"),
    }


def test_a_type_dispatches_to_nothing() -> None:
    """Rust maps draw a trait onto a function its implementor has of its own."""
    assert _links(NODES, [_edge("C", "b", "dispatches_to")]) == {}


@pytest.mark.parametrize("held", ["references", "decorated_by"])
def test_a_backends_call_where_the_function_is_only_held_is_no_call(held: str) -> None:
    """scip-python reports every occurrence of a function as a call of it."""
    def seen(line: int, *lines: int) -> Row:
        more = {"call_lines": [line, *lines]} if lines else {}
        return _edge("a", "b", line=line, by="semantic_backend",
                     evidence_type="scip_occurrence_ref", **more)

    exact = _edge("a", "b", held, 7)
    for edges in ([seen(7), exact], [exact, seen(7)]):
        link = _links(NODES, edges)["a", "b"]
        assert (link.relation, link.declared) == (held, False)
    # An occurrence on another line is a call.
    for call in (seen(9), seen(7, 9)):
        link = _links(NODES, [call, exact])["a", "b"]
        assert (link.relation, link.line, link.declared) == ("calls", 9, True)
    # What another producer read as a call stays one.
    assert _links(NODES, [_edge("a", "b", line=7, by="import"), exact])["a", "b"].declared


@pytest.mark.parametrize(("edge", "declared", "marks"), [
    (_edge("a", "b", by="import"), True, ("import",)),
    (_edge("a", "b", by="same_file"), False, ("same_file",)),
    (_edge("a", "b"), False, ()),
    # Call sites that disagree: one that ties the call is enough.
    (_edge("a", "b", resolved_by_values=["same_file", None, "semantic_backend"]), True,
     ("same_file", "semantic_backend")),
    # The mark of a call says nothing of a dispatch.
    (_edge("a", "b", "dispatches_to", by="import"), False, ("import",)),
])
def test_a_link_is_declared_when_a_rule_ties_the_call(
    edge: Row, declared: bool, marks: tuple[str, ...],
) -> None:
    link = _links(NODES, [edge])["a", "b"]
    assert (link.declared, link.resolved_by) == (declared, marks)


def test_of_two_links_the_declared_one_is_kept_then_the_first() -> None:
    held, late, early = (
        _edge("a", "b", "references", 1), _edge("a", "b", line=10, by="import"),
        _edge("a", "b", line=9, by="import"),
    )
    for edges in ([held, late, early], [early, late, held]):
        assert _links(NODES, edges)["a", "b"].line == 9  # by number, not by edge id


def _construction(language: str, names: list[str], *edges: Row) -> dict[tuple[str, str], Step]:
    """``make`` constructs ``Kid`` on line 3; each name is a member of the type
    before its dot."""
    types = {name.split(".")[0] for name in names} | {"Kid", "Mum", "Gran", "Aunt"}
    nodes = [_node("make", language=language)]
    nodes += [_node(name, kind="class", language=language) for name in sorted(types)]
    nodes += [_node(name, kind="method", language=language) for name in names]
    contains = [_edge(name.split(".")[0], name, "contains") for name in names]
    built = _edge("make", "Kid", "instantiates", 3, by="import")
    links = _links(nodes, [built, *contains, *edges])
    assert ("make", "Kid") in links
    return {pair: step for pair, step in links.items() if pair != ("make", "Kid")}


def test_a_construction_is_one_link_to_the_initializer() -> None:
    links = _construction("python", ["Kid.__init__", "Kid.run"])
    assert set(links) == {("make", "Kid.__init__")}
    link = links["make", "Kid.__init__"]
    assert (link.relation, link.line, link.declared, link.one_of) == ("instantiates", 3, True, None)
    assert link.edge_id == "make-instantiates-Kid-3"


def test_several_initializers_are_each_offered_and_none_is_declared() -> None:
    nodes = [
        _node("make", language="java"), _node("Kid", kind="class", language="java"),
        _node("one", kind="constructor", language="java"),
        _node("two", kind="constructor", language="java"),
    ]
    edges = [
        _edge("Kid", "one", "contains"), _edge("Kid", "two", "contains"),
        _edge("make", "Kid", "instantiates", 3, by="import"),
    ]
    links = _links(nodes, edges)
    for made in ("one", "two"):
        assert (links["make", made].declared, links["make", made].one_of) == (False, 2)

    # The site says which: that one alone, and it is no guess.
    chosen = _links(nodes, [*edges, _edge("make", "two", line=3, by="import")])
    assert ("make", "one") not in chosen
    assert (chosen["make", "two"].declared, chosen["make", "two"].one_of) == (True, None)


@pytest.mark.parametrize(("language", "runs"), [("java", True), ("python", False)])
def test_a_constructor_runs_the_body_of_its_type(language: str, runs: bool) -> None:
    """``String key = readKey();`` in the class runs when the constructor does."""
    kid = _node("Kid", kind="class", language=language)
    nodes = [kid, _node("Kid.Kid", kind="constructor", line=4, language=language),
             _node("read", language=language)]
    contains = _edge("Kid", "Kid.Kid", "contains")
    links = _links(nodes, [contains, _edge("Kid", "read", line=2)])
    assert (("Kid.Kid", "Kid") in links) is runs
    assert runs_when_constructed(kid) is runs
    if runs:
        link = links["Kid.Kid", "Kid"]
        assert (link.relation, link.line, link.declared) == ("runs_body", None, True)
    # A body that runs nothing is no step.
    assert _links(nodes, [contains]) == {}
    assert not runs_when_constructed(_node("Kid.java", kind="file", language=language))


def test_each_line_of_a_collapsed_construction_is_read_by_itself() -> None:
    """Line 3 chooses ``two``, line 8 chooses nothing: the edge that stands for
    both offers ``one`` from line 8 alone."""
    nodes = [
        _node("make", language="java"), _node("Kid", kind="class", language="java"),
        _node("one", kind="constructor", language="java"),
        _node("two", kind="constructor", language="java"),
    ]
    links = _links(nodes, [
        _edge("Kid", "one", "contains"), _edge("Kid", "two", "contains"),
        _edge("make", "Kid", "instantiates", 3, by="import", call_lines=[3, 8]),
        _edge("make", "two", line=3, by="import"),
    ])
    assert (links["make", "one"].line, links["make", "one"].one_of) == (8, 2)
    assert links["make", "two"].declared


def test_an_inherited_initializer_is_the_nearest_ancestors() -> None:
    kid, mum = _edge("Kid", "Mum", "extends"), _edge("Mum", "Gran", "extends")
    links = _construction("python", ["Mum.__init__", "Gran.__init__"], kid, mum)
    assert set(links) == {("make", "Mum.__init__")}
    link = links["make", "Mum.__init__"]
    assert (link.declared, link.one_of, link.line) == (False, None, 3)
    assert set(_construction("python", ["Gran.__init__"], kid, mum)) == {("make", "Gran.__init__")}
    # Its own initializer hides the ancestors'.
    assert set(_construction("python", ["Kid.__init__", "Mum.__init__"], kid)) == {
        ("make", "Kid.__init__"),
    }


def test_each_branch_of_the_ancestors_gives_its_nearest() -> None:
    links = _construction(
        "python", ["Gran.__init__", "Aunt.__init__"],
        _edge("Kid", "Mum", "extends"), _edge("Mum", "Gran", "extends"),
        _edge("Kid", "Aunt", "extends"), _edge("Mum", "Kid", "extends"),  # a loop ends
        _edge("Kid", "gone", "extends"),
    )
    assert {pair[1]: step.one_of for pair, step in links.items()} == {
        "Gran.__init__": 2, "Aunt.__init__": 2,
    }


def test_no_inherited_initializer_where_there_is_none_or_the_language_has_no_such_rule() -> None:
    kid = _edge("Kid", "Mum", "extends")
    assert _construction("python", ["Mum.run"], kid) == {}
    loop = [_edge("Mum", "Gran", "extends"), _edge("Gran", "Mum", "extends")]
    assert _construction("python", ["Mum.run"], kid, *loop) == {}  # and it ends
    nodes = [
        _node("make", language="java"), _node("Kid", kind="class", language="java"),
        _node("Mum", kind="class", language="java"),
        _node("Mum.Mum", kind="constructor", language="java"),
    ]
    links = _links(nodes, [
        kid, _edge("Mum", "Mum.Mum", "contains"), _edge("make", "Kid", "instantiates"),
    ])
    assert set(links) == {("make", "Kid")}


def test_an_unresolved_construction_may_run_the_initializers_of_that_name() -> None:
    def made(name: str, src: str = "make", **meta: Any) -> Row:
        return _edge(src, f"python:pkg:0-0:{name}:external_symbol", "instantiates",
                     resolved=False, callee_name=name, **meta)

    nodes = [
        _node("make"), _node("Mum", kind="class"), _node("Kid", kind="class"),
        _node("Bare", kind="class"), _node("Mum.__init__", kind="method"),
        _node("Kid@go", kind="struct", language="go"), _node("Kid@stub", kind="class", protocol_origin="x"),
    ]
    known = [_edge("Mum", "Mum.__init__", "contains"), _edge("Kid", "Mum", "extends")]

    def runs(edge: Row) -> list[str]:
        return [i for found, i in open_constructions(nodes, [*known, edge]) if found is edge]

    assert runs(made("Mum")) == runs(made("Kid")) == runs(made("pkg.Kid")) == ["Mum.__init__"]
    assert runs(made("Bare")) == ["Bare"]
    assert runs(made("Kid", evidence_lang="go")) == ["Kid@go"]
    assert runs(made("Other")) == runs(made("Mum", src="gone")) == []
    assert runs(_edge("make", "Mum", "instantiates")) == []  # tied: a link, not a guess
    assert runs(_edge("make", "Mum", resolved=False, callee_name="Mum")) == []  # a call
    unnamed = made("Mum")
    del unnamed["meta"]
    assert runs(unnamed) == []


def test_an_initializer_does_not_dispatch_to_a_subclasss() -> None:
    """``Kid.__init__`` calls ``Mum.__init__``; making a ``Mum`` runs no ``Kid``."""
    nodes = [
        _node(name, kind="method") for name in ("Mum.__init__", "Kid.__init__", "Mum.run", "Kid.run")
    ]
    assert set(_links(nodes, [
        _edge("Mum.__init__", "Kid.__init__", "dispatches_to"),
        _edge("Kid.__init__", "Mum.__init__"),
        _edge("Mum.run", "Kid.run", "dispatches_to"),
        _edge("Mum.run", "Kid.__init__", "dispatches_to"),
        _edge("Mum.__init__", "gone", "dispatches_to"),
    ])) == {("Kid.__init__", "Mum.__init__"), ("Mum.run", "Kid.run"), ("Mum.run", "Kid.__init__")}
    swift = [_node(name, kind="constructor", language="swift") for name in ("Shape.init", "Box.init")]
    assert set(_links(swift, [_edge("Shape.init", "Box.init", "dispatches_to")])) == {
        ("Shape.init", "Box.init"),
    }


# ---- roles


def test_a_framework_mark_decides_the_role() -> None:
    nodes = [
        _node("test_a", "tests/test_a.py", mark="test_function"),
        _node("thing", "tests/test_a.py", mark="test_fixture"),
        _node("before", "tests/test_a.py", mark="test_lifecycle"),
        _node("group", "tests/test_a.py", mark="test_suite"),
        _node("a"),
        _node("T", "tests/test_a.py", kind="class"),
        _node("sender:X", "tests/test_a.py", language=None, protocol_origin="message"),
    ]
    assert roles_of_test_code(nodes, []) == {
        "test_a": "test", "thing": "setup", "before": "setup", "group": "helper",
    }


def test_a_test_that_calls_itself_is_still_a_test() -> None:
    nodes = _js("walk")
    assert roles_of_test_code(nodes, [_edge("walk", "walk")]) == {"walk": "test"}


def test_a_node_marked_twice_takes_the_stronger_role() -> None:
    node = _node("t", "tests/a.py")
    node["meta"] = {"concepts": [
        {"concept": "test_suite"}, {"concept": "test_function"}, "odd", {"concept": None},
    ]}
    assert roles_of_test_code([node], []) == {"t": "test"}
    node["meta"]["concepts"].append({"concept": "test_fixture"})
    assert roles_of_test_code([node], []) == {"t": "setup"}


@pytest.mark.parametrize(("name", "role"), [
    ("Case.setUp", "setup"), ("Case.asyncSetUp", "setup"), ("Case.setUpClass", "setup"),
    ("Case.tear_down", "setup"), ("teardown_module", "setup"), ("pytest_configure", "setup"),
    ("beforeEach", "setup"), ("_cb_beforeEach", "setup"), ("_cb_after", "setup"),
    ("_cb_it", "test"), ("_cb_test", "test"),
    ("before", "test"), ("Case.upset", "test"), ("TestMain", "test"),
])
def test_a_name_a_framework_reserves_decides_where_there_is_no_mark(name: str, role: str) -> None:
    assert roles_of_test_code([_node(name, "tests/a.js", language="javascript")], []) == {name: role}


def test_gos_test_main_is_set_up_whatever_its_mark() -> None:
    node = _node("TestMain", "api_test.go", language="go", mark="test_function")
    assert roles_of_test_code([node], []) == {"TestMain": "setup"}


def test_where_marks_are_the_rule_no_mark_is_said_and_a_called_one_is_a_helper() -> None:
    marked = [_node(f"test_{n}", "tests/test_a.py", mark="test_function") for n in range(2)]
    bare = [_node(f"make_{n}", "tests/base.py") for n in range(3)]
    script = _node("main", "tests/run.sh", language="bash")
    assert roles_of_test_code([*marked, *bare[:2], script], [_edge("test_0", "make_1")]) == {
        "test_0": "test", "test_1": "test", "make_0": "unmarked", "make_1": "helper",
        "main": "test",  # a language family of its own, with no mark
    }
    # Marks are the exception: two of five.
    assert roles_of_test_code([*marked, *bare], [])["make_0"] == "test"


def test_setup_by_name_does_not_weigh_against_the_marks() -> None:
    """One test, and more set-up than tests: the marks still are the rule."""
    nodes = [
        _node("test_x", "tests/test_x.py", mark="test_function"),
        _node("Case.setUp", "tests/base.py", kind="method"),
        _node("pytest_configure", "tests/conftest.py"),
        _node("make", "tests/base.py"),
    ]
    assert roles_of_test_code(nodes, []) == {
        "test_x": "test", "Case.setUp": "setup", "pytest_configure": "setup", "make": "unmarked",
    }


def _js(*names: str) -> list[Row]:
    return [_node(name, "test/a.js", language="javascript") for name in names]


def test_a_describe_callback_and_a_called_helper_are_no_tests() -> None:
    nodes = _js("_cb_describe", "_cb_it@1", "_cb_it@2", "twice")
    edges = [
        _edge("_cb_describe", "_cb_it@1", "references"),
        _edge("_cb_describe", "_cb_it@2", "references"),
        _edge("_cb_it@2", "twice"), _edge("twice", "twice"),
    ]
    assert roles_of_test_code(nodes, edges) == {
        "_cb_describe": "helper", "_cb_it@1": "test", "_cb_it@2": "test", "twice": "helper",
    }


def test_a_test_that_hands_on_a_callback_is_still_the_test() -> None:
    """``it('serves', () => { app.use(() => {}) })``: the inner callback is what
    the test runs, not a test the outer one holds."""
    nodes = [*_js("_cb_it", "_cb_use", "_cb_anonymous", "_cb_describe"), _node("a", language="javascript")]
    edges = [
        _edge("_cb_it", "_cb_use", "references"),
        # it.each(...)('..', () => {}): the callback has no name to go by.
        _edge("_cb_describe", "_cb_anonymous", "references"),
        _edge("_cb_it", "a", "references"), _edge("a", "_cb_it", "references"),
        _edge("_cb_anonymous", "_cb_use", "wraps"),
    ]
    assert roles_of_test_code(nodes, edges) == {
        "_cb_it": "test", "_cb_use": "helper", "_cb_anonymous": "test", "_cb_describe": "helper",
    }


def test_where_a_callback_is_the_test_a_named_function_is_not() -> None:
    """The method of a mock class beside ``it('adds', () => ...)``."""
    nodes = _js("_cb_test", "Mock.get", "_cb_anonymous")
    assert roles_of_test_code(nodes, []) == {
        "_cb_test": "test", "Mock.get": "unmarked", "_cb_anonymous": "test",
    }
    # Where no test is a callback, a function with a name may be one.
    assert roles_of_test_code(nodes[1:], []) == {"Mock.get": "test", "_cb_anonymous": "test"}


def test_a_main_that_calls_its_test_functions_is_the_one_test() -> None:
    nodes = [_node(n, "tests/t.cpp", language="cpp") for n in ("main", "check_a", "check_b")]
    edges = [_edge("main", "check_a"), _edge("main", "check_b")]
    assert roles_of_test_code(nodes, edges) == {
        "main": "test", "check_a": "helper", "check_b": "helper",
    }


# ---- the walk


def _users(nodes: list[Row], edges: list[Row]) -> dict[str, list[tuple[str, Step]]]:
    users: dict[str, list[tuple[str, Step]]] = {}
    for step in change_steps(nodes, edges):
        users.setdefault(step.dst, []).append((step.src, step))
    return users


def test_the_walk_stops_skips_and_keeps_to_its_distance() -> None:
    nodes = [_node(n) for n in "abcdef"]
    edges = [_edge("b", "a"), _edge("c", "b"), _edge("d", "c"), _edge("e", "a"), _edge("f", "e"),
             _edge("a", "d")]
    by_id, users = {n["id"]: n for n in nodes}, _users(nodes, edges)

    def depth(**limits: Any) -> dict[str, int]:
        return nearest(["a"], users, by_id, **{"stop": lambda _i: False, **limits}).depth

    assert depth() == {"a": 0, "b": 1, "e": 1, "c": 2, "f": 2, "d": 3}
    assert depth(stop=lambda i: i in "abe") == {"a": 0, "b": 1, "e": 1}
    assert depth(skip={"b"}) == {"a": 0, "e": 1, "f": 2}
    assert depth(within=1) == {"a": 0, "b": 1, "e": 1}
    assert depth(within=0) == {"a": 0}


def test_of_two_shortest_routes_the_one_with_fewer_inferred_links_is_kept() -> None:
    """Then the one through the first place, whatever order the map is in."""
    nodes = [_node("t"), _node("left", line=2), _node("right", line=3), _node("a", line=9)]
    by_id = {n["id"]: n for n in nodes}
    edges = [
        _edge("t", "left", by="import"), _edge("t", "right", by="import"),
        _edge("left", "a", by="name"), _edge("right", "a", by="import"),
    ]
    walk = nearest(["a"], _users(nodes, edges), by_id, stop=lambda _i: False)
    assert (walk.via["t"].dst, walk.inferred["t"]) == ("right", 0)
    even = [*edges[:2], _edge("left", "a"), _edge("right", "a")]
    for order in (even, even[::-1]):
        walk = nearest(["a"], _users(nodes, order), by_id, stop=lambda _i: False)
        assert (walk.via["t"].dst, walk.inferred["t"]) == ("left", 1)


def _web() -> tuple[list[Row], list[Row]]:
    """Forty functions that call each other, with loops and several routes."""
    names = [f"f{n}" for n in range(40)]
    nodes = [_node(name, line=n + 1, stable_id=None) for n, name in enumerate(names)]
    pairs = [(names[n], names[to]) for n in range(40) for to in {n // 3, (n * 7 + 3) % 40}]
    return nodes, [_edge(a, b, line=n + 1, by="import") for n, (a, b) in enumerate(pairs)]


def test_over_calls_alone_the_tests_are_those_of_test_coverage() -> None:
    nodes, edges = _web()
    by_id, users = {n["id"]: n for n in nodes}, _users(nodes, edges)
    tests, targets = {f"f{n}" for n in range(30, 40)}, {f"f{n}" for n in range(30)}
    reached = compute_transitive_test_coverage(
        test_ids=tests, target_ids=targets, call_edges=[(e["src"], e["dst"]) for e in edges],
    )
    assert any(reached.values())
    for target in targets:
        walk = nearest([target], users, by_id, stop=lambda _i: False)
        assert tests & walk.depth.keys() == reached.get(target, set())


def test_over_calls_alone_the_distances_are_those_of_a_reverse_slice() -> None:
    nodes, edges = _web()
    by_id = {n["id"]: n for n in nodes}
    walk = nearest(["f0"], _users(nodes, edges), by_id, stop=lambda _i: False)

    sliced = slice_graph(
        [Symbol.from_dict(n) for n in nodes],
        [Edge.from_dict({**e, "confidence": 0.9, "origin": ["x"], "origin_run_id": "r"}) for e in edges],
        SliceQuery(
            entrypoint="f0", max_hops=100, max_files=1000, reverse=True, hub_threshold=None,
            pass_through_kinds=frozenset(),
        ),
    )
    assert len(walk.depth) > 10 and max(walk.depth.values()) > 2
    assert walk.depth == sliced.node_depths
