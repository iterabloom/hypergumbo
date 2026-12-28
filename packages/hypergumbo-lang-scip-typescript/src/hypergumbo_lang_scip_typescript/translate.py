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
library or dependency declaration names no node here. What such a reference
names is said in the site table instead (WHAT A TOKEN NAMES OUTSIDE THE
REPOSITORY, below).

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

WHAT A TOKEN NAMES OUTSIDE THE REPOSITORY (:func:`name_library_token`). The
index names where a library member is DECLARED (``lib.dom.d.ts``,
``Console#log()``), often in several declarations for one token; code
writes ``console.log``, and so do the syntax arm and the I/O catalogue. The
site table's entry for such a token is one
:class:`~hypergumbo_core.scip.sites.LibraryTarget`, the module and name code
writes, which the merge pass gives to a call the syntax arm left without a
module (ADR-0057 section 15.8). The name:

- a member written directly on a global of the platform is named by that
  global (``console.log``, ``JSON.parse``, ``process.exit``,
  ``localStorage.setItem``), and one written on a value a package exports
  by the package. This needs the source text, to see that the two tokens
  are joined by ``.``, ``?.`` or ``!.``; without the repository root no
  receiver is read;
- any other member, a method or a property, is named by the type that
  declares it, the static side under the name code writes
  (``ArrayConstructor#isArray`` is ``Array.isArray``): ``Array.push``,
  ``Map.get``, ``WebSocket.send``; inside a module of the platform by that
  module (``fs.readFileSync``, ``net.Socket.write``,
  ``fs/promises.readFile``), inside a dependency by its package
  (``@types/react`` is ``react``), whose own namespaces are left out;
- a function, value or type of the global scope is its own module, as the
  catalogue rows a global function (``fetch.fetch``, ``Date.Date`` for
  ``new Date()``);
- a declared constructor names its type, in the type's module.

One token is one name: the declarations the index lists for it (an overload
in two library files, an interface merged with a value, ``window.fetch``
beside the global ``fetch``) are named together, by a declared constructor,
else by the receiver, else by a function of the global scope, else by the
first name in order. A token with any occurrence this arm cannot name so
(a local, a record of the repository, a symbol of a package the repository
itself defines symbols for) gets no name. A receiver written on another
line than its member is not read: that member is named by its type.
"""
from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from hypergumbo_core.analyze.base import make_symbol_id
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from hypergumbo_core.scip.edges import absorb_heritage_references, scip_index_to_edges
from hypergumbo_core.scip.index import scip_index_to_symbols, symbol_information_kind_values
from hypergumbo_core.scip.read import read_index
from hypergumbo_core.scip.resolve import MonikerResolver
from hypergumbo_core.scip.sites import LibraryTarget, SiteTable, site_references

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


def defining_packages(index: Any) -> Set[str]:
    """The npm package names the index holds a Definition under: the
    repository's own packages."""
    packages: Set[str] = set()
    for doc in index.documents:
        for occ in doc.occurrences:
            if not occ.symbol_roles & _ROLE_DEFINITION or is_local_symbol(occ.symbol):
                continue
            try:
                packages.add(parse_scip_symbol(occ.symbol).package_name)
            except ValueError:
                continue
    return packages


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


#: Packages whose declarations are the platform's: the language's own library
#: (``lib.*.d.ts``) and Node's.
_PLATFORM_PACKAGES = frozenset({"typescript", "@types/node"})

#: A namespace descriptor that is a file, not a declared namespace.
_SOURCE_FILE = re.compile(r"\.(?:d\.)?[cm]?[jt]sx?$")

_CONSTRUCTOR_NAME = "<constructor>"
_STATIC_SIDE = "Constructor"


@dataclasses.dataclass(frozen=True)
class Declared:
    """Where an outside symbol is declared, in the names code writes.

    ``scope`` is the module or namespaces: ``("fs",)`` for a member of the
    ambient module ``"fs"`` (``node:`` taken off), ``()`` for the global
    scope, ``("Intl",)`` for a namespace of it, ``("react",)`` for a
    dependency (its package, ``@types/`` taken off; a namespace the package
    declares is not part of the name). ``types`` are the enclosing types,
    the platform's static sides under the name code writes
    (``ArrayConstructor`` is ``Array``). ``kind`` is ``method`` (a method
    or function), ``value``, ``type`` or ``namespace`` (one a declaration
    file declares: ``Intl``, and the ``setTimeout`` Node merges with the
    function; never a file or an ambient module).
    """

    scope: Tuple[str, ...]
    types: Tuple[str, ...]
    name: str
    kind: str
    platform_global: bool
    package: str


def _package_module(package: str) -> str:
    """The module a dependency's declarations are imported from:
    ``@types/react`` is ``react``, ``@types/babel__core`` is ``@babel/core``."""
    if not package.startswith("@types/"):
        return package
    bare = package[len("@types/"):]
    scope, joined, rest = bare.partition("__")
    return f"@{scope}/{rest}" if joined else bare


_DECLARED_KIND = {
    DescriptorKind.METHOD: "method", DescriptorKind.TERM: "value", DescriptorKind.TYPE: "type",
    DescriptorKind.NAMESPACE: "namespace",
}


def declared(symbol: str) -> Optional[Declared]:
    """:class:`Declared` for a method, function, value, type or declared
    namespace symbol of a file, under namespaces and types only; else None."""
    try:
        parsed = parse_scip_symbol(symbol)
    except ValueError:
        return None
    descriptors = parsed.descriptors
    if not descriptors or descriptors[-1].kind not in _DECLARED_KIND:
        return None
    slot = descriptors[:-1]
    kinds = [d.kind for d in slot]
    types = kinds.count(DescriptorKind.TYPE)
    spaces = len(kinds) - types
    if (kinds[:spaces] != [DescriptorKind.NAMESPACE] * spaces
            or kinds[spaces:] != [DescriptorKind.TYPE] * types):
        return None
    names = [d.name for d in slot[:spaces]]
    files = [i for i, name in enumerate(names) if _SOURCE_FILE.search(name)]
    if not files:
        return None
    platform = parsed.package_name in _PLATFORM_PACKAGES
    ambient: Optional[str] = None
    namespaces: List[str] = []
    in_global = False
    for name in names[files[-1] + 1:]:
        if name == "global":
            ambient, namespaces, in_global = None, [], True
        elif name[:1] in ("\"", "'"):
            ambient, namespaces = name[1:-1].removeprefix("node:"), []
        else:
            namespaces.append(name)
    if ambient is not None:
        scope = (ambient, *namespaces)
    elif platform or in_global:
        scope = tuple(namespaces)
    else:
        scope = (_package_module(parsed.package_name),)
    def as_written(type_name: str) -> str:
        if platform and type_name.endswith(_STATIC_SIDE) and type_name != _STATIC_SIDE:
            return type_name[: -len(_STATIC_SIDE)]
        return type_name

    kind = _DECLARED_KIND[descriptors[-1].kind]
    name = descriptors[-1].name
    if kind == "namespace" and (name == "global" or name[:1] in ("\"", "'")):
        return None  # the global scope or an ambient module, not a namespace in one
    return Declared(
        scope=scope, types=tuple(as_written(d.name) for d in slot[spaces:]),
        name=as_written(name) if kind == "type" else name, kind=kind,
        platform_global=ambient is None and (platform or in_global),
        package=parsed.package_name,
    )


def written_owner(value: Declared) -> Optional[str]:
    """The module a member call written ON ``value`` is named by: a global of
    the platform by its own name (``console``, ``Intl.DateTimeFormat``), a
    value a dependency exports by the package. None for a property of a type
    and for a member of a platform module (``fs.promises``: the member's own
    declaration names the module)."""
    if value.kind != "value" or value.types:
        return None
    if value.platform_global:
        return ".".join((*value.scope, value.name))
    if value.package in _PLATFORM_PACKAGES:
        return None
    return ".".join(value.scope)


def _named(member: Declared) -> Tuple[str, str]:
    """``(module, name)`` of a declaration by where it is declared: a
    declared constructor names its type, in the type's module; anything
    declared in the global scope is its own module."""
    if member.name == _CONSTRUCTOR_NAME and member.types:
        owner, name = (*member.scope, *member.types[:-1]), member.types[-1]
    else:
        owner, name = (*member.scope, *member.types), member.name
    return ".".join(owner) or name, name


def name_library_token(
    members: Sequence[Declared], receiver: Optional[str],
) -> Tuple[str, str]:
    """``(module, name)`` of the ONE thing a token names, given the
    declarations the index lists for it and the module it is written on
    (None when no receiver was read): a declared constructor's type, else a
    member by its receiver, else a function, value or type of the global
    scope, else the first name in order."""
    constructors = sorted(
        _named(member) for member in members
        if member.name == _CONSTRUCTOR_NAME and member.types)
    if constructors:
        return constructors[0]
    named = sorted(_named(member) for member in members)
    if receiver is not None and any(member.types for member in members):
        return receiver, named[0][1]
    own_module = [found for found in named if found[0] == found[1]]
    return (own_module or named)[0]


def _token(occurrence: Any) -> Optional[Tuple[int, int, int]]:
    """``(line, start, end)`` of an occurrence on one line, else None."""
    span = list(occurrence.range)
    if len(span) == 3:
        return span[0], span[1], span[2]
    if len(span) == 4 and span[0] == span[2]:
        return span[0], span[1], span[3]
    return None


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


_MEMBER_ACCESS = {b".": 1, b"?.": 2, b"!.": 2}


def written_receivers(
    index: Any, owner_of: Callable[[str], Optional[str]], columns: ByteColumns,
) -> Dict[Tuple[str, int, int], str]:
    """``(document, line, byte column of a member token) -> the module the
    member is written on``, for each token ``owner_of`` names an owner for
    that is followed on its line by ``.``, ``?.`` or ``!.``. The position is
    in the unit of ``callee_token``. A document whose text cannot be read
    gives nothing."""
    table: Dict[Tuple[str, int, int], str] = {}
    for doc in index.documents:
        lines = columns.lines(doc.relative_path)
        if lines is None:
            continue
        for occ in doc.occurrences:
            if occ.symbol_roles & _ROLE_DEFINITION or is_local_symbol(occ.symbol):
                continue
            owner = owner_of(occ.symbol)
            token = _token(occ)
            if owner is None or token is None or not 0 <= token[0] < len(lines):
                continue
            text = lines[token[0]]
            end = utf16_to_byte_column(text, token[2])
            after = text.encode("utf-8")[end:end + 2]
            gap = _MEMBER_ACCESS.get(after[:1]) or _MEMBER_ACCESS.get(after)
            if gap is not None:
                table.setdefault((doc.relative_path, token[0] + 1, end + gap), owner)
    return table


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

        own_packages = defining_packages(index)
        found: Dict[str, Optional[Declared]] = {}

        def outside_of(scip_symbol: str) -> Optional[Declared]:
            """What ``scip_symbol`` declares when the repository does not: a
            symbol of a package the index defines symbols for is the
            repository's own, whether or not this index holds its file."""
            if scip_symbol not in found:
                value = None if internal_of.defines(scip_symbol) else declared(scip_symbol)
                if value is not None and value.package in own_packages:
                    value = None
                found[scip_symbol] = value
            return found[scip_symbol]

        def owner_of(scip_symbol: str) -> Optional[str]:
            value = outside_of(scip_symbol)
            return written_owner(value) if value is not None else None

        receivers = written_receivers(index, owner_of, columns)

        def library_of(
            document: str, token: Tuple[int, int], scip_symbols: Sequence[str],
        ) -> Optional[LibraryTarget]:
            members = [outside_of(scip_symbol) for scip_symbol in scip_symbols]
            if any(member is None for member in members):
                return None
            module, name = name_library_token(
                [member for member in members if member is not None],
                receivers.get((document, *token)))
            return LibraryTarget(module=module, name=name, run_id=run_id)

        sites.update(site_references(
            index, record_of=record_of, site_position=columns, library_of=library_of))
    report = internal_of.ambiguity_report()
    if report is not None and log is not None:
        log(report)
    return symbols, edges
