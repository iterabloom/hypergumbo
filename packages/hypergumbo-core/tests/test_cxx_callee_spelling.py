# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/taint.py
"""A qualified C++ callee matches the row that spells it with ``::`` and no
template arguments.

A cpp symbol id escapes ``::`` as ``..`` and keeps template arguments, so
``IPC::ReadParam`` arrives as ``IPC..ReadParam`` and a direct call to a
specialisation as ``ParamTraits<nsresult>..Read`` -- or, before an analyzer
spells specialisations, ``ParamTraits..Read``. A row is written once,
``ParamTraits::Read``, for every ``T``. The retry runs only on a miss and only
yields a qualified name, so no edge that matches today is re-pointed and no bare
row (``memcpy``) is reached by a template it was not written for.
"""
from __future__ import annotations

import pytest

from hypergumbo_core.taint import (
    TaintSource,
    _cxx_callee_spelling,
    find_source_callers,
)


@pytest.mark.parametrize(("callee", "spelled"), [
    ("IPC..ReadParam", "IPC::ReadParam"),
    ("ParamTraits<nsresult>..Read", "ParamTraits::Read"),
    ("IPC..ParamTraits<mozilla..EnumSet<T, U>>..Read", "IPC::ParamTraits::Read"),
    ("ParamTraits..Read", "ParamTraits::Read"),
    # A bare name is every other row's key: never re-spelled.
    ("memcpy", None),
    ("PodCopy<char>", None),
    # Already a row's spelling: nothing to retry.
    ("IPC::ReadParam", None),
    # Unbalanced: an operator, not a template.
    ("Foo..operator<", None),
])
def test_cxx_callee_spelling(callee: str, spelled: str | None) -> None:
    assert _cxx_callee_spelling(callee) == spelled


_ROW = TaintSource(taint_label="ipc_message", module="", name="ParamTraits::Read",
                   kind="function")
_QUALIFIED = TaintSource(taint_label="ipc_message", module="ipc_message_utils",
                         name="IPC::ReadParam", kind="function")


def _call(caller: str, dst: str, resolved: bool, headers: str = "") -> dict:
    edge = {"src": caller, "dst": dst, "type": "calls", "line": 3,
            "is_resolved": resolved, "meta": {}}
    if headers:
        edge["dst_ref"] = {"lang": "cpp", "module_path": headers,
                           "name": dst.split(":")[3].replace("..", "::")}
    return edge


@pytest.mark.parametrize("callee", [
    "cpp:x/Traits.h:20-30:ParamTraits<nsresult>..Read:method",
    "cpp:x/Node.cpp:40-48:ParamTraits..Read:method",
])
def test_both_spellings_of_a_specialisation_mint(callee: str) -> None:
    caller = "cpp:x/A.cpp:1-9:ReadResult:function"
    minted = find_source_callers(
        [_call(caller, callee, True)], [_ROW], frozenset(), "cpp")
    assert [(c, row.name) for c, _, row in minted] == [(caller, "ParamTraits::Read")]


def test_qualified_external_call_mints_through_its_include() -> None:
    caller = "cpp:x/B.cpp:1-9:ReadIt:function"
    dst = "cpp:external:0-0:IPC..ReadParam:external_symbol"
    assert find_source_callers(
        [_call(caller, dst, False, "ipc_message_utils.h,string.h")],
        [_QUALIFIED], frozenset(), "cpp")
    # Control: the same call where no included header declares it.
    assert not find_source_callers(
        [_call(caller, dst, False, "foo.h,string.h")],
        [_QUALIFIED], frozenset(), "cpp")


def test_other_languages_are_not_respelled() -> None:
    """The retry is C++'s: a python callee spelled like a cpp id stays a miss."""
    row = TaintSource(taint_label="x", module="", name="A::b", kind="function")
    edge = _call("python:a.py:1-2:f:function", "python:a.py:5-6:A..b:function", True)
    assert not find_source_callers([edge], [row], frozenset(), "python")


def test_a_catalogue_with_no_qualified_row_is_never_respelled(monkeypatch) -> None:
    """Re-spelling can only hit a row whose key holds ``::``: with none, it is
    not paid for on each missed edge."""
    from hypergumbo_core import taint

    spelled = []
    real = taint._cxx_callee_spelling
    monkeypatch.setattr(taint, "_cxx_callee_spelling",
                        lambda name: spelled.append(name) or real(name))
    bare = TaintSource(taint_label="ipc_message", module="", name="ReadParam", kind="function")
    edges = [_call("cpp:x/A.cpp:1-9:F:function", "cpp:x/B.cpp:1-9:ns..Other<int>..Get:method", True)]
    assert find_source_callers(edges, [bare], frozenset(), "cpp") == []
    assert spelled == []
    assert find_source_callers(edges, [_ROW], frozenset(), "cpp") == []
    assert spelled == ["ns..Other<int>..Get"]  # a qualified row: asked, and missed
