# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP → hypergumbo IR for scip-python output (WI-nanom).

Three passes of the shared importer, plus three things scip-python's output
needs that rust-analyzer's does not:

1. **Drop what the syntax arm never models.** scip-python emits a global
   symbol for every PARAMETER (``f().(x)``) and one META ``__init__:``
   declaration per module. The ``python`` analyzer emits neither, so they
   could pair with nothing and would sit in the artifact as one-sided
   records, one per parameter. The module is already the file node.

2. **Keep the declaring class on external callees.** The shared edge
   builders drop a reference whose target is not an in-repo Symbol. That is
   right for rust-analyzer, which resolves nothing outside the crate; it
   throws away exactly what pyright is for: scip-python names the class
   whose stub declares the callee (stdlib ones included) for method calls
   whose module the syntax arm cannot determine. Those
   become external ``calls`` edges here, on the id shape the syntax arm
   mints when IT knows the module (``python:pathlib.Path:0-0:glob:unresolved``,
   ``ExternalRef(module_path="pathlib.Path", name="glob")``, via
   :func:`hypergumbo_core.ir.format_legacy_dst`), so the two arms are
   comparable at every call site and a consumer keying on the module —
   the I/O-boundary catalogue behind ``verify-claims`` — can read it.
   When the descriptors show the slot is a module followed by a type
   (``io/TextIOWrapper#``), the edge also carries
   ``meta["slot_type_owner"]``, the module the type is defined at
   (``_type_owner``), so a ``module_completeness`` grant on that module
   (ADR-0016 §7) vouches for the call. Any other slot shape, and a call
   declared at an interface (3), is not stamped.

3. **State no module for a call declared at an interface (WI-pajoj).**
   ``os.environ.get`` arrives as ``typing.Mapping#get().`` and so does
   ``get`` on every annotated mapping: the declarer is a protocol the
   receiver satisfies, not the receiver. Such a call
   (:func:`hypergumbo_core.interface_declarers.is_interface_declarer`)
   becomes the syntax arm's MODULE-LESS id
   (``python:external:0-0:get:unresolved``, ``dst_ref`` None) with the
   interface in ``meta["interface_declarer"]``. It is an abstention, so
   ADR-0057 §15 folds it into the syntax arm's edge where that one names
   the receiver, and elsewhere the call is an untyped receiver.

Only METHOD-descriptor externals (callables) are kept; an external
``references`` edge (a type annotation naming ``Path``) is noise for a call
graph and the syntax arm emits nothing to pair it with. ``call_construct``
is stamped ``method`` when the descriptor has a class parent and
``function`` otherwise, the same vocabulary the syntax arm uses.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from hypergumbo_core.interface_declarers import is_interface_declarer
from hypergumbo_core.ir import Edge, ExternalRef, Symbol, format_legacy_dst
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.descriptor import DescriptorKind, parse_scip_symbol
from hypergumbo_core.scip.edges import absorb_heritage_references, scip_index_to_edges
from hypergumbo_core.scip.index import scip_index_to_symbols
from hypergumbo_core.scip.resolve import MonikerResolver

#: Symbol kinds the importer mints for descriptors the syntax arm never models.
DROPPED_KINDS = frozenset({"parameter", "declaration"})

#: The generated protobuf module carries no type information; read it as Any
#: (the same accommodation the Java and TypeScript translations make).
_generated: Any = scip_pb2


#: The module slot the syntax arm writes when it did not determine the
#: receiver's module (``make_unresolved_edge``'s default).
UNSTATED_MODULE = "external"


def _external_ref(scip_symbol: str) -> Optional[Tuple[ExternalRef, str, Optional[str]]]:
    """``(ExternalRef, call_construct, type owner)`` for an external METHOD
    descriptor, else None.

    ``scip-python python python-stdlib 3.11 pathlib/Path#glob().`` →
    ``ExternalRef("python", "pathlib.Path", "glob")``, ``"method"``, ``"pathlib"``;
    ``scip-python python python-stdlib 3.11 re/compile().`` →
    ``ExternalRef("python", "re", "compile")``, ``"function"``, None.

    The type owner is what the descriptors say and the joined slot no longer
    does: when the slot is namespace descriptors followed by type
    descriptors, the namespaces are the module the type is defined at, and
    the edge is stamped ``slot_type_owner`` with it (ADR-0016 §7: a grant on
    that module vouches for its types). Any other shape is not stamped.
    """
    try:
        parsed = parse_scip_symbol(scip_symbol)
    except ValueError:
        return None
    descriptors = parsed.descriptors
    if not descriptors or descriptors[-1].kind is not DescriptorKind.METHOD:
        return None
    module_path = ".".join(d.name for d in descriptors[:-1])
    if not module_path:
        return None
    has_class_parent = any(d.kind is DescriptorKind.TYPE for d in descriptors[:-1])
    return (
        ExternalRef(lang="python", module_path=module_path, name=descriptors[-1].name),
        "method" if has_class_parent else "function",
        _type_owner(descriptors[:-1]),
    )


def _type_owner(slot: Sequence[Any]) -> Optional[str]:
    """The module a slot of namespace descriptors then type descriptors names
    a type at (``io`` for ``io/TextIOWrapper#``), else None."""
    kinds = [d.kind for d in slot]
    if DescriptorKind.TYPE not in kinds:
        return None
    first_type = kinds.index(DescriptorKind.TYPE)
    namespaces, types = kinds[:first_type], kinds[first_type:]
    if not namespaces or any(k is not DescriptorKind.NAMESPACE for k in namespaces):
        return None
    if any(k is not DescriptorKind.TYPE for k in types):
        return None
    return ".".join(d.name for d in slot[:first_type])


def translate_scip_python_to_hg(
    scip_bytes: bytes, *, run_id: str,
    log: Optional[Callable[[str], None]] = None,
) -> Tuple[List[Symbol], List[Edge]]:
    """Parse ``scip_bytes`` and return ``(symbols, edges)``.

    ``log`` receives one line when edge endpoints were refused as ambiguous
    (INV-sipod): an in-repo symbol that names records in several Documents
    resolves in the referencing Document or not at all, and never falls
    through to the external arm.

    ``run_id`` is the analyzer's own run: every Symbol and Edge names it, so
    the artifact's provenance resolves to a serialized run (WI-didag).
    """
    index = _generated.Index()
    index.ParseFromString(scip_bytes)
    symbols = [s for s in scip_index_to_symbols(index) if s.kind not in DROPPED_KINDS]
    for symbol in symbols:
        symbol.origin_run_id = run_id

    internal_of = MonikerResolver(symbols)
    external: Dict[str, Tuple[ExternalRef, str, Optional[str]]] = {}
    #: scip symbol -> the interface that declares it, for the callees whose
    #: declarer names no receiver. Their dst is module-less, so several
    #: symbols share one dst and the edge is matched by its symbol.
    interfaces: Dict[str, str] = {}

    def _external_dst(scip_symbol: str) -> Optional[str]:
        # In-repo endpoints resolve through ``internal_of`` (a node id, the
        # only answer a SOURCE gets: WI-gisun). A destination it does not
        # answer for that is an external callable becomes the syntax arm's
        # module-qualified unresolved id, remembered so the edge can be
        # given its structured dst_ref below. An in-repo moniker refused as
        # ambiguous never falls through here. Anything else: skip the edge.
        if internal_of.defines(scip_symbol):
            return None
        if scip_symbol in external:
            return format_legacy_dst(external[scip_symbol][0])
        ref = _external_ref(scip_symbol)
        if ref is None:
            return None
        declared, construct, owner = ref
        if owner is not None and is_interface_declarer(owner, declared.module_path):
            interfaces[scip_symbol] = declared.module_path
            ref = (
                ExternalRef(lang="python", module_path=UNSTATED_MODULE, name=declared.name),
                construct, None,
            )
        external[scip_symbol] = ref
        return format_legacy_dst(ref[0])

    edges: List[Edge] = []
    edges.extend(scip_index_to_edges(
        index, run_id=run_id, resolve_symbol=internal_of, resolve_external_dst=_external_dst,
    ))
    edges.extend(scip_index_to_call_edges(
        index, run_id=run_id, resolve_symbol=internal_of, resolve_external_dst=_external_dst,
    ))
    edges = absorb_heritage_references(index, edges)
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
            continue  # an external non-call reference: nothing to pair, nothing to type
        symbol = (edge.meta or {})["scip_dst_symbol"]
        ref, construct, owner = external[symbol]
        edge.is_resolved = False
        stamp: Dict[str, Any] = {"call_construct": construct}
        interface = interfaces.get(symbol)
        if interface is None:
            edge.dst_ref = ref
            if owner is not None:
                stamp["slot_type_owner"] = owner
        else:
            # An abstention (ADR-0057 §15.1): no dst_ref, and the name where
            # the syntax arm keeps it for a module-less callee.
            stamp["interface_declarer"] = interface
            stamp["callee_name"] = ref.name
        edge.meta = {**(edge.meta or {}), **stamp}
        kept.append(edge)
    return symbols, kept


SourceReader = Callable[[str], Optional[bytes]]
