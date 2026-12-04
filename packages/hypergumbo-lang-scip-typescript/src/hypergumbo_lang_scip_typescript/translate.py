# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP → hypergumbo IR for scip-typescript output.

The shared importer (``hypergumbo_core.scip``) does the translation. This
module prepares the index for it and tidies what comes out, for six things
scip-typescript 0.4.0 does that the other SCIP producers do not.

1. **One file, several documents** (:func:`keep_first_document_per_path`).
   A file that several projects include is written once per project, and
   the copies can differ in which library declaration an outside name
   resolves to, because compiler options differ per project. The first copy
   is kept: the invoker lists the repository's projects shallowest first, so
   the root project's reading of a file wins. An in-repository symbol's
   string comes from the file's nearest ``package.json``, not from the
   project, so references between files agree whichever copy is kept.

   The same holds for two PACKAGES of one name and version in one
   repository (:func:`package_roots`): their files share symbol strings, and
   a reference is read against its own package's records.

2. **One declaration, several Definitions**
   (:func:`keep_last_definition_per_symbol`): the signatures of an
   overloaded function and its implementation. One is kept.

3. **No declared kind** (:func:`declare_kinds`). ``SymbolInformation.kind``
   is unset on every symbol, and the descriptor suffix cannot tell a class
   from an interface, an enum or a type alias (all ``#``), nor a function
   bound to a ``const`` from any other variable (both ``.``). The indexer
   does state the construct, as the first word of the hover text it puts in
   ``documentation`` (``interface Foo``, ``(method) run(): void``,
   ``var f: () => void``), and an accessor says ``<get>`` or ``<set>`` in
   its name. That is read into the kind slot before the
   importer runs, so symbols get the kind and a reference to a function is
   a ``calls`` edge, as for a producer that declares kinds. A ``var`` is a
   function when the indexer gave its definition an extent, which it does
   exactly when the initializer is a function expression. A word this
   module does not know leaves the slot unset, and the descriptor decides.

4. **Symbols the syntax arm never models** (:data:`DROPPED_KINDS`): one per
   parameter, per type parameter and per property of an object literal
   (``name0:``), and one namespace per file. They could pair with nothing.
   The file is already the syntax arm's file node, and with the namespace
   gone no edge is sourced at one: a reference in top-level code has no
   enclosing declaration in the index, and the shared rule is to skip it
   rather than name a caller that is not one.

5. **Names in angle brackets** (:func:`_declared_name`): ``<constructor>``,
   ``<get>size``, ``<set>size``. The declaration is ``constructor`` and
   ``size``; that is the name the record carries.

6. **A function bound to a name on an earlier line.** For
   ``const f =`` followed by the arrow function on the next line, the name
   token is outside the function's extent, and the syntax arm's item is the
   function. The record is then placed at the first line of the extent the
   indexer gave, so the merge pass's token-inside-item test finds the item.
   (The resolver reads a record's position only where one document defines
   a symbol string more than once; such a record, moved, is not found and
   its edges are dropped as ambiguous, never bound to another record.)

Only edges between two in-repository records are kept: a reference to a
library or dependency declaration names no node here.
"""
from __future__ import annotations

import dataclasses
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from hypergumbo_core.analyze.base import make_symbol_id
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from hypergumbo_core.scip.edges import scip_index_to_edges
from hypergumbo_core.scip.index import scip_index_to_symbols, symbol_information_kind_values
from hypergumbo_core.scip.resolve import MonikerResolver

#: Symbol kinds the importer mints for descriptors the syntax arm never models.
DROPPED_KINDS = frozenset({"parameter", "type_parameter", "declaration", "namespace"})

#: The generated protobuf module carries no type information; read it as Any
#: (the same accommodation the other translations make).
_generated: Any = scip_pb2

_ROLE_DEFINITION = 0x01

#: The construct word that opens the indexer's hover text -> the SCIP kind
#: it states. ``(property)`` is ``Field``: the syntax arm calls a class or
#: interface member a field, and ``Property`` would only record a
#: difference of vocabulary.
_SCIP_CONSTRUCT_OF_HOVER_WORD: Dict[str, str] = {
    "class": "Class",
    "interface": "Interface",
    "enum": "Enum",
    "type": "TypeAlias",
    "function": "Function",
    "constructor": "Constructor",
    "(method)": "Method",
    "(property)": "Field",
    "(enum member)": "EnumMember",
}

#: An accessor says which it is in its own name; the hover text says ``get``
#: for a setter too when the property has both.
_SCIP_CONSTRUCT_OF_NAME_PREFIX: Dict[str, str] = {"<get>": "Getter", "<set>": "Setter"}

#: The importer's kind -> the syntax arm's word for the same construct, so
#: a record only this arm holds reads as the language's other records do.
_SYNTAX_ARM_KIND: Dict[str, str] = {"type_alias": "type"}

#: Hover words of a variable binding; whether it is a function is the extent's to say.
_VARIABLE_WORDS = frozenset({"var", "let", "const"})

#: Descriptor suffixes whose symbols are dropped whatever the hover says: a
#: ``(property)`` on a parameter or on an object-literal member is not a field
#: of any declaration the syntax arm has.
_NEVER_DECLARED = frozenset({
    DescriptorKind.PARAMETER, DescriptorKind.TYPE_PARAMETER,
    DescriptorKind.META, DescriptorKind.NAMESPACE,
})

_HOVER_WORD = re.compile(r"```ts\n(\([a-z ]+\)|[a-z]+)")

_ANGLE_PREFIX = re.compile(r"^<(?:get|set)>(?=.)")


def keep_first_document_per_path(index: Any) -> int:
    """Drop every Document after the first for its path; return how many."""
    seen: Set[str] = set()
    kept = []
    for doc in index.documents:
        if doc.relative_path in seen:
            continue
        seen.add(doc.relative_path)
        kept.append(doc)
    dropped = len(index.documents) - len(kept)
    if dropped:
        del index.documents[:]
        index.documents.extend(kept)
    return dropped


def keep_last_definition_per_symbol(index: Any) -> int:
    """Leave each symbol string one Definition per Document, the last; return how many went.

    An overloaded function or method is one declaration written as several
    signatures and then the implementation, and the indexer gives each a
    Definition occurrence and a record of its own under one symbol string.
    The syntax arm has one item, the implementation. Left as they are, the
    extra records pair with nothing, stand in the graph as further functions
    of the same name, and make every reference to the function ambiguous
    (one string, several records in the Document), so its edges are dropped.
    The last Definition is the implementation where there is one. Locals are
    left alone: the importer mints none.
    """
    removed = 0
    for doc in index.documents:
        last: Dict[str, int] = {}
        count: Dict[str, int] = {}
        for position, occ in enumerate(doc.occurrences):
            if occ.symbol_roles & _ROLE_DEFINITION and not is_local_symbol(occ.symbol):
                last[occ.symbol] = position
                count[occ.symbol] = count.get(occ.symbol, 0) + 1
        several = {symbol for symbol, n in count.items() if n > 1}
        if not several:
            continue
        occurrences = [
            occ for position, occ in enumerate(doc.occurrences)
            if not (occ.symbol in several and occ.symbol_roles & _ROLE_DEFINITION
                    and position != last[occ.symbol])
        ]
        removed += len(doc.occurrences) - len(occurrences)
        del doc.occurrences[:]
        doc.occurrences.extend(occurrences)
        final_record = {info.symbol: n for n, info in enumerate(doc.symbols)}
        records = [
            info for n, info in enumerate(doc.symbols)
            if info.symbol not in several or final_record[info.symbol] == n
        ]
        del doc.symbols[:]
        doc.symbols.extend(records)
    return removed


def package_roots(index: Any) -> Dict[str, str]:
    """Each Document's path -> the directory of the npm package it belongs to.

    A symbol string names its file by the path INSIDE the package
    (``npm starter 1.0.0 src/`app.ts`/``), so two packages of one name and
    version in one repository (a monorepo's examples, each a copy of one
    template) give two files one string. The Document's own path ends with
    that inside path; what is left in front is the package's directory, and
    a reference is read against the records of its own package
    (:class:`~hypergumbo_core.scip.resolve.MonikerResolver`, rule 3). A
    Document whose file symbol is missing or does not fit gets no entry
    (with no ``package.json`` above a file the indexer writes the file's
    absolute path as the inside path, which fits nothing).
    """
    roots: Dict[str, str] = {}
    for doc in index.documents:
        for occ in doc.occurrences:
            if not occ.symbol_roles & _ROLE_DEFINITION or is_local_symbol(occ.symbol):
                continue
            try:
                descriptors = parse_scip_symbol(occ.symbol).descriptors
            except ValueError:
                continue
            if not all(d.kind is DescriptorKind.NAMESPACE for d in descriptors):
                continue
            inside = "/".join(d.name for d in descriptors)
            if doc.relative_path == inside or doc.relative_path.endswith("/" + inside):
                roots[doc.relative_path] = doc.relative_path[: -len(inside)]
            break
    return roots


def indexed_paths(scip_bytes: bytes) -> Set[str]:
    """The repository-relative paths ``scip_bytes`` holds a Document for."""
    index = _generated.Index()
    index.ParseFromString(scip_bytes)
    return {doc.relative_path for doc in index.documents}


def _hover_word(sym_info: Any) -> Optional[str]:
    if not sym_info.documentation:
        return None
    match = _HOVER_WORD.match(sym_info.documentation[0])
    return match.group(1) if match else None


def declare_kinds(index: Any) -> None:
    """Fill each unset ``SymbolInformation.kind`` from the indexer's hover text."""
    values = symbol_information_kind_values()
    for doc in index.documents:
        with_extent = {
            occ.symbol for occ in doc.occurrences
            if occ.symbol_roles & _ROLE_DEFINITION and len(occ.enclosing_range)
        }
        for sym_info in doc.symbols:
            if sym_info.kind or is_local_symbol(sym_info.symbol):
                continue
            try:
                leaf = parse_scip_symbol(sym_info.symbol).descriptors[-1]
            except (ValueError, IndexError):
                continue
            if leaf.kind in _NEVER_DECLARED:
                continue
            word = _hover_word(sym_info)
            if leaf.name[:5] in _SCIP_CONSTRUCT_OF_NAME_PREFIX:
                kind = _SCIP_CONSTRUCT_OF_NAME_PREFIX[leaf.name[:5]]
            elif word in _VARIABLE_WORDS:
                kind = "Function" if sym_info.symbol in with_extent else "Variable"
            else:
                kind = _SCIP_CONSTRUCT_OF_HOVER_WORD.get(word or "", "")
            if kind:
                sym_info.kind = values[kind]


def _declared_name(name: str) -> str:
    """``<constructor>`` → ``constructor``; ``<get>size`` / ``<set>size`` → ``size``."""
    if name == "<constructor>":
        return "constructor"
    return _ANGLE_PREFIX.sub("", name)


def _placed(symbol: Symbol) -> Symbol:
    """``symbol`` under its declared name and the syntax arm's kind word, at
    the line the merge pass can pair."""
    name = _declared_name(symbol.name)
    kind = _SYNTAX_ARM_KIND.get(symbol.kind, symbol.kind)
    span = symbol.span
    item = (symbol.meta or {}).get("item_span")
    if item and span is not None and not item["start_line"] <= span.start_line <= item["end_line"]:
        span = Span(
            start_line=item["start_line"], end_line=item["start_line"],
            start_col=item["start_col"], end_col=item["start_col"],
        )
    if name == symbol.name and span is symbol.span and kind == symbol.kind:
        return symbol
    # The importer gives every record a span and a language.
    assert span is not None and symbol.language is not None
    return dataclasses.replace(symbol, name=name, span=span, kind=kind, id=make_symbol_id(
        symbol.language, symbol.path, span.start_line, span.end_line, name, kind,
    ))


def translate_scip_typescript_to_hg(
    scip_bytes: bytes, *, run_id: str,
    log: Optional[Callable[[str], None]] = None,
) -> Tuple[List[Symbol], List[Edge]]:
    """Parse ``scip_bytes`` and return ``(symbols, edges)``.

    ``scip_bytes`` may be several runs' bytes concatenated: protobuf reads
    them as one index. ``log`` receives one line when edge endpoints were
    refused as ambiguous (an in-repository symbol string that names several
    records resolves in the referencing Document or not at all).

    ``run_id`` is the analyzer's own run: every Symbol and Edge names it, so
    the artifact's provenance resolves to a serialized run.
    """
    index = _generated.Index()
    index.ParseFromString(scip_bytes)
    keep_first_document_per_path(index)
    keep_last_definition_per_symbol(index)
    declare_kinds(index)
    symbols = [
        _placed(symbol) for symbol in scip_index_to_symbols(index)
        if symbol.kind not in DROPPED_KINDS
    ]
    for symbol in symbols:
        symbol.origin_run_id = run_id

    roots = package_roots(index)

    def same_package(record_path: str, document: str) -> bool:
        root = roots.get(document)
        return root is not None and roots.get(record_path) == root

    internal_of = MonikerResolver(symbols, same_unit=same_package)
    edges: List[Edge] = []
    edges.extend(scip_index_to_edges(index, run_id=run_id, resolve_symbol=internal_of))
    edges.extend(scip_index_to_call_edges(index, run_id=run_id, resolve_symbol=internal_of))
    report = internal_of.ambiguity_report()
    if report is not None and log is not None:
        log(report)
    return symbols, edges
