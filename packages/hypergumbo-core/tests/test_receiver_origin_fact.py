# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fact ``meta["receiver_origin"]``: its shape, its one writer, its
registry entry (ADR-0064, "Step 1 after the rollout").

The pass that reads it is pinned in ``test_receiver_origin_pass.py``; the
two linkers that refuse on it in ``test_receiver_origin_refusals.py``.
"""
from __future__ import annotations

from typing import Any

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.axis_meta_keys import META_KEYS, per_call_site_keys
from hypergumbo_core.ir import RECEIVER_FACT_KEYS, deduplicate_edges, receiver_varies_by_site
from hypergumbo_core.receiver_origin import (
    BUILTIN_VALUE,
    CALL,
    DEPTH_CAP,
    RECEIVER_ORIGIN_KEY,
    builtin_value_origin,
    call_origin,
    stated,
    well_formed,
)

_CALLER = "kotlin:src/App.kt:1-9:App.run:method"


def _chain(links: int) -> dict[str, Any] | None:
    """``f1().f2()...fN()``: the origin of the receiver of a call on fN's result."""
    origin: dict[str, Any] | None = None
    for n in range(1, links + 1):
        origin = call_origin(f"f{n}", receiver=origin)
        if origin is None:
            return None
    return origin


class TestTheBuilders:
    def test_a_local_bound_to_a_call_on_a_typed_receiver(self) -> None:
        """``val x = a.f(1); x.g()`` with ``a: A``."""
        assert call_origin(
            "f", argument_count=1, receiver_type_hint="A", call_construct="method",
        ) == {
            "kind": "call", "callee": "f", "argument_count": 1,
            "receiver_type_hint": "A", "call_construct": "method",
        }

    def test_a_chain(self) -> None:
        """``f().g().h()``: the receiver of ``h`` is ``g``'s result, whose
        receiver is ``f``'s."""
        inner = call_origin("f", argument_count=0, enclosing_class="App")
        assert call_origin(
            "g", argument_count=0, call_construct="method", receiver=inner,
        ) == {
            "kind": "call", "callee": "g", "argument_count": 0, "call_construct": "method",
            "receiver": {"kind": "call", "callee": "f", "argument_count": 0,
                         "enclosing_class": "App"},
        }

    def test_a_call_on_a_named_owner_and_one_on_the_parent(self) -> None:
        """``val x = Util.make()`` and ``val y = super.make()``."""
        assert call_origin("make", qualifier="Util", call_construct="method") == {
            "kind": "call", "callee": "make", "qualifier": "Util", "call_construct": "method",
        }
        assert call_origin("make", enclosing_class="App", super_receiver=True) == {
            "kind": "call", "callee": "make", "enclosing_class": "App", "super_receiver": True,
        }

    def test_only_what_is_given(self) -> None:
        assert call_origin("make") == {"kind": CALL, "callee": "make"}
        assert call_origin("make", super_receiver=False) == {"kind": CALL, "callee": "make"}
        assert builtin_value_origin() == {"kind": BUILTIN_VALUE}

    def test_a_literal_under_a_call(self) -> None:
        """``"x".trim().length``: the receiver of ``trim`` is the language's."""
        assert call_origin("trim", receiver=builtin_value_origin()) == {
            "kind": "call", "callee": "trim", "receiver": {"kind": "builtin_value"},
        }

    def test_the_cap(self) -> None:
        assert DEPTH_CAP == 8
        reach = _chain(DEPTH_CAP)
        assert reach is not None and well_formed(reach)
        assert _chain(DEPTH_CAP + 1) is None

    def test_what_the_builder_will_not_state(self) -> None:
        assert call_origin("") is None
        # A receiver beside a fact that already names it is two answers.
        assert call_origin("g", receiver_type_hint="A", receiver=call_origin("f")) is None
        assert call_origin("m", call_construct="nonsense") is None

    def test_the_builder_does_not_share_the_inner_value(self) -> None:
        inner = call_origin("f")
        assert inner is not None
        outer = call_origin("g", receiver=inner)
        assert outer is not None
        inner["callee"] = "changed"
        assert outer["receiver"]["callee"] == "f"


class TestTheReader:
    @pytest.mark.parametrize("value", [
        {"kind": "call", "callee": "f"},
        {"kind": "builtin_value"},
        {"kind": "call", "callee": "f", "argument_count": 0, "qualifier": "Util",
         "call_construct": "function"},
        {"kind": "call", "callee": "f", "enclosing_class": "App", "super_receiver": True},
    ])
    def test_well_formed(self, value: dict[str, Any]) -> None:
        assert well_formed(value)
        assert stated({RECEIVER_ORIGIN_KEY: value}) == value

    @pytest.mark.parametrize("value", [
        None, "call", ["call"], {}, {"kind": "value"},
        {"kind": "builtin_value", "callee": "f"},
        {"kind": "call"}, {"kind": "call", "callee": ""}, {"kind": "call", "callee": 3},
        {"kind": "call", "callee": "f", "unknown": 1},
        {"kind": "call", "callee": "f", "argument_count": True},
        {"kind": "call", "callee": "f", "argument_count": -1},
        {"kind": "call", "callee": "f", "argument_count": "1"},
        {"kind": "call", "callee": "f", "qualifier": ""},
        {"kind": "call", "callee": "f", "super_receiver": False},
        {"kind": "call", "callee": "f", "call_construct": "nonsense"},
        {"kind": "call", "callee": "f", "receiver": "x"},
        {"kind": "call", "callee": "f", "receiver": {"kind": "call"}},
        {"kind": "call", "callee": "g", "qualifier": "U", "receiver": {"kind": "call", "callee": "f"}},
        {"kind": "call", "callee": "g", "enclosing_class": "A",
         "receiver": {"kind": "builtin_value"}},
    ])
    def test_malformed_is_no_origin(self, value: object) -> None:
        assert not well_formed(value)
        assert stated({RECEIVER_ORIGIN_KEY: value}) is None

    def test_too_deep_is_no_origin(self) -> None:
        deep: dict[str, Any] = {"kind": "call", "callee": "f0"}
        for n in range(1, DEPTH_CAP):
            deep = {"kind": "call", "callee": f"f{n}", "receiver": deep}
        assert well_formed(deep)
        assert not well_formed({"kind": "call", "callee": "over", "receiver": deep})

    def test_no_meta_no_key(self) -> None:
        assert stated(None) is None
        assert stated({}) is None


def _stub(**facts: Any) -> Any:
    return make_unresolved_edge(
        "kotlin", _CALLER, "g", 3, "test-pass", "test-run", **facts,
    )


class TestTheOneWriter:
    def test_the_stub_carries_it(self) -> None:
        origin = call_origin("f", argument_count=1, receiver_type_hint="A")
        meta = _stub(receiver_origin=origin, call_construct="method").meta
        assert meta is not None and meta[RECEIVER_ORIGIN_KEY] == origin

    def test_a_builtin_value(self) -> None:
        meta = _stub(receiver_origin=builtin_value_origin()).meta
        assert meta is not None and meta[RECEIVER_ORIGIN_KEY] == {"kind": "builtin_value"}

    @pytest.mark.parametrize("fact", [
        {"receiver_type_hint": "A"}, {"qualifier": "Util"}, {"super_receiver": True},
        {"inherited_field_receiver": "client"},
    ])
    def test_not_beside_a_fact_that_says_what_the_receiver_is(
        self, fact: dict[str, Any],
    ) -> None:
        meta = _stub(receiver_origin=call_origin("f"), enclosing_class="App", **fact).meta
        assert meta is not None and RECEIVER_ORIGIN_KEY not in meta
        # Control: the same stub without the fact carries it.
        meta = _stub(receiver_origin=call_origin("f"), enclosing_class="App").meta
        assert meta is not None and RECEIVER_ORIGIN_KEY in meta

    def test_none_writes_nothing(self) -> None:
        assert RECEIVER_ORIGIN_KEY not in (_stub(receiver_origin=None).meta or {})
        assert RECEIVER_ORIGIN_KEY not in (_stub().meta or {})

    def test_a_malformed_value_is_refused_loudly(self) -> None:
        with pytest.raises(ValueError, match="receiver_origin"):
            _stub(receiver_origin={"kind": "call"})

    def test_the_stub_does_not_share_the_value(self) -> None:
        origin = call_origin("f", receiver=call_origin("e"))
        assert origin is not None
        first, second = _stub(receiver_origin=origin), _stub(receiver_origin=origin)
        assert first.meta is not None and second.meta is not None
        first.meta[RECEIVER_ORIGIN_KEY]["receiver"]["callee"] = "changed"
        assert second.meta[RECEIVER_ORIGIN_KEY]["receiver"]["callee"] == "e"
        assert origin["receiver"]["callee"] == "e"


class TestTheRegistry:
    def test_declared_per_call_site_on_the_call_family(self) -> None:
        (spec,) = [s for s in META_KEYS if s.name == RECEIVER_ORIGIN_KEY]
        assert spec.axis == "edge_meta" and spec.per_call_site
        assert spec.applicable_edge_types == frozenset({"calls", "instantiates"})
        assert spec.write_discipline == "single_writer"
        assert RECEIVER_ORIGIN_KEY in per_call_site_keys()

    def test_a_receiver_fact(self) -> None:
        assert RECEIVER_ORIGIN_KEY in RECEIVER_FACT_KEYS

    def test_the_return_type_is_described_as_written(self) -> None:
        (spec,) = [s for s in META_KEYS if s.name == "return_type"]
        assert "as the source writes it" in spec.description
        assert "type arguments kept" in spec.description


class TestTheFold:
    """Two sites of one caller calling ``g`` fold into one stub."""

    def _folded(self, *origins: dict[str, Any] | None) -> dict[str, Any]:
        stubs = [
            make_unresolved_edge(
                "kotlin", _CALLER, "g", 3 + n, "test-pass", "test-run",
                call_construct="method", receiver_origin=origin,
            )
            for n, origin in enumerate(origins)
        ]
        (edge,) = deduplicate_edges(stubs)
        return edge.meta or {}

    def test_sites_with_different_origins_keep_both(self) -> None:
        f, h = call_origin("f"), call_origin("h", argument_count=1)
        meta = self._folded(f, h)
        assert RECEIVER_ORIGIN_KEY not in meta
        assert meta["receiver_origin_values"] == sorted([f, h], key=repr)
        assert receiver_varies_by_site(meta)

    def test_a_site_with_none_is_a_site(self) -> None:
        f = call_origin("f")
        meta = self._folded(None, f)
        assert RECEIVER_ORIGIN_KEY not in meta
        assert meta["receiver_origin_values"] == [None, f]
        assert receiver_varies_by_site(meta)

    def test_sites_that_agree_keep_the_one_key(self) -> None:
        f = call_origin("f", argument_count=2)
        meta = self._folded(f, call_origin("f", argument_count=2))
        assert meta[RECEIVER_ORIGIN_KEY] == f
        assert "receiver_origin_values" not in meta
        assert not receiver_varies_by_site(meta)
