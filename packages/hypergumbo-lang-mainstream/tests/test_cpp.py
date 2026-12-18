# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for C++ analyzer.

Tests for the tree-sitter-based C++ analyzer, verifying symbol extraction,
edge detection, and graceful degradation when tree-sitter is unavailable.
"""
import json

import pytest
from pathlib import Path
from typing import Optional
from unittest.mock import patch

from hypergumbo_core.cli import run_behavior_map

from hypergumbo_lang_mainstream.cpp import (
    _extract_field_types_cpp,
    _get_enclosing_class,
    _resolve_cpp_field_chain,
    analyze_cpp,
    find_cpp_files,
    is_cpp_tree_sitter_available,
    PASS_ID,
)
from hypergumbo_core.identity_schemes import SHAPE_ID_PREFIX, STABLE_ID_PREFIX


def _linked(repo: Path) -> list[tuple[str, str, str, str, Optional[str]]]:
    """(edge type, caller, callee, callee's file, ``resolved_by``) of every
    resolved ``calls`` / ``instantiates`` edge once the shared linkers have
    run: the analyzer reports what it cannot bind (ADR-0064)."""
    out = repo.parent / f"{repo.name}.map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    return [
        (e["type"], nodes[e["src"]]["name"], nodes[e["dst"]]["name"],
         Path(nodes[e["dst"]]["path"]).name, (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] in ("calls", "instantiates") and e.get("is_resolved")
        and e["src"] in nodes and e["dst"] in nodes
    ]


@pytest.fixture
def cpp_repo(tmp_path: Path) -> Path:
    """Create a minimal C++ repository for testing."""
    src = tmp_path / "src"
    src.mkdir()

    # Main class header
    (src / "Calculator.hpp").write_text(
        """#ifndef CALCULATOR_HPP
#define CALCULATOR_HPP

namespace MyApp {

class Calculator {
public:
    int Add(int a, int b);
    int Multiply(int a, int b);

private:
    int counter = 0;
};

}

#endif
"""
    )

    # Class implementation
    (src / "Calculator.cpp").write_text(
        """#include "Calculator.hpp"
#include "Helper.hpp"

namespace MyApp {

int Calculator::Add(int a, int b) {
    counter++;
    return a + b;
}

int Calculator::Multiply(int a, int b) {
    return Helper::Process(a * b);
}

}
"""
    )

    # Helper class
    (src / "Helper.hpp").write_text(
        """#ifndef HELPER_HPP
#define HELPER_HPP

class Helper {
public:
    static int Process(int value);
};

#endif
"""
    )

    (src / "Helper.cpp").write_text(
        """#include "Helper.hpp"

int Helper::Process(int value) {
    return value * 2;
}
"""
    )

    # Struct and enum
    (src / "Types.hpp").write_text(
        """#ifndef TYPES_HPP
#define TYPES_HPP

struct Point {
    int x;
    int y;
};

enum Color {
    RED,
    GREEN,
    BLUE
};

#endif
"""
    )

    # Main entry point
    (src / "main.cpp").write_text(
        """#include <iostream>
#include "Calculator.hpp"

int main(int argc, char* argv[]) {
    MyApp::Calculator calc;
    std::cout << calc.Add(1, 2) << std::endl;
    auto ptr = new MyApp::Calculator();
    delete ptr;
    return 0;
}
"""
    )

    return tmp_path


class TestCppFileDiscovery:
    """Tests for C++ file discovery."""

    def test_finds_cpp_files(self, cpp_repo: Path) -> None:
        """Should find all .cpp and .hpp files."""
        files = list(find_cpp_files(cpp_repo))
        assert len(files) == 6

    def test_file_names(self, cpp_repo: Path) -> None:
        """Should find expected files."""
        files = [f.name for f in find_cpp_files(cpp_repo)]
        assert "Calculator.cpp" in files
        assert "Calculator.hpp" in files
        assert "main.cpp" in files


class TestCppHeaderDedup:
    """Tests for .h file dedup between C and C++ analyzers.

    When a repo has .c files but NO C++ source files (.cpp/.cc/.cxx),
    .h files should NOT be claimed by the C++ analyzer — they belong
    to the C analyzer. This prevents phantom C++ symbols from header
    files in pure C repos (e.g., git, Linux kernel).
    """

    def test_skips_h_files_in_pure_c_repo(self, tmp_path: Path) -> None:
        """find_cpp_files should not include .h files when no .cpp/.cc/.cxx exist."""
        (tmp_path / "main.c").write_text("int main() { return 0; }")
        (tmp_path / "utils.h").write_text("void helper(void);")

        files = list(find_cpp_files(tmp_path))
        h_files = [f for f in files if f.suffix == ".h"]
        assert len(h_files) == 0, (
            f".h files should not be included in pure C repo, found: {h_files}"
        )

    def test_includes_h_files_when_cpp_exists(self, tmp_path: Path) -> None:
        """find_cpp_files should include .h files when .cpp files exist."""
        (tmp_path / "main.cpp").write_text("int main() { return 0; }")
        (tmp_path / "utils.h").write_text("void helper();")

        files = list(find_cpp_files(tmp_path))
        h_files = [f for f in files if f.suffix == ".h"]
        assert len(h_files) >= 1, (
            f".h files should be included when .cpp exists, found files: {files}"
        )

    def test_includes_h_files_when_cc_exists(self, tmp_path: Path) -> None:
        """find_cpp_files should include .h files when .cc files exist."""
        (tmp_path / "main.cc").write_text("int main() { return 0; }")
        (tmp_path / "utils.h").write_text("void helper();")

        files = list(find_cpp_files(tmp_path))
        h_files = [f for f in files if f.suffix == ".h"]
        assert len(h_files) >= 1

    def test_always_includes_hpp_files(self, tmp_path: Path) -> None:
        """.hpp files are always included (unambiguously C++)."""
        (tmp_path / "utils.hpp").write_text("void helper();")
        # No .cpp files

        files = list(find_cpp_files(tmp_path))
        hpp_files = [f for f in files if f.suffix == ".hpp"]
        assert len(hpp_files) >= 1

    def test_no_phantom_symbols_in_pure_c_repo(self, tmp_path: Path) -> None:
        """C++ analyzer should produce no symbols from .h files in a pure C repo."""
        (tmp_path / "main.c").write_text("""
int main() { return helper(); }
""")
        (tmp_path / "helper.h").write_text("""
int helper(void);
""")

        result = analyze_cpp(tmp_path)
        # Should have no symbols since only .h and .c files exist
        assert len(result.symbols) == 0, (
            f"C++ analyzer should not produce symbols from .h files in pure C repo, "
            f"found: {[s.name for s in result.symbols]}"
        )


class TestCppSymbolExtraction:
    """Tests for symbol extraction from C++ files."""

    def test_extracts_classes(self, cpp_repo: Path) -> None:
        """Should extract class declarations."""
        result = analyze_cpp(cpp_repo)


        class_symbols = [s for s in result.symbols if s.kind == "class"]
        class_names = {s.name for s in class_symbols}
        assert "Calculator" in class_names
        assert "Helper" in class_names

    def test_extracts_structs(self, cpp_repo: Path) -> None:
        """Should extract struct declarations."""
        result = analyze_cpp(cpp_repo)


        struct_symbols = [s for s in result.symbols if s.kind == "struct"]
        struct_names = {s.name for s in struct_symbols}
        assert "Point" in struct_names

    def test_extracts_enums(self, cpp_repo: Path) -> None:
        """Should extract enum declarations."""
        result = analyze_cpp(cpp_repo)


        enum_symbols = [s for s in result.symbols if s.kind == "enum"]
        enum_names = {s.name for s in enum_symbols}
        assert "Color" in enum_names

    def test_extracts_functions(self, cpp_repo: Path) -> None:
        """Should extract function definitions."""
        result = analyze_cpp(cpp_repo)


        func_symbols = [s for s in result.symbols if s.kind == "function"]
        func_names = {s.name for s in func_symbols}
        assert "main" in func_names

    def test_extracts_methods(self, cpp_repo: Path) -> None:
        """Should extract class method implementations."""
        result = analyze_cpp(cpp_repo)


        method_symbols = [s for s in result.symbols if s.kind == "method"]
        method_names = {s.name for s in method_symbols}
        # Class methods have qualified names
        assert "Calculator::Add" in method_names or "Add" in method_names
        assert "Calculator::Multiply" in method_names or "Multiply" in method_names

    def test_symbols_have_correct_language(self, cpp_repo: Path) -> None:
        """All symbols should have language='cpp'."""
        result = analyze_cpp(cpp_repo)


        for symbol in result.symbols:
            assert symbol.language == "cpp"

    def test_symbols_have_spans(self, cpp_repo: Path) -> None:
        """All symbols should have valid span information."""
        result = analyze_cpp(cpp_repo)


        for symbol in result.symbols:
            assert symbol.span is not None
            assert symbol.span.start_line > 0
            assert symbol.span.end_line >= symbol.span.start_line


class TestCppEdgeExtraction:
    """Tests for edge extraction from C++ files."""

    def test_extracts_include_edges(self, cpp_repo: Path) -> None:
        """Should extract #include directive edges."""
        result = analyze_cpp(cpp_repo)


        include_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert len(include_edges) >= 3  # At least Calculator.hpp, Helper.hpp, iostream

    def test_extracts_call_edges(self, cpp_repo: Path) -> None:
        """Should extract function call edges."""
        result = analyze_cpp(cpp_repo)


        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # Should have calls to Add, Multiply, Process
        assert len(call_edges) >= 1

    def test_extracts_instantiate_edges(self, cpp_repo: Path) -> None:
        """Should extract new expression edges."""
        result = analyze_cpp(cpp_repo)


        instantiate_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        # main creates new Calculator()
        assert len(instantiate_edges) >= 1

    def test_edges_have_confidence(self, cpp_repo: Path) -> None:
        """All edges should have confidence values."""
        result = analyze_cpp(cpp_repo)


        for edge in result.edges:
            assert 0.0 <= edge.confidence <= 1.0


class TestCppAnalysisRun:
    """Tests for analysis run metadata."""

    def test_creates_analysis_run(self, cpp_repo: Path) -> None:
        """Should create an AnalysisRun with metadata."""
        result = analyze_cpp(cpp_repo)


        assert result.run is not None
        assert result.run.pass_id == PASS_ID
        assert result.run.files_analyzed == 6
        assert result.run.duration_ms >= 0

    def test_symbols_reference_run(self, cpp_repo: Path) -> None:
        """Symbols should reference the analysis run."""
        result = analyze_cpp(cpp_repo)


        for symbol in result.symbols:
            assert symbol.origin == [PASS_ID]
            assert symbol.origin_run_id == result.run.execution_id


class TestCppGracefulDegradation:
    """Tests for graceful degradation when tree-sitter unavailable."""

    def test_returns_skipped_when_unavailable(self) -> None:
        """Should return skipped result when tree-sitter unavailable."""
        import hypergumbo_lang_mainstream.cpp as cpp_module

        with patch.object(
            cpp_module._analyzer, "_check_grammar_available",
            return_value=False,
        ):
            import warnings
            with warnings.catch_warnings(record=True) as w:
                warnings.simplefilter("always")
                result = analyze_cpp(Path("/nonexistent"))
                assert result.skipped
                assert "not available" in result.skip_reason
                assert len(w) == 1


class TestCppTreeSitterAvailability:
    """Tests for tree-sitter availability detection."""

    def test_detects_missing_tree_sitter(self) -> None:
        """Should detect when tree-sitter is not installed."""
        with patch("importlib.util.find_spec", return_value=None):
            assert not is_cpp_tree_sitter_available()

    def test_detects_missing_cpp_grammar(self) -> None:
        """Should detect when tree-sitter-cpp is not installed."""
        def find_spec_mock(name: str):
            if name == "tree_sitter":
                return True
            return None

        with patch("importlib.util.find_spec", side_effect=find_spec_mock):
            assert not is_cpp_tree_sitter_available()


class TestCppSpecialCases:
    """Tests for special C++ syntax cases."""

    def test_handles_templates(self, tmp_path: Path) -> None:
        """Should handle template declarations."""
        (tmp_path / "template.hpp").write_text(
            """template<typename T>
class Container {
public:
    T value;
    T get() { return value; }
    void set(T v) { value = v; }
};
"""
        )

        result = analyze_cpp(tmp_path)


        classes = [s for s in result.symbols if s.kind == "class"]
        assert len(classes) >= 1

    def test_handles_namespaces(self, tmp_path: Path) -> None:
        """Should handle namespace declarations."""
        (tmp_path / "namespace.cpp").write_text(
            """namespace Outer {
namespace Inner {

void process() {}

}
}
"""
        )

        result = analyze_cpp(tmp_path)


        # Should find the process function
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert len(funcs) >= 1

    def test_handles_empty_files(self, tmp_path: Path) -> None:
        """Should handle empty C++ files gracefully."""
        (tmp_path / "empty.cpp").write_text("")

        result = analyze_cpp(tmp_path)


        # Should not crash
        assert result.run is not None

    def test_handles_io_errors(self, tmp_path: Path) -> None:
        """Should handle IO errors gracefully."""
        result = analyze_cpp(tmp_path)


        # Empty repo should not crash
        assert result.symbols == []
        assert result.edges == []

    def test_handles_method_calls(self, tmp_path: Path) -> None:
        """Should detect method calls on objects."""
        (tmp_path / "calls.cpp").write_text(
            """class Foo {
public:
    void bar() {}
};

void test() {
    Foo f;
    f.bar();
}
"""
        )

        result = analyze_cpp(tmp_path)


        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # test should call bar
        assert len(call_edges) >= 1

    def test_handles_static_method_calls(self, tmp_path: Path) -> None:
        """Should detect static method calls."""
        (tmp_path / "static.cpp").write_text(
            """class Utils {
public:
    static int compute(int x) { return x * 2; }
};

int main() {
    return Utils::compute(5);
}
"""
        )

        result = analyze_cpp(tmp_path)


        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # main should call compute
        assert len(call_edges) >= 1

    def test_handles_direct_function_calls(self, tmp_path: Path) -> None:
        """Should detect direct function calls (no object or class)."""
        (tmp_path / "direct.cpp").write_text(
            """void helper() {}

void caller() {
    helper();
}
"""
        )

        result = analyze_cpp(tmp_path)


        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # caller should call helper
        assert len(call_edges) >= 1

    def test_handles_simple_new(self, tmp_path: Path) -> None:
        """Should detect simple new expressions without namespace."""
        (tmp_path / "simple_new.cpp").write_text(
            """class Widget {};

void create() {
    Widget* w = new Widget();
}
"""
        )

        result = analyze_cpp(tmp_path)


        instantiate_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        # create should instantiate Widget
        assert len(instantiate_edges) >= 1
        # WI-dagih: the `new X()` instantiation edge carries the REGISTERED
        # evidence_type 'ast_new' (the value js_ts/java already emit for the
        # identical heap-`new` construct), not the raw tree-sitter node-type
        # 'new_expression' (which is not in the evidence-type catalog — an
        # axis_conformance leak).
        assert any(e.evidence_type == "ast_new" for e in instantiate_edges)
        assert not any(e.evidence_type == "new_expression" for e in instantiate_edges)

    def test_prefers_definition_over_declaration_for_call_edges(
        self, tmp_path: Path
    ) -> None:
        """Call edges point to definitions (.cpp), not declarations (.h).

        This ensures transitive coverage estimation works correctly.
        When caller() calls process(), the edge should point to the
        definition in impl.cpp (which has outgoing calls), not the
        declaration in header.h (which has none).
        """
        # Header with declaration (no function body)
        header = tmp_path / "header.h"
        header.write_text("""
void process();
void helper();
""")

        # Source with definitions (has function body with calls)
        impl = tmp_path / "impl.cpp"
        impl.write_text("""
#include "header.h"

void helper() {
    // No calls
}

void process() {
    helper();  // Calls helper
}
""")

        # Test file that calls process
        test_file = tmp_path / "test.cpp"
        test_file.write_text("""
#include "header.h"

void test_process() {
    process();  // Should resolve to impl.cpp definition
}
""")

        # The analyzer reports the call; the shared linkers bind it to the
        # one definition (a prototype is no symbol), in impl.cpp.
        assert [
            (callee, path) for kind, caller, callee, path, _ in _linked(tmp_path)
            if kind == "calls" and caller == "test_process"
        ] == [("process", "impl.cpp")]


class TestCppSignatureExtraction:
    """Tests for C++ function signature extraction."""

    def test_basic_function_signature(self, tmp_path: Path) -> None:
        """Basic function with parameters extracts signature."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "math.cpp"
        cpp_file.write_text("int add(int x, int y) { return x + y; }")

        result = analyze_cpp(tmp_path)

        add_sym = next((s for s in result.symbols if s.name == "add"), None)
        assert add_sym is not None
        assert add_sym.signature == "(int x, int y) int"

    def test_void_function_signature(self, tmp_path: Path) -> None:
        """Void return type function extracts signature without return type."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "util.cpp"
        cpp_file.write_text("void process(int count) { /* work */ }")

        result = analyze_cpp(tmp_path)

        process_sym = next((s for s in result.symbols if s.name == "process"), None)
        assert process_sym is not None
        assert process_sym.signature == "(int count)"

    def test_reference_parameter_signature(self, tmp_path: Path) -> None:
        """Reference parameters appear in signature."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "str.cpp"
        cpp_file.write_text("int size(const std::string& str) { return 0; }")

        result = analyze_cpp(tmp_path)

        size_sym = next((s for s in result.symbols if s.name == "size"), None)
        assert size_sym is not None
        assert "const std::string& str" in size_sym.signature
        assert size_sym.signature.endswith("int")

    def test_class_method_signature(self, tmp_path: Path) -> None:
        """Class method has signature extracted."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "class.cpp"
        cpp_file.write_text("void MyClass::process(int value) { /* impl */ }")

        result = analyze_cpp(tmp_path)

        method_sym = next((s for s in result.symbols if "process" in s.name), None)
        assert method_sym is not None
        assert method_sym.signature == "(int value)"

    def test_empty_params_signature(self, tmp_path: Path) -> None:
        """Function with no parameters has empty parens."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "main.cpp"
        cpp_file.write_text("int main() { return 0; }")

        result = analyze_cpp(tmp_path)

        main_sym = next((s for s in result.symbols if s.name == "main"), None)
        assert main_sym is not None
        assert main_sym.signature == "() int"

    def test_qualified_return_type(self, tmp_path: Path) -> None:
        """Qualified return type (std::string) appears in signature."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "str.cpp"
        cpp_file.write_text("std::string getName() { return \"\"; }")

        result = analyze_cpp(tmp_path)

        get_sym = next((s for s in result.symbols if s.name == "getName"), None)
        assert get_sym is not None
        assert "std::string" in get_sym.signature


class TestCppNamespaceAliases:
    """Tests for C++ namespace alias tracking (ADR-0007)."""

    def test_extracts_namespace_alias(self, tmp_path: Path) -> None:
        """Extracts namespace aliases from namespace_alias_definition."""
        from hypergumbo_lang_mainstream.cpp import _extract_namespace_aliases
        import tree_sitter
        import tree_sitter_cpp

        source = b"""
namespace fs = std::filesystem;
namespace io = std::iostream;
"""
        lang = tree_sitter.Language(tree_sitter_cpp.language())
        parser = tree_sitter.Parser(lang)
        tree = parser.parse(source)

        aliases = _extract_namespace_aliases(tree.root_node, source)

        assert "fs" in aliases
        assert aliases["fs"] == "std::filesystem"
        assert "io" in aliases
        assert aliases["io"] == "std::iostream"

    def test_namespace_alias_provides_path_hint(self, tmp_path: Path) -> None:
        """Namespace aliases are stored in FileAnalysis for call resolution."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "test.cpp").write_text("""
namespace MyNS = Some::Namespace;

void caller() {
    MyNS::helper();
}
""")

        result = analyze_cpp(tmp_path)

        # The alias should be extracted (checking via result)
        # Since we can't directly check FileAnalysis, we verify no crash
        assert not result.skipped
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert any(s.name == "caller" for s in funcs)


class TestCppScopedAttributeRefs:
    """Tests for WI-zojid: emit module_attr_ref edges for scoped
    attribute reads on C++'s ``qualified_identifier`` (``std::cout``,
    ``std::cerr``, ``std::cin``, and nested forms like
    ``std::numbers::pi``).  Pairs with cpp.yaml's ``module: std,
    attributes: [cout, cerr, cin]`` entries."""

    def _write_iostream_repo(self, tmp_path: Path) -> Path:
        repo = tmp_path
        (repo / "main.cpp").write_text(
            """#include <iostream>
#include <numbers>

void emit_messages() {
    std::cout << "stdout";
    std::cerr << "stderr";
    int x;
    std::cin >> x;
}

double get_pi() {
    return std::numbers::pi;
}
"""
        )
        return repo

    def test_std_cout_cerr_cin_emit_module_attr_ref(self, tmp_path: Path) -> None:
        """Each of ``std::cout`` / ``std::cerr`` / ``std::cin`` should
        produce a ``module_attr_ref`` edge whose dst lands on the cpp
        catalog's ``cout`` / ``cerr`` / ``cin`` attributes (declared under
        module ``std``, and reached through the catalogue's separator-folding
        qualified index)."""
        repo = self._write_iostream_repo(tmp_path)
        result = analyze_cpp(repo)
        assert not result.skipped

        attr_edges = [e for e in result.edges if e.edge_type == "module_attr_ref"]
        dsts = {e.dst for e in attr_edges}

        assert "cpp:std:0-0:cout:attribute" in dsts, (
            f"std::cout missing — emitted dsts: {sorted(dsts)}"
        )
        assert "cpp:std:0-0:cerr:attribute" in dsts
        assert "cpp:std:0-0:cin:attribute" in dsts

    def test_nested_qualified_identifier_resolves_to_leftmost_std(
        self, tmp_path: Path
    ) -> None:
        """``std::numbers::pi`` parses as a nested ``qualified_identifier``
        (outer ``scope=std`` / ``name=qualified_identifier(numbers::pi)``).
        The scoped_path walker must resolve the leftmost identifier
        (``std``) against the implicit-import map and emit one edge for
        the outer node — not double-emit for the inner one (the inner's
        leftmost is ``numbers`` which is not in the imports map)."""
        repo = self._write_iostream_repo(tmp_path)
        result = analyze_cpp(repo)
        assert not result.skipped

        attr_edges = [
            e for e in result.edges
            if e.edge_type == "module_attr_ref"
            and e.dst.endswith(":pi:attribute")
        ]
        # Exactly one edge for std::numbers::pi; the inner node's
        # leftmost ('numbers') is not in the imports map so the inner
        # qualified_identifier is correctly skipped.  The leftmost-
        # alias replacement dot-normalises the *module* path (``std::``
        # → ``std.``) but the attribute-name slot keeps its original
        # ``::`` separators throughout. This id USED TO MIX THEM —
        # ``cpp:std:0-0:std.numbers::pi:attribute`` — because
        # emit_module_attribute_refs rewrote only the path that came from
        # the imports map while the inner qualified_identifier text passed
        # through verbatim. That half-applied normalisation was the tell
        # that led to INV-rilit; one id now carries one convention.
        # Catalogue matching is unaffected in either spelling: the
        # qualified index folds separators through
        # ``normalize_module_separators``. The name slot now holds the last
        # component alone (``::`` cannot sit in it, ADR-0036 Ruling 1): the
        # name the boundary node took from the qualified spelling anyway.
        assert len(attr_edges) == 1
        assert attr_edges[0].dst == "cpp:std:0-0:pi:attribute"

    def test_call_site_qualified_identifier_does_not_double_emit(
        self, tmp_path: Path
    ) -> None:
        """A ``qualified_identifier`` that is the callee of a
        ``call_expression`` (``std::printf("x")``) is already covered
        by the ``calls`` pipeline and must NOT also produce a
        ``module_attr_ref`` edge."""
        repo = tmp_path
        (repo / "main.cpp").write_text(
            """#include <cstdio>

void use_printf() {
    std::printf("hello");
}
"""
        )
        result = analyze_cpp(repo)
        assert not result.skipped

        # The std::printf qualified_identifier is the callee — should be
        # excluded from module_attr_ref emission.
        bad = [
            e for e in result.edges
            if e.edge_type == "module_attr_ref"
            and "printf" in e.dst
        ]
        assert bad == [], (
            f"std::printf as callee was double-emitted as module_attr_ref: {bad}"
        )

    def test_namespace_alias_routes_to_real_module(self, tmp_path: Path) -> None:
        """``namespace fs = std::filesystem;`` followed by an attribute
        read through the alias must resolve to the underlying module
        per the namespace_aliases mapping the analyzer already extracts.
        The aliased module path is ``std::filesystem`` (dot-normalized
        to ``std.filesystem`` in the dst id)."""
        repo = tmp_path
        (repo / "main.cpp").write_text(
            """#include <filesystem>

namespace fs = std::filesystem;

void use_alias() {
    auto sep = fs::path::preferred_separator;
}
"""
        )
        result = analyze_cpp(repo)
        assert not result.skipped

        # The path alias should resolve through namespace_aliases. We
        # only assert that an attr edge naming the real module landed
        # — exact qname depends on grammar parse depth but the leftmost
        # alias must have been replaced with std::filesystem (INV-rilit:
        # the module keeps C++'s own separator rather than being dotted).
        edges = [
            e for e in result.edges
            if e.edge_type == "module_attr_ref"
            and e.dst.startswith("cpp:std::filesystem:0-0:")
        ]
        assert edges, (
            "namespace fs = std::filesystem alias did not resolve attribute dst — "
            f"all module_attr_ref dsts: "
            f"{[e.dst for e in result.edges if e.edge_type == 'module_attr_ref']}"
        )


class TestCppInheritanceExtraction:
    """Tests for C++ inheritance extraction (base_classes metadata).

    C++ uses single and multiple inheritance with access specifiers:
        class Dog : public Animal { };
        class Cat : Animal, public Printable { };
    The base_classes metadata enables the centralized inheritance linker.
    """

    def test_extracts_class_inheritance(self, tmp_path: Path) -> None:
        """Extracts base class from public inheritance."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "animal.cpp"
        cpp_file.write_text("""
class Animal {
public:
    virtual void speak() {}
};

class Dog : public Animal {
public:
    void speak() override {}
};
""")

        result = analyze_cpp(tmp_path)

        dog = next((s for s in result.symbols if s.name == "Dog"), None)
        assert dog is not None
        assert dog.meta is not None
        assert "base_classes" in dog.meta
        assert "Animal" in dog.meta["base_classes"]

    def test_extracts_private_inheritance(self, tmp_path: Path) -> None:
        """Extracts base class from private inheritance."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "impl.cpp"
        cpp_file.write_text("""
class Base {};
class Impl : private Base {};
""")

        result = analyze_cpp(tmp_path)

        impl = next((s for s in result.symbols if s.name == "Impl"), None)
        assert impl is not None
        assert impl.meta is not None
        assert "base_classes" in impl.meta
        assert "Base" in impl.meta["base_classes"]

    def test_extracts_multiple_inheritance(self, tmp_path: Path) -> None:
        """Extracts multiple base classes."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "multi.cpp"
        cpp_file.write_text("""
class Animal {};
class Printable {};
class Cat : public Animal, public Printable {};
""")

        result = analyze_cpp(tmp_path)

        cat = next((s for s in result.symbols if s.name == "Cat"), None)
        assert cat is not None
        assert cat.meta is not None
        assert "base_classes" in cat.meta
        assert "Animal" in cat.meta["base_classes"]
        assert "Printable" in cat.meta["base_classes"]

    def test_extracts_struct_inheritance(self, tmp_path: Path) -> None:
        """Extracts inheritance for struct (default public)."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "vec.cpp"
        cpp_file.write_text("""
struct BaseStruct { int x; };
struct Vector : BaseStruct { int y; };
""")

        result = analyze_cpp(tmp_path)

        vec = next((s for s in result.symbols if s.name == "Vector"), None)
        assert vec is not None
        assert vec.meta is not None
        assert "base_classes" in vec.meta
        assert "BaseStruct" in vec.meta["base_classes"]

    def test_extracts_qualified_base_class(self, tmp_path: Path) -> None:
        """Extracts qualified base class names (std::exception)."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "err.cpp"
        cpp_file.write_text("""
class MyError : public std::runtime_error {
    using std::runtime_error::runtime_error;
};
""")

        result = analyze_cpp(tmp_path)

        err = next((s for s in result.symbols if s.name == "MyError"), None)
        assert err is not None
        assert err.meta is not None
        assert "base_classes" in err.meta
        # Should extract the full qualified name
        assert "std::runtime_error" in err.meta["base_classes"]

    def test_no_base_classes_when_none(self, tmp_path: Path) -> None:
        """No base_classes when class has no inheritance."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "standalone.cpp"
        cpp_file.write_text("""
class Standalone {
    int value;
};
""")

        result = analyze_cpp(tmp_path)

        standalone = next((s for s in result.symbols if s.name == "Standalone"), None)
        assert standalone is not None
        # Either no meta or no base_classes key
        if standalone.meta:
            assert "base_classes" not in standalone.meta or standalone.meta["base_classes"] == []


class TestCppTemplateFunctionCalls:
    """Tests for C++ template function call detection.

    Template function calls like process<int>(42) produce a
    call_expression with a template_function child, which the
    current get_callee_name() doesn't handle.
    """

    def test_simple_template_call(self, tmp_path: Path) -> None:
        """process<int>(42) should create a call edge to process."""
        (tmp_path / "tmpl.cpp").write_text("""
template<typename T>
T process(T value) { return value; }

void caller() {
    int result = process<int>(42);
}
""")

        result = analyze_cpp(tmp_path)

        # Reported by its name without the template arguments; the shared
        # linkers bind it to the template.
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert [e.meta["callee_name"] for e in call_edges] == ["process"]
        assert [
            callee for kind, caller, callee, _, _ in _linked(tmp_path)
            if kind == "calls" and caller == "caller"
        ] == ["process"]

    def test_template_method_on_object(self, tmp_path: Path) -> None:
        """c.get<int>() should create a call edge to get.

        field_expression contains template_method which contains
        field_identifier. get_callee_name must look through template_method.
        """
        (tmp_path / "tmpl_method.cpp").write_text("""
class Container {
public:
    int get() { return 0; }
};

void caller() {
    Container c;
    int val = c.get<int>();
}
""")

        result = analyze_cpp(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1
        dst_names = [e.dst for e in call_edges]
        assert any("get" in d for d in dst_names)

    def test_qualified_template_call(self, tmp_path: Path) -> None:
        """NS::create<Widget>() should resolve via qualified_identifier."""
        (tmp_path / "ns_tmpl.cpp").write_text("""
namespace Factory {
    template<typename T>
    T create() { return T(); }
}

class Widget {};

void caller() {
    Widget w = Factory::create<Widget>();
}
""")

        result = analyze_cpp(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1
        assert any("create" in e.dst for e in call_edges)

    def test_pointer_return_template_call(self, tmp_path: Path) -> None:
        """Template function returning pointer (T*) should be extracted and resolved.

        Pointer return types wrap function_declarator inside pointer_declarator,
        which requires descending through the wrapper to find the name.
        """
        (tmp_path / "ptr.cpp").write_text("""
template<typename T>
T* make() { return new T(); }

class Obj {};

void caller() {
    Obj* o = make<Obj>();
}
""")

        result = analyze_cpp(tmp_path)

        func_names = {s.name for s in result.symbols if s.kind == "function"}
        assert "make" in func_names, f"make not found in symbols: {func_names}"

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert any("make" in e.dst for e in call_edges)

    def test_reference_return_function(self, tmp_path: Path) -> None:
        """Functions returning references (T&) should be extracted as symbols."""
        (tmp_path / "ref.cpp").write_text("""
class Config {};
Config global_config;

Config& get_config() { return global_config; }

void caller() {
    Config& c = get_config();
}
""")

        result = analyze_cpp(tmp_path)

        func_names = {s.name for s in result.symbols if s.kind == "function"}
        assert "get_config" in func_names

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert any("get_config" in e.dst for e in call_edges)

    def test_template_call_cross_file(self, tmp_path: Path) -> None:
        """Template calls should resolve across files."""
        (tmp_path / "util.cpp").write_text("""
template<typename T>
T clamp(T val, T lo, T hi) {
    if (val < lo) return lo;
    if (val > hi) return hi;
    return val;
}
""")
        (tmp_path / "main.cpp").write_text("""
template<typename T>
T clamp(T val, T lo, T hi);

void process() {
    int x = clamp<int>(50, 0, 100);
}
""")

        result = analyze_cpp(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1
        # Should resolve to util.cpp definition, not main.cpp declaration
        assert any("clamp" in e.dst for e in call_edges)


class TestCppStackConstruction:
    """Tests for stack object construction detection.

    In C++, stack-allocated objects like ``Widget w;`` or ``Widget w(42);``
    invoke constructors but don't produce ``call_expression`` or
    ``new_expression`` nodes. Only explicit ``new`` was previously detected.
    """

    def test_default_construction(self, tmp_path: Path) -> None:
        """``Widget w;`` should create an instantiates edge to Widget."""
        (tmp_path / "stack.cpp").write_text("""
class Widget {};

void caller() {
    Widget w;
}
""")

        result = analyze_cpp(tmp_path)

        # Reported as an ``instantiates`` stub of the type as written; the
        # shared linkers bind it to the class the name means.
        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert [(e.is_resolved, e.meta["callee_name"], e.meta["argument_count"])
                for e in inst_edges] == [(False, "Widget", 0)]
        assert [
            callee for kind, caller, callee, _, _ in _linked(tmp_path)
            if kind == "instantiates" and caller == "caller"
        ] == ["Widget"]

    def test_direct_construction_with_args(self, tmp_path: Path) -> None:
        """``Config c(1, 2);`` should create an instantiates edge."""
        (tmp_path / "direct.cpp").write_text("""
class Config {
public:
    Config(int a, int b) {}
};

void caller() {
    Config c(1, 2);
}
""")

        result = analyze_cpp(tmp_path)

        # One stub with the argument count; the linkers bind the class and
        # draw a ``calls`` edge to the one constructor that takes two
        # arguments (marked ``call_construct="constructor"``, asserted in
        # test_cpp_overload_arity).
        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert [(e.meta["callee_name"], e.meta["argument_count"]) for e in inst_edges] == [
            ("Config", 2),
        ]
        linked = _linked(tmp_path)
        assert [
            callee for kind, caller, callee, _, _ in linked
            if kind == "instantiates" and caller == "caller"
        ] == ["Config"]
        assert [
            callee for kind, caller, callee, _, _ in linked
            if kind == "calls" and caller == "caller"
        ] == ["Config::Config"]
        # The stub is an ``instantiates`` stub (``make_unresolved_edge``),
        # whose evidence is ``ast_new`` for every form of construction.
        assert {e.evidence_type for e in inst_edges} == {"ast_new"}

    def test_brace_initialization(self, tmp_path: Path) -> None:
        """``Widget w{};`` should create an instantiates edge."""
        (tmp_path / "brace.cpp").write_text("""
class Widget {};

void caller() {
    Widget w{};
}
""")

        result = analyze_cpp(tmp_path)

        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert len(inst_edges) == 1
        assert "Widget" in inst_edges[0].dst

    def test_compound_literal(self, tmp_path: Path) -> None:
        """``Widget{42}`` as an expression should create an instantiates edge."""
        (tmp_path / "compound.cpp").write_text("""
class Widget {};

void process(Widget w) {}

void caller() {
    process(Widget{42});
}
""")

        result = analyze_cpp(tmp_path)

        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert any("Widget" in e.dst for e in inst_edges)

    def test_no_false_positive_primitive(self, tmp_path: Path) -> None:
        """``int x;`` should NOT create an instantiates edge."""
        (tmp_path / "prim.cpp").write_text("""
void caller() {
    int x = 0;
    double y = 1.0;
}
""")

        result = analyze_cpp(tmp_path)

        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert len(inst_edges) == 0

    def test_cross_file_construction(self, tmp_path: Path) -> None:
        """Stack construction should resolve to class in another file."""
        (tmp_path / "service.cpp").write_text("""
class Service {
public:
    void run() {}
};
""")
        (tmp_path / "main.cpp").write_text("""
class Service;

void start() {
    Service svc;
}
""")

        result = analyze_cpp(tmp_path)

        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert len(inst_edges) >= 1
        assert any("Service" in e.dst for e in inst_edges)

    def test_qualified_type_construction(self, tmp_path: Path) -> None:
        """``ui::Button btn;`` should create an instantiates edge.

        Namespace-qualified types in declarations use ``qualified_identifier``
        instead of ``type_identifier``. The handler must extract the
        inner type_identifier from the qualified node.
        """
        (tmp_path / "widgets.cpp").write_text("""
namespace ui {
class Button {
public:
    void click() {}
};
}
""")
        (tmp_path / "main.cpp").write_text("""
namespace ui { class Button; }

void test() {
    ui::Button btn;
}
""")

        result = analyze_cpp(tmp_path)

        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert len(inst_edges) >= 1
        assert any("Button" in e.dst for e in inst_edges)


class TestCppStructEnumDefinitionOnly:
    """Tests that only struct/enum definitions (with bodies) produce symbols.

    Same fix as C: references like ``struct stat sb;`` and forward
    declarations ``struct Foo;`` should not create struct symbols.
    """

    def test_struct_definition_creates_symbol(self, tmp_path: Path) -> None:
        """struct Point { ... } → creates struct symbol."""
        (tmp_path / "types.cpp").write_text("""
struct Point {
    int x;
    int y;
};
""")
        result = analyze_cpp(tmp_path)
        structs = [s for s in result.symbols if s.kind == "struct"]
        assert len(structs) == 1
        assert structs[0].name == "Point"

    def test_struct_reference_does_not_create_symbol(self, tmp_path: Path) -> None:
        """struct stat sb; → does NOT create struct symbol."""
        (tmp_path / "main.cpp").write_text("""
void process() {
    struct stat sb;
}
""")
        result = analyze_cpp(tmp_path)
        structs = [s for s in result.symbols if s.kind == "struct"]
        assert len(structs) == 0, (
            f"Struct references should not create symbols, "
            f"found: {[s.name for s in structs]}"
        )

    def test_enum_definition_creates_symbol(self, tmp_path: Path) -> None:
        """enum Color { RED, GREEN } → creates enum symbol."""
        (tmp_path / "types.cpp").write_text("""
enum Color { RED, GREEN, BLUE };
""")
        result = analyze_cpp(tmp_path)
        enums = [s for s in result.symbols if s.kind == "enum"]
        assert len(enums) == 1
        assert enums[0].name == "Color"

    def test_enum_reference_does_not_create_symbol(self, tmp_path: Path) -> None:
        """enum Color c; → does NOT create enum symbol."""
        (tmp_path / "main.cpp").write_text("""
void process() {
    enum Color c;
}
""")
        result = analyze_cpp(tmp_path)
        enums = [s for s in result.symbols if s.kind == "enum"]
        assert len(enums) == 0, (
            f"Enum references should not create symbols, "
            f"found: {[s.name for s in enums]}"
        )


class TestCppDispatchTableEdges:
    """Tests for function pointer dispatch table detection in C++.

    C++ codebases use the same dispatch table patterns as C:
    static struct Foo table[] = { { "name", func_ptr }, ... };
    These function pointer references create dispatches_to edges.
    """

    def test_dispatch_table_creates_edges(self, tmp_path: Path) -> None:
        """Function pointers in static array initializers create edges."""
        (tmp_path / "dispatch.cpp").write_text("""
int cmd_add(int argc, char **argv) { return 0; }
int cmd_commit(int argc, char **argv) { return 0; }
int cmd_status(int argc, char **argv) { return 0; }

struct cmd_struct {
    const char *name;
    int (*fn)(int, char **);
};

static struct cmd_struct commands[] = {
    { "add", cmd_add },
    { "commit", cmd_commit },
    { "status", cmd_status },
};

int run_builtin(struct cmd_struct *p) {
    return p->fn(0, 0);
}
""")
        result = analyze_cpp(tmp_path)

        func_names = [s.name for s in result.symbols if s.kind == "function"]
        assert "cmd_add" in func_names
        assert "cmd_commit" in func_names
        assert "cmd_status" in func_names

        ref_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        ref_dsts = {e.dst for e in ref_edges}
        cmd_add_id = next(s.id for s in result.symbols if s.name == "cmd_add")
        cmd_commit_id = next(s.id for s in result.symbols if s.name == "cmd_commit")
        cmd_status_id = next(s.id for s in result.symbols if s.name == "cmd_status")

        assert cmd_add_id in ref_dsts
        assert cmd_commit_id in ref_dsts
        assert cmd_status_id in ref_dsts

        # Verify evidence type and confidence
        for e in ref_edges:
            assert e.evidence_type == "dispatch_table_initializer"
            assert 0.6 <= e.confidence <= 0.85

    def test_dispatch_table_cross_file(self, tmp_path: Path) -> None:
        """Dispatch table references functions defined in other files."""
        (tmp_path / "cmds.cpp").write_text("""
int cmd_help(int argc, char **argv) { return 0; }
""")
        (tmp_path / "main.cpp").write_text("""
int cmd_help(int, char **);

struct entry { const char *name; int (*fn)(int, char **); };

static struct entry table[] = {
    { "help", cmd_help },
};
""")
        result = analyze_cpp(tmp_path)

        ref_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        assert len(ref_edges) >= 1
        cmd_help_sym = next(
            (s for s in result.symbols if s.name == "cmd_help" and s.kind == "function"),
            None,
        )
        assert cmd_help_sym is not None
        assert any(e.dst == cmd_help_sym.id for e in ref_edges)

    def test_non_function_identifiers_not_linked(self, tmp_path: Path) -> None:
        """Constants and macros in initializers don't create false edges."""
        (tmp_path / "dispatch.cpp").write_text("""
int cmd_run(int argc, char **argv) { return 0; }

#define FLAG_SETUP 1

struct entry {
    const char *name;
    int (*fn)(int, char **);
    int flags;
};

static struct entry table[] = {
    { "run", cmd_run, FLAG_SETUP },
};
""")
        result = analyze_cpp(tmp_path)

        ref_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        ref_dsts = {e.dst for e in ref_edges}
        cmd_run_id = next(s.id for s in result.symbols if s.name == "cmd_run")
        assert cmd_run_id in ref_dsts
        # FLAG_SETUP should not create an edge (it's a macro, not a function)
        assert len(ref_edges) == 1

    def test_duplicate_function_refs_deduplicated(self, tmp_path: Path) -> None:
        """Same function appearing multiple times in table gets one edge."""
        (tmp_path / "dispatch.cpp").write_text("""
int handler(int argc, char **argv) { return 0; }

struct entry { const char *name; int (*fn)(int, char **); };

static struct entry table[] = {
    { "first", handler },
    { "second", handler },
    { "third", handler },
};
""")
        result = analyze_cpp(tmp_path)

        ref_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        assert len(ref_edges) == 1

    def test_non_function_symbol_not_linked(self, tmp_path: Path) -> None:
        """Struct names in initializers don't create dispatch edges.

        When a known symbol (e.g. a struct) appears in an initializer list,
        it must not produce a dispatches_to edge since it isn't a function.
        """
        (tmp_path / "dispatch.cpp").write_text("""
int real_func(int argc, char **argv) { return 0; }

struct Config {
    int value;
};

struct entry { const char *name; int (*fn)(int, char **); };

static struct entry table[] = {
    { "real", real_func },
};

/* Config is a known symbol but not a function — should not be linked.
   We put Config's name in a second table to test the non-function filter. */
struct meta_entry { const char *name; const char *tag; };

static struct meta_entry meta[] = {
    { "cfg", "Config" },
};
""")
        result = analyze_cpp(tmp_path)

        ref_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        # Only real_func should be linked (Config is a struct, not a function)
        assert len(ref_edges) == 1
        real_func_id = next(s.id for s in result.symbols if s.name == "real_func")
        assert ref_edges[0].dst == real_func_id


class TestCppDispatchTableVariableReferences:
    """Tests for uses_dispatch_table edges in C++.

    When a function references a dispatch table variable in its body,
    a uses_dispatch_table edge connects the function to the table.
    """

    def test_function_referencing_dispatch_table(self, tmp_path: Path) -> None:
        """A function that references a dispatch table variable gets an edge."""
        (tmp_path / "dispatch.cpp").write_text("""
int cmd_add(int argc, char **argv) { return 0; }
int cmd_rm(int argc, char **argv) { return 0; }

struct cmd_struct {
    const char *name;
    int (*fn)(int, char **);
};

static struct cmd_struct commands[] = {
    { "add", cmd_add },
    { "rm", cmd_rm },
};

int run_command(const char *name) {
    for (int i = 0; commands[i].name; i++) {
        if (strcmp(commands[i].name, name) == 0)
            return commands[i].fn(0, 0);
    }
    return -1;
}
""")
        result = analyze_cpp(tmp_path)

        table_edges = [e for e in result.edges if e.edge_type == "references"]
        assert len(table_edges) >= 1
        run_cmd_sym = next(
            (s for s in result.symbols if s.name == "run_command"),
            None,
        )
        assert run_cmd_sym is not None
        assert any(e.src == run_cmd_sym.id for e in table_edges)

        for e in table_edges:
            assert e.evidence_type == "dispatch_table_reference"
            assert e.confidence == 0.85

    def test_multiple_functions_reference_same_table(self, tmp_path: Path) -> None:
        """Multiple functions referencing the same table each get an edge."""
        (tmp_path / "dispatch.cpp").write_text("""
int handler_a(int argc, char **argv) { return 0; }

struct entry { const char *name; int (*fn)(int, char **); };

static struct entry table[] = {
    { "a", handler_a },
};

int lookup(const char *n) {
    return table[0].fn(0, 0);
}

void print_table() {
    for (int i = 0; table[i].name; i++) {}
}
""")
        result = analyze_cpp(tmp_path)

        table_edges = [e for e in result.edges if e.edge_type == "references"]
        srcs = {e.src for e in table_edges}
        lookup_sym = next(s for s in result.symbols if s.name == "lookup")
        print_sym = next(s for s in result.symbols if s.name == "print_table")
        assert lookup_sym.id in srcs
        assert print_sym.id in srcs

    def test_no_false_refs_from_unrelated_functions(self, tmp_path: Path) -> None:
        """Functions that don't reference the table get no edge."""
        (tmp_path / "dispatch.cpp").write_text("""
int cmd_x(int argc, char **argv) { return 0; }

struct entry { const char *name; int (*fn)(int, char **); };

static struct entry table[] = {
    { "x", cmd_x },
};

int unrelated() {
    return 42;
}
""")
        result = analyze_cpp(tmp_path)

        table_edges = [e for e in result.edges if e.edge_type == "references"]
        unrelated_sym = next(s for s in result.symbols if s.name == "unrelated")
        assert not any(e.src == unrelated_sym.id for e in table_edges)


class TestCppDocstrings:
    """Tests for Doxygen comment extraction via populate_docstrings_from_tree."""

    def test_doxygen_block_comment_on_function(self, tmp_path: Path) -> None:
        """Extracts Doxygen block comment preceding a function."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "/** Computes the factorial. */\n"
            "int factorial(int n) {\n"
            "    return n <= 1 ? 1 : n * factorial(n - 1);\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)
        func = next((s for s in result.symbols if s.name == "factorial"), None)
        assert func is not None
        assert func.docstring == "Computes the factorial."

    def test_doxygen_line_comment_on_function(self, tmp_path: Path) -> None:
        """Extracts Doxygen /// line comment preceding a function."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "/// Adds two integers.\n"
            "int add(int a, int b) { return a + b; }\n"
        )
        result = analyze_cpp(tmp_path)
        func = next((s for s in result.symbols if s.name == "add"), None)
        assert func is not None
        assert func.docstring == "Adds two integers."

    def test_doxygen_on_class(self, tmp_path: Path) -> None:
        """Extracts Doxygen comment preceding a class."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "/** Represents a widget. */\n"
            "class Widget {\n"
            "public:\n"
            "    void draw();\n"
            "};\n"
        )
        result = analyze_cpp(tmp_path)
        cls = next((s for s in result.symbols if s.name == "Widget"), None)
        assert cls is not None
        assert cls.docstring == "Represents a widget."

    def test_no_comment_no_docstring(self, tmp_path: Path) -> None:
        """Function without preceding comment has no docstring."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "int main() { return 0; }\n"
        )
        result = analyze_cpp(tmp_path)
        func = next((s for s in result.symbols if s.name == "main"), None)
        assert func is not None
        assert func.docstring is None


class TestCppFunctionPointerReferences:
    """Tests for &function pointer references in C++ (INV-dinur)."""

    def test_address_of_function(self, tmp_path: Path) -> None:
        """&process should create a references edge."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "void process(int x) {}\n"
            "\n"
            "void run() {\n"
            "    auto fp = &process;\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)
        ref_edges = [
            e for e in result.edges
            if e.edge_type == "references" and "run" in e.src and "process" in e.dst
        ]
        assert len(ref_edges) == 1
        assert ref_edges[0].evidence_type == "function_pointer"

    def test_qualified_function_pointer(self, tmp_path: Path) -> None:
        """&Class::method should create a references edge."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "class App {\n"
            "public:\n"
            "    static void handler(int x) {}\n"
            "};\n"
            "\n"
            "void run() {\n"
            "    auto fp = &App::handler;\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)
        ref_edges = [
            e for e in result.edges
            if e.edge_type == "references" and "run" in e.src and "handler" in e.dst
        ]
        assert len(ref_edges) == 1

    def test_cross_file_function_pointer(self, tmp_path: Path) -> None:
        """&func referencing a function in another file."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "utils.cpp").write_text(
            "void helper() {}\n"
        )
        (tmp_path / "main.cpp").write_text(
            "void helper();\n"
            "void run() {\n"
            "    auto fp = &helper;\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)
        ref_edges = [
            e for e in result.edges
            if e.edge_type == "references" and "run" in e.src and "helper" in e.dst
        ]
        assert len(ref_edges) >= 1

    def test_no_reference_for_unknown_function(self, tmp_path: Path) -> None:
        """&unknown should not create a references edge."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "void run() {\n"
            "    auto fp = &unknown_func;\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)
        ref_edges = [
            e for e in result.edges
            if e.edge_type == "references" and "run" in e.src
        ]
        assert len(ref_edges) == 0


class TestCallbackArgDetection:
    """Function pointer arguments in C++ calls (std::thread, etc.)."""

    def test_pthread_create_callback(self, tmp_path: Path) -> None:
        """pthread_create(tid, attr, worker, arg) → edge to worker."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "void* worker(void* arg) { return nullptr; }\n"
            "\n"
            "void run() {\n"
            "    pthread_t tid;\n"
            "    pthread_create(&tid, nullptr, worker, nullptr);\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)
        # Reported as a call of ``worker`` (a bare stub); the shared linkers
        # bind it to the function the name means.
        cb_edges = [
            e for e in result.edges
            if "run" in e.src and (e.meta or {}).get("callee_name") == "worker"
        ]
        assert [(e.is_resolved, e.meta.get("call_construct")) for e in cb_edges] == [
            (False, None),
        ]
        assert ("calls", "run", "worker", "main.cpp", "same_module") in _linked(tmp_path)

    def test_no_false_positive_for_variables(self, tmp_path: Path) -> None:
        """Variable args should NOT create callback edges."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text(
            "void process(int x) {}\n"
            "\n"
            "void run() {\n"
            "    int count = 5;\n"
            "    process(count);\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)
        cb_edges = [
            e for e in result.edges
            if e.evidence_type == "function_pointer_arg"
        ]
        assert len(cb_edges) == 0


@pytest.mark.skipif(
    not is_cpp_tree_sitter_available(),
    reason="tree-sitter-cpp not available",
)
class TestCppFieldTypeResolution:
    """Tests for this->field->method() resolution via class_field_types."""

    def test_extract_field_types_basic(self, tmp_path: Path) -> None:
        """Extract field types from a class body."""
        import tree_sitter
        import tree_sitter_cpp as tscpp

        parser = tree_sitter.Parser(tree_sitter.Language(tscpp.language()))
        code = b"""
class Controller {
    Repo* _repo;
    Cache _cache;
    int _count;
};
"""
        tree = parser.parse(code)
        class_node = tree.root_node.children[0]
        fields = _extract_field_types_cpp(class_node, code)
        assert fields == {"_repo": "Repo", "_cache": "Cache"}
        assert "_count" not in fields  # primitives skipped

    def test_extract_field_types_template(self, tmp_path: Path) -> None:
        """Template types extract the inner type argument."""
        import tree_sitter
        import tree_sitter_cpp as tscpp

        parser = tree_sitter.Parser(tree_sitter.Language(tscpp.language()))
        code = b"""
class Ctrl {
    std::unique_ptr<Db> _db;
    std::vector<Item> _items;
};
"""
        tree = parser.parse(code)
        class_node = tree.root_node.children[0]
        fields = _extract_field_types_cpp(class_node, code)
        assert fields["_db"] == "Db"
        # A vector's members are its own, not an element's: the field is a
        # ``std::vector<Item>`` (it was recorded as ``Item``).
        assert fields["_items"] == "std::vector<Item>"

    def test_this_field_method_call(self, tmp_path: Path) -> None:
        """this->_repo->save() resolves through field type registry."""
        (tmp_path / "main.cpp").write_text(
            "class Repo {\n"
            "public:\n"
            "    void save() {}\n"
            "};\n"
            "\n"
            "class Service {\n"
            "public:\n"
            "    void save() {}\n"
            "};\n"
            "\n"
            "class Controller {\n"
            "    Repo* _repo;\n"
            "public:\n"
            "    void run() {\n"
            "        this->_repo->save();\n"
            "    }\n"
            "};\n"
        )
        result = analyze_cpp(tmp_path)

        # Should resolve this->_repo->save() to Repo::save, not Service::save
        named = {s.id: s.name for s in result.symbols}
        assert [
            (named.get(e.dst), e.resolved_by) for e in result.edges
            if e.edge_type == "calls" and "run" in e.src
        ] == [("Repo::save", "receiver_type")]
        assert ("calls", "Controller::run", "Repo::save", "main.cpp", "receiver_type") in (
            _linked(tmp_path)
        )

    def test_chained_field_resolution(self, tmp_path: Path) -> None:
        """this->_inner->_db->query() resolves through multiple field hops."""
        (tmp_path / "main.cpp").write_text(
            "class Db {\n"
            "public:\n"
            "    void query() {}\n"
            "};\n"
            "\n"
            "class Inner {\n"
            "    Db* _db;\n"
            "};\n"
            "\n"
            "class Outer {\n"
            "    Inner* _inner;\n"
            "public:\n"
            "    void run() {\n"
            "        this->_inner->_db->query();\n"
            "    }\n"
            "};\n"
        )
        result = analyze_cpp(tmp_path)

        named = {s.id: s.name for s in result.symbols}
        assert [
            (named.get(e.dst), e.resolved_by) for e in result.edges
            if e.edge_type == "calls" and "run" in e.src
        ] == [("Db::query", "receiver_type")]
        assert any(
            kind == "calls" and callee == "Db::query" and mark == "receiver_type"
            for kind, _, callee, _, mark in _linked(tmp_path)
        )

    def test_non_this_receiver_falls_through(self, tmp_path: Path) -> None:
        """Non-this receivers use normal resolution, not field chain."""
        (tmp_path / "main.cpp").write_text(
            "class Svc {\n"
            "public:\n"
            "    void run() {}\n"
            "};\n"
            "\n"
            "void doStuff(Svc* s) {\n"
            "    s->run();\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)

        chain_edges = [
            e for e in result.edges
            if (e.evidence_type == "ast_call" and e.meta.get("call_construct") == "method" and e.meta.get("receiver") == "field_chain")
        ]
        assert len(chain_edges) == 0

    def test_class_field_types_populated(self, tmp_path: Path) -> None:
        """CppAnalyzer populates class_field_types in Pass 1."""
        (tmp_path / "main.cpp").write_text(
            "class Repo {\n"
            "public:\n"
            "    void save() {}\n"
            "};\n"
            "\n"
            "class Controller {\n"
            "    Repo* _repo;\n"
            "    int _count;\n"
            "};\n"
        )
        result = analyze_cpp(tmp_path)

        # Verify symbols were extracted
        ctrl = next((s for s in result.symbols if s.name == "Controller"), None)
        assert ctrl is not None

    def test_self_keywords_is_this(self) -> None:
        """CppAnalyzer uses 'this' as self keyword."""
        from hypergumbo_lang_mainstream.cpp import CppAnalyzer
        assert "this" in CppAnalyzer.self_keywords

    def test_struct_field_types(self, tmp_path: Path) -> None:
        """Field types are extracted from structs too."""
        (tmp_path / "main.cpp").write_text(
            "struct Db {\n"
            "    void query() {}\n"
            "};\n"
            "\n"
            "struct App {\n"
            "    Db* _db;\n"
            "    void run() {\n"
            "        this->_db->query();\n"
            "    }\n"
            "};\n"
        )
        result = analyze_cpp(tmp_path)

        named = {s.id: s.name for s in result.symbols}
        assert [
            (named.get(e.dst), e.resolved_by) for e in result.edges
            if e.edge_type == "calls" and "run" in e.src
        ] == [("Db::query", "receiver_type")]
        assert any(
            kind == "calls" and callee == "Db::query" and mark == "receiver_type"
            for kind, _, callee, _, mark in _linked(tmp_path)
        )

    def test_extract_field_types_qualified_no_template(self, tmp_path: Path) -> None:
        """Qualified type without template args uses last type_identifier."""
        import tree_sitter
        import tree_sitter_cpp as tscpp

        parser = tree_sitter.Parser(tree_sitter.Language(tscpp.language()))
        code = b"""
class Ctrl {
    MyNs::MyClass _obj;
};
"""
        tree = parser.parse(code)
        class_node = tree.root_node.children[0]
        fields = _extract_field_types_cpp(class_node, code)
        # The type as written, namespace kept: the linkers read it from the
        # caller's place (ADR-0064).
        assert "_obj" in fields
        assert fields["_obj"] == "MyNs::MyClass"

    def test_resolve_chain_no_enclosing_class(self, tmp_path: Path) -> None:
        """_resolve_cpp_field_chain returns None when no enclosing class."""
        import tree_sitter
        import tree_sitter_cpp as tscpp

        parser = tree_sitter.Parser(tree_sitter.Language(tscpp.language()))
        code = b"""
void freeFunc() {
    this->_x->foo();
}
"""
        tree = parser.parse(code)
        # Find the field_expression inside the call
        func_def = tree.root_node.children[0]
        # Navigate: function_definition > compound_statement > expression_statement
        #           > call_expression > field_expression > field_expression (receiver)
        body = func_def.child_by_field_name("body")
        assert body is not None
        expr_stmt = body.children[1]  # skip '{'
        call = expr_stmt.children[0]
        top_field = call.child_by_field_name("function")
        assert top_field is not None and top_field.type == "field_expression"
        receiver = top_field.child_by_field_name("argument")
        assert receiver is not None

        result = _resolve_cpp_field_chain(
            receiver, code, {"SomeClass": {"_x": "Foo"}}, None,
        )
        assert result is None  # no enclosing class

    def test_resolve_chain_root_not_this(self, tmp_path: Path) -> None:
        """_resolve_cpp_field_chain returns None when root is not 'this'."""
        import tree_sitter
        import tree_sitter_cpp as tscpp

        parser = tree_sitter.Parser(tree_sitter.Language(tscpp.language()))
        code = b"""
class Ctrl {
    void run() {
        obj->_x->foo();
    }
};
"""
        tree = parser.parse(code)
        # Navigate to the receiver field_expression
        class_node = tree.root_node.children[0]
        body_node = None
        for child in class_node.children:
            if child.type == "field_declaration_list":
                body_node = child
                break
        assert body_node is not None
        func_def = None
        for child in body_node.children:
            if child.type == "function_definition":
                func_def = child
                break
        assert func_def is not None
        compound = func_def.child_by_field_name("body")
        assert compound is not None
        expr_stmt = compound.children[1]
        call = expr_stmt.children[0]
        top_field = call.child_by_field_name("function")
        assert top_field is not None
        receiver = top_field.child_by_field_name("argument")
        assert receiver is not None

        result = _resolve_cpp_field_chain(
            receiver, code, {"Ctrl": {"_x": "Foo"}}, "Ctrl",
        )
        assert result is None  # root is "obj", not "this"

    def test_resolve_chain_unknown_class_in_registry(
        self, tmp_path: Path,
    ) -> None:
        """_resolve_cpp_field_chain returns None for unknown class."""
        import tree_sitter
        import tree_sitter_cpp as tscpp

        parser = tree_sitter.Parser(tree_sitter.Language(tscpp.language()))
        code = b"""
class Ctrl {
    void run() {
        this->_x->foo();
    }
};
"""
        tree = parser.parse(code)
        class_node = tree.root_node.children[0]
        body_node = None
        for child in class_node.children:
            if child.type == "field_declaration_list":
                body_node = child
                break
        assert body_node is not None
        func_def = None
        for child in body_node.children:
            if child.type == "function_definition":
                func_def = child
                break
        assert func_def is not None
        compound = func_def.child_by_field_name("body")
        assert compound is not None
        expr_stmt = compound.children[1]
        call = expr_stmt.children[0]
        top_field = call.child_by_field_name("function")
        assert top_field is not None
        receiver = top_field.child_by_field_name("argument")
        assert receiver is not None

        # Empty registry — Ctrl not found
        result = _resolve_cpp_field_chain(receiver, code, {}, "Ctrl")
        assert result is None

    def test_resolve_chain_unknown_field_in_registry(
        self, tmp_path: Path,
    ) -> None:
        """_resolve_cpp_field_chain returns None for unknown field."""
        import tree_sitter
        import tree_sitter_cpp as tscpp

        parser = tree_sitter.Parser(tree_sitter.Language(tscpp.language()))
        code = b"""
class Ctrl {
    void run() {
        this->_x->foo();
    }
};
"""
        tree = parser.parse(code)
        class_node = tree.root_node.children[0]
        body_node = None
        for child in class_node.children:
            if child.type == "field_declaration_list":
                body_node = child
                break
        assert body_node is not None
        func_def = None
        for child in body_node.children:
            if child.type == "function_definition":
                func_def = child
                break
        assert func_def is not None
        compound = func_def.child_by_field_name("body")
        assert compound is not None
        expr_stmt = compound.children[1]
        call = expr_stmt.children[0]
        top_field = call.child_by_field_name("function")
        assert top_field is not None
        receiver = top_field.child_by_field_name("argument")
        assert receiver is not None

        # Ctrl exists but _x field not registered
        result = _resolve_cpp_field_chain(
            receiver, code, {"Ctrl": {"_y": "Other"}}, "Ctrl",
        )
        assert result is None

    def test_get_enclosing_class_returns_none_for_free_function(
        self,
    ) -> None:
        """_get_enclosing_class returns None for free functions."""
        import tree_sitter
        import tree_sitter_cpp as tscpp

        parser = tree_sitter.Parser(tree_sitter.Language(tscpp.language()))
        code = b"void freeFunc() { int x = 1; }"
        tree = parser.parse(code)
        # The function body statement node has no class ancestor
        func_def = tree.root_node.children[0]
        body = func_def.child_by_field_name("body")
        assert body is not None
        result = _get_enclosing_class(body, code)
        assert result is None


class TestCppStdlibMethodGuard:
    """Tests for C++ stdlib method blocklist.

    Common STL container methods (clear, push_back, resize, etc.) called
    via member syntax (obj.clear()) must not resolve to project functions
    with the same name when the receiver type is unknown.
    """

    def test_stdlib_method_not_resolved_to_project_function(self, tmp_path: Path) -> None:
        """v.clear() must not resolve to a project-level clear() function."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        cpp_file = tmp_path / "main.cpp"
        cpp_file.write_text("""
#include <vector>

void clear() {}

void process() {
    std::vector<int> v;
    v.push_back(1);
    v.clear();
    v.resize(10);
}
""")

        result = analyze_cpp(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]

        # process() should NOT have edges to clear(), push_back(), resize()
        for edge in call_edges:
            if "process" in edge.src:
                assert "clear" not in edge.dst or (not (edge.evidence_type == "ast_call" and edge.meta.get("call_construct") == "function")), (
                    f"v.clear() should not resolve to project clear(). Edge: {edge}"
                )


class TestCppSameClassPreference:
    """Tests for same-class method preference in bare call resolution."""

    def test_bare_call_prefers_same_class(self, tmp_path: Path) -> None:
        """Initialize() inside Parser::parse prefers Parser::Initialize."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "parser.cpp").write_text("""
class Parser {
public:
    void Initialize() {}
    void parse() {
        Initialize();
    }
};

class Packager {
public:
    void Initialize() {}
};
""")

        result = analyze_cpp(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        init_edges = [e for e in call_edges if "parse" in e.src and "Initialize" in e.dst]

        assert len(init_edges) == 1, f"Expected 1 Initialize edge from parse, got {init_edges}"
        # Should resolve to Parser::Initialize, not Packager::Initialize
        assert "Parser" in init_edges[0].dst, (
            f"Expected Parser::Initialize, got {init_edges[0].dst}"
        )


class TestCppBareMethodMagnetGate:
    """INV-fahub: a BARE call (implicit-``this`` / a chained receiver whose
    receiver token was dropped) that only weak-suffix-matches a DIFFERENT
    class's method must NOT bind a resolved ``calls`` edge to that unrelated
    method (the cross-class magnet: dozens of call sites -> one arbitrary
    def). It defers to the inherited_calls Site-1 walker via an unresolved
    edge stamped with ``enclosing_class``. Free functions and same-class
    implicit-``this`` calls are unaffected.
    """

    def test_bare_cross_class_method_deferred_not_misbound(
        self, tmp_path: Path
    ) -> None:
        """A bare ``purge()`` in ``AccountController::boot`` suffix-matches
        the unrelated ``ActivityPubClient::purge``. It must NOT bind resolved;
        instead an unresolved edge carrying ``enclosing_class`` is emitted."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "client.cpp").write_text(
            "class ActivityPubClient {\n"
            "public:\n"
            "    void purge() {}\n"
            "};\n"
        )
        (tmp_path / "controller.cpp").write_text(
            "class AccountController {\n"
            "public:\n"
            "    void boot() {\n"
            "        purge();\n"
            "    }\n"
            "};\n"
        )
        result = analyze_cpp(tmp_path)
        client_purge = next(
            s for s in result.symbols
            if s.name == "ActivityPubClient::purge" and s.kind == "method"
        )
        misbinds = [
            e for e in result.edges
            if e.edge_type == "calls" and e.dst == client_purge.id
            and "boot" in e.src and e.is_resolved
        ]
        assert misbinds == [], f"bare purge() misbound: {misbinds}"
        deferred = [
            e for e in result.edges
            if e.edge_type == "calls" and "boot" in e.src
            and not e.is_resolved and "purge" in e.dst
        ]
        assert len(deferred) == 1, [
            (e.dst, e.is_resolved) for e in result.edges if "boot" in e.src
        ]
        assert (deferred[0].meta or {}).get("enclosing_class") == "AccountController"

    def test_bare_free_function_call_still_resolves(
        self, tmp_path: Path
    ) -> None:
        """Recall guard: a bare call to a free FUNCTION (not a method) still
        binds a resolved ``calls`` edge through the same resolver path — the
        magnet gate defers only cross-class *methods*."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "util.cpp").write_text(
            "int compute() { return 42; }\n"
        )
        (tmp_path / "worker.cpp").write_text(
            "class Worker {\n"
            "public:\n"
            "    void run() {\n"
            "        compute();\n"
            "    }\n"
            "};\n"
        )
        # The analyzer reports it with its class (``enclosing_class``); the
        # shared linkers find no ``compute`` on ``Worker`` and bind the free
        # function the name means from the caller's place.
        assert [
            (callee, mark) for kind, caller, callee, _, mark in _linked(tmp_path)
            if kind == "calls" and caller == "Worker::run"
        ] == [("compute", "same_module")]


class TestCppStableId:
    """Tests for stable_id computation in C++ (ADR-0035 §1)."""

    def test_function_has_stable_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "example.cpp").write_text(
            "int add(int a, int b) { return a + b; }\n"
        )
        result = analyze_cpp(tmp_path)
        func = next(s for s in result.symbols if s.name == "add")
        assert func.stable_id is not None
        assert func.stable_id.startswith(STABLE_ID_PREFIX)

    def test_class_has_stable_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "example.cpp").write_text(
            "class Foo { public: void bar() {} };\n"
        )
        result = analyze_cpp(tmp_path)
        cls = next(s for s in result.symbols if s.name == "Foo")
        assert cls.stable_id is not None
        assert cls.stable_id.startswith(STABLE_ID_PREFIX)


class TestCppShapeId:
    """Tests for shape_id auto-wiring via node_for_symbol (spec §6 shape_id)."""

    def test_function_has_shape_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "example.cpp").write_text(
            "int add(int a, int b) { return a + b; }\n"
        )
        result = analyze_cpp(tmp_path)
        func = next(s for s in result.symbols if s.name == "add")
        assert func.shape_id is not None
        assert func.shape_id.startswith(SHAPE_ID_PREFIX)

    def test_class_has_shape_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "example.cpp").write_text(
            "class Foo { public: void bar() {} };\n"
        )
        result = analyze_cpp(tmp_path)
        cls = next(s for s in result.symbols if s.name == "Foo")
        assert cls.shape_id is not None
        assert cls.shape_id.startswith(SHAPE_ID_PREFIX)


class TestCppUnresolvedExternalEdges:
    """Tests for unresolved-external call edges (stdlib calls)."""

    def test_stdlib_call_creates_unresolved_edge(self, tmp_path: Path) -> None:
        """Calls to stdlib functions emit unresolved edges."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "io.cpp").write_text("""
#include <iostream>
void greet() {
    printf("hello");
}
""")

        result = analyze_cpp(tmp_path)

        unresolved = [
            e for e in result.edges
            if not e.is_resolved
        ]
        callee_names = {e.dst.split(":")[-2] for e in unresolved}
        assert "printf" in callee_names
        for e in unresolved:
            assert e.confidence == 0.50

    def test_resolved_call_not_unresolved(self, tmp_path: Path) -> None:
        """When callee IS in project, no unresolved edge."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "calls.cpp").write_text("""
int helper() { return 42; }
int main() { return helper(); }
""")

        # The analyzer reports the call (ADR-0064); once the shared linkers
        # have run it is resolved, to the function of the caller's file.
        assert [
            (callee, mark) for kind, caller, callee, _, mark in _linked(tmp_path)
            if kind == "calls" and caller == "main"
        ] == [("helper", "same_module")]


class TestCppComplexityAndLoc:
    """INV-loguk: C++ function and method Symbols populate
    cyclomatic_complexity and line_span."""

    def test_function_has_cc_and_loc(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "f.cpp").write_text(
            "int classify(int x) {\n"
            "  if (x > 10) { return 1; } else if (x > 5) { return 2; }\n"
            "  for (int i = 0; i < x; i++) { if (i % 2 == 0 || i < 0) return i; }\n"
            "  return 0;\n"
            "}\n"
        )
        result = analyze_cpp(tmp_path)
        assert not result.skipped
        fn = next(
            s for s in result.symbols
            if s.name == "classify" and s.kind == "function"
        )
        # if + else-if + for + inner-if + || → >= 4 above base
        assert fn.cyclomatic_complexity is not None
        assert fn.cyclomatic_complexity >= 4
        assert fn.line_span == 5

    def test_method_has_cc_and_loc(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "c.cpp").write_text(
            "class C {\n"
            "public:\n"
            "  int score(int x) {\n"
            "    if (x > 0) { return x; }\n"
            "    return 0;\n"
            "  }\n"
            "};\n"
        )
        result = analyze_cpp(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method"]
        assert methods
        for m in methods:
            assert m.cyclomatic_complexity is not None and m.cyclomatic_complexity >= 2
            assert m.line_span is not None and m.line_span >= 1

    def test_no_cpp_callable_has_null_cc_or_loc(self, tmp_path: Path) -> None:
        """Property: every C++ function/method Symbol has non-null CC and LOC."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "f.cpp").write_text(
            "int add(int a, int b) { return a + b; }\n"
        )
        result = analyze_cpp(tmp_path)
        funcs = [s for s in result.symbols if s.kind in ("function", "method")]
        assert funcs
        for fn in funcs:
            assert fn.cyclomatic_complexity is not None, fn.name
            assert fn.line_span is not None, fn.name



class TestCppFieldVariableSymbols:
    """WI-jusus: C++ class/struct member fields (kind='field') and top-level /
    namespace variables (kind='variable'). Fields are the structurally-distinct
    ``field_declaration`` node (no scope walk); variables share the
    ``declaration`` node with function-body locals and so need a module-scope
    gate (INV-sidab/INV-lanaz). Member-function declarations, nested types, and
    function prototypes must NOT leak as fields/variables."""

    @staticmethod
    def _fields(result: object) -> dict:
        return {s.name: s for s in result.symbols if s.kind == "field"}

    @staticmethod
    def _vars(result: object) -> dict:
        return {s.name: s for s in result.symbols if s.kind == "variable"}

    def test_class_public_field_emitted_and_exported(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text("class Widget {\npublic:\n  int width;\n};\n")
        fields = self._fields(analyze_cpp(tmp_path))
        assert "Widget::width" in fields
        f = fields["Widget::width"]
        assert f.is_exported is True
        assert f.signature == "int"

    def test_struct_field_default_public(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text("struct Point {\n  int x;\n  int y;\n};\n")
        fields = self._fields(analyze_cpp(tmp_path))
        assert "Point::x" in fields and "Point::y" in fields
        assert fields["Point::x"].is_exported is True

    def test_class_field_default_private_not_exported(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text("class C {\n  int secret;\n};\n")
        fields = self._fields(analyze_cpp(tmp_path))
        assert "C::secret" in fields
        assert fields["C::secret"].is_exported is False

    def test_protected_field_not_exported(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text(
            "class C {\nprotected:\n  int mid;\npublic:\n  int shown;\n};\n"
        )
        fields = self._fields(analyze_cpp(tmp_path))
        assert fields["C::mid"].is_exported is False
        assert fields["C::shown"].is_exported is True

    def test_member_function_declaration_not_field(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text(
            "class W {\npublic:\n  void move();\n  W* clone() const;\n  int width;\n};\n"
        )
        fields = self._fields(analyze_cpp(tmp_path))
        assert "W::move" not in fields
        assert "W::clone" not in fields
        assert "W::width" in fields  # the real field still emits

    def test_nested_type_not_field(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text(
            "class W {\npublic:\n  struct Inner { int z; };\n  enum Mode { A, B };\n};\n"
        )
        fields = self._fields(analyze_cpp(tmp_path))
        assert "W::Inner" not in fields
        assert "W::Mode" not in fields
        assert "Inner::z" in fields  # the nested struct's own field IS emitted

    def test_multi_declarator_pointer_array_fields(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text(
            "class C {\npublic:\n  double x_, y_;\n  char* name;\n  int arr[4];\n};\n"
        )
        fields = self._fields(analyze_cpp(tmp_path))
        assert "C::x_" in fields and "C::y_" in fields
        assert "C::name" in fields
        assert "C::arr" in fields

    def test_static_member_field(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text(
            "class C {\npublic:\n  static int count;\n};\n"
        )
        fields = self._fields(analyze_cpp(tmp_path))
        assert "C::count" in fields
        assert "static" in fields["C::count"].modifiers

    def test_toplevel_variable_emitted(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text(
            'int g_counter = 0;\nconst char* NAME = "x";\n'
        )
        vars_ = self._vars(analyze_cpp(tmp_path))
        assert "g_counter" in vars_
        assert "NAME" in vars_
        assert vars_["g_counter"].is_exported is True

    def test_namespace_global_is_variable(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text("namespace ns {\n  int nsGlobal = 1;\n}\n")
        vars_ = self._vars(analyze_cpp(tmp_path))
        assert "nsGlobal" in vars_

    def test_static_global_not_exported(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text("static int s_count = 0;\n")
        vars_ = self._vars(analyze_cpp(tmp_path))
        assert "s_count" in vars_
        assert vars_["s_count"].is_exported is False
        assert "static" in vars_["s_count"].modifiers

    def test_function_local_not_variable(self, tmp_path: Path) -> None:
        """INV-sidab: function-body locals must NOT leak as module variables."""
        (tmp_path / "a.cpp").write_text(
            "void fn() {\n  int local = 3;\n  const int k = 4;\n}\n"
        )
        vars_ = self._vars(analyze_cpp(tmp_path))
        assert "local" not in vars_
        assert "k" not in vars_

    def test_function_prototype_not_variable(self, tmp_path: Path) -> None:
        (tmp_path / "a.cpp").write_text("int forward_proto(int);\n")
        vars_ = self._vars(analyze_cpp(tmp_path))
        assert "forward_proto" not in vars_

    def test_register_symbol_skips_field_and_variable(self) -> None:
        """The chokepoint: field/variable data anchors never enter the
        call-resolution registry, so a bare-named global/member cannot clobber a
        same-named function's flat key (a function stays the call target)."""
        from hypergumbo_core.ir import Symbol, Span
        from hypergumbo_lang_mainstream.cpp import _analyzer

        def _sym(name: str, kind: str) -> Symbol:
            return Symbol(
                id=f"cpp:/a.cpp:1-1:{name}:{kind}", name=name, kind=kind,
                language="cpp", path="/a.cpp",
                span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
                origin="test", origin_run_id="r",
            )

        registry: dict = {}
        _analyzer.register_symbol(_sym("C::x", "field"), registry)
        _analyzer.register_symbol(_sym("g", "variable"), registry)
        assert registry == {}  # neither data anchor registered
        _analyzer.register_symbol(_sym("g", "function"), registry)
        assert registry.get("g") is not None
        assert registry["g"].kind == "function"


class TestCppPureVirtualEmission:
    """Pure virtual methods are symbols; their class is marked abstract.

    Audit-findings 0018 measured that cpp emits NO abstract methods at all —
    the member walk filters out every function declaration, so
    ``virtual int area() = 0;`` vanished and there was no parent method to
    dispatch FROM. It also measured `modifiers` empty on every cpp symbol,
    so an abstract base class was indistinguishable from a concrete one.

    Scoped to PURE virtuals (``= 0``) deliberately. A non-pure declaration
    (``virtual int perim();``) has its definition in another translation
    unit, and hypergumbo has no decl/def merging for cpp — emitting those
    would produce two symbols for one method across a header/source split.
    A pure virtual has no definition anywhere by construction, so it cannot
    duplicate.
    """

    def test_pure_virtual_is_emitted_as_a_method(self, tmp_path: Path) -> None:
        (tmp_path / "s.cpp").write_text(
            "class Shape {\n"
            " public:\n"
            "  virtual int area() = 0;\n"
            "};\n",
        )
        syms = analyze_cpp(tmp_path).symbols
        methods = {s.name: s for s in syms if s.kind == "method"}
        assert "Shape::area" in methods, f"pure virtual missing: {[s.name for s in syms]}"

    def test_a_pure_virtual_is_emitted_whatever_it_returns(self, tmp_path: Path) -> None:
        """A pointer or a reference returned wraps the function's declarator;
        the symbol, its parameters and the class's ``abstract`` are the same."""
        (tmp_path / "q.h").write_text(
            "struct Item {};\nstruct Queue {\n  virtual Item* Pop(int wait) = 0;\n"
            "  virtual const Item& Peek() const = 0;\n  virtual Item** All() = 0;\n"
            "  virtual Item&& Take() = 0;\n  virtual Item* Hint();\n};\n"
        )
        (tmp_path / "q.cpp").write_text(
            '#include "q.h"\nvoid drain(Queue* q) { q->Pop(1); q->Peek(); }\n')
        result = analyze_cpp(tmp_path)
        held = {s.name: s for s in result.symbols if s.kind in ("method", "class", "struct")}
        assert set(held) == {
            "Item", "Queue", "Queue::Pop", "Queue::Peek", "Queue::All", "Queue::Take"}
        pop = held["Queue::Pop"]
        assert pop.modifiers == ["public", "virtual", "abstract"]
        assert [p["name"] for p in (pop.meta or {})["parameters"]] == ["wait"]
        assert (pop.span.start_line, held["Queue::All"].span.start_line) == (3, 5)
        assert {e.dst for e in result.edges if e.resolved_by == "receiver_type"} == {
            pop.id, held["Queue::Peek"].id}

    def test_non_pure_declaration_is_still_skipped(self, tmp_path: Path) -> None:
        """The decl/def duplication guard — this is why the fix is narrow."""
        (tmp_path / "s.cpp").write_text(
            "class Shape {\n"
            " public:\n"
            "  virtual int perim();\n"
            "  int plain();\n"
            "};\n",
        )
        names = {s.name for s in analyze_cpp(tmp_path).symbols if s.kind == "method"}
        assert "Shape::perim" not in names, "non-pure decl would duplicate its definition"
        assert "Shape::plain" not in names

    def test_class_with_a_pure_virtual_is_marked_abstract(
        self, tmp_path: Path,
    ) -> None:
        """A C++ class with a pure virtual IS abstract — record it where the
        shared predicate reads it, as java/csharp/php/scala/kotlin do."""
        from hypergumbo_core.symbol_kinds import is_abstract_type

        (tmp_path / "s.cpp").write_text(
            "class Shape { public: virtual int area() = 0; };\n"
            "class Square { public: int area(){ return 1; } };\n",
        )
        by_name = {
            s.name: s for s in analyze_cpp(tmp_path).symbols if s.kind == "class"
        }
        assert "abstract" in by_name["Shape"].modifiers
        assert is_abstract_type(by_name["Shape"].kind, by_name["Shape"].modifiers)
        assert "abstract" not in by_name["Square"].modifiers
        assert not is_abstract_type(by_name["Square"].kind, by_name["Square"].modifiers)


class TestCppPureVirtualStableId:
    """WI-tusad: a pure virtual takes the ADR-0035 producer stable_id.

    It computed none and rode the backstop floor key (kind, path, name), so
    ``virtual int find(int) = 0`` and ``find(int, int)`` in one class shared a
    key and both went null. It now records its parameters (types included) and
    mints ``declared_arity_stable_id`` over them, the class in its name and
    ``abstract,virtual`` as its decorators, with its cv- and ref-qualifiers
    sorted in since v20 (``abstract,const,virtual``).
    """

    _CODE = (
        "class Box {\n"
        " public:\n"
        "  virtual int find(int x) = 0;\n"
        "  virtual int find(int x, int y = 0) const = 0;\n"
        "  virtual void reset() = 0;\n"
        "};\n"
    )

    def _methods(self, root: Path, code: str) -> list:
        root.mkdir(parents=True, exist_ok=True)
        (root / "s.cpp").write_text(code)
        return [s for s in analyze_cpp(root).symbols if s.kind == "method"]

    def test_overloaded_pure_virtuals_get_distinct_producer_ids(
        self, tmp_path: Path,
    ) -> None:
        from hypergumbo_core.analyze.base import make_file_stable_id
        from hypergumbo_core.overload_arity import (
            declared_arity, declared_arity_stable_id, parameter_entry,
        )

        methods = self._methods(tmp_path, self._CODE)
        assert [m.name for m in methods] == ["Box::find", "Box::find", "Box::reset"]
        assert [(m.meta or {}).get("parameters") for m in methods] == [
            [parameter_entry("x", "int")],
            [parameter_entry("x", "int"), parameter_entry("y", "int", default=True)],
            [],
        ]
        # ``find(int, int) const`` adds its qualifier (WI-pohom-turot).
        decorators = ["abstract,virtual", "abstract,const,virtual", "abstract,virtual"]
        for m, decorated in zip(methods, decorators, strict=True):
            assert m.stable_id == declared_arity_stable_id(
                kind="method", lang="cpp", path="s.cpp", name=m.name,
                qualified_name="", arity=declared_arity(m.meta),
                decorators=decorated,
                containing_stable_id=make_file_stable_id("cpp", "s.cpp"),
            )
        assert len({m.stable_id for m in methods}) == 3

    def test_deleting_an_earlier_overload_moves_nothing(self, tmp_path: Path) -> None:
        deleted = "  virtual int find(int x) = 0;\n"
        before = {m.span.start_line: m for m in self._methods(tmp_path / "a", self._CODE)}
        after = self._methods(tmp_path / "b", self._CODE.replace(deleted, "\n"))
        assert len(after) == 2
        for m in after:
            assert m.stable_id is not None
            assert m.stable_id == before[m.span.start_line].stable_id


class TestCppUsingAndTypePositionsAreNotAttributeReads:
    """INV-pusin, C++ half: ``using std::string;`` is an import and
    ``std::string f(int)`` is a type. Neither is an attribute read, and
    counting them withheld boundary verdicts on files with no dependency
    on anything outside the standard library."""

    def test_using_declaration_and_return_type_emit_no_attribute_reads(
        self, tmp_path: Path,
    ) -> None:
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text("""#include <string>
using std::string;

std::string only_a_type(int x) { return "hi"; }
""")
        result = analyze_cpp(tmp_path)
        attr_dsts = [
            e.dst for e in result.edges if e.edge_type == "module_attr_ref"
        ]
        assert attr_dsts == [], attr_dsts

    def test_a_genuine_read_still_emits(self, tmp_path: Path) -> None:
        """POSITIVE CONTROL. ``std::cout`` is catalogued C++ I/O."""
        from hypergumbo_lang_mainstream.cpp import analyze_cpp

        (tmp_path / "main.cpp").write_text("""#include <iostream>
using std::string;

void g() { std::cout << "x"; }
""")
        result = analyze_cpp(tmp_path)
        attr_dsts = [
            e.dst for e in result.edges if e.edge_type == "module_attr_ref"
        ]
        assert "cpp:std:0-0:cout:attribute" in attr_dsts, attr_dsts
