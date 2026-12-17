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

from hypergumbo_lang_mainstream.cpp import _cpp_macro_respelling, analyze_cpp
from hypergumbo_lang_mainstream.cpp_xpcom import (
    XPCOM_MACROS, _split_args, foreign_definitions, xpcom_blanked, xpcom_macro_calls,
    xpcom_parse,
)

_HEADER = """\
namespace mozilla {
class Console final : public nsIObserver, public nsITimerCallback {
 public:
  NS_DECL_ISUPPORTS
  NS_DECL_NSIOBSERVER
  NS_DECL_NSITIMERCALLBACK
  NS_DECL_NSIRUNNABLE
  explicit Console(int aX);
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
#include "console.h"
namespace mozilla {

NS_IMPL_ISUPPORTS(Console, nsIObserver,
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
    symbols = _analyze(tmp_path, {"console.h": _HEADER, "console.cpp": _SOURCE})
    run = symbols["mozilla::Holder::Run"]
    assert run.span.start_line == 22
    assert symbols["mozilla::Console::Flush"].span.start_line == 9
    assert symbols["mozilla::Console::mX"].kind == "field"


def test_class_body_declarations_are_override_facts(tmp_path: Path) -> None:
    symbols = _analyze(tmp_path, {"console.h": _HEADER, "console.cpp": _SOURCE})
    console = symbols["mozilla::Console"]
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
    query = symbols["mozilla::Console::QueryInterface"]
    assert query.path.endswith("console.cpp")


def test_defining_macros_are_methods_at_the_macro(tmp_path: Path) -> None:
    symbols = _analyze(tmp_path, {"console.h": _HEADER, "console.cpp": _SOURCE})
    expected = {
        "mozilla::Console::QueryInterface": ("NS_IMPL_ISUPPORTS", 4, 5),
        "mozilla::Console::AddRef": ("NS_IMPL_ISUPPORTS", 4, 5),
        "mozilla::Console::Release": ("NS_IMPL_ISUPPORTS", 4, 5),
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
        "compat.h": compat, "console.h": _HEADER, "console.cpp": _SOURCE,
    })
    assert "mozilla::Manual::AddRef" not in symbols
    assert "mozilla::Console::AddRef" in symbols  # NS_IMPL_ISUPPORTS is still XPCOM's
    # XPCOM's own header defining the macro leaves it on.
    assert foreign_definitions([("xpcom/base/nsISupportsImpl.h", compat.encode())]) == frozenset()
    assert foreign_definitions([("a/compat.h", compat.encode())]) == {"NS_IMPL_ADDREF"}
    assert foreign_definitions([("a/plain.h", b"int x;\n")]) == frozenset()


def test_call_finding_edges() -> None:
    import tree_sitter
    import tree_sitter_cpp

    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_cpp.language()))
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
    respelling runs whenever it adds no damage (Gecko's BackgroundImpl.cpp)."""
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
    """``namespace mozilla::dom::cache`` is one scope label; the class argument
    ``cache::ReadStream`` repeats its last segment (Gecko's ReadStream.cpp)."""
    text = """\
namespace mozilla::dom::cache {
NS_IMPL_ISUPPORTS(cache::ReadStream, nsIInputStream);
NS_IMPL_ISUPPORTS(Other, nsIInputStream);
}
"""
    symbols = _analyze(tmp_path, {"read_stream.cpp": text})
    assert "mozilla::dom::cache::ReadStream::QueryInterface" in symbols
    assert "mozilla::dom::cache::Other::AddRef" in symbols
    assert not any("cache::cache" in name for name in symbols)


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
    """nsConsoleService.cpp's shape: QueryInterface from the classinfo
    variant, beside macros outside the table that stay as they were."""
    text = """\
NS_IMPL_ADDREF(nsConsoleService)
NS_IMPL_RELEASE(nsConsoleService)
NS_IMPL_CLASSINFO(nsConsoleService, nullptr,
                  nsIClassInfo::THREADSAFE | nsIClassInfo::SINGLETON, NS_CID)
NS_IMPL_QUERY_INTERFACE_CI(nsConsoleService, nsIConsoleService, nsIObserver)
NS_IMPL_CI_INTERFACE_GETTER(nsConsoleService, nsIConsoleService, nsIObserver)
"""
    symbols = _analyze(tmp_path, {"console_service.cpp": text})
    query = symbols["nsConsoleService::QueryInterface"]
    assert query.meta["expanded_from_macro"] == "NS_IMPL_QUERY_INTERFACE_CI"
    assert query.span.start_line == 5


def test_a_respelling_that_adds_damage_is_not_kept() -> None:
    """A macro-headed member whose body starts on the next line reads whole;
    blanking the head line as a member macro would leave a stray body."""
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_cpp.language()))
    source = b"class Holder {\n  NS_DECL_ISUPPORTS\n  FOO_METHOD(x)\n  { return 1; }\n};\n"
    calls = xpcom_macro_calls(parser.parse(source), source, frozenset())
    text, tree = xpcom_parse(parser, source, calls, _cpp_macro_respelling)
    assert text == xpcom_blanked(source, calls)
    assert not tree.root_node.has_error
