# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/own_member.py
"""The members a type declares, as a call in its body sees them (``own_member``).

The type is found by position (the nearest declared ancestor of the call's
node), its members by the owner-qualified name and by lying inside its span:
a same-named type elsewhere in the file, or no declared type at all, gives
none.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from hypergumbo_core.analyze.base import symbols_at
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.own_member import own_members


@dataclass
class _Node:
    """The three things the walk reads of a syntax node."""

    type: str
    start_point: tuple[int, int]
    parent: Optional["_Node"] = None


def _sym(name: str, kind: str, start: int, end: int, path: str = "a.x") -> Symbol:
    return Symbol(
        id=f"x:{path}:{start}-{end}:{name}:{kind}", name=name, kind=kind, language="x", path=path,
        span=Span(start_line=start, end_line=end, start_col=0, end_col=0),
        origin="test", origin_run_id="test",
    )


def test_the_member_of_the_type_around_the_call() -> None:
    first = _sym("C", "class", 1, 5)
    second = _sym("C", "class", 10, 15)
    in_first = _sym("C.m", "method", 2, 3)
    in_second = _sym("C.m", "method", 11, 12)
    elsewhere = _sym("C.m", "method", 11, 12, path="b.x")
    named = {"C.m": [in_first, in_second, elsewhere]}
    index = symbols_at([first, second, in_first, in_second])
    second_node = _Node("class_definition", (9, 0))
    call = _Node("call", (12, 4), _Node("block", (11, 2), _Node("body", (9, 8), second_node)))
    assert own_members(call, "m", index, {"class_definition"}, named) == [in_second]
    assert own_members(call, "gone", index, {"class_definition"}, named) == []


def test_no_declared_type_around_the_call_is_no_member() -> None:
    top = _Node("call", (3, 0), _Node("program", (0, 0)))
    undeclared = _Node("call", (3, 0), _Node("class_definition", (40, 0)))
    named = {"C.m": [_sym("C.m", "method", 2, 3)]}
    assert own_members(top, "m", {}, {"class_definition"}, named) == []
    assert own_members(undeclared, "m", {}, {"class_definition"}, named) == []
