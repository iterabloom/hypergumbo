# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo verify-claims``: check a claims file against a survey.

``cmd_verify_claims`` loads the claims, checks the shape of the map, loads the
catalogues, propagates taint per language and reports the verdicts.

I/O overlays are stacked by :mod:`.io_catalogs`.
Taint claims run per language over the
DDG-backed or structural propagator. A taint-blindness check (a language with
no catalogue, a catalogued language that emitted no call edges, or calls into
modules the I/O catalogue cannot adjudicate) supplies the reason the verdict
layer uses to report a would-be ``confirmed`` as ``inconclusive``. The exit code (``verify_claims.EXIT_*``) is 0 when every
claim is confirmed, 1 when any is violated, 2 for bad input refused before
any verdict (an empty claims file included), 3 when any is
``confirmed_with_caveats`` and none violated or inconclusive, and 4 when any
is inconclusive and none violated; 70, 74, 75, 130 and 141 come from ``main``.
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, TYPE_CHECKING

from ..catalogue_home import user_channel_files
from ..cli_arguments import _reject_unknown_choice
from ..construction import construction_calls
from ..supply_chain import collect_first_party_package_names
from ..yaml_catalogs import CatalogueError
from .io_boundaries import _rehydrate_io_boundary_edges
from .io_catalogs import (
    _loaded_catalogue_files,
    _partition_community_overlays,
    _resolve_io_catalogs,
    _split_named_taint_files,
)
from .output import _read_view_wants_json, add_schema_envelope
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)
from .taint_coverage import (
    _build_ddg_for_verify_claims,
    _census_languages,
    _higher_fidelity_backends_available,
    _languages_a_flow_can_be_in,
    _sink_zone_gaps,
    _taint_blind_reason,
    _taint_census_edges,
    _uncatalogued_code_languages,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..dataflow_scope import LanguageDataflowScope, SanitizerScope
    from ..taint import TaintSanitizer, TaintSink, TaintSource


#: The behavior-map record lists ``verify-claims`` walks, and whether a null
#: value means "absent" or is refused. Only ``request_ingress`` is read with
#: a fallback (``ingress_candidates``' ``isinstance`` test, an older map's
#: absent key); ``nodes``, ``edges`` and ``entrypoints`` are iterated as
#: read, so a null there would crash the loop.
_VERIFY_CLAIMS_MAP_RECORD_LISTS: tuple[tuple[str, bool], ...] = (
    ("nodes", False),
    ("edges", False),
    ("entrypoints", False),
    ("request_ingress", True),
)

#: The record fields ``verify-claims`` reads, and the type each must have.
#: Each one, given another type, crashes the loop that reads it into
#: ``main``'s internal-error net (history: WI-nidun). Fields no reader trips on (``confidence``,
#: ``is_resolved``, ``line``, ...) are not listed, so a map is not refused for
#: a field nothing reads. ``origin`` is not listed either, though a number
#: there crashes: ``Symbol.origin`` is a string, a written map holds a list
#: (``["php"]``), and no single type describes both. Null is "absent" for every one of them, as the
#: readers already treat it. ``dst_ref``'s own three fields are checked in
#: :func:`_verify_claims_record_field_error`, because ``ExternalRef.from_dict``
#: indexes them.
_VERIFY_CLAIMS_RECORD_FIELDS: Dict[str, tuple[tuple[str, type], ...]] = {
    "nodes": (("id", str), ("name", str), ("kind", str), ("language", str),
              ("path", str), ("meta", dict), ("span", dict)),
    "edges": (("src", str), ("dst", str), ("type", str), ("meta", dict),
              ("dst_ref", dict)),
    "entrypoints": (("symbol_id", str), ("kind", str), ("label", str)),
    "request_ingress": (("symbol_id", str), ("kind", str), ("label", str)),
}

_DST_REF_FIELDS: tuple[str, ...] = ("lang", "module_path", "name")


def _type_described(expected: type) -> str:
    return "a string" if expected is str else "an object"


def _verify_claims_record_field_error(
    key: str, index: int, record: Dict[str, Any],
) -> Optional[str]:
    """Why one record of ``key`` cannot be read, or ``None`` (WI-nidun)."""
    where = f"{key}[{index}]"
    for field, expected in _VERIFY_CLAIMS_RECORD_FIELDS[key]:
        value = record.get(field)
        if value is not None and not isinstance(value, expected):
            return (f"not a usable behavior map: '{where}.{field}' must be "
                    f"{_type_described(expected)}, got {type(value).__name__}")
    dst_ref = record.get("dst_ref") if key == "edges" else None
    if dst_ref:
        for field in _DST_REF_FIELDS:
            value = dst_ref.get(field)
            if not isinstance(value, str):
                return (f"not a usable behavior map: '{where}.dst_ref.{field}' "
                        f"must be a string, got {type(value).__name__}")
    return None


def _verify_claims_map_shape_error(behavior_map: Dict[str, Any]) -> Optional[str]:
    """Why ``behavior_map``'s record lists cannot be walked, or ``None``.

    ``load_substrate`` checks that a ``--input`` file is a JSON object with a
    ``nodes`` key; it does not look inside. A record list of the wrong type
    (``"edges": 5``) or a record that is not an object (``"nodes": [5]``)
    would crash the first loop that reads it into ``main``'s internal-error
    net (exit 70) instead of being refused as bad input (exit 2) (history:
    WI-tajup). Checked here, for this command only, rather than
    in ``load_substrate``: every other ``--input`` consumer keeps its current
    behaviour.

    The fields inside each record that the command reads are checked too
    (:data:`_VERIFY_CLAIMS_RECORD_FIELDS`, WI-nidun): an edge whose ``src``
    is a number, a ``meta`` that is a string, a ``language`` that is a list
    would each crash into the internal-error net. The message names the record
    and the field. A field nothing reads is not checked; that would be a
    schema validation, which a 300 MB map does not need to pass to be read.
    """
    for key, null_is_absent in _VERIFY_CLAIMS_MAP_RECORD_LISTS:
        if key not in behavior_map:
            continue
        records = behavior_map[key]
        if records is None and null_is_absent:
            continue
        if not isinstance(records, list):
            return (f"not a usable behavior map: '{key}' must be a list, got "
                    f"{type(records).__name__}")
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                return (f"not a usable behavior map: '{key}[{index}]' must be "
                        f"an object, got {type(record).__name__}")
            field_error = _verify_claims_record_field_error(key, index, record)
            if field_error is not None:
                return field_error
    return None


def _show_security_topic(topic: "str | None") -> "int | None":
    """``verify-claims --show [TOPIC]``: print a shipped document, or decline.

    ``None`` when the flag was not given, so the command goes on. An empty
    topic lists the topics (exit 0); an unknown one is refused like any other
    enumerable value (exit 2). Nothing here reads the repository, the claims
    file or the network: the documents ship inside the package, which is the
    point, since the pages under ``docs/`` are not in a ``pip install``.
    """
    if topic is None:
        return None
    from ..security_help import SHOW_TOPIC_SUMMARY
    from ..security_show import SHOW_TOPICS

    if topic == "":
        width = max(len(name) for name in SHOW_TOPICS)
        print("verify-claims --show TOPIC prints one of:")
        for name, summary in SHOW_TOPIC_SUMMARY.items():
            print(f"  {name.ljust(width)}  {summary}")
        return 0
    rejected = _reject_unknown_choice(
        topic, frozenset(SHOW_TOPICS), subcommand="verify-claims",
        noun="--show topic", list_valid=True,
    )
    if rejected is not None:
        return rejected
    text = SHOW_TOPICS[topic]()
    # A shipped file is printed byte for byte, so a redirect reproduces it.
    print(text, end="" if text.endswith("\n") else "\n")
    return 0


@_restores_declaration
def cmd_verify_claims(args: argparse.Namespace) -> int:
    """Verify security claims against I/O boundary map and taint flow.

    Loads claims from a YAML file, computes the I/O boundary map, runs
    taint-flow analysis if needed, and checks each claim. Supports boundary
    constraints (ADR-0016) and taint-flow constraints (ADR-0017).

    Exit codes (WI-tajup; the table lives in ``verify_claims``): 0 every
    claim confirmed; 1 at least one violated; 2 bad input; 3 at least one
    ``confirmed_with_caveats`` (and none violated or inconclusive); 4 at least
    one inconclusive (and none violated). EVERY refusal of input below exits
    ``EXIT_BAD_INPUT`` before a verdict exists -- the claims file (an empty
    one included), the ``--input`` map, a catalogue -- either returned here or
    raised as ``SubstrateError`` / ``CatalogueError``, which ``main`` maps to
    2, so no bad input can read as a verdict.

    Built-in trust zones: the ``AUTO_SINK_ZONE_MAP`` zones in ``taint.py``
    (``host_fs``, ``subprocess``, ``network``, ``host_env``, ``ipc``,
    ``browser_storage``, ``database``, ``logging``, ...) plus ADR-0060's
    ``code_execution`` and ``dom_injection``; a user sink catalogue may add
    its own (``relay`` is PlazaFlow's). Built-in taint labels: ``host_secret``,
    ``host_description``, ``untrusted_input``, ``plaintext``, ``key_material``,
    ``ciphertext``, ``derived_key``. The source and sink catalogs are derived
    automatically from ``io_primitives/*.yaml`` (every write-side primitive is
    a sink at ``trust_level=untrusted``; ``env_read``, ``host_info_read``,
    ``net_recv``, ``ipc_recv``, ``db_read``, ``navigation_read``,
    ``command_line_read`` are sources; a ``command_line_read`` flow -- argv,
    which the launcher chose -- is set aside and counted per verdict in
    ``command_line_flows`` unless the claim's ``taint_flow`` sets
    ``include_command_line: true``, WI-zidam). ``host_description``
    is NOT a weaker ``host_secret``: it is a different fact, and a claim naming
    one does not match flows carrying the other (INV-tutar). YAML files under ``taint_sources/`` and
    ``taint_sanitizers/`` contribute cryptographic labels and sanitizer
    transforms that the auto-layer cannot express, and ``taint_sinks/``
    ships the sinks that are not I/O boundaries (``code_execution``,
    ``dom_injection``; ADR-0060).

    Project-local catalogs (WI-votan): the ``--taint-sources``,
    ``--taint-sinks``, and ``--taint-sanitizers`` flags each accept a YAML
    file or a directory of YAMLs and are repeatable; the claims YAML may
    carry the same paths under a top-level ``extra_catalogs:`` key with
    ``sources``/``sinks``/``sanitizers`` sub-lists (paths resolve relative
    to the claims-file directory).  User entries whose
    ``(module, name, kind)`` triple matches an auto-derived or built-in
    source/sink replace it; user sanitizers concatenate.  This is the
    supported extension point for declaring project-specific trust zones,
    declaring a sink ``trust_level: trusted`` when it is safe in context (its
    flows are excluded and disclosed per verdict in ``trusted_sink_flows``,
    WI-lukoz), or adding
    a domain-specific taint source label.
    """
    shown = _show_security_topic(getattr(args, "show", None))
    if shown is not None:
        return shown
    repo_root = Path(args.path).resolve()
    # The names this repo publishes itself under, read from its own
    # manifests (INV-vivok). Computed once here — the only layer holding ``repo_root`` —
    # and threaded to both coverage call sites, the way
    # ``higher_fidelity_available`` already is.
    first_party_packages = collect_first_party_package_names(repo_root)

    from ..verify_claims import (
        EXIT_BAD_INPUT,
        VERIFY_CLAIMS_SCHEMA_VERSION,
        ClaimsFileError,
        ScopedBlindness,
        compute_boundary_coverage,
        ecosystem_stamp_lookup,
        exit_code_for_verdicts,
        ingress_candidates,
        load_claims,
        unseeded_ingress_handlers,
        untyped_receiver_sink_zones,
        verify_claims as _verify,
    )

    # ``--claims`` is checked here and not by argparse, so that ``--show``
    # needs no claims file. Same exit code argparse gave: 2.
    if not getattr(args, "claims", None):
        print(
            "hypergumbo verify-claims: error: --claims FILE is required "
            "(`verify-claims --show example-claims > claims.yaml` writes a "
            "starter file).",
            file=sys.stderr,
        )
        return EXIT_BAD_INPUT
    claims_path = Path(args.claims)

    if not claims_path.exists():
        print(f"Error: Claims file not found: {claims_path}", file=sys.stderr)
        return EXIT_BAD_INPUT

    # Load gate (META-jurig): malformed / typo'd / unknown-vocabulary claims
    # surface as a clean bad-input error rather than a raw traceback
    # (INV-zurih / WI-fuhaf) or a silent false "confirmed" (INV-gobob /
    # WI-ruzib / WI-bopoz). 2, not 1 (a real violation) nor 4 (an analysis
    # that could not decide).
    try:
        claims = load_claims(claims_path)
    except ClaimsFileError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    if not claims:
        # An empty file, ``{}``, ``claims: null``, ``claims: []`` or no
        # ``claims:`` key is bad input: answering 0 would let a gate pointed
        # at the wrong file pass having checked nothing (history: WI-nidun).
        # ``load_claims`` still returns [] for it: the file is well formed,
        # and the refusal is the command's, not the loader's.
        print(
            f"Error: claims file {claims_path} has no claims to check: add "
            f"at least one entry under 'claims:'.",
            file=sys.stderr,
        )
        return EXIT_BAD_INPUT

    # Get boundary map
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=getattr(args, "input", None),
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # A missing, unreadable, non-JSON or wrong-shape map raises
    # SubstrateError, which ``main`` maps to 2. A record list or a record
    # field of the wrong type would reach main's internal-error net instead
    # (exit 70, "This is a bug"), so it is refused here (WI-tajup, WI-nidun).
    behavior_map = _load_command_substrate(input_path)
    shape_error = _verify_claims_map_shape_error(behavior_map)
    if shape_error is not None:
        print(f"Error: {input_path}: {shape_error}", file=sys.stderr)
        return EXIT_BAD_INPUT
    raw_edges = behavior_map.get("edges", [])

    # The claims file may declare its own denominator (INV-dabuf G1). Applied
    # HERE, before anything walks edges, so census, coverage, detection and
    # taint all see ONE population — narrowing only some consumers is how one
    # tool comes to give two answers about the same edge (INV-motos). Disclosed on stderr like overlays:
    # a verdict must not be quietly narrower than its claims file says, and
    # the claims file is where the reader can check it.
    from ..verify_claims import (
        ClaimsFileError as _ScopeError,
        edge_in_artifact,
        load_analysis_scope,
        node_in_artifact,
        shipped_artifact_roots,
    )
    # The node population the LANGUAGE CENSUSES walk. Defaults to every node;
    # narrowed alongside the edges so census and coverage describe one
    # population. With edges scoped and nodes not, a language the artifact
    # does not contain would read as "analyzed but produced no call edges" and
    # the analyzer-blind check would block every claim (INV-sarum).
    census_nodes = behavior_map.get("nodes", [])
    try:
        _scope = load_analysis_scope(claims_path)
        if _scope == "shipped_artifact":
            _roots = shipped_artifact_roots(Path(args.path))
            _total = len(raw_edges)
            raw_edges = [e for e in raw_edges if edge_in_artifact(e, _roots)]
            census_nodes = [
                n for n in census_nodes
                if node_in_artifact(n, _roots, Path(args.path))
            ]
            print(
                f"Analysis scope: shipped_artifact (declared in "
                f"{claims_path}) — kept {len(raw_edges)} of {_total} "
                f"edge(s) under {len(_roots)} packaging-declared root(s): "
                f"{', '.join(_roots)}.",
                file=sys.stderr,
            )
    except _ScopeError as exc:
        # Same posture as a broken overlay: a broken scope declaration is
        # bad input (2), never a verdict.
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT

    # Carry meta + dst_ref so the ADR-0028 receiver gate / dst_ref
    # lookup fire on the verify-claims boundary classification too (WI-kumol).
    edges = _rehydrate_io_boundary_edges(raw_edges)

    from ..io_boundary import IoPrimitiveOverlayError, compute_boundary_map

    # Walks ``census_nodes``, not the raw map: under a declared artifact
    # scope this census must describe the same population the coverage check
    # walks (INV-sarum). Under artifact scope the walked edges are not the
    # whole map, so an unscoped census would let a language present only
    # outside the artifact read as "analyzed but produced no call edges",
    # blocking every claim.
    languages: set[str] = set()
    for node in census_nodes:
        lang = node.get("language")
        if lang:
            languages.add(lang)

    # The one catalogue resolver every view calls (WI-tobit). Claims-file
    # ``extra_catalogs: io_primitives:`` sits BELOW CLI ``--io-primitives``,
    # the same layering the taint arm uses (INV-hukug, INV-fotav).
    from ..verify_claims import load_extra_catalog_paths as _load_extras
    _, _, _, _claims_io_overlays = _load_extras(claims_path)
    try:
        resolved_io = _resolve_io_catalogs(
            args, languages, repo_root=repo_root,
            claims_paths=_claims_io_overlays,
        )
    except IoPrimitiveOverlayError as exc:
        # Bad input (2), matching the taint arm's posture: a broken
        # catalog config is never a verdict.
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    catalogs = resolved_io.catalogs
    io_overlay_origins = resolved_io.loaded
    omitted_io_overlays = resolved_io.omitted
    io_overlays = [p for p, _ in io_overlay_origins]

    # Extract entrypoint IDs for reverse-trace
    vc_entrypoint_ids = {
        ep.get("symbol_id", ep.get("node_id", ""))
        for ep in behavior_map.get("entrypoints", [])
    }
    # ``nodes_by_id`` is what lets ``compute_boundary_map`` build the
    # ``external_potential`` chains (a call into a named module no row
    # classifies), the bucket io-boundaries lists; without it a claim on
    # that bucket counts nothing and reads inconclusive (WI-tobit). Every
    # node, not the census: the chains come from the EDGES, which are
    # already scoped to the artifact above, and the external stubs they
    # end on have no file of the artifact, so the census drops them all.
    bmap = compute_boundary_map(
        edges, catalogs, entrypoint_ids=vc_entrypoint_ids or None,
        nodes_by_id={n["id"]: n for n in behavior_map.get("nodes", [])},
        first_party_packages=first_party_packages,
    )
    # "Is this unclassified module a dependency" is the dst node's ecosystem
    # stamp, the one io-boundaries groups its untraced modules by (WI-tobit).
    ecosystem_of = ecosystem_stamp_lookup(behavior_map.get("nodes", []))

    # A zero-chain "confirmed" boundary verdict is only trustworthy if the
    # I/O analysis could actually see the I/O (WI-kajil, INV-bitig). Derive a
    # coverage signal from call-edge production across the supported languages
    # actually present in the repo (languages with an I/O catalog). An empty
    # analysis (no call edges) or a supported language that produced zero call
    # edges (analyzer blind — F69.A1) downgrades a would-be "confirmed"
    # must_not_exist / max_chains verdict to "inconclusive".
    supported_present = languages & set(catalogs)
    coverage = compute_boundary_coverage(
        raw_edges, supported_present, catalogs,
        higher_fidelity_available=_higher_fidelity_backends_available(
            supported_present, repo_root=repo_root,
        ),
        first_party_packages=first_party_packages,
        ecosystem_of=ecosystem_of,
    )

    # Run taint-flow analysis if any claims have taint_flow constraints
    taint_findings = None
    # The request handlers a builtin or user-vouched untrusted_input source
    # was matched IN (their arrival is represented); the unseeded-ingress
    # disclosure below leaves them out. Filled per language beside the
    # propagator call, from the same edges and sources it walks. (WI-ritog)
    represented_ingress: set[str] = set()
    parameter_represented: set[str] = set()
    # Which of the USER'S OWN terminating function summaries actually closed
    # a branch this run (WI-sofov). Declared at function scope, not
    # inside the DDG branch, so the verdict call below always has a name
    # to pass -- a repo with no DDG data simply contributes nothing.
    credited_user_summaries: set[str] = set()
    # Source values the walk saw leave through a construct taint does not
    # follow; a clean verdict on their label is withheld (INV-nohob). Function
    # scope for the same reason as the set above.
    unfollowed_escapes: list[Any] = []
    # The community TERMINATING summaries this run's call graph calls -- the
    # walk does not let them close a branch, and the violated verdicts say
    # so. Run-scoped, like ``credited_user_summaries``. (WI-tigud)
    withheld_summaries: list[str] = []
    # Flows the §3a walk REFUTED and removed (WI-kabif), collected across every
    # language for the same reason ``credited_user_summaries`` is: the removal
    # count is a property of the RUN, and a per-language split would imply a
    # precision the disclosure does not have.
    refuted_flows: list[Any] = []
    # Flows the §3a walk WITHHELD instead of removing (WI-buzup, ADR-0017 §7b):
    # the walk relied on a definition another name may reach. Run-scoped like
    # ``refuted_flows``; ``verify_claims`` reads them per (label, sink zone).
    withheld_flows: list[Any] = []
    # Track languages with no taint coverage (INV-javam) so callers can
    # distinguish "no taint-flow violations" from "language not analyzed".
    # Without this, taint-flow trivially passes every claim on unsupported
    # languages and the verify-claims output lies by omission.
    unsupported_taint_languages: list[str] = []
    # The user's catalogue rows that matched no call (taint.py,
    # ``user_rows_matching_no_call``): counted per language beside that
    # language's propagation, on the edges it ran on.
    unmatched_user_rows: list[Any] = []
    taint_analysed_languages: list[str] = []
    has_taint_claims = any(c.constraint_taint_flow is not None for c in claims)
    taint_catalog = None
    # The published data-flow scope (INV-karud a3). Empty for a run with no
    # taint claims, which is why it is initialised here rather than assumed.
    dataflow_rows: list["LanguageDataflowScope"] = []
    # Same reason, and the coverage gate below reads it on EVERY run: the
    # languages whose taint sinks this repo could have matched. Empty when
    # there are no taint claims.
    per_lang_sinks: dict[str, list["TaintSink"]] = {}
    # Same reason (INV-karud b). ``None`` renders as the empty scope, so the
    # envelope carries the key on every run rather than teaching consumers to
    # read its absence as "not applicable".
    sanitizer_scope: "SanitizerScope | None" = None
    findings_by_method: dict[str, int] = {}
    # Same contract as ``sanitizer_scope`` above (INV-busis) and initialised for
    # the same reason -- the assignment below is inside the taint block, and
    # both emit sites run whether or not that block did. ``None`` renders as
    # the zero-filled breakdown, so the key is present on every run.
    walk_verdict_counts: "dict[str, int] | None" = None
    # The forfeit disclosure (WI-mugop). Bound HERE rather than read off
    # ``ddg_symbols`` / ``ddg_forfeits`` at the emit site: those are unpacked
    # inside the taint branch, so a run with no taint claims never binds them
    # and reading them below would be `possibly-undefined`. Zero is also the correct value for such a run: nothing was
    # walked, so nothing forfeited.
    ddg_walkable_count = 0
    ddg_forfeited_count = 0

    from ..taint import (
        load_full_taint_catalog,
        propagate_taint_structural,
    )
    from ..verify_claims import load_extra_catalog_paths

    # Assemble project-local taint catalog paths from CLI flags and the
    # ``extra_catalogs:`` key in the claims YAML (WI-votan). The two are kept
    # as DISTINCT layers (INV-hukug) — CLI flags (higher) override claims-file
    # extras (lower) on (module, name, kind), which override the built-in
    # catalog.
    # A shipped opt-in overlay (``--taint-overlay gecko_ipc``) is a pair of
    # files the run names by NAME instead of by path; it joins the CLI layer
    # ahead of the user's own files, so their rows outrank it.
    from ..cxx_value_flow import CXX_VALUE_FLOW, ValueFlowReport, load_value_flow_rows
    from ..taint import shipped_taint_overlay_paths
    try:
        overlay_sources, overlay_sinks = shipped_taint_overlay_paths(
            getattr(args, "taint_overlay", None) or [])
    except CatalogueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    # The overlay's C++ value-flow rows are community rows like its other two
    # files, so the same flag omits them.
    value_flow_rows = [] if getattr(args, "no_default_overlays", False) else (
        load_value_flow_rows(getattr(args, "taint_overlay", None) or []))
    value_flow_report = ValueFlowReport()
    cli_sources = overlay_sources + [
        Path(p) for p in (getattr(args, "taint_sources", None) or [])]
    cli_sinks = overlay_sinks + [
        Path(p) for p in (getattr(args, "taint_sinks", None) or [])]
    cli_sanitizers = [
        Path(p) for p in (getattr(args, "taint_sanitizers", None) or [])
    ]
    claims_sources, claims_sinks, claims_sanitizers, _claims_io_prims = (
        load_extra_catalog_paths(claims_path)
    )
    any_taint_flags = bool(
        cli_sources or cli_sinks or cli_sanitizers
        or claims_sources or claims_sinks or claims_sanitizers
    )
    # ADR-0061 ruling 3: what the report says about each named taint file is
    # what the load did with it. Filled once the load succeeds; until then
    # (and on a run with no taint catalogue) the named files are the layers.
    taint_named: "dict[str, tuple[list[Path], list[Path]]]" = {
        "taint_sources": (cli_sources, claims_sources),
        "taint_sinks": (cli_sinks, claims_sinks),
        "taint_sanitizers": (cli_sanitizers, claims_sanitizers),
    }
    taint_layers = taint_named
    named_community_taint: "list[tuple[Path, str, str]]" = []
    omitted_taint: "list[tuple[Path, str, str]]" = []

    # Resolve+validate the taint catalog whenever taint flags are present,
    # even with no taint_flow claim to consume them, so that
    # ``--taint-sources <bad-path>`` with boundary-only claims does not fall
    # through to "all CONFIRMED" (exit 0) and a malformed / wrong-shape taint
    # file does not crash with an uncaught traceback (INV-nufob). A broken
    # taint config is bad input (exit 2), never a verdict.
    if has_taint_claims or any_taint_flags:
        try:
            taint_catalog = load_full_taint_catalog(
                extra_source_paths=claims_sources,
                extra_sink_paths=claims_sinks,
                extra_sanitizer_paths=claims_sanitizers,
                cli_source_paths=cli_sources,
                cli_sink_paths=cli_sinks,
                cli_sanitizer_paths=cli_sanitizers,
                # The SAME overlays that extend the boundary catalogue extend
                # the auto-derived taint sinks, so a third-party primitive is
                # declared once rather than twice (INV-fotav).
                io_overlay_paths=io_overlays,
                # And the flag that omits the community rows from the
                # boundary lookup omits them here too (INV-fikoh).
                include_community=not getattr(
                    args, "no_default_overlays", False),
                # ADR-0061 ruling 7 (WI-mimap): the operator's persistent
                # taint model, a user layer below the claims file.
                channel_source_paths=user_channel_files("taint_sources"),
                channel_sink_paths=user_channel_files("taint_sinks"),
                channel_sanitizer_paths=user_channel_files("taint_sanitizers"),
            )
            if has_taint_claims:
                # Read with the rest of the taint model, so a broken
                # function_summaries.d file is refused here, beside a broken
                # taint file, rather than wherever the walk first asks for a
                # summary -- or not at all, when no language has both a
                # source and a sink. Cached: the walk's own call is free.
                from ..function_summaries import load_function_summaries
                load_function_summaries(include_community=not getattr(
                    args, "no_default_overlays", False))
        except (FileNotFoundError, CatalogueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return EXIT_BAD_INPUT
        taint_layers, named_community_taint, omitted_taint = (
            _split_named_taint_files(
                taint_named,
                include_community=not getattr(
                    args, "no_default_overlays", False),
            )
        )

        if any_taint_flags:
            print(
                "Loaded taint catalogues named by flag or claims file: "
                f"{len(cli_sources) + len(claims_sources)} source path(s), "
                f"{len(cli_sinks) + len(claims_sinks)} sink path(s), "
                f"{len(cli_sanitizers) + len(claims_sanitizers)} sanitizer "
                "path(s). CLI --taint-* entries override claims-file "
                "extra_catalogs entries, which override built-in defaults, "
                "on (module, name, kind) match: an entry replaces the one "
                "with its own label (sources) or zone (sinks), or every one "
                "when it names a label or zone the function lacks.",
                file=sys.stderr,
            )
            if named_community_taint:
                print(
                    f"{len(named_community_taint)} of those taint catalogue "
                    f"file(s) declare provenance: community, so they loaded "
                    f"as community rows: they only add, and their sanitizers "
                    f"never clear a flow: "
                    f"{', '.join(str(p) for p, _, _ in named_community_taint)}.",
                    file=sys.stderr,
                )

        if any_taint_flags and not has_taint_claims:
            # Flags present but no taint_flow claim to consume them (INV-nufob).
            # The catalog was validated above (a bad path already errored with
            # exit 2, bad input); warn that it is otherwise unused rather than silently
            # ignoring the flags.
            print(
                "Warning: --taint-sources/--taint-sinks/--taint-sanitizers "
                "(or claims-file extra_catalogs) were provided, but no claim "
                "has a taint_flow constraint, so the taint catalog was "
                "validated but not used.",
                file=sys.stderr,
            )

    if has_taint_claims:
        # has_taint_claims implies the load block above ran (its guard is
        # ``has_taint_claims or any_taint_flags``) and succeeded — a load
        # failure returned exit 2 — so the catalog is populated here.
        assert taint_catalog is not None

        # The claim's taint vocabulary is checked HERE (INV-todas) and not in
        # ``load_claims`` beside the ``constraint.boundary`` check, because
        # unlike KNOWN_IO_BOUNDARIES these vocabularies are not constants — a
        # project-local --taint-sinks file may legitimately declare a zone no
        # built-in catalogue mentions, so the sets have to come from the
        # RESOLVED catalogue. Unchecked, an unrecognised label would match no
        # finding and confirm the claim at rc 0.
        from ..verify_claims import validate_taint_flow_vocabulary
        try:
            validate_taint_flow_vocabulary(
                claims,
                taint_catalog.all_source_labels(),
                taint_catalog.all_sink_zones() | {
                    zone for rows in value_flow_rows for zone in rows.zones()},
            )
        except ClaimsFileError as exc:
            # The vocabulary the error lists is the loaded one; a label or
            # zone only a shipped overlay declares is named here with the
            # flag that loads it.
            from ..taint import overlays_declaring
            named = {
                value for claim in claims
                if claim.constraint_taint_flow is not None
                for value in (claim.constraint_taint_flow.source_taint,
                              claim.constraint_taint_flow.prohibited_sink_zone)
            } - set(taint_catalog.all_source_labels()) - set(
                taint_catalog.all_sink_zones())
            asked = set(getattr(args, "taint_overlay", None) or [])
            hint = "".join(
                f" The shipped overlay {name} declares it, and its rows are "
                f"community rows, which --no-default-overlays omits."
                if name in asked else
                f" The shipped overlay {name} declares it: pass "
                f"--taint-overlay {name}."
                for name in overlays_declaring(named)
            )
            print(f"Error: {exc}{hint}", file=sys.stderr)
            return EXIT_BAD_INPUT
        # Build per-language source/sink/sanitizer tables. Running
        # propagation per-language avoids cross-language short-name
        # collisions (e.g., elixir HTTPoison.get matching every Python
        # .get() call) that would otherwise flood the findings with
        # false positives on multi-language repos.
        per_lang_sources: dict[str, list["TaintSource"]] = {}
        per_lang_sinks = {}
        per_lang_sanitizers: dict[str, list["TaintSanitizer"]] = {}
        # The TAINT arm counts languages the way the claims are scoped —
        # production only (INV-sarum) — so this census and the production-scoped
        # edge list inside ``_taint_blind_reason`` describe one population.
        # ``languages`` (unscoped) stays the census for the BOUNDARY arm and
        # the catalog loop, which answer a different question: what to load in
        # order to classify every edge in the map, fixtures included.
        # ``census_nodes``: artifact scope composes with the production
        # scoping this census already applies internally (artifact ∩
        # production), so both arms keep walking one population.
        taint_languages = _census_languages(
            census_nodes,
            include_non_production=getattr(
                args, "include_non_production_sources", False
            ),
        )
        for lang in sorted(taint_languages):
            src_count = len(taint_catalog.sources_for_language(lang))
            snk_count = len(taint_catalog.sinks_for_language(lang))
            if src_count == 0 or snk_count == 0:
                # A FLOW NEEDS BOTH ENDS. A language with only ONE half of a
                # catalogue cannot propagate at all, so counting it as
                # "supported" would guarantee ZERO findings rather than wrong
                # ones — and zero findings is what ``confirmed`` is made of.
                #
                # One-sided catalogues arise because sinks are auto-derived
                # from io_primitives via AUTO_SINK_ZONE_MAP: e.g.
                # io_primitives/bash.yaml (redirection — a boundary fact)
                # yields bash SINKS with no sources. Treated as supported,
                # such a language would leave unsupported_taint_languages, the
                # stderr note and the blind gate below would all go silent,
                # and a script whose only statement is
                # ``echo "$API_KEY" > /etc/cron.d/pwned`` would confirm
                # "host_secret must not reach host_fs" at rc 0 instead of
                # returning inconclusive (rc 4).
                #
                # This matches the propagation loop below, which is guarded
                # by ``if per_lang_sources and per_lang_sinks``. A boundary
                # claim over that same script still returns ``violated``.
                unsupported_taint_languages.append(lang)
                continue
            per_lang_sources[lang] = taint_catalog.sources_for_language(lang)
            per_lang_sinks[lang] = taint_catalog.sinks_for_language(lang)
            per_lang_sanitizers[lang] = taint_catalog.sanitizers_for_language(lang)

        if per_lang_sources and per_lang_sinks:
            # Per-language propagation. For each language, filter edges
            # to that language (both src and dst share the prefix) and
            # run propagation with its sources/sinks. Findings aggregate
            # across languages. Cross-language bridge edges (where src
            # and dst differ in language) are handled by language-pair
            # linkers separately; this taint pass focuses on
            # within-language flow.
            from ..taint import (
                find_unfollowed_escapes,
                io_primitive_names,
                propagate_taint_ddg,
                user_rows_matching_no_call,
            )
            from ..taint_refine import refine_external_edges
            # Only languages the taint catalog actually covers for this
            # repo are worth walking; the adapter intersects that with the
            # languages that have a registered DDG spec.
            (
                ddg_edges, ddg_symbols, hints_by_caller, stmt_defuse,
                ddg_forfeits, ddg_unaccounted, ddg_returns, ddg_targets,
                ddg_params, ddg_exposure,
            ) = _build_ddg_for_verify_claims(
                repo_root, sorted(per_lang_sinks), behavior_map.get("nodes", []),
            )
            ddg_walkable_count = len(ddg_symbols)
            ddg_forfeited_count = len(ddg_forfeits)
            # ``Runner(cmd)`` runs ``Runner.__init__``, but py / js_ts / dart
            # land the construction edge on the CLASS, where the walk stops.
            # Add a caller-to-initializer call edge per construction, handed
            # to the propagation passes only (no emitted edge changes).
            # Without it, a secret passed to a constructor that launches a
            # program would get a clean verdict (WI-satal).
            construction_edges: list[dict[str, Any]] = [
                {
                    "src": caller, "dst": initializer, "type": "calls",
                    "line": line, "is_resolved": True,
                    "meta": {"call_construct": "constructor"},
                }
                for caller, initializer, line in construction_calls(
                    behavior_map.get("nodes", []), raw_edges,
                )
            ]
            taint_findings = []
            for lang in sorted(per_lang_sinks):
                lang_prefix = f"{lang}:"
                # The I/O primitives of the catalogue this run resolved, the
                # set INV-fumod's inheritance rule and the return lift test a
                # callee against, so a user overlay's primitive is a boundary
                # to them as it is to the boundary arm (WI-tobit).
                lang_io_names = (
                    io_primitive_names(catalogs[lang]) if lang in catalogs
                    else frozenset()
                )
                lang_edges = [
                    e for e in raw_edges
                    if e.get("src", "").startswith(lang_prefix)
                    or e.get("dst", "").startswith(lang_prefix)
                ] + [
                    e for e in construction_edges
                    if e["src"].startswith(lang_prefix)
                ]
                lang_sources = per_lang_sources.get(lang, [])
                lang_sinks = per_lang_sinks[lang]
                lang_sans = per_lang_sanitizers.get(lang, [])
                # UNREACHABLE: the census predicate above requires both
                # halves, so a language only reaches this loop with sources
                # AND sinks (INV-potuf). Kept as defence in depth rather than
                # deleted (it is the last guard before propagation), but NOT
                # counted as covered: claiming a test exercises it would be
                # false. If the census predicate is ever loosened, this fires
                # and the two disagree — so it is a tripwire, not dead weight.
                if not lang_sources or not lang_sinks:  # pragma: no cover
                    continue
                # Rewrite python:external:0-0:NAME:unresolved dsts to
                # module-resolved form before either propagation pass runs
                # (WI-dilih). Refinement is per-§1c-extractor and only Python
                # contributes hints, so the call is limited to Python with
                # hints present.
                if lang == "python" and hints_by_caller:
                    lang_edges = refine_external_edges(
                        lang_edges, hints_by_caller,
                    )
                # Pass the language's ambiguous short names so a bare
                # ambiguous callee (str.replace, dict.get) with no module hint
                # is not falsely matched to a sink/source (WI-razol).
                lang_ambiguous = taint_catalog.ambiguous_names_for_language(lang)
                taint_analysed_languages.append(lang)
                unmatched_user_rows.extend(user_rows_matching_no_call(
                    taint_catalog, lang, lang_edges, lang_ambiguous,
                    # What the analysed code declares in this language: a
                    # row whose function is among them has its name right.
                    [node["id"] for node in behavior_map.get("nodes", [])
                     if node.get("language") == lang],
                ))
                # The DDG arm below is not gated on a literal language
                # (ADR-0017 §3a): the walk decides inclusion, and
                # `propagate_taint_ddg` labels a finding "precise" only where
                # it actually adjudicated — so every language with
                # reaching-def coverage benefits, and every language without
                # one falls through to the structural result. (Were the DDG
                # to select only a confidence LABEL, widening it would stamp
                # analysis_method="ddg" on structurally-derived findings, a
                # security tool asserting a precision it did not use.)
                # ``language=lang`` is the cross-language pollution guard. The
                # ``lang_edges`` selection above is deliberately an OR over src
                # and dst — the propagation BFS has to see both endpoints of a
                # bridge edge to walk a cross-language call — which means a
                # ``python:… → go:…`` edge is handed to BOTH languages' matchers.
                # Passing the language lets the matcher refuse a callee that is
                # not this language's, so the OR stays correct for the walk
                # without letting a `go:` callee be indexed against the Python
                # catalogue.
                # A request handler's request PARAMETER is a source (WI-sosov)
                # where the framework contract names it and the DDG saw it
                # used; the DDG arm alone takes it (a symbol-level seed at a
                # handler would be reachability, not dataflow).
                from ..taint import parameter_seeds
                lang_param_seeds = parameter_seeds(
                    behavior_map.get("request_ingress") or [],
                    ddg_params, ddg_edges,
                    {
                        n["id"]: (n.get("meta") or {})
                        for n in behavior_map.get("nodes", [])
                        if str(n.get("id", "")).startswith(lang_prefix)
                    },
                    lang,
                    edges=lang_edges,
                )
                if ddg_edges:
                    taint_findings.extend(propagate_taint_ddg(
                        ddg_edges, lang_edges, lang_sources, lang_sinks,
                        lang_sans, ddg_symbols=ddg_symbols,
                        ambiguous_names=lang_ambiguous,
                        language=lang,
                        stmt_defuse=stmt_defuse,
                        forfeit_refutation=ddg_forfeits,
                        # Passed UNCONDITIONALLY, including when it is empty:
                        # the walk reads a missing argument as "no evidence of
                        # incompleteness", which must not stand in for
                        # "checked, none found" -- absent is not empty
                        # (INV-lupav L4).
                        unaccounted_names=ddg_unaccounted,
                        # ADR-0047 ruling 10 (WI-sofov). Collected ACROSS
                        # languages into one set: a terminated branch leaves no
                        # finding, so there is nothing to attribute per claim,
                        # and the caveat this feeds is run-scoped by
                        # construction. Accumulating per language would imply a
                        # precision the mechanism does not have.
                        credited_user_summaries=credited_user_summaries,
                        refuted_flows=refuted_flows,
                        exposure=ddg_exposure,
                        withheld_flows=withheld_flows,
                        include_community=not getattr(
                            args, "no_default_overlays", False),
                        # INV-komoj: a source a helper RETURNS is lifted into
                        # the helper's callers.
                        return_spans=ddg_returns,
                        stmt_targets=ddg_targets,
                        parameter_seeds=lang_param_seeds,
                        io_names=lang_io_names,
                    ))
                else:
                    taint_findings.extend(propagate_taint_structural(
                        lang_edges, lang_sources, lang_sinks, lang_sans,
                        ambiguous_names=lang_ambiguous,
                        language=lang,
                        # INV-komoj, on this arm too: a python helper that
                        # defines nothing has no DDG edge, so a repository
                        # made of such functions lands HERE.
                        return_spans=ddg_returns,
                        include_community=not getattr(
                            args, "no_default_overlays", False),
                        io_names=lang_io_names,
                    ))
                # Where a source value leaves through a construct taint does
                # not follow (INV-nohob) -- run on BOTH arms, because a construct
                # on the source line needs no walk (a plain ``g = getenv(..)``
                # leaves the function with no DDG edge at all).
                from ..taint import represented_ingress_callers
                represented_ingress.update(represented_ingress_callers(
                    lang_edges, lang_sources, lang_ambiguous, lang,
                ))
                # A parameter seed represents the arrival for the TAINT arm
                # only (WI-sosov). No ``net_recv`` crossing stands behind it,
                # so the boundary arm's disclosure keeps naming the handler
                # (ADR-0049 ruling 3: a webserver must not confirm "never
                # receives network data" because its request was followed).
                if ddg_edges:
                    parameter_represented.update(
                        seed.handler for seed in lang_param_seeds
                    )
                unfollowed_escapes.extend(find_unfollowed_escapes(
                    ddg_edges or [], lang_edges, lang_sources,
                    ambiguous_names=lang_ambiguous, language=lang,
                    stmt_defuse=stmt_defuse,
                    include_community=not getattr(
                        args, "no_default_overlays", False),
                    # A plain assignment into memory the function does not
                    # own has no call to stamp (INV-nohob).
                    store_lines={
                        n["id"]: n["meta"]["non_local_store_lines"]
                        for n in behavior_map.get("nodes", [])
                        if (n.get("meta") or {}).get("non_local_store_lines")
                    },
                    # WI-zaboh: a value stored through one name may reach a
                    # construct through another.
                    exposure=ddg_exposure,
                    io_names=lang_io_names,
                ))
            if value_flow_rows and "cpp" in per_lang_sinks:
                from ..cxx_value_flow import apply_value_flow
                # Every edge the call-graph arm may have walked, the
                # constructor calls included: arbitration follows the same routes.
                taint_findings = apply_value_flow(
                    repo_root, behavior_map.get("nodes", []),
                    raw_edges + construction_edges,
                    value_flow_rows, taint_findings,
                    per_lang_sources["cpp"],
                    taint_catalog.ambiguous_names_for_language("cpp"),
                    unfollowed_escapes, value_flow_report,
                )
            from ..function_summaries import load_function_summaries
            from ..taint import withheld_community_summaries
            withheld_summaries = withheld_community_summaries(
                raw_edges,
                load_function_summaries(include_community=not getattr(
                    args, "no_default_overlays", False)),
            )

        # PUBLISHED SCOPE (INV-karud a3). Per-flow ``analysis_method`` says
        # how one flow was adjudicated; it cannot say what the analysis was
        # CAPABLE of, and without that a reader cannot interpret it. "0 precise
        # findings" reads as "the walk looked and found no data dependence"
        # when it may mean "no language in this repo has a def/use extractor,
        # so nothing could be looked at" — opposite consequences, identical
        # evidence, which is L58 at the scale of a whole run.
        #
        # Computed here rather than inside the propagation branch above so a
        # repo whose languages have sinks but no sources still publishes its
        # scope: that is precisely the run where nothing is reported and the
        # reader most needs to know why.
        from ..dataflow_scope import (
            compute_dataflow_scope,
            compute_sanitizer_scope,
            count_walk_verdicts,
        )
        dataflow_rows = compute_dataflow_scope(taint_catalog, per_lang_sinks)
        # The sanitizer scope (INV-karud b): what the sanitizer catalogue can express at
        # all, and which pass honours a same-function barrier (WI-fasub).
        sanitizer_scope = compute_sanitizer_scope(taint_catalog, per_lang_sinks)
        for finding in (taint_findings or []):
            _method = getattr(finding, "analysis_method", "") or "structural"
            findings_by_method[_method] = findings_by_method.get(_method, 0) + 1
        # The finer axis of the same population (INV-busis): ``ddg_mixed`` above
        # collapses three walk verdicts and only one of them (``refuted``)
        # can remove a flow, so ``flows_removed_by_walk`` is uninterpretable
        # without this. Same denominator, deliberately -- both count findings
        # the propagators produced, post-collapse.
        # The ADR-0017 walk made no attempt at a flow the C++ value walk followed.
        walk_verdict_counts = count_walk_verdicts(
            f for f in (taint_findings or []) if f.analysis_method != CXX_VALUE_FLOW)
        # ``withheld`` counts the flows the walk WITHHELD (WI-buzup). They are
        # not findings, so the per-finding count above is always 0 there --
        # the key carries the diverted flows instead, beside
        # ``flows_withheld_by_walk``, so the breakdown names every walk outcome
        # that can change a verdict.
        from ..taint import WALK_VERDICT_WITHHELD
        walk_verdict_counts[WALK_VERDICT_WITHHELD] = len(withheld_flows)

    # Verify claims
    _blind_reason, _blind_opaque = _taint_blind_reason(
        has_taint_claims, unsupported_taint_languages,
        raw_edges, set(per_lang_sinks), catalogs,
        include_non_production=getattr(
            args, "include_non_production_sources", False
        ),
        first_party_packages=first_party_packages,
        repo_root=repo_root,
        ecosystem_of=ecosystem_of,
    )
    # Scope the no-catalogue check by each claim's DECLARED sources (WI-rusil).
    # Only a label a project catalogue declares in specific languages narrows;
    # a built-in label can start in any language and keeps the answer above.
    blind_by_source_taint: dict[str, ScopedBlindness] = {}
    flow_languages_by_label: dict[str, frozenset[str]] = {}
    if has_taint_claims and taint_catalog is not None:
        from ..taint import load_builtin_taint_catalog, source_origin_languages

        _include_np = getattr(args, "include_non_production_sources", False)
        _builtin_labels = load_builtin_taint_catalog().all_source_labels()
        _census_edges = _taint_census_edges(raw_edges, _include_np)
        _census = _uncatalogued_code_languages(
            unsupported_taint_languages, _census_edges,
        )
        for _claim in claims:
            _tf = _claim.constraint_taint_flow
            if _tf is None or _tf.source_taint in blind_by_source_taint:
                continue
            _origins = source_origin_languages(
                taint_catalog, _builtin_labels, _tf.source_taint,
            )
            if _origins is None:
                continue
            _flow_langs = _languages_a_flow_can_be_in(_origins, _census_edges)
            flow_languages_by_label[_tf.source_taint] = _flow_langs
            _reason, _opaque = _taint_blind_reason(
                has_taint_claims, unsupported_taint_languages,
                raw_edges, set(per_lang_sinks), catalogs,
                include_non_production=_include_np,
                first_party_packages=first_party_packages,
                source_languages=_flow_langs,
                repo_root=repo_root,
                ecosystem_of=ecosystem_of,
            )
            blind_by_source_taint[_tf.source_taint] = ScopedBlindness(
                reason=_reason, opaque_sites=_opaque,
                not_counted=[lang for lang in _census if lang not in _flow_langs],
                origin_languages=sorted(_origins),
            )
    sink_zone_gaps: dict[tuple[str, str], Any] = {}
    if has_taint_claims and taint_catalog is not None:
        sink_zone_gaps = _sink_zone_gaps(
            claims, taint_catalog, set(per_lang_sinks), flow_languages_by_label,
        )
    # The taint arm's half of the INV-fibis disclosure (INV-nuhun). Stamped HERE
    # rather than inside ``compute_boundary_coverage`` because this is the first
    # point that holds BOTH the call edges and the taint SINK catalogue — the
    # catalogue is loaded only when a taint claim or flag is present, which is
    # after coverage is computed. ``per_lang_sinks`` is empty on a run with no
    # taint claims, which yields an empty map and no disclosure: correct, because
    # such a run reaches no taint verdict to qualify.
    coverage.untyped_receiver_zones = untyped_receiver_sink_zones(
        raw_edges, catalogs, per_lang_sinks,
    )

    verdicts = _verify(
        claims, bmap, taint_findings=taint_findings, coverage=coverage,
        include_non_production=getattr(
            args, "include_non_production_sources", False
        ),
        # The unsupported-language signal (INV-javam) REACHES THE VERDICT,
        # not only stderr: a note asking the reader to mentally downgrade
        # 'confirmed' is something no CI gate does.
        blind_reason=_blind_reason,
        blind_opaque_sites=_blind_opaque,
        blind_by_source_taint=blind_by_source_taint,
        sink_zone_gaps=sink_zone_gaps,
        unfollowed_escapes=unfollowed_escapes,
        followed_wording=value_flow_report.wording,
        withheld_flows=withheld_flows,
        # The request handlers no taint source represents -- read off the
        # graph's own request handlers, so it holds whatever the catalogue
        # says (WI-fuzik). Taken from ``request_ingress`` (every handler,
        # before the entrypoint rank floor and size cap), or the capped
        # ``entrypoints`` on a map without that key (WI-vumig).
        unseeded_ingress=unseeded_ingress_handlers(
            ingress_candidates(behavior_map),
            include_non_production=getattr(
                args, "include_non_production_sources", False
            ),
            represented=represented_ingress | parameter_represented,
        ),
        # The boundary arm's list leaves the parameter-seeded handlers IN
        # (WI-sosov) -- their request is followed, not recorded as a crossing.
        unseeded_ingress_boundary=unseeded_ingress_handlers(
            ingress_candidates(behavior_map),
            include_non_production=getattr(
                args, "include_non_production_sources", False
            ),
            represented=represented_ingress,
        ),
        # The SHIPPED catalogue rows a repo-supplied row replaced (INV-faput).
        # Read off the catalogue here because this is the last point that
        # still knows — the displaced rows are gone from every structure the
        # propagation and verdict code sees, so nothing downstream can
        # recover them.
        displaced_sinks=getattr(taint_catalog, "_displaced_sinks", None),
        displaced_sources=getattr(taint_catalog, "_displaced_sources", None),
        unmatched_user_rows=unmatched_user_rows,
        # The user's OWN terminating summaries that actually closed a branch
        # this run (WI-sofov). Empty unless they wrote one, so an installation
        # with no user summaries is unaffected.
        credited_user_summaries=credited_user_summaries,
        # Community terminating summaries the walk did not credit (WI-tigud).
        withheld_community_summaries=withheld_summaries,
        # Community sinks whose trust_level: trusted was withheld (WI-savoh).
        withheld_community_trust=(
            taint_catalog.withheld_community_trust()
            if taint_catalog is not None else ()
        ),
    )

    # Assemble the catalogue provenance BEFORE either renderer, so the text
    # and JSON surfaces cannot disagree about what was trusted (INV-zosun). The
    # CLI and claims-file layers stay separate all the way here: a catalogue
    # passed on the command line comes from whoever ran the tool, while one
    # reached through `extra_catalogs:` travels with the repository, and a
    # claims file living inside the analysed tree means the repo is supplying
    # its own criteria. Both are read from the LOADED origins, each path
    # tagged with its layer, never from the raw flag and claims-file lists:
    # those still hold a file --no-default-overlays omitted, which the report
    # would then name as user-supplied input with a withheld grant (INV-dozav). The
    # omitted files are passed on separately and reported as omitted.
    #
    # ADR-0061 ruling 3, the io_primitives arm: a loaded overlay a flag or the
    # claims file named that declares provenance: community is a COMMUNITY
    # row (its grants withheld, its rows unvouched), so it is reported beside
    # the named community taint files, never in the user-supplied layers.
    from ..verify_claims import catalog_provenance, render_catalog_provenance_text
    _named_io, _named_io_community = _partition_community_overlays(
        [(p, origin) for p, origin in io_overlay_origins
         if origin in ("cli", "claims_file")])
    _provenance = catalog_provenance({
        "io_primitives": (
            [p for p, origin in _named_io if origin == "cli"],
            [p for p, origin in _named_io if origin == "claims_file"],
        ),
        # ADR-0061 ruling 3: the operator's own taint files only. A named
        # file declaring provenance: community loaded as a community row (or
        # was omitted), and is reported as one below, never as user input.
        **taint_layers,
    }, () if getattr(args, "no_default_overlays", False) else languages,
       load_bearing=coverage.load_bearing_grants,
       untraced_vouched=coverage.untraced_vouched_grants,  # WI-pogar
       # `languages` UNCONDITIONALLY, unlike the argument above (INV-nular):
       # --no-default-overlays suppresses the COMMUNITY layer, not the shipped
       # catalogue, so the run still rests on base rows and still owes the
       # count. The flag is passed on separately so the community line is
       # dropped rather than reported as zero-from-a-layer-that-was-loaded.
       catalog_languages=languages,
       include_default_overlays=not getattr(args, "no_default_overlays", False),
       # ADR-0061 ruling 5 (INV-gumom): every file the run read, by tier.
       tier_files=_loaded_catalogue_files(
           languages,
           io_overlays,
           include_default_overlays=not getattr(
               args, "no_default_overlays", False),
           taint_paths=(
               {"taint_sources": [*claims_sources, *cli_sources],
                "taint_sinks": [*claims_sinks, *cli_sinks],
                "taint_sanitizers": [*claims_sanitizers, *cli_sanitizers]}
               if taint_catalog is not None else None
           ),
           cli_named=[
               *(Path(p) for p in (getattr(args, "io_primitives", None) or [])),
               *cli_sources, *cli_sinks, *cli_sanitizers,
           ],
       ),
       repo_root=repo_root,
       io_overlay_origins=io_overlay_origins,
       omitted_overlays=omitted_io_overlays,
       named_community=[
           *((p, origin, "io_primitives") for p, origin in _named_io_community),
           *named_community_taint,
       ],
       omitted_taint=omitted_taint)

    # Output
    from ..verify_claims import (
        render_unmatched_user_rows_text,
        unmatched_user_rows_dict,
    )
    languages_not_analysed: dict[str, int] = {}
    if taint_catalog is not None:
        from ..taint import user_rows_in_unanalysed_languages

        languages_not_analysed = user_rows_in_unanalysed_languages(
            taint_catalog, taint_analysed_languages)

    if _read_view_wants_json(args):
        # A versioned top-level envelope, so metadata is extensible without
        # breaking consumers (WI-nulot, INV-gatog). The taint-coverage signal
        # (INV-javam) is machine-visible via `unsupported_taint_languages`
        # (empty when there are no taint claims or every touched language has
        # a catalog), mirroring the `io-boundaries --json` envelope.
        from ..dataflow_scope import dataflow_scope_dict
        output = add_schema_envelope(
            {
                "verdicts": [v.to_dict() for v in verdicts],
                "unmatched_user_rows": unmatched_user_rows_dict(
                    unmatched_user_rows, languages_not_analysed,
                    coverage.unknown_receiver_scope[2]),
                "unsupported_taint_languages": (
                    unsupported_taint_languages if has_taint_claims else []
                ),
                # INV-karud (a3). Always present so the envelope shape is
                # stable; empty ``languages`` on a run with no taint claims.
                "dataflow_coverage": dataflow_scope_dict(
                    dataflow_rows, findings_by_method, sanitizer_scope,
                    flows_removed_by_walk=len(refuted_flows),
                    flows_withheld_by_walk=len(withheld_flows),
                    walk_verdicts=walk_verdict_counts,
                    functions_walkable=ddg_walkable_count,
                    functions_forfeited=ddg_forfeited_count,
                    cxx_value_flow=value_flow_report.runs,
                ),
                # Which catalogues this verdict rested on (INV-zosun). Always
                # present, like dataflow_coverage above, so `user_supplied:
                # false` is an assertable fact rather than an absent key.
                "catalog_provenance": _provenance,
            },
            view="verify-claims",
            schema_version=VERIFY_CLAIMS_SCHEMA_VERSION,
        )
        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        from ..verify_claims import (
            BRIEF_OMISSION_LINE,
            render_verdicts_text,
        )

        brief = bool(getattr(args, "brief", False))
        for line in render_verdicts_text(verdicts, brief=brief):
            print(line)
        # Any verdict value outside the three below is ``inconclusive``: a
        # claim that could not be machine-checked (ADR-0033 Phase 3).
        violated = sum(v.verdict == "violated" for v in verdicts)
        inconclusive = sum(v.verdict == "inconclusive" for v in verdicts)
        caveated = sum(v.verdict == "confirmed_with_caveats" for v in verdicts)
        print()
        summary_parts = []
        if violated:
            summary_parts.append(f"{violated} VIOLATED")
        if inconclusive:
            summary_parts.append(f"{inconclusive} INCONCLUSIVE")
        if caveated:
            summary_parts.append(f"{caveated} CONFIRMED WITH CAVEATS")
        if not violated and not inconclusive and not caveated:
            summary_parts.append(f"all {len(verdicts)} CONFIRMED")
        print(f"{', '.join(summary_parts)} (of {len(verdicts)} claim(s))")
        from ..library_signatures import community_type_note, tokens_in
        for line in community_type_note(tokens_in(repr(v) for v in verdicts)):
            print(line)
        # The user's rows that matched no call, right under the summary: it
        # is the likeliest reason a claim about their own label found nothing.
        for line in render_unmatched_user_rows_text(
                unmatched_user_rows, languages_not_analysed,
                coverage.unknown_receiver_scope[2]):
            print(line)

        # The data-flow scope (INV-karud a3) on the TEXT surface too. A
        # disclosure that exists only under --json is half shipped: a text
        # reader of a violated claim would never learn that flows had been
        # set aside (WI-bifob's exclusion bucket). Renders to nothing when no
        # taint-capable language was analyzed.
        # ``--brief`` leaves out this block and the provenance block below,
        # and says so in one line: both are the same on every run over one
        # repository, and JSON carries them whatever the flag.
        from ..dataflow_scope import render_dataflow_scope_text
        for line in () if brief else render_dataflow_scope_text(
            dataflow_rows, findings_by_method, sanitizer_scope,
            flows_removed_by_walk=len(refuted_flows),
            flows_withheld_by_walk=len(withheld_flows),
            walk_verdicts=walk_verdict_counts,
            functions_walkable=ddg_walkable_count,
            functions_forfeited=ddg_forfeited_count,
            cxx_value_flow=value_flow_report.runs,
        ):
            print(line)
        for line in value_flow_report.lines():
            print(line)

        # Catalogue provenance (INV-zosun) on the TEXT surface, for the same
        # reason the block above exists. A stderr disclosure alone is weaker
        # than json-only: a redirect discards it and it is not attached to the
        # verdict it qualifies.
        for line in () if brief else render_catalog_provenance_text(_provenance):
            print(line)
        if brief:
            print(f"\n{BRIEF_OMISSION_LINE}")

    # Warn to stderr (INV-javam) when taint claims were evaluated against a
    # repo whose languages have no taint catalog coverage. Even a "all
    # confirmed" verdict is misleading when the language wasn't analyzed.
    if has_taint_claims and unsupported_taint_languages:
        langs = ", ".join(unsupported_taint_languages)
        print(
            f"\nNote: no taint-flow catalog for language(s): {langs}. "
            "Claims touching these languages are NOT actually verified — "
            "taint-flow has no sources/sinks to trace. Treat 'confirmed' "
            "verdicts on these languages as inconclusive.",
            file=sys.stderr,
        )

    # Exit codes (ADR-0033 Phase 3, WI-rolol; WI-tajup -- the table is
    # ``verify_claims.EXIT_*``):
    #   0 = all confirmed
    #   1 = at least one violated
    #   2 = bad input; returned above, before any verdict existed
    #   3 = at least one confirmed_with_caveats (and none violated or
    #       inconclusive; INV-pojib). The claim held, with a named caveat:
    #       something the verdict rests on that the analysis did not check.
    #       Caveat kinds (verify_claims CAVEAT_* plus deferred_crossing)
    #       include entries the ANALYSED REPOSITORY supplied about itself and,
    #       mostly, analysis limits (an untyped receiver, an analyzer blind to
    #       a construct).
    #   4 = at least one inconclusive (and zero violated) — distinguishes
    #       "machine-checkable claims all passed" from "couldn't actually
    #       check the claim" (INV-bitig).
    #   70 / 74 / 75 / 130 / 141 = internal error / a condition of the
    #       machine / out of memory / interrupted / broken pipe, set by
    #       ``main`` for every command, never returned here.
    #
    # WHY A NEW CODE RATHER THAN PROSE. The verdict text names a
    # repo-supplied sanitizer, but a CI gate reads $?, not stdout. Without
    # rc 3, a small sanitizer file the repo ships could turn a real
    # `violated` rc 1 into `confirmed` rc 0, indistinguishable from a verdict
    # the analysis earned unaided.
    #
    # DIRECTION. A gate written `verify-claims ... || exit 1` fails on a
    # caveated verdict. That is fail-closed and deliberate. A repository
    # that legitimately declares its own sanitizers — hypergumbo's own
    # self-proof does, via its zone-barrier entry — gets rc 3 and must
    # either accept rc 3 or drop the entry. Ordered AFTER inconclusive
    # because "could not look" is a worse state than "looked, with a named
    # caveat".
    return exit_code_for_verdicts(verdicts)
