# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/php.py
"""A PHP promoted constructor parameter is a property, and an enum case is a
member of its enum: both are emitted as ``field`` symbols.

``public function __construct(private int $a)`` declares the property ``$a``
of the class exactly as ``private int $a;`` in the class body does, and
``case A;`` declares the member ``E::A`` of an enum as ``const A = 1;``
declares a constant. The symbol walk had a branch for ``property_declaration``
and ``const_declaration`` only, so a class whose properties are all promoted
showed no field, and an enum showed its constants and methods but none of its
cases (WI-sikih). The new symbols hash as their written twins do: a promoted
property as a declared property of the same name and visibility, a case as a
constant with no modifier, so rewriting one spelling into the other keeps the
id. A plain parameter of the constructor and a parameter of any other method
stay parameters.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.php import analyze_php

_SRC = (
    "<?php\n"
    "namespace App;\n"
    "enum E: string {\n"
    "    case A = 'a';\n"
    "    case B = 'b';\n"
    "    const C = 1;\n"
    "    public function m(): int { return 1; }\n"
    "}\n"
    "enum F { case X; }\n"
    "class K {\n"
    "    private int $p = 0;\n"
    "    public function __construct(\n"
    "        private int $a,\n"
    "        protected readonly ?string $b = null,\n"
    "        int $plain = 0,\n"
    "        public &$r = null,\n"
    "    ) {}\n"
    "    public function other(int $q) {}\n"
    "}\n"
)


def _symbols(root: Path, text: str) -> list[Symbol]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.php").write_text(text)
    return [s for s in analyze_php(root).symbols if s.kind != "file"]


def _by_name(symbols: list[Symbol]) -> dict[str, Symbol]:
    return {s.name: s for s in symbols}


def test_promoted_constructor_parameters_are_fields(tmp_path: Path) -> None:
    found = _by_name(_symbols(tmp_path / "r", _SRC))
    for name in ("K.a", "K.b", "K.r"):
        assert name in found, name
        assert found[name].kind == "field"
    assert found["K.a"].modifiers == ["private"]
    assert found["K.b"].modifiers == ["protected", "readonly"]
    assert found["K.a"].qualified_name == "App\\K::a"
    assert not found["K.a"].is_exported
    assert not found["K.b"].is_exported
    assert found["K.r"].is_exported
    assert found["K.a"].span.start_line == 13
    # Control: the declared property is still there, and a plain parameter
    # of the constructor or of another method is not a field.
    assert found["K.p"].kind == "field"
    assert "K.plain" not in found
    assert "K.q" not in found
    assert len({found[n].stable_id for n in ("K.a", "K.b", "K.r", "K.p")}) == 4


def test_a_promoted_property_hashes_as_the_declared_one(tmp_path: Path) -> None:
    promoted = _by_name(_symbols(tmp_path / "p", (
        "<?php\nnamespace App;\n"
        "class K { public function __construct(private int $a) {} }\n")))
    declared = _by_name(_symbols(tmp_path / "d", (
        "<?php\nnamespace App;\n"
        "class K { private int $a; public function __construct(int $a) {} }\n")))
    assert promoted["K.a"].stable_id is not None
    assert promoted["K.a"].stable_id == declared["K.a"].stable_id
    # Control: another visibility is another id.
    other = _by_name(_symbols(tmp_path / "o", (
        "<?php\nnamespace App;\n"
        "class K { public function __construct(protected int $a) {} }\n")))
    assert other["K.a"].stable_id != promoted["K.a"].stable_id


def test_a_promotion_outside_a_constructor_is_no_field(tmp_path: Path) -> None:
    # PHP rejects a promoted parameter outside ``__construct``; the grammar
    # parses it, and the analyzer does not read a property into it.
    found = _by_name(_symbols(tmp_path / "r", (
        "<?php\nclass K { public function f(private int $a) {}\n"
        "public function __CONSTRUCT(public int $c) {} }\n"
        "function __construct(private int $t) {}\n")))
    assert "K.f" in found
    assert "__construct" in found
    assert "K.a" not in found
    assert not any(s.kind == "field" and s.name.endswith("t") for s in found.values())
    # PHP method names are case-insensitive.
    assert found["K.c"].kind == "field"


def test_a_promotion_in_an_anonymous_class_is_not_emitted(tmp_path: Path) -> None:
    # The anonymous class has no name to own ``$a``; named after the enclosing
    # ``K`` it would tie with ``K``'s own ``$a`` and, written first, take its id.
    anon = (
        "<?php\nclass K {\n"
        "    public function f() { return new class(1) {"
        " public function __construct(private int $a) {} }; }\n"
        "    private int $a;\n}\n"
    )
    plain = "<?php\nclass K {\n    public function f() { }\n    private int $a;\n}\n"
    with_anon = [s for s in _symbols(tmp_path / "a", anon) if s.name == "K.a"]
    without = [s for s in _symbols(tmp_path / "p", plain) if s.name == "K.a"]
    assert [s.span.start_line for s in with_anon] == [4]
    assert [s.stable_id for s in with_anon] == [s.stable_id for s in without]


def test_enum_cases_are_fields_of_their_enum(tmp_path: Path) -> None:
    found = _by_name(_symbols(tmp_path / "r", _SRC))
    for name in ("E.A", "E.B", "F.X"):
        assert name in found, name
        assert found[name].kind == "field"
        assert found[name].is_exported
    assert found["E.A"].qualified_name == "App\\E::A"
    assert found["F.X"].qualified_name == "App\\F::X"
    assert found["E.B"].span.start_line == 5
    # Control: the enum's constant and method are emitted as before.
    assert found["E.C"].kind == "field"
    assert found["E.m"].kind == "method"
    ids = [found[n].stable_id for n in ("E.A", "E.B", "E.C", "F.X")]
    assert None not in ids and len(set(ids)) == 4


def test_a_case_hashes_as_a_constant_of_the_same_name(tmp_path: Path) -> None:
    case = _by_name(_symbols(tmp_path / "c", "<?php\nenum E { case A; }\n"))
    const = _by_name(_symbols(tmp_path / "k", "<?php\nenum E { const A = 1; }\n"))
    assert case["E.A"].stable_id == const["E.A"].stable_id
