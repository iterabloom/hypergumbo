# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fact ``meta["arguments"]``: its shape, its one writer, its registry
entry, and how sites of one stub fold (ADR-0064, "Step 1 after the
rollout", ruling 2).

What reads it (``argument_fit``, ``overload_arity.best_by_arguments``) is
pinned in its own tests.
"""
from __future__ import annotations

import json
from typing import Any

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.arguments import (
    ARGUMENTS_KEY,
    KEY_PATH,
    LAMBDA,
    NULL,
    argument_entry,
    stated,
    well_formed,
)
from hypergumbo_core.axis_meta_keys import META_KEYS, per_call_site_keys
from hypergumbo_core.ir import Edge, deduplicate_edges, receiver_varies_by_site
from hypergumbo_core.receiver_origin import builtin_value_origin, call_origin

_CALLER = "java:src/App.java:1-9:App.run:method"


def _stub(arguments: list[dict[str, Any]] | None, *, line: int = 3,
          argument_count: int | None = None) -> Edge:
    count = argument_count if argument_count is not None or arguments is None else len(arguments)
    return make_unresolved_edge(
        "java", _CALLER, "set", line, "test-pass", "test-run",
        call_construct="method", argument_count=count, arguments=arguments,
    )


class TestTheBuilder:
    def test_a_literal_and_a_label(self) -> None:
        assert argument_entry(type_="String") == {"type": "String"}
        assert argument_entry(label="timeout", type_="Int") == {"label": "timeout", "type": "Int"}

    def test_a_shape_and_an_origin(self) -> None:
        origin = call_origin("url", argument_count=1, receiver_type_hint="Server")
        assert argument_entry(shape=LAMBDA) == {"shape": "lambda"}
        assert argument_entry(shape=NULL, label="x") == {"shape": "null", "label": "x"}
        assert argument_entry(shape=KEY_PATH) == {"shape": "key_path"}
        with pytest.raises(ValueError):
            argument_entry(shape=KEY_PATH, trailing=True)  # only a closure is trailing
        assert argument_entry(origin=origin) == {"origin": origin}
        assert argument_entry(shape=LAMBDA, trailing=True) == {"shape": "lambda", "trailing": True}
        assert argument_entry(shape=LAMBDA, trailing=False) == {"shape": "lambda", "trailing": False}

    def test_nothing_stated(self) -> None:
        assert argument_entry() == {}

    @pytest.mark.parametrize("kwargs", [
        {"type_": "String", "shape": LAMBDA},
        {"type_": "String", "origin": call_origin("f")},
        {"shape": NULL, "origin": call_origin("f")},
        {"type_": ""},
        {"label": ""},
        {"shape": "closure"},
        {"origin": builtin_value_origin()},
        {"origin": {"kind": "call"}},
        {"trailing": True},
        {"type_": "Int", "trailing": False},
    ])
    def test_what_the_builder_will_not_state(self, kwargs: dict[str, Any]) -> None:
        with pytest.raises(ValueError):
            argument_entry(**kwargs)

    def test_the_entry_does_not_share_the_origin(self) -> None:
        origin = call_origin("f")
        assert origin is not None
        entry = argument_entry(origin=origin)
        entry["origin"]["callee"] = "changed"
        assert origin["callee"] == "f"


class TestTheReader:
    @pytest.mark.parametrize("value", [
        [], [{}], [{"type": "int"}, {"shape": "lambda"}, {"label": "a"}],
        [{"origin": call_origin("f", argument_count=0)}],
        [{"shape": "lambda", "trailing": False}, {"shape": "lambda", "trailing": True}],
    ])
    def test_well_formed(self, value: list[dict[str, Any]]) -> None:
        assert well_formed(value)
        assert stated({ARGUMENTS_KEY: value}) == value

    @pytest.mark.parametrize("value", [
        None, {}, "String", [None], [{"type": 1}], [{"type": "a", "shape": "null"}],
        [{"kind": "x"}], [{"shape": "block"}], [{"origin": {"kind": "builtin_value"}}],
        [{"label": None}], [{"trailing": True}], [{"shape": "lambda", "trailing": 1}],
    ])
    def test_malformed_states_nothing(self, value: object) -> None:
        assert not well_formed(value)
        assert stated({ARGUMENTS_KEY: value}) is None

    def test_no_meta_no_key(self) -> None:
        assert stated(None) is None
        assert stated({"argument_count": 2}) is None


class TestTheWriter:
    def test_the_stub_carries_it(self) -> None:
        arguments = [argument_entry(type_="String"), argument_entry(shape=LAMBDA)]
        stub = _stub(arguments)
        assert stub.meta is not None
        assert stub.meta[ARGUMENTS_KEY] == arguments
        assert stub.meta["argument_count"] == 2

    def test_control_none_writes_nothing(self) -> None:
        stub = _stub(None, argument_count=2)
        assert ARGUMENTS_KEY not in (stub.meta or {})

    def test_an_empty_list_is_a_call_of_no_arguments(self) -> None:
        assert (_stub([]).meta or {})[ARGUMENTS_KEY] == []

    @pytest.mark.parametrize("count", [None, 1, 3])
    def test_a_length_other_than_the_count_is_refused(self, count: int | None) -> None:
        with pytest.raises(ValueError):
            make_unresolved_edge(
                "java", _CALLER, "set", 3, "test-pass", "test-run",
                argument_count=count, arguments=[{}, {}],
            )

    def test_a_malformed_list_is_refused_loudly(self) -> None:
        with pytest.raises(ValueError):
            _stub([{"type": "a", "shape": "null"}])

    def test_the_stub_does_not_share_the_list(self) -> None:
        arguments = [{"type": "String"}]
        first, second = _stub(arguments), _stub(arguments, line=4)
        assert first.meta is not None and second.meta is not None
        first.meta[ARGUMENTS_KEY][0]["type"] = "changed"
        assert second.meta[ARGUMENTS_KEY][0]["type"] == "String"
        assert arguments[0]["type"] == "String"


class TestTheRegistry:
    def test_declared_per_call_site_on_the_call_family(self) -> None:
        (spec,) = [s for s in META_KEYS if s.name == ARGUMENTS_KEY]
        assert spec.axis == "edge_meta" and spec.per_call_site
        assert spec.applicable_edge_types == frozenset({"calls", "instantiates"})
        assert spec.write_discipline == "single_writer"
        assert ARGUMENTS_KEY in per_call_site_keys()

    def test_not_a_receiver_fact(self) -> None:
        """Sites that differ about their arguments say nothing about the
        receiver: such a stub is still answered, by count alone."""
        meta = {"arguments_values": [[{"type": "int"}], [{"type": "String"}]]}
        assert not receiver_varies_by_site(meta)


class TestTheFold:
    """Two sites of one caller calling ``set`` fold into one stub: a list of
    dicts goes through ``ir._absorb_call_site`` as a nested dict does."""

    def _folded(self, *lists: list[dict[str, Any]] | None) -> dict[str, Any]:
        stubs = [_stub(arguments, line=3 + n, argument_count=1) for n, arguments in enumerate(lists)]
        (edge,) = deduplicate_edges(stubs)
        return edge.meta or {}

    def test_sites_with_different_lists_keep_both(self) -> None:
        a, b = [{"type": "String"}], [{"type": "byte[]"}]
        meta = self._folded(a, b)
        assert ARGUMENTS_KEY not in meta
        assert meta["arguments_values"] == sorted([a, b], key=repr)
        assert stated(meta) is None

    def test_a_site_with_none_is_a_site(self) -> None:
        a = [{"type": "String"}]
        meta = self._folded(None, a)
        assert ARGUMENTS_KEY not in meta
        assert meta["arguments_values"] == [None, a]

    def test_sites_that_agree_keep_the_one_key(self) -> None:
        meta = self._folded([{"type": "String"}], [{"type": "String"}])
        assert meta[ARGUMENTS_KEY] == [{"type": "String"}]
        assert "arguments_values" not in meta
        assert stated(meta) == [{"type": "String"}]

    def test_a_written_map_reads_back_the_same(self) -> None:
        """Through JSON, as a map on disk holds it: both the key and its
        ``_values`` companion come back as the reader takes them."""
        agreed = json.loads(json.dumps(self._folded([{"label": "x", "type": "int"}],
                                                    [{"label": "x", "type": "int"}])))
        assert stated(agreed) == [{"label": "x", "type": "int"}]
        differed = json.loads(json.dumps(self._folded([{"shape": "null"}], [{}])))
        assert differed["arguments_values"] == sorted([[{}], [{"shape": "null"}]], key=repr)
        assert stated(differed) is None
