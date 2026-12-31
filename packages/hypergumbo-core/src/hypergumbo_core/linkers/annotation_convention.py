# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protocol linker: annotation convention for developer-provided pub/sub and dispatch hints.

Scans source files for ``@hg:`` comment directives and creates edges for
pub/sub relationships, route declarations, and dispatch patterns that
can't be automatically detected by framework-specific linkers.

Supported Directives
--------------------
- ``@hg:publishes <channel>`` — when a ``@hg:subscribes`` directive names
  the same channel, mints a synthetic publisher node at the directive's own
  line (kind ``function``, named after the channel,
  ``meta.framework_role="event_publisher"``) and an ``event_publishes`` edge
  (tagged ``meta.mechanism="annotation"``) from it to each subscriber node.
  The enclosure pass gives the node a ``uses`` edge from the function the
  directive stands in.
- ``@hg:subscribes <channel>`` — the matching synthetic subscriber node
  (``meta.framework_role="event_subscriber"``) at the directive's line,
  minted only when a ``@hg:publishes`` directive names the same channel. It
  marks the function it stands IN as the subscriber (``receive_form``
  ``declared``: a ``dispatches_to`` edge to that function); a directive above
  a function stands in the file and marks none.
- ``@hg:route <method> <path>`` — creates a route symbol (``kind="function"``
  with ``meta.framework_role="route"``) with the given method and
  path/identifier.
- ``@hg:dispatches <target>`` — creates a ``dispatches_to`` edge (tagged
  ``meta.mechanism="annotation"``) from the annotation site to any symbol
  whose name matches the target.

Matching
--------
Publishers and subscribers are matched by channel name (case-sensitive string
equality). Each publisher creates an edge to every subscriber on the same
channel. Dispatches directives match against existing symbol names. Route
directives create standalone symbols. Confidence is 0.95, dropping to 0.5 with
a ``disambiguation_fallback`` flag when a ``@hg:dispatches`` target is
ambiguous (multiple name matches; INV-zuhub).

Language Agnostic
-----------------
A minted node's language slot and ``discovery_language`` are the host file's
language as ``taxonomy.get_language`` classifies it -- the classifier the
profile / discovery layer uses (ADR-0031: "derived from the file extension") --
never the tree-sitter GRAMMAR name: ``.tsx``
is ``typescript`` (a grammar-keyed lookup said ``tsx``, a language no analyzer
emits) and ``.mts`` / ``.cts`` are ``typescript`` (it said nothing, so the slot
read ``unknown``) -- WI-pokij. A file the taxonomy does not classify (an
extensionless shebang script the bash analyzer reads) takes the language of
the analyzer that read it, the first non-None ``Symbol.language`` among the
file's symbols; it read ``unknown``, no language, with ``discovery_language``
None (WI-supar). ``unknown`` remains only for a file no symbol names a
language for. A ``@hg:route`` marker keeps ``unknown`` / None there: the route
widening folds ``discovery_language`` into its stable id, so changing it would
move the id. Where a taxonomy name differs from an analyzer's
tag (``yaml`` vs the ansible analyzer's ``yaml_ansible``) the taxonomy name is
what the slot carries; no JS/TS extension is such a case.

Works in any language with ``//``, ``#``, ``--``, ``/* */``, ``;``, ``%``,
or ``!`` style comments. The scanner requires a recognized comment prefix
before ``@hg:`` or the directive must appear at the start of a line (for
bare lines inside block comments). Test files are skipped to avoid matching
directives embedded in test fixture strings.

Why This Design
---------------
Some coupling patterns are too abstract for automatic detection: custom CRDT
wrappers, application-specific event buses, binary protocol dispatch tables.
Rather than building per-framework linkers for every possible pattern, a
lightweight annotation convention lets developers hint the analyzer directly.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..framework_roles import DECLARED
from ..ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from ..paths import is_test_file
from ..analyze.base import make_route_symbol, make_symbol_id, mint_stand_in_fingerprint
from ..taxonomy import get_language
from ._text_filters import read_source_text
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
)
from ..pass_silence import silence_reason_for_candidates

if TYPE_CHECKING:
    pass

PASS_ID = make_pass_id("annotation-convention-linker")

# Matches @hg: directives in comments. Requires either a recognized comment
# prefix (// # -- /* * ; ;; % !) or start-of-line (with optional whitespace)
# before the directive. This prevents matching inside string literals and
# docstrings while remaining language-agnostic.
# Group 1: directive name (publishes, subscribes, route, dispatches)
# Group 2: arguments (channel name, route spec, etc.)
_HG_DIRECTIVE_PATTERN = re.compile(
    r"""(?:(?://|/\*|\*|#|--|;;?|%|!)\s*|^\s*)"""
    r"""@hg:(publishes|subscribes|route|dispatches)\s+(.+?)(?:\s*$|\s*\*/)""",
    re.MULTILINE,
)


@dataclass
class AnnotationSite:
    """A source location where an @hg: directive was found."""

    directive: str  # "publishes", "subscribes", "route", "dispatches"
    argument: str   # channel name, route spec, target name
    file_path: str  # relative path
    line: int       # 1-indexed


def scan_file_for_annotations(file_path: Path, rel_path: str) -> list[AnnotationSite]:
    """Scan a source file for @hg: directives.

    Args:
        file_path: Absolute path to the source file.
        rel_path: Relative path for symbol IDs.

    Returns:
        List of AnnotationSite objects found in the file.
    """
    try:
        content = read_source_text(file_path, errors="replace")
    except OSError:  # pragma: no cover
        return []

    sites: list[AnnotationSite] = []
    for m in _HG_DIRECTIVE_PATTERN.finditer(content):
        directive = m.group(1)
        argument = m.group(2).strip()
        # Calculate line number from character offset
        line = content[:m.start()].count("\n") + 1
        sites.append(AnnotationSite(
            directive=directive,
            argument=argument,
            file_path=rel_path,
            line=line,
        ))

    return sites


def _host_language(path: str, analyzer_language: dict[str, str]) -> str:
    """The language of the file a directive sits in: the taxonomy's, else the
    analyzer's that read the file (an extensionless shebang script), else
    ``unknown`` (no symbol names one). It is a stand-in's id language slot."""
    return get_language(Path(path)) or analyzer_language.get(path) or "unknown"


def _known_or_none(language: str) -> str | None:
    """``discovery_language`` for a host language: None for ``unknown``."""
    return None if language == "unknown" else language


def _stand_in_name(name: str, role: str) -> str:
    """A stand-in's ``Symbol.name``: ``<role>:<name>`` (``annotated_publisher:
    jobs``); the bare channel or target is ``meta["channel"]``."""
    return f"{role}:{name}"


def _stand_in_id(lang: str, site: AnnotationSite, name: str, role: str) -> NodeId:
    """The node id of the stand-in this linker mints for one directive.

    ADR-0036 Ruling 2: the kind slot is the Symbol's kind, ``function``. The
    role (``annotated_publisher`` / ``annotated_subscriber`` /
    ``annotated_dispatcher``) used to sit there, a word no symbol kind has. It
    is in the NAME (:func:`_stand_in_name`), and the name is the name slot
    (Ruling 1), so two directives of different roles on one line, or a
    stand-in and a one-line function the analyzer declared under the same
    name, keep distinct ids.
    """
    return make_symbol_id(
        lang, site.file_path, site.line, site.line, _stand_in_name(name, role),
        "function",
    )


def link_annotations(
    repo_root: Path,
    symbols: list[Symbol],
) -> LinkerResult:
    """Link @hg: annotation directives across all source files.

    Scans all files referenced by symbols for @hg: directives, then
    matches publishers to subscribers by channel name.

    Args:
        repo_root: Repository root path.
        symbols: All symbols from all analyzers.

    Returns:
        LinkerResult with ``event_publishes`` (@hg:publishes) and
        ``dispatches_to`` (@hg:dispatches) edges, both tagged
        ``meta.mechanism="annotation"``, plus synthetic symbols.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    result_edges: list[Edge] = []
    result_symbols: list[Symbol] = []

    # Collect unique file paths from symbols, and the language the analyzer
    # that read each file gave it (the first non-None one).
    seen_paths: set[str] = set()
    file_paths: list[tuple[Path, str]] = []  # (absolute, relative)
    analyzer_language: dict[str, str] = {}
    for sym in symbols:
        if sym.language is not None:
            analyzer_language.setdefault(sym.path, sym.language)
        if sym.path in seen_paths:
            continue
        seen_paths.add(sym.path)
        abs_path = Path(sym.path)
        if not abs_path.is_absolute():
            abs_path = repo_root / sym.path
        file_paths.append((abs_path, sym.path))

    # Scan all files for annotations
    publishers: dict[str, list[AnnotationSite]] = {}  # channel → sites
    subscribers: dict[str, list[AnnotationSite]] = {}  # channel → sites
    routes: list[AnnotationSite] = []
    dispatches: list[AnnotationSite] = []

    for abs_path, rel_path in file_paths:
        if not abs_path.exists():
            continue
        if is_test_file(rel_path):
            continue
        sites = scan_file_for_annotations(abs_path, rel_path)
        for site in sites:
            if site.directive == "publishes":
                publishers.setdefault(site.argument, []).append(site)
            elif site.directive == "subscribes":
                subscribers.setdefault(site.argument, []).append(site)
            elif site.directive == "route":
                routes.append(site)
            elif site.directive == "dispatches":
                dispatches.append(site)

    seen_sym_ids: set[str] = set()

    # --- Match publishers to subscribers by channel name ---
    for channel, pub_sites in publishers.items():
        sub_sites = subscribers.get(channel, [])
        if not sub_sites:
            continue

        for pub in pub_sites:
            pub_lang = _host_language(pub.file_path, analyzer_language)
            pub_id = _stand_in_id(pub_lang, pub, channel, "annotated_publisher")
            if pub_id not in seen_sym_ids:
                seen_sym_ids.add(pub_id)
                result_symbols.append(Symbol(
                    id=pub_id,
                    stable_id=None,
                    shape_id=None,
                    display_label=f"@hg:publishes {channel}",  # ADR-0032
                    fingerprint=mint_stand_in_fingerprint(pub_id),
                    # ADR-0027 Phase 3 / audit-findings 0013: framework-role
                    # leak.
                    kind="function",
                    name=_stand_in_name(channel, "annotated_publisher"),
                    path=pub.file_path,
                    # ADR-0031 Class B: synthetic stand-in for an annotated
                    # publisher; the language=None signals no source-language
                    # declaration. discovery_language records the host file's
                    # language; protocol_origin names the family ("annotation").
                    language=None,
                    discovery_language=_known_or_none(pub_lang),
                    protocol_origin="annotation",
                    span=Span(
                        start_line=pub.line, end_line=pub.line,
                        start_col=0, end_col=0,
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "hg_annotation": "publishes",
                        "channel": channel,
                        "framework_role": "event_publisher",
                    },
                    supply_chain_reason="@hg:publishes annotation",
                ))

            for sub in sub_sites:
                sub_lang = _host_language(sub.file_path, analyzer_language)
                sub_id = _stand_in_id(sub_lang, sub, channel, "annotated_subscriber")
                if sub_id not in seen_sym_ids:
                    seen_sym_ids.add(sub_id)
                    result_symbols.append(Symbol(
                        id=sub_id,
                        stable_id=None,
                        shape_id=None,
                        display_label=f"@hg:subscribes {channel}",  # ADR-0032
                        fingerprint=mint_stand_in_fingerprint(sub_id),
                        # ADR-0027 Phase 3 / audit-findings 0013: framework-role
                        # leak.
                        kind="function",
                        name=_stand_in_name(channel, "annotated_subscriber"),
                        path=sub.file_path,
                        # ADR-0031 Class B: synthetic stand-in for an annotated
                        # subscriber.
                        language=None,
                        discovery_language=_known_or_none(sub_lang),
                        protocol_origin="annotation",
                        span=Span(
                            start_line=sub.line, end_line=sub.line,
                            start_col=0, end_col=0,
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        meta={
                            "hg_annotation": "subscribes",
                            "channel": channel,
                            "framework_role": "event_subscriber",
                            "receive_form": DECLARED,
                        },
                        supply_chain_reason="@hg:subscribes annotation",
                    ))

                # ADR-0023 §6 Phase 3 / audit-findings 0001 (WI-vasik-jofiv):
                # @hg:publishes IS publish; "annotation" is the
                # mechanism. Canonical 'event_publishes' +
                # meta['mechanism']='annotation'.
                result_edges.append(Edge.create(
                    src=pub_id,
                    dst=sub_id,
                    edge_type="event_publishes",
                    line=pub.line,
                    confidence=0.95,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="hg_annotation",
                    access_mode="write",
                    channel=channel,
                    meta={"mechanism": "annotation"},
                    # derived-from consumed-none: both site nodes are minted from a file scan and
                    #   joined on the channel
                    derived_from=[],
                ))

    # --- Create route symbols for @hg:route directives ---
    for route in routes:
        # The directive grammar is ``@hg:route <method> <path>`` (module
        # docstring; every test uses it), so the argument splits on the first
        # run of whitespace. A single-token argument does not match the
        # documented grammar; it is read as a method with the root path, which
        # is the factory's own INV-nimik ""->"/" normalization rather than a
        # second naming rule invented here.
        method, _, spec_path = route.argument.partition(" ")
        # WI-zugob: minted through the shared chokepoint. This replaces a raw
        # f-string id that was only FOUR segments (no language slot) and carried
        # an unregistered ``annotated_route`` kind-slot — an id that could not be
        # parsed back into its ADR-0036 slots at all.
        route_sym = make_route_symbol(
            language=get_language(Path(route.file_path)) or "unknown",
            path=route.file_path,
            span=Span(
                start_line=route.line, end_line=route.line,
                start_col=0, end_col=0,
            ),
            method=method,
            route_path=spec_path.strip(),
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            protocol_origin="annotation",
            discovery_language=get_language(Path(route.file_path)),
            extra_meta={"hg_annotation": "route", "route_spec": route.argument},
        )
        if route_sym.id not in seen_sym_ids:
            seen_sym_ids.add(route_sym.id)
            route_sym.display_label = f"@hg:route {route.argument}"  # ADR-0032
            route_sym.fingerprint = mint_stand_in_fingerprint(route_sym.id)
            route_sym.supply_chain_tier = 1
            route_sym.supply_chain_reason = "@hg:route annotation"
            route_sym.supply_chain_classified = True  # WI-lidig
            result_symbols.append(route_sym)

    # --- Create dispatches_to edges for @hg:dispatches directives ---
    # Build symbol name index for matching dispatch targets
    sym_by_name: dict[str, list[Symbol]] = {}
    for sym in symbols:
        sym_by_name.setdefault(sym.name, []).append(sym)

    for disp in dispatches:
        target_name = disp.argument
        target_syms = sym_by_name.get(target_name, [])
        if not target_syms:
            continue

        # INV-zuhub: when `@hg:dispatches X` matches more than one in-tree
        # symbol with name X, the directive's intended target is ambiguous
        # by short name alone — static analysis cannot pick the "right"
        # one. Emit an edge to every candidate (preserving the existing
        # emit-all-matches behaviour) but downgrade each to
        # ``confidence <= 0.5`` with the ``disambiguation_fallback`` flag.
        is_fallback = len(target_syms) > 1

        disp_lang = _host_language(disp.file_path, analyzer_language)
        disp_id = _stand_in_id(disp_lang, disp, target_name, "annotated_dispatcher")
        if disp_id not in seen_sym_ids:
            seen_sym_ids.add(disp_id)
            result_symbols.append(Symbol(
                id=disp_id,
                stable_id=None,
                shape_id=None,
                display_label=f"@hg:dispatches {target_name}",  # ADR-0032
                fingerprint=mint_stand_in_fingerprint(disp_id),
                # ADR-0027 Phase 3 / audit-findings 0013: framework-role leak.
                kind="function",
                name=_stand_in_name(target_name, "annotated_dispatcher"),
                path=disp.file_path,
                # ADR-0031 Class B: synthetic stand-in for an annotated
                # dispatcher.
                language=None,
                discovery_language=_known_or_none(disp_lang),
                protocol_origin="annotation",
                span=Span(
                    start_line=disp.line, end_line=disp.line,
                    start_col=0, end_col=0,
                ),
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                meta={
                    "hg_annotation": "dispatches",
                    "channel": target_name,
                    "framework_role": "dispatcher",
                },
                supply_chain_reason="@hg:dispatches annotation",
            ))

        for target in target_syms:
            # ADR-0023 §6 Phase 3 / audit-findings 0001 (WI-vasik-jofiv):
            # @hg:dispatches IS dispatch; "annotation" is the
            # mechanism. Canonical 'dispatches_to' +
            # meta['mechanism']='annotation'.
            confidence = 0.5 if is_fallback else 0.95
            edge_meta = (
                {"mechanism": "annotation", "disambiguation_fallback": True}
                if is_fallback
                else {"mechanism": "annotation"}
            )
            result_edges.append(Edge.create(
                src=disp_id,
                dst=target.id,
                edge_type="dispatches_to",
                line=disp.line,
                confidence=confidence,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="hg_annotation",
                # WI-pozom: the dispatch target is the canonical edge dst;
                # meta.channel is reserved for the dataflow conduit/topic, so
                # the (redundant) target-name channel is dropped here.
                meta=edge_meta,
                # derived-from endpoints: the src is minted here; the target is joined by the
                #   directive's name string
                derived_from=[target.id],
            ))

    run.silence_reason = silence_reason_for_candidates(routes + dispatches)
    run.duration_ms = int((time.time() - start_time) * 1000)

    return LinkerResult(
        edges=result_edges, symbols=result_symbols, run=run,
    )


@register_linker(
    "annotation-convention-linker",
    priority=90,  # Run after framework linkers
    activation=LinkerActivation(always=True),
    requirements=[],
    # CNF: annotation conventions (@-decorators, Java annotations, C# attributes,
    # Kotlin annotations, etc.) appear in any language with first-class metadata
    # syntax.
    depends_on=[["python", "javascript", "java", "csharp", "kotlin", "scala", "rust", "swift", "dart", "ruby", "php"]],
)
def annotation_convention_linker(ctx: LinkerContext) -> LinkerResult:
    """Run the annotation convention linker."""
    return link_annotations(ctx.repo_root, ctx.symbols)
