# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Rust local bound to a MODULE-qualified call is not typed as the module.

``let s = fs::read_to_string("x")?; s.trim()`` filed ``trim`` under
``std::fs``: the binding took its type from the path of the call that
initialised it, as if every ``a::f()`` were an associated function of a type
``a``. A path names a type only when its last segment is one: upper-case by
the language's naming rule, a primitive (``u32::from_str_radix``) or ``Self``.
``fs::read_to_string`` is a function of a module, and what it returns the
syntax does not say.

Pinned, each with a control beside it:

- the local of such a call has no type: a method call on it states no module
  and no receiver type (a type backend's index then names the real owner);
- the same through ``?``, ``.unwrap()``, a full path, and as a chained
  receiver with no local;
- an associated function of a TYPE types its result as before
  (``File::create``, ``std::time::Instant::now``, a primitive, a type of the
  crate through a module path).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.rust import _rust_path_names_a_type, analyze_rust


def _edges(root: Path, src: str) -> list[Edge]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.rs").write_text(src)
    return analyze_rust(root).edges


def _call(edges: list[Edge], method: str) -> Edge:
    hits = [e for e in edges if e.edge_type == "calls" and f":{method}:" in e.dst]
    assert len(hits) == 1, [e.dst for e in edges if method in e.dst]
    return hits[0]


class TestWhichPathsNameAType:
    @pytest.mark.parametrize("path", [
        "File", "std::fs::File", "crate::models::User", "Vec::<u8>", "Self", "u32", "str",
        "std::collections::HashMap<String, u8>", "f64",
    ])
    def test_a_type(self, path: str) -> None:
        assert _rust_path_names_a_type(path)

    @pytest.mark.parametrize("path", [
        "fs", "std::fs", "thread", "crate::flags::config", "super::util", "self", "crate", "",
    ])
    def test_a_module(self, path: str) -> None:
        assert not _rust_path_names_a_type(path)


class TestALocalOfAModuleFunctionHasNoType:
    def test_the_filed_repro(self, tmp_path: Path) -> None:
        edge = _call(_edges(tmp_path, (
            "use std::fs;\n"
            "fn run() -> std::io::Result<()> {\n"
            "    let s = fs::read_to_string(\"x\")?;\n"
            "    let t = s.trim().len();\n"
            "    Ok(())\n"
            "}\n")), "trim")
        assert edge.dst == "rust:external:0-0:trim:unresolved", edge.dst
        assert "receiver_type_hint" not in (edge.meta or {})

    @pytest.mark.parametrize("bound", [
        "fs::read_to_string(\"x\")",
        "fs::read_to_string(\"x\").unwrap()",
        "fs::read_to_string(\"x\").expect(\"no\")",
        "std::fs::read_to_string(\"x\")?",
        "std::fs::read_to_string(\"x\")",
    ])
    def test_with_or_without_a_projection_or_a_full_path(self, tmp_path: Path, bound: str) -> None:
        edge = _call(_edges(tmp_path, (
            "use std::fs;\n"
            "fn run() -> std::io::Result<()> {\n"
            f"    let s = {bound};\n"
            "    s.trim();\n"
            "    Ok(())\n"
            "}\n")), "trim")
        assert edge.dst == "rust:external:0-0:trim:unresolved", edge.dst

    def test_a_chained_receiver(self, tmp_path: Path) -> None:
        edge = _call(_edges(tmp_path, (
            "use std::fs;\n"
            "fn run() -> std::io::Result<usize> {\n"
            "    Ok(fs::read_to_string(\"x\")?.trim().len())\n"
            "}\n")), "trim")
        assert edge.dst == "rust:external:0-0:trim:unresolved", edge.dst

    def test_a_function_of_a_module_of_the_crate(self, tmp_path: Path) -> None:
        """``config::load()`` returns whatever it returns; ``c.refresh()`` is
        not a call on a ``config``."""
        root = tmp_path
        (root / "config.rs").write_text(
            "pub struct Settings;\nimpl Settings { pub fn refresh(&self) -> u8 { 1 } }\n"
            "pub fn load() -> Settings { Settings }\npub fn refresh() -> u8 { 2 }\n")
        edge = _call(_edges(root, (
            "mod config;\n"
            "fn run() -> u8 {\n"
            "    let c = config::load();\n"
            "    c.refresh()\n"
            "}\n")), "refresh")
        assert edge.dst == "rust:external:0-0:refresh:unresolved", edge.dst
        assert "receiver_type_hint" not in edge.meta, "it said `config`, a module"

    @pytest.mark.parametrize("method", ["refresh", "get", "len"])
    def test_such_a_local_is_any_untyped_local(self, tmp_path: Path, method: str) -> None:
        """The same edges, call for call, as a local bound to a plain
        function call, whose type is not known either: a method name the
        analyzer drops on an untyped receiver (``get``) is dropped on both."""
        def calls(bound: str, where: str) -> list[tuple[str, object]]:
            edges = _edges(tmp_path / where, (
                "use std::fs;\n"
                "fn load() -> u8 { 1 }\n"
                "fn run() {\n"
                f"    let c = {bound};\n"
                f"    c.{method}();\n"
                "}\n"))
            return sorted((e.dst.rsplit(":", 2)[-2], (e.meta or {}).get("receiver_type_hint"))
                          for e in edges if e.edge_type == "calls" and e.line == 5)
        assert calls("fs::read_to_string(\"x\")", "module") == calls("load()", "plain")

    def test_a_handle_a_module_function_returns(self, tmp_path: Path) -> None:
        """``thread::spawn`` returns a ``JoinHandle``; ``join`` is not
        ``std::thread``'s."""
        edge = _call(_edges(tmp_path, (
            "use std::thread;\n"
            "fn run() {\n"
            "    let h = thread::spawn(|| 1);\n"
            "    h.join();\n"
            "}\n")), "join")
        assert edge.dst == "rust:external:0-0:join:unresolved", edge.dst
        assert "receiver_type_hint" not in edge.meta


class TestAnAssociatedFunctionOfATypeStillTypesItsResult:
    def test_the_items_control(self, tmp_path: Path) -> None:
        edge = _call(_edges(tmp_path, (
            "use std::fs::File;\n"
            "fn run() -> std::io::Result<()> {\n"
            "    let f = File::create(\"y\")?;\n"
            "    f.sync_all()?;\n"
            "    Ok(())\n"
            "}\n")), "sync_all")
        assert edge.dst == "rust:std::fs::File:0-0:sync_all:unresolved", edge.dst
        assert edge.meta["receiver_type_hint"] == "File", "the type as the file writes it"

    def test_a_type_written_in_full(self, tmp_path: Path) -> None:
        edge = _call(_edges(tmp_path, (
            "fn run() -> u64 {\n"
            "    let i = std::time::Instant::now();\n"
            "    i.elapsed().as_secs()\n"
            "}\n")), "elapsed")
        assert edge.dst == "rust:std::time::Instant:0-0:elapsed:unresolved", edge.dst

    def test_a_type_of_the_crate_through_a_module_path(self, tmp_path: Path) -> None:
        root = tmp_path
        (root / "models.rs").write_text(
            "pub struct User;\nimpl User {\n    pub fn new() -> User { User }\n"
            "    pub fn save(&self) {}\n}\n")
        edges = _edges(root, (
            "mod models;\n"
            "fn run() {\n"
            "    let u = models::User::new();\n"
            "    u.save();\n"
            "}\n"))
        edge = _call(edges, "save")
        assert edge.dst == "rust:models::User:0-0:save:unresolved", (
            "the stub the shared resolution binds through the file's table")
        assert edge.meta["receiver_type_hint"] == "models::User"

    def test_a_primitive_s_associated_function_is_not_read_as_a_module(
            self, tmp_path: Path) -> None:
        """``u32::from_str_radix``: ``u32`` is a type. The local gets no
        type (a builtin is none the analyzer keeps), and no module either."""
        edge = _call(_edges(tmp_path, (
            "fn run() -> u32 {\n"
            "    let n = u32::from_str_radix(\"7\", 10).unwrap();\n"
            "    n.pow(2)\n"
            "}\n")), "pow")
        assert edge.dst == "rust:external:0-0:pow:unresolved", edge.dst


class TestWhereSuchAReceiverCameFrom:
    """A receiver with no type states where it came from (``receiver_origin``),
    so the shared passes can type it from the producing function's declared
    return, or see that a library made it. Through a projection the source
    writes (``?``, ``.unwrap()``) no origin used to be stated: the (wrong)
    type stood in for it."""

    def test_through_an_unwrap_inline(self, tmp_path: Path) -> None:
        """The chain measured on ripgrep (``tests/util.rs``)."""
        edge = _call(_edges(tmp_path, (
            "use std::env;\n"
            "fn run() {\n"
            "    let root = env::current_exe().unwrap().parent_dir();\n"
            "}\n")), "parent_dir")
        assert edge.meta["receiver_origin"] == {
            "kind": "call", "callee": "current_exe", "qualifier": "env"}

    @pytest.mark.parametrize("bound", [
        "fs::read_to_string(\"x\")?",
        "fs::read_to_string(\"x\").unwrap()",
        "(fs::read_to_string(\"x\")?)",
    ])
    def test_through_a_local(self, tmp_path: Path, bound: str) -> None:
        edge = _call(_edges(tmp_path, (
            "use std::fs;\n"
            "fn run() -> std::io::Result<()> {\n"
            f"    let s = {bound};\n"
            "    s.reflow();\n"
            "    Ok(())\n"
            "}\n")), "reflow")
        assert edge.meta["receiver_origin"] == {
            "kind": "call", "callee": "read_to_string", "qualifier": "fs"}

    def test_with_no_projection_it_was_stated_already(self, tmp_path: Path) -> None:
        """Control: the path the analyzer had."""
        edge = _call(_edges(tmp_path, (
            "fn run() {\n"
            "    let x = extlib::make();\n"
            "    x.reflow();\n"
            "}\n")), "reflow")
        assert edge.meta["receiver_origin"] == {
            "kind": "call", "callee": "make", "qualifier": "extlib"}

    def test_a_type_s_associated_function_states_the_type_and_no_origin(
            self, tmp_path: Path) -> None:
        """Control: a stub says what its receiver IS or where it came from,
        never both."""
        edge = _call(_edges(tmp_path, (
            "use std::fs::File;\n"
            "fn run() -> std::io::Result<()> {\n"
            "    File::create(\"y\")?.sync_all()?;\n"
            "    Ok(())\n"
            "}\n")), "sync_all")
        assert edge.dst == "rust:std::fs::File:0-0:sync_all:unresolved", edge.dst
        assert "receiver_origin" not in edge.meta

    def test_a_projection_of_any_other_call_states_none(self, tmp_path: Path) -> None:
        """Control: a bare call or a method behind a projection is left as it
        was; a wrapped value is not said to be what it wraps."""
        edges = _edges(tmp_path, (
            "fn run() {\n"
            "    let a = make().unwrap();\n"
            "    a.reflow();\n"
            "}\n"))
        assert "receiver_origin" not in _call(edges, "reflow").meta
