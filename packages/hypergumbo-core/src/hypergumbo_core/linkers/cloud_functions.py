# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: a function a deployment file declares to the code that runs when the cloud starts it.

An AWS Lambda handler has no caller in the code: ``Handler: app.lambda_handler``
in a template is what calls it. Without that line the handler reads as dead
code, and a slice that reaches a queue ends there. This pass turns the line
into an edge.

What it makes
-------------
For each declared function (``_deployment_files``: AWS SAM and CloudFormation
templates, ``serverless.yml``) whose handler is found:

* a node for the declaration, ``kind="resource"`` as Terraform's resources
  are, at its lines in the deployment file;
* a ``dispatches_to`` edge from it to the handler;
* for an HTTP event that states a method and a path, a route marker, the same
  node every web framework's route has, with its own ``dispatches_to`` edge: an
  HTTP client's request is then joined to it by the ``http`` linker.

The declaration is an ENTRY POINT, as a manifest's executable is: the cloud
runtime starts a process there. Its concept says what does: ``route_handler``
when any event brings a request from outside (so a security verdict counts it
as an ingress), ``scheduled_task`` when only a clock does, ``event_handler``
otherwise. No concept is written on the handler itself; a linker does not
change a node another pass made.

Which function is the handler
-----------------------------
The handler string names one function in one file, and the template says which
directory it is relative to. That path is looked up, never searched for:

* Python: ``pkg/app.run`` or ``pkg.app.run`` is ``run`` in ``pkg/app.py`` or
  ``pkg/app/__init__.py``;
* JavaScript and TypeScript: ``src/app.run`` is what ``src/app.js`` (or
  ``.ts``, ``.mjs``, ...) EXPORTS as ``run``, read from the export statement,
  so ``exports.run = start`` gives ``start``, and a function written in place
  (``exports.run = async () => {..}``) is named ``run``;
* Java, Kotlin, Scala: ``pkg.Class::method`` is the method of that qualified
  name under the code directory; a bare class means ``handleRequest``, the
  method of Lambda's interface.

Zero functions or two (``app.js`` beside ``app.ts``, overloads, a second
definition of the name) give no edge and no node. Nor does a handler that is a
value: ``handler = Mangum(app)``, ``export const run = middy(start)``. Go,
.NET, Ruby and container images state no function.

A queue
-------
``sqs.send_message(QueueUrl=os.environ["ORDERS_URL"])`` reaches the functions an
``SQS`` event starts, when the code and the template state every step: the
argument is read from that environment variable; the template sets the variable
to a queue it declares, on each function whose code directory holds the sending
file and that sets it at all; and the event names the same queue. Two functions
that share the file and set the variable to different queues give no edge. The
edge is the message-queue linker's own kind (``event_publishes``,
``channel_kind="queue"``), from the publisher node that linker made.

SNS topics, S3 buckets and ``AWS::Lambda::EventSourceMapping`` are not joined
to a sender, and Terraform is not read.
"""
from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

from ..analyze.base import make_route_symbol, make_symbol_id
from ..ir import PASS_VERSION, AnalysisRun, Edge, Span, Symbol, make_pass_id
from ..overload_arity import scoped_stable_id
from ..pass_silence import silence_reason_for_candidates
from ..paths import normalize_path
from ..taxonomy import JS_TS_LANGUAGES, extension_suffixes
from ._deployment_files import (
    HTTP_EVENTS,
    SCHEDULE_EVENTS,
    DeclaredFunction,
    read_declared_functions,
)
from ._name_args import EnvironmentResolver
from ._text_filters import read_masked_source
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

PASS_ID = make_pass_id("cloud-functions-linker")

_JVM_LANGUAGES = frozenset({"java", "kotlin", "scala"})

#: The method Lambda calls on a class named without one.
_JVM_DEFAULT_METHOD = "handleRequest"

#: The deployment file states the handler and the path it is relative to.
_CONFIDENCE = 0.95

#: The variable and the queue are both stated; that the sending file runs in
#: the function that sets the variable is read from the code directory.
_QUEUE_CONFIDENCE = 0.9

_QUEUE_URL = re.compile(r"QueueUrl\s*[=:]\s*([^\n]*)")

_JS_NAME = re.compile(r"[A-Za-z_$][\w$]*")

#: The start of a function expression: ``function``, ``e =>``, ``(a, b) =>``.
_JS_FUNCTION = re.compile(
    r"\s*(?:async\b\s*)?"
    r"(?:function\b|[\w$]+\s*=>|\((?:[^()]|\([^()]*\))*\)\s*=>)")


def _es_item(item: str) -> tuple[str, str]:
    """``start as run`` in an export list: the name inside, the name outside."""
    inside, _, outside = item.strip().partition(" as ")
    return inside.strip(), outside.strip() or inside.strip()


def _commonjs_item(item: str) -> tuple[str, str]:
    """``run: start`` in an object given to ``module.exports``."""
    outside, _, inside = item.partition(":")
    return inside.strip() or outside.strip(), outside.strip()


#: The two ways a JavaScript file exports a list of names, and how an item of
#: each renames. An object holding braces of its own is not read.
_EXPORT_LISTS = (
    (re.compile(r"^\s*export\s*\{([^}]*)\}(?!\s*from\b)", re.MULTILINE), _es_item),
    (re.compile(r"(?<![\w$.])module\.exports\s*=\s*\{([^{}]*)\}"), _commonjs_item),
)


class _Code:
    """The functions of the map, by where a handler string looks for them."""

    def __init__(self, ctx: LinkerContext) -> None:
        self._root = ctx.repo_root
        self._files: set[str] = {s.path for s in ctx.symbols if s.kind == "file"}
        self._named: dict[tuple[str, str], list[Symbol]] = defaultdict(list)
        self._methods: dict[str, list[Symbol]] = defaultdict(list)
        for symbol in ctx.symbols:
            if symbol.protocol_origin is not None:
                continue
            self._named[(symbol.path, symbol.name)].append(symbol)
            if symbol.kind == "method" and symbol.language in _JVM_LANGUAGES:
                self._methods[symbol.qualified_name or ""].append(symbol)

    def handler_of(self, declared: DeclaredFunction) -> Symbol | None:
        """The one function ``declared`` starts, or ``None``."""
        runtime = declared.runtime
        found: list[Symbol] = []
        if runtime.startswith("python") or not runtime:
            found += self._python(declared)
        if runtime.startswith("nodejs") or not runtime:
            found += self._javascript(declared)
        if runtime.startswith("java") or not runtime:
            found += self._jvm(declared)
        return found[0] if len(found) == 1 else None

    def _in_file(self, path: str, name: str) -> list[Symbol]:
        """The function ``name`` of ``path``, unless the file gives the name to
        anything else as well."""
        named = self._named.get((path, name), [])
        return named if len(named) != 1 or named[0].kind == "function" else []

    def _python(self, declared: DeclaredFunction) -> list[Symbol]:
        module, _, name = declared.handler.rpartition(".")
        base = posixpath.normpath(
            posixpath.join(declared.code_dir, module.replace(".", "/")))
        return [
            symbol for path in (f"{base}.py", f"{base}/__init__.py")
            for symbol in self._in_file(path, name)
        ]

    def _javascript(self, declared: DeclaredFunction) -> list[Symbol]:
        directory, _, last = declared.handler.rpartition("/")
        stem, _, name = last.partition(".")
        base = posixpath.normpath(posixpath.join(declared.code_dir, directory, stem))
        found: list[Symbol] = []
        for suffix in sorted(extension_suffixes(*JS_TS_LANGUAGES)):
            path = f"{base}{suffix}"
            if path not in self._files:
                continue
            source = read_masked_source(self._root / path, errors="replace")
            local = _exported(source, name)
            if local is not None:
                found += self._in_file(path, local)
        return found

    def _jvm(self, declared: DeclaredFunction) -> list[Symbol]:
        owner, _, method = declared.handler.partition("::")
        name = f"{owner.replace('$', '.')}.{method or _JVM_DEFAULT_METHOD}"
        return [
            symbol for symbol in self._methods.get(name, [])
            if _holds(declared.code_dir, symbol.path)
        ]


def _holds(directory: str, path: str) -> bool:
    return not directory or path.startswith(directory + "/")


def _exported(source: str, name: str) -> str | None:
    """The name a JavaScript file gives, inside, to what it exports as ``name``.

    ``None`` when no export states it, when two do, or when what is exported is
    an expression, not a name or a function written in place.
    """
    n = re.escape(name)
    found = re.findall(
        rf"^\s*export\s+(?:async\s+)?(?:function\s*\*?|const|let|var)\s*\b({n})\b",
        source, re.MULTILINE)
    found += [
        name if _JS_FUNCTION.match(source, assigned.start(1)) else assigned[1].strip()
        for assigned in
        re.finditer(rf"(?<![\w$.])(?:module\.)?exports\.{n}\s*=(?!=)([^;\n]*)", source)
    ]
    for form, renamed in _EXPORT_LISTS:
        for listed in form.findall(source):
            for item in listed.split(","):
                inside, outside = renamed(item)
                if outside == name:
                    found.append(inside)
    return found[0] if len(found) == 1 and _JS_NAME.fullmatch(found[0]) else None


def _concept(declared: DeclaredFunction) -> str:
    """What starts ``declared``, as the concept its entry point is read from."""
    kinds = {event.kind for event in declared.events}
    if kinds & HTTP_EVENTS:
        return "route_handler"
    return "scheduled_task" if kinds and kinds <= SCHEDULE_EVENTS else "event_handler"


def _declaration(declared: DeclaredFunction, run: AnalysisRun) -> Symbol:
    """The node of a declaration, in its deployment file."""
    return Symbol(
        id=make_symbol_id(
            "yaml", declared.template, declared.line, declared.end_line,
            declared.name, "resource"),
        name=declared.name,
        kind="resource",
        language="yaml",
        path=declared.template,
        span=Span(
            start_line=declared.line, end_line=declared.end_line, start_col=0, end_col=0),
        stable_id=scoped_stable_id(
            kind="resource", lang="yaml", path=declared.template, name=declared.name),
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        meta={"concepts": [{"concept": _concept(declared), "framework": "AWS Lambda"}]},
    )


def _routes(declared: DeclaredFunction, run: AnalysisRun) -> Iterator[Symbol]:
    """The route marker of each HTTP event that states a method and a path."""
    for event in declared.events:
        if event.route is None:
            continue
        method, path = event.route
        yield make_route_symbol(
            language="yaml",
            path=declared.template,
            span=Span(
                start_line=event.line, end_line=event.line, start_col=0, end_col=0),
            method=method,
            route_path=path,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            extra_meta={"route_framework": "aws-lambda"},
        )


def _dispatch(source: Symbol, handler: Symbol, line: int, run: AnalysisRun) -> Edge:
    return Edge.create(
        src=source.id,
        dst=handler.id,
        edge_type="dispatches_to",
        line=line,
        confidence=_CONFIDENCE,
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        evidence_type="dispatch_pattern",
        meta={"framework_dispatch": "aws_lambda"},
        # derived-from endpoints: the deployment file names the handler, which is looked up by path
        derived_from=[source.id, handler.id],
    )


# ---------------------------------------------------------------------------
# A queue: the publisher to the functions it starts
# ---------------------------------------------------------------------------


def _relative(path: str, root: Path) -> str:
    """A node's path from ``root``: a linker's node holds an absolute one."""
    return normalize_path(path).removeprefix(normalize_path(root) + "/")


def _call_at(source: str) -> str:
    """``source`` to the end of its first call. Brackets in strings are left
    out of the count."""
    depth = 0
    for token in re.finditer(r"""(["'`])(?:\\.|(?!\1).)*\1|[()]""", source, re.DOTALL):
        depth += {"(": 1, ")": -1}.get(token.group(), 0)
        if depth == 0 and token.group() == ")":
            return source[:token.end()]
    return source


def _sent_to(publisher: Symbol, root: Path, path: str) -> str | None:
    """The environment variable a send call reads its queue's URL from."""
    assert publisher.span is not None  # a node made from a line of a file
    source = read_masked_source(root / path, errors="replace")
    call = _call_at("".join(source.splitlines(keepends=True)[publisher.span.start_line - 1:]))
    written = _QUEUE_URL.search(call)
    if written is None or call.partition("\n")[0].count("QueueUrl") > 1:
        return None
    resolver = EnvironmentResolver(source, publisher.discovery_language or "")
    return resolver.variable(written.group(1))


def _queue_named(
    functions: list[DeclaredFunction], path: str, variable: str,
) -> str | None:
    """The queue ``variable`` holds where ``path`` runs, by one template."""
    held = {
        declared.environment[variable] for declared in functions
        if variable in declared.environment and _holds(declared.code_dir, path)
    }
    return held.pop() if len(held) == 1 else None


def _queue_edges(
    ctx: LinkerContext, declared: list[DeclaredFunction],
    nodes: dict[tuple[str, str], Symbol], run: AnalysisRun,
) -> Iterator[Edge]:
    """An edge from each publisher to each function its queue starts."""
    templates: dict[str, list[DeclaredFunction]] = defaultdict(list)
    for function in declared:
        templates[function.template].append(function)
    consumers = [
        (function, event.queue) for function in declared for event in function.events
        if event.queue is not None and (function.template, function.name) in nodes
    ]
    if not consumers:
        return
    for publisher in ctx.symbols:
        meta = publisher.meta or {}
        if meta.get("framework_role") != "mq_publisher" or meta.get("queue_type") != "sqs":
            continue
        path = _relative(publisher.path, ctx.repo_root)
        variable = _sent_to(publisher, ctx.repo_root, path)
        if variable is None:
            continue
        for function, queue in consumers:
            if _queue_named(templates[function.template], path, variable) != queue:
                continue
            node = nodes[(function.template, function.name)]
            yield Edge.create(
                src=publisher.id,
                dst=node.id,
                edge_type="event_publishes",
                line=publisher.span.start_line if publisher.span else 0,
                confidence=_QUEUE_CONFIDENCE,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="topic_match",
                access_mode="write",
                channel=queue,
                meta={
                    "channel_kind": "queue",
                    "queue_type": "sqs",
                    "topic_identifier": variable,
                },
                # derived-from endpoints: the publisher's queue and the declaration's event name one
                #   resource of the template
                derived_from=[publisher.id, node.id],
            )


@register_linker(
    "cloud-functions-linker",
    # After message-queue-linker (55), whose publisher nodes it reads, and
    # before http-linker (60), which reads the route markers it makes.
    priority=57,
    description="Link functions declared in cloud deployment files to their handlers",
    # CNF: the analyzers that emit the functions a handler string can name. The
    # publisher nodes of message-queue-linker are read too; a repository that
    # has none still has its handlers linked, so that is no requirement.
    depends_on=[["java", "javascript", "kotlin", "python", "scala"]],
    # Always: a template is found by its first bytes, which no framework
    # detection reads, and a repository without one costs that one look.
    activation=LinkerActivation(always=True),
)
def link_cloud_functions(ctx: LinkerContext) -> LinkerResult:
    """Link each function a deployment file declares to its handler."""
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    declared = read_declared_functions(ctx.repo_root)
    run.silence_reason = silence_reason_for_candidates(declared)
    result = LinkerResult(run=run)
    if not declared:
        return result
    code = _Code(ctx)
    nodes: dict[tuple[str, str], Symbol] = {}
    for function in declared:
        handler = code.handler_of(function)
        if handler is None:
            continue
        node = _declaration(function, run)
        nodes[(function.template, function.name)] = node
        for source in (node, *_routes(function, run)):
            assert source.span is not None  # made above, from a line of the file
            result.symbols.append(source)
            result.edges.append(
                _dispatch(source, handler, source.span.start_line, run))
    result.edges.extend(_queue_edges(ctx, declared, nodes, run))
    return result
