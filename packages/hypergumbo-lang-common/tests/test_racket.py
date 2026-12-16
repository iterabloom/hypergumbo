# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Racket analyzer.

Tests for the tree-sitter-based Racket analyzer, verifying symbol extraction,
edge detection, and graceful degradation when tree-sitter is unavailable.
"""
import pytest
from pathlib import Path
from unittest.mock import patch

from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_lang_common.racket import (
    analyze_racket,
    find_racket_files,
    is_racket_tree_sitter_available,
    PASS_ID,
)


@pytest.fixture
def racket_repo(tmp_path: Path) -> Path:
    """Create a minimal Racket project for testing."""
    # Main file with functions
    (tmp_path / "main.rkt").write_text(
        '''#lang racket

(define (factorial n)
  (if (<= n 1)
      1
      (* n (factorial (- n 1)))))

(define (add a b)
  (+ a b))

(define (helper x)
  (add x 1))

(define (main)
  (displayln (factorial 5))
  (helper 10))
'''
    )

    # Utils file with variables and structs
    (tmp_path / "utils.rkt").write_text(
        '''#lang racket

(define greeting "Hello, World!")

(define pi 3.14159)

(struct point (x y))

(struct user (name age email))

(define (greet name)
  (displayln name))

(define (double x)
  (+ x x))
'''
    )

    return tmp_path


class TestFindRacketFiles:
    """Tests for finding Racket files."""

    def test_finds_racket_files(self, racket_repo: Path) -> None:
        """Should find all .rkt files recursively."""
        files = list(find_racket_files(racket_repo))
        assert len(files) == 2
        names = {f.name for f in files}
        assert "main.rkt" in names
        assert "utils.rkt" in names

    def test_empty_directory(self, tmp_path: Path) -> None:
        """Should return empty iterator for directory with no Racket files."""
        files = list(find_racket_files(tmp_path))
        assert files == []


class TestIsRacketTreeSitterAvailable:
    """Tests for tree-sitter availability check."""

    def test_returns_true_when_available(self) -> None:
        """Should return True when tree-sitter-language-pack is installed."""
        assert is_racket_tree_sitter_available() is True

    def test_returns_false_when_unavailable(self) -> None:
        """Should return False when tree-sitter-language-pack is not installed."""
        import hypergumbo_lang_common.racket as racket_module
        with patch.object(racket_module._analyzer, "_check_grammar_available", return_value=False):
            assert racket_module.is_racket_tree_sitter_available() is False


class TestAnalyzeRacket:
    """Tests for the Racket analyzer."""

    def test_skips_when_unavailable(self, racket_repo: Path) -> None:
        """Should skip analysis and warn when tree-sitter is unavailable."""
        import hypergumbo_lang_common.racket as racket_module

        with patch.object(racket_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="racket analysis skipped"):
                result = racket_module.analyze_racket(racket_repo)

        assert result.skipped is True
        assert "not available" in result.skip_reason
        assert result.symbols == []
        assert result.edges == []

    def test_extracts_functions(self, racket_repo: Path) -> None:
        """Should extract function definitions."""
        result = analyze_racket(racket_repo)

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

    def test_extracts_variables(self, racket_repo: Path) -> None:
        """Should extract variable definitions."""
        result = analyze_racket(racket_repo)

        vars = [s for s in result.symbols if s.kind == "variable"]
        var_names = {s.name for s in vars}

        assert "greeting" in var_names
        assert "pi" in var_names

    def test_extracts_structs(self, racket_repo: Path) -> None:
        """Should extract struct definitions."""
        result = analyze_racket(racket_repo)

        structs = [s for s in result.symbols if s.kind == "class"]
        struct_names = {s.name for s in structs}

        assert "point" in struct_names
        assert "user" in struct_names

    def test_struct_field_count(self, racket_repo: Path) -> None:
        """Should track struct field count."""
        result = analyze_racket(racket_repo)

        point = next((s for s in result.symbols if s.name == "point"), None)
        assert point is not None
        assert point.meta is not None
        assert point.meta.get("field_count") == 2  # x, y

        user = next((s for s in result.symbols if s.name == "user"), None)
        assert user is not None
        assert user.meta is not None
        assert user.meta.get("field_count") == 3  # name, age, email
        assert "name" in user.meta.get("fields", [])

    def test_function_signatures(self, racket_repo: Path) -> None:
        """Should include function signatures."""
        result = analyze_racket(racket_repo)

        add_fn = next((s for s in result.symbols if s.name == "add" and s.kind == "function"), None)
        assert add_fn is not None
        assert add_fn.signature is not None
        assert "define" in add_fn.signature
        assert "a" in add_fn.signature
        assert "b" in add_fn.signature

    def test_function_param_count(self, racket_repo: Path) -> None:
        """Should track parameter count."""
        result = analyze_racket(racket_repo)

        add_fn = next((s for s in result.symbols if s.name == "add"), None)
        assert add_fn is not None
        assert add_fn.meta is not None
        assert add_fn.meta.get("param_count") == 2

        factorial = next((s for s in result.symbols if s.name == "factorial"), None)
        assert factorial is not None
        assert factorial.meta is not None
        assert factorial.meta.get("param_count") == 1

    def test_extracts_call_edges(self, racket_repo: Path) -> None:
        """Should extract call edges between functions."""
        result = analyze_racket(racket_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) > 0

        # Check that helper calls add
        helper_calls = [e for e in call_edges if "helper" in e.src]
        callee_names = {e.dst.split(":")[-1] for e in helper_calls}
        assert "add" in callee_names or any("add" in e.dst for e in helper_calls)

    def test_recursive_calls(self, racket_repo: Path) -> None:
        """Should detect recursive function calls."""
        result = analyze_racket(racket_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]

        # factorial calls itself
        factorial_calls = [e for e in call_edges if "factorial" in e.src and "factorial" in e.dst]
        assert len(factorial_calls) >= 1

    def test_pass_id(self, racket_repo: Path) -> None:
        """Should have correct pass origin."""
        result = analyze_racket(racket_repo)

        for sym in result.symbols:
            assert sym.origin == [PASS_ID]

        for edge in result.edges:
            assert edge.origin == [PASS_ID]

    def test_analysis_run_metadata(self, racket_repo: Path) -> None:
        """Should include analysis run metadata."""
        result = analyze_racket(racket_repo)

        assert result.run is not None
        assert result.run.pass_id == PASS_ID
        assert result.run.execution_id.startswith("uuid:")
        assert result.run.duration_ms >= 0

    def test_empty_repo(self, tmp_path: Path) -> None:
        """Should return empty result for repository with no Racket files."""
        result = analyze_racket(tmp_path)

        assert not result.skipped
        assert result.symbols == []
        assert result.edges == []
        assert result.run is None

    def test_stable_ids(self, racket_repo: Path) -> None:
        """Should generate stable IDs for symbols."""
        result1 = analyze_racket(racket_repo)
        result2 = analyze_racket(racket_repo)

        ids1 = {s.id for s in result1.symbols}
        ids2 = {s.id for s in result2.symbols}

        assert ids1 == ids2

    def test_span_info(self, racket_repo: Path) -> None:
        """Should include accurate span information."""
        result = analyze_racket(racket_repo)

        for sym in result.symbols:
            assert sym.span is not None
            assert sym.path is not None
            assert sym.span.start_line > 0
            assert sym.span.end_line >= sym.span.start_line


class TestUnresolvedCalls:
    """Tests for handling unresolved function calls."""

    def test_unresolved_call_target(self, tmp_path: Path) -> None:
        """Should handle calls to undefined functions."""
        (tmp_path / "main.rkt").write_text(
            '''#lang racket
(define (main)
  (unknown-function 42))
'''
        )

        result = analyze_racket(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) == 1

        # An unresolved target derives the ast_call_direct unresolved base
        # (ADR-0039; ADR-0037).
        assert call_edges[0].is_resolved is False
        assert call_edges[0].confidence == 0.50
        assert call_edges[0].dst == external_target("racket", "unknown-function")[0]


class TestRacketShapeId:
    """A function's ``shape_id`` is hashed from its whole ``define`` form, body
    included, by the shared shape step the extractor calls per file; a struct
    has no body and takes none (spec §6 ``shape_id``, WI-gifak)."""

    def test_clones_share_a_shape_and_another_body_does_not(self, tmp_path: Path) -> None:
        (tmp_path / "shapes.rkt").write_text(
            "#lang racket\n"
            "(define (alpha x) (if (> x 10) 1 2))\n"
            "(define (beta y) (if (> y 20) 3 4))\n"
            "(define (gamma z) (let loop ([n z]) (when (> n 0) (loop (- n 1)))))\n"
            "(define limit 10)\n"
            "(struct point (x y))\n"
        )
        (tmp_path / "other.rkt").write_text(
            "#lang racket\n(define (delta w) (if (> w 30) 5 6))\n"
        )
        result = analyze_racket(tmp_path)
        by_name = {s.name: s for s in result.symbols if s.kind == "function"}
        assert {"alpha", "beta", "gamma", "delta"} <= set(by_name)  # reach
        assert by_name["alpha"].shape_id is not None
        assert by_name["alpha"].shape_id == by_name["beta"].shape_id
        # Each file is stamped: a clone in another file meets them.
        assert by_name["delta"].shape_id == by_name["alpha"].shape_id
        assert by_name["gamma"].shape_id != by_name["alpha"].shape_id
        for kind in ("variable", "class"):
            sym = next(s for s in result.symbols if s.kind == kind)
            assert sym.shape_id is None, kind


def test_racket_shape_keeps_its_control_forms(tmp_path: Path) -> None:
    """An ``if`` form and a ``max`` call of the same arguments are two shapes,
    and so are a ``for/list`` and a ``map`` call (``_RACKET_SHAPE_KEYWORDS``);
    ordinary procedure names are not kept."""
    (tmp_path / "kw.rkt").write_text(
        "#lang racket\n"
        "(define (a x) (if (> x 10) 1 2))\n"
        "(define (b y) (if (> y 20) 3 4))\n"
        "(define (c x) (max (> x 10) 1 2))\n"
        "(define (d x) (min (> x 10) 1 2))\n"
        "(define (e x) (for/list ([i x]) i))\n"
        "(define (f x) (map ([i x]) i))\n"
    )
    by_name = {s.name: s.shape_id for s in analyze_racket(tmp_path).symbols
               if s.kind == "function"}
    assert by_name["a"] is not None  # reach
    assert by_name["a"] == by_name["b"]
    assert by_name["c"] != by_name["a"]
    assert by_name["c"] == by_name["d"]
    assert by_name["e"] != by_name["f"]


def test_racket_shape_ignores_names_and_procedures(tmp_path: Path) -> None:
    """A control word counts only as a list's operator (a parameter named
    ``case`` is a name), and a procedure is not a control word: ``raise``
    and ``error`` calls share a shape."""
    (tmp_path / "names.rkt").write_text(
        "#lang racket\n"
        "(define (p-case case) (+ case 1))\n"
        "(define (p-x x) (+ x 1))\n"
        "(define (r1 x) (raise x))\n"
        "(define (r2 x) (error x))\n"
    )
    by_name = {s.name: s.shape_id for s in analyze_racket(tmp_path).symbols
               if s.kind == "function"}
    assert by_name["p-case"] is not None  # reach
    assert by_name["p-case"] == by_name["p-x"]
    assert by_name["r1"] == by_name["r2"]
