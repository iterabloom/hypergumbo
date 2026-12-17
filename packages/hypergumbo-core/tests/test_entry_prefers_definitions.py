# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/slice.py
"""A name lookup prefers a real definition over ``external_symbol`` placeholders.

``neqo_http3conn_close`` is a Rust function AND the name a C++ wrapper calls
unresolved, so the map holds the definition and the boundary placeholder
``cpp:external:0-0:neqo_http3conn_close:external_symbol`` (path ``<external>``).
``explain NAME`` and ``slice --entry NAME`` resolve names through the shared
:func:`prefer_definitions` before the ambiguity policy: one real definition
beside placeholders resolves to it; two real definitions in two files still
refuse; a name only placeholders carry still resolves to the placeholder.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_explain
from hypergumbo_core.ir import Symbol
from hypergumbo_core.schema import SCHEMA_VERSION
from hypergumbo_core.slice import AmbiguousEntryError, SliceQuery, prefer_definitions, slice_graph

RUST_DEF = "rust:glue/src/lib.rs:10-12:neqo_close:function"
OTHER_DEF = "rust:other/src/lib.rs:3-4:neqo_close:function"
CPP_STUB = "cpp:external:0-0:neqo_close:external_symbol"
C_STUB = "c:external:0-0:neqo_close:external_symbol"


def _node(node_id: str) -> dict[str, Any]:
    lang, path, span, name, kind = node_id.split(":")
    start, end = (int(x) for x in span.split("-"))
    return {
        "id": node_id, "name": name, "kind": kind, "language": lang,
        "path": "<external>" if path == "external" else path,
        "span": {"start_line": start, "end_line": end, "start_col": 0, "end_col": 0},
    }


def _symbols(*ids: str) -> list[Symbol]:
    return [Symbol.from_dict(_node(i)) for i in ids]


class _Args:
    pass


def _explain(tmp_path: Path, *ids: str) -> int:
    (tmp_path / "hypergumbo.results.json").write_text(json.dumps({
        "schema_version": SCHEMA_VERSION, "nodes": [_node(i) for i in ids], "edges": [],
    }))
    args = _Args()
    args.symbol = "neqo_close"  # type: ignore[attr-defined]
    args.path = str(tmp_path)  # type: ignore[attr-defined]
    args.input = None  # type: ignore[attr-defined]
    return cmd_explain(args)


def test_prefer_definitions_rule() -> None:
    real, cpp, c = _symbols(RUST_DEF, CPP_STUB, C_STUB)
    assert prefer_definitions([cpp, real, c]) == [real]
    assert prefer_definitions([cpp, c]) == [cpp, c]  # only placeholders: kept
    assert prefer_definitions([]) == []


def test_slice_entry_resolves_to_the_definition() -> None:
    nodes = _symbols(RUST_DEF, CPP_STUB)
    result = slice_graph(nodes, [], SliceQuery(entrypoint="neqo_close", reverse=True))
    assert list(result.entry_nodes) == [RUST_DEF]


def test_slice_entry_two_definitions_still_ambiguous() -> None:
    nodes = _symbols(RUST_DEF, OTHER_DEF, CPP_STUB)
    with pytest.raises(AmbiguousEntryError) as exc:
        slice_graph(nodes, [], SliceQuery(entrypoint="neqo_close"))
    assert sorted(c.id for c in exc.value.candidates) == sorted([RUST_DEF, OTHER_DEF])


def test_slice_entry_placeholder_only_still_found() -> None:
    nodes = _symbols(CPP_STUB)
    result = slice_graph(nodes, [], SliceQuery(entrypoint="neqo_close"))
    assert list(result.entry_nodes) == [CPP_STUB]


def test_explain_resolves_to_the_definition(tmp_path: Path, capsys: Any) -> None:
    rc = _explain(tmp_path, RUST_DEF, CPP_STUB, C_STUB)
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert "Ambiguous entry" not in err
    assert "glue/src/lib.rs:10" in out
    assert "<external>" not in out


def test_explain_two_definitions_still_refused(tmp_path: Path, capsys: Any) -> None:
    rc = _explain(tmp_path, RUST_DEF, OTHER_DEF, CPP_STUB)
    _, err = capsys.readouterr()
    assert rc == 1
    assert "Ambiguous entry" in err
    assert "glue/src/lib.rs" in err and "other/src/lib.rs" in err
    assert CPP_STUB not in err


def test_explain_placeholder_only_still_found(tmp_path: Path, capsys: Any) -> None:
    rc = _explain(tmp_path, CPP_STUB)
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert "neqo_close" in out


def test_explain_first_converts_no_match(tmp_path: Path, capsys: Any, monkeypatch) -> None:
    """``--first`` keeps the top match: a broad spec may match a large share
    of a map of millions, so the matches stay the map's dicts."""
    def refuse(cls, data):
        raise AssertionError("a match was converted to a Symbol")

    monkeypatch.setattr(Symbol, "from_dict", classmethod(refuse))
    (tmp_path / "hypergumbo.results.json").write_text(json.dumps({
        "schema_version": SCHEMA_VERSION, "edges": [],
        "nodes": [_node(i) for i in (CPP_STUB, RUST_DEF, OTHER_DEF)]}))
    args = _Args()
    args.symbol, args.path, args.input, args.first = (  # type: ignore[attr-defined]
        "neqo_close", str(tmp_path), None, True)
    rc = cmd_explain(args)
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert "glue/src/lib.rs:10" in out and "<external>" not in out


def test_prefer_definitions_on_map_dicts() -> None:
    nodes = [_node(CPP_STUB), _node(RUST_DEF)]
    assert prefer_definitions(nodes, kind=lambda n: n["kind"]) == [nodes[1]]
