# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/jvm_merge_key.py
"""The JVM merge key: one key for every spelling of a constructor, the last segment otherwise."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.analyze.registry import SPAN_ROLE_ITEM, MergeAnchor, get_analyzer
from hypergumbo_lang_mainstream.java import analyze_java
from hypergumbo_lang_mainstream.jvm_merge_key import CONSTRUCTOR_KEY, jvm_member_key
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin


@pytest.mark.parametrize("name", [
    "Circle.Circle",             # the Java syntax arm
    "Outer.Inner.Inner",         # a nested class's
    "Circle.constructor",        # the Kotlin syntax arm's secondary constructor
    "<init>",                    # scip-java
])
def test_every_spelling_of_a_constructor_is_one_key(name: str) -> None:
    assert jvm_member_key(name) == CONSTRUCTOR_KEY == "<init>"


@pytest.mark.parametrize("name,key", [
    ("Circle", "Circle"),             # the class itself: never the constructor key
    ("sample.Circle", "Circle"),
    ("Circle.area", "area"),
    ("area", "area"),                 # scip-java's bare member name
    ("constructor", "constructor"),   # a bare name is not a Kotlin constructor
    ("Outer.Inner", "Inner"),
    ("T.`happy path`", "happy path"),  # the Kotlin syntax arm keeps the backticks
    ("happy path", "happy path"),      # scip-java does not
    ("`when`", "when"),
])
def test_everything_else_is_its_last_segment(name: str, key: str) -> None:
    assert jvm_member_key(name) == key


def test_a_class_and_its_constructor_never_share_a_key() -> None:
    """The reason the module exists: under the plain last segment the Java
    constructor ``Circle.Circle`` would key as ``Circle``, the class's key."""
    assert jvm_member_key("Circle") != jvm_member_key("Circle.Circle")


@pytest.mark.parametrize("language", ["java", "kotlin"])
def test_both_syntax_arms_declare_it(language: str) -> None:
    import hypergumbo_lang_mainstream.java
    import hypergumbo_lang_mainstream.kotlin

    analyzer = get_analyzer(language)
    assert analyzer is not None and isinstance(analyzer.merge, MergeAnchor)
    assert analyzer.merge.name_key is jvm_member_key and analyzer.merge.span_role == SPAN_ROLE_ITEM


def test_the_syntax_arms_constructor_names_map_to_the_key(tmp_path: Path) -> None:
    """Reach: the spellings above are what the two analyzers emit."""
    (tmp_path / "Circle.java").write_text(
        "class Circle {\n  Circle() {}\n  double area() { return 1; }\n}\n")
    (tmp_path / "Shape.kt").write_text(
        "class Shape(val r: Double) {\n  constructor() : this(1.0)\n  fun area() = r\n}\n")
    names = {(s.language, s.kind, s.name) for s in analyze_java(tmp_path).symbols}
    names |= {(s.language, s.kind, s.name) for s in analyze_kotlin(tmp_path).symbols}
    constructors = sorted(name for _, kind, name in names if kind == "constructor")
    assert constructors == ["Circle.Circle", "Shape.constructor"]
    assert {jvm_member_key(name) for name in constructors} == {CONSTRUCTOR_KEY}


def test_a_backticked_kotlin_name_keys_as_scip_java_names_it(tmp_path: Path) -> None:
    """Reach: on okhttp 221 records stayed unfolded on the backticks alone."""
    (tmp_path / "T.kt").write_text("class T {\n  fun `happy path`() {}\n}\n")
    (name,) = [s.name for s in analyze_kotlin(tmp_path).symbols if s.kind in ("method", "function")]
    assert name == "T.`happy path`"
    assert jvm_member_key(name) == jvm_member_key("happy path") == "happy path"
