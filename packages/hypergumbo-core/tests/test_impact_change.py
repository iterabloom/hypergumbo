# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/commands/impact_change.py, packages/hypergumbo-core/src/hypergumbo_core/commands/impact_text.py
"""``build_change``: a set of changed files on a survey, and the text of the answer.

The maps are written by hand with the helpers of ``test_impact_model``. The
command on a repository is in ``test_cli_impact_change``.
"""
from __future__ import annotations

from typing import Any

from hypergumbo_core.changed_files import ChangedFile, Changes
from hypergumbo_core.commands.impact_change import build_change
from hypergumbo_core.commands.impact_text import render_change
from test_impact_model import _catalogs, _edge, _node, _open, _test, _writes

Row = dict[str, Any]


def _edited(
    path: str, *lines: tuple[int, int], gaps: tuple[int, ...] = (), new: str = "",
) -> ChangedFile:
    return ChangedFile(path, "edited", lines, gaps, b"", new.encode(), bool(gaps))


def _answer(
    nodes: list[Row], edges: list[Row], *files: ChangedFile, removed: Any = (),
    max_hops: int = 2, limit: int = 0,
) -> Row:
    by_id = {n["id"]: n for n in nodes}
    return build_change(
        {"nodes": nodes, "edges": edges}, Changes("c" * 40, files), removed, _catalogs,
        symbols=lambda ids: [[i] for i in sorted(ids)],
        choice=lambda group: {
            "id": group[0], "name": group[0], "argument": group[0],
            **{k: by_id[group[0]][k] for k in ("kind", "language", "path")},
            "line": by_id[group[0]]["span"]["start_line"]},
        max_hops=max_hops, limit=limit)


def _text(answer: Row, *incomplete: str, since: str = "HEAD") -> str:
    return render_change({
        "status": "answered", "query": {"since": since, "max_hops": 2, "limit": 0},
        "commit": "c" * 40,
        "survey": {"incomplete": list(incomplete)}, **answer})


def _symbols(answer: Row) -> dict[str, Row]:
    return {row["name"]: row for row in answer["change"]["symbols"]["shown"]}


# ---- which symbol a line belongs to


CODE = [
    _node("Box", "app.py", 1, 20, kind="class"),
    _node("Box.put", "app.py", 5, 10, kind="method"),
    _node("put._cb_0", "app.py", 7, 8), _node("take", "app.py", 30, 34),
]


def test_a_line_belongs_to_the_innermost_named_callable() -> None:
    for line, name in ((5, "Box.put"), (7, "Box.put"), (2, "Box"), (30, "take")):
        assert list(_symbols(_answer(CODE, [], _edited("app.py", (line, line))))) == [name]


def test_a_line_outside_everything_is_listed() -> None:
    answer = _answer(CODE, [], _edited("app.py", (25, 27), (40, 40), gaps=(22,)))
    assert answer["change"]["outside"]["shown"] == [
        {"path": "app.py", "lines": [[22, 22], [25, 27], [40, 40]]}]
    assert answer["change"]["symbols"]["total"] == 0
    assert answer["tests"]["with_tied_call"] is None and answer["effects"] is None


def test_a_line_taken_out_belongs_to_what_stood_around_it() -> None:
    assert list(_symbols(_answer(CODE, [], _edited("app.py", gaps=(31,))))) == ["take"]
    # Between the last line of a method and the next: the type.
    assert list(_symbols(_answer(CODE, [], _edited("app.py", gaps=(10,))))) == ["Box"]


def test_a_blank_line_belongs_to_nothing() -> None:
    """A method added with the blank line before it does not change its class."""
    text = "x\n" * 10 + " \n" + "x\n" * 30
    answer = _answer(CODE, [], _edited("app.py", (11, 11), (30, 30), new=text))
    assert list(_symbols(answer)) == ["take"]
    # Lines taken from the end of a method, which a blank line follows.
    answer = _answer(CODE, [], _edited("app.py", gaps=(10,), new=text))
    assert list(_symbols(answer)) == ["Box.put"]


def test_lines_taken_from_the_top_of_a_file() -> None:
    answer = _answer(CODE, [], _edited("app.py", gaps=(0,)))
    assert answer["change"]["outside"]["shown"] == [{"path": "app.py", "lines": [[1, 1]]}]


def test_a_test_class_stands_for_its_tests() -> None:
    path = "tests/test_app.py"
    nodes = [_node("TestBox", path, 1, 9, kind="class"), _test("TestBox.test_a", 3),
             _test("TestBox.test_b", 5), _node("TestBox._make", path, 7, kind="method")]
    new = _answer(nodes, [], _edited(path, (1, 9)))
    assert [r["name"] for r in new["change"]["changed_tests"]["shown"]] == [
        "TestBox.test_a", "TestBox.test_b"]
    assert list(_symbols(new)) == ["TestBox._make"] and new["change"]["outside"]["total"] == 0
    edited = _answer(nodes, [], _edited(path, (1, 1)))
    assert edited["change"]["outside"]["shown"] == [{"path": path, "lines": [[1, 1]]}]
    assert edited["change"]["symbols"]["total"] == edited["change"]["changed_tests"]["total"] == 0


def test_a_changed_test_helper_comes_last() -> None:
    nodes = [_node("run", "app.py", 1), _node("help", "tests/test_app.py", 9), _test("test_far", 1),
             _test("test_run", 2)]
    edges = [_edge("test_run", "run"), _edge("test_far", "help")]
    both = _answer(nodes, edges, _edited("app.py", (1, 1)), _edited("tests/test_app.py", (9, 9)))
    assert list(_symbols(both)) == ["run", "help"]
    assert (both["tests"]["cover"], both["tests"]["reached_symbols"]) == (1, 1)
    assert [t["name"] for t in both["tests"]["listed"]["shown"]] == ["test_run", "test_far"]
    alone = _answer(nodes, edges, _edited("tests/test_app.py", (9, 9)))
    assert (alone["tests"]["cover"], alone["tests"]["reached_symbols"]) == (1, 1)


def test_a_new_type_stands_for_its_methods() -> None:
    edges = [_edge("Box", "Box.put", "contains"), _edge("test_put", "Box.put")]
    answer = _answer([*CODE, _test("test_put")], edges, _edited("app.py", (1, 20)))
    assert list(_symbols(answer)) == ["Box"]
    assert _symbols(answer)["Box"]["change"] == "added"
    assert _symbols(answer)["Box"]["tests"]["nearest"] == 1


def test_an_edit_and_a_new_function() -> None:
    answer = _answer(CODE, [], _edited("app.py", (6, 6), (30, 34)))
    assert {n: r["change"] for n, r in _symbols(answer).items()} == {
        "Box.put": "edited", "take": "added"}


def test_a_change_in_an_unnamed_function_starts_there_too() -> None:
    """A test that runs the callback reaches the change, though not ``put``."""
    nodes, edges = [*CODE, _test("test_cb")], [_edge("test_cb", "put._cb_0")]
    inside = _answer(nodes, edges, _edited("app.py", (7, 7)))
    assert _symbols(inside)["Box.put"]["tests"]["total"] == 1
    beside = _answer(nodes, edges, _edited("app.py", (5, 5)))
    assert _symbols(beside)["Box.put"]["tests"]["total"] == 0


def test_an_unnamed_function_with_no_named_one_around_it() -> None:
    answer = _answer([_node("_cb_9", "app.py", 1, 3)], [], _edited("app.py", (2, 2)))
    assert list(_symbols(answer)) == ["_cb_9"]


def test_tests_and_test_code_are_told_apart() -> None:
    nodes = [_test("test_a", 3), _node("helper", "tests/test_app.py", 9), _node("run", "app.py", 1)]
    answer = _answer(nodes, [_writes("helper")], _edited("tests/test_app.py", (3, 3), (9, 9)))
    assert [r["name"] for r in answer["change"]["changed_tests"]["shown"]] == ["test_a"]
    assert _symbols(answer)["helper"]["test_code"] is True
    # What test code writes is not what the change can touch.
    assert answer["effects"] is None


def test_files_the_survey_does_not_hold() -> None:
    answer = _answer(
        CODE, [], ChangedFile("notes.txt", "added", ((1, 1),), (), None, b"x", False),
        ChangedFile("gone.py", "deleted", (), (), b"x", None, True))
    assert answer["change"]["files"] == 2
    assert answer["change"]["not_in_survey"]["shown"] == [{"path": "notes.txt", "status": "added"}]


# ---- the tests, over all changed symbols


def _three() -> tuple[list[Row], list[Row]]:
    nodes = [
        *(_node(n, "app.py", at) for n, at in (("a", 1), ("b", 2), ("c", 3), ("lonely", 4))),
        _node("far", "far.py", 1), _node("farther", "far.py", 2),
        *(_test(f"test_{n}", at) for at, n in enumerate(("one", "two", "three", "deep"), 1)),
    ]
    edges = [
        _edge("test_one", "a"), _edge("test_two", "a"), _edge("test_two", "b"),
        _edge("test_three", "b"), _edge("test_deep", "farther"), _edge("farther", "far"),
        _edge("far", "c"),
    ]
    return nodes, edges


def test_the_first_tests_between_them_reach_every_symbol() -> None:
    answer = _answer(*_three(), _edited("app.py", (1, 4)))
    tests = answer["tests"]
    listed = tests["listed"]["shown"]
    assert (tests["cover"], tests["reached_symbols"], tests["in_survey"]) == (2, 3, 4)
    assert [row["name"] for row in listed] == ["test_two", "test_deep", "test_one", "test_three"]
    assert [(r["name"], r["steps"]) for r in listed[0]["reaches"]["shown"]] == [("a", 1), ("b", 1)]
    # What no test reaches is said first, then what is reached from farthest away.
    assert list(_symbols(answer)) == ["lonely", "c", "a", "b"]
    assert _symbols(answer)["c"]["tests"] == {"nearest": 3, "listed_to": 3, "near": 1, "total": 1}
    assert _symbols(answer)["lonely"]["tests"] == {
        "nearest": None, "listed_to": None, "near": 0, "total": 0}


def test_the_text_of_a_change() -> None:
    nodes, edges = _three()
    answer = _answer(
        nodes, [*edges, _writes("a", 1), _open("far", "lonely", 1)], _edited("app.py", (1, 4)))
    assert _text(answer) == """\
1 file changed since HEAD (cccccccccccc): 4 functions or types, tests aside.

What changed, with the tests that reach it
  lonely (function, new)                              app.py:4
      no test found; 1 unresolved call may reach it
  c (function, new)                                   app.py:3
      1 test, the nearest 3 steps away
  a (function, new)                                   app.py:1
      2 tests within 2 steps
  b (function, new)                                   app.py:2
      2 tests within 2 steps

Tests to read
4 tests found. The first 2 between them reach each of the 3 changed symbols that a test reaches.
  test_two                                            tests/test_app.py:2
      reaches a (1 step), b (1 step)
  test_deep                                           tests/test_app.py:4
      reaches c (3 steps)
  test_one                                            tests/test_app.py:1
      reaches a (1 step)
  test_three                                          tests/test_app.py:3
      reaches b (1 step)

Outside systems on paths forward from the change (whether a run takes the path is not known)
  fs_write  builtins.open                             app.py:1  in a

These are paths in the code, not test results.
Tests that reach code through dynamic dispatch, reflection, a macro or another process are not seen.
Calls this survey could not resolve are not followed either.
For one of them, path by path: hypergumbo impact lonely"""


def test_one_test_for_everything_and_a_cut_list() -> None:
    nodes = [*(_node(f"f{n}", "app.py", n) for n in range(1, 6)), _test("test_all")]
    answer = _answer(
        nodes, [_edge("test_all", f"f{n}") for n in range(1, 6)], _edited("app.py", (1, 5)), limit=4)
    text = _text(answer, "2 files could not be read", since="main")
    assert "1 test found. The first reaches every changed symbol that a test reaches." in text
    assert "      reaches f1 (1 step), f2 (1 step), f3 (1 step) and 2 more\n" in text
    assert "  and 1 more (--limit 0 lists all)" in text
    assert "Incomplete survey: 2 files could not be read." in text


def test_when_the_survey_cannot_tell() -> None:
    no_path = _answer([_node("a", "app.py"), _test("test_x")], [], _edited("app.py", (1, 1)))
    assert "Tests: not known. None of the 1 tests in this survey has a path" in _text(no_path)
    none = _answer([_node("a", "app.py")], [], _edited("app.py", (1, 1)))
    assert "No test function was recognised in this survey." in _text(none)
    some = _answer(
        [_node("a", "app.py"), _node("b", "app.py", 9), _test("test_b")],
        [_edge("test_b", "b")], _edited("app.py", (1, 1)))
    text = _text(some)
    assert "      no test found\n" in text and "Tests to read" not in text
    assert "not known. None" not in text


# ---- what no path is looked for from


def test_removed_outside_and_not_surveyed() -> None:
    nodes = [_node("user", "app.py", 1), _node("other", "app.py", 2), _test("test_x", 7)]
    edges = [_open("other", "old", 2), _open("user", "old", 1), _open("user", "older", 1),
             _open("test_x", "last", 7)]
    removed = [(("lib.py", "python", "function", "old"), 12),
               (("lib.py", "python", "method", "Box.last"), 0),
               (("lib.py", "go", "function", "older"), 20)]
    files = (
        _edited("app.py", *((n, n) for n in range(10, 30, 2))), _edited("tests/test_app.py", (7, 7)),
        ChangedFile("notes.txt", "added", ((1, 1),), (), None, b"", False))
    answer = _answer(nodes, edges, *files, removed=removed)
    assert answer["change"]["removed"]["shown"][2]["still_calling"]["total"] == 0  # another language
    assert answer["change"]["removed"]["shown"][1]["line"] is None
    text = _text(answer)
    assert """
Removed or renamed
  old (function)                                      lib.py:12 before
      2 unresolved calls still use the name:
      user                                            app.py:1
      other                                           app.py:2
  Box.last (method)                                   lib.py before
      1 unresolved call still uses the name:
      test_x                                          tests/test_app.py:7
  older (function)                                    lib.py:20 before
""" in text
    assert "  app.py: 10, 12, 14, 16, 18, 20 and 4 more\n" in text
    assert "Not in the survey: notes.txt" in text
    assert "Tests you changed\n  test_x " in text
    assert "These are paths in the code" not in text  # none is shown


def test_the_repositorys_text_does_not_act_on_the_terminal() -> None:
    answer = _answer(
        [_node("a\x1b[2J", "app.py", 1)], [], _edited("app.py", (1, 1)),
        ChangedFile("x\x1b.txt", "added", ((1, 1),), (), None, b"", False))
    assert "\x1b" not in _text(answer)
