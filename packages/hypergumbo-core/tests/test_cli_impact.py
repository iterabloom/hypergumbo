# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/commands/impact.py, packages/hypergumbo-core/src/hypergumbo_core/cli_parser.py
"""``hypergumbo impact SYMBOL`` as a user runs it: the name, the text, the exit code.

The maps are written by hand with the helpers of ``test_impact_model`` (a
node's id is its name, or ``name@2``) and handed over with ``--input``. What the answer holds
is tested there; here, how a name finds its symbol, what is said of the survey,
and how the document is printed.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.commands import impact
from hypergumbo_core.commands.impact import render_text
from hypergumbo_core.ranking import STATIC_TEST_REACH_BLIND_SPOT
from hypergumbo_core.schema import IMPACT_SCHEMA_VERSION, SCHEMA_VERSION
from test_impact_model import _edge, _library, _node, _open, _test, _writes

Row = dict[str, Any]


def _stand_in(name: str, module: str = "external") -> Row:
    i = f"python:{module}:0-0:{name}:external_symbol"
    return {**_node(i, "", kind="external_symbol"), "name": name}


class Run:
    """One run of the command over a hand-written map."""

    def __init__(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.tmp_path, self.capsys = tmp_path, capsys

    def __call__(
        self, nodes: list[Row], edges: list[Row], *argv: str, code: int = 0, **survey: Any,
    ) -> tuple[str, str]:
        path = self.tmp_path / "map.json"
        path.write_text(json.dumps({
            "schema_version": SCHEMA_VERSION, "nodes": nodes, "edges": edges, **survey,
        }))
        self.capsys.readouterr()
        try:
            got = main(["impact", *argv, "--path", str(self.tmp_path), "--input", str(path)])
        except SystemExit as stop:
            got = stop.code
        out, err = self.capsys.readouterr()
        assert got == code, (out, err)
        return out, err

    def document(
        self, nodes: list[Row], edges: list[Row], *argv: str, code: int = 0, **survey: Any,
    ) -> Row:
        out, _err = self(nodes, edges, *argv, "--format", "json", code=code, **survey)
        answer: Row = json.loads(out)
        return answer

    def text(self, *args: Any, **more: Any) -> str:
        """The answer, without the closing summary every command prints."""
        out, _err = self(*args, **more)
        return out.partition("\n[hypergumbo impact]")[0]


@pytest.fixture
def run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Run:
    return Run(tmp_path, capsys)


# ---- the text


SHOP = [
    _node("merge", "core.py", 5), _node("Session", "core.py", 20, 40, kind="class"),
    _node("Session.__init__", "core.py", 22, kind="method"),
    _node("Session.prepare", "core.py", 25, kind="method"), _node("log", "core.py", 12),
    _node("hub", "hub.py", 4), _node("file", "jobs.py", 1, 90, kind="file"),
    _node("late", "jobs.py", 7),
    _test("test_direct", 18), _test("test_prepare", 22), _test("test_hub", 30),
    _node("sess", "tests/test_app.py", 7, mark="test_fixture"),
]
SHOP_EDGES = [
    _edge("Session", "Session.__init__", "contains"),
    _edge("Session.__init__", "merge", line=23), _edge("Session.prepare", "merge", line=26),
    _edge("hub", "merge", line=5), _edge("test_direct", "merge", line=19),
    _edge("test_prepare", "Session", "instantiates", 23),
    _edge("test_prepare", "Session.prepare", line=24, by="receiver_type"),
    _edge("test_hub", "late", line=31), _edge("late", "hub", line=8), _edge("sess", "hub", line=8),
    _edge("file", "merge", line=88), _open("jobs", "merge", 3),
    _edge("merge", "log", line=9), _writes("log", 14),
]


def test_the_whole_text(run: Run) -> None:
    text = run.text([*SHOP, _node("jobs", "jobs.py", 2)], SHOP_EDGES, "merge")
    assert text == f"""\
merge (function)                                      core.py:5
From {run.tmp_path}/map.json; not compared with the files on disk.

2 tests found within 2 steps.
1 more is farther, from 3 steps away (--max-hops 3).

1 test directly
  test_direct                                         tests/test_app.py:18
    line 19 calls merge                               core.py:5

1 test through Session.__init__                       core.py:22
  test_prepare                                        tests/test_app.py:22
    line 23 constructs, running Session.__init__      core.py:22
    line 23 calls merge                               core.py:5

1 test through Session.prepare                        core.py:25
  test_prepare                                        tests/test_app.py:22
    line 24 calls Session.prepare                     core.py:25
    line 26 calls merge                               core.py:5

A test that goes through several callers is listed under each.

Also reached from other test code, or from the body of a file or a type
(which tests the set-up code runs for is not known here)
  <module level>                                      jobs.py  in the file's own body
  sess                                                tests/test_app.py:7  set-up, 2 steps away

Used by, with no test found within 2 steps
  hub                                                 hub.py:4

Calls that may reach it: the name fits, but what they run is not known. Not counted above
  jobs                                                jobs.py:3

Outside systems on paths forward from merge (whether a run takes the path is not known)
  fs_write  builtins.open                             core.py:14  in log, 1 step away

These are paths in the code, not test results.
Tests that reach code through dynamic dispatch, reflection, a macro or another process are not seen.
Calls this survey could not resolve are not followed either.
"""


def test_the_text_says_nothing_the_document_does_not(run: Run) -> None:
    for argv in (["merge"], ["Session"], ["merge", "--limit", "1", "--max-hops", "3"]):
        text = run.text(SHOP, SHOP_EDGES, *argv)
        assert render_text(run.document(SHOP, SHOP_EDGES, *argv)) + "\n" == text


def test_the_document(run: Run) -> None:
    out, err = run(SHOP, SHOP_EDGES, "merge", "--format", "json")
    answer = json.loads(out)
    assert "[hypergumbo impact]" in err
    assert list(answer) == [
        "schema_version", "view", "status", "message", "query", "survey", "choices", "targets",
        "tests", "other_callers", "also_reached_by", "possible_callers", "effects",
    ]
    assert (answer["schema_version"], answer["view"]) == (IMPACT_SCHEMA_VERSION, "impact")
    assert (answer["status"], answer["message"]) == ("answered", None)
    assert answer["query"] == {"symbol": "merge", "file": None, "max_hops": 2, "limit": 5}
    assert answer["choices"] == {"total": 0, "shown": []}


def test_the_nearest_tests_when_none_is_near(run: Run) -> None:
    names = ["a", "b", "c", "d"]
    nodes = [_node(name) for name in names] + [_test("test_one", 1), _test("test_two", 2)]
    edges = [_edge(src, dst) for dst, src in zip(names, [*names[1:], "test_one"], strict=True)]
    text = run.text(nodes, edges, "a")
    assert "No test found within 2 steps. The nearest is 4 steps away: 1 test." in text
    assert (
        "1 test.\nNearest does not mean most relevant: a text search in the tests may serve better.\n"
    ) in text
    assert "Nearest does" not in run.text(nodes, edges, "c")
    assert "Nearest does" in run.text(nodes, edges, "a", "--max-hops", "5")
    assert "farther" not in text
    edges += [_edge("test_two", "d")]
    text = run.text(nodes, edges, "a", "--max-hops", "1")
    assert "No test found within 1 step. The nearest are 4 steps away: 2 tests." in text


def test_a_caller_that_does_not_simply_call_says_so(run: Run) -> None:
    """``Repo.save`` does not call ``CachedRepo.save``: a call of it may run that."""
    nodes = [_node("f"), _node("b", line=2), _node("Repo.save", line=3, kind="method"),
             _node("d", line=4), _node("e", line=5)]
    edges = [_edge("b", "f"), _edge("Repo.save", "f", "dispatches_to"), _edge("d", "f", "references")]
    text = run.text(nodes, [*edges, _edge("e", "f", by="name")], "f")
    assert (
        "\nUsed by\n"
        "  b                                                   app.py:2\n"
        "  Repo.save                                           app.py:3  may dispatch to it\n"
        "  d                                                   app.py:4  passes or stores it\n"
        "  e                                                   app.py:5  (inferred)\n"
    ) in text
    assert "\n(inferred): found by a name" in text
    assert "(inferred)" not in run.text(nodes, edges[:1], "f")


def test_a_cut_list_says_how_much_was_left_out(run: Run) -> None:
    callers = [_node(f"use{i}", "use.py", i) for i in range(1, 4)]
    tests = [_test(f"test_{i}", i) for i in range(1, 8)]
    edges = [_edge(caller["id"], "f") for caller in callers]
    edges += [_edge(test["id"], caller["id"]) for test in tests for caller in callers[:2]]
    nodes = [_node("f"), *callers, *tests]
    text = run.text(nodes, edges, "f", "--limit", "1")
    assert "\n  and 6 more (--limit 0 lists all)\n" in text
    assert "\nand 1 more group (--limit 0 lists all)\n" in text
    assert "7 tests found within 2 steps." in text
    assert "7 tests through use1" in text
    everything = run.text(nodes, edges, "f", "--limit", "0")
    assert "--limit" not in everything
    assert "2 more groups" in run.text(
        [*nodes, _test("test_0")], [*edges, _edge("test_0", "use3")], "f", "--limit", "1")


def test_a_thin_survey_is_said_beside_the_tests_it_found(run: Run) -> None:
    nodes = [_node("f"), *(_test(f"test_{i}", i) for i in range(5))]
    edges = [_edge("test_0", "f")]
    said = "tests in this survey {} a path into python code under test, so "
    said += "others may reach it unseen."
    assert "Only 1 of the 5 " + said.format("has") in run.text(nodes, edges, "f")
    edges.append(_edge("test_1", "f"))
    assert "Only 2 of the 5 " + said.format("have") in run.text(nodes, edges, "f")
    assert "Only" not in run.text(nodes[:5], edges, "f")  # half of four
    edges.append(_edge("test_2", "f"))
    assert "Only" not in run.text(nodes, edges, "f")


BLIND = (
    STATIC_TEST_REACH_BLIND_SPOT[0].upper() + STATIC_TEST_REACH_BLIND_SPOT[1:] + ".\n"
    "Calls this survey could not resolve are not followed either.\n"
)


@pytest.mark.parametrize(("tied", "said"), [
    (1, "1 of the 2 tests in this survey has a path into python code under test."),
    (2, "2 of the 2 tests in this survey have a path into python code under test."),
])
def test_no_test_found_is_not_no_test(run: Run, tied: int, said: str) -> None:
    nodes = [_node("f"), _node("g"), _node("h"), _test("test_0"), _test("test_1", 2)]
    edges = [_edge("h", "f"), *(_edge(f"test_{i}", "g") for i in range(tied))]
    text = run.text(nodes, edges, "f")
    assert (
        "No path from a recognised test to f was found. That is not evidence that no test runs it.\n"
        + BLIND + said + "\n"
    ) in text
    assert "\nUsed by\n  h " in text
    for claim in ("untested", "no tests exist", "safe to change", "not test results"):
        assert claim not in text


def test_a_survey_that_cannot_tell(run: Run) -> None:
    nodes = [_node("f"), _test("test_0"), _test("test_1", 2)]
    assert (
        "Tests: not known. None of the 2 tests in this survey has a path into "
        "python code under test,\nso it cannot say which tests reach f.\n"
    ) in run.text(nodes, [], "f")
    assert (
        "Tests: not known. The one test in this survey has no path into python "
        "code under test,\n"
    ) in run.text(nodes[:2], [], "f")
    assert (
        "No test function was recognised in this survey. "
        "If tests were left out of it (-e), it cannot say.\n"
    ) in run.text(nodes[:1], [], "f")


def test_each_kind_of_step_has_its_words(run: Run) -> None:
    nodes = [
        _test("test_it", 1), _node("Port.get", kind="method"), _node("Disk.get", kind="method"),
        _node("wrap"), _node("held"), _node("deco"), _node("rpc"), _node("Box", kind="class"),
        _node("make"),
    ]
    edges = [
        _edge("test_it", "Port.get", line=3), _edge("Port.get", "Disk.get", "dispatches_to", None),
        _edge("Disk.get", "wrap", "wraps", 4), _edge("wrap", "held", "references", 5),
        _edge("held", "deco", "decorated_by", 6),
        _edge("deco", "rpc", "implements", 7, protocol="grpc"), _edge("rpc", "Box", "instantiates", 8),
    ]
    text = run.text(nodes, edges, "Box")
    assert [line.split("  ")[0] for line in text.replace("\n    ", "\n@").splitlines()
            if line.startswith("@")] == [
        "@line 3 calls Port.get", "@may dispatch to Disk.get (inferred)", "@line 4 wraps wrap (inferred)",
        "@line 5 passes or stores held (inferred)", "@line 6 is decorated by deco (inferred)",
        "@line 7 is implemented over gRPC by rpc (inferred)", "@line 8 constructs Box",
    ]
    assert text.startswith("Box (class) and its methods ")
    assert text.endswith(
        "(inferred): found by a name, a type or a stored function; the line may run something else.\n")


def test_one_of_several_constructors(run: Run) -> None:
    java = {"language": "java"}
    nodes = [
        _node("Money", kind="class", **java), _node("Money@a", kind="constructor", line=2, **java),
        _node("Money@b", kind="constructor", line=5, **java),
        _node("keeps", "src/test/MoneyTest.java", mark="test_function", **java),
    ]
    edges = [
        _edge("Money", "Money@a", "contains"), _edge("Money", "Money@b", "contains"),
        _edge("keeps", "Money", "instantiates", 8),
    ]
    assert "line 8 constructs, may run Money (one of 2, inferred)" in run.text(nodes, edges, "Money@b")


def test_a_function_without_a_name_is_said_by_its_place(run: Run) -> None:
    js = {"language": "javascript"}
    nodes = [
        _node("add", "cart.js", **js), _node("_cb_it", "cart.test.js", 4, **js),
        _node("_cb_anonymous", "run.js", 9, **js),
    ]
    text = run.text(nodes, [_edge("_cb_it", "add", line=5), _edge("_cb_anonymous", "add")], "add")
    assert "\n  function passed to it()                             cart.test.js:4\n" in text
    assert "\n  unnamed function                                    run.js:9\n" in text


def test_the_body_of_a_file_or_a_type(run: Run) -> None:
    nodes = [
        _node("add"), _node("Cart", line=9, kind="class"),
        _node("spec", "spec/cart_spec.rb", kind="file", language="ruby"),
    ]
    text = run.text(nodes, [_edge("spec", "add", line=5), _edge("Cart", "add")], "add")
    assert text.count("run at load") == 0
    assert (
        "No test function was recognised in this survey. If tests were left out of it (-e), it "
        "cannot say.\n\n"
        "Also reached from other test code, or from the body of a file or a type\n"
        "(the test blocks of a test file may be tests this survey does not name)\n"
        "  Cart                                                app.py:9  in the type's own body\n"
        "  <module level>                                      spec/cart_spec.rb  in the file's own body\n"
    ) in text


def test_a_call_in_the_body_of_a_file_has_its_line(run: Run) -> None:
    nodes = [_node("f"), _node("file", "jobs.py", kind="file")]
    text = run.text(nodes, [_open("file", "f", 88)], "f")
    assert "\n  <module level>                                      jobs.py:88\n" in text


def test_a_constructor_runs_the_body_of_its_type(run: Run) -> None:
    java = {"language": "java"}
    nodes = [_node("Cfg", kind="class", **java), _node("Cfg.Cfg", line=3, kind="constructor", **java),
             _node("read", line=9, **java), _node("near", line=20, **java),
             _node("makes", "src/test/T.java", mark="test_function", **java)]
    edges = [_edge("Cfg", "Cfg.Cfg", "contains"), _edge("Cfg", "read", line=2),
             _edge("near", "Cfg.Cfg", line=21), _edge("makes", "near", line=5)]
    text = run.text(nodes, edges, "read")
    assert "\n    runs the body of Cfg " in text


def test_a_helper_and_a_possible_call_onto_a_caller(run: Run) -> None:
    nodes = [
        _node("f"), _node("g"), _test("test_other", 1), _test("test_dyn", 5),
        _node("build", "tests/util.py"), _node("kit", "tests/util.py", 9),
    ]
    edges = [
        _edge("g", "f"), _edge("build", "g"), _open("test_dyn", "g", 6), _edge("kit", "build"),
        _edge("test_other", "elsewhere"),
    ]
    text = run.text([*nodes, _node("elsewhere")], edges, "f")
    assert "\n  build                                               tests/util.py:1  test helper, 2 steps away\n" in text
    assert (
        "\n  kit                                                 tests/util.py:9  "
        "test code, not recognised as a test, 3 steps away\n"
    ) in text
    assert "(which tests" not in text and "(the test blocks" not in text
    assert "\n  test_dyn                                            tests/test_app.py:6  may run g\n" in text


# ---- outside systems


def test_what_a_call_on_the_way_may_run(run: Run) -> None:
    nodes = [
        _node("checkout"), _node("Store.save", kind="method", line=5), _node("Memo.save", kind="method", line=9),
    ]
    edges = [_open("checkout", "save", 2), _writes("Store.save")]
    text = run.text(nodes, edges, "checkout")
    assert (
        "Outside systems: no known I/O call on the resolved paths from checkout.\n"
        "  1 call on the way is not resolved; by name it may run:\n"
        "    Store.save                                        app.py:5  reaches fs_write\n"
        "    and 1 more (--limit 0 lists all)\n"
    ) in text
    # One that leads to no known I/O is counted, not named.
    assert (
        "    Memo.save                                         app.py:9  no known I/O\n"
    ) in run.text(nodes, edges, "checkout", "--limit", "0")
    # Where none does, there is nothing to act on.
    assert "\nOutside systems: no known I/O call on the resolved paths from checkout.\n" in (
        text := run.text(nodes, edges[:1], "checkout"))
    assert "on the way" not in text
    edges.append(_open("checkout", "save", 3))
    text = run.text(nodes, edges, "checkout", "--limit", "1")
    assert "  2 calls on the way are not resolved; by name they may run:\n" in text
    assert "\n    and 1 more (--limit 0 lists all)\n" in text


def test_of_what_calls_may_run_three_are_named(run: Run) -> None:
    nodes = [_node("f"), *(_node(f"C{i}.go", kind="method", line=i) for i in range(1, 6))]
    edges = [_open("f", "go", 2), *(_writes(f"C{i}.go") for i in range(1, 6))]
    for limit, shown, more in (("5", 3, "and 2 more"), ("2", 2, "and 3 more"), ("0", 5, None)):
        text = run.text(nodes, edges, "f", "--limit", limit)
        assert text.count(".go  ") == shown
        assert ("(--limit 0 lists all)" in text) is (more is not None)
        assert more is None or f"\n    {more} (--limit 0 lists all)\n" in text


def test_a_call_nothing_here_fits_is_said(run: Run) -> None:
    text = run.text([_node("f")], [_open("f", "send_all")], "f")
    assert (
        "Outside systems: no known I/O call on the resolved paths from f.\n"
        "  1 call on the way is not resolved, and what it runs is not known: send_all.\n"
    ) in text
    edges = [_open("f", name, line) for line, name in enumerate("abcde", 1)]
    text = run.text([_node("f")], edges, "f")
    assert "  5 calls on the way are not resolved, and what they run is not known: a, b, c and 2 more.\n" in text
    assert "is not known: a, b, c, d, e.\n" in run.text([_node("f")], edges, "f", "--limit", "0")


def test_no_io_and_io_not_known(run: Run) -> None:
    nodes = [_node("f")]
    assert "Outside systems: no known I/O call on any path forward from f.\n" in run.text(nodes, [], "f")
    edges = [_library("f", "idna", "encode"), _library("f", "ipaddress", "ip_address", 2)]
    nodes += [
        {**_node(edge["dst"], "", kind="external_symbol"), "meta": {"external_boundary": True}}
        for edge in edges
    ]
    assert (
        "  I/O not known: 2 calls into idna, ipaddress, whose source was not analysed.\n"
    ) in run.text(nodes, edges, "f")
    assert "2 calls into idna and 1 more, whose" in run.text(nodes, edges, "f", "--limit", "1")


def test_a_language_without_a_catalogue(run: Run) -> None:
    nodes = [_node("f", language="cobol"), _node("g"), _node("h", language="cobol")]
    text = run.text(nodes, [], "f")
    assert "Outside systems: not known. hypergumbo has no I/O catalogue for cobol.\n" in text
    text = run.text(nodes, [_edge("g", "f")], "g")
    assert "no known I/O call on any path forward from g.\n  Not checked for cobol: no I/O catalogue." in text
    text = run.text(nodes, [_open("g", "f", evidence_lang="cobol")], "g")
    assert "    f                                                 app.py:1  its I/O is not known\n" in text


def test_a_node_without_a_language_or_a_place(run: Run) -> None:
    bare = {"id": "f", "name": "f", "kind": "function", "language": None, "path": "x.py"}
    text = run.text([bare, _test("test_a")], [], "f")
    assert text.startswith("f (function)                                          x.py\n")
    assert "into its language's code under test" in text


# ---- the name


def test_a_method_is_found_past_a_stand_in_of_its_name(run: Run) -> None:
    """One call nothing answered leaves a stand-in named ``prepare``."""
    prepare = _node("Session.prepare", kind="method", qualified_name="Session.prepare")
    nodes = [_stand_in("prepare"), prepare]
    assert run.document(nodes, [], "prepare")["targets"][0]["id"] == "Session.prepare"


def test_what_can_be_named(run: Run) -> None:
    """A variable that makes a call holds a function; other variables, files
    and a linker's stand-ins are not answered for."""
    nodes = [
        _node("useStore", kind="variable"), _node("LIMIT", kind="variable"), _node("g"),
        _node("app", kind="file"), _node("made", protocol_origin="http"),
    ]
    edges = [_edge("useStore", "g"), _edge("app", "g")]
    assert run.document(nodes, edges, "useStore")["targets"][0]["kind"] == "variable"
    for name in ("LIMIT", "app", "made"):
        assert run.document(nodes, edges, name, code=2)["status"] == "not_found"


def test_a_field_that_a_call_is_tied_to_can_be_named(run: Run) -> None:
    """``get = async () => {}`` in a class: the survey ties a call to the field."""
    nodes = [_node("Client.get", kind="field"), _node("use", line=9), _node("Client.url", kind="field")]
    edges = [_edge("use", "Client.get"), _edge("use", "Client.url", resolved=False)]
    answer = run.document(nodes, edges, "Client.get")
    assert [row["id"] for row in answer["other_callers"]["shown"]] == ["use"]
    assert run.document(nodes, edges, "Client.url", code=2)["status"] == "not_found"


def test_a_path_is_no_name_and_file_may_start_with_a_dot(run: Run) -> None:
    nodes = [_node("only", "shop/solo.py")]
    for path in ("shop/solo.py", "/solo.py"):
        assert run.document(nodes, [], path, code=2)["status"] == "not_found"
    assert run.document(nodes, [], "only", "--file", "./shop/solo.py")["status"] == "answered"
    assert run.document(nodes, [], "only", "--file", "olo.py", code=2)["status"] == "not_found"


def test_part_of_a_name_is_refused_with_the_names_that_hold_it(run: Run) -> None:
    nodes = [
        _node("apply_Discount", line=9), _node("discount", "app/pricing.py", 15),
        _node("Cart.add", kind="method"),
    ]
    out, err = run(nodes, [], "disc", code=2)
    assert out == ""
    assert err == (
        "No function, method, constructor or type named 'disc' is defined here.\n"
        "Similar names:\n"
        "  discount                                            function, app/pricing.py:15\n"
        "  apply_Discount                                      function, app.py:9\n"
    )
    _out, err = run(nodes, [], "disc", "--limit", "1", code=2)
    assert err.endswith("  and 1 more (--limit 0 lists all)\n")
    _out, err = run(nodes, [], "Basket.add", code=2)
    assert "Similar names:\n  Cart.add " in err


def test_a_name_defined_elsewhere(run: Run) -> None:
    nodes = [_stand_in("get", "requests"), _node("f", "a/cart.py"), _node("g", "a/minicart.py")]
    _out, err = run(nodes, [], "requests.get", code=2)
    assert err == (
        "No function, method, constructor or type named 'requests.get' is defined here.\n"
        "Try: hypergumbo search requests.get\n"
    )
    _out, err = run(nodes, [], "g", "--file", "cart.py", code=2)
    assert err == (
        "No function, method, constructor or type named 'g' is defined in a file ending 'cart.py'.\n"
        "Similar names:\n"
        "  g                                                   function, a/minicart.py:1\n"
    )


def test_overloads_are_answered_together(run: Run) -> None:
    nodes = [_node("put@1", line=1), _node("put@2", line=5), _node("use")]
    answer = run.document(nodes, [_edge("use", "put@2")], "put")
    assert [node["id"] for node in answer["targets"]] == ["put@1", "put@2"]
    assert [node["id"] for node in answer["other_callers"]["shown"]] == ["use"]


def test_every_choice_selects_its_symbol(run: Run) -> None:
    """Same name in two files, two classes and two functions of one file: each
    argument, split as a shell splits it, names that symbol and no other."""
    def named(i: str, path: str, line: int, end: int, name: str) -> Row:
        return {**_node(i, path, line, end), "name": name, "qualified_name": name}

    nodes = [
        named("1", "a/my cart.py", 1, 2, "add"), named("2", "b/cart.py", 1, 2, "add"),
        {**named("3", "c.py", 1, 2, "add"), "qualified_name": "Till.add"},
        named("4", "d.py", 1, 9, "one"), named("5 x", "d.py", 2, 3, "add"),
        named("6", "d.py", 11, 19, "two"), named("7", "d.py", 12, 13, "add"),
    ]
    answer = run.document(nodes, [], "add", code=2)
    assert answer["status"] == "ambiguous"
    assert answer["message"] == "'add' names 5 symbols."
    assert {key for key in ("tests", "effects", "other_callers", "possible_callers", "also_reached_by")
            if answer[key] is not None} == set()
    assert answer["targets"] == []
    chosen = {row["id"]: row["argument"] for row in answer["choices"]["shown"]}
    assert chosen == {
        "1": "add --file 'a/my cart.py'", "2": "add --file b/cart.py", "3": "Till.add",
        "5 x": "'5 x'", "7": "7",
    }
    for i, argument in chosen.items():
        assert [n["id"] for n in run.document(nodes, [], *shlex.split(argument))["targets"]] == [i]


def test_an_ambiguous_name_lists_its_choices(run: Run) -> None:
    nodes = [_node("f@1", "a/x.py"), _node("f@2", "b/x.py", 3), _node("f@3", "c/y.py")]
    out, err = run(nodes, [], "f", "--file", "x.py", code=2)
    assert out == ""
    assert err == (
        "'f' in a file ending 'x.py' names 2 symbols.\n"
        "Write one of these in its place:\n"
        "  f --file a/x.py                                     function, a/x.py:1\n"
        "  f --file b/x.py                                     function, b/x.py:3\n"
    )
    answer = run.document(nodes, [], "f", "--limit", "1", code=2)
    assert (answer["choices"]["total"], len(answer["choices"]["shown"])) == (3, 1)


# ---- the survey


def _survey_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("Incomplete survey: ")]


def test_what_the_survey_left_out_is_said(run: Run) -> None:
    nodes = [_node("f")]
    assert _survey_lines(run.text(nodes, [], "f", limits={"max_tier_applied": 3})) == []
    limits = {
        "partial_results_reason": "one or more passes crashed; results are partial",
        "failed_files": [{"path": "b.c"}, {"path": "a.c"}, {"path": "a.c"}],
        "max_files_per_analyzer": 9, "skipped_languages": ["perl", "ada"], "max_tier_applied": 1,
    }
    assert _survey_lines(run.text(nodes, [], "f", limits=limits)) == [
        "Incomplete survey: one or more passes crashed; results are partial.",
        "Incomplete survey: 2 files were read only in part or not at all: a.c and 1 more.",
        "Incomplete survey: at most 9 files of each language were read (--max-files 9).",
        "Incomplete survey: no ada, perl code was analysed.",
        "Incomplete survey: code from outside this project was left out (--max-tier 1).",
    ]
    one = {"failed_files": [{"path": "a.c"}]}
    assert _survey_lines(run.text(nodes, [], "f", limits=one)) == [
        "Incomplete survey: 1 file was read only in part or not at all: a.c.",
    ]


@pytest.mark.parametrize(("folder", "cached", "matches"), [
    ("cache", False, True), ("cache", True, True), ("repo", True, None),
])
def test_whether_the_survey_is_known_to_match_the_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], folder: str, cached: bool,
    matches: bool | None,
) -> None:
    """A survey this run made or found in the cache matches; one lying in the
    repository's root was compared with nothing."""
    for name in ("repo", "cache"):
        (tmp_path / name).mkdir()
    path = tmp_path / folder / "survey.json"
    path.write_text(json.dumps({"nodes": [_node("f")], "edges": []}))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(impact, "_get_or_run_analysis", lambda *_a, **_k: (path, cached, []))
        assert main(["impact", "f", str(tmp_path / "repo"), "--format", "json"]) == 0
        assert json.loads(capsys.readouterr().out)["survey"]["matches_tree"] is matches
        assert main(["impact", "f", str(tmp_path / "repo")]) == 0
        assert ("not compared with the files on disk" in capsys.readouterr().out) is (not matches)


def test_the_command_reads_the_manifest_and_hands_minimal_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """The name in ``package.json`` makes ``shop.Client()`` a call that may run
    this repository's ``Client``; ``--minimal`` reaches the survey."""
    (tmp_path / "package.json").write_text('{"name": "shop"}')
    path = tmp_path / "survey.json"
    client = _node("Client", "src/client.py", kind="class")
    made = _library("run", "shop", "Client", 2)
    path.write_text(json.dumps({
        "nodes": [client, _node("run", "run.py")], "edges": [{**made, "type": "instantiates"}],
    }))
    asked: list[object] = []

    def survey(*_args: object, **options: object) -> tuple[Path, bool, list[str]]:
        asked.append(options["minimal"])
        return path, True, []

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(impact, "_get_or_run_analysis", survey)
        for flags in ([], ["--minimal"]):
            assert main(["impact", "run", str(tmp_path), "--limit", "0", *flags]) == 0
    assert asked == [False, True]
    assert "by name it may run:\n    Client  " in capsys.readouterr().out


# ---- bad input


@pytest.mark.parametrize("flags", [
    ["--max-hops", "0"], ["--max-hops", "-1"], ["--max-hops", "x"], ["--limit", "-1"],
    ["--format", "yaml"], ["--io-primitives", "/nowhere/rows.yaml"],
])
def test_a_bad_flag_exits_2(run: Run, flags: list[str]) -> None:
    out, _err = run([_node("f")], [], "f", *flags, code=2)
    assert out == ""


def test_the_repositorys_text_does_not_act_on_the_terminal(run: Run) -> None:
    text = run.text([_node("f", "a\x1b[2K.py"), _node("g\nforged", "b.py")], [_edge("g\nforged", "f")], "f")
    assert "\x1b" not in text
    assert "a\\x1b[2K.py:1" in text
    assert "\n  g\\x0aforged " in text
