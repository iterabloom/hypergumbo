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
    #: Child index -> field name (Scala's clause names its parameters by field).
    fields: dict[int, str] = field(default_factory=dict)

    def field_name_for_child(self, index: int) -> str | None:
        return self.fields.get(index)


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


# The two other shapes the reader takes, which only the analyzers' tests reached:
# Scala's clause has no ``type_parameter`` nodes (its names are the clause's
# children in the ``name`` field), and Kotlin / Swift / C# write constraints in a
# separate ``where`` clause that is hashed with the type-parameter clause.

SCALA = b"def f[A, B <: Ordered[B]](x: A): B"


def _scala_decl() -> _Node:
    bound = _Node("upper_bound", 11, 24, [_Node("type_identifier", 14, 21)])
    clause = _Node(
        "type_parameters", 5, 25,
        [_Node("[", 5, 6), _Node("identifier", 6, 7), _Node(",", 7, 8),
         _Node("identifier", 9, 10), bound, _Node("]", 24, 25)],
        fields={1: "name", 3: "name"},
    )
    return _Node("function_definition", 0, len(SCALA), [_Node("identifier", 4, 5), clause])


def test_a_clause_without_type_parameter_nodes_declares_its_name_fields() -> None:
    """``B`` in the bound is a use of ``B``, renamed; ``Ordered`` (not in the
    ``name`` field) declares nothing and is kept."""
    assert declared_type_parameters(_scala_decl(), SCALA) == (
        ["A", "B"], "[$0, $1 <: Ordered[$1]]")


KOTLIN = b"fun <T> f(x: T) where  T :\n    Comparable<T> {}"


def _kotlin_decl(*, where: bool = True) -> _Node:
    parameter = _Node("type_parameter", 5, 6, [_Node("type_identifier", 5, 6)])
    clause = _Node("type_parameters", 4, 7, [_Node("<", 4, 5), parameter, _Node(">", 6, 7)])
    children = [_Node("fun", 0, 3), clause, _Node("simple_identifier", 8, 9),
                _Node("function_value_parameters", 9, 15)]
    if where:
        children.append(_Node("type_constraints", 16, 44))
    return _Node("function_declaration", 0, len(KOTLIN), children + [_Node("function_body", 45, 47)])


def test_a_where_clause_is_hashed_with_the_type_parameter_clause() -> None:
    """Whitespace-collapsed and renamed by position; the value parameters and
    the body are not the clause."""
    assert declared_type_parameters(_kotlin_decl(), KOTLIN) == (
        ["T"], "<$0> where $0 : Comparable<$0>")
    assert declared_type_parameters(_kotlin_decl(where=False), KOTLIN) == (["T"], "<$0>")
