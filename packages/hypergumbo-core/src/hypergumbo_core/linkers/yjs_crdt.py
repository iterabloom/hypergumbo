# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: Yjs/CRDT reactive for detecting pub/sub patterns in Yjs-based codebases.

Detects data-mediated coupling through Yjs shared types (Y.Map, Y.Array, Y.Text,
Y.Doc) and Awareness (ephemeral state). Creates ``event_publishes`` edges
(tagged ``meta.channel_kind="crdt"``, ``meta.framework_dispatch="yjs_crdt"``)
between code that writes to shared state and code that observes it. (The
bespoke ``crdt_publishes`` type was folded onto ``event_publishes`` per the
audit-findings 0001/0014 consolidation.)

The linker is gated on the manifest (``_find_yjs_dependency``). Unless a
package.json declares a dependency named in ``YJS_DEPENDENCY_NAMES``
(``yjs``, ``y-protocols``, ``y-websocket``), it scans nothing and emits
nothing: its write and read patterns (``.set(``, ``.observe(``, ``.on(``)
are common vocabulary in JS/TS code that does not use Yjs. Every edge it
emits names that dependency symbol in ``derived_from``. A write and a read
in the same file are never linked, because that is not cross-component
coupling.

Four API surfaces are covered:

Detected Patterns
-----------------
**Raw Yjs API (shared types):**
- Write: ``yMap.set('key', value)``, ``yMap.delete('key')``
- Shared type access: ``doc.getMap('name')``, ``doc.getArray('name')``,
  ``doc.getText('name')``, ``doc.getXmlFragment('name')``
- Read: ``yMap.observe(callback)``, ``yMap.observeDeep(callback)``
- Doc-level: ``yDoc.on('update', handler)``, ``yDoc.on('subdocs', handler)``,
  ``yDoc.on('destroy', handler)``

**Yjs shared-type entries (INV-munok):**
- Write: ``.set`` / ``.delete`` / ``.push`` / ``.insert`` / ``.unshift`` on a
  receiver that IS a shared type -- chained (``doc.getMap('meta').set('pages', p)``)
  or a name bound to one in the same file (``const objects = doc.getMap('objects')``,
  ``this.log = doc.getArray('log')``)
- Read: ``.get`` / ``.has`` / ``.toJSON`` / ``.toArray`` / ``.forEach`` /
  ``.entries`` / ``.values`` / ``.keys`` on such a receiver

**Yjs Awareness (ephemeral state):**
- Write: ``awareness.setLocalState(state)``, ``awareness.setLocalStateField('key', value)``
- Read: ``awareness.on('change', callback)``, ``awareness.on('update', callback)``

**BlockSuite (document model abstraction over Yjs):**
- Write: ``store.addBlock('flavour', ...)``, ``store.deleteBlock()``,
  ``store.transact(fn)``, ``defineBlockSchema({ flavour: 'x' })``
- Read: ``store.slots.blockUpdated.subscribe()``,
  ``store.slots.rootAdded.subscribe()``, ``store.slots.rootDeleted.subscribe()``,
  ``store.slots.yBlockUpdated.subscribe()``, ``store.slots.ready.subscribe()``,
  ``model.propsUpdated.subscribe()``

BlockSuite is an abstraction layer over Yjs used by editors like AFFiNE. Block
mutations map to Yjs operations internally, so tracing through BlockSuite's API
captures the same data flow as raw Yjs but at the application level.

Entry reads are matched by entry, not by API
--------------------------------------------
Every other surface here links each write to every read of the same API in
another file, because an observer sees all changes. A POINT READ sees one
entry, so it links only from writes to the same shared type (the ``getMap`` /
``getArray`` name) and, when both sides spell the key as a literal, the same key:
``meta.get('pages')`` reads ``meta.set('pages', p)``, not ``meta.set('name', n)``;
a computed key (``objects.get(id)``) matches any key of its map. This is what
PlazaFlow's flow needs (spec §4.2, §5.3-5.4): one function creates a
SpatialObject with ``chunk.getMap('objects').set(id, {..., yjsDocId})``, another
reads it back with ``.get(id)`` and opens the Y.Doc its id names. An observer of
``objects`` was linked to the creator; the reader was not, so neither slice
direction crossed from creating an object to opening its document.

Entry sites in test files (``paths.is_test_file``) are not linked. A test
builds its own throwaway Y.Doc, so ``doc.getMap('foo').get(k)`` in one test and
``.set(k, v)`` in another are different documents that share a map name;
measured on hocuspocus, linking them added 1,127 edges between unrelated test
files, against none in production code.

The receiver test is lexical and file-scoped: a name counts as a shared type
when every assignment to it in the file is a bare ``getMap('x')`` /
``getArray('x')`` of one name, so ``const objects = new Map()`` and a name bound
to two shared types are not receivers. A chain split across lines is not seen.
The object -> Y.Doc hop itself is not modelled: the doc id is a runtime string.

Why This Design
---------------
Yjs CRDTs are the primary coupling mechanism in collaborative apps — virtually
all shared state flows through observation patterns, not direct function calls.
Standard call-graph analysis misses these dependencies. This linker creates
explicit edges for the data flow, enabling ``slice --dataflow`` to trace through
reactive CRDT state.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..analyze.base import make_symbol_id, mint_stand_in_fingerprint
from ..framework_roles import PULL, UNRESOLVED
from ..ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
)
from ..paths import is_test_file
from ._text_filters import js_ts_language_from_path, read_masked_source

if TYPE_CHECKING:
    pass

PASS_ID = make_pass_id("yjs-crdt-linker")

# ---- Write patterns (publishers) ----

# Matches Yjs shared type mutations with literal key names:
#   yMap.set('key', value)
#   yMap.delete('key')
# Group 1: the key/channel name (for .set/.delete with string literal)
_YJS_WRITE_PATTERN = re.compile(
    r"""(?:"""
    r"""\.set\s*\(\s*['"]([a-zA-Z0-9_.\-:]+)['"]"""     # .set('key', value)
    r"""|"""
    r"""\.delete\s*\(\s*['"]([a-zA-Z0-9_.\-:]+)['"]"""   # .delete('key')
    r""")""",
)

# Matches Yjs doc-level shared type accessor calls:
#   doc.getMap('name')
#   doc.getArray('name')
#   doc.getText('name')
#   doc.getXmlFragment('name')
# These bind a named shared type from a Y.Doc — the name acts as the channel.
# Group 1: the shared type name
_YJS_SHARED_TYPE_PATTERN = re.compile(
    r"""\.get(?:Map|Array|Text|XmlFragment)\s*(?:<[^>()]*>)?\s*\(\s*['"]([a-zA-Z0-9_.\-:]+)['"]""",
)

# ---- Shared-type entry patterns (INV-munok) ----

# A ``getMap('name')`` / ``getArray('name')`` call, generic or not.
# Group 1: the shared type name.
_SHARED_TYPE_CALL = (
    r"""\.get(?:Map|Array)\s*(?:<[^>()]*>)?\s*\(\s*['"]([a-zA-Z0-9_.\-:]+)['"]\s*\)"""
)

_ENTRY_WRITE_METHODS = frozenset({"set", "delete", "push", "insert", "unshift"})
_ENTRY_READ_METHODS = frozenset({
    "get", "has", "toJSON", "toArray", "forEach", "entries", "values", "keys",
})
_ENTRY_METHOD_CALL = (
    r"""\s*\??\.(""" + "|".join(sorted(_ENTRY_WRITE_METHODS | _ENTRY_READ_METHODS))
    + r""")\s*\(\s*(?:['"]([a-zA-Z0-9_.\-:]+)['"])?"""
)

# ``<shared type call>.<method>(['key'])``. Groups: name, method, key.
_ENTRY_CHAIN_PATTERN = re.compile(_SHARED_TYPE_CALL + _ENTRY_METHOD_CALL)

# An assignment to a name: ``const x =``, ``x =``, ``this.x =`` (not ``==``,
# ``=>``, ``+=``). Group 1: the name.
_ASSIGNMENT_PATTERN = re.compile(
    r"""(?:\b(?:const|let|var)\s+)?((?:this\.)?[A-Za-z_$][\w$]*)\s*(?::[^=]+?)?"""
    r"""(?<![=!<>+\-*/%&|^])=(?![=>])\s*(.*)$""",
)

# The right-hand side is a bare shared-type call. Group 1: the name.
_SHARED_TYPE_RHS_PATTERN = re.compile(
    r"""^[\w$.?\[\]]*?""" + _SHARED_TYPE_CALL + r"""\s*(?:as\s+[^;]+)?;?\s*$""",
)

# Matches Yjs awareness write patterns:
#   awareness.setLocalState(state)
#   awareness.setLocalStateField('key', value)
# Group 1: key name from setLocalStateField (None for setLocalState)
_AWARENESS_WRITE_PATTERN = re.compile(
    r"""(?:"""
    r"""\.setLocalStateField\s*\(\s*['"]([a-zA-Z0-9_.\-:]+)['"]"""
    r"""|"""
    r"""\.setLocalState\s*\("""
    r""")""",
)

# ---- BlockSuite patterns ----

# Matches BlockSuite block mutations:
#   store.addBlock('affine:paragraph', ...)
#   store.deleteBlock(model)
#   store.transact(() => { ... })
# Group 1: flavour string from addBlock (None for deleteBlock/transact)
_BLOCKSUITE_WRITE_PATTERN = re.compile(
    r"""(?:"""
    r"""\.addBlock\s*\(\s*['"]([a-zA-Z0-9_.\-:]+)['"]"""   # addBlock('flavour', ...)
    r"""|"""
    r"""\.deleteBlock\s*\("""                                # deleteBlock(model)
    r"""|"""
    r"""\.transact\s*\("""                                   # transact(() => { ... })
    r""")""",
)

# Matches defineBlockSchema({ flavour: 'x' }) — block schema definition.
# Group 1: the flavour string
_BLOCKSUITE_SCHEMA_PATTERN = re.compile(
    r"""defineBlockSchema\s*\(\s*\{[^}]*?"""
    r"""flavour\s*:\s*['"]([a-zA-Z0-9_.\-:]+)['"]""",
    re.DOTALL,
)

# Matches BlockSuite slot subscriptions (RxJS Subject-based):
#   store.slots.blockUpdated.subscribe(handler)
#   store.slots.rootAdded.subscribe(handler)
#   store.slots.rootDeleted.subscribe(handler)
#   model.propsUpdated.subscribe(handler)
_BLOCKSUITE_READ_PATTERN = re.compile(
    r"""(?:"""
    r"""\.slots\.(?:blockUpdated|rootAdded|rootDeleted|yBlockUpdated|ready)"""
    r"""\.subscribe\s*\("""
    r"""|"""
    r"""\.propsUpdated\.subscribe\s*\("""
    r""")""",
)

# ---- Read patterns (subscribers) ----

# Matches Yjs shared type observation:
#   yMap.observe(callback)
#   yMap.observeDeep(callback)
#   yDoc.on('update', handler)
_YJS_READ_PATTERN = re.compile(
    r"""(?:"""
    r"""\.observe(?:Deep)?\s*\("""
    r"""|"""
    r"""\.on\s*\(\s*['"](?:update|subdocs|destroy)['"]"""
    r""")""",
)

# Matches Yjs awareness observation:
#   awareness.on('change', callback)
#   awareness.on('update', callback)
_AWARENESS_READ_PATTERN = re.compile(
    r"""\.on\s*\(\s*['"](?:change|update)['"]""",
)


# Keywords for quick bailout — avoids scanning files without any Yjs/BlockSuite API.
_BAILOUT_KEYWORDS = (
    "observe", "setLocal", ".set(", ".delete(", ".on(",
    "getMap", "getArray", "getText", "getXmlFragment",
    "addBlock", "deleteBlock", "transact", "defineBlockSchema",
    ".slots.", "propsUpdated",
)


@dataclass
class YjsSite:
    """A source location where a Yjs pub/sub pattern was detected."""

    kind: str       # "write" or "read"
    channel: str    # key name, "awareness", "yjs", or "blocksuite"
    file_path: str  # relative path
    line: int       # 1-indexed
    api: str        # "yjs", "yjs_entry", "awareness", or "blocksuite"
    key: str | None = None   # yjs_entry: the literal key, None when computed
    verb: str | None = None  # yjs_entry: the method called on the entry


def _shared_type_receivers(lines: list[str]) -> dict[str, str]:
    """Names bound to ONE shared type throughout the file, mapped to its name.

    A name every assignment of which is a bare ``getMap('x')`` / ``getArray('x')``
    of the same ``x``. A name also assigned anything else (``new Map()``, a
    second shared type) is dropped: its ``.get`` may read something else.
    """
    bound: dict[str, set[str]] = {}
    other: set[str] = set()
    for line_text in lines:
        m = _ASSIGNMENT_PATTERN.search(line_text)
        if m is None:
            continue
        rhs = _SHARED_TYPE_RHS_PATTERN.match(m.group(2))
        if rhs is None:
            other.add(m.group(1))
        else:
            bound.setdefault(m.group(1), set()).add(rhs.group(1))
    return {
        name: next(iter(channels))
        for name, channels in bound.items()
        if len(channels) == 1 and name not in other
    }


def _entry_label(site: YjsSite) -> str:
    """``map.key``, or ``map.*`` for a computed key."""
    return f"{site.channel}.{site.key if site.key is not None else '*'}"


def _entries_match(write: YjsSite, read: YjsSite) -> bool:
    """A point read sees a write to its own shared type and, when both keys
    are literal, its own key."""
    if write.channel != read.channel:
        return False
    return write.key is None or read.key is None or write.key == read.key


def _scan_file_for_yjs_patterns(
    file_path: Path,
    rel_path: str,
) -> list[YjsSite]:
    """Scan a TS/JS file for Yjs write/read patterns.

    Returns a list of YjsSite objects for each detected pattern.
    """
    try:
        content = read_masked_source(file_path, errors="replace")
    except OSError:  # pragma: no cover
        return []

    # Quick bailout: skip files that don't mention Yjs/BlockSuite identifiers
    if not any(kw in content for kw in _BAILOUT_KEYWORDS):
        return []

    sites: list[YjsSite] = []
    lines = content.split("\n")
    receivers = _shared_type_receivers(lines)
    receiver_patterns = [
        (re.compile(r"(?<![\w$.])" + re.escape(name) + _ENTRY_METHOD_CALL), channel)
        for name, channel in receivers.items()
    ]

    # BlockSuite schema definitions can span multiple lines — scan full content
    for m in _BLOCKSUITE_SCHEMA_PATTERN.finditer(content):
        flavour = m.group(1)
        line_num = content[:m.start()].count("\n") + 1
        sites.append(YjsSite(
            kind="write", channel=flavour, file_path=rel_path,
            line=line_num, api="blocksuite",
        ))

    for i, line_text in enumerate(lines):
        line_num = i + 1

        # Yjs write patterns
        for m in _YJS_WRITE_PATTERN.finditer(line_text):
            channel = m.group(1) or m.group(2) or "yjs"
            sites.append(YjsSite(
                kind="write", channel=channel, file_path=rel_path,
                line=line_num, api="yjs",
            ))

        # Yjs shared type accessor patterns (doc.getMap, doc.getArray, etc.)
        for m in _YJS_SHARED_TYPE_PATTERN.finditer(line_text):
            channel = m.group(1)
            sites.append(YjsSite(
                kind="write", channel=channel, file_path=rel_path,
                line=line_num, api="yjs",
            ))

        # Shared-type entry writes and point reads (INV-munok)
        entry_calls = [
            (m.group(1), m.group(2), m.group(3))
            for m in _ENTRY_CHAIN_PATTERN.finditer(line_text)
        ]
        for pattern, channel in receiver_patterns:
            entry_calls.extend(
                (channel, m.group(1), m.group(2))
                for m in pattern.finditer(line_text)
            )
        for channel, method, key in entry_calls:
            sites.append(YjsSite(
                kind="write" if method in _ENTRY_WRITE_METHODS else "read",
                channel=channel, file_path=rel_path, line=line_num,
                api="yjs_entry", key=key, verb=method,
            ))

        # Awareness write patterns
        for m in _AWARENESS_WRITE_PATTERN.finditer(line_text):
            channel = m.group(1) or "awareness"
            sites.append(YjsSite(
                kind="write", channel=f"awareness.{channel}",
                file_path=rel_path, line=line_num, api="awareness",
            ))

        # BlockSuite write patterns (addBlock, deleteBlock, transact)
        for m in _BLOCKSUITE_WRITE_PATTERN.finditer(line_text):
            channel = m.group(1) or "blocksuite"
            sites.append(YjsSite(
                kind="write", channel=channel, file_path=rel_path,
                line=line_num, api="blocksuite",
            ))

        # BlockSuite read patterns (slots, propsUpdated)
        if _BLOCKSUITE_READ_PATTERN.search(line_text):
            sites.append(YjsSite(
                kind="read", channel="blocksuite", file_path=rel_path,
                line=line_num, api="blocksuite",
            ))

        # Yjs read patterns
        if _YJS_READ_PATTERN.search(line_text):
            sites.append(YjsSite(
                kind="read", channel="yjs", file_path=rel_path,
                line=line_num, api="yjs",
            ))

        # Awareness read patterns
        if _AWARENESS_READ_PATTERN.search(line_text):
            # Only count as awareness read if it looks like awareness context
            if "awareness" in line_text.lower():
                sites.append(YjsSite(
                    kind="read", channel="awareness",
                    file_path=rel_path, line=line_num, api="awareness",
                ))

    return sites


YJS_DEPENDENCY_NAMES: frozenset[str] = frozenset({
    "yjs", "y-protocols", "y-websocket",
})
"""Yjs ecosystem npm packages whose presence in package.json activates this
linker. A repo using Yjs MUST depend on ``yjs`` (the core package); the
other two are listed because they're the canonical standalone packages
that drive Yjs awareness/networking, and a real-world Yjs setup commonly
declares them directly. Other ``y-*`` ecosystem packages (y-monaco,
y-prosemirror, y-quill, y-codemirror, …) transitively depend on yjs,
so checking for yjs core is sufficient — but the additional two names
are kept here to be explicit and to match the WI-vurig prescription."""


def _find_yjs_dependency(symbols: list[Symbol]) -> Symbol | None:
    """Manifest-presence gate (WI-vurig): the first symbol that is an npm
    package.json dependency whose name is in ``YJS_DEPENDENCY_NAMES``, or
    ``None`` when there is none.

    The json_config analyzer emits each package.json dependency as a
    ``Symbol(kind="dependency", language="json", name=<pkg>)`` (see
    ``hypergumbo_lang_mainstream.json_config._extract_dependencies``).
    A Rails+Vue customer-engagement app like chatwoot has many
    ``json`` symbols but none whose ``name`` matches the yjs ecosystem,
    so the gate fires and the linker skips text-pattern scanning entirely
    — eliminating the 68 false-positive ``event_publishes`` edges observed in
    DEEP cohort 1 reflect (2026-05-10).

    Returned rather than tested so an emitted edge can name it (INV-rukor):
    both ends of every edge this pass emits are minted from a file scan, so
    the gating manifest entry is the only graph record it consumed.
    """
    for sym in symbols:
        if (
            sym.kind == "dependency"
            and sym.language == "json"
            and sym.name in YJS_DEPENDENCY_NAMES
        ):
            return sym
    return None


def link_yjs_crdt(
    repo_root: Path,
    symbols: list[Symbol],
) -> LinkerResult:
    """Link Yjs CRDT publishers to subscribers across all JS/TS files.

    Args:
        repo_root: Repository root path.
        symbols: All symbols from all analyzers.

    Returns:
        LinkerResult with event_publishes edges (mechanism-tagged CRDT pub/sub).
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    result_edges: list[Edge] = []
    result_symbols: list[Symbol] = []

    # WI-vurig manifest-presence gate. Before the gate, the linker scanned
    # every .js / .ts file in the repo for text patterns like ".set(" /
    # ".observe(" / ".on(" and emitted ``event_publishes`` edges based on
    # write/read API matching. Those patterns are common Vue/Rails/Express
    # vocabulary; on chatwoot (no Yjs dependency) the scan produced 68
    # false-positive edges. Gating on a real yjs npm dependency cuts the
    # false positives to zero on non-Yjs repos while leaving Yjs repos
    # unaffected.
    yjs_dependency = _find_yjs_dependency(symbols)
    if yjs_dependency is None:
        run.duration_ms = int((time.time() - start_time) * 1000)
        return LinkerResult(edges=[], symbols=[], run=run)

    # Collect unique JS/TS file paths
    seen_paths: set[str] = set()
    file_paths: list[tuple[Path, str]] = []
    for sym in symbols:
        if sym.language not in ("javascript", "typescript"):
            continue
        if sym.path in seen_paths:  # pragma: no cover
            continue
        seen_paths.add(sym.path)
        abs_path = Path(sym.path)
        if not abs_path.is_absolute():
            abs_path = repo_root / sym.path
        file_paths.append((abs_path, sym.path))

    # Scan all files for Yjs patterns
    all_writes: list[YjsSite] = []
    all_reads: list[YjsSite] = []

    for abs_path, rel_path in file_paths:
        if not abs_path.exists():
            continue
        sites = _scan_file_for_yjs_patterns(abs_path, rel_path)
        if is_test_file(rel_path):
            # A test's own Y.Doc shares map names with every other test's.
            sites = [site for site in sites if site.api != "yjs_entry"]
        for site in sites:
            if site.kind == "write":
                all_writes.append(site)
            else:
                all_reads.append(site)

    if not all_writes or not all_reads:
        run.duration_ms = int((time.time() - start_time) * 1000)
        return LinkerResult(edges=[], symbols=[], run=run)

    # Match writers to readers by API surface.
    # For Yjs: specific key writes match generic yjs reads (observe covers all keys).
    # For awareness: specific field writes match generic awareness reads.
    seen_edges: set[tuple[str, int, str, int]] = set()
    seen_sym_ids: set[str] = set()

    for write in all_writes:
        for read in all_reads:
            # Same file writes/reads are not cross-component coupling
            if write.file_path == read.file_path:
                continue

            # Match by API surface: yjs writes match yjs reads,
            # awareness writes match awareness reads
            if write.api != read.api:
                continue
            if write.api == "yjs_entry" and not _entries_match(write, read):
                continue

            dedup = (write.file_path, write.line, read.file_path, read.line)
            if dedup in seen_edges:  # pragma: no cover
                continue
            seen_edges.add(dedup)

            # WI-dovog: each site carries ITS OWN file's language (ADR-0031
            # Class B via js_ts_language_from_path), not a literal.
            pub_lang = js_ts_language_from_path(Path(write.file_path))
            sub_lang = js_ts_language_from_path(Path(read.file_path))
            # An entry site names its entry, so it does not share an id with
            # the accessor stand-in minted for the same line's ``getMap``.
            if write.api == "yjs_entry":
                pub_name, sub_name = _entry_label(write), _entry_label(read)
                pub_label = f"yjs.{write.verb}({pub_name})"
                sub_label = f"yjs.{read.verb}({sub_name})"
            else:
                pub_name, sub_name = write.channel, read.channel
                pub_label = f"yjs.write({write.channel})"
                sub_label = f"yjs.observe({read.channel})"
            # ADR-0036 Ruling 2: the kind slot is the Symbol's kind. The role
            # used to sit there; it is in the NAME, ``crdt_publisher:<name>``,
            # and the name is the name slot (Ruling 1; the channel itself is
            # ``meta["channel"]``), so a write and an observe of one name on
            # one line keep distinct ids.
            pub_name = f"crdt_publisher:{pub_name}"
            sub_name = f"crdt_subscriber:{sub_name}"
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
                # ADR-0031 Class B: synthetic stand-in for a Yjs CRDT write.
                result_symbols.append(Symbol(
                    id=pub_id,
                    stable_id=None,
                    shape_id=None,
                    display_label=pub_label,  # ADR-0032
                    fingerprint=mint_stand_in_fingerprint(pub_id),
                    # ADR-0027 Phase 3 / audit-findings 0013: framework-role
                    # leak.
                    kind="function",
                    name=pub_name,
                    path=write.file_path,
                    language=None,
                    discovery_language=pub_lang,
                    protocol_origin="yjs_crdt",
                    span=Span(
                        start_line=write.line, end_line=write.line,
                        start_col=0, end_col=0,
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "yjs_api": write.api,
                        "channel": write.channel,
                        "framework_role": "event_publisher",
                    },
                    supply_chain_reason="synthetic Yjs CRDT publisher",
                ))

            if sub_id not in seen_sym_ids:
                seen_sym_ids.add(sub_id)
                # ADR-0031 Class B: synthetic stand-in for a Yjs CRDT observe.
                result_symbols.append(Symbol(
                    id=sub_id,
                    stable_id=None,
                    shape_id=None,
                    display_label=sub_label,  # ADR-0032
                    fingerprint=mint_stand_in_fingerprint(sub_id),
                    # ADR-0027 Phase 3 / audit-findings 0013: framework-role
                    # leak.
                    kind="function",
                    name=sub_name,
                    path=read.file_path,
                    language=None,
                    discovery_language=sub_lang,
                    protocol_origin="yjs_crdt",
                    span=Span(
                        start_line=read.line, end_line=read.line,
                        start_col=0, end_col=0,
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "yjs_api": read.api,
                        "channel": read.channel,
                        "framework_role": "event_subscriber",
                        # An observer is joined to every write of its API, so
                        # a slice does not go on to its callback.
                        "receive_form": PULL if read.api == "yjs_entry" else UNRESOLVED,
                    },
                    supply_chain_reason="synthetic Yjs CRDT subscriber",
                ))

            # ADR-0023 §6 Phase 3 / audit-findings 0001 (WI-vasik-jofiv):
            # CRDT publish IS publish; "crdt" is the channel kind.
            # Canonical 'event_publishes' + meta['channel_kind']='crdt'.
            #
            # ADR-0028 Phase 3 / audit-findings 0014: framework-dispatch leak.
            # Fold evidence_type to ast_call_direct + meta key.
            result_edges.append(Edge.create(
                src=pub_id,
                dst=sub_id,
                edge_type="event_publishes",
                line=write.line,
                confidence=0.80,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="ast_call_direct",
                access_mode="write",
                channel=write.channel,
                meta={
                    "channel_kind": "crdt",
                    "framework_dispatch": "yjs_crdt",
                },
                derived_from=[yjs_dependency.id],
            ))

    run.duration_ms = int((time.time() - start_time) * 1000)

    return LinkerResult(
        edges=result_edges, symbols=result_symbols, run=run,
    )


@register_linker(
    "yjs-crdt-linker",
    priority=85,  # After framework linkers, before annotation convention
    activation=LinkerActivation(always=True),
    requirements=[],
    # CNF: Yjs is a JS/TS CRDT library.
    depends_on=[["javascript"]],
)
def yjs_crdt_linker(ctx: LinkerContext) -> LinkerResult:
    """Run the Yjs/CRDT reactive linker."""
    return link_yjs_crdt(ctx.repo_root, ctx.symbols)
