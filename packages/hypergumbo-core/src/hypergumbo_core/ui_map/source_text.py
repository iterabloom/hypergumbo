# SPDX-License-Identifier: AGPL-3.0-or-later
"""Line-level readers for Elixir, HEEx and hook JS, as ``ui_map`` needs them.

These are small, literal readers, not parsers. ``ui_map`` needs a handful of
facts that no tree-sitter grammar here exposes in one place: the attributes
of an HTML tag inside a ``~H`` sigil, the arguments of a ``JS.push`` call
written in a template expression, the head of one ``handle_event`` clause,
and the ``case`` arms of its body. Each is local to a few lines and literal
in the source, so they are read here with bracket matching that skips
strings, and every caller states how it found what it reports (the map's
``how_found``), so a reader of the map can tell a literal from an inference.

What these readers do not do: evaluate code, follow variables, or expand
macros. An event name held in a variable is reported as not found, never
guessed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_OPEN_TO_CLOSE = {"(": ")", "[": "]", "{": "}"}


def matching_close(text: str, open_idx: int) -> int:
    """Index of the bracket that closes ``text[open_idx]``, or -1.

    Skips double- and single-quoted strings (with backslash escapes) and
    ``#``-to-end-of-line comments only when the ``#`` is not inside a
    string or an interpolation brace.
    """
    stack = [_OPEN_TO_CLOSE[text[open_idx]]]
    i = open_idx + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'":
            i = _skip_string(text, i)
            continue
        if ch in _OPEN_TO_CLOSE:
            stack.append(_OPEN_TO_CLOSE[ch])
        elif ch in ")]}":
            if ch != stack[-1]:
                return -1
            stack.pop()
            if not stack:
                return i
        i += 1
    return -1


def _skip_string(text: str, i: int) -> int:
    """Index just past the string literal that starts at ``text[i]``."""
    quote = text[i]
    if text.startswith(quote * 3, i):
        end = text.find(quote * 3, i + 3)
        return len(text) if end < 0 else end + 3
    j = i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == quote:
            return j + 1
        if text[j] == "\n" and quote == "'":
            # A lone apostrophe in prose ("don't") is not a string.
            return i + 1
        j += 1
    return len(text)


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split ``text`` on ``sep`` outside brackets and strings."""
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in "\"'":
            i = _skip_string(text, i)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
        i += 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


class SourceText:
    """One file's text with offset ↔ line conversion."""

    def __init__(self, rel_path: str, text: str) -> None:
        self.rel_path = rel_path
        self.text = text
        self.lines = text.split("\n")
        self._starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self._starts.append(i + 1)

    def line_of(self, offset: int) -> int:
        lo, hi = 0, len(self._starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def offset_of(self, line: int) -> int:
        return self._starts[min(max(line, 1), len(self._starts)) - 1]

    def line_text(self, line: int) -> str:
        if 1 <= line <= len(self.lines):
            return self.lines[line - 1]
        return ""

    def span_text(self, start_line: int, end_line: int) -> str:
        return "\n".join(self.lines[start_line - 1:end_line])


# --- HTML tags in templates ---------------------------------------------------

@dataclass
class Tag:
    """The opening tag that holds an attribute."""

    name: str
    start: int  # offset of "<"
    end: int  # offset of ">" (or end of text)
    attrs: dict[str, str] = field(default_factory=dict)  # name -> raw value


_ATTR = re.compile(r"([:@\w-][\w:.@-]*)\s*=\s*")
_TAG_NAME = re.compile(r"<([.:\w-]+)")


def enclosing_tag(text: str, offset: int) -> Tag | None:
    """The opening tag around ``offset``, with its attributes, or None."""
    lt = offset
    depth = 0
    while lt >= 0:
        ch = text[lt]
        if ch == "}":
            depth += 1
        elif ch == "{":
            depth -= 1
        elif ch == "<" and depth <= 0 and not text.startswith("<%", lt):
            break
        lt -= 1
    if lt < 0:
        return None
    m = _TAG_NAME.match(text, lt)
    if not m:
        return None
    attrs: dict[str, str] = {}
    i = m.end()
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == ">":
            break
        if ch == "/" and text.startswith("/>", i):
            break
        am = _ATTR.match(text, i)
        if am:
            name = am.group(1)
            j = am.end()
            if j < n and text[j] == '"':
                close = text.find('"', j + 1)
                close = n if close < 0 else close
                attrs[name] = text[j:close + 1]
                i = close + 1
                continue
            if j < n and text[j] == "{":
                close = matching_close(text, j)
                close = n if close < 0 else close
                attrs[name] = text[j:close + 1]
                i = close + 1
                continue
            i = j
            continue
        if ch == "{":
            close = matching_close(text, i)
            i = n if close < 0 else close + 1
            continue
        i += 1
    return Tag(name=m.group(1), start=lt, end=i, attrs=attrs)


def literal_string(raw: str) -> str | None:
    """``"x"`` → ``x``; ``{"x"}`` → ``x``; anything else → None."""
    raw = raw.strip()
    if raw.startswith("{") and raw.endswith("}"):
        raw = raw[1:-1].strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"' and '"' not in raw[1:-1] and "#{" not in raw:
        return raw[1:-1]
    return None


# --- JS commands ---------------------------------------------------------------

@dataclass
class JsPush:
    """One ``JS.push("event", opts)`` call."""

    event: str
    target: str | None  # "@myself", "#id", other expression text, or None
    value_keys: list[str]
    offset: int


_JS_PUSH_START = re.compile(r"\bJS\.push\s*\(")
_JS_NAV = re.compile(r"\bJS\.(patch|navigate)\s*\(")
_CALL = re.compile(r"(?<![.\w:@])([a-z_][\w]*[?!]?)\s*\(")
_NOT_HELPERS = frozenset({
    "fn", "if", "unless", "case", "cond", "for", "with", "do", "end", "and", "or",
    "not", "when", "in", "to_string", "is_nil", "assigns", "raw", "length",
})


def js_pushes(expr: str) -> list[JsPush]:
    """Every literal-named ``JS.push`` call in a template expression."""
    out: list[JsPush] = []
    for m in _JS_PUSH_START.finditer(expr):
        open_idx = m.end() - 1
        close = matching_close(expr, open_idx)
        inner = expr[open_idx + 1: close if close >= 0 else len(expr)]
        args = split_top_level(inner)
        if not args:
            continue
        event = literal_string(args[0])
        if event is None:
            continue
        target = None
        value_keys: list[str] = []
        for opt in args[1:]:
            key, _, val = opt.partition(":")
            key = key.strip()
            val = val.strip()
            if key == "target":
                lit = literal_string(val)
                target = lit if lit is not None else val
            elif key == "value":
                value_keys = map_literal_keys(val)
        out.append(JsPush(event, target, value_keys, m.start()))
    return out


def js_navigations(expr: str) -> list[str]:
    """``patch`` / ``navigate`` for each ``JS.patch`` / ``JS.navigate``."""
    return [m.group(1) for m in _JS_NAV.finditer(expr)]


def called_helpers(expr: str) -> list[str]:
    """Local function names an expression calls (``js_play_pause(...)``)."""
    names: list[str] = []
    for m in _CALL.finditer(expr):
        name = m.group(1)
        if name not in _NOT_HELPERS and name not in names:
            names.append(name)
    return names


_MAP_KEY = re.compile(r"(?:\"([^\"]+)\"\s*=>|(?<![\w:])(\w+):(?!:))")


def map_literal_keys(expr: str) -> list[str]:
    """Top-level keys of a ``%{...}`` literal: ``"k" => v`` and ``k: v``."""
    expr = expr.strip()
    if not expr.startswith("%{"):
        return []
    close = matching_close(expr, 1)
    inner = expr[2:close if close >= 0 else len(expr)]
    keys: list[str] = []
    for part in split_top_level(inner):
        m = _MAP_KEY.match(part.strip())
        if m:
            keys.append(m.group(1) or m.group(2))
    return keys


def map_literal_entries(expr: str) -> dict[str, str]:
    """Top-level ``"k" => v`` / ``k: v`` entries of a ``%{...}`` pattern, raw."""
    expr = expr.strip()
    if not expr.startswith("%{"):
        return {}
    close = matching_close(expr, 1)
    inner = expr[2:close if close >= 0 else len(expr)]
    entries: dict[str, str] = {}
    for part in split_top_level(inner):
        part = part.strip()
        m = _MAP_KEY.match(part)
        if m:
            entries[m.group(1) or m.group(2)] = part[m.end():].strip()
    return entries


_LITERAL_LIST = re.compile(r"^\[\s*(\"[^\"]*\"\s*(?:,\s*\"[^\"]*\"\s*)*)?\]$")


def literal_value(raw: str) -> str | list[str] | None:
    """A pattern value that is a literal string or list of strings, else None."""
    raw = raw.strip()
    s = literal_string(raw)
    if s is not None and not raw.startswith("{"):
        return s
    if _LITERAL_LIST.match(raw):
        return [p.strip()[1:-1] for p in split_top_level(raw[1:-1]) if p.strip()]
    return None


# --- Elixir functions -----------------------------------------------------------

_DEF = re.compile(r"^(\s*)(defp?|defmacrop?)\s+([a-z_][\w]*[?!]?)\b", re.MULTILINE)


@dataclass
class FunctionClause:
    """One ``def``/``defp`` clause: name, lines, and its head's arguments."""

    name: str
    private: bool
    start_line: int
    end_line: int
    indent: int
    args: list[str]
    guard: str | None
    head_end_line: int


def function_clauses(src: SourceText, limit_end: dict[int, int] | None = None) -> list[FunctionClause]:
    """Every ``def``/``defp`` clause in ``src`` with an estimated end line.

    A clause ends just before the next ``def``/``defp``/``@``-attribute/
    ``end`` line at its own indentation or less. ``limit_end`` maps a
    clause's start line to an end the caller knows better (the survey's
    merged function span), and caps the estimate.
    """
    text = src.text
    found: list[tuple[int, int, str, bool, int]] = []  # (offset, line, name, private, indent)
    for m in _DEF.finditer(text):
        line = src.line_of(m.start(2))
        found.append((m.start(2), line, m.group(3), m.group(2).startswith("defp"),
                      len(m.group(1).expandtabs())))
    clauses: list[FunctionClause] = []
    for offset, line, name, private, indent in found:
        end = len(src.lines)
        for later in range(line + 1, len(src.lines) + 1):
            t = src.line_text(later)
            stripped = t.strip()
            if not stripped:
                continue
            ind = len(t) - len(t.lstrip())
            if ind < indent or (ind == indent and (
                    stripped.startswith(("def ", "defp ", "defmacro", "@", "end"))
                    or stripped.startswith("def(") or stripped.startswith("defp("))):
                end = later - 1
                break
        if limit_end and line in limit_end:
            end = min(end, limit_end[line])
        while end > line and not src.line_text(end).strip():
            end -= 1
        args, guard, head_end = _clause_head(src, offset, name)
        clauses.append(FunctionClause(name, private, line, max(end, line), indent, args, guard, head_end))
    return clauses


def _clause_head(src: SourceText, def_offset: int, name: str) -> tuple[list[str], str | None, int]:
    text = src.text
    i = text.find(name, def_offset) + len(name)
    while i < len(text) and text[i] in " \t":
        i += 1
    if i >= len(text) or text[i] != "(":
        return [], None, src.line_of(def_offset)
    close = matching_close(text, i)
    if close < 0:
        return [], None, src.line_of(def_offset)
    args = split_top_level(text[i + 1:close])
    rest = text[close + 1: close + 400]
    guard = None
    gm = re.match(r"\s*when\s+(.*?)(?:,\s*do:|\s+do\b)", rest, re.DOTALL)
    if gm:
        guard = " ".join(gm.group(1).split())
    return args, guard, src.line_of(close)


# --- Branches inside a clause ---------------------------------------------------

_CONDITIONAL = re.compile(r"^(\s*)(?:.*?=\s*)?(case|cond|if|unless|with)\b(.*?)\bdo\s*$")
_ARM = re.compile(r"^(\s*)(.+?)\s*->\s*(.*)$")


@dataclass
class Branch:
    """One arm of the first conditional in a clause body."""

    head: str
    start_line: int
    end_line: int


def first_level_branches(src: SourceText, start_line: int, end_line: int) -> list[Branch]:
    """The arms of the first ``case``/``cond``/``if`` in a clause's body.

    ``case``/``cond`` arms are the ``pattern ->`` lines one indentation step
    in; ``if``/``unless`` give a ``true`` arm and, with an ``else``, a
    ``false`` arm. Nested conditionals stay inside their arm. Returns []
    when the body has no conditional, or the arms cannot be read.
    """
    for line in range(start_line + 1, end_line + 1):
        m = _CONDITIONAL.match(src.line_text(line))
        if not m:
            continue
        indent = len(m.group(1))
        kind = m.group(2)
        # where the conditional ends: the "end" line at its indentation
        close = end_line
        for later in range(line + 1, end_line + 1):
            t = src.line_text(later)
            if t.strip() == "end" and len(t) - len(t.lstrip()) == indent:
                close = later
                break
        if kind in ("if", "unless"):
            cond = " ".join(m.group(3).split())
            else_line = None
            for later in range(line + 1, close):
                t = src.line_text(later)
                if t.strip() == "else" and len(t) - len(t.lstrip()) == indent:
                    else_line = later
                    break
            truthy = f"{kind} {cond}"
            if else_line is None:
                return [Branch(truthy, line + 1, close - 1)]
            return [Branch(truthy, line + 1, else_line - 1),
                    Branch(f"else of {kind} {cond}", else_line + 1, close - 1)]
        arms: list[tuple[str, int]] = []
        arm_indent: int | None = None
        for later in range(line + 1, close):
            t = src.line_text(later)
            am = _ARM.match(t)
            if not am:
                continue
            ind = len(am.group(1))
            if arm_indent is None and ind > indent:
                arm_indent = ind
            if ind == arm_indent:
                arms.append((" ".join(am.group(2).split()), later))
        branches = []
        for k, (head, at) in enumerate(arms):
            stop = arms[k + 1][1] - 1 if k + 1 < len(arms) else close - 1
            branches.append(Branch(head, at, stop))
        return branches
    return []


def branch_of(branches: list[Branch], line: int) -> int | None:
    """Index of the branch that holds ``line``, or None."""
    for k, b in enumerate(branches):
        if b.start_line <= line <= b.end_line:
            return k
    return None
