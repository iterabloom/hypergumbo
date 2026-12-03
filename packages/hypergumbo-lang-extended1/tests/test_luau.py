# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the Luau language analyzer."""

from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_lang_extended1 import luau as luau_module
from hypergumbo_lang_extended1.luau import (
    analyze_luau,
    find_luau_files,
    is_luau_tree_sitter_available,
)
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX


def make_luau_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create a Luau file in the temp directory."""
    file_path = tmp_path / name
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content)
    return file_path


class TestFindLuauFiles:
    """Tests for find_luau_files function."""

    def test_finds_luau_files(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "main.luau", "local x = 1")
        make_luau_file(tmp_path, "lib/utils.luau", "local y = 2")
        files = find_luau_files(tmp_path)
        assert len(files) == 2
        names = {f.name for f in files}
        assert names == {"main.luau", "utils.luau"}

    def test_ignores_lua_files(self, tmp_path: Path) -> None:
        """Luau analyzer only processes .luau files; .lua handled by lua-v1."""
        make_luau_file(tmp_path, "module.lua", "local x = 1")
        files = find_luau_files(tmp_path)
        assert files == []

    def test_mixed_lua_and_luau(self, tmp_path: Path) -> None:
        """Only .luau files are returned when both .lua and .luau exist."""
        make_luau_file(tmp_path, "module.lua", "local x = 1")
        make_luau_file(tmp_path, "types.luau", "export type Foo = {}")
        files = find_luau_files(tmp_path)
        assert len(files) == 1
        assert files[0].name == "types.luau"

    def test_empty_directory(self, tmp_path: Path) -> None:
        files = find_luau_files(tmp_path)
        assert files == []


class TestIsLuauTreeSitterAvailable:
    """Tests for is_luau_tree_sitter_available function."""

    def test_returns_true_when_available(self) -> None:
        result = is_luau_tree_sitter_available()
        assert result is True

    def test_returns_false_when_unavailable(self) -> None:
        with patch.object(luau_module._analyzer, "_check_grammar_available", return_value=False):
            assert luau_module.is_luau_tree_sitter_available() is False


class TestAnalyzeLuau:
    """Tests for analyze_luau function."""

    def test_skips_when_unavailable(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", "local x = 1")
        with patch.object(luau_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="luau analysis skipped"):
                result = luau_module.analyze_luau(tmp_path)
        assert result.skipped is True
        assert "not available" in result.skip_reason

    def test_extracts_local_function(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function helper()
    return 1
end
""")
        result = analyze_luau(tmp_path)
        assert not result.skipped
        func = next((s for s in result.symbols if s.kind == "function"), None)
        assert func is not None
        assert func.name == "helper"
        assert func.language == "luau"
        assert func.meta.get("local") is True

    def test_extracts_function_with_params(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function add(a, b)
    return a + b
end
""")
        result = analyze_luau(tmp_path)
        func = next((s for s in result.symbols if s.kind == "function"), None)
        assert func is not None
        assert "a" in func.meta.get("params", [])
        assert "b" in func.meta.get("params", [])
        assert func.signature == "add(a, b)"

    def test_extracts_typed_function(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function greet(name: string): string
    return "Hello, " .. name
end
""")
        result = analyze_luau(tmp_path)
        func = next((s for s in result.symbols if s.kind == "function"), None)
        assert func is not None
        params = func.meta.get("params", [])
        # Should have typed parameter
        assert len(params) >= 1

    def test_extracts_module_function(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local MyModule = {}

function MyModule.create()
    return {}
end
""")
        result = analyze_luau(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert len(funcs) == 1
        assert funcs[0].name == "MyModule.create"

    def test_extracts_method_function(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local MyClass = {}

function MyClass:init()
    self.value = 0
end
""")
        result = analyze_luau(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert len(funcs) == 1
        assert "MyClass" in funcs[0].name
        assert "init" in funcs[0].name

    def test_extracts_type_definition(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
type Player = {
    Name: string,
    Health: number,
}
""")
        result = analyze_luau(tmp_path)
        typ = next((s for s in result.symbols if s.kind == "type"), None)
        assert typ is not None
        assert typ.name == "Player"

    def test_extracts_exported_type(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
export type GameState = {
    Score: number,
}
""")
        result = analyze_luau(tmp_path)
        typ = next((s for s in result.symbols if s.kind == "type"), None)
        assert typ is not None
        assert typ.name == "GameState"
        assert typ.meta.get("exported") is True

    def test_extracts_module_variable(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local MyModule = {}
""")
        result = analyze_luau(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.name == "MyModule"
        assert var.meta.get("local") is True

    def test_ignores_lowercase_variables(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local count = 0
local name = "test"
""")
        result = analyze_luau(tmp_path)
        # Should not extract lowercase variables as modules
        vars = [s for s in result.symbols if s.kind == "variable"]
        assert len(vars) == 0

    def test_extracts_function_call_edge(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function helper()
    return 1
end

local function main()
    helper()
end
""")
        result = analyze_luau(tmp_path)
        edge = next(
            (e for e in result.edges if "helper" in e.dst and "unresolved" not in e.dst),
            None
        )
        assert edge is not None
        assert edge.edge_type == "calls"

    def test_extracts_module_method_call_edge(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function main()
    Helper.doWork()
end
""")
        result = analyze_luau(tmp_path)
        edge = next(
            (e for e in result.edges if "Helper" in e.dst),
            None
        )
        assert edge is not None
        assert edge.edge_type == "calls"

    def test_filters_builtin_calls(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function main()
    print("Hello")
    local x = math.abs(-5)
    local s = string.format("test %d", 1)
end
""")
        result = analyze_luau(tmp_path)
        # Should not have edges for print, math.abs, string.format
        builtin_edges = [
            e for e in result.edges
            if "print" in e.dst or "math" in e.dst or "string" in e.dst
        ]
        assert len(builtin_edges) == 0

    def test_filters_roblox_service_calls(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function main()
    local ReplicatedStorage = game:GetService("ReplicatedStorage")
    local Players = game:GetService("Players")
end
""")
        result = analyze_luau(tmp_path)
        # Should not have edges for game:GetService
        game_edges = [e for e in result.edges if "game" in e.dst or "GetService" in e.dst]
        assert len(game_edges) == 0

    def test_resolved_call_has_high_confidence(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function helper()
    return 1
end

local function main()
    helper()
end
""")
        result = analyze_luau(tmp_path)
        edge = next(
            (e for e in result.edges if "helper" in e.dst and "unresolved" not in e.dst),
            None
        )
        assert edge is not None
        assert edge.confidence == 1.0

    def test_unresolved_call_has_low_confidence(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function main()
    ExternalModule.doSomething()
end
""")
        result = analyze_luau(tmp_path)
        edge = next(
            (e for e in result.edges if "unresolved" in e.dst),
            None
        )
        assert edge is not None
        assert edge.confidence == 0.6
        # WI-bagon: dst must be a well-formed 5-part id
        # (lang:path:span:name:kind), not a 2-part 'unresolved:{name}',
        # which falls through ir._parse_dangling_id and produces boundary
        # nodes with language='unresolved' (sentinel leak; INV-nodij).
        parts = edge.dst.split(":")
        assert len(parts) == 5, (
            f"unresolved-call dst must be 5-part, got {edge.dst!r}"
        )
        assert parts[0] == "luau", (
            f"language slot must be 'luau', got {parts[0]!r}: {edge.dst!r}"
        )

    def test_pass_id(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function test()
end
""")
        result = analyze_luau(tmp_path)
        func = next((s for s in result.symbols if s.kind == "function"), None)
        assert func is not None
        assert func.origin == ["luau"]

    def test_analysis_run_metadata(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", "local x = 1")
        result = analyze_luau(tmp_path)
        assert result.run is not None
        assert result.run.pass_id == "luau"
        assert result.run.execution_id.startswith("uuid:")
        assert result.run.duration_ms >= 0

    def test_empty_repo(self, tmp_path: Path) -> None:
        result = analyze_luau(tmp_path)
        assert result.symbols == []
        assert result.edges == []
        assert result.run is not None

    def test_stable_ids(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function myFunc()
end
""")
        result = analyze_luau(tmp_path)
        func = next((s for s in result.symbols if s.kind == "function"), None)
        assert func is not None
        assert func.id != func.stable_id
        assert func.id.startswith("luau:test.luau:")
        assert func.stable_id.startswith(STABLE_ID_PREFIX)

    def test_span_info(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local function myFunc()
end
""")
        result = analyze_luau(tmp_path)
        func = next((s for s in result.symbols if s.kind == "function"), None)
        assert func is not None
        assert func.span is not None
        assert func.span.start_line >= 1
        assert func.span.end_line >= func.span.start_line

    def test_multiple_types(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
type Point = { x: number, y: number }
type Color = { r: number, g: number, b: number }
export type Config = { debug: boolean }
""")
        result = analyze_luau(tmp_path)
        types = [s for s in result.symbols if s.kind == "type"]
        assert len(types) == 3
        names = {t.name for t in types}
        assert "Point" in names
        assert "Color" in names
        assert "Config" in names

    def test_self_method_call(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "test.luau", """
local MyClass = {}

function MyClass:helper()
    return 1
end

function MyClass:main()
    self:helper()
end
""")
        result = analyze_luau(tmp_path)
        # self:helper() call should be extracted
        edges = [e for e in result.edges if "helper" in e.dst]
        assert len(edges) >= 1


class TestLuauCyclomaticComplexity:
    """INV-loguk: callable luau symbols carry non-null CC + LOC.
    Real-grammar verification (if/elseif/for/while/repeat + and/or)."""

    def test_branchy_callables_have_expected_cc(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.luau import analyze_luau
        (tmp_path / 'c.luau').write_text('local function classify(n)\n\tif n > 100 and n < 200 then\n\t\treturn 1\n\telseif n > 50 or n == 0 then\n\t\treturn 2\n\telse\n\t\tif n < 0 then\n\t\t\treturn 3\n\t\tend\n\tend\n\tfor i = 1, n do print(i) end\n\twhile n > 0 do n = n - 1 end\n\trepeat n = n + 1 until n > 10\n\treturn 4\nend')
        result = analyze_luau(tmp_path)
        assert not result.skipped
        by = {s.name: s for s in result.symbols if s.kind in ('function',)}
        assert by['classify'].cyclomatic_complexity == 9, by['classify'].cyclomatic_complexity
        assert by['classify'].line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.luau import analyze_luau
        (tmp_path / 'c.luau').write_text('local function classify(n)\n\tif n > 100 and n < 200 then\n\t\treturn 1\n\telseif n > 50 or n == 0 then\n\t\treturn 2\n\telse\n\t\tif n < 0 then\n\t\t\treturn 3\n\t\tend\n\tend\n\tfor i = 1, n do print(i) end\n\twhile n > 0 do n = n - 1 end\n\trepeat n = n + 1 until n > 10\n\treturn 4\nend')
        result = analyze_luau(tmp_path)
        callables = [s for s in result.symbols if s.kind in ('function',)]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ('function',):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestLuauCallerAndCalleeByFile:
    """WI-jusah (WI-kosar family): a call's CALLER is the function that
    contains it, found by POSITION (``symbols_at`` / ``symbol_declared_by``),
    and a callee binds THIS file's definition before the run-wide registry.

    A name lookup in a registry built from ``global_symbols``, which keeps
    one symbol per name (last file wins), would make two files that each
    define ``local function helper`` send one file's calls out of, or into,
    the other file's ``helper``.
    """

    @staticmethod
    def _calls(result: AnalysisResult) -> list:
        return [e for e in result.edges if e.edge_type == "calls"]

    def test_two_files_same_name_caller_stays_in_its_file(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "a.luau", (
            "local function alpha()\nend\n\n"
            "local function helper()\n    alpha()\nend\n"
        ))
        make_luau_file(tmp_path, "b.luau", (
            "local function beta()\nend\n\n"
            "local function helper()\n    beta()\nend\n"
        ))
        result = analyze_luau(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        calls = self._calls(result)
        # Reach: both helpers' calls are emitted and resolved.
        targets = {by_id[e.dst].name for e in calls if e.dst in by_id}
        assert targets == {"alpha", "beta"}
        assert len(calls) == 2
        for e in calls:
            src, dst = by_id[e.src], by_id[e.dst]
            assert src.name == "helper"
            # The callee is defined once, so it names the call's file; the
            # caller must be that file's ``helper``.
            assert src.path == dst.path, (e.src, e.dst)
            assert src.span.start_line <= e.line <= src.span.end_line

    def test_two_files_same_name_callee_binds_own_file(self, tmp_path: Path) -> None:
        # b.luau is padded so its call line (7) lies outside a.luau's ``run``
        # (4-6) and vice versa: a call's line then names its file.
        for name, pad in (("a.luau", ""), ("b.luau", "\n\n")):
            make_luau_file(tmp_path, name, pad + (
                "local function helper()\nend\n\n"
                "local function run()\n    helper()\nend\n"
            ))
        result = analyze_luau(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        calls = self._calls(result)
        assert sorted(e.line for e in calls) == [5, 7]
        file_of_line = {5: "a.luau", 7: "b.luau"}
        for e in calls:
            src, dst = by_id[e.src], by_id[e.dst]
            assert (src.name, dst.name) == ("run", "helper")
            assert src.path == dst.path == file_of_line[e.line], (e.line, e.src, e.dst)

    def test_qualified_callee_in_other_file_still_resolves(self, tmp_path: Path) -> None:
        # A same-file SHORT name must not pre-empt another file's exact
        # ``Module.fn`` match.
        make_luau_file(tmp_path, "m.luau", (
            "local Mod = {}\nfunction Mod.go()\nend\nreturn Mod\n"
        ))
        make_luau_file(tmp_path, "u.luau", (
            "local function go()\nend\n\n"
            "local function run()\n    Mod.go()\nend\n"
        ))
        result = analyze_luau(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        (edge,) = self._calls(result)
        assert by_id[edge.dst].name == "Mod.go"
        assert by_id[edge.dst].path == "m.luau"
        assert by_id[edge.src].path == "u.luau"

    def test_nested_function_call_credits_innermost_function(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "n.luau", (
            "local function beta()\nend\n\n"
            "local function outer()\n"
            "    local function inner()\n"
            "        beta()\n"
            "    end\n"
            "    inner()\n"
            "end\n"
        ))
        result = analyze_luau(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        pairs = {
            (by_id[e.src].name, by_id[e.dst].name) for e in self._calls(result)
        }
        assert pairs == {("inner", "beta"), ("outer", "inner")}

    def test_anonymous_function_call_credits_enclosing_named_function(
        self, tmp_path: Path,
    ) -> None:
        make_luau_file(tmp_path, "x.luau", (
            "local function go()\nend\n\n"
            "local function run()\n"
            "    local cb = function()\n"
            "        go()\n"
            "    end\n"
            "end\n"
        ))
        result = analyze_luau(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        (edge,) = self._calls(result)
        assert (by_id[edge.src].name, by_id[edge.dst].name) == ("run", "go")

    def test_top_level_call_comes_from_the_file(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "t.luau", (
            "local function go()\nend\n\ngo()\n"
        ))
        result = analyze_luau(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        (edge,) = self._calls(result)
        assert edge.src not in by_id
        # The file's node, which the orchestrator materialises: it was the
        # string ``luau:t.luau:file``, which no node carries.
        assert edge.src == "luau:t.luau:1-1:file:file"
        assert by_id[edge.dst].name == "go"

    def test_every_call_endpoint_is_an_id(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.edge_target import non_id_edge_endpoints

        make_luau_file(tmp_path, "t.luau", (
            "local function go()\nend\n\n"
            "go()\nmissing()\nobj:method()\n"
        ))
        result = analyze_luau(tmp_path)
        calls = self._calls(result)
        assert {e.src for e in calls} == {"luau:t.luau:1-1:file:file"}
        assert [e.dst for e in calls][1:] == [
            "luau:unresolved:0-0:missing:unresolved",
            # ``obj:method``: a colon in the name slot would be no id.
            "luau:unresolved:0-0:obj.method:unresolved",
        ]
        assert non_id_edge_endpoints(result.symbols, result.edges) == []

    def test_call_with_no_named_callee_is_skipped(self, tmp_path: Path) -> None:
        # ``make()()``: the outer call's callee is itself a call, so only the
        # inner ``make()`` names a function.
        make_luau_file(tmp_path, "c.luau", (
            "local function make()\nend\n\n"
            "local function run()\n    make()()\nend\n"
        ))
        result = analyze_luau(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        (edge,) = self._calls(result)
        assert (by_id[edge.src].name, by_id[edge.dst].name) == ("run", "make")


class TestLuauResolvedBy:
    """``meta["resolved_by"]`` per route of ``_resolve_callee`` (audit 0030)."""

    def test_each_route_carries_its_value(self, tmp_path: Path) -> None:
        make_luau_file(tmp_path, "lib.luau", """local Mod = {}
function Mod.run()
end
function common()
end
return Mod
""")
        make_luau_file(tmp_path, "main.luau", """local function helper()
end
local function main()
    helper()
    Mod.run()
    common()
    obj.common()
    missing()
end
""")
        result = analyze_luau(tmp_path)
        calls = {
            (e.line, e.dst.split(":")[-2]): e.resolved_by
            for e in result.edges if e.edge_type == "calls"
        }
        # A local function of this file.
        assert calls[(4, "helper")] == "same_file"
        # ``Mod.run`` as written names its owner.
        assert calls[(5, "Mod.run")] == "qualified"
        # A short name found in the run-wide registry.
        assert calls[(6, "common")] == "name"
        # ``obj.common`` is no key; its last segment is.
        assert calls[(7, "common")] == "name"
        # No target, no mark.
        assert calls[(8, "missing")] is None

    def test_a_name_two_files_declare_is_unresolved(self, tmp_path: Path) -> None:
        """Nothing chooses between two declarations: the call is a refused
        tie, unresolved, never the one registered last (ADR-0064)."""
        for name, n in (("a.luau", 1), ("b.luau", 2)):
            make_luau_file(tmp_path, name, f"function helper()\n    return {n}\nend\n")
        make_luau_file(tmp_path, "main.luau", "local function main()\n    helper()\nend\n")
        result = analyze_luau(tmp_path)
        (edge,) = [e for e in result.edges if e.edge_type == "calls"]
        assert ":unresolved" in edge.dst
        assert edge.resolved_by is None

    def test_a_tied_qualified_name_is_not_retried_by_its_short_name(
        self, tmp_path: Path,
    ) -> None:
        """``M.make`` two modules declare is a refused tie; the search stops
        there and does not bind the one plain ``make`` of the run instead."""
        for name in ("a.luau", "b.luau"):
            make_luau_file(tmp_path, name, "local M = {}\nfunction M.make()\nend\nreturn M\n")
        make_luau_file(tmp_path, "c.luau", "function make()\nend\n")
        make_luau_file(tmp_path, "main.luau", "local function main()\n    M.make()\nend\n")
        result = analyze_luau(tmp_path)
        (edge,) = [e for e in result.edges if e.edge_type == "calls"]
        assert ":unresolved" in edge.dst


class TestLuauTieCandidates:
    """A refused tie says what it was among (``meta["candidates"]``, ADR-0064
    ruling 5), as the analyzers that emit through ``make_unresolved_edge``."""

    def test_a_tie_lists_the_declarations_it_was_among(self, tmp_path: Path) -> None:
        for name, n in (("a.luau", 1), ("b.luau", 2)):
            make_luau_file(tmp_path, name, f"function helper()\n    return {n}\nend\n")
        make_luau_file(tmp_path, "main.luau", "local function main()\n    helper()\nend\n")
        result = analyze_luau(tmp_path)
        helpers = sorted(s.id for s in result.symbols if s.name == "helper")
        (edge,) = [e for e in result.edges if e.edge_type == "calls"]
        # Reach first: the call is still unresolved, no target chosen.
        assert ":unresolved" in edge.dst
        assert len(helpers) == 2
        assert edge.meta["candidates"] == helpers
        assert "candidates_cut" not in edge.meta

    def test_a_tied_qualified_name_lists_its_holders_not_the_short_name(
        self, tmp_path: Path,
    ) -> None:
        """The search stops at the tied ``M.make``: its list is the two
        ``M.make`` declarations, never the plain ``make`` a shorter key finds."""
        for name in ("a.luau", "b.luau"):
            make_luau_file(tmp_path, name, "local M = {}\nfunction M.make()\nend\nreturn M\n")
        make_luau_file(tmp_path, "c.luau", "function make()\nend\n")
        make_luau_file(tmp_path, "main.luau", "local function main()\n    M.make()\nend\n")
        result = analyze_luau(tmp_path)
        tied = sorted(s.id for s in result.symbols if s.name == "M.make")
        (edge,) = [e for e in result.edges if e.edge_type == "calls"]
        assert ":unresolved" in edge.dst
        assert edge.meta["candidates"] == tied

    def test_a_name_nothing_declares_lists_nothing(self, tmp_path: Path) -> None:
        """Control: no lookup refused a choice, so the stub states none."""
        make_luau_file(tmp_path, "main.luau", "local function main()\n    missing()\nend\n")
        result = analyze_luau(tmp_path)
        (edge,) = [e for e in result.edges if e.edge_type == "calls"]
        assert ":unresolved" in edge.dst
        assert "candidates" not in (edge.meta or {})

    def test_a_resolved_call_lists_nothing(self, tmp_path: Path) -> None:
        """Control: one declaration binds; the edge carries no list."""
        make_luau_file(tmp_path, "a.luau", "function helper()\nend\n")
        make_luau_file(tmp_path, "main.luau", "local function main()\n    helper()\nend\n")
        result = analyze_luau(tmp_path)
        (edge,) = [e for e in result.edges if e.edge_type == "calls"]
        assert ":unresolved" not in edge.dst
        assert "candidates" not in (edge.meta or {})

    def test_a_long_tie_is_cut_and_says_so(self, tmp_path: Path) -> None:
        """Ten holders: eight listed, the two left out counted."""
        for n in range(10):
            make_luau_file(tmp_path, f"m{n}.luau", "function helper()\nend\n")
        make_luau_file(tmp_path, "main.luau", "local function main()\n    helper()\nend\n")
        result = analyze_luau(tmp_path)
        helpers = sorted(s.id for s in result.symbols if s.name == "helper")
        (edge,) = [e for e in result.edges if e.edge_type == "calls"]
        assert ":unresolved" in edge.dst
        assert edge.meta["candidates"] == helpers[:8]
        assert edge.meta["candidates_cut"] == 2
