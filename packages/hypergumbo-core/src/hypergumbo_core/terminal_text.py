# SPDX-License-Identifier: AGPL-3.0-or-later
"""Text the analysed repository wrote, made visible before it reaches a terminal.

hypergumbo prints text it did not write: git's error output for a
repository, which quotes that repository's configuration and ref names, and
file paths and tag names read out of its history. Any of those can hold
control characters. Printed raw, an escape sequence (``ESC [ 2 K``, a
cursor move, an OSC 8 hyperlink, a title change) acts on the user's
terminal instead of being read, and can rewrite what the user sees beside
it; a carriage return or a newline inside a path can forge a line of the
report.

:func:`visible` is the one function such text goes through on its way to
the terminal. It replaces each control character with its code written
out (``\\x1b`` for ESC, ``\\x0d`` for a carriage return, ``\\u202e`` for a
right-to-left override), so the text is still readable and the replacement
says what was there. Replaced: the C0 controls and DEL, the C1
controls (``U+0080`` to ``U+009F``, which some terminals act on), and the
bidirectional formatting characters (``U+202A`` to ``U+202E``,
``U+2066`` to ``U+2069``), which reorder what a reader sees without changing
the bytes. Everything else passes, a backslash included, so making text
visible twice changes nothing more. ``keep_newlines`` keeps ``\\n`` as a line
break, for text that is several lines by nature (git's error output); a
single value (a path, a name) keeps none.

The callers are ``hypergumbo jank``'s error line and its text report, the
line saying why git did not answer for a work tree
(``discovery.vcs_unanswered``), and the sentence saying a tool was not run
because the only copy found is the repository's
(``tool_path.found_only_inside``). Other commands print repository paths
and names too; they are not routed here yet.
"""
from __future__ import annotations

_BIDI = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))


def _shown(ch: str) -> str:
    code = ord(ch)
    if code < 0x20 or 0x7F <= code <= 0x9F or ch in _BIDI:
        return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"
    return ch


def visible(text: str, *, keep_newlines: bool = False) -> str:
    """``text`` with every control and bidirectional formatting character escaped."""
    if keep_newlines:
        return "\n".join(visible(line) for line in text.split("\n"))
    return "".join(_shown(ch) for ch in text)
