# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Starlark (Bazel/Buck) analysis pass.

Tests verify that the Starlark analyzer correctly extracts:
- Function definitions (def)
- Rule/target invocations (py_binary, cc_library, etc.)
- Load statements
- Variable assignments
"""
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_common import starlark as starlark_module
from hypergumbo_lang_common.starlark import (
    analyze_starlark,
    find_starlark_files,
    is_starlark_tree_sitter_available,
)


@pytest.fixture
def temp_repo(tmp_path: Path) -> Path:
    """Create a temporary repository for testing."""
    return tmp_path


class TestFindStarlarkFiles:
    """Tests for find_starlark_files function."""

    def test_finds_build_files(self, temp_repo: Path) -> None:
        """Finds BUILD and BUILD.bazel files."""
        (temp_repo / "BUILD").write_text("# build file")
        (temp_repo / "subdir").mkdir()
        (temp_repo / "subdir" / "BUILD.bazel").write_text("# build file")
        (temp_repo / "README.md").write_text("# Docs")

        files = list(find_starlark_files(temp_repo))
        filenames = {f.name for f in files}

        assert "BUILD" in filenames
        assert "BUILD.bazel" in filenames
        assert "README.md" not in filenames

    def test_finds_bzl_files(self, temp_repo: Path) -> None:
        """Finds .bzl extension files."""
        (temp_repo / "rules.bzl").write_text("def my_rule(): pass")
        (temp_repo / "macros.bzl").write_text("def macro(): pass")

        files = list(find_starlark_files(temp_repo))
        filenames = {f.name for f in files}

        assert "rules.bzl" in filenames
        assert "macros.bzl" in filenames

    def test_finds_buck_files(self, temp_repo: Path) -> None:
        """Finds BUCK files."""
        (temp_repo / "BUCK").write_text("# buck build file")

        files = list(find_starlark_files(temp_repo))
        filenames = {f.name for f in files}

        assert "BUCK" in filenames


class TestStarlarkTreeSitterAvailable:
    """Tests for tree-sitter availability check."""

    def test_availability_check_runs(self) -> None:
        """Availability check returns a boolean."""
        result = is_starlark_tree_sitter_available()
        assert isinstance(result, bool)


class TestStarlarkAnalysis:
    """Tests for Starlark analysis with tree-sitter."""

    def test_analyzes_function(self, temp_repo: Path) -> None:
        """Detects function definitions."""
        (temp_repo / "rules.bzl").write_text('''
def my_rule(name, srcs):
    """A custom rule."""
    native.genrule(name = name, srcs = srcs)

def _private_helper():
    pass
''')

        result = analyze_starlark(temp_repo)

        assert not result.skipped
        func_names = {s.name for s in result.symbols if s.kind == "function"}
        assert "my_rule" in func_names
        assert "_private_helper" in func_names

    def test_function_signature(self, temp_repo: Path) -> None:
        """Function signatures include parameters."""
        (temp_repo / "rules.bzl").write_text('''
def compile_proto(name, srcs, deps = [], visibility = None):
    pass
''')

        result = analyze_starlark(temp_repo)

        func = next(s for s in result.symbols if s.name == "compile_proto")
        assert func.signature is not None
        assert "name" in func.signature
        assert "srcs" in func.signature
        assert "deps" in func.signature

    def test_analyzes_targets(self, temp_repo: Path) -> None:
        """Detects rule invocations as targets."""
        (temp_repo / "BUILD").write_text('''
py_binary(
    name = "main",
    srcs = ["main.py"],
    deps = [":lib"],
)

py_library(
    name = "lib",
    srcs = ["lib.py"],
)
''')

        result = analyze_starlark(temp_repo)

        target_names = {s.name for s in result.symbols if s.kind == "target"}
        assert "main" in target_names
        assert "lib" in target_names

    def test_target_rule_type_in_meta(self, temp_repo: Path) -> None:
        """Target symbols include rule type in meta."""
        (temp_repo / "BUILD").write_text('''
cc_library(
    name = "mylib",
    srcs = ["mylib.cc"],
)
''')

        result = analyze_starlark(temp_repo)

        target = next(s for s in result.symbols if s.name == "mylib")
        assert target.meta is not None
        assert target.meta.get("rule_type") == "cc_library"

    def test_analyzes_load_statements(self, temp_repo: Path) -> None:
        """Detects load statements as import edges."""
        (temp_repo / "BUILD").write_text('''
load("@rules_python//python:defs.bzl", "py_binary", "py_library")
load(":my_rules.bzl", "custom_rule")

py_binary(name = "app", srcs = ["app.py"])
''')

        result = analyze_starlark(temp_repo)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        # Should have edges for each loaded symbol
        assert len(import_edges) >= 2

    def test_analyzes_variable_assignment(self, temp_repo: Path) -> None:
        """Detects top-level variable assignments."""
        (temp_repo / "defs.bzl").write_text('''
COMMON_COPTS = ["-Wall", "-Werror"]
DEFAULT_VISIBILITY = ["//visibility:public"]
''')

        result = analyze_starlark(temp_repo)

        var_names = {s.name for s in result.symbols if s.kind == "variable"}
        assert "COMMON_COPTS" in var_names
        assert "DEFAULT_VISIBILITY" in var_names

    def test_a_label_name_with_a_colon_is_a_node_id(self, temp_repo: Path) -> None:
        """``//x:a:b`` names target ``a:b``; its stand-in dst is minted by
        ``ir.format_legacy_dst``, which spelled the name slot raw, so the
        endpoint was no id (ADR-0036 Ruling 1). The ref keeps the name as
        written. Control: ``@ext//p:q`` is spelled as before."""
        from hypergumbo_core.analyze.edge_target import non_id_edge_endpoints

        (temp_repo / "BUILD").write_text('''
cc_library(
    name = "lib",
    srcs = ["lib.cc"],
    deps = ["//x:a:b", "@ext//p:q"],
)
''')
        result = analyze_starlark(temp_repo)
        deps = sorted(
            (e.dst, e.dst_ref.name if e.dst_ref else None)
            for e in result.edges if e.edge_type == "depends_on"
        )
        assert deps == [
            ("starlark://x:0-0:a.b:unresolved", "a:b"),
            ("starlark:@ext//p:0-0:q:unresolved", "q"),
        ]
        assert non_id_edge_endpoints(
            result.symbols, result.edges, grammar_only=True,
        ) == []

    def test_analyzes_target_deps_edges(self, temp_repo: Path) -> None:
        """Creates dependency edges between targets."""
        (temp_repo / "BUILD").write_text('''
py_library(
    name = "utils",
    srcs = ["utils.py"],
)

py_binary(
    name = "main",
    srcs = ["main.py"],
    deps = [":utils"],
)
''')

        result = analyze_starlark(temp_repo)

        dep_edges = [e for e in result.edges if e.edge_type == "depends_on"]
        # main depends on utils
        assert any(
            ":main" in e.src and ":utils" in e.dst
            for e in dep_edges
        )


class TestStarlarkAnalysisUnavailable:
    """Tests for handling unavailable tree-sitter."""

    def test_skipped_when_unavailable(self, temp_repo: Path) -> None:
        """Returns skipped result when tree-sitter unavailable."""
        (temp_repo / "BUILD").write_text("py_binary(name = 'main')")

        with patch.object(starlark_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="starlark analysis skipped"):
                result = starlark_module.analyze_starlark(temp_repo)

        assert result.skipped is True


class TestStarlarkAnalysisRun:
    """Tests for Starlark analysis run metadata."""

    def test_analysis_run_created(self, temp_repo: Path) -> None:
        """Analysis run is created with correct metadata."""
        (temp_repo / "BUILD").write_text('''
py_binary(name = "app", srcs = ["app.py"])
''')

        result = analyze_starlark(temp_repo)

        assert result.run is not None
        assert result.run.pass_id == "starlark"
        assert result.run.files_analyzed >= 1

    def test_run_id_is_minted_with_the_uuid_prefix(self, temp_repo: Path) -> None:
        """The run id is ``uuid:<UUID v4>`` like every other producer's
        (``ir.new_execution_id``); it was a bare UUID. Each symbol and edge
        names that run."""
        (temp_repo / "BUILD").write_text(
            'load("//:defs.bzl", "x")\npy_binary(name = "app", srcs = ["app.py"])\n'
        )
        result = analyze_starlark(temp_repo)
        run_id = result.run.execution_id
        assert re.fullmatch(r"uuid:[0-9a-f-]{36}", run_id)
        assert result.symbols and result.edges  # reach
        assert {s.origin_run_id for s in result.symbols} == {run_id}
        assert {e.origin_run_id for e in result.edges} == {run_id}

    def test_analysis_run_has_config_fingerprint(self, temp_repo: Path) -> None:
        """INV-kotiz: starlark run must have non-empty config_fingerprint."""
        (temp_repo / "BUILD").write_text('py_binary(name="app", srcs=["a.py"])')
        result = analyze_starlark(temp_repo)
        assert result.run.config_fingerprint != ""
        assert result.run.config_fingerprint.startswith("sha256:")


class TestStarlarkLoadAliases:
    """Tests for Starlark load alias tracking (ADR-0007)."""

    def test_extracts_load_alias(self, temp_repo: Path) -> None:
        """Extracts aliased imports from load statements."""
        (temp_repo / "defs.bzl").write_text('''
load("@rules_python//python:defs.bzl", my_binary = "py_binary")

def use_it(name):
    my_binary(name = name, srcs = [])
''')

        result = analyze_starlark(temp_repo)

        # Import edge should be created for the aliased symbol
        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert len(import_edges) >= 1

    def test_load_alias_helps_disambiguation(self, temp_repo: Path) -> None:
        """Load aliases provide path hints for cross-file resolution."""
        # Create a file that defines a function
        (temp_repo / "my_rules.bzl").write_text('''
def custom_rule(name):
    """A custom rule."""
    pass
''')

        # Create a file that loads and uses the rule via alias
        (temp_repo / "BUILD.bazel").write_text('''
load(":my_rules.bzl", cr = "custom_rule")

def wrapper():
    cr(name = "foo")
''')

        result = analyze_starlark(temp_repo)

        # Should have both the original and the wrapper function
        func_names = {s.name for s in result.symbols if s.kind == "function"}
        assert "custom_rule" in func_names
        assert "wrapper" in func_names

        # The call from wrapper should resolve to custom_rule
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        wrapper_calls = [e for e in call_edges if "wrapper" in e.src]
        # Should find the call (via alias resolution)
        assert len(wrapper_calls) >= 1


class TestStarlarkCallResolution:
    """Tests for Starlark call resolution."""

    def test_function_call_edge(self, temp_repo: Path) -> None:
        """Creates call edges when functions call other functions."""
        (temp_repo / "defs.bzl").write_text('''
def helper(name):
    return name + "_helper"

def create_target(name):
    actual = helper(name)
    native.py_library(name = actual, srcs = [])
''')

        result = analyze_starlark(temp_repo)

        # Should have call edges from create_target to helper
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1
        create_calls = [e for e in call_edges if "create_target" in e.src]
        assert len(create_calls) >= 1
        assert any("helper" in e.dst for e in create_calls)

    def test_external_function_call(self, temp_repo: Path) -> None:
        """Creates call edges for external function calls with lower confidence."""
        (temp_repo / "defs.bzl").write_text('''
def my_rule(name):
    native.genrule(name = name, cmd = "echo hello")
''')

        result = analyze_starlark(temp_repo)

        # Should have call edge to external native
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        external_calls = [e for e in call_edges if "external" in e.dst]
        assert len(external_calls) >= 1
        # External calls are unresolved and derive the ast_call unresolved base.
        for e in external_calls:
            assert e.is_resolved is False
            assert e.confidence == 0.40

    def test_resolved_call_confidence(self, temp_repo: Path) -> None:
        """Resolved calls have higher confidence than external calls."""
        (temp_repo / "defs.bzl").write_text('''
def internal_helper():
    pass

def caller():
    internal_helper()
''')

        result = analyze_starlark(temp_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        # Find the resolved edge from caller to internal_helper
        resolved_call = next((e for e in call_edges if "internal_helper" in e.dst and "external" not in e.dst), None)
        assert resolved_call is not None
        # A resolved call's confidence is the ast_call pathway graded by the
        # lookup's resolution score (Edge.create's resolution_score), in the
        # band of its mark: bound by name at a full match, the name mark's base
        assert resolved_call.confidence == 0.70


class TestDependencyLabelsResolve:
    """A deps label resolves to the target it names, or to a canonical
    external ref when no target here declares it. Written into the dst raw
    (``starlark:<BUILD path>:<label>``) it is no id: nothing resolves it, and
    boundary synthesis collapses every such dependency onto one nameless
    ``starlark:<unknown>:0-0::external_symbol`` (history: WI-pusan,
    INV-kurup)."""

    def _edges(self, temp_repo: Path) -> dict[str, tuple[str, bool]]:
        (temp_repo / "lib").mkdir()
        (temp_repo / "lib" / "BUILD").write_text(
            'cc_library(name = "core", srcs = ["core.cc"])\n'
            'cc_library(name = "lib", srcs = ["lib.cc"])\n'
        )
        (temp_repo / "BUILD").write_text(
            'cc_library(name = "util", srcs = ["u.cc"])\n'
            "cc_binary(\n"
            '    name = "app",\n'
            '    deps = [":util", "util", "//lib:core", "//lib", "//:util",\n'
            '            "@abseil-cpp//absl/strings", "@zlib", "//missing:thing", "//lib:"],\n'
            ")\n"
        )
        result = analyze_starlark(temp_repo)
        app = next(s for s in result.symbols if s.name == "app")
        return {
            str((e.meta or {}).get("build_label")): (e.dst, e.is_resolved)
            for e in result.edges if e.edge_type == "depends_on" and e.src == app.id
        }

    def test_in_repo_labels_reach_their_targets(self, temp_repo: Path) -> None:
        deps = self._edges(temp_repo)
        for label, (name, path) in {
            ":util": ("util", "BUILD"), "util": ("util", "BUILD"), "//:util": ("util", "BUILD"),
            "//lib:core": ("core", "lib/BUILD"), "//lib": ("lib", "lib/BUILD"),
        }.items():
            dst, resolved = deps[label]
            assert resolved and dst.startswith(f"starlark:{path}:") and dst.endswith(f":{name}:target"), label

    def test_other_labels_are_canonical_external_refs(self, temp_repo: Path) -> None:
        from hypergumbo_core.ir import symbol_name_slot, symbol_path_slot

        deps = self._edges(temp_repo)
        for label, (module, name) in {
            "@abseil-cpp//absl/strings": ("@abseil-cpp//absl/strings", "strings"),
            "@zlib": ("@zlib//", "zlib"),
            "//missing:thing": ("//missing", "thing"),
        }.items():
            dst, resolved = deps[label]
            assert not resolved, label
            assert (symbol_path_slot(dst), symbol_name_slot(dst)) == (module, name), label
        # `//lib:` names no target, so it makes no edge.
        assert "//lib:" not in deps


class TestLoadEdgeEndpoints:
    """A ``load`` edge joins the loading file's node to what it loads.

    Both ends were hand-built strings (``starlark:<path>:file:`` and
    ``starlark:<label>:<name>``) that named no node, so finalize folded every
    loading file into one ``<unknown>`` placeholder and every loaded name into
    a placeholder named after its ``.bzl`` file.
    """

    def _imports(self, repo: Path) -> list[tuple[str, str, bool]]:
        from hypergumbo_core.analyze.edge_target import non_id_edge_endpoints

        result = analyze_starlark(repo)
        assert non_id_edge_endpoints(result.symbols, result.edges) == []
        return [
            (e.src, e.dst, e.is_resolved)
            for e in result.edges if e.edge_type == "imports"
        ]

    def test_load_of_a_file_of_the_run_reaches_its_symbol_or_the_file(
        self, temp_repo: Path,
    ) -> None:
        from hypergumbo_core.analyze.base import make_file_id

        (temp_repo / "tools").mkdir()
        (temp_repo / "app").mkdir()
        (temp_repo / "tools" / "defs.bzl").write_text(
            "def helper_macro(name):\n"
            "    def nested(x):\n"
            "        pass\n"
            "    nested(name)\n"
            "\n"
            "LIMIT = 3\n"
            "my_rule = rule(implementation = helper_macro)\n"
        )
        (temp_repo / "app" / "local.bzl").write_text("def local_macro(name):\n    pass\n")
        (temp_repo / "app" / "BUILD.bazel").write_text(
            'load("//tools:defs.bzl", "helper_macro", "LIMIT", "my_rule", "nested")\n'
            'load(":local.bzl", lm = "local_macro")\n'
            'load("//tools/defs.bzl", "helper_macro")\n'
        )

        result = analyze_starlark(temp_repo)
        ids = {(s.path, s.name): s.id for s in result.symbols}
        here = make_file_id("starlark", "app/BUILD.bazel")
        defs_file = make_file_id("starlark", "tools/defs.bzl")
        macro = ids[("tools/defs.bzl", "helper_macro")]
        assert self._imports(temp_repo) == [
            (here, macro, True),
            (here, ids[("tools/defs.bzl", "LIMIT")], True),
            # ``my_rule = rule(...)`` has no symbol: the edge reaches its file.
            (here, defs_file, True),
            # A ``def`` nested in a macro is not loadable: the file again.
            (here, defs_file, True),
            (here, ids[("app/local.bzl", "local_macro")], True),
            # ``//tools/defs.bzl``, the label spelled without a colon.
            (here, macro, True),
        ]

    def test_load_of_a_file_outside_the_run_is_a_stand_in(self, temp_repo: Path) -> None:
        from hypergumbo_core.analyze.base import make_file_id
        from hypergumbo_core.ir import ExternalRef

        (temp_repo / "BUILD").write_text(
            'load("@rules_cc//cc:defs.bzl", "cc_binary")\n'
            'load("//gone:defs.bzl", "x")\n'
        )
        result = analyze_starlark(temp_repo)
        imports = [e for e in result.edges if e.edge_type == "imports"]
        assert [(e.src, e.dst, e.dst_ref) for e in imports] == [
            (
                make_file_id("starlark", "BUILD"),
                "starlark:@rules_cc//cc:defs.bzl:0-0:cc_binary:unresolved",
                ExternalRef(
                    lang="starlark", module_path="@rules_cc//cc:defs.bzl",
                    name="cc_binary",
                ),
            ),
            (
                make_file_id("starlark", "BUILD"),
                "starlark://gone:defs.bzl:0-0:x:unresolved",
                ExternalRef(lang="starlark", module_path="//gone:defs.bzl", name="x"),
            ),
        ]
        assert [e[2] for e in self._imports(temp_repo)] == [False, False]


class TestCallEdgeEndpoints:
    """A call no file of the run defines ends at the fleet's stand-in.

    It ended at ``starlark:external:<name>:function``, four slots and so no
    id: finalize rendered it with the path slot ``<unknown>``.
    """

    def test_unresolved_call_is_a_stand_in(self, temp_repo: Path) -> None:
        from hypergumbo_core.analyze.edge_target import non_id_edge_endpoints

        (temp_repo / "defs.bzl").write_text(
            "def helper(name):\n"
            "    pass\n"
            "\n"
            "def macro(name):\n"
            "    helper(name)\n"
            "    native.cc_library(name = name)\n"
            "    print(name)\n"
        )
        result = analyze_starlark(temp_repo)
        by_id = {s.id: s for s in result.symbols}
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert {by_id[e.src].name for e in calls} == {"macro"}
        assert [(by_id[e.dst].name if e.dst in by_id else e.dst, e.is_resolved) for e in calls] == [
            ("helper", True),
            ("starlark:external:0-0:cc_library:unresolved", False),
            ("starlark:external:0-0:print:unresolved", False),
        ]
        assert non_id_edge_endpoints(result.symbols, result.edges) == []


def test_a_function_takes_the_shape_of_its_body(tmp_path: Path) -> None:
    """WI-gifak: a def's shape covers its body (one signature, two bodies, two
    shapes); targets and variables carry none."""
    (tmp_path / "defs.bzl").write_text(
        "VERSION = 1\n"
        "def up(x):\n    if x > 1:\n        return 1\n    return 2\n\n"
        "def down(x):\n    for i in x:\n        pass\n    return x\n\n"
        'cc_library(name = "lib")\n'
    )
    by_name = {s.name: s for s in analyze_starlark(tmp_path).symbols}
    assert by_name["up"].shape_id and by_name["down"].shape_id
    assert by_name["up"].shape_id != by_name["down"].shape_id
    assert by_name["VERSION"].shape_id is None
    assert by_name["lib"].shape_id is None
