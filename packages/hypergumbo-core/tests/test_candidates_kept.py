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
