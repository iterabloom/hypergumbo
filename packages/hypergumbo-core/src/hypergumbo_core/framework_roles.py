# SPDX-License-Identifier: AGPL-3.0-or-later
"""The framework roles linkers write, and which of them stand for a call site.

A linker that joins two places by a name (a queue topic, an IPC channel, an
event) mints a node for each place and writes what the place is in
``Symbol.meta["framework_role"]`` (not in ``Symbol.kind``; ADR-0027). Most of
those nodes are CALL-SITE STAND-INS: a send, a publish, a client call, a
handler registration, minted at one line inside a function, whose linker links
only stand-in to stand-in. Two consumers ask about them:

* the enclosure pass (``linkers.registry._connect_synthetic_to_enclosing``)
  joins each to real code, so a slice crosses it. Control runs from the
  function to a send, and from a receive to the function that serves it, so
  the roles are declared as :data:`SEND_FRAMEWORK_ROLES` or
  :data:`RECEIVE_FRAMEWORK_ROLES`;
* the views that name a repository's important functions
  (``selection.filters.is_key_symbol``, the connectivity entries of
  ``entrypoints``) leave them out, because a stand-in declares nothing.

With :data:`NOT_ENCLOSED_FRAMEWORK_ROLES` the two sets are a PARTITION of every
role the linkers write. ``test_synthetic_role_partition`` reads the linker
sources to keep it so: a role spelled differently by its producer would
silently lose its edge. (WI-pokuz)

A receive node also states HOW a message reaches its function, in
``meta["receive_form"]``: :data:`PULL`, :data:`DECLARED` or
:data:`REGISTERED`. ``linkers._registration_sites`` says what each means for
the edge.

This module imports nothing of the package at run time: the selection filters
and the linker registry both read it, and each is imported by the other's
dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ir import Symbol

#: The values of ``meta["receive_form"]``.
PULL = "pull"
DECLARED = "declared"
REGISTERED = "registered"

#: What the analyzers call the edge to a function passed as an argument:
#: JS/TS and Elixir, Python, Go, and Java's ``this::handle``.
HANDED_OVER_EVIDENCE = frozenset({
    "callback_argument_reference", "function_reference",
    "function_reference_arg", "method_reference",
})

#: Roles of a call the enclosing function makes: function -> site.
SEND_FRAMEWORK_ROLES = frozenset({
    # A decrypt call takes its key or ciphertext and returns to its caller. No
    # message starts the function, and crypto_flow joins every consumer to
    # every producer of the API.
    "crypto_consumer",
    "crypto_producer",
    "event_publisher",
    "graphql_client",
    "grpc_client",
    "grpc_stub",
    "http_client",
    "ipc_bridge_caller",
    "ipc_caller",
    "ipc_publisher",
    "ipc_send",
    "message_sender",
    "mq_publisher",
})


@dataclass(frozen=True)
class ReceiveRole:
    """How the enclosure pass reads one receive role.

    Attributes:
        channel_kind: ``meta.channel_kind`` of the dispatch edge; empty when
            several linkers write the role for different channels.
        concept: the concept the framework files stamp on the role's
            handlers; empty when none does.
        evidence: the reference edges a handler is read from.
    """

    channel_kind: str = ""
    concept: str = ""
    evidence: frozenset[str] = HANDED_OVER_EVIDENCE


#: The two roles whose handlers a framework file tags are read from JS/TS calls
#: alone; a python routing table (``WebSocketRoute("/ws", h)``) is not read.
_JS_CALLBACK = frozenset({"callback_argument_reference"})

#: Roles of a place a message arrives: site -> the function that serves it.
#: Each such node states how in ``meta["receive_form"]``.
RECEIVE_FRAMEWORK_ROLES: dict[str, ReceiveRole] = {
    "event_subscriber": ReceiveRole(),
    "ipc_receive": ReceiveRole("ipc", "ipc_handler", _JS_CALLBACK),
    "message_handler": ReceiveRole("message_bus"),
    "mq_subscriber": ReceiveRole("queue"),
    "websocket_endpoint": ReceiveRole("websocket", "websocket_handler", _JS_CALLBACK),
}

#: Every role of a call-site stand-in.
SYNTHETIC_FRAMEWORK_ROLES = SEND_FRAMEWORK_ROLES | RECEIVE_FRAMEWORK_ROLES.keys()

#: The roles a linker writes that the enclosure pass leaves alone, and why.
NOT_ENCLOSED_FRAMEWORK_ROLES: dict[str, str] = {
    "dispatcher": (
        "an @hg:dispatches annotation marker; whether it belongs to the "
        "function below it or the one around it is not reviewed"
    ),
    "graphql_resolver": "a resolver DECLARATION, not a call inside one",
    "grpc_server": (
        "minted kind=class; the predicate admits call-site kinds only, and "
        "whether a server construction should attach is not reviewed"
    ),
    "grpc_service": "the .proto service declaration (kind=interface)",
    "grpc_servicer": "a server-side implementation class (kind=class)",
    "objc_bridge": "an @objc / NSObject-subclass DECLARATION marker",
    "openapi_operation": "an operation in a spec file; no function encloses it",
    "selector_ref": "minted kind=reference, a name, not a call site",
}


def is_call_site_stand_in(sym: "Symbol") -> bool:
    """True if *sym* is a linker-synthesized framework-role node.

    Producers emit ``Symbol.kind="function"|"method"`` with the role
    qualifier on ``Symbol.meta["framework_role"]`` (ADR-0027 §6); role
    names are not ``Symbol.kind`` values, so the kind alone never
    identifies a role. A ``kind="call_site"`` node also qualifies.
    """
    # A ``call_site`` node is a stand-in by construction -- the http,
    # database, subprocess and solidity-ABI linkers fold their call sites to
    # it (``call_kind`` says which) -- so it qualifies whatever its meta says;
    # testing function/method alone would miss it. (WI-pokuz)
    if sym.kind == "call_site":
        return True
    if sym.kind in {"function", "method"}:
        meta = getattr(sym, "meta", None) or {}
        return meta.get("framework_role") in SYNTHETIC_FRAMEWORK_ROLES
    return False
