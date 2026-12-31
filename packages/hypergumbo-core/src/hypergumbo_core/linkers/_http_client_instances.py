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
  ``this.api =``, a class field, ``export default``, ``module.exports =``. An
  importer reaches it through the file's import table (``ImportScope``) and
  the re-exports it passes, a barrel file or ``export default api`` included;
  an anonymous default through the ``imports`` edge of the import's line. A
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
same client with the same base is that client.

The URL
-------
Every URL is brought to one form, a template whose parts not known are
``${...}`` slots, and folded as the HTTP linker folds a template literal, so a
base that is not a literal (``import.meta.env.VITE_API_URL``) counts as
``${API}`` does in ``fetch(`${API}/orders`)``: the host. A name is read through
one constant of the file, one imported constant (JS / TS) or one class field
that is given a string and nothing else.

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
Interceptors, and a base given in a verb call's own options; wrappers
(``apiFetch(..)``) and instances a factory function returns; a base set
through ``axios.defaults``; a URL held in a local variable; a relative URL
with no base (the page's address is its base); an instance reached through a
namespace import (``import * as m``) or inherited from a base class;
``HttpClient.request``; an imported constant in Python. ky, got, ofetch and
the clients of other languages are not covered.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path
from typing import Iterator

from ..ir import Edge, Symbol, callee_tokens, target_module_slot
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

#: A base, or a whole URL, that is not known.
_UNREAD = "${unread}"

_ABSOLUTE_URL = re.compile(r"(?:[a-z][a-z\d+.\-]*:)?//", re.IGNORECASE)
_ORIGIN = re.compile(r"(?:https?://[^/]*)?")
#: A slot, kept, or the query string or fragment, left out.
_SLOT_OR_QUERY = re.compile(r"(\$\{[^}]*\})|[?#].*", re.DOTALL)

_NAME = r"[A-Za-z_$][\w$]*"
_JS_CONSTANT = re.compile(rf"(?:this\.)?{_NAME}")
#: The receiver of a member call, read back from the method's name.
_JS_RECEIVER = re.compile(rf"(?<![\w$.])(?P<name>(?:this\.)?{_NAME})\s*[?!]?\.\s*\Z")
#: The opening parenthesis of a call, past its type arguments.
_JS_ARGUMENTS = re.compile(
    r"\s*(?:<(?:[^<>()]|<(?:[^<>()]|<[^<>()]*>)*>)*>)?\s*\(\s*")
_FIELD = r"^[ \t]+(?:(?:private|public|protected|readonly|static)\s+)*"
#: What an expression that makes a client is assigned to, read back from it.
_JS_MADE_FOR = re.compile(
    rf"""(?:\bexport\s+default|\bmodule\.exports\s*=
        |(?:\b(?P<local>const|let|var)\s+|\bthis\.|{_FIELD})
         (?P<name>{_NAME})\s*(?::[^=;\n]+)?=)
        \s*(?:{_NAME}\s*\.\s*)?\Z""",
    re.VERBOSE | re.MULTILINE,
)
#: One term of a sum: a string, a template, or an operand with no operator
#: outside its brackets.
_JS_TERM = re.compile(
    r"""\s*(?:(['"])(?P<text>(?:(?!\1)[^\\\n])*)\1|`(?P<template>[^`]*)`
        |(?P<other>(?:[\w$.!]|\([^()]*\)|\[[^\[\]]*\])+))\s*(?:\+|\Z)""",
    re.VERBOSE,
)
_JS_SLOT = re.compile(r"\$\{([^}]*)\}")
_AXIOS_IMPORT = re.compile(
    rf"""\bimport\s+({_NAME})[^;'"]*['"]axios['"]
        |\b({_NAME})\s*=\s*require\(\s*['"]axios['"]""", re.VERBOSE)

#: The declared types whose instances are clients, and the module each is
#: imported from.
_JS_CLIENT_TYPES = {
    "HttpClient": "@angular/common/http", "AxiosInstance": "axios", "AxiosStatic": "axios"}

#: A client as read: the library (or, in Python, the callable) that makes it,
#: and its base URL as a template, ``""`` for none.
_Client = tuple[str, str]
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


class _SourceText:
    """A file's masked text, by the positions the graph states."""

    def __init__(self, path: str, text: str) -> None:
        self.path = path
        self.text = text
        self._line_starts = [0, *(found.end() for found in re.finditer("\n", text))]

    def offset(self, line: int, column: int = 0) -> int:
        """The index of a position whose column counts bytes, as a token's does."""
        start = self._line_starts[min(line, len(self._line_starts)) - 1]
        before = self.text[start:start + column].encode()[:column]
        return start + len(before.decode("utf-8", "ignore"))

    def line(self, offset: int) -> int:
        return self.text.count("\n", 0, offset) + 1


class _JsFile(_SourceText):
    """A JS / TS file, with the readers its calls and declarations need."""

    def __init__(self, path: str, text: str) -> None:
        super().__init__(path, text)
        self.language = js_ts_language_from_path(Path(path))
        self.constants = ConstantResolver(text, self.language)

    def arguments_at(self, after_name: int) -> int:
        """Where the arguments of the call whose callee ends at ``after_name``
        begin; ``-1`` when no call does."""
        opened = _JS_ARGUMENTS.match(self.text, after_name)
        return opened.end() if opened else -1

    def argument(self, at: int) -> str:
        """The argument that begins at ``at``, as written."""
        end = _next_at_level(self.text, at, min(len(self.text), at + _FETCH_OPTIONS_SPAN))
        return self.text[at:end].strip() if end >= 0 else ""

    def options(self, at: int) -> list[str] | None:
        """The properties of the object literal that begins at ``at``."""
        if not self.text.startswith("{", at):
            return None
        return _top_level_properties(
            self.text, at, min(len(self.text), at + _FETCH_OPTIONS_SPAN))

    def is_the_whole_value(self, at: int) -> bool:
        """Whether nothing is done with the result of the call whose arguments
        begin at ``at`` before it is assigned."""
        end = _next_at_level(self.text, at, len(self.text), commas=False)
        return end >= 0 and re.match(r"\)\s*[.?|&(\[]", self.text[end:end + 80]) is None

    def field_bindings(self, name: str) -> list[int]:
        """Where a class of the file gives its field ``name`` a value: the
        index just past each ``=``."""
        written = rf"(?:\bthis\.|{_FIELD}){re.escape(name)}\s*(?::[^=;\n]+)?=(?![=>])"
        return [found.end() for found in re.finditer(written, self.text, re.MULTILINE)]

    def constant(self, name: str) -> str | None:
        """The string a constant of the file, or a field given nothing else
        (``this.path``), holds."""
        if not name.startswith("this."):
            return self.constants.resolve(name)
        values = self.field_bindings(name[len("this."):])
        held = re.compile(r"""\s*(['"`])([^'"`\\\n$]*)\1\s*;?\s*$""", re.MULTILINE).match(
            self.text, values[0]) if len(values) == 1 else None
        return held.group(2) if held else None

    def imports_type(self, name: str) -> bool:
        """Whether ``name`` is the client type of the library that has it."""
        module = _JS_CLIENT_TYPES.get(name)
        return module is not None and re.search(
            rf"""\bimport\b[^;'"]*\b{name}\b[^;'"]*['"]{module}['"]""", self.text) is not None


class ClientInstances:
    """The requests a run's files make through a client object."""

    def __init__(self, ctx: LinkerContext) -> None:
        self._root = ctx.repo_root
        self._scopes = ctx.import_scopes
        self._files: dict[str, _JsFile] = {}
        self._made: dict[str, dict[str, _Client]] = {}
        #: The unresolved calls of each file, and those that make a JS client.
        self._stubs: dict[str, list[Edge]] = defaultdict(list)
        self._makers: dict[str, list[Edge]] = defaultdict(list)
        #: The file an ``imports`` edge reaches, by importer and line.
        self._imported_file: dict[tuple[str, int], str] = {}
        self._by_id: dict[str, Symbol] = {symbol.id: symbol for symbol in ctx.symbols}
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
            file = self._files.setdefault(path, _JsFile(path, content))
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
        if (target_module_slot(stub.dst, stub.dst_ref), name) == ("axios", "default"):
            # ``axios({..})``: the stub says the line, and names no token.
            names = "|".join(re.escape(a or b) for a, b in _AXIOS_IMPORT.findall(file.text))
            start, end = file.offset(stub.line), file.offset(stub.line + 1)
            for called in re.finditer(rf"(?<![\w$.])(?:{names})(?=\s*[<(])", file.text[start:end]):
                yield from self._js_config_request(
                    file, start + called.start(), start + called.end(), start + called.start(), "")
            return
        for token in callee_tokens(stub) or []:
            at = file.offset(*token)
            owner = _JS_RECEIVER.search(file.text, max(0, at - 200), at)
            if owner is None and file.text[:at].rstrip().endswith("."):
                continue
            client = (
                self._js_imported(file, name) if owner is None
                else self._js_client(file, stub, owner) if name in _REQUESTS
                else None)
            if client is None:
                continue
            library, base = client
            start, after = owner.start() if owner else at, at + len(name)
            if owner is None or name == _ANY_VERB:
                if library == "axios":
                    yield from self._js_config_request(file, at, after, start, base)
            elif (arguments := file.arguments_at(after)) >= 0:
                written = file.argument(arguments)
                yield (at, file.line(start), name, _joined(base, self._js_template(file, written)),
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
            url = self._js_property(file, properties, "url", _UNREAD)
            base = self._js_property(file, properties, "baseURL", base)
            yield at, file.line(start), method, _joined(base, url), url, False
        elif arguments >= 0 and file.text[arguments] in "'\"`":
            written = file.argument(arguments)
            yield (at, file.line(start), _fetch_method(file.text, arguments),
                   _joined(base, self._js_template(file, written)), written, False)

    def _js_client(self, file: _JsFile, stub: Edge, owner: re.Match[str]) -> _Client | None:
        """The client a member call's receiver is, or ``None``."""
        name, meta = owner["name"], stub.meta or {}
        made = self._made_in(file.path).get(name)
        if made is not None:
            return made
        declared = meta.get("receiver_type_hint")
        if declared:
            if not file.imports_type(declared):
                return None
            return _JS_CLIENT_TYPES[declared], "" if declared == "HttpClient" else _UNREAD
        if target_module_slot(stub.dst, stub.dst_ref) == "axios":
            # The library itself. ``http`` reads what is called on its name.
            read = any(pattern.match(file.text, owner.start())
                       for pattern in (JS_AXIOS_PATTERN, JS_AXIOS_TEMPLATE_PATTERN))
            return None if read else ("axios", "")
        if meta.get("qualifier") == name or not self._is_named_import(file, name):
            return self._js_imported(file, name)
        return None

    def _is_named_import(self, file: _JsFile, name: str) -> bool:
        scope = self._scopes.get(file.path)
        return scope is not None and scope.named(name) is not None

    def _js_imported(self, file: _JsFile, name: str) -> _Client | None:
        """The client an import binds ``name`` to."""
        scope = self._scopes.get(file.path)
        bound = scope.named(name) if scope else None
        if bound is not None:
            found = declaring_files(
                bound.module, bound.name, lambda path, made: made in self._made_in(path), self._scopes)
            return self._made_in(found[0][0])[found[0][1]] if len(found) == 1 else None
        # A default export that is no declaration is in no import table.
        n = re.escape(name)
        imported = re.search(rf"\bimport\s+{n}(?![\w$])|(?<![\w$.]){n}\s*=\s*require\(", file.text)
        module = self._imported_file.get((file.path, file.line(imported.start()))) if imported else None
        return self._made_in(module).get("default") if module else None

    def _made_in(self, path: str) -> dict[str, _Client]:
        """The clients a file makes, by the name each is held under (``api``,
        ``this.api``, ``default``)."""
        if path in self._made or path not in self._makers:
            return self._made.setdefault(path, {})
        clients = self._made[path] = {}
        file = self._js_file(path)
        #: By name: each client made for it, and where its declaration is.
        found: dict[str, list[tuple[_Client, int, int]]] = defaultdict(list)
        for stub in self._makers[path]:
            for token in callee_tokens(stub) or []:
                at = file.offset(*token)
                target = _JS_MADE_FOR.search(file.text, max(0, at - 300), at)
                arguments = file.arguments_at(at + len(parse_unresolved_name(stub.dst) or ""))
                if target is None or arguments < 0 or not file.is_the_whole_value(arguments):
                    continue
                library = _JS_MAKERS[
                    target_module_slot(stub.dst, stub.dst_ref), parse_unresolved_name(stub.dst) or ""]
                if library == "axios":
                    client = library, self._js_base(file, arguments)
                elif file.argument(arguments) == "HttpClient" and file.imports_type("HttpClient"):
                    client = library, ""
                else:
                    continue
                held = target["name"]
                key = held if target["local"] else f"this.{held}" if held else "default"
                found[key].append((client, target.start(), at))
        for key, made in found.items():
            if key.startswith("this."):
                other = len(file.field_bindings(key[len("this."):])) != len(made)
            else:
                rest = list(file.text)
                for _client, begin, end in made:
                    rest[begin:end] = " " * (end - begin)
                other = is_bound_in("".join(rest), key, file.language)
            if other or len({client for client, _begin, _end in made}) > 1:
                continue
            (library, base), *_ = made[0]
            if re.search(rf"(?<![\w$.]){re.escape(key)}\.defaults\.baseURL\s*=", file.text):
                base = _UNREAD
            clients[key] = library, base
        return clients

    def _js_file(self, path: str) -> _JsFile:
        if path not in self._files:
            self._files[path] = _JsFile(path, read_masked_source(
                self._root / path, encoding="utf-8", errors="ignore"))
        return self._files[path]

    def _js_base(self, file: _JsFile, arguments: int) -> str:
        """The base ``axios.create(..)`` is given."""
        if file.text.startswith(")", arguments):
            return ""
        properties = file.options(arguments)
        return _UNREAD if properties is None else self._js_property(file, properties, "baseURL", "")

    def _js_property(self, file: _JsFile, properties: list[str], key: str, unstated: str) -> str:
        """The template a property of an object literal holds. The last writer
        wins, and what a spread or a computed key writes is not known."""
        value = unstated
        for written in properties:
            stated = re.match(rf"""(?:{key}|'{key}'|"{key}")\s*(?::|\Z)""", written)
            if stated:
                value = self._js_template(file, written[stated.end():].strip() or key)
            elif written.startswith(("...", "[")):
                value = _UNREAD
        return value

    def _js_template(self, file: _JsFile, written: str) -> str:
        """An expression as one template: a string, a template, a constant,
        or a sum of those."""
        parts: list[str] = []
        at = 0
        while at < len(written):
            term = _JS_TERM.match(written, at)
            if term is None:
                return _UNREAD
            at = term.end()
            if term["other"] is not None:
                parts.append(self._js_value(file, term["other"]))
            else:
                parts.append(term["text"] if term["text"] is not None else _JS_SLOT.sub(
                    lambda slot: self._js_value(file, slot.group(1).strip()), term["template"]))
        return "".join(parts)

    def _js_value(self, file: _JsFile, name: str) -> str:
        """The string a name holds, else a slot of its text."""
        value = file.constant(name)
        if value is None and self._is_named_import(file, name):
            bound = self._scopes[file.path].named(name)
            value = self._js_file(bound.module).constant(bound.name) if bound else None
        return value if value is not None else "${" + re.sub(r"[{}]", "", name) + "}"

    # -- Python ------------------------------------------------------------

    def _python_requests(self, file_path: Path, text: _SourceText) -> Iterator[_Request]:
        """The requests of a Python file."""
        source: ClientSource | None = None
        for stub in self._stubs[text.path]:
            verb = parse_unresolved_name(stub.dst) or ""
            slot = target_module_slot(stub.dst, stub.dst_ref)
            if verb not in _REQUESTS or not (
                slot in _PYTHON_MAKERS
                or (stub.meta or {}).get("receiver_produced_by") in _PYTHON_MAKER_NAMES
            ):
                continue
            source = source or parse_client_source(file_path)
            if source is None:
                return
            for token in source.calls.keys() & (callee_tokens(stub) or []):
                call, receiver = source.calls[token]
                base = self._python_base(source, stub, slot, receiver)
                stated: dict[object, ast.expr] = {
                    keyword.arg: keyword.value for keyword in call.keywords}
                stated.update(enumerate(call.args))
                url, method = stated.get(0, stated.get("url")), verb
                if verb == _ANY_VERB:
                    url, named = stated.get(1, stated.get("url")), stated.get(0, stated.get("method"))
                    method = str(named.value) if isinstance(named, ast.Constant) else METHOD_NOT_READ
                if base is None or url is None:
                    continue
                yield (text.offset(*token), call.lineno, method,
                       _joined(base, _python_template(source, url)), ast.unparse(url),
                       isinstance(url, ast.Name))

    def _python_base(
        self, source: ClientSource, stub: Edge, slot: str, receiver: ast.expr,
    ) -> str | None:
        """The base of the client a receiver is; ``None`` when it is none, or
        one that runs the application itself."""
        caller = self._by_id[stub.src]
        function = source.functions.get(caller.span.start_line) if caller.span else None
        values = source.bound_to(receiver, function)
        makers = [value for value in values
                  if isinstance(value, ast.Call) and source.dotted(value.func) in _PYTHON_MAKERS]
        bases = {_python_client(source, maker) for maker in makers}
        if (
            len(bases) > 1 or (isinstance(receiver, ast.Name) and len(values) > 1)
            or any(source.runs_an_app(maker) for maker in makers)
        ):
            return None
        if bases and len(makers) == len(values):
            return bases.pop()
        if slot not in _PYTHON_MAKERS or (slot in HTTPX_TYPES and any(source.httpx_clients)):
            return None
        return "" if slot.startswith("requests.") else _UNREAD


def _python_template(source: ClientSource, node: ast.expr) -> str:
    return source.text(node).replace(UNKNOWN_PART, "${part}")


def _python_client(source: ClientSource, maker: ast.Call) -> str | None:
    """The base a client is made with; ``None`` for one whose joining is not
    known (``aiohttp`` with a path, module docstring)."""
    stated = [keyword.value for keyword in maker.keywords if keyword.arg == "base_url"]
    base = _python_template(source, stated[0]) if stated else ""
    if source.dotted(maker.func).startswith("aiohttp.") and _ORIGIN.sub("", base, count=1).strip("/"):
        return None
    return base
