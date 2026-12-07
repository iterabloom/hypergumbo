# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/kotlin.py
"""Kotlin declarations that emitted no symbol or lost a fact (WI-kafum).

- A primary-constructor ``val`` / ``var`` parameter (``class C(val a: Int)``)
  is a property of ``C`` exactly as ``val a: Int`` in its body is, and was no
  symbol; a plain parameter (``c: Long``) is no property and stays none.
- A secondary constructor (``constructor(x: Long) : this(..)``) was no symbol.
- ``meta["extension_receiver"]`` (what ``receiver_type_dispatch`` binds an
  extension call through) was None for an extension written after modifiers
  (``private fun String.x()``), after type parameters, or with a nullable
  receiver: the receiver reader stopped at the first modifier.

Each test has a control: what already emitted keeps its name and stable id.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.kotlin import analyze_kotlin


def _analyze(tmp_path: Path, source: str):
    (tmp_path / "A.kt").write_text(source)
    return analyze_kotlin(tmp_path)


def _by_name(result) -> dict[str, object]:
    return {s.name: s for s in result.symbols}


_CLASS = """package p

class C @Inject constructor(@JvmField val a: Int, private var b: String = "", c: Long) {
    constructor(x: Long) : this(1, "", x) { foo() }
    constructor(s: String, t: Int) : this(1, s, 2L)
    fun m() { foo() }
}

fun foo() {}
"""


def test_constructor_properties_are_fields(tmp_path: Path) -> None:
    syms = _by_name(_analyze(tmp_path, _CLASS))
    a = syms["C.a"]
    assert a.kind == "field"
    assert a.signature == "Int"
    assert a.qualified_name == "p.C.a"
    assert a.meta["decorators"][0]["name"] == "JvmField"
    assert a.is_exported is True
    assert a.stable_id is not None
    b = syms["C.b"]
    assert b.kind == "field"
    assert b.modifiers == ["private"]
    assert b.is_exported is False
    # A plain constructor parameter is no property.
    assert "C.c" not in syms


def test_a_constructor_property_hashes_as_a_body_property(tmp_path: Path) -> None:
    """``class C(val a: Int)`` and ``class C { val a: Int = 0 }`` declare one
    property; its id is the one the body form already had."""
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    head = _by_name(_analyze(tmp_path / "x", "package p\nclass C(val a: Int) { fun m() {} }\n"))
    body = _by_name(_analyze(tmp_path / "y", "package p\nclass C(q: Int) { val a: Int = q\n fun m() {} }\n"))
    assert head["C.a"].stable_id == body["C.a"].stable_id
    # Control: the class and its method keep their ids.
    assert head["C"].stable_id == body["C"].stable_id
    assert head["C.m"].stable_id == body["C.m"].stable_id


def test_secondary_constructors_are_symbols(tmp_path: Path) -> None:
    result = _analyze(tmp_path, _CLASS)
    ctors = sorted((s for s in result.symbols if s.kind == "constructor"),
                   key=lambda s: s.span.start_line)
    # The primary constructor is one too (test_kotlin_primary_constructor).
    assert [c.name for c in ctors] == ["C.constructor"] * 3
    primary, first, second = ctors
    assert primary.signature == "(a: Int, b: String, c: Long)"
    assert first.signature == "(x: Long)"
    assert first.qualified_name == "p.C.constructor"
    assert [p["name"] for p in first.meta["parameters"]] == ["x"]
    assert second.signature == "(s: String, t: Int)"
    assert first.is_exported is True
    # Two overloads hash their parameter lists apart.
    assert first.stable_id is not None
    assert first.stable_id != second.stable_id
    # Control: the method is what it was.
    assert _by_name(result)["C.m"].kind == "method"


def test_the_calls_of_a_secondary_constructor_stay_with_its_class(tmp_path: Path) -> None:
    """A Kotlin construction ``C(x)`` is a ``calls`` edge to the class; the
    dead-code walk reaches what the class anchors, not a constructor, so the
    body's ``foo()`` is drawn from ``C`` as it was. The call in ``m`` is drawn
    from ``m``. (The analyzer reports ``foo()`` unresolved; the shared pass
    binds it, ADR-0064.)"""
    result = _analyze(tmp_path, _CLASS)
    syms = _by_name(result)
    sources = sorted(e.src for e in result.edges
                     if e.edge_type == "calls" and e.dst.endswith(":foo:unresolved"))
    assert sources == sorted([syms["C"].id, syms["C.m"].id])


_EXTENSIONS = """package p

fun String.ef(): Int = 1
private fun String.x(): Int = 1
fun String?.y(): Int = 1
inline fun <T> List<T>.w(): Int = 1
@Suppress("x") fun Int.z(): Int = 1
internal fun Long.i(): Int = 1
fun plain(): Int = 1
"""


def test_every_extension_records_its_receiver(tmp_path: Path) -> None:
    syms = _by_name(_analyze(tmp_path, _EXTENSIONS))
    receivers = {name: (syms[name].meta or {}).get("extension_receiver")
                 for name in ("ef", "x", "y", "w", "z", "i", "plain")}
    assert receivers == {
        "ef": "String", "x": "String", "y": "String?", "w": "List<T>",
        "z": "Int", "i": "Long", "plain": None,
    }


def test_a_receiver_does_not_export_a_private_extension(tmp_path: Path) -> None:
    """Control: visibility decides ``is_exported``, as it did for every
    extension whose receiver was read before."""
    syms = _by_name(_analyze(tmp_path, _EXTENSIONS))
    assert syms["ef"].is_exported is True
    assert syms["z"].is_exported is True
    assert syms["x"].is_exported is False
    assert syms["i"].is_exported is False
