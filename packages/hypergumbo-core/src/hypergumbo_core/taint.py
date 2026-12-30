# SPDX-License-Identifier: AGPL-3.0-or-later
"""Taint catalog loading and taint-flow propagation (ADR-0017).

Provides YAML-driven taint source/sink/sanitizer catalogs and two
taint-flow propagators: the structural (call-graph BFS) analyzer, the
fallback that works for every language, including those without def/use
extractors, and the
DDG-backed :func:`propagate_taint_ddg` described below.

How It Works
------------
1. ``load_taint_catalog()`` reads YAML files defining taint sources (functions
   whose return values carry taint labels), sinks (functions that should not
   receive tainted data), and sanitizers (functions that transform taint).

2. ``propagate_taint_structural()`` performs two-phase BFS on the call graph:
   (a) compute nodes reachable from each taint source without passing through
   sanitizers for the relevant taint label, (b) check if any sink is in that
   reachable set. Reports ``TaintFlowFinding`` objects — sanitized flows
   included, labelled ``sanitized=True`` — collapsed one per situation.

The structural approach cannot distinguish between two variables in the same
function — it operates at the symbol level. Its findings are labeled
``confidence="approximate"`` and ``analysis_method="structural"`` per ADR-0017.

The structural analyzer is not the only producer: for languages with
def/use extractors,
:func:`propagate_taint_ddg` (defined in this module; the DDG itself is built
by ``ddg_build.py``) walks
reaching-definitions and stamps ``analysis_method="ddg"`` when it confirms a
dependence, ``"ddg_mixed"`` when it does not — which covers the walk
escaping tracked ground (``escaped``) *and* the walk never running at all
(``not_attempted``) — and ``"structural"`` where the DDG holds no
reaching-def data for the flow's SOURCE FUNCTION (decided per function, not
per language). A walk that exhausts every route without confirming
(``refuted``) REMOVES the flow (WI-kabif); it is not emitted, and is
handed to the optional ``refuted_flows`` out-param instead. A walk that
would have refuted but relied on a definition a name it does not follow may
reach (``RepoDdg.exposure``: an in-place store, a definition reading its own
target, an address taken, a closure capture) is WITHHELD instead (ADR-0017
§7b, WI-buzup): neither removed nor emitted, handed to ``withheld_flows``, and
never credited ``sanitized`` on the barrier arm. A sanitizer
called in the source's OWN function, which the BFS barrier exempts with the
seed, is credited on this arm alone (WI-fasub): once the walk confirms the
flow, a second walk bounded by that function's sanitizer call lines must
return ``False`` (every route exhausted without avoiding a barrier, under the
same forfeit gate) before the flow is labelled ``sanitized`` and the
sanitizer is named from ``sanitizer_callers``; an escaped walk earns nothing.
So do NOT assume every finding carries ``analysis_method="structural"`` — see the
field's own docs below for what each value licenses.

Both propagators follow a source a function RETURNS into its callers
(INV-komoj, :func:`_lift_returned_sources`); the structural arm has no walk, so
it lifts only a source called on a ``return`` statement itself. The BFS above runs FORWARD from the
function that reads the source, so on its own it cannot reach a sink in a CALLER
of that function: ``def get(): return os.getenv("K")`` / ``send(get())`` would
read as a qualified clean. The lift turns each caller's call to such a function into one
more source call site, and the forward BFS, the §3a walk in the caller and the
collapse below then decide it exactly as they decide a direct read. The
finding's ``source_returned_by`` names the functions the value came back
through.

A source row declaring ``start_at: callee`` names an entry point, not a value
some call returns: both propagators start its BFS at the named function itself,
and it is never lifted into a caller. When no call edge reaches that function,
:func:`_uncalled_callee_seeds` still mints the source, provided the function
makes a taint-carrying call of its own.

A request handler's request PARAMETER is a source with no call edge at all
(WI-sosov). :func:`parameter_seeds` mints a :class:`ParameterSeed` for each
``request_ingress`` entry whose kind has a framework contract
(:data:`REQUEST_PARAMETER_CONTRACTS`, or :data:`GENERIC_ROUTE_CONTRACTS` by
language for the generic ``http_route``, or for python
:data:`FRAMEWORK_ROUTE_CONTRACTS` by the framework of the handler's route
concept). The contract picks the parameter from the names ``ddg_build``
recorded in ``RepoDdg.params``: Express's first (second for four-argument
error middleware), Go's ``*http.Request``-typed one, a Django view's
``request``, an ``http.server`` handler's ``self`` (WI-ritog). A seed is minted only when the DDG walked the handler and a use is
reached from the parameter's entry definition at the handler's own line; a
route marker (Go's ``http.HandleFunc``) seeds the function it
``dispatches_to`` in its own file. Only :func:`propagate_taint_ddg` takes the
seeds, walking from the handler's line with the parameter as the seeded
variable; the structural arm takes none, because a symbol-level seed at a
handler would taint everything the handler reaches. Given the seeds,
:func:`represented_ingress_callers` counts each seed's entry (``represents``)
as a represented arrival, beside the handlers that call a builtin or
user-vouched ``untrusted_input`` source.

Both propagators return through :func:`collapse_unadjudicated_flows`
(INV-karud): every ``structural`` / ``ddg_mixed`` finding is grouped one per
situation — ``(taint_label, source_symbol, sink_zone, sanitized,
source_boundary, analysis_method, resource_naming_only, trusted_sink)`` (the
last two because the consumer excludes on them, WI-gajir) — and the group's
primitive names, sink symbols, sink call sites and ``sink_carriers``, its
sanitizer credits (``sanitized_by``, ``sanitized_by_user_supplied``,
``withheld_sanitizers``), its ``walk_verdict_values`` / ``walk_blocked_by_values``,
its ``source_returned_by`` and its ``source_parameters`` are unioned and carried
as sorted tuples beside ``collapsed_flow_count``; every other scalar is the first
member's. ``ddg`` findings pass through unchanged, since the walk earned their
per-pair claim.

:func:`find_unfollowed_escapes` runs the same §3a walk with a different target
set: the source function's call lines an analyzer stamped
``unfollowed_construct``, and C's non-local store lines. It reports each
source value that reaches a construct taint does not follow, and
verify-claims withholds every clean verdict on that label, since a missing
finding there is ignorance, not an all-clear.

Both of those readers take ``True`` alone as a positive answer, and the walk
follows names, not objects. Where the walk relied on a definition another name
may reach (ADR-0017 §7b) and did not answer ``True``, each reads that as "not
known" rather than "no" (WI-zaboh): the lift is made tentatively and every
flow descending from it is withheld, and the escape pass records the
constructs that use the alias group (:func:`_alias_group`).

Which Pairs Count
-----------------
Upstream of the §3a walk, both propagators share gates that decide what counts
as a source/sink pair at all. The per-call-site and per-pair gates refuse only
on positive evidence; an absent or unrecognised stamp keeps the finding. The
catalogue matcher's resolved-edge and name-lookup arms, in the second bullet,
also refuse when evidence is absent.

- ``_match_propagation_entry`` refuses a callee of another language, and admits
  an entry gated by ``requires_mode_boundary`` (sinks only) or ``requires_target_boundary``
  only when the collapsed sites' mode / target kind, resolved in the entry's
  direction, selects it (INV-vukiv). An abstaining target-kind stamp admits the
  unconditional entries plus the primitive's ``abstention_fallback`` entry, so
  an unstamped call reads here as it does in io-boundaries (INV-minol).
- On a resolved edge, ``_match_propagation_entry`` matches an entry only when
  the entry declares no module or its module suffix-matches the called
  symbol's own path, so a first-party function that merely shares a
  catalogued name is refused, and a resolved edge with no path to judge on is
  refused outright. On an unresolved edge it picks the row through
  ``_lookup_named_entry`` (the rule io-boundaries shares,
  ``io_boundary.named_lookup_arm``): a present but mismatched module hint
  refuses; with no usable hint the kind-aware gate applies (an untyped method
  call never matches); a stub that resolution bound to an in-repo symbol takes
  no row by short name; and a call on an in-repo type first retries the type's
  own row and then its external ancestors' rows.
- ``_sink_call_can_carry_taint`` refuses a sink site whose arguments are all
  literals (INV-fubag), whose target discards (``> /dev/null``, INV-kosur), or
  that no externally-derived name can reach (bash redirects, WI-zovuz).
  ``_source_call_can_mint_taint`` refuses a source site whose target-kind stamp
  proves it crosses no minting boundary (WI-lipis).
- ``_source_and_sink_are_one_call`` refuses a pair that is one invocation (one
  recorded call line; a parameter seed is not a call, so it is exempt), and ``_source_names_can_reach_sink`` a pair whose source
  names and sink-reaching names are provably disjoint (INV-fumod).

One write is one finding: ``_subsume_sink_sites`` drops a slot-family parent
whose child matched at the same caller (``sys.stderr`` beside
``sys.stderr.write``, INV-sukoh), and a stream-object sink every use of which is
carried by a call that is itself a sink in the same zone (INV-hopib); a stream
sink that survives names its carrying calls in ``sink_carriers``. A primitive
declared under two labels (``document.location``) mints one source per label
(``find_source_callers``, INV-dadu).

Which edges carry taint: ``TAINT_CALL_EDGE_TYPES`` (the call family plus
``module_attr_ref`` and ``dispatches_to``) as read by ``_is_taint_call_edge``.
That predicate also admits the folded gRPC ``implements`` edge and a
``references`` edge that registers a callback, and drops a ``dispatches_to``
edge whose source is a type node (reachability, not dataflow). Adjacency,
source minting and sanitizer registration all share the one predicate, so the
callback widening can add barriers as well as flows. Only an invocation (a
call-family edge that is not a protocol call) lifts a returned source into its
caller (``_returns_to_caller``).

Community rows (ADR-0061) only ever add. A community sanitizer is not a
barrier: the flow is reported and the sanitizer named in
``withheld_sanitizers``. A community terminating function summary never closes
a walk branch; ``withheld_community_summaries`` names the ones the run calls.

Catalog Format
--------------
Sources, sinks, and sanitizers use YAML files following patterns established
by the IO primitive catalogs (ADR-0016). See the ``taint_sources/``,
``taint_sanitizers/`` and ``taint_sinks/`` directories alongside this
module, or project-local catalogs provided via ``--taint-sources``, etc.
Built-in I/O sinks are derived automatically from ``io_primitives/*.yaml``
— every write-side IO primitive becomes an ``untrusted`` sink in a zone
determined by its boundary category (see :data:`AUTO_SINK_ZONE_MAP` below);
the top level of ``taint_sinks/`` ships only ADR-0060's non-boundary sinks
(below). Project-local sink overrides flow through the ``--taint-sinks`` CLI
flag. Opt-in overlays, each for one code base's conventions, sit one level down
in ``taint_sources/overlays/`` and ``taint_sinks/overlays/``: the default load
never reads them, and ``--taint-overlay NAME`` loads one
(:func:`shipped_taint_overlay_paths`).

Built-in sources are auto-derived the same way: every primitive whose
boundary is a key of :data:`AUTO_SOURCE_LABEL_MAP` (``env_read``,
``host_info_read``, ``net_recv``, ``ipc_recv``, ``db_read``,
``navigation_read``, ``command_line_read``) becomes a source
carrying that label and its ``source_boundary``; the top level of
``taint_sources/`` adds only the labels no boundary implies (``plaintext``,
``key_material``). The entry
point end-users hit is :func:`load_full_taint_catalog`, which stacks
io_primitives-derived entries, the built-in YAML (``taint_sources/``,
``taint_sanitizers/``, and ``taint_sinks/`` for ADR-0060's non-boundary sinks:
code execution, DOM injection), the user's ``taint_*.d`` channels, the claims
file's ``extra_catalogs``, then CLI flags — each replacing the lower layers'
sources/sinks it restates (same ``(module, name, kind)`` and label or zone; a
new label re-labels the function: :func:`_merge_with_user_override`;
sanitizers concatenate). Community
files (ADR-0061) form one more layer that only ADDS: it never displaces a
vouched row, and its sanitizers do not clear a flow. A file's provenance line,
not the path that named it, puts it there (``split_community_files``).
Displaced rows are kept on the catalog as ``_displaced_sources`` /
``_displaced_sinks`` (INV-faput) so a verdict can disclose a shipped row a
user row replaced.

ADR-0060's non-boundary zones have no I/O row behind them, so verify-claims
reads ``taint_sinks/`` through two helpers: ``shipped_non_boundary_sink_zones``
(each zone and, per language, its ``unreached:`` shapes, which a clean verdict
names, INV-pivam) and ``shipped_non_boundary_sink_sites`` (the ``(module,
function)`` pairs of ``provenance: builtin`` files only, which the coverage
gate counts as examined, INV-dudal).
"""
from __future__ import annotations

from collections import ChainMap, defaultdict, deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    Iterator,
    NamedTuple,
    Optional,
    TypeVar,
    Union,
    cast,
)

import re

from .axis_meta_keys import call_family_edge_types
from .edge_types import is_callback_registration, is_grpc_rpc_implementation
from .member_names import MEMBER_NAME_SEPARATORS, member_owner, member_short_name
from .symbol_kinds import type_like_kind_names
from .io_primitive_kinds import (
    KIND_ATTRIBUTE,
    KIND_FUNCTION,
    KIND_METHOD,
    read_not_called,
)
from .call_constructs import first_site_match
from .io_boundary import (
    suppresses_resource_naming_finding,
    _UNRESOLVED_MODULE_PLACEHOLDERS_IO,
    call_site_attr_carriers,
    call_site_modes,
    call_site_target_kinds,
    call_site_unfollowed_constructs,
    read_boundary_for_target_kind,
    strip_redundant_module_qualifier,
    target_kind_discriminated_primitives,
    target_kind_fallback_boundaries,
    target_kinds_cross_no_boundary,
)
from .ir import symbol_name_slot, symbol_path_slot, target_module_slot
from .yaml_catalogs import (
    CatalogueError,
    read_catalogue_yaml,
    reject_unknown_keys,
    unquoted_if_community,
)

if TYPE_CHECKING:
    from .cfg import DdgEdge, DefinitionExposure
    from .function_summaries import FunctionSummary
    from .io_boundary import IoBoundaryCatalog


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaintSource:
    """A function/method/attribute whose return-or-read value carries a taint label.

    Attributes:
        taint_label: The taint category (e.g. "plaintext", "key_material",
            "host_secret", "untrusted_input").
        module: The module or class path (e.g. "cryptography.fernet", "os").
        name: The function/method/attribute name (e.g. "Fernet.decrypt", "environ").
        kind: One of "function", "method", or "attribute".  ``"attribute"``
            covers bare reads like ``os.environ`` or ``sys.argv``; pairs with
            ``module_attr_ref`` edges emitted by the language analyzer
            (WI-guhok, WI-gapam).
        return_tainted: Whether the return (or read) value is tainted.
            ``False`` with no ``argument_tainted`` means the call taints NO
            value, and :func:`find_source_callers` mints nothing for it
            (WI-patit): the io_primitives ``returns_handle`` marker derives it
            for a handle constructor whose own configuration read is not data
            it hands back (``urllib.request.build_opener``).
        argument_tainted: Indices of arguments that become tainted (optional).
            Not modelled separately: a source declaring any keeps minting at
            the call, whatever ``return_tainted`` says.
        start_at: BFS seed origin. Default ``"caller"``
            seeds at the function that *calls* a source — appropriate for
            value-tainting sources like ``os.environ.get`` or
            ``Fernet.decrypt``. ``"callee"`` seeds at the source-callee
            symbol itself, which models reachability-from-entry semantics
            for synthetic entry-point sources: a CLI handler like
            ``cmd_sketch`` declared with ``start_at: callee`` taints every
            symbol reachable downstream of itself, not every symbol
            reachable downstream of its dispatcher. Project-local
            catalogs declaring runtime/extras/dev CLI handlers as sources
            use ``"callee"`` so reachability is precisely scoped.
    """

    taint_label: str
    module: str
    name: str
    kind: str  # axis: io-primitive-kind (ADR-0059) -- copied from IoPrimitive.kind or from the YAML section
    return_tainted: bool = True
    argument_tainted: tuple[int, ...] = ()
    start_at: str = "caller"  # "caller" or "callee"
    # The io_primitives boundary this source was auto-derived from, drawn
    # from io_boundary.CATALOG_BOUNDARY_TYPES (WI-vazal). Empty string for a
    # YAML-DECLARED source (crypto, key_material, project-local catalogs),
    # which has no boundary because it did not come from an io_primitives
    # entry.
    #
    # WHY IT IS CARRIED. AUTO_SOURCE_LABEL_MAP collapses five boundaries —
    # net_recv, ipc_recv, db_read, navigation_read and command_line_read —
    # into the single label `untrusted_input`. Without the boundary, "a
    # request body reached the database" and "a row read from the database
    # reached the database" are the same fact downstream, and on an
    # ORM-backed application the second dominates. Keeping the boundary makes
    # them separable WITHOUT changing the label, so no published claim
    # changes meaning.
    source_boundary: str = ""
    # Non-empty only for a source derived from a primitive whose boundary the
    # STREAM ARGUMENT decides (WI-lipis) -- c's ``stdio.fgets`` is declared
    # under fs_read AND ipc_recv, and which one is true depends on what the
    # third argument was bound from. The sink side's ``requires_mode_boundary``
    # is the same idea; this is that idea on the axis no mode literal can
    # answer.
    #
    # WHY A SOURCE NEEDS IT AT ALL, given that ``_narrow_by_target_kind`` already
    # picks the row for io-boundaries. Only the MINTING row survives derivation
    # here -- ``fs_read`` is deliberately absent from AUTO_SOURCE_LABEL_MAP --
    # so the fs_read row simply does not become a TaintSource, and the ipc_recv
    # one would then match ``fgets`` by NAME at every call site, including the
    # file reads the boundary tagger correctly classified fs_read. Taint and
    # io-boundaries would then give one call two different answers.
    #
    # Empty means UNCONDITIONAL, which is what every other source is and must
    # stay: ``scanf`` reads stdin whatever its arguments say.
    #
    # It holds a BOUNDARY -- the one the call's target kind must resolve to --
    # not a target kind, which is what ``IoPrimitive.requires_target_kind``
    # holds (``std_stream``); hence the different name (WI-dinop).
    requires_target_boundary: str = ""
    # True on the ONE entry of a target-kind-gated primitive that an
    # ABSTAINING stamp (absent, unknown, or disagreeing across collapsed
    # sites) still admits -- the entry derived from the row ``classify_call``
    # falls back to (``abstains_to``, else the first declared). Without it the
    # matcher would admit only unconditional entries on an abstention, and an
    # unstamped ``bufio.NewScanner`` (fallback ``ipc_recv``) would mint nothing
    # while ``io-boundaries`` tags the same edge ``ipc_recv``: one catalogue,
    # two answers. Set by the derivation from the same reordered row list the
    # classifier reads, never by hand (INV-minol).
    abstention_fallback: bool = False
    #: True for a row from a file declaring ``provenance: community``: a
    #: community taint file, or the community io_primitives overlay the row
    #: was derived from (ADR-0061). Read as :attr:`unvouched` by the shared
    #: row choice (INV-tobur). Stamped at load, never read from the YAML.
    community: bool = False

    @property
    def qualified_name(self) -> str:
        """Full dotted name: module.name."""
        return f"{self.module}.{self.name}"

    @property
    def unvouched(self) -> bool:
        """The bit :func:`io_boundary.gate_named_entry` sorts on (ADR-0047):
        a vouched row is preferred to a community twin, as io-boundaries
        prefers it for the same call (INV-tobur)."""
        return self.community


#: The one ``TaintSink.trust_level`` value that changes a verdict (WI-lukoz).
TRUST_LEVEL_TRUSTED: Final[str] = "trusted"


@dataclass(frozen=True)
class TaintSink:
    """A function/method/attribute that should not receive tainted data.

    Attributes:
        zone: The trust zone: a built-in one (an ``AUTO_SINK_ZONE_MAP``
            value such as "host_fs" or "network", or ADR-0060's
            "code_execution" / "dom_injection") or one a user sink catalogue
            declares (e.g. PlazaFlow's "relay").
        trust_level: The trust level (e.g. "untrusted", "semi-trusted").
            Exactly one value has an effect: ``"trusted"``
            (:data:`TRUST_LEVEL_TRUSTED`), which a project declares on a sink
            that is safe in context. Its flows are excluded from a verdict's
            evidence and DISCLOSED in ``trusted_sink_flows`` (WI-lukoz). Every
            other value, ``"semi-trusted"`` included, is carried and inert.
            Read it through :attr:`trusted`, which withholds a community
            row's trust.
        module: The module or class path.
        name: The function/method/attribute name.
        kind: One of "function", "method", or "attribute".
        requires_mode_boundary: Non-empty only for a sink derived from a
            DUAL-CLASSIFIED I/O primitive, where the call's mode argument
            decides whether the boundary is crossed at all. ``builtins.open``
            is ``fs_read`` by default and ``fs_write`` only when handed
            ``"w"``/``"a"``/``"x"``, so its host_fs sink carries
            ``requires_mode_boundary="fs_write"`` and does not fire on ``open(p)``.

            Empty is the default and means UNCONDITIONAL, which is what the
            overwhelming majority of sinks are and must stay: ``os.remove``
            takes no mode, so gating it on mode evidence would delete every
            real deletion from the violation set — a false negative in a
            security gate, the expensive direction.
        requires_target_boundary: The mirror of ``TaintSource``'s field on
            the WRITE side (WI-suhug). Non-empty only for a sink derived from a
            primitive declared under two or more write boundaries -- go's
            ``io.WriteString`` is ``fs_write`` to a file, ``ipc_send`` to a
            child's ``StdinPipe``, ``net_send`` to a connection and ``logging``
            to stderr, and which one depends on what its first argument was
            bound from. The stamp is resolved in the WRITE direction
            (``std_stream`` is ``logging`` here and ``ipc_recv`` for a source).
        abstention_fallback: See ``TaintSource`` (INV-minol). True on the
            sink derived from the row an unstamped call falls back to, so that
            an abstention keeps the fallback row's sink (``host_fs`` for
            ``io.WriteString``, ``logging`` for ``fmt.Fprintf``) instead of
            deleting the finding.
    """

    zone: str
    trust_level: str
    module: str
    name: str
    kind: str  # axis: io-primitive-kind (ADR-0059) -- copied from IoPrimitive.kind or from the YAML section
    resource_naming_only: bool = False
    """The tainted value can only be SELECTING which resource this sink acts on.

    WI-bulag / arc T9, owner ruling 2026-09-13. Set from the catalogue row's
    ``resource_naming`` annotation via
    :func:`io_boundary.suppresses_resource_naming_finding`, which requires all
    three of: positions declared as resource-naming, an EXPLICIT declaration
    that the sink takes no content argument, and ``danger`` false. The middle
    condition is the soundness guard -- the walk carries no argument identity,
    so for a sink that takes BOTH a resource name and content a finding cannot
    be attributed to an argument and must not be suppressed.
    """
    requires_mode_boundary: str = ""
    requires_target_boundary: str = ""
    abstention_fallback: bool = False
    #: ADR-0061 ruling 2 (WI-savoh): True for a row from a file declaring
    #: ``provenance: community``. ``trust_level: trusted`` only takes flows OUT
    #: of a verdict's evidence, the half an unvouched row may not do, so such a
    #: row's trust is withheld (:attr:`trusted`) and the verdict names it
    #: (:meth:`TaintCatalog.withheld_community_trust`). Stamped at load, never
    #: read from the YAML.
    community: bool = False

    @property
    def qualified_name(self) -> str:
        """Full dotted name: module.name."""
        return f"{self.module}.{self.name}"

    @property
    def trusted(self) -> bool:
        """Whether this sink's flows are set aside as trusted (WI-lukoz, WI-savoh)."""
        return self.trust_level == TRUST_LEVEL_TRUSTED and not self.community

    @property
    def unvouched(self) -> bool:
        """The bit the shared row choice sorts on; see :attr:`TaintSource.unvouched`."""
        return self.community


@dataclass(frozen=True)
class TaintSanitizer:
    """A function that transforms one taint label into another.

    Attributes:
        input_taint: The taint label consumed (e.g. "plaintext").
        output_taint: The taint label produced (e.g. "ciphertext").
        qualified_name: Full dotted name (e.g. "cryptography.fernet.Fernet.encrypt").
    """

    input_taint: str
    output_taint: str
    qualified_name: str
    #: INV-pojib: True when this entry came from the operator's own file
    #: (``--taint-sanitizers``, a claims-file ``extra_catalogs:`` block or a
    #: ``taint_sanitizers.d`` channel) with no ``provenance: community`` line,
    #: rather than the shipped one. Stamped once where the user layer is
    #: assembled, so every consumer reads the same answer instead of trying to
    #: re-derive provenance from a path it no longer has.
    user_supplied: bool = False
    #: ADR-0061 ruling 2 (WI-dikit): True when this entry came from a file
    #: declaring ``provenance: community`` -- shipped, or named by a taint
    #: channel, claims file or flag with the line intact. A community
    #: sanitizer REMOVES a finding, which is the half an unvouched row may not
    #: do, so the walks do not treat it as a barrier: the flow is reported and
    #: names it (``TaintFlowFinding.withheld_sanitizers``). Stamped at load, like
    #: ``user_supplied``, never read from the YAML.
    community: bool = False

    @property
    def short_name(self) -> str:
        """Extract the shortest unambiguous suffix.

        For dotted names (Python style), takes the last two segments:
        "cryptography.fernet.Fernet.encrypt" → "Fernet.encrypt"

        For double-colon names (Rust style), takes the last segment:
        "aes_gcm::Aes256Gcm::encrypt" → "encrypt"
        """
        if "::" in self.qualified_name:
            return self.qualified_name.rsplit("::", 1)[-1]
        parts = self.qualified_name.rsplit(".", 2)
        if len(parts) >= 2:
            return f"{parts[-2]}.{parts[-1]}"
        return self.qualified_name


# Catalog entries that flow through the callee index and the user-override
# merge. Both expose the (module, name, kind) triple those helpers key on.
# Deliberately NOT widened to TaintSanitizer: every call site passes a
# source or sink list, and widening would claim a capability untested here.
TaintEntry = Union[TaintSource, TaintSink]

# The user-override merge is type-PRESERVING: hand it sources and you get
# sources back. Widening its return to TaintEntry would let a merged
# source+sink mapping be assigned onto a sources-only catalog field.
TEntry = TypeVar("TEntry", bound=TaintEntry)


def _qualify(module: str, name: str) -> str:
    """``module.name``, or the bare name when the entry declares no module.

    A YAML-declared source may have no module at all, and ``".remove"`` is a
    lookup key that matches nothing — worse than the bare name, because it
    looks qualified.
    """
    return f"{module}.{name}" if module else name


# ---------------------------------------------------------------------------
# What the ADR-0017 §3a walk RETURNED, as its own fact (INV-zidur).
# ---------------------------------------------------------------------------
# ``analysis_method`` answers "which analysis produced this finding". It
# cannot also answer "what did the walk conclude": the label is chosen on
# ``fn_has_ddg`` — *did the DDG cover the source function* — so ``ddg_mixed``
# means "the DDG covered the function", and inside it live *refuted*,
# *escaped* AND *never ran*. The last arises because every guard above the
# walk (same-function, recorded sink call lines, a tracked source def, sink
# lexically after source) can fail with ``fn_has_ddg`` still true. Treating
# every ``ddg_mixed`` alike would remove findings on the authority of a walk
# that did not execute.
#
# A SEPARATE FIELD, NOT A FOURTH METHOD VALUE. ``structural`` versus
# ``ddg_mixed`` separates two different ANALYSES; this separates one
# analysis's RESULTS, a different axis. Folding a verdict into a method name
# would put two facts under one name, and would change the meaning of every
# published use of ``ddg_mixed`` (docs/measurements/0006,
# docs/VERIFY-CLAIMS-SCOPE.md).
#
# §3a removes a flow on ``walk_verdict`` (WI-kabif); ``walk_blocked_by`` is
# recorded only, so the population each guard stops can be measured. No
# verdict moves because of the scalar ``walk_blocked_by``.
#: Why the §3a walk did not run, when the DDG DID cover the source function.
#: Most ``ddg_mixed`` rows are ``not_attempted``, so "which guard stopped it"
#: is the question that prices a remedy. It is recorded here, at the guards,
#: because answering it from outside the code would mean a second copy of the
#: guard conditions, which could drift from these.
WALK_BLOCKED_CROSS_FUNCTION: str = "cross_function"
WALK_BLOCKED_NO_SOURCE_CALL_LINE: str = "no_source_call_line"
WALK_BLOCKED_NO_SINK_CALL_LINE: str = "no_sink_call_line"
WALK_BLOCKED_SOURCE_NOT_TRACKED: str = "source_not_tracked"
WALK_BLOCKED_SINK_BEFORE_SOURCE: str = "sink_before_source"
#: WI-jusoj (a): the sink is called ON the source's line, so it can CONTAIN the
#: source as an argument (``requests.post(url, headers={"A": os.environ["K"]})``)
#: and no line-ordered walk can adjudicate it. NOT ``sink_before_source``,
#: whose rows INV-muhij keeps from carrying a verdict alone: a same-line row
#: keeps carrying it, because "the sink is not after the source" was never
#: evidence that the source's value does not reach it.
WALK_BLOCKED_SOURCE_LINE_SINK: str = "sink_on_source_line"

WALK_BLOCKERS: frozenset[str] = frozenset({
    WALK_BLOCKED_CROSS_FUNCTION,
    WALK_BLOCKED_NO_SOURCE_CALL_LINE,
    WALK_BLOCKED_NO_SINK_CALL_LINE,
    WALK_BLOCKED_SOURCE_NOT_TRACKED,
    WALK_BLOCKED_SINK_BEFORE_SOURCE,
    WALK_BLOCKED_SOURCE_LINE_SINK,
})

#: ``reached`` / ``refuted``: the walk found the tainted value at the sink,
#: or exhausted every route and did not. Deliberately not ``confirmed`` /
#: ``unconfirmed``: a CLAIM's ``confirmed`` (no flow found) prints beside them
#: and means the opposite fact (WI-bujum).
WALK_VERDICT_REACHED: str = "reached"
WALK_VERDICT_REFUTED: str = "refuted"
WALK_VERDICT_ESCAPED: str = "escaped"
WALK_VERDICT_NOT_ATTEMPTED: str = "not_attempted"
WALK_VERDICT_UNAVAILABLE: str = "unavailable"
#: The walk exhausted every route it could follow, but one of the definitions
#: it relied on was written where a name it does not follow may reach the
#: value (ADR-0017 §7b, WI-buzup). Neither removed nor reported: the flow goes
#: to ``withheld_flows`` and a confirming verdict on its claim is withheld.
WALK_VERDICT_WITHHELD: str = "withheld"

WALK_VERDICTS: frozenset[str] = frozenset({
    WALK_VERDICT_REACHED,
    WALK_VERDICT_REFUTED,
    WALK_VERDICT_ESCAPED,
    WALK_VERDICT_NOT_ATTEMPTED,
    WALK_VERDICT_UNAVAILABLE,
    WALK_VERDICT_WITHHELD,
})


def walk_verdict_for(
    reached: bool | None, *, ran: bool, covered: bool,
) -> str:
    """Name what the §3a walk did, from its result and whether it ran at all.

    ``reached`` is :func:`_ddg_taint_reaches`'s three-valued return, whose
    discipline is already documented there: ``True`` found a dependence,
    ``False`` exhausted every route with nothing unexplained, ``None`` means
    the value escaped tracked ground on some route. The two negatives are NOT
    interchangeable — "I looked everywhere and it is not there" and "I lost
    track of it" license opposite actions, and escapes are common (INV-busis).

    ``ran`` and ``covered`` carry what ``reached`` cannot say, because the walk
    is guarded: ``covered`` is ``fn_has_ddg`` (the DDG held reaching-def data
    for this flow's source function at all) and ``ran`` is whether the
    preconditions above the call were met. ``ran`` implies ``covered``; the
    remaining pairing is not a state the caller can produce, and is resolved in
    the informative direction rather than by an assertion that would turn a
    labelling question into a crash.
    """
    if ran:
        if reached is True:
            return WALK_VERDICT_REACHED
        if reached is False:
            return WALK_VERDICT_REFUTED
        return WALK_VERDICT_ESCAPED
    return (
        WALK_VERDICT_NOT_ATTEMPTED if covered else WALK_VERDICT_UNAVAILABLE
    )


def method_for_walk_verdict(verdict: str) -> str:
    """The PUBLISHED ``analysis_method`` name for a walk verdict.

    One function so the two vocabularies cannot drift: the verdict is the finer
    axis and the method is the coarse one every published document already
    reads. Deliberately many-to-one — three verdicts share ``ddg_mixed``, which
    is precisely the collapse INV-zidur exists to make visible WITHOUT changing
    what the coarse name means to an existing consumer.
    """
    if verdict == WALK_VERDICT_REACHED:
        return "ddg"
    if verdict == WALK_VERDICT_UNAVAILABLE:
        return "structural"
    return "ddg_mixed"


@dataclass
class TaintFlowFinding:
    """A reported taint-flow violation or confirmed path.

    Attributes:
        taint_label: The taint category that flowed to the sink.
        source_symbol: Symbol ID of the function containing the taint source.
        source_primitive: Name of the taint source function.
        sink_symbol: Symbol ID of the sink function call.
        sink_primitive: Name of the sink function.
        source_module / sink_module: The MODULE declared by the catalog entry
            that matched, which is not recoverable from the emitted symbol.
            An emitted symbol may record a package (``go:net/http:0-0:Do``)
            where the catalog records package.Type (``net/http.Client``);
            without both, a reader cannot tell a correct match from a
            short-name collision without re-running the matcher.
        sink_zone: Trust zone of the sink.
        sanitized: Whether all paths from source to sink are sanitized.
        confidence: ``precise`` only where the ADR-0017 §3a walk actually
            confirmed a data dependence; ``approximate`` everywhere else. NOT
            "DDG-backed" — running the DDG is not the same as having used it,
            and stamping ``precise`` on the strength of a walk whose result was
            not used would overclaim (INV-sadah). ``followed`` for a finding
            of ``cxx_value_flow``, which that walk had no part in.
        analysis_method: ``structural`` (the DDG held no reaching-def data
            for THIS FLOW'S SOURCE FUNCTION — the language has no def/use
            extractor, or that particular function was not analyzed — so no
            walk was possible), ``ddg`` (the walk ran and confirmed a
            dependence), or ``ddg_mixed`` (the walk did not confirm one:
            reaching-def data covered the source function, but a guard above
            the walk failed, ``not_attempted``, or the walk ran and lost the
            value, ``escaped``; a flow the walk refuted is removed, so it never
            carries this label. Inclusion rests on call-graph reachability).
            ``walk_verdict`` says which. ``cxx_value_flow``: the finding came
            from following the value through C++ code, not from a call path. ``confidence``
            collapses the last two into ``approximate``; this is the finer
            axis, because "the analysis looked and found nothing" and "the
            analysis could not look" are different facts. The discriminant is
            per FUNCTION, not per repository, so the field describes the flow
            rather than which languages the repo happens to contain
            (INV-karud a3).
        path: Symbol IDs along ONE call-graph route from source to sink —
            a witness, not "the path". A source frequently reaches a sink by
            several equally-valid routes and this reports one of them; the
            others are real and are not listed. Which one is a DECLARED
            tie-break (BFS visiting each node's callees in sorted id order),
            not an artifact of iteration order: adjacency is set-valued, and
            following ``str`` set iteration would make the middle hops depend
            on ``PYTHONHASHSEED`` (INV-havos). Reproducible, but still one
            witness — a consumer that
            needs "every route" must not read this field as if it were that.
    """

    taint_label: str
    source_symbol: str
    source_primitive: str
    sink_symbol: str
    sink_primitive: str
    sink_zone: str
    sanitized: bool
    confidence: str  # "approximate" / "precise" / "followed"
    # "structural" / "ddg" / "ddg_mixed" / "cxx_value_flow"
    analysis_method: str
    path: list[str] = field(default_factory=list)
    # WHICH sanitizer made this flow safe, and whether the analysed
    # repository is the one that said so (INV-pojib). ``sanitized`` alone says
    # "a sanitizer protects this route" but not whose — and a repo-supplied
    # entry naming a no-op function can turn `violated` into `confirmed`, so a
    # verdict must be able to say who vouched. Both tuples name QUALIFIED
    # sanitizer names;
    # ``sanitized_by_user_supplied`` is the subset that came from a
    # project-local catalogue, kept as its own tuple rather than a bool so a
    # verdict can mark the repo-supplied ones individually when a route crosses
    # several. Empty whenever ``sanitized`` is False.
    sanitized_by: tuple[str, ...] = ()
    sanitized_by_user_supplied: tuple[str, ...] = ()
    # ADR-0061 ruling 2 (WI-dikit): COMMUNITY sanitizers the route crosses and
    # that were NOT credited. Such a sanitizer would have cleared this flow had
    # it been vouched for; it is named so the reader knows the finding rests on
    # withholding it, and what vouching for it would change. Empty when none.
    withheld_sanitizers: tuple[str, ...] = ()
    source_module: str = ""
    sink_module: str = ""
    # The io_primitives boundary the SOURCE was derived from
    # (io_boundary.CATALOG_BOUNDARY_TYPES), carried through from the matched
    # TaintSource (WI-vazal). Empty for a YAML-declared source, which has no boundary.
    # Lets a consumer separate "data off the wire reached the database" from
    # "a row read from the database reached the database" without either
    # flow's taint_label changing — so no published claim changes meaning.
    source_boundary: str = ""
    #: INV-zidur: WHAT THE §3a WALK RETURNED, which is a different fact from
    #: WHICH analysis ran (``analysis_method``). One of :data:`WALK_VERDICTS`,
    #: or ``""`` for a finding deserialized from a map written before the field
    #: existed. ``ddg_mixed`` covers THREE of these — ``refuted`` (the walk
    #: exhausted every route and found no dependence), ``escaped`` (the value
    #: left tracked ground, so the walk knows nothing) and ``not_attempted``
    #: (the DDG covered the function but a guard above the call was not met, so
    #: the walk never executed) — and they must not be treated alike:
    #: dropping every ``ddg_mixed`` would remove findings on the authority of
    #: a walk that did not run.
    #:
    #: ACTED ON (WI-kabif): §3a removes a flow whose verdict is ``refuted`` --
    #: and ONLY that one, since ``escaped`` is ignorance.
    #: A consumer reading this field is therefore reading the thing that
    #: decides removal, not a label beside it.
    walk_verdict: str = ""
    resource_naming_only: bool = False
    """This finding's sink can only have been told WHICH resource to act on.

    WI-bulag / arc T9. Carried from :attr:`TaintSink.resource_naming_only`, so
    a consumer can DISCLOSE these rather than counting them in a headline --
    the ADR-0049 shadow discipline, not a deletion. The finding remains a TRUE
    POSITIVE on the correctness axis (WI-gohok's 2026-08-27 ruling is explicit
    that the config flow stays true); what it is not is USEFUL, and the second
    number is what this field feeds.
    """
    trusted_sink: bool = False
    """This finding's sink was declared ``trust_level: trusted`` (WI-lukoz).

    A project catalogue's statement that the sink is safe in context. Carried,
    like :attr:`resource_naming_only`, so a consumer can EXCLUDE and DISCLOSE
    the flow rather than lose it: the flow is real, the project has said it
    is acceptable, and the count of such flows is reported beside the verdict.
    """
    #: The FIRST guard that stopped the §3a walk, for a finding whose
    #: ``walk_verdict`` is ``not_attempted`` (INV-zidur). One of :data:`WALK_BLOCKERS`;
    #: ``""`` for every other verdict, where the question does not arise.
    #:
    #: FIRST, not all: the guards are evaluated in a fixed order and reported in
    #: that order, so the counts partition the population rather than
    #: double-counting a flow that fails several. A remedy for the top blocker
    #: therefore promotes flows to the NEXT one rather than to the walk, and a
    #: reader must not add the categories up as if each were independently
    #: addressable.
    walk_blocked_by: str = ""
    #: What the WHOLE GROUP reported, for a collapsed row (INV-muhij
    #: Finding A).
    #:
    #: The two scalars above describe ONE finding. On a collapsed row they are
    #: ``grp[0]``'s, so on their own a row could print ``walk_blocked_by:
    #: sink_before_source`` while standing for members whose walk ran, or was
    #: blocked somewhere else entirely — and groups containing a
    #: ``sink_before_source`` member are frequently NOT unanimous.
    #:
    #: §3a's removal (WI-kabif) reads the scalar ``walk_verdict``, never
    #: these. verify-claims' rule that a ``sink_before_source`` row may not
    #: carry a verdict alone (INV-muhij) has to read a fact that is true of
    #: everything the row stands for, and the scalar is not one. A rule may
    #: act on ``walk_blocked_by_values == ("sink_before_source",)``; it may
    #: not act on the scalar.
    #:
    #: UNIONED LIKE THEIR SIBLINGS in :func:`collapse_unadjudicated_flows`,
    #: and NEVER EMPTY for the same reason the primitive tuples are not:
    #: ``__post_init__`` derives the singleton. ``""`` is a VALUE here (the walk
    #: ran), not an absence — dropping it would make a mixed group read as
    #: unanimous, which is the exact misreading these fields exist to prevent.
    #:
    #: ``_values`` rather than a plural because ``walk_blocked_by`` does not
    #: pluralise, and because that is already this project's spelling for
    #: "the collapsed sites disagreed about a per-site key".
    walk_verdict_values: tuple[str, ...] = ()
    walk_blocked_by_values: tuple[str, ...] = ()
    #: THE AUTHORITATIVE STATEMENT OF WHAT THIS FINDING CLAIMS (INV-karud).
    #:
    #: The scalar ``source_primitive`` / ``sink_primitive`` / ``sink_symbol``
    #: fields above assert that ONE named primitive reached ONE other named
    #: primitive. For a flow the ADR-0017 §3a walk adjudicated
    #: (``analysis_method == "ddg"``) that claim is earned. For every other
    #: flow inclusion rests on call-graph reachability alone, and emitting one
    #: such finding per (source call site, sink call site) pair asserts n x m
    #: data dependences from a walk that established none of them, and most
    #: such rows would restate a situation already reported.
    #:
    #: So an unadjudicated finding is collapsed to one per situation —
    #: (taint_label, source_symbol, sink_zone, sanitized, source_boundary,
    #: analysis_method, resource_naming_only, trusted_sink) — and these tuples
    #: carry the full sets it stands for:
    #: "symbol S reads {source_primitives} and reaches zone Z via
    #: {sink_primitives}". Names are MODULE-QUALIFIED (clause a1: a reader must
    #: be able to confirm the match by catalogue lookup, and the emitted symbol
    #: frequently does not carry the module the entry declared — WI-joruv).
    #:
    #: They are NEVER empty: ``__post_init__`` derives singletons from the
    #: scalars, so a hand-built finding is not silently primitive-less to the
    #: consumers that read the tuple. The scalars survive as the witness the
    #: ``path`` belongs to, and are always members of their tuple.
    source_primitives: tuple[str, ...] = ()
    sink_primitives: tuple[str, ...] = ()
    sink_symbols: tuple[str, ...] = ()
    #: Every sink CALL SITE this finding stands for, as ``(caller, callee)``
    #: pairs (INV-kakad). NOT the callers alone and NOT the callees alone,
    #: because BOTH sides multiply:
    #:
    #: * ONE callee (a shell ``redirect.>``) reached from TWO callers (a
    #:   file node, and a function it reaches). One sink name, two sites.
    #: * FOUR callees (``open``, ``file.write``, ``os.makedirs``,
    #:   ``shutil.copyfile``) all called from ONE caller. One caller, four
    #:   sites.
    #:
    #: ``sink_symbols`` (callees) alone shows neither multiplicity, which
    #: leaves ``collapsed_flow_count`` unreconcilable against the repository.
    #: With the pairs emitted the multiplier is bounded by
    #: ``len(source_primitives) * len(sink_call_sites)``, and any shortfall is
    #: reachability having excluded a pair.
    sink_call_sites: tuple[tuple[str, str], ...] = ()
    #: For a sink that is a stream OBJECT (an attribute row), the calls it was
    #: written through (INV-hopib), as ``<callee>@<line>`` -- ``json.dump@9``
    #: for ``json.dump(secret, sys.stdout)``. The stream has no arguments of its
    #: own, so without these the record names a sink a reader cannot check the
    #: value against. Empty for a call sink, and for a stream every use of which
    #: was outside a call. A stream carried ONLY by calls that are themselves
    #: sinks in the same zone is not a finding at all (``_subsume_sink_sites``).
    sink_carriers: tuple[str, ...] = ()
    #: The functions whose RETURN VALUE carried the source's value to
    #: ``source_symbol``, sorted (INV-komoj). Empty when ``source_symbol`` reads the
    #: source itself. Non-empty means ``source_symbol`` CALLS one of these and
    #: the value came back out of the call -- :func:`_lift_returned_sources`
    #: made that call site a source -- so a reader looking for the read of
    #: ``source_primitives`` in ``source_symbol``'s body will not find it there.
    #: A set, not a route: a collapsed row unions its members' sets, and one
    #: chain's order would claim a single route the group does not have.
    source_returned_by: tuple[str, ...] = ()
    #: The members of ``source_primitives`` that are a request handler's own
    #: request PARAMETER (:func:`parameter_seeds`), not a call the code made:
    #: ``http.server.self`` is the ``self`` of an ``http.server`` handler
    #: method, ``express.req`` an Express handler's ``req``. The primitive is
    #: spelled ``<framework module>.<parameter>`` like any other, and nothing
    #: in that spelling says no call named it, so a reader is told here and
    #: the text view names it "the request" (WI-surur). Unioned on collapse.
    source_parameters: tuple[str, ...] = ()
    #: The value's own route, for a flow that was followed value by value
    #: (``cxx_value_flow``): where it was read, each call it was passed at, and
    #: the position it is used in, each with ``path:line`` and the expression.
    #: ``path`` names functions only, and a sink that is not a call (an index,
    #: pointer arithmetic) has no symbol of its own. Empty for every other flow.
    value_route: tuple[str, ...] = ()
    #: How many (source call site, sink call site) pairs this finding stands
    #: for. 1 for an uncollapsed or adjudicated finding. Kept so the pair count
    #: stays available to a consumer that wants it rather than being traded
    #: away for the situation count.
    collapsed_flow_count: int = 1

    def __post_init__(self) -> None:
        """Derive the tuples from the scalars when a caller did not set them.

        A ``()`` default reads as "this finding names no primitives", which is
        never true — so the derivation lives here rather than at the call
        sites, where the two propagators, the collapse pass and every test
        fixture would each have to remember it, and a second home for one
        fact drifts (L53).
        """
        if not self.source_primitives:
            self.source_primitives = (
                _qualify(self.source_module, self.source_primitive),
            )
        if not self.sink_primitives:
            self.sink_primitives = (
                _qualify(self.sink_module, self.sink_primitive),
            )
        if not self.sink_symbols:
            self.sink_symbols = (self.sink_symbol,)
        # ``not`` rather than ``is None`` would be wrong here in a
        # way it is not above (INV-muhij) — ``("",)`` is a legitimate derived value and
        # must not be re-derived on every construction, but ``()`` is the
        # "caller did not set it" default. ``len(...) == 0`` says exactly that.
        if len(self.walk_verdict_values) == 0:
            self.walk_verdict_values = (self.walk_verdict,)
        if len(self.walk_blocked_by_values) == 0:
            self.walk_blocked_by_values = (self.walk_blocked_by,)

    @property
    def verdict(self) -> str:
        """Return verdict string based on sanitization status."""
        return "confirmed_safe" if self.sanitized else "violated"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-friendly dict.

        ``source_module`` / ``sink_module`` / ``source_boundary`` ARE EMITTED.
        Those are precisely the three fields whose own docstrings justify them
        as *not recoverable from the emitted symbol* — the module a catalog
        entry declared (WI-joruv) and the io_primitives boundary the source
        came from (WI-vazal) — so dropping them here would make a serialized
        finding strictly weaker than the object it came from, and a JSON
        consumer would lose the "data off the wire reached the database"
        versus "a row read from the database reached the database" split.
        """
        return {
            "taint_label": self.taint_label,
            "source_symbol": self.source_symbol,
            "source_primitive": self.source_primitive,
            "source_module": self.source_module,
            "sink_symbol": self.sink_symbol,
            "sink_primitive": self.sink_primitive,
            "sink_module": self.sink_module,
            "sink_zone": self.sink_zone,
            "source_boundary": self.source_boundary,
            "verdict": self.verdict,
            "sanitized": self.sanitized,
            "confidence": self.confidence,
            "analysis_method": self.analysis_method,
            # The finer axis beside the coarse one (INV-zidur): three
            # different walk outcomes share ``ddg_mixed``, and a JSON consumer
            # that cannot tell them apart cannot tell removal-on-knowledge
            # from removal-on-ignorance.
            "walk_verdict": self.walk_verdict,
            "walk_blocked_by": self.walk_blocked_by,
            # WI-bulag: a consumer that cannot see this cannot tell an
            # excluded flow from an absent one.
            "resource_naming_only": self.resource_naming_only,
            # WI-lukoz: likewise for a sink the project declared trusted.
            "trusted_sink": self.trusted_sink,
            # The scalars are the REPRESENTATIVE's (INV-muhij Finding A). A
            # consumer deciding what a collapsed row is entitled to claim must
            # read the union, so serializing only the scalars would leave the
            # misreading in place for every JSON consumer.
            "walk_verdict_values": list(self.walk_verdict_values),
            "walk_blocked_by_values": list(self.walk_blocked_by_values),
            "path": self.path,
            # Emitted because a JSON consumer asking "is this clean verdict
            # resting on something the analysed repo said about itself" should
            # not have to parse it out of the prose in ``details`` (INV-pojib);
            # this module's property test also requires every declared field
            # to serialize.
            "sanitized_by": list(self.sanitized_by),
            "sanitized_by_user_supplied": list(self.sanitized_by_user_supplied),
            "withheld_sanitizers": list(self.withheld_sanitizers),
            # The sets are what the finding actually claims (INV-karud).
            # Serializing only the witness scalars would put the n x m
            # over-claim back for every consumer that reads JSON.
            "source_primitives": list(self.source_primitives),
            "sink_primitives": list(self.sink_primitives),
            "sink_symbols": list(self.sink_symbols),
            "sink_call_sites": [list(site) for site in self.sink_call_sites],
            "sink_carriers": list(self.sink_carriers),
            "collapsed_flow_count": self.collapsed_flow_count,
            # The value reached ``source_symbol`` by return (INV-komoj).
            "source_returned_by": list(self.source_returned_by),
            "source_parameters": list(self.source_parameters),
            "value_route": list(self.value_route),
        }


#: The two ``analysis_method`` values that mean "inclusion rests on call-graph
#: reachability, not on a confirmed data dependence". ``structural`` = no
#: reaching-def data existed for the source function so no walk was possible;
#: ``ddg_mixed`` = the walk did not confirm one (it was not attempted, or it ran
#: and lost the value; a refuted flow is removed). Different facts, same
#: consequence for what the finding is entitled to claim.
UNADJUDICATED_METHODS = frozenset({"structural", "ddg_mixed"})


def collapse_unadjudicated_flows(
    findings: list[TaintFlowFinding],
) -> list[TaintFlowFinding]:
    """Collapse unadjudicated pair findings into one finding per situation.

    INV-karud. A finding whose ``analysis_method`` is in
    :data:`UNADJUDICATED_METHODS` was included because a call path exists, not
    because a data dependence was shown — so "primitive P1 reached primitive
    P2" is more than the analysis established. What it did establish is "symbol
    S reads {P1..Pn} and reaches zone Z via {Q1..Qm}", which is one fact rather
    than n x m of them.

    TWO MULTIPLIERS ARE REMOVED HERE:

    * the |sources| x |sinks| product inside one symbol. It scales with the
      CATALOGUE rather than the code — adding another browser global adds
      rows to a repo whose source did not change.
    * distinct call-graph ROUTES to the same primitive pair, which
      are distinct rows because the consumer's flow identity keys on ``path``.
      ``path`` is documented as one witness route, not the route set, so a
      second witness was never a second fact.

    Grouping on neither primitive is what addresses both at once; a key built
    from the pair would leave the route multiplier standing.

    WHAT IS IN THE KEY, AND WHY EACH:

    ``taint_label``, ``source_symbol``, ``sink_zone``
        the situation itself — the unit a reader acts on ("is this function a
        problem?"), and the granularity a claim is written at.
    ``sanitized``
        a sanitized flow is excluded from the violation set. A group that mixed
        them would have to be counted both ways.
    ``source_boundary``
        WI-vazal split net_recv / ipc_recv / db_read inside the single
        ``untrusted_input`` label precisely so "a request body reached the
        database" and "a row read from the database reached the database" stay
        separable. Merging across it would undo that.
    ``analysis_method``
        ``ddg_mixed`` and ``structural`` are different facts about how hard the
        analysis looked, and INV-karud clause (a3) requires a reader to be able
        to tell them apart from the record.
    ``resource_naming_only``, ``trusted_sink``
        The two per-SINK flags the consumer EXCLUDES on (WI-bulag's class-R
        rows, WI-lukoz's ``trust_level: trusted``). Outside the key a group
        would take both from ``grp[0]`` alone: ``net.Dial("tcp", a)`` then
        ``fmt.Fprintln(con, os.Getenv("API_KEY"))`` would put the content flow
        and net.Dial's resource-naming flow in one ``network`` group keyed on
        net.Dial, and verify-claims would confirm "no secret reaches the
        network" with 0 flows — or, in the other member order, count the
        excluded sink as evidence. A flag in the key is ALL-members by
        construction: a group carries it only when every member does
        (WI-gajir).

    ADJUDICATED FLOWS PASS THROUGH UNTOUCHED. ``ddg`` means the walk confirmed
    a reaching-def chain from the variable the source defines to a use at the
    sink call site; that IS a pair claim, and such flows are a small share
    of the total, so collapsing them would trade earned precision for little
    reduction in noise.

    ORDER is first-appearance: each group is emitted where its first member
    was, adjudicated findings in place. Deterministic, and it keeps the
    consumer's "first five rows" rendering stable.

    THIS DOES NOT CHANGE ANY VERDICT. A claim verdict is a disjunction over its
    flows, and every filter the consumer applies — label, zone, ``sanitized``,
    ``resource_naming_only``, ``trusted_sink``, and the production-scope test,
    which reads ``source_symbol`` and nothing else — tests a field that is in
    this key. So no group can be half-included, and existence is preserved
    exactly. A NEW per-finding filter in ``verify_taint_claim`` must add its
    field here (WI-gajir): the scalars below are ``grp[0]``'s.
    (``walk_blocked_by_values`` is the one filter that reads a UNION instead,
    and it asks whether EVERY member carries the value, which is safe.)
    """
    slots: list[TaintFlowFinding | None] = []
    at: dict[tuple[Any, ...], int] = {}
    members: dict[tuple[Any, ...], list[TaintFlowFinding]] = {}
    for f in findings:
        if f.analysis_method not in UNADJUDICATED_METHODS:
            slots.append(f)
            continue
        key = (
            f.taint_label, f.source_symbol, f.sink_zone,
            f.sanitized, f.source_boundary, f.analysis_method,
            f.resource_naming_only, f.trusted_sink,
        )
        if key not in at:
            at[key] = len(slots)
            members[key] = [f]
            slots.append(None)
        else:
            members[key].append(f)

    for key, idx in at.items():
        grp = members[key]
        # ``replace`` rather than in-place assignment: this is a public
        # function and mutating findings the caller still holds is a side
        # effect the signature does not announce. ``__post_init__`` re-runs
        # and leaves the explicit tuples alone (it only fills EMPTY ones).
        slots[idx] = replace(
            grp[0],
            collapsed_flow_count=len(grp),
            source_primitives=tuple(sorted(
                {p for m in grp for p in m.source_primitives}
            )),
            sink_primitives=tuple(sorted(
                {p for m in grp for p in m.sink_primitives}
            )),
            sink_symbols=tuple(sorted(
                {sym for m in grp for sym in m.sink_symbols}
            )),
            # INV-kakad: unioned like its siblings, so the group names every
            # site it stands for and ``collapsed_flow_count`` can be checked
            # against |source_primitives| x |sink_call_sites|.
            sink_call_sites=tuple(sorted(
                {site for m in grp for site in m.sink_call_sites}
            )),
            # INV-hopib: every call the group's stream sinks were written through.
            sink_carriers=tuple(sorted(
                {c for m in grp for c in m.sink_carriers}
            )),
            # A route through a different barrier is a different sanitizer
            # credit, and INV-pojib requires the user-supplied ones to stay
            # individually nameable. Union, not the representative's tuple.
            sanitized_by=tuple(sorted(
                {b for m in grp for b in m.sanitized_by}
            )),
            sanitized_by_user_supplied=tuple(sorted(
                {b for m in grp for b in m.sanitized_by_user_supplied}
            )),
            withheld_sanitizers=tuple(sorted(
                {b for m in grp for b in m.withheld_sanitizers}
            )),
            # The scalars stay ``grp[0]``'s -- they are the witness the
            # ``path`` belongs to -- but the row also says what the REST of
            # the group reported, because a rule deciding whether this row may
            # carry a verdict alone has to read a fact true of every member,
            # and groups containing a ``sink_before_source`` member are
            # frequently not unanimous (INV-muhij Finding A).
            walk_verdict_values=tuple(sorted(
                {v for m in grp for v in m.walk_verdict_values}
            )),
            walk_blocked_by_values=tuple(sorted(
                {v for m in grp for v in m.walk_blocked_by_values}
            )),
            # INV-komoj: a group mixing a direct read with a returned one is
            # one situation ("S reads P and reaches Z"); the union keeps every
            # function the value came back through nameable.
            source_returned_by=tuple(sorted(
                {fn for m in grp for fn in m.source_returned_by}
            )),
            source_parameters=tuple(sorted(
                {p for m in grp for p in m.source_parameters}
            )),
        )
    return [s for s in slots if s is not None]


# ---------------------------------------------------------------------------
# Catalog container
# ---------------------------------------------------------------------------


# The two spellings the analyzers use for "receiver module could not be
# recovered". ADR-0017 §3a exempts both from module filtering; keeping them in
# one frozenset means every matcher tests both spellings, not just one.
#: Re-exported from :mod:`io_boundary`, which is the canonical home (the two
#: consumers must not drift about what "no module" looks like).
_UNRESOLVED_MODULE_PLACEHOLDERS = _UNRESOLVED_MODULE_PLACEHOLDERS_IO


def _lookup_named_entry(
    hits: Sequence[TaintEntry] | None,
    callee_name: str,
    module_hint: str | None,
    ambiguous_names: frozenset[str],
    call_construct: str | None = None,
    language: str | None = None,
    *,
    allow_short_name_fallback: bool = True,
):
    """Pick the matching catalog entry from ``hits`` by the rule
    :meth:`io_boundary.IoBoundaryCatalog.lookup_with_module` uses (WI-razol).

    ``hits`` is the index bucket for ``callee_name`` (entries registered under
    that short OR qualified name); each entry exposes ``module`` / ``name`` /
    ``kind`` / ``qualified_name`` attributes.

    THE RULE IS :func:`io_boundary.named_lookup_arm`, SHARED WITH
    ``lookup_with_module``, so taint and io-boundaries cannot drift apart on
    which row a call names (INV-foda). The arms, in order:

    * an entry whose ``qualified_name`` is the callee (separator-insensitive:
      ``std::env::consts`` is ``std::env.consts``) wins outright;
    * with a usable module hint, the entries the slot can name, preferring one
      whose module IS the slot (INV-vusum); none is a refusal -- a present,
      mismatched module means this is not the catalogued primitive
      (``sys.stdout.write`` is not ``asyncio.StreamWriter.write``; F156.A1);
    * with no usable hint (none, ``external`` or ``<external>``, ADR-0017 §3a),
      the shared kind-aware gate (:func:`io_boundary.gate_named_entry`,
      io-boundary:F3): an untyped method call never matches, a free-function
      call may match only a function-kind hit, and ``ambiguous_names`` is the
      meta-absent / non-Python safety net.

    Mode and target-kind narrowing happen in the caller, before this, as the
    io consumer narrows after it; the ROW CHOICE is the shared part.

    ``allow_short_name_fallback=False`` withholds the gate arm alone, as
    ``lookup_with_module``'s parameter of the same name does: the caller found
    the call BOUND to an in-repo symbol
    (:func:`io_boundary.short_name_fallback_withheld`, WI-vidof), so no row may
    claim it by its bare name.

    ``language`` is the CALL's language, handed to ``named_lookup_arm`` for
    the same reason ``lookup_with_module`` hands it the catalogue's: which
    spellings a module slot may take is language-scoped (C++'s
    ``<cstdlib>`` is C's ``stdlib`` only in c/cpp, WI-hilot).
    """
    if not hits:
        return None
    from .io_boundary import (
        NAMED_ARM_GATE,
        gate_named_entry,
        named_lookup_arm,
        normalize_module_separators,
    )
    wanted = normalize_module_separators(callee_name)
    qualified = [
        h for h in hits
        if normalize_module_separators(h.qualified_name) == wanted
    ]
    arm, rows = named_lookup_arm(
        qualified, hits, module_hint, call_construct=call_construct,
        language=language,
    )
    if arm == NAMED_ARM_GATE:
        if not allow_short_name_fallback:
            return None
        return gate_named_entry(
            rows, callee_name, module_hint, ambiguous_names,
            call_construct=call_construct,
        )
    return rows[0] if rows else None


def _retry_name_unqualified(
    idx: Mapping[str, Sequence[TaintEntry]],
    callee_name: str,
    module_hint: str | None,
) -> str:
    """Return the unqualified callee when the qualified one indexes nothing.

    INV-januj / INV-fofoj. The public ``match_source`` / ``match_sink`` entry
    points take a callee name a caller already extracted, so the retry cannot be
    folded into :func:`_match_propagation_entry`'s copy; this is the shared shape
    both use, and it returns the name to look up rather than the hits so the
    caller's own ``idx.get`` stays the single lookup.

    ONLY ON A MISS. A name that already indexes something is returned unchanged,
    which is what makes this recall-only: no currently-matching call can be
    re-pointed at a different entry.
    """
    if idx.get(callee_name):
        return callee_name
    bare = strip_redundant_module_qualifier(module_hint, callee_name)
    if bare is not None and idx.get(bare):
        return bare
    return callee_name


def _cxx_callee_spelling(callee_name: str) -> Optional[str]:
    """The catalogue spelling of a qualified C++ callee, or ``None``.

    A cpp symbol id escapes ``::`` as ``..`` (``IPC..ReadParam``) and keeps the
    template arguments the source or the analyzer wrote
    (``ParamTraits<nsresult>..Read``). A catalogue row is written
    ``IPC::ReadParam`` / ``ParamTraits::Read``: one row for every
    specialisation, since no catalogue can list every ``T``. So the id is read
    with ``::`` restored and every balanced ``<...>`` removed, and
    ``ParamTraits<nsresult>::Read`` and ``ParamTraits::Read`` name one row.

    Only a QUALIFIED result is returned (it still contains ``::``). A bare name
    is what every other row is keyed on, and stripping ``foo<int>`` down to
    ``foo`` would hand an unrelated template to a row written for a plain
    function. Unbalanced brackets (``operator<``) return ``None``.
    """
    name = callee_name.replace("..", "::")
    kept: list[str] = []
    depth = 0
    for char in name:
        if char == "<":
            depth += 1
        elif char == ">" and depth:
            depth -= 1
        elif not depth:
            kept.append(char)
    spelled = "".join(kept)
    if depth or "::" not in spelled or spelled == callee_name:
        return None
    return spelled


class _CalleeIndex(defaultdict[str, list[TaintEntry]]):
    """``name -> [entry]``, and whether any key is a qualified C++ name.

    :func:`_cxx_callee_spelling` only ever yields a name with ``::``, so where
    no key holds one (every shipped catalogue but an overlay's) the retry can
    never hit, and :func:`_match_propagation_entry` skips it rather than pay
    for it on every edge that misses.
    """

    def __init__(self, entries: Sequence[TaintEntry]) -> None:
        super().__init__(list)
        for entry in entries:
            self[entry.name].append(entry)
            self[entry.qualified_name].append(entry)
            if "." in entry.name:
                self[entry.name.rsplit(".", 1)[-1]].append(entry)
        self.cxx_qualified = any("::" in key for key in self)


def _build_callee_index(
    entries: Sequence[TaintEntry],
) -> dict[str, list[TaintEntry]]:
    """Index source/sink entries by short name, qualified name, and bare
    method name (last dotted component), each mapping to the LIST of entries
    registered under that key.

    A list (not a single overwrite-on-collision value) is required so
    :func:`_lookup_named_entry` can disambiguate by module / ambiguity when
    several catalog entries share a short name (WI-razol).
    """
    return _CalleeIndex(entries)


def _target_kind_admits(entry: object, needed: Optional[str]) -> bool:
    """Does the stamp's resolution in this entry's direction admit ``entry``?

    Three admissions and nothing else: an UNCONDITIONAL entry (no
    ``requires_target_boundary`` -- every entry the catalogue does not gate,
    including sanitizers, which carry neither field); a gated entry whose
    boundary the stamp RESOLVED to; and, when the stamp ABSTAINS
    (``needed is None``: no stamp, an unknown kind, a non-crossing kind, or
    collapsed sites that disagree), the primitive's single
    ``abstention_fallback`` entry. ``getattr`` because the index is typed
    ``TaintEntry`` and sanitizer entries carry neither attribute.
    """
    required = getattr(entry, "requires_target_boundary", "")
    if not required:
        return True
    if needed is None:
        return bool(getattr(entry, "abstention_fallback", False))
    return bool(required == needed)


def _row_of(
    index: Any, edge: Mapping[str, Any], ambiguous_names: Any, language: str,
) -> Any:
    """The row of ``index`` that ``edge`` matches at one of its call sites.

    The construct is asked PER CALL SITE (``call_constructs.first_site_match``):
    an edge that stands for a bare call and a call on a receiver matches when
    either does. The io stamps go in as every site's values.
    ``io_target_kinds`` is the WRITE-side stamp (INV-totar): without it a
    target-kind-gated sink (go io.WriteString / fmt.Fprint*, c write, haskell
    hPut*) would always match its abstention fallback while io-boundaries
    selects the row by the stamp: one call site, two zones.
    """
    meta = edge.get("meta")
    return first_site_match(meta, lambda construct: _match_propagation_entry(
        index, edge["dst"], ambiguous_names,
        call_construct=construct, is_resolved=edge.get("is_resolved", True),
        language=language, io_modes=call_site_modes(meta),
        io_target_kinds=call_site_target_kinds(meta),
        edge_meta=meta, dst_ref=edge.get("dst_ref"),
    ))


def _match_propagation_entry(
    index: Mapping[str, Sequence[TaintEntry]],
    edge_dst: str,
    ambiguous_names: frozenset[str],
    call_construct: str | None = None,
    *,
    is_resolved: bool = True,
    language: str = "",
    io_modes: "Sequence[Optional[str]] | None" = None,
    io_target_kinds: "Sequence[Optional[str]] | None" = None,
    edge_meta: "Mapping[str, Any] | None" = None,
    dst_ref: "Mapping[str, Any] | None" = None,
):
    """Match an edge's callee against a propagation source/sink ``index``.

    ``language``, when given, is the language whose catalogue built ``index``,
    and a callee from a DIFFERENT language is refused before any lookup, via
    :func:`_extract_callee_language`.

    The pollution is structural rather than hypothetical: ``cmd_verify_claims``
    selects a language's edges with ``src.startswith(lang:) OR
    dst.startswith(lang:)``, so a bridge edge ``python:… → go:…`` is handed to
    BOTH languages' matchers, and the wrong one then indexes a ``go:`` callee
    against the Python catalogue. The OR is deliberate and must stay — the
    propagation BFS needs both endpoints to walk a cross-language call — so the
    gate belongs at the match, not at the selection.

    The shape it refuses is a short name like ``get`` colliding across two
    languages' catalogues.

    A *resolved* (first-party) edge matches an entry only when the entry
    declares no module or its module suffix-matches the called symbol's own
    file path normalised to module shape — so a ``cmd_sketch`` source declared
    under ``hypergumbo_core.cli`` matches the edge's ``…/hypergumbo_core/cli.py``
    path, while a first-party function that merely shares a catalogued name is
    refused (WI-damir); a resolved edge with no path to judge on is refused
    outright (INV-fazim). An *unresolved*
    edge is the short-name-collision risk surface, so it goes through
    :func:`_lookup_named_entry`: a bare ambiguous callee with no module hint, or
    a module-mismatched hint, is not falsely matched (WI-razol), and an untyped
    *method* call (``call_construct``, threaded from the edge's ``meta``) never
    matches a method-kind sink/source (io-boundary:F3, INV-tapat/INV-maluk).

    ``dst_ref`` is the edge's serialized structured target. The module the
    edge names is read from it before the dst id (:func:`ir.target_module_slot`):
    a C / C++ external is one node per name (INV-mujov, ruling C4), so a
    ``read`` that only its file's ``<unistd.h>`` disambiguates says so on the
    edge, not in the id.

    ``edge_meta`` is the edge's ``meta``. An unresolved stub whose meta names a
    superseding resolution (``superseded_by``) is BOUND to an in-repo symbol and
    is withheld the short-name arm (WI-vidof), by the predicate io-boundaries
    asks (:func:`io_boundary.short_name_fallback_withheld`).

    ADR-0037 ruling 4: the resolution verdict is read from ``Edge.is_resolved``,
    NOT from the ``:unresolved`` dst-string suffix. That suffix is a producer
    convention that the WI-pubiv boundary-id remap rewrites to ``:external_symbol``
    on the final graph, so a string check would make every unresolved edge look
    "resolved" here and silently bypass the collision guard below.
    """
    if language and _extract_callee_language(edge_dst) != language:
        # Cross-language pollution guard. Refused BEFORE the index lookup, so a
        # short name that collides across two catalogues cannot match at all —
        # checking after the lookup would still let `hits` decide.
        return None
    callee_name = _extract_callee_name(edge_dst)
    hits = index.get(callee_name)
    if not hits:
        # The name slot may re-state the qualifier the module slot already
        # carries (java ``System`` + ``System.in``, python ``sys`` +
        # ``sys.stderr``; INV-januj / INV-fofoj). Retry once unqualified —
        # STRICTLY after the miss, so no edge that matches qualified can be
        # re-pointed. The io-boundary seam
        # carries the mirror of this; both call the one helper so they cannot
        # drift about what "redundant" means.
        bare = strip_redundant_module_qualifier(
            _extract_callee_module(edge_dst, dst_ref), callee_name,
        )
        if bare is None and language == "cpp" and getattr(index, "cxx_qualified", True):
            # A qualified C++ callee as its row spells it (``IPC..ReadParam``
            # -> ``IPC::ReadParam``, ``ParamTraits<T>..Read`` ->
            # ``ParamTraits::Read``). On a miss only, so no edge that matches
            # today is re-pointed.
            bare = _cxx_callee_spelling(callee_name)
        if bare is None:
            return None
        hits = index.get(bare)
        if not hits:
            return None
        callee_name = bare
    # Mode gate for DUAL-CLASSIFIED primitives, applied before every other
    # arm so both the resolved and unresolved paths inherit it rather than
    # growing a second copy. Only entries that opted in via ``requires_mode_boundary``
    # are affected; an entry without it is unconditional and untouched, which
    # is what keeps ``os.remove`` firing on a call that carries no mode.
    # ``getattr`` for BOTH reads, not just the guard: the index is typed
    # ``TaintSource | TaintSink`` and only sinks carry ``requires_mode_boundary``, so
    # a direct attribute read is a strict-mode union-attr error.
    from .io_boundary import (
        resolve_mode_boundary_across_sites,
        resolve_target_kind_across_sites,
    )
    # EVERY collapsed site's mode, not the first one's (INV-vukiv). A function
    # that opens a path 'r' at one line and 'w' at another arrives here as one
    # edge, and asking only the survivor's singular ``io_mode`` would drop the
    # ``fs_write``-gated sink on the strength of a different call site — the
    # same false-negative shape ``call_arg_shape``'s conservative merge exists
    # to prevent, one key over.
    _needed = resolve_mode_boundary_across_sites(io_modes)
    hits = [
        h for h in hits
        if getattr(h, "requires_mode_boundary", "") in ("", _needed)
    ]
    # The same gate on the axis a mode literal cannot answer (WI-lipis). Kept
    # beside the mode gate rather than in a second pass so both dual-classified
    # shapes are refused in one place, and ``getattr`` for the same reason --
    # TaintSource and TaintSink both carry it (WI-suhug).
    #
    # ``None`` from the resolver is an ABSTENTION, and it deliberately admits
    # only the unconditional entries plus the fallback below: a stream whose
    # origin the analyzer could not recover keeps the unstamped classification
    # instead of minting on a guess. That is the conservative direction HERE
    # because this seam ADDS findings, the mirror of
    # ``_source_call_can_mint_taint``, which removes them.
    #
    # An abstention admits the primitive's FALLBACK entry too (INV-minol /
    # WI-suhug) -- the one derived from the row ``classify_call`` selects for an
    # unstamped call -- so the two consumers of one catalogue give one answer.
    # The stamp is resolved in the ENTRY'S direction: a source reads (a
    # ``std_stream`` mints ``ipc_recv``), a sink writes (the same
    # ``std_stream`` is a ``logging`` sink).
    _needed_read = resolve_target_kind_across_sites(io_target_kinds)
    _needed_write = resolve_target_kind_across_sites(
        io_target_kinds, direction="write",
    )
    hits = [
        h for h in hits
        if _target_kind_admits(
            h, _needed_write if isinstance(h, TaintSink) else _needed_read,
        )
    ]
    if not hits:
        return None
    if is_resolved:
        # A resolved edge is NOT matched by name alone (WI-damir). Resolution
        # establishes WHICH IN-REPO SYMBOL is called; it says nothing about
        # whether that symbol IS the catalogued primitive. The built-in
        # catalogs describe stdlib and third-party surfaces, so a first-party
        # definition matching one BY NAME ALONE is a category error: caddy's
        # `func Log() *zap.Logger` (which RETURNS a logger and writes nothing)
        # would read as a logging sink, and d3's `function log()` — the
        # LOGARITHM, building d3.scaleLog — as console.log.
        #
        # The gate cannot be "resolved edges never match": a user-supplied
        # catalog may legitimately name a first-party symbol. So compare the entry's declared module
        # against the symbol's own PATH, normalised to module shape. The
        # component-aware predicate's SUFFIX arm is what makes that work —
        # a catalog module of `hypergumbo_core.cli` matches a path of
        # `packages/…/hypergumbo_core/cli.py` because the trailing components
        # agree, while `log/slog` does not match `logging.go`. The PATH is the
        # longer side there, and its leading components are checkout
        # directories rather than owner identity, so this caller -- and only
        # this one -- asks for the hint-longer direction (`hint_is_path`); a
        # module SLOT with extra leading components names a different owner
        # and is refused (WI-mujod).
        path_module = _module_from_symbol_path(edge_dst)
        if not path_module:
            # No path evidence to judge on (INV-fazim) — the dst is
            # external-shaped (`_UNRESOLVED_MODULE_PLACEHOLDERS`) or malformed
            # enough that `_extract_callee_module` returns falsy. Matching here
            # would be the SAME ungated bare-name match the block above exists
            # to refuse, reached through a different door: not by being a
            # first-party symbol, but by being flagged resolved while carrying
            # nothing to verify the receiver against. ADR-0037 ruling 4 makes
            # the flag authoritative (consumers may not string-check the
            # `:unresolved` suffix), so a producer that sets it wrongly lands
            # straight here.
            #
            # Refusing is not one-directional: this index also backs SANITIZER
            # registration, and losing a sanitizer match loses a barrier,
            # which moves flows in the opposite direction from losing a sink.
            #
            # Pinned by test_taint_pathless_resolved_match_refused.py, which
            # ships both refusal cases AND two positive controls — refusing
            # unconditionally would satisfy the refusal tests alone.
            return None
        from .io_boundary import _module_matches
        for h in hits:
            # An entry that declares no module carries no evidence to
            # contradict the match, so it matches by exact name.
            if not getattr(h, "module", None) or _module_matches(
                h.module, path_module, hint_is_path=True,
            ):
                return h
        return None
    # WI-vidof: an unresolved stub a resolution SUPERSEDED is bound to an
    # in-repo symbol, so it takes no row by short name -- the io consumer's
    # rule, asked through the one predicate both consumers share (INV-foda).
    from .io_boundary import short_name_fallback_withheld
    from .owner_ancestry import ancestor_retry_hints
    module_hint = _extract_callee_module(edge_dst, dst_ref)
    callee_language = _extract_callee_language(edge_dst)
    # WI-gabuv: a call on an in-repo type that does not define the member tries
    # the owner's own row, then the type's external ancestors, before the
    # short-name arm -- the io consumer's order, from the one shared helper.
    for hint in ancestor_retry_hints(module_hint, edge_meta):
        inherited = _lookup_named_entry(
            hits, callee_name, hint, ambiguous_names,
            call_construct=call_construct, language=callee_language,
            allow_short_name_fallback=False,
        )
        if inherited is not None:
            return inherited
    return _lookup_named_entry(
        hits, callee_name, module_hint, ambiguous_names,
        call_construct=call_construct,
        language=callee_language,
        allow_short_name_fallback=not short_name_fallback_withheld(
            edge_dst, edge_meta,
        ),
    )


@dataclass
class TaintCatalog:
    """Container for all taint sources, sinks, and sanitizers.

    Organizes entries by language for efficient lookup. Provides matching
    methods that check callee names against catalog entries.
    """

    _sources: dict[str, list[TaintSource]] = field(default_factory=dict)
    _sinks: dict[str, list[TaintSink]] = field(default_factory=dict)
    _sanitizers: dict[str, list[TaintSanitizer]] = field(default_factory=dict)

    # Per-language ambiguous short names, sourced from the io_primitives
    # ``ambiguous_names`` lists (WI-razol). These are short names that collide
    # with common non-IO methods (``str.replace``, ``dict.get``, ``sys.stdout``
    # vs ``socket`` ``write``...). match_source / match_sink return None for
    # them when no module hint disambiguates, mirroring
    # ``io_boundary.IoBoundaryCatalog.lookup_with_module`` so taint analysis
    # agrees with io-boundaries instead of blindly matching the first entry.
    _ambiguous_names: dict[str, frozenset[str]] = field(default_factory=dict)

    # SHIPPED entries a user entry took the place of, per language (INV-faput).
    # Populated only where a user layer overrides the built-in one — a
    # user-over-user override removes no shipped coverage and is not recorded.
    #
    # These exist because the fact is otherwise UNRECOVERABLE downstream: the
    # displaced sink leaves the catalogue before propagation, so no flow is
    # constructed, nothing is sanitized, and `caveats` is correctly empty.
    # Finding-level sanitizer attribution (INV-pojib) cannot see this by
    # construction — there is no finding to attribute. Detecting it means comparing the
    # merged catalogue against the shipped one, which is only possible at the
    # moment of the merge.
    _displaced_sources: dict[str, list[TaintSource]] = field(
        default_factory=dict,
    )
    _displaced_sinks: dict[str, list[TaintSink]] = field(default_factory=dict)

    # The rows the USER supplied (their channels, the claims file, a flag), per
    # language, as merged across those layers. Kept for the same reason as
    # the displaced rows: after the merge a user row is indistinguishable from
    # a shipped one, and :func:`user_rows_matching_no_call` has to ask each of
    # the user's rows, and only those, whether any call matched it.
    _user_sources: dict[str, list[TaintSource]] = field(default_factory=dict)
    _user_sinks: dict[str, list[TaintSink]] = field(default_factory=dict)
    _user_sanitizers: dict[str, list[TaintSanitizer]] = field(
        default_factory=dict,
    )
    # Which of those a flag or the claims file named, as ``(role, language,
    # qualified name, what it declares)``. Such a row is a statement about the
    # repository being analysed; a row from the user's own ``taint_*.d/`` is
    # written for every repository they analyse. The census reports both and
    # only the first kind can qualify a verdict.
    _run_named_user_rows: frozenset[tuple[str, str, str, str]] = frozenset()

    # Lookup indices built from entries
    _source_by_name: dict[str, dict[str, list[TaintSource]]] = field(
        default_factory=dict, repr=False,
    )
    _sink_by_name: dict[str, dict[str, list[TaintSink]]] = field(
        default_factory=dict, repr=False,
    )
    _sanitizer_by_name: dict[str, dict[str, list[TaintSanitizer]]] = field(
        default_factory=dict, repr=False,
    )

    def _rebuild_indices(self) -> None:
        """Build name-based lookup indices for all languages."""
        self._source_by_name.clear()
        self._sink_by_name.clear()
        self._sanitizer_by_name.clear()

        for lang, sources in self._sources.items():
            idx: dict[str, list[TaintSource]] = {}
            for src in sources:
                idx.setdefault(src.name, []).append(src)
                idx.setdefault(src.qualified_name, []).append(src)
            self._source_by_name[lang] = idx

        for lang, sinks in self._sinks.items():
            idx_s: dict[str, list[TaintSink]] = {}
            for sink in sinks:
                idx_s.setdefault(sink.name, []).append(sink)
                idx_s.setdefault(sink.qualified_name, []).append(sink)
            self._sink_by_name[lang] = idx_s

        for lang, sanitizers in self._sanitizers.items():
            idx_san: dict[str, list[TaintSanitizer]] = {}
            for san in sanitizers:
                idx_san.setdefault(san.qualified_name, []).append(san)
                idx_san.setdefault(san.short_name, []).append(san)
            self._sanitizer_by_name[lang] = idx_san

    def sources_for_language(self, language: str) -> list[TaintSource]:
        """Return all taint sources for a language."""
        return list(self._sources.get(language, []))

    def sinks_for_language(self, language: str) -> list[TaintSink]:
        """Return all taint sinks for a language."""
        return list(self._sinks.get(language, []))

    def sanitizers_for_language(self, language: str) -> list[TaintSanitizer]:
        """Return all taint sanitizers for a language."""
        return list(self._sanitizers.get(language, []))

    def withheld_community_trust(self) -> list[str]:
        """The community sinks declaring ``trust_level: trusted``, qualified.

        ADR-0061 ruling 2 (WI-savoh): their trust is withheld, so their flows
        stay in the evidence; a violated verdict names the ones it reached.
        Spelled as ``TaintFlowFinding.sink_primitives`` spells a sink.
        """
        return sorted({
            _qualify(sink.module, sink.name)
            for sinks in self._sinks.values() for sink in sinks
            if sink.community and sink.trust_level == TRUST_LEVEL_TRUSTED
        })

    def all_source_labels(self) -> frozenset[str]:
        """Every taint label a FINDING could carry, across all languages.

        THE VOCABULARY A ``taint_flow`` CLAIM'S ``source_taint`` IS CHECKED
        AGAINST (INV-todas). ``verify_claim`` filters findings on
        ``f.taint_label == tf.source_taint``, so a value outside this set can
        match nothing, and without the check the claim would be confirmed
        instead of refused.

        UNIONED WITH :data:`AUTO_SOURCE_LABEL_MAP`'s values rather than read
        off the catalogue alone: those labels are minted from io_primitives
        boundaries, so a run whose catalogue happens to contain no ``env_read``
        primitive would otherwise drop ``host_secret`` from the vocabulary and
        reject a correct claim. Rejecting a valid claim is a different failure
        from the one this exists to fix, and not an improvement.

        SANITIZER ``output_taint`` VALUES ARE DELIBERATELY EXCLUDED. They are
        stored on the sanitizer record and never assigned to a finding —
        sanitization sets the separate ``sanitized`` flag rather than
        relabelling the flow — so admitting ``ciphertext`` here would loosen
        the check for values that still cannot match anything.

        Across all languages, not the repo's: a claim naming a label whose
        sources are all Go must still be accepted when run on a Python repo.
        """
        labels = {
            src.taint_label
            for sources in self._sources.values()
            for src in sources
        }
        return frozenset(labels | set(AUTO_SOURCE_LABEL_MAP.values()))

    def all_sink_zones(self) -> frozenset[str]:
        """Every trust zone a FINDING could report, across all languages.

        The counterpart of :meth:`all_source_labels` for a claim's
        ``prohibited_sink_zone`` (INV-todas), unioned with
        :data:`AUTO_SINK_ZONE_MAP`'s zones for the same reason.

        This is why the claim-vocabulary check cannot live in ``load_claims``
        beside the ``constraint.boundary`` one: ``KNOWN_IO_BOUNDARIES`` is a
        constant, but a project-local ``--taint-sinks`` file may declare a zone
        no built-in catalogue mentions, and one already does in this suite's
        own fixtures. So the check runs against the RESOLVED catalogue.
        """
        zones = {
            sink.zone
            for sinks in self._sinks.values()
            for sink in sinks
        }
        return frozenset(zones | {z for z, _ in AUTO_SINK_ZONE_MAP.values()})

    def ambiguous_names_for_language(self, language: str) -> frozenset[str]:
        """Return the ambiguous short names for a language (WI-razol).

        These collide with common non-IO methods (``str.replace``,
        ``dict.get``); propagation passes them to
        :func:`propagate_taint_structural` / :func:`propagate_taint_ddg` so a
        bare ambiguous callee with no module hint is not matched to a sink.
        """
        return self._ambiguous_names.get(language, frozenset())

    def match_source(
        self,
        language: str,
        callee_name: str,
        module_hint: str | None = None,
        call_construct: str | None = None,
    ) -> Optional[TaintSource]:
        """Match a callee name against taint sources for a language.

        Honors the module qualifier and ``ambiguous_names`` via
        :func:`_lookup_named_entry` (WI-razol): a module hint that matches
        nothing yields ``None`` rather than the first source, and an ambiguous
        short name with no hint yields ``None`` rather than a false match.
        ``call_construct`` (io-boundary:F3) lets a bare untyped method call be
        rejected without the name needing to be in ``ambiguous_names``.
        """
        idx = self._source_by_name.get(language, {})
        callee_name = _retry_name_unqualified(idx, callee_name, module_hint)
        return _lookup_named_entry(
            idx.get(callee_name), callee_name, module_hint,
            self._ambiguous_names.get(language, frozenset()),
            call_construct=call_construct, language=language,
        )

    def match_sink(
        self,
        language: str,
        callee_name: str,
        module_hint: str | None = None,
        call_construct: str | None = None,
    ) -> Optional[TaintSink]:
        """Match a callee name against taint sinks for a language.

        Honors the module qualifier and ``ambiguous_names`` via
        :func:`_lookup_named_entry` (WI-razol): ``str.replace`` does not
        match ``Path.replace`` and ``sys.stdout.write`` does not match
        ``asyncio.StreamWriter.write`` net_send (F156.A1).
        ``call_construct`` (io-boundary:F3) lets a bare untyped method call be
        rejected without the name needing to be in ``ambiguous_names``.
        """
        idx = self._sink_by_name.get(language, {})
        callee_name = _retry_name_unqualified(idx, callee_name, module_hint)
        return _lookup_named_entry(
            idx.get(callee_name), callee_name, module_hint,
            self._ambiguous_names.get(language, frozenset()),
            call_construct=call_construct, language=language,
        )

    def match_sanitizer(
        self,
        language: str,
        callee_name: str,
        input_taint: str,
    ) -> Optional[TaintSanitizer]:
        """Match a callee name against sanitizers that handle the given taint label."""
        idx = self._sanitizer_by_name.get(language, {})
        hits = idx.get(callee_name)
        if not hits:
            return None
        for h in hits:
            if h.input_taint == input_taint:
                return h
        return None


# ---------------------------------------------------------------------------
# YAML catalog loading
# ---------------------------------------------------------------------------


def source_origin_languages(
    catalog: TaintCatalog,
    builtin_labels: AbstractSet[str],
    label: str,
) -> Optional[frozenset[str]]:
    """The languages a flow carrying ``label`` can START in, or ``None`` for any.

    A BUILT-IN label (``untrusted_input``, ``host_secret``, the
    crypto labels) names a kind of data any language can produce, including a
    language hypergumbo has no catalogue for: a php file reads
    ``$_GET['payload']`` whether or not a row says so. So it answers ``None``,
    and a no-catalogue language still blocks every claim over it.

    A label only a PROJECT catalogue declares is different: its origins are
    enumerated by the user, per language, and a flow carrying it can start
    only where a declared source is. The answer is the set of languages with
    such a source.

    Deliberately NOT reachability (WI-rusil): a launch into another
    language is a subprocess boundary and produces no call edge, so "the
    language is unreachable from the source" would be true by construction.
    """
    if label in builtin_labels:
        return None
    return frozenset(
        language
        for language, sources in catalog._sources.items()
        if any(src.taint_label == label for src in sources)
    )


class TaintCatalogError(CatalogueError):
    """A project-local taint catalog file could not be parsed or has an
    invalid shape.

    This is the single umbrella for taint-catalog load failures —
    malformed YAML, a non-mapping document, a wrong-typed top-level section
    (``sources``/``sinks``/``transforms``), a row or field of the wrong type
    (:func:`_shape_error`), or an invalid ``start_at`` value.
    The CLI maps it to exit code 2 (bad input): a broken taint
    configuration means verification could not proceed, which must never be
    reported as a confirmed (exit 0) or violated (exit 1) verdict, nor as an
    analysis that could not decide (exit 4) (INV-nufob / ADR-0033 Phase 3;
    WI-tajup). The loaders raise this rather than a raw
    ``yaml.YAMLError`` / ``AttributeError`` / ``TypeError`` / ``ValueError``,
    which would reach the CLI's internal-error net and exit 1.
    """


def _safe_load_catalog_yaml(
    path: Path, section: str, section_type: type,
) -> dict[str, Any]:
    """Parse a taint-catalog YAML file with shape validation.

    Raises :class:`TaintCatalogError` (never a raw ``yaml.YAMLError`` or
    ``AttributeError``) on malformed YAML, a non-mapping document, or a
    top-level ``section`` whose value is not an instance of ``section_type``.
    Returns the parsed mapping (``{}`` for an empty file).
    """
    data: dict[str, Any] = read_catalogue_yaml(
        path, what="taint catalog", error=TaintCatalogError,
    )
    section_val = data.get(section)
    if section_val is not None and not isinstance(section_val, section_type):
        raise TaintCatalogError(
            f"taint catalog {path}: '{section}:' must be a "
            f"{section_type.__name__}, got {type(section_val).__name__}."
        )
    return data


#: The keys each taint catalogue file shape is read for (WI-rinaz). Anything
#: else is refused: a key the loader does not read makes the file report
#: "loaded" while contributing nothing, and a dropped source or sink is the
#: false-all-clear direction. ``description`` / ``notes`` / ``provenance`` /
#: ``retrieved`` are read by the disclosure or by people. The claims file's
#: own allowlists (``verify_claims._reject_unknown_keys``) apply the same
#: rule (history: WI-bopoz).
_DOC_KEYS: Final[frozenset[str]] = frozenset(
    {"description", "notes", "provenance", "retrieved"})
_SOURCE_FILE_KEYS: Final[frozenset[str]] = _DOC_KEYS | {"taint_label", "sources"}
_SOURCE_ENTRY_KEYS: Final[frozenset[str]] = frozenset({
    "module", "functions", "methods", "return_tainted", "argument_tainted",
    "start_at", "notes",
})
_SINK_FILE_KEYS: Final[frozenset[str]] = _DOC_KEYS | {
    "zone", "trust_level", "sinks", "unreached"}
_SINK_ENTRY_KEYS: Final[frozenset[str]] = frozenset(
    {"module", "functions", "methods", "notes"})
_SANITIZER_FILE_KEYS: Final[frozenset[str]] = _DOC_KEYS | {"transforms"}
_SANITIZER_ENTRY_KEYS: Final[frozenset[str]] = frozenset(
    {"input_taint", "output_taint", "functions", "notes"})

#: Why a key a user may reasonably try is not read, appended to the refusal.
_UNREAD_KEY_REASONS: Final[dict[str, str]] = {
    "attributes": (
        " Attribute sources (document.location, sys.argv) are derived from "
        "the io_primitives catalogue's attributes: rows; declare "
        "the row in an --io-primitives overlay instead."
    ),
}


def _reject_unknown_catalog_keys(
    observed: Any, allowed: frozenset[str], path: Path, where: str,
) -> None:
    """Raise :class:`TaintCatalogError` naming each key ``allowed`` lacks."""
    reject_unknown_keys(
        observed, allowed, origin=f"taint catalog {path}", where=where,
        error=TaintCatalogError, reasons=_UNREAD_KEY_REASONS,
    )


def _shape_error(
    path: Path, where: str, described: str, value: Any,
) -> TaintCatalogError:
    """The refusal for a row or field whose TYPE the loader cannot read.

    WHY (WI-tajup). Unchecked, each shape these checks refuse crashes the
    loader -- a string ``transforms:`` row (``AttributeError``), a scalar
    where a name list belongs (``TypeError``: not iterable), a list where a
    label or module name belongs (``TypeError``: unhashable) -- and the crash
    reaches ``cli.main``'s internal-error net, which exits 1, the code
    ``verify-claims`` uses for ``violated``. ``where`` is the dotted path to
    the value (``transforms[0].functions.python``), so the message names what
    to fix, not the line of Python that tripped over it.

    NOT CHECKED HERE: a non-mapping row inside ``sources.<lang>`` or
    ``sinks.<lang>`` is skipped in silence; that is a dropped row, not a
    crash (WI-ditom).
    """
    return TaintCatalogError(
        f"taint catalog {path}: '{where}' must be {described}, got "
        f"{type(value).__name__}: {value!r}."
    )


def _scalar_field(
    value: Any, expected: type, described: str, path: Path, where: str,
) -> Any:
    """``value`` if it is null or an ``expected`` (a ``bool`` is not an
    ``int`` here), else :func:`_shape_error`. Null passes through
    unchanged."""
    if value is None or (
        isinstance(value, expected)
        and not (expected is int and isinstance(value, bool))
    ):
        return value
    raise _shape_error(path, where, described, value)


def _list_field(
    value: Any, item: type, described_item: str, path: Path, where: str,
) -> list[Any]:
    """``value`` if it is a list whose members are each an ``item``, else
    :func:`_shape_error` naming the list or the first wrong member. ``item``
    ``object`` checks the list alone. Null is refused: iterating it would
    crash."""
    if not isinstance(value, list):
        raise _shape_error(path, where, "a list", value)
    if item is not object:
        for index, member in enumerate(value):
            if member is None:
                raise _shape_error(
                    path, f"{where}[{index}]", described_item, member)
            _scalar_field(member, item, described_item, path, f"{where}[{index}]")
    return value


def _load_source_yaml(path: Path) -> tuple[str, dict[str, list[TaintSource]]]:
    """Load a single taint source YAML file.

    Returns (taint_label, per-language dict of TaintSource entries).
    """
    data = _safe_load_catalog_yaml(path, "sources", dict)
    with unquoted_if_community(
            path, data, what="taint catalog", error=TaintCatalogError):
        _reject_unknown_catalog_keys(data, _SOURCE_FILE_KEYS, path, "top-level")
        label = _scalar_field(
            data.get("taint_label", "unknown"), str, "a string", path, "taint_label")
        sources_by_lang: dict[str, list[TaintSource]] = {}

        for lang, entries in (data.get("sources") or {}).items():
            lang_sources: list[TaintSource] = []
            rows = _list_field(entries, object, "", path, f"sources.{lang}")
            for index, entry in enumerate(rows):
                if not isinstance(entry, dict):
                    continue
                where = f"sources.{lang}[{index}]"
                _reject_unknown_catalog_keys(
                    entry, _SOURCE_ENTRY_KEYS, path, f"sources.{lang} entry")
                module = _scalar_field(
                    entry.get("module", ""), str, "a string", path, f"{where}.module")
                return_tainted = _scalar_field(
                    entry.get("return_tainted", True), bool, "true or false", path,
                    f"{where}.return_tainted")
                arg_tainted = tuple(_list_field(
                    entry.get("argument_tainted", []), int, "an integer", path,
                    f"{where}.argument_tainted"))
                functions = _list_field(
                    entry.get("functions", []), str, "a string", path,
                    f"{where}.functions")
                methods = _list_field(
                    entry.get("methods", []), str, "a string", path,
                    f"{where}.methods")
                start_at = entry.get("start_at", "caller")
                if start_at not in {"caller", "callee"}:
                    raise TaintCatalogError(
                        f"Invalid start_at={start_at!r} in {path}; "
                        f"must be 'caller' or 'callee'."
                    )

                for func_name in functions:
                    lang_sources.append(TaintSource(
                        taint_label=label,
                        module=module,
                        name=func_name,
                        kind=KIND_FUNCTION,
                        return_tainted=return_tainted,
                        argument_tainted=arg_tainted,
                        start_at=start_at,
                    ))
                for method_name in methods:
                    lang_sources.append(TaintSource(
                        taint_label=label,
                        module=module,
                        name=method_name,
                        kind=KIND_METHOD,
                        return_tainted=return_tainted,
                        argument_tainted=arg_tainted,
                        start_at=start_at,
                    ))
            sources_by_lang[lang] = lang_sources

        return label, sources_by_lang


def _load_sink_yaml(path: Path) -> dict[str, list[TaintSink]]:
    """Load a single taint sink YAML file.

    Returns dict mapping language → list of TaintSink entries.
    """
    data = _safe_load_catalog_yaml(path, "sinks", dict)
    with unquoted_if_community(
            path, data, what="taint catalog", error=TaintCatalogError):
        _reject_unknown_catalog_keys(data, _SINK_FILE_KEYS, path, "top-level")
        zone = _scalar_field(data.get("zone", "unknown"), str, "a string", path, "zone")
        trust_level = _scalar_field(
            data.get("trust_level", "unknown"), str, "a string", path, "trust_level")
        sinks_by_lang: dict[str, list[TaintSink]] = {}

        for lang, entries in (data.get("sinks") or {}).items():
            lang_sinks: list[TaintSink] = []
            rows = _list_field(entries, object, "", path, f"sinks.{lang}")
            for index, entry in enumerate(rows):
                if not isinstance(entry, dict):
                    continue
                where = f"sinks.{lang}[{index}]"
                _reject_unknown_catalog_keys(
                    entry, _SINK_ENTRY_KEYS, path, f"sinks.{lang} entry")
                module = _scalar_field(
                    entry.get("module", ""), str, "a string", path, f"{where}.module")
                functions = _list_field(
                    entry.get("functions", []), str, "a string", path,
                    f"{where}.functions")
                methods = _list_field(
                    entry.get("methods", []), str, "a string", path,
                    f"{where}.methods")

                for func_name in functions:
                    lang_sinks.append(TaintSink(
                        zone=zone,
                        trust_level=trust_level,
                        module=module,
                        name=func_name,
                        kind=KIND_FUNCTION,
                    ))
                for method_name in methods:
                    lang_sinks.append(TaintSink(
                        zone=zone,
                        trust_level=trust_level,
                        module=module,
                        name=method_name,
                        kind=KIND_METHOD,
                    ))
            sinks_by_lang[lang] = lang_sinks

        return sinks_by_lang


def _load_sanitizer_yaml(path: Path) -> dict[str, list[TaintSanitizer]]:
    """Load a single taint sanitizer YAML file.

    Returns dict mapping language → list of TaintSanitizer entries.
    """
    data = _safe_load_catalog_yaml(path, "transforms", list)
    with unquoted_if_community(
            path, data, what="taint catalog", error=TaintCatalogError):
        _reject_unknown_catalog_keys(data, _SANITIZER_FILE_KEYS, path, "top-level")
        sanitizers_by_lang: dict[str, list[TaintSanitizer]] = {}

        for index, transform in enumerate(data.get("transforms") or []):
            where = f"transforms[{index}]"
            if not isinstance(transform, dict):
                raise _shape_error(path, where, "a mapping", transform)
            _reject_unknown_catalog_keys(
                transform, _SANITIZER_ENTRY_KEYS, path, "transforms entry")
            input_taint = _scalar_field(
                transform.get("input_taint", "unknown"), str, "a string", path,
                f"{where}.input_taint")
            output_taint = _scalar_field(
                transform.get("output_taint", "unknown"), str, "a string", path,
                f"{where}.output_taint")
            functions = transform.get("functions", {})
            if functions is None:
                functions = {}
            if not isinstance(functions, dict):
                raise _shape_error(
                    path, f"{where}.functions", "a mapping of language to names",
                    functions)

            for lang, func_names in functions.items():
                lang_sans = sanitizers_by_lang.setdefault(lang, [])
                for func_name in _list_field(
                    func_names, str, "a string", path, f"{where}.functions.{lang}",
                ):
                    lang_sans.append(TaintSanitizer(
                        input_taint=input_taint,
                        output_taint=output_taint,
                        qualified_name=func_name,
                    ))

        return sanitizers_by_lang


def load_taint_catalog(
    source_paths: list[Path],
    sink_paths: list[Path],
    sanitizer_paths: list[Path],
) -> TaintCatalog:
    """Load taint catalogs from YAML files.

    Args:
        source_paths: Paths to taint source YAML files.
        sink_paths: Paths to taint sink YAML files.
        sanitizer_paths: Paths to taint sanitizer YAML files.

    Returns:
        A TaintCatalog with all entries indexed by language.
    """
    all_sources: dict[str, list[TaintSource]] = defaultdict(list)
    all_sinks: dict[str, list[TaintSink]] = defaultdict(list)
    all_sanitizers: dict[str, list[TaintSanitizer]] = defaultdict(list)

    for path in source_paths:
        _label, sources_by_lang = _load_source_yaml(path)
        for lang, sources in sources_by_lang.items():
            all_sources[lang].extend(sources)

    for path in sink_paths:
        sinks_by_lang = _load_sink_yaml(path)
        for lang, sinks in sinks_by_lang.items():
            all_sinks[lang].extend(sinks)

    for path in sanitizer_paths:
        sanitizers_by_lang = _load_sanitizer_yaml(path)
        for lang, sans in sanitizers_by_lang.items():
            all_sanitizers[lang].extend(sans)

    catalog = TaintCatalog(
        _sources=dict(all_sources),
        _sinks=dict(all_sinks),
        _sanitizers=dict(all_sanitizers),
    )
    catalog._rebuild_indices()
    return catalog


# ---------------------------------------------------------------------------
# Auto-import from io_primitives (WI-lokuv)
# ---------------------------------------------------------------------------
#
# ADR-0017 deliberately separates io_primitives (syscall-level IO boundary
# classification) from taint sources/sinks (trust-zone classification).  The
# rationale holds for project-local extension — every project has its own
# trust-zone structure — but the shipped *first-party* catalogs should not
# drift: every io_primitives write-side primitive is, by construction, a
# candidate sink for tainted data; every io_primitives read-side primitive
# for a sensitive category is a candidate source.
#
# I/O sinks and I/O sources both derive from io_primitives via the two maps
# below, so the shipped sets cannot drift from it. ``taint_sinks/`` ships
# only sinks with NO I/O counterpart (``code_execution``, ``dom_injection``;
# ADR-0060), and ``taint_sources/`` only the labels no boundary implies
# (``plaintext``, ``key_material``): a boundary derives a label only where
# the boundary means what the label means (see AUTO_SOURCE_LABEL_MAP).
#
# Auto-import is paranoid by design (WI-lokuv):
# each auto-derived sink is trust_level=untrusted and matches ANY taint
# label; each auto-derived source carries the label indicated below.  Users
# narrow the default by contributing overrides via ``--taint-sources`` or
# ``--taint-sinks`` whose entries match the auto-derived ``(module, name,
# kind)`` triple — the user entry wins, the auto entry is dropped.
#
# `fs_read` is intentionally absent from the source map: reading a file
# does not by itself make its contents sensitive; the label is project-
# specific (a config file vs. a credential vault vs. user-uploaded JSON).
# Projects that want every fs_read tainted can declare their own source
# catalog entries.
#
# This sink/source split IS hypergumbo's canonical I/O-boundary risk
# taxonomy: write-side/outbound boundaries are untrusted sinks (where
# tainted data lands or escapes), read-side sensitive boundaries are
# untrusted sources, and it is what ``verify-claims`` consumes. Do NOT
# confuse it with ``io_boundary.HIGH_RISK_PRIMITIVES`` — that is a narrow,
# display-only ``high_risk`` marker scoped to ``subprocess`` alone, not a
# competing risk axis. Destructive-filesystem and network-egress risk live
# HERE (and, for network, additionally at the chain ``dst_tier`` level),
# NOT in a second hand-curated high_risk set.
AUTO_SINK_ZONE_MAP: dict[str, tuple[str, str]] = {
    # io_primitives boundary -> (taint zone, trust_level)
    "fs_write": ("host_fs", "untrusted"),
    # subprocess gets its own zone rather than collapsing into host_fs
    # (WI-bibuk). Shelling out to a trusted external program (``pip``,
    # ``git``, ``rustup``, ``gitleaks``) is not the same trust surface as a
    # direct arbitrary-path filesystem write — the external program owns where
    # its bytes land. Claims that prohibit ``host_fs`` do not fire on
    # legitimate ``subprocess.run`` calls; claims that need to prohibit
    # subprocess use ``prohibited_sink_zone: subprocess`` explicitly.
    "subprocess": ("subprocess", "untrusted"),
    "net_send": ("network", "untrusted"),
    "env_write": ("host_env", "untrusted"),
    "ipc_send": ("ipc", "untrusted"),
    "browser_storage_write": ("browser_storage", "untrusted"),
    # Database, process and logging writes are sinks too (WI-gofaz).
    "db_write": ("database", "untrusted"),
    "process_send": ("ipc", "untrusted"),
    "logging": ("logging", "untrusted"),
}

AUTO_SOURCE_LABEL_MAP: dict[str, str] = {
    # io_primitives boundary -> taint_label for auto-derived source
    #
    # A BOUNDARY THAT AUTO-DERIVES A LABEL MUST MEAN WHAT THE LABEL MEANS
    # (INV-tutar). Host DESCRIPTION (``runtime.GOOS``, ``os.uname``,
    # ``navigator.platform``, ``platform.system``) and user identity
    # (``os.getlogin``, ``pwd.getpwnam``) are not secrets, so they live under
    # their own boundary (``host_info_read`` -> ``host_description``) rather
    # than ``env_read``;
    # calling them ``host_secret`` would flood ``host-secret-*`` claims with
    # false flows and push each catalogue to its own ad-hoc membership rule.
    #
    # THE SPLIT IS OF THE BOUNDARY, NOT THE LABEL, and not a per-row override.
    # The boundary vocabulary is the registry-backed thing
    # (``CATALOG_BOUNDARY_TYPES``); a per-row ``taint_label`` would let the row
    # and the boundary each decide, which is one fact in two homes.
    "env_read": "host_secret",
    "host_info_read": "host_description",
    "net_recv": "untrusted_input",
    "ipc_recv": "untrusted_input",
    "db_read": "untrusted_input",
    # INV-dadu: a value the party that NAVIGATED to the page chose -- the page
    # URL, the referrer, window.name. A second boundary rather than a second
    # label on the row, for the reason above; the URL rows are declared
    # `simultaneous` with env_read because they may also carry a credential.
    "navigation_read": "untrusted_input",
    # WI-zidam: the program's own command line, which the LAUNCHER chose. The
    # same shape again: a second boundary beside env_read (argv may carry a
    # credential too), so the source carries `source_boundary ==
    # command_line_read` and verify-claims can set its flows aside.
    "command_line_read": "untrusted_input",
}


def _derive_auto_imports_from_io_primitives(
    io_catalog_dir: Path,
    overlay_paths: "Sequence[Path] | None" = None,
    include_defaults: bool = True,
) -> tuple[
    dict[str, list[TaintSource]],
    dict[str, list[TaintSink]],
    dict[str, frozenset[str]],
]:
    """Scan io_primitives/*.yaml and derive default taint sources + sinks.

    Returns ``(sources_by_lang, sinks_by_lang, ambiguous_by_lang)``.  Each
    IoPrimitive whose ``boundary`` matches :data:`AUTO_SOURCE_LABEL_MAP` yields
    a TaintSource; each whose ``boundary`` matches :data:`AUTO_SINK_ZONE_MAP`
    yields a TaintSink.  Language is taken from each YAML's ``language:``
    field.  Primitives declared under YAML ``attributes:`` produce
    ``kind="attribute"`` records — these pair with ``module_attr_ref``
    edges emitted by language analyzers (see WI-guhok, WI-gapam).

    ``ambiguous_by_lang`` carries each catalog's ``ambiguous_names`` so the
    taint matchers can disambiguate exactly as io-boundaries does (WI-razol).

    PARENT INHERITANCE IS APPLIED HERE, VIA ``load_catalog``.
    ``io_boundary._CATALOG_PARENTS`` declares child languages (``cpp <- c``,
    ``kotlin <- java``, ...) and ``load_catalog`` merges the parent, so an
    inheriting language gets its parent's primitive surface AND its
    ``ambiguous_names`` collision guard here exactly as in io-boundaries.
    Reading a language's YAML directly would give it only its own rows.

    ``load_catalog`` takes a language rather than a path, so the languages
    come from each file's stem plus the aliases and overlay languages; the
    returned dicts are keyed by the language REQUESTED, not by the loaded
    catalogue's ``language`` field (see the loop).

    ``overlay_paths`` carries PROJECT-LOCAL io_primitive overlays (INV-fotav)
    into this derivation, so a user declares a third-party primitive ONCE and
    both arms see it. Without this, io_primitives would be the single source
    of truth for hypergumbo's own I/O rows (ADR-0017 §2b) and NOT for the
    user's, who would have to declare ``requests.post`` twice in two schemas.
    Every overlay is handed to every language's load, and ``load_catalog``
    decides which apply (``overlay_languages_for``: the language, its alias,
    its parent), the rule the boundary arm uses. Do not group them here by
    their declared ``language:``: that is a second rule, and it disagrees,
    since a ``language: javascript`` overlay reaches io-boundaries'
    typescript catalogue and would miss this arm's (history: WI-tobit).

    ``include_defaults`` is ``load_catalog``'s: ``False`` leaves the shipped
    COMMUNITY overlays out, so ``--no-default-overlays`` reaches the taint arm
    as well as the boundary lookup (INV-fikoh); otherwise a community
    ``requests.post`` row would still derive a network sink under the flag.
    """
    from hypergumbo_core.io_boundary import (
        _CATALOG_ALIASES,
        load_catalog,
        load_overlay_catalog,
        mode_discriminated_primitives,
    )

    overlays = [Path(p) for p in overlay_paths or ()]
    overlay_languages = {
        load_overlay_catalog(path).language for path in overlays
    }

    sources_by_lang: dict[str, list[TaintSource]] = defaultdict(list)
    sinks_by_lang: dict[str, list[TaintSink]] = defaultdict(list)
    ambiguous_by_lang: dict[str, frozenset[str]] = {}

    if not io_catalog_dir.is_dir():
        return dict(sources_by_lang), dict(sinks_by_lang), ambiguous_by_lang

    # THE LANGUAGES ASKED FOR, NOT THE FILES ON DISK (INV-potuf). An alias has
    # no catalogue file of its own — ``_CATALOG_ALIASES`` maps
    # ``typescript -> javascript`` and ``groovy -> java`` — so a loop over
    # ``*.yaml`` never visits either, and they would derive ZERO sinks while
    # their sources key under their own name: a flow could start in
    # typescript and never arrive.
    #
    # ``load_catalog`` already resolves the alias (and the ``_CATALOG_PARENTS``
    # chain); nothing here needs to learn about aliasing beyond ASKING.
    #
    # AND THE LANGUAGES THE OVERLAYS NAME (WI-guhuv). A language with no shipped
    # catalogue has no file here either, and its project-local overlay must
    # reach this arm as well as the boundary arm.
    for language in sorted(
        {p.stem for p in io_catalog_dir.glob("*.yaml")}
        | set(_CATALOG_ALIASES)
        | {lang for lang in overlay_languages if lang}
    ):
        catalog = load_catalog(
            language,
            overlay_paths=overlays or None,
            include_defaults=include_defaults,
        )
        # BUCKET UNDER THE LANGUAGE REQUESTED, NOT ``catalog.language``. For an
        # alias those differ — ``load_catalog("typescript").language`` is
        # ``"javascript"``, because the field comes from the YAML that was
        # actually read — so bucketing by the catalogue's own name would feed
        # typescript's rows to javascript and leave typescript empty.
        #
        # The boundary arm does the same: ``commands/io_catalogs.py`` keys
        # ``catalogs`` under both names.
        lang = language
        ambiguous_by_lang[lang] = (
            ambiguous_by_lang.get(lang, frozenset()) | catalog.ambiguous_names
        )
        # Primitives this catalogue declares under BOTH fs_read and fs_write,
        # so the sink derived from the write row can record that it only
        # applies when the call's mode says so. Derived from the catalogue
        # rather than listed here — see :func:`mode_discriminated_primitives`.
        #
        # KEYED ON (module, name, kind), NOT on the short name. This loop holds
        # the whole primitive, so it can ask the precise question; keying on
        # ``prim.name`` would gate rust's ``std::fs::OpenOptions.open`` because
        # ``std::fs::File.open`` shares its short name, and since rust stamps
        # no ``io_mode`` that would delete rust's only host_fs write sink
        # (INV-kaduh).
        mode_gated = mode_discriminated_primitives(catalog)
        # Primitives this catalogue declares under two or more READ
        # boundaries (WI-lipis), so the source derived from the minting row records that
        # it only applies when the call's stream argument says so. Derived from
        # the catalogue for the same reason ``mode_gated`` is, and keyed on
        # (module, name, kind) for the reason above -- a short name is shared
        # across modules and gating on it would silence an unrelated row.
        target_kind_gated = target_kind_discriminated_primitives(catalog)
        # INV-minol: which row of each gated primitive an ABSTAINING stamp
        # falls back to, read off the same reordered list the classifier
        # reads so the two consumers cannot disagree about "first".
        target_kind_fallback = target_kind_fallback_boundaries(catalog)
        for prim in catalog.primitives:
            key = (prim.module, prim.name, prim.kind)
            # WI-dorus: a row that REQUIRES a stamp is gated too, and is never
            # the fallback -- an unstamped call is not admitted at all.
            gated_boundary = (
                prim.boundary
                if key in target_kind_gated or prim.requires_target_kind
                else ""
            )
            is_fallback = (
                target_kind_fallback.get(key) == prim.boundary
                and not prim.requires_target_kind
            )
            if prim.requires_argument_count is not None:
                # A row that depends on how many arguments the call writes
                # derives nothing here: this matcher reads no argument
                # count, and would fire on every call of the name.
                continue
            if prim.boundary in AUTO_SOURCE_LABEL_MAP:
                sources_by_lang[lang].append(TaintSource(
                    taint_label=AUTO_SOURCE_LABEL_MAP[prim.boundary],
                    module=prim.module,
                    name=prim.name,
                    kind=prim.kind,
                    # WI-patit: a handle constructor's own read (ADR-0049
                    # Ruling 4) is classified at the call but taints nothing
                    # the call returns; see IoPrimitive.returns_handle.
                    return_tainted=not prim.returns_handle,
                    requires_target_boundary=gated_boundary,
                    abstention_fallback=is_fallback,
                    # The map above is many-to-one: net_recv, ipc_recv,
                    # db_read, navigation_read and command_line_read all
                    # become `untrusted_input`. Carry the
                    # boundary so the collapse is reversible downstream
                    # (WI-vazal) instead of information the label ate.
                    source_boundary=prim.boundary,
                    # INV-tobur: the overlay's provenance travels with the
                    # row, so the shared gate prefers the vouched twin here
                    # exactly as it does for io-boundaries.
                    community=prim.unvouched,
                ))
            if prim.boundary in AUTO_SINK_ZONE_MAP:
                zone, trust = AUTO_SINK_ZONE_MAP[prim.boundary]
                sinks_by_lang[lang].append(TaintSink(
                    zone=zone,
                    trust_level=trust,
                    module=prim.module,
                    name=prim.name,
                    kind=prim.kind,
                    requires_mode_boundary=(
                        prim.boundary if key in mode_gated else ""
                    ),
                    # WI-bulag. Derived from the catalogue row at
                    # sink-derivation time, exactly like requires_mode_boundary above,
                    # so the walk never re-reads the catalogue. True ONLY for
                    # the class-R shape: the row declares which positions name
                    # the resource, declares EXPLICITLY that it takes no
                    # content argument, and does not declare that naming IS
                    # the danger. Everything else -- including every
                    # un-annotated row -- is False and stays an ordinary sink.
                    resource_naming_only=suppresses_resource_naming_finding(
                        prim
                    ),
                    # WI-suhug: the write-side twin of the source field above,
                    # resolved in the WRITE direction at match time.
                    requires_target_boundary=gated_boundary,
                    abstention_fallback=is_fallback,
                    community=prim.unvouched,  # INV-tobur, as above
                ))

    return dict(sources_by_lang), dict(sinks_by_lang), ambiguous_by_lang


def _entry_key(e: TaintEntry) -> tuple[str, str, str]:
    """The function an entry describes: what overrides match on."""
    return (e.module, e.name, e.kind)


def _entry_label(e: TaintEntry) -> str:
    """What an entry says about its function: a source's label, a sink's zone."""
    return e.taint_label if isinstance(e, TaintSource) else e.zone


def _labels_by_function(
    entries: Sequence[TaintEntry],
) -> dict[tuple[str, str, str], set[str]]:
    """Each function's labels (sources) or zones (sinks) among ``entries``."""
    labels: dict[tuple[str, str, str], set[str]] = {}
    for e in entries:
        labels.setdefault(_entry_key(e), set()).add(_entry_label(e))
    return labels


def _merge_with_user_override(
    auto_by_lang: Mapping[str, Sequence[TEntry]],
    user_by_lang: Mapping[str, Sequence[TEntry]],
) -> tuple[dict[str, list[TEntry]], dict[str, list[TEntry]]]:
    """Merge auto-derived entries with user entries; a user entry replaces
    the lower entries it RESTATES.

    Returns ``(merged, displaced)``. ``merged`` preserves every user entry and
    the lower entries no user entry restates. ``displaced`` holds the entries
    that were DROPPED — the ones a user entry took the place of.

    WHAT A USER ENTRY RESTATES (WI-mozig). Entries match on (module, name,
    kind), and one function can carry several: two source labels
    (``document.location`` is host_secret AND untrusted_input) or several sink
    zones (C's ``unistd.write`` is host_fs, ipc and network). A user entry
    whose label — a source's ``taint_label``, a sink's ``zone`` — the function
    already carries replaces THAT entry only, so trusting ``write``'s network
    row does not silently drop its host_fs and ipc rows. A user entry whose
    label the function does not carry re-labels or re-zones the whole function:
    the override INV-hukug documents (sources moved to a new label) and the
    sink INV-faput moved into a user's own zone. Every dropped entry is still
    returned in ``displaced``.

    WHY ``displaced`` IS RETURNED (INV-faput). A user sink re-declaring a
    shipped one does not ADD to the catalogue, it REPLACES it — so the shipped
    row leaves before propagation runs, no flow is ever constructed, and the
    claim reads ``confirmed`` with ``caveats: []``. A repo whose only
    statement is ``os.remove(os.environ["API_KEY"])``, checked against "host
    secrets must not reach the host filesystem", reads ``confirmed`` once a
    user file re-declares ``os.remove`` into a ``dev_zone``.

    An overlay GRANTS coverage; a user sanitizer DELETES a finding already made
    and is attributed on the flow (INV-pojib); an override PREVENTS THE FINDING
    FROM EXISTING, which is the only one of the three that can leave no trace
    on any per-flow record. Nothing downstream can reconstruct it, because the
    evidence is gone by the time anything downstream runs. Returning it is
    therefore not bookkeeping — it is the only moment the fact exists.
    """
    merged: dict[str, list[TEntry]] = {}
    displaced: dict[str, list[TEntry]] = {}
    all_langs = set(auto_by_lang) | set(user_by_lang)
    for lang in all_langs:
        user_list = user_by_lang.get(lang, [])
        auto_list = auto_by_lang.get(lang, [])
        user_labels = _labels_by_function(user_list)
        auto_labels = _labels_by_function(auto_list)
        filtered_auto: list[TEntry] = []
        dropped: list[TEntry] = []
        for e in auto_list:
            key = _entry_key(e)
            wanted = user_labels.get(key)
            if wanted is None:
                filtered_auto.append(e)
            elif wanted & auto_labels[key] and _entry_label(e) not in wanted:
                filtered_auto.append(e)  # a sibling the user did not restate
            else:
                dropped.append(e)  # restated, or a re-label of the whole function
        if dropped:
            displaced.setdefault(lang, []).extend(dropped)
        merged[lang] = filtered_auto + list(user_list)
    return merged, displaced


# ---------------------------------------------------------------------------
# Built-in catalog discovery
# ---------------------------------------------------------------------------

_TAINT_SOURCES_DIR = Path(__file__).parent / "taint_sources"
_TAINT_SANITIZERS_DIR = Path(__file__).parent / "taint_sanitizers"
_IO_PRIMITIVES_DIR = Path(__file__).parent / "io_primitives"
# Built-in I/O sinks are derived from ``io_primitives/*.yaml`` via
# :func:`_derive_auto_imports_from_io_primitives`. ``taint_sinks/`` ships
# under ADR-0060 for sinks with NO I/O counterpart only -- code execution and
# DOM injection -- and test_shipped_taint_sinks.py refuses a row there that
# io_primitives could derive. Project-local sinks still flow in via
# the ``--taint-sinks`` CLI flag.
_TAINT_SINKS_DIR = Path(__file__).parent / "taint_sinks"

#: Opt-in overlays ship one level down, ``taint_sources/overlays/<name>.yaml``
#: and ``taint_sinks/overlays/<name>.yaml``, where the default loader's
#: top-level glob never reads them (their C++ value-flow rows are
#: ``taint_value_flow/<name>.yaml``, read by ``cxx_value_flow`` alone). A run names one with ``--taint-overlay``.
_TAINT_OVERLAY_SUBDIR = "overlays"


def shipped_taint_overlays() -> dict[str, tuple[list[Path], list[Path]]]:
    """Every opt-in taint overlay that ships, by name: ``(sources, sinks)``.

    An overlay describes one code base's conventions (Gecko's IPC reads and
    raw copies), so loading it for every repository would add rows that mean
    nothing there; it lives below the directories the default load globs and
    is read only when a run names it. A name is a file stem under either
    family's ``overlays/``, and an overlay may have one half only.
    """
    found: dict[str, tuple[list[Path], list[Path]]] = {}
    for slot, family_dir in enumerate((_TAINT_SOURCES_DIR, _TAINT_SINKS_DIR)):
        for path in sorted((family_dir / _TAINT_OVERLAY_SUBDIR).glob("*.yaml")):
            found.setdefault(path.stem, ([], []))[slot].append(path)
    return found


def overlays_declaring(values: "AbstractSet[str]") -> list[str]:
    """The shipped overlays whose source label or sink zone is in ``values``.

    A claim naming ``ipc_message`` without ``--taint-overlay gecko_ipc`` is
    refused as an unknown label (exit 2); this is what lets that refusal say
    which overlay declares it, since the vocabulary it lists cannot.
    """
    from .cxx_value_flow import load_value_flow_rows

    names: list[str] = []
    for name, (sources, sinks) in sorted(shipped_taint_overlays().items()):
        declared = {
            str(read_catalogue_yaml(path).get(key, ""))
            for key, paths in (("taint_label", sources), ("zone", sinks))
            for path in paths
        }
        for rows in load_value_flow_rows([name]):
            declared |= rows.zones()
        if declared & set(values):
            names.append(name)
    return names


def shipped_taint_overlay_paths(
    names: Sequence[str],
) -> tuple[list[Path], list[Path]]:
    """The source and sink files of the overlays ``names`` asks for.

    Raises :class:`TaintCatalogError` (exit 2 at the CLI) naming the overlays
    that exist when one is unknown: a misspelt overlay would otherwise load
    nothing, and the claim it was meant for would read clean.
    """
    available = shipped_taint_overlays()
    sources: list[Path] = []
    sinks: list[Path] = []
    for name in names:
        if name not in available:
            raise TaintCatalogError(
                f"unknown taint overlay {name!r}; shipped overlays: "
                f"{', '.join(sorted(available)) or 'none'} "
                f"(`verify-claims --show overlays` describes each)"
            )
        sources.extend(available[name][0])
        sinks.extend(available[name][1])
    return sources, sinks


def builtin_sink_zones() -> frozenset[str]:
    """Every sink zone hypergumbo itself defines (WI-sojok).

    The I/O-derived zones (:data:`AUTO_SINK_ZONE_MAP`) and ADR-0060's
    non-boundary ones (``taint_sinks/``). A zone only a project's own sink
    catalogue declares (PlazaFlow's ``relay``) is not one of them.
    """
    return frozenset(
        {zone for zone, _trust in AUTO_SINK_ZONE_MAP.values()}
        | set(shipped_non_boundary_sink_zones())
    )


def shipped_non_boundary_sink_zones() -> dict[str, dict[str, tuple[str, ...]]]:
    """The sink zones ``taint_sinks/`` ships, each with its unreached shapes.

    ADR-0060's zones are not derived from an I/O boundary, so their coverage
    varies by language in a way the no-catalogue gate cannot see: a language can
    carry a full taint catalogue and still have no sink in ``code_execution``.
    verify-claims judges these zones per language (INV-pivam) and reads two
    facts from the shipped files: which zones they are, and, per language, the
    shapes (``unreached:``) that belong to the zone but that no call edge
    reaches, so a clean verdict names them instead of implying it saw them.

    Returns ``{zone: {language: shapes}}``; a zone with no unreached shape maps
    to an empty dict.
    """
    zones: dict[str, dict[str, tuple[str, ...]]] = {}
    for path in sorted(_TAINT_SINKS_DIR.glob("*.yaml")):
        data = _safe_load_catalog_yaml(path, "sinks", dict)
        shapes = zones.setdefault(data["zone"], {})
        for lang, entries in (data.get("unreached") or {}).items():
            shapes[lang] = tuple(entries)
    return zones


def shipped_non_boundary_sink_sites() -> dict[str, frozenset[tuple[str, str]]]:
    """``{language: {(module, function)}}`` that ``taint_sinks/`` ships as BUILT-IN rows.

    The coverage gate in ``verify_claims`` asks the I/O catalogue whether a
    call was examined, and ADR-0060's rule is that no I/O row ever names these
    calls -- so on that question alone ``eval`` / ``document.write`` would read
    as calls into a module nobody had looked at, and withhold every clean
    verdict in the repo (INV-dudal). This is the second question the gate
    asks: is this call EXACTLY one of
    the shipped non-I/O sinks? Then it was examined -- the catalogue says what
    it is -- and what stays unseen is what the evaluated code or written markup
    goes on to do, which the gate reports as an opaque site.

    ONLY ``provenance: builtin`` FILES OF THIS DIRECTORY. An operator's own
    sinks (``taint_sinks.d/``, ``--taint-sinks``, a claims file) and any
    community row never reach this answer: ADR-0061 lets a row the tool does
    not vouch for ADD findings, never make a verdict cleaner, and an exemption
    from the coverage gate is a step towards a cleaner verdict. The provenance
    line, not the directory, decides the tier (ADR-0061).

    Pairs, not modules, because the module is NOT what was examined:
    ``document.getElementById`` is not a sink, and ``window.fetch`` is I/O.
    """
    from .yaml_catalogs import declares_builtin

    sites: dict[str, set[tuple[str, str]]] = {}
    for path in sorted(_TAINT_SINKS_DIR.glob("*.yaml")):
        data = _safe_load_catalog_yaml(path, "sinks", dict)
        if not declares_builtin(data):
            continue
        for lang, entries in (data.get("sinks") or {}).items():
            for entry in entries or []:
                for function in entry.get("functions") or []:
                    sites.setdefault(lang, set()).add((entry["module"], function))
    return {lang: frozenset(pairs) for lang, pairs in sites.items()}


def _resolve_catalog_paths(paths: list[Path]) -> list[Path]:
    """Resolve project-local taint-catalog path arguments to a file list.

    Each input path is either a single YAML file (``*.yaml``/``*.yml``) or a
    directory — directories are globbed for ``*.yaml`` (sorted for
    deterministic merge order).  Raises :class:`FileNotFoundError` on any
    missing path so a typo in a CLI flag or claims-file entry does not
    silently fall through to the built-in defaults.
    """
    resolved: list[Path] = []
    for p in paths:
        if not p.exists():
            raise FileNotFoundError(f"Taint catalog path not found: {p}")
        if p.is_dir():
            resolved.extend(sorted(p.glob("*.yaml")))
        else:
            resolved.append(p)
    return resolved


def load_full_taint_catalog(
    extra_source_paths: list[Path] | None = None,
    extra_sink_paths: list[Path] | None = None,
    extra_sanitizer_paths: list[Path] | None = None,
    *,
    cli_source_paths: list[Path] | None = None,
    cli_sink_paths: list[Path] | None = None,
    cli_sanitizer_paths: list[Path] | None = None,
    io_overlay_paths: "Sequence[Path] | None" = None,
    include_community: bool = True,
    channel_source_paths: list[Path] | None = None,
    channel_sink_paths: list[Path] | None = None,
    channel_sanitizer_paths: list[Path] | None = None,
) -> TaintCatalog:
    """Load built-in taint catalogs and merge in user-supplied YAML files.

    Path arguments accept YAML files or directories of YAMLs — resolved via
    :func:`_resolve_catalog_paths`.  Four layers stack, each overriding the
    ones below it on ``(module, name, kind)`` for sources/sinks (sanitizers
    key on ``qualified_name`` and so concatenate, never replace):

    1. Auto-derived taint entries from ``io_primitives/*.yaml`` (paranoid
       default: every write-side primitive is a sink, every read-side
       sensitive primitive is a source).
    2. Built-in YAML under ``taint_sources/`` and ``taint_sanitizers/``
       alongside this module, plus ``taint_sinks/`` for ADR-0060's
       non-boundary sinks (code execution, DOM injection). Boundary sinks
       come from layer 1 only.
    3. Claims-file extras — ``extra_*_paths`` (the ``extra_catalogs:`` key in
       the claims YAML, WI-votan).
    4. CLI extras — ``cli_*_paths`` (the ``--taint-sources`` /
       ``--taint-sinks`` / ``--taint-sanitizers`` flags).

    THE USER'S CHANNELS (ADR-0061 ruling 7, WI-mimap). ``channel_*_paths``
    are the files in ``$XDG_CONFIG_HOME/hypergumbo/taint_sources.d/``,
    ``taint_sinks.d/`` and ``taint_sanitizers.d/``: the one persistent home for
    the operator's own taint model, since a claims file travels with a
    repository and a flag lasts one run. They form a user layer BELOW the
    claims file -- a scanned directory is the least specific statement of
    intent -- and their sanitizers are stamped ``user_supplied`` like the
    others.

    THE TIER IS THE FILE'S LINE, NOT THE PATH THAT NAMED IT (ADR-0061 ruling
    3). A file that still declares ``provenance: community`` is not the
    operator's, whether a channel, the claims file or a flag named it: it
    joins the community layer, so its sources and sinks only add (never
    displacing a shipped entry), its sanitizers are stamped ``community`` and
    withheld rather than ``user_supplied``, and ``include_community=False``
    drops it with the rest of that layer. Naming a file vouches for nothing;
    deleting the line does.

    Layers 3 and 4 are kept distinct so a CLI flag (layer 4) *replaces* a
    claims-file entry (layer 3) on a matching ``(module, name, kind)`` instead
    of coexisting with it as a duplicate (INV-hukug). Passing only
    ``extra_*_paths`` (no ``cli_*``) gives a single user layer.

    The helper is the single entry point for end-users running
    ``verify-claims`` on a repo other than hypergumbo's own.
    """
    # ADR-0061 ruling 3: a file's tier is its own provenance line, whatever
    # path named it -- channel, claims file or flag. Each path family is split
    # the same way: a file declaring ``provenance: community`` joins the
    # community layer (adds only, sanitizers withheld, dropped whole by
    # ``include_community=False``); the rest stay in their user layer.
    community: "list[list[Path]]" = [[], [], []]
    layers: "list[list[list[Path]]]" = []
    for group in (
        (channel_source_paths, channel_sink_paths, channel_sanitizer_paths),
        (extra_source_paths, extra_sink_paths, extra_sanitizer_paths),
        (cli_source_paths, cli_sink_paths, cli_sanitizer_paths),
    ):
        yours: "list[list[Path]]" = []
        for kind, paths in enumerate(group):
            mine, theirs = split_community_files(
                _resolve_catalog_paths(list(paths or [])))
            yours.append(mine)
            community[kind].extend(theirs)
        layers.append(yours)
    yours_channels, extra_paths, cli_paths = layers

    catalog = load_builtin_taint_catalog(
        io_overlay_paths, include_community=include_community,
        community_named_paths=(community[0], community[1], community[2]),
    )

    if not any(any(layer) for layer in layers):
        return catalog

    # Three user layers, ascending: the user's channels, claims-file extras,
    # CLI extras. A higher layer overrides a lower one on (module, name,
    # kind) for sources/sinks (INV-hukug); sanitizers concatenate. The unified
    # user layer then overrides the built-in catalog (layers 1+2).
    channel_layer = load_taint_catalog(*yours_channels)
    claims_layer = load_taint_catalog(*extra_paths)
    cli_layer = load_taint_catalog(*cli_paths)
    # User-over-user. A displacement here is one user layer overriding
    # another, which INV-hukug already documents as intended precedence and
    # which removes no SHIPPED coverage — so it is not carried.
    user_sources, user_sinks = channel_layer._sources, channel_layer._sinks
    for upper in (claims_layer, cli_layer):
        user_sources, _ = _merge_with_user_override(user_sources, upper._sources)
        user_sinks, _ = _merge_with_user_override(user_sinks, upper._sinks)
    # ``user_supplied`` is STAMPED HERE (INV-pojib), the only place that still
    # knows these entries came from a user path. Below this line the layers merge into one
    # catalogue and a consumer asking "did the repo supply this?" would have to
    # re-derive it from paths it no longer holds.
    user_sanitizers: dict[str, list[TaintSanitizer]] = {}
    for layer in (channel_layer._sanitizers, claims_layer._sanitizers,
                  cli_layer._sanitizers):
        for lang, sans in layer.items():
            user_sanitizers.setdefault(lang, []).extend(
                replace(san, user_supplied=True) for san in sans
            )

    # THIS is the displacement that matters: user entries taking the place of
    # SHIPPED ones, which is the only layer boundary where a user file can
    # remove coverage the tool would otherwise have had.
    catalog._sources, displaced_sources = _merge_with_user_override(
        catalog._sources, user_sources,
    )
    catalog._sinks, displaced_sinks = _merge_with_user_override(
        catalog._sinks, user_sinks,
    )
    catalog._displaced_sources = displaced_sources
    catalog._displaced_sinks = displaced_sinks
    for lang, sans in user_sanitizers.items():
        catalog._sanitizers.setdefault(lang, []).extend(sans)
    catalog._user_sources = user_sources
    catalog._user_sinks = user_sinks
    catalog._user_sanitizers = user_sanitizers
    catalog._run_named_user_rows = frozenset(
        key
        for layer in (claims_layer, cli_layer)
        for key in (
            *(("source", lang, row.qualified_name, row.taint_label)
              for lang, rows in layer._sources.items() for row in rows),
            *(("sink", lang, row.qualified_name, row.zone)
              for lang, rows in layer._sinks.items() for row in rows),
            *(("sanitizer", lang, row.qualified_name, row.input_taint)
              for lang, rows in layer._sanitizers.items() for row in rows),
        )
    )
    catalog._rebuild_indices()
    return catalog


class UnmatchedUserRow(NamedTuple):
    """One catalogue row of the user's that no call in the run matched.

    ``role`` is ``source``, ``sink`` or ``sanitizer``; ``declares`` is what the
    row would have derived: a source's label, a sink's zone, a sanitizer's
    input label. ``named_for_this_run`` says a flag or the claims file named
    the row's file, as against the user's persistent ``taint_*.d/``.
    ``same_name_calls_recorded_under`` is the repair for the commonest
    mistake: the modules under which calls of the row's own NAME were
    recorded in this run (:func:`_modules_of_calls_named`).
    ``declared_in_repository`` says a source or sink row's function is
    declared in the analysed code, so its name is right and what is missing
    is a caller (never set for a sanitizer).
    Together they decide whether the row qualifies a verdict
    (``verify_claims.unmatched_row_standing``).
    """

    role: str
    language: str
    qualified_name: str
    declares: str
    named_for_this_run: bool
    same_name_calls_recorded_under: tuple[str, ...] = ()
    declared_in_repository: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            **self._asdict(),
            "same_name_calls_recorded_under": list(
                self.same_name_calls_recorded_under),
        }


def _modules_of_calls_named(
    name: str, calls: Sequence[dict[str, Any]], language: str,
) -> tuple[str, ...]:
    """The module of each ``language`` call whose callee is named ``name``.

    WHAT ``module:`` MUST SAY IS WHAT THE ANALYZER RECORDED, and no command
    prints that: ``explain`` shows such a callee as ``<external>``. For Python
    it is the import path, which a user guesses; for a C++ function declared
    in a header and defined nowhere in the repository it is not the header's
    name. So a row that matched nothing is answered with the modules its own
    function name was seen under, which is the value the row should have
    carried. The ``external`` placeholder (no module recorded) is reported as
    it is: a row then matches by name with no ``module:`` at all.
    """
    return tuple(sorted({
        _extract_callee_module(edge["dst"], edge.get("dst_ref"))
        for edge in calls
        if _extract_callee_language(edge["dst"]) == language
        and _leaf(_extract_callee_name(edge["dst"])) == _leaf(name)
    }))


def _leaf(name: str) -> str:
    """The last component of a dotted or ``::`` name."""
    return name.replace("::", ".").rsplit(".", 1)[-1]


def user_rows_matching_no_call(
    catalog: TaintCatalog,
    language: str,
    edges: Sequence[dict[str, Any]],
    ambiguous_names: frozenset[str],
    declared_symbols: Sequence[str] = (),
) -> list[UnmatchedUserRow]:
    """The user's ``language`` rows that match none of ``edges``.

    A ROW THAT MATCHES NOTHING IS A MISTAKE THE VERDICT CANNOT SHOW. A source
    row with a misspelled module mints no taint, so a claim about its label
    finds no flow and ends ``inconclusive`` or ``confirmed`` -- the same words
    a correct row over clean code produces. Only the user's rows are asked:
    most shipped rows match nothing in any one repository, by design.

    Each row is asked alone, through the matcher and gates propagation uses
    (:func:`_row_of`; :func:`_register_sanitizer_callers` for a sanitizer), so
    "matched" means what it means there. Asking alone is slightly generous:
    where a shipped row of the same name would win the call, the user's row
    still counts as matched. The report is for rows that could match nothing,
    which that never hides. A callee-seeded source is matched by its
    declaration too, as it is minted (:func:`_uncalled_callee_seeds`).

    ``edges`` and ``ambiguous_names`` are the ones the language's propagation
    ran on, so a row is judged against what the run saw.

    ``declared_symbols`` are the ids of the symbols the analysed code declares
    in this language. An unmatched row is asked whether one of them is its
    function, as if that symbol were called, through the same matcher: a row
    whose function is declared and never called has its name right. Only the
    symbols sharing the row's last name component are asked.
    """
    calls = [edge for edge in edges if _is_taint_call_edge(edge)]
    declared_by_leaf: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for symbol in declared_symbols:
        declared_by_leaf[_leaf(_extract_callee_name(symbol))].append(
            {"src": symbol, "dst": symbol, "type": "calls", "is_resolved": True})
    unmatched: list[UnmatchedUserRow] = []
    entries: list[tuple[str, TaintEntry, str]] = [
        *(("source", row, row.taint_label)
          for row in catalog._user_sources.get(language, ())),
        *(("sink", row, row.zone)
          for row in catalog._user_sinks.get(language, ())),
    ]
    for role, row, declares in entries:
        index = _build_callee_index([row])
        if any(_row_of(index, edge, ambiguous_names, language) for edge in calls):
            continue
        if isinstance(row, TaintSource) and _uncalled_callee_seeds(
                calls, [row], (), ambiguous_names, language):
            continue
        unmatched.append(_unmatched(
            catalog, role, language, row.qualified_name, declares,
            recorded_under=_modules_of_calls_named(row.name, calls, language),
            declared=any(
                _row_of(index, edge, ambiguous_names, language)
                for edge in declared_by_leaf.get(_leaf(row.name), ())),
        ))
    for sanitizer in catalog._user_sanitizers.get(language, ()):
        callers: dict[str, dict[str, list[TaintSanitizer]]] = defaultdict(dict)
        _register_sanitizer_callers(
            calls, _build_sanitizer_index_multi([sanitizer]), callers)
        if not callers:
            # No declaration is looked for: a sanitizer never qualifies a
            # verdict, and its matcher binds a resolved callee by name alone,
            # so "declared" would be said of any same-named function.
            unmatched.append(_unmatched(
                catalog, "sanitizer", language, sanitizer.qualified_name,
                sanitizer.input_taint,
                recorded_under=_modules_of_calls_named(
                    sanitizer.qualified_name, calls, language),
            ))
    return unmatched


def _unmatched(
    catalog: TaintCatalog, role: str, language: str, qualified_name: str,
    declares: str, *, recorded_under: tuple[str, ...] = (),
    declared: bool = False,
) -> UnmatchedUserRow:
    key = (role, language, qualified_name, declares)
    return UnmatchedUserRow(
        *key, key in catalog._run_named_user_rows, recorded_under, declared)


def user_rows_in_unanalysed_languages(
    catalog: TaintCatalog, analysed: Iterable[str],
) -> dict[str, int]:
    """Per language outside ``analysed``, how many rows the user filed there.

    Those rows were asked nothing: taint propagation never ran for the
    language (the repository has no code in it, or the language has only one
    half of a catalogue). Counted apart from the rows that matched no call,
    because a persistent ``taint_sources.d/`` rightly holds rows for
    languages most repositories lack, and one line per such row would bury
    the misspelling this report exists for.
    """
    seen = set(analysed)
    counts: dict[str, int] = defaultdict(int)
    for layer in (
        catalog._user_sources, catalog._user_sinks, catalog._user_sanitizers,
    ):
        for language, rows in layer.items():
            if language not in seen:
                counts[language] += len(rows)
    return {language: count for language, count in sorted(counts.items()) if count}


def _declares_community_file(path: Path, *, shipped: bool = False) -> bool:
    """Is a taint file in the community tier?

    For a file the operator supplied: it declares ``provenance: community``.
    For a ``shipped`` file: it does not declare ``builtin``
    (``yaml_catalogs.declares_builtin``, WI-fuzat).

    Asked of every file a flag, claims file or channel names BEFORE the real
    load, so an unparseable file raises :class:`TaintCatalogError` -- the
    clean exit-2 error the load would have given (INV-nufob) -- never a raw
    ``yaml.YAMLError``. A wrong-shape document is not this question's to
    refuse: it answers False and the load refuses it.
    """
    from .yaml_catalogs import declares_builtin, declares_community

    data = read_catalogue_yaml(
        path, what="taint catalog", error=TaintCatalogError, mapping=False,
    )
    if shipped:
        return not declares_builtin(data)
    return declares_community(data)


def split_community_files(
    paths: "Iterable[Path]", *, shipped: bool = False,
) -> "tuple[list[Path], list[Path]]":
    """``(yours, community)``: taint files split by their provenance line.

    The one partition every taint path family goes through -- the shipped
    directories, the user's channels, the claims file's ``extra_catalogs:``
    and the ``--taint-*`` flags -- so the loader and the verify-claims
    disclosure cannot disagree about a file's tier (ADR-0061 ruling 3).
    A ``shipped`` file is vouched for only when it declares ``builtin``
    (``yaml_catalogs.declares_builtin``, WI-fuzat).
    """
    yours: "list[Path]" = []
    community: "list[Path]" = []
    for path in paths:
        (community if _declares_community_file(path, shipped=shipped)
         else yours).append(path)
    return yours, community


def _token_twins(entries: "Sequence[TEntry]", tokens: "Mapping[str, str]") -> "list[TEntry]":
    """For each source or sink owned by a type in ``tokens`` (type name ->
    token), the same entry under the token: ``zzlib.Handle.read`` gives
    ``<token>.read``. Empty when no type is hidden."""
    twins: "list[TEntry]" = []
    for entry in entries if tokens else ():
        qualified = entry.qualified_name
        for name, token in tokens.items():
            if qualified.startswith(name + "."):
                owner, _dot, member = (token + qualified[len(name):]).rpartition(".")
                twins.append(replace(entry, module=owner, name=member))
                break
    return twins


def load_builtin_taint_catalog(
    io_overlay_paths: "Sequence[Path] | None" = None,
    include_community: bool = True,
    community_named_paths: "tuple[Sequence[Path], Sequence[Path], Sequence[Path]]" = (
        (), (), ()),
) -> TaintCatalog:
    """Load built-in taint catalogs shipped with hypergumbo.

    Two contributions merge into one catalog:

    1. YAML-declared entries in ``taint_sources/`` and ``taint_sanitizers/``.
       These cover project-agnostic domains the core team maintains
       explicitly (crypto decryption labels, key material generation,
       sanitizer pairings, ...) and provide the project-local extension
       point described in ADR-0017.
    2. Auto-derived entries from ``io_primitives/*.yaml`` (WI-lokuv).
       Every write-side IO primitive becomes a TaintSink at
       trust_level=untrusted with a zone determined by its boundary
       category; every read-side sensitive-category primitive becomes a
       TaintSource with a default taint_label.  User YAML entries that
       match (module, name, kind) override the auto-derived defaults.

    The merge makes io_primitives the single source of truth for primitive
    enumeration: adding a primitive there propagates into taint analysis
    automatically, with no manual drift-guard.  Built-in boundary sinks come
    entirely from contribution 2; the shipped ``taint_sinks/`` directory holds
    only ADR-0060's NON-boundary sinks (code execution, DOM injection).
    """
    source_paths = sorted(_TAINT_SOURCES_DIR.glob("*.yaml")) if _TAINT_SOURCES_DIR.exists() else []
    sink_paths = sorted(_TAINT_SINKS_DIR.glob("*.yaml"))
    sanitizer_paths = sorted(_TAINT_SANITIZERS_DIR.glob("*.yaml")) if _TAINT_SANITIZERS_DIR.exists() else []
    # ADR-0061: a file's tier is its provenance line. The built-in files load
    # as the vouched layer; the COMMUNITY ones -- shipped, plus any a taint
    # channel, claims file or flag named that still declares the line
    # (``community_named_paths``) -- load as their own
    # layer below, which only ADDS (ruling 2). ``--no-default-overlays`` omits
    # that layer entirely (ruling 5, INV-fikoh).
    shipped = (source_paths, sink_paths, sanitizer_paths)
    split = [split_community_files(paths, shipped=True) for paths in shipped]
    builtin_paths = [mine for mine, _ in split]
    community_paths: "list[list[Path]]" = [[], [], []]
    if include_community:
        community_paths = [
            theirs + list(extra)
            for (_, theirs), extra in zip(split, community_named_paths, strict=True)
        ]
    user_catalog = load_taint_catalog(*builtin_paths)

    auto_sources, auto_sinks, ambiguous_by_lang = (
        _derive_auto_imports_from_io_primitives(
            _IO_PRIMITIVES_DIR, io_overlay_paths,
            include_defaults=include_community,
        )
    )
    user_catalog._sources, displaced_sources = _merge_with_user_override(
        auto_sources, user_catalog._sources,
    )
    user_catalog._sinks, displaced_sinks = _merge_with_user_override(
        auto_sinks, user_catalog._sinks,
    )
    user_catalog._displaced_sources = displaced_sources
    user_catalog._displaced_sinks = displaced_sinks
    # The community layer ONLY ADDS: an entry whose (module, name, kind) a
    # built-in or auto-derived entry already holds is dropped, never the
    # other way round, and nothing it drops is a displacement worth
    # disclosing -- the vouched row stayed.
    #
    # A ROW KEYED BY A TYPE THE ANALYZERS ONLY SEE AS A TOKEN is also
    # registered under the token (``library_signatures``, "A TYPE NAME ONLY A
    # PULLED FILE GIVES"): the call's node names the token, so the row as
    # written would match nothing, and for a source or a sink that is a
    # finding lost without a word.
    from .library_signatures import hidden_type_tokens
    community = load_taint_catalog(*community_paths)
    user_catalog._sources, _ = _merge_with_user_override(
        {lang: [replace(src, community=True) for src in
                (*srcs, *_token_twins(srcs, hidden_type_tokens(lang)))]
         for lang, srcs in community._sources.items()},
        user_catalog._sources,
    )
    user_catalog._sinks, _ = _merge_with_user_override(
        {lang: [replace(sink, community=True) for sink in
                (*sinks, *_token_twins(sinks, hidden_type_tokens(lang)))]
         for lang, sinks in community._sinks.items()},
        user_catalog._sinks,
    )
    for lang, sans in community._sanitizers.items():
        tokens = hidden_type_tokens(lang)
        twins = [replace(san, qualified_name=token + san.qualified_name[len(name):])
                 for san in sans for name, token in tokens.items()
                 if san.qualified_name.startswith(name + ".")]
        user_catalog._sanitizers.setdefault(lang, []).extend(
            replace(san, community=True) for san in (*sans, *twins)
        )
    # WI-razol: carry the io_primitives ambiguous_names onto the catalog so
    # match_source / match_sink disambiguate exactly as io-boundaries does.
    user_catalog._ambiguous_names = ambiguous_by_lang
    user_catalog._rebuild_indices()
    return user_catalog


# ---------------------------------------------------------------------------
# Structural taint-flow propagation (call-graph fallback)
# ---------------------------------------------------------------------------


def _extract_callee_name(symbol_id: str) -> str:
    """Extract the callee function name from a symbol ID.

    Symbol ID format: {lang}:{file_or_module}:{start}-{end}:{name}:{kind}
    For unresolved externals: {lang}:external:0-0:{name}:unresolved

    Handles names containing colons (ObjC selectors) by anchoring on the span
    token rather than on slot count.

    Delegates to :func:`ir.symbol_name_slot`, the one parser io-boundaries
    uses too, so the two consumers cannot parse one id differently — a
    colon-free-path assumption, for instance, shreds every Rust id
    (INV-fokik).
    """
    if len(symbol_id.split(":")) < 5:
        return symbol_id
    return symbol_name_slot(symbol_id)


def _qualified_callee(symbol_id: str) -> str:
    """``{module}.{name}`` for a callee id, or "" when either slot is missing.

    The key ADR-0017 §4 summaries are declared under: ``fmt.Printf``,
    ``net/http.Get``, ``os.getenv``. Built from the two existing production
    extractors rather than a fresh parse of the id grammar — a third naive
    split of a colon-tolerant format is exactly what
    :func:`ir.symbol_path_slot`'s docstring warns about.

    THE MODULE HALF GOES THROUGH ``_module_from_symbol_path``, NOT THE RAW
    SLOT (INV-rozaj). An in-repo id carries a *file path* where an external
    one carries a module, so composing the raw slot embeds the source
    extension in the middle of the key —
    ``python:src/app/views.py:10-20:handler:function`` would yield
    ``src/app/views.py.handler`` — which no declared summary can equal,
    making first-party callees uncatalogueable while looking like an ordinary
    catalogue miss. ``_module_from_symbol_path`` is the production normaliser
    for exactly this (WI-damir), and reusing it rather than re-deriving it is
    the L53 rule.

    Returns "" for an id with no module evidence — ``python:external:0-0:
    print:unresolved`` has the placeholder ``external`` in the module slot,
    and a key built from it is a well-formed string naming nothing. An empty
    key keeps such a callee uncatalogued and therefore unknown, which is the
    safe direction: an unknown callee keeps a branch open.
    """
    module = _module_from_symbol_path(symbol_id)
    name = _extract_callee_name(symbol_id)
    if not module or not name or name == symbol_id:
        return ""
    return f"{module}.{name}"


def _extract_callee_language(symbol_id: str) -> str:
    """Extract the language prefix from a symbol ID.

    Symbol id format: ``{lang}:{path}:{line-range}:{name}:{kind}``.
    Returns the language token. Used by sink/source matching to filter
    cross-language pollution — without this filter, a sink declared in
    elixir (``HTTPoison.get``) collides with every Python ``.get()`` call
    via short-name indexing, a false positive at each one.
    """
    parts = symbol_id.split(":", 1)
    return parts[0] if parts else ""


def _extract_callee_module(symbol_id: str, dst_ref: Any = None) -> str:
    """Extract the callee module/path hint from a symbol ID, or from its edge's ref.

    ``dst_ref`` (the edge's structured target) answers first, through
    :func:`ir.target_module_slot`: a C / C++ external is one node per name
    (INV-mujov, ruling C4) and its call's headers are on the edge.

    Otherwise delegates to :func:`ir.symbol_path_slot`. For unresolved externals this is
    typically ``"external"`` (entirely ambiguous) or a module path like
    ``"os.environ"`` / ``"subprocess"`` / ``"std::fs"`` when the analyzer
    pinned it down. For in-repo dsts it's the relative file path.

    Used by sink-matching to filter short-name collisions: a sink declared as
    ``multiprocessing.Queue.get`` should NOT match an edge whose dst is
    ``python:external:0-0:get:unresolved`` because the edge could equally be
    ``dict.get``, ``args.get``, etc.

    The path slot is colon-tolerant (ADR-0036 D1a), so a naive
    ``split(":")[1]`` would truncate every colon-bearing module to its first
    component. That is fatal rather than lossy for Rust, whose catalogued sink
    modules are colon-bearing (``std::fs`` would become ``std``): because
    :func:`_lookup_named_entry` rejects on a present-but-mismatched module
    rather than degrading, an edge correctly naming ``std::fs`` would be
    refused while an edge carrying no module at all matched.
    """
    return target_module_slot(symbol_id, dst_ref)


# Source-file extensions stripped when reading a symbol id's PATH segment as a
# module (WI-damir). Named explicitly rather than inferred by length: `net.ws`
# is a real module whose trailing component is two characters, and a heuristic
# that treats short tails as extensions silently rewrites it to `net`.
_SOURCE_FILE_EXTENSIONS = frozenset({
    "py", "pyi", "js", "mjs", "cjs", "jsx", "ts", "tsx", "go", "rs", "rb",
    "java", "kt", "kts", "swift", "scala", "sc", "php", "cs", "c", "h", "cc",
    "cpp", "hpp", "cxx", "m", "mm", "ex", "exs", "erl", "hrl", "sh", "bash",
    "zsh", "pl", "pm", "lua", "dart", "sol", "vue", "svelte",
})


def _module_from_symbol_path(symbol_id: str, dst_ref: Any = None) -> str:
    """Normalise an in-repo symbol id's PATH segment to a module-shaped string.

    ``dst_ref``, an external edge's structured target, names the module before
    the id does (:func:`ir.target_module_slot`; INV-mujov, ruling C4: a C / C++
    call's headers are on its edge, its external node is the name's).

    An in-repo symbol id carries a file path where an external one carries a
    module (``go:logging.go:779-783:Log:function`` vs
    ``go:os:0-0:Remove:external_symbol``). To judge a resolved symbol against a
    catalog entry's declared module (WI-damir) the two have to be comparable,
    so the trailing file extension is dropped and the rest is handed to
    :func:`io_boundary._module_matches`, which normalises ``/`` to ``.`` and
    compares whole components.

    Returns ``""`` when there is no usable path evidence — an ``external``
    placeholder or a malformed id — so the caller can fall back rather than
    reject on the strength of nothing.

    Examples::

        packages/hypergumbo-core/src/hypergumbo_core/cli.py
            -> packages/hypergumbo-core/src/hypergumbo_core/cli   (suffix-matches
                                                                   hypergumbo_core.cli)
        logging.go                    -> logging     (does NOT match log/slog)
        src/pretix/static/d3/d3.v6.js -> src/pretix/static/d3/d3.v6
                                                     (does NOT match console)
    """
    raw = _extract_callee_module(symbol_id, dst_ref)
    if not raw or raw in _UNRESOLVED_MODULE_PLACEHOLDERS:
        return ""
    head, sep, tail = raw.rpartition(".")
    # Strip a trailing SOURCE-FILE EXTENSION, matched against an explicit list.
    #
    # A length heuristic — "a short alphanumeric segment after a dot is an
    # extension" — would strip the module `net.ws`'s real trailing component
    # `ws` to `net`, which then fails to match a catalog entry declared as
    # `net.ws`. A short component is not evidence of an extension, and no
    # length threshold can separate the two; the set has to be named.
    if sep and head and tail.lower() in _SOURCE_FILE_EXTENSIONS:
        raw = head
    return raw


# Edge types that represent call-like relationships for taint propagation.
# Includes direct calls and cross-language linker bridge edges (ADR-0017 §5),
# which fold into ``calls`` + ``meta["bridge_kind"]`` (ADR-0023).
#
# The call-family half is DERIVED from ``call_family_edge_types()``, not
# listed, so every member of the family reaches taint automatically
# (INV-lalad). A private copy would miss, e.g., ``instantiates``: py.py types
# a PascalCase ``module.Attr()`` as ``instantiates``, and without it
# ``subprocess.Popen(tainted)`` would verify CLEAN while
# ``subprocess.run(tainted)`` verifies VIOLATED.
#
# UNION, never replace. The two entries below are taint-specific and are NOT
# call constructs; deriving this whole set from the registry would delete them.
TAINT_CALL_EDGE_TYPES = call_family_edge_types() | frozenset({
    # Attribute-read edges for IO primitives declared under ``attributes:``
    # in io_primitives YAML (os.environ, sys.argv, ...; WI-lokuv). Emitted by
    # the Python analyzer and the tree-sitter analyzer base class (WI-guhok,
    # WI-gapam). Without this edge type, auto-imported TaintSource records
    # for attribute kind primitives would never match in structural
    # propagation.
    "module_attr_ref",
    # Bridge edges are not enumerated: every bridge folds to 'calls', which
    # is already a member, with meta['bridge_kind'] carrying the bridge type
    # (WI-mifor-vabul). Protocol calls likewise fold into 'calls' +
    # meta['protocol'] (WI-vumum-juvil), so HTTP/gRPC/GraphQL call taint
    # propagates through 'calls'. A gRPC RPC implementation is 'implements' +
    # meta['protocol']='grpc' (audit-findings 0016) — NOT a plain set member (that would wholesale-
    # include every structural 'implements' edge); matched by the
    # is_grpc_rpc_implementation predicate via _is_taint_call_edge below.
    #
    # Framework-dispatch edges are call-shaped for taint (INV-zuhig). The
    # Framework linkers (go_cobra, argparse_dispatch, decorator/django/
    # jackson/kafka/caddy/airflow/rust-trait dispatch) emit
    # ``dispatches_to`` for "runtime dispatch will invoke dst with data
    # src controls". Excluding the family would make every
    # framework-dispatched handler unmintable as a start_at:callee source
    # (the self-proof's cmd_* handlers are reachable only through argparse
    # dispatch). Membership grows adjacency and minting monotonically;
    # the one non-additive surface (sanitizer registration over dispatch
    # edges) shares the same predicate deliberately, so a dispatched-to
    # barrier function still registers — one rule, one home.
    "dispatches_to",
})

#: WHAT VALUE EACH MEMBER OF :data:`TAINT_CALL_EDGE_TYPES` CARRIES (WI-kakup).
#: ``test_taint_edge_values.py`` fails when the set and this table disagree,
#: so no edge type joins the set without answering that question (INV-putug).
TAINT_EDGE_VALUE: Final[dict[str, str]] = {
    "calls": "the call's arguments, into the callee",
    "instantiates": (
        "the constructor's arguments, into the instance; the edge lands on "
        "the TYPE, so the walk stops there (_type_node_holds_no_value) and "
        "the initializer hop comes from construction.construction_calls"
    ),
    "dispatches_to": (
        "the data a dispatcher hands its handler; not from a TYPE node "
        "(_dispatch_edge_carries_a_value)"
    ),
    "module_attr_ref": "the attribute's value, to the code reading it",
}


#: The edge type whose value-carrying-ness depends on what emitted it.
DISPATCH_EDGE_TYPE: Final[str] = "dispatches_to"

#: The span slot of an ADR-0036 node id: ``{start}-{end}``, third from the
#: right. Used as the ANCHOR that confirms a string really is a 5-slot id
#: before its last slot is read as a kind.
_ID_SPAN_SLOT = re.compile(r"^\d+-\d+$")


def _id_kind_slot(symbol_id: str) -> Optional[str]:
    r"""The ``kind`` slot of an ADR-0036 node id, or ``None`` if there is none.

    The grammar is ``{lang}:{path}:{start}-{end}:{name}:{kind}`` and only the
    PATH slot is colon-tolerant, so parsing is anchored from the RIGHT: kind is
    the last slot, name the second-to-last, span the third-from-last. The span
    is checked against ``\d+-\d+`` as the anchor rather than trusting a slot
    count, because a colon-bearing path (Rust's ``std::cmp`` module ids) makes
    the count vary.

    Returns ``None`` — never a guess — for anything that does not parse, which
    is what makes the caller FAIL OPEN. A synthetic stand-in, the ``external``
    sentinel and any id predating the grammar all land here, and an edge whose
    source cannot be identified must keep its old meaning rather than be
    silently deleted from the walk.
    """
    parts = symbol_id.split(":")
    if len(parts) < 5 or not _ID_SPAN_SLOT.match(parts[-3]):
        return None
    return parts[-1]


def _dispatch_edge_carries_a_value(edge: dict[str, Any]) -> bool:
    """Whether a ``dispatches_to`` edge moves a value, or only reachability.

    ``dispatches_to`` is in :data:`TAINT_CALL_EDGE_TYPES` because a framework
    dispatcher really does hand data to the handler it invokes (INV-zuhig):
    ``argparse_dispatch`` emits from the enclosing FUNCTION of a
    ``set_defaults(func=cmd_x)`` registration to ``cmd_x``, and without it
    every framework-dispatched handler would be unmintable. This predicate
    preserves that.

    The other half (INV-putug): five linkers — ``django_orm_dispatch``,
    ``airflow_framework_dispatch``, ``jackson_dispatch``, ``rust_trait_dispatch``
    and ``_third_party_bases`` — emit from a TYPE to the framework-called
    methods of that type, which says "the framework may call these on instances
    of this class", not "a value passes from here to there". A type node holds
    no value; an instance does. Consumed as dataflow it yields the path
    ``function --instantiates--> Class --dispatches_to--> Class.save``, which
    terminates at whatever ORM method the linker attached — including one the
    function never calls.

    THE DISCRIMINATOR IS THE SOURCE NODE'S KIND, NOT THE EMITTING LINKER, and
    that distinction is load-bearing: ``di_resolution`` emits from an interface
    METHOD and ``type_hierarchy`` from a parent METHOD, both ordinary virtual
    dispatch that does carry a value. A linker-name blocklist would take those
    with it.

    The vocabulary comes from :func:`type_like_kind_names` rather than a literal
    tuple: a restated set here would drift the day a language adds a type kind,
    and a hand-written copy silently omits one such as ``protocol``
    (history: docs/audits/0018).

    The edges themselves are NOT deleted. They are correct as reachability
    (``django_orm_dispatch`` emits them so dead-code analysis sees the
    framework-called methods as reachable) — removing them would fix a
    taint-reading problem in the wrong artifact and take the architecture
    consumers with it. Only the taint walk's
    reading of them changes.
    """
    kind = _id_kind_slot(edge.get("src", ""))
    return kind is None or kind not in type_like_kind_names()


def _type_node_holds_no_value(node_id: str) -> bool:
    """A TYPE node a value REACHED stops the walk (WI-tibib, WI-kakup).

    A value passed to a construction goes to the INSTANCE: the initializer, a
    hop the walk is handed separately (``construction.construction_calls``).
    The ``instantiates`` edge itself lands on the type node, and every value
    edge out of a type node is code anchored on the class -- a Python class
    body (which ran at import), a Java/C# static or field initializer -- none
    of which receives the constructor's arguments
    (``anchor_execution``'s contract). Followed as dataflow, the hop would make
    ``def f(): data = input(); return C(data)`` violate "untrusted input never
    reaches code execution" through ``class C: y = eval(EXPR)``, whose body
    never sees ``data``. This is :func:`_dispatch_edge_carries_a_value`'s
    INV-putug ruling one step earlier: a type holds no value.

    The edge INTO the type is untouched: it is still a sink site
    (``subprocess.Popen(tainted)``, INV-lalad). And a class whose own body
    reads a source is the walk's SEED, which this does not stop. Fails open on
    an id it cannot parse, like :func:`_id_kind_slot`.
    """
    kind = _id_kind_slot(node_id)
    return kind is not None and kind in type_like_kind_names()


def _is_taint_call_edge(edge: dict[str, Any]) -> bool:
    """True if *edge* (a behavior-map edge dict) carries taint like a call.

    Membership in :data:`TAINT_CALL_EDGE_TYPES`, OR the folded gRPC
    RPC-implementation edge (``implements`` + ``meta['protocol']='grpc'``,
    audit-findings 0016) — the one place taint recognizes the folded form,
    so gRPC taint propagation is preserved without demoting or over-
    including structural ``implements`` edges.

    One narrowing (INV-putug): a ``dispatches_to`` edge out of a TYPE node is
    reachability, not dataflow — see :func:`_dispatch_edge_carries_a_value`.
    It lives here rather than in ``_build_adjacency`` on the same "one rule,
    one home" reasoning as the dispatch membership itself, so the
    minting, adjacency and sanitizer-registration surfaces cannot disagree
    about what a dispatch edge means.

    One widening (WI-nisud): a ``references`` edge that REGISTERS a callback is
    call-shaped, via :func:`is_callback_registration`. javascript emits
    ``references`` where python emits ``dispatches_to``, so without this a
    callback taint source whose handler OWNS A SYMBOL (``addEventListener``,
    ``http.createServer``, ``process.on``) would be inert. An inline
    ``ws.onmessage = function (ev) {...}`` is minted no symbol and collapses
    onto its enclosing function, so its flow crosses no registration edge and
    does not depend on this. It is a predicate and not a set member
    because ``references`` also carries TypeScript type references and
    object-literal field references, neither of which is dataflow; the set
    itself is unchanged and bare ``references`` stays inert.

    THIS ONE IS NOT MONOTONE-ADDITIVE, unlike the ``dispatches_to`` membership.
    :func:`_register_sanitizer_callers` asks this same question, so a callback
    handed to a sanitizer (``arr.map(escapeHtml)``) installs a barrier, and a
    barrier can DELETE a flow. That is the right
    reading of the construct — it is named here because "adjacency only grows"
    is the usual justification for touching this predicate and it does not
    apply.
    """
    etype = edge.get("type", "")
    if etype == DISPATCH_EDGE_TYPE and not _dispatch_edge_carries_a_value(edge):
        return False
    meta = edge.get("meta")
    return (
        etype in TAINT_CALL_EDGE_TYPES
        or is_grpc_rpc_implementation(etype, meta)
        or is_callback_registration(etype, meta)
    )


LITERAL_ONLY_ARG_SHAPE: Final[str] = "literal_only"


def _source_and_sink_are_one_call(
    source_caller: str,
    sink_caller: str,
    source_callee: str,
    sink_callee: str,
    call_lines: Mapping[tuple[str, str], Sequence[int]],
) -> bool:
    """True when the source call site and the sink call site are ONE call.

    A value a call RETURNS cannot be an argument to that same call, so this
    pair anchors no flow. The third per-call-site gate in this module, and
    deliberately the same shape as the other two: `_sink_call_can_carry_taint`
    refuses a site that provably discards, `_source_call_can_mint_taint`
    refuses a site that provably reads memory, and this refuses a *pair* that
    is one invocation. None of the three is the ADR-0017 §3a walk, which
    removes a flow only on its own ``refuted`` verdict (WI-kabif); these
    three refusals are upstream of it and are about what
    counts as a source/sink PAIR at all.

    WHERE IT APPLIES (INV-lozat). Most source/sink pairs are two different
    calls (`db_read` with `db_write`, `net_recv` with `net_send`), but a
    content-returning launch is both at once: `exec.Command(...).Output()`
    receives the child's bytes and IS a subprocess sink. Without this gate
    both propagators pair the call with itself and report "data from a
    subprocess reaches a subprocess" over a call that cannot feed its own
    arguments.

    POSITIVE EVIDENCE IS REQUIRED, and the asymmetry is the whole design.
    Removal is the expensive direction for a security tool, so the gate fires
    only when the edge records EXACTLY ONE call line:

    * TWO OR MORE lines means the caller invokes the primitive twice, and
      iteration N's output really can reach iteration N+1's arguments
      (`out = check_output(out)`), so the flow stays.
    * NONE recorded means we do not know how many calls there are. `meta.
      call_lines` absence is documented as "exactly one site" only alongside
      `edge["line"]`; with neither, an unknown count is not a known one, and
      the flow stays.

    The residual false negative is stated rather than hidden: a single call
    site whose own output feeds its own arguments on a later loop iteration is
    suppressed. That requires the primitive to take the value it returns, in a
    loop, through no intervening call -- `exec.Cmd.Output` takes no arguments
    at all.
    """
    if source_caller != sink_caller or source_callee != sink_callee:
        return False
    return len(set(call_lines.get((source_caller, source_callee), ()))) == 1


def _source_call_can_mint_taint(edge: dict[str, Any]) -> bool:
    """False when this call site provably reads nothing from outside.

    The twin of :func:`_sink_call_can_carry_taint` (WI-lipis). The sink side
    refuses a call site that hands its value to nothing (``> /dev/null``); a
    source site that takes its value from nothing is the same argument
    pointed the other way.

    THE MOTIVATING CASE. ``go.yaml`` files ``bufio.{NewScanner,NewReader}`` as
    ``ipc_recv`` -- which is in :data:`AUTO_SOURCE_LABEL_MAP`, so every call
    site mints ``untrusted_input`` -- on the note "When wrapping os.Stdin", a
    condition no catalogue row can enforce because the row sees the callee and
    the answer is in the ARGUMENT. Ungated,
    ``bufio.NewScanner(strings.NewReader(s))`` would invent an untrusted-input
    SOURCE out of a caller's string, and the DDG could then confirm a route
    from it to ``exec.Command`` at ``confidence: precise`` -- a
    fully-confident false positive built on a value that never left the
    process. In practice such scanners mostly wrap an ``os.Open`` handle
    (``fs_read``, deliberately NOT a taint source), not ``os.Stdin``.

    THE SAME VOCABULARY AS THE SINK SIDE, ON PURPOSE: one generalised
    question rather than a second gate beside it. The sink side asks "does this site cross a boundary AT ALL"
    (:func:`io_boundary.target_kinds_cross_no_boundary`). The source side needs
    a strictly finer question -- "does it cross one that MINTS" -- because an
    ``os.Open`` handle crosses a real boundary (``fs_read``) that is absent
    from :data:`AUTO_SOURCE_LABEL_MAP` by design: the sensitivity of a file
    read depends on what is stored. So this asks
    :func:`io_boundary.read_boundary_for_target_kind`, which answers from the
    non-crossing set FIRST and therefore still moves when that set is widened
    at its single home. Both directions read one vocabulary; neither can drift.

    THREE ANSWERS, AND THE DEFAULT IS THE CONSERVATIVE ONE:

    * the vocabulary has NO opinion on some site's kind (``unresolved``, or a
      value from a future analyzer) -- mint, and let the catalogue row decide;
    * every site crosses nothing, or crosses only non-minting boundaries --
      refuse;
    * any site crosses a minting boundary -- mint. ANY, not every, for
      INV-vukiv's reason: silencing a real receive on the strength of a
      DIFFERENT collapsed call site is the false-negative trade.

    WHAT IT STILL DOES NOT DO. A bare local whose binding the analyzer cannot
    find in the enclosing function -- a parameter, a struct field -- stamps
    nothing and is untouched here. INV-zumin's ruling forbids answering it by
    emitting BOTH boundaries, so the abstention stays an abstention.
    """
    kinds = call_site_target_kinds(edge.get("meta") or {})
    if not kinds:
        return True
    resolved = [read_boundary_for_target_kind(kind) for kind in kinds]
    if any(not known for known, _boundary in resolved):
        return True
    return any(
        boundary in AUTO_SOURCE_LABEL_MAP
        for _known, boundary in resolved
        if boundary is not None
    )


def _sink_call_can_carry_taint(edge: dict[str, Any]) -> bool:
    """False when this call site provably cannot be the sink of a flow.

    THREE INDEPENDENT PROOFS, and they live together because this is the one
    place both propagators ask the question: two copies of one question
    drift apart.

    PROOF ONE — INV-fubag: no argument at this call site can be the tainted
    value. PROOF TWO — INV-nular/INV-kosur: whatever is handed over is
    discarded, so it reaches no zone at all. PROOF THREE — WI-zovuz: no
    externally-derived NAME can reach what the shell itself writes at this
    redirect. Any one makes the finding false rather than merely unproven,
    which is what licenses a gate here at all.

    PROOF THREE, and why it is a proof rather than a heuristic. bash carries no
    dataflow, so without this proof a redirect-sink finding rests on
    reachability alone: "this file reads the environment somewhere AND
    reaches a function that writes somewhere". ``redirect_origin_names``
    closes the derivation over the whole
    file — assignments, and positional parameters bound at every call site of
    the enclosing function — and reports which externally-derived names can
    reach the three things the SHELL contributes: the target operand, a
    heredoc body it expands itself, and every producing stage's arguments. An
    EMPTY list therefore says no value this program holds can be what crossed,
    and bash's only taint sources are name-derived.

    IT IS DELIBERATELY NOT THE BYTE-PRODUCER QUESTION, which answers
    wrongly. "Is the writer an external program?" deletes
    ``echo "$SIGNING_CERT" | base64 -d > cert.pfx``, where a real
    certificate is written and only stage ONE is a builtin, and it mistakes
    ``sed -E "s#x#${v}#" f > out``, where an in-process value is
    interpolated THROUGH an external command. Asking which NAME can reach
    survives both.

    THE FETCH CASE IS LEFT OPEN ON PURPOSE. ``curl -L "$URL" > "$DEST"``
    credits ``URL`` here, because deciding that curl's argument SELECTS a
    remote resource rather than being interpolated into its output is
    per-command semantics this gate does not have. The conservative answer
    costs little here, and :func:`_source_names_can_reach_sink` still refuses
    the false PAIRS it can prove (INV-fumod shape (b)).

    INV-fubag. Taint models a flow as the tainted value being an ARGUMENT to
    the sink call or its RECEIVER. When a producer can prove every argument at
    a call site is a literal constant -- or that there are no arguments at all
    -- neither can be the tainted value, and the receiver of a call like
    ``tempfile.TemporaryDirectory()`` is a module. So the flow is not merely
    unlikely, it is impossible under the model the tool itself uses. This is a
    proof, which is why it needs no threshold and costs no recall.

    Construction edges are where argument-free sink calls concentrate
    (docs/measurements/0003). The constructor is the wrong anchor for a
    constructor-shaped I/O
    sink -- ``ZipFile(path,'w')`` opens and ``zipp.writestr(...)`` writes -- so
    anchored there the sink witnesses only "an fs resource was created in this
    function" and any tainted value in scope produces a flow.

    IT STAYS A SINK WHEN ITS ARGUMENT IS TAINTED. ``ZipFile(path, "w")``, where
    ``path`` came from ``os.path.expanduser``, is a true positive, and this gate
    must never remove it; the positive controls in
    ``test_taint_sink_argument_gate.py`` pin that.

    DEFAULT-DENY ON THE SILENCING DIRECTION. Only the one value we can prove
    safe suppresses; an absent key, an unrelated key, or an unrecognised value
    all keep the finding. Absence is the state of every edge in every behavior
    map written before this key existed, and a gate whose default silenced
    findings would be a false-negative generator on a security analysis.

    THE DISCARD CLAUSE, AND WHY IT IS HERE AND NOT UPSTREAM (INV-kosur).
    ``tag_io_boundaries`` applies ``target_kinds_cross_no_boundary``, but the
    taint arm derives its sinks straight from the catalogue
    (:data:`AUTO_SINK_ZONE_MAP` over every ``fs_write`` row). Without this
    clause ``echo "$API_KEY" > /dev/null`` would read ``confirmed`` against
    ``{boundary: fs_write, must_not_exist: true}`` and ``violated`` against
    ``{taint_flow: host_secret -> host_fs}``: same tree, same edge, opposite
    verdicts. The gate's own reasoning — "the kernel
    discards the bytes and no observation anywhere differs because the
    redirect ran" — is about the CALL SITE and says nothing about claim shape,
    so it belongs on every path that asks whether that site is a sink.

    Refusing the match UPSTREAM in ``classify_call_in_catalog`` would be
    worse (INV-nular): the coverage gate asks "did the catalogue EXAMINE this
    call" and the answer is emphatically yes, so refusing there trades a
    false ``violated`` for an ``inconclusive``.

    THE SOURCE SIDE IS DELIBERATELY NOT GATED. ``< /dev/null`` yields EOF and
    is exactly as vacuous, but no boundary that can carry an
    ``io_target_kind`` stamp derives a taint source: the stamp rides on bash
    redirects, and bash files ``redirect`` under ``fs_write``/``fs_read``,
    neither of which is in :data:`AUTO_SOURCE_LABEL_MAP`. A source-side clause
    would be unreachable, and an unreachable gate proves nothing. The premise
    is re-derived from the shipped catalogues by
    ``test_no_shipped_catalogue_derives_a_source_from_a_redirect``, which
    fails with the remedy if someone files ``redirect.<`` as ``ipc_recv``.
    """
    meta = edge.get("meta") or {}
    if target_kinds_cross_no_boundary(call_site_target_kinds(meta)):
        return False
    origins = meta.get("redirect_origin_names")
    if isinstance(origins, list) and not origins:
        return False
    return meta.get("call_arg_shape") != LITERAL_ONLY_ARG_SHAPE


def _source_names_can_reach_sink(
    source_names: Optional[frozenset[str]],
    sink_names: Optional[frozenset[str]],
) -> bool:
    """False when no name this source carries can reach what the sink writes.

    INV-fumod shape (b). A PAIR-level proof, which is why it lives beside
    :func:`_source_and_sink_are_one_call` rather than inside either
    per-call-site gate: neither edge alone answers it. The source edge knows
    WHICH environment name it read (``env_var``); the sink edge knows which
    names can reach what the shell writes there (``redirect_origin_names``);
    the flow is false only if those sets are disjoint.

    WHY THE PER-EDGE GATE IS NOT ENOUGH. ``curl -L "$URL" >
    "$DEST_PATH/$DEST_JAR"`` IS reached by a name — ``DESTINATION``, via
    ``DEST_PATH="$DESTINATION/drivers/"`` — so ``_sink_call_can_carry_taint``
    keeps it, correctly. A row sourced at ``MYSQL_JDBC_VERSION``, read on the
    FILE symbol while ``DESTINATION`` is read inside ``download_driver``, is
    false: two source sites, one sink, so the false pair can be refused while
    the other stands.

    DEFAULT-DENY ON THE SILENCING DIRECTION. The pair survives unless BOTH
    sides are known and provably disjoint. ``None`` on either side means the
    question was not answered — a language with no name-level flow, a map
    written before these keys existed — and an EMPTY source set means the
    source carries no name at all, which is every source in every other
    language. An empty SINK stamp is deliberately not answered here: "no name
    reaches this redirect" is already a proof and it is
    :func:`_sink_call_can_carry_taint`'s to make, so answering it twice would
    put one fact in two homes.
    """
    if not source_names or sink_names is None:
        return True
    if not sink_names:
        return True
    return bool(source_names & sink_names)


def _name_flow_indexes(
    edges: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str], frozenset[str]],
           dict[tuple[str, str], Optional[frozenset[str]]]]:
    """Per (caller, callee): the names a source read, and the names a sink can write.

    Both are keyed by the pair rather than by the edge because that is the
    granularity the propagator pairs at. A source key unions every environment
    name read at that site — a file symbol reading three version variables
    reaches them through one ``env.environ`` callee — which is the
    conservative direction: refusing the pair then requires ALL of them to be
    unreachable.

    A sink key is ``None`` the moment ANY edge under it lacks the stamp. A
    partial answer must not read as a complete one: the unstamped edge could
    be reached by a name the stamped ones are not.

    THE SAME HOLDS INSIDE ONE COLLAPSED EDGE (INV-rajak). A ``None`` member of
    ``redirect_origin_names_values`` is a site with no stamp, so the sink key
    is ``None``; a ``None`` member of ``env_var_values`` is a read whose name
    was not recovered, so the source carries an unknown name and its set is
    returned EMPTY, which :func:`_source_names_can_reach_sink` already reads
    as "keep the pair".
    """
    source_names: dict[tuple[str, str], set[str]] = defaultdict(set)
    unnamed_sources: set[tuple[str, str]] = set()
    sink_names: dict[tuple[str, str], Optional[set[str]]] = {}
    for edge in edges:
        meta = edge.get("meta") or {}
        key = (edge.get("src", ""), edge.get("dst", ""))
        env_var = meta.get("env_var")
        if isinstance(env_var, str) and env_var:
            source_names[key].add(env_var)
        # ``<key>_values`` is where a collapsed edge's DISAGREEING per-site
        # values live (:func:`ir._absorb_per_call_site_key`), and reading only
        # the singular silently loses exactly the interesting case: a symbol
        # reading three variables at three lines has no ``env_var`` and an
        # ``env_var_values`` holding all three.
        for value in meta.get("env_var_values") or ():
            if isinstance(value, str) and value:
                source_names[key].add(value)
            elif value is None:
                unnamed_sources.add(key)
        if str(meta.get("io_primitive", "")).startswith("redirect."):
            stamps = meta.get("redirect_origin_names_values")
            if isinstance(stamps, list) and None in stamps:
                sink_names[key] = None
                continue
            if isinstance(stamps, list):
                # Sites disagreed. Union them: any of those sites could be the
                # one this pair flows to, and a bigger set keeps more findings.
                merged = {str(n) for stamp in stamps
                          if isinstance(stamp, list) for n in stamp}
            elif isinstance(meta.get("redirect_origin_names"), list):
                merged = {str(n) for n in meta["redirect_origin_names"]}
            else:
                sink_names[key] = None
                continue
            if key in sink_names and sink_names[key] is None:
                continue
            bucket = sink_names.setdefault(key, set())
            assert bucket is not None  # narrowed by the branch above
            bucket.update(merged)
    for key in unnamed_sources:
        source_names[key] = set()
    return (
        {k: frozenset(v) for k, v in source_names.items()},
        {k: (None if v is None else frozenset(v)) for k, v in sink_names.items()},
    )


def _build_adjacency(
    edges: list[dict[str, Any]],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Build forward and reverse adjacency lists from edge dicts.

    Includes call-type edges and cross-language linker bridge edges
    (ADR-0017 §5). Bridge edges are taint-transparent by default —
    IPC serialization does not sanitize taint.
    Returns (forward_adj, reverse_adj).
    """
    forward: dict[str, set[str]] = defaultdict(set)
    reverse: dict[str, set[str]] = defaultdict(set)

    for edge in edges:
        if not _is_taint_call_edge(edge):
            continue
        src = edge["src"]
        dst = edge["dst"]
        forward[src].add(dst)
        reverse[dst].add(src)

    return dict(forward), dict(reverse)


def _build_sanitizer_index_multi(
    sanitizers: list[TaintSanitizer],
) -> dict[str, list[TaintSanitizer]]:
    """Index sanitizers by callee name as a list, not a single entry.

    One function may be declared as a sanitizer for several distinct
    input_taint labels — the zone-barrier pattern in hypergumbo's
    self-audit uses one barrier function per wrapper to sanitize every
    entry-point label so a single call blocks BFS regardless of which
    entry-point seeded the trace. Indexing as a flat dict would
    overwrite all but one entry; the list-indexed version preserves
    every (qualified_name → input_taint) declaration so the BFS
    consumer can register sanitization for every applicable label.
    """
    index: dict[str, list[TaintSanitizer]] = defaultdict(list)
    for san in sanitizers:
        index[san.qualified_name].append(san)
        index[san.short_name].append(san)
        # Bare-method-name fallback (parity with the source/sink indexers)
        # so unresolved edges that only have the leaf name still match.
        if "." in san.qualified_name:
            leaf = san.qualified_name.rsplit(".", 1)[-1]
            if leaf != san.short_name:
                index[leaf].append(san)
    return index


def _iter_sink_sites(
    sink_callers: "dict[str, list[tuple[str, TaintSink]]]",
) -> "Iterator[tuple[str, str, TaintSink]]":
    """Yield ``(caller, sink_callee_id, sink)`` for every sink call site.

    ``sink_callers`` maps a CALLER to every sink it calls — a list, so a
    function calling two different sinks reports both. Shared by the
    structural and the DDG pass so the two cannot drift.
    """
    for caller, entries in sink_callers.items():
        for sink_callee_id, taint_sink in entries:
            yield caller, sink_callee_id, taint_sink


def _edge_call_sites(edge: dict[str, Any]) -> list[int]:
    """Every line this call edge is known to occur on.

    ``edge["line"]`` alone is NOT every call site. ``ir.deduplicate_edges``
    keeps one edge per ``(src, dst, edge_type)`` carrying whichever site was
    encountered FIRST, so asking "does the taint reach ``line``?" asks about an
    arbitrary one of N — a function calling ``fmt.Printf`` twelve times has
    one edge, and the tainted call need not be the one the edge recorded.
    ``meta.call_lines`` preserves the rest; absence of that field is its
    contract for "exactly one site".

    ONE HOME, because two consumers need it — the §3a walk's line index and
    the sanitizer-line index WI-fasub keys on — and a second copy of a parse
    drifts.

    Validated rather than trusted: ``meta`` is an open dict deserialized from an
    artifact that may predate the field or have been hand-edited, and a non-int
    member would reach a ``sink_line > source_line`` comparison as a TypeError.
    """
    sites: list[int] = []
    recorded = (edge.get("meta") or {}).get("call_lines")
    if isinstance(recorded, list):
        sites = [ln for ln in recorded if isinstance(ln, int)]
    edge_line = edge.get("line")
    if isinstance(edge_line, int) and edge_line not in sites:
        sites.append(edge_line)
    return sites


def _catalogue_key_for_edge(edge: dict[str, Any]) -> str | None:
    """The §4 catalogue key for *edge*, or None if it may not be catalogued.

    WI-zumud. ``_qualified_callee`` normalises an in-repo callee's module slot
    with ``_module_from_symbol_path``, which strips the source file extension
    (INV-rozaj)::

        go:net/http.go:1-5:Get:function -> 'net/http.Get'     == stdlib

    Stripping the extension is CORRECT — it is what makes a first-party callee
    catalogueable at all — but it also means a Go repo with a root-level
    ``net/http.go`` produces a key equal to a SHIPPED stdlib summary. That
    is the WI-damir shape (a first-party symbol matching a catalogue primitive
    by name alone) reappearing in the §4 lookup rather than in sink matching,
    and WI-damir's ruling applies: resolution establishes WHICH IN-REPO SYMBOL is called and says nothing about whether
    that symbol IS the catalogued primitive.

    NOT IN ``_qualified_callee``, deliberately. Gating key CONSTRUCTION would
    also break ``test_in_repo_callee_key_has_no_file_extension``, which pins
    the extension-free key (INV-rozaj). The key SHAPE is right; what is wrong is handing a
    first-party key to a catalogue that describes stdlib and third-party
    surfaces. So the provenance decision gets its own home and the key builder
    is left alone.

    ADR-0037 ruling 4: the verdict is read from ``is_resolved``, NEVER from the
    dst string's ``:unresolved`` suffix. WI-pubiv's boundary-id remap rewrites
    that suffix to ``:external_symbol`` on the final graph, so a string check
    would read every unresolved edge as resolved and bypass this gate entirely.

    DIRECTION, and it is why this gate is safe. A summary that says
    "terminates" lets the §3a walk CLOSE a branch, and a false close REMOVES a real finding. Refusing to catalogue can only produce
    FEWER terminations, hence more unknowns and more surviving violations. The
    ``.get(..., True)`` default carries the same direction: an edge with no
    resolution verdict — an older artifact, a hand-edited map — is treated as
    first-party and is not catalogued (L54 default-deny; enumerate the
    PERMITTING case, which here is "the callee is known to be external").

    The shipped catalogue declares no first-party summaries today, so this
    gives up nothing real. Should one ever be added, the fix is catalogue
    PROVENANCE (match a first-party callee only against a project-local entry),
    not weakening this gate.
    """
    if edge.get("is_resolved", True):
        return None
    return _qualified_callee(edge.get("dst", ""))


def _register_sanitizer_callers(
    edges: list[dict[str, Any]],
    sanitizer_by_callee: dict[str, list[TaintSanitizer]],
    sanitizer_callers: "dict[str, dict[str, list[TaintSanitizer]]]",
    sanitizer_lines: "dict[tuple[str, str], list[int]] | None" = None,
) -> None:
    """Populate sanitizer_callers from edges + multi-sanitizer index.

    Each edge whose callee matches one or more sanitizers adds an entry
    per matched sanitizer's input_taint label to the caller's sanitizer
    dict — so a caller of a multi-label barrier picks up every label.

    Sanitizer matching applies the same resolution-/kind-aware gate that
    source/sink matching does (``_match_propagation_entry`` /
    ``gate_named_entry``; INV-finoh), so a phantom barrier is never registered from a
    bare-name collision — which would silently SUPPRESS a real taint flow (a
    false negative, worse than a missed barrier for a security tool). A
    *resolved* edge trusts its resolution (exact-name match). An
    *unresolved* edge is the short-name-collision surface, and it binds ONLY on
    positive receiver evidence: an exact ``qualified_name`` match on the
    callee name (parity with ``_lookup_named_entry``'s qualified-first
    branch), the MODULE slot plus the callee name matching one, or a callee
    name that carries its own owner (see the third branch in the body).
    Anything else is refused.

    PRESENCE IS ENUMERATED, NOT ABSENCE (INV-fuduz). Refusing on signs that
    evidence is missing (a stamped ``call_construct == "method"``, an
    ``ambiguous_names`` short name) and otherwise permitting cannot work,
    because a missing thing cannot be enumerated: a bare java ``doFinal(p)``
    emits ``java:external:0-0:doFinal:external_symbol`` with no
    ``call_construct`` and would register ``javax.crypto.Cipher.doFinal`` as a
    barrier on its caller, and no sanitizer short name appears in
    ``ambiguous_names``, which is sourced from the io_primitives
    I/O-collision vocabulary.

    REQUIRING PRESENCE COSTS NO EXPRESSIVENESS. The shipped sanitizers are
    receiver-shaped (``Fernet.encrypt``, ``Cipher.doFinal``,
    ``AEAD.Seal``, ``Hkdf::expand``, ...), so binding one from a bare name with
    no receiver was never justified in ANY language — java's lack of free
    functions is a sufficient reason, not a necessary one. A sanitizer
    catalogued under a genuinely bare name still binds through the first
    branch. Direction is safe: refusing a barrier can only ADD findings.

    That receiver evidence is read from BOTH slots it can occupy. The
    name-slot form is the synthetic one; production analyzers put the
    inferred type in the MODULE slot, so consulting only the name slot would
    leave the permit branch unreachable for every method-shaped sanitizer.
    The module-slot check below is what gives parity with
    ``_lookup_named_entry``, which consults the module slot. An untyped
    receiver still carries the ``external``
    placeholder, still yields no module, and is still refused. (The
    ``kind``-filter for a free-function call matching a method-kind sanitizer
    is not applied here because the sanitizer catalog carries no explicit
    ``kind`` — a documented follow-up requiring a sanitizer-YAML schema field.)

    ``sanitizer_lines``, when supplied, additionally records
    ``(caller, input_taint) -> [line, ...]`` for every barrier call site. That
    index is what lets the DDG pass honour a sanitizer in the SAME function as
    the source (WI-fasub), and it is collected HERE rather than re-derived at
    the point of use so the INV-finoh resolution-/kind-aware gate above governs
    both. Re-matching sanitizers at a second site would create an ungated copy
    of this registration, and a phantom barrier silently deletes real flows;
    the caller that needs lines passes a dict, the one that does not passes
    nothing.
    """
    for edge in edges:
        if not _is_taint_call_edge(edge):
            continue
        callee_name = _extract_callee_name(edge["dst"])
        matched_list = sanitizer_by_callee.get(callee_name)
        if not matched_list:
            continue
        if not edge.get("is_resolved", True):
            qualified = any(
                s.qualified_name == callee_name for s in matched_list
            )
            if not qualified:
                # Receiver evidence also arrives in the MODULE slot, and in
                # production that is the ONLY place it arrives. An analyzer
                # that inferred the receiver's type emits
                # ``py:Fernet:0-0:encrypt:…``; the name-slot form
                # ``py:external:0-0:Fernet.encrypt:…`` the branch above
                # matches is a synthetic shape no analyzer produces for a
                # method call. Reading only the name slot would make the
                # permit branch ``"Fernet.encrypt" == "encrypt"`` — false by
                # construction for every method-shaped sanitizer — so the
                # barrier arm would be dead at every idiomatic call site.
                #
                # ``_module_from_symbol_path`` returns "" for the ``external``
                # placeholder, so an UNTYPED receiver still yields no
                # candidate and is still refused: INV-finoh's guarantee is
                # preserved rather than widened. The WHOLE qualified name
                # must match — a typed receiver of the wrong type is evidence
                # AGAINST this sanitizer, not permission to assume it.
                module = _module_from_symbol_path(edge["dst"])
                if module:
                    fq = f"{module}.{callee_name}"
                    qualified = any(
                        s.qualified_name == fq for s in matched_list
                    )
            if not qualified and member_owner(callee_name) is not None:
                # THIRD FORM OF RECEIVER EVIDENCE: the callee NAME carries its
                # own owner. A call site that says ``Fernet.encrypt`` names the
                # receiver type even when the module slot holds the ``external``
                # placeholder and the catalogue spells the entry out in full as
                # ``cryptography.fernet.Fernet.encrypt``. That is evidence, and
                # the two branches above both miss it — the first wants an exact
                # whole-name match, the second wants a module slot.
                #
                # THE BOUNDARY IS WHAT MAKES IT EVIDENCE RATHER THAN A SUFFIX
                # COLLISION. ``member_owner`` is what distinguishes
                # ``Fernet.encrypt`` (an owner, so a receiver was named) from a
                # bare ``encrypt`` (none, so nothing was named), and the match
                # must land on a separator boundary or ``t.encrypt`` would bind
                # ``...Fernet.encrypt``. The separator vocabulary is IMPORTED,
                # never re-spelled: ``member_names`` fails the build on a
                # hand-rolled copy, and ``::`` (rust) and ``#`` (ruby) are as
                # load-bearing as ``.``.
                qualified = any(
                    s.qualified_name.endswith(f"{separator}{callee_name}")
                    for s in matched_list
                    for separator in MEMBER_NAME_SEPARATORS
                )
            if not qualified:
                # ABSENCE OF EVIDENCE IS REFUSAL, NOT PERMISSION (INV-fuduz).
                # The branches above enumerate the ways receiver evidence can
                # be PRESENT, and that set is bounded. The ways it can be
                # ABSENT cannot be enumerated: a BARE call carries no
                # receiver token, so it is not syntactically a method call
                # and cannot honestly be stamped one (``call_construct``
                # names the SYNTACTIC construct, ADR-0024 — stamping it would
                # file a resolution fact under a construct name), and the
                # ``ambiguous_names`` lists hold no sanitizer short name,
                # being sourced from the io_primitives I/O-collision lists.
                continue
        for matched in matched_list:
            # A LIST, NOT A SLOT (INV-pojib). Several shipped ``*.encrypt``
            # sanitizers match a bare ``encrypt`` callee, and assigning would
            # let the LAST match win, attributing ``Fernet.encrypt`` to
            # ``ChaCha20Poly1305.encrypt``. The barrier only asks WHETHER some
            # sanitizer carries this label; attribution asks WHICH, and the
            # honest answer is "one of these".
            bucket = sanitizer_callers[edge["src"]].setdefault(
                matched.input_taint, [],
            )
            if matched not in bucket:
                bucket.append(matched)
            if sanitizer_lines is not None:
                sanitizer_lines.setdefault(
                    (edge.get("src", ""), matched.input_taint), [],
                ).extend(_edge_call_sites(edge))


def find_source_callers(
    edges: Sequence[dict[str, Any]],
    sources: Sequence[TaintSource],
    ambiguous_names: frozenset[str],
    language: str,
) -> list[tuple[str, str, TaintSource]]:
    """Every ``(caller, callee, source)`` a call edge mints, ONE PER LABEL.

    Both propagation arms ask this, so it lives once.

    ONE PRIMITIVE CAN CARRY TWO LABELS (INV-dadu). ``document.location`` is
    declared under ``env_read`` and ``navigation_read`` with ``simultaneous``,
    so it derives a ``host_secret`` source AND an ``untrusted_input`` one.
    :func:`_match_propagation_entry` returns one entry per edge, because its job
    is to pick the right PRIMITIVE among same-named candidates; asked alone it
    would keep whichever label was indexed first and drop the other, so the
    page URL reaching ``eval`` would be a secret flow and never an
    attacker-input one.

    So the primitive is chosen by that matcher, and its SIBLINGS -- entries
    for the same ``(module, name, kind)`` under another label -- are then
    matched through the same gates on their own. Nothing is added for a
    primitive with one label, which is every shipped source but the page URL.
    Siblings sharing the matched label (``unistd.read`` derives
    ``untrusted_input`` from both ``net_recv`` and ``ipc_recv``) stay one
    source.

    A SOURCE THAT TAINTS NO VALUE MINTS NOTHING (WI-patit). The primitive is
    still CHOSEN -- so a same-named row cannot take its place -- and then
    dropped when :func:`_taints_a_value` says the call hands its caller
    nothing tainted. INV-komoj's return lift (:func:`_lift_returned_sources`)
    reads the same field for the same reason: a source whose return is not its
    value is never lifted into a caller either.
    """
    by_callee = _build_callee_index(sources)
    by_primitive: dict[tuple[str, str, str], list[TaintSource]] = defaultdict(list)
    for src in sources:
        by_primitive[(src.module, src.name, src.kind)].append(src)
    sibling_indexes: dict[tuple[str, str, str], list[dict[str, list[TaintEntry]]]] = {}
    for key, group in by_primitive.items():
        labels_seen: set[str] = set()
        indexes: list[dict[str, list[TaintEntry]]] = []
        for src in group:
            if src.taint_label not in labels_seen:
                labels_seen.add(src.taint_label)
                indexes.append(_build_callee_index([src]))
        if len(indexes) > 1:
            sibling_indexes[key] = indexes

    callers: list[tuple[str, str, TaintSource]] = []
    for edge in edges:
        if not _is_taint_call_edge(edge) or not _source_call_can_mint_taint(edge):
            continue
        matched = _row_of(by_callee, edge, ambiguous_names, language)
        if not matched:
            continue
        if _taints_a_value(matched):
            callers.append((edge["src"], edge["dst"], matched))
        key = (matched.module, matched.name, matched.kind)
        for index in sibling_indexes.get(key, ()):
            sibling = _row_of(index, edge, ambiguous_names, language)
            if (sibling and sibling.taint_label != matched.taint_label
                    and _taints_a_value(sibling)):
                callers.append((edge["src"], edge["dst"], sibling))

    callers.extend(_uncalled_callee_seeds(
        edges, sources, callers, ambiguous_names, language))

    # One expression, one flow (INV-sukoh). ``os.environ.get(...)`` emits an
    # attribute-reference edge AND a call edge, so the parent row and its own
    # slot-family row both match the single read.
    return subsume_slot_family_parents(callers)


def _uncalled_callee_seeds(
    edges: Sequence[dict[str, Any]],
    sources: Sequence[TaintSource],
    minted: Sequence[tuple[str, str, TaintSource]],
    ambiguous_names: frozenset[str],
    language: str,
) -> list[tuple[str, str, TaintSource]]:
    """``(symbol, symbol, row)`` for each callee-seeded row no call edge minted.

    A CALLEE-SEEDED ROW NAMES A DECLARATION, NOT A CALL (ADR-0017 §2a,
    ``start_at``; owner ruling, WI-joliz). Where a call-shaped edge reaches
    the declared function, that edge mints it. An entry point the repository
    never calls itself (a framework's handler no linker recognises, the target
    of generated code) has no such edge, and keyed on the edge alone it was a
    declared source that minted nothing: the claim read ``confirmed``.

    THE ROW IS THE EVIDENCE, NOT THE GRAPH. INV-zuhig's boundary stands: a
    bare ``references`` edge at a registration site is not evidence the
    handler runs, it is not a taint edge, and nothing is minted at it. What
    differs here is who is speaking. A row with ``start_at: callee`` is the
    user's statement that the function is an entry point, and no edge the
    analyzer finds or fails to find bears on that.

    So each function that makes a taint-carrying call is matched against the
    callee-seeded rows as if called, through the same matcher and its gates.
    A function that calls nothing reaches no sink and is not asked. The triple
    names the function as its own caller: the seed and the finding's source
    symbol are both the declaration. One mint per ``(function, label)``, and
    none where an edge already minted that pair, so a called entry point's
    findings are what they were.
    """
    by_label: dict[str, list[TaintSource]] = defaultdict(list)
    for source in sources:
        if not _seeds_at_caller(source):
            by_label[source.taint_label].append(source)
    if not by_label:
        return []
    seen = {
        (callee, row.taint_label)
        for _caller, callee, row in minted if not _seeds_at_caller(row)
    }
    symbols = list(dict.fromkeys(
        edge["src"] for edge in edges if _is_taint_call_edge(edge)))
    seeds: list[tuple[str, str, TaintSource]] = []
    for label, rows in by_label.items():
        index = _build_callee_index(rows)
        for symbol in symbols:
            if (symbol, label) in seen:
                continue
            row = _row_of(
                index, {"src": symbol, "dst": symbol}, ambiguous_names, language)
            if row is not None:
                seen.add((symbol, label))
                seeds.append((symbol, symbol, row))
    return seeds


def _taints_a_value(source: TaintSource) -> bool:
    """Does a call to ``source`` hand its caller a tainted value? (WI-patit)

    ``False`` only for a CALLER-seeded source declaring that its return value
    is untainted AND naming no tainted argument. Argument taint has no carrier
    of its own in either propagator, so a source naming one keeps minting at
    the call: the conservative reading, since refusing it would silence a
    declared source. A callee-seeded source (``start_at: callee``) names an
    entry point, not a returned value, so ``return_tainted`` says nothing about
    it and it always mints.
    """
    return (
        source.return_tainted
        or bool(source.argument_tainted)
        or not _seeds_at_caller(source)
    )


def subsume_slot_family_parents(
    callers: Sequence[tuple[str, str, TEntry]],
) -> list[tuple[str, str, TEntry]]:
    """Drop a parent ATTRIBUTE match when its own slot family matched too.

    ``python.yaml`` deliberately carries a parent attribute row
    beside a child slot-family row — ``os`` / ``environ`` beside
    ``os.environ`` / ``get`` — and the child's note says why: *"a method call
    on the mapping carries os.environ as its module slot, where the parent's
    attribute row cannot reach."* They are COMPLEMENTARY by design: parent
    for a bare ``os.environ[...]`` read, child for ``os.environ.get(...)``.

    On the ``.get`` form both reach, because the analyzer emits TWO edges for
    the one expression — a ``module_attribute_reference`` to ``os.environ`` and
    an ``ast_call_direct`` to ``os.environ.get`` — so without this one read
    would be two flows (INV-sukoh).

    THE RELATION IS COMPUTED FROM THE CATALOGUE, NOT LISTED HERE. An entry is a
    slot-family PARENT when its qualified name is the MODULE SLOT of another
    entry matched AT THE SAME CALLER. That is the catalogue's own structure, so
    a user-supplied catalogue with the shape is covered without a table anyone
    has to remember to extend. Shipped rows with the shape (the full lists
    are pinned in ``test_slot_family_subsumption.py``): Python's
    ``os.environ`` (env_read), ``sys.stdin`` (ipc_recv), ``sys.stdout`` and
    ``sys.stderr`` (logging) among others, and JavaScript's ``Intl``
    services (host_info_read) — so it is SYMMETRIC, and this runs on the
    sink side as well as the source side.

    CONDITIONAL ON THE CHILD, which is what makes it safe. A bare
    ``os.environ["X"]`` emits only the attribute edge; nothing subsumes it and
    the read is still reported. Dropping the parent unconditionally would
    delete the read outright.

    A ``callee``-seeded source is never subsumed and never subsumes. Its BFS
    seeds at the source callee rather than the caller, so parent and child
    search DIFFERENT subgraphs; folding them would silently change which
    subgraph was searched, which is not the duplicate-report this fixes.

    WHAT IS DEDUCTED IS A NAME, NOT A FLOW. Where both forms genuinely occur in
    one symbol, the two edges are indistinguishable from the single-form case:
    edges are deduplicated on ``(src, dst, edge_type)`` (INV-vukiv), so the
    multiplicity is already gone before this sees it. The coarser NAME is
    dropped and the finding is still reported — no verdict moves, and the name
    retained is the strictly more specific description of the same crossing.
    """
    children_by_caller: dict[str, set[str]] = defaultdict(set)
    for caller_id, _callee_id, entry in callers:
        if _seeds_at_caller(entry):
            children_by_caller[caller_id].add(entry.module)

    kept: list[tuple[str, str, TEntry]] = []
    for caller_id, callee_id, entry in callers:
        qualified = _qualify(entry.module, entry.name)
        if (
            _seeds_at_caller(entry)
            and qualified != entry.module
            and qualified in children_by_caller[caller_id]
        ):
            continue
        kept.append((caller_id, callee_id, entry))
    return kept


def _subsume_sink_sites(
    sink_callers: dict[str, list[tuple[str, TaintSink]]],
    *,
    carriers: Optional[Mapping[tuple[str, str], tuple[Optional[str], ...]]] = None,
    site_lines: Optional[Mapping[tuple[str, str], Sequence[int]]] = None,
) -> None:
    """Apply the two sink-side subsumptions to the sink index, in place.

    The sink index is keyed by caller and holds ``(callee_id, sink)`` pairs
    rather than the flat triples the source arm carries, so this adapts the
    shape instead of duplicating the relation (L9: one fact, one home).

    1. :func:`subsume_slot_family_parents` (INV-sukoh): ``sys.stderr.write(x)``
       names the stream in its own module slot.
    2. INV-hopib: a stream-object sink CARRIED by a call that is itself a sink.
       ``print(k, file=sys.stderr)`` matches ``sys.stderr`` as a sink of its
       own beside ``print``, because the stream's ``module_attr_ref`` edge is a
       taint call edge wherever the object is used: one write, two findings,
       and the stream's names a sink with no arguments. ``carriers`` maps each
       ``(caller, callee)`` attribute site to its uses'
       ``attr_carrier`` values (``<callee>@<line>``, ``None`` for a use
       outside any call; :func:`call_site_attr_carriers`). The stream site is
       dropped when EVERY use is carried, and every carrier is a matched
       non-attribute sink AT THE SAME CALLER, on the carrier's line, whose name
       is the carrier's last name component, in the stream's zone. Anything
       less keeps it: an uncarried use may write through an alias, a carrier
       that is not a sink (``json.dump``, a first-party helper) leaves the
       stream the only thing the record can name, and a carrier in another
       zone would take the other claim's only finding with it.
    """
    for caller_id, sites in list(sink_callers.items()):
        kept = subsume_slot_family_parents(
            [(caller_id, callee_id, sink) for callee_id, sink in sites],
        )
        sink_callers[caller_id] = [
            (callee_id, sink) for _caller, callee_id, sink in kept
        ]
    if not carriers:
        return
    lines = site_lines or {}
    for caller_id, sites in list(sink_callers.items()):
        carried_by = {
            (sink.name, sink.zone, line)
            for callee_id, sink in sites
            if not read_not_called(sink.kind)
            for line in lines.get((caller_id, callee_id), ())
        }
        sink_callers[caller_id] = [
            (callee_id, sink) for callee_id, sink in sites
            if not _carried_by_sink_calls(
                carriers.get((caller_id, callee_id), ()), sink.zone, carried_by,
            )
        ]


def _carried_by_sink_calls(
    uses: tuple[Optional[str], ...],
    zone: str,
    carried_by: set[tuple[str, str, int]],
) -> bool:
    """Whether EVERY use in ``uses`` is a call ``carried_by`` holds in ``zone``."""
    if not uses:
        return False
    for use in uses:
        if use is None:
            return False
        callee, _, line = use.rpartition("@")
        name = re.split(r"\.|::", callee)[-1]
        if not line.isdigit() or (name, zone, int(line)) not in carried_by:
            return False
    return True


def _note_sink_site(
    edge: Mapping[str, Any],
    carriers: dict[tuple[str, str], tuple[Optional[str], ...]],
    site_lines: dict[tuple[str, str], list[int]],
) -> None:
    """Record a matched sink edge's carriers and lines for the INV-hopib step.

    ONE HOME for both propagators, which match sinks in two separate loops.
    """
    key = (edge["src"], edge["dst"])
    uses = call_site_attr_carriers(edge.get("meta"))
    if uses:
        carriers[key] = uses
    site_lines.setdefault(key, []).extend(
        ln for ln in _edge_call_sites(dict(edge))
        if ln not in site_lines.get(key, [])
    )


def _named_carriers(uses: tuple[Optional[str], ...]) -> tuple[str, ...]:
    """The ``sink_carriers`` a finding reports: every carried use, sorted."""
    return tuple(sorted({u for u in uses if u is not None}))


def _seeds_at_caller(entry: TaintEntry) -> bool:
    """Whether this entry's BFS seeds at the CALL SITE rather than the callee.

    Only :class:`TaintSource` carries ``start_at``; a sink has no seed of its
    own, so it always answers True.
    """
    return not isinstance(entry, TaintSource) or entry.start_at == "caller"


def _withheld_sanitizer_callers(
    edges: list[dict[str, Any]],
    sanitizers: list["TaintSanitizer"],
) -> "tuple[list[TaintSanitizer], dict[str, dict[str, list[TaintSanitizer]]]]":
    """Split out the COMMUNITY sanitizers, and index where they are called.

    ADR-0061 ruling 2 (WI-dikit): a row from a community file may add a
    finding but never remove one. A sanitizer only ever removes, so a
    community one is not a barrier: the walks are handed the VOUCHED
    sanitizers alone, and a flow whose route crosses a community one is
    reported. The index built here -- by the same registrar the barrier uses,
    so the two cannot disagree about what counts as calling a sanitizer -- is
    what lets :func:`_name_withheld` say which community sanitizer each such
    flow crossed.

    Returns ``(vouched, withheld_callers)``.
    """
    vouched = [s for s in sanitizers if not s.community]
    withheld = [s for s in sanitizers if s.community]
    callers: dict[str, dict[str, list[TaintSanitizer]]] = defaultdict(dict)
    if withheld:
        _register_sanitizer_callers(
            edges, _build_sanitizer_index_multi(withheld), callers,
        )
    return vouched, callers


def _name_withheld(
    findings: list[TaintFlowFinding],
    withheld_callers: "Mapping[str, Mapping[str, list[TaintSanitizer]]]",
) -> list[TaintFlowFinding]:
    """Stamp each reported flow with the community sanitizers its route crosses.

    Read against THE ROUTE REPORTED, as :func:`_attribute_sanitizers` reads
    barriers: naming a sanitizer the reported route never crossed would say
    something the analysis did not establish. A node counts when it calls a
    community sanitizer for THIS flow's label, which is exactly the test that
    would have made it a barrier had the sanitizer been vouched for.
    """
    if not withheld_callers:
        return findings
    out: list[TaintFlowFinding] = []
    for finding in findings:
        names: list[str] = []
        for node in finding.path:
            for san in withheld_callers.get(node, {}).get(finding.taint_label, ()):
                if san.qualified_name not in names:
                    names.append(san.qualified_name)
        out.append(
            replace(finding, withheld_sanitizers=tuple(names)) if names else finding
        )
    return out


#: One return statement as ``ddg_build.ReturnStatement`` records it:
#: ``(start_line, end_line, identifiers per result position)``, with every
#: name token per result position as a fourth member where recorded
#: (:func:`_span_names`; WI-kikar).
ReturnSpan = Union[
    tuple[int, int, tuple[frozenset[str], ...]],
    tuple[int, int, tuple[frozenset[str], ...], tuple[frozenset[str], ...]],
]


def _span_names(span: ReturnSpan) -> tuple[frozenset[str], ...]:
    """Every name token per result position of *span*, else its identifiers.

    ``ddg_build.ReturnStatement.names`` carries field and property names the
    identifiers lack (Go's ``os.Getenv`` is ``identifier`` + ``field_identifier``);
    a bare three-member span, as the lift's own unit tests build, has only the
    identifiers, which place a Python or Rust callee all the same.
    """
    names = getattr(span, "names", None)
    return cast(tuple[frozenset[str], ...], names) if names else span[2]

#: Which of a callee's RESULT POSITIONS carry the value, as ``(arity,
#: positions)``; ``None`` when that is not known, which seeds every variable
#: the call defines (INV-komoj).
Received = Optional[tuple[int, frozenset[int]]]

#: ``(function, source call lines, return lines, barrier lines, taint label,
#: received) -> (variable, line) | None``: the variable a source call defines
#: (restricted to the received positions) that reaches one of the return lines
#: without passing a barrier, and the line it reached. The DDG arm answers with
#: the §3a walk; the structural arm has no answer and passes ``None``.
ReachesReturn = Callable[
    [str, list[int], list[int], list[int], str, Received],
    Optional[tuple[str, int]],
]

#: ``(function, source call lines, barrier lines, taint label, received) ->
#: sites``: every exposed definition (:class:`WithheldSite`) the §3a walk visits
#: from those lines when it runs to exhaustion, i.e. where the value was written
#: into memory a name the walk does not follow may reach (WI-zaboh).
ExposedOnRoute = Callable[
    [str, list[int], list[int], str, Received],
    "tuple[WithheldSite, ...]",
]


class TentativeLift(NamedTuple):
    """Why a lifted source entry is TENTATIVE (WI-zaboh).

    ``function`` returns the value only if a name the walk does not follow
    holds it: the walk did not reach a return, but it relied on ``site``, a
    definition another name may reach (ADR-0017 §7b). Flows that descend from
    such an entry are withheld, never reported (:func:`propagate_taint_ddg`).
    """

    function: str
    site: "WithheldSite"


#: One source call site the propagators seed at, with the functions its value
#: came back through on the way and the result positions it arrived in
#: (INV-komoj). ``()`` / ``None`` for a direct read.
SourceEntry = tuple[str, str, "TaintSource", tuple[str, ...], Received]


def _alias_group(
    names: AbstractSet[str],
    statements: Iterable[tuple[int, tuple[str, ...], tuple[str, ...]]],
    calls_on: Callable[[int], bool],
) -> frozenset[str]:
    """*names* and every name a call-free statement connects them to (WI-zaboh).

    The walk follows names; the names that may hold the SAME object as an
    exposed variable are the ones it was copied from or into without a call
    in between: ``t = s``, ``t := obj.items``, ``p := &buf``, ``u = t``.
    Connected components over every call-free statement of the function,
    flow-insensitively, so ``t = s`` anywhere joins ``t`` and ``s``. A call
    may return its argument (``t := f(s)``), and that is not followed: the
    group is the syntax's own evidence of a shared object, not a proof that
    no other name has one.
    """
    group = set(names)
    edges: list[set[str]] = [
        set(defines) | set(uses) for line, defines, uses in statements
        if defines and uses and not calls_on(line)
    ]
    grown = True
    while grown:
        grown = False
        for linked in edges:
            if linked & group and not linked <= group:
                group |= linked
                grown = True
    return frozenset(group)


def _lift_returned_sources(
    source_callers: Sequence[tuple[str, str, "TaintSource"]],
    edges: Sequence[dict[str, Any]],
    return_spans: Mapping[str, Sequence[ReturnSpan]],
    *,
    io_names: AbstractSet[str],
    sanitizer_lines: Mapping[tuple[str, str], Sequence[int]],
    reaches_return: Optional[ReachesReturn],
    exposed_on_route: Optional[ExposedOnRoute] = None,
    tentative: Optional[dict[int, TentativeLift]] = None,
    alias_names: Optional[Callable[[str, AbstractSet[str]], AbstractSet[str]]] = None,
) -> list[SourceEntry]:
    """Lift a source a function RETURNS into a source call site in its callers.

    Both propagators seed a call-graph BFS at the function that reads a
    source and look FORWARD, so without the lift a sink in a CALLER of that
    function would be unreachable: ``def get(): return os.getenv("K")`` with
    ``send(get())`` would read ``confirmed_with_caveats`` while the same flow
    written inline reads ``violated`` (INV-komoj).

    THE LIFT. When function F's return statement carries the value a source
    call in F defines, each call G makes to F is the point where that value
    enters G -- which is exactly what a source call site is. So ``(G, F,
    source)`` is appended to the propagators' source call sites, and from
    there the existing forward BFS, the §3a walk in G (seeded on what G's call
    to F defines), the sanitizer barrier and the INV-karud collapse decide the
    flow as they decide a direct read. Nothing downstream knows the entry was
    lifted except ``source_returned_by``, which says so on the finding. G may
    itself return the value; the lift repeats from G.

    "F'S RETURN CARRIES THE VALUE" is asked two ways, and only positively:

    * the source call sits INSIDE a return statement (``return
      os.getenv("K")``) -- this needs no reaching-def data, so the structural
      arm can ask it too, and it covers a helper that defines nothing and so
      has no DDG edge at all; or
    * the ADR-0017 §3a walk over F, with F's return lines as its targets,
      returns ``True`` -- the same walk, with the same INV-fumod inheritance
      rule, that decides whether a value reaches a sink argument.

    WHICH RESULT CARRIES IT. A multi-value return hands the caller one
    variable per position (``name, err := get()``), and seeding the caller on
    all of them taints ``err`` -- after which every Go caller that propagates
    the helper's error "returns the value", and the lift climbs every error
    chain above a source. So the entry records the positions the value occupied in
    the return statement the walk reached (``Received``), and the caller is
    seeded on the variables its call defines at exactly those positions. A
    tail call (``return get()``) passes the positions through. A call written
    directly in a result list (``return os.Getenv("K"), nil``, ``return
    get(), nil``) occupies the position whose name tokens include the callee's
    short name (``ddg_build.ReturnStatement.names``; WI-kikar), so
    ``_, err := get()`` does not seed ``err``. Anything the position rule
    cannot read (arity mismatch, a value nowhere in the result list) falls
    back to every variable.

    An ``escaped`` walk (``None``) lifts nothing. That is the false-all-clear
    direction left open, and it is left open deliberately: lifting on
    ignorance would seed every caller of every function a source value merely
    passed through.

    EXCEPT THROUGH AN ALIAS (WI-zaboh). A walk that reached no return but
    relied on an exposed definition (``exposed_on_route``: the value was
    written into memory another name may reach, ``t = s; t[0] = secret;
    return s``) lifts TENTATIVELY, only through a return that names a variable
    of the exposed one's alias group (``alias_names``), at those positions.
    The entry's index goes into ``tentative``, and a lift from it is tentative
    too; :func:`propagate_taint_ddg` withholds every flow that descends from
    one. That is the middle course between its two alternatives: reporting
    those flows can produce a false verdict, and withholding every confirming
    verdict on the label withholds many claims these flows never touch
    (history: WI-buzup).

    WHAT IS NOT A RETURN OF THE VALUE, each the existing rule restated:

    * A return statement that also calls an I/O primitive other than the
      source being lifted (``return os.path.exists(os.getenv("P"))``): the
      result comes from the far side of a boundary, which is INV-fumod's rule
      for a definition, and the walk would not let a definition there inherit
      the value either.
    * A return statement that calls a sanitizer for the label, and a walk
      route through one: the value that comes back carries the sanitizer's
      output label, not this one (the barrier lines are the walk's own).
    * A source whose catalogue entry says its RETURN is not its value
      (``return_tainted: false``), and a callee-seeded source (``start_at:
      callee``), which names an entry point rather than a value.
    * A ``return`` inside a nested callable: the spans come from
      ``ddg_build.return_statement_spans``, which stops at every scope.

    WHO RECEIVES THE RETURN: only a caller whose edge is an invocation
    (:func:`_returns_to_caller`). The forward BFS also walks a framework
    dispatch, a callback registration and a protocol call, because each hands
    the callee data the caller controls -- but none hands the callee's RETURN
    back to the edge's source. ``p.set_defaults(wrap_func=mod.run)`` is a
    ``dispatches_to`` edge, and lifting across it would make the registering
    function -- which receives nothing -- a source for every ``run`` the
    dispatch bound.

    LIMITS, the BFS's own. There is no depth bound -- the forward BFS has
    none -- and recursion terminates on a visited set: each ``(caller,
    callee, source)`` is lifted once, by the shortest chain.
    """
    entries: list[SourceEntry] = [
        (caller, callee, src, (), None) for caller, callee, src in source_callers
    ]
    if not return_spans:
        return entries

    call_lines: dict[tuple[str, str], list[int]] = defaultdict(list)
    callers_of: dict[str, set[str]] = defaultdict(set)
    io_at: dict[tuple[str, int], set[str]] = defaultdict(set)
    for edge in edges:
        if not _is_taint_call_edge(edge):
            continue
        src_id, dst_id = edge.get("src", ""), edge.get("dst", "")
        sites = _edge_call_sites(edge)
        call_lines[(src_id, dst_id)].extend(sites)
        if _returns_to_caller(edge):
            callers_of[dst_id].add(src_id)
        key = _catalogue_key_for_edge(edge)
        if key is not None and key in io_names:
            for site in sites:
                io_at[(src_id, site)].add(key)
    # A function's own source reads are I/O primitives too (every source is,
    # bar a project-declared one), and must not block their own return.
    own_sources: dict[str, set[str]] = defaultdict(set)
    for caller, callee, _src in source_callers:
        own_sources[caller].add(_qualified_callee(callee))

    def aliased(
        fn: str, lines: list[int], barriers: list[int], label: str,
        received: Received,
    ) -> tuple["WithheldSite", ...]:
        """The exposed definitions on the value's route through *fn*."""
        if exposed_on_route is None:
            return ()
        return exposed_on_route(fn, lines, barriers, label, received)

    def returns_value(
        fn: str, lines: list[int], label: str, received: Received, callee: str,
    ) -> tuple[bool, Received, Optional["WithheldSite"]]:
        """Whether *fn* returns the value, in which result positions, and
        the exposed definition a TENTATIVE answer rests on (else ``None``)."""
        barriers = sorted(set(sanitizer_lines.get((fn, label), ())))
        open_spans = [
            span for span in return_spans.get(fn, ())
            if not any(
                (io_at.get((fn, line), set()) - own_sources[fn])
                or line in barriers
                for line in range(span[0], span[1] + 1)
            )
        ]
        if not open_spans:
            return False, None, None
        direct = [span for span in open_spans
                  if any(span[0] <= line <= span[1] for line in lines)]
        if direct:
            arities = {len(span[2]) for span in direct}
            if arities == {1}:
                # A tail call returns the callee's results as they are.
                return True, received, None
            if len(arities) != 1:
                return True, None, None
            # WI-kikar: the call itself sits in a result list (``return
            # os.Getenv("K"), nil``); its position is the one that names it.
            short = member_short_name(_extract_callee_name(callee))
            positions = frozenset(
                i for span in direct
                for i, names in enumerate(_span_names(span))
                if short in names
            )
            return True, ((min(arities), positions) if positions else None), None
        if reaches_return is None:
            return False, None, None
        hit = reaches_return(
            fn, lines, sorted({span[0] for span in open_spans}), barriers,
            label, received,
        )
        if hit is None:
            # WI-zaboh: the walk follows names, not objects. When it relied on
            # a definition another name may reach (``t = s; t[0] = secret;
            # return s``), not reaching a return is not evidence the value is
            # not returned. The lift is TENTATIVE, and only into a return that
            # names a variable of the exposed one's alias group
            # (:func:`_alias_group`): ``return err`` beside ``m[k] = secret``
            # shares no name with ``m``.
            sites = aliased(fn, lines, barriers, label, received)
            names = {site.variable for site in sites}
            if alias_names is not None and names:
                names = set(alias_names(fn, names))
            held_by = [
                (span, frozenset(
                    i for i, held in enumerate(span[2]) if held & names
                ))
                for span in open_spans
            ]
            carrying = [(span, at) for span, at in held_by if at]
            if not carrying:
                return False, None, None
            arities = {len(span[2]) for span, _at in carrying}
            if len(arities) != 1 or min(arities) < 2:
                return True, None, sites[0]
            positions = frozenset(i for _span, at in carrying for i in at)
            return True, (min(arities), positions), sites[0]
        var, line = hit
        reached = [span for span in open_spans if span[0] == line]
        arities = {len(span[2]) for span in reached}
        if len(arities) != 1 or min(arities) < 2:
            return True, None, None
        # The variable that decided the walk, and every name the value was
        # written INTO on its way (WI-zaboh: ``a.key = k; return a, k`` returns
        # it at ``a``'s position as well as ``k``'s, and a caller that keeps
        # only ``a`` receives it). Not every heir: ``v, err := f(secret)``
        # makes ``err`` an heir too, and seeding it climbs the error chain
        # WI-kikar keeps the lift off.
        names = {var} | {
            site.variable for site in aliased(fn, lines, barriers, label, received)
        }
        positions = frozenset(
            i for span in reached for i, held in enumerate(span[2])
            if held & names
        )
        return True, ((min(arities), positions) if positions else None), None

    tentative_of: dict[int, TentativeLift] = (
        tentative if tentative is not None else {}
    )
    # A definite and a tentative lift of one (caller, callee, source) are
    # different facts, so each is made once: a definite route found after a
    # tentative one still lifts.
    seen: set[tuple[str, str, int, bool]] = set()
    queue: deque[int] = deque(
        index for index, entry in enumerate(entries)
        if _seeds_at_caller(entry[2]) and entry[2].return_tainted
    )
    while queue:
        index = queue.popleft()
        fn, callee, src, chain, received = entries[index]
        lines = sorted(set(call_lines.get((fn, callee), ())))
        if not lines:
            continue
        returned, positions, exposed_site = returns_value(
            fn, lines, src.taint_label, received, callee,
        )
        if not returned:
            continue
        # A lift from a tentative entry is tentative, on the first helper's
        # word: that is where the value's route left what the walk follows.
        why = tentative_of.get(index) or (
            TentativeLift(fn, exposed_site) if exposed_site is not None else None
        )
        lifted_chain = tuple(sorted(set(chain) | {fn}))
        for caller in sorted(callers_of.get(fn, ())):
            visit = (caller, fn, id(src), why is not None)
            if visit in seen:
                continue
            seen.add(visit)
            entries.append((caller, fn, src, lifted_chain, positions))
            if why is not None:
                tentative_of[len(entries) - 1] = why
            queue.append(len(entries) - 1)
    return entries


def _received_seeds(
    fn: str,
    lines: Sequence[int],
    received: Received,
    defines_at: Mapping[tuple[str, int], Sequence[tuple[str, ...]]],
    positions_at: Mapping[
        tuple[str, int], Sequence[tuple[Optional[str], ...]]
    ] | None = None,
) -> Optional[frozenset[str]]:
    """The variables *fn*'s call binds at the RECEIVED result positions.

    ``None`` -- seed every variable, the walk's default -- unless some call
    line holds a statement whose left-hand side has exactly ``arity`` slots,
    in order: the extractor's positional targets where it reported them
    (``positions_at``, WI-sitaf), else the statement's ``defines``
    (``stmt_defuse`` keeps the left-hand side's order). See
    :func:`_lift_returned_sources`, "WHICH RESULT CARRIES IT".

    An EMPTY set is a positive answer, not an unknown one: every matching
    statement received the value into a slot that binds nothing (Go's
    ``_, err := get()``), so the value went nowhere, and the walk reads it so.
    """
    if received is None:
        return None
    arity, positions = received
    seeds: set[str] = set()
    every_line_matched = bool(lines)
    for line in lines:
        slots: Sequence[tuple[Optional[str], ...]] = (
            (positions_at or {}).get((fn, line))
            or defines_at.get((fn, line), ())
        )
        line_matched = False
        for lhs in slots:
            if len(lhs) == arity:
                line_matched = True
                seeds.update(
                    name for i in positions if (name := lhs[i]) is not None
                )
        every_line_matched = every_line_matched and line_matched
    if seeds:
        return frozenset(seeds)
    # Discarded only when EVERY call line was read: a line the position rule
    # could not read (``use(get())``) may still carry the value, and an empty
    # answer would let the walk skip it.
    return frozenset() if every_line_matched else None


def _returns_to_caller(edge: dict[str, Any]) -> bool:
    """Does the edge's source RECEIVE the value its destination returns?

    An invocation does: a member of the call family (``calls``,
    ``instantiates``). A ``dispatches_to`` edge, a ``module_attr_ref`` and a
    callback ``references`` are in :data:`TAINT_CALL_EDGE_TYPES` for the
    ARGUMENT direction -- the framework hands the handler data -- and return
    nothing to the registrant. A protocol call (``meta.protocol``: HTTP, gRPC,
    GraphQL) does return the handler's response, but over the wire: the
    client's read of it is a ``net_recv`` source of its own, so lifting the
    server's return as well would report one crossing twice.
    """
    if edge.get("type", "") not in call_family_edge_types():
        return False
    return not (edge.get("meta") or {}).get("protocol")


def _adjacency_past_the_returning_call(
    forward_adj: dict[str, set[str]],
    caller: str,
    callee: str,
    returned_by: tuple[str, ...],
    call_lines: Mapping[tuple[str, str], Sequence[int]],
) -> Mapping[str, AbstractSet[str]]:
    """The call graph a LIFTED source's BFS walks: minus the call it came out of.

    INV-komoj, and :func:`_source_and_sink_are_one_call`'s argument pointed at
    the lift: a value a call RETURNS cannot be an argument to that same call.
    A lifted entry seeds at the caller G of the function F that returned the
    value, and G's edge to F leads only to F's own sinks -- which F's own
    entry already reports, from the read itself. Walking it again would
    restate each of them under G, a second situation row for no new fact.

    The same positive evidence that gate requires: EXACTLY ONE call line. Two
    calls from G to F can hand the first call's result to the second, so the
    edge stays. The graph is overlaid, not copied -- one lifted entry per
    caller would otherwise copy the whole adjacency each time.
    """
    if not returned_by or len(set(call_lines.get((caller, callee), ()))) != 1:
        return forward_adj
    return ChainMap(
        {caller: set(forward_adj.get(caller, set())) - {callee}}, forward_adj,
    )


def io_primitive_names(catalog: "IoBoundaryCatalog") -> frozenset[str]:
    """Every I/O primitive of one resolved catalogue, as ``module.name``.

    The set INV-fumod's inheritance rule and the return lift both test a
    callee against: one derivation, so the two cannot disagree about what is
    an I/O boundary. verify-claims hands each walk the names of the catalogue
    the run resolved (``commands.io_catalogs._resolve_io_catalogs``: user channel, config,
    claims file, ``--io-primitives``, the community rows unless
    ``--no-default-overlays``), so a user-overlay primitive is a boundary here
    as it is to io-boundaries (WI-tobit).
    """
    return frozenset(
        f"{p.module}.{p.name}" if p.module else p.name
        for p in catalog.primitives
    )


def _io_primitive_names(
    language: str, include_community: bool,
    io_names: frozenset[str] | None = None,
) -> frozenset[str]:
    """``io_names`` when the caller resolved them, else *language*'s shipped
    catalogue's (:func:`io_primitive_names`; no user overlay can reach this
    fallback, which serves a direct caller that resolved no catalogue)."""
    if io_names is not None:
        return io_names
    if not language:
        return frozenset()
    from .io_boundary import load_catalog
    return io_primitive_names(
        load_catalog(language, include_defaults=include_community),
    )


#: WI-sosov. Which parameter of a request handler IS its request, per
#: ``request_ingress`` kind. ``("positional", i)`` names the i-th parameter;
#: ``("typed", T)`` names the parameter whose recorded ``meta.parameters``
#: type is ``T`` (a Go ``http.Handler`` takes ``r *http.Request`` in either
#: position). An Express route is an ``http_route``, contracted by language
#: below (python's by framework, :data:`FRAMEWORK_ROUTE_CONTRACTS`). A kind
#: absent here has NO parameter seed: Flask's ``request`` is a framework
#: global, not a parameter, and it and a servlet's accessors are
#: call-seeded by rows (WI-ritog). SHIPPED, so a seed from it has the
#: standing of a builtin
#: row: it may represent an arrival (ADR-0049 ruling 3). Re-evaluation
#: trigger: a new ``REQUEST_INGRESS_KINDS`` member whose framework hands the
#: request as a parameter, or a user overlay schema for contracts.
REQUEST_PARAMETER_CONTRACTS: Mapping[str, tuple[str, Any]] = {
    "go_handler": ("typed", "*http.Request"),
}

#: The GENERIC ``http_route`` kind, by LANGUAGE. The analyzers file most
#: handlers under it (e.g. Express's ``_GET_save_handler``
#: and Go's ``http.HandleFunc`` target are both ``http_route``, labelled
#: "HTTP GET /save" / "HTTP ANY /save"), so the generic kind carries the
#: language's framework contract: every Express-style framework (Express,
#: Koa, Fastify, Hapi) hands the request carrier first; a Go handler takes
#: ``r *http.Request`` in either position. Python is absent: its frameworks
#: disagree on where the request is, so a python ``http_route`` is contracted
#: by framework instead (:data:`FRAMEWORK_ROUTE_CONTRACTS`).
GENERIC_ROUTE_CONTRACTS: Mapping[str, tuple[str, Any]] = {
    "javascript": ("positional", 0),
    "typescript": ("positional", 0),
    "go": ("typed", "*http.Request"),
}

#: WI-ritog. The generic ``http_route`` contract of a language that has none,
#: keyed by the FRAMEWORK the handler's route concept names
#: (``meta.concepts[].framework``, stamped by the framework YAML that detected
#: it). Python's three common request shapes differ: a Django view takes the
#: request first (``def view(request)``); an ``http.server`` handler method's
#: own instance IS the request (``self.path``, ``self.headers``,
#: ``self.rfile``), its positional 0; a Flask view's request is the
#: ``flask.request`` global, so ``flask`` is absent here and its accessors are
#: caller-seeded by the python-web-and-orm overlay's rows. Seeding ``self``
#: is as coarse as the DDG is: ``self.path`` is a use of ``self``, so every
#: sink an instance use reaches is reported, the same rule Express's ``req``
#: follows. Re-evaluation trigger: a python framework YAML whose route
#: handlers take the request in another seat (a class-based view's
#: ``get(self, request)``) stamping a route concept on the method.
FRAMEWORK_ROUTE_CONTRACTS: Mapping[str, tuple[str, Any]] = {
    "django": ("positional", 0),
    "python-http-server": ("positional", 0),
}

#: The module slot a parameter seed's source names: what the finding reports
#: the value as arriving from, by kind, or by language for the generic kind.
_PARAMETER_SEED_MODULE: Mapping[str, str] = {
    "go_handler": "net/http",
    "javascript": "express",
    "typescript": "express",
    "go": "net/http",
    "django": "django.http",
    "python-http-server": "http.server",
}


def _contracted_framework(meta: Mapping[str, Any]) -> str:
    """The first framework a handler's concepts name that has a route contract.

    ``""`` when none does: no concepts (a route marker, an older map), a
    concept with no framework stamp, or a framework whose request is not a
    parameter (Flask).
    """
    for concept in meta.get("concepts") or ():
        if isinstance(concept, Mapping):
            framework = str(concept.get("framework") or "")
            if framework in FRAMEWORK_ROUTE_CONTRACTS:
                return framework
    return ""


@dataclass(frozen=True)
class ParameterSeed:
    """A request handler's request parameter, seeded as a source (WI-sosov).

    ``handler`` is the symbol id of the function whose parameter is seeded,
    ``parameter`` the name the contract picked, ``line`` the function's own
    line -- where the DDG defines the parameter (``cfg.solve_reaching_defs``
    entry definitions) -- and ``source`` the ``untrusted_input`` record the
    finding carries. ``represents`` is the ``request_ingress`` entry the seed
    stands for: the handler itself (Express mints the handler as the entry)
    or the route MARKER that ``dispatches_to`` it (Go's ``http.HandleFunc``
    registers ``save`` under an ``ANY /save`` marker at the registration
    line, and the disclosure names the marker).
    """

    handler: str
    parameter: str
    line: int
    source: TaintSource
    represents: str = ""

    def __post_init__(self) -> None:
        if not self.represents:
            object.__setattr__(self, "represents", self.handler)


def _symbol_start_line(symbol_id: str) -> int:
    """The first line of ``lang:path:start-end:name:kind``.

    The span is the token after the path slot, and the path may hold a colon
    (ADR-0036 D1a), so the span is found past :func:`ir.symbol_path_slot`'s
    answer and not as the third colon-separated token: that token of
    ``javascript:routes/v1:beta/index.js:60-64:list:function`` is
    ``beta/index.js``.
    """
    after_path = len(symbol_id.split(":", 1)[0]) + len(symbol_path_slot(symbol_id)) + 2
    return int(symbol_id[after_path:].split("-", 1)[0])


def parameter_seeds(
    request_ingress: Sequence[Mapping[str, Any]],
    ddg_params: Mapping[str, Sequence[str]],
    ddg_edges: Sequence[Any],
    node_meta: Mapping[str, Mapping[str, Any]],
    language: str,
    edges: Sequence[Mapping[str, Any]] = (),
) -> list[ParameterSeed]:
    """The parameter seeds of *language*'s request handlers (WI-sosov).

    One per ``request_ingress`` entry whose kind has a contract
    (:data:`REQUEST_PARAMETER_CONTRACTS`, or :data:`GENERIC_ROUTE_CONTRACTS`
    by language for the generic ``http_route``, or for a language with none
    :data:`FRAMEWORK_ROUTE_CONTRACTS` by the framework of the entry's route
    concept in *node_meta*), whose handler the DDG walked
    (``ddg_params``, recorded for every walked function), whose contract picks
    a parameter the handler has, and whose parameter has a USE reached from
    its entry definition -- a ``DdgEdge`` for ``(handler, parameter)`` whose
    ``def_line`` is the handler's own line. No use, no seed: a handler that
    never touches ``req`` stays clean AND listed in the disclosure. A
    parameter reassigned before any read has no such edge either, which is
    right: the request value is gone.

    The handler is the entry itself when the entry is a function the DDG
    walked (Express mints ``_GET_save_handler`` as the entry); when it is a
    route MARKER with no parameters (Go's ``http.HandleFunc("/save", save)``
    files an ``ANY /save`` marker at the registration line), the handler is
    what the marker ``dispatches_to`` in *edges*, one hop, and the seed
    ``represents`` the marker, which is the name the disclosure carries.

    The seed carries no call edge. ``propagate_taint_ddg`` walks it from the
    handler's line with the parameter as the seeded variable, in the DDG arm
    only; the structural arm takes none, because a symbol-level seed at a
    handler would taint everything the handler reaches (WI-sosov). ``represented_ingress_callers`` counts the handler as a
    represented arrival.
    """
    defined_params = {
        (edge.symbol_id, edge.variable, edge.def_line) for edge in ddg_edges
    }
    dispatch_targets: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge.get("type") == "dispatches_to":
            dispatch_targets[str(edge.get("src") or "")].append(str(edge.get("dst") or ""))
    prefix = f"{language}:"
    seeds: list[ParameterSeed] = []
    for entry in request_ingress:
        entry_sym = str(entry.get("symbol_id") or "")
        kind = str(entry.get("kind") or "")
        if kind == "http_route":
            contract = GENERIC_ROUTE_CONTRACTS.get(language)
            module_slot = _PARAMETER_SEED_MODULE.get(language, "")
            if contract is None:
                framework = _contracted_framework(node_meta.get(entry_sym) or {})
                contract = FRAMEWORK_ROUTE_CONTRACTS.get(framework)
                module_slot = _PARAMETER_SEED_MODULE.get(framework, "")
        else:
            contract = REQUEST_PARAMETER_CONTRACTS.get(kind)
            module_slot = _PARAMETER_SEED_MODULE.get(kind, "")
        if contract is None or not entry_sym.startswith(prefix):
            continue
        # The entry itself when the DDG walked it as a function; else what a
        # marker dispatches to, one hop, IN THE MARKER'S OWN FILE. A marker
        # can dispatch_to a same-named function in another file by a
        # bare-name pick (a ``GET /users`` marker -> another file's
        # ``list(ids)``), and positional 0 would then seed ``ids``
        # as the request and represent a handler whose real flows are never
        # followed.
        # The path slot may hold a colon (ADR-0036 D1a): one parser reads it.
        entry_path = symbol_path_slot(entry_sym)
        candidates = [entry_sym] if ddg_params.get(entry_sym) else [
            target for target in dispatch_targets.get(entry_sym, ())
            if ddg_params.get(target) and symbol_path_slot(target) == entry_path
        ]
        for handler in candidates:
            params = ddg_params[handler]
            how, what = contract
            if how == "positional":
                index = int(what)
                if language in ("javascript", "typescript") and len(params) == 4:
                    # Express error middleware is ``(err, req, res, next)``,
                    # by arity: the request is second.
                    index = 1
                if index >= len(params):
                    continue  # pragma: no cover - a contract naming a parameter the handler lacks
                parameter = params[index]
            else:
                typed = [
                    str(p.get("name"))
                    for p in ((node_meta.get(handler) or {}).get("parameters") or [])
                    if p.get("type") == what
                ]
                if not typed or typed[0] not in params:
                    continue
                parameter = typed[0]
            line = _symbol_start_line(handler)
            if (handler, parameter, line) not in defined_params:
                continue
            seeds.append(ParameterSeed(
                handler=handler, parameter=parameter, line=line,
                source=TaintSource(
                    taint_label=AUTO_SOURCE_LABEL_MAP["net_recv"],
                    module=module_slot,
                    name=parameter,
                    kind=KIND_ATTRIBUTE,
                    source_boundary="net_recv",
                ),
                represents=entry_sym,
            ))
            break
    return seeds


def represented_ingress_callers(
    edges: Sequence[dict[str, Any]],
    sources: Sequence[TaintSource],
    ambiguous_names: frozenset[str],
    language: str,
    parameter_seeds: Sequence[ParameterSeed] = (),
) -> set[str]:
    """The handlers whose request ARRIVAL a vouched source represents (WI-ritog).

    verify-claims' unseeded-ingress disclosure (WI-fuzik) names every
    request-handler entrypoint, because nothing seeded a request carrier.
    ADR-0049 ruling 3 removes a handler from it only against a REPRESENTED
    crossing: here, a matched ``untrusted_input`` source (the label
    ``net_recv`` derives) whose CALLER is the handler -- the servlet that calls
    ``req.getParameter`` once a row names that accessor. The match is made
    by :func:`find_source_callers` on the SAME edges and sources the
    propagator walks, so the disclosure cannot disagree with the walk.

    A community row never counts (ADR-0061 ruling 2: it may add a finding,
    never make a verdict cleaner), so a handler represented only by the
    shipped servlet overlay stays named until a builtin or user-vouched row
    matches it. Per handler, never per framework: a servlet reading an
    accessor no row lists stays named.

    WI-sosov: a handler whose request PARAMETER was seeded
    (:func:`parameter_seeds`, a shipped contract, so builtin) is represented
    the same way -- the seed exists only where the parameter is used.
    """
    ingress_label = AUTO_SOURCE_LABEL_MAP["net_recv"]
    return {
        caller
        for caller, _callee, source in find_source_callers(
            edges, sources, ambiguous_names, language,
        )
        if source.taint_label == ingress_label and not source.community
    } | {seed.represents for seed in parameter_seeds}


def propagate_taint_structural(
    edges: list[dict[str, Any]],
    sources: list[TaintSource],
    sinks: list[TaintSink],
    sanitizers: list[TaintSanitizer],
    ambiguous_names: frozenset[str] = frozenset(),
    language: str = "",
    return_spans: Mapping[str, Sequence[ReturnSpan]] | None = None,
    include_community: bool = True,
    io_names: frozenset[str] | None = None,
) -> list[TaintFlowFinding]:
    """Structural taint-flow propagation via call-graph BFS.

    Two-phase BFS per ADR-0017 §3b:
    1. For each taint source, compute the set of nodes reachable from the
       source's caller without passing through any sanitizer for that
       taint label.
    2. Check if any taint sink is in the reachable set.

    This is an overapproximation: it cannot distinguish between different
    variables in the same function. Findings are labeled as approximate.

    Args:
        edges: List of edge dicts with "src", "dst", "type" keys.
        sources: Taint source definitions.
        sinks: Taint sink definitions.
        sanitizers: Taint sanitizer definitions.
        ambiguous_names: Short names the catalog flags as ambiguous (e.g.
            ``replace`` / ``write`` / ``get``); a bare ambiguous callee with
            no usable module hint is not matched to a source/sink (WI-razol).
        return_spans: Each function's own return-statement line spans
            (``ddg_build.RepoDdg.return_spans``). With them a source called
            ON a return statement is lifted into the function's callers
            (:func:`_lift_returned_sources`); without reaching-def data this
            arm cannot see a value returned through a local.
        include_community: Whether community I/O rows count as I/O primitives
            for the lift's INV-fumod test, as on the DDG arm, when
            ``io_names`` is not given.
        io_names: The I/O primitive names of the catalogue the run resolved
            (:func:`io_primitive_names`), the set the lift tests a callee
            against; ``None`` loads the shipped catalogue (WI-tobit).

    Returns:
        List of TaintFlowFinding for each source→sink violation.
    """
    if not edges or not sources or not sinks:
        return []

    forward_adj, reverse_adj = _build_adjacency(edges)

    # Index: callee name → sink/sanitizer (list per name); sources are indexed
    # inside find_source_callers. Index by qualified name, catalog name, AND
    # short method name (last component after dots) to match unresolved edges
    # that only have the bare method name (e.g., "decrypt" for "Fernet.decrypt").
    sink_by_callee = _build_callee_index(sinks)
    # ADR-0061 ruling 2 (WI-dikit): only a VOUCHED sanitizer is a barrier.
    sanitizers, withheld_callers = _withheld_sanitizer_callers(edges, sanitizers)
    sanitizer_by_callee = _build_sanitizer_index_multi(sanitizers)

    # Step 1: Find source call sites — which symbol IDs call taint sources?
    # A "source caller" is a node that has an outgoing call edge to a source.
    # _lookup_named_entry honors the edge's module hint and ambiguous_names so
    # a bare ambiguous callee (str.replace, dict.get) is not falsely matched
    # (WI-razol). (caller_symbol_id, source_callee_symbol_id, TaintSource)
    source_callers = find_source_callers(edges, sources, ambiguous_names, language)

    # Step 2: Find sink call sites — which symbol IDs call taint sinks?
    sink_callers: dict[str, list[tuple[str, TaintSink]]] = defaultdict(list)
    # Maps caller_symbol_id → (sink_callee_symbol_id, TaintSink)
    sink_carriers: dict[tuple[str, str], tuple[Optional[str], ...]] = {}
    sink_site_lines: dict[tuple[str, str], list[int]] = {}
    for edge in edges:
        if not _is_taint_call_edge(edge):
            continue
        matched = _row_of(sink_by_callee, edge, ambiguous_names, language)
        if matched and _sink_call_can_carry_taint(edge):
            site = (edge["dst"], matched)
            if site not in sink_callers[edge["src"]]:
                sink_callers[edge["src"]].append(site)
            _note_sink_site(edge, sink_carriers, sink_site_lines)

    # INV-sukoh on the sink side: two of the four shipped parent rows are
    # sinks, so ``sys.stdout.write(x)`` doubles exactly as the env read does.
    # INV-hopib: and a stream written through a sink call is that call's.
    _subsume_sink_sites(
        sink_callers, carriers=sink_carriers, site_lines=sink_site_lines,
    )

    # INV-fumod shape (b): which names a source read, and which can reach what
    # a sink writes. Built here, beside call_lines_by_pair below, because the
    # pairing loop is the only consumer.
    source_name_index, sink_name_index = _name_flow_indexes(edges)

    # (caller, callee) -> every line that call occurs on, for
    # ``_source_and_sink_are_one_call``. The DDG pass already builds this index
    # for the §3a walk; the structural pass has no walk and needs it only for
    # a primitive that is both a source and a sink (INV-lozat), so it is built
    # here rather than hoisted into a shared helper that one caller would use
    # for two unrelated purposes.
    call_lines_by_pair: dict[tuple[str, str], list[int]] = defaultdict(list)
    for edge in edges:
        if not _is_taint_call_edge(edge):
            continue
        sites = _edge_call_sites(edge)
        if sites:
            call_lines_by_pair[
                (edge.get("src", ""), edge.get("dst", ""))
            ].extend(sites)

    # Step 3: Find sanitizer call sites — multi-label-aware so one
    # caller of a barrier function picks up every input_taint label it
    # sanitizes.
    sanitizer_callers: dict[str, dict[str, list[TaintSanitizer]]] = (
        defaultdict(dict)
    )
    sanitizer_lines: dict[tuple[str, str], list[int]] = {}
    _register_sanitizer_callers(
        edges, sanitizer_by_callee, sanitizer_callers,
        sanitizer_lines=sanitizer_lines,
    )

    # INV-komoj: a source a function returns is a source in its callers. No
    # walk on this arm, so only a source called ON a return statement lifts.
    source_entries = _lift_returned_sources(
        source_callers, edges, return_spans or {},
        io_names=(
            _io_primitive_names(language, include_community, io_names)
            if return_spans else frozenset()
        ),
        sanitizer_lines=sanitizer_lines, reaches_return=None,
    )

    # Step 4: For each source, BFS forward to find reachable sinks
    # without passing through sanitizers.
    findings: list[TaintFlowFinding] = []

    for caller_id, source_callee_id, taint_source, returned_by, _received in (
        source_entries
    ):
        taint_label = taint_source.taint_label

        # Choose BFS seed by source's start_at field. "caller" (default):
        # BFS from the call site of the source function. "callee" seeds at the source callee itself — used by
        # synthetic entry-point sources (CLI handlers declared in
        # project-local catalogs) so the reachable set is exactly the
        # downstream of that one entry point, not everything reachable
        # from the dispatcher.
        seed_id = (
            source_callee_id
            if taint_source.start_at == "callee"
            else caller_id
        )

        # Phase 1: forward reachability, split by whether a sanitizer
        # intervened. See _reachability_past_sanitizers for why the sanitized
        # side is retained rather than pruned into silence.
        (
            reachable, parent, sanitized_reachable, sanitized_parent,
            barrier_sanitizers,
        ) = _reachability_past_sanitizers(
            seed_id, taint_label,
            _adjacency_past_the_returning_call(
                forward_adj, caller_id, source_callee_id, returned_by,
                call_lines_by_pair,
            ),
            sanitizer_callers,
        )

        # Phase 2: Check if any sink caller or sink callee is reachable
        for sink_node, sink_callee_id, taint_sink in _iter_sink_sites(
            sink_callers,
        ):
            # INV-lozat: one call is not a source->sink pair with itself.
            if _source_and_sink_are_one_call(
                caller_id, sink_node, source_callee_id, sink_callee_id,
                call_lines_by_pair,
            ):
                continue
            # INV-fumod shape (b): the name this source read cannot reach what
            # this sink writes, so the pair is false rather than unproven.
            if not _source_names_can_reach_sink(
                source_name_index.get((caller_id, source_callee_id)),
                sink_name_index.get((sink_node, sink_callee_id)),
            ):
                continue
            if sink_node in reachable:
                is_sanitized = False
                path = _reconstruct_path(parent, seed_id, sink_node)
            elif sink_node in sanitized_reachable:
                is_sanitized = True
                path = _reconstruct_path(
                    {**parent, **sanitized_parent}, seed_id, sink_node,
                )
            else:
                continue
            sanitized_by, sanitized_by_user = _attribute_sanitizers(
                path, barrier_sanitizers,
            ) if is_sanitized else ((), ())
            findings.append(TaintFlowFinding(
                taint_label=taint_label,
                source_symbol=seed_id,
                source_primitive=taint_source.name,
                source_module=taint_source.module,
                source_boundary=taint_source.source_boundary,
                sink_symbol=sink_callee_id,
                sink_primitive=taint_sink.name,
                sink_module=taint_sink.module,
                sink_zone=taint_sink.zone,
                        # WI-bulag: carried, never recomputed at the walk.
                        resource_naming_only=taint_sink.resource_naming_only,
                        trusted_sink=taint_sink.trusted,
                # INV-kakad: the SITE is the (caller, callee) pair. Recording
                # the caller alone under-counts a function that calls four
                # different sinks; recording the callee alone under-counts one
                # sink reached from two callers. Both shapes are live.
                sink_call_sites=((sink_node, sink_callee_id),),
                sink_carriers=_named_carriers(
                    sink_carriers.get((sink_node, sink_callee_id), ()),
                ),
                sanitized=is_sanitized,
                sanitized_by=sanitized_by,
                sanitized_by_user_supplied=sanitized_by_user,
                confidence="approximate",
                analysis_method="structural",
                source_returned_by=returned_by,
                # INV-zidur. This is the STRUCTURAL propagator: it is selected
                # when the repo produced no DDG edges at all, so no walk was
                # possible for any flow here. Stamped rather than left blank
                # because "" is reserved for a finding deserialized from a map
                # written before the field existed, and conflating "no walk was
                # possible" with "this record predates the question" is the
                # absence-means-two-things shape the field exists to remove.
                walk_verdict=WALK_VERDICT_UNAVAILABLE,
                path=path,
            ))

    # INV-karud: every finding this arm emits is call-reachability-only, so
    # none of them is entitled to a pair claim. Collapsing HERE rather than in
    # the consumer keeps one home for the rule — a second consumer of
    # ``propagate_taint_*`` would otherwise get the raw n x m product back.
    return collapse_unadjudicated_flows(
        _name_withheld(findings, withheld_callers),
    )


class UnfollowedEscape(NamedTuple):
    """A source value the walk saw leave through a construct taint does not follow.

    INV-nohob. ``construct`` is the producer's ``unfollowed_construct`` stamp
    (c.py: ``out_parameter_call``, ``non_local_store``, ``macro_call``,
    ``variadic_call``); ``site_line`` is the call it was reached at, in
    ``source_symbol``, the function the source is read in.
    """

    taint_label: str
    source_symbol: str
    source: str
    site_line: int
    construct: str
    #: WI-zaboh: the variable whose exposed definition the walk relied on when
    #: it did NOT see the value reach ``site_line`` -- another name for it may
    #: (ADR-0017 §7b). Empty when the walk saw the value reach the construct.
    alias: str = ""


def find_unfollowed_escapes(
    ddg_edges: list[DdgEdge],
    call_edges: list[dict[str, Any]],
    sources: list[TaintSource],
    *,
    ambiguous_names: frozenset[str] = frozenset(),
    language: str = "",
    stmt_defuse: dict[
        str, list[tuple[int, tuple[str, ...], tuple[str, ...]]]
    ] | None = None,
    include_community: bool = True,
    function_summaries: dict[str, "FunctionSummary"] | None = None,
    store_lines: Mapping[str, Sequence[int]] | None = None,
    exposure: "Mapping[str, DefinitionExposure] | None" = None,
    io_names: frozenset[str] | None = None,
) -> list[UnfollowedEscape]:
    """Every source value the §3a walk sees reach a call site an analyzer
    stamped ``unfollowed_construct`` (INV-nohob).

    WHY A SEPARATE PASS. :func:`propagate_taint_ddg` asks whether a source
    reaches a SINK, and a flow it cannot construct leaves no finding at all.
    When the value leaves through a construct neither the walk nor the call
    graph follows -- a C function copies its getenv'd password into a global
    through ``set_pass(password, &config)`` and another function sends it --
    the absence of a finding is ignorance, and
    ``verify_claims`` must not read it as a clean answer. This pass runs the
    SAME walk (same indexes, :func:`_walk_indexes`) with the stamped call lines
    of the source's own function as its targets, so "the value reaches the
    construct" means exactly what "the value reaches a sink" means elsewhere.

    ONLY ``True`` COUNTS. A walk that escapes for an unrelated reason is a
    pre-existing gap with its own disclosure, and pooling it here would
    withhold every verdict in a function with any stamped call. The one
    exception is an alias (WI-zaboh): a walk that relied on an exposed
    definition (``exposure``) records an escape at each stamped site whose
    statement uses a name of that variable's alias group, naming it. A construct
    called ON a source line (``strcpy(g, getenv("K"))``) is reached by
    construction -- the source defines no variable for the walk to seed.

    Per SOURCE SITE, not per flow: the result names where each label's value
    was lost, and the caller withholds every clean verdict on that label.

    ``store_lines`` adds the lines a function ASSIGNS memory it does not own
    (C's ``meta.non_local_store_lines``) as ``non_local_store`` targets: the
    same loss as a copy-family call, with no call to stamp (INV-nohob).
    """
    if not sources:
        return []
    # NO DDG IS NOT NO ANSWER: a construct ON a source line is reached without
    # a walk (``g = getenv("K")`` defines nothing a later use could follow), so
    # a function the walk has no edges for still reports it.
    constructs: dict[str, dict[int, str]] = defaultdict(dict)
    for edge in call_edges:
        kinds = [k for k in call_site_unfollowed_constructs(edge.get("meta")) if k]
        if kinds:
            for line in _edge_call_sites(edge):
                constructs[edge.get("src", "")].setdefault(line, kinds[0])
    for symbol_id, lines in (store_lines or {}).items():
        for line in lines:
            constructs[symbol_id].setdefault(line, "non_local_store")
    if not constructs:
        return []
    ix = _walk_indexes(
        ddg_edges, call_edges, stmt_defuse, language, include_community,
        function_summaries, io_names,
    )
    escapes: list[UnfollowedEscape] = []
    for caller, callee, src in find_source_callers(
        call_edges, sources, ambiguous_names, language,
    ):
        sites = constructs.get(caller)
        if not sites:
            continue
        source_lines = sorted(set(ix.call_lines.get((caller, callee), [])))
        hit = next((line for line in sorted(sites) if line in source_lines), None)
        relied_on: list[WithheldSite] = []
        if hit is None:
            reached: list[tuple[str, int]] = []
            if _ddg_taint_reaches(
                caller, source_lines, sorted(sites), ix.ddg_uses,
                ix.callee_names, ix.summaries,
                defs_at=ix.defs_at, inherits=ix.inherits, reached=reached,
                exposure=(exposure or {}).get(caller),
                relied_on=relied_on,
            ) is True:
                hit = reached[0][1]
        if hit is not None:
            escapes.append(UnfollowedEscape(
                src.taint_label, caller, _qualify(src.module, src.name),
                hit, sites[hit],
            ))
        elif relied_on:
            # WI-zaboh. The walk did not see the value reach a construct, but
            # it relied on a definition another name may reach (``t = box;
            # t[0] = getenv(..); set_pass(box[0], &g)``), and it does not
            # follow that name. A construct whose statement uses a name of
            # that variable's alias group (:func:`_alias_group`) may receive
            # it: an escape, the same withheld clean verdict the label gets
            # when the walk sees the value arrive.
            rows = (stmt_defuse or {}).get(caller, ())
            calls = {
                line for (fn, line), called in ix.callee_names.items()
                if fn == caller and called
            }
            group = _alias_group(
                {site.variable for site in relied_on}, rows, calls.__contains__,
            )
            used_at: dict[int, set[str]] = defaultdict(set)
            for line, _defines, uses in rows:
                used_at[line].update(uses)
            for line in sorted(sites):
                if used_at[line] & group:
                    escapes.append(UnfollowedEscape(
                        src.taint_label, caller, _qualify(src.module, src.name),
                        line, sites[line], alias=relied_on[0].variable,
                    ))
    return escapes


def _reachability_past_sanitizers(
    seed_id: str,
    taint_label: str,
    forward_adj: Mapping[str, AbstractSet[str]],
    sanitizer_callers: dict[str, dict[str, list["TaintSanitizer"]]],
) -> tuple[
    set[str], dict[str, str | None], set[str], dict[str, str | None],
    dict[str, list["TaintSanitizer"]],
]:
    """Forward reachability, split by whether a sanitizer intervened.

    Returns ``(reachable, parent, sanitized_reachable, sanitized_parent)``.

    WHY BOTH SETS. Pruning the subtree beyond a sanitizer would make a
    protected flow produce exactly the output of a flow that does not exist:
    nothing. A reader could not distinguish "no path from this source to this
    sink" from "a path exists and your ``encrypt()`` call is what makes it
    safe" — and the second is what they need before deleting that call. So a
    protected flow is emitted, labelled ``TaintFlowFinding.sanitized``,
    which is what lets ``verify_claims`` reach
    ``confirmed_safe``.

    UNSANITIZED WINS. ``sanitized_reachable`` excludes everything in
    ``reachable``, so a sink the taint reaches by *any* unprotected route is
    reported unsanitized even when another route encrypts. Labelling that
    ``sanitized`` would be the dangerous direction of wrong.

    ONE IMPLEMENTATION, TWO CALLERS, so the structural and DDG propagators
    cannot drift apart on it. A barrier that means one thing in one pass and another in the other is the
    shape that produces "fixed in Python, still broken in Go" reports.

    THE SEED IS EXEMPT FROM THE BARRIER IN BOTH PASSES, and that exemption has
    a consequence worth naming rather than rediscovering. The seed must stay
    reachable — it is the taint origin, whether ``start_at`` puts it at the
    caller or the callee — and the same exemption means a sanitizer called
    *from* the seed function is never consulted here. So ``plain =
    decrypt(t); safe = encrypt(plain); write(safe)`` in one function reports an
    unsanitized flow about code that visibly sanitizes (WI-fasub).

    THAT IS NOT FIXABLE IN THIS FUNCTION, AND THE REASON IS STRUCTURAL. This
    walk sees a call GRAPH. "handler calls encrypt" and "handler calls write"
    are two edges with no order between them, and the graph is byte-identical
    whichever order the two calls occur in the source — so no amount of work on
    call-graph reachability can distinguish encrypt-then-write from
    write-then-encrypt. Answering it requires statement ordering inside the seed
    function, which is ``stmt_defuse``, and that reaches
    :func:`propagate_taint_ddg` alone. The fix therefore lives at that caller,
    keyed on the sanitizer call lines the registrar records.

    CONSEQUENCE FOR THE STRUCTURAL PASS: it cannot honour same-function
    sanitization at all, for any language, permanently — a scope limit rather
    than a deferral, since :func:`propagate_taint_structural` has no statement
    data to be given. Every language without a def/use extractor is served by
    that pass, which is most of the catalogue. The limit is published in the
    emitted record by ``sanitizer_scope`` (see :mod:`.dataflow_scope`) rather
    than left in this docstring, because a reader of the OUTPUT is the one who
    needs it.
    """
    reachable: set[str] = set()
    barrier_nodes: list[str] = []
    # WHICH sanitizer stopped the taint here, kept from the object already in
    # hand at the barrier test below, so a verdict reporting "a sanitizer
    # protects every route" can name it -- and say whether the analysed
    # repository supplied it (INV-pojib).
    barrier_sanitizers: dict[str, list["TaintSanitizer"]] = {}
    parent: dict[str, str | None] = {seed_id: None}
    queue: deque[str] = deque([seed_id])

    while queue:
        node = queue.popleft()
        if node in reachable:
            continue  # pragma: no cover
        if node != seed_id and _type_node_holds_no_value(node):
            continue
        node_sanitizers = sanitizer_callers.get(node, {})
        if taint_label in node_sanitizers and node != seed_id:
            barrier_nodes.append(node)
            barrier_sanitizers[node] = node_sanitizers[taint_label]
            continue
        reachable.add(node)
        for neighbor in sorted(forward_adj.get(node, set())):
            if neighbor not in reachable and neighbor not in parent:
                parent[neighbor] = node
                queue.append(neighbor)

    # Second pass: what the taint reaches only AFTER being transformed. Seeded
    # at the barrier nodes themselves, since the sanitizer call site is where
    # the protected value comes into existence. Further sanitizers are not
    # barriers here — re-encrypting already-ciphertext changes nothing about
    # the fact that this route is protected.
    sanitized_reachable: set[str] = set()
    sanitized_parent: dict[str, str | None] = {}
    queue = deque()
    for node in barrier_nodes:
        if node in reachable:
            continue  # pragma: no cover
        sanitized_parent.setdefault(node, parent.get(node))
        queue.append(node)

    while queue:
        node = queue.popleft()
        if node in sanitized_reachable or node in reachable:
            # Defensive. Both conditions are already enforced at every enqueue
            # site — barrier seeds skip `reachable`, and neighbours are
            # enqueued only when absent from `reachable`, `sanitized_reachable`
            # AND `sanitized_parent` — so nothing can be queued twice.
            # Kept because the alternative to a redundant guard here is an
            # infinite loop if a future edit relaxes one of those enqueue
            # conditions.
            continue  # pragma: no cover
        if _type_node_holds_no_value(node):
            continue
        sanitized_reachable.add(node)
        for neighbor in sorted(forward_adj.get(node, set())):
            if neighbor in reachable or neighbor in sanitized_reachable:
                continue
            if neighbor not in sanitized_parent:
                sanitized_parent[neighbor] = node
                queue.append(neighbor)

    return (
        reachable, parent, sanitized_reachable, sanitized_parent,
        barrier_sanitizers,
    )


def _attribute_sanitizers(
    path: list[str],
    barrier_sanitizers: dict[str, list["TaintSanitizer"]],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Which sanitizers a sanitized route actually crossed (INV-pojib).

    Reads the barrier map against THE ROUTE THAT WAS RECONSTRUCTED, not against
    every barrier the walk saw: a seed can reach several sinks by different
    routes, and naming a sanitizer the reported route never crossed would be a
    new way of saying something the analysis did not establish — the class of
    defect this attribution exists to close.

    Order follows the path, so the reported names read source-to-sink. The
    user-supplied names are returned as a SUBSET rather than a flag, so a
    verdict crossing both a shipped and a repo-supplied sanitizer can mark
    exactly the repo-supplied one.
    """
    named: list[str] = []
    user: list[str] = []
    for node in path:
        for sanitizer in barrier_sanitizers.get(node, ()):
            if sanitizer.qualified_name in named:
                continue
            named.append(sanitizer.qualified_name)
            if sanitizer.user_supplied:
                user.append(sanitizer.qualified_name)
    return tuple(named), tuple(user)


def _reconstruct_path(
    parent: dict[str, str | None],
    start: str,
    end: str,
) -> list[str]:
    """Reconstruct a path from start to end using parent pointers."""
    path = [end]
    current = end
    while current != start and current in parent and parent[current] is not None:
        current = parent[current]  # type: ignore[assignment]
        path.append(current)
    path.reverse()
    return path


# ---------------------------------------------------------------------------
# Field-sensitivity lite (ADR-0017 §7a)
# ---------------------------------------------------------------------------


def is_field_tainted(variable: str, tainted_vars: set[str]) -> bool:
    """Check if a variable name inherits taint from a tainted base.

    Field-sensitivity lite rules (ADR-0017 §7a):
    - If ``x`` is tainted, then ``x.field``, ``x.method``, ``x[key]`` are tainted.
    - If ``obj.field`` is tainted, only ``obj.field`` is tainted (not ``obj``).
    - Direct match: ``x`` in tainted_vars → True.
    - Field access: ``x.anything`` where ``x`` is in tainted_vars → True.

    Args:
        variable: Variable name to check (may contain dots for field access).
        tainted_vars: Set of currently tainted variable names.

    Returns:
        True if the variable is tainted (directly or via field access on
        a tainted base).
    """
    if variable in tainted_vars:
        return True

    # Check if this is a field access on a tainted base: x.field where x is tainted
    if "." in variable:
        base = variable.split(".")[0]
        if base in tainted_vars:
            return True

    return False


# ---------------------------------------------------------------------------
# DDG-backed taint propagation (ADR-0017 §3a, §3c-3d)
# ---------------------------------------------------------------------------


class EscapeSite(NamedTuple):
    """One place the §3a walk stopped knowing where a tainted value went.

    A ``NamedTuple`` rather than a bare pair because the LINE alone is not the
    fact a consumer needs. Two of the walk's escapes are *extraction* failures
    — the def/use graph never held the fact — and two are *classification*
    questions about a use the walk did see. Those have different owners and
    opposite remedies, yet a ``(symbol_id, line)`` record renders them
    identical, so a shape histogram taken over lines silently attributes
    extractor gaps to ADR-0017 §7b's scope exclusion. Tuple-shaped so
    positional ``(symbol_id, line)`` reads keep working.

    ``reason`` is a bounded enum; see :data:`ESCAPE_REASONS`.
    """

    symbol_id: str
    line: int
    reason: str


#: Why the walk lost the value, one per ``escaped = True`` site. Bounded and
#: named here so a measurement can assert it partitions the population rather
#: than discovering an unlisted cause as an unfamiliar string in a bucket.
#:
#: * ``source_undefined`` — the DDG recorded no definition at the SOURCE call
#:   line, so the walk was never handed anything to follow. An extraction gap
#:   (INV-lupav), not an escape: a construct the CFG never recorded as a
#:   statement.
#: * ``definition_unrecorded`` — a frontier entry the DDG holds no uses for.
#:   Defensive and unreachable as the code stands; see the branch comment.
#: * ``call_beside_heir`` — the taint DID continue along a chain still
#:   understood, but the same line also calls something no summary accounts
#:   for. One statement doing two things (WI-votom hole 2).
#: * ``no_heir`` — the use derived nothing the DDG tracked and no catalogued
#:   callee consumed it. This is the bucket ADR-0017 §7b's alias exclusion is
#:   invoked for, and the only one for which that invocation can be correct.
#: * ``unrecorded_heir`` — the use DID derive a variable, and the DDG holds no
#:   uses for it while holding some for a sibling derived at the same line. An
#:   EXTRACTION gap like ``source_undefined``, not a §7b scope exclusion, and
#:   kept out of ``no_heir`` for exactly that reason: pooling an extractor gap
#:   into the alias bucket is the misattribution :class:`EscapeSite`'s
#:   ``reason`` exists to prevent.
#: * ``unaccounted_mention`` — some statement the CFG RECORDED mentions this
#:   variable and lists it in neither ``defines`` nor ``uses``, so the DDG's
#:   picture of where the value goes is known to be incomplete (INV-lupav
#:   clause L4). An EXTRACTION gap again, and the one no coverage predicate can
#:   reach: the omission is INSIDE a covered extent. Go's grouped
#:   ``var ( msg = cwd )`` and Python's ``c[key] = 1`` are examples.
#: * ``call_beside_source`` — the SOURCE line also calls something no summary
#:   says terminates (WI-jusoj b): ``n = acc.push(process.env.K)`` seeds ``n``
#:   while the secret goes into ``acc``. The seed line is asked the question
#:   every use line is (``call_beside_heir``'s), since otherwise what else it
#:   did with the value would be invisible. Only ever turns ``False`` into
#:   ``None``.
#: * ``unmodeled_alias`` — the walk relied on a definition another name may
#:   reach (:class:`cfg.DefinitionExposure`: an in-place store, a definition
#:   that reads its own target, an address taken, a closure capture), so an
#:   exhausted walk is not evidence the value went nowhere (ADR-0017 §7b,
#:   WI-buzup). The one reason that is not an escape: the walk did not lose
#:   the value, it cannot see every name for it. Only ever turns ``False``
#:   into ``None``, and a walk whose only reason is this one is WITHHELD
#:   rather than ``escaped`` (:class:`WithheldSite`).
ESCAPE_REASONS = frozenset(
    {
        "call_beside_source",
        "unmodeled_alias",
        "source_undefined",
        "definition_unrecorded",
        "call_beside_heir",
        "no_heir",
        "unrecorded_heir",
        "unaccounted_mention",
    }
)


class WithheldSite(NamedTuple):
    """A definition the §3a walk relied on that another name may reach (WI-buzup).

    ``exposure`` is one of :data:`cfg.EXPOSURES`. Handed out through
    :func:`_ddg_taint_reaches`'s ``withheld`` argument only when the walk would
    otherwise have returned ``False``.
    """

    variable: str
    line: int
    exposure: str


class WithheldFlow(NamedTuple):
    """A flow the §3a walk would have removed and WITHHELD instead (WI-buzup).

    Not a finding (no route to the sink was found) and not a removal (a route
    through a name the walk does not follow cannot be ruled out). ``verify_claims``
    withholds a confirming verdict on a claim whose source label and sink zone
    match (:func:`verify_claims._withhold_for_unmodeled_alias`).
    """

    taint_label: str
    sink_zone: str
    #: The flow's seed, as a finding's ``source_symbol`` (scope is read off it).
    source_symbol: str
    #: The function the walk ran in, where ``site`` is.
    function: str
    source: str
    sink: str
    site: WithheldSite
    #: WI-zaboh: the flow came back through ``function``'s return, which the
    #: walk over ``function`` did not reach but relied on ``site`` for (a
    #: tentative lift); ``False`` when the walk to the sink relied on it.
    returned: bool = False


def _ddg_taint_reaches(
    symbol_id: str,
    source_lines: list[int],
    sink_lines: list[int],
    ddg_uses: Mapping[tuple[str, str, int], AbstractSet[int]],
    # Read-only, and typed as such. Every production caller builds
    # ``defaultdict(set)``, and because ``dict`` is INVARIANT in its value
    # type, ``dict[..., frozenset]`` would reject it. ``Mapping`` +
    # ``AbstractSet`` says what the function actually
    # requires (iterate and membership-test, never mutate), which is satisfied
    # by both spellings.
    callees_at: Mapping[tuple[str, int], AbstractSet[str]] | None = None,
    summaries: Mapping[str, "FunctionSummary"] | None = None,
    defs_at: Mapping[tuple[str, int], AbstractSet[str]] | None = None,
    inherits: Mapping[tuple[str, int, str], AbstractSet[str]] | None = None,
    barrier_lines: AbstractSet[int] | None = None,
    forfeit_refutation: bool = False,
    escape_sites: list[EscapeSite] | None = None,
    credited_user_summaries: set[str] | None = None,
    unaccounted: AbstractSet[str] | None = None,
    seed_variables: AbstractSet[str] | None = None,
    reached: list[tuple[str, int]] | None = None,
    source_line_escapes: AbstractSet[int] | None = None,
    exposure: "DefinitionExposure | None" = None,
    withheld: list[WithheldSite] | None = None,
    relied_on: list[WithheldSite] | None = None,
) -> bool | None:
    """Does a value defined at a source call reach a use at a sink call?

    TWO CALLERS ASK TWO QUESTIONS OF THIS ONE WALK. With no ``barrier_lines``
    it answers §3a's "is there a data dependence from source to sink" — which
    both confirms a flow and, on ``False``, removes it (WI-kabif). With the sanitizer call sites as barriers it
    answers "is there such a dependence that does NOT pass through a
    sanitizer", and the difference between the two runs is what earns
    ``sanitized`` for a same-function barrier (WI-fasub). Both readings rest on
    the same three-valued discipline below, which is why they share an
    implementation rather than growing a second walk that can drift from it.

    THREE-VALUED, and that is the load-bearing part. ``True`` means a data
    dependence was found; ``False`` means the walk ran to completion without
    finding one AND accounted for the tainted value at every step; ``None``
    means the value escaped somewhere the DDG cannot follow, so nothing is
    known either way.

    TWO RETURN VALUES, THREE CAUSES, and the third one is why this docstring
    is long. A negative walk means the value was never found to reach a sink,
    and that happens because (1) it genuinely goes nowhere near one, (2) it
    left the tracked chain into a container the DDG cannot follow, or (3) the
    construct that defined it was never modelled, so no use was ever recorded.
    Only (1) is exhaustion. (2) and (3) are both ignorance and both return
    ``None``.

    Cause (3) is the dangerous one: ``_ddg_taint_reaches("f", [1], [9], {})``
    — an index holding nothing at all — must not report the
    removal-licensing verdict. (2) at least leaves an escape to classify; (3)
    leaves silence, so no amount of work on the escape vocabulary would
    surface it. The coverage gate (``forfeit_refutation`` below: refutation
    is forfeited for any function whose CFG statement extents fail to cover
    every call node in its body) catches the class mechanically instead of
    enumerating known gaps.
    Treating an unrecorded definition as unknown is the conservative floor
    under that gate, not a substitute for it.

    Collapsing ``None`` into ``False`` — the obvious implementation — silently
    converts ADR-0017 §7b's exclusion of alias analysis into false negatives.
    In ``voucher_list.append(vouchers.pop(0))`` followed later by
    ``bulk_update(voucher_list, ...)``, the taint leaves the tracked definition
    chain the moment it enters the list, and a two-valued walk would "prove"
    the flow absent.

    WHAT A REMOVAL RESTS ON. Distinguishing a use that
    *terminates* the taint (``fmt.Printf(cwd)`` — argument consumed, result
    discarded) from one that *propagates* it (``lst.append(x)`` — argument
    escapes into the receiver) requires knowing whether the callee mutates its
    arguments. That is precisely ADR-0017 §4 function summaries, and §3a's own
    step 3 says so: "At call sites, apply function summaries (§4)."

    **§4b runs in production**: ``propagate_taint_ddg`` calls
    ``load_function_summaries()`` on its default path, and this walk consults
    the terminating summaries it holds (``fmt.Printf``, ``log.Println``,
    ``builtins.print``, ``console.log``, …). §4a (``infer_summary``) has no
    production caller.

    ``False`` IS NOT INERT. A ``False`` from this walk earns the ``sanitized`` label on the barrier arm, and a sanitized
    flow is dropped from a claim's violation set — so an unearned ``False``
    deletes a real finding. Any change to the escape accounting below must
    state which direction it moves ``False``, and only the direction that
    produces FEWER of them is safe without new evidence.

    THE WALK REFUTES, AND ONLY IN ONE DIRECTION: a ``False`` REMOVES the
    flow (WI-kabif). Inclusion
    is still BOUNDED by call-graph reachability — the walk mints nothing, so
    reading ``analysis_method == "ddg"`` as "inclusion decided by data flow"
    remains the INV-sadah misreading — which is why the published
    ``inclusion_decided_by`` is the compound
    ``call_graph_reachability_minus_ddg_refutation``.

    The ADR-0017 §3a forward walk, over one function's reaching-definition
    edges. Seeds at the lines where the taint source is called — the value it
    returns is defined there — and follows def→use edges transitively: if a
    tainted value is used at line U, then whatever is *defined* at U inherits
    the taint, so U becomes a new seed.

    Returns True as soon as a tainted value is used at a line where the sink is
    called, which is the ADR's step 5 read correctly. The ADR words it "if
    tainted data reaches a sink", and implemented as "a tainted definition
    reaches the sink's basic block" it removes almost nothing: the definition
    and the sink call routinely share a block, so the test passes for a
    function that calls a source and a sink on unrelated data. The load-bearing
    reading is that a tainted variable is an ARGUMENT AT THE SINK CALL SITE,
    and a use recorded at the sink's line is exactly that.

    Intraprocedural by construction — every edge belongs to one function, so
    this can only adjudicate a flow whose source and sink share a function.
    Callers must fall back to call-graph reachability for everything else,
    which is not a shortcut but ADR-0017 §7b's exclusion of alias and
    whole-program analysis.

    Args:
        symbol_id: The function whose DDG is being walked.
        source_lines: Lines where the taint source is called.
        sink_lines: Lines where the sink is called.
        ddg_uses: ``(symbol_id, variable, def_line) -> {use_line, ...}``.
        callees_at: ``(symbol_id, line) -> {catalogue key, ...}`` for EVERY
            call at that line; a call with no key is
            :data:`UNCATALOGUED_CALL` (WI-tinav). An index that omits a call
            makes its line read as calling less than it does.
        unaccounted: Variable names this function's def/use extractor left
            unaccounted at some statement that mentions them
            (``cfg.unaccounted_names``). Popping one escapes: the DDG's picture
            of that value is known to be partial, so an exhausted walk over it
            is not evidence of absence. ``None`` means the caller has no such
            evidence, NOT that there is none — an absent argument must never
            read as a clean bill of health, which is why the sole production
            caller passes it unconditionally.
        defs_at: ``(symbol_id, line) -> {variable, ...}`` defined at that line;
            used to seed on the source call site's own definitions.
        inherits: ``(symbol_id, line, used_variable) -> {variable, ...}`` —
            the variables a statement at that line defines while consuming
            ``used_variable``. This is what keeps two variables defined on one
            line from laundering taint between each other.
        barrier_lines: Lines where a SANITIZER is called. A tainted value
            consumed at one of these is accounted for — it went into a barrier
            and what came out carries a different taint label — so the walk
            stops following it there WITHOUT flagging an escape. Running the
            walk twice, once with barriers and once without, is what lets
            :func:`propagate_taint_ddg` tell "every data route to this sink
            passes through the sanitizer" from "some route does not" (WI-fasub).
            Empty by default, so the §3a adjudicating walk is unaffected.
        forfeit_refutation: The caller has established that this function's
            CFG statement extents do not cover every call node in its AST
            body — i.e. the def/use extractor did not see part of it. The
            walk then may not return ``False`` for this function and returns
            ``None`` instead (WI-joluk). Blocks ``False`` only, never
            ``True``. Defaults to ``False``, so the gate applies only where a
            call site deliberately turns it on.
        escape_sites: Optional out-param. When given, an :class:`EscapeSite`
            is appended for every point at which the walk lost track of the
            value, in encounter order. This exists so the escape-shape split
            (INV-busis) is taken from the walk itself rather than from an
            outside re-derivation that can drift from it. Each site names
            WHICH branch below fired (:data:`ESCAPE_REASONS`), because a line
            alone cannot separate "the DDG never gave the walk anything here"
            (extraction gap) from "the walk followed the value and lost it"
            (the §7b classification question). Purely observational —
            the verdict is identical whether or not it is passed.
        seed_variables: Restrict the seeds to these of the variables the
            source call line defines (INV-komoj: the variables a lifted call
            defines at the result positions its callee returned the value
            in). ``None`` seeds them all. An EMPTY set is the one positive
            answer: every call line received the value into a slot that binds
            nothing (WI-sitaf, ``_received_seeds``), so no line seeds and
            nothing escapes. A non-empty set whose intersection with a line's
            definitions is empty is an unrecorded definition, i.e.
            ``source_undefined`` -- ignorance, never ``False`` on that account.
        reached: Optional out-param. On ``True``, the ``(variable, line)``
            whose use at a target line decided it. Purely observational.
        source_line_escapes: Source lines on which some OTHER call does not
            terminate (:func:`_source_line_escapes`): the value may have gone
            into it, so each is an escape (WI-jusoj b). ``None`` treats the
            source line as a seed only.
        exposure: This function's :class:`cfg.DefinitionExposure` (WI-buzup).
            A popped ``(variable, line)`` it names is a definition another
            name may reach, so the walk may not return ``False`` over it: it
            returns ``None`` (ADR-0017 §7b). ``None`` means no record, which
            withholds nothing; the §3a and barrier call sites always pass the
            record ``build_repo_ddg`` made.
        withheld: Optional out-param. Filled with one :class:`WithheldSite`
            per exposed definition the walk relied on, and ONLY when exposure
            is the sole reason the walk returned ``None`` instead of
            ``False`` -- which is what lets the §3a site report ``withheld``
            rather than ``escaped``.
        relied_on: Optional out-param. Every exposed definition the walk
            visited, in visit order, WHATEVER it returns (WI-zaboh): the return
            lift and the unfollowed-escape pass ask "did the value pass through
            memory another name may reach", and an unrelated escape beside the
            exposure does not answer that. A ``True`` stops the walk, so on
            ``True`` the list holds only what was visited before it; ask with
            no targets for the whole route. Purely observational.

    Returns:
        True if a tainted value is used at a line where the sink is called;
        False if the walk exhausted every reachable definition with each step
        accounted for; None if the value escaped tracked ground OR was never
        recorded in the first place. Only False may ever license a removal.
    """
    targets = set(sink_lines)
    barriers = barrier_lines or frozenset()
    seen: set[tuple[str, int]] = set()
    escaped = False
    exposed: list[WithheldSite] = []

    # SEED ON VARIABLES, NOT LINES. The source's return value is whatever the
    # call site defines; if the DDG recorded no definition there, nothing is
    # known about where the value went (INV-lupav).
    frontier: list[tuple[str, int]] = []
    for line in source_lines:
        if seed_variables is not None and not seed_variables:
            # WI-sitaf: the call received the value into a slot that binds
            # nothing (``_received_seeds``). Accounted for, carries nothing.
            continue
        seeds = (defs_at or {}).get((symbol_id, line))
        if seeds and seed_variables is not None:
            seeds = set(seeds) & set(seed_variables)
        if not seeds:
            if relied_on is not None and exposure is not None:
                # WI-zaboh. A store the DDG holds no edge for (``t[0] =
                # getenv(..)`` with no later use of ``t``) is still a store:
                # the value went into memory another name may reach.
                relied_on.extend(
                    WithheldSite(name, at, kind)
                    for name, at in sorted(exposure.stores | exposure.self_references)
                    if at == line and (seed_variables is None or name in seed_variables)
                    and (kind := exposure.kind_for(name, at)) is not None
                )
            escaped = True
            if escape_sites is not None:
                escape_sites.append(
                    EscapeSite(symbol_id, line, "source_undefined")
                )
            continue
        frontier.extend((var, line) for var in sorted(seeds))
        if line in (source_line_escapes or ()):
            escaped = True
            if escape_sites is not None:
                escape_sites.append(EscapeSite(symbol_id, line, "call_beside_source"))

    while frontier:
        var, line = frontier.pop()
        if (var, line) in seen:
            continue
        seen.add((var, line))
        kind = exposure.kind_for(var, line) if exposure is not None else None
        if kind is not None:
            # ADR-0017 §7b, WI-buzup. The walk follows names; this definition
            # is one another name may reach (``t := s; t[0] = secret`` makes
            # ``s[0]`` the secret; ``p := &buf; buf = secret`` makes ``*p``
            # it), so exhausting ``var``'s uses is not evidence the value went
            # nowhere. Falls through like the L4 branch below: a ``True``
            # found later still wins.
            exposed.append(WithheldSite(var, line, kind))
            if relied_on is not None:
                relied_on.append(WithheldSite(var, line, kind))
            if escape_sites is not None:
                escape_sites.append(EscapeSite(symbol_id, line, "unmodeled_alias"))
        if var in (unaccounted or frozenset()):
            # INV-lupav CLAUSE L4. Some statement this function's CFG RECORDED
            # mentions this variable and accounts for it in neither
            # ``defines`` nor ``uses`` — Go's grouped ``var ( msg = cwd )``,
            # Python's ``c[key] = 1``. The DDG therefore holds no edge out of
            # that statement, the walk never visits it, and an exhausted walk
            # reads as "this value goes nowhere" when the truth is "nobody
            # looked". WI-joluk's coverage gate is blind to it by construction:
            # the statement IS covered, so there is no uncovered extent at any
            # predicate width.
            #
            # PER VARIABLE, NOT PER FUNCTION, which is why this is an escape
            # rather than a forfeit. Only the walks that actually carry the
            # unaccounted value lose their ``False``; a sibling walk over a
            # variable the extractor did read keeps it.
            #
            # DOES NOT ``continue``. Falling through leaves the rest of this
            # variable's recorded uses to be explored, so a ``True`` below
            # still wins — the same asymmetry ``forfeit_refutation`` observes
            # at the bottom of this function. Positive evidence of a dependence
            # the walk DID find cannot be unmade by an incomplete picture, and
            # downgrading it would turn a safety gate into a recall regression.
            escaped = True
            if escape_sites is not None:
                escape_sites.append(
                    EscapeSite(symbol_id, line, "unaccounted_mention")
                )
        uses = ddg_uses.get((symbol_id, var, line))
        if not uses:  # pragma: no cover - unreachable; see below
            # DEFENSIVE, AND UNREACHABLE AS THE CODE STANDS. Two invariants
            # make it so: every seed comes from `defs_at`, which is built from
            # the same edges as `ddg_uses`, and every frontier append below is
            # membership-tested against `ddg_uses` first. So a popped
            # `(var, line)` always has a non-empty use set.
            #
            # Kept rather than deleted because the alternative to a redundant
            # guard here is a TypeError on `uses & targets` the first time a
            # future edit appends a pair without the membership test — and the
            # correct answer in that case is this one: a definition the DDG
            # holds nothing about is IGNORANCE, not absence (INV-lupav), so it
            # must escape rather than fall through to the removal-licensing
            # `False`.
            #
            # The untracked-source-call-site case (INV-lupav) is caught at
            # SEEDING instead — `if not seeds` above — which is the earlier
            # and more precise place for it: the DDG holding no definition at
            # a source call line is exactly "was never given anything". Any
            # construct the CFG does not record produces it.
            escaped = True
            if escape_sites is not None:
                escape_sites.append(
                    EscapeSite(symbol_id, line, "definition_unrecorded")
                )
            continue
        if uses & targets:
            if reached is not None:
                reached.append((var, min(uses & targets)))
            return True
        for use_line in uses:
            if use_line in barriers:
                # ACCOUNTED FOR, NOT ESCAPED. The tainted value was consumed by
                # a sanitizer here, so what continues from this line carries the
                # barrier's OUTPUT label, not the one being tracked. Stopping
                # without setting ``escaped`` is the whole point: it lets an
                # exhausted barrier walk return ``False`` — "every route to the
                # sink went through the sanitizer" — which is the positive
                # evidence WI-fasub's fix requires before suppressing a
                # violation.
                #
                # KNOWN RESIDUAL, stated because the alternative is folklore.
                # Dropping every heir at this line is wrong for a statement
                # that BOTH sanitizes and rebinds the raw value —
                # ``safe, leak = encrypt(plain), plain`` — where ``leak`` is
                # never followed and a later use of it would go unreported. The
                # conservative alternative (treat >1 heir as ambiguous and
                # escape) is rejected because of the idioms that actually
                # occur: Go's ``ct, err := aead.Seal(...)`` and Rust's
                # ``let (ct, tag) = ...`` bind two names from EVERY sanitizer
                # call in those languages, so it would forfeit the fix wherever
                # a multiple-return language is involved — trading a rare false
                # negative for a systematic false positive, the defect this
                # barrier handling exists to avoid. The two heirs are indistinguishable from the
                # DDG alone (one statement row, ``defines=(a, b) uses=(x,)`` in
                # both cases), so closing it needs the argument-position
                # information ADR-0017 §7b excludes.
                continue
            # WHICH VARIABLE INHERITS THE TAINT HERE? Only one defined at this
            # line by a statement that actually CONSUMES `var`. Following the
            # line instead of the variable would make the label unearned:
            # `keep = str(server); path = name` defines two variables at one
            # line, and a line-keyed step would credit the taint in `server`
            # with reaching everything `path` later touches.
            followed = False
            unrecorded_heir = False
            for heir in sorted((inherits or {}).get((symbol_id, use_line, var), ())):
                if (symbol_id, heir, use_line) in ddg_uses:
                    if (heir, use_line) not in seen:
                        frontier.append((heir, use_line))
                    followed = True
                else:
                    # INV-lupav AT HEIR GRANULARITY. The DDG holds no uses for
                    # this heir, which is the same fact the ``no_heir`` branch
                    # below already treats as unknown when the heir is ALONE —
                    # either it genuinely goes nowhere or the construct that
                    # consumed it was never modelled, and nothing here can
                    # tell those apart. Recording it means a RECORDED sibling
                    # cannot close the line on its behalf; ``followed`` is a
                    # disjunction, so without this flag one tracked heir
                    # vouches for every untracked one beside it.
                    unrecorded_heir = True
            if followed:
                # AN HEIR THE DDG NEVER RECORDED IS NOT ACCOUNTED FOR, and
                # this is asked BEFORE the call question because it is true
                # whether or not the line calls anything. The permitting case
                # written below — "no call at this line at all, so the heir
                # really is the value's only exit" — reasons about THE heir,
                # singular. With several, a recorded one does not make an
                # unrecorded one an exit the walk understands.
                #
                # WI-joluk's coverage gate cannot reach this: it keys on CALL
                # nodes, and the shape this guards (Go's ``a, b := cwd,
                # cwd`` feeding a range clause, WI-losod) has no call at all.
                if unrecorded_heir:
                    escaped = True
                    if escape_sites is not None:
                        escape_sites.append(
                            EscapeSite(symbol_id, use_line, "unrecorded_heir")
                        )
                    continue
                # The taint continues along a chain we still understand — but
                # ONE STATEMENT CAN DO TWO THINGS. ``acc.append(x); y = x``
                # both hands ``x`` to a receiver we cannot follow and derives
                # a tracked ``y``. Following the heir accounts for the heir,
                # not for the statement, and skipping the escape question here
                # would produce an unearned ``False`` (WI-votom hole 2).
                #
                # Only two things license skipping it, and they are enumerated
                # as the PERMITTING cases rather than the blocking ones, so a
                # callee shape nobody has modelled reads as "ask the question"
                # instead of "assume it is fine":
                #   1. no call at this line at all — a pure rebinding, so the
                #      heir really is the value's only exit. "No call" is read
                #      off an index that holds every taint call, catalogued or
                #      not: ``n = acc.push(x)`` is a call whose result is the
                #      heir, and would read as a rebinding if the index held
                #      only catalogued names (WI-tinav); and
                #   2. a catalogued callee that consumes and discards, which
                #      is exactly what ``_use_site_terminates`` decides.
                #
                # Direction, deliberately: this can only produce FEWER
                # ``False``s. A ``False`` earns ``sanitized``
                # and a sanitized flow is dropped from a claim's violation
                # set, so fewer ``False``s means strictly MORE surviving
                # violations. A fix here can never suppress a finding.
                if not (callees_at or {}).get((symbol_id, use_line)):
                    continue
                if _use_site_terminates(
                    symbol_id, use_line, callees_at, summaries,
                    credited_user_summaries,
                ):
                    continue
                escaped = True
                if escape_sites is not None:
                    escape_sites.append(
                        EscapeSite(symbol_id, use_line, "call_beside_heir")
                    )
                continue
            # The tainted value is consumed at a line that defines nothing the
            # DDG tracked, or defines only variables no statement derived from
            # `var` — it went into a container, a call argument, a field, or a
            # closure. ADR-0017 §7b excludes alias analysis, so we cannot say
            # where it went next. That is unknown, not absent — UNLESS §4 can
            # tell us the callee consumed it.
            if _use_site_terminates(
                symbol_id, use_line, callees_at, summaries,
                credited_user_summaries,
            ):
                continue
            escaped = True
            if escape_sites is not None:
                escape_sites.append(
                    EscapeSite(symbol_id, use_line, "no_heir")
                )
    if escaped:
        return None
    if forfeit_refutation:
        # WI-joluk. The DDG facts closed, but they are not the whole picture:
        # the caller has evidence that the CFG recorded no statement covering
        # some call node in this function's body, so the def/use extractor
        # demonstrably did not see part of it. An exhausted walk over an
        # incomplete graph is not the same fact as an exhausted walk, and
        # ``False`` is the only verdict that may license removing a reported
        # flow.
        #
        # WHY THIS IS COVERAGE-GATED AND NOT GAP-ENUMERATED. The population is
        # whatever a language's def/use extractor does not model, which is not
        # knowable from inside this walk — it cannot tell a construct nobody
        # taught it about from one that genuinely has no uses. A fix shaped as
        # "handle the known gaps" is a list that decays silently, and it
        # decays in the direction that deletes findings.
        #
        # Blocks ``False`` ONLY. A ``True`` above is positive evidence of a
        # dependence the walk actually found, and an incomplete picture cannot
        # unmake it — downgrading that would turn a safety gate into a recall
        # regression.
        return None
    if exposed:
        # WI-buzup. Every route the walk could follow is accounted for, so
        # this would be ``False`` -- but the walk relied on a definition
        # another name may reach, and it does not follow that name. Not
        # ``False``: the §3a arm would remove the flow and the barrier arm
        # would credit ``sanitized``. ``None``, with the reason handed out so
        # the §3a site can report WITHHELD rather than ``escaped``.
        if withheld is not None:
            withheld.extend(exposed)
        return None
    return False


def _summary_terminates(summary: "FunctionSummary") -> bool:
    """Does this callee CONSUME its arguments without passing them anywhere?

    True only for a side-effecting function that returns nothing derived from
    its arguments, mutates no receiver, invokes no callback and transforms no
    taint label — ``fmt.Printf``, ``log.Println``, ``os.Exit``. Every other
    shape leaves the value somewhere the intraprocedural walk cannot follow.

    Deliberately conservative in the SAFE direction. A false "terminates" lets
    the walk close a branch that is really open, which deletes a real
    security finding; a false "does not terminate"
    only leaves an unknown unknown. Those costs are not symmetric, so every
    clause here is a conjunction and any doubt reads as "no".
    """
    return bool(
        summary.side_effect
        and not summary.param_to_return
        and not summary.param_to_self
        and not summary.mutates_self
        and summary.callback is None
        and not summary.sanitizes
    )


def withheld_community_summaries(
    call_edges: "Iterable[Mapping[str, Any]]",
    summaries: "Mapping[str, FunctionSummary]",
) -> list[str]:
    """The community TERMINATING summaries this run's call graph calls.

    ADR-0061 ruling 2 (WI-tigud): the walk does not let one close a branch
    (:func:`_use_site_terminates`), and a flow it would have closed is reported
    instead. RUN-SCOPED, like the user-summary credit: a withheld termination
    changes which branches the walk follows, not a single finding, so this
    names every community terminating summary a call edge in the run reaches,
    which may over-name one no walked branch crossed -- the safe direction for
    a disclosure. Qualified keys only (the alias index is never consulted).
    """
    withheld = {
        qualified for qualified, summary in summaries.items()
        if qualified == summary.function
        and getattr(summary, "community", False)
        and _summary_terminates(summary)
    }
    if not withheld:
        return []
    return sorted({
        name for edge in call_edges
        if (name := _qualified_callee(str(edge.get("dst", "")))) in withheld
    })


def _use_site_terminates(
    symbol_id: str,
    use_line: int,
    # Read-only, and widened for the same reason as its caller's parameters:
    # ``dict`` is invariant in its value type, so declaring ``frozenset`` here
    # rejects the ``defaultdict(set)`` every production caller builds.
    callees_at: Mapping[tuple[str, int], AbstractSet[str]] | None,
    summaries: Mapping[str, "FunctionSummary"] | None,
    credited_user_summaries: set[str] | None = None,
) -> bool:
    """Does EVERY call at this line consume the tainted value and stop?

    ADR-0017 §3a step 3 — "at call sites, apply function summaries (§4)" — is
    exactly this. Three properties, each load-bearing:

    **Uncatalogued means unknown, not "assume it propagates".**
    ``function_summaries.get_default_summary`` returns
    ``param_to_return = {0..9: True}``, and using it here would make an EMPTY
    catalogue change behaviour: every callee would read as passing the taint
    on. Returning False for an unknown callee instead means a catalogue
    covering nothing reproduces the summary-free output exactly, so every behaviour
    change is attributable to an entry somebody deliberately wrote.

    **All-or-nothing.** Several calls can share a line (``log(transform(x))``)
    and the value may have gone into any of them. Closing the branch because
    one of them terminates would be a guess dressed as an analysis.

    **Qualified names only.** ``load_function_summaries`` also indexes every
    entry under its bare last component, and those aliases include ``log``,
    ``map``, ``filter``, ``parse``, ``get``, ``info`` and ``error``. A
    short-name match would let
    ``audit.log(secret)`` resolve to ``console.log`` and read as terminating.
    Since a false "terminates" removes a real finding, the alias index is
    never consulted; the caller passes qualified names and the lookup is
    exact.

    The exact alias count is deliberately not written here: it changes with
    catalogue edits, so a hardcoded figure is a rationale that decays with
    nobody deciding anything (L50). The *property*
    this argument rests on — that the index contains bare short names capable
    of colliding — is pinned executably by
    ``test_alias_index_contains_dangerous_short_names``.
    """
    if not callees_at or not summaries:
        return False
    callees = callees_at.get((symbol_id, use_line))
    if not callees:
        return False
    return _callees_terminate(callees, summaries, credited_user_summaries)


def _callees_terminate(
    callees: AbstractSet[str],
    summaries: Mapping[str, "FunctionSummary"] | None,
    credited_user_summaries: set[str] | None = None,
) -> bool:
    """Every one of ``callees`` consumes the value and stops (see
    :func:`_use_site_terminates`, whose all-or-nothing rule this is)."""
    if not summaries:
        return False
    for qualified in callees:
        summary = summaries.get(qualified)
        # ADR-0061 ruling 2 (WI-tigud): a COMMUNITY summary never closes a
        # branch -- terminating removes a finding, which an unvouched row may
        # not do. The branch stays open, as it would for an uncatalogued
        # callee; ``withheld_community_summaries`` names what was withheld.
        if (
            summary is None
            or getattr(summary, "community", False)
            or not _summary_terminates(summary)
        ):
            return False
    # ADR-0047 ruling 10 (WI-sofov). Record WHOSE word this closure rests on,
    # and only once the line has actually terminated -- an entry consulted on a
    # line that then escapes was not credited with anything.
    #
    # THIS IS COLLECTED HERE BECAUSE THERE IS NOWHERE ELSE TO READ IT FROM. A
    # sanitized flow still surfaces as a finding carrying
    # ``sanitized_by_user_supplied``, so the existing caveat reads it off the
    # finding. A TERMINATED branch produces NO finding -- that is the whole
    # point of terminating -- so if the walk does not say what it credited,
    # nothing downstream can.
    if credited_user_summaries is not None:
        for qualified in callees:
            summary = summaries.get(qualified)
            if summary is not None and getattr(summary, "user_supplied", False):
                credited_user_summaries.add(qualified)
    return True


def _constructs_receiver_of(callee: str, source_callee: str) -> bool:
    """Whether ``callee`` constructs the type ``source_callee`` is a method of.

    ``python:cryptography.fernet:0-0:Fernet`` builds the receiver of
    ``python:cryptography.fernet.Fernet:0-0:decrypt``: the source's module slot
    names its receiver type, and the construction names that type as
    ``<module>.<name>``.
    """
    source_parts = source_callee.split(":")
    parts = callee.split(":")
    if len(source_parts) < 4 or len(parts) < 4:
        return False
    return bool(source_parts[1]) and f"{parts[1]}.{parts[-2]}" == source_parts[1]


def _source_line_escapes(
    caller: str,
    source_callee: str,
    source_lines: Sequence[int],
    calls_at: Mapping[tuple[str, int], AbstractSet[str]],
    edge_keys: Mapping[tuple[str, str], AbstractSet[str]],
    summaries: Mapping[str, "FunctionSummary"] | None,
) -> frozenset[int]:
    """The source lines on which another call may take the value (WI-jusoj b).

    ``n = acc.push(process.env.K)``: the walk seeds ``n``, but the secret went
    into ``acc``. Every OTHER call on a source line is asked what a use line's
    calls are asked: it closes the branch only if a summary says it terminates.
    A call with no catalogue key (an unresolved ``acc.push``) is unknown and
    keeps the line open, as an uncatalogued callee does at a use line.

    NOT a call that builds the source's own RECEIVER: in
    ``pt = Fernet(key).decrypt(ct)`` the ``Fernet`` construction is evaluated
    before ``decrypt`` and cannot hold its result
    (:func:`_constructs_receiver_of`). Counting it would withdraw the
    same-function sanitizer credit WI-fasub earns for encrypt-then-write.
    """
    lines: set[int] = set()
    for line in source_lines:
        for callee in calls_at.get((caller, line), ()):
            if callee == source_callee or _constructs_receiver_of(callee, source_callee):
                continue
            keys = edge_keys.get((caller, callee))
            if not keys or not _callees_terminate(set(keys), summaries):
                lines.add(line)
                break
    return frozenset(lines)


#: The walk's per-line call index entry for a call with no catalogue key
#: (WI-tinav). Not a name any summary is keyed by, so it never terminates.
UNCATALOGUED_CALL: Final[str] = "<uncatalogued call>"


class _WalkIndexes(NamedTuple):
    """The indexes the §3a walk reads, built once per language run."""

    ddg_uses: dict[tuple[str, str, int], set[int]]
    defs_at: dict[tuple[str, int], set[str]]
    call_lines: dict[tuple[str, str], list[int]]
    callee_names: dict[tuple[str, int], set[str]]
    inherits: dict[tuple[str, int, str], set[str]]
    summaries: dict[str, "FunctionSummary"]
    io_names: frozenset[str]
    #: (caller, callee) -> the catalogue keys of those call edges (WI-jusoj b).
    edge_keys: dict[tuple[str, str], set[str]]
    #: (caller, line) -> every callee a taint call edge reaches there.
    calls_at: dict[tuple[str, int], set[str]]


def _late_capture_spans(
    ddg_edges: Iterable[DdgEdge],
) -> dict[str, list[tuple[int, int, int]]]:
    """``symbol_id -> [(def_line, first_line, last_line), ...]`` (WI-tivok).

    One entry per late-capture edge (``DdgEdge.late_region``, set only by
    :func:`cfg.late_capture_edges`): a definition at ``def_line`` that the
    nested function spanning ``first_line..last_line`` may read when it runs.
    Read by :func:`_sink_runs_after_source`.
    """
    spans: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
    for edge in ddg_edges:
        if edge.late_region is not None:
            first, last = edge.late_region
            spans[edge.symbol_id].append((edge.def_line, first, last))
    return spans


def _sink_runs_after_source(
    sink_lines: Sequence[int],
    source_lines: Sequence[int],
    late_spans: Sequence[tuple[int, int, int]],
) -> bool:
    """May a sink call written BEFORE the source run after it? (WI-tivok).

    Yes when the sink call sits in a nested function that a definition at or
    after a source line reaches late: the function runs when it is called --
    at return for a Go ``defer``, on another goroutine, at interpreter exit for
    an ``atexit`` hook -- and the late-capture edge is the data evidence that
    it may read a value the source produced. The walk then runs and follows
    that edge; it is what decides.

    A nested function no such definition reaches keeps line order, as does a
    deferred DIRECT call (``defer os.WriteFile(p, b, m)``): its arguments are
    evaluated where it is written, and no nested function holds the sink.
    """
    return any(
        first <= sink_line <= last and def_line >= source_line
        for def_line, first, last in late_spans
        for sink_line in sink_lines
        for source_line in source_lines
    )


def _walk_indexes(
    ddg_edges: list[DdgEdge],
    call_edges: list[dict[str, Any]],
    stmt_defuse: dict[
        str, list[tuple[int, tuple[str, ...], tuple[str, ...]]]
    ] | None,
    language: str,
    include_community: bool,
    function_summaries: dict[str, "FunctionSummary"] | None,
    io_names: frozenset[str] | None = None,
) -> _WalkIndexes:
    """Build the walk's indexes (shared by :func:`propagate_taint_ddg` and
    :func:`find_unfollowed_escapes`, so the two cannot read the DDG differently)."""
    # Forward index for the §3a walk: (function, def line) → lines that use
    # the value defined there.
    #
    # Keyed on ``symbol_id``, NOT ``def_block``. Block ids are function-local —
    # ``bb_5`` occurs in every function — so once edges from a whole repo are
    # aggregated into one list a block id identifies nothing.
    #
    # KEYED ON THE VARIABLE AS WELL AS THE LINE (INV-sadah). Keying on
    # `(symbol_id, def_line)` alone would merge the use-sets of every variable
    # defined on one line: `keep = str(server); path = name` emits
    # `keep def@7 -> use@9` and `path def@7 -> use@8`, and a merged entry
    # `def_line 7 -> {8, 9}` would let a walk carrying the taint in `server`
    # inherit `path`'s use of the sink at line 8 — stamping "precise" on a
    # data dependence that does not exist.
    #
    # Lines are HALF the key because that is what makes the index
    # composable with call sites: a call edge records the LINE it occurs on, so
    # "is the tainted value an argument here" stays a set membership test.
    ddg_uses: dict[tuple[str, str, int], set[int]] = defaultdict(set)
    defs_at: dict[tuple[str, int], set[str]] = defaultdict(set)
    for ddg_edge in ddg_edges:
        ddg_uses[
            (ddg_edge.symbol_id, ddg_edge.variable, ddg_edge.def_line)
        ].add(ddg_edge.use_line)
        defs_at[(ddg_edge.symbol_id, ddg_edge.def_line)].add(ddg_edge.variable)

    # (caller, callee) → every line that call occurs on. A caller may invoke
    # the same callee more than once, and a flow is real if the taint reaches
    # ANY of those call sites, so this is a list rather than a single line.
    # ``_edge_call_sites`` owns the parse — see its docstring for why one edge
    # does not mean one line.
    call_lines: dict[tuple[str, str], list[int]] = defaultdict(list)
    callee_names: dict[tuple[str, int], set[str]] = defaultdict(set)
    edge_keys: dict[tuple[str, str], set[str]] = defaultdict(set)
    calls_at: dict[tuple[str, int], set[str]] = defaultdict(set)
    for edge in call_edges:
        sites = _edge_call_sites(edge)
        if sites and _is_taint_call_edge(edge):
            for site in sites:
                calls_at[(edge.get("src", ""), site)].add(edge.get("dst", ""))
        if sites:
            call_lines[(edge.get("src", ""), edge.get("dst", ""))].extend(sites)
            # (function, line) → the QUALIFIED names called there, for §4.
            # This is the index `meta.call_lines` exists to make possible:
            # "which callee is invoked at line U" would be unanswerable for
            # every call site but the first if one edge carried one line.
            #
            # Through the PROVENANCE GATE, not `_qualified_callee` directly:
            # this index feeds a lookup against SHIPPED stdlib summaries, and a
            # resolved first-party callee whose key collides with one must not
            # be allowed to close a branch (WI-zumud).
            #
            # A TAINT CALL WITH NO KEY IS STILL A CALL (WI-tinav). Leaving it
            # out would make the index say fewer calls happen at a line than
            # do: a use line ``n = acc.push(t)`` would read as "no call at
            # all", the one case the walk lets skip the escape question, and
            # ``log(acc.push(t))`` as all-terminating. The marker is no
            # summary's key, so it never closes a branch -- the rule
            # ``_source_line_escapes`` applies to the source's own line.
            qualified = _catalogue_key_for_edge(edge)
            src_id = edge.get("src", "")
            if qualified:
                edge_keys[(src_id, edge.get("dst", ""))].add(qualified)
            if qualified or _is_taint_call_edge(edge):
                for site in sites:
                    callee_names[(src_id, site)].add(qualified or UNCATALOGUED_CALL)

    # INV-fumod: a definition does NOT inherit taint across an I/O boundary.
    #
    # Built AFTER ``callee_names`` because it asks a question about the
    # defining line's callee.
    #
    # THE RULE, and it is the 0001 rubric's own tie-break made executable:
    # *taint flows through in-program computation, not through an external
    # resource selected by the tainted value*. An I/O primitive's return value
    # comes from the OTHER SIDE of the boundary — a handle on a resource the
    # argument merely NAMED, or bytes the argument merely ADDRESSED — so it is
    # not a computation on that argument.
    #
    # WITH A CONTROL THAT DISCRIMINATES. Without the rule, `out =
    # open(args.outfile, "w"); out.write("a constant banner")` would report
    # TWO findings, `open` and `file.write`, where only the first is earned:
    # nothing tainted is written. The control `out = open("/tmp/fixed.txt",
    # "w"); out.write(args.payload)` reports `file.write` and MUST keep
    # reporting it — there the tainted value reaches the write's own
    # argument.
    #
    # DERIVED FROM THE CATALOGUE, NOT CURATED. Every I/O primitive is already
    # enumerated per language; a hand-written list of "opening" calls would be
    # the second home for that fact and would be wrong the moment a row is
    # added. It costs nothing in recall where the far side is itself a source:
    # `resp = requests.get(url)` does not inherit `url`'s label; it carries
    # `untrusted_input` from the net_recv row, which is the more
    # accurate statement of what `resp` holds.
    _io_names = _io_primitive_names(language, include_community, io_names)

    # (symbol, line, consumed variable) -> variables that inherit from it.
    #
    # Variable-keying alone does NOT fix the conflation, and this is the half
    # that does. `path` genuinely IS defined at line 7, so separating the index
    # entries still leaves "which variable defined here inherits from
    # `server`?" unanswered — and the edge set cannot answer it. The statement's
    # own defines/uses can: `keep = str(server)` consumes `server`,
    # `path = name` does not.
    inherits: dict[tuple[str, int, str], set[str]] = defaultdict(set)
    for sym_id, statements in (stmt_defuse or {}).items():
        for line, defines, uses in statements:
            if not defines:
                continue
            if callee_names[(sym_id, line)] & _io_names:
                continue
            for used in uses:
                inherits[(sym_id, line, used)].update(defines)

    # ADR-0017 §4b declared summaries, QUALIFIED KEYS ONLY.
    # ``load_function_summaries`` also indexes every entry under its bare last
    # component (``console.log`` → ``log``); an entry is its own qualified key
    # exactly when the key equals ``summary.function``, so this filter drops
    # the alias index without re-deriving what the loader parsed. The aliases
    # are dangerous here specifically: a false "this callee terminates the
    # taint" removes a real finding, and ``log`` / ``map`` / ``filter`` /
    # ``parse`` collide with almost anything.
    if function_summaries is None:
        from .function_summaries import load_function_summaries
        function_summaries = load_function_summaries(
            include_community=include_community,
        )
    summaries = {
        k: v for k, v in function_summaries.items() if k == v.function
    }
    return _WalkIndexes(
        ddg_uses, defs_at, call_lines, callee_names, inherits, summaries, _io_names,
        edge_keys, calls_at,
    )


def propagate_taint_ddg(
    ddg_edges: list[DdgEdge],
    call_edges: list[dict[str, Any]],
    sources: list[TaintSource],
    sinks: list[TaintSink],
    sanitizers: list[TaintSanitizer],
    ddg_symbols: set[str] | None = None,
    ambiguous_names: frozenset[str] = frozenset(),
    language: str = "",
    function_summaries: dict[str, "FunctionSummary"] | None = None,
    stmt_defuse: dict[
        str, list[tuple[int, tuple[str, ...], tuple[str, ...]]]
    ] | None = None,
    forfeit_refutation: set[str] | None = None,
    credited_user_summaries: set[str] | None = None,
    refuted_flows: list["TaintFlowFinding"] | None = None,
    unaccounted_names: Mapping[str, AbstractSet[str]] | None = None,
    include_community: bool = True,
    return_spans: Mapping[str, Sequence[ReturnSpan]] | None = None,
    stmt_targets: Mapping[
        str, Sequence[tuple[int, tuple[Optional[str], ...]]]
    ] | None = None,
    parameter_seeds: Sequence[ParameterSeed] = (),
    exposure: "Mapping[str, DefinitionExposure] | None" = None,
    withheld_flows: list[WithheldFlow] | None = None,
    io_names: frozenset[str] | None = None,
) -> list[TaintFlowFinding]:
    """DDG-backed taint-flow propagation with mixed-coverage analysis.

    When DDG (data dependence graph) edges are available for a function,
    taint propagation uses variable-level precision instead of symbol-level
    BFS. For functions without DDG data, structural reachability bridges
    the gap.

    Algorithm (ADR-0017 §3a):
    1. Identify taint source call sites from call_edges.
    2. For source functions with DDG data: walk forward through DDG edges
       to see which variables carry taint.
    3. At call sites within DDG-analyzed functions, check if the callee
       is a sanitizer (transforms taint) or a sink (reports finding).
    4. For functions without DDG data on the path, fall back to structural
       reachability.

    Mixed-coverage verdict (ADR-0017 §3c-3d):
    - ``confidence="precise"`` only where the §3a walk actually confirmed a
      data dependence (``walk_verdict == "reached"``); DDG coverage at both
      ends is necessary, not sufficient (INV-sadah)
    - Everything else: ``confidence="approximate"``
    - Structural-only findings (no DDG anywhere): fall back entirely to
      ``propagate_taint_structural()``.

    Args:
        ddg_edges: DdgEdge objects from ``solve_reaching_defs()``.
        call_edges: Edge dicts with "src", "dst", "type" keys.
        sources: Taint source definitions.
        sinks: Taint sink definitions.
        sanitizers: Taint sanitizer definitions.
        ddg_symbols: Set of symbol IDs that have DDG analysis data.
            Functions in this set use DDG-precision; others use structural.
        ambiguous_names: Short names the catalog flags as ambiguous; a bare
            ambiguous callee with no usable module hint is not matched to a
            source/sink (WI-razol).
        return_spans: Each function's own return-statement line spans. With
            them a source whose value a function returns -- called on a
            return statement, or reaching one by the §3a walk -- is lifted
            into that function's callers (INV-komoj,
            :func:`_lift_returned_sources`).
        exposure: Per function, the definitions another name may reach
            (``RepoDdg.exposure``, WI-buzup). Handed to the §3a and barrier
            walks: a walk that relied on one may neither remove a flow nor
            earn ``sanitized`` (ADR-0017 §7b).
        withheld_flows: Optional out-param. A flow whose §3a walk was
            WITHHELD is appended here instead of being reported or removed.
        io_names: The I/O primitive names of the catalogue the run resolved
            (:func:`io_primitive_names`), which INV-fumod's inheritance rule
            and the return lift test a callee against; ``None`` loads the
            shipped catalogue (WI-tobit).

    Returns:
        List of TaintFlowFinding objects.
    """
    if not ddg_edges or not sources or not sinks:
        return []

    analyzed = ddg_symbols or set()

    (ddg_uses, defs_at, call_lines, callee_names, inherits, summaries,
     _io_names, edge_keys, calls_at) = _walk_indexes(
        ddg_edges, call_edges, stmt_defuse, language, include_community,
        function_summaries, io_names,
    )
    late_spans = _late_capture_spans(ddg_edges)

    # Index sinks and sanitizers by name (same as structural) — a list per
    # name so _lookup_named_entry can disambiguate by module/ambiguity.
    sink_by_callee = _build_callee_index(sinks)
    # ADR-0061 ruling 2 (WI-dikit): only a VOUCHED sanitizer is a barrier.
    sanitizers, withheld_callers = _withheld_sanitizer_callers(
        call_edges, sanitizers,
    )
    sanitizer_by_callee = _build_sanitizer_index_multi(sanitizers)

    # Build call-graph adjacency for structural fallback
    forward_adj, _reverse_adj = _build_adjacency(call_edges)

    # INV-fumod shape (b): the same two indexes the structural arm builds.
    # Built from ``call_edges`` because that is where the analyzer's env-read
    # and redirect edges live — ``ddg_edges`` carry def-use, not I/O meta.
    source_name_index, sink_name_index = _name_flow_indexes(call_edges)

    # Step 1: Find source call sites (module + ambiguous_names aware — WI-razol),
    # through the one helper the structural arm uses.
    source_callers = find_source_callers(call_edges, sources, ambiguous_names, language)

    # Step 2: Find sink call sites (module + ambiguous_names aware — WI-razol)
    sink_callers: dict[str, list[tuple[str, TaintSink]]] = defaultdict(list)
    sink_carriers: dict[tuple[str, str], tuple[Optional[str], ...]] = {}
    sink_site_lines: dict[tuple[str, str], list[int]] = {}
    for edge in call_edges:
        if not _is_taint_call_edge(edge):
            continue
        matched = _row_of(sink_by_callee, edge, ambiguous_names, language)
        if matched:
            # ``sink_site``, not ``site``: the call-line loop above binds
            # ``site`` to an ``int`` in this same function, so reusing the
            # name would give one variable two unrelated types and make mypy
            # report the membership test below as a non-overlapping container check
            # — i.e. as dead — when it is the deduplication this loop rests
            # on. The structural propagator's identical block keeps ``site``,
            # because there the name is not already taken.
            if not _sink_call_can_carry_taint(edge):
                # INV-fubag, through the SHARED predicate: the structural arm
                # applies the identical gate, and two copies of one question
                # drift apart.
                continue
            sink_site = (edge["dst"], matched)
            if sink_site not in sink_callers[edge["src"]]:
                sink_callers[edge["src"]].append(sink_site)
            _note_sink_site(edge, sink_carriers, sink_site_lines)

    # INV-sukoh, same as the structural arm: the parent attribute row and its
    # own slot family both match one ``sys.stdout.write(x)``. INV-hopib: and a
    # stream written through a sink call is reported by that call.
    _subsume_sink_sites(
        sink_callers, carriers=sink_carriers, site_lines=sink_site_lines,
    )

    # Step 3: Find sanitizer call sites — through the SHARED helper, so the
    # INV-finoh resolution-/kind-aware gate applies here too.
    #
    # An ungated copy matching on bare short name would do worse than miss
    # sanitizers: a phantom barrier PRUNES the walk, so an unrelated
    # unresolved `x.encrypt()` binding `Fernet.encrypt` would silently delete
    # a real flow — a false negative, the expensive direction for a security
    # tool.
    sanitizer_callers: dict[str, dict[str, list[TaintSanitizer]]] = (
        defaultdict(dict)
    )
    # (caller, input_taint) → the lines the barrier is called on, for WI-fasub's
    # same-function check. Collected by the shared registrar so it cannot
    # disagree with the barrier set above about what counts as a sanitizer.
    sanitizer_lines: dict[tuple[str, str], list[int]] = {}
    _register_sanitizer_callers(
        call_edges, sanitizer_by_callee, sanitizer_callers,
        sanitizer_lines=sanitizer_lines,
    )

    # INV-komoj: a source a function returns is a source in its callers. "The
    # return carries it" is asked of THE §3a WALK, with the function's return
    # lines as targets and its sanitizer lines as barriers; only ``True``
    # lifts. Forfeiture is not passed: it withholds ``False`` alone, and
    # ``False`` lifts nothing here -- the call is spelled ``... is True`` so
    # the INV-lupav contract guard sees the collapse.
    # The ordered defines per (function, line), for the received-position
    # seeds (INV-komoj, "WHICH RESULT CARRIES IT").
    defines_at: dict[tuple[str, int], list[tuple[str, ...]]] = defaultdict(list)
    for sym_id, statements in (stmt_defuse or {}).items():
        for line, defines, _uses in statements:
            if defines:
                defines_at[(sym_id, line)].append(defines)
    # WI-sitaf: the left-hand sides the extractor reported BY POSITION, which
    # answer for their line in place of ``defines`` (a blank keeps its slot).
    positions_at: dict[tuple[str, int], list[tuple[Optional[str], ...]]] = (
        defaultdict(list)
    )
    for sym_id, positional in (stmt_targets or {}).items():
        for line, targets in positional:
            positions_at[(sym_id, line)].append(targets)

    def _walk_reaches_return(
        fn: str, lines: list[int], targets: list[int], barriers: list[int],
        _label: str, received: Received,
    ) -> Optional[tuple[str, int]]:
        if fn not in analyzed:
            return None
        reached: list[tuple[str, int]] = []
        if _ddg_taint_reaches(
            fn, lines, targets, ddg_uses, callee_names, summaries,
            defs_at=defs_at, inherits=inherits,
            barrier_lines=frozenset(barriers),
            unaccounted=(unaccounted_names or {}).get(fn),
            seed_variables=_received_seeds(
                fn, lines, received, defines_at, positions_at,
            ),
            reached=reached,
        ) is True:
            return reached[0]
        return None

    def _walk_exposed_on_route(
        fn: str, lines: list[int], barriers: list[int], _label: str,
        received: Received,
    ) -> tuple[WithheldSite, ...]:
        # WI-zaboh: the same walk with NO targets runs to exhaustion, so
        # ``relied_on`` holds every exposed definition on the value's route.
        # Its answer is discarded; the INV-lupav gates are passed anyway, so
        # the refutation-gate contract reads it like every other site.
        if fn not in analyzed:  # pragma: no cover - the lift asked the walk first
            return ()
        relied_on: list[WithheldSite] = []
        _ddg_taint_reaches(
            fn, lines, [], ddg_uses, callee_names, summaries,
            defs_at=defs_at, inherits=inherits,
            barrier_lines=frozenset(barriers),
            forfeit_refutation=fn in (forfeit_refutation or set()),
            unaccounted=(unaccounted_names or {}).get(fn),
            seed_variables=_received_seeds(
                fn, lines, received, defines_at, positions_at,
            ),
            exposure=(exposure or {}).get(fn),
            relied_on=relied_on,
        )
        return tuple(relied_on)

    tentative_lifts: dict[int, TentativeLift] = {}
    source_entries = _lift_returned_sources(
        source_callers, call_edges, return_spans or {},
        io_names=_io_names, sanitizer_lines=sanitizer_lines,
        reaches_return=_walk_reaches_return,
        exposed_on_route=_walk_exposed_on_route,
        tentative=tentative_lifts,
        alias_names=lambda fn, names: _alias_group(
            names, (stmt_defuse or {}).get(fn, ()),
            lambda line: bool(callee_names.get((fn, line))),
        ),
    )
    # WI-sosov: a request handler's request PARAMETER, seeded without a call
    # edge. Each seed enters the loop as an entry whose "callee" is a pseudo
    # id no edge carries, so every per-call index answers empty for it; the
    # walk takes its line and its variable from the seed instead. Only a
    # handler the DDG walked can be seeded: the structural fallback below is
    # reachability from the handler, which would taint everything it reaches.
    param_seed_by_callee: dict[str, ParameterSeed] = {}
    source_entries = list(source_entries)
    for seed in parameter_seeds:
        if seed.handler not in analyzed:
            continue
        pseudo = f"{seed.handler}#parameter:{seed.parameter}"
        param_seed_by_callee[pseudo] = seed
        source_entries.append((seed.handler, pseudo, seed.source, (), None))

    findings: list[TaintFlowFinding] = []

    for entry_index, (
        caller_id, source_callee_id, taint_source, returned_by, received,
    ) in enumerate(source_entries):
        taint_label = taint_source.taint_label
        # WI-zaboh: a tentative lift's flows are withheld, never reported.
        tentative_lift = tentative_lifts.get(entry_index)
        # Seed selection mirrors the structural pass — see propagate_taint_structural.
        seed_id = (
            source_callee_id
            if taint_source.start_at == "callee"
            else caller_id
        )
        # The function the source is called FROM, which is what the DDG is
        # keyed on. This is ``caller_id`` regardless of ``start_at``: a
        # ``callee`` seed relocates where the BFS begins, not where the call
        # physically occurs.
        source_fn = caller_id
        source_call_lines = call_lines.get((caller_id, source_callee_id), [])
        param_seed = param_seed_by_callee.get(source_callee_id)
        if param_seed is not None:
            # The parameter is defined at the handler's own line; that is the
            # "source call line" the walk seeds from.
            source_call_lines = [param_seed.line]
        fn_has_ddg = source_fn in analyzed
        # INV-komoj: a lifted entry seeds only the variables its call defines
        # at the positions the callee returned the value in; ``None`` (every
        # direct read) seeds every variable the source call line defines.
        entry_seeds = (
            frozenset({param_seed.parameter})
            if param_seed is not None
            else _received_seeds(
                source_fn, source_call_lines, received, defines_at, positions_at,
            )
        )

        # Structural BFS for reachability (used for mixed-coverage), through
        # the SHARED helper, so this pass and the structural one cannot drift
        # on the sanitizer barrier — a barrier meaning one thing in Python and
        # another in Go.
        (
            reachable, parent, sanitized_reachable, sanitized_parent,
            barrier_sanitizers,
        ) = _reachability_past_sanitizers(
            seed_id, taint_label,
            _adjacency_past_the_returning_call(
                forward_adj, caller_id, source_callee_id, returned_by,
                call_lines,
            ),
            sanitizer_callers,
        )

        # Check sinks
        for sink_node, sink_callee_id, taint_sink in _iter_sink_sites(
            sink_callers,
        ):
            # INV-lozat: one call is not a source->sink pair with itself. This
            # is NOT the §3a walk refuting -- that walk removes only on its own
            # `refuted` verdict, and its `sink_before_source` blocker stays
            # recorded, never acted on.
            # A parameter is not a call: it cannot be the sink's own call,
            # even on a one-line handler whose sink sits on the same line.
            if param_seed is None and _source_and_sink_are_one_call(
                caller_id, sink_node, source_callee_id, sink_callee_id,
                call_lines,
            ):
                continue
            # INV-fumod shape (b), the SECOND home of this question. A language
            # with no DDG still reaches findings through this arm (bash reports
            # analysis_method "structural" with walk "unavailable" from here),
            # so the gate must sit here as well as in the structural
            # propagator.
            if not _source_names_can_reach_sink(
                source_name_index.get((caller_id, source_callee_id)),
                sink_name_index.get((sink_node, sink_callee_id)),
            ):
                continue
            is_sanitized = False
            # INV-pojib: the sanitizer the DDG arm credited, if that is the arm
            # that fired. Reset per sink site, because two sinks in one function
            # can be adjudicated differently.
            ddg_barrier: list["TaintSanitizer"] = []
            if sink_node not in reachable:
                if sink_node not in sanitized_reachable:
                    continue
                is_sanitized = True

            # ADR-0017 §3a. The DDG can adjudicate exactly one shape: a sink
            # called in the SAME function as the source, where that function
            # has reaching-definition coverage. There the walk is authoritative
            # and may REMOVE a flow — structural reachability is trivially true
            # for such a pair (the two callers are the same symbol), so it has
            # no way to tell "the source's value is passed to the sink" apart
            # from "both happen to be called here".
            #
            # For every other shape — different functions, or no coverage —
            # the DDG has nothing to say, because it is intraprocedural. Those
            # keep call-graph reachability and are labelled as such. Silently
            # dropping them would convert ADR-0017 §7b's declared limitation
            # into false negatives, the expensive direction for a security
            # tool.
            # TWO SOUNDNESS GUARDS, both of which exist because the walk may
            # only REFUTE a flow on positive evidence. Neither is tuning; each
            # prevents a false negative on real code, and a false negative is
            # the expensive direction for a security tool.
            #
            # (1) The source's value must actually be tracked. If the DDG
            #     recorded no use of whatever the source call defines, we know
            #     nothing about where that value went — absence of evidence,
            #     not evidence of absence. If the CFG does not record the
            #     construct that binds the value (e.g. an unrecorded range
            #     clause in `for _, v := range os.Environ()`),
            #     `v` has no definition in the DDG at all, and without this
            #     guard the walk would "prove" a literal `fmt.Println(v)` on
            #     the next line unreachable.
            #
            # (2) Some sink call site must come after a source call site.
            #     ``call_lines`` holds every recorded line of the pair
            #     (``_edge_call_sites``), and the walk follows uses forward by
            #     line, so it cannot see a value reach a sink at or before the
            #     source: a loop back-edge, or the source nested in the sink's
            #     own arguments. Finding no dependence to such a site proves
            #     nothing, so the walk does not run and the row records
            #     ``sink_before_source`` or ``sink_on_source_line``. EXCEPT a
            #     sink inside a nested function that runs later and that a
            #     definition on or after a source line reaches through a
            #     late-capture edge (WI-tivok, :func:`_sink_runs_after_source`):
            #     the walk follows that edge, so its answer is earned there.
            adjudicated = False
            # INV-zidur. ``adjudicated`` is the CONFIRMATION question and stays
            # a bool because every consumer of it below asks exactly that. It is
            # deliberately NOT the removal question: removal reads ``verdict``
            # further down, so that ``False`` and ``None`` stay distinguishable
            # right up to the point one of them acts. The
            # walk's raw three-valued answer, and whether it ran at all, are
            # kept alongside so the label can say which of the three
            # non-confirming outcomes this was.
            walk_result: bool | None = None
            # WI-buzup: the exposed definitions a would-be refutation rested on.
            withheld_sites: list[WithheldSite] = []
            walk_ran = False
            blocked_by = ""
            if not fn_has_ddg:
                pass
            elif sink_node != source_fn:
                # §3a is intraprocedural by construction. This is the
                # blocker §4 function summaries exist to lift (history:
                # WI-kabif).
                blocked_by = WALK_BLOCKED_CROSS_FUNCTION
            elif not source_call_lines:
                blocked_by = WALK_BLOCKED_NO_SOURCE_CALL_LINE
            if fn_has_ddg and sink_node == source_fn and source_call_lines:
                sink_call_lines = call_lines.get(
                    (sink_node, sink_callee_id), [],
                )
                source_tracked = any(
                    defs_at.get((source_fn, line)) for line in source_call_lines
                )
                # A parameter precedes every statement of its function, the
                # one on its own line included (a one-line arrow handler).
                # A sink in a closure that runs later is not "before" a source
                # whose value reaches it late (WI-tivok).
                sink_after_source = any(
                    sink_line > source_line
                    or (param_seed is not None and sink_line == source_line)
                    for sink_line in sink_call_lines
                    for source_line in source_call_lines
                ) or _sink_runs_after_source(
                    sink_call_lines, source_call_lines,
                    late_spans.get(source_fn, ()),
                )
                if not sink_call_lines:
                    blocked_by = WALK_BLOCKED_NO_SINK_CALL_LINE
                elif not source_tracked:
                    blocked_by = WALK_BLOCKED_SOURCE_NOT_TRACKED
                elif not sink_after_source:
                    blocked_by = (
                        WALK_BLOCKED_SOURCE_LINE_SINK
                        if set(sink_call_lines) & set(source_call_lines)
                        else WALK_BLOCKED_SINK_BEFORE_SOURCE
                    )
                if sink_call_lines and source_tracked and sink_after_source:
                    # ADJUDICATING, NOT CONFIRM-ONLY (WI-kabif). ``None``
                    # (escaped) and ``False`` (exhausted) are not alike: the
                    # first is ignorance and keeps the flow, the second is
                    # positive evidence of NO dependence and REMOVES it below.
                    # That asymmetry is why ``walk_verdict_for`` carries two
                    # names for the two negatives.
                    walk_ran = True
                    # INV-lupav L2 APPLIES HERE. The rule is that a site which
                    # CONSUMES the walk's ``False`` must pass the forfeit gate;
                    # a site that COLLAPSES it with ``is True`` need not,
                    # because ``False`` is then indistinguishable from
                    # ``None``. This site consumes: ``walk_verdict`` distinguishes
                    # ``refuted`` from ``escaped``, so an UNEARNED ``False``
                    # — the walk exhausted only because a later use sits in a
                    # construct the extractor does not model — would be
                    # published as "the walk looked everywhere and found
                    # nothing", which is exactly the claim INV-lupav says is not
                    # earned. Forfeiting downgrades it to ``None`` and the
                    # finding reads ``escaped``, which is the true statement.
                    #
                    # ``test_taint_refutation_gate_contract`` asserts this
                    # pairing structurally.
                    walk_result = _ddg_taint_reaches(
                        source_fn, source_call_lines, sink_call_lines,
                        ddg_uses, callee_names, summaries,
                        exposure=(exposure or {}).get(source_fn),
                        withheld=withheld_sites,
                        defs_at=defs_at, inherits=inherits,
                        forfeit_refutation=(
                            source_fn in (forfeit_refutation or set())
                        ),
                        credited_user_summaries=credited_user_summaries,
                        unaccounted=(unaccounted_names or {}).get(source_fn),
                        seed_variables=entry_seeds,
                        # WI-jusoj (b): the source line is a use line too.
                        source_line_escapes=_source_line_escapes(
                            caller_id, source_callee_id, source_call_lines,
                            calls_at, edge_keys, summaries,
                        ),
                    )
                    adjudicated = walk_result is True

                    # WI-fasub: a sanitizer in the SAME function as the source.
                    #
                    # The BFS barrier cannot see this one. It exempts the seed —
                    # it must, since the seed is the taint origin and has to
                    # stay reachable — and a barrier called FROM the seed
                    # function is therefore never consulted, so
                    # `encrypt-then-write in one function`, an entirely ordinary
                    # shape, would report a violation about code that visibly
                    # sanitizes. Call-graph reachability cannot fix that at any
                    # price: both calls have the same caller, so the graph is
                    # identical whichever order they occur in. Statement
                    # ordering is the only thing that can answer it, which is
                    # why this lives here and NOT in the shared barrier helper.
                    #
                    # TWO WALKS, AND BOTH HALVES ARE LOAD-BEARING. Marking a
                    # flow sanitized suppresses it from a claim's violation set,
                    # so it needs positive evidence exactly as §3a's removal arm
                    # does. `adjudicated` says a data route source→sink exists;
                    # the guarded walk says no such route AVOIDS the barrier,
                    # with every step accounted for. Only `False` — exhausted,
                    # nothing unexplained — earns the label. `None` means the
                    # value escaped tracked ground on some route, and "I lost
                    # track of it" is not "you protected it" (L58 applied to
                    # sanitization rather than to removal).
                    barrier_sites = sanitizer_lines.get(
                        (source_fn, taint_label), [],
                    )
                    #
                    # ``or``, never a plain assignment: ``is_sanitized`` may
                    # already be True from the call-graph barrier (a ``callee``
                    # seed puts the source's own function downstream of the
                    # seed, so it can reach this line via
                    # ``sanitized_reachable``). This check ADDS a way to earn
                    # the label and must never take one away.
                    #
                    # WI-joluk, ON BOTH ARMS: both pass the forfeit gate and
                    # the contract test requires it. HERE a `False` earns
                    # `sanitized` and a sanitized flow is dropped from the
                    # claim's violation set — so a `False` from a function the
                    # extractor did not fully see suppresses a real violation.
                    # Forfeiting downgrades that to `None`, which produces
                    # strictly FEWER suppressions and therefore strictly MORE
                    # surviving violations: the safe direction.
                    if adjudicated and barrier_sites:
                        # WI-buzup, ON THIS ARM TOO: a barrier walk that
                        # relied on a definition another name may reach
                        # returns ``None``, so the alias route is never
                        # credited as protected.
                        ddg_sanitized = _ddg_taint_reaches(
                            source_fn, source_call_lines, sink_call_lines,
                            ddg_uses, callee_names, summaries,
                            exposure=(exposure or {}).get(source_fn),
                            defs_at=defs_at, inherits=inherits,
                            barrier_lines=frozenset(barrier_sites),
                            forfeit_refutation=(
                                source_fn in (forfeit_refutation or set())
                            ),
                            credited_user_summaries=credited_user_summaries,
                            unaccounted=(
                                unaccounted_names or {}
                            ).get(source_fn),
                            seed_variables=entry_seeds,
                            source_line_escapes=_source_line_escapes(
                                caller_id, source_callee_id, source_call_lines,
                                calls_at, edge_keys, summaries,
                            ),
                        ) is False
                        # THIS ARM DECIDES THE SAME-FUNCTION SHAPE (INV-pojib):
                        # `os.remove(launder(os.environ["API_KEY"]))` puts the
                        # sanitizer in the seed function, which the call-graph
                        # barrier exempts by design, so the sanitizer must be
                        # attributed here as well as on the other arm.
                        #
                        # ``sanitizer_callers`` is read rather than a second
                        # line->sanitizer map being built: the registrar keys it
                        # by the SAME (caller, input_taint) pair as
                        # ``sanitizer_lines``, so the identity is already here
                        # and a parallel map could only drift from it (L53).
                        if ddg_sanitized:
                            ddg_barrier = sanitizer_callers.get(
                                source_fn, {},
                            ).get(taint_label, [])
                        is_sanitized = is_sanitized or ddg_sanitized

            # The label records what actually decided inclusion (INV-sadah):
            # "precise" is earned only where the walk confirmed a dependence.
            #
            # The ``fn_has_ddg`` arm is INV-karud clause (a3). "The walk ran
            # and did not confirm" (``ddg_mixed``) and "no reaching-def data
            # existed, so no walk was possible" (``structural``) are different
            # facts. The choice of propagator is made once for the whole repo
            # (``commands/verify_claims.py``: ``if ddg_edges:``), so labelling by propagator
            # would make a JavaScript flow ``ddg_mixed`` or ``structural``
            # depending on whether the repo also held a Python file. Deciding
            # it here, on whether the DDG actually covered the source
            # function, makes the label a property of the flow.
            #
            # The WALK'S OWN RESULT is carried beside the method (INV-zidur).
            # ``method`` is derived from the verdict rather than recomputed, so
            # the coarse name and the fine one cannot disagree, and the coarse
            # name keeps its published meaning (docs/measurements/0006).
            verdict = walk_verdict_for(
                walk_result, ran=walk_ran, covered=fn_has_ddg,
            )
            if walk_result is None and withheld_sites:
                # WI-buzup: ``None`` only because of exposure, which the walk
                # hands out only when nothing escaped -- not ``escaped``.
                verdict = WALK_VERDICT_WITHHELD
            method = method_for_walk_verdict(verdict)
            confidence = (
                "precise" if verdict == WALK_VERDICT_REACHED
                else "approximate"
            )

            path = _reconstruct_path(
                {**parent, **sanitized_parent} if is_sanitized else parent,
                seed_id, sink_node,
            )
            sanitized_by, sanitized_by_user = _attribute_sanitizers(
                path, barrier_sanitizers,
            ) if is_sanitized else ((), ())
            # The call-graph barrier is EXEMPT inside the seed function, so a
            # same-function sanitizer is credited only by the DDG arm above and
            # leaves ``_attribute_sanitizers`` with nothing to report -- the
            # ``os.remove(launder(...))`` shape -- so both arms attribute.
            if is_sanitized and not sanitized_by and ddg_barrier:
                sanitized_by = tuple(b.qualified_name for b in ddg_barrier)
                sanitized_by_user = tuple(
                    b.qualified_name for b in ddg_barrier if b.user_supplied
                )

            # ADR-0017 §3a REMOVAL AUTHORITY (WI-kabif + WI-joluk).
            #
            # ``refuted`` is the ONLY verdict that may remove a flow, and
            # it means something narrow: the walk seeded on a definition the
            # DDG actually recorded, followed every route out of it, and every
            # route ended somewhere ACCOUNTED FOR -- a §4 terminating summary
            # or a barrier -- without ever reaching a sink argument.
            # ``escaped`` (the value went into a container, a field, a closure,
            # or a callee nothing is declared about) is IGNORANCE and keeps its
            # flow; ``not_attempted`` never ran.
            #
            # THREE THINGS KEEP THIS EARNED, EACH INDIVIDUALLY LOAD-BEARING.
            # (1) WI-joluk's forfeit gate has already downgraded any ``False``
            # from a function whose CFG missed a call node in its body, so an
            # exhausted walk over a demonstrably incomplete graph never arrives
            # here. (2) ``_summary_terminates`` is a conjunction in which any
            # doubt reads as "no", so an unmodelled callee escapes rather than
            # terminating. (3) The walk is intraprocedural, so "every route" is
            # a claim about one function body, not about the program.
            #
            # WHAT ALIASING DOES HERE. ADR-0017 §7b excludes alias analysis, so
            # a walk that relied on a definition another name may reach (an
            # in-place store, a definition reading its own target, an address
            # taken, a closure capture) never arrives here: it is WITHHELD
            # above (WI-buzup). Removal rests on walks over fresh values only.
            # Do not widen what may remove a flow without an owner decision
            # (WI-kabif).
            #
            # The ``refuted`` class grows as escape sites close, which is why
            # ``refuted_flows`` exists -- a removal nobody can count is a
            # security tool deleting findings in silence.
            # WITHHELD (ADR-0017 §7b, WI-buzup): exhausted, but over a definition
            # a name the walk does not follow may reach. Not removed -- the
            # route through that name cannot be ruled out -- and not reported,
            # since no route to the sink was found. Diverted, and the claim
            # it would have cleared reads inconclusive instead.
            if verdict == WALK_VERDICT_WITHHELD:
                if withheld_flows is not None:
                    withheld_flows.append(WithheldFlow(
                        taint_label=taint_label,
                        sink_zone=taint_sink.zone,
                        source_symbol=seed_id,
                        function=source_fn,
                        source=_qualify(taint_source.module, taint_source.name),
                        sink=_qualify(taint_sink.module, taint_sink.name),
                        site=withheld_sites[0],
                    ))
                continue
            if verdict == WALK_VERDICT_REFUTED:
                if refuted_flows is not None:
                    refuted_flows.append(TaintFlowFinding(
                        taint_label=taint_label,
                        source_symbol=seed_id,
                        source_primitive=taint_source.name,
                        source_module=taint_source.module,
                        source_boundary=taint_source.source_boundary,
                        sink_symbol=sink_callee_id,
                        sink_primitive=taint_sink.name,
                        sink_module=taint_sink.module,
                        sink_zone=taint_sink.zone,
                        # WI-bulag: carried, never recomputed at the walk.
                        resource_naming_only=taint_sink.resource_naming_only,
                        trusted_sink=taint_sink.trusted,
                        sink_call_sites=((sink_node, sink_callee_id),),
                        sink_carriers=_named_carriers(
                            sink_carriers.get((sink_node, sink_callee_id), ()),
                        ),
                        sanitized=is_sanitized,
                        sanitized_by=sanitized_by,
                        sanitized_by_user_supplied=sanitized_by_user,
                        confidence=confidence,
                        analysis_method=method,
                        walk_verdict=verdict,
                        path=path,
                        source_returned_by=returned_by,
                    ))
                continue
            if tentative_lift is not None:
                # WI-zaboh. The route rests on the helper returning a value
                # only a name the walk does not follow may hold: not a finding,
                # not nothing. Withheld, so a claim it would have violated
                # reads inconclusive. A sanitized route violates nothing.
                if not is_sanitized and withheld_flows is not None:
                    withheld_flows.append(WithheldFlow(
                        taint_label=taint_label,
                        sink_zone=taint_sink.zone,
                        source_symbol=seed_id,
                        function=tentative_lift.function,
                        source=_qualify(taint_source.module, taint_source.name),
                        sink=_qualify(taint_sink.module, taint_sink.name),
                        site=tentative_lift.site,
                        returned=True,
                    ))
                continue

            findings.append(TaintFlowFinding(
                taint_label=taint_label,
                source_symbol=seed_id,
                source_primitive=taint_source.name,
                source_module=taint_source.module,
                source_boundary=taint_source.source_boundary,
                sink_symbol=sink_callee_id,
                sink_primitive=taint_sink.name,
                sink_module=taint_sink.module,
                sink_zone=taint_sink.zone,
                        # WI-bulag: carried, never recomputed at the walk.
                        resource_naming_only=taint_sink.resource_naming_only,
                        trusted_sink=taint_sink.trusted,
                sink_call_sites=((sink_node, sink_callee_id),),  # INV-kakad
                sink_carriers=_named_carriers(
                    sink_carriers.get((sink_node, sink_callee_id), ()),
                ),
                sanitized=is_sanitized,
                sanitized_by=sanitized_by,
                sanitized_by_user_supplied=sanitized_by_user,
                confidence=confidence,
                analysis_method=method,
                walk_verdict=verdict,
                walk_blocked_by=(
                    blocked_by
                    if verdict == WALK_VERDICT_NOT_ATTEMPTED else ""
                ),
                path=path,
                source_returned_by=returned_by,
                source_parameters=(
                    (_qualify(taint_source.module, taint_source.name),)
                    if param_seed is not None else ()
                ),
            ))

    # INV-karud. This arm emits all three methods, and the collapse is
    # method-aware: ``ddg`` findings pass through with their pair claim intact
    # because the walk actually confirmed a dependence for them.
    return collapse_unadjudicated_flows(
        _name_withheld(findings, withheld_callers),
    )
