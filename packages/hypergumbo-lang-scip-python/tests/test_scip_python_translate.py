# SPDX-License-Identifier: AGPL-3.0-or-later
"""``translate_scip_python_to_hg`` on synthetic indexes and on the recording."""
from __future__ import annotations

from hypergumbo_core.ir import ExternalRef
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_lang_scip_python.translate import (
    DROPPED_KINDS,
    _external_ref,
    translate_scip_python_to_hg,
)

DEF = 0x01
PKG = "scip-python python sample 0.1.0"


def _index(*docs: scip_pb2.Document) -> bytes:
    return scip_pb2.Index(documents=list(docs)).SerializeToString()


def _doc(path: str, symbols: list[str], occurrences: list[tuple[str, int, list[int]]]) -> scip_pb2.Document:
    return scip_pb2.Document(
        relative_path=path,
        symbols=[scip_pb2.SymbolInformation(symbol=s) for s in symbols],
        occurrences=[scip_pb2.Occurrence(symbol=s, symbol_roles=r, range=rng) for s, r, rng in occurrences],
    )


class TestExternalRefs:
    def test_a_stdlib_method_keeps_its_defining_class_as_the_module(self) -> None:
        ref = _external_ref("scip-python python python-stdlib 3.11 pathlib/Path#glob().")
        assert ref == (ExternalRef(lang="python", module_path="pathlib.Path", name="glob"), "method", "pathlib")

    def test_a_module_level_function_is_a_function_construct(self) -> None:
        ref = _external_ref("scip-python python python-stdlib 3.11 re/compile().")
        assert ref == (ExternalRef(lang="python", module_path="re", name="compile"), "function", None)

    def test_the_type_owner_is_the_namespaces_before_the_types(self) -> None:
        """ADR-0016 §7 oracle 1: what the joined slot no longer says, the
        descriptors do. Namespaces then types: the namespaces own the type;
        any other shape states nothing."""
        def owner(symbol: str) -> object:
            ref = _external_ref(f"scip-python python {symbol}")
            assert ref is not None
            return ref[2]

        assert owner("coverage 7.6 `coverage.control`/Coverage#start().") == "coverage.control"
        assert owner("python-stdlib 3.11 xml/dom/minidom/Node#Inner#f().") == "xml.dom.minidom"
        assert owner("python-stdlib 3.11 os/path/join().") is None       # no type at all
        assert owner("python-stdlib 3.11 Foo#bar().") is None            # a type with no namespace
        assert owner("python-stdlib 3.11 m/f().g().") is None            # a method's member: not a type
        assert owner("python-stdlib 3.11 m/A#f().B#g().") is None        # a term between types

    def test_a_non_callable_or_malformed_symbol_is_none(self) -> None:
        assert _external_ref("scip-python python python-stdlib 3.11 re/Pattern#") is None  # a type, not a call
        assert _external_ref("not a scip symbol") is None
        assert _external_ref("scip-python python python-stdlib 3.11 f().") is None  # no module at all


class TestTheTranslation:
    def test_parameters_and_module_declarations_are_dropped(self) -> None:
        f, param, module = f"{PKG} `m`/f().", f"{PKG} `m`/f().(x)", f"{PKG} `m`/__init__:"
        doc = _doc("m.py", [f, param, module], [(f, DEF, [0, 4, 5]), (param, DEF, [0, 6, 7]), (module, DEF, [0, 0, 1])])
        symbols, _ = translate_scip_python_to_hg(_index(doc), run_id="r")
        assert [(s.name, s.kind) for s in symbols] == [("f", "function")]
        assert DROPPED_KINDS == {"parameter", "declaration"}

    def test_every_symbol_carries_the_run_and_the_extension_language(self) -> None:
        f = f"{PKG} `m`/f()."
        symbols, _ = translate_scip_python_to_hg(_index(_doc("m.py", [f], [(f, DEF, [0, 4, 5])])), run_id="r")
        [s] = symbols
        assert s.origin_run_id == "r" and s.language == "python" and s.origin == ["scip"]

    def test_an_external_call_becomes_a_typed_stub_edge(self) -> None:
        caller, callee = f"{PKG} `m`/f().", "scip-python python python-stdlib 3.11 pathlib/Path#glob()."
        doc = _doc("m.py", [caller], [(caller, DEF, [0, 0, 5, 0]), (callee, 0, [2, 4, 8])])
        _, edges = translate_scip_python_to_hg(_index(doc), run_id="r")
        [edge] = edges
        assert edge.edge_type == "calls" and edge.is_resolved is False
        assert edge.dst == "python:pathlib.Path:0-0:glob:unresolved"
        assert edge.dst_ref == ExternalRef(lang="python", module_path="pathlib.Path", name="glob")
        assert edge.meta["call_construct"] == "method" and edge.line == 3
        assert edge.meta["slot_type_owner"] == "pathlib"

    def test_a_module_function_call_carries_no_type_owner(self) -> None:
        caller, callee = f"{PKG} `m`/f().", "scip-python python python-stdlib 3.11 re/compile()."
        doc = _doc("m.py", [caller], [(caller, DEF, [0, 0, 5, 0]), (callee, 0, [2, 4, 8])])
        _, [edge] = translate_scip_python_to_hg(_index(doc), run_id="r")
        assert "slot_type_owner" not in edge.meta

    def test_an_external_non_call_reference_is_dropped(self) -> None:
        caller, typ = f"{PKG} `m`/f().", "scip-python python python-stdlib 3.11 pathlib/Path#"
        doc = _doc("m.py", [caller], [(caller, DEF, [0, 0, 5, 0]), (typ, 0, [2, 4, 8])])
        _, edges = translate_scip_python_to_hg(_index(doc), run_id="r")
        assert edges == []

    def test_an_in_repo_call_resolves_to_the_defining_symbol(self) -> None:
        caller, callee = f"{PKG} `m`/f().", f"{PKG} `m`/g()."
        doc = _doc("m.py", [caller, callee], [(caller, DEF, [0, 0, 5, 0]), (callee, 0, [2, 4, 5]), (callee, DEF, [8, 4, 5])])
        symbols, edges = translate_scip_python_to_hg(_index(doc), run_id="r")
        ids = {s.name: s.id for s in symbols}
        [edge] = edges
        assert (edge.src, edge.dst, edge.edge_type, edge.is_resolved) == (ids["f"], ids["g"], "calls", True)
        assert edge.dst_ref is None


class TestTheSourceIsAnInRepoSymbol:
    """WI-gisun: an edge's src is a node id. A Definition the translation
    minted no Symbol for gets no edge; it used to start an edge at the
    external arm's unresolved id (``python:m:0-0:f:unresolved``)."""

    def test_a_caller_with_no_symbol_starts_no_edge(self) -> None:
        caller, callee = f"{PKG} `m`/f().", "scip-python python python-stdlib 3.11 re/compile()."
        doc = _doc("m.py", [], [(caller, DEF, [0, 0, 5, 0]), (callee, 0, [2, 4, 8])])
        symbols, edges = translate_scip_python_to_hg(_index(doc), run_id="r")
        assert symbols == [] and edges == []

    def test_the_same_caller_with_a_symbol_still_reaches_the_external_callee(self) -> None:
        caller, callee = f"{PKG} `m`/f().", "scip-python python python-stdlib 3.11 re/compile()."
        doc = _doc("m.py", [caller], [(caller, DEF, [0, 0, 5, 0]), (callee, 0, [2, 4, 8])])
        symbols, edges = translate_scip_python_to_hg(_index(doc), run_id="r")
        [edge] = edges
        assert edge.src == symbols[0].id
        assert edge.dst == "python:re:0-0:compile:unresolved"

    def test_a_relationship_from_a_symbol_the_translation_did_not_mint_is_dropped(self) -> None:
        impl, base = f"{PKG} `m`/C#run().", f"{PKG} `m`/B#run()."
        doc = scip_pb2.Document(
            relative_path="m.py",
            symbols=[
                scip_pb2.SymbolInformation(
                    symbol=impl, relationships=[scip_pb2.Relationship(symbol=base, is_implementation=True)],
                ),
                scip_pb2.SymbolInformation(symbol=base),
            ],
            occurrences=[scip_pb2.Occurrence(symbol=base, symbol_roles=DEF, range=[0, 4, 7])],
        )
        symbols, edges = translate_scip_python_to_hg(_index(doc), run_id="r")
        assert {s.meta["scip_symbol"] for s in symbols} == {base}
        assert edges == []


class TestACallDeclaredAtAnInterfaceStatesNoModule:
    """WI-pajoj: ``os.environ.get`` arrives as ``typing/Mapping#get().``; the
    declarer is what the receiver satisfies, not the receiver."""

    STD = "scip-python python python-stdlib 3.11"

    def _edges(self, *callees: str):
        caller = f"{PKG} `m`/f()."
        occurrences = [(caller, DEF, [0, 0, 20, 0])]
        occurrences += [(callee, 0, [2 + i, 4, 8]) for i, callee in enumerate(callees)]
        _, edges = translate_scip_python_to_hg(_index(_doc("m.py", [caller], occurrences)), run_id="r")
        return edges

    def test_the_edge_is_the_syntax_arms_module_less_one(self) -> None:
        [edge] = self._edges(f"{self.STD} typing/Mapping#get().")
        assert edge.dst == "python:external:0-0:get:unresolved"
        assert edge.dst_ref is None and edge.is_resolved is False
        assert edge.meta["interface_declarer"] == "typing.Mapping"
        assert edge.meta["callee_name"] == "get" and edge.meta["call_construct"] == "method"
        assert "slot_type_owner" not in edge.meta

    def test_an_abstract_io_base_abstains_and_a_concrete_stream_does_not(self) -> None:
        base, concrete = self._edges(f"{self.STD} io/TextIOBase#write().",
                                     f"{self.STD} io/TextIOWrapper#readline().")
        assert base.dst_ref is None and base.meta["interface_declarer"] == "io.TextIOBase"
        assert concrete.dst_ref == ExternalRef(lang="python", module_path="io.TextIOWrapper", name="readline")
        assert concrete.meta["slot_type_owner"] == "io" and "interface_declarer" not in concrete.meta

    def test_a_function_of_an_interface_module_keeps_its_module(self) -> None:
        [edge] = self._edges(f"{self.STD} typing/cast().")
        assert edge.dst_ref == ExternalRef(lang="python", module_path="typing", name="cast")

    def test_two_interfaces_declaring_one_name_each_keep_their_own(self) -> None:
        """Both land on one module-less dst, so the edge is matched by its
        symbol, not by its dst."""
        first, second, again = self._edges(
            f"{self.STD} typing/IO#close().", f"{self.STD} io/IOBase#close().",
            f"{self.STD} typing/IO#close().",
        )
        assert first.dst == second.dst == "python:external:0-0:close:unresolved"
        assert [e.meta["interface_declarer"] for e in (first, second, again)] == [
            "typing.IO", "io.IOBase", "typing.IO"]


class TestExternalEdgeCases:
    def test_a_repeated_external_callee_is_resolved_once_and_emitted_per_site(self) -> None:
        caller, callee = f"{PKG} `m`/f().", "scip-python python python-stdlib 3.11 pathlib/Path#glob()."
        doc = _doc("m.py", [caller], [(caller, DEF, [0, 0, 9, 0]), (callee, 0, [2, 4, 8]), (callee, 0, [5, 4, 8])])
        _, edges = translate_scip_python_to_hg(_index(doc), run_id="r")
        assert [(e.dst, e.line) for e in edges] == [("python:pathlib.Path:0-0:glob:unresolved", 3),
                                                     ("python:pathlib.Path:0-0:glob:unresolved", 6)]
        assert all(e.dst_ref is not None and e.meta["call_construct"] == "method" for e in edges)

    def test_a_relationship_to_an_external_callable_is_not_a_call_and_is_dropped(self) -> None:
        impl, base = f"{PKG} `m`/C#run().", "scip-python python python-stdlib 3.11 threading/Thread#run()."
        doc = scip_pb2.Document(
            relative_path="m.py",
            symbols=[scip_pb2.SymbolInformation(
                symbol=impl, relationships=[scip_pb2.Relationship(symbol=base, is_implementation=True)],
            )],
            occurrences=[scip_pb2.Occurrence(symbol=impl, symbol_roles=DEF, range=[0, 4, 7])],
        )
        symbols, edges = translate_scip_python_to_hg(_index(doc), run_id="r")
        assert [s.name for s in symbols] == ["run"]
        assert edges == []  # an `implements` edge to an external method is neither pairable nor typable


class TestASharedSymbolIsNotGuessed:
    """INV-sipod: an in-repo symbol two Documents define resolves in the
    referencing Document, or is refused and logged -- never sent to the
    external arm, and never handed to whichever record a map kept."""

    _F = f"{PKG} `m`/f()."
    _G = f"{PKG} `m`/g()."

    def _two_definers_and_a_caller(self, caller_path: str) -> bytes:
        f, g = self._F, self._G
        return _index(
            _doc("a.py", [f], [(f, DEF, [0, 4, 5])]),
            _doc("b.py", [f], [(f, DEF, [0, 4, 5])]),
            _doc(caller_path, [g], [(g, DEF, [0, 0, 9, 0]), (f, 0, [3, 4, 5])]),
        )

    def test_the_referencing_document_decides(self) -> None:
        logged: list[str] = []
        _, edges = translate_scip_python_to_hg(
            self._two_definers_and_a_caller("a.py"), run_id="r", log=logged.append,
        )
        assert [e.dst.split(":")[1] for e in edges if e.dst.endswith(":f:function")] == ["a.py"]
        assert logged == []

    def test_elsewhere_the_edge_is_refused_and_logged(self) -> None:
        logged: list[str] = []
        _, edges = translate_scip_python_to_hg(
            self._two_definers_and_a_caller("c.py"), run_id="r", log=logged.append,
        )
        assert [e for e in edges if ":f:" in e.dst] == []
        assert len(logged) == 1 and "INV-sipod" in logged[0]
