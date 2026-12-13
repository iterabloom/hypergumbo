# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for GDScript (Godot) analysis pass.

Tests verify that the GDScript analyzer correctly extracts:
- Class/script definitions (extends)
- Function definitions
- Variable declarations
- Signal declarations
- Function calls
- Preload/load imports
"""
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_extended1 import gdscript as gdscript_module
from hypergumbo_lang_extended1.gdscript import (
    analyze_gdscript,
    find_gdscript_files,
    is_gdscript_tree_sitter_available,
)


@pytest.fixture
def temp_repo(tmp_path: Path) -> Path:
    """Create a temporary repository for testing."""
    return tmp_path


class TestFindGDScriptFiles:
    """Tests for find_gdscript_files function."""

    def test_finds_gd_files(self, temp_repo: Path) -> None:
        """Finds .gd files in repo."""
        (temp_repo / "player.gd").write_text("extends Node2D")
        (temp_repo / "enemy.gd").write_text("extends CharacterBody2D")
        (temp_repo / "README.md").write_text("# Docs")

        files = list(find_gdscript_files(temp_repo))
        filenames = {f.name for f in files}

        assert "player.gd" in filenames
        assert "enemy.gd" in filenames
        assert "README.md" not in filenames

    def test_finds_nested_gd_files(self, temp_repo: Path) -> None:
        """Finds GDScript files in subdirectories."""
        scripts = temp_repo / "scripts"
        scripts.mkdir()
        (scripts / "player.gd").write_text("extends Node2D")

        files = list(find_gdscript_files(temp_repo))

        assert len(files) == 1
        assert files[0].name == "player.gd"


class TestGDScriptTreeSitterAvailable:
    """Tests for tree-sitter availability check."""

    def test_availability_check_runs(self) -> None:
        """Availability check returns a boolean."""
        result = is_gdscript_tree_sitter_available()
        assert isinstance(result, bool)


class TestGDScriptAnalysis:
    """Tests for GDScript analysis with tree-sitter."""

    def test_analyzes_function(self, temp_repo: Path) -> None:
        """Detects function declarations."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

func _ready():
    pass

func move(direction: Vector2) -> void:
    pass
''')

        result = analyze_gdscript(temp_repo)

        assert not result.skipped
        func_names = {s.name for s in result.symbols if s.kind == "function"}
        assert "_ready" in func_names
        assert "move" in func_names

    def test_function_signature(self, temp_repo: Path) -> None:
        """Function signatures include parameters and return type."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

func take_damage(amount: int, source: Node) -> int:
    return health
''')

        result = analyze_gdscript(temp_repo)

        func = next(s for s in result.symbols if s.name == "take_damage")
        assert func.signature is not None
        assert "amount" in func.signature
        assert "int" in func.signature

    def test_function_signature_untyped_params(self, temp_repo: Path) -> None:
        """Function signatures work with untyped parameters."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

func process(x, y, z):
    pass
''')

        result = analyze_gdscript(temp_repo)

        func = next(s for s in result.symbols if s.name == "process")
        assert func.signature is not None
        assert "x" in func.signature
        assert "y" in func.signature
        assert "z" in func.signature

    def test_analyzes_variable(self, temp_repo: Path) -> None:
        """Detects variable declarations."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

var speed: float = 100.0
var health: int = 100
var target: Node2D
''')

        result = analyze_gdscript(temp_repo)

        var_names = {s.name for s in result.symbols if s.kind == "variable"}
        assert "speed" in var_names
        assert "health" in var_names
        assert "target" in var_names

    def test_analyzes_signal(self, temp_repo: Path) -> None:
        """Detects signal declarations."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

signal health_changed(new_health)
signal died
''')

        result = analyze_gdscript(temp_repo)

        signal_names = {s.name for s in result.symbols if s.kind == "signal"}
        assert "health_changed" in signal_names
        assert "died" in signal_names

    def test_analyzes_class_name(self, temp_repo: Path) -> None:
        """Detects class_name declaration."""
        (temp_repo / "player.gd").write_text('''
extends Node2D
class_name Player

func _ready():
    pass
''')

        result = analyze_gdscript(temp_repo)

        assert any(s.kind == "class" and s.name == "Player" for s in result.symbols)

    def test_analyzes_function_calls(self, temp_repo: Path) -> None:
        """Detects function calls and creates edges."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

func _ready():
    setup()
    initialize_health()

func setup():
    pass

func initialize_health():
    pass
''')

        result = analyze_gdscript(temp_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 2
        # Src should be the caller function ID, not file ID
        ready_call = next(e for e in call_edges if "setup" in e.dst)
        assert "_ready" in ready_call.src
        # Resolved calls should have higher confidence
        assert ready_call.confidence == 0.70

    def test_cross_file_call_resolution(self, temp_repo: Path) -> None:
        """Resolves calls across files."""
        # Define helper function in one file
        (temp_repo / "utils.gd").write_text('''
extends Node

func helper():
    pass
''')
        # Call it from another file
        (temp_repo / "main.gd").write_text('''
extends Node2D

func _ready():
    helper()
''')

        result = analyze_gdscript(temp_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        helper_call = next(e for e in call_edges if "helper" in e.dst)
        # Should resolve to actual symbol, not external
        assert "external" not in helper_call.dst
        assert helper_call.confidence == 0.70

    def test_external_call_confidence(self, temp_repo: Path) -> None:
        """External calls have lower confidence."""
        (temp_repo / "test.gd").write_text('''
extends Node2D

func _ready():
    unknown_external_function()
''')

        result = analyze_gdscript(temp_repo)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        external_call = next(e for e in call_edges if "external" in e.dst)
        assert external_call.confidence == 0.50

    def test_analyzes_preload(self, temp_repo: Path) -> None:
        """Detects preload() and creates import edges."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

const Enemy = preload("res://scenes/enemy.gd")
var bullet_scene = preload("res://scenes/bullet.tscn")
''')

        result = analyze_gdscript(temp_repo)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert len(import_edges) >= 2

    def test_analyzes_inner_class(self, temp_repo: Path) -> None:
        """Detects inner class definitions."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

class Stats:
    var health: int = 100
    var speed: float = 50.0
''')

        result = analyze_gdscript(temp_repo)

        assert any(s.kind == "class" and s.name == "Stats" for s in result.symbols)


class TestGDScriptAnalysisUnavailable:
    """Tests for handling unavailable tree-sitter."""

    def test_skipped_when_unavailable(self, temp_repo: Path) -> None:
        """Returns skipped result when tree-sitter unavailable."""
        (temp_repo / "player.gd").write_text("extends Node2D")

        with patch.object(gdscript_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="gdscript analysis skipped"):
                result = gdscript_module.analyze_gdscript(temp_repo)

        assert result.skipped is True


class TestGDScriptAnalysisRun:
    """Tests for GDScript analysis run metadata."""

    def test_analysis_run_created(self, temp_repo: Path) -> None:
        """Analysis run is created with correct metadata."""
        (temp_repo / "player.gd").write_text('''
extends Node2D

func _ready():
    pass
''')

        result = analyze_gdscript(temp_repo)

        assert result.run is not None
        assert result.run.pass_id == "gdscript"
        assert result.run.files_analyzed >= 1


class TestGdscriptCyclomaticComplexity:
    """INV-loguk slice C: callable gdscript symbols carry non-null CC + LOC.
    Real-grammar verification (if/elif/for/while/pattern_section/ternary/pattern_guard + and/or/&&/||)."""

    def test_branchy_callables_have_expected_cc(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.gdscript import analyze_gdscript
        (tmp_path / 's.gd').write_text('extends Node\n\nfunc compute(a, b):\n\tif a > 0 and b > 0:\n\t\tfor i in range(a):\n\t\t\twhile i < b:\n\t\t\t\ti += 1\n\telif a < 0 or b < 0:\n\t\tprint("neg")\n\telse:\n\t\tif b == 0:\n\t\t\treturn 0\n\tmatch a:\n\t\t1:\n\t\t\treturn 1\n\t\t2:\n\t\t\treturn 2\n\t\t_:\n\t\t\treturn -1\n\treturn a + b\n')
        result = analyze_gdscript(tmp_path)
        assert not result.skipped
        by = {s.name: s for s in result.symbols if s.kind in ('function',)}
        assert by['compute'].cyclomatic_complexity == 11, by['compute'].cyclomatic_complexity
        assert by['compute'].line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.gdscript import analyze_gdscript
        (tmp_path / 's.gd').write_text('extends Node\n\nfunc compute(a, b):\n\tif a > 0 and b > 0:\n\t\tfor i in range(a):\n\t\t\twhile i < b:\n\t\t\t\ti += 1\n\telif a < 0 or b < 0:\n\t\tprint("neg")\n\telse:\n\t\tif b == 0:\n\t\t\treturn 0\n\tmatch a:\n\t\t1:\n\t\t\treturn 1\n\t\t2:\n\t\t\treturn 2\n\t\t_:\n\t\t\treturn -1\n\treturn a + b\n')
        result = analyze_gdscript(tmp_path)
        callables = [s for s in result.symbols if s.kind in ('function',)]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ('function',):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestPreloadEdgeEndpoints:
    """A ``preload`` / ``load`` edge ends at a file node or a stand-in.

    The dst was ``gdscript:<res:// path>:file``, a string no node carries, so
    finalize made an ``<unknown>`` placeholder of it while the script it named
    stood beside it with no such edge.
    """

    def _imports(self, repo: Path) -> list[tuple[str, str, bool]]:
        from hypergumbo_core.analyze.edge_target import non_id_edge_endpoints

        result = analyze_gdscript(repo)
        assert non_id_edge_endpoints(result.symbols, result.edges) == []
        return [
            (e.src, e.dst, e.is_resolved)
            for e in result.edges if e.edge_type == "imports"
        ]

    def test_res_path_is_read_from_the_godot_project_root(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_file_id

        scripts = tmp_path / "game" / "scripts"
        scripts.mkdir(parents=True)
        (tmp_path / "game" / "project.godot").write_text("config_version=5\n")
        (scripts / "a.gd").write_text(
            "extends Node\n"
            'const B = preload("res://scripts/b.gd")\n'
            'const C = preload("b.gd")\n'
            'const S = preload("res://scenes/main.tscn")\n'
            'const U = preload("user://save.gd")\n'
            'const M = preload("res://scripts/missing.gd")\n'
        )
        (scripts / "b.gd").write_text("extends Node\n")
        (tmp_path / "game" / "scenes").mkdir()
        (tmp_path / "game" / "scenes" / "main.tscn").write_text("[gd_scene]\n")

        here = make_file_id("gdscript", "game/scripts/a.gd")
        b = make_file_id("gdscript", "game/scripts/b.gd")
        assert self._imports(tmp_path) == [
            (here, b, True),   # res:// under the directory holding project.godot
            (here, b, True),   # no scheme: next to the script
            # A scene is on disk but no analyzer gives it a node.
            (here, "gdscript:res://scenes/main.tscn:0-0:module:module", False),
            (here, "gdscript:user://save.gd:0-0:module:module", False),
            (here, "gdscript:res://scripts/missing.gd:0-0:module:module", False),
        ]

    def test_res_path_without_a_project_file_is_read_from_the_root(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_file_id

        (tmp_path / "scripts").mkdir()
        (tmp_path / "scripts" / "a.gd").write_text(
            'extends Node\nconst B = preload("res://scripts/b.gd")\n'
        )
        (tmp_path / "scripts" / "b.gd").write_text("extends Node\n")
        assert self._imports(tmp_path) == [(
            make_file_id("gdscript", "scripts/a.gd"),
            make_file_id("gdscript", "scripts/b.gd"),
            True,
        )]


class TestGDScriptResolvedBy:
    """``meta["resolved_by"]`` takes the resolver's own value (audit 0030)."""

    def test_function_found_by_name_is_name(self, temp_repo: Path) -> None:
        (temp_repo / "player.gd").write_text('''extends Node

func _ready():
    setup()

func setup():
    pass
''')
        result = analyze_gdscript(temp_repo)
        calls = [e for e in result.edges if e.edge_type == "calls" and e.is_resolved]
        assert len(calls) == 1
        assert "setup" in calls[0].dst
        assert calls[0].resolved_by == "name"


class TestGDScriptShapeId:
    """A ``func`` and an inner ``class`` carry the shape of their whole
    declaration; a ``class_name`` statement carries none (WI-gifak)."""

    def test_functions_and_inner_classes_carry_a_body_shape(self, tmp_path: Path) -> None:
        (tmp_path / "s.gd").write_text(
            "extends Node\nclass_name Player\n\n"
            "func one(a):\n\tif a > 1:\n\t\treturn 1\n\treturn 2\n\n"
            "func two(b):\n\tif b > 3:\n\t\treturn 3\n\treturn 4\n\n"
            "func three(c):\n\twhile c > 0:\n\t\tc -= 1\n\treturn c\n\n"
            "class A:\n\tvar v = 1\n\tfunc go():\n\t\treturn 1\n\n"
            "class B:\n\tvar w = 2\n\tfunc go():\n\t\treturn 2\n\n"
            "class C:\n\tfunc go():\n\t\treturn 1\n"
        )
        from hypergumbo_lang_extended1.gdscript import analyze_gdscript

        result = analyze_gdscript(tmp_path)
        funcs = {s.name: s for s in result.symbols if s.kind == "function"}
        classes = {s.name: s for s in result.symbols if s.kind == "class"}
        # Reach.
        assert {"one", "two", "three"} <= set(funcs)
        assert {"Player", "A", "B", "C"} <= set(classes)
        assert funcs["one"].shape_id and funcs["one"].shape_id == funcs["two"].shape_id
        assert funcs["three"].shape_id and funcs["three"].shape_id != funcs["one"].shape_id
        # Two inner classes of one skeleton share a shape; a class with
        # another body does not.
        assert classes["A"].shape_id and classes["A"].shape_id == classes["B"].shape_id
        assert classes["C"].shape_id and classes["C"].shape_id != classes["A"].shape_id
        # ``class_name`` holds a name alone: no shape.
        assert classes["Player"].shape_id is None
        # Variables are not given one.
        assert all(s.shape_id is None for s in result.symbols if s.kind == "variable")
