# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker helper: the function that serves a receive site.

A linker finds a receive site by its text (``ipcMain.handle('ch', h)``,
``bus.on('x', h)``, ``sqs.receive_message(...)``) and mints a node for it.
Control runs from that node to the function that serves it, so a slice from a
sender crosses the channel only when the node has an edge out to that
function. The enclosure pass (``registry._connect_synthetic_to_enclosing``)
makes it, by the form the producing linker states on the node
(``meta["receive_form"]``):

* :data:`PULL`: the call reads the message where it stands
  (``receive_message``, a consumer polled below its ``subscribe``), so the
  function around it serves the site;
* :data:`DECLARED`: the site marks a function as the handler
  (``@KafkaListener``, ``def handle_in``), so the function it marks serves
  it. Where the marker stands before the function's span (a Python
  decorator), the site's span runs to the declaration line, and
  :func:`receiver_line` reads its end;
* :data:`REGISTERED`: the call hands a function over, and the function around
  it only registers. :func:`site_handlers` reads which one;
* :data:`UNRESOLVED`: the site names no function (a subscribe call with no
  handler, a handler built by another call), or its channel is not named well
  enough for a sender's message to be known to arrive there. No edge.

The handler of a registering call is one ARGUMENT, never "a function passed
near the call": an ``on_error=`` callback, a function an inline handler passes
on, and the message handler are all passed on the same lines. So the linker
says which argument its API documents as the message handler, and
:func:`handler_argument` reads what is written there into
``meta["handler_argument"]``:

* a NAME (``onOrder``, Go's ``svc.Handle``, Java's ``this::handle``, C++'s
  ``&onOrder``): the handler is the function of that name the analyzer's own edge for a function
  passed as an argument (:data:`HANDED_OVER_EVIDENCE`) points at from the
  site's file, at the line of the call or of the argument;
* a method of the object itself (``self.on_message``, ``this.onData``): no
  analyzer emits that edge, so the type backend's edge for the same token is
  read (``scip_occurrence_ref``). It names the method the token is bound to;
  an attribute that holds a function is no method and gives no edge;
* a function written INLINE in JavaScript or TypeScript, which is a node of
  its own: the handler is the anonymous function that starts where the
  argument does, by line and column (the end of the site's span). In the
  other languages an inline function has no node, and the functions its body
  passes on are not the handler: unresolved.

An argument written any other way (``wrap(h)``, ``handlers[0]``, a python
``module.handler``) is unresolved, and so is a name two functions answer to.

The IPC and WebSocket linkers state no argument: their framework file tags the
handler. There the handler is read from the ``callback_argument_reference`` at
the site's line, and a line can pass several functions
(``ipcMain.handle('ch', () => xs.map(f))`` passes the callback and, inside
it, ``f``), so two facts narrow it:

* a function carrying the site's concept (``ipc_handler``,
  ``websocket_handler``; the framework file's registration row stamped it
  on an argument of a call it names) is the handler;
* with no such function, a line that passes exactly one function names it,
  and a line that passes several names none.

Before either, a function passed from inside another candidate (a callback the
handler itself registers, written on the same line: ``io.on('connection', (s) => { s.on('ping', h); })``) is dropped:
the site's handler is the outermost. A line holding two such sites links none:
which function serves which channel is not known from a line. The pass asks for
one role at a time, because two linkers may read one call (``ipcMain.on`` is an
IPC receive and an emitter's ``on``). A handler argument says which function it
is, by name or by place, so it has no such limit.

Site paths are made repo-relative the way the orchestrator normalizes them
(prefix strip, forward slashes), because the linkers mint their nodes from
absolute file paths while the analyzers' symbols are already relative when
linkers run.

:func:`registered_function` answers the same question for a registration
that names the function rather than passing it, in C or C++
(``rb_define_method(c, "run", run, 0)``, ``napi_create_function(env, "f",
NAPI_AUTO_LENGTH, impl, ...)``), by name: of the functions so named, the one
the REGISTERING file defines is the one the name reaches there (C scoping: a
``static`` function is visible only in its own file, and a second external
definition of the name would not link). Ruby C extensions define ``static
VALUE run`` or ``initialize`` in many files, so resolving the name tree-wide
sent every registration to one file's function (WI-supar).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from ..analyze.base import find_matching_paren, split_params_top_level
from ..framework_roles import DECLARED, INLINE_HANDLER
from ..ir import Edge, Symbol
from ..member_names import member_short_name
from ..paths import normalize_path
from ..taxonomy import JS_TS_LANGUAGES
from ._concept_utils import has_concept

_JS_CALLBACK = frozenset({"callback_argument_reference"})

#: What the analyzers call the edge to a function passed by name as an
#: argument: JS/TS, Python, Go, and Java's ``this::handle``.
HANDED_OVER_EVIDENCE = _JS_CALLBACK | {
    "function_reference", "function_reference_arg", "method_reference",
}

#: A type backend's edge for one token. It says which method the token names,
#: not that the method is passed, so it is read for a handler argument that is
#: a method of the object itself and for nothing else.
_TYPED_TOKEN = frozenset({"scip_occurrence_ref"})

#: What a function passed by name is in C++: a call the callee will make
#: (``setCallback(onMessage)``), or a pointer (``&onMessage``). Both are read
#: from a C++ source alone, and by the name the handler argument states: a
#: plain call has the first form too.
_CPP_CALLBACK = frozenset({"ast_call", "function_pointer"})

#: ``(path, line)`` -> the functions named there, each with its edge.
HandedOver = dict[tuple[str, int], list[tuple[Symbol, Edge]]]

#: How far a call is read for its arguments, in characters. An inline handler
#: longer than that is still seen to start.
_CALL_WINDOW = 2000

_PYTHON_KEYWORD = re.compile(r"(\w+)\s*=(?!=)\s*")
_OWN_METHOD = re.compile(r"(?:self|cls|this)\.#?[\w$]+")
_JS_BOUND = re.compile(r"(this\.#?[\w$]+)\.bind\(\s*this\s*\)")
_JS_INLINE = re.compile(r"(?:async\s+)?(?:function\b|[\w$]+\s*=>)")
_JS_PARAMETERS = re.compile(r"(?:async\s*)?(?=\()")
_JS_ARROW = re.compile(r"\s*(?::[^;{]*?)?=>")
#: How each language writes a function it passes by name.
_FUNCTION_NAME = {
    "python": re.compile(r"[A-Za-z_]\w*"),
    "java": re.compile(r"[\w.]+::\w+"),
    "go": re.compile(r"[A-Za-z_]\w*(?:\.\w+)*"),
    "cpp": re.compile(r"&?[A-Za-z_]\w*(?:::\w+)*"),
}
_JS_NAME = re.compile(r"[A-Za-z_$][\w$]*")


@dataclass(frozen=True)
class HandlerArgument:
    """The argument a registering call documents as its message handler."""

    written: str  # the function's name as written, or ``INLINE_HANDLER``
    line: int  # the line it stands on
    column: int  # and where on it, in bytes: how the analyzers count
    text: str  # the whole argument, cut where the call is no longer read


def _is_inline_js(text: str) -> bool:
    """Whether a JS/TS argument is a function written in place."""
    if _JS_INLINE.match(text):
        return True
    opened = _JS_PARAMETERS.match(text)
    if opened is None:
        return False
    close = find_matching_paren(text, opened.end())
    return close >= 0 and _JS_ARROW.match(text, close + 1) is not None


def _written_handler(text: str, language: str, whole: bool) -> str | None:
    """The function an argument names, ``INLINE_HANDLER``, or None for any
    other expression. ``whole`` is False when the call was cut short: then
    only the start of the argument is known."""
    script = language in JS_TS_LANGUAGES
    if script and _is_inline_js(text):
        return INLINE_HANDLER
    if not whole:
        return None
    if script and (bound := _JS_BOUND.fullmatch(text)):
        return bound.group(1)
    if language in ("python", *JS_TS_LANGUAGES) and _OWN_METHOD.fullmatch(text):
        return text
    name = _JS_NAME if script else _FUNCTION_NAME[language]
    return text if name.fullmatch(text) else None


def handler_argument(
    content: str,
    start: int,
    line: int,
    language: str,
    position: int | None,
    keywords: tuple[str, ...] = (),
) -> HandlerArgument | None:
    """The message handler of the registering call at ``start`` (on ``line``).

    ``position`` counts the call's positional arguments from 0 and
    ``keywords`` are the names python passes the handler under; both are what
    the API documents. A keyword that names another purpose (``on_error=``)
    is thereby never the handler. None when the call passes nothing there, or
    something that is not one function (the module docstring).
    """
    window = content[start:start + _CALL_WINDOW]
    opened = window.find("(")
    close = find_matching_paren(window, opened)
    arguments = window[opened + 1:close if close >= 0 else len(window)]
    parts = split_params_top_level(arguments)
    at = 0
    positional: list[tuple[str, int, bool]] = []
    for index, part in enumerate(parts):
        at = arguments.index(part, at)
        whole = close >= 0 or index + 1 < len(parts)
        keyword = _PYTHON_KEYWORD.match(part) if language == "python" else None
        if keyword is None:
            positional.append((part, at, whole))
        elif keyword.group(1) in keywords:
            positional, position = [(part[keyword.end():], at + keyword.end(), whole)], 0
            break
        at += len(part)
    # ``f(*args)`` hides which argument stands where.
    if position is None or len(positional) <= position or any(
        part.startswith("*") for part, _, _ in positional
    ):
        return None
    text, at, whole = positional[position]
    written = _written_handler(text, language, whole)
    if written is None:
        return None
    begins = start + opened + 1 + at
    column = len(content[content.rfind("\n", 0, begins) + 1:begins].encode())
    return HandlerArgument(written, line + content.count("\n", start, begins), column, text)


def receiver_line(site: Symbol) -> int:
    """The line whose enclosing function serves a pull or declared site."""
    assert site.span is not None  # the enclosure pass skips a span-less site
    declared = (site.meta or {}).get("receive_form") == DECLARED
    return site.span.end_line if declared else site.span.start_line


def _relative(path: str, root_prefix: str) -> str:
    normed = normalize_path(path)
    return normed[len(root_prefix):] if normed.startswith(root_prefix) else normed


def handed_over(
    symbols: Iterable[Symbol], edges: Iterable[Edge], repo_root: Path,
) -> HandedOver:
    """Every function the analyzers and the type backends saw named, by place."""
    root_prefix = normalize_path(repo_root).rstrip("/") + "/"
    by_id: dict[str, Symbol] = {s.id: s for s in symbols}
    passed: HandedOver = defaultdict(list)
    for edge in edges:
        if edge.evidence_type not in HANDED_OVER_EVIDENCE | _TYPED_TOKEN | _CPP_CALLBACK:
            continue
        src, dst = by_id.get(edge.src), by_id.get(edge.dst)
        if edge.evidence_type in _CPP_CALLBACK and (src is None or src.language != "cpp"):
            continue
        if src is not None and dst is not None and dst.kind in ("function", "method"):
            passed[(_relative(src.path, root_prefix), edge.line)].append((dst, edge))
    return passed


def _js_callbacks(found: Iterable[tuple[Symbol, Edge]]) -> dict[str, tuple[Symbol, Edge]]:
    """The functions JS/TS calls hand over, one entry each, by id."""
    first: dict[str, tuple[Symbol, Edge]] = {}
    for handler, edge in found:
        if edge.evidence_type in _JS_CALLBACK:
            first.setdefault(handler.id, (handler, edge))
    return first


def _outermost(found: Iterable[tuple[Symbol, Edge]]) -> list[tuple[Symbol, Edge]]:
    """Those of :func:`_js_callbacks` that are not passed from INSIDE another
    of them (a callback registered in the handler's own body, on its line)."""
    first = _js_callbacks(found)
    return [(h, e) for h, e in first.values() if e.src not in first]


def _starts_at(handler: Symbol, line: int, column: int) -> bool:
    return handler.span is not None and (
        handler.span.start_line, handler.span.start_col) == (line, column)


def _named_handlers(
    written: str, found: Iterable[tuple[Symbol, Edge]],
) -> list[tuple[Symbol, Edge]]:
    """The functions of ``found`` a handler argument written as a name means."""
    evidence = (_TYPED_TOKEN if _OWN_METHOD.fullmatch(written)
                else HANDED_OVER_EVIDENCE | _CPP_CALLBACK)
    name = member_short_name(written.lstrip("&"))
    first: dict[str, tuple[Symbol, Edge]] = {}
    for handler, edge in found:
        if edge.evidence_type in evidence and member_short_name(handler.name) == name:
            first.setdefault(handler.id, (handler, edge))
    return list(first.values())


def site_handlers(
    sites: list[Symbol],
    passed: HandedOver,
    concept: str,
    repo_root: Path,
) -> Iterator[tuple[Symbol, Symbol, Edge]]:
    """``(site, handler, reference edge)`` for each registering site whose
    handler is known."""
    root_prefix = normalize_path(repo_root).rstrip("/") + "/"
    placed = [
        (site, _relative(site.path, root_prefix), site.span.start_line, site.span.end_line,
         (site.meta or {}).get("handler_argument"))
        for site in sites if site.span is not None
    ]
    # A handler argument says whose it is; the others are read from their line.
    per_line = Counter((path, end) for _, path, _, end, written in placed if written is None)
    for site, path, start, end, written in placed:
        found = [
            known for line in sorted({start, end}) for known in passed.get((path, line), ())
        ]
        if written == INLINE_HANDLER:
            assert site.span is not None  # ``placed`` holds none without
            candidates = [
                (h, e) for h, e in _js_callbacks(found).values()
                if _starts_at(h, end, site.span.end_col)
            ]
        elif written is not None:
            candidates = _named_handlers(written, found)
        elif per_line[(path, end)] == 1:
            candidates = _outermost(found)
        else:
            continue
        tagged = [(h, e) for h, e in candidates if concept and has_concept(h, concept)]
        for handler, edge in tagged or (candidates if len(candidates) == 1 else []):
            yield site, handler, edge


def dispatch_edge(
    site: Symbol,
    receiver: Symbol,
    line: int,
    channel_kind: str,
    origin: str,
    origin_run_id: str,
    reference: Edge | None = None,
) -> Edge:
    """The ``dispatches_to`` edge from a receive site to the function serving it.

    With the ``reference`` a handler was read from, the site hands it over
    (``meta.dispatch_kind="listener"``) and ``derived_from`` names that edge;
    without, ``receiver`` is the function the site stands in or marks
    (``"receiver"``). ``channel_kind`` (``ipc`` / ``websocket`` / ``queue`` /
    ``message_bus``) is written when the site's role implies one.
    """
    meta = {"dispatch_kind": "receiver" if reference is None else "listener"}
    if channel_kind:
        meta["channel_kind"] = channel_kind
    return Edge.create(
        src=site.id,
        dst=receiver.id,
        edge_type="dispatches_to",
        line=line,
        evidence_type="enclosing_scope" if reference is None else "dispatch_pattern",
        origin=origin,
        origin_run_id=origin_run_id,
        meta=meta,
        derived_from=[site.id, receiver.id, *([] if reference is None else [reference.id])],
    )


def registered_function(
    candidates: list[Symbol], site_path: str,
) -> tuple[Symbol, bool]:
    """The function a C/C++ registration in ``site_path`` names, and whether
    it is a guess.

    ``candidates`` are the in-tree functions carrying the registered name;
    ``site_path`` is the registering file, spelled as the symbols spell their
    ``path``. One candidate is the answer. Of several, the one ``site_path``
    defines is the answer: the name resolves inside its own translation unit.
    Otherwise the target is not known from the registration -- several other
    files define the name, none of them this one -- and the lowest id is
    returned with ``True``, for the caller to downgrade under INV-zuhub (the
    same pick the callers made before; two definitions in the registering
    file, overloads in C++, are also that case).
    """
    if len(candidates) == 1:
        return candidates[0], False
    own = [c for c in candidates if c.path == site_path]
    if len(own) == 1:
        return own[0], False
    return min(own or candidates, key=lambda s: s.id), True
