# SPDX-License-Identifier: AGPL-3.0-or-later
"""A declaration as a ``for`` statement's condition, respelled for the grammar.

C++ lets the condition of a ``for`` declare a variable, as it lets an ``if``
or a ``while`` do:

    for (size_t d = 0; NSWindowDepth depth = depths[d]; d++) { .. }

tree-sitter-cpp reads the declaration in an ``if`` and a ``while`` but not in
a ``for``: the statement is an ``ERROR``, and recovery does not stop at its
end, so every definition after it in the file was lost (Gecko's
``ScreenHelperCocoa.mm`` lost ``RefreshScreens`` and the rest of the file).

``for_condition_respelling`` blanks the declaration's type with spaces,
which leaves an assignment, ``depth = depths[d]``, that the grammar reads; a
call in the initialiser and the loop body parse as written. Every other byte
stays, so spans and text are the file's. The analyzer tries it only on a
damaged parse and keeps it only when it has fewer ERROR and MISSING
nodes (``c_family_parse_damage``) than the parse as written.

The rule is narrow on purpose. A condition is respelled only when it has the
shape a declaration has and an expression cannot: before its first top-level
``=``, an identifier, then only identifiers, ``::``, ``*``, ``&``, ``&&`` and
template arguments (numbers and commas inside ``<..>``), ending in the
declared name after an identifier, ``*``, ``&`` or ``>``. Two names side by
side are no expression, so ``a = b``, ``a.b = c``, ``*p = c`` and
``ns::x = c`` are left alone. Where a condition reads both ways (``a < b,
c > d = e``), it is a declaration, as C++ itself decides. A brace initialiser (``T x{e}``) and
a parenthesis in the type (``decltype(e) x``) are left alone too. Comments,
strings and preprocessor lines are skipped by ``objcxx``'s tokenizer, which
this module shares.
"""

from __future__ import annotations

import re

from hypergumbo_lang_mainstream.objcxx import _Token, _match_groups, _tokenize, _top_level

#: A cheap sign of a declaration in a ``for`` condition: ``for (`` .. ``;``
#: then a name after a word, ``>``, ``*`` or ``&``, then ``=``. A file without
#: it is not tokenized; one with it may still hold none (in a comment, say),
#: which the tokens decide. Over Gecko's 629 C++ files it matches one. A run
#: of ``*`` and ``&`` is entered at its start alone, not at each of its marks.
_SIGN = re.compile(rb"\bfor\s*\([^;{}]*;[^;{}]*?(?:[\w>]\s+[*&]*|(?<![*&])[*&]+\s*)[A-Za-z_]\w*\s*=(?!=)")
#: The punctuation a declared type may hold outside template arguments.
_TYPE_PUNCT = frozenset({"::", "*", "&", "&&"})
#: The tokens the declared name may follow.
_BEFORE_NAME = frozenset({"*", "&", "&&", ">", ">>"})


def for_condition_respelling(source: bytes) -> bytes:
    """``source`` with the type of each declaration in a ``for`` condition
    blanked, same length; ``source`` itself when it has none."""
    if not _SIGN.search(source):
        return source
    tokens, _ = _tokenize(source)
    match = _match_groups(tokens)
    out = bytearray(source)
    for k, tok in enumerate(tokens):
        if tok.kind != "id" or tok.text != "for" or k + 1 >= len(tokens):
            continue
        opener = k + 1
        if tokens[opener].text != "(" or opener not in match:
            continue
        top = _top_level(tokens, match, opener + 1, match[opener])
        semis = [i for i in top if tokens[i].text == ";"]
        if len(semis) != 2:
            continue  # a range for, or not a for statement
        head = _declared_type(tokens, [i for i in top if semis[0] < i < semis[1]])
        if head is not None:
            start, end = head
            out[start:end] = bytes(b if b in b"\r\n" else 0x20 for b in source[start:end])
    return bytes(out)


def _declared_type(tokens: list[_Token], condition: list[int]) -> tuple[int, int] | None:
    """The byte range of the type when the condition's top-level tokens
    ``condition`` declare a variable with ``=``, else None."""
    eq = next((n for n, i in enumerate(condition) if tokens[i].text == "="), None)
    if eq is None or eq < 2:
        return None
    head = [tokens[i] for i in condition[:eq]]
    name, before = head[-1], head[-2]
    if head[0].kind != "id" or name.kind != "id":
        return None
    if not (before.kind == "id" or before.text in _BEFORE_NAME):
        return None
    depth = 0
    for tok in head[1:-1]:
        if tok.text == "<":
            depth += 1
        elif tok.text in (">", ">>"):
            depth -= len(tok.text)
        elif not (tok.kind == "id" or tok.text in _TYPE_PUNCT
                  or (depth > 0 and (tok.kind == "num" or tok.text == ","))):
            return None
        if depth < 0:
            return None
    if depth != 0:
        return None
    return head[0].start, name.start
