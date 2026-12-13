# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Haskell analyzer.

Haskell analysis uses tree-sitter to extract:
- Symbols: function, data type, type class, instance
- Edges: calls, imports

Test coverage includes:
- Function detection (with and without type signatures)
- Data type detection (including records)
- Type class detection
- Instance detection
- Import statements
- Function calls
- Two-pass cross-file resolution
"""
from pathlib import Path
from unittest.mock import patch

import pytest




def make_haskell_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create a Haskell file with given content."""
    file_path = tmp_path / name
    file_path.write_text(content)
    return file_path


class TestHaskellAnalyzerAvailability:
    """Tests for tree-sitter-haskell availability detection."""

    def test_is_haskell_tree_sitter_available(self) -> None:
        """Check if tree-sitter-haskell is detected."""
        from hypergumbo_lang_common.haskell import is_haskell_tree_sitter_available

        # Should be True since we installed tree-sitter-haskell
        assert is_haskell_tree_sitter_available() is True


class TestHaskellFunctionDetection:
    """Tests for Haskell function symbol extraction."""

    def test_detect_function_with_signature(self, tmp_path: Path) -> None:
        """Detect function with type signature."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
add :: Int -> Int -> Int
add x y = x + y
""")

        result = analyze_haskell(tmp_path)

        assert not result.skipped
        symbols = result.symbols
        func = next((s for s in symbols if s.name == "add"), None)
        assert func is not None
        assert func.kind == "function"
        assert func.language == "haskell"

    def test_detect_function_without_signature(self, tmp_path: Path) -> None:
        """Detect function without type signature."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
greet name = "Hello " ++ name
""")

        result = analyze_haskell(tmp_path)

        symbols = result.symbols
        func = next((s for s in symbols if s.name == "greet"), None)
        assert func is not None
        assert func.kind == "function"

    def test_detect_main_function(self, tmp_path: Path) -> None:
        """Detect main function with do block."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
main :: IO ()
main = do
    putStrLn "Hello"
""")

        result = analyze_haskell(tmp_path)

        symbols = result.symbols
        func = next((s for s in symbols if s.name == "main"), None)
        assert func is not None
        assert func.kind == "function"


class TestHaskellDataTypeDetection:
    """Tests for Haskell data type symbol extraction."""

    def test_detect_simple_data_type(self, tmp_path: Path) -> None:
        """Detect simple data type definition."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Types.hs", """
data Color = Red | Green | Blue
""")

        result = analyze_haskell(tmp_path)

        symbols = result.symbols
        dtype = next((s for s in symbols if s.name == "Color"), None)
        assert dtype is not None
        assert dtype.kind == "data"

    def test_detect_record_data_type(self, tmp_path: Path) -> None:
        """Detect record data type with fields."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Types.hs", """
data Person = Person { name :: String, age :: Int }
""")

        result = analyze_haskell(tmp_path)

        symbols = result.symbols
        dtype = next((s for s in symbols if s.name == "Person"), None)
        assert dtype is not None
        assert dtype.kind == "data"


class TestHaskellTypeClassDetection:
    """Tests for Haskell type class symbol extraction."""

    def test_detect_type_class(self, tmp_path: Path) -> None:
        """Detect type class definition."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Classes.hs", """
class Printable a where
    printMe :: a -> String
""")

        result = analyze_haskell(tmp_path)

        symbols = result.symbols
        tclass = next((s for s in symbols if s.name == "Printable"), None)
        assert tclass is not None
        assert tclass.kind == "class"

    def test_detect_instance(self, tmp_path: Path) -> None:
        """Detect type class instance."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Instances.hs", """
data Person = Person { name :: String }

class Printable a where
    printMe :: a -> String

instance Printable Person where
    printMe p = name p
""")

        result = analyze_haskell(tmp_path)

        symbols = result.symbols
        # Instance should be detected
        instance = next((s for s in symbols if "Printable" in s.name and "Person" in s.name), None)
        assert instance is not None
        assert instance.kind == "instance"


class TestHaskellTypeclassImplementsEdges:
    """Tests for typeclass instance → typeclass 'implements' edges."""

    def test_instance_creates_implements_edge(self, tmp_path: Path) -> None:
        """Instance declaration should create an 'implements' edge to its typeclass."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Types.hs", """
data Color = Red | Green | Blue

class Renderable a where
    render :: a -> String

instance Renderable Color where
    render Red = "red"
    render Green = "green"
    render Blue = "blue"
""")
        result = analyze_haskell(tmp_path)

        impl_edges = [e for e in result.edges if e.edge_type == "implements"]
        assert len(impl_edges) >= 1, (
            f"Expected 'implements' edge from instance to typeclass, "
            f"got edge types: {[e.edge_type for e in result.edges]}"
        )
        # The edge should go from the instance to the class
        edge = impl_edges[0]
        assert "Renderable" in edge.dst, (
            f"Expected 'Renderable' in implements edge dst, got: {edge.dst}"
        )

    def test_multiple_instances_create_implements_edges(self, tmp_path: Path) -> None:
        """Multiple instances of the same typeclass create separate edges."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Types.hs", """
data Dog = Dog String
data Cat = Cat String

class Animal a where
    speak :: a -> String

instance Animal Dog where
    speak (Dog name) = name ++ " barks"

instance Animal Cat where
    speak (Cat name) = name ++ " meows"
""")
        result = analyze_haskell(tmp_path)

        impl_edges = [e for e in result.edges if e.edge_type == "implements"]
        assert len(impl_edges) == 2, (
            f"Expected 2 'implements' edges, got {len(impl_edges)}"
        )


class TestHaskellImportEdges:
    """Tests for Haskell import edge extraction."""

    def test_detect_simple_import(self, tmp_path: Path) -> None:
        """Detect simple import statement."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
import Data.List

main = print (sort [3, 1, 2])
""")

        result = analyze_haskell(tmp_path)

        edges = result.edges
        import_edges = [e for e in edges if e.edge_type == "imports"]
        assert any("Data.List" in e.dst for e in import_edges)

    def test_detect_qualified_import(self, tmp_path: Path) -> None:
        """Detect qualified import statement."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
import qualified Data.Map as M

main = print M.empty
""")

        result = analyze_haskell(tmp_path)

        edges = result.edges
        import_edges = [e for e in edges if e.edge_type == "imports"]
        assert any("Data.Map" in e.dst for e in import_edges)


class TestHaskellCallEdges:
    """Tests for Haskell function call edge extraction."""

    def test_detect_function_call(self, tmp_path: Path) -> None:
        """Detect function call edges."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
greet name = "Hello " ++ name

main = putStrLn (greet "World")
""")

        result = analyze_haskell(tmp_path)

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        # main calls greet
        assert any("greet" in e.dst for e in call_edges)


class TestHaskellCrossFileResolution:
    """Tests for two-pass cross-file call resolution."""

    def test_cross_file_call(self, tmp_path: Path) -> None:
        """Calls to functions in other files are resolved."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Utils.hs", """
module Utils where

helper x = x + 1
""")

        make_haskell_file(tmp_path, "Main.hs", """
module Main where

import Utils

main = print (helper 5)
""")

        result = analyze_haskell(tmp_path)

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]

        # Call to helper should be resolved
        helper_calls = [e for e in call_edges if "helper" in e.dst]
        assert len(helper_calls) >= 1


class TestHaskellWhereClauseScoping:
    """Tests that where-clause bindings are NOT extracted as top-level symbols."""

    def test_where_clause_bindings_excluded(self, tmp_path: Path) -> None:
        """Local bindings in where clauses should not become top-level symbols."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
topLevel :: Int -> Int
topLevel x = helper x + 1
  where
    helper y = y * 2
    localBind = 42

main :: IO ()
main = print (topLevel 5)
""")
        result = analyze_haskell(tmp_path)
        non_file_symbols = [s for s in result.symbols if s.kind != "file"]
        names = {s.name for s in non_file_symbols}

        # Module-level functions should be extracted
        assert "topLevel" in names
        assert "main" in names

        # Where-clause local bindings should NOT be extracted
        assert "helper" not in names, (
            f"Where-clause binding 'helper' should not be a top-level symbol, "
            f"but found: {names}"
        )
        assert "localBind" not in names, (
            f"Where-clause binding 'localBind' should not be a top-level symbol, "
            f"but found: {names}"
        )

    def test_let_in_do_bindings_excluded(self, tmp_path: Path) -> None:
        """Local let bindings in do-notation should not become top-level symbols."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
main :: IO ()
main = do
    let result = 42
    print result
""")
        result = analyze_haskell(tmp_path)
        non_file_symbols = [s for s in result.symbols if s.kind != "file"]
        names = {s.name for s in non_file_symbols}

        assert "main" in names
        assert "result" not in names, (
            "Do-notation let binding 'result' should not be a top-level symbol"
        )


class TestHaskellEdgeCases:
    """Edge case tests for Haskell analyzer."""

    def test_empty_file(self, tmp_path: Path) -> None:
        """Empty Haskell file produces no symbols."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Empty.hs", "")

        result = analyze_haskell(tmp_path)

        assert not result.skipped
        # Only file symbol should exist
        symbols = [s for s in result.symbols if s.kind != "file"]
        assert len(symbols) == 0

    def test_syntax_error_file(self, tmp_path: Path) -> None:
        """File with syntax error is handled gracefully."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Bad.hs", """
foo x =
    -- missing body
""")

        result = analyze_haskell(tmp_path)

        # Should not crash
        assert not result.skipped

    def test_no_haskell_files(self, tmp_path: Path) -> None:
        """Directory with no Haskell files returns empty result."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "main.py", "print('hello')")

        result = analyze_haskell(tmp_path)

        assert not result.skipped
        symbols = [s for s in result.symbols if s.kind != "file"]
        assert len(symbols) == 0


class TestHaskellSpanAccuracy:
    """Tests for accurate source location tracking."""

    def test_function_span(self, tmp_path: Path) -> None:
        """Function span includes full definition."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """add x y = x + y
""")

        result = analyze_haskell(tmp_path)

        symbols = result.symbols
        func = next((s for s in symbols if s.name == "add"), None)
        assert func is not None
        assert func.span.start_line == 1


class TestHaskellAnalyzeFallback:
    """Tests for fallback when tree-sitter-haskell is unavailable."""

    def test_returns_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Returns skipped result when tree-sitter-haskell not available."""
        from hypergumbo_lang_common import haskell

        make_haskell_file(tmp_path, "Main.hs", "main = print 1")

        with patch.object(
            haskell._analyzer,
            "_check_grammar_available",
            return_value=False,
        ):
            with pytest.warns(UserWarning, match="haskell analysis skipped"):
                result = haskell.analyze_haskell(tmp_path)

        assert result.skipped
        assert "not available" in result.skip_reason
        # Run should still be created for provenance tracking
        assert result.run is not None
        assert result.run.pass_id == "haskell"


class TestHaskellSignatureExtraction:
    """Tests for Haskell function signature extraction."""

    def test_simple_type_signature(self, tmp_path: Path) -> None:
        """Extract type signature from function with type annotation."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
add :: Int -> Int -> Int
add x y = x + y
""")
        result = analyze_haskell(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "add"]
        assert len(funcs) == 1
        assert funcs[0].signature == ":: Int -> Int -> Int"

    def test_io_type_signature(self, tmp_path: Path) -> None:
        """Extract type signature with IO monad."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
greet :: String -> IO ()
greet name = putStrLn name
""")
        result = analyze_haskell(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "greet"]
        assert len(funcs) == 1
        assert funcs[0].signature == ":: String -> IO ()"

    def test_no_signature(self, tmp_path: Path) -> None:
        """Function without type signature has None signature."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
helper x = x + 1
""")
        result = analyze_haskell(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "helper"]
        assert len(funcs) == 1
        assert funcs[0].signature is None


class TestHaskellExternalEdges:
    """Tests for external edge creation for I/O boundary matching."""

    def test_io_primitives_not_excluded_from_edges(self, tmp_path: Path) -> None:
        """putStrLn and print should produce call edges, not be silently dropped."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
greet :: String -> IO ()
greet name = putStrLn name

main :: IO ()
main = do
    print "hello"
    greet "world"
""")

        result = analyze_haskell(tmp_path)

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        # main should have a call edge to print
        assert any("print" in e.dst for e in call_edges), (
            f"Expected call edge to 'print', got: {[e.dst for e in call_edges]}"
        )
        # greet should have a call edge to putStrLn
        assert any("putStrLn" in e.dst for e in call_edges), (
            f"Expected call edge to 'putStrLn', got: {[e.dst for e in call_edges]}"
        )

    def test_qualified_unresolved_call_uses_module_hint(self, tmp_path: Path) -> None:
        """Qualified unresolved calls should carry module name, not '?'."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
module Main where

import qualified System.IO as SIO

doRead :: IO ()
doRead = SIO.hGetContents SIO.stdin
""")

        result = analyze_haskell(tmp_path)

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        # Should have an external edge with System.IO as module hint
        hget_edges = [e for e in call_edges if "hGetContents" in e.dst]
        assert len(hget_edges) >= 1, (
            f"Expected edge to hGetContents, got: {[e.dst for e in call_edges]}"
        )
        # The module hint should be System.IO, not ?
        edge = hget_edges[0]
        assert "System.IO" in edge.dst, (
            f"Expected 'System.IO' in edge dst, got: {edge.dst}"
        )

    def test_readFile_creates_external_edge(self, tmp_path: Path) -> None:
        """Unresolved call to readFile creates an external edge matchable by I/O catalog."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
main :: IO ()
main = do
    content <- readFile "input.txt"
    writeFile "output.txt" content
""")

        result = analyze_haskell(tmp_path)

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        # Should have edges to readFile and writeFile
        assert any("readFile" in e.dst for e in call_edges), (
            f"Expected edge to readFile, got: {[e.dst for e in call_edges]}"
        )
        assert any("writeFile" in e.dst for e in call_edges), (
            f"Expected edge to writeFile, got: {[e.dst for e in call_edges]}"
        )


    def test_unresolved_edges_matchable_by_io_catalog(self, tmp_path: Path) -> None:
        """External edges for unqualified calls should be matchable by I/O catalog.

        The module_hint in the symbol ID must be 'external' (not '?') so
        lookup_with_module falls back to unfiltered short-name matching.
        """
        from hypergumbo_lang_common.haskell import analyze_haskell
        from hypergumbo_core.io_boundary import load_catalog, tag_io_boundaries

        make_haskell_file(tmp_path, "Main.hs", """
main :: IO ()
main = do
    content <- readFile "input.txt"
    writeFile "output.txt" content
    putStrLn "done"
""")

        result = analyze_haskell(tmp_path)
        catalog = load_catalog("haskell")
        tagged = tag_io_boundaries(result.edges, {"haskell": catalog})
        assert tagged >= 2, (
            f"Expected at least 2 I/O tagged edges (readFile, writeFile), "
            f"got {tagged}. External edge dsts: "
            f"{[e.dst for e in result.edges if 'external' in e.dst or '?' in e.dst]}"
        )


class TestHaskellImportAliases:
    """Tests for import alias extraction and qualified call resolution."""

    def test_extracts_import_alias(self, tmp_path: Path) -> None:
        """Extracts import alias from 'import qualified as' statement."""
        from hypergumbo_lang_common.haskell import _extract_import_aliases

        import tree_sitter
        import tree_sitter_haskell

        lang = tree_sitter.Language(tree_sitter_haskell.language())
        parser = tree_sitter.Parser(lang)

        hs_file = tmp_path / "Main.hs"
        hs_file.write_text("""
module Main where

import qualified Data.Map as M
import qualified Data.List as L

main = print "hello"
""")

        source = hs_file.read_bytes()
        tree = parser.parse(source)

        aliases = _extract_import_aliases(tree, source)

        # Both aliases should be extracted
        assert "M" in aliases
        assert aliases["M"] == "Data.Map"
        assert "L" in aliases
        assert aliases["L"] == "Data.List"

    def test_qualified_call_uses_alias(self, tmp_path: Path) -> None:
        """Qualified call resolution uses import alias for path hint."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Main.hs", """
module Main where

import qualified Data.Map as M

lookup_ :: String -> Int
lookup_ key = M.lookup key M.empty
""")

        result = analyze_haskell(tmp_path)

        # Should have call edge (we can't verify path_hint directly but can verify it doesn't crash)
        assert not result.skipped
        symbols = [s for s in result.symbols if s.kind == "function"]
        assert any(s.name == "lookup_" for s in symbols)


class TestHaskellShortNamePenalty:
    """Short callee names get confidence penalties to reduce false positives.

    Haskell FP code idiomatically uses single-letter names (f, g, x, n) for
    lambda parameters and local bindings. When these names match global symbols
    via suffix matching, the resulting edges are almost always false positives.
    The analyzer applies a confidence penalty to make these easily filterable.
    """

    def test_penalty_function_single_letter(self) -> None:
        """Single-letter names get heavy penalty (0.15x)."""
        from hypergumbo_lang_common.haskell import _short_name_penalty

        assert _short_name_penalty("f") == 0.15
        assert _short_name_penalty("g") == 0.15
        assert _short_name_penalty("x") == 0.15
        assert _short_name_penalty("n") == 0.15

    def test_penalty_function_two_letter(self) -> None:
        """Two-letter names get moderate penalty (0.50x)."""
        from hypergumbo_lang_common.haskell import _short_name_penalty

        assert _short_name_penalty("fn") == 0.50
        assert _short_name_penalty("xs") == 0.50

    def test_penalty_function_normal_names(self) -> None:
        """Names with 3+ characters get no penalty (1.0x)."""
        from hypergumbo_lang_common.haskell import _short_name_penalty

        assert _short_name_penalty("map") == 1.0
        assert _short_name_penalty("helper") == 1.0
        assert _short_name_penalty("processItems") == 1.0

    def test_penalty_function_empty_string(self) -> None:
        """Empty string gets heavy penalty."""
        from hypergumbo_lang_common.haskell import _short_name_penalty

        assert _short_name_penalty("") == 0.15

    def test_single_letter_call_gets_low_confidence(self, tmp_path: Path) -> None:
        """A call to `f` where `f` resolves to a global symbol gets low confidence."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        # File A defines a function named `f`
        make_haskell_file(tmp_path, "Target.hs", """
module Target where

f :: Int -> Int
f x = x + 1
""")

        # File B calls `f`
        make_haskell_file(tmp_path, "Main.hs", """
module Main where

import Target

main :: IO ()
main = print (f 42)
""")

        result = analyze_haskell(tmp_path)
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        f_edges = [e for e in call_edges if e.dst.endswith(":f:function")]
        assert len(f_edges) >= 1
        # Single-letter penalty: the match grade is resolver_conf * 0.15, and
        # ADR-0039 ruling 6 interpolates it in the ast_call band of the name
        # mark, [0.40, 0.70], so the edge sits just above the floor (the old
        # base * grade form put it at 0.13, below the band).
        for edge in f_edges:
            assert edge.resolved_by == "name"
            assert edge.confidence == pytest.approx(0.40 + 0.30 * 0.15)

    def test_normal_name_call_gets_full_confidence(self, tmp_path: Path) -> None:
        """A call to a normal-length name gets no penalty."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Utils.hs", """
module Utils where

helper :: Int -> Int
helper x = x + 1
""")

        make_haskell_file(tmp_path, "Main.hs", """
module Main where

import Utils

main :: IO ()
main = print (helper 42)
""")

        result = analyze_haskell(tmp_path)
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        helper_edges = [e for e in call_edges if "helper" in e.dst]
        assert len(helper_edges) >= 1
        for edge in helper_edges:
            assert edge.confidence > 0.50


# ============================================================================
# WI-buvun: module export list parsing → is_exported on symbols
# ============================================================================


class TestHaskellModuleExports:
    """WI-buvun: dead-code-maybe needs is_exported on Haskell symbols.

    Before this fix, every Haskell symbol had is_exported=False because
    the analyzer never parsed module headers. The `exports` and `tests`
    seed sets for `dead-code-maybe` were therefore empty on Haskell —
    UAT BUG-12: shellcheck had 0 recognized exports.
    """

    def test_explicit_export_list_marks_listed_symbols(self, tmp_path) -> None:
        """`module Foo (a, b) where` exports only a and b; c is private."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        (tmp_path / "Foo.hs").write_text("""module Foo (publicFn, exportedValue) where
publicFn :: Int -> Int
publicFn x = x + 1

exportedValue :: Int
exportedValue = 42

privateHelper :: Int -> Int
privateHelper x = x * 2
""")
        result = analyze_haskell(tmp_path)
        by_name = {s.name: s for s in result.symbols if s.name in (
            "publicFn", "exportedValue", "privateHelper",
        )}
        assert by_name["publicFn"].is_exported is True
        assert by_name["exportedValue"].is_exported is True
        assert by_name["privateHelper"].is_exported is False

    def test_no_export_list_marks_all_top_level_exported(self, tmp_path) -> None:
        """`module Foo where` (no parens) is Haskell's "export everything"
        default — every top-level binding is exported.
        """
        from hypergumbo_lang_common.haskell import analyze_haskell

        (tmp_path / "Bar.hs").write_text("""module Bar where
foo :: Int
foo = 1

bar :: Int -> Int
bar x = x + foo

baz :: String
baz = "hello"
""")
        result = analyze_haskell(tmp_path)
        for sym in result.symbols:
            if sym.name in ("foo", "bar", "baz"):
                assert sym.is_exported is True, (
                    f"{sym.name} should be exported (no export list "
                    f"means Haskell's export-everything default)"
                )

    def test_data_type_in_export_list_marks_exported(self, tmp_path) -> None:
        """Type names in the export list (e.g. `Type(..)`) are exported."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        (tmp_path / "Types.hs").write_text("""module Types (Person(..), Address) where
data Person = Person { name :: String, age :: Int }
data Address = Address { street :: String }
data Internal = Internal Int
""")
        result = analyze_haskell(tmp_path)
        by_name = {s.name: s for s in result.symbols
                   if s.name in ("Person", "Address", "Internal")}
        assert by_name["Person"].is_exported is True
        assert by_name["Address"].is_exported is True
        assert by_name["Internal"].is_exported is False

    def test_class_in_export_list_marks_exported(self, tmp_path) -> None:
        """Type class names in the export list are exported."""
        from hypergumbo_lang_common.haskell import analyze_haskell

        (tmp_path / "Classes.hs").write_text("""module Classes (Showable, internalClass) where
class Showable a where
  showMe :: a -> String

class InternalClass a where
  internalOp :: a -> Int

internalClass :: Int
internalClass = 0
""")
        result = analyze_haskell(tmp_path)
        by_name = {s.name: s for s in result.symbols if s.name in (
            "Showable", "InternalClass",
        )}
        assert by_name["Showable"].is_exported is True
        assert by_name["InternalClass"].is_exported is False

    def test_instance_exported_iff_class_or_type_exported(
        self, tmp_path,
    ) -> None:
        """An instance `instance ClassName TypeName where ...` is
        considered exported when ClassName or TypeName is in the export
        list — instances aren't named explicitly in Haskell exports but
        they're externally reachable through their class / type.
        """
        from hypergumbo_lang_common.haskell import analyze_haskell

        (tmp_path / "Insts.hs").write_text("""module Insts (Showable, Person) where
class Showable a where
  showMe :: a -> String

data Person = Person String

instance Showable Person where
  showMe (Person n) = n
""")
        result = analyze_haskell(tmp_path)
        instance_syms = [s for s in result.symbols if s.kind == "instance"]
        assert len(instance_syms) >= 1
        # Both Showable and Person are in exports, so the instance is exported
        assert any(s.is_exported for s in instance_syms)


class TestHaskellCyclomaticComplexity:
    """INV-loguk slice C: callable Haskell symbols carry non-null
    cyclomatic_complexity and line_span. Real-grammar verification of the
    haskell BRANCH_NODE_TYPES entry (conditional / alternative / guards)."""

    def test_branchy_function_has_cc_and_loc(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.haskell import analyze_haskell
        make_haskell_file(tmp_path, "F.hs", """module F (classify) where

classify :: Int -> Int -> String
classify x y =
  if x > 0
    then "pos"
    else if y > 0
      then "ypos"
      else case x of
        0 -> "zero"
        _ -> "other"
""")
        result = analyze_haskell(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "classify")
        # base 1 + 2 conditional (if + else-if) + 2 alternative (case arms) = 5
        assert fn.cyclomatic_complexity == 5
        assert fn.line_span is not None and fn.line_span >= 4

    def test_straight_line_function_cc_is_one(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.haskell import analyze_haskell
        make_haskell_file(tmp_path, "G.hs", """module G (g) where

g :: Int -> Int
g x = x
""")
        result = analyze_haskell(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "g")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.haskell import analyze_haskell
        make_haskell_file(tmp_path, "M.hs", """module M (f, Color(..)) where

data Color = Red | Green | Blue

f :: Int -> Int
f x = if x > 0 then 1 else 0
""")
        result = analyze_haskell(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert funcs
        for s in funcs:
            assert s.cyclomatic_complexity is not None, s.name
            assert s.line_span is not None, s.name
        # data / file (non-callable) keep null CC
        for s in result.symbols:
            if s.kind != "function":
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestHaskellShapeIds:
    """A function's shape covers its signature and every equation (WI-gifak D8);
    a class gets one only when it holds code (a default method)."""

    def test_shape_covers_every_equation_and_the_signature(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Demo.hs", """module Demo where

f :: Int -> Int
f 0 = 0
f x = x

g :: Int -> Int
g 0 = 0
g x = if x > 1 then 1 else 2

h :: Int -> Int -> Int
h 0 = 0
h x = x

k 0 = 0
k x = x
""")
        by_name = {s.name: s for s in analyze_haskell(tmp_path).symbols}
        shapes = {name: by_name[name].shape_id for name in "fghk"}
        assert all(shapes.values()), shapes
        # A later equation and the signature are both part of the shape.
        assert len(set(shapes.values())) == 4, shapes

    def test_class_shape_only_when_it_holds_a_default_method(self, tmp_path: Path) -> None:
        from hypergumbo_lang_common.haskell import analyze_haskell

        make_haskell_file(tmp_path, "Demo.hs", """module Demo where

class Sig a where
  area :: a -> Int

class Def a where
  perim :: a -> Int
  perim _ = 0
""")
        by_name = {s.name: s for s in analyze_haskell(tmp_path).symbols}
        assert by_name["Sig"].shape_id is None
        assert by_name["Def"].shape_id is not None
