# SPDX-License-Identifier: AGPL-3.0-or-later
"""The class hint's line-proximity choice, end to end on Python source (WI-fihun).

With no receiver type on a stub, the method-call-recovery linker chooses among
the classes the caller constructs by line: ``min(|hint.line - call.line|)``.
On this repository that bound a dict literal's ``.get`` to ``TrackerSet.get``
and a ``set()`` local's ``.add`` to ``TrackerSet.add``: the nearest class with
a method of that name won, though the code says the receiver is builtin.

The python analyzer now states such a receiver (``receiver_builtin_value``,
``receiver_produced_by``; WI-sisam) and the linker refuses the guess, whichever
hint is nearest. These tests run the analyzer, the containment linker and the
recovery linker over real source and read the binds, each beside a control the
linker must still bind.

NOT COVERED HERE, and still bound by proximity: a loop or comprehension target
(``for sym in symbols: sym.to_dict()``). Its values come from the iterable's
elements, and the analyzer types no element.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_lang_mainstream.py import analyze_python

_CLASSES = (
    "class Store:\n"
    "    def get(self, k):\n        return k\n\n"
    "    def add(self, x):\n        return x\n\n"
    "    def to_dict(self):\n        return {}\n\n\n"
    "class Batch:\n"
    "    def get(self, k):\n        return k\n\n"
    "    def add(self, x):\n        return x\n\n"
    "    def to_dict(self):\n        return {}\n\n\n"
)


def _binds(tmp_path: Path, body: str) -> dict[int, str]:
    """``{call line: bound method name}`` for the recovery linker's binds."""
    source = _CLASSES + body
    (tmp_path / "app.py").write_text(source)
    result = analyze_python(tmp_path)
    symbols, edges = list(result.symbols), list(result.edges)
    edges += link_containment(LinkerContext(tmp_path, symbols, edges)).edges
    recovered = link_method_call_recovery(LinkerContext(tmp_path, symbols, edges))
    by_id = {s.id: s for s in symbols}
    return {e.line: by_id[e.dst].name for e in recovered.edges}


def _line(body: str, needle: str) -> int:
    lines = (_CLASSES + body).splitlines()
    return next(i for i, text in enumerate(lines, 1) if needle in text)


def test_a_dict_literals_get_is_not_bound_to_the_nearest_class(tmp_path: Path) -> None:
    body = (
        "def dispatch(name, other):\n"
        "    batch = Batch()\n"
        "    handlers = {'a': 1}\n"
        "    store = Store()\n"
        "    found = handlers.get(name)\n"
        "    other.get(name)\n"
        "    return batch, store, found\n"
    )
    binds = _binds(tmp_path, body)
    # Control (reach): an undescribed receiver is still bound, so the linker ran.
    assert _line(body, "other.get(name)") in binds
    assert _line(body, "handlers.get(name)") not in binds


def test_a_set_locals_add_is_not_bound_to_the_nearest_class(tmp_path: Path) -> None:
    body = (
        "def collect(items, sink):\n"
        "    seen = set()\n"
        "    store = Store()\n"
        "    for item in items:\n"
        "        seen.add(item)\n"
        "    sink.add(1)\n"
        "    return store, seen\n"
    )
    binds = _binds(tmp_path, body)
    assert _line(body, "sink.add(1)") in binds  # control: the linker ran
    assert _line(body, "seen.add(item)") not in binds


def test_a_loop_target_is_still_bound_by_proximity(tmp_path: Path) -> None:
    """The shape this change leaves: pinned so a fix shows up as a change here."""
    body = (
        "def dump(symbols):\n"
        "    store = Store()\n"
        "    batch = Batch()\n"
        "    return [s.to_dict() for s in symbols], store, batch\n"
    )
    binds = _binds(tmp_path, body)
    assert binds[_line(body, "s.to_dict()")] == "Batch.to_dict"
