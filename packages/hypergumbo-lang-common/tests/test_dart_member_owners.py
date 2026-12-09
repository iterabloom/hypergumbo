# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/dart.py
"""The members of a Dart enum, extension type and unnamed extension are
named and hashed under their owner.

``_find_enclosing_class`` and ``_dart_scope`` knew a class, a mixin and a
named extension only. An enum and an extension type were no owner, and an
unnamed extension (``extension on String``) has no name, so their methods,
getters, constructors and the locals in them were named and hashed bare: the
``m`` of two enums and of two extension types was one id before the run's
occurrence split, and so was the ``ext`` of two unnamed extensions
(WI-zahub, scheme v21). An enum and an extension type are labelled by their
name, an unnamed extension by the type it extends as written (``String``,
``List<int>``), the receiver its methods are called on. A class, mixin or
named extension keeps its label.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_common.dart import analyze_dart

_SRC = (
    "class Q {\n  int m() => 1;\n}\n"
    "enum E1 {\n  a;\n  int m() { int h() => 1; return h(); }\n  int get g => 1;\n}\n"
    "enum E2 {\n  b;\n  int m() { int h() => 1; return h(); }\n}\n"
    "extension type IdA(int v) {\n  IdA.named(this.v);\n  int m() => 1;\n}\n"
    "extension type IdB(int v) {\n  int m() => 1;\n}\n"
    "extension Named on String {\n  int ext() => 1;\n}\n"
    "extension on String {\n  int ext() => 1;\n}\n"
    "extension on List<int> {\n  int ext() => 2;\n}\n"
    "extension<T> on Map<String,\n    T> {\n  int ext() => 3;\n}\n"
    "mixin Mx {\n  int m() => 1;\n}\n"
)


def _symbols(root: Path, text: str) -> dict[str, Symbol]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.dart").write_text(text)
    return {s.name: s for s in analyze_dart(root).symbols if s.kind != "file"}


def test_members_are_named_after_their_owner(tmp_path: Path) -> None:
    found = _symbols(tmp_path / "r", _SRC)
    for name in ("E1.m", "E1.g", "E2.m", "IdA.m", "IdB.m", "IdA.IdA.named",
                 "String.ext", "List<int>.ext", "Map<String, T>.ext"):
        assert name in found, name
    assert not {"m", "g", "ext", "IdA.named"} & set(found)
    # Control: a class, a mixin and a named extension keep their labels.
    assert {"Q.m", "Mx.m", "Named.ext"} <= set(found)


def test_same_named_members_of_two_owners_do_not_tie(tmp_path: Path) -> None:
    found = _symbols(tmp_path / "r", _SRC)
    for group in (("E1.m", "E2.m", "IdA.m", "IdB.m", "Q.m", "Mx.m"),
                  ("String.ext", "List<int>.ext", "Map<String, T>.ext", "Named.ext")):
        ids = [found[n].stable_id for n in group]
        assert None not in ids and len(set(ids)) == len(ids), group
    # The locals of two enums' methods are scoped by their enum.
    locals_ = sorted((s for s in found.values() if s.name.endswith(".h")),
                     key=lambda s: s.span.start_line)
    assert [s.name for s in locals_] == ["E1.h", "E2.h"]
    assert locals_[0].stable_id != locals_[1].stable_id


def test_deleting_one_owner_moves_no_id_of_another(tmp_path: Path) -> None:
    full = _symbols(tmp_path / "f", _SRC)
    cut = _symbols(tmp_path / "c", _SRC.replace(
        "enum E1 {\n  a;\n  int m() { int h() => 1; return h(); }\n  int get g => 1;\n}\n", "").replace(
        "extension on String {\n  int ext() => 1;\n}\n", ""))
    for name in ("E2.m", "E2.h", "IdA.m", "IdB.m", "List<int>.ext", "Map<String, T>.ext"):
        assert cut[name].stable_id == full[name].stable_id, name


def test_an_unnamed_extension_label_is_layout_free(tmp_path: Path) -> None:
    one_line = _symbols(tmp_path / "a", "extension<T> on Map<String, T> {\n  int ext() => 3;\n}\n")
    assert one_line["Map<String, T>.ext"].stable_id == _symbols(tmp_path / "r", _SRC)[
        "Map<String, T>.ext"].stable_id
