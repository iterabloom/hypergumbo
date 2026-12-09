# SPDX-License-Identifier: AGPL-3.0-or-later
"""INV-zopiz: a parsed file's top-level calls and imports are emitted whether or
not the file declares a symbol.

Ruby, Go, Kotlin and C# kept a file for the edge pass only when pass 1 found a
symbol in it, and counted the rest as skipped. A file holding only top-level
code (an RSpec spec, a Go file of imports and ``var _ = register()``, an
import-only Kotlin file, a C# top-level-statements ``Program.cs``) therefore
emitted nothing, though its calls and imports anchor on the file node
(INV-bamij), which needs no declaration.

Each case analyses the symbol-less file alone, then the same text with one
declaration appended (the control, which was always kept). The property: the
file-anchored edges are the same in both, and the symbol-less file is counted
as analysed, not skipped.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.pass_silence import NO_CANDIDATE_CONSTRUCT
from hypergumbo_lang_mainstream.csharp import analyze_csharp
from hypergumbo_lang_mainstream.go import analyze_go
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin
from hypergumbo_lang_mainstream.ruby import analyze_ruby

_RSPEC = """\
require "json"
require_relative "foo"

RSpec.describe Foo do
  it "bars" do
    expect(Foo.bar(2)).to eq(3)
  end
end
"""

_GO_REGISTER = """\
package main

import (
\t"fmt"
\t"strings"
)

var _ = strings.ToUpper("x")
var _ = fmt.Sprintf("y")
"""

_KOTLIN_IMPORTS = """\
package app

import kotlin.collections.listOf
import java.util.UUID
"""

_CSHARP_PROGRAM = """\
using System;
using Microsoft.AspNetCore.Builder;

var builder = WebApplication.CreateBuilder(args);
var app = builder.Build();
app.MapGet("/", () => "Hello World!");
Console.WriteLine("starting");
app.Run();
"""

# (analyze, file name, symbol-less text, control declaration, the dst names
#  of edges the file must anchor: (edge type, substring of dst)).
_CASES: list[tuple[str, Callable[[Path], AnalysisResult], str, str, str, set[tuple[str, str]]]] = [
    ("ruby", analyze_ruby, "foo_spec.rb", _RSPEC, "def helper; end\n",
     {("imports", "json"), ("calls", "describe"), ("calls", "it"),
      ("calls", "expect"), ("calls", "bar")}),
    ("go", analyze_go, "register.go", _GO_REGISTER, "func helper() {}\n",
     {("imports", "fmt"), ("imports", "strings"),
      ("calls", "ToUpper"), ("calls", "Sprintf")}),
    ("kotlin", analyze_kotlin, "Imports.kt", _KOTLIN_IMPORTS, "fun helper() {}\n",
     {("imports", "kotlin.collections.listOf"), ("imports", "java.util.UUID")}),
    ("csharp", analyze_csharp, "Program.cs", _CSHARP_PROGRAM, "class K {}\n",
     {("imports", "System"), ("imports", "Microsoft.AspNetCore.Builder"),
      ("calls", "CreateBuilder"), ("calls", "MapGet"),
      ("calls", "WriteLine"), ("calls", "Run")}),
]


def _file_anchored(result: AnalysisResult, name: str) -> set[tuple[str, str]]:
    """(edge type, dst) of every calls/imports edge anchored on ``name``'s file node."""
    return {
        (e.edge_type, e.dst) for e in result.edges
        if e.edge_type in ("calls", "imports")
        and e.src.endswith(":file:file") and name in e.src
    }


def _analyse(tmp_path: Path, sub: str, name: str, text: str,
             analyze: Callable[[Path], AnalysisResult]) -> AnalysisResult:
    root = tmp_path / sub
    root.mkdir()
    (root / name).write_text(text)
    return analyze(root)


@pytest.mark.parametrize(
    "lang, analyze, name, text, declaration, expected",
    _CASES, ids=[c[0] for c in _CASES],
)
def test_symbolless_file_emits_its_top_level_edges(
    tmp_path: Path, lang: str, analyze: Callable[[Path], AnalysisResult],
    name: str, text: str, declaration: str, expected: set[tuple[str, str]],
) -> None:
    bare = _analyse(tmp_path, "bare", name, text, analyze)
    control = _analyse(tmp_path, "control", name, text + declaration, analyze)

    # Reach: the analyzer ran on the file, and the file declares nothing.
    assert bare.run is not None and not bare.skipped
    assert [s for s in bare.symbols if s.path.endswith(name)] == []

    # Control: with a declaration the file was always kept; its file-anchored
    # edges carry every expected (type, dst-name) pair.
    control_edges = _file_anchored(control, name)
    for edge_type, dst_part in expected:
        assert any(t == edge_type and dst_part in d for t, d in control_edges), (
            lang, edge_type, dst_part, sorted(control_edges))

    # The property: the symbol-less file anchors the same edges (no dst here
    # names the analysed file, so the two roots do not show in the ids).
    bare_edges = _file_anchored(bare, name)
    assert bare_edges == control_edges, (lang, sorted(bare_edges), sorted(control_edges))

    # Accounting: a parsed file is analysed, not skipped.
    assert bare.run.files_analyzed == 1, (lang, bare.run.files_analyzed)
    assert bare.run.files_skipped == 0, (lang, bare.run.files_skipped)


# A file that is read but holds nothing to emit: no declaration, no call, no
# import. Before INV-zopiz such a file was skipped, so the run read nothing and
# the orchestrator stamped ``no_candidate_files``; now it is read, and the
# analyzer must state its own silence rather than leave it ``unreported``.
_EMPTY_CASES = [
    ("ruby", analyze_ruby, "a.rb", "x = 1\n"),
    ("go", analyze_go, "a.go", "package main\n"),
    ("kotlin", analyze_kotlin, "a.kt", "package app\n"),
    ("csharp", analyze_csharp, "A.cs", "// nothing here\n"),
]


@pytest.mark.parametrize(
    "lang, analyze, name, text", _EMPTY_CASES, ids=[c[0] for c in _EMPTY_CASES],
)
def test_a_read_file_with_nothing_to_emit_states_its_silence(
    tmp_path: Path, lang: str, analyze: Callable[[Path], AnalysisResult],
    name: str, text: str,
) -> None:
    result = _analyse(tmp_path, "empty", name, text, analyze)
    # Reach: the file was read and nothing came out of it.
    assert result.run is not None and result.run.files_analyzed == 1, lang
    assert not result.symbols and not result.edges, (lang, result.symbols, result.edges)
    assert result.run.silence_reason == NO_CANDIDATE_CONSTRUCT, (
        lang, result.run.silence_reason)


def test_a_file_that_emits_has_no_silence_to_explain(tmp_path: Path) -> None:
    """Control: a run that emitted an edge states no silence reason."""
    result = _analyse(tmp_path, "ctl", "a.rb", 'require "json"\n', analyze_ruby)
    assert result.edges, result.edges
    assert result.run is not None and result.run.silence_reason == ""
