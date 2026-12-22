# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp_receivers.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp_templates.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A C++ member call reaches the member the receiver's declared type has.

``->`` on a smart pointer is a call on what it points to, ``.`` one on the
pointer itself; a class of the tree that declares ``operator->`` is read, the
well-known ones are a table. The member is the one the static type or its
nearest base declares, and a member that is declared and not defined in the
tree is not replaced by the base's it hides. ``delete p`` runs a destructor.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.cpp import _cpp_body_declarations, analyze_cpp

_HEADER = """\
#include <memory>
namespace art {
class Outside;
class Shape {
 public:
  virtual ~Shape();
  virtual void Draw();
  void Move(int by) {}
  void Hidden() {}
  void Scale(int by) {}
  void Scale(double by) {}
  void Tint(int a) {}
  int& Area() { return area_; }
  const int& Area() const { return area_; }
 private:
  int area_;
};
class Circle : public Shape {
 public:
  ~Circle();
  void Draw() override;
  void Hidden();           // declared here, defined outside the tree
  void Tint(int a);        // two take one argument, one is defined here
  void Tint(const char* a) {}
  using Shape::Move;
  Circle* Next() { return this; }
  template <class T> T* As();
  std::shared_ptr<Shape> Shared();
  auto Trailing() -> Shape*;
  UNKNOWN_MACRO Shape* Marked();
  Shape* Either();
  const Shape* Either() const;
  void Log(const char* format, ...) {}
  void Log(const char* text, int level) {}
  void Print(int level, ...) {}
  void Print(const char* format, ...) {}
  void Fill(int a, int b = 0) {}
  void Fill(double a) {}
};
class Plain : public Circle {};
class Bare { public: void Go() {} };
// A smart pointer of the tree's own, and one that holds another.
template <class T> class Handle {
 public:
  T* operator->() const { return raw_; }
  T& operator*() const { return *raw_; }
  T* Raw() const { return raw_; }
  void Draw() {}
 private:
  T* raw_;
};
template <class T> class Guard {
 public:
  using Inner = Handle<T>;
  Inner operator->() { return held_; }
  Inner held_;
};
template <class T> struct Endless { Endless<T> operator->(); };
template <class T> struct NoArrow { T* p; };
template <class T> struct Special { void Draw() {} };
template <> struct Special<int> { void Draw() {} };
Circle* MakeCircle();
std::unique_ptr<Circle> MakeOwned(int size);
void Overloaded(int);
namespace deep { Shape* Find(const char* name, int hint = 0); }
}
"""
_SOURCE = """\
#include "art.h"
namespace art {
Shape::~Shape() {}
void Shape::Draw() {}
Circle::~Circle() {}
void Circle::Draw() {}
std::unique_ptr<Circle> MakeOwned(int size) { return nullptr; }
static Handle<Circle> sOnly;
class Studio : public Circle {
 public:
  void Run(std::unique_ptr<Circle> p, Handle<Circle> h, const Shape& cs, Circle* raw);
  void Look() const;
  Circle* Current() { return nullptr; }
  static Studio* Get();
  std::function<Circle*()> Move, MakeCircle;
  std::unique_ptr<Shape> shape_;
  RefPtr<Circle> circle_;
  Shape value_;
  Opaque<Circle>::Inner odd_;
  Handle<Circle> sOther;
};
void Studio::Look() const { %(look)s }
void Studio::Run(std::unique_ptr<Circle> p, Handle<Circle> h, const Shape& cs, Circle* raw) { %(run)s }
}
"""


def _tree(root: Path, run: str = "", look: str = "", more: str = "") -> None:
    (root / "art.h").write_text(_HEADER)
    (root / "art.cpp").write_text(_SOURCE % {"run": run, "look": look} + more)


def _calls(root: Path, caller: str = "Studio::Run") -> list[str]:
    """The definitions ``caller`` calls on a receiver, and ``?name`` (with the
    class that declares it, if one is named) for a call left unresolved."""
    result = analyze_cpp(root)
    named = {s.id: s for s in result.symbols}
    found: list[str] = []
    for edge in result.edges:
        meta = edge.meta or {}
        if edge.edge_type != "calls" or named.get(edge.src) is None or named[edge.src].name != caller:
            continue
        if edge.dst in named:
            if edge.resolved_by == "receiver_type":
                found.append(named[edge.dst].name)
        elif meta.get("call_construct") == "method":
            found.append("?" + str(meta["callee_name"]))
    return found


@pytest.mark.parametrize(("body", "reached"), [
    # ``->`` on a smart pointer is the pointee's, ``.`` its own member.
    ("p->Draw();", ["Circle::Draw"]),
    ("p.reset();", ["?reset"]),
    ("h->Draw();", ["Circle::Draw"]),
    ("h.Draw();", ["Handle::Draw"]),
    ("shape_->Draw();", ["Shape::Draw"]),
    ("circle_->Draw();", ["Circle::Draw"]),
    ("this->circle_->Draw();", ["Circle::Draw"]),
    ("(*p).Draw(); (*h).Draw();", ["Circle::Draw", "Circle::Draw"]),
    ("std::move(p)->Draw();", ["Circle::Draw"]),
    ("p.get()->Draw();", ["Circle::Draw", "?get"]),
    ("h.Raw()->Draw();", ["Circle::Draw", "Handle::Raw"]),
    # The tree's ``operator->`` returns another smart pointer.
    ("Guard<Circle> g; g->Draw();", ["Circle::Draw"]),
    ("NotNull<RefPtr<Circle>> n; n->Draw(); n.get()->Draw();", ["Circle::Draw", "Circle::Draw", "?get"]),
    ("std::weak_ptr<Circle> w; w.lock()->Draw();", ["Circle::Draw", "?lock"]),
    ("std::optional<Shape> o; o->Draw(); o.value().Draw();", ["Shape::Draw", "Shape::Draw", "?value"]),
    ("Maybe<std::unique_ptr<Circle>> m; (*m)->Draw();", ["Circle::Draw"]),
    # A raw pointer, a value, a reference; heads of statements.
    ("raw->Draw();", ["Circle::Draw"]),
    ("Circle c; c.Draw();", ["Circle::Draw"]),
    ("if (Handle<Circle> c = f()) { c->Draw(); }", ["Circle::Draw"]),
    ("for (Circle* c = raw; c; c = nullptr) c->Draw();", ["Circle::Draw"]),
    ("while (RefPtr<Circle> c = f()) { c->Draw(); }", ["Circle::Draw"]),
    ("for (const auto& x : f()) { RefPtr<Circle> x2 = x; x2->Draw(); }", ["Circle::Draw"]),
    ("auto l = [](Handle<Shape> h) { h->Draw(); };", ["Shape::Draw"]),
    ("sOnly->Draw();", ["Circle::Draw"]),
    # What a call returns.
    ("raw->Next()->Draw();", ["Circle::Draw", "Circle::Next"]),
    ("raw->Shared()->Draw();", ["Shape::Draw", "?Shared"]),
    ("raw->Either()->Draw();", ["Shape::Draw", "?Either"]),
    ("raw->Trailing()->Draw();", ["Shape::Draw", "?Trailing"]),
    ("art::MakeCircle()->Draw();", ["Circle::Draw"]),
    ("MakeOwned(1)->Draw();", ["Circle::Draw"]),
    ("art::MakeOwned(1)->Draw();", ["Circle::Draw"]),
    ('deep::Find("a")->Draw();', ["Shape::Draw"]),
    ("Current()->Draw();", ["Circle::Draw"]),
    ("Studio::Get()->Current()->Draw();", ["Circle::Draw", "Studio::Current"]),
    # ``auto`` with an initializer whose type is known.
    ("auto c = std::make_unique<Circle>(); c->Draw();", ["Circle::Draw"]),
    ("auto* c = raw; c->Draw();", ["Circle::Draw"]),
    ("auto& c = *raw; c.Draw();", ["Circle::Draw"]),
    ("auto c = new Circle(); c->Draw();", ["Circle::Draw"]),
    ("if (auto c = MakeOwned(1)) c->Draw();", ["Circle::Draw"]),
    ("if (auto* c = art::MakeCircle(); c) c->Draw();", ["Circle::Draw"]),
    ("const auto c = static_cast<Circle*>(f()); c->Draw();", ["Circle::Draw"]),
    # A lambda's init capture, and a smart pointer that its argument types.
    ("auto l = [c = std::move(p), &d = *raw]() { c->Draw(); d.Draw(); };", ["Circle::Draw"] * 2),
    ("auto l = [self = RefPtr{this}]() { self->Current(); };", ["Studio::Current"]),
    ("RefPtr(raw)->Draw(); RefPtr<Shape>(raw)->Draw();", ["Circle::Draw", "Shape::Draw"]),
    ("RefPtr<Shape>{raw}->Draw(); Shape{}.Draw();", ["Shape::Draw", "Shape::Draw"]),
    ("SafeRefPtr<Circle> s; s.clonePtr()->Draw();", ["Circle::Draw", "?clonePtr"]),
    # The nearest class that declares it: an inherited member, through
    # ``using`` too.
    ("raw->Move(1);", ["Shape::Move"]),
    ("Plain q; q.Draw();", ["Circle::Draw"]),
    # The overload the count, the object's ``const`` or the arguments' own
    # types settle.
    ("cs.Area(); raw->Area();", ["Shape::Area", "Shape::Area"]),
    ("double d = 1; raw->Scale(d); raw->Fill(d);", ["Shape::Scale", "Circle::Fill"]),
    ("int n = 1; const char* t; raw->Fill(n); raw->Log(t, n);", ["Circle::Fill", "Circle::Log"]),
])
def test_a_call_reaches_the_member_of_the_receivers_type(
    tmp_path: Path, body: str, reached: list[str],
) -> None:
    _tree(tmp_path, body)
    assert _calls(tmp_path) == reached


@pytest.mark.parametrize("body", [
    "auto c = f(); c->Draw();",
    "auto c = MakeOwned; c->Draw();",
    "auto [c, d] = f(); c->Draw();",
    "Circle* c; { auto c = f(); c->Draw(); }",
    "f()->Draw();",
    "f<Circle>()->Draw();",
    "(f())()->Draw();",
    "odd_->Draw();",
    "absent->Draw();",
    "Handle<Outside> o; o->Draw();",
    "Outside* o; o->Draw();",
    "RefPtr<> e; e->Draw();",
    "Circle** c; c->Draw();",
    "Circle* c[3]; c[0]->Draw();",
    "NoArrow<Circle> n; n->Draw();",
    "Endless<Circle> e; e->Draw();",
    "RefPtr{f()}->Draw(); RefPtr()->Draw();",
    "auto l = [c = f()]() { c->Draw(); };",
    "auto l = [raw]() { raw(1)->Draw(); };",
    "Vec<Circle> v; v->Draw();",
    "auto MakeCircle = f; MakeCircle()->Draw();",
    "MakeCircle()->Draw();",  # a data member hides the function
    "Studio s; s.MakeCircle()->Draw();",
    "raw->Next(1)->Draw();",
    "raw->template As<Circle>()->Draw();",
    "Overloaded(1)->Draw();",
    "h.Gone()->Draw();",
    "std::unique_ptr<Circle> q; q.release()->Draw();",
    # Which specialization an unknown type selects is not known.
    "Special<Gone> t; t.Draw();",
])
def test_a_receiver_no_declaration_types_is_left_unresolved(tmp_path: Path, body: str) -> None:
    _tree(tmp_path, body)
    found = _calls(tmp_path)
    assert "?Draw" in found and not [c for c in found if c.endswith("::Draw")], found


def test_a_macro_before_a_declaration_does_not_hide_its_type(tmp_path: Path) -> None:
    """``UNKNOWN_MACRO Shape* Marked();`` returns a ``Shape*``: the macro is
    blanked before the parse that is read."""
    _tree(tmp_path, "raw->Marked()->Draw();")
    assert "Shape::Draw" in _calls(tmp_path)


def test_a_member_of_the_class_hides_a_file_scope_variable(tmp_path: Path) -> None:
    _tree(tmp_path, "odd->Draw();", more=(
        "namespace art {\nstatic Handle<Circle> odd;\n"
        "struct Kept { Opaque<Circle>::Inner odd; void A() { odd->Draw(); } };\n"
        "struct Not { void B() { odd->Draw(); } };\n}\n"))
    assert _calls(tmp_path, "Kept::A") == ["?Draw"]
    assert _calls(tmp_path, "Not::B") == ["Circle::Draw"]


def test_the_const_overload_is_the_const_objects(tmp_path: Path) -> None:
    """``Area() const`` for a const reference, and for a member of the object
    inside a const member function; a pointer member is not const there."""
    _tree(tmp_path, "cs.Area(); raw->Area();",
          "value_.Area(); this->value_.Area(); shape_->Area(); Shape s; s.Area();")
    result = analyze_cpp(tmp_path)
    line = {s.id: s.span.start_line for s in result.symbols if s.name == "Shape::Area"}
    plain, const = sorted(line.values())

    def chosen(caller: str) -> list[int]:
        own = next(s.id for s in result.symbols if s.name == caller)
        return [line[e.dst] for e in result.edges if e.src == own and e.dst in line]

    assert chosen("Studio::Run") == [const, plain]
    assert chosen("Studio::Look") == [const, const, plain, plain]


def test_a_class_of_an_unnamed_namespace_is_its_own_files(tmp_path: Path) -> None:
    body = "void Go() {} };%s\nvoid %s(Local* p) { p->Go(); delete p; }\n"
    (tmp_path / "a.cpp").write_text("namespace { struct Local { ~Local() {} " + body % (" }", "f"))
    (tmp_path / "b.cpp").write_text("void g(Local* p) { p->Go(); delete p; }\n")
    assert _calls(tmp_path, "f") == ["Local::Go", "Local::~Local"]
    assert _calls(tmp_path, "g") == ["?Go"]


def test_a_data_member_hides_a_bases_function(tmp_path: Path) -> None:
    _tree(tmp_path, "Studio s; s.Move(1); s.Hidden();")
    assert _calls(tmp_path) == ["?Move", "?Hidden"]


def _stub(root: Path, name: str) -> dict[str, object]:
    result = analyze_cpp(root)
    (edge,) = [e for e in result.edges if (e.meta or {}).get("callee_name") == name and not e.is_resolved]
    return {**(edge.meta or {}), "module": edge.dst_ref.module_path if edge.dst_ref else None}


def test_a_declared_member_without_a_definition_names_its_class(tmp_path: Path) -> None:
    """``Circle::Hidden`` is defined outside the tree: the call is its, and
    not of the ``Shape::Hidden`` it hides."""
    _tree(tmp_path, "raw->Hidden();")
    stub = _stub(tmp_path, "Hidden")
    assert stub["module"] == "art::Circle"
    assert "receiver_type_hint" not in stub


def test_overloads_that_nothing_settles_are_candidates(tmp_path: Path) -> None:
    _tree(tmp_path, "raw->Scale(f());")
    stub = _stub(tmp_path, "Scale")
    assert len(stub["candidates"]) == 2 and stub["receiver_type_hint"] == "art::Shape"


def test_an_argument_taken_by_an_ellipsis_matches_nothing_exactly(tmp_path: Path) -> None:
    _tree(tmp_path, "int n = 1; raw->Print(n, n);")
    assert len(_stub(tmp_path, "Print")["candidates"]) == 2


def test_one_defined_overload_of_two_declared_is_not_chosen(tmp_path: Path) -> None:
    _tree(tmp_path, "raw->Tint(f());")
    assert _stub(tmp_path, "Tint")["module"] == "art::Circle"


def test_a_pointee_outside_the_tree_is_the_hint(tmp_path: Path) -> None:
    _tree(tmp_path, "RefPtr<Elsewhere> e; e->Stop();", more="Circle* g(Nowhere* n) { n->Halt(); }\n")
    assert _stub(tmp_path, "Stop")["receiver_type_hint"] == "Elsewhere"
    assert _stub(tmp_path, "Halt")["receiver_type_hint"] == "Nowhere"


def test_types_that_contain_themselves_end(tmp_path: Path) -> None:
    """Recursive templates, a base chain that grows, a fan of bases, a class
    that is its own base, and a chain of calls longer than is read."""
    chain = "raw" + "->Next()" * 60 + "->Draw();"
    _tree(tmp_path, chain, more=(
        "template <class T> struct Wrap {};\ntemplate <class T> struct Wide {};\n"
        "template <class T> struct Grow : Grow<Wrap<T>> {};\n"
        "template <class T> struct Fan : Fan<Wrap<T>>, Fan<Wide<T>> {};\n"
        "template <class T> struct Twice : Twice<Pair<T, T>> {};\n"
        "struct Self : Self {};\n"
        "void g(Grow<int> a, Fan<int> b, Self c, Twice<int> d) "
        "{ a.Go(); b.Go(); c.Go(); d.Go(); }\n"
        "void h(Fan<int>* b, Self* c) { delete b; delete c; }\n"
        "void k() { auto a0 = art::MakeCircle(); " + "".join(
            f"auto a{i + 1} = a{i}; " for i in range(60)) + "a2->Draw(); a60->Draw(); }\n"))
    assert _calls(tmp_path, "g") == ["?Go"] * 4
    assert _calls(tmp_path)[0] == "?Draw"
    assert _calls(tmp_path, "h") == []
    assert _calls(tmp_path, "k") == ["Circle::Draw", "?Draw"]


def test_a_class_the_parse_lost_a_namespace_of(tmp_path: Path) -> None:
    """A class only declared in its namespace, whose members the parse reads
    without it: still that class, unless the tree declares the other name."""
    (tmp_path / "a.h").write_text("namespace a { namespace b { class Lone; class Two; } }\nclass Two;\n")
    (tmp_path / "a.cpp").write_text(
        '#include "a.h"\nvoid Lone::Go() {}\nvoid Two::Go() {}\n'
        "namespace a { namespace b { class Kept { void Stop(); }; void Kept::Stop() {} "
        "class Far { void Stop(); }; } void Far::Stop() {}\n"
        "void f(b::Far* p, b::Kept* k) { p->Stop(); k->Stop(); } }\n")
    assert _calls(tmp_path, "f") == ["Far::Stop", "Kept::Stop"]


def test_a_function_named_as_a_smart_pointer_is_the_function(tmp_path: Path) -> None:
    """``Ref()`` is the member the class inherits, or the free function, and
    not the construction of a ``Ref`` pointer; nor is one with no argument."""
    (tmp_path / "r.cpp").write_text(
        "struct Dial { void Turn() {} void Ref() {} };\nstruct Wire { void Turn() {} };\n"
        "template <class T> struct Held { T* operator->(); T* release() { return 0; } };\n"
        "template <class T> struct Counted { Held<T> Ref(); Held<T> Ref(Wire* w);\n"
        "  template <class U> Held<T> Ref(U* u); };\n"
        "struct Lamp : Counted<Lamp> { void Glow() {} void On(Wire* w) {\n"
        "  Ref().release(); Ref()->Glow(); Ref(w)->Glow(); Ref<Wire>(w)->Turn(); } };\n"
        "Dial* Maybe(Wire* w) { return 0; }\n"
        "void f(Wire* w) { Maybe(w)->Turn(); }\nvoid g() { Ref()->Turn(); }\n"
        "void h(Wire* w) { Ref(w)->Turn(); }\n")
    assert _calls(tmp_path, "Lamp::On") == ["Held::release", "Lamp::Glow", "Lamp::Glow", "?Turn"]
    assert _calls(tmp_path, "f") == ["Dial::Turn"]
    assert _calls(tmp_path, "g") == ["?Turn"]
    assert _calls(tmp_path, "h") == ["Wire::Turn"]


def test_a_definition_is_in_the_class_its_file_names(tmp_path: Path) -> None:
    """``using namespace a::b;`` then ``void Window::Go() {}``; a definition
    whose namespace the parse lost; and a name two namespaces have."""
    (tmp_path / "w.h").write_text(
        "namespace a { namespace b {\nstruct Item { void Use() {} };\n"
        "struct Window { using Held = Item; void Go(); void Stop(); Held* item_; };\n"
        "struct Twin { void Go(); Item* item_; };\n} namespace c {\n"
        "struct Twin { void Go(); b::Item* item_; };\n} }\n")
    (tmp_path / "w.cpp").write_text(
        '#include "w.h"\nusing namespace a::b;\nvoid Window::Go() { item_->Use(); }\n')
    (tmp_path / "x.cpp").write_text(
        '#include "w.h"\nnamespace a { void Window::Stop() { item_->Use(); Held h; h.Use(); } '
        "void Twin::Go() { item_->Use(); } }\n")
    assert _calls(tmp_path, "Window::Go") == ["Item::Use"]
    assert _calls(tmp_path, "Window::Stop") == ["Item::Use", "Item::Use"]
    assert _calls(tmp_path, "Twin::Go") == ["?Use"]


def test_a_class_declared_without_a_body_has_the_members_defined(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(
        "namespace a { class Only; void Only::Go() {} Only::~Only() {}\n"
        "void f(Only* p) { p->Go(); p->Stop(); delete p; } }\n")
    result = analyze_cpp(tmp_path)
    named = {s.id: s.name for s in result.symbols}
    assert [named[e.dst] for e in result.edges if e.dst in named and e.edge_type == "calls"] == [
        "Only::Go", "Only::~Only"]


_DELETED = """\
struct Base { virtual ~Base(); };
struct Other { ~Other() {} };
struct Own : Base { ~Own() {} };
struct None : Base, Other {};
struct Undefined : Base { ~Undefined(); };
struct Empty {};
Base::~Base() {}
struct Keeper {
  ~Keeper() {}
  void Self() { delete this; }
  Own* own_;
  RefPtr<Own> ref_;
  void Go(void* v, Own* a, Own** many, Own value) {
    %s
  }
};
"""


def test_a_destructor_runs_the_ones_its_bases_write(tmp_path: Path) -> None:
    """The last thing a destructor does, defaulted or not, in its class body
    or out of it: one call per base, through a base that writes none."""
    (tmp_path / "d.cpp").write_text(
        "struct A { virtual ~A() {} }; struct B { ~B(); }; struct Via : A {}; struct D { ~D() {} };\n"
        "struct One : Via, B, Gone { ~One() override = default; };\n"
        "struct Two : A { ~Two(); D member_; };\nTwo::~Two() {}\nvoid Free() {}\nB::~B() {}\n"
        "template <class T> struct Tp : D { ~Tp() {} };\n")
    result = analyze_cpp(tmp_path)
    named = {s.id: s.name for s in result.symbols}
    assert sorted(
        (named[e.src], named[e.dst], (e.meta or {}).get("call_construct"))
        for e in result.edges if e.edge_type == "calls"
    ) == [
        ("One::~One", "A::~A", "destructor"), ("One::~One", "B::~B", "destructor"),
        ("Tp::~Tp", "D::~D", "destructor"), ("Two::~Two", "A::~A", "destructor"),
    ]


@pytest.mark.parametrize(("body", "run"), [
    ("delete a;", ["Own::~Own"]),
    ("delete[] a;", ["Own::~Own"]),
    ("::delete own_;", ["Own::~Own"]),
    ("delete static_cast<Own*>(v);", ["Own::~Own"]),
    ("a->~Own(); value.~Own();", ["Own::~Own", "Own::~Own"]),
    # No destructor written: the implicit one runs the bases'.
    ("None* n; delete n;", ["Base::~Base", "Other::~Other"]),
    # Declared and defined elsewhere, trivial, not a class, not known, a
    # pointer to a pointer, a smart pointer, another name.
    ("Undefined* u; delete u;", []),
    ("Empty* e; delete e;", []),
    ("delete v;", []),
    ("delete many;", []),
    ("delete ref_;", []),
    ("delete unknown;", []),
    ("char* c; delete[] c;", []),
    ("a->~Alias(); (f())(); unknown->~Own();", []),
    # Not read as a destruction.
    ("ref_ = nullptr; own_ = nullptr; std::unique_ptr<Own> p; p.reset();", []),
])
def test_a_delete_expression_calls_the_destructor(
    tmp_path: Path, body: str, run: list[str],
) -> None:
    (tmp_path / "d.cpp").write_text(_DELETED % body)
    result = analyze_cpp(tmp_path)
    named = {s.id: s.name for s in result.symbols}
    ends = [
        (named[e.src], named[e.dst], (e.meta or {})["call_construct"], e.evidence_type)
        for e in result.edges if e.edge_type == "calls" and "~" in named.get(e.dst, "")
        and "~" not in named[e.src]
    ]
    assert sorted(ends) == sorted(
        [("Keeper::Self", "Keeper::~Keeper", "destructor", "ast_call")]
        + [("Keeper::Go", name, "destructor", "ast_call") for name in run])


def test_the_linkers_keep_what_the_analyzer_settled(tmp_path: Path) -> None:
    """Through the whole run: the bound call, two receivers of one member name
    in one caller, and no base member for the hidden one."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _tree(repo, "p->Draw(); shape_->Draw(); raw->Hidden(); raw->Scale(f()); delete raw;")
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    reached = {
        nodes[e["dst"]]["name"] for e in data["edges"]
        if e["type"] == "calls" and nodes[e["src"]]["name"] == "Studio::Run"
        and nodes[e["dst"]]["kind"] != "external_symbol"
    }
    assert reached == {"Circle::Draw", "Shape::Draw", "Circle::~Circle"}


def _drawn(repo: Path) -> tuple[dict[str, set[str]], set[tuple[str, str]]]:
    """Of a whole run: what each function calls, and the ``(name, module)`` of
    each call left unresolved."""
    out = repo.parent / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    reached: dict[str, set[str]] = {}
    for e in data["edges"]:
        if e["type"] == "calls" and nodes[e["dst"]]["kind"] != "external_symbol":
            reached.setdefault(nodes[e["src"]]["name"], set()).add(nodes[e["dst"]]["name"])
    return reached, {
        (e["meta"]["callee_name"], (e.get("dst_ref") or {}).get("module_path", ""))
        for e in data["edges"] if e["type"] == "calls" and not e.get("is_resolved")
        and "superseded_by" not in e["meta"]
    }


def test_a_bare_call_stops_at_the_class_that_declares_the_member(tmp_path: Path) -> None:
    """``Stop()`` and ``this->Stop()`` in ``Mid``, which declares ``Stop`` and
    whose definition the tree lacks: not the ``Stop`` of its base, nor the
    free function; the call names ``Mid``. So too from a class under it. A
    member no class between declares is the base's as before."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.h").write_text(
        "namespace app {\nstruct Base { void Stop() {} void Rest() {} void Log(int) {} };\n"
        "struct Mid : Base { void Stop(); virtual void Spin(); static int Count(); void Log(int);\n"
        "  void Run(); void Wait(); };\n"
        "struct Leaf : Mid { void Turn() { Stop(); Rest(); } };\n}\n")
    (repo / "a.cpp").write_text(
        '#include "a.h"\nstatic void Stop() {}\nvoid Spin() {}\n'
        "namespace app { void Mid::Run() { Stop(); Rest(); Spin(); Count(); }\n"
        "void Mid::Wait() { this->Stop(); this->Rest(); this->Log(1); } }\n"
        "void free() { Stop(); Spin(); }\n")
    reached, left = _drawn(repo)
    assert reached["Mid::Run"] == reached["Mid::Wait"] == reached["Leaf::Turn"] == {"Base::Rest"}
    assert reached["free"] == {"Stop", "Spin"}
    assert left == {(name, "app::Mid") for name in ("Stop", "Spin", "Count", "Log")}


def test_a_member_named_with_its_class_or_with_template_is_called(tmp_path: Path) -> None:
    """``k->Base::Stop()`` runs the ``Stop`` of ``Base`` and not the one of
    ``k``'s class; ``k->template Pick<int>()`` is ``k->Pick<int>()``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.cpp").write_text(
        "struct Root { virtual void Stop() {} };\nstruct Base : Root { void Stop() {} void Lost(); };\n"
        "struct Mid : Base {};\n"
        "struct Kid : Mid { void Stop() {} template <class T> void Pick() {} ~Kid() {}\n"
        "  void Run() { this->Base::Stop(); } void Lost() {} };\n"
        "void f(Kid* k) { k->Base::Stop(); }\nvoid g(Kid& k) { k.Mid::Stop(); }\n"
        "void h(Kid* k) { k->template Pick<int>(); }\nvoid i(Kid* k) { k->Base::Lost(); }\n"
        "void j(Kid* k) { k->Kid::~Kid(); }\n")
    reached, left = _drawn(repo)
    assert reached == {
        "Kid::Run": {"Base::Stop"}, "f": {"Base::Stop"}, "g": {"Base::Stop"}, "h": {"Kid::Pick"}}
    assert left == {("Lost", "")}


def test_a_using_declaration_brings_in_the_members_of_a_base(tmp_path: Path) -> None:
    """``using Base::Act;`` beside an ``Act(int)`` of the class: each call runs
    the one that takes its arguments, two that do are a tie, and one the class
    declares again is the class's."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.cpp").write_text(
        "struct Item { void Use() {} };\n"
        "struct Base { void Act() {} void Sort(double) {} void Same(int) {} Item* Get() { return 0; } };\n"
        "struct Other { void Act() {} void Two() {} };\nstruct Third { void Two(int) {} };\n"
        "struct Kid : Base, Other, Third { using Base::Act; using Base::Sort; using Base::Same;\n"
        "  using Base::Get; using Gone::Lost; using Other::Two; using Third::Two;\n"
        "  void Act(int); void Sort(int) {} void Same(int) {} Item* Get(int); void Lost(int);\n"
        "  void In() { Act(); this->Act(); } void In2() { Act(1); } void In3() { Sort(1); } };\n"
        "struct Low : Kid { void In4() { Act(); } };\n"
        "void a(Kid* k) { k->Act(); }\nvoid b(Kid* k) { k->Act(1); }\n"
        "void c(Kid* k) { k->Sort(1.5); }\nvoid d(Kid* k) { k->Same(1); }\n"
        "void e(Kid* k) { k->Get()->Use(); }\nvoid f(Low* k) { k->Act(); }\n"
        "void g(Kid* k) { k->Lost(); }\nvoid h(Kid* k) { k->Two(); }\n")
    reached, _left = _drawn(repo)
    assert reached == {
        "Kid::In": {"Base::Act"}, "Low::In4": {"Base::Act"}, "Kid::In3": {"Kid::Sort"},
        "a": {"Base::Act"}, "f": {"Base::Act"}, "d": {"Kid::Same"},
        "e": {"Base::Get", "Item::Use"}, "h": {"Other::Two"},
    }


def test_one_member_declared_in_the_branches_of_an_if_is_one(tmp_path: Path) -> None:
    """``Kind()`` declared once for each platform and defined once; ``Both``
    and ``Both() const`` are two, of which the tree defines one."""
    (tmp_path / "a.h").write_text(
        "struct Addr {\n#ifdef WIN\n  unsigned short Kind(const char* a) const;\n#else\n"
        "  int Kind(const char *b = 0) const;\n#endif\n  int* Both();\n  const int* Both() const;\n};\n")
    (tmp_path / "a.cpp").write_text(
        '#include "a.h"\nint Addr::Kind(const char* a) const { return 0; }\n'
        "const int* Addr::Both() const { return 0; }\n"
        "void f(Addr* a) { a->Kind(0); a->Both(); }\n")
    assert _calls(tmp_path, "f") == ["Addr::Kind", "?Both"]


def test_a_function_body_is_read_once_for_its_receivers(tmp_path: Path) -> None:
    """Every receiver asks for its declaration: the body is walked for the
    first. The nearest declaration before the call is the one, and a function
    does not see another's."""
    (tmp_path / "a.cpp").write_text(
        "struct Pen; struct Ink;\nvoid f(Pen* q) {\n" + "  Pen* p;\n  p->Go();\n  q->Go();\n" * 20
        + "  Ink* p;\n  p->Go();\n}\nvoid g(Ink* p) {\n  p->Go();\n}\n")
    _cpp_body_declarations.cache_clear()
    result = analyze_cpp(tmp_path)
    hints = {
        (e.line, (e.meta or {}).get("receiver_type_hint"))
        for e in result.edges if (e.meta or {}).get("callee_name") == "Go"}
    assert _cpp_body_declarations.cache_info().misses == 2
    assert {h for line, h in hints if line < 63} == {"Pen"}
    assert {h for line, h in hints if line > 63} == {"Ink"}


@pytest.mark.parametrize("declared", [
    "static R* GetThing() { return 0; }", "namespace { R* GetThing() { return 0; } }",
])
def test_a_function_of_internal_linkage_is_its_own_files(tmp_path: Path, declared: str) -> None:
    """``GetThing`` of ``a.cpp`` is the library's: the one of ``b.cpp`` cannot
    be named there. In a header it is every includer's."""
    body = "{ GetThing()->Run(); auto p = GetThing(); p->Run(); }\n"
    (tmp_path / "r.h").write_text("struct R { void Run() {} };\n")
    (tmp_path / "a.cpp").write_text(f"#include <lib.h>\nvoid f() {body}")
    (tmp_path / "b.cpp").write_text(f'#include "r.h"\n{declared}\nvoid g() {body}')
    assert _calls(tmp_path, "f") == ["?Run", "?Run"]
    assert _calls(tmp_path, "g") == ["R::Run", "R::Run"]
    (tmp_path / "r.h").write_text(f"struct R {{ void Run() {{}} }};\n{declared}\n")
    (tmp_path / "b.cpp").unlink()
    assert _calls(tmp_path, "f") == ["R::Run", "R::Run"]


def test_a_static_forwarding_template_is_its_own_files(tmp_path: Path) -> None:
    (tmp_path / "t.h").write_text(
        "template <class T> struct Tr { static void Put(T) {} };\n"
        "template <> struct Tr<int> { static void Put(int) {} };\n")
    (tmp_path / "a.cpp").write_text('#include "t.h"\nvoid f(int n) { Send(n); }\n')
    (tmp_path / "b.cpp").write_text(
        '#include "t.h"\ntemplate <class T> static void Send(T t) { Tr<T>::Put(t); }\n'
        "void g(int n) { Send(n); }\n")
    result = analyze_cpp(tmp_path)
    names = {s.id: s.name for s in result.symbols}
    reached = {(names.get(e.src), names.get(e.dst)) for e in result.edges if e.edge_type == "calls"}
    assert ("g", "Tr<int>::Put") in reached
    assert ("f", "Tr<int>::Put") not in reached


def test_a_destructor_two_bases_share_is_called_once(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(
        "template <class T> struct B { ~B() {} };\nstruct D : B<int>, B<char> {};\n"
        "struct E : D { ~E() {} };\nvoid f(D* d) { delete d; }\n")
    result = analyze_cpp(tmp_path)
    names = {s.id: s.name for s in result.symbols}
    destroyed = [(names.get(e.src), names.get(e.dst)) for e in result.edges if e.edge_type == "calls"]
    assert destroyed.count(("f", "B::~B")) == 1
    assert destroyed.count(("E::~E", "B::~B")) == 1


@pytest.mark.parametrize("declared", [
    "struct Thing { void Run() {} };", "struct R { void Run() {} };\nusing Thing = R;",
])
def test_what_a_source_file_declares_types_no_other_files_receiver(
    tmp_path: Path, declared: str,
) -> None:
    """``Thing`` of ``a.cpp`` is the library's: ``b.cpp`` is no header, so its
    ``Thing`` cannot be named there, unless a file includes ``b.cpp``."""
    (tmp_path / "a.cpp").write_text("#include <lib.h>\nvoid f(Thing* p) { p->Run(); }\n")
    (tmp_path / "b.cpp").write_text(f"{declared}\nvoid g(Thing* p) {{ p->Run(); }}\n")
    ran = declared.split()[1] + "::Run"
    assert _calls(tmp_path, "f") == ["?Run"]
    assert _calls(tmp_path, "g") == [ran]
    (tmp_path / "c.h").write_text(
        "class Inner;\nclass Outer { Inner* held_; void Go(); };\n")
    (tmp_path / "c.cpp").write_text(
        '#include "c.h"\nclass Inner { public: void Run() {} };\nvoid Outer::Go() { held_->Run(); }\n')
    assert _calls(tmp_path, "Outer::Go") == ["Inner::Run"]
    (tmp_path / "all.cpp").write_text('#include "src/b.cpp"\n#include MACRO\n')
    assert _calls(tmp_path, "f") == [ran]


def test_a_using_declaration_in_a_function_names_its_type(tmp_path: Path) -> None:
    """``using n::R;`` in a block is the ``R`` of what follows it there, a
    template's name too, and not the one around the function."""
    (tmp_path / "a.cpp").write_text("""\
struct R { void Run() {} };
template <class T> struct Box { void Run() {} T* operator->(); };
namespace n {
struct R { void Run() {} };
template <class T> struct Box { void Run() {} T* operator->(); };
}
void f() {
  R before; before.Run();
  { using n::R; using ::n::Box; using std::swap; using namespace n;
    R inside; inside.Run();
    Box<R> box; box.Run(); box->Run(); }
  R after; after.Run();
  Box<R> box; box.Run();
}
void h() { using Box = n::R*; Box<int> odd; odd.Run(); }
""")
    result = analyze_cpp(tmp_path)
    names = {s.id: s.qualified_name for s in result.symbols}
    ran = [
        (e.line, names[e.dst]) for e in result.edges
        if e.edge_type == "calls" and e.resolved_by == "receiver_type"]
    assert sorted(ran) == [
        (8, "R::Run"), (10, "n::R::Run"), (11, "n::Box::Run"), (11, "n::R::Run"),
        (12, "R::Run"), (13, "Box::Run")]
