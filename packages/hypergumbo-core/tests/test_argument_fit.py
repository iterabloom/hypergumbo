# SPDX-License-Identifier: AGPL-3.0-or-later
"""The judgment ``argument_fit.fits`` and the choice after the count,
``overload_arity.best_by_arguments`` (ADR-0064, "Step 1 after the rollout",
rulings 2 and 4).

Pure functions: the world (which declaration a written name means from each
side, a type's ancestors, whether it is a class) is a dict here. Each rule
is pinned with a control that differs by the one thing under test.
"""
from __future__ import annotations

from typing import Any, Optional

import pytest

from hypergumbo_core.argument_fit import (
    EXACT,
    FITS,
    MEANT_KEY,
    MISMATCH,
    NOT_DECLARED,
    TABLES,
    UNKNOWN,
    Meant,
    TypeWorld,
    fits,
    judges,
    parameter_types,
    verdicts,
)
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.overload_arity import best_by_arguments

#: Repository types: name -> ids. ``Base`` <- ``Derived``; ``Other`` alone;
#: ``Fn`` an interface; ``Twice`` two types of one name.
_DECLARED = {
    "Base": Meant(frozenset({"Base#1"})),
    "Derived": Meant(frozenset({"Derived#1"})),
    "Other": Meant(frozenset({"Other#1"})),
    "Fn": Meant(frozenset({"Fn#1"})),
    "Cut": Meant(frozenset({"Cut#1"})),
    "Twice": Meant(frozenset({"Twice#1", "Twice#2"}), one=False),
}
_ANCESTORS: dict[str, Optional[frozenset[str]]] = {
    "Derived#1": frozenset({"Base#1"}), "Base#1": frozenset(), "Other#1": frozenset(),
    "Fn#1": frozenset(), "Cut#1": None,
}


def _resolve(written: str) -> Optional[Meant]:
    if written == "Blind":
        return None
    return _DECLARED.get(written.split("<", 1)[0], NOT_DECLARED)


def _ancestors(ids: frozenset[str]) -> Optional[frozenset[str]]:
    found: set[str] = set()
    for i in ids:
        walked = _ANCESTORS.get(i)
        if walked is None:
            return None
        found |= walked
    return frozenset(found)


WORLD = TypeWorld(
    argument_type=_resolve,
    parameter_type=lambda written, _callee: _resolve(written),
    ancestors=_ancestors,
    is_class=lambda ids: "Fn#1" not in ids,
)


def _fit(argument: dict[str, Any], parameter: Optional[str], language: str = "java") -> str:
    return fits(argument, parameter, language=language, world=WORLD)


class TestExact:
    @pytest.mark.parametrize("arg, param", [
        ("String", "String"), ("int", "int"), ("byte[]", "byte[]"),
        ("Base", "Base"), ("Base<A>", "Base<B>"),
        ("java.lang.String", "String"), ("Object", "Object"),
    ])
    def test_same_declaration_or_builtin_name(self, arg: str, param: str) -> None:
        assert _fit({"type": arg}, param) == EXACT

    def test_a_nullable_mark_is_removed(self) -> None:
        assert _fit({"type": "Int"}, "Int?", "kotlin") == EXACT
        assert _fit({"type": "int?"}, "int", "csharp") == EXACT

    def test_csharp_system_names_are_its_aliases(self) -> None:
        assert _fit({"type": "string"}, "System.String", "csharp") == EXACT
        assert _fit({"type": "Int32"}, "int", "csharp") == EXACT


class TestFits:
    @pytest.mark.parametrize("arg, param", [
        ("int", "long"), ("int", "Integer"), ("Integer", "long"), ("char", "int"),
        ("String", "Object"), ("int", "Object"), ("Derived", "Base"), ("Base", "Object"),
        ("String[]", "Object[]"),
    ])
    def test_java_conversions(self, arg: str, param: str) -> None:
        assert _fit({"type": arg}, param) == FITS

    def test_kotlin_an_int_may_be_a_literal_taking_long(self) -> None:
        assert _fit({"type": "Int"}, "Long", "kotlin") == FITS
        assert _fit({"type": "String"}, "Any", "kotlin") == FITS

    def test_csharp_widening_and_constants(self) -> None:
        assert _fit({"type": "int"}, "long", "csharp") == FITS
        assert _fit({"type": "int"}, "byte", "csharp") == FITS
        assert _fit({"type": "string"}, "object", "csharp") == FITS


class TestMismatch:
    @pytest.mark.parametrize("arg, param", [
        ("String", "byte[]"), ("int", "String"), ("byte[]", "String"), ("long", "int"),
        ("int", "Long"), ("int[]", "long[]"), ("boolean", "int"),
    ])
    def test_a_builtins(self, arg: str, param: str) -> None:
        assert _fit({"type": arg}, param) == MISMATCH

    def test_kotlin_relates_no_long_to_int(self) -> None:
        assert _fit({"type": "Long"}, "Int", "kotlin") == MISMATCH
        assert _fit({"type": "String"}, "ByteArray", "kotlin") == MISMATCH
        assert _fit({"type": "IntArray"}, "ByteArray", "kotlin") == MISMATCH

    def test_b_a_builtin_is_no_repository_type(self) -> None:
        assert _fit({"type": "String"}, "Base") == MISMATCH
        assert _fit({"type": "byte[]"}, "Base") == MISMATCH
        assert _fit({"type": "String"}, "Twice") == MISMATCH

    def test_c_unrelated_repository_types(self) -> None:
        assert _fit({"type": "Other"}, "Base") == MISMATCH
        assert _fit({"type": "Base"}, "Derived") == MISMATCH

    def test_d_a_repository_type_is_no_builtin(self) -> None:
        assert _fit({"type": "Base"}, "String") == MISMATCH
        assert _fit({"type": "Base"}, "long[]") == MISMATCH

    def test_e_null_and_lambda(self) -> None:
        assert _fit({"shape": "null"}, "int") == MISMATCH
        assert _fit({"shape": "lambda"}, "String") == MISMATCH
        assert _fit({"shape": "lambda"}, "Base") == MISMATCH

    def test_e_controls(self) -> None:
        assert _fit({"shape": "null"}, "Integer") == UNKNOWN
        assert _fit({"shape": "null"}, "Int?", "kotlin") == UNKNOWN
        assert _fit({"shape": "null"}, "Base") == UNKNOWN
        assert _fit({"shape": "lambda"}, "Fn") == UNKNOWN
        assert _fit({"shape": "lambda"}, "Runnable") == UNKNOWN
        assert _fit({"shape": "lambda"}, "Object") == UNKNOWN


class TestUnknown:
    @pytest.mark.parametrize("arg, param", [
        ("String", "T"), ("String", "CharSequence"), ("Base", "List"),
        ("Cut", "Base"), ("Twice", "Base"),
        ("Blind", "String"), ("Object", "String"), ("Base", "Blind"),
        ("String[]", "List[]"),
    ])
    def test_not_provable(self, arg: str, param: str) -> None:
        assert _fit({"type": arg}, param) == UNKNOWN

    def test_nothing_stated_or_no_parameter_type(self) -> None:
        assert _fit({}, "String") == UNKNOWN
        assert _fit({"label": "x"}, "String") == UNKNOWN
        assert _fit({"type": "String"}, None) == UNKNOWN
        assert _fit({"origin": {"kind": "call", "callee": "f"}}, "String") == UNKNOWN

    def test_csharp_user_conversions_hide_b_c_d(self) -> None:
        assert _fit({"type": "string"}, "Base", "csharp") == UNKNOWN
        assert _fit({"type": "Other"}, "Base", "csharp") == UNKNOWN
        assert _fit({"type": "Base"}, "int", "csharp") == UNKNOWN
        assert _fit({"type": "Derived"}, "Base", "csharp") == FITS
        assert _fit({"type": "string"}, "int", "csharp") == MISMATCH

    def test_a_language_with_no_table(self) -> None:
        """Only the same declaration is said; nothing is ever dropped."""
        assert not judges("cpp") and judges("java") and judges("scala")
        assert _fit({"type": "Base"}, "Base", "cpp") == EXACT
        assert _fit({"type": "String"}, "String", "cpp") == UNKNOWN
        assert _fit({"type": "Other"}, "Base", "cpp") == UNKNOWN
        assert _fit({"type": "String"}, "byte[]", "cpp") == UNKNOWN
        assert _fit({"shape": "lambda"}, "String", "cpp") == UNKNOWN

    def test_scala_has_a_table_that_judges_no_stated_type(self) -> None:
        """Scala is in the tables so that a tie is a tie (:func:`judges`); its
        table names no builtin and has implicit conversions, so no stated
        type is a definite mismatch there."""
        assert _fit({"type": "String"}, "Int", "scala") == UNKNOWN
        assert _fit({"type": "Other"}, "Base", "scala") == UNKNOWN
        assert _fit({"type": "String"}, "byte[]", "scala") == UNKNOWN
        assert _fit({"type": "Base"}, "Base", "scala") == EXACT

    def test_a_type_the_pass_already_resolved(self) -> None:
        """An origin typed from its callee's place carries its declarations."""
        resolved = {"type": "Builder", MEANT_KEY: _DECLARED["Base"]}
        assert _fit(resolved, "Base") == EXACT
        assert _fit({"type": "Builder"}, "Base") == UNKNOWN


class TestPairing:
    def test_by_position(self) -> None:
        params = [{"name": "a", "type": "String"}, {"name": "b", "type": "int"}]
        assert parameter_types([{}, {}], params, language="java") == [["String"], ["int"]]

    def test_by_label(self) -> None:
        params = [{"name": "a", "type": "String"}, {"name": "b", "type": "Int"}]
        assert parameter_types(
            [{"label": "b"}, {"label": "a"}, {"label": "c"}], params, language="kotlin",
        ) == [["Int"], ["String"], []]

    def test_variadic_java(self) -> None:
        params = [{"name": "k", "type": "String"},
                  {"name": "xs", "type": "String", "variadic": True}]
        assert parameter_types([{}, {}], params, language="java") == [
            ["String"], ["String", "String[]"]]
        assert parameter_types([{}, {}, {}], params, language="java") == [
            ["String"], ["String"], ["String"]]

    def test_variadic_csharp_and_kotlin(self) -> None:
        cs = [{"name": "xs", "type": "string[]", "variadic": True}]
        assert parameter_types([{}], cs, language="csharp") == [["string", "string[]"]]
        kt = [{"name": "xs", "type": "String", "variadic": True}]
        assert parameter_types([{}], kt, language="kotlin") == [["String"]]
        assert parameter_types([{}], [{"name": "xs", "variadic": True}], language="java") == [[]]

    def test_the_receiver_parameter_is_skipped_on_a_receiver(self) -> None:
        params = [{"name": "self", "type": "Base", "receiver": True},
                  {"name": "x", "type": "int"}]
        assert parameter_types([{}], params, language="csharp", on_receiver=True) == [["int"]]
        assert parameter_types([{}], params, language="csharp") == [["Base"]]

    def test_more_arguments_than_parameters(self) -> None:
        assert parameter_types([{}, {}], [{"name": "a", "type": "int"}], language="java") == [
            ["int"], []]

    def test_verdicts_take_the_better_form(self) -> None:
        params = [{"name": "xs", "type": "String", "variadic": True}]
        assert verdicts([{"type": "String[]"}], params, language="java", world=WORLD) == [EXACT]
        assert verdicts([{"type": "int"}], params, language="java", world=WORLD) == [MISMATCH]
        assert verdicts([{"label": "nope"}], params, language="java", world=WORLD) == [UNKNOWN]


def _callable(name: str, line: int, *types: str) -> Symbol:
    return Symbol(
        id=f"java:A.java:{line}-{line}:{name}:method", name=f"A.{name}", kind="method",
        language="java", path="A.java", qualified_name=f"A.{name}",
        span=Span(start_line=line, end_line=line, start_col=0, end_col=0),
        origin="test", origin_run_id="r",
        meta={"parameters": [{"name": f"p{i}", "type": t} for i, t in enumerate(types)]},
    )


def _judge(arguments: Any, candidate: Symbol) -> list[str]:
    return verdicts(arguments, (candidate.meta or {})["parameters"], language="java",
                    world=WORLD, callee=candidate)


STRINGS = _callable("set", 1, "String", "String")
BYTES = _callable("set", 2, "byte[]", "byte[]")
OBJECTS = _callable("set", 3, "Object", "Object")


class TestTheChoice:
    def test_a_mismatch_drops_an_overload(self) -> None:
        args = [{"type": "String"}, {"type": "String"}]
        assert best_by_arguments([STRINGS, BYTES], args, _judge) == [STRINGS]
        assert best_by_arguments([BYTES, STRINGS], args, _judge) == [STRINGS]

    def test_a_mismatch_alone_decides(self) -> None:
        """One argument stated: no candidate is EXACT for every argument, so
        only the drop decides."""
        args = [{"type": "String"}, {}]
        assert best_by_arguments([STRINGS, BYTES], args, _judge) == [STRINGS]

    def test_control_nothing_stated_is_unchanged(self) -> None:
        assert best_by_arguments([STRINGS, BYTES], None, _judge) == [STRINGS, BYTES]
        assert best_by_arguments([STRINGS, BYTES], [{}, {}], _judge) == [STRINGS, BYTES]
        assert best_by_arguments([STRINGS], [{"type": "int"}, {}], _judge) == [STRINGS]

    def test_the_one_exact_for_every_argument_is_the_most_specific(self) -> None:
        args = [{"type": "String"}, {"type": "String"}]
        assert best_by_arguments([OBJECTS, STRINGS], args, _judge) == [STRINGS]

    def test_control_one_unstated_argument_leaves_the_tie(self) -> None:
        args = [{"type": "String"}, {}]
        assert best_by_arguments([OBJECTS, STRINGS], args, _judge) == [OBJECTS, STRINGS]

    def test_dropping_every_candidate_keeps_them_all(self) -> None:
        args = [{"type": "int"}, {"type": "int"}]
        assert best_by_arguments([STRINGS, BYTES], args, _judge) == [STRINGS, BYTES]

    def test_two_exact_is_a_tie(self) -> None:
        twin = _callable("set", 4, "String", "String")
        args = [{"type": "String"}, {"type": "String"}]
        assert best_by_arguments([STRINGS, twin], args, _judge) == [STRINGS, twin]
        assert best_by_arguments([STRINGS, twin, OBJECTS], args, _judge) == [
            STRINGS, twin, OBJECTS]

    def test_an_origin_is_typed_only_when_the_types_leave_a_tie(self) -> None:
        asked: list[Any] = []

        def typed(origin: Any) -> Optional[dict[str, Any]]:
            asked.append(origin)
            return {"type": "String"} if origin["callee"] == "name" else None

        origin = {"origin": {"kind": "call", "callee": "name"}}
        assert best_by_arguments(
            [STRINGS, BYTES], [{"type": "String"}, origin], _judge, typed_origins=typed,
        ) == [STRINGS]
        assert asked == []  # the stated type decided
        assert best_by_arguments(
            [OBJECTS, STRINGS], [{"type": "String"}, origin], _judge, typed_origins=typed,
        ) == [STRINGS]
        assert asked == [origin["origin"]]
        untyped = {"origin": {"kind": "call", "callee": "other"}}
        assert best_by_arguments(
            [OBJECTS, STRINGS], [{"type": "String"}, untyped], _judge, typed_origins=typed,
        ) == [OBJECTS, STRINGS]

    def test_the_tables_cover_the_five_languages(self) -> None:
        assert set(TABLES) == {"java", "kotlin", "csharp", "swift", "scala"}
        # Only Swift binds by label and screens members (WI-hinos).
        assert {lang for lang, t in TABLES.items() if t.binds_by_label} == {"swift"}
        assert {lang for lang, t in TABLES.items() if t.screens_members} == {"swift"}


class TestKotlinFunctionTypes:
    """A Kotlin parameter whose written type is a function type
    (``(A) -> B``, ``suspend () -> T``, ``T.() -> R``, ``((A) -> B)?``)
    takes a lambda as it is (EXACT: the lambda's own type is a function
    type), so ``check("x") { .. }`` among ``(String, () -> List<..>)`` and
    ``(String, List<..>)`` is the first; a builtin or an array is no
    function (MISMATCH); anything else is not known (a class may implement a
    function type)."""

    @pytest.mark.parametrize("param", [
        "() -> Unit", "(chain: Interceptor.Chain) -> Response", "suspend () -> T",
        "String.() -> Unit", "((Int) -> Unit)?", "(() -> Unit)", "(Int) -> (String)",
    ])
    def test_a_lambda_is_exact(self, param: str) -> None:
        assert _fit({"shape": "lambda"}, param, "kotlin") == EXACT

    @pytest.mark.parametrize("param", [
        "List<() -> Unit>", "Map<String, (Int) -> Unit>", "Fn", "List<X509Certificate>",
    ])
    def test_control_an_arrow_inside_type_arguments_is_no_function_type(
        self, param: str,
    ) -> None:
        assert _fit({"shape": "lambda"}, param, "kotlin") == UNKNOWN

    def test_a_builtin_or_an_array_is_no_function(self) -> None:
        assert _fit({"type": "String"}, "() -> Unit", "kotlin") == MISMATCH
        assert _fit({"type": "IntArray"}, "(Int) -> Unit", "kotlin") == MISMATCH
        assert _fit({"type": "() -> Unit"}, "String", "kotlin") == MISMATCH

    def test_controls_what_may_be_a_function(self) -> None:
        assert _fit({"type": "Base"}, "() -> Unit", "kotlin") == UNKNOWN
        assert _fit({"type": "() -> Unit"}, "(Int) -> Unit", "kotlin") == UNKNOWN
        assert _fit({"type": "() -> Unit"}, "Base", "kotlin") == UNKNOWN
        assert _fit({"type": "() -> Unit"}, "Any", "kotlin") == FITS
        assert _fit({"shape": "null"}, "(() -> Unit)?", "kotlin") == UNKNOWN

    def test_control_java_writes_no_function_type(self) -> None:
        assert _fit({"shape": "lambda"}, "() -> Unit", "java") == UNKNOWN

    def test_the_lambda_overload_is_the_most_specific(self) -> None:
        def kotlin(name: str, line: int, *types: str) -> Symbol:
            return Symbol(
                id=f"kotlin:A.kt:{line}-{line}:{name}:method", name=f"A.{name}",
                kind="method", language="kotlin", path="A.kt", qualified_name=f"A.{name}",
                span=Span(start_line=line, end_line=line, start_col=0, end_col=0),
                origin="test", origin_run_id="r",
                meta={"parameters": [{"name": f"p{i}", "type": t} for i, t in enumerate(types)]},
            )

        def judge(arguments: Any, candidate: Symbol) -> list[str]:
            return verdicts(arguments, (candidate.meta or {})["parameters"],
                            language="kotlin", world=WORLD, callee=candidate)

        listed = kotlin("check", 1, "String", "List<Certificate>")
        lazy = kotlin("check", 2, "String", "() -> List<X509Certificate>")
        args = [{"type": "String"}, {"shape": "lambda"}]
        assert best_by_arguments([listed, lazy], args, judge) == [lazy]
        # Control: an argument nothing states leaves the tie.
        assert best_by_arguments([listed, lazy], [{"type": "String"}, {}], judge) == [
            listed, lazy]
