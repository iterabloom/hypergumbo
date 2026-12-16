# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every linker of one priority group reads the graph as it stood before the
group started, whatever the threads' timing (WI-zukib).

The registry runs the linkers of one priority in a thread pool. It used to
fold each sibling's result into the shared edge and symbol lists as soon as
that sibling finished, while slower siblings were still reading them, so
what a slow sibling saw depended on scheduling. Two full runs of one tree
can then differ, and no cache can be proved equal to a full run that does
not agree with itself.

The test makes the race certain instead of likely: the first linker returns
at once, the second waits until the first has returned and only then counts
the edges and symbols it is given.
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.registry import (
    LinkerContext,
    LinkerResult,
    clear_registry,
    register_linker,
    run_all_linkers,
)


@pytest.fixture(autouse=True)
def clean_registry():
    from hypergumbo_core.linkers.registry import _LINKER_REGISTRY

    saved = dict(_LINKER_REGISTRY)
    clear_registry()
    yield
    clear_registry()
    _LINKER_REGISTRY.update(saved)


def _symbol(name: str) -> Symbol:
    return Symbol(id=f"python:a.py:1-2:{name}:function", name=name, kind="function",
                  language="python", path="a.py", span=Span(1, 2, 0, 0))


def _edge(src: str, dst: str) -> Edge:
    return Edge.create(src=src, dst=dst, edge_type="calls", line=1, origin="snapshot-test",
                       origin_run_id="uuid:snapshot-test")


def test_a_slow_sibling_does_not_see_a_fast_siblings_output() -> None:
    first_returned = threading.Event()
    seen: dict[str, int] = {}

    @register_linker("snapshot-fast", priority=40)
    def fast(ctx: LinkerContext) -> LinkerResult:
        try:
            return LinkerResult(symbols=[_symbol("made")],
                                edges=[_edge("python:a.py:1-2:made:function",
                                             "python:a.py:1-2:base:function")])
        finally:
            first_returned.set()

    @register_linker("snapshot-slow", priority=40)
    def slow(ctx: LinkerContext) -> LinkerResult:
        assert first_returned.wait(5)
        # Give the collecting thread every chance to fold the fast result in.
        threading.Event().wait(0.2)
        seen["edges"] = len(ctx.edges)
        seen["symbols"] = len(ctx.symbols)
        return LinkerResult()

    ctx = LinkerContext(repo_root=Path("/test"), symbols=[_symbol("base")], edges=[])
    results = run_all_linkers(ctx)

    assert seen == {"edges": 0, "symbols": 1}
    # The fast sibling's output still lands, in registry order.
    assert [name for name, _ in results][:2] == ["snapshot-fast", "snapshot-slow"]


def test_a_later_group_sees_every_earlier_groups_output() -> None:
    seen: dict[str, int] = {}

    @register_linker("snapshot-a", priority=40)
    def a(ctx: LinkerContext) -> LinkerResult:
        return LinkerResult(edges=[_edge("x", "y")])

    @register_linker("snapshot-b", priority=40)
    def b(ctx: LinkerContext) -> LinkerResult:
        return LinkerResult(edges=[_edge("y", "z")])

    @register_linker("snapshot-late", priority=50)
    def late(ctx: LinkerContext) -> LinkerResult:
        seen["edges"] = len(ctx.edges)
        return LinkerResult()

    run_all_linkers(LinkerContext(repo_root=Path("/test")))
    assert seen == {"edges": 2}


def test_a_crashing_sibling_is_contained_and_the_rest_land() -> None:
    @register_linker("snapshot-crash", priority=40)
    def crash(ctx: LinkerContext) -> LinkerResult:
        raise RuntimeError("boom")

    @register_linker("snapshot-ok", priority=40)
    def ok(ctx: LinkerContext) -> LinkerResult:
        return LinkerResult(edges=[_edge("p", "q")])

    results = run_all_linkers(LinkerContext(repo_root=Path("/test")))
    assert next(name for name, _ in results) == "snapshot-ok"
