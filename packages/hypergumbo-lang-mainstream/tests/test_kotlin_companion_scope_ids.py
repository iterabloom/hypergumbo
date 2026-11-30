# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/kotlin.py
"""A Kotlin companion object labels the stable-id scope chain (WI-zopan; v21).

A companion member and the same-named member of its class (``companion
object { fun f() }`` beside ``fun f()``) shared the class's chain and tied,
split only by occurrence order; so did a named companion's. The companion
object is now a label, ``companion`` (the word PR #2354 put in front of a
companion member's own label, which it no longer carries). Its name is not
hashed: a class has one companion.

Each test has a control: a member outside the companion keeps its id.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.kotlin import analyze_kotlin


def _symbols(tmp_path: Path, source: str, sub: str = "a") -> list:
    (tmp_path / sub).mkdir()
    (tmp_path / sub / "A.kt").write_text(source)
    return analyze_kotlin(tmp_path / sub).symbols


def _ids(symbols: list, name: str) -> list:
    return [s.stable_id for s in sorted(symbols, key=lambda s: s.span.start_line) if s.name == name]


_CLASS = """package p
class K {
    companion object {
        fun f() { fun h() {} }
        val v: Int = 1
    }
    fun f() { fun h() {} }
    val w: Int = 2
}
class N {
    companion object Named { fun f(x: Int) = 1 }
    fun f(x: Int) = 2
}
"""


def test_a_companion_member_and_its_class_twin_do_not_tie(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, _CLASS)
    for name in ("K.f", "K.h", "N.f"):
        ids = _ids(syms, name)
        assert len(ids) == 2, name
        assert None not in ids
        assert ids[0] != ids[1], name


def test_the_class_members_keep_their_ids(tmp_path: Path) -> None:
    """Control: the class's own ``f``, its local ``h`` and its ``w`` hash what
    they hash with no companion beside them."""
    with_companion = _symbols(tmp_path, _CLASS, "a")
    without = _symbols(tmp_path, """package p
class K {
    fun f() { fun h() {} }
    val w: Int = 2
}
""", "b")
    assert _ids(with_companion, "K.f")[1] == _ids(without, "K.f")[0]
    assert _ids(with_companion, "K.h")[1] == _ids(without, "K.h")[0]
    assert _ids(with_companion, "K.w") == _ids(without, "K.w")


def test_the_companion_name_is_not_hashed(tmp_path: Path) -> None:
    one = _symbols(tmp_path, "package p\nclass K {\n    companion object A { fun g() {} }\n}\n", "a")
    two = _symbols(tmp_path, "package p\nclass K {\n    companion object B { fun g() {} }\n}\n", "b")
    plain = _symbols(tmp_path, "package p\nclass K {\n    companion object { fun g() {} }\n}\n", "c")
    assert _ids(one, "K.g") == _ids(two, "K.g") == _ids(plain, "K.g")
