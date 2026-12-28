# SPDX-License-Identifier: AGPL-3.0-or-later
"""The end of what a backend's tool printed, in the form a warning carries.

A type backend runs another program (rust-analyzer, scip-python,
scip-typescript, scip-go) and captures what it prints. When the program fails, the
last lines it printed can hold the cause as the program itself states it: a
missing ``tsconfig.json``, a Python version it cannot find. A
warning that says only "exited 1" leaves the user to run the program again
by hand to learn why.

So the warning carries the END of the captured output, and only the end:
``TAIL_BYTES`` bytes, enough for the closing error lines and short enough
that a two-hundred-line trace does not fill a terminal. It is cut by bytes
before decoding, and decoded with replacement, so output that is not UTF-8,
or a cut that lands inside a character, cannot raise in the code that is
reporting a failure.

scip-go is the exception: when it exits non-zero and printed an ``error:`` or
``panic:`` line, its backend puts the first such line in the message and
passes no output here, since a panic's last lines are its stack trace.

The text comes from a program that read the analysed repository, so it can
hold the repository's own words (a file name, a line of source in an error).
It goes where the backends' other diagnostics go, the warning and the run's
log lines; a pass's ``skip_reason`` keeps the bare message.

scip-java is not a caller: its failure is a build's, and it reports the
build's last LINES (its own ``_tail``), which is the unit a build log reads
in.
"""
from __future__ import annotations

#: How much of the end of a tool's output a warning carries, in bytes.
TAIL_BYTES = 512


def output_tail(output: bytes, limit: int = TAIL_BYTES) -> str:
    """The last ``limit`` bytes of ``output`` as text, trailing whitespace removed."""
    if not output:
        return ""
    return output[-limit:].decode("utf-8", errors="replace").rstrip()


def with_output_tail(message: str, output: bytes) -> str:
    """``message``, followed by the end of ``output`` when there is any."""
    tail = output_tail(output)
    return f"{message} | stderr-tail: {tail}" if tail else message
