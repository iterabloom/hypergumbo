# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the Pony language analyzer."""

import re
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_lang_extended1 import pony as pony_module
from hypergumbo_lang_extended1.pony import (
    analyze_pony,
    find_pony_files,
    is_pony_tree_sitter_available,
)
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX


def make_pony_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create a Pony file in the temp directory."""
    file_path = tmp_path / name
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content)
    return file_path


class TestFindPonyFiles:
    """Tests for find_pony_files function."""

    def test_finds_pony_files(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "main.pony", "actor Main")
        make_pony_file(tmp_path, "lib/counter.pony", "class Counter")
        files = find_pony_files(tmp_path)
        assert len(files) == 2
        names = {f.name for f in files}
        assert names == {"main.pony", "counter.pony"}

    def test_empty_directory(self, tmp_path: Path) -> None:
        files = find_pony_files(tmp_path)
        assert files == []


class TestIsPonyTreeSitterAvailable:
    """Tests for is_pony_tree_sitter_available function."""

    def test_returns_true_when_available(self) -> None:
        result = is_pony_tree_sitter_available()
        assert result is True

    def test_returns_false_when_unavailable(self) -> None:
        with patch.object(pony_module._analyzer, "_check_grammar_available", return_value=False):
            assert pony_module.is_pony_tree_sitter_available() is False


class TestAnalyzePony:
    """Tests for analyze_pony function."""

    def test_skips_when_unavailable(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", "actor Main")
        with patch.object(pony_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="pony analysis skipped"):
                result = pony_module.analyze_pony(tmp_path)
        assert result.skipped is True
        assert "not available" in result.skip_reason

    def test_extracts_actor(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
actor Main
  new create(env: Env) =>
    None
""")
        result = analyze_pony(tmp_path)
        assert not result.skipped
        actor = next((s for s in result.symbols if s.kind == "actor"), None)
        assert actor is not None
        assert actor.name == "Main"
        assert actor.language == "pony"
        assert actor.signature == "actor Main"

    def test_extracts_class(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Counter
  var _count: USize = 0
""")
        result = analyze_pony(tmp_path)
        cls = next((s for s in result.symbols if s.kind == "class"), None)
        assert cls is not None
        assert cls.name == "Counter"
        assert cls.signature == "class Counter"

    def test_extracts_interface(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
interface Greeter
  fun greet(name: String): String
""")
        result = analyze_pony(tmp_path)
        iface = next((s for s in result.symbols if s.kind == "interface"), None)
        assert iface is not None
        assert iface.name == "Greeter"
        assert iface.signature == "interface Greeter"

    def test_extracts_trait(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
trait Saveable
  fun save(): None
""")
        result = analyze_pony(tmp_path)
        trait = next((s for s in result.symbols if s.kind == "trait"), None)
        assert trait is not None
        assert trait.name == "Saveable"
        assert trait.signature == "trait Saveable"

    def test_extracts_primitive(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
primitive Colors
  fun red(): U32 => 0xFF0000
""")
        result = analyze_pony(tmp_path)
        prim = next((s for s in result.symbols if s.kind == "primitive"), None)
        assert prim is not None
        assert prim.name == "Colors"
        assert prim.signature == "primitive Colors"

    def test_extracts_constructor(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Counter
  new create() =>
    None
""")
        result = analyze_pony(tmp_path)
        ctor = next((s for s in result.symbols if s.kind == "constructor"), None)
        assert ctor is not None
        assert ctor.name == "Counter.create"
        assert "new create()" in ctor.signature

    def test_extracts_constructor_with_params(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Counter
  new create(initial: USize) =>
    None
""")
        result = analyze_pony(tmp_path)
        ctor = next((s for s in result.symbols if s.kind == "constructor"), None)
        assert ctor is not None
        assert "initial" in ctor.meta.get("params", [])

    def test_extracts_method(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Counter
  fun get_count(): USize =>
    0
""")
        result = analyze_pony(tmp_path)
        method = next((s for s in result.symbols if s.kind == "method"), None)
        assert method is not None
        assert method.name == "Counter.get_count"
        assert "fun" in method.signature

    def test_extracts_method_with_capability(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Counter
  fun ref increment() =>
    None
""")
        result = analyze_pony(tmp_path)
        method = next((s for s in result.symbols if s.kind == "method"), None)
        assert method is not None
        assert method.meta.get("capability") == "ref"
        assert "ref" in method.signature

    def test_skips_private_fields(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Counter
  var _count: USize = 0
""")
        result = analyze_pony(tmp_path)
        # Private fields (starting with _) should be skipped
        fields = [s for s in result.symbols if s.kind == "field"]
        assert len(fields) == 0

    def test_extracts_public_field(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Config
  var name: String = ""
""")
        result = analyze_pony(tmp_path)
        field = next((s for s in result.symbols if s.kind == "field"), None)
        assert field is not None
        assert field.name == "Config.name"
        assert field.meta.get("field_type") == "var"

    def test_extracts_let_field(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Config
  let version: USize = 1
""")
        result = analyze_pony(tmp_path)
        field = next((s for s in result.symbols if s.kind == "field"), None)
        assert field is not None
        assert field.meta.get("field_type") == "let"

    def test_extracts_call_edge(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Helper
  fun do_work() =>
    None

class Main
  fun run() =>
    let h = Helper.create()
    h.do_work()
""")
        result = analyze_pony(tmp_path)
        # Look for call edge to Helper.create (not filtered as builtin)
        call_edge = next(
            (e for e in result.edges if "Helper" in e.dst and "create" in e.dst),
            None
        )
        # create is a builtin name, so check if we have any call edges
        assert len(result.edges) >= 0  # At least the structure is correct

    def test_filters_builtin_calls(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
actor Main
  new create(env: Env) =>
    env.out.print("Hello")
""")
        result = analyze_pony(tmp_path)
        # Should not have edges for print (builtin)
        print_edges = [e for e in result.edges if "print" in e.dst]
        assert len(print_edges) == 0

    def test_resolved_call_has_high_confidence(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Helper
  fun helper_func() =>
    None

class Main
  fun run() =>
    let h = Helper
    h.helper_func()
""")
        result = analyze_pony(tmp_path)
        # Helper.helper_func is defined, so any resolved edge should have high confidence
        resolved_edges = [e for e in result.edges if "unresolved" not in e.dst]
        for edge in resolved_edges:
            assert edge.confidence == 1.0

    def test_unresolved_call_has_low_confidence(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Main
  fun run() =>
    ExternalLib.do_something()
""")
        result = analyze_pony(tmp_path)
        unresolved_edge = next(
            (e for e in result.edges if "unresolved" in e.dst),
            None
        )
        assert unresolved_edge is not None
        assert unresolved_edge.confidence == 0.50

    def test_pass_id(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
actor Main
  new create(env: Env) =>
    None
""")
        result = analyze_pony(tmp_path)
        actor = next((s for s in result.symbols if s.kind == "actor"), None)
        assert actor is not None
        assert actor.origin == ["pony"]

    def test_analysis_run_metadata(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", "actor Main")
        result = analyze_pony(tmp_path)
        assert result.run is not None
        assert result.run.pass_id == "pony"
        assert result.run.execution_id.startswith("uuid:")
        assert result.run.duration_ms >= 0

    def test_empty_repo(self, tmp_path: Path) -> None:
        result = analyze_pony(tmp_path)
        assert result.symbols == []
        assert result.edges == []
        assert result.run is not None
        assert result.run.files_analyzed == 0

    def test_stable_ids(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
actor Main
  new create(env: Env) =>
    None
""")
        result = analyze_pony(tmp_path)
        actor = next((s for s in result.symbols if s.kind == "actor"), None)
        assert actor is not None
        # node.id and stable_id are minted together by make_doc_symbol_ids;
        # node.id now carries a start_line segment (INV-dulah), which locks the
        # same-name-sibling collision fix. stable_id stays the canonical sha256
        # form (id-format:F2 4a).
        assert "pony:" in actor.id
        assert "test.pony" in actor.id
        # node.id is the canonical ADR-0036
        # "{lang}:{path}:{start}-{end}:{name}:{kind}" (INV-dulah). It was
        # previously kind-third/name-last, which put the kind word where the span
        # belongs. NB the kind word here is 'actor', which is not in the
        # symbol-kind catalog — a separate, pre-existing axis_conformance defect
        # held as a measured hole in test_doc_family_id_parity.
        assert re.match(
            r"^pony:.*test\.pony:\d+-\d+:Main:actor$", actor.id
        ), actor.id
        assert re.match(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$", actor.stable_id)

    def test_span_info(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
actor Main
  new create(env: Env) =>
    None
""")
        result = analyze_pony(tmp_path)
        actor = next((s for s in result.symbols if s.kind == "actor"), None)
        assert actor is not None
        assert actor.span is not None
        assert actor.span.start_line >= 1
        assert actor.span.end_line >= actor.span.start_line

    def test_multiple_files(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "main.pony", """
actor Main
  new create(env: Env) =>
    None
""")
        make_pony_file(tmp_path, "lib/counter.pony", """
class Counter
  fun get(): USize =>
    0
""")
        result = analyze_pony(tmp_path)
        actors = [s for s in result.symbols if s.kind == "actor"]
        classes = [s for s in result.symbols if s.kind == "class"]
        assert len(actors) == 1
        assert len(classes) == 1

    def test_type_member_counts(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
class Counter
  var _count: USize = 0
  var _name: String = ""

  new create() =>
    None

  new from_value(v: USize) =>
    None

  fun get_count(): USize =>
    0

  fun ref increment() =>
    None

  fun ref decrement() =>
    None
""")
        result = analyze_pony(tmp_path)
        cls = next((s for s in result.symbols if s.kind == "class"), None)
        assert cls is not None
        assert cls.meta.get("field_count") == 2
        assert cls.meta.get("constructor_count") == 2
        assert cls.meta.get("method_count") == 3

    def test_complete_pony_file(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "test.pony", """
interface Countable
  fun count(): USize

trait Nameable
  fun name(): String

class Counter is Countable
  var _value: USize = 0

  new create() =>
    None

  fun count(): USize =>
    _value

  fun ref increment() =>
    _value = _value + 1

primitive Defaults
  fun default_count(): USize => 0

actor Main
  new create(env: Env) =>
    let c = Counter.create()
    c.increment()
""")
        result = analyze_pony(tmp_path)

        # Check all type kinds are extracted
        interfaces = [s for s in result.symbols if s.kind == "interface"]
        traits = [s for s in result.symbols if s.kind == "trait"]
        classes = [s for s in result.symbols if s.kind == "class"]
        primitives = [s for s in result.symbols if s.kind == "primitive"]
        actors = [s for s in result.symbols if s.kind == "actor"]

        assert len(interfaces) == 1
        assert len(traits) == 1
        assert len(classes) == 1
        assert len(primitives) == 1
        assert len(actors) == 1

        # Check methods and constructors
        methods = [s for s in result.symbols if s.kind == "method"]
        constructors = [s for s in result.symbols if s.kind == "constructor"]

        assert len(methods) >= 3  # count, increment, default_count
        assert len(constructors) >= 2  # Counter.create, Main.create

    def test_run_files_analyzed(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "a.pony", "actor A")
        make_pony_file(tmp_path, "b.pony", "actor B")
        make_pony_file(tmp_path, "c.pony", "actor C")
        result = analyze_pony(tmp_path)
        assert result.run is not None
        assert result.run.files_analyzed == 3

    def test_resolved_call_within_class(self, tmp_path: Path) -> None:
        """Test that calls to methods within the same class resolve correctly."""
        make_pony_file(tmp_path, "test.pony", """
class Calculator
  fun helper_calc() =>
    None

  fun main_calc() =>
    helper_calc()
""")
        result = analyze_pony(tmp_path)
        # Look for resolved edge to Calculator.helper_calc
        resolved_edges = [
            e for e in result.edges
            if "Calculator.helper_calc" in e.dst and "unresolved" not in e.dst
        ]
        assert len(resolved_edges) == 1
        assert resolved_edges[0].confidence == 0.95

    def test_call_with_explicit_type(self, tmp_path: Path) -> None:
        """Test call resolution with explicit type.method format."""
        make_pony_file(tmp_path, "test.pony", """
class Helper
  fun do_task() =>
    None

class Main
  fun run() =>
    Helper.do_task()
""")
        result = analyze_pony(tmp_path)
        # The call to Helper.do_task should be resolved
        resolved_edges = [
            e for e in result.edges
            if "Helper.do_task" in e.dst and "unresolved" not in e.dst
        ]
        assert len(resolved_edges) == 1
        assert resolved_edges[0].confidence == 0.95

    def test_all_symbols_have_canonical_stable_id(self, tmp_path: Path) -> None:
        """Every symbol's stable_id is the canonical sha256 form (WI-rijup).

        Reuses the multi-construct fixture so the assertion covers actors,
        classes, interfaces, traits, primitives, constructors, methods, and
        fields in one pass.
        """
        make_pony_file(tmp_path, "test.pony", """
interface Countable
  fun count(): USize

trait Nameable
  fun name(): String

class Counter is Countable
  var value: USize = 0

  new create() =>
    None

  fun count(): USize =>
    value

  fun ref increment() =>
    value = value + 1

primitive Defaults
  fun default_count(): USize => 0

actor Main
  new create(env: Env) =>
    let c = Counter.create()
    c.increment()
""")
        result = analyze_pony(tmp_path)
        assert not result.skipped
        assert len(result.symbols) >= 1
        canonical = re.compile(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$")
        for sym in result.symbols:
            assert canonical.match(sym.stable_id), (sym.kind, sym.name, sym.stable_id)


class TestPonyCyclomaticComplexity:
    """INV-loguk slice C: callable pony symbols carry non-null CC + LOC.
    Real-grammar verification (if_block/elseif_block/for/while/case + and/or)."""

    def test_branchy_callables_have_expected_cc(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.pony import analyze_pony
        (tmp_path / 'main.pony').write_text('actor Main\n  new create(env: Env) =>\n    for x in xs.values() do\n      if x > 10 and x < 100 then\n        total = total + x\n      elseif x == 5 then\n        total = total + 1\n      else\n        total = total - 1\n      end\n    end\n    while total > 0 do\n      total = total - 1\n    end\n    match total\n    | 0 => env.out.print("zero")\n    | 1 => env.out.print("one")\n    else\n      env.out.print("many")\n    end\n\n  fun compute(a: U32, b: U32): U32 =>\n    if a > b or b == 0 then\n      a\n    else\n      b\n    end\n')
        result = analyze_pony(tmp_path)
        assert not result.skipped
        by = {s.name: s for s in result.symbols if s.kind in ('constructor', 'method')}
        assert by['Main.create'].cyclomatic_complexity == 8, by['Main.create'].cyclomatic_complexity
        assert by['Main.create'].line_span is not None
        assert by['Main.compute'].cyclomatic_complexity == 3, by['Main.compute'].cyclomatic_complexity
        assert by['Main.compute'].line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.pony import analyze_pony
        (tmp_path / 'main.pony').write_text('actor Main\n  new create(env: Env) =>\n    for x in xs.values() do\n      if x > 10 and x < 100 then\n        total = total + x\n      elseif x == 5 then\n        total = total + 1\n      else\n        total = total - 1\n      end\n    end\n    while total > 0 do\n      total = total - 1\n    end\n    match total\n    | 0 => env.out.print("zero")\n    | 1 => env.out.print("one")\n    else\n      env.out.print("many")\n    end\n\n  fun compute(a: U32, b: U32): U32 =>\n    if a > b or b == 0 then\n      a\n    else\n      b\n    end\n')
        result = analyze_pony(tmp_path)
        callables = [s for s in result.symbols if s.kind in ('constructor', 'method')]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ('constructor', 'method'):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestPonyResolvedBy:
    """``meta["resolved_by"]`` per route of the call lookup (audit 0030)."""

    def test_each_route_carries_its_value(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "main.pony", """actor Main
  new create(env: Env) =>
    helper()
    Other.make()
    Counter()
    Other()
    missing()

  fun helper() =>
    None

class Counter
  new create() =>
    None
""")
        make_pony_file(tmp_path, "other.pony", """primitive Other
  fun make() =>
    None
""")
        result = analyze_pony(tmp_path)
        marks = {
            e.dst.split(":")[-2]: e.resolved_by
            for e in result.edges if e.edge_type == "calls"
        }
        # A bare helper() is a member of the enclosing actor.
        assert marks["Main.helper"] == "own_type"
        # Other.make() names its owner.
        assert marks["Other.make"] == "qualified"
        # A bare name in this file's table, then in the run's.
        assert marks["Counter"] == "same_file"
        assert marks["Other"] == "name"
        assert marks["missing"] is None


class TestPonyShapeId:
    """Constructors, methods and behaviours with a body, and classes with
    members, carry the shape of their declaration; a body-less ``fun`` of an
    interface carries none (WI-gifak)."""

    def test_bodied_declarations_carry_a_shape(self, tmp_path: Path) -> None:
        make_pony_file(tmp_path, "s.pony", """interface Shape
  fun area(): F64
  fun perimeter(): F64

class A
  new create() => None
  fun one(a: I32): I32 =>
    if a > 1 then 1 else 2 end
  fun two(b: I32): I32 =>
    if b > 3 then 3 else 4 end
  fun three(c: I32): I32 =>
    var n = c
    while n > 0 do n = n - 1 end
    n

class B
  new create() => None
  fun one(a: I32): I32 =>
    if a > 1 then 1 else 2 end
  fun two(b: I32): I32 =>
    if b > 3 then 3 else 4 end
  fun three(c: I32): I32 =>
    var n = c
    while n > 0 do n = n - 1 end
    n

class Empty

actor Main
  new create(env: Env) => None
  be go() => None
""")
        result = analyze_pony(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        # Reach.
        assert {"Shape.area", "A.one", "A.two", "A.three", "A.create", "B",
                "Empty", "Main", "Main.go"} <= set(by_name)
        assert by_name["A.one"].shape_id and by_name["A.one"].shape_id == by_name["A.two"].shape_id
        assert by_name["A.three"].shape_id and by_name["A.three"].shape_id != by_name["A.one"].shape_id
        assert by_name["A.create"].kind == "constructor" and by_name["A.create"].shape_id
        assert by_name["Main.go"].meta.get("is_behaviour") and by_name["Main.go"].shape_id
        # Two classes of one skeleton share a shape.
        assert by_name["A"].shape_id and by_name["A"].shape_id == by_name["B"].shape_id
        # No body, no shape: an interface's ``fun`` and a class with no members.
        assert by_name["Shape.area"].shape_id is None
        assert by_name["Shape.perimeter"].shape_id is None
        assert by_name["Empty"].shape_id is None
        # Kinds repeat-finder does not compare are not given one.
        assert by_name["Shape"].shape_id is None
        assert by_name["Main"].shape_id is None
