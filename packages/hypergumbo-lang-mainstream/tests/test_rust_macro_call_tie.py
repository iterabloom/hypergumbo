# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rust: a call inside a macro whose name several files declare is an unresolved edge (WI-gizon).

Calls inside a macro's token tree are found by name. The registry used to
keep the declaration registered last and the call bound to it (on diesel a
test's ``.exists()`` reached a type alias named ``exists``); the shared
lookup now refuses the tie, and the call is kept as an unresolved edge rather
than dropped, which every consumer would read as no call.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.rust import analyze_rust

_HELPER = "pub fn helper() -> i32 {{\n    {n}\n}}\n"


def test_a_macro_call_two_files_answer_is_kept_unresolved(tmp_path: Path) -> None:
    (tmp_path / "a.rs").write_text(_HELPER.format(n=1))
    (tmp_path / "b.rs").write_text(_HELPER.format(n=2))
    (tmp_path / "main.rs").write_text('fn run() {\n    println!("{}", helper());\n}\n')
    result = analyze_rust(tmp_path)
    run = [s for s in result.symbols if s.name == "run"]
    assert run, "reach: the caller has a symbol"
    calls = [e for e in result.edges if e.src == run[0].id and e.edge_type == "calls"
             and "helper" in e.dst]
    assert len(calls) == 1
    assert calls[0].is_resolved is False and calls[0].resolved_by is None


def test_a_macro_call_one_file_answers_binds(tmp_path: Path) -> None:
    (tmp_path / "a.rs").write_text(_HELPER.format(n=1))
    (tmp_path / "main.rs").write_text('fn run() {\n    println!("{}", helper());\n}\n')
    result = analyze_rust(tmp_path)
    helper = [s for s in result.symbols if s.name == "helper"]
    assert [e for e in result.edges if e.edge_type == "calls" and e.dst == helper[0].id]
