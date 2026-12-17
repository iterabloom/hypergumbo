# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/ipdl_actor.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_cpp_classes.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inheritance.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/containment.py
"""IPDL messages reach the Recv method of the receiving side, and only that one.

The graphs are made by the real ``ipdl`` and ``cpp`` analyzers over small files
with Gecko's shapes, then the inheritance linker and the linker under test.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.cli  # linkers register by import side effect
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.linkers import _cpp_classes
from hypergumbo_core.linkers._cpp_classes import cpp_classes, names_fit, pointed_class
from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.inheritance import link_inheritance
from hypergumbo_core.linkers.ipdl_actor import link_ipdl_actors
from hypergumbo_core.linkers.registry import _LINKER_REGISTRY, GroupIndexes, LinkerContext
from hypergumbo_core.linkers.webidl_binding import link_webidl_bindings
from hypergumbo_core.paths import to_relative_path
from hypergumbo_lang_common.ipdl import analyze_ipdl
from hypergumbo_lang_mainstream.cpp import analyze_cpp

PVAULT = """\
include protocol PVaultOp;
using mozilla::TimeDuration from "mozilla/TimeStamp.h";
namespace mozilla { namespace dom {
%s protocol PVault {
  manages PVaultOp;
parent:
  async PVaultOp(nsID aId);
  async Teardown();
  async Ask(nsID aId) returns (bool ok);
child:
  async Expired(TimeDuration aAfter);
  async __delete__();
};
} }
"""
PARENT_H = """\
namespace mozilla::dom {
class PVaultParent;
class VaultParent final : public PVaultParent {
 public:
  IPCResult RecvTeardown();
  IPCResult RecvExpired(const TimeDuration& aAfter) { return IPC_OK(); }
};
}
"""
PARENT_CPP = """\
namespace mozilla::dom {
already_AddRefed<PVaultOpParent> VaultParent::AllocPVaultOpParent(const nsID& aId) { return nullptr; }
IPCResult VaultParent::RecvPVaultOpConstructor(PVaultOpParent* aActor, const nsID& aId) { return IPC_OK(); }
IPCResult VaultParent::RecvTeardown() { (void)Send__delete__(this); return IPC_OK(); }
IPCResult VaultParent::RecvAsk(const nsID& aId, AskResolver&& aResolve) { return IPC_OK(); }
}
"""
CHILD_CPP = """\
namespace mozilla::dom {
class VaultChild final : public PVaultChild {
 public:
  IPCResult RecvExpired(const TimeDuration& aAfter) { SendTeardown(); return IPC_OK(); }
  IPCResult RecvTeardown() { return IPC_OK(); }
};
void Close(RefPtr<VaultChild> aChild, PVaultChild* aBase, Unknown* aOther) {
  aChild->SendPVaultOpConstructor(nsID());
  aBase->SendAsk(nsID());
  aChild->SendExpired(TimeDuration());
  aOther->SendTeardown();
}
}
"""


def _link(root: Path, files: dict[str, str]) -> tuple[dict[str, Symbol], list[Edge], LinkerContext]:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    ipdl, cpp = analyze_ipdl(root), analyze_cpp(root)
    for symbol in cpp.symbols:  # the orchestrator's normalization
        symbol.path = to_relative_path(Path(symbol.path), root)
    ctx = LinkerContext(
        repo_root=root, symbols=[*ipdl.symbols, *cpp.symbols], edges=[*ipdl.edges, *cpp.edges],
    )
    ctx.edges.extend(link_inheritance(ctx).edges)
    linked = link_ipdl_actors(LinkerContext(
        repo_root=root, symbols=ctx.symbols, edges=ctx.edges,
    ))
    return {s.id: s for s in ctx.symbols}, linked.edges, ctx


def _pairs(by_id: dict[str, Symbol], edges: list[Edge], edge_type: str) -> set[tuple[str, str]]:
    return {(by_id[e.src].name, by_id[e.dst].name) for e in edges if e.edge_type == edge_type}


def _vault(attributes: str = "") -> dict[str, str]:
    return {
        "dom/PVault.ipdl": PVAULT % attributes, "dom/VaultParent.h": PARENT_H,
        "dom/VaultParent.cpp": PARENT_CPP, "dom/VaultChild.cpp": CHILD_CPP,
    }


def test_each_message_runs_the_receiving_side_only(tmp_path: Path) -> None:
    by_id, edges, _ctx = _link(tmp_path, _vault())
    assert _pairs(by_id, edges, "dispatches_to") == {
        ("PVault::PVaultOp", "VaultParent::AllocPVaultOpParent"),
        ("PVault::PVaultOp", "VaultParent::RecvPVaultOpConstructor"),
        ("PVault::Teardown", "VaultParent::RecvTeardown"),
        ("PVault::Ask", "VaultParent::RecvAsk"),
        ("PVault::Expired", "VaultChild::RecvExpired"),
        # Not VaultChild::RecvTeardown nor VaultParent::RecvExpired: both
        # exist, and both stand on the sending side.
    }
    edge = next(e for e in edges if by_id[e.dst].name == "VaultParent::RecvTeardown")
    assert edge.evidence_type == "naming_convention" and edge.confidence == 0.85
    assert edge.meta["framework_dispatch"] == "ipdl"
    assert by_id[edge.src].span.start_line == edge.line
    assert {edge.src, edge.dst} < set(edge.derived_from)


def test_a_send_call_is_the_message_when_the_receiver_is_the_sending_side(tmp_path: Path) -> None:
    by_id, edges, _ctx = _link(tmp_path, _vault())
    sent = [e for e in edges if e.edge_type == "calls"]
    assert {(by_id[e.src].name, e.line, by_id[e.dst].name, e.resolved_by) for e in sent} == {
        ("VaultChild::RecvExpired", 4, "PVault::Teardown", "own_type"),
        ("VaultParent::RecvTeardown", 4, "PVault::__delete__", "own_type"),
        ("Close", 8, "PVault::PVaultOp", "receiver_type"),
        ("Close", 9, "PVault::Ask", "receiver_type"),
        # Line 10 sends a child: message from the child, which the generated
        # class has no method for; line 11's receiver is no actor.
    }


def test_the_generated_base_takes_the_place_of_the_forward_declaration(tmp_path: Path) -> None:
    by_id, _edges, ctx = _link(tmp_path, _vault())
    bases = {
        by_id[e.src].name: by_id[e.dst] for e in ctx.edges if e.edge_type == "extends"
    }
    assert bases["VaultParent"].path == "dom/PVault.ipdl"
    assert bases["VaultChild"].path == "dom/PVault.ipdl"


def test_the_generated_bases_are_the_protocols_and_hold_nothing(tmp_path: Path) -> None:
    by_id, _edges, ctx = _link(tmp_path, {"PVault.ipdl": PVAULT % ""})
    contains = link_containment(LinkerContext(repo_root=tmp_path, symbols=ctx.symbols)).edges
    # Both sit on the protocol's line: by span alone each would hold the other.
    assert {(by_id[e.src].name, by_id[e.dst].name) for e in contains if by_id[e.dst].kind == "class"} == {
        ("PVault", "PVaultParent"), ("PVault", "PVaultChild"),
    }


def test_a_checked_in_generated_header_wins_over_the_ipdl(tmp_path: Path) -> None:
    files = _vault() | {
        "gen/PVaultParent.h": "namespace mozilla::dom {\nclass PVaultParent {\n public:\n  int x;\n};\n}\n",
    }
    by_id, _edges, ctx = _link(tmp_path, files)
    bases = {by_id[e.src].name: by_id[e.dst].path for e in ctx.edges if e.edge_type == "extends"}
    assert bases == {"VaultParent": "gen/PVaultParent.h", "VaultChild": "dom/PVault.ipdl"}


MOCK_CPP = """\
namespace mozilla::dom {
class MockVaultParent : public PVaultParent {
 public:
  IPCResult RecvTeardown() { return IPC_OK(); }
};
class Deeper : public MockVaultParent {
 public:
  IPCResult RecvTeardown() { return IPC_OK(); }
};
}
"""


@pytest.mark.parametrize(("attributes", "receivers"), [
    # The generated code casts to FooParent: a mock is never the one called.
    ("", {"VaultParent"}),
    # A virtual call: every class that derives from the base may be.
    ("[ParentImpl=virtual]", {"VaultParent", "MockVaultParent", "Deeper"}),
    # The named class, qualified or in the protocol's own namespace.
    ('[ParentImpl="mozilla::dom::MockVaultParent"]', {"MockVaultParent"}),
    ('[ParentImpl="Deeper"]', {"Deeper"}),
    ('[ParentImpl="other::VaultParent"]', set()),
])
def test_who_implements_a_side_is_the_protocols_own_rule(
    tmp_path: Path, attributes: str, receivers: set[str],
) -> None:
    by_id, edges, _ctx = _link(tmp_path, _vault(attributes) | {"dom/Mock.cpp": MOCK_CPP})
    assert {
        dst.partition("::")[0] for src, dst in _pairs(by_id, edges, "dispatches_to")
        if src == "PVault::Teardown"
    } == receivers


def test_a_namesake_in_another_namespace_is_not_the_actor(tmp_path: Path) -> None:
    files = {
        "dom/PVault.ipdl": PVAULT % "",
        "net/VaultParent.cpp": PARENT_H.replace("mozilla::dom", "mozilla::net")
        + PARENT_CPP.replace("mozilla::dom", "mozilla::net"),
    }
    by_id, edges, _ctx = _link(tmp_path, files)
    assert any(s.name == "VaultParent::RecvTeardown" for s in by_id.values())
    assert _pairs(by_id, edges, "dispatches_to") == set()


DOUBLE_CPP = """\
namespace mozilla::dom {
class VaultParent : public PVaultParent {
 public:
  IPCResult RecvTeardown() { return IPC_OK(); }
};
}
"""


def test_a_test_double_is_the_actor_only_of_a_test_protocol(tmp_path: Path) -> None:
    # A test class of the actor's own name is a double, never the class a
    # production protocol calls; a protocol declared in a test file calls a
    # test file's class only, as a WebIDL member of a test file does.
    by_id, edges, _ctx = _link(tmp_path, _vault() | {
        "dom/test/TestVault.cpp": DOUBLE_CPP,
        "dom/test/PProbe.ipdl": PVAULT.replace("PVault", "PProbe") % "",
        "dom/test/ProbeParent.cpp": DOUBLE_CPP.replace("Vault", "Probe"),
        "dom/ProbeParent.cpp": DOUBLE_CPP.replace("Vault", "Probe"),
        "dom/test/PLone.ipdl": PVAULT.replace("PVault", "PLone") % "",
        "dom/LoneParent.cpp": DOUBLE_CPP.replace("Vault", "Lone"),
    })
    assert {
        (by_id[e.src].name, by_id[e.dst].path) for e in edges
        if e.edge_type == "dispatches_to" and by_id[e.dst].name.endswith("::RecvTeardown")
    } == {
        ("PVault::Teardown", "dom/VaultParent.cpp"),
        ("PProbe::Teardown", "dom/test/ProbeParent.cpp"),
    }


PLATFORM_CPP = """\
namespace mozilla::dom {
class VaultChild : public PVaultChild {
 public:
  IPCResult RecvExpired(const TimeDuration& aAfter) { SendTeardown(); return IPC_OK(); }
};
}
"""


def test_one_protocol_per_platform_binds_by_directory(tmp_path: Path) -> None:
    by_id, edges, ctx = _link(tmp_path, {
        "widget/cocoa/PVault.ipdl": PVAULT % "", "widget/gtk/PVault.ipdl": PVAULT % "",
        "widget/cocoa/VaultChild.cpp": PLATFORM_CPP, "widget/gtk/VaultChild.cpp": PLATFORM_CPP,
    })
    linked = [(by_id[e.src].path, by_id[e.dst].path) for e in edges]
    assert len(linked) == 4
    assert all(a.rpartition("/")[0] == b.rpartition("/")[0] for a, b in linked)
    extends = [(by_id[e.src].path, by_id[e.dst].path) for e in ctx.edges if e.edge_type == "extends"]
    assert len(extends) == 2
    assert all(a.rpartition("/")[0] == b.rpartition("/")[0] for a, b in extends)


def test_two_protocols_no_directory_tells_apart_link_nothing(tmp_path: Path) -> None:
    by_id, edges, _ctx = _link(tmp_path, {
        "a/PVault.ipdl": PVAULT % "", "b/PVault.ipdl": PVAULT % "",
        "c/VaultChild.cpp": PLATFORM_CPP,
    })
    assert edges == []


def test_the_method_may_sit_in_a_base_or_under_a_using_directive(tmp_path: Path) -> None:
    by_id, edges, _ctx = _link(tmp_path, {
        "PVault.ipdl": PVAULT % "",
        "VaultParent.h": """\
namespace mozilla::dom {
template <class T>
class CloseHelper {
 public:
  IPCResult RecvTeardown() { return IPC_OK(); }
};
class VaultParent : public PVaultParent, public dom::CloseHelper<VaultParent> {
  IPCResult RecvAsk(const nsID& aId, AskResolver&& aResolve);
};
}
""",
        "Impl.cpp": """\
using namespace mozilla::dom;
namespace { int sCount; }
IPCResult VaultParent::RecvAsk(const nsID& aId, AskResolver&& aResolve) { return IPC_OK(); }
""",
    })
    assert _pairs(by_id, edges, "dispatches_to") == {
        ("PVault::Teardown", "CloseHelper::RecvTeardown"), ("PVault::Ask", "VaultParent::RecvAsk"),
    }


def test_overloads_are_chosen_by_count_and_a_real_tie_is_left(tmp_path: Path) -> None:
    by_id, edges, _ctx = _link(tmp_path, {
        "PVault.ipdl": PVAULT % "",
        "VaultParent.cpp": """\
namespace mozilla::dom {
class VaultParent : public PVaultParent {
 public:
  IPCResult RecvAsk(const nsID& aId, AskResolver&& aResolve) { return IPC_OK(); }
  IPCResult RecvAsk(int a) { return IPC_OK(); }
  IPCResult RecvTeardown() { return IPC_OK(); }
#ifdef XP_WIN
  IPCResult AllocPVaultOpParent(const nsID& aId) { return IPC_OK(); }
#else
  IPCResult AllocPVaultOpParent(const nsID& aId) { return IPC_FAIL(); }
#endif
  IPCResult RecvPVaultOpConstructor(PVaultOpParent* aActor, const nsID& aId) { return IPC_OK(); }
  IPCResult RecvPVaultOpConstructor(PVaultOpParent* aActor, const nsCString& aId) { return IPC_OK(); }
};
}
""",
    })
    assert sorted(by_id[e.dst].span.start_line for e in edges if e.edge_type == "dispatches_to") == [
        4, 6, 8, 10,
    ]


def test_the_argument_count_is_the_generated_one(tmp_path: Path) -> None:
    by_id, edges, _ctx = _link(tmp_path, {
        "PVault.ipdl": """\
protocol PVault {
parent:
  sync Both(int a) returns (int b, int c);
  async Later(int a) returns (int b, int c);
  async Plain(int a);
};
""",
        "VaultParent.cpp": """\
class VaultParent : public PVaultParent {
 public:
  IPCResult RecvBoth(int a, int* b, int* c) { return IPC_OK(); }
  IPCResult RecvLater(int a, LaterResolver&& aResolve) { return IPC_OK(); }
  IPCResult RecvPlain() { return IPC_OK(); }
};
""",
    })
    # RecvPlain takes nothing: it is not what the message calls.
    assert _pairs(by_id, edges, "dispatches_to") == {
        ("PVault::Both", "VaultParent::RecvBoth"), ("PVault::Later", "VaultParent::RecvLater"),
    }


@pytest.mark.parametrize(("impl", "declares", "linked"), [
    ("", "", True), ("", "IPCResult RecvTeardown() override;", False), ("[ParentImpl=virtual] ", "", False),
])
def test_an_ancestors_recv_answers_only_by_name_lookup(
    tmp_path: Path, impl: str, declares: str, linked: bool,
) -> None:
    by_id, edges, _ctx = _link(tmp_path, {
        "PVault.ipdl": impl + "protocol PVault { parent: async Teardown(); };",
        "VaultParent.cpp": f"""\
class Base {{ public: IPCResult RecvTeardown() {{ return IPC_OK(); }} }};
class VaultParent : public Base, public PVaultParent {{ public: {declares} }};
""",
    })
    # The generated code calls static_cast<VaultParent*>(this)->RecvTeardown(),
    # or a virtual method Base's does not override.
    assert _pairs(by_id, edges, "dispatches_to") == (
        {("PVault::Teardown", "Base::RecvTeardown")} if linked else set()
    )


def test_a_send_method_the_class_only_declares_hides_the_generated_one(tmp_path: Path) -> None:
    cpp = """\
class VaultChild : public PVaultChild {
 public:
  bool SendTeardown(int aWhy);
  void Stop() { SendTeardown(3); SendOther(); }
};
"""
    by_id, edges, _ctx = _link(tmp_path, {
        "PVault.ipdl": "protocol PVault { parent: async Teardown(); async Other(); };",
        "VaultChild.cpp": cpp,
    })
    assert _pairs(by_id, edges, "calls") == {("VaultChild::Stop", "PVault::Other")}


def test_a_class_with_its_own_send_method_hides_the_generated_one(tmp_path: Path) -> None:
    by_id, edges, _ctx = _link(tmp_path, {
        "PVault.ipdl": PVAULT % "",
        "VaultChild.cpp": """\
namespace mozilla::dom {
class VaultChild : public PVaultChild {
 public:
  void SendTeardown() {
    PVaultChild::SendTeardown();
  }
};
void Close(VaultChild* aChild) { aChild->SendTeardown(); }
void Both() {
  PVaultChild::SendAsk(nsID());
  PVaultParent::Send__delete__(nullptr);
  PVaultChild::SendTeardown();
  PVaultChild::SendTeardown();
}
}
""",
    })
    assert {(by_id[e.src].name, e.line, by_id[e.dst].name, e.resolved_by) for e in edges} == {
        ("VaultChild::SendTeardown", 5, "PVault::Teardown", "qualified"),
        ("Both", 10, "PVault::Ask", "qualified"),
        ("Both", 11, "PVault::__delete__", "qualified"),
        ("Both", 12, "PVault::Teardown", "qualified"),
        ("Both", 13, "PVault::Teardown", "qualified"),
    }


def test_one_name_two_classes_is_no_receiver_unless_the_scope_says(tmp_path: Path) -> None:
    actor = "namespace %s { class Vault : public PVaultChild { void Go() { SendTeardown(); } }; }\n"
    by_id, edges, _ctx = _link(tmp_path, {
        "PVault.ipdl": PVAULT % "",
        "a.cpp": actor % "aa", "b.cpp": actor % "bb",
        "c.cpp": "void Outside(Vault* v) { v->SendTeardown(); }\n",
    })
    assert _pairs(by_id, edges, "calls") == {("Vault::Go", "PVault::Teardown")}
    assert {by_id[e.src].path for e in edges} == {"a.cpp", "b.cpp"}


def test_the_merged_qualifiers_of_one_caller_each_name_a_message(tmp_path: Path) -> None:
    by_id, _edges, ctx = _link(tmp_path, {
        "PVault.ipdl": PVAULT % "", "a.cpp": "void Drop() { PVaultParent::Send__delete__(x); }\n",
    })
    stub = next(e for e in ctx.edges if (e.meta or {}).get("callee_name") == "Send__delete__")
    stub.meta["qualifier_values"] = ["PVaultParent", "PNotThere"]
    stub.meta["call_lines"] = [1, 7]
    del stub.meta["qualifier"]
    edges = link_ipdl_actors(ctx).edges
    assert [(by_id[e.dst].name, e.line) for e in edges] == [("PVault::__delete__", 1)]
    del stub.meta["qualifier_values"]
    stub.meta["receiver_type_hint_values"] = ["PVaultParent", "RefPtr<PVaultParent>"]
    # One class, written two ways: every line is a call of it.
    assert [e.line for e in link_ipdl_actors(ctx).edges] == [1, 7]
    del stub.meta["receiver_type_hint_values"]
    assert link_ipdl_actors(ctx).edges == []


def test_a_parameter_reaches_the_serializer_of_its_exact_type(tmp_path: Path) -> None:
    by_id, edges, _ctx = _link(tmp_path, {
        "PVault.ipdl": PVAULT % "",
        "Utils.cpp": """\
namespace IPC {
template <>
struct ParamTraits<mozilla::TimeDuration> {
  static void Write(MessageWriter* aWriter, const mozilla::TimeDuration& aParam) { W(); }
  static bool Read(MessageReader* aReader, mozilla::TimeDuration* aResult) { return true; }
  static void Log() { L(); }
};
template <>
struct ParamTraits<other::nsID> {
  static bool Read(MessageReader* aReader, other::nsID* aResult) { return true; }
};
template <class T>
struct ParamTraits<nsTArray<T>> {
  static bool Read(MessageReader* aReader, nsTArray<T>* aResult) { return true; }
};
}
""",
    })
    names = {s.name for s in by_id.values()}
    assert "ParamTraits<other::nsID>::Read" in names  # the control is in the graph
    assert _pairs(by_id, edges, "calls") == {
        ("PVault::Expired", "ParamTraits<mozilla::TimeDuration>::Write"),
        ("PVault::Expired", "ParamTraits<mozilla::TimeDuration>::Read"),
    }
    assert {e.resolved_by for e in edges} == {"key_match"}


def test_the_linkers_of_one_group_build_one_class_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    by_id, edges, ctx = _link(tmp_path, _vault())
    built: list[object] = []
    build = _cpp_classes.CppClasses.__init__

    def counted(self: _cpp_classes.CppClasses, ctx: LinkerContext) -> None:
        built.append(self)
        build(self, ctx)

    monkeypatch.setattr(_cpp_classes.CppClasses, "__init__", counted)
    shared = GroupIndexes()

    def in_group() -> LinkerContext:
        return LinkerContext(
            repo_root=tmp_path, symbols=ctx.symbols, edges=ctx.edges, group_indexes=shared,
        )

    assert cpp_classes(in_group()) is cpp_classes(in_group())
    linked = link_ipdl_actors(in_group())
    link_webidl_bindings(in_group())
    assert len(built) == 1
    assert _pairs(by_id, linked.edges, "dispatches_to") == _pairs(by_id, edges, "dispatches_to")
    # A context outside a group builds its own each time.
    assert cpp_classes(ctx) is not cpp_classes(ctx) and len(built) == 3


def test_a_run_that_links_nothing_says_why(tmp_path: Path) -> None:
    empty = LinkerContext(repo_root=tmp_path, symbols=[], edges=[])
    assert link_ipdl_actors(empty).run.silence_reason == "no_candidate_construct"
    _by_id, _edges, ctx = _link(tmp_path, {"PVault.ipdl": PVAULT % ""})
    assert link_ipdl_actors(ctx).run.silence_reason == "candidates_unresolved"


def test_registration() -> None:
    registered = _LINKER_REGISTRY["ipdl-actor-linker"]
    assert registered.activation.language_pairs == [("ipdl", "cpp")]
    assert registered.priority > _LINKER_REGISTRY["inherited-calls-linker"].priority


@pytest.mark.parametrize(("written", "name"), [
    ("RefPtr<dom::VaultChild>", "dom::VaultChild"),
    ("const mozilla::NotNull<RefPtr<VaultChild>>&", "VaultChild"),
    ("const class VaultChild*", "VaultChild"),
    ("::a::Box<int>", "a::Box"),
    ("nsTArray<VaultChild>", "nsTArray"),
    ("*", ""),
])
def test_pointed_class(written: str, name: str) -> None:
    assert pointed_class(written) == name


def test_names_fit_on_a_segment_boundary() -> None:
    assert names_fit("a::b::C", "b::C") and names_fit("C", "a::C")
    assert not names_fit("a::b::C", "x::C") and not names_fit("a::PC", "C")
