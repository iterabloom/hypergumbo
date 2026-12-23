# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A class-template specialization keeps its arguments in every name.

``Symbol.name`` and the node id kept them; ``qualified_name``, which the
linkers bind by, dropped them, so every ``ParamTraits<X>::Read`` of a tree was
``IPC::ParamTraits::Read`` and a qualified call could bind to any of them.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.cpp import (
    _cpp_segments, _cpp_spelled_arguments, analyze_cpp,
)


def _symbols(root: Path, text: str) -> list:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.cpp").write_text(text)
    return [s for s in analyze_cpp(root).symbols if s.kind != "file"]


def _qualified(symbols: list, kind: str = "method") -> list[str]:
    return sorted(s.qualified_name for s in symbols if s.kind == kind)


_TRAITS = """\
namespace IPC {
template <class P> struct Tp { static bool Read(P* p) { return true; } };
template <> struct Tp<mozilla::ipc::Shmem> {
  static bool Read(mozilla::ipc::Shmem* p) { return true; }
  struct Inner { void Run() {} };
  int mField;
};
template <class T> struct Tp<mozilla::Maybe<T>> {
  static bool Read(mozilla::Maybe<T>* p);
};
template <class T> bool Tp<mozilla::Maybe<T>>::Read(mozilla::Maybe<T>* p) { return true; }
bool Tp<
    nsID >::Read(nsID* p) { return true; }
}
"""


def test_a_specializations_members_keep_its_arguments(tmp_path: Path) -> None:
    symbols = _symbols(tmp_path, _TRAITS)
    assert _qualified(symbols) == [
        "IPC::Tp::Read",
        "IPC::Tp<mozilla::Maybe<T>>::Read",
        "IPC::Tp<mozilla::ipc::Shmem>::Inner::Run",
        "IPC::Tp<mozilla::ipc::Shmem>::Read",
        "IPC::Tp<nsID>::Read",
    ]
    assert _qualified(symbols, "field") == ["IPC::Tp<mozilla::ipc::Shmem>::mField"]
    assert "Tp<nsID>::Read" in [s.name for s in symbols]
    assert len({s.stable_id for s in symbols}) == len({s.id for s in symbols}) == len(symbols)


def test_a_primary_templates_members_keep_the_names_they_had(tmp_path: Path) -> None:
    """Control: ``T`` is the template's own parameter, not an argument."""
    symbols = _symbols(tmp_path, (
        "namespace n { template <class T> struct Box { void put(); operator bool(); };\n"
        "template <class T> void Box<T>::put() {}\n"
        "template <class T> Box<T>::operator bool() { return true; }\n"
        "void Box::plain :: deep() {} }\n"
        "void ::n::K::rooted() {}\n"
    ))
    assert _qualified(symbols) == [
        "n::Box::operatorbool", "n::Box::plain::deep", "n::Box::put", "n::K::rooted",
    ]


def test_a_specialization_defined_from_outside_its_namespace(tmp_path: Path) -> None:
    """``template <> struct IPC::Tp<X>`` is named as one written inside
    ``namespace IPC`` is; a primary template's nested type is not. (Their
    stable ids still hash ``IPC::Tp``, scheme v21's reading: the per-file
    split pass, not the hash, keeps two of one file apart.)"""
    symbols = _symbols(tmp_path, (
        "template <> struct IPC::Tp<ns::A> { static bool Read() { return true; } };\n"
        "template <> struct IPC::Tp<ns::B> { static bool Read() { return true; } };\n"
        "template <class T> struct Out<T>::In { void go() {} };\n"
    ))
    assert _qualified(symbols, "struct") == ["IPC::Tp<ns::A>", "IPC::Tp<ns::B>", "Out::In"]
    assert _qualified(symbols) == [
        "IPC::Tp<ns::A>::Read", "IPC::Tp<ns::B>::Read", "Out::In::go",
    ]
    assert len({s.id for s in symbols}) == len(symbols)


def test_whitespace_in_the_arguments_does_not_make_a_second_name(tmp_path: Path) -> None:
    one = _symbols(tmp_path / "1", "template <> struct M<K, V*> { int go() { return 1; } };\n")
    two = _symbols(tmp_path / "2", "template <> struct M<\n    K,V * > { int go() { return 1; } };\n")
    assert [s.name for s in one] == [s.name for s in two] == ["M<K, V*>", "M<K, V*>::go"]


def test_the_one_spelling_of_the_arguments() -> None:
    for written, spelled in {
        "A<const  T *const>": "A<const T* const>",
        "A<&Foo::bar>": "A<&Foo::bar>",
        "F<R (A...)>::f": "F<R(A...)>::f",
        "A::operator<<": "A::operator<<",
        "A < int > ::operator <": "A<int>::operator <",
        "A::operator bool": "A::operator bool",
    }.items():
        assert _cpp_spelled_arguments(written) == spelled
    assert _cpp_segments("n::A<b::C>::f") == ["n", "A<b::C>", "f"]


def test_a_member_of_a_specialization_calls_its_own_member(tmp_path: Path) -> None:
    """A bare call in a specialization, in its body or out of it, is its own
    member's, not a sibling specialization's."""
    (tmp_path / "a.cpp").write_text(
        "template <> struct Tp<n::A> { static int H() { return 1; } static int R() { return H(); } static int Q(); };\n"
        "template <> struct Tp<n::B> { static int H() { return 2; } };\n"
        "int Tp<n::A>::Q() { return H(); }\n"
    )
    result = analyze_cpp(tmp_path)
    names = {s.id: s.name for s in result.symbols}
    assert sorted(
        (names[e.src], names[e.dst]) for e in result.edges if e.dst in names and e.edge_type == "calls"
    ) == [("Tp<n::A>::Q", "Tp<n::A>::H"), ("Tp<n::A>::R", "Tp<n::A>::H")]
