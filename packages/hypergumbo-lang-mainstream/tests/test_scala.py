# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Scala analyzer."""
import pytest
from pathlib import Path

from hypergumbo_core.analyze.base import find_child_by_type
from unittest.mock import patch, MagicMock
from hypergumbo_core.identity_schemes import SHAPE_ID_PREFIX

class TestFindScalaFiles:
    """Tests for Scala file discovery."""

    def test_finds_scala_files(self, tmp_path: Path) -> None:
        """Finds .scala files."""
        from hypergumbo_lang_mainstream.scala import find_scala_files

        (tmp_path / "Main.scala").write_text("object Main { def main(args: Array[String]): Unit = {} }")
        (tmp_path / "Utils.scala").write_text("class Utils {}")
        (tmp_path / "other.txt").write_text("not scala")

        files = list(find_scala_files(tmp_path))

        assert len(files) == 2
        assert all(f.suffix == ".scala" for f in files)

class TestScalaTreeSitterAvailability:
    """Tests for tree-sitter-scala availability checking."""

    def test_is_scala_tree_sitter_available_true(self) -> None:
        """Returns True when tree-sitter-scala is available."""
        from hypergumbo_lang_mainstream.scala import is_scala_tree_sitter_available

        with patch("importlib.util.find_spec") as mock_find:
            mock_find.return_value = object()
            assert is_scala_tree_sitter_available() is True

    def test_is_scala_tree_sitter_available_false(self) -> None:
        """Returns False when tree-sitter is not available."""
        from hypergumbo_lang_mainstream.scala import is_scala_tree_sitter_available

        with patch("importlib.util.find_spec") as mock_find:
            mock_find.return_value = None
            assert is_scala_tree_sitter_available() is False

    def test_is_scala_tree_sitter_available_no_scala(self) -> None:
        """Returns False when tree-sitter is available but scala grammar is not."""
        from hypergumbo_lang_mainstream.scala import is_scala_tree_sitter_available

        def mock_find_spec(name: str) -> object | None:
            if name == "tree_sitter":
                return object()
            return None

        with patch("importlib.util.find_spec", side_effect=mock_find_spec):
            assert is_scala_tree_sitter_available() is False

class TestAnalyzeScalaFallback:
    """Tests for fallback behavior when tree-sitter-scala unavailable."""

    def test_returns_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Returns skipped result when tree-sitter-scala unavailable."""
        from hypergumbo_lang_mainstream import scala as scala_module
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "test.scala").write_text("object Test {}")

        with patch.object(scala_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="scala analysis skipped"):
                result = analyze_scala(tmp_path)

        assert result.skipped is True
        assert "scala" in result.skip_reason

class TestScalaFunctionExtraction:
    """Tests for extracting Scala functions/methods."""

    def test_extracts_function(self, tmp_path: Path) -> None:
        """Extracts Scala function declarations."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Main.scala"
        scala_file.write_text("""
def main(args: Array[String]): Unit = {
    println("Hello, world!")
}

def helper(x: Int): Int = {
    x + 1
}
""")

        result = analyze_scala(tmp_path)

        assert result.run is not None
        assert result.run.files_analyzed == 1
        funcs = [s for s in result.symbols if s.kind == "function"]
        func_names = [s.name for s in funcs]
        assert "main" in func_names
        assert "helper" in func_names

class TestScalaSecondaryConstructor:
    """WI-rupum: Scala secondary constructors (``def this(args) = ...``)
    must be extracted as ``kind="constructor"`` with ``is_exported=True``
    so they don't surface as dead-code false positives.
    """

    def test_secondary_constructor_kind_and_exported(
        self, tmp_path: Path,
    ) -> None:
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Foo.scala"
        scala_file.write_text(
            "class Foo(val x: Int) {\n"
            "  def this() = this(0)\n"
            "  def this(s: String) = this(s.toInt)\n"
            "}\n",
        )
        result = analyze_scala(tmp_path)
        ctors = [s for s in result.symbols if s.kind == "constructor"]
        assert len(ctors) == 2
        for ctor in ctors:
            assert ctor.name == "Foo.this"
            assert ctor.is_exported is True

    def test_secondary_constructor_not_marked_method(
        self, tmp_path: Path,
    ) -> None:
        """The secondary constructor must NOT appear among method symbols."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Bar.scala"
        scala_file.write_text(
            "class Bar(val n: Int) {\n"
            "  def this() = this(0)\n"
            "  def helper(): Int = n + 1\n"
            "}\n",
        )
        result = analyze_scala(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method"]
        method_names = {m.name for m in methods}
        # helper is a method, but "this" is NOT.
        assert "Bar.helper" in method_names
        assert "Bar.this" not in method_names

    def test_top_level_this_not_constructor(self, tmp_path: Path) -> None:
        """A function named ``this`` at top level (no enclosing class) is
        not a secondary constructor and should stay kind='function'.
        Scala syntactically forbids this in practice, but the extractor
        must not treat any ``def this`` as a constructor when there's
        no enclosing type."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        # A top-level ``def this`` cannot be built directly: wrapping it in
        # an object to get a valid parse gives it an enclosing type, which
        # makes it a secondary constructor. So this checks that a plain
        # top-level function is unaffected and no constructor is emitted.
        scala_file = tmp_path / "Top.scala"
        scala_file.write_text(
            "def regular(): Int = 42\n",
        )
        result = analyze_scala(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function"]
        assert any(f.name == "regular" for f in funcs)
        # No constructor kind anywhere.
        ctors = [s for s in result.symbols if s.kind == "constructor"]
        assert ctors == []


class TestScalaClassExtraction:
    """Tests for extracting Scala classes."""

    def test_extracts_class(self, tmp_path: Path) -> None:
        """Extracts class declarations."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Models.scala"
        scala_file.write_text("""
class User(name: String) {
    def greet(): Unit = {
        println(s"Hello, $name!")
    }
}

class Point(x: Int, y: Int)
""")

        result = analyze_scala(tmp_path)

        classes = [s for s in result.symbols if s.kind == "class"]
        class_names = [s.name for s in classes]
        assert "User" in class_names
        assert "Point" in class_names

class TestScalaObjectExtraction:
    """Tests for extracting Scala objects."""

    def test_extracts_object(self, tmp_path: Path) -> None:
        """Extracts object declarations."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Singleton.scala"
        scala_file.write_text("""
object Database {
    def connect(): Unit = {
        println("Connecting...")
    }
}

object Config {
    val version = "1.0"
}
""")

        result = analyze_scala(tmp_path)

        objects = [s for s in result.symbols if s.kind == "object"]
        object_names = [s.name for s in objects]
        assert "Database" in object_names
        assert "Config" in object_names

class TestScalaTraitExtraction:
    """Tests for extracting Scala traits."""

    def test_extracts_trait(self, tmp_path: Path) -> None:
        """Extracts trait declarations."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Traits.scala"
        scala_file.write_text("""
trait Drawable {
    def draw(): Unit
}

trait Clickable {
    def onClick(): Unit
}
""")

        result = analyze_scala(tmp_path)

        traits = [s for s in result.symbols if s.kind == "trait"]
        trait_names = [s.name for s in traits]
        assert "Drawable" in trait_names
        assert "Clickable" in trait_names

class TestScalaFunctionCalls:
    """Tests for detecting function calls in Scala."""

    def test_detects_function_call(self, tmp_path: Path) -> None:
        """Detects calls to functions in same file."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Utils.scala"
        scala_file.write_text("""
def caller(): Unit = {
    helper()
}

def helper(): Unit = {
    println("helping")
}
""")

        result = analyze_scala(tmp_path)

        call_edges = [e for e in result.edges if e.edge_type == "calls"]
        assert len(call_edges) >= 1

    def test_detects_method_call_on_object(self, tmp_path: Path) -> None:
        """Detects obj.method() calls via field_expression.

        Scala method calls like svc.process() produce a field_expression
        AST node. The method name is the last identifier in the expression.
        """
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind it

        scala_file = tmp_path / "App.scala"
        scala_file.write_text("""
class Service {
  def process(): Unit = {}
}

class Controller(val svc: Service) {
  def doWork(): Unit = {
    svc.process()
  }
}
""")

        result = analyze_scala(tmp_path)

        do_work = next(
            (s for s in result.symbols if "doWork" in s.name), None
        )
        process = next(
            (s for s in result.symbols if "process" in s.name
             and "Service" in s.id), None
        )

        assert do_work is not None
        assert process is not None

        call_edge = next(
            (
                e
                for e in result.edges
                if e.src == do_work.id
                and e.dst == process.id
                and e.edge_type == "calls"
            ),
            None,
        )
        assert call_edge is not None, (
            f"Expected call edge from doWork to Service.process. "
            f"Edges: {[e for e in result.edges if e.edge_type == 'calls']}"
        )

class TestScalaLambdaCallAttribution:
    """Tests for call edge attribution inside lambda expressions.

    Scala uses lambdas heavily (foreach, map, filter). Calls inside these
    lambdas must be attributed to the enclosing named function.
    """

    def test_call_inside_foreach_lambda_attributed(self, tmp_path: Path) -> None:
        """Calls inside foreach lambda are attributed to enclosing function.

        When you have:
            def processItems(): Unit = {
                items.foreach { x => helper(x) }
            }

        The call to helper() should be attributed to processItems.
        """
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Test.scala"
        scala_file.write_text("""
object Test {
  def helper(x: Int): Unit = {
    println(x)
  }

  def processItems(): Unit = {
    val items = List(1, 2, 3)
    items.foreach { x =>
      helper(x)
    }
  }

  def main(args: Array[String]): Unit = {
    processItems()
  }
}
""")

        result = analyze_scala(tmp_path)

        # Find symbols
        process_func = next(
            (s for s in result.symbols if s.name == "Test.processItems"),
            None,
        )
        helper_func = next(
            (s for s in result.symbols if s.name == "Test.helper"),
            None,
        )

        assert process_func is not None, "processItems function should be found"
        assert helper_func is not None, "helper function should be found"

        # Find call edge from processItems to helper (inside lambda)
        call_edge = next(
            (
                e for e in result.edges
                if e.src == process_func.id
                and e.dst == helper_func.id
                and e.edge_type == "calls"
            ),
            None,
        )
        assert call_edge is not None, "Call to helper() inside foreach lambda should be attributed to processItems"

    def test_call_inside_map_lambda_attributed(self, tmp_path: Path) -> None:
        """Calls inside map lambda are attributed to enclosing function."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Test.scala"
        scala_file.write_text("""
object Test {
  def transform(x: Int): Int = x * 2

  def processData(): List[Int] = {
    val nums = List(1, 2, 3)
    nums.map(x => transform(x))
  }
}
""")

        result = analyze_scala(tmp_path)

        process_func = next(
            (s for s in result.symbols if s.name == "Test.processData"),
            None,
        )
        transform_func = next(
            (s for s in result.symbols if s.name == "Test.transform"),
            None,
        )

        assert process_func is not None
        assert transform_func is not None

        call_edge = next(
            (
                e for e in result.edges
                if e.src == process_func.id
                and e.dst == transform_func.id
            ),
            None,
        )
        assert call_edge is not None, "Call to transform() inside map lambda should be attributed to processData"

class TestScalaImports:
    """Tests for detecting Scala import statements."""

    def test_detects_import_statement(self, tmp_path: Path) -> None:
        """Detects import statements."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "Main.scala"
        scala_file.write_text("""
import scala.collection.mutable.ListBuffer
import java.io.File

object Main {
    def main(): Unit = {
        println("Hello")
    }
}
""")

        result = analyze_scala(tmp_path)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert len(import_edges) >= 1

class TestScalaEdgeCases:
    """Tests for edge cases and error handling."""

    def test_parser_load_failure(self, tmp_path: Path) -> None:
        """Raises error when parser loading fails (base class does not catch)."""
        from hypergumbo_lang_mainstream import scala as scala_module
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "test.scala").write_text("object Test {}")

        with patch.object(scala_module._analyzer, "_check_grammar_available", return_value=True):
            with patch.object(
                scala_module._analyzer, "_create_parser",
                side_effect=RuntimeError("Parser load failed"),
            ):
                with pytest.raises(RuntimeError, match="Parser load failed"):
                    analyze_scala(tmp_path)

    def test_file_with_no_symbols_is_skipped(self, tmp_path: Path) -> None:
        """Files with no extractable symbols are counted as skipped."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "empty.scala").write_text("// Just a comment\n")

        result = analyze_scala(tmp_path)

        assert result.run is not None

    def test_cross_file_function_call(self, tmp_path: Path) -> None:
        """Detects function calls across files."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Helper.scala").write_text("""
def greet(name: String): String = {
    s"Hello, $name"
}
""")

        (tmp_path / "Main.scala").write_text("""
def run(): Unit = {
    greet("world")
}
""")

        result = analyze_scala(tmp_path)

        assert result.run.files_analyzed >= 2

class TestScalaMethodExtraction:
    """Tests for extracting methods from classes."""

    def test_extracts_class_methods(self, tmp_path: Path) -> None:
        """Extracts methods defined inside classes."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        scala_file = tmp_path / "User.scala"
        scala_file.write_text("""
class User(val name: String) {
    def getName(): String = {
        name
    }

    def setName(newName: String): Unit = {
        // setter
    }
}
""")

        result = analyze_scala(tmp_path)

        methods = [s for s in result.symbols if s.kind == "method"]
        method_names = [s.name for s in methods]
        assert any("getName" in name for name in method_names)

class TestScalaFileReadErrors:
    """Tests for file read error handling.

    The base TreeSitterAnalyzer.analyze() method handles file read errors
    during Pass 1 by incrementing files_skipped.
    """

    def test_analyzer_handles_read_error_in_pass1(self, tmp_path: Path) -> None:
        """Analyzer skips files with read errors during Pass 1."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        # Create a valid file plus a file that will fail to read
        (tmp_path / "good.scala").write_text("object Good { def good(): Unit = {} }")
        bad_file = tmp_path / "bad.scala"
        bad_file.write_text("object Bad {}")

        original_read_bytes = Path.read_bytes

        def patched_read_bytes(self: Path) -> bytes:
            if self.name == "bad.scala":
                raise OSError("Read failed")
            return original_read_bytes(self)

        with patch.object(Path, "read_bytes", patched_read_bytes):
            result = analyze_scala(tmp_path)

        assert result.run is not None
        assert result.run.files_skipped >= 1

class TestImportHintsExtraction:
    """Tests for import hints extraction for disambiguation."""

    def test_extracts_simple_import(self, tmp_path: Path) -> None:
        """Extracts simple import using last component."""
        from hypergumbo_lang_mainstream.scala import (
            _extract_import_hints,
            is_scala_tree_sitter_available,
        )

        if not is_scala_tree_sitter_available():
            pytest.skip("tree-sitter-scala not available")

        import tree_sitter_scala
        import tree_sitter

        lang = tree_sitter.Language(tree_sitter_scala.language())
        parser = tree_sitter.Parser(lang)

        scala_file = tmp_path / "Main.scala"
        scala_file.write_text("""
import scala.collection.mutable.HashMap

object Main {
  def run(): Unit = {
    val map = new HashMap[String, Int]()
  }
}
""")

        source = scala_file.read_bytes()
        tree = parser.parse(source)

        hints = _extract_import_hints(tree, source)

        # Last component of import path should be the short name
        assert "HashMap" in hints
        assert hints["HashMap"] == "scala.collection.mutable.HashMap"

    def test_extracts_import_selectors(self, tmp_path: Path) -> None:
        """Extracts multiple imports from selector syntax."""
        from hypergumbo_lang_mainstream.scala import (
            _extract_import_hints,
            is_scala_tree_sitter_available,
        )

        if not is_scala_tree_sitter_available():
            pytest.skip("tree-sitter-scala not available")

        import tree_sitter_scala
        import tree_sitter

        lang = tree_sitter.Language(tree_sitter_scala.language())
        parser = tree_sitter.Parser(lang)

        scala_file = tmp_path / "Main.scala"
        scala_file.write_text("""
import scala.collection.mutable.{HashMap, ListBuffer}

object Main {
  def run(): Unit = {}
}
""")

        source = scala_file.read_bytes()
        tree = parser.parse(source)

        hints = _extract_import_hints(tree, source)

        # Both selected imports should be mapped
        assert "HashMap" in hints
        assert hints["HashMap"] == "scala.collection.mutable.HashMap"
        assert "ListBuffer" in hints
        assert hints["ListBuffer"] == "scala.collection.mutable.ListBuffer"

    def test_extracts_renamed_import(self, tmp_path: Path) -> None:
        """Extracts renamed import with alias."""
        from hypergumbo_lang_mainstream.scala import (
            _extract_import_hints,
            is_scala_tree_sitter_available,
        )

        if not is_scala_tree_sitter_available():
            pytest.skip("tree-sitter-scala not available")

        import tree_sitter_scala
        import tree_sitter

        lang = tree_sitter.Language(tree_sitter_scala.language())
        parser = tree_sitter.Parser(lang)

        scala_file = tmp_path / "Main.scala"
        scala_file.write_text("""
import scala.collection.mutable.{HashMap => MutableMap}

object Main {
  def run(): Unit = {
    val map = new MutableMap[String, Int]()
  }
}
""")

        source = scala_file.read_bytes()
        tree = parser.parse(source)

        hints = _extract_import_hints(tree, source)

        # Alias should map to the original full path
        assert "MutableMap" in hints
        assert hints["MutableMap"] == "scala.collection.mutable.HashMap"

class TestScalaHelperFunctions:
    """Tests for helper function edge cases."""

    def test_find_child_by_type_returns_none(self, tmp_path: Path) -> None:
        """_find_child_by_type returns None when no matching child."""
        from hypergumbo_lang_mainstream.scala import is_scala_tree_sitter_available

        if not is_scala_tree_sitter_available():
            pytest.skip("tree-sitter-scala not available")

        import tree_sitter_scala
        import tree_sitter

        lang = tree_sitter.Language(tree_sitter_scala.language())
        parser = tree_sitter.Parser(lang)

        source = b"// comment\n"
        tree = parser.parse(source)

        result = find_child_by_type(tree.root_node, "nonexistent_type")
        assert result is None

class TestScalaInheritanceEdges:
    """Tests for Scala base_classes metadata extraction.

    The inheritance linker creates edges from base_classes metadata.
    These tests verify that the Scala analyzer extracts base_classes correctly.
    """

    def test_class_extends_class_has_base_classes(self, tmp_path: Path) -> None:
        """Class extending another class has base_classes metadata."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Models.scala").write_text("""
class BaseModel {
    def save(): Unit = {}
}

class User extends BaseModel {
    def greet(): Unit = {}
}
""")
        result = analyze_scala(tmp_path)

        user_class = next(
            (s for s in result.symbols if s.name == "User" and s.kind == "class"),
            None,
        )
        assert user_class is not None
        assert user_class.meta is not None
        assert "base_classes" in user_class.meta
        assert "BaseModel" in user_class.meta["base_classes"]

    def test_class_with_trait_has_base_classes(self, tmp_path: Path) -> None:
        """Class with mixed-in traits has base_classes including traits."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Models.scala").write_text("""
trait Serializable {
    def toJson(): String
}

trait Comparable {
    def compare(): Int
}

class User extends Serializable with Comparable {
    def toJson(): String = "{}"
    def compare(): Int = 0
}
""")
        result = analyze_scala(tmp_path)

        user_class = next(
            (s for s in result.symbols if s.name == "User" and s.kind == "class"),
            None,
        )
        assert user_class is not None
        assert user_class.meta is not None
        assert "base_classes" in user_class.meta
        # Should include both Serializable (extends) and Comparable (with)
        assert "Serializable" in user_class.meta["base_classes"]
        assert "Comparable" in user_class.meta["base_classes"]

    def test_trait_extends_trait_has_base_classes(self, tmp_path: Path) -> None:
        """Trait extending another trait has base_classes."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Traits.scala").write_text("""
trait Entity {
    def id: String
}

trait Persistable extends Entity {
    def save(): Unit
}
""")
        result = analyze_scala(tmp_path)

        persistable_trait = next(
            (s for s in result.symbols if s.name == "Persistable" and s.kind == "trait"),
            None,
        )
        assert persistable_trait is not None
        assert persistable_trait.meta is not None
        assert "base_classes" in persistable_trait.meta
        assert "Entity" in persistable_trait.meta["base_classes"]

    def test_generic_base_class_strips_type_params(self, tmp_path: Path) -> None:
        """Generic base class has type params stripped in base_classes."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Repository.scala").write_text("""
class Repository[T] {
    def find(): T = ???
}

class UserRepository extends Repository[User] {
    def findByName(name: String): User = ???
}

class User
""")
        result = analyze_scala(tmp_path)

        user_repo = next(
            (s for s in result.symbols if s.name == "UserRepository" and s.kind == "class"),
            None,
        )
        assert user_repo is not None
        assert user_repo.meta is not None
        assert "base_classes" in user_repo.meta
        # Should be "Repository", not "Repository[User]"
        assert "Repository" in user_repo.meta["base_classes"]

    def test_class_without_extends_has_no_base_classes(self, tmp_path: Path) -> None:
        """Class without extends clause has no base_classes metadata."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Simple.scala").write_text("""
class SimpleClass {
    def method(): Unit = {}
}
""")
        result = analyze_scala(tmp_path)

        simple_class = next(
            (s for s in result.symbols if s.name == "SimpleClass" and s.kind == "class"),
            None,
        )
        assert simple_class is not None
        # No meta or no base_classes is fine
        if simple_class.meta:
            assert simple_class.meta.get("base_classes", []) == []

    def test_linker_creates_extends_edge(self, tmp_path: Path) -> None:
        """Inheritance linker creates extends edge from base_classes."""
        from hypergumbo_lang_mainstream.scala import analyze_scala
        from hypergumbo_core.linkers.inheritance import link_inheritance
        from hypergumbo_core.linkers.registry import LinkerContext

        (tmp_path / "Models.scala").write_text("""
class BaseModel {
    def save(): Unit = {}
}

class User extends BaseModel {
    def greet(): Unit = {}
}
""")
        result = analyze_scala(tmp_path)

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

class TestScalaSignatureExtraction:
    """Tests for Scala function signature extraction."""

    def test_basic_method_signature(self, tmp_path: Path) -> None:
        """Extracts signature from a basic method."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Calculator.scala").write_text("""
class Calculator {
    def add(x: Int, y: Int): Int = x + y
}
""")
        result = analyze_scala(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method" and "add" in s.name]
        assert len(methods) == 1
        assert methods[0].signature == "(x: Int, y: Int): Int"

    def test_unit_method_signature(self, tmp_path: Path) -> None:
        """Extracts signature from Unit method (omits Unit)."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Logger.scala").write_text("""
class Logger {
    def log(message: String): Unit = println(message)
}
""")
        result = analyze_scala(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method" and "log" in s.name]
        assert len(methods) == 1
        assert methods[0].signature == "(message: String)"

    def test_no_params_signature(self, tmp_path: Path) -> None:
        """Extracts signature from method with no parameters."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Counter.scala").write_text("""
class Counter {
    def getCount(): Int = 0
}
""")
        result = analyze_scala(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method" and "getCount" in s.name]
        assert len(methods) == 1
        assert methods[0].signature == "(): Int"

    def test_trait_abstract_method_signature(self, tmp_path: Path) -> None:
        """Extracts signature from abstract method in trait."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Drawable.scala").write_text("""
trait Drawable {
    def draw(): Unit
}
""")
        result = analyze_scala(tmp_path)
        methods = [s for s in result.symbols if s.kind == "method" and "draw" in s.name]
        assert len(methods) == 1
        assert methods[0].signature == "()"


class TestScalaVisibilityModifiers:
    """Tests for Scala visibility modifier extraction."""

    def test_method_visibility(self, tmp_path: Path) -> None:
        """Methods with access modifiers get them extracted."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Vis.scala").write_text("""
class Vis {
    private def privMethod(): Unit = {}
    protected def protMethod(): Int = 0
    def defaultMethod(): Unit = {}
}
""")
        result = analyze_scala(tmp_path)

        priv = next(s for s in result.symbols if "privMethod" in s.name)
        assert "private" in priv.modifiers

        prot = next(s for s in result.symbols if "protMethod" in s.name)
        assert "protected" in prot.modifiers

        default = next(s for s in result.symbols if "defaultMethod" in s.name)
        assert "private" not in default.modifiers
        assert "protected" not in default.modifiers

    def test_class_modifiers(self, tmp_path: Path) -> None:
        """Classes with modifiers get them extracted."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Classes.scala").write_text("""
abstract class AbsClass {}
sealed class SealedClass {}
case class CaseClass(x: Int)
""")
        result = analyze_scala(tmp_path)

        abs_cls = next(s for s in result.symbols if s.name == "AbsClass")
        assert "abstract" in abs_cls.modifiers

        sealed_cls = next(s for s in result.symbols if s.name == "SealedClass")
        assert "sealed" in sealed_cls.modifiers

        case_cls = next(s for s in result.symbols if s.name == "CaseClass")
        assert "case" in case_cls.modifiers


class TestNormalizeScalaSignature:
    """Tests for Scala signature normalization (spec §6 typed tier)."""

    def test_basic_method(self) -> None:
        from hypergumbo_lang_mainstream.scala import normalize_scala_signature
        assert normalize_scala_signature("(x: Int, y: Int): Int") == "(Int,Int)Int"

    def test_none(self) -> None:
        from hypergumbo_lang_mainstream.scala import normalize_scala_signature
        assert normalize_scala_signature(None) is None


class TestScalaDocstrings:
    """Tests for Scaladoc comment extraction via populate_docstrings_from_tree."""

    def test_scaladoc_block_comment_on_class(self, tmp_path: Path) -> None:
        """Extracts Scaladoc block comment preceding a class."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Foo.scala").write_text(
            "/** Represents a foo entity. */\n"
            "class Foo {\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        cls = next((s for s in result.symbols if s.name == "Foo"), None)
        assert cls is not None
        assert cls.docstring == "Represents a foo entity."

    def test_scaladoc_block_comment_on_method(self, tmp_path: Path) -> None:
        """Extracts Scaladoc block comment preceding a method."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Foo.scala").write_text(
            "class Foo {\n"
            "  /** Computes the sum. */\n"
            "  def add(x: Int, y: Int): Int = x + y\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        method = next((s for s in result.symbols if "add" in s.name), None)
        assert method is not None
        assert method.docstring == "Computes the sum."

    def test_line_comment_on_function(self, tmp_path: Path) -> None:
        """Extracts line comment preceding a function."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Foo.scala").write_text(
            "object Foo {\n"
            "  // Greets the user.\n"
            "  def greet(): String = \"hello\"\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        func = next((s for s in result.symbols if "greet" in s.name), None)
        assert func is not None
        assert func.docstring == "Greets the user."

    def test_no_comment_no_docstring(self, tmp_path: Path) -> None:
        """Symbol without preceding comment has no docstring."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Bar.scala").write_text(
            "class Bar {\n"
            "  def run(): Unit = {}\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        method = next((s for s in result.symbols if "run" in s.name), None)
        assert method is not None
        assert method.docstring is None


class TestScalaAnnotations:
    """Tests for Scala annotation extraction (INV-kobad)."""

    def test_class_annotation(self, tmp_path: Path) -> None:
        """Class with @Entity annotation should have meta.decorators."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Model.scala").write_text(
            "import javax.persistence.Entity\n"
            "\n"
            "@Entity\n"
            "class User {\n"
            "  def name(): String = \"\"\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        cls = next((s for s in result.symbols if s.name == "User"), None)
        assert cls is not None
        assert cls.meta is not None
        assert "decorators" in cls.meta
        decorators = cls.meta["decorators"]
        assert len(decorators) == 1
        assert decorators[0]["name"] == "Entity"

    def test_method_annotation_with_args(self, tmp_path: Path) -> None:
        """Method with @deprecated("old", "2.0") should capture arguments."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "App.scala").write_text(
            "object App {\n"
            '  @deprecated("use getAll", "2.0")\n'
            "  def getUsers(): Unit = {}\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        method = next((s for s in result.symbols if "getUsers" in s.name), None)
        assert method is not None
        assert method.meta is not None
        decorators = method.meta["decorators"]
        assert len(decorators) == 1
        assert decorators[0]["name"] == "deprecated"
        assert "use getAll" in decorators[0]["args"]
        assert "2.0" in decorators[0]["args"]

    def test_annotation_with_named_args(self, tmp_path: Path) -> None:
        """Annotation with named arguments should capture kwargs."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Model.scala").write_text(
            '@Table(name = "users")\n'
            "class User {\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        cls = next((s for s in result.symbols if s.name == "User"), None)
        assert cls is not None
        decorators = cls.meta["decorators"]
        assert len(decorators) == 1
        assert decorators[0]["name"] == "Table"
        assert decorators[0]["kwargs"]["name"] == "users"

    def test_annotation_with_identifier_arg(self, tmp_path: Path) -> None:
        """Annotation with identifier argument should capture it."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Model.scala").write_text(
            "@Scope(SINGLETON)\n"
            "class Service {\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        cls = next((s for s in result.symbols if s.name == "Service"), None)
        assert cls is not None
        decorators = cls.meta["decorators"]
        assert len(decorators) == 1
        assert "SINGLETON" in decorators[0]["args"]

    def test_no_annotation_no_decorators(self, tmp_path: Path) -> None:
        """Class without annotations should not have decorators in meta."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "App.scala").write_text(
            "class Plain {\n"
            "  def run(): Unit = {}\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        cls = next((s for s in result.symbols if s.name == "Plain"), None)
        assert cls is not None
        assert cls.meta is None or "decorators" not in (cls.meta or {})

    def test_class_with_annotation_and_base_class(self, tmp_path: Path) -> None:
        """Class with both annotation and extends should have both in meta."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Model.scala").write_text(
            "@Entity\n"
            "class Admin extends User {\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        cls = next((s for s in result.symbols if s.name == "Admin"), None)
        assert cls is not None
        assert cls.meta is not None
        assert "decorators" in cls.meta
        assert "base_classes" in cls.meta


class TestScalaParamTypeInference:
    """Tests for Scala parameter type inference (INV-kobad item 4).

    When a function declares typed parameters (e.g. ``def process(client: Client)``),
    calls like ``client.send()`` should resolve to ``Client.send`` even when
    multiple classes define ``send``.
    """

    def test_param_type_disambiguates_method_call(self, tmp_path: Path) -> None:
        """Type info from parameter resolves ambiguous method name."""
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind it

        (tmp_path / "App.scala").write_text(
            "class Client {\n"
            "  def send(): Unit = {}\n"
            "}\n"
            "\n"
            "class Server {\n"
            "  def send(): Unit = {}\n"
            "}\n"
            "\n"
            "object Service {\n"
            "  def process(client: Client): Unit = {\n"
            "    client.send()\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        call_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and "process" in e.src and "send" in e.dst and e.is_resolved
        ]
        assert len(call_edges) == 1
        # Should resolve to Client.send, not Server.send
        assert "Client" in call_edges[0].dst

    def test_param_type_resolves_cross_file(self, tmp_path: Path) -> None:
        """Type info resolves method call across files via resolver."""
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind it

        (tmp_path / "Client.scala").write_text(
            "class Client {\n"
            "  def send(): Unit = {}\n"
            "}\n"
        )
        (tmp_path / "Service.scala").write_text(
            "object Service {\n"
            "  def process(client: Client): Unit = {\n"
            "    client.send()\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        call_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and "process" in e.src and "send" in e.dst and e.is_resolved
        ]
        assert len(call_edges) == 1
        assert "Client" in call_edges[0].dst

    def test_constructor_type_disambiguates_method_call(self, tmp_path: Path) -> None:
        """Type info from val assignment resolves ambiguous method name."""
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind it

        (tmp_path / "App.scala").write_text(
            "class UserRepository {\n"
            "  def findAll(): Unit = {}\n"
            "}\n"
            "\n"
            "class OrderRepository {\n"
            "  def findAll(): Unit = {}\n"
            "}\n"
            "\n"
            "object Main {\n"
            "  def run(): Unit = {\n"
            "    val repo = new UserRepository()\n"
            "    repo.findAll()\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        call_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and "run" in e.src and "findAll" in e.dst
            and e.is_resolved
        ]
        assert len(call_edges) == 1
        # Should resolve to UserRepository.findAll, not OrderRepository.findAll
        assert "UserRepository" in call_edges[0].dst


class TestScalaFunctionReferences:
    """Tests for Scala eta-expansion function references (INV-dinur).

    ``transform _`` (eta-expansion) converts a method to a function value
    and should produce a "references" edge.
    """

    def test_eta_expansion_reference(self, tmp_path: Path) -> None:
        """``val f = transform _`` should create a references edge."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "App.scala").write_text(
            "object App {\n"
            "  def transform(x: Int): Int = x * 2\n"
            "  def run(): Unit = {\n"
            "    val f = transform _\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        ref_edges = [
            e for e in result.edges
            if e.edge_type == "references" and "run" in e.src and "transform" in e.dst
        ]
        assert len(ref_edges) == 1
        assert ref_edges[0].evidence_type == "eta_expansion"

    def test_no_reference_for_unknown_function(self, tmp_path: Path) -> None:
        """Eta-expansion of unknown function should not create edge."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "App.scala").write_text(
            "object App {\n"
            "  def run(): Unit = {\n"
            "    val f = unknown _\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        ref_edges = [e for e in result.edges if e.edge_type == "references"]
        assert len(ref_edges) == 0


class TestScalaShapeId:
    """Tests for shape_id auto-wiring via node_for_symbol (spec §6 shape_id)."""

    def test_function_has_shape_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Example.scala").write_text(
            "object Example {\n  def greet(): Unit = println(\"hi\")\n}\n"
        )
        result = analyze_scala(tmp_path)
        func = next(s for s in result.symbols if s.kind in ("function", "method"))
        assert func.shape_id is not None
        assert func.shape_id.startswith(SHAPE_ID_PREFIX)

    def test_class_has_shape_id(self, tmp_path: Path) -> None:
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Example.scala").write_text(
            "class Foo {\n  def bar(): Int = 42\n}\n"
        )
        result = analyze_scala(tmp_path)
        cls = next(s for s in result.symbols if s.kind == "class")
        assert cls.shape_id is not None
        assert cls.shape_id.startswith(SHAPE_ID_PREFIX)


class TestScalaShortNameConfidencePenalty:
    """Tests for confidence penalty on single/two-letter callee names.

    Scala FP code idiomatically uses single-letter names (f, g, x, n) for
    lambda parameters and local defs. When these names match global symbols
    via suffix matching, the resulting edges are almost always false positives.
    The analyzer applies a confidence penalty to make these easily filterable.
    """

    def test_penalty_function_single_letter(self) -> None:
        """Single-letter names get heavy penalty (0.15x)."""
        from hypergumbo_lang_mainstream.scala import _short_name_penalty

        assert _short_name_penalty("f") == 0.15
        assert _short_name_penalty("g") == 0.15
        assert _short_name_penalty("x") == 0.15
        assert _short_name_penalty("n") == 0.15

    def test_penalty_function_two_letter(self) -> None:
        """Two-letter names get moderate penalty (0.50x)."""
        from hypergumbo_lang_mainstream.scala import _short_name_penalty

        assert _short_name_penalty("fn") == 0.50
        assert _short_name_penalty("xs") == 0.50

    def test_penalty_function_normal_names(self) -> None:
        """Names with 3+ characters get no penalty (1.0x)."""
        from hypergumbo_lang_mainstream.scala import _short_name_penalty

        assert _short_name_penalty("map") == 1.0
        assert _short_name_penalty("helper") == 1.0
        assert _short_name_penalty("processItems") == 1.0

    def test_penalty_function_empty_string(self) -> None:
        """Empty string gets heavy penalty."""
        from hypergumbo_lang_mainstream.scala import _short_name_penalty

        assert _short_name_penalty("") == 0.15

    def test_single_letter_call_gets_low_confidence(self, tmp_path: Path) -> None:
        """A call to `f()` where `f` resolves to a global symbol gets low confidence."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        # File A defines a method named `f`
        (tmp_path / "Target.scala").write_text("""
object Target {
  def f(): Int = 42
}
""")
        # File B calls `f` (likely a lambda param, not Target.f)
        (tmp_path / "Caller.scala").write_text("""
object Caller {
  def process(items: List[Int]): List[Int] = {
    items.map(f)
  }
}
""")

        result = analyze_scala(tmp_path)

        # Find call edges to Target.f
        target_f = next(
            (s for s in result.symbols if "Target" in s.id and s.name == "f"), None,
        )
        if target_f:
            f_edges = [
                e for e in result.edges
                if e.edge_type == "calls" and e.dst == target_f.id
            ]
            for edge in f_edges:
                assert edge.confidence < 0.20, (
                    f"Single-letter name 'f' should have confidence < 0.20, "
                    f"got {edge.confidence}"
                )

    def test_two_letter_call_gets_moderate_penalty(self, tmp_path: Path) -> None:
        """A call to `fn()` where `fn` resolves to a global symbol gets moderate penalty."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Target.scala").write_text("""
object Target {
  def fn(): Int = 42
}
""")
        (tmp_path / "Caller.scala").write_text("""
object Caller {
  def process(items: List[Int]): List[Int] = {
    items.map(fn)
  }
}
""")

        result = analyze_scala(tmp_path)

        target_fn = next(
            (s for s in result.symbols if "Target" in s.id and s.name == "fn"), None,
        )
        if target_fn:
            fn_edges = [
                e for e in result.edges
                if e.edge_type == "calls" and e.dst == target_fn.id
            ]
            for edge in fn_edges:
                assert edge.confidence < 0.50, (
                    f"Two-letter name 'fn' should have confidence < 0.50, "
                    f"got {edge.confidence}"
                )
                assert edge.confidence > 0.10, (
                    f"Two-letter name 'fn' should have confidence > 0.10, "
                    f"got {edge.confidence}"
                )

    def test_normal_name_call_gets_standard_confidence(self, tmp_path: Path) -> None:
        """A call to `helper()` gets standard confidence (no penalty)."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "Utils.scala").write_text("""
def caller(): Unit = {
    helper()
}

def helper(): Unit = {
    println("helping")
}
""")

        result = analyze_scala(tmp_path)

        helper_sym = next(
            (s for s in result.symbols if s.name == "helper"), None,
        )
        assert helper_sym is not None

        call_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and e.dst == helper_sym.id
        ]
        assert len(call_edges) >= 1
        # Normal names should get standard confidence (>= 0.5)
        for edge in call_edges:
            assert edge.confidence >= 0.50, (
                f"Normal name 'helper' should have confidence >= 0.50, "
                f"got {edge.confidence}"
            )


class TestScalaCyclomaticComplexity:
    """INV-loguk slice C: callable Scala symbols carry non-null CC + LOC.
    Real-grammar verification of the scala BRANCH_NODE_TYPES entry
    (if/for/while/do_while_expression + case_clause)."""

    def test_branchy_method_has_cc_and_loc(self, tmp_path) -> None:
        from hypergumbo_lang_mainstream.scala import analyze_scala
        (tmp_path / "F.scala").write_text("""object Demo {
  def classify(n: Int): String = {
    if (n < 0) "neg"
    else if (n == 0) "zero"
    else {
      for (i <- 0 until n) { println(i) }
      while (n > 100) { println(n) }
      n match {
        case 1 => "one"
        case 2 => "two"
        case _ => "many"
      }
    }
  }
}
""")
        result = analyze_scala(tmp_path)
        fn = next(s for s in result.symbols if s.name == "Demo.classify")
        # base 1 + 2 if_expression + for + while + 3 case_clause = 8
        assert fn.cyclomatic_complexity == 8
        assert fn.line_span is not None and fn.line_span >= 4

    def test_straight_line_method_cc_is_one(self, tmp_path) -> None:
        from hypergumbo_lang_mainstream.scala import analyze_scala
        (tmp_path / "G.scala").write_text("object G { def plain(x: Int): Int = x + 1 }\n")
        result = analyze_scala(tmp_path)
        fn = next(s for s in result.symbols if s.name == "G.plain")
        assert fn.cyclomatic_complexity == 1
        assert fn.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_mainstream.scala import analyze_scala
        (tmp_path / "M.scala").write_text("""class Box {
  def get(x: Int): Int = if (x > 0) x else 0
}
trait Shape { def area(): Double }
""")
        result = analyze_scala(tmp_path)
        callable_kinds = ("function", "method", "constructor")
        callables = [s for s in result.symbols if s.kind in callable_kinds]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in callable_kinds:
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestScalaInvFahubReceiverGating:
    """INV-fahub (WI-bihit): an unresolvable-receiver call MUST emit an honest
    unresolved external edge, not a high-confidence ``calls`` edge to an
    arbitrary same-named internal def (the Scala ``copy``/``setTo`` @0.68 funnel).

    Mirrors the Python receiver-gating (py.py) + the shared ``inherited_calls``
    linker contract (INV-nilud): the analyzer SUPPRESSES the misbind and stamps
    ``receiver_type_hint`` when the receiver's type is known; the linker recovers
    the resolved edge (Site-2 Step-1). Recall recovery here also threads
    annotation-typed vals (``val x: Foo = f()``) into the receiver type map."""

    def test_untyped_receiver_does_not_misbind(self, tmp_path: Path) -> None:
        """``rec.copy()`` with an untyped receiver must NOT bind to an arbitrary
        same-named ``Record.copy``."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "models.scala").write_text(
            "class Record {\n  def copy(): Record = this\n}\n"
        )
        (tmp_path / "svc.scala").write_text(
            "object Service {\n"
            "  def run(): Unit = {\n"
            "    val rec = fetchRecord()\n"
            "    rec.copy()\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        record_copy = next(
            s for s in result.symbols
            if s.name == "Record.copy" and s.kind == "method"
        )
        misbinds = [
            e for e in result.edges
            if e.edge_type == "calls" and e.dst == record_copy.id and "run" in e.src
        ]
        assert misbinds == [], f"unresolvable receiver misbound copy(): {misbinds}"

    def test_untyped_receiver_emits_canonical_unresolved_method_edge(
        self, tmp_path: Path
    ) -> None:
        """The suppressed call emits the py.py-canonical shape: is_resolved=False,
        dst ``scala:external:...:unresolved``, meta ``call_construct=method``, and NO
        ``receiver_type_hint`` (untyped). Since ADR-0064 every Scala stub is the
        shared ``make_unresolved_edge``'s: evidence ``ast_call_direct`` (0.50)."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "models.scala").write_text(
            "class Record {\n  def copy(): Record = this\n}\n"
        )
        (tmp_path / "svc.scala").write_text(
            "object Service {\n"
            "  def run(): Unit = {\n"
            "    val rec = fetchRecord()\n"
            "    rec.copy()\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        copy_edges = [
            e for e in result.edges
            if e.edge_type == "calls" and "run" in e.src
            and e.dst.endswith(":copy:unresolved")
        ]
        assert len(copy_edges) == 1, [
            e.dst for e in result.edges if "run" in e.src
        ]
        e = copy_edges[0]
        assert e.is_resolved is False
        assert "external" in e.dst
        assert e.evidence_type == "ast_call_direct"
        assert abs(e.confidence - 0.50) < 1e-9, e.confidence
        assert (e.meta or {}).get("call_construct") == "method"
        assert "receiver_type_hint" not in (e.meta or {})

    def test_annotated_val_receiver_resolves(self, tmp_path: Path) -> None:
        """Recall recovery: a receiver typed by annotation (``val f: Foo = …``)
        resolves — the annotated-val type is threaded into the receiver map."""
        from _scala_linked import analyze_and_link as analyze_scala  # ADR-0064: the linkers bind it

        (tmp_path / "App.scala").write_text(
            "class Foo {\n  def bar(): Unit = {}\n}\n"
            "object Service {\n"
            "  def use(): Unit = {\n"
            "    val f: Foo = makeFoo()\n"
            "    f.bar()\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        resolved = [
            e for e in result.edges
            if e.edge_type == "calls" and "use" in e.src
            and "bar" in e.dst and e.is_resolved
        ]
        assert len(resolved) == 1, [
            (e.dst, e.is_resolved) for e in result.edges
            if "use" in e.src and "bar" in e.dst
        ]
        assert "Foo" in resolved[0].dst

    def test_typed_unresolvable_receiver_stamps_hint(self, tmp_path: Path) -> None:
        """A receiver whose type IS known but whose method isn't found in-file
        emits unresolved WITH ``receiver_type_hint`` so the shared linker can
        recover it (Site-2 Step-1)."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "svc.scala").write_text(
            "object Service {\n"
            "  def go(x: UnknownType): Unit = {\n"
            "    x.doThing()\n"
            "  }\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        hinted = [
            e for e in result.edges
            if e.edge_type == "calls" and "go" in e.src
            and e.dst.endswith(":doThing:unresolved")
        ]
        assert len(hinted) == 1, [e.dst for e in result.edges if "go" in e.src]
        assert hinted[0].is_resolved is False
        assert (hinted[0].meta or {}).get("receiver_type_hint") == "UnknownType"

    def test_bare_call_suffix_matched_to_unrelated_method_does_not_misbind(
        self, tmp_path: Path
    ) -> None:
        """A BARE call — implicit-``this`` (case-class ``.copy()``) or a
        chained-receiver call whose receiver was dropped — whose ONLY resolver
        match is a *suffix* match to an unrelated class's ``method`` MUST NOT bind
        ``is_resolved=True``. A class-member method needs a receiver/scope; a
        bare suffix match is a magnet that pulls same-named calls from many
        files onto one arbitrary method (here ``FileCopyTask.copy``). It must be
        withheld → honest unresolved edge (INV-nogof withhold-not-pick-first)."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "task.scala").write_text(
            "class FileCopyTask {\n  def copy(src: String): String = src\n}\n"
        )
        (tmp_path / "env.scala").write_text(
            "case class InputEnv(env: Int) {\n"
            "  def addEnv(): InputEnv = copy(env = 1)\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        task_copy = next(
            s for s in result.symbols
            if s.name == "FileCopyTask.copy" and s.kind == "method"
        )
        misbinds = [
            e for e in result.edges
            if e.edge_type == "calls" and e.dst == task_copy.id
            and "addEnv" in e.src and e.is_resolved
        ]
        assert misbinds == [], (
            f"bare copy() suffix-misbound to FileCopyTask.copy: {misbinds}"
        )
        # The withheld edge carries the enclosing class so the Site-1 MRO walker
        # can recover it iff ``copy`` is actually inherited by ``InputEnv``.
        deferred = [
            e for e in result.edges
            if e.edge_type == "calls" and "addEnv" in e.src
            and e.dst.endswith(":copy:unresolved")
        ]
        assert len(deferred) == 1, [e.dst for e in result.edges if "addEnv" in e.src]
        assert (deferred[0].meta or {}).get("enclosing_class") == "InputEnv"

    def test_bare_cross_class_same_file_method_deferred_stamps_enclosing_class(
        self, tmp_path: Path
    ) -> None:
        """A bare call to a DIFFERENT same-file class's method (not implicit
        ``this``) is deferred to the inherited_calls Site-1 walker with an
        ``enclosing_class`` hint — NOT bound directly to the unrelated method
        through the same-file ``local_symbols`` table. This is the same-file
        half of the bare-call funnel; the suffix-match test above covers the
        cross-file half."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "m.scala").write_text(
            "class Helper {\n  def build(x: Int): Int = x\n}\n"
            "class Worker {\n  def go(): Int = build(1)\n}\n"
        )
        result = analyze_scala(tmp_path)
        helper_build = next(
            s for s in result.symbols
            if s.name == "Helper.build" and s.kind == "method"
        )
        misbinds = [
            e for e in result.edges
            if e.edge_type == "calls" and e.dst == helper_build.id
            and "go" in e.src and e.is_resolved
        ]
        assert misbinds == [], f"cross-class bare call misbound: {misbinds}"
        deferred = [
            e for e in result.edges
            if e.edge_type == "calls" and "go" in e.src
            and e.dst.endswith(":build:unresolved")
        ]
        assert len(deferred) == 1, [e.dst for e in result.edges if "go" in e.src]
        assert deferred[0].is_resolved is False
        assert (deferred[0].meta or {}).get("enclosing_class") == "Worker"

    def test_bare_implicit_this_same_class_resolves_directly(
        self, tmp_path: Path
    ) -> None:
        """Recall guard: a bare implicit-``this`` call to a method of the SAME
        enclosing class still resolves directly (``_owner == enclosing_type``)."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "c.scala").write_text(
            "class Calc {\n"
            "  def total(): Int = helper()\n"
            "  def helper(): Int = 41\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        calc_helper = next(
            s for s in result.symbols
            if s.name == "Calc.helper" and s.kind == "method"
        )
        resolved = [
            e for e in result.edges
            if e.edge_type == "calls" and e.dst == calc_helper.id
            and "total" in e.src and e.is_resolved
        ]
        assert len(resolved) == 1, [
            (e.dst, e.is_resolved) for e in result.edges if "total" in e.src
        ]

    def test_bare_call_exact_free_function_still_resolves(
        self, tmp_path: Path
    ) -> None:
        """Recall guard: the suffix-to-method gate is narrow. A bare call whose
        target is a genuine same-file free/object def (exact match, not a
        cross-class suffix magnet) still resolves."""
        from hypergumbo_lang_mainstream.scala import analyze_scala

        (tmp_path / "app.scala").write_text(
            "object App {\n"
            "  def helper(x: Int): Int = x + 1\n"
            "  def run(): Int = helper(41)\n"
            "}\n"
        )
        result = analyze_scala(tmp_path)
        helper = next(
            s for s in result.symbols if s.name.endswith("helper")
        )
        resolved = [
            e for e in result.edges
            if e.edge_type == "calls" and e.dst == helper.id
            and "run" in e.src and e.is_resolved
        ]
        assert len(resolved) == 1, [
            (e.dst, e.is_resolved) for e in result.edges if "run" in e.src
        ]
