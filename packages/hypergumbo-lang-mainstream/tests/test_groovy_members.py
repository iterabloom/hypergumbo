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
