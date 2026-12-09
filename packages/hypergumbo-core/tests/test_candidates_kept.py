# SPDX-License-Identifier: AGPL-3.0-or-later
"""An unresolved call keeps what it was refused among (INV-jutog).

``unresolved beats a guess`` (ADR-0064 ruling 3) ends "and the candidates are
kept". They were kept on the in-memory lookup result only. These tests pin
the written form: ``meta["candidates"]`` on the stub, from the analyzer's own
refused lookup or from a linker's refusal applied by the registry, sorted,
capped with the number cut, per call site, and read by no walk.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from hypergumbo_core.analyze.base import make_unresolved_edge, tie_candidates
from hypergumbo_core.candidates import (
    CANDIDATES_CAP,
    CANDIDATES_CUT_KEY,
    CANDIDATES_KEY,
    listed,
)
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol, deduplicate_edges
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult, stamp_refused
from hypergumbo_core.linkers.single_holder_name import link_single_holder_name


def _stub(callee: str = "drain", line: int = 3, **facts: object) -> Edge:
    return make_unresolved_edge(
        "typescript", "typescript:src/main.ts:1-9:run:function", callee, line,
        "test-pass", "test-run", **facts,  # type: ignore[arg-type]
    )


class TestTheFact:
    def test_sorted_and_whole_under_the_cap(self) -> None:
        assert listed(["b", "a", "b"]) == (["a", "b"], 0)

    def test_fewer_than_two_is_no_tie(self) -> None:
        for ids in (["a"], ["a", "a"], [], None):
            assert listed(ids) == ([], 0)

    def test_a_cut_list_says_how_many_were_left_out(self) -> None:
        ids = [f"id{n:02d}" for n in range(CANDIDATES_CAP + 3)]
        assert listed(reversed(ids)) == (ids[:CANDIDATES_CAP], 3)

    def test_the_keys_are_the_ones_the_writers_spell(self) -> None:
        assert (CANDIDATES_KEY, CANDIDATES_CUT_KEY) == ("candidates", "candidates_cut")


class TestTheAnalyzerStatesItsOwnRefusedTie:
    def test_the_stub_carries_the_candidates(self) -> None:
        stub = _stub(candidates=["id:b", "id:a"])
        assert stub.meta is not None and stub.meta[CANDIDATES_KEY] == ["id:a", "id:b"]
        assert not stub.is_resolved

    def test_a_long_tie_is_cut_and_says_by_how_many(self) -> None:
        ids = [f"id:{n:02d}" for n in range(CANDIDATES_CAP + 2)]
        stub = _stub(candidates=ids)
        assert stub.meta is not None
        assert stub.meta[CANDIDATES_KEY] == ids[:CANDIDATES_CAP]
        assert stub.meta[CANDIDATES_CUT_KEY] == 2

    def test_no_tie_no_key(self) -> None:
        for facts in ({}, {"candidates": None}, {"candidates": ["id:a"]}):
            assert CANDIDATES_KEY not in (_stub(**facts).meta or {})

    def test_the_ids_of_a_refused_lookup(self) -> None:
        tie = SimpleNamespace(found=False, candidates=[
            SimpleNamespace(id="id:a"), SimpleNamespace(id="id:b"), SimpleNamespace(id=None),
        ])
        assert tie_candidates(tie) == ["id:a", "id:b"]
        # A lookup that found its symbol, or kept one candidate, refused no tie.
        assert tie_candidates(SimpleNamespace(found=True, candidates=tie.candidates)) == []
        assert tie_candidates(SimpleNamespace(found=False, candidates=tie.candidates[:1])) == []
        assert tie_candidates(SimpleNamespace(found=False, candidates=None)) == []


class TestTheRegistryStatesALinkersRefusal:
    def test_a_linkers_list_replaces_the_analyzers_and_the_first_linker_stands(self) -> None:
        stub = _stub(candidates=["id:a", "id:b", "id:c"])
        shared_meta = stub.meta
        stated: set[str] = set()
        stamp_refused(LinkerResult(refused=[(stub.id, ["id:b", "id:a"])]), [stub], stated)
        assert stub.meta is not None and stub.meta[CANDIDATES_KEY] == ["id:a", "id:b"]
        assert shared_meta is not None and shared_meta[CANDIDATES_KEY] == ["id:a", "id:b", "id:c"]
        assert stated == {stub.id}
        stamp_refused(LinkerResult(refused=[(stub.id, ["id:x", "id:y"])]), [stub], stated)
        assert stub.meta[CANDIDATES_KEY] == ["id:a", "id:b"]

    def test_a_linkers_short_list_drops_the_analyzers_cut_and_a_long_one_states_its_own(
        self,
    ) -> None:
        many = [f"id:{n:02d}" for n in range(CANDIDATES_CAP + 4)]
        stub = _stub(candidates=many)
        assert stub.meta is not None and stub.meta[CANDIDATES_CUT_KEY] == 4
        stamp_refused(LinkerResult(refused=[(stub.id, many[:2])]), [stub], set())
        assert stub.meta[CANDIDATES_KEY] == many[:2] and CANDIDATES_CUT_KEY not in stub.meta
        other = _stub(line=7)
        stamp_refused(LinkerResult(refused=[(other.id, many)]), [other], set())
        assert other.meta is not None
        assert other.meta[CANDIDATES_KEY] == many[:CANDIDATES_CAP]
        assert other.meta[CANDIDATES_CUT_KEY] == 4

    def test_what_is_ignored(self) -> None:
        stub = _stub()
        resolved = Edge.create(
            src=stub.src, dst="typescript:src/a.ts:1-2:A.drain:method", edge_type="calls",
            line=3, origin="test", origin_run_id="test-run", is_resolved=True,
        )
        stated: set[str] = set()
        stamp_refused(LinkerResult(), [stub], stated)
        stamp_refused(LinkerResult(refused=[
            ("edge:absent", ["id:a", "id:b"]),  # names no edge of the run
            (resolved.id, ["id:a", "id:b"]),    # a resolved edge is no stub
            (stub.id, ["id:a"]),                # one candidate is no tie
        ]), [stub, resolved], stated)
        assert CANDIDATES_KEY not in (stub.meta or {})
        assert CANDIDATES_KEY not in (resolved.meta or {})
        assert stated == set()


def _symbol(kind: str, name: str, path: str, lines: tuple[int, int],
            qualified: str | None = None) -> Symbol:
    return Symbol(
        id=f"typescript:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language="typescript", path=path, qualified_name=qualified or name,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


class TestTheNameLinkerKeepsTheHoldersItRefused:
    def test_several_holders_of_the_name_are_the_candidates(self) -> None:
        caller = _symbol("function", "run", "src/main.ts", (1, 9))
        first = _symbol("method", "A.drain", "src/lib.ts", (2, 2))
        second = _symbol("method", "B.drain", "src/lib.ts", (3, 3))
        stub = make_unresolved_edge(
            "typescript", caller.id, "drain", 3, "test-pass", "test-run",
            call_construct="method",
        )
        scope = ImportScope(module_kind=MODULES_ARE_FILES, library_names_screened=True)
        result = link_single_holder_name(LinkerContext(
            repo_root=Path("/"), symbols=[caller, first, second], edges=[stub],
            import_scopes={"src/main.ts": scope},
        ))
        assert result.edges == []
        assert result.refused == [(stub.id, [first.id, second.id])]
        # One holder is bound, and nothing is refused.
        result = link_single_holder_name(LinkerContext(
            repo_root=Path("/"), symbols=[caller, first], edges=[stub],
            import_scopes={"src/main.ts": scope},
        ))
        assert [e.dst for e in result.edges] == [first.id] and result.refused == []


class TestTheNamedDeclarationTieIsKept:
    def test_a_name_two_packages_supply_is_refused_with_both(self) -> None:
        """Kotlin ``Request(url)`` with wildcard imports of two packages that
        each declare a ``Request``: visible twice, bound to neither."""
        def kotlin(kind: str, package: str, name: str, path: str,
                   lines: tuple[int, int] = (1, 9)) -> Symbol:
            return Symbol(
                id=f"kotlin:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
                language="kotlin", path=path, qualified_name=f"{package}.{name}",
                span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
                origin="test", origin_run_id="test-run",
            )

        one = kotlin("class", "alpha", "Request", "alpha/Request.kt")
        two = kotlin("class", "beta", "Request", "beta/Request.kt")
        caller = kotlin("function", "app", "run", "app/Main.kt", lines=(10, 20))
        stub = make_unresolved_edge("kotlin", caller.id, "Request", 12, "test-pass", "test-run")
        scope = ImportScope()
        scope.add_open_wildcard("alpha")
        scope.add_open_wildcard("beta")
        result = link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[one, two, caller], edges=[stub],
            import_scopes={caller.path: scope},
        ))
        assert result.edges == []
        assert result.refused == [(stub.id, [one.id, two.id])]


class TestPerCallSite:
    def test_two_sites_of_one_stub_keep_each_their_list(self) -> None:
        """Two calls of one name from one function fold into one edge. Where
        their candidates differ the singular key goes and ``candidates_values``
        holds each site's list; where they agree it stays."""
        same = deduplicate_edges([
            _stub(line=3, candidates=["id:a", "id:b"]),
            _stub(line=5, candidates=["id:a", "id:b"]),
        ])
        assert len(same) == 1 and same[0].meta is not None
        assert same[0].meta[CANDIDATES_KEY] == ["id:a", "id:b"]
        differing = deduplicate_edges([
            _stub(line=3, candidates=["id:a", "id:b"]),
            _stub(line=5, candidates=["id:a", "id:c"]),
        ])
        assert len(differing) == 1 and differing[0].meta is not None
        assert CANDIDATES_KEY not in differing[0].meta
        assert differing[0].meta[f"{CANDIDATES_KEY}_values"] == [
            ["id:a", "id:b"], ["id:a", "id:c"],
        ]


def _cpp(sid: str, name: str, kind: str, qualified: str, lines: tuple[int, int],
         params: list[str] | None = None) -> Symbol:
    from hypergumbo_core.overload_arity import parameter_entry

    return Symbol(
        id=sid, name=name, kind=kind, language="cpp", path="/k.cpp",
        qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
        meta=None if params is None else {"parameters": [parameter_entry(p) for p in params]},
    )


class TestAStatedTieIsNotPickedAgain:
    """An analyzer that left a call tied among the overloads of ONE callable
    (C++'s own-class members) states them on the stub. A linker that finds
    the same overloads is then left with the same tie, in a language whose
    overloads it otherwise picks among by position, or by which needs no
    default (ADR-0064 ruling 4): the stub is not answered by the walk or the
    declared-name step, and nothing is reported, its own list standing."""

    KWS = _cpp("cpp:Kws", "Kws", "class", "Kws", (1, 20))
    RUN_A = _cpp("cpp:Kws.run1", "Kws::run", "method", "Kws::run", (3, 4), ["x"])
    RUN_B = _cpp("cpp:Kws.run2", "Kws::run", "method", "Kws::run", (5, 6), ["y"])
    GO = _cpp("cpp:Kws.go", "Kws::go", "method", "Kws::go", (7, 9), [])

    def _site1(self, candidates: list[str] | None, count: int | None = 1) -> tuple[Edge, LinkerResult]:
        stub = make_unresolved_edge(
            "cpp", self.GO.id, "run", 8, "test-pass", "test-run",
            enclosing_class="Kws", argument_count=count, candidates=candidates,
        )
        return stub, link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[self.KWS, self.RUN_A, self.RUN_B, self.GO],
            edges=[stub], import_scopes={"/k.cpp": ImportScope()},
        ))

    def test_the_walk_refuses_the_stated_tie(self) -> None:
        stub, result = self._site1([self.RUN_A.id, self.RUN_B.id])
        assert result.edges == []
        assert result.refused == []

    def test_without_a_stated_tie_the_walk_picks_as_before(self) -> None:
        """Control: C++ does not judge overloads, so with nothing stated the
        walk keeps the one the index lists last."""
        _stub_edge, result = self._site1(None)
        assert [e.dst for e in result.edges] == [self.RUN_B.id]
        assert result.refused == []

    def test_a_stated_list_of_two_owners_is_no_tie_of_one_callable(self) -> None:
        """Control: candidates of different qualified names say which owner
        is meant was unknown; the walk, which knows the owner, binds."""
        other = _cpp("cpp:Other.run", "Other::run", "method", "Other::run", (30, 31), ["x"])
        stub = make_unresolved_edge(
            "cpp", self.GO.id, "run", 8, "test-pass", "test-run",
            enclosing_class="Kws", argument_count=1, candidates=[self.RUN_A.id, other.id],
        )
        result = link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[self.KWS, self.RUN_A, self.RUN_B, self.GO, other],
            edges=[stub], import_scopes={"/k.cpp": ImportScope()},
        ))
        assert [e.dst for e in result.edges] == [self.RUN_B.id]

    def test_the_declared_name_step_refuses_the_stated_tie(self) -> None:
        f1 = _cpp("cpp:f1", "f", "function", "ns::f", (1, 2), ["x"])
        f2 = _cpp("cpp:f2", "f", "function", "ns::f", (3, 4), ["y"])
        use = _cpp("cpp:use", "use", "function", "ns::use", (5, 6), [])

        def link(candidates: list[str] | None) -> tuple[Edge, LinkerResult]:
            stub = make_unresolved_edge(
                "cpp", use.id, "f", 5, "test-pass", "test-run",
                argument_count=1, candidates=candidates,
            )
            return stub, link_inherited_calls(LinkerContext(
                repo_root=Path("/"), symbols=[f1, f2, use], edges=[stub],
                import_scopes={"/k.cpp": ImportScope()},
            ))

        stub, result = link([f1.id, f2.id])
        assert result.edges == []
        assert result.refused == []
        # Control: nothing stated, the first by position is bound.
        _stub_edge, result = link(None)
        assert [e.dst for e in result.edges] == [f1.id]

    RUN_D = Symbol(
        id="cpp:Kws.run3", name="Kws::run", kind="method", language="cpp", path="/k.cpp",
        qualified_name="Kws::run",
        span=Span(start_line=10, end_line=11, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
        meta={"parameters": [
            {"name": "x", "type": None, "default": False},
            {"name": "y", "type": None, "default": True},
        ]},
    )

    def _with_a_default(self, meta: dict[str, object]) -> LinkerResult:
        """``go`` calls ``run(a)``; ``run(x)`` and ``run(x, y = 0)`` both take
        it, and the walk prefers the one that needs no default."""
        stub = make_unresolved_edge(
            "cpp", self.GO.id, "run", 8, "test-pass", "test-run",
            enclosing_class="Kws", argument_count=1,
        )
        stub.meta = {**(stub.meta or {}), **meta}
        return link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[self.KWS, self.RUN_A, self.RUN_D, self.GO],
            edges=[stub], import_scopes={"/k.cpp": ImportScope()},
        ))

    def test_the_overload_that_needs_no_default_is_not_picked_from_a_stated_tie(self) -> None:
        """C++ does not rank overloads by their default arguments: the rule
        the walk shares with Java, C# and Kotlin is no evidence here."""
        result = self._with_a_default({"candidates": [self.RUN_A.id, self.RUN_D.id]})
        assert result.edges == []
        assert result.refused == []
        # Control: nothing stated, the walk binds the one that needs no default.
        assert [e.dst for e in self._with_a_default({}).edges] == [self.RUN_A.id]

    def test_a_tie_stated_at_one_of_several_call_sites_is_kept(self) -> None:
        """A stub that stands for several call sites states each site's list
        (``candidates_values``); a tie at any of them is one the walk would
        undo."""
        result = self._with_a_default({
            "candidates_values": [[self.RUN_A.id, self.RUN_D.id], None],
        })
        assert result.edges == []

    def test_a_stated_tie_with_no_argument_count_is_kept(self) -> None:
        """A call that writes a pack expansion states no count; the walk has
        still nothing the analyzer lacked."""
        _stub_edge, result = self._site1([self.RUN_A.id, self.RUN_B.id], count=None)
        assert result.edges == []
        # Control: nothing stated, the walk keeps the one its index lists last.
        _stub_edge, result = self._site1(None, count=None)
        assert [e.dst for e in result.edges] == [self.RUN_B.id]

    def test_the_declared_name_step_keeps_a_stated_tie_from_the_one_needing_no_default(self) -> None:
        f1 = _cpp("cpp:f1", "f", "function", "ns::f", (1, 2), ["x"])
        f2 = Symbol(
            id="cpp:f2", name="f", kind="function", language="cpp", path="/k.cpp",
            qualified_name="ns::f", span=Span(start_line=3, end_line=4, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run",
            meta={"parameters": [
                {"name": "x", "type": None, "default": False},
                {"name": "y", "type": None, "default": True},
            ]},
        )
        use = _cpp("cpp:use", "use", "function", "ns::use", (5, 6), [])

        def link(candidates: list[str] | None) -> LinkerResult:
            stub = make_unresolved_edge(
                "cpp", use.id, "f", 5, "test-pass", "test-run",
                argument_count=1, candidates=candidates,
            )
            return link_inherited_calls(LinkerContext(
                repo_root=Path("/"), symbols=[f1, f2, use], edges=[stub],
                import_scopes={"/k.cpp": ImportScope()},
            ))

        result = link([f1.id, f2.id])
        assert result.edges == []
        assert result.refused == []
        # Control: nothing stated, the one that needs no default is bound.
        assert [e.dst for e in link(None).edges] == [f1.id]

    def test_a_language_that_judges_still_chooses_by_the_stated_arguments(self) -> None:
        """Control: where overloads are chosen by their parameters' types, the
        linker has evidence the analyzer's list did not weigh."""
        def java(sid: str, name: str, kind: str, lines: tuple[int, int],
                 parameter_type: str | None = None) -> Symbol:
            return Symbol(
                id=sid, name=name, kind=kind, language="java", path="/K.java",
                qualified_name=name, span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
                origin="test", origin_run_id="test-run",
                meta=None if parameter_type is None else {"parameters": [
                    {"name": "x", "type": parameter_type, "default": False},
                ]},
            )

        kws = java("java:Kws", "Kws", "class", (1, 20))
        by_int = java("java:Kws.run1", "Kws.run", "method", (3, 4), "int")
        by_string = java("java:Kws.run2", "Kws.run", "method", (5, 6), "String")
        go = java("java:Kws.go", "Kws.go", "method", (7, 9))
        stub = make_unresolved_edge(
            "java", go.id, "run", 8, "test-pass", "test-run",
            enclosing_class="Kws", argument_count=1, arguments=[{"type": "String"}],
            candidates=[by_int.id, by_string.id],
        )
        result = link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[kws, by_int, by_string, go],
            edges=[stub], import_scopes={"/K.java": ImportScope()},
        ))
        assert [e.dst for e in result.edges] == [by_string.id]

    def test_a_namesake_class_of_another_file_is_not_walked_to(self) -> None:
        """The analyzer said the call runs an overload of ``Kws::run``. A walk
        by the class's NAME starts from every ``Kws``; another file's has a
        ``run`` of another qualified name, which the list rules out."""
        def other(sid: str, name: str, kind: str, qualified: str, lines: tuple[int, int]) -> Symbol:
            return Symbol(
                id=sid, name=name, kind=kind, language="cpp", path="/other.cpp",
                qualified_name=qualified,
                span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
                origin="test", origin_run_id="test-run",
                meta={"parameters": [{"name": "x", "type": None, "default": False}]}
                if kind == "method" else None,
            )

        namesake = other("cpp:other:Kws", "Kws", "class", "unit::Kws", (1, 9))
        its_run = other("cpp:other:Kws.run", "Kws::run", "method", "unit::Kws::run", (2, 3))

        def link(candidates: list[str] | None) -> LinkerResult:
            stub = make_unresolved_edge(
                "cpp", self.GO.id, "run", 8, "test-pass", "test-run",
                enclosing_class="Kws", argument_count=1, candidates=candidates,
            )
            return link_inherited_calls(LinkerContext(
                repo_root=Path("/"), symbols=[namesake, its_run, self.KWS, self.RUN_A, self.RUN_B, self.GO],
                edges=[stub],
                import_scopes={"/k.cpp": ImportScope(), "/other.cpp": ImportScope()},
            ))

        result = link([self.RUN_A.id, self.RUN_B.id])
        assert result.edges == []
        assert result.refused == []
        # Control: nothing stated, the walk by name binds a ``run``.
        assert len(link(None).edges) == 1
