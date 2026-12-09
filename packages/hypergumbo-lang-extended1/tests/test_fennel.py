# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Fennel analyzer.

Tests for the tree-sitter-based Fennel analyzer, verifying symbol extraction,
edge detection, and graceful degradation when tree-sitter is unavailable.
"""
import pytest
from pathlib import Path
from unittest.mock import patch

from hypergumbo_lang_extended1.fennel import (
    analyze_fennel,
    find_fennel_files,
    is_fennel_tree_sitter_available,
    PASS_ID,
)


@pytest.fixture
def fennel_repo(tmp_path: Path) -> Path:
    """Create a minimal Fennel project for testing."""
    # Main file with functions
    (tmp_path / "main.fnl").write_text(
        ''';; Main file

(fn factorial [n]
  (if (<= n 1)
    1
    (* n (factorial (- n 1)))))

(fn add [a b]
  (+ a b))

(fn helper [x]
  (add x 1))

(fn main []
  (print (factorial 5))
  (helper 10))
'''
    )

    # Utils file with variables
    (tmp_path / "utils.fnl").write_text(
        ''';; Utility functions

(local greeting "Hello, World!")

(local pi 3.14159)

(fn greet [name]
  (print name))

(fn double [x]
  (+ x x))
'''
    )

    return tmp_path


class TestFindFennelFiles:
    """Tests for finding Fennel files."""

    def test_finds_fennel_files(self, fennel_repo: Path) -> None:
        """Should find all .fnl files recursively."""
        files = list(find_fennel_files(fennel_repo))
        assert len(files) == 2
        names = {f.name for f in files}
        assert "main.fnl" in names
        assert "utils.fnl" in names

    def test_empty_directory(self, tmp_path: Path) -> None:
        """Should return empty iterator for directory with no Fennel files."""
        files = list(find_fennel_files(tmp_path))
        assert files == []


class TestIsFennelTreeSitterAvailable:
    """Tests for tree-sitter availability check."""

    def test_returns_true_when_available(self) -> None:
        """Should return True when tree-sitter-language-pack is installed."""
        assert is_fennel_tree_sitter_available() is True

    def test_returns_false_when_unavailable(self) -> None:
        """Should return False when tree-sitter-language-pack is not installed."""
        import hypergumbo_lang_extended1.fennel as fennel_module
        with patch.object(fennel_module._analyzer, "_check_grammar_available", return_value=False):
            assert fennel_module.is_fennel_tree_sitter_available() is False


class TestAnalyzeFennel:
    """Tests for the Fennel analyzer."""

    def test_skips_when_unavailable(self, fennel_repo: Path) -> None:
        """Should skip analysis and warn when tree-sitter is unavailable."""
        import hypergumbo_lang_extended1.fennel as fennel_module

        with patch.object(fennel_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="fennel analysis skipped"):
                result = fennel_module.analyze_fennel(fennel_repo)

        assert result.skipped is True
        assert result.symbols == []
        assert result.edges == []

    def test_extracts_functions(self, fennel_repo: Path) -> None:
        """Should extract function definitions."""
        result = analyze_fennel(fennel_repo)

        assert not result.skipped
        assert result.symbols

        funcs = [s for s in result.symbols if s.kind == "function"]
        func_names = {s.name for s in funcs}

        assert "factorial" in func_names
        assert "add" in func_names
        assert "helper" in func_names
        assert "main" in func_names
        assert "greet" in func_names
        assert "double" in func_names

    def test_extracts_variables(self, fennel_repo: Path) -> None:
        """Should extract variable definitions."""
        result = analyze_fennel(fennel_repo)

        vars = [s for s in result.symbols if s.kind == "variable"]
        var_names = {s.name for s in vars}

        assert "greeting" in var_names
        assert "pi" in var_names

    def test_function_signatures(self, fennel_repo: Path) -> None:
        """Should include function signatures."""
        result = analyze_fennel(fennel_repo)

        add_fn = next((s for s in result.symbols if s.name == "add" and s.kind == "function"), None)
        assert add_fn is not None
        assert add_fn.signature is not None
        assert "fn" in add_fn.signature
        assert "a" in add_fn.signature
        assert "b" in add_fn.signature

    def test_function_param_count(self, fennel_repo: Path) -> None:
        """Should track parameter count."""
        result = analyze_fennel(fennel_repo)

        add_fn = next((s for s in result.symbols if s.name == "add"), None)
        assert add_fn is not None
        assert add_fn.meta is not None
        assert add_fn.meta.get("param_count") == 2

        factorial = next((s for s in result.symbols if s.name == "factorial"), None)
        assert factorial is not None
        assert factorial.meta is not None
        assert factorial.meta.get("param_count") == 1

        main_fn = next((s for s in result.symbols if s.name == "main"), None)
        assert main_fn is not None
        assert main_fn.meta is not None
        assert main_fn.meta.get("param_count") == 0

    def test_extracts_call_edges(self, fennel_repo: Path) -> None:
        """Should extract call edges between functions."""
        result = analyze_fennel(fennel_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) > 0

        # Check that helper calls add
        helper_calls = [e for e in call_edges if "helper" in e.src]
        callee_names = {e.dst.split(":")[-1] for e in helper_calls}
        assert "add" in callee_names or any("add" in e.dst for e in helper_calls)

    def test_recursive_calls(self, fennel_repo: Path) -> None:
        """Should detect recursive function calls."""
        result = analyze_fennel(fennel_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]

        # factorial calls itself
        factorial_calls = [e for e in call_edges if "factorial" in e.src and "factorial" in e.dst]
        assert len(factorial_calls) >= 1

    def test_pass_id(self, fennel_repo: Path) -> None:
        """Should have correct pass origin."""
        result = analyze_fennel(fennel_repo)

        for sym in result.symbols:
            assert sym.origin == [PASS_ID]

        for edge in result.edges:
            assert edge.origin == [PASS_ID]

    def test_analysis_run_metadata(self, fennel_repo: Path) -> None:
        """Should include analysis run metadata."""
        result = analyze_fennel(fennel_repo)

        assert result.run is not None
        assert result.run.pass_id == PASS_ID
        assert result.run.execution_id.startswith("uuid:")
        assert result.run.duration_ms >= 0

    def test_empty_repo(self, tmp_path: Path) -> None:
        """Should return empty result for repository with no Fennel files."""
        result = analyze_fennel(tmp_path)

        assert not result.skipped
        assert result.symbols == []
        assert result.edges == []
        assert result.run is not None

    def test_stable_ids(self, fennel_repo: Path) -> None:
        """Should generate stable IDs for symbols."""
        result1 = analyze_fennel(fennel_repo)
        result2 = analyze_fennel(fennel_repo)

        ids1 = {s.id for s in result1.symbols}
        ids2 = {s.id for s in result2.symbols}

        assert ids1 == ids2

    def test_span_info(self, fennel_repo: Path) -> None:
        """Should include accurate span information."""
        result = analyze_fennel(fennel_repo)

        for sym in result.symbols:
            assert sym.span is not None
            assert sym.path is not None
            assert sym.span.start_line > 0
            assert sym.span.end_line >= sym.span.start_line


class TestUnresolvedCalls:
    """Tests for handling unresolved function calls."""

    def test_unresolved_call_target(self, tmp_path: Path) -> None:
        """Should handle calls to undefined functions."""
        (tmp_path / "main.fnl").write_text(
            '''(fn main []
  (unknown-function 42))
'''
        )

        result = analyze_fennel(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) == 1

        # Should have lower confidence for unresolved target
        assert call_edges[0].confidence == 0.50
        assert ":unresolved" in call_edges[0].dst
        assert "unknown-function" in call_edges[0].dst


_KIND_SLOT_SOURCE = """\
(fn greet [name]
  (print name))

(local limit 5)

(fn main []
  (greet "a"))
"""


def _kind_slot_result(tmp_path: Path):
    (tmp_path / "app.fnl").write_text(_KIND_SLOT_SOURCE)
    return analyze_fennel(tmp_path)


def test_the_fennel_id_fixture_reaches_every_kind(tmp_path: Path) -> None:
    result = _kind_slot_result(tmp_path)
    got = sorted((s.kind, s.name) for s in result.symbols)
    assert got == [('function', 'greet'), ('function', 'main'), ('variable', 'limit')], got


def test_every_fennel_node_id_names_its_symbols_own_kind(tmp_path: Path) -> None:
    """ADR-0036 Ruling 2: the last slot of a node id IS ``Symbol.kind``.
    The ids said ``fn`` and ``var``, words no symbol kind has: two
    validator errors per symbol."""
    result = _kind_slot_result(tmp_path)
    wrong = [(s.id, s.kind) for s in result.symbols if s.id.rsplit(":", 1)[1] != s.kind]
    assert wrong == []


def test_a_fennel_calls_edge_starts_and_ends_on_a_symbol(tmp_path: Path) -> None:
    """The analyzer builds the edge's source id a second time, from the
    enclosing declaration. It must be the id the Symbol carries, or the edge
    starts on no node."""
    result = _kind_slot_result(tmp_path)
    ids = {s.id for s in result.symbols}
    edges = [e for e in result.edges if e.edge_type == "calls"]
    assert edges
    assert [e.src for e in edges if e.src not in ids] == []
    assert any(e.dst in ids for e in edges)


class TestFennelResolvedBy:
    """``meta["resolved_by"]`` on a resolved call (audit 0030)."""

    def test_call_found_in_run_registry_is_name(self, tmp_path: Path) -> None:
        (tmp_path / "util.fnl").write_text("(fn helper [x]\n  (+ x 1))\n")
        (tmp_path / "main.fnl").write_text("(fn main []\n  (helper 2))\n")
        result = analyze_fennel(tmp_path)
        calls = [e for e in result.edges if e.edge_type == "calls" and e.is_resolved]
        assert len(calls) == 1
        assert "helper" in calls[0].dst
        assert calls[0].resolved_by == "name"

    def test_a_name_two_files_declare_is_unresolved(self, tmp_path: Path) -> None:
        """Nothing chooses between two declarations: the call is a refused
        tie, an unresolved edge, never the one registered last (ADR-0064)."""
        (tmp_path / "a.fnl").write_text("(fn helper [x]\n  1)\n")
        (tmp_path / "b.fnl").write_text("(fn helper [x]\n  2)\n")
        (tmp_path / "main.fnl").write_text("(fn main []\n  (helper 2))\n")
        result = analyze_fennel(tmp_path)
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1
        assert not calls[0].is_resolved
        assert ":unresolved" in calls[0].dst

    def test_the_callers_own_declaration_binds_as_same_file(self, tmp_path: Path) -> None:
        (tmp_path / "a.fnl").write_text("(fn helper [x]\n  1)\n")
        (tmp_path / "main.fnl").write_text("(fn helper [x]\n  2)\n\n(fn main []\n  (helper 2))\n")
        result = analyze_fennel(tmp_path)
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1
        own = next(s for s in result.symbols if s.name == "helper" and s.path == "main.fnl")
        assert calls[0].dst == own.id
        assert calls[0].resolved_by == "same_file"
