# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""An out-of-class member of a class template is named by the template,
not by its parameters (WI-rosog, decision C9).

``template <class T> int A<T>::get() { .. }`` was the method ``A<T>::get``:
renaming the template parameter (``U``) renamed the method and moved its
stable id, and its in-class siblings are ``A::f``. It is now ``A::get``. The
arguments of a SPECIALISATION are kept (``template <> int A<int>::get()``
is ``A<int>::get``, and so is a member of a partial specialisation
``A<T*>``): they are what tells the specialisations' members apart.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.cpp import analyze_cpp

_SRC = """\
template <class T> struct A { int get(); int f() { return 0; } };
template <class T> int A<T>::get() { return 1; }
template <> struct A<int> { int get(); };
int A<int>::get() { return 2; }
template <class T> struct A<T*> { int get(); };
template <class T> int A<T*>::get() { return 3; }
template <class K, class V> struct M { void put(); };
template <class K, class V> void M<K, V>::put() {}
namespace n { template <class T> struct B { void h(); }; }
template <class T> void n::B<T>::h() {}
"""


def _methods(root: Path, text: str) -> list[tuple[int, str]]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.cpp").write_text(text)
    return sorted(
        (s.span.start_line, s.name) for s in analyze_cpp(root).symbols if s.kind == "method"
    )


def test_out_of_class_template_members_drop_the_parameters(tmp_path: Path) -> None:
    assert _methods(tmp_path, _SRC) == [
        (1, "A::f"), (2, "A::get"), (4, "A<int>::get"), (6, "A<T*>::get"),
        (8, "M::put"), (10, "n::B::h"),
    ]


def test_renaming_a_template_parameter_moves_no_id(tmp_path: Path) -> None:
    def ids(root: Path, text: str) -> list:
        root.mkdir(parents=True, exist_ok=True)
        (root / "a.cpp").write_text(text)
        return sorted(s.stable_id for s in analyze_cpp(root).symbols if s.kind == "method")

    before = "template <class T> struct A { int get(); };\ntemplate <class T> int A<T>::get() { return 1; }\n"
    after = before.replace("class T", "class U").replace("A<T>", "A<U>")
    assert ids(tmp_path / "t", before) == ids(tmp_path / "u", after)


def test_non_type_pack_and_defaulted_parameters_are_the_template_s_own(tmp_path: Path) -> None:
    assert _methods(tmp_path, (
        "template <class K, size_t N, class V = int, class... Ts> struct P { void f(); };\n"
        "template <class K, size_t N, class V, class... Ts /* pack */> void P<K, N, V, Ts...>::f() {}\n"
        "template <class K> struct R { void g(); };\n"
        "template <class K> void R<int>::g() {}\n"
    )) == [(2, "P::f"), (4, "R<int>::g")]
