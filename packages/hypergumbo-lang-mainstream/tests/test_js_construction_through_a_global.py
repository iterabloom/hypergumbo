# SPDX-License-Identifier: AGPL-3.0-or-later
"""A construction written through a global is a construction (``new Intl.Collator()``).

``new ns.Client()`` was an edge only when ``ns`` was a namespace IMPORT. The
language's own namespaces are no import: ``new Intl.DateTimeFormat()`` (which
takes the host's locale and time zone), ``new window.WebSocket(url)``,
``new globalThis.Map()`` wrote no edge at all, so no row could match one and
no type backend could name it.

What is pinned:

- such a construction is an ``instantiates`` stub that states its argument
  count and where the constructed name is written, as any other does;
- a construction a catalogue row names (``JS_KNOWN_GLOBAL_CONSTRUCTIONS``:
  the ``Intl`` types that read the host) carries its own module
  (``Intl.DateTimeFormat``); any other keeps the placeholder a type backend's
  index fills (``new window.WebSocket()``, ``new Intl.Locale(tag)``);
- only through a name the file does NOT bind: a local, a parameter or an
  import of that name is the file's own, and writes no such edge, as before;
- a class or an import that happens to share the constructed NAME
  (``DateTimeFormat``) is not what ``new Intl.DateTimeFormat()`` constructs;
- each rowed construction reads the host (``host_info_read``), whatever
  arguments it writes; ``new Intl.Locale(tag)`` reads nothing.

Not pinned: a path of more than two names (``new window.Intl.Collator()``),
which writes no edge.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.io_boundary import classify_call_in_catalog, load_catalog
from hypergumbo_lang_mainstream.js_ts import JS_KNOWN_GLOBAL_CONSTRUCTIONS, analyze_javascript

READS_THE_HOST = ("Collator", "DateTimeFormat", "DisplayNames", "DurationFormat", "ListFormat",
                  "NumberFormat", "PluralRules", "RelativeTimeFormat", "Segmenter")


def _constructions(tmp_path: Path, files: dict[str, str]) -> list[Any]:
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    return sorted((e for e in analyze_javascript(tmp_path).edges if e.edge_type == "instantiates"),
                  key=lambda e: (e.line or 0, (e.meta or {}).get("callee_token") or [0, 0]))


def _boundary(edge: Any) -> str | None:
    language = edge.dst.split(":", 1)[0]
    found, _ = classify_call_in_catalog(
        {language: load_catalog(language)}, edge.dst, edge.meta, dst_ref=edge.dst_ref)
    return found.boundary if found is not None else None


class TestAConstructionThroughAGlobalIsAnEdge:
    @pytest.mark.parametrize("name", READS_THE_HOST)
    def test_a_rowed_one_names_its_own_module(self, tmp_path: Path, name: str) -> None:
        (edge,) = _constructions(tmp_path, {"a.js": (
            f"export function run(o) {{\n  return new Intl.{name}(undefined, o);\n}}\n")})
        assert edge.dst == f"javascript:Intl.{name}:0-0:{name}:unresolved"
        assert edge.meta["argument_count"] == 2
        assert edge.meta["callee_token"] == [2, 18], "where the constructed name is written"

    @pytest.mark.parametrize("written, name", [
        ("new window.WebSocket(u)", "WebSocket"),
        ("new globalThis.Map()", "Map"),
        ("new self.Worker(u)", "Worker"),
        ("new global.Buffer(u)", "Buffer"),
        ("new Intl.Locale(u)", "Locale"),
        ("new THREE.Scene()", "Scene"),
    ])
    def test_any_other_keeps_the_placeholder_and_states_its_token(
            self, tmp_path: Path, written: str, name: str) -> None:
        (edge,) = _constructions(
            tmp_path, {"a.js": f"export function run(u) {{\n  return {written};\n}}\n"})
        assert edge.dst == f"javascript:external:0-0:{name}:unresolved"
        line, column = edge.meta["callee_token"]
        assert (line, written[column - len("  return "):][:len(name)]) == (2, name)

    @pytest.mark.parametrize("through", ["window", "globalThis", "self", "global"])
    def test_through_the_global_object_it_is_the_global_itself(
            self, tmp_path: Path, through: str) -> None:
        """``window.Date`` is ``Date``, even in a file that binds a ``Date`` of
        its own: the construction reads the clock, and ``Function`` evaluates."""
        edges = _constructions(tmp_path, {"a.js": (
            "import { Date } from './d';\n"
            f"export function run(code) {{\n  return [new {through}.Date(), "
            f"new {through}.Function(code), new {through}.Date(5)];\n}}\n"), "d.js": "export const x = 1;\n"})
        assert [e.dst for e in edges] == [
            "javascript:Date:0-0:Date:unresolved", "javascript:Function:0-0:Function:unresolved",
            "javascript:Date:0-0:Date:unresolved"]
        assert [_boundary(e) for e in edges] == ["host_info_read", None, None], (
            "no argument: the clock. One argument: a conversion. Function is a sink, not a boundary.")

    def test_a_value_constructed_through_the_global_object_is_typed(self, tmp_path: Path) -> None:
        """``ws.send()`` on ``const ws = new window.WebSocket(u)`` is the
        WebSocket's, as on ``new WebSocket(u)``."""
        for name, text in {"a.js": (
                "export function run(u) {\n  const ws = new window.WebSocket(u);\n"
                "  ws.send('x');\n}\n")}.items():
            (tmp_path / name).write_text(text)
        sends = [e for e in analyze_javascript(tmp_path).edges
                 if e.edge_type == "calls" and e.dst.endswith(":send:unresolved")]
        assert [e.dst for e in sends] == ["javascript:WebSocket:0-0:send:unresolved"]
        assert _boundary(sends[0]) == "net_send"

    def test_a_value_constructed_through_a_namespace_is_not_typed_by_the_bare_name(
            self, tmp_path: Path) -> None:
        """``Collator`` could be a class of the repository's; a call on the
        value is left to a type backend."""
        for name, text in {"a.ts": (
                "class Collator { compare(): number { return 0; } }\n"
                "export function run(): number {\n  const c = new Intl.Collator();\n"
                "  return c.compare('a', 'b');\n}\n")}.items():
            (tmp_path / name).write_text(text)
        compares = [e for e in analyze_javascript(tmp_path).edges
                    if e.edge_type == "calls" and "compare" in e.dst]
        assert not [e for e in compares if e.dst.endswith(":method")], (
            "not bound to the repository's Collator.compare")

    def test_typescript_too(self, tmp_path: Path) -> None:
        (edge,) = _constructions(tmp_path, {"a.ts": (
            "export function run(): string {\n"
            "  return new Intl.DateTimeFormat().resolvedOptions().timeZone;\n}\n")})
        assert edge.dst == "typescript:Intl.DateTimeFormat:0-0:DateTimeFormat:unresolved"
        assert edge.meta["argument_count"] == 0


class TestOnlyThroughANameTheFileDoesNotBind:
    @pytest.mark.parametrize("binding", [
        "const Intl = make();\n",
        "import Intl from './polyfill';\n",
        "import { Intl } from './polyfill';\n",
        "let Intl;\n",
    ])
    def test_a_binding_of_the_file_is_the_files_own(self, tmp_path: Path, binding: str) -> None:
        """As before this change: nothing names the global's type or the
        placeholder (a default import names its own module, as it did)."""
        edges = _constructions(tmp_path, {
            "a.js": binding + "export function run() { return new Intl.Collator(); }\n",
            "polyfill.js": "export const other = 1;\n"})
        assert not [e for e in edges if e.dst.split(":")[1] in ("Intl.Collator", "external")]

    def test_a_parameter_of_that_name(self, tmp_path: Path) -> None:
        assert _constructions(tmp_path, {"a.js": (
            "export function run(Intl) { return new Intl.Collator(); }\n")}) == []

    def test_a_namespace_import_is_followed_as_before(self, tmp_path: Path) -> None:
        """Control: the import's module, not the placeholder."""
        (edge,) = _constructions(tmp_path, {"a.ts": (
            "import * as ns from 'lib';\nexport function run() { return new ns.Client(); }\n")})
        assert edge.dst == "typescript:lib:0-0:Client:unresolved"

    def test_a_longer_path_writes_no_edge(self, tmp_path: Path) -> None:
        assert _constructions(tmp_path, {"a.js": (
            "export function run() { return new window.Intl.Collator(); }\n")}) == []


class TestTheConstructedNameIsNotLookedUpByItself:
    def test_a_class_of_the_repository_with_that_name(self, tmp_path: Path) -> None:
        edges = _constructions(tmp_path, {"a.ts": (
            "class DateTimeFormat {}\n"
            "export function run() {\n  return [new DateTimeFormat(), new Intl.DateTimeFormat()];\n}\n")})
        assert [e.dst.rsplit(":", 2)[-2:] for e in edges] == [
            ["DateTimeFormat", "class"], ["DateTimeFormat", "unresolved"]]
        assert edges[1].dst == "typescript:Intl.DateTimeFormat:0-0:DateTimeFormat:unresolved"

    def test_a_named_import_with_that_name(self, tmp_path: Path) -> None:
        (edge,) = _constructions(tmp_path, {
            "a.js": ("import { Worker } from './pool';\n"
                     "export function run(u) { return new window.Worker(u); }\n"),
            "pool.js": "export const other = 1;\n"})
        assert edge.dst == "javascript:external:0-0:Worker:unresolved", (
            "not the module the import names: this is the window's")


class TestWhatSuchAConstructionReads:
    @pytest.mark.parametrize("name", READS_THE_HOST)
    @pytest.mark.parametrize("arguments", ["", "'en-US'", "undefined, { numeric: true }"])
    def test_the_locale_taking_types_read_the_host(
            self, tmp_path: Path, name: str, arguments: str) -> None:
        """Whatever is written: a locale argument may be ``undefined`` at run
        time, and ``DateTimeFormat`` takes the host's time zone unless its
        options name one."""
        (edge,) = _constructions(tmp_path, {"a.js": (
            f"export function run() {{ return new Intl.{name}({arguments}); }}\n")})
        assert _boundary(edge) == "host_info_read"

    def test_a_locale_object_reads_nothing(self, tmp_path: Path) -> None:
        (edge,) = _constructions(tmp_path, {"a.js": (
            "export function run(tag) { return new Intl.Locale(tag); }\n")})
        assert _boundary(edge) is None


class TestTheListAgreesWithTheCatalogue:
    def test_each_named_construction_has_a_row_and_each_row_is_named(self) -> None:
        rows = {p.module for p in load_catalog("javascript").primitives
                if p.kind == "function" and p.module == f"Intl.{p.name}"}
        named = {name for name in JS_KNOWN_GLOBAL_CONSTRUCTIONS if "." in name}
        assert named == rows == {f"Intl.{name}" for name in READS_THE_HOST}
