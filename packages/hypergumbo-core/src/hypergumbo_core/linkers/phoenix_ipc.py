# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: Phoenix Channels IPC for detecting Elixir IPC patterns.

This linker detects Phoenix Channel patterns in Elixir code and creates
``event_publishes`` edges (tagged ``meta.channel_kind="ipc"``) for
cross-process communication. Only publish-direction edges are emitted: the
sender → receiver ``event_publishes`` edge captures the relationship, so no
converse receive edge is minted (audit-findings 0001, 0002).

Detected Patterns
-----------------
Phoenix Channels:
- broadcast!(socket, "event", payload) — send site
- broadcast(socket, "event", payload) — send site
- Endpoint.broadcast!("topic", "event", payload) — send site
- push(socket, "event", payload) — send site
- handle_in("event", payload, socket) — receive site

Phoenix LiveView:
- handle_event("event", params, socket) — receive site
- push_event(socket, "event", payload) — send site

How It Works
------------
1. Find all non-test Elixir files (*.ex, *.exs) in the repository
2. Scan each file for Phoenix patterns using regex
3. Extract event names from send/receive patterns
4. Mint a synthetic symbol for each send site, and for each receive site
   whose event is sent somewhere, then emit ``event_publishes``
   (channel_kind=ipc) from each sender to every receiver of the same event.
   A symbol is an ADR-0031 Class B stand-in whose ``discovery_language``,
   and id language slot (ADR-0034), is ``elixir``

Why This Design
---------------
- Regex-based detection is fast and doesn't require tree-sitter
- Event-based matching enables cross-file IPC graph construction
- Separate linker keeps language analyzers focused on their language
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from ..analyze.base import make_symbol_id
from ..discovery import find_non_test_files
from ..framework_roles import DECLARED
from ..ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from ..pass_silence import silence_reason_for_candidates
from ..taxonomy import get_language
from ._text_filters import read_source_bytes
from .ipc import IPC_FRAMEWORK_ROLES
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

PASS_ID = make_pass_id("phoenix-ipc-linker")


@dataclass
class PhoenixPattern:
    """Represents a detected Phoenix Channel pattern."""

    type: str  # 'send' or 'receive'
    event: str  # Event name
    topic: str  # Channel topic (may be empty for socket-based broadcast)
    line: int  # Line number in source
    file_path: str  # Source file path
    pattern_type: str  # 'broadcast', 'push', 'handle_in', 'handle_event', 'push_event'


@dataclass
class PhoenixLinkResult:
    """Result of Phoenix IPC linking."""

    edges: list[Edge] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    run: AnalysisRun | None = None


# Regex patterns for Phoenix Channel detection
# broadcast!/broadcast with explicit topic: Endpoint.broadcast!("topic", "event", payload)
ENDPOINT_BROADCAST_PATTERN = re.compile(
    r"\.broadcast!?\s*\(\s*\"([^\"]+)\"\s*,\s*\"([^\"]+)\"",
    re.MULTILINE,
)

# broadcast!/broadcast with socket: broadcast!(socket, "event", payload)
SOCKET_BROADCAST_PATTERN = re.compile(
    r"broadcast!?\s*\(\s*\w+\s*,\s*\"([^\"]+)\"",
    re.MULTILINE,
)

# push(socket, "event", payload)
PUSH_PATTERN = re.compile(
    r"\bpush\s*\(\s*\w+\s*,\s*\"([^\"]+)\"",
    re.MULTILINE,
)

# push_event(socket, "event", payload) - LiveView
PUSH_EVENT_PATTERN = re.compile(
    r"\bpush_event\s*\(\s*\w+\s*,\s*\"([^\"]+)\"",
    re.MULTILINE,
)

# handle_in("event", payload, socket) - Channel handler
HANDLE_IN_PATTERN = re.compile(
    r"\bdef\s+handle_in\s*\(\s*\"([^\"]+)\"",
    re.MULTILINE,
)

# handle_event("event", params, socket) - LiveView handler
HANDLE_EVENT_PATTERN = re.compile(
    r"\bdef\s+handle_event\s*\(\s*\"([^\"]+)\"",
    re.MULTILINE,
)


def detect_phoenix_patterns(source: bytes, language: str) -> list[dict]:
    """Detect Phoenix Channel patterns in source code.

    Args:
        source: Source code bytes
        language: Programming language ('elixir')

    Returns:
        List of detected patterns with type, event, topic, and line info.
    """
    # Only process Elixir
    if language != "elixir":
        return []

    patterns: list[dict] = []
    text = source.decode("utf-8", errors="replace")

    # Detect Endpoint.broadcast!("topic", "event", ...)
    for match in ENDPOINT_BROADCAST_PATTERN.finditer(text):
        topic = match.group(1)
        event = match.group(2)
        line = text[:match.start()].count("\n") + 1
        patterns.append({
            "type": "send",
            "event": event,
            "topic": topic,
            "line": line,
            "pattern_type": "broadcast",
        })

    # Detect broadcast!(socket, "event", ...)
    # We need to avoid double-matching endpoint broadcasts
    for match in SOCKET_BROADCAST_PATTERN.finditer(text):
        # Check if this is part of an endpoint broadcast (preceded by a dot)
        start = match.start()
        if start > 0 and text[start - 1] == ".":
            continue  # Skip, this is Endpoint.broadcast!, not socket broadcast

        event = match.group(1)
        line = text[:match.start()].count("\n") + 1
        patterns.append({
            "type": "send",
            "event": event,
            "topic": "",  # Topic comes from socket, unknown statically
            "line": line,
            "pattern_type": "broadcast",
        })

    # Detect push(socket, "event", ...)
    for match in PUSH_PATTERN.finditer(text):
        event = match.group(1)
        line = text[:match.start()].count("\n") + 1
        patterns.append({
            "type": "send",
            "event": event,
            "topic": "",
            "line": line,
            "pattern_type": "push",
        })

    # Detect push_event(socket, "event", ...) - LiveView
    for match in PUSH_EVENT_PATTERN.finditer(text):
        event = match.group(1)
        line = text[:match.start()].count("\n") + 1
        patterns.append({
            "type": "send",
            "event": event,
            "topic": "",
            "line": line,
            "pattern_type": "push_event",
        })

    # Detect handle_in("event", ...)
    for match in HANDLE_IN_PATTERN.finditer(text):
        event = match.group(1)
        line = text[:match.start()].count("\n") + 1
        patterns.append({
            "type": "receive",
            "event": event,
            "topic": "",
            "line": line,
            "pattern_type": "handle_in",
        })

    # Detect handle_event("event", ...) - LiveView
    for match in HANDLE_EVENT_PATTERN.finditer(text):
        event = match.group(1)
        line = text[:match.start()].count("\n") + 1
        patterns.append({
            "type": "receive",
            "event": event,
            "topic": "",
            "line": line,
            "pattern_type": "handle_event",
        })

    return patterns


def _find_elixir_files(repo_root: Path) -> Iterator[Path]:
    """Find all Elixir files in the repository."""
    yield from find_non_test_files(repo_root, ["*.ex", "*.exs"])


def _host_language(pattern: PhoenixPattern) -> str:
    """The language of the file a site was found in: its stand-in's
    ``discovery_language`` and id language slot (ADR-0031, ADR-0034).

    The taxonomy's, not the tree-sitter grammar table's: that table has no
    ``.ex`` entry, so reading it would give every stand-in
    ``discovery_language=None`` (the cross_field Class B canary) and an id
    slot reading ``phoenix``. The files are the ``*.ex`` / ``*.exs``
    :func:`_find_elixir_files` finds, all ``elixir``.
    """
    language = get_language(Path(pattern.file_path))
    assert language is not None  # *.ex / *.exs only
    return language


def link_phoenix_ipc(repo_root: Path) -> PhoenixLinkResult:
    """Link Phoenix Channel patterns across files in a repository.

    Scans Elixir files for Phoenix Channel patterns and creates
    ``event_publishes`` edges for matching events.

    Args:
        repo_root: Root directory of the repository

    Returns:
        PhoenixLinkResult with edges and run metadata.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    all_patterns: list[PhoenixPattern] = []
    files_analyzed = 0
    files_skipped = 0

    # Scan all Elixir files for Phoenix patterns
    for file_path in _find_elixir_files(repo_root):
        try:
            source = read_source_bytes(file_path)
            patterns = detect_phoenix_patterns(source, "elixir")

            for p in patterns:
                all_patterns.append(PhoenixPattern(
                    type=p["type"],
                    event=p["event"],
                    topic=p.get("topic", ""),
                    line=p["line"],
                    file_path=str(file_path),
                    pattern_type=p["pattern_type"],
                ))

            files_analyzed += 1
        except (OSError, IOError) as e:
            files_skipped += 1
            run.record_failed_file(
                str(file_path.relative_to(repo_root)),
                f"{type(e).__name__}: {e}",
            )

    # Group patterns by event
    send_by_event: dict[str, list[PhoenixPattern]] = {}
    receive_by_event: dict[str, list[PhoenixPattern]] = {}

    # NB: distinct loop variable from the ``for p in patterns`` (dict) loop
    # above — reusing ``p`` makes mypy narrow this PhoenixPattern iteration to
    # the earlier ``dict`` type (spurious attr-defined on .type/.event).
    for pat in all_patterns:
        if pat.type == "send":
            if pat.event not in send_by_event:
                send_by_event[pat.event] = []
            send_by_event[pat.event].append(pat)
        else:
            if pat.event not in receive_by_event:
                receive_by_event[pat.event] = []
            receive_by_event[pat.event].append(pat)

    # Create symbols and edges for matching events
    edges: list[Edge] = []
    symbols: list[Symbol] = []
    created_symbol_ids: set[str] = set()

    def _make_symbol_id(pattern: PhoenixPattern, event: str) -> NodeId:
        # ADR-0036 Ruling 2: the kind slot is the Symbol's kind. Ending the
        # id in the EVENT (``...:send:<event>``) would put an event name in
        # the kind slot, and an event with a colon (``user:joined``) would
        # shift every slot. As in linkers/ipc.py, the name slot is the
        # Symbol's name, ``phoenix:<type>:<event>``, which carries the role;
        # the factory sanitizes it (ADR-0036 Ruling 1).
        # ADR-0034: the language slot is the stand-in's discovery language
        # (``elixir``), never ``phoenix``, which is no language.
        return make_symbol_id(
            _host_language(pattern), pattern.file_path, pattern.line, pattern.line,
            f"phoenix:{pattern.type}:{event}", "function",
        )

    def _ensure_symbol(pattern: PhoenixPattern, event: str) -> NodeId:
        """Create symbol for Phoenix endpoint if not already created."""
        sym_id = _make_symbol_id(pattern, event)
        if sym_id not in created_symbol_ids:
            # Canonical kind="function" with the send/receive role in
            # meta["framework_role"], as in linkers/ipc.py: a per-role kind
            # such as f"ipc_{pattern.type}" would leak a framework role into
            # the kind axis (ADR-0027; audit-findings 0013). The L3
            # producer-coherence linter checks only literal-form kwargs, so
            # an f-string kind here would slip past it.
            # ADR-0031 Class B: synthetic stand-in for a Phoenix Channel IPC
            # event. The protocol identity belongs in protocol_origin, not
            # language (hence language=None rather than a literal
            # "elixir"); discovery_language records the actual host file's
            # language (``elixir``: only *.ex / *.exs files are scanned).
            symbols.append(Symbol(
                id=sym_id,
                name=f"phoenix:{pattern.type}:{event}",
                kind="function",
                language=None,
                discovery_language=_host_language(pattern),
                protocol_origin="phoenix_ipc",
                path=pattern.file_path,
                span=Span(
                    start_line=pattern.line,
                    end_line=pattern.line,
                    start_col=0,
                    end_col=0,
                ),
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                meta={
                    "event": event,
                    "pattern_type": pattern.pattern_type,
                    "topic": pattern.topic,
                    "framework_role": IPC_FRAMEWORK_ROLES[pattern.type],
                    **({"receive_form": DECLARED} if pattern.type == "receive" else {}),
                },
            ))
            created_symbol_ids.add(sym_id)
        return sym_id

    for event, senders in send_by_event.items():
        receivers = receive_by_event.get(event, [])
        for sender in senders:
            src_id = _ensure_symbol(sender, event)
            for receiver in receivers:
                dst_id = _ensure_symbol(receiver, event)
                # A Phoenix Channels event match is publish-family, with
                # "ipc" as the channel kind: canonical 'event_publishes' +
                # meta['channel_kind']='ipc' (ADR-0023 §6; audit-findings
                # 0002).
                edge = Edge.create(
                    src=src_id,
                    dst=dst_id,
                    edge_type="event_publishes",
                    line=sender.line,
                    confidence=0.85,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="naming_convention",
                    # derived-from consumed-none: both ends are minted from a file scan and joined
                    #   on the event name
                    derived_from=[],
                )
                edge.meta = {
                    "channel_kind": "ipc",
                    "event": event,
                    "topic": sender.topic,
                    "detection_pattern": "phoenix_event",
                }
                edges.append(edge)

    # No converse receiver → sender edge: the forward event_publishes edges
    # already capture the relationship (audit-findings 0001, 0002).

    # WI-lisan: the claim is what the scan found, never what was emitted.
    # A scan that read no file leaves the orchestrator's no_candidate_files.
    if files_analyzed:
        run.silence_reason = silence_reason_for_candidates(all_patterns)
    run.files_analyzed = files_analyzed
    run.files_skipped = files_skipped
    run.duration_ms = int((time.time() - start_time) * 1000)

    return PhoenixLinkResult(edges=edges, symbols=symbols, run=run)


# =============================================================================
# Linker Registry Integration
# =============================================================================


@register_linker(
    "phoenix-ipc-linker",
    priority=40,  # Run with other IPC linkers
    description="Phoenix Channels IPC linking (Elixir channels, LiveView)",
    activation=LinkerActivation(frameworks=["phoenix"]),
    # CNF: Phoenix is Elixir-only.
    depends_on=[["elixir"]],
)
def phoenix_ipc_linker(ctx: LinkerContext) -> LinkerResult:
    """Phoenix IPC linker for registry-based dispatch.

    This wraps link_phoenix_ipc() to use the LinkerContext/LinkerResult interface.
    """
    result = link_phoenix_ipc(ctx.repo_root)

    return LinkerResult(
        symbols=result.symbols,
        edges=result.edges,
        run=result.run,
    )
