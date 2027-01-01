# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker helper: what an Angular template asks of its component.

``read_template`` takes the text of a template and gives its bindings, each
with the names it calls, or holds as values, on the component. The join to a
class is ``angular_template``'s; nothing here knows the graph.

Why a reader of its own
-----------------------
No grammar the packages install reads Angular's template language, and an HTML
parser loses what decides the meaning: the case of an attribute's name
(``#rowTpl``), the ``@if`` / ``@for`` blocks, the text of an expression. One
pass over the text, with a stack of open elements and blocks, is enough: a
template has tags, text, ``{{ }}`` and blocks, and an expression needs only
its tokens, never its tree.

Which names are the component's
-------------------------------
A bare name in an expression is a member of the component unless the template
binds that name where the expression stands. A template is a tree of views, and
a name a view binds hides the member in that view and the ones inside it:

- ``#ref`` binds in the view its element stands in, before the element too.
- ``*dir`` makes a view of its element: ``let item of``, ``let i = index`` and
  ``as x`` bind in it. The directive's own expression is read outside it.
- ``<ng-template let-row>`` makes a view of its content, not of its own tag.
- ``@for (x of ...; let i = $index)`` and ``@if (...; as x)`` make a view of
  their block; what ``@for`` goes through is read outside it.
- ``@let x = ...;`` binds in the view it stands in.

``$event``, ``$any`` and the other ``$`` names are the template's own. The name
after a pipe's ``|`` is a pipe. ``this.x`` is read as ``x``, and is hidden as
``x`` is: whether ``this`` reaches past a template variable depends on the
version of Angular.

What is not read
----------------
A member of anything but the component (``item.save()``, ``service.save()``);
an expression that holds an arrow function or an unpaired quote; the cases of
an ICU message (``{n, plural, ...}``), though the ``{{ }}`` in them are read;
the ``on-`` / ``bind-`` spelling of a binding; anything under
``ngNonBindable``, in a comment, a ``<script>`` or a ``<style>``. An element
left open (``<li>`` with no ``</li>``) keeps its view until its parent closes,
which can only hide a name too long.
"""

from __future__ import annotations

import html
import re
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Final, Iterator, NamedTuple

#: The forms of binding, as ``Binding.form`` says them.
EVENT: Final = "event"
PROPERTY: Final = "property"
TWO_WAY: Final = "two_way"
STRUCTURAL: Final = "structural"
INTERPOLATION: Final = "interpolation"
BLOCK: Final = "block"


class NameUse(NamedTuple):
    """One bare name an expression uses, and whether it calls it."""

    name: str
    called: bool
    line: int


class Binding(NamedTuple):
    """One binding: the place in a template that runs an expression.

    ``name`` is the element and the binding as written (``button:(click)``),
    or the block (``@if``). ``begin`` and ``end`` are its indexes in the text.
    """

    form: str
    element: str
    name: str
    begin: int
    end: int
    expression: str
    uses: tuple[NameUse, ...]


class ElementUse(NamedTuple):
    """One element of the template: its tag as written, and its line."""

    tag: str
    line: int


class Template(NamedTuple):
    """What a template holds."""

    bindings: list[Binding]
    elements: list[ElementUse]


@dataclass
class _View:
    """A part of a template that binds names of its own."""

    parent: "_View | None" = None
    names: set[str] = field(default_factory=set)

    def binds(self, name: str) -> bool:
        view: _View | None = self
        while view is not None:
            if name in view.names:
                return True
            view = view.parent
        return False


class _Open(NamedTuple):
    """An element, a block or a bare ``{`` that is still open."""

    #: The tag, ``@`` for a block, ``{`` for a brace.
    tag: str
    view: _View
    #: Whether what is inside is compiled (``ngNonBindable`` turns it off).
    compiled: bool


class _Raw(NamedTuple):
    """A binding whose names are not yet checked against its view."""

    binding: Binding
    view: _View


_TAG_NAME = r"[A-Za-z][\w:.\-]*"
#: What ends a stretch of plain text.
_LANDMARK: Final = re.compile(
    rf"""(?P<comment><!--) | </(?P<close>{_TAG_NAME})[^>]*> | <(?P<open>{_TAG_NAME})
        | (?P<moustache>\{{\{{(?!\{{)) | @let\s+(?P<let>[A-Za-z_$][\w$]*)\s*=
        | @(?P<block>if|else\s+if|else|for|empty|switch|case|default|defer
                    |placeholder|loading|error)\s*(?=[({{])
        | (?P<brace>[{{}}])""",
    re.VERBOSE,
)
_ATTRIBUTE: Final = re.compile(
    r"""\s*(?:(?P<end>/?>)
        | (?P<name>[^\s=>/"']+)
          (?:\s*=\s*(?:"(?P<double>[^"]*)"|'(?P<single>[^']*)'|(?P<bare>[^\s>"']+)))?
        | (?P<other>.))""",
    re.VERBOSE | re.DOTALL,
)
_VOID: Final = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})
#: Elements whose content is not template.
_NOT_TEMPLATE: Final = frozenset({"script", "style"})

_TOKEN: Final = re.compile(
    r"""\s*(?:(?P<string>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
        | (?P<template>`(?:[^`\\]|\\.)*`)
        | (?P<name>[A-Za-z_$][\w$]*)
        | (?P<mark>\d[\w.]*|\?\.|\|\||&&|\?\?|=>|[=!]==?|\S))""",
    re.VERBOSE | re.DOTALL,
)
_KEYWORDS: Final = frozenset({
    "true", "false", "null", "undefined", "typeof", "void", "in", "this",
    "instanceof",
})
_STRING_OR_PARENTHESIS: Final = re.compile(r"""'[^'\n]*'|"[^"\n]*"|[()]""")
_BLOCK_OPENS: Final = re.compile(r"\s*\{")
_SLOT: Final = re.compile(r"\$\{([^{}]*)\}")
_OPENER: Final = {")": "(", "]": "[", "}": "{"}
#: What ``@for`` binds in its block whatever it is given.
_FOR_NAMES: Final = frozenset({"$index", "$count", "$first", "$last", "$even", "$odd"})


class _Token(NamedTuple):
    kind: str
    text: str
    at: int


def _tokens(expression: str) -> list[_Token] | None:
    """The tokens of an expression; ``None`` for one that is not read."""
    found: list[_Token] = []
    for match in _TOKEN.finditer(expression):
        kind = str(match.lastgroup)
        text = match.group(kind)
        if text in {"'", '"', "`", "=>"}:
            return None
        found.append(_Token(kind, text, match.start(kind)))
    return found


def _is_member_name(tokens: list[_Token], at: int) -> bool:
    """Whether the name at ``at`` is looked up on the component: not a member
    of something else, a pipe, a keyword or the key of an object literal."""
    token = tokens[at]
    if token.kind != "name" or token.text in _KEYWORDS:
        return False
    before = tokens[at - 1].text if at else ""
    after = tokens[at + 1].text if at + 1 < len(tokens) else ""
    if before in {".", "?."}:
        return at > 1 and tokens[at - 2].text == "this" and (
            at == 2 or tokens[at - 3].text not in {".", "?."})
    if before == "|":
        return False
    return not (after == ":" and before in {"{", ","} and _innermost(tokens, at) == "{")


def _innermost(tokens: list[_Token], at: int) -> str:
    """The bracket the token at ``at`` stands directly in, ``""`` for none."""
    closed = 0
    for token in reversed(tokens[:at]):
        if token.text in _OPENER:
            closed += 1
        elif token.text in {"(", "[", "{"}:
            if not closed:
                return token.text
            closed -= 1
    return ""


def _name_uses(tokens: list[_Token], expression: str, line: int) -> Iterator[NameUse]:
    """The names the tokens use on the component."""
    for at, token in enumerate(tokens):
        here = line + expression.count("\n", 0, token.at)
        if token.kind == "template":
            for slot in _SLOT.finditer(token.text):
                yield from _name_uses(_tokens(slot.group(1)) or [], slot.group(1), here)
        elif _is_member_name(tokens, at):
            rest = [after.text for after in tokens[at + 1:at + 3]]
            called = rest[:1] == ["("] or rest in (["!", "("], ["?.", "("])
            yield NameUse(token.text, called, here)


def _expression_uses(expression: str, line: int) -> tuple[NameUse, ...]:
    return tuple(_name_uses(_tokens(expression) or [], expression, line))


def _split(tokens: list[_Token], marks: str) -> list[list[_Token]]:
    """The tokens, parted at the marks that stand in no bracket, and before a
    ``let``, which needs no mark before it."""
    parts: list[list[_Token]] = [[]]
    depth = 0
    for token in tokens:
        if token.kind == "mark":
            depth += (token.text in "([{") - (token.text in ")]}")
            if not depth and token.text in marks:
                parts.append([])
                continue
        elif token.text == "let" and not depth and parts[-1]:
            parts.append([])
        parts[-1].append(token)
    return parts


def _without_alias(part: list[_Token], names: set[str]) -> list[_Token]:
    """The part before its ``as x``, with ``x`` put into ``names``."""
    for at in range(len(part) - 1):
        if at and part[at].text == "as" and part[at + 1].kind == "name":
            names.add(part[at + 1].text)
            return part[:at] + part[at + 2:]
    return part


def _microsyntax(expression: str, line: int) -> tuple[tuple[NameUse, ...], set[str]]:
    """The uses and the names of a structural directive's expression:
    ``let item of items(); trackBy: byId; let i = index; index as j``."""
    names: set[str] = set()
    uses: list[NameUse] = []
    for count, part in enumerate(_split(_tokens(expression) or [], ";,")):
        keyed = count > 0
        if len(part) > 1 and part[0].text == "let":
            names.add(part[1].text)
            # ``let i = index``: the value is a name of the directive's.
            part = part[4:] if len(part) > 2 and part[2].text == "=" else part[2:]
            keyed = True
        exported = len(part) > 1 and part[1].text == "as"
        part = _without_alias(part, names)
        if keyed and part:
            # ``of items()``, ``trackBy: byId``, ``else other``: a key first;
            # in ``index as i`` there is nothing after it.
            part = [] if exported else part[1:]
            part = part[1:] if part and part[0].text == ":" else part
        uses.extend(_name_uses(part, expression, line))
    return tuple(uses), names


def _closing(text: str, at: int) -> int:
    """The index past the parenthesis that closes the one at ``at``, strings
    stepped over; ``-1`` when nothing does."""
    depth = 0
    for mark in _STRING_OR_PARENTHESIS.finditer(text, at):
        if mark.group() == "(":
            depth += 1
        elif mark.group() == ")":
            depth -= 1
            if not depth:
                return mark.end()
    return -1


class _Reader:
    """One pass over one template."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.raw: list[_Raw] = []
        self.elements: list[ElementUse] = []
        self.root = _View()
        self.stack: list[_Open] = []
        self._line_starts = [0, *(found.end() for found in re.finditer("\n", text))]

    def line(self, at: int) -> int:
        return bisect_right(self._line_starts, at)

    @property
    def view(self) -> _View:
        return self.stack[-1].view if self.stack else self.root

    @property
    def compiled(self) -> bool:
        return not self.stack or self.stack[-1].compiled

    def whole_template(self) -> Template:
        at = 0
        while (mark := _LANDMARK.search(self.text, at)) is not None:
            at = self._step(mark)
        # One binding may be read in parts (``@for``'s ``track``, two slots of
        # one attribute), each in its own view.
        bindings: dict[int, Binding] = {}
        for binding, view in self.raw:
            uses = tuple(
                use for use in binding.uses
                if not use.name.startswith("$") and not view.binds(use.name))
            if uses:
                known = bindings.setdefault(binding.begin, binding._replace(uses=()))
                bindings[binding.begin] = known._replace(uses=known.uses + uses)
        return Template(list(bindings.values()), self.elements)

    def _step(self, mark: re.Match[str]) -> int:
        """Read what begins at ``mark``; the index to go on from."""
        if mark["comment"]:
            end = self.text.find("-->", mark.end())
            return end + 3 if end >= 0 else len(self.text)
        if mark["open"]:
            return self._element(mark["open"], mark.start(), mark.end())
        if mark["close"]:
            self._close(mark["close"])
        elif self.compiled:
            if mark["moustache"]:
                return self._moustache(mark.start())
            if mark["let"]:
                return self._let(mark)
            if mark["block"]:
                return self._block(mark)
            self._brace(mark["brace"])
        return mark.end()

    def _add(
        self, form: str, name: str, begin: int, end: int, expression: str,
        uses: tuple[NameUse, ...], view: _View,
    ) -> None:
        element = name.partition(":")[0] if not name.startswith("@") else ""
        self.raw.append(_Raw(
            Binding(form, element, name, begin, end, expression.strip(), uses), view))

    # -- text ---------------------------------------------------------------

    def _moustache(self, begin: int) -> int:
        end = self.text.find("}}", begin)
        if end < 0:
            return begin + 2
        expression = self.text[begin + 2:end]
        name = f"{self._enclosing_tag()}:{{{{}}}}"
        uses = _expression_uses(expression, self.line(begin))
        self._add(INTERPOLATION, name, begin, end + 2, expression, uses, self.view)
        return end + 2

    def _enclosing_tag(self) -> str:
        for opened in reversed(self.stack):
            if opened.tag not in {"@", "{"}:
                return opened.tag
        return "template"

    def _let(self, mark: re.Match[str]) -> int:
        end = self.text.find(";", mark.end())
        end = end if end >= 0 else len(self.text)
        expression = self.text[mark.end():end]
        self.view.names.add(mark["let"])
        uses = _expression_uses(expression, self.line(mark.end()))
        self._add(BLOCK, "@let", mark.start(), end, expression, uses, self.view)
        return end

    def _brace(self, brace: str) -> None:
        """A ``{`` opens an ICU case; a ``}`` ends the nearest of those, or
        the nearest block, and every element left open in it."""
        if brace == "{":
            self.stack.append(_Open("{", self.view, True))
            return
        for at in range(len(self.stack) - 1, -1, -1):
            if self.stack[at].tag in {"@", "{"}:
                del self.stack[at:]
                return

    def _block(self, mark: re.Match[str]) -> int:
        keyword = " ".join(mark["block"].split())
        inner = _View(self.view)
        at = mark.end()
        if self.text[at] == "(":
            end = _closing(self.text, at)
            if end < 0:
                return mark.end()
            self._block_expression(keyword, mark.start(), at + 1, end - 1, inner)
            at = end
        opens = _BLOCK_OPENS.match(self.text, at)
        if opens is None:
            return at
        self.stack.append(_Open("@", inner, True))
        return opens.end()

    def _block_expression(
        self, keyword: str, begin: int, at: int, end: int, inner: _View,
    ) -> None:
        """What stands in a block's parentheses, by its parts: the first is
        its expression, the others are ``track x``, ``as x``, ``let i = ..``
        and, for ``@defer``, ``when x``."""
        text, line = self.text[at:end], self.line(at)
        name = f"@{keyword}"

        def add(part: list[_Token], view: _View) -> None:
            uses = tuple(_name_uses(part, text, line))
            self._add(BLOCK, name, begin, end + 1, text, uses, view)

        for count, part in enumerate(_split(_tokens(text) or [], ";")):
            words = [token.text for token in part]
            if keyword == "defer":
                if "when" in words:
                    add(part[words.index("when") + 1:], self.view)
            elif keyword == "for" and count == 0:
                inner.names |= {*_FOR_NAMES, *words[:1]}
                add(part[2:], self.view)
            elif words[:1] == ["let"]:
                inner.names |= {
                    words[i - 1] for i in range(1, len(words)) if words[i] == "="}
            elif words[:1] == ["as"]:
                inner.names |= set(words[1:2])
            elif words[:1] == ["track"]:
                add(part[1:], inner)
            else:
                add(part, self.view)

    # -- elements -----------------------------------------------------------

    def _element(self, tag: str, begin: int, at: int) -> int:
        attributes: list[re.Match[str]] = []
        closed = False
        while (part := _ATTRIBUTE.match(self.text, at)) is not None:
            at = part.end()
            if part["end"]:
                closed = part["end"] == "/>"
                break
            if part["name"]:
                attributes.append(part)
        names = {part["name"] for part in attributes}
        compiled = self.compiled and "ngNonBindable" not in names
        view = self.view
        if compiled:
            self.elements.append(ElementUse(tag, self.line(begin)))
            view = self._attributes(tag, attributes)
        if tag in _NOT_TEMPLATE and not closed:
            end = self.text.find(f"</{tag}", at)
            return end if end >= 0 else len(self.text)
        if not closed and tag.lower() not in _VOID:
            self.stack.append(_Open(tag, view, compiled))
        return at

    def _close(self, tag: str) -> None:
        for at in range(len(self.stack) - 1, -1, -1):
            if self.stack[at].tag == tag:
                del self.stack[at:]
                return
            if self.stack[at].tag == "@":
                return

    def _attributes(self, tag: str, attributes: list[re.Match[str]]) -> _View:
        """Read an element's attributes; the view of its content."""
        outer = view = self.view
        structural = [part for part in attributes if part["name"].startswith("*")]
        if structural:
            view = _View(outer)
        for part in structural:
            expression = _value(part)
            uses, names = _microsyntax(expression, self._value_line(part))
            view.names |= names
            self._add_attribute(STRUCTURAL, tag, part, expression, uses, outer)
        content = _View(view) if tag == "ng-template" else view
        for part in attributes:
            name = part["name"]
            if name.startswith("#"):
                view.names.add(name[1:])
            elif name.startswith("let-"):
                content.names.add(name[4:])
            elif not name.startswith("*"):
                self._plain_attribute(tag, part, view)
        return content

    def _plain_attribute(self, tag: str, part: re.Match[str], view: _View) -> None:
        name, value = part["name"], _value(part)
        line = self._value_line(part)
        if name.startswith("[(") and name.endswith(")]"):
            form = TWO_WAY
        elif name.startswith("[") and name.endswith("]"):
            form = PROPERTY
        elif name.startswith("(") and name.endswith(")"):
            form = EVENT
        elif "{{" in value:
            for slot in re.finditer(r"\{\{(.*?)\}\}", value, re.DOTALL):
                here = line + value.count("\n", 0, slot.start())
                uses = _expression_uses(slot.group(1), here)
                self._add_attribute(INTERPOLATION, tag, part, slot.group(1), uses, view)
            return
        else:
            return
        self._add_attribute(form, tag, part, value, _expression_uses(value, line), view)

    def _add_attribute(
        self, form: str, tag: str, part: re.Match[str], expression: str,
        uses: tuple[NameUse, ...], view: _View,
    ) -> None:
        self._add(
            form, f"{tag}:{part['name']}", part.start("name"), part.end(),
            expression, uses, view)

    def _value_line(self, part: re.Match[str]) -> int:
        return self.line(max(part.start(group) for group in ("double", "single", "bare")))


def _value(part: re.Match[str]) -> str:
    """An attribute's value, its character references read."""
    return html.unescape(part["double"] or part["single"] or part["bare"] or "")


def read_template(text: str) -> Template:
    """The bindings and the elements of a template, in the order written."""
    return _Reader(text).whole_template()
