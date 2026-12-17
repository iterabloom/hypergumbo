# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/xpidl_interface.py
"""An XPCOM interface member reaches the C++ methods that implement it."""
from __future__ import annotations

from pathlib import Path

import hypergumbo_core.cli  # linkers register by import side effect
from hypergumbo_core.ir import Symbol
from hypergumbo_core.linkers.inheritance import link_inheritance
from hypergumbo_core.linkers._cpp_classes import CppClasses, cpp_classes
from hypergumbo_core.linkers.registry import GroupIndexes, LinkerContext, LinkerResult
from hypergumbo_core.linkers.type_hierarchy import build_method_index, link_type_hierarchy
from hypergumbo_core.linkers.xpidl_interface import (
    declare_interface_members, declared_methods, link_xpidl_interfaces,
)
from hypergumbo_core.paths import to_relative_path
from hypergumbo_lang_common.xpidl import analyze_xpidl
from hypergumbo_lang_mainstream.cpp import analyze_cpp

IDL = """\
[scriptable, uuid(1)]
interface nsISupports { };
[scriptable, uuid(2)]
interface nsIVault : nsISupports {
  attribute AString label;
  void open(in long aId);
};
[scriptable, uuid(3)]
interface nsIDeepVault : nsIVault {
  void dig();
};
"""
CPP = """\
class nsIVault;
class nsVault : public nsIVault {
 public:
  nsresult GetLabel(nsAString& aLabel) { return NS_OK; }
  const nsString& GetLabel() { return mLabel; }
  nsresult SetLabel(const nsAString& aLabel) { return NS_OK; }
  nsresult Open(int32_t aId) { return NS_OK; }
  nsresult Dig() { return NS_OK; }
};
class Deep final : public nsIDeepVault {
 public:
  nsresult Open() { return NS_OK; }
  nsresult Dig() { return NS_OK; }
};
class Stranger {
 public:
  nsresult Open(int32_t aId) { return NS_OK; }
};
"""


def _link(root: Path, files: dict[str, str]) -> tuple[dict[str, Symbol], LinkerContext, LinkerResult]:
    for rel, text in files.items():
        (root / rel).write_text(text, encoding="utf-8")
    idl, cpp = analyze_xpidl(root), analyze_cpp(root)
    for symbol in cpp.symbols:  # the orchestrator's normalization
        symbol.path = to_relative_path(Path(symbol.path), root)
    ctx = LinkerContext(
        repo_root=root, symbols=[*idl.symbols, *cpp.symbols], edges=[*idl.edges, *cpp.edges],
    )
    ctx.edges.extend(link_inheritance(ctx).edges)
    return {s.id: s for s in ctx.symbols}, ctx, link_xpidl_interfaces(ctx)


def test_members_reach_every_implementation_with_the_generated_parameters(tmp_path: Path) -> None:
    by_id, ctx, result = _link(tmp_path, {"nsIVault.idl": IDL, "nsVault.cpp": CPP})
    assert {
        (by_id[e.src].name, by_id[e.dst].name, by_id[e.dst].span.start_line)
        for e in result.edges
    } == {
        # Not line 5, the convenience getter that takes no out parameter.
        ("nsIVault.label", "nsVault::GetLabel", 4),
        ("nsIVault.label", "nsVault::SetLabel", 6),
        ("nsIVault.open", "nsVault::Open", 7),
        # Deep::Open takes nothing, so it is not nsIVault's; nsVault::Dig is
        # on a class that is no nsIDeepVault.
        ("nsIDeepVault.dig", "Deep::Dig", 13),
    }
    edge = result.edges[0]
    assert edge.meta["framework_dispatch"] == "xpidl" and edge.edge_type == "dispatches_to"
    # The base chain is whole: class, generated class, generated base.
    bases = {
        (by_id[e.src].name, by_id[e.dst].name, by_id[e.dst].path)
        for e in ctx.edges if e.edge_type == "extends" and by_id[e.src].language == "cpp"
    }
    assert bases == {
        ("nsVault", "nsIVault", "nsIVault.idl"), ("Deep", "nsIDeepVault", "nsIVault.idl"),
        ("nsIDeepVault", "nsIVault", "nsIVault.idl"), ("nsIVault", "nsISupports", "nsIVault.idl"),
    }


def test_a_method_the_interface_defines_itself_is_filed_under_the_generated_class(
    tmp_path: Path,
) -> None:
    # %{C++ ... %} gives nsIVault a method defined out of line, and a header
    # forward-declares the class: both nodes are called nsIVault.
    _by_id, ctx, _result = _link(tmp_path, {
        "nsIVault.idl": IDL,
        "nsVault.cpp": "class nsIVault;\nnsresult nsIVault::Peek(int32_t aId) { return NS_OK; }\n"
                       "class nsVault : public nsIVault { public: int x; };\n",
    })
    # The XPIDL interface shares the name too, and its body is no C++ one.
    classes = {s.id: s for s in ctx.symbols if s.kind in ("class", "interface")}
    named = [i for i, s in classes.items() if s.name == "nsIVault"]
    generated = next(i for i in named if "generated_from" in (classes[i].meta or {}))
    assert len(named) == 3
    for order in (named, named[::-1]):
        index = build_method_index(ctx.symbols, {"nsIVault": order}, classes)
        assert [owner for owner, _method in index.methods_by_short_name["Peek"]] == [generated]


def test_declared_methods_is_the_macros_list(tmp_path: Path) -> None:
    _by_id, ctx, _result = _link(tmp_path, {"nsIVault.idl": IDL, "nsVault.cpp": CPP})
    assert {
        name: [(method, count) for _member, method, count in methods]
        for name, methods in declared_methods(ctx.symbols).items()
    } == {
        "nsIVault": [("GetLabel", 1), ("SetLabel", 1), ("Open", 1)], "nsIDeepVault": [("Dig", 0)],
    }


def test_a_base_that_is_not_the_interfaces_implements_nothing(tmp_path: Path) -> None:
    by_id, _ctx, result = _link(tmp_path, {"nsIVault.idl": IDL, "nsVault.cpp": """\
class Helper { public: nsresult GetLabel(nsAString& a) { W(); } nsresult Open(int32_t a) { W(); } };
class nsVault : public Helper, public nsIVault {
 public:
  NS_IMETHOD GetLabel(nsAString& aLabel) override;
};
class nsBase : public nsIVault { public: nsresult Open(int32_t a) { W(); } };
class nsLeaf : public nsBase { public: int x; };
"""})
    # nsVault's bodies are elsewhere; nsLeaf's Open is nsBase's, said once.
    assert {(by_id[e.src].name, by_id[e.dst].name) for e in result.edges} == {
        ("nsIVault.open", "nsBase::Open"),
    }


def test_an_interface_two_files_declare_links_nothing(tmp_path: Path) -> None:
    _by_id, _ctx, result = _link(
        tmp_path, {"a.idl": IDL, "b.idl": IDL, "nsVault.cpp": CPP},
    )
    assert result.edges == []


def test_a_run_that_links_nothing_says_why(tmp_path: Path) -> None:
    empty = link_xpidl_interfaces(LinkerContext(repo_root=tmp_path, symbols=[], edges=[]))
    assert empty.edges == [] and empty.run.silence_reason == "no_candidate_construct"
    _by_id, _ctx, result = _link(tmp_path, {"a.idl": IDL})
    assert result.run.silence_reason == "candidates_unresolved"


def test_a_class_that_declares_an_interface_gets_its_methods_as_overrides(tmp_path: Path) -> None:
    """``NS_DECL_NSIVAULT`` in a class body declares the interface's methods
    ``override``; with the ``.idl`` in the run the class carries those names
    as a hand-written declaration would."""
    cpp = """\
class Box : public nsIVault {
 public:
  NS_DECL_ISUPPORTS
  NS_DECL_NSIVAULT
  NS_DECL_NSIUNKNOWN
  int Size() { return 0; }
};
class Plain : public nsIVault {
  int Size() { return 0; }
};
"""
    by_id, _ctx, _result = _link(tmp_path, {"nsIVault.idl": IDL, "box.cpp": cpp})
    box = next(s for s in by_id.values() if s.name == "Box")
    expected = {"AddRef", "GetLabel", "Open", "QueryInterface", "Release", "SetLabel"}
    assert set(box.meta["override_members"]) == expected
    assert set(box.meta["virtual_members"]) >= expected - {"AddRef", "QueryInterface", "Release"}
    plain = next(s for s in by_id.values() if s.name == "Plain")
    assert "override_members" not in (plain.meta or {})


def test_declaring_members_twice_adds_nothing(tmp_path: Path) -> None:
    by_id, ctx, _result = _link(tmp_path, {
        "nsIVault.idl": IDL, "box.cpp": "class Box : public nsIVault {\n  NS_DECL_NSIVAULT\n};\n",
    })
    assert declare_interface_members(ctx.symbols, declared_methods(ctx.symbols)) == 0


def test_the_facts_let_a_call_on_the_class_reach_an_unmarked_override(tmp_path: Path) -> None:
    """``BigBox::Open`` overrides ``Box::Open`` without the keyword; only the
    macro says ``Box::Open`` is virtual, so only the facts give the dispatch."""
    by_id, ctx, result = _link(tmp_path, {
        "nsIVault.idl": IDL,
        "box.cpp": (
            "class Box : public nsIVault {\n public:\n  NS_DECL_NSIVAULT\n};\n"
            "class BigBox : public Box {\n public:\n"
            "  nsresult Open(int32_t aId) { return 0; }\n};\n"
            "NS_IMETHODIMP Box::Open(int32_t aId) { return 0; }\n"
        ),
    })
    ctx.edges.extend(result.edges)
    dispatch = {
        (by_id[e.src].name, by_id[e.dst].name)
        for e in link_type_hierarchy(ctx).edges if e.edge_type == "dispatches_to"
    }
    assert ("Box::Open", "BigBox::Open") in dispatch


MACRO_CPP = """\
class Box : public nsIVault {
 public:
  NS_DECL_NSIVAULT
};
NS_IMETHODIMP Box::Open(int32_t aId) { return 0; }
"""


def _unlinked(root: Path, files: dict[str, str]) -> LinkerContext:
    for rel, text in files.items():
        (root / rel).write_text(text, encoding="utf-8")
    idl, cpp = analyze_xpidl(root), analyze_cpp(root)
    for symbol in cpp.symbols:
        symbol.path = to_relative_path(Path(symbol.path), root)
    ctx = LinkerContext(
        repo_root=root, symbols=[*idl.symbols, *cpp.symbols], edges=[*idl.edges, *cpp.edges],
    )
    ctx.edges.extend(link_inheritance(ctx).edges)
    return ctx


def test_what_a_class_declares_is_the_same_before_and_after_the_macro_is_expanded(
    tmp_path: Path,
) -> None:
    """The index one priority group shares may be built before or after this
    linker writes the macro's methods into ``virtual_members``: either way a
    lookup reads the same declarations."""
    ctx = _unlinked(tmp_path, {"nsIVault.idl": IDL, "box.cpp": MACRO_CPP})
    classes = CppClasses(ctx)
    box = next(c for c in classes.classes if c.name == "Box")
    names = ("GetLabel", "SetLabel", "Open", "Dig", "Other")
    before = {name: classes._declares(box.id, name) for name in names}
    assert declare_interface_members(ctx.symbols, declared_methods(ctx.symbols)) > 0
    assert {name: classes._declares(box.id, name) for name in names} == before == {
        "GetLabel": True, "SetLabel": True, "Open": True, "Dig": False, "Other": False,
    }


def test_an_index_built_before_the_macro_is_expanded_links_the_same(tmp_path: Path) -> None:
    files = {"nsIVault.idl": IDL, "nsVault.cpp": CPP, "box.cpp": MACRO_CPP}
    (tmp_path / "alone").mkdir()
    (tmp_path / "grouped").mkdir()
    alone_ctx = _unlinked(tmp_path / "alone", files)
    alone = link_xpidl_interfaces(alone_ctx)
    ctx = _unlinked(tmp_path / "grouped", files)
    shared = GroupIndexes()

    def in_group() -> LinkerContext:
        return LinkerContext(
            repo_root=ctx.repo_root, symbols=ctx.symbols, edges=ctx.edges, group_indexes=shared,
        )

    early = cpp_classes(in_group())  # another linker of the group asked first
    grouped = link_xpidl_interfaces(in_group())
    assert cpp_classes(in_group()) is early

    def named(linked: LinkerResult, symbols: list[Symbol]) -> set[tuple[str, str]]:
        name = {s.id: s.name for s in symbols}
        return {(name[e.src], name[e.dst]) for e in linked.edges}

    assert named(grouped, ctx.symbols) == named(alone, alone_ctx.symbols)
    assert ("nsIVault.open", "Box::Open") in named(grouped, ctx.symbols)
