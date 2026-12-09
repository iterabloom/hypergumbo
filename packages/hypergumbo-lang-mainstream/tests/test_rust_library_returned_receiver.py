# SPDX-License-Identifier: AGPL-3.0-or-later
"""A receiver bound to a std producer's result keeps the produced type (WI-rupah).

``let child = Command::new("cat").spawn().unwrap();`` gave ``child`` no type:
``Command::spawn`` has no declaration in the repository for the return-type
registry to hold, so ``child.wait_with_output()`` reached the unresolved path
with the bare ``external`` module slot, and the catalogued
``std::process::Child.wait_with_output`` row (ipc_recv) matched nothing. Only an
annotated binding (``let child: Child = ...``) reported.

The library-signature rows (``library_signatures/rust.yaml``, keyed by the
receiver's full path) now type the chain: ``Command::new`` -> ``Command``, a
builder method -> ``Command``, ``spawn`` -> ``Child``; ``?`` / ``.unwrap()``
are stepped through. Each fixture below is its own crate with ONE function, so
no annotated binding of the same name can type it (the confound the item's
review found when the map was file-scoped).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.rust import analyze_rust

_CARGO = '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n'


def _wait_slots(tmp_path: Path, body: str) -> set[str]:
    """The module slot of every ``wait_with_output`` call in ``body``."""
    (tmp_path / "Cargo.toml").write_text(_CARGO)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text(body)
    result = analyze_rust(tmp_path)
    calls = [
        e for e in result.edges
        if e.edge_type == "calls" and (e.meta or {}).get("callee_name") == "wait_with_output"
    ]
    assert calls, "reach: the wait_with_output call is in the graph"
    return {e.dst_ref.module_path if e.dst_ref else "external" for e in calls}


_SHAPES = {
    "builder_chain": (
        "use std::process::{Command, Stdio};\n"
        "fn run() {\n"
        '    let child = Command::new("cat").stdout(Stdio::piped()).spawn().unwrap();\n'
        "    let _out = child.wait_with_output();\n"
        "}\n"
    ),
    "plain_spawn": (
        "use std::process::Command;\n"
        "fn run() {\n"
        '    let child = Command::new("cat").spawn().unwrap();\n'
        "    let _out = child.wait_with_output();\n"
        "}\n"
    ),
    "command_bound_first": (
        "use std::process::{Command, Stdio};\n"
        "fn run() {\n"
        '    let mut cmd = Command::new("cat");\n'
        "    cmd.stdout(Stdio::piped());\n"
        "    let child = cmd.spawn().unwrap();\n"
        "    let _out = child.wait_with_output();\n"
        "}\n"
    ),
    "question_mark": (
        "use std::process::Command;\n"
        "fn run() -> std::io::Result<()> {\n"
        '    let child = Command::new("cat").spawn()?;\n'
        "    let _out = child.wait_with_output()?;\n"
        "    Ok(())\n"
        "}\n"
    ),
    "module_import": (
        "use std::process;\n"
        "fn run() {\n"
        '    let child = process::Command::new("cat").spawn().expect("spawn");\n'
        "    let _out = child.wait_with_output();\n"
        "}\n"
    ),
    "path_written_in_full": (
        "fn run() {\n"
        '    let child = std::process::Command::new("cat").spawn().unwrap();\n'
        "    let _out = child.wait_with_output();\n"
        "}\n"
    ),
    "no_binding_at_all": (
        "use std::process::Command;\n"
        "fn run() {\n"
        '    let _out = Command::new("cat").spawn().unwrap().wait_with_output();\n'
        "}\n"
    ),
}


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_unannotated_child_reaches_its_row(tmp_path: Path, shape: str) -> None:
    assert _wait_slots(tmp_path, _SHAPES[shape]) == {"std::process::Child"}


def test_annotated_child_still_reaches_its_row(tmp_path: Path) -> None:
    """Control: the form that reported before."""
    assert _wait_slots(tmp_path, (
        "use std::process::{Child, Command};\n"
        "fn run() {\n"
        '    let child: Child = Command::new("cat").spawn().unwrap();\n'
        "    let _out = child.wait_with_output();\n"
        "}\n"
    )) == {"std::process::Child"}


def test_a_repositorys_own_command_matches_no_row(tmp_path: Path) -> None:
    """Control: a ``Command`` no ``use`` binds to std is not std's, so its
    ``spawn`` is not typed ``Child`` from the std row."""
    assert _wait_slots(tmp_path, (
        "pub struct Command;\n"
        "impl Command {\n"
        "    pub fn new(_: &str) -> Command { Command }\n"
        "    pub fn spawn(&self) -> Result<Job, ()> { Ok(Job) }\n"
        "}\n"
        "pub struct Job;\n"
        "fn run() {\n"
        '    let child = Command::new("cat").spawn().unwrap();\n'
        "    let _out = child.wait_with_output();\n"
        "}\n"
    )) != {"std::process::Child"}


def test_rows_are_keyed_by_full_std_paths() -> None:
    """The key shape rust.yaml states and ``_rust_library_type`` reads: a full
    receiver path plus member, a full returned path. A bare-keyed row would
    sit beside the analysed rows the base class merges it with and type a
    repository's own ``Command``."""
    from hypergumbo_core.library_signatures import load_library_signatures

    rows = load_library_signatures("rust")
    assert rows["std::process::Command::spawn"] == "std::process::Child"
    for key, value in rows.items():
        assert key.startswith("std::") and key.count("::") >= 3, key
        assert value.startswith("std::") and "::" in value, value


def test_a_plain_copy_carries_no_path(tmp_path: Path) -> None:
    """Control: the library typing reads calls only. ``let f = c;`` after ``c``
    was given the module path of a free function (shape 3 reads
    ``crate::flags::config`` off ``crate::flags::config::args()``) must not
    hand ``f`` that path as a type: ``f.extend(..)`` stays a withheld generic
    method name, not a method of a module."""
    (tmp_path / "Cargo.toml").write_text(_CARGO)
    (tmp_path / "src" / "flags").mkdir(parents=True)
    (tmp_path / "src" / "flags" / "mod.rs").write_text("pub mod config;\n")
    (tmp_path / "src" / "flags" / "config.rs").write_text(
        "pub fn args() -> Vec<String> { Vec::new() }\n"
    )
    (tmp_path / "src" / "main.rs").write_text(
        "mod flags;\n"
        "fn run() {\n"
        "    let config_args = crate::flags::config::args();\n"
        "    let mut final_args = config_args;\n"
        "    final_args.extend(std::env::args().skip(1));\n"
        "    final_args.truncate(1);\n"
        "}\n"
    )
    result = analyze_rust(tmp_path)
    assert [
        e for e in result.edges
        if (e.meta or {}).get("callee_name") == "truncate"
    ], "reach: the method calls on final_args are in the graph"
    assert not [
        e for e in result.edges
        if (e.meta or {}).get("callee_name") in ("extend", "truncate")
        and e.dst_ref is not None and e.dst_ref.module_path == "crate::flags::config"
    ]


def test_only_a_chain_of_rows_types_a_binding() -> None:
    """The fourth shape of ``_extract_qualified_var_type_paths``, read
    directly: a chain rooted at a literal (``"cat".trim().len()``) and a plain
    copy bind nothing; the std producer chain binds ``Child``."""
    import tree_sitter
    import tree_sitter_rust

    from hypergumbo_lang_mainstream.rust import _extract_qualified_var_type_paths

    src = (
        b"pub fn a() {\n"
        b"    let n = \"cat\".trim().len();\n"
        b"    let child = Command::new(\"x\").spawn().unwrap();\n"
        b"    let p = child;\n"
        b"}\n"
    )
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_rust.language()))
    root = parser.parse(src).root_node
    fn = next(c for c in root.children if c.type == "function_item")
    paths = _extract_qualified_var_type_paths(
        root, src, {"Command": "std::process::Command"},
    )
    assert paths.at(fn) == {"child": "std::process::Child"}
