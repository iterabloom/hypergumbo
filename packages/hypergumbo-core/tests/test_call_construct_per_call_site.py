# SPDX-License-Identifier: AGPL-3.0-or-later
"""``call_construct`` and ``receiver`` are per call site, and their readers ask every site.

One caller that calls one name twice is one edge. A bare ``get()`` and
``s.get()`` fold into one stub, and no one construct is true of both: the
singular key is dropped and ``call_construct_values`` holds what each site
said (``axis_meta_keys.per_call_site_keys``). While the two keys were
single-valued, the folded edge kept the FIRST site's construct, so the
io-boundary gate read a bare call as a method call (which matches no row
without a module) or the reverse.

A reader that tests the singular key would now see nothing on such an edge and
take it for a call that states no construct. So each reader asks every site:

* the catalogue gates (io-boundaries, taint sources and sinks) match when any
  site's construct does (``call_constructs.first_site_match``): a crossing at
  one site is a crossing;
* the claim checker's untyped-receiver readers count an edge when any site is
  a method call, and its starvation check is satisfied by any site;
* the linkers that read "not a method call" as a bare call leave such an edge
  unbound (``ir.receiver_varies_by_site``): no one answer is true of every
  site;
* the magnet detector takes any site's receiver class.
"""
from __future__ import annotations

from typing import Any, ClassVar, Optional

import pytest

from hypergumbo_core import taint
from hypergumbo_core.axis_meta_keys import per_call_site_keys
from hypergumbo_core.call_constructs import (
    first_site_match,
    is_method_call_at_some_site,
    site_constructs,
)
from hypergumbo_core.io_boundary import load_catalog, tag_io_boundaries
from hypergumbo_core.ir import (
    RECEIVER_FACT_KEYS,
    Edge,
    deduplicate_edges,
    receiver_varies_by_site,
)
from hypergumbo_core.receiver_blind_magnets import _receiver_was_identified
from hypergumbo_core.verify_claims import (
    accessor_name_receiver_scope,
    accessor_name_receiver_sites,
    method_starved_modules,
    unknown_receiver_scope,
    untyped_receiver_sites,
)

from test_verify_claims_accessor_name_receiver_caveat import _accessor_named
from test_verify_claims_accessor_name_receiver_caveat import _py_catalog as _accessor_catalog
from test_verify_claims_untyped_receiver_caveat import _py_catalog, _untyped

BARE_AND_ON_A_RECEIVER = {"call_construct_values": ["function", "method"]}


def _edge(dst: str, meta: dict[str, Any], *, language: str = "c", line: int = 1) -> Edge:
    edge = Edge.create(
        src=f"{language}:/a.x:1-9:f:function", dst=dst, edge_type="calls", line=line,
        origin=language, evidence_type="ast_call_direct", confidence=0.5, origin_run_id="r1")
    edge.is_resolved = False
    edge.meta = dict(meta)
    return edge


class TestTheSitesOfAnEdge:
    def test_a_list_is_every_sites_construct(self) -> None:
        assert site_constructs({"call_construct_values": [None, "method"]}) == (None, "method")

    def test_a_single_value_is_one_site(self) -> None:
        assert site_constructs({"call_construct": "function"}) == ("function",)

    @pytest.mark.parametrize("meta", [None, {}, {"call_construct": 3},
                                      {"call_construct_values": []}])
    def test_an_edge_that_states_nothing_is_one_site_with_no_construct(self, meta: Any) -> None:
        assert site_constructs(meta) == (None,)

    def test_a_value_that_is_no_string_is_a_site_with_no_construct(self) -> None:
        assert site_constructs({"call_construct_values": ["method", 3]}) == ("method", None)

    def test_a_method_call_at_one_site_is_one(self) -> None:
        assert is_method_call_at_some_site({"call_construct": "method"})
        assert is_method_call_at_some_site({"call_construct_values": [None, "method"]})
        assert not is_method_call_at_some_site({"call_construct_values": [None, "function"]})
        assert not is_method_call_at_some_site({})

    def test_the_first_site_that_matches_answers(self) -> None:
        asked: list[Optional[str]] = []

        def match(construct: Optional[str]) -> Optional[str]:
            asked.append(construct)
            return "row" if construct == "function" else None

        assert first_site_match({"call_construct_values": ["method", "function", "pipe"]},
                                match) == "row"
        assert asked == ["method", "function"], "it stops at the first site that matches"

    def test_no_site_matching_is_no_match(self) -> None:
        assert first_site_match(BARE_AND_ON_A_RECEIVER, lambda construct: None) is None


class TestTheDeclaration:
    def test_both_keys_are_per_call_site(self) -> None:
        assert {"call_construct", "receiver"} <= per_call_site_keys()

    def test_both_are_receiver_facts(self) -> None:
        assert {"call_construct", "receiver"} <= set(RECEIVER_FACT_KEYS)

    def test_a_bare_call_folded_with_a_call_on_a_receiver_states_both(self) -> None:
        stub = "java:external:0-0:get:unresolved"
        bare = _edge(stub, {"call_construct": "function"}, language="java", line=3)
        on_receiver = _edge(stub, {"call_construct": "method", "receiver": "typed_var"},
                            language="java", line=4)
        [folded] = deduplicate_edges([bare, on_receiver])
        assert "call_construct" not in folded.meta and "receiver" not in folded.meta
        assert folded.meta["call_construct_values"] == ["function", "method"]
        assert folded.meta["receiver_values"] == [None, "typed_var"]
        assert receiver_varies_by_site(folded.meta), "the binding linkers leave it unbound"

    def test_sites_that_agree_keep_the_single_value(self) -> None:
        stub = "java:external:0-0:get:unresolved"
        [folded] = deduplicate_edges([
            _edge(stub, {"call_construct": "method"}, language="java", line=3),
            _edge(stub, {"call_construct": "method"}, language="java", line=4)])
        assert folded.meta["call_construct"] == "method"
        assert not receiver_varies_by_site(folded.meta)

    @pytest.mark.parametrize("key", ["call_construct", "receiver"])
    def test_a_difference_in_either_key_alone_is_a_receiver_that_varies(self, key: str) -> None:
        assert receiver_varies_by_site({f"{key}_values": [None, "x"]})


class TestTheIoBoundaryGate:
    """``c``'s ``chmod`` is a function row a bare call reaches with no module.
    ``javascript``'s ``URL`` is a row that is read, not called: a bare call
    reaches it, a construction and a method call do not."""

    def _tagged(self, language: str, name: str, meta: dict[str, Any]) -> bool:
        edge = _edge(f"{language}:external:0-0:{name}:unresolved", meta, language=language)
        return tag_io_boundaries([edge], {language: load_catalog(language)}) == 1

    def test_the_fixtures_are_what_they_are_said_to_be(self) -> None:
        assert self._tagged("c", "chmod", {"call_construct": "function"})
        assert not self._tagged("c", "chmod", {"call_construct": "method"})
        assert self._tagged("javascript", "URL", {"call_construct": "function"})
        assert not self._tagged("javascript", "URL", {"call_construct": "constructor"})
        assert not self._tagged("javascript", "URL", {"call_construct": "method"})

    def test_a_crossing_at_one_site_is_a_crossing(self) -> None:
        assert self._tagged("c", "chmod", BARE_AND_ON_A_RECEIVER)
        assert self._tagged("c", "chmod", {"call_construct_values": ["method", "function"]})

    def test_sites_none_of_which_reaches_the_row_do_not_match(self) -> None:
        """Read as "no construct stated", the edge would match as a bare call,
        which neither of its sites is."""
        assert not self._tagged(
            "javascript", "URL", {"call_construct_values": ["constructor", "method"]})


class TestTheTaintMatch:
    def test_every_site_is_asked_until_one_matches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        asked: list[Optional[str]] = []

        def match(index: Any, dst: str, ambiguous: Any, *, call_construct: Optional[str],
                  **facts: Any) -> Optional[str]:
            asked.append(call_construct)
            assert facts["edge_meta"] == BARE_AND_ON_A_RECEIVER and facts["language"] == "c"
            return "row" if call_construct == "method" else None

        monkeypatch.setattr(taint, "_match_propagation_entry", match)
        edge = {"dst": "c:external:0-0:read:unresolved", "meta": BARE_AND_ON_A_RECEIVER}
        assert taint._row_of({}, edge, frozenset(), "c") == "row"
        assert asked == ["function", "method"]

    def test_an_edge_with_no_meta_is_asked_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        asked: list[Optional[str]] = []
        monkeypatch.setattr(
            taint, "_match_propagation_entry",
            lambda *a, call_construct, **k: asked.append(call_construct))
        assert taint._row_of({}, {"dst": "c:external:0-0:read:unresolved"}, frozenset(), "c") is None
        assert asked == [None]


def _on_some_site(edge: dict[str, Any]) -> dict[str, Any]:
    """``edge`` folded with a bare call of the same name: method at one site."""
    meta = {k: v for k, v in edge["meta"].items() if k != "call_construct"}
    return {**edge, "meta": {**meta, "call_construct_values": ["function", "method"]}}


class TestTheClaimCheckersReceiverReaders:
    def test_an_untyped_receiver_at_one_site_is_counted(self) -> None:
        catalogs = {"python": _py_catalog()}
        single = [_untyped("sendall")]
        folded = [_on_some_site(_untyped("sendall"))]
        assert unknown_receiver_scope(single, catalogs)[0] == 1  # reach
        assert unknown_receiver_scope(folded, catalogs) == unknown_receiver_scope(single, catalogs)
        assert untyped_receiver_sites(single, catalogs)  # reach
        assert untyped_receiver_sites(folded, catalogs) == untyped_receiver_sites(single, catalogs)

    def test_an_accessor_named_receiver_at_one_site_is_counted(self) -> None:
        catalogs = {"python": _accessor_catalog()}
        single, folded = [_accessor_named()], [_on_some_site(_accessor_named())]
        assert accessor_name_receiver_sites(single, catalogs)  # reach
        assert accessor_name_receiver_sites(folded, catalogs) == accessor_name_receiver_sites(
            single, catalogs)
        assert accessor_name_receiver_scope(single, catalogs)[0] == 1  # reach
        assert accessor_name_receiver_scope(folded, catalogs) == accessor_name_receiver_scope(
            single, catalogs)

    def test_an_edge_that_is_a_method_call_at_no_site_is_not_counted(self) -> None:
        catalogs = {"python": _py_catalog()}
        edge = _untyped("upload_file")
        edge["meta"] = {**edge["meta"], "call_construct": "function"}
        assert unknown_receiver_scope([edge], catalogs)[0] == 0


class TestTheStarvationCheck:
    _INTO_FILE: ClassVar[dict[str, Any]] = {"type": "calls", "src": "rust:src/main.rs:1-2:main:function",
                  "dst": "rust:std::fs::File:0-0:read_to_string:external_symbol"}
    _ELSEWHERE: ClassVar[dict[str, Any]] = {"type": "calls", "src": "rust:src/main.rs:1-2:main:function",
                  "dst": "rust:x:0-0:y:external_symbol"}

    def _starved(self, into_file: dict[str, Any], elsewhere: dict[str, Any]) -> bool:
        edges = [{**self._INTO_FILE, "meta": into_file}, {**self._ELSEWHERE, "meta": elsewhere}]
        return "std::fs::File" in method_starved_modules(edges, {"rust": load_catalog("rust")})

    def test_the_fixture_starves_and_a_method_call_satisfies(self) -> None:
        assert self._starved({}, {"call_construct": "method"})
        assert not self._starved({"call_construct": "method"}, {"call_construct": "method"})

    def test_a_construct_stated_at_one_site_is_evidence_the_language_stamps_it(self) -> None:
        assert self._starved({}, {"call_construct_values": [None, "method"]})
        assert not self._starved({}, {}), "no construct anywhere: the check abstains"

    def test_a_method_call_at_one_site_satisfies_the_module(self) -> None:
        assert not self._starved({"call_construct_values": [None, "method"]},
                                 {"call_construct": "method"})


class TestTheMagnetDetector:
    def test_any_sites_receiver_class_identifies_the_target(self) -> None:
        edge = _edge("go:external:0-0:Close:unresolved", {}, language="go")
        assert _receiver_was_identified(edge, {"receiver": "typed_var"})  # reach
        assert _receiver_was_identified(edge, {"receiver_values": [None, "typed_var"]})
        assert not _receiver_was_identified(edge, {"receiver_values": [None, "generic"]})
        assert not _receiver_was_identified(edge, {})
