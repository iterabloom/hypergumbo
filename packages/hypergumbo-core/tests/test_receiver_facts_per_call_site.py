# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stub that stands for several call sites states no one site's receiver.

One caller calling one name twice folds into one unresolved edge
(``deduplicate_edges``). What each site says about its receiver can differ:
``a.get()`` beside ``b.get()``, ``get()`` beside ``x.get()``, ``A y;`` beside
``A z("n");``. The eight keys below are per call site (audit 0031, defect 1):
the singular key stays only while every site agrees, and otherwise
``<key>_values`` lists what the sites said, a site that said nothing as
``None``.

A reader that takes a missing receiver key to mean "a bare call" must not do
so when the key is missing because the sites disagree. ``ir.receiver_varies_by_site``
is that question; the three linkers that read absence as a fact and the
owner-ancestor stamp ask it and leave such a stub alone.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.axis_meta_keys import per_call_site_keys
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import (
    RECEIVER_FACT_KEYS,
    Edge,
    Span,
    Symbol,
    deduplicate_edges,
    receiver_varies_by_site,
)
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.single_holder_name import link_single_holder_name
from hypergumbo_core.owner_ancestry import (
    EXTERNAL_OWNER_ANCESTORS_KEY,
    stamp_external_owner_ancestors,
)

_CALLER = "java:src/App.java:1-9:App.run:method"


def _stub(line: int, **facts: Any) -> Edge:
    return make_unresolved_edge("java", _CALLER, "get", line, "test-pass", "test-run", **facts)


def _folded(*sites: dict[str, Any]) -> dict[str, Any]:
    (edge,) = deduplicate_edges([_stub(3 + n, **facts) for n, facts in enumerate(sites)])
    return edge.meta or {}


class TestTheRegistry:
    @pytest.mark.parametrize("key", [
        "receiver_type_hint", "receiver_type_id", "qualifier", "enclosing_class",
        "enclosing_class_id", "inherited_field_receiver", "super_receiver",
        "argument_count",
    ])
    def test_the_key_is_per_call_site(self, key: str) -> None:
        assert key in per_call_site_keys()

    def test_every_key_the_question_reads_can_vary(self) -> None:
        """Else ``receiver_varies_by_site`` asks about a list nothing writes."""
        assert set(RECEIVER_FACT_KEYS) <= per_call_site_keys()


class TestTheFold:
    @pytest.mark.parametrize(("key", "first", "second", "values"), [
        ("argument_count", 0, 1, [0, 1]),
        ("receiver_type_hint", "Cache", "Store", ["Cache", "Store"]),
        ("qualifier", "Util", "Other", ["Other", "Util"]),
        ("inherited_field_receiver", "a", "b", ["a", "b"]),
    ])
    def test_two_sites_that_differ_keep_both(
        self, key: str, first: Any, second: Any, values: list[Any],
    ) -> None:
        meta = _folded({key: first}, {key: second})
        assert key not in meta
        assert meta[f"{key}_values"] == values

    @pytest.mark.parametrize(("key", "value"), [
        ("receiver_type_hint", "Cache"), ("enclosing_class", "App"),
        ("super_receiver", True), ("qualifier", "Util"), ("argument_count", 2),
    ])
    def test_a_site_that_does_not_say_is_a_site(self, key: str, value: Any) -> None:
        meta = _folded({}, {key: value})
        assert key not in meta
        assert meta[f"{key}_values"] == [None, value]

    def test_sites_that_agree_keep_the_one_key(self) -> None:
        meta = _folded(
            {"receiver_type_hint": "Cache", "argument_count": 1},
            {"receiver_type_hint": "Cache", "argument_count": 1},
        )
        assert meta["receiver_type_hint"] == "Cache" and meta["argument_count"] == 1
        assert not [key for key in meta if key.endswith("_values")]
        assert meta["call_lines"] == [3, 4]

    def test_the_ids_go_with_their_names(self) -> None:
        """``get()`` in ``App`` beside ``x.get()`` on a typed ``x``: py.py and
        java.py write ids beside the names, and an id left standing alone
        would still name one site's class for both."""
        bare = _stub(3, enclosing_class="App")
        bare.meta["enclosing_class_id"] = "java:src/App.java:1-9:App:class"  # type: ignore[index]
        typed = _stub(4, receiver_type_hint="Cache")
        typed.meta["receiver_type_id"] = "java:src/Cache.java:1-9:Cache:class"  # type: ignore[index]
        (edge,) = deduplicate_edges([bare, typed])
        meta = edge.meta or {}
        for key in ("enclosing_class", "enclosing_class_id",
                    "receiver_type_hint", "receiver_type_id"):
            assert key not in meta
            assert None in meta[f"{key}_values"] and len(meta[f"{key}_values"]) == 2


class TestTheQuestion:
    @pytest.mark.parametrize("key", RECEIVER_FACT_KEYS)
    def test_a_receiver_key_whose_sites_differ(self, key: str) -> None:
        assert receiver_varies_by_site({f"{key}_values": [None, "x"]})

    def test_one_site_or_agreeing_sites_do_not(self) -> None:
        assert not receiver_varies_by_site({"receiver_type_hint": "Cache"})
        assert not receiver_varies_by_site({})
        assert not receiver_varies_by_site(None)

    def test_a_count_that_differs_is_not_a_receiver_that_differs(self) -> None:
        """``f(1)`` beside ``f(1, 2)``: with no count the overloads are not
        narrowed, which refuses more and binds nothing new."""
        assert not receiver_varies_by_site({"argument_count_values": [1, 2]})

    def test_a_companion_that_is_not_a_list_is_not_read(self) -> None:
        assert not receiver_varies_by_site({"qualifier_values": "Util"})


def _symbol(language: str, kind: str, name: str, path: str, lines: tuple[int, int],
            qualified: str | None = None) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, qualified_name=qualified or name,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def _with(stub: Edge, **meta: Any) -> Edge:
    stub.meta = {**(stub.meta or {}), **meta}
    return stub


class TestALinkerDoesNotReadDisagreementAsABareCall:
    """Each has its control: the same stub with one site's facts is bound."""

    @staticmethod
    def _name_linker(**meta: Any) -> list[str]:
        caller = _symbol("typescript", "function", "run", "src/main.ts", (1, 9))
        holder = _symbol("typescript", "method", "A.drain", "src/lib.ts", (2, 2))
        stub = _with(make_unresolved_edge(
            "typescript", caller.id, "drain", 3, "test-pass", "test-run",
            call_construct="method",
        ), **meta)
        scope = ImportScope(module_kind=MODULES_ARE_FILES, library_names_screened=True)
        result = link_single_holder_name(LinkerContext(
            repo_root=Path("/"), symbols=[caller, holder], edges=[stub],
            import_scopes={"src/main.ts": scope},
        ))
        return [edge.dst for edge in result.edges]

    def test_the_name_linker(self) -> None:
        assert self._name_linker() == ["typescript:src/lib.ts:2-2:A.drain:method"]
        assert self._name_linker(receiver_type_hint_values=[None, "Socket"]) == []
        assert self._name_linker(call_lines=[3, 7]) == [
            "typescript:src/lib.ts:2-2:A.drain:method",
        ]

    @staticmethod
    def _inherited(**meta: Any) -> list[str]:
        """Kotlin ``Request(url)``: one ``Request`` is visible, by a wildcard
        import, so a bare call of the name is bound to it."""
        declared = _symbol("kotlin", "class", "Request", "alpha/Request.kt", (1, 9),
                           qualified="alpha.Request")
        caller = _symbol("kotlin", "function", "run", "app/Main.kt", (10, 20),
                         qualified="app.run")
        stub = _with(make_unresolved_edge(
            "kotlin", caller.id, "Request", 12, "test-pass", "test-run",
        ), **meta)
        scope = ImportScope()
        scope.add_open_wildcard("alpha")
        result = link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[declared, caller], edges=[stub],
            import_scopes={caller.path: scope},
        ))
        return [edge.dst for edge in result.edges]

    def test_the_inherited_calls_linker(self) -> None:
        assert self._inherited() == ["kotlin:alpha/Request.kt:1-9:Request:class"]
        # One of the sites is ``client.Request(url)``, on a typed receiver.
        assert self._inherited(receiver_type_hint_values=[None, "Client"]) == []
        assert self._inherited(qualifier_values=[None, "beta"]) == []

    @staticmethod
    def _recovery(**meta: Any) -> list[str]:
        """A caller that constructs ``Detail`` and calls ``viewDidLoad`` on a
        receiver nothing types: the class it constructs is taken as the
        receiver's."""
        caller = _symbol("swift", "method", "Home.viewDidLoad", "A.swift", (5, 9))
        sibling = _symbol("swift", "class", "Detail", "B.swift", (1, 30))
        sibling_load = _symbol("swift", "method", "Detail.viewDidLoad", "B.swift", (10, 20))
        call = Edge.create(
            src=caller.id, dst="swift:external:0-0:viewDidLoad:unresolved",
            edge_type="calls", line=6, origin="test",
            evidence_type="ast_method_unresolved", origin_run_id="test",
            meta={"call_construct": "method", "enclosing_class": "Home", **meta},
        )
        edges = [
            Edge.create(src=caller.id, dst=sibling.id, edge_type="calls", line=8,
                        origin="test", evidence_type="ast_call_direct",
                        origin_run_id="test"),
            Edge.create(src=sibling.id, dst=sibling_load.id, edge_type="contains",
                        line=10, origin="test", evidence_type="ast_call_direct",
                        origin_run_id="test"),
            call,
        ]
        result = link_method_call_recovery(LinkerContext(
            repo_root=Path("/test"), symbols=[caller, sibling, sibling_load], edges=edges,
        ))
        return [edge.dst for edge in result.edges]

    def test_the_recovery_linker(self) -> None:
        assert self._recovery() == ["swift:B.swift:10-20:Detail.viewDidLoad:method"]
        # One of the sites is ``super.viewDidLoad()``.
        assert self._recovery(super_receiver_values=[None, True]) == []


class TestTheOwnerAncestorStamp:
    """``post()`` in ``Api`` (a ``requests.Session``) is a call on the
    session. Folded with ``other.post()`` on a typed ``other`` it is no
    longer one owner's call: the enclosing class is not read for it, and
    each site that states a type is stamped for that type."""

    @staticmethod
    def _stamped(meta: dict[str, Any]) -> Any:
        session = "python:requests:0-0:Session:external_symbol"
        adapter = "python:requests:0-0:HTTPAdapter:external_symbol"
        api = Symbol(
            id="python:app:1-1:Api:class", name="Api", kind="class", language="python",
            path="app", span=Span(1, 1, 0, 0),
        )
        retry = Symbol(
            id="python:app:5-5:Retry:class", name="Retry", kind="class", language="python",
            path="app", span=Span(5, 5, 0, 0),
        )
        call = Edge.create(
            src="python:app:9-9:caller:function",
            dst="python:somewhere:0-0:post:external_symbol", edge_type="calls", line=9,
            origin="test", origin_run_id="test", meta=meta,
        )
        call.is_resolved = False
        parents = [
            Edge.create(src=child.id, dst=parent, edge_type="extends", line=1,
                        origin="test", origin_run_id="test")
            for child, parent in ((api, session), (retry, adapter))
        ]
        stamp_external_owner_ancestors([api, retry], [*parents, call])
        return (call.meta or {}).get(EXTERNAL_OWNER_ANCESTORS_KEY)

    def test_one_owner_is_stamped(self) -> None:
        assert self._stamped({"enclosing_class": "Api"}) == ["requests.Session"]

    def test_the_enclosing_class_is_not_read_for_sites_that_differ(self) -> None:
        assert self._stamped({
            "enclosing_class": "Api", "receiver_type_hint_values": [None, "Other"],
        }) is None
        assert self._stamped({"enclosing_class_values": [None, "Api"]}) is None

    def test_every_typed_site_is_stamped_for_its_type(self) -> None:
        assert self._stamped({"receiver_type_hint_values": [None, "Api"]}) == [
            "requests.Session",
        ]
        assert self._stamped({"receiver_type_hint_values": ["Api<Json>", "Retry"]}) == [
            "requests.Session", "requests.HTTPAdapter",
        ]
        # An id names its type where the name alone would not, and a type
        # two sites both name is walked once.
        assert self._stamped({
            "receiver_type_id_values": [None, "python:app:5-5:Retry:class"],
            "receiver_type_hint_values": [None, "Retry"],
        }) == ["requests.HTTPAdapter"]
