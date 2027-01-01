# SPDX-License-Identifier: AGPL-3.0-or-later
"""The answer of ``hypergumbo impact`` with no symbol: what the change you have
not committed, or a whole branch, can reach. One dict out, like
``impact_model.build_impact``, whose walks it uses.

THE CHANGE ITSELF comes from ``changed_files``; the graph is the survey of the
files as they are now. Three things are kept apart:

* ``symbols``: the functions, methods, constructors and types a changed line
  lies in, test helpers last. A line belongs to the innermost callable with a name of its own; the
  walk also starts from the unnamed functions written inside it that hold the
  line. A line of a type outside its methods belongs to the type. A type that is
  new as a whole stands for its methods. Functions a test runner starts are
  ``changed_tests`` instead: no test reaches them, they are the tests.
* ``outside``: changed lines in no function or type, such as an import or a
  constant. The survey does not say who reads a constant, so these are listed
  and not followed.
* ``removed``: definitions the change took out. They are in no survey of the
  files as they are, so they are found by reading the two versions of the
  changed files side by side (:func:`definitions`), and a definition that only
  moved to another file is not one of them. With each are the calls that still
  use its name and lead to nothing in the repository.

THE TESTS. Each symbol has its own tests, at its own nearest distance, counted
as ``impact SYMBOL`` counts them. ``tests`` is one list over all symbols: first
the fewest tests, as far as a greedy choice finds them, that between them reach
every symbol a test reaches, test helpers aside; then the rest, nearest first.

THE OUTSIDE SYSTEMS are those on paths forward from all changed symbols that
are not test code.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
from bisect import bisect_left
from collections.abc import Collection
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..change_reach import CALLABLE_KINDS, TEST, nearest
from ..changed_files import ADDED, DELETED, ChangedFile, Changes
from ..member_names import member_short_name
from ..reach_by_tests import is_test_symbol
from ..safety_zones import tmp_artifact_dir, tmp_artifact_mkdir, tmp_artifact_write_bytes
from ..symbol_kinds import type_like_kind_names
from .impact_model import (
    CatalogsFor,
    _callee,
    _effects,
    _Map,
    _possible_callers,
    tests_with_a_path,
)

Row = dict[str, Any]
#: A definition by where and what it is: path, language, kind, name.
Definition = tuple[str, str, str, str]


def _span(node: Mapping[str, Any]) -> tuple[int, int]:
    return int(node["span"]["start_line"]), int(node["span"]["end_line"])


def _holds(node: Mapping[str, Any], first: int, last: int) -> bool:
    start, end = _span(node)
    return start <= first and last <= end


def _length(node: Mapping[str, Any]) -> int:
    start, end = _span(node)
    return end - start


class Placed:
    """The changed lines of one file on the survey's symbols.

    A blank line belongs to nothing. Where lines were only taken out, the place
    belongs to what holds the lines on both sides of it, and the end of a
    function to the function. ``tests`` are the ids of the test functions: a
    type that holds some is a test class, which stands for nothing but them.
    """

    def __init__(
        self, file: ChangedFile, nodes: Sequence[Row], tests: Collection[str] = (),
    ) -> None:
        #: symbol id -> the ids its walk starts from.
        self.symbols: dict[str, set[str]] = {}
        #: The changed lines in no symbol.
        self.outside: list[int] = []
        self.changed = [line for first, last in file.lines for line in range(first, last + 1)]
        types = type_like_kind_names()
        inner = sorted(
            (n for n in nodes if n["kind"] in CALLABLE_KINDS | types and n.get("span")),
            key=lambda n: (n["kind"] in types, _length(n)),
        )
        test_classes = {
            n["id"] for n in inner if n["kind"] in types
            and any(t["id"] in tests and _holds(n, *_span(t)) for t in inner)}
        new_types = {n["id"] for n in inner if n["kind"] in types and self.is_new(n)}
        text = (file.new or b"").splitlines()

        def blank(line: int) -> bool:
            return 0 < line <= len(text) and not text[line - 1].strip()

        for first, last in [
            *((line, line) for line in self.changed if not blank(line)),
            *((gap, gap if blank(gap + 1) else gap + 1) for gap in file.gaps),
        ]:
            holders = [n for n in inner if _holds(n, first, last)]
            named = next(
                (n for n in reversed(holders) if n["id"] in new_types - test_classes), None,
            ) or next(
                (n for n in holders if "_cb_" not in member_short_name(n["name"])), None,
            ) or (holders[0] if holders else None)
            if named is None or named["id"] in test_classes:
                if named is None or named["id"] not in new_types:
                    self.outside.append(max(1, first))
                continue
            start = self.symbols.setdefault(named["id"], {named["id"]})
            start.update(
                n["id"] for n in holders
                if n["kind"] in CALLABLE_KINDS and _length(n) <= _length(named))

    def is_new(self, node: Mapping[str, Any]) -> bool:
        """Whether every line of the symbol is a changed one."""
        start, end = _span(node)
        at = bisect_left(self.changed, start)
        return self.changed[at:at + end - start + 1] == list(range(start, end + 1))


def _ranges(lines: Iterable[int]) -> list[list[int]]:
    """``[1, 2, 3, 7]`` as ``[[1, 3], [7, 7]]``."""
    found: list[list[int]] = []
    for line in sorted(set(lines)):
        if found and found[-1][1] == line - 1:
            found[-1][1] = line
        else:
            found.append([line, line])
    return found


def definitions(
    files: Sequence[ChangedFile], survey: Callable[[Path, Path], None],
) -> tuple[dict[Definition, int], dict[Definition, int]]:
    """The functions and types of both versions of ``files``, each with its
    line: read from a folder that holds nothing but the two, so that both are
    named by the same rules. ``survey(folder, out)`` writes a map."""
    with tmp_artifact_dir(prefix="hypergumbo-impact-") as made:
        root = Path(made).resolve()
        for side, file in ((side, file) for side in ("old", "new") for file in files):
            text = file.old if side == "old" else file.new
            if text is not None:
                copy = root / "versions" / side / file.path
                tmp_artifact_mkdir(copy.parent, parents=True, exist_ok=True)
                tmp_artifact_write_bytes(copy, text)
        survey(root / "versions", root / "map.json")
        nodes = json.loads((root / "map.json").read_text())["nodes"]
    found: dict[str, dict[Definition, int]] = {"old": {}, "new": {}}
    kinds = CALLABLE_KINDS | type_like_kind_names()
    for node in nodes:
        side, _slash, path = (node.get("path") or "").partition("/")
        if side in found and node["kind"] in kinds and not node.get("protocol_origin"):
            name = node.get("qualified_name") or node["name"]
            key = (path, node.get("language") or "", node["kind"], name)
            found[side].setdefault(key, (node.get("span") or {}).get("start_line") or 0)
    return found["old"], found["new"]


def plain_survey(folder: Path, out: Path) -> None:
    """A survey of ``folder`` by the syntax analyzers alone, saying nothing:
    only the definitions are read from it."""
    from ..backend_selection import (
        RUST_ANALYZER_ENV_VAR,
        SCIP_GO_ENV_VAR,
        SCIP_JAVA_ENV_VAR,
        SCIP_PYTHON_ENV_VAR,
        SCIP_TYPESCRIPT_ENV_VAR,
    )
    from .survey import run_survey

    off = dict.fromkeys((
        RUST_ANALYZER_ENV_VAR, SCIP_GO_ENV_VAR, SCIP_JAVA_ENV_VAR, SCIP_PYTHON_ENV_VAR,
        SCIP_TYPESCRIPT_ENV_VAR), "0")
    before = {name: os.environ[name] for name in off if name in os.environ}
    os.environ.update(off)
    try:
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            run_survey(
                folder, out, budgets="none", frameworks="none", progress=False,
                include_sketch_precomputed=False, enable_handler_slices=False,
                no_sketch_fan_out=True,
            )
    finally:
        for name in off:
            del os.environ[name]
        os.environ.update(before)


def removed_definitions(
    changes: Changes, survey: Callable[[Path, Path], None] = plain_survey,
) -> list[tuple[Definition, int]]:
    """What ``changes`` took out, with the line each was at."""
    files = [file for file in changes.files if file.lost_lines]
    if not files:
        return []
    old, new = definitions([*files, *(f for f in changes.files if f.status == ADDED)], survey)
    there = {(language, kind, name) for _path, language, kind, name in new.keys() - old.keys()}
    gone = {key: line for key, line in old.items() if key not in new and key[1:] not in there}
    # A type that went took its methods with it.
    types = {(key[0], key[3]) for key in gone if key[2] in type_like_kind_names()}
    return sorted(
        ((key, line) for key, line in gone.items()
         if (key[0], key[3].rpartition(".")[0]) not in types),
        key=lambda item: (item[0][0], item[1], item[0]),
    )


def _still_calling(graph: _Map, language: str, name: str) -> list[Row]:
    """The calls in the repository that use ``name`` and lead to nothing in it."""
    return [
        {**graph.node(edge["src"]), "from_line": edge.get("line")}
        for edge in sorted(
            (e for e in graph.edges if e.get("is_resolved") is False and e["src"] in graph.by_id),
            key=lambda e: (graph.place(e["src"]), e.get("line") or 0))
        if _callee(edge) == name and graph.by_id[edge["src"]].get("language") == language
        and not graph.is_tied(edge) and not graph.leaves(edge) and not graph.on_builtin(edge)
    ]


def _first_to_read(
    reach: Mapping[str, Mapping[str, int]], code: Collection[str], place: Callable[[str], Any],
) -> tuple[list[str], int]:
    """Every test in ``reach`` (symbol -> test -> steps) in the order to read
    them, and how many of the first between them reach every symbol of ``code``."""
    by_test: dict[str, dict[str, int]] = {}
    for symbol, tests in reach.items():
        for test, steps in tests.items():
            by_test.setdefault(test, {})[symbol] = steps
    left = {symbol for symbol in code if reach[symbol]}
    chosen: list[str] = []
    while left:
        best = min(
            (test for test in by_test if left & by_test[test].keys()),
            key=lambda test: (
                -len(left & by_test[test].keys()),
                sum(by_test[test][symbol] for symbol in left & by_test[test].keys()),
                place(test),
            ))
        chosen.append(best)
        left -= by_test[best].keys()
    rest = sorted(by_test.keys() - set(chosen), key=lambda test: (
        min(by_test[test].values()), -len(by_test[test]), place(test)))
    return [*chosen, *rest], len(chosen)


def build_change(
    behavior_map: Mapping[str, Any], changes: Changes,
    removed: Sequence[tuple[Definition, int]], catalogs_for: CatalogsFor, *,
    symbols: Callable[[Iterable[str]], list[list[str]]], choice: Callable[[Sequence[str]], Row],
    max_hops: int, limit: int, first_party_packages: Collection[str] = frozenset(),
) -> Row:
    """``change``, ``tests`` and ``effects`` (module docstring). ``symbols``
    groups the declarations of one symbol; ``choice`` is the row that names it."""
    graph = _Map(behavior_map, limit, frozenset(first_party_packages))
    by_path: dict[str, list[Row]] = {}
    for node in graph.nodes:
        if not node.get("protocol_origin"):
            by_path.setdefault(node.get("path") or "", []).append(node)

    tests = {i for i, role in graph.roles.items() if role == TEST}
    starts: dict[str, set[str]] = {}
    new: set[str] = set()
    outside: list[Row] = []
    unread: list[Row] = []
    for file in changes.files:
        if file.path not in by_path:
            if file.status != DELETED:
                unread.append({"path": file.path, "status": file.status})
            continue
        placed = Placed(file, by_path[file.path], tests)
        starts.update(placed.symbols)
        new.update(i for i in placed.symbols if placed.is_new(graph.by_id[i]))
        if placed.outside:
            outside.append({"path": file.path, "lines": _ranges(placed.outside)})

    def steps_to_tests(start: Iterable[str]) -> tuple[dict[str, int], Any]:
        walk = nearest(start, graph.users, graph.by_id, stop=graph.ends_backward)
        return {i: d for i, d in walk.depth.items() if d and i in tests}, walk

    changed_tests = sorted(starts.keys() & tests, key=graph.place)
    rows: list[Row] = []
    near: dict[str, dict[str, int]] = {}
    names: dict[str, Row] = {}
    code_start: list[str] = []
    for group in symbols(i for i in starts if i not in changed_tests):
        start = list(dict.fromkeys([*sorted(set().union(*(starts[i] for i in group))), *(
            edge["dst"] for edge in graph.edges
            if edge["type"] == "contains" and edge["src"] in group
            and graph.by_id.get(edge["dst"], {}).get("kind") in CALLABLE_KINDS
        )]))
        found, walk = steps_to_tests(start)
        listed_to = max(max_hops, min(found.values())) if found else None
        near[group[0]] = {i: d for i, d in found.items() if d <= (listed_to or 0)}
        in_test_code = is_test_symbol(graph.by_id[group[0]])
        if not in_test_code:
            code_start += start
        names[group[0]] = choice(group)
        rows.append({
            **names[group[0]],
            "change": ADDED if set(group) <= new else "edited",
            "test_code": in_test_code,
            "tests": {
                "nearest": min(found.values()) if found else None,
                "listed_to": listed_to, "near": len(near[group[0]]), "total": len(found),
            },
            "possible_callers": len(_possible_callers(graph, walk, start, bool(found))),
        })
    # What no test was found for comes first: it is what the reader must act on.
    rows.sort(key=lambda row: (
        row["test_code"], row["tests"]["nearest"] is not None, -(row["tests"]["nearest"] or 0),
        row["path"], row["line"] or 0))

    # A changed test helper is not what the tests are there to check.
    code = {row["id"] for row in rows if not row["test_code"]} or near.keys()
    order, cover = _first_to_read(near, code, graph.place)
    languages = {row["language"] for row in rows}
    return {
        "change": {
            "files": len(changes.files),
            "symbols": graph.listed(rows),
            "changed_tests": graph.listed([graph.node(i) for i in changed_tests]),
            "outside": graph.listed(outside),
            "removed": graph.listed([
                {"path": path, "line": line or None, "kind": kind, "name": name,
                 "language": language, "still_calling": graph.listed(
                     _still_calling(graph, language, member_short_name(name)))}
                for (path, language, kind, name), line in removed
            ]),
            "not_in_survey": graph.listed(unread),
        },
        "tests": {
            "in_survey": len(tests),
            "with_tied_call": tests_with_a_path(graph, languages) if rows else None,
            "reached_symbols": sum(bool(near[i]) for i in code),
            "cover": cover,
            "listed": graph.listed([
                {**graph.node(i), "reaches": graph.listed([
                    {"name": names[s]["name"], "id": s, "steps": near[s][i]}
                    for s in sorted(
                        (s for s in near if i in near[s]), key=lambda s: (near[s][i], graph.place(s)))
                ])} for i in order
            ]),
        },
        "effects": _effects(graph, list(dict.fromkeys(code_start)), catalogs_for)
        if code_start else None,
    }
