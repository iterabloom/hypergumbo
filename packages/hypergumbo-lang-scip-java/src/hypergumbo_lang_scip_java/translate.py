# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP → hypergumbo IR for scip-java output.

The shared importer (``hypergumbo_core.scip``) does the translation. This
module prepares the index for it, for four things scip-java 0.14.2 does that
the other SCIP producers do not.

1. **Positions in the typed fields** (:func:`adopt_typed_ranges`). scip-java
   writes every position in the newer typed fields of an ``Occurrence``
   (``single_line_range`` = 8, ``multi_line_range`` = 9,
   ``single_line_enclosing_range`` = 10, ``multi_line_enclosing_range`` = 11)
   and leaves the deprecated ``repeated int32 range`` empty. The vendored
   ``scip.proto`` predates those fields, so protobuf keeps them as unknown
   fields and the importer sees no position at all ("SCIP range must have 3
   or 4 elements; got 0" on every occurrence of the feasibility run's
   index). They are copied into ``range`` / ``enclosing_range``, which is
   what the schema says they are equivalent to. An occurrence that still has
   no range afterwards is dropped (:func:`drop_unplaced_occurrences`).

2. **Parameters are global symbols in Kotlin** (``Circle#`<init>`().(radius)``),
   **and so is a try-with-resources variable in Java** (``A#f().c.``, a term
   under a method: jedis has 561). The syntax arms never model either; their
   records and Definitions are removed before anything else reads the
   Document, as the TypeScript translation drops its parameters. Left in, a
   resource variable becomes a declaration whose enclosing range holds the
   try block, so the calls in that block are attributed to the variable
   instead of the method.

3. **Members the compiler generates share a declaration's position**
   (:func:`collapse_generated_members`). The Kotlin compiler gives a
   property its getter (``getRadius()``) and a data class's ``component1()``
   at the property's name; a class its implicit constructor, a data class's
   ``equals`` / ``hashCode`` / ``toString``, an ``object``'s ``INSTANCE``, at
   the class's name; javac gives a class with no constructor its default one
   there too. None is in the source, and the syntax arm has one item where
   the index has several records, so all but the first would be ambiguous
   claimants of one item. Among the Definitions at one exact position the
   first in document order is kept (the class, the property), and every
   reference to the others is rewritten to it, so a use of ``radius`` read
   through its getter is a reference to the property, and ``Client()`` of a
   class with no declared constructor is a reference to the class. One
   exception: a CONSTRUCTOR that has an extent of its own (a Kotlin primary
   constructor's parameter list, ``class Circle(private val radius:
   Double)``) is written in the source and is kept, so a construction is a
   ``calls`` edge to the constructor (WI-bajik's question).

4. **Constructors are named ``<init>``**, the JVM's name. It is kept: the
   syntax arms name a constructor ``Circle.Circle`` (Java) and
   ``Circle.constructor`` (Kotlin), and the shared JVM merge key
   (:func:`hypergumbo_lang_mainstream.jvm_merge_key.jvm_member_key`) reads
   all three as one constructor key, distinct from the class's own name, so a
   class and its constructor never claim each other's item.

5. **One flag for every supertype** (:func:`label_extension`). SCIP marks
   ``class B extends A``, ``interface J extends I`` and ``class C
   implements I`` alike with ``is_implementation``, which the shared
   importer reads as ``implements``. The java and kotlin analyzers and the
   inheritance-linker say ``extends`` when the supertype is a class, or an
   interface extended by an interface; so does this translation. Left as
   ``implements``, jedis's 462 class-to-class edges stood beside the syntax
   arm's ``extends`` on the same pairs, and the inheritance-linker, seeing
   the pair linked, dropped its own ``extends`` for 125 of them.

Kinds are the producer's own: scip-java declares ``SymbolInformation.kind``
on every global symbol (Class, Interface, Method, StaticMethod, Constructor,
Field, Property, ...), so a reference to a method or constructor is a
``calls`` edge by the shared rule. One is corrected
(:func:`declare_top_level_functions`): a Kotlin top-level ``fun`` is
declared a Method, and is a function to the syntax arm and to the shared
chain rule.

Only edges between two in-repository records are kept: a reference to the
JDK, the Kotlin standard library or a dependency names no node here.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from google.protobuf import unknown_fields

from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from hypergumbo_core.scip.edges import scip_index_to_edges
from hypergumbo_core.scip.index import scip_index_to_symbols, symbol_information_kind_values
from hypergumbo_core.scip.resolve import MonikerResolver

#: The generated protobuf module carries no type information; read it as Any
#: (the same accommodation the other translations make).
_generated: Any = scip_pb2

_ROLE_DEFINITION = 0x01

#: Typed-range field number -> (the deprecated field it stands for, its
#: integer count). SingleLineRange is ``line, start_character,
#: end_character``; MultiLineRange ``start_line, start_character, end_line,
#: end_character``; both 0-based, as the deprecated arrays are.
_TYPED_RANGE_FIELDS: Dict[int, Tuple[str, int]] = {
    8: ("range", 3),
    9: ("range", 4),
    10: ("enclosing_range", 3),
    11: ("enclosing_range", 4),
}

_WIRE_LENGTH_DELIMITED = 2

_CONSTRUCTOR_KIND = symbol_information_kind_values()["Constructor"]

#: Descriptor suffixes whose records are removed before translation.
_NEVER_DECLARED = frozenset({DescriptorKind.PARAMETER, DescriptorKind.TYPE_PARAMETER})


def _varint_fields(data: bytes) -> Dict[int, int]:
    """``field number -> value`` of a message whose fields are all varints."""
    values: Dict[int, int] = {}
    position = 0

    def varint() -> int:
        nonlocal position
        value = shift = 0
        while True:
            byte = data[position]
            position += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value

    while position < len(data):
        key = varint()
        values[key >> 3] = varint()
    return values


def adopt_typed_ranges(index: Any) -> int:
    """Copy each occurrence's typed range fields into the deprecated arrays; return how many.

    The schema gives the typed field precedence when both are set, so it
    overwrites. A typed message whose bytes are not the varints the schema
    defines raises ``IndexError`` here rather than inventing a position.
    """
    adopted = 0
    for doc in index.documents:
        for occ in doc.occurrences:
            for unknown in unknown_fields.UnknownFieldSet(occ):
                target = _TYPED_RANGE_FIELDS.get(unknown.field_number)
                if target is None or unknown.wire_type != _WIRE_LENGTH_DELIMITED:
                    continue
                name, count = target
                values = _varint_fields(unknown.data)
                array = getattr(occ, name)
                del array[:]
                array.extend(values.get(number, 0) for number in range(1, count + 1))
                adopted += 1
    return adopted


def drop_unplaced_occurrences(index: Any) -> int:
    """Remove every occurrence with no range; return how many went."""
    dropped = 0
    for doc in index.documents:
        placed = [occ for occ in doc.occurrences if len(occ.range)]
        if len(placed) != len(doc.occurrences):
            dropped += len(doc.occurrences) - len(placed)
            del doc.occurrences[:]
            doc.occurrences.extend(placed)
    return dropped


def _declared_in_a_method(symbol: str) -> bool:
    """Whether ``symbol`` is a parameter, a type parameter or a term a method owns."""
    try:
        descriptors = parse_scip_symbol(symbol).descriptors
        leaf = descriptors[-1].kind
    except (ValueError, IndexError):
        return False
    if leaf in _NEVER_DECLARED:
        return True
    return (leaf is DescriptorKind.TERM and len(descriptors) >= 2
            and descriptors[-2].kind is DescriptorKind.METHOD)


def drop_parameters_and_locals(index: Any) -> int:
    """Remove the records and Definitions of the names a method declares; return how many records.

    Those are parameters, type parameters and terms whose owner is a method
    (a try-with-resources variable). References to them stay and resolve to
    no record, so they yield no edge.
    """
    removed = 0
    for doc in index.documents:
        gone = {
            info.symbol for info in doc.symbols
            if not is_local_symbol(info.symbol) and _declared_in_a_method(info.symbol)
        }
        if not gone:
            continue
        kept = [info for info in doc.symbols if info.symbol not in gone]
        removed += len(doc.symbols) - len(kept)
        del doc.symbols[:]
        doc.symbols.extend(kept)
        occurrences = [
            occ for occ in doc.occurrences
            if not (occ.symbol in gone and occ.symbol_roles & _ROLE_DEFINITION)
        ]
        del doc.occurrences[:]
        doc.occurrences.extend(occurrences)
    return removed


def collapse_generated_members(index: Any) -> Dict[str, str]:
    """Fold generated members into the declaration at their position; return the rewrites.

    Returns ``{removed symbol string: kept symbol string}``. Every occurrence
    in the index naming a removed string is rewritten to the kept one, and
    the removed records and their Definitions are gone.
    """
    kinds = {info.symbol: info.kind for doc in index.documents for info in doc.symbols}
    rewrite: Dict[str, str] = {}
    for doc in index.documents:
        first_at: Dict[Tuple[int, ...], Any] = {}
        for occ in doc.occurrences:
            if not occ.symbol_roles & _ROLE_DEFINITION or is_local_symbol(occ.symbol):
                continue
            position = tuple(occ.range)
            kept = first_at.setdefault(position, occ)
            if kept is occ or occ.symbol == kept.symbol:
                continue
            own_extent = len(occ.enclosing_range) and list(occ.enclosing_range) != list(kept.enclosing_range)
            if kinds.get(occ.symbol) == _CONSTRUCTOR_KIND and own_extent:
                continue
            rewrite[occ.symbol] = kept.symbol
    if not rewrite:
        return rewrite
    for doc in index.documents:
        kept_records = [info for info in doc.symbols if info.symbol not in rewrite]
        del doc.symbols[:]
        doc.symbols.extend(kept_records)
        occurrences = []
        for occ in doc.occurrences:
            if occ.symbol in rewrite:
                if occ.symbol_roles & _ROLE_DEFINITION:
                    continue
                occ.symbol = rewrite[occ.symbol]
            occurrences.append(occ)
        del doc.occurrences[:]
        doc.occurrences.extend(occurrences)
    return rewrite


_METHOD_KINDS = frozenset(
    symbol_information_kind_values()[name] for name in ("Method", "StaticMethod")
)
_FUNCTION_KIND = symbol_information_kind_values()["Function"]


def declare_top_level_functions(index: Any) -> int:
    """Re-declare a method outside every type as a function; return how many.

    scip-java declares a Kotlin top-level ``fun`` a Method (it compiles to a
    static method of the file's facade class, which the index does not
    name). The syntax arm calls it a function, and so does the chain rule
    the shared importer applies when no kind is declared.
    """
    changed = 0
    for doc in index.documents:
        for info in doc.symbols:
            if info.kind not in _METHOD_KINDS or is_local_symbol(info.symbol):
                continue
            try:
                descriptors = parse_scip_symbol(info.symbol).descriptors
            except ValueError:
                continue
            if not any(d.kind is DescriptorKind.TYPE for d in descriptors[:-1]):
                info.kind = _FUNCTION_KIND
                changed += 1
    return changed


def label_extension(symbols: List[Any], edges: List[Edge]) -> List[Edge]:
    """Return ``edges`` with ``implements`` relabelled ``extends`` where a type extends its own kind.

    The supertype is a class, or both ends are interfaces. Every other field
    of a relabelled edge is kept; its identity is recomputed, since the
    edge type is part of it. An endpoint outside ``symbols`` is left alone.
    """
    kind_of = {symbol.id: symbol.kind for symbol in symbols}
    out: List[Edge] = []
    for edge in edges:
        src_kind, dst_kind = kind_of.get(edge.src), kind_of.get(edge.dst)
        if edge.edge_type == "implements" and (
            dst_kind == "class" or (src_kind == dst_kind == "interface")
        ):
            edge = Edge.create(
                src=edge.src, dst=edge.dst, edge_type="extends", line=edge.line,
                origin=edge.origin, origin_run_id=edge.origin_run_id,
                evidence_type=edge.evidence_type, confidence=edge.confidence,
                is_resolved=edge.is_resolved, dst_ref=edge.dst_ref, meta=edge.meta,
            )
        out.append(edge)
    return out


def translate_scip_java_to_hg(
    scip_bytes: bytes, *, run_id: str,
    log: Optional[Callable[[str], None]] = None,
) -> Tuple[List[Symbol], List[Edge]]:
    """Parse ``scip_bytes`` and return ``(symbols, edges)``.

    ``log`` receives one line when occurrences had no position at all, and
    one when edge endpoints were refused as ambiguous (an in-repository
    symbol string that names several records resolves in the referencing
    Document or not at all).

    ``run_id`` is the analyzer's own run: every Symbol and Edge names it, so
    the artifact's provenance resolves to a serialized run.
    """
    index = _generated.Index()
    index.ParseFromString(scip_bytes)
    adopt_typed_ranges(index)
    unplaced = drop_unplaced_occurrences(index)
    if unplaced and log is not None:
        log(f"scip-java: {unplaced} occurrences carried no position and were left out")
    drop_parameters_and_locals(index)
    collapse_generated_members(index)
    declare_top_level_functions(index)
    symbols = scip_index_to_symbols(index)
    for symbol in symbols:
        symbol.origin_run_id = run_id
    internal_of = MonikerResolver(symbols)
    edges: List[Edge] = []
    edges.extend(label_extension(
        symbols, scip_index_to_edges(index, run_id=run_id, resolve_symbol=internal_of)))
    edges.extend(scip_index_to_call_edges(index, run_id=run_id, resolve_symbol=internal_of))
    report = internal_of.ambiguity_report()
    if report is not None and log is not None:
        log(report)
    return symbols, edges
