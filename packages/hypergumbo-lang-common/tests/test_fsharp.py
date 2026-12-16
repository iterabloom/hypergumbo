# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for F# language analyzer.

F# is a functional-first language on the .NET platform with strong
static typing and immutable-by-default semantics.

Key constructs: module, let (function/value), type (record/union), open.

Test strategy:
- Module detection
- Function detection
- Value detection
- Record type detection
- Discriminated union detection
- Open statements (imports)
- Function calls
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_common import fsharp as fsharp_module
from hypergumbo_lang_common.fsharp import analyze_fsharp, is_fsharp_tree_sitter_available


def make_fsharp_file(tmp: Path, name: str, content: str) -> Path:
    """Create a .fs file for testing."""
    f = tmp / name
    f.write_text(content, encoding="utf-8")
    return f


class TestFsharpAnalyzer:
    """Test F# symbol and edge detection."""

    def test_detects_module(self, tmp_path: Path) -> None:
        """Detect module declarations."""
        make_fsharp_file(
            tmp_path,
            "Main.fs",
            """
module Main

let main args = 0
""",
        )
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "Main" in names

        mod = next(s for s in result.symbols if s.name == "Main")
        assert mod.kind == "module"
        assert mod.language == "fsharp"

    def test_detects_nested_module(self, tmp_path: Path) -> None:
        """Detect nested module declarations."""
        make_fsharp_file(
            tmp_path,
            "App.fs",
            """
module App.Utils

let helper x = x
""",
        )
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "App.Utils" in names

    def test_detects_functions(self, tmp_path: Path) -> None:
        """Detect function definitions."""
        make_fsharp_file(
            tmp_path,
            "Utils.fs",
            """
module Utils

let greet name =
    sprintf "Hello, %s!" name

let add a b =
    a + b
""",
        )
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "greet" in names
        assert "add" in names

        greet = next(s for s in result.symbols if s.name == "greet")
        assert greet.kind == "function"

    def test_detects_record_type(self, tmp_path: Path) -> None:
        """Detect record type definitions."""
        make_fsharp_file(
            tmp_path,
            "Models.fs",
            """
module Models

type Person = { Name: string; Age: int }

type Product = { Id: int; Title: string; Price: float }
""",
        )
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "Person" in names
        assert "Product" in names

        person = next(s for s in result.symbols if s.name == "Person")
        assert person.kind == "record"

    def test_detects_union_type(self, tmp_path: Path) -> None:
        """Detect discriminated union definitions."""
        make_fsharp_file(
            tmp_path,
            "Types.fs",
            """
module Types

type Shape =
    | Circle of radius: float
    | Rectangle of width: float * height: float
    | Triangle of base_: float * height: float
""",
        )
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "Shape" in names

        shape = next(s for s in result.symbols if s.name == "Shape")
        assert shape.kind == "union"

    def test_detects_open_statements(self, tmp_path: Path) -> None:
        """Detect open statements as import edges."""
        make_fsharp_file(
            tmp_path,
            "App.fs",
            """
module App

open System
open System.IO
open System.Collections.Generic

let main args = 0
""",
        )
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

        imports = [e for e in result.edges if e.edge_type == "imports"]
        assert len(imports) >= 3

        import_dsts = [e.dst for e in imports]
        assert any("System" in dst for dst in import_dsts)
        assert any("System.IO" in dst for dst in import_dsts)
        assert any("System.Collections.Generic" in dst for dst in import_dsts)

    def test_detects_function_calls(self, tmp_path: Path) -> None:
        """Detect function call edges."""
        make_fsharp_file(
            tmp_path,
            "App.fs",
            """
module App

let helper x =
    x * 2

let main args =
    helper 21
""",
        )
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

        # main should call helper
        main_sym = next(s for s in result.symbols if s.name == "main")
        helper_sym = next(s for s in result.symbols if s.name == "helper")
        edge_pairs = [(e.src, e.dst) for e in call_edges]
        assert (main_sym.id, helper_sym.id) in edge_pairs

    def test_handles_empty_file(self, tmp_path: Path) -> None:
        """Handle empty F# file gracefully."""
        make_fsharp_file(tmp_path, "Empty.fs", "")
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

    def test_handles_fsi_files(self, tmp_path: Path) -> None:
        """Handle F# signature files (.fsi)."""
        make_fsharp_file(
            tmp_path,
            "Utils.fsi",
            """
module Utils

val add: int -> int -> int
""",
        )
        result = analyze_fsharp(tmp_path)
        # Should process the file without crashing
        assert result is not None

    def test_handles_fsx_files(self, tmp_path: Path) -> None:
        """Handle F# script files (.fsx)."""
        make_fsharp_file(
            tmp_path,
            "Script.fsx",
            """
let result = 1 + 2
printfn "%d" result
""",
        )
        result = analyze_fsharp(tmp_path)
        assert result is not None

    def test_cross_file_calls(self, tmp_path: Path) -> None:
        """Detect calls across files via two-pass resolution."""
        make_fsharp_file(
            tmp_path,
            "Utils.fs",
            """
module Utils

let double x =
    x * 2
""",
        )
        make_fsharp_file(
            tmp_path,
            "Main.fs",
            """
module Main

open Utils

let quadruple x =
    double (double x)
""",
        )
        result = analyze_fsharp(tmp_path)
        assert not result.skipped

        edges = result.edges
        call_edges = [e for e in edges if e.edge_type == "calls"]

        # quadruple should call double
        quad = next(s for s in result.symbols if s.name == "quadruple")
        dbl = next(s for s in result.symbols if s.name == "double")
        edge_pairs = [(e.src, e.dst) for e in call_edges]
        assert (quad.id, dbl.id) in edge_pairs

    def test_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Analysis skips gracefully when tree-sitter unavailable."""
        make_fsharp_file(tmp_path, "Test.fs", "module Test")

        with patch.object(
            fsharp_module._analyzer,
            "_check_grammar_available",
            return_value=False,
        ):
            with pytest.warns(UserWarning, match="fsharp analysis skipped"):
                result = fsharp_module.analyze_fsharp(tmp_path)

        assert result.skipped is True
        assert "not available" in result.skip_reason


class TestFsharpSignatureExtraction:
    """Tests for F# function signature extraction."""

    def test_typed_params_with_return_type(self, tmp_path: Path) -> None:
        """Extracts signature from function with typed params and return type."""
        make_fsharp_file(
            tmp_path,
            "Calculator.fs",
            """
let add (x: int) (y: int): int = x + y
""",
        )
        result = analyze_fsharp(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "add"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(x: int, y: int): int"

    def test_typed_params_no_return_type(self, tmp_path: Path) -> None:
        """Extracts signature from function without explicit return type."""
        make_fsharp_file(
            tmp_path,
            "Logger.fs",
            """
let log (message: string) = printfn "%s" message
""",
        )
        result = analyze_fsharp(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "log"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(message: string)"

    def test_unit_params_signature(self, tmp_path: Path) -> None:
        """Extracts signature from function with unit parameter."""
        make_fsharp_file(
            tmp_path,
            "Counter.fs",
            """
let getCount () = 0
""",
        )
        result = analyze_fsharp(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "getCount"]
        assert len(funcs) == 1
        assert funcs[0].signature == "()"


class TestFsharpModuleAliases:
    """Tests for module alias extraction and qualified call resolution."""

    def test_extracts_module_alias(self, tmp_path: Path) -> None:
        """Extracts module alias from 'module M = List' statement."""
        from hypergumbo_lang_common.fsharp import _extract_module_aliases
        from tree_sitter_language_pack import get_parser

        parser = get_parser("fsharp")

        fs_file = tmp_path / "Main.fs"
        fs_file.write_text("""
module M = List
module S = String

let main args =
    M.map id [1; 2; 3]
""")

        source = fs_file.read_bytes()
        tree = parser.parse(source)

        aliases = _extract_module_aliases(tree, source)

        # Both aliases should be extracted
        assert "M" in aliases
        assert aliases["M"] == "List"
        assert "S" in aliases
        assert aliases["S"] == "String"

    def test_extracts_dotted_module_alias(self, tmp_path: Path) -> None:
        """Extracts module alias from dotted module path."""
        from hypergumbo_lang_common.fsharp import _extract_module_aliases
        from tree_sitter_language_pack import get_parser

        parser = get_parser("fsharp")

        fs_file = tmp_path / "Main.fs"
        fs_file.write_text("""
module IO = System.IO
module Col = System.Collections

let main args =
    0
""")

        source = fs_file.read_bytes()
        tree = parser.parse(source)

        aliases = _extract_module_aliases(tree, source)

        # Dotted paths should be extracted (uses module_abbrev node type)
        assert "IO" in aliases
        assert aliases["IO"] == "System.IO"
        assert "Col" in aliases
        assert aliases["Col"] == "System.Collections"

    def test_qualified_call_uses_alias(self, tmp_path: Path) -> None:
        """Qualified call resolution uses module alias for path hint."""
        make_fsharp_file(
            tmp_path,
            "Main.fs",
            """
module Main

module L = List

let process items =
    L.map id items
""",
        )

        result = analyze_fsharp(tmp_path)

        # Should have call edge (we can't verify path_hint directly but can verify it doesn't crash)
        assert not result.skipped
        symbols = [s for s in result.symbols if s.kind == "function"]
        assert any(s.name == "process" for s in symbols)


class TestForthFileDetection:
    """Test detection and filtering of Forth files with .fs extension.

    Forth (Open Firmware Forth, GForth) and F# both use .fs extension.
    The analyzer should skip Forth files to avoid parsing errors.
    """

    def test_skips_forth_file_with_backslash_comments(self, tmp_path: Path) -> None:
        """Skips files with Forth-style backslash comments."""
        forth_file = tmp_path / "boot.fs"
        forth_file.write_text(
            """\\ SLOF boot script
\\ Copyright (c) IBM Corporation

0 VALUE phb-debug?
1000 CONSTANT tce-ps
""",
            encoding="utf-8",
        )
        fsharp_file = tmp_path / "Main.fs"
        fsharp_file.write_text(
            """module Main
let main args = 0
""",
            encoding="utf-8",
        )

        result = analyze_fsharp(tmp_path)

        # Should only analyze the F# file, not the Forth file
        assert not result.skipped
        paths = [s.path for s in result.symbols]
        assert any("Main.fs" in p for p in paths)
        assert not any("boot.fs" in p for p in paths)

    def test_skips_forth_file_with_word_definitions(self, tmp_path: Path) -> None:
        """Skips files with Forth word definitions (: name ... ;)."""
        forth_file = tmp_path / "words.fs"
        forth_file.write_text(
            """: double ( n -- n*2 )
    2 * ;

: quadruple ( n -- n*4 )
    double double ;
""",
            encoding="utf-8",
        )

        result = analyze_fsharp(tmp_path)

        # Should skip the Forth file
        assert result.skipped or len(result.symbols) == 0

    def test_skips_forth_file_with_constant_value(self, tmp_path: Path) -> None:
        """Skips files with Forth CONSTANT/VALUE/VARIABLE."""
        forth_file = tmp_path / "constants.fs"
        forth_file.write_text(
            """0 VALUE counter
1024 CONSTANT buffer-size
VARIABLE result
""",
            encoding="utf-8",
        )

        result = analyze_fsharp(tmp_path)

        # Should skip the Forth file
        assert result.skipped or len(result.symbols) == 0

    def test_analyzes_fsharp_file_normally(self, tmp_path: Path) -> None:
        """Does not skip legitimate F# files."""
        fsharp_file = tmp_path / "App.fs"
        fsharp_file.write_text(
            """module App

// This is an F# comment
let double x = x * 2

let constant = 42
""",
            encoding="utf-8",
        )

        result = analyze_fsharp(tmp_path)

        # Should analyze the F# file normally
        assert not result.skipped
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert any(s.name == "double" for s in funcs)

    def test_fsi_fsx_not_filtered(self, tmp_path: Path) -> None:
        """Does not filter .fsi or .fsx files (unambiguously F#)."""
        # .fsi is F# interface file (no Forth equivalent)
        fsi_file = tmp_path / "Api.fsi"
        fsi_file.write_text(
            """module Api

val double: int -> int
""",
            encoding="utf-8",
        )

        result = analyze_fsharp(tmp_path)

        # Should analyze the .fsi file
        assert not result.skipped
        assert any("Api.fsi" in s.path for s in result.symbols)

    def test_long_forth_file_hits_sample_limit(self, tmp_path: Path) -> None:
        """Long Forth files still detected within sample limit."""
        # Create a Forth file with many lines but Forth pattern in first 30
        lines = ["\\ Forth comment line\n"]
        for i in range(50):
            lines.append(f"0 VALUE var{i}\n")
        forth_file = tmp_path / "long.fs"
        forth_file.write_text("".join(lines), encoding="utf-8")

        from hypergumbo_lang_common.fsharp import _is_likely_forth_file

        # Should detect Forth pattern in first 30 lines
        assert _is_likely_forth_file(forth_file) is True

    def test_forth_detection_handles_io_error(self, tmp_path: Path) -> None:
        """Forth detection gracefully handles I/O errors."""
        from hypergumbo_lang_common.fsharp import _is_likely_forth_file

        # Non-existent file returns False (not a crash)
        nonexistent = tmp_path / "nonexistent.fs"
        assert _is_likely_forth_file(nonexistent) is False


class TestIsFsharpTreeSitterAvailable:
    """Tests for is_fsharp_tree_sitter_available function."""

    def test_returns_true_when_available(self) -> None:
        """Returns True when tree-sitter-language-pack is installed."""
        assert is_fsharp_tree_sitter_available() is True

    def test_returns_false_when_unavailable(self) -> None:
        """Returns False when tree-sitter-language-pack is not installed."""
        with patch.object(
            fsharp_module._analyzer,
            "_check_grammar_available",
            return_value=False,
        ):
            assert is_fsharp_tree_sitter_available() is False


class TestFSharpCyclomaticComplexity:
    """INV-loguk slice C: callable F# symbols carry non-null CC + LOC.
    Real-grammar verification (if/elif/for/while_expression + match `rule`
    arms)."""

    def test_branchy_function_has_cc_and_loc(self, tmp_path: Path) -> None:
        (tmp_path / "t.fs").write_text("""module Test

let analyze items threshold =
    let mutable count = 0
    for item in items do
        if item > threshold && item < 100 then
            count <- count + 1
        elif item = 0 then
            count <- count - 1
    while count > 10 do
        count <- count - 1
    match count with
    | 0 -> "none"
    | 1 -> "one"
    | _ -> "many"
""")
        result = analyze_fsharp(tmp_path)
        fn = next(s for s in result.symbols if s.kind == "function" and s.name == "analyze")
        # base 1 + if + elif + for + while + 3 rule = 8
        assert fn.cyclomatic_complexity == 8
        assert fn.line_span is not None and fn.line_span >= 4

    def test_straight_line_function_cc_is_one(self, tmp_path: Path) -> None:
        (tmp_path / "g.fs").write_text("module G\n\nlet add a b = a + b\n")
        result = analyze_fsharp(tmp_path)
        fn = next(s for s in result.symbols if s.kind == "function" and s.name == "add")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path: Path) -> None:
        (tmp_path / "m.fs").write_text("""module M

type Color = Red | Green | Blue

let classify x = if x > 0 then 1 else 0
""")
        result = analyze_fsharp(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert funcs
        for s in funcs:
            assert s.cyclomatic_complexity is not None, s.name
            assert s.line_span is not None, s.name
        for s in result.symbols:
            if s.kind != "function":
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestFsharpShapeIds:
    """A declaration that holds code has a shape (WI-gifak); an abstract slot
    and a type of slots alone have none (no body)."""

    def test_code_has_a_shape_and_a_slot_has_none(self, tmp_path: Path) -> None:
        make_fsharp_file(tmp_path, "Demo.fs", """module Demo

type Shape(r: float) =
    member this.Scale(k: float) =
        if k > 1.0 then r * k else r
    abstract member Describe : unit -> string
    default this.Describe() = "shape"
    new() = Shape(1.0)

[<AbstractClass>]
type Slots() =
    abstract member Go : int -> int

let run x =
    if x > 10 then 1 else 2

""")
        symbols = analyze_fsharp(tmp_path).symbols
        shaped = {(s.kind, s.name) for s in symbols if s.shape_id}
        assert {
            ("class", "Shape"), ("method", "Shape.Scale"), ("method", "Shape.Describe"),
            ("constructor", "Shape.new"), ("function", "run"),
        } <= shaped
        unshaped = [
            (s.kind, s.name, "abstract" in s.modifiers) for s in symbols
            if s.shape_id is None and s.kind != "file"
        ]
        assert sorted(unshaped) == [
            ("class", "Slots", True),
            ("method", "Shape.Describe", True),
            ("method", "Slots.Go", True),
            ("module", "Demo", False),
        ]

    def test_and_partners_are_not_in_a_functions_shape(self, tmp_path: Path) -> None:
        """``let rec f ... and g ...`` is one ``function_or_value_defn`` holding
        both; f's shape is its own definition only, so three functions with
        one own body and different ``and`` partners, and a lone one, share it."""
        make_fsharp_file(tmp_path, "Demo.fs", """module Demo

let rec alpha x =
    if x > 10 then 1 else 2
and helper y = y

let rec alpha2 x =
    if x > 10 then 1 else 2
and helper2 y =
    match y with
    | 1 -> 2
    | _ -> 3

let rec alpha3 x =
    if x > 10 then 1 else 2
and helper3 y = y + 1
and other3 z = z

let alpha4 x =
    if x > 10 then 1 else 2

""")
        by_name = {s.name: s for s in analyze_fsharp(tmp_path).symbols}
        shapes = {by_name[n].shape_id for n in ("alpha", "alpha2", "alpha3", "alpha4")}
        assert len(shapes) == 1 and None not in shapes, shapes
