# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/scala.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/ruby.py
"""Declarations named from the wrong token (WI-zumob).

- Scala: a ``def`` with a symbolic name (``&&``, ``+``, ``::``) is named by
  the grammar's ``name`` field; the first ``identifier`` child is a
  parameter's or the body's (``A.this`` constructors, ``A.o``), and with a
  literal body there was none (no symbol).
- Ruby: ``class Foo :: Bar`` (spaces around ``::``) declares ``Foo::Bar``;
  tree-sitter-ruby reads the class ``Foo`` and a body opening with ``::Bar``.
"""
from pathlib import Path

from hypergumbo_lang_mainstream.ruby import analyze_ruby
from hypergumbo_lang_mainstream.scala import analyze_scala


class TestScalaSymbolicNames:
    SOURCE = """class A(val v: Int) {
  def &&(o: A): A = this
  def ||(other: A): A = this
  def +(that: A): Int = 1
  def ::(x: A): Boolean = true
  def plus(that: A): Int = 1
  def this(s: String) = this(1)
}
trait T { def <=(o: T): Boolean }
"""

    def _symbols(self, root: Path):
        (root / "a.scala").write_text(self.SOURCE)
        return analyze_scala(root).symbols

    def test_each_operator_def_is_a_method_by_its_name(self, tmp_path: Path) -> None:
        methods = {s.name: s for s in self._symbols(tmp_path) if s.kind == "method"}
        assert set(methods) == {"A.&&", "A.||", "A.+", "A.::", "A.plus", "T.<="}
        assert methods["A.&&"].qualified_name == "A.&&"
        assert len({s.stable_id for s in methods.values()}) == len(methods)

    def test_only_the_real_secondary_constructor_is_one(self, tmp_path: Path) -> None:
        # Control: ``def this(s: String)`` stays the one constructor.
        ctors = [s for s in self._symbols(tmp_path) if s.kind == "constructor"]
        assert [(s.name, s.signature) for s in ctors] == [("A.this", "(s: String)")]


class TestRubySpacedClassPath:
    SOURCE = """class Foo :: Bar
  def m; end
end
module Baz :: Qux :: Quux
  def self.k; end
end
class Foo::Baz
end
class Foo
  ::Bar
end
class Lone :: Path < Base
end
"""

    def _symbols(self, root: Path):
        (root / "b.rb").write_text(self.SOURCE)
        return analyze_ruby(root).symbols

    def test_spaced_path_is_the_declared_name(self, tmp_path: Path) -> None:
        by_name = {s.name: s for s in self._symbols(tmp_path)}
        assert by_name["Foo::Bar"].kind == "class"
        assert by_name["Foo::Bar#m"].qualified_name == "Foo::Bar::m"
        assert by_name["Baz::Qux::Quux"].kind == "module"
        assert "Baz::Qux::Quux.k" in by_name
        assert by_name["Lone::Path"].kind == "class"

    def test_compact_and_spaced_paths_hash_alike(self, tmp_path: Path) -> None:
        (tmp_path / "x").mkdir()
        (tmp_path / "y").mkdir()
        (tmp_path / "x" / "b.rb").write_text("class Foo :: Bar\nend\n")
        (tmp_path / "y" / "b.rb").write_text("class Foo::Bar\nend\n")
        spaced = analyze_ruby(tmp_path / "x").symbols
        compact = analyze_ruby(tmp_path / "y").symbols
        assert [s.stable_id for s in spaced] == [s.stable_id for s in compact]

    def test_a_constant_on_the_next_line_is_the_body(self, tmp_path: Path) -> None:
        # Control: ``class Foo`` then ``::Bar`` on its own line is the class
        # ``Foo`` referring to the top-level ``Bar``.
        classes = [s.name for s in self._symbols(tmp_path) if s.kind == "class"]
        assert classes.count("Foo") == 1
