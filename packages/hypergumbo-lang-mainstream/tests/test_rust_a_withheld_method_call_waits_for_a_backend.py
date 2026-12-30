# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
"""A Rust method call the analyzer can say nothing about is written as a
stub that waits for a type backend.

A generic name (``flush``, ``map``, ``unwrap``: the suppressed names) on a
receiver of no known type, or of a library's type, gives the syntax
analyzer nothing to state, and it used to write no edge. A type backend
knows the receiver, and its answer reaches the map by completing a stub
written at the callee's token; a call with no stub had nothing to
complete. So the call is written, marked ``awaits_backend``, and the
pipeline removes every such stub no backend named: with no backend the map
is what it was.

Here: what the analyzer writes, and that a map made with no backend holds
none of it. The completion itself is the merge pass's
(``test_a_call_takes_its_module_from_the_site_table.py``) and is shown on a
recorded index in the rust-analyzer package's tests.
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.rust import analyze_rust

CARGO = '[package]\nname = "a"\nversion = "0.1.0"\nedition = "2021"\n'

MAIN = """\
use std::io::{self, Write};

pub struct Sink;

impl Sink {
    pub fn frob(&self) {}
}

fn run(local: Sink, text: &str) {
    let mut out = io::stdout();
    out.write_all(b"x").unwrap();
    out.flush();
    text.to_string();
    local.frob();
    let v = Vec::new();
    let n: u32 = parse();
}

fn main() {}
"""


def _crate(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "Cargo.toml").write_text(CARGO)
    (tmp_path / "src" / "main.rs").write_text(MAIN)
    return tmp_path


def _calls(tmp_path: Path) -> dict[str, Edge]:
    """callee name -> its one call edge from ``run``."""
    result = analyze_rust(_crate(tmp_path))
    found: dict[str, Edge] = {}
    for edge in result.edges:
        if edge.edge_type == "calls" and ":run:" in edge.src:
            name = edge.dst.split(":")[-2].split(".")[-1]
            assert name not in found, name
            found[name] = edge
    return found


def test_a_generic_name_on_an_untyped_receiver_is_a_stub_that_waits(tmp_path: Path) -> None:
    calls = _calls(tmp_path)
    flush = calls["flush"]
    assert flush.dst == "rust:external:0-0:flush:unresolved"
    assert flush.meta is not None and flush.meta["awaits_backend"] is True
    assert flush.meta["call_construct"] == "method"
    assert flush.meta["callee_token"] == [12, 8], "where a backend's index is asked"
    assert calls["unwrap"].meta is not None and calls["unwrap"].meta["awaits_backend"] is True


def test_so_is_one_on_a_receiver_of_a_library_s_type(tmp_path: Path) -> None:
    """``text.to_string()`` on a ``&str``: the type is the library's."""
    to_string = _calls(tmp_path)["to_string"]
    assert to_string.meta is not None and to_string.meta["awaits_backend"] is True
    assert to_string.dst == "rust:external:0-0:to_string:unresolved"


def test_a_call_the_analyzer_does_state_does_not_wait(tmp_path: Path) -> None:
    """Controls: a name that is not generic, on the same untyped receiver;
    a method of a type the crate declares."""
    calls = _calls(tmp_path)
    for name in ("write_all", "frob", "stdout"):
        assert "awaits_backend" not in (calls[name].meta or {}), name


def test_a_withheld_call_that_is_no_method_call_is_still_withheld(tmp_path: Path) -> None:
    """Controls: ``Vec::new()`` and a bare ``parse()`` are not written."""
    calls = _calls(tmp_path)
    assert "new" not in calls and "Vec::new" not in calls
    assert "parse" not in calls


def test_a_map_made_with_no_backend_holds_none_of_them(tmp_path: Path) -> None:
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=_crate(tmp_path / "crate"), out_path=out,
                     include_sketch_precomputed=False, progress=False)
    data = json.loads(out.read_text())
    edges = data["edges"] + data.get("superseded_stubs", {}).get("edges", [])
    assert not [e for e in edges if (e.get("meta") or {}).get("awaits_backend")]
    names = {e["dst"].split(":")[-2] for e in data["edges"] if e["type"] == "calls"}
    assert "write_all" in names, "reach: the calls the analyzer states are there"
    assert not names & {"flush", "unwrap", "to_string"}


SAME_LINE = """\
pub struct Term;

pub fn without(bytes: &[u8], term: Term) -> usize {
    let n = bytes.len() + term.len();
    n
}
"""


def test_a_waiting_stub_never_stands_where_a_stated_one_does(tmp_path: Path) -> None:
    """``bytes.len() + term.len()``: two calls of one name on one line have
    one edge id. ``term`` is typed by the crate's own ``Term``, so its call
    is stated; ``bytes.len()`` would only wait. Written first, the waiting
    stub would be the one of the two the pipeline keeps, and with no backend
    the stated call would be gone with it (seen on ripgrep,
    ``crates/searcher/src/lines.rs``)."""
    (tmp_path / "src").mkdir()
    (tmp_path / "Cargo.toml").write_text(CARGO)
    (tmp_path / "src" / "lib.rs").write_text(SAME_LINE)
    lens = [e for e in analyze_rust(tmp_path).edges
            if e.edge_type == "calls" and e.dst.endswith(":len:unresolved")]
    assert [(e.meta or {}).get("receiver_type_hint") for e in lens] == ["Term"]
    assert "awaits_backend" not in (lens[0].meta or {})

    out = tmp_path / "map.json"
    run_behavior_map(repo_root=tmp_path, out_path=out, include_sketch_precomputed=False,
                     progress=False)
    in_the_map = [e for e in json.loads(out.read_text())["edges"]
                  if e["type"] == "calls" and e["dst"].split(":")[-2] == "len"]
    assert [(e.get("meta") or {}).get("receiver_type_hint") for e in in_the_map] == ["Term"]
