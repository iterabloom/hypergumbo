# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker helper: the functions a cloud deployment file declares.

A deployment file says which function of the code a cloud runtime starts, and
on what. Two formats are read, both YAML:

* a CloudFormation template, with or without the AWS SAM transform: each
  ``AWS::Serverless::Function`` or ``AWS::Lambda::Function`` resource, its
  ``Handler``, ``Runtime``, code directory (``CodeUri``, or a ``Code`` that is a
  path), ``Environment`` and ``Events``. SAM's ``Globals: Function:`` supplies
  what a resource leaves out;
* a Serverless Framework service file (``serverless.yml``) whose provider is
  AWS: each entry of ``functions:``, with ``provider:`` in the part of Globals.
  A handler there is written from the service file's own directory.

What is read, and what it costs
-------------------------------
A YAML file is opened only for its first bytes, unless its name is
``template`` or ``serverless``. It is parsed only when those bytes name the
format and the text declares a function, so a repository of Kubernetes
manifests pays one short read per file.

The parser builds the YAML node tree (``yaml.compose``) and constructs nothing
from it: ``!Ref``, ``!GetAtt`` and ``!Sub`` are tags on plain nodes, an unknown
tag is no error and no tag can run anything. The tree also keeps each
declaration's lines.

What counts as stated
---------------------
Only a plain scalar is a value. ``Handler: !Ref Name`` states no handler, and a
mapping that takes keys from elsewhere (``<<: *defaults``) may hide one, so a
function with such a mapping is left out. Code that is not a directory of the
repository (an S3 address, an image, inline text, an absolute path) declares
nothing here. An archive does for Java alone, whose handler is a class name
unique to the sources and not a path into the archive: the sources are then
the template's own directory.

A reference to a queue counts when it names an ``AWS::SQS::Queue`` of the same
file: its ``Arn`` in an event, its URL (``!Ref``) in an environment variable.
"""
from __future__ import annotations

import posixpath
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..discovery import find_files
from ..paths import normalize_path
from ._text_filters import read_source_text
from .openapi import _last_line

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

#: How much of a YAML file is read to see whether it is a template.
_HEAD_BYTES = 2048
_TEMPLATE_MARKS = (b"AWSTemplateFormatVersion", b"AWS::Serverless-")

_FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
_QUEUE_TYPE = "AWS::SQS::Queue"

#: Event names of both formats, in lower case, that carry a request from
#: outside, and those a clock starts.
HTTP_EVENTS = frozenset({"api", "httpapi", "http", "url", "alb", "websocket"})
SCHEDULE_EVENTS = frozenset({"schedule", "schedulev2"})

#: The key that takes the rest of a mapping from elsewhere.
_MERGE_KEY = "<<"


@dataclass(frozen=True)
class Event:
    """One thing that starts a declared function."""

    kind: str  # the format's own name in lower case: ``sqs``, ``httpapi``
    line: int
    route: tuple[str, str] | None = None  # (method, path) of an HTTP event
    queue: str | None = None  # the queue resource of the same file


@dataclass(frozen=True)
class DeclaredFunction:
    """A function a deployment file tells the cloud runtime to start."""

    name: str
    template: str  # the file, repo-relative
    line: int
    end_line: int
    handler: str
    runtime: str  # empty when the file does not state one
    code_dir: str  # repo-relative; empty for the repository's root
    events: tuple[Event, ...]
    #: Environment variable -> the queue resource whose URL it holds, or
    #: ``None`` when it holds something else.
    environment: Mapping[str, str | None]


def read_declared_functions(root: Path) -> list[DeclaredFunction]:
    """Every function the deployment files under ``root`` declare."""
    return [
        declared
        for path in find_files(root, ["*.yaml", "*.yml"]) if _may_declare(path)
        for declared in _read_file(path, normalize_path(path.relative_to(root)))
    ]


def _may_declare(path: Path) -> bool:
    """Whether the file's name or its first bytes are a deployment file's."""
    stem = path.stem.lower()
    if stem == "template" or stem.partition("-")[0].partition(".")[0] == "serverless":
        return True
    try:
        with path.open("rb") as handle:
            head = handle.read(_HEAD_BYTES)
    except OSError:
        return False
    return any(mark in head for mark in _TEMPLATE_MARKS)


def _read_file(path: Path, template: str) -> Iterator[DeclaredFunction]:
    try:
        text = read_source_text(path, errors="replace")
    except OSError:
        return
    if not any(kind in text for kind in (*_FUNCTION_TYPES, "functions:")):
        return
    try:
        document = _fields(yaml.compose(text, Loader=_YAML_LOADER))
    except (yaml.YAMLError, RecursionError):
        return
    lines = text.splitlines()
    if "functions" in document:
        yield from _service_functions(document, template, lines)
    else:
        yield from _template_functions(document, template, lines)


# ---------------------------------------------------------------------------
# YAML nodes
# ---------------------------------------------------------------------------


def _entries(node: yaml.Node | None) -> list[tuple[str, int, yaml.Node]]:
    """``(key, the key's 1-based line, value)`` of a mapping node; empty for
    any other node."""
    if not isinstance(node, yaml.MappingNode):
        return []
    return [
        (key.value, key.start_mark.line + 1, value)
        for key, value in node.value if isinstance(key, yaml.ScalarNode)
    ]


def _fields(node: yaml.Node | None) -> dict[str, yaml.Node]:
    """A mapping node's values by key."""
    return {key: value for key, _, value in _entries(node)}


def _text(node: yaml.Node | None) -> str:
    """A plain scalar's text; empty for a tagged one (``!Ref X``) or no scalar."""
    if isinstance(node, yaml.ScalarNode) and not node.tag.startswith("!"):
        return str(node.value)
    return ""


def _reference(node: yaml.Node) -> tuple[str, str]:
    """``(resource, attribute)`` a CloudFormation reference names.

    ``!Ref Q`` and ``Ref: Q`` give ``("Q", "Ref")``; ``!GetAtt Q.Arn``,
    ``!GetAtt [Q, Arn]`` and ``Fn::GetAtt: [Q, Arn]`` give ``("Q", "Arn")``.
    Anything else names no resource.
    """
    fields = _fields(node)
    tag = node.tag
    if len(fields) == 1:
        (key, node), = fields.items()
        tag = {"Ref": "!Ref", "Fn::GetAtt": "!GetAtt"}.get(key, "")
    if tag == "!Ref" and isinstance(node, yaml.ScalarNode):
        return str(node.value), "Ref"
    if tag == "!GetAtt":
        parts = (
            [_text(part) for part in node.value] if isinstance(node, yaml.SequenceNode)
            else str(node.value).split(".", 1)
        )
        if len(parts) == 2:
            return parts[0], parts[1]
    return "", ""


def _queues(resources: Mapping[str, yaml.Node]) -> frozenset[str]:
    return frozenset(
        name for name, node in resources.items() if _text(_fields(node).get("Type")) == _QUEUE_TYPE)


def _consumed_queue(node: yaml.Node | None, queues: frozenset[str]) -> str | None:
    """The queue of the same file whose ARN an event names."""
    name, attribute = _reference(node) if node is not None else ("", "")
    return name if attribute == "Arn" and name in queues else None


def _environment(
    queues: frozenset[str], *levels: yaml.Node | None,
) -> dict[str, str | None]:
    """The variables the ``levels`` set, a later level over an earlier one."""
    found: dict[str, str | None] = {}
    for level in levels:
        for name, value in _fields(level).items():
            resource, attribute = _reference(value)
            holds_url = attribute in ("Ref", "QueueUrl") and resource in queues
            found[name] = resource if holds_url else None
    return found


def _route(method: str, path: str) -> tuple[str, str] | None:
    """A stated HTTP route; the formats write any method as ``any`` or ``*``."""
    if not method or not path:
        return None
    verb = method.upper()
    return ("ANY" if verb == "*" else verb), "/" + path.lstrip("/")


def _directory(template: str, written: str, runtime: str) -> str | None:
    """The repository directory a template's code path names, if it is one."""
    if not written or "://" in written or written.startswith("/"):
        return None
    if written.endswith((".jar", ".zip")):
        if not runtime.startswith("java"):
            return None
        written = "."
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(template), written))
    return "" if joined == "." else joined


# ---------------------------------------------------------------------------
# CloudFormation and SAM
# ---------------------------------------------------------------------------


def _template_functions(
    document: Mapping[str, yaml.Node], template: str, lines: list[str],
) -> Iterator[DeclaredFunction]:
    shared = _fields(_fields(document.get("Globals")).get("Function"))
    queues = _queues(_fields(document.get("Resources")))
    for name, line, node in _entries(document.get("Resources")):
        resource = _fields(node)
        kind = _text(resource.get("Type"))
        own = _fields(resource.get("Properties"))
        if kind not in _FUNCTION_TYPES:
            continue
        serverless = kind == _FUNCTION_TYPES[0]
        given = {**shared, **own} if serverless else own
        handler, runtime = _text(given.get("Handler")), _text(given.get("Runtime"))
        code_dir = _directory(
            template, _text(given.get("CodeUri" if serverless else "Code")), runtime)
        if not handler or code_dir is None or _MERGE_KEY in given:
            continue
        yield DeclaredFunction(
            name=name,
            template=template,
            line=line,
            end_line=_last_line(lines, node.end_mark, line),
            handler=handler,
            runtime=runtime,
            code_dir=code_dir,
            events=tuple(_template_events(own, queues)),
            environment=_environment(
                queues, *(_fields(level.get("Environment")).get("Variables")
                          for level in ((shared, own) if serverless else (own,)))),
        )


def _template_events(
    function: Mapping[str, yaml.Node], queues: frozenset[str],
) -> Iterator[Event]:
    if "FunctionUrlConfig" in function:
        yield Event("url", function["FunctionUrlConfig"].start_mark.line + 1)
    for _, line, node in _entries(function.get("Events")):
        event = _fields(node)
        given = _fields(event.get("Properties"))
        kind = _text(event.get("Type")).lower()
        yield Event(
            kind=kind,
            line=line,
            route=_route(_text(given.get("Method")), _text(given.get("Path")))
            if kind in HTTP_EVENTS else None,
            queue=_consumed_queue(given.get("Queue"), queues),
        )


# ---------------------------------------------------------------------------
# Serverless Framework
# ---------------------------------------------------------------------------


def _service_functions(
    document: Mapping[str, yaml.Node], template: str, lines: list[str],
) -> Iterator[DeclaredFunction]:
    provider = _fields(document.get("provider"))
    if "aws" not in (_text(provider.get("name")), _text(document.get("provider"))):
        return
    queues = _queues(_fields(_fields(document.get("resources")).get("Resources")))
    for name, line, node in _entries(document["functions"]):
        own = _fields(node)
        handler = _text(own.get("handler"))
        if not handler or _MERGE_KEY in own:
            continue
        yield DeclaredFunction(
            name=name,
            template=template,
            line=line,
            end_line=_last_line(lines, node.end_mark, line),
            handler=handler,
            runtime=_text(own.get("runtime")) or _text(provider.get("runtime")),
            code_dir=posixpath.dirname(template),
            events=tuple(_service_events(own, queues)),
            environment=_environment(
                queues, provider.get("environment"), own.get("environment")),
        )


def _service_events(
    function: Mapping[str, yaml.Node], queues: frozenset[str],
) -> Iterator[Event]:
    if "url" in function and _text(function["url"]) != "false":
        yield Event("url", function["url"].start_mark.line + 1)
    listed = function.get("events")
    for item in listed.value if isinstance(listed, yaml.SequenceNode) else ():
        for name, line, node in _entries(item):
            given = _fields(node)
            method, _, path = _text(node).partition(" ")
            yield Event(
                kind=name.lower(),
                line=line,
                route=_route(
                    _text(given.get("method")) or method, _text(given.get("path")) or path)
                if name.lower() in HTTP_EVENTS else None,
                queue=_consumed_queue(given.get("arn", node), queues),
            )
