# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Swift analyzer carries a hidden type as its token from the row to the node id.

Swift writes a type's bare name into the module slot, so a token passes as any
name does.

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
    language='swift',
    key='ZZLib.open',
    type_name='ZQM7XHandle',
    method='send',
    vouched_module='ZQM7XHandle',
    files={
        'main.swift': (
            'func run() {\n'
            '    let h = ZZLib.open()\n'
            '    h.send()\n'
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
