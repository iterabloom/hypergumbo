# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Symbol.meta["return_type"]`` on Kotlin functions and methods: the type as written.

ADR-0064 step 1, ruling 3: the declared return type as the source writes it,
read from the type NODE (type arguments, a nested type's path and the
nullable mark kept), not parsed back out of ``Symbol.signature``. The shared
pass reads it to type a receiver a stub's ``receiver_origin`` says is the
callee's result. No declared type, and ``Unit``, write no key: an
expression-bodied ``fun f() = Foo()`` declares nothing, and ``Unit`` is no
type a call is made on. A property writes no key: the pass reads the return
type of the producing call's TARGET, and a property is a call's target only
when it holds a function, whose result its type does not name.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin

_SOURCE = (
    "package a\n\n"
    "class Response {\n"
    "    class Builder\n"
    "    fun builder(): Response.Builder = Builder()\n"
    "    fun owners(): List<Owner> = listOf()\n"
    "    fun maybe(): Call? = null\n"
    "    fun nothing() {}\n"
    "    fun unit(): Unit {}\n"
    "    fun inferred() = Builder()\n"
    "    fun callback(): (Int) -> String = { it.toString() }\n"
    "    suspend fun later(): Call = Call()\n"
    "    val prop: Call = Call()\n"
    "    constructor(x: Int)\n"
    "}\n"
    "class Owner\n"
    "class Call\n"
    "fun String.ext(n: Int): Map<String, List<Int>> = mapOf()\n"
    "fun top(): Array<String> = arrayOf()\n"
)


def _symbols(tmp_path: Path) -> dict[str, Symbol]:
    (tmp_path / "A.kt").write_text(_SOURCE)
    return {s.name: s for s in analyze_kotlin(tmp_path).symbols}


def test_the_declared_return_type_is_written_as_the_source_writes_it(tmp_path: Path) -> None:
    by_name = _symbols(tmp_path)
    written = {
        name: (by_name[name].meta or {}).get("return_type")
        for name in (
            "Response.builder", "Response.owners", "Response.maybe",
            "Response.callback", "Response.later", "ext", "top",
        )
    }
    assert written == {
        "Response.builder": "Response.Builder",
        "Response.owners": "List<Owner>",
        "Response.maybe": "Call?",
        "Response.callback": "(Int) -> String",
        "Response.later": "Call",
        # An extension's receiver is not its return type.
        "ext": "Map<String, List<Int>>",
        "top": "Array<String>",
    }
    # The signature still carries the same text: the key is read from the
    # same node, not from it.
    assert by_name["Response.owners"].signature == "(): List<Owner>"


def test_no_declared_type_unit_a_property_and_a_constructor_write_no_key(
    tmp_path: Path,
) -> None:
    by_name = _symbols(tmp_path)
    # Reach: every one of them is a symbol of the file, with meta of its own
    # where it has any.
    for name in ("Response.nothing", "Response.unit", "Response.inferred", "Response.prop"):
        assert name in by_name, sorted(by_name)
    constructors = [s for s in by_name.values() if s.kind == "constructor"]
    assert len(constructors) == 1
    for symbol in (
        by_name["Response.nothing"], by_name["Response.unit"],
        by_name["Response.inferred"], by_name["Response.prop"], constructors[0],
    ):
        assert "return_type" not in (symbol.meta or {}), symbol.name
    # Control: the property's own type is still its signature.
    assert by_name["Response.prop"].signature == "Call"
