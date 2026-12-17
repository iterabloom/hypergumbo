# SPDX-License-Identifier: AGPL-3.0-or-later
"""Handlebars template analyzer using regex patterns.

Handlebars is a popular templating language used in Ember.js, Express.js, and
standalone. Templates (.hbs, .handlebars) use {{}} syntax for expressions,
helpers, partials, and block helpers.

How It Works
------------
No tree-sitter grammar is available on PyPI, so :func:`_tags` splits each
file into its mustache tags itself, over the whole text rather than line by
line (an opener's ``}}`` may sit on a later line):

1. Find all .hbs and .handlebars files
2. Tokenize each into tags, skipping what Handlebars does not compile:
   comments (``{{!-- --}}``, ``{{! }}``), escaped mustaches (``\\{{``) and
   the body of a raw block (``{{{{raw}}}} ... {{{{/raw}}}}``)
3. Strip the whitespace-control tildes (``{{~#if a~}}``) from every tag
4. Walk the tags in source order, keeping the stack of open blocks, and
   emit partial references and block helpers (non-block ``{{helper args}}``
   calls are not extracted)
5. Read the angle-bracket tags of the markup between them (``_angle_tags``)
   in the same walk, and emit a Glimmer component invocation as an edge

Symbols Extracted
-----------------
- **partial**: Partial template references (``{{> header}}``, ``{{~> header}}``)
  and partial blocks (``{{#> layout}}``)
- **block**: Built-in block helper invocations (``{{#each}}``, ``{{#if}}``,
  ``{{#with}}``, ``{{^if}}``) and the built-in ``{{#*inline "name"}}``
  decorator block
- **helper**: Custom block helper invocations (``{{#formatDate date}}``),
  their inverse sections (``{{^items}}``) and raw blocks (``{{{{raw}}}}``)

Edges Extracted
---------------
- **imports**: one per Glimmer angle-bracket invocation of a component by
  name (``<Foo @arg={{x}} />``, ``<Foo::Bar>...</Foo::Bar>``; WI-tadam), the
  edge an unimported Vue or Svelte component tag emits: ``src`` the
  template's file, ``dst`` the stand-in
  ``handlebars:component:<Tag>:0-0:<Tag>:component`` (never resolved:
  Ember finds a component by its name at run time, in the app, its addons
  and engines, which this analyzer does not read), meta ``component_name``
  (the tag) and ``source_path``. A component's name starts with a capital
  and holds no ``.``. No component by name: ``<this.x>`` and ``<@arg>``
  (dynamic), ``<F.Input>`` (a path through a block param), a tag named
  by a block param in scope (``{{#let ... as |C|}}<C />``, ``<Foo as
  |C|><C /></Foo>``, ``<:body as |C|>``), a named block ``<:body>`` (a
  block of the enclosing component's invocation), and an HTML or custom
  element (``<div>``, ``<my-element>``). Markup inside a mustache, a
  comment, a raw block or an HTML comment is no tag. An element is no
  symbol and opens no scope (it is no hash input), so the curly block
  invocation ``{{#foo-bar}}`` stays a ``helper`` symbol that scopes its
  contents while ``<FooBar>`` does neither, and the two spellings of one
  component are not joined (``FooBar`` is not rewritten ``foo-bar``).
  A tag name followed directly by a mustache (``<List{{x}}s>``) is built at
  render time and names no component. Stated limit: a ``.hbs`` file that is
  no markup (a code-generation template) is still read as markup, so a
  TypeScript generic with a plain capitalised argument (``Promise<Foo>``)
  reads as a component tag ``Foo``.

A block's name is its whole path as Handlebars' lexer reads it, so
``{{#each-in obj}}`` is the helper ``each-in`` (it was cut to the built-in
``each``) and ``{{#my.helper}}`` is ``my.helper``; a tag that does not open
with a word character (``{{#@root.x}}``, ``{{#../up}}``) names nothing. A
dynamic partial (``{{> (lookup . 'x')}}``) is named by its subexpression,
whitespace collapsed as in a label (WI-tadam).

Why This Design
---------------
- Handlebars is widely used in Node.js web applications
- Partial references reveal template composition
- Block helpers show control flow and iteration patterns
- Custom helpers indicate reusable template logic

Identity (ADR-0035, WI-tusad)
-----------------------------
Every symbol mints ``overload_arity.scoped_stable_id`` with the blocks open
around it as the scope chain, each labelled by its opening tag's content with
whitespace collapsed and whitespace-control tildes removed (``if user``,
``each items``); a block's own label is the last link of its chain. An opener
other than ``{{#name}}`` keeps its sigil in the label, so it never shares a
label with a ``{{#name}}`` block: ``^items`` (inverse section), ``> layout``
(partial block), ``*inline "sidebar"`` (decorator block). ``{{> header}}``
inside ``{{#if user}}`` and again inside ``{{#if admin}}`` are two symbols that
the floor key ``(kind, path, name)`` nulled. The label is the tag's text, never
its position: two sibling ``{{#if user}}`` blocks share a label, and a symbol
repeated in them (or in the two arms of one ``{{#if}}``: ``{{else}}`` and
``{{else if}}`` continue their block and open no scope, as Twig's ``else``)
is a same-scope tie that the per-file split pass orders (ADR-0035 §1).

Block rules (:func:`_walk`): an opener (``{{#name}}``, ``{{^name}}``,
``{{#> partial}}``, ``{{#*decorator}}``) pushes a block; ``{{/name}}`` pops
back to the innermost open block of that name and is ignored when none is
open (Handlebars rejects such a template; the analyzer keeps going). A block
never closed stays open to the end of the file, so a symbol's chain depends
only on the text above it. A tag whose ``}}`` never comes (the next ``{{``
or the end of the file comes first) still yields its symbol, but opens no
block. An unterminated ``{{!--`` comment ends at the next ``}}``, and a raw
block with no ``{{{{/name}}}}`` holds no text back.
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, TypeVar

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import (
    AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id,
)
from hypergumbo_core.analyze.base import (
    skipping_failed_file,
    AnalysisResult,
    find_matching_paren,
    make_file_id,
    make_symbol_id,
    distinguish_same_line_ids,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import scoped_stable_id
from hypergumbo_core.paths import to_relative_path

PASS_ID = make_pass_id("handlebars")

# Built-in block helpers to exclude from custom helper detection
_BUILTIN_BLOCKS = frozenset({"if", "unless", "each", "with", "else"})
# Built-in decorator blocks ({{#*inline "name"}})
_BUILTIN_DECORATORS = frozenset({"inline"})

# The partial name after ``>``: {{> partialName}} or {{> "path/to/partial"}}
_PARTIAL_NAME_RE = re.compile(r""">\s*['"]?([^\s'"}\)]+)['"]?""")
# A dynamic partial: ``>`` and the ``(`` of its subexpression
_DYNAMIC_PARTIAL_RE = re.compile(r">\s*\(")
# A character of a Handlebars identifier, as its lexer reads one: anything
# but whitespace and ``!"#%&'()*+,./;<=>@[\]^`{|}~`; so ``-`` is part of one
_ID_CHAR = r"""[^\s!"#%-,./;->@\[-^`{-~]"""
# A block helper's symbol name: its whole path, identifiers joined by ``.``
# or ``/`` (``each-in``, ``my.helper``), opening with a word character
_HELPER_NAME_RE = re.compile(rf"\s*(\w{_ID_CHAR}*(?:[./]{_ID_CHAR}+)*)")
# A block's path as its closer names it: {{#each-in}} ... {{/each-in}}
_PATH_RE = re.compile(r"\s*([^\s}()]+)")
# {{{{raw args}}}}: the body of a raw block is text up to {{{{/raw}}}}
_RAW_OPEN_RE = re.compile(r"\{\{\{\{(?!/)\s*([^}]*?)\s*\}\}\}\}")
# The end of a long comment: --}} or --~}}
_LONG_COMMENT_END_RE = re.compile(r"--~?\}\}")
# An HTML comment, which Glimmer does not read as markup
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
# An angle-bracket tag's start: ``<`` or ``</`` and the tag's name
_ANGLE_TAG_RE = re.compile(r"<(/?)([^\s/>\"'=<]+)")
# What a tag's end is looked for past: a quoted attribute value, or the ``>``
_TAG_PART_RE = re.compile(r"""=\s*(?:"[^"]*"|'[^']*')|>""")
# The block params a tag or block declares: ``as |a b|``
_BLOCK_PARAMS_RE = re.compile(r"\bas\s*\|([^|]*)\|")

_Entry = TypeVar("_Entry")


@dataclass(frozen=True)
class _Tag:
    """One mustache tag: ``body`` is its text between the delimiters, with
    the whitespace-control tildes removed; ``body_at`` is the offset of
    ``body[0]`` in the file. ``closed`` is False for a tag whose ``}}``
    never came. ``raw`` marks a raw block's opener. ``end`` is the offset
    after the text the tag takes from the file (its closing delimiter; a raw
    block's body and closer; for an unclosed tag, up to what follows). A
    comment is a tag with an empty body, which names nothing."""

    start: int
    body: str
    body_at: int
    closed: bool = True
    raw: bool = False
    end: int = 0


def _raw_block(content: str, start: int) -> tuple[_Tag, int] | None:
    """The raw-block opener at ``start`` and the offset after its body, or
    None when no raw opener starts there. A raw block whose closer never
    comes holds nothing back: scanning resumes after the opener."""
    m = _RAW_OPEN_RE.match(content, start)
    if m is None or not m.group(1):
        return None
    name = m.group(1).split()[0]
    close = re.compile(r"\{\{\{\{/\s*" + re.escape(name) + r"\s*\}\}\}\}").search(
        content, m.end())
    end = close.end() if close else m.end()
    return _Tag(start, m.group(1), m.start(1), raw=True, end=end), end


def _comment_end(content: str, at: int) -> int:
    """The offset after the comment whose ``!`` is at ``at``: ``{{!-- --}}``
    ends at ``--}}`` (at the next ``}}`` when that never comes), ``{{! }}``
    at the next ``}}``; a comment that never ends runs to the end."""
    if content.startswith("!--", at):
        m = _LONG_COMMENT_END_RE.search(content, at + 3)
        if m:
            return m.end()
    end = content.find("}}", at)
    return end + 2 if end >= 0 else len(content)


def _tags(content: str) -> Iterator[_Tag]:
    """The mustache tags and comments of ``content`` in source order,
    without escaped mustaches and the text of raw blocks."""
    pos = 0
    while True:
        start = content.find("{{", pos)
        if start < 0:
            return
        if content[start - 1:start] == "\\" and content[start - 2:start] != "\\\\":
            pos = start + 2  # \{{ is text; \\{{ is a backslash, then a tag
            continue
        raw = _raw_block(content, start)
        if raw is not None:
            yield raw[0]
            pos = raw[1]
            continue
        at = start + 2
        if content.startswith("~", at):
            at += 1
        if content.startswith("!", at):
            pos = _comment_end(content, at)
            yield _Tag(start, "", at, end=pos)
            continue
        end = content.find("}}", at)
        following = content.find("{{", at)
        closed = end >= 0 and not 0 <= following < end
        if not closed:
            end = following if following >= 0 else len(content)
        body = content[at:end]
        if body.endswith("~"):
            body = body[:-1]
        pos = end + 2 if closed else end
        yield _Tag(start, body, at, closed, end=pos)


@dataclass(frozen=True)
class _Found:
    """A symbol a tag yields: its kind and name, the scope chain it hashes,
    and the file offsets its span runs between."""

    kind: str
    name: str
    scope: tuple[str, ...]
    start: int
    end: int


@dataclass(frozen=True)
class _Angle:
    """An angle-bracket tag: its name, whether it closes an element
    (``</x>``) or opens one that has content (not ``<x />``), and the block
    params it declares (``<Foo as |a b|>``)."""

    start: int
    name: str
    closing: bool
    opens: bool
    params: frozenset[str]


@dataclass(frozen=True)
class _Invocation:
    """An angle-bracket invocation of a component by name (``<Foo />``,
    ``<Foo::Bar>``), at ``start``."""

    name: str
    start: int


def _block_params(text: str) -> frozenset[str]:
    """The block params ``text`` declares (``as |a b|``), if any."""
    m = _BLOCK_PARAMS_RE.search(text)
    return frozenset(m.group(1).split()) if m else frozenset()


def _angle_tags(content: str, tags: list[_Tag]) -> Iterator[_Angle]:
    """The angle-bracket tags of ``content`` in source order, read from the
    markup alone: the text of the mustache tags, comments and raw blocks
    (``tags``) and of HTML comments is blanked first, so a mustache in an
    attribute (``@a={{x}}``) is no markup. A tag runs to the first ``>``
    past its quoted attribute values (to the end of the file when none)."""
    parts: list[str] = []
    pos = 0
    for tag in tags:
        parts += [content[pos:tag.start], " " * (tag.end - tag.start)]
        pos = tag.end
    parts.append(content[pos:])
    text = _HTML_COMMENT_RE.sub(lambda m: " " * len(m.group(0)), "".join(parts))
    pos = 0
    while (m := _ANGLE_TAG_RE.search(text, pos)) is not None:
        pos = next((part.end() for part in _TAG_PART_RE.finditer(text, m.end())
                    if part.group(0) == ">"), len(text))
        # A name running straight into a mustache (``<List{{x}}``) is built
        # at render time: it keeps the ``{{`` and so names no component.
        name = m.group(2) + ("{{" if content.startswith("{{", m.end()) else "")
        yield _Angle(m.start(), name, bool(m.group(1)),
                     not m.group(1) and text[pos - 2:pos] != "/>",
                     _block_params(text[m.end():pos]))


def _is_component(name: str, local: set[str]) -> bool:
    """Whether a tag invokes a component by its name, as Glimmer reads a
    tag: a name starting with a capital (``Foo``, ``Foo::Bar``) that is no
    path (``F.Input``) and no block param in scope. ``this.x``, ``@arg``
    and a named block (``:body``) start otherwise, as does an HTML or
    custom element (``div``, ``my-element``). A name that runs straight
    into a mustache (``<List{{pascalCase x}}sResponse>`` in a code
    template) is completed at render time, so it names none."""
    return ("A" <= name[0] <= "Z" and "." not in name and "{" not in name
            and name not in local)


def _close(stack: list[tuple[str, _Entry]], name: str) -> None:
    """Pop ``stack`` back to its innermost entry named ``name``; nothing when
    none is open (a stray closer)."""
    names = [n for n, _ in stack]
    if name in names:
        del stack[len(names) - 1 - names[::-1].index(name):]


def _partial_name(body: str, at: int) -> tuple[str, int] | None:
    """The name of the partial whose ``>`` is at ``body[at]`` and the offset
    in ``body`` after it; None when no partial is named there.

    A dynamic partial (``{{> (lookup . 'x')}}``) is named by its whole
    subexpression, whitespace collapsed as in a block's label, up to its
    balanced ``)`` (a ``)`` in a string is text) or to the tag's end when
    that never comes. Read as a static name it was ``(lookup``, so two
    different lookups in one scope tied (WI-tadam).
    """
    dynamic = _DYNAMIC_PARTIAL_RE.match(body, at)
    if dynamic is not None:
        close = find_matching_paren(body, dynamic.end() - 1, quotes="'\"")
        end = close + 1 if close >= 0 else len(body)
        return " ".join(body[dynamic.end() - 1:end].split()), end
    m = _PARTIAL_NAME_RE.match(body, at)
    return (m.group(1), m.end()) if m else None


def _helper(path: str) -> str:
    """``block`` for a built-in block helper, else ``helper``."""
    return "block" if path in _BUILTIN_BLOCKS else "helper"


def _opener(tag: _Tag) -> tuple[str, str, str, str, int] | None:
    """For a block opener, ``(kind, symbol name, closer name, label, name
    end)``; the symbol name is empty when the tag names no symbol. None for
    any other tag."""
    body = tag.body
    if tag.raw:
        name = body.split()[0]
        word = _HELPER_NAME_RE.match(name)
        return (_helper(word.group(1)) if word else "helper",
                word.group(1) if word else "", name, " ".join(body.split()),
                tag.body_at + len(name))
    if body.startswith("#>"):
        partial = _partial_name(body, 1)
        name = partial[0] if partial else ""
        return ("partial", name, name, " ".join(body[1:].split()),
                tag.body_at + (partial[1] if partial else 2))
    if body.startswith("#*"):
        sigil, kinds = 2, _BUILTIN_DECORATORS
    elif body.startswith("#"):
        sigil, kinds = 1, _BUILTIN_BLOCKS
    elif body.startswith("^") and body[1:].strip():
        sigil, kinds = 1, _BUILTIN_BLOCKS
    else:
        return None
    path = _PATH_RE.match(body, sigil)
    word = _HELPER_NAME_RE.match(body, sigil)
    label = " ".join(body[sigil:].split())
    if body[0] != "#" or sigil == 2:
        label = body[sigil - 1] + label
    name = word.group(1) if word else ""
    kind = "block" if name in kinds else "helper"
    return (kind, name, path.group(1) if path else "", label,
            tag.body_at + (word.end() if word else sigil))


def _walk(content: str) -> Iterator[_Found | _Invocation]:
    """The symbols of one file, each with the chain of blocks open at it,
    and its component invocations.

    The stack holds ``(closer name, label)`` for every open block, outermost
    first; see the module docstring for the block rules. ``elements`` holds
    ``(name, block params)`` for every open angle-bracket element, for the
    block params in scope; a closing tag pops back to its element as a
    block closer does. Elements open no scope: they are no hash input."""
    stack: list[tuple[str, str]] = []
    elements: list[tuple[str, frozenset[str]]] = []
    tags = list(_tags(content))
    events: list[_Tag | _Angle] = [*tags, *_angle_tags(content, tags)]
    for tag in sorted(events, key=lambda t: t.start):
        if isinstance(tag, _Angle):
            if tag.closing:
                _close(elements, tag.name)
                continue
            local = {p for _, label in stack for p in _block_params(label)}
            if _is_component(tag.name, local.union(*(p for _, p in elements))):
                yield _Invocation(tag.name, tag.start)
            if tag.opens:
                elements.append((tag.name, tag.params))
            continue
        opener = _opener(tag)
        if opener is not None:
            kind, name, closer, label, name_end = opener
            if name:
                chain = tuple(lab for _, lab in stack) + (label,)
                yield _Found(kind, name, chain, tag.start, name_end)
            if tag.closed and not tag.raw:
                stack.append((closer, label))
            continue
        if tag.body.startswith("/"):
            path = _PATH_RE.match(tag.body, 1)
            if path:
                _close(stack, path.group(1))
            continue
        partial = _partial_name(tag.body, 0)
        if partial:
            yield _Found("partial", partial[0],
                         tuple(lab for _, lab in stack),
                         tag.start, tag.body_at + partial[1])


def _make_symbol_id(path: str, line: int, name: str, kind: str) -> NodeId:
    # Through the factory: a partial name may hold a ':', which the name slot
    # folds to '.' so the id parses back into its five slots (ADR-0036
    # Ruling 1); Symbol.name keeps the name as written.
    return make_symbol_id("handlebars", path, line, line, name, kind)


def find_handlebars_files(
    repo_root: Path, max_files: int | None = None
) -> Iterator[Path]:
    """Yield all Handlebars template files."""
    yield from find_files(
        repo_root, ["*.hbs", "*.handlebars"], max_files=max_files
    )


@register_analyzer("handlebars", supports_max_files=True)
def analyze_handlebars(
    repo_root: Path, max_files: int | None = None
) -> AnalysisResult:
    """Analyze Handlebars templates for partials, blocks, and helpers."""
    # Edge constructions stamp the run's id as origin_run_id (WI-higap).
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    symbols: list[Symbol] = []
    edges: list[Edge] = []

    for hbs_file in find_handlebars_files(repo_root, max_files=max_files):
        try:
            content = hbs_file.read_text(errors="ignore")
        except OSError:  # pragma: no cover
            continue
        # A file whose reading raises is recorded and skipped, not the pass.
        with skipping_failed_file(run, to_relative_path(hbs_file, repo_root), "symbols"):
            path_str = str(hbs_file)
            rel_path = to_relative_path(hbs_file, repo_root)
            # Line starts as str.splitlines counts lines, so lines number as before
            lines = content.splitlines(keepends=True)
            starts = [0]
            for text in lines:
                starts.append(starts[-1] + len(text))

            for found in _walk(content):
                index = bisect.bisect_right(starts, found.start) - 1
                line_num = index + 1
                if isinstance(found, _Invocation):
                    # The edge an unimported Vue or Svelte component tag emits:
                    # Glimmer resolves a component by its name at run time.
                    edges.append(Edge.create(
                        src=make_file_id("handlebars", rel_path),
                        dst=make_symbol_id("handlebars", f"component:{found.name}",
                                           0, 0, found.name, "component"),
                        edge_type="imports",
                        line=line_num,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="import",
                        is_resolved=False,
                        meta={"source_path": rel_path, "component_name": found.name},
                    ))
                    continue
                start_col = found.start - starts[index]
                # A span stays on its opening line (the node id names one line)
                end_col = min(found.end, starts[index] + len(lines[index].rstrip("\r\n"))) \
                    - starts[index]
                symbols.append(Symbol(
                    id=_make_symbol_id(path_str, line_num, found.name, found.kind),
                    stable_id=scoped_stable_id(
                        kind=found.kind, lang="handlebars", path=rel_path,
                        name=found.name, scope=found.scope,
                    ),
                    name=found.name,
                    kind=found.kind,
                    language="handlebars",
                    path=path_str,
                    span=Span(start_line=line_num, end_line=line_num,
                              start_col=start_col, end_col=end_col),
                    origin=PASS_ID,
                    origin_run_id="",
                ))

    # Two same-name declarations on one line are two symbols with one location
    # id: the later takes its ``@<column>`` (ADR-0036 Ruling 1).
    distinguish_same_line_ids(symbols)
    return AnalysisResult(symbols=symbols, edges=edges, usage_contexts=[], run=run)
