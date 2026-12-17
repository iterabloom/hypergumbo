# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/webidl_binding.py
"""A WebIDL member reaches the C++ method the generated binding calls.

The graphs are made by the real ``webidl`` and ``cpp`` analyzers over small
files with Gecko's shapes.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.cli  # linkers register by import side effect
from hypergumbo_core.ir import Symbol
from hypergumbo_core.linkers.inheritance import link_inheritance
from hypergumbo_core.linkers.registry import _LINKER_REGISTRY, LinkerContext, LinkerResult
from hypergumbo_core.linkers.type_hierarchy import link_type_hierarchy
from hypergumbo_core.linkers.webidl_binding import link_webidl_bindings
from hypergumbo_core.paths import to_relative_path
from hypergumbo_lang_common.webidl import analyze_webidl
from hypergumbo_lang_common.xpidl import analyze_xpidl
from hypergumbo_lang_mainstream.cpp import analyze_cpp

CACHE_WEBIDL = """\
typedef (Request or UTF8String) RequestInfo;
interface Cache {
  constructor(DOMString name);
  Promise<undefined> addAll(sequence<RequestInfo> requests);
  Promise<boolean> has(DOMString name);
  static boolean has(long count);
  attribute boolean locked;
  readonly attribute Widget widget;
  readonly attribute Gadget gadget;
  undefined nowhere();
};
"""
CONF = "DOMInterfaces = {'Cache': {'nativeType': 'mozilla::dom::cache::Cache'}}\n"
CACHE_CPP = """\
namespace mozilla::dom {
class Cache { public: void Has(const nsAString& aName) { W(); } };
class Locker {
 public:
  bool Locked() { return true; }
  void SetLocked(bool aLocked) { W(); }
  bool GetLocked() { return false; }
};
namespace cache {
class Cache final : public Locker {
 public:
  static already_AddRefed<Cache> Constructor(const GlobalObject& aGlobal, const nsAString& aName) { return nullptr; }
  already_AddRefed<Promise> AddAll(JSContext* aCx, const Sequence<OwningRequestOrUTF8String>& aRequests, CallerType aType) { return nullptr; }
  already_AddRefed<Promise> AddAll(const GlobalObject& aGlobal, nsTArray<SafeRefPtr<Request>>&& aList, CallerType aType) { return nullptr; }
  already_AddRefed<Promise> Has(const nsAString& aName, ErrorResult& aRv) { return nullptr; }
  static bool Has(const GlobalObject& aGlobal, int32_t aCount) { return true; }
  Widget* GetWidget() { return nullptr; }
  Gadget* GetGadget() { return nullptr; }
  Gadget* Gadget() { return nullptr; }
  void Unrelated() { W(); }
};
}
}
"""


def _link(root: Path, files: dict[str, str]) -> tuple[dict[str, Symbol], LinkerResult]:
    by_id, result, _ctx = _graph(root, files)
    return by_id, result


def _graph(
    root: Path, files: dict[str, str],
) -> tuple[dict[str, Symbol], LinkerResult, LinkerContext]:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    idl, xpidl, cpp = analyze_webidl(root), analyze_xpidl(root), analyze_cpp(root)
    for symbol in cpp.symbols:  # the orchestrator's normalization
        symbol.path = to_relative_path(Path(symbol.path), root)
    ctx = LinkerContext(
        repo_root=root, symbols=[*idl.symbols, *xpidl.symbols, *cpp.symbols],
        edges=[*idl.edges, *xpidl.edges, *cpp.edges],
    )
    ctx.edges.extend(link_inheritance(ctx).edges)
    return {s.id: s for s in ctx.symbols}, link_webidl_bindings(ctx), ctx


def _pairs(by_id: dict[str, Symbol], result: LinkerResult) -> set[tuple[str, int, str]]:
    return {
        (by_id[e.src].name, by_id[e.dst].span.start_line, by_id[e.dst].name)
        for e in result.edges
    }


def test_members_reach_the_native_class_of_bindings_conf(tmp_path: Path) -> None:
    by_id, result = _link(tmp_path, {
        "dom/webidl/Cache.webidl": CACHE_WEBIDL, "dom/bindings/Bindings.conf": CONF,
        "dom/cache/Cache.cpp": CACHE_CPP,
    })
    assert _pairs(by_id, result) == {
        ("Cache.constructor", 12, "Cache::Constructor"),
        ("Cache.addAll", 13, "Cache::AddAll"),  # the Sequence overload
        ("Cache.has", 15, "Cache::Has"),  # one string
        ("Cache.has", 16, "Cache::Has"),  # the static one
        # A boolean getter is Locked(); GetLocked() is something else. Both
        # methods are the base class's.
        ("Cache.locked", 5, "Locker::Locked"), ("Cache.locked", 6, "Locker::SetLocked"),
        # Widget's kind is not known: the class has only one of the two names.
        ("Cache.widget", 17, "Cache::GetWidget"),
        # gadget: it has both. nowhere: it has neither. Line 2 is another Cache.
    }
    edge = result.edges[0]
    assert edge.edge_type == "dispatches_to" and edge.evidence_type == "naming_convention"
    assert edge.meta["framework_dispatch"] == "webidl"
    assert edge.line == by_id[edge.src].span.start_line


def test_the_default_class_is_mozilla_dom(tmp_path: Path) -> None:
    by_id, result = _link(tmp_path, {
        "Cache.webidl": CACHE_WEBIDL, "dom/Cache.cpp": CACHE_CPP,
    })
    # The instance one; the static has(long) does not fit it.
    assert [(e.src.split(":")[2], by_id[e.dst].span.start_line) for e in result.edges] == [("5-5", 2)]


def test_a_mixin_member_runs_on_each_including_class(tmp_path: Path) -> None:
    body = "namespace mozilla::dom { class %s { public: void Go() { W(); } }; }\n"
    by_id, result = _link(tmp_path, {
        "A.webidl": "interface mixin M { undefined go(); }; interface A {}; interface B {};"
                    "A includes M; B includes M;",
        "a.cpp": body % "A", "b.cpp": body % "B", "c.cpp": body % "C",
    })
    assert {dst for _src, _line, dst in _pairs(by_id, result)} == {"A::Go", "B::Go"}


def test_a_test_member_never_binds_to_production_code(tmp_path: Path) -> None:
    body = "namespace mozilla::dom { class %s { public: void Go() { W(); } }; }\n"
    go = "interface %s { undefined go(); };"
    by_id, result = _link(tmp_path, {
        "dom/test/T.webidl": go % "Real" + go % "Fake",
        "dom/webidl/P.webidl": go % "OnlyInTest" + go % "Both",
        "dom/Real.cpp": body % "Real" + body % "Both",
        "dom/test/Fake.cpp": body % "Fake" + body % "OnlyInTest" + body % "Both",
    })
    assert {(by_id[e.src].name, by_id[e.dst].path) for e in result.edges} == {
        ("Fake.go", "dom/test/Fake.cpp"), ("OnlyInTest.go", "dom/test/Fake.cpp"),
        ("Both.go", "dom/Real.cpp"),
    }


def test_a_static_operation_does_not_dispatch_to_a_derived_interface(tmp_path: Path) -> None:
    by_id, _result, ctx = _graph(tmp_path, {
        "A.webidl": "interface A { static A from(); object toJSON(); };"
                    "interface B : A { static B from(); object toJSON(); };",
        "b.cpp": "class C : public B { };",
    })
    dispatch = link_type_hierarchy(ctx).edges
    assert {(by_id[e.src].name, by_id[e.dst].name) for e in dispatch} == {("A.toJSON", "B.toJSON")}
    # The C++ class B is not the WebIDL interface: its base stays an external one.
    assert [e.dst for e in ctx.edges if by_id[e.src].name == "C" and e.edge_type == "extends"] == [
        "cpp:external:0-0:B:unresolved",
    ]


def test_overloads_no_argument_tells_apart_link_nothing(tmp_path: Path) -> None:
    by_id, result = _link(tmp_path, {
        "A.webidl": "interface A { undefined go(Node a); undefined run(any a, boolean b); };",
        "a.cpp": """\
namespace mozilla::dom {
class A {
 public:
  void Go(Node& aNode) { W(); }
  void Go(Element& aElement) { W(); }
  void Run(JS::Handle<JS::Value> aValue) { W(); }
  void Run(bool aFlag, JS::Handle<JS::Value> aValue) { W(); }
};
}
""",
    })
    assert any(s.name == "A::Go" for s in by_id.values())
    assert _pairs(by_id, result) == set()
    assert result.run.silence_reason == "candidates_unresolved"


OVERLOADS = """\
namespace mozilla::dom {
class Node {
 public:
  void Go() { W(); }
  void Focus(ErrorResult& aRv) { W(); }
  void Blur() { W(); }
  void Plain() { W(); }
};
class Element : public Node {
 public:
  void Go();
  MOZ_CAN_RUN_SCRIPT void Focus(ErrorResult& aRv);
  bool Blur() MOZ_EXCLUDES(mMutex);
  NS_DECL_NSITHING
};
}
"""


def test_a_method_the_class_only_declares_hides_the_ancestors(tmp_path: Path) -> None:
    idl = ("interface Node { undefined go(); }; interface Element : Node {"
           " undefined go(); undefined focus(); undefined blur(); undefined plain(); };")
    by_id, result = _link(tmp_path, {"A.webidl": idl, "a.cpp": OVERLOADS})
    # Element's own bodies are in a file the scan lacks. Plain is inherited.
    assert _pairs(by_id, result) == {("Node.go", 4, "Node::Go"), ("Element.plain", 7, "Node::Plain")}


def test_a_deleted_method_is_never_the_one_called(tmp_path: Path) -> None:
    by_id, result = _link(tmp_path, {
        "A.webidl": "interface A { undefined go(); undefined run(); };",
        "a.cpp": """\
namespace mozilla::dom {
class Base { public: void Go() { W(); } };
class A : public Base {
 public:
  void Go() = delete;
  void Run() { W(); }
};
}
""",
    })
    # Nor is the base's, which the deleted one hides.
    assert [by_id[e.dst].name for e in result.edges] == ["A::Run"]


def test_an_interface_macro_hides_its_methods_and_an_unread_one_everything(tmp_path: Path) -> None:
    cpp = OVERLOADS.replace("public Node {", "public Node, public nsIThing {")
    webidl = "interface Element { undefined go(); undefined plain(); undefined blur(); };"
    xpidl = "[scriptable, uuid(1)] interface nsIThing { void plain(); };"
    cpp = cpp.replace("  bool Blur() MOZ_EXCLUDES(mMutex);\n", "")
    by_id, result = _link(tmp_path / "read", {
        "A.webidl": webidl, "a.cpp": cpp, "nsIThing.idl": xpidl,
    })
    assert _pairs(by_id, result) == {("Element.blur", 6, "Node::Blur")}
    by_id, result = _link(tmp_path / "unread", {"A.webidl": webidl, "a.cpp": cpp})
    assert _pairs(by_id, result) == set()


@pytest.mark.parametrize(("idl", "cpp", "linked"), [
    ("undefined f(double x, double y)", "void F(const Options& aOptions)", False),
    ("undefined f(double x, double y)", "void F(double aX, double aY)", True),
    ("undefined f(double x)", "void F(double aX, double aY)", False),
    ("undefined f(double x)", "void F(double aX, double aY = 0)", True),
    ("undefined f(Options o)", "void F(double aX)", False),
    ("undefined f(Options o)", "void F(const nsAString& aX)", False),
    ("undefined f(optional Options o = {})", "void F(const Options& aO, ErrorResult& aRv)", True),
    ("undefined f(Elsewhere o)", "void F(double aX)", True),
    ("undefined f(any a)", "void F(JSContext* aCx, JS::HandleValue aA, ErrorResult& aRv)", True),
    ("undefined f(long a)",
     "void F(int32_t a, const Maybe<nsIPrincipal*>& s, CallerType c, ErrorResult& r)", True),
    ("undefined f(Principal a)", "void F(nsIPrincipal* aPrincipal)", True),
    ("undefined f(long a)", "void F(uint32_t aA, SystemCallerGuarantee, OOMReporter& aRv)", True),
    ("DOMString f()", "void F(nsAString& aResult)", True),
    ("DOMString f()", "void F()", False),
    ("DOMString f()", "void F(const nsAString& aWhat)", False),
    ("undefined f()", "void F(nsAString& aResult)", False),
    ("Elsewhere f()", "void F(Elsewhere& aResult)", True),
    ("Elsewhere f()", "already_AddRefed<Elsewhere> F()", True),
    ("Options f()", "void F(Options& aResult)", True),
    ("Options? f()", "already_AddRefed<Options> F()", False),
    ("undefined f()", "static void F(const GlobalObject& aGlobal)", False),
    ("static undefined f()", "static void F(const GlobalObject& aGlobal, ErrorResult& aRv)", True),
    ("static undefined f()", "void F()", False),
    ("getter DOMString (unsigned long i)",
     "void IndexedGetter(uint32_t aIndex, bool& aFound, nsAString& aResult)", True),
    ("getter DOMString (unsigned long i)", "void IndexedGetter(uint32_t aIndex)", False),
    ("getter DOMString (unsigned long i)",
     "void IndexedGetter(uint32_t aIndex, nsAString& aFound, nsAString& aResult)", False),
    ("legacycaller any (long i)",
     "void LegacyCall(JSContext* aCx, JS::Handle<JS::Value> aThis, int32_t aI,"
     " JS::MutableHandle<JS::Value> aResult)", True),
    ("stringifier", "void Stringify(nsAString& aResult)", True),
    ("readonly attribute DOMString f", "void GetF(nsAString& aResult)", True),
    ("readonly attribute DOMString f", "void GetF(int32_t aWhich, nsAString& aResult)", False),
    ("readonly attribute object f",
     "void GetF(JSContext* aCx, JS::Handle<JSObject*> aObj, JS::MutableHandle<JSObject*> aResult)", True),
    ("readonly attribute sequence<Node> f", "void GetF(bool* aUseCached, nsTArray<Node>& aResult)", True),
    ("undefined f(long a)", "void F(const Sequence<int32_t>& aA)", False),
    ("undefined f(long... a)", "void F(const Sequence<int32_t>& aA)", True),
    ("undefined f(long... a)", "void F(int32_t aA)", False),
    ("undefined f(record<DOMString, long> a)", "void F(const Record<nsString, int32_t>& aA)", True),
    ("undefined f(DOMString a)", "void F(const Record<nsString, int32_t>& aA)", False),
    ("undefined f(Choice a)", "void F(const Choice& aChoice)", True),
    ("undefined f(Choice a)", "void F(const NodeOrString& aChoice)", True),
    ("undefined f(Choice a)", "void F(const Options& aChoice)", False),
    ("attribute Elsewhere f", "void SetF(double aValue, double aOther)", False),
    ("attribute boolean f", "void SetF(const nsAString& aValue)", False),
    ("attribute boolean f", "void SetF(bool aValue, ErrorResult& aRv)", True),
])
def test_a_lone_method_is_linked_only_when_the_call_fits_it(
    tmp_path: Path, idl: str, cpp: str, linked: bool,
) -> None:
    _by_id, result = _link(tmp_path, {
        "A.webidl": f"dictionary Options {{ long a; }}; typedef (Node or DOMString) Choice;"
                    f"interface A {{ {idl}; }};",
        "a.cpp": f"namespace mozilla::dom {{ class A {{ public: {cpp} {{ W(); }} }}; }}\n",
    })
    assert len(result.edges) == linked


def test_a_method_whose_parameters_are_unknown_links_nothing(tmp_path: Path) -> None:
    _by_id, result, ctx = _graph(tmp_path, {
        "A.webidl": "interface A { undefined f(); };",
        "a.cpp": "namespace mozilla::dom { class A { public: void F() { W(); } }; }\n",
    })
    assert len(result.edges) == 1
    for symbol in ctx.symbols:
        if symbol.language == "cpp" and symbol.kind == "method":
            del symbol.meta["parameters"]
    assert link_webidl_bindings(ctx).edges == []


def test_registration() -> None:
    registered = _LINKER_REGISTRY["webidl-binding-linker"]
    assert registered.activation.language_pairs == [("webidl", "cpp")]
    assert registered.priority > _LINKER_REGISTRY["inheritance-linker"].priority
