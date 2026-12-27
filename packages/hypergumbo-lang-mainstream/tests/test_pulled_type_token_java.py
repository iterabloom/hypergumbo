# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Java analyzer carries a hidden type as its token from the row to the node id.

Java takes a type as a module only through an import or a dotted path; a token
has neither, and names itself.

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
    language='java',
    key='com.zz.Lib.open',
    type_name='com.zz.ZQM7XHandle',
    method='send',
    vouched_module='com.zz.ZQM7XHandle',
    files={
        'App.java': (
            'import com.zz.Lib;\n'
            '\n'
            'class App {\n'
            '  void run() {\n'
            '    var h = Lib.open();\n'
            '    h.send();\n'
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
