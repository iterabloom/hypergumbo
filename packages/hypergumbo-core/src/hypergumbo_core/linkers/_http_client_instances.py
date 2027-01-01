# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker helper: HTTP requests made through a client OBJECT.

``const api = axios.create({baseURL: '/api'}); api.get('/orders')`` is a
request, and neither the object's name nor the call says so: ``api.get`` is
also a cache read. ``http`` reads calls on a library's own name; this module
gives it the calls on an object the library made, each with the URL the
library would ask for.

The receiver is known by where it COMES FROM, never by its name
----------------------------------------------------------------
The graph states each unresolved call with the position of its callee
(``callee_token``) and what it knows of the receiver. From these:

- **axios**: the calls of ``create`` the graph files under ``axios`` say where
  instances are made. The declaration around one names it: ``const api =``,
  ``this.api =``, a class field, ``let api;`` given a value once, ``export
  default``, ``module.exports =``. An importer reaches it through the file's
  import table (``ImportScope``), the names of its export clause and the
  re-exports it passes, a barrel file or ``export default api`` included; an
  anonymous default through the ``imports`` edge of the import's line. A
  parameter declared ``AxiosInstance`` is an instance whose base is not known.
- **Angular**: a member or parameter the graph types ``HttpClient``, in a file
  that imports it from ``@angular/common/http``, or one made by
  ``inject(HttpClient)``.
- **Python**: ``requests.Session`` / ``session()``, ``httpx.Client`` /
  ``AsyncClient``, ``aiohttp.ClientSession``: the module slot of the stub, or
  the callable that made the receiver (``_client_source``, shared with the
  in-process client linker, which keeps every ``httpx`` client built with an
  application).

A name bound to anything else as well is not read, nor is a parameter with no
type or an instance chosen by a condition. In JS / TS, where two functions of
a file may each declare ``const http``, a name whose every binding makes the
same client with the same base is that client, and one parameter of that name
leaves it unread in the whole file. A field is one name in one class: another
class's field of that name is another object. A file that makes a client for a
name and does not settle which gives none: its declared type (``AxiosInstance``)
would only say that the base is not known, and the base is written there.

The graph holds one call for two of the same callee on one line
(``Promise.all([api.get(a), api.get(b)])``), so the others are read beside it.

The URL
-------
Every URL is brought to one form, a template whose parts not known are
``${...}`` slots, and folded as the HTTP linker folds a template literal, so a
base that is not a literal (``import.meta.env.VITE_API_URL``) counts as
``${API}`` does in ``fetch(`${API}/orders`)``: the host. A name is read through
one constant of the file, one imported constant (JS / TS) or one class field
that is given a string and nothing else; options through one constant object.
Of a base chosen from alternatives the one written is read (``env.URL ||
'/api'``, ``dev ? 'http://localhost/api' : '/api'``); two with different paths
are not a base, nor are two that the client is given one after the other
(``api.defaults.baseURL =``). A verb call's own ``baseURL`` replaces it.

Base and URL are joined with one slash between them, and an absolute URL
leaves the base out. For ``httpx`` this is ``Client._merge_url`` (0.29) as
installed. For axios it is the rule of its ``combineURLs`` and
``isAbsoluteURL``, stated here from its documentation and not run: no copy of
axios was at hand. ``requests`` has no base. How ``aiohttp`` joins a base that
has a path was not checked either, so such a base gives no edge.

A URL that begins with an unread part is not joined to a base (``api.get(url)``
may be any path below it), and one with no literal segment names no route.

What it does not read
---------------------
No edge for any of these, in both languages: interceptors; wrappers
(``apiFetch(..)``) and instances a factory function returns; a URL held in a
local variable or chosen by a condition; a relative URL with no base (the
page's address is its base); a client inherited from a base class.

In JS / TS: any call in a component file (``.vue``, ``.svelte``); an instance
reached through a namespace import (``import * as m``), ``exports.api =``, a
static field, a cast (``(api as any)``), a framework's container
(``globalProperties``, a React context, ``TestBed.inject``) or a file that
passes on an anonymous default export (``export { default } from``); an
instance called in the file that makes it (``api({url})``);
``HttpClient.request``; axios's ``postForm`` and its like; a base set through
``axios.defaults``.

In Python: a client imported from another module, an imported constant, a
client an enclosing function holds, one held as a class attribute or typed as
one of several (``Session | None``), one whose ``base_url`` is assigned after
it is made, and one on ``httpx.MockTransport``, which calls nothing.

Read, and wrong when it happens: a ``baseURL`` changed in a third file, neither
the one that makes the instance nor the one that calls it, leaves the edge at
the base it was made with.

ky, got, ofetch and the clients of other languages are not covered.
"""

from __future__ import annotations

import ast
import re
from bisect import bisect_right
from collections import defaultdict
from functools import cached_property
from pathlib import Path
from typing import Callable, Iterator, NamedTuple

from ..ir import Edge, Symbol, callee_tokens, target_module_slot
from ..taxonomy import JS_TS_LANGUAGES
from ..type_visibility import declaring_files
from ._client_source import HTTPX_TYPES, UNKNOWN_PART, ClientSource, parse_client_source
from ._name_args import (
    KIND_CONSTANT,
    KIND_LITERAL,
    KIND_UNRESOLVED,
    ConstantResolver,
    is_bound_in,
)
from ._text_filters import js_ts_language_from_path, read_masked_source
from .http import (
    _FETCH_OPTIONS_SPAN,
    JS_AXIOS_PATTERN,
    JS_AXIOS_TEMPLATE_PATTERN,
    METHOD_NOT_READ,
    HttpClientCall,
    _after_js_literal,
    _fetch_method,
    _fold_template_literal,
    _next_at_level,
    _stated_method,
    _top_level_properties,
)
from .method_call_recovery import parse_unresolved_name
from .registry import LinkerContext

_VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
#: The method that takes the verb as an argument.
_ANY_VERB = "request"
_REQUESTS = _VERBS | {_ANY_VERB}
#: The verbs whose second argument is the body and the third the options.
_WITH_A_BODY = frozenset({"post", "put", "patch"})

#: The callable that makes a JS / TS client, as the graph files its call, and
#: the library the client is of.
_JS_MAKERS = {
    ("axios", "create"): "axios",
    ("@angular/core", "inject"): "@angular/common/http",
}
_PYTHON_MAKERS = frozenset({
    "requests.Session", "requests.session", "requests.sessions.Session",
    "aiohttp.ClientSession", *HTTPX_TYPES,
})
_PYTHON_MAKER_NAMES = frozenset(name.rpartition(".")[2] for name in _PYTHON_MAKERS)

#: How far around a call the rest of its line is read.
_STATEMENT_SPAN = 2_000

#: A base, or a whole URL, that is not known.
_UNREAD = "${unread}"

_ABSOLUTE_URL = re.compile(r"(?:[a-z][a-z\d+.\-]*:)?//", re.IGNORECASE)
_ORIGIN = re.compile(r"(?:https?://[^/]*)?")
#: A slot, kept, or the query string or fragment, left out.
_SLOT_OR_QUERY = re.compile(r"(\$\{[^}]*\})|[?#].*", re.DOTALL)

_NAME = r"[A-Za-z_$][\w$]*"
_JS_CONSTANT = re.compile(rf"(?:this\.)?{_NAME}")
#: The receiver of a member call, read back from the method's name.
_JS_RECEIVER = re.compile(
    rf"(?<![\w$.])(?P<name>{_NAME}|this\.#?{_NAME})\s*[?!]?\.\s*\Z")
#: The opening parenthesis of a call, past its type arguments.
_JS_ARGUMENTS = re.compile(
    r"\s*(?:<(?:[^<>()]|<(?:[^<>()]|<[^<>()]*>)*>)*>)?\s*\(\s*")
#: What stands before a name that begins a statement or a class member.
_BEGINNING = (
    r"(?:^|(?<=[;{}]))[ \t]*(?:(?:private|public|protected|readonly|static|override)\s+)*")
#: What an expression that makes a client is assigned to, read back from it.
#: ``name`` with no word before it is a class field or a plain assignment.
_JS_MADE_FOR = re.compile(
    rf"""(?:\bexport\s+default|\bmodule\.exports\s*=
        |(?:\b(?P<local>const|let|var)\s+|\b(?P<field>this\.)|{_BEGINNING})
         (?P<name>\#?{_NAME})\s*(?P<type>:[^=;\n]+)?=)
        \s*(?:{_NAME}\s*\.\s*)?\Z""",
    re.VERBOSE | re.MULTILINE,
)
#: One term of a sum: a string, a template's opening, or an operand with no
#: operator outside its brackets.
_JS_TERM = re.compile(
    r"""\s*(?:(['"])(?P<text>(?:(?!\1)[^\\\n])*)\1|(?P<template>`)
        |(?P<other>(?:[\w$.!]|\([^()]*\)|\[[^\[\]]*\])+))""",
    re.VERBOSE,
)
_JS_PLUS = re.compile(r"\s*(?:\+|\Z)")
#: What parts an expression into alternatives, and what is stepped over.
_JS_CHOICE_MARK = re.compile(r"""\|\||\?\?|\?(?!\.)|[:'"`({\[]""")
_AXIOS_IMPORT = re.compile(
    rf"""\bimport\s+({_NAME})[^;'"]*['"]axios['"]
        |\b({_NAME})\s*=\s*require\(\s*['"]axios['"]""", re.VERBOSE)
#: The name of a default import, or of a whole module ``require`` gives.
_DEFAULT_IMPORT = re.compile(
    rf"\bimport\s+(?:type\s+(?!from\b))?({_NAME})(?=\s*(?:,|from\b))"
    rf"|(?:\b(?:const|let|var)\s+)?(?<![\w$.])({_NAME})\s*=\s*require\([^()]*\)(?!\s*[.(\[])")
#: The names a file exports under a clause of its own, not from another file.
_EXPORT_CLAUSE = re.compile(r"\bexport\s*\{([^{}]*)\}(?!\s*from\b)")
#: A parenthesis with none inside it, before what a parameter list is before:
#: an arrow or a body, past a return type. For text whose runs of blanks are one
#: blank each: a long run is read again from each place in it.
_JS_PARAMETERS = re.compile(
    r"(?<![\w$])(?P<head>[\w$]*)\s*\((?P<list>[^()]*)\)(?=(?P<body>\s*(?::[^=;{}()]*)?(?:=>|\{))?)")
_JS_NO_FUNCTION = frozenset({"if", "for", "while", "switch", "with", "return", "catch", "await"})
#: A name such a list binds: not one it calls or takes a member of.
_JS_PARAMETER = re.compile(rf"(?<![\w$.])({_NAME})(?=\s*(?:[?:=,}}\]]|\Z))")

#: The declared types whose instances are clients, and the module each is
#: imported from.
_JS_CLIENT_TYPES = {
    "HttpClient": "@angular/common/http", "AxiosInstance": "axios", "AxiosStatic": "axios"}

#: A stretch of a file: the class a field belongs to. The whole file for a
#: field of no class.
_Scope = tuple[int, int]


class _Client(NamedTuple):
    """A client as read."""

    #: The library that makes it (in Python, the callable).
    library: str
    #: Its base URL as a template, ``""`` for none.
    base: str
    #: The type its declaration states, as written.
    declared: str = ""


class _Made(NamedTuple):
    """One expression that makes a client, and the declaration around it."""

    client: _Client | None
    begin: int
    end: int


#: A request as read: the index of the method's name, the line of the call,
#: the method, the URL as a template and as written, and whether what is
#: written is one name.
_Request = tuple[int, int, str, str, str, bool]


def _joined(base: str, url: str) -> str:
    """The URL a client with ``base`` asks for (module docstring)."""
    if not base or _ABSOLUTE_URL.match(url):
        return url
    if url.startswith("${"):
        return _UNREAD
    return f"{base.rstrip('/')}/{url.lstrip('/')}" if url else base


def _folded(template: str) -> tuple[str, str]:
    """The URL a template states and how it is known (its ``url_type``)."""
    template = _SLOT_OR_QUERY.sub(lambda found: found.group(1) or "", template)
    if "${" not in template:
        return template, KIND_LITERAL
    host_end = _ORIGIN.match(template).end()  # type: ignore[union-attr]  # it matches ""
    path, kind = _fold_template_literal(template[host_end:], {})
    if all(segment.startswith("{") for segment in path.split("/") if segment):
        return template, KIND_UNRESOLVED
    return template[:host_end] + path, kind


def _alternatives(written: str) -> list[str]:
    """The values an expression chooses from: the default of ``x || value``
    and ``x ?? value``, both arms of ``c ? a : b``; none for any other."""
    marks: list[re.Match[str]] = []
    at = 0
    while (mark := _JS_CHOICE_MARK.search(written, at)) is not None:
        if mark.group() in "'\"`":
            at = _after_js_literal(written, mark.start(), len(written))
        elif mark.group() in "({[":
            at = _next_at_level(written, mark.end(), len(written), commas=False) + 1
        else:
            marks.append(mark)
            at = mark.end()
        if at <= 0:
            return []
    kinds = [mark.group() for mark in marks]
    if kinds and set(kinds) <= {"||", "??"}:
        return [written[marks[-1].end():]]
    if kinds == ["?", ":"]:
        return [written[marks[0].end():marks[1].start()], written[marks[1].end():]]
    return []


def _written_property(properties: list[str], key: str) -> str:
    """The expression a property of an object literal is given, ``""`` for
    none. The last writer wins, and what a spread or a computed key writes is
    not known."""
    value = ""
    for written in properties:
        stated = re.match(rf"""(?:{key}|'{key}'|"{key}")\s*(?::|\Z)""", written)
        if stated:
            value = written[stated.end():].strip() or key
        elif written.startswith(("...", "[")):
            value = _UNREAD
    return value


def template_of(written: str, value: Callable[[str], str]) -> str:
    """An expression as one template: a string, a template literal, a name, or
    a sum of those. ``value`` gives the text of each part that is no string;
    an expression of any other form is :data:`_UNREAD`."""
    parts: list[str] = []
    index = 0
    while index < len(written):
        term = _JS_TERM.match(written, index)
        if term is None:
            return _UNREAD
        index = term.end()
        if term["template"]:
            index = _after_js_literal(written, term.start("template"), len(written))
            if index < 0:
                return _UNREAD
            parts.extend(_template_parts(written[term.end():index - 1], value))
        else:
            parts.append(term["text"] if term["other"] is None else value(term["other"]))
        plus = _JS_PLUS.match(written, index)
        if plus is None:
            return _UNREAD
        index = plus.end()
    return "".join(parts)


def _template_parts(inside: str, value: Callable[[str], str]) -> Iterator[str]:
    """The text and the slots of a template literal, a slot that holds a
    template of its own included."""
    index = 0
    while (slot := inside.find("${", index)) >= 0:
        yield inside[index:slot]
        index = _next_at_level(inside, slot + 2, len(inside), commas=False) + 1
        yield value(inside[slot + 2:index - 1].strip())
    yield inside[index:]


class _SourceText:
    """A file's masked text, by the positions the graph states."""

    def __init__(self, path: str, text: str) -> None:
        self.path = path
        self.text = text
        self._line_starts = [0, *(found.end() for found in re.finditer("\n", text))]
        self._one_byte_each = text.isascii()

    def offset(self, line: int, column: int = 0) -> int:
        """The index of a position whose column counts bytes, as a token's does."""
        start = self._line_starts[min(line, len(self._line_starts)) - 1]
        if self._one_byte_each:
            return start + column
        before = self.text[start:start + column].encode()[:column]
        return start + len(before.decode("utf-8", "ignore"))

    def line(self, offset: int) -> int:
        return bisect_right(self._line_starts, offset)

    def line_around(self, offset: int) -> _Scope:
        """Where the line of a position begins and ends, as far as a reader
        of one statement needs: a minified file is one line."""
        line = self.line(offset)
        after = self._line_starts[line] if line < len(self._line_starts) else len(self.text)
        return (max(self._line_starts[line - 1], offset - _STATEMENT_SPAN),
                min(after, offset + _STATEMENT_SPAN))


class _JsFile(_SourceText):
    """A JS / TS file, with the readers its calls and declarations need.

    What a call asks of the whole file is read once and kept: a file may hold
    thousands of calls."""

    def __init__(self, path: str, text: str, symbols: list[Symbol]) -> None:
        super().__init__(path, text)
        self.language = js_ts_language_from_path(Path(path))
        self._constants = ConstantResolver(text, self.language)
        self._field_constants: dict[tuple[_Scope, str], str | None] = {}
        self._only_imported: dict[str, bool] = {}
        self._classes: list[_Scope] = []
        #: The line and the name of each class field.
        self.fields: set[tuple[int, str]] = set()
        for symbol in symbols:
            if symbol.span is None:  # pragma: no cover - the analyzer states every span
                continue
            if symbol.kind == "class":
                self._classes.append((
                    self.offset(symbol.span.start_line, symbol.span.start_col),
                    self.offset(symbol.span.end_line, symbol.span.end_col)))
            elif symbol.kind == "field":
                self.fields.add((symbol.span.start_line, symbol.name.rpartition(".")[2]))
        self._classes.sort()

    def class_at(self, offset: int) -> _Scope:
        """The innermost class around a position, else the whole file."""
        for index in range(bisect_right(self._classes, (offset, len(self.text))) - 1, -1, -1):
            if offset < self._classes[index][1]:
                return self._classes[index]
        return 0, len(self.text)

    def arguments_at(self, after_name: int) -> int:
        """Where the arguments of the call whose callee ends at ``after_name``
        begin; ``-1`` when no call does."""
        opened = _JS_ARGUMENTS.match(self.text, after_name)
        return opened.end() if opened else -1

    def arguments(self, at: int) -> list[tuple[int, str]]:
        """Each argument of the call whose arguments begin at ``at``: where it
        begins and what is written; none when their end is not found."""
        found: list[tuple[int, str]] = []
        limit = min(len(self.text), at + _FETCH_OPTIONS_SPAN)
        while (end := _next_at_level(self.text, at, limit)) >= 0:
            written = self.text[at:end]
            if written.strip():
                found.append((end - len(written.lstrip()), written.strip()))
            if self.text[end] != ",":
                return found
            at = end + 1
        return []

    def options(self, at: int) -> list[str] | None:
        """The properties of the object literal that begins at ``at``."""
        if not self.text.startswith("{", at):
            return None
        return _top_level_properties(
            self.text, at, min(len(self.text), at + _FETCH_OPTIONS_SPAN))

    def value_end(self, at: int) -> int:
        """Where the call whose arguments begin at ``at`` ends, when it is a
        whole value: nothing is done with its result; else ``-1``."""
        end = _next_at_level(self.text, at, len(self.text), commas=False)
        if end < 0 or re.match(r"\)\s*[.?|&(\[]", self.text[end:end + 80]):
            return -1
        return end + 1

    def is_bound_beside(self, name: str, read: list[_Scope]) -> bool:
        """Whether the file binds ``name`` anywhere but in the stretches a
        caller read, or in a declaration that gives it no value."""
        n = re.escape(name)
        read = read + [found.span() for found in re.finditer(
            rf"\b(?:let|var)\s+{n}\s*(?::[^=;\n]+)?(?=[;\n])", self.text)]
        rest = list(self.text)
        for begin, end in read:
            rest[begin:end] = " " * (end - begin)
        return name in self._nested_parameters or is_bound_in("".join(rest), name, self.language)

    @cached_property
    def _nested_parameters(self) -> frozenset[str]:
        """The names bound by a parameter list that holds parentheses of its
        own (``(cb = (x) => x, name) =>``): read from the inside out, each
        pair made one blank once what is in it has been read. A bundle is one
        pair around a megabyte: as many blanks as it has characters would take
        the square of that to search."""
        names: set[str] = set()
        text, inside = re.sub(r"\s+", " ", self.text), 1
        while inside:
            for found in _JS_PARAMETERS.finditer(text):
                if found["body"] and found["head"] not in _JS_NO_FUNCTION:
                    names.update(_JS_PARAMETER.findall(found["list"]))
            text, inside = re.subn(r"\s*\([^()]*\)\s*", " ", text)
        return frozenset(names)

    def field_bindings(self, name: str, scope: _Scope) -> list[int]:
        """Where a class gives its field ``name`` a value: the index just past
        each ``=``."""
        written = re.compile(
            rf"(?:\bthis\.|{_BEGINNING}){re.escape(name)}\s*(?::[^=;\n]+)?=(?![=>])", re.MULTILINE)
        return [found.end() for found in written.finditer(self.text, *scope)
                if self.class_at(found.start()) == scope]

    def constant(self, name: str, at: int) -> str | None:
        """The string a constant of the file, or a field given nothing else
        (``this.path``) by the class around ``at``, holds."""
        if not name.startswith("this."):
            return self._constants.resolve(name)
        key = self.class_at(at), name[len("this."):]
        if key not in self._field_constants:
            values = self.field_bindings(key[1], key[0])
            held = re.compile(
                r"""\s*(['"`])([^'"`\\\n$]*)\1\s*;?\s*$""", re.MULTILINE,
            ).match(self.text, values[0]) if len(values) == 1 else None
            self._field_constants[key] = held.group(2) if held else None
        return self._field_constants[key]

    def constant_object(self, name: str) -> int:
        """Where the object literal a constant of the file holds begins;
        ``-1`` when the name holds anything else, or its base is assigned."""
        n = re.escape(name)
        held = [found.span() for found in re.finditer(
            rf"^(?:export\s+)?const\s+{n}\s*(?::[^=\n]+)?=\s*(?=\{{)", self.text, re.MULTILINE)]
        if len(held) != 1 or self.is_bound_beside(name, held) or re.search(
                rf"(?<![\w$.]){n}\.baseURL\s*=(?!=)", self.text):
            return -1
        return held[0][1]

    def constant_expression(self, name: str) -> str:
        """What a constant of the file is given, ``""`` for a name bound
        otherwise too."""
        held = list(re.finditer(
            rf"^(?:export\s+)?const\s+{re.escape(name)}\s*(?::[^=\n]+)?="
            r"\s*((?:[^;\n]|\n(?=\s*(?:\|\||\?|:)))*)", self.text, re.MULTILINE))
        if len(held) != 1 or self.is_bound_beside(name, [held[0].span()]):
            return ""
        return held[0][1]

    @cached_property
    def client_types(self) -> frozenset[str]:
        """The client types the file imports from the library that has them."""
        return frozenset(
            name for name, module in _JS_CLIENT_TYPES.items()
            if re.search(rf"""\bimport\b[^;'"]*\b{name}\b[^;'"]*['"]{module}['"]""", self.text))

    @cached_property
    def axios_names(self) -> frozenset[str]:
        """The names the file has the library itself under."""
        return frozenset(a or b for a, b in _AXIOS_IMPORT.findall(self.text))

    def is_default_import(self, name: str) -> bool:
        """Whether ``name`` is a default import all over the file. The graph
        files a call on a parameter of that name under the import too."""
        if name not in self._only_imported:
            stretch = self.default_imports.get(name)
            self._only_imported[name] = (
                stretch is not None and not self.is_bound_beside(name, [stretch]))
        return self._only_imported[name]

    @cached_property
    def default_imports(self) -> dict[str, _Scope]:
        """The stretch that binds each default import."""
        return {found[1] or found[2]: found.span() for found in _DEFAULT_IMPORT.finditer(self.text)}

    @cached_property
    def exported_as(self) -> dict[str, str]:
        """The name in the file of each thing an export clause names."""
        names: dict[str, str] = {}
        for clause in _EXPORT_CLAUSE.finditer(self.text):
            for item in clause[1].split(","):
                words = item.split()
                if words:
                    names[words[-1]] = words[-3] if words[-2:-1] == ["as"] else words[-1]
        return names


class ClientInstances:
    """The requests a run's files make through a client object."""

    def __init__(self, ctx: LinkerContext) -> None:
        self._root = ctx.repo_root
        self._scopes = ctx.import_scopes
        self._files: dict[str, _JsFile] = {}
        self._made: dict[str, dict[tuple[_Scope | None, str], _Client | None]] = {}
        #: The client each import gives, by the importer and the name.
        self._imported: dict[tuple[str, str], _Client | None] = {}
        #: What each file calls by the name of a default import.
        self._called: dict[str, list[tuple[str, _Client]]] = {}
        #: The unresolved calls of each file, and those that make a JS client.
        self._stubs: dict[str, list[Edge]] = defaultdict(list)
        self._makers: dict[str, list[Edge]] = defaultdict(list)
        #: The file an ``imports`` edge reaches, by importer and line.
        self._imported_file: dict[tuple[str, int], str] = {}
        self._by_id: dict[str, Symbol] = {}
        #: The classes and the fields of each JS / TS file.
        self._members: dict[str, list[Symbol]] = defaultdict(list)
        for symbol in ctx.symbols:
            self._by_id[symbol.id] = symbol
            if symbol.kind in ("class", "field") and symbol.language in JS_TS_LANGUAGES:
                self._members[symbol.path].append(symbol)
        for edge in ctx.edges:
            caller = self._by_id.get(edge.src)
            if caller is None:
                continue
            if edge.edge_type == "imports":
                target = self._by_id.get(edge.dst)
                if target is not None and target.kind == "file":
                    self._imported_file[caller.path, edge.line] = target.path
            elif edge.edge_type == "calls" and not edge.is_resolved:
                self._stubs[caller.path].append(edge)
                module = target_module_slot(edge.dst, edge.dst_ref)
                if (module, parse_unresolved_name(edge.dst)) in _JS_MAKERS:
                    self._makers[caller.path].append(edge)

    def requests_in(self, file_path: Path, content: str) -> dict[int, HttpClientCall]:
        """The requests of a file, by the index in ``content``, its masked
        text, of the method's name."""
        path = str(file_path.relative_to(self._root))
        python = file_path.suffix == ".py"
        if path not in self._stubs:
            return {}
        if python:
            requests = self._python_requests(file_path, _SourceText(path, content))
        else:
            if path not in self._files:
                self._files[path] = _JsFile(path, content, self._members[path])
            file = self._files[path]
            requests = (found for stub in self._stubs[path] for found in self._js_requests(file, stub))
        calls: dict[int, HttpClientCall] = {}
        for at, line, method, template, written, constant in requests:
            url, kind = _folded(template)
            if kind == KIND_UNRESOLVED:
                url = " ".join(written.split())[:80]
            elif kind == KIND_LITERAL and constant:
                kind = KIND_CONSTANT
            calls[at] = HttpClientCall(
                method=method.upper(), url=url, line=line, file_path=str(file_path),
                language="python" if python else js_ts_language_from_path(file_path),
                url_type=kind)
        return calls

    # -- JavaScript / TypeScript ------------------------------------------

    def _js_requests(self, file: _JsFile, stub: Edge) -> Iterator[_Request]:
        """The requests one unresolved call of a file stands for."""
        name = parse_unresolved_name(stub.dst) or ""
        if name == "default":
            # ``axios({..})``: the stub says the line, and names no token.
            line = file.line_around(file.offset(stub.line))
            for called, (_library, base, _declared) in self._called_by_default(file):
                for at in self._calls_of(file, "", called, line):
                    yield from self._js_config_request(file, at, at + len(called), at, base)
            return
        verb = name in _REQUESTS
        if not verb and not self._may_be_imported(file, name):
            return
        for token in callee_tokens(stub) or []:
            at = file.offset(*token)
            owner = _JS_RECEIVER.search(file.text, max(0, at - 200), at)
            if owner is None and file.text[max(0, at - 200):at].rstrip().endswith("."):
                continue
            held = owner["name"] if owner else ""
            client = (self._js_client(file, stub, owner) if owner and verb
                      else None if owner else self._js_imported(file, name))
            if client is None:
                continue
            for place in self._alike(file, held, name, at):
                begin = place
                if held:
                    begin = _JS_RECEIVER.search(  # type: ignore[union-attr]  # it was just read
                        file.text, max(0, place - 200), place).start()
                if not held or name == _ANY_VERB:
                    if client.library == "axios":
                        yield from self._js_config_request(
                            file, place, place + len(name), begin, client.base)
                else:
                    yield from self._js_verb_request(file, name, place, begin, client)

    def _alike(self, file: _JsFile, held: str, name: str, at: int) -> list[int]:
        """The call at ``at`` and those of the same callee on its line: the
        graph holds one of them."""
        return sorted({at, *self._calls_of(file, held, name, file.line_around(at))})

    @staticmethod
    def _calls_of(file: _JsFile, held: str, name: str, within: _Scope) -> list[int]:
        """Where ``name`` is called on ``held`` in a stretch of a file, when no
        name there is bound again (``xs.map((api) => api.get(u))``)."""
        n = re.escape(name)
        receiver = rf"{re.escape(held)}\s*[?!]?\.\s*" if held else ""
        found = re.compile(rf"(?<![\w$.]){receiver}(?P<name>{n})(?=\s*[<(])").finditer(
            file.text, *within)
        places = [call.start("name") for call in found]
        if len(places) > 1 and is_bound_in(
                file.text[within[0]:within[1]], held or name, file.language):
            return []
        return places

    def _js_verb_request(
        self, file: _JsFile, verb: str, at: int, start: int, client: _Client,
    ) -> Iterator[_Request]:
        """The request of ``client.get(url, config)``."""
        opened = file.arguments_at(at + len(verb))
        arguments = file.arguments(opened) if opened >= 0 else []
        if not arguments:
            return
        base = client.base
        config = 2 if verb in _WITH_A_BODY else 1
        if client.library == "axios" and len(arguments) > config:
            properties = file.options(arguments[config][0]) or []
            base = self._js_property(
                file, [p for p in properties if not p.startswith(("...", "["))], "baseURL", base, at)
        place, written = arguments[0]
        yield (at, file.line(start), verb, _joined(base, self._js_template(file, written, place)),
               written, _JS_CONSTANT.fullmatch(written) is not None)

    def _js_config_request(
        self, file: _JsFile, at: int, after: int, start: int, base: str,
    ) -> Iterator[_Request]:
        """The request of ``axios(config)``, ``axios(url, config)`` and the
        same through ``request``; none when the config is not written there."""
        arguments = file.arguments_at(after)
        properties = file.options(arguments)
        if properties is not None:
            method = _stated_method(properties, "GET")
            url = self._js_property(file, properties, "url", _UNREAD, at)
            base = self._js_property(file, properties, "baseURL", base, at)
            yield at, file.line(start), method, _joined(base, url), url, False
        elif arguments >= 0 and file.text[arguments] in "'\"`":
            for _place, written in file.arguments(arguments)[:1]:
                yield (at, file.line(start), _fetch_method(file.text, arguments),
                       _joined(base, self._js_template(file, written, at)), written, False)

    def _js_client(self, file: _JsFile, stub: Edge, owner: re.Match[str]) -> _Client | None:
        """The client a member call's receiver is, or ``None``."""
        name, meta = owner["name"], stub.meta or {}
        declared = meta.get("receiver_type_hint")
        is_field = name.startswith("this.")
        made = self._made_in(file.path)
        key = file.class_at(owner.start()) if is_field else None, name
        if key in made:
            client = made[key]
            # A parameter of the name has its own type; a field has this one.
            if (client is None or is_field or not declared or declared in _JS_CLIENT_TYPES
                    or declared in client.declared):
                return client
            return None
        if declared:
            if declared not in file.client_types:
                return None
            return _Client(_JS_CLIENT_TYPES[declared], "" if declared == "HttpClient" else _UNREAD)
        of_axios = target_module_slot(stub.dst, stub.dst_ref) == "axios"
        if of_axios and self._is_of_the_repo(file, name):
            return self._js_imported(file, name) if file.is_default_import(name) else None
        if of_axios:
            # The library itself. ``http`` reads what is called on its name.
            read = any(pattern.match(file.text, owner.start())
                       for pattern in (JS_AXIOS_PATTERN, JS_AXIOS_TEMPLATE_PATTERN))
            return None if read else _Client("axios", "")
        if meta.get("qualifier") == name or not self._is_named_import(file, name):
            return self._js_imported(file, name)
        return None

    def _is_named_import(self, file: _JsFile, name: str) -> bool:
        scope = self._scopes.get(file.path)
        return scope is not None and scope.named(name) is not None

    def _is_of_the_repo(self, file: _JsFile, name: str) -> bool:
        """Whether a file of the repository gives ``name``: ``./axios`` and the
        library are one module name in the graph."""
        scope = self._scopes.get(file.path)
        bound = scope.named(name) if scope else None
        stretch = file.default_imports.get(name)
        return (bound is not None and bound.module in self._scopes) or (
            stretch is not None and (file.path, file.line(stretch[0])) in self._imported_file)

    def _may_be_imported(self, file: _JsFile, name: str) -> bool:
        return name in file.default_imports or self._is_named_import(file, name)

    def _js_imported(self, file: _JsFile, name: str) -> _Client | None:
        """The client an import binds ``name`` to, its base assigned again by
        the importing file included."""
        key = file.path, name
        if key not in self._imported:
            client = self._js_from_import(file, name)
            self._imported[key] = client and self._js_rebased(file, None, name, client)
        return self._imported[key]

    def _js_from_import(self, file: _JsFile, name: str) -> _Client | None:
        scope = self._scopes.get(file.path)
        bound = scope.named(name) if scope else None
        if bound is None:
            return self._js_default(file, name)
        found = declaring_files(
            bound.module, bound.name,
            lambda path, exported: self._js_exported(path, exported) is not None, self._scopes)
        return self._js_exported(*found[0]) if len(found) == 1 else None

    def _js_exported(self, path: str, name: str) -> _Client | None:
        """The client a file makes and exports as ``name``: under a name of
        its own when an export clause gives it one."""
        made = self._made_in(path)
        return made.get((None, self._files[path].exported_as.get(name, name))) if made else None

    def _js_default(self, file: _JsFile, name: str) -> _Client | None:
        """The client of a default export that is no declaration, which no
        import table holds."""
        if not file.is_default_import(name):
            return None
        line = file.line(file.default_imports[name][0])
        module = self._imported_file.get((file.path, line))
        return self._made_in(module).get((None, "default")) if module else None

    def _called_by_default(self, file: _JsFile) -> list[tuple[str, _Client]]:
        """The names a call of a module's default export can be written as, and
        the client each is: the library, or an instance with no name."""
        if file.path not in self._called:
            self._called[file.path] = [
                *((name, _Client("axios", "")) for name in sorted(file.axios_names)),
                *((name, client) for name in file.default_imports if name not in file.axios_names
                  and (client := self._js_imported(file, name)) and client.library == "axios"),
            ]
        return self._called[file.path]

    def _made_in(self, path: str) -> dict[tuple[_Scope | None, str], _Client | None]:
        """The clients a file makes, by the name each is held under (``api``,
        ``default``, or ``this.api`` with its class); ``None`` for a name that
        holds a client and something else, or two clients."""
        if path in self._made or path not in self._makers:
            return self._made.setdefault(path, {})
        clients = self._made[path] = {}
        file = self._js_file(path)
        found: dict[tuple[_Scope | None, str], list[_Made]] = defaultdict(list)
        for stub in self._makers[path]:
            maker = parse_unresolved_name(stub.dst) or ""
            library = _JS_MAKERS[target_module_slot(stub.dst, stub.dst_ref), maker]
            places: set[int] = set()
            for token in callee_tokens(stub) or []:
                at = file.offset(*token)
                owner = _JS_RECEIVER.search(file.text, max(0, at - 200), at)
                if owner is None or not self._is_of_the_repo(file, owner["name"]):
                    places.update(self._alike(file, owner["name"] if owner else "", maker, at))
            for at in sorted(places):
                if (made := self._js_making(file, library, at, at + len(maker))) is not None:
                    found[made[0]].append(made[1])
        for (scope, name), makings in found.items():
            if scope is not None:
                other = len(file.field_bindings(name[len("this."):], scope)) != len(makings)
            else:
                other = file.is_bound_beside(name, [(made.begin, made.end) for made in makings])
            stated = {made.client and made.client[:2] for made in makings}
            client = None if other or len(stated) > 1 else makings[0].client
            clients[scope, name] = client and self._js_rebased(file, scope, name, client)
        return clients

    def _js_making(
        self, file: _JsFile, library: str, at: int, after: int,
    ) -> tuple[tuple[_Scope | None, str], _Made] | None:
        """What the call of a maker whose name is between ``at`` and ``after``
        makes, and the name it is assigned to; ``None`` when it makes no
        client, or for no name."""
        target = _JS_MADE_FOR.search(file.text, max(0, at - 300), at)
        arguments = file.arguments_at(after)
        end = file.value_end(arguments) if arguments >= 0 else -1
        if target is None or end < 0:
            return None
        declared = target["type"] or ""
        client: _Client | None
        if library == "axios":
            base = self._js_base(file, arguments)
            client = None if base is None else _Client(library, base, declared)
        elif "HttpClient" in file.client_types and [
                written for _at, written in file.arguments(arguments)] == ["HttpClient"]:
            client = _Client(library, "", declared)
        else:
            return None
        held = target["name"]
        is_field = target["field"] or (
            held and not target["local"] and (file.line(target.start("name")), held) in file.fields)
        key = ((file.class_at(target.start("name")), f"this.{held}") if is_field
               else (None, held or "default"))
        return key, _Made(client, target.start(), end)

    def _js_rebased(
        self, file: _JsFile, scope: _Scope | None, name: str, client: _Client,
    ) -> _Client | None:
        """A client whose file may assign its base again: the base assigned to
        one made with none; ``None`` for two bases that differ."""
        assigned = re.compile(rf"(?<![\w$.]){re.escape(name)}\.defaults\.baseURL\s*=(?!=)([^;\n]*)")
        bases = {client.base} if client.base else set()
        for found in assigned.finditer(file.text, *(scope or ())):
            base = self._js_settled_base(file, found[1].strip() or _UNREAD, found.start())
            if base is None:
                return None
            bases.add(base)
        if any(base.startswith("${") for base in bases):
            return client._replace(base=_UNREAD if len(bases) > 1 else bases.pop())
        return client._replace(base=bases.pop() if bases else "") if len(bases) < 2 else None

    def _js_file(self, path: str) -> _JsFile:
        if path not in self._files:
            self._files[path] = _JsFile(path, read_masked_source(
                self._root / path, encoding="utf-8", errors="ignore"), self._members[path])
        return self._files[path]

    def _js_base(self, file: _JsFile, arguments: int) -> str | None:
        """The base ``axios.create(..)`` is given; ``None`` for one of two."""
        if file.text.startswith(")", arguments):
            return ""
        written = [argument for _at, argument in file.arguments(arguments)]
        if len(written) == 1 and _JS_CONSTANT.fullmatch(written[0]):
            arguments = file.constant_object(written[0])
        properties = file.options(arguments) if arguments >= 0 else None
        if properties is None:
            return _UNREAD
        base = _written_property(properties, "baseURL")
        return base if base in ("", _UNREAD) else self._js_settled_base(file, base, arguments)

    def _js_settled_base(self, file: _JsFile, written: str, at: int) -> str | None:
        """A base as a template. One chosen from alternatives is the base that
        is written among them (``env.URL || '/api'``); ``None`` when two are
        and their paths differ. The choice may be a constant's."""
        alternatives = _alternatives(written)
        if re.fullmatch(_NAME, written) and file.constant(written, at) is None:
            scope = self._scopes.get(file.path)
            bound = scope.named(written) if scope else None
            if bound is not None:
                file, written = self._js_file(bound.module), bound.name
            alternatives = _alternatives(file.constant_expression(written))
        if not alternatives:
            return self._js_template(file, written, at)
        read = [base for value in alternatives
                if "${" not in (base := self._js_template(file, value.strip(), at))]
        if len({_ORIGIN.sub("", base, count=1).strip("/") for base in read}) > 1:
            return None
        return read[0] if read else _UNREAD

    def _js_property(
        self, file: _JsFile, properties: list[str], key: str, unstated: str, at: int,
    ) -> str:
        """The template a property of an object literal holds."""
        written = _written_property(properties, key)
        if written == _UNREAD:
            return _UNREAD
        return self._js_template(file, written, at) if written else unstated

    def _js_template(self, file: _JsFile, written: str, at: int) -> str:
        """An expression, written at ``at``, as one template."""
        return template_of(written, lambda name: self._js_value(file, name, at))

    def _js_value(self, file: _JsFile, name: str, at: int) -> str:
        """The string a name holds, else a slot of its text."""
        value = file.constant(name, at)
        if value is None and self._is_named_import(file, name):
            bound = self._scopes[file.path].named(name)
            value = self._js_file(bound.module).constant(bound.name, 0) if bound else None
        return value if value is not None else "${" + re.sub(r"[{}]", "", name) + "}"

    # -- Python ------------------------------------------------------------

    def _python_requests(self, file_path: Path, text: _SourceText) -> Iterator[_Request]:
        """The requests of a Python file."""
        source: ClientSource | None = None
        #: The calls of each line and method, by the receiver as written.
        alike: dict[tuple[int, str, str], list[tuple[int, int]]] = defaultdict(list)
        for stub in self._stubs[text.path]:
            verb = parse_unresolved_name(stub.dst) or ""
            slot = target_module_slot(stub.dst, stub.dst_ref)
            if verb not in _REQUESTS or not (
                slot in _PYTHON_MAKERS
                or (stub.meta or {}).get("receiver_produced_by") in _PYTHON_MAKER_NAMES
            ):
                continue
            if source is None:
                source = parse_client_source(file_path)
                if source is None:
                    return
                for place, (call, receiver) in source.calls.items():
                    if isinstance(call.func, ast.Attribute) and call.func.attr in _REQUESTS:
                        alike[place[0], call.func.attr, ast.unparse(receiver)].append(place)
            for token in source.calls.keys() & (callee_tokens(stub) or []):
                receiver = source.calls[token][1]
                base = self._python_base(source, stub, slot, receiver)
                if base is None:
                    continue
                # The graph holds one call of a line for two of the same callee.
                for place in alike[token[0], verb, ast.unparse(receiver)]:
                    yield from _python_request(source, text, verb, place, base)

    def _python_base(
        self, source: ClientSource, stub: Edge, slot: str, receiver: ast.expr,
    ) -> str | None:
        """The base of the client a receiver is; ``None`` when it is none, one
        whose base is assigned later, or one that calls no server."""
        caller = self._by_id[stub.src]
        function = source.functions.get(caller.span.start_line) if caller.span else None
        values = source.bound_to(receiver, function)
        makers = [value for value in values
                  if isinstance(value, ast.Call) and source.dotted(value.func) in _PYTHON_MAKERS]
        bases = {_python_client(source, maker) for maker in makers}
        if (
            (isinstance(receiver, ast.Name) and len(values) > 1)
            or (makers and len(makers) < len(values)) or len(bases) > 1
            or any(source.calls_no_server(maker) for maker in makers)
            or source.is_rebased(receiver, function)
        ):
            return None
        if bases:
            return bases.pop()
        if slot not in _PYTHON_MAKERS or (slot in HTTPX_TYPES and any(source.httpx_clients)):
            return None
        return "" if slot.startswith("requests.") else _UNREAD


def _python_request(
    source: ClientSource, text: _SourceText, verb: str, place: tuple[int, int], base: str,
) -> Iterator[_Request]:
    """The request of one call of a client; none when it names no URL."""
    call = source.calls[place][0]
    stated: dict[object, ast.expr] = {keyword.arg: keyword.value for keyword in call.keywords}
    stated.update(enumerate(call.args))
    url, method = stated.get(0, stated.get("url")), verb
    if verb == _ANY_VERB:
        url, named = stated.get(1, stated.get("url")), stated.get(0, stated.get("method"))
        method = str(named.value) if isinstance(named, ast.Constant) else METHOD_NOT_READ
    if url is not None:
        yield (text.offset(*place), call.lineno, method,
               _joined(base, _python_template(source, url)), ast.unparse(url),
               isinstance(url, ast.Name))


def _python_template(source: ClientSource, node: ast.expr) -> str:
    return source.text(node).replace(UNKNOWN_PART, "${part}")


def _python_client(source: ClientSource, maker: ast.Call) -> str | None:
    """The base a client is made with; ``None`` for one whose joining is not
    known (``aiohttp`` with a path, module docstring). ``aiohttp`` alone takes
    it as its first argument too."""
    of_aiohttp = source.dotted(maker.func).startswith("aiohttp.")
    stated = [keyword.value for keyword in maker.keywords if keyword.arg == "base_url"]
    stated += maker.args[:1] if of_aiohttp else []
    base = _python_template(source, stated[0]) if stated else ""
    if of_aiohttp and _ORIGIN.sub("", base, count=1).strip("/"):
        return None
    return base
