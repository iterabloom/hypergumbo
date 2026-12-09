# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for PHP analyzer."""
import json
import pytest
import sys
from pathlib import Path
from unittest.mock import patch
from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.identity_schemes import SHAPE_ID_PREFIX



class TestFindPhpFiles:
    """Tests for PHP file discovery."""

    def test_finds_php_files(self, tmp_path: Path) -> None:
        """Finds .php files."""
        from hypergumbo_lang_mainstream.php import find_php_files

        (tmp_path / "index.php").write_text("<?php echo 'hello'; ?>")
        (tmp_path / "other.txt").write_text("not php")

        files = list(find_php_files(tmp_path))

        assert len(files) == 1
        assert files[0].suffix == ".php"

    def test_excludes_vendor(self, tmp_path: Path) -> None:
        """Excludes vendor directory."""
        from hypergumbo_lang_mainstream.php import find_php_files

        (tmp_path / "app.php").write_text("<?php class App {} ?>")
        vendor = tmp_path / "vendor"
        vendor.mkdir()
        (vendor / "pkg.php").write_text("<?php class Vendor {} ?>")
        # An installed tree, recognised by content (ADR-0004 §"Installed dependency source").
        (tmp_path / "composer.json").write_text("{}")
        (vendor / "autoload.php").write_text("<?php")

        files = list(find_php_files(tmp_path))

        assert len(files) == 1
        assert files[0].name == "app.php"

    def test_skips_hack_files(self, tmp_path: Path) -> None:
        """A <?hh .php file is Hack's, so PHP neither analyzes nor counts it (WI-riziv)."""
        from hypergumbo_core.profile import _detect_languages
        from hypergumbo_lang_mainstream.php import analyze_php, find_php_files

        (tmp_path / "app.php").write_text("<?php\nfunction app() {}\n")
        (tmp_path / "hack.php").write_text("<?hh\nfunction hh(): int { return 1; }\n")

        assert [f.name for f in find_php_files(tmp_path)] == ["app.php"]
        result = analyze_php(tmp_path)
        assert {Path(s.path).name for s in result.symbols} == {"app.php"}
        assert _detect_languages(tmp_path)["php"].files == 1


class TestPhpTreeSitterAvailability:
    """Tests for tree-sitter-php availability checking."""

    def test_is_php_tree_sitter_available(self) -> None:
        """Availability check returns a boolean."""
        from hypergumbo_lang_mainstream.php import is_php_tree_sitter_available

        result = is_php_tree_sitter_available()
        assert isinstance(result, bool)


class TestAnalyzePhpFallback:
    """Tests for fallback behavior when tree-sitter-php unavailable."""

    def test_returns_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Returns skipped result when tree-sitter-php unavailable."""
        from hypergumbo_lang_mainstream import php as php_module

        (tmp_path / "test.php").write_text("<?php function foo() {} ?>")

        with patch.object(php_module._analyzer, "_check_grammar_available", return_value=False):
            result = php_module.analyze_php(tmp_path)

        assert result.skipped is True
        assert "tree-sitter-php" in result.skip_reason


class TestPhpFunctionExtraction:
    """Tests for extracting PHP functions."""

    def test_extracts_function(self, tmp_path: Path) -> None:
        """Extracts PHP function declarations."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "functions.php"
        php_file.write_text("""<?php
function hello($name) {
    return "Hello, " . $name;
}

function goodbye() {
    echo "Goodbye!";
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        assert result.run.files_analyzed == 1
        names = [s.name for s in result.symbols]
        assert "hello" in names
        assert "goodbye" in names

    def test_extracts_class(self, tmp_path: Path) -> None:
        """Extracts PHP class declarations."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "MyClass.php"
        php_file.write_text("""<?php
class MyClass {
    public function myMethod() {
        return 42;
    }
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        names = [s.name for s in result.symbols]
        assert "MyClass" in names
        # Method should be MyClass.myMethod
        assert any("myMethod" in name for name in names)

    def test_handles_empty_file(self, tmp_path: Path) -> None:
        """Handles PHP file with no functions/classes."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "empty.php"
        php_file.write_text("<?php echo 'Hello'; ?>")

        result = analyze_php(tmp_path)

        assert result.run is not None
        assert result.run.files_analyzed == 1
        # No symbols extracted, but no error
        assert result.skipped is False


class TestPhpMixedContent:
    """Tests for PHP files with mixed HTML/PHP content."""

    def test_handles_html_with_php(self, tmp_path: Path) -> None:
        """Handles files with mixed HTML and PHP."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "template.php"
        php_file.write_text("""<!DOCTYPE html>
<html>
<head>
    <title><?php echo $title; ?></title>
</head>
<body>
<?php
function renderContent($data) {
    foreach ($data as $item) {
        echo "<p>" . $item . "</p>";
    }
}
renderContent($items);
?>
</body>
</html>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        names = [s.name for s in result.symbols]
        assert "renderContent" in names


class TestPhpAnalysisRun:
    """Tests for PHP analysis run tracking."""

    def test_tracks_files_analyzed(self, tmp_path: Path) -> None:
        """Tracks number of files analyzed."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "a.php").write_text("<?php function a() {} ?>")
        (tmp_path / "b.php").write_text("<?php function b() {} ?>")
        (tmp_path / "c.php").write_text("<?php function c() {} ?>")

        result = analyze_php(tmp_path)

        assert result.run is not None
        assert result.run.files_analyzed == 3
        assert result.run.pass_id == "php"

    def test_empty_repo(self, tmp_path: Path) -> None:
        """Handles repo with no PHP files."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "app.js").write_text("const x = 1;")

        result = analyze_php(tmp_path)

        assert result.run is not None
        assert result.run.files_analyzed == 0
        assert len(result.symbols) == 0


class TestPhpEdgeCases:
    """Tests for PHP edge cases and error handling."""

    def test_find_name_in_children_no_name(self) -> None:
        """Returns None when node has no 'name' child."""
        from hypergumbo_lang_mainstream.php import _find_name_in_children
        from unittest.mock import MagicMock

        # Create mock node with no "name" child
        mock_child = MagicMock()
        mock_child.type = "identifier"

        mock_node = MagicMock()
        mock_node.children = [mock_child]

        result = _find_name_in_children(mock_node, b"source")
        assert result is None

    def test_get_php_parser_import_error(self) -> None:
        """Returns None when tree-sitter-php is not available."""
        from hypergumbo_lang_mainstream.php import _get_php_parser

        # Mark tree-sitter modules as unavailable in sys.modules
        with patch.dict(sys.modules, {
            "tree_sitter": None,
            "tree_sitter_php": None,
        }):
            result = _get_php_parser()
            assert result is None

    def test_analyze_php_file_parser_unavailable(self, tmp_path: Path) -> None:
        """Returns failure when parser is unavailable."""
        from hypergumbo_lang_mainstream.php import _analyze_php_file
        from hypergumbo_core.ir import AnalysisRun

        php_file = tmp_path / "test.php"
        php_file.write_text("<?php function test() {} ?>")

        run = AnalysisRun.create(pass_id="test", version="test")

        with patch("hypergumbo_lang_mainstream.php._get_php_parser", return_value=None):
            symbols, edges, success = _analyze_php_file(php_file, run)

        assert success is False
        assert len(symbols) == 0

    def test_analyze_php_file_read_error(self, tmp_path: Path) -> None:
        """Returns failure when file cannot be read."""
        from hypergumbo_lang_mainstream.php import _analyze_php_file
        from hypergumbo_core.ir import AnalysisRun

        php_file = tmp_path / "missing.php"
        # Don't create the file

        run = AnalysisRun.create(pass_id="test", version="test")
        symbols, edges, success = _analyze_php_file(php_file, run)

        assert success is False
        assert len(symbols) == 0

    def test_php_file_skipped_increments_counter(self, tmp_path: Path) -> None:
        """PHP files that fail to read increment skipped counter."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "test.php"
        php_file.write_text("<?php function test() {} ?>")

        # Mock file read to fail with IOError
        original_read_bytes = Path.read_bytes

        def mock_read_bytes(self: Path) -> bytes:
            if self.name == "test.php":
                raise IOError("Mock read error")
            return original_read_bytes(self)

        with patch.object(Path, "read_bytes", mock_read_bytes):
            result = analyze_php(tmp_path)

        assert result.run is not None
        assert result.run.files_skipped == 1

    def test_extracts_call_edges(self, tmp_path: Path) -> None:
        """Extracts call edges between PHP functions."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "functions.php"
        php_file.write_text("""<?php
function helper() {
    return 42;
}

function main() {
    $x = helper();
    return $x;
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        names = [s.name for s in result.symbols]
        assert "helper" in names
        assert "main" in names

        # Should have a call edge from main to helper
        assert len(result.edges) >= 1
        edge = result.edges[0]
        assert edge.edge_type == "calls"


class TestPhpMethodCalls:
    """Tests for PHP method call detection."""

    def test_this_method_call(self, tmp_path: Path) -> None:
        """Detects $this->method() calls within a class."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "MyClass.php"
        php_file.write_text("""<?php
class MyClass {
    public function helper() {
        return 42;
    }

    public function main() {
        return $this->helper();
    }
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        # Should have symbols for class and methods
        names = [s.name for s in result.symbols]
        assert "MyClass" in names
        assert "MyClass.helper" in names
        assert "MyClass.main" in names

        # Should have a call edge from main to helper
        assert len(result.edges) >= 1
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1
        # Verify evidence type
        assert any(
            e.evidence_type == "ast_call" and e.resolved_by == "own_type"
            for e in call_edges
        )

    def test_static_method_call(self, tmp_path: Path) -> None:
        """Detects ClassName::method() static calls."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "StaticClass.php"
        php_file.write_text("""<?php
class StaticClass {
    public static function helper() {
        return 42;
    }

    public static function main() {
        return StaticClass::helper();
    }
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        # ``StaticClass::helper()`` names its owner: the analyzer reports the
        # owner as written and the inherited-calls linker binds it through the
        # file's table (ADR-0064; end to end in test_php_call_facts.py). It
        # used to bind it here by the class's bare name in a run-wide table.
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert [(e.is_resolved, e.meta["qualifier"], e.meta["callee_name"]) for e in call_edges] == [
            (False, "StaticClass", "helper"),
        ]

    def test_self_static_call(self, tmp_path: Path) -> None:
        """Detects self:: and static:: calls."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "SelfCall.php"
        php_file.write_text("""<?php
class SelfCall {
    public static function helper() {
        return 42;
    }

    public static function useSelf() {
        return self::helper();
    }

    public static function useStatic() {
        return static::helper();
    }
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        # Should have call edges for self:: and static::
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 2
        assert all(
            e.evidence_type == "ast_call" and e.resolved_by == "own_type"
            for e in call_edges
        )

    def test_object_instantiation(self, tmp_path: Path) -> None:
        """Detects new ClassName() instantiation."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "Factory.php"
        php_file.write_text("""<?php
class Product {
    public function __construct() {}
}

class Factory {
    public function create() {
        return new Product();
    }
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        # Should have instantiation edge
        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert len(inst_edges) >= 1
        assert inst_edges[0].evidence_type == "ast_new"

    def test_inferred_method_call(self, tmp_path: Path) -> None:
        """Detects $obj->method() with inferred type."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "Caller.php"
        php_file.write_text("""<?php
class Service {
    public function doWork() {
        return 42;
    }
}

class Caller {
    public function run($service) {
        return $service->doWork();
    }
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        # ``$service`` has no declared type: the call is reported with no type
        # and bound by nobody. It used to be bound to the repository's one
        # ``doWork`` by its name alone (ADR-0064: unresolved beats a guess).
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert [(e.is_resolved, e.meta["callee_name"], e.meta.get("call_construct"),
                 e.meta.get("receiver_type_hint")) for e in call_edges] == [
            (False, "doWork", "method", None),
        ]


class TestPhpInferredMethodNoFanout:
    """Bare name fallback should emit at most one edge, not N per candidate."""

    def test_inferred_method_no_fanout(self, tmp_path: Path) -> None:
        """Multiple classes with same method name: emit at most 1 inferred edge.

        When multiple classes define the same method name and a call site can't
        be resolved via type info, the fallback should emit a single best-guess
        edge rather than fanning out to all candidates.
        """
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "app.php").write_text("""<?php
class CatsService {
    public function create($dto) {
        return $dto;
    }
}

class UsersService {
    public function create($dto) {
        return $dto;
    }
}

class OrdersService {
    public function create($dto) {
        return $dto;
    }
}

class Handler {
    public function run($unknown) {
        return $unknown->create(["name" => "test"]);
    }
}
?>""")

        result = analyze_php(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        create_calls = [e for e in call_edges if "create" in e.dst]
        # Should emit at most 1 edge, NOT 3 (one per candidate)
        assert len(create_calls) <= 1


class TestPhpCrossFileResolution:
    """Tests for cross-file call resolution."""

    def test_cross_file_function_call(self, tmp_path: Path) -> None:
        """Resolves function calls across files."""
        from hypergumbo_lang_mainstream.php import analyze_php

        # Create two files
        (tmp_path / "helpers.php").write_text("""<?php
function helper() {
    return 42;
}
?>""")

        (tmp_path / "main.php").write_text("""<?php
function main() {
    return helper();
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        assert result.run.files_analyzed == 2

        # Should have symbols from both files
        names = [s.name for s in result.symbols]
        assert "helper" in names
        assert "main" in names

        # Should have cross-file call edge
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

    def test_cross_file_class_instantiation(self, tmp_path: Path) -> None:
        """Resolves class instantiation across files."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Product.php").write_text("""<?php
class Product {
    public function getName() {
        return "Widget";
    }
}
?>""")

        (tmp_path / "Factory.php").write_text("""<?php
class Factory {
    public function create() {
        return new Product();
    }
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        assert result.run.files_analyzed == 2

        # Should have cross-file instantiation edge
        inst_edges = [e for e in result.edges if e.edge_type == "instantiates"]
        assert len(inst_edges) >= 1

    def test_cross_file_static_call(self, tmp_path: Path) -> None:
        """Resolves static method calls across files."""
        (tmp_path / "Helper.php").write_text("""<?php
class Helper {
    public static function format($s) {
        return strtoupper($s);
    }
}
?>""")

        (tmp_path / "User.php").write_text("""<?php
class User {
    public function display() {
        return Helper::format("name");
    }
}
?>""")

        out = tmp_path.parent / f"{tmp_path.name}-out.json"
        run_behavior_map(repo_root=tmp_path, out_path=out, include_sketch_precomputed=False)
        data = json.loads(out.read_text())

        # ``Helper::format()`` names its owner; the inherited-calls linker binds
        # it to ``Helper::format`` in the other file through the caller's
        # table (ADR-0064), marked ``qualified``.
        nodes = {n["id"]: n for n in data["nodes"]}
        bound = [
            (nodes[e["src"]]["name"], nodes[e["dst"]]["name"], e["meta"]["resolved_by"])
            for e in data["edges"] if e["type"] == "calls" and e.get("is_resolved")
        ]
        assert ("User.display", "Helper.format", "qualified") in bound


class TestUseAliasExtraction:
    """Tests for use statement alias extraction for disambiguation."""

    def test_extracts_simple_use(self, tmp_path: Path) -> None:
        """Extracts simple use statements using last component."""
        from hypergumbo_lang_mainstream.php import (
            _extract_use_aliases,
            is_php_tree_sitter_available,
            _get_php_parser,
        )

        if not is_php_tree_sitter_available():
            pytest.skip("tree-sitter-php not available")

        parser = _get_php_parser()
        if parser is None:
            pytest.skip("tree-sitter-php parser not available")

        php_file = tmp_path / "main.php"
        php_file.write_text(r"""<?php
namespace App;

use App\Services\UserService;
use App\Models\User;

class Main {
    public function run() {
        $svc = new UserService();
    }
}
?>""")

        source = php_file.read_bytes()
        tree = parser.parse(source)

        aliases = _extract_use_aliases(tree, source)

        # Last component of namespace path should be the short name
        assert "UserService" in aliases
        assert aliases["UserService"] == r"App\Services\UserService"
        assert "User" in aliases
        assert aliases["User"] == r"App\Models\User"

    def test_extracts_aliased_use(self, tmp_path: Path) -> None:
        """Extracts use statements with 'as' alias."""
        from hypergumbo_lang_mainstream.php import (
            _extract_use_aliases,
            is_php_tree_sitter_available,
            _get_php_parser,
        )

        if not is_php_tree_sitter_available():
            pytest.skip("tree-sitter-php not available")

        parser = _get_php_parser()
        if parser is None:
            pytest.skip("tree-sitter-php parser not available")

        php_file = tmp_path / "main.php"
        php_file.write_text(r"""<?php
namespace App;

use App\Services\UserService as Svc;

class Main {
    public function run() {
        $svc = new Svc();
    }
}
?>""")

        source = php_file.read_bytes()
        tree = parser.parse(source)

        aliases = _extract_use_aliases(tree, source)

        # Custom alias should be used
        assert "Svc" in aliases
        assert aliases["Svc"] == r"App\Services\UserService"


class TestPhpEdgeExtraction:
    """Tests for edge extraction edge cases."""

    def test_no_edges_outside_function(self, tmp_path: Path) -> None:
        """Calls outside functions/methods don't create edges."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "top_level.php"
        php_file.write_text("""<?php
function helper() {
    return 42;
}

// Top-level call - no current function context
helper();
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        # A top-level call is attributed to the file pseudo-node
        # (kind="file", canonical file-id shape), not a <module:filename>
        # kind="module" wrapper (INV-kokaj).
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) == 1
        assert call_edges[0].src.endswith(":1-1:file:file")
        assert call_edges[0].src.startswith("php:")

    def test_nested_class_method(self, tmp_path: Path) -> None:
        """Handles nested method calls."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "Nested.php"
        php_file.write_text("""<?php
class Outer {
    public function outer() {
        return $this->inner();
    }

    public function inner() {
        return 42;
    }
}
?>""")

        result = analyze_php(tmp_path)

        assert result.run is not None
        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

    def test_method_without_class_context(self, tmp_path: Path) -> None:
        """Method outside class still extracts symbol."""
        from hypergumbo_lang_mainstream.php import _extract_symbols, _get_php_parser
        from hypergumbo_core.ir import AnalysisRun

        # This is an edge case - method_declaration outside class
        # Tree-sitter may parse it differently, but we handle it
        parser = _get_php_parser()
        assert parser is not None

        source = b"<?php function standalone() { return 1; } ?>"
        tree = parser.parse(source)
        run = AnalysisRun.create(pass_id="test", version="test")

        symbols = _extract_symbols(tree, source, tmp_path / "test.php", run)

        # Should extract function (module symbol also present)
        func_symbols = [s for s in symbols if s.kind == "function"]
        assert len(func_symbols) >= 1

    def test_analyze_php_file_success(self, tmp_path: Path) -> None:
        """_analyze_php_file returns symbols and edges on success."""
        from hypergumbo_lang_mainstream.php import _analyze_php_file
        from hypergumbo_core.ir import AnalysisRun

        php_file = tmp_path / "test.php"
        php_file.write_text("""<?php
class MyClass {
    public function helper() {
        return 42;
    }

    public function main() {
        return $this->helper();
    }
}
?>""")

        run = AnalysisRun.create(pass_id="test", version="test")
        symbols, edges, success = _analyze_php_file(php_file, run)

        assert success is True
        assert len(symbols) >= 3  # class + 2 methods
        assert len(edges) >= 1  # at least one call edge

        # Verify method call edge is detected
        call_edges = [e for e in edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

    def test_analyze_php_parser_none_after_check(self, tmp_path: Path) -> None:
        """analyze_php handles case where parser is None after availability check."""
        from hypergumbo_lang_mainstream import php as php_module

        php_file = tmp_path / "test.php"
        php_file.write_text("<?php function test() {} ?>")

        # Mock _check_grammar_available to return True
        # but _get_php_parser to return None
        with patch.object(
            php_module._analyzer, "_check_grammar_available",
            return_value=True,
        ), patch(
            "hypergumbo_lang_mainstream.php._get_php_parser",
            return_value=None,
        ):
            result = php_module.analyze_php(tmp_path)

        assert result.run is not None
        assert result.skipped is True
        assert "tree-sitter-php" in result.skip_reason


class TestPHPSignatureExtraction:
    """Tests for PHP function signature extraction."""

    def test_typed_method_with_return_type(self, tmp_path: Path) -> None:
        """Extracts signature from method with typed params and return type."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Calculator.php").write_text("""<?php
class Calculator {
    public function add(int $x, int $y): int {
        return $x + $y;
    }
}
?>""")
        result = analyze_php(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method" and "add" in s.name]
        assert len(methods) == 1
        assert methods[0].signature == "(int $x, int $y): int"

    def test_void_method_signature(self, tmp_path: Path) -> None:
        """Extracts signature from void method (omits void return type)."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Logger.php").write_text("""<?php
class Logger {
    public function log(string $message): void {
        echo $message;
    }
}
?>""")
        result = analyze_php(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method" and "log" in s.name]
        assert len(methods) == 1
        assert methods[0].signature == "(string $message)"

    def test_no_type_hints_signature(self, tmp_path: Path) -> None:
        """Extracts signature from method without type hints."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Utils.php").write_text("""<?php
class Utils {
    public function process($data) {
        return $data;
    }
}
?>""")
        result = analyze_php(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method" and "process" in s.name]
        assert len(methods) == 1
        assert methods[0].signature == "($data)"


# ============================================================================
# UsageContext Extraction Tests (ADR-3aaa v1.1.x - YAML Pattern Support)
# ============================================================================


class TestLaravelUsageContextExtraction:
    """Tests for extracting Laravel route UsageContext records."""

    def test_extracts_get_route_usage_context(self, tmp_path: Path) -> None:
        """Extracts UsageContext for Route::get() calls."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::get('/users', [UserController::class, 'index']);
?>""")

        result = analyze_php(tmp_path)

        # Should have UsageContext records
        assert len(result.usage_contexts) >= 1

        # Find the GET route context
        get_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "get"), None
        )
        assert get_ctx is not None
        assert get_ctx.kind == "call"
        assert get_ctx.position == "args[0]"
        assert get_ctx.metadata is not None
        assert get_ctx.metadata.get("route_path") == "/users"
        assert get_ctx.metadata.get("http_method") == "GET"

    def test_extracts_post_route_usage_context(self, tmp_path: Path) -> None:
        """Extracts UsageContext for Route::post() calls."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::post('/users', [UserController::class, 'store']);
?>""")

        result = analyze_php(tmp_path)

        post_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "post"), None
        )
        assert post_ctx is not None
        assert post_ctx.metadata.get("http_method") == "POST"

    def test_extracts_resource_route_usage_context(self, tmp_path: Path) -> None:
        """Extracts UsageContext for Route::resource() calls."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::resource('photos', PhotoController::class);
?>""")

        result = analyze_php(tmp_path)

        resource_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "resource"), None
        )
        assert resource_ctx is not None
        assert resource_ctx.metadata.get("http_method") == "RESOURCE"
        # Path is normalized with leading /
        assert resource_ctx.metadata.get("route_path") == "/photos"

    def test_extracts_apiresource_route_usage_context(self, tmp_path: Path) -> None:
        """Extracts UsageContext for Route::apiResource() with API_RESOURCE method.

        WI-jorim: apiResource produces 5 routes (no /create, no /{id}/edit
        HTML-form routes). Marking it API_RESOURCE here lets the route-
        expansion logic distinguish it from the 7-action `resource` form.
        """
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::apiResource('posts', PostController::class);
?>""")

        result = analyze_php(tmp_path)

        api_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "apiresource"), None
        )
        assert api_ctx is not None
        assert api_ctx.metadata.get("http_method") == "API_RESOURCE"

    def test_extracts_any_route_usage_context(self, tmp_path: Path) -> None:
        """Extracts UsageContext for Route::any() calls."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::any('/catchall', [CatchAllController::class, 'handle']);
?>""")

        result = analyze_php(tmp_path)

        any_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "any"), None
        )
        assert any_ctx is not None
        assert any_ctx.metadata.get("http_method") == "ANY"

    def test_match_route_recovers_verbs_path_and_controller(
        self, tmp_path: Path,
    ) -> None:
        """``Route::match`` yields its verbs, path and controller (WI-zunal).

        Its args[0] is the verb array, so reading the path from args[0]
        would find no string and skip the route entirely — the whole route
        would vanish from the map, not merely its verb. Every positional
        argument shifts right by one.
        """
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::match(['get', 'post'], '/form', [FormController::class, 'handle']);
?>""")

        result = analyze_php(tmp_path)

        match_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "match"), None
        )
        assert match_ctx is not None
        # The real verbs, comma-joined — the shape routes.method_matches
        # understands — not the lossy `MATCH` aggregate.
        assert match_ctx.metadata.get("http_method") == "GET,POST"
        assert match_ctx.metadata.get("route_path") == "/form"
        # The controller sits at args[2] for `match`; the offset must shift it too.
        assert match_ctx.metadata.get("controller_action") == "FormController@handle"

        route = next(
            (
                s for s in result.symbols
                if (s.meta or {}).get("framework_role") == "route"
                and (s.meta or {}).get("route_path") == "/form"
            ),
            None,
        )
        assert route is not None
        assert (route.meta or {}).get("http_method") == "GET,POST"

    def test_match_route_skips_empty_and_non_literal_verbs(
        self, tmp_path: Path,
    ) -> None:
        """Only literal, non-empty verbs contribute.

        An empty string literal carries no ``string_content`` child, and a
        variable element is not a literal at all — both are skipped rather
        than emitted as a blank verb that would match nothing.
        """
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::match(['', 'get', $dynamic], '/mixed', [MixedController::class, 'handle']);
?>""")

        result = analyze_php(tmp_path)

        match_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "match"), None
        )
        assert match_ctx is not None
        assert match_ctx.metadata.get("http_method") == "GET"
        assert match_ctx.metadata.get("route_path") == "/mixed"

    def test_match_route_with_dynamic_verbs_falls_back_to_aggregate(
        self, tmp_path: Path,
    ) -> None:
        """A verb list built dynamically has no literals to read — fall back
        to the `MATCH` aggregate rather than inventing verbs."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::match($verbs, '/dyn', [DynController::class, 'handle']);
?>""")

        result = analyze_php(tmp_path)

        match_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "match"), None
        )
        assert match_ctx is not None
        assert match_ctx.metadata.get("http_method") == "MATCH"
        assert match_ctx.metadata.get("route_path") == "/dyn"

    def test_skips_non_route_scoped_calls(self, tmp_path: Path) -> None:
        """Doesn't extract UsageContext for non-Route scoped calls."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "app.php"
        php_file.write_text("""<?php
DB::get('/not-a-route', function() {});
OtherClass::post('/also-not-route');
?>""")

        result = analyze_php(tmp_path)

        # Should have no usage contexts (these aren't Route:: calls)
        assert len(result.usage_contexts) == 0

    def test_handles_missing_route_path(self, tmp_path: Path) -> None:
        """Handles Route calls without string path argument."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "web.php"
        php_file.write_text("""<?php
// Route with variable path (no string literal)
Route::get($dynamicPath, function() {});
?>""")

        result = analyze_php(tmp_path)

        # Should NOT create UsageContext without a route path
        assert len(result.usage_contexts) == 0


class TestLaravelControllerExtraction:
    """Tests for extracting controller info from Laravel routes."""

    def test_extracts_array_style_controller(self, tmp_path: Path) -> None:
        """Extracts controller from [Controller::class, 'action'] syntax."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::get('/users', [UserController::class, 'index']);
?>""")

        result = analyze_php(tmp_path)

        get_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "get"), None
        )
        assert get_ctx is not None
        assert get_ctx.metadata.get("controller_action") == "UserController@index"

    def test_extracts_string_style_controller(self, tmp_path: Path) -> None:
        """Extracts controller from 'Controller@action' string syntax."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::post('/login', 'AuthController@login');
?>""")

        result = analyze_php(tmp_path)

        post_ctx = next(
            (c for c in result.usage_contexts if c.context_name == "post"), None
        )
        assert post_ctx is not None
        assert post_ctx.metadata.get("controller_action") == "AuthController@login"


class TestLaravelRouteSymbols:
    """Tests for Laravel route Symbol extraction (enables route-handler linking)."""

    def test_route_symbols_created_for_http_methods(self, tmp_path: Path) -> None:
        """Laravel HTTP routes create Symbol objects with kind='route'."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::get('/users', [UserController::class, 'index']);
Route::post('/login', 'AuthController@login');
?>""")

        result = analyze_php(tmp_path)

        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]
        assert len(route_symbols) == 2

        get_route = next((s for s in route_symbols if "GET" in s.name), None)
        assert get_route is not None
        assert get_route.name == "GET /users"
        assert get_route.meta["http_method"] == "GET"
        assert get_route.meta["route_path"] == "/users"
        assert get_route.meta["controller_action"] == "UserController@index"
        # A route marker is a Class-B stand-in for the route (WI-mupal):
        # no source language of its own, discovered in a php file.
        assert get_route.language is None
        assert get_route.discovery_language == "php"
        assert get_route.protocol_origin == "http"

        post_route = next((s for s in route_symbols if "POST" in s.name), None)
        assert post_route is not None
        assert post_route.meta["controller_action"] == "AuthController@login"

    def test_route_symbols_for_resource_macro(self, tmp_path: Path) -> None:
        """Laravel resource routes create expanded RESTful route symbols."""
        from hypergumbo_lang_mainstream.php import analyze_php

        routes_file = tmp_path / "web.php"
        routes_file.write_text("""<?php
Route::resource('photos', PhotoController::class);
?>""")

        result = analyze_php(tmp_path)

        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]
        # Laravel resource creates 7 RESTful routes
        assert len(route_symbols) == 7

        routes_by_action = {s.meta["controller_action"]: s for s in route_symbols}

        # Collection routes
        assert "PhotoController@index" in routes_by_action
        assert routes_by_action["PhotoController@index"].meta["http_method"] == "GET"

        assert "PhotoController@create" in routes_by_action
        assert "PhotoController@store" in routes_by_action
        assert "PhotoController@show" in routes_by_action
        assert "PhotoController@edit" in routes_by_action
        assert "PhotoController@update" in routes_by_action
        assert "PhotoController@destroy" in routes_by_action


class TestLaravelApiResourceAndModifiers:
    """apiResource excludes HTML-form routes; .except()/.only() filter actions (WI-jorim).

    apiResource() is not resource(): it mounts no GET /create or
    GET /{id}/edit HTML-form endpoints, and treating the two alike would emit
    phantom routes. .except() / .only() modifiers filter the action set, so
        Route::resource('users', UserController::class)->except(['create'])
    must not emit the create route.

    Each test below reproduces a specific shape from real Laravel apps.
    """

    def test_apiresource_emits_five_routes_no_create_no_edit(
        self, tmp_path: Path,
    ) -> None:
        """`Route::apiResource` produces 5 routes, dropping create + edit."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "api.php").write_text("""<?php
Route::apiResource('posts', PostController::class);
?>""")

        result = analyze_php(tmp_path)
        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]

        assert len(route_symbols) == 5
        actions = {s.meta["controller_action"] for s in route_symbols}
        assert actions == {
            "PostController@index",
            "PostController@store",
            "PostController@show",
            "PostController@update",
            "PostController@destroy",
        }
        # Defensive: the dropped two MUST NOT appear
        assert "PostController@create" not in actions
        assert "PostController@edit" not in actions

    def test_resource_with_except_drops_listed_actions(self, tmp_path: Path) -> None:
        """`->except(['create'])` removes one action from the 7-route default."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "web.php").write_text("""<?php
Route::resource('users', UserController::class)->except(['create']);
?>""")

        result = analyze_php(tmp_path)
        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]

        actions = {s.meta["controller_action"] for s in route_symbols}
        assert "UserController@create" not in actions
        # Other 6 still present
        assert len(route_symbols) == 6
        assert "UserController@index" in actions
        assert "UserController@edit" in actions

    def test_resource_with_except_variadic_strings(self, tmp_path: Path) -> None:
        """`->except('create', 'edit')` accepts variadic strings, not just an array."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "web.php").write_text("""<?php
Route::resource('books', BookController::class)->except('create', 'edit');
?>""")

        result = analyze_php(tmp_path)
        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]

        actions = {s.meta["controller_action"] for s in route_symbols}
        assert len(route_symbols) == 5
        assert "BookController@create" not in actions
        assert "BookController@edit" not in actions

    def test_resource_with_only_intersects(self, tmp_path: Path) -> None:
        """`->only(['index', 'show'])` restricts to exactly those actions."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "web.php").write_text("""<?php
Route::resource('reports', ReportController::class)->only(['index', 'show']);
?>""")

        result = analyze_php(tmp_path)
        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]

        actions = {s.meta["controller_action"] for s in route_symbols}
        assert actions == {
            "ReportController@index",
            "ReportController@show",
        }

    def test_apiresource_with_except_composes(self, tmp_path: Path) -> None:
        """API resource (5 actions) further restricted by ->except — 4 routes."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "api.php").write_text("""<?php
Route::apiResource('comments', CommentController::class)->except(['destroy']);
?>""")

        result = analyze_php(tmp_path)
        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]

        actions = {s.meta["controller_action"] for s in route_symbols}
        assert actions == {
            "CommentController@index",
            "CommentController@store",
            "CommentController@show",
            "CommentController@update",
        }

    def test_resource_only_then_except_composes_in_order(
        self, tmp_path: Path,
    ) -> None:
        """`only` first, then `except` — the second further refines."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "web.php").write_text("""<?php
Route::resource('logs', LogController::class)->only(['index', 'show', 'destroy'])->except(['destroy']);
?>""")

        result = analyze_php(tmp_path)
        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]

        actions = {s.meta["controller_action"] for s in route_symbols}
        assert actions == {
            "LogController@index",
            "LogController@show",
        }

    def test_resource_with_unparseable_args_falls_back_to_default(
        self, tmp_path: Path,
    ) -> None:
        """`->except($actions)` with a variable arg can't be statically resolved.

        The except call yields no static strings, so no actions are removed
        and the full 7-route set is emitted. This is preferable to refusing
        to emit anything; partial information is more useful than none.
        """
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "web.php").write_text("""<?php
$excluded = ['create'];
Route::resource('items', ItemController::class)->except($excluded);
?>""")

        result = analyze_php(tmp_path)
        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]

        # Variable arg → no static string actions → no removal
        assert len(route_symbols) == 7

    def test_resource_with_unrelated_modifier_does_not_filter(
        self, tmp_path: Path,
    ) -> None:
        """Chained modifiers like `->name(...)` are not except/only — must NOT filter."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "web.php").write_text("""<?php
Route::resource('tags', TagController::class)->name('tags');
?>""")

        result = analyze_php(tmp_path)
        route_symbols = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "route"]

        assert len(route_symbols) == 7


def _laravel_routes(tmp_path: Path, body: str) -> tuple[list, list]:
    """Analyze one ``web.php`` and return (usage contexts, route markers)."""
    from hypergumbo_lang_mainstream.php import analyze_php

    (tmp_path / "web.php").write_text("<?php\n" + body + "\n?>")
    result = analyze_php(tmp_path)
    routes = [
        s for s in result.symbols
        if (s.meta or {}).get("framework_role") == "route"
    ]
    return list(result.usage_contexts), routes


def _php_literal(code: str):
    """Parse ``f(<code>);`` and return ``_php_string_value`` of the argument."""
    from hypergumbo_core.analyze.base import iter_tree
    from hypergumbo_lang_mainstream.php import _get_php_parser, _php_string_value

    source = f"<?php\nf({code});\n".encode()
    tree = _get_php_parser().parse(source)
    arg = next(n for n in iter_tree(tree.root_node) if n.type == "argument")
    return _php_string_value(arg.children[0], source)


class TestLaravelDoubleQuotedRoutes:
    """A double-quoted PHP literal is an ``encapsed_string`` node, a
    single-quoted one a ``string`` node (WI-fadip). The route-path read must
    accept both, or every double-quoted Laravel route would be silently
    dropped, for every ``Route::`` verb. An INTERPOLATED double-quoted path must be refused,
    never truncated to its leading literal prefix.
    """

    def test_double_quoted_get_route_and_array_action(self, tmp_path: Path) -> None:
        contexts, routes = _laravel_routes(
            tmp_path, 'Route::get("/users", [UserController::class, "index"]);',
        )
        assert [s.name for s in routes] == ["GET /users"]
        assert routes[0].meta["controller_action"] == "UserController@index"
        assert [c.metadata["route_path"] for c in contexts] == ["/users"]

    def test_double_quoted_string_action(self, tmp_path: Path) -> None:
        _, routes = _laravel_routes(
            tmp_path, 'Route::post("/login", "AuthController@login");',
        )
        assert [s.name for s in routes] == ["POST /login"]
        assert routes[0].meta["controller_action"] == "AuthController@login"

    def test_double_quoted_match_reads_verbs_and_path(self, tmp_path: Path) -> None:
        contexts, routes = _laravel_routes(
            tmp_path,
            'Route::match(["get", "post"], "/m", [FormController::class, "m"]);',
        )
        assert [c.metadata["http_method"] for c in contexts] == ["GET,POST"]
        assert [s.meta["route_path"] for s in routes] == ["/m"]
        assert routes[0].meta["controller_action"] == "FormController@m"

    def test_double_quoted_resource_expands(self, tmp_path: Path) -> None:
        _, routes = _laravel_routes(
            tmp_path,
            'Route::resource("photos", PhotoController::class)'
            '->except(["create"]);',
        )
        assert len(routes) == 6
        assert {s.meta["route_path"] for s in routes} >= {"/photos", "/photos/{id}"}

    def test_route_parameter_braces_are_not_interpolation(
        self, tmp_path: Path,
    ) -> None:
        """``{id}`` with no ``$`` is literal text in a PHP double-quoted
        string; the grammar keeps it inside ``string_content``."""
        _, routes = _laravel_routes(
            tmp_path, 'Route::get("/users/{id}", [UserController::class, "show"]);',
        )
        assert [s.name for s in routes] == ["GET /users/{id}"]

    def test_interpolated_paths_are_refused_not_truncated(
        self, tmp_path: Path,
    ) -> None:
        contexts, routes = _laravel_routes(
            tmp_path,
            'Route::get("/u/{$x}", [UserController::class, "i"]);\n'
            'Route::get("/v/$x", [UserController::class, "i"]);\n'
            'Route::get("/w/{$o->p}/z", [UserController::class, "i"]);\n'
            "Route::get('/kept', [UserController::class, 'i']);",
        )
        assert [s.name for s in routes] == ["GET /kept"]
        assert [c.metadata["route_path"] for c in contexts] == ["/kept"]

    def test_interpolated_actions_are_refused_not_truncated(
        self, tmp_path: Path,
    ) -> None:
        """``"Ctrl@{$m}"`` would truncate to ``Ctrl@`` and ``"act{$x}"`` to
        ``act``: both are wrong handlers, so no ``controller_action``."""
        _, routes = _laravel_routes(
            tmp_path,
            'Route::get("/a", "AuthController@{$m}");\n'
            'Route::get("/b", [UserController::class, "act{$x}"]);',
        )
        assert sorted(s.name for s in routes) == ["GET /a", "GET /b"]
        assert all("controller_action" not in s.meta for s in routes)

    def test_interpolated_modifier_action_is_skipped(self, tmp_path: Path) -> None:
        """An interpolated ``->except`` element is not the literal action
        ``show``; it is skipped like any non-literal, so nothing is dropped."""
        _, routes = _laravel_routes(
            tmp_path,
            'Route::resource("photos", PhotoController::class)'
            '->except(["show{$x}"]);',
        )
        assert len(routes) == 7

    def test_interpolated_match_verb_is_skipped(self, tmp_path: Path) -> None:
        contexts, _ = _laravel_routes(
            tmp_path,
            'Route::match(["get", "po{$s}"], "/m", [FormController::class, "m"]);',
        )
        assert [c.metadata["http_method"] for c in contexts] == ["GET"]


class TestPhpStringValue:
    """WI-fadip: ``_php_string_value`` is the one literal reader for the
    Laravel route walk. It decodes the WHOLE literal (not just its first
    ``string_content`` run) and returns ``None`` for anything that is not a
    plain literal, so an interpolated string is never read as its prefix."""

    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            ("'/users'", "/users"),
            ('"/users"', "/users"),
            ("''", ""),
            ('""', ""),
            ("'it\\'s'", "it's"),
            ("'a\\\\b'", "a\\b"),
            ("'a\\nb'", "a\\nb"),
            ('"a\\tb"', "a\tb"),
            ('"a\\"b\\$c"', 'a"b$c'),
            ('"\\x41\\102\\u{43}"', "ABC"),
            ('"\\e\\f\\v\\r\\n\\\\"', "\x1b\x0c\x0b\r\n\\"),
            ('"a\\qb"', "a\\qb"),
            ('"/u/{id}"', "/u/{id}"),
        ],
    )
    def test_plain_literals_decode_whole(self, code: str, expected: str) -> None:
        assert _php_literal(code) == expected

    @pytest.mark.parametrize(
        "code",
        [
            '"/u/{$x}"',
            '"/u/$x"',
            '"a${x}b"',
            '"a$o[1]b"',
            '"\\u{110000}"',
            "$x",
            "SOME_CONST",
        ],
    )
    def test_non_literals_are_refused(self, code: str) -> None:
        assert _php_literal(code) is None


class TestPhpInheritanceEdges:
    """Tests for PHP base_classes metadata extraction.

    The inheritance linker creates edges from base_classes metadata.
    These tests verify that the PHP analyzer extracts base_classes correctly.
    """

    def test_class_extends_class_has_base_classes(self, tmp_path: Path) -> None:
        """Class extending another class has base_classes metadata."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Models.php").write_text("""<?php
class BaseModel {
    public function save() {}
}

class User extends BaseModel {
    public function greet() {}
}
?>""")
        result = analyze_php(tmp_path)

        user_class = next(
            (s for s in result.symbols if s.name == "User" and s.kind == "class"),
            None,
        )
        assert user_class is not None
        assert user_class.meta is not None
        assert "base_classes" in user_class.meta
        assert "BaseModel" in user_class.meta["base_classes"]

    def test_class_implements_interface_has_base_classes(self, tmp_path: Path) -> None:
        """Class implementing interface has base_classes metadata."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Models.php").write_text("""<?php
interface Serializable {
    public function serialize();
}

class User implements Serializable {
    public function serialize() { return ""; }
}
?>""")
        result = analyze_php(tmp_path)

        user_class = next(
            (s for s in result.symbols if s.name == "User" and s.kind == "class"),
            None,
        )
        assert user_class is not None
        assert user_class.meta is not None
        assert "base_classes" in user_class.meta
        assert "Serializable" in user_class.meta["base_classes"]

    def test_class_extends_and_implements_has_both(self, tmp_path: Path) -> None:
        """Class extending and implementing has both in base_classes."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Models.php").write_text("""<?php
class BaseModel {}
interface Serializable {}
interface Comparable {}

class User extends BaseModel implements Serializable, Comparable {
    public function save() {}
}
?>""")
        result = analyze_php(tmp_path)

        user_class = next(
            (s for s in result.symbols if s.name == "User" and s.kind == "class"),
            None,
        )
        assert user_class is not None
        assert user_class.meta is not None
        assert "base_classes" in user_class.meta
        assert "BaseModel" in user_class.meta["base_classes"]
        assert "Serializable" in user_class.meta["base_classes"]
        assert "Comparable" in user_class.meta["base_classes"]

    def test_class_without_extends_has_no_base_classes(self, tmp_path: Path) -> None:
        """Class without extends/implements has no base_classes metadata."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Simple.php").write_text("""<?php
class SimpleClass {
    public function method() {}
}
?>""")
        result = analyze_php(tmp_path)

        simple_class = next(
            (s for s in result.symbols if s.name == "SimpleClass" and s.kind == "class"),
            None,
        )
        assert simple_class is not None
        # No meta or no base_classes is fine
        if simple_class.meta:
            assert simple_class.meta.get("base_classes", []) == []

    def test_qualified_names_in_base_classes(self, tmp_path: Path) -> None:
        """Extracts fully qualified namespace names in extends/implements."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Controller.php").write_text(r"""<?php
namespace App\Controllers;

class UserController extends \Illuminate\Routing\Controller implements \App\Contracts\UserInterface {
    public function index() {}
}
?>""")
        result = analyze_php(tmp_path)

        controller = next(
            (s for s in result.symbols if s.name == "UserController" and s.kind == "class"),
            None,
        )
        assert controller is not None
        assert controller.meta is not None
        assert "base_classes" in controller.meta
        # Should have both the qualified base class and interface
        assert r"\Illuminate\Routing\Controller" in controller.meta["base_classes"]
        assert r"\App\Contracts\UserInterface" in controller.meta["base_classes"]

    def test_linker_creates_extends_edge(self, tmp_path: Path) -> None:
        """Inheritance linker creates extends edge from base_classes."""
        from hypergumbo_lang_mainstream.php import analyze_php
        from hypergumbo_core.linkers.inheritance import link_inheritance
        from hypergumbo_core.linkers.registry import LinkerContext

        (tmp_path / "Models.php").write_text("""<?php
class BaseModel {
    public function save() {}
}

class User extends BaseModel {
    public function greet() {}
}
?>""")
        result = analyze_php(tmp_path)

        ctx = LinkerContext(
            repo_root=tmp_path,
            symbols=result.symbols,
            edges=result.edges,
        )
        linker_result = link_inheritance(ctx)

        # Should create an extends edge
        extends_edges = [e for e in linker_result.edges if e.edge_type == "extends"]
        assert len(extends_edges) == 1
        assert "User" in extends_edges[0].src
        assert "BaseModel" in extends_edges[0].dst


class TestPhpAmbiguousMethodGuard:
    """Tests for AMB-METHOD invariant in PHP.

    When a method name has 3+ definitions across different classes and
    the receiver type cannot be inferred, the analyzer must NOT produce
    a resolved call edge (which would be a false positive).

    Invariant: Method calls with 3+ ambiguous receiver types must not
    produce resolved call edges.
    """

    def test_ambiguous_method_three_plus_classes_no_resolved_edge(
        self, tmp_path: Path,
    ) -> None:
        """$obj->close() with 3 classes defining close() → no resolved edge.

        When Server, Client, and Worker all define close(), and $obj's type
        cannot be inferred, the call should NOT produce a resolved edge
        pointing to any specific class's close() method.
        """
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "multi.php"
        php_file.write_text("""<?php
class Server {
    public function close() { return true; }
}

class Client {
    public function close() { return true; }
}

class Worker {
    public function close() { return true; }
}

function cleanup($obj) {
    $obj->close();
}
?>""")

        result = analyze_php(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        cleanup_calls = [e for e in call_edges if "cleanup" in e.src]

        # Should NOT have a resolved edge to any specific class's close()
        for edge in cleanup_calls:
            if "close" in edge.dst.lower():
                # Accept either bare "close" or unresolved external edge
                assert edge.dst == "close" or not edge.is_resolved, (
                    "Ambiguous method call should not resolve to a specific class, "
                    f"got {edge.dst}"
                )
                # If an edge exists, it should NOT be high confidence
                assert edge.confidence <= 0.50, (
                    f"Ambiguous method with 3+ candidates should have low confidence, "
                    f"got {edge.confidence}"
                )

    def test_two_classes_same_method_still_resolves(
        self, tmp_path: Path,
    ) -> None:
        """$obj->run() with 2 classes → still resolves (below threshold)."""
        from hypergumbo_lang_mainstream.php import analyze_php

        php_file = tmp_path / "two.php"
        php_file.write_text("""<?php
class Server {
    public function run() { return true; }
}

class Client {
    public function run() { return true; }
}

function execute($obj) {
    $obj->run();
}
?>""")

        result = analyze_php(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        execute_calls = [e for e in call_edges if "execute" in e.src]

        # 2 candidates is below the threshold — should still resolve
        run_calls = [e for e in execute_calls if "run" in e.dst.lower()]
        assert len(run_calls) >= 1, (
            "2 candidates should still resolve"
        )


class TestPHPVisibilityModifiers:
    """Tests for PHP visibility modifier extraction."""

    def test_method_visibility(self, tmp_path: Path) -> None:
        """Methods with visibility modifiers get them extracted."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Vis.php").write_text("""<?php
class Vis {
    public function pubMethod() {}
    private function privMethod() {}
    protected function protMethod() {}
    public static function staticPub() {}
}
?>""")
        result = analyze_php(tmp_path)

        pub = next(s for s in result.symbols if s.name == "Vis.pubMethod")
        assert "public" in pub.modifiers

        priv = next(s for s in result.symbols if s.name == "Vis.privMethod")
        assert "private" in priv.modifiers

        prot = next(s for s in result.symbols if s.name == "Vis.protMethod")
        assert "protected" in prot.modifiers

        static_pub = next(s for s in result.symbols if s.name == "Vis.staticPub")
        assert "public" in static_pub.modifiers
        assert "static" in static_pub.modifiers

    def test_abstract_final_readonly_class(self, tmp_path: Path) -> None:
        """Abstract, final, readonly class modifiers are extracted."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Mods.php").write_text("""<?php
abstract class Base {
    abstract function doWork();
}

final class Sealed {}

readonly class Data {}
?>""")
        result = analyze_php(tmp_path)

        base = next(s for s in result.symbols if s.name == "Base")
        assert "abstract" in base.modifiers

        do_work = next(s for s in result.symbols if s.name == "Base.doWork")
        assert "abstract" in do_work.modifiers

        sealed = next(s for s in result.symbols if s.name == "Sealed")
        assert "final" in sealed.modifiers

        data = next(s for s in result.symbols if s.name == "Data")
        assert "readonly" in data.modifiers


class TestNormalizePhpSignature:
    """Tests for PHP signature normalization (spec §6 typed tier)."""

    def test_basic_method(self) -> None:
        from hypergumbo_lang_mainstream.php import normalize_php_signature
        assert normalize_php_signature("(int $x, int $y): int") == "(int,int)int"

    def test_void_stripped(self) -> None:
        from hypergumbo_lang_mainstream.php import normalize_php_signature
        assert normalize_php_signature("(string $msg): void") == "(string)"

    def test_none(self) -> None:
        from hypergumbo_lang_mainstream.php import normalize_php_signature
        assert normalize_php_signature(None) is None


class TestPhpShapeId:
    """Tests for shape_id computation in PHP (spec §6 shape_id)."""

    def test_function_has_shape_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "example.php").write_text(
            "<?php\nfunction greet(string $name): string { return 'Hello ' . $name; }\n"
        )
        result = analyze_php(tmp_path)
        func = next(s for s in result.symbols if s.kind == "function")
        assert func.shape_id is not None
        assert func.shape_id.startswith(SHAPE_ID_PREFIX)

    def test_class_has_shape_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "example.php").write_text(
            "<?php\nclass Foo {\n  public function bar(): int { return 42; }\n}\n"
        )
        result = analyze_php(tmp_path)
        cls = next(s for s in result.symbols if s.kind == "class")
        assert cls.shape_id is not None
        assert cls.shape_id.startswith(SHAPE_ID_PREFIX)


class TestPhpLinesOfCode:
    """Tests for line_span on PHP symbols."""

    def test_class_line_span(self, tmp_path: Path) -> None:
        """Class symbols have line_span set from span."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "example.php").write_text(
            "<?php\n"
            "class Foo {\n"
            "    public function bar(): int {\n"
            "        return 42;\n"
            "    }\n"
            "}\n"
        )
        result = analyze_php(tmp_path)
        cls = next(s for s in result.symbols if s.kind == "class")
        assert cls.line_span == 5


class TestPhpIsExported:
    """Tests for is_exported on PHP symbols (default public except private/protected)."""

    def test_class_method_visibility(self, tmp_path: Path) -> None:
        """Class is exported; methods are exported unless private/protected."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "example.php").write_text(
            "<?php\n"
            "class Foo {\n"
            "    public function publicMethod() { return 1; }\n"
            "    private function privateMethod() { return 2; }\n"
            "    protected function protectedMethod() { return 3; }\n"
            "    function defaultMethod() { return 4; }\n"
            "}\n"
        )
        result = analyze_php(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        assert by_name["Foo"].is_exported is True
        assert by_name["Foo.publicMethod"].is_exported is True
        assert by_name["Foo.privateMethod"].is_exported is False
        assert by_name["Foo.protectedMethod"].is_exported is False
        # Default visibility (no modifier) is public in PHP.
        assert by_name["Foo.defaultMethod"].is_exported is True

    def test_top_level_function_exported(self, tmp_path: Path) -> None:
        """Top-level functions are always exported in PHP."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "example.php").write_text(
            "<?php\n"
            "function helper() { return 1; }\n"
        )
        result = analyze_php(tmp_path)
        fn = next(s for s in result.symbols if s.kind == "function")
        assert fn.is_exported is True


class TestPhpDocstring:
    """Symbol.docstring on PHP callable symbols (INV-jahiv)."""

    def test_function_with_phpdoc(self, tmp_path: Path) -> None:
        """Function symbols populate docstring from preceding /** PHPDoc. */"""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "lib.php").write_text(
            "<?php\n"
            "/**\n"
            " * Greets the user.\n"
            " * @return void\n"
            " */\n"
            "function greet() {}\n"
        )
        result = analyze_php(tmp_path)
        greet = next(s for s in result.symbols if s.name == "greet")
        assert greet.docstring == "Greets the user."

    def test_function_without_phpdoc(self, tmp_path: Path) -> None:
        """Function symbols have docstring=None when no PHPDoc."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "lib.php").write_text(
            "<?php\n"
            "function plain() {}\n"
        )
        result = analyze_php(tmp_path)
        plain = next(s for s in result.symbols if s.name == "plain")
        assert plain.docstring is None


class TestPHPQualifiedName:
    """Symbol.qualified_name on PHP symbols (ADR-0032)."""

    def test_method_qualified_name_uses_namespace_and_scope_resolution(self, tmp_path: Path) -> None:
        """Methods carry Namespace\\Class::method with '\\' for namespace and '::' for class-to-method."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "HelloService.php").write_text(
            "<?php\n"
            "namespace App\\Service;\n"
            "class HelloService {\n"
            "    public function greet(): string { return 'hi'; }\n"
            "}\n"
        )
        result = analyze_php(tmp_path)
        method = next(s for s in result.symbols if s.name == "HelloService.greet")
        assert method.qualified_name == "App\\Service\\HelloService::greet"
        # PHP namespace separator must be '\\'.
        assert "\\" in method.qualified_name

    def test_class_qualified_name_includes_namespace(self, tmp_path: Path) -> None:
        """Class symbols carry Namespace\\Class qualified_name."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "HelloService.php").write_text(
            "<?php\n"
            "namespace App\\Service;\n"
            "class HelloService {}\n"
        )
        result = analyze_php(tmp_path)
        cls = next(s for s in result.symbols if s.name == "HelloService")
        assert cls.qualified_name == "App\\Service\\HelloService"

    def test_free_function_without_namespace(self, tmp_path: Path) -> None:
        """A free-standing function without a namespace has just its name as qualified_name."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "helpers.php").write_text(
            "<?php\n"
            "function helperFunc() { return 1; }\n"
        )
        result = analyze_php(tmp_path)
        func = next(s for s in result.symbols if s.name == "helperFunc")
        assert func.qualified_name == "helperFunc"


class TestPhpCyclomaticComplexity:
    """cyclomatic_complexity populated on PHP callables."""

    def test_function_complexity_populated(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "f.php").write_text(
            "<?php\n"
            "function branchy($a) {\n"
            "    if ($a > 0 && $a < 10) return 1;\n"
            "    for ($i = 0; $i < 3; $i++) {}\n"
            "    return $a > 0 ? 1 : 0;\n"
            "}\n"
            "function simple() { return 0; }\n"
        )
        result = analyze_php(tmp_path)
        branchy = next(s for s in result.symbols if s.name == "branchy")
        simple = next(s for s in result.symbols if s.name == "simple")
        assert simple.cyclomatic_complexity == 1
        assert branchy.cyclomatic_complexity is not None
        assert branchy.cyclomatic_complexity >= 4


class TestPhpUseImports:
    """`use Namespace\\Class;` statements emit imports edges, so PHP framework
    namespaces reach the import-promote phase and a manifest-less PHP app
    surfaces its framework (INV-naguv)."""

    def test_use_statement_emits_imports_edge(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php
        (tmp_path / "routes.php").write_text(
            "<?php\nuse Illuminate\\Support\\Facades\\Route;\n"
            "Route::get('/users', 'UserController@index');\n"
        )
        result = analyze_php(tmp_path)
        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert any(
            "Illuminate\\Support\\Facades\\Route" in e.dst for e in import_edges
        ), f"expected an imports edge for the use namespace; got {[e.dst for e in import_edges]}"


class TestPHPFieldAndConstantEmission:
    """PHP class properties and constants emit as kind='field' anchored to
    their type; top-level constants emit as kind='variable'; method-body
    locals do NOT leak as fields (WI-fosuh, WI-jusus)."""

    def test_class_properties_and_constants_emit_as_fields(
        self, tmp_path: Path
    ) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Widget.php").write_text("""<?php
class Widget {
    const MAX = 10;
    private int $count = 0;
    public string $name;
    public function tick(): void { $local = 1; }
}
const GLOBAL_C = 5;
?>""")
        result = analyze_php(tmp_path)

        fields = {s.name for s in result.symbols if s.kind == "field"}
        assert "Widget.MAX" in fields, fields
        assert "Widget.count" in fields, fields
        assert "Widget.name" in fields, fields
        # A method-body local must NOT leak as a field (INV-lanaz/INV-sidab).
        assert not any(
            s.kind == "field" and s.name.endswith(".local")
            for s in result.symbols
        ), [s.name for s in result.symbols if s.kind == "field"]
        # A top-level (global) constant is a variable, not a field.
        variables = {s.name for s in result.symbols if s.kind == "variable"}
        assert "GLOBAL_C" in variables, variables

    def test_multiple_properties_in_one_declaration(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Multi.php").write_text("""<?php
class Multi {
    public $a, $b;
}
?>""")
        result = analyze_php(tmp_path)
        fields = {s.name for s in result.symbols if s.kind == "field"}
        assert "Multi.a" in fields and "Multi.b" in fields, fields

    def test_interface_and_enum_constants_are_fields(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "Types.php").write_text("""<?php
interface HasLimit {
    const LIMIT = 100;
}
enum Suit {
    const WILD = 'joker';
}
?>""")
        result = analyze_php(tmp_path)
        fields = {s.name for s in result.symbols if s.kind == "field"}
        assert "HasLimit.LIMIT" in fields, fields
        assert "Suit.WILD" in fields, fields


class TestPhpClassConstantVisibility:
    """A class constant's visibility modifier is read the way a property's and a
    method's is (PHP 7.1+ accepts public/protected/private on ``const``). It was
    never read: every constant came out modifiers=[], is_exported=True, and a
    private constant hashed the empty (public) visibility into its stable_id."""

    _SRC = """<?php
namespace App;
class A {
    const PLAIN = 1;
    public const OPEN = 2;
    protected const GUARDED = 3;
    private const SECRET = 4;
    final public const FIN = 5;
    final const FINPLAIN = 6;
    private const int TYPED = 7;
    const string TYPEDPLAIN = 'x';
    private const MA = 1, MB = 2;
}
interface I { const IC = 1; public const IPC = 2; }
trait T { private const TC = 1; protected const TP = 2; }
enum E: int { private const EC = 1; case One = 1; }
"""

    @pytest.mark.parametrize("name, modifiers, exported", [
        ("A.PLAIN", [], True),
        ("A.OPEN", ["public"], True),
        ("A.GUARDED", ["protected"], False),
        ("A.SECRET", ["private"], False),
        ("A.FIN", ["final", "public"], True),
        ("A.FINPLAIN", ["final"], True),
        ("A.TYPED", ["private"], False),
        ("A.TYPEDPLAIN", [], True),
        ("A.MA", ["private"], False),
        ("A.MB", ["private"], False),
        ("I.IC", [], True),
        ("I.IPC", ["public"], True),
        ("T.TC", ["private"], False),
        ("T.TP", ["protected"], False),
        ("E.EC", ["private"], False),
    ])
    def test_constant_modifiers_and_exportedness(
        self, tmp_path: Path, name: str, modifiers: list[str], exported: bool,
    ) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "a.php").write_text(self._SRC)
        result = analyze_php(tmp_path)
        sym = next(s for s in result.symbols if s.name == name)
        assert sym.kind == "field"
        assert sym.modifiers == modifiers
        assert sym.is_exported is exported

    def test_constant_reads_modifiers_like_a_property(self, tmp_path: Path) -> None:
        """One reading for properties and constants: the same declaration
        modifiers give the same ``modifiers`` and ``is_exported``."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "p.php").write_text(
            "<?php\nclass P {\n"
            "    private const C1 = 1; private $p1 = 1;\n"
            "    protected const C2 = 1; protected $p2 = 1;\n"
            "    public const C3 = 1; public $p3 = 1;\n"
            "}\n"
        )
        result = analyze_php(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        for c, p in (("P.C1", "P.p1"), ("P.C2", "P.p2"), ("P.C3", "P.p3")):
            assert by_name[c].modifiers == by_name[p].modifiers
            assert by_name[c].is_exported is by_name[p].is_exported

    def test_anonymous_class_constant_keeps_its_visibility(self, tmp_path: Path) -> None:
        """An anonymous class has no type name, so its constant is emitted as a
        ``variable`` like a top-level one; it still carries its modifier, and a
        top-level constant (which takes none) stays public."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "m.php").write_text(
            "<?php\nconst TOP = 1;\n"
            "return new class {\n    private const HIDDEN = 1;\n"
            "    public function up(): int { return self::HIDDEN; }\n};\n"
        )
        result = analyze_php(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        assert by_name["HIDDEN"].kind == "variable"
        assert by_name["HIDDEN"].modifiers == ["private"]
        assert by_name["HIDDEN"].is_exported is False
        assert by_name["TOP"].modifiers == []
        assert by_name["TOP"].is_exported is True

    def _const_stable_id(self, root: Path, decl: str) -> str:
        from hypergumbo_lang_mainstream.php import analyze_php

        root.mkdir()
        (root / "C.php").write_text(f"<?php\nclass C {{\n    {decl} K = 1;\n}}\n")
        result = analyze_php(root)
        sym = next(s for s in result.symbols if s.name == "C.K")
        assert sym.stable_id is not None
        return sym.stable_id

    def test_stable_id_carries_non_public_visibility_only(self, tmp_path: Path) -> None:
        """``private`` and ``protected`` enter the stable_id's visibility slot;
        an unmodified constant, an explicit ``public`` one and a ``final`` one
        keep the empty slot every constant hashed before (PHP's default is
        public, so ``public`` adds no information and moving those ids would
        churn every public constant)."""
        ids = {
            decl: self._const_stable_id(tmp_path / f"r{i}", decl)
            for i, decl in enumerate((
                "const", "public const", "final const", "final public const",
                "private const", "protected const", "final protected const",
            ))
        }
        public_ids = {ids["const"], ids["public const"], ids["final const"],
                      ids["final public const"]}
        assert len(public_ids) == 1, ids
        assert ids["private const"] not in public_ids
        assert ids["protected const"] not in public_ids
        assert ids["private const"] != ids["protected const"]
        assert ids["final protected const"] == ids["protected const"]


class TestPhpBareMethodMagnetGate:
    """INV-fahub: a bare / receiver-typeless call is never bound to an arbitrary
    same-named def in an unrelated class.

    ADR-0064 settles it at the root: the analyzer binds nothing by name. A bare
    ``f()`` in PHP is a FUNCTION call (PHP has no implicit ``$this``), so its
    stub carries no ``enclosing_class``; a call on an untyped receiver carries
    no type and no enclosing class (it is not a call on ``$this``). Before,
    both were stamped ``enclosing_class`` for the inherited-calls walk, and a
    bare call was bound to a method of the enclosing class."""

    def _method_sym_id(self, result, qualified_name):
        for s in result.symbols:
            if s.kind == "method" and s.name == qualified_name:
                return s.id
        raise AssertionError(f"no method symbol {qualified_name}: "
                             f"{[s.name for s in result.symbols]}")

    def test_bare_function_call_does_not_bind_cross_class_method(
        self, tmp_path: Path,
    ) -> None:
        """Bare ``fetch()`` inside Controller is a function call: not bound to
        Repository.fetch, and reported with no enclosing class."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "app.php").write_text("""<?php
class Repository {
    public function fetch() {
        return 1;
    }
}
class Controller {
    public function index() {
        return fetch();
    }
}
?>""")
        result = analyze_php(tmp_path)

        repo_fetch_id = self._method_sym_id(result, "Repository.fetch")
        misbinds = [
            e for e in result.edges
            if e.edge_type == "calls" and e.is_resolved and e.dst == repo_fetch_id
        ]
        assert not misbinds, f"magnet misbind to Repository.fetch: {misbinds}"

        (stub,) = [e for e in result.edges if e.edge_type == "calls"]
        assert (stub.is_resolved, stub.meta["callee_name"]) == (False, "fetch")
        assert "enclosing_class" not in stub.meta

    def test_receiver_call_does_not_bind_weak_cross_class_method(
        self, tmp_path: Path,
    ) -> None:
        """``$unknown->process()`` with two holders of ``process``: reported
        with no type and no enclosing class (``$unknown`` is not ``$this``)."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "svc.php").write_text("""<?php
class ServiceA {
    public function process() {
        return 1;
    }
}
class ServiceB {
    public function process() {
        return 2;
    }
}
class Handler {
    public function run($unknown) {
        return $unknown->process();
    }
}
?>""")
        result = analyze_php(tmp_path)

        (stub,) = [e for e in result.edges if e.edge_type == "calls"]
        assert (stub.is_resolved, stub.meta["callee_name"], stub.meta["call_construct"]) == (
            False, "process", "method",
        )
        assert "enclosing_class" not in stub.meta
        assert "receiver_type_hint" not in stub.meta

    def test_bare_function_call_is_not_the_enclosing_class_method(
        self, tmp_path: Path,
    ) -> None:
        """``paint()`` written inside ``Widget`` calls a FUNCTION ``paint``:
        PHP has no implicit ``$this``. It used to be bound to ``Widget.paint``."""
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "same.php").write_text("""<?php
class Widget {
    public function paint() {
        return 1;
    }
    public function render() {
        return paint();
    }
}
?>""")
        result = analyze_php(tmp_path)

        (stub,) = [e for e in result.edges if e.edge_type == "calls"]
        assert (stub.is_resolved, stub.meta["callee_name"]) == (False, "paint")
        assert "enclosing_class" not in stub.meta

    def test_free_function_still_binds(self, tmp_path: Path) -> None:
        """A bare call to a free function binds, now in the inherited-calls
        linker through the file's table: the function of the caller's own
        (here the global) namespace, marked ``same_module``."""
        (tmp_path / "free.php").write_text("""<?php
function helper() {
    return 42;
}
class Controller {
    public function index() {
        return helper();
    }
}
?>""")
        out = tmp_path.parent / f"{tmp_path.name}-out.json"
        run_behavior_map(repo_root=tmp_path, out_path=out, include_sketch_precomputed=False)
        data = json.loads(out.read_text())
        nodes = {n["id"]: n for n in data["nodes"]}
        bound = [
            (nodes[e["src"]]["name"], nodes[e["dst"]]["name"], e["meta"]["resolved_by"])
            for e in data["edges"] if e["type"] == "calls" and e.get("is_resolved")
        ]
        assert bound == [("Controller.index", "helper", "same_module")]


class TestPhpTypeContainerEmission:
    """interface / trait / enum declarations are symbols (INV-tihim).

    All four of PHP's type containers are emitted, each with its own kind. An
    `interface` declared in the same file must not surface as an
    `external_symbol` (the boundary synthesizer's placeholder for a name with
    no in-tree definition), and members declared inside an interface or trait
    must be owner-qualified — `Shape.area`, not bare `area`. Otherwise PHP
    gets no interface->implementation `dispatches_to` edge, where the
    byte-equivalent Java gets one.
    """

    def test_interface_trait_enum_are_emitted_with_their_own_kinds(
        self, tmp_path: Path,
    ) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "s.php").write_text(
            "<?php\n"
            "interface Shape { public function area(); }\n"
            "trait Loggable { public function log() {} }\n"
            "enum Suit { case Hearts; }\n"
            "class Square implements Shape { public function area(){ return 1; } }\n",
        )
        by_name = {s.name: s for s in analyze_php(tmp_path).symbols}
        assert by_name["Shape"].kind == "interface"
        assert by_name["Loggable"].kind == "trait"
        assert by_name["Suit"].kind == "enum"
        assert by_name["Square"].kind == "class"

    def test_members_of_non_class_containers_are_owner_qualified(
        self, tmp_path: Path,
    ) -> None:
        """A bare member name cannot be matched against an implementor's.

        A bare member would leave PHP invisible to the shared dispatch linker
        even with the interface emitted: `area` has no owner, so no consumer
        can tell which type declares it.
        """
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "s.php").write_text(
            "<?php\n"
            "interface Shape { public function area(); }\n"
            "trait Loggable { public function log() {} }\n",
        )
        names = {s.name for s in analyze_php(tmp_path).symbols if s.kind == "method"}
        assert "Shape.area" in names, f"interface member not owner-qualified: {names}"
        assert "Loggable.log" in names, f"trait member not owner-qualified: {names}"

    def test_class_emission_is_unchanged(self, tmp_path: Path) -> None:
        """Class emission keeps its kind and modifiers — abstract classes especially.

        PHP is one of five languages that correctly records abstract-ness in
        `modifiers`, which the type-family predicate reads.
        """
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "s.php").write_text(
            "<?php\nabstract class Base { abstract public function area(); }\n",
        )
        by_name = {s.name: s for s in analyze_php(tmp_path).symbols}
        assert by_name["Base"].kind == "class"
        assert "abstract" in by_name["Base"].modifiers
        assert by_name["Base.area"].kind == "method"


class TestPhpTraitAndEnumCallers:
    """A trait or enum method is the caller of the calls in its body (WI-fonaz).

    The caller lookup's owner walk must recognise traits and enums, not just
    ``class_declaration``: otherwise no trait or enum method is ever the
    caller, ``$this->`` / ``static::`` / ``self::`` calls and ``new`` emit
    nothing, and a bare call is credited to the file.
    """

    def test_trait_and_enum_methods_own_their_calls(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.php import analyze_php

        (tmp_path / "a.php").write_text("""<?php
function helper() {}
class Widget {}
trait T {
    public function a() { $this->b(); static::c(); helper(); }
    public function b() {}
    public static function c() {}
    public function d() { return new Widget(); }
}
enum E2 {
    case X;
    public function m() { $this->n(); self::k(); }
    public function n() {}
    public static function k() {}
}
""")

        result = analyze_php(tmp_path)
        names = {s.id: s.name for s in result.symbols}
        # A bound edge names its target; a stub (``helper()``, ``new Widget``,
        # which the linkers bind, ADR-0064) names its callee as written.
        pairs = {
            (names.get(e.src), names.get(e.dst) or e.meta["callee_name"], e.edge_type)
            for e in result.edges if e.edge_type in ("calls", "instantiates")
        }

        for expected in (
            ("T.a", "T.b", "calls"), ("T.a", "T.c", "calls"),
            ("T.a", "helper", "calls"), ("T.d", "Widget", "instantiates"),
            ("E2.m", "E2.n", "calls"), ("E2.m", "E2.k", "calls"),
        ):
            assert expected in pairs, expected
        file_callers = {
            dst for src, dst, kind in pairs if kind == "calls" and src == "a.php"
        }
        assert "helper" not in file_callers


def test_a_bare_base_records_the_use_it_came_through(tmp_path: Path) -> None:
    """WI-pivap: ``class User extends Model`` under ``use ...\\Model`` records
    the qualified import, so the inheritance linker can check it."""
    from hypergumbo_lang_mainstream.php import analyze_php

    (tmp_path / "User.php").write_text(
        "<?php\nnamespace App;\nuse Illuminate\\Database\\Eloquent\\Model;\n"
        "class User extends Model {}\n"
    )
    user = next(s for s in analyze_php(tmp_path).symbols if s.name == "User")
    assert user.meta["base_class_imports"] == {
        "Model": "Illuminate\\Database\\Eloquent\\Model",
    }
