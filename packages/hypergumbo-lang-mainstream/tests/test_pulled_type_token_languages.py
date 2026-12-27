# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every language listed as carrying a type token has the test that shows it.

``library_signatures.TOKEN_CARRYING_LANGUAGES`` is a claim per language: its
analyzer carries a hidden type's token from a signature row to the node id.
The claim is made by a test through the real pipeline, one file per language
in this directory. A language added to the list without its file fails here.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.library_signatures import TOKEN_CARRYING_LANGUAGES

#: Python's file came first and has its own name.
_FILES = {"python": "test_pulled_type_name_reaches_no_node.py"}


def test_each_listed_language_has_its_file() -> None:
    here = Path(__file__).parent
    missing = sorted(
        language for language in TOKEN_CARRYING_LANGUAGES
        if not (here / _FILES.get(language, f"test_pulled_type_token_{language}.py")).is_file()
    )
    assert missing == []
    assert len(TOKEN_CARRYING_LANGUAGES) == 8


def test_each_file_is_of_a_listed_language() -> None:
    here = Path(__file__).parent
    found = {
        path.stem.removeprefix("test_pulled_type_token_")
        for path in here.glob("test_pulled_type_token_*.py")
    } - {"languages"}
    assert found == set(TOKEN_CARRYING_LANGUAGES) - set(_FILES)
