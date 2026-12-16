# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recorded reads (ADR-0068 steps 8 and 9): a facade that records what one
file's second pass reads from tables other files built, so a later run can
replay those reads against its own tables and tell whether the file's output
can be reused.

Pinned here: the facade answers exactly as the table does; every lookup,
hit or miss, is recorded with a fingerprint of its answer; replaying against
an equal table finds nothing changed and against a changed one names the
read; reading a table whole, or writing to it, is recorded as such; and the
location-free fingerprint ignores spans that the located one does not.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from hypergumbo_core import recorded_reads as rr


@dataclass
class _Sym:
    id: str
    name: str
    span: tuple[int, int]
    modifiers: list[str] = field(default_factory=list)
    origin_run_id: str = ""


def _table() -> dict[tuple[str, str], _Sym]:
    return {("m", "f"): _Sym("python:m.py:1-2:f:function", "f", (1, 2)),
            ("m", "g"): _Sym("python:m.py:4-5:g:function", "g", (4, 5))}


def test_the_facade_answers_as_the_table_and_records_hits_and_misses() -> None:
    rec = rr.Recorder()
    table = _table()
    view = rec.wrap("globals", table)
    assert view[("m", "f")] is table[("m", "f")]
    assert view.get(("m", "nope")) is None
    assert view.get(("m", "nope"), 7) == 7
    assert ("m", "g") in view and ("x", "y") not in view
    with pytest.raises(KeyError):
        view[("x", "y")]
    assert len(rec.reads) == 6
    assert rec.whole == set() and rec.writes == set()
    assert rec.replay({"globals": _table()}) == []


def test_a_changed_answer_or_a_new_key_is_named_on_replay() -> None:
    rec = rr.Recorder()
    view = rec.wrap("globals", _table())
    view.get(("m", "f"))
    view.get(("m", "h"))
    changed = _table()
    changed[("m", "f")].modifiers.append("re_exported")
    changed[("m", "h")] = _Sym("python:m.py:7-8:h:function", "h", (7, 8))
    differ = rec.replay({"globals": changed})
    assert [(d.table, d.op, d.args) for d in differ] == [
        ("globals", "get", (("m", "f"),)), ("globals", "get", (("m", "h"),))]


def test_the_run_id_is_not_part_of_an_answer() -> None:
    rec = rr.Recorder()
    rec.wrap("globals", _table()).get(("m", "f"))
    other = _table()
    other[("m", "f")].origin_run_id = "run-2"
    assert rec.replay({"globals": other}) == []


def test_reading_a_table_whole_or_writing_to_it_is_recorded() -> None:
    rec = rr.Recorder()
    view = rec.wrap("globals", _table())
    assert sorted(view) == sorted(_table())
    assert len(view) == 2 and dict(view.items()) == _table()
    view[("n", "k")] = _Sym("python:n.py:1-1:k:function", "k", (1, 1))
    assert rec.whole == {"globals"} and rec.writes == {"globals"}
    assert not rec.reusable


def test_an_object_facade_records_method_calls_with_their_arguments() -> None:
    class Resolver:
        language = "python"

        def lookup(self, module: str, name: str, *, hint: str = "") -> object:
            return _table().get((module, name))

    rec = rr.Recorder()
    view = rec.wrap("resolver", Resolver())
    assert view.lookup("m", "f", hint="x").name == "f"
    assert view.language == "python"  # a plain attribute reads through, recorded
    assert rec.replay({"resolver": Resolver()}) == []

    class Moved(Resolver):
        def lookup(self, module: str, name: str, *, hint: str = "") -> object:
            return _Sym("python:m.py:9-9:f:function", "f", (9, 9))

    assert len(rec.replay({"resolver": Moved()})) == 1


def test_the_location_free_fingerprint_ignores_spans() -> None:
    moved = _Sym("python:m.py:11-12:f:function", "f", (11, 12))
    original = _table()[("m", "f")]
    assert rr.fingerprint(moved) != rr.fingerprint(original)
    assert rr.fingerprint(moved, located=False) == rr.fingerprint(original, located=False)


def test_an_object_it_cannot_describe_never_compares_equal() -> None:
    class Opaque:
        pass

    thing = Opaque()
    assert rr.fingerprint(thing) != rr.fingerprint(Opaque())
    assert rr.fingerprint([1, {"a": (2, 3)}, {4}]) == rr.fingerprint([1, {"a": (2, 3)}, {4}])


def test_replay_covers_every_operation_and_a_missing_or_changed_table() -> None:
    import ast
    import enum

    class Kind(enum.Enum):
        A = "a"

    node = ast.parse("x = 1").body[0]
    table = {"k": [b"raw", Kind.A, node, frozenset({1})], "n": 1}
    rec = rr.Recorder()
    view = rec.wrap("t", table)
    assert view["k"][1] is Kind.A and "n" in view
    with pytest.raises(KeyError):
        view["zz"]
    assert sorted(view.keys()) == ["k", "n"] and len(list(view.values())) == 2
    assert bool(view) and view.copy() == table
    assert rec.writes == set() and rec.reusable
    assert rec.replay({"t": dict(table)}) == []
    assert {d.op for d in rec.replay({})} == {"whole", "[]", "in", "bool"}
    changed = dict(table, extra=2)
    assert [d.op for d in rec.replay({"t": changed})] == ["whole"]
    assert rec.wrap("none", None) is None


def test_a_value_too_deep_to_describe_never_compares_equal() -> None:
    def nest(levels: int) -> list[object]:
        out: list[object] = []
        for _ in range(levels):
            out = [out]
        return out

    assert rr.fingerprint(nest(60)) != rr.fingerprint(nest(60))
    assert rr.fingerprint(nest(5)) == rr.fingerprint(nest(5))


def test_any_other_mapping_method_is_a_write() -> None:
    rec = rr.Recorder()
    rec.wrap("t", {"a": 1}).setdefault("b", 2)
    assert rec.writes == {"t"} and rec.whole == {"t"}


def test_a_tuple_of_tables_is_wrapped_item_by_item_and_a_whole_read_can_be_declared() -> None:
    rec = rr.Recorder()
    first, second = rec.wrap("maps", ({"a": 1}, {"b": 2}))
    assert first.get("a") == 1 and second.get("b") == 2
    rec.read_whole("own", [1, 2])
    assert [r.table for r in rec.reads] == ["maps[0]", "maps[1]"]
    assert rec.replay({"maps": ({"a": 1}, {"b": 2}), "own": [1, 2]}) == []
    assert [d.table for d in rec.replay({"maps": ({"a": 1}, {"b": 3}), "own": [1]})] == [
        "own", "maps[1]"]


def test_asking_whether_a_table_is_empty_or_how_big_is_not_a_whole_read() -> None:
    """``x or {}`` and ``if x:`` on a table read only its emptiness, and
    ``len`` only its size; counting them as whole reads tied every file that
    guards a lookup that way to every change in the table."""
    rec = rr.Recorder()
    view = rec.wrap("t", {"a": 1})
    assert bool(view) and len(view) == 1
    assert rec.whole == set()
    assert [(r.op, r.args) for r in rec.reads] == [("bool", ()), ("len", ())]
    assert rec.replay({"t": {"b": 2}}) == []
    assert [d.op for d in rec.replay({"t": {}})] == ["bool", "len"]
    assert [d.op for d in rec.replay({"t": {"a": 1, "b": 2}})] == ["len"]


def test_a_location_free_replay_can_re_point_keys_that_name_a_moved_node() -> None:
    """A table keyed by node id misses after its node moves, though nothing
    else changed; ``translate`` maps a recorded key to the later run's id
    for the same location-free node, so the location-free replay matches."""
    old_id = "python:s.py:10-40:Store:class"
    new_id = "python:s.py:11-41:Store:class"
    rec = rr.Recorder()
    view = rec.wrap("fields", {old_id: {"_dir": "Path"}})
    assert view.get(old_id) == {"_dir": "Path"}
    later = {"fields": {new_id: {"_dir": "Path"}}}
    assert [d.op for d in rec.replay(later, located=False)] == ["get"]
    moved = {old_id: new_id}
    assert rec.replay(later, located=False, translate=lambda s: moved.get(s, s)) == []
    assert [d.op for d in rec.replay(later, translate=lambda s: moved.get(s, s))] == ["get"]


    class Index:
        def __init__(self, known: str) -> None:
            self.known = known

        def has(self, ids: list[str], limit: int = 0) -> bool:
            return self.known in ids

    rec = rr.Recorder()
    assert rec.wrap("index", Index(old_id)).has([old_id, "x"], limit=1)
    assert rec.replay({"index": Index(new_id)}, located=False,
                      translate=lambda s: moved.get(s, s)) == []


def test_a_symbols_line_span_is_a_location() -> None:
    """``line_span`` is the span's height, so a comment added inside a
    function changes it; the location-free fingerprint drops it with the
    span."""
    @dataclass
    class Measured:
        id: str
        span: tuple[int, int]
        line_span: int

    a = Measured("python:m.py:1-5:f:function", (1, 5), 5)
    b = Measured("python:m.py:1-6:f:function", (1, 6), 6)
    assert rr.fingerprint(a, located=False) == rr.fingerprint(b, located=False)
    assert rr.fingerprint(a) != rr.fingerprint(b)
