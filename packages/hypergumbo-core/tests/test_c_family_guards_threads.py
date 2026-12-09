# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/c_family.py
"""``c_family_open_guards`` answers each thread from that thread's own file.

The C, C++, CUDA and Objective-C analyzers run at the same time, one per
thread of ``run_all_analyzers``' pool, and every one of them asks for the
branches open at its declarations. The cache of the last file's directive
events was ONE module-wide slot: a thread could fill it (or find it filled
for its file), lose the GIL, and read the slot after another thread had
refilled it for another file. The declaration was then labelled with the
other file's branches, and its stable id changed with the machine's load
(zstd ``lib/common/xxhash.h`` ``XXH64_update`` hashed no branch in one run
of eight).

The interleaving is forced here, not hoped for: the kept-work recorder's
``filling`` block (entered exactly when the cache is filled) is replaced by
one that, as it closes, runs a second thread to completion on another file.
"""
from __future__ import annotations

import contextlib
import threading
from typing import Any, Hashable, Iterator

import pytest
import tree_sitter_language_pack as tlp

from hypergumbo_core import kept_work
from hypergumbo_core.analyze import c_family
from hypergumbo_core.analyze.base import iter_tree
from hypergumbo_core.analyze.c_family import c_family_open_guards


def _parsed(code: str) -> tuple[bytes, Any]:
    source = code.encode()
    tree = tlp.get_parser("c").parse(source)
    node = next(n for n in iter_tree(tree.root_node) if n.type == "function_definition")
    return source, (tree, node)


_MINE = _parsed("#ifdef MINE\nint mine(void) { return 1; }\n#endif\n")
_OTHER = _parsed("int other(void) { return 2; }\n")


def _empty_this_threads_cache() -> None:
    with contextlib.suppress(AttributeError):
        del c_family._GUARD_CACHE.entry


@pytest.fixture(autouse=True)
def _each_test_starts_with_an_empty_cache() -> Iterator[None]:
    """The tests below count fills, so each must start with this thread's
    cache empty. The cache outlives a test: the entry the test before left in
    this thread can match the next test's file, because Python makes equal
    `bytes` literals of one module one object and a new parse may land at the
    address of the freed tree (the entry's two keys). Two tests run one after
    the other on one xdist worker then counted no fill where they expect one."""
    _empty_this_threads_cache()
    yield


def test_emptying_the_cache_makes_the_next_call_fill_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fixture's helper does empty it: a filled entry for this very source
    and tree is gone, and the next call fills."""
    fills: list[Hashable] = []

    class _Counting:
        def used(self, fn: Any, entry: Hashable) -> None:
            return None

        @contextlib.contextmanager
        def filling(self, fn: Any, entry: Hashable) -> Iterator[None]:
            fills.append(entry)
            yield

    source, (_tree, node) = _MINE
    monkeypatch.setattr(kept_work, "HOOK", _Counting())
    c_family_open_guards(node, source)
    c_family_open_guards(node, source)
    assert len(fills) == 1  # reach: the second call found the entry
    _empty_this_threads_cache()
    assert getattr(c_family._GUARD_CACHE, "entry", None) is None
    c_family_open_guards(node, source)
    assert len(fills) == 2


def _labels(parsed: tuple[bytes, Any]) -> list[str]:
    source, (_tree, node) = parsed
    return [label for _start, label in c_family_open_guards(node, source)]


class _OtherThreadFillsInBetween:
    """A recorder whose ``filling`` block, as it closes, lets another thread
    ask about another file (once), as the pool's scheduler may."""

    def __init__(self) -> None:
        self.other_labels: list[str] = []
        self.ran: list[bool] = []

    def used(self, fn: Any, entry: Hashable) -> None:
        return None

    @contextlib.contextmanager
    def filling(self, fn: Any, entry: Hashable) -> Iterator[None]:
        yield
        if not self.ran:
            self.ran.append(True)
            worker = threading.Thread(target=lambda: self.other_labels.extend(_labels(_OTHER)))
            worker.start()
            worker.join()


def test_another_threads_fill_does_not_change_this_threads_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _labels(_MINE) == ["#ifdef MINE"]  # reach: the declaration is guarded
    recorder = _OtherThreadFillsInBetween()
    monkeypatch.setattr(kept_work, "HOOK", recorder)
    # A fresh source object, so this call fills the cache (and the recorder
    # interleaves the other thread) rather than finding it filled.
    source, (tree, _node) = _MINE
    fresh = bytes(bytearray(source))
    tree = tlp.get_parser("c").parse(fresh)
    node = next(n for n in iter_tree(tree.root_node) if n.type == "function_definition")
    labels = [label for _start, label in c_family_open_guards(node, fresh)]
    assert recorder.ran == [True]  # the other thread ran, on its own file
    assert recorder.other_labels == []
    assert labels == ["#ifdef MINE"]


def test_one_thread_still_reuses_its_own_fill(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: within one thread the cache still serves a second declaration
    of the same file without a second fill."""
    fills: list[Hashable] = []

    class _Counting:
        def used(self, fn: Any, entry: Hashable) -> None:
            return None

        @contextlib.contextmanager
        def filling(self, fn: Any, entry: Hashable) -> Iterator[None]:
            fills.append(entry)
            yield

    source = b"#ifdef A\nint a(void) { return 1; }\nint b(void) { return 2; }\n#endif\n"
    tree = tlp.get_parser("c").parse(source)
    nodes = [n for n in iter_tree(tree.root_node) if n.type == "function_definition"]
    monkeypatch.setattr(kept_work, "HOOK", _Counting())
    assert [[lab for _s, lab in c_family_open_guards(n, source)] for n in nodes] == [
        ["#ifdef A"], ["#ifdef A"],
    ]
    assert len(fills) == 1


def test_another_threads_fill_leaves_this_threads_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each thread keeps its own last file: another thread's fill in between
    does not make this thread compute its file's events again."""
    fills: list[str] = []

    class _Counting:
        def used(self, fn: Any, entry: Hashable) -> None:
            return None

        @contextlib.contextmanager
        def filling(self, fn: Any, entry: Hashable) -> Iterator[None]:
            fills.append(threading.current_thread().name)
            yield

    source = b"#ifdef A\nint a(void) { return 1; }\nint b(void) { return 2; }\n#endif\n"
    tree = tlp.get_parser("c").parse(source)
    first, second = [n for n in iter_tree(tree.root_node) if n.type == "function_definition"]
    monkeypatch.setattr(kept_work, "HOOK", _Counting())
    assert [lab for _s, lab in c_family_open_guards(first, source)] == ["#ifdef A"]
    other = threading.Thread(target=lambda: _labels(_OTHER), name="other")
    other.start()
    other.join()
    assert [lab for _s, lab in c_family_open_guards(second, source)] == ["#ifdef A"]
    assert fills == [threading.current_thread().name, "other"]
