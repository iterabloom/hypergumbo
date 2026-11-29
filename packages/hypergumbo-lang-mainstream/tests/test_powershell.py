# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for PowerShell analysis pass.

Tests verify that the PowerShell analyzer correctly extracts:
- Function definitions
- Advanced functions (CmdletBinding)
- Parameters with types and defaults
- Command/function calls
- Module imports (Import-Module, using)
"""
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_mainstream import powershell as ps_module
from hypergumbo_lang_mainstream.powershell import (
    analyze_powershell,
    find_powershell_files,
    is_powershell_tree_sitter_available,
)
from hypergumbo_core.identity_schemes import SHAPE_ID_PREFIX, STABLE_ID_PREFIX


@pytest.fixture
def temp_repo(tmp_path: Path) -> Path:
    """Create a temporary repository for testing."""
    return tmp_path


class TestFindPowerShellFiles:
    """Tests for find_powershell_files function."""

    def test_finds_ps1_files(self, temp_repo: Path) -> None:
        """Finds .ps1 files in repo."""
        (temp_repo / "script.ps1").write_text("Write-Host 'Hello'")
        (temp_repo / "module.psm1").write_text("function Get-Data { }")
        (temp_repo / "README.md").write_text("# Docs")

        files = list(find_powershell_files(temp_repo))
        filenames = {f.name for f in files}

        assert "script.ps1" in filenames
        assert "module.psm1" in filenames
        assert "README.md" not in filenames

    def test_finds_nested_powershell_files(self, temp_repo: Path) -> None:
        """Finds PowerShell files in subdirectories."""
        scripts = temp_repo / "scripts"
        scripts.mkdir()
        (scripts / "deploy.ps1").write_text("Write-Host 'Deploy'")

        files = list(find_powershell_files(temp_repo))

        assert len(files) == 1
        assert files[0].name == "deploy.ps1"


class TestPowerShellTreeSitterAvailable:
    """Tests for tree-sitter availability check."""

    def test_availability_check_runs(self) -> None:
        """Availability check returns a boolean."""
        result = is_powershell_tree_sitter_available()
        assert isinstance(result, bool)


class TestPowerShellAnalysis:
    """Tests for PowerShell analysis with tree-sitter."""

    def test_analyzes_function(self, temp_repo: Path) -> None:
        """Detects function declarations."""
        (temp_repo / "script.ps1").write_text('''
function Get-User {
    param($UserId)
    return $UserId
}
''')

        result = analyze_powershell(temp_repo)

        assert not result.skipped
        assert any(s.kind == "function" and s.name == "Get-User" for s in result.symbols)

    def test_analyzes_multiple_functions(self, temp_repo: Path) -> None:
        """Detects multiple function declarations."""
        (temp_repo / "script.ps1").write_text('''
function Get-User { }
function Set-User { }
function Remove-User { }
''')

        result = analyze_powershell(temp_repo)

        func_names = {s.name for s in result.symbols if s.kind == "function"}
        assert "Get-User" in func_names
        assert "Set-User" in func_names
        assert "Remove-User" in func_names

    def test_function_signature(self, temp_repo: Path) -> None:
        """Function signatures include parameters and types."""
        (temp_repo / "script.ps1").write_text('''
function Get-User {
    param(
        [string]$UserId,
        [int]$Age = 30
    )
}
''')

        result = analyze_powershell(temp_repo)

        func = next(s for s in result.symbols if s.name == "Get-User")
        assert func.signature is not None
        assert "UserId" in func.signature
        assert "string" in func.signature

    def test_analyzes_command_calls(self, temp_repo: Path) -> None:
        """Detects command/function calls and creates edges."""
        (temp_repo / "script.ps1").write_text('''
function Main {
    Get-Process
    Stop-Service -Name "MyService"
}
''')

        result = analyze_powershell(temp_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 2

    def test_analyzes_import_module(self, temp_repo: Path) -> None:
        """Detects Import-Module and creates import edges."""
        (temp_repo / "script.ps1").write_text('''
Import-Module ActiveDirectory
Import-Module -Name AzureAD

function Get-Data { }
''')

        result = analyze_powershell(temp_repo)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert len(import_edges) >= 2

    def test_analyzes_using_statement(self, temp_repo: Path) -> None:
        """Detects using statements for module imports."""
        (temp_repo / "script.ps1").write_text('''
using module MyModule
using namespace System.Collections

function Main { }
''')

        result = analyze_powershell(temp_repo)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert any("MyModule" in e.dst for e in import_edges)

    def test_analyzes_filter(self, temp_repo: Path) -> None:
        """Detects filter definitions."""
        (temp_repo / "script.ps1").write_text('''
filter Get-ActiveUsers {
    if ($_.Status -eq 'Active') { $_ }
}
''')

        result = analyze_powershell(temp_repo)

        assert any(s.kind == "filter" and s.name == "Get-ActiveUsers" for s in result.symbols)

    def test_analyzes_workflow(self, temp_repo: Path) -> None:
        """Detects workflow definitions (PowerShell 5.1)."""
        (temp_repo / "script.ps1").write_text('''
workflow Deploy-Application {
    param($Server)
    InlineScript { Write-Host "Deploying" }
}
''')

        result = analyze_powershell(temp_repo)

        # Workflows may be parsed as functions depending on grammar
        symbols = {s.name for s in result.symbols}
        assert "Deploy-Application" in symbols


class TestPowerShellAnalysisUnavailable:
    """Tests for handling unavailable tree-sitter."""

    def test_skipped_when_unavailable(self, temp_repo: Path) -> None:
        """Returns skipped result when tree-sitter unavailable."""
        (temp_repo / "script.ps1").write_text("Write-Host 'Test'")

        with patch.object(ps_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="powershell analysis skipped"):
                result = ps_module.analyze_powershell(temp_repo)

        assert result.skipped is True
        assert "not available" in result.skip_reason


class TestPowerShellAnalysisRun:
    """Tests for PowerShell analysis run metadata."""

    def test_analysis_run_created(self, temp_repo: Path) -> None:
        """Analysis run is created with correct metadata."""
        (temp_repo / "script.ps1").write_text('''
function Main { }
''')

        result = analyze_powershell(temp_repo)

        assert result.run is not None
        assert result.run.pass_id == "powershell"
        assert result.run.files_analyzed >= 1

    def test_empty_repo(self, temp_repo: Path) -> None:
        """Empty repo returns run with 0 files analyzed."""
        result = analyze_powershell(temp_repo)

        assert result.run is not None
        assert result.run.files_analyzed == 0


class TestPowerShellCallResolution:
    """Tests for PowerShell call resolution."""

    def test_function_call_edge(self, temp_repo: Path) -> None:
        """Creates call edges when functions call other functions."""
        (temp_repo / "script.ps1").write_text('''
function Get-Helper {
    return "helper"
}

function Get-Main {
    $result = Get-Helper
    return $result
}
''')

        result = analyze_powershell(temp_repo)

        # Should have call edges from Get-Main to Get-Helper
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1
        main_calls = [e for e in call_edges if "Get-Main" in e.src]
        assert len(main_calls) >= 1
        assert any("Get-Helper" in e.dst for e in main_calls)

    def test_external_cmdlet_call(self, temp_repo: Path) -> None:
        """Creates call edges for external cmdlet calls with lower confidence."""
        (temp_repo / "script.ps1").write_text('''
function Show-Message {
    Write-Host "Hello World"
}
''')

        result = analyze_powershell(temp_repo)

        # Should have call edge to external Write-Host
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        external_calls = [e for e in call_edges if "external" in e.dst]
        assert len(external_calls) >= 1
        assert any("Write-Host" in e.dst for e in external_calls)
        # External calls have lower confidence
        for e in external_calls:
            assert e.confidence == 0.50

    def test_resolved_call_confidence(self, temp_repo: Path) -> None:
        """Resolved calls have higher confidence than external calls."""
        (temp_repo / "script.ps1").write_text('''
function Internal-Function {
}

function Caller {
    Internal-Function
}
''')

        result = analyze_powershell(temp_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # Find the resolved edge from Caller to Internal-Function
        resolved_call = next((e for e in call_edges if "Internal-Function" in e.dst and "external" not in e.dst), None)
        assert resolved_call is not None
        # A call bound by name at a full match has the name mark's base
        assert resolved_call.confidence == 0.70


class TestPowerShellStableId:
    """Tests for stable_id in PowerShell (ADR-0035 §1)."""

    def test_function_has_stable_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.powershell import analyze_powershell

        (tmp_path / "example.ps1").write_text(
            "function Get-Greeting {\n    Write-Host 'Hello'\n}\n"
        )
        result = analyze_powershell(tmp_path)
        func = next(s for s in result.symbols if s.kind == "function" and s.name == "Get-Greeting")
        assert func.stable_id is not None
        assert func.stable_id.startswith(STABLE_ID_PREFIX)


class TestPowerShellShapeId:
    """Tests for shape_id auto-wiring via node_for_symbol (spec §6 shape_id)."""

    def test_function_has_shape_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.powershell import analyze_powershell

        (tmp_path / "example.ps1").write_text(
            "function Get-Greeting {\n    Write-Host 'Hello'\n}\n"
        )
        result = analyze_powershell(tmp_path)
        func = next(s for s in result.symbols if s.kind == "function" and s.name == "Get-Greeting")
        assert func.shape_id is not None
        assert func.shape_id.startswith(SHAPE_ID_PREFIX)


class TestPowerShellCyclomaticComplexity:
    """INV-loguk slice C: callable PowerShell symbols carry non-null CC + LOC.
    Real-grammar verification (if/elseif/for/foreach/while/do/switch_clause/
    catch + -and/-or short-circuit via logical_expression)."""

    def test_branchy_function_has_cc_and_loc(self, tmp_path) -> None:
        from hypergumbo_lang_mainstream.powershell import analyze_powershell
        (tmp_path / "f.ps1").write_text("""function Get-Thing {
    param([int]$x)
    if ($x -gt 0 -and $x -lt 10) { Write-Output "small" }
    elseif ($x -ge 10) { Write-Output "big" }
    else { Write-Output "neg" }
    foreach ($i in 1..$x) { Write-Output $i }
    for ($j = 0; $j -lt $x; $j++) { Write-Output $j }
    while ($x -gt 0) { $x = $x - 1 }
    do { $x = $x + 1 } while ($x -lt 5)
    switch ($x) {
        1 { Write-Output "one" }
        2 { Write-Output "two" }
        default { Write-Output "other" }
    }
    try { Get-Item "foo" } catch { Write-Output "err" }
    if ($x -eq 1 -or $x -eq 2) { Write-Output "ok" }
}
""")
        result = analyze_powershell(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "Get-Thing")
        # base 1 + if x2 + elseif + foreach + for + while + do + 3 switch_clause
        #   + catch + -and + -or = 14
        assert fn.cyclomatic_complexity == 14
        assert fn.line_span is not None and fn.line_span >= 4

    def test_straight_line_function_cc_is_one(self, tmp_path) -> None:
        from hypergumbo_lang_mainstream.powershell import analyze_powershell
        (tmp_path / "g.ps1").write_text("function Get-Plain { param([int]$x) return $x }\n")
        result = analyze_powershell(tmp_path)
        fn = next(s for s in result.symbols
                  if s.kind == "function" and s.name == "Get-Plain")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_mainstream.powershell import analyze_powershell
        (tmp_path / "m.ps1").write_text("""function Test-It {
    param([int]$n)
    if ($n -gt 0) { return 1 }
    return 0
}
""")
        result = analyze_powershell(tmp_path)
        callable_kinds = ("function", "filter", "workflow")
        callables = [s for s in result.symbols if s.kind in callable_kinds]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in callable_kinds:
                assert s.cyclomatic_complexity is None, (s.kind, s.name)
