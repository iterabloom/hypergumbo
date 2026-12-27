# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP → hypergumbo IR for scip-go output.

The shared importer (``hypergumbo_core.scip``) does the translation. This
module prepares the index for it and tidies what comes out, for four things
scip-go 0.2.10 does that the other SCIP producers do not.

1. **An interface's method is a "method specification"**
   (:func:`declare_interface_methods`). scip-go declares a kind on every
   symbol, and gives the methods an interface lists
   (``Keeper#Put.``) a kind of their own, which the shared importer reads as
   a field and whose references it reads as plain references. The Go
   analyzer calls them methods, and ``k.Put(...)`` on a ``Keeper`` is a call.
   The kind slot is rewritten to an abstract method before the importer
   runs, so the record is a ``method`` and a reference to it a ``calls``
   edge.

2. **A member of an outside type has no kind at all**
   (:func:`called_outside_members`). The index declares kinds only for what
   the module defines. A method of an outside struct is still told apart by
   its descriptor (``os/File#Close().``), but a method an outside INTERFACE
   lists is written like a field (``io/Writer#Write.``), and nothing in the
   index says which it is. The source does: a member whose token is
   followed by ``(`` is being called. An outside member the source calls
   somewhere is declared a method (in ``Index.external_symbols``) before the
   importer runs; one never called stays a reference to a field, and is
   dropped with the other outside references. Without the source text
   (``read_source`` not given) no such member is a call.

3. **One package symbol per package** (:data:`DROPPED_KINDS`), defined at
   the ``package`` clause of one of its files. The syntax arm models no
   package; the file is already its file node.

4. **Outside callees keep what the receiver is.** As for scip-python, a
   reference to a callable the repository does not define becomes an
   external ``calls`` edge on the id the Go analyzer mints when IT knows
   the receiver: ``go:os:0-0:Open:...`` for a function of a package
   (``ExternalRef(module_path="os", name="Open")``), and
   ``go:os/exec.Cmd:0-0:Run:...`` for a method, the import path and the
   type joined by a dot. The two arms are then comparable at every call
   site, and a reader keyed on the module (the I/O-boundary catalogues
   behind ``verify-claims``) can read it. A method's edge also carries
   ``meta["slot_type_owner"]``, the import path the type is declared in, so
   a ``module_completeness`` grant on that package vouches for the call.
   An outside reference that is not a call (a type in a signature, a
   package-level variable) is dropped: the syntax arm emits nothing to pair
   it with.

WHAT THE INDEX DOES NOT HOLD. The methods of the built-in ``error``
(``err.Error()``) have no symbol in a scip-go index, so such a call gets no
edge from this arm. A file the Go toolchain leaves out of the build on the
indexing machine (another operating system's, a ``cgo`` file: the indexer
runs with the C bridge off) is not in the index either.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from hypergumbo_core.ir import Edge, ExternalRef, Symbol, format_legacy_dst
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from hypergumbo_core.scip.edges import scip_index_to_edges
from hypergumbo_core.scip.index import scip_index_to_symbols, symbol_information_kind_values
from hypergumbo_core.scip.read import read_index
from hypergumbo_core.scip.resolve import MonikerResolver

#: ``relative path -> the file's bytes``, or None when it cannot be read.
SourceReader = Callable[[str], Optional[bytes]]

#: Symbol kinds the importer mints for what the syntax arm never models.
DROPPED_KINDS = frozenset({"package"})

#: The generated bindings carry no type information.
_generated: Any = scip_pb2

_KINDS = symbol_information_kind_values()
_METHOD_SPECIFICATION = _KINDS["MethodSpecification"]
_ABSTRACT_METHOD = _KINDS["AbstractMethod"]
_ROLE_DEFINITION = 0x01
#: ``Document.position_encoding`` values whose columns are UTF-8 bytes: the
#: declared one, and unset (the SCIP default).
_BYTE_COLUMNS = frozenset({0, _generated.PositionEncoding.Value("UTF8CodeUnitOffsetFromLineStart")})


def declare_interface_methods(index: Any) -> None:
    """Give every method an interface lists the kind of a method (docstring, 1)."""
    for document in index.documents:
        for info in document.symbols:
            if info.kind == _METHOD_SPECIFICATION:
                info.kind = _ABSTRACT_METHOD


def _is_type_member(symbol: str) -> bool:
    """Whether ``symbol`` is written as a member of a type that is no method:
    a term directly under a type (``io/Writer#Write.``, ``os/File#name.``)."""
    try:
        descriptors = parse_scip_symbol(symbol).descriptors
    except ValueError:
        return False
    return (
        len(descriptors) >= 2
        and descriptors[-1].kind is DescriptorKind.TERM
        and descriptors[-2].kind is DescriptorKind.TYPE
    )


def _is_called(line: bytes, token_end: int) -> bool:
    """Whether the token ending at byte ``token_end`` of ``line`` is followed by ``(``."""
    rest = line[token_end:].lstrip(b" \t")
    return rest.startswith(b"(")


def called_outside_members(index: Any, read_source: Optional[SourceReader]) -> Set[str]:
    """The members of outside types that the source calls somewhere (docstring, 2).

    A member is outside when no document of the index holds its record. A
    document whose columns are not bytes, or whose file cannot be read, adds
    nothing.
    """
    if read_source is None:
        return set()
    defined = {info.symbol for document in index.documents for info in document.symbols}
    called: Set[str] = set()
    for document in index.documents:
        if document.position_encoding not in _BYTE_COLUMNS:
            continue
        lines: Optional[List[bytes]] = None
        for occurrence in document.occurrences:
            symbol = occurrence.symbol
            if (
                occurrence.symbol_roles & _ROLE_DEFINITION
                or symbol in called
                or symbol in defined
                or is_local_symbol(symbol)
                or not _is_type_member(symbol)
            ):
                continue
            if lines is None:
                source = read_source(document.relative_path)
                if source is None:
                    break
                lines = source.split(b"\n")
            position = list(occurrence.range)
            if len(position) not in (3, 4) or position[0] >= len(lines):
                continue
            # A name token sits on one line: the last number is its end column.
            if _is_called(lines[position[0]], position[-1]):
                called.add(symbol)
    return called


def declare_called_members(index: Any, called: Set[str]) -> None:
    """Record each called outside member as a method in ``external_symbols``."""
    recorded = {info.symbol: info for info in index.external_symbols}
    for symbol in sorted(called):
        info = recorded.get(symbol)
        if info is None:
            info = index.external_symbols.add()
            info.symbol = symbol
        if not info.kind:
            info.kind = _ABSTRACT_METHOD


def _external_ref(scip_symbol: str, called: Set[str]) -> Optional[Tuple[ExternalRef, str, Optional[str]]]:
    """``(ExternalRef, call_construct, type owner)`` for an outside callable, else None.

    ``... `os/exec`/Cmd#Run().`` → ``ExternalRef("go", "os/exec.Cmd", "Run")``,
    ``"method"``, ``"os/exec"``; ``... strings/ToUpper().`` →
    ``ExternalRef("go", "strings", "ToUpper")``, ``"function"``, None. A member
    written like a field (``io/Writer#Write.``) is one only when the source
    calls it (``called``).
    """
    try:
        descriptors = parse_scip_symbol(scip_symbol).descriptors
    except ValueError:
        return None
    if not descriptors:
        return None
    leaf = descriptors[-1]
    if leaf.kind is not DescriptorKind.METHOD and scip_symbol not in called:
        return None
    slot = descriptors[:-1]
    module_path = ".".join(d.name for d in slot)
    if not module_path:
        return None
    return (
        ExternalRef(lang="go", module_path=module_path, name=leaf.name),
        "method" if any(d.kind is DescriptorKind.TYPE for d in slot) else "function",
        _type_owner(slot),
    )


def _type_owner(slot: Sequence[Any]) -> Optional[str]:
    """The import path a slot of one package then types names a type in
    (``os/exec`` for ``os/exec`` + ``Cmd``), else None."""
    kinds = [d.kind for d in slot]
    if len(slot) < 2 or kinds[0] is not DescriptorKind.NAMESPACE:
        return None
    if any(kind is not DescriptorKind.TYPE for kind in kinds[1:]):
        return None
    return str(slot[0].name)


def translate_scip_go_to_hg(
    scip_bytes: bytes, *, run_id: str,
    read_source: Optional[SourceReader] = None,
    log: Optional[Callable[[str], None]] = None,
) -> Tuple[List[Symbol], List[Edge]]:
    """Parse ``scip_bytes`` and return ``(symbols, edges)``.

    ``scip_bytes`` is the joined index of the repository's modules
    (:mod:`.modules`), its paths relative to the repository root, which is
    what ``read_source`` is asked for. ``log`` receives one line when edge
    endpoints were refused as ambiguous. Every Symbol and Edge names
    ``run_id``, the analyzer's own run.
    """
    index = read_index(scip_bytes)
    declare_interface_methods(index)
    called = called_outside_members(index, read_source)
    declare_called_members(index, called)
    symbols = [s for s in scip_index_to_symbols(index) if s.kind not in DROPPED_KINDS]
    for symbol in symbols:
        symbol.origin_run_id = run_id

    internal_of = MonikerResolver(symbols)
    external: Dict[str, Tuple[ExternalRef, str, Optional[str]]] = {}

    def _external_dst(scip_symbol: str) -> Optional[str]:
        # An in-repository symbol resolves through ``internal_of`` or not at
        # all (one refused as ambiguous never falls through to here). An
        # outside callable becomes the Go analyzer's module-qualified id.
        if internal_of.defines(scip_symbol):
            return None
        if scip_symbol not in external:
            ref = _external_ref(scip_symbol, called)
            if ref is None:
                return None
            external[scip_symbol] = ref
        return format_legacy_dst(external[scip_symbol][0])

    edges: List[Edge] = []
    edges.extend(scip_index_to_edges(
        index, run_id=run_id, resolve_symbol=internal_of, resolve_external_dst=_external_dst,
    ))
    edges.extend(scip_index_to_call_edges(
        index, run_id=run_id, resolve_symbol=internal_of, resolve_external_dst=_external_dst,
    ))
    report = internal_of.ambiguity_report()
    if report is not None and log is not None:
        log(report)
    external_dsts = {format_legacy_dst(ref) for ref, _construct, _owner in external.values()}
    kept: List[Edge] = []
    for edge in edges:
        if edge.dst not in external_dsts:
            kept.append(edge)
            continue
        if edge.edge_type != "calls":
            continue  # an outside interface a type satisfies: nothing to pair it with
        ref, construct, owner = external[(edge.meta or {})["scip_dst_symbol"]]
        edge.is_resolved = False
        edge.dst_ref = ref
        stamp: Dict[str, Any] = {"call_construct": construct}
        if owner is not None:
            stamp["slot_type_owner"] = owner
        edge.meta = {**(edge.meta or {}), **stamp}
        kept.append(edge)
    return symbols, kept
