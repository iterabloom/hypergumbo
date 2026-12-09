# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/kotlin.py
"""A top-level extension property hashes its receiver (WI-kafum; scheme v21).

``val String.tp`` and ``val Int.tp`` at the top level of one file are two
properties, but a top-level ``val`` is minted by ``make_variable_stable_id``
over (path, name) alone, so the two tied, split only by occurrence order. A
member extension property already hashed the receiver (the field formula
writes it in front of the type). The top-level one now hashes the receiver
written the way the property's scope label writes it, in front of its name;
a top-level property with no receiver hashes what it did.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_variable_stable_id
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin


def _variables(tmp_path: Path, source: str, sub: str = "a") -> list:
    (tmp_path / sub).mkdir()
    (tmp_path / sub / "A.kt").write_text(source)
    return sorted((s for s in analyze_kotlin(tmp_path / sub).symbols if s.kind == "variable"),
                  key=lambda s: s.span.start_line)


def test_top_level_extension_properties_on_two_receivers_do_not_tie(tmp_path: Path) -> None:
    syms = _variables(tmp_path, "package p\n"
                      "val String.tp: Int get() = 1\n"
                      "val Int.tp: Int get() = 2\n"
                      "val List<String>.tp: Int get() = 3\n"
                      "val String?.tp: Int get() = 4\n")
    assert [s.name for s in syms] == ["tp"] * 4
    assert None not in [s.stable_id for s in syms]
    assert len({s.stable_id for s in syms}) == 4


def test_the_receiver_is_hashed_free_of_layout(tmp_path: Path) -> None:
    one = _variables(tmp_path, "package p\nval Map<String, Int>.tp: Int get() = 1\n", "a")
    two = _variables(tmp_path, "package p\nval Map<String,\n    Int>.tp: Int get() = 1\n", "b")
    assert one[0].stable_id == two[0].stable_id


def test_a_plain_top_level_property_keeps_its_id(tmp_path: Path) -> None:
    """Control: no receiver, the formula it had: (path, name)."""
    syms = _variables(tmp_path, "package p\nval x: Int = 1\nval String.y: Int get() = 1\n")
    assert syms[0].stable_id == make_variable_stable_id("kotlin", "A.kt", "x")
    assert syms[1].stable_id != make_variable_stable_id("kotlin", "A.kt", "y")


def test_the_receiver_is_hashed_through_the_imports(tmp_path: Path) -> None:
    """An imported and a qualified spelling of one receiver type are one
    property (WI-palus's rule, the one the property's scope label uses)."""
    one = _variables(tmp_path, "package p\nimport java.util.Date\nval Date.tp: Int get() = 1\n", "a")
    two = _variables(tmp_path, "package p\nimport java.util.Date\nval java.util.Date.tp: Int get() = 1\n", "b")
    assert one[0].stable_id == two[0].stable_id
