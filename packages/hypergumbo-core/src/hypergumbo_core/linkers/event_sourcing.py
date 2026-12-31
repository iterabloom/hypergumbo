# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protocol linker: event sourcing for detecting event publishers and subscribers.

This linker detects event-driven patterns (EventEmitter, Django signals, Spring
events) and links event publishers to their subscribers.

``depends_on`` is EMPTY because no edge of this linker needs a pass's output
(WI-zujan). ``link_events(root, ...)`` finds its own files
(``_find_source_files``) and MINTS BOTH ENDS of every edge it emits. It reads
``ctx.symbols`` and ``ctx.edges`` for the import graph alone, which withholds a
site that names a framework (below) when the analyzers made none.

A subscriber is only an edge DESTINATION here. It states how the event reaches
its function (``meta["receive_form"]``: ``registered`` for a call given a
handler, ``declared`` for a decorator on one, else ``unresolved``), and the
enclosure pass links the node to that function with ``dispatches_to``
(``_registration_sites``).

That edge lets a slice cross from every publisher of the name to the handler,
so a site states a form only when its event is named well enough that a shared
name means a shared event (:func:`_names_its_event`). ``emit('data')`` and
``on('data', h)`` in one repository are two streams far more often than one,
and there the subscriber stays a node with no edge out. Never followed:

- a one-word event, except on python's ``event_bus``, which is one bus in a
  repository: ``emitter.on``, ``key_events.on`` and a Java or Go ``x.on`` may
  be any object;
- a Django signal of one word (``signal.connect``, ``client.connect``): the
  scan sees the receiver's name, which a parameter may have too. Two signals
  of one longer name, in two applications, are still taken for one;
- an event written as a variable (``emitter.on(name, h)``);
- a Go channel: its name is a local variable;
- ``@EventListener`` and Guava's ``@Subscribe``: the event is a type the scan
  does not read, and every site has one name.

A site that names a framework (a Django signal's ``x.send(...)`` /
``x.connect(...)`` / ``@receiver(x)``, Spring's ``publishEvent`` /
``@EventListener``) matches names any code may use (``sock.send``,
``sqlite3.connect``, a project's own ``@EventListener``). It keeps the
framework's name only with the evidence a framework label needs
(``framework_evidence``): the file is in the framework's language, and it
imports the framework (:data:`FRAMEWORK_EVIDENCE` names the pattern file whose
modules count) itself or, in Python, along the signal's own name from a
module of the repository that does (``order_placed`` of
``from .signals import order_placed``). The Django rows are also scanned only
when the repository has Django at all (WI-pitit).

Detected Patterns
-----------------
JavaScript (EventEmitter, custom events):
- emitter.emit('eventName', data) - literal event name
- emitter.emit(EVENT_NAME, data) - variable event name
- emitter.on('eventName', handler) - literal event name
- emitter.on(EVENT_NAME, handler) - variable event name
- emitter.once('eventName', handler)
- emitter.addListener('eventName', handler)
- emitter.addEventListener('eventName', handler)
- emitter.addEventListener(EVENT_NAME, handler)
- emitter.dispatchEvent(new CustomEvent('eventName'))

Python (Django signals, custom events). The three Django-signal rows are
scanned only when ``django`` is in ``detected_frameworks`` (or when no
framework set was supplied at all), and a site found keeps the name only in
a file that reaches Django (above); the EventBus rows are unconditional:
- signal.send(sender, **kwargs) - Django signals (identifier-based)
- signal.connect(receiver, sender)
- @receiver(signal, sender=Sender)
- EventBus.publish('eventName', data) - literal event name
- EventBus.publish(EVENT_NAME, data) - variable event name
- EventBus.subscribe('eventName', handler)
- EventBus.subscribe(EVENT_NAME, handler)
- @on_event / @event_handler / @listen / @subscribe('eventName' | EVENT_NAME)
  on handlers

Java (Spring ApplicationEvent; a site in a package that imports no Spring
module is dropped):
- applicationEventPublisher.publishEvent(event)
- @EventListener on methods
- @TransactionalEventListener

Java (Guava EventBus, and framework-agnostic shapes):
- eventBus.post(event)
- @Subscribe on methods
- generic emitters: fire / dispatch / notify / raise
- generic listeners: register / addListener / addEventListener / subscribe / on

Go:
- channel send / receive (ch <- v, <-ch)
- event-bus publish / subscribe calls

Event Name Detection
--------------------
An event name is written as a string literal or as an identifier. The shared
``_name_args`` helper (WI-misod) classifies each site (``event_type``):
- ``literal``: emitter.emit('user_created') -> event 'user_created'
- ``constant``: const EVENT = 'user_created'; emitter.emit(EVENT) -> event
  'user_created' (same-file module-scope string constant; ``event_identifier``
  keeps 'EVENT')
- ``unresolved``: emitter.emit(events.USER_CREATED) -> event NOT known (meta
  ``event_name`` is None, ``event_identifier`` keeps the text)
- ``variable``: Django signals and Go channels, whose identity IS the identifier
  (``post_save``, ``ch``); there is no string to resolve.

Publishers join subscribers on the (case-folded) event VALUE when both are
known (confidence 0.85). When either side's value is unknown they join only on
an equal IDENTIFIER (confidence 0.65) -- an identifier's text is never compared
with an event string.

How It Works
------------
1. Scan source files for event patterns
2. Extract event names from publishers and subscribers, resolving identifiers
   to same-file string constants
3. Match publishers to subscribers by event value (or, when a value is
   unknown, by identifier)
4. Create event_publishes edges with confidence based on what the join compared

Why This Design
---------------
- Event-driven architecture is common in modern applications
- Cross-language event detection enables full-stack event tracing
- Topic/event name matching links producers to consumers
- Symbols for events enable slice traversal across event boundaries
- Variable event detection catches patterns where events are stored in constants
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterator

from ..analyze.base import find_matching_paren, make_protocol_stable_id, make_symbol_id
from ..discovery import find_non_test_files
from ..framework_evidence import ImportEvidence
from ..framework_patterns import _evidence_modules, load_framework_patterns
from ..framework_roles import DECLARED, REGISTERED, UNRESOLVED
from ..ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from ..pass_silence import silence_reason_for_candidates
from ..taxonomy import JS_TS_LANGUAGES, extension_globs, extension_suffixes
from ._registration_sites import HandlerArgument, handler_argument
from ._text_filters import js_ts_language_from_path
from .registry import LinkerContext, LinkerResult, register_linker, always_on_unreviewed
from ._text_filters import read_masked_source
from ._name_args import (
    KIND_LITERAL,
    KIND_UNRESOLVED,
    KIND_VARIABLE,
    NAME_ARG_RE,
    ConstantResolver,
    NameArg,
    name_arg_from_match,
    pair_by_name,
)

PASS_ID = make_pass_id("event-sourcing-linker")

#: The frameworks the scan names a site after -> the pattern file whose
#: import modules are the evidence for them.
FRAMEWORK_EVIDENCE: dict[str, str] = {"django": "django", "spring": "spring-boot"}


@dataclass
class EventPattern:
    """Represents a detected event publisher or subscriber."""

    event_name: str  # Event value when known, else the identifier written (label)
    pattern_type: str  # "publish" or "subscribe"
    line: int  # Line number in source
    file_path: str  # Source file path
    language: str  # Source language
    framework: str  # Framework: emitter, django, spring
    event_type: str = KIND_LITERAL  # literal | constant | unresolved | variable
    event_identifier: str | None = None  # identifier written at the site, if any
    receive_form: str | None = None  # subscribe only (``framework_roles``)
    handler: HandlerArgument | None = None  # the function a registering call passes
    end_line: int | None = None  # the handler's line, where it is not ``line``
    on_event_bus: bool = False  # python: the receiver is ``event_bus`` itself

    @property
    def arg(self) -> NameArg:
        """The site's event name as a :class:`NameArg` (WI-misod)."""
        return NameArg(self.event_name, self.event_type, self.event_identifier)

    @property
    def known_name(self) -> str | None:
        """The event's name as far as it is known: None only when unresolved."""
        return None if self.event_type == KIND_UNRESOLVED else self.event_name


@dataclass
class EventSourcingLinkResult:
    """Result of event sourcing linking."""

    edges: list[Edge] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    run: AnalysisRun | None = None


# Event argument (shared, ``_name_args``): a quoted string literal OR an
# identifier (EVENT_NAME, events.USER_CREATED), as two consecutive groups.
_EVENT_ARG = NAME_ARG_RE


def _named_event(
    arg: NameArg,
    pattern_type: str,
    line: int,
    file_path: Path,
    language: str,
    framework: str,
) -> EventPattern:
    """An :class:`EventPattern` whose event name is a classified :class:`NameArg`."""
    return EventPattern(
        event_name=arg.label,
        pattern_type=pattern_type,
        line=line,
        file_path=str(file_path),
        language=language,
        framework=framework,
        event_type=arg.kind,
        event_identifier=arg.identifier,
    )


#: The words of an event name: ``peer-disconnected``, ``joinRoom``, ``USER_LEFT``.
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
#: The parameter names python event buses take a handler under.
_BUS_HANDLER = ("handler", "callback", "listener")


def _names_its_event(pattern: EventPattern) -> bool:
    """Whether a site that names this event may be taken to mean the same one
    as another site that does.

    Python's ``event_bus`` is one bus, so any name does there. Any other
    receiver may be any object: a one-word name (``data``, ``close``,
    ``change``) is shared by unrelated ones, so two words are asked for
    (``joinRoom``, ``user:created``). A variable names nothing two files share
    (:attr:`NameArg.shared`); a Django signal is written as one, the object
    both files import (``post_save``), and its name is asked for two words too.
    """
    if pattern.framework != "django" and not pattern.arg.shared:
        return False
    # ``RoomEvent.Closed`` is one word: the owner is not part of the name.
    name = pattern.event_name if pattern.arg.value else pattern.event_name.rpartition(".")[2]
    return pattern.on_event_bus or len(_WORD.findall(name)) > 1


def _is_the_event_bus(content: str, start: int) -> bool:
    """Whether the python receiver at ``start`` is ``event_bus`` and not a
    longer name that ends in it (``my_event_bus``) or ``events``."""
    whole = start == 0 or not (content[start - 1].isalnum() or content[start - 1] == "_")
    return whole and _THE_EVENT_BUS.match(content, start) is not None


def _received(pattern: EventPattern, handler: HandlerArgument | None) -> EventPattern:
    """A subscriber whose call passes ``handler``, None when it names none."""
    if handler is None or not _names_its_event(pattern):
        return replace(pattern, receive_form=UNRESOLVED)
    return replace(
        pattern, receive_form=REGISTERED, handler=handler, end_line=handler.line)


def _marked(pattern: EventPattern, end_line: int | None) -> EventPattern:
    """A subscriber that marks the function declared on ``end_line``, None
    when it marks no function."""
    if end_line is None or not _names_its_event(pattern):
        return replace(pattern, receive_form=UNRESOLVED)
    return replace(pattern, receive_form=DECLARED, end_line=end_line)


#: What may stand between a python decorator and the function it decorates:
#: space, comments and other decorators, up to their arguments.
_PYTHON_BETWEEN = re.compile(r"(?:\s+|\#[^\n]*|@[\w.]+)+")
_PYTHON_DEF = re.compile(r"(?:async[ \t]+)?def\b")
#: Whether a python receiver is the bus itself (``event_bus``, ``app.EventBus``).
_THE_EVENT_BUS = re.compile(r"(?:event_bus|EventBus)\.", re.IGNORECASE)
#: What stands on the line before the bus of a decorator (``@app.events.on``).
_DECORATOR_PREFIX = re.compile(r"[ \t]*@[\w.]*")
_DECORATOR_NAME = re.compile(r"@?[\w.]+")


def _decorated_line(content: str, start: int, line: int) -> int | None:
    """The ``def`` line under the python decorator at ``start`` (on ``line``),
    whose function's span the decorator stands outside of. None for a
    decorated class, and for text that decorates nothing (an example in a
    string)."""
    at = start
    while content[(opened := _skipped(content, at)):opened + 1] == "(":
        close = find_matching_paren(content, opened)
        if close < 0:
            return None
        at = close + 1
    if not _PYTHON_DEF.match(content, opened):
        return None
    return line + content.count("\n", start, opened)


def _skipped(content: str, at: int) -> int:
    """Where the next arguments or declaration start, from ``at``: the rest of
    a decorator's own name, then what :data:`_PYTHON_BETWEEN` passes over."""
    name = _DECORATOR_NAME.match(content, at)
    at = name.end() if name else at
    between = _PYTHON_BETWEEN.match(content, at)
    return between.end() if between else at


# ============================================================================
# JavaScript EventEmitter patterns
# ============================================================================

# emitter.emit('eventName', ...) or emitter.emit(EVENT_NAME, ...)
JS_EMIT_PATTERN = re.compile(
    rf"(?:\w+)\.emit\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE,
)

# emitter.on('eventName', ...) or emitter.on(EVENT_NAME, ...)
JS_ON_PATTERN = re.compile(
    rf"(?:\w+)\.(?:on|once|addListener)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE,
)

# addEventListener('eventName', ...) or addEventListener(EVENT_NAME, ...)
JS_ADD_LISTENER_PATTERN = re.compile(
    rf"\.addEventListener\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE,
)

# dispatchEvent(new CustomEvent('eventName'))
JS_DISPATCH_EVENT_PATTERN = re.compile(
    r"dispatchEvent\s*\(\s*new\s+(?:Custom)?Event\s*\(\s*['\"]([^'\"]+)['\"]",
    re.MULTILINE,
)

# removeEventListener, removeListener patterns (for completeness)
JS_REMOVE_LISTENER_PATTERN = re.compile(
    rf"\.(?:removeEventListener|removeListener|off)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE,
)

# ============================================================================
# Python event patterns
# ============================================================================

# Django signals: signal.send(sender=...) or signal.send_robust(sender=...)
# Uses identifier matching - already supports "variables" (signal names are identifiers)
DJANGO_SIGNAL_SEND_PATTERN = re.compile(
    r"(\w+)\s*\.\s*(?:send|send_robust)\s*\(",
    re.MULTILINE,
)

# Django signals: signal.connect(receiver) or signal.connect(receiver, sender=...)
DJANGO_SIGNAL_CONNECT_PATTERN = re.compile(
    r"(\w+)\s*\.\s*connect\s*\(\s*(\w+)",
    re.MULTILINE,
)

# Django signals: @receiver(signal) or @receiver(signal, sender=Sender)
DJANGO_RECEIVER_DECORATOR_PATTERN = re.compile(
    r"@receiver\s*\(\s*(\w+)",
    re.MULTILINE,
)

# Python event bus: EventBus.publish('event', data) or EventBus.publish(EVENT_NAME, data)
PYTHON_EVENT_PUBLISH_PATTERN = re.compile(
    rf"(?:EventBus|event_bus|events?)\.(?:publish|emit|send|fire)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE | re.IGNORECASE,
)

# Python event bus: EventBus.subscribe('event', handler) or EventBus.subscribe(EVENT, handler)
PYTHON_EVENT_SUBSCRIBE_PATTERN = re.compile(
    rf"(?:EventBus|event_bus|events?)\.(?:subscribe|on|listen|register)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE | re.IGNORECASE,
)

# Python: @on_event('eventName') or @on_event(EVENT_NAME)
PYTHON_EVENT_DECORATOR_PATTERN = re.compile(
    rf"@(?:on_event|event_handler|listen|subscribe)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE | re.IGNORECASE,
)

# ============================================================================
# Java Spring event patterns
# ============================================================================

# applicationEventPublisher.publishEvent(event) or publisher.publishEvent(event)
SPRING_PUBLISH_PATTERN = re.compile(
    r"(?:applicationEventPublisher|publisher|eventPublisher)\s*\.\s*publishEvent\s*\(",
    re.MULTILINE | re.IGNORECASE,
)

# @EventListener annotation
SPRING_EVENT_LISTENER_PATTERN = re.compile(
    r"@EventListener(?:\s*\([^)]*\))?",
    re.MULTILINE,
)

# @TransactionalEventListener annotation
SPRING_TRANSACTIONAL_LISTENER_PATTERN = re.compile(
    r"@TransactionalEventListener(?:\s*\([^)]*\))?",
    re.MULTILINE,
)

# Guava EventBus: bus.post(new UserCreatedEvent())
JAVA_EVENTBUS_POST_PATTERN = re.compile(
    r"(\w+)\s*\.\s*post\s*\(",
    re.MULTILINE | re.IGNORECASE,
)

# Guava EventBus: @Subscribe annotation
JAVA_SUBSCRIBE_PATTERN = re.compile(
    r"@Subscribe\b",
    re.MULTILINE,
)

# Generic Java event publishing: fire/dispatch/notify with string literal arg
JAVA_GENERIC_PUBLISH_PATTERN = re.compile(
    rf"(\w+)\s*\.\s*(?:fire|dispatch|notify|raise)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE | re.IGNORECASE,
)

# Generic Java event subscribing: register/addListener with string literal arg
JAVA_GENERIC_SUBSCRIBE_PATTERN = re.compile(
    rf"(\w+)\s*\.\s*(?:register|addListener|addEventListener|subscribe|on)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE | re.IGNORECASE,
)


# ============================================================================
# Go event patterns
# ============================================================================

# Go channel send: ch <- value
GO_CHANNEL_SEND_PATTERN = re.compile(
    r"(\w+)\s*<-\s*\w+",
    re.MULTILINE,
)

# Go channel receive: val := <-ch or case val := <-ch
GO_CHANNEL_RECEIVE_PATTERN = re.compile(
    r"(?:(\w+)\s*:?=\s*)?<-\s*(\w+)",
    re.MULTILINE,
)

# What stands before an arrow that is no receive: the channel of a send
# (``ch <- v``, ``chans[i] <- v``) or the ``chan`` of a type (``chan<- int``).
# A keyword there opens an expression (``case <-ch``).
GO_ARROW_OPERAND_PATTERN = re.compile(
    r"(?<!\w)(?!(?:case|return|range|if|switch)\s*$)\w+\s*$|[)\]]\s*$"
)

# Go event bus publish: bus.Publish("event", ...) or bus.Emit("event", ...)
GO_EVENT_BUS_PUBLISH_PATTERN = re.compile(
    rf"(\w+)\s*\.\s*(?:Publish|Emit|Fire|Dispatch|Send|Notify)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE,
)

# Go event bus subscribe: bus.Subscribe("event", ...) or bus.On("event", ...)
GO_EVENT_BUS_SUBSCRIBE_PATTERN = re.compile(
    rf"(\w+)\s*\.\s*(?:Subscribe|On|Listen|Register|Handle)\s*\(\s*{_EVENT_ARG}",
    re.MULTILINE,
)


def _find_source_files(root: Path) -> Iterator[Path]:
    """Find files that might contain event patterns.

    Skips minified files (``*.min.js``, ``*.min.ts``) because minified
    libraries produce false-positive event publisher/subscriber symbols
    for generic names like ``start``, ``end``, ``error``.

    Skips test files because event patterns in tests are assertions
    (e.g. Hardhat/Chai ``expect(...).to.emit()``), not real event wiring.
    Without this filter, repos like openzeppelin-contracts produce hundreds
    of orphan ``event_publisher`` nodes from test assertions.
    """
    patterns = [  # JS/TS from the shared list (WI-hizon)
        "**/*.py", *extension_globs(*JS_TS_LANGUAGES), "**/*.java", "**/*.go",
    ]
    for path in find_non_test_files(root, patterns):
        if path.stem.endswith(".min"):
            continue
        yield path


def _detect_language(file_path: Path) -> str:
    """Detect language from file extension."""
    ext = file_path.suffix.lower()
    if ext == ".py":
        return "python"
    elif ext in extension_suffixes(*JS_TS_LANGUAGES):
        return "javascript"  # selects the JS/TS scanner; labels come from js_ts_language_from_path
    elif ext == ".java":
        return "java"
    elif ext == ".go":
        return "go"
    return "unknown"  # pragma: no cover


def _scan_javascript_events(file_path: Path, content: str) -> list[EventPattern]:
    """Scan JavaScript/TypeScript file for event patterns."""
    patterns: list[EventPattern] = []
    language = js_ts_language_from_path(file_path)
    resolver = ConstantResolver(content, language)

    # Emit patterns (publishers) - supports variables
    for match in JS_EMIT_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 1, 2, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_named_event(
            arg, "publish", line, file_path, js_ts_language_from_path(file_path), "emitter",
        ))

    # dispatchEvent patterns (publishers) - literal only (complex pattern)
    for match in JS_DISPATCH_EVENT_PATTERN.finditer(content):
        event_name = match.group(1)
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name=event_name,
            pattern_type="publish",
            line=line,
            file_path=str(file_path),
            language=js_ts_language_from_path(file_path),
            framework="emitter",
            event_type="literal",
        ))

    # On/once patterns (subscribers) - supports variables
    for match in JS_ON_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 1, 2, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_received(_named_event(
            arg, "subscribe", line, file_path, language, "emitter",
        ), handler_argument(content, match.start(), line, language, 1)))

    # addEventListener patterns (subscribers) - supports variables
    for match in JS_ADD_LISTENER_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 1, 2, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_received(_named_event(
            arg, "subscribe", line, file_path, language, "emitter",
        ), handler_argument(content, match.start(), line, language, 1)))

    return patterns


def _scan_python_events(
    file_path: Path, content: str, detected_frameworks: set[str] | None = None
) -> list[EventPattern]:
    """Scan Python file for event patterns.

    The Django-signal sub-scans (``.send`` / ``.connect`` / ``@receiver``)
    match framework-blind identifiers (``sqlite3.connect``, ``sock.send``),
    so they are gated on Django actually being detected (WI-pitit).
    ``detected_frameworks is None`` means "no framework info supplied" and stays
    permissive (unit callers testing the raw patterns); the production linker
    passes ``ctx.detected_frameworks`` (a real, possibly-empty set)."""
    patterns: list[EventPattern] = []
    resolver = ConstantResolver(content, "python")
    _django = detected_frameworks is None or "django" in detected_frameworks

    # Django signal.send patterns (publishers)
    # Uses identifier matching - signal names are always "variable" type
    for match in (DJANGO_SIGNAL_SEND_PATTERN.finditer(content) if _django else []):
        signal_name = match.group(1)
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name=signal_name,
            pattern_type="publish",
            line=line,
            file_path=str(file_path),
            language="python",
            framework="django",
            event_type=KIND_VARIABLE,  # Django signals are always identifiers
            event_identifier=signal_name,
        ))

    # Django signal.connect patterns (subscribers)
    for match in (DJANGO_SIGNAL_CONNECT_PATTERN.finditer(content) if _django else []):
        signal_name = match.group(1)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_received(EventPattern(
            event_name=signal_name,
            pattern_type="subscribe",
            line=line,
            file_path=str(file_path),
            language="python",
            framework="django",
            event_type=KIND_VARIABLE,  # Django signals are always identifiers
            event_identifier=signal_name,
        ), handler_argument(content, match.start(), line, "python", 0, ("receiver",))))

    # Django @receiver decorator patterns (subscribers)
    for match in (DJANGO_RECEIVER_DECORATOR_PATTERN.finditer(content) if _django else []):
        signal_name = match.group(1)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_marked(EventPattern(
            event_name=signal_name,
            pattern_type="subscribe",
            line=line,
            file_path=str(file_path),
            language="python",
            framework="django",
            event_type=KIND_VARIABLE,  # Django signals are always identifiers
            event_identifier=signal_name,
        ), _decorated_line(content, match.start(), line)))

    # Generic event bus publish patterns - supports variables
    for match in PYTHON_EVENT_PUBLISH_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 1, 2, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_named_event(
            arg, "publish", line, file_path, "python", "event_bus",
        ))

    # Generic event bus subscribe patterns - supports variables
    for match in PYTHON_EVENT_SUBSCRIBE_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 1, 2, resolver)
        line = content[: match.start()].count("\n") + 1
        site = replace(
            _named_event(arg, "subscribe", line, file_path, "python", "event_bus"),
            on_event_bus=_is_the_event_bus(content, match.start()),
        )
        # ``@app.events.on('x')`` decorates its handler; the call form is given it.
        line_start = content.rfind("\n", 0, match.start()) + 1
        if _DECORATOR_PREFIX.fullmatch(content, line_start, match.start()):
            patterns.append(_marked(site, _decorated_line(content, match.start(), line)))
        else:
            patterns.append(_received(site, handler_argument(
                content, match.start(), line, "python", 1, _BUS_HANDLER)))

    # Event handler decorator patterns - supports variables
    for match in PYTHON_EVENT_DECORATOR_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 1, 2, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_marked(_named_event(
            arg, "subscribe", line, file_path, "python", "event_bus",
        ), _decorated_line(content, match.start(), line)))

    return patterns


def _scan_java_events(file_path: Path, content: str) -> list[EventPattern]:
    """Scan Java file for event patterns."""
    patterns: list[EventPattern] = []
    resolver = ConstantResolver(content, "java")

    # Spring publishEvent patterns (publishers)
    for match in SPRING_PUBLISH_PATTERN.finditer(content):
        # For Spring events, we use a generic event name since the actual
        # event type is in the argument
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name="ApplicationEvent",
            pattern_type="publish",
            line=line,
            file_path=str(file_path),
            language="java",
            framework="spring",
        ))

    # Spring @EventListener patterns (subscribers)
    for match in SPRING_EVENT_LISTENER_PATTERN.finditer(content):
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name="ApplicationEvent",
            pattern_type="subscribe",
            line=line,
            file_path=str(file_path),
            language="java",
            framework="spring",
            receive_form=UNRESOLVED,
        ))

    # Spring @TransactionalEventListener patterns (subscribers)
    for match in SPRING_TRANSACTIONAL_LISTENER_PATTERN.finditer(content):
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name="ApplicationEvent",
            pattern_type="subscribe",
            line=line,
            file_path=str(file_path),
            language="java",
            framework="spring",
            receive_form=UNRESOLVED,
        ))

    # Guava EventBus: bus.post() — publish via posting event objects
    for match in JAVA_EVENTBUS_POST_PATTERN.finditer(content):
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name="EventBusEvent",
            pattern_type="publish",
            line=line,
            file_path=str(file_path),
            language="java",
            framework="event_bus",
        ))

    # Guava EventBus: @Subscribe annotation — method-level subscriber
    for match in JAVA_SUBSCRIBE_PATTERN.finditer(content):
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name="EventBusEvent",
            pattern_type="subscribe",
            line=line,
            file_path=str(file_path),
            language="java",
            framework="event_bus",
            receive_form=UNRESOLVED,
        ))

    # Generic Java event publishing: fire/dispatch/notify with string args
    for match in JAVA_GENERIC_PUBLISH_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 2, 3, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_named_event(
            arg, "publish", line, file_path, "java", "event_bus",
        ))

    # Generic Java event subscribing: register/addListener with string args
    for match in JAVA_GENERIC_SUBSCRIBE_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 2, 3, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_received(_named_event(
            arg, "subscribe", line, file_path, "java", "event_bus",
        ), handler_argument(content, match.start(), line, "java", 1)))

    return patterns


def _scan_go_events(file_path: Path, content: str) -> list[EventPattern]:
    """Scan Go file for event patterns.

    Detects two categories:
    - **Channel-based events**: ``ch <- value`` (publish) and ``val := <-ch``
      (subscribe).  Channel names serve as event names since Go channels are
      typed and named — the channel name is the best available identifier for
      matching publishers to subscribers.
    - **Event bus patterns**: ``bus.Publish("event", ...)`` and
      ``bus.Subscribe("event", ...)`` using conventional method names.
    """
    patterns: list[EventPattern] = []
    resolver = ConstantResolver(content, "go")

    # Channel send: ch <- value
    for match in GO_CHANNEL_SEND_PATTERN.finditer(content):
        channel_name = match.group(1)
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name=channel_name,
            pattern_type="publish",
            line=line,
            file_path=str(file_path),
            language="go",
            framework="channel",
            event_type=KIND_VARIABLE,
            event_identifier=channel_name,
        ))

    # Channel receive: val := <-ch or case val := <-ch
    for match in GO_CHANNEL_RECEIVE_PATTERN.finditer(content):
        channel_name = match.group(2)
        if match.group(1) is None:
            line_start = content.rfind("\n", 0, match.start()) + 1
            if GO_ARROW_OPERAND_PATTERN.search(content, line_start, match.start()):
                continue
        if channel_name == "chan":  # the type ``<-chan T``
            continue
        line = content[: match.start()].count("\n") + 1
        patterns.append(EventPattern(
            event_name=channel_name,
            pattern_type="subscribe",
            line=line,
            file_path=str(file_path),
            language="go",
            framework="channel",
            event_type=KIND_VARIABLE,
            event_identifier=channel_name,
            receive_form=UNRESOLVED,
        ))

    # Event bus publish: bus.Publish("event", ...) etc.
    for match in GO_EVENT_BUS_PUBLISH_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 2, 3, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_named_event(
            arg, "publish", line, file_path, "go", "event_bus",
        ))

    # Event bus subscribe: bus.Subscribe("event", ...) etc.
    for match in GO_EVENT_BUS_SUBSCRIBE_PATTERN.finditer(content):
        arg = name_arg_from_match(match, 2, 3, resolver)
        line = content[: match.start()].count("\n") + 1
        patterns.append(_received(_named_event(
            arg, "subscribe", line, file_path, "go", "event_bus",
        ), handler_argument(content, match.start(), line, "go", 1)))

    return patterns


def _scan_file(
    file_path: Path, content: str, detected_frameworks: set[str] | None = None
) -> list[EventPattern]:
    """Scan a file for event patterns."""
    language = _detect_language(file_path)
    if language == "python":
        return _scan_python_events(file_path, content, detected_frameworks)
    elif language == "javascript":
        return _scan_javascript_events(file_path, content)
    elif language == "java":
        return _scan_java_events(file_path, content)
    elif language == "go":
        return _scan_go_events(file_path, content)
    return []  # pragma: no cover


def _create_event_symbol(pattern: EventPattern, root: Path) -> Symbol:
    """Create a symbol for an event publisher or subscriber.

    event_publisher / event_subscriber are framework-role values: the symbol
    has canonical kind="function" and carries the role in
    meta["framework_role"] (ADR-0027, audit-findings 0013). The kind-slot of
    the id format `<lang>:<path>:<span>:<name>:<kind>` is the node's own kind
    ("function"), not the role (ADR-0036 Ruling 2). The role is in the NAME,
    ``event_publisher:<event>``, and so in the name slot (Ruling 1): a bare
    event there gave a one-line function the analyzer declared under the
    event's name the stand-in's id. Cross-run identity lives in ``stable_id``
    (``make_protocol_stable_id``), hashed from the pattern, not the name.
    """
    try:
        rel_path = Path(pattern.file_path).relative_to(root)
    except ValueError:  # pragma: no cover
        rel_path = Path(pattern.file_path)

    framework_role = (
        "event_publisher" if pattern.pattern_type == "publish" else "event_subscriber"
    )
    # The name carries the role, ``event_publisher:<event>``, and the id's
    # name slot is that name sanitized (ADR-0036 Ruling 1). With the bare
    # event in the slot, a one-line function the analyzer declared under the
    # event's name on that line (``function save() { bus.emit('save') }``)
    # had the same id, and a line that both emits and listens to one event
    # minted one id for two nodes (WI-supar). The event itself stays in
    # ``meta["event_name"]`` / ``meta["event_identifier"]``; the stable id is
    # hashed from the pattern, not the name, so it does not move.
    name = f"{framework_role}:{pattern.event_name}"
    # A registering call is spanned to the line its handler stands on, a
    # decorator to the ``def`` it marks.
    end_line = pattern.line if pattern.end_line is None else pattern.end_line

    return Symbol(
        # ADR-0036 Ruling 2: kind slot == Symbol.kind ("function"); the role
        # lives on meta["framework_role"] (stamped below), not the id-slot.
        # Through the factory: an event name is a free string literal and
        # often holds a ':' ("user:created", fabric.js's "mouse:up"), which
        # the factory folds to '.' in the name slot so the id parses back into
        # its five slots (ADR-0036 Ruling 1). Symbol.name keeps the literal.
        id=make_symbol_id(
            pattern.language, str(rel_path), pattern.line, end_line,
            name, "function",
        ),
        name=name,
        kind="function",
        path=pattern.file_path,
        span=Span(
            start_line=pattern.line,
            start_col=0,
            end_line=end_line,
            end_col=pattern.handler.column if pattern.handler else 0,
        ),
        # ADR-0031 Class B: synthetic stand-in for an event-sourcing
        # publisher / subscriber discovered in pattern.file_path.
        language=None,
        discovery_language=pattern.language,
        protocol_origin="event_sourcing",
        # The factory hashes (framework, pattern_type, event_name) into
        # ``hgstableid<N>:<16hex>`` so two events named ``dispatch`` from
        # different frameworks remain distinct (INV-hunup). An unresolved
        # identifier is not an event name, so its stable_id carries a
        # marker segment and cannot collide with one (WI-misod).
        stable_id=make_protocol_stable_id(
            "event_sourcing",
            pattern.framework,
            pattern.pattern_type,
            *(
                (pattern.event_name,)
                if pattern.known_name is not None
                else (KIND_UNRESOLVED, pattern.event_name)
            ),
        ),
        meta={
            # None when the identifier written at the site could not be
            # resolved (see ``event_identifier``; WI-misod).
            "event_name": pattern.known_name,
            "event_identifier": pattern.event_identifier,
            "framework": pattern.framework,
            "pattern_type": pattern.pattern_type,
            "event_type": pattern.event_type,
            "framework_role": framework_role,
            **({"receive_form": pattern.receive_form} if pattern.receive_form else {}),
            **({"handler_argument": pattern.handler.written} if pattern.handler else {}),
        },
    )


def _with_framework_evidence(
    patterns: list[EventPattern], root: Path,
    symbols: list[Symbol], edges: list[Edge],
) -> list[EventPattern]:
    """``patterns`` without the sites that name a framework their file does
    not import (the module docstring)."""
    if not any(p.framework in FRAMEWORK_EVIDENCE for p in patterns):
        return patterns
    evidence = ImportEvidence(symbols, edges)
    modules: dict[str, frozenset[str]] = {}
    for framework, pattern_file in FRAMEWORK_EVIDENCE.items():
        pattern_def = load_framework_patterns(pattern_file)
        modules[framework] = (
            _evidence_modules(pattern_def) if pattern_def is not None
            else frozenset()  # pragma: no cover - both files ship
        )
    kept: list[EventPattern] = []
    for p in patterns:
        if p.framework not in FRAMEWORK_EVIDENCE:
            kept.append(p)
            continue
        # The scan's paths are under ``root``; the analysis' are relative.
        rel = Path(p.file_path).relative_to(root).as_posix()
        if evidence.holds(
            rel, p.language, modules[p.framework],
            (p.event_identifier or p.event_name,),
        ):
            kept.append(p)
    return kept


def link_events(
    root: Path, detected_frameworks: set[str] | None = None,
    analysis_symbols: list[Symbol] | None = None,
    analysis_edges: list[Edge] | None = None,
) -> EventSourcingLinkResult:
    """Link event publishers to subscribers.

    Args:
        root: Repository root path.
        detected_frameworks: frameworks detected for this repo. Threaded to the
            Python scan so the framework-blind Django-signal patterns only fire
            when Django is present (WI-pitit). ``None`` = permissive (no info).
        analysis_symbols, analysis_edges: the analysis so far, whose import
            graph decides whether a site that names a framework keeps it
            (the module docstring). ``None`` (unit callers of the raw
            patterns) asks nothing.

    Returns:
        EventSourcingLinkResult with edges linking publishers to subscribers.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    all_patterns: list[EventPattern] = []
    files_scanned = 0

    # Collect all event patterns
    for file_path in _find_source_files(root):
        try:
            content = read_masked_source(file_path, encoding="utf-8", errors="ignore")
            files_scanned += 1
            patterns = _scan_file(file_path, content, detected_frameworks)
            all_patterns.extend(patterns)
        except (OSError, IOError):  # pragma: no cover
            pass

    if analysis_symbols is not None:
        all_patterns = _with_framework_evidence(
            all_patterns, root, analysis_symbols, analysis_edges or [],
        )

    publishers = [p for p in all_patterns if p.pattern_type == "publish"]
    subscribers = [p for p in all_patterns if p.pattern_type == "subscribe"]

    # Create symbols for all patterns
    symbols: list[Symbol] = []
    edges: list[Edge] = []
    symbol_of: dict[int, Symbol] = {}

    for pattern in all_patterns:
        symbol = _create_event_symbol(pattern, root)
        symbol.origin = [PASS_ID]
        symbol.origin_run_id = run.execution_id
        symbols.append(symbol)
        symbol_of[id(pattern)] = symbol

    # Create edges from publishers to matching subscribers. The shared
    # ``pair_by_name`` joins on the case-folded event VALUE when both are
    # known and on the IDENTIFIER only when one side's value is unknown
    # (unresolved, or a Django signal / Go channel) -- never an identifier's
    # text against an event string (WI-misod).
    for publisher, sub_pattern, join in pair_by_name(
        publishers,
        subscribers,
        lambda p: p.arg,
        lambda p: p.arg,
        casefold=True,
    ):
        pub_symbol = symbol_of[id(publisher)]
        sub_symbol = symbol_of[id(sub_pattern)]

        # Lower confidence for an identifier join (the value is not verified)
        base_confidence = 0.85 if join.on_value else 0.65

        # Pass linker-specific meta via Edge.create's meta= kwarg so
        # Edge.create merges it with the dataflow fields — assigning
        # to edge.meta after construction would wipe the dataflow
        # meta fields set by the kwargs above (INV-forim).
        #
        # The join is a naming-pattern match: canonical
        # evidence_type="naming_convention", with the detection pattern
        # named in meta["detection_pattern"]="event_name" (ADR-0028,
        # audit-findings 0014).
        edge = Edge.create(
            src=pub_symbol.id,
            dst=sub_symbol.id,
            edge_type="event_publishes",
            line=publisher.line,
            confidence=base_confidence,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="naming_convention",
            access_mode="write",
            channel=join.channel,
            meta={
                "event_name": join.channel,
                "event_identifier": join.identifier,
                "publisher_framework": publisher.framework,
                "subscriber_framework": sub_pattern.framework,
                "publisher_event_type": publisher.event_type,
                "subscriber_event_type": sub_pattern.event_type,
                "detection_pattern": "event_name",
            },
            # derived-from consumed-none: both ends are minted from a file scan and joined
            #   on the event name
            derived_from=[],
        )
        edges.append(edge)

    # The silence claim is what the scan found, never what was emitted. A
    # scan that read no file leaves the orchestrator's no_candidate_files
    # (WI-lisan).
    if files_scanned:
        run.silence_reason = silence_reason_for_candidates(all_patterns)
    run.duration_ms = int((time.time() - start_time) * 1000)
    run.files_analyzed = files_scanned

    return EventSourcingLinkResult(edges=edges, symbols=symbols, run=run)


# =============================================================================
# Linker Registry Integration
# =============================================================================


@register_linker(
    "event-sourcing-linker",
    priority=55,  # Run after core linkers, with other event patterns
    description="Event sourcing linking (EventEmitter, Django signals, Spring events, Guava EventBus, Go channels)",
    # CNF: empty -- see the module docstring (WI-zujan).
    depends_on=[],
    activation=always_on_unreviewed(),
)
def event_sourcing_linker(ctx: LinkerContext) -> LinkerResult:
    """Event sourcing linker for registry-based dispatch.

    This wraps link_events() to use the LinkerContext/LinkerResult interface.
    """
    result = link_events(
        ctx.repo_root, detected_frameworks=ctx.detected_frameworks,
        analysis_symbols=ctx.symbols, analysis_edges=ctx.edges,
    )
    return LinkerResult(
        symbols=result.symbols,
        edges=result.edges,
        run=result.run,
    )
