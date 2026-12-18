# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for TOML analyzer using tree-sitter-toml.

Tests verify that the analyzer correctly extracts:
- Table definitions (sections)
- Key-value pair bindings
- Dependency declarations (Cargo.toml, pyproject.toml)
- Array of tables (e.g., [[bin]])
"""

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.ir import PASS_VERSION
from hypergumbo_core import __version__
from hypergumbo_lang_mainstream.toml_config import (
    PASS_ID,
    analyze_toml_files,
    find_toml_files,
)

def test_pass_metadata():
    """Verify pass ID and version are set correctly."""
    assert PASS_ID == "toml"
    assert PASS_VERSION == __version__

def test_analyze_table(tmp_path):
    """Test detection of table definitions."""
    toml_file = tmp_path / "config.toml"
    toml_file.write_text("""
[package]
name = "myproject"
version = "0.1.0"
""")
    result = analyze_toml_files(tmp_path)

    assert not result.skipped
    tables = [s for s in result.symbols if s.kind == "table"]
    assert len(tables) >= 1
    assert any(t.name == "package" for t in tables)

def test_analyze_nested_table(tmp_path):
    """Test detection of nested tables."""
    toml_file = tmp_path / "config.toml"
    toml_file.write_text("""
[package.metadata]
key = "value"

[package.metadata.docs]
enable = true
""")
    result = analyze_toml_files(tmp_path)

    tables = [s for s in result.symbols if s.kind == "table"]
    assert len(tables) >= 2

def test_analyze_cargo_dependencies(tmp_path):
    """Test detection of Rust dependencies from Cargo.toml."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[package]
name = "mycrate"

[dependencies]
serde = "1.0"
tokio = { version = "1.0", features = ["full"] }

[dev-dependencies]
criterion = "0.5"
""")
    result = analyze_toml_files(tmp_path)

    deps = [s for s in result.symbols if s.kind == "dependency"]
    assert len(deps) >= 3
    assert any(d.name == "serde" for d in deps)
    assert any(d.name == "tokio" for d in deps)
    assert any(d.name == "criterion" for d in deps)


def test_cargo_dev_and_build_deps_emit_dependency_scope_meta(tmp_path):
    """WI-limas: cargo [dev-dependencies] and [build-dependencies] tables
    should emit ``meta["dependency_scope"]`` so the post-Wave-6
    config-conventions YAML rules can disambiguate them from production
    dependencies via meta_match.
    """
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[package]
name = "mycrate"

[dependencies]
serde = "1.0"

[dev-dependencies]
criterion = "0.5"

[build-dependencies]
cc = "1.0"
""")
    result = analyze_toml_files(tmp_path)

    deps = [s for s in result.symbols if s.kind == "dependency"]
    by_name = {d.name: d for d in deps}

    # Production dependencies have NO dependency_scope meta (or scope=None).
    serde = by_name["serde"]
    assert serde.meta is None or serde.meta.get("dependency_scope") is None

    # Dev dependencies emit dependency_scope=dev.
    criterion = by_name["criterion"]
    assert criterion.meta is not None
    assert criterion.meta.get("dependency_scope") == "dev"

    # Build dependencies emit dependency_scope=build.
    cc = by_name["cc"]
    assert cc.meta is not None
    assert cc.meta.get("dependency_scope") == "build"

def test_analyze_pyproject_dependencies(tmp_path):
    """Test detection of Python dependencies from pyproject.toml."""
    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text("""
[project]
name = "mypackage"
dependencies = [
    "requests>=2.0",
    "click",
]

[project.optional-dependencies]
dev = ["pytest", "black"]
""")
    result = analyze_toml_files(tmp_path)

    # Should detect the project
    projects = [s for s in result.symbols if s.kind == "project"]
    assert len(projects) >= 1

    # Should also detect dependencies
    deps = [s for s in result.symbols if s.kind == "dependency"]
    assert len(deps) >= 2
    dep_names = [d.name for d in deps]
    assert "requests" in dep_names
    assert "click" in dep_names

def test_analyze_pyproject_scripts(tmp_path):
    """Test detection of CLI entry points from pyproject.toml [project.scripts].

    The [project.scripts] table defines console script entry points - CLI commands
    that are installed when the package is installed.
    """
    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text("""
[project]
name = "mypackage"

[project.scripts]
my-cli = "mypackage.cli:main"
my-tool = "mypackage.tool:run"
""")
    result = analyze_toml_files(tmp_path)

    # Should detect script entry points
    scripts = [s for s in result.symbols if s.kind == "file" and s.meta and s.meta.get("entry_role") == "script"]
    assert len(scripts) >= 2

    my_cli = next((s for s in scripts if s.name == "my-cli"), None)
    assert my_cli is not None
    assert my_cli.meta is not None
    assert my_cli.meta.get("entry_point") == "mypackage.cli:main"
    # ADR-0032: canonical_name no longer set (was redundant with name=); name still holds the value.
    assert my_cli.name == "my-cli"  # CLI command name

def test_pyproject_scripts_emit_defines_target_edges(tmp_path):
    """pyproject.toml [project.scripts] should emit defines_target edges.

    Entry points like "mypackage.cli:main" produce defines_target edges
    whose dst is a well-formed Python id (so create_boundary_nodes
    cannot misclassify the path as a language token, INV-nodij), and
    whose meta carries both ``target_path`` (for the build-target
    linker's path lookup) and ``target_function`` (the entry-point
    function name).
    """
    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text("""
[project]
name = "mypackage"

[project.scripts]
my-cli = "mypackage.cli:main"
my-tool = "mypackage.tool:run"
""")
    result = analyze_toml_files(tmp_path)

    dt_edges = [e for e in result.edges if e.edge_type == "defines_target"]
    assert len(dt_edges) >= 2, (
        f"Expected defines_target edges for pyproject.toml scripts, got {len(dt_edges)}"
    )

    # target_path is now in meta (was the dst). The dst is a well-formed
    # Python id of the entry-point function.
    target_paths_in_meta = {(e.meta or {}).get("target_path") for e in dt_edges}
    assert "mypackage/cli.py" in target_paths_in_meta
    assert "mypackage/tool.py" in target_paths_in_meta

    cli_edge = next(
        e for e in dt_edges if (e.meta or {}).get("target_path") == "mypackage/cli.py"
    )
    assert cli_edge.meta is not None
    assert cli_edge.meta.get("target_function") == "main"
    # Dst must have the 5-part Python id shape so _parse_dangling_id
    # recognises it cleanly (INV-nodij).
    assert cli_edge.dst == "python:mypackage.cli:0-0:main:unresolved"


def test_pyproject_scripts_declare_build_target_main_evidence(tmp_path):
    """INV-zatug: a [project.scripts] entry is a build target's main entry
    point, so it must DECLARE that pathway rather than inherit Edge.create's
    ``ast_call_direct`` default.

    The default silently labelled these manifest declarations as "inferred
    from a direct (non-method) call site", which is not what a
    ``console = "pkg.cli:main"`` line is. The mislabel was load-bearing: the
    ADR-0039 range check then judged the edge against the *call-site* band
    [0.5, 0.85] and flagged its (entirely justified) high confidence as an
    over-claim. Fixing the confidence instead of the label would have encoded
    the lie — a manifest entry that literally names its target is not a
    low-confidence inference.
    """
    from hypergumbo_core.confidence import confidence_within_band

    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text("""
[project]
name = "mypackage"

[project.scripts]
my-cli = "mypackage.cli:main"
""")
    result = analyze_toml_files(tmp_path)

    dt_edges = [e for e in result.edges if e.edge_type == "defines_target"]
    assert dt_edges, "expected a defines_target edge for the console script"
    for edge in dt_edges:
        assert edge.evidence_type == "build_target_main", (
            f"declared pathway expected, got {edge.evidence_type!r}"
        )
        assert confidence_within_band(edge.evidence_type, edge.confidence), (
            f"{edge.confidence} outside the band for {edge.evidence_type}"
        )
    # Derived at the ir.py chokepoint, not hand-written: 1.0 is a reserved
    # ceiling (no detection method is certain), which is what the old literal
    # breached.
    assert all(e.confidence_source == "evidence_derived" for e in dt_edges)
    assert all(e.confidence < 1.0 for e in dt_edges)


def test_pyproject_scripts_dst_is_well_formed_id(tmp_path):
    """INV-nodij regression: every pyproject script defines_target dst
    parses cleanly into 5 colon-separated id slots, so the boundary
    node synthesizer never stuffs a path into the language slot.
    """
    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text("""
[project]
name = "mypackage"

[project.scripts]
cli = "mypackage.cli:main"
""")
    result = analyze_toml_files(tmp_path)
    dt_edges = [e for e in result.edges if e.edge_type == "defines_target"]
    assert dt_edges
    for e in dt_edges:
        parts = e.dst.split(":")
        assert len(parts) == 5, (
            f"defines_target dst must be a 5-part id (lang:path:span:name:kind), "
            f"got {e.dst!r} ({len(parts)} parts)"
        )
        assert parts[0] == "python", (
            f"Python entry-point dst language slot should be 'python', got {parts[0]!r}"
        )
        assert "/" not in parts[0], (
            f"Language slot must not contain '/': {parts[0]!r} (would re-introduce INV-nodij)"
        )


def test_pyproject_scripts_no_colon_no_edge(tmp_path):
    """Entry point without colon (no module:function format) produces no edge."""
    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text("""
[project]
name = "mypackage"

[project.scripts]
broken = "just_a_module"
""")
    result = analyze_toml_files(tmp_path)
    dt_edges = [e for e in result.edges if e.edge_type == "defines_target"]
    assert len(dt_edges) == 0


def test_pyproject_scripts_empty_parts_no_edge(tmp_path):
    """Entry point with empty module or function (e.g., ':main') produces no edge."""
    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text("""
[project]
name = "mypackage"

[project.scripts]
bad1 = ":main"
bad2 = "module:"
""")
    result = analyze_toml_files(tmp_path)
    dt_edges = [e for e in result.edges if e.edge_type == "defines_target"]
    assert len(dt_edges) == 0


def test_pyproject_gui_scripts_emit_defines_target_edges(tmp_path):
    """pyproject.toml [project.gui-scripts] should also emit defines_target edges."""
    toml_file = tmp_path / "pyproject.toml"
    toml_file.write_text("""
[project]
name = "mypackage"

[project.gui-scripts]
my-gui = "mypackage.gui:start"
""")
    result = analyze_toml_files(tmp_path)

    dt_edges = [e for e in result.edges if e.edge_type == "defines_target"]
    assert len(dt_edges) >= 1
    assert any((e.meta or {}).get("target_path") == "mypackage/gui.py" for e in dt_edges)
    assert any(e.dst == "python:mypackage.gui:0-0:start:unresolved" for e in dt_edges)


def test_analyze_table_array(tmp_path):
    """Test detection of array of tables (e.g., [[bin]])."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[[bin]]
name = "cli"
path = "src/cli.rs"

[[bin]]
name = "server"
path = "src/server.rs"
""")
    result = analyze_toml_files(tmp_path)

    bins = [s for s in result.symbols if s.kind == "binary"]
    assert len(bins) >= 2
    assert any(b.name == "cli" for b in bins)
    assert any(b.name == "server" for b in bins)

def test_analyze_library(tmp_path):
    """Test detection of library configuration."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[lib]
name = "mylib"
crate-type = ["cdylib"]
""")
    result = analyze_toml_files(tmp_path)

    libs = [s for s in result.symbols if s.kind == "library"]
    assert len(libs) >= 1

def test_find_toml_files(tmp_path):
    """Test that TOML files are discovered correctly."""
    (tmp_path / "Cargo.toml").write_text("[package]")
    (tmp_path / "pyproject.toml").write_text("[project]")
    (tmp_path / "config.toml").write_text("[settings]")
    (tmp_path / "not_toml.txt").write_text("hello")
    (tmp_path / "subdir").mkdir()
    (tmp_path / "subdir" / "nested.toml").write_text("[nested]")

    files = list(find_toml_files(tmp_path))
    assert len(files) >= 4

def test_analyze_empty_directory(tmp_path):
    """Test analysis of directory with no TOML files."""
    result = analyze_toml_files(tmp_path)

    assert not result.skipped
    assert len(result.symbols) == 0
    assert len(result.edges) == 0

def test_analysis_run_metadata(tmp_path):
    """Test that AnalysisRun metadata is correctly set."""
    toml_file = tmp_path / "test.toml"
    toml_file.write_text("[section]")

    result = analyze_toml_files(tmp_path)

    assert result.run is not None
    assert result.run.pass_id == PASS_ID
    assert result.run.version == PASS_VERSION
    assert result.run.files_analyzed >= 1
    assert result.run.duration_ms >= 0

def test_syntax_error_handling(tmp_path):
    """Test that syntax errors don't crash the analyzer."""
    toml_file = tmp_path / "broken.toml"
    toml_file.write_text("[invalid = = =")

    # Should not raise an exception
    result = analyze_toml_files(tmp_path)

    # Result should still be valid
    assert isinstance(result, AnalysisResult)

def test_span_information(tmp_path):
    """Test that span information is correct."""
    toml_file = tmp_path / "span.toml"
    toml_file.write_text("""[package]
name = "test"
""")
    result = analyze_toml_files(tmp_path)

    tables = [s for s in result.symbols if s.kind == "table"]
    assert len(tables) >= 1

    # Check span
    assert tables[0].span.start_line >= 1
    assert tables[0].span.end_line >= tables[0].span.start_line

def test_tree_sitter_not_available():
    """Test graceful degradation when tree-sitter is not available."""
    from hypergumbo_lang_mainstream.toml_config import is_toml_tree_sitter_available

    # The function should return a boolean
    result = is_toml_tree_sitter_available()
    assert isinstance(result, bool)

def test_workspace_detection(tmp_path):
    """Test detection of Cargo workspace."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[workspace]
members = ["crates/*"]
resolver = "2"
""")
    result = analyze_toml_files(tmp_path)

    workspaces = [s for s in result.symbols if s.kind == "workspace"]
    assert len(workspaces) >= 1

def test_analyze_test_section(tmp_path):
    """Test detection of [[test]] sections."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[[test]]
name = "integration_tests"
path = "tests/integration.rs"
""")
    result = analyze_toml_files(tmp_path)

    tests = [s for s in result.symbols if s.kind == "test"]
    assert len(tests) >= 1
    assert any(t.name == "integration_tests" for t in tests)

def test_analyze_example_section(tmp_path):
    """Test detection of [[example]] sections."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[[example]]
name = "demo"
path = "examples/demo.rs"
""")
    result = analyze_toml_files(tmp_path)

    examples = [s for s in result.symbols if s.kind == "example"]
    assert len(examples) >= 1
    assert any(e.name == "demo" for e in examples)

def test_analyze_bench_section(tmp_path):
    """Test detection of [[bench]] sections."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[[bench]]
name = "perf_test"
harness = false
""")
    result = analyze_toml_files(tmp_path)

    benchmarks = [s for s in result.symbols if s.kind == "benchmark"]
    assert len(benchmarks) >= 1
    assert any(b.name == "perf_test" for b in benchmarks)

def test_build_target_source_file_edge(tmp_path):
    """Test that build targets create edges to their source files."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[[bin]]
name = "cli"
path = "src/cli.rs"

[[test]]
name = "integration"
path = "tests/integration.rs"
""")
    result = analyze_toml_files(tmp_path)

    # Check edges are created linking targets to source files
    edges = [e for e in result.edges if e.edge_type == "defines_target"]
    assert len(edges) >= 2

    # Edges should point from target to source file path
    dst_paths = [e.dst for e in edges]
    assert any("src/cli.rs" in dst for dst in dst_paths)
    assert any("tests/integration.rs" in dst for dst in dst_paths)

def test_build_target_path_in_meta(tmp_path):
    """Test that build targets store source path in meta."""
    toml_file = tmp_path / "Cargo.toml"
    toml_file.write_text("""
[[bin]]
name = "mybin"
path = "src/bin/main.rs"
""")
    result = analyze_toml_files(tmp_path)

    bins = [s for s in result.symbols if s.kind == "binary"]
    assert len(bins) >= 1

    # Check meta contains the path
    mybin = next(b for b in bins if b.name == "mybin")
    assert mybin.meta is not None
    assert mybin.meta.get("path") == "src/bin/main.rs"


def test_skipped_when_grammar_unavailable(tmp_path):
    """Returns skipped result when tree-sitter-toml grammar is unavailable."""
    from unittest.mock import patch
    import pytest
    import hypergumbo_lang_mainstream.toml_config as toml_module

    with patch.object(toml_module._analyzer, "_check_grammar_available", return_value=False):
        with pytest.warns(UserWarning, match="toml analysis skipped"):
            result = toml_module.analyze_toml_files(tmp_path)

    assert result.skipped is True
    assert "not available" in result.skip_reason


def test_files_are_analysed_in_the_order_discovery_finds_them(tmp_path) -> None:
    """The analyzer keeps discovery's file order.

    It de-duplicated the files through a set, whose order follows the
    process's string hashing: two runs emitted the same symbols in different
    orders, and with ``max_files`` would have analysed different files.
    """
    from hypergumbo_lang_mainstream.toml_config import analyze_toml_files, find_toml_files

    for name in ("delta", "alpha", "kilo", "echo", "bravo", "juliet", "golf", "hotel"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "pyproject.toml").write_text(
            f'[project]\nname = "{name}"\ndependencies = ["black"]\n'
        )
    found = [str(p.relative_to(tmp_path)) for p in find_toml_files(tmp_path)]
    emitted = list(dict.fromkeys(s.path for s in analyze_toml_files(tmp_path).symbols))
    assert emitted == found
