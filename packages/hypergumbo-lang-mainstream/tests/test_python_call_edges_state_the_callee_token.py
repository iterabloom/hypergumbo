# SPDX-License-Identifier: AGPL-3.0-or-later
"""``meta["callee_token"]``: where a Python call's callee NAME is written.

``Edge.line`` is where the call EXPRESSION starts, so in a chain written over
several lines every call has the chain's first line. The name's own position,
``[line, column]`` (line 1-indexed, column in UTF-8 bytes), is what a semantic
backend's index records for the same call, so the analyzer states it beside
the line on each ``calls`` edge whose callee that name spells.

``_calls`` checks the two halves on every edge it returns: a stated token must
spell the callee's name in the source text, and the edge's line must be a line
a call expression of the file starts on. Each test then says which calls state
a token and where, one test per way ``_process_call`` answers or gives up on a
call site, and which edges state none.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
from __future__ import annotations

import ast
import textwrap
from pathlib import Path
from typing import Optional

from hypergumbo_core.ir import Edge, callee_name_of, deduplicate_edges
from hypergumbo_lang_mainstream.py import analyze_python

#: (callee name, ``Edge.line``, the token's line or ``None`` when none is stated)
Site = tuple[str, int, Optional[int]]


def _name(edge: Edge) -> str:
    ref = edge.dst_ref
    name = callee_name_of(
        edge.dst, meta=edge.meta, dst_ref_name=ref.name if ref is not None else None
    )
    return name.rsplit(".", 1)[-1]


def _edges(root: Path, edge_type: str = "calls", **files: str) -> list[Edge]:
    """The edges of one type leaving ``app.py`` of a repository of ``files``."""
    for name, text in files.items():
        (root / f"{name}.py").write_text(
            textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return [
        e for e in analyze_python(root).edges
        if e.edge_type == edge_type and "app.py" in e.src
    ]


def _calls(root: Path, **files: str) -> set[Site]:
    """Every ``calls`` edge of ``app.py``, its token checked against the text."""
    edges = _edges(root, **files)
    text = (root / "app.py").read_text(encoding="utf-8")
    lines = text.splitlines()
    starts = {n.lineno for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call)}
    sites: set[Site] = set()
    for edge in edges:
        name, token = _name(edge), (edge.meta or {}).get("callee_token")
        assert edge.line in starts
        if token is not None:
            line, col = token
            spelled = lines[line - 1].encode()[col:col + len(name.encode())]
            assert spelled == name.encode()
        sites.add((name, edge.line, token[0] if token is not None else None))
    return sites


def test_a_chain_keeps_its_line_and_each_call_states_its_own_name(tmp_path: Path) -> None:
    assert _calls(tmp_path, app="""
        def run(t):
            x = (
                t.views()
                .commits()
                .press(1)
            )
            return x
    """) == {("views", 3, 3), ("commits", 3, 4), ("press", 3, 5)}


def test_the_token_is_the_name_and_not_the_dot(tmp_path: Path) -> None:
    """The dot may end the line before the name, with spaces around it."""
    (edge,) = _edges(tmp_path, app="""
        def run(t):
            return (t .
                      press (1))
    """)
    assert edge.line == 2
    assert edge.meta is not None and edge.meta["callee_token"] == [3, 14]


def test_the_column_counts_bytes(tmp_path: Path) -> None:
    """``"é😀"`` before the name is 2 characters and 6 bytes; the name itself
    may be written outside ASCII too."""
    edges = _edges(tmp_path, app="""
        def run(d):
            a = "é😀" + d.save(1)
            b = "é😀" + helper(d)
            c = "é😀" + d.größe(2)
            return a, b, c

        def helper(d):
            return d
    """)
    tokens = {_name(e): (e.meta or {})["callee_token"] for e in edges}
    assert tokens == {
        "save": [2, 4 + 4 + 8 + 3 + 2],
        "helper": [3, 4 + 4 + 8 + 3],
        "größe": [4, 4 + 4 + 8 + 3 + 2],
    }


def test_a_call_on_one_line_has_its_token_on_that_line(tmp_path: Path) -> None:
    """Arguments over several lines move neither."""
    assert _calls(tmp_path, app="""
        def run(t):
            t.press(
                1,
                t.other(),
            )
            return t.build(
                2,
            ).done()
    """) == {("press", 2, 2), ("other", 4, 4), ("build", 6, 6), ("done", 6, 8)}


def test_a_bare_call_states_its_identifier(tmp_path: Path) -> None:
    """Bound in the file, imported, builtin and unknown; parentheses around
    the name start the expression and are not the name."""
    assert _calls(tmp_path, app="""
        from shutil import copyfile

        def helper():
            return 1

        def run():
            helper()
            copyfile("a", "b")
            print(1)
            unknown(2)
            (
                helper
            )()
    """) == {
        ("helper", 7, 7), ("copyfile", 8, 8), ("print", 9, 9), ("unknown", 10, 10),
        ("helper", 11, 12),
    }


def test_a_method_bound_in_the_repository(tmp_path: Path) -> None:
    """``self.m()``, a field, a typed receiver, and a constructed receiver."""
    assert _calls(tmp_path, app="""
        class Store:
            def load(self):
                return 1

            def again(self):
                return (self
                        .load())

        class Service:
            def __init__(self, store: Store):
                self.store = store

            def go(self):
                return (self
                        .store
                        .load())

        def typed(store: Store):
            return (store
                    .load())

        def constructed():
            return (Store()
                    .load())
    """) == {("load", 6, 7), ("load", 14, 16), ("load", 19, 20), ("load", 23, 24)}


def test_a_function_reached_through_a_module(tmp_path: Path) -> None:
    """In the repository, outside it, by a dotted path, and by an imported owner."""
    assert _calls(tmp_path, lib="""
        def make():
            return 1
    """, app="""
        import os
        import urllib.request
        from pathlib import Path

        import lib

        def run(u):
            a = (lib
                 .make())
            b = (os
                 .getcwd())
            c = (urllib
                 .request
                 .urlopen(u))
            d = (Path
                 .cwd())
            return a, b, c, d
    """) == {
        ("make", 8, 9), ("getcwd", 10, 11), ("urlopen", 12, 14), ("cwd", 15, 16),
    }


def test_a_receiver_of_a_library_type(tmp_path: Path) -> None:
    """A name bound to an opened file, and the opened file written inline."""
    assert _calls(tmp_path, app="""
        def run(p):
            f = open(p)
            f \\
                .read()
            open(p, "w") \\
                .write("x")
    """) == {("open", 2, 2), ("read", 3, 4), ("open", 5, 5), ("write", 5, 6)}


def test_a_receiver_of_no_known_type(tmp_path: Path) -> None:
    """An untyped field, a chain from a parameter, a subscript, ``super()``."""
    sites = _calls(tmp_path, app="""
        class Base:
            def close(self):
                return 1

        class Holder(Base):
            def __init__(self, conn):
                self.conn = conn

            def close(self, event, items):
                (self
                 .conn
                 .send())
                (event
                 .organizer
                 .notify())
                (items[0]
                 .strip())
                (super()
                 .close())
    """)
    assert sites >= {
        ("send", 10, 12), ("notify", 13, 15), ("strip", 16, 17), ("close", 18, 19),
    }


def test_a_django_orm_call(tmp_path: Path) -> None:
    """The manager, ``super().save()``, a relation field and a typed chain."""
    assert _calls(tmp_path, app="""
        from django.db import models

        class Payment(models.Model):
            pass

        class Order(models.Model):
            payment = models.ForeignKey(Payment, on_delete=models.CASCADE)

            def save(self):
                (super()
                 .save())

            def drop(self):
                (self
                 .payment
                 .delete())

        def find():
            return (Order
                    .objects
                    .filter(a=1))

        def remove(order: Order):
            (order
             .payment
             .delete())
    """) >= {("save", 10, 11), ("delete", 14, 16), ("filter", 19, 21), ("delete", 24, 26)}


def test_an_edge_that_reaches_its_callee_by_another_name_states_none(tmp_path: Path) -> None:
    """``from lib import make as mk; mk()`` calls ``make`` through the token
    ``mk``, and ``h = local; h()`` calls ``local`` through ``h``: those
    positions name neither. The control beside them is the callee's own name."""
    assert _calls(tmp_path, lib="""
        def make():
            return 1
    """, app="""
        from lib import make as mk

        def local():
            return 1

        def run():
            h = local
            mk()
            h()
            local()
    """) == {("make", 8, None), ("local", 9, None), ("local", 10, 10)}


def test_a_callee_that_is_not_a_name_states_none(tmp_path: Path) -> None:
    """``t.pick()()`` and ``t["m"]()`` write no name for the call they make;
    the call of ``pick`` inside keeps its own token."""
    assert _calls(tmp_path, app="""
        def run(t):
            t.pick()()
            t["m"]()
    """) == {("pick", 2, 2)}


def test_the_evaluation_of_a_queryset_states_none(tmp_path: Path) -> None:
    """``for x in <queryset>`` calls ``__iter__``, which no token spells."""
    edges = _edges(tmp_path, app="""
        from django.db import models

        class Order(models.Model):
            pass

        def run():
            for order in Order.objects.filter(a=1):
                print(order)
    """)
    tokens = {_name(e): (e.meta or {}).get("callee_token") for e in edges}
    assert tokens["__iter__"] is None
    assert tokens["filter"] == [7, 31]


def test_a_construction_states_none(tmp_path: Path) -> None:
    """``instantiates`` edges, bound and external, carry no token."""
    edges = _edges(tmp_path, "instantiates", app="""
        import argparse

        class Widget:
            pass

        def run():
            Widget()
            argparse.ArgumentParser()
    """)
    assert {_name(e) for e in edges} == {"Widget", "ArgumentParser"}
    assert all("callee_token" not in (e.meta or {}) for e in edges)


def test_two_calls_of_one_function_keep_both_tokens(tmp_path: Path) -> None:
    """One dict per edge: two sites that share a meta literal state their own
    token, and the collapse into one edge lists both."""
    edges = _edges(tmp_path, app="""
        class Store:
            def load(self):
                return 1

        def run(store: Store):
            store.load()
            return (store
                    .load())
    """)
    assert [(e.meta or {})["callee_token"] for e in edges] == [[6, 10], [8, 13]]
    (edge,) = deduplicate_edges(edges)
    assert edge.meta is not None
    assert edge.meta["callee_token_values"] == [[6, 10], [8, 13]]
    assert edge.meta["call_lines"] == [6, 7]
