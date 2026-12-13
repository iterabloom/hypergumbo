# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Julia analyzer."""
from pathlib import Path

from hypergumbo_core.analyze.base import find_child_by_type
from unittest.mock import patch, MagicMock

class TestJuliaHelpers:
    """Tests for Julia analyzer helper functions."""

    def test_find_child_by_type_returns_none(self) -> None:
        """Returns None when no matching child type is found."""

        mock_node = MagicMock()
        mock_child = MagicMock()
        mock_child.type = "different_type"
        mock_node.children = [mock_child]

        result = find_child_by_type(mock_node, "identifier")
        assert result is None

class TestFindJuliaFiles:
    """Tests for Julia file discovery."""

    def test_finds_julia_files(self, tmp_path: Path) -> None:
        """Finds .jl files."""
        from hypergumbo_lang_common.julia import find_julia_files

        (tmp_path / "Main.jl").write_text("function main() end")
        (tmp_path / "Utils.jl").write_text("module Utils end")
        (tmp_path / "other.txt").write_text("not julia")

        files = list(find_julia_files(tmp_path))

        assert len(files) == 2
        assert all(f.suffix == ".jl" for f in files)

class TestJuliaTreeSitterAvailability:
    """Tests for tree-sitter-julia availability checking."""

    def test_is_julia_tree_sitter_available_true(self) -> None:
        """Returns True when tree-sitter-julia is available."""
        from hypergumbo_lang_common.julia import is_julia_tree_sitter_available

        # Since tree-sitter-julia is installed, this should return True
        assert is_julia_tree_sitter_available() is True

    def test_is_julia_tree_sitter_available_false(self) -> None:
        """Returns False when grammar is not available."""
        from hypergumbo_lang_common import julia as julia_module

        with patch.object(julia_module._analyzer, "_check_grammar_available", return_value=False):
            assert julia_module.is_julia_tree_sitter_available() is False

class TestAnalyzeJuliaFallback:
    """Tests for fallback behavior when tree-sitter-julia unavailable."""

    def test_returns_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Returns skipped result when tree-sitter-julia unavailable."""
        from hypergumbo_lang_common import julia as julia_module

        (tmp_path / "test.jl").write_text("function test() end")

        with patch.object(julia_module._analyzer, "_check_grammar_available", return_value=False):
            import pytest
            with pytest.warns(UserWarning, match="julia analysis skipped"):
                result = julia_module.analyze_julia(tmp_path)

        assert result.skipped is True
        assert "not available" in result.skip_reason

class TestJuliaModuleExtraction:
    """Tests for extracting Julia modules."""

    def test_extracts_module(self, tmp_path: Path) -> None:
        """Extracts module declarations."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "MyModule.jl"
        julia_file.write_text("""
module MyModule

function greet()
    println("Hello!")
end

end
""")

        result = analyze_julia(tmp_path)

        assert result.run is not None
        modules = [s for s in result.symbols if s.kind == "module"]
        assert len(modules) >= 1
        assert any(s.name == "MyModule" for s in modules)

class TestJuliaFunctionExtraction:
    """Tests for extracting Julia functions."""

    def test_extracts_function(self, tmp_path: Path) -> None:
        """Extracts function declarations."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Utils.jl"
        julia_file.write_text("""
function greet(name)
    println("Hello, name!")
end

function add(a, b)
    return a + b
end
""")

        result = analyze_julia(tmp_path)

        funcs = [s for s in result.symbols if s.kind == "function"]
        func_names = [s.name for s in funcs]
        assert "greet" in func_names
        assert "add" in func_names

    def test_extracts_short_form_function(self, tmp_path: Path) -> None:
        """Extracts short-form function definitions (f(x) = expr)."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Short.jl"
        julia_file.write_text("""
double(x) = 2 * x
square(x) = x * x
""")

        result = analyze_julia(tmp_path)

        funcs = [s for s in result.symbols if s.kind == "function"]
        func_names = [s.name for s in funcs]
        assert "double" in func_names
        assert "square" in func_names

class TestJuliaStructExtraction:
    """Tests for extracting Julia structs."""

    def test_extracts_struct(self, tmp_path: Path) -> None:
        """Extracts struct declarations."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Types.jl"
        julia_file.write_text("""
struct Point
    x::Float64
    y::Float64
end

mutable struct Circle
    radius::Float64
end
""")

        result = analyze_julia(tmp_path)

        structs = [s for s in result.symbols if s.kind == "struct"]
        struct_names = [s.name for s in structs]
        assert "Point" in struct_names
        assert "Circle" in struct_names

class TestJuliaAbstractTypeExtraction:
    """Tests for extracting Julia abstract types."""

    def test_extracts_abstract_type(self, tmp_path: Path) -> None:
        """Extracts abstract type declarations."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Abstract.jl"
        julia_file.write_text("""
abstract type Shape end
abstract type Animal end
""")

        result = analyze_julia(tmp_path)

        abstracts = [s for s in result.symbols if s.kind == "abstract"]
        abstract_names = [s.name for s in abstracts]
        assert "Shape" in abstract_names
        assert "Animal" in abstract_names

class TestJuliaMacroExtraction:
    """Tests for extracting Julia macros."""

    def test_extracts_macro(self, tmp_path: Path) -> None:
        """Extracts macro declarations."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Macros.jl"
        julia_file.write_text("""
macro sayhello()
    println("Hello from macro!")
end

macro debug(ex)
    println(ex)
end
""")

        result = analyze_julia(tmp_path)

        macros = [s for s in result.symbols if s.kind == "macro"]
        macro_names = [s.name for s in macros]
        assert "sayhello" in macro_names
        assert "debug" in macro_names

class TestJuliaImportEdges:
    """Tests for extracting import statements."""

    def test_extracts_imports(self, tmp_path: Path) -> None:
        """Extracts import statements as edges."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Main.jl"
        julia_file.write_text("""
import Base.show
import LinearAlgebra
using Statistics
""")

        result = analyze_julia(tmp_path)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert len(import_edges) >= 2

        imported = [e.dst for e in import_edges]
        assert any("Base.show" in dst or "Base" in dst for dst in imported)

class TestJuliaCallEdges:
    """Tests for extracting function call edges."""

    def test_extracts_call_edges(self, tmp_path: Path) -> None:
        """Extracts call edges between functions."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Main.jl"
        julia_file.write_text("""
function helper()
    println("helping")
end

function main()
    helper()
end
""")

        result = analyze_julia(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

    def test_extracts_cross_file_call_edges(self, tmp_path: Path) -> None:
        """Extracts call edges between functions in different files."""
        from hypergumbo_lang_common.julia import analyze_julia

        helper_file = tmp_path / "Helper.jl"
        helper_file.write_text("""
function do_work()
    println("working")
end
""")

        main_file = tmp_path / "Main.jl"
        main_file.write_text("""
function run()
    do_work()
end
""")

        result = analyze_julia(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

        # The cross-file call resolves by exact name, so ADR-0039 ruling 6
        # gives it the name mark's base on ast_call (the resolver's grade is 1.0).
        cross_file_edges = [
            e for e in call_edges
            if "helper" in e.dst.lower() and "main.jl" in e.src.lower()
        ]
        assert len(cross_file_edges) >= 1
        assert all(e.resolved_by == "name" for e in cross_file_edges)
        assert all(e.confidence == 0.70 for e in cross_file_edges)
        assert all(e.confidence_source == "evidence_derived" for e in cross_file_edges)

class TestJuliaSymbolProperties:
    """Tests for symbol property correctness."""

    def test_symbol_has_correct_span(self, tmp_path: Path) -> None:
        """Symbols have correct line number spans."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Test.jl"
        julia_file.write_text("""function test()
    println("test")
end
""")

        result = analyze_julia(tmp_path)

        test_func = next((s for s in result.symbols if s.name == "test"), None)
        assert test_func is not None
        assert test_func.span.start_line == 1
        assert test_func.language == "julia"
        assert test_func.origin == ["julia"]

class TestJuliaEdgeProperties:
    """Tests for edge property correctness."""

    def test_edge_has_confidence(self, tmp_path: Path) -> None:
        """Edges have confidence values."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Test.jl"
        julia_file.write_text("""
import Base.show
""")

        result = analyze_julia(tmp_path)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        for edge in import_edges:
            assert edge.confidence > 0
            assert edge.confidence <= 1.0

class TestJuliaEmptyFile:
    """Tests for handling empty or minimal files."""

    def test_handles_empty_file(self, tmp_path: Path) -> None:
        """Handles empty Julia files gracefully."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Empty.jl"
        julia_file.write_text("")

        result = analyze_julia(tmp_path)

        assert result.run is not None

    def test_handles_comment_only_file(self, tmp_path: Path) -> None:
        """Handles files with only comments."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Comments.jl"
        julia_file.write_text("""
# This is a comment
#= Multi-line
   comment =#
""")

        result = analyze_julia(tmp_path)

        assert result.run is not None

class TestJuliaParserFailure:
    """Tests for parser failure handling."""

    def test_handles_parser_load_failure(self, tmp_path: Path) -> None:
        """Parser load failure propagates as exception (base class does not catch)."""
        from hypergumbo_lang_common import julia as julia_module

        julia_file = tmp_path / "test.jl"
        julia_file.write_text("function test() end")

        with patch.object(julia_module._analyzer, "_check_grammar_available", return_value=True):
            with patch("tree_sitter_julia.language", side_effect=Exception("Parser error")):
                import pytest
                with pytest.raises(Exception, match="Parser error"):
                    julia_module.analyze_julia(tmp_path)

class TestJuliaConstExtraction:
    """Tests for extracting Julia constants."""

    def test_extracts_const(self, tmp_path: Path) -> None:
        """Extracts const declarations."""
        from hypergumbo_lang_common.julia import analyze_julia

        julia_file = tmp_path / "Constants.jl"
        julia_file.write_text("""
const PI = 3.14159
const VERSION = "1.0.0"
""")

        result = analyze_julia(tmp_path)

        consts = [s for s in result.symbols if s.kind == "const"]
        const_names = [s.name for s in consts]
        assert "PI" in const_names
        assert "VERSION" in const_names

class TestJuliaSignatureExtraction:
    """Tests for Julia function signature extraction."""

    def test_typed_function_with_return_type(self, tmp_path: Path) -> None:
        """Extracts signature from function with typed params and return type."""
        from hypergumbo_lang_common.julia import analyze_julia

        (tmp_path / "Calculator.jl").write_text("""
function add(x::Int, y::Int)::Int
    return x + y
end
""")
        result = analyze_julia(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "add"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(x::Int, y::Int)::Int"

    def test_typed_function_no_return_type(self, tmp_path: Path) -> None:
        """Extracts signature from function without return type."""
        from hypergumbo_lang_common.julia import analyze_julia

        (tmp_path / "Logger.jl").write_text("""
function log(message::String)
    println(message)
end
""")
        result = analyze_julia(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "log"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(message::String)"

    def test_short_form_function(self, tmp_path: Path) -> None:
        """Extracts signature from short-form function."""
        from hypergumbo_lang_common.julia import analyze_julia

        (tmp_path / "Math.jl").write_text("""
double(x) = x * 2
""")
        result = analyze_julia(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "double"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(x)"

class TestJuliaImportAliases:
    """Tests for import alias extraction and qualified call resolution."""

    def test_extracts_import_alias(self, tmp_path: Path) -> None:
        """Extracts import alias from 'import as' statement."""
        from hypergumbo_lang_common.julia import _extract_import_aliases
        import tree_sitter
        import tree_sitter_julia

        lang = tree_sitter.Language(tree_sitter_julia.language())
        parser = tree_sitter.Parser(lang)

        jl_file = tmp_path / "Main.jl"
        jl_file.write_text("""
import Pkg as P
import LinearAlgebra as LA

function main()
    P.add("Example")
end
""")

        source = jl_file.read_bytes()
        tree = parser.parse(source)

        aliases = _extract_import_aliases(tree, source)

        # Both aliases should be extracted
        assert "P" in aliases
        assert aliases["P"] == "Pkg"
        assert "LA" in aliases
        assert aliases["LA"] == "LinearAlgebra"

    def test_qualified_call_uses_alias(self, tmp_path: Path) -> None:
        """Qualified call resolution uses import alias for path hint."""
        from hypergumbo_lang_common.julia import analyze_julia

        (tmp_path / "main.jl").write_text("""
import Pkg as P

function setup()
    P.add("JSON")
end
""")

        result = analyze_julia(tmp_path)

        # Should have call edge (we can't verify path_hint directly but can verify it doesn't crash)
        assert not result.skipped
        symbols = [s for s in result.symbols if s.kind == "function"]
        assert any(s.name == "setup" for s in symbols)

        # Should have call edges from setup
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # Should have at least one call edge from setup (P.add)
        # Since P.add is external, it may not create a resolved edge,
        # but the parsing should succeed without errors


class TestJuliaCyclomaticComplexity:
    """INV-loguk slice C: callable Julia symbols carry non-null
    cyclomatic_complexity and line_span. Real-grammar verification of the
    julia BRANCH_NODE_TYPES entry (if/elseif/for/while/catch/ternary), covering
    both the full-form and short-form (f(x)=...) emit sites."""

    def test_branchy_full_form_function(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.julia import analyze_julia
        (tmp_path / "f.jl").write_text("""function classify(x)
    if x > 0
        return 1
    elseif x < 0
        return -1
    end
    for i in 1:10
        x += i
    end
    while x > 0
        x -= 1
    end
    r = x > 0 ? 1 : 0
    try
        risky()
    catch e
        handle(e)
    end
    return x
end
""")
        result = analyze_julia(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "classify")
        # base 1 + if + elseif + for + while + ternary + catch = 7
        assert fn.cyclomatic_complexity == 7
        assert fn.line_span is not None and fn.line_span >= 4

    def test_short_form_function_has_cc_and_loc(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.julia import analyze_julia
        (tmp_path / "g.jl").write_text("classify2(x) = x > 0 ? 1 : 0\n")
        result = analyze_julia(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "classify2")
        # base 1 + 1 ternary = 2
        assert fn.cyclomatic_complexity == 2
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.julia import analyze_julia
        (tmp_path / "m.jl").write_text("""struct Point
    x
    y
end

function f(x)
    return x
end
""")
        result = analyze_julia(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert funcs
        for s in funcs:
            assert s.cyclomatic_complexity is not None, s.name
            assert s.line_span is not None, s.name
        for s in result.symbols:
            if s.kind != "function":
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestJuliaStructFieldEmission:
    """WI-jusus (emission-parity): Julia emits kind='field' for struct members
    (typed, untyped, and Julia-1.8 const fields), owner-qualified. Inner
    constructors and function-body locals are not fields, and field symbols are
    kept out of the call-resolution registry.
    """

    def _analyze(self, tmp_path: Path, src: str):
        from hypergumbo_lang_common.julia import analyze_julia

        (tmp_path / "s.jl").write_text(src)
        return analyze_julia(tmp_path)

    def _fields(self, result):
        return [s for s in result.symbols if s.kind == "field"]

    def test_typed_and_untyped_struct_fields(self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """
struct Point
    x::Float64
    y::Float64
    label
end
""")
        fields = {s.name: s for s in self._fields(result)}
        assert "Point.x" in fields
        assert "Point.y" in fields
        assert "Point.label" in fields
        assert fields["Point.x"].signature == "Float64"
        assert fields["Point.label"].signature is None
        assert fields["Point.x"].stable_id is not None
        assert fields["Point.x"].language == "julia"

    def test_mutable_struct_field(self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """
mutable struct Account
    balance::Int
    total::Float64
end
""")
        names = {s.name for s in self._fields(result)}
        assert "Account.balance" in names
        assert "Account.total" in names

    def test_const_struct_field_deferred(self, tmp_path: Path) -> None:
        """Julia-1.8 `const x::T` struct fields parse as an ERROR under the
        bundled tree-sitter-julia grammar (predates the feature); they are
        deferred fails-safe (miss, never emit a wrong symbol). The sibling
        non-const field is still emitted."""
        result = self._analyze(tmp_path, """
mutable struct Account
    balance::Int
    const owner::String
end
""")
        names = {s.name for s in self._fields(result)}
        assert "Account.balance" in names
        assert "Account.owner" not in names

    def test_parametric_field_type(self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """
struct Bag
    items::Vector{Int}
end
""")
        fields = {s.name: s for s in self._fields(result)}
        assert "Bag.items" in fields
        assert fields["Bag.items"].signature == "Vector{Int}"

    def test_inner_constructor_not_a_field(self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """
struct Widget
    size::Int
    Widget(s) = new(s)
end
""")
        names = {s.name for s in self._fields(result)}
        assert "Widget.size" in names
        assert "Widget.Widget" not in names
        assert not any(n.endswith(".new") for n in names)

    def test_function_locals_not_fields(self, tmp_path: Path) -> None:
        result = self._analyze(tmp_path, """
function process(a)
    local temp = a
    z = temp + 1
    return z
end
""")
        leaked = {s.name for s in result.symbols if s.kind == "field"}
        for bad in ("temp", "z", "a"):
            assert not any(bad == n or n.endswith("." + bad) for n in leaked), (
                bad, leaked
            )

    def test_field_not_a_call_target(self, tmp_path: Path) -> None:
        """A struct field must not clobber or shadow a same-named function in
        call resolution (register_symbol chokepoint)."""
        result = self._analyze(tmp_path, """
struct S
    value::Int
end
value() = 1
caller() = value()
""")
        field_ids = {s.id for s in result.symbols if s.kind == "field"}
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert not any(e.dst in field_ids for e in calls)


def test_a_method_takes_the_shape_of_its_body(tmp_path: Path) -> None:
    """WI-gifak: full and short forms are shaped from the node holding the body
    (one signature, two bodies, two shapes; two same-line short forms each keep
    their own), and a zero-method generic function has no body and no shape."""
    from hypergumbo_lang_common.julia import analyze_julia

    (tmp_path / "shape.jl").write_text(
        "function g end\n"
        "function up(x)\n    if x > 1\n        return 1\n    end\n    return 2\nend\n"
        "function down(x)\n    while x > 0\n        x -= 1\n    end\n    return x\nend\n"
        "s(x) = x > 1 ? 1 : 2; t(x) = x + 1\n"
        "u(x) = x > 1 ? 1 : 2\n"
    )
    by_name = {s.name: s for s in analyze_julia(tmp_path).symbols}
    assert by_name["g"].shape_id is None
    assert by_name["up"].shape_id and by_name["down"].shape_id
    assert by_name["up"].shape_id != by_name["down"].shape_id
    assert by_name["s"].shape_id == by_name["u"].shape_id
    assert by_name["t"].shape_id and by_name["t"].shape_id != by_name["s"].shape_id
    assert by_name["up"].shape_id != by_name["s"].shape_id
