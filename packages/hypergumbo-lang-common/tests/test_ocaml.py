# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for OCaml analyzer.

OCaml analysis uses tree-sitter to extract:
- Symbols: function (let bindings), type, module
- Edges: calls, imports (open statements)

Test coverage includes:
- Function detection (let bindings)
- Type detection
- Module detection
- Open statements (imports)
- Function calls (application expressions)
- Two-pass cross-file resolution
"""
from pathlib import Path




def make_ocaml_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create an OCaml file with given content."""
    file_path = tmp_path / name
    file_path.write_text(content)
    return file_path


class TestOCamlAnalyzerAvailability:
    """Tests for tree-sitter-ocaml availability detection."""

    def test_is_ocaml_tree_sitter_available(self) -> None:
        """Check if tree-sitter-ocaml is detected."""
        from hypergumbo_lang_common.ocaml import is_ocaml_tree_sitter_available

        # Should be True since we installed tree-sitter-ocaml
        assert is_ocaml_tree_sitter_available() is True


class TestOCamlFunctionDetection:
    """Tests for OCaml function symbol extraction."""

    def test_detect_simple_function(self, tmp_path: Path) -> None:
        """Detect simple let binding function."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.ml", """
let add x y = x + y
""")

        result = analyze_ocaml(tmp_path)

        assert not result.skipped
        symbols = result.symbols
        func = next((s for s in symbols if s.name == "add"), None)
        assert func is not None
        assert func.kind == "function"
        assert func.language == "ocaml"

    def test_detect_function_with_unit_param(self, tmp_path: Path) -> None:
        """Detect function with unit parameter (main)."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.ml", """
let main () =
  print_endline "Hello"
""")

        result = analyze_ocaml(tmp_path)

        symbols = result.symbols
        func = next((s for s in symbols if s.name == "main"), None)
        assert func is not None
        assert func.kind == "function"


class TestOCamlTypeDetection:
    """Tests for OCaml type symbol extraction."""

    def test_detect_record_type(self, tmp_path: Path) -> None:
        """Detect record type definition."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "types.ml", """
type person = { name : string; age : int }
""")

        result = analyze_ocaml(tmp_path)

        symbols = result.symbols
        dtype = next((s for s in symbols if s.name == "person"), None)
        assert dtype is not None
        assert dtype.kind == "type"

    def test_detect_variant_type(self, tmp_path: Path) -> None:
        """Detect variant type definition."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "types.ml", """
type color = Red | Green | Blue
""")

        result = analyze_ocaml(tmp_path)

        symbols = result.symbols
        dtype = next((s for s in symbols if s.name == "color"), None)
        assert dtype is not None
        assert dtype.kind == "type"


class TestOCamlModuleDetection:
    """Tests for OCaml module symbol extraction."""

    def test_detect_module(self, tmp_path: Path) -> None:
        """Detect module definition."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "lib.ml", """
module MyUtils = struct
  let helper x = x + 1
end
""")

        result = analyze_ocaml(tmp_path)

        symbols = result.symbols
        mod = next((s for s in symbols if s.name == "MyUtils"), None)
        assert mod is not None
        assert mod.kind == "module"


class TestOCamlImportEdges:
    """Tests for OCaml import edge extraction."""

    def test_detect_open_statement(self, tmp_path: Path) -> None:
        """Detect open statement (import)."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.ml", """
open List

let main () = length [1; 2; 3]
""")

        result = analyze_ocaml(tmp_path)

        edges = result.edges
        import_edges = [e for e in edges if e.edge_type == "imports"]
        assert any("List" in e.dst for e in import_edges)


class TestOCamlCallEdges:
    """Tests for OCaml function call edge extraction."""

    def test_detect_function_call(self, tmp_path: Path) -> None:
        """Detect function call edges."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.ml", """
let greet name = "Hello " ^ name

let main () = greet "World"
""")

        result = analyze_ocaml(tmp_path)

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        # main calls greet
        assert any("greet" in e.dst for e in call_edges)


class TestOCamlCrossFileResolution:
    """Tests for two-pass cross-file call resolution."""

    def test_cross_file_call(self, tmp_path: Path) -> None:
        """Calls to functions in other files are resolved."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "utils.ml", """
let helper x = x + 1
""")

        make_ocaml_file(tmp_path, "main.ml", """
open Utils

let main () = helper 5
""")

        result = analyze_ocaml(tmp_path)

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]

        # Call to helper should be resolved
        helper_calls = [e for e in call_edges if "helper" in e.dst]
        assert len(helper_calls) >= 1


class TestOCamlEdgeCases:
    """Edge case tests for OCaml analyzer."""

    def test_empty_file(self, tmp_path: Path) -> None:
        """Empty OCaml file produces no symbols."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "empty.ml", "")

        result = analyze_ocaml(tmp_path)

        assert not result.skipped
        # Only file symbol should exist
        symbols = [s for s in result.symbols if s.kind != "file"]
        assert len(symbols) == 0

    def test_syntax_error_file(self, tmp_path: Path) -> None:
        """File with syntax error is handled gracefully."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "bad.ml", """
let foo x =
    (* missing body *)
""")

        result = analyze_ocaml(tmp_path)

        # Should not crash
        assert not result.skipped

    def test_no_ocaml_files(self, tmp_path: Path) -> None:
        """Directory with no OCaml files returns empty result."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.py", "print('hello')")

        result = analyze_ocaml(tmp_path)

        assert not result.skipped
        symbols = [s for s in result.symbols if s.kind != "file"]
        assert len(symbols) == 0


class TestOCamlSpanAccuracy:
    """Tests for accurate source location tracking."""

    def test_function_span(self, tmp_path: Path) -> None:
        """Function span includes full definition."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.ml", """let add x y = x + y
""")

        result = analyze_ocaml(tmp_path)

        symbols = result.symbols
        func = next((s for s in symbols if s.name == "add"), None)
        assert func is not None
        assert func.span.start_line == 1


class TestOCamlAnalyzeFallback:
    """Tests for fallback when tree-sitter-ocaml is unavailable."""

    def test_returns_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Returns skipped result when tree-sitter-ocaml not available."""
        from unittest.mock import patch
        from hypergumbo_lang_common import ocaml
        import pytest

        make_ocaml_file(tmp_path, "main.ml", "let main () = 1")

        with patch.object(ocaml._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="ocaml analysis skipped"):
                result = ocaml.analyze_ocaml(tmp_path)

        assert result.skipped
        assert "not available" in result.skip_reason
        # Run should still be created for provenance tracking
        assert result.run is not None
        assert result.run.pass_id == "ocaml"


class TestOCamlSignatureExtraction:
    """Tests for OCaml function signature extraction."""

    def test_simple_function_signature(self, tmp_path: Path) -> None:
        """Extract signature from simple let binding with params."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.ml", "let add x y = x + y")
        result = analyze_ocaml(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "add"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(x, y)"

    def test_single_param(self, tmp_path: Path) -> None:
        """Extract signature from function with single param."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.ml", "let double x = x * 2")
        result = analyze_ocaml(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "double"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(x)"

    def test_no_params_value(self, tmp_path: Path) -> None:
        """Value binding (no params) should have no signature."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "main.ml", "let x = 42")
        result = analyze_ocaml(tmp_path)
        vals = [s for s in result.symbols if s.kind == "function" and s.name == "x"]
        assert len(vals) == 1
        assert vals[0].signature is None  # No params = value, not function


class TestOCamlModuleAliases:
    """Tests for module alias extraction and qualified call resolution."""

    def test_a_module_alias_is_an_entry_of_the_import_table(self, tmp_path: Path) -> None:
        """``module U = Utils`` names the file ``utils.ml`` in the file's
        import table (ADR-0064); ``module L = List`` names a library, which
        the table does not hold."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "utils.ml", "let helper x = x\n")
        make_ocaml_file(tmp_path, "Main.ml", """
module L = List
module U = Utils

let main () = L.length []; U.helper 1
""")
        scope = analyze_ocaml(tmp_path).import_scopes["Main.ml"]
        assert scope.namespace("U") == "utils.ml"
        assert scope.namespace("L") is None

    def test_qualified_call_uses_alias(self, tmp_path: Path) -> None:
        """Qualified call resolution uses module alias for path hint."""
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "Main.ml", """
module L = List

let double_length lst =
    L.length lst * 2
""")

        result = analyze_ocaml(tmp_path)

        # Should have call edge (we can't verify path_hint directly but can verify it doesn't crash)
        assert not result.skipped
        symbols = [s for s in result.symbols if s.kind == "function"]
        assert any(s.name == "double_length" for s in symbols)


class TestOCamlCyclomaticComplexity:
    """INV-loguk slice C: callable OCaml symbols carry non-null
    cyclomatic_complexity and line_span. Real-grammar verification of the
    ocaml BRANCH_NODE_TYPES entry (if/for/while_expression + match_case)."""

    def test_branchy_function_has_cc_and_loc(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.ocaml import analyze_ocaml
        make_ocaml_file(tmp_path, "f.ml", """let classify items x =
  if x > 5 then ignore 1
  else if x > 2 then ignore 2
  else ignore 0;
  match items with
  | [] -> 0
  | [y] -> y
  | _ -> 99
""")
        result = analyze_ocaml(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "classify")
        # base 1 + 2 if_expression (if + else-if) + 3 match_case = 6
        assert fn.cyclomatic_complexity == 6
        assert fn.line_span is not None and fn.line_span >= 4

    def test_straight_line_function_cc_is_one(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.ocaml import analyze_ocaml
        make_ocaml_file(tmp_path, "g.ml", "let g x = x\n")
        result = analyze_ocaml(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "g")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.ocaml import analyze_ocaml
        make_ocaml_file(tmp_path, "m.ml", """type color = Red | Green | Blue

let f x = if x > 0 then 1 else 0
""")
        result = analyze_ocaml(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert funcs
        for s in funcs:
            assert s.cyclomatic_complexity is not None, s.name
            assert s.line_span is not None, s.name
        for s in result.symbols:
            if s.kind != "function":
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestOCamlShapeIds:
    """A binding's shape is its own ``let_binding`` (WI-gifak): the body is in
    it, and the ``and`` bindings of its definition are not."""

    def test_shape_is_the_binding_without_its_and_siblings(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.ocaml import analyze_ocaml

        make_ocaml_file(tmp_path, "demo.ml", """let p x = if x > 1 then 1 else 2
let rec q x = if x > 1 then 1 else 2
and r y = y
let s x = x
""")
        by_name = {s.name: s for s in analyze_ocaml(tmp_path).symbols}
        shapes = {n: by_name[n].shape_id for n in "pqrs"}
        assert all(shapes.values()), shapes
        assert shapes["p"] == shapes["q"]
        assert shapes["r"] == shapes["s"]
        assert shapes["p"] != shapes["s"]
