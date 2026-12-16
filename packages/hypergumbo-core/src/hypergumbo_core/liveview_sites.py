# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where Phoenix Channel and LiveView events are sent and received, by side.

A Phoenix event crosses the wire between the browser and the server, so
every site is one of four kinds:

==============  ==============================  =================================
side, role      Channels                        LiveView
==============  ==============================  =================================
server, send    ``broadcast``, ``push``         ``push_event`` (also piped)
server, receive ``handle_in``                   ``handle_event`` (``def`` and
                                                ``defp``, which ``attach_hook``
                                                callbacks use)
client, send    JS ``channel.push("e")``        ``phx-click="e"`` and the other
                                                event bindings, ``JS.push("e")``,
                                                JS ``pushEvent`` / ``pushEventTo``
client, receive JS ``channel.on("e")``          JS ``handleEvent("e")``,
                                                ``addEventListener("phx:e")``
==============  ==============================  =================================

An event only travels from one side to the other: a server ``push_event``
reaches a browser ``handleEvent``, never a server ``handle_event``, and a
``broadcast`` reaches the subscribed sockets' clients, never a channel's
``handle_in``. :func:`crosses_the_wire` is that rule, and the Phoenix IPC
linker joins only pairs it accepts. Before this module the linker read
Elixir alone and joined any send to any receive of the same name, which
minted ``push_event("refresh")`` → ``handle_event("refresh")`` edges that no
message ever travels.

Why a module of its own, and why regular expressions: the same sites feed
two consumers, the linker (event-name edges) and ``ui_map`` (the map the
DevTools extension reads), and both need the browser half, which lives in
templates (``.heex``, ``.eex``, ``.leex`` and ``~H`` sigils inside ``.ex``)
and in JS hooks. No tree-sitter grammar covers HEEx attributes inside an
Elixir sigil, and the constructs are short, literal and line-local, so a
line-oriented scan finds them with the line number each consumer needs. An
event name that is computed (``pushEvent(this.el.dataset.drop)``) is not a
literal and is not reported here; ``ui_map`` resolves the ``data-*`` case
from the template that names the hook.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

#: Sides of the wire.
SERVER = "server"
CLIENT = "client"

#: Protocol families. A LiveView event never reaches a Channels receiver.
CHANNEL = "channel"
LIVEVIEW = "liveview"

#: Languages whose files hold Elixir code (and so ``~H`` templates).
ELIXIR_LANGUAGES = frozenset({"elixir"})
#: Template languages: attribute bindings and ``JS.push`` only.
TEMPLATE_LANGUAGES = frozenset({"heex", "eex", "leex"})
#: Browser code: hooks and channel clients.
SCRIPT_LANGUAGES = frozenset({"javascript", "typescript"})
#: Every language :func:`detect_sites` reads.
SCANNED_LANGUAGES = ELIXIR_LANGUAGES | TEMPLATE_LANGUAGES | SCRIPT_LANGUAGES

#: File globs for the languages above.
SCANNED_GLOBS = [
    "*.ex", "*.exs", "*.heex", "*.eex", "*.leex",
    "*.js", "*.mjs", "*.jsx", "*.ts", "*.tsx",
]

#: LiveView bindings whose value names a server event (``phx-hook``,
#: ``phx-target``, ``phx-debounce`` and the rest name other things).
EVENT_BINDINGS = frozenset({
    "click", "click-away", "capture-click", "submit", "change",
    "blur", "focus", "window-blur", "window-focus",
    "keydown", "keyup", "window-keydown", "window-keyup",
    "viewport-top", "viewport-bottom", "auto-recover", "trigger-action",
})
# ``phx-trigger-action`` takes a boolean, not an event name; it is listed so
# the attribute regex below never mistakes it for an unknown binding, and
# :func:`_binding_event` drops its value.
_NON_EVENT_VALUED = frozenset({"trigger-action"})

#: LiveView's own events: sent by its client, answered by LiveView itself.
BUILTIN_EVENTS = frozenset({"lv:clear-flash"})


@dataclass(frozen=True)
class Site:
    """One place an event is sent or received."""

    role: str  # "send" | "receive"
    side: str  # SERVER | CLIENT
    protocol: str  # CHANNEL | LIVEVIEW
    event: str
    line: int
    pattern_type: str
    topic: str = ""


def crosses_the_wire(sender: Site, receiver: Site) -> bool:
    """Whether a message from ``sender`` can arrive at ``receiver``.

    Same event name, same protocol family, opposite sides, and a send
    paired with a receive.
    """
    return (
        sender.role == "send"
        and receiver.role == "receive"
        and sender.event == receiver.event
        and sender.protocol == receiver.protocol
        and sender.side != receiver.side
    )


# --- Elixir, server side ----------------------------------------------------

# Endpoint.broadcast!("topic", "event", payload)
_ENDPOINT_BROADCAST = re.compile(r"\.broadcast(?:_from)?!?\s*\(\s*\"([^\"]+)\"\s*,\s*\"([^\"]+)\"")
# broadcast!(socket, "event", payload); not preceded by a dot (that form is
# the endpoint one above).
_SOCKET_BROADCAST = re.compile(r"(?<![.\w])broadcast(?:_from)?!?\s*\(\s*[\w.@]+\s*,\s*\"([^\"]+)\"")
# push(socket, "event", payload); never ``JS.push`` or ``channel.push``.
_PUSH = re.compile(r"(?<![.\w])push\s*\(\s*[\w.@]+\s*,\s*\"([^\"]+)\"")
# socket |> push("event", payload)
_PIPED_PUSH = re.compile(r"\|>\s*push\s*\(\s*\"([^\"]+)\"")
# push_event(socket, "event", payload), optionally module-qualified
_PUSH_EVENT = re.compile(r"\bpush_event\s*\(\s*[\w.@]+\s*,\s*\"([^\"]+)\"")
# socket |> push_event("event", payload)
_PIPED_PUSH_EVENT = re.compile(r"\|>\s*(?:[\w.]+\.)?push_event\s*\(\s*\"([^\"]+)\"")
_HANDLE_IN = re.compile(r"\bdefp?\s+handle_in\s*\(\s*\"([^\"]+)\"")
_HANDLE_EVENT = re.compile(r"\bdefp?\s+handle_event\s*\(\s*\"([^\"]+)\"")

# --- Templates and JS commands, client side ----------------------------------

_BINDING = re.compile(r"\bphx-([a-z][a-z-]*)\s*=\s*\"([^\"]*)\"")
# JS.push("event", ...) in a template expression or a helper that builds one.
_JS_COMMAND_PUSH = re.compile(r"\bJS\.push\s*\(\s*\"([^\"]+)\"")
# `|> JS.push("event")` written as a bare ``push`` after ``alias ...JS``
# is the same call; it shows as ``|> JS.push`` in practice and is matched above.

# --- Browser JS ----------------------------------------------------------------

_Q = r"[\"'`]"
_NAME = r"([^\"'`$]+)"
_JS_PUSH_EVENT = re.compile(r"\.pushEvent\s*\(\s*" + _Q + _NAME + _Q)
_JS_PUSH_EVENT_TO = re.compile(r"\.pushEventTo\s*\(\s*[^,()]+,\s*" + _Q + _NAME + _Q)
_JS_HANDLE_EVENT = re.compile(r"\.handleEvent\s*\(\s*" + _Q + _NAME + _Q)
_JS_PHX_LISTENER = re.compile(r"addEventListener\s*\(\s*" + _Q + r"phx:" + _NAME + _Q)
_JS_CHANNEL_PUSH = re.compile(r"\b\w*[Cc]hannel\w*\s*\.\s*push\s*\(\s*" + _Q + _NAME + _Q)
_JS_CHANNEL_ON = re.compile(r"\b\w*[Cc]hannel\w*\s*\.\s*on\s*\(\s*" + _Q + _NAME + _Q)

# Channel control messages the JS client sends or receives itself.
_CHANNEL_CONTROL = frozenset({
    "phx_join", "phx_leave", "phx_reply", "phx_error", "phx_close", "heartbeat",
})


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _binding_event(binding: str, value: str) -> str | None:
    """The event a ``phx-<binding>="value"`` attribute sends, if any."""
    if binding not in EVENT_BINDINGS or binding in _NON_EVENT_VALUED:
        return None
    if not value or value.startswith("[["):
        # Empty, or a rendered JS command list (production markup), which
        # never occurs in source.
        return None
    return value


def _template_sites(text: str) -> list[Site]:
    sites: list[Site] = []
    for m in _BINDING.finditer(text):
        event = _binding_event(m.group(1), m.group(2))
        if event is not None:
            sites.append(Site("send", CLIENT, LIVEVIEW, event,
                              _line_of(text, m.start()), "binding"))
    for m in _JS_COMMAND_PUSH.finditer(text):
        sites.append(Site("send", CLIENT, LIVEVIEW, m.group(1),
                          _line_of(text, m.start()), "js_command_push"))
    return sites


def _elixir_sites(text: str) -> list[Site]:
    sites: list[Site] = []
    for m in _ENDPOINT_BROADCAST.finditer(text):
        sites.append(Site("send", SERVER, CHANNEL, m.group(2),
                          _line_of(text, m.start()), "broadcast", m.group(1)))
    for m in _SOCKET_BROADCAST.finditer(text):
        sites.append(Site("send", SERVER, CHANNEL, m.group(1),
                          _line_of(text, m.start()), "broadcast"))
    for rx in (_PUSH, _PIPED_PUSH):
        for m in rx.finditer(text):
            sites.append(Site("send", SERVER, CHANNEL, m.group(1),
                              _line_of(text, m.start()), "push"))
    for rx in (_PUSH_EVENT, _PIPED_PUSH_EVENT):
        for m in rx.finditer(text):
            sites.append(Site("send", SERVER, LIVEVIEW, m.group(1),
                              _line_of(text, m.start()), "push_event"))
    for m in _HANDLE_IN.finditer(text):
        sites.append(Site("receive", SERVER, CHANNEL, m.group(1),
                          _line_of(text, m.start()), "handle_in"))
    for m in _HANDLE_EVENT.finditer(text):
        sites.append(Site("receive", SERVER, LIVEVIEW, m.group(1),
                          _line_of(text, m.start()), "handle_event"))
    # ~H sigils and the JS command helpers that build bindings.
    sites.extend(_template_sites(text))
    return sites


def _script_sites(text: str) -> list[Site]:
    sites: list[Site] = []
    table = (
        (_JS_PUSH_EVENT, "send", LIVEVIEW, "js_push_event"),
        (_JS_PUSH_EVENT_TO, "send", LIVEVIEW, "js_push_event"),
        (_JS_HANDLE_EVENT, "receive", LIVEVIEW, "js_handle_event"),
        (_JS_PHX_LISTENER, "receive", LIVEVIEW, "js_window_listener"),
        (_JS_CHANNEL_PUSH, "send", CHANNEL, "js_channel_push"),
        (_JS_CHANNEL_ON, "receive", CHANNEL, "js_channel_on"),
    )
    for rx, role, protocol, pattern_type in table:
        for m in rx.finditer(text):
            event = m.group(1)
            if protocol == CHANNEL and event in _CHANNEL_CONTROL:
                continue
            sites.append(Site(role, CLIENT, protocol, event,
                              _line_of(text, m.start()), pattern_type))
    return sites


def detect_sites(source: bytes | str, language: str) -> list[Site]:
    """Every send and receive site in one file of ``language``.

    Languages outside :data:`SCANNED_LANGUAGES` give no sites.
    """
    text = source.decode("utf-8", errors="replace") if isinstance(source, bytes) else source
    if language in ELIXIR_LANGUAGES:
        sites = _elixir_sites(text)
    elif language in TEMPLATE_LANGUAGES:
        sites = _template_sites(text)
    elif language in SCRIPT_LANGUAGES:
        sites = _script_sites(text)
    else:
        return []
    sites.sort(key=lambda s: (s.line, s.role, s.event, s.pattern_type))
    return sites
