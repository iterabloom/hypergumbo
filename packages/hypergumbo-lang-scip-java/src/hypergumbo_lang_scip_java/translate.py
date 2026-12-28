# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP → hypergumbo IR for scip-java output.

The shared importer (``hypergumbo_core.scip``) does the translation. This
module prepares the index for it, for six things scip-java 0.14.2 does that
the other SCIP producers do not.

1. **Occurrences with no position** (:func:`drop_unplaced_occurrences`).
   scip-java writes every position in the typed fields of an ``Occurrence``
   (8 to 11) and leaves the ``range`` array empty. Core's reader
   (:func:`hypergumbo_core.scip.read.read_index`) copies the typed fields
   into the arrays for every backend. An occurrence that has no range in
   either form after that is dropped here and counted in one log line;
   the other backends leave such an occurrence to raise.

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

5. **One flag for every supertype, typed by the shared importer.** SCIP
   marks ``class B extends A``, ``interface J extends I``, ``class C
   implements I`` and a method implementing or overriding another alike
   with ``is_implementation``. The shared importer
   (:func:`hypergumbo_core.scip.edges.scip_index_to_edges`) types it from
   the kinds scip-java declares on every symbol: ``implements`` when a type
   not declared an interface is related to one declared an interface,
   ``extends`` for every other pair of types (a class to a class, an
   interface to an interface), ``overrides`` between two methods. These are
   the words the java and kotlin analyzers and the inheritance-linker use.
   Typed ``implements`` throughout, jedis's 462 class-to-class edges stand
   beside the syntax arm's ``extends`` on the same pairs, and the
   inheritance-linker, seeing each pair linked, drops its own ``extends``
   for 125 of them (measured).

Kinds are the producer's own: scip-java declares ``SymbolInformation.kind``
on every global symbol (Class, Interface, Method, StaticMethod, Constructor,
Field, Property, ...), so a reference to a method or constructor is a
``calls`` edge by the shared rule. One is corrected
(:func:`declare_top_level_functions`): a Kotlin top-level ``fun`` is
declared a Method, and is a function to the syntax arm and to the shared
chain rule.

6. **A call into the JDK, the Kotlin standard library or a dependency is
   named by the type that declares the member** (``java/io/PrintStream#println(+8).``
   is ``java.io.PrintStream`` and ``println``; a top-level Kotlin function,
   ``kotlin/collections/listOf().``, is ``kotlin.collections`` and
   ``listOf``). The edge is written the way the syntax arm of the calling
   file writes it, so the two meet: in the calling file's language (a JDK
   method called from Kotlin is a ``kotlin:`` reference); a constructor
   under the class's own name, as ``instantiates`` from Java and ``calls``
   from Kotlin. For an inherited member the declaring type is not the
   receiver's: ``fileWriter.write(s)`` names ``java.io.Writer``, where the
   Java arm, reading the declaration ``FileWriter fileWriter``, names
   ``java.io.FileWriter``. Both edges are then in the survey.

   A reference the source does not write by the callee's name is left out
   (:func:`drop_outside_calls_not_written_by_name`): ``a * b`` in Kotlin
   refers to ``kotlin/Double#times().``, ``file.name`` to
   ``java/io/File#getName().``, and neither is a call the syntax arms have.
   Only calls leave the repository: a reference to an outside type, field or
   annotation names no node and makes no edge.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from hypergumbo_core.ir import Edge, ExternalRef, Symbol, format_legacy_dst
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from hypergumbo_core.scip.edges import scip_index_to_edges
from hypergumbo_core.scip.index import scip_index_to_symbols, symbol_information_kind_values
from hypergumbo_core.scip.read import read_index
from hypergumbo_core.scip.resolve import MonikerResolver

_ROLE_DEFINITION = 0x01

_CONSTRUCTOR_KIND = symbol_information_kind_values()["Constructor"]

#: Descriptor suffixes whose records are removed before translation.
_NEVER_DECLARED = frozenset({DescriptorKind.PARAMETER, DescriptorKind.TYPE_PARAMETER})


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


_CONSTRUCTOR_NAME = "<init>"

#: Prefix of the placeholder destination an outside call carries between the
#: shared builder and the rewrite that knows the calling file's language. No
#: node id starts with it: an id starts with a language name.
_OUTSIDE = "\x00outside:"


def _outside_callable(symbol: str) -> Optional[Tuple[str, str, bool, Optional[str]]]:
    """``(declaring module, name, is a constructor, package of the type)``
    for a method under packages and types, else None.

    ``java/io/PrintStream#println(+8).`` is ``("java.io.PrintStream",
    "println", False, "java.io")``; ``java/util/ArrayList#`<init>`().`` is
    ``("java.util.ArrayList", "ArrayList", True, "java.util")``;
    ``kotlin/collections/listOf().`` is ``("kotlin.collections", "listOf",
    False, None)``.
    """
    try:
        descriptors = parse_scip_symbol(symbol).descriptors
    except ValueError:
        return None
    if len(descriptors) < 2 or descriptors[-1].kind is not DescriptorKind.METHOD:
        return None
    slot = descriptors[:-1]
    kinds = [d.kind for d in slot]
    types = kinds.count(DescriptorKind.TYPE)
    packages = len(kinds) - types
    if (kinds[:packages] != [DescriptorKind.NAMESPACE] * packages
            or kinds[packages:] != [DescriptorKind.TYPE] * types):
        return None
    module = ".".join(d.name for d in slot)
    owner = ".".join(d.name for d in slot[:packages]) if types and packages else None
    if descriptors[-1].name != _CONSTRUCTOR_NAME:
        return module, descriptors[-1].name, False, owner
    if not types:
        return None
    return module, slot[-1].name, True, owner


def _width(occurrence: Any) -> Optional[int]:
    """How many columns a one-line occurrence covers, else None."""
    span = list(occurrence.range)
    if len(span) == 3:
        return int(span[2] - span[1])
    if len(span) == 4 and span[0] == span[2]:
        return int(span[3] - span[1])
    return None


def drop_outside_calls_not_written_by_name(index: Any) -> int:
    """Remove each reference to an outside method that the source does not
    write by the callee's name; return how many went.

    The test is the width of the occurrence against the length of the name
    (the class's name for a constructor), so nothing is read but the index.
    An operator, a property read through its getter, ``super(...)`` and
    ``this(...)`` fail it. So does a name whose width in the index's column
    unit is not its length in characters (a non-ASCII identifier): that call
    is left to the syntax arm.
    """
    defined = {info.symbol for doc in index.documents for info in doc.symbols}
    dropped = 0
    for doc in index.documents:
        kept = []
        for occ in doc.occurrences:
            if (occ.symbol_roles & _ROLE_DEFINITION or is_local_symbol(occ.symbol)
                    or occ.symbol in defined):
                kept.append(occ)
                continue
            outside = _outside_callable(occ.symbol)
            if outside is not None and _width(occ) != len(outside[1]):
                dropped += 1
                continue
            kept.append(occ)
        if len(kept) != len(doc.occurrences):
            del doc.occurrences[:]
            doc.occurrences.extend(kept)
    return dropped


#: The edge type each syntax arm gives a construction (docstring, 6).
_HOW_AN_ARM_WRITES_A_CONSTRUCTION = {"java": "instantiates", "kotlin": "calls"}


def _outside_edge(
    edge: Edge, language: str, outside: Tuple[str, str, bool, Optional[str]],
) -> Edge:
    """``edge``, whose destination is the outside callable ``outside``, as
    the syntax arm of ``language`` writes such a call."""
    module, name, constructor, owner = outside
    ref = ExternalRef(lang=language, module_path=module, name=name)
    stamp: Dict[str, Any] = {}
    if not constructor:
        stamp["call_construct"] = "method" if owner is not None else "function"
    if owner is not None:
        stamp["slot_type_owner"] = owner
    outside_edge = Edge.create(
        src=edge.src,
        dst=format_legacy_dst(ref),
        edge_type=_HOW_AN_ARM_WRITES_A_CONSTRUCTION[language] if constructor else "calls",
        line=edge.line,
        origin=edge.origin,
        origin_run_id=edge.origin_run_id,
        evidence_type=edge.evidence_type,
        confidence=edge.confidence,
        is_resolved=False,
        dst_ref=ref,
    )
    # Written after the construction: what the shared builder recorded for
    # the occurrence, then what this arm says of the call.
    outside_edge.meta = {**(outside_edge.meta or {}), **(edge.meta or {}), **stamp}
    return outside_edge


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
    index = read_index(scip_bytes)
    unplaced = drop_unplaced_occurrences(index)
    if unplaced and log is not None:
        log(f"scip-java: {unplaced} occurrences carried no position and were left out")
    drop_parameters_and_locals(index)
    collapse_generated_members(index)
    declare_top_level_functions(index)
    drop_outside_calls_not_written_by_name(index)
    symbols = scip_index_to_symbols(index)
    for symbol in symbols:
        symbol.origin_run_id = run_id
    internal_of = MonikerResolver(symbols)
    language_of = {symbol.id: symbol.language for symbol in symbols}
    outside: Dict[str, Tuple[str, str, bool, Optional[str]]] = {}

    def _outside_dst(scip_symbol: str) -> Optional[str]:
        # An in-repository symbol resolves through ``internal_of`` or not at
        # all (one refused as ambiguous never falls through to here). The
        # string returned is a placeholder: the edge is rewritten below, once
        # the language of the file that calls is known.
        if internal_of.defines(scip_symbol):
            return None
        if scip_symbol not in outside:
            found = _outside_callable(scip_symbol)
            if found is None:
                return None
            outside[scip_symbol] = found
        return _OUTSIDE + scip_symbol

    edges: List[Edge] = []
    edges.extend(scip_index_to_edges(index, run_id=run_id, resolve_symbol=internal_of))
    edges.extend(scip_index_to_call_edges(
        index, run_id=run_id, resolve_symbol=internal_of, resolve_external_dst=_outside_dst,
    ))
    report = internal_of.ambiguity_report()
    if report is not None and log is not None:
        log(report)
    kept: List[Edge] = []
    for edge in edges:
        if not edge.dst.startswith(_OUTSIDE):
            kept.append(edge)
            continue
        language = language_of.get(edge.src)
        if language in _HOW_AN_ARM_WRITES_A_CONSTRUCTION:
            kept.append(_outside_edge(edge, language, outside[edge.dst[len(_OUTSIDE):]]))
    return symbols, kept
