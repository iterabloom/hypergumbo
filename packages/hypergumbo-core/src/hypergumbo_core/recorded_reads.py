# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recorded reads: what one file's analysis read from tables other files built.

ADR-0068 steps 8 and 9. An analyzer's second pass reads, for each file, from
tables the whole repository built (a global symbol table, resolvers, indexes
of fields and relations). A file's second-pass output can be reused on a later
run when its own source is unchanged AND every such read answers the same.
This module is the facade that makes that checkable:

* :meth:`Recorder.wrap` puts a table (a mapping) or a service object (a
  resolver) behind a proxy that answers exactly as the original and records
  each read: the table's name, the operation (``get``, ``[]``, ``in``, a
  method name, an attribute), its arguments, and a fingerprint of the answer.
  A miss is recorded too: a key that later appears must invalidate.
* A tuple of tables is wrapped item by item, as ``name[0]``, ``name[1]``...
  (:meth:`Recorder.replay` takes the tuple under ``name`` and splits it the
  same way). :meth:`Recorder.read_whole` records a whole read the caller
  makes itself, such as a file's own symbols as the pass found them.
* Asking whether a table is empty (``if table:``, ``table or {}``) or how
  big it is (``len``) records that one answer. Reading it whole (iterating
  it, ``keys``, ``items``) adds its name to ``whole``; writing to it adds it to ``writes``. A recorder with writes is not
  ``reusable``: the file changed shared state another file may read. A whole
  read is replayable only by comparing the whole table, which
  :meth:`Recorder.replay` does.
* :meth:`Recorder.replay` re-runs every recorded read against a later run's
  tables of the same names and returns the reads whose answers differ.

FINGERPRINTS. :func:`fingerprint` hashes a canonical form of a value: plain
data by content, containers by their canonical items (mappings and sets
sorted), dataclasses by their fields less ``origin_run_id`` (it names the run,
not the analysis). An AST node is described by its type and position. Any
other object is described by its identity, so it never compares equal across
runs: an unknown is a change, never a silent stale hit. ``located=False``
also drops spans, line numbers and ``line_span`` (a span's height) and the
span part of a node id
(``lang:path:start-end:name:kind``), which is the location-free comparison the
plan's dirty-set measurement asks for: a line shift above a definition then
changes nothing a caller read.

Answers are fingerprinted when read, because the second pass and the steps
after it mutate symbols; a fingerprint of the answer later would see those
mutations instead.
"""
from __future__ import annotations

import ast
import dataclasses
import enum
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

_SPAN_ID = re.compile(r"^([^:]+:.*):\d+-\d+:([^:]*:[^:]*)$")
_LOCATION_FIELDS = frozenset({"span", "line", "lineno", "start_line", "end_line",
                              "col_offset", "end_lineno", "end_col_offset",
                              "line_span"})
_RUN_FIELDS = frozenset({"origin_run_id"})
_MISSING: Any = object()
_MAX_DEPTH = 40


def _canon(value: Any, located: bool, depth: int = 0) -> Any:
    if depth > _MAX_DEPTH:
        return ("deep", id(value))
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if located else location_free_id(value)
    if isinstance(value, bytes):
        return ("bytes", value)
    if isinstance(value, enum.Enum):
        return ("enum", type(value).__name__, _canon(value.value, located, depth + 1))
    if isinstance(value, (list, tuple)):
        return ("seq", tuple(_canon(v, located, depth + 1) for v in value))
    if isinstance(value, (set, frozenset)):
        return ("set", tuple(sorted((_canon(v, located, depth + 1) for v in value), key=repr)))
    if isinstance(value, Mapping):
        return ("map", tuple(sorted(((_canon(k, located, depth + 1),
                                      _canon(v, located, depth + 1))
                                     for k, v in value.items()), key=repr)))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        skip = _RUN_FIELDS if located else _RUN_FIELDS | _LOCATION_FIELDS
        return ("dc", type(value).__qualname__,
                tuple((f.name, _canon(getattr(value, f.name), located, depth + 1))
                      for f in dataclasses.fields(value) if f.name not in skip))
    if isinstance(value, ast.AST):
        where = (getattr(value, "lineno", None), getattr(value, "col_offset", None),
                 getattr(value, "end_lineno", None), getattr(value, "end_col_offset", None))
        return ("ast", type(value).__name__, where if located else None)
    return ("opaque", type(value).__qualname__, id(value))


def fingerprint(value: Any, *, located: bool = True) -> str:
    """A hash of ``value``'s canonical form (module docstring)."""
    return hashlib.sha256(repr(_canon(value, located)).encode()).hexdigest()[:24]


@dataclass(frozen=True)
class Read:
    """One recorded read: ``table.op(*args, **kwargs)`` answered ``answer``."""

    table: str
    op: str
    args: tuple[Any, ...]
    kwargs: tuple[tuple[str, Any], ...]
    answer: str
    answer_free: str


class Recorder:
    """The reads of one file's pass (module docstring)."""

    def __init__(self) -> None:
        self.reads: list[Read] = []
        self.whole: set[str] = set()
        self.writes: set[str] = set()
        self._whole_answers: dict[str, tuple[str, str]] = {}

    @property
    def reusable(self) -> bool:
        return not self.writes

    def wrap(self, name: str, target: Any) -> Any:
        """``target`` behind a recording proxy named ``name``; None stays None."""
        if target is None:
            return None
        if isinstance(target, tuple):
            return tuple(self.wrap(f"{name}[{i}]", item) for i, item in enumerate(target))
        if isinstance(target, Mapping) or (hasattr(target, "items") and hasattr(target, "get")):
            return _RecordingMapping(target, name, self)
        return _RecordingObject(target, name, self)

    def _record(self, table: str, op: str, args: tuple[Any, ...],
                kwargs: Mapping[str, Any], answer: Any) -> None:
        self.reads.append(Read(table, op, args, tuple(sorted(kwargs.items())),
                               fingerprint(answer), fingerprint(answer, located=False)))

    def read_whole(self, table: str, target: Any) -> None:
        """Record that the pass read ``target`` whole, under ``table``."""
        self._read_whole(table, target)

    def _read_whole(self, table: str, target: Any) -> None:
        if table not in self.whole:
            self.whole.add(table)
            self._whole_answers[table] = (fingerprint(target),
                                          fingerprint(target, located=False))

    def replay(self, tables: Mapping[str, Any], *, located: bool = True,
               translate: Callable[[str], str] | None = None) -> list[Read]:
        """The reads whose answers differ when re-run against ``tables``
        (a table missing from ``tables`` makes every read of it differ).

        ``translate``, used only when ``located`` is False, maps each string
        in a read's arguments before the read is re-run: a key that named a
        node by its located id is re-pointed at the later run's id for the
        same location-free node."""
        differ: list[Read] = []
        tables = _flatten(tables)
        for name in sorted(self.whole):
            target = tables.get(name, _MISSING)
            then = self._whole_answers[name][0 if located else 1]
            if target is _MISSING or fingerprint(target, located=located) != then:
                differ.append(Read(name, "whole", (), (), then, then))
        for read in self.reads:
            target = tables.get(read.table, _MISSING)
            if target is _MISSING:
                differ.append(read)
                continue
            args, kwargs = read.args, dict(read.kwargs)
            if translate is not None and not located:
                args = translated(args, translate)
                kwargs = {k: translated(v, translate) for k, v in kwargs.items()}
            now = _perform(target, read.op, args, kwargs)
            then = read.answer if located else read.answer_free
            if fingerprint(now, located=located) != then:
                differ.append(read)
        return differ

    def matches(self, tables: Mapping[str, Any]) -> bool:
        """Whether :meth:`replay` against ``tables`` would find nothing,
        stopping at the first read that differs."""
        tables = _flatten(tables)
        for name in sorted(self.whole):
            target = tables.get(name, _MISSING)
            if target is _MISSING or fingerprint(target) != self._whole_answers[name][0]:
                return False
        for read in self.reads:
            target = tables.get(read.table, _MISSING)
            if target is _MISSING:
                return False
            now = _perform(target, read.op, read.args, dict(read.kwargs))
            if fingerprint(now) != read.answer:
                return False
        return True

    def repointed(self, tables: Mapping[str, Any],
                  translate: Callable[[str], str]) -> "Recorder | None":
        """The location-free replay (``translate`` re-pointing keys) and the
        refresh in one pass: None when a read differs once locations are
        dropped, else a recorder of the same reads with their arguments
        re-pointed and their answers as ``tables`` gives them, which is what
        recording them against ``tables`` would hold. An entry reused after
        a location-free match is stored again with it, so the next unchanged
        run matches it exactly."""
        fresh = Recorder()
        fresh.writes = set(self.writes)
        tables = _flatten(tables)
        for name in sorted(self.whole):
            target = tables.get(name, _MISSING)
            if target is _MISSING or fingerprint(target, located=False) != self._whole_answers[name][1]:
                return None
            fresh._read_whole(name, target)
        for read in self.reads:
            target = tables.get(read.table, _MISSING)
            if target is _MISSING:
                return None
            args = translated(read.args, translate)
            kwargs = {k: translated(v, translate) for k, v in read.kwargs}
            now = _perform(target, read.op, args, kwargs)
            fresh._record(read.table, read.op, args, kwargs, now)
            if fresh.reads[-1].answer_free != read.answer_free:
                return None
        return fresh


def location_free_id(value: str) -> str:
    """A node id (``lang:path:start-end:name:kind``) with its span dropped,
    or ``value`` itself when it is not one."""
    match = _SPAN_ID.match(value)
    return f"{match[1]}:*:{match[2]}" if match else value


class Repointer:
    """Maps an earlier run's node id to the later run's id for the same
    location-free node (path, name and kind), given the later run's ids.

    A string that is not a node id, or whose location-free key no later id
    has, passes through unchanged. A key that two later ids share is
    :meth:`ambiguous`: it passes through unchanged too, and a caller that
    must re-point it refuses instead."""

    def __init__(self, later_ids: Iterable[str]) -> None:
        by_key: dict[str, set[str]] = {}
        for node_id in later_ids:
            by_key.setdefault(location_free_id(node_id), set()).add(node_id)
        self._unique = {key: next(iter(ids)) for key, ids in by_key.items() if len(ids) == 1}
        self._shared = frozenset(key for key, ids in by_key.items() if len(ids) > 1)

    def __call__(self, value: str) -> str:
        return self._unique.get(location_free_id(value), value)

    def ambiguous(self, value: str) -> bool:
        return location_free_id(value) in self._shared


def translated(value: Any, translate: Callable[[str], str]) -> Any:
    """``value`` with every string in it, inside tuples, lists and dicts
    (keys too), passed through ``translate``."""
    if isinstance(value, str):
        return translate(value)
    if isinstance(value, tuple):
        return tuple(translated(v, translate) for v in value)
    if isinstance(value, list):
        return [translated(v, translate) for v in value]
    if isinstance(value, dict):
        return {translated(k, translate): translated(v, translate) for k, v in value.items()}
    return value


def _flatten(tables: Mapping[str, Any]) -> dict[str, Any]:
    """Tables as :meth:`Recorder.wrap` names them: a tuple's items as
    ``name[i]``."""
    out: dict[str, Any] = {}
    for name, target in tables.items():
        if isinstance(target, tuple):
            out.update(_flatten({f"{name}[{i}]": item for i, item in enumerate(target)}))
        else:
            out[name] = target
    return out


def _perform(target: Any, op: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    try:
        if op == "[]":
            return target[args[0]]
        if op == "in":
            return args[0] in target
        if op == "bool":
            return bool(target)
        if op == "len":
            return len(target)
        if op == "get":
            answer = target.get(args[0], _MISSING)
            return ("missing",) if answer is _MISSING else answer
        if op.startswith("."):
            return getattr(target, op[1:])
        return getattr(target, op)(*args, **kwargs)
    except Exception as exc:  # the same exception is the same answer
        return ("raised", type(exc).__name__)


class _RecordingMapping:
    """A mapping's proxy: lookups recorded, whole reads and writes flagged."""

    __slots__ = ("_name", "_rec", "_target")

    def __init__(self, target: Any, name: str, rec: Recorder) -> None:
        self._target, self._name, self._rec = target, name, rec

    def __getitem__(self, key: Any) -> Any:
        answer = _perform(self._target, "[]", (key,), {})
        self._rec._record(self._name, "[]", (key,), {}, answer)
        return self._target[key]

    def get(self, key: Any, default: Any = None) -> Any:
        answer = _perform(self._target, "get", (key,), {})
        self._rec._record(self._name, "get", (key,), {}, answer)
        return default if answer == ("missing",) else answer

    def __contains__(self, key: Any) -> bool:
        answer = key in self._target
        self._rec._record(self._name, "in", (key,), {}, answer)
        return answer

    def _whole(self) -> Any:
        self._rec._read_whole(self._name, self._target)
        return self._target

    def __iter__(self) -> Any:
        return iter(self._whole())

    def __len__(self) -> int:
        answer = len(self._target)
        self._rec._record(self._name, "len", (), {}, answer)
        return answer

    def __bool__(self) -> bool:
        answer = bool(self._target)
        self._rec._record(self._name, "bool", (), {}, answer)
        return answer

    def keys(self) -> Iterable[Any]:
        keys: Iterable[Any] = self._whole().keys()
        return keys

    def values(self) -> Iterable[Any]:
        values: Iterable[Any] = self._whole().values()
        return values

    def items(self) -> Iterable[tuple[Any, Any]]:
        items: Iterable[tuple[Any, Any]] = self._whole().items()
        return items

    def __setitem__(self, key: Any, value: Any) -> None:
        self._rec.writes.add(self._name)
        self._target[key] = value

    def __getattr__(self, attr: str) -> Any:
        # Any other method (setdefault, update, pop, copy...): a whole read,
        # and a write unless it is one of the read-only ones.
        if attr not in ("copy", "__reversed__"):
            self._rec.writes.add(self._name)
        return getattr(self._whole(), attr)


class _RecordingObject:
    """A service object's proxy: method calls and attribute reads recorded."""

    __slots__ = ("_name", "_rec", "_target")

    def __init__(self, target: Any, name: str, rec: Recorder) -> None:
        self._target, self._name, self._rec = target, name, rec

    def __getattr__(self, attr: str) -> Any:
        value = getattr(self._target, attr)
        if not callable(value):
            self._rec._record(self._name, "." + attr, (), {}, value)
            return value
        method: Callable[..., Any] = value

        def call(*args: Any, **kwargs: Any) -> Any:
            answer = method(*args, **kwargs)
            self._rec._record(self._name, attr, args, kwargs, answer)
            return answer

        return call

