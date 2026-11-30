# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/base.py
"""``declared_type_parameters`` / ``normalize_with_type_parameters`` read the
type-parameter clause through a caller-given ``clause_text`` (WI-pumut,
stable-id v21): TypeScript passes its hashed-text reader, which writes a type
parameter's default as its presence. The default reads the clause as written,
so the six languages of v16 hash what they did.

The nodes are minimal stand-ins with the attributes the two functions read:
core's tests carry no grammar with type parameters.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from hypergumbo_core.analyze.base import declared_type_parameters, normalize_with_type_parameters


@dataclass
class _Node:
    type: str
    start_byte: int
    end_byte: int
    children: list["_Node"] = field(default_factory=list)

    def field_name_for_child(self, _index: int) -> None:
        return None


SOURCE = b"f<K = string>(x: K)"


def _decl() -> _Node:
    name = _Node("type_identifier", 2, 3)
    parameter = _Node("type_parameter", 2, 12, [name])
    clause = _Node("type_parameters", 1, 13, [_Node("<", 1, 2), parameter, _Node(">", 12, 13)])
    return _Node("function_declaration", 0, len(SOURCE), [_Node("identifier", 0, 1), clause])


def test_the_default_reads_the_clause_as_written() -> None:
    assert declared_type_parameters(_decl(), SOURCE) == (["K"], "<$0 = string>")


def test_a_caller_reads_the_clause_its_own_way() -> None:
    def hashed(node: object, source: bytes) -> str:
        return "<K = ...>"

    assert declared_type_parameters(_decl(), SOURCE, hashed) == (["K"], "<$0 = ...>")
    got = normalize_with_type_parameters(
        lambda signature, type_params: f"({type_params})", "(x: K)", _decl(), SOURCE,
        clause_text=hashed,
    )
    assert got == "<$0 = ...>(['K'])"
