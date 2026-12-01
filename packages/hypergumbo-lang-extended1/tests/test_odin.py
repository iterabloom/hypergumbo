# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Odin analyzer.

Tests for the tree-sitter-based Odin analyzer, verifying symbol extraction,
edge detection, and graceful degradation when tree-sitter is unavailable.
"""
import pytest
from pathlib import Path
from unittest.mock import patch

from hypergumbo_lang_extended1.odin import (
    analyze_odin,
    find_odin_files,
    is_odin_tree_sitter_available,
    PASS_ID,
)


@pytest.fixture
def odin_repo(tmp_path: Path) -> Path:
    """Create a minimal Odin repository for testing."""
    src = tmp_path / "src"
    src.mkdir()

    # Main file
    (src / "main.odin").write_text(
        '''package main

import "core:fmt"
import "core:math"

helper :: proc() -> int {
    return 42
}

main :: proc() {
    fmt.println("Hello, Odin!")
    result := helper()
    _ = result
}

greet :: proc(name: string) -> string {
    return fmt.tprintf("Hello, %s!", name)
}
'''
    )

    # Math module
    (src / "math_utils.odin").write_text(
        '''package main

import "core:math"

Point :: struct {
    x: f32,
    y: f32,
}

Vector :: struct {
    dx: f32,
    dy: f32,
    dz: f32,
}

Direction :: enum {
    North,
    South,
    East,
    West,
}

Result :: union {
    success: int,
    error: string,
}

calculate :: proc(a, b: int) -> int {
    return add(a, b)
}

add :: proc(a, b: int) -> int {
    return a + b
}

multiply :: proc(a, b: int) -> int {
    return a * b
}
'''
    )

    return tmp_path


class TestFindOdinFiles:
    """Tests for finding Odin files."""

    def test_finds_odin_files(self, odin_repo: Path) -> None:
        """Should find all .odin files recursively."""
        files = list(find_odin_files(odin_repo))
        assert len(files) == 2
        names = {f.name for f in files}
        assert "main.odin" in names
        assert "math_utils.odin" in names

    def test_empty_directory(self, tmp_path: Path) -> None:
        """Should return empty iterator for directory with no Odin files."""
        files = list(find_odin_files(tmp_path))
        assert files == []


class TestIsOdinTreeSitterAvailable:
    """Tests for tree-sitter availability check."""

    def test_returns_true_when_available(self) -> None:
        """Should return True when both tree-sitter and tree-sitter-odin are installed."""
        # This test runs in CI where the dependency is installed
        assert is_odin_tree_sitter_available() is True

    def test_returns_false_when_unavailable(self) -> None:
        """Should return False when grammar is not available."""
        import hypergumbo_lang_extended1.odin as odin_module
        with patch.object(odin_module._analyzer, "_check_grammar_available", return_value=False):
            assert odin_module.is_odin_tree_sitter_available() is False


class TestAnalyzeOdin:
    """Tests for the Odin analyzer."""

    def test_skips_when_unavailable(self, odin_repo: Path) -> None:
        """Should skip analysis and warn when tree-sitter-odin is unavailable."""
        import hypergumbo_lang_extended1.odin as odin_module

        with patch.object(odin_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="odin analysis skipped"):
                result = odin_module.analyze_odin(odin_repo)

        assert result.skipped is True
        assert "not available" in result.skip_reason
        assert result.symbols == []
        assert result.edges == []

    def test_extracts_procedures(self, odin_repo: Path) -> None:
        """Should extract procedure declarations."""
        result = analyze_odin(odin_repo)

        assert not result.skipped
        assert result.symbols

        # Find all procedures
        procs = [s for s in result.symbols if s.kind == "function"]
        proc_names = {s.name for s in procs}

        assert "main" in proc_names
        assert "helper" in proc_names
        assert "greet" in proc_names
        assert "calculate" in proc_names
        assert "add" in proc_names
        assert "multiply" in proc_names

    def test_extracts_structs(self, odin_repo: Path) -> None:
        """Should extract struct declarations."""
        result = analyze_odin(odin_repo)

        # A struct is kind ``struct`` (WI-lilab: it was ``class``).
        structs = [s for s in result.symbols if s.kind == "struct"]
        struct_names = {s.name for s in structs}

        assert "Point" in struct_names
        assert "Vector" in struct_names
        assert "Result" not in struct_names
        assert not [s for s in result.symbols if s.kind == "class"]

    def test_extracts_enums(self, odin_repo: Path) -> None:
        """Should extract enum declarations."""
        result = analyze_odin(odin_repo)

        enums = [s for s in result.symbols if s.kind == "enum"]
        enum_names = {s.name for s in enums}

        assert "Direction" in enum_names

    def test_extracts_unions(self, odin_repo: Path) -> None:
        """Should extract union declarations."""
        result = analyze_odin(odin_repo)

        # A union is kind ``union`` (WI-lilab: it was ``class``).
        unions = [s for s in result.symbols if s.kind == "union"]
        union_names = {s.name for s in unions}

        assert "Result" in union_names
        assert "Point" not in union_names
        assert all((s.meta or {}).get("is_union") for s in unions)

    def test_extracts_imports(self, odin_repo: Path) -> None:
        """Should extract import edges."""
        result = analyze_odin(odin_repo)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        import_targets = {e.dst for e in import_edges}

        assert any("core:fmt" in t for t in import_targets)
        assert any("core:math" in t for t in import_targets)

    def test_extracts_call_edges(self, odin_repo: Path) -> None:
        """Should extract call edges between procedures."""
        result = analyze_odin(odin_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) > 0

        # Check that main calls helper
        main_calls = [e for e in call_edges if "main" in e.src]
        callee_names = {e.dst.split(":")[-1] for e in main_calls}
        assert "helper" in callee_names or any("helper" in e.dst for e in main_calls)

    def test_symbol_metadata(self, odin_repo: Path) -> None:
        """Should include signature in procedure."""
        result = analyze_odin(odin_repo)

        # Find the add procedure
        add_proc = next((s for s in result.symbols if s.name == "add"), None)
        assert add_proc is not None
        assert add_proc.signature is not None

    def test_pass_id(self, odin_repo: Path) -> None:
        """Should have correct pass origin."""
        result = analyze_odin(odin_repo)

        for sym in result.symbols:
            assert sym.origin == [PASS_ID]

        for edge in result.edges:
            assert edge.origin == [PASS_ID]

    def test_analysis_run_metadata(self, odin_repo: Path) -> None:
        """Should include analysis run metadata."""
        result = analyze_odin(odin_repo)

        assert result.run is not None
        assert result.run.pass_id == PASS_ID
        assert result.run.execution_id.startswith("uuid:")
        assert result.run.duration_ms >= 0

    def test_empty_repo(self, tmp_path: Path) -> None:
        """Should return empty result for repository with no Odin files."""
        result = analyze_odin(tmp_path)

        assert not result.skipped
        assert result.symbols == []
        assert result.edges == []
        assert result.run is not None

    def test_stable_ids(self, odin_repo: Path) -> None:
        """Should generate stable IDs for symbols."""
        result1 = analyze_odin(odin_repo)
        result2 = analyze_odin(odin_repo)

        ids1 = {s.id for s in result1.symbols}
        ids2 = {s.id for s in result2.symbols}

        assert ids1 == ids2

    def test_span_info(self, odin_repo: Path) -> None:
        """Should include accurate span information."""
        result = analyze_odin(odin_repo)

        for sym in result.symbols:
            assert sym.span is not None
            assert sym.path is not None
            assert sym.span.start_line > 0
            assert sym.span.end_line >= sym.span.start_line

    def test_struct_field_count(self, odin_repo: Path) -> None:
        """Should count struct fields."""
        result = analyze_odin(odin_repo)

        point = next((s for s in result.symbols if s.name == "Point"), None)
        assert point is not None
        assert point.meta is not None
        assert point.meta.get("field_count") == 2

        vector = next((s for s in result.symbols if s.name == "Vector"), None)
        assert vector is not None
        assert vector.meta is not None
        assert vector.meta.get("field_count") == 3


class TestOdinCyclomaticComplexity:
    """INV-loguk slice C: callable Odin symbols carry non-null CC + LOC.
    Real-grammar verification (if/else_if_clause/for/switch_case + &&/||)."""

    def test_branchy_proc_has_cc_and_loc(self, tmp_path: Path) -> None:
        (tmp_path / "f.odin").write_text("""package main

branchy :: proc(x: int) -> int {
    total := 0
    if x > 0 && x < 10 {
        total = 1
    } else if x < 0 {
        total = 2
    }
    for i := 0; i < x; i += 1 {
        total += i
    }
    switch x {
    case 1:
        total = 100
    case:
        total = 200
    }
    return total
}
""")
        result = analyze_odin(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "branchy")
        # base 1 + if + else_if_clause + && + for + 2 switch_case = 7
        assert fn.cyclomatic_complexity == 7
        assert fn.line_span is not None and fn.line_span >= 4

    def test_straight_line_proc_cc_is_one(self, tmp_path: Path) -> None:
        (tmp_path / "g.odin").write_text("package main\n\nsimple :: proc() {\n}\n")
        result = analyze_odin(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "simple")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path: Path) -> None:
        (tmp_path / "m.odin").write_text("""package main

Point :: struct {
    x: int,
    y: int,
}

f :: proc(x: int) -> int {
    if x > 0 {
        return 1
    }
    return 0
}
""")
        result = analyze_odin(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert funcs
        for s in funcs:
            assert s.cyclomatic_complexity is not None, s.name
            assert s.line_span is not None, s.name
        for s in result.symbols:
            if s.kind != "function":
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestOdinMemberCallEmitsOneEdge:
    """INV-ridat: ``obj.method(args)`` is one call. The grammar nests the
    ``call_expression`` inside the ``member_expression``, and both handlers
    used to fire, so ``fmt.println(..)`` yielded ``fmt.println`` AND a
    spurious bare ``println``."""

    def test_qualified_call_yields_a_single_edge(self, tmp_path: Path) -> None:
        (tmp_path / "m.odin").write_text(
            'package main\n\nimport "core:fmt"\n\n'
            'main :: proc() {\n    fmt.println("hi")\n}\n'
        )

        result = analyze_odin(tmp_path)

        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1, [e.dst for e in calls]
        assert "fmt.println" in calls[0].dst

    def test_plain_call_still_resolves(self, tmp_path: Path) -> None:
        (tmp_path / "p.odin").write_text(
            "package main\n\nhelper :: proc() {}\n\n"
            "main :: proc() {\n    helper()\n}\n"
        )

        result = analyze_odin(tmp_path)

        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1
        assert calls[0].dst.endswith(":helper:function") or ":helper:" in calls[0].dst

    def test_plain_call_to_an_unknown_procedure_is_an_unresolved_edge(self, tmp_path: Path) -> None:
        (tmp_path / "u.odin").write_text(
            "package main\n\nmain :: proc() {\n    nothere()\n}\n"
        )

        result = analyze_odin(tmp_path)

        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert [e.dst for e in calls] == ["odin:external:0-0:nothere:unresolved"]


_KIND_SLOT_SOURCE = """\
package main

Point :: struct {
    x: int,
}

Color :: enum {
    Red,
}

Value :: union {
    int,
    f32,
}

helper :: proc(x: int) -> int {
    return x + 1
}

main :: proc() {
    helper(1)
}
"""


def _kind_slot_result(tmp_path: Path):
    (tmp_path / "app.odin").write_text(_KIND_SLOT_SOURCE)
    return analyze_odin(tmp_path)


def test_the_odin_id_fixture_reaches_every_kind(tmp_path: Path) -> None:
    result = _kind_slot_result(tmp_path)
    got = sorted((s.kind, s.name) for s in result.symbols)
    assert got == [('enum', 'Color'), ('function', 'helper'), ('function', 'main'), ('struct', 'Point'), ('union', 'Value')], got


def test_every_odin_node_id_names_its_symbols_own_kind(tmp_path: Path) -> None:
    """ADR-0036 Ruling 2: the last slot of a node id IS ``Symbol.kind``.
    The ids said ``proc`` on a function, and ``struct`` and ``union`` on the
    ``class`` each is emitted as."""
    result = _kind_slot_result(tmp_path)
    wrong = [(s.id, s.kind) for s in result.symbols if s.id.rsplit(":", 1)[1] != s.kind]
    assert wrong == []


def test_a_odin_calls_edge_starts_and_ends_on_a_symbol(tmp_path: Path) -> None:
    """The analyzer builds the edge's source id a second time, from the
    enclosing declaration. It must be the id the Symbol carries, or the edge
    starts on no node."""
    result = _kind_slot_result(tmp_path)
    ids = {s.id for s in result.symbols}
    edges = [e for e in result.edges if e.edge_type == "calls"]
    assert edges
    assert [e.src for e in edges if e.src not in ids] == []
    assert any(e.dst in ids for e in edges)


class TestOdinResolvedBy:
    """``meta["resolved_by"]`` on a resolved call (audit 0030)."""

    def test_call_found_in_run_registry_is_name(self, tmp_path: Path) -> None:
        (tmp_path / "main.odin").write_text("""package main

helper :: proc() {
}

main :: proc() {
    helper()
}
""")
        result = analyze_odin(tmp_path)
        calls = [e for e in result.edges if e.edge_type == "calls" and e.is_resolved]
        assert len(calls) == 1
        assert "helper" in calls[0].dst
        assert calls[0].resolved_by == "name"

    def test_a_name_two_files_declare_is_unresolved(self, tmp_path: Path) -> None:
        """Nothing chooses between two declarations: the call is a refused
        tie, an unresolved edge, never the one registered last (ADR-0064)."""
        for pkg, n in (("a", 1), ("b", 2)):
            (tmp_path / pkg).mkdir()
            (tmp_path / pkg / f"{pkg}.odin").write_text(
                f"package {pkg}\n\nhelper :: proc() -> int {{\n\treturn {n}\n}}\n",
            )
        (tmp_path / "main.odin").write_text("package main\n\nmain :: proc() {\n\thelper()\n}\n")
        result = analyze_odin(tmp_path)
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1
        assert not calls[0].is_resolved
        assert ":unresolved" in calls[0].dst

    def test_the_callers_own_declaration_binds_as_same_file(self, tmp_path: Path) -> None:
        (tmp_path / "a").mkdir()
        (tmp_path / "a" / "a.odin").write_text("package a\n\nhelper :: proc() -> int {\n\treturn 1\n}\n")
        (tmp_path / "main.odin").write_text(
            "package main\n\nhelper :: proc() -> int {\n\treturn 2\n}\n\nmain :: proc() {\n\thelper()\n}\n",
        )
        result = analyze_odin(tmp_path)
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1
        own = next(s for s in result.symbols if s.name == "helper" and s.path == "main.odin")
        assert calls[0].dst == own.id
        assert calls[0].resolved_by == "same_file"
