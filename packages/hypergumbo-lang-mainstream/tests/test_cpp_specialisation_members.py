# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""The members of a class-template explicit or partial specialisation have
their class (WI-rosog).

``template <> struct Tp<int> { int z() { .. } };`` names its class with a
``template_type`` (``Tp<int>``), which the type-name reader did not take: the
specialisation emitted no class, and its members were named bare (``z``) with
no owner in their scope, so ``Tp<int>``'s and ``Tp<double>``'s ``z`` tied.
The class is now named as written, arguments kept (``Tp<int>``), and its
members are ``Tp<int>::z``: the name the out-of-class definition ``int
Tp<int>::z() { .. }`` already has.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.cpp import analyze_cpp

_SPECS = """\
template <typename T> struct Tp { int z() { return 0; } };
template <> struct Tp<int> { int z() { return 1; } int f; };
template <> struct Tp<double> { int z() { return 2; } };
template <typename T> struct Tp<T*> { int z() { return 3; } };
"""


def _symbols(root: Path, text: str) -> list:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.cpp").write_text(text)
    return [s for s in analyze_cpp(root).symbols if s.kind != "file"]


def test_specialisation_members_have_their_class(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, _SPECS)
    methods = {s.name: s for s in syms if s.kind == "method"}
    assert set(methods) == {"Tp::z", "Tp<int>::z", "Tp<double>::z", "Tp<T*>::z"}
    assert len({s.stable_id for s in methods.values()}) == 4
    classes = sorted(s.name for s in syms if s.kind == "struct")
    assert classes == ["Tp", "Tp<T*>", "Tp<double>", "Tp<int>"]
    assert [s.name for s in syms if s.kind == "field"] == ["Tp<int>::f"]


def test_an_in_class_member_is_named_as_its_out_of_class_definition(tmp_path: Path) -> None:
    inside = _symbols(tmp_path / "i", "template <> struct Tp<int> { int z() { return 1; } };\n")
    outside = _symbols(tmp_path / "o", (
        "template <> struct Tp<int> { int z(); };\nint Tp<int>::z() { return 1; }\n"
    ))
    assert [s.name for s in inside if s.kind == "method"] == ["Tp<int>::z"]
    assert [s.name for s in outside if s.kind == "method"] == ["Tp<int>::z"]


def test_a_plain_class_and_the_primary_template_are_named_as_before(tmp_path: Path) -> None:
    """Control: a ``type_identifier`` name wins, so the primary template and
    a plain class keep their names (and the hash inputs they had)."""
    syms = _symbols(tmp_path, "template <typename T> struct Tp { int z() { return 0; } };\n"
                              "struct K { int z() { return 0; } };\n")
    assert sorted(s.name for s in syms) == ["K", "K::z", "Tp", "Tp::z"]


def test_a_recovered_bodiless_specialisation_head_mints_no_class(tmp_path: Path) -> None:
    """Control: a ``template_type`` names a class only with a body. A head
    the grammar could not read (``class Tp<int> fin : public B {`` parses as
    a bodiless ``class Tp<int>`` beside an ERROR) mints none, as before."""
    syms = _symbols(tmp_path, "template <> class Tp<int> fin : public B { int z() { return 1; } };\n")
    assert not any(s.kind == "class" for s in syms)
