# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""A construct nested thousands deep is read, not a ``RecursionError``.

Every helper of the JavaScript/TypeScript pass that followed the syntax tree
by calling itself once per level ended the pass on a file nesting deeper than
Python's recursion limit: a call or promise chain
(``_get_receiver_name``, ``_registration_receiver``), a destructuring
pattern (``_pattern_binding_names``), a type (``_collect_type_identifiers``),
a route configuration (``_extract_route_objects``). Each now keeps its own
stack, with the result it gave on an ordinary file; ``_ts_value_to_python``
reads nested arrays only to a bound, past which an array is its text, so a
symbol's ``meta`` never nests as deep as the source.

The depth is past the recursion limit, and the helpers are tested on their
own: the whole pass over such a nest still costs the square of its depth
(each node asks for the nodes around it), which ``test_js_ts_linear_work``
holds to one walk per question.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import tree_sitter
import tree_sitter_javascript
import tree_sitter_typescript

from hypergumbo_lang_mainstream import js_ts
from hypergumbo_lang_mainstream.js_ts import analyze_javascript

DEPTH = sys.getrecursionlimit() * 5


def _parse(text: str, *, ts: bool = False) -> tuple[tree_sitter.Node, bytes]:
    language = tree_sitter_typescript.language_typescript() if ts else tree_sitter_javascript.language()
    source = text.encode()
    return tree_sitter.Parser(tree_sitter.Language(language)).parse(source).root_node, source


def _first(root: tree_sitter.Node, kind: str) -> tree_sitter.Node:
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == kind:
            return node
        stack.extend(reversed(node.children))
    raise AssertionError(kind)  # pragma: no cover - every test finds its node


class TestAChain:
    def test_the_receiver_of_a_long_chain(self) -> None:
        root, source = _parse("App" + ".b()" * DEPTH + ";")
        call = _first(root, "call_expression")
        member = call.child_by_field_name("function")
        assert js_ts._get_receiver_name(member, source) == "app"

    def test_the_registration_receiver_of_a_long_chain(self) -> None:
        root, source = _parse("program" + ".command('x')" * DEPTH + ".on;")
        member = _first(root, "member_expression")
        assert js_ts._registration_receiver(member, source) == "program.on"

    @pytest.mark.parametrize(("text", "expected"), [
        ("a.b.c;", "a.b.c"),
        ("this.x;", "this.x"),
        ("f(1).x;", "f.x"),
        ("io.of('/ns').x;", "io.x"),
        ("a[0].x;", None),
        ("(new X()).x;", None),
        ("a.#p.x;", None),
    ])
    def test_the_registration_receiver_of_an_ordinary_chain(self, text: str, expected: str | None) -> None:
        root, source = _parse(text)
        statement = _first(root, "expression_statement")
        assert js_ts._registration_receiver(statement.named_children[0], source) == expected

    @pytest.mark.parametrize(("text", "expected"), [
        ("Router.route('/p').get();", "router"),
        ("express.Router().get();", "express"),
        ("(a).get();", None),
        ("a[0].get();", None),
    ])
    def test_the_receiver_of_an_ordinary_chain(self, text: str, expected: str | None) -> None:
        root, source = _parse(text)
        member = _first(root, "call_expression").child_by_field_name("function")
        assert js_ts._get_receiver_name(member, source) == expected


class TestAPattern:
    def test_the_names_of_a_deep_pattern(self, tmp_path: Path) -> None:
        root, source = _parse("var " + "{a:" * DEPTH + "b" + "}" * DEPTH + " = x;")
        pattern = _first(root, "object_pattern")
        assert js_ts._pattern_binding_names(pattern, source) == ["b"]

    def test_the_names_come_in_the_order_written(self) -> None:
        root, source = _parse(
            "function f(a, {b, c: [d, ...e], g = 1}, [h = k], ...i) {}",
        )
        params = _first(root, "formal_parameters")
        assert js_ts._pattern_binding_names(params, source) == ["a", "b", "d", "e", "g", "h", "i"]

    def test_typescript_parameters(self) -> None:
        root, source = _parse("function f(a: T, b?: U, {c}: V) {}", ts=True)
        params = _first(root, "formal_parameters")
        assert js_ts._pattern_binding_names(params, source) == ["a", "b", "c"]

    def test_a_file_declaring_a_deep_pattern_is_analysed(self, tmp_path: Path) -> None:
        (tmp_path / "a.js").write_text(
            "function f(" + "{a:" * DEPTH + "b" + "}" * DEPTH + ") { g(); }\nfunction g() {}\n",
        )
        result = analyze_javascript(tmp_path)
        assert {"f", "g"} <= {s.name for s in result.symbols}
        assert not [f for f in result.run.failed_files if "RecursionError" in f["reason"]]


class TestAType:
    def test_the_identifiers_of_a_deep_type(self) -> None:
        root, source = _parse("let v: " + "A<" * DEPTH + "B" + ">" * DEPTH + ";", ts=True)
        annotation = _first(root, "type_annotation")
        names = js_ts._collect_type_identifiers(annotation, source)
        assert names == ["A"] * DEPTH + ["B"]

    def test_document_order_and_no_builtin(self) -> None:
        root, source = _parse("let v: Foo<string, Bar<User>> | Item[];", ts=True)
        annotation = _first(root, "type_annotation")
        assert js_ts._collect_type_identifiers(annotation, source) == ["Foo", "Bar", "User", "Item"]


class TestARouteConfiguration:
    def test_deeply_nested_children(self) -> None:
        depth = DEPTH // 5 * 2
        text = (
            "createBrowserRouter([" + "{path: 'p', children: [" * depth
            + "{path: 'leaf', element: <Leaf />}" + "]}" * depth + "]);"
        )
        root, source = _parse(text)
        routes: list[tuple[str, str | None, dict[str, str | None]]] = []
        js_ts._extract_route_objects(_first(root, "array"), source, "", routes)
        assert len(routes) == depth + 1
        assert routes[-1] == ("/".join(["p"] * depth + ["leaf"]), "Leaf", {})

    def test_parent_children_then_sibling(self) -> None:
        text = (
            "createBrowserRouter([{path: 'a', children: [{path: 'b'}, {path: 'c'}]},"
            " {path: 'd'}, 1]);"
        )
        root, source = _parse(text)
        routes: list[tuple[str, str | None, dict[str, str | None]]] = []
        js_ts._extract_route_objects(_first(root, "array"), source, "", routes)
        assert [r[0] for r in routes] == ["a", "a/b", "a/c", "d"]


class TestAValue:
    def test_an_array_past_the_bound_is_its_text(self) -> None:
        root, source = _parse("[" * DEPTH + "1" + "]" * DEPTH + ";")
        value = js_ts._ts_value_to_python(_first(root, "array"), source)
        for _ in range(js_ts._VALUE_ARRAY_DEPTH):
            assert isinstance(value, list) and len(value) == 1
            value = value[0]
        assert value == "[" * (DEPTH - js_ts._VALUE_ARRAY_DEPTH) + "1" + "]" * (DEPTH - js_ts._VALUE_ARRAY_DEPTH)

    def test_an_ordinary_array(self) -> None:
        root, source = _parse("[1, 'a', [true, x.y], 2.5];")
        assert js_ts._ts_value_to_python(_first(root, "array"), source) == [1, "a", [True, "x.y"], 2.5]


class TestOneFileThatRaisesIsSkipped:
    """Whatever raises while one file is read costs that file, recorded in
    ``limits.failed_files`` (``analysis_error``), never the pass: in Pass 1
    (a script, a single-file component), in Pass 2 (edges) and in Pass 3
    (usage contexts)."""

    @staticmethod
    def _repo(root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "bad.js").write_text("function bad() { ok(); }\nexpress().get('/b', bad);\n")
        (root / "ok.js").write_text("function ok() { bad(); }\nexpress().get('/o', ok);\n")
        (root / "bad.vue").write_text("<script>\nfunction badv() {}\n</script>\n")
        (root / "ok.vue").write_text("<script>\nfunction okv() {}\n</script>\n")
        return root

    @staticmethod
    def _raising(original, monkeypatch: pytest.MonkeyPatch, name: str):  # type: ignore[no-untyped-def]
        def patched(*args, **kwargs):  # type: ignore[no-untyped-def]
            if any(isinstance(a, Path) and a.stem == "bad" for a in args):
                raise RecursionError("maximum recursion depth exceeded")
            return original(*args, **kwargs)
        monkeypatch.setattr(js_ts, name, patched)

    def test_in_the_symbol_pass(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._raising(js_ts._extract_symbols, monkeypatch, "_extract_symbols")
        result = analyze_javascript(self._repo(tmp_path))
        names = {s.name for s in result.symbols}
        assert {"ok", "okv"} <= names and not {"bad", "badv"} & names
        assert not {e.src for e in result.edges} & {"bad.js", "bad.vue"}
        failed = {f["path"]: f["reason"] for f in result.run.failed_files}
        assert failed["bad.js"].startswith("analysis_error: symbols: RecursionError")
        assert failed["bad.vue"].startswith("analysis_error: symbols: RecursionError")
        assert result.run.files_skipped == 2

    def test_in_the_edge_pass(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._raising(js_ts._extract_edges, monkeypatch, "_extract_edges")
        result = analyze_javascript(self._repo(tmp_path))
        assert {"ok", "bad"} <= {s.name for s in result.symbols}
        assert {Path(e.src.split(":")[1]).name for e in result.edges if e.edge_type == "calls"} == {"ok.js"}
        failed = {f["path"]: f["reason"] for f in result.run.failed_files}
        assert failed["bad.js"].startswith("analysis_error: edges: RecursionError")

    def test_in_the_usage_context_pass(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._raising(js_ts._extract_hapi_usage_contexts, monkeypatch, "_extract_hapi_usage_contexts")
        result = analyze_javascript(self._repo(tmp_path))
        paths = {Path(u.path).name for u in result.usage_contexts if u.context_name != "registration"}
        assert "bad.js" not in paths
        failed = {f["path"]: f["reason"] for f in result.run.failed_files}
        assert failed["bad.js"].startswith("analysis_error: usage contexts: RecursionError")
