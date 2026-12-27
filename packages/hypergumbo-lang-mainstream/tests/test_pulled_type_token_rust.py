# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Rust analyzer carries a hidden type as its token from the row to the node id.

Rust writes a library type into the module slot only as a ``::`` path; a token
has none, and is the path. The row's owner is a type hypergumbo ships rows for
(``std::process::Command``), so only the result is hidden.

What is checked, and why through a survey: ``_pulled_type_token``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from _pulled_type_token import (
    Case,
    check_the_name_is_back_once_the_reader_vouched,
    check_the_token_types_the_receiver_and_the_name_is_nowhere,
)

CASE = Case(
    language='rust',
    key='std::process::Command::zzopen',
    type_name='zzlib::ZQM7XHandle',
    method='send',
    vouched_module='zzlib::ZQM7XHandle',
    files={
        'Cargo.toml': (
            '[package]\n'
            'name = "app"\n'
            'version = "0.1.0"\n'
            'edition = "2021"\n'
        ),
        'src/main.rs': (
            'use std::process::Command;\n'
            '\n'
            'fn run() {\n'
            '    let h = Command::new("x").zzopen().unwrap();\n'
            '    h.send();\n'
            '}\n'
        ),
    },
)


def test_the_token_types_the_receiver_and_the_name_is_nowhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_the_token_types_the_receiver_and_the_name_is_nowhere(CASE, tmp_path, monkeypatch)


def test_the_name_is_back_once_the_reader_vouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_the_name_is_back_once_the_reader_vouched(CASE, tmp_path, monkeypatch)
