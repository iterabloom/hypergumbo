# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Wolfram Language analyzer.

Wolfram Language (also known as Mathematica) analysis uses tree-sitter to extract:
- Symbols: function definitions (SetDelayed), assignments, package declarations
- Edges: imports (Get, Import, Needs), function calls

Wolfram Language is a symbolic programming language used for technical computing,
data science, and mathematical modeling.

Test coverage includes:
- Function definition detection (SetDelayed :=)
- Assignment detection (Set =)
- Function call detection
- Import/Get detection
- Package structure detection
- Two-pass cross-file resolution

Note: tree-sitter-wolfram is built from source via scripts/build-source-grammars.
CI builds this grammar automatically.
"""
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_extended1.wolfram import (
    analyze_wolfram,
    find_wolfram_files,
    is_wolfram_tree_sitter_available,
)


def make_wolfram_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create a Wolfram file with given content."""
    file_path = tmp_path / name
    file_path.write_text(content)
    return file_path


class TestWolframAnalyzerAvailability:
    """Tests for tree-sitter-wolfram availability detection."""

    def test_is_wolfram_tree_sitter_available(self) -> None:
        """Check if tree-sitter-wolfram is detected (should be installed)."""
        assert is_wolfram_tree_sitter_available() is True


class TestWolframFunctionDetection:
    """Tests for Wolfram function definition detection."""

    def test_detect_function_definition(self, tmp_path: Path) -> None:
        """Detect function definition with SetDelayed (:=)."""
        make_wolfram_file(tmp_path, "Example.wl", """
f[x_] := x^2
g[x_, y_] := x + y
""")

        result = analyze_wolfram(tmp_path)

        assert not result.skipped
        symbols = result.symbols
        # Note: The grammar may parse pattern syntax imperfectly
        func = next((s for s in symbols if s.name == "f"), None)
        assert func is not None
        assert func.kind == "function"
        assert func.language == "wolfram"


class TestWolframAssignmentDetection:
    """Tests for Wolfram assignment detection."""

    def test_detect_assignment(self, tmp_path: Path) -> None:
        """Detect assignment with Set (=)."""
        make_wolfram_file(tmp_path, "Example.wl", """
x = 42
myList = {1, 2, 3}
""")

        result = analyze_wolfram(tmp_path)

        symbols = result.symbols
        var = next((s for s in symbols if s.name == "x"), None)
        assert var is not None
        assert var.kind == "variable"
        assert var.language == "wolfram"


class TestWolframCallDetection:
    """Tests for Wolfram function call detection."""

    def test_detect_builtin_calls(self, tmp_path: Path) -> None:
        """Detect calls to built-in functions."""
        make_wolfram_file(tmp_path, "Example.wl", """
result = Sin[x] + Cos[y]
data = Map[f, myList]
""")

        result = analyze_wolfram(tmp_path)

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        # Should have calls to Sin, Cos, Map
        assert len(call_edges) >= 3


class TestWolframImportDetection:
    """Tests for Wolfram import detection."""

    def test_detect_get_import(self, tmp_path: Path) -> None:
        """Detect Get (<<) import statement."""
        make_wolfram_file(tmp_path, "Example.wl", """
Get["MyPackage`"]
x = 42
""")

        result = analyze_wolfram(tmp_path)

        edges = result.edges
        import_edges = [e for e in edges if e.edge_type == "imports"]
        assert len(import_edges) >= 1
        targets = [e.dst for e in import_edges]
        assert any("MyPackage" in t for t in targets)

    def test_detect_needs_import(self, tmp_path: Path) -> None:
        """Detect Needs import statement."""
        make_wolfram_file(tmp_path, "Example.wl", """
Needs["ComputationalGeometry`"]
result = ConvexHull[points]
""")

        result = analyze_wolfram(tmp_path)

        edges = result.edges
        import_edges = [e for e in edges if e.edge_type == "imports"]
        assert len(import_edges) >= 1


class TestWolframAnalyzerWhenUnavailable:
    """Tests for graceful handling when tree-sitter-wolfram unavailable."""

    def test_returns_empty_when_no_wolfram_files(self, tmp_path: Path) -> None:
        """Returns empty result when no Wolfram files present."""
        # Create a non-Wolfram file
        (tmp_path / "test.py").write_text("print('hello')")

        result = analyze_wolfram(tmp_path)

        # Should return empty but not skipped
        assert len(result.symbols) == 0
        assert len(result.edges) == 0

    def test_analyze_wolfram_returns_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Analyzer returns skipped result when tree-sitter-wolfram not available."""
        from hypergumbo_lang_extended1 import wolfram as wolfram_module

        # Create a Wolfram file
        make_wolfram_file(tmp_path, "Example.wl", "x = 42")

        with patch.object(wolfram_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="wolfram analysis skipped"):
                result = wolfram_module.analyze_wolfram(tmp_path)

        assert result.skipped is True
        assert "wolfram" in result.skip_reason
        assert len(result.symbols) == 0
        assert len(result.edges) == 0


class TestWolframSignatureExtraction:
    """Tests for Wolfram function signature extraction."""

    def test_function_with_pattern_args(self, tmp_path: Path) -> None:
        """Extract signature from function with pattern arguments."""
        make_wolfram_file(tmp_path, "Example.wl", "f[x_, y_] := x + y")
        result = analyze_wolfram(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "f"]
        assert len(funcs) == 1
        assert funcs[0].signature is not None
        # Signature should contain the pattern arguments
        assert "x_" in funcs[0].signature or "[" in funcs[0].signature

    def test_function_single_arg(self, tmp_path: Path) -> None:
        """Extract signature from function with single argument."""
        make_wolfram_file(tmp_path, "Example.wl", "double[x_] := 2*x")
        result = analyze_wolfram(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "double"]
        assert len(funcs) == 1
        assert funcs[0].signature is not None


class TestFindWolframFilesDisambiguation:
    """Tests for .m file disambiguation in find_wolfram_files."""

    def test_includes_wolfram_dot_m_files(self, tmp_path: Path) -> None:
        """Should include .m files that contain Wolfram syntax."""
        make_wolfram_file(tmp_path, "math.m", "f[x_] := x^2\n")
        files = list(find_wolfram_files(tmp_path))
        assert any(f.name == "math.m" for f in files)

    def test_excludes_matlab_dot_m_files(self, tmp_path: Path) -> None:
        """Should not include .m files that contain MATLAB syntax."""
        make_wolfram_file(tmp_path, "func.m", "function y = func(x)\n    y = x * 2;\nend\n")
        files = list(find_wolfram_files(tmp_path))
        assert not any(f.name == "func.m" for f in files)

    def test_excludes_objc_dot_m_files(self, tmp_path: Path) -> None:
        """Should not include .m files that contain Objective-C syntax."""
        make_wolfram_file(tmp_path, "AppDelegate.m",
                          '#import "AppDelegate.h"\n@implementation AppDelegate\n@end\n')
        files = list(find_wolfram_files(tmp_path))
        assert not any(f.name == "AppDelegate.m" for f in files)

    def test_always_includes_wl_files(self, tmp_path: Path) -> None:
        """Should always include .wl files regardless of content."""
        make_wolfram_file(tmp_path, "Package.wl", "x = 42\n")
        files = list(find_wolfram_files(tmp_path))
        assert any(f.name == "Package.wl" for f in files)


class TestWolframCyclomaticComplexity:
    """INV-loguk slice C: callable wolfram symbols carry non-null CC + LOC.
    Real-grammar verification (degenerate grammar: CC from &&/|| only (base 1 otherwise))."""

    def test_branchy_callables_have_expected_cc(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.wolfram import analyze_wolfram
        (tmp_path / 'c.wl').write_text('classify[x_] := Module[{r},\n  If[x > 0 && x < 10, r = 1, If[x >= 10 || x == -1, r = 2, r = 3]];\n  r\n]\nsimple[y_] := y + 1\ngv = 42\n')
        result = analyze_wolfram(tmp_path)
        assert not result.skipped
        by = {s.name: s for s in result.symbols if s.kind in ('function',)}
        m = by.get('classify') or next(s for n, s in by.items() if n.split('.')[-1] == 'classify' or n.endswith('classify'))
        assert m.cyclomatic_complexity == 3, m.cyclomatic_complexity
        assert m.line_span is not None
        m = by.get('simple') or next(s for n, s in by.items() if n.split('.')[-1] == 'simple' or n.endswith('simple'))
        assert m.cyclomatic_complexity == 1, m.cyclomatic_complexity
        assert m.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.wolfram import analyze_wolfram
        (tmp_path / 'c.wl').write_text('classify[x_] := Module[{r},\n  If[x > 0 && x < 10, r = 1, If[x >= 10 || x == -1, r = 2, r = 3]];\n  r\n]\nsimple[y_] := y + 1\ngv = 42\n')
        result = analyze_wolfram(tmp_path)
        callables = [s for s in result.symbols if s.kind in ('function',)]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ('function',):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestWolframDefinitionsAreNotCalls:
    """INV-kafir: the left-hand side of ``f[x_] := ...`` is a ``call`` node in
    the grammar, but a definition is not a call; and a call is anchored on
    the definition whose body contains it, else on the file."""

    def test_definition_heads_emit_no_call_edge(self, tmp_path: Path) -> None:
        make_wolfram_file(tmp_path, "Defs.wl", "f[x_] := x + 1\nh[z_] := z\nq[x_] = x\n")

        result = analyze_wolfram(tmp_path)

        assert {s.name for s in result.symbols if s.kind == "function"} == {"f", "h", "q"}
        assert [e for e in result.edges if e.edge_type == "calls"] == []

    def test_pattern_calls_inside_a_definition_head_are_not_calls(self, tmp_path: Path) -> None:
        make_wolfram_file(tmp_path, "Pat.wl", "f[g[x_]] := Sin[x]\n")

        result = analyze_wolfram(tmp_path)

        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert [e.dst.split(":")[3] for e in calls] == ["Sin"]

    def test_call_in_a_body_is_anchored_on_the_definition(self, tmp_path: Path) -> None:
        make_wolfram_file(tmp_path, "Body.wl", "g[x_] := Sin[x]\n")

        result = analyze_wolfram(tmp_path)

        by_id = {s.id: s for s in result.symbols}
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1
        assert (by_id[calls[0].src].kind, by_id[calls[0].src].name) == ("function", "g")
        assert calls[0].dst == "wolfram:builtin:0-0:Sin:function"

    def test_top_level_call_is_anchored_on_the_file(self, tmp_path: Path) -> None:
        make_wolfram_file(tmp_path, "Top.wl", "data = Map[f, myList]\n")

        result = analyze_wolfram(tmp_path)

        by_id = {s.id: s for s in result.symbols}
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1
        assert by_id[calls[0].src].kind == "file"

    def test_same_callee_from_two_definitions_is_two_edges(self, tmp_path: Path) -> None:
        make_wolfram_file(tmp_path, "Two.wl", "a[x_] := Sin[x]\nb[x_] := Sin[x]\n")

        result = analyze_wolfram(tmp_path)

        by_id = {s.id: s for s in result.symbols}
        srcs = sorted(by_id[e.src].name for e in result.edges if e.edge_type == "calls")
        assert srcs == ["a", "b"]


class TestWolframDotMFilesAreAnalyzed:
    """INV-kafir: a ``.m`` file ``classify_dot_m_file`` labels Wolfram is
    analyzed; a MATLAB or Objective-C ``.m`` is left to its own analyzer."""

    def test_wolfram_classified_dot_m_file_yields_symbols(self, tmp_path: Path) -> None:
        make_wolfram_file(tmp_path, "math.m", "square[x_] := x^2\n")
        make_wolfram_file(tmp_path, "func.m", "function y = func(x)\n    y = x * 2;\nend\n")

        result = analyze_wolfram(tmp_path)

        functions = {(s.path, s.name) for s in result.symbols if s.kind == "function"}
        assert functions == {("math.m", "square")}
        assert not any(s.path == "func.m" for s in result.symbols)

    def test_call_to_a_project_definition_resolves_to_it(self, tmp_path: Path) -> None:
        make_wolfram_file(tmp_path, "Res.wl", "helper[x_] := x\nmain[x_] := helper[x]\n")

        result = analyze_wolfram(tmp_path)

        by_id = {s.id: s for s in result.symbols}
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert [(by_id[e.src].name, by_id[e.dst].name) for e in calls] == [("main", "helper")]


class TestWolframResolvedBy:
    """``meta["resolved_by"]`` on the resolver's hit, none on a builtin (audit 0030)."""

    def test_resolver_hit_is_name_and_builtin_has_none(self, tmp_path: Path) -> None:
        make_wolfram_file(tmp_path, "Body.wl", "f[x_] := x + 1\ng[x_] := f[Sin[x]]\n")
        result = analyze_wolfram(tmp_path)
        calls = {e.dst.split(":")[-2]: e for e in result.edges if e.edge_type == "calls"}
        assert calls["f"].resolved_by == "name"
        assert calls["Sin"].resolved_by is None


class TestWolframShapeId:
    """A function carries the shape of its whole assignment, right-hand side
    included; a variable carries none (WI-gifak)."""

    def test_functions_carry_a_body_shape(self, tmp_path: Path) -> None:
        (tmp_path / "s.wl").write_text(
            "one[a_] := If[a > 1, 1, 2]\n"
            "two[b_] := If[b > 3, 3, 4]\n"
            "three[c_] := Module[{t = c}, While[t > 0, t--]; t]\n"
            "four := 5\n"
            "x = 6\n"
        )
        result = analyze_wolfram(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        # Reach.
        assert {"one", "two", "three", "four", "x"} <= set(by_name)
        assert by_name["one"].shape_id and by_name["one"].shape_id == by_name["two"].shape_id
        assert by_name["three"].shape_id and by_name["three"].shape_id != by_name["one"].shape_id
        # A delayed value is a function: its right-hand side is its body.
        assert by_name["four"].kind == "function" and by_name["four"].shape_id
        assert by_name["x"].kind == "variable" and by_name["x"].shape_id is None

    def test_a_control_flow_head_is_part_of_the_shape(self, tmp_path: Path) -> None:
        """``If[...]`` and ``Max[...]`` with the same arguments are one
        ``call`` skeleton to a walker that drops text; the control-flow heads
        are kept as keywords, so they differ while two ``If`` clones still
        share one shape."""
        (tmp_path / "k.wl").write_text(
            "one[a_] := If[a > 1, 2, 3]\n"
            "two[b_] := If[b > 4, 5, 6]\n"
            "other[c_] := Max[c > 1, 2, 3]\n"
            "loop[d_] := While[d > 1, d--]\n"
            "call[e_] := Print[e > 1, e--]\n"
        )
        result = analyze_wolfram(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        assert {"one", "two", "other", "loop", "call"} <= set(by_name)  # reach
        assert by_name["one"].shape_id and by_name["one"].shape_id == by_name["two"].shape_id
        assert by_name["other"].shape_id and by_name["other"].shape_id != by_name["one"].shape_id
        assert by_name["loop"].shape_id and by_name["loop"].shape_id != by_name["call"].shape_id

    def test_a_name_spelled_like_a_keyword_is_still_a_name(self, tmp_path: Path) -> None:
        """A keyword's text counts only as a call's head: a parameter or a
        local spelled ``Return`` is an ordinary name, so the definition has the
        shape of the same definition written with ``x``."""
        (tmp_path / "n.wl").write_text(
            "kw[Return_] := Module[{Break = Return}, If[Break > 1, Break, 0]]\n"
            "plain[x_] := Module[{y = x}, If[y > 1, y, 0]]\n"
        )
        result = analyze_wolfram(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        assert {"kw", "plain"} <= set(by_name)  # reach
        assert by_name["kw"].shape_id and by_name["kw"].shape_id == by_name["plain"].shape_id
