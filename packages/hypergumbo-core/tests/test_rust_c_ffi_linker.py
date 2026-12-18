# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/rust_c_ffi.py
"""Tests for the C/C++ <-> Rust C-ABI bridge linker.

The fixtures copy the shapes the C, C++ and Rust analyzers write for a
cbindgen-style glue crate (Gecko's neqo_glue): a C++ wrapper method calls a
bare ``neqo_*`` name whose declaration is a generated header absent from the
tree, so the C++ analyzer leaves an unresolved stub
``cpp:external:0-0:<name>:external_symbol``; the Rust function carries
``#[no_mangle]`` in ``meta["annotations"]``. Every join test has a control in
which one fact is removed and the edge must not appear.
"""
from __future__ import annotations

import pytest

from pathlib import Path
from typing import Any

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.rust_c_ffi import (
    link_rust_c_ffi,
    rust_c_ffi_linker,
    rust_export_name,
)

NO_MANGLE = {"name": "no_mangle", "args": [], "kwargs": {}}
UNSAFE_NO_MANGLE = {"name": "unsafe", "args": ["no_mangle"], "kwargs": {}}


def _sym(
    lang: str, name: str, *, path: str, line: int = 1, kind: str = "function",
    meta: dict[str, Any] | None = None, modifiers: list[str] | None = None,
) -> Symbol:
    slot = name.replace("::", "..")
    return Symbol(
        id=f"{lang}:{path}:{line}-{line}:{slot}:{kind}",
        name=name, kind=kind, language=lang, path=path,
        span=Span(start_line=line, end_line=line, start_col=0, end_col=0),
        origin=lang, origin_run_id="test", meta=meta, modifiers=modifiers or [],
    )


def _rust(name: str, *anns: dict[str, Any], path: str = "src/lib.rs",
          line: int = 1, kind: str = "function", extra: dict[str, Any] | None = None) -> Symbol:
    meta: dict[str, Any] = dict(extra or {})
    if anns:
        meta["annotations"] = list(anns)
    return _sym("rust", name, path=path, line=line, kind=kind, meta=meta or None)


def _stub(src: Symbol, name: str, line: int = 5, **meta: Any) -> Edge:
    """An unresolved C/C++ call stub, as the C++ analyzer writes it."""
    lang = src.language
    return Edge.create(
        src=src.id, dst=f"{lang}:external:0-0:{name}:external_symbol",
        edge_type="calls", line=line, evidence_type="ast_call_direct",
        is_resolved=False, confidence=0.5, origin=lang, origin_run_id="test",
        meta={"callee_name": name, "argument_count": 1, **meta},
    )


def _call(src: Symbol, dst: Symbol, line: int = 5) -> Edge:
    """A resolved call, as an analyzer binds it."""
    return Edge.create(
        src=src.id, dst=dst.id, edge_type="calls", line=line,
        evidence_type="ast_call", is_resolved=True, confidence=0.9,
        origin=src.language or "", origin_run_id="test",
    )


WRAPPER = _sym("cpp", "NeqoHttp3Conn::Close", path="NeqoHttp3Conn.h", line=52, kind="method")


def _bridge(symbols: list[Symbol], edges: list[Edge]) -> list[tuple[str, str]]:
    return [(e.src, e.dst) for e in link_rust_c_ffi(symbols, edges).edges]


class TestExportName:
    def test_no_mangle_forms(self) -> None:
        assert rust_export_name(_rust("neqo_close", NO_MANGLE)) == "neqo_close"
        assert rust_export_name(_rust("neqo_addref", UNSAFE_NO_MANGLE)) == "neqo_addref"
        # A method in an impl block is exported under its own name.
        method = _rust("Conn::neqo_member", NO_MANGLE, kind="method")
        assert rust_export_name(method) == "neqo_member"

    def test_export_name_forms(self) -> None:
        plain = {"name": 'export_name = "neqo_global"', "args": [], "kwargs": {}}
        unsafe = {"name": "unsafe", "args": [], "kwargs": {"export_name": "neqo_u"}}
        assert rust_export_name(_rust("global_impl", plain)) == "neqo_global"
        assert rust_export_name(_rust("u_impl", unsafe)) == "neqo_u"
        # export_name wins over no_mangle written beside it, in either order.
        assert rust_export_name(_rust("x", NO_MANGLE, plain)) == "neqo_global"
        assert rust_export_name(_rust("x", plain, NO_MANGLE)) == "neqo_global"

    def test_not_exported(self) -> None:
        # Control: a mangled ``pub extern "C" fn`` has no C symbol name.
        assert rust_export_name(_rust("neqo_ns")) is None
        assert rust_export_name(_rust("f", {"name": "inline", "args": [], "kwargs": {}})) is None
        cfg_test = {"name": "cfg", "args": ["test"], "kwargs": {}}
        assert rust_export_name(_rust("neqo_t", NO_MANGLE, cfg_test)) is None

    @pytest.mark.parametrize("args, exported", [
        (["all(test", "unix)"], False),
        (["all(unix", "test)"], False),
        (["all(unix", "not(test))"], True),
        (["not(test)"], True),
        (["any(test", "unix)"], True),
        (["unix"], True),
    ])
    def test_test_only_is_read_from_a_compound_condition(self, args: list[str], exported: bool) -> None:
        cfg = {"name": "cfg", "args": args, "kwargs": {}}
        assert (rust_export_name(_rust("neqo_t", NO_MANGLE, cfg)) == "neqo_t") is exported


class TestCppToRust:
    def test_bare_call_joins_no_mangle_export(self) -> None:
        target = _rust("neqo_http3conn_close", NO_MANGLE, line=1522)
        stub = _stub(WRAPPER, "neqo_http3conn_close", line=52, enclosing_class="NeqoHttp3Conn")
        result = link_rust_c_ffi([WRAPPER, target], [stub])
        assert [(e.src, e.dst) for e in result.edges] == [(WRAPPER.id, target.id)]
        edge = result.edges[0]
        assert edge.edge_type == "calls"
        assert edge.line == 52
        assert edge.meta["bridge_kind"] == "ffi"
        assert "disambiguation_fallback" not in edge.meta
        assert edge.evidence_type == "rust_c_ffi_call"
        assert edge.resolved_by == resolved_by.KEY_MATCH
        assert edge.confidence == 0.85
        assert stub.id in edge.derived_from
        assert edge.origin == "rust-c-ffi-linker" or "rust-c-ffi-linker" in edge.origin

    def test_c_caller_and_export_name(self) -> None:
        caller = _sym("c", "probe", path="probe.c", line=3)
        target = _rust("impl_fn", {"name": 'export_name = "neqo_probe"', "args": [], "kwargs": {}})
        assert _bridge([caller, target], [_stub(caller, "neqo_probe")]) == [(caller.id, target.id)]
        # Control: the Rust function's own name is not its C symbol.
        assert _bridge([caller, target], [_stub(caller, "impl_fn")]) == []

    def test_mangled_rust_function_is_not_joined(self) -> None:
        target = _rust("neqo_ns")  # pub extern "C" fn without no_mangle
        assert _bridge([WRAPPER, target], [_stub(WRAPPER, "neqo_ns")]) == []

    def test_qualified_or_member_call_is_not_joined(self) -> None:
        target = _rust("neqo_x", NO_MANGLE)
        assert _bridge([WRAPPER, target], [_stub(WRAPPER, "neqo_x")]) == [(WRAPPER.id, target.id)]
        for meta in (
            {"qualifier": "other"},
            {"call_construct": "method", "receiver_type_hint": "Conn"},
            {"receiver_type_hint": "Conn"},
            {"candidates": ["cpp:a.cpp:1-1:neqo_x:function"]},
        ):
            assert _bridge([WRAPPER, target], [_stub(WRAPPER, "neqo_x", **meta)]) == [], meta

    def test_in_tree_c_or_cpp_definition_wins(self) -> None:
        # The common-name trap: a Rust crate exports ``close`` / ``init``, and a
        # C++ file defines its own. The call is the C++ one's.
        for lang, name, kind in (
            ("cpp", "init", "function"),
            ("c", "shutdown_conn", "function"),
            ("cpp", "Other::init", "method"),
        ):
            target = _rust(name.rsplit("::", 1)[-1], NO_MANGLE)
            local = _sym(lang, name, path=f"x.{lang}", line=9, kind=kind)
            stub = _stub(WRAPPER, target.name)
            assert _bridge([WRAPPER, target, local], [stub]) == [], name
            # Control: without the C/C++ definition the export is joined.
            assert _bridge([WRAPPER, target], [stub]) == [(WRAPPER.id, target.id)], name

    def test_libc_names_are_refused(self) -> None:
        # ``close`` / ``read`` are in the C I/O catalogue: a bare call is
        # libc's, whatever a Rust crate exports under the name.
        for name in ("close", "read", "fopen"):
            target = _rust(name, NO_MANGLE)
            assert _bridge([WRAPPER, target], [_stub(WRAPPER, name)]) == [], name
        # Control: a name outside the catalogue joins.
        target = _rust("neqo_close_conn", NO_MANGLE)
        stub = _stub(WRAPPER, "neqo_close_conn")
        assert _bridge([WRAPPER, target], [stub]) == [(WRAPPER.id, target.id)]

    def test_prototype_is_not_a_definition(self) -> None:
        caller = _sym("c", "c_caller", path="proto.c", line=2)
        proto = _sym("c", "neqo_p", path="proto.c", line=1, modifiers=["declaration"])
        target = _rust("neqo_p", NO_MANGLE)
        # A C call bound to the prototype joins the Rust export.
        assert _bridge([caller, proto, target], [_call(caller, proto)]) == [(caller.id, target.id)]
        # Control: a C definition of the name keeps the call in C.
        c_def = _sym("c", "neqo_p", path="impl.c", line=4)
        assert _bridge([caller, proto, target, c_def], [_call(caller, proto)]) == []
        # Control: a resolved call to a C definition is not a prototype join.
        assert _bridge([caller, target, c_def], [_call(caller, c_def)]) == []

    def test_duplicate_exporters_are_not_joined(self) -> None:
        a = _rust("neqo_d", NO_MANGLE, path="a/src/lib.rs")
        b = _rust("neqo_d", NO_MANGLE, path="b/src/lib.rs")
        assert _bridge([WRAPPER, a, b], [_stub(WRAPPER, "neqo_d")]) == []
        # Same file, but one twin is not cfg-gated: still ambiguous.
        cfg = {"name": "cfg", "args": [], "kwargs": {"target_os": "linux"}}
        c = _rust("neqo_d", NO_MANGLE, cfg, line=1)
        d = _rust("neqo_d", NO_MANGLE, line=9)
        assert _bridge([WRAPPER, c, d], [_stub(WRAPPER, "neqo_d")]) == []

    def test_cfg_twins_each_joined_as_fallback(self) -> None:
        apple = {"name": "cfg", "args": [], "kwargs": {"target_vendor": "apple"}}
        other = {"name": "cfg", "args": ["not(target_vendor = \"apple\")"], "kwargs": {}}
        t1 = _rust("neqo_probe", apple, NO_MANGLE, line=10)
        t2 = _rust("neqo_probe", other, NO_MANGLE, line=20)
        result = link_rust_c_ffi([WRAPPER, t1, t2], [_stub(WRAPPER, "neqo_probe")])
        assert sorted(e.dst for e in result.edges) == sorted([t1.id, t2.id])
        assert all(e.confidence == 0.5 for e in result.edges)
        assert all(e.meta["disambiguation_fallback"] is True for e in result.edges)

    def test_non_call_and_rust_stub_ignored(self) -> None:
        target = _rust("neqo_x", NO_MANGLE)
        ref = Edge.create(
            src=WRAPPER.id, dst="cpp:external:0-0:neqo_x:external_symbol",
            edge_type="references", line=3, is_resolved=False,
            origin="cpp", origin_run_id="test", meta={"callee_name": "neqo_x"},
        )
        rust_caller = _rust("caller")
        rust_stub = _stub(rust_caller, "neqo_x")
        unknown = Edge.create(
            src=WRAPPER.id, dst="cpp:x.h:1-1:nothing:function", edge_type="calls",
            line=4, origin="cpp", origin_run_id="test",
        )
        assert _bridge([WRAPPER, target, rust_caller], [ref, rust_stub, unknown]) == []


class TestRustToC:
    def _decl(self, name: str, **binding: str) -> Symbol:
        return _rust(name, line=167, extra={"ffi_import": {"abi": "C", **binding}})

    def test_extern_block_call_joins_c_linkage_definition(self) -> None:
        caller = _rust("mock_udp_send_would_block", line=180)
        decl = self._decl("moz_netaddr_get_family")
        c_def = _sym("cpp", "moz_netaddr_get_family", path="DNS.cpp", line=40,
                     meta={"c_linkage": True})
        result = link_rust_c_ffi([caller, decl, c_def], [_call(caller, decl, line=181)])
        assert [(e.src, e.dst, e.line) for e in result.edges] == [(caller.id, c_def.id, 181)]
        assert result.edges[0].meta["bridge_kind"] == "ffi"
        assert "disambiguation_fallback" not in result.edges[0].meta

    def test_link_name_is_the_c_name(self) -> None:
        caller = _rust("f", line=9)
        decl = self._decl("rust_side", foreign_name="c_side")
        c_def = _sym("c", "c_side", path="x.c", meta={"c_linkage": True})
        assert _bridge([caller, decl, c_def], [_call(caller, decl)]) == [(caller.id, c_def.id)]

    def test_refusals(self) -> None:
        caller = _rust("f", line=9)
        decl = self._decl("target")
        linked = _sym("cpp", "target", path="a.cpp", meta={"c_linkage": True})
        mangled = _sym("cpp", "target", path="a.cpp")  # C++ linkage
        call = _call(caller, decl)
        assert _bridge([caller, decl, linked], [call]) == [(caller.id, linked.id)]
        # Control: a C++-linkage definition is a different symbol.
        assert _bridge([caller, decl, mangled], [call]) == []
        # Two C-linkage definitions: ambiguous.
        other = _sym("c", "target", path="b.c", meta={"c_linkage": True})
        assert _bridge([caller, decl, linked, other], [call]) == []
        # A Rust export of the name too: ambiguous.
        export = _rust("target", NO_MANGLE, path="other/src/lib.rs")
        assert _bridge([caller, decl, linked, export], [call]) == []
        # Another ABI, or a JavaScript import.
        for binding in ({"abi": "system"}, {"abi": "C", "js_namespace": "Date"},
                        {"abi": "C", "js_module": "m"}):
            d = _rust("target", line=167, extra={"ffi_import": binding})
            assert _bridge([caller, d, linked], [_call(caller, d)]) == [], binding
        # A wasm_bindgen file's extern block is a JavaScript import.
        wasm = _rust("exported_js", {"name": "wasm_bindgen", "args": [], "kwargs": {}})
        assert _bridge([caller, decl, linked, wasm], [call]) == []
        # A libc name: the Rust extern declaration means libc's ``close``,
        # not an in-tree C ``close`` with C linkage.
        libc_decl = self._decl("close")
        libc_def = _sym("c", "close", path="shim.c", meta={"c_linkage": True})
        assert _bridge([caller, libc_decl, libc_def], [_call(caller, libc_decl)]) == []
        # A call to an ordinary Rust function is no FFI.
        plain = _rust("target2", line=50)
        assert _bridge([caller, plain, linked], [_call(caller, plain)]) == []


def test_registry_entry_runs_the_linker() -> None:
    target = _rust("neqo_x", NO_MANGLE)
    stub = _stub(WRAPPER, "neqo_x")
    ctx = LinkerContext(repo_root=Path("."), symbols=[WRAPPER, target], edges=[stub])
    result = rust_c_ffi_linker(ctx)
    assert [(e.src, e.dst) for e in result.edges] == [(WRAPPER.id, target.id)]
    assert result.symbols == []


def test_requirements_count_inputs() -> None:
    from hypergumbo_core.linkers.rust_c_ffi import RUST_C_FFI_REQUIREMENTS

    target = _rust("neqo_x", NO_MANGLE)
    decl = _rust("c_fn", extra={"ffi_import": {"abi": "C"}})
    ctx = LinkerContext(
        repo_root=Path("."), symbols=[WRAPPER, target, decl, _rust("plain")],
        edges=[_stub(WRAPPER, "neqo_x"), _stub(WRAPPER, "q", qualifier="ns")],
    )
    counts = {r.name: r.check(ctx) for r in RUST_C_FFI_REQUIREMENTS}
    assert counts == {"c_cpp_bare_calls": 1, "rust_c_abi_functions": 2}
