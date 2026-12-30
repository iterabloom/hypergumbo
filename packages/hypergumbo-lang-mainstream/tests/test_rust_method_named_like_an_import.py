# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Rust METHOD call is not the imported item that shares its name.

``use std::fs::write;`` binds the FUNCTION ``write``. ``w.write(b)`` is a
method on ``w``, whatever ``w`` is: a ``use`` brings a name into scope for
paths and bare calls, never for the name after a ``.``. The stub of such a
call took the import's module all the same (``std::fs``, name ``write``), so
a method of any writer was a file write for every consumer, and
``builder.syntax(..)`` beside ``use regex_automata::util::syntax`` was a call
into ``regex_automata::util``.

Pinned, each with its control:

- a method call whose name an import binds states the receiver's type when
  that is known, and no module when it is not;
- it is no I/O the import's row names;
- the bare call of the same name is the import's, as before.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.io_boundary import classify_call_in_catalog, load_catalog
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.rust import analyze_rust


def _calls(root: Path, src: str, name: str) -> list[Edge]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.rs").write_text(src)
    return sorted((e for e in analyze_rust(root).edges
                   if e.edge_type == "calls" and e.dst.endswith(f":{name}:unresolved")),
                  key=lambda e: e.line or 0)


def _boundary(edge: Edge) -> str | None:
    found, _ = classify_call_in_catalog(
        {"rust": load_catalog("rust")}, edge.dst, edge.meta, dst_ref=edge.dst_ref)
    return found.boundary if found is not None else None


class TestAMethodIsNotTheImportOfItsName:
    def test_a_module_of_that_name(self, tmp_path: Path) -> None:
        """The case measured on ripgrep (``crates/ignore/src/gitignore.rs``)."""
        (edge,) = _calls(tmp_path, (
            "use regex_automata::util::syntax;\n"
            "fn make() -> u8 { 1 }\n"
            "fn run() {\n"
            "    let b = make();\n"
            "    b.syntax(syntax::Config::new());\n"
            "}\n"), "syntax")
        assert edge.dst == "rust:external:0-0:syntax:unresolved", edge.dst
        assert edge.dst_ref is None

    def test_a_typed_receiver_states_its_type_not_the_import_s_module(self, tmp_path: Path) -> None:
        (edge,) = _calls(tmp_path, (
            "use std::fs::{write, File};\n"
            "fn run() -> std::io::Result<()> {\n"
            "    let f = File::create(\"y\")?;\n"
            "    f.sync_data()?;\n"
            "    f.write(b\"x\")?;\n"
            "    Ok(())\n"
            "}\n"), "write")
        assert edge.dst == "rust:std::fs::File:0-0:write:unresolved", edge.dst

    def test_a_method_of_another_type_is_not_the_imported_file_write(self, tmp_path: Path) -> None:
        """``std::fs::write(path, bytes)`` writes a file; ``conn.write(b)``
        on a value of the crate's own type does not."""
        edges = _calls(tmp_path, (
            "use std::fs::write;\n"
            "struct Conn;\n"
            "fn open() -> Conn { Conn }\n"
            "fn run() {\n"
            "    let conn = open();\n"
            "    conn.write(b\"x\");\n"
            "}\n"), "write")
        assert not [e for e in edges if e.dst.split(":")[1].startswith("std")], [e.dst for e in edges]
        assert not [e for e in edges if _boundary(e) == "fs_write"]


class TestTheBareCallIsStillTheImports:
    def test_the_function(self, tmp_path: Path) -> None:
        (edge,) = _calls(tmp_path, (
            "use std::fs::write;\n"
            "fn run() -> std::io::Result<()> {\n"
            "    write(\"p\", b\"x\")\n"
            "}\n"), "write")
        assert edge.dst == "rust:std::fs:0-0:write:unresolved", edge.dst
        assert _boundary(edge) == "fs_write"

    def test_an_aliased_function(self, tmp_path: Path) -> None:
        (edge,) = _calls(tmp_path, (
            "use std::fs::create_dir as mkdir;\n"
            "fn run() -> std::io::Result<()> {\n"
            "    mkdir(\"d\")\n"
            "}\n"), "create_dir")
        assert edge.dst == "rust:std::fs:0-0:create_dir:unresolved", edge.dst

    def test_a_path_through_the_imported_module(self, tmp_path: Path) -> None:
        (edge,) = _calls(tmp_path, (
            "use regex_automata::util::syntax;\n"
            "fn run() {\n"
            "    syntax::parse(\"x\");\n"
            "}\n"), "parse")
        assert edge.dst == "rust:regex_automata::util::syntax:0-0:parse:unresolved", edge.dst
