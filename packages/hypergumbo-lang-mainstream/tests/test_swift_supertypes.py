# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""What a Swift type states of its supertypes (``meta["base_classes"]``).

A supertype name is read whole, its dotted qualifier kept: ``Swift.Decodable``
is not ``Swift``, a module name no reader can tell from a supertype.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.swift import analyze_swift


def _types(tmp_path: Path, files: dict[str, str]) -> dict[str, dict]:
    """Analyse ``files`` and return each type's meta by its name."""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_swift(tmp_path)
    return {
        s.name: dict(s.meta or {}) for s in result.symbols
        if s.kind in ("class", "struct", "enum", "protocol")
    }


class TestASupertypeNameIsReadWhole:
    def test_a_qualified_name_keeps_its_qualifier(self, tmp_path: Path) -> None:
        types = _types(tmp_path, {"A.swift": (
            "struct S: Swift.Decodable, Outer.Inner {}\n"
            "enum Outer { protocol Inner {} }\n"
        )})
        assert "S" in types
        assert types["S"]["base_classes"] == ["Swift.Decodable", "Outer.Inner"]

    def test_control_a_plain_and_a_generic_name_read_as_before(self, tmp_path: Path) -> None:
        types = _types(tmp_path, {"A.swift": (
            "class Base<T> {}\n"
            "protocol P {}\n"
            "class D: Base<Int>, P {}\n"
        )})
        assert types["D"]["base_classes"] == ["Base", "P"]
