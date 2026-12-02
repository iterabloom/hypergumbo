# SPDX-License-Identifier: AGPL-3.0-or-later
"""A call through a ``const`` that holds a function declared in the file
reaches that function (WI-riloj).

``const jf = jsTarget; jf()`` at module scope bound the call to the
``jf:variable`` node, which has no edge onward, so a walk stopped one hop
short of the body doing the work and ``jsTarget`` read as uncalled. The same
``const`` inside a function (``const loc = jsTarget; loc()``) emitted no call
at all: the binder reports a function-local declarator as a value it cannot
name. A ``const`` cannot be rebound, so the name holds exactly the value its
initializer names; when that value is a bare identifier the scope walk binds
to a function, the call is a call of that function. Python's module-scope
alias (WI-gulot) chases the call the same way.

Refused, and pinned below: a ``let`` or ``var`` (rebindable), a ``const``
whose value names a parameter or a non-function, a destructuring pattern, and
a ``const`` that names itself.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_lang_mainstream.js_ts import analyze_javascript


def _analyze(tmp_path: Path, name: str, text: str) -> tuple[list[Symbol], list[Edge]]:
    (tmp_path / name).write_text(text)
    result = analyze_javascript(tmp_path)
    return result.symbols, result.edges


def _callees(symbols: list[Symbol], edges: list[Edge], caller: str) -> set[str]:
    """``name:kind`` of each in-file symbol the caller has a calls edge to."""
    by_id = {s.id: s for s in symbols}
    src_ids = {s.id for s in symbols if s.name == caller}
    assert src_ids, f"no symbol named {caller}"
    return {
        f"{by_id[e.dst].name}:{by_id[e.dst].kind}"
        for e in edges
        if e.edge_type == "calls" and e.src in src_ids and e.dst in by_id
    }


def _all_call_dsts(symbols: list[Symbol], edges: list[Edge], caller: str) -> list[str]:
    src_ids = {s.id for s in symbols if s.name == caller}
    return [e.dst for e in edges if e.edge_type == "calls" and e.src in src_ids]


_SRC = """\
function jsTarget() { return 1; }
const jf = jsTarget;
const chained = jf;
let lv = jsTarget;
const notFn = 3;
function viaModule() { return jf(); }
function viaChain() { return chained(); }
function viaLocal() { const loc = jsTarget; return loc(); }
function viaLet() { return lv(); }
function viaLocalLet() { let ll = jsTarget; return ll(); }
function viaNotFn() { return notFn(); }
function viaParam(cb) { const k = cb; return k(); }
function viaShadow(jsTarget) { const q = jsTarget; return q(); }
function viaPattern(o) { const { m } = o; return m(); }
const selfRef = selfRef;
function viaSelf() { return selfRef(); }
function control() { return jsTarget(); }
module.exports = { viaModule };
"""


class TestConstFunctionAlias:
    def test_control_direct_call_reaches_the_function(self, tmp_path: Path) -> None:
        symbols, edges = _analyze(tmp_path, "a.js", _SRC)
        assert "jsTarget:function" in _callees(symbols, edges, "control")

    def test_module_const_call_reaches_the_function(self, tmp_path: Path) -> None:
        symbols, edges = _analyze(tmp_path, "a.js", _SRC)
        callees = _callees(symbols, edges, "viaModule")
        assert "jsTarget:function" in callees
        assert "jf:variable" not in callees

    def test_a_chain_of_consts_reaches_the_function(self, tmp_path: Path) -> None:
        symbols, edges = _analyze(tmp_path, "a.js", _SRC)
        assert _callees(symbols, edges, "viaChain") == {"jsTarget:function"}

    def test_local_const_call_reaches_the_function(self, tmp_path: Path) -> None:
        symbols, edges = _analyze(tmp_path, "a.js", _SRC)
        assert _callees(symbols, edges, "viaLocal") == {"jsTarget:function"}

    def test_typescript_local_and_module_const(self, tmp_path: Path) -> None:
        symbols, edges = _analyze(tmp_path, "a.ts", (
            "function tsTarget(): number { return 1; }\n"
            "const tf: () => number = tsTarget;\n"
            "export function viaModule(): number { return tf(); }\n"
            "export function viaLocal(): number { const t = tsTarget; return t(); }\n"
        ))
        assert _callees(symbols, edges, "viaModule") == {"tsTarget:function"}
        assert _callees(symbols, edges, "viaLocal") == {"tsTarget:function"}

    def test_a_rebindable_name_is_not_chased(self, tmp_path: Path) -> None:
        symbols, edges = _analyze(tmp_path, "a.js", _SRC)
        assert _callees(symbols, edges, "viaLet") == {"lv:variable"}
        assert _all_call_dsts(symbols, edges, "viaLocalLet") == []

    def test_a_const_holding_no_function_is_not_chased(self, tmp_path: Path) -> None:
        symbols, edges = _analyze(tmp_path, "a.js", _SRC)
        assert _callees(symbols, edges, "viaNotFn") == {"notFn:variable"}
        assert _all_call_dsts(symbols, edges, "viaParam") == []
        assert _all_call_dsts(symbols, edges, "viaPattern") == []

    def test_the_value_is_bound_where_it_is_written(self, tmp_path: Path) -> None:
        # ``jsTarget`` in viaShadow is the PARAMETER, not the module function.
        symbols, edges = _analyze(tmp_path, "a.js", _SRC)
        assert _all_call_dsts(symbols, edges, "viaShadow") == []

    def test_a_const_naming_itself_ends(self, tmp_path: Path) -> None:
        symbols, edges = _analyze(tmp_path, "a.js", _SRC)
        assert _callees(symbols, edges, "viaSelf") == {"selfRef:variable"}
