# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/commands/impact_model.py, packages/hypergumbo-core/src/hypergumbo_core/change_reach.py
"""``build_impact``: the tests that reach a symbol, what else does, and what it can touch.

Maps written by hand, a node or an edge a line. A node's id is its name; a
second one of the name is written ``name@2``. The I/O catalogues are the
shipped ones.
"""
from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any

import pytest

from hypergumbo_core.commands.impact_model import build_impact, same_declaration_groups
from hypergumbo_core.io_boundary import load_catalog

Row = dict[str, Any]


def _node(
    name: str, path: str = "app.py", line: int = 1, end: int | None = None, *,
    kind: str = "function", language: str = "python", mark: str | None = None, **more: Any,
) -> Row:
    meta = {"concepts": [{"concept": mark}]} if mark else {}
    return {
        "id": name, "name": name.split("@")[0], "kind": kind, "language": language, "path": path,
        "span": {"start_line": line, "end_line": end or line}, "meta": meta, **more,
    }


def _test(name: str, line: int = 1, path: str = "tests/test_app.py") -> Row:
    return _node(name, path, line, mark="test_function")


def _edge(
    src: str, dst: str, kind: str = "calls", line: int | None = 1, *,
    by: str | None = "import", resolved: bool = True, **meta: Any,
) -> Row:
    if by and resolved:
        meta["resolved_by"] = by
    return {
        "id": f"{src}-{kind}-{dst}-{line}", "src": src, "dst": dst, "type": kind,
        "line": line, "is_resolved": resolved, "meta": meta,
    }


def _open(src: str, name: str, line: int = 1, **meta: Any) -> Row:
    """A call of ``name`` the run tied to nothing."""
    said = {"callee_name": name, "call_construct": "method", "evidence_lang": "python", **meta}
    return _edge(
        src, f"python:external:0-0:{name}:external_symbol", line=line, resolved=False, **said,
    )


def _library(src: str, module: str, name: str, line: int = 1, **meta: Any) -> Row:
    """A call of a library's function."""
    edge = _open(src, name, line, **{"call_construct": "function", **meta})
    edge["dst"] = f"python:{module}:0-0:{name}:external_symbol"
    edge["dst_ref"] = {"lang": "python", "module_path": module, "name": name}
    return edge


def _writes(src: str, line: int = 1, **meta: Any) -> Row:
    return _library(src, "builtins", "open", line, io_mode="w", **meta)


def _catalogs(languages: set[str]) -> tuple[Row, Collection[str]]:
    found = {language: load_catalog(language) for language in languages}
    return (
        {language: c for language, c in found.items() if c.is_supported and c.primitives},
        [language for language, c in found.items() if not c.is_supported],
    )


def _impact(
    nodes: list[Row], edges: list[Row], *targets: str, max_hops: int = 2, limit: int = 0,
    packages: frozenset[str] = frozenset(),
) -> Row:
    answer = build_impact(
        {"nodes": nodes, "edges": edges}, targets, _catalogs, max_hops=max_hops, limit=limit,
        first_party_packages=packages,
    )
    json.dumps(answer)
    return answer


def _names(listed: Row) -> list[str]:
    return [row["id"] for row in listed["shown"]]


def _groups(answer: Row) -> dict[str | None, dict[str, int]]:
    """``{through: {test: steps}}``, in order."""
    return {
        group["through"] and group["through"]["id"]: {
            test["id"]: test["steps"] for test in group["tests"]["shown"]
        }
        for group in answer["tests"]["groups"]["shown"]
    }


# ---- tests


SHOP = [
    _node("merge", "core.py", 5), _node("Session", "core.py", 20, 40, kind="class"),
    _node("Session.__init__", "core.py", 22, kind="method"),
    _node("Session.prepare", "core.py", 25, kind="method"),
    _node("hub", "hub.py", 4), _test("test_direct", 18), _test("test_prepare", 22),
]
SHOP_EDGES = [
    _edge("Session", "Session.__init__", "contains"), _edge("Session", "Session.prepare", "contains"),
    _edge("Session.__init__", "merge", line=23), _edge("Session.prepare", "merge", line=26),
    _edge("hub", "merge", line=5), _edge("test_direct", "merge", line=19),
    _edge("test_prepare", "Session", "instantiates", 23),
    _edge("test_prepare", "Session.prepare", line=24, by="receiver_type"),
]


def test_a_test_is_listed_under_every_caller_it_comes_through() -> None:
    answer = _impact(SHOP, SHOP_EDGES, "merge")
    assert answer["tests"] == {
        "status": "found", "in_survey": 2, "with_tied_call": 2, "listed_to": 2,
        "by_steps": {"1": 1, "2": 1}, "groups": answer["tests"]["groups"],
    }
    assert _groups(answer) == {
        None: {"test_direct": 1},
        "Session.__init__": {"test_prepare": 2},
        "Session.prepare": {"test_prepare": 2},
    }
    assert _names(answer["other_callers"]) == ["hub"]


def test_each_path_joins_from_the_test_to_the_target() -> None:
    answer = _impact(SHOP, SHOP_EDGES, "merge")
    edge_ids = {edge["id"] for edge in SHOP_EDGES}
    source = {edge["id"]: edge["src"] for edge in SHOP_EDGES}
    for group in answer["tests"]["groups"]["shown"]:
        at = group["tests"]["shown"][0]["id"]
        for step in group["path"]:
            assert step["edge_id"] in edge_ids and source[step["edge_id"]] == at
            at = step["id"]
        assert at == "merge" and len(group["path"]) == group["tests"]["shown"][0]["steps"]
    made = answer["tests"]["groups"]["shown"][1]["path"][0]
    assert made == {
        "id": "Session.__init__", "name": "Session.__init__", "kind": "method",
        "language": "python", "path": "core.py", "line": 22, "from_line": 23,
        "relation": "instantiates", "basis": "declared", "one_of": None,
        "resolved_by": ["import"], "edge_id": "test_prepare-instantiates-Session-23",
    }


def test_a_construction_reaches_its_initializer_in_one_step() -> None:
    answer = _impact(SHOP, SHOP_EDGES, "Session.__init__")
    assert _groups(answer) == {None: {"test_prepare": 1}}


def test_a_type_is_asked_about_with_its_members() -> None:
    answer = _impact(SHOP, SHOP_EDGES, "Session")
    assert _names({"shown": answer["targets"]}) == ["Session"]
    assert _groups(answer) == {None: {"test_prepare": 1}}


def _chain(*distances: int) -> tuple[list[Row], list[Row]]:
    """``f0`` with a test at each distance, over one line of callers."""
    last = max(distances)
    nodes = [_node(f"f{n}", line=n + 1) for n in range(last)]
    edges = [_edge(f"f{n + 1}", f"f{n}") for n in range(last - 1)]
    for number, distance in enumerate(distances):
        nodes.append(_test(f"test_{number}", number + 1))
        edges.append(_edge(f"test_{number}", f"f{distance - 1}"))
    return nodes, edges


def test_the_radius_gives_way_to_the_nearest_tests() -> None:
    nodes, edges = _chain(4, 4, 5)
    tests = _impact(nodes, edges, "f0")["tests"]
    assert (tests["listed_to"], tests["by_steps"]) == (4, {"4": 2, "5": 1})
    assert _groups(_impact(nodes, edges, "f0")) == {"f1": {"test_0": 4, "test_1": 4}}
    assert _impact(nodes, edges, "f0", max_hops=5)["tests"]["listed_to"] == 5


def test_a_test_at_the_radius_is_listed_and_one_beyond_is_counted() -> None:
    nodes, edges = _chain(2, 3)
    answer = _impact(nodes, edges, "f0")
    assert _groups(answer) == {"f1": {"test_0": 2}}
    assert answer["tests"]["by_steps"] == {"2": 1, "3": 1}


def test_groups_with_a_nearer_test_then_with_fewer_tests_come_first() -> None:
    nodes = [_node("t")] + [_node(n, line=k) for k, n in enumerate(("wide", "narrow", "far", "mid"), 2)]
    nodes += [_test(f"test_{n}", n) for n in range(4)]
    edges = [_edge(n, "t") for n in ("wide", "narrow", "far")] + [_edge("mid", "far")]
    edges += [_edge("test_0", "wide"), _edge("test_1", "wide"), _edge("test_2", "narrow"),
              _edge("test_3", "mid")]
    assert list(_groups(_impact(nodes, edges, "t", max_hops=3))) == ["narrow", "wide", "far"]


def test_a_test_that_is_called_ends_the_route() -> None:
    """A test counts; what calls the test does not count again."""
    nodes = [_node("a"), _test("test_a"), _test("test_all", 9)]
    answer = _impact(nodes, [_edge("test_a", "a"), _edge("test_all", "test_a")], "a")
    assert answer["tests"]["by_steps"] == {"1": 1}


def test_a_target_never_counts_itself() -> None:
    nodes = [_node("a"), _node("b", line=2), _test("test_a")]
    edges = [_edge("a", "a"), _edge("a", "b"), _edge("b", "a"), _edge("test_a", "b")]
    answer = _impact(nodes, edges, "a")
    assert _groups(answer) == {"b": {"test_a": 2}}
    assert _names(answer["other_callers"]) == []
    # A test of ``a`` itself does not come through ``b``, which ``a`` calls.
    direct = _impact([*nodes, _test("test_direct", 5)], [*edges, _edge("test_direct", "a")], "a",
                     max_hops=4)
    assert _groups(direct) == {None: {"test_direct": 1}, "b": {"test_a": 2}}


def test_a_step_that_rests_on_a_name_or_a_choice_says_so() -> None:
    nodes = [
        _node("parse", "P.java", language="java"), _node("Money", "M.java", kind="class", language="java"),
        _node("Money.Money", "M.java", 6, kind="constructor", language="java"),
        _node("Money.Money@2", "M.java", 10, kind="constructor", language="java"),
        _node("keeps", "src/test/java/T.java", language="java", mark="test_function"),
    ]
    edges = [
        _edge("Money", "Money.Money", "contains"), _edge("Money", "Money.Money@2", "contains"),
        _edge("keeps", "Money", "instantiates", 8), _edge("Money.Money@2", "parse", line=11, by="name"),
    ]
    path = _impact(nodes, edges, "parse")["tests"]["groups"]["shown"][0]["path"]
    assert [(s["id"], s["basis"], s["one_of"]) for s in path] == [
        ("Money.Money@2", "inferred", 2), ("parse", "inferred", None),
    ]


def test_a_caller_says_how_it_uses_the_target() -> None:
    nodes = [_node("a"), _node("b", line=2), _node("c", line=3), _node("d", line=4)]
    edges = [_edge("b", "a"), _edge("c", "a", "dispatches_to"), _edge("d", "a", by="name")]
    assert [
        (row["id"], row["relation"], row["basis"])
        for row in _impact(nodes, edges, "a")["other_callers"]["shown"]
    ] == [("b", "calls", "declared"), ("c", "dispatches_to", "inferred"), ("d", "calls", "inferred")]


def test_a_target_that_is_test_code_is_answered() -> None:
    nodes = [_test("test_a"), _node("make", "tests/base.py"), _node("save", "tests/base.py", 5)]
    edges = [_edge("test_a", "make"), _edge("make", "save"), _writes("save", 6)]
    answer = _impact(nodes, edges, "make")
    assert _groups(answer) == {None: {"test_a": 1}}
    # Its own helpers are on the way: asked about test code, test code counts.
    assert [c["boundary"] for c in answer["effects"]["calls"]["shown"]] == ["fs_write"]


def test_the_other_statuses() -> None:
    app, other = _node("a"), _node("b", line=2)
    none = _impact([app], [], "a")["tests"]
    assert (none["status"], none["in_survey"], none["listed_to"]) == ("no_test_code", 0, None)
    assert none["groups"] == {"total": 0, "shown": []}

    # Tests are there, and none has a path into code under test:
    # a value of the test file and another language's function do not count.
    blind = [
        app, other, _test("test_a"), _node("CASES", "tests/test_app.py", kind="variable"),
        _node("go_b", "b.go", language="go"),
    ]
    edges = [_edge("test_a", "CASES"), _edge("test_a", "go_b")]
    tests = _impact(blind, edges, "a")["tests"]
    assert (tests["status"], tests["with_tied_call"]) == ("no_test_calls_tied", 0)
    assert tests["groups"] is None

    tests = _impact(blind, [*edges, _edge("test_a", "b")], "a")["tests"]
    assert (tests["status"], tests["with_tied_call"], tests["by_steps"]) == ("none_found", 1, {})

    # Counted by the walk that lists tests: through a helper, or by a function
    # the test passes on.
    passed = [*edges, _edge("test_a", "b", "references")]
    assert _impact(blind, passed, "a")["tests"]["with_tied_call"] == 1
    helper = _node("make_b", "tests/helpers.py")
    by_helper = [*edges, _edge("test_a", "make_b"), _edge("make_b", "b")]
    assert _impact([*blind, helper], by_helper, "a")["tests"]["with_tied_call"] == 1


# ---- what is neither a test nor a caller to test


def test_setup_helpers_and_the_body_of_a_file_are_listed_apart() -> None:
    nodes = [
        _node("a"), _node("app.py", kind="file"), _node("Box", line=9, kind="class"),
        _test("test_a"), _node("sess", "tests/test_app.py", 7, mark="test_fixture"),
        _node("make", "tests/base.py", 3),
    ]
    nodes += [_node("spec", "tests/spec.py", kind="file"), _node("lone", "tests/base.py", 9),
              _test("test_b", 20), _node("go", line=50)]
    edges = [_edge("sess", "a"), _edge("app.py", "a", line=30), _edge("Box", "a"),
             _edge("make", "a"), _edge("test_a", "a"), _edge("spec", "a"), _edge("lone", "a"),
             _edge("test_b", "go"), _edge("go", "make")]
    answer = _impact(nodes, edges, "a")
    assert [
        (r["name"], r["role"], r["test_code"], r["steps"])
        for r in answer["also_reached_by"]["shown"]
    ] == [
        ("<module level>", "body", False, 1), ("Box", "body", False, 1),
        ("make", "unmarked", True, 1), ("lone", "unmarked", True, 1),
        ("<module level>", "body", True, 1), ("sess", "setup", True, 1),
    ]
    assert _names(answer["other_callers"]) == []
    assert _groups(answer) == {None: {"test_a": 1}}


def test_a_helper_a_listed_test_comes_through_is_not_listed_again() -> None:
    nodes = [_node("a"), _node("make", "tests/base.py"), _node("deep", "tests/base.py", 5),
             _test("test_a"), _test("test_far", 2)]
    edges = [_edge("make", "a"), _edge("deep", "make"), _edge("test_a", "make"),
             _edge("test_far", "deep")]
    answer = _impact(nodes, edges, "a")
    assert _groups(answer) == {"make": {"test_a": 2}}
    # ``deep`` serves only a test beyond the radius, which is not listed.
    assert _names(answer["also_reached_by"]) == ["deep"]
    assert _names(_impact(nodes, edges, "a", max_hops=3)["also_reached_by"]) == []
    # Nor does a test listed for its own call of ``a`` stand for ``deep``.
    direct = _impact(nodes, [*edges, _edge("test_far", "a")], "a")
    assert _names(direct["also_reached_by"]) == ["deep"]


def test_a_file_that_exports_the_target_is_not_said_to_run_it() -> None:
    nodes = [_node("a"), _node("app.py", kind="file")]
    assert _names(_impact(nodes, [_edge("app.py", "a", "references")], "a")["also_reached_by"]) == []


def _java() -> tuple[list[Row], list[Row]]:
    """``class Cfg { String text = read(); Cfg() {} }``, made by ``boot``, by a
    test, and by the field of a test class."""
    java = {"language": "java"}
    nodes = [
        _node("Cfg", "Cfg.java", 1, 9, kind="class", **java),
        _node("Cfg.Cfg", "Cfg.java", 3, kind="constructor", **java),
        _node("read", "Cfg.java", 12, **java), _node("boot", "Cfg.java", 15, **java),
        _node("Bag", "Cfg.java", 20, kind="class", **java),
        _node("makes", "src/test/java/T.java", 5, mark="test_function", **java),
        _node("TTest", "src/test/java/T.java", 1, 9, kind="class", **java),
    ]
    edges = [
        _edge("Cfg", "Cfg.Cfg", "contains"), _edge("Cfg", "read", line=2),
        _edge("boot", "Cfg", "instantiates", 16), _edge("makes", "Cfg", "instantiates", 6),
        _edge("TTest", "boot", line=2), _edge("Bag", "read", line=21),
        {**_writes("read"), "dst": "java:java.nio.file.Files:0-0:writeString:external_symbol",
         "dst_ref": {"lang": "java", "module_path": "java.nio.file.Files", "name": "writeString"}},
    ]
    return nodes, edges


def test_making_an_object_runs_the_body_of_its_type() -> None:
    """In Java, Kotlin, C# and their like. A Python class body runs at import."""
    nodes, edges = _java()
    assert [_impact(nodes, edges, at)["effects"]["status"] for at in ("boot", "Cfg.Cfg", "Cfg")] == [
        "found"] * 3
    answer = _impact(nodes, edges, "read")
    assert _groups(answer) == {"Cfg": {"makes": 2}}
    # A type nothing in the map makes is a caller like another.
    assert _names(answer["other_callers"]) == ["Bag"]
    # A test class is no caller to test: a runner makes it.
    also = _impact(nodes, edges, "boot")["also_reached_by"]["shown"]
    assert [(row["id"], row["role"], row["test_code"]) for row in also] == [("TTest", "body", True)]
    assert _names(_impact(nodes, edges, "boot")["other_callers"]) == []


# ---- calls that are not tied to a target


def test_an_unresolved_call_that_fits_is_a_possible_caller_and_no_more() -> None:
    nodes = [
        _node("Store.save", kind="method"), _node("main", line=9), _test("test_dyn", 4),
        _test("test_ok", 8),
    ]
    edges = [
        _edge("test_ok", "Store.save"), _open("main", "save", 12), _open("main", "save", 10),
        _open("main", "save", 14),
        _open("test_dyn", "save", 5), _open("test_ok", "save", 9), _open("nowhere", "save"),
        _open("main", "load", 11),
    ]
    answer = _impact(nodes, edges, "Store.save")
    # Test code first; one row a caller, at its first line; one that reaches
    # the target anyway is not repeated.
    assert [
        (r["id"], r["from_line"], r["test_code"], r["onto"]["id"])
        for r in answer["possible_callers"]["shown"]
    ] == [("test_dyn", 5, True, "Store.save"), ("main", 10, False, "Store.save")]
    assert answer["tests"]["by_steps"] == {"1": 1}
    assert _names(answer["other_callers"]) == []


def test_a_call_a_second_producer_tied_is_no_open_call() -> None:
    """The analyzer left ``x.get()`` open and a type checker tied it to ``A.get``."""
    nodes = [_node("main"), _node("A.get", kind="method"), _node("B.get", line=5, kind="method")]
    edges = [_open("main", "get", 2), _edge("main", "A.get", line=2)]
    assert _names(_impact(nodes, edges, "B.get")["possible_callers"]) == []
    assert _names(_impact(nodes, edges[:1], "B.get")["possible_callers"]) == ["main"]


def test_with_no_test_found_a_call_that_may_run_a_caller_is_listed_too() -> None:
    nodes = [_node("a"), _node("outer", line=5), _node("other", line=8), _test("test_dyn"),
             _test("test_o", 9)]
    edges = [_edge("outer", "a"), _open("test_dyn", "outer", 3), _edge("test_o", "other")]
    answer = _impact(nodes, edges, "a")
    assert answer["tests"]["status"] == "none_found"
    assert [(r["id"], r["onto"]["id"]) for r in answer["possible_callers"]["shown"]] == [
        ("test_dyn", "outer"),
    ]
    found = _impact(nodes, [*edges, _edge("test_o", "a")], "a")
    assert _names(found["possible_callers"]) == []


@pytest.mark.parametrize("edge", [
    _library("main", "builtins.dict", "get", 2, call_construct="method"),
    _library("main", "threading", "Lock", 2, qualifier="threading"),
    # A type of another package that shares its name with one here.
    _library("main", "threading.Lock", "get", 2, call_construct="method"),
    {**_library("main", "threading", "Lock", 2), "type": "instantiates"},
])
def test_a_call_bound_to_an_outside_module_is_no_open_call(edge: Row) -> None:
    """``{...}.get(k)`` beside the repository's own ``get``."""
    nodes = [_node("main"), _node("get", line=5), _node("Lock", line=9, kind="class"),
             _node("Lock.__init__", line=10, kind="method")]
    edges = [_edge("Lock", "Lock.__init__", "contains"), _writes("get"), _writes("Lock.__init__"), edge]
    for target in ("get", "Lock.__init__"):
        assert _names(_impact(nodes, edges, target)["possible_callers"]) == []
    effects = _impact(nodes, edges, "main")["effects"]
    assert (effects["unresolved_calls"], effects["unmatched"]["calls"]) == (0, 0)


@pytest.mark.parametrize(("module", "packages"), [
    ("shop", frozenset({"shop"})),  # a name the repository publishes itself under
    ("pkg.store", frozenset()),  # a file the survey read
    ("pkg.Store", frozenset()),  # a type of the repository, by the package that offers it
    ("Store", frozenset()),  # by its own name, as Ruby and C# state it
])
def test_a_call_bound_to_a_name_of_the_repository_is_open(
    module: str, packages: frozenset[str],
) -> None:
    nodes = [_node("main"), _node("Store", "pkg/store.py", kind="class"),
             {**_node("save", "pkg/store.py", 5), "id": "python:pkg/store.py:5-5:save:function"},
             _node("z", line=9)]
    save = nodes[2]["id"]
    # The file is known as read by an edge that is on no path from ``main``.
    edges = [_library("main", module, "save", 2), _edge(save, "z"), _library("main", module, "gone", 3)]
    nodes += [{**_node(edge["dst"], "", kind="external_symbol"), "meta": {"external_boundary": True}}
              for edge in (edges[0], edges[2])]
    assert _names(_impact(nodes, edges, save, packages=packages)["possible_callers"]) == ["main"]
    effects = _impact(nodes, edges, "main", packages=packages)["effects"]
    assert _names(effects["possible_calls"]) == [save]
    # It is never a library whose source was not read; what fits nothing is said.
    assert effects["unknown"]["calls"] == 0
    assert effects["unmatched"] == {"calls": 1, "names": {"total": 1, "shown": ["gone"]}}


@pytest.mark.parametrize(("path", "module", "ecosystem", "binds"), [
    # The stand-in says which library it is.
    ("util/strings.py", "strings", "stdlib", True),
    ("util/strings.py", "strings", "third_party", False),
    # Go and JavaScript import their own code by a path, not by one word.
    ("util/strings.go", "strings", None, True), ("util/strings.js", "strings", None, True),
    ("util/strings.js", "util/strings", None, False), ("util/index.js", ".", None, False),
])
def test_the_standard_library_is_not_a_file_of_its_name(
    path: str, module: str, ecosystem: str | None, binds: bool,
) -> None:
    """``strings.get()`` in a repository that holds a file ``strings``."""
    language = {"py": "python", "go": "go", "js": "javascript"}[path[-2:]]
    own = f"{language}:{path}:3-4:get:function"
    dst = f"{language}:{module}:0-0:get:external_symbol"
    nodes = [
        _node("main", language=language), {**_node(own, path, 3, language=language), "name": "get"},
        _node("late", line=9, language=language),
        {**_node(dst, "", kind="external_symbol", language=language),
         "meta": {"external_boundary": True, "ecosystem": ecosystem}},
    ]
    call = {**_open("main", "get", evidence_lang=language), "dst": dst}
    answer = _impact(nodes, [call, _edge(own, "late")], own)
    assert _names(answer["possible_callers"]) == ([] if binds else ["main"])


@pytest.mark.parametrize(("caller", "module", "own"), [
    # The analyzer drops the ``./`` and ``../`` the import is written with.
    ("src/shop/order.js", "store", True), ("src/shop/order.js", "store.js", True),
    ("src/shop/order.js", "utils", True), ("src/shop/order.js", "shop/store.js", True),
    # A file elsewhere does not make a package of its name the repository's.
    ("src/shop/order.js", "chai", False), ("bench/run.js", "store", False),
    # Nor does the file that imports the package.
    ("src/shop/store.js", "store", False),
])
def test_a_javascript_file_beside_the_caller_is_the_repositorys(
    caller: str, module: str, own: bool,
) -> None:
    js = {"language": "javascript"}
    place = {**_node(f"javascript:{caller}:4-4:place:function", caller, 4, **js), "name": "place"}
    saves = [
        {**_node(f"javascript:{path}:2-2:Store.save:method", path, 2, kind="method", **js),
         "name": "Store.save"}
        for path in ("src/shop/store.js", "src/utils/index.js", "test/chai.js")
    ]
    dst = f"javascript:{module}:0-0:save:external_symbol"
    # A file is known as read by its node, or by an edge that leaves it.
    nodes = [place, *saves, _node("late", **js), {
        **_node(dst, "", kind="external_symbol", **js), "meta": {"external_boundary": True}},
        _node("javascript:src/utils/index.js:1-1:file:file", kind="file", **js)]
    call = {**_open(place["id"], "save", evidence_lang="javascript"), "dst": dst}
    answer = _impact(nodes, [call, *(_edge(saves[i]["id"], "late") for i in (0, 2))], place["id"])
    assert answer["effects"]["unresolved_calls"] == (1 if own else 0)
    assert answer["effects"]["unknown"]["modules"]["shown"] == ([] if own else [module])


_THREAD = "python:threading:0-0:Thread:external_symbol"


@pytest.mark.parametrize(("module", "said", "runs"), [
    ("threading.Thread", {}, ["Pool.run", "Worker.run"]),
    ("queue.Queue", {}, []),
    # The class itself is named, or its own method is.
    ("threading.Thread", {"super_receiver": True}, []),
    ("threading.Thread", {"qualifier": "threading.Thread"}, []),
    # ``self`` is one of the caller's class: a subclass of that, no other thread.
    ("threading.Thread", {"enclosing_class_id": "Worker"}, ["Pool.run"]),
    # ``self.worker`` is any thread.
    ("threading.Thread", {"enclosing_class_id": "Plan", "inherited_field_receiver": "worker"},
     ["Pool.run", "Worker.run"]),
])
def test_a_call_on_an_outside_type_may_run_the_repositorys_subclass(
    module: str, said: Row, runs: list[str],
) -> None:
    """``thread.run()``, where ``Worker`` here is a ``threading.Thread``."""
    nodes = [_node("launch"), _node("Worker", line=5, kind="class"),
             _node("Worker.run", line=6, kind="method"), _node("Pool", line=9, kind="class"),
             _node("Pool.run", line=10, kind="method"), _node("Plan", line=15, kind="class"),
             _node("Plan.run", line=16, kind="method")]
    edges = [
        _library("launch", module, "run", 2, call_construct="method", **said),
        _edge("Worker", _THREAD, "extends", resolved=False), _edge("Pool", "Worker", "extends"),
        *(_edge(name, f"{name}.run", "contains") for name in ("Worker", "Pool", "Plan")),
        _writes("Worker.run", 7),
    ]
    effects = _impact(nodes, edges, "launch")["effects"]
    assert sorted(_names(effects["possible_calls"])) == runs
    for target in ("Worker.run", "Pool.run", "Plan.run"):
        callers = _names(_impact(nodes, edges, target)["possible_callers"])
        assert callers == (["launch"] if target in runs else [])


def test_solidity_inherits_is_inheritance() -> None:
    nodes = [_node("Token", kind="contract"), _node("Vault", line=9, kind="contract"),
             _node("Token.mint", line=2, kind="method"), _node("Vault.mint", line=10, kind="method")]
    edges = [
        _edge("Token", "Token.mint", "contains"), _edge("Vault", "Vault.mint", "contains"),
        _edge("Vault", "Token", "inherits"), _writes("Token.mint"),
        _open("Vault.mint", "mint", super_receiver=True, enclosing_class_id="Vault"),
    ]
    assert _names(_impact(nodes, edges, "Vault.mint")["effects"]["possible_calls"]) == ["Token.mint"]


@pytest.mark.parametrize(("own", "runs"), [
    # An exception's constructor calls Exception's, and no other class's.
    ("ShopError", []),
    # Its base, by its id or as a stand-in of that name.
    ("Sub", ["Ledger.__init__"]),
    ("Stand", ["Ledger.__init__"]),
    # ``class Both(Mixin, Ledger)``: the next class after Mixin is Ledger.
    ("Mixin", ["Ledger.__init__"]),
    # The survey does not say in which order Both names its bases.
    ("Ledger", ["Mixin.__init__"]),
])
def test_a_super_call_runs_a_method_of_a_type_above(own: str, runs: list[str]) -> None:
    names = ("ShopError", "Sub", "Stand", "Mixin", "Both", "Ledger")
    nodes = [_node(name, line=i, kind="class") for i, name in enumerate(names)] + [
        _node(f"{name}.__init__", line=20 + i, kind="method") for i, name in enumerate(names)]
    edges = [
        *(_edge(name, f"{name}.__init__", "contains") for name in names),
        _edge("ShopError", "python:external:0-0:Exception:external_symbol", "extends", resolved=False),
        _edge("Stand", "python:shop:0-0:Ledger:external_symbol", "extends", resolved=False),
        *(_edge(src, dst, "extends") for src, dst in (
            ("Sub", "Ledger"), ("Both", "Mixin"), ("Both", "Ledger"))),
        _open(f"{own}.__init__", "__init__", super_receiver=True, enclosing_class_id=own),
        *([] if own == "Ledger" else [_writes("Ledger.__init__", 7)]),
    ]
    effects = _impact(nodes, edges, f"{own}.__init__")["effects"]
    assert _names(effects["possible_calls"]) == runs
    if own != "Ledger":
        callers = _impact(nodes, edges, "Ledger.__init__")["possible_callers"]
        assert _names(callers) == ([f"{own}.__init__"] if runs else [])


@pytest.mark.parametrize(("page", "language"), [("docs/stripe.md", "markdown"), ("stripe.html", "html")])
def test_a_page_named_after_a_library_does_not_make_it_the_repositorys(
    page: str, language: str,
) -> None:
    call = _library("bill", "stripe", "record", 2)
    nodes = [
        _node("bill"),
        _node(f"{language}:{page}:1-1:file:file", page, kind="file", language=language),
        {**_node(call["dst"], "", kind="external_symbol"), "meta": {"external_boundary": True}},
    ]
    effects = _impact(nodes, [call], "bill")["effects"]
    assert effects["unknown"]["modules"]["shown"] == ["stripe"]
    assert effects["unresolved_calls"] == 0


@pytest.mark.parametrize(("language", "value", "runs"), [
    ("python", {"receiver_builtin_value": True}, False),
    ("java", {"receiver_origin": {"kind": "builtin_value"}}, False),
    # Kotlin can add a function to a String.
    ("kotlin", {"receiver_origin": {"kind": "builtin_value"}}, True),
])
def test_a_call_on_a_value_of_the_language_runs_no_function_here(
    language: str, value: Row, runs: bool,
) -> None:
    """``", ".join(names)`` beside the repository's own ``URL.join``."""
    nodes = [_node("main", language=language), _node("URL.join", kind="method", language=language)]
    call = _open("main", "join", evidence_lang=language, **value)
    assert _names(_impact(nodes, [call], "URL.join")["possible_callers"]) == ["main"] * runs
    effects = _impact(nodes, [call], "main")["effects"]
    assert (effects["unresolved_calls"], effects["unmatched"]["calls"]) == (int(runs), 0)


def test_a_c_files_headers_bind_no_call() -> None:
    """The slot of a C call lists what the file includes, its own headers too."""
    c = {"language": "c"}
    nodes = [_node("main", "main.c", **c), _node("put", "a.c", 3, **c),
             {**_node("c:src/log.h:1-1:LOG:function", "src/log.h", **c), "name": "level"}]
    edges = [_edge("c:src/log.h:1-1:LOG:function", "put")]
    for line, (name, headers) in enumerate([
        ("put", "stdio.h"), ("fopen", "log.h,stdio.h"), ("LOG", "log.h"), ("zmq_send", "log.h,zmq.h"), ("isdigit", "ctype.h"),
    ], 1):
        edge = _library("main", headers, name, line)
        dst = f"c:external:0-0:{name}:external_symbol"
        edges.append({**edge, "dst": dst, "meta": {**edge["meta"], "evidence_lang": "c"},
                      "dst_ref": {**edge["dst_ref"], "lang": "c"}})
        nodes.append({**_node(dst, "", kind="external_symbol"), "meta": {"external_boundary": True}})
    effects = _impact(nodes, edges, "main")["effects"]
    assert _names(effects["possible_calls"]) == ["put"]
    assert [call["primitive"] for call in effects["calls"]["shown"]] == ["stdio.fopen"]
    assert effects["unmatched"]["names"]["shown"] == ["LOG"]
    assert effects["unknown"] == {"calls": 1, "modules": {"total": 1, "shown": ["zmq"]}}


def test_a_call_tied_among_overloads_is_a_possible_caller() -> None:
    nodes = [_node("set", qualified_name="A.set", kind="method"),
             _node("set@2", line=5, qualified_name="A.set", kind="method"), _node("main", line=9)]
    edge = _edge("main", "x", line=10, resolved=False, candidates=["set", "set@2"])
    assert _names(_impact(nodes, [edge], "set")["possible_callers"]) == ["main"]
    # The call is drawn onto a real function, whose file is no outside module.
    edge["dst"] = "java:lib/A.java:1-1:set:method"
    assert _names(_impact(nodes, [edge], "set")["possible_callers"]) == ["main"]


# ---- effects


def test_the_nearest_site_of_each_boundary_and_the_number_of_sites() -> None:
    nodes = [_node("a"), _node("log", line=5), _node("up", line=8), _node("fake", "tests/fake.py")]
    edges = [
        _edge("a", "log", line=2), _edge("up", "a"), _writes("log", 6), _writes("log", 7, call_lines=[7, 8]),
        _library("a", "os", "getenv", 3), _writes("up", 9),
        _edge("a", "fake"), _library("fake", "subprocess", "run"),
    ]
    effects = _impact(nodes, edges, "a")["effects"]
    assert effects["status"] == "found"
    assert [
        (c["boundary"], c["caller"]["id"], c["line"], c["steps"], c["sites"])
        for c in effects["calls"]["shown"]
    ] == [("env_read", "a", 3, 0, 1), ("fs_write", "log", 6, 1, 3)]
    assert effects["calls"]["shown"][0]["path"] == []
    assert [(s["id"], s["from_line"]) for s in effects["calls"]["shown"][1]["path"]] == [("log", 2)]


def test_catalogues_are_asked_for_the_languages_on_the_way_alone() -> None:
    asked: list[set[str]] = []

    def catalogs(languages: set[str]) -> tuple[Row, Collection[str]]:
        asked.append(set(languages))
        return _catalogs(languages)

    nodes = [_node("a"), _node("go_b", "b.go", language="go")]
    build_impact({"nodes": nodes, "edges": [_writes("a")]}, ["a"], catalogs, max_hops=2, limit=0)
    assert asked == [{"python"}]


def test_each_boundary_has_a_row_before_any_has_two() -> None:
    nodes = [_node("a"), _node("log", line=5)]
    edges = [_library("a", "os", "getenv", 2), _library("a", "os", "environ", 3),
             _library("a", "os", "listdir", 4), _edge("a", "log", line=5),
             _library("log", "os", "mkdir", 6), _library("log", "os", "remove", 7)]
    calls = _impact(nodes, edges, "a")["effects"]["calls"]["shown"]
    assert [call["primitive"] for call in calls] == [
        "os.getenv", "os.listdir", "os.mkdir", "os.environ", "os.remove"]


def test_a_call_that_two_producers_name_is_one_row() -> None:
    """The code writes ``warnings.warn``; the type backend finds it in ``_warnings``."""
    backend = {"evidence_type": "scip_occurrence_ref"}
    nodes = [_node("a"), _node("b", line=20)]
    edges = [
        _library("a", "_warnings", "warn", 3, call_lines=[3, 9], **backend),
        _library("a", "warnings", "warn", 3, call_lines=[3, 9]),
        # The analyzer names two calls on one line: two calls.
        _library("a", "os", "open", 5), _library("a", "builtins", "open", 5),
        _edge("a", "b", line=6),
        # What the backend alone names, here on a line of its own, is kept.
        _library("b", "warnings", "warn", 21), _library("b", "_warnings", "warn", 21, call_lines=[21, 22], **backend),
    ]
    calls = _impact(nodes, edges, "a")["effects"]["calls"]["shown"]
    assert sorted((c["primitive"], c["caller"]["id"], c["line"], c["sites"]) for c in calls) == [
        ("_warnings.warn", "b", 22, 1), ("builtins.open", "a", 5, 1), ("os.open", "a", 5, 1),
        ("warnings.warn", "a", 3, 3),
    ]


def test_code_at_module_level_is_not_on_the_way_forward() -> None:
    nodes = [_node("a"), _node("Box", line=5, kind="class")]
    edges = [_edge("a", "Box", "instantiates"), _writes("Box", 6)]
    assert _impact(nodes, edges, "a")["effects"]["status"] == "none_found"
    # Asked about the type itself, its body counts.
    assert _impact(nodes, edges, "Box")["effects"]["status"] == "found"


def test_an_unresolved_call_on_the_way_says_what_it_may_lead_to() -> None:
    nodes = [
        _node("checkout"), _node("finish", line=5), _node("Store.save", line=9, kind="method"),
        _node("write", line=12), _node("Memo.save", line=15, kind="method"),
        _node("Fake.save", "tests/fake.py", kind="method"), _node("Box", line=20, kind="class"),
    ]
    edges = [
        _edge("checkout", "finish", line=3), _open("checkout", "save", 2), _open("finish", "save", 6),
        _edge("Store.save", "write"), _writes("write", 13), _writes("Box", 21),
    ]
    effects = _impact(nodes, edges, "checkout")["effects"]
    assert (effects["status"], effects["unresolved_calls"]) == ("none_found", 2)
    assert effects["unknown"]["calls"] == 0
    assert [
        (c["id"], c["caller"]["id"], c["from_line"], c["sites"], c["reaches"])
        for c in effects["possible_calls"]["shown"]
    ] == [("Store.save", "checkout", 2, 2, ["fs_write"]), ("Memo.save", "checkout", 2, 2, [])]

    # A function the walk reaches anyway is no news.
    again = _impact(nodes, [*edges, _edge("finish", "Store.save")], "checkout")["effects"]
    assert [c["id"] for c in again["possible_calls"]["shown"]] == ["Memo.save"]


def test_a_call_that_fits_nothing_is_counted_and_named() -> None:
    nodes = [_node("lost"), _node("deep", line=5), _node("Fake.send_all", "tests/fake.py", kind="method"),
             _node("shout", line=9)]
    edges = [
        _edge("lost", "deep", line=3), _open("deep", "execute", 6), _open("deep", "execute", 7),
        # A function calling its own name on another object (``cursor.execute``).
        _open("lost", "send_all", 2), _open("lost", "lost", 4),
        # A second producer tied the call on this line.
        _open("lost", "deep", 3),
        # A value of the language runs nothing of this repository's.
        _open("lost", "strip", receiver_builtin_value=True),
        _open("lost", "strip", receiver_origin={"kind": "builtin_value"}),
        _open("lost", "trim", evidence_lang="java", receiver_type_hint="String"),
        # Unless the repository adds the function to that type.
        _open("lost", "shout", evidence_lang="csharp", receiver_type_hint="string"),
        # A type parameter is no type outside the tree.
        _open("lost", "put_twice", 11, receiver_type_hint="S"),
    ]
    effects = _impact(nodes, edges, "lost")["effects"]
    assert (effects["status"], effects["unresolved_calls"]) == ("none_found", 0)
    assert effects["unmatched"] == {"calls": 6, "names": {
        "total": 5, "shown": ["shout", "send_all", "lost", "put_twice", "execute"]}}


def test_a_name_read_from_a_module_is_an_outside_system() -> None:
    """``os.environ["HOME"]``: no call, and it reads the environment."""
    read = {**_library("home", "os", "environ"), "type": "module_attr_ref"}
    effects = _impact([_node("home")], [read], "home")["effects"]
    assert [(c["boundary"], c["primitive"]) for c in effects["calls"]["shown"]] == [
        ("env_read", "os.environ")]
    assert effects["unmatched"]["calls"] == 0


def test_a_call_into_a_library_that_was_not_read_is_unknown() -> None:
    edges = [_library("a", "leftpad", "pad", 2), _library("a", "shop.core", "go", 3),
             _library("up", "elsewhere", "go")]
    nodes = [_node("a"), _node("up", line=4)]
    for edge in edges:
        stub = _node(edge["dst"], "", kind="external_symbol")
        nodes.append({**stub, "meta": {"external_boundary": True}})
    # Its own package is no library.
    effects = _impact(nodes, edges, "a", packages=frozenset({"shop"}))["effects"]
    assert effects["status"] == "none_found"
    assert effects["unknown"] == {"calls": 1, "modules": {"total": 1, "shown": ["leftpad"]}}


def test_what_a_reader_can_act_on_is_named_first() -> None:
    """A library before the standard library's modules; a name that only this
    code uses before one that every ``dict`` has."""
    nodes, edges = [_node("a")], [_open("a", "pop", 5), _open("a", "handler", 6),
                                  _open("a", "push", 7, stdlib_member_name=True), _open("a", "app", 8)]
    for line, (module, ecosystem) in enumerate([
        ("http.cookiejar", "stdlib"), ("zstandard", "third_party"), ("brotli", None),
    ], 1):
        edge = _library("a", module, "go", line)
        edges.append(edge)
        nodes.append({**_node(edge["dst"], "", kind="external_symbol"),
                      "meta": {"external_boundary": True, "ecosystem": ecosystem}})
    effects = _impact(nodes, edges, "a")["effects"]
    assert effects["unknown"]["modules"]["shown"] == ["brotli", "zstandard", "http.cookiejar"]
    assert effects["unmatched"]["names"]["shown"] == ["handler", "app", "pop", "push"]


def test_a_language_without_a_catalogue_is_not_checked() -> None:
    odd = "nolang"
    nodes = [_node("a", language=odd), _node("b", line=2), _node("c", line=3, language=odd)]
    effects = _impact(nodes, [], "a")["effects"]
    assert (effects["status"], effects["languages_without_catalogue"]) == ("not_checked", [odd])
    # Another language on the way was looked at; one off the way is not named.
    effects = _impact(nodes, [_edge("a", "b")], "a")["effects"]
    assert (effects["status"], effects["languages_without_catalogue"]) == ("none_found", [odd])
    assert _impact(nodes, [], "b")["effects"]["languages_without_catalogue"] == []

    called = {**_open("a", "c"), "meta": {"callee_name": "c", "evidence_lang": odd}}
    assert _impact(nodes, [called], "a")["effects"]["possible_calls"]["shown"][0]["reaches"] is None


# ---- the answer as a whole


def test_a_list_is_cut_and_its_total_is_not() -> None:
    nodes = [_node("a")] + [_test(f"test_{n:03}", n + 1) for n in range(150)]
    edges = [_edge(f"test_{n:03}", "a") for n in range(150)]
    assert _impact(nodes, edges, "a")["tests"]["groups"]["shown"][0]["tests"]["total"] == 150
    cut = _impact(nodes, edges, "a", limit=5)["tests"]
    assert cut["by_steps"] == {"1": 150}
    tests = cut["groups"]["shown"][0]["tests"]
    assert (tests["total"], len(tests["shown"])) == (150, 5)


def test_the_order_of_the_map_does_not_show() -> None:
    edges = [*SHOP_EDGES, _open("hub", "prepare"), _writes("merge", 6), _open("merge", "hub", 7)]
    assert _impact(SHOP, edges, "merge") == _impact(SHOP[::-1], edges[::-1], "merge")


def test_a_map_with_gaps_is_answered() -> None:
    """No place, no line, no way a target was chosen: an older map's nodes and edges."""
    bare = {"id": "a", "name": "a", "kind": "function"}
    user = {"id": "u", "name": "u", "kind": "function", "path": None, "span": None, "meta": None}
    answer = _impact([bare, user], [{"src": "u", "dst": "a", "type": "calls"}], "a")
    assert answer["other_callers"]["shown"] == [{
        "id": "u", "name": "u", "kind": "function", "language": None, "path": "", "line": None,
        "relation": "calls", "basis": "inferred",
    }]
    assert answer["effects"]["status"] == "none_found"


# ---- one symbol or several


def _spanned(name: str, first: int, last: int, col: int = 0, **more: Any) -> Row:
    node = _node(name, "a.js", first, last, language="javascript", **more)
    node["span"].update(start_col=col, end_col=col + 1)
    return node


@pytest.mark.parametrize(("nodes", "groups"), [
    # Overloads in one class, and at the top of one file.
    ([_spanned("C", 1, 9, kind="class"), _spanned("get", 2, 3), _spanned("get@2", 4, 5)],
     [["get", "get@2"]]),
    ([_spanned("get", 2, 3), _spanned("get@2", 4, 5)], [["get", "get@2"]]),
    # A function of the same name inside each of two functions.
    ([_spanned("one", 1, 4), _spanned("get", 2, 3), _spanned("two", 5, 8), _spanned("get@2", 6, 7)],
     [["get"], ["get@2"]]),
    # The smallest span around counts, not the first.
    ([_spanned("outer", 1, 20), _spanned("one", 1, 9), _spanned("get", 2, 3), _spanned("get@2", 11, 12)],
     [["get"], ["get@2"]]),
    # On one line, the columns tell.
    ([_spanned("one", 1, 1, 0), _spanned("get", 1, 1, 0), _spanned("get@2", 1, 1, 40)],
     [["get", "get@2"]]),
    ([_spanned("get", 2, 3)], [["get"]]),
])
def test_one_qualified_name_in_one_file(nodes: list[Row], groups: list[list[str]]) -> None:
    ids = [node["id"] for node in nodes if node["name"] == "get"]
    assert same_declaration_groups(ids[::-1], nodes, []) == groups


def test_names_files_and_object_literals_keep_symbols_apart() -> None:
    nodes = [_node("get", "a.py"), _node("get@2", "b.py"),
             _node("get@3", "b.py", 5, qualified_name="C.get")]
    assert same_declaration_groups(["get", "get@2", "get@3"], nodes, []) == [
        ["get"], ["get@2"], ["get@3"]]
    # ``users = { list() {} }`` and ``pets = { list() {} }`` in one file.
    nodes = [_node("list", "a.js", 2), _node("list@2", "a.js", 6)]
    held = _edge("f", "list", "references", evidence_type="object_field_reference")
    assert same_declaration_groups(["list", "list@2"], nodes, [held]) == [["list"], ["list@2"]]


def test_an_unresolved_construction_is_reported_both_ways() -> None:
    """``shop.Client()`` through the package's own name: on no path, and said."""
    nodes = [
        _node("Client", "client.py", kind="class"), _node("Client.__init__", "client.py", 2, kind="method"),
        _node("save", "client.py", 9), _test("test_client", 4), _node("run", "run.py", 1),
    ]
    made = {"callee_name": "Client", "evidence_lang": "python"}
    stand_in = "python:shop:0-0:Client:external_symbol"
    shop = frozenset({"shop"})
    edges = [
        _edge("Client", "Client.__init__", "contains"), _edge("Client.__init__", "save"), _writes("save"),
        _edge("test_client", stand_in, "instantiates", 5, resolved=False, **made),
        _edge("run", stand_in, "instantiates", 2, resolved=False, **made),
    ]
    answer = _impact(nodes, edges, "Client.__init__", packages=shop)
    assert answer["tests"]["by_steps"] == {}
    assert [(r["id"], r["from_line"]) for r in answer["possible_callers"]["shown"]] == [
        ("test_client", 5), ("run", 2),
    ]
    effects = _impact(nodes, edges, "run", packages=shop)["effects"]
    assert (effects["status"], effects["unresolved_calls"]) == ("none_found", 1)
    assert [(r["id"], r["sites"], r["reaches"]) for r in effects["possible_calls"]["shown"]] == [
        ("Client.__init__", 1, ["fs_write"]),
    ]
