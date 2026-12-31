# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protocol linker: message dispatch for typed wire protocol message patterns.

Detects custom wire protocol dispatch patterns where message types flow
between sender and handler code. Creates ``event_publishes`` edges (tagged
``meta.channel_kind="message_bus"``) between send sites and receive/dispatch
sites matched by message type name. (The bespoke ``message_dispatch`` edge
type was folded onto ``event_publishes`` per the audit-findings 0001
cross-family consolidation.) Both ends are synthetic nodes minted per site
(``meta.framework_role`` ``message_sender`` / ``message_handler``), edges
carry confidence 0.70, and a write and a read in the same file are never
paired.

A stand-in's NAME carries its role, ``message_sender:ping`` /
``message_handler:ping``, and its id's name slot is that name sanitized
(``javascript:s.js:2-2:message_sender.ping:function``; ADR-0036 Ruling 1);
the channel itself is ``meta["channel"]``. With the channel bare in the name
slot, a one-line function the analyzer declared under the channel's name on
that line (``function ping() { ws.send({ type: 'ping' }) }``) had the same id,
and a line that both handles and sends one channel minted one node for both.

Two API surfaces are covered:

**JavaScript/TypeScript (string-discriminated messages):**
- Write (send): ``{ type: 'MSG_TYPE', ... }`` or ``{ action: 'MSG_TYPE', ... }``
  in object literals (typically passed to ``.send()`` or ``JSON.stringify()``)
- Read (dispatch): ``case 'MSG_TYPE':`` in switch statements, or
  ``msg.type === 'MSG_TYPE'`` / ``msg.type == 'MSG_TYPE'`` comparisons

**Rust (serde enums):**
- Write (type def): any ``#[serde(rename = "msg_type")]`` attribute line,
  with the rename string as the channel; the enclosing
  ``#[serde(tag = "...")]`` enum is not checked, so struct-field renames
  also count
- Read (match): every ``EnumName::Variant`` on a line that contains
  ``=>``, with the variant name (not its serde rename) as the channel

A read is joined to every object literal that carries the type, whichever
connection either belongs to, and a type name is one short word (``join``,
``error``, ``snapshot``). So a slice does not go on from a read to the function
around it: the node states ``receive_form="unresolved"``.

Why This Design
---------------
Custom wire protocols (WebRTC signaling, Yjs sync, game state, etc.) use
typed messages that are structurally identical to pub/sub patterns: a sender
produces a message with a discriminator field, and a receiver dispatches on
that field. Standard call-graph analysis misses these because the coupling
is data-mediated (through the message type string), not through direct calls.
This linker matches senders to handlers by message type name.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..analyze.base import make_symbol_id, mint_stand_in_fingerprint
from ..framework_roles import UNRESOLVED
from ..ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
)
from ._text_filters import js_ts_language_from_path, read_masked_source
from ..pass_silence import silence_reason_for_candidates

if TYPE_CHECKING:
    pass

PASS_ID = make_pass_id("message-dispatch-linker")

_DISPATCH_LANGUAGES = ("javascript", "typescript", "rust")

# ---- JS/TS patterns ----

# Write: object literal with type/action discriminator field.
# Matches: { type: 'MSG', ... } or { action: 'MSG', ... }
# Group 1: the message type string
_JS_SEND_PATTERN = re.compile(
    r"""(?:type|action)\s*:\s*['"]([a-zA-Z0-9_.\-:]+)['"]""",
)

# Read: case 'MSG_TYPE': in switch statements.
# Group 1: the message type string
_JS_CASE_PATTERN = re.compile(
    r"""case\s+['"]([a-zA-Z0-9_.\-:]+)['"]\s*:""",
)

# Read: msg.type === 'MSG_TYPE' or msg.type == 'MSG_TYPE'
# (Also matches .action ===)
# Group 1: the message type string
_JS_COMPARE_PATTERN = re.compile(
    r"""\.(?:type|action)\s*===?\s*['"]([a-zA-Z0-9_.\-:]+)['"]""",
)

# ---- Rust patterns ----

# Write: #[serde(rename = "msg_type")] on enum variants
# Group 1: the renamed message type string
_RUST_SERDE_RENAME_PATTERN = re.compile(
    r"""#\[serde\(rename\s*=\s*"([a-zA-Z0-9_.\-:]+)"\)\]""",
)

# Read: EnumName::Variant { ... } => or EnumName::Variant =>
# Group 1: the variant name (used as channel)
_RUST_MATCH_ARM_PATTERN = re.compile(
    r"""\b[A-Z][a-zA-Z0-9]*::([A-Z][a-zA-Z0-9]*)\b""",
)

# Quick bailout keywords
_BAILOUT_JS = ("type:", "action:", "case '", 'case "', ".type ===", ".type ==", ".action ===", ".action ==")
_BAILOUT_RUST = ("serde(rename", "Message::", "Msg::", "Command::", "Event::", "Request::", "Response::")


@dataclass
class DispatchSite:
    """A source location where a message dispatch pattern was detected."""

    kind: str       # "write" or "read"
    channel: str    # message type name
    file_path: str  # relative path
    line: int       # 1-indexed
    api: str        # "js_dispatch" or "rust_dispatch"


def _scan_file_for_dispatch_patterns(
    file_path: Path,
    rel_path: str,
    language: str,
) -> list[DispatchSite]:
    """Scan a source file for typed message dispatch patterns.

    Detects send-side object literals with type/action fields (JS/TS),
    switch/case dispatch (JS/TS), and serde-tagged enum patterns (Rust).
    """
    try:
        content = read_masked_source(file_path, errors="replace")
    except OSError:  # pragma: no cover
        return []

    is_js_ts = language in ("javascript", "typescript")
    is_rust = language == "rust"

    # Quick bailout
    if is_js_ts and not any(kw in content for kw in _BAILOUT_JS):
        return []
    if is_rust and not any(kw in content for kw in _BAILOUT_RUST):
        return []

    sites: list[DispatchSite] = []
    lines = content.split("\n")

    for i, line_text in enumerate(lines):
        line_num = i + 1

        if is_js_ts:
            # Send-side: { type: 'MSG', ... }
            for m in _JS_SEND_PATTERN.finditer(line_text):
                sites.append(DispatchSite(
                    kind="write", channel=m.group(1),
                    file_path=rel_path, line=line_num, api="js_dispatch",
                ))

            # Receive-side: case 'MSG':
            for m in _JS_CASE_PATTERN.finditer(line_text):
                sites.append(DispatchSite(
                    kind="read", channel=m.group(1),
                    file_path=rel_path, line=line_num, api="js_dispatch",
                ))

            # Receive-side: msg.type === 'MSG'
            for m in _JS_COMPARE_PATTERN.finditer(line_text):
                sites.append(DispatchSite(
                    kind="read", channel=m.group(1),
                    file_path=rel_path, line=line_num, api="js_dispatch",
                ))

        elif is_rust:
            # Write: #[serde(rename = "msg_type")]
            for m in _RUST_SERDE_RENAME_PATTERN.finditer(line_text):
                sites.append(DispatchSite(
                    kind="write", channel=m.group(1),
                    file_path=rel_path, line=line_num, api="rust_dispatch",
                ))

            # Read: EnumName::Variant => (match arms)
            for m in _RUST_MATCH_ARM_PATTERN.finditer(line_text):
                # Only count as dispatch read if it looks like a match arm
                # (has => after it, or is preceded by match-like context)
                if "=>" in line_text:
                    sites.append(DispatchSite(
                        kind="read", channel=m.group(1),
                        file_path=rel_path, line=line_num, api="rust_dispatch",
                    ))

    return sites


def link_message_dispatch(
    repo_root: Path,
    symbols: list[Symbol],
) -> LinkerResult:
    """Link typed message senders to dispatch handlers across files.

    Matches send sites (writes) to handler sites (reads) by message type
    name within the same API surface (JS↔JS or Rust↔Rust).

    Args:
        repo_root: Repository root path.
        symbols: All symbols from all analyzers.

    Returns:
        LinkerResult with ``event_publishes`` edges and synthetic symbols.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    result_edges: list[Edge] = []
    result_symbols: list[Symbol] = []

    # Collect unique file paths
    seen_paths: set[str] = set()
    file_paths: list[tuple[Path, str, str]] = []
    for sym in symbols:
        if sym.language not in _DISPATCH_LANGUAGES:
            continue
        if sym.path in seen_paths:  # pragma: no cover
            continue
        seen_paths.add(sym.path)
        abs_path = Path(sym.path)
        if not abs_path.is_absolute():
            abs_path = repo_root / sym.path
        file_paths.append((abs_path, sym.path, sym.language))

    # Scan all files
    all_writes: list[DispatchSite] = []
    all_reads: list[DispatchSite] = []

    for abs_path, rel_path, language in file_paths:
        if not abs_path.exists():
            continue
        sites = _scan_file_for_dispatch_patterns(abs_path, rel_path, language)
        for site in sites:
            if site.kind == "write":
                all_writes.append(site)
            else:
                all_reads.append(site)

    if not all_writes or not all_reads:
        run.duration_ms = int((time.time() - start_time) * 1000)
        # This branch fires for TWO unrelated reasons: nothing found at
        # all, or one side found and the other absent. Only the first is
        # an absent construct -- in the second the construct IS present
        # and merely unpaired, and claiming otherwise would put a fresh
        # false claim in the axis declared to cure false claims.
        run.silence_reason = silence_reason_for_candidates(
            all_writes + all_reads)
        return LinkerResult(edges=[], symbols=[], run=run)

    # Build read index by (api, channel) for efficient matching
    read_index: dict[tuple[str, str], list[DispatchSite]] = {}
    for read in all_reads:
        key = (read.api, read.channel)
        read_index.setdefault(key, []).append(read)

    seen_edges: set[tuple[str, int, str, int]] = set()
    seen_sym_ids: set[str] = set()

    for write in all_writes:
        matching_reads = read_index.get((write.api, write.channel), [])
        for read in matching_reads:
            if write.file_path == read.file_path:
                continue

            dedup = (write.file_path, write.line, read.file_path, read.line)
            if dedup in seen_edges:  # pragma: no cover
                continue
            seen_edges.add(dedup)

            # WI-dovog: each site carries ITS OWN file's language (ADR-0031
            # Class B via js_ts_language_from_path). The single `lang` taken
            # from the WRITE site's api kind minted `typescript:` ids for every
            # .js site and gave a .ts read the write's language.
            pub_lang = js_ts_language_from_path(Path(write.file_path)) if write.api == "js_dispatch" else "rust"
            sub_lang = js_ts_language_from_path(Path(read.file_path)) if read.api == "js_dispatch" else "rust"
            # WI-lusoh: canonical ids whose kind slot is the node's kind. The
            # role (sender / handler) is meta.framework_role; it was the kind
            # slot, which id-format:F3's round-trip flags. It is in the name
            # (WI-supar), and the name is the name slot (Ruling 1), so a
            # one-line function the analyzer declared under the channel's
            # name, or a send and a handle of one channel on one line, keep
            # distinct ids.
            pub_name = f"message_sender:{write.channel}"
            sub_name = f"message_handler:{read.channel}"
            pub_id = make_symbol_id(
                pub_lang, write.file_path, write.line, write.line,
                pub_name, "function",
            )
            sub_id = make_symbol_id(
                sub_lang, read.file_path, read.line, read.line,
                sub_name, "function",
            )

            if pub_id not in seen_sym_ids:
                seen_sym_ids.add(pub_id)
                # ADR-0031 Class B: synthetic stand-in for a message-dispatch
                # sender. Was CONDITIONAL-LITERAL ("typescript" or "rust"
                # based on write.api); now classified as Class B with
                # discovery_language carrying the conditional value.
                result_symbols.append(Symbol(
                    id=pub_id,
                    stable_id=None,
                    shape_id=None,
                    display_label=f"dispatch.send({write.channel})",  # ADR-0032
                    fingerprint=mint_stand_in_fingerprint(pub_id),
                    # ADR-0027 Phase 3 / audit-findings 0013: framework-role
                    # leak.
                    kind="function",
                    name=pub_name,
                    path=write.file_path,
                    language=None,
                    discovery_language=pub_lang,
                    protocol_origin="message_dispatch",
                    span=Span(
                        start_line=write.line, end_line=write.line,
                        start_col=0, end_col=0,
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "dispatch_api": write.api,
                        "channel": write.channel,
                        "framework_role": "message_sender",
                    },
                    supply_chain_reason="message dispatch sender",
                ))

            if sub_id not in seen_sym_ids:
                seen_sym_ids.add(sub_id)
                # ADR-0031 Class B: synthetic stand-in for a message-dispatch
                # handler.
                result_symbols.append(Symbol(
                    id=sub_id,
                    stable_id=None,
                    shape_id=None,
                    display_label=f"dispatch.handle({read.channel})",  # ADR-0032
                    fingerprint=mint_stand_in_fingerprint(sub_id),
                    # ADR-0027 Phase 3 / audit-findings 0013: framework-role
                    # leak.
                    kind="function",
                    name=sub_name,
                    path=read.file_path,
                    language=None,
                    discovery_language=sub_lang,
                    protocol_origin="message_dispatch",
                    span=Span(
                        start_line=read.line, end_line=read.line,
                        start_col=0, end_col=0,
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "dispatch_api": read.api,
                        "channel": read.channel,
                        "framework_role": "message_handler",
                        "receive_form": UNRESOLVED,
                    },
                    supply_chain_reason="message dispatch handler",
                ))

            # ADR-0023 §6 Phase 3 / audit-findings 0001 (WI-vasik-jofiv):
            # Despite the name, the emit shape is publisher→subscriber
            # (publish family, not dispatch). Canonical
            # 'event_publishes' + meta['channel_kind']='message_bus'
            # (cross-family fold per audit-findings 0001 §Migration impact).
            result_edges.append(Edge.create(
                src=pub_id,
                dst=sub_id,
                edge_type="event_publishes",
                line=write.line,
                confidence=0.70,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="dispatch_pattern",
                access_mode="write",
                channel=write.channel,
                meta={"channel_kind": "message_bus"},
                # derived-from consumed-none: both ends are minted from a file scan and joined on
                #   (api, channel)
                derived_from=[],
            ))

    run.duration_ms = int((time.time() - start_time) * 1000)
    # Reached only PAST the bail, so both sides were non-empty: candidates
    # found, no pair matched.
    run.silence_reason = silence_reason_for_candidates(all_writes + all_reads)

    return LinkerResult(
        edges=result_edges, symbols=result_symbols, run=run,
    )


@register_linker(
    "message-dispatch-linker",
    priority=87,  # Near Yjs and crypto-flow linkers
    activation=LinkerActivation(always=True),
    requirements=[],
    # CNF: cross-process message dispatch (browser postMessage, Worker
    # messaging, Erlang/Elixir send, Akka tell) appears in any language with
    # message-passing constructs.
    depends_on=[["python", "javascript", "ruby", "java", "go", "csharp", "elixir", "erlang", "rust"]],
)
def message_dispatch_linker(ctx: LinkerContext) -> LinkerResult:
    """Run the message dispatch linker."""
    return link_message_dispatch(ctx.repo_root, ctx.symbols)
