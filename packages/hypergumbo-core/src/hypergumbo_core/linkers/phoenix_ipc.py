# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: Phoenix Channels and LiveView events, browser and server.

This linker joins each place a Phoenix event is sent to each place that
event is received, across the wire, and emits ``event_publishes`` edges
(tagged ``meta.channel_kind="ipc"``) from the sender to the receiver. Only
publish-direction edges are emitted: the sender → receiver edge captures
the relationship, so no converse receive edge is minted (audit-findings
0001, 0002).

Detected Patterns
-----------------
The sites, their sides and the pairing rule live in
:mod:`hypergumbo_core.liveview_sites`, which ``ui_map`` reads too:

- Channels: server ``broadcast``/``push`` → JS ``channel.on``; JS
  ``channel.push`` → server ``handle_in``.
- LiveView: template bindings (``phx-click="e"``), ``JS.push("e")`` and JS
  ``pushEvent`` → server ``handle_event`` (``def`` or ``defp``); server
  ``push_event`` (also piped) → JS ``handleEvent`` and ``phx:e`` listeners.

A message only travels from one side to the other, so a server
``push_event("refresh")`` is never joined to a server
``handle_event("refresh")``.

How It Works
------------
1. Find the non-test Elixir, template (``.heex``/``.eex``/``.leex``) and JS/TS
   files in the repository
2. Collect each file's sites with :func:`~hypergumbo_core.liveview_sites.detect_sites`
3. Mint a synthetic symbol for each send site, and for each receive site
   some send reaches, then emit ``event_publishes`` (channel_kind=ipc) for
   every pair :func:`~hypergumbo_core.liveview_sites.crosses_the_wire`
   accepts. A symbol is an ADR-0031 Class B stand-in whose
   ``discovery_language``, and id language slot (ADR-0034), is the language
   of the file the site is in

Why This Design
---------------
- Regex-based detection is fast and doesn't require tree-sitter
- Event-based matching enables cross-file IPC graph construction
- Separate linker keeps language analyzers focused on their language
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from ..analyze.base import make_symbol_id
from ..discovery import find_non_test_files
from ..ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from ..liveview_sites import SCANNED_GLOBS, SCANNED_LANGUAGES, Site, crosses_the_wire, detect_sites
from ..pass_silence import silence_reason_for_candidates
from ..taxonomy import get_language
from ._text_filters import read_source_bytes
from .ipc import IPC_FRAMEWORK_ROLES
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

PASS_ID = make_pass_id("phoenix-ipc-linker")


@dataclass
class PhoenixPattern:
    """Represents a detected Phoenix Channel or LiveView site in one file."""

    type: str  # 'send' or 'receive'
    event: str  # Event name
    topic: str  # Channel topic (may be empty for socket-based broadcast)
    line: int  # Line number in source
    file_path: str  # Source file path
    pattern_type: str  # see liveview_sites: 'broadcast', 'push', 'handle_in', ...
    side: str = "server"  # liveview_sites.SERVER or CLIENT
    protocol: str = "channel"  # liveview_sites.CHANNEL or LIVEVIEW

    def site(self) -> Site:
        return Site(self.type, self.side, self.protocol, self.event, self.line,
                    self.pattern_type, self.topic)


@dataclass
class PhoenixLinkResult:
    """Result of Phoenix IPC linking."""

    edges: list[Edge] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    run: AnalysisRun | None = None


def detect_phoenix_patterns(source: bytes, language: str) -> list[dict]:
    """Detect Phoenix Channel and LiveView sites in one file's source.

    Args:
        source: Source code bytes
        language: The file's language (``elixir``, ``heex``, ``eex``,
            ``leex``, ``javascript`` or ``typescript``; any other gives none)

    Returns:
        List of detected patterns with type, event, topic, line,
        pattern_type, side and protocol.
    """
    return [
        {
            "type": site.role,
            "event": site.event,
            "topic": site.topic,
            "line": site.line,
            "pattern_type": site.pattern_type,
            "side": site.side,
            "protocol": site.protocol,
        }
        for site in detect_sites(source, language)
    ]


def _find_phoenix_files(repo_root: Path) -> Iterator[Path]:
    """Find the Elixir, template and JS/TS files in the repository."""
    yield from find_non_test_files(repo_root, SCANNED_GLOBS)


def _host_language(pattern: PhoenixPattern) -> str:
    """The language of the file a site was found in: its stand-in's
    ``discovery_language`` and id language slot (ADR-0031, ADR-0034).

    The taxonomy's, not the tree-sitter grammar table's: that table has no
    ``.ex`` entry, so reading it would give every stand-in
    ``discovery_language=None`` (the cross_field Class B canary) and an id
    slot reading ``phoenix``. The files are the ones
    :func:`_find_phoenix_files` finds, each of a language the taxonomy knows.
    """
    language = get_language(Path(pattern.file_path))
    assert language is not None  # SCANNED_GLOBS only
    return language


def link_phoenix_ipc(repo_root: Path) -> PhoenixLinkResult:
    """Link Phoenix Channel and LiveView sites across files in a repository.

    Scans Elixir, template and JS/TS files for Phoenix sites and creates
    ``event_publishes`` edges from each send to each receive of the same
    event on the other side of the wire.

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

    for file_path in _find_phoenix_files(repo_root):
        language = get_language(file_path)
        if language not in SCANNED_LANGUAGES:  # pragma: no cover - globs match the languages
            continue
        try:
            source = read_source_bytes(file_path)
        except (OSError, IOError) as e:
            files_skipped += 1
            run.record_failed_file(
                str(file_path.relative_to(repo_root)),
                f"{type(e).__name__}: {e}",
            )
            continue
        for site in detect_sites(source, language):
            all_patterns.append(PhoenixPattern(
                type=site.role,
                event=site.event,
                topic=site.topic,
                line=site.line,
                file_path=str(file_path),
                pattern_type=site.pattern_type,
                side=site.side,
                protocol=site.protocol,
            ))
        files_analyzed += 1

    senders = [pat for pat in all_patterns if pat.type == "send"]
    receive_by_event: dict[str, list[PhoenixPattern]] = {}
    for pat in all_patterns:
        if pat.type == "receive":
            receive_by_event.setdefault(pat.event, []).append(pat)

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
                },
            ))
            created_symbol_ids.add(sym_id)
        return sym_id

    for sender in senders:
        event = sender.event
        src_id = _ensure_symbol(sender, event)
        for receiver in receive_by_event.get(event, []):
            if not crosses_the_wire(sender.site(), receiver.site()):
                continue
            dst_id = _ensure_symbol(receiver, event)
            # A Phoenix event match is publish-family, with "ipc" as the
            # channel kind: canonical 'event_publishes' +
            # meta['channel_kind']='ipc' (ADR-0023 §6; audit-findings 0002).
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
    description="Phoenix Channels and LiveView events, browser to server and back",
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
