# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Elm language analyzer.

Elm is a functional programming language for web frontends that compiles
to JavaScript. It has strong static typing with no runtime exceptions.

Key constructs: module, exposing, type alias, type (union), port.

Test strategy:
- Module detection
- Function detection
- Type alias detection
- Custom type (union type) detection
- Port detection (JS interop)
- Import edges
- Function calls
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_common import elm as elm_module
from hypergumbo_lang_common.elm import analyze_elm


def make_elm_file(tmp: Path, name: str, content: str) -> Path:
    """Create a .elm file for testing."""
    f = tmp / name
    f.write_text(content, encoding="utf-8")
    return f


class TestElmAnalyzer:
    """Test Elm symbol and edge detection."""

    def test_detects_module(self, tmp_path: Path) -> None:
        """Detect module declarations."""
        make_elm_file(
            tmp_path,
            "Main.elm",
            """
module Main exposing (main)

main =
    "Hello"
""",
        )
        result = analyze_elm(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "Main" in names

        mod = next(s for s in result.symbols if s.name == "Main")
        assert mod.kind == "module"
        assert mod.language == "elm"

    def test_detects_functions(self, tmp_path: Path) -> None:
        """Detect function definitions."""
        make_elm_file(
            tmp_path,
            "Utils.elm",
            """
module Utils exposing (greet, add)

greet name =
    "Hello, " ++ name

add a b =
    a + b
""",
        )
        result = analyze_elm(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "greet" in names
        assert "add" in names

        greet = next(s for s in result.symbols if s.name == "greet")
        assert greet.kind == "function"

    def test_detects_type_alias(self, tmp_path: Path) -> None:
        """Detect type alias definitions."""
        make_elm_file(
            tmp_path,
            "Models.elm",
            """
module Models exposing (User, Product)

type alias User =
    { name : String
    , age : Int
    }

type alias Product =
    { id : Int
    , title : String
    , price : Float
    }
""",
        )
        result = analyze_elm(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "User" in names
        assert "Product" in names

        # Decision C8 (WI-lorit part 2): an alias is kind ``type_alias``, as
        # in Gleam, PureScript and Rust; a custom type stays ``type``.
        user = next(s for s in result.symbols if s.name == "User")
        assert user.kind == "type_alias"
        assert user.id.endswith(":User:type_alias")

    def test_detects_custom_type(self, tmp_path: Path) -> None:
        """Detect custom type (union type) definitions."""
        make_elm_file(
            tmp_path,
            "Messages.elm",
            """
module Messages exposing (Msg)

type Msg
    = Increment
    | Decrement
    | Reset
""",
        )
        result = analyze_elm(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "Msg" in names

        msg = next(s for s in result.symbols if s.name == "Msg")
        assert msg.kind == "type"

    def test_detects_port(self, tmp_path: Path) -> None:
        """Detect port declarations (JavaScript interop)."""
        make_elm_file(
            tmp_path,
            "Ports.elm",
            """
port module Ports exposing (sendMessage, receiveMessage)

port sendMessage : String -> Cmd msg

port receiveMessage : (String -> msg) -> Sub msg
""",
        )
        result = analyze_elm(tmp_path)
        assert not result.skipped

        names = [s.name for s in result.symbols]
        assert "sendMessage" in names
        assert "receiveMessage" in names

        port = next(s for s in result.symbols if s.name == "sendMessage")
        assert port.kind == "port"

    def test_detects_imports(self, tmp_path: Path) -> None:
        """Detect import statements as import edges."""
        make_elm_file(
            tmp_path,
            "App.elm",
            """
module App exposing (main)

import Html exposing (text)
import Browser
import Http

main =
    text "Hello"
""",
        )
        result = analyze_elm(tmp_path)
        assert not result.skipped

        imports = [e for e in result.edges if e.edge_type == "imports"]
        assert len(imports) >= 3

        import_dsts = [e.dst for e in imports]
        assert any("Html" in dst for dst in import_dsts)
        assert any("Browser" in dst for dst in import_dsts)
        assert any("Http" in dst for dst in import_dsts)

    def test_detects_function_calls(self, tmp_path: Path) -> None:
        """Detect function call edges."""
        make_elm_file(
            tmp_path,
            "App.elm",
            """
module App exposing (main, helper)

helper x =
    x * 2

main =
    helper 21
""",
        )
        result = analyze_elm(tmp_path)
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
        """Handle empty Elm file gracefully."""
        make_elm_file(tmp_path, "Empty.elm", "")
        result = analyze_elm(tmp_path)
        assert not result.skipped

    def test_handles_syntax_error(self, tmp_path: Path) -> None:
        """Handle files with syntax errors gracefully."""
        make_elm_file(tmp_path, "Bad.elm", "module Bad exposing")  # Incomplete
        result = analyze_elm(tmp_path)
        # Should not crash
        assert result is not None

    def test_cross_file_calls(self, tmp_path: Path) -> None:
        """Detect calls across files via two-pass resolution."""
        make_elm_file(
            tmp_path,
            "Utils.elm",
            """
module Utils exposing (double)

double x =
    x * 2
""",
        )
        make_elm_file(
            tmp_path,
            "Main.elm",
            """
module Main exposing (quadruple)

import Utils exposing (double)

quadruple x =
    double (double x)
""",
        )
        result = analyze_elm(tmp_path)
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
        make_elm_file(tmp_path, "Test.elm", "module Test exposing (..)")

        with patch.object(
            elm_module._analyzer,
            "_check_grammar_available",
            return_value=False,
        ):
            with pytest.warns(UserWarning, match="elm analysis skipped"):
                result = elm_module.analyze_elm(tmp_path)

        assert result.skipped is True
        assert "not available" in result.skip_reason


class TestElmTreeSitterAvailability:
    """Tests for tree-sitter-elm availability checking."""

    def test_is_elm_tree_sitter_available(self) -> None:
        """Returns True when grammar is available."""
        from hypergumbo_lang_common.elm import is_elm_tree_sitter_available

        # In a properly configured dev environment, this should be True
        assert is_elm_tree_sitter_available() is True


class TestElmSignatureExtraction:
    """Tests for Elm function signature extraction."""

    def test_function_with_parameters(self, tmp_path: Path) -> None:
        """Extract signature for function with parameters."""
        make_elm_file(
            tmp_path,
            "Math.elm",
            """
module Math exposing (add)

add x y =
    x + y
""",
        )
        result = analyze_elm(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "add"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(x, y)"

    def test_function_no_parameters(self, tmp_path: Path) -> None:
        """Extract signature for function with no parameters."""
        make_elm_file(
            tmp_path,
            "Constants.elm",
            """
module Constants exposing (answer)

answer =
    42
""",
        )
        result = analyze_elm(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "answer"]
        assert len(funcs) == 1
        assert funcs[0].signature == "()"

    def test_function_single_parameter(self, tmp_path: Path) -> None:
        """Extract signature for function with single parameter."""
        make_elm_file(
            tmp_path,
            "Greet.elm",
            """
module Greet exposing (hello)

hello name =
    "Hello, " ++ name
""",
        )
        result = analyze_elm(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "hello"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(name)"

    def test_function_many_parameters(self, tmp_path: Path) -> None:
        """Extract signature for function with many parameters."""
        make_elm_file(
            tmp_path,
            "Utils.elm",
            """
module Utils exposing (combine)

combine a b c d =
    a ++ b ++ c ++ d
""",
        )
        result = analyze_elm(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "combine"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(a, b, c, d)"


class TestElmImportAliases:
    """Tests for import alias extraction and qualified call resolution."""

    def test_extracts_import_alias(self, tmp_path: Path) -> None:
        """Extracts import alias from 'import ... as' statement."""
        from hypergumbo_lang_common.elm import _extract_import_aliases

        from tree_sitter_language_pack import get_parser

        parser = get_parser("elm")

        elm_file = tmp_path / "Main.elm"
        elm_file.write_text("""
module Main exposing (main)

import Dict as D
import List as L

main = D.empty
""")

        source = elm_file.read_bytes()
        tree = parser.parse(source)

        aliases = _extract_import_aliases(tree, source)

        # Both aliases should be extracted
        assert "D" in aliases
        assert aliases["D"] == "Dict"
        assert "L" in aliases
        assert aliases["L"] == "List"

    def test_qualified_call_uses_alias(self, tmp_path: Path) -> None:
        """Qualified call resolution uses import alias for path hint."""
        make_elm_file(
            tmp_path,
            "Main.elm",
            """
module Main exposing (lookup)

import Dict as D

lookup key =
    D.get key D.empty
""",
        )

        result = analyze_elm(tmp_path)

        # Should have call edge (we can't verify path_hint directly but can verify it doesn't crash)
        assert not result.skipped
        symbols = [s for s in result.symbols if s.kind == "function"]
        assert any(s.name == "lookup" for s in symbols)


class TestElmCyclomaticComplexity:
    """INV-loguk slice C: callable Elm symbols carry non-null CC + LOC.
    Real-grammar verification (if_else_expr + case_of_branch arms). Elm's
    if/else-if chain is FLAT (one if_else_expr), so it counts once."""

    def test_branchy_function_has_cc_and_loc(self, tmp_path: Path) -> None:
        (tmp_path / "Main.elm").write_text("""module Main exposing (..)

describe : Int -> String
describe code =
    case code of
        0 ->
            "ok"
        1 ->
            "warn"
        2 ->
            if code > 1 || code < 0 then
                "weird"
            else
                "err"
        _ ->
            "unknown"
""")
        result = analyze_elm(tmp_path)
        fn = next(s for s in result.symbols if s.kind == "function" and s.name == "describe")
        # base 1 + 4 case_of_branch + 1 nested if_else_expr = 6
        assert fn.cyclomatic_complexity == 6
        assert fn.line_span is not None and fn.line_span >= 4

    def test_straight_line_function_cc_is_one(self, tmp_path: Path) -> None:
        (tmp_path / "G.elm").write_text("module G exposing (..)\n\ndouble : Int -> Int\ndouble n =\n    n * 2\n")
        result = analyze_elm(tmp_path)
        fn = next(s for s in result.symbols if s.kind == "function" and s.name == "double")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path: Path) -> None:
        (tmp_path / "M.elm").write_text("""module M exposing (..)

type Shape = Circle | Square

classify : Int -> Int
classify n =
    if n > 0 then 1 else 0
""")
        result = analyze_elm(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert funcs
        for s in funcs:
            assert s.cyclomatic_complexity is not None, s.name
            assert s.line_span is not None, s.name
        for s in result.symbols:
            if s.kind != "function":
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestTypeAliasKind:
    """An Elm ``type alias`` is kind ``type_alias`` (decision C8, WI-lorit
    part 2): its node id's kind slot and its stable id name that kind, and a
    custom type keeps kind ``type`` and its table id."""

    _SRC = (
        "module M exposing (..)\n\n"
        "type alias Model =\n    { count : Int }\n\n"
        "type Msg\n    = Inc\n    | Dec\n"
    )

    def test_alias_and_custom_type(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_type_stable_id
        from hypergumbo_core.overload_arity import declared_arity_stable_id

        make_elm_file(tmp_path, "M.elm", self._SRC)
        result = analyze_elm(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        alias, custom = by_name["Model"], by_name["Msg"]
        assert (alias.kind, alias.id) == ("type_alias", "elm:M.elm:3-4:Model:type_alias")
        assert alias.stable_id == declared_arity_stable_id(
            kind="type_alias", lang="elm", path="M.elm", name="Model",
            qualified_name="Model", arity=None,
        )
        # Control: the custom type is unchanged (kind, node id, table id
        # filled later by the backstop).
        assert (custom.kind, custom.id) == ("type", "elm:M.elm:6-8:Msg:type")
        assert custom.stable_id is None
        assert make_type_stable_id("elm", "M.elm", "Msg")  # the table formula it takes


class TestElmShapeIds:
    """A function's shape covers its type annotation and its declaration
    (WI-gifak D8): the grammar gives the two as siblings."""

    def test_shape_covers_the_annotation_and_the_body(self, tmp_path: Path) -> None:
        make_elm_file(tmp_path, "Demo.elm", """module Demo exposing (..)


f : Int -> Int
f x =
    x


-- a comment between them is allowed
g : Int -> Int
-- here too
g x =
    if x > 1 then
        1

    else
        2


h : Int -> Int -> Int
h x =
    x


k x =
    x


other : Int
m x =
    x
""")
        by_name = {s.name: s for s in analyze_elm(tmp_path).symbols}
        shapes = {n: by_name[n].shape_id for n in "fghkm"}
        assert all(shapes.values()), shapes
        # f, g, h, k: the body, then the annotation's structure (a type's
        # name is a leaf, so ``Int`` and ``String`` alone would not), tell them apart.
        assert len({shapes[n] for n in "fghk"}) == 4, shapes
        # An annotation of another name is not m's.
        assert shapes["m"] == shapes["k"]
