# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
"""The C-ABI bridge between C/C++ and Rust, on the analyzers' real output.

A cbindgen-style glue crate: the C++ wrapper calls ``neqo_*`` names declared
only in a header generated at build time (absent here), so the C++ analyzer
leaves unresolved stubs; the Rust functions are ``#[no_mangle]`` /
``#[unsafe(no_mangle)]`` / ``#[export_name]``. The Rust side declares C
functions in an ``extern "C"`` block that a C file and a C++ ``extern "C"``
block define. The C analyzer records ``meta["c_linkage"]`` on a non-static
definition only.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.linkers.rust_c_ffi import link_rust_c_ffi
from hypergumbo_lang_mainstream.c import analyze_c
from hypergumbo_lang_mainstream.cpp import analyze_cpp
from hypergumbo_lang_mainstream.rust import analyze_rust

HEADER = """\
#include "glue_ffi_generated.h"
namespace mozilla { namespace net {
class Conn final {
 public:
  void Close(int e) { neqo_close(this, e); }
  void AddRef() { neqo_addref(this); }
  void Global() { ::neqo_global(this); }
  void Qualified() { other::neqo_ns(this); }
  void Member(Conn* c) { c->neqo_member(); }
  void Libc() { close(3); local_init(); }
};
}}
"""
CPP = """\
extern "C" { void cpp_side(int x) { } }
int local_init() { return 1; }
"""
C = """\
int c_side(int a) { return a; }
static int c_static(int a) { return a; }
"""
RUST = """\
extern "C" {
    fn c_side(a: i32) -> i32;
    fn cpp_side(x: i32);
    fn c_static(a: i32) -> i32;
}
#[no_mangle]
pub unsafe extern "C" fn neqo_close(c: *mut u8, e: i32) { c_side(e); cpp_side(e); c_static(e); }
#[unsafe(no_mangle)]
pub extern "C" fn neqo_addref(c: *mut u8) {}
#[export_name = "neqo_global"]
pub extern "C" fn global_impl(c: *mut u8) {}
pub extern "C" fn neqo_ns(c: *mut u8) {}
#[no_mangle]
pub extern "C" fn close(fd: i32) {}
#[no_mangle]
pub extern "C" fn local_init() {}
struct S;
impl S {
    #[no_mangle]
    pub extern "C" fn neqo_member() {}
}
"""


def _names(symbol_id: str) -> str:
    return symbol_id.split(":")[-2]


def test_glue_crate_joins_both_directions(tmp_path: Path) -> None:
    (tmp_path / "Conn.h").write_text(HEADER)
    (tmp_path / "impl.cpp").write_text(CPP)
    (tmp_path / "side.c").write_text(C)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text(RUST)
    results = [analyze_cpp(tmp_path), analyze_c(tmp_path), analyze_rust(tmp_path)]
    symbols = [s for r in results for s in r.symbols]
    edges = [e for r in results for e in r.edges]

    c_defs = {s.name: s for s in symbols if s.language == "c" and s.kind == "function"}
    assert (c_defs["c_side"].meta or {}).get("c_linkage") is True
    assert (c_defs["c_static"].meta or {}).get("c_linkage") is None

    joined = {(_names(e.src), _names(e.dst)) for e in link_rust_c_ffi(symbols, edges).edges}
    assert joined == {
        ("Conn..Close", "neqo_close"),
        ("Conn..AddRef", "neqo_addref"),
        ("Conn..Global", "global_impl"),
        # Bare ``close(3)`` reaches the Rust ``close`` export: nothing in the
        # tree defines ``close``, and the export is a C symbol of that name.
        ("Conn..Libc", "close"),
        ("neqo_close", "c_side"),
        ("neqo_close", "cpp_side"),
    }
    # Not joined: ``other::neqo_ns`` (qualified, and the Rust fn is mangled),
    # ``c->neqo_member()`` (a member call), ``local_init`` (C++ defines it),
    # ``c_static`` (internal linkage).
