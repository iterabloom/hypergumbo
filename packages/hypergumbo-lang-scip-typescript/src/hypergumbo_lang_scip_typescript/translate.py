# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP → hypergumbo IR for scip-typescript output.

The shared importer (``hypergumbo_core.scip``) does the translation. This
module prepares the index for it and tidies what comes out, for seven things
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
   The file is already the syntax arm's file node. No edge is sourced at a
   namespace, and not only because its record is gone: the shared ingest is
   asked to take no namespace as an encloser (``namespaces_enclose=False``),
   so a reference in top-level code has no enclosing declaration in the
   index, and the shared rule is to skip it rather than name a caller that
   is not one. Nor is a type the encloser of a reference in its body
   (``types_enclose_members=False``): the indexer gives a field, an
   accessor, a signature and an enum member no extent, so the type of a
   field (``inner: IService``), a getter's body and a class-field arrow
   would otherwise be the class's own references. They sit in a member whose
   end the index does not give, and are skipped; the class keeps its header.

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

7. **Heritage the kinds cannot name.** TypeScript lets a class
   ``implements`` a class, so the descriptor's kinds cannot say whether a
   heritage name is extended or implemented, and the indexer writes no
   Relationship for ``interface IDerived extends IBase``. The shared
   :func:`hypergumbo_core.scip.edges.absorb_heritage_references` is given
   the source text (the lines :class:`ByteColumns` reads), so the keyword
   before a heritage token names the edge, and a heritage token with no
   Relationship becomes that keyword's edge on the declaration's name line.
   A type argument or a constraint in the header stays a reference. Without
   the repository root the text is absent, and such a token stays a
   reference.

Only edges between two in-repository records are kept: a reference to a
library or dependency declaration names no node here.

WHERE A CALL'S NAME IS. Each ``calls`` edge carries ``meta["callee_token"]``,
the position of the referencing token, in the unit the syntax arm uses
(UTF-8 bytes from the start of the line), so the two arms' accounts of one
call name one token. The indexer counts columns in UTF-16 code units (the
TypeScript compiler's unit; ``Document.position_encoding`` is left unset),
which differs from bytes on a line with a character outside ASCII before
the token: :class:`ByteColumns` reads the line from the file and converts.
Without the repository root, or for a file it cannot read, the column is
the indexer's as it stands.

WHAT THE INDEX REFERENCES AT EACH TOKEN. Given ``sites``, the translation
also fills the site table (:mod:`hypergumbo_core.scip.sites`): every
occurrence at every token, with the record it references when it references
one of this arm's records. The analyzer hands it over
(``AnalysisResult.site_references``) for the site-resolution linker, which
answers the syntax arm's unresolved calls from it. Its positions are in the
same unit as ``callee_token``.
"""
from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from hypergumbo_core.analyze.base import make_symbol_id
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from hypergumbo_core.scip.edges import absorb_heritage_references, scip_index_to_edges
from hypergumbo_core.scip.index import scip_index_to_symbols, symbol_information_kind_values
from hypergumbo_core.scip.read import read_index
from hypergumbo_core.scip.resolve import MonikerResolver
from hypergumbo_core.scip.sites import SiteTable, site_references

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


def utf16_to_byte_column(line: str, column: int) -> int:
    """The UTF-8 byte offset in ``line`` of the UTF-16 code unit offset ``column``.

    A character outside the Basic Multilingual Plane is two code units and
    four bytes. An offset past the line's end is counted past it as ASCII.
    """
    if line.isascii():
        return column
    units = 0
    for index, char in enumerate(line):
        if units >= column:
            return len(line[:index].encode("utf-8"))
        units += 2 if ord(char) > 0xFFFF else 1
    return len(line.encode("utf-8")) + (column - units)


class ByteColumns:
    """``(document, line, UTF-16 column) -> (1-indexed line, UTF-8 byte column)``.

    Reads each Document's file under ``repo_root`` once, on the first position
    asked of it; lines are split at ``\\n`` as the syntax arm counts them.
    """

    def __init__(self, repo_root: Optional[Path]) -> None:
        self._root = repo_root
        self._lines: Dict[str, Optional[List[str]]] = {}

    def lines(self, document: str) -> Optional[List[str]]:
        """The document's lines, or ``None`` when it cannot be read."""
        return self._read(document)

    def _read(self, document: str) -> Optional[List[str]]:
        if document not in self._lines:
            lines: Optional[List[str]] = None
            if self._root is not None:
                try:
                    lines = (self._root / document).read_text(
                        encoding="utf-8", errors="replace").split("\n")
                except OSError:
                    lines = None
            self._lines[document] = lines
        return self._lines[document]

    def __call__(self, document: str, line: int, column: int) -> Tuple[int, int]:
        lines = self._read(document)
        if lines is not None and 0 <= line < len(lines):
            column = utf16_to_byte_column(lines[line], column)
        return line + 1, column


def translate_scip_typescript_to_hg(
    scip_bytes: bytes, *, run_id: str,
    log: Optional[Callable[[str], None]] = None,
    repo_root: Optional[Path] = None,
    sites: Optional[SiteTable] = None,
) -> Tuple[List[Symbol], List[Edge]]:
    """Parse ``scip_bytes`` and return ``(symbols, edges)``.

    ``scip_bytes`` may be several runs' bytes concatenated: protobuf reads
    them as one index. ``log`` receives one line when edge endpoints were
    refused as ambiguous (an in-repository symbol string that names several
    records resolves in the referencing Document or not at all).

    ``run_id`` is the analyzer's own run: every Symbol and Edge names it, so
    the artifact's provenance resolves to a serialized run. ``repo_root`` is
    where the indexed files are read to give a token's column in bytes
    (module docstring).
    """
    index = read_index(scip_bytes)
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
    columns = ByteColumns(repo_root)
    edges.extend(scip_index_to_call_edges(
        index, run_id=run_id, resolve_symbol=internal_of, site_position=columns,
        namespaces_enclose=False, types_enclose_members=False,
    ))
    edges = absorb_heritage_references(index, edges, lines_of=columns.lines)
    if sites is not None:
        # A resolver of its own: the edges' resolver counts what it refused,
        # and the report says how many edge endpoints that was.
        record_by_id = {symbol.id: symbol for symbol in symbols}
        record_id = MonikerResolver(symbols, same_unit=same_package)

        def record_of(moniker: str, document: str) -> Optional[Symbol]:
            found = record_id(moniker, document)
            return record_by_id.get(found) if found is not None else None

        sites.update(site_references(index, record_of=record_of, site_position=columns))
    report = internal_of.ambiguity_report()
    if report is not None and log is not None:
        log(report)
    return symbols, edges
