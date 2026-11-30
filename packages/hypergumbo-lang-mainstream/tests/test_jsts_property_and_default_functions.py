# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""A function value bound to an object-literal key, and an anonymous
``export default`` function, are symbols (WI-tobuf part 2).

``{ k: function (a) {} }`` / ``{ j: (b) => b }`` and ``export default
function (q) {}`` (also the arrow and generator forms) emitted nothing: a
call in their bodies was credited to the enclosing variable or the file, and
a reader of the map could not find them. Each is now a ``function`` named
after its key (``k``), or ``default`` for the default export, positioned at
the function value, as a variable-bound function is.

What the change must NOT do: move a stable id of any symbol that existed.
The labels their locals hash are unchanged (a key with a callable value
already labelled the chain ``k(a)``; a default export labels nothing), and
the new symbols hash a chain no existing symbol hashes.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.js_ts import analyze_javascript


def _symbols(root: Path, files: dict[str, str]) -> list[Symbol]:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    return [s for s in analyze_javascript(root).symbols if s.kind != "file"]


def _named(symbols: list[Symbol], name: str) -> list[Symbol]:
    return [s for s in symbols if s.name == name]


OBJECT = (
    "const o = {\n"
    "  k: function (a) { return [a].map(x => x) },\n"
    "  j: (b) => [b].map(z => z),\n"
    "  'q-r': function* () {},\n"
    "  [comp]: () => 1,\n"
    "  7: () => 2,\n"
    "  v: 3,\n"
    "  m() {},\n"
    "}\n"
)


def test_property_functions_are_symbols(tmp_path: Path) -> None:
    syms = _symbols(tmp_path / "r", {"a.js": OBJECT, "b.ts": OBJECT})
    for path in ("a.js", "b.ts"):
        here = [s for s in syms if s.path.endswith(path)]
        for name, line, sig in (("k", 2, "(a)"), ("j", 3, "(b)"), ("q-r", 4, "()")):
            found = _named(here, name)
            assert len(found) == 1, (path, name, [s.name for s in here])
            sym = found[0]
            assert sym.kind == "function"
            assert sym.span.start_line == line
            assert sym.signature == sig
            assert sym.stable_id
        # the function VALUE positions the symbol, as for ``const f = () => 1``
        assert _named(here, "k")[0].span.start_col == 5
        # control: a computed or numeric key names nothing; a non-function
        # value and the shorthand method stay as they were
        assert not _named(here, "comp") and not _named(here, "7")
        assert not _named(here, "v")
        assert [s.kind for s in _named(here, "m")] == ["method"]


def test_default_export_functions_are_symbols(tmp_path: Path) -> None:
    syms = _symbols(tmp_path / "r", {
        "f.js": "export default function (q) { return q }\n",
        "a.ts": "export default (r: number) => r\n",
        "g.js": "export default async function* () {}\n",
        "n.js": "export default function named(q) { return q }\n",
        "v.js": "export default 42\n",
    })
    for path, sig in (("f.js", "(q)"), ("a.ts", "(r: number)"), ("g.js", "()")):
        found = [s for s in _named(syms, "default") if s.path.endswith(path)]
        assert len(found) == 1, (path, [(s.name, s.path) for s in syms])
        assert found[0].kind == "function"
        assert found[0].signature == sig
        assert found[0].is_exported is True
        assert found[0].stable_id
    # control: a named default export keeps its name; a value names nothing
    assert [s.path.endswith("n.js") for s in _named(syms, "named")] == [True]
    assert not [s for s in _named(syms, "default") if s.path.endswith(("n.js", "v.js"))]


def test_calls_in_property_function_are_credited_to_it(tmp_path: Path) -> None:
    root = tmp_path / "r"
    root.mkdir()
    (root / "a.js").write_text(
        "function helper() {}\n"
        "const o = { k: (a) => helper(a) }\n"
        "register({ j: function () { helper() } })\n"
        "export default function () { helper() }\n"
    )
    result = analyze_javascript(root)
    by_id = {s.id: s for s in result.symbols}
    callers = sorted(
        by_id[e.src].name for e in result.edges
        if e.edge_type == "calls" and e.src in by_id and e.dst in by_id
        and by_id[e.dst].name == "helper"
    )
    assert callers == ["default", "j", "k"]


def test_holder_references_property_function(tmp_path: Path) -> None:
    """The code that builds the object references the function it binds to
    a key, as ``{ create: make }`` references ``make``: without the edge a
    pool's ``{ create: function () {...} }`` and every helper only it calls
    read as dead (knex ``lib/client.js``)."""
    root = tmp_path / "r"
    root.mkdir()
    (root / "a.js").write_text(
        "function make() {}\n"
        "function settings() {\n"
        "  return { create: function () { make() }, named: make, [k]: () => 1 }\n"
        "}\n"
    )
    result = analyze_javascript(root)
    by_id = {s.id: s for s in result.symbols}
    refs = sorted(
        (by_id[e.src].name, by_id[e.dst].name, e.evidence_type)
        for e in result.edges
        if e.edge_type == "references" and e.src in by_id and e.dst in by_id
    )
    assert ("settings", "create", "object_field_reference") in refs
    # control: the named value keeps its edge; nothing references a function
    # the analyzer has no symbol for
    assert ("settings", "make", "object_field_reference") in refs
    assert len([r for r in refs if r[0] == "settings"]) == 2


def test_default_import_binds_to_default_function(tmp_path: Path) -> None:
    root = tmp_path / "r"
    root.mkdir()
    (root / "f.js").write_text("export default function (q) { return q }\n")
    (root / "v.js").write_text("export default 42\n")
    (root / "m.js").write_text(
        "import run from './f'\nimport val from './v'\nfunction main() { run(1) }\n")
    result = analyze_javascript(root)
    assert len([s for s in result.symbols if s.name == "default"]) == 1  # reach
    # the table binds ``run`` to f.js's ``default``, the name the symbol has
    bound = result.import_scopes["m.js"].named("run")
    assert bound is not None and (bound.module, bound.name) == ("f.js", "default")
    # control: a default export that is no function names no declaration
    assert result.import_scopes["m.js"].named("val") is None


def test_commonjs_object_function_is_exported(tmp_path: Path) -> None:
    syms = _symbols(tmp_path / "r", {
        "a.js": "module.exports = { handler: function (argv) {}, other: (x) => x }\n",
        "b.js": "const t = { handler: function (argv) {} }\n",
    })
    exported = {(s.path.rsplit("/", 1)[-1], s.name): s.is_exported for s in syms if s.kind == "function"}
    assert exported[("a.js", "handler")] is True
    assert exported[("a.js", "other")] is True
    # control: a key of an object no export names is not exported
    assert exported[("b.js", "handler")] is False


def test_same_line_key_functions_get_distinct_node_ids(tmp_path: Path) -> None:
    """Two functions bound to one key on one line are two symbols: the later
    one's node id takes its start column (``@<column>``), and each is the
    src of its own call (nest packages/core guards-consumer.spec.ts)."""
    root = tmp_path / "r"
    root.mkdir()
    (root / "a.js").write_text(
        "function t() {}\nconst guards = [{ can: () => t() }, { can: () => t() }]\n"
    )
    result = analyze_javascript(root)
    cans = sorted((s for s in result.symbols if s.name == "can"), key=lambda s: s.span.start_col)
    assert len(cans) == 2  # reach
    assert cans[0].id != cans[1].id
    assert cans[1].id.endswith(f"can@{cans[1].span.start_col}:function")
    srcs = sorted(e.src for e in result.edges if e.edge_type == "calls" and e.dst.endswith(":t:function"))
    assert srcs == sorted(s.id for s in cans)


def test_locals_keep_their_labels(tmp_path: Path) -> None:
    """The ids of the locals inside a property function and a default export
    are what they were before the holders became symbols: these pins were
    read on the base arm (dev 1f7bc8914, scheme v20), except the callback in
    the arrow-valued field ``C.m``, which the field's label moved in v21
    (WI-dokos point 2; was d76eed5f6153346c)."""
    root = tmp_path / "r"
    root.mkdir()
    (root / "a.ts").write_text(
        "class C {\n  m = (x?: number) => { return [x].map(v => v) }\n}\n"
        "const o = {\n  k: function (a) { return 1 },\n  j: (b) => [b].map(z => z),\n}\n"
        "export default function (q) { return q }\n"
    )
    syms = [s for s in analyze_javascript(root).symbols if s.kind != "file"]
    by = {(s.name, s.span.start_line): s.stable_id for s in syms}
    assert by[("_cb_map", 2)] == STABLE_ID_PREFIX + "55d3605848b1a393"
    assert by[("_cb_map", 6)] == STABLE_ID_PREFIX + "f16c5c4622dd8c72"
    assert by[("o", 4)] == STABLE_ID_PREFIX + "2a1d5ec9ad905f20"
    assert by[("C.m", 2)] == STABLE_ID_PREFIX + "6ab9fef7f95ad8fb"
