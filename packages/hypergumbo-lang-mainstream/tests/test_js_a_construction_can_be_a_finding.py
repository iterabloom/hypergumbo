# SPDX-License-Identifier: AGPL-3.0-or-later
"""A JavaScript construction can be a finding (owner ruling 2026-12-28).

``new Date()`` samples the host clock and ``new Function(code)`` evaluates
source. Both are ``new`` expressions, written as ``instantiates`` edges, and
each is now a row a construction matches:

- the construction states HOW MANY arguments it writes (``argument_count``)
  and WHERE the constructed name is written (``callee_token``), as a call
  does;
- the construction of a global a row names (``JS_KNOWN_GLOBAL_CONSTRUCTIONS``:
  ``Date``, ``Function``) carries that global as its module, unless the file
  binds the name to something of its own;
- ``Date`` is a known global receiver (``Date.now()``) and a type whose
  instances carry rowed methods (``d.getHours()`` on a declared or
  constructed ``Date``).

The verdict tests go through the shipped command line; the edge tests
through the analyzer. Each reading test has its control beside it (the same
construction with one argument, the same name bound by the file).

Not pinned: a construction through ``window.Date`` or ``globalThis.Date``,
``Date()`` called without ``new``, and a member call on a receiver the
syntax cannot type (``this.when.getDay()``), which a type backend names.
"""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.io_boundary import classify_call_in_catalog, load_catalog
from hypergumbo_lang_mainstream.js_ts import (
    JS_CONSTRUCTOR_TYPES,
    JS_KNOWN_GLOBAL_CONSTRUCTIONS,
    JS_KNOWN_GLOBALS,
    _constructed_name_token,
    _get_parser_for_file,
    analyze_javascript,
)


def _edges(tmp_path: Path, files: dict[str, str]) -> list[Any]:
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_javascript(tmp_path)
    return sorted(
        (e for e in result.edges if e.edge_type in ("instantiates", "calls")),
        key=lambda e: (e.line or 0, (e.meta or {}).get("callee_token") or [0, 0]))


def _constructions(tmp_path: Path, files: dict[str, str]) -> list[Any]:
    return [e for e in _edges(tmp_path, files) if e.edge_type == "instantiates"]


def _boundary(edge: Any) -> str | None:
    language = edge.dst.split(":", 1)[0]
    found, _ = classify_call_in_catalog(
        {language: load_catalog(language)}, edge.dst, edge.meta, dst_ref=edge.dst_ref)
    return found.boundary if found is not None else None


class TestAConstructionStatesItsArguments:
    @pytest.mark.parametrize("written, count", [
        ("new Date()", 0),
        ("new Date", 0),
        ("new Date(ms)", 1),
        ("new Date(2020, 1, 1)", 3),
        ("new Date(ms /* epoch */)", 1),
        ("new Date(f(a, b), c)", 2),
    ])
    def test_the_count_written(self, tmp_path: Path, written: str, count: int) -> None:
        (edge,) = _constructions(
            tmp_path, {"a.js": f"export function run(ms, a, b, c) {{ return {written}; }}\n"})
        assert edge.meta["argument_count"] == count

    def test_a_spread_states_none(self, tmp_path: Path) -> None:
        """As many arguments as the value holds at run time."""
        (edge,) = _constructions(
            tmp_path, {"a.js": "export function run(parts) { return new Date(...parts); }\n"})
        assert "argument_count" not in edge.meta


def _new_expression(source: bytes) -> Any:
    parser = _get_parser_for_file(Path("a.js"))
    assert parser is not None
    pending = [parser.parse(source).root_node]
    while pending:
        node = pending.pop()
        if node.type == "new_expression":
            return node
        pending.extend(node.children)
    raise AssertionError("no new expression")


class TestTheTokenThatNamesWhatIsConstructed:
    @pytest.mark.parametrize("source, text", [
        (b"new Map();", b"Map"),
        (b"new ns.Client(u);", b"Client"),
        (b"new a.b.Deep();", b"Deep"),
    ])
    def test_a_name_or_the_member_of_a_path(self, source: bytes, text: bytes) -> None:
        token = _constructed_name_token(_new_expression(source))
        assert token is not None and token.text == text

    @pytest.mark.parametrize("source", [b"new (pick())();", b"new (class {})();"])
    def test_a_form_that_writes_no_name_has_none(self, source: bytes) -> None:
        assert _constructed_name_token(_new_expression(source)) is None


class TestAConstructionStatesWhereItsNameIsWritten:
    def test_a_bare_name(self, tmp_path: Path) -> None:
        (edge,) = _constructions(
            tmp_path, {"a.js": "export function run() {\n  return new Map();\n}\n"})
        assert edge.meta["callee_token"] == [2, 13]

    def test_a_member_of_a_namespace_import(self, tmp_path: Path) -> None:
        (edge,) = _constructions(tmp_path, {"a.ts": (
            "import * as ns from 'lib';\n"
            "export function run(u: string) {\n  return new ns.Client(u);\n}\n")})
        assert edge.dst == "typescript:lib:0-0:Client:unresolved"
        assert edge.meta["callee_token"] == [3, 16]

    def test_a_name_the_token_does_not_spell_states_none(self, tmp_path: Path) -> None:
        """``new P()`` of ``import { Pool as P }`` constructs ``Pool``: the
        token ``P`` is not that name, and a backend asked about it would be
        asked about another."""
        (edge,) = _constructions(tmp_path, {"a.ts": (
            "import { Pool as P } from 'pg';\nexport function run() { return new P(); }\n")})
        assert edge.dst == "typescript:pg:0-0:Pool:unresolved"
        assert "callee_token" not in edge.meta

    def test_a_form_that_writes_no_name_is_no_edge(self, tmp_path: Path) -> None:
        assert _constructions(tmp_path, {"a.js": (
            "export function run(pick, table, k) { return [new (pick())(), new table[k]()]; }\n")}) == []

    def test_a_class_of_the_repository_is_resolved_as_before(self, tmp_path: Path) -> None:
        """Control: the stub's facts are the stub's; a resolved construction
        carries neither."""
        (edge,) = _constructions(tmp_path, {"a.ts": (
            "class Job {}\nexport function run() { return new Job(); }\n")})
        assert edge.dst.endswith(":Job:class")
        assert "callee_token" not in (edge.meta or {})


class TestTheConstructionOfARowedGlobalNamesIt:
    def test_date_and_function(self, tmp_path: Path) -> None:
        edges = _constructions(tmp_path, {"a.js": (
            "export function run(code) {\n  const d = new Date();\n"
            "  const f = new Function(code);\n  return [d, f];\n}\n")})
        assert [e.dst for e in edges] == [
            "javascript:Date:0-0:Date:unresolved",
            "javascript:Function:0-0:Function:unresolved"]

    def test_any_other_global_keeps_the_placeholder(self, tmp_path: Path) -> None:
        """Control: ``Map`` has no construction row; a type backend's index
        names it, at the token the edge now states."""
        (edge,) = _constructions(
            tmp_path, {"a.js": "export function run() { return new Map(); }\n"})
        assert edge.dst == "javascript:external:0-0:Map:unresolved"

    @pytest.mark.parametrize("binding", [
        "const Date = make();\n",
        "import { Date } from './d';\n",
        "import Date from './d';\n",
    ])
    def test_a_name_the_file_binds_is_not_the_global(self, tmp_path: Path, binding: str) -> None:
        """Not under the module ``Date``, and no clock read: a construction
        that names no module matches no row either (``Date`` is an
        ambiguous name of the catalogue)."""
        (edge,) = _constructions(tmp_path, {
            "a.js": binding + "export function run() { return new Date(); }\n",
            "d.js": "export const other = 1;\n"})
        assert edge.dst.split(":")[1] != "Date"
        assert _boundary(edge) is None

    def test_a_named_import_names_its_module(self, tmp_path: Path) -> None:
        (edge,) = _constructions(tmp_path, {
            "a.js": "import { Date } from './d';\nexport function run() { return new Date(); }\n",
            "d.js": "export const other = 1;\n"})
        assert edge.dst == "javascript:d:0-0:Date:unresolved"

    def test_a_parameter_of_that_name_is_not_the_global(self, tmp_path: Path) -> None:
        (edge,) = _constructions(
            tmp_path, {"a.js": "export function run(Date) { return new Date(); }\n"})
        assert edge.dst == "javascript:external:0-0:Date:unresolved"

    def test_a_class_of_that_name_is_the_class(self, tmp_path: Path) -> None:
        (edge,) = _constructions(tmp_path, {"a.ts": (
            "class Date {}\nexport function run() { return new Date(); }\n")})
        assert edge.dst.endswith(":Date:class")


class TestWhatAConstructionOfDateReads:
    @pytest.mark.parametrize("written, read", [
        ("new Date()", True),               # the clock
        ("new Date", True),
        ("new Date(2020, 1, 1)", True),     # fields read as local time
        ("new Date(ms)", False),            # a timestamp, a Date or a string
        ("new Date(...parts)", False),      # count not stated
    ])
    def test_by_the_arguments_it_writes(self, tmp_path: Path, written: str, read: bool) -> None:
        (edge,) = _constructions(
            tmp_path, {"a.ts": f"export function run(ms: number, parts: number[]) {{ return {written}; }}\n"})
        assert (_boundary(edge) == "host_info_read") is read

    def test_one_clock_read_beside_a_conversion_in_one_function(self, tmp_path: Path) -> None:
        """Two constructions of one caller: whichever way they are folded,
        the clock read is reported."""
        edges = _constructions(tmp_path, {"a.ts": (
            "export function run(ms: number) {\n  const a = new Date(ms);\n"
            "  const b = new Date();\n  return [a, b];\n}\n")})
        assert "host_info_read" in {_boundary(e) for e in edges}


class TestDateAsAReceiver:
    def test_the_constructor_s_functions(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path, {"a.js": (
            "export function run(s) {\n  const a = Date.now();\n  const b = Date.parse(s);\n"
            "  const c = Date.UTC(2020, 1);\n  return [a, b, c];\n}\n")})
        assert [(e.dst, _boundary(e)) for e in edges] == [
            ("javascript:Date:0-0:now:unresolved", "host_info_read"),
            ("javascript:Date:0-0:parse:unresolved", "host_info_read"),
            ("javascript:Date:0-0:UTC:unresolved", None)]

    def test_a_declared_date(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path, {"a.ts": (
            "export function run(d: Date) {\n  const a = d.getHours();\n"
            "  const b = d.getUTCHours();\n  const c = d.toISOString();\n"
            "  const e = d.toLocaleString();\n  return [a, b, c, e];\n}\n")})
        assert [(e.dst.split(":")[3], _boundary(e)) for e in edges] == [
            ("getHours", "host_info_read"), ("getUTCHours", None),
            ("toISOString", None), ("toLocaleString", "host_info_read")]
        assert {e.dst.split(":")[1] for e in edges} == {"Date"}

    def test_a_constructed_date(self, tmp_path: Path) -> None:
        """``new Date(ms)`` reads nothing; ``getDay()`` on it reads the time zone."""
        edges = _edges(tmp_path, {"a.js": (
            "export function run(ms) {\n  const d = new Date(ms);\n  return d.getDay();\n}\n")})
        assert [(e.edge_type, _boundary(e)) for e in edges] == [
            ("instantiates", None), ("calls", "host_info_read")]

    def test_an_import_of_that_name_is_not_the_global(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path, {
            "a.js": "import { Date } from './d';\nexport function run() { return Date.now(); }\n",
            "d.js": "export const other = 1;\n"})
        assert "javascript:Date:0-0:now:unresolved" not in [e.dst for e in edges]


class TestTheListsAgreeWithTheCatalogues:
    def test_each_construction_named_has_a_row(self) -> None:
        """The set is hand-kept: a name in it with no row would give a
        construction a module nothing reads."""
        rows = {(p.module, p.name) for p in load_catalog("javascript").primitives}
        assert ("Date", "Date") in rows
        sinks = (Path(load_catalog.__code__.co_filename).parent
                 / "taint_sinks" / "code_execution.yaml").read_text()
        assert "- module: Function\n      functions: [Function]" in sinks
        assert {n for n in JS_KNOWN_GLOBAL_CONSTRUCTIONS if "." not in n} == {"Date", "Function"}, (
            "the dotted names (Intl's types) are held to their rows by "
            "test_js_construction_through_a_global.py")

    def test_each_construction_row_of_the_catalogue_is_in_the_set(self) -> None:
        """The other direction: a row keyed ``module: X, functions: [X]`` on
        a capitalised global is a construction row, and one the set does not
        name could never match."""
        named = {
            p.module for p in load_catalog("javascript").primitives
            if p.kind == "function" and p.name == p.module and p.module[:1].isupper()
        }
        assert named <= JS_KNOWN_GLOBAL_CONSTRUCTIONS, named - JS_KNOWN_GLOBAL_CONSTRUCTIONS

    def test_date_is_a_receiver_and_a_constructed_type(self) -> None:
        assert "Date" in JS_KNOWN_GLOBALS
        assert JS_CONSTRUCTOR_TYPES["Date"] == "Date"
        # Control: a namespace global that is never constructed stays out.
        assert "Deno" in JS_KNOWN_GLOBALS and "Deno" not in JS_CONSTRUCTOR_TYPES


def _verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.js").write_text(text)
    claims = tmp_path / "claims.yaml"
    claims.write_text(
        "claims:\n  - id: C\n    text: t\n    constraint:\n      taint_flow:\n"
        "        source_taint: host_secret\n        prohibited_sink_zone: code_execution\n")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        main(["verify-claims", str(repo), "--claims", str(claims), "--format", "json"])
    (verdict,) = json.loads(out.getvalue())["verdicts"]
    return verdict


class TestNewFunctionIsAnEvaluationOfSource:
    @pytest.mark.parametrize("written", ["new Function(u)", "new Function('a', u)", "new Function(u)()"])
    def test_a_page_value_built_into_a_function_is_a_flow(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: str,
    ) -> None:
        src = (f"function f() {{\n  const u = document.location.hash;\n  return {written};\n}}\n"
               "module.exports = { f };\n")
        verdict = _verdict(tmp_path, monkeypatch, src)
        assert verdict["verdict"] == "violated", verdict["details"]

    def test_a_file_that_constructs_none_is_clean_and_names_no_such_gap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control: the same source without the construction. The shape is
        reached, so a clean verdict no longer lists it among the unseen."""
        src = ("function f() {\n  const u = document.location.hash;\n  return u.length;\n}\n"
               "module.exports = { f };\n")
        verdict = _verdict(tmp_path, monkeypatch, src)
        assert verdict["verdict"] in ("confirmed", "confirmed_with_caveats"), verdict["details"]
        listed = [entry for caveat in verdict.get("caveats", ()) for entry in caveat.get("entries", ())]
        assert not any("new Function" in entry for entry in listed), listed

    def test_a_class_of_that_name_is_not_the_evaluation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        src = ("class Function { constructor(text) { this.text = text; } }\n"
               "function f() {\n  const u = document.location.hash;\n  return new Function(u);\n}\n"
               "module.exports = { f };\n")
        verdict = _verdict(tmp_path, monkeypatch, src)
        assert verdict["verdict"] != "violated", verdict["details"]
