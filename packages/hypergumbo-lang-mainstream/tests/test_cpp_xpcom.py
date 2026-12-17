# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp_xpcom.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""Gecko's XPCOM macros: the members they declare and define, and the
members written after them (``cpp_xpcom``).

The fixtures copy the shapes of the Gecko slice: a class body with
``NS_DECL_ISUPPORTS`` and no ``;`` before a constructor, an inline
refcounted class, a cycle-collected class, and the ``.cpp`` with the
``NS_IMPL_*`` and interface-map macros under nested namespaces.
"""
from __future__ import annotations

from pathlib import Path

import tree_sitter
import tree_sitter_cpp

from hypergumbo_lang_mainstream.cpp import CppAnalyzer, _cpp_macro_respelling, analyze_cpp
from hypergumbo_lang_mainstream.cpp_xpcom import (
    XPCOM_BLANK_PREFIXES, XPCOM_MACROS, _closing_paren, _known, _split_args,
    foreign_definitions, xpcom_blanked,
    xpcom_macro_calls,
    xpcom_parse,
)

_CPP = tree_sitter.Language(tree_sitter_cpp.language())

_HEADER = """\
namespace mozilla {
class Lantern final : public nsIObserver, public nsITimerCallback {
 public:
  NS_DECL_ISUPPORTS
  NS_DECL_NSIOBSERVER
  NS_DECL_NSITIMERCALLBACK
  NS_DECL_NSIRUNNABLE
  explicit Lantern(int aX);
  void Flush() {}
 private:
  int mX;
};
class Counted {
 public:
  NS_INLINE_DECL_THREADSAFE_REFCOUNTING(Counted)
  void Go() {}
};
class Holder : public nsISupports {
 public:
  NS_DECL_CYCLE_COLLECTING_ISUPPORTS
  NS_DECL_CYCLE_COLLECTION_CLASS(Holder)
  void Run() {}
  int mY;
};
class Conn : public mozIStorageConnection {
#ifdef MOZ_THREADSAFE
  NS_DECL_THREADSAFE_ISUPPORTS
#endif
  NS_DECL_MOZISTORAGECONNECTION
  void Close() {}
};
}  // namespace mozilla
"""

_SOURCE = """\
#include "lantern.h"
namespace mozilla {

NS_IMPL_ISUPPORTS(Lantern, nsIObserver,
                  nsITimerCallback)

NS_IMPL_CYCLE_COLLECTION(Holder, mY)
NS_IMPL_CYCLE_COLLECTING_ADDREF(Holder)
NS_IMPL_CYCLE_COLLECTING_RELEASE(Holder)
NS_INTERFACE_MAP_BEGIN_CYCLE_COLLECTION(Holder)
  NS_INTERFACE_MAP_ENTRY(nsISupports)
NS_INTERFACE_MAP_END

NS_IMPL_ADDREF(Manual)
NS_IMPL_RELEASE(Manual)
#ifdef MANUAL_QI
NS_IMETHODIMP Manual::QueryInterface(REFNSIID aIID, void** aResult) { return 0; }
#else
NS_IMPL_QUERY_INTERFACE(Manual, nsIObserver)
#endif

NS_IMPL_ISUPPORTS(mozilla::Qualified, nsIObserver)
NS_IMPL_ADDREF(::Rooted)
// NS_IMPL_ISUPPORTS(Commented, nsIFoo)
void Use() { NS_IMPL_ADDREF(InAFunction) }
}  // namespace mozilla
"""


def _analyze(tmp_path: Path, files: dict[str, str]) -> dict[str, object]:
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    result = analyze_cpp(tmp_path)
    return {s.qualified_name or s.name: s for s in result.symbols}


def test_members_after_a_class_body_macro_keep_their_lines(tmp_path: Path) -> None:
    """Without the table, ``NS_DECL_CYCLE_COLLECTING_ISUPPORTS`` and the next
    macro read as one declaration and ``Holder::Run`` starts two lines early."""
    symbols = _analyze(tmp_path, {"lantern.h": _HEADER, "lantern.cpp": _SOURCE})
    run = symbols["mozilla::Holder::Run"]
    assert run.span.start_line == 22
    assert symbols["mozilla::Lantern::Flush"].span.start_line == 9
    assert symbols["mozilla::Lantern::mX"].kind == "field"


def test_class_body_declarations_are_override_facts(tmp_path: Path) -> None:
    symbols = _analyze(tmp_path, {"lantern.h": _HEADER, "lantern.cpp": _SOURCE})
    console = symbols["mozilla::Lantern"]
    assert console.meta["override_members"] == ["AddRef", "QueryInterface", "Release"]
    assert console.meta["virtual_members"] == ["AddRef", "QueryInterface", "Release"]
    # A written base spells nsIObserver and nsITimerCallback; none spells
    # nsIRunnable, so that macro records nothing.
    assert console.meta["declares_interfaces"] == ["nsIObserver", "nsITimerCallback"]
    assert symbols["mozilla::Conn"].meta["declares_interfaces"] == ["mozIStorageConnection"]
    assert symbols["mozilla::Conn::Close"].span.start_line == 30
    # A macro under #ifdef in the body counts for the class.
    assert symbols["mozilla::Conn"].meta["override_members"] == ["AddRef", "QueryInterface", "Release"]
    # Control: a class with no such macro carries no such fact.
    assert "override_members" not in (symbols["mozilla::Counted"].meta or {})
    # A declaration is no symbol: QueryInterface's is at NS_IMPL_ISUPPORTS.
    query = symbols["mozilla::Lantern::QueryInterface"]
    assert query.path.endswith("lantern.cpp")


def test_defining_macros_are_methods_at_the_macro(tmp_path: Path) -> None:
    symbols = _analyze(tmp_path, {"lantern.h": _HEADER, "lantern.cpp": _SOURCE})
    expected = {
        "mozilla::Lantern::QueryInterface": ("NS_IMPL_ISUPPORTS", 4, 5),
        "mozilla::Lantern::AddRef": ("NS_IMPL_ISUPPORTS", 4, 5),
        "mozilla::Lantern::Release": ("NS_IMPL_ISUPPORTS", 4, 5),
        "mozilla::Holder::cycleCollection::TraverseNative": ("NS_IMPL_CYCLE_COLLECTION", 7, 7),
        "mozilla::Holder::cycleCollection::Unlink": ("NS_IMPL_CYCLE_COLLECTION", 7, 7),
        "mozilla::Holder::AddRef": ("NS_IMPL_CYCLE_COLLECTING_ADDREF", 8, 8),
        "mozilla::Holder::Release": ("NS_IMPL_CYCLE_COLLECTING_RELEASE", 9, 9),
        "mozilla::Holder::QueryInterface": ("NS_INTERFACE_MAP_BEGIN_CYCLE_COLLECTION", 10, 10),
        "mozilla::Manual::AddRef": ("NS_IMPL_ADDREF", 14, 14),
        "mozilla::Manual::Release": ("NS_IMPL_RELEASE", 15, 15),
        "mozilla::Counted::AddRef": ("NS_INLINE_DECL_THREADSAFE_REFCOUNTING", 15, 15),
        "mozilla::Counted::Release": ("NS_INLINE_DECL_THREADSAFE_REFCOUNTING", 15, 15),
    }
    for name, (macro, start, end) in expected.items():
        symbol = symbols[name]
        assert symbol.kind == "method", name
        assert symbol.meta["expanded_from_macro"] == macro, name
        assert symbol.meta["runs_with_type"] == "trait_impl", name
        assert (symbol.span.start_line, symbol.span.end_line) == (start, end), name
    # The hand-written QueryInterface is kept and the other #ifdef branch's
    # macro does not double it.
    manual = [s for n, s in symbols.items() if n == "mozilla::Manual::QueryInterface"]
    assert len(manual) == 1 and "expanded_from_macro" not in (manual[0].meta or {})
    # A class argument that repeats the enclosing namespace is not doubled;
    # a ``::``-rooted one is at the global namespace.
    assert symbols["mozilla::Qualified::QueryInterface"].name == "mozilla::Qualified::QueryInterface"
    assert symbols["Rooted::AddRef"].name == "Rooted::AddRef"
    # Controls: a commented call and a call inside a function body yield nothing.
    assert not any("Commented" in n or "InAFunction" in n for n in symbols)


def test_a_macro_the_tree_defines_itself_is_not_read(tmp_path: Path) -> None:
    compat = "#define NS_IMPL_ADDREF(x) int x##_count;\n"
    symbols = _analyze(tmp_path, {
        "compat.h": compat, "lantern.h": _HEADER, "lantern.cpp": _SOURCE,
    })
    assert "mozilla::Manual::AddRef" not in symbols
    assert "mozilla::Lantern::AddRef" in symbols  # NS_IMPL_ISUPPORTS is still XPCOM's
    # XPCOM's own header defining the macro leaves it on.
    assert foreign_definitions([("xpcom/base/nsISupportsImpl.h", compat.encode())]) == frozenset()
    assert foreign_definitions([("a/compat.h", compat.encode())]) == {"NS_IMPL_ADDREF"}
    assert foreign_definitions([("a/plain.h", b"int x;\n")]) == frozenset()


def test_call_finding_edges() -> None:
    import tree_sitter
    import tree_sitter_cpp

    parser = tree_sitter.Parser(_CPP)
    source = b"NS_IMPL_ADDREF(Unclosed\nint x;\n"
    assert xpcom_macro_calls(parser.parse(source), source) == []
    assert xpcom_macro_calls(parser.parse(b"int x;\n"), b"int x;\n") == []
    source = (
        b"NS_IMPL_ISUPPORTS0(A::B)\nNS_IMPL_ADDREF(Tp<int>)\nNS_IMPL_ADDREF()\n"
        b"NS_IMPL_RELEASE(NS_IMPL_ADDREF)\n"
    )
    calls = xpcom_macro_calls(parser.parse(source), source)
    assert [c.args for c in calls] == [("A::B",), ("Tp<int>",), (), ("NS_IMPL_ADDREF",)]
    assert _split_args("a, f(b, c), T<d, e>") == ("a", "f(b, c)", "T<d, e>")
    assert XPCOM_MACROS["NS_IMPL_ISUPPORTS"].scope == "file"


def test_a_misplaced_macro_yields_nothing(tmp_path: Path) -> None:
    """A class-body macro at namespace scope, a namespace-scope one in a class
    body, a template class argument, an unnamed class: no symbol, no fact."""
    text = """\
NS_DECL_ISUPPORTS
NS_IMPL_ADDREF(Tp<int>)
class Box {
  NS_IMPL_ADDREF(Box)
  NS_DECL_NSIOBSERVER
  void Open() {}
};
struct { NS_DECL_ISUPPORTS int z; } unnamed;
"""
    symbols = _analyze(tmp_path, {"box.cpp": text})
    assert not any("AddRef" in n for n in symbols)
    assert symbols["Box::Open"].span.start_line == 6
    assert "declares_interfaces" not in (symbols["Box"].meta or {})


def test_a_class_head_macro_in_an_xpcom_file_is_respelled(tmp_path: Path) -> None:
    """``struct MOZ_STACK_CLASS Closure {`` misparses with no ``ERROR``; once
    the XPCOM calls are blanked the file has none either, so the class-head
    respelling runs whenever it adds no damage (a nested stack-only struct)."""
    text = """\
class Parent {
  NS_DECL_ISUPPORTS
  struct MOZ_STACK_CLASS Closure {
    int mCount;
    explicit Closure(int aCount) : mCount(aCount) {}
  };
};
"""
    symbols = _analyze(tmp_path, {"parent.cpp": text})
    assert symbols["Parent::Closure"].kind == "struct"
    assert symbols["Parent::Closure::mCount"].kind == "field"
    # The file without the XPCOM macro reads the same (the misread head itself
    # asks for the respelling: test_cpp_class_macro_parse.py).
    (tmp_path / "parent.cpp").write_text(text.replace("NS_DECL_ISUPPORTS", ""))
    plain = {s.qualified_name: s for s in analyze_cpp(tmp_path).symbols}
    assert plain["Parent::Closure::mCount"].kind == "field"


def test_a_nested_namespace_and_a_partly_qualified_class(tmp_path: Path) -> None:
    """``namespace mozilla::dom::depot`` is one scope label; the class argument
    ``depot::Spool`` repeats its last segment (a nested namespace)."""
    text = """\
namespace mozilla::dom::depot {
NS_IMPL_ISUPPORTS(depot::Spool, nsIInputStream);
NS_IMPL_ISUPPORTS(Other, nsIInputStream);
}
"""
    symbols = _analyze(tmp_path, {"spool.cpp": text})
    assert "mozilla::dom::depot::Spool::QueryInterface" in symbols
    assert "mozilla::dom::depot::Other::AddRef" in symbols
    assert not any("depot::depot" in name for name in symbols)


def test_a_class_defined_under_its_outer_class_name(tmp_path: Path) -> None:
    """``class Outer::Inner { NS_INLINE_DECL_REFCOUNTING(Inner) }``: the
    members are under the class's own qualified name."""
    text = """\
namespace mozilla {
class Outer { class Inner; };
class Outer::Inner {
  NS_INLINE_DECL_REFCOUNTING(Inner)
};
}
"""
    symbols = _analyze(tmp_path, {"outer.cpp": text})
    assert symbols["mozilla::Outer::Inner::AddRef"].kind == "method"


def test_the_class_info_variant(tmp_path: Path) -> None:
    """A classinfo service's shape: QueryInterface from the classinfo
    variant, beside macros outside the table that stay as they were."""
    text = """\
NS_IMPL_ADDREF(nsLanternService)
NS_IMPL_RELEASE(nsLanternService)
NS_IMPL_CLASSINFO(nsLanternService, nullptr,
                  nsIClassInfo::THREADSAFE | nsIClassInfo::SINGLETON, NS_CID)
NS_IMPL_QUERY_INTERFACE_CI(nsLanternService, nsILanternService, nsIObserver)
NS_IMPL_CI_INTERFACE_GETTER(nsLanternService, nsILanternService, nsIObserver)
"""
    symbols = _analyze(tmp_path, {"lantern_service.cpp": text})
    query = symbols["nsLanternService::QueryInterface"]
    assert query.meta["expanded_from_macro"] == "NS_IMPL_QUERY_INTERFACE_CI"
    assert query.span.start_line == 5


def test_a_respelling_that_adds_damage_is_not_kept() -> None:
    """A macro-headed member whose body starts on the next line reads whole;
    blanking the head line as a member macro would leave a stray body."""
    parser = tree_sitter.Parser(_CPP)
    source = b"class Holder {\n  NS_DECL_ISUPPORTS\n  FOO_METHOD(x)\n  { return 1; }\n};\n"
    calls = xpcom_macro_calls(parser.parse(source), source, frozenset())
    text, tree = xpcom_parse(parser, source, calls, _cpp_macro_respelling)
    assert text == xpcom_blanked(source, calls)
    assert not tree.root_node.has_error


def test_an_unreadable_file_is_skipped_by_the_pre_scan(tmp_path: Path, monkeypatch) -> None:
    """A file that cannot be read is skipped by the pre-scan as Pass 1 skips
    it, and the rest of the run is analyzed; ``max_files`` bounds the reads."""
    (tmp_path / "locked.cpp").write_text("int locked() { return 0; }\n")
    (tmp_path / "open.cpp").write_text(_SOURCE)
    (tmp_path / "open.h").write_text(_HEADER)
    real = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self.name == "locked.cpp":
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    names = {s.qualified_name for s in analyze_cpp(tmp_path).symbols}
    assert "mozilla::Lantern::QueryInterface" in names
    analyzer = CppAnalyzer()
    assert [p.rsplit("/", 1)[-1] for p, _ in analyzer._readable_files(tmp_path, None)] == [
        "open.h", "open.cpp",
    ]
    assert len(list(analyzer._readable_files(tmp_path, 1))) == 1


def test_one_analysis_finds_its_files_once(tmp_path: Path, monkeypatch) -> None:
    """The XPCOM pre-scan and pass 1 walk one list: the headers' owners are
    decided once per run, not once per walk."""
    from hypergumbo_lang_mainstream import cpp

    (tmp_path / "a.h").write_text("int f();\n")
    (tmp_path / "a.cpp").write_text('#include "a.h"\nint f() { return 1; }\n')
    walks: list[Path] = []
    real = cpp.find_cpp_files

    def counted(root: Path):
        walks.append(root)
        return real(root)

    monkeypatch.setattr(cpp, "find_cpp_files", counted)
    result = analyze_cpp(tmp_path)
    assert {s.name for s in result.symbols if s.kind == "function"} == {"f"}
    assert len(walks) == 1


def test_a_macro_name_on_a_directive_line_is_not_a_call(tmp_path: Path) -> None:
    text = """\
#undef NS_IMPL_ADDREF
#ifdef NS_DECL_FOO
class Shown { void f(); };
#endif
#if defined(NS_IMPL_ISUPPORTS) && \\
    defined(NS_DECL_ISUPPORTS)
int guarded() { return 1; }
#endif
#ifndef NS_DECL_ISUPPORTS
int other() { return 2; }
#endif
class After { public: void h() {} };
int last() { return 0; }
"""
    source = text.encode()
    assert xpcom_macro_calls(tree_sitter.Parser(_CPP).parse(source), source) == []
    crlf = source.replace(b"\n", b"\r\n")
    assert xpcom_macro_calls(tree_sitter.Parser(_CPP).parse(crlf), crlf) == []
    symbols = _analyze(tmp_path, {"directives.cpp": text})
    assert {"After::h", "last", "guarded", "other"} <= set(symbols)


def test_a_long_continued_directive_is_read_once() -> None:
    """Each table macro in a backslash-continued ``#define`` asked whether it
    is on a directive line: answered from one pass over the file's lines, not
    by walking back over the continuation lines for each (20,000 lines took
    about 30 s that way, quadratic; one pass takes a fraction of a second)."""
    import time

    lines = 20000
    source = b"#define BIG_MAP \\\n" + b"".join(
        b"  NS_INTERFACE_MAP_ENTRY(nsIFoo%d) \\\n" % i for i in range(lines)
    ) + b"  /* end */\nNS_IMPL_ADDREF(Foo)\n"
    tree = tree_sitter.Parser(_CPP).parse(source)
    began = time.process_time()
    calls = xpcom_macro_calls(tree, source)
    assert time.process_time() - began < 3.0
    assert [c.name for c in calls] == ["NS_IMPL_ADDREF"]


def test_a_macro_member_has_no_docstring(tmp_path: Path) -> None:
    text = """\
/// Docs for the class.
class Lamp : public nsIFoo {
  NS_DECL_ISUPPORTS
};

/// Comment above the impl macro.
NS_IMPL_ISUPPORTS(Lamp, nsIFoo)
/// Docs for helper.
int helper(int a) { return a; }
class Wick { public: NS_INLINE_DECL_REFCOUNTING(Wick)
  /// Docs for Run.
  void Run() {}
};
"""
    symbols = _analyze(tmp_path, {"lamp.cpp": text})
    for name in ("Lamp::QueryInterface", "Lamp::AddRef", "Wick::AddRef", "Wick::Release"):
        assert symbols[name].docstring is None, name
    assert symbols["helper"].docstring == "Docs for helper."


def test_arguments_end_at_their_own_paren(tmp_path: Path) -> None:
    """A ``)`` in a comment or a literal inside the arguments is not theirs;
    an unclosed call stops at a blank line or a bound, not the file's end."""
    assert _closing_paren(b"(M, mA /* see ) */, mB) x", 0) == 23
    assert _closing_paren(b"(M, // a )\n mB) x", 0) == 15
    assert _closing_paren(b"(M, \")\", ')') x", 0) == 13
    assert _closing_paren(b"(M, /* open", 0) == -1
    assert _closing_paren(b"(M, // open", 0) == -1
    assert _closing_paren(b"(M, \"open\n)", 0) == -1
    assert _closing_paren(b"(M, \"open", 0) == -1
    assert _closing_paren(b"(M, \"a\\\"b\")", 0) == 11
    assert _closing_paren(b"(M,\n\n mB)", 0) == -1
    assert _closing_paren(b"(a / b) x", 0) == 7
    assert _closing_paren(b"(" + b"a" * 9000 + b")", 0) == -1
    text = """\
class Hub : public nsISupports {
  NS_DECL_CYCLE_COLLECTING_ISUPPORTS
  NS_DECL_CYCLE_COLLECTION_CLASS(Hub)
  void Go();
};
NS_IMPL_CYCLE_COLLECTION(Hub, mA /* see ) */, mB)
void Hub::Go() {}
int after(int x) { return x; }
class Tail { void h(); };
"""
    symbols = _analyze(tmp_path, {"hub.cpp": text})
    assert symbols["Hub::cycleCollection::Unlink"].span.start_line == 6
    assert {"Hub::Go", "after", "Tail"} <= set(symbols)


def test_the_iid_and_weak_reference_headers_are_xpcom_s_own() -> None:
    defines = b"#define NS_INLINE_DECL_STATIC_IID(the_iid) static const nsIID& GetIID();\n"
    assert foreign_definitions([("xpcom/base/nsID.h", defines)]) == frozenset()
    assert foreign_definitions([("elsewhere/own.h", defines)]) == {"NS_INLINE_DECL_STATIC_IID"}


#: The macros XPCOM's own headers define (nsISupportsImpl.h,
#: nsCycleCollectionParticipant.h, nsIClassInfoImpl.h, nsWeakReference.h,
#: nsID.h, nsISupportsUtils.h), names only, split by what a call of each
#: does where code writes it.
_HEADER_MEMBER_MACROS = frozenset("""
NS_DECL_CYCLE_COLLECTING_ISUPPORTS NS_DECL_CYCLE_COLLECTING_ISUPPORTS_FINAL
NS_DECL_CYCLE_COLLECTING_ISUPPORTS_META NS_DECL_ISUPPORTS NS_DECL_ISUPPORTS_INHERITED
NS_DECL_ISUPPORTS_ONEVENTTARGET NS_DECL_OWNINGEVENTTARGET NS_DECL_OWNINGTHREAD
NS_DECL_THREADSAFE_ISUPPORTS NS_IMPL_ADDREF NS_IMPL_ADDREF_INHERITED
NS_IMPL_ADDREF_USING_AGGREGATOR NS_IMPL_CYCLE_COLLECTING_ADDREF
NS_IMPL_CYCLE_COLLECTING_NATIVE_ADDREF NS_IMPL_CYCLE_COLLECTING_NATIVE_RELEASE
NS_IMPL_CYCLE_COLLECTING_NATIVE_RELEASE_WITH_LAST_RELEASE NS_IMPL_CYCLE_COLLECTING_RELEASE
NS_IMPL_CYCLE_COLLECTING_RELEASE_WITH_DESTROY
NS_IMPL_CYCLE_COLLECTING_RELEASE_WITH_INTERRUPTABLE_LAST_RELEASE
NS_IMPL_CYCLE_COLLECTING_RELEASE_WITH_LAST_RELEASE
NS_IMPL_CYCLE_COLLECTING_RELEASE_WITH_LAST_RELEASE_AND_DESTROY NS_IMPL_ISUPPORTS
NS_IMPL_ISUPPORTS0 NS_IMPL_ISUPPORTS_INHERITED NS_IMPL_ISUPPORTS_INHERITED0
NS_IMPL_NAMED_ADDREF NS_IMPL_NAMED_RELEASE NS_IMPL_NAMED_RELEASE_WITH_DESTROY
NS_IMPL_NONLOGGING_ADDREF_INHERITED NS_IMPL_NONLOGGING_RELEASE_INHERITED NS_IMPL_QUERY_HEAD
NS_IMPL_QUERY_INTERFACE NS_IMPL_QUERY_INTERFACE0 NS_IMPL_QUERY_INTERFACE_INHERITED
NS_IMPL_RELEASE NS_IMPL_RELEASE_INHERITED NS_IMPL_RELEASE_USING_AGGREGATOR
NS_IMPL_RELEASE_WITH_DESTROY NS_INLINE_DECL_CYCLE_COLLECTING_NATIVE_REFCOUNTING
NS_INLINE_DECL_CYCLE_COLLECTING_NATIVE_REFCOUNTING_INHERITED
NS_INLINE_DECL_CYCLE_COLLECTING_NATIVE_REFCOUNTING_META
NS_INLINE_DECL_CYCLE_COLLECTING_NATIVE_REFCOUNTING_VIRTUAL
NS_INLINE_DECL_PURE_VIRTUAL_REFCOUNTING NS_INLINE_DECL_REFCOUNTING
NS_INLINE_DECL_REFCOUNTING_INHERITED NS_INLINE_DECL_REFCOUNTING_META
NS_INLINE_DECL_REFCOUNTING_ONEVENTTARGET NS_INLINE_DECL_REFCOUNTING_WITH_DESTROY
NS_INLINE_DECL_THREADSAFE_REFCOUNTING NS_INLINE_DECL_THREADSAFE_REFCOUNTING_META
NS_INLINE_DECL_THREADSAFE_REFCOUNTING_WITH_DELETE_ON_EVENT_TARGET
NS_INLINE_DECL_THREADSAFE_REFCOUNTING_WITH_DELETE_ON_MAIN_THREAD
NS_INLINE_DECL_THREADSAFE_REFCOUNTING_WITH_DESTROY NS_INLINE_DECL_THREADSAFE_VIRTUAL_REFCOUNTING
NS_INLINE_DECL_THREADSAFE_VIRTUAL_REFCOUNTING_WITH_DESTROY
NS_INLINE_DECL_VIRTUAL_REFCOUNTING_WITH_DESTROY NS_INTERFACE_MAP_BEGIN NS_INTERFACE_TABLE_HEAD
NS_DECL_CYCLE_COLLECTION_CLASS NS_DECL_CYCLE_COLLECTION_CLASS_AMBIGUOUS
NS_DECL_CYCLE_COLLECTION_CLASS_INHERITED NS_DECL_CYCLE_COLLECTION_NATIVE_CLASS
NS_DECL_CYCLE_COLLECTION_SCRIPT_HOLDER_CLASS NS_DECL_CYCLE_COLLECTION_SCRIPT_HOLDER_CLASS_AMBIGUOUS
NS_DECL_CYCLE_COLLECTION_SCRIPT_HOLDER_CLASS_INHERITED
NS_DECL_CYCLE_COLLECTION_SCRIPT_HOLDER_NATIVE_CLASS NS_DECL_CYCLE_COLLECTION_SKIPPABLE_CLASS
NS_DECL_CYCLE_COLLECTION_SKIPPABLE_CLASS_AMBIGUOUS NS_DECL_CYCLE_COLLECTION_SKIPPABLE_NATIVE_CLASS
NS_DECL_CYCLE_COLLECTION_SKIPPABLE_NATIVE_CLASS_WITH_CUSTOM_DELETE
NS_DECL_CYCLE_COLLECTION_SKIPPABLE_SCRIPT_HOLDER_CLASS
NS_DECL_CYCLE_COLLECTION_SKIPPABLE_SCRIPT_HOLDER_CLASS_AMBIGUOUS
NS_DECL_CYCLE_COLLECTION_SKIPPABLE_SCRIPT_HOLDER_CLASS_INHERITED NS_IMPL_CYCLE_COLLECTION
NS_IMPL_CYCLE_COLLECTION_0 NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_BEGIN
NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_IN_CC_BEGIN NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_THIS_BEGIN
NS_IMPL_CYCLE_COLLECTION_CLASS NS_IMPL_CYCLE_COLLECTION_INHERITED
NS_IMPL_CYCLE_COLLECTION_INHERITED_WITH_JS_MEMBERS
NS_IMPL_CYCLE_COLLECTION_SINGLE_ZONE_SCRIPT_HOLDER_CLASS NS_IMPL_CYCLE_COLLECTION_TRACE_BEGIN
NS_IMPL_CYCLE_COLLECTION_TRACE_BEGIN_INHERITED NS_IMPL_CYCLE_COLLECTION_TRAVERSE_BEGIN
NS_IMPL_CYCLE_COLLECTION_TRAVERSE_BEGIN_INHERITED NS_IMPL_CYCLE_COLLECTION_UNLINK_0
NS_IMPL_CYCLE_COLLECTION_UNLINK_BEGIN NS_IMPL_CYCLE_COLLECTION_UNLINK_BEGIN_INHERITED
NS_IMPL_CYCLE_COLLECTION_WITH_JS_MEMBERS NS_IMPL_ISUPPORTS_CYCLE_COLLECTION_INHERITED
NS_IMPL_ISUPPORTS_CYCLE_COLLECTION_INHERITED_0 NS_IMPL_QUERY_INTERFACE_CYCLE_COLLECTION_INHERITED
NS_INTERFACE_MAP_BEGIN_CYCLE_COLLECTION NS_INTERFACE_TABLE_HEAD_CYCLE_COLLECTION_INHERITED
NS_DECL_CI_INTERFACE_GETTER NS_IMPL_CI_INTERFACE_GETTER NS_IMPL_CI_INTERFACE_GETTER0
NS_IMPL_CLASSINFO NS_IMPL_ISUPPORTS_CI NS_IMPL_QUERY_INTERFACE_CI
NS_IMPL_QUERY_INTERFACE_CI_INHERITED NS_IMPL_QUERY_INTERFACE_CI_INHERITED0
NS_IMPL_CYCLE_COLLECTION_WEAK NS_IMPL_CYCLE_COLLECTION_WEAK_INHERITED NS_INLINE_DECL_STATIC_IID
""".split())
#: Those that only fill a body a table macro opens: blanked by prefix.
_HEADER_BODY_MACROS = frozenset("""
NS_IMPL_QUERY_BODY NS_IMPL_QUERY_BODY_AGGREGATED NS_IMPL_QUERY_BODY_AMBIGUOUS
NS_IMPL_QUERY_BODY_CONCRETE NS_IMPL_QUERY_BODY_CONDITIONAL NS_IMPL_QUERY_BODY_IID
NS_IMPL_QUERY_TAIL NS_IMPL_QUERY_TAIL_GUTS NS_IMPL_QUERY_TAIL_INHERITING
NS_IMPL_QUERY_TAIL_USING_AGGREGATOR NS_INTERFACE_MAP_END NS_INTERFACE_MAP_END_AGGREGATED
NS_INTERFACE_MAP_END_INHERITING NS_INTERFACE_MAP_ENTRY NS_INTERFACE_MAP_ENTRY_AGGREGATED
NS_INTERFACE_MAP_ENTRY_AMBIGUOUS NS_INTERFACE_MAP_ENTRY_CONCRETE NS_INTERFACE_MAP_ENTRY_CONDITIONAL
NS_INTERFACE_TABLE NS_INTERFACE_TABLE0 NS_INTERFACE_TABLE_BEGIN NS_INTERFACE_TABLE_END
NS_INTERFACE_TABLE_END_WITH_PTR NS_INTERFACE_TABLE_ENTRY NS_INTERFACE_TABLE_ENTRY_AMBIGUOUS
NS_INTERFACE_TABLE_INHERITED NS_INTERFACE_TABLE_INHERITED0 NS_INTERFACE_TABLE_TAIL
NS_INTERFACE_TABLE_TAIL_INHERITING NS_INTERFACE_TABLE_TAIL_USING_AGGREGATOR
NS_INTERFACE_TABLE_TO_MAP_SEGUE NS_INTERFACE_MAP_ENTRIES_CYCLE_COLLECTION
NS_INTERFACE_TABLE_TO_MAP_SEGUE_CYCLE_COLLECTION NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_END
NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_IN_CC_END NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_THIS_END
NS_IMPL_CYCLE_COLLECTION_TRACE_END NS_IMPL_CYCLE_COLLECTION_TRACE_JS_MEMBER_CALLBACK
NS_IMPL_CYCLE_COLLECTION_TRACE_JS_MEMBERS NS_IMPL_CYCLE_COLLECTION_TRAVERSE
NS_IMPL_CYCLE_COLLECTION_TRAVERSE_BEGIN_INTERNAL NS_IMPL_CYCLE_COLLECTION_TRAVERSE_END
NS_IMPL_CYCLE_COLLECTION_TRAVERSE_HELPER NS_IMPL_CYCLE_COLLECTION_TRAVERSE_RAWPTR
NS_IMPL_CYCLE_COLLECTION_UNLINK NS_IMPL_CYCLE_COLLECTION_UNLINK_END
NS_IMPL_CYCLE_COLLECTION_UNLINK_END_INHERITED NS_IMPL_CYCLE_COLLECTION_UNLINK_HELPER
NS_IMPL_CYCLE_COLLECTION_UNLINK_WEAK_REFERENCE NS_IMPL_QUERY_CLASSINFO
""".split())
#: The helpers the macros expand to, and expression macros: no table entry.
_HEADER_HELPER_MACROS = frozenset("""
NS_ASSERT_OWNINGTHREAD NS_IMPL_ADDREF_INHERITED_GUTS NS_IMPL_CC_NATIVE_ADDREF_BODY
NS_IMPL_CC_NATIVE_RELEASE_BODY NS_IMPL_RELEASE_INHERITED_GUTS NS_IMPL_THREADSAFE_CI
NS_IN_PURPLE_BUFFER NS_IS_ON_MAINTHREAD NS_IS_PURPLE NS_LOAD_NAME_BEFORE_RELEASE NS_LOG_ADDREF
NS_LOG_RELEASE NS_NUMBER_OF_FLAGS_IN_REFCNT NS_PROXY_DELETE_TO_EVENT_TARGET
NS_PROXY_DELETE_TO_MAIN_THREAD NS_REFCOUNT_CHANGE NS_REFCOUNT_VALUE
NS_CHECK_FOR_RIGHT_PARTICIPANT NS_CHECK_FOR_RIGHT_PARTICIPANT_BASE
NS_CHECK_FOR_RIGHT_PARTICIPANT_BODY NS_CHECK_FOR_RIGHT_PARTICIPANT_DERIVED
NS_CHECK_FOR_RIGHT_PARTICIPANT_IMPL NS_CHECK_FOR_RIGHT_PARTICIPANT_IMPL_INHERITED
NS_CYCLE_COLLECTION_CLASSNAME NS_CYCLECOLLECTIONISUPPORTS_IID NS_CYCLE_COLLECTION_NOTE_EDGE_NAME
NS_CYCLE_COLLECTION_UPCAST NS_DECL_CYCLE_COLLECTION_CLASS_BODY
NS_DECL_CYCLE_COLLECTION_CLASS_INHERITED_BODY NS_DECL_CYCLE_COLLECTION_CLASS_NAME_METHOD
NS_DECL_CYCLE_COLLECTION_NATIVE_CLASS_BODY NS_IMPL_CYCLE_COLLECTION_DESCRIBE
NS_IMPL_GET_XPCOM_CYCLE_COLLECTION_PARTICIPANT NS_PARTICIPANT_AS
NS_XPCOMCYCLECOLLECTIONPARTICIPANT_IID NS_CI_INTERFACE_GETTER_NAME NS_CLASSINFO_HELPER_BEGIN
NS_CLASSINFO_HELPER_END NS_CLASSINFO_HELPER_ENTRY NS_CLASSINFO_NAME
NS_IMPL_QUERY_INTERFACE_CI_GUTS NS_DEFINE_CID NS_DEFINE_NAMED_CID
NS_DEFINE_STATIC_CID_ACCESSOR NS_GET_IID NS_ADDREF NS_ADDREF_THIS NS_IF_ADDREF NS_IF_RELEASE
NS_ISUPPORTS_CAST NS_RELEASE NS_RELEASE2 NS_RELEASE_THIS
""".split())
#: In the table from nsWrapperCache.h, a header the Gecko slice does not hold.
_WRAPPER_CACHE_MACROS = frozenset({
    "NS_DECL_CYCLE_COLLECTION_WRAPPERCACHE_CLASS",
    "NS_DECL_CYCLE_COLLECTION_WRAPPERCACHE_CLASS_INHERITED",
    "NS_DECL_CYCLE_COLLECTION_NATIVE_WRAPPERCACHE_CLASS",
    "NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE", "NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE_0",
    "NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE_INHERITED",
    "NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE_WITH_JS_MEMBERS",
})


def test_the_table_follows_xpcom_s_headers() -> None:
    """Every member-declaring or -defining macro of the headers is in the
    table, the table holds no other, every body-filling one is blanked by
    prefix, and no helper is matched, but for the ``NS_DECL_*`` ones the
    interface pattern takes (written only inside other macros' expansions)."""
    assert set(XPCOM_MACROS) == _HEADER_MEMBER_MACROS | _WRAPPER_CACHE_MACROS
    assert all(name.startswith(XPCOM_BLANK_PREFIXES) for name in _HEADER_BODY_MACROS)
    assert not [name for name in _HEADER_HELPER_MACROS if _known(name)
                and not name.startswith("NS_DECL_")]


def test_every_member_the_table_defines_names_its_runtime_caller() -> None:
    from hypergumbo_lang_mainstream.cpp_xpcom import runtime_caller

    assert {
        member: runtime_caller(member)
        for macro in XPCOM_MACROS.values() for member in macro.defines
    } == {
        "AddRef": "refcounting", "Release": "refcounting",
        "QueryInterface": "query_interface",
        **{f"cycleCollection::{name}": "cycle_collector" for name in (
            "CanSkipInCCReal", "CanSkipReal", "CanSkipThisReal", "Trace",
            "TraverseNative", "Unlink",
        )},
    }


def test_a_macro_made_member_says_who_calls_it(tmp_path: Path) -> None:
    (tmp_path / "pond.cpp").write_text(
        "#include \"nsISupportsImpl.h\"\n"
        "class Pond final : public nsISupports {\n public:\n"
        "  NS_DECL_CYCLE_COLLECTING_ISUPPORTS\n"
        "  NS_DECL_CYCLE_COLLECTION_CLASS(Pond)\n};\n"
        "NS_IMPL_CYCLE_COLLECTION(Pond)\n"
        "NS_IMPL_CYCLE_COLLECTING_ADDREF(Pond)\n"
        "NS_IMPL_CYCLE_COLLECTING_RELEASE(Pond)\n"
        "NS_INTERFACE_MAP_BEGIN_CYCLE_COLLECTION(Pond)\nNS_INTERFACE_MAP_END\n",
        encoding="utf-8",
    )
    from hypergumbo_lang_mainstream.cpp import analyze_cpp

    facts = {
        s.name: s.meta["called_by_runtime"]
        for s in analyze_cpp(tmp_path).symbols if (s.meta or {}).get("expanded_from_macro")
    }
    assert facts == {
        "Pond::AddRef": "refcounting", "Pond::Release": "refcounting",
        "Pond::QueryInterface": "query_interface",
        "Pond::cycleCollection::TraverseNative": "cycle_collector",
        "Pond::cycleCollection::Unlink": "cycle_collector",
    }


def test_a_blanking_with_more_damage_is_not_kept(tmp_path: Path) -> None:
    """``NS_DECL_NSIMS{G)X``, a damaged call, blanks to a parse with more
    damage than the file's own: the file's own parse is kept, and the members
    ``NS_DECL_ISUPPORTS`` declares are still found in it, the macro read
    there as a name."""
    from hypergumbo_core.analyze.c_family import c_family_parse_damage

    source = (
        b"class Msg final : public nsIMsg {\n  NS_DECL_ISUPPORTS\n"
        b"  NS_DECL_NSIMS{G)X\n  nsString mCategory;\n\n};\n};\n"
    )
    parser = tree_sitter.Parser(_CPP)
    plain = parser.parse(source)
    calls = xpcom_macro_calls(plain, source, frozenset())
    _, blanked = xpcom_parse(parser, source, calls, _cpp_macro_respelling)
    assert c_family_parse_damage(blanked) > c_family_parse_damage(plain)
    _, tree = CppAnalyzer().parse_source(parser, source)
    assert c_family_parse_damage(tree) == c_family_parse_damage(plain)
    symbols = _analyze(tmp_path, {"msg.cpp": source.decode()})
    assert symbols["Msg"].meta["override_members"] == ["AddRef", "QueryInterface", "Release"]
