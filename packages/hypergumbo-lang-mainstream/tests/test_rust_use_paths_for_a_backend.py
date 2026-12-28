# SPDX-License-Identifier: AGPL-3.0-or-later
"""``rust_scip.rust_use_paths``: the use table of one Rust file as the syntax
analyzer reads it, for a type backend that writes a library type's path.

rust-analyzer's index names a library type by where it is DECLARED
(``std::collections::hash::map::HashMap``); code and the catalogue write the
path a ``use`` names (``std::collections::HashMap``). The backend asks this
function for the file's own spelling, and for the modules the file imports
whole (``use std::io::prelude::*`` binds ``Write`` without writing it).
"""
from __future__ import annotations

import pytest

from hypergumbo_lang_mainstream import rust_scip
from hypergumbo_lang_mainstream.rust_scip import rust_use_paths


def test_each_name_a_use_binds_maps_to_the_path_it_names() -> None:
    table, globs = rust_use_paths(
        b"use std::collections::HashMap;\n"
        b"use std::io::{self, Read, Write as W};\n"
        b"fn main() {}\n")
    assert table["HashMap"] == "std::collections::HashMap"
    assert table["Read"] == "std::io::Read"
    assert table["W"] == "std::io::Write"
    assert table["io"] == "std::io"
    assert globs == ()


def test_a_glob_import_is_reported_by_its_module() -> None:
    table, globs = rust_use_paths(
        b"use std::io::prelude::*;\nuse std::fmt::Debug;\nfn main() {}\n")
    assert globs == ("std::io::prelude",)
    assert table == {"Debug": "std::fmt::Debug"}


def test_a_file_with_no_use_has_neither() -> None:
    assert rust_use_paths(b"fn main() {}\n") == ({}, ())


def test_without_the_grammar_both_are_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backend then names a library type by the prelude or not at all."""
    monkeypatch.setattr(rust_scip, "_parse_rust_source", lambda source: None)
    assert rust_use_paths(b"use std::fmt::Debug;\n") == ({}, ())
