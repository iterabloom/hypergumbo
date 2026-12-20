# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for hypergumbo.analyze.base module.

Tests the shared infrastructure used by all tree-sitter analyzers:
- iter_tree: Iterative tree traversal
- iter_tree_with_context: Context-aware traversal
- node_text, find_child_by_type, find_child_by_field: Node helpers
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    emit_module_attribute_refs,
    extract_doc_comment,
    find_child_by_field,
    find_child_by_type,
    is_grammar_available,
    ancestor_labels,
    block_prelude,
    html_element_tag,
    is_table_kind,
    iter_tree,
    iter_tree_with_context,
    make_doc_stable_id,
    make_doc_symbol_ids,
    make_entry_stable_id,
    make_file_id,
    make_protocol_stable_id,
    make_route_stable_id,
    make_route_symbol,
    make_site_stable_id,
    make_symbol_id,
    make_typed_stable_id,
    make_unresolved_edge,
    node_text,
    normalize_generic_params,
    normalize_signature_go,
    normalize_signature_names_first,
    normalize_signature_php,
    normalize_signature_types_first,
    populate_docstrings_from_tree,
    split_params_top_level,
    strip_fqn_prefix,
    synthesize_file_anchors_for_node_bearing_paths,
    synthesize_file_anchors_for_paths,
    synthesize_file_symbols_for_dangling_edges,
    visibility_from_modifiers,
    widen_route_stable_ids,
)
from hypergumbo_core.ir import Edge, ExternalRef, Span, Symbol
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX, STAND_IN_FINGERPRINT_PREFIX

if TYPE_CHECKING:
    pass


class TestIterTree:
    """Tests for iter_tree function."""

    def test_iterates_all_nodes(self) -> None:
        """Should yield all nodes in the tree."""
        # Build mock tree: root -> [child1, child2 -> [grandchild]]
        grandchild = MagicMock()
        grandchild.children = []
        grandchild.type = "identifier"

        child1 = MagicMock()
        child1.children = []
        child1.type = "type"

        child2 = MagicMock()
        child2.children = [grandchild]
        child2.type = "function"

        root = MagicMock()
        root.children = [child1, child2]
        root.type = "program"

        nodes = list(iter_tree(root))

        assert len(nodes) == 4
        assert nodes[0] is root
        assert nodes[1] is child1
        assert nodes[2] is child2
        assert nodes[3] is grandchild

    def test_handles_empty_tree(self) -> None:
        """Should handle a tree with only root node."""
        root = MagicMock()
        root.children = []
        root.type = "program"

        nodes = list(iter_tree(root))

        assert len(nodes) == 1
        assert nodes[0] is root

    def test_depth_first_order(self) -> None:
        """Should traverse in depth-first order."""
        # Build: root -> [a -> [a1, a2], b -> [b1]]
        a1 = MagicMock(children=[], type="a1")
        a2 = MagicMock(children=[], type="a2")
        b1 = MagicMock(children=[], type="b1")
        a = MagicMock(children=[a1, a2], type="a")
        b = MagicMock(children=[b1], type="b")
        root = MagicMock(children=[a, b], type="root")

        types = [n.type for n in iter_tree(root)]

        # Depth-first: root, a, a1, a2, b, b1
        assert types == ["root", "a", "a1", "a2", "b", "b1"]


_CURSOR_WALK_SOURCE = b"""\
#include <stdio.h>
struct point { int x; int y; };
static int add(int a, int b) { return a + b; }
int main(void) {
    struct point p = {1, 2};
    if (p.x) { printf("%d", add(p.x, p.y)); } else { return 1 }
    return 0;
}
"""


def _children_walk(root: Any) -> list[Any]:
    """The reference walk: a stack of ``children`` lists, leftmost first."""
    out, stack = [], [root]
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(reversed(node.children))
    return out


def _children_walk_with_context(root: Any, types: set[str]) -> list[Any]:
    out, stack = [], [(root, None)]
    while stack:
        node, context = stack.pop()
        out.append((node, context))
        inner = node if node.type in types else context
        stack.extend((child, inner) for child in reversed(node.children))
    return out


def _where(node: Any) -> tuple[int, int, str]:
    return (node.start_byte, node.end_byte, node.type)


class TestIterTreeCursorWalk:
    """On a real tree, the cursor walk visits what a ``children`` walk does,
    in the same order, and stays inside a subtree it starts from."""

    @staticmethod
    def _tree() -> Any:
        import tree_sitter_language_pack as tlp

        return tlp.get_parser("c").parse(_CURSOR_WALK_SOURCE)

    def test_matches_children_walk_on_whole_tree(self) -> None:
        tree = self._tree()
        root = tree.root_node
        assert root.has_error  # the missing ';' makes ERROR/MISSING nodes too
        walked = [_where(n) for n in iter_tree(root)]
        assert walked == [_where(n) for n in _children_walk(root)]
        assert walked[0] == _where(root)

    def test_subtree_walk_stays_inside_the_subtree(self) -> None:
        root = self._tree().root_node
        for sub in root.children:
            walked = [_where(n) for n in iter_tree(sub)]
            assert walked == [_where(n) for n in _children_walk(sub)]
            assert all(
                sub.start_byte <= start and end <= sub.end_byte
                for start, end, _ in walked
            )

    def test_leaf_walk_yields_only_the_leaf(self) -> None:
        leaf = self._tree().root_node
        while leaf.children:
            leaf = leaf.children[0]
        assert [_where(n) for n in iter_tree(leaf)] == [_where(leaf)]

    def test_the_node_a_walk_starts_from_is_the_first_node_it_yields(self) -> None:
        """The walk yields the node it was given, the same object, as the
        ``children`` walk did: a caller may skip it by identity
        (``n is not root``), and a fresh ``Node`` for it is never ``root``.
        Scala's package-form reading skipped a braced package that way, and
        read every braced ``package p.q { }`` as nested in itself."""
        root = self._tree().root_node
        for start in (root, *root.children):
            assert next(iter_tree(start)) is start
            assert next(iter_tree_with_context(start, {"function_definition"}))[0] is start
        main = [c for c in root.children if c.type == "function_definition"][-1]
        contexts = {id(c) for n, c in iter_tree_with_context(main, {"function_definition"}) if c}
        assert contexts == {id(main)}

    def test_walk_with_context_matches_children_walk(self) -> None:
        root = self._tree().root_node
        types = {"function_definition", "compound_statement"}
        walked = [
            (_where(n), None if c is None else _where(c))
            for n, c in iter_tree_with_context(root, types)
        ]
        expected = [
            (_where(n), None if c is None else _where(c))
            for n, c in _children_walk_with_context(root, types)
        ]
        assert walked == expected
        # A call inside main's if-body has the innermost block as context.
        call = next(w for w in walked if w[0][2] == "call_expression")
        assert call[1] is not None and call[1][2] == "compound_statement"

    def test_walk_with_context_of_a_subtree(self) -> None:
        root = self._tree().root_node
        main = [c for c in root.children if c.type == "function_definition"][-1]
        walked = [
            (_where(n), None if c is None else _where(c))
            for n, c in iter_tree_with_context(main, {"function_definition"})
        ]
        assert walked[0] == (_where(main), None)
        assert all(c == _where(main) for _, c in walked[1:])
        assert len(walked) == len(_children_walk(main))


class TestAncestorLabels:
    """``ancestor_labels``: the enclosing scopes a producer hashes (WI-tusad)."""

    def test_outermost_first_skipping_unlabeled_and_self(self) -> None:
        node = MagicMock(type="leaf")
        inner = MagicMock(type="section", title="Setup")
        block = MagicMock(type="block")
        outer = MagicMock(type="section", title="Intro")
        node.parent, inner.parent, block.parent, outer.parent = inner, block, outer, None
        node.title = "Self"

        def label(n):
            return n.title if n.type == "section" else None

        assert ancestor_labels(node, label) == ["Intro", "Setup"]
        assert ancestor_labels(outer, label) == []


class TestScopeLabels:
    """The shared ``label_of`` helpers for scope chains (INV-punig)."""

    def test_html_element_tag_names_elements_only(self) -> None:
        import tree_sitter_language_pack as tlp

        tree = tlp.get_parser("html").parse(b"<div><p>x</p><br/></div>")
        div = tree.root_node.children[0]
        paragraph = next(c for c in div.children if c.type == "element")
        assert html_element_tag(div) == "div"
        assert html_element_tag(paragraph) == "p"
        assert html_element_tag(tree.root_node) is None

    def test_block_prelude_is_the_text_before_the_block(self) -> None:
        import tree_sitter_language_pack as tlp

        source = b".btn-#{$name}  > a {\n  color: red;\n}\n@if $x { .y { z: 1; } }\n"
        tree = tlp.get_parser("scss").parse(source)
        rule, conditional = tree.root_node.children[0], tree.root_node.children[1]
        assert block_prelude(rule) == ".btn-#{$name} > a"
        assert block_prelude(conditional) == "@if $x"
        assert block_prelude(tree.root_node) is None


def test_is_table_kind_names_the_backstop_table() -> None:
    assert is_table_kind("class") and is_table_kind("file") and is_table_kind("template")
    assert not is_table_kind("function") and not is_table_kind("stage")


class TestIterTreeWithContext:
    """Tests for iter_tree_with_context function."""

    def test_tracks_function_context(self) -> None:
        """Should track enclosing function for nested nodes."""
        # Build: root -> [func_def -> [call_expr]]
        call_expr = MagicMock(children=[], type="call_expression")
        func_def = MagicMock(children=[call_expr], type="function_definition")
        root = MagicMock(children=[func_def], type="program")

        results = list(iter_tree_with_context(root, {"function_definition"}))

        # root has no context, func_def has no context (it IS the context),
        # call_expr has func_def as context
        assert results[0] == (root, None)
        assert results[1] == (func_def, None)
        assert results[2] == (call_expr, func_def)

    def test_no_context_outside_function(self) -> None:
        """Should return None context for nodes outside any function."""
        import_node = MagicMock(children=[], type="import")
        root = MagicMock(children=[import_node], type="program")

        results = list(iter_tree_with_context(root, {"function_definition"}))

        assert results[0] == (root, None)
        assert results[1] == (import_node, None)

    def test_nested_contexts(self) -> None:
        """Should track innermost context when nested."""
        # Build: root -> [outer_func -> [inner_func -> [call]]]
        call = MagicMock(children=[], type="call")
        inner_func = MagicMock(children=[call], type="function_definition")
        outer_func = MagicMock(children=[inner_func], type="function_definition")
        root = MagicMock(children=[outer_func], type="program")

        results = list(iter_tree_with_context(root, {"function_definition"}))

        # call should have inner_func as context
        call_result = next(r for r in results if r[0].type == "call")
        assert call_result[1] is inner_func

    def test_multiple_context_types(self) -> None:
        """Should track context for multiple node types."""
        method_body = MagicMock(children=[], type="body")
        method = MagicMock(children=[method_body], type="method_definition")
        class_def = MagicMock(children=[method], type="class_definition")
        root = MagicMock(children=[class_def], type="program")

        # Track both class and method definitions
        results = list(
            iter_tree_with_context(root, {"class_definition", "method_definition"})
        )

        # method_body should have method as context (innermost)
        body_result = next(r for r in results if r[0].type == "body")
        assert body_result[1] is method


class TestNodeText:
    """Tests for node_text function."""

    def test_extracts_text(self) -> None:
        """Should extract text from node byte range."""
        node = MagicMock()
        node.start_byte = 6
        node.end_byte = 11
        source = b"hello world"

        result = node_text(node, source)

        assert result == "world"

    def test_handles_unicode(self) -> None:
        """Should handle UTF-8 encoded text."""
        node = MagicMock()
        node.start_byte = 0
        node.end_byte = 6
        source = "日本語".encode("utf-8")

        result = node_text(node, source)

        assert result == "日本"


class TestFindChildByType:
    """Tests for find_child_by_type function."""

    def test_finds_matching_child(self) -> None:
        """Should return first child matching type."""
        child1 = MagicMock()
        child1.type = "identifier"
        child2 = MagicMock()
        child2.type = "type"
        node = MagicMock()
        node.children = [child1, child2]

        result = find_child_by_type(node, "type")

        assert result is child2

    def test_returns_none_when_not_found(self) -> None:
        """Should return None when no child matches."""
        child = MagicMock()
        child.type = "identifier"
        node = MagicMock()
        node.children = [child]

        result = find_child_by_type(node, "type")

        assert result is None


class TestFindChildByField:
    """Tests for find_child_by_field function."""

    def test_delegates_to_node_method(self) -> None:
        """Should delegate to node's child_by_field_name method."""
        expected = MagicMock()
        node = MagicMock()
        node.child_by_field_name.return_value = expected

        result = find_child_by_field(node, "name")

        node.child_by_field_name.assert_called_once_with("name")
        assert result is expected


class TestMakeSymbolId:
    """Tests for make_symbol_id function."""

    def test_generates_correct_format(self) -> None:
        """Should generate ID in expected format."""
        result = make_symbol_id("go", "main.go", 10, 20, "main", "function")

        assert result == "go:main.go:10-20:main:function"


class TestMakeFileId:
    """Tests for make_file_id function."""

    def test_generates_correct_format(self) -> None:
        """Should generate file ID in expected format."""
        result = make_file_id("python", "src/main.py")

        assert result == "python:src/main.py:1-1:file:file"


class TestMakeRouteSymbol:
    """Tests for make_route_symbol — the WI-zugob route-marker chokepoint."""

    @staticmethod
    def _span(start: int = 8, end: int = 8):
        from hypergumbo_core.ir import Span

        return Span(start_line=start, end_line=end, start_col=0, end_col=5)

    def _mint(self, **kw):
        base = {
            "language": "go", "path": "main.go", "span": self._span(),
            "method": "GET", "route_path": "/users", "origin": "go",
            "origin_run_id": "uuid:test",
        }
        base.update(kw)
        return make_route_symbol(**base)

    def test_id_name_slot_round_trips_against_symbol_name(self) -> None:
        """ADR-0036 Ruling 1 holds by construction: the id's name slot
        round-trips against ``Symbol.name``. Guaranteeing that in one place,
        instead of in each producer, is the point of the chokepoint."""
        sym = self._mint()
        assert sym.name == "GET /users"
        assert sym.id.rsplit(":", 2)[-2] == sym.name

    def test_kind_is_function_not_the_route_fossil(self) -> None:
        """`route` is not a registered symbol kind (route markers are
        functions, ADR-0027), so an id kind-slot of `route` fails id_format."""
        sym = self._mint()
        assert sym.kind == "function"
        assert sym.id.rsplit(":", 1)[-1] == "function"

    def test_provenance_is_stamped(self) -> None:
        """The marker carries an ``origin_run_id`` and a registered ``origin``,
        which the cross_field and axis_conformance checks require (WI-zugob)."""
        sym = self._mint(origin="go", origin_run_id="uuid:abc")
        assert sym.origin == ["go"]
        assert sym.origin_run_id == "uuid:abc"

    def test_handler_ref_goes_to_meta_not_the_name(self) -> None:
        """The handler name must NOT become Symbol.name: a multi-method
        registration emits several markers at one span, so a handler-derived
        name-slot would collide their ids. route_handler resolves meta."""
        sym = self._mint(handler_ref="listUsers")
        assert sym.meta["handler_ref"] == "listUsers"
        assert sym.name == "GET /users"

    def test_multi_method_same_span_ids_do_not_collide(self) -> None:
        """The collision this naming direction exists to prevent."""
        get_sym = self._mint(method="GET")
        post_sym = self._mint(method="POST")
        assert get_sym.id != post_sym.id
        assert get_sym.stable_id != post_sym.stable_id

    def test_transport_sentinel_splits_out_of_the_verb_field(self) -> None:
        """INV-tibap: WS/LIVE/RPC are transports, not HTTP verbs."""
        sym = self._mint(method="WS", route_path="/ws")
        assert sym.meta["http_method"] is None
        assert sym.meta["route_protocol"] == "websocket"

    def test_empty_path_normalizes_to_root(self) -> None:
        """INV-nimik: an empty extracted path hashes as '/'."""
        sym = self._mint(route_path="")
        assert sym.meta["route_path"] == "/"
        assert sym.name == "GET /"
        assert sym.stable_id == make_route_stable_id("GET", "/")

    def test_colon_bearing_path_is_sanitized_in_the_id_only(self) -> None:
        """A path parameter like /posts/:id would otherwise push the id past
        its five anchored segments; Symbol.name keeps full fidelity."""
        sym = self._mint(route_path="/posts/:id")
        assert sym.name == "GET /posts/:id"
        assert sym.id.rsplit(":", 2)[-2] == "GET /posts/.id"

    def test_extra_meta_merges_and_role_is_overridable(self) -> None:
        """Producer-specific keys (view_name, wrapper_name) survive, and
        route_mount / route_include reuse the same chokepoint."""
        sym = self._mint(
            framework_role="route_mount", extra_meta={"view_name": "HomeView"},
        )
        assert sym.meta["framework_role"] == "route_mount"
        assert sym.meta["view_name"] == "HomeView"

    def test_line_span_is_derived(self) -> None:
        sym = self._mint(span=self._span(10, 14))
        assert sym.line_span == 5


class TestMakeRouteStableId:
    """Tests for make_route_stable_id — ADR-0035 §3 route identity."""

    def test_different_paths_produce_different_ids(self) -> None:
        """GET /users and GET /posts must NOT collide."""
        id1 = make_route_stable_id("GET", "/users")
        id2 = make_route_stable_id("GET", "/posts")
        assert id1 != id2

    def test_different_methods_produce_different_ids(self) -> None:
        """GET /users and POST /users must NOT collide."""
        id1 = make_route_stable_id("GET", "/users")
        id2 = make_route_stable_id("POST", "/users")
        assert id1 != id2

    def test_case_insensitive_method(self) -> None:
        """Method is normalized to uppercase internally."""
        id1 = make_route_stable_id("get", "/users")
        id2 = make_route_stable_id("GET", "/users")
        assert id1 == id2

    def test_returns_canonical_sha256_prefixed_form(self) -> None:
        """Result uses the canonical ``hgstableid<N>:<16hex>`` shape.

        Every ``make_*_stable_id`` factory returns this shape, so the
        ``id_format`` validator pins a single canonical form (INV-hunup).
        """
        result = make_route_stable_id("GET", "/users")
        assert result.startswith(STABLE_ID_PREFIX)
        suffix = result[len(STABLE_ID_PREFIX):]
        assert len(suffix) == 16
        assert all(c in "0123456789abcdef" for c in suffix)

    def test_deterministic(self) -> None:
        """Same inputs produce same output."""
        id1 = make_route_stable_id("POST", "/api/v1/items")
        id2 = make_route_stable_id("POST", "/api/v1/items")
        assert id1 == id2

    def test_empty_path_normalized_to_root(self) -> None:
        """Empty string path is normalized to '/' (INV-nimik)."""
        id_empty = make_route_stable_id("GET", "")
        id_root = make_route_stable_id("GET", "/")
        assert id_empty == id_root


class TestMakeSiteStableId:
    """ADR-0035 §3 SITE-axis call_site identity (v8, WI-napoh)."""

    def test_same_target_different_files_distinct(self) -> None:
        """The same request in two files must NOT collide."""
        a = make_site_stable_id("http", "a/client.py", "GET:/api/users")
        b = make_site_stable_id("http", "b/client.py", "GET:/api/users")
        assert a != b

    def test_same_inputs_deterministic(self) -> None:
        a = make_site_stable_id("db_query", "app.py", "SELECT:users")
        b = make_site_stable_id("db_query", "app.py", "SELECT:users")
        assert a == b

    def test_different_protocol_origin_distinct(self) -> None:
        a = make_site_stable_id("http", "app.py", "GET:/x")
        b = make_site_stable_id("db_query", "app.py", "GET:/x")
        assert a != b

    def test_different_target_distinct(self) -> None:
        a = make_site_stable_id("http", "app.py", "GET:/users")
        b = make_site_stable_id("http", "app.py", "POST:/users")
        assert a != b

    def test_canonical_shape(self) -> None:
        result = make_site_stable_id("http", "app.py", "GET:/users")
        assert result.startswith(STABLE_ID_PREFIX)
        suffix = result[len(STABLE_ID_PREFIX):]
        assert len(suffix) == 16
        assert all(c in "0123456789abcdef" for c in suffix)

    def test_site_namespace_cannot_collide_with_route(self) -> None:
        """The ``site:`` prefix keeps SITE ids disjoint from LOGICAL route ids."""
        # Even if a route's logical key string equalled a site target, the
        # namespace prefix differs, so the hashes differ.
        site = make_site_stable_id("", "", "GET:/users")
        route = make_route_stable_id("GET", "/users")
        assert site != route


def _route_sym(
    stable_id: str | None,
    path: str,
    language: str | None = "python",
    *,
    id_suffix: str = "route",
    framework_role: str | None = None,
    route_meta: bool = False,
    kind: str = "function",
) -> Symbol:
    """Build a route-ish Symbol exercising one of the three v8 widening markers."""
    meta: dict[str, object] = {}
    if framework_role is not None:
        meta["framework_role"] = framework_role
    if route_meta:
        meta["route_path"] = "/"
        meta["http_method"] = "GET"
    return Symbol(
        id=f"{language or 'x'}:{path}:1-1:thing:{id_suffix}",
        name="thing",
        kind=kind,
        language=language,
        path=path,
        span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
        stable_id=stable_id,
        meta=meta or None,
    )


class TestWidenRouteStableIds:
    """Post-pass folding file+language into LOGICAL route ids (v8, WI-gokiv)."""

    def test_same_route_distinct_across_files(self) -> None:
        """GET / in two files must NOT collide."""
        shared = make_route_stable_id("GET", "/")
        a = _route_sym(shared, "examples/auth/index.js", "javascript", id_suffix="route")
        b = _route_sym(shared, "examples/cookies/index.js", "javascript", id_suffix="route")
        n = widen_route_stable_ids([a, b])
        assert n == 2
        assert a.stable_id != b.stable_id

    def test_cross_language_distinct(self) -> None:
        """gin(Go) and express(JS) both minting route:GET:/ must not collide."""
        shared = make_route_stable_id("GET", "/")
        go = _route_sym(shared, "main.go", "go", id_suffix="route")
        js = _route_sym(shared, "main.go", "javascript", id_suffix="route")
        widen_route_stable_ids([go, js])
        assert go.stable_id != js.stable_id

    def test_location_independent(self) -> None:
        """Same repo-relative path → same widened id (no absolute path baked in)."""
        shared = make_route_stable_id("GET", "/")
        a = _route_sym(shared, "app/routes.py", "python", id_suffix="route")
        b = _route_sym(shared, "app/routes.py", "python", id_suffix="route")
        widen_route_stable_ids([a, b])
        assert a.stable_id == b.stable_id

    def test_identified_by_framework_role(self) -> None:
        shared = make_route_stable_id("GET", "/")
        a = _route_sym(shared, "a.go", "go", id_suffix="function", framework_role="route")
        b = _route_sym(shared, "b.go", "go", id_suffix="function", framework_role="route")
        assert widen_route_stable_ids([a, b]) == 2
        assert a.stable_id != b.stable_id

    def test_identified_by_route_meta(self) -> None:
        """Synthesized handler functions (id-suffix :function, no framework_role)."""
        shared = make_route_stable_id("GET", "/")
        a = _route_sym(shared, "a.js", "javascript", id_suffix="function", route_meta=True)
        b = _route_sym(shared, "b.js", "javascript", id_suffix="function", route_meta=True)
        assert widen_route_stable_ids([a, b]) == 2
        assert a.stable_id != b.stable_id

    def test_route_mount_suffix_widened(self) -> None:
        shared = make_route_stable_id("MOUNT", "/api")
        a = _route_sym(shared, "a.go", "go", id_suffix="route_mount")
        assert widen_route_stable_ids([a]) == 1

    def test_call_site_excluded(self) -> None:
        """SITE call_sites are file-anchored at mint (make_site_stable_id), not here."""
        sid = make_site_stable_id("http", "a.py", "GET:/")
        cs = _route_sym(sid, "a.py", None, id_suffix="call_site",
                        framework_role="route", kind="call_site")
        assert widen_route_stable_ids([cs]) == 0
        assert cs.stable_id == sid

    def test_plain_function_untouched(self) -> None:
        sid = make_route_stable_id("GET", "/")  # arbitrary id, no route markers
        fn = _route_sym(sid, "a.py", "python", id_suffix="function")
        assert widen_route_stable_ids([fn]) == 0
        assert fn.stable_id == sid

    def test_none_stable_id_skipped(self) -> None:
        none_route = _route_sym(None, "a.py", "python", id_suffix="route")
        assert widen_route_stable_ids([none_route]) == 0
        assert none_route.stable_id is None

    def test_pathless_skipped(self) -> None:
        sid = make_route_stable_id("GET", "/")
        no_path = _route_sym(sid, "", "python", id_suffix="route")
        assert widen_route_stable_ids([no_path]) == 0


class TestMakeEntryStableId:
    """Tests for make_entry_stable_id — ADR-0035 §3 entry-point identity."""

    def test_different_names_produce_different_ids(self) -> None:
        """Two @vertex functions with different names must NOT collide."""
        id1 = make_entry_stable_id("vertex", "main_vs", "shaders/a.wgsl")
        id2 = make_entry_stable_id("vertex", "shadow_vs", "shaders/a.wgsl")
        assert id1 != id2

    def test_different_types_produce_different_ids(self) -> None:
        """@vertex main and @fragment main must NOT collide."""
        id1 = make_entry_stable_id("vertex", "main", "shaders/a.wgsl")
        id2 = make_entry_stable_id("fragment", "main", "shaders/a.wgsl")
        assert id1 != id2

    def test_returns_canonical_sha256_prefixed_form(self) -> None:
        """Result uses the canonical ``hgstableid<N>:<16hex>`` shape.

        See ``TestMakeRouteStableId.test_returns_canonical_sha256_prefixed_form``
        for why the factory family shares one shape.
        """
        result = make_entry_stable_id("compute", "dispatch", "shaders/a.wgsl")
        assert result.startswith(STABLE_ID_PREFIX)
        suffix = result[len(STABLE_ID_PREFIX):]
        assert len(suffix) == 16
        assert all(c in "0123456789abcdef" for c in suffix)

    def test_deterministic(self) -> None:
        """Same inputs produce same output."""
        id1 = make_entry_stable_id("fragment", "main_fs", "shaders/a.wgsl")
        id2 = make_entry_stable_id("fragment", "main_fs", "shaders/a.wgsl")
        assert id1 == id2


class TestMakeProtocolStableId:
    """Tests for ``make_protocol_stable_id`` (INV-hunup)."""

    def test_returns_canonical_sha256_prefixed_form(self) -> None:
        """Result uses the canonical ``hgstableid<N>:<16hex>`` shape."""
        result = make_protocol_stable_id("db_query", "SELECT", "users")
        assert result.startswith(STABLE_ID_PREFIX)
        suffix = result[len(STABLE_ID_PREFIX):]
        assert len(suffix) == 16
        assert all(c in "0123456789abcdef" for c in suffix)

    def test_deterministic(self) -> None:
        """Same inputs produce same output."""
        id1 = make_protocol_stable_id("message_queue", "kafka", "publish", "users")
        id2 = make_protocol_stable_id("message_queue", "kafka", "publish", "users")
        assert id1 == id2

    def test_different_categories_produce_different_ids(self) -> None:
        """Same parts under different categories must NOT collide.

        The category namespace protects against e.g. a graphql resolver
        named ``Query.users`` colliding with a db_query SELECT on
        ``users`` if both happened to hash the same identity tuple.
        """
        id1 = make_protocol_stable_id("db_query", "users")
        id2 = make_protocol_stable_id("graphql_resolver", "users")
        assert id1 != id2

    def test_different_parts_produce_different_ids(self) -> None:
        """Order matters: ``(a, b)`` and ``(b, a)`` produce distinct ids."""
        id1 = make_protocol_stable_id("event_sourcing", "publish", "user.created")
        id2 = make_protocol_stable_id("event_sourcing", "user.created", "publish")
        assert id1 != id2

    def test_accepts_zero_parts(self) -> None:
        """``make_protocol_stable_id("category")`` hashes the bare category.

        Defensive — no current caller passes zero parts, but the factory
        accepts it (the join over an empty tuple yields just the
        category) so the API doesn't blow up on a future caller.
        """
        result = make_protocol_stable_id("category_only")
        assert result.startswith(STABLE_ID_PREFIX)
        assert len(result) == len(STABLE_ID_PREFIX) + 16


class TestMakeTypedStableId:
    """Tests for make_typed_stable_id — spec §6 typed tier typed-tier identity."""

    def test_returns_sha256_format(self) -> None:
        """Result uses hgstableid<N>:{16-hex} format."""
        result = make_typed_stable_id(
            "method", "(String,int)User", name="m", qualified_name="m"
        )
        assert result.startswith(STABLE_ID_PREFIX)
        assert len(result) == len(STABLE_ID_PREFIX) + 16

    def test_deterministic(self) -> None:
        """Same inputs produce same output."""
        id1 = make_typed_stable_id(
            "method", "(String,int)User", "public", name="m", qualified_name="m"
        )
        id2 = make_typed_stable_id(
            "method", "(String,int)User", "public", name="m", qualified_name="m"
        )
        assert id1 == id2

    def test_different_signatures_produce_different_ids(self) -> None:
        """Different normalized signatures produce different hashes."""
        id1 = make_typed_stable_id("method", "(String)void", name="m", qualified_name="m")
        id2 = make_typed_stable_id("method", "(int)void", name="m", qualified_name="m")
        assert id1 != id2

    def test_different_visibility_produces_different_ids(self) -> None:
        """Same signature with different visibility produces different hashes."""
        id1 = make_typed_stable_id(
            "method", "(String)void", "public", name="m", qualified_name="m"
        )
        id2 = make_typed_stable_id(
            "method", "(String)void", "private", name="m", qualified_name="m"
        )
        assert id1 != id2

    def test_different_containing_produces_different_ids(self) -> None:
        """Same signature in different containers produces different hashes."""
        id1 = make_typed_stable_id(
            "method", "(int)bool", "", f"{STABLE_ID_PREFIX}aaa", name="m", qualified_name="m"
        )
        id2 = make_typed_stable_id(
            "method", "(int)bool", "", f"{STABLE_ID_PREFIX}bbb", name="m", qualified_name="m"
        )
        assert id1 != id2

    def test_empty_visibility_accepted(self) -> None:
        """Empty visibility (Python, Go) produces a valid hash."""
        result = make_typed_stable_id(
            "function", "(int)bool", "", name="m", qualified_name="m"
        )
        assert result.startswith(STABLE_ID_PREFIX)

    def test_different_decorators_produce_different_ids(self) -> None:
        """Same signature with different decorators produces different hashes."""
        id1 = make_typed_stable_id(
            "function", "()", decorators="lru_cache", name="m", qualified_name="m"
        )
        id2 = make_typed_stable_id(
            "function", "()", decorators="", name="m", qualified_name="m"
        )
        assert id1 != id2

    def test_decorator_order_matters(self) -> None:
        """Decorator string is included verbatim; callers sort before passing."""
        id1 = make_typed_stable_id(
            "method", "(int)void", decorators="A,B", name="m", qualified_name="m"
        )
        id2 = make_typed_stable_id(
            "method", "(int)void", decorators="B,A", name="m", qualified_name="m"
        )
        assert id1 != id2

    def test_differs_from_untyped(self) -> None:
        """Typed tier hash differs from what untyped would produce."""
        # Typed uses normalized_signature, untyped uses param_count + arity_flags.
        # These should never collide since the sig components are different.
        typed = make_typed_stable_id(
            "method", "(String,int)User", "public", name="m", qualified_name="m"
        )
        # An untyped-tier hash would look like "method:2:False,False,False:..."
        # Verify they don't accidentally match (sanity check)
        assert "method:2:" not in typed


class TestVisibilityFromModifiers:
    """Tests for visibility_from_modifiers utility."""

    def test_public(self) -> None:
        assert visibility_from_modifiers(["public", "static"]) == "public"

    def test_private(self) -> None:
        assert visibility_from_modifiers(["private"]) == "private"

    def test_protected(self) -> None:
        assert visibility_from_modifiers(["protected", "abstract"]) == "protected"

    def test_internal(self) -> None:
        assert visibility_from_modifiers(["internal"]) == "internal"

    def test_no_visibility(self) -> None:
        assert visibility_from_modifiers(["static", "final"]) == ""

    def test_empty_list(self) -> None:
        assert visibility_from_modifiers([]) == ""

    def test_none_input(self) -> None:
        assert visibility_from_modifiers(None) == ""


class TestIsExportedFromModifiers:
    """Tests for WI-zimum is_exported_from_modifiers utility."""

    def test_public_is_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["public"]) is True

    def test_exported_is_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["exported"]) is True

    def test_pub_is_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["pub"]) is True

    def test_pub_crate_is_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["pub(crate)"]) is True

    def test_pub_super_is_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["pub(super)"]) is True

    def test_pub_in_path_is_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["pub(in ::my_mod)"]) is True

    def test_private_is_not_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["private"]) is False

    def test_unexported_is_not_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["unexported"]) is False

    def test_empty_list_is_not_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers([]) is False

    def test_none_is_not_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(None) is False

    def test_mixed_public_plus_static_is_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["public", "static"]) is True

    def test_only_non_exported_modifier_is_not_exported(self) -> None:
        from hypergumbo_core.analyze.base import is_exported_from_modifiers
        assert is_exported_from_modifiers(["static", "final"]) is False


class TestStripFqnPrefix:
    """Tests for strip_fqn_prefix utility."""

    def test_simple_name_unchanged(self) -> None:
        assert strip_fqn_prefix("String") == "String"

    def test_dotted_path_strips_prefix(self) -> None:
        assert strip_fqn_prefix("java.lang.String") == "String"

    def test_two_segment_path(self) -> None:
        assert strip_fqn_prefix("http.Request") == "Request"

    def test_preserves_generic_params(self) -> None:
        assert strip_fqn_prefix("java.util.List<String>") == "List<String>"

    def test_nested_fqn_in_generics(self) -> None:
        assert strip_fqn_prefix("java.util.Map<java.lang.String, Integer>") == (
            "Map<java.lang.String, Integer>"
        )

    def test_square_bracket_generics(self) -> None:
        assert strip_fqn_prefix("scala.collection.List[Int]") == "List[Int]"

    def test_empty_string(self) -> None:
        assert strip_fqn_prefix("") == ""


class TestNormalizeGenericParams:
    """Tests for normalize_generic_params utility."""

    def test_replaces_type_params(self) -> None:
        assert normalize_generic_params("List<T>", ["T"]) == "List<$0>"

    def test_multiple_params(self) -> None:
        result = normalize_generic_params("Map<K, V>", ["K", "V"])
        assert result == "Map<$0, $1>"

    def test_preserves_concrete_types(self) -> None:
        result = normalize_generic_params("Map<String, T>", ["T"])
        assert result == "Map<String, $0>"

    def test_empty_type_params(self) -> None:
        assert normalize_generic_params("List<String>", []) == "List<String>"

    def test_type_param_in_multiple_positions(self) -> None:
        result = normalize_generic_params("(T, T) -> T", ["T"])
        assert result == "($0, $0) -> $0"

    def test_replaces_any_case_but_not_a_member_type(self) -> None:
        assert normalize_generic_params("a => Map[a, x.a]", ["a"]) == "$0 => Map[$0, x.a]"
        assert normalize_generic_params("T.Element", ["T"]) == "$0.Element"

    def test_does_not_replace_substrings(self) -> None:
        # "T" should not match inside "String" or "Int"
        result = normalize_generic_params("Map<String, Int>", ["T"])
        assert result == "Map<String, Int>"


class TestSplitParamsTopLevel:
    """Tests for split_params_top_level utility."""

    def test_simple_params(self) -> None:
        assert split_params_top_level("int x, String y") == ["int x", "String y"]

    def test_generic_nesting(self) -> None:
        result = split_params_top_level("Map<String, Integer>, int x")
        assert result == ["Map<String, Integer>", "int x"]

    def test_empty_string(self) -> None:
        assert split_params_top_level("") == []

    def test_single_param(self) -> None:
        assert split_params_top_level("int x") == ["int x"]

    def test_nested_generics(self) -> None:
        result = split_params_top_level("Map<String, List<Integer>>, boolean flag")
        assert result == ["Map<String, List<Integer>>", "boolean flag"]


class TestNormalizeSignatureTypesFirst:
    """Tests for normalize_signature_types_first (Java, C#, Dart, Groovy)."""

    def test_java_basic(self) -> None:
        result = normalize_signature_types_first("(String name, int age) User")
        assert result == "(String,int)User"

    def test_java_void(self) -> None:
        result = normalize_signature_types_first("(String msg)")
        assert result == "(String)"

    def test_java_generics(self) -> None:
        result = normalize_signature_types_first(
            "(List<T> items) Map<K, V>", type_params=["T", "K", "V"]
        )
        assert result == "(List<$0>)Map<$1, $2>"

    def test_java_fqn(self) -> None:
        result = normalize_signature_types_first("(java.lang.String name) java.util.List")
        assert result == "(String)List"

    def test_java_varargs(self) -> None:
        result = normalize_signature_types_first("(String... args)")
        assert result == "(String)"

    def test_none_input(self) -> None:
        assert normalize_signature_types_first(None) is None

    def test_empty_input(self) -> None:
        assert normalize_signature_types_first("") is None

    def test_no_params(self) -> None:
        result = normalize_signature_types_first("() int")
        assert result == "()int"

    def test_constructor_no_return(self) -> None:
        result = normalize_signature_types_first("(String name, int age)")
        assert result == "(String,int)"

    def test_malformed_no_paren(self) -> None:
        assert normalize_signature_types_first("no parens here") is None

    def test_single_token_param(self) -> None:
        # Single token without space — treated as type
        result = normalize_signature_types_first("(int)")
        assert result == "(int)"

    def test_return_sep_colon(self) -> None:
        result = normalize_signature_types_first(
            "(String name): int", return_sep=":"
        )
        assert result == "(String)int"

    def test_void_return_not_skipped(self) -> None:
        result = normalize_signature_types_first(
            "(int x) void", skip_void_return=False
        )
        assert result == "(int)void"

    def test_empty_param_segment_skipped(self) -> None:
        """Empty param segments from consecutive commas are skipped."""
        result = normalize_signature_types_first("(int x,,String y) Result")
        assert result == "(int,String)Result"

    def test_unmatched_paren(self) -> None:
        """Unmatched opening paren returns None."""
        assert normalize_signature_types_first("(int x") is None


class TestNormalizeSignatureNamesFirst:
    """Tests for normalize_signature_names_first (Kotlin, Scala, Swift, Rust, TS, Python)."""

    def test_kotlin_basic(self) -> None:
        result = normalize_signature_names_first(
            "(name: String, age: Int): User", return_sep=":"
        )
        assert result == "(String,Int)User"

    def test_kotlin_no_return(self) -> None:
        result = normalize_signature_names_first("(msg: String)", return_sep=":")
        assert result == "(String)"

    def test_swift_arrow_return(self) -> None:
        result = normalize_signature_names_first(
            "(x: Int, y: Int) -> Int", return_sep="->"
        )
        assert result == "(Int,Int)Int"

    def test_rust_self_skip(self) -> None:
        result = normalize_signature_names_first(
            "(&self, x: i32) -> bool", return_sep="->", skip_self=True
        )
        assert result == "(i32)bool"

    def test_python_self_skip(self) -> None:
        result = normalize_signature_names_first(
            "(self, name: str, age: int) -> bool", return_sep="->", skip_self=True
        )
        assert result == "(str,int)bool"

    def test_python_no_annotations(self) -> None:
        result = normalize_signature_names_first(
            "(name, age)", return_sep="->"
        )
        assert result == "(name,age)"

    def test_typescript_generics(self) -> None:
        result = normalize_signature_names_first(
            "(items: Array<T>, mapper: (item: T) => U): Array<U>",
            type_params=["T", "U"],
            return_sep=":",
        )
        assert result == "(Array<$0>,(item: $0) => $1)Array<$1>"

    def test_none_input(self) -> None:
        assert normalize_signature_names_first(None) is None

    def test_empty_input(self) -> None:
        assert normalize_signature_names_first("") is None

    def test_scala_generics(self) -> None:
        result = normalize_signature_names_first(
            "(x: List[A], y: Map[A, B]): Option[B]",
            type_params=["A", "B"],
            return_sep=":",
        )
        assert result == "(List[$0],Map[$0, $1])Option[$1]"

    def test_malformed_no_paren(self) -> None:
        """Malformed signature without parens returns None."""
        assert normalize_signature_names_first("no parens here") is None

    def test_arrow_fallback_with_colon_sep(self) -> None:
        """When return_sep is ':', but rest starts with '->', use arrow fallback."""
        result = normalize_signature_names_first(
            "(x: Int) -> Bool", return_sep=":"
        )
        assert result == "(Int)Bool"

    def test_rest_without_separator(self) -> None:
        """Rest text that doesn't start with any separator is used as return."""
        result = normalize_signature_names_first(
            "(x: Int) Bool", return_sep=":"
        )
        assert result == "(Int)Bool"

    def test_empty_param_segment_skipped(self) -> None:
        """Empty param segments from consecutive commas are skipped."""
        result = normalize_signature_names_first(
            "(x: Int,,y: Bool): Bool", return_sep=":"
        )
        assert result == "(Int,Bool)Bool"


class TestNormalizeSignaturePhp:
    """Tests for normalize_signature_php."""

    def test_basic_typed(self) -> None:
        result = normalize_signature_php("(int $x, int $y): int")
        assert result == "(int,int)int"

    def test_void_return(self) -> None:
        result = normalize_signature_php("(string $msg): void")
        assert result == "(string)"

    def test_untyped_params(self) -> None:
        result = normalize_signature_php("($x, $y)")
        assert result == "($x,$y)"

    def test_none_input(self) -> None:
        assert normalize_signature_php(None) is None

    def test_nullable_type(self) -> None:
        result = normalize_signature_php("(?string $name): ?int")
        assert result == "(?string)?int"

    def test_malformed_no_paren(self) -> None:
        """Malformed signature without parens returns None."""
        assert normalize_signature_php("no parens") is None

    def test_empty_param_segment_skipped(self) -> None:
        """Empty param segments from consecutive commas are skipped."""
        result = normalize_signature_php("(int $x,,string $y): string")
        assert result == "(int,string)string"


class TestNormalizeSignatureGo:
    """Tests for normalize_signature_go."""

    def test_basic(self) -> None:
        result = normalize_signature_go("(name string, age int) error")
        assert result == "(string,int)error"

    def test_pointer_stripped(self) -> None:
        result = normalize_signature_go("(r *http.Request) error")
        assert result == "(Request)error"

    def test_tuple_return(self) -> None:
        result = normalize_signature_go("(x int) (int, error)")
        assert result == "(int)(int,error)"

    def test_no_return(self) -> None:
        result = normalize_signature_go("(msg string)")
        assert result == "(string)"

    def test_none_input(self) -> None:
        assert normalize_signature_go(None) is None

    def test_fqn_package_prefix(self) -> None:
        result = normalize_signature_go("(ctx context.Context) http.Response")
        assert result == "(Context)Response"

    def test_malformed_no_paren(self) -> None:
        """Malformed signature without parens returns None."""
        assert normalize_signature_go("no parens here") is None

    def test_empty_param_segment_skipped(self) -> None:
        """Empty param segments from consecutive commas are skipped."""
        result = normalize_signature_go("(x int,,y string) error")
        assert result == "(int,string)error"

    def test_single_token_param(self) -> None:
        """Single-token param (type without name) in Go."""
        result = normalize_signature_go("(error)")
        assert result == "(error)"

    def test_single_token_pointer_param(self) -> None:
        """Single-token pointer param has * stripped."""
        result = normalize_signature_go("(*Request)")
        assert result == "(Request)"

    def test_pointer_return(self) -> None:
        """Pointer return type has * stripped."""
        result = normalize_signature_go("(x int) *Response")
        assert result == "(int)Response"


class TestIsGrammarAvailable:
    """Tests for is_grammar_available function."""

    def test_returns_true_when_available(self) -> None:
        """Should return True when grammar is importable."""
        # tree_sitter_go is installed in test environment
        result = is_grammar_available("tree_sitter_go")

        assert result is True

    def test_returns_false_when_missing(self) -> None:
        """Should return False when grammar is not installed."""
        result = is_grammar_available("tree_sitter_nonexistent_language")

        assert result is False

    def test_returns_false_when_tree_sitter_unavailable(self) -> None:
        """Should return False when tree_sitter itself is not installed."""
        from unittest.mock import patch

        original_find_spec = __import__("importlib.util").util.find_spec

        def mock_find_spec(name: str) -> object | None:
            if name == "tree_sitter":
                return None
            return original_find_spec(name)

        with patch("importlib.util.find_spec", side_effect=mock_find_spec):
            result = is_grammar_available("tree_sitter_go")

        assert result is False


# ---------------------------------------------------------------------------
# emit_module_attribute_refs — cross-language helper for tree-sitter
# analyzers that produces module_attr_ref edges for attribute reads on
# imported/global modules (matches ``attributes:`` entries in
# io_primitives/*.yaml). (WI-gapam)
# ---------------------------------------------------------------------------


def _parse_javascript(source: str):
    """Parse JavaScript source with tree-sitter-javascript and return the root node."""
    import tree_sitter
    import tree_sitter_javascript
    lang = tree_sitter.Language(tree_sitter_javascript.language())
    parser = tree_sitter.Parser(lang)
    tree = parser.parse(source.encode("utf-8"))
    return tree.root_node


def _fake_caller(symbol_id: str = "javascript:app.js:1-5:handler:function") -> Symbol:
    """Construct a minimal Symbol to serve as the caller for edge emission."""
    return Symbol(
        id=symbol_id,
        name="handler",
        kind="function",
        language="javascript",
        path="app.js",
        span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
    )


class TestEmitModuleAttributeRefs:
    """Tests for the cross-language ``emit_module_attribute_refs`` helper (WI-gapam)."""

    def test_basic_member_expression_emits_edge(self) -> None:
        """``process.env`` in JavaScript emits a module_attr_ref edge with
        the expected (src, dst, type) triple. ``process`` is a global in
        Node.js so the ``imports`` map treats it as already-qualified.
        """
        root = _parse_javascript("const p = process.env;\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"const p = process.env;\n",
            {"process": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),

            pass_id="test-pass",
            run_id="test-run",
        )
        assert len(edges) == 1
        assert edges[0].edge_type == "module_attr_ref"
        assert edges[0].src == caller.id
        assert edges[0].dst == "javascript:process:0-0:process.env:attribute"
        assert edges[0].confidence == 0.85

    def test_skips_callee_of_call(self) -> None:
        """``process.exit(0)`` already produces a ``calls`` edge via the
        calls pipeline; the helper must NOT emit a redundant
        ``module_attr_ref`` for the callee ``process.exit``.
        """
        root = _parse_javascript("process.exit(0);\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"process.exit(0);\n",
            {"process": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),

            pass_id="test-pass",
            run_id="test-run",
        )
        assert edges == []

    def test_skips_unknown_base(self) -> None:
        """Attribute reads whose base is not in the imports map are
        skipped — the helper is conservative and only emits edges for
        recognised module names.
        """
        root = _parse_javascript("const x = foo.bar;\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"const x = foo.bar;\n",
            {"process": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),

            pass_id="test-pass",
            run_id="test-run",
        )
        assert edges == []

    def test_nested_attribute_read_inner_still_emitted(self) -> None:
        """For ``process.env.PATH``, the inner ``process.env`` is itself a
        ``member_expression`` (the object of the outer access) — the
        helper emits edges for BOTH the inner and outer matches.  The
        outer ``.PATH`` has a ``member_expression`` as base rather than
        a plain identifier, so only the inner match resolves against
        the imports map.  The test documents the current-behaviour
        contract: one edge emitted, for ``process.env``.  (Downstream
        would-be ``module_attr_ref`` edges for the outer attribute
        require the caller to expand imports to cover intermediate
        chains, which is explicitly out of scope for the generic helper.)
        """
        root = _parse_javascript("const p = process.env.PATH;\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"const p = process.env.PATH;\n",
            {"process": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),

            pass_id="test-pass",
            run_id="test-run",
        )
        # Exactly one edge: process.env (the outer .PATH's base is a
        # member_expression, not an identifier, so it does not match).
        dsts = [e.dst for e in edges]
        assert "javascript:process:0-0:process.env:attribute" in dsts
        assert len(edges) == 1

    def test_multiple_distinct_modules_all_emitted(self) -> None:
        """One pass emits edges for each imported-base match in the tree."""
        source = "const a = process.env;\nconst b = window.location;\n"
        root = _parse_javascript(source)
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            source.encode("utf-8"),
            {"process": "process", "window": "window"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),

            pass_id="test-pass",
            run_id="test-run",
        )
        dsts = {e.dst for e in edges}
        assert "javascript:process:0-0:process.env:attribute" in dsts
        assert "javascript:window:0-0:window.location:attribute" in dsts

    def test_alias_maps_to_real_module_name(self) -> None:
        """The imports map can rename a local alias to the real module
        name, as Python does for ``import os as o`` →
        imports={"o": "os"} → edge dst uses ``os.environ`` not
        ``o.environ`` (WI-guhok).
        """
        root = _parse_javascript("const x = p.env;\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"const x = p.env;\n",
            {"p": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),

            pass_id="test-pass",
            run_id="test-run",
        )
        assert len(edges) == 1
        assert edges[0].dst == "javascript:process:0-0:process.env:attribute"

    def test_empty_imports_map_emits_nothing(self) -> None:
        """Degenerate case: no known modules → no edges, even if the
        source contains plenty of member expressions.
        """
        root = _parse_javascript("const p = process.env;\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"const p = process.env;\n",
            {},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),

            pass_id="test-pass",
            run_id="test-run",
        )
        assert edges == []

    def test_unknown_node_kind_emits_nothing(self) -> None:
        """When ``node_kinds`` does not include any type present in the
        tree, the helper is a no-op.  Covers the guard-against-wrong-config
        path for languages whose attribute-access node has an unfamiliar
        name.
        """
        root = _parse_javascript("const p = process.env;\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"const p = process.env;\n",
            {"process": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("never_matches_this",),
            object_field_names=("object",),
            property_field_names=("property",),

            pass_id="test-pass",
            run_id="test-run",
        )
        assert edges == []

    def test_field_name_fallback_order(self) -> None:
        """``object_field_names`` / ``property_field_names`` are tried in
        order; if the first is absent, the helper falls back to the
        second.  Simulated here by passing a bogus first name and the
        real name second — the edge still emits.
        """
        root = _parse_javascript("const p = process.env;\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"const p = process.env;\n",
            {"process": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("does_not_exist", "object"),
            property_field_names=("also_does_not_exist", "property"),

            pass_id="test-pass",
            run_id="test-run",
        )
        assert len(edges) == 1

    def test_missing_field_names_skip_node(self) -> None:
        """If NONE of the configured field names resolves for a matching
        node, the helper quietly skips it — it does not raise.
        """
        root = _parse_javascript("const p = process.env;\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"const p = process.env;\n",
            {"process": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("does_not_exist",),
            property_field_names=("also_does_not_exist",),

            pass_id="test-pass",
            run_id="test-run",
        )
        assert edges == []

    def test_call_kind_without_function_field_skipped(self) -> None:
        """A ``call_node_kinds`` entry whose node has neither of the
        configured ``call_function_field_names`` is ignored by the
        callee-detection pre-pass (covered via a custom config that
        names a real node type but a field name it doesn't carry).
        Functionally: process.exit(0) is NOT treated as a callee and
        the attribute access is emitted as a module_attr_ref.  This
        exercises the defensive ``if callee is None: continue`` branch.
        """
        root = _parse_javascript("process.exit(0);\n")
        caller = _fake_caller()
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            b"process.exit(0);\n",
            {"process": "process"},
            caller,
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),
            # Neither "nonexistent_field" nor "also_nonexistent" exists
            # on a call_expression, so the callee resolution returns None
            # and the call is ignored.
            call_node_kinds=("call_expression",),
            call_function_field_names=(
                "nonexistent_field", "also_nonexistent",
            ),

            pass_id="test-pass",
            run_id="test-run",
        )
        # Fallback: without callee-detection, process.exit is treated
        # as a plain attribute read and emitted.
        assert len(edges) == 1
        assert edges[0].dst == "javascript:process:0-0:process.exit:attribute"


def _parse_rust(source: str):
    """Parse Rust source with tree-sitter-rust and return the root node."""
    import tree_sitter
    import tree_sitter_rust
    lang = tree_sitter.Language(tree_sitter_rust.language())
    parser = tree_sitter.Parser(lang)
    tree = parser.parse(source.encode("utf-8"))
    return tree.root_node


class TestEmitModuleAttributeRefsScopedPath:
    """Tests for ``scoped_path=True`` mode — the left-recursive
    walk over ``scoped_identifier`` / ``qualified_identifier`` nodes used
    by languages whose scoped access is not a binary object+property
    pair.  Exercised with tree-sitter-rust's ``scoped_identifier``
    (WI-vipur)."""

    def test_basic_scoped_path_emits_edge_in_the_language_separator(self) -> None:
        """``std::env::consts::OS`` emits edges for each scoped_identifier
        level.  The middle level is the interesting one: base walks
        left to ``std`` (in imports), so an edge whose dst names
        ``std::env::consts`` fires.

        The dst keeps the language's own ``::`` separator rather than a dotted
        spelling. The id's path slot is colon-tolerant (ADR-0036 D1a;
        ``symbol_path_slot`` uses a colon-bearing rust id as its worked
        example), and normalising to dots splits one module into two nodes
        (INV-rilit)."""
        source = "pub fn f() -> &'static str { std::env::consts::OS }\n"
        root = _parse_rust(source)
        caller = _fake_caller("rust:lib.rs:0-0:file:file")
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            source.encode("utf-8"),
            {"std": "std"},
            caller,
            "rust",
            edges,
            node_kinds=("scoped_identifier",),
            object_field_names=("path",),
            property_field_names=("name",),
            call_node_kinds=("call_expression",),
            call_function_field_names=("function",),
            scoped_path=True,

            pass_id="test-pass",
            run_id="test-run",
        )
        dsts = [e.dst for e in edges]
        assert any(
            d == "rust:std::env::consts:0-0:OS:attribute"
            for d in dsts
        ), dsts

    def test_scoped_call_callee_is_skipped(self) -> None:
        """``std::env::var("HOME")`` — the outer scoped_identifier is
        the callee of a call_expression, so the helper skips it to
        avoid double-count with the ``calls`` pipeline."""
        source = "pub fn f() { std::env::var(\"HOME\"); }\n"
        root = _parse_rust(source)
        caller = _fake_caller("rust:lib.rs:0-0:file:file")
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            source.encode("utf-8"),
            {"std": "std"},
            caller,
            "rust",
            edges,
            node_kinds=("scoped_identifier",),
            object_field_names=("path",),
            property_field_names=("name",),
            call_node_kinds=("call_expression",),
            call_function_field_names=("function",),
            scoped_path=True,

            pass_id="test-pass",
            run_id="test-run",
        )
        dsts = [e.dst for e in edges]
        assert not any("std::env::var" in d for d in dsts), dsts

    def test_unknown_leftmost_skipped(self) -> None:
        """A scoped path whose leftmost identifier is not in the
        imports map emits no edges."""
        source = "pub fn f() -> i32 { mymod::inner::VALUE }\n"
        root = _parse_rust(source)
        caller = _fake_caller("rust:lib.rs:0-0:file:file")
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            source.encode("utf-8"),
            {"std": "std"},
            caller,
            "rust",
            edges,
            node_kinds=("scoped_identifier",),
            object_field_names=("path",),
            property_field_names=("name",),
            scoped_path=True,

            pass_id="test-pass",
            run_id="test-run",
        )
        assert edges == []

    def test_aliased_leftmost_rewrites_to_real_module(self) -> None:
        """Imports map ``env -> std::env`` — the helper rewrites the
        leftmost segment so ``env::consts::OS`` emits edges carrying
        ``std::env::consts`` in the dst (for catalog matching)."""
        source = "pub fn f() -> &'static str { env::consts::OS }\n"
        root = _parse_rust(source)
        caller = _fake_caller("rust:lib.rs:0-0:file:file")
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            source.encode("utf-8"),
            {"env": "std::env"},
            caller,
            "rust",
            edges,
            node_kinds=("scoped_identifier",),
            object_field_names=("path",),
            property_field_names=("name",),
            scoped_path=True,

            pass_id="test-pass",
            run_id="test-run",
        )
        dsts = [e.dst for e in edges]
        assert any("std::env::consts" in d for d in dsts), dsts

    def test_missing_path_field_skips_node(self) -> None:
        """If ``object_field_names`` resolves to no child (the path
        field is absent from this node shape), the helper quietly
        skips the node — no raise, no emit."""
        source = "pub fn f() -> &'static str { std::env::consts::OS }\n"
        root = _parse_rust(source)
        caller = _fake_caller("rust:lib.rs:0-0:file:file")
        edges: list[Edge] = []
        emit_module_attribute_refs(
            root,
            source.encode("utf-8"),
            {"std": "std"},
            caller,
            "rust",
            edges,
            node_kinds=("scoped_identifier",),
            object_field_names=("does_not_exist_anywhere",),
            property_field_names=("name",),
            scoped_path=True,

            pass_id="test-pass",
            run_id="test-run",
        )
        assert edges == []


class TestAnalysisResult:
    """Tests for AnalysisResult dataclass."""

    def test_default_values(self) -> None:
        """Should have sensible defaults."""
        result = AnalysisResult()

        assert result.symbols == []
        assert result.edges == []
        assert result.run is None
        assert result.skipped is False
        assert result.skip_reason == ""


class TestFileAnalysis:
    """Tests for FileAnalysis dataclass."""

    def test_default_values(self) -> None:
        """Should have sensible defaults."""
        analysis = FileAnalysis()

        assert analysis.symbols == []
        assert analysis.symbol_by_name == {}


def _make_comment_node(
    text: str,
    node_type: str = "comment",
    start_line: int = 0,
    end_line: int | None = None,
    start_byte: int = 0,
    prev_named_sibling: object = None,
) -> MagicMock:
    """Create a mock tree-sitter comment node."""
    if end_line is None:
        end_line = start_line
    end_byte = start_byte + len(text.encode("utf-8"))
    node = MagicMock()
    node.type = node_type
    node.start_point = (start_line, 0)
    node.end_point = (end_line, 0)
    node.start_byte = start_byte
    node.end_byte = end_byte
    node.prev_named_sibling = prev_named_sibling
    return node


class TestExtractDocComment:
    """Tests for extract_doc_comment helper."""

    def test_no_comment(self) -> None:
        """Returns None when no comment precedes the node."""
        decl = MagicMock()
        decl.prev_named_sibling = None
        assert extract_doc_comment(decl, b"") is None

    def test_non_comment_sibling(self) -> None:
        """Returns None when preceding sibling is not a comment."""
        sibling = MagicMock()
        sibling.type = "function_declaration"
        decl = MagicMock()
        decl.prev_named_sibling = sibling
        assert extract_doc_comment(decl, b"") is None

    def test_block_comment_javadoc(self) -> None:
        """Extracts from /** Javadoc */ style block comment."""
        comment_text = b"/** Handles user authentication. */"
        cnode = _make_comment_node(
            comment_text.decode(),
            node_type="block_comment",
            start_byte=0,
        )
        cnode.prev_named_sibling = None
        decl = MagicMock()
        decl.prev_named_sibling = cnode
        result = extract_doc_comment(decl, comment_text)
        assert result == "Handles user authentication."

    def test_line_comment_rust_triple_slash(self) -> None:
        """Extracts from /// rustdoc style line comments."""
        source = b"/// Computes the hash value."
        cnode = _make_comment_node(
            source.decode(),
            node_type="line_comment",
            start_byte=0,
        )
        cnode.prev_named_sibling = None
        decl = MagicMock()
        decl.prev_named_sibling = cnode
        result = extract_doc_comment(decl, source)
        assert result == "Computes the hash value."

    def test_go_double_slash(self) -> None:
        """Extracts from // Go doc comments."""
        source = b"// NewServer creates a new server."
        cnode = _make_comment_node(
            source.decode(),
            node_type="comment",
            start_byte=0,
        )
        cnode.prev_named_sibling = None
        decl = MagicMock()
        decl.prev_named_sibling = cnode
        result = extract_doc_comment(decl, source)
        assert result == "NewServer creates a new server."

    def test_ruby_hash_comment(self) -> None:
        """Extracts from # Ruby doc comments."""
        source = b"# Validates the input data."
        cnode = _make_comment_node(
            source.decode(),
            node_type="comment",
            start_byte=0,
        )
        cnode.prev_named_sibling = None
        decl = MagicMock()
        decl.prev_named_sibling = cnode
        result = extract_doc_comment(decl, source)
        assert result == "Validates the input data."

    def test_skips_tag_lines(self) -> None:
        """Skips @param, @returns etc and returns first content line."""
        source = b"/** @param x the value\n * Process data.\n */"
        cnode = _make_comment_node(
            source.decode(),
            node_type="block_comment",
            start_byte=0,
        )
        cnode.prev_named_sibling = None
        decl = MagicMock()
        decl.prev_named_sibling = cnode
        result = extract_doc_comment(decl, source)
        assert result == "Process data."

    def test_truncates_long_lines(self) -> None:
        """Truncates lines longer than max_len."""
        long_text = "A" * 100
        source = f"// {long_text}".encode()
        cnode = _make_comment_node(
            source.decode(),
            node_type="comment",
            start_byte=0,
        )
        cnode.prev_named_sibling = None
        decl = MagicMock()
        decl.prev_named_sibling = cnode
        result = extract_doc_comment(decl, source, max_len=80)
        assert result is not None
        assert len(result) == 80
        assert result.endswith("\u2026")

    def test_blank_line_gap_stops_collection(self) -> None:
        """Stops collecting when there is a blank line gap between comments."""
        # First comment on line 0, second on line 3 (gap > 1)
        source = b"// Unrelated comment.\n\n\n// Actual doc."
        # The "actual doc" node is closer to the declaration
        actual = _make_comment_node(
            "// Actual doc.",
            start_line=3,
            start_byte=len(b"// Unrelated comment.\n\n\n"),
        )
        actual.end_byte = len(source)
        unrelated = _make_comment_node(
            "// Unrelated comment.",
            start_line=0,
            start_byte=0,
        )
        unrelated.end_byte = len(b"// Unrelated comment.")
        # Link: decl -> actual -> unrelated
        actual.prev_named_sibling = unrelated
        unrelated.prev_named_sibling = None
        decl = MagicMock()
        decl.prev_named_sibling = actual
        result = extract_doc_comment(decl, source)
        # Should get "Actual doc." not "Unrelated comment."
        assert result == "Actual doc."

    def test_comment_all_tags(self) -> None:
        """Returns None when comment contains only tag lines."""
        source = b"/** @param x val\n * @returns nothing\n */"
        cnode = _make_comment_node(
            source.decode(),
            node_type="block_comment",
            start_byte=0,
        )
        cnode.prev_named_sibling = None
        decl = MagicMock()
        decl.prev_named_sibling = cnode
        result = extract_doc_comment(decl, source)
        assert result is None

    def test_no_prev_named_sibling_attr(self) -> None:
        """Handles nodes without prev_named_sibling attribute (MockNode)."""
        decl = MagicMock(spec=[])  # No attributes
        result = extract_doc_comment(decl, b"")
        assert result is None


class TestPopulateDocstringsFromTree:
    """Tests for populate_docstrings_from_tree position-based docstring lookup."""

    @staticmethod
    def _make_sym(
        start_line: int,
        start_col: int,
        docstring: str | None = None,
        span: Span | None = ...,  # type: ignore[assignment]
    ) -> Symbol:
        """Create a minimal Symbol for testing."""
        if span is ...:
            span = Span(start_line=start_line, start_col=start_col,
                        end_line=start_line, end_col=start_col + 10)
        return Symbol(
            id=f"test:file:{start_line}-{start_line}:func:function",
            name="func",
            kind="function",
            language="test",
            path="file.py",
            span=span,
            origin="test-pass",
            origin_run_id="run-1",
            docstring=docstring,
        )

    @staticmethod
    def _tree(source: bytes) -> Any:
        import tree_sitter_language_pack as tlp

        return tlp.get_parser("javascript").parse(source).root_node

    def test_basic_extraction(self) -> None:
        """Populates docstring when a comment precedes the declaration node."""
        source = b"// Computes the hash.\nfunction func() {}"
        sym = self._make_sym(start_line=2, start_col=0)
        populate_docstrings_from_tree(self._tree(source), source, [sym])
        assert sym.docstring == "Computes the hash."

    def test_a_leaf_finds_the_comment_before_its_declaration(self) -> None:
        """A span landing on a leaf walks up the line to the declaration the
        comment precedes, and no further than the line."""
        source = b"// Doc.\nconst f = () => 1;\n// Other.\nx;\n"
        on_leaf = self._make_sym(start_line=2, start_col=10)
        populate_docstrings_from_tree(self._tree(source), source, [on_leaf])
        assert on_leaf.docstring == "Doc."

    def test_skips_a_symbol_expanded_from_a_macro(self) -> None:
        """A macro's member spans the call: the comment before it is not its."""
        root = MagicMock()
        sym = self._make_sym(start_line=2, start_col=0)
        sym.meta = {"expanded_from_macro": "NS_IMPL_ISUPPORTS"}
        populate_docstrings_from_tree(root, b"// Not its.\nNS_IMPL_ISUPPORTS(A)", [sym])
        assert sym.docstring is None
        root.named_descendant_for_point_range.assert_not_called()

    def test_skips_existing_docstring(self) -> None:
        """Does not overwrite a symbol that already has a docstring."""
        root = MagicMock()
        sym = self._make_sym(start_line=2, start_col=0, docstring="Existing.")
        populate_docstrings_from_tree(root, b"", [sym])
        assert sym.docstring == "Existing."
        root.named_descendant_for_point_range.assert_not_called()

    def test_skips_none_span(self) -> None:
        """Gracefully skips symbols with span=None."""
        root = MagicMock()
        sym = self._make_sym(start_line=1, start_col=0, span=None)
        populate_docstrings_from_tree(root, b"", [sym])
        assert sym.docstring is None
        root.named_descendant_for_point_range.assert_not_called()

    def test_no_comment_returns_none(self) -> None:
        """Symbol without preceding comment gets no docstring."""
        source = b"function func() {}"
        sym = self._make_sym(start_line=1, start_col=0)
        populate_docstrings_from_tree(self._tree(source), source, [sym])
        assert sym.docstring is None

    def test_multiple_symbols(self) -> None:
        """Multiple symbols: only those with doc comments get docstrings."""
        source = b"// Documented.\nfunction a() {}\nfunction b() {}"
        sym_a = self._make_sym(start_line=2, start_col=0)
        sym_b = self._make_sym(start_line=3, start_col=0)
        sym_b.id = "test:file:3-3:b:function"
        populate_docstrings_from_tree(self._tree(source), source, [sym_a, sym_b])
        assert sym_a.docstring == "Documented."
        assert sym_b.docstring is None

    def test_node_not_found(self) -> None:
        """When named_descendant_for_point_range returns None, skips gracefully."""
        root = MagicMock()
        root.named_descendant_for_point_range.return_value = None

        sym = self._make_sym(start_line=1, start_col=0)
        populate_docstrings_from_tree(root, b"some code", [sym])
        assert sym.docstring is None


class TestMakeUnresolvedEdge:
    """Tests for make_unresolved_edge — base + INV-nilud hint kwargs."""

    # The hint kwargs below (enclosing_class, receiver_type_hint,
    # inherited_field_receiver) let analyzers attach Edge.meta entries that
    # the inherited_calls linker walks ancestor chains against
    # (INV-nilud, WI-gifar).

    def test_creates_correct_edge(self) -> None:
        """Creates an Edge with correct format and confidence."""
        from hypergumbo_core.analyze.base import make_unresolved_edge

        edge = make_unresolved_edge(
            "c", "c:main.c:1-5:main:function", "fopen",
            3, "c-pass", "run-123",
        )
        assert edge.dst == "c:external:0-0:fopen:unresolved"
        assert edge.edge_type == "calls"
        assert edge.confidence == 0.50
        assert edge.evidence_type == "ast_call_direct"
        assert edge.is_resolved is False
        assert edge.origin == ["c-pass"]
        assert edge.origin_run_id == "run-123"
        assert edge.line == 3

    def test_custom_module_hint(self) -> None:
        """Uses module_hint instead of 'external' when provided."""
        from hypergumbo_core.analyze.base import make_unresolved_edge

        edge = make_unresolved_edge(
            "java", "java:IO.java:1-5:readFile:method", "read",
            10, "java-pass", "run-456",
            module_hint="java.io.InputStream",
        )
        assert edge.dst == "java:java.io.InputStream:0-0:read:unresolved"

    def _call(self, **overrides) -> object:
        kwargs = {
            "lang": "java",
            "src_id": "java:/app/Foo.java:1-5:Foo.bar:method",
            "callee_name": "baz",
            "line": 12,
            "pass_id": "java:1.0",
            "run_id": "run-xyz",
        }
        kwargs.update(overrides)
        return make_unresolved_edge(**kwargs)

    def test_default_edge_shape_is_unchanged(self) -> None:
        edge = self._call()
        assert edge.edge_type == "calls"
        assert edge.evidence_type == "ast_call_direct"
        assert edge.confidence == 0.50
        assert edge.is_resolved is False
        assert edge.dst == "java:external:0-0:baz:unresolved"
        assert edge.line == 12

    def test_no_hints_yields_only_the_unconditional_callee_name(self) -> None:
        """Omitting the hint kwargs adds no HINT keys. Meta is never None here:
        ADR-0036 Ruling 1 makes the id's name slot LOSSY, so the full-fidelity
        callee name needs a home that is not the id, and ``callee_name`` is
        stamped unconditionally (INV-divuf)."""
        edge = self._call()
        assert edge.meta == {"callee_name": "baz"}

    def test_enclosing_class_hint_lands_in_meta(self) -> None:
        edge = self._call(enclosing_class="Foo")
        assert edge.meta == {"callee_name": "baz", "enclosing_class": "Foo"}

    def test_receiver_type_hint_lands_in_meta(self) -> None:
        edge = self._call(receiver_type_hint="Bar")
        assert edge.meta == {"callee_name": "baz", "receiver_type_hint": "Bar"}

    def test_inherited_field_receiver_lands_in_meta(self) -> None:
        edge = self._call(inherited_field_receiver="self.helper")
        assert edge.meta == {
            "callee_name": "baz", "inherited_field_receiver": "self.helper",
        }

    def test_call_construct_lands_in_meta(self) -> None:
        """``call_construct`` reaches meta, where BOTH taint gates read it.

        ``io_boundary.gate_named_entry`` and ``_register_sanitizer_callers``
        each refuse an untyped method call, and each reads this exact key. A
        producer that names a real receiver type in ``module_hint`` also
        shortens its callee name, which is enough on its own to bind a
        catalogued sanitizer by short name — so the flag is what keeps that
        improvement from registering a phantom barrier (INV-linub).
        """
        edge = self._call(call_construct="method")
        assert edge.meta == {"callee_name": "baz", "call_construct": "method"}

    def test_call_construct_omitted_stays_out_of_meta(self) -> None:
        """A receiverless call must not claim to be a method call.

        Asserted on the KEY rather than on the whole meta dict: ``callee_name``
        rides every such edge (INV-divuf), and a whole-dict assertion would let
        a future unconditional key silently re-open the question this test
        exists to close."""
        assert "call_construct" not in (self._call().meta or {})

    def test_all_four_hints_combined(self) -> None:
        edge = self._call(
            enclosing_class="Foo",
            receiver_type_hint="Bar",
            inherited_field_receiver="self.helper",
            call_construct="method",
        )
        assert edge.meta == {
            "callee_name": "baz",
            "enclosing_class": "Foo",
            "receiver_type_hint": "Bar",
            "inherited_field_receiver": "self.helper",
            "call_construct": "method",
        }

    def test_module_hint_kwarg_still_works(self) -> None:
        """module_hint must remain reachable alongside the hint kwargs."""
        edge = self._call(module_hint="java.util", enclosing_class="Foo")
        assert edge.dst == "java:java.util:0-0:baz:unresolved"
        assert edge.meta == {"callee_name": "baz", "enclosing_class": "Foo"}

    def test_derives_dst_ref_when_omitted(self) -> None:
        """ADR-0037 ruling 2: dst_ref is derived unconditionally from the
        (lang, module_hint, callee_name) the helper already holds, so every
        unresolved edge carries a structured ref (WI-zuhon)."""
        edge = self._call(module_hint="java.util", callee_name="parseInt")
        assert edge.dst_ref == ExternalRef(
            lang="java", module_path="java.util", name="parseInt",
        )

    def test_explicit_dst_ref_is_preserved(self) -> None:
        """A caller passing a richer ExternalRef still wins over the derivation."""
        ref = ExternalRef(lang="java", module_path="java.util.stream", name="Stream.of")
        edge = self._call(dst_ref=ref)
        assert edge.dst_ref is ref


def _make_caller_symbol(
    sym_id: str = "python:src/main.py:10-20:foo:function",
    language: str = "python",
    path: str = "src/main.py",
) -> Symbol:
    return Symbol(
        id=sym_id,
        name="foo",
        kind="function",
        language=language,
        path=path,
        span=Span(start_line=10, start_col=0, end_line=20, end_col=0),
    )


class TestSynthesizeFileSymbolsForDanglingEdges:
    """Tests for synthesize_file_symbols_for_dangling_edges (WI-ramuv)."""

    def test_synthesizes_for_dangling_src(self) -> None:
        """A make_file_id-shape src with no matching Symbol gets one synthesized."""
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=make_file_id("python", "src/main.py"),
            dst=caller.id,
            edge_type="imports",
            line=1,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges([caller], [edge])

        assert len(new_syms) == 1
        sym = new_syms[0]
        assert sym.id == "python:src/main.py:1-1:file:file"
        assert sym.kind == "file"
        assert sym.name == "src/main.py"
        assert sym.language == "python"
        assert sym.path == "src/main.py"
        assert sym.span.start_line == 1
        assert sym.span.end_line == 1
        assert sym.origin == ["orchestrator_file_symbol_synthesis"]

    def test_stamps_provided_origin_run_id(self) -> None:
        """A provided ``origin_run_id`` is stamped onto each synthesized file
        Symbol so the node->AnalysisRun JOIN (``origin_run_id`` ->
        ``execution_id``) resolves. ``origin`` stays the synthesis-mechanism
        pass-id (synthetic:F1)."""
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=make_file_id("python", "src/main.py"),
            dst=caller.id,
            edge_type="imports",
            line=1,
            origin="test", origin_run_id="test",
        )
        new_syms = synthesize_file_symbols_for_dangling_edges(
            [caller], [edge], origin_run_id="uuid:file-synth-run",
        )
        assert len(new_syms) == 1
        assert new_syms[0].origin == ["orchestrator_file_symbol_synthesis"]
        assert new_syms[0].origin_run_id == "uuid:file-synth-run"

    def test_origin_run_id_defaults_empty(self) -> None:
        """The ``origin_run_id`` kwarg defaults to '' so callers that do not
        pass it still work; the orchestrator supplies the real execution_id."""
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=make_file_id("python", "src/main.py"), dst=caller.id,
            edge_type="imports", line=1, origin="test", origin_run_id="test",
        )
        new_syms = synthesize_file_symbols_for_dangling_edges([caller], [edge])
        assert new_syms[0].origin_run_id == ""
        # origin is always the synthesis mechanism (catches a regression that
        # drops the origin stamp).
        assert new_syms[0].origin == ["orchestrator_file_symbol_synthesis"]

    def test_synthesizes_for_dangling_dst(self) -> None:
        """make_file_id-shape on the dst side is also covered."""
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=caller.id,
            dst=make_file_id("typescript", "lib/utils.ts"),
            edge_type="imports",
            line=5,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges([caller], [edge])

        assert len(new_syms) == 1
        assert new_syms[0].language == "typescript"
        assert new_syms[0].path == "lib/utils.ts"

    def test_skips_when_symbol_already_exists(self) -> None:
        """If an analyzer already emits a matching file Symbol, do not duplicate it."""
        existing = Symbol(
            id=make_file_id("html", "index.html"),
            name="index.html",
            kind="file",
            language="html",
            path="index.html",
            span=Span(start_line=1, start_col=0, end_line=1, end_col=0),
        )
        edge = Edge.create(
            src=existing.id,
            dst="html:index.html:5-10:button:tag",
            edge_type="contains",
            line=5,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges([existing], [edge])

        assert new_syms == []

    def test_dedupes_repeated_dangling_endpoints(self) -> None:
        """Multiple edges referencing the same dangling file id produce one Symbol."""
        caller_a = _make_caller_symbol("python:a.py:1-3:a:function", path="a.py")
        caller_b = _make_caller_symbol("python:b.py:1-3:b:function", path="b.py")
        file_id = make_file_id("python", "common.py")
        edges = [
            Edge.create(src=file_id, dst=caller_a.id, edge_type="imports", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=file_id, dst=caller_b.id, edge_type="imports", line=1, origin="test", origin_run_id="test"),
        ]

        new_syms = synthesize_file_symbols_for_dangling_edges(
            [caller_a, caller_b], edges
        )

        assert len(new_syms) == 1
        assert new_syms[0].id == file_id

    def test_ignores_non_file_id_endpoints(self) -> None:
        """Endpoints that are not make_file_id-shape are left alone."""
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=caller.id,
            # An unresolved-external dst, not a file-id shape.
            dst="python:requests:0-0:get:unresolved",
            edge_type="calls",
            line=12,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges([caller], [edge])

        assert new_syms == []

    def test_preserves_colons_in_path(self) -> None:
        """Languages whose ``path`` slot contains colons (e.g. Dart ``dart:io``) parse correctly."""
        caller = _make_caller_symbol(
            "dart:lib/app.dart:1-3:main:function",
            language="dart",
            path="lib/app.dart",
        )
        # Dart's import-edge src for the dart:io stdlib module looks like
        # "dart:dart:io:1-1:file:file" — the path slot is "dart:io".
        file_id = "dart:dart:io:1-1:file:file"
        edge = Edge.create(
            src=file_id, dst=caller.id, edge_type="imports", line=1,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges([caller], [edge])

        assert len(new_syms) == 1
        assert new_syms[0].language == "dart"
        assert new_syms[0].path == "dart:io"
        assert new_syms[0].id == file_id

    def test_returns_empty_when_no_dangling(self) -> None:
        """No edges → no synthesis."""
        assert synthesize_file_symbols_for_dangling_edges([], []) == []


class TestSynthesizeFileSymbolsHonorIdentity:
    """INV-vaguj: file-Symbol identity (``name`` and ``span``) must be honest.

    The dangling endpoint id may carry an absolute path (from an analyzer
    that has not normalised yet), and the id alone says nothing about the
    file's extent. Given a ``repo_root``, the synthesiser corrects both:

    1. **name / path normalisation** — paths under ``repo_root`` strip to
       repo-relative form, so ``name`` is never an absolute filesystem path.
    2. **span end_line** — when the file is readable under ``repo_root``,
       ``end_line`` is the file's actual line count. Unreadable files
       keep ``end_line=1`` (schema-valid, unlike a ``-1`` sentinel).

    With ``repo_root=None`` the synthesiser keeps the 1-1 span and
    name=path shape that ``TestSynthesizeFileSymbolsForDanglingEdges`` pins.
    """

    def test_absolute_path_in_endpoint_normalises_to_relative(
        self, tmp_path: Path
    ) -> None:
        """An endpoint built with an absolute path lands as relative ``name``+``path``."""
        # Simulate an analyzer that emitted an absolute path in its file-id.
        target = tmp_path / "src" / "main.py"
        target.parent.mkdir(parents=True)
        target.write_text("print('hi')\n")
        abs_file_id = make_file_id("python", str(target))
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=abs_file_id, dst=caller.id, edge_type="imports", line=1,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges(
            [caller], [edge], repo_root=tmp_path,
        )

        assert len(new_syms) == 1
        sym = new_syms[0]
        assert sym.path == "src/main.py", (
            f"path should be repo-relative, got {sym.path!r}"
        )
        assert sym.name == "src/main.py", (
            f"name should mirror relative path, got {sym.name!r}"
        )
        assert not Path(sym.name).is_absolute(), (
            f"name {sym.name!r} must not be an absolute filesystem path"
        )

    def test_span_end_line_matches_file_line_count(
        self, tmp_path: Path
    ) -> None:
        """``span.end_line`` reflects the file's real extent, not a hardcoded 1."""
        target = tmp_path / "long.py"
        target.write_text("\n".join(f"line {i}" for i in range(1, 43)) + "\n")
        # 42 lines.
        file_id = make_file_id("python", str(target))
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=file_id, dst=caller.id, edge_type="imports", line=1,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges(
            [caller], [edge], repo_root=tmp_path,
        )

        sym = new_syms[0]
        assert sym.span.start_line == 1
        assert sym.span.end_line == 42, (
            f"end_line should be the file's line count (42), got {sym.span.end_line}"
        )

    def test_unreadable_file_keeps_default_end_line(
        self, tmp_path: Path
    ) -> None:
        """File missing under ``repo_root`` → ``end_line`` stays at 1 (schema-valid sentinel)."""
        # No file at this path — synthesiser still must produce something.
        file_id = make_file_id("python", "missing/ghost.py")
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=file_id, dst=caller.id, edge_type="imports", line=1,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges(
            [caller], [edge], repo_root=tmp_path,
        )

        sym = new_syms[0]
        assert sym.span.end_line == 1
        # Schema requires end_line >= 0; -1 would violate INV-piroh's gate.
        assert sym.span.end_line >= 0

    def test_repo_root_none_preserves_legacy_behaviour(self) -> None:
        """Call sites without ``repo_root`` get a 1-1 span with name=path.

        This serves tests and consumers that have no repo_root in scope; the
        orchestrator passes repo_root.
        """
        caller = _make_caller_symbol()
        edge = Edge.create(
            src=make_file_id("python", "src/main.py"),
            dst=caller.id,
            edge_type="imports",
            line=1,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges([caller], [edge])

        assert new_syms[0].name == "src/main.py"
        assert new_syms[0].path == "src/main.py"
        assert new_syms[0].span.end_line == 1

    def test_dart_colon_path_unchanged_under_repo_root(
        self, tmp_path: Path
    ) -> None:
        """Synthetic dart paths (``dart:io``) aren't filesystem paths; they pass through."""
        # `dart:io` is not under repo_root and is not a real path; the
        # synthesiser must not break it by trying to relativise.
        caller = _make_caller_symbol(
            "dart:lib/app.dart:1-3:main:function",
            language="dart",
            path="lib/app.dart",
        )
        file_id = "dart:dart:io:1-1:file:file"
        edge = Edge.create(
            src=file_id, dst=caller.id, edge_type="imports", line=1,

            origin="test", origin_run_id="test",
        )

        new_syms = synthesize_file_symbols_for_dangling_edges(
            [caller], [edge], repo_root=tmp_path,
        )

        assert new_syms[0].path == "dart:io"
        assert new_syms[0].name == "dart:io"
        assert new_syms[0].span.end_line == 1  # no file to count


class TestPopulateSyntheticClassBIdentity:
    """The ``populate_synthetic_class_b_identity`` post-pass backstops
    ``stable_id`` / ``display_label`` / ``fingerprint`` on Class-B
    synthetic protocol-synth Symbols (``language is None AND protocol_origin``
    set) that linkers leave null — identity-neutrally (per-field skip-if-set,
    so it never overrides an existing value). The stable_id key is
    ``(protocol_origin, kind, path, name, occurrence)``, with the line out
    of the hash (ADR-0035 §3). Never touches supply_chain_* (WI-lidig).
    (synthetic:F2, META-huvuh)"""

    def _class_b(self, **kw):
        from hypergumbo_core.ir import Symbol, Span

        defaults = {
            "id": "javascript:app.js:5-5:ipcrequestchan:function",
            "name": "ipc:request:chan",
            "kind": "function",
            "language": None,
            "path": "app.js",
            "span": Span(start_line=5, end_line=5, start_col=0, end_col=0),
            "protocol_origin": "ipc",
            "discovery_language": "javascript",
            "origin": ["ipc-linker"],
            "origin_run_id": "uuid:run",
        }
        defaults.update(kw)
        return Symbol(**defaults)

    def test_logical_class_b_gets_identity_and_provenance_display(self) -> None:
        import hashlib
        from hypergumbo_core.analyze.base import (
            populate_synthetic_class_b_identity, make_protocol_stable_id,
        )

        s = self._class_b()
        populate_synthetic_class_b_identity([s])
        # Injective key (protocol_origin, kind, path, name, occurrence).
        assert s.stable_id == make_protocol_stable_id(
            "ipc", "function", "app.js", "ipc:request:chan", "0",
        )
        assert s.display_label == "ipc:request:chan"
        assert s.fingerprint == (
            STAND_IN_FINGERPRINT_PREFIX + hashlib.sha256(s.id.encode()).hexdigest()[:16]
        )

    def test_same_key_siblings_are_occurrence_indexed_and_line_independent(self) -> None:
        from hypergumbo_core.ir import Span
        from hypergumbo_core.analyze.base import (
            populate_synthetic_class_b_identity, make_protocol_stable_id,
        )

        # Two ABI call sites to the same function in the same file share
        # (protocol_origin, kind, path, name) → the occurrence index separates
        # them, with NO line number in the hash (ADR-0035 §3). Occurrence order
        # follows span, so the line-10 site is occurrence 0 regardless of list
        # order.
        a = self._class_b(
            id="typescript:c.ts:10-10:transfer:call_site",
            name="transfer", kind="call_site", protocol_origin="solidity_abi",
            discovery_language="typescript", path="c.ts",
            span=Span(start_line=10, end_line=10, start_col=0, end_col=0),
        )
        b = self._class_b(
            id="typescript:c.ts:20-20:transfer:call_site",
            name="transfer", kind="call_site", protocol_origin="solidity_abi",
            discovery_language="typescript", path="c.ts",
            span=Span(start_line=20, end_line=20, start_col=0, end_col=0),
        )
        populate_synthetic_class_b_identity([b, a])  # list order reversed: order is span-driven
        assert a.stable_id != b.stable_id
        assert a.stable_id == make_protocol_stable_id(
            "solidity_abi", "call_site", "c.ts", "transfer", "0",
        )
        assert b.stable_id == make_protocol_stable_id(
            "solidity_abi", "call_site", "c.ts", "transfer", "1",
        )

    def test_distinct_nodes_never_share_stable_id(self) -> None:
        """ADR-0035 §1 zero-by-design-collisions regression guard: distinct
        Class-B nodes must get distinct stable_ids. A (protocol_origin, name)
        key alone would collide (a) an @objc definition with a #selector
        reference to the same name [kind separates them] and (b) a CRDT
        writer with a same-channel observer [occurrence separates the
        role-distinct same-name, same-kind siblings]."""
        from hypergumbo_core.ir import Span
        from hypergumbo_core.analyze.base import populate_synthetic_class_b_identity

        defn = self._class_b(
            id="swift:A.swift:3-3:doThing:function", name="doThing",
            kind="function", protocol_origin="objc_bridge",
            discovery_language="swift", path="A.swift",
        )
        ref = self._class_b(
            id="swift:A.swift:9-9:doThing:reference", name="doThing",
            kind="reference", protocol_origin="objc_bridge",
            discovery_language="swift", path="A.swift",
        )
        pub = self._class_b(
            id="typescript:y.ts:10-10:doc:function", name="doc",
            kind="function", protocol_origin="yjs_crdt",
            discovery_language="typescript", path="y.ts",
            span=Span(start_line=10, end_line=10, start_col=0, end_col=0),
        )
        sub = self._class_b(
            id="typescript:y.ts:20-20:doc:function", name="doc",
            kind="function", protocol_origin="yjs_crdt",
            discovery_language="typescript", path="y.ts",
            span=Span(start_line=20, end_line=20, start_col=0, end_col=0),
        )
        populate_synthetic_class_b_identity([defn, ref, pub, sub])
        ids = [defn.stable_id, ref.stable_id, pub.stable_id, sub.stable_id]
        assert len(set(ids)) == 4, f"by-design collision among distinct nodes: {ids}"

    def test_skip_if_set_preserves_existing_values_byte_for_byte(self) -> None:
        from hypergumbo_core.analyze.base import populate_synthetic_class_b_identity

        s = self._class_b(
            stable_id=f"{STABLE_ID_PREFIX}deadbeefdeadbeef",
            display_label="prebuilt-label",
            fingerprint="cafebabecafebabe",
        )
        populate_synthetic_class_b_identity([s])
        assert s.stable_id == f"{STABLE_ID_PREFIX}deadbeefdeadbeef"
        assert s.display_label == "prebuilt-label"
        assert s.fingerprint == "cafebabecafebabe"

    def test_non_class_b_symbols_are_untouched(self) -> None:
        from hypergumbo_core.ir import Symbol, Span
        from hypergumbo_core.analyze.base import populate_synthetic_class_b_identity

        # Class-A real-source symbol (language set, no protocol_origin) and a
        # Class-B-shaped symbol missing protocol_origin: neither is in scope.
        class_a = Symbol(
            id="python:m.py:1-2:foo:function", name="foo", kind="function",
            language="python", path="m.py",
            span=Span(start_line=1, end_line=2, start_col=0, end_col=0),
        )
        no_proto = Symbol(
            id="x:y:0-0:z:external_symbol", name="z", kind="external_symbol",
            language=None, path="<external>",
            span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
        )
        populate_synthetic_class_b_identity([class_a, no_proto])
        assert class_a.stable_id is None
        assert class_a.display_label is None
        assert no_proto.stable_id is None
        assert no_proto.display_label is None

    def test_only_none_to_value_deltas_identity_neutral(self) -> None:
        """The post-pass must never change an existing stable_id/fingerprint/
        display_label VALUE — only fill nulls. Snapshot/compare."""
        from hypergumbo_core.analyze.base import populate_synthetic_class_b_identity

        gap = self._class_b()
        stamped = self._class_b(
            id="javascript:b.js:1-1:mq:function", name="mq:topic",
            stable_id=f"{STABLE_ID_PREFIX}aaaabbbbccccdddd", display_label="kept",
            fingerprint="1111222233334444",
        )
        before = {
            id(x): (x.stable_id, x.shape_id, x.fingerprint, x.display_label, x.id)
            for x in (gap, stamped)
        }
        populate_synthetic_class_b_identity([gap, stamped])
        # stamped: all fields byte-identical.
        assert (stamped.stable_id, stamped.fingerprint, stamped.display_label) == (
            f"{STABLE_ID_PREFIX}aaaabbbbccccdddd", "1111222233334444", "kept",
        )
        # gap: positive half — the null fields actually transitioned to values
        # (a genuine revert detector: fails if the stamping body is neutered).
        assert before[id(gap)][0] is None and gap.stable_id is not None
        assert before[id(gap)][2] is None and gap.fingerprint is not None
        assert before[id(gap)][3] is None and gap.display_label is not None
        # gap: only None->value transitions; id and shape_id never written.
        assert before[id(gap)][4] == gap.id  # id untouched
        assert gap.shape_id is None  # shape_id never written

    def test_preserves_supply_chain_fields_wi_lidig(self) -> None:
        """The post-pass must NOT stamp supply_chain_reason/tier: a node given
        either counts as classified, so the annotator's path classifier would
        skip it (WI-lidig)."""
        from hypergumbo_core.analyze.base import populate_synthetic_class_b_identity

        s = self._class_b(supply_chain_tier=1, supply_chain_reason="")
        populate_synthetic_class_b_identity([s])
        assert s.supply_chain_tier == 1
        assert s.supply_chain_reason == ""


class TestMakeDocStableId:
    """make_doc_stable_id: canonical stable identity for documentation/config
    noise-node Symbols, disambiguated by kind and scope chain but not by span
    (id-format:F2 4a)."""

    def test_canonical_sha256_shape(self) -> None:
        import re
        sid = make_doc_stable_id("markdown", "README.md", "section", "Intro", 1, 2)
        assert re.match(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$", sid), sid

    def test_span_is_not_hashed_and_scope_separates(self) -> None:
        # Lines stay out of the hash (ADR-0035 §3; WI-tusad), so deleting a
        # line above a doc node moves no id. Two same-name
        # same-kind nodes in one scope are a same-scope tie the per-file split
        # pass orders; the producer's scope chain is what tells nested ones apart.
        a = make_doc_stable_id("markdown", "R.md", "code_block", "code:text", 5, 7)
        b = make_doc_stable_id("markdown", "R.md", "code_block", "code:text", 10, 12)
        assert a == b
        in_a = make_doc_stable_id("ini", "a.ini", "setting", "port", 2, 2, ("server",))
        in_b = make_doc_stable_id("ini", "a.ini", "setting", "port", 2, 2, ("client",))
        assert in_a != in_b != make_doc_stable_id("ini", "a.ini", "setting", "port", 2, 2)

    def test_each_component_changes_the_hash(self) -> None:
        base = make_doc_stable_id("markdown", "R.md", "section", "X", 1, 2)
        assert make_doc_stable_id("rst", "R.md", "section", "X", 1, 2) != base
        assert make_doc_stable_id("markdown", "Q.md", "section", "X", 1, 2) != base
        assert make_doc_stable_id("markdown", "R.md", "link", "X", 1, 2) != base
        assert make_doc_stable_id("markdown", "R.md", "section", "Y", 1, 2) != base
        assert make_doc_stable_id("markdown", "R.md", "section", "X", 1, 2, ("P",)) != base
        assert make_doc_stable_id("markdown", "R.md", "section", "X", 9, 9) == base

    def test_deterministic(self) -> None:
        assert make_doc_stable_id("markdown", "R.md", "section", "X", 1, 2) == \
            make_doc_stable_id("markdown", "R.md", "section", "X", 1, 2)


class TestMakeDocSymbolIds:
    """make_doc_symbol_ids (INV-dulah): mints the (node.id, stable_id) PAIR for a
    doc/markup/template Symbol from one argument set, so the two can never drift
    apart — e.g. into a stable_id equal to the raw id (WI-rijup)."""

    def test_returns_id_and_stable_id_pair(self) -> None:
        result = make_doc_symbol_ids("scss", "styles/main.scss", "variable", "$c", 1, 1)
        assert isinstance(result, tuple) and len(result) == 2

    def test_node_id_format(self) -> None:
        # node.id is the canonical ADR-0036 grammar
        # {lang}:{path}:{start}-{end}:{name}:{kind}; the span must sit in the
        # third slot for the id to parse (INV-dulah).
        node_id, _ = make_doc_symbol_ids("scss", "styles/main.scss", "variable", "$primary-color", 1, 1)
        assert node_id == "scss:styles/main.scss:1-1:$primary-color:variable"

    def test_node_id_delegates_to_make_symbol_id(self) -> None:
        # The helper must not re-implement the grammar in a local f-string: a
        # local copy opts out of the shared minter's guarantees and drifts
        # from ADR-0036. Pinning equality with the canonical minter means a
        # future edit to the grammar reaches this family too.
        node_id, _ = make_doc_symbol_ids("twig", "t/page.twig", "macro", "field", 6, 8)
        assert node_id == make_symbol_id("twig", "t/page.twig", 6, 8, "field", "macro")

    def test_node_id_name_slot_colon_sanitized(self) -> None:
        # Delegating inherits the always-on name-slot sanitization (WI-sikar):
        # an unsanitized name like svelte's "button:click" event would shift
        # every right-anchored slot and push the id to six segments. The
        # round-trip is documented-lossy (fidelity lives in
        # Symbol.name); what matters is that the id parses.
        node_id, _ = make_doc_symbol_ids("svelte", "W.svelte", "event", "button:click", 8, 8)
        assert node_id == "svelte:W.svelte:8-8:button.click:event"
        assert len(node_id.split(":")) == 5

    def test_stable_id_unaffected_by_the_node_id_reorder(self) -> None:
        # stable_id is computed from the argument set, independent of how
        # node.id is laid out, so a node.id layout change leaves it
        # byte-identical and needs no *_scheme bump (a bump follows only an
        # ALTERED existing computed value).
        _, scss_sid = make_doc_symbol_ids("scss", "styles/main.scss", "variable", "$primary-color", 1, 1)
        assert scss_sid == make_doc_stable_id("scss", "styles/main.scss", "variable", "$primary-color", 1, 1)

    def test_stable_id_is_canonical_and_matches_factory(self) -> None:
        import re
        node_id, stable_id = make_doc_symbol_ids("vue", "src/App.vue", "prop", "title", 10, 12)
        assert re.match(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$", stable_id), stable_id
        assert stable_id == make_doc_stable_id("vue", "src/App.vue", "prop", "title", 10, 12)
        assert node_id != stable_id

    def test_path_coerced_so_str_and_path_agree(self) -> None:
        from pathlib import Path
        str_ids = make_doc_symbol_ids("rst", "docs/index.rst", "section", "Intro", 3, 9)
        path_ids = make_doc_symbol_ids("rst", Path("docs/index.rst"), "section", "Intro", 3, 9)
        assert str_ids == path_ids

    def test_start_line_separates_node_ids_but_not_stable_ids(self) -> None:
        # node.id carries the span, which separates two same-name nodes. The
        # stable_id does not hash it (WI-tusad): the two are a same-scope tie, ordered
        # by the per-file split pass; a scope tells nested ones apart.
        a_id, a_sid = make_doc_symbol_ids("rst", "d.rst", "section", "Overview", 5, 6)
        b_id, b_sid = make_doc_symbol_ids("rst", "d.rst", "section", "Overview", 40, 41)
        assert a_id != b_id
        assert a_sid == b_sid
        _, c_sid = make_doc_symbol_ids("rst", "d.rst", "section", "Overview", 40, 41, ("Intro",))
        assert c_sid != a_sid


class TestSynthesizeFileAnchorsForNodeBearingPaths:
    """Every path that has content nodes but no file anchor gets exactly one
    synthesized (WI-dagif; file-anchor:F1)."""

    @staticmethod
    def _content(path, kind="class", language="java", name="Data", sid=None):
        return Symbol(
            id=sid or f"{language}:{path}:1-3:{name}:{kind}",
            name=name, kind=kind, language=language, path=path,
            span=Span(start_line=1, end_line=3, start_col=0, end_col=0),
            origin="test", origin_run_id="test",
        )

    def test_mints_anchor_for_node_bearing_path(self) -> None:
        new = synthesize_file_anchors_for_node_bearing_paths([self._content("Data.java")])
        assert len(new) == 1
        anchor = new[0]
        assert anchor.kind == "file"
        assert anchor.path == "Data.java"
        assert anchor.language == "java"
        assert anchor.id == make_file_id("java", "Data.java")
        assert anchor.span.end_line == 1  # repo_root None -> sentinel
        assert anchor.origin == ["orchestrator_file_symbol_synthesis"]

    def test_no_double_anchor_when_file_symbol_exists(self) -> None:
        content = self._content("Data.java")
        existing = Symbol(
            id=make_file_id("java", "Data.java"), name="Data.java", kind="file",
            language="java", path="Data.java",
            span=Span(start_line=1, end_line=3, start_col=0, end_col=0),
            origin="x", origin_run_id="x",
        )
        assert synthesize_file_anchors_for_node_bearing_paths([content, existing]) == []

    def test_one_anchor_per_path_for_multiple_content_nodes(self) -> None:
        a = self._content("Data.java", kind="class", name="Data", sid="java:Data.java:1:Data:class")
        b = self._content("Data.java", kind="field", name="x", sid="java:Data.java:2:x:field")
        new = synthesize_file_anchors_for_node_bearing_paths([a, b])
        assert len(new) == 1 and new[0].path == "Data.java"

    def test_skips_symbol_without_path(self) -> None:
        assert synthesize_file_anchors_for_node_bearing_paths([self._content("", name="o")]) == []

    def test_skips_symbol_without_language(self) -> None:
        s = Symbol(
            id="x:Z.q:1:z:class", name="z", kind="class", language=None,
            path="Z.q", span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
            origin="t", origin_run_id="t",
        )
        assert synthesize_file_anchors_for_node_bearing_paths([s]) == []

    def test_stamps_origin_run_id(self) -> None:
        new = synthesize_file_anchors_for_node_bearing_paths(
            [self._content("Data.java")], origin_run_id="uuid:run")
        assert new[0].origin_run_id == "uuid:run"

    def test_real_end_line_and_repo_relative_path(self, tmp_path) -> None:
        (tmp_path / "Data.java").write_text("line1\nline2\nline3\n")
        sym = self._content(str(tmp_path / "Data.java"))  # absolute path
        new = synthesize_file_anchors_for_node_bearing_paths([sym], repo_root=tmp_path)
        assert len(new) == 1
        assert new[0].path == "Data.java"   # normalized to repo-relative
        assert new[0].span.end_line == 3    # real line count

    def test_end_line_no_trailing_newline(self, tmp_path) -> None:
        (tmp_path / "A.java").write_text("a\nb")  # 2 lines, no trailing newline
        sym = self._content(str(tmp_path / "A.java"), name="A")
        new = synthesize_file_anchors_for_node_bearing_paths([sym], repo_root=tmp_path)
        assert new[0].span.end_line == 2

    def test_end_line_unreadable_file(self, tmp_path) -> None:
        sym = self._content(str(tmp_path / "Missing.java"), name="Missing")
        new = synthesize_file_anchors_for_node_bearing_paths([sym], repo_root=tmp_path)
        assert new[0].span.end_line == 1  # absent file -> sentinel

    def test_end_line_empty_file(self, tmp_path) -> None:
        (tmp_path / "Empty.java").write_text("")
        sym = self._content(str(tmp_path / "Empty.java"), name="Empty")
        new = synthesize_file_anchors_for_node_bearing_paths([sym], repo_root=tmp_path)
        assert new[0].span.end_line == 1  # empty file -> sentinel

    def test_path_not_under_repo_root_unchanged(self, tmp_path) -> None:
        # already-relative content path with repo_root set -> _rel no-op branch
        new = synthesize_file_anchors_for_node_bearing_paths(
            [self._content("rel/Data.java")], repo_root=tmp_path)
        assert new[0].path == "rel/Data.java"
        assert new[0].span.end_line == 1  # unreadable under repo_root


class TestSynthesizeFileAnchorsForPaths:
    """file-anchor:F1 (additional-file-candidate cohort): the generic
    path-keyed minter mints one ``kind="file"`` anchor per (path, language)
    whose path has no existing Symbol."""

    @staticmethod
    def _content(path, kind="class", language="java", name="Data", sid=None):
        return Symbol(
            id=sid or f"{language}:{path}:1-3:{name}:{kind}",
            name=name, kind=kind, language=language, path=path,
            span=Span(start_line=1, end_line=3, start_col=0, end_col=0),
            origin="test", origin_run_id="test",
        )

    def test_mints_anchor_per_path(self) -> None:
        new = synthesize_file_anchors_for_paths(
            [], {"README.md": "markdown", "config.yaml": "yaml"})
        assert {a.path for a in new} == {"README.md", "config.yaml"}
        by_path = {a.path: a for a in new}
        assert by_path["README.md"].kind == "file"
        assert by_path["README.md"].language == "markdown"
        assert by_path["README.md"].id == make_file_id("markdown", "README.md")
        assert by_path["README.md"].span.end_line == 1  # repo_root None -> sentinel
        assert by_path["README.md"].origin == ["orchestrator_file_symbol_synthesis"]

    def test_dedups_against_existing_path(self) -> None:
        existing = self._content("config.yaml", kind="file", language="yaml",
                                 name="config.yaml")
        new = synthesize_file_anchors_for_paths(
            [existing], {"config.yaml": "yaml", "README.md": "markdown"})
        assert [a.path for a in new] == ["README.md"]

    def test_dedups_against_content_node_path(self) -> None:
        # A path bearing a non-file content node is already covered -> no anchor.
        content = self._content("settings.py", kind="class", language="python")
        new = synthesize_file_anchors_for_paths(
            [content], {"settings.py": "python"})
        assert new == []

    def test_empty_mapping_yields_nothing(self) -> None:
        assert synthesize_file_anchors_for_paths([self._content("Data.java")], {}) == []

    def test_stamps_origin_run_id(self) -> None:
        new = synthesize_file_anchors_for_paths(
            [], {"README.md": "markdown"}, origin_run_id="uuid:run")
        assert new[0].origin_run_id == "uuid:run"

    def test_real_end_line_from_repo_root(self, tmp_path) -> None:
        (tmp_path / "README.md").write_text("# Title\n\nbody\n")
        new = synthesize_file_anchors_for_paths(
            [], {"README.md": "markdown"}, repo_root=tmp_path)
        assert new[0].span.end_line == 3  # real line count

    def test_unreadable_file_end_line_sentinel(self, tmp_path) -> None:
        new = synthesize_file_anchors_for_paths(
            [], {"Missing.md": "markdown"}, repo_root=tmp_path)
        assert new[0].span.end_line == 1  # absent file -> sentinel

    def test_pathless_existing_symbol_ignored_in_dedup(self) -> None:
        # A symbol with no path must not break the dedup scan.
        pathless = Symbol(
            id="py:x:1:z:class", name="z", kind="class", language="python",
            path="", span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
            origin="t", origin_run_id="t",
        )
        new = synthesize_file_anchors_for_paths([pathless], {"README.md": "markdown"})
        assert [a.path for a in new] == ["README.md"]

    def test_dedups_against_absolute_existing_path(self, tmp_path) -> None:
        # An analyzer (e.g. html) may emit a file Symbol with an ABSOLUTE path
        # not yet normalized; the relative candidate key must still dedup against
        # it (else we mint a duplicate file anchor).
        abs_existing = Symbol(
            id="html:abs:1-1:file:file",
            name="index.html", kind="file", language="html",
            path=str(tmp_path / "index.html"),
            span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
            origin="html", origin_run_id="x",
        )
        new = synthesize_file_anchors_for_paths(
            [abs_existing], {"index.html": "html"}, repo_root=tmp_path)
        assert new == []

    def test_absolute_path_outside_repo_kept_distinct(self, tmp_path) -> None:
        # An absolute existing path NOT under repo_root stays as-is, so it does
        # not spuriously dedup a same-named repo-relative candidate.
        outside = Symbol(
            id="html:out:1-1:file:file",
            name="index.html", kind="file", language="html",
            path="/elsewhere/index.html",
            span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
            origin="html", origin_run_id="x",
        )
        new = synthesize_file_anchors_for_paths(
            [outside], {"index.html": "html"}, repo_root=tmp_path)
        assert [a.path for a in new] == ["index.html"]


def _parse_cpp(source: str):
    """Parse C++ source with tree-sitter-cpp and return the root node."""
    import tree_sitter
    import tree_sitter_cpp
    lang = tree_sitter.Language(tree_sitter_cpp.language())
    parser = tree_sitter.Parser(lang)
    tree = parser.parse(source.encode("utf-8"))
    return tree.root_node


class TestScopedPathSkipsImportAndTypePositions:
    """A ``use`` path and a return-type path are scoped_identifiers, but the
    ``scoped_path`` walk must not emit either as an attribute read (INV-pusin).

    The ``use`` case would be a duplicate home — the analyzer already emits the
    same statement as an ``imports`` edge — so the fact the uncatalogued-module
    gate deliberately excludes as an import would re-enter as a
    ``module_attr_ref`` and withhold a boundary verdict on a zero-dependency
    crate. The return-type case has no second home and is simply not a read.

    ``skip_context_kinds`` names the per-language ancestor kinds that mean
    "this scoped name is a declaration or a type, not a value being read".
    Each test carries a POSITIVE CONTROL in the same class: a genuine read
    under the SAME tuple must still be emitted, or the fix is just a mute
    button.
    """

    # MIRRORS OF WHAT THE ANALYZERS SHIP, bound by
    # test_the_skip_tuples_mirror_what_the_analyzers_actually_ship below.
    # `use_declaration` is deliberately ABSENT from RUST_SKIP and lives in
    # `skip_ancestor_kinds` instead, because the grammar wraps every `use` form
    # except the bare one (`scoped_use_list`, `use_wildcard`, `use_as_clause`),
    # so a proximate match suppresses only the bare spelling. Carrying it in
    # RUST_SKIP too would route the rust tests here through a mechanism
    # production does not use — the right answer for the wrong reason, and
    # blind to a regression in the real one.
    RUST_SKIP = ("scoped_type_identifier", "generic_type")
    RUST_SKIP_ANCESTORS = ("use_declaration",)
    CPP_SKIP = (
        "using_declaration", "function_definition", "declaration",
        "parameter_declaration", "field_declaration", "type_descriptor",
        "base_class_clause",
    )

    def _emit_rust(self, source: str, skip: tuple[str, ...]) -> list[Edge]:
        edges: list[Edge] = []
        emit_module_attribute_refs(
            _parse_rust(source),
            source.encode("utf-8"),
            {"std": "std"},
            _fake_caller("rust:lib.rs:0-0:file:file"),
            "rust",
            edges,
            node_kinds=("scoped_identifier",),
            object_field_names=("path",),
            property_field_names=("name",),
            call_node_kinds=("call_expression",),
            call_function_field_names=("function",),
            scoped_path=True,
            skip_context_kinds=skip,
            skip_ancestor_kinds=self.RUST_SKIP_ANCESTORS,
            pass_id="test-pass",
            run_id="test-run",
        )
        return edges

    def _emit_cpp(self, source: str, skip: tuple[str, ...]) -> list[Edge]:
        edges: list[Edge] = []
        emit_module_attribute_refs(
            _parse_cpp(source),
            source.encode("utf-8"),
            {"std": "std"},
            _fake_caller("cpp:main.cpp:0-0:file:file"),
            "cpp",
            edges,
            node_kinds=("qualified_identifier",),
            object_field_names=("scope",),
            property_field_names=("name",),
            call_node_kinds=("call_expression",),
            call_function_field_names=("function",),
            scoped_path=True,
            skip_context_kinds=skip,
            pass_id="test-pass",
            run_id="test-run",
        )
        return edges

    def test_rust_use_declaration_emits_no_attribute_read(self) -> None:
        """``use std::net::UdpSocket;`` is an import, already carried by an
        ``imports`` edge. Unskipped, the nested walk fires at each depth and
        emits TWO module_attr_ref edges, putting ``std`` modules on the
        uncatalogued-module list for a crate with no dependencies."""
        edges = self._emit_rust("use std::net::UdpSocket;\n", self.RUST_SKIP)
        assert edges == [], [e.dst for e in edges]

    def test_rust_return_type_annotation_emits_no_attribute_read(self) -> None:
        """``-> std::io::Result<String>`` names a type. Nothing is read."""
        source = (
            "pub fn f(p: &str) -> std::io::Result<String> {\n"
            "    Ok(String::new())\n"
            "}\n"
        )
        edges = self._emit_rust(source, self.RUST_SKIP)
        assert edges == [], [e.dst for e in edges]

    def test_rust_genuine_read_survives_the_same_skip_tuple(self) -> None:
        """POSITIVE CONTROL. ``std::env::consts::OS`` is a real attribute read
        and must still reach the catalogue's ``attributes:`` matcher — the
        middle depth is the one io_primitives/rust.yaml declares."""
        source = "pub fn f() -> &'static str { std::env::consts::OS }\n"
        edges = self._emit_rust(source, self.RUST_SKIP)
        assert "rust:std::env:0-0:consts:attribute" in [
            e.dst for e in edges
        ], [e.dst for e in edges]

    def test_rust_read_inside_a_typed_function_is_not_swallowed(self) -> None:
        """POSITIVE CONTROL against over-skipping: the return type is skipped
        but a genuine read in the BODY of that same function is not. Without
        this a tuple containing ``generic_type`` could mute the whole
        function and every test above would still pass."""
        source = (
            "pub fn f() -> std::io::Result<&'static str> {\n"
            "    Ok(std::env::consts::OS)\n"
            "}\n"
        )
        dsts = [e.dst for e in self._emit_rust(source, self.RUST_SKIP)]
        assert "rust:std::env:0-0:consts:attribute" in dsts, dsts
        assert not any("std.io" in d for d in dsts), dsts

    def test_cpp_using_declaration_emits_no_attribute_read(self) -> None:
        """The C++ half of the same defect: ``using std::string;``."""
        edges = self._emit_cpp("using std::string;\n", self.CPP_SKIP)
        assert edges == [], [e.dst for e in edges]

    def test_cpp_return_type_emits_no_attribute_read(self) -> None:
        """``std::string f(int x) { ... }`` — the return type is not a read."""
        source = "std::string f(int x) { return \"hi\"; }\n"
        edges = self._emit_cpp(source, self.CPP_SKIP)
        assert edges == [], [e.dst for e in edges]

    def test_the_skip_tuples_mirror_what_the_analyzers_actually_ship(
        self,
    ) -> None:
        """ONE FACT, TWO HOMES — and the second one silently wins.

        ``RUST_SKIP`` / ``CPP_SKIP`` above are hand-copies of tuples that live
        in the analyzers. Every test in this class is written against the COPY,
        so a change to the shipped tuple leaves these tests passing against a
        stale mirror and asserting nothing about the code that runs. This is
        the only test here that reads the real thing.
        """
        import pathlib
        import re

        from hypergumbo_lang_mainstream import cpp as cpp_mod
        from hypergumbo_lang_mainstream import rust as rust_mod

        def shipped(module) -> tuple[str, ...]:
            src = pathlib.Path(module.__file__).read_text()
            m = re.search(
                r"skip_context_kinds=\(\s*(.*?)\s*\),", src, re.S
            )
            assert m, f"no skip_context_kinds= literal found in {module.__file__}"
            return tuple(re.findall(r'"([^"]+)"', m.group(1)))

        assert shipped(cpp_mod) == self.CPP_SKIP, (
            "cpp.py's skip_context_kinds and this file's CPP_SKIP have "
            "diverged; the tests above are asserting against the copy"
        )
        assert shipped(rust_mod) == self.RUST_SKIP, (
            "rust.py's skip_context_kinds and this file's RUST_SKIP have "
            "diverged"
        )

    def test_cpp_type_alias_emits_no_attribute_read(self) -> None:
        """``using S = std::string;`` names a type — INV-pusin's statement in
        its C++ spelling — and its scoped path sits under ``type_descriptor``.
        Without that kind in the tuple, a type alias re-enters as a
        module_attr_ref and withholds verdicts (INV-sibij)."""
        edges = self._emit_cpp("using S = std::string;\n", self.CPP_SKIP)
        assert edges == [], [e.dst for e in edges]

    def test_cpp_cast_emits_no_attribute_read(self) -> None:
        """COLLATERAL OF THE SAME CONTEXT, enumerated rather than assumed.
        ``type_descriptor`` also covers a cast, and skipping it is safe only
        because every member of that population is a type mention. A cast
        NAMES a type and reads no value."""
        source = "void f(){ auto x = static_cast<std::string>(y); }\n"
        edges = self._emit_cpp(source, self.CPP_SKIP)
        assert edges == [], [e.dst for e in edges]

    def test_cpp_template_argument_emits_no_attribute_read(self) -> None:
        """The third and by far the LARGEST member of ``type_descriptor``: a
        template argument. On real repositories these far outnumber type
        aliases, so this is where the population actually is — and it too
        names a type and reads nothing."""
        edges = self._emit_cpp("std::vector<std::string> v;\n", self.CPP_SKIP)
        assert edges == [], [e.dst for e in edges]

    def test_cpp_base_class_clause_emits_no_attribute_read(self) -> None:
        """``class A : public std::exception {}`` names a base TYPE, under
        ``base_class_clause``."""
        edges = self._emit_cpp("class A : public std::exception { };\n",
                               self.CPP_SKIP)
        assert edges == [], [e.dst for e in edges]

    def test_cpp_range_for_range_expression_still_emits(self) -> None:
        """THE RESIDUAL, pinned as a DELIBERATE non-fix.

        ``for_range_loop`` covers both halves of a range-for: the loop
        variable's TYPE (``for (std::string x : v)``) and the RANGE
        EXPRESSION (``for (auto& l : std::cin)``). ``std::cin`` is a genuine
        stream read, so adding that context to the tuple would suppress it —
        the false-all-clear direction. This test exists so that anyone who
        later adds ``for_range_loop`` to make the type half stop leaking sees
        immediately what it costs.
        """
        source = "void f(){ for (auto& l : std::cin) {} }\n"
        dsts = [e.dst for e in self._emit_cpp(source, self.CPP_SKIP)]
        assert dsts, "the range expression is a value read and must emit"

    def test_cpp_stream_write_survives_the_same_skip_tuple(self) -> None:
        """POSITIVE CONTROL. ``std::cout << 1`` is a GENUINE attribute read of
        a stream object — exactly what module_attr_ref exists to emit — and it
        sits under ``binary_expression``. If a wider tuple ever swallows it,
        the skip has become a mute button, and removing withholding is the
        false-all-clear direction."""
        source = "void f(){ std::cout << 1; }\n"
        dsts = [e.dst for e in self._emit_cpp(source, self.CPP_SKIP)]
        assert dsts, "std::cout << 1 is a value read and must keep emitting"

    def test_cpp_static_constant_read_survives(self) -> None:
        """POSITIVE CONTROL 2. ``std::string::npos`` is a VALUE read under
        ``init_declarator``, not a type mention, so the same tuple must leave
        it alone."""
        source = "void f(){ auto p = std::string::npos; }\n"
        dsts = [e.dst for e in self._emit_cpp(source, self.CPP_SKIP)]
        assert dsts, "a static constant read is not a type mention"

    def test_cpp_genuine_read_survives_the_same_skip_tuple(self) -> None:
        """POSITIVE CONTROL. ``std::cout`` is a catalogued C++ I/O attribute."""
        source = "void g() { std::cout << \"x\"; }\n"
        dsts = [e.dst for e in self._emit_cpp(source, self.CPP_SKIP)]
        assert "cpp:std:0-0:cout:attribute" in dsts, dsts

    def test_omitting_the_tuple_changes_nothing_for_other_languages(self) -> None:
        """NON-DESTRUCTION. Languages that pass no ``skip_context_kinds``
        (javascript, java, go, python) are unaffected — the default is empty,
        so the walk skips nothing."""
        source = "const p = process.env;\n"
        edges: list[Edge] = []
        emit_module_attribute_refs(
            _parse_javascript(source),
            source.encode("utf-8"),
            {"process": "process"},
            _fake_caller(),
            "javascript",
            edges,
            node_kinds=("member_expression",),
            object_field_names=("object",),
            property_field_names=("property",),
            pass_id="test-pass",
            run_id="test-run",
        )
        assert [e.dst for e in edges] == [
            "javascript:process:0-0:process.env:attribute",
        ]
