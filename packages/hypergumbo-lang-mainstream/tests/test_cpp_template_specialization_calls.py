# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp_templates.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A call reaches the class-template specialization its types select.

The fixture has the shape of a serialization library: a traits template whose
levels inherit one another, a specialization per type at one of the levels,
and free function templates (``Get`` / ``Put``) that forward to the trait of
the type they are given. None of its names is known to the analyzer.
"""
from __future__ import annotations

import signal
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import pytest

from hypergumbo_lang_mainstream import cpp_templates
from hypergumbo_lang_mainstream.cpp import analyze_cpp
from hypergumbo_lang_mainstream.cpp_templates import OPAQUE, CppType, parse_type

_HEADER = """\
namespace io {
class Reader; class Writer;
template <class P> struct Codec;

template <typename P> void Put(Writer* w, P&& p) {
  Codec<std::remove_cvref_t<P>>::Write(w, std::forward<P>(p));
}
template <typename P> bool Get(Reader* r, P* p) {
  if constexpr (!UsesOut<P>()) { auto m = Codec<P>::Read(r); return !!m; }
  else { return Codec<P>::Read(r, p); }
}
template <typename P> Result<P> Get(Reader* r) {
  using Kept = std::remove_cv_t<P>;
  if constexpr (!UsesOut<Kept>()) { return Codec<Kept>::Read(r); }
  else { Result<Kept> p; p.Set(Codec<Kept>::Read(r, &p.Storage())); return p; }
}

template <class P> struct CodecBase;
template <> struct CodecBase<bool> {
  static void Write(Writer* w, const bool& p) {} static bool Read(Reader* r, bool* p) { return true; }
};
template <> struct CodecBase<unsigned int> {
  static void Write(Writer* w, const unsigned& p) {} static bool Read(Reader* r, unsigned* p) { return true; }
};
template <class P> struct CodecApp : CodecBase<P> {};
template <> struct CodecApp<status_t> {
  typedef status_t param_type;
  static void Write(Writer* w, const param_type& p) {}
  static bool Read(Reader* r, param_type* p) { return true; }
};
template <class T> struct CodecApp<app::Box<T>> {
  static void Write(Writer* w, const app::Box<T>& p) { Put(w, p.ref()); }
  static void Write(Writer* w, app::Box<T>&& p) { bool some = true; Put(w, some); }
  static bool Read(Reader* r, app::Box<T>* p) { return true; }
};
template <class P> struct Codec : CodecApp<P> {};
template <> struct Codec<app::Shape> {
  using param_type = app::Shape;
  static void Write(Writer* w, const param_type& p);
  static bool Read(Reader* r, param_type* p);
};
template <> struct Codec<app::Thing*> {
  static bool Read(Reader* r, app::Thing** p) { return true; }
};
template <class E, class V> struct EnumCodec {
  static bool Read(Reader* r, E* p) { return true; }
};
template <> struct Codec<app::Color> : EnumCodec<app::Color, Limits<app::Color(0), app::kLast>> {};
}
"""
_SOURCE = """\
namespace io {
void Codec<app::Shape>::Write(Writer* w, const param_type& p) { Put(w, p.mOk); }
bool Codec<app::Shape>::Read(Reader* r, param_type* p) { return Get(r, &p->mOk) && Get(r, &(p->mCode)); }
}
"""
_APP = """\
namespace app {
enum class Color { Red }; constexpr Color kLast = Color::Red;
struct Thing { int x; };
struct Base { status_t mInherited; };
struct Shape : Base { bool mOk; status_t mCode; Color mColor; bool mMany[4]; std::unique_ptr<Base> mBase; };
struct Branched {
#ifdef A
  bool mIn;
#endif
  template <class U> void f(U);
};
using Alias = status_t;
%s
}
"""


@contextmanager
def _ends() -> Iterator[None]:
    """Fail, not hang, where the analysis of a few lines does not end."""
    def expire(*_: object) -> None:
        raise AssertionError("the analysis did not end in 60 seconds")
    before = signal.signal(signal.SIGALRM, expire)
    signal.alarm(60)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def _callers(root: Path, code: str) -> dict[str, list[Optional[str]]]:
    """What the calls of each function of ``code`` reach, in the source's
    order; None for one left unresolved."""
    (root / "a.cpp").write_text(code)
    with _ends():
        result = analyze_cpp(root)
    named = {s.id: s.name for s in result.symbols}
    found: dict[str, list[Optional[str]]] = {}
    for edge in sorted(result.edges, key=lambda e: e.line):
        if edge.edge_type == "calls" and edge.src in named:
            found.setdefault(named[edge.src], []).append(named.get(edge.dst))
    return found


def _calls(root: Path, code: str) -> set[tuple[str, str]]:
    """``(caller, callee)`` of every call edge to a ``Codec`` member, and
    ``(caller, "?written")`` of one left unresolved."""
    (root / "io.h").write_text(_HEADER)
    (root / "io.cpp").write_text('#include "io.h"\n' + _SOURCE)
    (root / "app.cpp").write_text('#include "io.h"\n' + _APP % code)
    result = analyze_cpp(root)
    named = {s.id: s.name for s in result.symbols}
    found: set[tuple[str, str]] = set()
    for edge in result.edges:
        if edge.edge_type != "calls" or not edge.src.split(":")[1].endswith("app.cpp"):
            continue
        if edge.dst in named:
            found.add((named.get(edge.src, "<file>"), named[edge.dst]))
        elif "Codec" in str((edge.meta or {}).get("qualifier")):
            found.add((named.get(edge.src, "<file>"), "?" + str((edge.meta or {})["qualifier"])))
    return found


def _one(root: Path, body: str, parameters: str = "io::Reader* r, io::Writer* w") -> list[str]:
    calls = _calls(root, f"void go({parameters}) {{ {body} }}")
    return sorted(callee for caller, callee in calls if caller == "go")


@pytest.mark.parametrize(("body", "reached"), [
    # A forwarding function template, by the declared type of its argument.
    ("status_t s; io::Get(r, &s);", "CodecApp<status_t>::Read"),
    ("bool b; io::Get(r, &b);", "CodecBase<bool>::Read"),
    ("using namespace io; const status_t s = 1; Put(w, s);", "CodecApp<status_t>::Write"),
    ("app::Shape x; Get(r, &x);", "Codec<app::Shape>::Read"),  # found by the argument's namespace
    ("Alias a; io::Get(r, &a);", "CodecApp<status_t>::Read"),
    ("using Near = bool; Near b; io::Get(r, &b);", "CodecBase<bool>::Read"),
    ("typedef status_t Local; Local s; io::Get(r, &s);", "CodecApp<status_t>::Read"),
    ("Thing* t; io::Get(r, &t);", "Codec<app::Thing*>::Read"),
    ("Color c; io::Get(r, &c);", "EnumCodec::Read"),
    ("io::Put(w, true);", "CodecBase<bool>::Write"),
    ("io::Put(w, static_cast<status_t>(f()));", "CodecApp<status_t>::Write"),
    ("io::Put(w, (bool)f());", "CodecBase<bool>::Write"),
    # The argument's value category chooses among one specialization's members.
    ("app::Box<int> x; io::Put(w, x);", "CodecApp<app::Box<T>>::Write"),
    ("app::Box<int> x; io::Put(w, std::move(x));", "CodecApp<app::Box<T>>::Write"),
    # Members, through their class and its bases.
    ("Shape x; io::Get(r, &x.mCode);", "CodecApp<status_t>::Read"),
    ("Shape* x; io::Get(r, &(x->mOk));", "CodecBase<bool>::Read"),
    ("Shape x; io::Get(r, &x.mInherited);", "CodecApp<status_t>::Read"),
    ("Shape x; io::Put(w, x.mBase->mInherited);", "CodecApp<status_t>::Write"),
    ("Shape* x; io::Put(w, (*x).mOk);", "CodecBase<bool>::Write"),
    ("struct Shape x; io::Get(r, &x.mOk);", "CodecBase<bool>::Read"),
    ("Branched x; io::Get(r, &x.mIn);", "CodecBase<bool>::Read"),
    ("bool from; bool x(from); io::Get(r, &x);", "CodecBase<bool>::Read"),
    ("using Ref = bool&; Ref&& x = f(); io::Get(r, &x);", "CodecBase<bool>::Read"),
    # The type written at the call.
    ("io::Get<status_t>(r);", "CodecApp<status_t>::Read"),
    ("io::Codec<bool>::Write(w, f());", "CodecBase<bool>::Write"),
    ("io::Codec<app::Shape>::Read(r, f());", "Codec<app::Shape>::Read"),
    # The nearest declaration before the use, whatever its block.
    ("bool x; { status_t x; io::Get(r, &x); }", "CodecApp<status_t>::Read"),
    ("bool x; { status_t x; } io::Get(r, &x);", "CodecBase<bool>::Read"),
    ("for (bool x : f()) { io::Put(w, x); }", "CodecBase<bool>::Write"),
    ("for (bool& x : f()) { io::Put(w, x); }", "CodecBase<bool>::Write"),
    ("if (bool x = f()) { io::Put(w, x); }", "CodecBase<bool>::Write"),
    ("auto l = [&](bool x) { io::Put(w, x); };", "CodecBase<bool>::Write"),
    ("bool x; auto l = [&]() { io::Put(w, x); };", "CodecBase<bool>::Write"),
])
def test_a_call_reaches_the_specialization_its_types_select(
    tmp_path: Path, body: str, reached: str,
) -> None:
    assert [c for c in _one(tmp_path, body) if not c.startswith("?")] == [reached]


@pytest.mark.parametrize("body", [
    "auto s = f(); io::Get(r, &s);",
    "auto [s, t] = f(); io::Get(r, &s);",
    "bool t; { auto& [s, t] = f(); io::Get(r, &t); }",
    "bool t; for (auto& [s, t] : f()) { io::Get(r, &t); }",
    "bool t; for (auto [s, t] : f()) { io::Get(r, &t); }",
    "bool s[3]; io::Get(r, &s);",
    "Shape x; io::Get(r, &x.mMany);",
    "Shape x; io::Get(r, &x.mAbsent);",
    "Shape x; io::Get(r, &x->mOk);",
    "Shape x; io::Put(w, x.Base::mInherited);",
    "Gone x; io::Get(r, &x.mOk);",
    "struct { int x; } s; io::Get(r, &s);",
    "using Ref = bool&; Ref* x = f(); io::Put(w, *x);",
    "bool b; io::Put(w, *b);",
    "bool x; auto l = [x = f()]() { io::Put(w, x); };",
    "bool x; auto l = [](auto... x) { io::Put(w, x); };",
    "io::Put(w, f());",
    "io::Put(w, 1 + 1);",
    "io::Put(w, f() ? true : false);",
    "io::Put(w, absent);",
    "io::Put(w, this);",
    # Not declared here: it may be a typedef of a type that has its own.
    "size_t n; io::Get(r, &n);",
    # Declared, and nothing specializes the trait for it.
    "Base x; io::Get(r, &x);",
    "Thing t; io::Get(r, &t);",
    # A pointer is not its pointee, a const pointee not the plain one.
    "bool* b; io::Get(r, &b);",
    "const Thing* t; io::Get(r, &t);",
    # The branches of an ``#if`` that disagree.
    "\n#ifdef A\nbool x;\n#else\nstatus_t x;\n#endif\nio::Get(r, &x);",
    # No overload takes the count, and no such function.
    "bool b; io::Get(r, &b, 1);",
    "bool b; io::Gone(r, &b);",
    "io::Get(r);",
])
def test_a_type_the_source_does_not_give_binds_nothing(tmp_path: Path, body: str) -> None:
    assert _one(tmp_path, body) == []


def test_branches_of_an_if_that_agree_are_one_declaration(tmp_path: Path) -> None:
    """Control for the disagreeing branches above."""
    body = "\n#ifdef A\nbool x;\n#else\nbool x = true;\n#endif\nio::Get(r, &x);"
    assert _one(tmp_path, body) == ["CodecBase<bool>::Read"]


def test_a_value_category_chooses_the_overload(tmp_path: Path) -> None:
    (tmp_path / "io.h").write_text(_HEADER)
    (tmp_path / "app.cpp").write_text(_APP % (
        "void keep(io::Writer* w, app::Box<int> x) { io::Put(w, x); }\n"
        "void give(io::Writer* w, app::Box<int> x) { io::Put(w, std::move(x)); }"
    ))
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    marks = {
        by_id[e.src].name: by_id[e.dst].meta["parameters"][-1]["declarator"]
        for e in result.edges if e.dst in by_id and e.edge_type == "calls"
        and by_id[e.src].name in ("keep", "give")
    }
    assert marks == {"keep": "&", "give": "&&"}


def test_the_edge_names_the_function_template_it_goes_through(tmp_path: Path) -> None:
    (tmp_path / "io.h").write_text(_HEADER)
    (tmp_path / "app.cpp").write_text(_APP % "void go(io::Reader* r) { status_t s; io::Get(r, &s); }")
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    [edge] = [e for e in result.edges if e.dst in by_id and by_id[e.src].name == "go"]
    assert [by_id[i].name for i in edge.derived_from] == ["Get"]
    assert (edge.resolved_by, edge.evidence_type) == ("qualified", "ast_call")
    # The call of the function template itself is reported beside it.
    assert [
        (e.meta or {}).get("callee_name") for e in result.edges
        if by_id.get(e.src) is not None and by_id[e.src].name == "go" and e.dst not in by_id
    ] == ["io::Get"]


def test_a_member_function_reads_its_own_fields(tmp_path: Path) -> None:
    calls = _calls(tmp_path, (
        "struct Own { status_t mCode; void In(io::Writer* w) { io::Put(w, mCode); } void Out(io::Writer* w);\n"
        " void Par(io::Writer* w, bool mCode) { io::Put(w, mCode); } void This(io::Writer* w) { io::Put(w, this->mCode); } };\n"
        "void Own::Out(io::Writer* w) { io::Put(w, mCode); }"
    ))
    assert calls == {
        ("Own::In", "CodecApp<status_t>::Write"), ("Own::Out", "CodecApp<status_t>::Write"),
        ("Own::Par", "CodecBase<bool>::Write"), ("Own::This", "CodecApp<status_t>::Write"),
    }


def test_a_class_template_names_its_fields_types(tmp_path: Path) -> None:
    """A field of a template instance is read with the instance's arguments;
    in the template itself its parameter is no type."""
    calls = _calls(tmp_path, (
        "template <class T> struct Pair { T mFirst; bool mSecond;\n"
        " void Go(io::Writer* w) { io::Put(w, mFirst); io::Put(w, this->mSecond); } };\n"
        "void one(io::Writer* w, Pair<status_t> p) { io::Put(w, p.mFirst); }"
    ))
    assert calls == {
        ("Pair::Go", "CodecBase<bool>::Write"), ("one", "CodecApp<status_t>::Write"),
    }


def test_a_dependent_type_is_not_bound_and_lists_what_it_can_mean(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(
        "template <class T> struct Tp { static void f() {} };\n"
        "template <> struct Tp<int> { static void f() {} };\n"
        "template <> struct Tp<char> {};\n"
        "template <class T> void any() { Tp<T>::f(); }\n"
        "void one() { Tp<int>::f(); Tp<bool>::f(); Tp<word>::f(); }\n"
    )
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    assert {
        (by_id[e.src], by_id.get(e.dst, (e.meta or {}).get("qualifier"))): [
            by_id[i] for i in (e.meta or {}).get("candidates", [])]
        for e in result.edges if e.edge_type == "calls"
    } == {
        ("any", "Tp<T>"): ["Tp::f", "Tp<int>::f"],
        ("one", "Tp<int>::f"): [],
        ("one", "Tp::f"): [],  # no specialization is for ``bool``
        ("one", "Tp<word>"): ["Tp::f", "Tp<int>::f"],  # ``word`` may be ``int``
    }


def test_the_definition_of_a_member_the_class_declares(tmp_path: Path) -> None:
    """The definition is found by the specialization's name, whatever file it
    is in, and with a namespace more or less than the class was read under
    (parse recovery drops one); two definitions are not chosen among."""
    (tmp_path / "a.h").write_text(
        "namespace n { template <class T> struct Tp;\n"
        "template <> struct Tp<int> { static void f(); static void g(); static void h(); }; }\n"
    )
    (tmp_path / "b.cpp").write_text(
        "void n::Tp<int>::f() {}\nvoid m::n::Tp<int>::g() {}\nvoid n::Tp<int>::h() {}\n"
        "void go() { n::Tp<int>::f(); n::Tp<int>::g(); n::Tp<int>::h(); }\n"
    )
    (tmp_path / "c.cpp").write_text("void n::Tp<int>::h() {}\n")
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    calls = [e for e in result.edges if e.edge_type == "calls"]
    assert [by_id.get(e.dst) for e in calls] == ["n::Tp<int>::f", "m::n::Tp<int>::g", None]
    assert sorted(by_id[i] for i in calls[2].meta["candidates"]) == ["n::Tp<int>::h"] * 2


def test_a_receiver_declared_as_a_specialization(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(
        "template <class T> struct Tp { void f() {} void h() {} };\n"
        "template <> struct Tp<int> { void f() {} };\n"
        "template <class T> struct Plain { void f() {} };\n"
        "void one() { Tp<int> a; a.f(); Tp<bool>* b; b->h(); Plain<int> p; p.f(); }\n"
        "template <class T> void any(Tp<T> a) { a.f(); }\n"
    )
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    assert {
        (by_id[e.src], by_id.get(e.dst, (e.meta or {}).get("receiver_type_hint")), e.resolved_by)
        for e in result.edges if e.edge_type == "calls"
    } == {
        ("one", "Tp<int>::f", "receiver_type"), ("one", "Tp::h", "receiver_type"),
        ("one", "Plain::f", "receiver_type"), ("any", "Tp<T>", None),
    }


@pytest.mark.parametrize(("templates", "owner", "reached"), [
    # The most specialized of the partial specializations that match.
    ("template <class T> struct Q { %s }; template <class T> struct Q<T*> { %s };"
     "template <class T> struct Q<const T*> { %s };", "Q<const int*>", "Q<const T*>::f"),
    ("template <class T> struct Q { %s }; template <class T> struct Q<T*> { %s };"
     "template <class T> struct Q<const T*> { %s };", "Q<int*>", "Q<T*>::f"),
    # Neither of two is more specialized.
    ("template <class T, class U> struct Q { %s }; template <class T> struct Q<T, int> { %s };"
     "template <class T> struct Q<int, T> { %s };", "Q<int, int>", None),
    # A parameter named twice takes one type.
    ("template <class T, class U> struct Q { %s }; template <class T> struct Q<T, T> { %s };",
     "Q<int, int>", "Q<T, T>::f"),
    ("template <class T, class U> struct Q { %s }; template <class T> struct Q<T, T> { %s };",
     "Q<int, bool>", "Q::f"),
    # Default arguments, from the declaration that writes them.
    ("template <class T, class U = int, int N = 3> struct Q;"
     "template <class T, class U, int N> struct Q { %s };"
     "template <class T> struct Q<T, int, 3> { %s };", "Q<bool>", "Q<T, int, 3>::f"),
    ("template <class T, class U> struct Q { %s }; template <> struct Q<int, int> { %s };",
     "Q<int>", None),
    # A condition is not judged: whether it holds decides the answer.
    ("template <class T, class U = void> struct Q { %s };"
     "template <class T> struct Q<T, std::enable_if_t<is<T>>> { %s };", "Q<int>", None),
    ("template <class T> struct Q { %s }; template <class T> requires(is<T>) struct Q<T*> { %s };",
     "Q<int*>", None),
    ("template <class T> struct Q { %s }; template <ns::Some T> struct Q<T*> { %s };", "Q<int*>", None),
    ("template <class T> struct Q { %s }; template <template <class> class C, class T>"
     "struct Q<C<T>> { %s };", "Q<V<int>>", None),
    # An explicit specialization wins over a condition.
    ("template <class T> struct Q { %s }; template <ns::Some T> struct Q<T*> { %s };"
     "template <> struct Q<int*> { %s };", "Q<int*>", "Q<int*>::f"),
    # A pack, an array, two branches, a missing primary.
    ("template <class... Ts> struct Q { %s }; template <class T, class... Ts>"
     "struct Q<V<T, Ts...>> { %s };", "Q<V<int, bool, int>>", "Q<V<T, Ts...>>::f"),
    ("template <class... Ts> struct Q { %s }; template <class T, class... Ts>"
     "struct Q<V<T, Ts...>> { %s };", "Q<V<>>", "Q::f"),
    ("template <class T /* the key */, class... Ts> struct Q { %s };"
     "template <> struct Q<int> { %s };", "Q<int>", "Q<int>::f"),
    ("template <class T> struct Q { %s }; template <class T, int N> struct Q<T[N]> { %s };",
     "Q<int>", "Q::f"),
    ("template <class T> struct Q { %s };\n#ifdef A\ntemplate <> struct Q<int> { %s };\n#else\n"
     "template <> struct Q<int> { %s };\n#endif\n", "Q<int>", None),
    ("template <class T> struct Q; template <> struct Q<int> { %s };", "Q<bool>", None),
    ("template <class T> struct Q { %s }; template <class R, class A> struct Q<R(A)> { %s };",
     "Q<int>", None),
    ("template <class T> struct Q { %s }; template <> struct Q<V<int>> { %s };", "Q<V<int, int>>", None),
    # A specialization that inherits another one of the template.
    ("template <class T> struct Q; template <class T> struct Q<V<T>> { %s };"
     "template <class T> struct Q<W<T>> : Q<V<T>> {};", "Q<W<int>>", "Q<V<T>>::f"),
    # A member brought in by a using-declaration is declared, its definition not read.
    ("template <class T> struct Q { %s }; template <> struct Q<int> : B { using B::f; };", "Q<int>", None),
])
def test_which_specialization(tmp_path: Path, templates: str, owner: str, reached: str | None) -> None:
    (tmp_path / "a.cpp").write_text(
        "template <class... A> struct V {};\n"
        + templates.replace("%s", "static void f() {}") + f"\nvoid go() {{ {owner}::f(); }}\n"
    )
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    assert [by_id.get(e.dst) for e in result.edges if e.edge_type == "calls"] == [reached]


def test_aliases_that_do_not_settle_a_type(tmp_path: Path) -> None:
    calls = _calls(tmp_path, (
        "\n#ifdef A\nusing Either = bool;\n#else\nusing Either = status_t;\n#endif\n"
        "template <class T> using Same = T;\n"
        "status_t here; bool ok = io::Get(nullptr, &here); bool no = io::Get(nullptr, &absent);\n"
        "typedef struct { int x; } Plain; typedef bool Row[4]; typedef const bool Fixed;\n"
        "void a(io::Writer* w, Either x) { io::Put(w, x); }\n"
        "void b(io::Writer* w, Same<bool> x) { io::Put(w, x); }\n"
        "void c(io::Writer* w, Plain x) { io::Put(w, x); }\n"
        "void d(io::Writer* w, Row x) { io::Put(w, x); }\n"
        "void e(io::Writer* w, Fixed x) { io::Put(w, x); }\n"
        "template <class T> void f(io::Writer* w, typename T::Inner x, T* y) { io::Put(w, x); io::Put(w, *y); }\n"
    ))
    assert calls == {("e", "CodecBase<bool>::Write"), ("<file>", "CodecApp<status_t>::Read")}


def test_an_alias_that_names_itself_is_read_once(tmp_path: Path) -> None:
    """``typedef struct Foo Foo;`` (C's idiom), declared in both branches of
    an ``#if``, names the class; ``typedef Bar Bar;`` and two aliases of each
    other name nothing. Each is read once: followed to its 24 levels, a name
    with two declarations doubles the work at every level."""
    assert _callers(tmp_path, (
        "#ifdef X\ntypedef struct Foo Foo;\n#else\ntypedef struct Foo Foo;\n#endif\n"
        "#ifdef X\ntypedef Bar Bar;\n#else\ntypedef Bar *Bar;\n#endif\n"
        "#ifdef X\ntypedef Two One;\n#else\ntypedef const Two One;\n#endif\n"
        "#ifdef X\ntypedef One Two;\n#else\ntypedef const One Two;\n#endif\n"
        "template <class P> struct Tr;\n"
        "template <> struct Tr<Foo*> { static void W() {} };\n"
        "template <> struct Tr<int> { static void W() {} };\n"
        "void a() { Tr<Foo*>::W(); }\nvoid b() { Tr<struct Foo*>::W(); }\n"
        "void c() { Tr<Bar>::W(); }\nvoid d() { Tr<One>::W(); }\n"
    )) == {"a": ["Tr<Foo*>::W"], "b": ["Tr<Foo*>::W"], "c": [None], "d": [None]}


def test_two_names_can_be_one_type(tmp_path: Path) -> None:
    """``int`` may be the ``int32_t`` that has a specialization one level
    above its own, and ``long`` the ``int64_t``; no platform's ``int64_t`` is
    ``int``'s or ``bool``'s type. A name nothing declares may be a typedef of
    an integer or of a ``void*`` (``Handle``), so ``short`` and ``void*`` are
    not settled below it; between two such names only the specialization that
    names the type answers."""
    calls = _callers(tmp_path, (
        "typedef long long int64_t;\n"  # what one platform's header says
        "namespace io {\nstruct W;\nstruct Shape {}; enum Color { Red };\n"
        "template <class P> struct Base { static void m() {} };\n"
        "template <> struct Base<int> { static void m() {} };\n"
        "template <> struct Base<long> { static void m() {} };\n"
        "template <> struct Base<bool> { static void m() {} };\n"
        "template <> struct Base<float> { static void m() {} };\n"
        "template <> struct Base<short> { static void m() {} };\n"
        "template <> struct Base<void*> { static void m() {} };\n"
        "template <> struct Base<nsresult> { static void m() {} };\n"
        "template <class P> struct Base<P*> { static void m() {} };\n"
        "template <class P> struct Base<List<P>> { static void m() {} };\n"
        "template <class P> struct Fixed : Base<P> {};\n"
        "template <> struct Fixed<int32_t> { static void m() {} };\n"
        "template <> struct Fixed<std::int64_t> { static void m() {} };\n"
        "template <class P> struct Top : Fixed<P> {};\n"
        "template <> struct Top<Handle> { static void m() {} };\n"
        "template <class P, class Q> struct Same { static void m() {} };\n"
        "template <class P> struct Same<P, P> { static void m() {} };\n"
        "template <class P> struct Std { static void m() {} };\n"
        "template <class C> struct Std<std::basic_string<C>> { static void m() {} };\n"
        "template <class P> struct Alias { static void m() {} };\n"
        "template <class P> struct Alias<std::enable_if_t<P>> { static void m() {} };\n"
        "template <class P> void put(P p) { Top<P>::m(); }\n"
        "void n1(int x) { put(x); }\nvoid n2() { Fixed<int>::m(); }\nvoid n3() { Fixed<long>::m(); }\n"
        "void n4() { Top<short>::m(); }\nvoid n5() { Top<void*>::m(); }\nvoid n6() { Top<Other>::m(); }\n"
        "void n7() { Same<int, int32_t>::m(); }\nvoid n8() { Std<std::string>::m(); }\n"
        "void n9() { Alias<int>::m(); }\nvoid n10() { Top<std::underlying_type_t<Color>>::m(); }\n"
        "void n11() { Same<Handle, Other>::m(); }\nvoid n12() { Top<Other*>::m(); }\n"
        "void y1() { Fixed<int32_t>::m(); }\nvoid y2(std::int64_t x) { put(x); }\n"
        "void y3() { Fixed<bool>::m(); }\nvoid y4(bool x) { put(x); }\nvoid y5(nsresult x) { put(x); }\n"
        "void y6() { Top<List<Other>>::m(); }\nvoid y7() { Top<float>::m(); }\n"
        "void y8() { Same<int, int64_t>::m(); }\nvoid y9() { Same<int, int>::m(); }\n"
        "void y10() { Base<Shape>::m(); }\nvoid y11() { Std<std::vector<int>>::m(); }\n"
        "void y14() { Fixed<int64_t>::m(); }\n"
        "void y12() { Same<uint32_t, int64_t>::m(); }\nvoid y13() { Base<Shape*>::m(); }\n"
        "}\n"
    ))
    assert {c: r for c, r in calls.items() if c[0] in "ny"} == {
        **{f"n{n}": [None] for n in range(2, 13)}, "n1": [None],
        "y1": ["Fixed<int32_t>::m"], "y2": ["Fixed<std::int64_t>::m", None],
        "y3": ["Base<bool>::m"], "y4": ["Base<bool>::m", None], "y5": ["Base<nsresult>::m", None],
        "y6": ["Base<List<P>>::m"], "y7": ["Base<float>::m"], "y8": ["Same::m"], "y9": ["Same<P, P>::m"],
        "y10": ["Base::m"], "y11": ["Std::m"], "y12": ["Same::m"],
        "y14": ["Fixed<std::int64_t>::m"], "y13": ["Base<P*>::m"],
    }


def test_one_member_can_be_specialized_alone(tmp_path: Path) -> None:
    """``template <> void Tp<int>::f() {}`` is ``f`` for ``int``, whatever
    class declares it; the other members stay the primary template's. One
    whose definition is not in the tree is not the primary's either."""
    calls = _callers(tmp_path, (
        "namespace n {\n"
        "template <class T> struct Tp { static void f() {} void g() {} static void h(); static void k() {} };\n"
        "template <> struct Tp<char> { static void f() {} };\n"
        "template <> void Tp<int>::f() {}\ntemplate <> void Tp<int>::g() {}\n"
        "template <> void Tp<int>::h();\ntemplate <> void Tp<int>::h() {}\n"
        "template <> void Tp<int>::k();\ntemplate <> void Tp<Word>::g() {}\n"
        "template <class T> struct Two : Tp<T> {};\n"
        "template <class T> struct Only { static void f() {} };\n}\n"
        "template <> void n::Only<int>::f() {}\ntemplate <> void None<int>::f() {}\n"
        "void a() { n::Tp<int>::f(); }\nvoid b() { n::Tp<int> t; t.g(); }\n"
        "void c() { n::Tp<int>::h(); }\nvoid d() { n::Tp<int>::k(); }\n"
        "void e() { n::Tp<bool>::f(); }\nvoid f() { n::Tp<long> t; t.g(); }\n"
        "void g() { n::Two<int>::f(); }\nvoid h() { n::Only<int>::f(); }\n"
        "void i() { n::Only<bool>::f(); }\n"
    ))
    assert calls == {
        "a": ["Tp<int>::f"], "b": ["Tp<int>::g"], "c": ["Tp<int>::h"], "d": [None],
        "e": ["Tp::f"], "f": [None],  # ``Word`` may be ``long``
        "g": [None],  # left to the linkers: ``Two`` has no specialization
        "h": ["n::Only<int>::f"], "i": ["Only::f"],
    }


def test_another_namespaces_member_is_not_the_one_declared(tmp_path: Path) -> None:
    """``Tr<int>::W`` is declared and not defined here; ``x::Tr<int>::W`` is
    another class's."""
    assert _callers(tmp_path, (
        "template <class P> struct Tr;\ntemplate <> struct Tr<int> { static void W(int); };\n"
        "namespace x {\ntemplate <class P> struct Tr;\n"
        "template <> struct Tr<int> { static void W(int) {} };\n}\n"
        "void a() { Tr<int>::W(1); }\nvoid b() { x::Tr<int>::W(1); }\n"
    )) == {"a": [None], "b": ["Tr<int>::W"]}


def test_a_name_can_be_a_bases(tmp_path: Path) -> None:
    """In a class a name is looked up in its bases before the namespaces
    around it, and so is the function a call names. A template instance's
    typedef of its own parameter is no type here, nor is any member of a
    template with specializations."""
    calls = _callers(tmp_path, (
        "namespace io {\nstruct W;\n"
        "template <class P> struct Tr { static void m() {} };\n"
        "template <> struct Tr<int> { static void m() {} };\n"
        "template <> struct Tr<bool> { static void m() {} };\n"
        "template <class P> void Put(W* w, const P& p) { Tr<P>::m(); }\n"
        "struct Hides { void Put(W* w, int x) {} }; struct Below : Hides {};\n"
        "struct K : Below { void k1(W* w, int x) { Put(w, x); } };\n"
        "}\nnamespace app {\nusing Id = int; using Other = int; using Third = int; using Item = int; using Plain = int;\n"
        "struct Base { using Id = bool; struct Deep {}; }; struct Mid : Base {};\n"
        "template <class T> struct Of { using Other = T; using Plain = bool; };\n"
        "template <class T> struct Sp { using Third = bool; }; template <> struct Sp<int> {};\n"
        "template <class T> struct Dep : Of<T> { void n1(io::W* w, Plain x) { io::Put(w, x); } };\n"
        "struct L { using Item = bool; }; struct R { using Item = int; };\n"
        "template <class T> struct D : Mid, Of<int>, Sp<bool>, L, R, Gone {\n"
        "Id mId;\n"
        "void d1(io::W* w) { io::Put(w, mId); }\nvoid d2(io::W* w, Id x) { io::Put(w, x); }\n"
        "void d3(io::W* w, Other x) { io::Put(w, x); }\nvoid d4(io::W* w, Plain x) { io::Put(w, x); }\n"
        "void d5(io::W* w, Third x) { io::Put(w, x); }\nvoid d6(io::W* w, Item x) { io::Put(w, x); }\n"
        "void d7(io::W* w, Deep x) { io::Put(w, x); }\nvoid d8(io::W* w, app::Id x) { io::Put(w, x); }\n"
        "};\nstruct Loop : Loop::In { struct In : Loop {}; void l1(io::W* w, Id x) { io::Put(w, x); } };\n"
        "void free(io::W* w, Id x) { io::Put(w, x); }\n"
        "template <class T> struct Holds : Of<int> { Other mOther; Plain mPlain; };\n"
        "void n2(io::W* w, Holds<bool> x) { io::Put(w, x.mOther); }\n"
        "void n3(io::W* w, Holds<int> x) { io::Put(w, x.mPlain); }\n}\n"
    ))
    found = {c.rpartition("::")[2]: [x for x in r if x] for c, r in calls.items()}
    assert {c: r for c, r in found.items() if c not in ("Put", "k1")} == {
        "d1": ["Tr<bool>::m"], "d2": ["Tr<bool>::m"], "d3": [], "d4": ["Tr<bool>::m"], "d5": [],
        "d6": [], "d7": ["Tr::m"], "d8": ["Tr<int>::m"], "l1": ["Tr<int>::m"], "n1": ["Tr<int>::m"],
        "n2": [], "n3": ["Tr<bool>::m"],
        "free": ["Tr<int>::m"],
    }
    assert found["k1"] in ([], ["Hides::Put"])


def test_an_arguments_namespace_can_have_a_better_function(tmp_path: Path) -> None:
    """A call looks in the namespaces of its arguments' types as well: their
    own, their bases', their template arguments'. C++ prefers the plain
    ``app::Put``."""
    calls = _callers(tmp_path, (
        "namespace io {\nstruct W; template <class T> struct Box {};\n"
        "template <class P> struct Tr { static void m() {} };\n"
        "template <> struct Tr<int> { static void m() {} };\n"
        "template <class P> void Put(W* w, const P& p) { Tr<P>::m(); }\n}\n"
        "namespace app {\nstruct Shape { struct Inner {}; };\nvoid Put(io::W* w, const Shape& s) {}\n}\n"
        "namespace far { struct Round : app::Shape {}; struct Plain {}; }\n"
        "namespace io {\n"
        "void a(W* w, app::Shape x) { Put(w, x); }\nvoid b(W* w, app::Shape::Inner x) { Put(w, x); }\n"
        "void c(W* w, far::Round x) { Put(w, x); }\nvoid d(W* w, Box<app::Shape> x) { Put(w, x); }\n"
        "void e(W* w, far::Plain x) { Put(w, x); }\nvoid f(W* w, int x) { Put(w, x); }\n}\n"
        "void g(io::W* w, app::Shape x) { io::Put(w, x); }\n"
    ))
    assert {c: [x for x in r if x] for c, r in calls.items() if c != "Put"} == {
        "a": [], "b": [], "c": [], "d": [], "e": ["Tr::m"], "f": ["Tr<int>::m"], "g": ["Tr::m"],
    }


def test_a_value_is_its_number_not_its_spelling(tmp_path: Path) -> None:
    """``G<0x10>`` is ``G<16>``. A constant's value is not read: where the
    template has a specialization for one, a number may be it."""
    assert _callers(tmp_path, (
        "enum Kind { kA, kB }; constexpr int kSize = 4;\n"
        "template <int N> struct G { static void m() {} };\n"
        "template <> struct G<kSize> { static void m() {} };\n"
        "template <> struct G<16> { static void m() {} };\n"
        "template <int N> struct H { static void m() {} };\n"
        "template <> struct H<010> { static void m() {} };\n"
        "template <> struct H<true> { static void m() {} };\n"
        "template <bool B> struct F { static void m() {} };\n"
        "template <> struct F<false> { static void m() {} };\n"
        "void a() { G<0x10>::m(); }\nvoid b() { G<16u>::m(); }\nvoid c() { G<kSize>::m(); }\n"
        "void d() { G<4>::m(); }\nvoid e() { G<kA>::m(); }\nvoid f() { H<8>::m(); }\n"
        "void g() { H<1>::m(); }\nvoid h() { F<true>::m(); }\nvoid i() { F<false>::m(); }\n"
        "void j() { H<false>::m(); }\nvoid k() { H<0x>::m(); }\nvoid l() { F<kTrait<int>>::m(); }\n"
    )) == {
        "a": ["G<16>::m"], "b": ["G<16>::m"], "c": ["G<kSize>::m"], "d": [None], "e": [None],
        "f": ["H<010>::m"], "g": [None], "h": ["F::m"], "i": ["F<false>::m"],
        "j": ["H::m"],  # ``H<true>`` is ``H<1>``, not ``H<8>`` or ``H<0>``
        "k": [None], "l": [None],
    }


def test_a_default_argument_is_read_on_both_sides(tmp_path: Path) -> None:
    """``Tr<char>`` is ``Tr<char, int>``, written so in the specialization or
    in the call. A default that computes a value (``std::is_enum_v<T>``) may
    be the one a specialization is for."""
    assert _callers(tmp_path, (
        "struct Shape {}; struct Round {};\n"
        "template <class A, class B = int> struct Tr { static void m() {} };\n"
        "template <> struct Tr<char> { static void m() {} };\n"
        "template <> struct Tr<bool, bool> { static void m() {} };\n"
        "template <> void Tr<float>::m() {}\n"
        "template <class A, bool B = std::is_enum_v<A>, class C = int> struct Va { static void m() {} };\n"
        "template <class A> struct Va<A, true> { static void m() {} };\n"
        "template <class A, class... B> struct Pa { static void m() {} };\n"
        "template <class... B> struct Pa<char, B...> { static void m() {} };\n"
        "template <bool B, int N> struct Li { static void m() {} };\n"
        "template <> struct Li<std::is_enum_v<int>, 1> { static void m() {} };\n"
        "template <> struct Li<kOn, 2> { static void m() {} };\n"
        "template <> struct Ext<int> { static void m() {} };\n"  # its defaults are not in the tree
        "template <> struct Ext<int, bool> { static void m() {} };\n"
        "void o() { Ext<char, int>::m(); }\nvoid p() { Ext<int, bool>::m(); }\n"
        "void a() { Tr<char>::m(); }\nvoid b() { Tr<char, int>::m(); }\nvoid c() { Tr<bool>::m(); }\n"
        "void d() { Tr<bool, bool>::m(); }\nvoid e() { Tr<float, int>::m(); }\n"
        "void f() { Va<Shape>::m(); }\nvoid g() { Va<Shape, true>::m(); }\nvoid h() { Va<Shape, false>::m(); }\n"
        "void i() { Pa<char>::m(); }\nvoid j() { Pa<char, int, int>::m(); }\nvoid k() { Pa<Shape, int>::m(); }\n"
        "void l() { Li<true, 1>::m(); }\nvoid m() { Li<true, 2>::m(); }\nvoid n() { Li<true, 3>::m(); }\n"
    )) == {
        "a": ["Tr<char>::m"], "b": ["Tr<char>::m"], "c": ["Tr::m"], "d": ["Tr<bool, bool>::m"],
        "e": ["Tr<float>::m"], "f": [None], "g": ["Va<A, true>::m"], "h": ["Va::m"],
        "i": ["Pa<char, B...>::m"], "j": ["Pa<char, B...>::m"], "k": ["Pa::m"],
        "l": [None], "m": [None], "n": ["Li::m"], "o": [None],
        "p": ["Ext<int, bool>::m"],
    }


def _work(root: Path, monkeypatch: pytest.MonkeyPatch, name: str, code: str) -> int:
    """How often the analysis of ``code`` calls the function ``name``."""
    owner = cpp_templates.CppTemplates if hasattr(cpp_templates.CppTemplates, name) else cpp_templates
    made, calls = getattr(owner, name), [0]

    def counted(*args: object, **more: object) -> object:
        calls[0] += 1
        return made(*args, **more)
    with monkeypatch.context() as patch:
        patch.setattr(owner, name, counted)
        _callers(root, code)
    return calls[0]


def test_the_work_is_not_specializations_times_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each type is matched once, against the patterns it can be: with every
    specialization and every call counted, four times the source is four
    times the work (a scan per call makes it sixteen)."""
    def code(n: int) -> str:
        return (
            "struct W; template <class P> struct Tr;\n"
            "template <class P> void put(W* w, const P& p) { Tr<P>::m(w, p); }\n"
            "template <class T> struct Tr<T*> { static void m(W*, T* const&) {} };\n"
        ) + "".join(
            f"struct T{n} {{}};\ntemplate <> struct Tr<T{n}> {{ static void m(W*, const T{n}&) {{}} }};\n"
            f"template <> struct Tr<Far{n}> {{ static void m(W*, const Far{n}&) {{}} }};\n"
            f"template <class T> struct Tr<Box<T, T{n}>> {{ static void m() {{}} }};\n"
            f"void g{n}(W* w, Box<int, int> x) {{ put(w, x); }}\n"
            f"void f{n}(W* w, T{n} x, T{n}* y) {{ put(w, x); put(w, y); Tr<T{n}>::m(w, x); Tr<U{n}>::m(w, x); }}\n"
            for n in range(n))
    small, large = (_work(tmp_path, monkeypatch, "_unify", code(n)) for n in (20, 80))
    assert small > 40 and large < 5 * small


def test_the_work_is_not_declarations_times_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The declarations of a function's body are read once, whatever the
    number of calls that look a name up in them."""
    def code(n: int) -> str:
        return (
            "struct W; template <class P> struct Tr { static void m(W*, const P&) {} };\n"
            "template <> struct Tr<bool> { static void m(W*, const bool&) {} };\n"
            "template <class P> void put(W* w, const P& p) { Tr<P>::m(w, p); }\n"
            "void go(W* w) {\n"
        ) + "".join(f"using A{n} = bool; A{n} x{n}; put(w, x{n});\n" for n in range(n)) + "}\n"
    for name in ("_declared", "_aliases_of"):
        small, large = (_work(tmp_path, monkeypatch, name, code(n)) for n in (20, 80))
        assert small > 20 and large < 5 * small


def test_a_functions_own_types(tmp_path: Path) -> None:
    """A type alias or a class declared in a function is not the one of its
    name outside; the branches of an ``#if`` can disagree about either."""
    calls = _callers(tmp_path, (
        "using Id = int; struct Shape {}; struct Round {};\n"
        "template <class P> struct Tr { static void m() {} };\n"
        "template <> struct Tr<int> { static void m() {} };\n"
        "template <> struct Tr<Shape> { static void m() {} };\n"
        "template <> struct Tr<Round> { static void m() {} };\n"
        "template <class P> void put(const P& p) { Tr<P>::m(); }\n"
        "void a(Id x) { put(x); }\nvoid b() { using Id = bool; Id x; put(x); }\n"
        "void c() {\n#ifdef X\nusing Id = bool;\n#else\nusing Id = char;\n#endif\nId x; put(x); }\n"
        "void d() { struct Shape { int y; }; Shape x; put(x); }\nvoid e(Shape x) { put(x); }\n"
        "void f() { { using Id = bool; } Id x; put(x); }\nvoid g() { enum Round { kA }; Round x; put(x); }\n"
        "void h() { Id x; { Shape x; put(x); } put(x); }\n"
        "struct Shape k(struct Shape x) { struct Shape y = x; put(y); }\n"
        "void i() { int x, *y; auto [p, q] = two(); put(*y); put(p); }\n"
        "void j() { for (Shape x : all()) put(x); for (auto [x, y] : all()) put(x); }\n"
    ))
    assert {c: [x for x in r if x] for c, r in calls.items() if c != "put"} == {
        "a": ["Tr<int>::m"], "b": ["Tr::m"], "c": [], "d": [], "e": ["Tr<Shape>::m"],
        "f": ["Tr<int>::m"], "g": [], "h": ["Tr<Shape>::m", "Tr<int>::m"], "i": ["Tr<int>::m"],
        "j": ["Tr<Shape>::m"], "k": ["Tr<Shape>::m"],
    }


def test_a_walk_the_source_makes_endless_ends(tmp_path: Path) -> None:
    """Base classes that never end (``e1`` .. ``e4``), types that double at
    each alias (``e5``; a function's: ``e12``) or default argument (``e6``), arguments and
    expressions nested thousands deep (``e7`` .. ``e9``), a long ``#elif``
    chain in a class body (``e10``), 300 base classes (``e11``, ``e13``),
    names each looked up in the bases of another class (``e14`` .. ``e18``): no answer, and at once. Within the
    bounds the same shapes are answered (``a1`` .. ``a3``)."""
    doubled = "typedef int A0;\n" + "".join(
        f"typedef P<A{n}, A{n}> A{n + 1};\n" for n in range(60))
    defaults = ", ".join(f"class T{n + 1} = P<T{n}, T{n}>" for n in range(60))
    deep = "P<" * 4000 + "int" + ", int>" * 4000
    inner = "(" * 1500 + "x" + ")" * 1500
    chain = "#if C0\nint x0;\n" + "".join(f"#elif C{n}\nint x{n};\n" for n in range(1, 300))
    calls = _callers(tmp_path, (
        "template <class A, class B> struct P {}; template <class... A> struct Q {};\n" + doubled +
        "template <class T> struct Two : Two<T*>, Two<T**> {};\n"
        "template <> struct Two<void> { static void m() {} };\n"
        "template <class T> struct Wide : Wide<P<T, T>> {};\n"
        "template <> struct Wide<void> { static void m() {} };\n"
        "template <class T> struct Self : Self<T> {};\n"
        "template <> struct Self<void> { static void m() {} };\n"
        "template <class T> struct Far : Far<T*> {};\n"
        "template <> struct Far<int***> { static void m() {} };\n"
        "template <class T> struct Tr { static void m() {} };\n"
        "template <> struct Tr<void> { static void m() {} };\n"
        "template <> struct Tr<bool> { static void m() {} };\n"
        f"template <class T0, {defaults}> struct Many {{ static void m() {{}} }};\n"
        "template <> struct Many<void> { static void m() {} };\n"
        "template <class T> struct Top { static void m() {} };\n"
        "template <class T> struct Left : Top<T> {}; template <class T> struct Right : Top<T> {};\n"
        "template <class T> struct Diamond : Left<T>, Right<T> {};\n"
        "template <> struct Diamond<void> {};\n"
        "template <class T> void put(T x) { Tr<T>::m(); }\n"
        f"template <> struct Tr<char> {{\n{chain}#endif\nstatic void m() {{}}\n}};\n"
        "void e1() { Two<int>::m(); }\nvoid e2() { Wide<int>::m(); }\n"
        "void e3() { Self<int>::m(); }\nvoid e4() { Far<char>::m(); }\n"
        "void e5() { Tr<A60>::m(); }\nvoid e6() { Many<int>::m(); }\n"
        f"void e7() {{ Tr<{deep}>::m(); }}\n"
        f"void e8(bool x) {{ put({inner}); }}\n"
        f"void e9(bool x) {{ put({'std::move(' * 200}x{')' * 200}); }}\n"
        "void e10() { Tr<char>::m(); }\n"
        "struct C0 { static void m() {} };\n"
        + "".join(f"struct C{n + 1} : C{n} {{}};\n" for n in range(300)) +
        "template <class T> struct Last : C300 {}; template <> struct Last<void> {};\n"
        "template <class T> struct Near : C9 {}; template <> struct Near<void> {};\n"
        "void e12() { using B0 = int; "
        + "".join(f"using B{n + 1} = Q<{', '.join([f'B{n}'] * 8)}>; " for n in range(60)) + "Tr<B60>::m(); }\n"
        "using Id = bool; struct C301 : C300 { void e13(Id x) { put(x); } };\n"
        "struct C10a : C9 { void a5(Id x) { put(x); } };\n"
        "struct L0 { using Id0 = bool; }; "
        + "".join(f"struct L{n + 1} : L{n} {{ using Id{n + 1} = Id{n}; }}; " for n in range(200)) +
        "struct Lx : L200 { void e14(Id200 x) { put(x); } };\n"
        + "".join(f"struct M{n} : N{n} {{ " for n in range(120)) +
        "void e15(Id x) { put(x); }" + " };" * 120 + "\n"
        + "".join(f"struct {c}{n + 1} : {c}{n}::T {{ using T = {c}{n + 1}; }}; "
                  for c, count in (("X", 200), ("Y", 3)) for n in range(count)) +
        "struct Xx : X200::T { void e16(Id x) { put(x); } void e17() { Tr<Id>::m(); }"
        " void e18(bool x) { put(x); } };\n"
        "struct Yy : Y3::T { void a8(Id x) { put(x); } };\n"
        "void q6(C301 x) { put(x); }\n"
        "struct U0 { struct Up { using Id = int; }; "
        + "".join(f"struct U{n + 1} : N {{ " for n in range(8)) +
        "struct Deep : Up { void a7(Id x) { put(x); } };" + " };" * 9 + "\n"
        "void e11() { Last<int>::m(); }\nvoid a4() { Near<int>::m(); }\n"
        "void a1() { Far<int>::m(); }\nvoid a2(bool x) { put(((x))); }\n"
        "void a3() { Diamond<int>::m(); }\n"
    ))
    assert {c: r for c, r in calls.items() if c[0] == "a"} == {
        "a1": ["Far<int***>::m"], "a2": ["Tr<bool>::m", None], "a3": ["Top::m"],
        "a4": ["C0::m"]}
    assert (calls["e10"], calls["e6"]) == (["Tr<char>::m"], ["Many::m"])
    assert all(set(calls[f"e{n}"]) == {None} for n in (*range(1, 6), 7, 8, 9, 11, 12))
    assert set(calls["Lx::e14"]) == {None} and "Tr::m" in calls["q6"]
    assert [r for c, r in calls.items() if c.endswith("::a7")] == [["Tr::m", None]]
    assert [r for c, r in calls.items() if c.endswith(("::e15", "::a8"))] == [["Tr<bool>::m", None]] * 2
    assert all(set(calls[f"Xx::e{n}"]) == {None} for n in (16, 17, 18))
    assert set(calls["C301::e13"]) == {None} and "Tr<bool>::m" in calls["C10a::a5"]


def test_names_come_from_the_files_using_declarations(tmp_path: Path) -> None:
    (tmp_path / "io.h").write_text(_HEADER)
    (tmp_path / "app.h").write_text(_APP % "")
    (tmp_path / "b.cpp").write_text(
        "using app::Shape; using io::Get; using namespace other; using namespace app;\n"
        "struct K { using B::m; };\n"
        "void a(io::Reader* r) { Shape x; Get(r, &x); }\n"
        "void b(io::Reader* r) { Color c; Get(r, &c); }\n"
        "void c(io::Reader* r) { ::app::Shape x; ::io::Get(r, &x); }\n"
    )
    (tmp_path / "c.cpp").write_text(
        "namespace p { struct Two {}; } namespace q { struct Two {}; }\n"
        "using namespace p; using namespace q;\n"
        "void d(io::Writer* w, Two x) { io::Put(w, x); }\n"
    )
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    assert {
        (by_id[e.src], by_id[e.dst]) for e in result.edges
        if e.edge_type == "calls" and e.dst in by_id and by_id[e.src] in "abcd"
    } == {("b", "EnumCodec::Read")}  # ``Shape``'s member has no definition in this tree


def test_an_overload_or_a_member_of_the_name_is_not_the_template(tmp_path: Path) -> None:
    """C++ prefers a plain function to a template, and a member function of
    the caller's class hides a free one."""
    calls = _calls(tmp_path, (
        "template <class P> void Put2(io::Writer* w, const P& p, int n = 0) { io::Codec<P>::Write(w, p); }\n"
        "void a(io::Writer* w, bool b) { Put2(w, b); }\n"
        "template <class P> void Put3(io::Writer* w, const P& p) { io::Codec<P>::Write(w, p); }\n"
        "void Put3(io::Writer*, bool);\n"
        "void c(io::Writer* w, bool b) { Put3(w, b); }\n"
        "struct K { void Put2(io::Writer* w, bool b); void d(io::Writer* w, bool b) { Put2(w, b); } };\n"
        "template <class P> void Put4(io::Writer* w, P a, P b) { io::Codec<P>::Write(w, a); }\n"
        "void e(io::Writer* w, bool a, status_t b) { Put4(w, a, b); Put4(w, a, a); }\n"
        "template <class P> void Put5(io::Writer* w, P a) { io::Codec<P>::Write(w, a); io::Codec<P>::Read(w, a); }\n"
        "void g(io::Writer* w, bool a) { Put5(w, a); }\n"
        "template <class P> void Put6(io::Writer* w, P a) { io::Codec<bool>::Write(w, true); }\n"
        "void h(io::Writer* w, bool a) { Put6(w, a); }\n"
        "template <class... P> void Put7(io::Writer* w, P... a) { io::Codec<P>::Write(w, a); }\n"
        "void i(io::Writer* w, bool a) { Put7(w, a); Put7(w, a, a); }\n"
    ))
    assert {c for c in calls if len(c[0]) == 1 and not c[1].startswith("?")} == {
        ("a", "CodecBase<bool>::Write"), ("e", "CodecBase<bool>::Write"),
    }


@pytest.mark.parametrize(("text", "read"), [
    ("const ns::Box<T, 3>*", CppType("ns::Box", (CppType("T"), CppType("3")), "*", True)),
    ("long unsigned int", CppType("unsigned long")),
    ("signed", CppType("int")),
    ("unsigned char", CppType("unsigned char")),
    ("long long int", CppType("long long")),
    ("long double", CppType("long double")),
    ("T* const&", CppType("T", None, "*&")),
    ("::ns::T volatile", CppType("::ns::T")),
    ("F<R(A, B)>", CppType("F", (OPAQUE,))),
    ("F<T[3], B>", CppType("F", (CppType("[]"), CppType("B")))),
    ("T[3]", CppType("[]")),
    ("auto", OPAQUE), ("Tp<T>::Inner", OPAQUE), ("R(A)", OPAQUE), ("", OPAQUE),
    ("decltype(x)", OPAQUE),
])
def test_a_type_as_written(text: str, read: CppType) -> None:
    assert parse_type(text) == read
