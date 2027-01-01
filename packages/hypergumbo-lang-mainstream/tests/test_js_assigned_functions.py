# SPDX-License-Identifier: AGPL-3.0-or-later
"""A function written in place as the value of an assignment to a member is a
symbol: ``exports.k = async () => {..}``, ``module.exports = function (q) {..}``,
``res.send = function send(body) {..}``, ``Foo.prototype.bar = function () {..}``.

Much JavaScript is written this way, and the function is where its calls are
made and what its callers reach. An export is a function named as its importers name
it; any other is a method named with what it is assigned to (``res.send``), so
that no bare ``send()`` and no import of ``send`` can mean it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.edge_types import is_callback_registration
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.js_ts import analyze_javascript


class _Map:
    """The symbols and edges of a small tree."""

    def __init__(self, root: Path, files: dict[str, str]) -> None:
        root.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (root / name).write_text(text)
        result = analyze_javascript(root)
        self.symbols: list[Symbol] = result.symbols
        self.by_id = {s.id: s for s in result.symbols}
        self.edges = result.edges

    def functions(self) -> dict[str, tuple[str, bool | None]]:
        return {s.name: (s.kind, s.is_exported) for s in self.symbols
                if s.kind in ("function", "method")}

    def links(self, edge_type: str) -> set[tuple[str, str]]:
        return {(self.by_id[e.src].name, self.by_id[e.dst].name) for e in self.edges
                if e.edge_type == edge_type and e.src in self.by_id and e.dst in self.by_id}


@pytest.mark.parametrize(("written", "name", "exported"), [
    ("exports.handler = async (event) => { return helper(); };", "handler", True),
    ("module.exports.handler = function (event) { return helper(); };", "handler", True),
    ("exports.handler = function inner(event) { return helper(); };", "handler", True),
    ("module.exports = async (event) => { helper(); };", "default", True),
    ("module.exports = function create(event) { helper(); };", "create", True),
    ("exports = module.exports = function (event) { helper(); };", "default", True),
    ("module.exports = exports = function (event) { helper(); };", "default", True),
    ("exports['a-b'] = function (event) { helper(); };", "a-b", True),
    ("if (x) { exports.handler = function (event) { helper(); }; }", "handler", False),
    ("res.send = function send(body) { helper(); };", "res.send", False),
    ("Foo.prototype.bar = function () { helper(); };", "Foo.bar", False),
    ("a.b.c = () => helper();", "a.b.c", False),
    ("make().run = function* () { helper(); };", "run", False),
    ("rows[0].run = function () { helper(); };", "run", False),
    ("class K { constructor() { this.run = () => helper(); } }", "K.run", False),
    ("function K() { this.run = () => helper(); }", "this.run", False),
])
def test_an_assigned_function_is_a_symbol(
    tmp_path: Path, written: str, name: str, exported: bool,
) -> None:
    got = _Map(tmp_path, {"a.js": f"function helper() {{}}\n{written}\n"})
    kind = "function" if exported or name == "handler" else "method"
    assert got.functions()[name] == (kind, exported)
    assert (name, "helper") in got.links("calls")
    holder = {"K.run": "K.constructor", "this.run": "K"}.get(name, "a.js")
    assert (holder, name) in got.links("references")


@pytest.mark.parametrize("written", [
    "exports[key] = function () {};",  # a key that is no name
    "x = function () {};",  # a name has its own declaration
    "x.y = z(() => 1);",  # the value is a call
    "x.y += function () {};",
])
def test_nothing_is_made_where_no_member_is_given_a_function(tmp_path: Path, written: str) -> None:
    made = _Map(tmp_path, {"a.js": written + "\n"}).functions()
    assert not {name for name in made if not name.startswith("_cb_")}


def test_a_callback_inside_keeps_its_own_calls(tmp_path: Path) -> None:
    """A test file that exports one function of many ``it(..., () => {..})``
    would otherwise have every test's calls on that one function."""
    got = _Map(tmp_path, {"a.js": (
        "function helper() {}\nfunction other() {}\n"
        "module.exports = function (db) {\n  other();\n  it('works', () => { helper(); });\n};\n")})
    assert {("_cb_it", "helper"), ("default", "other")} <= got.links("calls")
    assert ("default", "helper") not in got.links("calls")


def _stamps(root: Path, text: str) -> dict[str, str | None]:
    """The evidence of each ``references`` edge, by the function it leads to."""
    got = _Map(root, {"a.js": text})
    return {got.by_id[e.dst].name: e.evidence_type for e in got.edges
            if e.edge_type == "references" and e.dst in got.by_id}


def test_taint_enters_a_function_written_inside_another_and_no_export(tmp_path: Path) -> None:
    """One written inside a function uses that function's variables, whoever
    calls it, so what reaches the outer one reaches it: its edge is one taint
    crosses. One at module level shares no more than any two functions of the
    file do. A handler registered with the browser is entered at any level."""
    stamps = _stamps(tmp_path, (
        "const top = new WebSocket(u);\ntop.onmessage = (event) => { use(event); };\n"
        "exports.read = () => 1;\n"
        "function setup(o) {\n  let last;\n  o.run = () => { use(last); };\n}\n"))
    assert {name for name, stamp in stamps.items()
            if is_callback_registration("references", {"evidence_type": stamp})} == {
        "top.onmessage", "o.run"}
    assert stamps["read"] == "object_field_reference"


def _calls(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    """The resolved calls after the shared resolution."""
    from hypergumbo_core.commands.survey import run_survey
    import json

    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    out = root.parent / "map.json"
    run_survey(root, out_path=out)
    made = json.loads(out.read_text())
    names = {n["id"]: f"{n['path']}:{n['name']}" for n in made["nodes"]}
    return {(names[e["src"]], names[e["dst"]]) for e in made["edges"]
            if e["type"] == "calls" and e["dst"] in names and "external" not in e["dst"]}


def test_a_call_from_another_file_reaches_the_export(tmp_path: Path) -> None:
    got = _calls(tmp_path / "r", {
        "app.js": "exports.handler = async (e) => e;\nmodule.exports.other = function (x) {};\n",
        "one.js": "module.exports = function (q) {};\n",
        "two.js": "module.exports = function create(q) {};\n",
        "use.js": (
            "const { handler } = require('./app');\nconst app = require('./app');\n"
            "const one = require('./one');\nconst make = require('./two');\n"
            "function go() { handler(1); app.other(2); one(3); make(4); }\n"),
    })
    assert {(s, d) for s, d in got if s == "use.js:go"} == {
        ("use.js:go", "app.js:handler"), ("use.js:go", "app.js:other"),
        ("use.js:go", "one.js:default"), ("use.js:go", "two.js:create")}


def test_a_member_of_something_else_is_not_reached_by_its_short_name(tmp_path: Path) -> None:
    got = _calls(tmp_path / "r", {
        "lib.js": ("const res = {};\nres.send = function (x) {};\nfunction Foo() {}\n"
                   "Foo.prototype.close = function () {};\nmodule.exports = { Foo };\n"),
        "copy.js": "const old = {};\nold.send = function (x) {};\n",
        "use.js": ("const lib = require('./lib');\nconst { close } = require('./lib');\n"
                   "function go(other) { lib.close(1); close(); send(2); other.send(3); }\n"),
    })
    assert not {d for s, d in got if s == "use.js:go"}


@pytest.mark.parametrize("whole", [
    "function main() {}\nexports = module.exports = main;\n",
    "module.exports = function main() {};\n",
    "class main { static make() {} }\nmodule.exports = main;\n",
])
@pytest.mark.parametrize("member", ["module.exports.extra", "exports.extra"])
def test_a_module_that_is_a_function_still_has_its_other_exports(
    tmp_path: Path, whole: str, member: str,
) -> None:
    got = _calls(tmp_path / "r", {
        "lib.js": f"function extra() {{}}\n{whole}{member} = extra;\n",
        "use.js": "const lib = require('./lib');\nfunction go() { lib.extra(1); lib(2); lib.make(); }\n",
    })
    called = {d for s, d in got if s == "use.js:go"}
    assert called >= {"lib.js:extra", "lib.js:main.make" if "class" in whole else "lib.js:main"}


def test_a_method_of_a_language_object_is_not_the_repository_s(tmp_path: Path) -> None:
    """``JSON.stringify`` is not the one ``stringify`` the repository
    declares, unless the file has a ``JSON`` of its own."""
    got = _calls(tmp_path / "r", {
        "lib.js": "const J5 = {};\nJ5.stringify = function (x) {};\n",
        "use.js": "function go() { JSON.stringify(1); }\nfunction own(JSON) { JSON.stringify(1); }\n",
    })
    assert {s for s, d in got if d == "lib.js:J5.stringify"} == {"use.js:own"}
