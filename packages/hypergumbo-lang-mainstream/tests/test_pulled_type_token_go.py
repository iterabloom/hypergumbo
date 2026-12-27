# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Go analyzer carries a hidden type as its token from the row to the node id.

Go maps a type's package name to the import it names; a token has no package,
and is a library type as it stands.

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
    language='go',
    key='zzlib.Open',
    type_name='zzlib.ZQM7XHandle',
    method='Send',
    vouched_module='example.com/zzlib.ZQM7XHandle',
    files={
        'go.mod': (
            'module example.com/app\n'
            '\n'
            'go 1.21\n'
        ),
        'main.go': (
            'package main\n'
            '\n'
            'import "example.com/zzlib"\n'
            '\n'
            'func run() {\n'
            '\th := zzlib.Open()\n'
            '\th.Send()\n'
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
