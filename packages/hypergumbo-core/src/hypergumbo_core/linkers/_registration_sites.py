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
  (``receive_message``, ``<-ch``, ``case 'ping':``), so the function around it
  serves the site;
* :data:`DECLARED`: the site marks a function as the handler
  (``@KafkaListener``, ``def handle_in``), so the function it marks serves
  it. Where the marker stands before the function's span (a Python
  decorator), the site's span runs to the declaration line, and
  :func:`receiver_line` reads its end;
* :data:`REGISTERED`: the call hands a function over, and the function around
  it only registers. :func:`site_handlers` reads which one.

:func:`site_handlers` reads the handler from the edge the analyzer emits for a
function passed as an argument (:data:`HANDED_OVER_EVIDENCE`): the handler is
a function such an edge from the site's FILE, at the site's LINE, points at.
Only where nothing is passed on that line are the call's other lines read (the
site's span, :func:`call_end_line`): a line of an inline handler's body passes
functions of its own. A line can pass several functions
(``ipcMain.handle('ch', () => xs.map(f))`` passes the callback and, inside
it, ``f``), so two facts narrow it:

* a function carrying the site's concept (``ipc_handler``,
  ``websocket_handler``; the framework file's registration row stamped it
  on an argument of a call it names) is the handler;
* with no such function, a line that passes exactly one function names it,
  and a line that passes several names none.

Before either, a function passed from inside another candidate (a callback
the handler itself registers, written on the same line:
``io.on('connection', (s) => { s.on('ping', h); })``) is dropped: the
site's handler is the outermost.

A line holding two sites links none: which function serves which channel
is not known from a line. The caller passes the sites of ONE linker at a time,
because two linkers may read one call (``ipcMain.on`` is an IPC receive and an
emitter's ``on``) and it still hands over one function. Site paths are made
repo-relative the way the orchestrator normalizes them (prefix strip, forward
slashes), because the linkers mint their nodes from absolute file paths while
the analyzers' symbols are already relative when linkers run.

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

from collections import Counter, defaultdict
from pathlib import Path
from typing import Collection, Iterable, Iterator

from ..analyze.base import find_matching_paren
from ..framework_roles import DECLARED, HANDED_OVER_EVIDENCE
from ..ir import Edge, Symbol
from ..paths import normalize_path
from ._concept_utils import has_concept

#: ``(path, line)`` -> the functions passed there, each with its edge.
HandedOver = dict[tuple[str, int], dict[str, tuple[Symbol, Edge]]]

#: How far a call is read for its closing parenthesis, in characters.
_CALL_WINDOW = 2000


def call_end_line(content: str, start: int, line: int) -> int:
    """The line on which the call starting at ``start`` (on ``line``) closes.

    ``line`` itself when no closing parenthesis is found within
    :data:`_CALL_WINDOW` characters: an inline handler that long is passed on
    the first lines or not read.
    """
    window = content[start:start + _CALL_WINDOW]
    close = find_matching_paren(window, window.find("("))
    return line if close < 0 else line + window.count("\n", 0, close)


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
    """Every function the analyzers saw passed as an argument, by place."""
    root_prefix = normalize_path(repo_root).rstrip("/") + "/"
    by_id: dict[str, Symbol] = {s.id: s for s in symbols}
    passed: HandedOver = defaultdict(dict)
    for edge in edges:
        if edge.evidence_type not in HANDED_OVER_EVIDENCE:
            continue
        src, dst = by_id.get(edge.src), by_id.get(edge.dst)
        if src is not None and dst is not None and dst.kind in ("function", "method"):
            passed[(_relative(src.path, root_prefix), edge.line)].setdefault(dst.id, (dst, edge))
    return passed


def site_handlers(
    sites: list[Symbol],
    passed: HandedOver,
    concept: str,
    evidence: Collection[str],
    repo_root: Path,
) -> Iterator[tuple[Symbol, Symbol, Edge]]:
    """``(site, handler, reference edge)`` for each site whose handler is known.

    ``evidence`` names which of :data:`HANDED_OVER_EVIDENCE` the caller reads.
    """
    root_prefix = normalize_path(repo_root).rstrip("/") + "/"
    lines = [
        (site, (_relative(site.path, root_prefix), site.span.start_line), site.span.end_line)
        for site in sites if site.span is not None
    ]
    per_line = Counter(key for _, key, _ in lines)
    for site, key, end_line in lines:
        if per_line[key] != 1:
            continue
        path, start_line = key
        found = passed.get(key) or {
            target: known
            for line in range(start_line + 1, end_line + 1)
            for target, known in passed.get((path, line), {}).items()
        }
        candidates = [(h, e) for h, e in found.values() if e.evidence_type in evidence]
        # A function passed from INSIDE another candidate (a callback
        # registered in the handler's own body, on the same line) is not
        # the site's: keep the outermost.
        inner = {h.id for h, _ in candidates}
        candidates = [(h, e) for h, e in candidates if e.src not in inner]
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
