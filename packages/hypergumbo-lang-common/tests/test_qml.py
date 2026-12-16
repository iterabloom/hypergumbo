# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for QML analyzer."""
from pathlib import Path

import pytest

from hypergumbo_lang_common.qml import analyze_qml


class TestAnalyzeQml:
    """Tests for QML analysis."""

    def test_detects_component(self, tmp_path: Path) -> None:
        (tmp_path / "main.qml").write_text("Rectangle {\n    width: 100\n}\n")
        result = analyze_qml(tmp_path)
        assert any(s.name == "Rectangle" and s.kind == "component" for s in result.symbols)

    def test_detects_property(self, tmp_path: Path) -> None:
        content = "Item {\n    property int myWidth: 100\n}\n"
        (tmp_path / "widget.qml").write_text(content)
        result = analyze_qml(tmp_path)
        assert any(s.name == "myWidth" and s.kind == "property" for s in result.symbols)

    def test_detects_signal(self, tmp_path: Path) -> None:
        content = "Item {\n    signal clicked(int x, int y)\n}\n"
        (tmp_path / "button.qml").write_text(content)
        result = analyze_qml(tmp_path)
        assert any(s.name == "clicked" and s.kind == "signal" for s in result.symbols)

    def test_detects_function(self, tmp_path: Path) -> None:
        content = "Item {\n    function doSomething() {\n        console.log('hi')\n    }\n}\n"
        (tmp_path / "logic.qml").write_text(content)
        result = analyze_qml(tmp_path)
        assert any(s.name == "doSomething" and s.kind == "function" for s in result.symbols)

    def test_detects_id(self, tmp_path: Path) -> None:
        content = "Rectangle {\n    id: myRect\n}\n"
        (tmp_path / "named.qml").write_text(content)
        result = analyze_qml(tmp_path)
        assert any(s.name == "myRect" and s.kind == "id" for s in result.symbols)

    def test_namespaced_component(self, tmp_path: Path) -> None:
        (tmp_path / "app.qml").write_text("QtQuick.Controls.Button {\n}\n")
        result = analyze_qml(tmp_path)
        assert any(s.name == "QtQuick.Controls.Button" for s in result.symbols)

    def test_property_alias(self, tmp_path: Path) -> None:
        content = "Item {\n    property alias text: label.text\n}\n"
        (tmp_path / "alias.qml").write_text(content)
        result = analyze_qml(tmp_path)
        assert any(s.name == "text" and s.kind == "property" for s in result.symbols)

    def test_symbols_have_qml_language(self, tmp_path: Path) -> None:
        (tmp_path / "test.qml").write_text("Item {\n    id: root\n}\n")
        result = analyze_qml(tmp_path)
        assert all(s.language == "qml" for s in result.symbols)

    def test_empty_dir_returns_empty(self, tmp_path: Path) -> None:
        result = analyze_qml(tmp_path)
        assert result.symbols == []

    def test_multiple_constructs(self, tmp_path: Path) -> None:
        content = (
            "ApplicationWindow {\n"
            "    id: window\n"
            "    property string title: 'App'\n"
            "    signal closed()\n"
            "    function quit() {\n"
            "        Qt.quit()\n"
            "    }\n"
            "}\n"
        )
        (tmp_path / "app.qml").write_text(content)
        result = analyze_qml(tmp_path)
        kinds = {s.kind for s in result.symbols}
        assert "component" in kinds
        assert "id" in kinds
        assert "property" in kinds
        assert "signal" in kinds
        assert "function" in kinds

    def test_readonly_property(self, tmp_path: Path) -> None:
        content = "Item {\n    readonly property real ratio: 1.5\n}\n"
        (tmp_path / "ro.qml").write_text(content)
        result = analyze_qml(tmp_path)
        assert any(s.name == "ratio" and s.kind == "property" for s in result.symbols)


# --- calls (WI-pinaj): the JavaScript of a QML file read with the qmljs grammar ---------------


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _calls(result: object) -> list[tuple[str, str, object, dict]]:
    """``(caller name, callee name, resolved_by, meta)`` of every calls edge."""
    by_id = {s.id: s for s in result.symbols}  # type: ignore[attr-defined]
    rows = []
    for edge in result.edges:  # type: ignore[attr-defined]
        assert edge.edge_type == "calls"
        meta = edge.meta or {}
        callee = by_id[edge.dst].name if edge.dst in by_id else meta["callee_name"]
        rows.append((by_id[edge.src].name, callee, edge.resolved_by, meta))
    return rows


def _pairs(result: object) -> set[tuple[str, str, object]]:
    return {(src, dst, mark) for src, dst, mark, _ in _calls(result)}


def _kinds_by_id(result: object) -> dict[str, str]:
    return {s.id: s.kind for s in result.symbols}  # type: ignore[attr-defined]


class TestQmlCalls:
    """Calls in a QML file's JavaScript, signal emits and handlers."""

    def test_call_in_a_function_binds_the_same_file_function(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "import QtQuick 2.0\nItem {\n    function helper() { return 1 }\n"
            "    function run() {\n        helper()\n    }\n}\n")})
        assert _pairs(analyze_qml(tmp_path)) == {("run", "helper", "lexical_scope")}

    def test_a_signal_emit_is_a_call_of_the_signal(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": "Item {\n    signal done()\n    function run() { done() }\n}\n"})
        result = analyze_qml(tmp_path)
        assert _pairs(result) == {("run", "done", "lexical_scope")}
        assert _kinds_by_id(result)[result.edges[0].dst] == "signal"

    def test_a_handler_calls_from_its_signal(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    signal done()\n    function helper() { return 1 }\n"
            "    onDone: helper()\n    onFinished: {\n        helper()\n    }\n}\n")})
        result = analyze_qml(tmp_path)
        # ``onDone`` runs when ``done`` is emitted: its calls come from the signal. ``onFinished``
        # names no signal of this object (a library's): its call comes from the component.
        assert _pairs(result) == {("done", "helper", "lexical_scope"), ("Item", "helper", "lexical_scope")}
        callers = {_kinds_by_id(result)[e.src] for e in result.edges}
        assert callers == {"signal", "component"}

    def test_a_call_outside_a_function_comes_from_the_component(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Rectangle {\n    function size() { return 1 }\n    width: size()\n"
            "    Text {\n        text: size()\n    }\n}\n")})
        assert _pairs(analyze_qml(tmp_path)) == {("Rectangle", "size", "lexical_scope")}
        assert len(analyze_qml(tmp_path).edges) == 2

    def test_no_component_symbol_no_caller(self, tmp_path: Path) -> None:
        # The root is not at column 0, so the line patterns give it no symbol: nothing holds the call.
        _write(tmp_path, {"A.qml": "  Item {\n    function f() { return 1 }\n    width: f()\n}\n"})
        result = analyze_qml(tmp_path)
        assert {s.kind for s in result.symbols} == {"function"}
        assert result.edges == []

    def test_the_scope_object_and_the_root_are_not_ordered(self, tmp_path: Path) -> None:
        # The Qt page gives the scope object's and the root object's names no order between them:
        # a name both declare is unresolved; a name one of them declares binds there.
        _write(tmp_path, {"A.qml": (
            "Item {\n    function pick() { return 1 }\n    Rectangle {\n"
            "        function pick() { return 2 }\n        function own() { return 2 }\n"
            "        function use() { pick(); own() }\n    }\n"
            "    function top() { pick() }\n}\n")})
        result = analyze_qml(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        rows = {(by_id[e.src].name, e.line, by_id[e.dst].span.start_line if e.dst in by_id else None)
                for e in result.edges}
        assert rows == {("use", 6, None), ("use", 6, 5), ("top", 8, 2)}

    def test_an_id_comes_before_a_member_name(self, tmp_path: Path) -> None:
        # "IDs ... always take precedence over other property names (except for those in the
        # JavaScript Scope)": ``helper`` is the object, not the root's function.
        _write(tmp_path, {"A.qml": (
            "Item {\n    function helper() { return 1 }\n    Rectangle { id: helper }\n"
            "    function run() { helper() }\n"
            "    function run2() { var helper = f; helper() }\n}\n")})
        assert _pairs(analyze_qml(tmp_path)) == {("run", "helper", None), ("run2", "helper", None)}

    def test_a_nested_object_member_is_not_visible_from_the_root(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    Rectangle {\n        function inner() { return 1 }\n    }\n"
            "    function top() { inner() }\n}\n")})
        rows = _calls(analyze_qml(tmp_path))
        assert [(src, dst, mark) for src, dst, mark, _ in rows] == [("top", "inner", None)]
        assert rows[0][3].get("call_construct") is None

    def test_a_javascript_inner_function_shadows_the_component(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    function step() { return 1 }\n    function run() {\n"
            "        function step() { return 2 }\n        step()\n    }\n}\n")})
        result = analyze_qml(tmp_path)
        (edge,) = result.edges
        assert next(s for s in result.symbols if s.id == edge.dst).span.start_line == 4
        assert edge.resolved_by == "lexical_scope"

    def test_an_inner_function_with_no_symbol_is_not_bound_elsewhere(self, tmp_path: Path) -> None:
        # ``inner`` shares its line with ``run``: the line patterns give it no symbol, and the
        # component's ``inner`` is shadowed, so the call is unresolved, not bound to the shadowed one.
        _write(tmp_path, {"A.qml": (
            "Item {\n    function inner() { return 1 }\n"
            "    function run() { function inner() { return 2 }; inner() }\n}\n")})
        assert _pairs(analyze_qml(tmp_path)) == {("run", "inner", None)}

    def test_a_parameter_or_local_shadows_the_component(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    id: root\n    function cb() { return 1 }\n    function bump() { return 1 }\n"
            "    function run(cb) { cb() }\n    function go() {\n        var root = other\n"
            "        root.bump()\n    }\n    function lam() { return [1].map(x => x()) }\n}\n")})
        rows = _calls(analyze_qml(tmp_path))
        assert {(src, dst, mark) for src, dst, mark, _ in rows} == {
            ("run", "cb", None), ("go", "bump", None), ("lam", "map", None), ("lam", "x", None)}

    def test_two_declarations_in_one_scope_are_unresolved(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    id: root\n    function twin() { return 1 }\n    function twin() { return 2 }\n"
            "    function run() { twin(); root.twin() }\n}\n")})
        assert _pairs(analyze_qml(tmp_path)) == {("run", "twin", None)}
        assert len(analyze_qml(tmp_path).edges) == 2

    def test_a_call_through_an_id_binds_the_object_member(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    id: root\n    signal activated()\n    function bump() { return 1 }\n"
            "    Rectangle {\n        id: box\n        function paint() { return 1 }\n"
            "        onWidthChanged: root.bump()\n    }\n"
            "    function run() { box.paint(); root.activated() }\n}\n")})
        assert _pairs(analyze_qml(tmp_path)) == {
            ("Item", "bump", "receiver_type"), ("run", "paint", "receiver_type"),
            ("run", "activated", "receiver_type")}

    def test_a_call_through_an_id_of_a_tree_component_carries_its_type(self, tmp_path: Path) -> None:
        _write(tmp_path, {
            "Counter.qml": "Item {\n    function reset() { return 1 }\n}\n",
            "parts/Gauge.qml": "Item {\n    function show() { return 1 }\n}\n",
            "Main.qml": (
                'import QtQuick 2.0\nimport "parts" as P\nimport "lib.js" as L\nItem {\n'
                "    Counter { id: counter }\n    P.Gauge { id: gauge }\n    MouseArea { id: mouse }\n"
                "    function run() {\n        counter.reset()\n        gauge.show()\n"
                "        mouse.press()\n        L.go()\n    }\n}\n"),
        })
        rows = {dst: meta for src, dst, mark, meta in _calls(analyze_qml(tmp_path)) if src == "run"}
        assert set(rows) == {"reset", "show", "press", "go"}
        assert all(meta["call_construct"] == "method" for meta in rows.values())
        assert rows["reset"]["receiver_type_hint"] == "Counter"
        assert rows["show"]["receiver_type_hint"] == "Gauge"
        # A library type, and a JavaScript import: no type of the tree to name.
        assert "receiver_type_hint" not in rows["press"]
        assert "receiver_type_hint" not in rows["go"]

    def test_a_directory_import_without_alias_makes_its_types_visible(self, tmp_path: Path) -> None:
        _write(tmp_path, {
            "ui/Gauge.qml": "Item {\n    function show() { return 1 }\n}\n",
            "app/Main.qml": ('import "../ui"\nItem {\n    Gauge { id: gauge }\n'
                             "    function run() { gauge.show() }\n}\n"),
        })
        (row,) = _calls(analyze_qml(tmp_path))
        assert row[3]["receiver_type_hint"] == "Gauge"

    def test_an_inline_component_has_its_own_scope(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    id: root\n    function outer() { return 1 }\n"
            "    component Inner: Rectangle {\n        id: inner\n"
            "        function own() { return 1 }\n"
            "        function run() {\n            own()\n            outer()\n"
            "            inner.own()\n            root.outer()\n        }\n    }\n}\n")})
        assert _pairs(analyze_qml(tmp_path)) == {
            ("run", "own", "lexical_scope"), ("run", "outer", None),
            ("run", "own", "receiver_type")}

    def test_a_component_delegate_is_scoped_inside_its_outer_component(self, tmp_path: Path) -> None:
        # "Component Instance Hierarchy": a component declared inside another (a ``Component {}``
        # delegate) is scoped as a child of the outer one: its own root and ids first, then the
        # outer component's. Its ids are its own: the outer component does not see them.
        _write(tmp_path, {"A.qml": (
            "Item {\n    id: page\n    function fmt() { return 1 }\n    function shared() { return 1 }\n"
            "    ListView {\n        delegate: Component {\n            Rectangle {\n"
            "                id: card\n                function own() { return 2 }\n"
            "                function shared() { return 2 }\n"
            "                Text {\n                    text: own() + fmt() + shared() + page.fmt()\n"
            "                }\n            }\n        }\n    }\n"
            "    function run() { card.own() }\n}\n")})
        result = analyze_qml(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        rows = {(by_id[e.src].name, by_id[e.dst].name if e.dst in by_id else e.meta["callee_name"],
                 by_id[e.dst].span.start_line if e.dst in by_id else None, e.resolved_by)
                for e in result.edges}
        assert rows == {
            ("Item", "own", 9, "lexical_scope"), ("Item", "fmt", 3, "lexical_scope"),
            ("Item", "shared", 10, "lexical_scope"), ("Item", "fmt", 3, "receiver_type"),
            ("run", "own", None, None)}

    def test_names_the_language_defines_make_no_edge(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    function run() {\n        console.log(qsTr(\"x\"))\n"
            "        Math.max(parseInt(\"1\"), 2)\n        Qt.quit()\n    }\n}\n")})
        assert analyze_qml(tmp_path).edges == []

    #: ECMA-262, "The Global Object": its value, function, constructor and other properties.
    ECMASCRIPT_GLOBALS = (
        "globalThis Infinity NaN undefined eval isFinite isNaN parseFloat parseInt decodeURI "
        "decodeURIComponent encodeURI encodeURIComponent AggregateError Array ArrayBuffer "
        "AsyncDisposableStack BigInt BigInt64Array BigUint64Array Boolean DataView Date "
        "DisposableStack Error EvalError FinalizationRegistry Float16Array Float32Array "
        "Float64Array Function Int8Array Int16Array Int32Array Iterator Map Number Object Promise "
        "Proxy RangeError ReferenceError RegExp Set SharedArrayBuffer String SuppressedError Symbol "
        "SyntaxError TypeError Uint8Array Uint8ClampedArray Uint16Array Uint32Array URIError "
        "WeakMap WeakRef WeakSet Atomics JSON Math Reflect").split()
    #: Qt documentation, "QML Global Object": the host objects and functions.
    QML_GLOBALS = ("Qt qsTr qsTranslate qsTrId QT_TR_NOOP QT_TRANSLATE_NOOP QT_TRID_NOOP gc print "
                   "console XMLHttpRequest DOMException").split()

    @pytest.mark.parametrize("name", ECMASCRIPT_GLOBALS + QML_GLOBALS)
    def test_every_global_object_name_makes_no_edge(self, tmp_path: Path, name: str) -> None:
        _write(tmp_path, {"A.qml": f"Item {{\n    function run() {{ {name}(); {name}.m() }}\n}}\n"})
        assert analyze_qml(tmp_path).edges == []

    def test_a_declaration_shadows_a_library_name(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": "Item {\n    function print() { return 1 }\n    function run() { print() }\n}\n"})
        assert _pairs(analyze_qml(tmp_path)) == {("run", "print", "lexical_scope")}

    def test_other_receivers_and_callees(self, tmp_path: Path) -> None:
        _write(tmp_path, {"A.qml": (
            "Item {\n    function run() {\n        model.get(0)\n        this.reset()\n"
            "        a.b.c()\n        handlers[0]()\n        f()()\n        missing()\n    }\n}\n")})
        rows = _calls(analyze_qml(tmp_path))
        assert {dst: meta.get("call_construct") for _, dst, _, meta in rows} == {
            "get": "method", "reset": "method", "c": "method", "f": None, "missing": None}
        assert all(mark is None for _, _, mark, _ in rows)


class TestQmlShapeIds:
    """A ``function`` symbol takes the shape of its ``function_declaration``
    (WI-gifak decision D2): one skeleton, one shape; another body, another."""

    def test_functions_are_shaped_from_their_declarations(self, tmp_path: Path) -> None:
        (tmp_path / "Shapes.qml").write_text(
            "Item {\n"
            "    property int size: 0\n"
            "    function alpha(x) { if (x > 1) { return 1; } return 2; }\n"
            "    function beta(y) { if (y > 2) { return 3; } return 4; }\n"
            "    function gamma(z) { while (z > 0) { z -= 1; } return z; }\n"
            "    function outer(a) {\n"
            "        function inner(b) { return b; }\n"
            "        return inner(a);\n"
            "    }\n"
            "/*\n"
            "    function commented(c) {\n"
            "*/\n"
            "}\n"
        )
        syms = {s.name: s for s in analyze_qml(tmp_path).symbols}
        assert syms["alpha"].shape_id and syms["alpha"].shape_id == syms["beta"].shape_id
        assert syms["gamma"].shape_id and syms["gamma"].shape_id != syms["alpha"].shape_id
        assert syms["inner"].shape_id and syms["outer"].shape_id
        # A line the pattern reads as a function inside a comment: no
        # declaration in the tree, so no shape.
        assert syms["commented"].kind == "function"
        assert syms["commented"].shape_id is None
        assert syms["size"].shape_id is None and syms["Item"].shape_id is None
