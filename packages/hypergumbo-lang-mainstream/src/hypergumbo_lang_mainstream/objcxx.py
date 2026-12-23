# SPDX-License-Identifier: AGPL-3.0-or-later
"""The C++ view of an Objective-C++ file: its ObjC syntax respelled away.

An Objective-C++ file (a ``.mm``, or a ``.h`` holding both ObjC and C++) is
two languages interleaved. tree-sitter-objc reads its C++ as broken C (an
out-of-line ``void nsCocoaWindow::Show(bool)`` became a C function ``Show``
of no class) and tree-sitter-cpp reads its ObjC as broken C++. So each
grammar gets the file, and each analyzer emits what it owns:

- C++ (``cpp.py``) parses :func:`cpp_view`: the file with every ObjC-only
  construct respelled, byte for byte (same length, newlines kept, so every
  line and column the C++ analyzer reports is the real file's). It owns the
  classes, namespaces, templates and every function outside an ObjC
  container (``@interface`` / ``@implementation`` / ``@protocol`` .. ``@end``):
  the file is compiled as C++, so a free function in it is a C++ function.
- ObjC (``objc.py``) keeps the containers, their methods and properties, and
  every message send. A send written in a C++ function is drawn from that
  function's C++ symbol (``objc._objcxx_cpp_callers``). Which C++ functions
  a file has is read once per run: the analyzer that reads the file first
  keeps them (:class:`CxxFunction`, :func:`shared_cxx_functions`) on the
  run's FileIndex, and the other takes them from there, so the C++ front end
  runs on the file once and both name the same ids. The C++ analyzer keeps
  them only when it reads every file (no ``max_files`` cap), its XPCOM set
  then being the run's.

How the view is made. A small tokenizer skips comments, string and character
literals and preprocessor lines (left intact, so ``#if`` / ``#endif`` stay
balanced), then rewrites:

- a container, from its ``@`` to its ``@end``: blanked (preprocessor lines
  inside it kept), except the function definitions written in it at its
  top level (``void ChildView::Paint() {..}`` or a ``static`` C function
  between two methods, :func:`_container_functions`): those are C++'s, as
  outside a container, kept in the view and taken out of the container's
  spans; ``@class A, B;``, a forward ``@protocol P;`` / ``@protocol P, Q;``
  and ``@import M;``: blanked;
- a message send ``[r a:x b:y]``: the comma expression ``(r ,  x ,  y)``.
  The C++ calls in the receiver and arguments (``[mWindow setTitle:
  nsCocoaUtils::ToNSString(t)]``) stay calls at their own positions, and a
  send that is a value (``BOOL b = [w isVisible];``) stays a value. A ``[``
  is a send only where an expression starts (after an operator, ``(``,
  ``,``, ``;``, a brace, ``return``) and when its content is a receiver,
  whitespace, then a selector word followed by ``]`` or ``:``: no C++
  lambda capture, subscript or attribute has that shape;
- ``@"s"``, ``@(e)``, ``@YES``, ``@42``: the ``@`` blanked; ``@[..]``,
  ``@{..}``, ``@selector(..)``, ``@protocol(..)``, ``@encode(..)`` and a
  block literal ``^(..){..}`` / ``^{..}``: ``0`` then spaces (a block's body
  is lost to C++; its sends are still ObjC's); ``@available(..)``: ``1``;
- ``@try``, ``@finally``, ``@autoreleasepool`` and ``@catch(..)``,
  ``@synchronized(..)`` with their parentheses: blanked, leaving the braced
  bodies as C++ blocks; ``@throw``: the ``@`` blanked;
- a block pointer ``(^name)`` / ``(^)``: ``(*name)``;
- the ownership qualifiers ``__weak``, ``__strong``, ``__block`` and the like:
  blanked.

A file with no ObjC construct (an ``@`` one, a send, a fast enumeration)
comes back unchanged, byte for byte, blocks and qualifiers included (clang
C++ has them too): that is what keeps C++ without ObjC exactly as it was.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, NamedTuple, Optional

from hypergumbo_core.discovery import run_memo, run_memo_active
from hypergumbo_lang_mainstream.header_owner import is_objcxx_header

if TYPE_CHECKING:  # pragma: no cover
    from hypergumbo_core.ir import NodeId, Span, Symbol

_IDENT_START = frozenset(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_$")
_IDENT_CHARS = _IDENT_START | frozenset(b"0123456789")
_DIGITS = frozenset(b"0123456789")
_SPACE = frozenset(b" \t\r\n\f\v")
_PUNCT3 = (b"<<=", b">>=", b"...", b"->*", b"<=>")
_PUNCT2 = (
    b"::", b"->", b"++", b"--", b"<<", b">>", b"<=", b">=", b"==", b"!=", b"&&",
    b"||", b"+=", b"-=", b"*=", b"/=", b"%=", b"&=", b"|=", b"^=", b".*",
)

#: Tokens after which an expression starts: a ``[`` there is not a subscript.
_EXPR_START_PUNCT = frozenset({
    "(", ",", "=", ";", "{", "}", "!", "?", ":", "&&", "||", "+", "-", "*", "/",
    "%", "<", ">", "<=", ">=", "==", "!=", "&", "|", "^", "~", "+=", "-=", "*=",
    "/=", "|=", "&=", "^=", "<<", ">>", ")", "[",
})
_EXPR_START_WORDS = frozenset({
    "return", "else", "do", "case", "throw", "co_return", "co_yield", "in",
})
#: An operand ends with one of these: a receiver's last token.
_OPERAND_END = frozenset({")", "]"})
#: ObjC keywords after ``@`` whose whole ``@kw(..)`` becomes the value ``0``.
_AT_VALUE_CALLS = frozenset({"selector", "encode"})
#: ``@kw`` blanked alone, its braced body left as a C++ block.
_AT_BLANK_KEYWORD = frozenset({"try", "finally", "autoreleasepool", "optional", "required",
                               "public", "private", "protected", "package", "end"})
#: ``@kw ( .. )`` blanked with its parentheses.
_AT_BLANK_WITH_PARENS = frozenset({"catch", "synchronized"})
#: ``@kw .. ;`` blanked to the semicolon.
_AT_BLANK_STATEMENT = frozenset({"class", "import", "property", "synthesize", "dynamic",
                                 "compatibility_alias"})
_CONTAINERS = frozenset({"interface", "implementation", "protocol"})
_OWNERSHIP_QUALIFIERS = frozenset({
    "__weak", "__strong", "__block", "__unsafe_unretained", "__autoreleasing",
    "__kindof", "_Nullable", "_Nonnull", "_Null_unspecified", "__bridge",
    "__bridge_transfer", "__bridge_retained",
})


class _Token(NamedTuple):
    kind: str  # bounded: "id", "num", "str", "punct"
    text: str
    start: int
    end: int


def _tokenize(src: bytes) -> tuple[list[_Token], list[tuple[int, int]]]:
    """Code tokens, and the byte ranges of preprocessor lines.

    Comments are skipped; a string or character literal is one ``str``
    token (a raw string ``R"d(..)d"`` included); a preprocessor line (``#``
    first on its line, through its backslash continuations) is no token.
    """
    tokens: list[_Token] = []
    preproc: list[tuple[int, int]] = []
    n = len(src)
    i = 0
    line_start = True
    while i < n:
        c = src[i]
        if c in _SPACE:
            if c == 0x0A:
                line_start = True
            i += 1
            continue
        if c == 0x23 and line_start:  # '#'
            j = i
            while j < n and src[j] != 0x0A:
                if src[j] == 0x5C and j + 1 < n and src[j + 1] == 0x0A:  # '\\\n'
                    j += 2
                    continue
                if src.startswith(b"/*", j):
                    k = src.find(b"*/", j + 2)
                    j = n if k < 0 else k + 2
                    continue
                j += 1
            preproc.append((i, j))
            i = j
            continue
        line_start = False
        if src.startswith(b"//", i):
            k = src.find(b"\n", i)
            i = n if k < 0 else k
            continue
        if src.startswith(b"/*", i):
            k = src.find(b"*/", i + 2)
            i = n if k < 0 else k + 2
            continue
        if c in (0x22, 0x27):  # '"' or "'"
            if c == 0x22 and tokens and tokens[-1].end == i and tokens[-1].kind == "id" \
                    and tokens[-1].text.endswith("R"):
                m = re.compile(rb'"([^ ()\\\t\n]*)\(').match(src, i)
                if m:
                    close = src.find(b")" + m.group(1) + b'"', m.end())
                    j = n if close < 0 else close + len(m.group(1)) + 2
                    tokens.append(_Token("str", "", i, j))
                    i = j
                    continue
            j = i + 1
            while j < n and src[j] != c and src[j] != 0x0A:
                j += 2 if src[j] == 0x5C else 1
            j = min(j + 1, n)
            tokens.append(_Token("str", "", i, j))
            i = j
            continue
        if c in _IDENT_START:
            j = i + 1
            while j < n and src[j] in _IDENT_CHARS:
                j += 1
            tokens.append(_Token("id", src[i:j].decode("ascii"), i, j))
            i = j
            continue
        if c in _DIGITS or (c == 0x2E and i + 1 < n and src[i + 1] in _DIGITS):
            j = i + 1
            while j < n and (src[j] in _IDENT_CHARS or src[j] in b".'"
                             or (src[j] in b"+-" and src[j - 1] in b"eEpP")):
                j += 1
            tokens.append(_Token("num", "", i, j))
            i = j
            continue
        for width, table in ((3, _PUNCT3), (2, _PUNCT2)):
            if src[i:i + width] in table:
                tokens.append(_Token("punct", src[i:i + width].decode("ascii"), i, i + width))
                i += width
                break
        else:
            tokens.append(_Token("punct", chr(c) if c < 0x80 else "?", i, i + 1))
            i += 1
    return tokens, preproc


def _match_groups(tokens: list[_Token]) -> dict[int, int]:
    """Index of each bracket token to its partner's, for ``( [ {``; an
    unbalanced one has no entry."""
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[int] = []
    match: dict[int, int] = {}
    for k, tok in enumerate(tokens):
        if tok.kind != "punct":
            continue
        if tok.text in ("(", "[", "{"):
            stack.append(k)
        elif tok.text in pairs:
            # Pop to the nearest opener of this kind; openers skipped over are
            # left unmatched (recovery from unbalanced macros).
            for depth in range(len(stack) - 1, -1, -1):
                if tokens[stack[depth]].text == pairs[tok.text]:
                    match[stack[depth]] = k
                    match[k] = stack[depth]
                    del stack[depth:]
                    break
    return match


def _top_level(tokens: list[_Token], match: dict[int, int], lo: int, hi: int) -> list[int]:
    """The token indexes in ``lo..hi`` (exclusive) at the group's own depth:
    a nested group is its opener and closer only."""
    out: list[int] = []
    k = lo
    while k < hi:
        out.append(k)
        if tokens[k].kind == "punct" and tokens[k].text in ("(", "[", "{") and k in match \
                and match[k] < hi:
            out.append(match[k])
            k = match[k] + 1
        else:
            k += 1
    return out


def _send_selector_start(
    tokens: list[_Token], match: dict[int, int], opener: int,
) -> int | None:
    """The index of the first selector word of the send ``tokens[opener]``
    opens, or ``None`` when the bracket is not a message send."""
    close = match.get(opener)
    if close is None or close - opener < 3:
        return None
    if opener > 0:
        prev = tokens[opener - 1]
        if prev.kind == "id" and prev.text not in _EXPR_START_WORDS:
            return None
        if prev.kind in ("num", "str") or (prev.kind == "punct" and prev.text not in _EXPR_START_PUNCT):
            return None
    top = _top_level(tokens, match, opener + 1, close)
    for pos in range(1, len(top)):
        k, before = top[pos], tokens[top[pos - 1]]
        tok = tokens[k]
        if tok.kind != "id" or tok.start == before.end:
            continue
        if not (
            before.kind in ("id", "num", "str") or before.text in _OPERAND_END
            or (before.text == "}" and pos >= 2 and tokens[top[pos - 2] - 1].text in ("@", "^"))
        ):
            continue  # a ``}`` ends an operand when it closes ``@{..}`` or ``^{..}``
        nxt = tokens[top[pos + 1]] if pos + 1 < len(top) else None
        if nxt is None or (nxt.kind == "punct" and nxt.text == ":"):
            return k
    return None


def _blank(out: bytearray, start: int, end: int) -> None:
    """Spaces over ``start..end``, newlines kept."""
    for b in range(start, end):
        if out[b] != 0x0A:
            out[b] = 0x20


def _blank_keeping(
    out: bytearray, source: bytes, start: int, end: int, keep: list[tuple[int, int]],
) -> None:
    """:func:`_blank`, with the ``keep`` ranges (preprocessor lines) left as
    written, so an ``#if`` and its ``#endif`` stay paired."""
    _blank(out, start, end)
    for lo, hi in keep:
        if lo < end and hi > start:
            out[max(lo, start):min(hi, end)] = source[max(lo, start):min(hi, end)]


def _value(out: bytearray, start: int, end: int, digit: bytes = b"0") -> None:
    """``0`` (or ``digit``) then spaces over ``start..end``."""
    _blank(out, start, end)
    out[start:start + 1] = digit


class ObjCRegions(NamedTuple):
    """What :func:`objcxx_scan` found: the C++ view and the containers."""

    cpp_view: bytes
    containers: list[tuple[int, int]]


#: Text no C++ file holds outside a comment or a string: an ``@`` construct
#: or a send's head (``[w isVisible]``, ``[w setTitle:``). A file without it
#: is not scanned at all, so the C++ analyzer pays nothing for the rule on C++
#: without ObjC, and little on a view (which keeps its ``#import`` lines)
#: when it parses one again. A block alone is no sign: blocks are a clang
#: extension of C and C++ too (Gecko's ``GeckoChildProcessHost.cpp`` passes
#: one to ``xpc_connection_set_event_handler``), and such a file is C++.
_OBJC_SIGN = re.compile(
    rb"@[\"A-Za-z0-9\[{(]"
    rb"|\[[ \t]*[A-Za-z_][\w.]*(?:->\w+)*[ \t]+[A-Za-z_]\w*[ \t]*[:\]]",
    re.MULTILINE,
)


def objcxx_scan(source: bytes) -> ObjCRegions:
    """The C++ view of ``source`` and the byte spans of its ObjC containers
    (module docstring). ``source`` comes back as is when it holds no ObjC."""
    if not _OBJC_SIGN.search(source):
        return ObjCRegions(source, [])
    tokens, preproc = _tokenize(source)
    match = _match_groups(tokens)
    out = bytearray(source)
    containers: list[tuple[int, int]] = []
    gaps: list[tuple[int, int]] = []
    found = False
    k = 0
    n = len(tokens)
    while k < n:
        while gaps and k >= gaps[0][0]:
            k = max(k, gaps.pop(0)[1])  # a blanked stretch of a container
        if k >= n:
            break
        tok = tokens[k]
        nxt = tokens[k + 1] if k + 1 < n else None
        if tok.text == "@" and tok.kind == "punct" and nxt is not None and nxt.start == tok.end:
            k = _rewrite_at(tokens, match, k, out, source, preproc, containers, gaps)
            found = True
            continue
        if tok.kind == "punct" and tok.text == "[":
            sel = _send_selector_start(tokens, match, k)
            if sel is not None:
                _rewrite_send(tokens, match, k, sel, out)
                found = True
            k += 1
            continue
        if tok.kind == "punct" and tok.text == "^" and nxt is not None:
            # Rewritten, but no sign of ObjC by itself (``_OBJC_SIGN``).
            k = _rewrite_caret(tokens, match, k, out)
            continue
        if tok.kind == "id" and tok.text == "for" and nxt is not None and nxt.text == "(":
            if _rewrite_fast_enumeration(tokens, match, k + 1, out):
                found = True
        if tok.kind == "id" and tok.text in _OWNERSHIP_QUALIFIERS:
            _blank(out, tok.start, tok.end)
        k += 1
    # A file with no ObjC construct comes back as read, blocks and ownership
    # qualifiers and all (clang C++ has them too).
    if not found:
        return ObjCRegions(source, [])
    return ObjCRegions(bytes(out), containers)


def cpp_view(source: bytes) -> bytes:
    """``source`` with its ObjC respelled for tree-sitter-cpp (module
    docstring); the same bytes when it holds none."""
    return objcxx_scan(source).cpp_view


def _rewrite_at(
    tokens: list[_Token], match: dict[int, int], k: int, out: bytearray, source: bytes,
    preproc: list[tuple[int, int]], containers: list[tuple[int, int]],
    gaps: list[tuple[int, int]],
) -> int:
    """Rewrite the ``@`` construct at ``tokens[k]``; the next index to scan.
    A container's blanked stretches between the functions it keeps go to
    ``gaps`` (token index ranges the scan jumps over)."""
    at, nxt = tokens[k], tokens[k + 1]
    n = len(tokens)
    after = tokens[k + 2] if k + 2 < n else None
    word = nxt.text if nxt.kind == "id" else None
    forward = (
        word == "protocol" and after is not None and after.kind == "id"
        and k + 3 < n and tokens[k + 3].text in (";", ",")
    )
    if word in _CONTAINERS and not forward and not (
        word == "protocol" and after is not None and after.text == "("
    ):
        end_k = k + 2
        while end_k + 1 < n and not (tokens[end_k].text == "@" and tokens[end_k + 1].text == "end"
                                     and tokens[end_k + 1].start == tokens[end_k].end):
            end_k += 1
        stop = tokens[end_k + 1].end if end_k + 1 < n else tokens[-1].end
        kept = _container_functions(tokens, match, k + 2, end_k)
        lo_byte, lo_k = at.start, k
        for first, close in kept:
            _blank_keeping(out, source, lo_byte, tokens[first].start, preproc)
            containers.append((lo_byte, tokens[first].start))
            if lo_k != k:
                gaps.append((lo_k, first))
            lo_byte, lo_k = tokens[close].end, close + 1
        _blank_keeping(out, source, lo_byte, stop, preproc)
        containers.append((lo_byte, stop))
        if not kept:
            return end_k + 2
        gaps.append((lo_k, end_k + 2))
        return kept[0][0]
    if word in _AT_BLANK_STATEMENT or forward:
        j = k + 2
        while j < n and tokens[j].text != ";":
            j += 1
        stop = tokens[j].end if j < n else tokens[-1].end
        _blank_keeping(out, source, at.start, stop, preproc)
        return j + 1
    if word in _AT_VALUE_CALLS or word == "protocol" or word == "available":
        if after is not None and after.text == "(" and (k + 2) in match:
            close = match[k + 2]
            _value(out, at.start, tokens[close].end, b"1" if word == "available" else b"0")
            return close + 1
    if word in _AT_BLANK_WITH_PARENS:
        if after is not None and after.text == "(" and (k + 2) in match:
            close = match[k + 2]
            _blank(out, at.start, tokens[close].end)
            return close + 1
    if word in _AT_BLANK_KEYWORD:
        _blank(out, at.start, nxt.end)
        return k + 2
    if nxt.kind == "punct" and nxt.text in ("[", "{") and (k + 1) in match:
        close = match[k + 1]
        _value(out, at.start, tokens[close].end)
        return close + 1
    # ``@"s"``, ``@(e)``, ``@YES``, ``@42``, ``@throw``: the ``@`` alone.
    _blank(out, at.start, at.end)
    return k + 1


def _container_functions(
    tokens: list[_Token], match: dict[int, int], lo: int, hi: int,
) -> list[tuple[int, int]]:
    """The function definitions at the top level of the container whose
    tokens after ``@interface`` / ``@implementation`` / ``@protocol`` are
    ``tokens[lo:hi]``: each as the index of its first token and of its
    body's closing brace.

    The container's head (its name, a category ``( .. )``, ``: Super``,
    ``< .. >`` protocols) comes first and is none; an ivar block after it
    holds no ``( .. )`` at its level, so it is none either.
    After it, a definition is a run of tokens since the last top-level ``;``
    or ``}`` holding a ``( .. )`` and ending at a ``{``, with no ``-`` / ``+``
    (an ObjC method, except after ``operator``), no ``@`` (a property, a
    synthesize) and no ``=`` (a braced initializer) at its own level."""
    found: list[tuple[int, int]] = []
    i = lo
    if i < hi and tokens[i].kind == "id":
        i += 1
    if i < hi and tokens[i].text == "(" and i in match:
        i = match[i] + 1
    if i + 1 < hi and tokens[i].text == ":":
        i += 2
    if i < hi and tokens[i].text == "<":
        while i < hi and tokens[i].text != ">":
            i += 1
        i += 1
    start, paren, bad = i, False, False
    while i < hi:
        tok = tokens[i]
        if tok.text in ("(", "[") and i in match:
            paren = paren or tok.text == "("
            i = match[i] + 1
            continue
        if tok.text == "{" and i in match:
            close = match[i]
            if paren and not bad and close < hi:
                found.append((start, close))
            i = close + 1
            start, paren, bad = i, False, False
            continue
        if tok.text in (";", "}"):
            start, paren, bad = i + 1, False, False
        elif tok.text == "@" and i + 1 < hi and tokens[i + 1].text in _AT_BLANK_KEYWORD:
            i += 2
            start, paren, bad = i, False, False
            continue
        elif tok.text in ("@", "=") or (
            tok.text in ("-", "+") and not (i > start and tokens[i - 1].text == "operator")
        ):
            bad = True
        i += 1
    return found


def _rewrite_send(
    tokens: list[_Token], match: dict[int, int], opener: int, sel: int, out: bytearray,
) -> None:
    """``[r sel]`` to ``(r    )``; ``[r a:x b:y]`` to ``(r ,  x ,  y)``."""
    close = match[opener]
    out[tokens[opener].start] = 0x28  # '('
    out[tokens[close].start] = 0x29  # ')'
    top = _top_level(tokens, match, sel, close)
    if len(top) == 1:
        _blank(out, tokens[sel].start, tokens[sel].end)
        return
    for pos, k in enumerate(top):
        tok = tokens[k]
        nxt = tokens[top[pos + 1]] if pos + 1 < len(top) else None
        if tok.kind == "id" and nxt is not None and nxt.text == ":" and nxt.start == tok.end:
            _value(out, tok.start, nxt.end, b",")


def _rewrite_caret(tokens: list[_Token], match: dict[int, int], k: int, out: bytearray) -> int:
    """A block literal to ``0``, a block pointer's ``^`` to ``*``."""
    nxt = tokens[k + 1]
    prev = tokens[k - 1] if k > 0 else None
    if prev is not None and prev.text == "(" and (
        nxt.text == ")" or (nxt.kind == "id" and k + 2 < len(tokens) and tokens[k + 2].text == ")")
    ):
        out[tokens[k].start] = 0x2A  # '*'
        return k + 1
    starts_expr = prev is None or (prev.kind == "punct" and prev.text in _EXPR_START_PUNCT) \
        or (prev.kind == "id" and prev.text in _EXPR_START_WORDS)
    if not starts_expr:
        return k + 1
    body = k + 1
    if nxt.text == "(" and (k + 1) in match:
        body = match[k + 1] + 1
    if body < len(tokens) and tokens[body].text == "{" and body in match:
        close = match[body]
        _value(out, tokens[k].start, tokens[close].end)
        return close + 1
    return k + 1


def _rewrite_fast_enumeration(
    tokens: list[_Token], match: dict[int, int], opener: int, out: bytearray,
) -> bool:
    """``for (T* x in xs)`` to the range-for ``for (T* x  : xs)``.

    A fast enumeration's head holds no top-level ``;`` (a counting ``for``)
    and its ``in`` is followed by the collection, an expression: an ``in``
    followed by ``:``, ``=``, ``,``, ``;`` or ``)`` is a C++ variable of that
    name (``for (auto in : ins)``, ``for (int in = 0; ..)``)."""
    close = match.get(opener)
    if close is None:
        return False
    top = _top_level(tokens, match, opener + 1, close)
    if any(tokens[k].text == ";" for k in top):
        return False
    for pos in range(1, len(top) - 1):
        tok = tokens[top[pos]]
        if tok.kind == "id" and tok.text == "in" and tokens[top[pos - 1]].kind == "id" \
                and tokens[top[pos + 1]].text not in _NOT_A_COLLECTION:
            out[tok.start:tok.end] = b" :"
            return True
    return False


#: What follows a C++ variable named ``in`` in a ``for`` head, and never
#: starts the collection of a fast enumeration.
_NOT_A_COLLECTION = frozenset({":", "=", ",", ";", ")"})


class CxxFunction(NamedTuple):
    """What the ObjC analyzer needs of one C++ function or method of an
    Objective-C++ file (``objc._objcxx_cpp_callers``): its id, names, kind,
    path and span, as the C++ analyzer emits them."""

    id: "NodeId"
    name: str
    qualified_name: Optional[str]
    kind: str
    path: str
    span: "Optional[Span]"


def cxx_functions(symbols: "Iterable[Symbol]") -> tuple[CxxFunction, ...]:
    """The :class:`CxxFunction` of each function and method of ``symbols``."""
    return tuple(
        CxxFunction(s.id, s.name, s.qualified_name, s.kind, s.path, s.span)
        for s in symbols if s.kind in ("function", "method")
    )


def shared_cxx_functions(
    path: Path, compute: Callable[[], tuple[CxxFunction, ...]],
) -> tuple[CxxFunction, ...]:
    """The C++ functions of the Objective-C++ file ``path``, once per run.

    The C++ analyzer, which parses the file anyway, keeps them on the run's
    FileIndex (``discovery.run_memo``) after its symbol pass, and the ObjC
    analyzer takes them from there instead of running the C++ front end on
    the file again; whichever comes first computes them, by the same parse
    and symbol pass, so the answer is the same either way. With no index it
    is ``compute()``."""
    return run_memo(path, ("objcxx_cpp_functions", str(path)), compute)


def share_cxx_functions(path: Path, symbols: "Iterable[Symbol]") -> None:
    """Keep the C++ functions of ``path`` for the ObjC analyzer
    (:func:`shared_cxx_functions`) when it is an Objective-C++ file and the
    run keeps facts (no index: nothing to share, no header to read)."""
    if not run_memo_active(path):
        return
    if path.suffix == ".mm" or (path.suffix == ".h" and is_objcxx_header(path)):
        shared_cxx_functions(path, lambda: cxx_functions(symbols))
