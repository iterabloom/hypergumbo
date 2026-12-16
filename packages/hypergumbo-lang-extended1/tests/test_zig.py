# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Zig analyzer.

Tests for the tree-sitter-based Zig analyzer, verifying symbol extraction,
edge detection, and graceful degradation when tree-sitter is unavailable.
"""
import pytest
from pathlib import Path
from unittest.mock import patch

from hypergumbo_lang_extended1.zig import (
    analyze_zig,
    find_zig_files,
    is_zig_tree_sitter_available,
    PASS_ID,
)


@pytest.fixture
def zig_repo(tmp_path: Path) -> Path:
    """Create a minimal Zig repository for testing."""
    src = tmp_path / "src"
    src.mkdir()

    # Main library file
    (src / "lib.zig").write_text(
        """const std = @import("std");
const math = @import("math.zig");

pub fn main() !void {
    const stdout = std.io.getStdOut().writer();
    const result = math.calculate(5, 3);
    try stdout.print("Result: {}\\n", .{result});
}

fn helperFunction(x: i32) i32 {
    return x * 2;
}

pub const Calculator = struct {
    value: i32,

    pub fn init(val: i32) Calculator {
        return .{ .value = val };
    }

    pub fn add(self: Calculator, other: i32) i32 {
        return self.value + other;
    }

    pub fn compute(self: Calculator) i32 {
        return helperFunction(self.value);
    }
};

test "calculator" {
    const calc = Calculator.init(10);
    try std.testing.expect(calc.add(5) == 15);
}
"""
    )

    # Math module
    (src / "math.zig").write_text(
        """const std = @import("std");

pub fn calculate(a: i32, b: i32) i32 {
    return add(a, b);
}

fn add(a: i32, b: i32) i32 {
    return a + b;
}

fn multiply(a: i32, b: i32) i32 {
    return a * b;
}

pub const MathError = error {
    Overflow,
    DivisionByZero,
};

pub fn safeDivide(a: i32, b: i32) !i32 {
    if (b == 0) return MathError.DivisionByZero;
    return @divTrunc(a, b);
}
"""
    )

    # Types module
    (src / "types.zig").write_text(
        """pub const Point = struct {
    x: i32,
    y: i32,

    pub fn distance(self: Point) f64 {
        const dx = @intToFloat(f64, self.x);
        const dy = @intToFloat(f64, self.y);
        return @sqrt(dx * dx + dy * dy);
    }
};

pub const Color = enum {
    red,
    green,
    blue,

    pub fn toRgb(self: Color) u32 {
        return switch (self) {
            .red => 0xFF0000,
            .green => 0x00FF00,
            .blue => 0x0000FF,
        };
    }
};

pub const Value = union(enum) {
    int: i32,
    float: f64,
    string: []const u8,
};
"""
    )

    return tmp_path


class TestZigFileDiscovery:
    """Tests for Zig file discovery."""

    def test_finds_zig_files(self, zig_repo: Path) -> None:
        """Should find all .zig files."""
        files = list(find_zig_files(zig_repo))
        assert len(files) == 3

    def test_file_names(self, zig_repo: Path) -> None:
        """Should find expected files."""
        files = [f.name for f in find_zig_files(zig_repo)]
        assert "lib.zig" in files
        assert "math.zig" in files
        assert "types.zig" in files


class TestZigSymbolExtraction:
    """Tests for symbol extraction from Zig files."""

    def test_extracts_functions(self, zig_repo: Path) -> None:
        """Should extract function declarations."""
        result = analyze_zig(zig_repo)


        func_symbols = [s for s in result.symbols if s.kind == "function"]
        func_names = {s.name for s in func_symbols}
        assert "main" in func_names
        assert "helperFunction" in func_names
        assert "calculate" in func_names
        assert "add" in func_names

    def test_extracts_structs(self, zig_repo: Path) -> None:
        """Should extract struct declarations."""
        result = analyze_zig(zig_repo)


        struct_symbols = [s for s in result.symbols if s.kind == "struct"]
        struct_names = {s.name for s in struct_symbols}
        assert "Calculator" in struct_names
        assert "Point" in struct_names

    def test_extracts_enums(self, zig_repo: Path) -> None:
        """Should extract enum declarations."""
        result = analyze_zig(zig_repo)


        enum_symbols = [s for s in result.symbols if s.kind == "enum"]
        enum_names = {s.name for s in enum_symbols}
        assert "Color" in enum_names

    def test_extracts_unions(self, zig_repo: Path) -> None:
        """Should extract union declarations."""
        result = analyze_zig(zig_repo)


        union_symbols = [s for s in result.symbols if s.kind == "union"]
        union_names = {s.name for s in union_symbols}
        assert "Value" in union_names

    def test_extracts_error_sets(self, zig_repo: Path) -> None:
        """Should extract error set declarations."""
        result = analyze_zig(zig_repo)


        error_symbols = [s for s in result.symbols if s.kind == "error_set"]
        error_names = {s.name for s in error_symbols}
        assert "MathError" in error_names

    def test_extracts_methods(self, zig_repo: Path) -> None:
        """Should extract struct methods (functions with self parameter)."""
        result = analyze_zig(zig_repo)


        method_symbols = [s for s in result.symbols if s.kind == "method"]
        method_names = {s.name for s in method_symbols}
        # In Zig, methods are functions with a `self` parameter
        # init() doesn't take self, so it's a function (static factory method)
        # add() and compute() take self, so they're methods
        assert "Calculator.add" in method_names or "add" in method_names
        assert "Calculator.compute" in method_names or "compute" in method_names

    def test_symbols_have_correct_language(self, zig_repo: Path) -> None:
        """All symbols should have language='zig'."""
        result = analyze_zig(zig_repo)


        for symbol in result.symbols:
            assert symbol.language == "zig"

    def test_symbols_have_spans(self, zig_repo: Path) -> None:
        """All symbols should have valid span information."""
        result = analyze_zig(zig_repo)


        for symbol in result.symbols:
            assert symbol.span is not None
            assert symbol.span.start_line > 0
            assert symbol.span.end_line >= symbol.span.start_line


class TestZigEdgeExtraction:
    """Tests for edge extraction from Zig files."""

    def test_extracts_import_edges(self, zig_repo: Path) -> None:
        """Should extract @import edges."""
        result = analyze_zig(zig_repo)


        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        # Should have imports for std and math.zig
        assert len(import_edges) >= 2

    def test_extracts_call_edges(self, zig_repo: Path) -> None:
        """Should extract function call edges."""
        result = analyze_zig(zig_repo)


        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # Should have calls to calculate, helperFunction, add, etc.
        assert len(call_edges) >= 1

    def test_edges_have_confidence(self, zig_repo: Path) -> None:
        """All edges should have confidence values."""
        result = analyze_zig(zig_repo)


        for edge in result.edges:
            assert 0.0 <= edge.confidence <= 1.0


class TestZigImportAliases:
    """Tests for Zig import alias tracking (ADR-0007)."""

    def test_extracts_import_alias(self, tmp_path: Path) -> None:
        """Tracks const name = @import('module') as alias."""
        from hypergumbo_lang_extended1.zig import _extract_edges_from_tree
        from hypergumbo_core.ir import AnalysisRun
        from hypergumbo_core.symbol_resolution import NameResolver
        import tree_sitter
        import tree_sitter_zig

        source = b"""
const std = @import("std");
const mymod = @import("mymodule.zig");

pub fn main() void {
    std.debug.print("hello", .{});
}
"""
        language = tree_sitter.Language(tree_sitter_zig.language())
        parser = tree_sitter.Parser(language)
        tree = parser.parse(source)

        run = AnalysisRun.create(pass_id="test", version="0.1.0")
        resolver = NameResolver({})
        edges: list = []

        import_aliases = _extract_edges_from_tree(
            tree.root_node, source, "test.zig", edges, resolver, run
        )

        # Should track import aliases
        assert "std" in import_aliases
        assert import_aliases["std"] == "std"
        assert "mymod" in import_aliases
        assert import_aliases["mymod"] == "mymodule.zig"


class TestZigAnalysisRun:
    """Tests for analysis run metadata."""

    def test_creates_analysis_run(self, zig_repo: Path) -> None:
        """Should create an AnalysisRun with metadata."""
        result = analyze_zig(zig_repo)


        assert result.run is not None
        assert result.run.pass_id == PASS_ID
        assert result.run.files_analyzed == 3
        assert result.run.duration_ms >= 0

    def test_symbols_reference_run(self, zig_repo: Path) -> None:
        """Symbols should reference the analysis run."""
        result = analyze_zig(zig_repo)


        for symbol in result.symbols:
            assert symbol.origin == [PASS_ID]
            assert symbol.origin_run_id == result.run.execution_id


class TestZigGracefulDegradation:
    """Tests for graceful degradation when tree-sitter unavailable."""

    def test_returns_skipped_when_unavailable(self) -> None:
        """Should return skipped result when tree-sitter unavailable."""
        from hypergumbo_lang_extended1 import zig as zig_module
        with patch.object(zig_module._analyzer, "_check_grammar_available", return_value=False):
            import warnings
            with warnings.catch_warnings(record=True) as w:
                warnings.simplefilter("always")
                result = analyze_zig(Path("/nonexistent"))
                assert result.skipped
                assert "zig" in result.skip_reason
                assert len(w) == 1


class TestZigTreeSitterAvailability:
    """Tests for tree-sitter availability detection."""

    def test_detects_missing_tree_sitter(self) -> None:
        """Should detect when tree-sitter is not installed."""
        with patch("importlib.util.find_spec", return_value=None):
            assert not is_zig_tree_sitter_available()

    def test_detects_missing_zig_grammar(self) -> None:
        """Should detect when tree-sitter-zig is not installed."""
        def find_spec_mock(name: str):
            if name == "tree_sitter":
                return True
            return None

        with patch("importlib.util.find_spec", side_effect=find_spec_mock):
            assert not is_zig_tree_sitter_available()


class TestZigSpecialCases:
    """Tests for special Zig syntax cases."""

    def test_handles_empty_files(self, tmp_path: Path) -> None:
        """Should handle empty Zig files gracefully."""
        (tmp_path / "empty.zig").write_text("")

        result = analyze_zig(tmp_path)


        # Should not crash
        assert result.run is not None

    def test_handles_io_errors(self, tmp_path: Path) -> None:
        """Should handle IO errors gracefully."""
        result = analyze_zig(tmp_path)


        # Empty repo should not crash
        assert result.symbols == []
        assert result.edges == []

    def test_handles_test_declarations(self, tmp_path: Path) -> None:
        """Should extract test declarations."""
        (tmp_path / "tests.zig").write_text(
            """const std = @import("std");

test "simple test" {
    try std.testing.expect(true);
}

test "another test" {
    const x: i32 = 42;
    try std.testing.expect(x == 42);
}
"""
        )

        result = analyze_zig(tmp_path)


        test_symbols = [s for s in result.symbols if s.kind == "test"]
        assert len(test_symbols) >= 2

    def test_handles_comptime_functions(self, tmp_path: Path) -> None:
        """Should handle comptime functions."""
        (tmp_path / "comptime.zig").write_text(
            """fn comptimeAdd(comptime a: i32, comptime b: i32) i32 {
    return a + b;
}

pub fn regularFunc() void {
    const x = comptimeAdd(1, 2);
    _ = x;
}
"""
        )

        result = analyze_zig(tmp_path)


        funcs = [s for s in result.symbols if s.kind == "function"]
        func_names = {s.name for s in funcs}
        assert "comptimeAdd" in func_names
        assert "regularFunc" in func_names

    def test_handles_nested_structs(self, tmp_path: Path) -> None:
        """Should handle nested struct definitions."""
        (tmp_path / "nested.zig").write_text(
            """pub const Outer = struct {
    inner: Inner,

    pub const Inner = struct {
        value: i32,
    };

    pub fn create() Outer {
        return .{ .inner = .{ .value = 0 } };
    }
};
"""
        )

        result = analyze_zig(tmp_path)


        structs = [s for s in result.symbols if s.kind == "struct"]
        # Should find both Outer and Inner
        assert len(structs) >= 1  # At minimum Outer

    def test_handles_extern_functions(self, tmp_path: Path) -> None:
        """Should handle extern function declarations."""
        (tmp_path / "extern.zig").write_text(
            """pub extern "c" fn puts(s: [*:0]const u8) c_int;

pub fn wrapper() void {
    _ = puts("Hello");
}
"""
        )

        result = analyze_zig(tmp_path)


        funcs = [s for s in result.symbols if s.kind == "function"]
        func_names = {s.name for s in funcs}
        assert "puts" in func_names or "wrapper" in func_names

    def test_handles_method_calls(self, tmp_path: Path) -> None:
        """Should detect method calls on structs."""
        (tmp_path / "methods.zig").write_text(
            """pub const Counter = struct {
    count: i32,

    pub fn increment(self: *Counter) void {
        self.count += 1;
    }

    pub fn getCount(self: Counter) i32 {
        return self.count;
    }
};

pub fn useCounter() void {
    var c = Counter{ .count = 0 };
    c.increment();
    _ = c.getCount();
}
"""
        )

        result = analyze_zig(tmp_path)


        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # useCounter should call increment and getCount
        assert len(call_edges) >= 1

    def test_handles_direct_function_calls(self, tmp_path: Path) -> None:
        """Should detect direct function calls."""
        (tmp_path / "direct.zig").write_text(
            """fn helper() i32 {
    return 42;
}

fn caller() i32 {
    return helper();
}
"""
        )

        result = analyze_zig(tmp_path)


        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # caller should call helper
        assert len(call_edges) >= 1


class TestZigSignatureExtraction:
    """Tests for Zig function signature extraction."""

    def test_typed_params_with_return_type(self, tmp_path: Path) -> None:
        """Extracts signature from function with typed params and return type."""
        (tmp_path / "Calculator.zig").write_text(
            """fn add(x: i32, y: i32) i32 {
    return x + y;
}
"""
        )
        result = analyze_zig(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "add"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(x: i32, y: i32) i32"

    def test_void_return_type_omitted(self, tmp_path: Path) -> None:
        """Omits void return type from signature."""
        (tmp_path / "Logger.zig").write_text(
            """fn log(message: []const u8) void {
    _ = message;
}
"""
        )
        result = analyze_zig(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "log"]
        assert len(funcs) == 1
        # void is omitted
        assert funcs[0].signature == "(message: []const u8)"

    def test_no_params_function(self, tmp_path: Path) -> None:
        """Extracts signature from function with no parameters."""
        (tmp_path / "Simple.zig").write_text(
            """fn getAnswer() i32 {
    return 42;
}
"""
        )
        result = analyze_zig(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "getAnswer"]
        assert len(funcs) == 1
        assert funcs[0].signature == "() i32"


class TestZigCyclomaticComplexity:
    """INV-loguk slice C: callable Zig symbols carry non-null CC + LOC.
    Real-grammar verification (if/for/while/switch_case + and/or)."""

    def test_branchy_function_has_cc_and_loc(self, tmp_path: Path) -> None:
        (tmp_path / "f.zig").write_text("""fn complex(x: i32, n: i32, tag: u8) i32 {
    var total: i32 = 0;
    if (x > 0 and n > 0) {
        total += 1;
    } else if (x < 0 or n < 0) {
        total -= 1;
    }
    var i: i32 = 0;
    while (i < n) : (i += 1) {
        total += i;
    }
    for (0..10) |j| {
        total += @intCast(j);
    }
    switch (tag) {
        0 => total += 1,
        else => total += 2,
    }
    return total;
}
""")
        result = analyze_zig(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind in ("function", "method") and s.name == "complex")
        # base 1 + 2 if + and + or + while + for + 2 switch_case = 9
        assert fn.cyclomatic_complexity == 9
        assert fn.line_span is not None and fn.line_span >= 4

    def test_straight_line_function_cc_is_one(self, tmp_path: Path) -> None:
        (tmp_path / "g.zig").write_text("fn g(x: i32) i32 { return x; }\n")
        result = analyze_zig(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind in ("function", "method") and s.name == "g")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path: Path) -> None:
        (tmp_path / "m.zig").write_text("""const Point = struct {
    x: i32,
    fn dist(self: Point) i32 { if (self.x > 0) { return self.x; } return 0; }
};
fn top(x: i32) i32 { return x; }
""")
        result = analyze_zig(tmp_path)
        callables = [s for s in result.symbols if s.kind in ("function", "method")]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ("function", "method"):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestZigBareMethodMagnetGate:
    """INV-fahub: a bare call resolving via a weak short-name (suffix) match
    to a DIFFERENT struct's method must NOT bind a high-confidence ``calls``
    edge (the cross-class magnet). It defers to the ``inherited_calls``
    Site-1 walker by emitting an unresolved edge carrying ``enclosing_class``.
    Same-struct methods and free functions still bind."""

    def _write_canvas(self, tmp_path: Path) -> None:
        # A different struct that owns a ``paint`` method — the magnet target.
        (tmp_path / "canvas.zig").write_text(
            "pub const Canvas = struct {\n"
            "    pub fn paint(self: Canvas) void {\n"
            "        return;\n"
            "    }\n"
            "};\n"
        )

    def test_cross_class_bare_call_is_deferred_not_bound(
        self, tmp_path: Path
    ) -> None:
        """A bare ``paint()`` in ``Widget.render`` must not bind to
        ``Canvas.paint`` — it defers with meta.enclosing_class set."""
        self._write_canvas(tmp_path)
        (tmp_path / "widget.zig").write_text(
            "pub const Widget = struct {\n"
            "    pub fn render(self: Widget) void {\n"
            "        paint();\n"
            "    }\n"
            "};\n"
        )
        result = analyze_zig(tmp_path)

        render = next(
            s for s in result.symbols
            if s.kind == "method" and s.name == "Widget.render"
        )
        canvas_paint = next(
            s for s in result.symbols
            if s.kind == "method" and s.name == "Canvas.paint"
        )
        call_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and e.src == render.id
        ]
        assert len(call_edges) == 1
        edge = call_edges[0]
        # Must NOT be a high-confidence bind to the unrelated struct's method.
        assert not (edge.dst == canvas_paint.id and edge.is_resolved)
        # Deferred: unresolved and carrying the enclosing struct for Site-1.
        assert edge.is_resolved is False
        assert edge.meta is not None
        assert edge.meta.get("enclosing_class") == "Widget"

    def test_same_class_bare_call_still_binds(self, tmp_path: Path) -> None:
        """A bare call to a method of the SAME enclosing struct (implicit
        ``self``) still binds high-confidence — the gate must not defer it."""
        (tmp_path / "widget.zig").write_text(
            "pub const Widget = struct {\n"
            "    pub fn render(self: Widget) void {\n"
            "        helper();\n"
            "    }\n"
            "    pub fn helper(self: Widget) void {\n"
            "        return;\n"
            "    }\n"
            "};\n"
        )
        result = analyze_zig(tmp_path)

        render = next(
            s for s in result.symbols
            if s.kind == "method" and s.name == "Widget.render"
        )
        helper = next(
            s for s in result.symbols
            if s.kind == "method" and s.name == "Widget.helper"
        )
        call_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and e.src == render.id
        ]
        assert len(call_edges) == 1
        edge = call_edges[0]
        assert edge.dst == helper.id
        assert edge.is_resolved is True

    def test_free_function_bare_call_still_binds(self, tmp_path: Path) -> None:
        """A bare call to a free (top-level) function still binds — a free
        function is legitimately callable bare, so the gate must not defer."""
        (tmp_path / "app.zig").write_text(
            "fn util() void {\n"
            "    return;\n"
            "}\n"
            "pub const Widget = struct {\n"
            "    pub fn render(self: Widget) void {\n"
            "        util();\n"
            "    }\n"
            "};\n"
        )
        result = analyze_zig(tmp_path)

        render = next(
            s for s in result.symbols
            if s.kind == "method" and s.name == "Widget.render"
        )
        util = next(
            s for s in result.symbols
            if s.kind == "function" and s.name == "util"
        )
        call_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and e.src == render.id
        ]
        assert len(call_edges) == 1
        edge = call_edges[0]
        assert edge.dst == util.id
        assert edge.is_resolved is True

    def test_deferred_call_via_import_alias_carries_module_hint(
        self, tmp_path: Path
    ) -> None:
        """When the deferred cross-class call's receiver is an import alias,
        the unresolved edge carries the module hint (structured dst_ref) while
        still deferring with enclosing_class — exercises the path_hint arm."""
        self._write_canvas(tmp_path)
        (tmp_path / "widget.zig").write_text(
            'const m = @import("mod.zig");\n'
            "pub const Widget = struct {\n"
            "    pub fn render(self: Widget) void {\n"
            "        m.paint();\n"
            "    }\n"
            "};\n"
        )
        result = analyze_zig(tmp_path)

        render = next(
            s for s in result.symbols
            if s.kind == "method" and s.name == "Widget.render"
        )
        call_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and e.src == render.id
        ]
        assert len(call_edges) == 1
        edge = call_edges[0]
        # Deferred (not bound to Canvas.paint) but with the import module hint.
        assert edge.is_resolved is False
        assert edge.meta is not None
        assert edge.meta.get("enclosing_class") == "Widget"
        assert edge.dst_ref is not None
        assert edge.dst_ref.module_path == "mod.zig"


class TestZigEnclosingByPosition:
    """INV-musij / WI-kosar: a call's enclosing function is the declaration
    that contains it, found by POSITION in this file, never by name through
    the repo-wide resolver (which handed back whichever same-named function
    registered last)."""

    def test_same_named_functions_in_two_files_keep_their_own_calls(self, tmp_path: Path) -> None:
        (tmp_path / "a.zig").write_text(
            "fn helperA() void {}\n"
            "pub fn run() void {\n"
            "    helperA();\n"
            "}\n"
        )
        (tmp_path / "b.zig").write_text(
            "fn helperB() void {}\n"
            "pub fn run() void {\n"
            "    helperB();\n"
            "}\n"
        )

        result = analyze_zig(tmp_path)

        by_id = {s.id: s for s in result.symbols}
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 2
        for edge in calls:
            src, dst = by_id[edge.src], by_id[edge.dst]
            assert src.name == "run"
            assert src.path == dst.path, (src.path, dst.path)

    def test_same_named_methods_on_two_structs_in_one_file_keep_their_own_calls(self, tmp_path: Path) -> None:
        (tmp_path / "s.zig").write_text(
            "fn helperA() void {}\n"
            "fn helperB() void {}\n"
            "const A = struct {\n"
            "    pub fn go(self: A) void {\n"
            "        _ = self;\n"
            "        helperA();\n"
            "    }\n"
            "};\n"
            "const B = struct {\n"
            "    pub fn go(self: B) void {\n"
            "        _ = self;\n"
            "        helperB();\n"
            "    }\n"
            "};\n"
        )

        result = analyze_zig(tmp_path)

        by_id = {s.id: s for s in result.symbols}
        pairs = {
            (by_id[e.src].name, by_id[e.dst].name)
            for e in result.edges if e.edge_type == "calls"
        }
        assert pairs == {("A.go", "helperA"), ("B.go", "helperB")}


class TestZigResolvedBy:
    """``meta["resolved_by"]`` on a bound call (audit 0030)."""

    def test_own_struct_method_and_name(self, tmp_path: Path) -> None:
        (tmp_path / "util.zig").write_text("pub fn helper() void {}\n")
        (tmp_path / "main.zig").write_text("""const util = @import("util.zig");

const S = struct {
    fn run(self: S) void {
        go();
    }
    fn go(self: S) void {}
};

pub fn main() void {
    util.helper();
}
""")
        result = analyze_zig(tmp_path)
        marks = {
            e.dst.split(":")[-2]: e.resolved_by
            for e in result.edges if e.edge_type == "calls" and e.is_resolved
        }
        # A bare call to a method of the enclosing struct.
        assert marks["S.go"] == "own_type"
        # The registry's exact key: found by its name.
        assert marks["helper"] == "name"


class TestZigExplicitReceiverIsNotOwnType:
    """``a.b()`` names a receiver, so only a bare call can be the container's own (audit 0030)."""

    def test_field_call_keeps_the_lookups_value(self, tmp_path: Path) -> None:
        from hypergumbo_lang_extended1.zig import analyze_zig

        (tmp_path / "store.zig").write_text(
            "const Store = struct {\n"
            "    pub fn persist(self: *Store) void { _ = self; }\n"
            "    pub fn viaBare(self: *Store) void { _ = self; persist(self); }\n"
            "    pub fn viaOther(self: *Store, other: *Store) void { _ = self; other.persist(); }\n"
            "};\n"
        )
        calls = {
            e.src.split(":")[-2]: e.resolved_by
            for e in analyze_zig(tmp_path).edges
            if e.edge_type == "calls" and e.dst.split(":")[-2].endswith("persist")
        }
        assert calls, "the fixture must produce the two call edges"
        assert calls == {"Store.viaBare": "own_type", "Store.viaOther": "name"}


class TestZigShapeId:
    """A function or method with a body carries the shape of its whole
    declaration; an ``extern fn`` has no body and carries none (WI-gifak)."""

    def test_bodied_callables_carry_a_shape_and_an_extern_does_not(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / "s.zig").write_text(
            "const S = struct {\n"
            "    x: i32,\n"
            "    pub fn get(self: S) i32 {\n"
            "        return self.x;\n"
            "    }\n"
            "};\n"
            "fn one(a: i32) i32 {\n    if (a > 1) { return 1; }\n    return 2;\n}\n"
            "fn two(b: i32) i32 {\n    if (b > 3) { return 3; }\n    return 4;\n}\n"
            "fn three(c: i32) i32 {\n    while (c > 0) { c -= 1; }\n    return c;\n}\n"
            "extern fn ext(a: i32) i32;\n"
            "extern fn ext2(b: i32) i32;\n"
        )
        result = analyze_zig(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        # Reach: every callable of the sample is emitted.
        assert {"S.get", "one", "two", "three", "ext", "ext2"} <= set(by_name)
        assert by_name["S.get"].kind == "method"
        assert by_name["S.get"].shape_id
        # Same skeleton, other names and literals: one shape. Another body
        # with the same signature: another shape.
        assert by_name["one"].shape_id and by_name["one"].shape_id == by_name["two"].shape_id
        assert by_name["three"].shape_id and by_name["three"].shape_id != by_name["one"].shape_id
        # No body, no shape.
        assert by_name["ext"].shape_id is None
        assert by_name["ext2"].shape_id is None
        # Non-callables are not given one by this change.
        assert by_name["S"].shape_id is None
