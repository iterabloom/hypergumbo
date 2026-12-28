# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every occurrence of a SCIP index, by the token it sits on: the site table.

WHY. A semantic backend's own edges (:mod:`.calls`) are sourced at the
innermost Definition its index models. The syntax arm of the same language
attributes a call to the declaration it models, which can be finer (an
anonymous callback, an object-literal method) or one the index has none for
(top-level code). Both arms record where the callee's NAME token is
(``Edge.meta["callee_token"]``), and the site-resolution linker asks this
table what the index references at exactly that token. The table is what an
analyzer hands over for it (``AnalysisResult.site_references``); nothing
else in the index survives the analyzer.

WHAT IT HOLDS. Per Document path, per token start ``(line, column)`` in the
unit of ``callee_token`` (line 1-indexed, column in UTF-8 bytes; the
emitter's translation supplies ``site_position``, :data:`.calls.SitePosition`),
one entry for EVERY occurrence starting there: a :class:`SiteTarget` when the
occurrence references a symbol the translation minted an in-repository
record for; a :class:`LibraryTarget` when the translation names what the
token references OUTSIDE the repository (``library_of``, below); else
``None`` -- a local, a parameter or another symbol whose record was dropped,
an ambiguous moniker, an outside reference the translation gives no name,
and any Definition occurrence. The ``None`` entries are kept on purpose: a
reader counts them, so a token that references two things (a method of a
union type's two members) or something that is not a record is not read as
naming one record.

OUTSIDE THE REPOSITORY. An index names where a library member is DECLARED,
often in several declarations for one token (an overload in two library
files, an interface merged with a value). What code calls there is one
thing, and saying what is the translation's knowledge of its producer: it
is asked once per token, with every symbol at the token that names no
record (``library_of``), and its one answer is the entry of each of those
occurrences. A reader that finds one and the same :class:`LibraryTarget` in
every entry of a token knows the token names that library member and
nothing else. The merge pass reads it to fill the module a syntax arm's
call left unstated (ADR-0057 section 15.8).

The record is named by its file and its moniker (``meta["scip_symbol"]``),
not by its node id: the merge pass that runs before the linkers re-mints a
paired record's id, and keeps the moniker on the merged node.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from ..ir import Symbol
from .calls import SitePosition, _parse_range
from .descriptor import is_local_symbol

_ROLE_DEFINITION = 0x01


@dataclass(frozen=True)
class SiteTarget:
    """The in-repository record an occurrence references."""

    path: str  # axis: free-text — the record's repository-relative file, as Symbol.path
    moniker: str  # axis: free-text — the SCIP symbol string, as the record's meta["scip_symbol"]


@dataclass(frozen=True)
class LibraryTarget:
    """What a token references outside the repository, as code names it."""

    module: str  # axis: free-text — the module, global or type a call of it is written against, as ExternalRef.module_path
    name: str  # axis: free-text — the member's name, as ExternalRef.name
    run_id: str  # axis: identity


SiteEntry = Optional[Union[SiteTarget, LibraryTarget]]

#: Document path -> token start -> one entry per occurrence starting there.
SiteTable = Dict[str, Dict[Tuple[int, int], Tuple[SiteEntry, ...]]]

#: ``record_of(moniker, document)``: the record a moniker names, read in that
#: Document, or ``None``.
RecordOf = Callable[[str, str], Optional[Symbol]]


#: ``library_of(document, token, symbols)``: what the token references
#: outside the repository, given every symbol at it that names no record
#: (in occurrence order), or ``None``.
LibraryOf = Callable[[str, Tuple[int, int], Sequence[str]], Optional[LibraryTarget]]


def site_references(
    index: Any, *, record_of: RecordOf, site_position: SitePosition,
    library_of: Optional[LibraryOf] = None,
) -> SiteTable:
    """The site table of ``index`` (module docstring)."""
    table: SiteTable = {}
    for doc in index.documents:
        sites: Dict[Tuple[int, int], List[SiteEntry]] = {}
        unrecorded: Dict[Tuple[int, int], List[Tuple[int, str]]] = {}
        for occ in doc.occurrences:
            span = _parse_range(list(occ.range))
            if span is None:
                continue
            key = site_position(doc.relative_path, span[0], span[1])
            entries = sites.setdefault(key, [])
            target: Optional[SiteTarget] = None
            if not occ.symbol_roles & _ROLE_DEFINITION and not is_local_symbol(occ.symbol):
                record = record_of(occ.symbol, doc.relative_path)
                if record is not None:
                    target = SiteTarget(path=record.path, moniker=occ.symbol)
                else:
                    unrecorded.setdefault(key, []).append((len(entries), occ.symbol))
            entries.append(target)
        if library_of is not None:
            for key, found in unrecorded.items():
                library = library_of(doc.relative_path, key, [symbol for _, symbol in found])
                if library is not None:
                    for position, _ in found:
                        sites[key][position] = library
        table[doc.relative_path] = {key: tuple(refs) for key, refs in sites.items()}
    return table
