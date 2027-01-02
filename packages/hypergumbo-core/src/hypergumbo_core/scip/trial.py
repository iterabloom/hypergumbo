# SPDX-License-Identifier: AGPL-3.0-or-later
"""Add what an index no backend reads says to the built-in analyzers' map.

An experiment, asked for with ``--trial-scip-index``: it shows what an indexer
(scip-dotnet, scip-clang, scip-java on Scala) would add, before anybody writes
a backend for it. :mod:`..supplied_index` has checked and placed the index;
this module runs after the analyzers and adds to their records.

ONE NODE PER DECLARATION (:func:`_paired`). A definition in the index is the
declaration the built-in analyzer recorded when that record's lines hold the
definition's name, its own name ends in the same word, and both are types or
neither is. The innermost such record is taken; two of one size are not chosen
between, and neither are two definitions that claim one record. The index's
links then start and end at the built-in record, which stays as it is. A
definition whose kind the tool left unset is given the record's: without it an
interface could not be told from a class. A definition with no such record
becomes a node of its own, unless it is a parameter, a type parameter, a
namespace or a file.

WHERE A BODY ENDS. A call belongs to the function around it, and the shared
translation learns where that function ends from ``enclosing_range``. Neither
scip-dotnet 0.2.16 nor scip-clang 0.4.3 writes one, so the built-in record's
lines are put there. Two consequences. A call inside a declaration the
built-in analyzer did not record is not added. And nothing is credited to a
type: what its body holds is in a member whose end is not known, or is a
member's own declaration (scip-clang writes that as a use).

TOLD APART. Each added node and link has ``origin`` ``scip_trial``, and joins
a run of that name whose ``toolchain`` names the tool, its version and the
index's digest. A link the map already holds is not added: ``scip_trial``
joins its ``origin``, so what both found can be counted.

NOT DONE, because each needs knowledge of one tool, which is what a backend
is: calls to code outside the repository are dropped; a method passed as a
value counts as a call; a name two files define is not resolved; the kind of a
declaration only the index has is what the symbol's own text says. So a trial shows what an indexer finds that
the built-in analyzer does not. It does not show how good a backend would be.
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from ..analyze.base import run_recording_log
from ..ir import PASS_VERSION, AnalysisRun, Edge, Span, Symbol
from ..pass_clock import PassClock
from ..qualified_name_axis import separator_for_language
from ..supplied_index import TRIAL, take_supplied_index, texts_at
from ..symbol_kinds import type_like_kind_names
from .calls import scip_index_to_call_edges
from .descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from .edges import scip_index_to_edges
from .index import scip_index_to_symbols, symbol_information_kind_values
from .read import read_index
from .resolve import MonikerResolver

_DEFINITION, _FORWARD_DEFINITION = 0x01, 0x40

#: What a definition must be to become a node: these descriptors name a
#: declaration the built-in analyzers model too.
_DECLARATIONS = (DescriptorKind.TYPE, DescriptorKind.METHOD, DescriptorKind.TERM)

#: ``(path, line, column, symbol)``: one definition, lines from 1.
_Place = Tuple[str, int, int, str]


def add_trial_index(
    repo_root: Path, symbols: List[Symbol], edges: List[Edge], analysis_runs: List[Dict[str, Any]],
) -> None:
    """Extend ``symbols``, ``edges`` and ``analysis_runs`` with what the
    indexes given for a trial say; nothing when none was given."""
    clock = PassClock()
    run = AnalysisRun.create(pass_id=TRIAL, version=PASS_VERSION)  # nosec B106 - a pass NAME, not a password
    log = run_recording_log(run, lambda line: print(f"hypergumbo: {line}", file=sys.stderr))
    data = take_supplied_index(TRIAL, repo_root, run=run, log=log)
    if data is None:
        return
    index = read_index(data)
    _keep_what_can_be_placed(index)
    places = _paired(index, symbols, repo_root)
    found = [s for s in scip_index_to_symbols(index) if _is_declaration(_moniker(s))]
    held = {symbol.id for symbol in symbols}
    added: Dict[str, Symbol] = {}
    for symbol in found:
        built_in = places.get(_place_of(symbol))
        if built_in is not None:
            symbol.id = built_in.id
        elif symbol.id not in held:
            symbol.origin, symbol.origin_run_id = [TRIAL], run.execution_id
            added.setdefault(symbol.id, symbol)
    node_of = MonikerResolver(found)
    links = [
        *scip_index_to_edges(index, run_id=run.execution_id, resolve_symbol=node_of),
        *(link for link in scip_index_to_call_edges(
            index, run_id=run.execution_id, resolve_symbol=node_of, namespaces_enclose=False)
          if not _is_type((link.meta or {})["scip_src_symbol"])),
    ]
    new = _links_to_add(edges, links)
    refused = node_of.ambiguity_report()
    if refused:
        log(refused)
    both, more = (len({(e.src, e.dst, e.edge_type) for e in some}) for some in (links, new))
    log(
        f"experimental: {run.toolchain['supplied_index'].split(', sha256')[0]}: {len(found)} declarations, "
        f"{len(found) - len(added)} already in the map and {len(added)} added; {both} links, "
        f"{both - more} already in the map and {more} added. No backend has been written for this tool; do not rely on the result")
    clock.read().stamp(run)
    run.nodes_emitted, run.edges_emitted = len(added), len(new)
    symbols.extend(added.values())
    edges.extend(new)
    analysis_runs.append(run.to_dict())


def _links_to_add(edges: Sequence[Edge], links: Sequence[Edge]) -> List[Edge]:
    """One link for each pair and type the map does not hold yet; the map's own
    gets the trial's name beside its first finder's."""
    held = {(edge.src, edge.dst, edge.edge_type): edge for edge in reversed(edges)}
    new: List[Edge] = []
    for link in links:
        key = (link.src, link.dst, link.edge_type)
        known = held.get(key)
        if known is None:
            link.origin = [TRIAL]
            new.append(link)
        elif TRIAL not in known.origin:
            known.origin = [*known.origin, TRIAL]
    return new


def _keep_what_can_be_placed(index: Any) -> None:
    """One document per file (a file compiled for two targets is described
    twice), its language left to the file's name (``C#`` and ``CPP`` are not
    hypergumbo's words, and scip-clang calls a C file C++), and no forward
    declaration, which the shared translation would read as a use."""
    seen: Set[str] = set()
    kept = []
    for document in index.documents:
        if document.relative_path in seen:
            continue
        seen.add(document.relative_path)
        document.language = ""
        occurrences = [o for o in document.occurrences if not o.symbol_roles & _FORWARD_DEFINITION]
        del document.occurrences[:]
        document.occurrences.extend(occurrences)
        kept.append(document)
    del index.documents[:]
    index.documents.extend(kept)


def _is_declaration(scip_symbol: str) -> bool:
    return not is_local_symbol(scip_symbol) and _leaf(scip_symbol) is not None


def _is_type(scip_symbol: str) -> bool:
    leaf = _leaf(scip_symbol)
    return leaf is not None and leaf.kind is DescriptorKind.TYPE


def _leaf(scip_symbol: str) -> Optional[Any]:
    """The last descriptor of a symbol that names a declaration, else None."""
    try:
        leaf = parse_scip_symbol(scip_symbol).descriptors[-1]
    except ValueError:
        return None
    return leaf if leaf.kind in _DECLARATIONS else None


def _place_of(symbol: Symbol) -> _Place:
    assert symbol.span is not None  # the shared translation places every record
    return symbol.path, symbol.span.start_line, symbol.span.start_col, _moniker(symbol)


def _moniker(symbol: Symbol) -> str:
    return str((symbol.meta or {})["scip_symbol"])


def _paired(index: Any, symbols: Sequence[Symbol], repo_root: Path) -> Mapping[_Place, Symbol]:
    """Each definition's built-in record, where there is exactly one, with the
    record's extent written on the definition."""
    types = type_like_kind_names()
    paths = {document.relative_path for document in index.documents}
    by_path: Dict[str, List[Tuple[Symbol, Span]]] = {}
    for symbol in symbols:
        if symbol.path in paths and symbol.span is not None and symbol.kind != "file":
            by_path.setdefault(symbol.path, []).append((symbol, symbol.span))
    claims: Dict[_Place, Tuple[Symbol, Span, Any]] = {}
    for document in index.documents:
        records = by_path.get(document.relative_path)
        if not records:
            continue
        lines = (repo_root / document.relative_path).read_bytes().split(b"\n")
        for occurrence in document.occurrences:
            leaf = _leaf(occurrence.symbol) if (
                occurrence.symbol_roles & _DEFINITION and not is_local_symbol(occurrence.symbol)
                and len(occurrence.range) == 3) else None
            if leaf is None:
                continue
            line, start, end = occurrence.range
            # The word in the source too: a constructor is ``.ctor`` in C#.
            names = {leaf.name}.union(*(texts_at(lines, (line, start, end), units) for units in (1, 2)))
            record = _innermost([
                (one, span) for one, span in records
                if span.start_line <= line + 1 <= span.end_line
                and (one.kind in types) == _is_type(occurrence.symbol)
                and _last_word(one) in names
            ])
            if record is not None:
                claims[(document.relative_path, line + 1, start, occurrence.symbol)] = *record, occurrence
    claimed = Counter(one.id for one, _span, _occurrence in claims.values())
    paired: Dict[_Place, Symbol] = {}
    for place, (one, span, occurrence) in claims.items():
        if claimed[one.id] == 1:
            paired[place] = one
            if not occurrence.enclosing_range:
                occurrence.enclosing_range.extend(
                    (span.start_line - 1, span.start_col, span.end_line - 1, span.end_col))
    kinds = {name.lower(): value for name, value in symbol_information_kind_values().items()}
    record_of = {(path, symbol): one for (path, _line, _column, symbol), one in paired.items()}
    for document in index.documents:
        for information in document.symbols:
            built_in = record_of.get((document.relative_path, information.symbol))
            if built_in is not None and not information.kind:
                information.kind = kinds.get(built_in.kind, 0)
    return paired


def _last_word(symbol: Symbol) -> str:
    separator = separator_for_language(symbol.language or "")
    return symbol.name.rsplit(separator, 1)[-1] if separator else symbol.name


def _innermost(records: Sequence[Tuple[Symbol, Span]]) -> Optional[Tuple[Symbol, Span]]:
    """The one record of fewest lines, or None when there is none or a tie."""
    sizes = [span.end_line - span.start_line for _one, span in records]
    if not sizes or sizes.count(min(sizes)) > 1:
        return None
    return records[sizes.index(min(sizes))]
