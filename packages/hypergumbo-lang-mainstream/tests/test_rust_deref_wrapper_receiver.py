# SPDX-License-Identifier: AGPL-3.0-or-later
"""A method called through a deref wrapper is the inner type's, never the wrapper's (WI-nutot).

Found on the recorded aardvark-dns crate: ``backend: &Guard<Arc<DNSBackend>>``
then ``backend.lookup(..)`` came out as ``arc_swap::Guard``'s ``lookup`` -- a
method the library type does not declare. Rust reaches ``DNSBackend::lookup``
by auto-deref (``Guard<T>`` and ``Arc<T>`` deref to ``T``), and the smart
pointers and guards of std and the common crates declare no methods of their
own to shadow it with.

The rule pinned here: a wrapper of ``_RUST_DEREF_SEE_THROUGH`` with exactly
one type argument (lifetimes left out) is read through, wherever its type is
written (a parameter, a ``let`` annotation, a function's return type); a
wrapper with several type arguments (``dashmap``'s ``Ref<'a, K, V>`` derefs to
``V``) is not read through, and neither is a collection (``Vec<T>``), whose
methods are its own.
"""
from __future__ import annotations

from pathlib import Path

from _rust_shared_pass import analyze_and_link
from hypergumbo_lang_mainstream.rust import (
    _normalize_rust_type_to_bare_name,
    analyze_rust,
)

_CARGO = '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n'

_BACKEND = (
    "pub struct DNSBackend;\n"
    "impl DNSBackend {\n"
    "    pub fn lookup(&self) {}\n"
    "    pub fn reverse_lookup(&self) {}\n"
    "}\n"
)


def _write(root: Path, main: str) -> None:
    (root / "Cargo.toml").write_text(_CARGO)
    (root / "src").mkdir()
    (root / "src" / "main.rs").write_text(main)


def _calls_to(result, callee: str) -> list:
    """Every call of the method name: bound (read from the target Symbol) or
    a stub (its ``callee_name``)."""
    by_id = {s.id: s for s in result.symbols}
    return [
        e for e in result.edges
        if e.edge_type == "calls"
        and ((e.dst in by_id and by_id[e.dst].name.rsplit("::", 1)[-1] == callee)
             or (e.meta or {}).get("callee_name") == callee)
    ]


def _bound_to(result, qualified: str) -> list:
    by_id = {s.id: s for s in result.symbols}
    return [
        e for e in result.edges
        if e.edge_type == "calls" and e.dst in by_id and by_id[e.dst].name == qualified
    ]


class TestNormalizerReadsThroughDerefWrappers:
    def test_nested_guard_and_arc(self) -> None:
        assert _normalize_rust_type_to_bare_name("&Guard<Arc<DNSBackend>>") == "DNSBackend"

    def test_lifetime_argument_is_no_type(self) -> None:
        assert _normalize_rust_type_to_bare_name("MutexGuard<'_, Inner>") == "Inner"
        assert _normalize_rust_type_to_bare_name("std::cell::RefMut<'a, Inner>") == "Inner"

    def test_wrapper_written_with_a_path(self) -> None:
        assert _normalize_rust_type_to_bare_name("std::sync::Arc<Inner>") == "Inner"
        assert _normalize_rust_type_to_bare_name("io::Result<Inner>") == "Inner"

    def test_several_type_arguments_are_not_read_through(self) -> None:
        """Control: ``Ref<'a, K, V>`` derefs to ``V``; the first argument would be a guess."""
        assert _normalize_rust_type_to_bare_name("Ref<'_, Key, Inner>") == "Ref"

    def test_a_collection_is_not_a_deref_wrapper(self) -> None:
        """Control: ``Vec<T>``'s methods are its own."""
        assert _normalize_rust_type_to_bare_name("Vec<Inner>") == "Vec"


class TestCallThroughAWrapperBindsTheInnerType:
    def test_library_guard_around_arc(self, tmp_path: Path) -> None:
        """The aardvark-dns shape: ``arc_swap::Guard<Arc<DNSBackend>>``."""
        _write(tmp_path, (
            "use std::sync::Arc;\n"
            "use arc_swap::Guard;\n"
            + _BACKEND +
            "fn reply(backend: &Guard<Arc<DNSBackend>>) {\n"
            "    backend.lookup();\n"
            "    backend.reverse_lookup();\n"
            "}\n"
        ))
        result = analyze_and_link(tmp_path)
        assert _calls_to(result, "lookup"), "reach: the call is in the graph"
        assert len(_bound_to(result, "DNSBackend::lookup")) == 1
        assert len(_bound_to(result, "DNSBackend::reverse_lookup")) == 1
        assert not [
            e for e in result.edges if e.edge_type == "calls" and "Guard" in e.dst
        ], (
            "no edge names the wrapper as the owner of a method it does not declare"
        )

    def test_std_mutex_guard_with_a_lifetime(self, tmp_path: Path) -> None:
        _write(tmp_path, (
            "use std::sync::MutexGuard;\n"
            + _BACKEND +
            "fn reply(backend: MutexGuard<'_, DNSBackend>) {\n"
            "    backend.lookup();\n"
            "}\n"
        ))
        result = analyze_and_link(tmp_path)
        assert len(_bound_to(result, "DNSBackend::lookup")) == 1

    def test_a_guard_returned_by_a_function(self, tmp_path: Path) -> None:
        """A declared return type reads through the guard too: ``let b =
        backend(&s); b.lookup()`` is ``DNSBackend``'s."""
        _write(tmp_path, (
            "use std::sync::{Mutex, MutexGuard};\n"
            + _BACKEND +
            "pub struct Server { inner: Mutex<DNSBackend> }\n"
            "fn backend(s: &Server) -> MutexGuard<'_, DNSBackend> { s.inner.lock().unwrap() }\n"
            "fn serve(s: &Server) {\n"
            "    let b = backend(s);\n"
            "    b.lookup();\n"
            "}\n"
        ))
        result = analyze_and_link(tmp_path)
        assert len(_bound_to(result, "DNSBackend::lookup")) == 1

    def test_control_multi_argument_wrapper_is_not_a_guess(self, tmp_path: Path) -> None:
        """``Ref<'_, K, V>``: not read through, so ``K``'s method is not bound."""
        _write(tmp_path, (
            "use dashmap::mapref::one::Ref;\n"
            + _BACKEND +
            "pub struct Val;\n"
            "fn reply(entry: Ref<'_, DNSBackend, Val>) {\n"
            "    entry.lookup();\n"
            "}\n"
        ))
        result = analyze_and_link(tmp_path)
        assert _calls_to(result, "lookup"), "reach: the call is in the graph"
        assert not _bound_to(result, "DNSBackend::lookup")

    def test_field_of_a_guard_type(self, tmp_path: Path) -> None:
        """A struct field's type skips a guard's lifetime too
        (``_unwrap_deref_type``): ``self.g.lookup()`` is ``DNSBackend``'s."""
        _write(tmp_path, (
            "use std::cell::RefMut;\n"
            + _BACKEND +
            "pub struct Holder<'a> { g: RefMut<'a, DNSBackend> }\n"
            "impl<'a> Holder<'a> {\n"
            "    fn go(&self) { self.g.lookup(); }\n"
            "}\n"
        ))
        result = analyze_rust(tmp_path)
        assert len(_bound_to(result, "DNSBackend::lookup")) == 1


class TestChainedReceiverOfATreeType:
    def test_result_written_with_a_path_names_no_module(self, tmp_path: Path) -> None:
        """``builder.a()?.b()`` where ``a`` returns ``anyhow::Result<&mut
        Builder>`` (ripgrep's ``SearchWorkerBuilder``). Once a path-written
        ``Result`` unwraps, the chained receiver is typed ``Builder``, a type
        of the tree: the stub's module slot must not name it as if it were a
        library (``crate::Builder``), which no pass binds. Control: a std
        type through the same chain keeps its module."""
        _write(tmp_path, (
            "use std::fs::File;\n"
            "use std::io::Write;\n"
            "use crate::model::Builder;\n"
            "mod model {\n"
            "    pub struct Builder;\n"
            "    impl Builder {\n"
            "        pub fn new() -> Builder { Builder }\n"
            "        pub fn a(&mut self) -> anyhow::Result<&mut Builder> { Ok(self) }\n"
            "        pub fn b(&mut self) -> &mut Builder { self }\n"
            "    }\n"
            "}\n"
            "fn build(p: &str) -> anyhow::Result<()> {\n"
            "    let mut builder = Builder::new();\n"
            "    builder.a()?.b();\n"
            "    File::create(p)?.write_all(b\"x\")?;\n"
            "    Ok(())\n"
            "}\n"
        ))
        result = analyze_rust(tmp_path)
        slots = {
            (e.meta or {}).get("callee_name"): (e.dst_ref.module_path if e.dst_ref else None)
            for e in result.edges if e.edge_type == "calls" and not e.is_resolved
        }
        assert "b" in slots, "reach: the chained call is reported"
        assert slots["b"] is None or "Builder" not in slots["b"]
        assert slots.get("write_all") == "std::fs::File"
