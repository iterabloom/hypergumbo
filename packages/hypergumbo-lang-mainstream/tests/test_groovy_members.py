# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/groovy.py
"""Groovy members the grammar parses but the analyzer did not emit (WI-fanup).

Constructors and fields (a Groovy property, declared with no access modifier,
is a field too). Each test runs the real analyzer on source text and checks
the emitted symbols: reach first (the node is there), then the property, then
a control that must stay as it was.
"""
from pathlib import Path

from hypergumbo_lang_mainstream.groovy import analyze_groovy


def _symbols(root: Path, text: str, name: str = "A.groovy"):
    (root / name).write_text(text)
    return analyze_groovy(root)


def _by(result, kind: str) -> dict:
    return {s.name: s for s in result.symbols if s.kind == kind}


class TestGroovyConstructors:
    SOURCE = """package p
class A {
  int cnt = 0
  A(int x) { helper(x) }
  @Deprecated
  A(String s, int y) { }
  void helper(int v) { cnt = v }
}
"""
    SPOCK = """class ASpec {
  def "it works"() {
    expect: true
  }
  void m() {}
}
"""

    def test_each_constructor_is_a_symbol_with_its_signature(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, self.SOURCE)
        ctors = [s for s in result.symbols if s.kind == "constructor"]
        assert sorted(s.signature for s in ctors) == ["(String s, int y)", "(int x)"]
        assert {s.name for s in ctors} == {"A.A"}
        assert {s.qualified_name for s in ctors} == {"p.A.A"}
        # Overloads hash apart (the signature is a hash input).
        assert len({s.stable_id for s in ctors}) == 2
        assert all(s.stable_id for s in ctors)
        assert all(s.meta and s.meta.get("parameters") for s in ctors)
        annotated = next(s for s in ctors if s.signature == "(String s, int y)")
        assert [d["name"] for d in annotated.meta["decorators"]] == ["Deprecated"]

    def test_spock_string_named_method_is_no_constructor(self, tmp_path: Path) -> None:
        # Control: the grammar reads ``def "it works"()`` as a constructor
        # named ``def``; a constructor is named after its class.
        result = _symbols(tmp_path, self.SPOCK, "ASpec.groovy")
        assert "ASpec.m" in {s.name for s in result.symbols}
        assert not [s for s in result.symbols if s.kind == "constructor"]

    def test_a_constructor_is_the_caller_of_its_calls(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, self.SOURCE)
        ctor = next(s for s in result.symbols if s.kind == "constructor" and s.signature == "(int x)")
        helper = next(s for s in result.symbols if s.name == "A.helper")
        calls = [e for e in result.edges if e.edge_type == "calls" and e.dst == helper.id]
        assert [e.src for e in calls] == [ctor.id]


class TestGroovyFields:
    SOURCE = """package p
class A {
  String name
  private final List<String> xs = []
  static String S1, S2
  int[] arr
  int b[]
  void m() { int local = 1 }
}
interface I { int LIMIT = 3 }
"""

    def test_each_declarator_is_a_field(self, tmp_path: Path) -> None:
        fields = _by(_symbols(tmp_path, self.SOURCE), "field")
        assert set(fields) == {"A.name", "A.xs", "A.S1", "A.S2", "A.arr", "A.b", "I.LIMIT"}
        assert fields["A.xs"].signature == "List<String>"
        assert fields["A.b"].signature == "int[]"
        assert fields["A.name"].qualified_name == "p.A.name"
        assert fields["A.xs"].modifiers == ["private", "final"]
        assert len({s.stable_id for s in fields.values()}) == len(fields)

    def test_a_local_variable_is_no_field(self, tmp_path: Path) -> None:
        # Control: a method's local is not a member.
        result = _symbols(tmp_path, self.SOURCE)
        assert not [s for s in result.symbols if s.name.endswith("local")]

    def test_field_id_hashes_its_type_not_its_line(self, tmp_path: Path) -> None:
        def field(sub: str, text: str):
            (tmp_path / sub).mkdir()
            return _by(_symbols(tmp_path / sub, text), "field")["A.name"]
        one = field("1", "class A {\n  String name\n}\n")
        moved = field("2", "class A {\n\n\n  String name\n}\n")
        retyped = field("3", "class A {\n  Integer name\n}\n")
        assert one.stable_id == moved.stable_id
        assert one.stable_id != retyped.stable_id


class TestGroovyLocalClosures:
    """A closure bound to a local variable (WI-rivin) is a ``function``."""

    SOURCE = """class A {
  void f(int a) {
    def h = { -> g() }
    h()
  }
  void f(String b) {
    def h = { x -> x }
    h(1)
  }
  void h() {}
  void g() {
    h()
  }
  def field = { -> 1 }
}
"""

    def test_each_local_closure_is_a_function(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, self.SOURCE)
        closures = [s for s in result.symbols if s.kind == "function"]
        assert [(s.name, s.span.start_line) for s in closures] == [("h", 3), ("h", 7)]
        assert {s.qualified_name for s in closures} == {"A.h"}
        # The overloads' scopes keep the two apart: no tie.
        assert len({s.stable_id for s in closures}) == 2
        # Control: a field's closure is the field's.
        assert "A.field" in _by(result, "field")

    def test_a_bare_call_in_scope_calls_the_closure(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, self.SOURCE)
        by_line = {(s.name, s.span.start_line): s for s in result.symbols}
        calls = {(e.src, e.dst) for e in result.edges if e.edge_type == "calls"}
        f_int, f_str = by_line[("A.f", 2)], by_line[("A.f", 6)]
        h3, h7 = by_line[("h", 3)], by_line[("h", 7)]
        method_h, g = by_line[("A.h", 10)], by_line[("A.g", 11)]
        assert (f_int.id, h3.id) in calls
        assert (f_str.id, h7.id) in calls
        # The closure's own calls have it for caller.
        assert (h3.id, g.id) in calls
        # Control: out of the closure's scope, ``h()`` is the method.
        assert (g.id, method_h.id) in calls
        assert (g.id, h3.id) not in calls

    def test_closure_id_does_not_move_with_its_line(self, tmp_path: Path) -> None:
        def closure(sub: str, text: str):
            (tmp_path / sub).mkdir()
            return next(s for s in _symbols(tmp_path / sub, text).symbols if s.kind == "function")
        one = closure("1", "class A {\n  void f() {\n    def h = { -> 1 }\n  }\n}\n")
        two = closure("2", "class A {\n  void f() {\n\n    def h = { -> 1 }\n  }\n}\n")
        other = closure("3", "class A {\n  void f(int a) {\n    def h = { -> 1 }\n  }\n}\n")
        assert one.stable_id == two.stable_id
        assert one.stable_id != other.stable_id

    def test_a_closure_inside_a_closure_hashes_the_outer_local(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, """class A {
  void f() {
    def p = {
      def inner = { -> 1 }
    }
    def q = {
      def inner = { -> 1 }
    }
  }
}
""")
        inner = [s for s in result.symbols if s.name == "inner"]
        assert len(inner) == 2
        assert inner[0].stable_id != inner[1].stable_id


class TestGroovyTraits:
    """A trait (WI-fanup): parsed with ``trait`` spelled ``class``."""

    SOURCE = """package p
class A {
  int a() { return 1 }
}
abstract trait T {
  String tf
  int t() { return 1 }
  static class Inner {
    void i() {}
  }
}
class B {
  String s = "trait X {"
  int b() { return 2 }
}
"""

    def test_trait_members_and_nested_types(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, self.SOURCE)
        kinds = {s.name: s.kind for s in result.symbols}
        assert kinds["T"] == "trait"
        assert kinds["T.t"] == "method" and kinds["T.tf"] == "field"
        inner = next(s for s in result.symbols if s.name == "Inner")
        assert inner.qualified_name == "p.T.Inner"
        # The text is the file's: a trait's span, its keyword read from it.
        trait = next(s for s in result.symbols if s.name == "T")
        assert (trait.span.start_line, trait.span.end_line) == (5, 11)
        assert trait.modifiers == ["abstract"]

    def test_a_trait_in_a_string_is_no_trait(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, self.SOURCE)
        assert [s.name for s in result.symbols if s.kind == "trait"] == ["T"]
        assert {"A", "B"} <= {s.name for s in result.symbols if s.kind == "class"}
        assert "B.b" in {s.name for s in result.symbols}

    def test_trait_member_id_does_not_tie_with_a_class_member(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, "trait T {\n  int m() { return 1 }\n}\nclass C {\n  int m() { return 1 }\n}\n")
        methods = [s for s in result.symbols if s.kind == "method"]
        assert {s.name for s in methods} == {"T.m", "C.m"}
        assert len({s.stable_id for s in methods}) == 2


class TestGroovyRecords:
    """A Groovy 4 record (WI-fanup): a type, its components fields, its
    methods owned."""

    SOURCE = """package p
import a.b.Marker
@Deprecated
record R(int x, /* note */ String y) implements Marker {
  int rm() { return 1 }
}
record S(int x) {
  int rm() { return 1 }
}
class C {
  int rm() { return 1 }
}
"""

    def test_record_components_and_methods(self, tmp_path: Path) -> None:
        result = _symbols(tmp_path, self.SOURCE)
        records = _by(result, "record")
        assert set(records) == {"R", "S"}
        assert records["R"].qualified_name == "p.R"
        assert records["R"].meta["base_classes"] == ["Marker"]
        assert records["R"].meta["base_class_imports"] == {"Marker": "a.b.Marker"}
        assert [d["name"] for d in records["R"].meta["decorators"]] == ["Deprecated"]
        fields = _by(result, "field")
        assert set(fields) == {"R.x", "R.y", "S.x"}
        assert fields["R.y"].signature == "String"
        assert fields["R.x"].modifiers == ["private", "final"]
        methods = _by(result, "method")
        assert {"R.rm", "S.rm", "C.rm"} <= set(methods)
        assert methods["R.rm"].qualified_name == "p.R.rm"

    def test_two_records_methods_do_not_tie(self, tmp_path: Path) -> None:
        methods = [s for s in _symbols(tmp_path, self.SOURCE).symbols if s.kind == "method"]
        assert len({s.stable_id for s in methods}) == len(methods) == 3
