# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/type_visibility.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""An ObjC send in a C++ function of an Objective-C++ file is bound in ObjC.

The ObjC analyzer draws a message send written in a C++ function of a ``.mm``
from that function's C++ symbol (``hypergumbo_lang_mainstream.objcxx``). The
inherited-calls linker read every call in its caller's language, so such a
send, ``[[Delegate alloc] init]`` in ``Monitor::Start``, looked for
``Delegate`` among C++ classes and was left unresolved. ``stub_call_language``
names the one pair where the stub's language decides; every other caller
keeps its own.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.type_visibility import stub_call_language


def _sym(sid: str, name: str, kind: str, language: str, line: int) -> Symbol:
    return Symbol(
        id=sid, name=name, qualified_name=name, kind=kind, language=language,
        path="/r/a.mm", span=Span(start_line=line, end_line=line + 2, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=None,
    )


_CLASS = _sym("objc:/r/a.mm:1-9:Delegate:class", "Delegate", "class", "objc", 1)
_POKE = _sym("objc:/r/a.mm:2-4:Delegate.poke:method", "Delegate.poke", "method", "objc", 2)
_START = _sym("cpp:/r/a.mm:11-14:Monitor::Start:method", "Monitor::Start", "method", "cpp", 11)
_CPP_CLASS = _sym("cpp:/r/a.h:1-9:Delegate:class", "Delegate", "class", "cpp", 1)
_CPP_POKE = _sym("cpp:/r/a.h:2-4:Delegate::poke:method", "Delegate::poke", "method", "cpp", 2)


def _send(lang: str, caller: Symbol) -> Edge:
    return make_unresolved_edge(
        lang=lang, src_id=caller.id, callee_name="poke", line=12,
        pass_id="test-pass", run_id="test-run", module_hint="external",
        receiver_type_hint="Delegate", call_construct="method",
    )


def _bound(symbols: list[Symbol], stub: Edge) -> list[str]:
    ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=[stub])
    return [e.dst for e in link_inherited_calls(ctx).edges if e.edge_type == "calls"]


def test_the_pair_is_read_in_the_stubs_language() -> None:
    assert stub_call_language("cpp", "objc") == "objc"
    assert stub_call_language("objc", "cpp") == "objc"  # control: not the other way
    assert stub_call_language("ruby", "ruby") == "ruby"


def test_an_objc_send_from_a_cpp_function_binds_the_objc_method() -> None:
    assert _bound([_CLASS, _POKE, _START], _send("objc", _START)) == [_POKE.id]


def test_a_cpp_call_from_a_cpp_function_stays_cpp() -> None:
    # control: the same receiver type, written as a C++ call, binds no ObjC method
    assert _bound([_CLASS, _POKE, _START], _send("cpp", _START)) == []
    assert _bound([_CPP_CLASS, _CPP_POKE, _START], _send("cpp", _START)) == [_CPP_POKE.id]
