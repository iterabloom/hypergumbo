# SPDX-License-Identifier: AGPL-3.0-or-later
"""A tokenizer shared by the hand-written interface-definition parsers.

IPDL, WebIDL and XPIDL (Gecko's three interface languages) have no grammar in
the installed tree-sitter language pack, and all three have the lexical form of
a small C: identifiers, punctuation, ``"..."`` strings, ``//`` and ``/* */``
comments. Their parsers (:mod:`.ipdl` and its siblings) read the token list
this module returns, so comments, strings and preprocessor lines are handled
once.

How It Works
------------
:func:`tokenize` scans with one regular expression. Comments and preprocessor
lines (``#ifdef XP_WIN``, with ``\\``-continued lines) yield no token. A
string with no closing quote is one token to the end of its line, so the scan
reads each character once: were the quote required, every escaped ``\\"``
in it would start a new failing scan of the rest of the line. The text
of BOTH branches of a conditional is kept: which one a build takes is not known
here, and a declaration under ``#if defined(XP_WIN)`` is still a declaration a
reader looks for. (None of the three languages writes ``#`` anywhere else.)
Every token carries its line and columns, so a symbol's span
is the text the author wrote.

:class:`TokenReader` is the cursor the recursive-descent parsers share: a
``take`` / ``expect`` pair, the bracketed groups, and :meth:`TokenReader.skip_statement`,
the error recovery. A parser that meets a statement it does not know skips to
the statement's ``;`` (or over its ``{...}``) and goes on, so one unknown
construct costs one declaration, not the file.
"""
from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import NamedTuple, Optional, TypeVar

from hypergumbo_core.analyze.base import skipping_failed_file
from hypergumbo_core.ir import AnalysisRun
from hypergumbo_core.paths import to_relative_path

_In = TypeVar("_In")
_Out = TypeVar("_Out")

_TOKEN = re.compile(
    r"""
      (?P<skip>\s+|//[^\n]*|/\*.*?(?:\*/|\Z)|\#(?:[^\n\\]|\\.)*)
    | (?P<token>"(?:[^"\\\n]|\\.)*"?|[A-Za-z_]\w*|-?\d[\w.]*|::|\.\.\.|.)
    """,
    re.VERBOSE | re.DOTALL,
)
_WORD = re.compile(r"[A-Za-z_]\w*")
_CLOSERS = {"(": ")", "[": "]", "{": "}", "<": ">"}


class Token(NamedTuple):
    """One token: its text, 1-based line, start column and end column."""

    text: str
    line: int
    col: int
    end_col: int

    @property
    def is_word(self) -> bool:
        """An identifier or a keyword."""
        return _WORD.fullmatch(self.text) is not None


def tokenize(source: str) -> list[Token]:
    """The tokens of ``source``; comments and preprocessor lines left out."""
    tokens: list[Token] = []
    line, line_start = 1, 0
    for match in _TOKEN.finditer(source):
        text = match.group()
        if match.lastgroup == "token":
            col = match.start() - line_start
            tokens.append(Token(text, line, col, col + len(text)))
        newlines = text.count("\n")
        if newlines:
            line += newlines
            line_start = match.start() + text.rindex("\n") + 1
    return tokens


def joined(tokens: list[Token]) -> str:
    """Tokens as one written form: ``Endpoint<PFoo>``, ``unsigned long``.

    A space is put only between two words, which is where the languages need
    one, so one type has one spelling however the author spaced it.
    """
    out = ""
    for token in tokens:
        if out and token.is_word and (out[-1].isalnum() or out[-1] == "_"):
            out += " "
        out += token.text
    return out


def split_at_commas(tokens: list[Token]) -> list[list[Token]]:
    """The comma-separated parts of ``tokens``, commas inside brackets kept."""
    parts: list[list[Token]] = [[]]
    depth = 0
    for token in tokens:
        if token.text in _CLOSERS:
            depth += 1
        elif token.text in _CLOSERS.values():
            depth -= 1
        if token.text == "," and depth == 0:
            parts.append([])
        else:
            parts[-1].append(token)
    return [part for part in parts if part]


def included_file(
    rel_path: str, target: str, by_name: dict[str, list[str]],
) -> Optional[str]:
    """The path of the file ``rel_path`` includes by the base name ``target``.

    The include path is the build's. The file beside the including one, else
    the only file of that name (``by_name``: base name to paths), else ``None``.
    """
    paths = by_name.get(target, [])
    beside = posixpath.join(posixpath.dirname(rel_path), target)
    if beside in paths:
        return beside
    return paths[0] if len(paths) == 1 else None


def each_file(
    run: AnalysisRun, files: Mapping[str, _In], step: Callable[[str, _In], _Out],
) -> dict[str, _Out]:
    """``step(path, value)`` of every file, by path. A file it raises on is left
    out and recorded as failed (``limits.failed_files``, the shared
    ``skipping_failed_file`` guard): text no parser foresaw costs its own file
    and not the language."""
    done: dict[str, _Out] = {}
    for path, value in files.items():
        with skipping_failed_file(run, path, "file") as failure:
            done[path] = step(path, value)
        if failure.failed:
            run.files_skipped += 1
    return done


def read_files(run: AnalysisRun, paths: Iterable[Path], repo_root: Path) -> dict[str, str]:
    """Repository-relative path to text, of every file that can be read."""
    return each_file(
        run, {to_relative_path(path, repo_root): path for path in paths},
        lambda _rel, path: path.read_text(encoding="utf-8", errors="replace"),
    )


class TokenReader:
    """A cursor over a token list; reading past the end yields ``None`` / ``""``."""

    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.at = 0

    @property
    def more(self) -> bool:
        """Is a token left?"""
        return self.at < len(self.tokens)

    def peek(self, ahead: int = 0) -> str:
        """The text of the token ``ahead`` of the cursor, ``""`` past the end."""
        index = self.at + ahead
        return self.tokens[index].text if index < len(self.tokens) else ""

    def next(self) -> Token:
        """The token under the cursor, which moves past it."""
        token = self.tokens[self.at]
        self.at += 1
        return token

    def take(self, text: str) -> bool:
        """Move past ``text`` when the cursor is on it."""
        if self.peek() != text:
            return False
        self.at += 1
        return True

    def word(self) -> Optional[Token]:
        """The identifier under the cursor, or ``None`` (and no move)."""
        if self.more and self.tokens[self.at].is_word:
            return self.next()
        return None

    def qualified_name(self) -> str:
        """``A::B::C`` at the cursor (``""`` when there is none)."""
        parts = ["::"] if self.take("::") else []
        while (token := self.word()) is not None:
            parts.append(token.text)
            if not self.take("::"):
                break
            parts.append("::")
        return "".join(parts)

    def group(self) -> list[Token]:
        """The tokens inside the bracket pair at the cursor, which moves past it.

        The opening bracket is the token under the cursor. An unclosed group
        runs to the end of the file.
        """
        opener = self.next().text
        closer = _CLOSERS[opener]
        start, depth = self.at, 1
        while self.more:
            text = self.next().text
            if text == opener:
                depth += 1
            elif text == closer:
                depth -= 1
                if depth == 0:
                    return self.tokens[start:self.at - 1]
        return self.tokens[start:]

    def until(self, *stops: str) -> list[Token]:
        """The tokens up to the first of ``stops`` outside brackets (not moved
        past); to the end of the file when there is none."""
        start = self.at
        while self.more and self.peek() not in stops:
            if self.peek() in ("(", "[", "{"):
                self.group()
            else:
                self.at += 1
        return self.tokens[start:self.at]

    def skip_statement(self) -> None:
        """Move past one statement: to its ``;``, or over its ``{...}`` and an
        optional ``;`` after it. A stray ``}`` is stepped over."""
        self.until(";", "{", "}")
        if self.peek() == "{":
            self.group()
            self.take(";")
        elif self.more:
            self.at += 1

    @property
    def last(self) -> Token:
        """The token just read."""
        return self.tokens[self.at - 1]
