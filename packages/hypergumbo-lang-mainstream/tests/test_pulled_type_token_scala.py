# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Scala analyzer carries a hidden type as its token from the row to the node id.

Scala reads java's rows, so the row file here names java: the names are
replaced before Scala's analyzer sees them, and a token names itself as a
module.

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
    language='scala',
    key='com.zz.Lib.open',
    type_name='com.zz.ZQM7XHandle',
    method='send',
    vouched_module='com.zz.ZQM7XHandle',
    rows_language='java',
    files={
        'App.scala': (
            'import com.zz.Lib\n'
            '\n'
            'object App {\n'
            '  def run(): Unit = {\n'
            '    val h = Lib.open()\n'
            '    h.send()\n'
            '  }\n'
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
