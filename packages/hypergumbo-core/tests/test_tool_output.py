# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/tool_output.py
"""The end of a backend tool's output, as a warning carries it."""
from __future__ import annotations

from hypergumbo_core.tool_output import TAIL_BYTES, output_tail, with_output_tail


def test_short_output_is_carried_whole_without_its_trailing_newlines() -> None:
    assert output_tail(b"error: no tsconfig.json\n\n") == "error: no tsconfig.json"


def test_long_output_keeps_only_its_end() -> None:
    printed = b"first line\n" + b"x" * 2000 + b"\nthe cause"
    tail = output_tail(printed)
    assert tail.endswith("the cause") and "first line" not in tail
    assert len(tail.encode()) == TAIL_BYTES


def test_the_limit_can_be_given() -> None:
    assert output_tail(b"abcdef", limit=3) == "def"


def test_no_output_is_an_empty_tail() -> None:
    assert output_tail(b"") == ""


def test_bytes_that_are_not_utf8_do_not_raise() -> None:
    assert output_tail(b"bad \xff byte") == "bad \ufffd byte"
    # a cut that lands inside a character: the two-byte character loses its first byte
    assert output_tail("é".encode() + b"nd", limit=3) == "\ufffdnd"


def test_a_message_gains_the_tail_only_when_something_was_printed() -> None:
    assert with_output_tail("exited 1", b"boom\n") == "exited 1 | stderr-tail: boom"
    assert with_output_tail("exited 1", b"") == "exited 1"
    assert with_output_tail("exited 1", b"\n\n") == "exited 1"
