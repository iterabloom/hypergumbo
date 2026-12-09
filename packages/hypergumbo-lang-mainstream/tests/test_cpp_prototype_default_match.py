# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A prototype's default reaches the definition of ITS overload (WI-dujor).

``_merge_prototype_defaults`` matched a definition to the prototypes of its
qualified name by parameter count only, so with ``void g(int a = 0);`` and
``void g(int* a);`` declared in ``struct T``, the definition ``T::g(int* a)``
took the default of ``g(int a = 0)``: its ``meta["parameters"]`` said a call
may omit ``a``. A prototype whose parameters are written as the definition's
(type and declarator marks) is now the match; only when no prototype of the
count is written so (a spelling the reader does not fold: a typedef, a
using-declaration) do the same-count prototypes contribute, as before. The
merge runs after the stable id is minted, so no id moves.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _defaults(root: Path, text: str) -> dict[str, list[Any]]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.cpp").write_text(text)
    out: dict[str, list[Any]] = {}
    for s in analyze_cpp(root).symbols:
        if s.kind in ("method", "function"):
            entries = (s.meta or {}).get("parameters") or []
            sig = ",".join(f"{e.get('type')}{e.get('declarator', '')}" for e in entries)
            out[f"{s.name}({sig})"] = [e.get("default") for e in entries]
    return out


def test_another_overloads_default_stays_with_it(tmp_path: Path) -> None:
    got = _defaults(tmp_path, (
        "struct T {\n"
        "  void g(int a = 0);\n"
        "  void g(int* a);\n"
        "};\n"
        "void T::g(int a) {}\n"
        "void T::g(int* a) {}\n"
    ))
    assert got["T::g(int)"] == [True]
    assert got["T::g(int*)"] == [False]


def test_a_differently_spelled_prototype_still_contributes(tmp_path: Path) -> None:
    got = _defaults(tmp_path, (
        "typedef int I;\n"
        "struct T {\n"
        "  void h(I a, int b = 1);\n"
        "};\n"
        "void T::h(int a, int b) {}\n"
    ))
    assert got["T::h(int,int)"] == [False, True]


def test_the_matching_prototype_is_read_whatever_its_order(tmp_path: Path) -> None:
    got = _defaults(tmp_path, (
        "struct T {\n"
        "  void k(char* s);\n"
        "  void k(int a = 2);\n"
        "};\n"
        "void T::k(char* s) {}\n"
        "void T::k(int a) {}\n"
    ))
    assert got["T::k(char*)"] == [False]
    assert got["T::k(int)"] == [True]
